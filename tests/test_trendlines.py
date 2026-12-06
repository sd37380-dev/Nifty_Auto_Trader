"""Tests for Multi-Timeframe Auto Trendline Drawing & Prediction Engine."""

import pytest

from nifty_trader.features.trendlines import (
    calculate_auto_trendlines,
    resolve_htf_for_timeframe,
)


def _make_candles(closes, step_sec=300, spread=2.5):
    t0 = 1700000000
    out = []
    for i, cl in enumerate(closes):
        op = closes[i - 1] if i > 0 else cl - 1.5
        out.append({
            "time": t0 + i * step_sec,
            "open": round(op, 2),
            "high": round(max(op, cl) + spread, 2),
            "low": round(min(op, cl) - spread, 2),
            "close": round(cl, 2),
            "volume": 12000,
        })
    return out


@pytest.mark.parametrize(
    "tf,mode,expected",
    [
        ("1m", "auto_htf", "15m"),
        ("3m", "auto_htf", "15m"),
        ("5m", "auto_htf", "1h"),
        ("15m", "auto_htf", "1h"),
        ("30m", "auto_htf", "4h"),
        ("1h", "auto_htf", "1d"),
        ("4h", "auto_htf", "1d"),
        ("1d", "auto_htf", "1w"),
        ("1w", "auto_htf", "1w"),
        ("5m", "current", "5m"),
        ("5m", "1d", "1d"),
    ],
)
def test_resolve_htf_for_timeframe(tf, mode, expected):
    assert resolve_htf_for_timeframe(tf, mode) == expected


def test_auto_trendline_ascending_channel_and_prediction():
    # Rising troughs + rising peaks
    closes = [
        100, 112, 125, 118, 108, 120, 136, 128, 118, 132,
        148, 140, 130, 144, 160, 152, 142, 156, 172, 166,
    ]
    candles = _make_candles(closes, step_sec=300)
    res = calculate_auto_trendlines(candles, timeframe="5m", pivot_len=2, predict_bars=10)

    assert res["support_line"] is not None
    assert res["support_line"]["direction"] == "ASCENDING"
    assert res["support_line"]["slope_per_bar"] > 0
    assert len(res["support_series"]) >= 2

    pred = res["prediction"]
    assert pred is not None
    assert pred["support_next_1"] > pred["support_now"]
    assert pred["support_horizon"] > pred["support_next_1"]


def test_auto_trendline_converging_apex_and_breakout():
    # Symmetrical / ascending triangle converging then breaking out
    closes = [
        100, 120, 140, 125, 110, 122, 136, 124, 116, 126,
        134, 126, 122, 128, 132, 128, 126, 135, 146, 155,
    ]
    candles = _make_candles(closes, step_sec=900)
    res = calculate_auto_trendlines(candles, timeframe="15m", pivot_len=2, predict_bars=12)

    assert res["support_line"] is not None
    assert res["resistance_line"] is not None
    assert res["status_signal"] == "BREAKOUT_ABOVE"
    assert res["prediction"]["predicted_bias"] == "BULLISH"
    assert res["prediction"]["predicted_target"] > candles[-1]["close"]
