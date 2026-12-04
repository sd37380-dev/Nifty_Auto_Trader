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
         patch.object(ocs, "get_option_chain", side_effect=lambda sym, expiry=None, **kw: _make_chain(expiry or MOCK_EXPIRIES[0])), \
         patch("nifty_trader.market_data.option_chain_service.datetime") as mock_dt:
        mock_dt.now.return_value = datetime(2026, 12, 3, 10, 0, tzinfo=IST)
        mock_dt.strptime.side_effect = datetime.strptime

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


def test_swing_agent_disabled_by_default(tmp_path: Path):
    (tmp_path / "nifty_trader").mkdir(parents=True, exist_ok=True)
    agent = HermesSwingAgent(root_dir=tmp_path, scan_interval_seconds=60)
    assert agent.enabled is False
    agent.start()
    assert agent.is_running is False
    scan = agent.run_swing_scan(auto_execute=True)
    assert scan["status"] == "disabled"
    assert scan["executed_trades"] == []
    with pytest.raises(RuntimeError):
        agent.execute_swing_paper_trade(bypass_market_hours=True)


def test_day_trader_disables_wall_reversal_strategy():
    from autonomous_price_action_trader import HermesTraderV2

    trader = HermesTraderV2(symbol="NIFTY")
    assert trader.enable_reversal is False
    # Conditions that would have triggered BEARISH WALL_REVERSAL_FADE (at Call Wall 25700, 1H NEUTRAL)
    analysis = {
        "sr": {
            "spot": 25690.0,
            "futures_price": 25780.0,
            "basis": 90.0,
            "max_ce_strike": 25700,
            "max_pe_strike": 25500,
            "pcr": 0.79,
        },
        "vol_profile": {"poc": 26080.0},
        "m5": {
            "valid": True,
            "pattern": "STRONG_BEAR_CANDLE",
            "rsi": 35.0,
            "ema_cross": "BELOW",
            "vol_ratio": 1.8,
        },
        "bias": {"overall_bias": "NEUTRAL", "timeframes": {"1H": {"bias": "NEUTRAL"}, "15M": {"bias": "NEUTRAL"}}},
        "news": {"sentiment": "MIXED"},
        "contributors": {"advances": 10, "declines": 15, "n50_pts": -20.0},
        "nifty_bn": {"alignment": "DIVERGENT"},
    }
    # Wall reversal must NOT fire; 1H/15M NEUTRAL also blocks trend continuation -> None
    assert trader.decide_trade(analysis) is None


def test_swing_agent_auto_executes_monthly_itm_and_monitors_exit(tmp_path: Path):
    (tmp_path / "nifty_trader").mkdir(parents=True, exist_ok=True)
    agent = HermesSwingAgent(root_dir=tmp_path, scan_interval_seconds=60, enabled=True)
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


def test_pillar1_pdh_pdl_bias_rules():
    from autonomous_price_action_trader import HermesTraderV2, assess_pdh_pdl_bias

    pdh, pdl = 26000.0, 25800.0
    t0 = int(datetime(2026, 12, 2, 9, 15, tzinfo=IST).timestamp())

    def make_bars(ohlc_list):
        return [
            {"time": t0 + i * 300, "open": o, "high": h, "low": l, "close": c, "volume": 1000}
            for i, (o, h, l, c) in enumerate(ohlc_list)
        ]

    # 1a. Open > PDH and stays above PDH for 15m -> BULLISH
    bars_1a = make_bars([(26020, 26035, 26005, 26030), (26030, 26040, 26015, 26035), (26035, 26050, 26020, 26045)])
    assert assess_pdh_pdl_bias(pdh, pdl, bars_1a, now_ts=t0 + 900)["bias"] == "BULLISH"

    # 1b. Open > PDH, dips <= 20 pts below PDH (25985) and goes back above PDH in 15m -> BULLISH
    bars_1b = make_bars([(26015, 26020, 25985, 25995), (25995, 26010, 25988, 26005), (26005, 26025, 26000, 26018)])
    assert assess_pdh_pdl_bias(pdh, pdl, bars_1b, now_ts=t0 + 900)["bias"] == "BULLISH"

    # 1c. Open > PDH, breaks PDH > 20 pts (25970) -> WAIT_1H before 1H, then 1H candle decides
    bars_1c_wait = make_bars([(26015, 26020, 25970, 25975), (25975, 25985, 25965, 25972), (25972, 25980, 25960, 25968)])
    assert assess_pdh_pdl_bias(pdh, pdl, bars_1c_wait, now_ts=t0 + 900)["bias"] == "WAIT_1H"
    bars_1c_1h_red = make_bars([(26015, 26020, 25970, 25975)] + [(25975, 25980, 25950, 25955)] * 11)
    assert assess_pdh_pdl_bias(pdh, pdl, bars_1c_1h_red, now_ts=t0 + 3600)["bias"] == "BEARISH"

    # 1d. Opposite: Open < PDL, bounces <= 20 pts above PDL (25815) and returns below PDL in 15m -> BEARISH
    bars_1d = make_bars([(25785, 25815, 25780, 25805), (25805, 25812, 25790, 25792), (25792, 25798, 25770, 25775)])
    assert assess_pdh_pdl_bias(pdh, pdl, bars_1d, now_ts=t0 + 900)["bias"] == "BEARISH"

    # 2a. Open near PDL and does not break PDL in 15m -> BULLISH
    bars_2a = make_bars([(25825, 25840, 25810, 25835), (25835, 25850, 25825, 25845), (25845, 25860, 25835, 25855)])
    assert assess_pdh_pdl_bias(pdh, pdl, bars_2a, now_ts=t0 + 900)["bias"] == "BULLISH"

    # 2b. Opposite: Open near PDH and does not break PDH in 15m -> BEARISH
    bars_2b = make_bars([(25975, 25995, 25960, 25970), (25970, 25985, 25955, 25960), (25960, 25970, 25940, 25945)])
    assert assess_pdh_pdl_bias(pdh, pdl, bars_2b, now_ts=t0 + 900)["bias"] == "BEARISH"

    # 3a. Open below PDH and breaks PDH before/within 1H -> BULLISH
    bars_3a = make_bars([(25920, 25960, 25915, 25955), (25955, 26015, 25950, 26012)])
    assert assess_pdh_pdl_bias(pdh, pdl, bars_3a, now_ts=t0 + 600)["bias"] == "BULLISH"

    # 3b. Opposite: Open above PDL and breaks PDL before/within 1H -> BEARISH
    bars_3b = make_bars([(25880, 25890, 25830, 25835), (25835, 25840, 25785, 25790)])
    assert assess_pdh_pdl_bias(pdh, pdl, bars_3b, now_ts=t0 + 600)["bias"] == "BEARISH"

    # Integration with _check_pillar1_direction Condition 1
    trader = HermesTraderV2.__new__(HermesTraderV2)
    trader.symbol = "NIFTY"
    bull_contrib = {"advances": 30, "declines": 20, "n50_pts": 50.0}
    bear_contrib = {"advances": 15, "declines": 35, "n50_pts": -60.0}

    # Condition 1: PDH/PDL OR 1H/15M
    assert trader._check_pillar1_direction(
        "BULLISH", "NEUTRAL", "NEUTRAL", pcr=1.10, news="MIXED",
        contrib=bull_contrib, nbn={"alignment": "BOTH_BULLISH"},
        pdh_pdl={"bias": "BULLISH", "rule": "RULE_1_ABOVE_PDH", "reason": "ok"},
    )[0] is True
    assert trader._check_pillar1_direction(
        "BULLISH", "NEUTRAL", "NEUTRAL", pcr=1.10, news="MIXED",
        contrib=bull_contrib, nbn={"alignment": "BOTH_BULLISH"},
        pdh_pdl={"bias": "WAIT_1H", "rule": "RULE_1_WAIT_1H", "reason": "wait"},
    )[0] is False
    assert trader._check_pillar1_direction(
        "BULLISH", "BULLISH", "BULLISH", pcr=1.10, news="MIXED",
        contrib=bull_contrib, nbn={"alignment": "BOTH_BULLISH"},
        pdh_pdl={"bias": "WAIT_1H", "rule": "RULE_1_WAIT_1H", "reason": "wait"},
    )[0] is True
    assert trader._check_pillar1_direction(
        "BEARISH", "NEUTRAL", "NEUTRAL", pcr=0.80, news="MIXED",
        contrib=bear_contrib, nbn={"alignment": "BOTH_BEARISH"},
        pdh_pdl={"bias": "BEARISH", "rule": "RULE_3_BREAK_PDL", "reason": "ok"},
    )[0] is True


def test_pillar2_sr_pdh_pdl_and_ema20_location_rules():
    from autonomous_price_action_trader import HermesTraderV2

    trader = HermesTraderV2.__new__(HermesTraderV2)
    trader.symbol = "NIFTY"

    sr = {
        "pp": 25950.0,
        "s1": 25750.0,
        "s2": 25600.0,
        "r1": 26150.0,
        "r2": 26300.0,
        "pdh": 26000.0,
        "pdl": 25800.0,
    }
    rising_m5 = {"ema20": 25900.0, "ema20_prev": 25895.0, "ema20_trend": "RISING"}
    falling_m5 = {"ema20": 25900.0, "ema20_prev": 25905.0, "ema20_trend": "FALLING"}

    # Bullish PASS: above Pivot + above rising 20 EMA + >= 100 pts room to overhead obstacle
    sr_bull_pp = {**sr, "pdh": 26080.0}
    assert trader._check_pillar2_location("BULLISH", fut_px=25965.0, spot=25920.0, poc=0.0, call_wall=26200.0, put_floor=25700.0, sr=sr_bull_pp, m5=rising_m5)[0] is True
    # Bullish BLOCKED: < 100 pts Pivot room before R1? Here PP=25950 -> PDH=26000 (35 pts < 40 PDH obstacle clearance)
    assert trader._check_pillar2_location("BULLISH", fut_px=25965.0, spot=25920.0, poc=0.0, call_wall=26200.0, put_floor=25700.0, sr=sr, m5=rising_m5)[0] is False
    # Bullish PASS: above & near Support (S1=25750) + >= 100 pts room before PDL/PP + above rising 20 EMA
    sr_bull_s1 = {**sr, "pdl": 25890.0}
    assert trader._check_pillar2_location("BULLISH", fut_px=25770.0, spot=25730.0, poc=0.0, call_wall=26200.0, put_floor=25500.0, sr=sr_bull_s1, m5={"ema20": 25760.0, "ema20_prev": 25755.0, "ema20_trend": "RISING"})[0] is True
    # Bullish PASS: above & near PDL (25800) + >= 100 pts room before PP (25950) + above rising 20 EMA
    assert trader._check_pillar2_location("BULLISH", fut_px=25825.0, spot=25790.0, poc=0.0, call_wall=26200.0, put_floor=25600.0, sr=sr, m5={"ema20": 25810.0, "ema20_prev": 25805.0, "ema20_trend": "RISING"})[0] is True
    # Bullish PASS: above & near PDH (26000) + >= 100 pts room before R1 (26150) + above rising 20 EMA
    assert trader._check_pillar2_location("BULLISH", fut_px=26020.0, spot=25960.0, poc=0.0, call_wall=26200.0, put_floor=25700.0, sr=sr, m5=rising_m5)[0] is True
    # Bullish BLOCKED: 20 EMA falling
    assert trader._check_pillar2_location("BULLISH", fut_px=25965.0, spot=25920.0, poc=0.0, call_wall=26200.0, put_floor=25700.0, sr=sr_bull_pp, m5=falling_m5)[0] is False
    # Bullish BLOCKED: price below 20 EMA
    assert trader._check_pillar2_location("BULLISH", fut_px=25965.0, spot=25920.0, poc=0.0, call_wall=26200.0, put_floor=25700.0, sr=sr_bull_pp, m5={"ema20": 25970.0, "ema20_prev": 25965.0, "ema20_trend": "RISING"})[0] is False

    # Bearish PASS: below Pivot + >= 100 pts room before S1 (25750) + below falling 20 EMA
    sr_bear_pp = {**sr, "pdl": 25760.0}
    assert trader._check_pillar2_location("BEARISH", fut_px=25880.0, spot=25840.0, poc=0.0, call_wall=26200.0, put_floor=25600.0, sr=sr_bear_pp, m5=falling_m5)[0] is True
    # Bearish PASS: near Resistance (R1=26150) + >= 100 pts room before PP (25950) + below falling 20 EMA
    assert trader._check_pillar2_location("BEARISH", fut_px=26130.0, spot=26080.0, poc=0.0, call_wall=26300.0, put_floor=25600.0, sr=sr, m5={"ema20": 26140.0, "ema20_prev": 26145.0, "ema20_trend": "FALLING"})[0] is True
    # Bearish PASS: below & near PDH (26000) + >= 100 pts room before PDL (25800) + below falling 20 EMA
    sr_bear_pdh = {**sr, "pp": 25850.0}
    assert trader._check_pillar2_location("BEARISH", fut_px=25980.0, spot=25940.0, poc=0.0, call_wall=26200.0, put_floor=25600.0, sr=sr_bear_pdh, m5={"ema20": 25990.0, "ema20_prev": 25995.0, "ema20_trend": "FALLING"})[0] is True
    # Bearish PASS: below & near PDL (25800) + >= 100 pts room before S2 (25600) + below falling 20 EMA
    sr_bear_pdl = {**sr, "s1": 25650.0}
    assert trader._check_pillar2_location("BEARISH", fut_px=25780.0, spot=25740.0, poc=0.0, call_wall=26200.0, put_floor=25500.0, sr=sr_bear_pdl, m5=falling_m5)[0] is True
    # Bearish BLOCKED: 20 EMA rising
    assert trader._check_pillar2_location("BEARISH", fut_px=25880.0, spot=25840.0, poc=0.0, call_wall=26200.0, put_floor=25600.0, sr=sr_bear_pp, m5=rising_m5)[0] is False
    # Bearish BLOCKED: price above 20 EMA
    assert trader._check_pillar2_location("BEARISH", fut_px=25910.0, spot=25870.0, poc=0.0, call_wall=26200.0, put_floor=25600.0, sr=sr_bear_pp, m5=falling_m5)[0] is False


def test_pillar3_alignment_and_major_contributors():
    from autonomous_price_action_trader import HermesTraderV2, get_contributors_position

    trader = HermesTraderV2.__new__(HermesTraderV2)
    trader.symbol = "NIFTY"

    bull_m5 = {"ema_cross": "ABOVE", "rsi": 60.0, "pattern": "STRONG_BULL_CANDLE", "vol_ratio": 1.3}
    bear_m5 = {"ema_cross": "BELOW", "rsi": 35.0, "pattern": "STRONG_BEAR_CANDLE", "vol_ratio": 1.3}
    bull_contrib = {"n50_major_pos": 3, "bn_major_pos": 3, "n50_major_neg": 1, "bn_major_neg": 1}
    bear_contrib = {"n50_major_pos": 1, "bn_major_pos": 1, "n50_major_neg": 4, "bn_major_neg": 3}

    # Bullish PASS: BOTH_BULLISH + >=3 N50 positive + >=3 BN positive + 5M trigger
    assert trader._check_pillar3_alignment_and_trigger("BULLISH", {"alignment": "BOTH_BULLISH"}, bull_contrib, bull_m5)[0] is True
    # Bullish BLOCKED: DIVERGENT
    assert trader._check_pillar3_alignment_and_trigger("BULLISH", {"alignment": "DIVERGENT"}, bull_contrib, bull_m5)[0] is False
    # Bullish BLOCKED: <3 major NIFTY or <3 major BN positive
    assert trader._check_pillar3_alignment_and_trigger("BULLISH", {"alignment": "BOTH_BULLISH"}, {"n50_major_pos": 2, "bn_major_pos": 4}, bull_m5)[0] is False
    assert trader._check_pillar3_alignment_and_trigger("BULLISH", {"alignment": "BOTH_BULLISH"}, {"n50_major_pos": 4, "bn_major_pos": 2}, bull_m5)[0] is False

    # Bearish PASS: BOTH_BEARISH + >=3 N50 negative + >=3 BN negative + 5M trigger
    assert trader._check_pillar3_alignment_and_trigger("BEARISH", {"alignment": "BOTH_BEARISH"}, bear_contrib, bear_m5)[0] is True
    # Bearish BLOCKED: DIVERGENT or <3 negative contributors
    assert trader._check_pillar3_alignment_and_trigger("BEARISH", {"alignment": "DIVERGENT"}, bear_contrib, bear_m5)[0] is False
    assert trader._check_pillar3_alignment_and_trigger("BEARISH", {"alignment": "BOTH_BEARISH"}, {"n50_major_neg": 2, "bn_major_neg": 3}, bear_m5)[0] is False

    # Verify get_contributors_position counts top 6 N50 & top 6 BN contributors
    mock_cs = MagicMock()
    mock_cs.get_contributors_summary.return_value = {
        "advances": 7, "declines": 3, "n50_total_pts": 80.0, "bn_total_pts": 150.0,
        "top_gainers": [], "top_draggers": [],
        "contributors": [
            {"symbol": "RELIANCE", "group": "n50", "n50_weight": 9.5, "bn_weight": 0.0, "change_pct": 1.2},
            {"symbol": "INFY", "group": "n50", "n50_weight": 5.6, "bn_weight": 0.0, "change_pct": 0.8},
            {"symbol": "ITC", "group": "n50", "n50_weight": 4.3, "bn_weight": 0.0, "change_pct": 0.5},
            {"symbol": "TCS", "group": "n50", "n50_weight": 4.0, "bn_weight": 0.0, "change_pct": -0.3},
            {"symbol": "HDFCBANK", "group": "bn", "n50_weight": 11.5, "bn_weight": 28.5, "change_pct": 1.0},
            {"symbol": "ICICIBANK", "group": "bn", "n50_weight": 7.9, "bn_weight": 24.0, "change_pct": 0.7},
            {"symbol": "SBIN", "group": "bn", "n50_weight": 3.0, "bn_weight": 10.5, "change_pct": 0.4},
            {"symbol": "AXISBANK", "group": "bn", "n50_weight": 3.2, "bn_weight": 9.5, "change_pct": -0.2},
        ],
    }
    with patch("autonomous_price_action_trader.get_contributors_service", return_value=mock_cs):
        res = get_contributors_position()
    assert res["n50_major_pos"] == 3
    assert res["bn_major_pos"] == 3
    assert res["n50_major_neg"] == 1
    assert res["bn_major_neg"] == 1


def test_pillar4_option_chain_buildup_and_pcr():
    from autonomous_price_action_trader import HermesTraderV2

    trader = HermesTraderV2.__new__(HermesTraderV2)
    trader.symbol = "NIFTY"

    bull_deep_oc = {
        "atm_strike": 25700,
        "strike_buildups": {
            25700: {"ce_buildup": "Short Covering", "pe_buildup": "Put Writing"},
            25750: {"ce_buildup": "Call Buying", "pe_buildup": "Put Writing"},
            25800: {"ce_buildup": "Call Buying", "pe_buildup": "Put Writing"},
            25850: {"ce_buildup": "Call Writing", "pe_buildup": "Put Writing"},
            25900: {"ce_buildup": "Call Buying", "pe_buildup": "Long Unwinding"},
            25950: {"ce_buildup": "Call Writing", "pe_buildup": "Put Buying"},
        },
    }
    # Bullish PASS: >= 3 levels up from ATM confirm bullish buildup + PCR >= 1.05
    assert trader._check_pillar4_option_chain("BULLISH", pcr=1.15, deep_oc=bull_deep_oc, atm=25700)[0] is True
    # Bullish BLOCKED: PCR too low
    assert trader._check_pillar4_option_chain("BULLISH", pcr=0.95, deep_oc=bull_deep_oc, atm=25700)[0] is False

    bear_deep_oc = {
        "atm_strike": 25700,
        "strike_buildups": {
            25700: {"ce_buildup": "Call Writing", "pe_buildup": "Put Buying"},
            25650: {"ce_buildup": "Call Writing", "pe_buildup": "Put Buying"},
            25600: {"ce_buildup": "Long Unwinding", "pe_buildup": "Put Buying"},
            25550: {"ce_buildup": "Call Writing", "pe_buildup": "Short Covering"},
            25500: {"ce_buildup": "Call Buying", "pe_buildup": "Put Writing"},
            25450: {"ce_buildup": "Call Writing", "pe_buildup": "Put Buying"},
        },
    }
    # Bearish PASS: >= 3 levels down from ATM confirm bearish buildup + PCR <= 0.90
    assert trader._check_pillar4_option_chain("BEARISH", pcr=0.82, deep_oc=bear_deep_oc, atm=25700)[0] is True
    # Bearish BLOCKED: PCR too high
    assert trader._check_pillar4_option_chain("BEARISH", pcr=1.08, deep_oc=bear_deep_oc, atm=25700)[0] is False
    # Bearish BLOCKED: insufficient bearish strikes
    weak_oc = {
        "atm_strike": 25700,
        "strike_buildups": {
            25700: {"ce_buildup": "Call Writing", "pe_buildup": "Put Buying"},
            25650: {"ce_buildup": "Call Buying", "pe_buildup": "Put Writing"},
        },
    }
    assert trader._check_pillar4_option_chain("BEARISH", pcr=0.80, deep_oc=weak_oc, atm=25700)[0] is False


def test_four_strategy_routing_and_report_strategy_name(tmp_path: Path):
    from autonomous_price_action_trader import HermesTraderV2

    trader = HermesTraderV2(symbol="NIFTY")
    trader.tele = MagicMock(is_configured=False)
    trader.ocs = MagicMock()
    trader.ocs.fetch_option_intraday_candles.return_value = []
    trader._get_target_expiry_and_chain = MagicMock(return_value=("2026-12-15", []))
    trader._lookup_contract_details = MagicMock(return_value=(250.0, "12345"))

    bull_oc = {
        "atm_strike": 25700,
        "strike_buildups": {
            25700: {"ce_buildup": "Call Buying", "pe_buildup": "Put Writing"},
            25750: {"ce_buildup": "Call Buying", "pe_buildup": "Put Writing"},
            25800: {"ce_buildup": "Short Covering", "pe_buildup": "Put Writing"},
            25850: {"ce_buildup": "Call Buying", "pe_buildup": "Put Writing"},
        },
    }
    weak_oc = {"atm_strike": 25700, "strike_buildups": {}}

    def make_analysis(p1_ok=True, p2_ok=True, nbn_align="BOTH_BULLISH", contrib_pos=3, p4_ok=True, p5_ok=False, parallel_flat=False):
        return {
            "bias": {"overall_bias": "BULLISH", "timeframes": {"1H": {"bias": "BULLISH"}, "15M": {"bias": "BULLISH"}}},
            "pdh_pdl": {"bias": "BULLISH" if p1_ok else "WAIT_1H", "rule": "RULE_1_ABOVE_PDH", "reason": "ok"},
            "vwap": {
                "valid": True if p5_ok else False,
                "vwap": 25770.0 if p5_ok else 0.0,
                "vwap_prev": 25768.0 if p5_ok else 0.0,
                "vwap_d3": 0.5 if parallel_flat else 4.5,
                "vwap_trend": "RISING",
                "bars_count": 20 if p5_ok else 0,
            },
            "news": {"sentiment": "BULLISH"},
            "sr": {
                "spot": 25700.0, "futures_price": 25800.0 if p2_ok else 25600.0, "basis": 100.0,
                "pp": 25750.0, "s1": 25650.0, "s2": 25550.0, "r1": 25950.0, "r2": 26050.0,
                "pdh": 25780.0, "pdl": 25620.0, "pcr": 1.15, "max_ce_strike": 26000, "max_pe_strike": 25600,
            },
            "m5": {
                "valid": True, "pattern": "STRONG_BULL_CANDLE", "ema_cross": "ABOVE",
                "rsi": 60.0, "vol_ratio": 1.4, "ema9": 25790.0,
                "ema20": 25760.0, "ema20_prev": 25755.0,
                "ema20_d3": 2.0 if parallel_flat else 12.0,
                "ema20_trend": "RISING" if p2_ok else "FALLING",
            },
            "vol_profile": {"poc": 25740.0, "val": 25700.0, "vah": 25820.0},
            "nifty_bn": {"alignment": nbn_align},
            "contributors": {
                "advances": 15, "declines": 10, "n50_pts": 60.0,
                "n50_major_pos": contrib_pos, "bn_major_pos": contrib_pos,
                "n50_major_neg": 0, "bn_major_neg": 0,
            },
            "chain_deep": bull_oc if p4_ok else weak_oc,
        }

    # Strategy 1 ("5 piller"): All 5 pillars pass
    d5 = trader.decide_trade(make_analysis(p1_ok=True, p2_ok=True, nbn_align="BOTH_BULLISH", contrib_pos=3, p4_ok=True, p5_ok=True))
    assert d5 is not None and d5["setup_type"] == "5_PILLER"
    assert d5["strategy_name"] == "5 piller"
    assert "Pillar_5_VWAP" in d5["pillars"] and d5["pillars"]["Pillar_5_VWAP"].startswith("PASS")

    # Anti-Parallel Chop Guard: blocks ALL strategies when 20 EMA runs flat/parallel
    blocked_parallel = trader.decide_trade(make_analysis(p1_ok=True, p2_ok=True, nbn_align="BOTH_BULLISH", contrib_pos=3, p4_ok=True, p5_ok=True, parallel_flat=True))
    assert blocked_parallel is None

    # Strategy 2 ("any4 piller"): Any 4 of 5 pillars pass (e.g. Pillar 5 fails)
    with patch.object(trader, "_check_pillar5_vwap", return_value=(False, "Chop guard failed")):
        d4_p5 = trader.decide_trade(make_analysis(p1_ok=True, p2_ok=True, nbn_align="BOTH_BULLISH", contrib_pos=3, p4_ok=True, p5_ok=False))
    assert d4_p5 is not None and d4_p5["setup_type"] == "ANY4_PILLER"
    assert d4_p5["strategy_name"] == "any4 piller"

    # "any4 piller": Pillars 1, 2, 3, 5 pass (Pillar 4 fails)
    d4_p4 = trader.decide_trade(make_analysis(p1_ok=True, p2_ok=True, nbn_align="BOTH_BULLISH", contrib_pos=3, p4_ok=False))
    assert d4_p4 is not None and d4_p4["setup_type"] == "ANY4_PILLER"
    assert d4_p4["strategy_name"] == "any4 piller"

    # "any4 piller": Pillars 1, 2, 4, 5 pass (Pillar 3 fails due to DIVERGENT)
    d4_p3 = trader.decide_trade(make_analysis(p1_ok=True, p2_ok=True, nbn_align="DIVERGENT", contrib_pos=1, p4_ok=True))
    assert d4_p3 is not None and d4_p3["setup_type"] == "ANY4_PILLER"
    assert d4_p3["strategy_name"] == "any4 piller"

    # Deleted old 3-pillar / 2-pillar+NBN strategies: <= 3 passing pillars must return None
    assert trader.decide_trade(make_analysis(p1_ok=True, p2_ok=True, nbn_align="DIVERGENT", contrib_pos=1, p4_ok=False)) is None
    assert trader.decide_trade(make_analysis(p1_ok=True, p2_ok=True, nbn_align="BOTH_BULLISH", contrib_pos=1, p4_ok=False)) is None

    # Mandatory 20 EMA gate: even if Pillars 1, 3, 4, 5 pass, CE is blocked when below/falling 20 EMA
    blocked_ce = trader.decide_trade(make_analysis(p1_ok=True, p2_ok=False, nbn_align="BOTH_BULLISH", contrib_pos=3, p4_ok=True, p5_ok=True))
    assert blocked_ce is None

    # Verify PDF report includes Strategy Name & Pillar 5 row
    def fake_dir(date_str: str, category: str = "trade_reports") -> Path:
        p = tmp_path / date_str / category
        p.mkdir(parents=True, exist_ok=True)
        return p

    a5 = make_analysis(p1_ok=True, p2_ok=True, nbn_align="BOTH_BULLISH", contrib_pos=3, p4_ok=True, p5_ok=True)
    d5["entry_time_ist"] = "2026-12-02 10:15:00 IST"
    captured_flowables = []
    from reportlab.platypus import SimpleDocTemplate
    orig_build = SimpleDocTemplate.build

    def spy_build(self_doc, flowables, *args, **kwargs):
        captured_flowables.extend(flowables)
        return orig_build(self_doc, flowables, *args, **kwargs)

    with patch("autonomous_price_action_trader.get_date_reports_dir", side_effect=fake_dir), \
         patch("autonomous_price_action_trader.fetch_candles", return_value=[]), \
         patch.object(SimpleDocTemplate, "build", spy_build):
        trader._generate_report("oc_strat5", d5, a5, {"sl_price": 230.0, "target_price": 310.0, "lots": 1, "qty": 65})

    pdf = tmp_path / "2026-12-02" / "trade_reports" / "TRADE_NIFTY50_25650CE_20261202_1015_oc_strat5.pdf"
    assert pdf.exists() and pdf.stat().st_size > 1000
    rendered_chunks = []
    for item in captured_flowables:
        if hasattr(item, "text"):
            rendered_chunks.append(item.text)
        elif hasattr(item, "_cellvalues"):
            for row in item._cellvalues:
                for cell in row:
                    rendered_chunks.append(cell.text if hasattr(cell, "text") else str(cell))
    full_text = "\n".join(rendered_chunks)
    assert "5 piller" in full_text
    assert "Why This Trade Was Chosen (5 piller)" in full_text
    assert "Pillar 5: 20 EMA Chop Guard" in full_text

    # Verify evaluate_pillar_diagnostics highlights satisfied vs blocking items while waiting
    diag_ready = trader.evaluate_pillar_diagnostics(a5)
    assert diag_ready["strategy_1_ready"] is True
    assert diag_ready["active_strategy"] == "5 piller"
    assert len(diag_ready["not_satisfied"]) == 0

    diag_wait = trader.evaluate_pillar_diagnostics(
        make_analysis(p1_ok=True, p2_ok=True, nbn_align="DIVERGENT", contrib_pos=1, p4_ok=False)
    )
    assert diag_wait["strategy_1_ready"] is False
    assert diag_wait["active_strategy"] == "WAITING"
    miss_labels = [m["label"] for m in diag_wait["not_satisfied"]]
    assert any("Pillar 3" in lbl for lbl in miss_labels)
    assert any("Pillar 4" in lbl for lbl in miss_labels)


def test_pillar5_vwap_and_session_vwap():
    from autonomous_price_action_trader import HermesTraderV2, compute_session_vwap

    candles = [
        {"high": 25810.0, "low": 25790.0, "close": 25800.0, "volume": 1000},
        {"high": 25820.0, "low": 25795.0, "close": 25815.0, "volume": 1200},
        {"high": 25840.0, "low": 25810.0, "close": 25835.0, "volume": 1500},
        {"high": 25860.0, "low": 25825.0, "close": 25855.0, "volume": 2000},
    ]
    vw = compute_session_vwap(candles)
    assert vw["valid"] is True and vw["vwap"] > 25800.0 and vw["vwap_d3"] > 5.0

    trader = HermesTraderV2(symbol="NIFTY")
    m5_trend = {"ema20": 25810.0, "ema20_prev": 25800.0, "ema20_d3": 14.0}
    # Pillar 5 no longer checks VWAP validity or directional VWAP position: passes whenever 20 EMA is trending
    assert trader._check_pillar5_vwap("BULLISH", 25860.0, vw, m5_trend)[0] is True
    assert trader._check_pillar5_vwap("BEARISH", 25860.0, vw, m5_trend)[0] is True
    assert trader._check_pillar5_vwap("BULLISH", 25780.0, {"valid": False, "vwap": 0.0}, m5_trend)[0] is True
    # Flat/parallel 20 EMA blocked regardless of VWAP slope; trending 20 EMA allowed even if VWAP slope is flat
    flat_vw = {"valid": True, "vwap": 25820.0, "vwap_d3": 0.4, "bars_count": 20}
    steep_vw = {"valid": True, "vwap": 25820.0, "vwap_d3": 6.0, "bars_count": 20}
    m5_flat = {"ema20": 25810.0, "ema20_prev": 25809.5, "ema20_d3": 1.8}
    assert trader._is_parallel_vwap_ema20(steep_vw, m5_flat)[0] is True
    assert trader._check_pillar5_vwap("BULLISH", 25860.0, steep_vw, m5_flat)[0] is False
    assert trader._is_parallel_vwap_ema20(flat_vw, m5_trend)[0] is False
    assert trader._check_pillar5_vwap("BULLISH", 25860.0, flat_vw, m5_trend)[0] is True


def test_pillar2_precise_barrier_ordering_and_dynamic_sl():
    from autonomous_price_action_trader import HermesTraderV2

    trader = HermesTraderV2(symbol="NIFTY", sl=20.0, tgt=40.0, trail_step=20.0)
    trader.tele = MagicMock(is_configured=False)
    trader.ocs = MagicMock()
    trader._get_target_expiry_and_chain = MagicMock(return_value=("2026-12-15", []))
    trader._lookup_contract_details = MagicMock(return_value=(295.0, "99999"))

    sr = {
        "spot": 25600.0, "futures_price": 25723.8, "basis": 123.8,
        "pp": 26075.0, "s1": 25957.0, "s2": 25848.0, "s3": 25621.4, "r1": 26184.0, "r2": 26293.0,
        "pdh": 26192.8, "pdl": 25966.0, "pcr": 0.65,
        "max_ce_strike": 25700, "max_pe_strike": 25400,
        "intraday_res": 25749.8, "intraday_sup": 25635.0,
    }
    m5 = {
        "valid": True, "pattern": "STRONG_BEAR_CANDLE", "ema_cross": "BELOW",
        "rsi": 42.0, "vol_ratio": 1.3, "ema9": 25750.0,
        "ema20": 25760.7, "ema20_prev": 25765.0, "ema20_d3": -14.0, "ema20_trend": "FALLING",
    }
    vwap = {"valid": True, "vwap": 25767.8, "vwap_prev": 25770.0, "vwap_d3": -5.0, "vwap_trend": "FALLING", "bars_count": 25}

    # 1. Within 40 pt max of 1st barrier (25723.8 vs IntradayRes 25749.8 = +26.0 pts <= 40), room=102.4 >= 100 before S3 25621.4 -> ALLOWED
    p2_within40, _ = trader._check_pillar2_location(
        "BEARISH", fut_px=25723.8, spot=25600.0, poc=26075.0,
        call_wall=25700, put_floor=25400, sr=sr, m5=m5, vwap_info=vwap,
    )
    assert p2_within40 is True

    # 1a. > 40 pts past the Pivot/Key level where room is calculated -> BLOCKED by _assess_pivot_break_retest
    far_bars = [
        {"open": 25855.0, "high": 25860.0, "low": 25835.0, "close": 25840.0},
        {"open": 25840.0, "high": 25852.0, "low": 25800.0, "close": 25802.0},
        {"open": 25802.0, "high": 25805.0, "low": 25785.0, "close": 25790.0},  # 58 pts below S2 25848 (> 40 pt max)
    ]
    p2_far, _ = trader._check_pillar2_location(
        "BEARISH", fut_px=25790.0, spot=25650.0, poc=26075.0,
        call_wall=25700, put_floor=25400, sr=sr, m5={**m5, "ema20": 25810.0}, vwap_info={"valid": True, "vwap": 25820.0},
        today_5m=far_bars,
    )
    assert p2_far is False

    # 1b. Insufficient Pivot room (< 100 pts before S3 25680.0 = 62 pts) -> BLOCKED (even though intraday_sup is ignored)
    sr_tight = {**sr, "s3": 25680.0}
    p2_tight, _ = trader._check_pillar2_location(
        "BEARISH", fut_px=25742.0, spot=25615.0, poc=26075.0,
        call_wall=25700, put_floor=25400, sr=sr_tight, m5=m5, vwap_info=vwap,
    )
    assert p2_tight is False

    # 2. Precise PE at 25742.0 (+7.8 pts below IntradayRes 25749.8, Pivot room 120.6 pts >= 100 before S3 25621.4) -> Resistance 1st, EMA20 2nd (Dynamic SL), VWAP 3rd
    sr["futures_price"] = 25742.0
    p2_ok, p2_reason = trader._check_pillar2_location(
        "BEARISH", fut_px=25742.0, spot=25615.0, poc=26075.0,
        call_wall=25700, put_floor=25400, sr=sr, m5=m5, vwap_info=vwap,
    )
    assert p2_ok is True
    assert "IntradayRes" in p2_reason and "EMA20" in p2_reason and "Room 121" in p2_reason

    # Pillar 2 VWAP gate: Bearish blocked if fut_px >= VWAP; Bullish blocked if fut_px <= VWAP
    vw_above = {"valid": True, "vwap": 25720.0, "vwap_d3": -5.0}
    assert trader._check_ema20_gate("BEARISH", 25742.0, m5, vwap_info=vw_above) is False
    assert trader._check_pillar2_location(
        "BEARISH", fut_px=25742.0, spot=25615.0, poc=26075.0,
        call_wall=25700, put_floor=25400, sr=sr, m5=m5, vwap_info=vw_above,
    )[0] is False

    # ATM ± 5 OI Wall restriction: deep_oc picks max Call & Put OI strictly from ATM ± 5 strikes
    bear_oc = {
        "atm_strike": 25600,
        "strike_buildups": {
            25250: {"ce_buildup": "Call Writing", "pe_buildup": "Put Writing", "ce_oi": 99999999, "pe_oi": 99999999},  # Outside ATM ± 5 -> ignored
            25600: {"ce_buildup": "Call Writing", "pe_buildup": "Put Buying", "ce_oi": 5000000, "pe_oi": 2000000},
            25550: {"ce_buildup": "Call Writing", "pe_buildup": "Put Buying", "ce_oi": 3000000, "pe_oi": 1500000},
            25500: {"ce_buildup": "Call Writing", "pe_buildup": "Put Buying", "ce_oi": 2000000, "pe_oi": 4500000},
            25450: {"ce_buildup": "Call Writing", "pe_buildup": "Put Buying", "ce_oi": 1000000, "pe_oi": 3000000},
            25950: {"ce_buildup": "Call Writing", "pe_buildup": "Put Writing", "ce_oi": 99999999, "pe_oi": 1000000},  # Outside ATM ± 5 -> ignored
        },
    }
    analysis = {
        "bias": {"overall_bias": "BEARISH", "timeframes": {"1H": {"bias": "BEARISH"}, "15M": {"bias": "BEARISH"}}},
        "pdh_pdl": {"bias": "BEARISH", "rule": "RULE_1_BELOW_PDL", "reason": "ok"},
        "vwap": vwap,
        "news": {"sentiment": "MIXED"},
        "sr": {**sr, "spot": 25615.0, "max_ce_strike": 25950, "max_pe_strike": 25250},
        "m5": m5,
        "vol_profile": {"poc": 26075.0, "val": 25680.0, "vah": 26100.0},
        "nifty_bn": {"alignment": "BOTH_BEARISH"},
        "contributors": {"advances": 5, "declines": 20, "n50_pts": -150.0, "n50_major_pos": 0, "bn_major_pos": 0, "n50_major_neg": 5, "bn_major_neg": 4},
        "chain_deep": bear_oc,
    }
    dec = trader.decide_trade(analysis)
    assert dec is not None
    assert "Put Floor 25500" in dec["pillars"]["Pillar_2_Location"]  # Picked 25500 inside ATM±5, ignored 25250 outside ATM±5
    assert "Call Wall 25600" in dec["gates"]["SR"] or "Put Floor 25500" in dec["gates"]["SR"]
    assert dec is not None
    assert dec["setup_type"] == "5_PILLER"
    assert dec["strategy_name"] == "5 piller"
    assert dec["trigger_barrier_name"] == "IntradayRes"
    assert dec["sl_barrier_name"] == "EMA20"
    assert dec["sl_futures_level"] == 25760.7
    assert dec["sl_points"] == 20.0
    assert dec["tgt_points"] == 40.0
    assert "20:40" in dec["risk_reward"] and "Trail 20" in dec["risk_reward"]


def test_pivot_break_retest_and_flow_guard():
    from autonomous_price_action_trader import HermesTraderV2

    trader = HermesTraderV2(symbol="NIFTY", sl=20.0, tgt=40.0, trail_step=20.0)
    sr = {
        "pp": 26075.0, "s1": 25957.0, "s2": 25848.0, "s3": 25730.3, "s4": 25621.4,
        "r1": 26184.0, "r2": 26293.0, "pdh": 26192.8, "pdl": 25966.0,
        "intraday_res": 25748.0, "intraday_sup": 25662.4, "session_low": 25659.3, "session_high": 25929.0,
    }
    # Bearish: 5m bar breaks below S3 (25730.3), retests up to 25738.4, then RED candle rejects down to 25720.0
    bear_bars = [
        {"open": 25740.0, "high": 25746.0, "low": 25731.0, "close": 25735.0},
        {"open": 25735.0, "high": 25736.0, "low": 25715.0, "close": 25718.0},  # broke S3
        {"open": 25718.0, "high": 25738.4, "low": 25716.0, "close": 25732.0},  # retested S3
        {"open": 25732.0, "high": 25734.0, "low": 25715.0, "close": 25720.0},  # RED rejection
    ]
    br_bear = trader._assess_pivot_break_retest("BEARISH", 25720.0, sr, today_5m=bear_bars)
    assert br_bear["confirmed"] is True
    assert br_bear["mode"] == "BREAK_RETEST"
    assert br_bear["key_level_name"] == "S3"

    # Counter-flow GREEN candle blocked for PE
    assert trader._check_flow_gate("BEARISH", {"last_candle": {"open": 25677.3, "close": 25695.0}})[0] is False
    assert trader._check_flow_gate("BEARISH", {"last_candle": bear_bars[-1]})[0] is True

    # Scenario 1 (PP broken -> S1 destination): minor SessionLow/IntradaySup (~25705) does NOT shrink Pivot room;
    # PDH (25929) already reversed price (session_high=25928.6), so PDL (25659.3) has NO priority -> next_obstacle is S1!
    sr_ladder = {
        "pp": 25774.43, "s1": 25619.86, "s2": 25504.73, "s3": 25350.16, "s4": 25200.0,
        "r1": 25889.56, "r2": 26044.13, "pdh": 25929.0, "pdl": 25659.3,
        "intraday_res": 25818.0, "intraday_sup": 25705.0, "session_low": 25705.0, "session_high": 25928.6,
    }
    m5_pp = {"ema20": 25770.7, "ema20_prev": 25772.0, "ema20_trend": "FALLING", "last_candle": {"open": 25772.0, "close": 25750.0}}
    vw_bear = {"valid": True, "vwap": 25822.7, "vwap_d3": -3.0}
    b_pp_s1 = trader._resolve_pillar2_barriers("BEARISH", 25750.0, sr_ladder, m5_pp, vwap_info=vw_bear)
    assert b_pp_s1["precise_ok"] is True
    assert b_pp_s1["next_pivot_name"] == "S1"
    assert b_pp_s1["next_obstacle_name"] == "S1"    # PDH reversed price -> PDL has no priority
    assert b_pp_s1["target_room_pts"] >= 130.0     # Room counted on Pivot points (25750 - 25619.86)

    # When PDH did NOT reverse price (session_high=25860 < PDH 25929), PDL keeps destination obstacle priority
    sr_no_pdh_rev = {**sr_ladder, "session_high": 25860.0}
    b_pdl_obs = trader._resolve_pillar2_barriers("BEARISH", 25750.0, sr_no_pdh_rev, m5_pp, vwap_info=vw_bear)
    assert b_pdl_obs["next_obstacle_name"] == "PDL"
    assert b_pdl_obs["precise_ok"] is True  # PDL is 90.7 pts away (>= 40) and S1 Pivot room is 130.1 (>= 100)

    # Scenario 2 (S1 clearly broken -> next destination shifts to S2): fut=25610 (< S1 25619.86 - 5) -> S2 @ 25504.73 (105.3 pts)
    m5_s1 = {"ema20": 25635.0, "ema20_prev": 25640.0, "ema20_trend": "FALLING", "last_candle": {"open": 25622.0, "close": 25610.0}}
    b_s1_s2 = trader._resolve_pillar2_barriers("BEARISH", 25610.0, sr_ladder, m5_s1, vwap_info=vw_bear)
    assert b_s1_s2["precise_ok"] is True
    assert b_s1_s2["next_pivot_name"] == "S2"
    assert b_s1_s2["target_room_pts"] >= 100.0

    # Trap right in front of unbroken S1 (fut=25650 only 30.1 pts above S1 25619.86 < 100 pts) -> BLOCKED
    m5_trap = {"ema20": 25670.0, "ema20_prev": 25675.0, "ema20_trend": "FALLING", "last_candle": {"open": 25660.0, "close": 25650.0}}
    b_trap = trader._resolve_pillar2_barriers("BEARISH", 25650.0, sr_ladder, m5_trap, vwap_info=vw_bear)
    assert b_trap["reaction_ok"] is False and b_trap["precise_ok"] is False
    assert b_trap["target_room_pts"] < 100.0

    # Exact 40-pt zone from room-reference Pivot level:
    # Bullish: S1/PP=25300, R1=25430 (130 pts >= 100) -> trade allowed in 25300..25340 (e.g. 25338), blocked above 25340
    sr_ex = {"pp": 25300.0, "r1": 25430.0, "s1": 25180.0, "s2": 25050.0, "r2": 25560.0, "pdh": 25500.0, "pdl": 25100.0}
    m5_ex_bull = {"ema20": 25310.0, "ema20_prev": 25305.0, "ema20_trend": "RISING", "last_candle": {"open": 25320.0, "close": 25338.0}}
    vw_ex_bull = {"valid": True, "vwap": 25305.0, "vwap_d3": 4.0}
    b_ex_bull = trader._resolve_pillar2_barriers("BULLISH", 25338.0, sr_ex, m5_ex_bull, vwap_info=vw_ex_bull, key_level_val=25300.0)
    assert b_ex_bull["precise_ok"] is True and b_ex_bull["target_room_pts"] == 130.0
    # Bearish: PP=25300, S1/S2=25180 (120 pts >= 100) -> trade allowed in 25300..25260 (e.g. 25262), blocked below 25260
    m5_ex_bear = {"ema20": 25290.0, "ema20_prev": 25295.0, "ema20_trend": "FALLING", "last_candle": {"open": 25275.0, "close": 25262.0}}
    vw_ex_bear = {"valid": True, "vwap": 25295.0, "vwap_d3": -4.0}
    b_ex_bear = trader._resolve_pillar2_barriers("BEARISH", 25262.0, sr_ex, m5_ex_bear, vwap_info=vw_ex_bear, key_level_val=25300.0)
    assert b_ex_bear["precise_ok"] is True and b_ex_bear["target_room_pts"] == 120.0

    # With >= 100 pts room to next support (25720.0 -> 25610.0 = 110 pts), reaction_ok passes
    sr_room = {**sr, "s4": 25610.0, "intraday_sup": 25610.0, "session_low": 25610.0}
    m5_room = {"ema20": 25735.0, "ema20_prev": 25740.0, "ema20_trend": "FALLING", "last_candle": bear_bars[-1]}
    b_room = trader._resolve_pillar2_barriers("BEARISH", 25720.0, sr_room, m5_room, vwap_info=vw_bear)
    assert b_room["reaction_ok"] is True and b_room["target_room_pts"] >= 100.0

    # Bullish: 5m bar breaks above R1 (26184.0), retests down to 26180.0, then GREEN bounce to 26196.0
    bull_bars = [
        {"open": 26170.0, "high": 26182.0, "low": 26168.0, "close": 26178.0},
        {"open": 26178.0, "high": 26205.0, "low": 26175.0, "close": 26200.0},  # broke R1
        {"open": 26200.0, "high": 26202.0, "low": 26180.0, "close": 26185.0},  # retested R1
        {"open": 26185.0, "high": 26200.0, "low": 26182.0, "close": 26196.0},  # GREEN bounce
    ]
    sr_bull = {**sr, "pdh": 26150.0}
    br_bull = trader._assess_pivot_break_retest("BULLISH", 26196.0, sr_bull, today_5m=bull_bars)
    assert br_bull["confirmed"] is True
    assert br_bull["mode"] == "BREAK_RETEST"
    assert br_bull["key_level_name"] == "R1"
    assert trader._check_flow_gate("BULLISH", {"last_candle": bull_bars[-1]})[0] is True


def test_vah_val_15m_confirmation_guard():
    from autonomous_price_action_trader import HermesTraderV2

    trader = HermesTraderV2(symbol="NIFTY", sl=20.0, tgt=40.0, trail_step=20.0)
    vp = {"poc": 25750.0, "val": 25700.0, "vah": 25820.0}

    # Inside Value Area -> passes immediately
    ok_inside, _ = trader._check_vah_val_15m_confirmation("BULLISH", 25780.0, vp, today_5m=[{"close": 25780.0}])
    assert ok_inside is True

    # VAH breakout held only 1 or 2 x 5M bars (5m / 10m < 15m) -> BLOCKED
    bars_5m = [{"close": 25815.0}, {"close": 25830.0}]
    ok_5m, msg_5m = trader._check_vah_val_15m_confirmation("BULLISH", 25835.0, vp, today_5m=bars_5m)
    assert ok_5m is False
    assert "5/15 min" in msg_5m

    bars_10m = [{"close": 25815.0}, {"close": 25825.0}, {"close": 25835.0}]
    ok_10m, msg_10m = trader._check_vah_val_15m_confirmation("BULLISH", 25840.0, vp, today_5m=bars_10m)
    assert ok_10m is False
    assert "10/15 min" in msg_10m

    # VAH breakout held >= 3 consecutive 5M bars (15m) -> CONFIRMED
    bars_15m = [{"close": 25815.0}, {"close": 25825.0}, {"close": 25830.0}, {"close": 25840.0}]
    ok_15m, msg_15m = trader._check_vah_val_15m_confirmation("BULLISH", 25840.0, vp, today_5m=bars_15m)
    assert ok_15m is True
    assert "confirmed" in msg_15m

    # VAL breakdown held only 2 x 5M bars -> BLOCKED; >= 3 x 5M bars -> CONFIRMED
    bear_10m = [{"close": 25705.0}, {"close": 25695.0}, {"close": 25690.0}]
    assert trader._check_vah_val_15m_confirmation("BEARISH", 25685.0, vp, today_5m=bear_10m)[0] is False

    bear_15m = [{"close": 25705.0}, {"close": 25695.0}, {"close": 25690.0}, {"close": 25685.0}]
    assert trader._check_vah_val_15m_confirmation("BEARISH", 25685.0, vp, today_5m=bear_15m)[0] is True

    # Post-VAH Pivot cross (R1=25840 >= VAH=25820): immediate pass without waiting 15m
    sr_piv = {"pp": 25740.0, "r1": 25840.0, "r2": 25970.0, "s1": 25680.0, "s2": 25540.0}
    bars_vah_r1 = [
        {"open": 25805.0, "high": 25822.0, "low": 25800.0, "close": 25818.0},
        {"open": 25818.0, "high": 25852.0, "low": 25815.0, "close": 25848.0},
    ]
    ok_r1, msg_r1 = trader._check_vah_val_15m_confirmation("BULLISH", 25848.0, vp, today_5m=bars_vah_r1, sr=sr_piv)
    assert ok_r1 is True and "crossed R1" in msg_r1

    # Pivot BEFORE VAH (PP=25740 < VAH=25820, R1=25900 not crossed yet) does NOT bypass 15m wait
    sr_no_cross = {"pp": 25740.0, "r1": 25900.0, "s1": 25680.0}
    ok_no_piv, _ = trader._check_vah_val_15m_confirmation("BULLISH", 25848.0, vp, today_5m=bars_vah_r1, sr=sr_no_cross)
    assert ok_no_piv is False

    # Post-VAL Pivot cross (S1=25680 <= VAL=25700): immediate pass without waiting 15m
    bars_val_s1 = [
        {"open": 25710.0, "high": 25715.0, "low": 25695.0, "close": 25702.0},
        {"open": 25702.0, "high": 25704.0, "low": 25670.0, "close": 25674.0},
    ]
    ok_s1, msg_s1 = trader._check_vah_val_15m_confirmation("BEARISH", 25674.0, vp, today_5m=bars_val_s1, sr=sr_piv)
    assert ok_s1 is True and "crossed S1" in msg_s1

    # Full decide_trade integration: 1 bar above VAH + R1 cross + all pillars passing -> executes
    trader.tele = MagicMock(is_configured=False)
    trader.ocs = MagicMock()
    trader._get_target_expiry_and_chain = MagicMock(return_value=("2026-12-15", []))
    trader._lookup_contract_details = MagicMock(return_value=(250.0, "12345"))
    bull_oc = {
        "atm_strike": 25750,
        "strike_buildups": {
            25750: {"ce_buildup": "Call Buying", "pe_buildup": "Put Writing"},
            25800: {"ce_buildup": "Call Buying", "pe_buildup": "Put Writing"},
            25850: {"ce_buildup": "Short Covering", "pe_buildup": "Put Writing"},
        },
    }
    analysis_base = {
        "bias": {"overall_bias": "BULLISH", "timeframes": {"1H": {"bias": "BULLISH"}, "15M": {"bias": "BULLISH"}}},
        "pdh_pdl": {"bias": "BULLISH", "rule": "RULE_1_ABOVE_PDH", "reason": "ok"},
        "vwap": {"valid": True, "vwap": 25790.0, "vwap_d3": 5.0},
        "news": {"sentiment": "BULLISH"},
        "sr": {
            "spot": 25750.0, "futures_price": 25848.0, "basis": 98.0,
            "pp": 25740.0, "r1": 25840.0, "r2": 25970.0, "s1": 25640.0, "s2": 25540.0,
            "pdh": 25835.0, "pdl": 25600.0, "pcr": 1.15, "max_ce_strike": 26000, "max_pe_strike": 25600,
        },
        "m5": {
            "valid": True, "pattern": "STRONG_BULL_CANDLE", "ema_cross": "ABOVE",
            "rsi": 62.0, "vol_ratio": 1.4, "ema9": 25825.0,
            "ema20": 25810.0, "ema20_prev": 25805.0, "ema20_d3": 12.0, "ema20_trend": "RISING",
            "last_candle": bars_vah_r1[-1],
        },
        "today_5m": bars_vah_r1,
        "vol_profile": vp,
        "nifty_bn": {"alignment": "BOTH_BULLISH"},
        "contributors": {"advances": 30, "declines": 15, "n50_pts": 80.0, "n50_major_pos": 4, "bn_major_pos": 4, "n50_major_neg": 0, "bn_major_neg": 0},
        "chain_deep": bull_oc,
    }
    dec_cross = trader.decide_trade(analysis_base)
    assert dec_cross is not None and "crossed R1" in dec_cross["gates"]["VAH_VAL_15M"]

    # Without a Pivot beyond VAH (R1=25950 not crossed, only PP=25740 below VAH) -> waits 15m (None)
    analysis_wait = {
        **analysis_base,
        "sr": {**analysis_base["sr"], "r1": 25970.0, "r2": 26090.0},
    }
    assert trader.decide_trade(analysis_wait) is None


def test_stale_data_blocks_trade_and_pcr_zero_rejected():
    from autonomous_price_action_trader import HermesTraderV2

    trader = HermesTraderV2(symbol="NIFTY")
    trader.tele = MagicMock(is_configured=False)
    trader.ocs = MagicMock()
    trader._get_target_expiry_and_chain = MagicMock(return_value=("2026-12-15", []))
    trader._lookup_contract_details = MagicMock(return_value=(300.0, "12345"))

    # PCR = 0.0 must NEVER pass Pillar 1 or Pillar 4 Bearish checks
    bear_contrib = {"advances": 10, "declines": 30, "n50_pts": -90.0}
    assert trader._check_pillar1_direction("BEARISH", "BEARISH", "BEARISH", pcr=0.0, news="BEARISH", contrib=bear_contrib, nbn={"alignment": "BOTH_BEARISH"})[0] is False
    bear_oc = {
        "atm_strike": 25600,
        "strike_buildups": {
            25600: {"ce_buildup": "Call Writing", "pe_buildup": "Put Buying"},
            25550: {"ce_buildup": "Call Writing", "pe_buildup": "Put Buying"},
            25500: {"ce_buildup": "Call Writing", "pe_buildup": "Put Buying"},
        },
    }
    assert trader._check_pillar4_option_chain("BEARISH", pcr=0.0, deep_oc=bear_oc, atm=25600)[0] is False

    # Stale / 429 fallback sr must fail _check_data_freshness and block decide_trade
    stale_sr = {
        "spot": 25619.65, "futures_price": 25621.0, "pcr": 0.0,
        "sentiment": "DHAN EXCLUSIVE (Awaiting Dhan Connection)", "chain_valid": False,
        "pp": 25778.0, "s1": 25627.5, "s2": 25470.5, "pdl": 25621.0, "pdh": 25928.6,
    }
    m5_ok = {
        "valid": True, "pattern": "BEARISH_PIN_BAR", "ema_cross": "BELOW", "rsi": 30.0, "vol_ratio": 1.2,
        "ema9": 25710.0, "ema20": 25736.0, "ema20_prev": 25740.0, "ema20_d3": -25.0, "ema20_trend": "FALLING",
        "last_candle": {"open": 25638.0, "high": 25638.7, "low": 25610.0, "close": 25611.4},
    }
    ok_stale, msg_stale = trader._check_data_freshness(stale_sr, m5_ok, bear_oc, call_wall=0, put_floor=0)
    assert ok_stale is False and ("PCR" in msg_stale or "degraded" in msg_stale)

    stale_analysis = {
        "bias": {"overall_bias": "BEARISH", "timeframes": {"1H": {"bias": "BEARISH"}, "15M": {"bias": "BEARISH"}}},
        "pdh_pdl": {"bias": "BEARISH", "rule": "RULE_3_BREAK_PDL", "reason": "ok"},
        "vwap": {"valid": True, "vwap": 25733.4, "vwap_d3": -20.0},
        "news": {"sentiment": "MIXED"},
        "sr": stale_sr,
        "m5": m5_ok,
        "vol_profile": {"poc": 25780.0, "val": 25715.0, "vah": 25802.0},
        "nifty_bn": {"alignment": "BOTH_BEARISH"},
        "contributors": {"advances": 10, "declines": 13, "n50_pts": -50.0, "n50_major_neg": 4, "bn_major_neg": 4},
        "chain_deep": bear_oc,
    }
    assert trader.decide_trade(stale_analysis) is None


def test_target_1_to_2_extension_with_trailing_sl(tmp_path: Path):
    from nifty_trader.simulator.contracts import ExitReason, OptionPosition
    from nifty_trader.simulator.service import SimulatorBackgroundService

    sim = SimulatorBackgroundService.__new__(SimulatorBackgroundService)
    sim.root_dir = tmp_path
    sim.data_dir = tmp_path / "data"
    sim.data_dir.mkdir(parents=True, exist_ok=True)
    sim.db_path = sim.data_dir / "sim_test.db"
    sim.lot_size = 65
    sim.lots = 1
    sim.initial_capital = 100000.0
    sim.current_capital = 100000.0
    sim.recent_trades = []
    sim.sl_mode = "POINTS"
    sim.sl_val = 15.0
    sim.target_mode = "POINTS"
    sim.target_val = 30.0
    sim.trailing_sl = True
    sim.trail_step = 10.0
    sim.preset_name = "TEST"
    sim.last_analysis_time = ""
    sim.last_chart_verdict = ""
    sim.total_observations_analyzed = 0
    sim.last_screenshot_path = None
    sim.is_running = True
    import threading
    sim._lock = threading.RLock()
    from nifty_trader.simulator.service import CustomUserRule
    sim.active_rule = CustomUserRule()
    sim._init_db()

    # Position with 1:2 target (+30 pts: entry 200, SL 185, target 230, trail_step 10)
    pos = OptionPosition(
        trade_id="test_ext_1",
        symbol="NIFTY 50",
        option_type="CE",
        strike=25650,
        qty=65,
        lots=1,
        entry_time="2026-12-04 10:15:00 IST",
        entry_spot=25700.0,
        entry_premium=200.0,
        current_premium=200.0,
        sl_price=185.0,
        target_price=230.0,
        highest_premium=200.0,
        trailing_sl=True,
        trail_step=10.0,
        expiry="2026-12-15",
        futures_symbol="NIFTY_FUT",
        initial_target_price=230.0,
        target_extensions=0,
    )
    sim.active_position = pos
    sim._save_active_pos(pos)

    # Strong bullish 5M Futures candles -> hitting 231.0 extends target by +25 to 255.0 and locks SL at 220.0
    bull_fut_candles = [
        {"time": 1796269500 + i * 300, "open": 25700 + i * 10, "high": 25715 + i * 10, "low": 25695 + i * 10, "close": 25712 + i * 10}
        for i in range(12)
    ]
    mock_ocs = MagicMock()
    mock_ocs.get_option_strike_snapshot.return_value = {"ltp": 231.0, "spot_price": 25755.0}
    mock_ocs.fetch_option_intraday_candles.return_value = []
    mock_dfs = MagicMock(is_configured=True)
    mock_dfs.fetch_dhan_candles.return_value = {"candles": bull_fut_candles}

    with patch("nifty_trader.market_data.option_chain_service.get_option_chain_service", return_value=mock_ocs), \
         patch("nifty_trader.market_data.dhan_futures_service.get_dhan_futures_service", return_value=mock_dfs):
        res1 = sim.update_active_position_with_spot("NIFTY 50", 25755.0)

    assert res1 is None  # Position remains open to ride extended target!
    assert sim.active_position.target_price == 255.0
    assert sim.active_position.sl_price >= 220.0
    assert sim.active_position.target_extensions == 1

    # Momentum fades when 255.0 is reached -> exits cleanly at ExitReason.TARGET
    cooling_candles = bull_fut_candles[:-1] + [
        {"time": 1796269500 + 12 * 300, "open": 25820.0, "high": 25825.0, "low": 25800.0, "close": 25805.0}
    ]
    mock_ocs.get_option_strike_snapshot.return_value = {"ltp": 255.5, "spot_price": 25800.0}
    mock_dfs.fetch_dhan_candles.return_value = {"candles": cooling_candles}

    with patch("nifty_trader.market_data.option_chain_service.get_option_chain_service", return_value=mock_ocs), \
         patch("nifty_trader.market_data.dhan_futures_service.get_dhan_futures_service", return_value=mock_dfs):
        res2 = sim.update_active_position_with_spot("NIFTY 50", 25800.0)

    assert res2 is not None
    assert res2.exit_reason == ExitReason.TARGET
    assert res2.exit_premium >= 254.0
    assert res2.net_pnl > 0
