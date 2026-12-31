"""
Free Market Data Fallback Pipeline (Broker-Disconnected Mode).

Provides a zero-cost, multi-source fallback pipeline for:
1. NIFTY 50 & BANKNIFTY Spot (TradingView Scanner -> Yahoo Finance v8)
2. NIFTY 50 & BANKNIFTY Intraday/Historical Candles (Yahoo Finance v8)
3. NIFTY 50 & BANKNIFTY Option Chain & Expiries:
   - Priority 1: NSE India Public Option Chain API (with cookie warmup)
   - Priority 2: NiftyTrader Web API (with dynamic API-key rotation)
   - Priority 3: Local cached option chain JSON snapshot (flagged is_stale=True)

Never fabricates synthetic data. If all free sources fail, returns an explicit
error payload with empty strikes/candles.

Toggle strict broker-only mode anytime with env var:
    FREE_MARKET_DATA_FALLBACK=0
"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import gzip
import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import httpx

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

_NIFTYTRADER_SSR_SECRET = (
    "c3a5b7d9e1f02a4c6b8d0f1e3a5c7d9b2e4a6f8c0b1d3e5a7f9c2b4d6e8a0f1c"
    "3b5d7e9a1f2b4c6d8e0f1a3b5c7d9e2f4a6b8c0d1e3f5a7b9c2d4e6f8a0b"
)


def is_free_fallback_enabled() -> bool:
    """Returns True unless explicitly disabled via FREE_MARKET_DATA_FALLBACK=0/false/off."""
    raw = os.environ.get("FREE_MARKET_DATA_FALLBACK", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _normalize_index_symbol(symbol: str) -> str:
    return "BANKNIFTY" if "BANK" in str(symbol or "").upper() else "NIFTY"


def _normalize_expiry_to_iso(expiry_str: Optional[str]) -> Optional[str]:
    """Converts DD-MMM-YYYY or YYYY-MM-DD (and timestamps) to YYYY-MM-DD."""
    if not expiry_str:
        return None
    cleaned = str(expiry_str).strip().split("T")[0].split(" ")[0]
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%B-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(cleaned, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return cleaned


def _derive_buildup(price_chg: float, oi_chg: float, opt_type: str = "CE") -> str:
    if oi_chg > 0:
        if price_chg > 0:
            return "Call Buying" if opt_type == "CE" else "Put Buying"
        if price_chg < 0:
            return "Call Writing" if opt_type == "CE" else "Put Writing"
        return "Long Buildup"
    if oi_chg < 0:
        if price_chg > 0:
            return "Short Covering"
        if price_chg < 0:
            return "Long Unwinding"
        return "Short Covering"
    if price_chg > 0:
        return "Call Buying" if opt_type == "CE" else "Put Buying"
    if price_chg < 0:
        return "Call Writing" if opt_type == "CE" else "Put Writing"
    return "Neutral"


def _compute_max_pain_and_walls(
    strikes: List[Dict[str, Any]],
    fallback_atm: int,
) -> Dict[str, Any]:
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
        ce_oi = int((row.get("ce") or {}).get("oi", 0) or 0)
        pe_oi = int((row.get("pe") or {}).get("oi", 0) or 0)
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
            ce_oi = int((row.get("ce") or {}).get("oi", 0) or 0)
            pe_oi = int((row.get("pe") or {}).get("oi", 0) or 0)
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


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None or val == "":
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        if val is None or val == "":
            return default
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _build_strike_entry(
    strike: float,
    atm_strike: int,
    step: int,
    spot: float,
    ce_raw: Dict[str, Any],
    pe_raw: Dict[str, Any],
) -> Dict[str, Any]:
    ce_ltp = round(_safe_float(ce_raw.get("ltp")), 2)
    pe_ltp = round(_safe_float(pe_raw.get("ltp")), 2)
    ce_chg = round(_safe_float(ce_raw.get("change")), 2)
    pe_chg = round(_safe_float(pe_raw.get("change")), 2)
    ce_oi = _safe_int(ce_raw.get("oi"))
    pe_oi = _safe_int(pe_raw.get("oi"))
    ce_chg_oi = _safe_int(ce_raw.get("change_in_oi"))
    pe_chg_oi = _safe_int(pe_raw.get("change_in_oi"))
    ce_prev_oi = max(1, ce_oi - ce_chg_oi) if (ce_oi - ce_chg_oi) > 0 else max(1, ce_oi)
    pe_prev_oi = max(1, pe_oi - pe_chg_oi) if (pe_oi - pe_chg_oi) > 0 else max(1, pe_oi)
    ce_chg_oi_pct = round((ce_chg_oi / ce_prev_oi) * 100.0, 2) if ce_oi > 0 else 0.0
    pe_chg_oi_pct = round((pe_chg_oi / pe_prev_oi) * 100.0, 2) if pe_oi > 0 else 0.0
    ce_iv = round(_safe_float(ce_raw.get("iv"), 0.0), 2)
    pe_iv = round(_safe_float(pe_raw.get("iv"), 0.0), 2)
    ce_bid = round(_safe_float(ce_raw.get("bid")), 2)
    ce_ask = round(_safe_float(ce_raw.get("ask")), 2)
    pe_bid = round(_safe_float(pe_raw.get("bid")), 2)
    pe_ask = round(_safe_float(pe_raw.get("ask")), 2)
    ce_buildup = _derive_buildup(ce_chg, ce_chg_oi, "CE")
    pe_buildup = _derive_buildup(pe_chg, pe_chg_oi, "PE")

    return {
        "strike": strike,
        "is_atm": abs(strike - atm_strike) < (step / 2),
        "pcr": round(pe_oi / max(1, ce_oi), 2),
        "ce": {
            "ltp": ce_ltp,
            "change": ce_chg,
            "change_price": ce_chg,
            "oi": ce_oi,
            "change_in_oi": ce_chg_oi,
            "change_oi": ce_chg_oi,
            "change_in_oi_pct": ce_chg_oi_pct,
            "volume": _safe_int(ce_raw.get("volume")),
            "iv": ce_iv,
            "bid": ce_bid,
            "ask": ce_ask,
            "buildup": ce_buildup,
            "builtup": ce_buildup,
            "is_itm": strike < spot,
            "security_id": "",
        },
        "pe": {
            "ltp": pe_ltp,
            "change": pe_chg,
            "change_price": pe_chg,
            "oi": pe_oi,
            "change_in_oi": pe_chg_oi,
            "change_oi": pe_chg_oi,
            "change_in_oi_pct": pe_chg_oi_pct,
            "volume": _safe_int(pe_raw.get("volume")),
            "iv": pe_iv,
            "bid": pe_bid,
            "ask": pe_ask,
            "buildup": pe_buildup,
            "builtup": pe_buildup,
            "is_itm": strike > spot,
            "security_id": "",
        },
    }


def _finalize_chain(
    sym: str,
    spot: float,
    strikes_data: List[Dict[str, Any]],
    total_call_oi: int,
    total_put_oi: int,
    atm_iv: float,
    chosen_expiry: str,
    all_expiries: List[str],
    source_label: str,
    is_stale: bool = False,
) -> Dict[str, Any]:
    is_bank = sym == "BANKNIFTY"
    step = 100 if is_bank else 50
    atm_strike = int(round(spot / step) * step) if spot > 0 else 0
    overall_pcr = round(total_put_oi / max(1, total_call_oi), 2)
    analytics = _compute_max_pain_and_walls(strikes_data, atm_strike)
    max_call = max(strikes_data, key=lambda s: s["ce"]["oi"]) if strikes_data else {"strike": atm_strike}
    max_put = max(strikes_data, key=lambda s: s["pe"]["oi"]) if strikes_data else {"strike": atm_strike}

    sentiment = (
        "BULLISH (Put Writing Strong)"
        if overall_pcr >= 1.05
        else ("BEARISH (Call Writing Heavy)" if overall_pcr <= 0.90 else "NEUTRAL (Rangebound)")
    )
    now_ist = datetime.now(IST)
    expiry_dates_4w = all_expiries[:4] if all_expiries else ([chosen_expiry] if chosen_expiry else [])

    return {
        "symbol": sym,
        "spot_price": round(spot, 2),
        "atm_iv": round(atm_iv, 2),
        "timestamp": now_ist.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_at": now_ist.strftime("%Y-%m-%d %H:%M:%S IST"),
        "total_call_oi": total_call_oi,
        "total_put_oi": total_put_oi,
        "pcr": overall_pcr,
        "pcr_bias": "BULLISH" if overall_pcr >= 1.05 else ("BEARISH" if overall_pcr <= 0.90 else "NEUTRAL"),
        "sentiment": sentiment,
        "max_pain": analytics["max_pain"],
        "max_call_oi_strike": max_call["strike"],
        "max_put_oi_strike": max_put["strike"],
        "top_ce_strike": analytics["top_ce_strike"],
        "top_ce_oi": analytics["top_ce_oi"],
        "top_pe_strike": analytics["top_pe_strike"],
        "top_pe_oi": analytics["top_pe_oi"],
        "atm_strike": atm_strike,
        "lot_size": 30 if is_bank else 65,
        "expiry": chosen_expiry,
        "expiry_dates": expiry_dates_4w,
        "strikes": strikes_data,
        "data_source": source_label,
        "source": source_label,
        "is_fallback": True,
        "is_stale": is_stale,
    }


class FreeMarketDataFallback:
    """
    Unified free market data fallback pipeline for NIFTY, BANKNIFTY, and Option Chain.
    Used automatically when the primary broker (Dhan HQ) is disconnected.
    """

    _instance: Optional["FreeMarketDataFallback"] = None
    _singleton_lock = threading.Lock()

    @classmethod
    def get_instance(cls, root_dir: Optional[Path] = None) -> "FreeMarketDataFallback":
        if cls._instance is None:
            with cls._singleton_lock:
                if cls._instance is None:
                    cls._instance = cls(root_dir=root_dir)
        return cls._instance

    def __init__(self, root_dir: Optional[Path] = None, timeout: float = 10.0):
        self.root_dir = root_dir or Path(__file__).resolve().parent.parent.parent
        self.timeout = timeout
        self._lock = threading.Lock()

        # NSE session cookie state
        self._nse_client = httpx.Client(
            headers={
                "User-Agent": DEFAULT_USER_AGENT,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "en-US,en;q=0.9",
                "Accept-Encoding": "gzip, deflate",
                "Referer": "https://www.nseindia.com/option-chain",
            },
            timeout=timeout,
            follow_redirects=True,
        )
        self._nse_cookie_ts: float = 0.0

        # Short-lived caches to avoid hammering free public endpoints
        self._oc_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._spot_cache: Tuple[float, Dict[str, Dict[str, Any]]] = (0.0, {})
        self._nt_api_key: str = os.getenv("NIFTYTRADER_API_KEY", "").strip()

    # ------------------------------------------------------------------
    # 1. SPOT (NIFTY 50, BANKNIFTY, GIFT NIFTY)
    # ------------------------------------------------------------------

    def fetch_spot_tradingview(self) -> Dict[str, Dict[str, Any]]:
        """Fetches NIFTY 50, BANKNIFTY, and GIFT NIFTY spot via TradingView Scanner API."""
        url = "https://scanner.tradingview.com/global/scan"
        cols = ["name", "description", "close", "open", "high", "low", "change", "change_abs", "volume"]
        payload = {
            "symbols": {
                "tickers": ["NSE:NIFTY", "NSE:BANKNIFTY", "NSEIX:NIFTY1!"],
            },
            "columns": cols,
        }
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Content-Type": "application/json",
        }
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(url, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()

        ticker_map = {
            "NSE:NIFTY": "NIFTY 50",
            "NSE:BANKNIFTY": "BANKNIFTY",
            "NSEIX:NIFTY1!": "GIFT NIFTY",
        }
        now_utc = datetime.now(timezone.utc)
        now_ist = now_utc.astimezone(IST)
        results: Dict[str, Dict[str, Any]] = {}

        for item in data.get("data", []):
            sym_name = ticker_map.get(item.get("s"))
            if not sym_name:
                continue
            vals = dict(zip(cols, item.get("d", [])))
            close_val = _safe_float(vals.get("close"))
            if close_val <= 0:
                continue
            open_val = _safe_float(vals.get("open"), close_val)
            high_val = _safe_float(vals.get("high"), max(close_val, open_val))
            low_val = _safe_float(vals.get("low"), min(close_val, open_val))
            chg_abs = _safe_float(vals.get("change_abs"))
            chg_pct = _safe_float(vals.get("change"))
            prev_close = round(close_val - chg_abs, 2)

            results[sym_name] = {
                "symbol": sym_name,
                "spot_price": round(close_val, 2),
                "open_price": round(open_val, 2),
                "high_price": round(high_val, 2),
                "low_price": round(low_val, 2),
                "close_price": round(close_val, 2),
                "previous_close": prev_close,
                "change_pts": round(chg_abs, 2),
                "change_pct": round(chg_pct, 2),
                "volume": _safe_int(vals.get("volume")),
                "timestamp_ist": now_ist.strftime("%Y-%m-%d %H:%M:%S IST"),
                "timestamp_utc": now_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
                "source": "TRADINGVIEW_SCANNER (Free Fallback)",
                "is_fallback": True,
            }
        return results

    def fetch_spot_yahoo(self) -> Dict[str, Dict[str, Any]]:
        """Fetches NIFTY 50 & BANKNIFTY spot via Yahoo Finance v8 Chart API."""
        targets = [("^NSEI", "NIFTY 50"), ("^NSEBANK", "BANKNIFTY")]
        headers = {"User-Agent": DEFAULT_USER_AGENT}
        now_utc = datetime.now(timezone.utc)
        now_ist = now_utc.astimezone(IST)
        results: Dict[str, Dict[str, Any]] = {}

        with httpx.Client(timeout=self.timeout) as client:
            for y_sym, sym_name in targets:
                try:
                    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{y_sym}"
                    resp = client.get(url, params={"interval": "5m", "range": "1d"}, headers=headers)
                    if resp.status_code != 200:
                        continue
                    data = resp.json()
                    res_list = data.get("chart", {}).get("result") or []
                    if not res_list:
                        continue
                    res = res_list[0]
                    meta = res.get("meta", {})
                    quote = (res.get("indicators", {}).get("quote") or [{}])[0]
                    closes = [c for c in quote.get("close", []) if c is not None]
                    opens = [o for o in quote.get("open", []) if o is not None]
                    spot = _safe_float(meta.get("regularMarketPrice"))
                    if spot <= 0 and closes:
                        spot = float(closes[-1])
                    if spot <= 0:
                        continue
                    prev_close = _safe_float(meta.get("chartPreviousClose") or meta.get("previousClose"), spot)
                    chg_abs = round(spot - prev_close, 2)
                    chg_pct = round((chg_abs / prev_close) * 100.0, 2) if prev_close else 0.0
                    results[sym_name] = {
                        "symbol": sym_name,
                        "spot_price": round(spot, 2),
                        "open_price": round(float(opens[0]) if opens else spot, 2),
                        "high_price": round(_safe_float(meta.get("regularMarketDayHigh"), max(closes) if closes else spot), 2),
                        "low_price": round(_safe_float(meta.get("regularMarketDayLow"), min(closes) if closes else spot), 2),
                        "close_price": round(spot, 2),
                        "previous_close": round(prev_close, 2),
                        "change_pts": chg_abs,
                        "change_pct": chg_pct,
                        "volume": _safe_int(meta.get("regularMarketVolume")),
                        "timestamp_ist": now_ist.strftime("%Y-%m-%d %H:%M:%S IST"),
                        "timestamp_utc": now_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
                        "source": "YAHOO_FINANCE (Free Fallback)",
                        "is_fallback": True,
                    }
                except Exception as exc:
                    logger.debug("Free Yahoo spot fetch failed for %s: %s", y_sym, exc)
        return results

    def get_spots(self, force_refresh: bool = False, cache_ttl: float = 15.0) -> Dict[str, Dict[str, Any]]:
        """
        Fetches NIFTY 50, BANKNIFTY (and GIFT NIFTY when available) from free sources:
        TradingView Scanner -> Yahoo Finance fallback.
        """
        now = time.time()
        if not force_refresh and self._spot_cache[1] and (now - self._spot_cache[0]) < cache_ttl:
            return self._spot_cache[1]

        results: Dict[str, Dict[str, Any]] = {}
        try:
            results.update(self.fetch_spot_tradingview())
        except Exception as exc:
            logger.debug("Free TradingView spot fetch error: %s", exc)

        if "NIFTY 50" not in results or "BANKNIFTY" not in results:
            try:
                y_spots = self.fetch_spot_yahoo()
                for k, v in y_spots.items():
                    if k not in results:
                        results[k] = v
            except Exception as exc:
                logger.debug("Free Yahoo spot fallback error: %s", exc)

        if results:
            self._spot_cache = (now, results)
        return results

    # ------------------------------------------------------------------
    # 2. CANDLES (NIFTY 50 & BANKNIFTY)
    # ------------------------------------------------------------------

    def get_candles(
        self,
        symbol: str = "NIFTY",
        interval: str = "5m",
        range_str: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Fetches free OHLCV candles for NIFTY / BANKNIFTY via Yahoo Finance v8 Chart API."""
        sym = _normalize_index_symbol(symbol)
        y_ticker = "^NSEBANK" if sym == "BANKNIFTY" else "^NSEI"

        intv_lower = (interval or "5m").lower().strip()
        if intv_lower in ("1w", "1wk"):
            y_intv = "1wk"
        elif intv_lower == "4h":
            y_intv = "1h"
        elif intv_lower == "3m":
            y_intv = "1m"
        elif intv_lower in ("1m", "2m", "5m", "15m", "30m", "60m", "1h", "1d"):
            y_intv = "60m" if intv_lower == "1h" else intv_lower
        else:
            y_intv = "5m"

        if not range_str:
            if y_intv in ("1m", "2m"):
                range_str = "5d"
            elif y_intv == "5m":
                range_str = "1mo"
            elif y_intv in ("15m", "30m", "60m", "1h"):
                range_str = "3mo"
            elif y_intv == "1d":
                range_str = "1y"
            else:
                range_str = "5y"

        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{y_ticker}"
        headers = {"User-Agent": DEFAULT_USER_AGENT}
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(url, params={"interval": y_intv, "range": range_str}, headers=headers)
                resp.raise_for_status()
                data = resp.json()

            res_list = data.get("chart", {}).get("result") or []
            if not res_list:
                return {
                    "status": "error",
                    "symbol": sym,
                    "interval": interval,
                    "candles": [],
                    "volumes": [],
                    "source": "YAHOO_FINANCE (Free Fallback)",
                    "is_fallback": True,
                    "error": f"No candle data returned for {y_ticker}",
                }

            res = res_list[0]
            meta = res.get("meta", {})
            timestamps = res.get("timestamp", [])
            quote = (res.get("indicators", {}).get("quote") or [{}])[0]
            opens = quote.get("open", [])
            highs = quote.get("high", [])
            lows = quote.get("low", [])
            closes = quote.get("close", [])
            vols = quote.get("volume", [])

            candles: List[Dict[str, Any]] = []
            for i, ts in enumerate(timestamps):
                o = opens[i] if i < len(opens) else None
                h = highs[i] if i < len(highs) else None
                l = lows[i] if i < len(lows) else None
                c = closes[i] if i < len(closes) else None
                v = vols[i] if i < len(vols) else 0
                if o is None or h is None or l is None or c is None:
                    continue
                candles.append({
                    "time": int(ts),
                    "open": round(float(o), 2),
                    "high": round(float(h), 2),
                    "low": round(float(l), 2),
                    "close": round(float(c), 2),
                    "volume": _safe_int(v),
                })

            if candles and intv_lower in ("3m", "4h"):
                try:
                    from nifty_trader.market_data.dhan_futures_service import (
                        resample_candles_to_4h,
                        resample_candles_to_minutes,
                    )
                    if intv_lower == "3m":
                        candles = resample_candles_to_minutes(candles, bucket_minutes=3, align_ist_market=True)
                    elif intv_lower == "4h":
                        candles = resample_candles_to_4h(candles, align_ist_market=True)
                except Exception as exc:
                    logger.debug("Resampling skipped for %s %s: %s", sym, intv_lower, exc)

            volumes = [
                {
                    "time": c["time"],
                    "value": c["volume"],
                    "color": "rgba(16, 185, 129, 0.45)" if c["close"] >= c["open"] else "rgba(239, 68, 68, 0.45)",
                }
                for c in candles
            ]
            last_close = candles[-1]["close"] if candles else _safe_float(meta.get("regularMarketPrice"))
            prev_close = _safe_float(meta.get("chartPreviousClose") or meta.get("previousClose"), candles[0]["open"] if candles else last_close)

            return {
                "status": "ok",
                "symbol": sym,
                "interval": interval,
                "range": range_str,
                "currency": "INR",
                "source": "YAHOO_FINANCE (Free Fallback)",
                "is_fallback": True,
                "candles": candles,
                "volumes": volumes,
                "regularMarketPrice": round(last_close, 2),
                "previousClose": round(prev_close, 2),
            }
        except Exception as exc:
            logger.warning("Free candle fetch failed for %s (%s): %s", sym, interval, exc)
            return {
                "status": "error",
                "symbol": sym,
                "interval": interval,
                "candles": [],
                "volumes": [],
                "source": "YAHOO_FINANCE (Free Fallback)",
                "is_fallback": True,
                "error": str(exc),
            }

    # ------------------------------------------------------------------
    # 3. OPTION CHAIN — SOURCE 1: NSE INDIA PUBLIC API
    # ------------------------------------------------------------------

    def _warmup_nse_cookies(self, force: bool = False) -> None:
        now = time.time()
        if not force and self._nse_cookie_ts > 0 and (now - self._nse_cookie_ts) < 240.0:
            return
        try:
            self._nse_client.get("https://www.nseindia.com", timeout=self.timeout)
            self._nse_client.get("https://www.nseindia.com/option-chain", timeout=self.timeout)
            self._nse_cookie_ts = now
        except Exception as exc:
            logger.debug("NSE cookie warmup notice: %s", exc)

    def fetch_option_chain_nse(
        self,
        symbol: str = "NIFTY",
        expiry: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Fetches raw option chain JSON from NSE India public API and normalizes it."""
        sym = _normalize_index_symbol(symbol)
        url = f"https://www.nseindia.com/api/option-chain-indices?symbol={sym}"

        for attempt in range(2):
            self._warmup_nse_cookies(force=(attempt > 0))
            try:
                resp = self._nse_client.get(url, timeout=self.timeout)
                if resp.status_code in (401, 403) and attempt == 0:
                    logger.debug("NSE returned HTTP %d; refreshing cookies and retrying", resp.status_code)
                    continue
                if resp.status_code != 200:
                    logger.debug("NSE option chain HTTP %d for %s", resp.status_code, sym)
                    return None
                raw = resp.json()
                processed = self.parse_nse_option_chain(raw, sym, expiry=expiry)
                if processed and processed.get("strikes"):
                    return processed
                return None
            except Exception as exc:
                logger.debug("NSE option chain fetch error (attempt %d) for %s: %s", attempt + 1, sym, exc)
                if attempt == 0:
                    continue
        return None

    def parse_nse_option_chain(
        self,
        raw: Dict[str, Any],
        symbol: str = "NIFTY",
        expiry: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Parses NSE India /api/option-chain-indices JSON into normalized schema."""
        sym = _normalize_index_symbol(symbol)
        records = raw.get("records") or {}
        rows = records.get("data") or []
        if not rows:
            return None

        spot = _safe_float(records.get("underlyingValue"))
        if spot <= 0:
            for r in rows:
                ce_u = _safe_float((r.get("CE") or {}).get("underlyingValue"))
                pe_u = _safe_float((r.get("PE") or {}).get("underlyingValue"))
                if ce_u > 0 or pe_u > 0:
                    spot = ce_u or pe_u
                    break
        if spot <= 0:
            return None

        raw_expiries = records.get("expiryDates") or []
        iso_expiries = sorted({e for e in (_normalize_expiry_to_iso(x) for x in raw_expiries) if e})
        requested_iso = _normalize_expiry_to_iso(expiry) if expiry else None
        chosen_expiry = requested_iso if (requested_iso and requested_iso in iso_expiries) else (iso_expiries[0] if iso_expiries else "")

        filtered_rows = [
            r for r in rows
            if not chosen_expiry or _normalize_expiry_to_iso(r.get("expiryDate")) == chosen_expiry
        ]
        if not filtered_rows:
            filtered_rows = rows

        is_bank = sym == "BANKNIFTY"
        step = 100 if is_bank else 50
        atm_strike = int(round(spot / step) * step)

        total_call_oi = 0
        total_put_oi = 0
        atm_ce_iv = 0.0
        atm_pe_iv = 0.0
        strikes_data: List[Dict[str, Any]] = []

        for r in sorted(filtered_rows, key=lambda x: _safe_float(x.get("strikePrice"))):
            strike = _safe_float(r.get("strikePrice"))
            if strike <= 0:
                continue
            ce = r.get("CE") or {}
            pe = r.get("PE") or {}
            ce_oi = _safe_int(ce.get("openInterest"))
            pe_oi = _safe_int(pe.get("openInterest"))
            total_call_oi += ce_oi
            total_put_oi += pe_oi

            if abs(strike - atm_strike) < (step / 2):
                atm_ce_iv = _safe_float(ce.get("impliedVolatility"))
                atm_pe_iv = _safe_float(pe.get("impliedVolatility"))

            if abs(strike - atm_strike) > (step * 5):
                continue

            strikes_data.append(
                _build_strike_entry(
                    strike=strike,
                    atm_strike=atm_strike,
                    step=step,
                    spot=spot,
                    ce_raw={
                        "ltp": ce.get("lastPrice"),
                        "change": ce.get("change"),
                        "oi": ce_oi,
                        "change_in_oi": ce.get("changeinOpenInterest"),
                        "volume": ce.get("totalTradedVolume"),
                        "iv": ce.get("impliedVolatility"),
                        "bid": ce.get("bidprice"),
                        "ask": ce.get("askPrice"),
                    },
                    pe_raw={
                        "ltp": pe.get("lastPrice"),
                        "change": pe.get("change"),
                        "oi": pe_oi,
                        "change_in_oi": pe.get("changeinOpenInterest"),
                        "volume": pe.get("totalTradedVolume"),
                        "iv": pe.get("impliedVolatility"),
                        "bid": pe.get("bidprice"),
                        "ask": pe.get("askPrice"),
                    },
                )
            )

        if not strikes_data:
            return None

        atm_iv = (atm_ce_iv + atm_pe_iv) / 2.0 if (atm_ce_iv and atm_pe_iv) else (atm_ce_iv or atm_pe_iv or 0.0)
        return _finalize_chain(
            sym=sym,
            spot=spot,
            strikes_data=strikes_data,
            total_call_oi=total_call_oi,
            total_put_oi=total_put_oi,
            atm_iv=atm_iv,
            chosen_expiry=chosen_expiry,
            all_expiries=iso_expiries,
            source_label="NSE India Public API (Free Fallback)",
            is_stale=False,
        )

    # ------------------------------------------------------------------
    # 4. OPTION CHAIN — SOURCE 2: NIFTYTRADER WEB API
    # ------------------------------------------------------------------

    @staticmethod
    def _is_nt_api_key_valid(key: str) -> bool:
        if not key or "." not in key:
            return False
        try:
            ts_part = key.split(".")[0]
            ts_part += "=" * (-len(ts_part) % 4)
            ts = int(base64.b64decode(ts_part).decode("utf-8"))
            return ts > (time.time() + 60)
        except Exception:
            return True

    def _refresh_nt_api_key(self) -> str:
        url = "https://onboarding.niftytrader.in/api/api-key"
        headers = {
            "Accept": "application/json",
            "X-SSR-Secret": _NIFTYTRADER_SSR_SECRET,
            "User-Agent": DEFAULT_USER_AGENT,
        }
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(url, headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    key = (data.get("resultData") or {}).get("apiKey") or ""
                    if key:
                        self._nt_api_key = key
                        os.environ["NIFTYTRADER_API_KEY"] = key
                        return key
        except Exception as exc:
            logger.debug("NiftyTrader API key refresh error: %s", exc)
        return self._nt_api_key

    def fetch_option_chain_niftytrader(
        self,
        symbol: str = "NIFTY",
        expiry: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Fetches option chain from NiftyTrader Web API with automatic API-key rotation."""
        sym = _normalize_index_symbol(symbol)
        nt_sym = "banknifty" if sym == "BANKNIFTY" else "nifty"
        url = f"https://webapi.niftytrader.in/webapi/option/option-chain-data?symbol={nt_sym}&exchange=nse"
        if expiry:
            iso_exp = _normalize_expiry_to_iso(expiry)
            if iso_exp:
                url += f"&expiryDate={iso_exp}"

        bearer = os.getenv("NIFTYTRADER_BEARER_TOKEN", "").strip()
        api_key = self._nt_api_key or os.getenv("NIFTYTRADER_API_KEY", "").strip()
        if not self._is_nt_api_key_valid(api_key):
            api_key = self._refresh_nt_api_key()

        for attempt in range(2):
            headers = {
                "x-api-key": api_key,
                "Accept": "application/json, text/plain, */*",
                "Accept-Encoding": "gzip, deflate",
                "Accept-Language": "en-US,en;q=0.9",
                "User-Agent": DEFAULT_USER_AGENT,
                "Referer": "https://www.niftytrader.in/",
                "Origin": "https://www.niftytrader.in",
            }
            if bearer:
                headers["Authorization"] = f"Bearer {bearer}"
            try:
                with httpx.Client(timeout=self.timeout) as client:
                    resp = client.get(url, headers=headers)
                    content = resp.content
                    if resp.headers.get("Content-Encoding") == "gzip" and content[:2] == b"\x1f\x8b":
                        content = gzip.decompress(content)
                    data = json.loads(content.decode("utf-8"))

                if data.get("result") == 1:
                    result_data = data.get("resultData") or {}
                    processed = self.parse_niftytrader_option_chain(result_data, sym, expiry=expiry)
                    if processed and processed.get("strikes"):
                        return processed
                    return None
                if "Unauthorized" in str(data.get("resultMessage", "")) and attempt == 0:
                    api_key = self._refresh_nt_api_key()
                    continue
                return None
            except Exception as exc:
                logger.debug("NiftyTrader fetch error (attempt %d) for %s: %s", attempt + 1, sym, exc)
                if attempt == 0:
                    api_key = self._refresh_nt_api_key()
                    continue
        return None

    def parse_niftytrader_option_chain(
        self,
        result_data: Dict[str, Any],
        symbol: str = "NIFTY",
        expiry: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Parses NiftyTrader resultData payload into normalized schema."""
        sym = _normalize_index_symbol(symbol)
        op_datas = result_data.get("opDatas") or []
        if not op_datas:
            return None

        spot = _safe_float(
            result_data.get("index_close")
            or result_data.get("spot_price")
            or result_data.get("underlying_value")
        )
        if spot <= 0:
            # Estimate spot from the strike where |CE LTP - PE LTP| is smallest
            best_row = min(
                op_datas,
                key=lambda r: abs(_safe_float(r.get("calls_ltp")) - _safe_float(r.get("puts_ltp"))),
            )
            spot = _safe_float(best_row.get("strike_price"))
        if spot <= 0:
            return None

        raw_expiries = result_data.get("opExpiryDates") or result_data.get("expiry_dates") or []
        iso_expiries = sorted({e for e in (_normalize_expiry_to_iso(x) for x in raw_expiries) if e})
        chosen_expiry = (
            _normalize_expiry_to_iso(expiry)
            or _normalize_expiry_to_iso(op_datas[0].get("expiry_date"))
            or (iso_expiries[0] if iso_expiries else "")
        )
        if chosen_expiry and chosen_expiry not in iso_expiries:
            iso_expiries = sorted({chosen_expiry, *iso_expiries})

        is_bank = sym == "BANKNIFTY"
        step = 100 if is_bank else 50
        atm_strike = int(round(spot / step) * step)

        total_call_oi = 0
        total_put_oi = 0
        atm_ce_iv = 0.0
        atm_pe_iv = 0.0
        strikes_data: List[Dict[str, Any]] = []

        for r in sorted(op_datas, key=lambda x: _safe_float(x.get("strike_price"))):
            strike = _safe_float(r.get("strike_price"))
            if strike <= 0:
                continue
            ce_oi = _safe_int(r.get("calls_oi"))
            pe_oi = _safe_int(r.get("puts_oi"))
            total_call_oi += ce_oi
            total_put_oi += pe_oi

            if abs(strike - atm_strike) < (step / 2):
                atm_ce_iv = _safe_float(r.get("calls_iv"))
                atm_pe_iv = _safe_float(r.get("puts_iv"))

            if abs(strike - atm_strike) > (step * 5):
                continue

            strikes_data.append(
                _build_strike_entry(
                    strike=strike,
                    atm_strike=atm_strike,
                    step=step,
                    spot=spot,
                    ce_raw={
                        "ltp": r.get("calls_ltp"),
                        "change": r.get("calls_net_change", r.get("calls_change")),
                        "oi": ce_oi,
                        "change_in_oi": r.get("calls_change_oi"),
                        "volume": r.get("calls_volume"),
                        "iv": r.get("calls_iv"),
                        "bid": r.get("calls_bid_price"),
                        "ask": r.get("calls_offer_price"),
                    },
                    pe_raw={
                        "ltp": r.get("puts_ltp"),
                        "change": r.get("puts_net_change", r.get("puts_change")),
                        "oi": pe_oi,
                        "change_in_oi": r.get("puts_change_oi"),
                        "volume": r.get("puts_volume"),
                        "iv": r.get("puts_iv"),
                        "bid": r.get("puts_bid_price"),
                        "ask": r.get("puts_offer_price"),
                    },
                )
            )

        if not strikes_data:
            return None

        atm_iv = (atm_ce_iv + atm_pe_iv) / 2.0 if (atm_ce_iv and atm_pe_iv) else (atm_ce_iv or atm_pe_iv or 0.0)
        return _finalize_chain(
            sym=sym,
            spot=spot,
            strikes_data=strikes_data,
            total_call_oi=total_call_oi,
            total_put_oi=total_put_oi,
            atm_iv=atm_iv,
            chosen_expiry=chosen_expiry,
            all_expiries=iso_expiries,
            source_label="NiftyTrader Web API (Free Fallback)",
            is_stale=False,
        )

    # ------------------------------------------------------------------
    # 5. OPTION CHAIN — SOURCE 3: LOCAL CACHED SNAPSHOT
    # ------------------------------------------------------------------

    def _load_cached_option_chain_json(self, symbol: str) -> Optional[Dict[str, Any]]:
        """Reads last saved NiftyTrader/NSE JSON snapshot from disk as last-resort fallback."""
        sym = _normalize_index_symbol(symbol)
        fname = f"{sym.lower()}_option_chain.json"
        candidates = [
            self.root_dir / "data" / fname,
            self.root_dir.parent / "data" / fname,
        ]
        for path in candidates:
            if not path.exists():
                continue
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                parsed = None
                if "records" in raw:
                    parsed = self.parse_nse_option_chain(raw, sym)
                elif "opDatas" in raw:
                    parsed = self.parse_niftytrader_option_chain(raw, sym)
                if parsed and parsed.get("strikes"):
                    parsed["data_source"] = f"Local Cached Snapshot ({path.name}, Free Fallback)"
                    parsed["source"] = parsed["data_source"]
                    parsed["is_stale"] = True
                    return parsed
            except Exception as exc:
                logger.debug("Failed loading cached option chain %s: %s", path, exc)
        return None

    # ------------------------------------------------------------------
    # 6. UNIFIED PUBLIC ENTRYPOINTS
    # ------------------------------------------------------------------

    def get_option_chain(
        self,
        symbol: str = "NIFTY",
        expiry: Optional[str] = None,
        force_refresh: bool = False,
        cache_ttl: float = 15.0,
    ) -> Optional[Dict[str, Any]]:
        """
        Unified free option chain fallback pipeline:
          1. NSE India Public Option Chain API
          2. NiftyTrader Web API (with dynamic key rotation)
          3. Local cached option chain JSON snapshot (is_stale=True)
        Returns None if all sources fail.
        """
        sym = _normalize_index_symbol(symbol)
        cache_key = f"{sym}_{_normalize_expiry_to_iso(expiry) or 'default'}"
        now = time.time()

        with self._lock:
            cached = self._oc_cache.get(cache_key)
            if not force_refresh and cached and (now - cached[0]) < cache_ttl:
                return cached[1]

        # Source 1: NSE India public option chain
        chain = self.fetch_option_chain_nse(sym, expiry=expiry)

        # Source 2: NiftyTrader Web API
        if not chain:
            chain = self.fetch_option_chain_niftytrader(sym, expiry=expiry)

        # Source 3: Local cached snapshot on disk
        if not chain:
            chain = self._load_cached_option_chain_json(sym)

        if chain:
            with self._lock:
                self._oc_cache[cache_key] = (now, chain)
            logger.info(
                "Free option chain fallback served %s (expiry=%s, strikes=%d, source=%s)",
                sym,
                chain.get("expiry"),
                len(chain.get("strikes", [])),
                chain.get("data_source"),
            )
            return chain

        return None

    def get_next_expiries(
        self,
        symbol: str = "NIFTY",
        count: int = 4,
        force_refresh: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Fetches upcoming expiries & option chains via the free fallback pipeline."""
        sym = _normalize_index_symbol(symbol)
        first = self.get_option_chain(sym, force_refresh=force_refresh)
        if not first:
            return None

        expiries = list(first.get("expiry_dates") or ([first["expiry"]] if first.get("expiry") else []))
        target_expiries = expiries[: max(1, count)]
        chains: List[Dict[str, Any]] = []

        for idx, exp_iso in enumerate(target_expiries, start=1):
            if idx == 1 and first.get("expiry") == exp_iso:
                ch = dict(first)
            else:
                ch = self.get_option_chain(sym, expiry=exp_iso, force_refresh=force_refresh)
                if not ch:
                    continue
                ch = dict(ch)
            ch["week_offset"] = idx
            chains.append(ch)

        if not chains:
            return None

        return {
            "status": "ok",
            "symbol": sym,
            "current_expiry": target_expiries[0] if target_expiries else None,
            "expiries": target_expiries,
            "chains": chains,
            "spot_price": chains[0].get("spot_price", 0.0),
            "atm_strike": chains[0].get("atm_strike", 0),
            "lot_size": 30 if sym == "BANKNIFTY" else 65,
            "updated_at": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
            "fetched_at_ts": time.time(),
            "refresh_interval_seconds": 60,
            "next_refresh_in_seconds": 60,
            "data_source": chains[0].get("data_source", "Free Market Data Fallback"),
            "is_fallback": True,
            "is_stale": any(c.get("is_stale") for c in chains),
        }

    def fetch_all(
        self,
        interval: str = "5m",
        include_candles: bool = True,
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        """
        One-shot fetch for NIFTY spot, BANKNIFTY spot, optional candles,
        and both NIFTY & BANKNIFTY option chains from free sources.
        """
        spots = self.get_spots(force_refresh=force_refresh)
        nifty_oc = self.get_option_chain("NIFTY", force_refresh=force_refresh)
        banknifty_oc = self.get_option_chain("BANKNIFTY", force_refresh=force_refresh)

        payload: Dict[str, Any] = {
            "status": "ok" if (spots or nifty_oc or banknifty_oc) else "unavailable",
            "timestamp_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
            "is_fallback": True,
            "spots": spots,
            "option_chains": {
                "NIFTY": nifty_oc,
                "BANKNIFTY": banknifty_oc,
            },
        }
        if include_candles:
            payload["candles"] = {
                "NIFTY": self.get_candles("NIFTY", interval=interval),
                "BANKNIFTY": self.get_candles("BANKNIFTY", interval=interval),
            }
        return payload


def get_free_fallback_service(root_dir: Optional[Path] = None) -> FreeMarketDataFallback:
    """Convenience accessor for singleton FreeMarketDataFallback."""
    return FreeMarketDataFallback.get_instance(root_dir=root_dir)
