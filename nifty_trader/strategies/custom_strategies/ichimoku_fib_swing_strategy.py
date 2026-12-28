"""
Ichimoku Cloud + Fibonacci Retracement Swing Trading Strategy.

Fixed Risk Rules:
- Stop Loss: 50 index points (fixed, NO trailing stop loss)
- Take Profit: 500 index points (fixed 1:10 Risk-to-Reward)
- Style: Swing trading (multi-day holds allowed until SL or TP is hit)
- No lookahead bias: Ichimoku spans and swing pivots are computed strictly causally.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class IchimokuFibConfig:
    """Configuration for Ichimoku Cloud + Fibonacci Retracement Swing Strategy."""

    # Ichimoku parameters (standard 9, 26, 52, 26)
    conversion_period: int = 9
    base_period: int = 26
    span_b_period: int = 52
    displacement: int = 26

    # Fibonacci swing retracement parameters (v2 tuned on 2Y IS, verified on 1Y OOS)
    pivot_left: int = 3
    pivot_right: int = 3
    fib_entry_min: float = 0.382  # Shallowest retracement allowed
    fib_entry_max: float = 0.618  # Deepest retracement allowed
    min_swing_pts: float = 120.0  # Minimum impulse leg size in index points
    max_pivot_age_bars: int = 80  # Expire stale swing legs

    # Fixed risk rules (locked per spec)
    stop_loss_pts: float = 50.0
    take_profit_pts: float = 500.0
    trailing_sl_pts: Optional[float] = None  # Explicitly disabled

    # Signal confirmation toggles (v2 structural improvements)
    require_chikou_confirm: bool = True
    require_cloud_color: bool = False  # If False, either cloud color or TK alignment passes
    require_reversal_candle: bool = True
    require_kijun_side: bool = True  # Close >= Kijun (long) / <= Kijun (short)
    min_rejection_wick_ratio: float = 0.35  # Lower wick >=35% (long) / upper wick >=35% (short)
    max_atr_pts: Optional[float] = 100.0  # Skip ultra-volatile 1H bars where 50pt SL is noise
    atr_period: int = 14
    cooldown_bars_after_sl: int = 0  # Optional cooldown after a stop loss (in 1H bars)


def compute_ichimoku(df: pd.DataFrame, cfg: IchimokuFibConfig) -> pd.DataFrame:
    """Compute causal Ichimoku Kinko Hyo indicators aligned to the active bar.

    `span_a_active` and `span_b_active` represent the cloud currently BELOW/ABOVE
    price at bar `i` (i.e., computed `displacement - 1` bars earlier and plotted at `i`).
    """
    out = df.copy()
    high = out["high"].astype(float)
    low = out["low"].astype(float)
    close = out["close"].astype(float)

    tenkan = (high.rolling(cfg.conversion_period).max() + low.rolling(cfg.conversion_period).min()) / 2.0
    kijun = (high.rolling(cfg.base_period).max() + low.rolling(cfg.base_period).min()) / 2.0
    span_a_raw = (tenkan + kijun) / 2.0
    span_b_raw = (high.rolling(cfg.span_b_period).max() + low.rolling(cfg.span_b_period).min()) / 2.0

    shift = max(0, cfg.displacement - 1)
    # Active cloud at bar i comes from (i - shift) — strictly causal, zero lookahead!
    span_a_active = span_a_raw.shift(shift)
    span_b_active = span_b_raw.shift(shift)

    # Chikou span at bar i is current close compared against close from `shift` bars ago
    chikou_ref_close = close.shift(shift)

    # 14-period ATR for volatility regime filtering
    prev_close = close.shift(1)
    tr = pd.concat([(high - low).abs(), (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    atr = tr.rolling(cfg.atr_period).mean()

    out["tenkan"] = tenkan
    out["kijun"] = kijun
    out["span_a"] = span_a_active
    out["span_b"] = span_b_active
    out["cloud_top"] = np.maximum(span_a_active, span_b_active)
    out["cloud_bottom"] = np.minimum(span_a_active, span_b_active)
    out["chikou_ref_close"] = chikou_ref_close
    out["atr"] = atr
    return out


def generate_signals(df: pd.DataFrame, cfg: IchimokuFibConfig = IchimokuFibConfig()) -> list[dict[str, Any]]:
    """Generate causal BUY/SELL swing signals from Ichimoku Cloud + Fib Retracement.

    Confirmed swing highs/lows are only registered once `pivot_right` subsequent bars
    have closed, eliminating all lookahead bias.
    """
    data = compute_ichimoku(df, cfg).reset_index(drop=True)
    n = len(data)
    if n < max(cfg.span_b_period, cfg.displacement) + cfg.pivot_left + cfg.pivot_right + 5:
        return []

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
    atr_arr = data["atr"].to_numpy(dtype=float)

    pl = max(1, cfg.pivot_left)
    pr = max(1, cfg.pivot_right)

    last_sh_idx: Optional[int] = None
    last_sh_px: Optional[float] = None
    last_sl_idx: Optional[int] = None
    last_sl_px: Optional[float] = None

    used_long_leg: Optional[tuple[int, int]] = None
    used_short_leg: Optional[tuple[int, int]] = None

    signals: list[dict[str, Any]] = []

    for i in range(n):
        # 1. Causally confirm pivot at index p = i - pr (only visible at bar i)
        p = i - pr
        if p >= pl:
            win_h = highs[p - pl : p + pr + 1]
            win_l = lows[p - pl : p + pr + 1]
            if highs[p] >= np.max(win_h) and np.sum(win_h == highs[p]) >= 1:
                # Strict peak relative to left side to avoid flat-top spam
                if highs[p] > np.max(highs[p - pl : p]):
                    last_sh_idx = p
                    last_sh_px = float(highs[p])
            if lows[p] <= np.min(win_l) and np.sum(win_l == lows[p]) >= 1:
                if lows[p] < np.min(lows[p - pl : p]):
                    last_sl_idx = p
                    last_sl_px = float(lows[p])

        # Skip until Ichimoku is fully warmed up
        if np.isnan(span_a[i]) or np.isnan(span_b[i]) or np.isnan(tenkan[i]) or np.isnan(kijun[i]):
            continue
        if cfg.require_chikou_confirm and np.isnan(chikou_ref[i]):
            continue
        if cfg.max_atr_pts is not None and not np.isnan(atr_arr[i]) and atr_arr[i] > cfg.max_atr_pts:
            continue

        c_open = opens[i]
        c_high = highs[i]
        c_low = lows[i]
        c_close = closes[i]
        c_range = max(1e-6, c_high - c_low)

        # 2. Ichimoku trend regime
        bull_cloud_pos = c_close > cloud_top[i]
        bear_cloud_pos = c_close < cloud_bottom[i]

        if cfg.require_cloud_color:
            bull_momentum = span_a[i] >= span_b[i]
            bear_momentum = span_a[i] <= span_b[i]
        else:
            bull_momentum = (span_a[i] >= span_b[i]) or (tenkan[i] >= kijun[i])
            bear_momentum = (span_a[i] <= span_b[i]) or (tenkan[i] <= kijun[i])

        bull_chikou = (not cfg.require_chikou_confirm) or (c_close > chikou_ref[i])
        bear_chikou = (not cfg.require_chikou_confirm) or (c_close < chikou_ref[i])

        ichi_bull = bull_cloud_pos and bull_momentum and bull_chikou
        ichi_bear = bear_cloud_pos and bear_momentum and bear_chikou

        if cfg.require_kijun_side:
            ichi_bull = ichi_bull and (c_close >= kijun[i])
            ichi_bear = ichi_bear and (c_close <= kijun[i])

        # 3. Bullish Fib Retracement: swing_low -> swing_high impulse (last_sl < last_sh)
        if ichi_bull and last_sl_idx is not None and last_sh_idx is not None and last_sl_idx < last_sh_idx:
            leg_id = (last_sl_idx, last_sh_idx)
            age = i - last_sh_idx
            swing_range = float(last_sh_px) - float(last_sl_px)
            if leg_id != used_long_leg and age <= cfg.max_pivot_age_bars and swing_range >= cfg.min_swing_pts:
                fib_shallow = float(last_sh_px) - cfg.fib_entry_min * swing_range
                fib_deep = float(last_sh_px) - cfg.fib_entry_max * swing_range
                in_zone = (c_low <= fib_shallow) and (c_high >= fib_deep) and (c_close >= fib_deep)
                candle_ok = (not cfg.require_reversal_candle) or (c_close > c_open)
                wick_ok = (cfg.min_rejection_wick_ratio <= 0.0) or (
                    (min(c_open, c_close) - c_low) / c_range >= cfg.min_rejection_wick_ratio
                )
                if in_zone and candle_ok and wick_ok:
                    entry = float(c_close)
                    signals.append({
                        "direction": "LONG",
                        "signal_time": times[i],
                        "entry_price": round(entry, 2),
                        "sl_price": round(entry - cfg.stop_loss_pts, 2),
                        "tp_price": round(entry + cfg.take_profit_pts, 2),
                        "swing_low": round(float(last_sl_px), 2),
                        "swing_high": round(float(last_sh_px), 2),
                        "swing_range": round(swing_range, 2),
                        "fib_zone": f"{fib_deep:.1f} - {fib_shallow:.1f}",
                        "retrace_pct": round((float(last_sh_px) - c_low) / swing_range * 100.0, 1),
                        "cloud_top": round(float(cloud_top[i]), 2),
                        "cloud_bottom": round(float(cloud_bottom[i]), 2),
                        "tenkan": round(float(tenkan[i]), 2),
                        "kijun": round(float(kijun[i]), 2),
                    })
                    used_long_leg = leg_id

        # 4. Bearish Fib Retracement: swing_high -> swing_low impulse (last_sh < last_sl)
        if ichi_bear and last_sh_idx is not None and last_sl_idx is not None and last_sh_idx < last_sl_idx:
            leg_id = (last_sh_idx, last_sl_idx)
            age = i - last_sl_idx
            swing_range = float(last_sh_px) - float(last_sl_px)
            if leg_id != used_short_leg and age <= cfg.max_pivot_age_bars and swing_range >= cfg.min_swing_pts:
                fib_shallow = float(last_sl_px) + cfg.fib_entry_min * swing_range
                fib_deep = float(last_sl_px) + cfg.fib_entry_max * swing_range
                in_zone = (c_high >= fib_shallow) and (c_low <= fib_deep) and (c_close <= fib_deep)
                candle_ok = (not cfg.require_reversal_candle) or (c_close < c_open)
                wick_ok = (cfg.min_rejection_wick_ratio <= 0.0) or (
                    (c_high - max(c_open, c_close)) / c_range >= cfg.min_rejection_wick_ratio
                )
                if in_zone and candle_ok and wick_ok:
                    entry = float(c_close)
                    signals.append({
                        "direction": "SHORT",
                        "signal_time": times[i],
                        "entry_price": round(entry, 2),
                        "sl_price": round(entry + cfg.stop_loss_pts, 2),
                        "tp_price": round(entry - cfg.take_profit_pts, 2),
                        "swing_low": round(float(last_sl_px), 2),
                        "swing_high": round(float(last_sh_px), 2),
                        "swing_range": round(swing_range, 2),
                        "fib_zone": f"{fib_shallow:.1f} - {fib_deep:.1f}",
                        "retrace_pct": round((c_high - float(last_sl_px)) / swing_range * 100.0, 1),
                        "cloud_top": round(float(cloud_top[i]), 2),
                        "cloud_bottom": round(float(cloud_bottom[i]), 2),
                        "tenkan": round(float(tenkan[i]), 2),
                        "kijun": round(float(kijun[i]), 2),
                    })
                    used_short_leg = leg_id

    return signals
