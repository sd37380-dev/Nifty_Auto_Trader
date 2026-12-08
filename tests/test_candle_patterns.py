"""
Unit tests for single-stick & double-stick candlestick pattern identification
across all timeframes, plus 3-minute resampling.
"""

import pytest

from nifty_trader.features.candle_patterns import (
    PATTERN_CATALOG,
    identify_candle_patterns,
)
from nifty_trader.market_data.dhan_futures_service import resample_candles_to_minutes


def _bar(t: int, o: float, h: float, l: float, c: float, v: int = 10000):
    return {"time": t, "open": o, "high": h, "low": l, "close": c, "volume": v}


def _uptrend_prefix(base_t: int = 1700000000, step: int = 300, base_px: float = 24000.0):
    return [
        _bar(base_t + i * step, base_px + i * 20, base_px + i * 20 + 25, base_px + i * 20 - 5, base_px + i * 20 + 20)
        for i in range(6)
    ]


def _downtrend_prefix(base_t: int = 1700000000, step: int = 300, base_px: float = 24500.0):
    return [
        _bar(base_t + i * step, base_px - i * 20, base_px - i * 20 + 5, base_px - i * 20 - 25, base_px - i * 20 - 20)
        for i in range(6)
    ]


def test_single_stick_doji_family():
    base = _downtrend_prefix()
    t0 = base[-1]["time"] + 300
    # Dragonfly Doji: open/close at high, long lower wick
    dragonfly = _bar(t0, 24380, 24381, 24340, 24380.5)
    # Gravestone Doji: open/close at low, long upper wick
    gravestone = _bar(t0 + 300, 24340, 24385, 24339, 24341)
    # Long-Legged Doji: tiny body in middle, big upper & lower wicks
    long_legged = _bar(t0 + 600, 24360, 24390, 24330, 24361)

    candles = base + [dragonfly, gravestone, long_legged]
    matches = identify_candle_patterns(candles, timeframe="5m")
    by_time = {m["time"]: [x["pattern_id"] for x in matches if x["time"] == m["time"]] for m in matches}

    assert "DRAGONFLY_DOJI" in by_time[t0]
    assert "GRAVESTONE_DOJI" in by_time[t0 + 300]
    assert "LONG_LEGGED_DOJI" in by_time[t0 + 600]


def test_single_stick_hanging_man_and_shooting_star():
    up = _uptrend_prefix()
    t_hm = up[-1]["time"] + 300
    # Hanging man after uptrend: small body at top, long lower wick >= 2x body, tiny upper wick
    hanging_man = _bar(t_hm, 24120, 24122, 24080, 24115)
    res_hm = identify_candle_patterns(up + [hanging_man], timeframe="15m", trend_context=True)
    assert any(m["pattern_id"] == "HANGING_MAN" and m["time"] == t_hm for m in res_hm)

    # Same candle in a downtrend triggers Hammer (not Hanging Man) when trend_context=True
    down = _downtrend_prefix()
    t_down = down[-1]["time"] + 300
    hm_in_down = _bar(t_down, 24380, 24382, 24340, 24375)
    res_hm_down = identify_candle_patterns(down + [hm_in_down], timeframe="15m", trend_context=True)
    assert not any(m["pattern_id"] == "HANGING_MAN" and m["time"] == t_down for m in res_hm_down)
    assert any(m["pattern_id"] == "HAMMER" and m["time"] == t_down for m in res_hm_down)
    # Real-world Hammer with small ~16% upper wick (e.g., NIFTY_FUT 09:15 pin bar)
    t_ham_uw = t_down + 300
    hammer_uw = _bar(t_ham_uw, 26034.0, 26050.0, 26005.6, 26042.7)
    res_ham_uw = identify_candle_patterns(down + [hammer_uw], timeframe="5m", trend_context=True)
    assert any(m["pattern_id"] == "HAMMER" and m["time"] == t_ham_uw for m in res_ham_uw)
    # With trend_context=False (pure geometry), both Hanging Man and Hammer match
    res_hm_pure = identify_candle_patterns(down + [hm_in_down], timeframe="15m", trend_context=False)
    assert any(m["pattern_id"] == "HANGING_MAN" and m["time"] == t_down for m in res_hm_pure)
    assert any(m["pattern_id"] == "HAMMER" and m["time"] == t_down for m in res_hm_pure)

    # Shooting star after uptrend: small body (10%-35% of range) at bottom, long upper wick >= 2x body, tiny lower wick
    t_ss = up[-1]["time"] + 300
    shooting_star = _bar(t_ss, 24128, 24170, 24120, 24121)
    res_ss = identify_candle_patterns(up + [shooting_star], timeframe="1h", trend_context=True)
    assert any(m["pattern_id"] == "SHOOTING_STAR" and m["time"] == t_ss for m in res_ss)

    # Inverted Hammer after downtrend: small lower body, long upper wick >= 2x body
    inv_hammer = _bar(t_down, 24348, 24390, 24340, 24341)
    res_ih = identify_candle_patterns(down + [inv_hammer], timeframe="5m", trend_context=True)
    assert any(m["pattern_id"] == "INVERTED_HAMMER" and m["time"] == t_down for m in res_ih)
    assert not any(m["pattern_id"] == "SHOOTING_STAR" and m["time"] == t_down for m in res_ih)
    res_ih_pure = identify_candle_patterns(down + [inv_hammer], timeframe="5m", trend_context=False)
    assert any(m["pattern_id"] == "INVERTED_HAMMER" and m["time"] == t_down for m in res_ih_pure)
    assert any(m["pattern_id"] == "SHOOTING_STAR" and m["time"] == t_down for m in res_ih_pure)


def test_single_stick_marubozu_and_spinning_top_bottom():
    up = _uptrend_prefix()
    t_up = up[-1]["time"] + 300
    bull_marubozu = _bar(t_up, 24120, 24171, 24119, 24170)
    bear_marubozu = _bar(t_up + 300, 24170, 24171, 24119, 24120)
    # Spinning Top in uptrend: small centered body, balanced wicks
    spinning_top = _bar(t_up + 600, 24140, 24165, 24115, 24148)

    res_up = identify_candle_patterns(up + [bull_marubozu, bear_marubozu], timeframe="5m")
    ids_up = {(m["time"], m["pattern_id"]) for m in res_up}
    assert (t_up, "BULLISH_MARUBOZU") in ids_up
    assert (t_up + 300, "BEARISH_MARUBOZU") in ids_up

    res_spin_top = identify_candle_patterns(up + [spinning_top], timeframe="5m")
    assert any(m["pattern_id"] == "SPINNING_TOP" and m["time"] == t_up + 600 for m in res_spin_top)

    down = _downtrend_prefix()
    t_dn = down[-1]["time"] + 300
    spinning_bottom = _bar(t_dn, 24370, 24395, 24345, 24378)
    res_spin_bot = identify_candle_patterns(down + [spinning_bottom], timeframe="1d")
    assert any(m["pattern_id"] == "SPINNING_BOTTOM" and m["time"] == t_dn for m in res_spin_bot)


def test_double_stick_patterns():
    base = _downtrend_prefix()
    t = base[-1]["time"] + 300

    # Bullish Engulfing
    prev_red = _bar(t, 24390, 24395, 24365, 24370)
    curr_bull_engulf = _bar(t + 300, 24368, 24405, 24365, 24400)
    res = identify_candle_patterns(base + [prev_red, curr_bull_engulf], timeframe="5m")
    assert any(m["pattern_id"] == "BULLISH_ENGULFING" and m["time"] == t + 300 for m in res)

    # Bearish Engulfing
    prev_green = _bar(t, 24370, 24395, 24365, 24390)
    curr_bear_engulf = _bar(t + 300, 24392, 24398, 24360, 24365)
    res = identify_candle_patterns(base + [prev_green, curr_bear_engulf], timeframe="15m")
    assert any(m["pattern_id"] == "BEARISH_ENGULFING" and m["time"] == t + 300 for m in res)

    # Bullish Harami
    big_red = _bar(t, 24420, 24425, 24355, 24360)
    small_green = _bar(t + 300, 24372, 24392, 24370, 24390)
    res = identify_candle_patterns(base + [big_red, small_green], timeframe="1h")
    assert any(m["pattern_id"] == "BULLISH_HARAMI" and m["time"] == t + 300 for m in res)

    # Bearish Harami
    big_green = _bar(t, 24360, 24425, 24355, 24420)
    small_red = _bar(t + 300, 24408, 24410, 24388, 24390)
    res = identify_candle_patterns(base + [big_green, small_red], timeframe="4h")
    assert any(m["pattern_id"] == "BEARISH_HARAMI" and m["time"] == t + 300 for m in res)

    # Piercing Line
    red_day = _bar(t, 24420, 24424, 24358, 24360)
    pierce_green = _bar(t + 300, 24350, 24405, 24348, 24400)  # mid = 24390, close < 24420
    res = identify_candle_patterns(base + [red_day, pierce_green], timeframe="1d")
    assert any(m["pattern_id"] == "PIERCING_LINE" and m["time"] == t + 300 for m in res)

    # Dark Cloud Cover
    green_day = _bar(t, 24360, 24424, 24358, 24420)
    dark_red = _bar(t + 300, 24430, 24432, 24375, 24380)  # mid = 24390, close > 24360
    res = identify_candle_patterns(base + [green_day, dark_red], timeframe="1w")
    assert any(m["pattern_id"] == "DARK_CLOUD_COVER" and m["time"] == t + 300 for m in res)


@pytest.mark.parametrize("tf,scale", [
    ("1m", 0.2),
    ("3m", 0.5),
    ("5m", 1.0),
    ("15m", 2.0),
    ("30m", 3.0),
    ("1h", 5.0),
    ("4h", 10.0),
    ("1d", 25.0),
    ("1w", 80.0),
])
def test_scale_invariance_across_all_timeframes(tf: str, scale: float):
    base_px = 24000.0
    candles = []
    for i in range(6):
        candles.append(_bar(
            1700000000 + i * 60,
            base_px - i * 10 * scale,
            base_px - i * 10 * scale + 2 * scale,
            base_px - i * 10 * scale - 12 * scale,
            base_px - i * 10 * scale - 10 * scale,
        ))
    t_last = candles[-1]["time"]
    candles.append(_bar(t_last + 60, base_px - 60 * scale, base_px - 59.5 * scale, base_px - 100 * scale, base_px - 60 * scale))
    candles.append(_bar(t_last + 120, base_px - 55 * scale, base_px - 54 * scale, base_px - 95 * scale, base_px - 90 * scale))
    candles.append(_bar(t_last + 180, base_px - 92 * scale, base_px - 45 * scale, base_px - 93 * scale, base_px - 50 * scale))

    matches = identify_candle_patterns(candles, timeframe=tf)
    found = {m["pattern_id"] for m in matches}
    assert "DRAGONFLY_DOJI" in found
    assert "BULLISH_ENGULFING" in found
    assert all(m["timeframe"] == tf for m in matches)
    assert len(PATTERN_CATALOG) == 23


def test_double_stick_kickers_and_tweezers():
    down = _downtrend_prefix()
    t_dn = down[-1]["time"] + 300
    # Tweezer Bottom: red bar then green bar sharing same low at bottom of downtrend
    tb_red = _bar(t_dn, 24400, 24405, 24360, 24368)
    tb_green = _bar(t_dn + 300, 24368, 24408, 24361, 24402)
    res_tb = identify_candle_patterns(down + [tb_red, tb_green], timeframe="5m")
    assert any(m["pattern_id"] == "TWEEZER_BOTTOM" and m["time"] == t_dn + 300 for m in res_tb)

    up = _uptrend_prefix()
    t_up = up[-1]["time"] + 300
    # Tweezer Top: green bar then red bar sharing same high at top of uptrend
    tt_green = _bar(t_up, 24120, 24165, 24115, 24155)
    tt_red = _bar(t_up + 300, 24155, 24164, 24118, 24122)
    res_tt = identify_candle_patterns(up + [tt_green, tt_red], timeframe="15m")
    assert any(m["pattern_id"] == "TWEEZER_TOP" and m["time"] == t_up + 300 for m in res_tt)

    # Bullish Kicker: strong red bar followed by strong green bar kicking open >= prior open
    bk_red = _bar(t_dn, 24410, 24414, 24362, 24365)
    bk_green = _bar(t_dn + 300, 24415, 24468, 24412, 24465)
    res_bk = identify_candle_patterns(down + [bk_red, bk_green], timeframe="1d")
    assert any(m["pattern_id"] == "BULLISH_KICKER" and m["time"] == t_dn + 300 for m in res_bk)

    # Bearish Kicker: strong green bar followed by strong red bar kicking open <= prior open
    sk_green = _bar(t_up, 24120, 24168, 24116, 24165)
    sk_red = _bar(t_up + 300, 24115, 24118, 24062, 24065)
    res_sk = identify_candle_patterns(up + [sk_green, sk_red], timeframe="1d")
    assert any(m["pattern_id"] == "BEARISH_KICKER" and m["time"] == t_up + 300 for m in res_sk)


def test_triple_stick_morning_and_evening_star_and_selection_types():
    down = _downtrend_prefix()
    t = down[-1]["time"] + 300
    # Morning Star (3-candle): large red -> small star at bottom -> strong green >= c1 mid
    ms1 = _bar(t, 24400, 24405, 24340, 24345)          # mid = 24372.5
    ms2 = _bar(t + 300, 24340, 24348, 24328, 24342)    # small body star
    ms3 = _bar(t + 600, 24345, 24395, 24342, 24390)    # closes > 24372.5
    res_ms = identify_candle_patterns(down + [ms1, ms2, ms3], timeframe="15m")
    assert any(m["pattern_id"] == "MORNING_STAR" and m["time"] == t + 600 for m in res_ms)

    up = _uptrend_prefix()
    tu = up[-1]["time"] + 300
    # Evening Star (3-candle): large green -> small star at top -> strong red <= c1 mid
    es1 = _bar(tu, 24120, 24182, 24118, 24180)         # mid = 24150
    es2 = _bar(tu + 300, 24184, 24194, 24178, 24182)   # small body star
    es3 = _bar(tu + 600, 24178, 24180, 24125, 24130)   # closes < 24150
    res_es = identify_candle_patterns(up + [es1, es2, es3], timeframe="1h")
    assert any(m["pattern_id"] == "EVENING_STAR" and m["time"] == tu + 600 for m in res_es)

    # Selection type filtering: 1 (single), 2 (double), 3 (triple)
    only_single = identify_candle_patterns(down + [ms1, ms2, ms3], timeframe="15m", selection_types=["1"])
    assert all(m["category"] == "single" for m in only_single)

    only_double = identify_candle_patterns(down + [ms1, ms2, ms3], timeframe="15m", selection_types=["2"])
    assert all(m["category"] == "double" for m in only_double)

    only_triple = identify_candle_patterns(down + [ms1, ms2, ms3], timeframe="15m", selection_types=["3"])
    assert len(only_triple) == 1
    assert only_triple[0]["pattern_id"] == "MORNING_STAR"
    assert only_triple[0]["category"] == "triple"


def test_resample_candles_to_3m():
    # 09:15 IST on 2026-12-04 -> epoch 1796355900
    anchor = 1796355900
    bars_1m = [
        _bar(anchor + 0,   24000, 24010, 23995, 24005, 100),
        _bar(anchor + 60,  24005, 24018, 24002, 24012, 150),
        _bar(anchor + 120, 24012, 24015, 24000, 24008, 200),
        _bar(anchor + 180, 24008, 24025, 24006, 24020, 250),
        _bar(anchor + 240, 24020, 24030, 24015, 24028, 300),
    ]
    bars_3m = resample_candles_to_minutes(bars_1m, bucket_minutes=3, align_ist_market=True)
    assert len(bars_3m) == 2
    assert bars_3m[0]["open"] == 24000
    assert bars_3m[0]["high"] == 24018
    assert bars_3m[0]["low"] == 23995
    assert bars_3m[0]["close"] == 24008
    assert bars_3m[0]["volume"] == 450
    assert bars_3m[1]["open"] == 24008
    assert bars_3m[1]["high"] == 24030
    assert bars_3m[1]["close"] == 24028
    assert bars_3m[1]["volume"] == 550
