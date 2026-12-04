from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, PropertyMock, patch
import pytest
from nifty_trader.market_data.dhan_futures_service import (
    DhanFuturesService,
    DHAN_SECURITY_MAP,
    resample_candles_to_4h,
    resample_daily_to_weekly,
)

IST = timezone(timedelta(hours=5, minutes=30))


def test_dhan_security_id_mapping():
    assert "NIFTY" in DHAN_SECURITY_MAP
    assert DHAN_SECURITY_MAP["NIFTY"][0] == "13"
    assert DHAN_SECURITY_MAP["BANKNIFTY"][0] == "25"
    assert DHAN_SECURITY_MAP["HDFCBANK"][0] == "1333"
    assert DHAN_SECURITY_MAP["RELIANCE"][0] == "2885"
    assert DHAN_SECURITY_MAP["NIFTY_FUT"][0] == "49557" or DHAN_SECURITY_MAP["NIFTY_FUT"][0] == "58875"


def test_dhan_futures_symbol_resolver():
    dfs = DhanFuturesService.get_instance()
    res = dfs.resolve_future_symbol("NIFTY FUT")
    assert res == ("NIFTY_FUT", "NIFTY")

    res_bn = dfs.resolve_future_symbol("BANKNIFTY1!")
    assert res_bn == ("BANKNIFTY_FUT", "BANKNIFTY")


def test_fetch_dhan_candles_unconfigured():
    dfs = DhanFuturesService()
    with patch.object(DhanFuturesService, "is_configured", new_callable=PropertyMock, return_value=False):
        res = dfs.fetch_dhan_candles("NIFTY", interval="5m", range_str="5d")
        assert res is None


def test_resample_candles_to_4h_ist_session():
    def ts(h, m):
        return int(datetime(2026, 12, 4, h, m, tzinfo=IST).timestamp())

    hourly = [
        {"time": ts(9, 15), "open": 100, "high": 110, "low": 95, "close": 105, "volume": 1000, "oi": 50},
        {"time": ts(10, 15), "open": 105, "high": 115, "low": 102, "close": 112, "volume": 1200, "oi": 55},
        {"time": ts(11, 15), "open": 112, "high": 118, "low": 108, "close": 109, "volume": 800, "oi": 60},
        {"time": ts(12, 15), "open": 109, "high": 114, "low": 104, "close": 113, "volume": 900, "oi": 65},
        {"time": ts(13, 15), "open": 113, "high": 125, "low": 111, "close": 120, "volume": 1500, "oi": 70},
        {"time": ts(14, 15), "open": 120, "high": 122, "low": 115, "close": 118, "volume": 1100, "oi": 75},
        # Flat post-market placeholder tick should be skipped
        {"time": ts(20, 15), "open": 118, "high": 118, "low": 118, "close": 118, "volume": 0, "oi": 0},
    ]

    bars = resample_candles_to_4h(hourly, align_ist_market=True)
    assert len(bars) == 2
    assert bars[0]["time"] == ts(9, 15)
    assert bars[0]["open"] == 100.0
    assert bars[0]["high"] == 118.0
    assert bars[0]["low"] == 95.0
    assert bars[0]["close"] == 113.0
    assert bars[0]["volume"] == 3900
    assert bars[0]["oi"] == 65

    assert bars[1]["time"] == ts(13, 15)
    assert bars[1]["open"] == 113.0
    assert bars[1]["high"] == 125.0
    assert bars[1]["low"] == 111.0
    assert bars[1]["close"] == 118.0
    assert bars[1]["volume"] == 2600
    assert bars[1]["oi"] == 75


def test_resample_daily_to_weekly():
    def day_ts(y, m, d):
        return int(datetime(y, m, d, 0, 0, tzinfo=IST).timestamp())

    daily = [
        {"time": day_ts(2026, 11, 23), "open": 25000, "high": 25200, "low": 24900, "close": 25100, "volume": 100, "oi": 10},
        {"time": day_ts(2026, 11, 24), "open": 25100, "high": 25350, "low": 25050, "close": 25300, "volume": 200, "oi": 20},
        {"time": day_ts(2026, 11, 30), "open": 25300, "high": 25500, "low": 25250, "close": 25450, "volume": 300, "oi": 30},
        {"time": day_ts(2026, 12, 1), "open": 25450, "high": 25600, "low": 25400, "close": 25550, "volume": 400, "oi": 40},
    ]

    weekly = resample_daily_to_weekly(daily)
    assert len(weekly) == 2
    assert weekly[0]["open"] == 25000.0
    assert weekly[0]["high"] == 25350.0
    assert weekly[0]["low"] == 24900.0
    assert weekly[0]["close"] == 25300.0
    assert weekly[0]["volume"] == 300
    assert weekly[0]["oi"] == 20

    assert weekly[1]["open"] == 25300.0
    assert weekly[1]["high"] == 25600.0
    assert weekly[1]["low"] == 25250.0
    assert weekly[1]["close"] == 25550.0
    assert weekly[1]["volume"] == 700
    assert weekly[1]["oi"] == 40


def test_fetch_dhan_candles_4h_and_1w_and_futures_delegation():
    dfs = DhanFuturesService()
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    t0 = int(datetime(2026, 12, 4, 9, 15, tzinfo=IST).timestamp())
    mock_resp.json.return_value = {
        "open": [100.0, 102.0, 104.0, 106.0, 108.0],
        "high": [103.0, 105.0, 107.0, 109.0, 112.0],
        "low": [99.0, 101.0, 103.0, 105.0, 107.0],
        "close": [102.0, 104.0, 106.0, 108.0, 111.0],
        "volume": [10, 20, 30, 40, 50],
        "timestamp": [t0, t0 + 3600, t0 + 7200, t0 + 10800, t0 + 14400],
        "open_interest": [1, 2, 3, 4, 5],
    }

    with (
        patch.object(DhanFuturesService, "is_configured", new_callable=PropertyMock, return_value=True),
        patch.object(DhanFuturesService, "client_id", new_callable=PropertyMock, return_value="cid"),
        patch.object(DhanFuturesService, "access_token", new_callable=PropertyMock, return_value="tok" * 10),
        patch("httpx.post", return_value=mock_resp) as post_mock,
    ):
        res_4h = dfs.fetch_dhan_candles("NIFTY", interval="4h", range_str="3mo")
        assert res_4h is not None
        assert post_mock.call_args.kwargs["json"]["interval"] == "60"
        assert len(res_4h["candles"]) == 2

        fut_1d = dfs.get_futures_candles("NIFTY_FUT", interval="1d", range_str="2y")
        assert fut_1d["status"] == "ok"
        assert "/v2/charts/historical" in post_mock.call_args.args[0] or "/v2/charts/intraday" in post_mock.call_args.args[0]


def test_fetch_dhan_candles_1d_appends_today_session_when_historical_lags():
    dfs = DhanFuturesService()
    prev_day_ts = int(datetime(2026, 12, 3, 0, 0, tzinfo=IST).timestamp())
    today_915 = int(datetime(2026, 12, 4, 9, 15, tzinfo=IST).timestamp())
    today_1515 = int(datetime(2026, 12, 4, 15, 15, tzinfo=IST).timestamp())
    today_2015 = int(datetime(2026, 12, 4, 20, 15, tzinfo=IST).timestamp())

    hist_resp = MagicMock()
    hist_resp.status_code = 200
    hist_resp.json.return_value = {
        "open": [25779.85],
        "high": [25820.0],
        "low": [25480.75],
        "close": [25648.5],
        "volume": [302933178],
        "timestamp": [prev_day_ts],
        "open_interest": [0],
    }

    intraday_resp = MagicMock()
    intraday_resp.status_code = 200
    intraday_resp.json.return_value = {
        "open": [25677.65, 25715.0, 25698.9],
        "high": [25802.65, 25749.0, 25698.9],
        "low": [25457.15, 25670.7, 25698.9],
        "close": [25715.0, 25698.9, 25698.9],
        "volume": [100000, 50000, 0],
        "timestamp": [today_915, today_1515, today_2015],
        "open_interest": [0, 0, 0],
    }

    def fake_post(url, **kwargs):
        return hist_resp if "/v2/charts/historical" in url else intraday_resp

    fake_now = datetime(2026, 12, 4, 21, 15, tzinfo=IST)
    with (
        patch.object(DhanFuturesService, "is_configured", new_callable=PropertyMock, return_value=True),
        patch.object(DhanFuturesService, "client_id", new_callable=PropertyMock, return_value="cid"),
        patch.object(DhanFuturesService, "access_token", new_callable=PropertyMock, return_value="tok" * 10),
        patch("httpx.post", side_effect=fake_post),
        patch("nifty_trader.market_data.dhan_futures_service.datetime") as dt_mock,
    ):
        dt_mock.now.return_value = fake_now
        dt_mock.fromtimestamp.side_effect = datetime.fromtimestamp
        dt_mock.side_effect = datetime

        res_1d = dfs.fetch_dhan_candles("NIFTY", interval="1d", range_str="2y")
        assert res_1d is not None
        assert len(res_1d["candles"]) == 2
        today_bar = res_1d["candles"][-1]
        assert datetime.fromtimestamp(today_bar["time"], tz=IST).strftime("%Y-%m-%d") == "2026-12-04"
        assert today_bar["open"] == 25677.65
        assert today_bar["high"] == 25802.65
        assert today_bar["low"] == 25457.15
        assert today_bar["close"] == 25698.9
        assert today_bar["volume"] == 150000
