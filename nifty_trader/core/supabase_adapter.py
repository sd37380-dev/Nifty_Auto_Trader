"""
Supabase Cloud Database Adapter for NIFTY Autonomous Trader.

Features:
1. Native Supabase PostgreSQL REST integration using standard HTTP (httpx).
   - Zero compilation or heavy C-extension dependencies (no psycopg2 compilation issues).
   - Direct PostgREST access via SUPABASE_URL and SUPABASE_KEY.
2. Supports Dual-Persistence & Cloud Hydration:
   - When running on Render (ephemeral container filesystem), automatically syncs
     and hydrates local SQLite databases from Supabase on startup.
   - Dual writes: persist immediately to local SQLite for microsecond latency,
     and syncs to Supabase cloud in non-blocking background threads.
3. Supported Tables:
   - market_news (Financial news, category, sentiment, NIFTY market effects)
   - nse_spot_data (5-minute multi-instrument spot telemetry: NIFTY, BANKNIFTY, GIFT)
   - paper_trades (Completed option simulator and paper trading audits)
   - active_positions (Real-time option positions with MTM P&L)
   - level_triggers (Custom breakout/breakdown level triggers)
   - brain_history (Gemini AI Brain reasoning evaluations)
"""

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional
import httpx

logger = logging.getLogger(__name__)


class SupabaseAdapter:
    """
    Manages communication, data persistence, and cloud synchronization
    with Supabase PostgreSQL via PostgREST REST API.
    """

    _instance: Optional["SupabaseAdapter"] = None
    _lock = threading.Lock()

    @classmethod
    def get_instance(cls, root_dir: Optional[Path] = None) -> "SupabaseAdapter":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls(root_dir=root_dir)
        return cls._instance

    def __init__(self, root_dir: Optional[Path] = None):
        self.root_dir = root_dir or Path(__file__).resolve().parent.parent.parent
        if not (os.environ.get("SUPABASE_URL") and (
            os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
            or os.environ.get("SUPABASE_KEY")
            or os.environ.get("SUPABASE_ANON_KEY")
        )):
            for env_path in (self.root_dir / ".env", self.root_dir.parent / ".env"):
                if env_path.exists():
                    try:
                        from dotenv import load_dotenv
                        load_dotenv(env_path, override=False)
                        break
                    except Exception:
                        pass
        self.supabase_url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
        self.supabase_key = (
            os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
            or os.environ.get("SUPABASE_KEY", "")
            or os.environ.get("SUPABASE_ANON_KEY", "")
        ).strip()
        self.is_enabled = bool(self.supabase_url and self.supabase_key)
        self.is_configured = self.is_enabled

        self._client: Optional[httpx.Client] = None
        if self.is_enabled:
            self._client = httpx.Client(
                base_url=f"{self.supabase_url}/rest/v1",
                headers={
                    "apikey": self.supabase_key,
                    "Authorization": f"Bearer {self.supabase_key}",
                    "Content-Type": "application/json",
                    "Prefer": "return=minimal,resolution=merge-duplicates",
                },
                timeout=10.0,
            )
            logger.info("Supabase cloud database adapter ENABLED (Target: %s)", self.supabase_url)
        else:
            logger.info("Supabase credentials not configured; operating in local SQLite mode.")

    def get_status(self) -> Dict[str, Any]:
        """Returns the current connection and sync status of Supabase."""
        if not self.is_enabled:
            return {
                "enabled": False,
                "configured": False,
                "connected": False,
                "mode": "LOCAL_SQLITE",
                "message": "Local SQLite storage active. Configure SUPABASE_URL and SUPABASE_KEY to enable cloud sync.",
            }

        connected = False
        error_msg = None
        try:
            # Ping Supabase REST API (head request on news or root)
            r = self._client.get("/market_news?limit=1", headers={"Prefer": "count=exact"})
            connected = (r.status_code in (200, 206))
            if not connected and r.status_code == 404:
                # Table might not be created yet, but connection is alive
                connected = True
                error_msg = "Connected to Supabase, but tables not yet created. Run supabase_schema.sql in SQL Editor."
        except Exception as e:
            error_msg = str(e)

        return {
            "enabled": True,
            "configured": True,
            "connected": connected,
            "mode": "SUPABASE_CLOUD",
            "url": self.supabase_url,
            "message": error_msg or "Connected to Supabase Cloud PostgreSQL.",
            "separate_databases": {
                "tick_data": "data/market/market_ticks.db",
                "option_chain": "data/market/option_chain.db",
                "spot_telemetry": "data/market/nse_spot_data.db",
            },
        }

    def _async_post(self, table: str, payload: Dict[str, Any], upsert: bool = True) -> None:
        """Executes non-blocking background post to Supabase."""
        if not self.is_enabled or not self._client:
            return

        def _worker():
            try:
                headers = {"Prefer": "resolution=merge-duplicates"} if upsert else {}
                resp = self._client.post(f"/{table}", json=payload, headers=headers)
                if resp.status_code not in (200, 201, 204):
                    logger.debug("Supabase post error for %s (%d): %s", table, resp.status_code, resp.text)
            except Exception as ex:
                logger.debug("Supabase async write failed for %s: %s", table, ex)

        threading.Thread(target=_worker, daemon=True, name=f"SupabaseWriter-{table}").start()

    # -------------------------------------------------------------------------
    # 1. Market News Sync
    # -------------------------------------------------------------------------
    def sync_news_item(self, item: Dict[str, Any]) -> None:
        """Upserts a market news item to Supabase."""
        clean = {
            "id": str(item.get("id")),
            "title": str(item.get("title", "")),
            "summary": str(item.get("summary", "")),
            "source": str(item.get("source", "Market Wire")),
            "category": str(item.get("category", "MARKET_IMPACT")),
            "impact_type": str(item.get("impact_type", "NEUTRAL")),
            "impact_score": int(item.get("impact_score", 3)),
            "market_effect": str(item.get("market_effect", "")),
            "is_important": int(item.get("is_important", 0)),
            "url": str(item.get("url", "")),
            "published_at": str(item.get("published_at", "")),
            "created_at": str(item.get("created_at", datetime.now(timezone.utc).isoformat())),
        }
        self._async_post("market_news", clean, upsert=True)

    def fetch_news_from_cloud(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Fetches latest news from Supabase cloud store."""
        if not self.is_enabled or not self._client:
            return []
        try:
            resp = self._client.get(f"/market_news?order=published_at.desc&limit={limit}")
            if resp.status_code == 200:
                return resp.json()
        except Exception as e:
            logger.debug("Failed to fetch news from Supabase: %s", e)
        return []

    # -------------------------------------------------------------------------
    # 2. NSE Spot Telemetry Sync
    # -------------------------------------------------------------------------
    def sync_spot_record(self, record: Dict[str, Any]) -> None:
        """Upserts spot & futures telemetry record (with volume, delta, open/close VWAP) to Supabase."""
        clean = {
            "timestamp_ist": str(record.get("timestamp_ist", "")),
            "timestamp_utc": str(record.get("timestamp_utc", "")),
            "symbol": str(record.get("symbol", "")),
            "spot_price": float(record.get("spot_price", 0.0)),
            "day_open": float(record.get("day_open", 0.0)),
            "day_high": float(record.get("day_high", 0.0)),
            "day_low": float(record.get("day_low", 0.0)),
            "day_close": float(record.get("day_close", 0.0)),
            "previous_close": float(record.get("previous_close", 0.0)),
            "change_pts": float(record.get("change_pts", 0.0)),
            "change_pct": float(record.get("change_pct", 0.0)),
            "volume": int(record.get("volume", 0)),
            "pdh": float(record.get("pdh", 0.0)),
            "pdl": float(record.get("pdl", 0.0)),
            "r1": float(record.get("r1", 0.0)),
            "r2": float(record.get("r2", 0.0)),
            "s1": float(record.get("s1", 0.0)),
            "s2": float(record.get("s2", 0.0)),
            "pivot": float(record.get("pivot", 0.0)),
            "futures_price": float(record.get("futures_price", 0.0)),
            "futures_open": float(record.get("futures_open", 0.0)),
            "futures_high": float(record.get("futures_high", 0.0)),
            "futures_low": float(record.get("futures_low", 0.0)),
            "futures_close": float(record.get("futures_close", 0.0)),
            "futures_volume": int(record.get("futures_volume", 0)),
            "futures_basis": float(record.get("futures_basis", 0.0)),
            "futures_oi": int(record.get("futures_oi", 0)),
            "delta": float(record.get("delta", 0.0)),
            "vwap": float(record.get("vwap", 0.0)),
            "open_vwap": float(record.get("open_vwap", 0.0)),
            "close_vwap": float(record.get("close_vwap", 0.0)),
        }
        self._async_post("nse_spot_data", clean, upsert=False)

    def sync_daily_vwap_summary(self, summary: Dict[str, Any]) -> None:
        """Upserts everyday open/closing VWAP plus spot/futures/volume/delta summary to Supabase."""
        clean = {
            "date": str(summary.get("date", "")),
            "symbol": str(summary.get("symbol", "")),
            "spot_open": float(summary.get("spot_open", 0.0)),
            "spot_high": float(summary.get("spot_high", 0.0)),
            "spot_low": float(summary.get("spot_low", 0.0)),
            "spot_close": float(summary.get("spot_close", 0.0)),
            "spot_volume": int(summary.get("spot_volume", 0)),
            "futures_open": float(summary.get("futures_open", 0.0)),
            "futures_high": float(summary.get("futures_high", 0.0)),
            "futures_low": float(summary.get("futures_low", 0.0)),
            "futures_close": float(summary.get("futures_close", 0.0)),
            "futures_volume": int(summary.get("futures_volume", 0)),
            "futures_oi": int(summary.get("futures_oi", 0)),
            "futures_basis": float(summary.get("futures_basis", 0.0)),
            "delta": float(summary.get("delta", 0.0)),
            "open_vwap": float(summary.get("open_vwap", 0.0)),
            "close_vwap": float(summary.get("close_vwap", 0.0)),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        self._async_post("daily_vwap_summary", clean, upsert=True)

    def fetch_daily_vwap_from_cloud(self, symbol: Optional[str] = None, limit: int = 30) -> List[Dict[str, Any]]:
        """Fetches everyday open/close VWAP summaries from Supabase."""
        if not self.is_enabled or not self._client:
            return []
        try:
            url = "/daily_vwap_summary?"
            if symbol:
                url += f"symbol=eq.{symbol.strip()}&"
            url += f"order=date.desc&limit={limit}"
            resp = self._client.get(url)
            if resp.status_code == 200:
                return resp.json()
        except Exception as e:
            logger.debug("Failed to fetch daily VWAP summary from Supabase: %s", e)
        return []

    def fetch_spot_records_from_cloud(self, date_str: str, limit: int = 20) -> List[Dict[str, Any]]:
        """Fetches historical spot records from Supabase cloud for a given date (e.g. '2026-11-19')."""
        if not self.is_enabled or not self._client:
            return []
        try:
            url = f"/nse_spot_data?timestamp_ist=like.*{date_str}*&order=id.desc&limit={limit}"
            resp = self._client.get(url)
            if resp.status_code == 200:
                return resp.json()
        except Exception as e:
            logger.debug("Failed to fetch spot records from Supabase: %s", e)
        return []

    # -------------------------------------------------------------------------
    # 3. Paper Trades & Active Position Sync
    # -------------------------------------------------------------------------
    def sync_paper_trade(self, trade: Dict[str, Any]) -> None:
        """Upserts a completed paper trade record to Supabase."""
        clean = {
            "trade_id": str(trade.get("trade_id", "")),
            "symbol": str(trade.get("symbol", "")),
            "strike": int(trade.get("strike", 0)),
            "option_type": str(trade.get("option_type", "CE")),
            "lots": int(trade.get("lots", 1)),
            "qty": int(trade.get("qty", 65)),
            "entry_time": str(trade.get("entry_time", "")),
            "exit_time": str(trade.get("exit_time", "")),
            "entry_premium": float(trade.get("entry_premium", 0.0)),
            "exit_premium": float(trade.get("exit_premium", 0.0)),
            "exit_reason": str(trade.get("exit_reason", "")),
            "gross_pnl": float(trade.get("gross_pnl", 0.0)),
            "charges": float(trade.get("charges", 0.0)),
            "net_pnl": float(trade.get("net_pnl", 0.0)),
            "pnl_pct": float(trade.get("pnl_pct", 0.0)),
        }
        self._async_post("paper_trades", clean, upsert=True)

    def sync_active_position(self, pos: Optional[Dict[str, Any]]) -> None:
        """Syncs the currently active open paper position to Supabase."""
        if not self.is_enabled or not self._client:
            return

        def _worker():
            try:
                if pos:
                    clean = {
                        "id": "CURRENT_ACTIVE_POSITION",
                        "trade_id": str(pos.get("trade_id", "")),
                        "symbol": str(pos.get("symbol", "")),
                        "option_type": str(pos.get("option_type", "")),
                        "strike": int(pos.get("strike", 0)),
                        "lots": int(pos.get("lots", 1)),
                        "qty": int(pos.get("qty", 65)),
                        "entry_time": str(pos.get("entry_time", "")),
                        "entry_spot": float(pos.get("entry_spot", 0.0)),
                        "entry_premium": float(pos.get("entry_premium", 0.0)),
                        "current_premium": float(pos.get("current_premium", 0.0)),
                        "sl_price": float(pos.get("sl_price", 0.0)),
                        "target_price": float(pos.get("target_price", 0.0)),
                        "mtm_pnl": float(pos.get("mtm_pnl", 0.0)),
                        "status": str(pos.get("status", "OPEN")),
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    }
                    self._client.post("/active_positions", json=clean, headers={"Prefer": "resolution=merge-duplicates"})
                else:
                    # Clear active position
                    self._client.delete("/active_positions?id=eq.CURRENT_ACTIVE_POSITION")
            except Exception as ex:
                logger.debug("Supabase active position sync failed: %s", ex)

        threading.Thread(target=_worker, daemon=True, name="SupabaseActivePosSync").start()

    # -------------------------------------------------------------------------
    # 4. Custom Level Triggers Sync
    # -------------------------------------------------------------------------
    def sync_level_trigger(self, trigger: Dict[str, Any]) -> None:
        """Upserts a custom level trigger to Supabase."""
        clean = {
            "trigger_id": str(trigger.get("trigger_id", "")),
            "instrument": str(trigger.get("instrument", "")),
            "trigger_price": float(trigger.get("trigger_price", 0.0)),
            "condition": str(trigger.get("condition", "")),
            "option_type": str(trigger.get("option_type", "")),
            "strike_mode": str(trigger.get("strike_mode", "ATM")),
            "sl_type": str(trigger.get("sl_type", "POINTS")),
            "sl_val": float(trigger.get("sl_val", 20.0)),
            "target_type": str(trigger.get("target_type", "POINTS")),
            "target_val": float(trigger.get("target_val", 40.0)),
            "lots": int(trigger.get("lots", 1)),
            "status": str(trigger.get("status", "ARMED")),
            "created_at": str(trigger.get("created_at", "")),
            "triggered_at": str(trigger.get("triggered_at", "")),
            "executed_trade_id": str(trigger.get("executed_trade_id", "")),
            "notes": str(trigger.get("notes", "")),
        }
        self._async_post("level_triggers", clean, upsert=True)

    # -------------------------------------------------------------------------
    # 5. Dedicated Tick Data Sync (High-Frequency Market Ticks)
    # -------------------------------------------------------------------------
    def sync_tick_data(self, tick: Dict[str, Any]) -> None:
        """Streams a high-resolution market tick to dedicated Supabase tables."""
        sym = str(tick.get("symbol", "")).upper()
        clean = {
            "timestamp_ist": str(tick.get("timestamp_ist", "")),
            "timestamp_utc": str(tick.get("timestamp_utc", "")),
            "symbol": sym,
            "price": float(tick.get("price", 0.0)),
            "open": float(tick.get("open", 0.0)),
            "high": float(tick.get("high", 0.0)),
            "low": float(tick.get("low", 0.0)),
            "close": float(tick.get("close", 0.0)),
            "volume": int(tick.get("volume", 0)),
            "change_pts": float(tick.get("change_pts", 0.0)),
            "change_pct": float(tick.get("change_pct", 0.0)),
            "bid": float(tick.get("bid", 0.0)),
            "ask": float(tick.get("ask", 0.0)),
        }
        # Post to dedicated instrument table
        if "BANK" in sym:
            self._async_post("banknifty_ticks", clean, upsert=False)
        elif "NIFTY" in sym and "GIFT" not in sym:
            self._async_post("nifty_ticks", clean, upsert=False)

        # Also post to unified market_ticks for global aggregation
        self._async_post("market_ticks", clean, upsert=False)

    def fetch_ticks_from_cloud(self, symbol: str, limit: int = 100) -> List[Dict[str, Any]]:
        """Fetches recent ticks for a symbol from dedicated Supabase cloud store."""
        if not self.is_enabled or not self._client:
            return []
        sym = symbol.strip().upper()
        target_table = "banknifty_ticks" if "BANK" in sym else ("nifty_ticks" if "NIFTY" in sym and "GIFT" not in sym else "market_ticks")
        try:
            url = f"/{target_table}?symbol=eq.{sym}&order=id.desc&limit={limit}"
            resp = self._client.get(url)
            if resp.status_code == 200:
                return resp.json()
            elif resp.status_code == 404 and target_table != "market_ticks":
                # Fallback to market_ticks if dedicated table not yet migrated
                fallback_resp = self._client.get(f"/market_ticks?symbol=eq.{sym}&order=id.desc&limit={limit}")
                if fallback_resp.status_code == 200:
                    return fallback_resp.json()
        except Exception as e:
            logger.debug("Failed to fetch ticks from Supabase: %s", e)
        return []

    # -------------------------------------------------------------------------
    # 6. Dedicated Option Chain Snapshots Sync
    # -------------------------------------------------------------------------
    def sync_option_chain_snapshot(self, snapshot: Dict[str, Any]) -> None:
        """Upserts an option chain snapshot to Supabase table `option_chain_snapshots`."""
        clean = {
            "snapshot_id": str(snapshot.get("snapshot_id", "")),
            "timestamp_ist": str(snapshot.get("timestamp_ist", "")),
            "timestamp_utc": str(snapshot.get("timestamp_utc", "")),
            "symbol": str(snapshot.get("symbol", "")),
            "expiry": str(snapshot.get("expiry", "")),
            "spot_price": float(snapshot.get("spot_price", 0.0)),
            "atm_strike": float(snapshot.get("atm_strike", 0.0)),
            "pcr": float(snapshot.get("pcr", 0.0)),
            "max_pain": float(snapshot.get("max_pain")) if snapshot.get("max_pain") is not None else None,
            "total_ce_oi": int(snapshot.get("total_ce_oi", 0)),
            "total_pe_oi": int(snapshot.get("total_pe_oi", 0)),
            "strikes_data": snapshot.get("strikes_data", []),
        }
        self._async_post("option_chain_snapshots", clean, upsert=True)

    def fetch_option_chain_from_cloud(self, symbol: str, expiry: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Fetches the latest option chain snapshot for a symbol/expiry from Supabase cloud store."""
        if not self.is_enabled or not self._client:
            return None
        try:
            sym = symbol.strip().upper()
            url = f"/option_chain_snapshots?symbol=eq.{sym}"
            if expiry:
                url += f"&expiry=eq.{expiry.strip()}"
            url += "&order=created_at.desc&limit=1"
            resp = self._client.get(url)
            if resp.status_code == 200:
                rows = resp.json()
                if rows and len(rows) > 0:
                    return rows[0]
        except Exception as e:
            logger.debug("Failed to fetch option chain snapshot from Supabase: %s", e)
        return None

    # -------------------------------------------------------------------------
    # 7B. Futures OHLC, CPR/Pivots, OI, Real Trades, P&L, Liquidity Radar, Reaction Zones
    # -------------------------------------------------------------------------
    def sync_futures_ohlc_bars(self, bars: List[Dict[str, Any]]) -> None:
        """Batch-upserts Futures OHLC bars (5m/15m/1d) to Supabase."""
        if not bars:
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        payload = [
            {
                "symbol": str(b.get("symbol", "")),
                "timeframe": str(b.get("timeframe", "5m")),
                "bar_time_ist": str(b.get("bar_time_ist", "")),
                "bar_epoch": int(b.get("bar_epoch", 0)),
                "open": float(b.get("open", 0.0)),
                "high": float(b.get("high", 0.0)),
                "low": float(b.get("low", 0.0)),
                "close": float(b.get("close", 0.0)),
                "volume": int(b.get("volume", 0)),
                "oi": int(b.get("oi", 0)),
                "vwap": float(b.get("vwap", 0.0)),
                "created_at": str(b.get("created_at", now_iso)),
            }
            for b in bars
        ]
        self._async_post("futures_ohlc_bars", payload, upsert=True)

    def sync_cpr_pivot_levels(self, level: Dict[str, Any]) -> None:
        """Upserts daily CPR & classic pivot levels to Supabase."""
        clean = {
            "date": str(level.get("date", "")),
            "symbol": str(level.get("symbol", "")),
            "pivot": float(level.get("pivot", 0.0)),
            "tc": float(level.get("tc", 0.0)),
            "bc": float(level.get("bc", 0.0)),
            "cpr_width": float(level.get("cpr_width", 0.0)),
            "cpr_type": str(level.get("cpr_type", "AVERAGE")),
            "r1": float(level.get("r1", 0.0)),
            "r2": float(level.get("r2", 0.0)),
            "r3": float(level.get("r3", 0.0)),
            "s1": float(level.get("s1", 0.0)),
            "s2": float(level.get("s2", 0.0)),
            "s3": float(level.get("s3", 0.0)),
            "pdh": float(level.get("pdh", 0.0)),
            "pdl": float(level.get("pdl", 0.0)),
            "pdc": float(level.get("pdc", 0.0)),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        self._async_post("cpr_pivot_levels", clean, upsert=True)

    def sync_oi_snapshot(self, snap: Dict[str, Any]) -> None:
        """Upserts a dedicated OI snapshot to Supabase."""
        clean = {
            "snapshot_id": str(snap.get("snapshot_id", "")),
            "timestamp_ist": str(snap.get("timestamp_ist", "")),
            "symbol": str(snap.get("symbol", "")),
            "expiry": str(snap.get("expiry", "")),
            "spot_price": float(snap.get("spot_price", 0.0)),
            "futures_oi": int(snap.get("futures_oi", 0)),
            "futures_oi_change_pct": float(snap.get("futures_oi_change_pct", 0.0)),
            "futures_buildup": str(snap.get("futures_buildup", "")),
            "total_ce_oi": int(snap.get("total_ce_oi", 0)),
            "total_pe_oi": int(snap.get("total_pe_oi", 0)),
            "pcr": float(snap.get("pcr", 0.0)),
            "max_call_oi_strike": float(snap.get("max_call_oi_strike", 0.0)),
            "max_put_oi_strike": float(snap.get("max_put_oi_strike", 0.0)),
            "max_pain": float(snap.get("max_pain", 0.0)),
        }
        self._async_post("oi_snapshots", clean, upsert=True)

    def sync_real_trade_log(self, trade: Dict[str, Any]) -> None:
        """Upserts a live/real broker trade log to Supabase."""
        clean = {
            "trade_id": str(trade.get("trade_id", "")),
            "order_id": str(trade.get("order_id", "")),
            "broker": str(trade.get("broker", "DHAN")),
            "mode": str(trade.get("mode", "REAL")),
            "symbol": str(trade.get("symbol", "")),
            "strike": int(trade.get("strike", 0)),
            "option_type": str(trade.get("option_type", "")),
            "action": str(trade.get("action", "BUY")),
            "lots": int(trade.get("lots", 1)),
            "qty": int(trade.get("qty", 0)),
            "entry_time": str(trade.get("entry_time", "")),
            "exit_time": str(trade.get("exit_time", "")),
            "entry_price": float(trade.get("entry_price", 0.0)),
            "exit_price": float(trade.get("exit_price", 0.0)),
            "exit_reason": str(trade.get("exit_reason", "")),
            "gross_pnl": float(trade.get("gross_pnl", 0.0)),
            "charges": float(trade.get("charges", 0.0)),
            "net_pnl": float(trade.get("net_pnl", 0.0)),
            "status": str(trade.get("status", "OPEN")),
            "notes": str(trade.get("notes", "")),
        }
        self._async_post("real_trade_logs", clean, upsert=True)

    def sync_pnl_summary(self, summary: Dict[str, Any]) -> None:
        """Upserts daily Profit & Loss summary (PAPER or REAL) to Supabase."""
        clean = {
            "date": str(summary.get("date", "")),
            "mode": str(summary.get("mode", "PAPER")),
            "symbol": str(summary.get("symbol", "ALL")),
            "total_trades": int(summary.get("total_trades", 0)),
            "winning_trades": int(summary.get("winning_trades", 0)),
            "losing_trades": int(summary.get("losing_trades", 0)),
            "gross_pnl": float(summary.get("gross_pnl", 0.0)),
            "total_charges": float(summary.get("total_charges", 0.0)),
            "net_pnl": float(summary.get("net_pnl", 0.0)),
            "win_rate": float(summary.get("win_rate", 0.0)),
            "max_drawdown": float(summary.get("max_drawdown", 0.0)),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        self._async_post("pnl_summary", clean, upsert=True)

    def sync_liquidity_radar_snapshot(self, snap: Dict[str, Any]) -> None:
        """Upserts a Liquidity Radar snapshot to Supabase."""
        clean = {
            "snapshot_id": str(snap.get("snapshot_id", "")),
            "timestamp_ist": str(snap.get("timestamp_ist", "")),
            "symbol": str(snap.get("symbol", "")),
            "spot_price": float(snap.get("spot_price", 0.0)),
            "futures_price": float(snap.get("futures_price", 0.0)),
            "verdict": str(snap.get("verdict", "")),
            "liquidity_score": float(snap.get("liquidity_score", 0.0)),
            "sweep_zones": snap.get("sweep_zones", []),
            "payload": snap.get("payload", {}),
        }
        self._async_post("liquidity_radar_snapshots", clean, upsert=True)

    def sync_reaction_zone(self, zone: Dict[str, Any]) -> None:
        """Upserts a Reaction Zone record to Supabase."""
        clean = {
            "zone_id": str(zone.get("zone_id", "")),
            "timestamp_ist": str(zone.get("timestamp_ist", "")),
            "symbol": str(zone.get("symbol", "")),
            "timeframe": str(zone.get("timeframe", "5m")),
            "zone_type": str(zone.get("zone_type", "")),
            "low_price": float(zone.get("low_price", 0.0)),
            "high_price": float(zone.get("high_price", 0.0)),
            "mid_price": float(zone.get("mid_price", 0.0)),
            "strength": float(zone.get("strength", 0.0)),
            "touch_count": int(zone.get("touch_count", 0)),
            "status": str(zone.get("status", "ACTIVE")),
            "payload": zone.get("payload", {}),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        self._async_post("reaction_zones", clean, upsert=True)

    # -------------------------------------------------------------------------
    # 7. Cloud Broker Credentials Sync (Persists Dhan Token Across Render Deploys)
    # -------------------------------------------------------------------------
    _CONFIG_SENTINEL = "__SYSTEM_BROKER_CONFIG__"

    def sync_broker_credentials(
        self,
        client_id: str,
        access_token: str,
        trading_mode: str = "PAPER",
    ) -> bool:
        """
        Synchronously persists Dhan credentials to Supabase so Render containers
        auto-hydrate on deploy/restart. Uses `app_settings` when available and falls
        back to a tagged `brain_history` row if `app_settings` has not been migrated.
        """
        if not self.is_enabled or not self._client:
            return False
        cid = (client_id or "").strip()
        tok = (access_token or "").strip()
        if not cid or len(tok) <= 15:
            return False

        now_iso = datetime.now(timezone.utc).isoformat()
        payload_val = {
            "client_id": cid,
            "access_token": tok,
            "trading_mode": (trading_mode or "PAPER").strip().upper(),
            "updated_at": now_iso,
        }
        try:
            resp = self._client.post(
                "/app_settings",
                json={"setting_key": "dhan_credentials", "setting_value": payload_val, "updated_at": now_iso},
                headers={"Prefer": "resolution=merge-duplicates"},
            )
            if resp.status_code in (200, 201, 204):
                return True
            if resp.status_code == 404:
                self._client.delete(f"/brain_history?instrument=eq.{self._CONFIG_SENTINEL}")
                fb_resp = self._client.post(
                    "/brain_history",
                    json={
                        "timestamp": now_iso,
                        "instrument": self._CONFIG_SENTINEL,
                        "action": "DHAN_CREDENTIALS",
                        "setup_status": "ACTIVE",
                        "reasoning": payload_val,
                    },
                )
                return fb_resp.status_code in (200, 201, 204)
        except Exception as e:
            logger.debug("Supabase broker credential sync failed: %s", e)
        return False

    def fetch_broker_credentials(self) -> Optional[Dict[str, Any]]:
        """Fetches the latest saved Dhan credentials from Supabase cloud store."""
        if not self.is_enabled or not self._client:
            return None
        try:
            resp = self._client.get("/app_settings?setting_key=eq.dhan_credentials&limit=1")
            if resp.status_code == 200:
                rows = resp.json()
                if rows and isinstance(rows[0].get("setting_value"), dict):
                    val = rows[0]["setting_value"]
                    if val.get("client_id") and len(str(val.get("access_token", ""))) > 15:
                        return val
            fb = self._client.get(
                f"/brain_history?instrument=eq.{self._CONFIG_SENTINEL}&order=id.desc&limit=1"
            )
            if fb.status_code == 200:
                rows = fb.json()
                if rows and isinstance(rows[0].get("reasoning"), dict):
                    val = rows[0]["reasoning"]
                    if val.get("client_id") and len(str(val.get("access_token", ""))) > 15:
                        return val
        except Exception as e:
            logger.debug("Supabase broker credential fetch failed: %s", e)
        return None

    # -------------------------------------------------------------------------
    # 8. Cloud Hydration (Crucial for Render Ephemeral Storage!)
    # -------------------------------------------------------------------------
    def hydrate_local_sqlite_from_cloud(self) -> Dict[str, int]:
        """
        When container boots on Render, local SQLite files might be empty.
        This function pulls historical records from Supabase and populates local SQLite.
        """
        if not self.is_enabled or not self._client:
            return {"status": "disabled", "synced": 0}

        counts = {"news": 0, "trades": 0, "triggers": 0, "option_chains": 0, "broker_credentials": 0}
        try:
            # 0. Sync Dhan Broker Credentials via Cloud (Render pulls; localhost pushes if valid)
            try:
                from nifty_trader.execution.broker_service import get_broker_service
                bs = get_broker_service(self.root_dir)
                if os.environ.get("RENDER"):
                    if bs.hydrate_from_cloud(force=True):
                        counts["broker_credentials"] = 1
                elif bs.is_configured and bs.verify_credentials().get("authenticated"):
                    cloud_creds = self.fetch_broker_credentials()
                    if not cloud_creds or cloud_creds.get("access_token") != bs.dhan_access_token:
                        if self.sync_broker_credentials(bs.dhan_client_id, bs.dhan_access_token, bs.trading_mode):
                            counts["broker_credentials"] = 1
                elif bs.hydrate_from_cloud(force=False):
                    counts["broker_credentials"] = 1
            except Exception as cred_err:
                logger.debug("Broker credential cloud sync skipped: %s", cred_err)
            # 1. Hydrate Market News
            news_items = self.fetch_news_from_cloud(limit=60)
            if news_items:
                from nifty_trader.market_data.news_service import get_news_service
                ns = get_news_service(self.root_dir)
                for item in news_items:
                    ns.add_news_item(
                        title=item.get("title", ""),
                        summary=item.get("summary", ""),
                        source=item.get("source", ""),
                        category=item.get("category"),
                        impact_type=item.get("impact_type"),
                        impact_score=item.get("impact_score"),
                        market_effect=item.get("market_effect"),
                        is_important=item.get("is_important"),
                        url=item.get("url", ""),
                        published_at=item.get("published_at"),
                    )
                    counts["news"] += 1

            # 2. Hydrate Latest Option Chain Snapshots
            try:
                from nifty_trader.market_data.option_chain_store import get_option_chain_store
                ocs = get_option_chain_store(self.root_dir)
                for sym in ["NIFTY", "BANKNIFTY"]:
                    cloud_oc = self.fetch_option_chain_from_cloud(sym)
                    if cloud_oc:
                        ocs.save_snapshot(
                            symbol=cloud_oc.get("symbol", sym),
                            expiry=cloud_oc.get("expiry", ""),
                            spot_price=float(cloud_oc.get("spot_price", 0.0)),
                            atm_strike=float(cloud_oc.get("atm_strike", 0.0)),
                            pcr=float(cloud_oc.get("pcr", 0.0)),
                            max_pain=float(cloud_oc.get("max_pain")) if cloud_oc.get("max_pain") is not None else None,
                            total_ce_oi=int(cloud_oc.get("total_ce_oi", 0)),
                            total_pe_oi=int(cloud_oc.get("total_pe_oi", 0)),
                            strikes=cloud_oc.get("strikes_data") or [],
                            timestamp_ist=cloud_oc.get("timestamp_ist"),
                        )
                        counts["option_chains"] += 1
            except Exception as oc_err:
                logger.debug("Option chain cloud hydration skipped: %s", oc_err)

            logger.info("Hydrated local databases from Supabase Cloud: %s", counts)
        except Exception as e:
            logger.warning("Error during Supabase cloud hydration: %s", e)

        return counts


def get_supabase_adapter(root_dir: Optional[Path] = None) -> SupabaseAdapter:
    """Convenience accessor for singleton SupabaseAdapter."""
    return SupabaseAdapter.get_instance(root_dir=root_dir)
