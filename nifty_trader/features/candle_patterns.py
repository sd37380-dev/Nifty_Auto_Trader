"""
Candlestick Pattern Identifier (Single-Stick & Double-Stick) across all timeframes.

Scale-invariant, ratio-based OHLC pattern recognition designed to work uniformly
across 1m, 2m, 3m, 5m, 15m, 30m, 1h, 4h, 1D, and 1W timeframes.

Single-Stick Patterns:
  1. Doji Family: Dragonfly Doji, Long-Legged Doji, Gravestone Doji
  2. Pin / Reversals: Hammer, Hanging Man, Inverted Hammer, Shooting Star
  3. Momentum / Indecision: Bullish & Bearish Marubozu, Spinning Top, Spinning Bottom

Double-Stick Patterns:
  - Bullish Engulfing, Bearish Engulfing
  - Bullish Harami, Bearish Harami
  - Piercing Line, Dark Cloud Cover
"""

from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Sequence


PATTERN_CATALOG: Dict[str, Dict[str, str]] = {
    "DRAGONFLY_DOJI": {
        "name": "Dragonfly Doji",
        "short": "DF Doji",
        "category": "single",
        "bias": "BULLISH",
        "description": "Tiny/zero body at candle high with long lower shadow; signals rejection of lower prices.",
    },
    "LONG_LEGGED_DOJI": {
        "name": "Long-Legged Doji",
        "short": "LL Doji",
        "category": "single",
        "bias": "NEUTRAL",
        "description": "Tiny/zero body with long upper and lower shadows; signals strong two-way indecision.",
    },
    "GRAVESTONE_DOJI": {
        "name": "Gravestone Doji",
        "short": "GS Doji",
        "category": "single",
        "bias": "BEARISH",
        "description": "Tiny/zero body at candle low with long upper shadow; signals rejection of higher prices.",
    },
    "HAMMER": {
        "name": "Hammer",
        "short": "Hammer",
        "category": "single",
        "bias": "BULLISH",
        "description": "Small upper body and long lower shadow (>=2x body) after a decline or base; bullish reversal.",
    },
    "HANGING_MAN": {
        "name": "Hanging Man",
        "short": "HangMan",
        "category": "single",
        "bias": "BEARISH",
        "description": "Small upper body and long lower shadow (>=2x body) appearing in an uptrend; bearish warning.",
    },
    "INVERTED_HAMMER": {
        "name": "Inverted Hammer",
        "short": "InvHammer",
        "category": "single",
        "bias": "BULLISH",
        "description": "Small lower body and long upper shadow (>=2x body) after a decline or base; potential bullish reversal.",
    },
    "SHOOTING_STAR": {
        "name": "Shooting Star",
        "short": "ShootStar",
        "category": "single",
        "bias": "BEARISH",
        "description": "Small lower body and long upper shadow (>=2x body) appearing in an uptrend; bearish reversal.",
    },
    "BULLISH_MARUBOZU": {
        "name": "Bullish Marubozu",
        "short": "Bull Maru",
        "category": "single",
        "bias": "BULLISH",
        "description": "Full-bodied bullish candle with virtually no upper or lower wicks; strong buyer control.",
    },
    "BEARISH_MARUBOZU": {
        "name": "Bearish Marubozu",
        "short": "Bear Maru",
        "category": "single",
        "bias": "BEARISH",
        "description": "Full-bodied bearish candle with virtually no upper or lower wicks; strong seller control.",
    },
    "SPINNING_TOP": {
        "name": "Spinning Top",
        "short": "Spin Top",
        "category": "single",
        "bias": "NEUTRAL",
        "description": "Small centered body with balanced upper and lower shadows at upper levels; momentum pause.",
    },
    "SPINNING_BOTTOM": {
        "name": "Spinning Bottom",
        "short": "Spin Bot",
        "category": "single",
        "bias": "BULLISH",
        "description": "Small centered body with balanced upper and lower shadows after a decline; potential base.",
    },
    "BULLISH_ENGULFING": {
        "name": "Bullish Engulfing",
        "short": "Bull Engulf",
        "category": "double",
        "bias": "BULLISH",
        "description": "Green candle whose real body completely engulfs the prior red candle's real body.",
    },
    "BEARISH_ENGULFING": {
        "name": "Bearish Engulfing",
        "short": "Bear Engulf",
        "category": "double",
        "bias": "BEARISH",
        "description": "Red candle whose real body completely engulfs the prior green candle's real body.",
    },
    "BULLISH_HARAMI": {
        "name": "Bullish Harami",
        "short": "Bull Harami",
        "category": "double",
        "bias": "BULLISH",
        "description": "Small green candle completely contained within a large prior red candle's real body.",
    },
    "BEARISH_HARAMI": {
        "name": "Bearish Harami",
        "short": "Bear Harami",
        "category": "double",
        "bias": "BEARISH",
        "description": "Small red candle completely contained within a large prior green candle's real body.",
    },
    "PIERCING_LINE": {
        "name": "Piercing Line",
        "short": "Piercing",
        "category": "double",
        "bias": "BULLISH",
        "description": "Green candle opening below prior red close/low and closing above its body midpoint.",
    },
    "DARK_CLOUD_COVER": {
        "name": "Dark Cloud Cover",
        "short": "Dark Cloud",
        "category": "double",
        "bias": "BEARISH",
        "description": "Red candle opening above prior green close/high and closing below its body midpoint.",
    },
    "BULLISH_KICKER": {
        "name": "Bullish Kicker",
        "short": "Bull Kicker",
        "category": "double",
        "bias": "BULLISH",
        "description": "Strong green candle kicking open at or above prior red candle's open and rallying sharply.",
    },
    "BEARISH_KICKER": {
        "name": "Bearish Kicker",
        "short": "Bear Kicker",
        "category": "double",
        "bias": "BEARISH",
        "description": "Strong red candle kicking open at or below prior green candle's open and selling off sharply.",
    },
    "TWEEZER_BOTTOM": {
        "name": "Tweezer Bottom",
        "short": "Tweezer Bot",
        "category": "double",
        "bias": "BULLISH",
        "description": "Bearish candle followed by a bullish candle sharing nearly identical lows at support.",
    },
    "TWEEZER_TOP": {
        "name": "Tweezer Top",
        "short": "Tweezer Top",
        "category": "double",
        "bias": "BEARISH",
        "description": "Bullish candle followed by a bearish candle sharing nearly identical highs at resistance.",
    },
    "MORNING_STAR": {
        "name": "Morning Star",
        "short": "Morning Star",
        "category": "triple",
        "bias": "BULLISH",
        "description": "3-candle bullish reversal: large red bar, small star/indecision bar at bottom, strong green bar closing above bar-1 midpoint.",
    },
    "EVENING_STAR": {
        "name": "Evening Star",
        "short": "Evening Star",
        "category": "triple",
        "bias": "BEARISH",
        "description": "3-candle bearish reversal: large green bar, small star/indecision bar at top, strong red bar closing below bar-1 midpoint.",
    },
}


@dataclass(frozen=True)
class CandleMetrics:
    open: float
    high: float
    low: float
    close: float
    spread: float
    body: float
    upper_wick: float
    lower_wick: float
    body_ratio: float
    upper_ratio: float
    lower_ratio: float
    is_bull: bool
    is_bear: bool


@dataclass(frozen=True)
class CandlePatternMatch:
    index: int
    time: Any
    pattern_id: str
    name: str
    short: str
    category: str  # "single" | "double"
    bias: str      # "BULLISH" | "BEARISH" | "NEUTRAL"
    price: float
    timeframe: str
    description: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _compute_metrics(candle: Dict[str, Any]) -> Optional[CandleMetrics]:
    o = float(candle.get("open", 0.0))
    h = float(candle.get("high", 0.0))
    l = float(candle.get("low", 0.0))
    c = float(candle.get("close", 0.0))
    spread = h - l
    if spread <= 1e-9:
        return None
    body = abs(c - o)
    upper_wick = max(0.0, h - max(o, c))
    lower_wick = max(0.0, min(o, c) - l)
    return CandleMetrics(
        open=o,
        high=h,
        low=l,
        close=c,
        spread=spread,
        body=body,
        upper_wick=upper_wick,
        lower_wick=lower_wick,
        body_ratio=body / spread,
        upper_ratio=upper_wick / spread,
        lower_ratio=lower_wick / spread,
        is_bull=c > o,
        is_bear=c < o,
    )


def _rolling_avg_spread(candles: Sequence[Dict[str, Any]], idx: int, window: int = 14) -> float:
    start = max(0, idx - window + 1)
    spreads = [max(0.0, float(candles[j]["high"]) - float(candles[j]["low"])) for j in range(start, idx + 1)]
    non_zero = [s for s in spreads if s > 0]
    if not non_zero:
        return 0.0
    return sum(non_zero) / len(non_zero)


def _prior_trend(candles: Sequence[Dict[str, Any]], idx: int, lookback: int = 5) -> str:
    """Estimates local trend direction leading into candle `idx` ('UP', 'DOWN', or 'FLAT')."""
    if idx < 2:
        return "FLAT"
    start = max(0, idx - lookback)
    prev_slice = candles[start:idx]
    if not prev_slice:
        return "FLAT"
    closes = [float(c["close"]) for c in prev_slice]
    sma = sum(closes) / len(closes)
    cur_close = float(candles[idx]["close"])
    cur_high = float(candles[idx]["high"])
    cur_low = float(candles[idx]["low"])
    prev_high = max(float(c["high"]) for c in prev_slice)
    prev_low = min(float(c["low"]) for c in prev_slice)
    slope = closes[-1] - closes[0]

    if (cur_close > sma and slope >= 0) or (cur_high >= prev_high and slope > 0):
        return "UP"
    if (cur_close < sma and slope <= 0) or (cur_low <= prev_low and slope < 0):
        return "DOWN"
    return "UP" if slope > 0 else ("DOWN" if slope < 0 else "FLAT")


def _make_match(idx: int, candle: Dict[str, Any], pattern_id: str, timeframe: str) -> CandlePatternMatch:
    meta = PATTERN_CATALOG[pattern_id]
    return CandlePatternMatch(
        index=idx,
        time=candle.get("time"),
        pattern_id=pattern_id,
        name=meta["name"],
        short=meta["short"],
        category=meta["category"],
        bias=meta["bias"],
        price=round(float(candle["close"]), 2),
        timeframe=timeframe,
        description=meta["description"],
    )


def identify_single_candle_patterns(
    candles: Sequence[Dict[str, Any]],
    idx: int,
    timeframe: str = "5m",
    trend_context: bool = True,
) -> List[CandlePatternMatch]:
    """Identifies single-stick patterns on `candles[idx]`."""
    m = _compute_metrics(candles[idx])
    if m is None:
        return []

    avg_spread = _rolling_avg_spread(candles, idx, window=14)
    min_doji_spread = avg_spread * 0.35 if avg_spread > 0 else 0.0
    trend = _prior_trend(candles, idx, lookback=5)
    matches: List[CandlePatternMatch] = []

    # 1. Doji family (tiny real body <= 10% of high-low range)
    if m.body_ratio <= 0.10 and m.spread >= min_doji_spread:
        if m.upper_ratio <= 0.12 and m.lower_ratio >= 0.65:
            matches.append(_make_match(idx, candles[idx], "DRAGONFLY_DOJI", timeframe))
        elif m.lower_ratio <= 0.12 and m.upper_ratio >= 0.65:
            matches.append(_make_match(idx, candles[idx], "GRAVESTONE_DOJI", timeframe))
        elif m.upper_ratio >= 0.30 and m.lower_ratio >= 0.30 and (avg_spread <= 0 or m.spread >= avg_spread * 0.70):
            matches.append(_make_match(idx, candles[idx], "LONG_LEGGED_DOJI", timeframe))

    # 2. Hammer, Hanging Man, Inverted Hammer & Shooting Star
    #    (small body 10%-35% with one dominant >=2x shadow and small opposite wick <= 20%)
    elif 0.10 < m.body_ratio <= 0.35:
        is_lower_pin_shape = (
            m.upper_ratio <= 0.20
            and m.lower_wick >= 2.0 * m.body
            and m.lower_ratio >= 0.55
        )
        is_upper_pin_shape = (
            m.lower_ratio <= 0.20
            and m.upper_wick >= 2.0 * m.body
            and m.upper_ratio >= 0.55
        )
        if is_lower_pin_shape:
            if not trend_context:
                matches.append(_make_match(idx, candles[idx], "HAMMER", timeframe))
                matches.append(_make_match(idx, candles[idx], "HANGING_MAN", timeframe))
            elif trend == "UP":
                matches.append(_make_match(idx, candles[idx], "HANGING_MAN", timeframe))
            else:
                matches.append(_make_match(idx, candles[idx], "HAMMER", timeframe))
        elif is_upper_pin_shape:
            if not trend_context:
                matches.append(_make_match(idx, candles[idx], "INVERTED_HAMMER", timeframe))
                matches.append(_make_match(idx, candles[idx], "SHOOTING_STAR", timeframe))
            elif trend == "UP":
                matches.append(_make_match(idx, candles[idx], "SHOOTING_STAR", timeframe))
            else:
                matches.append(_make_match(idx, candles[idx], "INVERTED_HAMMER", timeframe))
        elif (
            m.upper_ratio >= 0.22
            and m.lower_ratio >= 0.22
            and max(m.upper_wick, m.lower_wick) <= 2.2 * min(m.upper_wick, m.lower_wick)
            and (avg_spread <= 0 or m.spread >= avg_spread * 0.45)
        ):
            # Spinning Top vs Spinning Bottom
            if trend == "DOWN":
                matches.append(_make_match(idx, candles[idx], "SPINNING_BOTTOM", timeframe))
            else:
                matches.append(_make_match(idx, candles[idx], "SPINNING_TOP", timeframe))

    # 3. Marubozu (full body >= 85% of range, negligible wicks <= 8%, meaningful range)
    if (
        m.body_ratio >= 0.85
        and m.upper_ratio <= 0.08
        and m.lower_ratio <= 0.08
        and (avg_spread <= 0 or m.spread >= avg_spread * 0.75)
    ):
        pid = "BULLISH_MARUBOZU" if m.is_bull else "BEARISH_MARUBOZU"
        matches.append(_make_match(idx, candles[idx], pid, timeframe))

    return matches


def identify_double_candle_patterns(
    candles: Sequence[Dict[str, Any]],
    idx: int,
    timeframe: str = "5m",
    trend_context: bool = True,
) -> List[CandlePatternMatch]:
    """Identifies two-candle patterns ending at `candles[idx]`."""
    if idx < 1:
        return []
    prev = _compute_metrics(candles[idx - 1])
    curr = _compute_metrics(candles[idx])
    if prev is None or curr is None:
        return []

    avg_spread = _rolling_avg_spread(candles, idx, window=14)
    matches: List[CandlePatternMatch] = []

    # 1. Bullish & Bearish Engulfing
    if (
        prev.is_bear
        and curr.is_bull
        and prev.body_ratio >= 0.25
        and curr.open <= prev.close
        and curr.close >= prev.open
        and curr.body > prev.body
    ):
        matches.append(_make_match(idx, candles[idx], "BULLISH_ENGULFING", timeframe))
    elif (
        prev.is_bull
        and curr.is_bear
        and prev.body_ratio >= 0.25
        and curr.open >= prev.close
        and curr.close <= prev.open
        and curr.body > prev.body
    ):
        matches.append(_make_match(idx, candles[idx], "BEARISH_ENGULFING", timeframe))

    # 2. Tweezer Bottom & Tweezer Top (matching lows/highs with opposite candle reversal)
    max_pair_spread = max(prev.spread, curr.spread)
    tweezer_tol = max(1e-6, 0.12 * max_pair_spread)
    min_tweezer_spread = avg_spread * 0.45 if avg_spread > 0 else 0.0
    if prev.spread >= min_tweezer_spread and curr.spread >= min_tweezer_spread:
        look_start = max(0, idx - 3)
        recent_slice = candles[look_start:idx]
        recent_low = min(float(c["low"]) for c in recent_slice) if recent_slice else min(prev.low, curr.low)
        recent_high = max(float(c["high"]) for c in recent_slice) if recent_slice else max(prev.high, curr.high)
        falling_into_prev = idx >= 2 and prev.close < float(candles[idx - 2]["close"])
        rising_into_prev = idx >= 2 and prev.close > float(candles[idx - 2]["close"])

        if (
            prev.is_bear
            and curr.is_bull
            and prev.body_ratio >= 0.20
            and curr.body_ratio >= 0.20
            and abs(curr.low - prev.low) <= tweezer_tol
            and (not trend_context or idx < 3 or falling_into_prev or min(prev.low, curr.low) <= recent_low + tweezer_tol)
        ):
            matches.append(_make_match(idx, candles[idx], "TWEEZER_BOTTOM", timeframe))
        elif (
            prev.is_bull
            and curr.is_bear
            and prev.body_ratio >= 0.20
            and curr.body_ratio >= 0.20
            and abs(curr.high - prev.high) <= tweezer_tol
            and (not trend_context or idx < 3 or rising_into_prev or max(prev.high, curr.high) >= recent_high - tweezer_tol)
        ):
            matches.append(_make_match(idx, candles[idx], "TWEEZER_TOP", timeframe))

    # Require a substantial prior candle for Harami, Piercing Line, Dark Cloud Cover, and Kickers
    substantial_prev = prev.body_ratio >= 0.45 and (avg_spread <= 0 or prev.spread >= avg_spread * 0.60)
    if not substantial_prev:
        return matches

    prev_mid = (prev.open + prev.close) / 2.0

    # 3. Bullish & Bearish Kicker
    if (
        prev.is_bear
        and curr.is_bull
        and curr.body_ratio >= 0.50
        and (avg_spread <= 0 or curr.spread >= avg_spread * 0.55)
        and curr.open >= prev.open
        and curr.low >= prev.close
    ):
        matches.append(_make_match(idx, candles[idx], "BULLISH_KICKER", timeframe))
    elif (
        prev.is_bull
        and curr.is_bear
        and curr.body_ratio >= 0.50
        and (avg_spread <= 0 or curr.spread >= avg_spread * 0.55)
        and curr.open <= prev.open
        and curr.high <= prev.close
    ):
        matches.append(_make_match(idx, candles[idx], "BEARISH_KICKER", timeframe))

    # 4. Bullish & Bearish Harami
    if (
        prev.is_bear
        and curr.is_bull
        and (curr.open > prev.close or (curr.open == prev.close and curr.low >= prev.low))
        and curr.close <= prev.open
        and curr.body <= 0.70 * prev.body
    ):
        matches.append(_make_match(idx, candles[idx], "BULLISH_HARAMI", timeframe))
    elif (
        prev.is_bull
        and curr.is_bear
        and (curr.open < prev.close or (curr.open == prev.close and curr.high <= prev.high))
        and curr.close >= prev.open
        and curr.body <= 0.70 * prev.body
    ):
        matches.append(_make_match(idx, candles[idx], "BEARISH_HARAMI", timeframe))

    # 5. Piercing Line & Dark Cloud Cover
    if (
        prev.is_bear
        and curr.is_bull
        and (curr.open < prev.close or (curr.open == prev.close and curr.low < prev.low))
        and prev_mid < curr.close < prev.open
    ):
        matches.append(_make_match(idx, candles[idx], "PIERCING_LINE", timeframe))
    elif (
        prev.is_bull
        and curr.is_bear
        and (curr.open > prev.close or (curr.open == prev.close and curr.high > prev.high))
        and prev.open < curr.close < prev_mid
    ):
        matches.append(_make_match(idx, candles[idx], "DARK_CLOUD_COVER", timeframe))

    return matches


def identify_triple_candle_patterns(
    candles: Sequence[Dict[str, Any]],
    idx: int,
    timeframe: str = "5m",
    trend_context: bool = True,
) -> List[CandlePatternMatch]:
    """Identifies three-candle patterns (Morning Star, Evening Star) ending at `candles[idx]`."""
    if idx < 2:
        return []
    c1 = _compute_metrics(candles[idx - 2])
    c2 = _compute_metrics(candles[idx - 1])
    c3 = _compute_metrics(candles[idx])
    if c1 is None or c2 is None or c3 is None:
        return []

    avg_spread = _rolling_avg_spread(candles, idx, window=14)
    min_spread = avg_spread * 0.55 if avg_spread > 0 else 0.0
    if c1.spread < min_spread or c3.spread < min_spread:
        return []

    matches: List[CandlePatternMatch] = []
    c1_mid = (c1.open + c1.close) / 2.0
    c2_top = max(c2.open, c2.close)
    c2_bot = min(c2.open, c2.close)

    look_start = max(0, idx - 6)
    recent_slice = candles[look_start:idx]
    recent_low = min(float(c["low"]) for c in recent_slice) if recent_slice else min(c1.low, c2.low)
    recent_high = max(float(c["high"]) for c in recent_slice) if recent_slice else max(c1.high, c2.high)
    trend_into_star = _prior_trend(candles, idx - 1, lookback=5)

    # Morning Star: large bearish bar -> small star near bottom -> strong bullish bar >= c1 midpoint
    if (
        c1.is_bear
        and c1.body_ratio >= 0.45
        and c2.body_ratio <= 0.35
        and c2.body <= 0.45 * c1.body
        and c2_top <= c1.open
        and c2_bot <= c1.close + 0.15 * c1.body
        and c3.is_bull
        and c3.body_ratio >= 0.45
        and c3.close >= c1_mid
        and (not trend_context or idx < 4 or trend_into_star == "DOWN" or min(c1.low, c2.low) <= recent_low)
    ):
        matches.append(_make_match(idx, candles[idx], "MORNING_STAR", timeframe))

    # Evening Star: large bullish bar -> small star near top -> strong bearish bar <= c1 midpoint
    elif (
        c1.is_bull
        and c1.body_ratio >= 0.45
        and c2.body_ratio <= 0.35
        and c2.body <= 0.45 * c1.body
        and c2_bot >= c1.open
        and c2_top >= c1.close - 0.15 * c1.body
        and c3.is_bear
        and c3.body_ratio >= 0.45
        and c3.close <= c1_mid
        and (not trend_context or idx < 4 or trend_into_star == "UP" or max(c1.high, c2.high) >= recent_high)
    ):
        matches.append(_make_match(idx, candles[idx], "EVENING_STAR", timeframe))

    return matches


def _normalize_selection_types(selection_types: Optional[Sequence[str]]) -> Optional[set]:
    if selection_types is None:
        return None
    alias_map = {
        "1": "single",
        "single": "single",
        "single_stick": "single",
        "2": "double",
        "double": "double",
        "double_stick": "double",
        "3": "triple",
        "triple": "triple",
        "triple_stick": "triple",
    }
    normalized = set()
    for item in selection_types:
        key = alias_map.get(str(item).strip().lower())
        if key:
            normalized.add(key)
    return normalized


def identify_candle_patterns(
    candles: Sequence[Dict[str, Any]],
    timeframe: str = "5m",
    trend_context: bool = True,
    enabled_patterns: Optional[Sequence[str]] = None,
    selection_types: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    """
    Scans an OHLC candle series of any timeframe and returns all detected
    single-stick, double-stick, and triple-stick patterns in chronological order.
    """
    if not candles:
        return []

    allowed = set(enabled_patterns) if enabled_patterns is not None else None
    allowed_cats = _normalize_selection_types(selection_types)
    if allowed_cats is None:
        allowed_cats = {"single", "double", "triple"}
    results: List[Dict[str, Any]] = []

    for i in range(len(candles)):
        triple = (
            identify_triple_candle_patterns(candles, i, timeframe=timeframe, trend_context=trend_context)
            if "triple" in allowed_cats
            else []
        )
        double = (
            identify_double_candle_patterns(candles, i, timeframe=timeframe, trend_context=trend_context)
            if "double" in allowed_cats
            else []
        )
        single = (
            identify_single_candle_patterns(candles, i, timeframe=timeframe, trend_context=trend_context)
            if "single" in allowed_cats
            else []
        )
        for match in [*triple, *double, *single]:
            if allowed is None or match.pattern_id in allowed:
                results.append(match.to_dict())

    return results
