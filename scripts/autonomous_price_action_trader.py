#!/usr/bin/env python3
"""
================================================================================
  HERMES AUTONOMOUS TRADER v2.0
  Price Action + Multi-TF Trend + S/R + Volume + Options + News
================================================================================

  WORKFLOW (Professional Option Trader Checklist):
  ─────────────────────────────────────────────────
  STEP 1 ► Multi-Timeframe Trend/Bias (Weekly → Daily → 4H → 1H)
           EMA 9/20 position & candle structure on each TF.
           Majority vote decides session bias: BULLISH / BEARISH / NEUTRAL.

  STEP 2 ► Market News Sentiment
           Query market_news.db for today's impact headlines.
           Aggregate BULLISH vs BEARISH count + average impact_score.

  STEP 3 ► Support & Resistance Matrix
           Daily Pivots (PP, R1, R2, S1, S2) + CPR.
           PDH / PDL / Previous Day Close.
           Max Call OI strike (Resistance) + Max Put OI strike (Support).

  STEP 4 ► 5-Min Execution Candle Analysis
           Price Action: candle body %, wick ratio, engulfing patterns.
           EMA 9 / EMA 20 crossover & slope.
           RSI(14) overbought/oversold/momentum.
           Volume vs 20-period SMA (expansion / dry-up).

  STEP 5 ► Option Chain Derivatives Confirmation
           PCR level + OI buildup pattern + Max Pain distance.

  STEP 6 ► Instant Execution (0-sec delay)
           Route to Paper Simulator.  SL = 20 pts, Target = 60 pts (1:3 R:R).
           Telegram alert dispatched immediately.

  STEP 7 ► Post-Trade Audit
           Chart screenshot + full analysis PDF report + SIMULATOR_LOG.txt.
           After exit → restart scan for next trade.

  USAGE:
      python autonomous_price_action_trader.py --symbol NIFTY --mode live
================================================================================
"""

import argparse
from datetime import datetime, time as dt_time, timedelta, timezone
import json
import logging
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import shutil
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

# ── Project Paths ──────────────────────────────────────────────────────────────
SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from nifty_trader.core.paths import get_date_reports_dir
from nifty_trader.market_data.bias_helpers import assess_pdh_pdl_bias, assess_tf_bias
from nifty_trader.market_data.dhan_futures_service import get_dhan_futures_service
from nifty_trader.market_data.option_chain_service import get_option_chain_service
from nifty_trader.market_data.contributors_service import get_contributors_service
from nifty_trader.market_data.session import MarketSessionManager
from nifty_trader.notifications.telegram_service import get_telegram_service
from nifty_trader.simulator.service import get_simulator_service

# Force UTF-8 console streams on Windows to prevent UnicodeEncodeError in logging
for _stream_name in ("stdout", "stderr"):
    _stream = getattr(sys, _stream_name, None)
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

LOG_FILE = PROJECT_ROOT / "data" / "paper_trading" / "AUTONOMOUS_PA_VOLUME.log"
LOG_FILE.parent.mkdir(parents=True, exist_ok=True)

IST = timezone(timedelta(hours=5, minutes=30))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("HermesV2")

DASH = "http://127.0.0.1:8080"


def play_beep_chime(event: str = "ENTRY"):
    """Plays audible Windows host beep chime on trade execution/exit."""
    from nifty_trader.core.sound import play_trade_beep
    play_trade_beep(event)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  TRADING SCHEDULE & MARKET HOURS GATE
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def get_trading_session_phase(dt: Optional[datetime] = None) -> Dict[str, Any]:
    """
    Evaluates exchange schedule:
    - Days: Monday through Friday (Excluding official NSE holidays)
    - Hours:
      * Before 09:00 AM IST: STANDBY_AWAITING_OPEN (Arm and wait until 09:00 AM)
      * 09:00 AM - 09:15 AM IST: PRE_MARKET_MONITORING (Pre-market analysis, S/R, news sentiment)
      * 09:15 AM - 15:30 PM IST: LIVE_MARKET_MONITORING (Live confluence scans and trade execution)
      * After 15:30 PM IST: POST_MARKET_CLOSED (Session complete, standby until next trade day 09:00 AM)
    """
    ref_dt = dt or datetime.now(IST)
    if ref_dt.tzinfo is None:
        ref_dt = ref_dt.replace(tzinfo=IST)
    else:
        ref_dt = ref_dt.astimezone(IST)

    # Check override environment variable (for offline simulation / tests)
    if os.environ.get("IGNORE_MARKET_HOURS", "false").lower() in ("true", "1", "yes"):
        return {
            "is_trade_day": True,
            "is_monitoring_active": True,
            "can_execute_orders": True,
            "phase": "OVERRIDE_TESTING",
            "message": "Market hours override active (IGNORE_MARKET_HOURS=true)",
            "ist_time": ref_dt.strftime("%H:%M:%S"),
        }

    is_wknd, wknd_name = MarketSessionManager.is_weekend(ref_dt)
    if is_wknd:
        return {
            "is_trade_day": False,
            "is_monitoring_active": False,
            "can_execute_orders": False,
            "phase": "WEEKEND_CLOSED",
            "message": f"Weekend Closed ({wknd_name}). Standby until Monday 09:00 AM IST.",
            "ist_time": ref_dt.strftime("%H:%M:%S"),
        }

    is_hday, hday_name = MarketSessionManager.is_holiday(ref_dt)
    if is_hday:
        return {
            "is_trade_day": False,
            "is_monitoring_active": False,
            "can_execute_orders": False,
            "phase": "HOLIDAY_CLOSED",
            "message": f"NSE Trading Holiday: {hday_name}. Standby until next trade day 09:00 AM IST.",
            "ist_time": ref_dt.strftime("%H:%M:%S"),
        }

    curr_time = ref_dt.time()
    t_0900 = dt_time(9, 0)
    t_0915 = dt_time(9, 15)
    t_1530 = dt_time(15, 30)

    if curr_time < t_0900:
        secs_until_9am = int((datetime.combine(ref_dt.date(), t_0900) - datetime.combine(ref_dt.date(), curr_time)).total_seconds())
        mins_rem, secs_rem = divmod(secs_until_9am, 60)
        return {
            "is_trade_day": True,
            "is_monitoring_active": False,
            "can_execute_orders": False,
            "phase": "STANDBY_AWAITING_OPEN",
            "message": f"Standby: Monitoring starts at 09:00 AM IST today ({mins_rem}m {secs_rem:02d}s remaining)",
            "seconds_until_start": secs_until_9am,
            "ist_time": ref_dt.strftime("%H:%M:%S"),
        }
    elif t_0900 <= curr_time < t_0915:
        return {
            "is_trade_day": True,
            "is_monitoring_active": True,
            "can_execute_orders": False,
            "phase": "PRE_MARKET_MONITORING",
            "message": "Pre-Market Monitoring Active (09:00–09:15 IST). Live orders unlock at 09:15 AM.",
            "ist_time": ref_dt.strftime("%H:%M:%S"),
        }
    elif t_0915 <= curr_time <= t_1530:
        return {
            "is_trade_day": True,
            "is_monitoring_active": True,
            "can_execute_orders": True,
            "phase": "LIVE_MARKET_MONITORING",
            "message": "Live Trading Session Active (09:15–15:30 IST). Confluence scans active.",
            "ist_time": ref_dt.strftime("%H:%M:%S"),
        }
    else:
        return {
            "is_trade_day": True,
            "is_monitoring_active": False,
            "can_execute_orders": False,
            "phase": "POST_MARKET_CLOSED",
            "message": "Market Closed at 15:30 IST. Standby until next trading day at 09:00 AM IST.",
            "ist_time": ref_dt.strftime("%H:%M:%S"),
        }


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  TECHNICAL INDICATOR HELPERS
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def ema(closes: List[float], period: int) -> List[float]:
    """Exponential Moving Average."""
    if not closes:
        return []
    k = 2.0 / (period + 1)
    result = [closes[0]]
    for i in range(1, len(closes)):
        result.append(closes[i] * k + result[-1] * (1 - k))
    return result


def rsi(closes: List[float], period: int = 14) -> float:
    """Relative Strength Index of the last bar."""
    if len(closes) < period + 1:
        return 50.0
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100 - (100 / (1 + rs)), 2)


def vol_sma(volumes: List[float], period: int = 20) -> float:
    """Simple Moving Average of volume."""
    if len(volumes) < period:
        return sum(volumes) / max(len(volumes), 1)
    return sum(volumes[-period:]) / period


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  STEP 1 — MULTI-TIMEFRAME TREND BIAS
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _resample_1h_to_4h(bars: List[Dict]) -> List[Dict]:
    """Aggregates 1H OHLCV bars into 4H candles."""
    if not bars:
        return []
    out: List[Dict] = []
    for i in range(0, len(bars), 4):
        chunk = bars[i:i + 4]
        out.append({
            "time": chunk[0]["time"],
            "open": chunk[0]["open"],
            "high": max(float(c["high"]) for c in chunk),
            "low": min(float(c["low"]) for c in chunk),
            "close": chunk[-1]["close"],
            "volume": sum(int(c.get("volume", 0) or 0) for c in chunk),
        })
    return out


def fetch_candles(symbol: str, interval: str, limit: int = 50) -> List[Dict]:
    """Fetch OHLCV candles — prioritizing live Dhan Futures/Index feed, with dashboard fallback."""
    range_map = {"1m": "1d", "5m": "5d", "15m": "5d", "30m": "5d", "1h": "1mo", "4h": "1mo", "1d": "3mo", "1wk": "1y"}
    rng = range_map.get(interval.lower(), "5d")
    try:
        fut_svc = get_dhan_futures_service()
        if fut_svc.is_configured:
            if interval.lower() == "4h":
                res = fut_svc.fetch_dhan_candles(symbol, interval="1h", range_str=rng)
                if res and res.get("candles"):
                    return _resample_1h_to_4h(res["candles"])[-limit:]
            else:
                res = fut_svc.fetch_dhan_candles(symbol, interval=interval, range_str=rng)
                if res and res.get("candles"):
                    return res["candles"][-limit:]
    except Exception as e:
        logger.debug(f"Direct Dhan candle fetch {symbol} {interval}: {e}")

    try:
        url = f"{DASH}/api/chart/candles?symbol={symbol}&interval={interval}"
        resp = httpx.get(url, timeout=8.0)
        if resp.status_code == 200:
            candles = resp.json().get("candles", [])
            if interval.lower() == "4h" and candles:
                return _resample_1h_to_4h(candles)[-limit:]
            return candles[-limit:]
    except Exception as e:
        logger.debug(f"Candle fetch {interval}: {e}")
    return []


def multi_tf_bias(symbol: str) -> Dict[str, Any]:
    """
    STEP 1: Check Weekly → Daily → 4H → 1H.
    Returns aggregated bias and per-TF details.
    """
    tfs = {
        "WEEKLY":  fetch_candles(symbol, "1wk", 30),
        "DAILY":   fetch_candles(symbol, "1d", 50),
        "4H":      fetch_candles(symbol, "4h", 40),
        "1H":      fetch_candles(symbol, "1h", 50),
        "15M":     fetch_candles(symbol, "15m", 50),
    }
    results = {}
    votes = {"BULLISH": 0, "BEARISH": 0, "NEUTRAL": 0}
    for tf_name, cdata in tfs.items():
        r = assess_tf_bias(cdata)
        results[tf_name] = r
        votes[r["bias"]] += 1

    # Majority vote — higher TFs weighted more
    if votes["BULLISH"] >= 3:
        overall = "STRONG_BULLISH"
    elif votes["BULLISH"] >= 2:
        overall = "BULLISH"
    elif votes["BEARISH"] >= 3:
        overall = "STRONG_BEARISH"
    elif votes["BEARISH"] >= 2:
        overall = "BEARISH"
    else:
        overall = "NEUTRAL"

    return {"overall_bias": overall, "votes": votes, "timeframes": results}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  STEP 2 — MARKET NEWS SENTIMENT
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def news_sentiment() -> Dict[str, Any]:
    """
    STEP 2: Read recent 24h news from market_news.db.
    Aggregate bullish vs bearish count and average impact score.
    """
    db = PROJECT_ROOT / "data" / "market" / "market_news.db"
    bull, bear, neut, scores = 0, 0, 0, []
    headlines = []
    try:
        conn = sqlite3.connect(db)
        rows = conn.execute(
            "SELECT title, impact_type, impact_score FROM market_news "
            "ORDER BY id DESC LIMIT 30"
        ).fetchall()
        for title, itype, iscore in rows:
            if itype == "BULLISH":
                bull += 1
            elif itype == "BEARISH":
                bear += 1
            else:
                neut += 1
            scores.append(iscore or 0)
            headlines.append(f"[{itype}] {title[:80]}")
        conn.close()
    except Exception as e:
        logger.warning(f"News DB error: {e}")

    avg_score = round(sum(scores) / max(len(scores), 1), 2)
    if bull > bear * 1.5:
        sentiment = "BULLISH"
    elif bear > bull * 1.5:
        sentiment = "BEARISH"
    else:
        sentiment = "MIXED"

    return {
        "sentiment": sentiment,
        "bullish_count": bull,
        "bearish_count": bear,
        "neutral_count": neut,
        "avg_impact_score": avg_score,
        "top_headlines": headlines[:5],
    }


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  STEP 3 — SUPPORT & RESISTANCE MATRIX
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def compute_sr_matrix(symbol: str, futures_symbol: Optional[str] = None) -> Dict[str, Any]:
    """
    STEP 3: Build S/R from Futures Chart (Primary Execution Chart) + Spot + Option Chain.
    """
    fut_sym = futures_symbol or ("BANKNIFTY_FUT" if "BANK" in symbol.upper() else "NIFTY_FUT")
    ocs = get_option_chain_service(PROJECT_ROOT)
    spot = ocs.get_current_spot(symbol)

    # Futures Candles for authentic Futures Pivots, PDH/PDL, and live Futures Price
    fut_5m = fetch_candles(fut_sym, "5m", 160)
    fut_1d = fetch_candles(fut_sym, "1d", 10)
    futures_price = float(fut_5m[-1]["close"]) if fut_5m else 0.0

    open_p = high = low = close = pdh = pdl = 0.0
    if fut_5m:
        today_str = datetime.now(IST).strftime("%Y-%m-%d")
        today_bars = [c for c in fut_5m if datetime.fromtimestamp(int(c["time"]), tz=IST).strftime("%Y-%m-%d") == today_str]
        prev_bars = [c for c in fut_5m if datetime.fromtimestamp(int(c["time"]), tz=IST).strftime("%Y-%m-%d") < today_str]
        if today_bars:
            open_p = float(today_bars[0]["open"])
            high = max(float(c["high"]) for c in today_bars)
            low = min(float(c["low"]) for c in today_bars)
            close = float(today_bars[-1]["close"])
        if prev_bars:
            prev_day = datetime.fromtimestamp(int(prev_bars[-1]["time"]), tz=IST).strftime("%Y-%m-%d")
            last_day_bars = [c for c in prev_bars if datetime.fromtimestamp(int(c["time"]), tz=IST).strftime("%Y-%m-%d") == prev_day]
            if last_day_bars:
                pdh = max(float(c["high"]) for c in last_day_bars)
                pdl = min(float(c["low"]) for c in last_day_bars)
                pdc = float(last_day_bars[-1]["close"])
            else:
                pdh, pdl, pdc = high, low, close
        elif len(fut_1d) >= 2:
            pdh = float(fut_1d[-2]["high"])
            pdl = float(fut_1d[-2]["low"])
            pdc = float(fut_1d[-2]["close"])
        else:
            pdh, pdl, pdc = high, low, close
    else:
        pdc = spot

    # Standard Classic Daily Pivots computed from Previous Day Futures H/L/C (or today's session fallback)
    piv_h = pdh if pdh > 0 else high
    piv_l = pdl if pdl > 0 else low
    piv_c = pdc if pdc > 0 else (close or futures_price or spot)
    if piv_h > 0 and piv_l > 0 and piv_c > 0:
        rng = piv_h - piv_l
        pp = round((piv_h + piv_l + piv_c) / 3, 2)
        bc = round((piv_h + piv_l) / 2, 2)
        tc = round((pp - bc) + pp, 2)
        r1 = round(2 * pp - piv_l, 2)
        r2 = round(pp + rng, 2)
        r3 = round(piv_h + 2 * (pp - piv_l), 2)
        r4 = round(r2 + rng, 2)
        s1 = round(2 * pp - piv_h, 2)
        s2 = round(pp - rng, 2)
        s3 = round(piv_l - 2 * (piv_h - pp), 2)
        s4 = round(s2 - rng, 2)
    else:
        pp = bc = tc = r1 = r2 = r3 = r4 = s1 = s2 = s3 = s4 = 0.0

    if futures_price <= 0:
        futures_price = spot
    basis = round(futures_price - spot, 2) if (futures_price > 0 and spot > 0) else 0.0

    # Option chain S/R (anchored to Spot strikes)
    chain = ocs.get_option_chain(symbol)
    if float(chain.get("spot_price") or 0) > 0:
        spot = float(chain["spot_price"])
        basis = round(futures_price - spot, 2)
    max_ce_oi, max_pe_oi = 0, 0
    max_ce_strike, max_pe_strike = 0, 0
    step = 100 if "BANK" in symbol.upper() else 50
    atm_ref = int(chain.get("atm_strike") or (round(spot / step) * step if spot > 0 else 0))
    min_stk = (atm_ref - 5 * step) if atm_ref > 0 else 0
    max_stk = (atm_ref + 5 * step) if atm_ref > 0 else 10**9
    for s in chain.get("strikes", []):
        stk = int(float(s.get("strike") or 0))
        if atm_ref > 0 and not (min_stk <= stk <= max_stk):
            continue
        ce_oi = int(s.get("ce", {}).get("oi", 0) or 0)
        pe_oi = int(s.get("pe", {}).get("oi", 0) or 0)
        if ce_oi > max_ce_oi:
            max_ce_oi = ce_oi
            max_ce_strike = stk
        if pe_oi > max_pe_oi:
            max_pe_oi = pe_oi
            max_pe_strike = stk

    chain_strikes = chain.get("strikes", []) or []
    chain_pcr = float(chain.get("pcr") or 0.0)
    chain_sentiment = str(chain.get("sentiment") or "")
    chain_valid = bool(len(chain_strikes) > 0 and chain_pcr > 0.0 and "Awaiting Dhan" not in chain_sentiment)

    return {
        "spot": round(spot, 2),
        "futures_price": round(futures_price, 2),
        "futures_symbol": fut_sym,
        "basis": basis,
        "open": open_p, "high": high, "low": low, "close": close or futures_price,
        "pdh": pdh, "pdl": pdl,
        "pp": pp, "tc": tc, "bc": bc, "r1": r1, "r2": r2, "r3": r3, "r4": r4, "s1": s1, "s2": s2, "s3": s3, "s4": s4,
        "max_ce_strike": max_ce_strike, "max_ce_oi": max_ce_oi,
        "max_pe_strike": max_pe_strike, "max_pe_oi": max_pe_oi,
        "pcr": chain_pcr,
        "max_pain": chain.get("max_pain", 0),
        "sentiment": chain_sentiment,
        "chain_valid": chain_valid,
    }


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  STEP 4 — 5-MIN CANDLE EXECUTION ANALYSIS (PA + EMA + RSI + VOLUME)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _analyze_m5_from_candles(candles: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute 5-minute technical analysis metrics from an existing candle list."""
    if len(candles) < 20:
        return {"valid": False, "reason": "Insufficient 5m candles"}

    closes = [c["close"] for c in candles]
    volumes = [c.get("volume", 0) for c in candles]
    highs = [c["high"] for c in candles]
    lows = [c["low"] for c in candles]

    # EMA 9 and 20
    e9 = ema(closes, 9)
    e20 = ema(closes, 20)
    ema9_val = round(e9[-1], 2)
    ema20_val = round(e20[-1], 2)
    ema20_prev = round(e20[-2], 2) if len(e20) >= 2 else ema20_val
    ema20_slope = round(e20[-1] - e20[-2], 4) if len(e20) >= 2 else 0.0
    ema20_d3 = round(e20[-1] - e20[-4], 2) if len(e20) >= 4 else (round(e20[-1] - e20[0], 2) if len(e20) >= 2 else 0.0)
    ema20_trend = "RISING" if (len(e20) >= 2 and e20[-1] > e20[-2]) else ("FALLING" if (len(e20) >= 2 and e20[-1] < e20[-2]) else "FLAT")
    ema_bullish = ema9_val > ema20_val
    ema_cross = "BULLISH_CROSS" if (e9[-2] <= e20[-2] and e9[-1] > e20[-1]) else \
                "BEARISH_CROSS" if (e9[-2] >= e20[-2] and e9[-1] < e20[-1]) else \
                "ABOVE" if ema_bullish else "BELOW"

    # RSI 14
    rsi_val = rsi(closes, 14)

    # Volume analysis
    v_sma = vol_sma(volumes, 20)
    last_vol = volumes[-1] if volumes[-1] > 0 else v_sma
    vol_ratio = round(last_vol / max(v_sma, 1), 2)

    # Last candle pattern
    last = candles[-1]
    prev = candles[-2]
    body = last["close"] - last["open"]
    spread = last["high"] - last["low"] or 0.01
    body_pct = round(abs(body) / spread * 100, 1)
    upper_wick = last["high"] - max(last["open"], last["close"])
    lower_wick = min(last["open"], last["close"]) - last["low"]

    # Pattern detection
    pattern = "NEUTRAL"
    if body > 0 and body_pct > 60:
        pattern = "STRONG_BULL_CANDLE"
    elif body < 0 and body_pct > 60:
        pattern = "STRONG_BEAR_CANDLE"
    elif lower_wick > abs(body) * 2 and body >= 0:
        pattern = "BULLISH_PIN_BAR"
    elif upper_wick > abs(body) * 2 and body <= 0:
        pattern = "BEARISH_PIN_BAR"
    elif body > 0 and prev["close"] < prev["open"] and last["close"] > prev["open"]:
        pattern = "BULLISH_ENGULFING"
    elif body < 0 and prev["close"] > prev["open"] and last["close"] < prev["open"]:
        pattern = "BEARISH_ENGULFING"
    elif abs(body) < spread * 0.1:
        pattern = "DOJI"

    return {
        "valid": True,
        "ema9": ema9_val,
        "ema20": ema20_val,
        "ema20_prev": ema20_prev,
        "ema20_slope": ema20_slope,
        "ema20_d3": ema20_d3,
        "ema20_trend": ema20_trend,
        "ema_cross": ema_cross,
        "rsi": rsi_val,
        "vol_ratio": vol_ratio,
        "vol_sma20": round(v_sma, 0),
        "last_volume": last_vol,
        "pattern": pattern,
        "body_pct": body_pct,
        "last_close": closes[-1],
        "last_candle": last,
    }


def analyze_5m_candles(symbol: str) -> Dict[str, Any]:
    """
    STEP 4: 5-minute chart technical analysis.
    Returns EMA 9/20 state, RSI(14), volume ratio, candle pattern.
    """
    return _analyze_m5_from_candles(fetch_candles(symbol, "5m", 50))


def compute_session_vwap(candles: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Computes intraday cumulative session VWAP and its 3-bar slope (vwap_d3)."""
    if not candles:
        return {"valid": False, "vwap": 0.0, "vwap_prev": 0.0, "vwap_d3": 0.0, "vwap_trend": "FLAT", "bars_count": 0}

    cum_pv = 0.0
    cum_v = 0.0
    vwap_series: List[float] = []
    for c in candles:
        vol = float(c.get("volume") or 0.0)
        if vol <= 0:
            continue
        high = float(c.get("high") or c.get("close") or 0.0)
        low = float(c.get("low") or c.get("close") or 0.0)
        close = float(c.get("close") or 0.0)
        tp = (high + low + close) / 3.0 if (high > 0 and low > 0 and close > 0) else close
        cum_pv += tp * vol
        cum_v += vol
        if cum_v > 0:
            vwap_series.append(cum_pv / cum_v)

    if not vwap_series:
        return {"valid": False, "vwap": 0.0, "vwap_prev": 0.0, "vwap_d3": 0.0, "vwap_trend": "FLAT", "bars_count": len(candles)}

    vwap = round(vwap_series[-1], 2)
    vwap_prev = round(vwap_series[-2], 2) if len(vwap_series) >= 2 else vwap
    vwap_d3 = round(vwap_series[-1] - vwap_series[-4], 2) if len(vwap_series) >= 4 else round(vwap_series[-1] - vwap_series[0], 2)
    vwap_trend = (
        "RISING"
        if (len(vwap_series) >= 2 and vwap_series[-1] > vwap_series[-2])
        else ("FALLING" if (len(vwap_series) >= 2 and vwap_series[-1] < vwap_series[-2]) else "FLAT")
    )
    return {
        "valid": True,
        "vwap": vwap,
        "vwap_prev": vwap_prev,
        "vwap_d3": vwap_d3,
        "vwap_trend": vwap_trend,
        "bars_count": len(vwap_series),
    }


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  ORDER FLOW & CONFLUENCE HELPERS (POC, NIFTY-BN, CONTRIBUTORS, DELTA)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def compute_volume_profile(candles: List[Dict[str, Any]], num_bins: int = 25) -> Dict[str, Any]:
    """Computes intraday Volume Profile: Point of Control (POC), Value Area High (VAH), and Value Area Low (VAL)."""
    if not candles or len(candles) < 5:
        return {"poc": 0.0, "vah": 0.0, "val": 0.0, "total_vol": 0, "status": "INSUFFICIENT_DATA"}
    
    recent = candles[-75:] if len(candles) > 75 else candles
    lows = [float(c["low"]) for c in recent if "low" in c]
    highs = [float(c["high"]) for c in recent if "high" in c]
    if not lows or not highs:
        return {"poc": 0.0, "vah": 0.0, "val": 0.0, "total_vol": 0, "status": "NO_RANGE"}
    
    min_p, max_p = min(lows), max(highs)
    if min_p == max_p:
        return {"poc": min_p, "vah": max_p, "val": min_p, "total_vol": 0, "status": "FLAT"}
    
    bin_width = (max_p - min_p) / num_bins
    bins = [0.0] * num_bins
    bin_prices = [min_p + (i + 0.5) * bin_width for i in range(num_bins)]
    
    total_vol = 0.0
    for c in recent:
        v = float(c.get("volume", 0) or 0)
        c_low = float(c.get("low", 0))
        c_high = float(c.get("high", 0))
        if v <= 0 or c_high <= c_low:
            continue
        total_vol += v
        for i in range(num_bins):
            b_low = min_p + i * bin_width
            b_high = b_low + bin_width
            overlap = max(0.0, min(c_high, b_high) - max(c_low, b_low))
            if overlap > 0:
                bins[i] += v * (overlap / (c_high - c_low))
                
    if not bins or max(bins) == 0:
        return {"poc": round((min_p + max_p) / 2, 2), "vah": max_p, "val": min_p, "total_vol": total_vol, "status": "NO_VOLUME"}
    
    poc_idx = bins.index(max(bins))
    poc = round(bin_prices[poc_idx], 2)
    
    target_va_vol = 0.70 * total_vol
    curr_va_vol = bins[poc_idx]
    up_idx = poc_idx
    down_idx = poc_idx
    
    while curr_va_vol < target_va_vol and (up_idx < num_bins - 1 or down_idx > 0):
        next_up = bins[up_idx + 1] if up_idx < num_bins - 1 else 0.0
        next_down = bins[down_idx - 1] if down_idx > 0 else 0.0
        if next_up >= next_down and up_idx < num_bins - 1:
            up_idx += 1
            curr_va_vol += bins[up_idx]
        elif down_idx > 0:
            down_idx -= 1
            curr_va_vol += bins[down_idx]
        else:
            if up_idx < num_bins - 1:
                up_idx += 1
                curr_va_vol += bins[up_idx]
            else:
                break
                
    vah = round(bin_prices[up_idx] + 0.5 * bin_width, 2)
    val = round(bin_prices[down_idx] - 0.5 * bin_width, 2)
    
    return {
        "poc": poc,
        "vah": vah,
        "val": val,
        "total_volume": round(total_vol, 0),
        "status": "VALID",
    }


def get_nifty_bn_comparison() -> Dict[str, Any]:
    """Compares NIFTY 50 and BANKNIFTY live spot prices, percentage change, and alignment."""
    try:
        r = httpx.get(f"{DASH}/api/data", timeout=4.0)
        data = r.json()
        insts = data.get("spot", {}).get("instruments", {})
        nifty = insts.get("NIFTY 50", {})
        bn = insts.get("BANKNIFTY", {})
        
        n_price = nifty.get("spot_price") or 0.0
        n_chg = nifty.get("change_pts") or 0.0
        n_pct = nifty.get("change_pct") or 0.0
        
        bn_price = bn.get("spot_price") or 0.0
        bn_chg = bn.get("change_pts") or 0.0
        bn_pct = bn.get("change_pct") or 0.0
        
        if n_pct < 0 and bn_pct < 0:
            alignment = "BOTH_BEARISH"
        elif n_pct > 0 and bn_pct > 0:
            alignment = "BOTH_BULLISH"
        else:
            alignment = "DIVERGENT"
            
        return {
            "nifty_spot": n_price,
            "nifty_pct": round(n_pct, 2),
            "nifty_pts": round(n_chg, 2),
            "bn_spot": bn_price,
            "bn_pct": round(bn_pct, 2),
            "bn_pts": round(bn_chg, 2),
            "alignment": alignment,
        }
    except Exception as e:
        logger.debug("NIFTY vs BN comparison error: %s", e)
        return {
            "nifty_spot": 0.0, "nifty_pct": 0.0, "nifty_pts": 0.0,
            "bn_spot": 0.0, "bn_pct": 0.0, "bn_pts": 0.0,
            "alignment": "UNKNOWN",
        }


def get_contributors_position() -> Dict[str, Any]:
    """Retrieves live advance/decline breadth and top heavyweight contributor point impact."""
    try:
        cs = get_contributors_service(PROJECT_ROOT)
        data = cs.get_contributors_summary()
        advances = data.get("advances", 0)
        declines = data.get("declines", 0)
        n50_pts = data.get("n50_total_pts", 0.0)
        bn_pts = data.get("bn_total_pts", 0.0)
        items = data.get("contributors", []) or []

        n50_top = sorted(
            [x for x in items if x.get("group") == "n50"],
            key=lambda x: float(x.get("n50_weight") or 0.0),
            reverse=True,
        )[:6]
        bn_top = sorted(
            [x for x in items if x.get("group") == "bn"],
            key=lambda x: float(x.get("bn_weight") or 0.0),
            reverse=True,
        )[:6]

        n50_pos_syms = [x["symbol"] for x in n50_top if float(x.get("change_pct") or 0.0) > 0]
        n50_neg_syms = [x["symbol"] for x in n50_top if float(x.get("change_pct") or 0.0) < 0]
        bn_pos_syms = [x["symbol"] for x in bn_top if float(x.get("change_pct") or 0.0) > 0]
        bn_neg_syms = [x["symbol"] for x in bn_top if float(x.get("change_pct") or 0.0) < 0]

        top_gainers = [f"{g['symbol']} ({g['primary_pts']:+.1f} pts)" for g in data.get("top_gainers", [])[:2]]
        top_draggers = [f"{d['symbol']} ({d['primary_pts']:+.1f} pts)" for d in data.get("top_draggers", [])[:2]]

        sentiment = "BEARISH_BREADTH" if declines > advances else ("BULLISH_BREADTH" if advances > declines else "NEUTRAL")

        return {
            "advances": advances,
            "declines": declines,
            "n50_pts": n50_pts,
            "bn_pts": bn_pts,
            "sentiment": sentiment,
            "top_gainers": top_gainers,
            "top_draggers": top_draggers,
            "n50_major_pos": len(n50_pos_syms),
            "n50_major_neg": len(n50_neg_syms),
            "bn_major_pos": len(bn_pos_syms),
            "bn_major_neg": len(bn_neg_syms),
            "n50_pos_symbols": n50_pos_syms,
            "n50_neg_symbols": n50_neg_syms,
            "bn_pos_symbols": bn_pos_syms,
            "bn_neg_symbols": bn_neg_syms,
        }
    except Exception as e:
        logger.debug("Contributors service error: %s", e)
        return {
            "advances": 0, "declines": 0, "n50_pts": 0.0, "bn_pts": 0.0,
            "sentiment": "UNKNOWN", "top_gainers": [], "top_draggers": [],
            "n50_major_pos": 0, "n50_major_neg": 0, "bn_major_pos": 0, "bn_major_neg": 0,
            "n50_pos_symbols": [], "n50_neg_symbols": [], "bn_pos_symbols": [], "bn_neg_symbols": [],
        }


def compute_option_delta(spot: float, strike: float, option_type: str, dte_days: float = 4.0, iv: float = 0.14) -> float:
    """Estimates Black-Scholes Delta for given option contract."""
    if spot <= 0 or strike <= 0:
        return 0.50 if option_type.upper() == "CE" else -0.50
    try:
        t = max(dte_days / 365.0, 0.001)
        sigma = max(iv, 0.05)
        d1 = (math.log(spot / strike) + (0.065 + 0.5 * sigma * sigma) * t) / (sigma * math.sqrt(t))
        norm_cdf = 0.5 * (1.0 + math.erf(d1 / math.sqrt(2.0)))
        if option_type.upper() == "CE":
            return round(norm_cdf, 3)
        else:
            return round(norm_cdf - 1.0, 3)
    except Exception:
        moneyness = (spot - strike) / max(strike, 1.0)
        base = 0.50 + moneyness * 2.5
        base = max(0.05, min(0.95, base))
        return round(base if option_type.upper() == "CE" else (base - 1.0), 3)


def get_deep_option_chain_analysis(symbol: str) -> Dict[str, Any]:
    """Analyzes option chain across Current and Next 3 Expiries with volume and buildup."""
    ocs = get_option_chain_service(PROJECT_ROOT)
    chain = ocs.get_option_chain(symbol)
    atm = chain.get("atm_strike", 25700)
    spot = chain.get("spot_price", 25700.0)
    pcr = chain.get("pcr", 1.0)
    max_pain = chain.get("max_pain", 25700)
    
    atm_ce_oi, atm_pe_oi = 0, 0
    atm_ce_vol, atm_pe_vol = 0, 0
    atm_ce_buildup, atm_pe_buildup = "--", "--"
    strike_buildups: Dict[int, Dict[str, Any]] = {}

    for s in chain.get("strikes", []):
        stk = s.get("strike")
        ce = s.get("ce", {}) if isinstance(s.get("ce"), dict) else {}
        pe = s.get("pe", {}) if isinstance(s.get("pe"), dict) else {}
        ce_b = ce.get("buildup") or ce.get("builtup", "--")
        pe_b = pe.get("buildup") or pe.get("builtup", "--")
        if stk is not None:
            strike_buildups[int(stk)] = {
                "ce_buildup": str(ce_b),
                "pe_buildup": str(pe_b),
                "ce_oi": int(ce.get("oi") or 0),
                "pe_oi": int(pe.get("oi") or 0),
                "ce_oi_chg": float(ce.get("change_in_oi") or ce.get("change_oi") or 0.0),
                "pe_oi_chg": float(pe.get("change_in_oi") or pe.get("change_oi") or 0.0),
            }
        if stk == atm:
            atm_ce_oi = ce.get("oi", 0)
            atm_pe_oi = pe.get("oi", 0)
            atm_ce_vol = ce.get("volume", 0)
            atm_pe_vol = pe.get("volume", 0)
            atm_ce_buildup = ce_b
            atm_pe_buildup = pe_b
            
    next_exp_pcrs = {}
    try:
        r = httpx.get(f"{DASH}/api/option_chain/next_expiries", timeout=3.0)
        if r.status_code == 200:
            data = r.json()
            for c in data.get("chains", []):
                next_exp_pcrs[f"Week+{c.get('week_offset')}({c.get('expiry')})"] = c.get("pcr")
    except Exception:
        pass
        
    return {
        "atm_strike": atm,
        "spot_price": spot,
        "pcr": pcr,
        "max_pain": max_pain,
        "atm_ce_oi": atm_ce_oi,
        "atm_pe_oi": atm_pe_oi,
        "atm_ce_vol": atm_ce_vol,
        "atm_pe_vol": atm_pe_vol,
        "atm_ce_buildup": atm_ce_buildup,
        "atm_pe_buildup": atm_pe_buildup,
        "strike_buildups": strike_buildups,
        "next_expiries": next_exp_pcrs,
    }


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  STEP 5+6 — DECISION ENGINE + INSTANT EXECUTION
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class HermesTraderV2:
    """Full autonomous trading engine combining all 7 steps."""

    def __init__(self, symbol: str = "NIFTY", sl: float = 20.0, tgt: float = 40.0, lots: int = 1, enable_reversal: bool = False, rr_ratio: float = 2.0, trail_step: float = 20.0):
        self.symbol = symbol.upper()
        self.futures_symbol = "BANKNIFTY_FUT" if "BANK" in self.symbol else "NIFTY_FUT"
        self.chart_symbol = self.futures_symbol  # Trade exclusively on Futures Chart
        self.sl = sl
        self.tgt = tgt
        self.rr_ratio = rr_ratio
        self.trail_step = trail_step
        self.lots = lots
        self.enable_reversal = enable_reversal
        self.ocs = get_option_chain_service(PROJECT_ROOT)
        self.sim = get_simulator_service()
        self.tele = get_telegram_service(PROJECT_ROOT)
        self._context_file = PROJECT_ROOT / "data" / "paper_trading" / "active_trade_context.json"
        self._active_trade_context: Optional[Dict[str, Any]] = self._load_trade_context()
        self._last_entry_bar_ts: int = 0

    def _save_trade_context(self, ctx: Optional[Dict[str, Any]]):
        try:
            if ctx is None:
                if self._context_file.exists():
                    self._context_file.unlink()
            else:
                self._context_file.parent.mkdir(parents=True, exist_ok=True)
                self._context_file.write_text(json.dumps(ctx, default=str), encoding="utf-8")
        except Exception as e:
            logger.debug(f"Trade context save notice: {e}")

    def _load_trade_context(self) -> Optional[Dict[str, Any]]:
        try:
            if self._context_file.exists():
                return json.loads(self._context_file.read_text(encoding="utf-8"))
        except Exception as e:
            logger.debug(f"Trade context load notice: {e}")
        return None

    # ── Full Analysis ─────────────────────────────────────────────────────────
    def run_full_analysis(self) -> Dict[str, Any]:
        """Execute Steps 1-5 on Futures Chart + Option Chain and return combined analysis."""
        logger.info("━" * 60)
        logger.info(f"STEP 1 ► Multi-Timeframe Futures Bias ({self.chart_symbol}: Weekly → Daily → 4H → 1H → 15M)")
        bias = multi_tf_bias(self.chart_symbol)
        for tf, d in bias["timeframes"].items():
            logger.info(f"   {tf:8s} → {d['bias']:10s} | EMA9: {d['ema9']} | EMA20: {d['ema20']} | Candle: {d['candle_type']}")
        logger.info(f"   OVERALL FUTURES BIAS: {bias['overall_bias']}  (Votes: {bias['votes']})")

        logger.info("━" * 60)
        logger.info("STEP 2 ► Market News Sentiment Analysis")
        news = news_sentiment()
        logger.info(f"   Sentiment: {news['sentiment']} | Bull: {news['bullish_count']} | Bear: {news['bearish_count']} | Avg Score: {news['avg_impact_score']}")
        for hl in news["top_headlines"][:3]:
            logger.info(f"   📰 {hl}")

        logger.info("━" * 60)
        logger.info("STEP 3 ► Futures Support & Resistance Matrix + Option Chain Walls")
        sr = compute_sr_matrix(self.symbol, self.futures_symbol)
        logger.info(f"   Futures ({self.futures_symbol}): ₹{sr['futures_price']:,.2f} | Spot: ₹{sr['spot']:,.2f} | Basis: {sr['basis']:+.2f}")
        logger.info(f"   Futures Pivots: S2={sr['s2']} | S1={sr['s1']} | PP={sr['pp']} | R1={sr['r1']} | R2={sr['r2']}")
        logger.info(f"   Max Call OI: {sr['max_ce_strike']} ({sr['max_ce_oi']:,}) | Max Put OI: {sr['max_pe_strike']} ({sr['max_pe_oi']:,})")
        logger.info(f"   PCR: {sr['pcr']} | Max Pain: {sr['max_pain']} | Chain Sentiment: {sr['sentiment']}")

        logger.info("━" * 60)
        logger.info(f"STEP 4 ► 5-Min Futures Candle Analysis ({self.chart_symbol}: PA + EMA + RSI + Volume)")
        m5 = analyze_5m_candles(self.chart_symbol)
        if m5["valid"]:
            logger.info(f"   EMA9: {m5['ema9']} | EMA20: {m5['ema20']} ({m5.get('ema20_trend', 'FLAT')}) | Cross: {m5['ema_cross']}")
            logger.info(f"   RSI(14): {m5['rsi']} | Futures Volume Ratio: {m5['vol_ratio']}x of 20-SMA")
            logger.info(f"   Candle Pattern: {m5['pattern']} | Body%: {m5['body_pct']}%")
        else:
            logger.info(f"   ⚠ {m5.get('reason', 'No data')}")

        logger.info("━" * 60)
        logger.info("STEP 5 ► Option Chain Derivatives Confirmation")
        logger.info(f"   PCR: {sr['pcr']} | Sentiment: {sr['sentiment']}")

        # Step 6: Futures Volume Profile (POC, VAH, VAL) + Pillar 1 PDH/PDL Bias
        logger.info("━" * 60)
        logger.info(f"STEP 6 ► Futures Volume Profile ({self.chart_symbol}: POC, VAH, VAL)")
        m5_candles = fetch_candles(self.chart_symbol, "5m", 120)
        today_str = datetime.now(IST).strftime("%Y-%m-%d")
        today_5m = [
            c for c in m5_candles
            if datetime.fromtimestamp(int(c["time"]), tz=IST).strftime("%Y-%m-%d") == today_str
        ]
        pdh_pdl = assess_pdh_pdl_bias(float(sr.get("pdh") or 0.0), float(sr.get("pdl") or 0.0), today_5m)
        logger.info(f"   Pillar 1 PDH/PDL Bias: {pdh_pdl['bias']} ({pdh_pdl['rule']}) — {pdh_pdl['reason']}")
        vwap_info = compute_session_vwap(today_5m)
        if vwap_info.get("valid"):
            logger.info(f"   Pillar 5 Session VWAP: ₹{vwap_info['vwap']:,.2f} (d3: {vwap_info['vwap_d3']:+.2f}, {vwap_info.get('vwap_trend', 'FLAT')})")
        else:
            logger.info("   Pillar 5 Session VWAP: unavailable (insufficient volume bars)")
        prior_today = today_5m[-13:-1] if len(today_5m) > 1 else []
        prior_session = today_5m[:-1] if len(today_5m) > 1 else []
        if prior_today:
            sr["intraday_res"] = round(max(float(c["high"]) for c in prior_today), 2)
            sr["intraday_sup"] = round(min(float(c["low"]) for c in prior_today), 2)
            logger.info(f"   Intraday 1H Swing S/R: Sup ₹{sr['intraday_sup']:,.2f} | Res ₹{sr['intraday_res']:,.2f}")
        if prior_session:
            sr["session_high"] = round(max(float(c["high"]) for c in prior_session), 2)
            sr["session_low"] = round(min(float(c["low"]) for c in prior_session), 2)
            logger.info(f"   Session Reaction Range: Low ₹{sr['session_low']:,.2f} | High ₹{sr['session_high']:,.2f}")
        vp = compute_volume_profile(m5_candles[-75:])
        poc = vp["poc"]
        vah = vp["vah"]
        val = vp["val"]
        fut_px = sr["futures_price"]
        vp_loc = "BELOW_POC" if fut_px < poc else ("ABOVE_POC" if fut_px > poc else "AT_POC")
        logger.info(f"   Futures POC: ₹{poc:,.2f} | VAH: ₹{vah:,.2f} | VAL: ₹{val:,.2f} | Futures Location: {vp_loc}")

        # Step 7: NIFTY vs BANKNIFTY Comparison
        logger.info("━" * 60)
        logger.info("STEP 7 ► NIFTY 50 vs BANKNIFTY Relative Strength & Alignment")
        nbn = get_nifty_bn_comparison()
        logger.info(f"   NIFTY: ₹{nbn['nifty_spot']:,.2f} ({nbn['nifty_pct']:+.2f}%) | BN: ₹{nbn['bn_spot']:,.2f} ({nbn['bn_pct']:+.2f}%) | Alignment: {nbn['alignment']}")

        # Step 8: Contributor Breadth & Drag/Boost
        logger.info("━" * 60)
        logger.info("STEP 8 ► Heavyweight Contributor Position & Market Breadth")
        contrib = get_contributors_position()
        logger.info(f"   Breadth: {contrib['advances']} Green / {contrib['declines']} Red ({contrib['sentiment']})")
        logger.info(
            f"   Major Drivers (Top 6): NIFTY +{contrib.get('n50_major_pos', 0)}/-{contrib.get('n50_major_neg', 0)} | "
            f"BANKNIFTY +{contrib.get('bn_major_pos', 0)}/-{contrib.get('bn_major_neg', 0)}"
        )
        logger.info(f"   Point Impact: N50: {contrib['n50_pts']:+.1f} pts | BN: {contrib['bn_pts']:+.1f} pts")
        logger.info(f"   Leaders: {', '.join(contrib['top_gainers'])} | Draggers: {', '.join(contrib['top_draggers'])}")

        # Step 9: Deep Option Chain Analysis & Multi-Expiry
        logger.info("━" * 60)
        logger.info("STEP 9 ► Deep Option Chain Analysis & Next 3 Expiries Structure")
        deep_oc = get_deep_option_chain_analysis(self.symbol)
        logger.info(f"   Spot: ₹{deep_oc['spot_price']} | ATM: {deep_oc['atm_strike']} | PCR: {deep_oc['pcr']} | Max Pain: {deep_oc['max_pain']}")
        logger.info(f"   ATM CE Buildup: {deep_oc['atm_ce_buildup']} (Vol: {deep_oc['atm_ce_vol']:,}) | ATM PE Buildup: {deep_oc['atm_pe_buildup']} (Vol: {deep_oc['atm_pe_vol']:,})")
        logger.info(f"   Next Expiries PCR: {deep_oc['next_expiries']}")

        return {
            "bias": bias,
            "pdh_pdl": pdh_pdl,
            "vwap": vwap_info,
            "news": news,
            "sr": sr,
            "m5": m5,
            "today_5m": today_5m,
            "vol_profile": vp,
            "nifty_bn": nbn,
            "contributors": contrib,
            "chain_deep": deep_oc,
        }

    def _resolve_atm_oi_walls(
        self,
        sr: Dict[str, Any],
        deep_oc: Dict[str, Any],
        spot: float,
    ) -> tuple[int, int, int]:
        """Resolve ATM strike and max Call/Put OI walls strictly within ATM ± 5 strikes."""
        step = 100 if "BANK" in self.symbol else 50
        atm = int(round(spot / step) * step) if spot > 0 else int(deep_oc.get("atm_strike") or 0)
        call_wall = int(sr.get("max_ce_strike", 0) or 0)
        put_floor = int(sr.get("max_pe_strike", 0) or 0)
        strike_map = deep_oc.get("strike_buildups") or {}
        if strike_map and atm > 0:
            win_lo, win_hi = atm - 5 * step, atm + 5 * step
            best_ce_oi, best_pe_oi = 0, 0
            best_ce_stk, best_pe_stk = 0, 0
            for raw_stk, info in strike_map.items():
                stk_i = int(float(raw_stk))
                if not (win_lo <= stk_i <= win_hi) or not isinstance(info, dict):
                    continue
                c_oi = int(info.get("ce_oi") or 0)
                p_oi = int(info.get("pe_oi") or 0)
                if c_oi > best_ce_oi:
                    best_ce_oi, best_ce_stk = c_oi, stk_i
                if p_oi > best_pe_oi:
                    best_pe_oi, best_pe_stk = p_oi, stk_i
            if best_ce_stk > 0:
                call_wall = best_ce_stk
            if best_pe_stk > 0:
                put_floor = best_pe_stk
        return atm, call_wall, put_floor

    def _evaluate_direction_gates(
        self,
        direction: str,
        analysis: Dict[str, Any],
        call_wall: int,
        put_floor: int,
        atm: int,
    ) -> Dict[str, Any]:
        """Evaluate all mandatory pre-gates and 5 Pillars for a single direction (BULLISH or BEARISH)."""
        sr = analysis.get("sr", {})
        m5 = analysis.get("m5", {})
        vp = analysis.get("vol_profile", {})
        nbn = analysis.get("nifty_bn", {})
        contrib = analysis.get("contributors", {})
        deep_oc = analysis.get("chain_deep", {})
        pdh_pdl = analysis.get("pdh_pdl")
        vwap_info = analysis.get("vwap") or {}
        today_5m = analysis.get("today_5m")

        pcr = float(sr.get("pcr") or 0.0)
        spot = float(sr.get("spot") or 0.0)
        fut_px = float(sr.get("futures_price") or spot)
        poc = float(vp.get("poc") or 0.0) or fut_px
        news = (analysis.get("news") or {}).get("sentiment", "NEUTRAL")
        h1_bias = ((analysis.get("bias") or {}).get("timeframes") or {}).get("1H", {}).get("bias", "NEUTRAL")
        m15_bias = ((analysis.get("bias") or {}).get("timeframes") or {}).get("15M", {}).get("bias", "NEUTRAL")

        ema20_v = float(m5.get("ema20") or 0.0)
        ema20_tr = str(m5.get("ema20_trend") or "FLAT")
        vw_px = float(vwap_info.get("vwap") or 0.0) if (vwap_info.get("valid") or float(vwap_info.get("vwap") or 0.0) > 0) else 0.0
        ema_gate_ok = bool(m5.get("valid")) and self._check_ema20_gate(direction, fut_px, m5, vwap_info=vwap_info)
        ema_gate_reason = (
            f"Fut ₹{fut_px:,.1f} vs EMA20 ₹{ema20_v:,.1f} ({ema20_tr})"
            + (f" | VWAP ₹{vw_px:,.1f}" if vw_px > 0 else " | VWAP n/a")
            if m5.get("valid")
            else "5M Futures candles unavailable"
        )

        data_fresh_ok, data_fresh_reason = self._check_data_freshness(
            sr=sr, m5=m5, deep_oc=deep_oc, call_wall=call_wall, put_floor=put_floor, today_5m=today_5m
        )
        flow_ok, flow_reason = self._check_flow_gate(direction, m5)
        vah_val_ok, vah_val_reason = self._check_vah_val_15m_confirmation(
            direction, fut_px, vp, today_5m=today_5m, sr=sr
        )
        br = self._assess_pivot_break_retest(direction, fut_px, sr, today_5m=today_5m)
        br_ok = bool(br.get("confirmed"))
        binfo = self._resolve_pillar2_barriers(
            direction, fut_px, sr, m5, vwap_info=vwap_info,
            key_level_val=float(br.get("key_level_val") or 0.0),
        )
        room_ok = bool(binfo.get("precise_ok"))
        if binfo.get("trigger_barrier_name") == "NONE":
            room_reason = f"No defensive barrier / Pivot room ({binfo.get('barrier_chain') or 'insufficient levels'})"
        else:
            obs_status = "clear" if binfo.get("pd_clear", True) else f"blocked {float(binfo.get('obs_room_pts') or 0.0):.1f} pts"
            next_piv_nm = binfo.get("next_pivot_name") or binfo.get("next_obstacle_name") or "OPEN_SKY"
            next_piv_lvl = float(binfo.get("next_pivot_level") or binfo.get("next_obstacle_level") or 0.0)
            room_reason = (
                f"Room {float(binfo.get('target_room_pts') or 0.0):.1f} pts (>= {float(binfo.get('min_runway') or 100.0):.0f} req) before "
                f"{next_piv_nm} @ ₹{next_piv_lvl:,.1f} | "
                f"Obstacle {binfo.get('next_obstacle_name', 'OPEN_SKY')} ({obs_status})"
            )

        p1_ok, p1_reason = self._check_pillar1_direction(direction, h1_bias, m15_bias, pcr, news, contrib, nbn, pdh_pdl=pdh_pdl)
        p2_ok, p2_reason = self._check_pillar2_location(
            direction, fut_px, spot, poc, call_wall, put_floor, sr=sr, m5=m5, vwap_info=vwap_info, today_5m=today_5m
        )
        p3_ok, p3_reason = self._check_pillar3_alignment_and_trigger(direction, nbn, contrib, m5)
        p4_ok, p4_reason = self._check_pillar4_option_chain(direction, pcr, deep_oc, atm=atm)
        p5_ok, p5_reason = self._check_pillar5_vwap(direction, fut_px, vwap_info, m5)

        is_bank = "BANK" in self.symbol.upper()
        zone_lim = "100" if is_bank else "40"
        room_req = "250" if is_bank else "100"
        oi_clr = "75" if is_bank else "25"
        d3_req = "20.0" if is_bank else "8.0"
        ema_dir_rule = f"Fut {'>' if direction == 'BULLISH' else '<'} {'RISING' if direction == 'BULLISH' else 'FALLING'} 20 EMA & {'Above' if direction == 'BULLISH' else 'Below'} VWAP"
        flow_rule = "GREEN 5M candle" if direction == "BULLISH" else "RED 5M candle"
        p1_rule = f"(PDH/PDL OR 1H/15M {direction}) + PCR {'>= 1.05' if direction == 'BULLISH' else '<= 0.90'} + News"
        p4_rule = f">=3/6 OC buildup (ATM..{'+5' if direction == 'BULLISH' else '-5'}) + PCR {'>= 1.05' if direction == 'BULLISH' else '<= 0.90'}"

        requirements = [
            {"key": "pre_data_freshness", "category": "PRE_GATE", "label": "Pre-Gate 0: Live Data Freshness", "rule": "Fresh Dhan OC (PCR>0, OI Walls) & live 5M feed", "passed": data_fresh_ok, "reason": data_fresh_reason},
            {"key": "pre_ema_vwap", "category": "PRE_GATE", "label": "Pre-Gate 1: 20 EMA & VWAP Gate", "rule": ema_dir_rule, "passed": ema_gate_ok, "reason": ema_gate_reason},
            {"key": "pre_flow", "category": "PRE_GATE", "label": "Pre-Gate 2: 5M Candle Flow", "rule": flow_rule, "passed": flow_ok, "reason": flow_reason},
            {"key": "pre_break_retest", "category": "PRE_GATE", "label": f"Pre-Gate 3: Pivot Break/Retest ({zone_lim}pt Zone)", "rule": f"Break & retest key Pivot within {zone_lim} pts", "passed": br_ok, "reason": br["reason"]},
            {"key": "pre_room", "category": "PRE_GATE", "label": f"Pre-Gate 4: Pivot Room >= {room_req}pt", "rule": f">={room_req} pts to next Pivot & PDH/PDL clear", "passed": room_ok, "reason": room_reason},
            {"key": "pre_vah_val_15m", "category": "PRE_GATE", "label": "Pre-Gate 5: VAH/VAL 15M Confirmation", "rule": "Wait 15m (3x 5M closes) after VAH/VAL break", "passed": vah_val_ok, "reason": vah_val_reason},
            {"key": "p1", "category": "PILLAR", "label": "Pillar 1: Direction", "rule": p1_rule, "passed": p1_ok, "reason": p1_reason},
            {"key": "p2", "category": "PILLAR", "label": "Pillar 2: Location", "rule": f"PP/POC + 20 EMA & VWAP + Room + OI Wall >={oi_clr}pt (ATM±5)", "passed": p2_ok, "reason": p2_reason},
            {"key": "p3", "category": "PILLAR", "label": "Pillar 3: Alignment & Trigger", "rule": "NBN aligned + >=2/5 heavyweights + 5M vol candle", "passed": p3_ok, "reason": p3_reason},
            {"key": "p4", "category": "PILLAR", "label": "Pillar 4: Option Chain", "rule": p4_rule, "passed": p4_ok, "reason": p4_reason},
            {"key": "p5", "category": "PILLAR", "label": "Pillar 5: 20 EMA Chop Guard", "rule": f"|EMA20 d3| >= {d3_req} pts (not flat)", "passed": p5_ok, "reason": p5_reason},
        ]
        pre_gates_ok = data_fresh_ok and ema_gate_ok and flow_ok and br_ok and room_ok and vah_val_ok
        pillars_passed = int(p1_ok) + int(p2_ok) + int(p3_ok) + int(p4_ok) + int(p5_ok)
        pre_gates_passed = int(data_fresh_ok) + int(ema_gate_ok) + int(flow_ok) + int(br_ok) + int(room_ok) + int(vah_val_ok)

        return {
            "direction": direction,
            "data_fresh_ok": data_fresh_ok,
            "data_fresh_reason": data_fresh_reason,
            "ema_gate_ok": ema_gate_ok,
            "ema_gate_reason": ema_gate_reason,
            "flow_ok": flow_ok,
            "flow_reason": flow_reason,
            "vah_val_ok": vah_val_ok,
            "vah_val_reason": vah_val_reason,
            "br": br,
            "br_ok": br_ok,
            "binfo": binfo,
            "room_ok": room_ok,
            "pre_gates_ok": pre_gates_ok,
            "pre_gates_passed": pre_gates_passed,
            "p1": (p1_ok, p1_reason),
            "p2": (p2_ok, p2_reason),
            "p3": (p3_ok, p3_reason),
            "p4": (p4_ok, p4_reason),
            "p5": (p5_ok, p5_reason),
            "pillars_passed": pillars_passed,
            "passed_total": pre_gates_passed + pillars_passed,
            "requirements": requirements,
            "satisfied": [r for r in requirements if r["passed"]],
            "not_satisfied": [r for r in requirements if not r["passed"]],
        }

    def evaluate_pillar_diagnostics(self, analysis: Dict[str, Any]) -> Dict[str, Any]:
        """
        Evaluate Strategy 1 ('5 piller') and Strategy 2 ('any4 piller') requirements
        without placing an order, returning satisfied vs missing requirements for reporting.
        """
        sr = analysis.get("sr", {})
        m5 = analysis.get("m5", {})
        vwap_info = analysis.get("vwap") or {}
        deep_oc = analysis.get("chain_deep", {})
        spot = float(sr.get("spot") or 0.0)
        atm, call_wall, put_floor = self._resolve_atm_oi_walls(sr, deep_oc, spot)
        parallel_flat, slope_desc = self._is_parallel_vwap_ema20(vwap_info, m5)

        bull = self._evaluate_direction_gates("BULLISH", analysis, call_wall, put_floor, atm)
        bear = self._evaluate_direction_gates("BEARISH", analysis, call_wall, put_floor, atm)
        overall_bias = ((analysis.get("bias") or {}).get("overall_bias") or "NEUTRAL").upper()
        if bear["passed_total"] > bull["passed_total"]:
            primary = bear
        elif bull["passed_total"] > bear["passed_total"]:
            primary = bull
        elif "BEAR" in overall_bias:
            primary = bear
        else:
            primary = bull

        strat1_ready = (not parallel_flat) and primary["pre_gates_ok"] and (primary["pillars_passed"] == 5)
        strat2_ready = (not parallel_flat) and primary["pre_gates_ok"] and (primary["pillars_passed"] >= 4)
        active_strategy = "5 piller" if strat1_ready else ("any4 piller" if strat2_ready else "WAITING")

        return {
            "primary_direction": primary["direction"],
            "parallel_flat": parallel_flat,
            "slope_desc": slope_desc,
            "atm": atm,
            "call_wall": call_wall,
            "put_floor": put_floor,
            "strategy_1_name": "5 piller",
            "strategy_2_name": "any4 piller",
            "strategy_1_ready": strat1_ready,
            "strategy_2_ready": strat2_ready,
            "active_strategy": active_strategy,
            "pre_gates_ok": primary["pre_gates_ok"],
            "pre_gates_passed": primary["pre_gates_passed"],
            "pre_gates_total": 6,
            "pillars_passed": primary["pillars_passed"],
            "pillars_total": 5,
            "requirements": primary["requirements"],
            "satisfied": primary["satisfied"],
            "not_satisfied": primary["not_satisfied"],
            "directions": {"BULLISH": bull, "BEARISH": bear},
        }

    # ── Decision Logic (5-Pillar Architecture: 5 piller & any4 piller) ───────
    def decide_trade(self, analysis: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Streamlined 3-Pillar Decision Engine:
        ┌────────────────────────────────────────────────────────────────────────┐
        │ PILLAR 1 ► Direction: 1H/15M Trend + Option Chain PCR + Heavyweights   │
        │ PILLAR 2 ► Location:  Key Pivot / S/R Boundaries + Volume Profile POC  │
        │ PILLAR 3 ► Trigger:   5M Volume Candle + 1 Lot ITM Next Expiry         │
        └────────────────────────────────────────────────────────────────────────┘
        If ALL 3 Pillars are YES (PASS) → Execute Immediately.
        """
        bias = analysis["bias"]["overall_bias"]
        news = analysis["news"]["sentiment"]
        sr = analysis["sr"]
        m5 = analysis["m5"]
        vp = analysis.get("vol_profile", {})
        nbn = analysis.get("nifty_bn", {})
        contrib = analysis.get("contributors", {})
        deep_oc = analysis.get("chain_deep", {})
        pcr = sr["pcr"]
        spot = sr["spot"]
        fut_px = float(sr.get("futures_price") or spot)
        basis = float(sr.get("basis") or 0.0)
        poc = float(vp.get("poc") or 0.0) or fut_px

        if not m5.get("valid"):
            return None

        h1_bias = analysis["bias"]["timeframes"].get("1H", {}).get("bias", "NEUTRAL")
        m15_bias = analysis["bias"]["timeframes"].get("15M", {}).get("bias", "NEUTRAL")
        step = 100 if "BANK" in self.symbol else 50
        atm = int(round(spot / step) * step)

        atm, call_wall, put_floor = self._resolve_atm_oi_walls(sr, deep_oc, spot)

        # ══════════════════════════════════════════════════════════════════════
        # 👑 STRATEGY SETUP 1: WALL REVERSAL (DISABLED IN DAY-TRADE-ONLY MODE)
        # ══════════════════════════════════════════════════════════════════════

        if getattr(self, "enable_reversal", False):
            # ── 1. BEARISH REVERSAL (FADE CALL OI WALL ➔ BUY PUT with 1:7 R:R) ────
            at_call_wall = (call_wall > 0) and (0 <= (call_wall - spot) <= 25 or abs(spot - call_wall) <= 20)
            wall_defended_ce = (pcr <= 1.25) and (news != "STRONG_BULLISH")
            rejection_at_call_wall = (
                spot <= call_wall
                and (
                    m5["pattern"] in ("BEARISH_PIN_BAR", "STRONG_BEAR_CANDLE", "BEARISH_ENGULFING", "DOJI")
                    or m5["rsi"] >= 60
                    or m5["ema_cross"] in ("BEARISH_CROSS", "BELOW")
                )
                and m5.get("vol_ratio", 1.0) >= 0.95
            )

            if at_call_wall and wall_defended_ce and rejection_at_call_wall:
                itm_strike = atm + step  # 1-strike ITM for PE (Strike > Spot)
                next_expiry, strikes = self._get_target_expiry_and_chain()
                premium, sec_id = self._lookup_contract_details(itm_strike, "PE", strikes)
                delta = compute_option_delta(spot, itm_strike, "PE", dte_days=10.0)
                sl_pts = 15.0
                tgt_pts = 105.0  # 1:7.0 Asymmetric Risk:Reward
                return {
                    "direction": "BEARISH",
                    "option_type": "PE",
                    "strike": itm_strike,
                    "security_id": sec_id,
                    "moneyness": "ITM",
                    "expiry": next_expiry,
                    "atm_reference": atm,
                    "premium": premium,
                    "spot": spot,
                    "futures_price": fut_px,
                    "futures_symbol": self.futures_symbol,
                    "basis": basis,
                    "delta": delta,
                    "poc": poc,
                    "setup_type": "WALL_REVERSAL_FADE",
                    "risk_reward": "1:7.0",
                    "sl_points": sl_pts,
                    "tgt_points": tgt_pts,
                    "pillars": {
                        "Pillar_1_Direction": f"PASS (Futures 1H {h1_bias} | Reversal Fade at Call Wall {call_wall} | PCR {pcr:.2f})",
                        "Pillar_2_Location": f"PASS (Call Wall {call_wall} | POC ₹{poc:,.1f} retained as target/reference)",
                        "Pillar_3_Trigger": f"PASS (5M Futures {m5['pattern']} | Vol {m5['vol_ratio']}x | 1:7.0 R:R | 1 Lot ITM {itm_strike} PE | Expiry {next_expiry})",
                    },
                    "gates": {
                        "Strategy": "WALL REVERSAL (FADE CALL WALL — FUTURES CHART)",
                        "Pillar 1 - Direction": f"Bearish Reversal at Call Wall {call_wall} (PCR {pcr:.2f})",
                        "Pillar 2 - Location": f"Futures ₹{fut_px:,.1f} at Call Wall {call_wall} -> Target Futures POC ₹{poc:,.1f}",
                        "Pillar 3 - Trigger": f"5M Futures {m5['pattern']} (Vol: {m5['vol_ratio']}x) -> 1 Lot ITM {itm_strike} PE (SL: {sl_pts} / Tgt: {tgt_pts} -> 1:7 R:R)",
                        "TF_Bias": "REVERSAL_EXTREME", "H1_Bias": h1_bias, "News": news, "SR": f"Call Wall {call_wall}",
                        "5m": m5["pattern"], "EMA": m5["ema_cross"], "RSI": m5["rsi"], "VolRatio": m5["vol_ratio"],
                        "PCR": pcr, "POC_Loc": "At Call Wall; POC retained as target/reference", "NIFTY_BN": nbn.get("alignment"),
                        "Contributors": f"{contrib.get('advances')}G/{contrib.get('declines')}R",
                        "Delta": delta,
                        "Contract": f"ITM ({itm_strike} PE)",
                        "Expiry": f"Next Expiry ({next_expiry})",
                        "Risk_Reward": f"1:7.0 (SL {sl_pts} pts / Target {tgt_pts} pts)",
                    },
                }

            # ── 2. BULLISH REVERSAL (FADE PUT OI FLOOR ➔ BUY CALL with 1:7 R:R) ───
            at_put_floor = (put_floor > 0) and (0 <= (spot - put_floor) <= 25 or abs(spot - put_floor) <= 20)
            floor_defended_pe = (pcr >= 0.75) and (news != "STRONG_BEARISH")
            rejection_at_put_floor = (
                spot >= put_floor
                and (
                    m5["pattern"] in ("BULLISH_PIN_BAR", "STRONG_BULL_CANDLE", "BULLISH_ENGULFING", "DOJI")
                    or m5["rsi"] <= 40
                    or m5["ema_cross"] in ("BULLISH_CROSS", "ABOVE")
                )
                and m5.get("vol_ratio", 1.0) >= 0.95
            )

            if at_put_floor and floor_defended_pe and rejection_at_put_floor:
                itm_strike = atm - step  # 1-strike ITM for CE (Strike < Spot)
                next_expiry, strikes = self._get_target_expiry_and_chain()
                premium, sec_id = self._lookup_contract_details(itm_strike, "CE", strikes)
                delta = compute_option_delta(spot, itm_strike, "CE", dte_days=10.0)
                sl_pts = 15.0
                tgt_pts = 105.0  # 1:7.0 Asymmetric Risk:Reward
                return {
                    "direction": "BULLISH",
                    "option_type": "CE",
                    "strike": itm_strike,
                    "security_id": sec_id,
                    "moneyness": "ITM",
                    "expiry": next_expiry,
                    "atm_reference": atm,
                    "premium": premium,
                    "spot": spot,
                    "futures_price": fut_px,
                    "futures_symbol": self.futures_symbol,
                    "basis": basis,
                    "delta": delta,
                    "poc": poc,
                    "setup_type": "WALL_REVERSAL_FADE",
                    "risk_reward": "1:7.0",
                    "sl_points": sl_pts,
                    "tgt_points": tgt_pts,
                    "pillars": {
                        "Pillar_1_Direction": f"PASS (Futures 1H {h1_bias} | Reversal Fade at Put Floor {put_floor} | PCR {pcr:.2f})",
                        "Pillar_2_Location": f"PASS (Put Floor {put_floor} | POC ₹{poc:,.1f} retained as target/reference)",
                        "Pillar_3_Trigger": f"PASS (5M Futures {m5['pattern']} | Vol {m5['vol_ratio']}x | 1:7.0 R:R | 1 Lot ITM {itm_strike} CE | Expiry {next_expiry})",
                    },
                    "gates": {
                        "Strategy": "WALL REVERSAL (FADE PUT FLOOR — FUTURES CHART)",
                        "Pillar 1 - Direction": f"Bullish Reversal at Put Floor {put_floor} (PCR {pcr:.2f})",
                        "Pillar 2 - Location": f"Futures ₹{fut_px:,.1f} at Put Floor {put_floor} -> Target Futures POC ₹{poc:,.1f}",
                        "Pillar 3 - Trigger": f"5M Futures {m5['pattern']} (Vol: {m5['vol_ratio']}x) -> 1 Lot ITM {itm_strike} CE (SL: {sl_pts} / Tgt: {tgt_pts} -> 1:7 R:R)",
                        "TF_Bias": "REVERSAL_EXTREME", "H1_Bias": h1_bias, "News": news, "SR": f"Put Floor {put_floor}",
                        "5m": m5["pattern"], "EMA": m5["ema_cross"], "RSI": m5["rsi"], "VolRatio": m5["vol_ratio"],
                        "PCR": pcr, "POC_Loc": "At Put Floor; POC retained as target/reference", "NIFTY_BN": nbn.get("alignment"),
                        "Contributors": f"{contrib.get('advances')}G/{contrib.get('declines')}R",
                        "Delta": delta,
                        "Contract": f"ITM ({itm_strike} CE)",
                        "Expiry": f"Next Expiry ({next_expiry})",
                        "Risk_Reward": f"1:7.0 (SL {sl_pts} pts / Target {tgt_pts} pts)",
                    },
                }

        # ══════════════════════════════════════════════════════════════════════
        # 🚀 DAY TRADE 5-PILLAR STRATEGY ROUTER (5 piller / any4 piller — 1:3 R:R)
        # ══════════════════════════════════════════════════════════════════════
        pdh_pdl = analysis.get("pdh_pdl")
        vwap_info = analysis.get("vwap") or {}
        today_5m = analysis.get("today_5m")
        parallel_flat, slope_desc = self._is_parallel_vwap_ema20(vwap_info, m5)
        if parallel_flat:
            logger.info(f"⛔ Sideways Chop Guard: 20 EMA running flat/parallel ({slope_desc}) — no trade.")
            return None

        candidates: List[Tuple[int, Dict[str, Any]]] = []

        for direction in ("BULLISH", "BEARISH"):
            ev = self._evaluate_direction_gates(direction, analysis, call_wall, put_floor, atm)
            if not ev["data_fresh_ok"]:
                logger.warning(f"⛔ Stale/Incomplete Data Guard ({direction}): {ev['data_fresh_reason']} — skipping trade.")
                continue
            if not ev["ema_gate_ok"]:
                continue
            if not ev["flow_ok"]:
                logger.info(f"⛔ Flow Guard ({direction}): {ev['flow_reason']} — do not swim opposite of flow.")
                continue
            if not ev["vah_val_ok"]:
                logger.info(f"⏳ VAH/VAL 15M Guard ({direction}): {ev['vah_val_reason']}")
                continue
            br = ev["br"]
            if not ev["br_ok"]:
                logger.info(f"⛔ Pivot Break/Retest Guard ({direction}): {br['reason']}")
                continue
            binfo = ev["binfo"]
            if not ev["room_ok"]:
                continue

            p1_ok, p1_reason = ev["p1"]
            p2_ok, p2_reason = ev["p2"]
            p3_ok, p3_reason = ev["p3"]
            p4_ok, p4_reason = ev["p4"]
            p5_ok, p5_reason = ev["p5"]

            passed_count = ev["pillars_passed"]

            # Precedence: 5 piller (all 5 pass) > any4 piller (any 4 of 5 pass); all other strategies deleted.
            if p1_ok and p2_ok and p3_ok and p4_ok and p5_ok:
                strat_code, strat_name, tier_rank = "5_PILLER", "5 piller", 2
            elif passed_count >= 4:
                strat_code, strat_name, tier_rank = "ANY4_PILLER", "any4 piller", 1
            else:
                continue

            opt_type = "CE" if direction == "BULLISH" else "PE"
            itm_strike = (atm - step) if direction == "BULLISH" else (atm + step)
            next_expiry, strikes = self._get_target_expiry_and_chain()
            premium, sec_id = self._lookup_contract_details(itm_strike, opt_type, strikes)
            delta = compute_option_delta(spot, itm_strike, opt_type, dte_days=10.0)
            abs_delta = max(0.50, min(0.75, abs(float(delta or 0.60))))
            sl_pts = float(getattr(self, "sl", 20.0) or 20.0)
            rr_mult = float(getattr(self, "rr_ratio", 2.0) or 2.0)
            tgt_pts_focus = float(getattr(self, "tgt", 0.0) or round(sl_pts * rr_mult, 2))
            trail_pts = float(getattr(self, "trail_step", 20.0) or 20.0)
            rr_focus_label = (
                f"20:40 (1:{rr_mult:.1f} R:R) | SL -{sl_pts:.0f} pts | +{tgt_pts_focus:.0f} pt Target | "
                f"Trail {trail_pts:.0f} pts (Ref {binfo['sl_barrier_name']} ₹{binfo['sl_futures_level']:,.1f})"
            )

            def _st(ok: bool, txt: str) -> str:
                return f"{'PASS' if ok else 'SKIP'} ({txt})"

            p3_display = _st(p3_ok, p3_reason)
            sr_desc = f"Call Wall {call_wall} clear" if direction == "BULLISH" else f"Put Floor {put_floor} clear"
            loc_desc = f"{br['mode']} @ {br['key_level_name']} ₹{br['key_level_val']:,.1f}"

            pillar_flags = [
                ("Pillar 1 (Direction)", p1_ok),
                ("Pillar 2 (Location)", p2_ok),
                ("Pillar 3 (Alignment & Trigger)", p3_ok),
                ("Pillar 4 (Option Chain)", p4_ok),
                ("Pillar 5 (20 EMA Chop Guard)", p5_ok),
            ]
            satisfied_pillars = [name for name, ok in pillar_flags if ok]
            skipped_pillars = [name for name, ok in pillar_flags if not ok]
            if strat_code == "5_PILLER":
                strat_rationale = (
                    f"Chosen under Strategy 1 ('5 piller') because all 4 mandatory pre-gates "
                    f"(20 EMA & VWAP, 5M Candle Flow, {br['key_level_name']} Break/Retest within 40-pt zone, "
                    f"and {binfo['target_room_pts']:.1f} pts Pivot Room) AND all 5 of 5 pillars passed for {direction} ({opt_type})."
                )
            else:
                strat_rationale = (
                    f"Chosen under Strategy 2 ('any4 piller') because all 4 mandatory pre-gates passed "
                    f"and {passed_count} of 5 pillars passed ({', '.join(satisfied_pillars)}); "
                    f"skipped under any4 rule: {', '.join(skipped_pillars)}."
                )

            candidates.append((tier_rank, {
                "direction": direction,
                "option_type": opt_type,
                "strike": itm_strike,
                "security_id": sec_id,
                "moneyness": "ITM",
                "expiry": next_expiry,
                "atm_reference": atm,
                "premium": premium,
                "spot": spot,
                "futures_price": fut_px,
                "futures_symbol": self.futures_symbol,
                "basis": basis,
                "delta": delta,
                "setup_type": strat_code,
                "strategy_name": strat_name,
                "pillars_passed_count": passed_count,
                "satisfied_pillars": satisfied_pillars,
                "skipped_pillars": skipped_pillars,
                "strategy_rationale": strat_rationale,
                "risk_reward": rr_focus_label,
                "sl_points": sl_pts,
                "tgt_points": tgt_pts_focus,
                "trigger_barrier_name": binfo["trigger_barrier_name"],
                "trigger_barrier_level": binfo["trigger_barrier_level"],
                "sl_barrier_name": binfo["sl_barrier_name"],
                "sl_futures_level": binfo["sl_futures_level"],
                "barrier_chain": binfo["barrier_chain"],
                "target_room_pts": binfo["target_room_pts"],
                "next_obstacle": f"{binfo['next_obstacle_name']} @ {binfo['next_obstacle_level']:,.1f}",
                "pivot_key_level": f"{br['key_level_name']} @ {br['key_level_val']:,.1f}",
                "break_retest_mode": br["mode"],
                "pillars": {
                    "Pillar_1_Direction": _st(p1_ok, p1_reason),
                    "Pillar_2_Location": _st(p2_ok, p2_reason),
                    "Pillar_3_Trigger": f"{p3_display} | 1 Lot ITM {itm_strike} {opt_type} | Expiry {next_expiry}",
                    "Pillar_4_OptionChain": _st(p4_ok, p4_reason),
                    "Pillar_5_VWAP": _st(p5_ok, p5_reason),
                },
                "gates": {
                    "Strategy": strat_name,
                    "Strategy_Code": strat_code,
                    "Pillar 1 - Direction": _st(p1_ok, p1_reason),
                    "Pillar 2 - Location": _st(p2_ok, p2_reason),
                    "Pillar 3 - Alignment & Trigger": p3_display,
                    "Pillar 4 - Option Chain": _st(p4_ok, p4_reason),
                    "Pillar 5 - 20 EMA Chop Guard": _st(p5_ok, p5_reason),
                    "Target_Room": f"{binfo['target_room_pts']:.1f} pts (>= {binfo['min_runway']:.0f} Pivot req) before {binfo['next_obstacle_name']}",
                    "Trigger_Barrier": f"{binfo['trigger_barrier_name']} @ {binfo['trigger_barrier_level']:,.1f}",
                    "SL_Barrier": f"{binfo['sl_barrier_name']} @ {binfo['sl_futures_level']:,.1f} (SL -{sl_pts:.0f} / Trail -{trail_pts:.0f} opt pts)",
                    "Key_Level": f"{br['key_level_name']} @ ₹{br['key_level_val']:,.1f}",
                    "Break_Retest": br["reason"],
                    "VAH_VAL_15M": ev["vah_val_reason"],
                    "TF_Bias": bias, "H1_Bias": h1_bias, "News": news, "SR": sr_desc,
                    "5m": m5["pattern"], "EMA": m5["ema_cross"], "RSI": m5["rsi"], "VolRatio": m5["vol_ratio"],
                    "PCR": pcr, "Pivot_Loc": loc_desc, "VWAP": float(vwap_info.get("vwap") or 0.0),
                    "NIFTY_BN": nbn.get("alignment"),
                    "Contributors": f"{contrib.get('advances')}G/{contrib.get('declines')}R",
                    "Delta": delta,
                    "Contract": f"ITM ({itm_strike} {opt_type})",
                    "Expiry": f"Next Expiry ({next_expiry})",
                },
            }))

        if candidates:
            candidates.sort(key=lambda item: item[0], reverse=True)
            return candidates[0][1]

        return None

    def _check_pillar1_direction(
        self,
        direction: str,
        h1_bias: str,
        m15_bias: str,
        pcr: float,
        news: str,
        contrib: Dict[str, Any],
        nbn: Dict[str, Any],
        pdh_pdl: Optional[Dict[str, Any]] = None,
    ) -> tuple[bool, str]:
        """Pillar 1: Condition 1 (PDH/PDL oppose-or-break bias OR 1H/15M TF trend) + PCR/News + Breadth + Sister Index."""
        adv = int(contrib.get("advances", 0) or 0)
        dec = int(contrib.get("declines", 0) or 0)
        n50_pts = float(contrib.get("n50_pts", 0.0) or 0.0)
        alignment = str(nbn.get("alignment", "UNKNOWN"))
        pdh_bias = str((pdh_pdl or {}).get("bias") or "").upper()
        use_pdh_pdl = pdh_bias in ("BULLISH", "BEARISH", "WAIT_15M", "WAIT_1H", "NEUTRAL") and (pdh_pdl or {}).get("rule") != "NO_DATA"

        if direction == "BULLISH":
            pdh_ok = use_pdh_pdl and (pdh_bias == "BULLISH")
            tf_ok = h1_bias != "BEARISH" and m15_bias != "BEARISH" and ("BULLISH" in (h1_bias, m15_bias))
            trend_ok = pdh_ok or tf_ok
            oc_ok = (pcr >= 1.05) and (news != "BEARISH")
            breadth_ok = (n50_pts >= 0.0) if (adv == 0 and dec == 0) else ((adv > dec) or (n50_pts > 0.0))
            sister_ok = alignment != "BOTH_BEARISH"
        else:
            pdh_ok = use_pdh_pdl and (pdh_bias == "BEARISH")
            tf_ok = h1_bias != "BULLISH" and m15_bias != "BULLISH" and ("BEARISH" in (h1_bias, m15_bias))
            trend_ok = pdh_ok or tf_ok
            oc_ok = (0.0 < pcr <= 0.90) and (news != "BULLISH")
            breadth_ok = (n50_pts <= 0.0) if (adv == 0 and dec == 0) else ((dec > adv) or (n50_pts < 0.0))
            sister_ok = alignment != "BOTH_BULLISH"

        pdh_tag = f"PDH/PDL {(pdh_pdl or {}).get('bias')} ({(pdh_pdl or {}).get('rule')})" if use_pdh_pdl else "PDH/PDL NO_DATA"
        cond1_txt = f"{pdh_tag} | 1H {h1_bias}/15M {m15_bias}"
        reason = f"{cond1_txt} | PCR {pcr:.2f} | Breadth {adv}G/{dec}R | Sister {alignment}"
        return (trend_ok and oc_ok and breadth_ok and sister_ok), reason

    @staticmethod
    def _check_ema20_gate(
        direction: str,
        fut_px: float,
        m5: Dict[str, Any],
        vwap_info: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Mandatory 20 EMA + Session VWAP confirmation: CE above rising 20 EMA & VWAP; PE below falling 20 EMA & VWAP."""
        ema20 = float(m5.get("ema20") or 0.0)
        if ema20 <= 0:
            return False
        ema20_prev = float(m5.get("ema20_prev") or ema20)
        ema20_trend = str(m5.get("ema20_trend") or "").upper()
        if not ema20_trend:
            ema20_trend = "RISING" if ema20 > ema20_prev else ("FALLING" if ema20 < ema20_prev else "FLAT")

        vwap_px = float((vwap_info or {}).get("vwap") or 0.0) if (vwap_info and (vwap_info.get("valid") or float(vwap_info.get("vwap") or 0.0) > 0)) else 0.0
        if direction == "BULLISH":
            vwap_ok = (fut_px > vwap_px) if vwap_px > 0 else True
            return (fut_px > ema20) and (ema20_trend == "RISING") and vwap_ok
        vwap_ok = (fut_px < vwap_px) if vwap_px > 0 else True
        return (fut_px < ema20) and (ema20_trend == "FALLING") and vwap_ok

    @staticmethod
    def _check_data_freshness(
        sr: Dict[str, Any],
        m5: Dict[str, Any],
        deep_oc: Optional[Dict[str, Any]] = None,
        call_wall: int = 0,
        put_floor: int = 0,
        today_5m: Optional[List[Dict[str, Any]]] = None,
    ) -> tuple[bool, str]:
        """Blocks trade evaluation whenever option chain, spot/futures, or 5M candle data is stale or degraded (e.g. HTTP 429)."""
        spot = float((sr or {}).get("spot") or 0.0)
        fut_px = float((sr or {}).get("futures_price") or 0.0)
        pcr = float((sr or {}).get("pcr") or 0.0)
        sentiment = str((sr or {}).get("sentiment") or "")

        if spot <= 0.0 or fut_px <= 0.0:
            return False, f"Invalid Spot/Futures price (Spot {spot}, Fut {fut_px})"
        if not bool((sr or {}).get("chain_valid", True)) or "Awaiting Dhan" in sentiment:
            return False, f"Option Chain degraded/unavailable ({sentiment or 'chain_valid=False'})"
        if pcr <= 0.0:
            return False, f"Invalid Option Chain PCR ({pcr}) — possible HTTP 429 fallback"
        if call_wall <= 0 and put_floor <= 0 and not ((deep_oc or {}).get("strike_buildups")):
            return False, "Missing Option Chain OI Walls and strike buildups"

        if today_5m:
            last_bar = today_5m[-1]
            bar_ts = int(last_bar.get("time") or 0)
            if bar_ts > 0:
                now_ist = datetime.now(IST)
                bar_dt = datetime.fromtimestamp(bar_ts, tz=IST)
                in_live_window = (
                    bar_dt.date() == now_ist.date()
                    and now_ist.weekday() < 5
                    and (now_ist.hour > 9 or (now_ist.hour == 9 and now_ist.minute >= 20))
                    and (now_ist.hour < 15 or (now_ist.hour == 15 and now_ist.minute <= 30))
                )
                if in_live_window:
                    age_sec = time.time() - bar_ts
                    if age_sec > 600:
                        return False, f"5M Futures candle feed stale ({int(age_sec)}s old > 600s)"

        return True, f"Fresh Live Data (PCR {pcr:.2f} | Spot ₹{spot:,.1f} | Fut ₹{fut_px:,.1f})"

    @staticmethod
    def _check_flow_gate(direction: str, m5: Dict[str, Any]) -> tuple[bool, str]:
        """Always trade WITH candle price-action flow (GREEN for CE, RED for PE; never counter-flow)."""
        last = m5.get("last_candle")
        if isinstance(last, dict) and ("open" in last) and ("close" in last):
            o = float(last["open"])
            c = float(last["close"])
            if direction == "BULLISH":
                return (c > o), f"Flow {'GREEN' if c > o else 'RED/DOJI'} (O {o:,.1f} -> C {c:,.1f})"
            return (c < o), f"Flow {'RED' if c < o else 'GREEN/DOJI'} (O {o:,.1f} -> C {c:,.1f})"
        return True, "Flow assumed (no candle OHLC)"

    def _check_vah_val_15m_confirmation(
        self,
        direction: str,
        fut_px: float,
        vp: Dict[str, Any],
        today_5m: Optional[List[Dict[str, Any]]] = None,
        sr: Optional[Dict[str, Any]] = None,
    ) -> tuple[bool, str]:
        """
        VAH / VAL 15-Minute Confirmation Guard (with post-VAH/VAL Pivot-Cross override):
          - Never take a VAH/VAL breakout trade immediately just because price broke VAH or VAL.
          - When Futures breaks above VAH (BULLISH) or below VAL (BEARISH), require >= 3
            consecutive 5M candles (15 minutes) closing outside VAH/VAL, UNLESS price has also
            crossed a Pivot level (PP / R1..R4 / S1..S4) positioned at/beyond VAH (for CE) or
            at/beyond VAL (for PE) — in which case entry is allowed immediately if all other
            strategy pillars pass.
          - Inside Value Area (VAL <= fut_px <= VAH), this gate passes immediately.
        """
        vah = float((vp or {}).get("vah") or 0.0)
        val = float((vp or {}).get("val") or 0.0)
        if vah <= 0 or val <= 0 or vah <= val:
            return True, "VAH/VAL unavailable"

        if val <= fut_px <= vah:
            return True, f"Inside Value Area (VAL ₹{val:,.1f} - VAH ₹{vah:,.1f})"

        is_bank = "BANK" in getattr(self, "symbol", "NIFTY").upper()
        touch_tol = 15.0 if is_bank else 5.0
        loc_prox = 100.0 if is_bank else 40.0
        pivot_levels: List[Tuple[str, float]] = []
        if isinstance(sr, dict):
            for key_nm in ("R4", "R3", "R2", "R1", "PP", "S1", "S2", "S3", "S4"):
                pv = float(sr.get(key_nm.lower()) or 0.0)
                if pv > 0:
                    pivot_levels.append((key_nm, pv))

        if direction == "BULLISH":
            if fut_px <= vah:
                return True, f"Fut ₹{fut_px:,.1f} not a VAH breakout (VAH ₹{vah:,.1f})"
            if today_5m is None:
                return True, f"Above VAH ₹{vah:,.1f} (no 5M series)"
            streak = 0
            for bar in reversed(today_5m):
                if float(bar.get("close") or 0.0) > vah:
                    streak += 1
                else:
                    break
            if streak >= 3:
                return True, f"VAH ₹{vah:,.1f} breakout confirmed ({streak}x 5M = {streak * 5}m >= 15m)"

            # Pivot-Cross override: a Pivot line (PP/R1..R4/S1..S4) at/beyond VAH was just crossed
            cur_c = float(today_5m[-1].get("close") or fut_px) if today_5m else fut_px
            recent_bars = today_5m[-4:]
            for nm, pv in sorted(pivot_levels, key=lambda x: x[1]):
                if pv >= vah and fut_px > pv and cur_c > pv and (fut_px - pv) <= loc_prox:
                    crossed = any(
                        float(b.get("low") or b.get("open") or b.get("close") or 0.0) <= pv + touch_tol
                        or float(b.get("open") or b.get("close") or 0.0) <= pv
                        for b in recent_bars
                    )
                    if crossed:
                        return True, f"VAH ₹{vah:,.1f} break + crossed {nm} ₹{pv:,.1f} (immediate Pivot-cross pass)"

            return False, f"VAH ₹{vah:,.1f} break held only {streak * 5}/15 min ({streak}/3 5M bars) — waiting 15M confirmation"

        if fut_px >= val:
            return True, f"Fut ₹{fut_px:,.1f} not a VAL breakdown (VAL ₹{val:,.1f})"
        if today_5m is None:
            return True, f"Below VAL ₹{val:,.1f} (no 5M series)"
        streak = 0
        for bar in reversed(today_5m):
            if float(bar.get("close") or 0.0) < val:
                streak += 1
            else:
                break
        if streak >= 3:
            return True, f"VAL ₹{val:,.1f} breakdown confirmed ({streak}x 5M = {streak * 5}m >= 15m)"

        # Pivot-Cross override: a Pivot line (PP/R1..R4/S1..S4) at/below VAL was just crossed
        cur_c = float(today_5m[-1].get("close") or fut_px) if today_5m else fut_px
        recent_bars = today_5m[-4:]
        for nm, pv in sorted(pivot_levels, key=lambda x: x[1], reverse=True):
            if pv <= val and fut_px < pv and cur_c < pv and (pv - fut_px) <= loc_prox:
                crossed = any(
                    float(b.get("high") or b.get("open") or b.get("close") or 0.0) >= pv - touch_tol
                    or float(b.get("open") or b.get("close") or 0.0) >= pv
                    for b in recent_bars
                )
                if crossed:
                    return True, f"VAL ₹{val:,.1f} break + crossed {nm} ₹{pv:,.1f} (immediate Pivot-cross pass)"

        return False, f"VAL ₹{val:,.1f} break held only {streak * 5}/15 min ({streak}/3 5M bars) — waiting 15M confirmation"

    def _is_parallel_vwap_ema20(
        self,
        vwap_info: Optional[Dict[str, Any]],
        m5: Dict[str, Any],
    ) -> tuple[bool, str]:
        """Returns (True, slope_desc) when 20 EMA is running flat/horizontal (sideways chop guard)."""
        ema20 = float(m5.get("ema20") or 0.0)
        if ema20 <= 0:
            return False, "EMA20 unavailable"

        sym = getattr(self, "symbol", "NIFTY").upper()
        scale = 2.5 if "BANK" in sym else 1.0
        ema20_d3 = m5.get("ema20_d3")
        if ema20_d3 is not None:
            is_flat = abs(float(ema20_d3)) < 8.0 * scale
            return is_flat, f"EMA20 d3 {float(ema20_d3):+.2f}"

        ema20_prev = float(m5.get("ema20_prev") or ema20)
        d1 = ema20 - ema20_prev
        is_flat = abs(d1) < 2.5 * scale
        return is_flat, f"EMA20 d1 {d1:+.2f}"

    def _check_pillar5_vwap(
        self,
        direction: str,
        fut_px: float,
        vwap_info: Optional[Dict[str, Any]],
        m5: Dict[str, Any],
    ) -> tuple[bool, str]:
        """Pillar 5 (Where Not To Trade): Anti-Parallel / Flat 20 EMA Chop Guard (block when 20 EMA is flat/parallel)."""
        ema20 = float(m5.get("ema20") or 0.0)
        if ema20 <= 0:
            return False, "EMA20 unavailable"
        parallel_flat, slope_desc = self._is_parallel_vwap_ema20(vwap_info, m5)
        flat_tag = "FLAT 20 EMA BLOCKED" if parallel_flat else "Trending 20 EMA"
        return (not parallel_flat), f"{slope_desc} | {flat_tag}"

    def _resolve_pillar2_barriers(
        self,
        direction: str,
        fut_px: float,
        sr: Dict[str, Any],
        m5: Dict[str, Any],
        vwap_info: Optional[Dict[str, Any]] = None,
        key_level_val: float = 0.0,
    ) -> Dict[str, Any]:
        """
        Orders active defensive barriers among Resistance/Support, 20 EMA, and Session VWAP:
          - BEARISH (PE): overhead ceilings (nearest Resistance, EMA20, VWAP) sorted ascending.
          - BULLISH (CE): floor supports (nearest Support, EMA20, VWAP) sorted descending.
        Checks Pivot-based room (>= 100 pts NIFTY / >= 250 pts BANKNIFTY) from the triggered/reference
        level to the next unbroken Pivot level (with PDH/PDL obstacle clearance). The 40-pt trigger
        zone from that level is enforced by _assess_pivot_break_retest (no duplicate 40-pt barrier gate).
        The 2nd distinct barrier beyond the 1st becomes the Dynamic Stop Loss level.
        """
        sym = getattr(self, "symbol", "NIFTY").upper()
        is_bank = "BANK" in sym
        touch_tol = 15.0 if is_bank else 5.0
        loc_prox = 100.0 if is_bank else 40.0
        min_sep = 20.0 if is_bank else 8.0
        fallback_sl_fut = 60.0 if is_bank else 25.0

        pp = float(sr.get("pp") or 0.0)
        s1 = float(sr.get("s1") or 0.0)
        s2 = float(sr.get("s2") or 0.0)
        s3 = float(sr.get("s3") or 0.0)
        s4 = float(sr.get("s4") or 0.0)
        r1 = float(sr.get("r1") or 0.0)
        r2 = float(sr.get("r2") or 0.0)
        r3 = float(sr.get("r3") or 0.0)
        r4 = float(sr.get("r4") or 0.0)
        pdh = float(sr.get("pdh") or 0.0)
        pdl = float(sr.get("pdl") or 0.0)
        intraday_res = float(sr.get("intraday_res") or 0.0)
        intraday_sup = float(sr.get("intraday_sup") or 0.0)
        ema20 = float(m5.get("ema20") or 0.0)
        vwap_px = float((vwap_info or {}).get("vwap") or 0.0) if ((vwap_info or {}).get("valid") or (vwap_info or {}).get("vwap")) else 0.0

        named_sr = [
            ("R4", r4), ("R3", r3), ("R2", r2), ("R1", r1), ("PDH", pdh),
            ("PP", pp), ("PDL", pdl), ("S1", s1), ("S2", s2), ("S3", s3), ("S4", s4),
            ("IntradayRes", intraday_res), ("IntradaySup", intraday_sup),
        ]

        barriers: List[Tuple[str, float]] = []
        extra_sr: List[Tuple[str, float]] = []
        if direction == "BEARISH":
            sr_cands = [(nm, val) for nm, val in named_sr if val > 0 and nm != "IntradaySup" and val >= fut_px - touch_tol]
            sr_cands.sort(key=lambda item: item[1])
            if sr_cands:
                barriers.append(sr_cands[0])
                extra_sr = sr_cands[1:]
            if ema20 > 0 and ema20 >= fut_px - touch_tol:
                barriers.append(("EMA20", ema20))
            if vwap_px > 0 and vwap_px >= fut_px - touch_tol:
                barriers.append(("VWAP", vwap_px))
            barriers.sort(key=lambda item: item[1])
            all_ordered = sorted(barriers + extra_sr, key=lambda item: item[1])
        else:
            sr_cands = [(nm, val) for nm, val in named_sr if val > 0 and nm != "IntradayRes" and val <= fut_px + touch_tol]
            sr_cands.sort(key=lambda item: item[1], reverse=True)
            if sr_cands:
                barriers.append(sr_cands[0])
                extra_sr = sr_cands[1:]
            if ema20 > 0 and ema20 <= fut_px + touch_tol:
                barriers.append(("EMA20", ema20))
            if vwap_px > 0 and vwap_px <= fut_px + touch_tol:
                barriers.append(("VWAP", vwap_px))
            barriers.sort(key=lambda item: item[1], reverse=True)
            all_ordered = sorted(barriers + extra_sr, key=lambda item: item[1], reverse=True)

        if not barriers:
            fb_lvl = round(fut_px + fallback_sl_fut, 2) if direction == "BEARISH" else round(fut_px - fallback_sl_fut, 2)
            return {
                "precise_ok": False,
                "barrier_prox_ok": False,
                "reaction_ok": False,
                "target_room_pts": 0.0,
                "min_runway": 250.0 if is_bank else 100.0,
                "next_obstacle_name": "NONE",
                "next_obstacle_level": 0.0,
                "trigger_barrier_name": "NONE",
                "trigger_barrier_level": 0.0,
                "dist_to_1st": 999.0,
                "sl_barrier_name": "Fallback",
                "sl_futures_level": fb_lvl,
                "barrier_chain": "No defensive barrier",
            }

        b1_name, b1_val = barriers[0]
        dist_1 = (b1_val - fut_px) if direction == "BEARISH" else (fut_px - b1_val)
        barrier_prox_ok = dist_1 <= loc_prox

        # Pivot-ladder destination room (>= 100 pts NIFTY / >= 250 pts BANKNIFTY) measured
        # strictly on Pivot points (PP, R1..R4, S1..S4).
        # PDH/PDL also count as destination obstacles, with reversal priority:
        #   - If PDH reversed price, PDL has NO priority (excluded as downside obstacle).
        #   - If PDL reversed price, PDH has NO priority (excluded as upside obstacle).
        # Minor intraday wicks (SessionLow/IntradaySup) never block structural room.
        min_runway = 250.0 if is_bank else 100.0
        pd_min_room = 100.0 if is_bank else 40.0
        rev_tol = 50.0 if is_bank else 20.0
        sess_hi = max(float(sr.get("session_high") or 0.0), float(sr.get("high") or 0.0))
        lo_vals = [v for v in (float(sr.get("session_low") or 0.0), float(sr.get("low") or 0.0)) if v > 0]
        sess_lo = min(lo_vals) if lo_vals else 0.0
        pdh_reversed = (pdh > 0 and sess_hi > 0 and sess_hi >= (pdh - rev_tol) and fut_px < (pdh - touch_tol))
        pdl_reversed = (pdl > 0 and sess_lo > 0 and sess_lo <= (pdl + rev_tol) and fut_px > (pdl + touch_tol))

        pivot_ladder = (
            ("R4", r4), ("R3", r3), ("R2", r2), ("R1", r1),
            ("PP", pp),
            ("S1", s1), ("S2", s2), ("S3", s3), ("S4", s4),
        )
        bear_obstacles = list(pivot_ladder) + ([] if pdh_reversed else [("PDL", pdl)])
        bull_obstacles = list(pivot_ladder) + ([] if pdl_reversed else [("PDH", pdh)])

        # Reference level from which Pivot room is measured (triggered level within 40 pts, else nearest Pivot within 40 pts, else fut_px)
        ref_px = fut_px
        if direction == "BEARISH":
            if key_level_val > 0 and (-touch_tol <= (key_level_val - fut_px) <= loc_prox):
                ref_px = max(fut_px, key_level_val)
            else:
                near_pivs = [val for _, val in pivot_ladder if val > 0 and (-touch_tol <= (val - fut_px) <= loc_prox)]
                if near_pivs:
                    ref_px = min(near_pivs)

            down_pivots = [(nm, val) for nm, val in pivot_ladder if 0 < val < (fut_px - touch_tol)]
            next_pivot = max(down_pivots, key=lambda item: item[1]) if down_pivots else None
            pivot_room_pts = (ref_px - next_pivot[1]) if next_pivot else 999.0

            down_obs = [(nm, val) for nm, val in bear_obstacles if 0 < val < (fut_px - touch_tol)]
            next_obs = max(down_obs, key=lambda item: item[1]) if down_obs else None
            obs_room_pts = (fut_px - next_obs[1]) if next_obs else 999.0
        else:
            if key_level_val > 0 and (-touch_tol <= (fut_px - key_level_val) <= loc_prox):
                ref_px = min(fut_px, key_level_val)
            else:
                near_pivs = [val for _, val in pivot_ladder if val > 0 and (-touch_tol <= (fut_px - val) <= loc_prox)]
                if near_pivs:
                    ref_px = max(near_pivs)

            up_pivots = [(nm, val) for nm, val in pivot_ladder if val > (fut_px + touch_tol)]
            next_pivot = min(up_pivots, key=lambda item: item[1]) if up_pivots else None
            pivot_room_pts = (next_pivot[1] - ref_px) if next_pivot else 999.0

            up_obs = [(nm, val) for nm, val in bull_obstacles if val > (fut_px + touch_tol)]
            next_obs = min(up_obs, key=lambda item: item[1]) if up_obs else None
            obs_room_pts = (next_obs[1] - fut_px) if next_obs else 999.0

        pd_clear = True
        if next_obs and next_obs[0] in ("PDH", "PDL"):
            pd_clear = obs_room_pts >= pd_min_room

        reaction_ok = (pivot_room_pts >= min_runway) and pd_clear
        precise_ok = reaction_ok
        room_pts = pivot_room_pts

        # Next distinct barrier beyond b1 serves as Dynamic Stop Loss
        sl_pool = all_ordered[1:]
        b2 = next(
            (
                (nm, val)
                for nm, val in sl_pool
                if ((val - b1_val) >= min_sep if direction == "BEARISH" else (b1_val - val) >= min_sep)
            ),
            None,
        )
        if b2 is None:
            sl_name = f"{b1_name}+Buf"
            sl_lvl = round(b1_val + fallback_sl_fut, 2) if direction == "BEARISH" else round(b1_val - fallback_sl_fut, 2)
        else:
            sl_name, sl_lvl = b2[0], round(b2[1], 2)

        # Deduplicate display chain cleanly while preserving barrier order
        seen_chain: List[str] = []
        for nm, val in barriers:
            seen_chain.append(f"{nm} {val:,.1f}")
        if b2 is not None and f"{sl_name} {sl_lvl:,.1f}" not in seen_chain:
            seen_chain.append(f"{sl_name} {sl_lvl:,.1f}")

        return {
            "precise_ok": precise_ok,
            "barrier_prox_ok": barrier_prox_ok,
            "reaction_ok": reaction_ok,
            "pd_clear": pd_clear,
            "target_room_pts": round(room_pts, 1),
            "obs_room_pts": round(obs_room_pts, 1),
            "min_runway": min_runway,
            "next_pivot_name": next_pivot[0] if next_pivot else "OPEN_SKY",
            "next_pivot_level": round(next_pivot[1], 2) if next_pivot else 0.0,
            "next_obstacle_name": next_obs[0] if next_obs else "OPEN_SKY",
            "next_obstacle_level": round(next_obs[1], 2) if next_obs else 0.0,
            "trigger_barrier_name": b1_name,
            "trigger_barrier_level": round(b1_val, 2),
            "dist_to_1st": round(dist_1, 1),
            "sl_barrier_name": sl_name,
            "sl_futures_level": sl_lvl,
            "barrier_chain": " -> ".join(seen_chain),
        }

    def _assess_pivot_break_retest(
        self,
        direction: str,
        fut_px: float,
        sr: Dict[str, Any],
        today_5m: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        5-Min Pivot Key-Level Break & Retest Confirmation (no POC):
          1. Key levels = Pivot Points (R4..R1, PP, S1..S4), PDH, PDL, and Intraday swing S/R.
          2. BEARISH (PE): a prior 5m bar broke & closed below a key level L, followed by a
             retest up near L and RED rejection close back below/at L (or direct RED rejection at L).
          3. BULLISH (CE): a prior 5m bar broke & closed above a key level L, followed by a
             retest down near L and GREEN bounce close back above/at L (or direct GREEN bounce at L).
        """
        if today_5m is None:
            return {"confirmed": True, "mode": "NO_M5_SERIES", "key_level_name": "Pivot", "key_level_val": float(sr.get("pp") or 0.0), "reason": "Pivot zone only"}
        if len(today_5m) < 2:
            return {"confirmed": False, "mode": "WAIT_BARS", "key_level_name": "NONE", "key_level_val": 0.0, "reason": "Waiting for >= 2 intraday 5m bars"}

        is_bank = "BANK" in getattr(self, "symbol", "NIFTY").upper()
        retest_tol = 35.0 if is_bank else 15.0
        touch_tol = 15.0 if is_bank else 5.0
        loc_prox = 100.0 if is_bank else 40.0
        break_margin = 5.0 if is_bank else 2.0

        pivot_keys: List[Tuple[str, float]] = [
            ("R4", float(sr.get("r4") or 0.0)),
            ("R3", float(sr.get("r3") or 0.0)),
            ("R2", float(sr.get("r2") or 0.0)),
            ("R1", float(sr.get("r1") or 0.0)),
            ("PDH", float(sr.get("pdh") or 0.0)),
            ("PP", float(sr.get("pp") or 0.0)),
            ("PDL", float(sr.get("pdl") or 0.0)),
            ("S1", float(sr.get("s1") or 0.0)),
            ("S2", float(sr.get("s2") or 0.0)),
            ("S3", float(sr.get("s3") or 0.0)),
            ("S4", float(sr.get("s4") or 0.0)),
        ]
        # Sort candidate key levels closest to current price first
        valid_keys = [(nm, val) for nm, val in pivot_keys if val > 0]
        valid_keys.sort(key=lambda item: abs(item[1] - fut_px))

        cur = today_5m[-1]
        prev_bar = today_5m[-2]
        prior = today_5m[max(0, len(today_5m) - 19) : -1]
        cur_o = float(cur.get("open") or cur.get("close") or 0.0)
        cur_h = float(cur.get("high") or cur.get("close") or 0.0)
        cur_l = float(cur.get("low") or cur.get("close") or 0.0)
        cur_c = float(cur.get("close") or 0.0)
        prev_h = float(prev_bar.get("high") or prev_bar.get("close") or 0.0)
        prev_l = float(prev_bar.get("low") or prev_bar.get("close") or 0.0)

        if direction == "BEARISH":
            is_red = cur_c < cur_o
            # Priority 1: Prior 5m break below Pivot key level L -> retest & RED rejection below L
            for nm, lvl in valid_keys:
                broke_idx = None
                for j, bk in enumerate(prior):
                    bk_c = float(bk.get("close") or 0.0)
                    bk_h = float(bk.get("high") or bk_c)
                    bk_o = float(bk.get("open") or bk_c)
                    prev_c_ok = j > 0 and float(prior[j - 1].get("close") or 0.0) >= (lvl - touch_tol)
                    if bk_c < (lvl - break_margin) and (bk_h >= (lvl - touch_tol) or bk_o >= (lvl - touch_tol) or prev_c_ok):
                        broke_idx = j
                if broke_idx is not None:
                    retest_hi = max(cur_h, prev_h)
                    near_on_cur = (cur_h >= lvl - retest_tol) or ((lvl - fut_px) <= loc_prox)
                    if is_red and (retest_hi >= lvl - retest_tol) and (cur_c <= lvl + touch_tol) and near_on_cur:
                        return {
                            "confirmed": True,
                            "mode": "BREAK_RETEST",
                            "key_level_name": nm,
                            "key_level_val": round(lvl, 2),
                            "reason": f"5M Broke & Retested {nm} ₹{lvl:,.1f} -> RED Rejection (C ₹{cur_c:,.1f})",
                        }
            # Priority 2: Direct RED rejection off Pivot key level L
            for nm, lvl in valid_keys:
                if is_red and (cur_h >= lvl - retest_tol) and (cur_c <= lvl + touch_tol) and ((lvl - fut_px) <= loc_prox):
                    return {
                        "confirmed": True,
                        "mode": "PIVOT_REJECTION",
                        "key_level_name": nm,
                        "key_level_val": round(lvl, 2),
                        "reason": f"5M Direct Rejection at {nm} ₹{lvl:,.1f} (H ₹{cur_h:,.1f} -> C ₹{cur_c:,.1f})",
                    }
            return {
                "confirmed": False,
                "mode": "NO_BREAK_RETEST",
                "key_level_name": valid_keys[0][0] if valid_keys else "NONE",
                "key_level_val": round(valid_keys[0][1], 2) if valid_keys else 0.0,
                "reason": "Waiting for 5M break below Pivot key level + retest RED rejection",
            }

        # BULLISH (CE): Break above Pivot key level L -> retest & GREEN bounce above L
        is_green = cur_c > cur_o
        for nm, lvl in valid_keys:
            broke_idx = None
            for j, bk in enumerate(prior):
                bk_c = float(bk.get("close") or 0.0)
                bk_l = float(bk.get("low") or bk_c)
                bk_o = float(bk.get("open") or bk_c)
                prev_c_ok = j > 0 and float(prior[j - 1].get("close") or 0.0) <= (lvl + touch_tol)
                if bk_c > (lvl + break_margin) and (bk_l <= (lvl + touch_tol) or bk_o <= (lvl + touch_tol) or prev_c_ok):
                    broke_idx = j
            if broke_idx is not None:
                retest_lo = min(cur_l, prev_l)
                near_on_cur = (cur_l <= lvl + retest_tol) or ((fut_px - lvl) <= loc_prox)
                if is_green and (retest_lo <= lvl + retest_tol) and (cur_c >= lvl - touch_tol) and near_on_cur:
                    return {
                        "confirmed": True,
                        "mode": "BREAK_RETEST",
                        "key_level_name": nm,
                        "key_level_val": round(lvl, 2),
                        "reason": f"5M Broke & Retested {nm} ₹{lvl:,.1f} -> GREEN Bounce (C ₹{cur_c:,.1f})",
                    }
        for nm, lvl in valid_keys:
            if is_green and (cur_l <= lvl + retest_tol) and (cur_c >= lvl - touch_tol) and ((fut_px - lvl) <= loc_prox):
                return {
                    "confirmed": True,
                    "mode": "PIVOT_BOUNCE",
                    "key_level_name": nm,
                    "key_level_val": round(lvl, 2),
                    "reason": f"5M Direct Bounce at {nm} ₹{lvl:,.1f} (L ₹{cur_l:,.1f} -> C ₹{cur_c:,.1f})",
                }
        return {
            "confirmed": False,
            "mode": "NO_BREAK_RETEST",
            "key_level_name": valid_keys[0][0] if valid_keys else "NONE",
            "key_level_val": round(valid_keys[0][1], 2) if valid_keys else 0.0,
            "reason": "Waiting for 5M break above Pivot key level + retest GREEN bounce",
        }

    def _check_pillar2_location(
        self,
        direction: str,
        fut_px: float,
        spot: float,
        poc: float,
        call_wall: float,
        put_floor: float,
        sr: Optional[Dict[str, Any]] = None,
        m5: Optional[Dict[str, Any]] = None,
        vwap_info: Optional[Dict[str, Any]] = None,
        today_5m: Optional[List[Dict[str, Any]]] = None,
    ) -> tuple[bool, str]:
        """
        Pillar 2 (Pivot S/R Location & Break-Retest Confirmation — No POC):
          1. Pivot Key Levels (PP, R1..R4, S1..S4, PDH, PDL) as Support & Resistance.
          2. 5M Break & Retest (rejection for PE; bounce for CE).
          3. 20 EMA & VWAP Gate: CE above rising 20 EMA & VWAP; PE below falling 20 EMA & VWAP.
          4. OI Wall clearance (25 pts NIFTY / 75 pts BANKNIFTY) using strictly 2 max-OI levels
             within ATM ± 5 strikes (1 Max Call OI strike + 1 Max Put OI strike).
        """
        sym = getattr(self, "symbol", "NIFTY").upper()
        wall_clearance = 75.0 if "BANK" in sym else 25.0
        near_sr = 100.0 if "BANK" in sym else 40.0

        if sr is not None and m5 is not None:
            pp = float(sr.get("pp") or 0.0)
            s1 = float(sr.get("s1") or 0.0)
            s2 = float(sr.get("s2") or 0.0)
            s3 = float(sr.get("s3") or 0.0)
            s4 = float(sr.get("s4") or 0.0)
            r1 = float(sr.get("r1") or 0.0)
            r2 = float(sr.get("r2") or 0.0)
            r3 = float(sr.get("r3") or 0.0)
            r4 = float(sr.get("r4") or 0.0)
            pdh = float(sr.get("pdh") or 0.0)
            pdl = float(sr.get("pdl") or 0.0)
            intraday_res = float(sr.get("intraday_res") or 0.0)
            intraday_sup = float(sr.get("intraday_sup") or 0.0)

            ema20 = float(m5.get("ema20") or 0.0)
            ema20_prev = float(m5.get("ema20_prev") or ema20)
            ema20_trend = str(m5.get("ema20_trend") or "").upper()
            if not ema20_trend:
                ema20_trend = "RISING" if ema20 > ema20_prev else ("FALLING" if ema20 < ema20_prev else "FLAT")
            ema_ok = self._check_ema20_gate(direction, fut_px, m5, vwap_info=vwap_info)
            vwap_px_disp = float((vwap_info or {}).get("vwap") or 0.0) if (vwap_info and (vwap_info.get("valid") or float(vwap_info.get("vwap") or 0.0) > 0)) else 0.0
            vwap_tag = (
                f" | Fut ₹{fut_px:,.1f} {'>' if fut_px > vwap_px_disp else ('<' if fut_px < vwap_px_disp else '==')} VWAP ₹{vwap_px_disp:,.1f}"
                if vwap_px_disp > 0
                else ""
            )
            br = self._assess_pivot_break_retest(direction, fut_px, sr, today_5m=today_5m)
            binfo = self._resolve_pillar2_barriers(
                direction, fut_px, sr, m5, vwap_info=vwap_info,
                key_level_val=float(br.get("key_level_val") or 0.0) if br.get("confirmed") else 0.0,
            )
            precise_ok = bool(binfo["precise_ok"]) and bool(br["confirmed"])
            barrier_tag = (
                f"{br['reason']} | Room {binfo['target_room_pts']:.0f} pts ({binfo['next_obstacle_name']}) | "
                f"1st {binfo['trigger_barrier_name']} {binfo['trigger_barrier_level']:,.1f} "
                f"({binfo['dist_to_1st']:+.1f} pts) -> DynSL {binfo['sl_barrier_name']} {binfo['sl_futures_level']:,.1f}"
            )

            if direction == "BULLISH":
                loc_tags = []
                if pp > 0 and fut_px >= pp:
                    loc_tags.append(f"Above Pivot {pp:,.1f}")
                if any(lvl > 0 and lvl <= fut_px <= lvl + near_sr for lvl in (s1, s2, s3, s4)):
                    loc_tags.append("Above & Near Pivot Support")
                if intraday_sup > 0 and intraday_sup <= fut_px <= intraday_sup + near_sr:
                    loc_tags.append(f"Near Intraday Sup {intraday_sup:,.1f}")
                if pdl > 0 and pdl <= fut_px <= pdl + near_sr:
                    loc_tags.append(f"Above & Near PDL {pdl:,.1f}")
                if pdh > 0 and fut_px >= pdh:
                    loc_tags.append(f"Above & Near PDH {pdh:,.1f}" if fut_px <= pdh + near_sr else f"Above PDH {pdh:,.1f}")
                if br["confirmed"] and br["mode"] in ("BREAK_RETEST", "PIVOT_BOUNCE"):
                    loc_tags.append(f"{br['mode']} @ {br['key_level_name']}")
                loc_ok = bool(loc_tags) and precise_ok
                wall_dist = (call_wall - spot) if call_wall > 0 else None
                wall_ok = (wall_dist is None) or not (0 <= wall_dist <= wall_clearance)
                wall_desc = (
                    f"Call Wall {int(call_wall)} clear ({wall_dist:+.0f} pts)"
                    if wall_dist is not None
                    else "No Call Wall cap"
                )
                loc_desc = ", ".join(loc_tags) if loc_tags else "No Bullish Pivot S/R/PDL/PDH zone"
                return (loc_ok and ema_ok and wall_ok), (
                    f"{loc_desc} | {barrier_tag} | Fut ₹{fut_px:,.1f} {'>' if fut_px > ema20 else '<='} EMA20 ₹{ema20:,.1f} ({ema20_trend}){vwap_tag} | {wall_desc}"
                )

            loc_tags = []
            if pp > 0 and fut_px <= pp:
                loc_tags.append(f"Below Pivot {pp:,.1f}")
            if any(lvl > 0 and (lvl - near_sr) <= fut_px <= (lvl + 10.0) for lvl in (r1, r2, r3, r4, s1, s2, s3)):
                loc_tags.append("Below/Near Pivot Key Level")
            if intraday_res > 0 and (intraday_res - near_sr) <= fut_px <= (intraday_res + 10.0):
                loc_tags.append(f"Near Intraday Res {intraday_res:,.1f}")
            if pdh > 0 and (pdh - near_sr) <= fut_px <= pdh:
                loc_tags.append(f"Below & Near PDH {pdh:,.1f}")
            if pdl > 0 and fut_px <= pdl:
                loc_tags.append(f"Below & Near PDL {pdl:,.1f}" if fut_px >= pdl - near_sr else f"Below PDL {pdl:,.1f}")
            if br["confirmed"] and br["mode"] in ("BREAK_RETEST", "PIVOT_REJECTION"):
                loc_tags.append(f"{br['mode']} @ {br['key_level_name']}")
            loc_ok = bool(loc_tags) and precise_ok
            floor_dist = (spot - put_floor) if put_floor > 0 else None
            wall_ok = (floor_dist is None) or not (0 <= floor_dist <= wall_clearance)
            wall_desc = (
                f"Put Floor {int(put_floor)} clear ({floor_dist:+.0f} pts)"
                if floor_dist is not None
                else "No Put Floor cap"
            )
            loc_desc = ", ".join(loc_tags) if loc_tags else "No Bearish Pivot R/PDH/PDL zone"
            return (loc_ok and ema_ok and wall_ok), (
                f"{loc_desc} | {barrier_tag} | Fut ₹{fut_px:,.1f} {'<' if fut_px < ema20 else '>='} EMA20 ₹{ema20:,.1f} ({ema20_trend}){vwap_tag} | {wall_desc}"
            )

        if direction == "BULLISH":
            value_ok = fut_px >= poc
            wall_dist = (call_wall - spot) if call_wall > 0 else None
            wall_ok = (wall_dist is None) or not (0 <= wall_dist <= wall_clearance)
            wall_desc = (
                f"Call Wall {int(call_wall)} clear ({wall_dist:+.0f} pts)"
                if wall_dist is not None
                else "No Call Wall cap"
            )
            return (value_ok and wall_ok), f"Futures ₹{fut_px:,.1f} >= POC ₹{poc:,.1f} | {wall_desc}"

        value_ok = fut_px <= poc
        floor_dist = (spot - put_floor) if put_floor > 0 else None
        wall_ok = (floor_dist is None) or not (0 <= floor_dist <= wall_clearance)
        wall_desc = (
            f"Put Floor {int(put_floor)} clear ({floor_dist:+.0f} pts)"
            if floor_dist is not None
            else "No Put Floor cap"
        )
        return (value_ok and wall_ok), f"Futures ₹{fut_px:,.1f} <= POC ₹{poc:,.1f} | {wall_desc}"

    @staticmethod
    def _is_nbn_aligned(direction: str, nbn: Dict[str, Any]) -> bool:
        alignment = str(nbn.get("alignment") or "UNKNOWN").upper()
        return alignment == ("BOTH_BULLISH" if direction == "BULLISH" else "BOTH_BEARISH")

    def _check_pillar3_alignment_and_trigger(
        self,
        direction: str,
        nbn: Dict[str, Any],
        contrib: Dict[str, Any],
        m5: Optional[Dict[str, Any]] = None,
    ) -> tuple[bool, str]:
        """
        Pillar 3 Confirmation:
          1. NIFTY & BANKNIFTY Alignment (no divergence):
             - BULLISH: BOTH_BULLISH (NIFTY > 0 and BANKNIFTY > 0)
             - BEARISH: BOTH_BEARISH (NIFTY < 0 and BANKNIFTY < 0)
          2. Major Contributors (>= 3 NIFTY and >= 3 BANKNIFTY major contributors aligned):
             - BULLISH: n50_major_pos >= 3 and bn_major_pos >= 3
             - BEARISH: n50_major_neg >= 3 and bn_major_neg >= 3
        """
        alignment = str(nbn.get("alignment") or "UNKNOWN").upper()
        n50_pos = int(contrib.get("n50_major_pos") or 0)
        n50_neg = int(contrib.get("n50_major_neg") or 0)
        bn_pos = int(contrib.get("bn_major_pos") or 0)
        bn_neg = int(contrib.get("bn_major_neg") or 0)

        align_ok = self._is_nbn_aligned(direction, nbn)
        if direction == "BULLISH":
            contrib_ok = (n50_pos >= 3) and (bn_pos >= 3)
            contrib_desc = f"N50 +{n50_pos}/6, BN +{bn_pos}/6"
        else:
            contrib_ok = (n50_neg >= 3) and (bn_neg >= 3)
            contrib_desc = f"N50 -{n50_neg}/6, BN -{bn_neg}/6"

        reason = f"NIFTY/BN {alignment} | Major {contrib_desc}"
        return (align_ok and contrib_ok), reason

    def _check_pillar4_option_chain(
        self,
        direction: str,
        pcr: float,
        deep_oc: Dict[str, Any],
        atm: Optional[int] = None,
    ) -> tuple[bool, str]:
        """
        Pillar 4 (Option Chain Buildup & PCR Confirmation):
          - BULLISH: From ATM to 3..5 levels UP (atm .. atm + 5*step), >= 3 strikes confirm
            bullish buildup (Put Writing / Call Buying / Short Covering / Long Unwinding on PE)
            and bullish levels > bearish levels, PLUS PCR >= 1.05.
          - BEARISH: From ATM to 3..5 levels DOWN (atm .. atm - 5*step), >= 3 strikes confirm
            bearish buildup (Call Writing / Put Buying / Short Covering on PE / Long Unwinding on CE)
            and bearish levels > bullish levels, PLUS PCR <= 0.90.
        """
        sym = getattr(self, "symbol", "NIFTY").upper()
        step = 100 if "BANK" in sym else 50
        atm_stk = int(atm or deep_oc.get("atm_strike") or 0)
        strike_map: Dict[int, Dict[str, Any]] = deep_oc.get("strike_buildups") or {}

        bull_ce_tags = ("CALL BUYING", "SHORT COVERING", "LONG BUILDUP")
        bear_ce_tags = ("CALL WRITING", "LONG UNWINDING", "SHORT BUILDUP")
        bull_pe_tags = ("PUT WRITING", "LONG UNWINDING")
        bear_pe_tags = ("PUT BUYING", "SHORT COVERING")

        if direction == "BULLISH":
            target_strikes = [atm_stk + i * step for i in range(0, 6)]
            pcr_ok = pcr >= 1.05
        else:
            target_strikes = [atm_stk - i * step for i in range(0, 6)]
            pcr_ok = 0.0 < pcr <= 0.90

        bull_levels = 0
        bear_levels = 0
        inspected = 0
        for stk in target_strikes:
            info = strike_map.get(stk) or strike_map.get(str(stk))
            if not info:
                continue
            inspected += 1
            ce_b = str(info.get("ce_buildup") or "").upper()
            pe_b = str(info.get("pe_buildup") or "").upper()

            b_score = (1 if ce_b in bull_ce_tags else 0) + (1 if pe_b in bull_pe_tags else 0)
            s_score = (1 if ce_b in bear_ce_tags else 0) + (1 if pe_b in bear_pe_tags else 0)
            if b_score > s_score:
                bull_levels += 1
            elif s_score > b_score:
                bear_levels += 1

        if direction == "BULLISH":
            buildup_ok = (bull_levels >= 3) and (bull_levels > bear_levels)
            zone_label = f"ATM {atm_stk}..+{5*step}"
            buildup_desc = f"Bull {bull_levels}/6 vs Bear {bear_levels}/6 ({zone_label})"
        else:
            buildup_ok = (bear_levels >= 3) and (bear_levels > bull_levels)
            zone_label = f"ATM {atm_stk}..-{5*step}"
            buildup_desc = f"Bear {bear_levels}/6 vs Bull {bull_levels}/6 ({zone_label})"

        reason = f"OC Buildup {buildup_desc} (seen {inspected}) | PCR {pcr:.2f}"
        return (buildup_ok and pcr_ok), reason

    def _get_target_expiry_and_chain(self) -> tuple[str, list[dict]]:
        """Resolves next weekly expiry (skipping current week) and its option chain strikes for ITM trading."""
        target_expiry = ""
        try:
            target_expiry = self.ocs.resolve_next_weekly_expiry(self.symbol)
        except Exception as e:
            logger.debug(f"Next weekly expiry lookup fallback: {e}")

        try:
            exp_data = self.ocs.get_next_expiries_from_nse(self.symbol, count=4)
            chains = exp_data.get("chains", [])
            if chains:
                if target_expiry:
                    for ch in chains:
                        if ch.get("expiry") == target_expiry and ch.get("strikes"):
                            return target_expiry, ch["strikes"]
                next_chain = chains[1] if len(chains) > 1 else chains[0]
                resolved = next_chain.get("expiry", "") or target_expiry
                strikes = next_chain.get("strikes", [])
                if resolved and strikes:
                    return resolved, strikes
        except Exception as e:
            logger.debug(f"Next expiry chain lookup fallback: {e}")

        chain = self.ocs.get_option_chain(self.symbol, expiry=target_expiry or None)
        expiry_dates = chain.get("expiry_dates", [])
        if not target_expiry:
            target_expiry = expiry_dates[1] if len(expiry_dates) > 1 else chain.get("expiry", "")
        return target_expiry, chain.get("strikes", [])

    def _is_daily_loss_cap_hit(self, max_loss: float = 2000.0) -> tuple[bool, float]:
        """Returns (True, today_pnl) if today's realized day-trade P&L breached -max_loss (queries SQLite directly)."""
        today_str = datetime.now(IST).strftime("%Y-%m-%d")
        today_pnl = 0.0
        try:
            db_path = getattr(self.sim, "db_path", PROJECT_ROOT / "data" / "paper_trading" / "simulator_live.db")
            if Path(db_path).exists():
                conn = sqlite3.connect(str(db_path), timeout=3.0)
                try:
                    rows = conn.execute(
                        "SELECT net_pnl FROM sim_trades WHERE exit_time LIKE ? OR entry_time LIKE ?",
                        (f"%{today_str}%", f"%{today_str}%"),
                    ).fetchall()
                    today_pnl = sum(float(r[0] or 0.0) for r in rows)
                    return (today_pnl <= -abs(max_loss)), round(today_pnl, 2)
                finally:
                    conn.close()
        except Exception as e:
            logger.debug(f"Daily loss cap DB query fallback: {e}")

        for tr in getattr(self.sim, "recent_trades", []):
            exit_t = str(getattr(tr, "exit_time", "") or "")
            if today_str in exit_t:
                today_pnl += float(getattr(tr, "net_pnl", 0.0) or 0.0)
        return (today_pnl <= -abs(max_loss)), round(today_pnl, 2)

    def _lookup_contract_details(
        self,
        strike: int,
        opt_type: str,
        strikes: Optional[list[dict]] = None,
    ) -> tuple[float, str]:
        if strikes is None:
            _, strikes = self._get_target_expiry_and_chain()
        for r in strikes:
            if r.get("strike") == strike:
                opt_key = opt_type.lower()
                opt_obj = r.get(opt_key)
                if isinstance(opt_obj, dict):
                    ltp = opt_obj.get("ltp")
                    sec_id = str(opt_obj.get("security_id") or "")
                    if ltp and float(ltp) > 0:
                        return float(ltp), sec_id
                ltp_direct = r.get(f"{opt_key}_ltp")
                if ltp_direct and float(ltp_direct) > 0:
                    return float(ltp_direct), ""

        spot = self.ocs.get_current_spot(self.symbol)
        intrinsic = max(0.0, (spot - strike) if opt_type.upper() == "CE" else (strike - spot))
        time_value = 140.0
        return round(max(40.0, intrinsic + time_value), 2), ""

    def _lookup_premium(self, strike: int, opt_type: str, strikes: Optional[list[dict]] = None) -> float:
        prem, _ = self._lookup_contract_details(strike, opt_type, strikes)
        return prem

    # ── STEP 6 — Instant Execution ────────────────────────────────────────────
    def execute(self, decision: Dict[str, Any], analysis: Dict[str, Any]) -> Dict[str, Any]:
        """STEP 6: Instant execution into Paper Simulator + Telegram."""
        inst = "BANKNIFTY" if "BANK" in self.symbol else "NIFTY 50"
        expiry_label = decision.get("expiry", "Next Expiry")
        moneyness_label = decision.get("moneyness", "ITM")
        sl_points = float(decision.get("sl_points", self.sl))
        tgt_points = float(decision.get("tgt_points", self.tgt))
        rr_label = decision.get("risk_reward", "Dynamic SL (60-pt Target Focus)")
        sl_barrier_lbl = decision.get("sl_barrier_name") or "Dynamic"
        sl_fut_lvl = float(decision.get("sl_futures_level") or 0.0)
        setup_type = decision.get("setup_type", "TREND_CONTINUATION")
        strategy_name = decision.get("strategy_name") or setup_type
        fut_px = float(decision.get("futures_price") or analysis.get("sr", {}).get("futures_price") or decision.get("spot") or 0.0)

        logger.info("=" * 60)
        logger.info(f"⚡ STEP 6 ► INSTANT EXECUTION [{strategy_name}]: {inst} {decision['strike']} {decision['option_type']} ({moneyness_label} | {expiry_label})")
        logger.info(f"   Futures ({self.futures_symbol}): ₹{fut_px:,.2f} | Spot: ₹{decision.get('spot', 0):,.2f}")
        logger.info(f"   Option Premium: ₹{decision['premium']:.2f} | Dynamic SL: -{sl_points} pts ({sl_barrier_lbl} ₹{sl_fut_lvl:,.1f}) | Target: +{tgt_points} pts")
        logger.info("=" * 60)

        res = self.ocs.execute_option_chain_paper_trade(
            symbol=inst,
            strike=decision["strike"],
            option_type=decision["option_type"],
            lots=self.lots,
            premium=decision["premium"],
            sl_points=sl_points,
            target_points=tgt_points,
            trailing_sl=True,
            trail_step=float(getattr(self, "trail_step", 20.0) or 20.0),
            action="BUY",
            expiry=decision.get("expiry"),
            moneyness=moneyness_label,
            entry_futures=fut_px,
            futures_symbol=self.futures_symbol,
            security_id=str(decision.get("security_id") or ""),
            candle_sl_enabled=True,
            trade_source="AUTO",
            rule_name=f"AUTO_{setup_type}",
        )

        trade_id = res.get("trade_id", "N/A")
        qty_val = int(res.get("qty", self.lots * (30 if "BANK" in self.symbol else 65)))
        now_ist_dt = datetime.now(IST)
        now_ist = res.get("timestamp") or now_ist_dt.strftime("%Y-%m-%d %H:%M:%S IST")
        decision["entry_time_ist"] = now_ist

        # Audible execution chime (Windows Beep)
        play_beep_chime("ENTRY")

        # Telegram alert
        if self.tele.is_configured:
            pillars = decision.get("pillars", {})
            msg = (
                f"⚡ <b>[TRADE EXECUTED — {strategy_name}]</b> ⚡\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🎯 <b>{inst} {decision['strike']} {decision['option_type']} ({moneyness_label})</b>\n"
                f"🧭 <b>Strategy:</b> {strategy_name}\n"
                f"📈 Chart: <b>{self.futures_symbol}</b> @ ₹{fut_px:,.2f} | Spot: ₹{decision.get('spot', 0):,.2f}\n"
                f"📅 Expiry: <b>{expiry_label} (Next Weekly Expiry)</b>\n"
                f"💵 Entry: ₹{decision['premium']:.2f} | Lots: {self.lots} ({qty_val} Qty)\n"
                f"🛡 Dynamic SL: ₹{res.get('sl_price',0):.2f} (-{sl_points} pts | {sl_barrier_lbl} ₹{sl_fut_lvl:,.1f})\n"
                f"🕯 5M Candle SL: Active ({'Low of closed 5M candle' if decision['option_type'] == 'CE' else 'High of closed 5M candle'})\n"
                f"🚀 Target: ₹{res.get('target_price',0):.2f} (+{tgt_points} pts Focus)\n"
                f"⚖ <b>Mode:</b> {rr_label} | 🆔 <code>{trade_id}</code>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🏆 <b>5-Pillar Institutional Checklist:</b>\n"
                f"1️⃣ <b>Direction:</b> {pillars.get('Pillar_1_Direction', 'PASS')}\n"
                f"2️⃣ <b>Location:</b> {pillars.get('Pillar_2_Location', 'PASS')}\n"
                f"3️⃣ <b>Trigger &amp; Alignment:</b> {pillars.get('Pillar_3_Trigger', 'PASS')}\n"
                f"4️⃣ <b>Option Chain:</b> {pillars.get('Pillar_4_OptionChain', 'PASS')}\n"
                f"5️⃣ <b>20 EMA Chop Guard:</b> {pillars.get('Pillar_5_VWAP', 'PASS')}\n"
                f"⏰ {now_ist}"
            )
            self.tele.send_message(msg)

        # Save context (in memory + disk) so Exit regenerates the finalized PDF even across restarts
        self._active_trade_context = {
            "trade_id": trade_id,
            "decision": decision,
            "analysis": analysis,
            "exec_res": res,
            "entry_dt": now_ist_dt.isoformat(),
        }
        self._save_trade_context(self._active_trade_context)
        try:
            self._last_entry_bar_ts = int((analysis.get("m5", {}).get("last_candle") or {}).get("time") or 0)
        except Exception:
            pass

        # STEP 7: Generate PDF report + Dual Charts (Futures + Option Strike CE/PE)
        self._generate_report(trade_id, decision, analysis, res)

        return res

    @staticmethod
    def _render_candlestick_png(
        candles: List[Dict[str, Any]],
        out_path: Path,
        title: str,
        entry_price: Optional[float] = None,
        entry_hhmm: Optional[str] = None,
        exit_price: Optional[float] = None,
        exit_hhmm: Optional[str] = None,
        ref_lines: Optional[List[Tuple[float, str, str, str]]] = None,
    ) -> bool:
        """Renders a high-resolution dark-navy candlestick + volume chart PNG."""
        if not candles:
            return False
        try:
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
            import matplotlib.patches as patches

            fig, (ax, ax_vol) = plt.subplots(
                2, 1, figsize=(10.5, 4.6), gridspec_kw={"height_ratios": [3.5, 1]}, sharex=True
            )
            fig.patch.set_facecolor("#0f172a")
            ax.set_facecolor("#0f172a")
            ax_vol.set_facecolor("#0f172a")

            xs = list(range(len(candles)))
            labels = []
            entry_idx = None
            exit_idx = None
            for i, c in enumerate(candles):
                ts_val = int(c.get("time", 0))
                dt_ist = datetime.fromtimestamp(ts_val, tz=IST) if ts_val else datetime.now(IST)
                lbl = c.get("label") or dt_ist.strftime("%H:%M")
                labels.append(lbl)
                o, h, l, cl = float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"])
                vol = float(c.get("volume", 0) or 0)
                col = "#22c55e" if cl >= o else "#ef4444"
                ax.plot([i, i], [l, h], color=col, linewidth=1.2, zorder=2)
                min_body = max(0.25, (max(h - l, 1.0)) * 0.03)
                ax.add_patch(patches.Rectangle((i - 0.32, min(o, cl)), 0.64, max(abs(cl - o), min_body), facecolor=col, edgecolor=col, zorder=3))
                ax_vol.bar(i, vol, width=0.6, color=col, alpha=0.65)
                if entry_hhmm and lbl <= entry_hhmm:
                    entry_idx = i
                if exit_hhmm and lbl <= exit_hhmm:
                    exit_idx = i

            if ref_lines:
                for val, label_txt, line_col, ls in ref_lines:
                    if val and float(val) > 0:
                        ax.axhline(float(val), color=line_col, linestyle=ls, linewidth=1.25, alpha=0.85, zorder=4)
                        ax.text(
                            0.2, float(val), f" {label_txt}: {float(val):,.2f}",
                            color=line_col, fontsize=7.5, fontweight="bold", va="bottom",
                            bbox=dict(boxstyle="round,pad=0.15", facecolor="#0f172a", edgecolor=line_col, alpha=0.85),
                        )

            if entry_price and entry_price > 0:
                ex = entry_idx if entry_idx is not None else max(0, len(candles) - 2)
                ax.axhline(entry_price, color="#38bdf8", linestyle="--", linewidth=1.2, alpha=0.8)
                ax.scatter([ex], [entry_price], color="#38bdf8", s=80, zorder=6, edgecolors="white", linewidths=1.1)
                ax.annotate(
                    f"ENTRY {entry_price:,.2f}\n({entry_hhmm or ''} IST)",
                    xy=(ex, entry_price),
                    xytext=(max(0, ex - 4), entry_price),
                    color="#e0f2fe", fontsize=7.5, fontweight="bold",
                    bbox=dict(boxstyle="round,pad=0.22", facecolor="#0369a1", edgecolor="#38bdf8"),
                    arrowprops=dict(arrowstyle="->", color="#38bdf8", lw=1.2),
                    zorder=7,
                )

            if exit_price and exit_price > 0:
                ex2 = exit_idx if exit_idx is not None else (len(candles) - 1)
                ax.axhline(exit_price, color="#4ade80", linestyle="--", linewidth=1.2, alpha=0.8)
                ax.scatter([ex2], [exit_price], color="#4ade80", s=80, marker="D", zorder=6, edgecolors="white", linewidths=1.1)
                ax.annotate(
                    f"EXIT {exit_price:,.2f}\n({exit_hhmm or ''} IST)",
                    xy=(ex2, exit_price),
                    xytext=(max(0, ex2 - 5), exit_price),
                    color="#dcfce7", fontsize=7.5, fontweight="bold",
                    bbox=dict(boxstyle="round,pad=0.22", facecolor="#15803d", edgecolor="#4ade80"),
                    arrowprops=dict(arrowstyle="->", color="#4ade80", lw=1.2),
                    zorder=7,
                )

            ax.set_title(title, color="#f8fafc", fontsize=10, fontweight="bold")
            ax.grid(True, color="#1e293b", linewidth=0.6)
            ax_vol.grid(True, color="#1e293b", linewidth=0.6)
            ax.tick_params(colors="#94a3b8", labelsize=8)
            ax_vol.tick_params(colors="#94a3b8", labelsize=8)
            step = max(1, len(xs) // 14)
            ax_vol.set_xticks(xs[::step])
            ax_vol.set_xticklabels(labels[::step], rotation=45, ha="right", fontsize=7.5)
            plt.tight_layout()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            plt.savefig(str(out_path), dpi=160, facecolor="#0f172a")
            plt.close(fig)
            return out_path.exists()
        except Exception as e_plot:
            logger.warning(f"Chart render error ({out_path.name}): {e_plot}")
            return False

    # ── STEP 7 — Report Generation ────────────────────────────────────────────
    def _generate_report(
        self,
        trade_id: str,
        decision: Dict,
        analysis: Dict,
        exec_res: Dict,
        exit_res: Optional[Any] = None,
    ):
        """STEP 7: Dual Charts (Futures Chart + Executed CE/PE Strike Chart) + Comprehensive PDF."""
        now = datetime.now(IST)
        entry_ist_str = str(decision.get("entry_time_ist") or exec_res.get("timestamp") or now.strftime("%Y-%m-%d %H:%M:%S IST"))
        date_folder = entry_ist_str[:10] if len(entry_ist_str) >= 10 and entry_ist_str[4] == "-" else now.strftime("%Y-%m-%d")
        entry_hhmm = entry_ist_str[11:16] if len(entry_ist_str) >= 16 else now.strftime("%H:%M")
        date_tag = f"{date_folder.replace('-', '')}_{entry_hhmm.replace(':', '')}"

        strike = int(decision["strike"])
        opt = str(decision["option_type"]).upper()
        inst_short = "BANKNIFTY" if "BANK" in self.symbol else "NIFTY50"
        expiry_str = str(decision.get("expiry", "Next Expiry"))
        sec_id = str(decision.get("security_id") or "")

        charts_dir = get_date_reports_dir(date_folder, "charts")
        fut_chart_path = charts_dir / f"CHART_FUTURES_{self.futures_symbol}_{date_tag}_{trade_id}.png"
        opt_chart_path = charts_dir / f"CHART_OPTION_{inst_short}_{strike}{opt}_{date_tag}_{trade_id}.png"

        bias = analysis.get("bias", {})
        news_d = analysis.get("news", {})
        sr = analysis.get("sr", {})
        m5 = analysis.get("m5", {})
        vp = analysis.get("vol_profile", {})
        contrib = analysis.get("contributors", {})
        nbn = analysis.get("nifty_bn", {})

        fut_entry = float(decision.get("futures_price") or sr.get("futures_price") or decision.get("spot") or 0.0)
        exit_time_ist = str(getattr(exit_res, "exit_time", "") or "") if exit_res else ""
        exit_hhmm = exit_time_ist[11:16] if len(exit_time_ist) >= 16 else None
        exit_prem = float(getattr(exit_res, "exit_premium", 0.0) or 0.0) if exit_res else None
        exit_spot = float(getattr(exit_res, "exit_spot", 0.0) or 0.0) if exit_res else None
        exit_fut = None
        if exit_res and exit_spot:
            exit_fut = round(exit_spot + float(sr.get("basis") or 0.0), 2)

        # 1. Fetch & Render Futures 5M Chart (Today's Session)
        try:
            fut_raw = fetch_candles(self.futures_symbol, "5m", 120) or []
            fut_session = [
                c for c in fut_raw
                if datetime.fromtimestamp(int(c["time"]), tz=IST).strftime("%Y-%m-%d") == date_folder
            ] or fut_raw[-50:]
            if exit_res and fut_session and exit_hhmm:
                matched_exit_bars = [c for c in fut_session if datetime.fromtimestamp(int(c["time"]), tz=IST).strftime("%H:%M") <= exit_hhmm]
                if matched_exit_bars:
                    exit_fut = float(matched_exit_bars[-1]["close"])

            fut_refs = [
                (sr.get("pp"), "Futures PP", "#f59e0b", ":"),
                ((analysis.get("vwap") or {}).get("vwap"), "Session VWAP", "#c084fc", "-."),
                (decision.get("sl_futures_level"), f"Dyn SL ({decision.get('sl_barrier_name', 'Barrier')})", "#ef4444", "--"),
            ]
            if fut_session:
                self._render_candlestick_png(
                    candles=fut_session,
                    out_path=fut_chart_path,
                    title=f"{self.futures_symbol} (Futures 5M Chart) — Entry & Levels ({date_folder})",
                    entry_price=fut_entry,
                    entry_hhmm=entry_hhmm,
                    exit_price=exit_fut,
                    exit_hhmm=exit_hhmm,
                    ref_lines=fut_refs,
                )
        except Exception as e:
            logger.warning(f"Futures chart render skipped for {trade_id}: {e}")

        # 2. Fetch & Render Executed Option Strike (CE or PE) 5M Chart
        sl_p = float(exec_res.get("sl_price") or 0)
        tgt_p = float(exec_res.get("target_price") or 0)
        try:
            opt_raw = self.ocs.fetch_option_intraday_candles(
                self.symbol, strike, opt, expiry=expiry_str, interval="5m", days=2, security_id=sec_id or None
            ) or []
            opt_session = [
                c for c in opt_raw
                if datetime.fromtimestamp(int(c["time"]), tz=IST).strftime("%Y-%m-%d") == date_folder
            ] or opt_raw[-50:]
            opt_refs = [
                (sl_p, "SL", "#ef4444", ":"),
                (tgt_p, "Target", "#22c55e", ":"),
            ]
            if opt_session:
                self._render_candlestick_png(
                    candles=opt_session,
                    out_path=opt_chart_path,
                    title=f"{inst_short} {strike} {opt} ({expiry_str} Option 5M Chart) — {trade_id}",
                    entry_price=float(decision["premium"]),
                    entry_hhmm=entry_hhmm,
                    exit_price=exit_prem,
                    exit_hhmm=exit_hhmm,
                    ref_lines=opt_refs,
                )
        except Exception as e:
            logger.warning(f"Option chart render skipped for {trade_id}: {e}")

        # 3. Generate Comprehensive PDF exclusively in d:/AI_Trading/reports/<YYYY-MM-DD>/trade_reports/
        target_dir = get_date_reports_dir(date_folder, "trade_reports")
        pdf_name = f"TRADE_{inst_short}_{strike}{opt}_{date_tag}_{trade_id}.pdf"
        pdf_path = str(target_dir / pdf_name)
        try:
            from reportlab.lib.pagesizes import A4
            from reportlab.lib import colors
            from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable
            from reportlab.platypus import Image as RLImage
            from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
            from PIL import Image as PILImage

            doc = SimpleDocTemplate(pdf_path, pagesize=A4, leftMargin=32, rightMargin=32, topMargin=28, bottomMargin=28)
            styles = getSampleStyleSheet()
            st_title = ParagraphStyle("T", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=15, leading=19, textColor=colors.HexColor("#0f172a"), spaceAfter=4)
            st_h2 = ParagraphStyle("H2", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=10.5, leading=14, textColor=colors.HexColor("#1e3a8a"), spaceBefore=7, spaceAfter=4)
            st_body = ParagraphStyle("B", parent=styles["Normal"], fontName="Helvetica", fontSize=8.8, leading=12, textColor=colors.HexColor("#1e293b"))
            st_small = ParagraphStyle("SM", parent=styles["Normal"], fontName="Helvetica-Oblique", fontSize=8, leading=11, textColor=colors.HexColor("#475569"))
            els = []

            moneyness_str = decision.get("moneyness", "ITM")
            rr_label = decision.get("risk_reward", "1:3.0")
            setup_type = decision.get("setup_type", "TREND_CONTINUATION")
            strategy_name = str(decision.get("strategy_name") or decision.get("gates", {}).get("Strategy") or setup_type)
            sl_points = float(decision.get("sl_points", self.sl))
            tgt_points = float(decision.get("tgt_points", self.tgt))
            exit_reason_val = (
                getattr(getattr(exit_res, "exit_reason", None), "value", getattr(exit_res, "exit_reason", "CLOSED"))
                if exit_res
                else None
            )
            trade_status = f"CLOSED ({exit_reason_val})" if exit_res else "OPEN (ACTIVE)"

            els.append(Paragraph(f"Trade Execution Report ({self.futures_symbol} -> {strike} {opt} {moneyness_str})", st_title))
            els.append(Paragraph(
                f"Strategy: <b>{strategy_name}</b> | Trade ID: <b>{trade_id}</b> | Setup: <b>{setup_type} ({rr_label} R:R)</b> | "
                f"Expiry: <b>{expiry_str}</b> | Status: <b>{trade_status}</b>",
                st_small,
            ))
            els.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor("#0284c7"), spaceAfter=7))

            # 1. Executive Summary + Strategy Rationale ("Why This Trade Was Chosen")
            from xml.sax.saxutils import escape as _xml_escape
            gates_map = decision.get("gates") or {}
            strat_rationale = str(decision.get("strategy_rationale") or "").strip()
            if not strat_rationale:
                passed_p = [k for k, v in (decision.get("pillars") or {}).items() if not str(v).startswith("SKIP")]
                skipped_p = [k for k, v in (decision.get("pillars") or {}).items() if str(v).startswith("SKIP")]
                if skipped_p:
                    strat_rationale = (
                        f"Chosen under Strategy '{strategy_name}' ({setup_type}) because all mandatory pre-gates and "
                        f"{len(passed_p)} of 5 pillars passed ({', '.join(passed_p)}); skipped: {', '.join(skipped_p)}."
                    )
                else:
                    strat_rationale = (
                        f"Chosen under Strategy '{strategy_name}' ({setup_type}) because all mandatory pre-gates and "
                        f"all {len(passed_p) or 5} of 5 institutional pillars passed."
                    )

            els.append(Paragraph("1. Trade Executive Summary &amp; Futures Chart Confirmation:", st_h2))
            els.append(Paragraph(
                f"<b>Active Strategy:</b> <b>{_xml_escape(strategy_name)}</b> ({_xml_escape(str(setup_type))}) | "
                f"<b>Primary Chart Signal ({self.futures_symbol}):</b> Futures traded at <b>Rs. {fut_entry:,.2f}</b> (Spot: Rs. {float(decision.get('spot') or 0):,.2f}, Basis: {float(sr.get('basis') or 0):+.2f}), "
                f"aligned with 1H <b>{bias.get('timeframes',{}).get('1H',{}).get('bias','NEUTRAL')}</b> trend, Futures Central Pivot (<b>{float(sr.get('pp') or 0):,.2f}</b>), and Pivot Key Level (<b>{_xml_escape(str(decision.get('pivot_key_level') or 'Pivot'))}</b>). "
                f"5M Futures candle confirmed <b>{m5.get('pattern','CANDLE')}</b> with Session VWAP (<b>Rs. {float((analysis.get('vwap') or {}).get('vwap') or 0):,.2f}</b>) and Option Chain PCR <b>{float(sr.get('pcr') or 1.0):.2f}</b>, "
                f"triggering <b>1 Lot ITM {strike} {opt}</b> (Expiry {expiry_str}) at <b>{entry_ist_str}</b>.",
                st_body,
            ))
            els.append(Spacer(1, 4))
            els.append(Paragraph(
                f"<b>Why This Trade Was Chosen ({_xml_escape(strategy_name)}):</b> {_xml_escape(strat_rationale)} "
                f"<b>Break/Retest &amp; Room:</b> {_xml_escape(str(gates_map.get('Break_Retest') or decision.get('pivot_key_level') or '--'))} | "
                f"{_xml_escape(str(gates_map.get('Target_Room') or '--'))} | "
                f"<b>Barriers:</b> Trigger {_xml_escape(str(gates_map.get('Trigger_Barrier') or '--'))} / Dyn SL {_xml_escape(str(gates_map.get('SL_Barrier') or '--'))}.",
                st_body,
            ))
            els.append(Spacer(1, 5))

            # 2. Execution Timing, Prices, Spot & Futures Levels Table
            exit_prem_txt = f"Rs. {exit_prem:.2f} ({exit_reason_val})" if exit_res else "OPEN (Live Tracking)"
            exit_fut_txt = f"Rs. {exit_fut:,.2f}" if exit_fut else "--"
            exit_spot_txt = f"Rs. {exit_spot:,.2f}" if exit_spot else "--"
            if exit_res:
                net_pnl_val = float(getattr(exit_res, "net_pnl", 0.0) or 0.0)
                pnl_pct_val = float(getattr(exit_res, "pnl_pct", 0.0) or 0.0)
                pnl_txt = f"Rs. {net_pnl_val:+,.2f} ({pnl_pct_val:+.1f}%) [{exit_reason_val}]"
            else:
                pnl_txt = "OPEN (Live Tracking)"
            lots_val = int(exec_res.get("lots") or getattr(exit_res, "lots", 0) or self.lots)
            qty_val = int(exec_res.get("qty") or getattr(exit_res, "qty", 0) or (lots_val * 65))
            tbl = [
                ["Strategy Name", strategy_name, "Setup Code / R:R", f"{setup_type} ({rr_label})"],
                ["Option Contract", f"{inst_short} {strike} {opt} ({moneyness_str})", "Futures Chart", f"{self.futures_symbol} (Basis {float(sr.get('basis') or 0):+.2f})"],
                ["Expiry / Qty", f"{expiry_str} | {lots_val} Lot ({qty_val} Qty)", "Moneyness / Delta", f"{moneyness_str} (Delta ~{float(decision.get('delta') or 0.62):.2f})"],
                ["Entry Time (IST)", entry_ist_str, "Exit Time (IST)", exit_time_ist or "OPEN"],
                ["Entry Option Price", f"Rs. {float(decision['premium']):.2f}", "Exit Option Price", exit_prem_txt],
                ["Entry Spot Price", f"Rs. {float(decision.get('spot') or 0):,.2f}", "Exit Spot Price", exit_spot_txt],
                ["Entry Futures Price", f"Rs. {fut_entry:,.2f}", "Exit Futures Price", exit_fut_txt],
                ["Stop Loss / Target", f"Rs. {sl_p:.2f} (-{sl_points:.0f}) / Rs. {tgt_p:.2f} (+{tgt_points:.0f})", "Net P&L / Status", pnl_txt],
                ["Futures Pivots", f"S1: {float(sr.get('s1') or 0):,.1f} | PP: {float(sr.get('pp') or 0):,.1f} | R1: {float(sr.get('r1') or 0):,.1f}", "Key Level & VWAP", f"{decision.get('pivot_key_level') or '--'} | VWAP: {float((analysis.get('vwap') or {}).get('vwap') or 0):,.1f}"],
            ]
            t = Table(tbl, colWidths=[105, 160, 105, 160])
            t.setStyle(TableStyle([
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f1f5f9")),
                ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#f1f5f9")),
                ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("PADDING", (0, 0), (-1, -1), 4),
            ]))
            els.append(t)
            els.append(Spacer(1, 6))

            # 3. Chart 1: Futures Chart
            if fut_chart_path.exists():
                try:
                    img_f = PILImage.open(fut_chart_path)
                    asp_f = img_f.height / max(1, img_f.width)
                    els.append(Paragraph(f"2. Futures Chart ({self.futures_symbol} — Entry, Exit, PP, VWAP &amp; Dyn SL Levels):", st_h2))
                    els.append(RLImage(str(fut_chart_path), width=525, height=min(220, 525 * asp_f)))
                    els.append(Spacer(1, 5))
                except Exception as img_err:
                    logger.warning(f"Futures chart embed skipped for {trade_id}: {img_err}")

            # 4. Chart 2: Executed Option Strike Chart (CE or PE)
            if opt_chart_path.exists():
                try:
                    img_o = PILImage.open(opt_chart_path)
                    asp_o = img_o.height / max(1, img_o.width)
                    els.append(Paragraph(f"3. Executed Option Strike Chart ({inst_short} {strike} {opt} — Entry, SL, Target &amp; Exit):", st_h2))
                    els.append(RLImage(str(opt_chart_path), width=525, height=min(220, 525 * asp_o)))
                    els.append(Spacer(1, 5))
                except Exception as img_err:
                    logger.warning(f"Option chart embed skipped for {trade_id}: {img_err}")

            # 5. Confirmation Matrix (All Factors that Confirmed This Trade)
            st_tbl = ParagraphStyle("TBL", parent=styles["Normal"], fontName="Helvetica", fontSize=7.4, leading=9.5, textColor=colors.HexColor("#1e293b"))
            pillars_map = decision.get("pillars") or {}
            def _p_status(key: str) -> str:
                v = str(pillars_map.get(key) or "PASS")
                return "SKIP" if v.startswith("SKIP") else "PASS"

            def _p_cell(txt: str) -> Paragraph:
                return Paragraph(_xml_escape(str(txt)), st_tbl)

            els.append(Paragraph(f"4. Complete 5-Pillar Confirmation Matrix ({_xml_escape(strategy_name)}):", st_h2))
            vwap_val = float((analysis.get("vwap") or {}).get("vwap") or (decision.get("gates") or {}).get("VWAP") or 0.0)
            det_rows = [
                ["Confirmation Factor", "Observed Value", "Status", "Confirmation Reason"],
                ["Pillar 1: Direction", _p_cell(f"PDH/PDL {(analysis.get('pdh_pdl') or {}).get('bias', bias.get('overall_bias','--'))} | PCR {float(sr.get('pcr') or 0):.2f}"), _p_status("Pillar_1_Direction"), _p_cell(str(pillars_map.get("Pillar_1_Direction") or "Direction confirmed."))],
                ["Pillar 2: Location, 20 EMA & VWAP", _p_cell(f"Fut {fut_entry:,.1f} | EMA20 {float(m5.get('ema20') or 0):,.1f} ({m5.get('ema20_trend','--')}) | VWAP {vwap_val:,.1f}"), _p_status("Pillar_2_Location"), _p_cell(str(pillars_map.get("Pillar_2_Location") or "Location confirmed."))],
                ["Pillar 3: NIFTY/BN & Drivers", _p_cell(f"{nbn.get('alignment','--')} | N50 +{contrib.get('n50_major_pos',0)}/-{contrib.get('n50_major_neg',0)} BN +{contrib.get('bn_major_pos',0)}/-{contrib.get('bn_major_neg',0)}"), _p_status("Pillar_3_Trigger"), _p_cell(str(pillars_map.get("Pillar_3_Trigger") or f"5M {m5.get('pattern','--')} Vol {m5.get('vol_ratio',1.0)}x | RSI {m5.get('rsi','--')}."))],
                ["Pillar 4: Option Chain", _p_cell(f"PCR {float(sr.get('pcr') or 0):.2f} | Wall {sr.get('max_ce_strike',0)} / Floor {sr.get('max_pe_strike',0)}"), _p_status("Pillar_4_OptionChain"), _p_cell(str(pillars_map.get("Pillar_4_OptionChain") or f"Max Pain {sr.get('max_pain',0)}"))],
                ["Pillar 5: 20 EMA Chop Guard", _p_cell(f"EMA20 {float(m5.get('ema20') or 0):,.1f} (d3 {float(m5.get('ema20_d3') or 0):+.2f})"), _p_status("Pillar_5_VWAP"), _p_cell(str(pillars_map.get("Pillar_5_VWAP") or "Anti-parallel 20 EMA chop guard."))],
                ["Contract & Risk Cap", _p_cell(f"1 Lot ITM {strike} {opt} ({expiry_str}) | {rr_label}"), "PASS", _p_cell(f"{strategy_name} | Next weekly expiry + 15-pt trailing SL + Rs. 2,000 cap.")],
            ]
            dt_table = Table(det_rows, colWidths=[105, 160, 45, 220])
            dt_table.setStyle(TableStyle([
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e3a8a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                ("PADDING", (0, 0), (-1, -1), 3.8),
            ]))
            els.append(dt_table)
            els.append(Spacer(1, 6))

            els.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#cbd5e1"), spaceAfter=4))
            els.append(Paragraph(
                f"Generated by <b>Hermes Autonomous Trader v2.0</b> | Futures Engine ({self.futures_symbol}) | Archived in reports/{date_folder}/trade_reports/",
                st_small,
            ))
            doc.build(els)
            logger.info(f"📄 Dual-Chart PDF report saved: {pdf_path}")

            # Send Futures chart to Telegram
            if not exit_res and fut_chart_path.exists() and self.tele.is_configured:
                self.tele.send_photo(
                    str(fut_chart_path),
                    caption=f"📸 <b>[TRADE EXECUTION REPORT — {self.futures_symbol}]</b>\n"
                            f"🎯 <b>{inst_short} {strike} {opt}</b> | ID: <code>{trade_id}</code>\n"
                            f"📈 Futures: ₹{fut_entry:,.2f} | Option Entry: ₹{decision['premium']:.2f}\n"
                            f"🛡 SL: ₹{sl_p:.2f} | 🚀 Tgt: ₹{tgt_p:.2f}\n"
                            f"📄 PDF: <code>{pdf_name}</code>",
                )
        except Exception as e:
            logger.exception(f"PDF generation error for {trade_id}: {e}")
            try:
                from reportlab.lib.pagesizes import A4
                from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
                from reportlab.lib.styles import getSampleStyleSheet
                fb_doc = SimpleDocTemplate(pdf_path, pagesize=A4)
                fb_styles = getSampleStyleSheet()
                fb_doc.build([
                    Paragraph(f"Trade Execution Report - {inst_short} {strike} {opt} ({trade_id})", fb_styles["Heading2"]),
                    Paragraph(f"Strategy: {decision.get('strategy_name') or decision.get('setup_type', 'TREND_CONTINUATION')}", fb_styles["Normal"]),
                    Spacer(1, 8),
                    Paragraph(f"Entry: {entry_ist_str} @ Rs. {float(decision.get('premium') or 0):.2f} | Spot: Rs. {float(decision.get('spot') or 0):,.2f}", fb_styles["Normal"]),
                    Paragraph(f"Exit: {exit_time_ist or 'OPEN'} | Status: {pnl_txt if 'pnl_txt' in locals() else 'RECORDED'}", fb_styles["Normal"]),
                ])
                logger.warning(f"📄 Fallback summary PDF saved after rich-PDF error: {pdf_path}")
            except Exception as fb_err:
                logger.error(f"Fallback PDF generation also failed for {trade_id}: {fb_err}")

    # ── Live Session Loop ─────────────────────────────────────────────────────
    def _acquire_single_instance_lock(self) -> Optional[Path]:
        """Prevents duplicate autonomous trader instances on the same symbol from causing Dhan 429 / Telegram 409 conflicts."""
        lock_path = PROJECT_ROOT / "data" / "paper_trading" / f"autonomous_trader_{self.symbol}.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        cur_pid = os.getpid()
        if lock_path.exists():
            try:
                old_pid = int(lock_path.read_text(encoding="utf-8").strip() or 0)
                if old_pid > 0 and old_pid != cur_pid:
                    alive = False
                    try:
                        os.kill(old_pid, 0)
                        alive = True
                    except OSError:
                        alive = False
                    if alive:
                        logger.warning(
                            f"⚠️ Another autonomous_price_action_trader instance (PID {old_pid}) is already running for {self.symbol}. Exiting duplicate."
                        )
                        return None
            except Exception:
                pass
        lock_path.write_text(str(cur_pid), encoding="utf-8")
        return lock_path

    def run_live(self, scan_interval: int = 15):
        """Full autonomous live session: market open → scan Futures chart → execute → monitor → repeat."""
        lock_path = self._acquire_single_instance_lock()
        if lock_path is None:
            return
        logger.info("🚀" * 20)
        logger.info("  HERMES AUTONOMOUS TRADER v2.0 — LIVE SESSION STARTED")
        logger.info(f"  Futures Chart: {self.futures_symbol} | Option Index: {self.symbol} | SL: {self.sl} pts | Target: {self.tgt} pts (20:40 R:R) | Trail: {self.trail_step} pts")
        rev_tag = "ENABLED" if getattr(self, "enable_reversal", False) else "DISABLED"
        logger.info(f"  Active Mode: DAY TRADE ONLY (1:2 R:R + Dynamic Trail Extension) | Setup B Reversal: {rev_tag} | Swing: DISABLED")
        logger.info("  Strategy: Futures Price Action + Multi-TF S/R + Futures Volume + Option Chain + News")
        logger.info("🚀" * 20)

        last_standby_log = 0.0

        try:
            while True:
                try:
                    now = datetime.now(IST)
                    schedule = get_trading_session_phase(now)

                    # Always sync active position with SQLite across processes
                    self.sim._sync_active_pos_from_db()

                    # Check if position is already active (even after market close, track exit or square-off)
                    if self.sim.active_position is not None:
                        pos = self.sim.active_position
                        live_spot = self.ocs.get_current_spot(self.symbol)
                        fut_5m_candles = fetch_candles(self.futures_symbol, "5m", 30)
                        live_fut_px = float(fut_5m_candles[-1]["close"]) if fut_5m_candles else 0.0
                        res = self.sim.update_active_position_with_spot(
                            pos.symbol,
                            live_spot,
                            futures_price=live_fut_px if live_fut_px > 0 else None,
                            candles_5m=fut_5m_candles or None,
                        )
                        if res is not None or self.sim.active_position is None:
                            logger.info(f"🎯 Position closed ({getattr(res, 'exit_reason', 'EXIT')}) at premium ₹{getattr(res, 'exit_premium', 0):.2f}! Resuming market scan.")
                            if res is not None:
                                ctx = self._active_trade_context or self._load_trade_context()
                                if ctx and ctx.get("trade_id") == getattr(res, "trade_id", None):
                                    self._generate_report(
                                        ctx["trade_id"],
                                        ctx["decision"],
                                        ctx["analysis"],
                                        ctx["exec_res"],
                                        exit_res=res,
                                    )
                                else:
                                    fallback_decision = {
                                        "strike": getattr(res, "strike", 0),
                                        "option_type": getattr(res, "option_type", "CE"),
                                        "expiry": getattr(pos, "expiry", "Next Expiry"),
                                        "security_id": getattr(pos, "security_id", ""),
                                        "spot": getattr(res, "entry_spot", 0.0),
                                        "premium": getattr(res, "entry_premium", 0.0),
                                        "entry_time_ist": getattr(res, "entry_time", ""),
                                        "moneyness": "ITM",
                                        "setup_type": getattr(res, "rule_name", "AUTONOMOUS"),
                                        "sl_points": self.sl,
                                        "tgt_points": self.tgt,
                                    }
                                    fallback_exec = {
                                        "sl_price": getattr(pos, "sl_price", 0.0),
                                        "target_price": getattr(pos, "target_price", 0.0),
                                        "lots": getattr(res, "lots", self.lots),
                                        "qty": getattr(res, "qty", self.lots * 65),
                                    }
                                    self._generate_report(
                                        getattr(res, "trade_id", "EXIT"),
                                        fallback_decision,
                                        {},
                                        fallback_exec,
                                        exit_res=res,
                                    )
                            self._active_trade_context = None
                            self._save_trade_context(None)
                            pnl = getattr(res, 'net_pnl', 1.0)
                            play_beep_chime("EXIT_WIN" if pnl >= 0 else "EXIT_LOSS")
                            time.sleep(scan_interval)
                            continue

                        c_sl = float(getattr(pos, "candle_sl_level", 0.0) or 0.0)
                        c_sl_src = getattr(pos, "candle_sl_source", "") or ("5M_LOW" if pos.option_type == "CE" else "5M_HIGH")
                        c_sl_txt = f" | Candle SL ({c_sl_src}): ₹{c_sl:,.2f}" if c_sl > 0 else " | Candle SL: awaiting 5M close"
                        logger.info(
                            f"📊 Active: {pos.symbol} {pos.strike} {pos.option_type} | "
                            f"Entry: ₹{pos.entry_premium:.2f} | Current: ₹{pos.current_premium:.2f} | "
                            f"MTM: ₹{pos.mtm_pnl:+.2f} | Trailing SL: ₹{pos.sl_price:.2f}{c_sl_txt}"
                        )
                        time.sleep(scan_interval)
                        continue

                    # ── Market Hours & Schedule Gate ──────────────────────────────
                    # If market is NOT open for active monitoring (e.g. before 09:00 AM, weekend, holiday, after 15:30 PM):
                    if not schedule["is_monitoring_active"]:
                        if time.time() - last_standby_log >= 30.0:
                            logger.info(f"⏳ [STANDBY] {schedule['message']} (Current: {schedule['ist_time']} IST)")
                            last_standby_log = time.time()
                        time.sleep(min(scan_interval, 15))
                        continue

                    # If in pre-market window (09:00 AM to 09:15 AM IST):
                    if schedule["phase"] == "PRE_MARKET_MONITORING":
                        if time.time() - last_standby_log >= 60.0:
                            logger.info("📡 [PRE-MARKET 09:00–09:15] Monitoring pre-market order flow and S/R levels. Regular confluence orders unlock at 09:15 AM IST.")
                            last_standby_log = time.time()
                        time.sleep(min(scan_interval, 15))
                        continue

                    # ── Regular Live Trading Session (09:15 to 15:30 IST) ────────
                    cap_hit, today_pnl = self._is_daily_loss_cap_hit(2000.0)
                    if cap_hit:
                        if time.time() - last_standby_log >= 60.0:
                            logger.warning(f"🛑 [DAILY LOSS CAP HIT] Realized P&L ₹{today_pnl:+,.2f} <= -₹2,000. Day trading halted for today.")
                            last_standby_log = time.time()
                        time.sleep(scan_interval)
                        continue

                    # No position → Run full Futures + Option Chain analysis
                    analysis = self.run_full_analysis()
                    cur_bar_ts = int((analysis.get("m5", {}).get("last_candle") or {}).get("time") or 0)

                    # Decision
                    logger.info("━" * 60)
                    logger.info("STEP 5+6 ► DECISION ENGINE")
                    decision = self.decide_trade(analysis)

                    if decision:
                        if cur_bar_ts and cur_bar_ts == self._last_entry_bar_ts:
                            logger.info(f"⏳ Same 5M Futures candle ({cur_bar_ts}) already traded; awaiting next bar.")
                        else:
                            logger.info(f"✅ TRADE SIGNAL: {decision['direction']} → {self.chart_symbol} {decision['strike']} {decision['option_type']}")
                            for gname, gval in decision["gates"].items():
                                logger.info(f"   ✓ {gname}: {gval}")
                            self.execute(decision, analysis)
                    else:
                        logger.info("⏳ No confluence. Neither 5 piller nor any4 piller aligned. Waiting...")
                        logger.info("━" * 60)

                    time.sleep(scan_interval)
                except KeyboardInterrupt:
                    raise
                except Exception as loop_err:
                    logger.exception(f"⚠ Scan loop recovered from error: {loop_err}")
                    time.sleep(min(scan_interval, 15))

        except KeyboardInterrupt:
            logger.info("\n🛑 Live session stopped by user. Positions preserved in simulator.")
        finally:
            try:
                if lock_path.exists() and lock_path.read_text(encoding="utf-8").strip() == str(os.getpid()):
                    lock_path.unlink()
            except Exception:
                pass


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  PRE-MARKET BRIEFING
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def print_premarket(symbol: str = "NIFTY"):
    chart_sym = "BANKNIFTY_FUT" if "BANK" in symbol.upper() else "NIFTY_FUT"
    bias = multi_tf_bias(chart_sym)
    news = news_sentiment()
    sr = compute_sr_matrix(symbol, chart_sym)
    p = sr

    print("\n" + "=" * 70)
    print(f"  HERMES v2.0 — PRE-MARKET BRIEFING: {symbol.upper()}")
    print(f"  {datetime.now(IST).strftime('%Y-%m-%d %H:%M:%S IST')}")
    print("=" * 70)

    print("\n── STEP 1: MULTI-TIMEFRAME BIAS ──")
    for tf, d in bias["timeframes"].items():
        print(f"   {tf:8s} │ {d['bias']:15s} │ EMA9={d['ema9']}  EMA20={d['ema20']}  Candle={d['candle_type']}")
    print(f"   {'VERDICT':8s} │ {bias['overall_bias']}")

    print("\n── STEP 2: NEWS SENTIMENT ──")
    print(f"   {news['sentiment']} │ Bull={news['bullish_count']}  Bear={news['bearish_count']}  AvgScore={news['avg_impact_score']}")
    for hl in news["top_headlines"][:3]:
        print(f"   📰 {hl}")

    print("\n── STEP 3: SUPPORT & RESISTANCE ──")
    print(f"   R2={p['r2']}  R1={p['r1']}  PP={p['pp']}  S1={p['s1']}  S2={p['s2']}")
    print(f"   PDH={p['pdh']}  PDL={p['pdl']}  Spot={p['spot']}")
    print(f"   Call OI Wall: {p['max_ce_strike']} ({p['max_ce_oi']:,})")
    print(f"   Put OI Floor: {p['max_pe_strike']} ({p['max_pe_oi']:,})")
    print(f"   PCR: {p['pcr']}  MaxPain: {p['max_pain']}  Sentiment: {p['sentiment']}")

    print("\n── EXECUTION RULES ──")
    print(f"   CE BUY: TF Bias BULLISH + News not BEARISH + Above PP/S1 + EMA9>EMA20 + RSI 45-80 + PCR>=1.10")
    print(f"   PE BUY: TF Bias BEARISH + News not BULLISH + Below PP/R1 + EMA9<EMA20 + RSI 20-55 + PCR<=0.90")
    print(f"   Risk: SL=20 pts | Target=60 pts | R:R=1:3 | Instant Execution | Telegram Alert")
    print("=" * 70 + "\n")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  MAIN
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Hermes v2.0 — Autonomous Price Action + S/R + Volume Trader")
    parser.add_argument("--symbol", default="NIFTY", help="NIFTY or BANKNIFTY")
    parser.add_argument("--sl", type=float, default=20.0, help="Stop loss points")
    parser.add_argument("--target", type=float, default=40.0, help="Target points")
    parser.add_argument("--trail", type=float, default=20.0, help="Trailing SL step points")
    parser.add_argument("--lots", type=int, default=1, help="Contract lots")
    parser.add_argument("--mode", choices=["premarket", "live", "scan-once"], default="live")
    parser.add_argument("--loop", action="store_true", help="Alias for --mode live")
    parser.add_argument("--interval", type=int, default=15, help="Scan interval seconds")
    args = parser.parse_args()

    if args.loop:
        args.mode = "live"

    if args.mode == "premarket":
        print_premarket(args.symbol)
    elif args.mode == "scan-once":
        print_premarket(args.symbol)
        trader = HermesTraderV2(symbol=args.symbol, sl=args.sl, tgt=args.target, lots=args.lots, trail_step=args.trail)
        analysis = trader.run_full_analysis()
        decision = trader.decide_trade(analysis)
        if decision:
            print(f"\n✅ SIGNAL: {decision['direction']} → {trader.chart_symbol} {decision['strike']} {decision['option_type']}")
            print(json.dumps(decision["gates"], indent=2))
        else:
            print("\n⏳ No trade signal — gates not aligned.")
    elif args.mode == "live":
        trader = HermesTraderV2(symbol=args.symbol, sl=args.sl, tgt=args.target, lots=args.lots, trail_step=args.trail)
        trader.run_live(scan_interval=args.interval)
