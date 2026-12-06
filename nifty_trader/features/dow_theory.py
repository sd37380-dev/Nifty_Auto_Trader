"""
Dow Theory Market Structure & Next Move Prediction Engine.

Implements classic Dow Theory structural analysis across any timeframe
(1m, 3m, 5m, 15m, 30m, 1h, 4h, 1D, 1W):
  1. Scale-invariant Swing High / Swing Low detection with alternating zigzag
  2. Structural labels: HH (Higher High), HL (Higher Low), LH (Lower High), LL (Lower Low)
  3. Primary Trend & Change of Character (CHoCH / BOS) detection
  4. Volume Confirmation (Dow Principle: volume expands in the direction of primary trend)
  5. Next Move Prediction Add-On:
     - Pullback / Entry Zone (50% - 61.8% retracement of active swing)
     - Breakout / Breakdown Trigger level
     - Measured Move Target 1 (0.618x) & Target 2 (1.000x)
     - Trend Invalidation / Flip level & Flip target
     - Confidence score (0 - 100%)
"""

from typing import Any, Dict, List, Optional, Sequence


def _to_unix_sec(ts: Any) -> int:
    if isinstance(ts, (int, float)):
        return int(ts)
    if isinstance(ts, dict) and "year" in ts:
        from datetime import datetime, timezone
        return int(datetime(int(ts["year"]), int(ts["month"]), int(ts["day"]), tzinfo=timezone.utc).timestamp())
    return int(ts or 0)


def detect_swing_points(
    candles: Sequence[Dict[str, Any]],
    left_bars: int = 3,
    right_bars: int = 3,
) -> List[Dict[str, Any]]:
    """
    Detects alternating Swing Highs and Swing Lows and labels them HH/HL/LH/LL.
    """
    n = len(candles)
    if n < left_bars + right_bars + 1:
        return []

    raw_pivots: List[Dict[str, Any]] = []
    for i in range(left_bars, n - right_bars):
        hi = float(candles[i]["high"])
        lo = float(candles[i]["low"])

        is_sh = True
        for j in range(i - left_bars, i + right_bars + 1):
            if j == i:
                continue
            other_hi = float(candles[j]["high"])
            if j < i and other_hi > hi:
                is_sh = False
                break
            if j > i and other_hi >= hi:
                is_sh = False
                break

        is_sl = True
        for j in range(i - left_bars, i + right_bars + 1):
            if j == i:
                continue
            other_lo = float(candles[j]["low"])
            if j < i and other_lo < lo:
                is_sl = False
                break
            if j > i and other_lo <= lo:
                is_sl = False
                break

        if is_sh:
            raw_pivots.append({
                "index": i,
                "time": candles[i]["time"],
                "unixSec": _to_unix_sec(candles[i]["time"]),
                "kind": "HIGH",
                "price": round(hi, 2),
                "volume": float(candles[i].get("volume") or 0),
            })
        if is_sl:
            raw_pivots.append({
                "index": i,
                "time": candles[i]["time"],
                "unixSec": _to_unix_sec(candles[i]["time"]),
                "kind": "LOW",
                "price": round(lo, 2),
                "volume": float(candles[i].get("volume") or 0),
            })

    if not raw_pivots:
        return []

    # Enforce alternating HIGH -> LOW -> HIGH -> LOW zigzag
    alternating: List[Dict[str, Any]] = []
    for p in raw_pivots:
        if not alternating:
            alternating.append(p)
            continue
        last = alternating[-1]
        if p["kind"] == last["kind"]:
            if p["kind"] == "HIGH" and p["price"] >= last["price"]:
                alternating[-1] = p
            elif p["kind"] == "LOW" and p["price"] <= last["price"]:
                alternating[-1] = p
        else:
            alternating.append(p)

    # Label HH, LH, HL, LL
    prev_high: Optional[float] = None
    prev_low: Optional[float] = None
    for p in alternating:
        if p["kind"] == "HIGH":
            if prev_high is None:
                p["label"] = "H"
            elif p["price"] > prev_high:
                p["label"] = "HH"
            else:
                p["label"] = "LH"
            prev_high = p["price"]
        else:
            if prev_low is None:
                p["label"] = "L"
            elif p["price"] > prev_low:
                p["label"] = "HL"
            else:
                p["label"] = "LL"
            prev_low = p["price"]

    return alternating


def analyze_dow_theory(
    candles: Sequence[Dict[str, Any]],
    timeframe: str = "5m",
    pivot_left: int = 3,
    pivot_right: int = 3,
) -> Dict[str, Any]:
    """
    Computes full Dow Theory structure, volume confirmation, and Next Move
    prediction levels (entry pullback zone, trigger, Target 1, Target 2,
    invalidation/flip level, and confidence).
    """
    ordered = sorted(list(candles or []), key=lambda c: _to_unix_sec(c.get("time")))
    if len(ordered) < 10:
        return {
            "timeframe": timeframe,
            "trend": "INSUFFICIENT_DATA",
            "bias": "NEUTRAL",
            "phase": "WAITING",
            "structure_code": "--",
            "volume_confirmation": "NEUTRAL",
            "volume_ratio": 1.0,
            "confidence": 0,
            "swings": [],
            "zigzag": [],
            "last_sh": None,
            "last_sl": None,
            "prev_sh": None,
            "prev_sl": None,
            "next_move": None,
            "summary": "Need at least 10 candles for Dow Theory analysis.",
        }

    swings = detect_swing_points(ordered, left_bars=pivot_left, right_bars=pivot_right)
    highs = [s for s in swings if s["kind"] == "HIGH"]
    lows = [s for s in swings if s["kind"] == "LOW"]

    # Fallback if too few swings on very short arrays: use smaller window
    if (len(highs) < 2 or len(lows) < 2) and pivot_left > 1:
        swings = detect_swing_points(ordered, left_bars=1, right_bars=1)
        highs = [s for s in swings if s["kind"] == "HIGH"]
        lows = [s for s in swings if s["kind"] == "LOW"]

    last_close = float(ordered[-1]["close"])
    last_sh = highs[-1] if highs else {"price": max(float(c["high"]) for c in ordered), "label": "H", "index": 0, "time": ordered[-1]["time"]}
    prev_sh = highs[-2] if len(highs) >= 2 else None
    last_sl = lows[-1] if lows else {"price": min(float(c["low"]) for c in ordered), "label": "L", "index": 0, "time": ordered[-1]["time"]}
    prev_sl = lows[-2] if len(lows) >= 2 else None

    sh_val = float(last_sh["price"])
    sl_val = float(last_sl["price"])
    swing_range = max(1.0, abs(sh_val - sl_val))

    has_hh = prev_sh is not None and sh_val > float(prev_sh["price"])
    has_lh = prev_sh is not None and sh_val < float(prev_sh["price"])
    has_hl = prev_sl is not None and sl_val > float(prev_sl["price"])
    has_ll = prev_sl is not None and sl_val < float(prev_sl["price"])

    broke_above_sh = last_close > sh_val
    broke_below_sl = last_close < sl_val

    trend = "CONSOLIDATION"
    bias = "NEUTRAL"
    phase = "ACCUMULATION / RANGE"
    structure_code = f"{last_sh.get('label', 'H')}+{last_sl.get('label', 'L')}"

    if has_hh and has_hl:
        if broke_below_sl:
            trend = "REVERSAL_BEAR"
            bias = "BEARISH"
            phase = "DISTRIBUTION / CHoCH BEAR"
            structure_code = "BOS-DOWN (LL Break)"
        else:
            trend = "UPTREND"
            bias = "BULLISH"
            phase = "PUBLIC PARTICIPATION (BULL)"
            structure_code = "HH + HL"
    elif has_lh and has_ll:
        if broke_above_sh:
            trend = "REVERSAL_BULL"
            bias = "BULLISH"
            phase = "ACCUMULATION / CHoCH BULL"
            structure_code = "BOS-UP (HH Break)"
        else:
            trend = "DOWNTREND"
            bias = "BEARISH"
            phase = "MARK-DOWN (BEAR)"
            structure_code = "LH + LL"
    elif broke_above_sh:
        trend = "UPTREND"
        bias = "BULLISH"
        phase = "BULLISH BREAKOUT"
        structure_code = "HH BREAK"
    elif broke_below_sl:
        trend = "DOWNTREND"
        bias = "BEARISH"
        phase = "BEARISH BREAKDOWN"
        structure_code = "LL BREAK"
    elif has_lh and has_hl:
        trend = "CONSOLIDATION"
        bias = "NEUTRAL"
        phase = "COILING TRIANGLE (LH+HL)"
        structure_code = "LH + HL"
    elif has_hh and has_ll:
        trend = "CONSOLIDATION"
        bias = "NEUTRAL"
        phase = "EXPANDING RANGE (HH+LL)"
        structure_code = "HH + LL"

    # Volume confirmation (Dow Principle: volume expands with primary trend)
    impulse_vols: List[float] = []
    pullback_vols: List[float] = []
    for k in range(1, len(swings)):
        a = swings[k - 1]
        b = swings[k]
        i0 = min(int(a["index"]), int(b["index"]))
        i1 = max(int(a["index"]), int(b["index"]))
        leg_vols = [float(ordered[idx].get("volume") or 0) for idx in range(i0, i1 + 1)]
        avg_v = sum(leg_vols) / max(1, len(leg_vols))
        is_up_leg = b["price"] >= a["price"]
        if bias == "BULLISH":
            (impulse_vols if is_up_leg else pullback_vols).append(avg_v)
        elif bias == "BEARISH":
            (impulse_vols if not is_up_leg else pullback_vols).append(avg_v)

    vol_ratio = 1.0
    vol_conf = "NEUTRAL"
    if impulse_vols and pullback_vols:
        mean_imp = sum(impulse_vols) / len(impulse_vols)
        mean_pb = sum(pullback_vols) / len(pullback_vols)
        if mean_pb > 0:
            vol_ratio = round(mean_imp / mean_pb, 2)
            if vol_ratio >= 1.05:
                vol_conf = "CONFIRMED"
            elif vol_ratio < 0.90:
                vol_conf = "DIVERGENT"

    # Confidence scoring
    confidence = 45
    if trend in ("UPTREND", "DOWNTREND"):
        confidence += 25
    elif trend in ("REVERSAL_BULL", "REVERSAL_BEAR"):
        confidence += 20
    if vol_conf == "CONFIRMED":
        confidence += 18
    elif vol_conf == "DIVERGENT":
        confidence -= 10
    if (bias == "BULLISH" and last_close > (sh_val + sl_val) / 2.0) or (
        bias == "BEARISH" and last_close < (sh_val + sl_val) / 2.0
    ):
        confidence += 12
    confidence = max(20, min(95, int(confidence)))

    # Add-On: Next Move Predict Levels
    rnd = lambda v: round(float(v), 2)
    if bias == "BULLISH":
        pb_high = rnd(sh_val - 0.382 * swing_range)
        pb_mid = rnd(sh_val - 0.500 * swing_range)
        pb_low = rnd(sh_val - 0.618 * swing_range)
        trigger = rnd(sh_val)
        anchor = max(sh_val, last_close) if broke_above_sh else sh_val
        t1 = rnd(anchor + 0.618 * swing_range)
        t2 = rnd(anchor + 1.000 * swing_range)
        inval = rnd(sl_val)
        flip_tgt = rnd(sl_val - 0.618 * swing_range)
        direction_label = "BULLISH CONTINUATION" if trend == "UPTREND" else "BULLISH REVERSAL (CHoCH)"
        summary = (
            f"{direction_label}: Watch HL pullback {pb_low:,.1f}–{pb_high:,.1f} (50% @ {pb_mid:,.1f}) "
            f"or breakout > {trigger:,.1f} → Targets {t1:,.1f} / {t2:,.1f} (Flip Bearish < {inval:,.1f})"
        )
    elif bias == "BEARISH":
        pb_low = rnd(sl_val + 0.382 * swing_range)
        pb_mid = rnd(sl_val + 0.500 * swing_range)
        pb_high = rnd(sl_val + 0.618 * swing_range)
        trigger = rnd(sl_val)
        anchor = min(sl_val, last_close) if broke_below_sl else sl_val
        t1 = rnd(anchor - 0.618 * swing_range)
        t2 = rnd(anchor - 1.000 * swing_range)
        inval = rnd(sh_val)
        flip_tgt = rnd(sh_val + 0.618 * swing_range)
        direction_label = "BEARISH CONTINUATION" if trend == "DOWNTREND" else "BEARISH REVERSAL (CHoCH)"
        summary = (
            f"{direction_label}: Watch LH bounce {pb_low:,.1f}–{pb_high:,.1f} (50% @ {pb_mid:,.1f}) "
            f"or breakdown < {trigger:,.1f} → Targets {t1:,.1f} / {t2:,.1f} (Flip Bullish > {inval:,.1f})"
        )
    else:
        pb_mid = rnd((sh_val + sl_val) / 2.0)
        pb_low = rnd(sl_val + 0.25 * swing_range)
        pb_high = rnd(sh_val - 0.25 * swing_range)
        trigger = rnd(sh_val)
        inval = rnd(sl_val)
        t1 = rnd(sh_val + 0.618 * swing_range)
        t2 = rnd(sh_val + 1.000 * swing_range)
        flip_tgt = rnd(sl_val - 0.618 * swing_range)
        direction_label = "RANGE BREAKOUT WATCH"
        summary = (
            f"CONSOLIDATION ({structure_code}): Breakout > {trigger:,.1f} → {t1:,.1f} | "
            f"Breakdown < {inval:,.1f} → {flip_tgt:,.1f} (Mid {pb_mid:,.1f})"
        )

    next_move = {
        "bias": bias,
        "direction_label": direction_label,
        "swing_range": rnd(swing_range),
        "pullback_zone_high": pb_high,
        "pullback_zone_mid": pb_mid,
        "pullback_zone_low": pb_low,
        "trigger_level": trigger,
        "target_1": t1,
        "target_2": t2,
        "invalidation_level": inval,
        "flip_target": flip_tgt,
        "confidence": confidence,
        "summary": summary,
    }

    zigzag = [{"time": s["time"], "value": s["price"]} for s in swings]

    return {
        "timeframe": timeframe,
        "trend": trend,
        "bias": bias,
        "phase": phase,
        "structure_code": structure_code,
        "volume_confirmation": vol_conf,
        "volume_ratio": vol_ratio,
        "confidence": confidence,
        "swings": swings,
        "zigzag": zigzag,
        "last_sh": last_sh,
        "last_sl": last_sl,
        "prev_sh": prev_sh,
        "prev_sl": prev_sl,
        "next_move": next_move,
        "summary": summary,
    }
