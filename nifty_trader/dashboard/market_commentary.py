"""
Live Market Commentary & Voice Narration Engine for NIFTY Autonomous Trader.

Produces periodic (1m / 2m / 3m / 5m / 10m / 15m / 30m) broadcaster-style
market summaries using clear trader terms ("Buy Call" / "Buy Put") grounded in:
  - Live candles, single/double/triple candlestick patterns & wick analysis
  - Pattern + Level confluence (e.g. Hammer at Support -> Buy Call, Evening Star at Resistance -> Buy Put)
  - Important level behavior: BROKE / RESPECTING / REVERSING / HEADING TOWARD
  - Explicit Watch Levels (where price reaching opens a Buy Call or Buy Put opportunity)
  - Bank Nifty & heavyweight contributors status (HDFCBANK, ICICIBANK, SBIN, RELIANCE, etc.)
  - CPR / S&R pivots, Dow Theory trend, EMA 9/20, Volume Profile POC/VAH/VAL
  - Option Chain PCR & Institutional OI Walls
  - Clear WAITING status & exact reasons why we are waiting

Also powers interactive follow-up Q&A ("Ask more detail") with clean TTS narration.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import re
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
    return "BANKNIFTY" if "BANK" in s else "NIFTY"


def _norm_interval(interval: str) -> str:
    iv = str(interval or "5m").lower().strip()
    if iv in ALLOWED_INTERVALS:
        return iv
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
    return 80.0 if symbol == "BANKNIFTY" else 30.0


def _resample_candles(candles: List[Dict[str, Any]], bucket_minutes: int) -> List[Dict[str, Any]]:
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
    y_iv = "5m" if interval == "10m" else ("1m" if interval == "3m" else interval)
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
    if not candles:
        return {"poc": 0.0, "vah": 0.0, "val": 0.0}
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
            ce_oi = float(r["CE"].get("openInterest") or r["CE"].get("oi") or 0) if isinstance(r.get("CE"), dict) else float(r.get("ce_oi") or r.get("call_oi") or 0)
            pe_oi = float(r["PE"].get("openInterest") or r["PE"].get("oi") or 0) if isinstance(r.get("PE"), dict) else float(r.get("pe_oi") or r.get("put_oi") or 0)
            if not expiry and isinstance(r.get("CE"), dict):
                expiry = r["CE"].get("expiryDate")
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


def _get_contributors_and_banknifty_status(root: Path, primary_symbol: str, interval: str) -> Dict[str, Any]:
    """Fetches live Bank Nifty & heavyweight contributors + sister-index trend alignment."""
    info: Dict[str, Any] = {
        "available": False,
        "bn_price": None,
        "bn_total_pts": 0.0,
        "n50_total_pts": 0.0,
        "bn_bias": "NEUTRAL",
        "bn_ema_trend": "SIDEWAYS",
        "advances": 0,
        "declines": 0,
        "unchanged": 0,
        "top_gainers": [],
        "top_draggers": [],
        "bn_contributors": [],
        "last_updated": "Unavailable",
        "summary_line": "Bank Nifty & contributors data unavailable right now.",
    }
    try:
        from nifty_trader.market_data.contributors_service import get_contributors_service
        res = get_contributors_service(root).get_contributors_summary(force_refresh=False)
        if res and res.get("contributors"):
            bn_pts = float(res.get("bn_total_pts") or 0.0)
            n50_pts = float(res.get("n50_total_pts") or 0.0)
            bn_bias = "BULLISH" if bn_pts >= 40 else ("BEARISH" if bn_pts <= -40 else "NEUTRAL")
            contribs = res.get("contributors") or []
            bn_list = sorted(
                [c for c in contribs if c.get("group") == "bn"],
                key=lambda x: abs(float(x.get("bn_pts") or 0.0)),
                reverse=True,
            )[:5]
            gainers = [
                {"symbol": c.get("symbol"), "chg_pct": round(float(c.get("change_pct") or 0), 2), "pts": round(float(c.get("bn_pts") or c.get("n50_pts") or 0), 1)}
                for c in (res.get("top_gainers") or [])[:3]
            ]
            draggers = [
                {"symbol": c.get("symbol"), "chg_pct": round(float(c.get("change_pct") or 0), 2), "pts": round(float(c.get("bn_pts") or c.get("n50_pts") or 0), 1)}
                for c in (res.get("top_draggers") or [])[:3]
            ]
            info.update({
                "available": True,
                "bn_price": res.get("bn_index_price"),
                "bn_total_pts": round(bn_pts, 1),
                "n50_total_pts": round(n50_pts, 1),
                "bn_bias": bn_bias,
                "advances": int(res.get("advances") or 0),
                "declines": int(res.get("declines") or 0),
                "unchanged": int(res.get("unchanged") or 0),
                "top_gainers": gainers,
                "top_draggers": draggers,
                "bn_contributors": [
                    {
                        "symbol": c.get("symbol"),
                        "chg_pct": round(float(c.get("change_pct") or 0), 2),
                        "bn_pts": round(float(c.get("bn_pts") or 0), 1),
                        "direction": c.get("direction", "flat"),
                    }
                    for c in bn_list
                ],
                "last_updated": res.get("last_updated", ""),
            })
    except Exception as ex:
        logger.debug("Commentary contributors fetch error: %s", ex)

    # Check live Bank Nifty candle bias for sister-index alignment
    try:
        bn_cands, _ = _fetch_candles_yahoo("BANKNIFTY", interval) if primary_symbol == "NIFTY" else ([], "")
        if bn_cands and len(bn_cands) >= 20:
            cl = [float(c["close"]) for c in bn_cands]
            e9, e20 = _ema(cl, 9)[-1], _ema(cl, 20)[-1]
            info["bn_price"] = round(cl[-1], 2)
            info["bn_ema_trend"] = "BULLISH" if cl[-1] > e9 > e20 else ("BEARISH" if cl[-1] < e9 < e20 else "SIDEWAYS")
    except Exception:
        pass

    if info["available"]:
        bn_str = f"BANKNIFTY @ {info['bn_price']:,.0f}" if info["bn_price"] else "BANKNIFTY"
        g_str = ", ".join(f"{g['symbol']} ({g['chg_pct']:+.2f}%)" for g in info["top_gainers"][:2]) or "None"
        d_str = ", ".join(f"{d['symbol']} ({d['chg_pct']:+.2f}%)" for d in info["top_draggers"][:2]) or "None"
        info["summary_line"] = (
            f"{bn_str} [{info['bn_bias']}, {info['bn_total_pts']:+.1f} pts] | "
            f"Breadth: {info['advances']} Up / {info['declines']} Down | "
            f"Leaders: {g_str} | Draggers: {d_str}."
        )
    return info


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


def _nearest_sr_levels(spot: float, cpr: Optional[Dict[str, Any]], vp: Dict[str, float], oc: Dict[str, Any], symbol: str) -> Dict[str, Any]:
    if not cpr or spot <= 0:
        return {"nearest_support": None, "nearest_resistance": None, "zone_status": "UNKNOWN", "levels": {}}
    level_items: List[Tuple[str, float]] = []
    for k, raw in [
        ("S4", cpr.get("s4")), ("S3", cpr.get("s3")), ("S2", cpr.get("s2")), ("S1", cpr.get("s1")),
        ("PDL", cpr.get("prev_low")), ("BC", cpr.get("bc")), ("Pivot", cpr.get("pivot")), ("TC", cpr.get("tc")),
        ("PDH", cpr.get("prev_high")), ("R1", cpr.get("r1")), ("R2", cpr.get("r2")), ("R3", cpr.get("r3")), ("R4", cpr.get("r4")),
    ]:
        if raw is not None:
            level_items.append((k, round(float(raw), 2)))
    if vp.get("poc"):
        level_items.append(("POC", round(float(vp["poc"]), 2)))
    if oc.get("max_call_oi_strike"):
        level_items.append(("Call OI Wall", float(oc["max_call_oi_strike"])))
    if oc.get("max_put_oi_strike"):
        level_items.append(("Put OI Floor", float(oc["max_put_oi_strike"])))

    supports = sorted([(k, v, round(spot - v, 1)) for k, v in level_items if v <= spot], key=lambda x: x[2])
    resistances = sorted([(k, v, round(v - spot, 1)) for k, v in level_items if v >= spot], key=lambda x: x[2])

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
        "all_supports": [{"name": k, "price": v, "dist": d} for k, v, d in supports[:4]],
        "all_resistances": [{"name": k, "price": v, "dist": d} for k, v, d in resistances[:4]],
        "zone_status": zone_status,
        "cpr_width_class": cpr.get("width_class", "Average"),
        "levels": {k: v for k, v in level_items},
    }


def _analyze_level_behavior(candles: List[Dict[str, Any]], sr: Dict[str, Any], symbol: str) -> Dict[str, Any]:
    """Determines whether price BROKE, RESPECTED, REVERSED FROM, or is HEADING TOWARD a key level."""
    levels = sr.get("levels") or {}
    if len(candles) < 3 or not levels:
        return {"action": "UNKNOWN", "level_name": None, "level_price": None, "description": "Waiting for more bars to confirm level reaction.", "target_level": None}

    cur = candles[-1]
    prev = candles[-2]
    spot = float(cur["close"])
    prev_close = float(prev["close"])
    cur_high, cur_low, cur_open = float(cur["high"]), float(cur["low"]), float(cur["open"])
    thr = _near_sr_threshold(symbol)
    touch_tol = max(10.0, thr * 0.45)

    # 1. Check fresh clean BREAK above / below an important level
    important_order = ["PDH", "PDL", "R1", "S1", "R2", "S2", "TC", "BC", "Pivot", "POC", "Call OI Wall", "Put OI Floor", "R3", "S3"]
    for name in important_order:
        lvl = levels.get(name)
        if lvl is None:
            continue
        if prev_close < lvl <= spot and spot - lvl >= 2.0:
            nxt = sr.get("nearest_resistance")
            nxt_txt = f" Next target heading toward {nxt['name']} ({nxt['price']:.0f}, {nxt['dist']:.0f} pts away)." if (nxt and nxt["price"] > spot + 5) else ""
            return {
                "action": "BROKE_ABOVE",
                "level_name": name,
                "level_price": lvl,
                "description": f"Price just BROKE ABOVE {name} ({lvl:.0f}) — bullish breakout momentum.{nxt_txt}",
                "direction_hint": "BUY_CALL",
                "target_level": nxt,
            }
        if prev_close > lvl >= spot and lvl - spot >= 2.0:
            nxt = sr.get("nearest_support")
            nxt_txt = f" Next target heading toward {nxt['name']} ({nxt['price']:.0f}, {nxt['dist']:.0f} pts away)." if (nxt and nxt["price"] < spot - 5) else ""
            return {
                "action": "BROKE_BELOW",
                "level_name": name,
                "level_price": lvl,
                "description": f"Price just BROKE BELOW {name} ({lvl:.0f}) — bearish breakdown momentum.{nxt_txt}",
                "direction_hint": "BUY_PUT",
                "target_level": nxt,
            }

    # 2. Check RESPECTING (bouncing off support) or REVERSING (rejecting resistance)
    ns = sr.get("nearest_support")
    nr = sr.get("nearest_resistance")
    if ns and (cur_low <= ns["price"] + touch_tol and spot > ns["price"]) and (spot >= cur_open or float(cur["close"]) - cur_low > (cur_high - cur_low) * 0.45):
        return {
            "action": "RESPECTING_SUPPORT",
            "level_name": ns["name"],
            "level_price": ns["price"],
            "description": f"Price is RESPECTING support {ns['name']} ({ns['price']:.0f}) — buyers stepped in and held the level. Watch for a move up toward {nr['name']} ({nr['price']:.0f})." if nr else f"Price is RESPECTING support {ns['name']} ({ns['price']:.0f}).",
            "direction_hint": "BUY_CALL",
            "target_level": nr,
        }
    if nr and (cur_high >= nr["price"] - touch_tol and spot < nr["price"]) and (spot <= cur_open or cur_high - float(cur["close"]) > (cur_high - cur_low) * 0.45):
        return {
            "action": "REVERSING_FROM_RESISTANCE",
            "level_name": nr["name"],
            "level_price": nr["price"],
            "description": f"Price is REJECTING / REVERSING from resistance {nr['name']} ({nr['price']:.0f}) — sellers defended the level. Watch for a slide toward {ns['name']} ({ns['price']:.0f})." if ns else f"Price is REJECTING resistance {nr['name']} ({nr['price']:.0f}).",
            "direction_hint": "BUY_PUT",
            "target_level": ns,
        }

    # 3. Otherwise HEADING TOWARD based on recent 3-bar momentum
    move = spot - float(candles[-4]["close"]) if len(candles) >= 4 else (spot - prev_close)
    if move > 3 and nr:
        return {
            "action": "HEADING_TO_RESISTANCE",
            "level_name": nr["name"],
            "level_price": nr["price"],
            "description": f"Price is drifting UP, heading toward resistance {nr['name']} ({nr['price']:.0f}, {nr['dist']:.0f} pts away).",
            "direction_hint": "NEUTRAL",
            "target_level": nr,
        }
    if move < -3 and ns:
        return {
            "action": "HEADING_TO_SUPPORT",
            "level_name": ns["name"],
            "level_price": ns["price"],
            "description": f"Price is drifting DOWN, heading toward support {ns['name']} ({ns['price']:.0f}, {ns['dist']:.0f} pts away).",
            "direction_hint": "NEUTRAL",
            "target_level": ns,
        }

    return {
        "action": "CONSOLIDATING",
        "level_name": None,
        "level_price": None,
        "description": f"Price is consolidating between {ns['name']} ({ns['price']:.0f}) and {nr['name']} ({nr['price']:.0f}) without breaking either side yet." if (ns and nr) else "Price is moving sideways in a tight range.",
        "direction_hint": "WAIT",
        "target_level": None,
    }


def _analyze_pattern_confluence(
    recent_patterns: List[Dict[str, Any]],
    sr: Dict[str, Any],
    level_behavior: Dict[str, Any],
    symbol: str,
) -> Dict[str, Any]:
    """Pairs detected single/double/triple candle patterns with the S/R level they formed at."""
    if not recent_patterns:
        return {
            "has_pattern": False,
            "pattern_name": None,
            "category": None,
            "sentiment": None,
            "strength": "NONE",
            "signal": "NONE",
            "message": "No strong single, double, or triple candlestick pattern on the latest bars — wait for confirmation.",
        }

    p = recent_patterns[-1]
    name = str(p.get("name") or p.get("id") or "Pattern")
    cat = str(p.get("category") or p.get("type") or "candle").lower()
    sent = str(p.get("sentiment") or p.get("bias") or "NEUTRAL").upper()
    ns = sr.get("nearest_support")
    nr = sr.get("nearest_resistance")
    thr = _near_sr_threshold(symbol)

    near_sup = bool(ns and ns["dist"] <= thr)
    near_res = bool(nr and nr["dist"] <= thr)
    is_bull = "BULL" in sent
    is_bear = "BEAR" in sent
    act = level_behavior.get("action", "")

    if is_bull and (near_sup or act == "RESPECTING_SUPPORT"):
        lvl_txt = f"{ns['name']} ({ns['price']:.0f})" if ns else "Support"
        return {
            "has_pattern": True,
            "pattern_name": name,
            "category": cat,
            "sentiment": "BULLISH",
            "strength": "HIGH",
            "signal": "BUY_CALL",
            "message": f"STRONG CONFLUENCE: Bullish {name} ({cat}-candle) formed right at support {lvl_txt} — high-conviction sign for price reversal and Buy Call!",
        }
    if is_bear and (near_res or act == "REVERSING_FROM_RESISTANCE"):
        lvl_txt = f"{nr['name']} ({nr['price']:.0f})" if nr else "Resistance"
        return {
            "has_pattern": True,
            "pattern_name": name,
            "category": cat,
            "sentiment": "BEARISH",
            "strength": "HIGH",
            "signal": "BUY_PUT",
            "message": f"STRONG CONFLUENCE: Bearish {name} ({cat}-candle) formed right at resistance {lvl_txt} — high-conviction sign for price reversal and Buy Put!",
        }
    if is_bull and act == "BROKE_ABOVE":
        return {
            "has_pattern": True,
            "pattern_name": name,
            "category": cat,
            "sentiment": "BULLISH",
            "strength": "HIGH",
            "signal": "BUY_CALL",
            "message": f"BREAKOUT CONFIRMATION: Bullish {name} confirmed the break above {level_behavior.get('level_name')} ({level_behavior.get('level_price')}) — favors Buy Call!",
        }
    if is_bear and act == "BROKE_BELOW":
        return {
            "has_pattern": True,
            "pattern_name": name,
            "category": cat,
            "sentiment": "BEARISH",
            "strength": "HIGH",
            "signal": "BUY_PUT",
            "message": f"BREAKDOWN CONFIRMATION: Bearish {name} confirmed the break below {level_behavior.get('level_name')} ({level_behavior.get('level_price')}) — favors Buy Put!",
        }

    # Pattern formed mid-air (lower reliability)
    return {
        "has_pattern": True,
        "pattern_name": name,
        "category": cat,
        "sentiment": sent,
        "strength": "MEDIUM_LOW",
        "signal": "WATCH",
        "message": f"{name} ({sent}, {cat}-candle) formed, but it is NOT directly on a major Support or Resistance line — lower reliability. Wait for price to test a key level or break out.",
    }


def _build_watch_levels(symbol: str, spot: float, sr: Dict[str, Any], vp: Dict[str, float], oc: Dict[str, Any]) -> Dict[str, str]:
    """Tells the trader the exact levels where reaching opens a Buy Call or Buy Put opportunity."""
    ns = sr.get("nearest_support")
    nr = sr.get("nearest_resistance")
    call_strike = _suggested_itm_strike(symbol, spot, "CE") or f"{symbol} ITM Call"
    put_strike = _suggested_itm_strike(symbol, spot, "PE") or f"{symbol} ITM Put"

    if ns and nr:
        buy_call_watch = (
            f"If price pulls back to {ns['name']} ({ns['price']:.0f}) and forms a Bullish Hammer/Engulfing/Morning Star, "
            f"OR gives a strong close above {nr['name']} ({nr['price']:.0f}) with volume -> Buy Call opportunity ({call_strike})."
        )
        buy_put_watch = (
            f"If price rallies to {nr['name']} ({nr['price']:.0f}) and forms a Shooting Star/Evening Star/Bearish Engulfing, "
            f"OR breaks cleanly below {ns['name']} ({ns['price']:.0f}) with volume -> Buy Put opportunity ({put_strike})."
        )
    else:
        buy_call_watch = f"Watch for a clean close above POC ({vp.get('poc', 0):.0f}) with volume for Buy Call ({call_strike})."
        buy_put_watch = f"Watch for a clean close below POC ({vp.get('poc', 0):.0f}) with volume for Buy Put ({put_strike})."

    if oc.get("max_call_oi_strike"):
        buy_put_watch += f" Key Call OI resistance wall: {oc['max_call_oi_strike']}."
    if oc.get("max_put_oi_strike"):
        buy_call_watch += f" Key Put OI support floor: {oc['max_put_oi_strike']}."

    return {"buy_call_watch": buy_call_watch, "buy_put_watch": buy_put_watch}


def _suggested_itm_strike(symbol: str, spot: float, direction: str) -> Optional[str]:
    if spot <= 0:
        return None
    step = _strike_step(symbol)
    atm = int(round(spot / step) * step)
    if direction == "CE":
        return f"{symbol} {atm - step} CE (Buy Call • ITM)"
    if direction == "PE":
        return f"{symbol} {atm + step} PE (Buy Put • ITM)"
    return None


def _evaluate_readiness(
    symbol: str,
    spot: float,
    trend_dir: str,
    ema_bias: str,
    last_candle: Dict[str, Any],
    confluence: Dict[str, Any],
    level_behavior: Dict[str, Any],
    sr: Dict[str, Any],
    vp: Dict[str, float],
    oc: Dict[str, Any],
    bn_info: Dict[str, Any],
) -> Dict[str, Any]:
    reasons_wait: List[str] = []
    bull_score = 0
    bear_score = 0
    clearance = _wall_clearance(symbol)

    # 1. Trend & EMA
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

    # 2. Bank Nifty & Contributors alignment
    bn_bias = bn_info.get("bn_bias", "NEUTRAL")
    if bn_info.get("available"):
        if bn_bias == "BULLISH":
            bull_score += 1
        elif bn_bias == "BEARISH":
            bear_score += 1
        if trend_dir == "BULLISH" and bn_bias == "BEARISH":
            reasons_wait.append(f"Bank Nifty is diverging bearish ({bn_info['bn_total_pts']:+.1f} pts) against Nifty uptrend.")
        elif trend_dir == "BEARISH" and bn_bias == "BULLISH":
            reasons_wait.append(f"Bank Nifty is diverging bullish ({bn_info['bn_total_pts']:+.1f} pts) against Nifty downtrend.")

    # 3. PCR
    pcr = oc.get("pcr")
    if pcr is not None:
        if pcr >= 1.05:
            bull_score += 1
        elif pcr <= 0.90:
            bear_score += 1
        else:
            reasons_wait.append(f"Option Chain PCR is neutral at {pcr:.2f} (need >= 1.05 for Buy Call or <= 0.90 for Buy Put).")

    # 4. POC & CPR & OI Wall Clearance
    poc = vp.get("poc", 0.0)
    if poc > 0 and spot > 0:
        bull_score += 1 if spot >= poc else 0
        bear_score += 1 if spot < poc else 0

    inside_cpr = "INSIDE CPR" in sr.get("zone_status", "")
    if inside_cpr:
        reasons_wait.append("Price is trapped inside the CPR zone — classic chop area.")

    near_call_wall = oc.get("dist_to_call_wall") is not None and 0 <= oc["dist_to_call_wall"] <= clearance
    near_put_wall = oc.get("dist_to_put_wall") is not None and 0 <= oc["dist_to_put_wall"] <= clearance
    if near_call_wall:
        reasons_wait.append(f"Spot is only {oc['dist_to_call_wall']:.0f} pts below Max Call OI Wall ({oc['max_call_oi_strike']}) — avoid chasing Buy Call into resistance.")
    if near_put_wall:
        reasons_wait.append(f"Spot is only {oc['dist_to_put_wall']:.0f} pts above Max Put OI Floor ({oc['max_put_oi_strike']}) — avoid chasing Buy Put into support.")

    # 5. Candle + Level Confluence
    if confluence.get("signal") == "BUY_CALL":
        bull_score += 2
    elif confluence.get("signal") == "BUY_PUT":
        bear_score += 2

    vol_ratio = last_candle.get("vol_ratio", 0.0)
    if 0 < vol_ratio < 1.0:
        reasons_wait.append(f"Volume is light ({vol_ratio:.2f}x of 20-bar average; wait for >= 1.0x confirmation).")

    # Wall Fade (Setup B 1:7)
    if near_call_wall and last_candle.get("is_rejection_high"):
        return {
            "status": "PREPARE_PE",
            "is_waiting": False,
            "badge": "PREPARE BUY PUT (Wall Rejection)",
            "setup_type": "Setup B — Wall Reversal (1:7 R:R)",
            "direction": "BUY_PUT",
            "suggested_strike": _suggested_itm_strike(symbol, spot, "PE"),
            "wait_reasons": [],
            "action_note": f"Upper wick rejection ({last_candle['upper_wick_pct']}%) right near Call OI Wall {oc['max_call_oi_strike']}. Prepare to Buy Put (1 Lot ITM) on follow-through red close. SL 15 pts, target POC {poc:.0f}.",
            "bull_score": bull_score,
            "bear_score": bear_score,
        }
    if near_put_wall and last_candle.get("is_rejection_low"):
        return {
            "status": "PREPARE_CE",
            "is_waiting": False,
            "badge": "PREPARE BUY CALL (Floor Bounce)",
            "setup_type": "Setup B — Wall Reversal (1:7 R:R)",
            "direction": "BUY_CALL",
            "suggested_strike": _suggested_itm_strike(symbol, spot, "CE"),
            "wait_reasons": [],
            "action_note": f"Lower wick rejection ({last_candle['lower_wick_pct']}%) right near Put OI Floor {oc['max_put_oi_strike']}. Prepare to Buy Call (1 Lot ITM) on follow-through green close. SL 15 pts, target POC {poc:.0f}.",
            "bull_score": bull_score,
            "bear_score": bear_score,
        }

    # Strong confluence signal from pattern + level!
    if confluence.get("strength") == "HIGH" and confluence.get("signal") == "BUY_CALL" and not near_call_wall:
        is_ready = last_candle.get("color", "").startswith("BULLISH") and (vol_ratio >= 1.0 or vol_ratio == 0.0) and bull_score >= bear_score
        return {
            "status": "READY_CE" if is_ready else "PREPARE_CE",
            "is_waiting": not is_ready,
            "badge": "BUY CALL READY (Confirmed)" if is_ready else "PREPARE BUY CALL (Pattern at Support)",
            "setup_type": "Pattern + Level Confluence",
            "direction": "BUY_CALL",
            "suggested_strike": _suggested_itm_strike(symbol, spot, "CE"),
            "wait_reasons": [] if is_ready else reasons_wait[:2],
            "action_note": f"{confluence['message']} Plan: 1 Lot {_suggested_itm_strike(symbol, spot, 'CE')} | SL 20 pts | Target 60 pts.",
            "bull_score": bull_score,
            "bear_score": bear_score,
        }
    if confluence.get("strength") == "HIGH" and confluence.get("signal") == "BUY_PUT" and not near_put_wall:
        is_ready = last_candle.get("color", "").startswith("BEARISH") and (vol_ratio >= 1.0 or vol_ratio == 0.0) and bear_score >= bull_score
        return {
            "status": "READY_PE" if is_ready else "PREPARE_PE",
            "is_waiting": not is_ready,
            "badge": "BUY PUT READY (Confirmed)" if is_ready else "PREPARE BUY PUT (Pattern at Resistance)",
            "setup_type": "Pattern + Level Confluence",
            "direction": "BUY_PUT",
            "suggested_strike": _suggested_itm_strike(symbol, spot, "PE"),
            "wait_reasons": [] if is_ready else reasons_wait[:2],
            "action_note": f"{confluence['message']} Plan: 1 Lot {_suggested_itm_strike(symbol, spot, 'PE')} | SL 20 pts | Target 60 pts.",
            "bull_score": bull_score,
            "bear_score": bear_score,
        }

    # Trend Continuation (Setup A 1:3)
    if bull_score >= 4 and not inside_cpr and not near_call_wall and bull_score >= bear_score + 2:
        is_ready = last_candle.get("color", "").startswith("BULLISH") and (vol_ratio >= 1.0 or vol_ratio == 0.0)
        return {
            "status": "READY_CE" if is_ready else "PREPARE_CE",
            "is_waiting": not is_ready,
            "badge": "BUY CALL READY (Trend)" if is_ready else "PREPARE BUY CALL",
            "setup_type": "Setup A — Trend Continuation (1:3 R:R)",
            "direction": "BUY_CALL",
            "suggested_strike": _suggested_itm_strike(symbol, spot, "CE"),
            "wait_reasons": [] if is_ready else reasons_wait[:2],
            "action_note": f"Bullish alignment ({bull_score} vs {bear_score}). {'Buy Call trigger active!' if is_ready else 'Wait for a strong green confirmation close before Buy Call.'} Plan: 1 Lot {_suggested_itm_strike(symbol, spot, 'CE')} | SL 20 pts | Target 60 pts.",
            "bull_score": bull_score,
            "bear_score": bear_score,
        }
    if bear_score >= 4 and not inside_cpr and not near_put_wall and bear_score >= bull_score + 2:
        is_ready = last_candle.get("color", "").startswith("BEARISH") and (vol_ratio >= 1.0 or vol_ratio == 0.0)
        return {
            "status": "READY_PE" if is_ready else "PREPARE_PE",
            "is_waiting": not is_ready,
            "badge": "BUY PUT READY (Trend)" if is_ready else "PREPARE BUY PUT",
            "setup_type": "Setup A — Trend Continuation (1:3 R:R)",
            "direction": "BUY_PUT",
            "suggested_strike": _suggested_itm_strike(symbol, spot, "PE"),
            "wait_reasons": [] if is_ready else reasons_wait[:2],
            "action_note": f"Bearish alignment ({bear_score} vs {bull_score}). {'Buy Put trigger active!' if is_ready else 'Wait for a strong red confirmation close before Buy Put.'} Plan: 1 Lot {_suggested_itm_strike(symbol, spot, 'PE')} | SL 20 pts | Target 60 pts.",
            "bull_score": bull_score,
            "bear_score": bear_score,
        }

    # Waiting Position
    if not reasons_wait:
        reasons_wait.append(f"Mixed signals right now (Bull score {bull_score} vs Bear score {bear_score}). No clear Buy Call or Buy Put edge yet.")
    return {
        "status": "WAITING",
        "is_waiting": True,
        "badge": "WAITING POSITION (No Clear Edge)",
        "setup_type": "Standby — Wait for Level Confirmation",
        "direction": "NONE",
        "suggested_strike": None,
        "wait_reasons": reasons_wait,
        "action_note": "Stay patient in Waiting position. Watch the Buy Call and Buy Put opportunity levels below.",
        "bull_score": bull_score,
        "bear_score": bear_score,
    }


def generate_market_commentary(
    symbol: str = "NIFTY",
    interval: str = "5m",
    root_dir: Optional[Path] = None,
) -> Dict[str, Any]:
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
            "readiness": {"status": "WAITING", "is_waiting": True, "badge": "NO DATA", "wait_reasons": ["Market data feed unavailable."]},
            "metrics": {},
        }

    last_candle = _analyze_latest_candle(candles)
    spot = float(last_candle["close"])
    closes = [float(c["close"]) for c in candles]
    ema9 = _ema(closes, 9)[-1] if len(closes) >= 2 else spot
    ema20 = _ema(closes, 20)[-1] if len(closes) >= 2 else spot
    ema_bias = "BULLISH" if spot > ema9 > ema20 else ("BEARISH" if spot < ema9 < ema20 else "NEUTRAL")

    # Single / Double / Triple Candle patterns
    recent_patterns: List[Dict[str, Any]] = []
    try:
        from nifty_trader.features.candle_patterns import identify_candle_patterns
        all_pats = identify_candle_patterns(candles[-60:], timeframe=iv, trend_context=True)
        tail_times = {int(c["time"]) for c in candles[-3:]}
        recent_patterns = [p for p in all_pats if int(p.get("time", 0)) in tail_times]
        if not recent_patterns and all_pats:
            recent_patterns = all_pats[-1:]
    except Exception as ex:
        logger.debug("Pattern detection skipped: %s", ex)

    # CPR & S/R + POC + Option Chain
    cpr_current = None
    try:
        from nifty_trader.features.cpr_levels import calculate_cpr_with_levels
        cpr_res = calculate_cpr_with_levels(candles, timeframe=iv, cpr_period="auto")
        cpr_current = cpr_res.get("current")
    except Exception as ex:
        logger.debug("CPR calculation skipped: %s", ex)

    vp = _compute_volume_profile(candles)
    oc = _load_option_chain_summary(root, sym, spot)
    sr = _nearest_sr_levels(spot, cpr_current, vp, oc, sym)
    level_behavior = _analyze_level_behavior(candles, sr, sym)
    confluence = _analyze_pattern_confluence(recent_patterns, sr, level_behavior, sym)
    watch_levels = _build_watch_levels(sym, spot, sr, vp, oc)

    # Dow Theory trend
    trend_dir = "SIDEWAYS"
    trend_label = "Sideways / Consolidation"
    try:
        from nifty_trader.features.dow_theory import analyze_dow_theory
        dow = analyze_dow_theory(candles[-120:], pivot_window=3)
        raw_trend = str(dow.get("trend") or dow.get("bias") or "").upper()
        if "UP" in raw_trend or "BULL" in raw_trend:
            trend_dir, trend_label = "BULLISH", "Uptrend (Higher Highs / Higher Lows)"
        elif "DOWN" in raw_trend or "BEAR" in raw_trend:
            trend_dir, trend_label = "BEARISH", "Downtrend (Lower Highs / Lower Lows)"
    except Exception:
        if ema_bias in ("BULLISH", "BEARISH"):
            trend_dir, trend_label = ema_bias, f"{ema_bias.title()} (EMA structure)"

    # Bank Nifty & Contributors
    bn_info = _get_contributors_and_banknifty_status(root, sym, iv)

    # News & Sim
    extra = _get_news_and_sim_context(root)

    # Active Live Strategy: AG stratagy1 (RSI Pullback Snapback + 200 EMA)
    ag1 = {"name": "AG stratagy1", "active": True, "signal": "WAITING", "reason": "Evaluating live candles..."}
    try:
        from nifty_trader.strategies.custom_strategies.ag_strategy1 import evaluate_live_signal
        ag1 = evaluate_live_signal(candles, symbol=sym)
    except Exception as ex:
        logger.debug("AG stratagy1 live eval skipped: %s", ex)

    # Final Readiness
    readiness = _evaluate_readiness(
        sym, spot, trend_dir, ema_bias, last_candle, confluence, level_behavior, sr, vp, oc, bn_info
    )

    headline = f"{sym} @ {spot:,.2f} ({iv}) — {readiness['badge']}"
    oc_str = (
        f"PCR {oc['pcr']:.2f} | Call Wall {oc['max_call_oi_strike'] or 'N/A'} | Put Floor {oc['max_put_oi_strike'] or 'N/A'}"
        if oc.get("available") and oc.get("pcr") is not None
        else "Option chain snapshot offline"
    )
    wait_line = (
        f"**YES — Waiting Position.** Reason: {' '.join(readiness['wait_reasons'])}"
        if readiness.get("is_waiting")
        else "**NO — Active Setup Window!**"
    )

    summary_lines = [
        f"• **Status**: {wait_line}",
        f"• **AG stratagy1 (LIVE ACTIVE)**: **{ag1.get('signal', 'WAITING')}** — {ag1.get('reason', '')}",
        f"• **Level Action**: {level_behavior['description']}",
        f"• **Candle & Pattern ({last_candle['time_ist']})**: {last_candle['color']} ({last_candle['range_pts']} pts, Vol {last_candle['vol_ratio']:.2f}x). {confluence['message']}",
        f"• **Bank Nifty & Heavyweights**: {bn_info['summary_line']}",
        f"• **Trend & Value**: {trend_label} | EMA9 {ema9:,.1f} / EMA20 {ema20:,.1f} | POC {vp['poc']:.0f} ({'Above' if spot >= vp['poc'] else 'Below'}).",
        f"• **Options & News**: {oc_str} | News Mood: **{extra['news_sentiment']}**.",
        f"• **Watch for Buy Call**: {watch_levels['buy_call_watch']}",
        f"• **Watch for Buy Put**: {watch_levels['buy_put_watch']}",
        f"• **Game Plan**: {readiness['action_note']}",
    ]

    # Clean TTS radio-commentator narration (explicitly using "Buy Call" / "Buy Put")
    spoken = [
        f"{now_ist.strftime('%I:%M %p')} live update for {sym} on the {iv} chart. Price is at {spot:.0f}.",
        level_behavior["description"],
        confluence["message"],
    ]
    if bn_info.get("available"):
        spoken.append(
            f"Bank Nifty is {bn_info['bn_bias'].lower()} at {bn_info['bn_total_pts']:+.0f} points, "
            f"with {bn_info['advances']} stocks advancing and {bn_info['declines']} declining."
        )
    if ag1.get("signal") in ("BUY CALL", "BUY PUT"):
        spoken.append(f"Alert from AG stratagy1! {ag1.get('reason', '')}")
    if readiness.get("is_waiting"):
        why = readiness["wait_reasons"][0] if readiness.get("wait_reasons") else "signals are mixed."
        spoken.append(f"Right now we are in a waiting position because {why}")
        ns, nr = sr.get("nearest_support"), sr.get("nearest_resistance")
        if ns and nr:
            spoken.append(
                f"Watch {ns['name']} at {ns['price']:.0f} for a Buy Call bounce, "
                f"or {nr['name']} at {nr['price']:.0f} for a Buy Put rejection."
            )
    elif readiness["direction"] == "BUY_CALL":
        spoken.append(f"Get ready to Buy Call! {readiness['action_note']}")
    elif readiness["direction"] == "BUY_PUT":
        spoken.append(f"Get ready to Buy Put! {readiness['action_note']}")

    return {
        "status": "ok",
        "symbol": sym,
        "interval": iv,
        "interval_sec": _interval_seconds(iv),
        "timestamp_ist": now_ist.strftime("%H:%M:%S IST"),
        "data_source": data_source,
        "headline": headline,
        "summary_text": "\n".join(summary_lines),
        "narration_text": " ".join(spoken),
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
                {"name": p.get("name") or p.get("id"), "category": p.get("category") or p.get("type"), "sentiment": p.get("sentiment") or p.get("bias"), "description": p.get("description", "")}
                for p in recent_patterns[-3:]
            ],
            "confluence": confluence,
            "level_behavior": level_behavior,
            "watch_levels": watch_levels,
            "sr": sr,
            "volume_profile": vp,
            "option_chain": oc,
            "banknifty_contributors": bn_info,
            "ag_strategy1": ag1,
            "news_sentiment": extra["news_sentiment"],
            "top_news": extra["top_news"],
            "active_positions": extra["active_positions"],
            "daily_pnl": extra["daily_pnl"],
        },
    }


def _strip_for_tts(text: str) -> str:
    clean = re.sub(r"[*_`#>]+", "", text)
    return re.sub(r"\s+", " ", clean).strip()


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
    lb = m.get("level_behavior") or {}
    conf = m.get("confluence") or {}
    wl = m.get("watch_levels") or {}
    bn = m.get("banknifty_contributors") or {}
    ag1 = m.get("ag_strategy1") or {}

    if any(k in q for k in ("ag strat", "ag1", "strategy1", "stratagy1", "rsi pullback")):
        return (
            f"AG stratagy1 is currently ACTIVE in live market monitoring. "
            f"Signal right now is {ag1.get('signal', 'WAITING')}. "
            f"{ag1.get('reason', '')}"
        )

    if any(k in q for k in ("bank", "contrib", "hdfc", "icici", "sbi", "heavy", "leader", "dragger")):
        if bn.get("available"):
            lead = ", ".join(f"{x['symbol']} {x['chg_pct']:+.2f}%" for x in (bn.get("top_gainers") or [])[:3])
            drag = ", ".join(f"{x['symbol']} {x['chg_pct']:+.2f}%" for x in (bn.get("top_draggers") or [])[:3])
            return (
                f"Right now {bn.get('summary_line')} "
                f"Top gainers are {lead or 'none'}. Top draggers are {drag or 'none'}. "
                f"Overall Bank Nifty bias is {bn.get('bn_bias')}."
            )
        return "Live Bank Nifty and contributor data is temporarily unavailable."

    if any(k in q for k in ("why wait", "waiting", "boar", "bor", "no trade", "when trade")):
        reasons = r.get("wait_reasons") or []
        if not r.get("is_waiting"):
            return f"We are NOT waiting right now — status is {r.get('badge')}. {r.get('action_note', '')}"
        joined = " ".join(f"{i+1}. {txt}" for i, txt in enumerate(reasons))
        return f"We are in a waiting position on {sym} at {spot:.0f}. Reasons: {joined} {wl.get('buy_call_watch', '')} {wl.get('buy_put_watch', '')}"

    if any(k in q for k in ("break", "respect", "revers", "toward", "level", "support", "resistance", "cpr", "pivot")):
        ns, nr = sr.get("nearest_support"), sr.get("nearest_resistance")
        return (
            f"{lb.get('description', '')} "
            f"Zone status: {sr.get('zone_status')}. "
            f"Nearest support is {ns['name']} at {ns['price']:.0f} ({ns['dist']:.0f} pts below). "
            f"Nearest resistance is {nr['name']} at {nr['price']:.0f} ({nr['dist']:.0f} pts above). "
            f"Session POC is {vp.get('poc', 0):.0f}."
        )

    if any(k in q for k in ("candle", "pattern", "wick", "hammer", "star", "doji", "engulf", "confirm")):
        return (
            f"Latest candle at {lc.get('time_ist', 'now')} is {lc.get('color')} with range {lc.get('range_pts')} pts "
            f"(upper wick {lc.get('upper_wick_pct')}%, lower wick {lc.get('lower_wick_pct')}%, volume {lc.get('vol_ratio')}x). "
            f"{conf.get('message', '')}"
        )

    if any(k in q for k in ("call", "put", "ce", "pe", "buy", "trade", "plan", "entry", "opportun", "strike")):
        return (
            f"Current status: {r.get('badge')}. Bull score {r.get('bull_score', 0)} vs Bear score {r.get('bear_score', 0)}. "
            f"{r.get('action_note', '')} "
            f"Buy Call watch: {wl.get('buy_call_watch', '')} "
            f"Buy Put watch: {wl.get('buy_put_watch', '')}"
        )

    if any(k in q for k in ("oi", "pcr", "option", "wall", "floor", "news")):
        if oc.get("available"):
            return f"PCR is {oc.get('pcr')}. Max Call OI resistance wall is {oc.get('max_call_oi_strike')}, Max Put OI support floor is {oc.get('max_put_oi_strike')}. News sentiment is {m.get('news_sentiment', 'NEUTRAL')}."
        return f"Option chain snapshot is offline. News sentiment is {m.get('news_sentiment', 'NEUTRAL')}."

    return snap.get("narration_text", f"{sym} is trading at {spot:.0f}.")


def answer_commentary_question(
    question: str,
    symbol: str = "NIFTY",
    interval: str = "5m",
    snapshot: Optional[Dict[str, Any]] = None,
    history: Optional[List[Dict[str, str]]] = None,
    root_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    q = (question or "").strip()
    if not q:
        return {"status": "error", "message": "Please ask a question."}

    snap = snapshot if (snapshot and snapshot.get("metrics")) else generate_market_commentary(symbol, interval, root_dir)
    now_ist = datetime.now(IST).strftime("%H:%M:%S IST")

    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if gemini_key:
        try:
            sys_prompt = (
                "You are a lively, friendly, expert Indian stock market radio commentator sitting beside a NIFTY/BANKNIFTY options trader "
                "so their trading session is never boring. ALWAYS use the exact terms 'Buy Call' and 'Buy Put' (never just CE/PE alone). "
                "Answer in 3 to 6 crisp, natural spoken sentences citing exact numbers: level breaks/respects/reversals, single/combined candle pattern "
                "confluence at support/resistance, Bank Nifty & top contributors, why we are waiting (if waiting), and exact Buy Call / Buy Put trigger levels. "
                "No markdown tables, no excessive emojis, easy to read aloud via TTS.\n\n"
                f"LIVE SNAPSHOT ({snap.get('symbol')} {snap.get('interval')}):\n"
                f"Headline: {snap.get('headline')}\n"
                f"Summary:\n{snap.get('summary_text')}\n"
                f"Metrics JSON: {json.dumps(snap.get('metrics', {}), default=str)[:4500]}"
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
