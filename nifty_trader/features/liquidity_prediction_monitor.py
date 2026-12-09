"""
Liquidity Draw Prediction Monitoring & Daily Accuracy Log Engine.

Tracks forward BSL/SSL liquidity draw predictions in SQLite (`liquidity_prediction_log.db`),
evaluates pending predictions chronologically against subsequent candles (HIT vs INVALIDATED vs
directional expiry), supports walk-forward out-of-sample historical auditing, and aggregates
daily, regime-based, and probability-bucket accuracy metrics.
"""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any, Dict, List, Optional, Sequence

from nifty_trader.features.liquidity_radar import detect_liquidity_radar


IST_TZ = timezone(timedelta(hours=5, minutes=30))


class LiquidityPredictionMonitor:
    """Thread-safe SQLite store and accuracy evaluator for Liquidity Draw Predictions."""

    def __init__(self, db_path: Path, reports_root: Optional[Path] = None):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.reports_root = Path(reports_root) if reports_root else None
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS liquidity_predictions (
                    pred_id TEXT PRIMARY KEY,
                    date_ist TEXT NOT NULL,
                    created_at_ist TEXT NOT NULL,
                    bar_time INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    atr REAL NOT NULL,
                    primary_direction TEXT NOT NULL,
                    up_bsl_prob INTEGER NOT NULL,
                    down_ssl_prob INTEGER NOT NULL,
                    primary_prob INTEGER NOT NULL,
                    market_status TEXT NOT NULL,
                    test_outcome TEXT NOT NULL,
                    tested_zone_label TEXT,
                    tested_zone_low REAL,
                    tested_zone_high REAL,
                    target_side TEXT NOT NULL,
                    target_label TEXT,
                    target_low REAL NOT NULL,
                    target_high REAL NOT NULL,
                    target_anchor REAL NOT NULL,
                    invalidation_level REAL NOT NULL,
                    signal_label TEXT,
                    reasons_json TEXT,
                    source_mode TEXT NOT NULL DEFAULT 'LIVE',
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    won INTEGER,
                    resolved_price REAL,
                    resolved_at_bar_time INTEGER,
                    resolved_at_ist TEXT,
                    bars_to_resolve INTEGER,
                    pnl_pts REAL,
                    mfe_pts REAL DEFAULT 0.0,
                    mae_pts REAL DEFAULT 0.0
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_lp_date ON liquidity_predictions(date_ist DESC, bar_time DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_lp_sym_tf_status ON liquidity_predictions(symbol, timeframe, status)"
            )
            conn.commit()

    @staticmethod
    def _bar_time_sec(bar_time: Any) -> int:
        if isinstance(bar_time, dict) and "year" in bar_time:
            dt = datetime(int(bar_time["year"]), int(bar_time["month"]), int(bar_time["day"]), tzinfo=timezone.utc)
            return int(dt.timestamp())
        try:
            return int(float(bar_time))
        except Exception:
            return 0

    @staticmethod
    def _date_ist_from_sec(t_sec: int) -> str:
        if t_sec <= 0:
            return datetime.now(IST_TZ).strftime("%Y-%m-%d")
        return datetime.fromtimestamp(t_sec, tz=IST_TZ).strftime("%Y-%m-%d")

    @staticmethod
    def _time_ist_str(t_sec: int) -> str:
        if t_sec <= 0:
            return datetime.now(IST_TZ).strftime("%Y-%m-%d %H:%M IST")
        return datetime.fromtimestamp(t_sec, tz=IST_TZ).strftime("%Y-%m-%d %H:%M IST")

    def record_prediction(
        self,
        symbol: str,
        timeframe: str,
        candles: Sequence[Dict[str, Any]],
        radar_result: Dict[str, Any],
        source_mode: str = "LIVE",
    ) -> Optional[str]:
        """Logs an active directional BSL/SSL prediction for the latest bar (idempotent by bar_time)."""
        if not candles or not radar_result:
            return None
        pred = radar_result.get("prediction")
        if not pred:
            return None
        primary_dir = str(pred.get("primary_direction", "BALANCED")).upper()
        if primary_dir not in ("BSL", "SSL"):
            return None

        last_bar = candles[-1]
        bar_t = self._bar_time_sec(last_bar.get("time", 0))
        if bar_t <= 0:
            return None

        sym = str(symbol or "NIFTY_FUT").upper().strip()
        tf = str(timeframe or "5m").upper().strip()
        date_ist = self._date_ist_from_sec(bar_t)
        created_ist = self._time_ist_str(bar_t)

        pt = pred.get("primary_target") or {}
        tz = pred.get("tested_zone") or {}
        latest_sig = radar_result.get("latest_signal")
        sig_lbl = ""
        if latest_sig and int(latest_sig.get("index", -99)) >= len(candles) - 3:
            sig_lbl = f"{latest_sig.get('signal')} {latest_sig.get('pattern_name')}"

        entry_px = round(float(last_bar["close"]), 2)
        t_low = round(float(pt.get("zone_low", entry_px)), 2)
        t_high = round(float(pt.get("zone_high", entry_px)), 2)
        t_anchor = round(float(pt.get("anchor_price", entry_px)), 2)
        inv = round(float(pred.get("invalidation_level", entry_px)), 2)
        pred_id = f"{sym}|{tf}|{bar_t}"

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO liquidity_predictions (
                    pred_id, date_ist, created_at_ist, bar_time, symbol, timeframe,
                    entry_price, atr, primary_direction, up_bsl_prob, down_ssl_prob,
                    primary_prob, market_status, test_outcome, tested_zone_label,
                    tested_zone_low, tested_zone_high, target_side, target_label,
                    target_low, target_high, target_anchor, invalidation_level,
                    signal_label, reasons_json, source_mode, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING')
                """,
                (
                    pred_id,
                    date_ist,
                    created_ist,
                    bar_t,
                    sym,
                    tf,
                    entry_px,
                    round(float(radar_result.get("atr", 0.0)), 2),
                    primary_dir,
                    int(pred.get("up_bsl_prob", 50)),
                    int(pred.get("down_ssl_prob", 50)),
                    int(pred.get("primary_prob", 50)),
                    str(pred.get("market_status", "RANGE_ROTATION")),
                    str(pred.get("test_outcome", "NO_RECENT_TEST")),
                    str(tz.get("label", "")) if tz else "",
                    float(tz.get("zone_low", 0.0)) if tz else None,
                    float(tz.get("zone_high", 0.0)) if tz else None,
                    str(pt.get("side", primary_dir)),
                    str(pt.get("label", "")),
                    t_low,
                    t_high,
                    t_anchor,
                    inv,
                    sig_lbl,
                    json.dumps(pred.get("reasons", [])),
                    str(source_mode or "LIVE").upper(),
                ),
            )
            conn.commit()
        return pred_id

    def evaluate_against_candles(
        self,
        symbol: str,
        timeframe: str,
        candles: Sequence[Dict[str, Any]],
        max_horizon_bars: int = 24,
    ) -> int:
        """Evaluates all PENDING predictions for (symbol, timeframe) against chronologically newer bars."""
        if not candles:
            return 0
        sym = str(symbol or "NIFTY_FUT").upper().strip()
        tf = str(timeframe or "5m").upper().strip()

        norm_bars = sorted(
            (
                {
                    "time": self._bar_time_sec(c.get("time", 0)),
                    "high": float(c["high"]),
                    "low": float(c["low"]),
                    "close": float(c["close"]),
                }
                for c in candles
                if self._bar_time_sec(c.get("time", 0)) > 0
            ),
            key=lambda b: b["time"],
        )
        if not norm_bars:
            return 0

        resolved_count = 0
        affected_dates = set()
        with self._lock, self._connect() as conn:
            pending = conn.execute(
                """
                SELECT * FROM liquidity_predictions
                WHERE symbol = ? AND timeframe = ? AND status = 'PENDING'
                ORDER BY bar_time ASC
                """,
                (sym, tf),
            ).fetchall()

            for row in pending:
                p_time = int(row["bar_time"])
                future_bars = [b for b in norm_bars if b["time"] > p_time]
                if not future_bars:
                    continue

                p_dir = row["primary_direction"]
                entry_px = float(row["entry_price"])
                t_low = float(row["target_low"])
                t_high = float(row["target_high"])
                inv = float(row["invalidation_level"])

                mfe = float(row["mfe_pts"] or 0.0)
                mae = float(row["mae_pts"] or 0.0)
                new_status = "PENDING"
                won: Optional[int] = None
                res_px: Optional[float] = None
                res_time: Optional[int] = None
                bars_taken: Optional[int] = None
                pnl: Optional[float] = None

                for idx, fb in enumerate(future_bars, start=1):
                    hi = fb["high"]
                    lo = fb["low"]
                    cl = fb["close"]

                    if p_dir == "BSL":
                        mfe = max(mfe, hi - entry_px)
                        mae = max(mae, entry_px - lo)
                        hit_tgt = hi >= t_low
                        hit_inv = lo <= inv
                        if hit_inv and not hit_tgt:
                            new_status = "INVALIDATED"
                            won = 0
                            res_px = round(inv, 2)
                            res_time = fb["time"]
                            bars_taken = idx
                            pnl = round(inv - entry_px, 2)
                            break
                        if hit_tgt and not hit_inv:
                            new_status = "HIT"
                            won = 1
                            res_px = round(t_low, 2)
                            res_time = fb["time"]
                            bars_taken = idx
                            pnl = round(t_low - entry_px, 2)
                            break
                        if hit_tgt and hit_inv:
                            # Same-bar tie-breaker: close above entry favors HIT, else INVALIDATED
                            if cl >= entry_px:
                                new_status, won, res_px, pnl = "HIT", 1, round(t_low, 2), round(t_low - entry_px, 2)
                            else:
                                new_status, won, res_px, pnl = "INVALIDATED", 0, round(inv, 2), round(inv - entry_px, 2)
                            res_time = fb["time"]
                            bars_taken = idx
                            break
                    elif p_dir == "SSL":
                        mfe = max(mfe, entry_px - lo)
                        mae = max(mae, hi - entry_px)
                        hit_tgt = lo <= t_high
                        hit_inv = hi >= inv
                        if hit_inv and not hit_tgt:
                            new_status = "INVALIDATED"
                            won = 0
                            res_px = round(inv, 2)
                            res_time = fb["time"]
                            bars_taken = idx
                            pnl = round(entry_px - inv, 2)
                            break
                        if hit_tgt and not hit_inv:
                            new_status = "HIT"
                            won = 1
                            res_px = round(t_high, 2)
                            res_time = fb["time"]
                            bars_taken = idx
                            pnl = round(entry_px - t_high, 2)
                            break
                        if hit_tgt and hit_inv:
                            if cl <= entry_px:
                                new_status, won, res_px, pnl = "HIT", 1, round(t_high, 2), round(entry_px - t_high, 2)
                            else:
                                new_status, won, res_px, pnl = "INVALIDATED", 0, round(inv, 2), round(entry_px - inv, 2)
                            res_time = fb["time"]
                            bars_taken = idx
                            break

                    if idx >= max_horizon_bars:
                        diff = (cl - entry_px) if p_dir == "BSL" else (entry_px - cl)
                        if diff > 0:
                            new_status, won = "EXPIRED_WIN", 1
                        else:
                            new_status, won = "EXPIRED_MISS", 0
                        res_px = round(cl, 2)
                        res_time = fb["time"]
                        bars_taken = idx
                        pnl = round(diff, 2)
                        break

                if new_status != "PENDING":
                    conn.execute(
                        """
                        UPDATE liquidity_predictions
                        SET status = ?, won = ?, resolved_price = ?, resolved_at_bar_time = ?,
                            resolved_at_ist = ?, bars_to_resolve = ?, pnl_pts = ?,
                            mfe_pts = ?, mae_pts = ?
                        WHERE pred_id = ?
                        """,
                        (
                            new_status,
                            won,
                            res_px,
                            res_time,
                            self._time_ist_str(res_time or 0),
                            bars_taken,
                            pnl,
                            round(mfe, 2),
                            round(mae, 2),
                            row["pred_id"],
                        ),
                    )
                    resolved_count += 1
                    affected_dates.add(row["date_ist"])
                else:
                    conn.execute(
                        "UPDATE liquidity_predictions SET mfe_pts = ?, mae_pts = ? WHERE pred_id = ?",
                        (round(mfe, 2), round(mae, 2), row["pred_id"]),
                    )

            conn.commit()

        if affected_dates and self.reports_root:
            for d_str in affected_dates:
                self._write_daily_report_snapshot(d_str)
        return resolved_count

    def audit_candles_history(
        self,
        symbol: str,
        timeframe: str,
        candles: Sequence[Dict[str, Any]],
        oi_walls: Optional[Dict[str, float]] = None,
        step: int = 3,
        max_steps: int = 45,
        max_horizon_bars: int = 24,
    ) -> Dict[str, int]:
        """
        Walk-forward historical out-of-sample audit across recent chart bars.
        Runs detect_liquidity_radar strictly on candles[:idx+1], logs directional predictions,
        and evaluates each against future candles[idx+1:].
        """
        n = len(candles or [])
        if n < 30:
            return {"logged": 0, "resolved": 0}

        start_idx = max(25, n - max_steps * max(1, step))
        logged = 0
        for idx in range(start_idx, n, max(1, step)):
            prefix = candles[: idx + 1]
            res = detect_liquidity_radar(prefix, timeframe=timeframe, oi_walls=oi_walls, max_zones=8, signal_lookback_bars=30)
            pid = self.record_prediction(symbol=symbol, timeframe=timeframe, candles=prefix, radar_result=res, source_mode="WALK_FORWARD")
            if pid:
                logged += 1

        resolved = self.evaluate_against_candles(symbol=symbol, timeframe=timeframe, candles=candles, max_horizon_bars=max_horizon_bars)
        if self.reports_root:
            dates = {self._date_ist_from_sec(self._bar_time_sec(c.get("time", 0))) for c in candles[start_idx:]}
            for d_str in dates:
                self._write_daily_report_snapshot(d_str)
        return {"logged": logged, "resolved": resolved}

    def clear_logs(self, symbol: Optional[str] = None, date_ist: Optional[str] = None) -> int:
        with self._lock, self._connect() as conn:
            clauses = []
            params: List[Any] = []
            if symbol:
                clauses.append("symbol = ?")
                params.append(symbol.upper().strip())
            if date_ist:
                clauses.append("date_ist = ?")
                params.append(date_ist.strip())
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            cur = conn.execute(f"DELETE FROM liquidity_predictions {where}", params)
            conn.commit()
            return int(cur.rowcount or 0)

    def get_accuracy_report(
        self,
        symbol: Optional[str] = None,
        timeframe: Optional[str] = None,
        date_ist: Optional[str] = None,
        days: int = 30,
        recent_limit: int = 50,
    ) -> Dict[str, Any]:
        """Aggregates overall, daily, market-status, direction, and probability-bucket accuracy."""
        clauses = []
        params: List[Any] = []
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol.upper().strip())
        if timeframe:
            clauses.append("timeframe = ?")
            params.append(timeframe.upper().strip())
        if date_ist:
            clauses.append("date_ist = ?")
            params.append(date_ist.strip())
        elif days > 0:
            cutoff = (datetime.now(IST_TZ) - timedelta(days=int(days))).strftime("%Y-%m-%d")
            clauses.append("date_ist >= ?")
            params.append(cutoff)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM liquidity_predictions {where} ORDER BY bar_time DESC",
                params,
            ).fetchall()

        records = [dict(r) for r in rows]

        def _summarize(items: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
            total = len(items)
            resolved_items = [x for x in items if x["status"] != "PENDING" and x["won"] is not None]
            hits = sum(1 for x in resolved_items if int(x["won"]) == 1)
            misses = len(resolved_items) - hits
            pending = total - len(resolved_items)
            acc = round((hits / len(resolved_items)) * 100.0, 1) if resolved_items else None
            net_pts = round(sum(float(x["pnl_pts"] or 0.0) for x in resolved_items), 2)
            avg_pnl = round(net_pts / len(resolved_items), 2) if resolved_items else 0.0
            avg_mfe = round(sum(float(x["mfe_pts"] or 0.0) for x in items) / total, 2) if total else 0.0
            brier = None
            if resolved_items:
                brier = round(
                    sum(((float(x["primary_prob"]) / 100.0) - float(x["won"])) ** 2 for x in resolved_items) / len(resolved_items),
                    4,
                )
            return {
                "total": total,
                "resolved": len(resolved_items),
                "hits": hits,
                "misses": misses,
                "pending": pending,
                "accuracy_pct": acc,
                "net_pts": net_pts,
                "avg_pnl_pts": avg_pnl,
                "avg_mfe_pts": avg_mfe,
                "brier_score": brier,
            }

        overall = _summarize(records)
        today_str = datetime.now(IST_TZ).strftime("%Y-%m-%d")
        today_summary = _summarize([r for r in records if r["date_ist"] == today_str])

        # Daily breakdown (newest date first)
        by_date_map: Dict[str, List[Dict[str, Any]]] = {}
        for r in records:
            by_date_map.setdefault(r["date_ist"], []).append(r)
        by_date = [
            {"date": d, **_summarize(items)}
            for d, items in sorted(by_date_map.items(), key=lambda kv: kv[0], reverse=True)
        ]

        # Regime breakdown
        by_status_map: Dict[str, List[Dict[str, Any]]] = {}
        for r in records:
            by_status_map.setdefault(r["market_status"], []).append(r)
        by_market_status = {
            k: _summarize(v) for k, v in sorted(by_status_map.items(), key=lambda kv: len(kv[1]), reverse=True)
        }

        # Direction breakdown
        by_direction = {
            d: _summarize([r for r in records if r["primary_direction"] == d])
            for d in ("BSL", "SSL")
        }

        # Probability bucket calibration breakdown
        buckets = [
            ("55-64%", 55, 64),
            ("65-74%", 65, 74),
            ("75-86%", 75, 100),
        ]
        by_prob_bucket = [
            {"bucket": lbl, **_summarize([r for r in records if lo <= int(r["primary_prob"]) <= hi])}
            for lbl, lo, hi in buckets
        ]

        recent_logs = []
        for r in records[:recent_limit]:
            recent_logs.append({
                "pred_id": r["pred_id"],
                "date_ist": r["date_ist"],
                "created_at_ist": r["created_at_ist"],
                "bar_time": r["bar_time"],
                "symbol": r["symbol"],
                "timeframe": r["timeframe"],
                "entry_price": r["entry_price"],
                "primary_direction": r["primary_direction"],
                "primary_prob": r["primary_prob"],
                "up_bsl_prob": r["up_bsl_prob"],
                "down_ssl_prob": r["down_ssl_prob"],
                "market_status": r["market_status"],
                "test_outcome": r["test_outcome"],
                "tested_zone_label": r["tested_zone_label"],
                "tested_zone_low": r["tested_zone_low"],
                "tested_zone_high": r["tested_zone_high"],
                "target_side": r["target_side"],
                "target_low": r["target_low"],
                "target_high": r["target_high"],
                "target_anchor": r["target_anchor"],
                "invalidation_level": r["invalidation_level"],
                "signal_label": r["signal_label"],
                "source_mode": r["source_mode"],
                "status": r["status"],
                "won": r["won"],
                "resolved_price": r["resolved_price"],
                "bars_to_resolve": r["bars_to_resolve"],
                "pnl_pts": r["pnl_pts"],
                "mfe_pts": r["mfe_pts"],
                "mae_pts": r["mae_pts"],
            })

        return {
            "overall": overall,
            "today_date": today_str,
            "today": today_summary,
            "by_date": by_date,
            "by_market_status": by_market_status,
            "by_direction": by_direction,
            "by_prob_bucket": by_prob_bucket,
            "recent_logs": recent_logs,
        }

    def _write_daily_report_snapshot(self, date_ist: str) -> None:
        if not self.reports_root:
            return
        try:
            day_dir = self.reports_root / date_ist
            day_dir.mkdir(parents=True, exist_ok=True)
            rep = self.get_accuracy_report(date_ist=date_ist, days=0, recent_limit=200)
            out_path = day_dir / "liquidity_prediction_accuracy.json"
            out_path.write_text(json.dumps(rep, indent=2), encoding="utf-8")
        except Exception:
            pass
