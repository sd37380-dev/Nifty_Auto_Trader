"""
Multi-Timeframe Auto Trendline Drawing & Prediction Engine.

Automatically computes optimal non-violated Ascending Support and Descending
Resistance trendlines across any timeframe (1m, 3m, 5m, 15m, 30m, 1h, 4h, 1d, 1w),
projects forward predicted trendline levels, detects channel/apex squeeze
convergence, and identifies live trendline breakouts/breakdowns.
"""

from typing import Any, Dict, List, Optional, Sequence, Tuple

from nifty_trader.features.dow_theory import _to_unix_sec, detect_swing_points


MTF_AUTO_MAP: Dict[str, str] = {
    "1m": "15m",
    "2m": "15m",
    "3m": "15m",
    "5m": "1h",
    "15m": "1h",
    "30m": "4h",
    "1h": "1d",
    "60m": "1d",
    "4h": "1d",
    "1d": "1w",
    "1w": "1w",
    "1wk": "1w",
}


def resolve_htf_for_timeframe(timeframe: str = "5m", requested_mtf: str = "auto_htf") -> str:
    """Resolves the Higher Timeframe (HTF) used for MTF trendline overlay."""
    req = str(requested_mtf or "current").strip().lower()
    if req in ("5m", "15m", "30m", "1h", "4h", "1d", "1w"):
        return req
    tf = str(timeframe or "5m").strip().lower()
    if req == "current":
        return tf
    return MTF_AUTO_MAP.get(tf, "1h")


def _infer_bar_step_sec(ordered: Sequence[Dict[str, Any]]) -> int:
    if len(ordered) < 2:
        return 300
    diffs = []
    for i in range(1, min(len(ordered), 25)):
        d = _to_unix_sec(ordered[i]["time"]) - _to_unix_sec(ordered[i - 1]["time"])
        if d > 0:
            diffs.append(d)
    if not diffs:
        return 300
    diffs.sort()
    return max(60, int(diffs[len(diffs) // 2]))


def _best_support_line(
    ordered: Sequence[Dict[str, Any]],
    lows: Sequence[Dict[str, Any]],
    price_tol: float,
) -> Optional[Dict[str, Any]]:
    """Finds best ascending (or flat) support line connecting two swing lows."""
    n_bars = len(ordered)
    candidates: List[Dict[str, Any]] = list(lows)

    # Fallback anchors if fewer than 2 swing lows
    if len(candidates) < 2 and n_bars >= 6:
        mid = n_bars // 2
        i1 = min(range(0, mid), key=lambda k: float(ordered[k]["low"]))
        i2 = min(range(mid, n_bars), key=lambda k: float(ordered[k]["low"]))
        candidates = [
            {
                "index": i1,
                "time": ordered[i1]["time"],
                "unixSec": _to_unix_sec(ordered[i1]["time"]),
                "price": round(float(ordered[i1]["low"]), 2),
            },
            {
                "index": i2,
                "time": ordered[i2]["time"],
                "unixSec": _to_unix_sec(ordered[i2]["time"]),
                "price": round(float(ordered[i2]["low"]), 2),
            },
        ]

    if len(candidates) < 2:
        return None

    best_score: Optional[Tuple[int, int, int, int]] = None
    best_pair: Optional[Tuple[Dict[str, Any], Dict[str, Any], float, float, int, int]] = None

    recent = candidates[-10:]
    for a_idx in range(len(recent) - 1):
        p1 = recent[a_idx]
        for b_idx in range(a_idx + 1, len(recent)):
            p2 = recent[b_idx]
            idx1 = int(p1["index"])
            idx2 = int(p2["index"])
            if idx2 <= idx1:
                continue
            y1 = float(p1["price"])
            y2 = float(p2["price"])
            if y2 < y1:
                # Prefer ascending or horizontal support for support line;
                # allow slight downward only if no ascending exists (penalized)
                slope_ok = 0
            else:
                slope_ok = 1
            slope_bar = (y2 - y1) / float(idx2 - idx1)

            violations = 0
            touches = 0
            for k in range(idx1, n_bars):
                line_y = y1 + slope_bar * float(k - idx1)
                close_k = float(ordered[k]["close"])
                low_k = float(ordered[k]["low"])
                if close_k < line_y - price_tol:
                    violations += 1
                if abs(low_k - line_y) <= price_tol:
                    touches += 1

            score = (slope_ok, -violations, touches, idx2)
            if best_score is None or score > best_score:
                best_score = score
                best_pair = (p1, p2, slope_bar, y1 + slope_bar * float((n_bars - 1) - idx1), violations, touches)

    if best_pair is None:
        return None

    p1, p2, slope_bar, cur_price, violations, touches = best_pair
    t1_sec = _to_unix_sec(p1["time"])
    t2_sec = _to_unix_sec(p2["time"])
    dt = max(1, t2_sec - t1_sec)
    slope_sec = (float(p2["price"]) - float(p1["price"])) / float(dt)

    return {
        "kind": "SUPPORT",
        "p1": {"index": int(p1["index"]), "time": p1["time"], "unixSec": t1_sec, "price": round(float(p1["price"]), 2)},
        "p2": {"index": int(p2["index"]), "time": p2["time"], "unixSec": t2_sec, "price": round(float(p2["price"]), 2)},
        "slope_per_bar": round(slope_bar, 4),
        "slope_per_sec": slope_sec,
        "current_price": round(cur_price, 2),
        "violations": violations,
        "touches": touches,
        "direction": "ASCENDING" if slope_bar > 0 else ("FLAT" if slope_bar == 0 else "DESCENDING"),
    }


def _best_resistance_line(
    ordered: Sequence[Dict[str, Any]],
    highs: Sequence[Dict[str, Any]],
    price_tol: float,
) -> Optional[Dict[str, Any]]:
    """Finds best descending (or flat) resistance line connecting two swing highs."""
    n_bars = len(ordered)
    candidates: List[Dict[str, Any]] = list(highs)

    if len(candidates) < 2 and n_bars >= 6:
        mid = n_bars // 2
        i1 = max(range(0, mid), key=lambda k: float(ordered[k]["high"]))
        i2 = max(range(mid, n_bars), key=lambda k: float(ordered[k]["high"]))
        candidates = [
            {
                "index": i1,
                "time": ordered[i1]["time"],
                "unixSec": _to_unix_sec(ordered[i1]["time"]),
                "price": round(float(ordered[i1]["high"]), 2),
            },
            {
                "index": i2,
                "time": ordered[i2]["time"],
                "unixSec": _to_unix_sec(ordered[i2]["time"]),
                "price": round(float(ordered[i2]["high"]), 2),
            },
        ]

    if len(candidates) < 2:
        return None

    best_score: Optional[Tuple[int, int, int, int]] = None
    best_pair: Optional[Tuple[Dict[str, Any], Dict[str, Any], float, float, int, int]] = None

    recent = candidates[-10:]
    for a_idx in range(len(recent) - 1):
        p1 = recent[a_idx]
        for b_idx in range(a_idx + 1, len(recent)):
            p2 = recent[b_idx]
            idx1 = int(p1["index"])
            idx2 = int(p2["index"])
            if idx2 <= idx1:
                continue
            y1 = float(p1["price"])
            y2 = float(p2["price"])
            slope_ok = 1 if y2 <= y1 else 0
            slope_bar = (y2 - y1) / float(idx2 - idx1)

            violations = 0
            touches = 0
            for k in range(idx1, n_bars):
                line_y = y1 + slope_bar * float(k - idx1)
                close_k = float(ordered[k]["close"])
                high_k = float(ordered[k]["high"])
                if close_k > line_y + price_tol:
                    violations += 1
                if abs(high_k - line_y) <= price_tol:
                    touches += 1

            score = (slope_ok, -violations, touches, idx2)
            if best_score is None or score > best_score:
                best_score = score
                best_pair = (p1, p2, slope_bar, y1 + slope_bar * float((n_bars - 1) - idx1), violations, touches)

    if best_pair is None:
        return None

    p1, p2, slope_bar, cur_price, violations, touches = best_pair
    t1_sec = _to_unix_sec(p1["time"])
    t2_sec = _to_unix_sec(p2["time"])
    dt = max(1, t2_sec - t1_sec)
    slope_sec = (float(p2["price"]) - float(p1["price"])) / float(dt)

    return {
        "kind": "RESISTANCE",
        "p1": {"index": int(p1["index"]), "time": p1["time"], "unixSec": t1_sec, "price": round(float(p1["price"]), 2)},
        "p2": {"index": int(p2["index"]), "time": p2["time"], "unixSec": t2_sec, "price": round(float(p2["price"]), 2)},
        "slope_per_bar": round(slope_bar, 4),
        "slope_per_sec": slope_sec,
        "current_price": round(cur_price, 2),
        "violations": violations,
        "touches": touches,
        "direction": "DESCENDING" if slope_bar < 0 else ("FLAT" if slope_bar == 0 else "ASCENDING"),
    }


def _line_series_points(
    ordered: Sequence[Dict[str, Any]],
    line_info: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    if not line_info or not ordered:
        return []
    idx1 = int(line_info["p1"]["index"])
    y1 = float(line_info["p1"]["price"])
    slope_bar = float(line_info["slope_per_bar"])
    pts: List[Dict[str, Any]] = []
    for k in range(idx1, len(ordered)):
        pts.append({
            "time": ordered[k]["time"],
            "value": round(y1 + slope_bar * float(k - idx1), 2),
        })
    return pts


def calculate_auto_trendlines(
    candles: Sequence[Dict[str, Any]],
    timeframe: str = "5m",
    pivot_len: int = 3,
    predict_bars: int = 12,
) -> Dict[str, Any]:
    """
    Computes Auto Support & Resistance Trendlines, historical plotted series,
    breakout/breakdown diagnostics, and forward Auto-Predict levels across
    any timeframe.
    """
    ordered = sorted(list(candles or []), key=lambda c: _to_unix_sec(c.get("time")))
    if len(ordered) < 8:
        return {
            "timeframe": timeframe,
            "status_signal": "INSUFFICIENT_DATA",
            "support_line": None,
            "resistance_line": None,
            "support_series": [],
            "resistance_series": [],
            "prediction": None,
            "summary": "Need at least 8 candles for Auto Trendline calculation.",
        }

    swings = detect_swing_points(ordered, left_bars=pivot_len, right_bars=pivot_len)
    highs = [s for s in swings if s["kind"] == "HIGH"]
    lows = [s for s in swings if s["kind"] == "LOW"]
    if (len(highs) < 2 or len(lows) < 2) and pivot_len > 1:
        swings = detect_swing_points(ordered, left_bars=1, right_bars=1)
        highs = [s for s in swings if s["kind"] == "HIGH"]
        lows = [s for s in swings if s["kind"] == "LOW"]

    avg_range = sum(abs(float(c["high"]) - float(c["low"])) for c in ordered) / max(1, len(ordered))
    last_close = float(ordered[-1]["close"])
    price_tol = max(0.5, avg_range * 0.25, last_close * 0.0005)

    sup = _best_support_line(ordered, lows, price_tol)
    res = _best_resistance_line(ordered, highs, price_tol)
    bar_step_sec = _infer_bar_step_sec(ordered)
    last_t_sec = _to_unix_sec(ordered[-1]["time"])
    n_last = len(ordered) - 1

    sup_now = sup["current_price"] if sup else None
    res_now = res["current_price"] if res else None

    sup_next_1 = round(sup["p1"]["price"] + sup["slope_per_bar"] * float(n_last + 1 - sup["p1"]["index"]), 2) if sup else None
    res_next_1 = round(res["p1"]["price"] + res["slope_per_bar"] * float(n_last + 1 - res["p1"]["index"]), 2) if res else None
    sup_horizon = round(sup["p1"]["price"] + sup["slope_per_bar"] * float(n_last + predict_bars - sup["p1"]["index"]), 2) if sup else None
    res_horizon = round(res["p1"]["price"] + res["slope_per_bar"] * float(n_last + predict_bars - res["p1"]["index"]), 2) if res else None

    # Check convergence (Apex / Triangle Squeeze)
    apex_bars: Optional[float] = None
    apex_price: Optional[float] = None
    if sup and res:
        ds = sup["slope_per_bar"] - res["slope_per_bar"]
        if ds > 1e-6:
            bars_to_apex = (res_now - sup_now) / ds
            if 0 < bars_to_apex <= 60:
                apex_bars = round(bars_to_apex, 1)
                apex_price = round(sup_now + sup["slope_per_bar"] * bars_to_apex, 2)

    status_signal = "TRENDING"
    predicted_bias = "NEUTRAL"
    predicted_target: Optional[float] = None
    channel_width = abs((res_now or last_close) - (sup_now or last_close))
    if channel_width < avg_range:
        channel_width = max(avg_range * 2.0, last_close * 0.003)

    if res_now is not None and last_close > res_now + price_tol * 0.4:
        status_signal = "BREAKOUT_ABOVE"
        predicted_bias = "BULLISH"
        predicted_target = round(res_now + channel_width * 0.85, 2)
    elif sup_now is not None and last_close < sup_now - price_tol * 0.4:
        status_signal = "BREAKDOWN_BELOW"
        predicted_bias = "BEARISH"
        predicted_target = round(sup_now - channel_width * 0.85, 2)
    elif sup_now is not None and abs(last_close - sup_now) <= price_tol * 1.5:
        status_signal = "TESTING_SUPPORT"
        predicted_bias = "BULLISH"
        predicted_target = round(res_next_1 if res_next_1 and res_next_1 > last_close else last_close + channel_width * 0.75, 2)
    elif res_now is not None and abs(last_close - res_now) <= price_tol * 1.5:
        status_signal = "TESTING_RESISTANCE"
        predicted_bias = "BEARISH"
        predicted_target = round(sup_next_1 if sup_next_1 and sup_next_1 < last_close else last_close - channel_width * 0.75, 2)
    elif apex_bars is not None:
        status_signal = "APEX_SQUEEZE"
        predicted_bias = "BULLISH" if (sup and sup["slope_per_bar"] > abs(res["slope_per_bar"])) else "NEUTRAL"
        predicted_target = round((apex_price or last_close) + channel_width * 0.75, 2)
    elif sup and sup["slope_per_bar"] > 0 and (res is None or res["slope_per_bar"] >= 0):
        status_signal = "ASCENDING_CHANNEL"
        predicted_bias = "BULLISH"
        predicted_target = round(res_horizon if res_horizon else (last_close + channel_width * 0.75), 2)
    elif res and res["slope_per_bar"] < 0 and (sup is None or sup["slope_per_bar"] <= 0):
        status_signal = "DESCENDING_CHANNEL"
        predicted_bias = "BEARISH"
        predicted_target = round(sup_horizon if sup_horizon else (last_close - channel_width * 0.75), 2)

    parts = [f"TF {timeframe.upper()}: {status_signal}"]
    if sup_now is not None:
        parts.append(f"Sup {sup_now:,.1f} (Next {sup_next_1:,.1f})")
    if res_now is not None:
        parts.append(f"Res {res_now:,.1f} (Next {res_next_1:,.1f})")
    if apex_bars is not None and apex_price is not None:
        parts.append(f"Apex ~{apex_bars} bars @ {apex_price:,.1f}")
    if predicted_target is not None:
        parts.append(f"Pred Target {predicted_target:,.1f}")
    summary = " | ".join(parts)

    prediction = {
        "timeframe": timeframe,
        "status_signal": status_signal,
        "predicted_bias": predicted_bias,
        "predict_bars": predict_bars,
        "bar_step_sec": bar_step_sec,
        "horizon_unix_sec": last_t_sec + predict_bars * bar_step_sec,
        "support_now": sup_now,
        "support_next_1": sup_next_1,
        "support_horizon": sup_horizon,
        "resistance_now": res_now,
        "resistance_next_1": res_next_1,
        "resistance_horizon": res_horizon,
        "apex_bars": apex_bars,
        "apex_price": apex_price,
        "predicted_target": predicted_target,
        "summary": summary,
    }

    return {
        "timeframe": timeframe,
        "status_signal": status_signal,
        "support_line": sup,
        "resistance_line": res,
        "support_series": _line_series_points(ordered, sup),
        "resistance_series": _line_series_points(ordered, res),
        "prediction": prediction,
        "summary": summary,
    }
