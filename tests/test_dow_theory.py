"""Tests for Dow Theory Market Structure & Next Move Prediction Engine."""

from nifty_trader.features.dow_theory import analyze_dow_theory, detect_swing_points


def _make_wave_candles(closes, spread=8.0, base_vol=12000, up_vol_mult=1.4, down_vol_mult=0.8):
    candles = []
    t0 = 1700000000
    for idx, cl in enumerate(closes):
        op = closes[idx - 1] if idx > 0 else cl - 2.0
        hi = max(op, cl) + spread
        lo = min(op, cl) - spread
        vol = int(base_vol * (up_vol_mult if cl >= op else down_vol_mult))
        candles.append({
            "time": t0 + idx * 300,
            "open": round(op, 2),
            "high": round(hi, 2),
            "low": round(lo, 2),
            "close": round(cl, 2),
            "volume": vol,
        })
    return candles


def test_dow_theory_uptrend_and_next_move_prediction():
    # Clear Higher High / Higher Low sequence:
    # 100 -> 140 (H) -> 115 (L) -> 170 (HH) -> 145 (HL) -> 195 (HH) -> 170 (HL) -> 205
    closes = [
        100, 108, 120, 132, 140, 134, 125, 115, 122, 135,
        150, 162, 170, 160, 152, 145, 155, 168, 182, 195,
        185, 176, 170, 178, 190, 200, 205,
    ]
    candles = _make_wave_candles(closes, spread=3.0, up_vol_mult=1.5, down_vol_mult=0.7)

    swings = detect_swing_points(candles, left_bars=2, right_bars=2)
    labels = [s["label"] for s in swings]
    assert "HH" in labels
    assert "HL" in labels

    res = analyze_dow_theory(candles, timeframe="5m", pivot_left=2, pivot_right=2)
    assert res["trend"] == "UPTREND"
    assert res["bias"] == "BULLISH"
    assert res["volume_confirmation"] == "CONFIRMED"
    assert res["confidence"] >= 70
    nm = res["next_move"]
    assert nm is not None
    assert nm["bias"] == "BULLISH"
    assert nm["target_2"] > nm["target_1"] > nm["trigger_level"] > nm["invalidation_level"]
    assert nm["pullback_zone_low"] < nm["pullback_zone_mid"] < nm["pullback_zone_high"]


def test_dow_theory_downtrend_and_next_move_prediction():
    # Clear Lower High / Lower Low sequence:
    # 300 -> 260 (L) -> 285 (H) -> 230 (LL) -> 255 (LH) -> 200 (LL) -> 225 (LH) -> 190
    closes = [
        300, 290, 278, 268, 260, 268, 278, 285, 275, 258,
        242, 234, 230, 238, 248, 255, 244, 230, 215, 200,
        210, 220, 225, 215, 205, 196, 190,
    ]
    candles = _make_wave_candles(closes, spread=3.0, up_vol_mult=0.7, down_vol_mult=1.5)

    res = analyze_dow_theory(candles, timeframe="15m", pivot_left=2, pivot_right=2)
    assert res["trend"] == "DOWNTREND"
    assert res["bias"] == "BEARISH"
    assert res["volume_confirmation"] == "CONFIRMED"
    nm = res["next_move"]
    assert nm is not None
    assert nm["bias"] == "BEARISH"
    assert nm["target_2"] < nm["target_1"] < nm["trigger_level"] < nm["invalidation_level"]
    assert nm["pullback_zone_low"] < nm["pullback_zone_mid"] < nm["pullback_zone_high"]
