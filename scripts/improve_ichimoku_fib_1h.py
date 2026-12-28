"""
Structured Out-of-Sample Improvement Study for 1H Ichimoku + Fib Swing Strategy.

Locked Risk Rules:
- Timeframe: 1H (resolved bar-by-bar on raw 5M candles)
- Stop Loss: 50 index pts (fixed)
- Take Profit: 500 index pts (fixed 1:10 R:R)
- Trailing SL: NONE

Validation Split:
- In-Sample (IS)    : 2023-09-30 -> 2025-09-29 (2 years)
- Out-of-Sample (OOS): 2025-09-30 -> 2026-09-29 (1 year)
- Full 3 Years      : 2023-09-30 -> 2026-09-29
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nifty_trader.strategies.custom_strategies.ichimoku_fib_swing_strategy import (
    IchimokuFibConfig,
    compute_ichimoku,
)

DB_PATH = ROOT / "data" / "hermes_research" / "market_data.db"
OUT_DIR = ROOT.parent / "reports" / "backtests"
OUT_DIR.mkdir(parents=True, exist_ok=True)

WARMUP_START = "2023-03-01T00:00:00"
EVAL_START = pd.Timestamp("2023-09-30T00:00:00+00:00")
OOS_START = pd.Timestamp("2025-09-30T00:00:00+00:00")
EVAL_END = "2026-09-29T23:59:59+00:00"
LOT_SIZE = 75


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
    df["ts_ist"] = df["timestamp"].dt.tz_convert("Asia/Kolkata")
    return df


def resample_bars(df_5m: pd.DataFrame, tf: str) -> pd.DataFrame:
    if tf == "1H":
        mins = (df_5m["ts_ist"].dt.hour * 60 + df_5m["ts_ist"].dt.minute) - (9 * 60 + 15)
        bucket = (mins // 60).clip(lower=0)
        key = df_5m["ts_ist"].dt.date.astype(str) + "_H" + bucket.astype(str)
    elif tf == "4H":
        mins = (df_5m["ts_ist"].dt.hour * 60 + df_5m["ts_ist"].dt.minute) - (9 * 60 + 15)
        bucket = np.where(mins < 240, "0", "1")
        key = df_5m["ts_ist"].dt.date.astype(str) + "_4H" + pd.Series(bucket, index=df_5m.index)
    elif tf == "1D":
        key = df_5m["ts_ist"].dt.date.astype(str)
    else:
        raise ValueError(tf)

    return (
        df_5m.groupby(key, sort=False)
        .agg(
            timestamp=("timestamp", "last"),
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
        )
        .sort_values("timestamp")
        .reset_index(drop=True)
    )


def add_atr(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    out = df.copy()
    h = out["high"].astype(float)
    l = out["low"].astype(float)
    c_prev = out["close"].astype(float).shift(1)
    tr = pd.concat([(h - l).abs(), (h - c_prev).abs(), (l - c_prev).abs()], axis=1).max(axis=1)
    out["atr"] = tr.rolling(period).mean()
    return out


def add_htf_trend(df_1h: pd.DataFrame, df_htf: pd.DataFrame, prefix: str) -> pd.DataFrame:
    """Attach strictly causal HTF Ichimoku cloud & EMA trend onto 1H bars via merge_asof."""
    h = compute_ichimoku(df_htf, IchimokuFibConfig())
    h["ema20"] = h["close"].ewm(span=20, adjust=False).mean()
    h["ema50"] = h["close"].ewm(span=50, adjust=False).mean()
    h[f"{prefix}_bull"] = (h["close"] > h["cloud_top"]).astype(int)
    h[f"{prefix}_bear"] = (h["close"] < h["cloud_bottom"]).astype(int)
    h[f"{prefix}_ema_bull"] = (h["close"] > h["ema20"]).astype(int)
    h[f"{prefix}_ema_bear"] = (h["close"] < h["ema20"]).astype(int)
    h[f"{prefix}_ema20_50_bull"] = (h["ema20"] > h["ema50"]).astype(int)
    h[f"{prefix}_ema20_50_bear"] = (h["ema20"] < h["ema50"]).astype(int)
    cols = ["timestamp", f"{prefix}_bull", f"{prefix}_bear", f"{prefix}_ema_bull", f"{prefix}_ema_bear", f"{prefix}_ema20_50_bull", f"{prefix}_ema20_50_bear"]
    merged = pd.merge_asof(
        df_1h.sort_values("timestamp"),
        h[cols].sort_values("timestamp"),
        on="timestamp",
        direction="backward",
    )
    return merged


def run_variant(
    data: pd.DataFrame,
    df_5m_search: pd.DataFrame,
    *,
    pivot_l: int = 3,
    pivot_r: int = 3,
    min_swing_pts: float = 120.0,
    fib_min: float = 0.382,
    fib_max: float = 0.618,
    max_pivot_age: int = 80,
    require_chikou: bool = True,
    htf_mode: str = "none",  # none | 4h_cloud | 1d_cloud | 1d_ema20 | 4h_1d_ema
    min_cloud_pts: float = 0.0,
    max_atr_pts: float = 9999.0,
    require_break_prev: bool = False,
    require_tk_align: bool = False,
    require_wick_reject: bool = False,
    require_kijun_side: bool = False,
    min_body_ratio: float = 0.0,
    sl_pts: float = 50.0,
    tp_pts: float = 500.0,
    realism_gap_fill: bool = False,
    direction_filter: str = "BOTH",  # BOTH | LONG | SHORT
    cooldown_bars_after_sl: int = 0,
) -> dict[str, Any]:
    n = len(data)
    highs = data["high"].to_numpy(dtype=float)
    lows = data["low"].to_numpy(dtype=float)
    opens = data["open"].to_numpy(dtype=float)
    closes = data["close"].to_numpy(dtype=float)
    times = data["timestamp"].tolist()
    tenkan = data["tenkan"].to_numpy(dtype=float)
    kijun = data["kijun"].to_numpy(dtype=float)
    span_a = data["span_a"].to_numpy(dtype=float)
    span_b = data["span_b"].to_numpy(dtype=float)
    cloud_top = data["cloud_top"].to_numpy(dtype=float)
    cloud_bottom = data["cloud_bottom"].to_numpy(dtype=float)
    chikou_ref = data["chikou_ref_close"].to_numpy(dtype=float)
    atr = data["atr"].to_numpy(dtype=float)

    h4_bull = data["h4_bull"].to_numpy(dtype=float)
    h4_bear = data["h4_bear"].to_numpy(dtype=float)
    d1_bull = data["d1_bull"].to_numpy(dtype=float)
    d1_bear = data["d1_bear"].to_numpy(dtype=float)
    d1_ema_bull = data["d1_ema_bull"].to_numpy(dtype=float)
    d1_ema_bear = data["d1_ema_bear"].to_numpy(dtype=float)
    h4_ema20_50_bull = data["h4_ema20_50_bull"].to_numpy(dtype=float)
    h4_ema20_50_bear = data["h4_ema20_50_bear"].to_numpy(dtype=float)
    d1_ema20_50_bull = data["d1_ema20_50_bull"].to_numpy(dtype=float)
    d1_ema20_50_bear = data["d1_ema20_50_bear"].to_numpy(dtype=float)

    ts5 = df_5m_search["timestamp"].to_numpy()
    o5 = df_5m_search["open"].to_numpy(dtype=float)
    h5 = df_5m_search["high"].to_numpy(dtype=float)
    l5 = df_5m_search["low"].to_numpy(dtype=float)
    c5 = df_5m_search["close"].to_numpy(dtype=float)
    n5 = len(df_5m_search)

    last_sh_idx = last_sl_idx = None
    last_sh_px = last_sl_px = None
    used_long = used_short = None
    busy_until_idx = -1
    cooldown_until_1h = -1

    trades = []

    for i in range(n):
        p = i - pivot_r
        if p >= pivot_l:
            if highs[p] > np.max(highs[p - pivot_l : p]) and highs[p] >= np.max(highs[p : p + pivot_r + 1]):
                last_sh_idx = p
                last_sh_px = float(highs[p])
            if lows[p] < np.min(lows[p - pivot_l : p]) and lows[p] <= np.min(lows[p : p + pivot_r + 1]):
                last_sl_idx = p
                last_sl_px = float(lows[p])

        if i < cooldown_until_1h or i < 1:
            continue
        if np.isnan(span_a[i]) or np.isnan(span_b[i]) or np.isnan(tenkan[i]) or np.isnan(kijun[i]):
            continue
        if require_chikou and np.isnan(chikou_ref[i]):
            continue
        if not np.isnan(atr[i]) and atr[i] > max_atr_pts:
            continue
        if (cloud_top[i] - cloud_bottom[i]) < min_cloud_pts:
            continue

        sig_ts = pd.Timestamp(times[i])
        if sig_ts < EVAL_START:
            continue

        c_o, c_h, c_l, c_c = opens[i], highs[i], lows[i], closes[i]
        rng = max(1e-6, c_h - c_l)
        body_ratio = abs(c_c - c_o) / rng
        if body_ratio < min_body_ratio:
            continue

        # HTF gate
        htf_long_ok = htf_short_ok = True
        if htf_mode == "4h_cloud":
            htf_long_ok = h4_bull[i] == 1
            htf_short_ok = h4_bear[i] == 1
        elif htf_mode == "1d_cloud":
            htf_long_ok = d1_bull[i] == 1
            htf_short_ok = d1_bear[i] == 1
        elif htf_mode == "1d_ema20":
            htf_long_ok = d1_ema_bull[i] == 1
            htf_short_ok = d1_ema_bear[i] == 1
        elif htf_mode == "4h_1d_ema":
            htf_long_ok = (h4_ema20_50_bull[i] == 1) and (d1_ema20_50_bull[i] == 1)
            htf_short_ok = (h4_ema20_50_bear[i] == 1) and (d1_ema20_50_bear[i] == 1)

        bull_mom = (tenkan[i] >= kijun[i]) if require_tk_align else ((span_a[i] >= span_b[i]) or (tenkan[i] >= kijun[i]))
        bear_mom = (tenkan[i] <= kijun[i]) if require_tk_align else ((span_a[i] <= span_b[i]) or (tenkan[i] <= kijun[i]))

        ichi_bull = (c_c > cloud_top[i]) and bull_mom and ((not require_chikou) or (c_c > chikou_ref[i])) and htf_long_ok
        ichi_bear = (c_c < cloud_bottom[i]) and bear_mom and ((not require_chikou) or (c_c < chikou_ref[i])) and htf_short_ok

        if require_kijun_side:
            ichi_bull = ichi_bull and (c_c >= kijun[i])
            ichi_short_ok = (c_c <= kijun[i])
            ichi_bear = ichi_bear and ichi_short_ok

        entry_dir = None
        if direction_filter in ("BOTH", "LONG") and ichi_bull and last_sl_idx is not None and last_sh_idx is not None and last_sl_idx < last_sh_idx:
            leg = (last_sl_idx, last_sh_idx)
            s_rng = last_sh_px - last_sl_px
            if leg != used_long and (i - last_sh_idx) <= max_pivot_age and s_rng >= min_swing_pts:
                f_sh = last_sh_px - fib_min * s_rng
                f_dp = last_sh_px - fib_max * s_rng
                in_z = (c_l <= f_sh) and (c_h >= f_dp) and (c_c >= f_dp)
                wick_ok = (not require_wick_reject) or ((min(c_o, c_c) - c_l) / rng >= 0.35)
                brk_ok = (not require_break_prev) or (c_c > highs[i - 1])
                if in_z and (c_c > c_o) and wick_ok and brk_ok:
                    entry_dir = "LONG"
                    used_long = leg

        if entry_dir is None and direction_filter in ("BOTH", "SHORT") and ichi_bear and last_sh_idx is not None and last_sl_idx is not None and last_sh_idx < last_sl_idx:
            leg = (last_sh_idx, last_sl_idx)
            s_rng = last_sh_px - last_sl_px
            if leg != used_short and (i - last_sl_idx) <= max_pivot_age and s_rng >= min_swing_pts:
                f_sh = last_sl_px + fib_min * s_rng
                f_dp = last_sl_px + fib_max * s_rng
                in_z = (c_h >= f_sh) and (c_l <= f_dp) and (c_c <= f_dp)
                wick_ok = (not require_wick_reject) or ((c_h - max(c_o, c_c)) / rng >= 0.35)
                brk_ok = (not require_break_prev) or (c_c < lows[i - 1])
                if in_z and (c_c < c_o) and wick_ok and brk_ok:
                    entry_dir = "SHORT"
                    used_short = leg

        if entry_dir is None:
            continue

        entry_idx = int(np.searchsorted(ts5, np.datetime64(sig_ts.tz_convert("UTC").tz_localize(None)), side="right"))
        if entry_idx >= n5 or entry_idx <= busy_until_idx:
            continue

        entry_px = float(c_c)
        sl_px = entry_px - sl_pts if entry_dir == "LONG" else entry_px + sl_pts
        tp_px = entry_px + tp_pts if entry_dir == "LONG" else entry_px - tp_pts

        exit_idx = n5 - 1
        exit_px = float(c5[n5 - 1])
        reason = "EOP"

        for k in range(entry_idx, n5):
            if entry_dir == "LONG":
                if l5[k] <= sl_px:
                    exit_idx = k
                    exit_px = min(sl_px, o5[k]) if (realism_gap_fill and o5[k] < sl_px) else sl_px
                    reason = "SL"
                    break
                if h5[k] >= tp_px:
                    exit_idx = k
                    exit_px = tp_px
                    reason = "TP"
                    break
            else:
                if h5[k] >= sl_px:
                    exit_idx = k
                    exit_px = max(sl_px, o5[k]) if (realism_gap_fill and o5[k] > sl_px) else sl_px
                    reason = "SL"
                    break
                if l5[k] <= tp_px:
                    exit_idx = k
                    exit_px = tp_px
                    reason = "TP"
                    break

        pnl = (exit_px - entry_px) if entry_dir == "LONG" else (entry_px - exit_px)
        trades.append({
            "direction": entry_dir,
            "entry_time": sig_ts,
            "exit_time": pd.Timestamp(ts5[exit_idx], tz="UTC"),
            "entry_price": round(entry_px, 2),
            "exit_price": round(exit_px, 2),
            "reason": reason,
            "pnl_pts": round(pnl, 2),
            "is_oos": sig_ts >= OOS_START,
            "year": sig_ts.year,
        })
        busy_until_idx = exit_idx
        if reason == "SL" and cooldown_bars_after_sl > 0:
            cooldown_until_1h = i + cooldown_bars_after_sl

    def summ(sub: list[dict[str, Any]]) -> dict[str, Any]:
        cl = [t for t in sub if t["reason"] != "EOP"]
        if not cl:
            return {"n": 0, "w": 0, "wr": 0.0, "pts": 0.0, "pf": 0.0, "dd": 0.0, "mcl": 0}
        pts = [t["pnl_pts"] for t in cl]
        gw = sum(p for p in pts if p > 0)
        gl = abs(sum(p for p in pts if p < 0))
        eq = np.cumsum([0.0] + pts)
        dd = float(np.max(np.maximum.accumulate(eq) - eq))
        mcl = cur = 0
        for p in pts:
            if p < 0:
                cur += 1
                mcl = max(mcl, cur)
            else:
                cur = 0
        return {
            "n": len(cl),
            "w": sum(1 for p in pts if p > 0),
            "wr": round(sum(1 for p in pts if p > 0) / len(cl) * 100.0, 2),
            "pts": round(sum(pts), 1),
            "pf": round(gw / gl, 2) if gl > 0 else 99.0,
            "dd": round(dd, 1),
            "mcl": mcl,
        }

    return {
        "full": summ(trades),
        "is": summ([t for t in trades if not t["is_oos"]]),
        "oos": summ([t for t in trades if t["is_oos"]]),
        "trades": trades,
    }


def main() -> None:
    df_5m = load_nifty_5m()
    df_5m_search = df_5m.copy()
    df_5m_search["timestamp"] = df_5m_search["timestamp"].dt.tz_convert("UTC").dt.tz_localize(None)

    df_1h = add_atr(compute_ichimoku(resample_bars(df_5m, "1H"), IchimokuFibConfig()), 14)
    df_4h = resample_bars(df_5m, "4H")
    df_1d = resample_bars(df_5m, "1D")
    df_1h = add_htf_trend(df_1h, df_4h, "h4")
    df_1h = add_htf_trend(df_1h, df_1d, "d1")

    experiments = [
        ("0_Baseline_p4_std",       dict(pivot_l=4, pivot_r=4, min_swing_pts=150, max_pivot_age=100)),
        ("1_Pivot3_min120",         dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80)),
        ("2_P3_HTF_4H_Cloud",       dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, htf_mode="4h_cloud")),
        ("3_P3_HTF_1D_Cloud",       dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, htf_mode="1d_cloud")),
        ("4_P3_HTF_1D_EMA20",       dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, htf_mode="1d_ema20")),
        ("5_P3_HTF_4H_1D_EMA",      dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, htf_mode="4h_1d_ema")),
        ("6_P3_MinCloud_40",        dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, min_cloud_pts=40)),
        ("7_P3_MinCloud_60",        dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, min_cloud_pts=60)),
        ("8_P3_MaxATR_100",         dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, max_atr_pts=100)),
        ("9_P3_MaxATR_85",          dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, max_atr_pts=85)),
        ("10_P3_TK_Align",          dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, require_tk_align=True)),
        ("11_P3_Kijun_Side",        dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, require_kijun_side=True)),
        ("12_P3_BreakPrev",         dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, require_break_prev=True)),
        ("13_P3_WickReject",        dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, require_wick_reject=True)),
        ("14_P3_Cooldown6",         dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, cooldown_bars_after_sl=6)),
        ("15_P3_Cooldown12",        dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, cooldown_bars_after_sl=12)),
        ("16_P3_Combo_HTF4H_ATR95", dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, htf_mode="4h_cloud", max_atr_pts=95, cooldown_bars_after_sl=6)),
        ("17_P3_Combo_TK_Cld40",    dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, require_tk_align=True, min_cloud_pts=40)),
        ("18_P3_Combo_D1E_Kijun",   dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, htf_mode="1d_ema20", require_kijun_side=True)),
        ("19_P3_Combo_Best_Clean",  dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, htf_mode="4h_cloud", require_kijun_side=True, cooldown_bars_after_sl=6)),
        ("20_P3_NoChikou_TK",       dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, require_chikou=False, require_tk_align=True)),
        ("21_P3_GapRealistic",      dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, realism_gap_fill=True)),
        ("22_P3_Cld40_CD6_Gap",     dict(pivot_l=3, pivot_r=3, min_swing_pts=120, max_pivot_age=80, min_cloud_pts=40, cooldown_bars_after_sl=6, realism_gap_fill=True)),
    ]

    print(f"{'Experiment':<26} | {'FULL (3Y)':<29} | {'IS (2Y)':<22} | {'OOS (1Y)':<20}")
    print(f"{'':<26} | {'N':>3} {'W':>2} {'WR%':>6} {'NetPts':>8} {'PF':>5} {'DD':>6} | {'N':>3} {'W':>2} {'Pts':>7} {'PF':>5} | {'N':>3} {'W':>2} {'Pts':>7} {'PF':>5}")
    print("-" * 116)

    results = {}
    for name, kw in experiments:
        res = run_variant(df_1h, df_5m_search, **kw)
        results[name] = res
        f, ins, oos = res["full"], res["is"], res["oos"]
        print(
            f"{name:<26} | {f['n']:>3} {f['w']:>2} {f['wr']:>5.1f}% {f['pts']:>8.0f} {f['pf']:>5.2f} {f['dd']:>6.0f} "
            f"| {ins['n']:>3} {ins['w']:>2} {ins['pts']:>7.0f} {ins['pf']:>5.2f} "
            f"| {oos['n']:>3} {oos['w']:>2} {oos['pts']:>7.0f} {oos['pf']:>5.2f}"
        )

    out_path = OUT_DIR / "ichimoku_fib_1h_ablation.json"
    summary_only = {k: {"full": v["full"], "is": v["is"], "oos": v["oos"]} for k, v in results.items()}
    out_path.write_text(json.dumps(summary_only, indent=2), encoding="utf-8")
    print(f"\nSaved ablation summary to: {out_path}")


if __name__ == "__main__":
    main()
