from datetime import datetime, timedelta, timezone
import json

from nifty_trader.features.liquidity_prediction_monitor import LiquidityPredictionMonitor
from nifty_trader.features.liquidity_radar import load_active_calibration
from nifty_trader.features.liquidity_self_improver import LiquiditySelfImprover
from tests.test_liquidity_radar import _bar, _equal_pool_series


def test_self_improver_evaluates_optimizes_and_writes_daily_report(tmp_path):
    mon = LiquidityPredictionMonitor(db_path=tmp_path / "mon.db", reports_root=tmp_path / "reports")
    calib_path = tmp_path / "liquidity_calibration.json"
    si = LiquiditySelfImprover(monitor=mon, calib_path=calib_path, reports_root=tmp_path / "reports", target_goal_pct=80.0)

    bars = _equal_pool_series()
    # Generate 85 multi-swing bars with clear BSL & SSL rotations
    for k in range(14, 99):
        cycle = k % 12
        if cycle < 6:
            base = 25820 + cycle * 32
            bars.append(_bar(k, base - 10, base + 22, base - 15, base + 18))
        else:
            base = 25980 - (cycle - 6) * 32
            bars.append(_bar(k, base + 10, base + 15, base - 22, base - 18))

    res = si.run_self_improvement(candles=bars, symbol="NIFTY_FUT", timeframe="5m", date_ist="2026-12-09")
    assert res["status"] == "ok"
    assert res["summary"]["target_goal_pct"] == 80.0
    assert res["summary"]["date_ist"] == "2026-12-09"
    assert calib_path.exists()

    loaded = load_active_calibration(calib_path)
    assert loaded["version"] >= 1

    st = si.get_status()
    assert st["target_goal_pct"] == 80.0
    assert st["last_run_date"] == "2026-12-09"
    assert len(st["history"]) == 1

    rep_json = tmp_path / "reports" / "2026-12-09" / "liquidity_self_improvement.json"
    rep_md = tmp_path / "reports" / "2026-12-09" / "liquidity_self_improvement.md"
    assert rep_json.exists()
    assert rep_md.exists()
    parsed = json.loads(rep_json.read_text(encoding="utf-8"))
    assert parsed["summary"]["target_goal_pct"] == 80.0
