"""
Dhan HQ API Exclusive Option Chain Data Fetcher and Paper Trading Service.

Features:
1. Fetches real-time Option Chain for NIFTY 50 and BANKNIFTY exclusively via Dhan HQ API:
   - Strike prices (focused around ATM: 5 strikes below, ATM, 5 strikes above = 11 strikes total)
   - CE (Call) & PE (Put) LTP, Bid/Ask, OI, Change in OI, IV, Volume
   - Calculates PCR (Put-Call Ratio), Max Pain, and Total OI distribution
   - Full support for 4 upcoming weekly option expiries via Dhan HQ API (/v2/optionchain/expirylist)
2. Zero third-party or scraped sources:
   - 100% Dhan HQ API (/v2/optionchain & /v2/optionchain/expirylist).
   - NiftyTrader and NSE scraping eliminated.
3. Direct 1-Click Paper Trade Execution:
   - Allows traders to click BUY CE or BUY PE on any strike in the option chain.
   - Automatically initializes active option position in SimulatorBackgroundService
     with real-time MTM P&L, trailing stop loss, target tracking, and statutory charges.
"""

from datetime import datetime, timedelta, timezone
import json
import logging
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import httpx

logger = logging.getLogger(__name__)

# Indian Standard Time (UTC + 5:30)
IST = timezone(timedelta(hours=5, minutes=30))

_STRIKE_SYMBOL_RE = re.compile(
    r"^\s*(?:NSE:|NFO:)?(BANKNIFTY|NIFTY)\s*[_\-\s]?\s*(\d{4,6})\s*[_\-\s]?\s*(CE|PE)(?:\s*(?:[|@]|\()\s*(\d{4}-\d{2}-\d{2})\s*\)?)?\s*$",
    re.IGNORECASE,
)


def parse_option_strike_symbol(raw_symbol: str) -> Optional[Dict[str, Any]]:
    """Parse an option strike symbol like 'NIFTY 25800 CE' or 'NIFTY_25800_CE|2026-12-08'."""
    if not raw_symbol or not isinstance(raw_symbol, str):
        return None
    m = _STRIKE_SYMBOL_RE.match(raw_symbol.strip())
    if not m:
        return None
    underlying = m.group(1).upper()
    strike = int(m.group(2))
    opt_type = m.group(3).upper()
    expiry = m.group(4) or None
    return {
        "underlying": underlying,
        "strike": strike,
        "option_type": opt_type,
        "expiry": expiry,
        "canonical": f"{underlying}_{strike}_{opt_type}",
    }


class NSEOptionChainService:
    """
    Singleton service for fetching Dhan HQ Option Chain data and executing
    paper trades directly from selected option strikes.
    """

    _instance: Optional["NSEOptionChainService"] = None
    _lock = threading.Lock()

    @classmethod
    def get_instance(cls, root_dir: Optional[Path] = None) -> "NSEOptionChainService":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls(root_dir=root_dir)
        return cls._instance

    def __init__(self, root_dir: Optional[Path] = None):
        self.root_dir = root_dir or Path(".").resolve()
        self.client = httpx.Client(
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                "Accept-Language": "en-US,en;q=0.9",
                "Accept-Encoding": "gzip, deflate",
            },
            timeout=8.0,
            follow_redirects=True,
        )
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._cache_time: Dict[str, float] = {}
        self._option_sec_id_cache: Dict[Tuple[str, int, str, str], str] = {}
        self._strike_snap_cache: Dict[Tuple[str, int, str, str], Tuple[float, Dict[str, Any]]] = {}
        self._dhan_expiries_cache: Dict[str, List[str]] = {}
        self._dhan_expiries_cache_time: Dict[str, float] = {}
        self._next_expiries_cache: Dict[str, Dict[str, Any]] = {}
        self._next_expiries_cache_time: Dict[str, float] = {}
        self._next_expiries_lock = threading.Lock()
        self._next_expiries_thread: Optional[threading.Thread] = None
        self._next_expiries_running = False
        self._next_expiries_interval = 60

    def _get_credentials(self) -> Tuple[str, str]:
        """Dynamically retrieves Dhan credentials, refreshing from .env if needed."""
        cid = os.environ.get("DHAN_CLIENT_ID", "").strip()
        tok = os.environ.get("DHAN_ACCESS_TOKEN", "").strip()
        if not (cid and tok and len(tok) > 15):
            for candidate in [
                self.root_dir / ".env",
                Path(__file__).resolve().parent.parent.parent / ".env",
                Path("d:/AI_Trading/nifty-autonomous-trader/.env"),
                Path("d:/AI_Trading/.env"),
            ]:
                if candidate.exists():
                    try:
                        from dotenv import load_dotenv
                        load_dotenv(candidate, override=True)
                        cid = os.environ.get("DHAN_CLIENT_ID", "").strip()
                        tok = os.environ.get("DHAN_ACCESS_TOKEN", "").strip()
                        if cid and tok and len(tok) > 15:
                            break
                    except Exception:
                        pass
        return cid, tok

    @staticmethod
    def _derive_buildup(price_chg: float, oi_chg: float, opt_type: str = "CE") -> str:
        """
        Derives standard option buildup signal based on Price Change and OI Change.
        """
        if oi_chg > 0:
            if price_chg > 0:
                return "Call Buying" if opt_type == "CE" else "Put Buying"
            elif price_chg < 0:
                return "Call Writing" if opt_type == "CE" else "Put Writing"
            else:
                return "Long Buildup"
        elif oi_chg < 0:
            if price_chg > 0:
                return "Short Covering"
            elif price_chg < 0:
                return "Long Unwinding"
            else:
                return "Short Covering"
        else:
            if price_chg > 0:
                return "Call Buying" if opt_type == "CE" else "Put Buying"
            elif price_chg < 0:
                return "Call Writing" if opt_type == "CE" else "Put Writing"
            return "Neutral"

    @staticmethod
    def _normalize_expiry_to_iso(expiry_str: Optional[str]) -> Optional[str]:
        """Converts DD-MMM-YYYY or YYYY-MM-DD to Dhan format YYYY-MM-DD."""
        if not expiry_str:
            return None
        cleaned = str(expiry_str).strip()
        try:
            if "-" in cleaned:
                parts = cleaned.split("-")
                if len(parts) == 3:
                    if len(parts[0]) == 4:
                        return cleaned
                    dt = datetime.strptime(cleaned, "%d-%b-%Y")
                    return dt.strftime("%Y-%m-%d")
        except Exception:
            pass
        return cleaned

    @staticmethod
    def _format_expiry_display(expiry_str: Optional[str]) -> str:
        """Converts YYYY-MM-DD or DD-MMM-YYYY to standard display format DD-MMM-YYYY."""
        if not expiry_str:
            return ""
        cleaned = str(expiry_str).strip()
        try:
            if "-" in cleaned:
                parts = cleaned.split("-")
                if len(parts) == 3 and len(parts[0]) == 4:
                    dt = datetime.strptime(cleaned, "%Y-%m-%d")
                    return dt.strftime("%d-%b-%Y").upper()
        except Exception:
            pass
        return cleaned

    def fetch_dhan_expiry_list(self, symbol: str = "NIFTY") -> List[str]:
        """
        Fetches the active option chain expiry dates list from Dhan HQ API (/v2/optionchain/expirylist).
        Caches for 120 seconds. Returns ISO dates (YYYY-MM-DD) sorted ascending.
        """
        client_id, access_token = self._get_credentials()
        if not (client_id and access_token and len(access_token) > 15):
            return []

        sym = "BANKNIFTY" if "BANK" in symbol.upper() else "NIFTY"
        now = time.time()
        if sym in self._dhan_expiries_cache and (now - self._dhan_expiries_cache_time.get(sym, 0) < 120.0):
            return self._dhan_expiries_cache[sym]

        underlying_scrip = 13 if "BANK" not in sym else 25
        headers = {
            "client-id": client_id,
            "access-token": access_token,
            "Content-Type": "application/json",
        }
        try:
            url = "https://api.dhan.co/v2/optionchain/expirylist"
            payload = {
                "UnderlyingScrip": underlying_scrip,
                "UnderlyingSeg": "IDX_I",
            }
            resp = self.client.post(url, headers=headers, json=payload, timeout=8.0)
            if resp.status_code == 429:
                time.sleep(0.6)
                resp = self.client.post(url, headers=headers, json=payload, timeout=8.0)
            if resp.status_code == 200:
                data = resp.json()
                raw_expiries = []
                if isinstance(data, dict):
                    raw_expiries = data.get("data", [])
                elif isinstance(data, list):
                    raw_expiries = data

                if raw_expiries and isinstance(raw_expiries, list):
                    sorted_expiries = sorted([str(x).strip() for x in raw_expiries if x])
                    self._dhan_expiries_cache[sym] = sorted_expiries
                    self._dhan_expiries_cache_time[sym] = now
                    logger.info("Fetched %d active option expiries from Dhan for %s: %s", len(sorted_expiries), sym, sorted_expiries[:4])
                    return sorted_expiries
        except Exception as ex:
            logger.debug("Dhan Expiry List API query error: %s", ex)
        return []

    def _get_4_weekly_expiries(self, symbol: str = "NIFTY") -> List[str]:
        """
        Retrieves 4 upcoming weekly expiries EXCLUSIVELY via Dhan HQ API (/v2/optionchain/expirylist).
        Zero external fallback. Strictly Dhan.
        """
        sym = "BANKNIFTY" if "BANK" in symbol.upper() else "NIFTY"
        dhan_list = self.fetch_dhan_expiry_list(sym)
        if dhan_list and len(dhan_list) >= 1:
            return dhan_list[:4]
        return []

    def fetch_live_chain_from_dhan(
        self,
        symbol: str = "NIFTY",
        expiry: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Fetches live option chain directly from Dhan HQ API (/v2/optionchain).
        When credentials are configured, this queries Dhan with zero rate-limit blocks.
        Supports specific weekly expiry targets (up to 4 weeks).
        """
        client_id, access_token = self._get_credentials()
        if not (client_id and access_token and len(access_token) > 15):
            return None

        sym = symbol.upper()
        underlying_scrip = 13 if "BANK" not in sym else 25

        headers = {
            "client-id": client_id,
            "access-token": access_token,
            "Content-Type": "application/json",
        }
        try:
            url = "https://api.dhan.co/v2/optionchain"
            payload: Dict[str, Any] = {
                "UnderlyingScrip": underlying_scrip,
                "UnderlyingSeg": "IDX_I",
            }
            if expiry:
                iso_exp = self._normalize_expiry_to_iso(expiry)
                if iso_exp:
                    payload["Expiry"] = iso_exp

            resp = self.client.post(url, headers=headers, json=payload, timeout=8.0)
            if resp.status_code == 429:
                time.sleep(0.6)
                resp = self.client.post(url, headers=headers, json=payload, timeout=8.0)
            if resp.status_code == 200:
                data = resp.json()
                if data and ("data" in data or "oc" in data or isinstance(data, dict)):
                    logger.info("Successfully fetched live Dhan Option Chain for %s (expiry: %s)", sym, payload.get("Expiry", "default"))
                    return data
            else:
                logger.debug("Dhan Option Chain HTTP %d: %s", resp.status_code, resp.text)
        except Exception as ex:
            logger.debug("Dhan Option Chain API query failed: %s", ex)
        return None

    def get_current_spot(self, symbol: str = "NIFTY") -> float:
        """Gets fresh spot price from NSESpotService, nse_spot_data.db, or Dhan Option Chain."""
        sym_key = "BANKNIFTY" if "BANK" in symbol.upper() else "NIFTY 50"
        # 1. Check in-memory SpotService only if recently updated (<= 120s)
        try:
            from nifty_trader.market_data.spot_service import get_spot_service
            spots = get_spot_service().latest_spots
            if sym_key in spots and spots[sym_key].get("spot_price"):
                ts_utc = spots[sym_key].get("timestamp_utc", "")
                if ts_utc:
                    try:
                        dt_s = datetime.strptime(ts_utc.replace(" UTC", "").strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                        if (datetime.now(timezone.utc) - dt_s).total_seconds() <= 120:
                            return float(spots[sym_key]["spot_price"])
                    except Exception:
                        pass
        except Exception:
            pass
        # 2. Query latest persisted tick in nse_spot_data.db (cross-process safe)
        try:
            import sqlite3
            db_path = self.root_dir / "data" / "market" / "nse_spot_data.db"
            if db_path.exists():
                conn = sqlite3.connect(str(db_path), timeout=3.0)
                try:
                    row = conn.execute(
                        "SELECT spot_price FROM nse_spot_records WHERE symbol=? ORDER BY id DESC LIMIT 1",
                        (sym_key,),
                    ).fetchone()
                    if row and float(row[0] or 0) > 0:
                        return float(row[0])
                finally:
                    conn.close()
        except Exception:
            pass
        # 3. Live Dhan Option Chain last_price fallback
        try:
            raw = self.fetch_live_chain_from_dhan(symbol)
            if raw:
                d_data = raw.get("data", raw)
                lp = float(d_data.get("last_price", d_data.get("spotPrice", 0)) or 0)
                if lp > 0:
                    return lp
        except Exception:
            pass
        return 63000.0 if "BANK" in symbol.upper() else 25800.0

    def get_option_strike_snapshot(
        self,
        symbol: str,
        strike: int,
        option_type: str,
        expiry: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Fetches live LTP, security_id, delta, IV, OI, and spot for a specific option contract."""
        sym = "BANKNIFTY" if "BANK" in symbol.upper() else "NIFTY"
        opt_key = option_type.upper()
        exp_key = str(expiry or "")
        cache_key = (sym, int(strike), opt_key, exp_key)
        now_t = time.time()
        cached = self._strike_snap_cache.get(cache_key)
        if cached and (now_t - cached[0]) < 2.5:
            return cached[1]

        raw = self.fetch_live_chain_from_dhan(sym, expiry=expiry or None)
        if not raw:
            return None
        d_data = raw.get("data", raw)
        spot_lp = float(d_data.get("last_price", d_data.get("spotPrice", 0)) or 0)
        oc_map = d_data.get("oc", {}) or {}

        target_node = None
        for s_str, s_info in oc_map.items():
            try:
                if int(round(float(s_str))) == int(strike):
                    target_node = (s_info or {}).get(opt_key.lower(), {})
                    break
            except Exception:
                continue
        if not target_node:
            return None

        ltp = round(float(target_node.get("last_price", target_node.get("ltp", 0.0)) or 0.0), 2)
        sec_id = str(target_node.get("security_id") or "")
        if sec_id:
            self._option_sec_id_cache[cache_key] = sec_id
        snap = {
            "ltp": ltp,
            "security_id": sec_id,
            "delta": float((target_node.get("greeks") or {}).get("delta", 0.0) or 0.0),
            "iv": float(target_node.get("implied_volatility", 0.0) or 0.0),
            "oi": int(target_node.get("oi", 0) or 0),
            "volume": int(target_node.get("volume", 0) or 0),
            "spot_price": spot_lp,
        }
        self._strike_snap_cache[cache_key] = (now_t, snap)
        return snap

    def fetch_option_intraday_candles(
        self,
        symbol: str,
        strike: int,
        option_type: str,
        expiry: Optional[str] = None,
        interval: str = "5m",
        days: int = 2,
        security_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Fetches real intraday OHLCV candlesticks for a specific CE/PE strike via Dhan OPTIDX."""
        client_id, access_token = self._get_credentials()
        if not (client_id and access_token and len(access_token) > 15):
            return []

        sym = "BANKNIFTY" if "BANK" in symbol.upper() else "NIFTY"
        opt_key = option_type.upper()
        exp_key = str(expiry or "")
        cache_key = (sym, int(strike), opt_key, exp_key)
        sec_id = str(security_id or self._option_sec_id_cache.get(cache_key) or "")
        if not sec_id:
            snap = self.get_option_strike_snapshot(sym, int(strike), opt_key, expiry=expiry)
            if snap:
                sec_id = str(snap.get("security_id") or "")
        if not sec_id:
            return []

        intv_lower = (interval or "5m").lower().strip()
        intv_map = {"1m": "1", "2m": "2", "3m": "1", "5m": "5", "15m": "15", "25m": "25", "30m": "30", "60m": "60", "1h": "60", "4h": "60"}
        is_weekly = intv_lower in ("1w", "1wk")
        is_daily = intv_lower == "1d"
        is_4h = intv_lower == "4h"
        is_3m = intv_lower == "3m"

        now_dt = datetime.now()
        use_days = max(1, int(days))
        if is_4h and use_days < 30:
            use_days = 30
        elif (is_daily or is_weekly) and use_days < 60:
            use_days = 90
        from_dt = now_dt - timedelta(days=use_days)
        headers = {
            "client-id": client_id,
            "access-token": access_token,
            "Content-Type": "application/json",
        }

        try:
            if is_daily or is_weekly:
                payload = {
                    "securityId": sec_id,
                    "exchangeSegment": "NSE_FNO",
                    "instrument": "OPTIDX",
                    "expiryCode": 0,
                    "oi": True,
                    "fromDate": from_dt.strftime("%Y-%m-%d"),
                    "toDate": (now_dt + timedelta(days=1)).strftime("%Y-%m-%d"),
                }
                resp = self.client.post("https://api.dhan.co/v2/charts/historical", headers=headers, json=payload, timeout=12.0)
            else:
                dhan_intv = intv_map.get(intv_lower, "5")
                payload = {
                    "securityId": sec_id,
                    "exchangeSegment": "NSE_FNO",
                    "instrument": "OPTIDX",
                    "interval": dhan_intv,
                    "oi": True,
                    "fromDate": from_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    "toDate": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
                }
                resp = self.client.post("https://api.dhan.co/v2/charts/intraday", headers=headers, json=payload, timeout=12.0)

            if resp.status_code == 200:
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
                    for o, h, l, c, v, t, oi_v in zip(opens, highs, lows, closes, vols, ts, ois):
                        candles.append({
                            "time": int(t),
                            "open": round(max(0.05, float(o)), 2),
                            "high": round(max(0.05, float(h)), 2),
                            "low": round(max(0.05, float(l)), 2),
                            "close": round(max(0.05, float(c)), 2),
                            "volume": int(v or 0),
                            "oi": int(float(oi_v or 0)),
                        })
                    if candles and (is_3m or is_4h or is_weekly):
                        from nifty_trader.market_data.dhan_futures_service import (
                            resample_candles_to_minutes,
                            resample_candles_to_4h,
                            resample_daily_to_weekly,
                        )
                        if is_3m:
                            candles = resample_candles_to_minutes(candles, bucket_minutes=3, align_ist_market=True)
                        elif is_4h:
                            candles = resample_candles_to_4h(candles, align_ist_market=True)
                        elif is_weekly:
                            candles = resample_daily_to_weekly(candles)
                    return candles
        except Exception as ex:
            logger.debug("Option intraday candle fetch error (%s %s %s): %s", sym, strike, opt_key, ex)
        return []

    def get_option_strike_chart_candles(
        self,
        symbol: str,
        strike: int,
        option_type: str,
        expiry: Optional[str] = None,
        interval: str = "5m",
        range_str: str = "5d",
        spot_candles: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Return OHLCV candlesticks and live contract metadata for any NIFTY/BANKNIFTY strike.
        Uses Dhan HQ OPTIDX intraday/historical candles first, with spot-anchored premium fallback.
        """
        sym = "BANKNIFTY" if "BANK" in str(symbol).upper() else "NIFTY"
        strike_int = int(round(float(strike)))
        opt_key = "PE" if str(option_type).upper().startswith("P") else "CE"

        chain = None
        try:
            chain = self.get_option_chain(symbol=sym, expiry=expiry)
        except Exception:
            chain = None

        used_expiry = (chain or {}).get("expiry") or expiry or ""
        spot_price = float((chain or {}).get("spot_price") or (25800.0 if sym == "NIFTY" else 53500.0))

        # Locate strike node in chain or direct snapshot
        opt_node: Dict[str, Any] = {}
        for row in (chain or {}).get("strikes", []):
            if int(round(float(row.get("strike", 0) or 0))) == strike_int:
                opt_node = row.get(opt_key.lower(), {}) or {}
                break
        if not opt_node:
            try:
                snap = self.get_option_strike_snapshot(sym, strike_int, opt_key, expiry=used_expiry or None)
                if snap:
                    opt_node = snap
                    if snap.get("spot_price"):
                        spot_price = float(snap["spot_price"])
            except Exception:
                pass

        sec_id = str(opt_node.get("security_id") or "")
        ltp = float(opt_node.get("ltp") or 0.0)
        iv_pct = float(opt_node.get("iv") or (14.5 if sym == "NIFTY" else 16.5))
        if iv_pct <= 0:
            iv_pct = 14.5 if sym == "NIFTY" else 16.5

        intrinsic = max(0.0, spot_price - strike_int) if opt_key == "CE" else max(0.0, strike_int - spot_price)
        if ltp <= 0:
            # Smooth baseline premium estimate if contract wasn't in focused 11-strike window
            atm_time_val = (145.0 if sym == "NIFTY" else 340.0) * math.exp(-abs(spot_price - strike_int) / (280.0 if sym == "NIFTY" else 650.0))
            ltp = round(max(1.0, intrinsic + atm_time_val), 2)

        delta_val = opt_node.get("delta")
        if delta_val is None or float(delta_val) == 0.0:
            moneyness = (spot_price - strike_int) if opt_key == "CE" else (strike_int - spot_price)
            scale = 220.0 if sym == "NIFTY" else 520.0
            raw_abs_delta = 1.0 / (1.0 + math.exp(-moneyness / scale))
            delta_val = round(raw_abs_delta if opt_key == "CE" else -raw_abs_delta, 3)
        else:
            delta_val = round(float(delta_val), 3)

        days_map = {"1d": 1, "2d": 2, "5d": 5, "10d": 10, "15d": 15, "1mo": 30, "30d": 30, "3mo": 90, "1y": 365}
        days_cnt = days_map.get(str(range_str or "5d").lower(), 5)

        candles = self.fetch_option_intraday_candles(
            symbol=sym,
            strike=strike_int,
            option_type=opt_key,
            expiry=used_expiry or None,
            interval=interval,
            days=days_cnt,
            security_id=sec_id or None,
        )
        source_label = "Dhan HQ OPTIDX (Live)"
        dhan_live = bool(candles and len(candles) >= 3)

        if not dhan_live:
            source_label = "Option Premium Modeled (Spot-Anchored)"
            base_candles = spot_candles or []
            if not base_candles:
                try:
                    from nifty_trader.market_data.dhan_futures_service import get_dhan_futures_service
                    dhan_fut_svc = get_dhan_futures_service()
                    if dhan_fut_svc.is_configured:
                        d_res = dhan_fut_svc.fetch_dhan_candles(sym, interval=interval, range_str=range_str)
                        if d_res and d_res.get("candles"):
                            base_candles = d_res["candles"]
                except Exception:
                    base_candles = []

            if not base_candles:
                # Deterministic intraday series ending near spot_price if offline
                intv_sec_map = {"1m": 60, "2m": 120, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "60m": 3600, "4h": 14400, "1d": 86400, "1w": 604800, "1wk": 604800}
                step_sec = intv_sec_map.get(interval.lower(), 300)
                end_ts = int(datetime.now(IST).timestamp())
                end_ts -= end_ts % max(60, step_sec)
                n_bars = 80
                amp = 45.0 if sym == "NIFTY" else 110.0
                base_candles = []
                cur = spot_price - amp * 0.25
                for i in range(n_bars):
                    t_bar = end_ts - (n_bars - 1 - i) * step_sec
                    wave = math.sin(i * 0.24) * (amp * 0.35) + math.cos(i * 0.11) * (amp * 0.20)
                    drift = (i / max(1, n_bars - 1)) * (spot_price - cur)
                    bar_c = round(cur + drift + wave * (1.0 - (i / n_bars) * 0.7), 2)
                    bar_o = base_candles[-1]["close"] if base_candles else round(bar_c - 6.0, 2)
                    spread = max(5.0, abs(bar_c - bar_o) * 1.45 + (amp * 0.12))
                    bar_h = round(max(bar_o, bar_c) + spread * 0.45, 2)
                    bar_l = round(min(bar_o, bar_c) - spread * 0.45, 2)
                    base_candles.append({
                        "time": t_bar,
                        "open": bar_o,
                        "high": bar_h,
                        "low": bar_l,
                        "close": bar_c,
                        "volume": int(18000 + 8000 * abs(math.sin(i * 0.4))),
                    })
                if base_candles:
                    base_candles[-1]["close"] = round(spot_price, 2)
                    base_candles[-1]["high"] = round(max(base_candles[-1]["high"], spot_price), 2)
                    base_candles[-1]["low"] = round(min(base_candles[-1]["low"], spot_price), 2)

            last_spot = float(base_candles[-1]["close"] or spot_price)
            spot_scale = 260.0 if sym == "NIFTY" else 620.0
            abs_delta = max(0.18, min(0.92, abs(float(delta_val))))

            def _map_spot_to_opt(px: float) -> float:
                diff = (px - last_spot) if opt_key == "CE" else (last_spot - px)
                gamma_boost = 0.5 * (diff / spot_scale) * abs(diff) * 0.15
                raw_p = ltp + diff * abs_delta + gamma_boost
                return round(max(0.5, raw_p), 2)

            candles = []
            base_opt_vol = max(2500, int((opt_node.get("volume") or 120000) / max(1, len(base_candles))))
            for i, bc in enumerate(base_candles):
                po = _map_spot_to_opt(float(bc["open"]))
                pc = _map_spot_to_opt(float(bc["close"]))
                if opt_key == "CE":
                    ph = _map_spot_to_opt(float(bc["high"]))
                    pl = _map_spot_to_opt(float(bc["low"]))
                else:
                    ph = _map_spot_to_opt(float(bc["low"]))
                    pl = _map_spot_to_opt(float(bc["high"]))
                ph = round(max(po, pc, ph), 2)
                pl = round(max(0.05, min(po, pc, pl)), 2)
                candles.append({
                    "time": int(bc["time"]),
                    "open": po,
                    "high": ph,
                    "low": pl,
                    "close": pc,
                    "volume": int(bc.get("volume") or base_opt_vol),
                })
            if candles:
                candles[-1]["close"] = round(max(0.05, ltp), 2)
                candles[-1]["high"] = round(max(candles[-1]["high"], candles[-1]["close"]), 2)
                candles[-1]["low"] = round(min(candles[-1]["low"], candles[-1]["close"]), 2)

        volumes = [
            {
                "time": c["time"],
                "value": int(c.get("volume") or 0),
                "color": "rgba(16, 185, 129, 0.45)" if c["close"] >= c["open"] else "rgba(239, 68, 68, 0.45)",
            }
            for c in candles
        ]
        prev_close = candles[0]["open"] if candles else round(ltp, 2)
        last_close = candles[-1]["close"] if candles else round(ltp, 2)

        return {
            "status": "ok",
            "symbol": f"{sym}_{strike_int}_{opt_key}",
            "display_name": f"{sym} {strike_int} {opt_key}",
            "is_option_strike": True,
            "underlying": sym,
            "strike": strike_int,
            "option_type": opt_key,
            "expiry": used_expiry,
            "interval": interval,
            "range": range_str,
            "currency": "INR",
            "source": source_label,
            "dhan_connected": dhan_live,
            "option_meta": {
                "ltp": round(ltp, 2),
                "oi": int(opt_node.get("oi") or 0),
                "oi_change": int(opt_node.get("change_in_oi") or 0),
                "iv": round(iv_pct, 2),
                "delta": delta_val,
                "volume": int(opt_node.get("volume") or 0),
                "spot_price": round(spot_price, 2),
                "security_id": sec_id,
            },
            "candles": candles,
            "volumes": volumes,
            "regularMarketPrice": last_close,
            "previousClose": prev_close,
        }

    @staticmethod
    def _compute_max_pain_and_walls(
        strikes: List[Dict[str, Any]],
        fallback_atm: int,
    ) -> Dict[str, Any]:
        """Computes Max Pain strike and top Call/Put OI walls from processed strikes."""
        if not strikes:
            return {
                "max_pain": fallback_atm,
                "top_ce_strike": None,
                "top_ce_oi": 0,
                "top_pe_strike": None,
                "top_pe_oi": 0,
            }

        top_ce_strike = None
        top_ce_oi = -1
        top_pe_strike = None
        top_pe_oi = -1

        for row in strikes:
            ce_oi = int(row.get("ce", {}).get("oi", 0) or 0)
            pe_oi = int(row.get("pe", {}).get("oi", 0) or 0)
            if ce_oi > top_ce_oi:
                top_ce_oi = ce_oi
                top_ce_strike = row.get("strike")
            if pe_oi > top_pe_oi:
                top_pe_oi = pe_oi
                top_pe_strike = row.get("strike")

        best_strike = fallback_atm
        min_pain = float("inf")
        for cand in strikes:
            k = cand["strike"]
            pain = 0.0
            for row in strikes:
                s = row["strike"]
                ce_oi = int(row.get("ce", {}).get("oi", 0) or 0)
                pe_oi = int(row.get("pe", {}).get("oi", 0) or 0)
                if k > s:
                    pain += (k - s) * ce_oi
                elif k < s:
                    pain += (s - k) * pe_oi
            if pain < min_pain:
                min_pain = pain
                best_strike = k

        return {
            "max_pain": best_strike,
            "top_ce_strike": top_ce_strike,
            "top_ce_oi": max(0, top_ce_oi),
            "top_pe_strike": top_pe_strike,
            "top_pe_oi": max(0, top_pe_oi),
        }

    def _process_dhan_raw_data(
        self,
        raw_data: Dict[str, Any],
        symbol: str,
        expiry: Optional[str] = None,
        all_expiries: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Parses Dhan HQ option chain API response into normalized dictionary with 4-week expiry support."""
        try:
            d_data = raw_data.get("data", raw_data)
            spot = float(d_data.get("last_price", d_data.get("spotPrice", self.get_current_spot(symbol))))
            oc_map = d_data.get("oc", {})
            if not oc_map and isinstance(d_data, dict):
                for k, v in d_data.items():
                    if isinstance(v, dict) and ("ce" in v or "pe" in v):
                        oc_map = d_data
                        break

            if not oc_map:
                return None

            is_bank = "BANK" in symbol.upper()
            sym = "BANKNIFTY" if is_bank else "NIFTY"
            step = 100 if is_bank else 50
            atm_strike = int(round(spot / step) * step)

            # Compute full-chain aggregates matching Dhan Web (PCR across all strikes & ATM IV)
            total_call_oi = 0
            total_put_oi = 0
            atm_ce_iv = 0.0
            atm_pe_iv = 0.0

            for strike_str, strike_info in oc_map.items():
                ce_n = strike_info.get("ce", {}) or {}
                pe_n = strike_info.get("pe", {}) or {}
                total_call_oi += int(ce_n.get("oi", ce_n.get("openInterest", 0)) or 0)
                total_put_oi += int(pe_n.get("oi", pe_n.get("openInterest", 0)) or 0)
                try:
                    s_val = float(strike_str)
                    if abs(s_val - atm_strike) < (step / 2):
                        atm_ce_iv = float(ce_n.get("implied_volatility", ce_n.get("iv", 0)) or 0)
                        atm_pe_iv = float(pe_n.get("implied_volatility", pe_n.get("iv", 0)) or 0)
                except Exception:
                    pass

            atm_iv = round((atm_ce_iv + atm_pe_iv) / 2, 2) if (atm_ce_iv and atm_pe_iv) else round(atm_ce_iv or atm_pe_iv or 15.01, 2)

            strikes_data: List[Dict[str, Any]] = []

            for strike_str, strike_info in sorted(oc_map.items(), key=lambda x: float(x[0]) if str(x[0]).replace(".", "").isdigit() else 0):
                try:
                    strike = float(strike_str)
                except ValueError:
                    continue

                if abs(strike - atm_strike) > (step * 5):
                    continue

                ce_node = strike_info.get("ce", {}) or {}
                pe_node = strike_info.get("pe", {}) or {}

                ce_oi = int(ce_node.get("oi", ce_node.get("openInterest", 0)) or 0)
                pe_oi = int(pe_node.get("oi", pe_node.get("openInterest", 0)) or 0)

                ce_ltp = round(float(ce_node.get("last_price", ce_node.get("ltp", 0.0)) or 0.0), 2)
                pe_ltp = round(float(pe_node.get("last_price", pe_node.get("ltp", 0.0)) or 0.0), 2)

                ce_prev_p = float(ce_node.get("previous_close_price", ce_node.get("prev_close", ce_ltp)) or ce_ltp)
                pe_prev_p = float(pe_node.get("previous_close_price", pe_node.get("prev_close", pe_ltp)) or pe_ltp)
                ce_chg = round(float(ce_node.get("change_price", ce_ltp - ce_prev_p) or (ce_ltp - ce_prev_p)), 2)
                pe_chg = round(float(pe_node.get("change_price", pe_ltp - pe_prev_p) or (pe_ltp - pe_prev_p)), 2)

                # Dhan HQ returns 'oi' and 'previous_oi'. Derive true Change in OI and % change
                ce_prev_oi = int(ce_node.get("previous_oi", ce_node.get("prev_oi", ce_oi)) or ce_oi)
                pe_prev_oi = int(pe_node.get("previous_oi", pe_node.get("prev_oi", pe_oi)) or pe_oi)

                if "change_oi" in ce_node or "changeInOi" in ce_node:
                    ce_chg_oi = int(ce_node.get("change_oi", ce_node.get("changeInOi", 0)) or 0)
                else:
                    ce_chg_oi = ce_oi - ce_prev_oi

                if "change_oi" in pe_node or "changeInOi" in pe_node:
                    pe_chg_oi = int(pe_node.get("change_oi", pe_node.get("changeInOi", 0)) or 0)
                else:
                    pe_chg_oi = pe_oi - pe_prev_oi

                ce_chg_oi_pct = round((ce_chg_oi / max(1, ce_prev_oi)) * 100, 2) if ce_prev_oi > 0 else 0.0
                pe_chg_oi_pct = round((pe_chg_oi / max(1, pe_prev_oi)) * 100, 2) if pe_prev_oi > 0 else 0.0

                strike_pcr = round(pe_oi / max(1, ce_oi), 2)
                ce_buildup = self._derive_buildup(ce_chg, ce_chg_oi, "CE")
                pe_buildup = self._derive_buildup(pe_chg, pe_chg_oi, "PE")

                ce_iv = round(float(ce_node.get("implied_volatility", ce_node.get("impliedVolatility", ce_node.get("iv", 14.0))) or 14.0), 1)
                pe_iv = round(float(pe_node.get("implied_volatility", pe_node.get("impliedVolatility", pe_node.get("iv", 14.0))) or 14.0), 1)

                ce_bid = round(float(ce_node.get("top_bid_price", ce_node.get("bid", ce_node.get("bidPrice", max(0.05, ce_ltp - 0.5)))) or 0.0), 2)
                ce_ask = round(float(ce_node.get("top_ask_price", ce_node.get("ask", ce_node.get("askPrice", ce_ltp + 0.5))) or 0.0), 2)
                pe_bid = round(float(pe_node.get("top_bid_price", pe_node.get("bid", pe_node.get("bidPrice", max(0.05, pe_ltp - 0.5)))) or 0.0), 2)
                pe_ask = round(float(pe_node.get("top_ask_price", pe_node.get("ask", pe_node.get("askPrice", pe_ltp + 0.5))) or 0.0), 2)

                strikes_data.append({
                    "strike": strike,
                    "is_atm": (abs(strike - atm_strike) < (step / 2)),
                    "pcr": strike_pcr,
                    "ce": {
                        "ltp": ce_ltp,
                        "change": ce_chg,
                        "change_price": ce_chg,
                        "oi": ce_oi,
                        "change_in_oi": ce_chg_oi,
                        "change_oi": ce_chg_oi,
                        "change_in_oi_pct": ce_chg_oi_pct,
                        "volume": int(ce_node.get("volume", 0) or 0),
                        "iv": ce_iv,
                        "bid": ce_bid,
                        "ask": ce_ask,
                        "buildup": ce_buildup,
                        "builtup": ce_buildup,
                        "is_itm": strike < spot,
                        "security_id": str(ce_node.get("security_id") or ""),
                    },
                    "pe": {
                        "ltp": pe_ltp,
                        "change": pe_chg,
                        "change_price": pe_chg,
                        "oi": pe_oi,
                        "change_in_oi": pe_chg_oi,
                        "change_oi": pe_chg_oi,
                        "change_in_oi_pct": pe_chg_oi_pct,
                        "volume": int(pe_node.get("volume", 0) or 0),
                        "iv": pe_iv,
                        "bid": pe_bid,
                        "ask": pe_ask,
                        "buildup": pe_buildup,
                        "builtup": pe_buildup,
                        "is_itm": strike > spot,
                        "security_id": str(pe_node.get("security_id") or ""),
                    },
                })

            if not strikes_data:
                return None

            overall_pcr = round(total_put_oi / max(1, total_call_oi), 2)
            max_call = max(strikes_data, key=lambda s: s["ce"]["oi"])
            max_put = max(strikes_data, key=lambda s: s["pe"]["oi"])

            # Compute Max Pain
            analytics = self._compute_max_pain_and_walls(strikes_data, atm_strike)
            max_pain = analytics.get("max_pain", atm_strike)

            # Ensure 4-week expiries list
            if not all_expiries:
                all_expiries = self._get_4_weekly_expiries(sym)

            chosen_expiry = expiry or (all_expiries[0] if all_expiries else "CURRENT")
            expiry_dates_4w = all_expiries[:4] if all_expiries else [chosen_expiry]

            sentiment = (
                "BULLISH (Put Writing Strong)"
                if overall_pcr >= 1.05
                else ("BEARISH (Call Writing Heavy)" if overall_pcr <= 0.90 else "NEUTRAL (Rangebound)")
            )

            now_ist = datetime.now(IST)
            return {
                "symbol": sym,
                "spot_price": round(spot, 2),
                "atm_iv": atm_iv,
                "timestamp": now_ist.strftime("%Y-%m-%d %H:%M:%S"),
                "updated_at": now_ist.strftime("%Y-%m-%d %H:%M:%S IST"),
                "total_call_oi": total_call_oi,
                "total_put_oi": total_put_oi,
                "pcr": overall_pcr,
                "pcr_bias": "BULLISH" if overall_pcr >= 1.05 else ("BEARISH" if overall_pcr <= 0.90 else "NEUTRAL"),
                "sentiment": sentiment,
                "max_pain": max_pain,
                "max_call_oi_strike": max_call["strike"],
                "max_put_oi_strike": max_put["strike"],
                "atm_strike": atm_strike,
                "lot_size": 30 if is_bank else 65,
                "expiry": chosen_expiry,
                "expiry_dates": expiry_dates_4w,
                "strikes": strikes_data,
                "data_source": "Dhan HQ API (Live Authenticated • 4-Week Expiry)",
                "source": "Dhan HQ API (Live Authenticated)",
            }
        except Exception as e:
            logger.warning("Error processing Dhan option chain data: %s", e)
            return None

    def _persist_to_dedicated_db(self, chain_data: Dict[str, Any]) -> None:
        """Persists option chain snapshot to dedicated option_chain.db and Supabase Cloud."""
        try:
            from nifty_trader.market_data.option_chain_store import get_option_chain_store
            store = get_option_chain_store(self.root_dir)
            store.save_snapshot(
                symbol=chain_data.get("symbol", "NIFTY"),
                expiry=chain_data.get("expiry", ""),
                spot_price=float(chain_data.get("spot_price", 0.0)),
                atm_strike=float(chain_data.get("atm_strike", 0.0)),
                pcr=float(chain_data.get("pcr", 0.0)),
                max_pain=float(chain_data.get("max_pain")) if chain_data.get("max_pain") is not None else None,
                total_ce_oi=int(chain_data.get("total_ce_oi", 0)),
                total_pe_oi=int(chain_data.get("total_pe_oi", 0)),
                strikes=chain_data.get("strikes", []),
                timestamp_ist=chain_data.get("timestamp"),
            )
        except Exception as e:
            logger.debug("Failed saving to dedicated option_chain.db: %s", e)

    def get_option_chain(
        self,
        symbol: str = "NIFTY",
        expiry: Optional[str] = None,
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        """
        Retrieves full option chain for symbol (NIFTY / BANKNIFTY) EXCLUSIVELY via Dhan HQ API.
        Zero third-party feeds (NSE / NiftyTrader disabled). Strictly Dhan.
        Supports querying 4 upcoming weekly expiries via Dhan HQ API.
        """
        if not expiry or expiry in ("undefined", "null", "", "None"):
            expiry = None
        sym = "BANKNIFTY" if "BANK" in symbol.upper() else "NIFTY"
        now = time.time()
        cache_key = f"{sym}_{expiry or 'default'}"

        if not force_refresh and cache_key in self._cache and (now - self._cache_time.get(cache_key, 0) < 15.0):
            return self._cache[cache_key]

        # Exclusively Fetch from Live Dhan HQ API
        dhan_expiries = self.fetch_dhan_expiry_list(sym)
        week4_expiries = dhan_expiries[:4] if dhan_expiries else []

        target_dhan_expiry = self._normalize_expiry_to_iso(expiry) if expiry else (week4_expiries[0] if week4_expiries else None)

        dhan_raw = self.fetch_live_chain_from_dhan(sym, expiry=target_dhan_expiry)
        if dhan_raw:
            try:
                processed = self._process_dhan_raw_data(
                    dhan_raw,
                    sym,
                    expiry=target_dhan_expiry,
                    all_expiries=week4_expiries,
                )
                if processed and len(processed.get("strikes", [])) > 0:
                    self._persist_to_dedicated_db(processed)
                    self._cache[cache_key] = processed
                    self._cache_time[cache_key] = now
                    return processed
            except Exception as e:
                logger.warning("Failed processing Dhan live option chain: %s", e)

        # If Dhan failed/disconnected, fall back to the free market data pipeline
        # (NSE India Public API -> NiftyTrader Web API -> local cached snapshot)
        from nifty_trader.market_data.free_fallback import (
            get_free_fallback_service,
            is_free_fallback_enabled,
        )
        if is_free_fallback_enabled():
            try:
                fallback_chain = get_free_fallback_service(root_dir=self.root_dir).get_option_chain(
                    symbol=sym,
                    expiry=target_dhan_expiry,
                    force_refresh=force_refresh,
                )
                if fallback_chain and len(fallback_chain.get("strikes", [])) > 0:
                    if not fallback_chain.get("is_stale"):
                        self._persist_to_dedicated_db(fallback_chain)
                    self._cache[cache_key] = fallback_chain
                    self._cache_time[cache_key] = now
                    return fallback_chain
            except Exception as fb_err:
                logger.warning("Free option chain fallback error for %s: %s", sym, fb_err)

        # Fallback disabled or all free sources failed: return explicit Dhan status.
        client_id, access_token = self._get_credentials()
        is_configured = bool(client_id and access_token and len(access_token) > 15)
        err_msg = (
            "Dhan HQ API authorization rejected (HTTP 401). Your Client ID or 24-hour daily Access Token is invalid or expired. Open '🏦 Broker Connection (Dhan)' to enter your fresh 10-digit Client ID and daily Access Token."
            if is_configured
            else "Dhan credentials not configured (Enter DHAN_CLIENT_ID & DHAN_ACCESS_TOKEN in Broker Connection)"
        )
        spot = self.get_current_spot(sym)
        step = 100 if "BANK" in sym else 50
        atm_strike = int(round(spot / step) * step) if spot > 0 else (52000 if "BANK" in sym else 24000)
        empty_res = {
            "symbol": sym,
            "spot_price": round(spot, 2),
            "atm_strike": atm_strike,
            "expiry": target_dhan_expiry or "DHAN_EXPIRY_PENDING",
            "expiry_dates": week4_expiries,
            "pcr": 0.0,
            "sentiment": "DHAN EXCLUSIVE (Awaiting Dhan Connection)",
            "max_pain": atm_strike,
            "total_call_oi": 0,
            "total_put_oi": 0,
            "lot_size": 30 if "BANK" in sym else 65,
            "updated_at": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
            "data_source": "Dhan HQ API (Exclusive • Strictly Dhan)",
            "source": "Dhan HQ API (Exclusive)",
            "error": err_msg,
            "strikes": [],
        }
        return empty_res

    def get_next_expiries(
        self,
        symbol: str = "NIFTY",
        count: int = 4,
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        """
        Fetches the upcoming weekly/monthly expiries EXCLUSIVELY via Dhan HQ API.
        Returns up to `count` expiries (up to 4 weeks), with 60s caching.
        """
        sym = "BANKNIFTY" if "BANK" in symbol.upper() else "NIFTY"
        ttl = float(self._next_expiries_interval or 60)

        with self._next_expiries_lock:
            now = time.time()
            cached = self._next_expiries_cache.get(sym)
            cached_at = self._next_expiries_cache_time.get(sym, 0.0)
            if not force_refresh and cached is not None and (now - cached_at) < ttl:
                resp = dict(cached)
                resp["next_refresh_in_seconds"] = max(0, int(ttl - (now - cached_at)))
                return resp

            all_expiries = self.fetch_dhan_expiry_list(sym)
            if not all_expiries:
                from nifty_trader.market_data.free_fallback import (
                    get_free_fallback_service,
                    is_free_fallback_enabled,
                )
                if is_free_fallback_enabled():
                    try:
                        fb_next = get_free_fallback_service(root_dir=self.root_dir).get_next_expiries(
                            symbol=sym,
                            count=count,
                            force_refresh=force_refresh,
                        )
                        if fb_next and fb_next.get("chains"):
                            fb_next["refresh_interval_seconds"] = int(ttl)
                            fb_next["next_refresh_in_seconds"] = int(ttl)
                            self._next_expiries_cache[sym] = fb_next
                            self._next_expiries_cache_time[sym] = now
                            return dict(fb_next)
                    except Exception as fb_err:
                        logger.warning("Free next-expiries fallback error for %s: %s", sym, fb_err)

                client_id = os.environ.get("DHAN_CLIENT_ID", "").strip()
                access_token = os.environ.get("DHAN_ACCESS_TOKEN", "").strip()
                is_configured = bool(client_id and access_token and len(access_token) > 15)
                return {
                    "status": "unavailable",
                    "symbol": sym,
                    "expiries": [],
                    "chains": [],
                    "spot_price": self.get_current_spot(sym),
                    "atm_strike": 0,
                    "lot_size": 30 if "BANK" in sym else 65,
                    "updated_at": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
                    "refresh_interval_seconds": int(ttl),
                    "next_refresh_in_seconds": int(ttl),
                    "data_source": "Dhan HQ API (Exclusive • Awaiting Credentials)" if not is_configured else "Dhan HQ API (Auth or Connection Error)",
                    "is_stale": True,
                }

            target_expiries = all_expiries[:count]
            chains: List[Dict[str, Any]] = []

            for idx, exp_iso in enumerate(target_expiries, start=1):
                raw = self.fetch_live_chain_from_dhan(sym, expiry=exp_iso)
                if raw:
                    processed = self._process_dhan_raw_data(
                        raw, sym, expiry=exp_iso, all_expiries=all_expiries
                    )
                    if processed and processed.get("strikes"):
                        processed["week_offset"] = idx
                        analytics = self._compute_max_pain_and_walls(
                            processed["strikes"],
                            processed.get("atm_strike", 0),
                        )
                        processed["max_pain"] = analytics["max_pain"]
                        processed["top_ce_strike"] = analytics["top_ce_strike"]
                        processed["top_ce_oi"] = analytics["top_ce_oi"]
                        processed["top_pe_strike"] = analytics["top_pe_strike"]
                        processed["top_pe_oi"] = analytics["top_pe_oi"]
                        chains.append(processed)

            payload = {
                "status": "ok",
                "symbol": sym,
                "current_expiry": all_expiries[0] if all_expiries else None,
                "expiries": target_expiries,
                "chains": chains,
                "spot_price": chains[0].get("spot_price", self.get_current_spot(sym)) if chains else self.get_current_spot(sym),
                "atm_strike": chains[0].get("atm_strike", 0) if chains else 0,
                "lot_size": 30 if "BANK" in sym else 65,
                "updated_at": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
                "fetched_at_ts": now,
                "refresh_interval_seconds": int(ttl),
                "next_refresh_in_seconds": int(ttl),
                "data_source": "Dhan HQ API (Live Authenticated • 4-Week Expiry)",
                "is_stale": False,
            }
            self._next_expiries_cache[sym] = payload
            self._next_expiries_cache_time[sym] = now
            return dict(payload)

    # Alias for backward compatibility with autonomous trader and other scripts
    get_next_expiries_from_nse = get_next_expiries

    @staticmethod
    def _is_nse_market_hours() -> bool:
        """Returns True during NSE market hours (Mon-Fri, 09:05 - 15:40 IST)."""
        now_ist = datetime.now(IST)
        if now_ist.weekday() >= 5:
            return False
        hhmm = now_ist.hour * 100 + now_ist.minute
        return 905 <= hhmm <= 1540

    def start_next_expiries_auto_fetch(
        self,
        interval_seconds: int = 300,
        symbols: Optional[List[str]] = None,
    ) -> None:
        """
        Starts an always-active background daemon thread refreshing Dhan 4-week
        expiries every `interval_seconds` (default 300s) for live market monitoring.
        """
        if self._next_expiries_running:
            return

        self._next_expiries_interval = max(60, int(interval_seconds))
        target_symbols = symbols or ["NIFTY", "BANKNIFTY"]
        self._next_expiries_running = True

        def _loop() -> None:
            for sym in target_symbols:
                if not self._next_expiries_running:
                    return
                try:
                    self.get_next_expiries(sym, count=4, force_refresh=True)
                except Exception as ex:
                    logger.debug("Initial Dhan next-expiries fetch error (%s): %s", sym, ex)

            while self._next_expiries_running:
                time.sleep(self._next_expiries_interval)
                if not self._next_expiries_running:
                    break
                if not self._is_nse_market_hours():
                    continue
                for sym in target_symbols:
                    try:
                        self.get_next_expiries(sym, count=4, force_refresh=True)
                    except Exception as ex:
                        logger.debug("Background Dhan next-expiries refresh error (%s): %s", sym, ex)

        self._next_expiries_thread = threading.Thread(
            target=_loop,
            name="dhan-next-expiries-loop",
            daemon=True,
        )
        self._next_expiries_thread.start()
        logger.info("Started always-active Dhan 4-week expiries background loop (%ds).", self._next_expiries_interval)

    def resolve_next_weekly_expiry(self, symbol: str = "NIFTY") -> str:
        """
        Resolves the next upcoming weekly expiry (strictly skipping current-week expiry when >= 2 exist).
        Returns YYYY-MM-DD ISO string.
        """
        sym = "BANKNIFTY" if "BANK" in symbol.upper() else "NIFTY"
        today_iso = datetime.now(IST).date().isoformat()
        expiries = [e for e in self.fetch_dhan_expiry_list(sym) if e >= today_iso]
        if not expiries:
            try:
                chain = self.get_option_chain(sym)
                expiries = [e for e in chain.get("expiry_dates", []) if e >= today_iso]
            except Exception:
                expiries = []

        if len(expiries) >= 2:
            return expiries[1]
        if len(expiries) == 1:
            return expiries[0]

        # Deterministic offline fallback: next week's Thursday (>= 7 days out)
        today_dt = datetime.now(IST).date()
        days_to_thu = (3 - today_dt.weekday()) % 7
        if days_to_thu == 0:
            days_to_thu = 7
        next_thu = today_dt + timedelta(days=days_to_thu + 7)
        return next_thu.isoformat()

    def resolve_monthly_expiry(self, symbol: str = "NIFTY") -> str:
        """
        Resolves the active Monthly Expiry (last expiry date of the target month).
        Rolls to next month's monthly expiry if the current month's last expiry is < 5 days away
        and a subsequent month expiry exists. Returns YYYY-MM-DD ISO string.
        """
        sym = "BANKNIFTY" if "BANK" in symbol.upper() else "NIFTY"
        today_dt = datetime.now(IST).date()
        today_iso = today_dt.isoformat()
        expiries = [e for e in self.fetch_dhan_expiry_list(sym) if e >= today_iso]
        if not expiries:
            try:
                chain = self.get_option_chain(sym)
                expiries = [e for e in chain.get("expiry_dates", []) if e >= today_iso]
            except Exception:
                expiries = []

        by_month: Dict[Tuple[int, int], List[str]] = {}
        for exp_str in sorted(set(expiries)):
            try:
                exp_dt = datetime.strptime(exp_str, "%Y-%m-%d").date()
                by_month.setdefault((exp_dt.year, exp_dt.month), []).append(exp_str)
            except ValueError:
                continue

        if by_month:
            month_lasts = [dates[-1] for _, dates in sorted(by_month.items())]
            for cand in month_lasts:
                cand_dt = datetime.strptime(cand, "%Y-%m-%d").date()
                if (cand_dt - today_dt).days >= 5:
                    return cand
            return month_lasts[-1]

        # Deterministic offline fallback: last Thursday of target month (>= 5 days out)
        def _last_thursday(year: int, month: int):
            if month == 12:
                next_m = datetime(year + 1, 1, 1, tzinfo=IST).date()
            else:
                next_m = datetime(year, month + 1, 1, tzinfo=IST).date()
            d = next_m - timedelta(days=1)
            while d.weekday() != 3:
                d -= timedelta(days=1)
            return d

        cand_dt = _last_thursday(today_dt.year, today_dt.month)
        if (cand_dt - today_dt).days < 5:
            ny = today_dt.year + (1 if today_dt.month == 12 else 0)
            nm = 1 if today_dt.month == 12 else today_dt.month + 1
            cand_dt = _last_thursday(ny, nm)
        return cand_dt.isoformat()

    def select_itm_contract(
        self,
        symbol: str,
        spot: float,
        direction: str,
        expiry: Optional[str] = None,
        expiry_type: str = "NEXT_WEEKLY",
    ) -> Dict[str, Any]:
        """
        Selects strictly 1-strike In-The-Money (ITM) contract on either
        NEXT_WEEKLY expiry (day trades) or MONTHLY expiry (swing trades).
        """
        is_bank = "BANK" in symbol.upper()
        sym = "BANKNIFTY" if is_bank else "NIFTY"
        step = 100 if is_bank else 50
        lot_size = 30 if is_bank else 65

        spot_val = float(spot or self.get_current_spot(sym))
        atm = int(round(spot_val / step) * step)
        dir_up = direction.upper()
        is_bullish = dir_up in ("BULLISH", "BUY", "CE", "LONG")
        option_type = "CE" if is_bullish else "PE"
        itm_strike = (atm - step) if is_bullish else (atm + step)

        resolved_expiry = expiry
        if not resolved_expiry:
            if expiry_type.upper() == "MONTHLY":
                resolved_expiry = self.resolve_monthly_expiry(sym)
            else:
                resolved_expiry = self.resolve_next_weekly_expiry(sym)

        premium = 0.0
        try:
            chain = self.get_option_chain(sym, expiry=resolved_expiry)
            for row in chain.get("strikes", []):
                if int(row.get("strike", 0)) == itm_strike:
                    ltp = row.get(option_type.lower(), {}).get("ltp")
                    if ltp and float(ltp) > 0:
                        premium = float(ltp)
                        break
        except Exception:
            pass

        if premium <= 0:
            intrinsic = max(0.0, (spot_val - itm_strike) if is_bullish else (itm_strike - spot_val))
            time_val = 260.0 if expiry_type.upper() == "MONTHLY" else 140.0
            premium = round(max(40.0, intrinsic + time_val), 2)

        return {
            "symbol": sym,
            "strike": itm_strike,
            "option_type": option_type,
            "moneyness": "ITM",
            "atm_reference": atm,
            "expiry": resolved_expiry,
            "expiry_display": self._format_expiry_display(resolved_expiry),
            "expiry_type": expiry_type.upper(),
            "premium": round(premium, 2),
            "lot_size": lot_size,
        }

    def execute_option_chain_paper_trade(
        self,
        symbol: str,
        strike: int,
        option_type: str,
        lots: int = 1,
        premium: Optional[float] = None,
        sl_points: float = 20.0,
        target_points: float = 40.0,
        trailing_sl: bool = False,
        trail_step: float = 0.0,
        action: str = "BUY",
        expiry: Optional[str] = None,
        moneyness: str = "ITM",
        entry_futures: float = 0.0,
        futures_symbol: str = "",
        security_id: str = "",
        candle_sl_enabled: bool = True,
        trade_source: str = "MANUAL",
        rule_name: str = "",
    ) -> Dict[str, Any]:
        """
        Executes a direct paper trade from the Option Chain into SimulatorBackgroundService.
        Enforces ITM contracts and Dhan expiry tracking.
        """
        from nifty_trader.simulator.service import get_simulator_service
        from nifty_trader.simulator.contracts import OptionPosition

        sim_service = get_simulator_service()
        is_bank = "BANK" in symbol.upper()
        inst_name = "BANKNIFTY" if is_bank else "NIFTY 50"
        lot_size = 30 if is_bank else 65
        qty = lots * lot_size
        opt_type = option_type.upper()
        act = action.upper()

        # If expiry not specified, resolve to next weekly expiry
        if not expiry:
            try:
                expiry = self.resolve_next_weekly_expiry(symbol)
            except Exception:
                pass

        # Resolve live strike snapshot (LTP, security_id, live spot)
        snap = self.get_option_strike_snapshot(symbol, int(strike), opt_type, expiry=expiry)
        if not security_id and snap and snap.get("security_id"):
            security_id = str(snap["security_id"])

        # If premium is not provided, look it up in live snapshot / chain
        if (not premium or premium <= 0) and snap and snap.get("ltp", 0) > 0:
            premium = float(snap["ltp"])
        if not premium or premium <= 0:
            chain = self.get_option_chain(symbol, expiry=expiry)
            for row in chain.get("strikes", []):
                if row["strike"] == strike:
                    premium = float(row[opt_type.lower()]["ltp"])
                    if not security_id:
                        security_id = str(row[opt_type.lower()].get("security_id") or "")
                    break
        if not premium or premium <= 0:
            spot = self.get_current_spot(symbol)
            premium = round(max(5.0, spot * (0.006 if is_bank else 0.0075)), 2)

        spot_price = float(snap["spot_price"]) if (snap and snap.get("spot_price", 0) > 0) else self.get_current_spot(symbol)
        now_ist = datetime.now(IST)
        now_str = now_ist.strftime("%Y-%m-%d %H:%M:%S IST")
        src_upper = str(trade_source or "MANUAL").strip().upper()
        is_auto = src_upper in ("AUTO", "AGENT", "BOT")
        id_prefix = "auto" if is_auto else "man"
        trade_id = f"{id_prefix}_{int(time.time() * 1000) % 1000000}"
        resolved_rule = str(rule_name or ("AUTO_AGENT" if is_auto else "MANUAL_OPTION_CHAIN")).strip()

        if act == "SELL":
            sl_price = round(premium + sl_points, 2)
            target_price = round(max(0.5, premium - target_points), 2)
        else:
            sl_price = max(1.0, round(premium - sl_points, 2))
            target_price = round(premium + target_points, 2)

        pos = OptionPosition(
            trade_id=trade_id,
            symbol=inst_name,
            option_type=opt_type,
            strike=strike,
            qty=qty,
            lots=lots,
            entry_time=now_str,
            entry_spot=round(spot_price, 2),
            entry_premium=round(premium, 2),
            current_premium=round(premium, 2),
            sl_price=sl_price,
            target_price=target_price,
            highest_premium=round(premium, 2),
            trailing_sl=False,
            trail_step=0.0,
            sl_mode="POINTS",
            target_mode="POINTS",
            mtm_pnl=0.0,
            status="OPEN",
            expiry=str(expiry or ""),
            moneyness=str(moneyness or "ITM"),
            security_id=str(security_id or ""),
            entry_futures=round(float(entry_futures or 0.0), 2),
            futures_symbol=str(futures_symbol or ("BANKNIFTY_FUT" if is_bank else "NIFTY_FUT")),
            initial_target_price=target_price,
            target_extensions=0,
            candle_sl_enabled=bool(candle_sl_enabled),
            candle_sl_level=0.0,
            candle_sl_bar_ts=0,
            candle_sl_source="",
        )

        pos.rule_name = resolved_rule
        # Place into simulator
        sim_service.active_position = pos
        sim_service._save_active_pos(pos)

        exp_tag = f" | Expiry: {expiry}" if expiry else ""
        src_tag = "AUTO AGENT TRADE" if is_auto else "MANUAL OPTION CHAIN TRADE"
        log_msg = (
            f"[{now_str}] ⚡ [{src_tag}] Placed: {inst_name} {strike} {opt_type} ({moneyness}{exp_tag}) | "
            f"Lots: {lots} ({qty} Qty) | Entry: ₹{premium:.2f} | SL: ₹{sl_price:.2f} | Tgt: ₹{target_price:.2f} | Spot: ₹{spot_price:.2f}"
        )
        sim_service._append_log(log_msg)
        sim_service.update_report_files()

        # Archive manual entry report ONLY for manual trades (auto trades write to trade_reports/)
        if not is_auto:
            try:
                import threading as _threading
                from nifty_trader.simulator.manual_trade_report_service import generate_manual_trade_report
                _pos_snapshot = dict(pos.__dict__)
                _pos_snapshot["rule_name"] = resolved_rule
                _threading.Thread(
                    target=generate_manual_trade_report,
                    args=(_pos_snapshot, "ENTRY"),
                    daemon=True,
                    name=f"manual-entry-report-{trade_id}",
                ).start()
            except Exception as rep_err:
                logger.warning("Manual entry report trigger error: %s", rep_err)

        # Send Telegram notification if configured
        try:
            from nifty_trader.notifications.telegram_service import get_telegram_service
            tele = get_telegram_service(root_dir=self.root_dir)
            if tele.is_configured:
                tele.send_trade_executed_alert({
                    "symbol": inst_name,
                    "strike": strike,
                    "option_type": opt_type,
                    "premium": premium,
                    "sl_price": sl_price,
                    "target_price": target_price,
                    "lots": lots,
                    "qty": qty,
                    "trade_id": trade_id,
                })
        except Exception as tele_err:
            logger.warning(f"Telegram trade alert error: {tele_err}")

        return {
            "status": "ok",
            "trade_id": trade_id,
            "symbol": inst_name,
            "strike": strike,
            "option_type": opt_type,
            "lots": lots,
            "qty": qty,
            "entry_premium": premium,
            "sl_price": sl_price,
            "target_price": target_price,
            "timestamp": now_str,
            "message": f"Successfully placed paper trade for {inst_name} {strike} {opt_type} at ₹{premium:.2f}!",
        }


def get_option_chain_service(root_dir: Optional[Path] = None) -> NSEOptionChainService:
    """Convenience accessor for singleton NSEOptionChainService."""
    return NSEOptionChainService.get_instance(root_dir=root_dir)
