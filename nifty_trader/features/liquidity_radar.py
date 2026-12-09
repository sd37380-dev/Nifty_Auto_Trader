"""
Predictive Institutional Liquidity Radar & Pattern-Confirmed BUY/SELL Signal Engine.

Purpose:
  Finds resting liquidity zones BEFORE price arrives there, tracks proximity as
  price approaches, and emits BUY / SELL signals when price reaches/sweeps a
  liquidity zone AND forms a Single-Candle, 2-Candle, or 3-Candle bullish or
  bearish reversal/continuation pattern.

Best Institutional Liquidity Detection Rules (ATR & Timeframe Adaptive):
  1. Equal Highs (EQH -> Buy-Side Liquidity BSL) & Equal Lows (EQL -> Sell-Side Liquidity SSL)
  2. Untested Structural Highs/Lows (PDH, PDL, 2D-High, 2D-Low, Major Swing Pools)
  3. Fair Value Gaps (FVG / Imbalance Liquidity Voids remaining unfilled)
  4. Unmitigated Institutional Order Blocks (Last opposite candle before strong >= 1.4x ATR displacement)
  5. Long-Wick 50% Equilibrium & Optional Option-Chain OI Walls (Max CE / Max PE)
"""

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from nifty_trader.core.paths import PROJECT_ROOT
from nifty_trader.features.candle_patterns import identify_candle_patterns


IST_TZ = timezone(timedelta(hours=5, minutes=30))
DEFAULT_CALIBRATION_PATH: Path = PROJECT_ROOT / "data" / "market" / "liquidity_calibration.json"

DEFAULT_CALIBRATION: Dict[str, Any] = {
    "version": 1,
    "w_zone_test": 1.0,
    "w_candle_pattern": 1.0,
    "w_market_behavior": 1.0,
    "w_volume_flow": 1.0,
    "w_pool_magnet": 1.0,
    "range_revert_bonus": 7.0,
    "trend_synergy_bonus": 5.0,
    "chop_dampen": 0.65,
    "htf_ema50_weight": 6.0,
    "bias_adj": 0.0,
    "min_confidence_gate": 55.0,
    "inv_atr_buffer": 0.25,
    "target_max_atr": 2.4,
    "logistic_scale": 22.0,
}

_CALIB_CACHE: Dict[str, Any] = {"mtime": None, "data": None}


def load_active_calibration(calib_path: Optional[Path] = None) -> Dict[str, Any]:
    """Loads persisted self-improved calibration weights (cached by file mtime)."""
    p = Path(calib_path) if calib_path else DEFAULT_CALIBRATION_PATH
    out = dict(DEFAULT_CALIBRATION)
    try:
        if p.exists():
            mt = p.stat().st_mtime
            if calib_path is None and _CALIB_CACHE["mtime"] == mt and _CALIB_CACHE["data"]:
                return dict(_CALIB_CACHE["data"])
            raw = json.loads(p.read_text(encoding="utf-8"))
            params = raw.get("active_params") if isinstance(raw, dict) and isinstance(raw.get("active_params"), dict) else raw
            if isinstance(params, dict):
                for k, dv in DEFAULT_CALIBRATION.items():
                    if k in params and params[k] is not None:
                        out[k] = int(params[k]) if k == "version" else float(params[k])
            if calib_path is None:
                _CALIB_CACHE["mtime"] = mt
                _CALIB_CACHE["data"] = dict(out)
    except Exception:
        pass
    return out

_LIQ_TF_PROFILES: Dict[str, Dict[str, Any]] = {
    "1m":  {"mode": "INTRADAY_SCALP",   "pivot_lr": 2, "eq_atr": 0.40, "zone_atr": 0.45, "sweep_atr": 0.85, "ob_disp_atr": 1.30, "fvg_min_atr": 0.20, "lookback": 200},
    "2m":  {"mode": "INTRADAY_SCALP",   "pivot_lr": 2, "eq_atr": 0.42, "zone_atr": 0.46, "sweep_atr": 0.85, "ob_disp_atr": 1.30, "fvg_min_atr": 0.20, "lookback": 200},
    "3m":  {"mode": "INTRADAY_SCALP",   "pivot_lr": 2, "eq_atr": 0.42, "zone_atr": 0.48, "sweep_atr": 0.90, "ob_disp_atr": 1.35, "fvg_min_atr": 0.22, "lookback": 200},
    "5m":  {"mode": "INTRADAY",         "pivot_lr": 3, "eq_atr": 0.45, "zone_atr": 0.50, "sweep_atr": 0.95, "ob_disp_atr": 1.40, "fvg_min_atr": 0.25, "lookback": 220},
    "15m": {"mode": "INTRADAY",         "pivot_lr": 3, "eq_atr": 0.48, "zone_atr": 0.55, "sweep_atr": 1.00, "ob_disp_atr": 1.45, "fvg_min_atr": 0.25, "lookback": 180},
    "30m": {"mode": "INTRADAY_SWING",   "pivot_lr": 3, "eq_atr": 0.50, "zone_atr": 0.60, "sweep_atr": 1.05, "ob_disp_atr": 1.50, "fvg_min_atr": 0.28, "lookback": 160},
    "60m": {"mode": "SWING",            "pivot_lr": 4, "eq_atr": 0.55, "zone_atr": 0.65, "sweep_atr": 1.15, "ob_disp_atr": 1.50, "fvg_min_atr": 0.30, "lookback": 150},
    "1h":  {"mode": "SWING",            "pivot_lr": 4, "eq_atr": 0.55, "zone_atr": 0.65, "sweep_atr": 1.15, "ob_disp_atr": 1.50, "fvg_min_atr": 0.30, "lookback": 150},
    "4h":  {"mode": "SWING",            "pivot_lr": 4, "eq_atr": 0.60, "zone_atr": 0.72, "sweep_atr": 1.25, "ob_disp_atr": 1.55, "fvg_min_atr": 0.32, "lookback": 130},
    "1d":  {"mode": "POSITIONAL_SWING", "pivot_lr": 4, "eq_atr": 0.65, "zone_atr": 0.80, "sweep_atr": 1.35, "ob_disp_atr": 1.60, "fvg_min_atr": 0.35, "lookback": 180},
    "1w":  {"mode": "POSITIONAL_SWING", "pivot_lr": 4, "eq_atr": 0.70, "zone_atr": 0.85, "sweep_atr": 1.40, "ob_disp_atr": 1.65, "fvg_min_atr": 0.35, "lookback": 120},
    "1wk": {"mode": "POSITIONAL_SWING", "pivot_lr": 4, "eq_atr": 0.70, "zone_atr": 0.85, "sweep_atr": 1.40, "ob_disp_atr": 1.65, "fvg_min_atr": 0.35, "lookback": 120},
}


def get_timeframe_liq_profile(timeframe: str = "5m") -> Dict[str, Any]:
    """Returns adaptive Liquidity Radar parameters for the given timeframe."""
    k = str(timeframe or "5m").strip().lower()
    return dict(_LIQ_TF_PROFILES.get(k, _LIQ_TF_PROFILES["5m"]))


def _compute_atr(candles: Sequence[Dict[str, Any]]) -> float:
    if not candles:
        return 0.0
    trs: List[float] = []
    for i, c in enumerate(candles):
        h = float(c["high"])
        l = float(c["low"])
        if i == 0:
            trs.append(max(0.0, h - l))
        else:
            pc = float(candles[i - 1]["close"])
            trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    tail = trs[-14:] if len(trs) >= 14 else trs
    atr = sum(tail) / max(1, len(tail))
    last_close = max(1.0, float(candles[-1]["close"]))
    return max(atr, last_close * 0.0005)


def _compute_daily_matrix(candles: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Computes PDH, PDL, PDC, 2D-High, 2D-Low and opening gap from candle timestamps."""
    day_bars: Dict[str, Dict[str, float]] = {}
    day_order: List[str] = []
    for c in candles:
        t_sec = int(c.get("time") or 0)
        d_key = datetime.fromtimestamp(t_sec, tz=IST_TZ).strftime("%Y-%m-%d")
        hi, lo, op, cl = float(c["high"]), float(c["low"]), float(c["open"]), float(c["close"])
        if d_key not in day_bars:
            day_bars[d_key] = {"open": op, "high": hi, "low": lo, "close": cl}
            day_order.append(d_key)
        else:
            day_bars[d_key]["high"] = max(day_bars[d_key]["high"], hi)
            day_bars[d_key]["low"] = min(day_bars[d_key]["low"], lo)
            day_bars[d_key]["close"] = cl

    if not day_order:
        return {}
    today = day_bars[day_order[-1]]
    yest = day_bars[day_order[-2]] if len(day_order) >= 2 else None
    d2 = day_bars[day_order[-3]] if len(day_order) >= 3 else None

    pdh = yest["high"] if yest else today["high"]
    pdl = yest["low"] if yest else today["low"]
    pdc = yest["close"] if yest else today["open"]
    two_d_high = max(pdh, d2["high"]) if d2 else pdh
    two_d_low = min(pdl, d2["low"]) if d2 else pdl
    gap_high = max(today["open"], pdc)
    gap_low = min(today["open"], pdc)
    is_gap_filled = today["low"] <= pdc <= today["high"]

    return {
        "has_prior_day": yest is not None,
        "pdh": round(pdh, 2),
        "pdl": round(pdl, 2),
        "pdc": round(pdc, 2),
        "today_open": round(today["open"], 2),
        "two_day_high": round(two_d_high, 2),
        "two_day_low": round(two_d_low, 2),
        "gap_high": round(gap_high, 2),
        "gap_low": round(gap_low, 2),
        "is_gap_filled": is_gap_filled,
    }


def _find_equal_highs_lows(
    candles: Sequence[Dict[str, Any]],
    profile: Dict[str, Any],
    atr: float,
) -> List[Dict[str, Any]]:
    """Detects Equal Highs (BSL) & Equal Lows (SSL) where retail stop-losses accumulate."""
    n = len(candles)
    lr = min(int(profile["pivot_lr"]), max(2, (n - 2) // 5))
    start_idx = max(0, n - int(profile["lookback"]))
    eq_tol = atr * float(profile["eq_atr"])
    half_z = atr * float(profile["zone_atr"]) * 0.45

    swing_highs: List[Dict[str, Any]] = []
    swing_lows: List[Dict[str, Any]] = []
    for i in range(start_idx + lr, n - lr):
        hi = float(candles[i]["high"])
        lo = float(candles[i]["low"])
        if all(float(candles[j]["high"]) <= hi for j in range(i - lr, i + lr + 1) if j != i):
            swing_highs.append({"idx": i, "price": hi, "time": candles[i].get("time", i)})
        if all(float(candles[j]["low"]) >= lo for j in range(i - lr, i + lr + 1) if j != i):
            swing_lows.append({"idx": i, "price": lo, "time": candles[i].get("time", i)})

    pools: List[Dict[str, Any]] = []

    # Group swing highs within eq_tol -> Equal Highs (BSL)
    used_h = set()
    for a_i, sh in enumerate(swing_highs):
        if a_i in used_h:
            continue
        grp = [sh]
        for b_i in range(a_i + 1, len(swing_highs)):
            if b_i in used_h:
                continue
            if abs(swing_highs[b_i]["price"] - sh["price"]) <= eq_tol:
                grp.append(swing_highs[b_i])
                used_h.add(b_i)
        if len(grp) >= 2:
            used_h.add(a_i)
            hi_top = max(x["price"] for x in grp)
            hi_bot = min(x["price"] for x in grp)
            anchor_idx = max(x["idx"] for x in grp)
            # Check if cleanly broken above afterward
            post_max_close = max((float(candles[k]["close"]) for k in range(anchor_idx + 1, n)), default=hi_top - 1)
            swept_broken = post_max_close > hi_top + half_z
            if not swept_broken or (n - 1 - anchor_idx) <= 18:
                pools.append({
                    "kind": "EQH_BSL",
                    "side": "BSL",
                    "bias": "BEARISH",
                    "label": f"EQH BSL ({len(grp)}x)",
                    "zone_low": round(hi_bot - half_z * 0.6, 2),
                    "zone_high": round(hi_top + half_z * 0.6, 2),
                    "anchor_price": round((hi_bot + hi_top) / 2.0, 2),
                    "created_idx": anchor_idx,
                    "created_time": grp[-1]["time"],
                    "touches": len(grp),
                    "strength": (3.2 + 0.5 * len(grp)) if not swept_broken else 2.2,
                })

    # Group swing lows within eq_tol -> Equal Lows (SSL)
    used_l = set()
    for a_i, sl in enumerate(swing_lows):
        if a_i in used_l:
            continue
        grp = [sl]
        for b_i in range(a_i + 1, len(swing_lows)):
            if b_i in used_l:
                continue
            if abs(swing_lows[b_i]["price"] - sl["price"]) <= eq_tol:
                grp.append(swing_lows[b_i])
                used_l.add(b_i)
        if len(grp) >= 2:
            used_l.add(a_i)
            lo_top = max(x["price"] for x in grp)
            lo_bot = min(x["price"] for x in grp)
            anchor_idx = max(x["idx"] for x in grp)
            post_min_close = min((float(candles[k]["close"]) for k in range(anchor_idx + 1, n)), default=lo_bot + 1)
            swept_broken = post_min_close < lo_bot - half_z
            if not swept_broken or (n - 1 - anchor_idx) <= 18:
                pools.append({
                    "kind": "EQL_SSL",
                    "side": "SSL",
                    "bias": "BULLISH",
                    "label": f"EQL SSL ({len(grp)}x)",
                    "zone_low": round(lo_bot - half_z * 0.6, 2),
                    "zone_high": round(lo_top + half_z * 0.6, 2),
                    "anchor_price": round((lo_bot + lo_top) / 2.0, 2),
                    "created_idx": anchor_idx,
                    "created_time": grp[-1]["time"],
                    "touches": len(grp),
                    "strength": (3.2 + 0.5 * len(grp)) if not swept_broken else 2.2,
                })

    return pools


def _find_fvg_and_order_blocks(
    candles: Sequence[Dict[str, Any]],
    profile: Dict[str, Any],
    atr: float,
) -> List[Dict[str, Any]]:
    """Detects unfilled Fair Value Gaps (FVG) & unmitigated Institutional Order Blocks (OB)."""
    n = len(candles)
    if n < 5:
        return []
    start_idx = max(2, n - int(profile["lookback"]))
    fvg_min = atr * float(profile["fvg_min_atr"])
    disp_min = atr * float(profile["ob_disp_atr"])
    pools: List[Dict[str, Any]] = []

    for i in range(start_idx, n):
        c0 = candles[i - 2]
        c1 = candles[i - 1]
        c2 = candles[i]

        # 1. Bullish FVG (c0.high < c2.low) -> resting demand imbalance below price
        bull_gap = float(c2["low"]) - float(c0["high"])
        if bull_gap >= fvg_min and float(c1["close"]) > float(c1["open"]):
            fvg_lo = float(c0["high"])
            fvg_hi = float(c2["low"])
            # Check whether a later bar already completely filled down through fvg_lo
            invalidated = any(float(candles[k]["close"]) < fvg_lo - atr * 0.25 for k in range(i + 1, n))
            if not invalidated:
                pools.append({
                    "kind": "BULL_FVG",
                    "side": "SSL",
                    "bias": "BULLISH",
                    "label": "Bullish FVG Pool",
                    "zone_low": round(fvg_lo, 2),
                    "zone_high": round(fvg_hi, 2),
                    "anchor_price": round((fvg_lo + fvg_hi) / 2.0, 2),
                    "created_idx": i,
                    "created_time": c1.get("time", i - 1),
                    "touches": 1,
                    "strength": 2.8,
                })

        # 2. Bearish FVG (c0.low > c2.high) -> resting supply imbalance above price
        bear_gap = float(c0["low"]) - float(c2["high"])
        if bear_gap >= fvg_min and float(c1["close"]) < float(c1["open"]):
            fvg_hi = float(c0["low"])
            fvg_lo = float(c2["high"])
            invalidated = any(float(candles[k]["close"]) > fvg_hi + atr * 0.25 for k in range(i + 1, n))
            if not invalidated:
                pools.append({
                    "kind": "BEAR_FVG",
                    "side": "BSL",
                    "bias": "BEARISH",
                    "label": "Bearish FVG Pool",
                    "zone_low": round(fvg_lo, 2),
                    "zone_high": round(fvg_hi, 2),
                    "anchor_price": round((fvg_lo + fvg_hi) / 2.0, 2),
                    "created_idx": i,
                    "created_time": c1.get("time", i - 1),
                    "touches": 1,
                    "strength": 2.8,
                })

        # 3. Order Blocks: last opposite candle (i-1) before explosive displacement candle (i)
        c1_op, c1_cl, c1_hi, c1_lo = float(c1["open"]), float(c1["close"]), float(c1["high"]), float(c1["low"])
        c2_op, c2_cl = float(c2["open"]), float(c2["close"])
        c2_body = abs(c2_cl - c2_op)
        if c2_body >= disp_min:
            # Bullish OB: bearish c1 followed by large bullish c2 closing above c1 high
            if c1_cl <= c1_op and c2_cl > c2_op and c2_cl > c1_hi:
                ob_lo, ob_hi = c1_lo, max(c1_op, c1_cl)
                broken = any(float(candles[k]["close"]) < ob_lo - atr * 0.25 for k in range(i + 1, n))
                if not broken:
                    pools.append({
                        "kind": "BULL_OB",
                        "side": "SSL",
                        "bias": "BULLISH",
                        "label": "Bullish Order Block",
                        "zone_low": round(ob_lo, 2),
                        "zone_high": round(ob_hi, 2),
                        "anchor_price": round((ob_lo + ob_hi) / 2.0, 2),
                        "created_idx": i,
                        "created_time": c1.get("time", i - 1),
                        "touches": 1,
                        "strength": 3.1,
                    })
            # Bearish OB: bullish c1 followed by large bearish c2 closing below c1 low
            elif c1_cl >= c1_op and c2_cl < c2_op and c2_cl < c1_lo:
                ob_hi, ob_lo = c1_hi, min(c1_op, c1_cl)
                broken = any(float(candles[k]["close"]) > ob_hi + atr * 0.25 for k in range(i + 1, n))
                if not broken:
                    pools.append({
                        "kind": "BEAR_OB",
                        "side": "BSL",
                        "bias": "BEARISH",
                        "label": "Bearish Order Block",
                        "zone_low": round(ob_lo, 2),
                        "zone_high": round(ob_hi, 2),
                        "anchor_price": round((ob_lo + ob_hi) / 2.0, 2),
                        "created_idx": i,
                        "created_time": c1.get("time", i - 1),
                        "touches": 1,
                        "strength": 3.1,
                    })

    return pools


def detect_liquidity_radar(
    candles: Sequence[Dict[str, Any]],
    timeframe: str = "5m",
    oi_walls: Optional[Dict[str, float]] = None,
    max_zones: int = 8,
    signal_lookback_bars: int = 40,
    calibration: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Identifies predictive institutional Liquidity Zones (BEFORE price reaches them),
    computes proximity radar (nearest BSL above & nearest SSL below spot), and
    emits confirmed BUY / SELL signals whenever price arrives at a zone AND prints
    any Single, 2-Candle, or 3-Candle bullish/bearish pattern.
    """
    profile = get_timeframe_liq_profile(timeframe)
    if not candles or len(candles) < 8:
        return {
            "timeframe": str(timeframe or "5m").upper(),
            "mode": profile["mode"],
            "atr": 0.0,
            "zones": [],
            "bsl_zones": [],
            "ssl_zones": [],
            "signals": [],
            "latest_signal": None,
            "nearest_bsl": None,
            "nearest_ssl": None,
            "daily_matrix": {},
        }

    n = len(candles)
    atr = _compute_atr(candles)
    last_close = float(candles[-1]["close"])
    half_z = atr * float(profile["zone_atr"]) * 0.55
    daily = _compute_daily_matrix(candles)

    raw_zones: List[Dict[str, Any]] = []
    raw_zones.extend(_find_equal_highs_lows(candles, profile, atr))
    raw_zones.extend(_find_fvg_and_order_blocks(candles, profile, atr))

    # Structural daily liquidity pools (PDH/PDL, 2D-High/2D-Low) only when prior day data exists
    if daily and daily.get("has_prior_day"):
        for key, side, bias, label, strg in (
            ("two_day_high", "BSL", "BEARISH", "2D-High BSL Pool", 3.5),
            ("pdh", "BSL", "BEARISH", "PDH Liquidity Pool", 3.1),
            ("two_day_low", "SSL", "BULLISH", "2D-Low SSL Pool", 3.5),
            ("pdl", "SSL", "BULLISH", "PDL Liquidity Pool", 3.1),
        ):
            px = daily.get(key)
            if px:
                raw_zones.append({
                    "kind": key.upper(),
                    "side": side,
                    "bias": bias,
                    "label": label,
                    "zone_low": round(float(px) - half_z, 2),
                    "zone_high": round(float(px) + half_z, 2),
                    "anchor_price": round(float(px), 2),
                    "created_idx": 0,
                    "created_time": candles[0].get("time", 0),
                    "touches": 1,
                    "strength": strg,
                })

    # Option Chain Max OI Liquidity Walls
    if oi_walls:
        if oi_walls.get("max_call_strike"):
            ce_px = float(oi_walls["max_call_strike"])
            raw_zones.append({
                "kind": "MAX_CE_OI_WALL",
                "side": "BSL",
                "bias": "BEARISH",
                "label": f"Max Call OI Wall ({int(ce_px)})",
                "zone_low": round(ce_px - half_z, 2),
                "zone_high": round(ce_px + half_z, 2),
                "anchor_price": round(ce_px, 2),
                "created_idx": 0,
                "created_time": candles[0].get("time", 0),
                "touches": 1,
                "strength": 3.6,
            })
        if oi_walls.get("max_put_strike"):
            pe_px = float(oi_walls["max_put_strike"])
            raw_zones.append({
                "kind": "MAX_PE_OI_WALL",
                "side": "SSL",
                "bias": "BULLISH",
                "label": f"Max Put OI Floor ({int(pe_px)})",
                "zone_low": round(pe_px - half_z, 2),
                "zone_high": round(pe_px + half_z, 2),
                "anchor_price": round(pe_px, 2),
                "created_idx": 0,
                "created_time": candles[0].get("time", 0),
                "touches": 1,
                "strength": 3.6,
            })

    # Merge nearby same-side zones so overlapping PDH/2D-High/EQH combine into one high-conviction pool
    merged: List[Dict[str, Any]] = []
    raw_zones.sort(key=lambda z: (z["side"], float(z["anchor_price"])))
    for z in raw_zones:
        placed = False
        for m in merged:
            if m["side"] != z["side"]:
                continue
            ov_lo = max(m["zone_low"], z["zone_low"])
            ov_hi = min(m["zone_high"], z["zone_high"])
            if ov_hi >= ov_lo - atr * 0.25 or abs(m["anchor_price"] - z["anchor_price"]) <= atr * 0.55:
                m["zone_low"] = round(min(m["zone_low"], z["zone_low"]), 2)
                m["zone_high"] = round(max(m["zone_high"], z["zone_high"]), 2)
                m["anchor_price"] = round((m["zone_low"] + m["zone_high"]) / 2.0, 2)
                m["strength"] = round(max(m["strength"], z["strength"]) + 0.6, 2)
                if z["label"] not in m["label"]:
                    m["label"] = f"{m['label']} + {z['label']}"
                m["created_idx"] = min(m["created_idx"], z["created_idx"])
                m["created_time"] = min(m.get("created_time", z.get("created_time", 0)), z.get("created_time", m.get("created_time", 0)))
                placed = True
                break
        if not placed:
            merged.append(dict(z))

    # Clamp extreme zone width
    max_w = atr * 1.9
    for z in merged:
        if (z["zone_high"] - z["zone_low"]) > max_w:
            mid = (z["zone_high"] + z["zone_low"]) / 2.0
            z["zone_low"] = round(mid - max_w * 0.5, 2)
            z["zone_high"] = round(mid + max_w * 0.5, 2)
        dist = z["anchor_price"] - last_close
        z["distance_pts"] = round(dist, 2)
        z["abs_distance_pts"] = round(abs(dist), 2)
        z["approaching"] = abs(dist) <= atr * 1.15
        z["in_zone"] = (z["zone_low"] <= last_close <= z["zone_high"])
        # Has price swept or touched this zone recently (predictive pools stay AWAITING until swept/retested)?
        created_i = int(z.get("created_idx", 0))
        touched = any(
            float(candles[k]["high"]) >= z["zone_low"] and float(candles[k]["low"]) <= z["zone_high"]
            for k in range(created_i + 1, n)
        )
        z["status"] = "ACTIVE_TEST" if (z["in_zone"] or z["approaching"]) else ("TESTED" if touched else "AWAITING_PRICE")

    # Sort by confluence strength minus normalized distance
    merged.sort(key=lambda z: float(z["strength"]) - (float(z["abs_distance_pts"]) / max(1.0, atr * 8.0)), reverse=True)
    if max_zones > 0:
        merged = merged[:max_zones]

    bsl_zones = sorted([z for z in merged if z["side"] == "BSL"], key=lambda z: abs(z["distance_pts"]))
    ssl_zones = sorted([z for z in merged if z["side"] == "SSL"], key=lambda z: abs(z["distance_pts"]))

    nearest_bsl = next((z for z in bsl_zones if z["anchor_price"] >= last_close - atr * 0.4), bsl_zones[0] if bsl_zones else None)
    nearest_ssl = next((z for z in ssl_zones if z["anchor_price"] <= last_close + atr * 0.4), ssl_zones[0] if ssl_zones else None)

    # Generate High-Conviction Institutional BUY / SELL Signals at Liquidity Zones
    raw_pats = identify_candle_patterns(candles, timeframe=timeframe, trend_context=False)
    pat_by_idx: Dict[int, List[Dict[str, Any]]] = {}
    scan_start = max(0, n - int(signal_lookback_bars))
    for p in raw_pats:
        p_idx = int(p["index"])
        if p_idx >= scan_start:
            pat_by_idx.setdefault(p_idx, []).append(p)

    def _zone_broken_before(zone: Dict[str, Any], up_to_idx: int) -> bool:
        """A pool is invalidated once 2 consecutive closes settle clearly beyond it prior to idx-1."""
        c_idx = int(zone.get("created_idx", 0))
        z_lo, z_hi = float(zone["zone_low"]), float(zone["zone_high"])
        buf = atr * 0.35
        consec = 0
        limit = max(0, up_to_idx - 1)
        for k in range(c_idx + 1, limit):
            ck = float(candles[k]["close"])
            if (zone["side"] == "BSL" and ck > z_hi + buf) or (zone["side"] == "SSL" and ck < z_lo - buf):
                consec += 1
                if consec >= 2:
                    return True
            else:
                consec = 0
        return False

    cat_rank = {"triple": 3, "double": 2, "single": 1}
    pat_priority = {
        "MORNING_STAR": 10, "EVENING_STAR": 10,
        "BULLISH_ENGULFING": 9, "BEARISH_ENGULFING": 9,
        "BULLISH_KICKER": 9, "BEARISH_KICKER": 9,
        "PIERCING_LINE": 8, "DARK_CLOUD_COVER": 8,
        "TWEEZER_BOTTOM": 7, "TWEEZER_TOP": 7,
        "HAMMER": 7, "SHOOTING_STAR": 7,
        "DRAGONFLY_DOJI": 6, "GRAVESTONE_DOJI": 6,
        "BULLISH_MARUBOZU": 6, "BEARISH_MARUBOZU": 6,
        "BULLISH_HARAMI": 4, "BEARISH_HARAMI": 4,
        "INVERTED_HAMMER": 3, "HANGING_MAN": 3,
    }
    weak_shape_ids = {"INVERTED_HAMMER", "BULLISH_HARAMI", "BEARISH_HARAMI"}
    excluded_ids = {"SPINNING_TOP", "SPINNING_BOTTOM", "LONG_LEGGED_DOJI", "DOJI", "HANGING_MAN"}

    # Rolling 20-bar volume baseline (only enforced when candle feed includes real non-zero volumes)
    vols = [float(c.get("volume", 0) or 0) for c in candles]
    has_vol_feed = sum(1 for v in vols if v > 0) >= max(5, n // 3)

    contact_tol = 0.0  # Must genuinely enter the zone bounds (no premature triggers above SSL / below BSL)
    sweep_tol = atr * float(profile["sweep_atr"])
    min_bar_spread = atr * 0.30
    clearance_min = atr * 0.45

    signals: List[Dict[str, Any]] = []
    last_any_idx = -10
    last_sig_idx = -10
    last_sig_dir = ""

    for idx in range(scan_start, n):
        bar = candles[idx]
        lo = float(bar["low"])
        hi = float(bar["high"])
        cl = float(bar["close"])
        op = float(bar["open"])
        spread = hi - lo
        if spread < min_bar_spread or spread <= 1e-9:
            continue

        close_pos = (cl - lo) / spread
        prev_bar = candles[idx - 1] if idx >= 1 else bar
        prev_lo = float(prev_bar["low"])
        prev_hi = float(prev_bar["high"])
        prev_cl = float(prev_bar["close"])

        vol_ok = True
        if has_vol_feed and idx >= 5:
            win_vols = [v for v in vols[max(0, idx - 20):idx] if v > 0]
            if win_vols:
                avg_v = sum(win_vols) / len(win_vols)
                vol_ok = vols[idx] >= avg_v * 0.72

        pats = pat_by_idx.get(idx, [])
        if not pats:
            continue

        # Sort zones by strength so highest-confluence pool wins when zones sit nearby
        ssl_ranked = sorted(ssl_zones, key=lambda z: float(z.get("strength", 0.0)), reverse=True)
        bsl_ranked = sorted(bsl_zones, key=lambda z: float(z.get("strength", 0.0)), reverse=True)

        candidates: List[Tuple[float, Dict[str, Any]]] = []
        prior_slice = candles[max(0, idx - 8):idx]

        # Evaluate BUY setups at unbroken SSL / Demand Liquidity Zones
        bull_pats = [
            p for p in pats
            if p.get("bias") == "BULLISH" and p.get("pattern_id") not in excluded_ids
        ]
        if bull_pats:
            bull_pats.sort(
                key=lambda p: (pat_priority.get(str(p.get("pattern_id", "")), 1), cat_rank.get(str(p.get("category", "")), 0)),
                reverse=True,
            )
            bp = bull_pats[0]
            pid = str(bp.get("pattern_id", ""))
            cat = str(bp.get("category", "single"))
            is_multi = cat in ("double", "triple")
            eff_lo = min(lo, prev_lo) if is_multi else lo

            # Strict bullish candle quality gate
            if pid in ("INVERTED_HAMMER", "HANGING_MAN"):
                bull_candle_ok = (cl > op and close_pos >= 0.45 and spread >= atr * 0.35)
            elif pid in ("BULLISH_HARAMI", "BEARISH_HARAMI"):
                bull_candle_ok = (cl > op and close_pos >= 0.60 and spread >= atr * 0.35)
            else:
                bull_candle_ok = (cl > op and close_pos >= 0.45) or (pid in ("HAMMER", "DRAGONFLY_DOJI") and close_pos >= 0.70)

            if bull_candle_ok:
                # Clearance: avoid buying straight into an unbroken major BSL wall < 0.45*ATR away
                blocked_above = any(
                    float(bz.get("strength", 0.0)) >= 3.0
                    and float(bz["zone_low"]) > cl
                    and (float(bz["zone_low"]) - cl) < clearance_min
                    and not _zone_broken_before(bz, idx)
                    for bz in bsl_ranked
                )
                if not blocked_above:
                    for z in ssl_ranked:
                        if idx <= int(z.get("created_idx", 0)) or _zone_broken_before(z, idx):
                            continue
                        z_lo, z_hi = float(z["zone_low"]), float(z["zone_high"])
                        z_span = max(0.0, z_hi - z_lo)
                        # Must approach SSL from above (at least one bar in prior 8 bars traded above z_hi)
                        approached_from_above = bool(prior_slice) and any(
                            float(pb["high"]) > z_hi + atr * 0.05 or float(pb["close"]) > z_hi
                            for pb in prior_slice
                        )
                        if not approached_from_above:
                            continue
                        # Must actually enter/sweep the SSL zone
                        swept = (eff_lo < z_lo and eff_lo >= z_lo - sweep_tol and cl >= z_lo - atr * 0.10)
                        entered = (eff_lo <= z_hi + contact_tol and hi >= z_lo and cl >= z_lo - atr * 0.12)
                        if not (swept or entered):
                            continue
                        if not swept and not vol_ok:
                            continue
                        if pid in ("INVERTED_HAMMER",) and not swept:
                            continue
                        if pid == "BULLISH_HARAMI" and not swept and eff_lo > (z_hi - z_span * 0.25):
                            continue
                        target_bsl = next((float(bz["zone_low"]) for bz in sorted(bsl_zones, key=lambda x: float(x["zone_low"])) if float(bz["zone_low"]) > cl + atr * 0.5), None)
                        score = float(z.get("strength", 1.0)) + (1.5 if swept else 0.0) + (pat_priority.get(pid, 1) * 0.2)
                        candidates.append((score, {
                            "signal": "BUY",
                            "run_type": "BULL_RUN",
                            "index": idx,
                            "time": bar.get("time", idx),
                            "price": round(cl, 2),
                            "entry_ref": round(cl, 2),
                            "stop_loss": round(min(eff_lo, z_lo) - atr * 0.35, 2),
                            "target_price": round(target_bsl, 2) if target_bsl is not None else round(cl + atr * 2.5, 2),
                            "confidence": "HIGH" if (swept or pat_priority.get(pid, 1) >= 7) else "MEDIUM",
                            "zone_label": z["label"],
                            "zone_kind": z["kind"],
                            "zone_low": z_lo,
                            "zone_high": z_hi,
                            "trigger": "SWEEP_RECLAIM" if swept else "ZONE_REACTION",
                            "pattern_id": pid,
                            "pattern_name": bp["name"],
                            "pattern_category": cat,
                            "label": f"BUY ({bp['name']} @ {z['label']})",
                        }))
                        break

        # Evaluate SELL setups at unbroken BSL / Supply Liquidity Zones
        bear_pats = [
            p for p in pats
            if p.get("bias") == "BEARISH" and p.get("pattern_id") not in excluded_ids
        ]
        if bear_pats:
            bear_pats.sort(
                key=lambda p: (pat_priority.get(str(p.get("pattern_id", "")), 1), cat_rank.get(str(p.get("category", "")), 0)),
                reverse=True,
            )
            sp = bear_pats[0]
            pid = str(sp.get("pattern_id", ""))
            cat = str(sp.get("category", "single"))
            is_multi = cat in ("double", "triple")
            eff_hi = max(hi, prev_hi) if is_multi else hi

            # Strict bearish candle quality gate
            if pid in ("INVERTED_HAMMER", "HANGING_MAN"):
                bear_candle_ok = (cl < op and close_pos <= 0.45 and spread >= atr * 0.35)
            elif pid in ("BULLISH_HARAMI", "BEARISH_HARAMI"):
                bear_candle_ok = (cl < op and close_pos <= 0.40 and cl < prev_cl and spread >= atr * 0.35)
            else:
                bear_candle_ok = (cl < op and close_pos <= 0.55) or (pid in ("SHOOTING_STAR", "GRAVESTONE_DOJI") and close_pos <= 0.30)

            if bear_candle_ok:
                # Clearance: avoid selling directly onto an unbroken major SSL floor < 0.45*ATR below
                blocked_below = any(
                    float(sz.get("strength", 0.0)) >= 3.0
                    and float(sz["zone_high"]) < cl
                    and (cl - float(sz["zone_high"])) < clearance_min
                    and not _zone_broken_before(sz, idx)
                    for sz in ssl_ranked
                )
                if not blocked_below:
                    for z in bsl_ranked:
                        if idx <= int(z.get("created_idx", 0)) or _zone_broken_before(z, idx):
                            continue
                        z_lo, z_hi = float(z["zone_low"]), float(z["zone_high"])
                        z_span = max(0.0, z_hi - z_lo)
                        # Must approach BSL from below (at least one bar in prior 8 bars traded below z_lo)
                        approached_from_below = bool(prior_slice) and any(
                            float(pb["low"]) < z_lo - atr * 0.05 or float(pb["close"]) < z_lo
                            for pb in prior_slice
                        )
                        if not approached_from_below:
                            continue
                        # Must actually enter/sweep the BSL zone
                        swept = (eff_hi > z_hi and eff_hi <= z_hi + sweep_tol and cl <= z_hi + atr * 0.10)
                        entered = (eff_hi >= z_lo - contact_tol and lo <= z_hi and cl <= z_hi + atr * 0.12)
                        if not (swept or entered):
                            continue
                        if not swept and not vol_ok:
                            continue
                        if pid in ("HANGING_MAN",) and not swept:
                            continue
                        if pid == "BEARISH_HARAMI" and not swept and eff_hi < (z_lo + z_span * 0.01):
                            continue
                        target_ssl = next((float(sz["zone_high"]) for sz in sorted(ssl_zones, key=lambda x: float(x["zone_high"]), reverse=True) if float(sz["zone_high"]) < cl - atr * 0.5), None)
                        score = float(z.get("strength", 1.0)) + (1.5 if swept else 0.0) + (pat_priority.get(pid, 1) * 0.2)
                        candidates.append((score, {
                            "signal": "SELL",
                            "run_type": "BEAR_RUN",
                            "index": idx,
                            "time": bar.get("time", idx),
                            "price": round(cl, 2),
                            "entry_ref": round(cl, 2),
                            "stop_loss": round(max(eff_hi, z_hi) + atr * 0.35, 2),
                            "target_price": round(target_ssl, 2) if target_ssl is not None else round(cl - atr * 2.5, 2),
                            "confidence": "HIGH" if (swept or pat_priority.get(pid, 1) >= 7) else "MEDIUM",
                            "zone_label": z["label"],
                            "zone_kind": z["kind"],
                            "zone_low": z_lo,
                            "zone_high": z_hi,
                            "trigger": "SWEEP_RECLAIM" if swept else "ZONE_REACTION",
                            "pattern_id": pid,
                            "pattern_name": sp["name"],
                            "pattern_category": cat,
                            "label": f"SELL ({sp['name']} @ {z['label']})",
                        }))
                        break

        if not candidates:
            continue
        candidates.sort(key=lambda item: item[0], reverse=True)
        matched_signal = candidates[0][1]

        # Global + directional cooldown prevents flip-flop chop signals on back-to-back bars
        if (idx - last_any_idx) < 3 and matched_signal["trigger"] != "SWEEP_RECLAIM":
            continue
        same_dir_cd = 3 if matched_signal["trigger"] == "SWEEP_RECLAIM" else 4
        if matched_signal["signal"] == last_sig_dir and (idx - last_sig_idx) < same_dir_cd:
            continue
        signals.append(matched_signal)
        last_any_idx = idx
        last_sig_idx = idx
        last_sig_dir = matched_signal["signal"]

    return {
        "timeframe": str(timeframe or "5m").upper(),
        "mode": profile["mode"],
        "atr": round(atr, 2),
        "zones": merged,
        "bsl_zones": bsl_zones,
        "ssl_zones": ssl_zones,
        "signals": signals,
        "latest_signal": signals[-1] if signals else None,
        "nearest_bsl": nearest_bsl,
        "nearest_ssl": nearest_ssl,
        "daily_matrix": daily,
        "prediction": _predict_next_liquidity_draw(
            candles=candles,
            atr=atr,
            zones=merged,
            bsl_zones=bsl_zones,
            ssl_zones=ssl_zones,
            signals=signals,
            raw_pats=raw_pats,
            daily=daily,
            calibration=calibration,
        ),
    }


def _ema_series(values: Sequence[float], period: int) -> List[float]:
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    out = [float(values[0])]
    for v in values[1:]:
        out.append(float(v) * k + out[-1] * (1.0 - k))
    return out


def _analyze_market_behavior(candles: Sequence[Dict[str, Any]], atr: float) -> Dict[str, Any]:
    """Classifies live market status & behavior (trend, range rotation, expansion, or chop)."""
    n = len(candles)
    closes = [float(c["close"]) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    ema9 = _ema_series(closes, 9)
    ema21 = _ema_series(closes, 21)
    ema50 = _ema_series(closes, 50)

    last_cl = closes[-1]
    e9 = ema9[-1]
    e21 = ema21[-1]
    e50 = ema50[-1]
    e9_prev = ema9[max(0, n - 4)]
    ema_slope_atr = (e9 - e9_prev) / max(1e-6, atr)
    ema_gap_atr = (e9 - e21) / max(1e-6, atr)
    ema50_gap_atr = max(-2.5, min(2.5, (last_cl - e50) / max(1e-6, atr)))

    look = min(20, n - 1)
    net_move = closes[-1] - closes[-1 - look]
    path_sum = sum(abs(closes[k] - closes[k - 1]) for k in range(n - look, n))
    efficiency = abs(net_move) / max(1e-6, path_sum)

    # Recent volatility expansion vs ATR baseline
    rec_trs = [max(highs[k] - lows[k], abs(highs[k] - closes[k - 1]), abs(lows[k] - closes[k - 1])) for k in range(max(1, n - 5), n)]
    vol_ratio = (sum(rec_trs) / max(1, len(rec_trs))) / max(1e-6, atr)

    # Higher-high / lower-low swing halves over recent 16 bars
    win = min(16, n)
    half = max(3, win // 2)
    h1, h2 = max(highs[n - win:n - half]), max(highs[n - half:n])
    l1, l2 = min(lows[n - win:n - half]), min(lows[n - half:n])
    hh_hl = (h2 > h1 and l2 >= l1 - atr * 0.15)
    lh_ll = (l2 < l1 and h2 <= h1 + atr * 0.15)

    if efficiency < 0.22 and vol_ratio > 1.32:
        status = "VOLATILE_CHOP"
        behavior_score = 0.0
    elif e9 > e21 and ema_slope_atr > 0.12 and (efficiency >= 0.28 or hh_hl):
        status = "BREAKOUT_UP" if vol_ratio >= 1.25 and last_cl > e9 else "TRENDING_UP"
        behavior_score = min(18.0, 9.0 + ema_gap_atr * 4.5 + ema_slope_atr * 3.0 + (3.0 if hh_hl else 0.0))
    elif e9 < e21 and ema_slope_atr < -0.12 and (efficiency >= 0.28 or lh_ll):
        status = "BREAKDOWN_DOWN" if vol_ratio >= 1.25 and last_cl < e9 else "TRENDING_DOWN"
        behavior_score = -min(18.0, 9.0 + abs(ema_gap_atr) * 4.5 + abs(ema_slope_atr) * 3.0 + (3.0 if lh_ll else 0.0))
    else:
        status = "RANGE_ROTATION"
        behavior_score = max(-6.0, min(6.0, ema_slope_atr * 3.5))

    # Last 3-bar directional displacement
    disp3_atr = (closes[-1] - closes[max(0, n - 4)]) / max(1e-6, atr)
    return {
        "market_status": status,
        "behavior_score": round(behavior_score, 2),
        "efficiency": round(efficiency, 3),
        "vol_ratio": round(vol_ratio, 2),
        "ema9": round(e9, 2),
        "ema21": round(e21, 2),
        "ema50": round(e50, 2),
        "ema50_gap_atr": round(ema50_gap_atr, 2),
        "ema_slope_atr": round(ema_slope_atr, 2),
        "disp3_atr": round(disp3_atr, 2),
        "hh_hl": hh_hl,
        "lh_ll": lh_ll,
    }


def _predict_next_liquidity_draw(
    candles: Sequence[Dict[str, Any]],
    atr: float,
    zones: Sequence[Dict[str, Any]],
    bsl_zones: Sequence[Dict[str, Any]],
    ssl_zones: Sequence[Dict[str, Any]],
    signals: Sequence[Dict[str, Any]],
    raw_pats: Sequence[Dict[str, Any]],
    daily: Dict[str, Any],
    calibration: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Predicts where price is most likely to draw next (next BSL above vs next SSL below)
    after testing a liquidity zone, combining zone test reaction, candle pattern behavior,
    live market status, volume pressure, and unmitigated target-pool magnetism.
    """
    cal = dict(DEFAULT_CALIBRATION)
    if calibration is not None:
        cal.update(calibration)
    else:
        cal.update(load_active_calibration())

    n = len(candles)
    last_bar = candles[-1]
    last_cl = float(last_bar["close"])
    last_hi = float(last_bar["high"])
    last_lo = float(last_bar["low"])
    market = _analyze_market_behavior(candles, atr)
    m_status = market["market_status"]

    # 1. Identify the most recently tested SSL / BSL zone across the trailing window
    scan_lo = max(0, n - 18)
    tested_zone: Optional[Dict[str, Any]] = None
    test_idx = -1
    test_outcome = "NO_RECENT_TEST"
    test_score = 0.0
    reasons: List[str] = []

    for z in zones:
        c_idx = int(z.get("created_idx", 0))
        z_lo, z_hi = float(z["zone_low"]), float(z["zone_high"])
        start_k = max(scan_lo, c_idx + 1)
        if start_k >= n:
            continue
        hit_bars = [
            k for k in range(start_k, n)
            if float(candles[k]["high"]) >= z_lo and float(candles[k]["low"]) <= z_hi
        ]
        if not hit_bars:
            continue
        last_hit = hit_bars[-1]
        # Prefer the most recent zone interaction (tie-broken by pool strength)
        if last_hit > test_idx or (last_hit == test_idx and float(z.get("strength", 0)) > float((tested_zone or {}).get("strength", 0))):
            test_idx = last_hit
            tested_zone = z

    if tested_zone is not None:
        z_lo, z_hi = float(tested_zone["zone_low"]), float(tested_zone["zone_high"])
        side = tested_zone["side"]
        after_closes = [float(candles[k]["close"]) for k in range(test_idx, n)]
        break_buf = atr * 0.25
        if side == "SSL":
            consec_below = 0
            max_consec_below = 0
            for ck in after_closes:
                if ck < z_lo - break_buf:
                    consec_below += 1
                    max_consec_below = max(max_consec_below, consec_below)
                else:
                    consec_below = 0
            if last_cl < z_lo - break_buf and (max_consec_below >= 2 or (z_lo - last_cl) >= atr * 0.45):
                test_outcome = "SSL_BROKEN_BEAR"
                test_score = -24.0
                reasons.append(f"SSL [{int(z_lo)}-{int(z_hi)}] broken with bearish acceptance -> draw shifts to deeper SSL")
            elif last_cl >= z_lo:
                in_now = (z_lo <= last_cl <= z_hi)
                test_outcome = "SSL_TESTING" if in_now and test_idx >= n - 2 else "SSL_REJECTED_BULL"
                test_score = 22.0 if test_outcome == "SSL_REJECTED_BULL" else 14.0
                reasons.append(f"SSL [{int(z_lo)}-{int(z_hi)}] defended/reclaimed -> draw rotates UP toward BSL")
            else:
                test_outcome = "SSL_TESTING"
                test_score = -6.0
                reasons.append(f"SSL [{int(z_lo)}-{int(z_hi)}] under pressure near zone low")
        else:
            consec_above = 0
            max_consec_above = 0
            for ck in after_closes:
                if ck > z_hi + break_buf:
                    consec_above += 1
                    max_consec_above = max(max_consec_above, consec_above)
                else:
                    consec_above = 0
            if last_cl > z_hi + break_buf and (max_consec_above >= 2 or (last_cl - z_hi) >= atr * 0.45):
                test_outcome = "BSL_BROKEN_BULL"
                test_score = 24.0
                reasons.append(f"BSL [{int(z_lo)}-{int(z_hi)}] broken/absorbed -> draw expands to higher BSL")
            elif last_cl <= z_hi:
                in_now = (z_lo <= last_cl <= z_hi)
                test_outcome = "BSL_TESTING" if in_now and test_idx >= n - 2 else "BSL_REJECTED_BEAR"
                test_score = -22.0 if test_outcome == "BSL_REJECTED_BEAR" else -14.0
                reasons.append(f"BSL [{int(z_lo)}-{int(z_hi)}] rejected -> draw rotates DOWN toward SSL")
            else:
                test_outcome = "BSL_TESTING"
                test_score = 6.0
                reasons.append(f"BSL [{int(z_lo)}-{int(z_hi)}] pushing against supply ceiling")
    else:
        reasons.append("No liquidity zone touched in trailing window; leaning on momentum & pool gravity")

    # 2. Candle Pattern & Wick Behavior Score (recent confirmed signals + last 4 bars patterns + tail pressure)
    pat_score = 0.0
    pat_weight = {"triple": 9.0, "double": 6.5, "single": 4.5}
    recent_pats = [
        p for p in raw_pats
        if int(p["index"]) >= max(0, n - 4) and p.get("pattern_id") not in {"SPINNING_TOP", "SPINNING_BOTTOM", "LONG_LEGGED_DOJI", "HANGING_MAN"}
    ]
    if recent_pats:
        top_p = sorted(recent_pats, key=lambda p: (int(p["index"]), pat_weight.get(str(p.get("category", "")), 3.0)), reverse=True)[0]
        w = pat_weight.get(str(top_p.get("category", "")), 4.0)
        if top_p.get("bias") == "BULLISH":
            pat_score += w
            reasons.append(f"Bullish pattern ({top_p['name']} [{top_p['category']}])")
        elif top_p.get("bias") == "BEARISH":
            pat_score -= w
            reasons.append(f"Bearish pattern ({top_p['name']} [{top_p['category']}])")

    if signals:
        ls = signals[-1]
        age = (n - 1) - int(ls["index"])
        if age <= 6:
            sig_boost = 13.0 if age <= 2 else 8.0
            if ls["signal"] == "BUY":
                pat_score += sig_boost
            else:
                pat_score -= sig_boost

    last_sp = max(1e-6, last_hi - last_lo)
    last_op = float(last_bar["open"])
    wick_diff = ((min(last_op, last_cl) - last_lo) - (last_hi - max(last_op, last_cl))) / last_sp
    close_bias = ((last_cl - last_lo) / last_sp - 0.5) * 2.0
    pat_score = max(-22.0, min(22.0, pat_score + wick_diff * 4.0 + close_bias * 4.0))

    # 3. Market Status & Behavior Alignment + Regime Synergy
    beh_score = float(market["behavior_score"]) + max(-6.0, min(6.0, float(market["disp3_atr"]) * 3.0))
    beh_score += max(-12.0, min(12.0, float(market.get("ema50_gap_atr", 0.0)) * float(cal["htf_ema50_weight"])))
    range_bonus = float(cal["range_revert_bonus"])
    trend_bonus = float(cal["trend_synergy_bonus"])
    if m_status == "RANGE_ROTATION":
        if test_outcome in ("SSL_REJECTED_BULL", "SSL_TESTING"):
            beh_score += range_bonus
        elif test_outcome in ("BSL_REJECTED_BEAR", "BSL_TESTING"):
            beh_score -= range_bonus
        reasons.append(f"Market: Range Rotation (mean-reverting pool-to-pool flow)")
    elif m_status in ("TRENDING_UP", "BREAKOUT_UP"):
        if test_outcome in ("SSL_REJECTED_BULL", "BSL_BROKEN_BULL"):
            beh_score += trend_bonus
        reasons.append(f"Market: {m_status} (EMA9 {market['ema9']} > EMA21 {market['ema21']})")
    elif m_status in ("TRENDING_DOWN", "BREAKDOWN_DOWN"):
        if test_outcome in ("BSL_REJECTED_BEAR", "SSL_BROKEN_BEAR"):
            beh_score -= trend_bonus
        reasons.append(f"Market: {m_status} (EMA9 {market['ema9']} < EMA21 {market['ema21']})")
    else:
        reasons.append("Market: Volatile Chop (dampened edge until clear displacement)")

    # 4. Volume Expansion Bias across trailing 4 bars (if non-zero feed)
    vol_score = 0.0
    recent_4 = candles[max(0, n - 4):n]
    up_v = sum(float(b.get("volume", 0) or 0) for b in recent_4 if float(b["close"]) >= float(b["open"]))
    dn_v = sum(float(b.get("volume", 0) or 0) for b in recent_4 if float(b["close"]) < float(b["open"]))
    if (up_v + dn_v) > 0:
        vol_score = ((up_v - dn_v) / (up_v + dn_v)) * 8.0

    # 5. Select Next Target Pools Above (BSL) & Below (SSL) Spot + Magnet Gravity
    tested_kind = tested_zone.get("kind") if tested_zone else None
    next_bsl_target = next(
        (
            z for z in sorted(bsl_zones, key=lambda x: float(x["zone_low"]))
            if float(z["zone_high"]) > last_cl + atr * 0.15
            and not (test_outcome == "BSL_BROKEN_BULL" and tested_zone is z)
            and float(z["zone_low"]) > last_cl - atr * 0.20
        ),
        None,
    )
    if next_bsl_target is None and test_outcome != "BSL_BROKEN_BULL":
        next_bsl_target = next((z for z in sorted(bsl_zones, key=lambda x: float(x["zone_low"])) if float(z["anchor_price"]) > last_cl), None)

    next_ssl_target = next(
        (
            z for z in sorted(ssl_zones, key=lambda x: float(x["zone_high"]), reverse=True)
            if float(z["zone_low"]) < last_cl - atr * 0.15
            and not (test_outcome == "SSL_BROKEN_BEAR" and tested_zone is z)
            and float(z["zone_high"]) < last_cl + atr * 0.20
        ),
        None,
    )
    if next_ssl_target is None and test_outcome != "SSL_BROKEN_BEAR":
        next_ssl_target = next((z for z in sorted(ssl_zones, key=lambda x: float(x["zone_high"]), reverse=True) if float(z["anchor_price"]) < last_cl), None)

    bsl_pull = 0.0
    ssl_pull = 0.0
    if next_bsl_target:
        d_atr = max(0.5, abs(float(next_bsl_target["anchor_price"]) - last_cl) / max(1e-6, atr))
        bsl_pull = float(next_bsl_target.get("strength", 3.0)) / d_atr
    if next_ssl_target:
        d_atr = max(0.5, abs(last_cl - float(next_ssl_target["anchor_price"])) / max(1e-6, atr))
        ssl_pull = float(next_ssl_target.get("strength", 3.0)) / d_atr
    magnet_score = max(-8.0, min(8.0, (bsl_pull - ssl_pull) * 2.5))

    w_test = test_score * float(cal["w_zone_test"])
    w_pat = pat_score * float(cal["w_candle_pattern"])
    w_beh = beh_score * float(cal["w_market_behavior"])
    w_vol = vol_score * float(cal["w_volume_flow"])
    w_mag = magnet_score * float(cal["w_pool_magnet"])

    raw_score = w_test + w_pat + w_beh + w_vol + w_mag + float(cal["bias_adj"])
    if m_status == "VOLATILE_CHOP":
        raw_score *= float(cal["chop_dampen"])

    # Logistic probability mapping clamped cleanly to [14%, 86%]
    log_scale = max(8.0, float(cal["logistic_scale"]))
    raw_prob = 1.0 / (1.0 + math.exp(-raw_score / log_scale))
    up_bsl_prob = max(14, min(86, int(round(raw_prob * 100.0))))
    down_ssl_prob = 100 - up_bsl_prob
    min_gate = float(cal["min_confidence_gate"])

    if up_bsl_prob >= min_gate:
        primary_dir = "BSL"
        primary_prob = up_bsl_prob
        alt_prob = down_ssl_prob
        primary_target = next_bsl_target
        secondary_target = next_ssl_target
    elif down_ssl_prob >= min_gate:
        primary_dir = "SSL"
        primary_prob = down_ssl_prob
        alt_prob = up_bsl_prob
        primary_target = next_ssl_target
        secondary_target = next_bsl_target
    else:
        primary_dir = "BALANCED"
        primary_prob = max(up_bsl_prob, down_ssl_prob)
        alt_prob = min(up_bsl_prob, down_ssl_prob)
        primary_target = next_bsl_target if up_bsl_prob >= down_ssl_prob else next_ssl_target
        secondary_target = next_ssl_target if up_bsl_prob >= down_ssl_prob else next_bsl_target

    inv_buf = atr * float(cal["inv_atr_buffer"])
    if primary_dir == "BSL":
        inv_base = float(tested_zone["zone_low"]) if (tested_zone and tested_zone["side"] == "SSL") else (float(next_ssl_target["zone_high"]) if next_ssl_target else last_cl - atr * 1.2)
        invalidation_level = round(min(inv_base - inv_buf, last_cl - atr * 0.45), 2)
    elif primary_dir == "SSL":
        inv_base = float(tested_zone["zone_high"]) if (tested_zone and tested_zone["side"] == "BSL") else (float(next_bsl_target["zone_low"]) if next_bsl_target else last_cl + atr * 1.2)
        invalidation_level = round(max(inv_base + inv_buf, last_cl + atr * 0.45), 2)
    else:
        invalidation_level = round(last_cl - atr, 2)

    max_tgt_dist = atr * float(cal["target_max_atr"])

    def _brief_zone(z_obj: Optional[Dict[str, Any]], fallback_px: float, side_lbl: str) -> Dict[str, Any]:
        if z_obj:
            zlo = float(z_obj["zone_low"])
            zhi = float(z_obj["zone_high"])
            anch = float(z_obj["anchor_price"])
            lbl = str(z_obj["label"])
            step_capped = False
            if side_lbl == "BSL" and (zlo - last_cl) > max_tgt_dist:
                anch = round(last_cl + max_tgt_dist, 2)
                zlo = round(anch - atr * 0.30, 2)
                zhi = round(anch + atr * 0.30, 2)
                lbl = f"Step 1 → {lbl}"
                step_capped = True
            elif side_lbl == "SSL" and (last_cl - zhi) > max_tgt_dist:
                anch = round(last_cl - max_tgt_dist, 2)
                zlo = round(anch - atr * 0.30, 2)
                zhi = round(anch + atr * 0.30, 2)
                lbl = f"Step 1 → {lbl}"
                step_capped = True
            return {
                "side": z_obj["side"],
                "kind": z_obj["kind"],
                "label": lbl,
                "zone_low": round(zlo, 2),
                "zone_high": round(zhi, 2),
                "anchor_price": round(anch, 2),
                "distance_pts": round(anch - last_cl, 2),
                "is_projected": step_capped,
            }
        px = round(fallback_px, 2)
        return {
            "side": side_lbl,
            "kind": "ATR_PROJ",
            "label": f"Projected {side_lbl} Extension",
            "zone_low": round(px - atr * 0.35, 2),
            "zone_high": round(px + atr * 0.35, 2),
            "anchor_price": px,
            "distance_pts": round(px - last_cl, 2),
            "is_projected": True,
        }

    p_tgt_brief = _brief_zone(
        primary_target,
        last_cl + atr * 2.2 if (primary_dir == "BSL" or (primary_dir == "BALANCED" and up_bsl_prob >= down_ssl_prob)) else last_cl - atr * 2.2,
        "BSL" if (primary_dir == "BSL" or (primary_dir == "BALANCED" and up_bsl_prob >= down_ssl_prob)) else "SSL",
    )
    s_tgt_brief = _brief_zone(
        secondary_target,
        last_cl - atr * 2.2 if p_tgt_brief["side"] == "BSL" else last_cl + atr * 2.2,
        "SSL" if p_tgt_brief["side"] == "BSL" else "BSL",
    )

    return {
        "primary_direction": primary_dir,  # "BSL" | "SSL" | "BALANCED"
        "up_bsl_prob": up_bsl_prob,
        "down_ssl_prob": down_ssl_prob,
        "primary_prob": primary_prob,
        "alt_prob": alt_prob,
        "market_status": m_status,
        "market_behavior": market,
        "test_outcome": test_outcome,
        "tested_zone": {
            "side": tested_zone["side"],
            "kind": tested_zone["kind"],
            "label": tested_zone["label"],
            "zone_low": tested_zone["zone_low"],
            "zone_high": tested_zone["zone_high"],
            "bars_ago": (n - 1) - test_idx,
        } if tested_zone else None,
        "next_bsl_target": _brief_zone(next_bsl_target, last_cl + atr * 2.2, "BSL"),
        "next_ssl_target": _brief_zone(next_ssl_target, last_cl - atr * 2.2, "SSL"),
        "primary_target": p_tgt_brief,
        "secondary_target": s_tgt_brief,
        "invalidation_level": invalidation_level,
        "calibration_version": int(cal["version"]),
        "target_goal_pct": 80.0,
        "score_breakdown": {
            "zone_test": round(w_test, 1),
            "candle_pattern": round(w_pat, 1),
            "market_behavior": round(w_beh, 1),
            "volume_flow": round(w_vol, 1),
            "pool_magnet": round(w_mag, 1),
            "total_raw": round(raw_score, 1),
        },
        "reasons": reasons[:4],
    }
