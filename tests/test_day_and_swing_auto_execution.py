from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from unittest.mock import MagicMock, patch

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT_DIR / "scripts"
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from nifty_trader.market_data.option_chain_service import NSEOptionChainService
from nifty_trader.swing.reaction_zone_service import ReactionZoneService
from nifty_trader.swing.swing_agent import HermesSwingAgent

IST = timezone(timedelta(hours=5, minutes=30))
MOCK_EXPIRIES = ["2026-12-03", "2026-12-10", "2026-12-17", "2026-12-24", "2026-12-31"]


def _make_chain(expiry: str, spot: float = 25610.0):
    return {
        "symbol": "NIFTY",
        "spot_price": spot,
        "expiry": expiry,
        "expiry_dates": MOCK_EXPIRIES[:4],
        "pcr": 1.12,
        "max_call_oi_strike": 25800,
        "max_put_oi_strike": 25500,
        "total_call_oi": 1000000,
        "total_put_oi": 1120000,
        "strikes": [
            {"strike": 25550, "ce": {"ltp": 240.0, "oi": 50000}, "pe": {"ltp": 95.0, "oi": 80000}},
            {"strike": 25600, "ce": {"ltp": 195.0, "oi": 70000}, "pe": {"ltp": 125.0, "oi": 90000}},
            {"strike": 25650, "ce": {"ltp": 155.0, "oi": 90000}, "pe": {"ltp": 165.0, "oi": 60000}},
        ],
    }


def test_expiry_resolution_and_itm_contract_selection(tmp_path: Path):
    ocs = NSEOptionChainService(root_dir=tmp_path)

    with patch.object(ocs, "fetch_dhan_expiry_list", return_value=MOCK_EXPIRIES), \
         patch.object(ocs, "get_option_chain", side_effect=lambda sym, expiry=None, **kw: _make_chain(expiry or MOCK_EXPIRIES[0])):

        # Day trade -> strictly Next Weekly Expiry (2026-12-10, skipping 2026-12-03)
        assert ocs.resolve_next_weekly_expiry("NIFTY") == "2026-12-10"

        # Swing trade -> strictly Monthly Expiry (2026-12-31, last expiry of month)
        assert ocs.resolve_monthly_expiry("NIFTY") == "2026-12-31"

        # Day trade ITM CE & PE on Next Weekly Expiry
        day_ce = ocs.select_itm_contract("NIFTY", 25610.0, "BULLISH", expiry_type="NEXT_WEEKLY")
        assert day_ce["strike"] == 25550  # 1-strike ITM CE (< spot)
        assert day_ce["option_type"] == "CE"
        assert day_ce["moneyness"] == "ITM"
        assert day_ce["expiry"] == "2026-12-10"
        assert day_ce["premium"] == 240.0

        day_pe = ocs.select_itm_contract("NIFTY", 25610.0, "BEARISH", expiry_type="NEXT_WEEKLY")
        assert day_pe["strike"] == 25650  # 1-strike ITM PE (> spot)
        assert day_pe["option_type"] == "PE"
        assert day_pe["moneyness"] == "ITM"
        assert day_pe["expiry"] == "2026-12-10"
        assert day_pe["premium"] == 165.0

        # Swing trade ITM CE & PE on Monthly Expiry
        swing_ce = ocs.select_itm_contract("NIFTY", 25610.0, "BULLISH", expiry_type="MONTHLY")
        assert swing_ce["strike"] == 25550
        assert swing_ce["option_type"] == "CE"
        assert swing_ce["moneyness"] == "ITM"
        assert swing_ce["expiry"] == "2026-12-31"

        swing_pe = ocs.select_itm_contract("NIFTY", 25610.0, "BEARISH", expiry_type="MONTHLY")
        assert swing_pe["strike"] == 25650
        assert swing_pe["option_type"] == "PE"
        assert swing_pe["moneyness"] == "ITM"
        assert swing_pe["expiry"] == "2026-12-31"


def test_day_trader_targets_next_weekly_expiry():
    from autonomous_price_action_trader import HermesTraderV2

    trader = HermesTraderV2.__new__(HermesTraderV2)
    trader.symbol = "NIFTY"
    ocs = MagicMock()
    ocs.resolve_next_weekly_expiry.return_value = "2026-12-10"
    ocs.get_next_expiries_from_nse.return_value = {
        "chains": [
            _make_chain("2026-12-03"),
            _make_chain("2026-12-10"),
        ]
    }
    trader.ocs = ocs

    expiry, strikes = trader._get_target_expiry_and_chain()
    assert expiry == "2026-12-10"
    assert len(strikes) == 3


def test_swing_agent_auto_executes_monthly_itm_and_monitors_exit(tmp_path: Path):
    (tmp_path / "nifty_trader").mkdir(parents=True, exist_ok=True)
    agent = HermesSwingAgent(root_dir=tmp_path, scan_interval_seconds=60)
    agent.clear_active_trades()

    rz = ReactionZoneService(root_dir=tmp_path)
    ocs = NSEOptionChainService(root_dir=tmp_path)

    triggered_setup = [{
        "setup_id": "SWING_SETUP_01",
        "symbol": "NIFTY",
        "name": "Setup 1: Liquidity Sweep & FII Squeeze",
        "direction": "BULLISH",
        "entry_level": 25510.0,
        "stop_loss_pts": 50.0,
        "stop_loss_price": 25460.0,
        "target_pts": 300.0,
        "target_price": 25810.0,
        "strike": 25450,
        "option_type": "CE",
        "moneyness": "ITM",
        "expiry": "2026-12-31",
        "monthly_expiry": "2026-12-31",
        "premium": 310.0,
        "lot_size": 65,
        "lots": 1,
        "recommended_contract": "NIFTY 31-DEC-2026 25450 CE (1-Strike ITM Monthly)",
        "status": "TRIGGERED",
        "why_selected": "Test triggered setup",
    }]

    mock_macro = MagicMock()
    mock_macro.get_macro_radar_telemetry.return_value = {"global_verdict": "GLOBAL_RISK_ON"}
    mock_rep = MagicMock()
    mock_rep.generate_executed_swing_trade_pdf.return_value = {"pdf_path": str(tmp_path / "test.pdf"), "pdf_name": "test.pdf"}

    with patch.object(HermesSwingAgent, "is_nse_market_open", return_value=True), \
         patch("nifty_trader.swing.macro_service.get_macro_radar_service", return_value=mock_macro), \
         patch("nifty_trader.swing.reaction_zone_service.get_reaction_zone_service", return_value=rz), \
         patch("nifty_trader.swing.swing_report_service.get_swing_report_service", return_value=mock_rep), \
         patch("nifty_trader.market_data.option_chain_service.get_option_chain_service", return_value=ocs), \
         patch.object(ocs, "fetch_dhan_expiry_list", return_value=MOCK_EXPIRIES), \
         patch.object(ocs, "get_option_chain", return_value=_make_chain("2026-12-31", 25510.0)), \
         patch.object(rz, "get_multi_timeframe_state", return_value={"spot": 25510.0}), \
         patch.object(rz, "scan_reaction_zones", return_value={"spot": 25510.0}), \
         patch.object(rz, "get_active_swing_setups", return_value=triggered_setup), \
         patch("nifty_trader.swing.swing_agent._play_swing_beep"):

        scan1 = agent.run_swing_scan(auto_execute=True)
        assert len(scan1["executed_trades"]) == 1
        tr = scan1["executed_trades"][0]
        assert tr["moneyness"] == "ITM"
        assert tr["expiry"] == "2026-12-31"
        assert tr["expiry_type"] == "MONTHLY"
        assert tr["strike"] == 25450
        assert tr["option_type"] == "CE"
        assert len(agent.active_swing_trades) == 1

        # Second scan at same level must NOT duplicate open trade
        scan2 = agent.run_swing_scan(auto_execute=True)
        assert len(scan2["executed_trades"]) == 0
        assert len(agent.active_swing_trades) == 1

        # Spot reaches +300 target -> auto-close swing trade
        with patch.object(rz, "scan_reaction_zones", return_value={"spot": 25815.0}):
            scan3 = agent.run_swing_scan(auto_execute=False)
            assert len(scan3["closed_trades"]) == 1
            assert scan3["closed_trades"][0]["exit_reason"] == "TARGET_HIT (+300 pts)"
            assert len(agent.active_swing_trades) == 0
            assert len(agent.closed_swing_trades) == 1


def test_pillar2_option1_poc_and_wall_clearance():
    from autonomous_price_action_trader import HermesTraderV2

    trader = HermesTraderV2.__new__(HermesTraderV2)
    trader.symbol = "NIFTY"
    trader.futures_symbol = "NIFTY_FUT"
    trader.sl = 20.0
    trader.tgt = 60.0

    # Bullish PASS: Futures >= POC and Call Wall is > 25 pts away
    ok, msg = trader._check_pillar2_location("BULLISH", fut_px=25975.0, spot=25940.0, poc=25930.0, call_wall=26100.0, put_floor=25800.0)
    assert ok is True
    assert "POC" in msg and "Call Wall 26100" in msg

    # Bullish BLOCKED: Spot is within 25 pts below Call Wall
    ok_blocked, _ = trader._check_pillar2_location("BULLISH", fut_px=26015.0, spot=25982.0, poc=25930.0, call_wall=26000.0, put_floor=25800.0)
    assert ok_blocked is False

    # Bullish BLOCKED: Futures below POC
    ok_below_poc, _ = trader._check_pillar2_location("BULLISH", fut_px=25920.0, spot=25890.0, poc=25930.0, call_wall=26100.0, put_floor=25800.0)
    assert ok_below_poc is False

    # Bearish PASS: Futures <= POC and Put Floor is > 25 pts away
    ok_bear, msg_bear = trader._check_pillar2_location("BEARISH", fut_px=25915.0, spot=25885.0, poc=25950.0, call_wall=26100.0, put_floor=25800.0)
    assert ok_bear is True
    assert "POC" in msg_bear and "Put Floor 25800" in msg_bear

    # Bearish BLOCKED: Spot is within 25 pts above Put Floor
    ok_bear_blocked, _ = trader._check_pillar2_location("BEARISH", fut_px=25845.0, spot=25815.0, poc=25950.0, call_wall=26100.0, put_floor=25800.0)
    assert ok_bear_blocked is False

    # BANKNIFTY uses 75-pt wall clearance
    trader.symbol = "BANKNIFTY"
    ok_bn_blocked, _ = trader._check_pillar2_location("BULLISH", fut_px=53000.0, spot=52940.0, poc=52800.0, call_wall=53000.0, put_floor=52500.0)
    assert ok_bn_blocked is False
    ok_bn_pass, _ = trader._check_pillar2_location("BULLISH", fut_px=52900.0, spot=52850.0, poc=52800.0, call_wall=53000.0, put_floor=52500.0)
    assert ok_bn_pass is True


def test_pillar1_simplified_direction_rules():
    from autonomous_price_action_trader import HermesTraderV2

    trader = HermesTraderV2.__new__(HermesTraderV2)
    trader.symbol = "NIFTY"

    bull_contrib = {"advances": 32, "declines": 18, "n50_pts": 65.0}
    bear_contrib = {"advances": 15, "declines": 35, "n50_pts": -70.0}

    # Bullish PASS cases: (BULLISH, BULLISH), (NEUTRAL, BULLISH), (BULLISH, NEUTRAL)
    for h1, m15 in [("BULLISH", "BULLISH"), ("NEUTRAL", "BULLISH"), ("BULLISH", "NEUTRAL")]:
        ok, _ = trader._check_pillar1_direction("BULLISH", h1, m15, pcr=1.15, news="MIXED", contrib=bull_contrib, nbn={"alignment": "BOTH_BULLISH"})
        assert ok is True

    # Bullish PASS even when sister index is UNKNOWN (dashboard offline fallback)
    ok_unk, _ = trader._check_pillar1_direction("BULLISH", "BULLISH", "BULLISH", pcr=1.15, news="MIXED", contrib=bull_contrib, nbn={"alignment": "UNKNOWN"})
    assert ok_unk is True

    # Bullish BLOCKED: 1H BEARISH, both NEUTRAL, or BOTH_BEARISH sister index, or weak breadth
    assert trader._check_pillar1_direction("BULLISH", "BEARISH", "BULLISH", pcr=1.20, news="BULLISH", contrib=bull_contrib, nbn={"alignment": "BOTH_BULLISH"})[0] is False
    assert trader._check_pillar1_direction("BULLISH", "NEUTRAL", "NEUTRAL", pcr=1.20, news="BULLISH", contrib=bull_contrib, nbn={"alignment": "BOTH_BULLISH"})[0] is False
    assert trader._check_pillar1_direction("BULLISH", "BULLISH", "BULLISH", pcr=1.20, news="BULLISH", contrib=bull_contrib, nbn={"alignment": "BOTH_BEARISH"})[0] is False
    assert trader._check_pillar1_direction("BULLISH", "BULLISH", "BULLISH", pcr=1.20, news="BULLISH", contrib=bear_contrib, nbn={"alignment": "BOTH_BULLISH"})[0] is False

    # Bearish PASS & BLOCKED
    for h1, m15 in [("BEARISH", "BEARISH"), ("NEUTRAL", "BEARISH"), ("BEARISH", "NEUTRAL")]:
        ok_b, _ = trader._check_pillar1_direction("BEARISH", h1, m15, pcr=0.82, news="MIXED", contrib=bear_contrib, nbn={"alignment": "BOTH_BEARISH"})
        assert ok_b is True

    assert trader._check_pillar1_direction("BEARISH", "BULLISH", "BEARISH", pcr=0.80, news="BEARISH", contrib=bear_contrib, nbn={"alignment": "BOTH_BEARISH"})[0] is False
    assert trader._check_pillar1_direction("BEARISH", "BEARISH", "BEARISH", pcr=0.80, news="BEARISH", contrib=bear_contrib, nbn={"alignment": "BOTH_BULLISH"})[0] is False
