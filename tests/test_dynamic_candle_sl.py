"""Unit tests for dynamic 5-minute candle-close stop loss (CE: candle low, PE: candle high)."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from nifty_trader.simulator.contracts import ExitReason, OptionPosition
from nifty_trader.simulator.service import SimulatorBackgroundService

IST = timezone(timedelta(hours=5, minutes=30))


def _make_service(tmp_path):
    svc = SimulatorBackgroundService.__new__(SimulatorBackgroundService)
    svc.root_dir = tmp_path
    svc.db_path = tmp_path / "sim_test.db"
    svc.log_path = tmp_path / "sim.log"
    svc.report_path = tmp_path / "report.md"
    svc.active_position = None
    svc.trade_history = []
    svc.recent_trades = []
    svc.last_chart_verdict = ""
    svc.lot_size = 65
    svc.lots = 1
    svc.active_rule = type("Rule", (), {"name": "TEST_RULE"})()
    svc.total_realized_pnl = 0.0
    svc.total_charges = 0.0
    svc.capital = 100000.0
    svc.current_capital = 100000.0
    svc.starting_capital = 100000.0
    svc.peak_capital = 100000.0
    svc.total_trades = 0
    svc.winning_trades = 0
    svc.losing_trades = 0
    svc.reports_dir = tmp_path / "reports"
    svc.reports_dir.mkdir(exist_ok=True)
    svc._init_db()
    return svc


def _make_position(option_type: str, entry_dt: datetime) -> OptionPosition:
    return OptionPosition(
        trade_id=f"test_{option_type.lower()}",
        symbol="NIFTY 50",
        option_type=option_type,
        strike=24500 if option_type == "CE" else 24600,
        qty=65,
        lots=1,
        entry_time=entry_dt.strftime("%Y-%m-%d %H:%M:%S IST"),
        entry_spot=24550.0,
        entry_premium=150.0,
        current_premium=150.0,
        sl_price=130.0,
        target_price=210.0,
        highest_premium=150.0,
        trailing_sl=True,
        trail_step=20.0,
        candle_sl_enabled=True,
    )


def test_ce_dynamic_candle_sl_sets_low_and_trails_up_only(tmp_path):
    svc = _make_service(tmp_path)
    # Enter at 10:05:05 -> reference SL uses the 10:00-10:05 closed candle immediately
    entry_dt = datetime(2026, 12, 21, 10, 5, 5, tzinfo=IST)
    pos = _make_position("CE", entry_dt)
    svc.active_position = pos
    svc._save_active_pos(pos)

    bar_1000 = {"time": int(datetime(2026, 12, 21, 10, 0, 0, tzinfo=IST).timestamp()), "open": 24500, "high": 24560, "low": 24490, "close": 24550}
    bar_1005 = {"time": int(datetime(2026, 12, 21, 10, 5, 0, tzinfo=IST).timestamp()), "open": 24550, "high": 24590, "low": 24530, "close": 24580}

    # Immediately at 10:05:05 -> bar_1005 is still open; SL is set to LOW of bar_1000 (24490)
    updated, _ = svc.update_dynamic_candle_sl([bar_1000, bar_1005], now_ts=entry_dt.timestamp())
    assert updated
    assert pos.candle_sl_level == 24490.0
    assert pos.candle_sl_source == "5M_CANDLE_LOW"

    # After 10:10 close -> bar_1005 closes with higher low (24530) -> SL trails UP to 24530
    t_after_1 = int(datetime(2026, 12, 21, 10, 10, 5, tzinfo=IST).timestamp())
    updated, _ = svc.update_dynamic_candle_sl([bar_1000, bar_1005], now_ts=t_after_1)
    assert updated
    assert pos.candle_sl_level == 24530.0
    assert pos.candle_sl_source == "5M_CANDLE_LOW"

    # Next bar has HIGHER low (24560) -> SL trails UP to 24560
    bar_1010 = {"time": int(datetime(2026, 12, 21, 10, 10, 0, tzinfo=IST).timestamp()), "open": 24580, "high": 24610, "low": 24560, "close": 24600}
    t_after_2 = int(datetime(2026, 12, 21, 10, 15, 5, tzinfo=IST).timestamp())
    updated, _ = svc.update_dynamic_candle_sl([bar_1000, bar_1005, bar_1010], now_ts=t_after_2)
    assert updated
    assert pos.candle_sl_level == 24560.0

    # Next bar has LOWER low (24540) -> SL must NOT loosen, holds at 24560
    bar_1015 = {"time": int(datetime(2026, 12, 21, 10, 15, 0, tzinfo=IST).timestamp()), "open": 24600, "high": 24605, "low": 24540, "close": 24570}
    t_after_3 = int(datetime(2026, 12, 21, 10, 20, 5, tzinfo=IST).timestamp())
    updated, msg = svc.update_dynamic_candle_sl([bar_1000, bar_1005, bar_1010, bar_1015], now_ts=t_after_3)
    assert not updated
    assert pos.candle_sl_level == 24560.0
    assert "sl_held" in msg


def test_pe_dynamic_candle_sl_sets_high_and_trails_down_only(tmp_path):
    svc = _make_service(tmp_path)
    # Enter at 10:05:05 -> reference SL uses the 10:00-10:05 closed candle immediately
    entry_dt = datetime(2026, 12, 21, 10, 5, 5, tzinfo=IST)
    pos = _make_position("PE", entry_dt)
    svc.active_position = pos
    svc._save_active_pos(pos)

    bar_1000 = {"time": int(datetime(2026, 12, 21, 10, 0, 0, tzinfo=IST).timestamp()), "open": 24580, "high": 24595, "low": 24540, "close": 24550}
    bar_1005 = {"time": int(datetime(2026, 12, 21, 10, 5, 0, tzinfo=IST).timestamp()), "open": 24550, "high": 24575, "low": 24510, "close": 24520}

    # Immediately at 10:05:05 -> SL is set to HIGH of bar_1000 (24595)
    updated, _ = svc.update_dynamic_candle_sl([bar_1000, bar_1005], now_ts=entry_dt.timestamp())
    assert updated
    assert pos.candle_sl_level == 24595.0
    assert pos.candle_sl_source == "5M_CANDLE_HIGH"

    # After 10:10 close -> bar_1005 closes with lower high (24575) -> SL trails DOWN to 24575
    t_after_1 = int(datetime(2026, 12, 21, 10, 10, 5, tzinfo=IST).timestamp())
    updated, _ = svc.update_dynamic_candle_sl([bar_1000, bar_1005], now_ts=t_after_1)
    assert updated
    assert pos.candle_sl_level == 24575.0
    assert pos.candle_sl_source == "5M_CANDLE_HIGH"

    # Next bar has LOWER high (24545) -> SL trails DOWN to 24545
    bar_1010 = {"time": int(datetime(2026, 12, 21, 10, 10, 0, tzinfo=IST).timestamp()), "open": 24520, "high": 24545, "low": 24490, "close": 24500}
    t_after_2 = int(datetime(2026, 12, 21, 10, 15, 5, tzinfo=IST).timestamp())
    updated, _ = svc.update_dynamic_candle_sl([bar_1000, bar_1005, bar_1010], now_ts=t_after_2)
    assert updated
    assert pos.candle_sl_level == 24545.0

    # Next bar has HIGHER high (24565) -> SL must NOT loosen, holds at 24545
    bar_1015 = {"time": int(datetime(2026, 12, 21, 10, 15, 0, tzinfo=IST).timestamp()), "open": 24500, "high": 24565, "low": 24495, "close": 24530}
    t_after_3 = int(datetime(2026, 12, 21, 10, 20, 5, tzinfo=IST).timestamp())
    updated, _ = svc.update_dynamic_candle_sl([bar_1000, bar_1005, bar_1010, bar_1015], now_ts=t_after_3)
    assert not updated
    assert pos.candle_sl_level == 24545.0


def test_update_active_position_triggers_exit_on_candle_sl_breach(tmp_path):
    svc = _make_service(tmp_path)
    entry_dt = datetime(2026, 12, 21, 10, 5, 5, tzinfo=IST)
    pos = _make_position("CE", entry_dt)
    pos.candle_sl_level = 24530.0
    pos.candle_sl_source = "5M_CANDLE_LOW"
    svc.active_position = pos
    svc._save_active_pos(pos)

    with patch("nifty_trader.market_data.option_chain_service.get_option_chain_service") as mock_ocs:
        mock_ocs.return_value.get_option_strike_snapshot.return_value = {"ltp": 145.0, "spot_price": 24525.0}
        mock_ocs.return_value.fetch_option_intraday_candles.return_value = []
        res = svc.update_active_position_with_spot("NIFTY 50", 24525.0, futures_price=24528.0)

    assert res is not None
    assert res.exit_reason == ExitReason.TRAILING_SL
    assert svc.active_position is None
