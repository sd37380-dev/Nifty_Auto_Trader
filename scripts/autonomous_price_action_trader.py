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


def assess_tf_bias(candles: List[Dict]) -> Dict[str, Any]:
    """
    Assess bias on a single timeframe using EMA 9/20 position and last candle structure.
    Returns: { bias: BULLISH|BEARISH|NEUTRAL, ema9, ema20, last_close, candle_type }
    """
    if len(candles) < 5:
        return {"bias": "NEUTRAL", "ema9": 0, "ema20": 0, "last_close": 0, "candle_type": "unknown"}

    closes = [c["close"] for c in candles]
    ema9 = ema(closes, 9)
    ema20 = ema(closes, 20)
    last = candles[-1]
    body = last["close"] - last["open"]
    spread = last["high"] - last["low"]
    candle_type = "BULLISH" if body > 0 else "BEARISH" if body < 0 else "DOJI"

    e9 = ema9[-1]
    e20 = ema20[-1]
    close = closes[-1]

    # Bias logic: EMA 9 above EMA 20 + price above EMA 9 → BULLISH
    if e9 > e20 and close > e9:
        bias = "BULLISH"
    elif e9 < e20 and close < e9:
        bias = "BEARISH"
    else:
        bias = "NEUTRAL"

    return {
        "bias": bias,
        "ema9": round(e9, 2),
        "ema20": round(e20, 2),
        "last_close": round(close, 2),
        "candle_type": candle_type,
    }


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
        pp = round((piv_h + piv_l + piv_c) / 3, 2)
        bc = round((piv_h + piv_l) / 2, 2)
        tc = round((pp - bc) + pp, 2)
        r1 = round(2 * pp - piv_l, 2)
        r2 = round(pp + (piv_h - piv_l), 2)
        s1 = round(2 * pp - piv_h, 2)
        s2 = round(pp - (piv_h - piv_l), 2)
    else:
        pp = bc = tc = r1 = r2 = s1 = s2 = 0.0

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
    for s in chain.get("strikes", []):
        stk = s.get("strike", 0)
        ce_oi = s.get("ce", {}).get("oi", 0)
        pe_oi = s.get("pe", {}).get("oi", 0)
        if ce_oi > max_ce_oi:
            max_ce_oi = ce_oi
            max_ce_strike = stk
        if pe_oi > max_pe_oi:
            max_pe_oi = pe_oi
            max_pe_strike = stk

    return {
        "spot": round(spot, 2),
        "futures_price": round(futures_price, 2),
        "futures_symbol": fut_sym,
        "basis": basis,
        "open": open_p, "high": high, "low": low, "close": close or futures_price,
        "pdh": pdh, "pdl": pdl,
        "pp": pp, "tc": tc, "bc": bc, "r1": r1, "r2": r2, "s1": s1, "s2": s2,
        "max_ce_strike": max_ce_strike, "max_ce_oi": max_ce_oi,
        "max_pe_strike": max_pe_strike, "max_pe_oi": max_pe_oi,
        "pcr": chain.get("pcr", 1.0),
        "max_pain": chain.get("max_pain", 0),
        "sentiment": chain.get("sentiment", ""),
    }


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  STEP 4 — 5-MIN CANDLE EXECUTION ANALYSIS (PA + EMA + RSI + VOLUME)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def analyze_5m_candles(symbol: str) -> Dict[str, Any]:
    """
    STEP 4: 5-minute chart technical analysis.
    Returns EMA 9/20 state, RSI(14), volume ratio, candle pattern.
    """
    candles = fetch_candles(symbol, "5m", 50)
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
        }
    except Exception as e:
        logger.debug("Contributors service error: %s", e)
        return {
            "advances": 0, "declines": 0, "n50_pts": 0.0, "bn_pts": 0.0,
            "sentiment": "UNKNOWN", "top_gainers": [], "top_draggers": [],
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
    
    for s in chain.get("strikes", []):
        if s.get("strike") == atm:
            ce = s.get("ce", {}) if isinstance(s.get("ce"), dict) else {}
            pe = s.get("pe", {}) if isinstance(s.get("pe"), dict) else {}
            atm_ce_oi = ce.get("oi", 0)
            atm_pe_oi = pe.get("oi", 0)
            atm_ce_vol = ce.get("volume", 0)
            atm_pe_vol = pe.get("volume", 0)
            atm_ce_buildup = ce.get("buildup") or ce.get("builtup", "--")
            atm_pe_buildup = pe.get("buildup") or pe.get("builtup", "--")
            break
            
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
        "next_expiries": next_exp_pcrs,
    }


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  STEP 5+6 — DECISION ENGINE + INSTANT EXECUTION
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class HermesTraderV2:
    """Full autonomous trading engine combining all 7 steps."""

    def __init__(self, symbol: str = "NIFTY", sl: float = 20.0, tgt: float = 60.0, lots: int = 1):
        self.symbol = symbol.upper()
        self.futures_symbol = "BANKNIFTY_FUT" if "BANK" in self.symbol else "NIFTY_FUT"
        self.chart_symbol = self.futures_symbol  # Trade exclusively on Futures Chart
        self.sl = sl
        self.tgt = tgt
        self.lots = lots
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
            logger.info(f"   EMA9: {m5['ema9']} | EMA20: {m5['ema20']} | Cross: {m5['ema_cross']}")
            logger.info(f"   RSI(14): {m5['rsi']} | Futures Volume Ratio: {m5['vol_ratio']}x of 20-SMA")
            logger.info(f"   Candle Pattern: {m5['pattern']} | Body%: {m5['body_pct']}%")
        else:
            logger.info(f"   ⚠ {m5.get('reason', 'No data')}")

        logger.info("━" * 60)
        logger.info("STEP 5 ► Option Chain Derivatives Confirmation")
        logger.info(f"   PCR: {sr['pcr']} | Sentiment: {sr['sentiment']}")

        # Step 6: Futures Volume Profile (POC, VAH, VAL)
        logger.info("━" * 60)
        logger.info(f"STEP 6 ► Futures Volume Profile ({self.chart_symbol}: POC, VAH, VAL)")
        m5_candles = fetch_candles(self.chart_symbol, "5m", 75)
        vp = compute_volume_profile(m5_candles)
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
            "news": news,
            "sr": sr,
            "m5": m5,
            "vol_profile": vp,
            "nifty_bn": nbn,
            "contributors": contrib,
            "chain_deep": deep_oc,
        }

    # ── Decision Logic (3-Pillar Institutional Architecture) ─────────────────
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

        # ══════════════════════════════════════════════════════════════════════
        # 👑 STRATEGY SETUP 1: WALL REVERSAL (FADE THE WALL — 1:7.0 RATIO)
        # ══════════════════════════════════════════════════════════════════════
        call_wall = sr.get("max_ce_strike", 0)
        put_floor = sr.get("max_pe_strike", 0)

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
        # 🚀 STRATEGY SETUP 2: TREND CONTINUATION ON FUTURES CHART (1:3.0 RATIO)
        # ══════════════════════════════════════════════════════════════════════
        # PILLAR 1: Direction (1H/15M Futures Trend + Option Chain PCR + Heavyweights + Sister Index)
        pillar1_bull, p1_bull_reason = self._check_pillar1_direction(
            "BULLISH", h1_bias, m15_bias, pcr, news, contrib, nbn
        )

        # PILLAR 2: Location (Option 1: 1 Value Line [POC] + Wall Clearance)
        pillar2_bull, p2_bull_reason = self._check_pillar2_location(
            "BULLISH", fut_px, spot, poc, call_wall, put_floor
        )

        # PILLAR 3: Trigger & Risk (5M Futures Volume Candle + 1 Lot ITM Next Expiry)
        p3_candle_bull = (
            m5["ema_cross"] in ("BULLISH_CROSS", "ABOVE")
            and (45 <= m5["rsi"] <= 80)
            and m5["pattern"] in ("STRONG_BULL_CANDLE", "BULLISH_PIN_BAR", "BULLISH_ENGULFING", "NEUTRAL", "DOJI")
        )
        p3_vol_bull = m5.get("vol_ratio", 1.0) >= 1.0
        pillar3_bull = p3_candle_bull and p3_vol_bull

        if pillar1_bull and pillar2_bull and pillar3_bull:
            itm_strike = atm - step  # 1-strike ITM for CE (Strike < Spot)
            next_expiry, strikes = self._get_target_expiry_and_chain()
            premium, sec_id = self._lookup_contract_details(itm_strike, "CE", strikes)
            delta = compute_option_delta(spot, itm_strike, "CE", dte_days=10.0)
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
                "setup_type": "TREND_CONTINUATION",
                "risk_reward": "1:3.0",
                "sl_points": self.sl,
                "tgt_points": self.tgt,
                "pillars": {
                    "Pillar_1_Direction": f"PASS ({p1_bull_reason})",
                    "Pillar_2_Location": f"PASS ({p2_bull_reason})",
                    "Pillar_3_Trigger": f"PASS (5M Futures {m5['pattern']} | Vol {m5['vol_ratio']}x | 1 Lot ITM {itm_strike} CE | Expiry {next_expiry})",
                },
                "gates": {
                    "Strategy": "TREND CONTINUATION (FUTURES CHART)",
                    "Pillar 1 - Direction": p1_bull_reason,
                    "Pillar 2 - Location": p2_bull_reason,
                    "Pillar 3 - Trigger": f"5M Futures {m5['pattern']} (Vol: {m5['vol_ratio']}x) -> 1 Lot ITM {itm_strike} CE ({next_expiry})",
                    "TF_Bias": bias, "H1_Bias": h1_bias, "News": news, "SR": f"Call Wall {call_wall} clear",
                    "5m": m5["pattern"], "EMA": m5["ema_cross"], "RSI": m5["rsi"], "VolRatio": m5["vol_ratio"],
                    "PCR": pcr, "POC_Loc": "Above/At Futures POC", "NIFTY_BN": nbn.get("alignment"),
                    "Contributors": f"{contrib.get('advances')}G/{contrib.get('declines')}R",
                    "Delta": delta,
                    "Contract": f"ITM ({itm_strike} CE)",
                    "Expiry": f"Next Expiry ({next_expiry})",
                },
            }

        # ══════════════════════════════════════════════════════════════════════
        # 🔴 BEARISH SETUP ON FUTURES CHART (PUT / PE — 1:3.0 RATIO)
        # ══════════════════════════════════════════════════════════════════════
        # PILLAR 1: Direction (1H/15M Futures Trend + Option Chain PCR + Heavyweights + Sister Index)
        pillar1_bear, p1_bear_reason = self._check_pillar1_direction(
            "BEARISH", h1_bias, m15_bias, pcr, news, contrib, nbn
        )

        # PILLAR 2: Location (Option 1: 1 Value Line [POC] + Wall Clearance)
        pillar2_bear, p2_bear_reason = self._check_pillar2_location(
            "BEARISH", fut_px, spot, poc, call_wall, put_floor
        )

        # PILLAR 3: Trigger & Risk (5M Futures Volume Candle + 1 Lot ITM Next Expiry)
        p3_candle_bear = (
            m5["ema_cross"] in ("BEARISH_CROSS", "BELOW")
            and (20 <= m5["rsi"] <= 55)
            and m5["pattern"] in ("STRONG_BEAR_CANDLE", "BEARISH_PIN_BAR", "BEARISH_ENGULFING", "NEUTRAL", "DOJI")
        )
        p3_vol_bear = m5.get("vol_ratio", 1.0) >= 1.0
        pillar3_bear = p3_candle_bear and p3_vol_bear

        if pillar1_bear and pillar2_bear and pillar3_bear:
            itm_strike = atm + step  # 1-strike ITM for PE (Strike > Spot)
            next_expiry, strikes = self._get_target_expiry_and_chain()
            premium, sec_id = self._lookup_contract_details(itm_strike, "PE", strikes)
            delta = compute_option_delta(spot, itm_strike, "PE", dte_days=10.0)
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
                "setup_type": "TREND_CONTINUATION",
                "risk_reward": "1:3.0",
                "sl_points": self.sl,
                "tgt_points": self.tgt,
                "pillars": {
                    "Pillar_1_Direction": f"PASS ({p1_bear_reason})",
                    "Pillar_2_Location": f"PASS ({p2_bear_reason})",
                    "Pillar_3_Trigger": f"PASS (5M Futures {m5['pattern']} | Vol {m5['vol_ratio']}x | 1 Lot ITM {itm_strike} PE | Expiry {next_expiry})",
                },
                "gates": {
                    "Strategy": "TREND CONTINUATION (FUTURES CHART)",
                    "Pillar 1 - Direction": p1_bear_reason,
                    "Pillar 2 - Location": p2_bear_reason,
                    "Pillar 3 - Trigger": f"5M Futures {m5['pattern']} (Vol: {m5['vol_ratio']}x) -> 1 Lot ITM {itm_strike} PE ({next_expiry})",
                    "TF_Bias": bias, "H1_Bias": h1_bias, "News": news, "SR": f"Put Floor {put_floor} clear",
                    "5m": m5["pattern"], "EMA": m5["ema_cross"], "RSI": m5["rsi"], "VolRatio": m5["vol_ratio"],
                    "PCR": pcr, "POC_Loc": "Below/At Futures POC", "NIFTY_BN": nbn.get("alignment"),
                    "Contributors": f"{contrib.get('advances')}G/{contrib.get('declines')}R",
                    "Delta": delta,
                    "Contract": f"ITM ({itm_strike} PE)",
                    "Expiry": f"Next Expiry ({next_expiry})",
                },
            }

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
    ) -> tuple[bool, str]:
        """Simplified Pillar 1: 1H/15M Futures trend + PCR/News + Breadth + Sister Index."""
        adv = int(contrib.get("advances", 0) or 0)
        dec = int(contrib.get("declines", 0) or 0)
        n50_pts = float(contrib.get("n50_pts", 0.0) or 0.0)
        alignment = str(nbn.get("alignment", "UNKNOWN"))

        if direction == "BULLISH":
            trend_ok = h1_bias != "BEARISH" and m15_bias != "BEARISH" and ("BULLISH" in (h1_bias, m15_bias))
            oc_ok = (pcr >= 1.05) and (news != "BEARISH")
            breadth_ok = (n50_pts >= 0.0) if (adv == 0 and dec == 0) else ((adv > dec) or (n50_pts > 0.0))
            sister_ok = alignment != "BOTH_BEARISH"
        else:
            trend_ok = h1_bias != "BULLISH" and m15_bias != "BULLISH" and ("BEARISH" in (h1_bias, m15_bias))
            oc_ok = (pcr <= 0.90) and (news != "BULLISH")
            breadth_ok = (n50_pts <= 0.0) if (adv == 0 and dec == 0) else ((dec > adv) or (n50_pts < 0.0))
            sister_ok = alignment != "BOTH_BULLISH"

        reason = f"Futures 1H {h1_bias}/15M {m15_bias} | PCR {pcr:.2f} | Breadth {adv}G/{dec}R | Sister {alignment}"
        return (trend_ok and oc_ok and breadth_ok and sister_ok), reason

    def _check_pillar2_location(
        self,
        direction: str,
        fut_px: float,
        spot: float,
        poc: float,
        call_wall: float,
        put_floor: float,
    ) -> tuple[bool, str]:
        """Option 1 Pillar 2: Single value line (Futures POC) + OI Wall clearance."""
        sym = getattr(self, "symbol", "NIFTY").upper()
        wall_clearance = 75.0 if "BANK" in sym else 25.0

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
        rr_label = decision.get("risk_reward", "1:3.0")
        setup_type = decision.get("setup_type", "TREND_CONTINUATION")
        fut_px = float(decision.get("futures_price") or analysis.get("sr", {}).get("futures_price") or decision.get("spot") or 0.0)

        logger.info("=" * 60)
        logger.info(f"⚡ STEP 6 ► INSTANT EXECUTION [{setup_type}]: {inst} {decision['strike']} {decision['option_type']} ({moneyness_label} | {expiry_label})")
        logger.info(f"   Futures ({self.futures_symbol}): ₹{fut_px:,.2f} | Spot: ₹{decision.get('spot', 0):,.2f}")
        logger.info(f"   Option Premium: ₹{decision['premium']:.2f} | SL: -{sl_points} pts | Target: +{tgt_points} pts | R:R: {rr_label}")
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
            trail_step=15.0,
            action="BUY",
            expiry=decision.get("expiry"),
            moneyness=moneyness_label,
            entry_futures=fut_px,
            futures_symbol=self.futures_symbol,
            security_id=str(decision.get("security_id") or ""),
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
                f"⚡ <b>[TRADE EXECUTED — {setup_type}]</b> ⚡\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🎯 <b>{inst} {decision['strike']} {decision['option_type']} ({moneyness_label})</b>\n"
                f"📈 Chart: <b>{self.futures_symbol}</b> @ ₹{fut_px:,.2f} | Spot: ₹{decision.get('spot', 0):,.2f}\n"
                f"📅 Expiry: <b>{expiry_label} (Next Weekly Expiry)</b>\n"
                f"💵 Entry: ₹{decision['premium']:.2f} | Lots: {self.lots} ({qty_val} Qty)\n"
                f"🛡 SL: ₹{res.get('sl_price',0):.2f} (-{sl_points} pts)\n"
                f"🚀 Target: ₹{res.get('target_price',0):.2f} (+{tgt_points} pts)\n"
                f"⚖ <b>Risk:Reward = {rr_label}</b> | 🆔 <code>{trade_id}</code>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🏆 <b>3-Pillar Institutional Checklist:</b>\n"
                f"1️⃣ <b>Direction:</b> {pillars.get('Pillar_1_Direction', 'PASS')}\n"
                f"2️⃣ <b>Location:</b> {pillars.get('Pillar_2_Location', 'PASS')}\n"
                f"3️⃣ <b>Trigger:</b> {pillars.get('Pillar_3_Trigger', 'PASS')}\n"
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
        fut_raw = fetch_candles(self.futures_symbol, "5m", 120)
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
            (decision.get("poc") or vp.get("poc"), "Futures POC", "#c084fc", "-."),
        ]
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

        # 2. Fetch & Render Executed Option Strike (CE or PE) 5M Chart
        opt_raw = self.ocs.fetch_option_intraday_candles(
            self.symbol, strike, opt, expiry=expiry_str, interval="5m", days=2, security_id=sec_id or None
        )
        opt_session = [
            c for c in opt_raw
            if datetime.fromtimestamp(int(c["time"]), tz=IST).strftime("%Y-%m-%d") == date_folder
        ] or opt_raw[-50:]
        sl_p = float(exec_res.get("sl_price", 0))
        tgt_p = float(exec_res.get("target_price", 0))
        opt_refs = [
            (sl_p, "SL", "#ef4444", ":"),
            (tgt_p, "Target", "#22c55e", ":"),
        ]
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
            sl_points = float(decision.get("sl_points", self.sl))
            tgt_points = float(decision.get("tgt_points", self.tgt))
            trade_status = f"CLOSED ({exit_res.exit_reason.value})" if exit_res else "OPEN (ACTIVE)"

            els.append(Paragraph(f"Trade Execution Report ({self.futures_symbol} -> {strike} {opt} {moneyness_str})", st_title))
            els.append(Paragraph(
                f"Trade ID: <b>{trade_id}</b> | Setup: <b>{setup_type} ({rr_label} R:R)</b> | "
                f"Expiry: <b>{expiry_str}</b> | Status: <b>{trade_status}</b>",
                st_small,
            ))
            els.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor("#0284c7"), spaceAfter=7))

            # 1. Executive Summary
            els.append(Paragraph("1. Trade Executive Summary &amp; Futures Chart Confirmation:", st_h2))
            els.append(Paragraph(
                f"<b>Primary Chart Signal ({self.futures_symbol}):</b> Futures traded at <b>Rs. {fut_entry:,.2f}</b> (Spot: Rs. {decision.get('spot', 0):,.2f}, Basis: {sr.get('basis', 0):+.2f}), "
                f"aligned with 1H <b>{bias.get('timeframes',{}).get('1H',{}).get('bias','NEUTRAL')}</b> trend, Futures Central Pivot (<b>{sr.get('pp', 0):,.2f}</b>), and Futures POC (<b>{decision.get('poc', 0):,.2f}</b>). "
                f"5M Futures candle confirmed <b>{m5.get('pattern','CANDLE')}</b> with <b>{m5.get('vol_ratio', 1.0)}x</b> volume ratio and Option Chain PCR <b>{sr.get('pcr', 1.0):.2f}</b>, "
                f"triggering <b>1 Lot ITM {strike} {opt}</b> (Expiry {expiry_str}) at <b>{entry_ist_str}</b>.",
                st_body,
            ))
            els.append(Spacer(1, 5))

            # 2. Execution Timing, Prices, Spot & Futures Levels Table
            exit_prem_txt = f"Rs. {exit_prem:.2f} ({exit_res.exit_reason.value})" if exit_res else "OPEN (Live Tracking)"
            exit_fut_txt = f"Rs. {exit_fut:,.2f}" if exit_fut else "--"
            exit_spot_txt = f"Rs. {exit_spot:,.2f}" if exit_spot else "--"
            tbl = [
                ["Option Contract", f"{inst_short} {strike} {opt} ({moneyness_str})", "Futures Chart", f"{self.futures_symbol} (Basis {sr.get('basis',0):+.2f})"],
                ["Expiry / Qty", f"{expiry_str} | {self.lots} Lot ({self.lots*65} Qty)", "Moneyness / Delta", f"{moneyness_str} (Delta ~{decision.get('delta', 0.62):.2f})"],
                ["Entry Time (IST)", entry_ist_str, "Exit Time (IST)", exit_time_ist or "OPEN"],
                ["Entry Option Price", f"Rs. {decision['premium']:.2f}", "Exit Option Price", exit_prem_txt],
                ["Entry Spot Price", f"Rs. {decision.get('spot', 0):,.2f}", "Exit Spot Price", exit_spot_txt],
                ["Entry Futures Price", f"Rs. {fut_entry:,.2f}", "Exit Futures Price", exit_fut_txt],
                ["Stop Loss / Target", f"Rs. {sl_p:.2f} (-{sl_points:.0f}) / Rs. {tgt_p:.2f} (+{tgt_points:.0f})", "Net P&L / Status", pnl_txt],
                ["Futures Pivots", f"S1: {sr.get('s1',0):,.1f} | PP: {sr.get('pp',0):,.1f} | R1: {sr.get('r1',0):,.1f}", "Futures VP (POC/VA)", f"POC: {decision.get('poc',0):,.1f} | {vp.get('val',0):,.1f}-{vp.get('vah',0):,.1f}"],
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
                img_f = PILImage.open(fut_chart_path)
                asp_f = img_f.height / img_f.width
                els.append(Paragraph(f"2. Futures Chart ({self.futures_symbol} — Entry, Exit, PP &amp; POC Levels):", st_h2))
                els.append(RLImage(str(fut_chart_path), width=525, height=min(220, 525 * asp_f)))
                els.append(Spacer(1, 5))

            # 4. Chart 2: Executed Option Strike Chart (CE or PE)
            if opt_chart_path.exists():
                img_o = PILImage.open(opt_chart_path)
                asp_o = img_o.height / img_o.width
                els.append(Paragraph(f"3. Executed Option Strike Chart ({inst_short} {strike} {opt} — Entry, SL, Target &amp; Exit):", st_h2))
                els.append(RLImage(str(opt_chart_path), width=525, height=min(220, 525 * asp_o)))
                els.append(Spacer(1, 5))

            # 5. Confirmation Matrix (All Factors that Confirmed This Trade)
            els.append(Paragraph("4. Complete Trade Confirmation Matrix (3-Pillar Institutional Checklist):", st_h2))
            det_rows = [
                ["Confirmation Factor", "Observed Value", "Status", "Confirmation Reason"],
                ["1H / 15M Futures Trend", f"1H: {bias.get('timeframes',{}).get('1H',{}).get('bias','--')} | 15M: {bias.get('timeframes',{}).get('15M',{}).get('bias','--')}", "PASS", "Higher-TF Futures order flow aligned with trade direction."],
                ["Futures 5M Trigger", f"{m5.get('pattern','--')} | Vol {m5.get('vol_ratio',1.0)}x | RSI {m5.get('rsi','--')}", "PASS", f"EMA9 ({m5.get('ema9',0):,.1f}) vs EMA20 ({m5.get('ema20',0):,.1f}) = {m5.get('ema_cross','--')}."],
                ["Futures POC & Wall Clearance", f"Fut {fut_entry:,.1f} | POC {decision.get('poc',0):,.1f} | Wall {sr.get('max_ce_strike',0)} / Floor {sr.get('max_pe_strike',0)}", "PASS", "Futures aligned with session POC with OI wall clearance."],
                ["Option Chain PCR & OI", f"PCR {sr.get('pcr',0):.2f} | Wall {sr.get('max_ce_strike',0)} / Floor {sr.get('max_pe_strike',0)}", "PASS", f"Max Pain {sr.get('max_pain',0)} | {sr.get('sentiment','CONFIRMED')}."],
                ["Heavyweights & Sister", f"{contrib.get('advances',0)}G/{contrib.get('declines',0)}R | {nbn.get('alignment','ALIGNED')}", "PASS", f"Leaders: {', '.join(contrib.get('top_gainers', [])[:2]) or 'Aligned'}."],
                ["Contract & Risk Cap", f"1 Lot ITM {strike} {opt} ({expiry_str}) | {rr_label}", "PASS", "Next weekly expiry + 15-pt trailing SL + Rs. 2,000 daily loss cap."],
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
            logger.warning(f"PDF generation error: {e}")

    # ── Live Session Loop ─────────────────────────────────────────────────────
    def run_live(self, scan_interval: int = 15):
        """Full autonomous live session: market open → scan Futures chart → execute → monitor → repeat."""
        logger.info("🚀" * 20)
        logger.info("  HERMES AUTONOMOUS TRADER v2.0 — LIVE SESSION STARTED")
        logger.info(f"  Futures Chart: {self.futures_symbol} | Option Index: {self.symbol} | SL: {self.sl} pts | Target: {self.tgt} pts")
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
                        res = self.sim.update_active_position_with_spot(
                            pos.symbol,
                            live_spot,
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
                            self._active_trade_context = None
                            self._save_trade_context(None)
                            pnl = getattr(res, 'net_pnl', 1.0)
                            play_beep_chime("EXIT_WIN" if pnl >= 0 else "EXIT_LOSS")
                            time.sleep(scan_interval)
                            continue

                        logger.info(
                            f"📊 Active: {pos.symbol} {pos.strike} {pos.option_type} | "
                            f"Entry: ₹{pos.entry_premium:.2f} | Current: ₹{pos.current_premium:.2f} | "
                            f"MTM: ₹{pos.mtm_pnl:+.2f} | Trailing SL: ₹{pos.sl_price:.2f}"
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
                        logger.info("⏳ No confluence. All 5 gates did not align. Waiting...")
                        logger.info("━" * 60)

                    time.sleep(scan_interval)
                except KeyboardInterrupt:
                    raise
                except Exception as loop_err:
                    logger.exception(f"⚠ Scan loop recovered from error: {loop_err}")
                    time.sleep(min(scan_interval, 15))

        except KeyboardInterrupt:
            logger.info("\n🛑 Live session stopped by user. Positions preserved in simulator.")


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
    parser.add_argument("--target", type=float, default=60.0, help="Target points")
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
        trader = HermesTraderV2(symbol=args.symbol, sl=args.sl, tgt=args.target, lots=args.lots)
        analysis = trader.run_full_analysis()
        decision = trader.decide_trade(analysis)
        if decision:
            print(f"\n✅ SIGNAL: {decision['direction']} → {trader.chart_symbol} {decision['strike']} {decision['option_type']}")
            print(json.dumps(decision["gates"], indent=2))
        else:
            print("\n⏳ No trade signal — gates not aligned.")
    elif args.mode == "live":
        trader = HermesTraderV2(symbol=args.symbol, sl=args.sl, tgt=args.target, lots=args.lots)
        trader.run_live(scan_interval=args.interval)
