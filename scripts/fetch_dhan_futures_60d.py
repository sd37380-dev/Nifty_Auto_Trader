"""
Fetch 60 Days of All-Timeframe Futures Data from Dhan HQ API.

Pulls real OHLCV + Open Interest (OI) for Index Futures across:
- Native Dhan Intraday: 1M, 5M, 15M, 25M, 1H (60m)
- Native Dhan Historical: 1D (augmented with latest session bar if intraday is newer)
- Market-aligned Resampled (from real Dhan bars): 30M, 4H, 1W

Persists normalized bars into data/hermes_research/market_data.db (normalized_bars)
and exports CSVs to data/hermes_research/futures_60d/.
"""

import argparse
import csv
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from dotenv import load_dotenv

root_dir = Path(__file__).resolve().parent.parent
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from nifty_trader.market_data.dhan_futures_service import DHAN_SECURITY_MAP
from nifty_trader.research_zone.contracts import NormalizedBar
from nifty_trader.research_zone.storage import MarketDataStore

IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_SYMBOLS = ["NIFTY_FUT", "BANKNIFTY_FUT", "FINNIFTY_FUT", "MIDCPNIFTY_FUT"]
INTRADAY_TIMEFRAMES = [("1M", "1"), ("5M", "5"), ("15M", "15"), ("25M", "25"), ("1H", "60")]


def _post_dhan_with_retry(
    client: httpx.Client,
    url: str,
    headers: Dict[str, str],
    payload: Dict[str, Any],
    max_retries: int = 4,
) -> Dict[str, Any]:
    """POST to Dhan chart endpoint with rate-limit backoff."""
    for attempt in range(max_retries):
        resp = client.post(url, headers=headers, json=payload, timeout=20.0)
        if resp.status_code == 200:
            return resp.json()
        if resp.status_code == 429:
            time.sleep(0.8 * (attempt + 1))
            continue
        raise RuntimeError(f"Dhan API HTTP {resp.status_code} on {url}: {resp.text[:200]}")
    raise RuntimeError(f"Dhan API rate-limited (429) after {max_retries} retries on {url}")


def _raw_to_bars(symbol: str, timeframe: str, data: Dict[str, Any]) -> List[NormalizedBar]:
    """Convert Dhan OHLCV+OI arrays into sorted, deduplicated NormalizedBar records."""
    opens = data.get("open") or []
    if not opens:
        return []

    highs = data.get("high") or []
    lows = data.get("low") or []
    closes = data.get("close") or []
    vols = data.get("volume") or [0] * len(opens)
    ois = data.get("open_interest") or data.get("oi") or [0] * len(opens)
    ts_list = data.get("timestamp") or []

    by_ts: Dict[int, NormalizedBar] = {}
    for o, h, l, c, v, oi, t in zip(opens, highs, lows, closes, vols, ois, ts_list):
        ts_int = int(t)
        dt_utc = datetime.fromtimestamp(ts_int, tz=timezone.utc)
        by_ts[ts_int] = NormalizedBar(
            bar_id=f"{symbol}_{timeframe}_{ts_int}",
            symbol=symbol,
            timeframe=timeframe,
            timestamp=dt_utc,
            open=round(float(o), 2),
            high=round(float(h), 2),
            low=round(float(l), 2),
            close=round(float(c), 2),
            volume=int(float(v or 0)),
            open_interest=int(float(oi or 0)),
        )
    return [by_ts[k] for k in sorted(by_ts)]


def _aggregate_bucket(symbol: str, timeframe: str, bucket_dt_ist: datetime, group: List[NormalizedBar]) -> NormalizedBar:
    """Aggregate chronologically ordered bars into one higher-timeframe NormalizedBar."""
    dt_utc = bucket_dt_ist.astimezone(timezone.utc)
    ts_int = int(dt_utc.timestamp())
    return NormalizedBar(
        bar_id=f"{symbol}_{timeframe}_{ts_int}",
        symbol=symbol,
        timeframe=timeframe,
        timestamp=dt_utc,
        open=group[0].open,
        high=max(b.high for b in group),
        low=min(b.low for b in group),
        close=group[-1].close,
        volume=sum(b.volume for b in group),
        open_interest=group[-1].open_interest,
    )


def _resample_intraday_ist(bars: List[NormalizedBar], symbol: str, timeframe: str, bucket_minutes: int) -> List[NormalizedBar]:
    """Resample 15M/5M bars into NSE session-aligned IST buckets starting at 09:15 IST."""
    if not bars:
        return []
    buckets: Dict[datetime, List[NormalizedBar]] = {}
    for b in bars:
        dt_ist = b.timestamp.astimezone(IST)
        session_open = dt_ist.replace(hour=9, minute=15, second=0, microsecond=0)
        mins_since_open = int((dt_ist - session_open).total_seconds() // 60)
        if mins_since_open < 0:
            mins_since_open = 0
        bucket_idx = mins_since_open // bucket_minutes
        bucket_start = session_open + timedelta(minutes=bucket_idx * bucket_minutes)
        buckets.setdefault(bucket_start, []).append(b)
    return [_aggregate_bucket(symbol, timeframe, k, buckets[k]) for k in sorted(buckets)]


def _append_today_daily_bar(daily_bars: List[NormalizedBar], bars_5m: List[NormalizedBar], symbol: str) -> List[NormalizedBar]:
    """Ensure today's daily bar is present if intraday bars exist beyond the latest historical 1D date."""
    if not bars_5m:
        return daily_bars
    existing_dates = {b.timestamp.astimezone(IST).date() for b in daily_bars}
    by_day: Dict[Any, List[NormalizedBar]] = {}
    for b in bars_5m:
        d = b.timestamp.astimezone(IST).date()
        if d not in existing_dates:
            by_day.setdefault(d, []).append(b)
    merged = list(daily_bars)
    for d in sorted(by_day):
        day_start_ist = datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=IST)
        merged.append(_aggregate_bucket(symbol, "1D", day_start_ist, by_day[d]))
    merged.sort(key=lambda b: b.timestamp)
    return merged


def _resample_weekly(daily_bars: List[NormalizedBar], symbol: str) -> List[NormalizedBar]:
    """Resample daily bars into ISO week (Monday-start IST) bars."""
    if not daily_bars:
        return []
    weeks: Dict[datetime, List[NormalizedBar]] = {}
    for b in daily_bars:
        dt_ist = b.timestamp.astimezone(IST)
        monday = (dt_ist - timedelta(days=dt_ist.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        weeks.setdefault(monday, []).append(b)
    return [_aggregate_bucket(symbol, "1W", k, weeks[k]) for k in sorted(weeks)]


def _export_csv(bars: List[NormalizedBar], out_dir: Path, symbol: str, timeframe: str) -> Path:
    """Write normalized bars to CSV for quick external analysis."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{symbol}_{timeframe}.csv"
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["timestamp_ist", "timestamp_utc", "open", "high", "low", "close", "volume", "open_interest"])
        for b in bars:
            writer.writerow([
                b.timestamp.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S"),
                b.timestamp.isoformat(),
                b.open,
                b.high,
                b.low,
                b.close,
                b.volume,
                b.open_interest,
            ])
    return path


def fetch_futures_60d(symbols: List[str], days: int = 60) -> Dict[str, Dict[str, int]]:
    """Fetch all timeframes for the given Dhan futures symbols over `days` calendar days."""
    load_dotenv(root_dir / ".env", override=True)
    client_id = os.environ.get("DHAN_CLIENT_ID", "").strip()
    access_token = os.environ.get("DHAN_ACCESS_TOKEN", "").strip()
    if not client_id or not access_token:
        raise RuntimeError("DHAN_CLIENT_ID or DHAN_ACCESS_TOKEN missing from .env")

    headers = {
        "client-id": client_id,
        "access-token": access_token,
        "Content-Type": "application/json",
    }
    now_ist = datetime.now(IST).replace(tzinfo=None)
    from_ist = now_ist - timedelta(days=days)

    store = MarketDataStore(root_dir / "data" / "hermes_research" / "market_data.db")
    csv_dir = root_dir / "data" / "hermes_research" / "futures_60d"
    summary: Dict[str, Dict[str, int]] = {}

    with httpx.Client() as client:
        for sym in symbols:
            cfg = DHAN_SECURITY_MAP.get(sym.upper().strip())
            if not cfg:
                raise ValueError(f"Unknown futures symbol: {sym}")
            sec_id, exchange_seg, instrument = cfg
            sym_counts: Dict[str, int] = {}
            fetched_map: Dict[str, List[NormalizedBar]] = {}

            for tf_label, dhan_intv in INTRADAY_TIMEFRAMES:
                payload = {
                    "securityId": sec_id,
                    "exchangeSegment": exchange_seg,
                    "instrument": instrument,
                    "interval": dhan_intv,
                    "oi": True,
                    "fromDate": from_ist.strftime("%Y-%m-%d %H:%M:%S"),
                    "toDate": now_ist.strftime("%Y-%m-%d %H:%M:%S"),
                }
                raw = _post_dhan_with_retry(client, "https://api.dhan.co/v2/charts/intraday", headers, payload)
                bars = _raw_to_bars(sym, tf_label, raw)
                fetched_map[tf_label] = bars
                time.sleep(0.25)

            hist_payload = {
                "securityId": sec_id,
                "exchangeSegment": exchange_seg,
                "instrument": instrument,
                "expiryCode": 0,
                "oi": True,
                "fromDate": from_ist.strftime("%Y-%m-%d"),
                "toDate": now_ist.strftime("%Y-%m-%d"),
            }
            hist_raw = _post_dhan_with_retry(client, "https://api.dhan.co/v2/charts/historical", headers, hist_payload)
            bars_1d = _append_today_daily_bar(_raw_to_bars(sym, "1D", hist_raw), fetched_map.get("5M", []), sym)
            fetched_map["1D"] = bars_1d
            time.sleep(0.25)

            # Derived timeframes from real fetched Dhan bars
            base_15m = fetched_map.get("15M", [])
            fetched_map["30M"] = _resample_intraday_ist(base_15m, sym, "30M", 30)
            fetched_map["4H"] = _resample_intraday_ist(base_15m, sym, "4H", 240)
            fetched_map["1W"] = _resample_weekly(bars_1d, sym)

            ordered_tfs = ["1M", "5M", "15M", "25M", "30M", "1H", "4H", "1D", "1W"]
            for tf in ordered_tfs:
                bars = fetched_map.get(tf, [])
                if bars:
                    store.save_normalized_bars(bars)
                    _export_csv(bars, csv_dir, sym, tf)
                sym_counts[tf] = len(bars)
                start_s = bars[0].timestamp.astimezone(IST).strftime("%Y-%m-%d %H:%M") if bars else "-"
                end_s = bars[-1].timestamp.astimezone(IST).strftime("%Y-%m-%d %H:%M") if bars else "-"
                print(f"[{sym:14s}] {tf:3s} -> {len(bars):5d} bars | {start_s} .. {end_s}")

            summary[sym] = sym_counts

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch 60 days of all-timeframe Dhan futures data.")
    parser.add_argument("--symbols", nargs="+", default=DEFAULT_SYMBOLS, help="Futures symbols to fetch")
    parser.add_argument("--days", type=int, default=60, help="Lookback calendar days (default: 60)")
    args = parser.parse_args()
    fetch_futures_60d(symbols=args.symbols, days=args.days)


if __name__ == "__main__":
    main()
