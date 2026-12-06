"""
Multi-Timeframe Central Pivot Range (CPR) & S/R Levels Engine.

Supports adaptive and explicit CPR periods across all chart timeframes:
  - Intraday (1m, 2m, 3m, 5m, 15m, 30m, 1h, 4h) -> Daily CPR by default
  - Daily (1d) -> Weekly CPR by default
  - Weekly (1w / 1wk) -> Monthly CPR by default
  - Explicit overrides: 'daily', 'weekly', 'monthly' on any timeframe

Computes TC, Pivot (P), BC (always ordered TC >= P >= BC), R1-R4, S1-S4,
previous period High/Low/Close, CPR width classification, Virgin CPR status,
and next-session projected CPR.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence


IST = timezone(timedelta(hours=5, minutes=30))


def _to_unix_sec(ts: Any) -> int:
    if isinstance(ts, (int, float)):
        return int(ts)
    if isinstance(ts, dict) and "year" in ts:
        dt = datetime(int(ts["year"]), int(ts["month"]), int(ts["day"]), tzinfo=timezone.utc)
        return int(dt.timestamp())
    return int(ts or 0)


def resolve_cpr_period(timeframe: str = "5m", requested_period: str = "auto") -> str:
    """Resolves effective CPR aggregation period ('daily', 'weekly', or 'monthly')."""
    req = str(requested_period or "auto").strip().lower()
    if req in ("daily", "weekly", "monthly"):
        return req
    tf = str(timeframe or "5m").strip().lower()
    if tf in ("1w", "1wk"):
        return "monthly"
    if tf in ("1d",):
        return "weekly"
    return "daily"


def _period_key(ts_sec: int, period_mode: str) -> str:
    dt_ist = datetime.fromtimestamp(ts_sec, tz=IST)
    if period_mode == "monthly":
        return dt_ist.strftime("%Y-%m")
    if period_mode == "weekly":
        iso_year, iso_week, _ = dt_ist.isocalendar()
        return f"{iso_year}-W{iso_week:02d}"
    return dt_ist.strftime("%Y-%m-%d")


def _compute_levels_from_hlc(high: float, low: float, close: float) -> Dict[str, Any]:
    p = (high + low + close) / 3.0
    bc_raw = (high + low) / 2.0
    tc_raw = 2.0 * p - bc_raw
    tc = max(tc_raw, bc_raw)
    bc = min(tc_raw, bc_raw)

    r1 = 2.0 * p - low
    s1 = 2.0 * p - high
    r2 = p + (high - low)
    s2 = p - (high - low)
    r3 = high + 2.0 * (p - low)
    s3 = low - 2.0 * (high - p)
    r4 = r3 + (r2 - r1)
    s4 = s3 - (s1 - s2)

    width_pts = tc - bc
    width_pct = (width_pts / p * 100.0) if p > 0 else 0.0
    if width_pct < 0.25:
        width_class = "Narrow (Trending)"
    elif width_pct > 0.55:
        width_class = "Wide (Rangebound)"
    else:
        width_class = "Average"

    return {
        "tc": round(tc, 2),
        "pivot": round(p, 2),
        "bc": round(bc, 2),
        "r1": round(r1, 2),
        "r2": round(r2, 2),
        "r3": round(r3, 2),
        "r4": round(r4, 2),
        "s1": round(s1, 2),
        "s2": round(s2, 2),
        "s3": round(s3, 2),
        "s4": round(s4, 2),
        "prev_high": round(high, 2),
        "prev_low": round(low, 2),
        "prev_close": round(close, 2),
        "width_pts": round(width_pts, 2),
        "width_pct": round(width_pct, 3),
        "width_class": width_class,
    }


def calculate_cpr_with_levels(
    candles: Sequence[Dict[str, Any]],
    timeframe: str = "5m",
    cpr_period: str = "auto",
) -> Dict[str, Any]:
    """
    Calculates multi-timeframe CPR (TC, Pivot, BC) and S/R levels (R1-R4, S1-S4,
    Prev High/Low/Close) for every candle in `candles`, plus current & projected CPR.
    """
    effective_period = resolve_cpr_period(timeframe, cpr_period)
    empty = {
        "timeframe": timeframe,
        "requested_period": cpr_period,
        "effective_period": effective_period,
        "series": {k: [] for k in ("tc", "pivot", "bc", "r1", "r2", "r3", "r4", "s1", "s2", "s3", "s4", "prev_high", "prev_low")},
        "current": None,
        "next_cpr": None,
        "sessions": [],
    }
    if not candles:
        return empty

    ordered = sorted(candles, key=lambda c: _to_unix_sec(c.get("time")))
    period_bars: Dict[str, Dict[str, float]] = {}
    period_order: List[str] = []

    for c in ordered:
        sec = _to_unix_sec(c.get("time"))
        key = _period_key(sec, effective_period)
        h = float(c["high"])
        l = float(c["low"])
        cl = float(c["close"])
        if key not in period_bars:
            period_bars[key] = {"high": h, "low": l, "close": cl}
            period_order.append(key)
        else:
            b = period_bars[key]
            if h > b["high"]:
                b["high"] = h
            if l < b["low"]:
                b["low"] = l
            b["close"] = cl

    if not period_order:
        return empty

    period_levels: Dict[str, Dict[str, Any]] = {}
    for idx_p in range(1, len(period_order)):
        prev_key = period_order[idx_p - 1]
        cur_key = period_order[idx_p]
        prev_hlc = period_bars[prev_key]
        lvl = _compute_levels_from_hlc(prev_hlc["high"], prev_hlc["low"], prev_hlc["close"])
        cur_hlc = period_bars[cur_key]
        lvl["period_key"] = cur_key
        lvl["source_period_key"] = prev_key
        lvl["is_virgin"] = bool(cur_hlc["low"] > lvl["tc"] or cur_hlc["high"] < lvl["bc"])
        period_levels[cur_key] = lvl

    # Fallback for single-period datasets so first period still renders levels
    first_key = period_order[0]
    if first_key not in period_levels:
        d0 = period_bars[first_key]
        lvl0 = _compute_levels_from_hlc(d0["high"], d0["low"], d0["close"])
        lvl0["period_key"] = first_key
        lvl0["source_period_key"] = first_key
        lvl0["is_virgin"] = False
        period_levels[first_key] = lvl0

    series: Dict[str, List[Dict[str, Any]]] = {
        k: [] for k in ("tc", "pivot", "bc", "r1", "r2", "r3", "r4", "s1", "s2", "s3", "s4", "prev_high", "prev_low")
    }

    for c in ordered:
        t_raw = c.get("time")
        key = _period_key(_to_unix_sec(t_raw), effective_period)
        lvl = period_levels.get(key) or period_levels[first_key]
        for field in series:
            series[field].append({"time": t_raw, "value": lvl[field]})

    latest_key = period_order[-1]
    current_lvl = dict(period_levels[latest_key])
    current_hlc = period_bars[latest_key]
    next_lvl = _compute_levels_from_hlc(current_hlc["high"], current_hlc["low"], current_hlc["close"])
    next_lvl["source_period_key"] = latest_key

    return {
        "timeframe": timeframe,
        "requested_period": cpr_period,
        "effective_period": effective_period,
        "series": series,
        "current": current_lvl,
        "next_cpr": next_lvl,
        "sessions": [period_levels[k] for k in period_order],
    }
