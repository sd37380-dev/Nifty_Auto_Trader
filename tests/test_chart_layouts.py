"""Tests for ChartLayoutStore JSON persistence."""

from pathlib import Path
import pytest

from nifty_trader.features.chart_layouts import ChartLayoutStore


def test_chart_layout_store_save_list_update_delete(tmp_path: Path):
    store_file = tmp_path / "chart_layouts.json"
    store = ChartLayoutStore(store_file)

    assert store.list_layouts() == []

    saved = store.save_layout({
        "name": "Nifty 3m Scalp + Next CPR",
        "layoutView": "single",
        "symbol": "NIFTY_FUT",
        "interval": "3m",
        "chartType": "candles",
        "indicators": {"cpr": True, "nextcpr": True, "ema9": True},
        "cprPrefs": {"periodMode": "auto", "showNext": True},
        "theme": "light",
    })
    assert saved["name"] == "Nifty 3m Scalp + Next CPR"
    assert saved["layoutView"] == "single"
    assert saved["interval"] == "3m"
    assert saved["theme"] == "light"
    assert saved["id"]

    listed = store.list_layouts()
    assert len(listed) == 1
    assert listed[0]["id"] == saved["id"]

    # Updating by same name preserves ID and replaces settings
    updated = store.save_layout({
        "name": "Nifty 3m Scalp + Next CPR",
        "layoutView": "quad",
        "quadSymbols": ["NIFTY", "NIFTY_FUT", "BANKNIFTY", "BANKNIFTY_FUT"],
        "quadIntervals": ["3m", "5m", "15m", "1h"],
        "theme": "dark",
    })
    assert updated["id"] == saved["id"]
    assert updated["layoutView"] == "quad"
    assert updated["quadIntervals"] == ["3m", "5m", "15m", "1h"]
    assert len(store.list_layouts()) == 1

    fetched = store.get_layout(saved["id"])
    assert fetched is not None
    assert fetched["layoutView"] == "quad"

    assert store.delete_layout(saved["id"]) is True
    assert store.delete_layout(saved["id"]) is False
    assert store.list_layouts() == []


def test_chart_layout_store_requires_name(tmp_path: Path):
    store = ChartLayoutStore(tmp_path / "chart_layouts.json")
    with pytest.raises(ValueError):
        store.save_layout({"name": "   "})
