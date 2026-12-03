"""
Shared Directional Bias Helpers (PDH/PDL + Multi-Timeframe 1H/15M EMA Bias).

Used identically by both the autonomous trading engine (`HermesTraderV2`) and
the live dashboard telemetry (`DhanFuturesService.get_futures_telemetry`).
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

IST = timezone(timedelta(hours=5, minutes=30))


def ema_series(closes: List[float], period: int) -> List[float]:
    """Computes Exponential Moving Average series."""
    if not closes:
        return []
    k = 2.0 / (period + 1)
    result = [float(closes[0])]
    for i in range(1, len(closes)):
        result.append(float(closes[i]) * k + result[-1] * (1.0 - k))
    return result


def assess_tf_bias(candles: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Assess bias on a single timeframe using EMA 9/20 position and last candle structure."""
    if len(candles) < 5:
        return {"bias": "NEUTRAL", "ema9": 0, "ema20": 0, "last_close": 0, "candle_type": "unknown"}

    closes = [float(c["close"]) for c in candles]
    ema9 = ema_series(closes, 9)
    ema20 = ema_series(closes, 20)
    last = candles[-1]
    body = float(last["close"]) - float(last["open"])
    candle_type = "BULLISH" if body > 0 else "BEARISH" if body < 0 else "DOJI"

    e9 = ema9[-1]
    e20 = ema20[-1]
    close = closes[-1]

    if e9 > e20 and close > e9:
        bias = "BULLISH"
    elif e9 < e20 and close < e9:
        bias = "BEARISH"
    else:
        bias = "NEUTRAL"

    return {
        "bias": bias,
        "ema9": round(e9, 2),
        "ema20": round(e20, 2),
        "last_close": round(close, 2),
        "candle_type": candle_type,
    }


def resample_5m_candles(candles: List[Dict[str, Any]], bucket_minutes: int) -> List[Dict[str, Any]]:
    """Resamples 5m OHLCV candles into higher timeframe buckets aligned to 09:15 IST."""
    if not candles or bucket_minutes <= 5:
        return list(candles or [])

    buckets: Dict[int, Dict[str, Any]] = {}
    ordered_keys: List[int] = []
    for c in sorted(candles, key=lambda x: int(x["time"])):
        t_sec = int(c["time"])
        dt_ist = datetime.fromtimestamp(t_sec, tz=IST)
        day_anchor = int(dt_ist.replace(hour=9, minute=15, second=0, microsecond=0).timestamp())
        offset = max(0, t_sec - day_anchor)
        bucket_idx = offset // (bucket_minutes * 60)
        bucket_ts = day_anchor + bucket_idx * (bucket_minutes * 60)
        if bucket_ts not in buckets:
            buckets[bucket_ts] = {
                "time": bucket_ts,
                "open": float(c["open"]),
                "high": float(c["high"]),
                "low": float(c["low"]),
                "close": float(c["close"]),
                "volume": int(c.get("volume") or 0),
            }
            ordered_keys.append(bucket_ts)
        else:
            b = buckets[bucket_ts]
            b["high"] = max(b["high"], float(c["high"]))
            b["low"] = min(b["low"], float(c["low"]))
            b["close"] = float(c["close"])
            b["volume"] += int(c.get("volume") or 0)
    return [buckets[k] for k in ordered_keys]


def assess_pdh_pdl_bias(
    pdh: float,
    pdl: float,
    today_5m: List[Dict[str, Any]],
    now_ts: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Pillar 1 Condition 1 — PDH/PDL Opening & 15m/1H Bias Confirmation:
      1. Open > PDH: stays above PDH for 15m (or touches/crosses <= 20 pts below PDH & closes > PDH in 15m) -> BULLISH.
         Opposite for Open < PDL -> BEARISH.
         If price breaks PDH or PDL by > 20 pts -> wait for 1H day candle; 1H candle direction = bias.
      2. Open inside range near PDL and in 15m does not break PDL -> BULLISH.
         Opposite for Open near PDH and in 15m does not break PDH -> BEARISH.
      3. Open below PDH and breaks PDH in 1H or before -> BULLISH.
         Opposite for Open above PDL and breaks PDL in 1H or before -> BEARISH.
    """
    if not today_5m or pdh <= 0 or pdl <= 0 or pdh < pdl:
        return {
            "bias": "NEUTRAL",
            "rule": "NO_DATA",
            "reason": "Insufficient today 5m or PDH/PDL data",
            "day_open": 0.0,
            "pdh": pdh,
            "pdl": pdl,
        }

    bars = sorted(today_5m, key=lambda c: int(c["time"]))
    t0 = int(bars[0]["time"])
    t15 = t0 + 900
    t60 = t0 + 3600
    cur_ts = int(now_ts) if now_ts is not None else (int(bars[-1]["time"]) + 300)

    day_open = float(bars[0]["open"])
    bars_15m = [b for b in bars if int(b["time"]) < t15]
    bars_1h = [b for b in bars if int(b["time"]) < t60]
    is_15m_done = (len(bars_15m) >= 3 and cur_ts >= t15) or any(int(b["time"]) >= t15 for b in bars)
    is_1h_done = (len(bars_1h) >= 12 and cur_ts >= t60) or any(int(b["time"]) >= t60 for b in bars)

    def _h1_day_candle() -> tuple[str, str]:
        h1_open = float(bars_1h[0]["open"])
        h1_close = float(bars_1h[-1]["close"])
        if h1_close > h1_open:
            return "BULLISH", f"1H day candle BULLISH ({h1_open:,.1f} -> {h1_close:,.1f})"
        if h1_close < h1_open:
            return "BEARISH", f"1H day candle BEARISH ({h1_open:,.1f} -> {h1_close:,.1f})"
        return "NEUTRAL", f"1H day candle NEUTRAL ({h1_open:,.1f} -> {h1_close:,.1f})"

    def _ret(bias_val: str, rule: str, reason: str) -> Dict[str, Any]:
        return {
            "bias": bias_val,
            "rule": rule,
            "reason": reason,
            "day_open": round(day_open, 2),
            "pdh": round(pdh, 2),
            "pdl": round(pdl, 2),
        }

    # Rule 1 (Bullish): Opened above PDH
    if day_open > pdh:
        min_low_1h = min(float(b["low"]) for b in bars_1h)
        if min_low_1h < pdh - 20.0:
            if not is_1h_done:
                return _ret("WAIT_1H", "RULE_1_WAIT_1H", f"Open {day_open:,.1f} > PDH {pdh:,.1f} broke >20 pts ({min_low_1h:,.1f}); waiting for 1H candle")
            b1h, r1h = _h1_day_candle()
            return _ret(b1h, "RULE_1_1H_CANDLE", f"Open > PDH broke >20 pts; {r1h}")

        if not is_15m_done:
            return _ret("WAIT_15M", "RULE_1_WAIT_15M", f"Open {day_open:,.1f} > PDH {pdh:,.1f}; awaiting 15m close")

        low_15m = min(float(b["low"]) for b in bars_15m)
        close_15m = float(bars_15m[-1]["close"])
        if low_15m >= pdh - 20.0 and close_15m > pdh:
            return _ret("BULLISH", "RULE_1_ABOVE_PDH", f"Open {day_open:,.1f} > PDH {pdh:,.1f}; held/reclaimed PDH in 15m (15m low {low_15m:,.1f}, close {close_15m:,.1f})")

        if not is_1h_done:
            return _ret("WAIT_1H", "RULE_1_WAIT_1H", f"Open {day_open:,.1f} > PDH {pdh:,.1f} closed <= PDH in 15m ({close_15m:,.1f}); waiting for 1H candle")
        b1h, r1h = _h1_day_candle()
        return _ret(b1h, "RULE_1_1H_CANDLE", f"Open > PDH failed 15m hold; {r1h}")

    # Rule 1 Opposite (Bearish): Opened below PDL
    if day_open < pdl:
        max_high_1h = max(float(b["high"]) for b in bars_1h)
        if max_high_1h > pdl + 20.0:
            if not is_1h_done:
                return _ret("WAIT_1H", "RULE_1_WAIT_1H", f"Open {day_open:,.1f} < PDL {pdl:,.1f} broke >20 pts ({max_high_1h:,.1f}); waiting for 1H candle")
            b1h, r1h = _h1_day_candle()
            return _ret(b1h, "RULE_1_1H_CANDLE", f"Open < PDL broke >20 pts; {r1h}")

        if not is_15m_done:
            return _ret("WAIT_15M", "RULE_1_WAIT_15M", f"Open {day_open:,.1f} < PDL {pdl:,.1f}; awaiting 15m close")

        high_15m = max(float(b["high"]) for b in bars_15m)
        close_15m = float(bars_15m[-1]["close"])
        if high_15m <= pdl + 20.0 and close_15m < pdl:
            return _ret("BEARISH", "RULE_1_BELOW_PDL", f"Open {day_open:,.1f} < PDL {pdl:,.1f}; held/rejected PDL in 15m (15m high {high_15m:,.1f}, close {close_15m:,.1f})")

        if not is_1h_done:
            return _ret("WAIT_1H", "RULE_1_WAIT_1H", f"Open {day_open:,.1f} < PDL {pdl:,.1f} closed >= PDL in 15m ({close_15m:,.1f}); waiting for 1H candle")
        b1h, r1h = _h1_day_candle()
        return _ret(b1h, "RULE_1_1H_CANDLE", f"Open < PDL failed 15m hold; {r1h}")

    # Rule 3: Opened inside range and broke PDH/PDL within 1H
    last_break = None
    broke_pdh_idx = -1
    broke_pdl_idx = -1
    for i, b in enumerate(bars_1h):
        c_px = float(b["close"])
        if c_px > pdh:
            last_break = "PDH"
            broke_pdh_idx = i
        elif c_px < pdl:
            last_break = "PDL"
            broke_pdl_idx = i

    if last_break == "PDH":
        post_bars = bars_1h[broke_pdh_idx + 1:]
        if post_bars:
            post_min_low = min(float(b["low"]) for b in post_bars)
            if post_min_low < pdh - 20.0:
                if not is_1h_done:
                    return _ret("WAIT_1H", "RULE_3_WAIT_1H", f"Broke PDH {pdh:,.1f} then reversed >20 pts ({post_min_low:,.1f}); waiting for 1H candle")
                b1h, r1h = _h1_day_candle()
                return _ret(b1h, "RULE_3_1H_CANDLE", f"PDH break reversed >20 pts; {r1h}")
        return _ret("BULLISH", "RULE_3_BREAK_PDH", f"Open {day_open:,.1f} <= PDH {pdh:,.1f} and broke PDH within 1H")

    if last_break == "PDL":
        post_bars = bars_1h[broke_pdl_idx + 1:]
        if post_bars:
            post_max_high = max(float(b["high"]) for b in post_bars)
            if post_max_high > pdl + 20.0:
                if not is_1h_done:
                    return _ret("WAIT_1H", "RULE_3_WAIT_1H", f"Broke PDL {pdl:,.1f} then reversed >20 pts ({post_max_high:,.1f}); waiting for 1H candle")
                b1h, r1h = _h1_day_candle()
                return _ret(b1h, "RULE_3_1H_CANDLE", f"PDL break reversed >20 pts; {r1h}")
        return _ret("BEARISH", "RULE_3_BREAK_PDL", f"Open {day_open:,.1f} >= PDL {pdl:,.1f} and broke PDL within 1H")

    # Rule 2: Open near PDL/PDH and in 15m did not break PDL/PDH
    near_band = max(40.0, min(80.0, 0.25 * (pdh - pdl)))
    near_pdl = day_open <= (pdl + near_band)
    near_pdh = day_open >= (pdh - near_band)

    if near_pdl or near_pdh:
        if not is_15m_done:
            return _ret("WAIT_15M", "RULE_2_WAIT_15M", f"Open {day_open:,.1f} near {'PDL' if near_pdl else 'PDH'}; awaiting 15m close")
        low_15m = min(float(b["low"]) for b in bars_15m)
        high_15m = max(float(b["high"]) for b in bars_15m)
        close_15m = float(bars_15m[-1]["close"])

        if near_pdl:
            if low_15m < pdl - 20.0:
                if not is_1h_done:
                    return _ret("WAIT_1H", "RULE_2_WAIT_1H", f"Open near PDL broke PDL >20 pts ({low_15m:,.1f}); waiting for 1H candle")
                b1h, r1h = _h1_day_candle()
                return _ret(b1h, "RULE_2_1H_CANDLE", f"Open near PDL broke >20 pts; {r1h}")
            if low_15m >= pdl or close_15m >= pdl:
                return _ret("BULLISH", "RULE_2_NEAR_PDL", f"Open {day_open:,.1f} near PDL {pdl:,.1f} and held above PDL in 15m (15m low {low_15m:,.1f})")

        if near_pdh:
            if high_15m > pdh + 20.0:
                if not is_1h_done:
                    return _ret("WAIT_1H", "RULE_2_WAIT_1H", f"Open near PDH broke PDH >20 pts ({high_15m:,.1f}); waiting for 1H candle")
                b1h, r1h = _h1_day_candle()
                return _ret(b1h, "RULE_2_1H_CANDLE", f"Open near PDH broke >20 pts; {r1h}")
            if high_15m <= pdh or close_15m <= pdh:
                return _ret("BEARISH", "RULE_2_NEAR_PDH", f"Open {day_open:,.1f} near PDH {pdh:,.1f} and held below PDH in 15m (15m high {high_15m:,.1f})")

    if not is_1h_done:
        return _ret("WAIT_1H", "MID_RANGE_WAIT_1H", f"Open {day_open:,.1f} inside PDL {pdl:,.1f}–PDH {pdh:,.1f}; awaiting break or 1H candle")
    b1h, r1h = _h1_day_candle()
    return _ret(b1h, "MID_RANGE_1H_CANDLE", f"Open mid-range inside PDL–PDH; {r1h}")


def evaluate_pillar1_direction_bias(
    pdh: float,
    pdl: float,
    today_5m: List[Dict[str, Any]],
    h1_candles: List[Dict[str, Any]],
    m15_candles: List[Dict[str, Any]],
    now_ts: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Computes live Pillar 1 directional bias using (PDH/PDL OR 1H/15M):
      - Returns BULLISH, BEARISH, or SIDEWAYS when no clear directional bias is confirmed.
    """
    pdh_pdl = assess_pdh_pdl_bias(pdh, pdl, today_5m, now_ts=now_ts)
    pdh_bias = str(pdh_pdl.get("bias") or "NEUTRAL").upper()
    use_pdh_pdl = pdh_bias in ("BULLISH", "BEARISH", "WAIT_15M", "WAIT_1H", "NEUTRAL") and pdh_pdl.get("rule") != "NO_DATA"

    h1_bias = assess_tf_bias(h1_candles).get("bias", "NEUTRAL")
    m15_bias = assess_tf_bias(m15_candles).get("bias", "NEUTRAL")

    bull_ok = (use_pdh_pdl and pdh_bias == "BULLISH") or (
        h1_bias != "BEARISH" and m15_bias != "BEARISH" and ("BULLISH" in (h1_bias, m15_bias))
    )
    bear_ok = (use_pdh_pdl and pdh_bias == "BEARISH") or (
        h1_bias != "BULLISH" and m15_bias != "BULLISH" and ("BEARISH" in (h1_bias, m15_bias))
    )

    if bull_ok and not bear_ok:
        bias = "BULLISH"
    elif bear_ok and not bull_ok:
        bias = "BEARISH"
    else:
        bias = "SIDEWAYS"

    return {
        "bias": bias,
        "pdh_pdl_bias": pdh_bias,
        "pdh_pdl_rule": pdh_pdl.get("rule", "NO_DATA"),
        "pdh_pdl_reason": pdh_pdl.get("reason", ""),
        "h1_bias": h1_bias,
        "m15_bias": m15_bias,
        "reason": f"PDH/PDL: {pdh_bias} ({pdh_pdl.get('rule', 'NO_DATA')}) | 1H: {h1_bias} | 15M: {m15_bias}",
    }
