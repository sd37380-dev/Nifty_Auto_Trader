"""
Adaptive Reaction Zone Identifier (Timeframe-Aware, Sideways & Swing, Pattern + Reversal Confirmed).

Core Trigger Logic:
  1. A price place/level was previously reached (prior swing high/low on current TF,
     prior touch on HTF/1D such as 26300, or key structural/round level).
  2. Price returns near/to/slightly past that place (`PRE_REACH`, `IN_ZONE`,
     `CLOSE_PREV_LEVEL`, or `POST_BREAK_RECLAIM`) and forms ANY Single-Candle or
     Multi-Candle (Double/Triple) bullish or bearish candle pattern.
  3. Price confirms the reaction by actually reversing away from that spot (breaking
     the pattern low/high or moving >= reversal ATR threshold) without invalidating
     the zone afterward.

Confirmed unbroken spots activate `confirmed=True, blinking=True` with a Round Spot
anchor at the pattern/reversal bar.
"""

from typing import Any, Dict, List, Optional, Sequence, Tuple

from nifty_trader.features.candle_patterns import identify_candle_patterns


_TIMEFRAME_PROFILES: Dict[str, Dict[str, Any]] = {
    "1m": {"mode": "INTRADAY_SCALP", "pivot_lr": 2, "base_atr": 0.42, "merge_atr": 0.80, "rev_atr": 1.00, "pre_atr": 0.65, "brk_atr": 0.70, "lookback": 240, "scan_bars": 120, "bar_sec": 60},
    "2m": {"mode": "INTRADAY_SCALP", "pivot_lr": 2, "base_atr": 0.44, "merge_atr": 0.82, "rev_atr": 1.00, "pre_atr": 0.65, "brk_atr": 0.70, "lookback": 240, "scan_bars": 110, "bar_sec": 120},
    "3m": {"mode": "INTRADAY_SCALP", "pivot_lr": 2, "base_atr": 0.45, "merge_atr": 0.85, "rev_atr": 1.05, "pre_atr": 0.68, "brk_atr": 0.75, "lookback": 240, "scan_bars": 100, "bar_sec": 180},
    "5m": {"mode": "INTRADAY", "pivot_lr": 3, "base_atr": 0.48, "merge_atr": 0.90, "rev_atr": 1.10, "pre_atr": 0.70, "brk_atr": 0.80, "lookback": 240, "scan_bars": 90, "bar_sec": 300},
    "15m": {"mode": "INTRADAY", "pivot_lr": 3, "base_atr": 0.55, "merge_atr": 0.95, "rev_atr": 1.15, "pre_atr": 0.72, "brk_atr": 0.85, "lookback": 180, "scan_bars": 45, "bar_sec": 900},
    "30m": {"mode": "INTRADAY_SWING", "pivot_lr": 3, "base_atr": 0.60, "merge_atr": 1.05, "rev_atr": 1.20, "pre_atr": 0.75, "brk_atr": 0.90, "lookback": 160, "scan_bars": 35, "bar_sec": 1800},
    "60m": {"mode": "SWING", "pivot_lr": 4, "base_atr": 0.68, "merge_atr": 1.15, "rev_atr": 1.25, "pre_atr": 0.80, "brk_atr": 0.95, "lookback": 150, "scan_bars": 28, "bar_sec": 3600},
    "1h": {"mode": "SWING", "pivot_lr": 4, "base_atr": 0.68, "merge_atr": 1.15, "rev_atr": 1.25, "pre_atr": 0.80, "brk_atr": 0.95, "lookback": 150, "scan_bars": 28, "bar_sec": 3600},
    "4h": {"mode": "SWING", "pivot_lr": 4, "base_atr": 0.75, "merge_atr": 1.25, "rev_atr": 1.30, "pre_atr": 0.85, "brk_atr": 1.00, "lookback": 130, "scan_bars": 22, "bar_sec": 14400},
    "1d": {"mode": "POSITIONAL_SWING", "pivot_lr": 5, "base_atr": 0.85, "merge_atr": 1.35, "rev_atr": 1.35, "pre_atr": 0.85, "brk_atr": 1.10, "lookback": 220, "scan_bars": 20, "bar_sec": 86400},
    "1w": {"mode": "POSITIONAL_SWING", "pivot_lr": 5, "base_atr": 0.95, "merge_atr": 1.45, "rev_atr": 1.45, "pre_atr": 0.90, "brk_atr": 1.15, "lookback": 140, "scan_bars": 16, "bar_sec": 604800},
    "1wk": {"mode": "POSITIONAL_SWING", "pivot_lr": 5, "base_atr": 0.95, "merge_atr": 1.45, "rev_atr": 1.45, "pre_atr": 0.90, "brk_atr": 1.15, "lookback": 140, "scan_bars": 16, "bar_sec": 604800},
}


def get_timeframe_rz_profile(timeframe: str = "5m") -> Dict[str, Any]:
    """Returns adaptive Reaction Zone tuning parameters for the given chart timeframe."""
    tf_key = str(timeframe or "5m").strip().lower()
    return dict(_TIMEFRAME_PROFILES.get(tf_key, _TIMEFRAME_PROFILES["5m"]))


def _compute_atr_14(candles: Sequence[Dict[str, Any]]) -> float:
    """Computes average true range (14-period) fallback-safe even on short series."""
    if not candles:
        return 0.0
    trs: List[float] = []
    for i, c in enumerate(candles):
        h = float(c["high"])
        l = float(c["low"])
        if i == 0:
            tr = max(0.0, h - l)
        else:
            pc = float(candles[i - 1]["close"])
            tr = max(h - l, abs(h - pc), abs(l - pc))
        trs.append(tr)
    tail = trs[-14:] if len(trs) >= 14 else trs
    atr = sum(tail) / max(1, len(tail))
    last_close = max(1.0, float(candles[-1]["close"]))
    return max(atr, last_close * 0.0005)


def _detect_market_regime(candles: Sequence[Dict[str, Any]], atr: float, timeframe: str = "5m") -> str:
    """Classifies recent structure as SIDEWAYS (range-bound) or SWING (directional)."""
    if len(candles) < 12 or atr <= 0:
        tf_mode = get_timeframe_rz_profile(timeframe)["mode"]
        return "SWING" if "SWING" in tf_mode else "SIDEWAYS"
    recent = candles[-24:] if len(candles) >= 24 else candles
    r_high = max(float(c["high"]) for c in recent)
    r_low = min(float(c["low"]) for c in recent)
    total_span = max(1e-6, r_high - r_low)
    net_move = abs(float(recent[-1]["close"]) - float(recent[0]["open"]))
    efficiency = net_move / total_span

    mid = (r_high + r_low) / 2.0
    mid_crosses = 0
    prev_above = float(recent[0]["close"]) >= mid
    for c in recent[1:]:
        cur_above = float(c["close"]) >= mid
        if cur_above != prev_above:
            mid_crosses += 1
            prev_above = cur_above

    if total_span <= atr * 3.2 or (mid_crosses >= 3 and efficiency <= 0.40):
        return "SIDEWAYS"
    if efficiency <= 0.22 and mid_crosses >= 2 and len(recent) >= 16:
        return "SIDEWAYS"
    return "SWING"


def _collect_reversal_anchors(
    candles: Sequence[Dict[str, Any]],
    profile: Dict[str, Any],
    atr: float,
) -> List[Dict[str, Any]]:
    """Extracts historical reversal swing origins & extreme peaks/troughs."""
    n = len(candles)
    lr = min(int(profile["pivot_lr"]), max(2, (n - 2) // 4))
    rev_min = atr * float(profile["rev_atr"])
    start_idx = max(0, n - int(profile["lookback"]))
    anchors: List[Dict[str, Any]] = []

    for i in range(start_idx + lr, n - lr):
        hi = float(candles[i]["high"])
        lo = float(candles[i]["low"])
        op = float(candles[i]["open"])
        cl = float(candles[i]["close"])
        t_val = candles[i].get("time", i)

        is_swing_high = all(float(candles[j]["high"]) <= hi for j in range(i - lr, i + lr + 1) if j != i)
        is_swing_low = all(float(candles[j]["low"]) >= lo for j in range(i - lr, i + lr + 1) if j != i)

        fwd_end = min(n, i + lr * 3 + 3)
        if is_swing_high:
            fwd_min_close = min(float(candles[k]["close"]) for k in range(i + 1, fwd_end))
            drop = hi - fwd_min_close
            if drop >= rev_min * 0.70:
                anchors.append({
                    "price": hi,
                    "body_edge": max(op, cl),
                    "side": "RESISTANCE",
                    "kind": "REVERSAL_HIGH",
                    "index": i,
                    "time": t_val,
                    "strength": 2.2 + min(3.5, drop / max(1e-6, atr)),
                    "source": "Prior Reversal High",
                })

        if is_swing_low:
            fwd_max_close = max(float(candles[k]["close"]) for k in range(i + 1, fwd_end))
            bounce = fwd_max_close - lo
            if bounce >= rev_min * 0.70:
                anchors.append({
                    "price": lo,
                    "body_edge": min(op, cl),
                    "side": "SUPPORT",
                    "kind": "REVERSAL_LOW",
                    "index": i,
                    "time": t_val,
                    "strength": 2.2 + min(3.5, bounce / max(1e-6, atr)),
                    "source": "Prior Reversal Low",
                })

    # Always include the absolute unbroken lookback High / Low if significant reversal happened off it
    if n >= 6:
        window = candles[start_idx:]
        hi_bar = max(enumerate(window), key=lambda kv: float(kv[1]["high"]))
        lo_bar = min(enumerate(window), key=lambda kv: float(kv[1]["low"]))
        hi_idx = start_idx + hi_bar[0]
        lo_idx = start_idx + lo_bar[0]
        anchors.append({
            "price": float(hi_bar[1]["high"]),
            "body_edge": max(float(hi_bar[1]["open"]), float(hi_bar[1]["close"])),
            "side": "RESISTANCE",
            "kind": "REVERSAL_HIGH",
            "index": hi_idx,
            "time": hi_bar[1].get("time", hi_idx),
            "strength": 3.4,
            "source": "Lookback Extreme High",
        })
        anchors.append({
            "price": float(lo_bar[1]["low"]),
            "body_edge": min(float(lo_bar[1]["open"]), float(lo_bar[1]["close"])),
            "side": "SUPPORT",
            "kind": "REVERSAL_LOW",
            "index": lo_idx,
            "time": lo_bar[1].get("time", lo_idx),
            "strength": 3.4,
            "source": "Lookback Extreme Low",
        })

    return anchors


def _collect_htf_prior_levels(
    htf_candles: Sequence[Dict[str, Any]],
    current_candles: Sequence[Dict[str, Any]],
    atr: float,
) -> List[Dict[str, Any]]:
    """Extracts previously reached swing highs/lows from HTF/1D candles near visible price range."""
    if not htf_candles or len(htf_candles) < 5 or not current_candles:
        return []
    cur_low = min(float(c["low"]) for c in current_candles)
    cur_high = max(float(c["high"]) for c in current_candles)
    pad = max(atr * 1.5, min(atr * 2.5, (cur_high - cur_low) * 0.14))
    min_px = cur_low - pad
    max_px = cur_high + pad

    last_t = current_candles[-1].get("time", len(current_candles) - 1)
    first_t = current_candles[0].get("time", 0)
    last_close = float(current_candles[-1]["close"])
    levels: List[Dict[str, Any]] = []

    n_htf = len(htf_candles)
    # Exclude only the active current day's incomplete tail from "previously reached" count
    for i in range(2, max(2, n_htf - 1)):
        c = htf_candles[i]
        hi = float(c["high"])
        lo = float(c["low"])
        t_htf = c.get("time", i)
        if min_px <= hi <= max_px:
            is_peak = all(float(htf_candles[j]["high"]) <= hi for j in range(max(0, i - 2), min(n_htf, i + 3)) if j != i)
            if is_peak:
                levels.append({
                    "price": hi,
                    "body_edge": max(float(c["open"]), float(c["close"])),
                    "side": "RESISTANCE" if hi >= last_close - atr * 0.5 else "SUPPORT",
                    "kind": "HTF_PRIOR_LEVEL",
                    "index": 0,
                    "time": first_t,
                    "htf_time": t_htf,
                    "strength": 3.0,
                    "source": "HTF Prior Reached High",
                })
        if min_px <= lo <= max_px:
            is_trough = all(float(htf_candles[j]["low"]) >= lo for j in range(max(0, i - 2), min(n_htf, i + 3)) if j != i)
            if is_trough:
                levels.append({
                    "price": lo,
                    "body_edge": min(float(c["open"]), float(c["close"])),
                    "side": "SUPPORT" if lo <= last_close + atr * 0.5 else "RESISTANCE",
                    "kind": "HTF_PRIOR_LEVEL",
                    "index": 0,
                    "time": first_t,
                    "htf_time": t_htf,
                    "strength": 3.0,
                    "source": "HTF Prior Reached Low",
                })

    # Include latest HTF yesterday high/low as well
    if n_htf >= 2:
        prev_htf = htf_candles[-2]
        for key, side, lbl in (("high", "RESISTANCE", "HTF Prev High"), ("low", "SUPPORT", "HTF Prev Low")):
            px = float(prev_htf[key])
            if min_px <= px <= max_px:
                levels.append({
                    "price": px,
                    "body_edge": px,
                    "side": side,
                    "kind": "HTF_PRIOR_LEVEL",
                    "index": 0,
                    "time": last_t,
                    "strength": 2.8,
                    "source": lbl,
                })

    return levels


def _cluster_anchors(
    anchors: Sequence[Dict[str, Any]],
    candles: Sequence[Dict[str, Any]],
    profile: Dict[str, Any],
    atr: float,
    regime: str,
) -> List[Dict[str, Any]]:
    """Merges nearby reversal/structural anchors and calibrates pre-reach + post-break buffers."""
    if not anchors:
        return []
    merge_dist = atr * float(profile["merge_atr"]) * 0.72
    ordered = sorted(anchors, key=lambda a: float(a["price"]))
    clusters: List[List[Dict[str, Any]]] = []

    for item in ordered:
        px = float(item["price"])
        if not clusters:
            clusters.append([item])
            continue
        cur_center = sum(float(x["price"]) for x in clusters[-1]) / len(clusters[-1])
        cur_min = min(float(x["price"]) for x in clusters[-1])
        if abs(px - cur_center) <= merge_dist and abs(px - cur_min) <= merge_dist * 1.45:
            clusters[-1].append(item)
        else:
            clusters.append([item])

    last_close = float(candles[-1]["close"])
    base_half = atr * float(profile["base_atr"])
    regime_scale = 0.88 if regime == "SIDEWAYS" else 1.08
    n_bars = len(candles)
    start_idx = max(0, n_bars - int(profile["lookback"]))
    pre_tol = atr * float(profile["pre_atr"])
    brk_tol = atr * float(profile["brk_atr"])
    zones: List[Dict[str, Any]] = []

    for z_idx, grp in enumerate(clusters):
        weights = [float(g.get("strength", 1.5)) for g in grp]
        total_w = max(1e-6, sum(weights))
        center = sum(float(g["price"]) * w for g, w in zip(grp, weights)) / total_w

        low_anchor = min(min(float(g["price"]), float(g.get("body_edge", g["price"]))) for g in grp)
        high_anchor = max(max(float(g["price"]), float(g.get("body_edge", g["price"]))) for g in grp)
        spread = max(0.0, high_anchor - low_anchor)
        half_band = max(base_half * regime_scale, min(atr * 1.15, spread * 0.55 + base_half * 0.45))

        zone_low = low_anchor - half_band * 0.55
        zone_high = high_anchor + half_band * 0.55

        if last_close > zone_high + base_half * 0.25:
            role = "SUPPORT"
        elif last_close < zone_low - base_half * 0.25:
            role = "RESISTANCE"
        else:
            sup_w = sum(w for g, w in zip(grp, weights) if g.get("side") == "SUPPORT")
            res_w = sum(w for g, w in zip(grp, weights) if g.get("side") == "RESISTANCE")
            role = "SUPPORT" if sup_w >= res_w else "RESISTANCE"

        pre_reach_hits = 0
        post_break_hits = 0
        exact_hits = 0
        max_overshoot = 0.0
        max_pre_gap = 0.0

        earliest_reach_idx = n_bars
        has_external_prior = any(g.get("kind") in ("HTF_PRIOR_LEVEL", "STRUCTURAL_LEVEL") for g in grp)
        if has_external_prior:
            earliest_reach_idx = -1

        for k in range(start_idx, n_bars):
            bar = candles[k]
            bh = float(bar["high"])
            bl = float(bar["low"])
            bc = float(bar["close"])
            if bh >= zone_low and bl <= zone_high:
                exact_hits += 1
                earliest_reach_idx = min(earliest_reach_idx, k)
                if role == "SUPPORT" and bl < zone_low:
                    post_break_hits += 1
                    max_overshoot = max(max_overshoot, min(brk_tol, zone_low - bl))
                elif role == "RESISTANCE" and bh > zone_high:
                    post_break_hits += 1
                    max_overshoot = max(max_overshoot, min(brk_tol, bh - zone_high))
            elif role == "SUPPORT" and zone_high < bl <= zone_high + pre_tol and bc > bl:
                pre_reach_hits += 1
                earliest_reach_idx = min(earliest_reach_idx, k)
                max_pre_gap = max(max_pre_gap, bl - zone_high)
            elif role == "RESISTANCE" and zone_low - pre_tol <= bh < zone_low and bc < bh:
                pre_reach_hits += 1
                earliest_reach_idx = min(earliest_reach_idx, k)
                max_pre_gap = max(max_pre_gap, zone_low - bh)

        if role == "SUPPORT":
            zone_low -= max_overshoot * 0.45
            zone_high += max_pre_gap * 0.45
        else:
            zone_high += max_overshoot * 0.45
            zone_low -= max_pre_gap * 0.45

        max_width = atr * (1.85 if regime == "SIDEWAYS" else 2.25)
        if (zone_high - zone_low) > max_width:
            if role == "RESISTANCE":
                zone_low = zone_high - max_width
            else:
                zone_high = zone_low + max_width

        sources = []
        for g in grp:
            src = str(g.get("source", ""))
            if src and src not in sources:
                sources.append(src)

        spot_time = grp[-1].get("time", candles[-1].get("time"))
        spot_price = center
        spot_index = int(grp[-1].get("index", max(0, n_bars - 1)))

        zone_score = round(sum(weights) + 0.5 * exact_hits + 0.4 * pre_reach_hits + 0.4 * post_break_hits, 2)
        zones.append({
            "id": f"RZ_{z_idx + 1}",
            "role": role,
            "regime": regime,
            "timeframe_mode": profile["mode"],
            "center_price": round(center, 2),
            "zone_low": round(zone_low, 2),
            "zone_high": round(zone_high, 2),
            "touches": len(grp) + exact_hits,
            "pre_reach_count": pre_reach_hits,
            "post_break_count": post_break_hits,
            "earliest_reach_idx": earliest_reach_idx,
            "has_external_prior": has_external_prior,
            "score": zone_score,
            "sources": sources,
            "has_past_reversal": any(g.get("kind") in ("REVERSAL_HIGH", "REVERSAL_LOW", "HTF_PRIOR_LEVEL") for g in grp),
            "zone_origin": "PAST_AND_POTENTIAL" if (len(sources) > 1 or exact_hits > 0) else (
                "PAST_REVERSAL" if any(g.get("kind") in ("REVERSAL_HIGH", "REVERSAL_LOW", "HTF_PRIOR_LEVEL") for g in grp) else "POTENTIAL_LEVEL"
            ),
            "spot_index": spot_index,
            "spot_time": spot_time,
            "spot_price": round(spot_price, 2),
            "confirmed": False,
            "blinking": False,
            "reversal_confirmed": False,
            "reversal_pts": 0.0,
            "trigger_type": None,
            "confirmed_pattern": None,
            "confirmed_pattern_id": None,
            "confirmed_category": None,
            "confirmed_bias": None,
            "confirmed_index": None,
            "confirmed_time": None,
            "confirmed_price": None,
            "distance_pts": round(abs(last_close - center), 2),
        })

    return zones


def _index_ltf_patterns(
    candles: Sequence[Dict[str, Any]],
    profile: Dict[str, Any],
    ltf_candles: Optional[Sequence[Dict[str, Any]]],
    ltf_timeframe: str,
) -> Dict[int, List[Dict[str, Any]]]:
    """Maps LTF candle patterns (e.g. 5m Evening Star) onto containing current-TF bars."""
    if not ltf_candles or len(ltf_candles) < 3 or not candles:
        return {}
    bar_sec = int(profile.get("bar_sec", 3600))
    if bar_sec <= 300:
        return {}
    ltf_matches = identify_candle_patterns(ltf_candles, timeframe=ltf_timeframe, trend_context=False)
    if not ltf_matches:
        return {}

    mapped: Dict[int, List[Dict[str, Any]]] = {}
    times = [int(c.get("time", 0) or 0) for c in candles]
    for m in ltf_matches:
        mt = int(m.get("time", 0) or 0)
        if mt <= 0:
            continue
        # Find parent bar covering [times[i], times[i] + bar_sec)
        for i in range(len(candles) - 1, -1, -1):
            if times[i] <= mt < times[i] + bar_sec:
                ltf_item = dict(m)
                ltf_item["name"] = f"{m['name']} ({ltf_timeframe.upper()})"
                ltf_item["ltf_price"] = float(ltf_candles[m["index"]]["high"] if m.get("bias") == "BEARISH" else ltf_candles[m["index"]]["low"])
                mapped.setdefault(i, []).append(ltf_item)
                break
    return mapped


def _confirm_zone_reactions(
    zones: List[Dict[str, Any]],
    candles: Sequence[Dict[str, Any]],
    timeframe: str,
    profile: Dict[str, Any],
    atr: float,
    active_lookback_bars: Optional[int] = None,
    ltf_candles: Optional[Sequence[Dict[str, Any]]] = None,
    ltf_timeframe: str = "5m",
) -> List[Dict[str, Any]]:
    """
    Confirms reaction spots across the active session / scan window when:
      1) Level was previously reached (or is a HTF/structural prior place)
      2) Single or Multi-Candle pattern formed at that zone
      3) Price confirmed reversal afterward AND zone remains unbroken.
    """
    if not zones or not candles:
        return zones

    raw_matches = identify_candle_patterns(candles, timeframe=timeframe, trend_context=False)
    ltf_by_idx = _index_ltf_patterns(candles, profile, ltf_candles, ltf_timeframe)

    n_bars = len(candles)
    scan_bars = int(active_lookback_bars if active_lookback_bars is not None else profile["scan_bars"])
    scan_start = max(0, n_bars - scan_bars)

    by_idx: Dict[int, List[Dict[str, Any]]] = {}
    for m in raw_matches:
        idx = int(m["index"])
        if idx >= scan_start:
            by_idx.setdefault(idx, []).append(m)
    for idx, items in ltf_by_idx.items():
        if idx >= scan_start:
            by_idx.setdefault(idx, []).extend(items)

    pre_tol = atr * float(profile["pre_atr"])
    brk_tol = atr * float(profile["brk_atr"])
    close_tol = atr * 0.40
    min_reversal_move = atr * 0.70

    for z in zones:
        role = z["role"]
        z_low = float(z["zone_low"])
        z_high = float(z["zone_high"])
        center = float(z["center_price"])
        target_bias = "BULLISH" if role == "SUPPORT" else "BEARISH"
        earliest_reach_idx = int(z.get("earliest_reach_idx", n_bars))
        has_external_prior = bool(z.get("has_external_prior", False))
        candidates: List[Tuple[int, str, float, Dict[str, Any], float]] = []

        # Collect valid confirmed spots in scan window, preferring IN_ZONE / POST_BREAK & triple/multi patterns over slightly later PRE_REACH bars
        for idx in range(n_bars - 1, scan_start - 1, -1):
            c = candles[idx]
            lo = float(c["low"])
            hi = float(c["high"])
            cl = float(c["close"])
            prev_lo = float(candles[idx - 1]["low"]) if idx >= 1 else lo
            prev_hi = float(candles[idx - 1]["high"]) if idx >= 1 else hi

            trigger_type: Optional[str] = None
            spot_px = center
            trig_rank = 0

            if role == "SUPPORT":
                broke_and_reclaimed = (min(lo, prev_lo) < z_low and min(lo, prev_lo) >= z_low - brk_tol and cl >= z_low)
                touched_zone = (lo <= z_high and hi >= z_low)
                close_to_prev = (abs(lo - center) <= close_tol or abs(cl - center) <= close_tol)
                pre_reach = (z_high < lo <= z_high + pre_tol)

                if broke_and_reclaimed:
                    trigger_type = "POST_BREAK_RECLAIM"
                    spot_px = lo
                    trig_rank = 3
                elif touched_zone:
                    trigger_type = "IN_ZONE"
                    spot_px = max(z_low, min(z_high, lo))
                    trig_rank = 3
                elif close_to_prev:
                    trigger_type = "CLOSE_PREV_LEVEL"
                    spot_px = lo
                    trig_rank = 2
                elif pre_reach:
                    trigger_type = "PRE_REACH"
                    spot_px = lo
                    trig_rank = 1
            else:
                broke_and_reclaimed = (max(hi, prev_hi) > z_high and max(hi, prev_hi) <= z_high + brk_tol and cl <= z_high)
                touched_zone = (hi >= z_low and lo <= z_high)
                close_to_prev = (abs(hi - center) <= close_tol or abs(cl - center) <= close_tol)
                pre_reach = (z_low - pre_tol <= hi < z_low)

                if broke_and_reclaimed:
                    trigger_type = "POST_BREAK_RECLAIM"
                    spot_px = hi
                    trig_rank = 3
                elif touched_zone:
                    trigger_type = "IN_ZONE"
                    spot_px = max(z_low, min(z_high, hi))
                    trig_rank = 3
                elif close_to_prev:
                    trigger_type = "CLOSE_PREV_LEVEL"
                    spot_px = hi
                    trig_rank = 2
                elif pre_reach:
                    trigger_type = "PRE_REACH"
                    spot_px = hi
                    trig_rank = 1

            if trigger_type is None:
                continue

            cands = [m for m in by_idx.get(idx, []) if m.get("bias") == target_bias]
            if not cands:
                continue

            prior_reached = has_external_prior or (earliest_reach_idx < idx)
            if not prior_reached and idx >= 2:
                if role == "RESISTANCE" and max(float(candles[j]["high"]) for j in range(max(0, idx - 3), idx)) >= z_low - pre_tol:
                    prior_reached = True
                elif role == "SUPPORT" and min(float(candles[j]["low"]) for j in range(max(0, idx - 3), idx)) <= z_high + pre_tol:
                    prior_reached = True
            if not prior_reached:
                continue

            post_bars = candles[idx + 1 :] if idx + 1 < n_bars else []
            invalidated = False
            reversal_pts = 0.0
            reversal_confirmed = False

            if role == "SUPPORT":
                anchor_ref = max(hi, cl)
                min_post_close = min((float(b["close"]) for b in post_bars), default=cl)
                if min_post_close < z_low - brk_tol * 0.8:
                    invalidated = True
                max_post_high = max((float(b["high"]) for b in post_bars), default=hi)
                max_post_close = max((float(b["close"]) for b in post_bars), default=cl)
                reversal_pts = max(0.0, max_post_high - lo)
                if idx >= n_bars - 2:
                    reversal_confirmed = (max_post_close > anchor_ref) or (cl > float(c["open"]) and (cl - lo) >= 0.5 * atr) or (len(post_bars) == 0)
                else:
                    reversal_confirmed = (max_post_close > hi or (max_post_close - cl) >= min_reversal_move)
            else:
                anchor_ref = min(lo, cl)
                max_post_close = max((float(b["close"]) for b in post_bars), default=cl)
                if max_post_close > z_high + brk_tol * 0.8:
                    invalidated = True
                min_post_low = min((float(b["low"]) for b in post_bars), default=lo)
                min_post_close = min((float(b["close"]) for b in post_bars), default=cl)
                reversal_pts = max(0.0, hi - min_post_low)
                if idx >= n_bars - 2:
                    reversal_confirmed = (min_post_close < anchor_ref) or (cl < float(c["open"]) and (hi - cl) >= 0.5 * atr) or (len(post_bars) == 0)
                else:
                    reversal_confirmed = (min_post_close < lo or (cl - min_post_close) >= min_reversal_move)

            if invalidated or not reversal_confirmed:
                continue

            cat_rank = {"triple": 3, "double": 2, "single": 1}
            cands.sort(key=lambda x: cat_rank.get(str(x.get("category", "")), 0), reverse=True)
            best_match = cands[0]
            pat_rank = cat_rank.get(str(best_match.get("category", "")), 1)
            candidates.append((idx, trigger_type, spot_px, best_match, reversal_pts, (trig_rank, pat_rank, idx)))

        if candidates:
            # Prefer a later distinct swing (>= 8 bars newer) over an older swing,
            # while within the same swing (<= 8 bars), prefer higher trig_rank (IN_ZONE/POST_BREAK) and pat_rank (triple/double/single).
            newest_idx = max(item[0] for item in candidates)
            latest_swing_cands = [item for item in candidates if (newest_idx - item[0]) <= 3]
            latest_swing_cands.sort(key=lambda item: item[5], reverse=True)
            idx, trigger_type, spot_px, best_match, reversal_pts, _ = latest_swing_cands[0]
            if "ltf_price" in best_match:
                spot_px = float(best_match["ltf_price"])
            else:
                spot_px = float(candles[idx]["low"] if role == "SUPPORT" else candles[idx]["high"])

            z["confirmed"] = True
            z["blinking"] = True
            z["reversal_confirmed"] = True
            z["reversal_pts"] = round(reversal_pts, 2)
            z["trigger_type"] = trigger_type
            z["confirmed_pattern"] = best_match["name"]
            z["confirmed_pattern_id"] = best_match["pattern_id"]
            z["confirmed_category"] = best_match["category"]
            z["confirmed_bias"] = best_match["bias"]
            z["confirmed_index"] = idx
            z["confirmed_time"] = candles[idx].get("time")
            z["confirmed_price"] = round(spot_px, 2)
            z["spot_index"] = idx
            z["spot_time"] = candles[idx].get("time")
            z["spot_price"] = round(spot_px, 2)

    return zones


def detect_reaction_zones(
    candles: Sequence[Dict[str, Any]],
    timeframe: str = "5m",
    structural_levels: Optional[Sequence[Dict[str, Any]]] = None,
    active_lookback_bars: Optional[int] = None,
    max_zones: int = 8,
    htf_candles: Optional[Sequence[Dict[str, Any]]] = None,
    ltf_candles: Optional[Sequence[Dict[str, Any]]] = None,
    ltf_timeframe: str = "5m",
) -> Dict[str, Any]:
    """
    Detects adaptive Reaction Zones on an OHLC series, merges HTF prior levels
    + optional structural levels (PDH/PDL, POC, OI Walls, CPR), classifies Sideways
    vs Swing context, and confirms + blinks spots where price previously reached a
    level, formed a candle pattern, and reversed.
    """
    if not candles or len(candles) < 8:
        return {
            "timeframe": str(timeframe or "5m").upper(),
            "timeframe_mode": get_timeframe_rz_profile(timeframe)["mode"],
            "regime": "INSUFFICIENT_DATA",
            "atr": 0.0,
            "zones": [],
            "confirmed_zones": [],
        }

    profile = get_timeframe_rz_profile(timeframe)
    atr = _compute_atr_14(candles)
    regime = _detect_market_regime(candles, atr, timeframe=timeframe)

    anchors = _collect_reversal_anchors(candles, profile, atr)

    if htf_candles:
        anchors.extend(_collect_htf_prior_levels(htf_candles, candles, atr))

    if structural_levels:
        last_t = candles[-1].get("time", len(candles) - 1)
        last_idx = len(candles) - 1
        last_close = float(candles[-1]["close"])
        for lv in structural_levels:
            px = lv.get("price")
            if px is None:
                continue
            px_f = float(px)
            if px_f <= 0:
                continue
            side = str(lv.get("side") or ("SUPPORT" if px_f <= last_close else "RESISTANCE")).upper()
            anchors.append({
                "price": px_f,
                "body_edge": px_f,
                "side": side,
                "kind": "STRUCTURAL_LEVEL",
                "index": last_idx,
                "time": last_t,
                "strength": float(lv.get("strength", 2.4)),
                "source": str(lv.get("label") or lv.get("source") or "Key Level"),
            })

    zones = _cluster_anchors(anchors, candles, profile, atr, regime)
    zones = _confirm_zone_reactions(
        zones,
        candles,
        timeframe=timeframe,
        profile=profile,
        atr=atr,
        active_lookback_bars=active_lookback_bars,
        ltf_candles=ltf_candles,
        ltf_timeframe=ltf_timeframe,
    )

    zones.sort(
        key=lambda z: (
            1 if z["confirmed"] else 0,
            int(z.get("confirmed_index") or -1),
            float(z["score"]) + min(3.0, float(z.get("reversal_pts", 0)) / max(1.0, atr)) - (float(z["distance_pts"]) / max(1.0, atr * 10.0)),
        ),
        reverse=True,
    )

    # Deduplicate overlapping bands & identical confirmation candles so spots never stack on the same level
    deduped: List[Dict[str, Any]] = []
    seen_confirm_keys = set()
    for z in zones:
        if z["confirmed"]:
            ck = (z["role"], int(z.get("confirmed_index") or -1))
            if ck in seen_confirm_keys:
                continue
        overlaps = False
        for kept in deduped:
            if kept["role"] != z["role"]:
                continue
            ov_lo = max(float(kept["zone_low"]), float(z["zone_low"]))
            ov_hi = min(float(kept["zone_high"]), float(z["zone_high"]))
            if ov_hi >= ov_lo - atr * 0.25:
                overlaps = True
                break
        if overlaps:
            continue
        deduped.append(z)
        if z["confirmed"]:
            seen_confirm_keys.add((z["role"], int(z.get("confirmed_index") or -1)))

    zones = deduped[:max_zones] if max_zones > 0 else deduped

    confirmed_zones = [z for z in zones if z["confirmed"]]
    return {
        "timeframe": str(timeframe or "5m").upper(),
        "timeframe_mode": profile["mode"],
        "regime": regime,
        "atr": round(atr, 2),
        "zones": zones,
        "confirmed_zones": confirmed_zones,
    }
