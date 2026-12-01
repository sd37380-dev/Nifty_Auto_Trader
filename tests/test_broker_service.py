"""
Unit tests for BrokerService and real-time Dhan endpoints.
"""

from pathlib import Path
from nifty_trader.execution.broker_service import BrokerService, get_broker_service


def test_broker_service_singleton():
    bs1 = get_broker_service()
    bs2 = get_broker_service()
    assert bs1 is bs2


def test_broker_service_paper_defaults():
    bs = BrokerService(root_dir=Path(__file__).resolve().parent.parent)
    # When credentials are not set or mock:
    pos_data = bs.get_broker_positions()
    assert "positions" in pos_data
    assert isinstance(pos_data["positions"], list)

    ord_data = bs.get_broker_orders()
    assert "orders" in ord_data
    assert isinstance(ord_data["orders"], list)

    funds_data = bs.get_broker_funds()
    assert "availMargin" in funds_data

    # Test trading mode switching
    res_live = bs.set_trading_mode("LIVE")
    assert res_live["trading_mode"] == "LIVE"
    res_paper = bs.set_trading_mode("PAPER")
    assert res_paper["trading_mode"] == "PAPER"
    assert bs.trading_mode == "PAPER"


def test_broker_service_cloud_hydration_and_sync(tmp_path: Path, monkeypatch):
    from unittest.mock import MagicMock, patch

    monkeypatch.setenv("DHAN_CLIENT_ID", "")
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", "")
    bs = BrokerService(root_dir=tmp_path)

    mock_supa = MagicMock()
    mock_supa.is_configured = True
    mock_supa.fetch_broker_credentials.return_value = {
        "client_id": "1100998877",
        "access_token": "tok_cloud_1234567890abcdef",
        "trading_mode": "PAPER",
    }

    with patch("nifty_trader.core.supabase_adapter.get_supabase_adapter", return_value=mock_supa):
        hydrated = bs.hydrate_from_cloud(force=True)
        assert hydrated is True
        assert bs.dhan_client_id == "1100998877"
        assert bs.dhan_access_token == "tok_cloud_1234567890abcdef"

        with patch.object(bs, "verify_credentials", return_value={"authenticated": True, "message": "OK"}):
            bs.set_credentials("1100998877", "tok_local_new_1234567890")
            mock_supa.sync_broker_credentials.assert_called_once_with(
                "1100998877", "tok_local_new_1234567890", bs.trading_mode
            )
            # Updating only token (blank client_id) preserves fixed client_id
            bs.set_credentials("", "tok_daily_refresh_1234567890")
            assert bs.dhan_client_id == "1100998877"
            assert bs.dhan_access_token == "tok_daily_refresh_1234567890"
