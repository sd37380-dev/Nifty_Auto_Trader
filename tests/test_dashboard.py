"""
Unit tests for the Webview Dashboard server and data aggregator.
"""

import json
from pathlib import Path
import tempfile
import urllib.request
import pytest

from nifty_trader.dashboard.server import (
    DashboardDataAggregator,
    DashboardHTTPRequestHandler,
    run_dashboard_server,
)


def test_dashboard_data_aggregator():
    agg = DashboardDataAggregator()
    overview = agg.get_system_overview()
    assert overview["application"] == "NIFTY Autonomous Trader"
    assert "safety_policies" in overview

    research = agg.get_research_zone_summary()
    assert "assessments" in research
    assert "hypotheses" in research
    assert "failed_hypotheses" in research


def test_dashboard_server_endpoints(tmp_path):
    from nifty_trader.features.liquidity_prediction_monitor import LiquidityPredictionMonitor
    from nifty_trader.features.liquidity_self_improver import LiquiditySelfImprover
    prev_mon = DashboardHTTPRequestHandler.prediction_monitor
    prev_si = DashboardHTTPRequestHandler.self_improver
    test_mon = LiquidityPredictionMonitor(tmp_path / "test_liq_pred.db")
    DashboardHTTPRequestHandler.prediction_monitor = test_mon
    DashboardHTTPRequestHandler.self_improver = LiquiditySelfImprover(test_mon, tmp_path / "test_calib.json")
    # Start server in background thread on non-standard port
    server = run_dashboard_server(host="127.0.0.1", port=8899, open_browser=False, block=False)
    try:
        # 1. Test HTML UI endpoint
        url_html = "http://127.0.0.1:8899/"
        req = urllib.request.Request(url_html)
        with urllib.request.urlopen(req, timeout=5.0) as res:
            assert res.status == 200
            content = res.read().decode("utf-8")
            assert "NIFTY Autonomous Trader" in content
            assert "AI Brain Reasoning" in content
            assert "Hermes Research Zone" in content
            assert "live-sync-nifty-bias" in content
            assert "live-sync-bank-bias" in content
            assert "level-action-nifty-bias" in content
            assert "level-action-bank-bias" in content
            assert "biasBlinkAnim" in content
            assert "SIDEWAYS" in content
            assert "btn-toggle-candle-id" in content
            assert "btn-toggle-cpr-sw" in content
            assert "cpr-period-select" in content
            assert "chart-cpr-levels-panel" in content
            assert "computeCprLevelsFromHlc" in content
            assert "candle-selection-type" in content
            assert "cp-type-single" in content
            assert "cp-type-double" in content
            assert "cp-type-triple" in content
            assert "chart-candle-pattern-panel" in content
            assert "nc-candle-pattern-pill" in content
            assert "detectCandlePatterns" in content
            for pat_id in [
                "DRAGONFLY_DOJI", "LONG_LEGGED_DOJI", "GRAVESTONE_DOJI",
                "HAMMER", "HANGING_MAN", "INVERTED_HAMMER", "SHOOTING_STAR",
                "BULLISH_MARUBOZU", "BEARISH_MARUBOZU",
                "SPINNING_TOP", "SPINNING_BOTTOM",
                "BULLISH_ENGULFING", "BEARISH_ENGULFING",
                "BULLISH_HARAMI", "BEARISH_HARAMI",
                "PIERCING_LINE", "DARK_CLOUD_COVER",
                "BULLISH_KICKER", "BEARISH_KICKER",
                "TWEEZER_BOTTOM", "TWEEZER_TOP",
                "MORNING_STAR", "EVENING_STAR",
            ]:
                assert pat_id in content
            for tf in ["'1m'", "'3m'", "'5m'", "'15m'", "'30m'", "'1h'", "'4h'", "'1d'", "'1w'"]:
                assert tf in content
            for theme_token in [
                "theme-toggle-btn",
                'html[data-theme="light"]',
                "toggleDashboardTheme",
                "applyDashboardTheme",
                "getChartThemeOptions",
                "applyChartThemeToInstances",
                "btn-toggle-next-cpr",
                "nc-toggle-nextcpr",
                "cpr-show-next",
                "renderNextCprPriceLines",
                "toggleNextCprSwitch",
                "chart-layout-select",
                "btn-save-chart-layout",
                "chart-layouts-panel",
                "saveNamedChartLayout",
                "loadSavedChartLayout",
                "btn-toggle-dow",
                "btn-toggle-dowpredict",
                "nc-toggle-dow",
                "nc-toggle-dowpredict",
                "chart-dow-panel",
                "calculateDowTheory",
                "renderDowPredictPriceLines",
                "btn-toggle-trendline",
                "nc-toggle-trendline",
                "trendline-mtf-select",
                "chart-trendline-panel",
                "calculateAutoTrendlinesJS",
                "btn-toggle-oiscale",
                "nc-toggle-oiscale",
                "nc-oi-wall-pill",
                "toggleOiScaleBar",
                "getChartOiStats",
                "drawMaxOiWallLevel",
                "btn-toggle-reaction-zone",
                "nc-toggle-reactionzone",
                "nc-reaction-zone-pill",
                "ensureReactionZonePulseLoop",
                "calculateReactionZonesJS",
                "toggleReactionZone",
                "strike-chart-builder-bar",
                "chart-strike-select",
                "chart-strike-input",
                "btn-open-strike-chart",
                "openCustomStrikeChart",
                "openStrikeChartFromOc",
                "openStrikeQuadPreset",
                "chart-workspace-tabs-bar",
                "chart-ws-tabs-list",
                "btn-new-chart-ws-tab",
                "btn-open-new-browser-tab",
                "createNewChartWorkspaceTab",
                "switchChartWorkspaceTab",
                "openIndependentBrowserTab",
                "popOutChartWorkspaceTab",
                "sessionStorage",
                "btn-refresh-chart",
                "refreshChartAndResetSwitches",
                "turnOffAllChartSwitches",
                "manualRefreshDashboard",
            ]:
                assert theme_token in content
            for sw_id in [
                "nc-toggle-ema9", "nc-toggle-ema20", "nc-toggle-cpr", "nc-toggle-nextcpr",
                "nc-toggle-dow", "nc-toggle-dowpredict", "nc-toggle-trendline",
                "nc-toggle-oiscale", "nc-toggle-vol", "nc-toggle-volsignals", "nc-toggle-candleid",
            ]:
                assert f'id="{sw_id}" checked' not in content
            assert '<span id="indicator-active-count">0</span>' in content

        # 2. Test JSON API endpoint
        url_api = "http://127.0.0.1:8899/api/data"
        req_api = urllib.request.Request(url_api)
        with urllib.request.urlopen(req_api, timeout=5.0) as res:
            assert res.status == 200
            data = json.loads(res.read().decode("utf-8"))
            assert "overview" in data
            assert "brain" in data
            assert "paper" in data
            assert "research" in data

        # 3. Test Render Health Check endpoint
        url_health = "http://127.0.0.1:8899/health"
        req_health = urllib.request.Request(url_health)
        with urllib.request.urlopen(req_health, timeout=5.0) as res:
            assert res.status == 200
            health_data = json.loads(res.read().decode("utf-8"))
            assert health_data["status"] == "healthy"
            assert health_data["service"] == "nifty-autonomous-trader"

        # 4. Test Supabase Status endpoint
        url_supa = "http://127.0.0.1:8899/api/supabase/status"
        req_supa = urllib.request.Request(url_supa)
        with urllib.request.urlopen(req_supa, timeout=5.0) as res:
            assert res.status == 200
            supa_data = json.loads(res.read().decode("utf-8"))
            assert "configured" in supa_data

        # 5. Test NSE Option Chain API endpoint
        url_oc = "http://127.0.0.1:8899/api/option_chain?symbol=NIFTY"
        req_oc = urllib.request.Request(url_oc)
        with urllib.request.urlopen(req_oc, timeout=12.0) as res:
            assert res.status == 200
            oc_data = json.loads(res.read().decode("utf-8"))
            assert oc_data["status"] == "ok"
            assert "chain" in oc_data
            assert "spot_price" in oc_data["chain"]
            assert "strikes" in oc_data["chain"]

        # 6. Test Telegram Status endpoint
        url_tele = "http://127.0.0.1:8899/api/telegram/status"
        req_tele = urllib.request.Request(url_tele)
        with urllib.request.urlopen(req_tele, timeout=5.0) as res:
            assert res.status == 200
            tele_data = json.loads(res.read().decode("utf-8"))
            assert "configured" in tele_data

        # 7. Test Pending Trades endpoint
        url_pending = "http://127.0.0.1:8899/api/telegram/pending_trades"
        req_pending = urllib.request.Request(url_pending)
        with urllib.request.urlopen(req_pending, timeout=5.0) as res:
            assert res.status == 200
            pending_data = json.loads(res.read().decode("utf-8"))
            assert "pending_trades" in pending_data
            assert "count" in pending_data

        # 8. Test Arm Trade POST endpoint
        url_arm = "http://127.0.0.1:8899/api/telegram/arm_trade"
        arm_body = json.dumps({
            "symbol": "NIFTY",
            "strike": 23500,
            "option_type": "CE",
            "lots": 1,
            "premium": 110.0,
            "spot_price": 23510.0,
            "sl_points": 20.0,
            "target_points": 40.0,
            "reasoning": "Breakout above PDH test",
            "countdown_seconds": 60,
        }).encode("utf-8")
        req_arm = urllib.request.Request(url_arm, data=arm_body, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req_arm, timeout=5.0) as res:
            assert res.status == 200
            arm_data = json.loads(res.read().decode("utf-8"))
            assert arm_data["status"] == "ok"
            pid = arm_data["pending_trade"]["pending_id"]

        # 9. Test Cancel Pending POST endpoint
        url_cancel = "http://127.0.0.1:8899/api/telegram/cancel_pending"
        cancel_body = json.dumps({
            "pending_id": pid,
            "reason": "Test cancel",
        }).encode("utf-8")
        req_cancel = urllib.request.Request(url_cancel, data=cancel_body, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req_cancel, timeout=5.0) as res:
            assert res.status == 200
            cancel_data = json.loads(res.read().decode("utf-8"))
            assert cancel_data["status"] == "ok"
            assert cancel_data["pending_id"] == pid

        # 10. Test Separate Tick Data Database endpoint
        url_ticks = "http://127.0.0.1:8899/api/ticks?symbol=NIFTY&limit=10"
        req_ticks = urllib.request.Request(url_ticks)
        with urllib.request.urlopen(req_ticks, timeout=5.0) as res:
            assert res.status == 200
            ticks_data = json.loads(res.read().decode("utf-8"))
            assert ticks_data["status"] == "ok"
            assert ticks_data["database"] == "data/market/market_ticks.db"
            assert "ticks" in ticks_data

        # 11. Test Separate Option Chain Database History endpoint
        url_oc_hist = "http://127.0.0.1:8899/api/option_chain/history?symbol=NIFTY&limit=5"
        req_oc_hist = urllib.request.Request(url_oc_hist)
        with urllib.request.urlopen(req_oc_hist, timeout=5.0) as res:
            assert res.status == 200
            oc_hist_data = json.loads(res.read().decode("utf-8"))
            assert oc_hist_data["status"] == "ok"
            assert oc_hist_data["database"] == "data/market/option_chain.db"
            assert "history" in oc_hist_data

        # 12. Test Candle Pattern Identifier GET & POST endpoints
        url_cp_get = "http://127.0.0.1:8899/api/chart/candle_patterns"
        with urllib.request.urlopen(urllib.request.Request(url_cp_get), timeout=5.0) as res:
            assert res.status == 200
            cp_meta = json.loads(res.read().decode("utf-8"))
            assert cp_meta["status"] == "ok"
            assert "3m" in cp_meta["timeframes"]
            assert cp_meta["selection_types"] == ["single", "double", "triple"]
            assert len(cp_meta["catalog"]) == 23

        cp_post_body = json.dumps({
            "timeframe": "15m",
            "trend_context": True,
            "selection_types": ["double", "triple"],
            "candles": [
                {"time": 1700000000, "open": 24420, "high": 24425, "low": 24395, "close": 24400, "volume": 12000},
                {"time": 1700000900, "open": 24400, "high": 24405, "low": 24375, "close": 24380, "volume": 12000},
                {"time": 1700001800, "open": 24380, "high": 24385, "low": 24355, "close": 24360, "volume": 12000},
                {"time": 1700002700, "open": 24358, "high": 24410, "low": 24356, "close": 24405, "volume": 18000},
            ],
        }).encode("utf-8")
        req_cp_post = urllib.request.Request(
            url_cp_get,
            data=cp_post_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_cp_post, timeout=5.0) as res:
            assert res.status == 200
            cp_res = json.loads(res.read().decode("utf-8"))
            assert cp_res["status"] == "ok"
            assert cp_res["timeframe"] == "15m"
            assert any(p["pattern_id"] == "BULLISH_ENGULFING" for p in cp_res["patterns"])

        # 12B. Test Adaptive Reaction Zones POST endpoint
        url_rz = "http://127.0.0.1:8899/api/chart/reaction_zones"
        rz_body = json.dumps({
            "symbol": "NIFTY_FUT",
            "timeframe": "5m",
            "candles": [
                {"time": 1700000000 + i * 300, "open": o, "high": h, "low": l, "close": c, "volume": 12000}
                for i, (o, h, l, c) in enumerate([
                    (26040, 26085, 26035, 26080),
                    (26080, 26125, 26075, 26120),
                    (26120, 26185, 26115, 26175),
                    (26175, 26230, 26170, 26220),
                    (26220, 26275, 26212, 26250),
                    (26250, 26264, 26225, 26234),
                    (26234, 26242, 26202, 26237),
                    (26237, 26265, 26235, 26256),
                    (26257, 26298, 26250, 26295),
                    (26296, 26300, 26280, 26296.5),
                    (26296.5, 26298, 26260, 26275),
                    (26275, 26281, 26232, 26232),
                    (26232, 26240, 26186, 26198),
                ])
            ],
            "structural_levels": [{"price": 26300.0, "label": "HTF High", "side": "RESISTANCE"}],
        }).encode("utf-8")
        req_rz = urllib.request.Request(
            url_rz,
            data=rz_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_rz, timeout=8.0) as res:
            assert res.status == 200
            rz_res = json.loads(res.read().decode("utf-8"))
            assert rz_res["status"] == "ok"
            assert any(z["blinking"] and z["confirmed_pattern"] == "Evening Star" for z in rz_res["confirmed_zones"])

        # 12C. Test Predictive Liquidity Radar POST endpoint
        url_lr = "http://127.0.0.1:8899/api/chart/liquidity_radar"
        lr_body = json.dumps({
            "symbol": "NIFTY_FUT",
            "timeframe": "5m",
            "candles": [
                {"time": 1700000000 + i * 300, "open": o, "high": h, "low": l, "close": c, "volume": 15000}
                for i, (o, h, l, c) in enumerate([
                    (25850, 25885, 25840, 25880),
                    (25880, 25920, 25860, 25910),
                    (25910, 25960, 25905, 25955),
                    (25955, 26000, 25950, 25985),
                    (25985, 25990, 25930, 25935),
                    (25935, 25940, 25870, 25880),
                    (25880, 25885, 25802, 25820),
                    (25820, 25890, 25818, 25885),
                    (25885, 25955, 25880, 25950),
                    (25950, 26004, 25945, 25980),
                    (25980, 25982, 25920, 25925),
                    (25925, 25930, 25860, 25870),
                    (25870, 25875, 25799, 25825),
                    (25825, 25890, 25820, 25880),
                    (25880, 25915, 25870, 25900),
                    (25900, 25902, 25845, 25850),
                    (25850, 25855, 25818, 25822),
                    (25822, 25838, 25785, 25835),
                ])
            ],
        }).encode("utf-8")
        req_lr = urllib.request.Request(
            url_lr,
            data=lr_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_lr, timeout=8.0) as res:
            assert res.status == 200
            lr_res = json.loads(res.read().decode("utf-8"))
            assert lr_res["status"] == "ok"
            assert lr_res["nearest_bsl"] is not None
            assert lr_res["latest_signal"] is not None
            assert lr_res["latest_signal"]["signal"] == "BUY"
            assert "prediction" in lr_res
            assert lr_res["prediction"]["up_bsl_prob"] + lr_res["prediction"]["down_ssl_prob"] == 100
            assert lr_res["prediction"]["up_bsl_prob"] > 50
            assert "accuracy_summary" in lr_res

        # 12D. Test Liquidity Radar Accuracy GET & POST endpoints
        with urllib.request.urlopen("http://127.0.0.1:8899/api/chart/liquidity_radar/accuracy?days=3650", timeout=5.0) as res:
            assert res.status == 200
            acc_res = json.loads(res.read().decode("utf-8"))
            assert acc_res["status"] == "ok"
            assert acc_res["overall"]["total"] >= 1
            assert "by_date" in acc_res

        req_audit = urllib.request.Request(
            "http://127.0.0.1:8899/api/chart/liquidity_radar/accuracy",
            data=json.dumps({"action": "clear"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_audit, timeout=5.0) as res:
            assert res.status == 200
            clr_res = json.loads(res.read().decode("utf-8"))
            assert clr_res["status"] == "ok"
            assert clr_res["report"]["overall"]["total"] == 0

        # 12E. Test Self-Improve GET & POST endpoints
        with urllib.request.urlopen("http://127.0.0.1:8899/api/chart/liquidity_radar/self_improve", timeout=5.0) as res:
            assert res.status == 200
            si_st = json.loads(res.read().decode("utf-8"))
            assert si_st["status"] == "ok"
            assert si_st["target_goal_pct"] == 80.0

        # 13. Test Multi-Timeframe CPR & S/R Levels GET & POST endpoints
        url_cpr = "http://127.0.0.1:8899/api/chart/cpr"
        with urllib.request.urlopen(urllib.request.Request(url_cpr), timeout=5.0) as res:
            assert res.status == 200
            cpr_meta = json.loads(res.read().decode("utf-8"))
            assert cpr_meta["status"] == "ok"
            assert cpr_meta["auto_mapping"]["5m"] == "daily"
            assert cpr_meta["auto_mapping"]["1d"] == "weekly"
            assert cpr_meta["auto_mapping"]["1w"] == "monthly"

        cpr_post_body = json.dumps({
            "timeframe": "15m",
            "cpr_period": "auto",
            "candles": [
                {"time": 1701402300, "open": 24100, "high": 24200, "low": 24000, "close": 24150},
                {"time": 1701488700, "open": 24160, "high": 24260, "low": 24120, "close": 24220},
            ],
        }).encode("utf-8")
        req_cpr_post = urllib.request.Request(
            url_cpr,
            data=cpr_post_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_cpr_post, timeout=5.0) as res:
            assert res.status == 200
            cpr_res = json.loads(res.read().decode("utf-8"))
            assert cpr_res["status"] == "ok"
            assert cpr_res["effective_period"] == "daily"
            assert cpr_res["current"]["tc"] >= cpr_res["current"]["pivot"] >= cpr_res["current"]["bc"]
            assert "r4" in cpr_res["current"] and "s4" in cpr_res["current"]

        # 14. Test Chart Layouts Save, List & Delete endpoints
        url_layouts = "http://127.0.0.1:8899/api/chart/layouts"
        save_layout_body = json.dumps({
            "name": "__test_layout_scalp_3m__",
            "layoutView": "single",
            "symbol": "NIFTY_FUT",
            "interval": "3m",
            "chartType": "candles",
            "indicators": {"cpr": True, "nextcpr": True, "ema20": True},
            "cprPrefs": {"periodMode": "auto", "showNext": True},
            "theme": "light",
        }).encode("utf-8")
        req_save_layout = urllib.request.Request(
            url_layouts,
            data=save_layout_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_save_layout, timeout=5.0) as res:
            assert res.status == 200
            save_res = json.loads(res.read().decode("utf-8"))
            assert save_res["status"] == "ok"
            saved_id = save_res["layout"]["id"]
            assert save_res["layout"]["interval"] == "3m"

        try:
            with urllib.request.urlopen(urllib.request.Request(url_layouts), timeout=5.0) as res:
                assert res.status == 200
                list_res = json.loads(res.read().decode("utf-8"))
                assert list_res["status"] == "ok"
                assert any(l["id"] == saved_id for l in list_res["layouts"])
        finally:
            req_del_layout = urllib.request.Request(
                "http://127.0.0.1:8899/api/chart/layouts/delete",
                data=json.dumps({"id": saved_id}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_del_layout, timeout=5.0) as res:
                assert res.status == 200
                del_res = json.loads(res.read().decode("utf-8"))
                assert del_res["status"] == "ok"
                assert del_res["deleted"] is True

        # 15. Test Dow Theory & Next Move Predict GET & POST endpoints
        url_dow = "http://127.0.0.1:8899/api/chart/dow_theory"
        with urllib.request.urlopen(urllib.request.Request(url_dow), timeout=5.0) as res:
            assert res.status == 200
            dow_meta = json.loads(res.read().decode("utf-8"))
            assert dow_meta["status"] == "ok"
            assert dow_meta["labels"] == ["HH", "HL", "LH", "LL"]
            assert "target_1" in dow_meta["prediction_fields"]

        dow_closes = [100, 108, 120, 132, 140, 134, 125, 115, 122, 135, 150, 162, 170, 160, 152, 145, 155, 168, 182, 195]
        dow_candles = [
            {
                "time": 1700000000 + i * 300,
                "open": dow_closes[i - 1] if i > 0 else 98,
                "high": c + 3,
                "low": c - 3,
                "close": c,
                "volume": 15000 if (i == 0 or c >= dow_closes[i - 1]) else 9000,
            }
            for i, c in enumerate(dow_closes)
        ]
        req_dow_post = urllib.request.Request(
            url_dow,
            data=json.dumps({"timeframe": "5m", "pivot_left": 2, "candles": dow_candles}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_dow_post, timeout=5.0) as res:
            assert res.status == 200
            dow_res = json.loads(res.read().decode("utf-8"))
            assert dow_res["status"] == "ok"
            assert dow_res["trend"] == "UPTREND"
            assert dow_res["next_move"]["target_1"] > dow_res["next_move"]["trigger_level"]

        # 16. Test Multi-Timeframe Auto Trendline GET & POST endpoints
        url_tl = "http://127.0.0.1:8899/api/chart/trendlines"
        with urllib.request.urlopen(urllib.request.Request(url_tl), timeout=5.0) as res:
            assert res.status == 200
            tl_meta = json.loads(res.read().decode("utf-8"))
            assert tl_meta["status"] == "ok"
            assert "auto_htf" in tl_meta["mtf_modes"]
            assert tl_meta["auto_htf_map"]["5m"] == "1h"

        req_tl_post = urllib.request.Request(
            url_tl,
            data=json.dumps({
                "timeframe": "5m",
                "pivot_len": 2,
                "predict_bars": 12,
                "mtf_mode": "auto_htf",
                "candles": dow_candles,
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_tl_post, timeout=5.0) as res:
            assert res.status == 200
            tl_res = json.loads(res.read().decode("utf-8"))
            assert tl_res["status"] == "ok"
            assert tl_res["resolved_htf"] == "1h"
            assert tl_res["support_line"] is not None
            assert tl_res["prediction"]["support_next_1"] is not None

        # 17. Test Option Strike Chart endpoint for NIFTY & BANKNIFTY strikes
        for strike_sym, exp_under, exp_strike, exp_type in [
            ("NIFTY_25800_CE", "NIFTY", 25800, "CE"),
            ("BANKNIFTY%2053000%20PE", "BANKNIFTY", 53000, "PE"),
        ]:
            url_strike = f"http://127.0.0.1:8899/api/chart/candles?symbol={strike_sym}&interval=5m"
            with urllib.request.urlopen(urllib.request.Request(url_strike), timeout=10.0) as res:
                assert res.status == 200
                st_res = json.loads(res.read().decode("utf-8"))
                assert st_res["status"] == "ok"
                assert st_res["is_option_strike"] is True
                assert st_res["underlying"] == exp_under
                assert st_res["strike"] == exp_strike
                assert st_res["option_type"] == exp_type
                assert len(st_res["candles"]) > 0
                assert st_res["option_meta"]["ltp"] > 0
    finally:
        DashboardHTTPRequestHandler.self_improver.stop_post_market_scheduler()
        DashboardHTTPRequestHandler.prediction_monitor = prev_mon
        DashboardHTTPRequestHandler.self_improver = prev_si
        server.shutdown()
        server.server_close()


def test_dashboard_live_bias_states():
    from datetime import datetime, timedelta, timezone
    from nifty_trader.market_data.bias_helpers import evaluate_pillar1_direction_bias

    ist = timezone(timedelta(hours=5, minutes=30))
    t0 = int(datetime(2026, 12, 3, 9, 15, tzinfo=ist).timestamp())
    pdh, pdl = 25929.0, 25659.3

    # Unconfirmed mid-range open (< 1H) with NEUTRAL 1H/15M -> SIDEWAYS
    mid_bars = [{"time": t0, "open": 25800.0, "high": 25810.0, "low": 25790.0, "close": 25805.0, "volume": 1000}]
    res_sw = evaluate_pillar1_direction_bias(pdh, pdl, mid_bars, [], [], now_ts=t0 + 300)
    assert res_sw["bias"] == "SIDEWAYS"

    # Open near PDH held below PDH in 15m -> BEARISH
    bear_bars = [
        {"time": t0, "open": 25870.0, "high": 25928.6, "low": 25855.0, "close": 25860.0, "volume": 1000},
        {"time": t0 + 300, "open": 25860.0, "high": 25880.0, "low": 25840.0, "close": 25850.0, "volume": 1000},
        {"time": t0 + 600, "open": 25850.0, "high": 25865.0, "low": 25820.0, "close": 25830.0, "volume": 1000},
    ]
    res_bear = evaluate_pillar1_direction_bias(pdh, pdl, bear_bars, [], [], now_ts=t0 + 900)
    assert res_bear["bias"] == "BEARISH"

    # Open > PDH held above PDH in 15m -> BULLISH
    bull_bars = [
        {"time": t0, "open": 25950.0, "high": 25980.0, "low": 25940.0, "close": 25970.0, "volume": 1000},
        {"time": t0 + 300, "open": 25970.0, "high": 25995.0, "low": 25960.0, "close": 25985.0, "volume": 1000},
        {"time": t0 + 600, "open": 25985.0, "high": 26010.0, "low": 25975.0, "close": 26000.0, "volume": 1000},
    ]
    res_bull = evaluate_pillar1_direction_bias(pdh, pdl, bull_bars, [], [], now_ts=t0 + 900)
    assert res_bull["bias"] == "BULLISH"


def test_parse_option_strike_symbol():
    from nifty_trader.market_data.option_chain_service import parse_option_strike_symbol

    p1 = parse_option_strike_symbol("NIFTY 25800 CE")
    assert p1 == {"underlying": "NIFTY", "strike": 25800, "option_type": "CE", "expiry": None, "canonical": "NIFTY_25800_CE"}

    p2 = parse_option_strike_symbol("BANKNIFTY_53000_PE|2026-12-08")
    assert p2 == {"underlying": "BANKNIFTY", "strike": 53000, "option_type": "PE", "expiry": "2026-12-08", "canonical": "BANKNIFTY_53000_PE"}

    p3 = parse_option_strike_symbol("NIFTY25950PE")
    assert p3["underlying"] == "NIFTY" and p3["strike"] == 25950 and p3["option_type"] == "PE"

    assert parse_option_strike_symbol("NIFTY_FUT") is None
    assert parse_option_strike_symbol("RELIANCE") is None
