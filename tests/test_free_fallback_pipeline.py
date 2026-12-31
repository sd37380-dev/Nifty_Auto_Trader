import json
import os
from pathlib import Path
from unittest.mock import patch
import pytest

from nifty_trader.market_data.free_fallback import (
    FreeMarketDataFallback,
    is_free_fallback_enabled,
)
from nifty_trader.market_data.option_chain_service import NSEOptionChainService


SAMPLE_NSE_RAW = {
    "records": {
        "underlyingValue": 24210.5,
        "expiryDates": ["07-Jan-2027", "14-Jan-2027", "21-Jan-2027", "28-Jan-2027"],
        "data": [
            {
                "strikePrice": 24100,
                "expiryDate": "07-Jan-2027",
                "CE": {"lastPrice": 180.0, "change": 12.0, "openInterest": 50000, "changeinOpenInterest": 2000, "totalTradedVolume": 10000, "impliedVolatility": 13.5, "bidprice": 179.5, "askPrice": 180.5},
                "PE": {"lastPrice": 55.0, "change": -8.0, "openInterest": 140000, "changeinOpenInterest": 9000, "totalTradedVolume": 22000, "impliedVolatility": 14.2, "bidprice": 54.5, "askPrice": 55.5},
            },
            {
                "strikePrice": 24200,
                "expiryDate": "07-Jan-2027",
                "CE": {"lastPrice": 110.0, "change": 5.0, "openInterest": 90000, "changeinOpenInterest": 4000, "totalTradedVolume": 35000, "impliedVolatility": 13.0, "bidprice": 109.5, "askPrice": 110.5},
                "PE": {"lastPrice": 95.0, "change": -4.0, "openInterest": 110000, "changeinOpenInterest": 6000, "totalTradedVolume": 32000, "impliedVolatility": 13.8, "bidprice": 94.5, "askPrice": 95.5},
            },
            {
                "strikePrice": 24300,
                "expiryDate": "07-Jan-2027",
                "CE": {"lastPrice": 60.0, "change": -3.0, "openInterest": 160000, "changeinOpenInterest": 11000, "totalTradedVolume": 28000, "impliedVolatility": 12.8, "bidprice": 59.5, "askPrice": 60.5},
                "PE": {"lastPrice": 155.0, "change": 10.0, "openInterest": 40000, "changeinOpenInterest": 1000, "totalTradedVolume": 9000, "impliedVolatility": 14.5, "bidprice": 154.5, "askPrice": 155.5},
            },
            {
                "strikePrice": 24200,
                "expiryDate": "14-Jan-2027",
                "CE": {"lastPrice": 175.0, "change": 2.0, "openInterest": 25000, "changeinOpenInterest": 500, "totalTradedVolume": 4000, "impliedVolatility": 14.0, "bidprice": 174.0, "askPrice": 176.0},
                "PE": {"lastPrice": 160.0, "change": -1.0, "openInterest": 30000, "changeinOpenInterest": 800, "totalTradedVolume": 4500, "impliedVolatility": 14.3, "bidprice": 159.0, "askPrice": 161.0},
            },
        ],
    }
}

SAMPLE_NIFTYTRADER_RAW = {
    "index_close": 52120.0,
    "opExpiryDates": ["2027-01-28", "2027-02-25"],
    "opDatas": [
        {
            "strike_price": 52000,
            "expiry_date": "2027-01-28",
            "calls_ltp": 620.0,
            "calls_net_change": 25.0,
            "calls_oi": 40000,
            "calls_change_oi": 3000,
            "calls_volume": 8000,
            "calls_iv": 15.2,
            "calls_bid_price": 619.0,
            "calls_offer_price": 621.0,
            "puts_ltp": 380.0,
            "puts_net_change": -18.0,
            "puts_oi": 95000,
            "puts_change_oi": 7000,
            "puts_volume": 12000,
            "puts_iv": 15.8,
            "puts_bid_price": 379.0,
            "puts_offer_price": 381.0,
        },
        {
            "strike_price": 52100,
            "expiry_date": "2027-01-28",
            "calls_ltp": 540.0,
            "calls_net_change": 15.0,
            "calls_oi": 55000,
            "calls_change_oi": 4500,
            "calls_volume": 15000,
            "calls_iv": 15.0,
            "calls_bid_price": 539.0,
            "calls_offer_price": 541.0,
            "puts_ltp": 460.0,
            "puts_net_change": -10.0,
            "puts_oi": 65000,
            "puts_change_oi": 2000,
            "puts_volume": 14000,
            "puts_iv": 15.4,
            "puts_bid_price": 459.0,
            "puts_offer_price": 461.0,
        },
    ],
}


def test_is_free_fallback_enabled_flag():
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("FREE_MARKET_DATA_FALLBACK", None)
        assert is_free_fallback_enabled() is True
    for val in ("0", "false", "no", "off"):
        with patch.dict(os.environ, {"FREE_MARKET_DATA_FALLBACK": val}):
            assert is_free_fallback_enabled() is False
    with patch.dict(os.environ, {"FREE_MARKET_DATA_FALLBACK": "1"}):
        assert is_free_fallback_enabled() is True


def test_parse_nse_option_chain_and_expiry_filter(tmp_path: Path):
    svc = FreeMarketDataFallback(root_dir=tmp_path)
    parsed = svc.parse_nse_option_chain(SAMPLE_NSE_RAW, "NIFTY")
    assert parsed is not None
    assert parsed["symbol"] == "NIFTY"
    assert parsed["spot_price"] == 24210.5
    assert parsed["atm_strike"] == 24200
    assert parsed["expiry"] == "2027-01-07"
    assert parsed["expiry_dates"] == ["2027-01-07", "2027-01-14", "2027-01-21", "2027-01-28"]
    assert len(parsed["strikes"]) == 3
    assert parsed["total_call_oi"] == 300000
    assert parsed["total_put_oi"] == 290000
    assert parsed["pcr"] == 0.97
    assert parsed["max_call_oi_strike"] == 24300
    assert parsed["max_put_oi_strike"] == 24100
    assert parsed["is_fallback"] is True
    assert parsed["is_stale"] is False
    assert "NSE India Public API" in parsed["data_source"]

    # Filter to week 2 expiry
    parsed_w2 = svc.parse_nse_option_chain(SAMPLE_NSE_RAW, "NIFTY", expiry="2027-01-14")
    assert parsed_w2 is not None
    assert parsed_w2["expiry"] == "2027-01-14"
    assert len(parsed_w2["strikes"]) == 1


def test_parse_niftytrader_option_chain_banknifty(tmp_path: Path):
    svc = FreeMarketDataFallback(root_dir=tmp_path)
    parsed = svc.parse_niftytrader_option_chain(SAMPLE_NIFTYTRADER_RAW, "BANKNIFTY")
    assert parsed is not None
    assert parsed["symbol"] == "BANKNIFTY"
    assert parsed["atm_strike"] == 52100
    assert parsed["lot_size"] == 30
    assert parsed["expiry"] == "2027-01-28"
    assert len(parsed["strikes"]) == 2
    assert parsed["pcr"] == round(160000 / 95000, 2)
    assert parsed["pcr_bias"] == "BULLISH"
    assert "NiftyTrader Web API" in parsed["data_source"]


def test_option_chain_fallback_order_and_cache(tmp_path: Path):
    # Create local cached JSON snapshot for last-resort fallback
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "nifty_option_chain.json").write_text(json.dumps(SAMPLE_NSE_RAW), encoding="utf-8")

    svc = FreeMarketDataFallback(root_dir=tmp_path)

    # 1. NSE fails -> NiftyTrader succeeds
    with patch.object(svc, "fetch_option_chain_nse", return_value=None):
        nt_chain = svc.parse_niftytrader_option_chain(SAMPLE_NIFTYTRADER_RAW, "NIFTY")
        with patch.object(svc, "fetch_option_chain_niftytrader", return_value=nt_chain):
            res = svc.get_option_chain("NIFTY", force_refresh=True)
            assert res is not None
            assert "NiftyTrader" in res["data_source"]
            assert res["is_stale"] is False

    # 2. Both live free APIs fail -> local cached snapshot used (marked stale)
    with patch.object(svc, "fetch_option_chain_nse", return_value=None):
        with patch.object(svc, "fetch_option_chain_niftytrader", return_value=None):
            res_stale = svc.get_option_chain("NIFTY", force_refresh=True)
            assert res_stale is not None
            assert res_stale["is_stale"] is True
            assert "Local Cached Snapshot" in res_stale["data_source"]


def test_get_spots_tradingview_then_yahoo(tmp_path: Path):
    svc = FreeMarketDataFallback(root_dir=tmp_path)
    tv_partial = {
        "NIFTY 50": {"symbol": "NIFTY 50", "spot_price": 24200.0, "source": "TRADINGVIEW_SCANNER (Free Fallback)"}
    }
    yf_data = {
        "NIFTY 50": {"symbol": "NIFTY 50", "spot_price": 24198.0, "source": "YAHOO_FINANCE (Free Fallback)"},
        "BANKNIFTY": {"symbol": "BANKNIFTY", "spot_price": 52100.0, "source": "YAHOO_FINANCE (Free Fallback)"},
    }
    with patch.object(svc, "fetch_spot_tradingview", return_value=tv_partial):
        with patch.object(svc, "fetch_spot_yahoo", return_value=yf_data):
            spots = svc.get_spots(force_refresh=True)
            # TradingView kept for NIFTY, Yahoo fills missing BANKNIFTY
            assert spots["NIFTY 50"]["source"].startswith("TRADINGVIEW")
            assert spots["BANKNIFTY"]["source"].startswith("YAHOO")


def test_option_chain_service_falls_back_when_dhan_disconnected(tmp_path: Path):
    ocs = NSEOptionChainService(root_dir=tmp_path)
    fb = FreeMarketDataFallback(root_dir=tmp_path)
    mock_fb_chain = fb.parse_nse_option_chain(SAMPLE_NSE_RAW, "NIFTY")

    with patch.dict(os.environ, {"FREE_MARKET_DATA_FALLBACK": "1"}):
        with patch.object(ocs, "_get_credentials", return_value=("", "")):
            with patch.object(ocs, "_persist_to_dedicated_db"):
                with patch(
                    "nifty_trader.market_data.free_fallback.get_free_fallback_service",
                    return_value=fb,
                ):
                    with patch.object(fb, "get_option_chain", return_value=mock_fb_chain):
                        chain = ocs.get_option_chain("NIFTY", force_refresh=True)
                        assert chain["is_fallback"] is True
                        assert "NSE India Public API" in chain["data_source"]
                        assert len(chain["strikes"]) == 3
                        assert chain["expiry"] == "2027-01-07"

                        next_exp = ocs.get_next_expiries("NIFTY", count=2, force_refresh=True)
                        assert next_exp["status"] == "ok"
                        assert next_exp["is_fallback"] is True
                        assert len(next_exp["chains"]) == 2
