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


def test_trade_report_pdf_generation_entry_and_exit(tmp_path: Path):
    import sys
    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)

    from autonomous_price_action_trader import HermesTraderV2
    from nifty_trader.simulator.contracts import TradeResult

    trader = HermesTraderV2.__new__(HermesTraderV2)
    trader.symbol = "NIFTY 50"
    trader.futures_symbol = "NIFTY_FUT"
    trader.lots = 1
    trader.sl = 20.0
    trader.tgt = 60.0
    trader.tele = MagicMock(is_configured=False)
    trader.ocs = MagicMock()
    candle = {"time": 1796183520, "open": 25780.0, "high": 25790.0, "low": 25770.0, "close": 25775.0, "volume": 1000}
    trader.ocs.fetch_option_intraday_candles.return_value = [candle]

    decision = {
        "strike": 25750,
        "option_type": "PE",
        "expiry": "2026-12-15",
        "security_id": "12345",
        "futures_price": 25784.9,
        "spot": 25679.55,
        "premium": 312.80,
        "poc": 26080.28,
        "delta": -0.512,
        "moneyness": "ITM",
        "risk_reward": "1:7.0",
        "setup_type": "WALL_REVERSAL_FADE",
        "sl_points": 15.0,
        "tgt_points": 105.0,
        "entry_time_ist": "2026-12-02 09:22:19 IST",
    }
    analysis = {
        "bias": {"timeframes": {"1H": {"bias": "NEUTRAL"}, "15M": {"bias": "BEARISH"}}},
        "news": {},
        "sr": {"basis": 105.35, "pp": 26074.97, "s1": 25957.14, "r1": 26183.94, "pcr": 0.79, "max_ce_strike": 25700, "max_pe_strike": 25700, "max_pain": 25750, "sentiment": "BEARISH"},
        "m5": {"pattern": "STRONG_BEAR_CANDLE", "vol_ratio": 1.84, "rsi": 12.85, "ema9": 25976.08, "ema20": 26020.18, "ema_cross": "BELOW"},
        "vol_profile": {"poc": 26080.28, "val": 25994.46, "vah": 26119.29},
        "contributors": {"advances": 6, "declines": 19, "top_gainers": ["KOTAKBANK"]},
        "nifty_bn": {"alignment": "DIVERGENT"},
    }
    exec_res = {"sl_price": 297.80, "target_price": 417.80, "lots": 1, "qty": 65}

    def fake_dir(date_str: str, category: str = "trade_reports") -> Path:
        p = tmp_path / date_str / category
        p.mkdir(parents=True, exist_ok=True)
        return p

    with patch("autonomous_price_action_trader.get_date_reports_dir", side_effect=fake_dir), \
         patch("autonomous_price_action_trader.fetch_candles", return_value=[candle]):
        trader._generate_report("oc_test_1", decision, analysis, exec_res)
        exit_res = TradeResult(
            trade_id="oc_test_1",
            symbol="NIFTY 50",
            option_type="PE",
            strike=25750,
            lots=1,
            qty=65,
            entry_time="2026-12-02 09:22:19 IST",
            exit_time="2026-12-02 09:24:42 IST",
            entry_spot=25684.10,
            exit_spot=25702.30,
            entry_premium=312.80,
            exit_premium=297.30,
            exit_reason=ExitReason.STOP_LOSS,
            gross_pnl=-1007.50,
            brokerage=40.0,
            taxes=50.81,
            total_charges=90.81,
            net_pnl=-1098.31,
            pnl_pct=-4.96,
            duration_minutes=2,
            rule_name="Level_Strategy",
        )
        trader._generate_report("oc_test_1", decision, analysis, exec_res, exit_res=exit_res)

    pdf = tmp_path / "2026-12-02" / "trade_reports" / "TRADE_NIFTY50_25750PE_20261202_0922_oc_test_1.pdf"
    assert pdf.exists()
    assert pdf.stat().st_size > 1000


def test_trade_report_survives_chart_api_failures_and_none_fields(tmp_path: Path):
    import sys
    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)

    from autonomous_price_action_trader import HermesTraderV2

    trader = HermesTraderV2.__new__(HermesTraderV2)
    trader.symbol = "NIFTY 50"
    trader.futures_symbol = "NIFTY_FUT"
    trader.lots = 1
    trader.sl = 20.0
    trader.tgt = 60.0
    trader.tele = MagicMock(is_configured=False)
    trader.ocs = MagicMock()
    trader.ocs.fetch_option_intraday_candles.side_effect = RuntimeError("Dhan 429")

    decision = {
        "strike": 25600,
        "option_type": "PE",
        "expiry": "2026-12-15",
        "spot": None,
        "premium": 292.50,
        "poc": None,
        "delta": None,
        "entry_time_ist": "2026-12-02 10:46:32 IST",
    }
    analysis = {
        "sr": {"basis": None, "pp": None, "s1": None, "r1": None, "pcr": None},
        "m5": {"ema9": None, "ema20": None},
        "vol_profile": {"val": None, "vah": None},
        "contributors": {"top_gainers": None},
    }
    exec_res = {"sl_price": 272.50, "target_price": 352.50}

    def fake_dir(date_str: str, category: str = "trade_reports") -> Path:
        p = tmp_path / date_str / category
        p.mkdir(parents=True, exist_ok=True)
        return p

    with patch("autonomous_price_action_trader.get_date_reports_dir", side_effect=fake_dir), \
         patch("autonomous_price_action_trader.fetch_candles", side_effect=RuntimeError("Timeout")):
        trader._generate_report("oc_test_resilient", decision, analysis, exec_res)

    pdf = tmp_path / "2026-12-02" / "trade_reports" / "TRADE_NIFTY50_25600PE_20261202_1046_oc_test_resilient.pdf"
    assert pdf.exists()
    assert pdf.stat().st_size > 1000
