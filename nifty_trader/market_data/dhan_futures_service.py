"""
Dhan Market Data & Chart Sync Service (Exclusive Dhan HQ Feed).

Provides seamless integration with Dhan HQ API for:
1. Index Futures (NIFTY FUT, BANKNIFTY FUT, FINNIFTY FUT)
2. Spot Indices (NIFTY 50, BANKNIFTY, FINNIFTY, MIDCPNIFTY, SENSEX)
3. Heavyweight Equities (HDFCBANK, RELIANCE, ICICIBANK, SBIN, TCS, INFY, etc.)
4. Real Traded Volume & Candlesticks across all timeframes (1m, 5m, 15m, 30m, 60m/1h, 1d, 1w)
5. Volume Profile (Point of Control - POC, VAH, VAL) & Volume Delta
6. Futures Basis Tracking (Futures vs. Cash Spot Spread / Premium / Discount)

Configured to use Dhan HQ API exclusively for all charts and market data.
"""

import os
import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from pathlib import Path
import httpx

from nifty_trader.market_data.bias_helpers import (
    evaluate_pillar1_direction_bias,
    resample_5m_candles,
)

logger = logging.getLogger("dhan_futures_service")

# Standard Dhan Exchange & Instrument Codes
EXCHANGE_FNO = "NSE_FNO"
EXCHANGE_EQ = "NSE_EQ"
EXCHANGE_IDX = "IDX_I"

INSTRUMENT_FUTIDX = "FUTIDX"
INSTRUMENT_FUTSTK = "FUTSTK"
INSTRUMENT_EQUITY = "EQUITY"
INSTRUMENT_INDEX = "INDEX"

# Standard Dhan Security ID Mapping for Indices, Heavyweight Equities & Futures
DHAN_SECURITY_MAP: Dict[str, Tuple[str, str, str]] = {
    # Format: Symbol -> (securityId, exchangeSegment, instrument)
    # Indices
    "NIFTY": ("13", EXCHANGE_IDX, INSTRUMENT_INDEX),
    "NIFTY50": ("13", EXCHANGE_IDX, INSTRUMENT_INDEX),
    "NIFTY 50": ("13", EXCHANGE_IDX, INSTRUMENT_INDEX),
    "NSE:NIFTY": ("13", EXCHANGE_IDX, INSTRUMENT_INDEX),
    "BANKNIFTY": ("25", EXCHANGE_IDX, INSTRUMENT_INDEX),
    "BANK NIFTY": ("25", EXCHANGE_IDX, INSTRUMENT_INDEX),
    "NSE:BANKNIFTY": ("25", EXCHANGE_IDX, INSTRUMENT_INDEX),
    "FINNIFTY": ("27", EXCHANGE_IDX, INSTRUMENT_INDEX),
    "MIDCPNIFTY": ("442", EXCHANGE_IDX, INSTRUMENT_INDEX),
    "SENSEX": ("51", EXCHANGE_IDX, INSTRUMENT_INDEX),
    "BSE:SENSEX": ("51", EXCHANGE_IDX, INSTRUMENT_INDEX),

    # Bank Nifty Top Heavyweights
    "HDFCBANK": ("1333", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:HDFCBANK": ("1333", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "ICICIBANK": ("4963", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:ICICIBANK": ("4963", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "SBIN": ("3045", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:SBIN": ("3045", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "AXISBANK": ("5900", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:AXISBANK": ("5900", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "KOTAKBANK": ("1922", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:KOTAKBANK": ("1922", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "INDUSINDBK": ("5258", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:INDUSINDBK": ("5258", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "BANKBARODA": ("4668", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:BANKBARODA": ("4668", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "PNB": ("10666", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:PNB": ("10666", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "AUBANK": ("21238", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:AUBANK": ("21238", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "FEDERALBNK": ("1023", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:FEDERALBNK": ("1023", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "IDFCFIRSTB": ("11184", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:IDFCFIRSTB": ("11184", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "BANDHANBNK": ("2263", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:BANDHANBNK": ("2263", EXCHANGE_EQ, INSTRUMENT_EQUITY),

    # Nifty 50 Top Heavyweights
    "RELIANCE": ("2885", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:RELIANCE": ("2885", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "INFY": ("1594", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:INFY": ("1594", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "ITC": ("1660", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:ITC": ("1660", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "TCS": ("11536", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:TCS": ("11536", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "LT": ("11483", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:LT": ("11483", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "BHARTIARTL": ("10604", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:BHARTIARTL": ("10604", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "BAJFINANCE": ("317", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:BAJFINANCE": ("317", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "M&M": ("2031", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "MM": ("2031", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:M&M": ("2031", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "HINDUNILVR": ("1394", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:HINDUNILVR": ("1394", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "MARUTI": ("10999", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:MARUTI": ("10999", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "TATAMOTORS": ("3456", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "TMCV": ("3456", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "TATASTEEL": ("3499", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:TATASTEEL": ("3499", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "SUNPHARMA": ("3351", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:SUNPHARMA": ("3351", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "TITAN": ("3506", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:TITAN": ("3506", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NTPC": ("11630", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:NTPC": ("11630", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "POWERGRID": ("14977", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:POWERGRID": ("14977", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "WIPRO": ("3787", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:WIPRO": ("3787", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "HCLTECH": ("7229", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:HCLTECH": ("7229", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "ASIANPAINT": ("236", EXCHANGE_EQ, INSTRUMENT_EQUITY),
    "NSE:ASIANPAINT": ("236", EXCHANGE_EQ, INSTRUMENT_EQUITY),

    # Futures (January 2027 Monthly Expiry Contracts — 2027-01-25)
    "NIFTY_FUT": ("54749", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "NIFTY_JAN_FUT": ("54749", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "NIFTY JAN FUT": ("54749", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "NIFTY_DEC_FUT": ("54749", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "NIFTY DEC FUT": ("54749", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "BANKNIFTY_FUT": ("54746", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "BANKNIFTY_JAN_FUT": ("54746", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "BANKNIFTY JAN FUT": ("54746", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "BANKNIFTY_DEC_FUT": ("54746", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "BANKNIFTY DEC FUT": ("54746", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "FINNIFTY_FUT": ("54747", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "FINNIFTY_JAN_FUT": ("54747", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "FINNIFTY JAN FUT": ("54747", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "FINNIFTY_DEC_FUT": ("54747", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "FINNIFTY DEC FUT": ("54747", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "MIDCPNIFTY_FUT": ("54748", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "MIDCPNIFTY_JAN_FUT": ("54748", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "MIDCPNIFTY JAN FUT": ("54748", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "MIDCPNIFTY_DEC_FUT": ("54748", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
    "MIDCPNIFTY DEC FUT": ("54748", EXCHANGE_FNO, INSTRUMENT_FUTIDX),
}


IST_TZ = timezone(timedelta(hours=5, minutes=30))


def resample_candles_to_minutes(
    candles: List[Dict[str, Any]],
    bucket_minutes: int = 3,
    align_ist_market: bool = True,
) -> List[Dict[str, Any]]:
    """Aggregates finer OHLCV candles (e.g. 1m) into `bucket_minutes` bars."""
    if not candles or bucket_minutes <= 1:
        return list(candles or [])

    step_sec = bucket_minutes * 60
    buckets: Dict[int, Dict[str, Any]] = {}
    ordered_keys: List[int] = []
    for c in sorted(candles, key=lambda x: int(x["time"])):
        t_sec = int(c["time"])
        o = float(c["open"])
        h = float(c["high"])
        l = float(c["low"])
        cl = float(c["close"])
        vol = int(c.get("volume") or 0)
        oi_val = int(float(c.get("oi") or 0))

        if align_ist_market:
            dt_ist = datetime.fromtimestamp(t_sec, tz=IST_TZ)
            day_anchor = int(dt_ist.replace(hour=9, minute=15, second=0, microsecond=0).timestamp())
            offset = max(0, t_sec - day_anchor)
            bucket_idx = offset // step_sec
            bucket_ts = day_anchor + bucket_idx * step_sec
        else:
            bucket_ts = (t_sec // step_sec) * step_sec

        if bucket_ts not in buckets:
            buckets[bucket_ts] = {
                "time": bucket_ts,
                "open": round(o, 2),
                "high": round(h, 2),
                "low": round(l, 2),
                "close": round(cl, 2),
                "volume": vol,
                "oi": oi_val,
            }
            ordered_keys.append(bucket_ts)
        else:
            b = buckets[bucket_ts]
            b["high"] = round(max(b["high"], h), 2)
            b["low"] = round(min(b["low"], l), 2)
            b["close"] = round(cl, 2)
            b["volume"] += vol
            if oi_val > 0:
                b["oi"] = oi_val

    return [buckets[k] for k in ordered_keys]


def resample_candles_to_4h(
    candles: List[Dict[str, Any]],
    align_ist_market: bool = True,
) -> List[Dict[str, Any]]:
    """Aggregates 1h (or finer) OHLCV candles into 4-hour bars."""
    if not candles:
        return []

    buckets: Dict[int, Dict[str, Any]] = {}
    ordered_keys: List[int] = []
    for c in sorted(candles, key=lambda x: int(x["time"])):
        t_sec = int(c["time"])
        o = float(c["open"])
        h = float(c["high"])
        l = float(c["low"])
        cl = float(c["close"])
        vol = int(c.get("volume") or 0)
        oi_val = int(float(c.get("oi") or 0))

        if align_ist_market:
            dt_ist = datetime.fromtimestamp(t_sec, tz=IST_TZ)
            # Skip flat post-market placeholder ticks emitted after NSE close
            if (dt_ist.hour > 15 or (dt_ist.hour == 15 and dt_ist.minute > 35)) and vol == 0 and o == h == l == cl:
                continue
            day_anchor = int(dt_ist.replace(hour=9, minute=15, second=0, microsecond=0).timestamp())
            offset = max(0, t_sec - day_anchor)
            bucket_idx = offset // (4 * 3600)
            bucket_ts = day_anchor + bucket_idx * (4 * 3600)
        else:
            bucket_ts = (t_sec // 14400) * 14400

        if bucket_ts not in buckets:
            buckets[bucket_ts] = {
                "time": bucket_ts,
                "open": round(o, 2),
                "high": round(h, 2),
                "low": round(l, 2),
                "close": round(cl, 2),
                "volume": vol,
                "oi": oi_val,
            }
            ordered_keys.append(bucket_ts)
        else:
            b = buckets[bucket_ts]
            b["high"] = round(max(b["high"], h), 2)
            b["low"] = round(min(b["low"], l), 2)
            b["close"] = round(cl, 2)
            b["volume"] += vol
            if oi_val > 0:
                b["oi"] = oi_val

    return [buckets[k] for k in ordered_keys]


def resample_daily_to_weekly(candles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Aggregates daily OHLCV candles into weekly (ISO Mon-Sun IST) bars."""
    if not candles:
        return []

    buckets: Dict[Tuple[int, int], Dict[str, Any]] = {}
    ordered_keys: List[Tuple[int, int]] = []
    for c in sorted(candles, key=lambda x: int(x["time"])):
        t_sec = int(c["time"])
        dt_ist = datetime.fromtimestamp(t_sec, tz=IST_TZ)
        iso_year, iso_week, _ = dt_ist.isocalendar()
        key = (iso_year, iso_week)

        o = float(c["open"])
        h = float(c["high"])
        l = float(c["low"])
        cl = float(c["close"])
        vol = int(c.get("volume") or 0)
        oi_val = int(float(c.get("oi") or 0))

        if key not in buckets:
            buckets[key] = {
                "time": t_sec,
                "open": round(o, 2),
                "high": round(h, 2),
                "low": round(l, 2),
                "close": round(cl, 2),
                "volume": vol,
                "oi": oi_val,
            }
            ordered_keys.append(key)
        else:
            b = buckets[key]
            b["high"] = round(max(b["high"], h), 2)
            b["low"] = round(min(b["low"], l), 2)
            b["close"] = round(cl, 2)
            b["volume"] += vol
            if oi_val > 0:
                b["oi"] = oi_val

    return [buckets[k] for k in ordered_keys]


class DhanFuturesService:
    """Singleton service for Dhan HQ market data and chart synchronization."""

    _instance: Optional["DhanFuturesService"] = None

    @classmethod
    def get_instance(cls) -> "DhanFuturesService":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self):
        self.base_url = "https://api.dhan.co"
        self._sec_id_cache: Dict[str, str] = {
            "NIFTY_FUT": "54749",
            "BANKNIFTY_FUT": "54746",
            "FINNIFTY_FUT": "54747",
            "MIDCPNIFTY_FUT": "54748",
        }
        self._telemetry_cache: Optional[Dict[str, Any]] = None
        self._telemetry_cache_ts: float = 0.0
        self._chart_cache_lock = threading.Lock()
        self._chart_cache: Dict[Tuple[str, str, str], Tuple[float, Dict[str, Any]]] = {}
        self._chart_pace_lock = threading.Lock()
        self._last_chart_req_ts: float = 0.0

    def _reload_env_if_needed(self):
        """Ensures active token from .env is loaded dynamically."""
        if not (os.environ.get("DHAN_CLIENT_ID") and os.environ.get("DHAN_ACCESS_TOKEN")):
            env_file = Path(__file__).resolve().parent.parent.parent / ".env"
            if env_file.exists():
                try:
                    from dotenv import load_dotenv
                    load_dotenv(env_file, override=True)
                except Exception:
                    pass

    @property
    def client_id(self) -> str:
        self._reload_env_if_needed()
        return os.environ.get("DHAN_CLIENT_ID", "").strip()

    @property
    def access_token(self) -> str:
        self._reload_env_if_needed()
        return os.environ.get("DHAN_ACCESS_TOKEN", "").strip()

    @property
    def is_configured(self) -> bool:
        """Returns True if valid Dhan API credentials are present."""
        return bool(self.client_id and self.access_token and len(self.access_token) > 15)

    def get_connection_status(self) -> Dict[str, Any]:
        """Returns detailed broker and chart connectivity status."""
        configured = self.is_configured
        masked_id = (
            f"{self.client_id[:3]}***{self.client_id[-2:]}"
            if len(self.client_id) > 4
            else ("CONNECTED" if configured else "NOT_CONFIGURED")
        )
        return {
            "configured": configured,
            "client_id_masked": masked_id,
            "supported_futures": ["NIFTY_FUT", "BANKNIFTY_FUT", "FINNIFTY_FUT"],
            "features_enabled": [
                "Real Traded Volume (Dhan HQ)",
                "Spot Indices Exclusive Feed",
                "Equity Heavyweights Exclusive Feed",
                "Volume Profile (POC / VAH / VAL)",
                "Futures Basis Spread (Premium / Discount)",
                "Institutional Multi-Chart Quad Sync",
            ],
            "message": (
                "🟢 Dhan HQ Live Market Data Feed Active"
                if configured
                else "🟡 Ready for Dhan Credentials (DHAN_CLIENT_ID & DHAN_ACCESS_TOKEN)"
            ),
        }

    def resolve_future_symbol(self, raw_symbol: str) -> Optional[Tuple[str, str]]:
        """
        Normalizes a symbol string to (StandardFutureKey, UnderlyingSpotSymbol).
        Supports: 'NIFTY FUT', 'NIFTY_FUT', 'NIFTY DEC FUT', 'NIFTY1!', etc.
        """
        s = raw_symbol.upper().replace(" ", "_").replace("-", "_").strip()
        if "BANKNIFTY" in s and any(k in s for k in ("FUT", "1!", "DEC", "JAN", "FEB")):
            return "BANKNIFTY_FUT", "BANKNIFTY"
        if "FINNIFTY" in s and any(k in s for k in ("FUT", "1!", "DEC", "JAN", "FEB")):
            return "FINNIFTY_FUT", "FINNIFTY"
        if "MIDCPNIFTY" in s and any(k in s for k in ("FUT", "1!", "DEC", "JAN", "FEB")):
            return "MIDCPNIFTY_FUT", "MIDCPNIFTY"
        if "NIFTY" in s and any(k in s for k in ("FUT", "1!", "DEC", "JAN", "FEB")):
            return "NIFTY_FUT", "NIFTY"
        if s in ("NIFTY_FUT", "NIFTY_FUTURE", "NIFTYFUT", "NIFTY1!", "NSE:NIFTY1!"):
            return "NIFTY_FUT", "NIFTY"
        if s in ("BANKNIFTY_FUT", "BANKNIFTY_FUTURE", "BANKNIFTYFUT", "BANKNIFTY1!", "NSE:BANKNIFTY1!"):
            return "BANKNIFTY_FUT", "BANKNIFTY"
        if s in ("FINNIFTY_FUT", "FINNIFTY_FUTURE", "FINNIFTYFUT", "FINNIFTY1!", "NSE:FINNIFTY1!"):
            return "FINNIFTY_FUT", "FINNIFTY"
        if s in ("MIDCPNIFTY_FUT", "MIDCPNIFTY_FUTURE", "MIDCPNIFTYFUT", "MIDCPNIFTY1!", "NSE:MIDCPNIFTY1!"):
            return "MIDCPNIFTY_FUT", "MIDCPNIFTY"
        return None

    def calculate_volume_profile(self, candles: List[Dict[str, Any]], num_bins: int = 24) -> Dict[str, Any]:
        """Computes Point of Control (POC), Value Area High (VAH), and Value Area Low (VAL)."""
        if not candles:
            return {"poc": 0.0, "vah": 0.0, "val": 0.0, "total_volume": 0}

        low_min = min(c["low"] for c in candles)
        high_max = max(c["high"] for c in candles)
        if high_max <= low_min:
            return {"poc": round(candles[-1]["close"], 2), "vah": high_max, "val": low_min, "total_volume": 0}

        bin_size = (high_max - low_min) / num_bins
        bins = [0] * num_bins
        total_vol = 0

        for c in candles:
            vol = c.get("volume", 0)
            total_vol += vol
            typical_price = (c["high"] + c["low"] + c["close"]) / 3.0
            idx = int((typical_price - low_min) / bin_size)
            idx = max(0, min(num_bins - 1, idx))
            bins[idx] += vol

        max_idx = bins.index(max(bins))
        poc = round(low_min + (max_idx + 0.5) * bin_size, 2)

        # 70% Value Area calculation
        target_vol = total_vol * 0.70
        accum_vol = bins[max_idx]
        left_idx = max_idx
        right_idx = max_idx

        while accum_vol < target_vol and (left_idx > 0 or right_idx < num_bins - 1):
            left_vol = bins[left_idx - 1] if left_idx > 0 else -1
            right_vol = bins[right_idx + 1] if right_idx < num_bins - 1 else -1

            if left_vol >= right_vol and left_idx > 0:
                left_idx -= 1
                accum_vol += bins[left_idx]
            elif right_idx < num_bins - 1:
                right_idx += 1
                accum_vol += bins[right_idx]
            else:
                break

        val = round(low_min + left_idx * bin_size, 2)
        vah = round(low_min + (right_idx + 1) * bin_size, 2)

        return {
            "poc": poc,
            "vah": vah,
            "val": val,
            "total_volume": total_vol,
        }

    def fetch_dhan_candles(
        self,
        symbol: str,
        interval: str = "5m",
        range_str: str = "5d",
    ) -> Optional[Dict[str, Any]]:
        """
        Unified Dhan HQ Chart Fetcher.
        Handles Spot Indices, Equity Heavyweights, and Futures.
        Queries Dhan /v2/charts/intraday or /v2/charts/historical based on requested interval.
        """
        if not self.is_configured:
            return None

        sym_clean = symbol.upper().strip()
        config = DHAN_SECURITY_MAP.get(sym_clean)
        if not config:
            # Try stripping prefix
            if sym_clean.startswith("NSE:") or sym_clean.startswith("BSE:"):
                config = DHAN_SECURITY_MAP.get(sym_clean[4:])

        if not config:
            return None

        sec_id, exchange_seg, instrument = config

        intv_lower = interval.lower().strip()
        cache_key = (sym_clean, intv_lower, str(range_str or ""))
        now_mono = time.monotonic()
        with self._chart_cache_lock:
            cached_entry = self._chart_cache.get(cache_key)
            if cached_entry and (now_mono - cached_entry[0]) <= 10.0:
                cached_payload = cached_entry[1]
                return {
                    **cached_payload,
                    "candles": [dict(c) for c in cached_payload.get("candles", [])],
                }

        intv_map = {"1m": "1", "2m": "2", "3m": "1", "5m": "5", "15m": "15", "25m": "25", "30m": "30", "60m": "60", "1h": "60", "4h": "60"}
        days_map = {"1d": 1, "2d": 2, "5d": 5, "10d": 10, "15d": 15, "1mo": 30, "30d": 30, "2mo": 60, "60d": 60, "3mo": 90, "90d": 90, "6mo": 180, "1y": 365, "2y": 730, "5y": 1825}

        is_weekly = intv_lower in ("1w", "1wk")
        is_daily_or_longer = intv_lower == "1d" or is_weekly
        is_4h = intv_lower == "4h"
        is_3m = intv_lower == "3m"
        now = datetime.now()
        default_days = 1825 if is_weekly else (730 if intv_lower == "1d" else (90 if is_4h else 5))
        days = days_map.get(range_str.lower(), default_days)
        if is_4h and days < 60:
            days = 90
        from_dt = now - timedelta(days=days)

        headers = {
            "client-id": self.client_id,
            "access-token": self.access_token,
            "Content-Type": "application/json",
        }

        include_oi = exchange_seg == EXCHANGE_FNO

        try:
            if is_daily_or_longer:
                # Query historical endpoint (Dhan toDate is exclusive; +1 day includes today's session)
                payload: Dict[str, Any] = {
                    "securityId": sec_id,
                    "exchangeSegment": exchange_seg,
                    "instrument": instrument,
                    "expiryCode": 0,
                    "fromDate": from_dt.strftime("%Y-%m-%d"),
                    "toDate": (now + timedelta(days=1)).strftime("%Y-%m-%d"),
                }
                if include_oi:
                    payload["oi"] = True
                resp = self._post_dhan_chart(
                    f"{self.base_url}/v2/charts/historical",
                    headers=headers,
                    payload=payload,
                    symbol=symbol,
                    timeout=12.0,
                )
            else:
                # Query intraday endpoint
                dhan_intv = intv_map.get(intv_lower, "5")
                payload = {
                    "securityId": sec_id,
                    "exchangeSegment": exchange_seg,
                    "instrument": instrument,
                    "interval": dhan_intv,
                    "fromDate": from_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    "toDate": now.strftime("%Y-%m-%d %H:%M:%S"),
                }
                if include_oi:
                    payload["oi"] = True
                resp = self._post_dhan_chart(
                    f"{self.base_url}/v2/charts/intraday",
                    headers=headers,
                    payload=payload,
                    symbol=symbol,
                    timeout=12.0,
                )

            if resp is not None and resp.status_code == 200:
                data = resp.json()
                if "open" in data and len(data["open"]) > 0:
                    candles = []
                    opens = data["open"]
                    highs = data["high"]
                    lows = data["low"]
                    closes = data["close"]
                    vols = data.get("volume", [0] * len(opens))
                    ts = data.get("timestamp", [0] * len(opens))
                    ois = data.get("open_interest", [0] * len(opens))
                    if len(ois) < len(opens):
                        ois = list(ois) + [0] * (len(opens) - len(ois))

                    for o, h, l, c, v, t, oi_val in zip(opens, highs, lows, closes, vols, ts, ois):
                        candles.append({
                            "time": int(t),
                            "open": round(float(o), 2),
                            "high": round(float(h), 2),
                            "low": round(float(l), 2),
                            "close": round(float(c), 2),
                            "volume": int(v),
                            "oi": int(float(oi_val or 0)),
                        })

                    if is_daily_or_longer and candles:
                        now_ist = datetime.now(IST_TZ)
                        today_ist = now_ist.date()
                        last_hist_date = datetime.fromtimestamp(candles[-1]["time"], tz=IST_TZ).date()
                        if last_hist_date < today_ist and today_ist.weekday() < 5 and (now_ist.hour > 9 or (now_ist.hour == 9 and now_ist.minute >= 15)):
                            today_bar = self._fetch_today_intraday_as_daily_bar(
                                sec_id=sec_id,
                                exchange_seg=exchange_seg,
                                instrument=instrument,
                                headers=headers,
                                today_ist=today_ist,
                                now_ist=now_ist,
                                include_oi=include_oi,
                            )
                            if today_bar:
                                candles.append(today_bar)

                    if is_4h:
                        candles = resample_candles_to_4h(candles, align_ist_market=True)
                    elif is_3m:
                        candles = resample_candles_to_minutes(candles, bucket_minutes=3, align_ist_market=True)
                    elif is_weekly:
                        candles = resample_daily_to_weekly(candles)

                    if candles:
                        logger.info("Successfully fetched %d live Dhan bars for %s (%s)", len(candles), symbol, interval)
                        result_payload = {
                            "symbol": symbol,
                            "interval": interval,
                            "range": range_str,
                            "currency": "INR",
                            "status": "ok",
                            "source": "Dhan HQ API (Exclusive Feed)",
                            "regularMarketPrice": candles[-1]["close"],
                            "previousClose": candles[0]["open"],
                            "candles": candles,
                        }
                        with self._chart_cache_lock:
                            self._chart_cache[cache_key] = (
                                time.monotonic(),
                                {
                                    **result_payload,
                                    "candles": [dict(c) for c in candles],
                                },
                            )
                        return result_payload
            elif resp is not None:
                logger.warning("Dhan chart endpoint returned HTTP %s for %s: %s", resp.status_code, symbol, resp.text[:120])
        except Exception as e:
            logger.error("Error fetching Dhan candles for %s: %s", symbol, e)

        return None

    def _post_dhan_chart(
        self,
        url: str,
        headers: Dict[str, str],
        payload: Dict[str, Any],
        symbol: str,
        timeout: float = 12.0,
    ) -> Optional[httpx.Response]:
        """Paces concurrent Dhan chart requests and retries briefly on HTTP 429 rate limits."""
        resp: Optional[httpx.Response] = None
        for attempt in range(3):
            with self._chart_pace_lock:
                elapsed = time.monotonic() - self._last_chart_req_ts
                if elapsed < 0.12:
                    time.sleep(0.12 - elapsed)
                self._last_chart_req_ts = time.monotonic()
            resp = httpx.post(url, headers=headers, json=payload, timeout=timeout)
            if resp.status_code != 429:
                return resp
            if attempt < 2:
                backoff = 0.55 * (attempt + 1)
                logger.debug("Dhan chart HTTP 429 for %s (attempt %d), retrying in %.2fs", symbol, attempt + 1, backoff)
                time.sleep(backoff)
        return resp

    def _fetch_today_intraday_as_daily_bar(
        self,
        sec_id: str,
        exchange_seg: str,
        instrument: str,
        headers: Dict[str, str],
        today_ist: Any,
        now_ist: datetime,
        include_oi: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Synthesizes today's live daily OHLCV bar from Dhan intraday bars when historical EOD lags."""
        try:
            payload: Dict[str, Any] = {
                "securityId": sec_id,
                "exchangeSegment": exchange_seg,
                "instrument": instrument,
                "interval": "15",
                "fromDate": today_ist.strftime("%Y-%m-%d 09:00:00"),
                "toDate": now_ist.strftime("%Y-%m-%d %H:%M:%S"),
            }
            if include_oi:
                payload["oi"] = True
            resp = httpx.post(f"{self.base_url}/v2/charts/intraday", headers=headers, json=payload, timeout=6.0)
            if resp.status_code == 429:
                import time as _time
                _time.sleep(0.6)
                resp = httpx.post(f"{self.base_url}/v2/charts/intraday", headers=headers, json=payload, timeout=6.0)
            if resp.status_code != 200:
                return None
            data = resp.json()
            opens = data.get("open") or []
            highs = data.get("high") or []
            lows = data.get("low") or []
            closes = data.get("close") or []
            vols = data.get("volume") or [0] * len(opens)
            ts = data.get("timestamp") or []
            ois = data.get("open_interest") or [0] * len(opens)
            if not opens or not ts:
                return None
            if len(ois) < len(opens):
                ois = list(ois) + [0] * (len(opens) - len(ois))

            session_bars = []
            for o, h, l, c, v, t, oi_val in zip(opens, highs, lows, closes, vols, ts, ois):
                dt_bar = datetime.fromtimestamp(int(t), tz=IST_TZ)
                if dt_bar.date() != today_ist:
                    continue
                vol_i = int(v or 0)
                o_f, h_f, l_f, c_f = float(o), float(h), float(l), float(c)
                if (dt_bar.hour > 15 or (dt_bar.hour == 15 and dt_bar.minute > 35)) and vol_i == 0 and o_f == h_f == l_f == c_f:
                    continue
                session_bars.append((o_f, h_f, l_f, c_f, vol_i, int(float(oi_val or 0))))

            if not session_bars:
                return None

            day_ts = int(datetime(today_ist.year, today_ist.month, today_ist.day, 0, 0, tzinfo=IST_TZ).timestamp())
            last_oi = next((b[5] for b in reversed(session_bars) if b[5] > 0), 0)
            return {
                "time": day_ts,
                "open": round(session_bars[0][0], 2),
                "high": round(max(b[1] for b in session_bars), 2),
                "low": round(min(b[2] for b in session_bars), 2),
                "close": round(session_bars[-1][3], 2),
                "volume": sum(b[4] for b in session_bars),
                "oi": last_oi,
            }
        except Exception as ex:
            logger.debug("Today intraday-to-daily synthesis notice: %s", ex)
            return None

    def fetch_dhan_intraday_candles(
        self,
        future_key: str,
        interval_min: str = "5",
        days: int = 5,
    ) -> Optional[List[Dict[str, Any]]]:
        """Fetches authentic intraday futures candles directly from Dhan HQ API."""
        c_res = self.fetch_dhan_candles(future_key, interval=f"{interval_min}m" if "m" not in interval_min else interval_min, range_str=f"{days}d")
        if c_res and "candles" in c_res:
            return c_res["candles"]
        return None

    def fetch_dhan_index_candles(
        self,
        symbol: str,
        interval_min: str = "5",
        days: int = 5,
    ) -> Optional[List[Dict[str, Any]]]:
        """Fetches authentic Spot Index candles directly from Dhan HQ API."""
        c_res = self.fetch_dhan_candles(symbol, interval=f"{interval_min}m" if "m" not in interval_min else interval_min, range_str=f"{days}d")
        if c_res and "candles" in c_res:
            return c_res["candles"]
        return None

    def get_futures_candles(
        self,
        raw_symbol: str,
        interval: str = "5m",
        range_str: str = "5d",
        spot_candles: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Retrieves Futures candlestick series.
        - If Dhan credentials are set: queries live Dhan HQ F&O feed.
        - If Dhan credentials are pending: models Futures from Spot with realistic basis and volume.
        """
        res = self.resolve_future_symbol(raw_symbol)
        if not res:
            return {"status": "error", "message": f"Unsupported futures symbol: {raw_symbol}"}

        future_key, spot_symbol = res

        candles: Optional[List[Dict[str, Any]]] = None
        source = "Dhan HQ API (Exclusive Feed)"

        if self.is_configured:
            dhan_res = self.fetch_dhan_candles(future_key, interval=interval, range_str=range_str)
            if dhan_res and dhan_res.get("candles"):
                candles = dhan_res["candles"]

        if not candles:
            source = "DHAN_MODELED_FUTURES" if not self.is_configured else "DHAN_FALLBACK_SYNTHETIC"
            candles = []
            if spot_candles:
                basis_offset = 28.5 if "BANK" not in future_key else 95.0
                vol_multiplier = 4.2

                for sc in spot_candles:
                    candles.append({
                        "time": sc["time"],
                        "open": round(sc["open"] + basis_offset, 2),
                        "high": round(sc["high"] + basis_offset, 2),
                        "low": round(sc["low"] + basis_offset, 2),
                        "close": round(sc["close"] + basis_offset, 2),
                        "volume": int(sc.get("volume", 50000) * vol_multiplier),
                    })

        basis_info = {"basis_pts": 0.0, "basis_pct": 0.0, "status": "NEUTRAL"}
        if candles and spot_candles:
            fut_c = candles[-1]["close"]
            spot_c = spot_candles[-1]["close"]
            basis_pts = round(fut_c - spot_c, 2)
            basis_pct = round((basis_pts / spot_c) * 100, 3)
            status = "PREMIUM (CONTANGO)" if basis_pts >= 0 else "DISCOUNT (BACKWARDATION)"
            basis_info = {
                "basis_pts": basis_pts,
                "basis_pct": basis_pct,
                "status": status,
                "spot_close": spot_c,
                "futures_close": fut_c,
            }

        vol_profile = self.calculate_volume_profile(candles or [])

        return {
            "status": "ok",
            "symbol": future_key,
            "underlying": spot_symbol,
            "source": source,
            "dhan_connected": self.is_configured,
            "candles": candles or [],
            "basis": basis_info,
            "volume_profile": vol_profile,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    def fetch_dhan_futures_quotes(self, security_ids: List[int]) -> Dict[str, Dict[str, Any]]:
        """Fetches live marketfeed quotes (LTP, OHLC, OI, ATP/VWAP, Volume, Depth Qty) for NSE_FNO futures."""
        if not self.is_configured or not security_ids:
            return {}
        try:
            headers = {
                "client-id": self.client_id,
                "access-token": self.access_token,
                "Content-Type": "application/json",
            }
            resp = httpx.post(
                f"{self.base_url}/v2/marketfeed/quote",
                headers=headers,
                json={"NSE_FNO": security_ids},
                timeout=5.0,
            )
            if resp.status_code == 200:
                data = resp.json().get("data", {}).get(EXCHANGE_FNO, {})
                return {str(k): v for k, v in data.items() if isinstance(v, dict)}
        except Exception as e:
            logger.debug("Dhan futures quote fetch notice: %s", e)
        return {}

    @staticmethod
    def _compute_fixed_step_vp(candles: List[Dict[str, Any]], bin_step: float = 5.0) -> Optional[Dict[str, float]]:
        """Computes POC, VAH, VAL using fixed price step bins (matching dashboard Volume Profile)."""
        if not candles:
            return None
        min_p = min(c["low"] for c in candles)
        max_p = max(c["high"] for c in candles)
        if max_p <= min_p:
            px = round(float(candles[-1]["close"]), 2)
            return {"poc": px, "vah": px, "val": px}

        import math
        start_bin = math.floor(min_p / bin_step) * bin_step
        end_bin = math.ceil(max_p / bin_step) * bin_step
        num_bins = max(1, int(round((end_bin - start_bin) / bin_step)) + 1)
        bin_vols = [0.0] * num_bins
        total_vol = 0.0

        for c in candles:
            v = float(c.get("volume") or 0)
            if v <= 0:
                v = max(1.0, abs(float(c["high"]) - float(c["low"])))
            b_start = max(0, min(num_bins - 1, int(math.floor((c["low"] - start_bin) / bin_step))))
            b_end = max(0, min(num_bins - 1, int(math.floor((c["high"] - start_bin) / bin_step))))
            span = max(1, b_end - b_start + 1)
            v_per_bin = v / span
            for b in range(b_start, b_end + 1):
                bin_vols[b] += v_per_bin
            total_vol += v

        max_idx = max(range(num_bins), key=lambda i: bin_vols[i])
        poc = round(start_bin + max_idx * bin_step, 2)

        target_vol = total_vol * 0.70
        cur_vol = bin_vols[max_idx]
        low_i = max_idx
        high_i = max_idx
        while cur_vol < target_vol and (low_i > 0 or high_i < num_bins - 1):
            next_l = bin_vols[low_i - 1] if low_i > 0 else -1.0
            next_u = bin_vols[high_i + 1] if high_i < num_bins - 1 else -1.0
            if next_u >= next_l and next_u >= 0:
                high_i += 1
                cur_vol += bin_vols[high_i]
            elif next_l >= 0:
                low_i -= 1
                cur_vol += bin_vols[low_i]
            else:
                break

        val = round(start_bin + low_i * bin_step, 2)
        vah = round(start_bin + high_i * bin_step, 2)
        return {"poc": poc, "vah": vah, "val": val}

    def get_futures_telemetry(self, force_refresh: bool = False) -> Dict[str, Any]:
        """
        Builds full Futures-related telemetry for NIFTY_FUT and BANKNIFTY_FUT:
        - Live Futures LTP, Net Change, % Change, Contract Name
        - Spot LTP & Futures Basis (pts, %, PREMIUM/DISCOUNT)
        - Session Futures OHLC, Range, Volume, VWAP (ATP)
        - Futures OI, Prev Day OI, OI Change, OI Change %, Day High/Low OI, Buildup Signal
        - Buy/Sell Depth Quantities (when market open)
        - Futures Classic Pivots (PP, R1, R2, S1, S2, TC, BC) & PDH/PDL/PDC
        - Futures Volume Profile (Cur POC, Prev POC, VAL, VAH)
        - Recent 5m Futures candles for Level Action & Proximity analysis
        """
        import time as _time
        now_ts = _time.time()
        if not force_refresh and self._telemetry_cache and (now_ts - self._telemetry_cache_ts) < 9.0:
            return self._telemetry_cache

        ist_tz = timezone(timedelta(hours=5, minutes=30))
        quotes = self.fetch_dhan_futures_quotes([54749, 54746])

        specs = [
            ("nifty", "NIFTY", "NIFTY_FUT", "54749", "NIFTY JAN FUT", 5.0),
            ("bank", "BANKNIFTY", "BANKNIFTY_FUT", "54746", "BANKNIFTY JAN FUT", 10.0),
        ]

        out: Dict[str, Any] = {
            "status": "ok",
            "dhan_connected": self.is_configured,
            "timestamp_ist": datetime.now(ist_tz).strftime("%Y-%m-%d %H:%M:%S IST"),
        }

        for key, spot_sym, fut_key, sec_id, contract_label, bin_step in specs:
            fut_res = self.fetch_dhan_candles(fut_key, interval="5m", range_str="10d")
            spot_res = self.fetch_dhan_candles(spot_sym, interval="5m", range_str="10d")

            fut_candles = (fut_res or {}).get("candles") or []
            spot_candles = (spot_res or {}).get("candles") or []

            # Group Futures candles by IST trading date
            day_map: Dict[str, List[Dict[str, Any]]] = {}
            for c in fut_candles:
                d_str = datetime.fromtimestamp(int(c["time"]), tz=ist_tz).strftime("%Y-%m-%d")
                day_map.setdefault(d_str, []).append(c)
            day_keys = sorted(day_map.keys())
            cur_day = day_keys[-1] if day_keys else None
            prev_day = day_keys[-2] if len(day_keys) >= 2 else None

            cur_bars = day_map.get(cur_day, []) if cur_day else []
            prev_bars = day_map.get(prev_day, []) if prev_day else []

            # Group Spot candles by IST trading date
            s_day_map: Dict[str, List[Dict[str, Any]]] = {}
            for c in spot_candles:
                d_str = datetime.fromtimestamp(int(c["time"]), tz=ist_tz).strftime("%Y-%m-%d")
                s_day_map.setdefault(d_str, []).append(c)
            s_days = sorted(s_day_map.keys())
            s_cur_bars = s_day_map.get(s_days[-1], []) if s_days else []
            s_prev_bars = s_day_map.get(s_days[-2], []) if len(s_days) >= 2 else []

            quote = quotes.get(sec_id, {})
            q_ohlc = quote.get("ohlc") if isinstance(quote.get("ohlc"), dict) else {}
            q_open = float(q_ohlc.get("open") or 0)
            q_high = float(q_ohlc.get("high") or 0)
            q_low = float(q_ohlc.get("low") or 0)
            q_prev_close = float(q_ohlc.get("close") or 0)
            q_ltp = float(quote.get("last_price") or 0)
            q_vol = int(quote.get("volume") or 0)
            q_oi = int(quote.get("oi") or 0)
            q_atp = float(quote.get("average_price") or 0)

            is_quote_intraday_live = q_open > 0 and q_ltp > 0

            # Futures LTP & Prev Close
            fut_price = q_ltp if q_ltp > 0 else (float(cur_bars[-1]["close"]) if cur_bars else 0.0)
            if is_quote_intraday_live and q_prev_close > 0:
                fut_prev_close = q_prev_close
            elif prev_bars:
                fut_prev_close = float(prev_bars[-1]["close"])
            elif cur_bars:
                fut_prev_close = float(cur_bars[0]["open"])
            else:
                fut_prev_close = fut_price

            if is_quote_intraday_live and quote.get("net_change") not in (None, 0):
                fut_change_pts = round(float(quote["net_change"]), 2)
            else:
                fut_change_pts = round(fut_price - fut_prev_close, 2) if fut_prev_close > 0 else 0.0
            fut_change_pct = round((fut_change_pts / fut_prev_close) * 100.0, 2) if fut_prev_close > 0 else 0.0

            # Futures Session OHLC & Range
            if is_quote_intraday_live:
                fut_open = round(q_open, 2)
                fut_high = round(max(q_high, fut_price), 2)
                fut_low = round(min(q_low, fut_price) if q_low > 0 else fut_price, 2)
                fut_close = round(fut_price, 2)
            elif cur_bars:
                fut_open = round(float(cur_bars[0]["open"]), 2)
                fut_high = round(max(float(c["high"]) for c in cur_bars), 2)
                fut_low = round(min(float(c["low"]) for c in cur_bars), 2)
                fut_close = round(float(cur_bars[-1]["close"]), 2)
            else:
                fut_open = fut_high = fut_low = fut_close = round(fut_price, 2)
            fut_range = round(max(0.0, fut_high - fut_low), 2)

            # Spot Price & Basis
            spot_price = float(s_cur_bars[-1]["close"]) if s_cur_bars else 0.0
            spot_prev_close = float(s_prev_bars[-1]["close"]) if s_prev_bars else (float(s_cur_bars[0]["open"]) if s_cur_bars else spot_price)
            spot_change_pts = round(spot_price - spot_prev_close, 2) if spot_prev_close > 0 else 0.0
            spot_change_pct = round((spot_change_pts / spot_prev_close) * 100.0, 2) if spot_prev_close > 0 else 0.0

            basis_pts = round(fut_price - spot_price, 2) if (fut_price > 0 and spot_price > 0) else 0.0
            basis_pct = round((basis_pts / spot_price) * 100.0, 2) if spot_price > 0 else 0.0
            basis_status = "PREMIUM" if basis_pts > 0.5 else ("DISCOUNT" if basis_pts < -0.5 else "PARITY")

            # Futures Volume & VWAP
            session_vol = sum(int(c.get("volume") or 0) for c in cur_bars)
            fut_volume = q_vol if q_vol > 0 else session_vol
            last_bar_volume = int(cur_bars[-1].get("volume") or 0) if cur_bars else 0

            if q_atp > 0:
                fut_vwap = round(q_atp, 2)
            elif cur_bars:
                pv_sum = 0.0
                v_sum = 0.0
                for c in cur_bars:
                    vol_c = float(c.get("volume") or 0)
                    tp = (float(c["high"]) + float(c["low"]) + float(c["close"])) / 3.0
                    pv_sum += tp * vol_c
                    v_sum += vol_c
                fut_vwap = round(pv_sum / v_sum, 2) if v_sum > 0 else fut_close
            else:
                fut_vwap = fut_close
            vwap_diff = round(fut_price - fut_vwap, 2) if fut_vwap > 0 else 0.0

            # Futures Open Interest & Buildup
            fut_oi = q_oi if q_oi > 0 else (int(cur_bars[-1].get("oi") or 0) if cur_bars else 0)
            prev_oi = int(prev_bars[-1].get("oi") or 0) if prev_bars else 0
            if prev_oi <= 0 and self.is_configured:
                # Fallback to daily historical bars for prior day OI
                hist_res = self.fetch_dhan_candles(fut_key, interval="1d", range_str="10d")
                hist_bars = (hist_res or {}).get("candles") or []
                if len(hist_bars) >= 2:
                    prev_oi = int(hist_bars[-2].get("oi") or 0)
                    if fut_oi <= 0:
                        fut_oi = int(hist_bars[-1].get("oi") or 0)

            oi_change = (fut_oi - prev_oi) if (fut_oi > 0 and prev_oi > 0) else 0
            oi_change_pct = round((oi_change / prev_oi) * 100.0, 2) if prev_oi > 0 else 0.0
            oi_day_high = int(quote.get("oi_day_high") or 0) or (max((int(c.get("oi") or 0) for c in cur_bars), default=fut_oi))
            oi_day_low = int(quote.get("oi_day_low") or 0) or (min((int(c.get("oi") or 0) for c in cur_bars if int(c.get("oi") or 0) > 0), default=fut_oi))

            if fut_change_pts >= 0 and oi_change >= 0:
                buildup = "LONG BUILDUP"
                buildup_tone = "bull"
            elif fut_change_pts < 0 and oi_change >= 0:
                buildup = "SHORT BUILDUP"
                buildup_tone = "bear"
            elif fut_change_pts >= 0 and oi_change < 0:
                buildup = "SHORT COVERING"
                buildup_tone = "cover"
            else:
                buildup = "LONG UNWINDING"
                buildup_tone = "unwind"

            # Futures PDH / PDL / PDC & Pivots
            if prev_bars:
                pdh = round(max(float(c["high"]) for c in prev_bars), 2)
                pdl = round(min(float(c["low"]) for c in prev_bars), 2)
                pdc = round(float(prev_bars[-1]["close"]), 2)
            else:
                pdh, pdl, pdc = fut_high, fut_low, fut_close

            piv_rng = pdh - pdl
            pp = round((pdh + pdl + pdc) / 3.0, 2) if piv_rng > 0 else fut_close
            r1 = round(2.0 * pp - pdl, 2)
            r2 = round(pp + piv_rng, 2)
            s1 = round(2.0 * pp - pdh, 2)
            s2 = round(pp - piv_rng, 2)
            bc = round((pdh + pdl) / 2.0, 2)
            tc = round(2.0 * pp - bc, 2)
            if tc < bc:
                tc, bc = bc, tc

            # Futures Volume Profile (Cur POC, Prev POC, VAL, VAH)
            cur_vp = self._compute_fixed_step_vp(cur_bars, bin_step=bin_step) or {"poc": fut_close, "vah": fut_high, "val": fut_low}
            prev_vp = self._compute_fixed_step_vp(prev_bars, bin_step=bin_step) if prev_bars else None

            # Live Pillar 1 Directional Bias (PDH/PDL OR 1H/15M; SIDEWAYS when unconfirmed)
            m15_bars = resample_5m_candles(fut_candles, 15)
            h1_bars = resample_5m_candles(fut_candles, 60)
            bias_info = evaluate_pillar1_direction_bias(
                pdh=pdh,
                pdl=pdl,
                today_5m=cur_bars,
                h1_candles=h1_bars,
                m15_candles=m15_bars,
            )

            out[key] = {
                "symbol": fut_key,
                "contract": contract_label,
                "session_date": cur_day or "",
                "spot_symbol": spot_sym,
                "spot_price": round(spot_price, 2),
                "spot_change_pts": spot_change_pts,
                "spot_change_pct": spot_change_pct,
                "fut_price": round(fut_price, 2),
                "fut_prev_close": round(fut_prev_close, 2),
                "fut_change_pts": fut_change_pts,
                "fut_change_pct": fut_change_pct,
                "fut_open": fut_open,
                "fut_high": fut_high,
                "fut_low": fut_low,
                "fut_close": fut_close,
                "fut_range": fut_range,
                "basis_pts": basis_pts,
                "basis_pct": basis_pct,
                "basis_status": basis_status,
                "fut_volume": fut_volume,
                "last_bar_volume": last_bar_volume,
                "fut_oi": fut_oi,
                "prev_oi": prev_oi,
                "oi_change": oi_change,
                "oi_change_pct": oi_change_pct,
                "oi_day_high": oi_day_high,
                "oi_day_low": oi_day_low,
                "buildup": buildup,
                "buildup_tone": buildup_tone,
                "fut_vwap": fut_vwap,
                "vwap_diff": vwap_diff,
                "buy_qty": int(quote.get("buy_quantity") or 0),
                "sell_qty": int(quote.get("sell_quantity") or 0),
                "pdh": pdh,
                "pdl": pdl,
                "pdc": pdc,
                "pivots": {
                    "pp": pp, "r1": r1, "r2": r2, "s1": s1, "s2": s2, "tc": tc, "bc": bc,
                },
                "volume_profile": {
                    "cur_poc": cur_vp["poc"],
                    "vah": cur_vp["vah"],
                    "val": cur_vp["val"],
                    "prev_poc": prev_vp["poc"] if prev_vp else None,
                },
                "bias": bias_info,
                "candles": fut_candles[-160:],
            }

        self._telemetry_cache = out
        self._telemetry_cache_ts = now_ts
        return out


def get_dhan_futures_service() -> DhanFuturesService:
    return DhanFuturesService.get_instance()
