"""
3-Year Backtest Runner for Ichimoku Cloud + Fibonacci Retracement Swing Strategy.

Uses clean, continuous NIFTY 5M historical data from market_data.db:
- Evaluation window: 2023-09-30 to 2026-09-29 (exact last 3 years of clean data)
- Warmup data: 2023-06-01 to 2023-09-29 (so Ichimoku 52+26 bars are warmed up)
- Fixed SL: 50 index pts | Fixed TP: 500 index pts | Trailing SL: NONE (1:10 R:R)
- Execution resolution: Bar-by-bar on raw 5M candles (conservative: SL wins if both hit same 5M bar)
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nifty_trader.strategies.custom_strategies.ichimoku_fib_swing_strategy import (
    IchimokuFibConfig,
    generate_signals,
)

DB_PATH = ROOT / "data" / "hermes_research" / "market_data.db"
OUT_DIR = ROOT.parent / "reports" / "backtests"
OUT_DIR.mkdir(parents=True, exist_ok=True)

WARMUP_START = "2023-05-01T00:00:00"
EVAL_START = "2023-09-30T00:00:00+00:00"
EVAL_END = "2026-09-29T23:59:59+00:00"
LOT_SIZE = 75  # NIFTY standard lot size (points reported primarily)


def load_nifty_5m() -> pd.DataFrame:
    conn = sqlite3.connect(str(DB_PATH))
    df = pd.read_sql_query(
        """
        SELECT timestamp, open, high, low, close, volume
        FROM normalized_bars
        WHERE symbol = 'NIFTY' AND timeframe = '5M' AND timestamp >= ? AND timestamp <= ?
        ORDER BY timestamp ASC
        """,
        conn,
        params=(WARMUP_START, EVAL_END),
    )
    conn.close()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.drop_duplicates(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)
    # Convert to IST for proper Indian market session grouping
    df["ts_ist"] = df["timestamp"].dt.tz_convert("Asia/Kolkata")
    return df


def resample_bars(df_5m: pd.DataFrame, tf: str) -> pd.DataFrame:
    """Resample 5M IST bars cleanly into 15M, 1H, 4H, or 1D bars (session-aligned)."""
    if tf == "15M":
        key = df_5m["ts_ist"].dt.floor("15min")
    elif tf == "1H":
        # Align to 09:15 IST session start
        mins = (df_5m["ts_ist"].dt.hour * 60 + df_5m["ts_ist"].dt.minute) - (9 * 60 + 15)
        bucket = (mins // 60).clip(lower=0)
        key = df_5m["ts_ist"].dt.date.astype(str) + "_H" + bucket.astype(str)
    elif tf == "4H":
        # Two intraday swing blocks per session: 09:15-13:14 and 13:15-15:30
        mins = (df_5m["ts_ist"].dt.hour * 60 + df_5m["ts_ist"].dt.minute) - (9 * 60 + 15)
        bucket = np.where(mins < 240, "0", "1")
        key = df_5m["ts_ist"].dt.date.astype(str) + "_4H" + pd.Series(bucket, index=df_5m.index)
    elif tf == "1D":
        key = df_5m["ts_ist"].dt.date.astype(str)
    else:
        raise ValueError(f"Unsupported timeframe: {tf}")

    agg = (
        df_5m.groupby(key, sort=False)
        .agg(
            timestamp=("timestamp", "last"),  # Bar close timestamp (strictly causal)
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
        )
        .sort_values("timestamp")
        .reset_index(drop=True)
    )
    return agg


def simulate_trades(
    signals: list[dict[str, Any]],
    df_5m: pd.DataFrame,
    eval_start: pd.Timestamp,
    cfg: IchimokuFibConfig,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Simulate trades strictly on 5M bars with SL=50, TP=500, NO trailing SL."""
    ts_arr = df_5m["timestamp"].to_numpy()
    high_arr = df_5m["high"].to_numpy(dtype=float)
    low_arr = df_5m["low"].to_numpy(dtype=float)
    close_arr = df_5m["close"].to_numpy(dtype=float)
    n5 = len(df_5m)

    trades: list[dict[str, Any]] = []
    busy_until_idx = -1

    for sig in signals:
        sig_ts = pd.Timestamp(sig["signal_time"])
        if sig_ts < eval_start:
            continue

        # Find first 5M bar strictly AFTER signal bar close
        entry_idx = int(np.searchsorted(ts_arr, np.datetime64(sig_ts.tz_convert("UTC").tz_localize(None)), side="right"))
        if entry_idx >= n5:
            continue
        if entry_idx <= busy_until_idx:
            # One swing position at a time
            continue

        direction = sig["direction"]
        entry_px = float(sig["entry_price"])
        sl_px = float(sig["sl_price"])
        tp_px = float(sig["tp_price"])

        exit_idx = n5 - 1
        exit_px = float(close_arr[n5 - 1])
        exit_reason = "EOP_OPEN"

        for k in range(entry_idx, n5):
            h = high_arr[k]
            l = low_arr[k]
            if direction == "LONG":
                hit_sl = l <= sl_px
                hit_tp = h >= tp_px
            else:
                hit_sl = h >= sl_px
                hit_tp = l <= tp_px

            # Conservative tie-breaker: if both hit in same 5M bar, assume SL hit first
            if hit_sl:
                exit_idx = k
                exit_px = sl_px
                exit_reason = "SL"
                break
            if hit_tp:
                exit_idx = k
                exit_px = tp_px
                exit_reason = "TP"
                break

        pnl_pts = (exit_px - entry_px) if direction == "LONG" else (entry_px - exit_px)
        hold_hours = (pd.Timestamp(ts_arr[exit_idx]) - pd.Timestamp(sig_ts.tz_convert("UTC").tz_localize(None))).total_seconds() / 3600.0
        hold_days = hold_hours / 24.0

        trades.append({
            **sig,
            "entry_time": str(sig_ts),
            "exit_time": str(pd.Timestamp(ts_arr[exit_idx])),
            "exit_price": round(exit_px, 2),
            "exit_reason": exit_reason,
            "pnl_pts": round(pnl_pts, 2),
            "pnl_inr_1lot": round(pnl_pts * LOT_SIZE, 2),
            "hold_days": round(hold_days, 2),
            "year": sig_ts.year,
        })
        busy_until_idx = exit_idx

    summary = compute_metrics(trades, cfg)
    return trades, summary


def compute_metrics(trades: list[dict[str, Any]], cfg: IchimokuFibConfig) -> dict[str, Any]:
    if not trades:
        return {"total_trades": 0, "closed_trades": 0, "net_pts": 0.0}

    closed = [t for t in trades if t["exit_reason"] != "EOP_OPEN"]
    wins = [t for t in closed if t["pnl_pts"] > 0]
    losses = [t for t in closed if t["pnl_pts"] < 0]

    pts = [t["pnl_pts"] for t in closed]
    net_pts = sum(pts)
    gross_win = sum(p for p in pts if p > 0)
    gross_loss = abs(sum(p for p in pts if p < 0))
    pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else (float("inf") if gross_win > 0 else 0.0)
    wr = round(len(wins) / len(closed) * 100.0, 2) if closed else 0.0
    expectancy = round(net_pts / len(closed), 2) if closed else 0.0

    # Equity curve & max drawdown (closed trades)
    eq = np.cumsum([0.0] + pts)
    peak = np.maximum.accumulate(eq)
    dd = peak - eq
    max_dd_pts = round(float(np.max(dd)), 2) if len(dd) else 0.0

    # Max consecutive wins / losses
    max_consec_w = max_consec_l = cur_w = cur_l = 0
    for p in pts:
        if p > 0:
            cur_w += 1
            cur_l = 0
            max_consec_w = max(max_consec_w, cur_w)
        else:
            cur_l += 1
            cur_w = 0
            max_consec_l = max(max_consec_l, cur_l)

    by_year: dict[str, dict[str, Any]] = {}
    for t in closed:
        y = str(t["year"])
        if y not in by_year:
            by_year[y] = {"trades": 0, "wins": 0, "losses": 0, "net_pts": 0.0}
        by_year[y]["trades"] += 1
        if t["pnl_pts"] > 0:
            by_year[y]["wins"] += 1
        else:
            by_year[y]["losses"] += 1
        by_year[y]["net_pts"] = round(by_year[y]["net_pts"] + t["pnl_pts"], 2)

    longs = [t for t in closed if t["direction"] == "LONG"]
    shorts = [t for t in closed if t["direction"] == "SHORT"]

    avg_hold_win = round(np.mean([t["hold_days"] for t in wins]), 2) if wins else 0.0
    avg_hold_loss = round(np.mean([t["hold_days"] for t in losses]), 2) if losses else 0.0

    return {
        "total_trades": len(trades),
        "closed_trades": len(closed),
        "open_at_eop": len(trades) - len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": wr,
        "breakeven_wr_pct": round(cfg.stop_loss_pts / (cfg.stop_loss_pts + cfg.take_profit_pts) * 100.0, 2),
        "net_pts": round(net_pts, 2),
        "net_inr_1lot": round(net_pts * LOT_SIZE, 2),
        "gross_win_pts": round(gross_win, 2),
        "gross_loss_pts": round(gross_loss, 2),
        "profit_factor": pf,
        "expectancy_pts": expectancy,
        "max_drawdown_pts": max_dd_pts,
        "max_drawdown_inr_1lot": round(max_dd_pts * LOT_SIZE, 2),
        "max_consec_wins": max_consec_w,
        "max_consec_losses": max_consec_l,
        "avg_hold_days_win": avg_hold_win,
        "avg_hold_days_loss": avg_hold_loss,
        "long_trades": len(longs),
        "long_wins": sum(1 for t in longs if t["pnl_pts"] > 0),
        "long_net_pts": round(sum(t["pnl_pts"] for t in longs), 2),
        "short_trades": len(shorts),
        "short_wins": sum(1 for t in shorts if t["pnl_pts"] > 0),
        "short_net_pts": round(sum(t["pnl_pts"] for t in shorts), 2),
        "by_year": by_year,
    }


def main() -> None:
    print("Loading clean NIFTY 5M data from market_data.db...")
    df_5m = load_nifty_5m()
    # Make timestamp naive UTC for fast searchsorted
    df_5m_search = df_5m.copy()
    df_5m_search["timestamp"] = df_5m_search["timestamp"].dt.tz_convert("UTC").dt.tz_localize(None)
    eval_start = pd.Timestamp(EVAL_START)
    print(f"Loaded {len(df_5m):,} 5M bars ({df_5m['timestamp'].min()} -> {df_5m['timestamp'].max()})")
    print(f"Evaluation Window (Last 3 Years): {EVAL_START[:10]} -> {EVAL_END[:10]}")
    print("Risk Rules: SL = 50 pts | TP = 500 pts | R:R = 1:10 | Trailing SL = NONE\n")

    configs = {
        "1H_Standard_382_618": IchimokuFibConfig(
            pivot_left=4, pivot_right=4, fib_entry_min=0.382, fib_entry_max=0.618,
            min_swing_pts=150.0, max_pivot_age_bars=100, require_chikou_confirm=True, require_cloud_color=False,
        ),
        "1H_GoldenPocket_50_618": IchimokuFibConfig(
            pivot_left=4, pivot_right=4, fib_entry_min=0.500, fib_entry_max=0.618,
            min_swing_pts=150.0, max_pivot_age_bars=100, require_chikou_confirm=True, require_cloud_color=False,
        ),
        "1H_StrictCloud_382_618": IchimokuFibConfig(
            pivot_left=4, pivot_right=4, fib_entry_min=0.382, fib_entry_max=0.618,
            min_swing_pts=150.0, max_pivot_age_bars=100, require_chikou_confirm=True, require_cloud_color=True,
        ),
        "1H_NoChikou_382_618": IchimokuFibConfig(
            pivot_left=4, pivot_right=4, fib_entry_min=0.382, fib_entry_max=0.618,
            min_swing_pts=150.0, max_pivot_age_bars=100, require_chikou_confirm=False, require_cloud_color=False,
        ),
        "1H_Pivot3_382_618": IchimokuFibConfig(
            pivot_left=3, pivot_right=3, fib_entry_min=0.382, fib_entry_max=0.618,
            min_swing_pts=120.0, max_pivot_age_bars=80, require_chikou_confirm=True, require_cloud_color=False,
        ),
    }

    bars_1h = resample_bars(df_5m, "1H")
    print(f"Primary Timeframe: 1H ({len(bars_1h):,} session-aligned 1H bars)")
    print("Note: Every 1H signal is resolved bar-by-bar on raw 5M candles (SL wins if both hit same 5M bar).\n")

    all_results: dict[str, Any] = {}
    print(f"{'1H Variant':<24} {'Trades':>6} {'Wins':>5} {'Loss':>5} {'Win%':>7} {'NetPts':>9} {'PF':>6} {'ExpPts':>7} {'MaxDD':>8} {'MaxCL':>6} {'1Lot INR':>12}")
    print("-" * 112)

    for label, cfg in configs.items():
        sigs = generate_signals(bars_1h, cfg)
        trades, summary = simulate_trades(sigs, df_5m_search, eval_start, cfg)
        all_results[label] = {
            "timeframe": "1H",
            "bars": len(bars_1h),
            "raw_signals": len(sigs),
            "config": cfg.__dict__,
            "summary": summary,
            "trades": trades,
        }
        print(
            f"{label:<24} {summary.get('closed_trades',0):>6} {summary.get('wins',0):>5} {summary.get('losses',0):>5} "
            f"{summary.get('win_rate_pct',0):>6.2f}% {summary.get('net_pts',0):>9.1f} {summary.get('profit_factor',0):>6.2f} "
            f"{summary.get('expectancy_pts',0):>7.2f} {summary.get('max_drawdown_pts',0):>8.1f} "
            f"{summary.get('max_consec_losses',0):>6} {summary.get('net_inr_1lot',0):>12,.0f}"
        )

    out_json = OUT_DIR / "ichimoku_fib_swing_1h_3y_backtest.json"
    out_json.write_text(json.dumps(all_results, indent=2, default=str), encoding="utf-8")
    print(f"\nSaved detailed results to: {out_json}")

    # Print year-by-year breakdown and Long/Short split for each 1H variant
    for label in configs:
        s = all_results[label]["summary"]
        print(f"\n=== {label} (Open @ EOP: {s.get('open_at_eop',0)}) ===")
        print(f"  LONG : {s.get('long_trades',0)} trades | {s.get('long_wins',0)} wins | {s.get('long_net_pts',0):+.1f} pts")
        print(f"  SHORT: {s.get('short_trades',0)} trades | {s.get('short_wins',0)} wins | {s.get('short_net_pts',0):+.1f} pts")
        print(f"  Avg Hold (Days): Win={s.get('avg_hold_days_win',0):.2f}d | Loss={s.get('avg_hold_days_loss',0):.2f}d")
        print("  By Year:")
        for y, yv in sorted(s.get("by_year", {}).items()):
            print(f"    {y}: {yv['trades']:>3} trades | W:{yv['wins']:>2} L:{yv['losses']:>2} | {yv['net_pts']:>+8.1f} pts")

    # Also print sample winning trades from primary 1H_Standard_382_618
    wins_sample = [t for t in all_results["1H_Standard_382_618"]["trades"] if t["exit_reason"] == "TP"]
    if wins_sample:
        print("\n=== Sample Winning Trades (1H_Standard_382_618 — +500 pt TP) ===")
        for t in wins_sample[:12]:
            print(f"  {t['direction']:<5} {t['entry_time'][:16]} -> {t['exit_time'][:16]} | Entry {t['entry_price']} | TP {t['tp_price']} | Fib {t['retrace_pct']}% | Hold {t['hold_days']}d")


if __name__ == "__main__":
    main()
