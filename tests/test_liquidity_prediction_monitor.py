from datetime import datetime, timedelta, timezone
import json

from nifty_trader.features.liquidity_prediction_monitor import LiquidityPredictionMonitor
from tests.test_liquidity_radar import _bar, _equal_pool_series


def test_monitor_records_and_resolves_hit_and_invalidation(tmp_path):
    db_path = tmp_path / "liq_pred.db"
    rep_dir = tmp_path / "reports"
    mon = LiquidityPredictionMonitor(db_path=db_path, reports_root=rep_dir)

    # Day 1 prediction -> HIT target
    t_day1 = int(datetime(2026, 12, 8, 10, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))).timestamp())
    c_day1 = [{"time": t_day1, "open": 26000, "high": 26015, "low": 25995, "close": 26010}]
    res_day1 = {
        "atr": 20.0,
        "latest_signal": None,
        "prediction": {
            "primary_direction": "BSL",
            "up_bsl_prob": 74,
            "down_ssl_prob": 26,
            "primary_prob": 74,
            "market_status": "RANGE_ROTATION",
            "test_outcome": "SSL_REJECTED_BULL",
            "tested_zone": {"label": "EQL SSL", "zone_low": 25985, "zone_high": 26002},
            "primary_target": {"side": "BSL", "label": "EQH BSL", "zone_low": 26070, "zone_high": 26090, "anchor_price": 26080},
            "invalidation_level": 25978,
            "reasons": ["SSL Reclaimed"],
        },
    }
    pid1 = mon.record_prediction("NIFTY_FUT", "5m", c_day1, res_day1)
    assert pid1 == f"NIFTY_FUT|5M|{t_day1}"
    # Duplicate bar_time is ignored (idempotent)
    mon.record_prediction("NIFTY_FUT", "5m", c_day1, res_day1)

    # Future bar hits target_low (26070) cleanly before invalidation (25978)
    eval_bars_1 = c_day1 + [
        {"time": t_day1 + 300, "open": 26010, "high": 26045, "low": 26005, "close": 26040},
        {"time": t_day1 + 600, "open": 26040, "high": 26076, "low": 26035, "close": 26072},
    ]
    resolved_1 = mon.evaluate_against_candles("NIFTY_FUT", "5m", eval_bars_1)
    assert resolved_1 == 1

    # Day 2 prediction -> INVALIDATED
    t_day2 = int(datetime(2026, 12, 9, 10, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))).timestamp())
    c_day2 = [{"time": t_day2, "open": 26100, "high": 26110, "low": 26090, "close": 26095}]
    res_day2 = {
        "atr": 20.0,
        "latest_signal": None,
        "prediction": {
            "primary_direction": "SSL",
            "up_bsl_prob": 32,
            "down_ssl_prob": 68,
            "primary_prob": 68,
            "market_status": "TRENDING_DOWN",
            "test_outcome": "BSL_REJECTED_BEAR",
            "tested_zone": {"label": "EQH BSL", "zone_low": 26095, "zone_high": 26115},
            "primary_target": {"side": "SSL", "label": "EQL SSL", "zone_low": 26010, "zone_high": 26025, "anchor_price": 26018},
            "invalidation_level": 26122,
            "reasons": ["BSL Rejected"],
        },
    }
    mon.record_prediction("NIFTY_FUT", "5m", c_day2, res_day2)
    eval_bars_2 = c_day2 + [
        {"time": t_day2 + 300, "open": 26095, "high": 26126, "low": 26090, "close": 26120},
    ]
    assert mon.evaluate_against_candles("NIFTY_FUT", "5m", eval_bars_2) == 1

    report = mon.get_accuracy_report(days=30)
    assert report["overall"]["total"] == 2
    assert report["overall"]["resolved"] == 2
    assert report["overall"]["hits"] == 1
    assert report["overall"]["misses"] == 1
    assert report["overall"]["accuracy_pct"] == 50.0
    assert report["overall"]["brier_score"] is not None
    assert len(report["by_date"]) == 2
    assert report["by_date"][0]["date"] == "2026-12-09"
    assert report["by_date"][0]["misses"] == 1
    assert report["by_date"][1]["date"] == "2026-12-08"
    assert report["by_date"][1]["hits"] == 1
    assert "RANGE_ROTATION" in report["by_market_status"]
    assert "TRENDING_DOWN" in report["by_market_status"]

    # Daily snapshot JSON archived under reports/<YYYY-MM-DD>/
    snap_path = rep_dir / "2026-12-08" / "liquidity_prediction_accuracy.json"
    assert snap_path.exists()
    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    assert snap["overall"]["accuracy_pct"] == 100.0


def test_walk_forward_audit_populates_resolved_history(tmp_path):
    mon = LiquidityPredictionMonitor(db_path=tmp_path / "wf.db")
    bars = _equal_pool_series()
    # Add 22 more swinging bars so walk-forward finds & resolves predictions out-of-sample
    for k in range(14, 36):
        wave = 25900 + ((k % 6) - 2) * 35
        bars.append(_bar(k, wave, wave + 28, wave - 25, wave + (12 if k % 2 == 0 else -12)))

    audit = mon.audit_candles_history("NIFTY_FUT", "5m", bars, step=2, max_steps=10, max_horizon_bars=8)
    assert audit["logged"] >= 1
    rep = mon.get_accuracy_report(days=3650)
    assert rep["overall"]["total"] >= 1
    assert len(rep["recent_logs"]) >= 1
