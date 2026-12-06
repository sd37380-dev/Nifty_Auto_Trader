"""
Unit tests for Multi-Timeframe CPR & S/R Levels engine across intraday, daily, and weekly timeframes.
"""

from datetime import datetime, timedelta, timezone
import pytest

from nifty_trader.features.cpr_levels import (
    calculate_cpr_with_levels,
    resolve_cpr_period,
)

IST = timezone(timedelta(hours=5, minutes=30))


def _ts(year: int, month: int, day: int, hour: int = 9, minute: int = 15) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=IST).timestamp())


def test_resolve_cpr_period_across_timeframes():
    for tf in ("1m", "2m", "3m", "5m", "15m", "30m", "1h", "4h"):
        assert resolve_cpr_period(tf, "auto") == "daily"
    assert resolve_cpr_period("1d", "auto") == "weekly"
    assert resolve_cpr_period("1w", "auto") == "monthly"
    assert resolve_cpr_period("1wk", "auto") == "monthly"

    # Explicit overrides work on any timeframe
    assert resolve_cpr_period("5m", "weekly") == "weekly"
    assert resolve_cpr_period("15m", "monthly") == "monthly"
    assert resolve_cpr_period("1d", "daily") == "daily"


def test_cpr_tc_bc_ordering_and_levels_on_bearish_and_bullish_sessions():
    # Day 1 (bearish close < midpoint): H=24200, L=24000, C=24020
    # P = (24200+24000+24020)/3 = 24073.33, BC_raw = 24100, TC_raw = 24046.67 -> TC=24100, BC=24046.67
    candles = [
        {"time": _ts(2026, 12, 1, 9, 15), "open": 24180, "high": 24200, "low": 24080, "close": 24100},
        {"time": _ts(2026, 12, 1, 15, 0), "open": 24100, "high": 24110, "low": 24000, "close": 24020},
        # Day 2 (above Day 1 TC -> Virgin CPR!)
        {"time": _ts(2026, 12, 2, 9, 15), "open": 24120, "high": 24190, "low": 24115, "close": 24180},
        {"time": _ts(2026, 12, 2, 15, 0), "open": 24180, "high": 24250, "low": 24160, "close": 24240},
    ]
    res = calculate_cpr_with_levels(candles, timeframe="5m", cpr_period="auto")
    assert res["effective_period"] == "daily"
    cur = res["current"]
    assert cur is not None
    assert cur["tc"] >= cur["pivot"] >= cur["bc"]
    assert cur["tc"] == pytest.approx(24100.0, abs=0.05)
    assert cur["pivot"] == pytest.approx(24073.33, abs=0.05)
    assert cur["bc"] == pytest.approx(24046.67, abs=0.05)
    assert cur["r1"] == pytest.approx(2 * 24073.3333 - 24000.0, abs=0.1)
    assert cur["s1"] == pytest.approx(2 * 24073.3333 - 24200.0, abs=0.1)
    assert cur["r2"] > cur["r1"] > cur["tc"]
    assert cur["r4"] > cur["r3"] > cur["r2"]
    assert cur["s4"] < cur["s3"] < cur["s2"] < cur["s1"] < cur["bc"]
    assert cur["prev_high"] == 24200.0
    assert cur["prev_low"] == 24000.0
    assert cur["is_virgin"] is True
    assert res["next_cpr"] is not None
    assert len(res["series"]["tc"]) == len(candles)


def test_weekly_cpr_on_daily_and_monthly_cpr_on_weekly_timeframe():
    # Week 1 (Nov 23-27, 2026) and Week 2 (Nov 30 - Dec 4, 2026)
    daily_bars = [
        {"time": _ts(2026, 11, 23), "open": 24000, "high": 24150, "low": 23950, "close": 24100},
        {"time": _ts(2026, 11, 27), "open": 24100, "high": 24300, "low": 24050, "close": 24250},
        {"time": _ts(2026, 12, 1),  "open": 24260, "high": 24400, "low": 24200, "close": 24350},
    ]
    res_1d = calculate_cpr_with_levels(daily_bars, timeframe="1d", cpr_period="auto")
    assert res_1d["effective_period"] == "weekly"
    cur_w = res_1d["current"]
    # Prev week H=24300, L=23950, C=24250
    expected_p = round((24300 + 23950 + 24250) / 3.0, 2)
    assert cur_w["pivot"] == expected_p
    assert cur_w["prev_high"] == 24300.0
    assert cur_w["prev_low"] == 23950.0

    # Weekly bars spanning Nov & Dec -> Monthly CPR
    weekly_bars = [
        {"time": _ts(2026, 11, 9),  "open": 23800, "high": 24100, "low": 23700, "close": 24000},
        {"time": _ts(2026, 11, 23), "open": 24000, "high": 24300, "low": 23900, "close": 24200},
        {"time": _ts(2026, 12, 1),  "open": 24220, "high": 24500, "low": 24180, "close": 24450},
    ]
    res_1w = calculate_cpr_with_levels(weekly_bars, timeframe="1w", cpr_period="auto")
    assert res_1w["effective_period"] == "monthly"
    cur_m = res_1w["current"]
    # Prev month (Nov) H=24300, L=23700, C=24200
    assert cur_m["pivot"] == round((24300 + 23700 + 24200) / 3.0, 2)
    assert cur_m["prev_high"] == 24300.0
    assert cur_m["prev_low"] == 23700.0
