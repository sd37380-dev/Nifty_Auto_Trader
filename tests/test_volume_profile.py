"""
Unit and Integration Tests for the Institutional Volume Profile Tool.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from nifty_trader.features.volume_profile import (
    VolumeProfileCalculator,
    VolumeProfileResult,
    generate_demo_bars,
)
from scripts import volume_profile_tool


def test_overlap_volume_conservation_and_value_area():
    df = generate_demo_bars(symbol="NIFTY", bars=75, base_price=24500.0, seed=10)
    calc = VolumeProfileCalculator(num_bins=30, value_area_pct=0.70, method="overlap")
    res = calc.compute(df, symbol="NIFTY", session_label="TEST")

    assert isinstance(res, VolumeProfileResult)
    assert res.bars_count == 75
    assert len(res.bins) == 30

    raw_vol = float(df["volume"].sum())
    bin_vol_sum = sum(b.total_volume for b in res.bins)
    assert abs(bin_vol_sum - raw_vol) < 5.0  # rounding tolerance across 30 bins

    buy_sum = sum(b.buy_volume for b in res.bins)
    sell_sum = sum(b.sell_volume for b in res.bins)
    assert abs((buy_sum + sell_sum) - raw_vol) < 10.0

    # Value area invariant
    assert res.val <= res.poc <= res.vah
    assert res.va_volume_pct >= 0.70
    assert sum(1 for b in res.bins if b.is_poc) == 1
    assert len(res.developing_poc) == 75
    assert res.vwap > 0


def test_typical_method_and_tick_size():
    df = generate_demo_bars(symbol="BANKNIFTY", bars=60, base_price=52400.0, seed=21)
    calc = VolumeProfileCalculator(tick_size=25.0, value_area_pct=0.70, method="typical")
    res = calc.compute(df, symbol="BANKNIFTY")

    assert res.method == "typical"
    assert res.bin_size == pytest.approx(25.0, rel=1e-3)
    assert res.val <= res.poc <= res.vah
    assert res.va_volume_pct >= 0.70
    assert abs(sum(b.total_volume for b in res.bins) - float(df["volume"].sum())) < 5.0


def test_multi_session_split():
    ist = timezone(timedelta(hours=5, minutes=30))
    d1 = generate_demo_bars(bars=30, base_price=24500.0, seed=1)
    d2 = generate_demo_bars(bars=30, base_price=24650.0, seed=2)
    d2["timestamp"] = [datetime(2026, 12, 27, 9, 15, tzinfo=ist) + timedelta(minutes=5 * i) for i in range(30)]
    combined = pd.concat([d1, d2], ignore_index=True)

    calc = VolumeProfileCalculator(num_bins=20)
    by_day = calc.compute_by_session(combined, symbol="NIFTY")

    assert sorted(by_day.keys()) == ["2026-12-26", "2026-12-27"]
    assert by_day["2026-12-26"].bars_count == 30
    assert by_day["2026-12-27"].bars_count == 30


def test_edge_cases_empty_and_flat_bars():
    calc = VolumeProfileCalculator(num_bins=12)
    empty_res = calc.compute(pd.DataFrame(), symbol="NIFTY")
    assert empty_res.bars_count == 0
    assert empty_res.poc == 0.0

    flat_df = pd.DataFrame(
        [
            {"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 500},
            {"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 700},
        ]
    )
    flat_res = calc.compute(flat_df, symbol="FLAT")
    assert flat_res.poc == pytest.approx(100.0, abs=1e-2)
    assert flat_res.total_volume == pytest.approx(1200.0, abs=1e-2)


def test_exports_and_cli_demo(tmp_path: Path):
    exit_code = volume_profile_tool.main(
        [
            "--demo",
            "--symbol",
            "NIFTY",
            "--bins",
            "20",
            "--out-dir",
            str(tmp_path),
            "--png",
            "--html",
            "--json-out",
            "--csv-out",
        ]
    )
    assert exit_code == 0

    pngs = list(tmp_path.glob("*.png"))
    htmls = list(tmp_path.glob("*.html"))
    jsons = list(tmp_path.glob("*.json"))
    csvs = list(tmp_path.glob("*.csv"))
    assert len(pngs) == 1 and pngs[0].stat().st_size > 10_000
    assert len(htmls) == 1 and "Horizontal Volume Distribution" in htmls[0].read_text(encoding="utf-8")
    assert len(jsons) == 1 and '"poc"' in jsons[0].read_text(encoding="utf-8")
    assert len(csvs) == 1 and len(pd.read_csv(csvs[0])) == 20
