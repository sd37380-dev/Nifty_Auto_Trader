import pytest
from nifty_trader.features.reaction_zones import (
    detect_reaction_zones,
    get_timeframe_rz_profile,
)


def _bar(t, o, h, l, c, v=1000):
    return {"time": t, "open": o, "high": h, "low": l, "close": c, "volume": v}


def _sideways_series():
    """Builds a sideways range oscillating between ~25800 support and ~25950 resistance."""
    bars = [
        _bar(1, 25880, 25900, 25860, 25870),
        _bar(2, 25870, 25875, 25825, 25830),
        _bar(3, 25830, 25840, 25800, 25820),  # Prior Reversal Low ~25800
        _bar(4, 25820, 25870, 25818, 25865),
        _bar(5, 25865, 25920, 25860, 25915),
        _bar(6, 25915, 25950, 25910, 25930),  # Prior Reversal High ~25950
        _bar(7, 25930, 25935, 25885, 25890),
        _bar(8, 25890, 25895, 25840, 25845),
        _bar(9, 25845, 25850, 25805, 25835),  # Second bounce near ~25805
        _bar(10, 25835, 25890, 25830, 25885),
        _bar(11, 25885, 25945, 25880, 25925),
        _bar(12, 25925, 25955, 25915, 25920), # Second rejection near ~25955
        _bar(13, 25920, 25922, 25875, 25880),
        _bar(14, 25880, 25885, 25845, 25850),
    ]
    return bars


def test_timeframe_profile_auto_adjusts_intraday_vs_swing():
    p_1m = get_timeframe_rz_profile("1m")
    p_5m = get_timeframe_rz_profile("5m")
    p_1h = get_timeframe_rz_profile("1h")
    p_1d = get_timeframe_rz_profile("1d")

    assert p_1m["mode"] == "INTRADAY_SCALP"
    assert p_5m["mode"] == "INTRADAY"
    assert p_1h["mode"] == "SWING"
    assert p_1d["mode"] == "POSITIONAL_SWING"
    assert p_1m["base_atr"] < p_5m["base_atr"] < p_1h["base_atr"] < p_1d["base_atr"]
    assert p_1m["pivot_lr"] < p_5m["pivot_lr"] < p_1h["pivot_lr"] < p_1d["pivot_lr"]


def test_sideways_support_confirms_blinking_on_single_candle_hammer():
    bars = _sideways_series()
    # Price approaches 25800 support and forms a crisp Bullish Hammer (long lower wick, tiny upper wick)
    bars.append(_bar(15, 25850, 25852, 25820, 25824))
    bars.append(_bar(16, 25824, 25836, 25798, 25834))  # range=38, body=10, lower_wick=26, upper_wick=2

    res = detect_reaction_zones(bars, timeframe="5m")
    assert res["regime"] == "SIDEWAYS"
    assert len(res["confirmed_zones"]) >= 1

    sup_rz = next((z for z in res["confirmed_zones"] if z["role"] == "SUPPORT"), None)
    assert sup_rz is not None
    assert sup_rz["blinking"] is True
    assert sup_rz["confirmed_pattern"] == "Hammer"
    assert sup_rz["confirmed_category"] == "single"
    assert sup_rz["confirmed_bias"] == "BULLISH"
    assert sup_rz["spot_price"] is not None


def test_pre_reach_and_post_break_reclaim_reactions_auto_confirm():
    # 1. Pre-reach reversal BEFORE touching resistance level (26025) via Shooting Star
    bars_pre = _sideways_series()
    # Add structural key resistance at 26025 (isolated above 25955 range top)
    levels = [{"price": 26025.0, "label": "Max Call OI Wall", "side": "RESISTANCE", "strength": 3.0}]
    # Advance near 26025 without touching the zone core, form Shooting Star just before level
    bars_pre.append(_bar(15, 25950, 25990, 25948, 25988))
    bars_pre.append(_bar(16, 25988, 26005, 25978, 25982))  # range=27, upper_wick=17 (>2x body=6), lower_wick=4

    res_pre = detect_reaction_zones(bars_pre, timeframe="5m", structural_levels=levels)
    res_zone = next((z for z in res_pre["zones"] if abs(z["center_price"] - 26025.0) <= 25.0), None)
    assert res_zone is not None
    assert res_zone["confirmed"] is True
    assert res_zone["blinking"] is True
    assert res_zone["confirmed_bias"] == "BEARISH"
    assert res_zone["trigger_type"] in ("PRE_REACH", "CLOSE_PREV_LEVEL", "IN_ZONE")

    # 2. Post-break sweep & reclaim BELOW support ~25800 via Bullish Engulfing (multi-candle)
    bars_brk = _sideways_series()
    bars_brk.append(_bar(15, 25825, 25828, 25772, 25782))  # breaks below ~25800 zone
    bars_brk.append(_bar(16, 25780, 25838, 25778, 25832))  # Bullish Engulfing reclaims back above support

    res_brk = detect_reaction_zones(bars_brk, timeframe="5m")
    sup_zone = next((z for z in res_brk["confirmed_zones"] if z["role"] == "SUPPORT"), None)
    assert sup_zone is not None
    assert sup_zone["blinking"] is True
    assert sup_zone["confirmed_category"] in ("double", "triple", "single")
    assert sup_zone["confirmed_bias"] == "BULLISH"
    assert sup_zone["trigger_type"] in ("POST_BREAK_RECLAIM", "IN_ZONE")


def test_swing_multi_candle_morning_star_and_evening_star_confirm_reaction():
    # Trending down into swing support then Morning Star (3-candle multi-candle pattern)
    bars = [
        _bar(1, 25520, 25535, 25460, 25470),
        _bar(2, 25470, 25480, 25400, 25410),
        _bar(3, 25410, 25420, 25340, 25350),
        _bar(4, 25350, 25360, 25280, 25290),
        _bar(5, 25290, 25300, 25200, 25220),  # Prior Reversal Low @ 25200
        _bar(6, 25220, 25340, 25215, 25330),
        _bar(7, 25330, 25460, 25325, 25450),
        _bar(8, 25450, 25560, 25445, 25550),  # Prior Swing High @ 25560
        _bar(9, 25550, 25555, 25430, 25440),
        _bar(10, 25440, 25450, 25330, 25340),
        _bar(11, 25340, 25345, 25245, 25255),
        # Morning Star right around swing support ~25200
        _bar(12, 25260, 25262, 25205, 25210),  # Bearish leg
        _bar(13, 25208, 25216, 25194, 25204),  # Small star at support
        _bar(14, 25206, 25275, 25202, 25270),  # Strong bullish recovery past midpoint
    ]
    res = detect_reaction_zones(bars, timeframe="1h")
    assert res["timeframe_mode"] == "SWING"
    assert res["regime"] == "SWING"
    sup = next((z for z in res["confirmed_zones"] if z["role"] == "SUPPORT"), None)
    assert sup is not None
    assert sup["blinking"] is True
    assert sup["confirmed_pattern"] == "Morning Star"
    assert sup["confirmed_category"] == "triple"


def test_level_26300_evening_star_reversal_and_blink():
    """Models 2026-12-08 NIFTY_FUT 26300 reversal: previously reached HTF/round level -> Evening Star -> reversal -> blinking spot."""
    # Prior 1D highs around 26298-26320 (previously reached level)
    htf_daily = [
        _bar(1764547200, 26150, 26315, 26120, 26210),
        _bar(1764633600, 26210, 26260, 26100, 26180),
        _bar(1764720000, 26180, 26325, 26140, 26290),
        _bar(1764806400, 26290, 26298, 26050, 26120),
        _bar(1764892800, 26120, 26200, 25950, 26030),
    ]
    # 5m session: rally to 26275 (10:25), dip to 26202, rally to 26300 (11:30), Evening Star (11:35), reverse down to 26140
    t0 = 1796702700
    bars_5m = [
        _bar(t0 + 0 * 300, 26040, 26085, 26035, 26080),
        _bar(t0 + 1 * 300, 26080, 26125, 26075, 26120),
        _bar(t0 + 2 * 300, 26120, 26185, 26115, 26175),
        _bar(t0 + 3 * 300, 26175, 26230, 26170, 26220),
        _bar(t0 + 4 * 300, 26220, 26275, 26212, 26250),  # Prior reach ~26275
        _bar(t0 + 5 * 300, 26250, 26264, 26225, 26234),
        _bar(t0 + 6 * 300, 26234, 26242, 26202, 26237),
        _bar(t0 + 7 * 300, 26237, 26265, 26235, 26256),
        _bar(t0 + 8 * 300, 26257, 26298, 26250, 26295),  # Evening Star bar 1 (bullish)
        _bar(t0 + 9 * 300, 26296, 26300, 26280, 26296.5),  # Evening Star bar 2 (star @ 26300)
        _bar(t0 + 10 * 300, 26296.5, 26298, 26260, 26275),  # Evening Star bar 3 (bearish close <= mid)
        _bar(t0 + 11 * 300, 26275, 26281, 26232, 26232),   # Price reverses down
        _bar(t0 + 12 * 300, 26232, 26240, 26186, 26198),
        _bar(t0 + 13 * 300, 26198, 26205, 26140, 26150),
    ]

    res = detect_reaction_zones(bars_5m, timeframe="5m", htf_candles=htf_daily)
    top_res = next((z for z in res["confirmed_zones"] if z["role"] == "RESISTANCE" and z["spot_price"] >= 26290), None)
    assert top_res is not None
    assert top_res["blinking"] is True
    assert top_res["reversal_confirmed"] is True
    assert top_res["confirmed_pattern"] == "Evening Star"
    assert top_res["reversal_pts"] >= 140.0
