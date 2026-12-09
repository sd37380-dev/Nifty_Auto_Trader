from nifty_trader.features.liquidity_radar import (
    detect_liquidity_radar,
    get_timeframe_liq_profile,
)


def _bar(i, o, h, l, c, v=15000):
    return {"time": 1796702700 + i * 300, "open": o, "high": h, "low": l, "close": c, "volume": v}


def _equal_pool_series():
    """Builds clear Equal Highs (~26000 BSL) and Equal Lows (~25800 SSL) with price currently in the middle (~25900)."""
    return [
        _bar(-1, 25850, 25885, 25840, 25880),
        _bar(0, 25880, 25920, 25860, 25910),
        _bar(1, 25910, 25960, 25905, 25955),
        _bar(2, 25955, 26000, 25950, 25985),  # Equal High #1 @ 26000
        _bar(3, 25985, 25990, 25930, 25935),
        _bar(4, 25935, 25940, 25870, 25880),
        _bar(5, 25880, 25885, 25802, 25820),  # Equal Low #1 @ 25802
        _bar(6, 25820, 25890, 25818, 25885),
        _bar(7, 25885, 25955, 25880, 25950),
        _bar(8, 25950, 26004, 25945, 25980),  # Equal High #2 @ 26004 (EQH BSL)
        _bar(9, 25980, 25982, 25920, 25925),
        _bar(10, 25925, 25930, 25860, 25870),
        _bar(11, 25870, 25875, 25799, 25825),  # Equal Low #2 @ 25799 (EQL SSL)
        _bar(12, 25825, 25890, 25820, 25880),
        _bar(13, 25880, 25915, 25870, 25900),
    ]


def test_liquidity_radar_finds_zones_before_price_reaches_there():
    bars = _equal_pool_series()
    # Add Bullish FVG + Bullish OB around bars 14-16 while price pushes to 25960 (below 26000 BSL, above 25800 SSL)
    bars.append(_bar(14, 25900, 25912, 25892, 25895))  # bearish candle before impulse (Bull OB)
    bars.append(_bar(15, 25898, 25990, 25896, 25985))  # big displacement candle -> Bull FVG & Bull OB
    bars.append(_bar(16, 25985, 25995, 25955, 25960))  # stays above FVG low (~25912) & below BSL (26000)

    res = detect_liquidity_radar(bars, timeframe="5m")
    assert res["nearest_bsl"] is not None
    assert res["nearest_ssl"] is not None
    assert res["nearest_bsl"]["anchor_price"] >= 25995
    assert res["nearest_bsl"]["distance_pts"] > 0  # overhead BEFORE price reaches it
    assert any("EQH BSL" in z["label"] for z in res["bsl_zones"])
    assert any("EQL SSL" in z["label"] or "FVG" in z["label"] or "Order Block" in z["label"] for z in res["ssl_zones"])


def test_buy_signal_at_ssl_with_single_and_multi_candle_patterns():
    # 1. Single-Candle Hammer at EQL SSL (~25800)
    bars_single = _equal_pool_series()
    bars_single.append(_bar(14, 25900, 25902, 25845, 25850))
    bars_single.append(_bar(15, 25850, 25855, 25818, 25822))
    bars_single.append(_bar(16, 25822, 25838, 25785, 25835))  # Sweeps 25800 EQL SSL & closes Hammer!

    res_1 = detect_liquidity_radar(bars_single, timeframe="5m")
    assert res_1["latest_signal"] is not None
    assert res_1["latest_signal"]["signal"] == "BUY"
    assert res_1["latest_signal"]["run_type"] == "BULL_RUN"
    assert res_1["latest_signal"]["pattern_category"] == "single"

    # 2. Multi-Candle Morning Star (3-Candle) at EQL SSL (~25800)
    bars_multi = _equal_pool_series()
    bars_multi.append(_bar(14, 25900, 25902, 25818, 25825))   # Strong bearish drop into SSL
    bars_multi.append(_bar(15, 25822, 25828, 25792, 25810))   # Small star sweeping SSL @ 25792
    bars_multi.append(_bar(16, 25812, 25885, 25808, 25878))   # Strong bullish recovery -> Morning Star!

    res_3 = detect_liquidity_radar(bars_multi, timeframe="5m")
    assert res_3["latest_signal"] is not None
    assert res_3["latest_signal"]["signal"] == "BUY"
    assert res_3["latest_signal"]["pattern_name"] == "Morning Star"
    assert res_3["latest_signal"]["pattern_category"] == "triple"


def test_sell_signal_at_bsl_with_2_and_3_candle_patterns():
    # 1. 2-Candle Bearish Engulfing sweeping EQH BSL (~26000)
    bars_2 = _equal_pool_series()
    bars_2.append(_bar(14, 25900, 25955, 25898, 25950))
    bars_2.append(_bar(15, 25950, 25995, 25948, 25988))   # bull leg up into EQH
    bars_2.append(_bar(16, 25992, 26020, 25940, 25945))   # Sweeps EQH @ 26020 & Bearish Engulfing close!

    res_2 = detect_liquidity_radar(bars_2, timeframe="5m")
    assert res_2["latest_signal"] is not None
    assert res_2["latest_signal"]["signal"] == "SELL"
    assert res_2["latest_signal"]["run_type"] == "BEAR_RUN"
    assert res_2["latest_signal"]["pattern_category"] == "double"

    # 2. 3-Candle Evening Star at EQH BSL (~26000)
    bars_3 = _equal_pool_series()
    bars_3.append(_bar(14, 25920, 25995, 25918, 25990))   # Strong bull bar into EQH
    bars_3.append(_bar(15, 25992, 26015, 25986, 25998))   # Small star sweeping 26004 EQH
    bars_3.append(_bar(16, 25996, 26002, 25935, 25942))   # Strong bearish close below midpoint -> Evening Star!

    res_3 = detect_liquidity_radar(bars_3, timeframe="5m")
    assert res_3["latest_signal"] is not None
    assert res_3["latest_signal"]["signal"] == "SELL"
    assert res_3["latest_signal"]["pattern_name"] == "Evening Star"
    assert res_3["latest_signal"]["pattern_category"] == "triple"


def test_timeframe_profile_scaling():
    assert get_timeframe_liq_profile("5m")["zone_atr"] < get_timeframe_liq_profile("1h")["zone_atr"]


def test_rejects_premature_weak_and_wrong_side_signals():
    # 1. Price stalls above EQL SSL (~25800) with a red inverted hammer -> must NOT emit BUY
    bars = _equal_pool_series()
    bars.append(_bar(14, 25900, 25902, 25855, 25860))
    bars.append(_bar(15, 25860, 25880, 25825, 25828))
    bars.append(_bar(16, 25828, 25852, 25822, 25824))  # Red inverted hammer ABOVE 25800 SSL (never entered zone!)

    res = detect_liquidity_radar(bars, timeframe="5m")
    assert all(s["index"] != 16 for s in res["signals"])

    # 2. Stale BSL OI Wall far below spot (25800 when price is dropping from 25900 -> 25840) must NOT trigger SELL
    bars2 = _equal_pool_series()
    bars2.append(_bar(14, 25900, 25905, 25860, 25865))
    bars2.append(_bar(15, 25865, 25868, 25838, 25842))
    bars2.append(_bar(16, 25842, 25846, 25825, 25841))  # small chop / hanging shape approached from above
    res2 = detect_liquidity_radar(bars2, timeframe="5m", oi_walls={"max_call_strike": 25840})
    assert all(s["signal"] != "SELL" for s in res2["signals"] if s["index"] == 16)


def test_next_liquidity_draw_probability_after_ssl_and_bsl_tests():
    # 1. After SSL sweep & reclaim with Morning Star -> predicts draw UP toward BSL (>55%)
    bars_ssl_rev = _equal_pool_series()
    bars_ssl_rev.append(_bar(14, 25900, 25902, 25818, 25825))
    bars_ssl_rev.append(_bar(15, 25822, 25828, 25792, 25810))
    bars_ssl_rev.append(_bar(16, 25812, 25885, 25808, 25878))

    p_bull = detect_liquidity_radar(bars_ssl_rev, timeframe="5m")["prediction"]
    assert p_bull["up_bsl_prob"] + p_bull["down_ssl_prob"] == 100
    assert p_bull["up_bsl_prob"] > 55
    assert p_bull["primary_direction"] == "BSL"
    assert p_bull["tested_zone"] is not None
    assert p_bull["tested_zone"]["side"] == "SSL"
    assert p_bull["next_bsl_target"]["anchor_price"] >= 25890
    assert p_bull["market_status"] in {"TRENDING_UP", "BREAKOUT_UP", "TRENDING_DOWN", "BREAKDOWN_DOWN", "RANGE_ROTATION", "VOLATILE_CHOP"}
    assert len(p_bull["reasons"]) >= 1

    # 2. After BSL sweep & Evening Star rejection -> predicts draw DOWN toward SSL (>55%)
    bars_bsl_rev = _equal_pool_series()
    bars_bsl_rev.append(_bar(14, 25920, 25995, 25918, 25990))
    bars_bsl_rev.append(_bar(15, 25992, 26015, 25986, 25998))
    bars_bsl_rev.append(_bar(16, 25996, 26002, 25935, 25942))

    p_bear = detect_liquidity_radar(bars_bsl_rev, timeframe="5m")["prediction"]
    assert p_bear["up_bsl_prob"] + p_bear["down_ssl_prob"] == 100
    assert p_bear["down_ssl_prob"] > 55
    assert p_bear["primary_direction"] == "SSL"
    assert p_bear["tested_zone"] is not None
    assert p_bear["tested_zone"]["side"] == "BSL"
    assert p_bear["next_ssl_target"]["anchor_price"] < 25942

    # 3. After clean breakdown BELOW SSL (~25800) -> predicts bearish continuation to deeper SSL (>55%)
    bars_ssl_brk = _equal_pool_series()
    bars_ssl_brk.append(_bar(14, 25900, 25902, 25810, 25815))
    bars_ssl_brk.append(_bar(15, 25815, 25820, 25730, 25735))
    bars_ssl_brk.append(_bar(16, 25720, 25725, 25660, 25670))
    p_brk = detect_liquidity_radar(bars_ssl_brk, timeframe="5m")["prediction"]
    assert p_brk["down_ssl_prob"] > 55
    assert p_brk["primary_direction"] == "SSL"
    assert p_brk["test_outcome"] in {"SSL_BROKEN_BEAR", "BSL_REJECTED_BEAR"}
