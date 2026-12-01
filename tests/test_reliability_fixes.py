from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from nifty_trader.core.paths import get_date_reports_dir, get_reports_root
from nifty_trader.simulator.contracts import ExitReason, OptionPosition
from nifty_trader.simulator.service import SimulatorBackgroundService

IST = timezone(timedelta(hours=5, minutes=30))


def test_single_canonical_reports_folder():
    root = get_reports_root()
    assert root.name == "reports"
    assert root.parent.name == "AI_Trading"
    d = get_date_reports_dir("2026-12-01", "trade_reports")
    assert d == root / "2026-12-01" / "trade_reports"


def test_real_option_ltp_and_wick_sl_protection(tmp_path: Path):
    SimulatorBackgroundService._instance = None
    svc = SimulatorBackgroundService(root_dir=tmp_path)
    svc.db_path = tmp_path / "sim_test.db"
    svc.data_dir = tmp_path
    svc._init_db()

    entry_dt = datetime(2026, 11, 30, 13, 19, 45, tzinfo=IST)
    pos = OptionPosition(
        trade_id="oc_test_sl_1",
        symbol="NIFTY 50",
        option_type="CE",
        strike=25900,
        qty=65,
        lots=1,
        entry_time=entry_dt.strftime("%Y-%m-%d %H:%M:%S IST"),
        entry_spot=25831.15,  # Intentionally stale spot to prove delta bug is eliminated
        entry_premium=291.05,
        current_premium=291.05,
        sl_price=271.05,
        target_price=351.05,
        highest_premium=291.05,
        trailing_sl=True,
        trail_step=15.0,
        expiry="2026-12-08",
        security_id="42758",
    )
    svc.active_position = pos
    svc._save_active_pos(pos)

    fake_ocs = MagicMock()
    # Live spot jumped +127 pts from stale entry_spot, but real option LTP is 289.55 (NOT 350+)
    fake_ocs.get_option_strike_snapshot.return_value = {
        "ltp": 289.55,
        "security_id": "42758",
        "spot_price": 25958.60,
    }
    # No post-entry 5M candles yet -> should stay OPEN despite huge spot diff
    fake_ocs.fetch_option_intraday_candles.return_value = []

    with patch("nifty_trader.market_data.option_chain_service.get_option_chain_service", return_value=fake_ocs):
        res1 = svc.update_active_position_with_spot("NIFTY 50", 25958.60)
        assert res1 is None
        assert svc.active_position is not None
        assert svc.active_position.current_premium == 289.55

        # Now simulate a subsequent 14:20 5M option candle wick down to 270.00 (LTP bounced to 281.00)
        svc._last_opt_wick_check = 0.0
        fake_ocs.get_option_strike_snapshot.return_value = {
            "ltp": 281.00,
            "security_id": "42758",
            "spot_price": 25925.00,
        }
        post_bar_ts = int(datetime(2026, 11, 30, 14, 20, 0, tzinfo=IST).timestamp())
        fake_ocs.fetch_option_intraday_candles.return_value = [
            {"time": post_bar_ts, "open": 300.5, "high": 301.35, "low": 270.00, "close": 281.00, "volume": 10000}
        ]
        res2 = svc.update_active_position_with_spot("NIFTY 50", 25925.00)
        assert res2 is not None
        assert res2.exit_reason == ExitReason.STOP_LOSS
        assert res2.exit_premium == 270.55  # 271.05 SL minus 0.50 slippage
        assert svc.active_position is None

        # Calling again must NOT double-exit
        res3 = svc.update_active_position_with_spot("NIFTY 50", 25925.00)
        assert res3 is None

    SimulatorBackgroundService._instance = None
