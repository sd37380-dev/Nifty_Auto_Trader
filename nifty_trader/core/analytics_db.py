"""
Unified local SQLite + Supabase dual-persistence store for market analytics:
- Futures OHLC bars (5m/15m/1d with volume, OI, VWAP)
- Daily CPR & classic pivot levels
- Option Chain & OI snapshots
- Paper & real trade logs + daily Profit & Loss summary
- Liquidity Radar snapshots
- Reaction Zones
"""

from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))


class MarketAnalyticsDB:
    """Dual-writes analytics tables to local SQLite (`data/market/market_analytics.db`) and Supabase."""

    def __init__(self, root_dir: Optional[Path] = None):
        self.root_dir = root_dir or Path(__file__).resolve().parent.parent.parent
        self.data_dir = self.root_dir / "data" / "market"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "market_analytics.db"
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            with conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS futures_ohlc_bars (
                        symbol TEXT NOT NULL,
                        timeframe TEXT NOT NULL,
                        bar_time_ist TEXT NOT NULL,
                        bar_epoch INTEGER NOT NULL,
                        open REAL NOT NULL,
                        high REAL NOT NULL,
                        low REAL NOT NULL,
                        close REAL NOT NULL,
                        volume INTEGER DEFAULT 0,
                        oi INTEGER DEFAULT 0,
                        vwap REAL DEFAULT 0.0,
                        created_at TEXT NOT NULL,
                        PRIMARY KEY (symbol, timeframe, bar_time_ist)
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS cpr_pivot_levels (
                        date TEXT NOT NULL,
                        symbol TEXT NOT NULL,
                        pivot REAL NOT NULL,
                        tc REAL NOT NULL,
                        bc REAL NOT NULL,
                        cpr_width REAL DEFAULT 0.0,
                        cpr_type TEXT DEFAULT 'AVERAGE',
                        r1 REAL DEFAULT 0.0,
                        r2 REAL DEFAULT 0.0,
                        r3 REAL DEFAULT 0.0,
                        s1 REAL DEFAULT 0.0,
                        s2 REAL DEFAULT 0.0,
                        s3 REAL DEFAULT 0.0,
                        pdh REAL DEFAULT 0.0,
                        pdl REAL DEFAULT 0.0,
                        pdc REAL DEFAULT 0.0,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY (date, symbol)
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS oi_snapshots (
                        snapshot_id TEXT PRIMARY KEY,
                        timestamp_ist TEXT NOT NULL,
                        symbol TEXT NOT NULL,
                        expiry TEXT DEFAULT '',
                        spot_price REAL DEFAULT 0.0,
                        futures_oi INTEGER DEFAULT 0,
                        futures_oi_change_pct REAL DEFAULT 0.0,
                        futures_buildup TEXT DEFAULT '',
                        total_ce_oi INTEGER DEFAULT 0,
                        total_pe_oi INTEGER DEFAULT 0,
                        pcr REAL DEFAULT 0.0,
                        max_call_oi_strike REAL DEFAULT 0.0,
                        max_put_oi_strike REAL DEFAULT 0.0,
                        max_pain REAL DEFAULT 0.0,
                        created_at TEXT NOT NULL
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS real_trade_logs (
                        trade_id TEXT PRIMARY KEY,
                        order_id TEXT DEFAULT '',
                        broker TEXT DEFAULT 'DHAN',
                        mode TEXT DEFAULT 'REAL',
                        symbol TEXT NOT NULL,
                        strike INTEGER DEFAULT 0,
                        option_type TEXT DEFAULT '',
                        action TEXT DEFAULT 'BUY',
                        lots INTEGER DEFAULT 1,
                        qty INTEGER DEFAULT 0,
                        entry_time TEXT NOT NULL,
                        exit_time TEXT DEFAULT '',
                        entry_price REAL DEFAULT 0.0,
                        exit_price REAL DEFAULT 0.0,
                        exit_reason TEXT DEFAULT '',
                        gross_pnl REAL DEFAULT 0.0,
                        charges REAL DEFAULT 0.0,
                        net_pnl REAL DEFAULT 0.0,
                        status TEXT DEFAULT 'OPEN',
                        notes TEXT DEFAULT '',
                        created_at TEXT NOT NULL
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS pnl_summary (
                        date TEXT NOT NULL,
                        mode TEXT NOT NULL,
                        symbol TEXT NOT NULL,
                        total_trades INTEGER DEFAULT 0,
                        winning_trades INTEGER DEFAULT 0,
                        losing_trades INTEGER DEFAULT 0,
                        gross_pnl REAL DEFAULT 0.0,
                        total_charges REAL DEFAULT 0.0,
                        net_pnl REAL DEFAULT 0.0,
                        win_rate REAL DEFAULT 0.0,
                        max_drawdown REAL DEFAULT 0.0,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY (date, mode, symbol)
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS liquidity_radar_snapshots (
                        snapshot_id TEXT PRIMARY KEY,
                        timestamp_ist TEXT NOT NULL,
                        symbol TEXT NOT NULL,
                        spot_price REAL DEFAULT 0.0,
                        futures_price REAL DEFAULT 0.0,
                        verdict TEXT DEFAULT '',
                        liquidity_score REAL DEFAULT 0.0,
                        sweep_zones TEXT DEFAULT '[]',
                        payload TEXT DEFAULT '{}',
                        created_at TEXT NOT NULL
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS reaction_zones (
                        zone_id TEXT PRIMARY KEY,
                        timestamp_ist TEXT NOT NULL,
                        symbol TEXT NOT NULL,
                        timeframe TEXT DEFAULT '5m',
                        zone_type TEXT NOT NULL,
                        low_price REAL NOT NULL,
                        high_price REAL NOT NULL,
                        mid_price REAL DEFAULT 0.0,
                        strength REAL DEFAULT 0.0,
                        touch_count INTEGER DEFAULT 0,
                        status TEXT DEFAULT 'ACTIVE',
                        payload TEXT DEFAULT '{}',
                        updated_at TEXT NOT NULL
                    )
                """)
        finally:
            conn.close()

    def _supa(self):
        try:
            from nifty_trader.core.supabase_adapter import get_supabase_adapter
            return get_supabase_adapter(self.root_dir)
        except Exception:
            return None

    def save_futures_ohlc_bars(self, bars: List[Dict[str, Any]]) -> int:
        if not bars:
            return 0
        now_iso = datetime.now(timezone.utc).isoformat()
        conn = sqlite3.connect(str(self.db_path))
        try:
            with conn:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO futures_ohlc_bars
                    (symbol, timeframe, bar_time_ist, bar_epoch, open, high, low, close, volume, oi, vwap, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            str(b.get("symbol", "")),
                            str(b.get("timeframe", "5m")),
                            str(b.get("bar_time_ist", "")),
                            int(b.get("bar_epoch", 0)),
                            float(b.get("open", 0.0)),
                            float(b.get("high", 0.0)),
                            float(b.get("low", 0.0)),
                            float(b.get("close", 0.0)),
                            int(b.get("volume", 0)),
                            int(b.get("oi", 0)),
                            float(b.get("vwap", 0.0)),
                            now_iso,
                        )
                        for b in bars
                    ],
                )
        finally:
            conn.close()
        supa = self._supa()
        if supa:
            supa.sync_futures_ohlc_bars(bars)
        return len(bars)

    def save_cpr_pivot_levels(self, level: Dict[str, Any]) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        conn = sqlite3.connect(str(self.db_path))
        try:
            with conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO cpr_pivot_levels
                    (date, symbol, pivot, tc, bc, cpr_width, cpr_type, r1, r2, r3, s1, s2, s3, pdh, pdl, pdc, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(level.get("date", "")),
                        str(level.get("symbol", "")),
                        float(level.get("pivot", 0.0)),
                        float(level.get("tc", 0.0)),
                        float(level.get("bc", 0.0)),
                        float(level.get("cpr_width", 0.0)),
                        str(level.get("cpr_type", "AVERAGE")),
                        float(level.get("r1", 0.0)),
                        float(level.get("r2", 0.0)),
                        float(level.get("r3", 0.0)),
                        float(level.get("s1", 0.0)),
                        float(level.get("s2", 0.0)),
                        float(level.get("s3", 0.0)),
                        float(level.get("pdh", 0.0)),
                        float(level.get("pdl", 0.0)),
                        float(level.get("pdc", 0.0)),
                        now_iso,
                    ),
                )
        finally:
            conn.close()
        supa = self._supa()
        if supa:
            supa.sync_cpr_pivot_levels(level)

    def save_oi_snapshot(self, snap: Dict[str, Any]) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        conn = sqlite3.connect(str(self.db_path))
        try:
            with conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO oi_snapshots
                    (snapshot_id, timestamp_ist, symbol, expiry, spot_price, futures_oi, futures_oi_change_pct,
                     futures_buildup, total_ce_oi, total_pe_oi, pcr, max_call_oi_strike, max_put_oi_strike, max_pain, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(snap.get("snapshot_id", "")),
                        str(snap.get("timestamp_ist", "")),
                        str(snap.get("symbol", "")),
                        str(snap.get("expiry", "")),
                        float(snap.get("spot_price", 0.0)),
                        int(snap.get("futures_oi", 0)),
                        float(snap.get("futures_oi_change_pct", 0.0)),
                        str(snap.get("futures_buildup", "")),
                        int(snap.get("total_ce_oi", 0)),
                        int(snap.get("total_pe_oi", 0)),
                        float(snap.get("pcr", 0.0)),
                        float(snap.get("max_call_oi_strike", 0.0)),
                        float(snap.get("max_put_oi_strike", 0.0)),
                        float(snap.get("max_pain", 0.0)),
                        now_iso,
                    ),
                )
        finally:
            conn.close()
        supa = self._supa()
        if supa:
            supa.sync_oi_snapshot(snap)

    def save_real_trade_log(self, trade: Dict[str, Any]) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        conn = sqlite3.connect(str(self.db_path))
        try:
            with conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO real_trade_logs
                    (trade_id, order_id, broker, mode, symbol, strike, option_type, action, lots, qty,
                     entry_time, exit_time, entry_price, exit_price, exit_reason, gross_pnl, charges, net_pnl, status, notes, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(trade.get("trade_id", "")),
                        str(trade.get("order_id", "")),
                        str(trade.get("broker", "DHAN")),
                        str(trade.get("mode", "REAL")),
                        str(trade.get("symbol", "")),
                        int(trade.get("strike", 0)),
                        str(trade.get("option_type", "")),
                        str(trade.get("action", "BUY")),
                        int(trade.get("lots", 1)),
                        int(trade.get("qty", 0)),
                        str(trade.get("entry_time", "")),
                        str(trade.get("exit_time", "")),
                        float(trade.get("entry_price", 0.0)),
                        float(trade.get("exit_price", 0.0)),
                        str(trade.get("exit_reason", "")),
                        float(trade.get("gross_pnl", 0.0)),
                        float(trade.get("charges", 0.0)),
                        float(trade.get("net_pnl", 0.0)),
                        str(trade.get("status", "OPEN")),
                        str(trade.get("notes", "")),
                        now_iso,
                    ),
                )
        finally:
            conn.close()
        supa = self._supa()
        if supa:
            supa.sync_real_trade_log(trade)

    def save_pnl_summary(self, summary: Dict[str, Any]) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        conn = sqlite3.connect(str(self.db_path))
        try:
            with conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO pnl_summary
                    (date, mode, symbol, total_trades, winning_trades, losing_trades,
                     gross_pnl, total_charges, net_pnl, win_rate, max_drawdown, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(summary.get("date", "")),
                        str(summary.get("mode", "PAPER")),
                        str(summary.get("symbol", "ALL")),
                        int(summary.get("total_trades", 0)),
                        int(summary.get("winning_trades", 0)),
                        int(summary.get("losing_trades", 0)),
                        float(summary.get("gross_pnl", 0.0)),
                        float(summary.get("total_charges", 0.0)),
                        float(summary.get("net_pnl", 0.0)),
                        float(summary.get("win_rate", 0.0)),
                        float(summary.get("max_drawdown", 0.0)),
                        now_iso,
                    ),
                )
        finally:
            conn.close()
        supa = self._supa()
        if supa:
            supa.sync_pnl_summary(summary)

    def save_liquidity_radar_snapshot(self, snap: Dict[str, Any]) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        conn = sqlite3.connect(str(self.db_path))
        try:
            with conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO liquidity_radar_snapshots
                    (snapshot_id, timestamp_ist, symbol, spot_price, futures_price, verdict,
                     liquidity_score, sweep_zones, payload, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(snap.get("snapshot_id", "")),
                        str(snap.get("timestamp_ist", "")),
                        str(snap.get("symbol", "")),
                        float(snap.get("spot_price", 0.0)),
                        float(snap.get("futures_price", 0.0)),
                        str(snap.get("verdict", "")),
                        float(snap.get("liquidity_score", 0.0)),
                        json.dumps(snap.get("sweep_zones", [])),
                        json.dumps(snap.get("payload", {})),
                        now_iso,
                    ),
                )
        finally:
            conn.close()
        supa = self._supa()
        if supa:
            supa.sync_liquidity_radar_snapshot(snap)

    def save_reaction_zone(self, zone: Dict[str, Any]) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        conn = sqlite3.connect(str(self.db_path))
        try:
            with conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO reaction_zones
                    (zone_id, timestamp_ist, symbol, timeframe, zone_type, low_price, high_price,
                     mid_price, strength, touch_count, status, payload, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(zone.get("zone_id", "")),
                        str(zone.get("timestamp_ist", "")),
                        str(zone.get("symbol", "")),
                        str(zone.get("timeframe", "5m")),
                        str(zone.get("zone_type", "")),
                        float(zone.get("low_price", 0.0)),
                        float(zone.get("high_price", 0.0)),
                        float(zone.get("mid_price", 0.0)),
                        float(zone.get("strength", 0.0)),
                        int(zone.get("touch_count", 0)),
                        str(zone.get("status", "ACTIVE")),
                        json.dumps(zone.get("payload", {})),
                        now_iso,
                    ),
                )
        finally:
            conn.close()
        supa = self._supa()
        if supa:
            supa.sync_reaction_zone(zone)

    def snapshot_current_market_analytics(self) -> Dict[str, int]:
        """Pulls live Futures OHLC, CPR/Pivots, OI, Paper P&L, and Liquidity Radar/Reaction Zones into local DB + Supabase."""
        counts: Dict[str, int] = {
            "futures_ohlc_bars": 0,
            "cpr_pivot_levels": 0,
            "oi_snapshots": 0,
            "pnl_summary": 0,
            "liquidity_radar_snapshots": 0,
            "reaction_zones": 0,
        }
        now_ist = datetime.now(IST)
        today_str = now_ist.strftime("%Y-%m-%d")
        ts_ist = now_ist.strftime("%Y-%m-%d %H:%M:%S IST")

        # 1. Futures OHLC bars, CPR/Pivot levels, and OI snapshots from DhanFuturesService
        try:
            from nifty_trader.market_data.dhan_futures_service import get_dhan_futures_service
            fut_svc = get_dhan_futures_service()
            if fut_svc.is_configured:
                telem = fut_svc.get_futures_telemetry(force_refresh=False)
                for key, sym_label in (("nifty", "NIFTY_FUT"), ("bank", "BANKNIFTY_FUT")):
                    ft = telem.get(key) or {}
                    # 1a. Futures 5m OHLC bars
                    res_5m = fut_svc.fetch_dhan_candles(sym_label, interval="5m", range_str="5d")
                    raw_bars = (res_5m or {}).get("candles") or []
                    bars_to_save = []
                    for c in raw_bars[-150:]:
                        ep = int(c["time"])
                        bars_to_save.append({
                            "symbol": sym_label,
                            "timeframe": "5m",
                            "bar_time_ist": datetime.fromtimestamp(ep, tz=IST).strftime("%Y-%m-%d %H:%M:%S IST"),
                            "bar_epoch": ep,
                            "open": float(c["open"]),
                            "high": float(c["high"]),
                            "low": float(c["low"]),
                            "close": float(c["close"]),
                            "volume": int(c.get("volume") or 0),
                            "oi": int(c.get("oi") or 0),
                            "vwap": float(ft.get("fut_vwap") or 0.0),
                        })
                    counts["futures_ohlc_bars"] += self.save_futures_ohlc_bars(bars_to_save)

                    # 1b. CPR & Pivot levels
                    piv = ft.get("pivots") or {}
                    pp = float(piv.get("pp") or piv.get("pivot") or ft.get("pivot") or 0.0)
                    pdh = float(piv.get("pdh") or ft.get("pdh") or 0.0)
                    pdl = float(piv.get("pdl") or ft.get("pdl") or 0.0)
                    pdc = float(piv.get("pdc") or ft.get("pdc") or ft.get("fut_prev_close") or 0.0)
                    if pp <= 0 and pdh > 0 and pdl > 0 and pdc > 0:
                        pp = round((pdh + pdl + pdc) / 3.0, 2)
                    bc = float(piv.get("bc") or (round((pdh + pdl) / 2.0, 2) if pdh > 0 and pdl > 0 else pp))
                    tc = float(piv.get("tc") or round((pp - bc) + pp, 2))
                    if bc > tc:
                        bc, tc = tc, bc
                    cpr_w = round(abs(tc - bc), 2)
                    cpr_t = "NARROW" if (pp > 0 and cpr_w / pp * 100 < 0.25) else ("WIDE" if (pp > 0 and cpr_w / pp * 100 > 0.6) else "AVERAGE")
                    if pp > 0:
                        self.save_cpr_pivot_levels({
                            "date": today_str,
                            "symbol": sym_label,
                            "pivot": pp,
                            "tc": tc,
                            "bc": bc,
                            "cpr_width": cpr_w,
                            "cpr_type": cpr_t,
                            "r1": float(piv.get("r1") or round(2 * pp - pdl, 2)),
                            "r2": float(piv.get("r2") or round(pp + (pdh - pdl), 2)),
                            "r3": float(piv.get("r3") or round(pdh + 2 * (pp - pdl), 2)),
                            "s1": float(piv.get("s1") or round(2 * pp - pdh, 2)),
                            "s2": float(piv.get("s2") or round(pp - (pdh - pdl), 2)),
                            "s3": float(piv.get("s3") or round(pdl - 2 * (pdh - pp), 2)),
                            "pdh": pdh,
                            "pdl": pdl,
                            "pdc": pdc,
                        })
                        counts["cpr_pivot_levels"] += 1

                    # 1c. Dedicated OI snapshot
                    self.save_oi_snapshot({
                        "snapshot_id": f"{sym_label}_{now_ist.strftime('%Y%m%d_%H%M%S')}",
                        "timestamp_ist": ts_ist,
                        "symbol": sym_label,
                        "expiry": "",
                        "spot_price": float(ft.get("spot_price") or 0.0),
                        "futures_oi": int(ft.get("fut_oi") or 0),
                        "futures_oi_change_pct": float(ft.get("oi_change_pct") or 0.0),
                        "futures_buildup": str(ft.get("buildup") or ""),
                        "total_ce_oi": 0,
                        "total_pe_oi": 0,
                        "pcr": 0.0,
                        "max_call_oi_strike": 0.0,
                        "max_put_oi_strike": 0.0,
                        "max_pain": 0.0,
                    })
                    counts["oi_snapshots"] += 1
        except Exception as e:
            logger.debug("Futures/CPR/OI snapshot notice: %s", e)

        # 2. Paper Profit & Loss summary from simulator_live.db
        try:
            sim_db = self.root_dir / "data" / "paper_trading" / "simulator_live.db"
            if sim_db.exists():
                sc = sqlite3.connect(str(sim_db))
                sc.row_factory = sqlite3.Row
                rows = sc.execute("SELECT * FROM sim_trades").fetchall()
                sc.close()
                total = len(rows)
                wins = sum(1 for r in rows if float(r["net_pnl"] or 0) > 0)
                losses = sum(1 for r in rows if float(r["net_pnl"] or 0) < 0)
                gross = round(sum(float(r["gross_pnl"] or 0) for r in rows), 2)
                chg = round(sum(float(r["total_charges"] or 0) for r in rows), 2)
                net = round(sum(float(r["net_pnl"] or 0) for r in rows), 2)
                wr = round((wins / total) * 100.0, 2) if total > 0 else 0.0
                self.save_pnl_summary({
                    "date": today_str,
                    "mode": "PAPER",
                    "symbol": "ALL",
                    "total_trades": total,
                    "winning_trades": wins,
                    "losing_trades": losses,
                    "gross_pnl": gross,
                    "total_charges": chg,
                    "net_pnl": net,
                    "win_rate": wr,
                    "max_drawdown": 0.0,
                })
                counts["pnl_summary"] += 1
        except Exception as e:
            logger.debug("PnL summary snapshot notice: %s", e)

        # 3. Liquidity Radar snapshot from local prediction log DB if available
        try:
            liq_db = self.root_dir / "data" / "market" / "liquidity_prediction_log.db"
            if liq_db.exists():
                lc = sqlite3.connect(str(liq_db))
                lc.row_factory = sqlite3.Row
                tbls = [r[0] for r in lc.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
                for t in tbls[:1]:
                    r = lc.execute(f"SELECT * FROM {t} ORDER BY rowid DESC LIMIT 1").fetchone()
                    if r:
                        d = dict(r)
                        self.save_liquidity_radar_snapshot({
                            "snapshot_id": f"liq_{now_ist.strftime('%Y%m%d_%H%M%S')}",
                            "timestamp_ist": ts_ist,
                            "symbol": str(d.get("symbol") or "NIFTY"),
                            "spot_price": float(d.get("spot_price") or 0.0),
                            "futures_price": float(d.get("futures_price") or 0.0),
                            "verdict": str(d.get("verdict") or d.get("prediction") or ""),
                            "liquidity_score": float(d.get("score") or d.get("confidence") or 0.0),
                            "sweep_zones": [],
                            "payload": d,
                        })
                        counts["liquidity_radar_snapshots"] += 1
                lc.close()
        except Exception as e:
            logger.debug("Liquidity radar snapshot notice: %s", e)

        return counts


def get_market_analytics_db(root_dir: Optional[Path] = None) -> MarketAnalyticsDB:
    return MarketAnalyticsDB(root_dir=root_dir)
