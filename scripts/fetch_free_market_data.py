#!/usr/bin/env python3
"""
Standalone CLI runner for the Free Market Data Fallback Pipeline.

Fetches NIFTY 50, BANKNIFTY (spot + optional candles), and Option Chain data
from free public sources when the broker (Dhan HQ) is disconnected.

Usage:
    python scripts/fetch_free_market_data.py
    python scripts/fetch_free_market_data.py --interval 5m --no-candles
    python scripts/fetch_free_market_data.py --json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from nifty_trader.market_data.free_fallback import get_free_fallback_service


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch free NIFTY, BANKNIFTY & Option Chain data")
    parser.add_argument("--interval", default="5m", help="Candle interval (default: 5m)")
    parser.add_argument("--no-candles", action="store_true", help="Skip OHLCV candle fetch")
    parser.add_argument("--json", action="store_true", help="Print full JSON payload")
    args = parser.parse_args()

    svc = get_free_fallback_service(root_dir=ROOT_DIR)
    data = svc.fetch_all(
        interval=args.interval,
        include_candles=not args.no_candles,
        force_refresh=True,
    )

    if args.json:
        print(json.dumps(data, indent=2))
        return 0 if data.get("status") == "ok" else 1

    print(f"=== Free Market Data Fallback ({data['timestamp_ist']}) ===")
    print(f"Status: {data['status'].upper()}")
    print("\n--- Spot Prices ---")
    for sym, info in (data.get("spots") or {}).items():
        print(
            f"  {sym:12s} | LTP: {info['spot_price']:>10,.2f} | "
            f"Chg: {info['change_pts']:+,.2f} ({info['change_pct']:+.2f}%) | "
            f"Src: {info['source']}"
        )
    if not data.get("spots"):
        print("  (no spot data returned)")

    print("\n--- Option Chains ---")
    for sym, oc in (data.get("option_chains") or {}).items():
        if oc and oc.get("strikes"):
            stale = " [STALE]" if oc.get("is_stale") else ""
            print(
                f"  {sym:12s} | Spot: {oc['spot_price']:>10,.2f} | ATM: {oc['atm_strike']} | "
                f"PCR: {oc['pcr']:.2f} | Exp: {oc['expiry']} | "
                f"Strikes: {len(oc['strikes'])} | Src: {oc['data_source']}{stale}"
            )
        else:
            print(f"  {sym:12s} | UNAVAILABLE")

    if not args.no_candles:
        print(f"\n--- Candles ({args.interval}) ---")
        for sym, c_data in (data.get("candles") or {}).items():
            cnt = len(c_data.get("candles") or [])
            last = c_data["candles"][-1]["close"] if cnt else 0.0
            print(f"  {sym:12s} | Bars: {cnt:4d} | Last: {last:>10,.2f} | Src: {c_data.get('source')}")

    return 0 if data.get("status") == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
