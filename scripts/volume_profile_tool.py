"""
CLI Volume Profile Tool for NIFTY / BANKNIFTY / custom OHLCV datasets.

Usage examples:
  # Quick demo run (generates summary, PNG chart, HTML interactive report, JSON & CSV)
  python scripts/volume_profile_tool.py --demo --symbol NIFTY --png --html --json-out --csv-out

  # Analyze your own CSV file with 40 price bins and 70% value area
  python scripts/volume_profile_tool.py --csv path/to/ohlcv.csv --symbol BANKNIFTY --bins 40 --png --html

  # Analyze JSON candle array using fixed tick size of 5 points
  python scripts/volume_profile_tool.py --json path/to/candles.json --tick-size 5.0 --method overlap
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Optional

import pandas as pd

# Ensure repo root is importable when run directly as a script
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from nifty_trader.features.volume_profile import (
    VolumeProfileCalculator,
    VolumeProfileResult,
    _normalize_bars_to_df,
    generate_demo_bars,
)


def _load_input_df(args: argparse.Namespace) -> pd.DataFrame:
    if args.demo:
        base_price = 52400.0 if args.symbol.upper() == "BANKNIFTY" else 24500.0
        return generate_demo_bars(symbol=args.symbol, bars=args.demo_bars, base_price=base_price)

    if args.csv:
        csv_path = Path(args.csv)
        if not csv_path.exists():
            raise FileNotFoundError(f"CSV file not found: {csv_path}")
        return _normalize_bars_to_df(pd.read_csv(csv_path))

    if args.json:
        json_path = Path(args.json)
        if not json_path.exists():
            raise FileNotFoundError(f"JSON file not found: {json_path}")
        raw = json.loads(json_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for key in ("candles", "bars", "data", "rows"):
                if isinstance(raw.get(key), list):
                    raw = raw[key]
                    break
        if not isinstance(raw, list):
            raise ValueError("JSON input must be a list of OHLCV records or contain a 'candles'/'data' list.")
        return _normalize_bars_to_df(raw)

    raise ValueError("Provide one input source: --csv, --json, or --demo")


def _print_summary(result: VolumeProfileResult) -> None:
    print("=" * 72)
    print(f" VOLUME PROFILE SUMMARY | {result.symbol} ({result.session_label})")
    print("=" * 72)
    print(f"  Method / Bars   : {result.method} | {result.bars_count} bars | Bin Size: {result.bin_size:.2f}")
    print(f"  Total Volume    : {result.total_volume:,.0f} (Buy: {result.total_buy_volume:,.0f} | Sell: {result.total_sell_volume:,.0f})")
    print(f"  Net Delta       : {result.net_delta:+,.0f}")
    print(f"  Range           : {result.price_low:,.2f}  -->  {result.price_high:,.2f}")
    print(f"  Spot / Close    : {result.last_close:,.2f}")
    print(f"  POC             : {result.poc:,.2f} (Vol: {result.poc_volume:,.0f})")
    print(f"  Value Area ({int(result.value_area_pct * 100)}%) : {result.val:,.2f}  --  {result.vah:,.2f} (Covered: {result.va_volume_pct * 100:.2f}%)")
    print(f"  Session VWAP    : {result.vwap:,.2f}")
    print(f"  Profile Shape   : {result.profile_shape}")
    print(f"  Location        : {result.price_location} ({result.distance_from_poc:+.2f} pts from POC)")
    print(f"  Pillar 2 Bias   : {result.pillar2_bias}")
    if result.hvn_nodes:
        print(f"  HVN Levels      : {', '.join(f'{n.price:,.2f} ({n.pct_of_poc:.0f}%)' for n in result.hvn_nodes)}")
    if result.lvn_nodes:
        print(f"  LVN Levels      : {', '.join(f'{n.price:,.2f} ({n.pct_of_poc:.0f}%)' for n in result.lvn_nodes)}")
    print("-" * 72)

    # Compact ASCII histogram
    max_vol = max((b.total_volume for b in result.bins), default=1.0) or 1.0
    width = 34
    for b in reversed(result.bins):
        bar_len = int(round((b.total_volume / max_vol) * width))
        fill_char = "#" if b.is_poc else ("=" if b.in_value_area else "-")
        tag = "  <-- POC" if b.is_poc else ("  [VA]" if b.in_value_area else "")
        print(f"  {b.price_mid:9,.2f} | {fill_char * bar_len:<{width}} | {b.total_volume:9,.0f}{tag}")
    print("=" * 72)


def _export_outputs(
    calc: VolumeProfileCalculator,
    df: pd.DataFrame,
    result: VolumeProfileResult,
    out_dir: Path,
    args: argparse.Namespace,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = f"{result.symbol.lower()}_{result.session_label.lower().replace(' ', '_').replace(':', '')}"

    if args.png:
        png_path = out_dir / f"{slug}_volume_profile.png"
        calc.plot_volume_profile(df, result, png_path)
        print(f"[PNG]  Saved chart: {png_path}")

    if args.html:
        html_path = out_dir / f"{slug}_volume_profile.html"
        calc.export_html_report(result, html_path)
        print(f"[HTML] Saved interactive report: {html_path}")

    if args.json_out:
        json_path = out_dir / f"{slug}_volume_profile.json"
        json_path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
        print(f"[JSON] Saved data: {json_path}")

    if args.csv_out:
        csv_path = out_dir / f"{slug}_volume_profile_bins.csv"
        pd.DataFrame([b.model_dump() for b in result.bins]).to_csv(csv_path, index=False)
        print(f"[CSV]  Saved bins: {csv_path}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Institutional Volume Profile Tool")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--csv", type=str, help="Path to OHLCV CSV file")
    src.add_argument("--json", type=str, help="Path to OHLCV JSON file")
    src.add_argument("--demo", action="store_true", help="Run using deterministic synthetic intraday bars")

    parser.add_argument("--symbol", type=str, default="NIFTY", help="Instrument symbol (default: NIFTY)")
    parser.add_argument("--demo-bars", type=int, default=75, help="Number of bars for --demo mode")
    parser.add_argument("--bins", type=int, default=28, help="Number of price bins (default: 28)")
    parser.add_argument("--tick-size", type=float, default=None, help="Fixed price bin width (overrides --bins)")
    parser.add_argument("--value-area", type=float, default=0.70, help="Value area fraction (default: 0.70)")
    parser.add_argument("--method", choices=["overlap", "typical"], default="overlap", help="Volume distribution method")
    parser.add_argument(
        "--session",
        choices=["composite", "latest", "all"],
        default="latest",
        help="Analyze latest session, composite window, or every day separately",
    )
    parser.add_argument("--out-dir", type=str, default="reports/volume_profile", help="Directory for exported artifacts")
    parser.add_argument("--png", action="store_true", help="Export dark-navy Matplotlib PNG chart")
    parser.add_argument("--html", action="store_true", help="Export standalone interactive HTML report")
    parser.add_argument("--json-out", action="store_true", help="Export full result JSON")
    parser.add_argument("--csv-out", action="store_true", help="Export bin table CSV")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    df = _load_input_df(args)
    calc = VolumeProfileCalculator(
        num_bins=args.bins,
        tick_size=args.tick_size,
        value_area_pct=args.value_area,
        method=args.method,
    )
    out_dir = Path(args.out_dir)

    if args.session == "composite":
        res = calc.compute(df, symbol=args.symbol, session_label="COMPOSITE")
        _print_summary(res)
        _export_outputs(calc, df, res, out_dir, args)
        return 0

    sessions = calc.compute_by_session(df, symbol=args.symbol)
    if not sessions:
        print("No valid OHLCV bars found.")
        return 1

    if args.session == "latest":
        last_day = sorted(sessions.keys())[-1]
        sub_df = df[df["timestamp"].dt.strftime("%Y-%m-%d") == last_day]
        res = sessions[last_day]
        _print_summary(res)
        _export_outputs(calc, sub_df, res, out_dir, args)
        return 0

    for day in sorted(sessions.keys()):
        sub_df = df[df["timestamp"].dt.strftime("%Y-%m-%d") == day]
        res = sessions[day]
        _print_summary(res)
        _export_outputs(calc, sub_df, res, out_dir, args)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
