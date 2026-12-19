"""
Live Market Commentary & Voice Narration Engine for NIFTY Autonomous Trader.

Produces periodic (1m / 2m / 3m / 5m / 10m / 15m / 30m) broadcaster-style
market summaries grounded in live candles, candlestick patterns, CPR / S&R
levels, Dow Theory trend, EMA 9/20, Volume Profile POC/VAH/VAL, Option Chain
PCR & OI Walls, and 3-Pillar Trade Readiness (WAITING / PREPARE CE / PREPARE PE /
READY CE / READY PE).

Also powers interactive follow-up Q&A ("Ask more detail") with both rich
written explanations and clean, natural TTS-ready narration text.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Optional, Tuple
import urllib.request

try:
    from dotenv import load_dotenv
    _ROOT = Path(__file__).resolve().parent.parent.parent
    if (_ROOT / ".env").exists():
        load_dotenv(_ROOT / ".env")
except Exception:
    pass

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))

ALLOWED_INTERVALS = ("1m", "2m", "3m", "5m", "10m", "15m", "30m")


def _root_dir(root_dir: Optional[Path] = None) -> Path:
    return Path(root_dir) if root_dir else Path(__file__).resolve().parent.parent.parent


def _norm_symbol(symbol: str) -> str:
    s = str(symbol or "NIFTY").upper().strip()
    if "BANK" in s:
        return "BANKNIFTY"
    return "NIFTY"


def _norm_interval(interval: str) -> str:
    iv = str(interval or "5m").lower().strip()
    if iv in ALLOWED_INTERVALS:
        return iv
    # Accept plain digits like "5" or "15"
    if iv.isdigit() and f"{iv}m" in ALLOWED_INTERVALS:
        return f"{iv}m"
    return "5m"


def _interval_seconds(interval: str) -> int:
    iv = _norm_interval(interval)
    try:
        return max(60, int(iv[:-1]) * 60)
    except Exception:
        return 300


def _strike_step(symbol: str) -> int:
    return 100 if symbol == "BANKNIFTY" else 50


def _wall_clearance(symbol: str) -> float:
    return 75.0 if symbol == "BANKNIFTY" else 25.0


def _near_sr_threshold(symbol: str) -> float:
    return 75.0 if symbol == "BANKNIFTY" else 30.0


def _resample_candles(candles: List[Dict[str, Any]], bucket_minutes: int) -> List[Dict[str, Any]]:
    """Aggregates lower-timeframe candles into bucket_minutes OHLCV bars."""
    if not candles or bucket_minutes <= 1:
        return candles
    bucket_sec = bucket_minutes * 60
    buckets: Dict[int, Dict[str, Any]] = {}
    for c in sorted(candles, key=lambda x: int(x.get("time", 0))):
        t = int(c.get("time", 0))
        b = (t // bucket_sec) * bucket_sec
        if b not in buckets:
            buckets[b] = {
                "time": b,
                "open": float(c["open"]),
                "high": float(c["high"]),
                "low": float(c["low"]),
                "close": float(c["close"]),
                "volume": float(c.get("volume", 0) or 0),
            }
        else:
            row = buckets[b]
            row["high"] = max(row["high"], float(c["high"]))
            row["low"] = min(row["low"], float(c["low"]))
            row["close"] = float(c["close"])
            row["volume"] += float(c.get("volume", 0) or 0)
    return [buckets[k] for k in sorted(buckets.keys())]


def _fetch_candles_dhan(symbol: str, interval: str) -> Tuple[List[Dict[str, Any]], str]:
    try:
        from nifty_trader.execution.dhan_broker_service import get_dhan_broker_service
        dhan_svc = get_dhan_broker_service()
        if dhan_svc and dhan_svc.is_configured():
            api_iv = "5m" if interval == "10m" else interval
            chart = dhan_svc.get_intraday_chart(symbol=symbol, interval=api_iv, range_str="5d")
            if chart and chart.get("candles"):
                cands = list(chart["candles"])
                if interval == "10m":
                    cands = _resample_candles(cands, 10)
                return cands, "Dhan HQ Live"
    except Exception as ex:
        logger.debug("Commentary Dhan candle fetch skipped: %s", ex)
    return [], ""


def _fetch_candles_yahoo(symbol: str, interval: str) -> Tuple[List[Dict[str, Any]], str]:
    ticker = "^NSEBANK" if symbol == "BANKNIFTY" else "^NSEI"
    y_iv = "5m" if interval in ("3m", "10m") else interval
    if interval == "3m":
        y_iv = "1m"
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval={y_iv}&range=5d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        result = payload.get("chart", {}).get("result", [])
        if not result:
            return [], ""
        r0 = result[0]
        timestamps = r0.get("timestamp") or []
        quote = (r0.get("indicators", {}).get("quote") or [{}])[0]
        opens = quote.get("open") or []
        highs = quote.get("high") or []
        lows = quote.get("low") or []
        closes = quote.get("close") or []
        vols = quote.get("volume") or []
        out: List[Dict[str, Any]] = []
        for i, ts in enumerate(timestamps):
            o = opens[i] if i < len(opens) else None
            h = highs[i] if i < len(highs) else None
            l = lows[i] if i < len(lows) else None
            c = closes[i] if i < len(closes) else None
            v = vols[i] if i < len(vols) else 0
            if None in (o, h, l, c):
                continue
            out.append({
                "time": int(ts),
                "open": round(float(o), 2),
                "high": round(float(h), 2),
                "low": round(float(l), 2),
                "close": round(float(c), 2),
                "volume": float(v or 0),
            })
        if interval == "3m":
            out = _resample_candles(out, 3)
        elif interval == "10m":
            out = _resample_candles(out, 10)
        if out:
            return out, "Yahoo Finance"
    except Exception as ex:
        logger.debug("Commentary Yahoo candle fetch failed: %s", ex)
    return [], ""


def _fetch_candles_local_db(root: Path, symbol: str) -> Tuple[List[Dict[str, Any]], str]:
    db_path = root / "data" / "market" / "nse_spot_data.db"
    if not db_path.exists():
        return [], ""
    try:
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        sym_candidates = ("BANKNIFTY", "NIFTY BANK") if symbol == "BANKNIFTY" else ("NIFTY", "NIFTY 50")
        rows = []
        for sc in sym_candidates:
            cur.execute(
                "SELECT date, open_price, high_price, low_price, close_price FROM nse_spot_records "
                "WHERE UPPER(symbol) LIKE ? ORDER BY date DESC LIMIT 60",
                (f"%{sc}%",),
            )
            rows = cur.fetchall()
            if rows:
                break
        conn.close()
        out: List[Dict[str, Any]] = []
        for r in reversed(rows):
            try:
                dt = datetime.strptime(str(r["date"])[:10], "%Y-%m-%d").replace(tzinfo=IST)
                ts = int(dt.timestamp())
            except Exception:
                ts = int(datetime.now(IST).timestamp())
            out.append({
                "time": ts,
                "open": float(r["open_price"]),
                "high": float(r["high_price"]),
                "low": float(r["low_price"]),
                "close": float(r["close_price"]),
                "volume": 0.0,
            })
        if out:
            return out, "Local NSE History (Daily Fallback)"
    except Exception as ex:
        logger.debug("Commentary local DB fallback failed: %s", ex)
    return [], ""


def fetch_commentary_candles(root: Path, symbol: str, interval: str) -> Tuple[List[Dict[str, Any]], str]:
    cands, src = _fetch_candles_dhan(symbol, interval)
    if len(cands) >= 20:
        return cands, src
    cands, src = _fetch_candles_yahoo(symbol, interval)
    if len(cands) >= 15:
        return cands, src
    return _fetch_candles_local_db(root, symbol)


def _ema(values: List[float], period: int) -> List[float]:
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def _compute_volume_profile(candles: List[Dict[str, Any]], bins: int = 24) -> Dict[str, float]:
    """Computes simple session Volume Profile (POC, VAH, VAL) from candles."""
    if not candles:
        return {"poc": 0.0, "vah": 0.0, "val": 0.0}
    # Use latest session date in IST
    latest_day = datetime.fromtimestamp(int(candles[-1]["time"]), tz=IST).strftime("%Y-%m-%d")
    session_cands = [
        c for c in candles
        if datetime.fromtimestamp(int(c["time"]), tz=IST).strftime("%Y-%m-%d") == latest_day
    ]
    if len(session_cands) < 5:
        session_cands = candles[-min(40, len(candles)):]

    lo = min(float(c["low"]) for c in session_cands)
    hi = max(float(c["high"]) for c in session_cands)
    if hi <= lo:
        p = round(lo, 2)
        return {"poc": p, "vah": p, "val": p}

    step = (hi - lo) / bins
    hist = [0.0] * bins
    for c in session_cands:
        tp = (float(c["high"]) + float(c["low"]) + float(c["close"])) / 3.0
        vol = float(c.get("volume", 0) or 0)
        weight = vol if vol > 0 else max(1.0, float(c["high"]) - float(c["low"]))
        idx = min(bins - 1, max(0, int((tp - lo) / step)))
        hist[idx] += weight

    poc_idx = max(range(bins), key=lambda i: hist[i])
    poc = lo + (poc_idx + 0.5) * step

    total = sum(hist) or 1.0
    target = total * 0.70
    covered = hist[poc_idx]
    low_i = poc_idx
    high_i = poc_idx
    while covered < target and (low_i > 0 or high_i < bins - 1):
        up_v = hist[high_i + 1] if high_i + 1 < bins else -1.0
        dn_v = hist[low_i - 1] if low_i - 1 >= 0 else -1.0
        if up_v >= dn_v:
            high_i += 1
            covered += max(0.0, up_v)
        else:
            low_i -= 1
            covered += max(0.0, dn_v)

    val = lo + low_i * step
    vah = lo + (high_i + 1) * step
    return {"poc": round(poc, 2), "vah": round(vah, 2), "val": round(val, 2)}


def _load_option_chain_summary(root: Path, symbol: str, spot: float) -> Dict[str, Any]:
    fname = "banknifty_option_chain.json" if symbol == "BANKNIFTY" else "nifty_option_chain.json"
    path = root / "data" / fname
    out: Dict[str, Any] = {
        "available": False,
        "pcr": None,
        "max_call_oi_strike": None,
        "max_call_oi": 0,
        "max_put_oi_strike": None,
        "max_put_oi": 0,
        "expiry": None,
        "dist_to_call_wall": None,
        "dist_to_put_wall": None,
    }
    if not path.exists():
        return out
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        rows = data.get("records") or data.get("chain") or data.get("data") or []
        if isinstance(data, dict) and isinstance(data.get("records"), dict):
            rows = data["records"].get("data") or []
        if not isinstance(rows, list) or not rows:
            # Handle summary-style JSON if present
            pcr_v = data.get("pcr") if isinstance(data, dict) else None
            if pcr_v is not None:
                out["available"] = True
                out["pcr"] = round(float(pcr_v), 2)
                out["max_call_oi_strike"] = data.get("max_call_oi_strike") or data.get("resistance")
                out["max_put_oi_strike"] = data.get("max_put_oi_strike") or data.get("support")
                out["expiry"] = data.get("expiry")
            return out

        total_ce_oi = 0.0
        total_pe_oi = 0.0
        best_ce = (None, 0.0)
        best_pe = (None, 0.0)
        expiry = data.get("expiry") or data.get("selected_expiry")

        for r in rows:
            if not isinstance(r, dict):
                continue
            strike = r.get("strikePrice") or r.get("strike")
            ce_oi = 0.0
            pe_oi = 0.0
            if isinstance(r.get("CE"), dict):
                ce_oi = float(r["CE"].get("openInterest") or r["CE"].get("oi") or 0)
                if not expiry:
                    expiry = r["CE"].get("expiryDate")
            else:
                ce_oi = float(r.get("ce_oi") or r.get("call_oi") or 0)
            if isinstance(r.get("PE"), dict):
                pe_oi = float(r["PE"].get("openInterest") or r["PE"].get("oi") or 0)
            else:
                pe_oi = float(r.get("pe_oi") or r.get("put_oi") or 0)

            total_ce_oi += ce_oi
            total_pe_oi += pe_oi
            if strike is not None:
                st_f = float(strike)
                if ce_oi > best_ce[1]:
                    best_ce = (st_f, ce_oi)
                if pe_oi > best_pe[1]:
                    best_pe = (st_f, pe_oi)

        pcr = round(total_pe_oi / total_ce_oi, 2) if total_ce_oi > 0 else None
        out.update({
            "available": bool(pcr is not None or best_ce[0] or best_pe[0]),
            "pcr": pcr,
            "max_call_oi_strike": int(best_ce[0]) if best_ce[0] else None,
            "max_call_oi": int(best_ce[1]),
            "max_put_oi_strike": int(best_pe[0]) if best_pe[0] else None,
            "max_put_oi": int(best_pe[1]),
            "expiry": expiry,
        })
        if spot > 0:
            if out["max_call_oi_strike"]:
                out["dist_to_call_wall"] = round(out["max_call_oi_strike"] - spot, 1)
            if out["max_put_oi_strike"]:
                out["dist_to_put_wall"] = round(spot - out["max_put_oi_strike"], 1)
    except Exception as ex:
        logger.debug("Commentary option chain load error: %s", ex)
    return out


def _get_news_and_sim_context(root: Path) -> Dict[str, Any]:
    out: Dict[str, Any] = {"news_sentiment": "NEUTRAL", "top_news": [], "active_positions": 0, "daily_pnl": 0.0}
    try:
        from nifty_trader.dashboard.server import DashboardDataAggregator
        agg = DashboardDataAggregator(root)
        try:
            news = agg.get_news_summary()
            if news:
                out["news_sentiment"] = str(news.get("overall_sentiment") or "NEUTRAL").upper()
                out["top_news"] = [n.get("title") for n in (news.get("recent_news") or [])[:3] if n.get("title")]
        except Exception:
            pass
        try:
            sim = agg.get_simulator_summary()
            if sim:
                out["active_positions"] = int(sim.get("active_positions_count") or 0)
                out["daily_pnl"] = float(sim.get("net_pnl") or 0.0)
        except Exception:
            pass
    except Exception:
        pass
    return out


def _analyze_latest_candle(candles: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not candles:
        return {}
    c = candles[-1]
    o, h, l, cl = float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"])
    v = float(c.get("volume", 0) or 0)
    rng = max(0.01, h - l)
    body = abs(cl - o)
    upper_wick = max(0.0, h - max(o, cl))
    lower_wick = max(0.0, min(o, cl) - l)
    upper_wick_pct = round(upper_wick / rng * 100.0, 1)
    lower_wick_pct = round(lower_wick / rng * 100.0, 1)
    body_pct = round(body / rng * 100.0, 1)
    color = "BULLISH GREEN" if cl > o else ("BEARISH RED" if cl < o else "DOJI NEUTRAL")

    prev_vols = [float(x.get("volume", 0) or 0) for x in candles[-21:-1]]
    avg_vol = sum(prev_vols) / len(prev_vols) if prev_vols else 0.0
    vol_ratio = round(v / avg_vol, 2) if (avg_vol > 0 and v > 0) else 0.0

    ts_ist = datetime.fromtimestamp(int(c["time"]), tz=IST).strftime("%H:%M IST")
    return {
        "time_ist": ts_ist,
        "open": round(o, 2),
        "high": round(h, 2),
        "low": round(l, 2),
        "close": round(cl, 2),
        "range_pts": round(rng, 2),
        "color": color,
        "body_pct": body_pct,
        "upper_wick_pct": upper_wick_pct,
        "lower_wick_pct": lower_wick_pct,
        "volume": round(v, 0),
        "vol_ratio": vol_ratio,
        "is_rejection_high": upper_wick_pct >= 50.0,
        "is_rejection_low": lower_wick_pct >= 50.0,
    }


def _nearest_sr_levels(spot: float, cpr: Optional[Dict[str, Any]], symbol: str) -> Dict[str, Any]:
    if not cpr or spot <= 0:
        return {"nearest_support": None, "nearest_resistance": None, "zone_status": "UNKNOWN", "levels": {}}
    level_keys = [
        ("S4", cpr.get("s4")),
        ("S3", cpr.get("s3")),
        ("S2", cpr.get("s2")),
        ("S1", cpr.get("s1")),
        ("PDL", cpr.get("prev_low")),
        ("BC", cpr.get("bc")),
        ("Pivot", cpr.get("pivot")),
        ("TC", cpr.get("tc")),
        ("PDH", cpr.get("prev_high")),
        ("R1", cpr.get("r1")),
        ("R2", cpr.get("r2")),
        ("R3", cpr.get("r3")),
        ("R4", cpr.get("r4")),
    ]
    valid = [(k, float(v)) for k, v in level_keys if v is not None]
    supports = sorted([(k, v, round(spot - v, 1)) for k, v in valid if v <= spot], key=lambda x: x[2])
    resistances = sorted([(k, v, round(v - spot, 1)) for k, v in valid if v >= spot], key=lambda x: x[2])

    ns = {"name": supports[0][0], "price": supports[0][1], "dist": supports[0][2]} if supports else None
    nr = {"name": resistances[0][0], "price": resistances[0][1], "dist": resistances[0][2]} if resistances else None

    thr = _near_sr_threshold(symbol)
    tc = float(cpr.get("tc", 0))
    bc = float(cpr.get("bc", 0))
    if bc <= spot <= tc and tc > bc:
        zone_status = "INSIDE CPR (NO-TRADE CHOP ZONE)"
    elif ns and ns["dist"] <= thr and (not nr or ns["dist"] <= nr["dist"]):
        zone_status = f"NEAR SUPPORT ({ns['name']} @ {ns['price']:.0f}, {ns['dist']:.1f} pts below)"
    elif nr and nr["dist"] <= thr:
        zone_status = f"NEAR RESISTANCE ({nr['name']} @ {nr['price']:.0f}, {nr['dist']:.1f} pts above)"
    else:
        zone_status = "MID-RANGE (BETWEEN S/R)"

    return {
        "nearest_support": ns,
        "nearest_resistance": nr,
        "zone_status": zone_status,
        "cpr_width_class": cpr.get("width_class", "Average"),
        "levels": {k: v for k, v in valid},
    }


def _suggested_itm_strike(symbol: str, spot: float, direction: str) -> Optional[str]:
    if spot <= 0:
        return None
    step = _strike_step(symbol)
    atm = int(round(spot / step) * step)
    if direction == "CE":
        return f"{symbol} {atm - step} CE (ITM)"
    if direction == "PE":
        return f"{symbol} {atm + step} PE (ITM)"
    return None


def _evaluate_readiness(
    symbol: str,
    spot: float,
    trend_dir: str,
    ema_bias: str,
    last_candle: Dict[str, Any],
    recent_patterns: List[Dict[str, Any]],
    sr: Dict[str, Any],
    vp: Dict[str, float],
    oc: Dict[str, Any],
) -> Dict[str, Any]:
    """Applies the 3-Pillar Institutional logic to classify WAIT / PREPARE / READY."""
    reasons_wait: List[str] = []
    bull_score = 0
    bear_score = 0
    clearance = _wall_clearance(symbol)
    thr = _near_sr_threshold(symbol)

    # Pillar 1: Trend / EMA / PCR
    if trend_dir == "BULLISH":
        bull_score += 2
    elif trend_dir == "BEARISH":
        bear_score += 2
    else:
        reasons_wait.append("Market structure is sideways with no clear trend yet.")

    if ema_bias == "BULLISH":
        bull_score += 1
    elif ema_bias == "BEARISH":
        bear_score += 1
    else:
        reasons_wait.append("EMA 9 and EMA 20 are flat or tangled.")

    pcr = oc.get("pcr")
    if pcr is not None:
        if pcr >= 1.05:
            bull_score += 1
        elif pcr <= 0.90:
            bear_score += 1
        else:
            reasons_wait.append(f"Option Chain PCR is neutral at {pcr:.2f} (need >= 1.05 for CE or <= 0.90 for PE).")

    # Pillar 2: POC & S/R & OI Wall Clearance
    poc = vp.get("poc", 0.0)
    if poc > 0 and spot > 0:
        if spot >= poc:
            bull_score += 1
        else:
            bear_score += 1

    ns = sr.get("nearest_support")
    nr = sr.get("nearest_resistance")
    inside_cpr = "INSIDE CPR" in sr.get("zone_status", "")
    if inside_cpr:
        reasons_wait.append("Price is trapped inside the CPR zone — classic chop area.")

    near_call_wall = oc.get("dist_to_call_wall") is not None and 0 <= oc["dist_to_call_wall"] <= clearance
    near_put_wall = oc.get("dist_to_put_wall") is not None and 0 <= oc["dist_to_put_wall"] <= clearance
    if near_call_wall:
        reasons_wait.append(
            f"Spot is only {oc['dist_to_call_wall']:.0f} pts below Max Call OI Wall ({oc['max_call_oi_strike']}) — avoid chasing CE into resistance."
        )
    if near_put_wall:
        reasons_wait.append(
            f"Spot is only {oc['dist_to_put_wall']:.0f} pts above Max Put OI Floor ({oc['max_put_oi_strike']}) — avoid chasing PE into support."
        )

    # Pillar 3: Candle Trigger & Volume
    pat_bias = None
    pat_name = None
    if recent_patterns:
        latest_p = recent_patterns[-1]
        pat_name = latest_p.get("name") or latest_p.get("pattern") or latest_p.get("id")
        sent = str(latest_p.get("sentiment") or latest_p.get("bias") or "").upper()
        if "BULL" in sent:
            bull_score += 1
            pat_bias = "BULLISH"
        elif "BEAR" in sent:
            bear_score += 1
            pat_bias = "BEARISH"

    vol_ratio = last_candle.get("vol_ratio", 0.0)
    if 0 < vol_ratio < 1.0:
        reasons_wait.append(f"Volume is light ({vol_ratio:.2f}x of 20-bar average; wait for >= 1.0x confirmation).")

    # Check Setup B (Wall Reversal / Fade the Wall)
    if near_call_wall and last_candle.get("is_rejection_high"):
        return {
            "status": "PREPARE_PE",
            "badge": "PREPARE PE (Wall Fade)",
            "setup_type": "Setup B — Wall Reversal (1:7 R:R)",
            "direction": "PE",
            "suggested_strike": _suggested_itm_strike(symbol, spot, "PE"),
            "wait_reasons": [],
            "action_note": (
                f"Upper wick rejection ({last_candle['upper_wick_pct']}%) right near Call OI Wall {oc['max_call_oi_strike']}. "
                f"Prepare 1 Lot ITM PE on follow-through red close. Tight SL 15 pts, target POC {poc:.0f}."
            ),
            "bull_score": bull_score,
            "bear_score": bear_score,
        }
    if near_put_wall and last_candle.get("is_rejection_low"):
        return {
            "status": "PREPARE_CE",
            "badge": "PREPARE CE (Floor Bounce)",
            "setup_type": "Setup B — Wall Reversal (1:7 R:R)",
            "direction": "CE",
            "suggested_strike": _suggested_itm_strike(symbol, spot, "CE"),
            "wait_reasons": [],
            "action_note": (
                f"Lower wick rejection ({last_candle['lower_wick_pct']}%) right near Put OI Floor {oc['max_put_oi_strike']}. "
                f"Prepare 1 Lot ITM CE on follow-through green close. Tight SL 15 pts, target POC {poc:.0f}."
            ),
            "bull_score": bull_score,
            "bear_score": bear_score,
        }

    # Check Setup A (Trend Continuation)
    if bull_score >= 4 and not inside_cpr and not near_call_wall and bull_score >= bear_score + 2:
        is_ready = (last_candle.get("color", "").startswith("BULLISH") and (vol_ratio >= 1.0 or vol_ratio == 0.0))
        return {
            "status": "READY_CE" if is_ready else "PREPARE_CE",
            "badge": "READY CE (ITM)" if is_ready else "PREPARE CE",
            "setup_type": "Setup A — Trend Continuation (1:3 R:R)",
            "direction": "CE",
            "suggested_strike": _suggested_itm_strike(symbol, spot, "CE"),
            "wait_reasons": [] if is_ready else reasons_wait[:2],
            "action_note": (
                f"Bullish alignment ({bull_score} vs {bear_score}). "
                f"{'Trigger active!' if is_ready else 'Watch for a strong green confirmation candle close.'} "
                f"Plan: 1 Lot {_suggested_itm_strike(symbol, spot, 'CE')} | SL 20 pts | Target 60 pts."
            ),
            "bull_score": bull_score,
            "bear_score": bear_score,
        }

    if bear_score >= 4 and not inside_cpr and not near_put_wall and bear_score >= bull_score + 2:
        is_ready = (last_candle.get("color", "").startswith("BEARISH") and (vol_ratio >= 1.0 or vol_ratio == 0.0))
        return {
            "status": "READY_PE" if is_ready else "PREPARE_PE",
            "badge": "READY PE (ITM)" if is_ready else "PREPARE PE",
            "setup_type": "Setup A — Trend Continuation (1:3 R:R)",
            "direction": "PE",
            "suggested_strike": _suggested_itm_strike(symbol, spot, "PE"),
            "wait_reasons": [] if is_ready else reasons_wait[:2],
            "action_note": (
                f"Bearish alignment ({bear_score} vs {bull_score}). "
                f"{'Trigger active!' if is_ready else 'Watch for a strong red confirmation candle close.'} "
                f"Plan: 1 Lot {_suggested_itm_strike(symbol, spot, 'PE')} | SL 20 pts | Target 60 pts."
            ),
            "bull_score": bull_score,
            "bear_score": bear_score,
        }

    # Early heads-up near key S/R
    if ns and ns["dist"] <= thr and pat_bias == "BULLISH":
        return {
            "status": "PREPARE_CE",
            "badge": "PREPARE CE (Near Support)",
            "setup_type": "Watch Reversal / Bounce",
            "direction": "CE",
            "suggested_strike": _suggested_itm_strike(symbol, spot, "CE"),
            "wait_reasons": reasons_wait[:2],
            "action_note": (
                f"Bullish candle pattern ({pat_name}) near support {ns['name']} ({ns['price']:.0f}). "
                f"Get ready for CE if next candle breaks high with volume."
            ),
            "bull_score": bull_score,
            "bear_score": bear_score,
        }
    if nr and nr["dist"] <= thr and pat_bias == "BEARISH":
        return {
            "status": "PREPARE_PE",
            "badge": "PREPARE PE (Near Resistance)",
            "setup_type": "Watch Reversal / Rejection",
            "direction": "PE",
            "suggested_strike": _suggested_itm_strike(symbol, spot, "PE"),
            "wait_reasons": reasons_wait[:2],
            "action_note": (
                f"Bearish candle pattern ({pat_name}) near resistance {nr['name']} ({nr['price']:.0f}). "
                f"Get ready for PE if next candle breaks low with volume."
            ),
            "bull_score": bull_score,
            "bear_score": bear_score,
        }

    # Otherwise WAITING
    if not reasons_wait:
        reasons_wait.append(
            f"Mixed signals right now (Bull score {bull_score} vs Bear score {bear_score}). Patience saves capital!"
        )
    return {
        "status": "WAITING",
        "badge": "WAITING (No Edge Yet)",
        "setup_type": "Standby — Protect Capital",
        "direction": "NONE",
        "suggested_strike": None,
        "wait_reasons": reasons_wait,
        "action_note": "Stay patient. Let the market show a clean breakout or wall rejection before entering.",
        "bull_score": bull_score,
        "bear_score": bear_score,
    }


def generate_market_commentary(
    symbol: str = "NIFTY",
    interval: str = "5m",
    root_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Generates a complete, live market commentary snapshot with TTS narration."""
    root = _root_dir(root_dir)
    sym = _norm_symbol(symbol)
    iv = _norm_interval(interval)
    now_ist = datetime.now(IST)

    candles, data_source = fetch_commentary_candles(root, sym, iv)
    if not candles:
        return {
            "status": "error",
            "symbol": sym,
            "interval": iv,
            "timestamp_ist": now_ist.strftime("%H:%M:%S IST"),
            "headline": f"{sym} ({iv}): Live candle data unavailable right now.",
            "summary_text": "Could not load candles from Dhan, Yahoo Finance, or local database.",
            "narration_text": f"No live candle data is available for {sym} right now. Please check your connection and try refreshing.",
            "readiness": {"status": "WAITING", "badge": "NO DATA", "wait_reasons": ["Market data feed unavailable."]},
            "metrics": {},
        }

    last_candle = _analyze_latest_candle(candles)
    spot = float(last_candle["close"])
    closes = [float(c["close"]) for c in candles]
    ema9 = _ema(closes, 9)[-1] if len(closes) >= 2 else spot
    ema20 = _ema(closes, 20)[-1] if len(closes) >= 2 else spot
    if spot > ema9 > ema20:
        ema_bias = "BULLISH"
    elif spot < ema9 < ema20:
        ema_bias = "BEARISH"
    else:
        ema_bias = "NEUTRAL"

    # Candlestick patterns
    recent_patterns: List[Dict[str, Any]] = []
    try:
        from nifty_trader.features.candle_patterns import identify_candle_patterns
        all_pats = identify_candle_patterns(candles[-60:], timeframe=iv, trend_context=True)
        # Keep patterns on the last 3 bars
        tail_times = {int(c["time"]) for c in candles[-3:]}
        recent_patterns = [p for p in all_pats if int(p.get("time", 0)) in tail_times]
        if not recent_patterns and all_pats:
            recent_patterns = all_pats[-1:]
    except Exception as ex:
        logger.debug("Pattern detection skipped: %s", ex)

    # CPR / Support & Resistance
    cpr_current = None
    try:
        from nifty_trader.features.cpr_levels import calculate_cpr_with_levels
        cpr_res = calculate_cpr_with_levels(candles, timeframe=iv, cpr_period="auto")
        cpr_current = cpr_res.get("current")
    except Exception as ex:
        logger.debug("CPR calculation skipped: %s", ex)
    sr = _nearest_sr_levels(spot, cpr_current, sym)

    # Dow Theory trend
    trend_dir = "SIDEWAYS"
    trend_label = "Sideways / Consolidation"
    try:
        from nifty_trader.features.dow_theory import analyze_dow_theory
        dow = analyze_dow_theory(candles[-120:], pivot_window=3)
        raw_trend = str(dow.get("trend") or dow.get("bias") or "").upper()
        if "UP" in raw_trend or "BULL" in raw_trend:
            trend_dir = "BULLISH"
            trend_label = "Uptrend (Higher Highs / Higher Lows)"
        elif "DOWN" in raw_trend or "BEAR" in raw_trend:
            trend_dir = "BEARISH"
            trend_label = "Downtrend (Lower Highs / Lower Lows)"
    except Exception as ex:
        logger.debug("Dow theory skipped: %s", ex)
        if ema_bias in ("BULLISH", "BEARISH"):
            trend_dir = ema_bias
            trend_label = f"{ema_bias.title()} (EMA structure)"

    # Volume Profile POC/VAH/VAL
    vp = _compute_volume_profile(candles)

    # Option Chain PCR & OI Walls
    oc = _load_option_chain_summary(root, sym, spot)

    # News & Simulator P&L
    extra = _get_news_and_sim_context(root)

    # Readiness decision
    readiness = _evaluate_readiness(sym, spot, trend_dir, ema_bias, last_candle, recent_patterns, sr, vp, oc)

    # Build readable summary + natural radio-style TTS narration
    pat_str = (
        f"{recent_patterns[-1].get('name', recent_patterns[-1].get('id', 'Pattern'))} "
        f"({recent_patterns[-1].get('sentiment', recent_patterns[-1].get('bias', 'neutral'))})"
        if recent_patterns
        else "No classic reversal pattern on latest bars"
    )
    ns_str = f"{sr['nearest_support']['name']} {sr['nearest_support']['price']:.0f} (-{sr['nearest_support']['dist']:.0f} pts)" if sr.get("nearest_support") else "N/A"
    nr_str = f"{sr['nearest_resistance']['name']} {sr['nearest_resistance']['price']:.0f} (+{sr['nearest_resistance']['dist']:.0f} pts)" if sr.get("nearest_resistance") else "N/A"
    poc_str = f"{vp['poc']:.0f} ({'Spot Above' if spot >= vp['poc'] else 'Spot Below'})" if vp.get("poc") else "N/A"
    oc_str = (
        f"PCR {oc['pcr']:.2f} | Call Wall {oc['max_call_oi_strike'] or 'N/A'} | Put Floor {oc['max_put_oi_strike'] or 'N/A'}"
        if oc.get("available") and oc.get("pcr") is not None
        else "Option chain snapshot offline"
    )

    headline = f"{sym} @ {spot:,.2f} ({iv}) — {readiness['badge']}"

    summary_lines = [
        f"• **Candle ({last_candle['time_ist']})**: {last_candle['color']} (range {last_candle['range_pts']} pts, Vol {last_candle['vol_ratio']:.2f}x avg). Pattern: **{pat_str}**.",
        f"• **Location**: {sr['zone_status']}. Support: {ns_str} | Resistance: {nr_str}.",
        f"• **Trend & Value**: {trend_label} | EMA9 {ema9:,.1f} / EMA20 {ema20:,.1f} | POC {poc_str}.",
        f"• **Options & News**: {oc_str} | News Mood: **{extra['news_sentiment']}**.",
    ]
    if readiness.get("wait_reasons"):
        summary_lines.append(f"• **Why Waiting**: {' '.join(readiness['wait_reasons'])}")
    summary_lines.append(f"• **Game Plan**: {readiness['action_note']}")

    # Spoken narration (clean plain sentences, no markdown or emojis)
    spoken_parts = [
        f"{now_ist.strftime('%I:%M %p')} update for {sym} on the {iv} chart. Price is at {spot:.0f}.",
        f"The latest candle closed {last_candle['color'].lower()} with a {last_candle['range_pts']:.0f} point range."
        + (f" Pattern spotted: {recent_patterns[-1].get('name', 'chart pattern')}." if recent_patterns else ""),
    ]
    if "INSIDE CPR" in sr.get("zone_status", ""):
        spoken_parts.append("Price is currently inside the central pivot zone, which is usually choppy.")
    elif sr.get("nearest_support") and sr["nearest_support"]["dist"] <= _near_sr_threshold(sym):
        spoken_parts.append(f"Price is close to support at {sr['nearest_support']['name']}, {sr['nearest_support']['price']:.0f}.")
    elif sr.get("nearest_resistance") and sr["nearest_resistance"]["dist"] <= _near_sr_threshold(sym):
        spoken_parts.append(f"Price is testing resistance near {sr['nearest_resistance']['name']}, {sr['nearest_resistance']['price']:.0f}.")

    spoken_parts.append(f"Trend looks {trend_dir.lower()}. Session point of control is near {vp['poc']:.0f}.")
    if oc.get("available") and oc.get("pcr") is not None:
        spoken_parts.append(f"Put call ratio is {oc['pcr']:.2f}.")

    if readiness["status"] == "WAITING":
        why = readiness["wait_reasons"][0] if readiness.get("wait_reasons") else "signals are mixed."
        spoken_parts.append(f"Status is waiting. Reason: {why} Let's stay patient and protect capital.")
    elif readiness["status"] in ("PREPARE_CE", "PREPARE_PE"):
        side = "call option" if readiness["direction"] == "CE" else "put option"
        spoken_parts.append(f"Heads up! Prepare for a potential {side} trade. {readiness['action_note']}")
    else:
        side = "call option" if readiness["direction"] == "CE" else "put option"
        spoken_parts.append(f"Trade setup aligned for {side}! {readiness['action_note']}")

    return {
        "status": "ok",
        "symbol": sym,
        "interval": iv,
        "interval_sec": _interval_seconds(iv),
        "timestamp_ist": now_ist.strftime("%H:%M:%S IST"),
        "data_source": data_source,
        "headline": headline,
        "summary_text": "\n".join(summary_lines),
        "narration_text": " ".join(spoken_parts),
        "readiness": readiness,
        "metrics": {
            "spot": round(spot, 2),
            "ema9": round(ema9, 2),
            "ema20": round(ema20, 2),
            "ema_bias": ema_bias,
            "trend_dir": trend_dir,
            "trend_label": trend_label,
            "last_candle": last_candle,
            "recent_patterns": [
                {
                    "name": p.get("name") or p.get("id"),
                    "sentiment": p.get("sentiment") or p.get("bias"),
                    "description": p.get("description", ""),
                }
                for p in recent_patterns[-3:]
            ],
            "sr": sr,
            "volume_profile": vp,
            "option_chain": oc,
            "news_sentiment": extra["news_sentiment"],
            "top_news": extra["top_news"],
            "active_positions": extra["active_positions"],
            "daily_pnl": extra["daily_pnl"],
        },
    }


def _strip_for_tts(text: str) -> str:
    """Removes basic markdown tokens so Web Speech API reads cleanly."""
    import re
    clean = re.sub(r"[*_`#>]+", "", text)
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean


def _rule_based_detail_answer(question: str, snap: Dict[str, Any]) -> str:
    q = (question or "").lower()
    m = snap.get("metrics") or {}
    r = snap.get("readiness") or {}
    sym = snap.get("symbol", "NIFTY")
    spot = m.get("spot", 0)
    lc = m.get("last_candle") or {}
    sr = m.get("sr") or {}
    vp = m.get("volume_profile") or {}
    oc = m.get("option_chain") or {}
    pats = m.get("recent_patterns") or []

    if any(k in q for k in ("why wait", "waiting", "boar", "bor", "no trade", "when trade")):
        reasons = r.get("wait_reasons") or []
        if r.get("status") != "WAITING":
            return f"Right now we are NOT just waiting — status is {r.get('badge')}. {r.get('action_note', '')}"
        joined = " ".join(f"{i+1}. {txt}" for i, txt in enumerate(reasons))
        return (
            f"We are in waiting mode on {sym} at {spot:.0f} to avoid low-probability chop. "
            f"Here are the exact reasons: {joined} "
            f"As soon as a clean 5 minute confirmation candle aligns with POC {vp.get('poc', 0):.0f} and clears the OI wall, I will alert you to prepare for CE or PE."
        )

    if any(k in q for k in ("candle", "pattern", "wick", "hammer", "doji", "engulf")):
        pat_txt = (
            f"Recent pattern detected: {pats[-1].get('name')} ({pats[-1].get('sentiment')}). {pats[-1].get('description', '')}"
            if pats
            else "There is no classic single or double candlestick reversal pattern right now."
        )
        return (
            f"On the latest {snap.get('interval', '5m')} bar at {lc.get('time_ist', 'now')}, {sym} formed a {lc.get('color')} candle. "
            f"Open {lc.get('open')}, High {lc.get('high')}, Low {lc.get('low')}, Close {lc.get('close')}, range {lc.get('range_pts')} points. "
            f"Upper wick is {lc.get('upper_wick_pct')} percent, lower wick is {lc.get('lower_wick_pct')} percent, body is {lc.get('body_pct')} percent. "
            f"{pat_txt}"
        )

    if any(k in q for k in ("support", "resistance", "level", "cpr", "pivot", "s1", "r1")):
        ns = sr.get("nearest_support")
        nr = sr.get("nearest_resistance")
        s_txt = f"Nearest support is {ns['name']} at {ns['price']:.0f}, which is {ns['dist']:.0f} points below spot." if ns else "No close support mapped."
        r_txt = f"Nearest resistance is {nr['name']} at {nr['price']:.0f}, which is {nr['dist']:.0f} points above spot." if nr else "No close resistance mapped."
        return (
            f"Zone status for {sym} at {spot:.0f}: {sr.get('zone_status')}. "
            f"{s_txt} {r_txt} "
            f"CPR width classification is {sr.get('cpr_width_class', 'Average')}. "
            f"Session Value Area runs from VAL {vp.get('val', 0):.0f} to VAH {vp.get('vah', 0):.0f}, with Point of Control at {vp.get('poc', 0):.0f}."
        )

    if any(k in q for k in ("ce", "pe", "call", "put", "trade", "plan", "entry", "strike", "setup")):
        return (
            f"Current trade call for {sym}: {r.get('badge')}. "
            f"Setup context: {r.get('setup_type')}. "
            f"Bull score is {r.get('bull_score', 0)} versus Bear score {r.get('bear_score', 0)}. "
            f"{r.get('action_note', '')} "
            f"Always trade strictly 1 lot In-The-Money on the next weekly expiry, with a hard 2000 rupee daily loss cap."
        )

    if any(k in q for k in ("oi", "pcr", "option", "wall", "floor", "news")):
        if oc.get("available"):
            return (
                f"Option chain shows PCR at {oc.get('pcr')}. "
                f"Max Call OI resistance wall is at {oc.get('max_call_oi_strike')}, and Max Put OI support floor is at {oc.get('max_put_oi_strike')}. "
                f"News sentiment right now is {m.get('news_sentiment', 'NEUTRAL')}."
            )
        return (
            f"Live option chain JSON is not loaded right now, so I am relying on price action and CPR levels. "
            f"Market news sentiment is {m.get('news_sentiment', 'NEUTRAL')}."
        )

    # Full story / general question
    return snap.get("narration_text", f"{sym} is trading at {spot:.0f}.") + " " + (
        f"Support is at {sr.get('nearest_support', {}).get('price', 'N/A')} and resistance is at {sr.get('nearest_resistance', {}).get('price', 'N/A')}."
    )


def answer_commentary_question(
    question: str,
    symbol: str = "NIFTY",
    interval: str = "5m",
    snapshot: Optional[Dict[str, Any]] = None,
    history: Optional[List[Dict[str, str]]] = None,
    root_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Answers a trader's follow-up question in natural, spoken-friendly language."""
    q = (question or "").strip()
    if not q:
        return {"status": "error", "message": "Please ask a question."}

    snap = snapshot if (snapshot and snapshot.get("metrics")) else generate_market_commentary(symbol, interval, root_dir)
    now_ist = datetime.now(IST).strftime("%H:%M:%S IST")

    # Try Gemini API if configured for richer, conversational narration
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if gemini_key:
        try:
            sys_prompt = (
                "You are a lively, friendly, expert Indian stock market radio commentator sitting beside a NIFTY/BANKNIFTY options trader "
                "so their trading session is never boring. Answer the trader's question in 3 to 5 crisp, natural spoken sentences. "
                "Cite exact numbers from the live snapshot below. No markdown tables, no excessive emojis, easy to read aloud via TTS.\n\n"
                f"LIVE SNAPSHOT ({snap.get('symbol')} {snap.get('interval')}):\n"
                f"Headline: {snap.get('headline')}\n"
                f"Summary:\n{snap.get('summary_text')}\n"
                f"Metrics JSON: {json.dumps(snap.get('metrics', {}), default=str)[:3500]}"
            )
            from nifty_trader.dashboard.chat_copilot import call_gemini_api
            reply, meta, err = call_gemini_api(gemini_key, sys_prompt, q, history or [])
            if reply:
                return {
                    "status": "ok",
                    "question": q,
                    "reply": reply,
                    "narration_text": _strip_for_tts(reply),
                    "source": meta.get("engine", "Gemini AI") if meta else "Gemini AI",
                    "timestamp_ist": now_ist,
                    "snapshot_headline": snap.get("headline"),
                }
        except Exception as ex:
            logger.debug("Commentary Gemini Q&A fallback: %s", ex)

    # Always-available deterministic narrator fallback
    ans = _rule_based_detail_answer(q, snap)
    return {
        "status": "ok",
        "question": q,
        "reply": ans,
        "narration_text": _strip_for_tts(ans),
        "source": "Live Desk Narrator",
        "timestamp_ist": now_ist,
        "snapshot_headline": snap.get("headline"),
    }
