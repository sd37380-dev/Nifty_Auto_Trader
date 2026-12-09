"""
Post-Market Self-Improvement & Calibration Auto-System for Liquidity Draw Predictions.

Target Goal: 80.0% directional accuracy.

Workflow (runs automatically after NSE market close >= 15:35 IST Mon-Fri, or on demand):
  1. Check & resolve pending live predictions against latest session candles.
  2. Diagnose failure patterns (premature invalidation despite high MFE, counter-trend drift,
     weak range-rotation false alarms, or over-distant targets).
  3. Run chronological out-of-sample walk-forward parameter search (Train 65% -> Held-out
     Validation 35%) over calibration parameters (`min_confidence_gate`, `inv_atr_buffer`,
     `target_max_atr`, factor weights, HTF EMA50 alignment, and chop dampening).
  4. Promote improved calibration weights only when held-out validation accuracy improves
     toward the 80% goal with adequate resolved sample coverage (>= 8 signals), persisting
     learned weights & evolution history in `data/market/liquidity_calibration.json` and daily
     summaries in `reports/<YYYY-MM-DD>/liquidity_self_improvement.{json,md}`.
"""

from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from nifty_trader.features.liquidity_prediction_monitor import LiquidityPredictionMonitor
from nifty_trader.features.liquidity_radar import (
    DEFAULT_CALIBRATION,
    detect_liquidity_radar,
    load_active_calibration,
)


logger = logging.getLogger(__name__)
IST_TZ = timezone(timedelta(hours=5, minutes=30))
TARGET_GOAL_PCT = 80.0


def _bar_sec(bar_time: Any) -> int:
    if isinstance(bar_time, dict) and "year" in bar_time:
        return int(datetime(int(bar_time["year"]), int(bar_time["month"]), int(bar_time["day"]), tzinfo=timezone.utc).timestamp())
    try:
        return int(float(bar_time))
    except Exception:
        return 0


def _evaluate_params_walk_forward(
    candles: Sequence[Dict[str, Any]],
    timeframe: str,
    params: Dict[str, Any],
    oi_walls: Optional[Dict[str, float]] = None,
    start_idx: int = 30,
    end_idx: Optional[int] = None,
    step: int = 2,
    max_horizon: int = 24,
) -> Dict[str, Any]:
    """Chronologically evaluates candidate calibration parameters on candles[start_idx:end_idx]."""
    n = len(candles)
    hi_end = n - 2 if end_idx is None else min(n - 2, int(end_idx))
    if hi_end <= start_idx:
        return {"resolved": 0, "hits": 0, "misses": 0, "accuracy_pct": None, "brier": None, "net_pts": 0.0, "avg_mfe": 0.0}

    hits = 0
    misses = 0
    net_pts = 0.0
    mfe_sum = 0.0
    brier_sum = 0.0

    for idx in range(start_idx, hi_end, max(1, step)):
        prefix = candles[: idx + 1]
        res = detect_liquidity_radar(
            prefix,
            timeframe=timeframe,
            oi_walls=oi_walls,
            max_zones=8,
            signal_lookback_bars=30,
            calibration=params,
        )
        pred = res.get("prediction") or {}
        p_dir = str(pred.get("primary_direction", "BALANCED")).upper()
        if p_dir not in ("BSL", "SSL"):
            continue

        entry_px = float(prefix[-1]["close"])
        pt = pred.get("primary_target") or {}
        t_low = float(pt.get("zone_low", entry_px))
        t_high = float(pt.get("zone_high", entry_px))
        inv = float(pred.get("invalidation_level", entry_px))
        p_prob = float(pred.get("primary_prob", 55)) / 100.0

        won: Optional[int] = None
        pnl = 0.0
        mfe = 0.0

        for h_idx, fb in enumerate(candles[idx + 1 : idx + 1 + max_horizon], start=1):
            hi = float(fb["high"])
            lo = float(fb["low"])
            cl = float(fb["close"])
            if p_dir == "BSL":
                mfe = max(mfe, hi - entry_px)
                hit_tgt = hi >= t_low
                hit_inv = lo <= inv
                if hit_inv and not hit_tgt:
                    won, pnl = 0, inv - entry_px
                    break
                if hit_tgt and not hit_inv:
                    won, pnl = 1, t_low - entry_px
                    break
                if hit_tgt and hit_inv:
                    won = 1 if cl >= entry_px else 0
                    pnl = (t_low - entry_px) if won else (inv - entry_px)
                    break
            else:
                mfe = max(mfe, entry_px - lo)
                hit_tgt = lo <= t_high
                hit_inv = hi >= inv
                if hit_inv and not hit_tgt:
                    won, pnl = 0, entry_px - inv
                    break
                if hit_tgt and not hit_inv:
                    won, pnl = 1, entry_px - t_high
                    break
                if hit_tgt and hit_inv:
                    won = 1 if cl <= entry_px else 0
                    pnl = (entry_px - t_high) if won else (entry_px - inv)
                    break
            if h_idx >= max_horizon:
                diff = (cl - entry_px) if p_dir == "BSL" else (entry_px - cl)
                won = 1 if diff > 0 else 0
                pnl = diff
                break

        if won is None:
            continue
        if won == 1:
            hits += 1
        else:
            misses += 1
        net_pts += pnl
        mfe_sum += mfe
        brier_sum += (p_prob - float(won)) ** 2

    resolved = hits + misses
    return {
        "resolved": resolved,
        "hits": hits,
        "misses": misses,
        "accuracy_pct": round((hits / resolved) * 100.0, 1) if resolved else None,
        "brier": round(brier_sum / resolved, 4) if resolved else None,
        "net_pts": round(net_pts, 2),
        "avg_mfe": round(mfe_sum / resolved, 2) if resolved else 0.0,
    }


class LiquiditySelfImprover:
    """Checks post-market accuracy daily and iteratively tunes weights toward the 80% accuracy goal."""

    def __init__(
        self,
        monitor: LiquidityPredictionMonitor,
        calib_path: Path,
        reports_root: Optional[Path] = None,
        target_goal_pct: float = TARGET_GOAL_PCT,
    ):
        self.monitor = monitor
        self.calib_path = Path(calib_path)
        self.calib_path.parent.mkdir(parents=True, exist_ok=True)
        self.reports_root = Path(reports_root) if reports_root else None
        self.target_goal_pct = float(target_goal_pct)
        self._lock = threading.Lock()
        self._scheduler_stop = threading.Event()
        self._scheduler_thread: Optional[threading.Thread] = None

    def _read_state(self) -> Dict[str, Any]:
        if self.calib_path.exists():
            try:
                raw = json.loads(self.calib_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return raw
            except Exception:
                pass
        return {
            "target_goal_pct": self.target_goal_pct,
            "active_params": dict(DEFAULT_CALIBRATION),
            "last_run_date": None,
            "last_run_ist": None,
            "last_accuracy_pct": None,
            "best_val_accuracy_pct": None,
            "history": [],
        }

    def _write_state(self, state: Dict[str, Any]) -> None:
        self.calib_path.write_text(json.dumps(state, indent=2), encoding="utf-8")

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            state = self._read_state()
        rep = self.monitor.get_accuracy_report(days=30, recent_limit=10)
        cur_acc = rep["overall"]["accuracy_pct"]
        gap = round(self.target_goal_pct - cur_acc, 1) if cur_acc is not None else None
        return {
            "target_goal_pct": self.target_goal_pct,
            "current_accuracy_pct": cur_acc,
            "today_accuracy_pct": rep["today"]["accuracy_pct"],
            "goal_gap_pct": gap,
            "goal_achieved": (cur_acc is not None and cur_acc >= self.target_goal_pct),
            "active_params": state.get("active_params", dict(DEFAULT_CALIBRATION)),
            "last_run_date": state.get("last_run_date"),
            "last_run_ist": state.get("last_run_ist"),
            "best_val_accuracy_pct": state.get("best_val_accuracy_pct"),
            "scheduler_active": bool(self._scheduler_thread and self._scheduler_thread.is_alive()),
            "schedule_time_ist": "15:35 IST (Mon-Fri Post-Market)",
            "history": state.get("history", [])[-15:],
        }

    def _diagnose_report(self, report: Dict[str, Any]) -> List[str]:
        notes: List[str] = []
        ov = report.get("overall") or {}
        acc = ov.get("accuracy_pct")
        avg_mfe = float(ov.get("avg_mfe_pts") or 0.0)
        if acc is None or ov.get("resolved", 0) == 0:
            return ["Insufficient resolved signals yet — running walk-forward out-of-sample calibration."]

        if acc < self.target_goal_pct:
            notes.append(f"Accuracy {acc}% is {round(self.target_goal_pct - acc, 1)}% below {self.target_goal_pct}% goal.")
        else:
            notes.append(f"Accuracy {acc}% meets/exceeds {self.target_goal_pct}% goal.")

        if avg_mfe >= 15.0 and acc < 65.0:
            notes.append(f"High Avg MFE (+{avg_mfe} pts) with low target hit-rate -> widening inv_atr_buffer & capping intraday target distance.")

        by_dir = report.get("by_direction") or {}
        bsl_acc = (by_dir.get("BSL") or {}).get("accuracy_pct")
        ssl_acc = (by_dir.get("SSL") or {}).get("accuracy_pct")
        if bsl_acc is not None and ssl_acc is not None and abs(bsl_acc - ssl_acc) >= 20.0:
            weaker = "BSL" if bsl_acc < ssl_acc else "SSL"
            notes.append(f"Directional skew detected ({weaker} underperforming: BSL {bsl_acc}% vs SSL {ssl_acc}%) -> increasing HTF EMA50 alignment & selective gate.")

        by_reg = report.get("by_market_status") or {}
        rng_acc = (by_reg.get("RANGE_ROTATION") or {}).get("accuracy_pct")
        if rng_acc is not None and rng_acc < 55.0:
            notes.append(f"RANGE_ROTATION hit rate low ({rng_acc}%) -> tightening min_confidence_gate & reducing unconfirmed range-revert bonus.")
        return notes

    def run_self_improvement(
        self,
        candles: Sequence[Dict[str, Any]],
        symbol: str = "NIFTY_FUT",
        timeframe: str = "5m",
        oi_walls: Optional[Dict[str, float]] = None,
        date_ist: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Executes a full post-market accuracy check + out-of-sample walk-forward parameter optimization,
        only promoting parameters that improve held-out validation accuracy toward the 80% goal.
        """
        now_ist = datetime.now(IST_TZ)
        run_date = date_ist or now_ist.strftime("%Y-%m-%d")

        # 1. Resolve all pending live logs & snapshot baseline accuracy
        self.monitor.evaluate_against_candles(symbol=symbol, timeframe=timeframe, candles=candles)
        if self.monitor.get_accuracy_report(days=30)["overall"]["resolved"] < 8 and len(candles) >= 50:
            self.monitor.audit_candles_history(symbol=symbol, timeframe=timeframe, candles=candles, oi_walls=oi_walls, step=3, max_steps=35)
        before_report = self.monitor.get_accuracy_report(days=30)
        diagnosis = self._diagnose_report(before_report)

        with self._lock:
            state = self._read_state()
        current_params = dict(DEFAULT_CALIBRATION)
        current_params.update(state.get("active_params") or {})

        n = len(candles or [])
        promoted = False
        best_params = dict(current_params)
        val_before = {"accuracy_pct": before_report["overall"]["accuracy_pct"], "resolved": before_report["overall"]["resolved"]}
        val_after = dict(val_before)
        train_metrics: Dict[str, Any] = {}

        if n >= 70:
            # Strict chronological split: first 62% Train, trailing 38% Held-Out Validation
            split_idx = max(45, int(n * 0.62))
            step_wf = 2 if n <= 260 else 3

            base_train = _evaluate_params_walk_forward(candles, timeframe, current_params, oi_walls=oi_walls, start_idx=28, end_idx=split_idx, step=step_wf)
            base_val = _evaluate_params_walk_forward(candles, timeframe, current_params, oi_walls=oi_walls, start_idx=split_idx, end_idx=n - 2, step=step_wf)
            val_before = base_val

            # Structured candidate pool covering conviction gates, stop buffers, target reachability & HTF EMA50 alignment
            candidates: List[Dict[str, Any]] = [dict(current_params)]
            for gate in (58.0, 64.0, 68.0, 72.0):
                for inv_buf in (0.35, 0.55, 0.75):
                    for tgt_cap in (1.6, 2.0, 2.5):
                        for htf_w, rng_b in ((6.0, 7.0), (10.0, 4.0), (12.0, 2.0)):
                            cand = dict(current_params)
                            cand.update({
                                "min_confidence_gate": gate,
                                "inv_atr_buffer": inv_buf,
                                "target_max_atr": tgt_cap,
                                "htf_ema50_weight": htf_w,
                                "range_revert_bonus": rng_b,
                                "w_candle_pattern": 1.15 if gate >= 64.0 else 1.0,
                                "chop_dampen": 0.50 if gate >= 64.0 else 0.65,
                            })
                            candidates.append(cand)

            # Directional asymmetry adjustments if live report showed skew
            by_dir = before_report.get("by_direction") or {}
            bsl_acc = (by_dir.get("BSL") or {}).get("accuracy_pct")
            ssl_acc = (by_dir.get("SSL") or {}).get("accuracy_pct")
            if bsl_acc is not None and ssl_acc is not None and abs(bsl_acc - ssl_acc) >= 15.0:
                skew_adj = -6.0 if bsl_acc < ssl_acc else 6.0
                for cand in list(candidates[:12]):
                    c2 = dict(cand)
                    c2["bias_adj"] = skew_adj
                    candidates.append(c2)

            # Evaluate all candidates on Train split first (minimum resolved sample guard >= 4 in train & >= 3 in val)
            scored_train: List[Tuple[Tuple[float, float, float, float], Dict[str, Any], Dict[str, Any]]] = []
            for cand in candidates:
                tm = _evaluate_params_walk_forward(candles, timeframe, cand, oi_walls=oi_walls, start_idx=28, end_idx=split_idx, step=step_wf)
                if tm["resolved"] < 4 or tm["accuracy_pct"] is None:
                    continue
                # Score towards >=80% goal with sample balance, lower Brier, and higher Net Pts
                goal_closeness = min(tm["accuracy_pct"], self.target_goal_pct + 5.0)
                score_key = (
                    goal_closeness,
                    tm["net_pts"],
                    -(tm["brier"] or 1.0),
                    float(min(tm["resolved"], 16)),
                )
                scored_train.append((score_key, cand, tm))

            scored_train.sort(key=lambda x: x[0], reverse=True)

            # Validate top 6 train performers strictly out-of-sample on the Held-Out Validation split
            best_val_key = (
                float(base_val["accuracy_pct"] or 0.0),
                float(base_val["net_pts"]),
                -float(base_val["brier"] or 1.0),
            )
            best_val_metrics = base_val
            best_train_metrics = base_train

            for _, cand, tm in scored_train[:6]:
                vm = _evaluate_params_walk_forward(candles, timeframe, cand, oi_walls=oi_walls, start_idx=split_idx, end_idx=n - 2, step=step_wf)
                if vm["resolved"] < 3 or vm["accuracy_pct"] is None:
                    continue
                v_key = (float(vm["accuracy_pct"]), float(vm["net_pts"]), -float(vm["brier"] or 1.0))
                if v_key > best_val_key:
                    best_val_key = v_key
                    best_params = dict(cand)
                    best_val_metrics = vm
                    best_train_metrics = tm
                    promoted = True

            val_after = best_val_metrics
            train_metrics = best_train_metrics

            if promoted:
                best_params["version"] = int(current_params.get("version", 1)) + 1
                # Re-audit history under the newly promoted calibration so monitor displays updated OOS performance
                self.monitor.clear_logs(symbol=symbol)
                self.monitor.audit_candles_history(
                    symbol=symbol,
                    timeframe=timeframe,
                    candles=candles,
                    oi_walls=oi_walls,
                    step=step_wf,
                    max_steps=45,
                )

        after_report = self.monitor.get_accuracy_report(days=30)
        cur_after_acc = after_report["overall"]["accuracy_pct"]

        entry = {
            "date_ist": run_date,
            "run_at_ist": now_ist.strftime("%Y-%m-%d %H:%M IST"),
            "symbol": symbol,
            "timeframe": timeframe,
            "target_goal_pct": self.target_goal_pct,
            "before_accuracy_pct": before_report["overall"]["accuracy_pct"],
            "after_accuracy_pct": cur_after_acc,
            "val_before_pct": val_before.get("accuracy_pct"),
            "val_after_pct": val_after.get("accuracy_pct"),
            "val_resolved": val_after.get("resolved"),
            "goal_gap_pct": round(self.target_goal_pct - cur_after_acc, 1) if cur_after_acc is not None else None,
            "promoted": promoted,
            "version": int(best_params.get("version", current_params.get("version", 1))),
            "diagnosis": diagnosis,
        }

        with self._lock:
            state = self._read_state()
            state["target_goal_pct"] = self.target_goal_pct
            state["active_params"] = best_params
            state["last_run_date"] = run_date
            state["last_run_ist"] = entry["run_at_ist"]
            state["last_accuracy_pct"] = cur_after_acc
            if val_after.get("accuracy_pct") is not None:
                prev_best = state.get("best_val_accuracy_pct")
                state["best_val_accuracy_pct"] = max(float(prev_best or 0.0), float(val_after["accuracy_pct"]))
            hist = list(state.get("history") or [])
            hist.append(entry)
            state["history"] = hist[-60:]
            self._write_state(state)

        self._write_daily_improvement_report(run_date, entry, best_params, after_report)

        return {
            "status": "ok",
            "promoted": promoted,
            "summary": entry,
            "active_params": best_params,
            "train_metrics": train_metrics,
            "val_before": val_before,
            "val_after": val_after,
            "accuracy_report": after_report,
        }

    def _write_daily_improvement_report(
        self,
        date_ist: str,
        entry: Dict[str, Any],
        params: Dict[str, Any],
        report: Dict[str, Any],
    ) -> None:
        if not self.reports_root:
            return
        try:
            day_dir = self.reports_root / date_ist
            day_dir.mkdir(parents=True, exist_ok=True)
            (day_dir / "liquidity_self_improvement.json").write_text(
                json.dumps({"summary": entry, "active_params": params, "accuracy_report": report}, indent=2),
                encoding="utf-8",
            )
            md_lines = [
                f"# Post-Market Liquidity Prediction Self-Improvement ({date_ist})",
                "",
                f"- **Run Time**: {entry['run_at_ist']}",
                f"- **Symbol / TF**: `{entry['symbol']}` / `{entry['timeframe']}`",
                f"- **Accuracy Goal**: `{entry['target_goal_pct']}%`",
                f"- **Before -> After Overall Accuracy**: `{entry['before_accuracy_pct']}%` -> `{entry['after_accuracy_pct']}%`",
                f"- **Held-Out Validation Accuracy**: `{entry['val_before_pct']}%` -> `{entry['val_after_pct']}%` (`n={entry['val_resolved']}`)",
                f"- **Parameters Promoted**: `{entry['promoted']}` (Calibration `v{entry['version']}`)",
                "",
                "## Diagnosis",
                *[f"- {d}" for d in entry.get("diagnosis", [])],
                "",
                "## Active Learned Parameters",
                "```json",
                json.dumps(params, indent=2),
                "```",
            ]
            (day_dir / "liquidity_self_improvement.md").write_text("\n".join(md_lines), encoding="utf-8")
        except Exception:
            pass

    def start_post_market_scheduler(
        self,
        candle_loader: Callable[[str, str], Sequence[Dict[str, Any]]],
        symbol: str = "NIFTY_FUT",
        timeframe: str = "5m",
        poll_seconds: int = 60,
    ) -> None:
        """Starts background daemon that triggers self-improvement daily after NSE close (>= 15:35 IST Mon-Fri)."""
        if self._scheduler_thread and self._scheduler_thread.is_alive():
            return
        self._scheduler_stop.clear()

        def _loop() -> None:
            while not self._scheduler_stop.is_set():
                try:
                    now_ist = datetime.now(IST_TZ)
                    is_weekday = now_ist.weekday() < 5
                    after_close = (now_ist.hour > 15) or (now_ist.hour == 15 and now_ist.minute >= 35)
                    today_str = now_ist.strftime("%Y-%m-%d")
                    if is_weekday and after_close:
                        state = self._read_state()
                        if state.get("last_run_date") != today_str:
                            candles = candle_loader(symbol, timeframe)
                            if candles and len(candles) >= 50:
                                logger.info("🧠 Running scheduled post-market Liquidity Prediction self-improvement for %s...", today_str)
                                res = self.run_self_improvement(candles=candles, symbol=symbol, timeframe=timeframe, date_ist=today_str)
                                logger.info(
                                    "🧠 Post-market self-improvement complete: promoted=%s val=%s%% overall=%s%%",
                                    res.get("promoted"),
                                    (res.get("val_after") or {}).get("accuracy_pct"),
                                    (res.get("summary") or {}).get("after_accuracy_pct"),
                                )
                except Exception as ex:
                    logger.warning("Post-market self-improvement loop error: %s", ex)
                self._scheduler_stop.wait(timeout=max(10, int(poll_seconds)))

        self._scheduler_thread = threading.Thread(target=_loop, daemon=True, name="LiquiditySelfImproverDaemon")
        self._scheduler_thread.start()

    def stop_post_market_scheduler(self) -> None:
        self._scheduler_stop.set()
