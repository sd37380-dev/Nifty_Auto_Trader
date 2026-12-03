"""
Hermes Autonomous Swing Trading Agent.
Operates completely decoupled in the background to scan, monitor, auto-execute,
trail, close, and report on 300-point swing trades (1:6.0 R:R) using strictly
1-Strike ITM contracts on Monthly Expiry without hampering the intraday engine.
"""

from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import platform
import threading
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))
SWING_TRADING_ENABLED: bool = False


def _play_swing_beep(event: str = "ENTRY") -> None:
    """Plays audible Windows host beep chime on swing trade entry/exit."""
    from nifty_trader.core.sound import play_trade_beep
    play_trade_beep(event)


class HermesSwingAgent:
    """Dedicated background agent for swing trade discovery, monitoring, and auto-execution."""

    _instance: Optional["HermesSwingAgent"] = None
    _lock = threading.Lock()

    @classmethod
    def get_instance(cls, root_dir: Optional[Path] = None) -> "HermesSwingAgent":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls(root_dir=root_dir)
        return cls._instance

    def __init__(
        self,
        root_dir: Optional[Path] = None,
        scan_interval_seconds: int = 60,
        enabled: bool = SWING_TRADING_ENABLED,
    ):
        candidates = [
            root_dir,
            Path(__file__).resolve().parent.parent.parent,
            Path("d:/AI_Trading/nifty-autonomous-trader"),
        ]
        resolved_root = next((c for c in candidates if c and (c / "nifty_trader").exists()), None)
        self.root_dir = resolved_root or Path(__file__).resolve().parent.parent.parent
        self.scan_interval: int = max(15, scan_interval_seconds)
        self.enabled: bool = bool(enabled)

        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._state_lock = threading.Lock()
        self.is_running: bool = False
        self.last_scan_time: Optional[str] = None
        self.last_status: str = "INITIALIZED" if self.enabled else "DISABLED (Day-Trade-Only Mode)"
        self.active_swing_trades: List[Dict[str, Any]] = []
        self.closed_swing_trades: List[Dict[str, Any]] = []

        self.state_file = self.root_dir / "data" / "paper_trading" / "swing_trades_state.json"
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self._load_state()

    def _load_state(self) -> None:
        if not self.state_file.exists():
            return
        try:
            payload = json.loads(self.state_file.read_text(encoding="utf-8"))
            self.active_swing_trades = list(payload.get("active_swing_trades", []))
            self.closed_swing_trades = list(payload.get("closed_swing_trades", []))
        except Exception as ex:
            logger.warning("Could not load swing trade state: %s", ex)

    def _save_state(self) -> None:
        try:
            payload = {
                "updated_at": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
                "active_swing_trades": self.active_swing_trades,
                "closed_swing_trades": self.closed_swing_trades[-100:],
            }
            self.state_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception as ex:
            logger.warning("Could not persist swing trade state: %s", ex)

    def start(self, interval_minutes: Optional[int] = None) -> None:
        """Starts the swing agent in background."""
        if interval_minutes:
            self.scan_interval = max(15, interval_minutes * 60)
        self.start_background_monitoring()

    def stop(self) -> None:
        """Stops the swing agent."""
        self.stop_background_monitoring()

    def start_background_monitoring(self) -> None:
        """Starts the dedicated swing trade scanner in a background daemon thread."""
        if not self.enabled:
            self.last_status = "DISABLED (Day-Trade-Only Mode)"
            logger.info("Hermes Swing Trade Agent is DISABLED (day-trade-only mode).")
            return
        if self.is_running:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._agent_loop,
            daemon=True,
            name="Hermes-Swing-Agent-Daemon",
        )
        self._thread.start()
        self.is_running = True
        logger.info("Hermes Swing Trade Agent launched successfully in background daemon mode.")

    def stop_background_monitoring(self) -> None:
        """Gracefully stops the swing agent."""
        self._stop_event.set()
        self.is_running = False

    def _agent_loop(self) -> None:
        """Core periodic agent cycle."""
        try:
            self.run_swing_scan()
        except Exception as e:
            logger.warning("Initial swing scan error: %s", e)

        while not self._stop_event.is_set():
            if self._stop_event.wait(timeout=self.scan_interval):
                break
            try:
                self.run_swing_scan()
            except Exception as e:
                logger.error("Error during background swing scan: %s", e)

    @staticmethod
    def is_nse_market_open(dt: Optional[datetime] = None) -> bool:
        """Strict check: NSE market hours are Mon-Fri 09:15 to 15:30 IST."""
        now = dt or datetime.now(IST)
        if now.weekday() >= 5:
            return False
        market_open = now.replace(hour=9, minute=15, second=0, microsecond=0)
        market_close = now.replace(hour=15, minute=30, second=0, microsecond=0)
        return market_open <= now <= market_close

    def _notify_telegram(self, html_msg: str) -> None:
        try:
            from nifty_trader.notifications.telegram_service import get_telegram_service
            tele = get_telegram_service(self.root_dir)
            if tele.is_configured:
                tele.send_message(html_msg)
        except Exception as ex:
            logger.debug("Swing Telegram notification skipped: %s", ex)

    def _monitor_open_swing_trades(self, current_spot: float) -> List[Dict[str, Any]]:
        """Updates live MTM/trailing SL and auto-closes swing positions on SL or +300 pt Target."""
        if current_spot <= 0:
            return []

        from nifty_trader.market_data.option_chain_service import get_option_chain_service
        ocs = get_option_chain_service(self.root_dir)
        closed_now: List[Dict[str, Any]] = []
        remaining: List[Dict[str, Any]] = []
        now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")

        with self._state_lock:
            for tr in self.active_swing_trades:
                direction = str(tr.get("direction", "BULLISH")).upper()
                entry_spot = float(tr.get("entry_spot", current_spot))
                sl_price = float(tr.get("sl_price", entry_spot - 50.0))
                tgt_price = float(tr.get("tgt_price", entry_spot + 300.0))
                entry_prem = float(tr.get("entry_premium", 250.0))
                qty = int(tr.get("qty", 65))
                strike = int(tr.get("strike", 0) or 0)
                opt_type = str(tr.get("option_type", "CE"))
                expiry = str(tr.get("expiry", ""))

                # Look up live option premium for Monthly ITM contract if available
                live_prem = 0.0
                if strike > 0 and expiry:
                    try:
                        chain = ocs.get_option_chain(tr.get("symbol", "NIFTY"), expiry=expiry)
                        for row in chain.get("strikes", []):
                            if int(row.get("strike", 0)) == strike:
                                live_prem = float(row.get(opt_type.lower(), {}).get("ltp") or 0.0)
                                break
                    except Exception:
                        live_prem = 0.0

                spot_move = (current_spot - entry_spot) if direction == "BULLISH" else (entry_spot - current_spot)
                if live_prem <= 0:
                    live_prem = max(1.0, round(entry_prem + spot_move * 0.65, 2))

                # Trailing SL milestones on index spot
                if direction == "BULLISH":
                    if spot_move >= 180.0 and sl_price < entry_spot + 100.0:
                        sl_price = round(entry_spot + 100.0, 2)
                    elif spot_move >= 100.0 and sl_price < entry_spot:
                        sl_price = round(entry_spot, 2)
                    hit_target = current_spot >= tgt_price
                    hit_sl = current_spot <= sl_price
                else:
                    if spot_move >= 180.0 and sl_price > entry_spot - 100.0:
                        sl_price = round(entry_spot - 100.0, 2)
                    elif spot_move >= 100.0 and sl_price > entry_spot:
                        sl_price = round(entry_spot, 2)
                    hit_target = current_spot <= tgt_price
                    hit_sl = current_spot >= sl_price

                tr["current_spot"] = round(current_spot, 2)
                tr["current_premium"] = round(live_prem, 2)
                tr["sl_price"] = sl_price
                tr["stop_loss"] = sl_price
                tr["mtm_pnl"] = round((live_prem - entry_prem) * qty, 2)

                if hit_target or hit_sl:
                    tr["status"] = "CLOSED"
                    tr["exit_time"] = now_str
                    tr["exit_spot"] = round(current_spot, 2)
                    tr["exit_premium"] = round(live_prem, 2)
                    tr["exit_reason"] = "TARGET_HIT (+300 pts)" if hit_target else "STOP_LOSS_HIT"
                    tr["realized_pnl"] = tr["mtm_pnl"]
                    closed_now.append(tr)
                    self.closed_swing_trades.insert(0, tr)
                else:
                    remaining.append(tr)

            if closed_now or self.active_swing_trades:
                self.active_swing_trades = remaining
                self._save_state()

        for tr in closed_now:
            pnl = float(tr.get("realized_pnl", 0.0))
            _play_swing_beep("EXIT_WIN" if pnl >= 0 else "EXIT_LOSS")
            self._notify_telegram(
                f"🏁 <b>[SWING TRADE CLOSED — {tr['exit_reason']}]</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🎯 <b>{tr['contract']}</b>\n"
                f"💵 Entry: ₹{tr['entry_premium']:.2f} → Exit: ₹{tr['exit_premium']:.2f}\n"
                f"📊 Realized P&amp;L: <b>₹{pnl:+,.2f}</b>\n"
                f"🆔 <code>{tr['trade_id']}</code> | ⏰ {now_str}"
            )
            logger.info("Closed Swing Trade %s (%s) | P&L: ₹%+.2f", tr["trade_id"], tr["exit_reason"], pnl)

        return closed_now

    def run_swing_scan(self, auto_execute: bool = True) -> Dict[str, Any]:
        """Performs full 4-tier scan, monitors open swing trades, and auto-executes triggered setups."""
        now = datetime.now(IST)
        now_str = now.strftime("%Y-%m-%d %H:%M:%S IST")
        if not self.enabled:
            self.last_status = "DISABLED (Day-Trade-Only Mode)"
            return {
                "status": "disabled",
                "timestamp": now_str,
                "agent_state": "DISABLED",
                "is_market_open": self.is_nse_market_open(now),
                "executed_trades": [],
                "closed_trades": [],
                "active_positions": self.active_swing_trades,
            }
        market_open = self.is_nse_market_open(now)

        from nifty_trader.swing.macro_service import get_macro_radar_service
        from nifty_trader.swing.reaction_zone_service import get_reaction_zone_service

        macro_svc = get_macro_radar_service(self.root_dir)
        rz_svc = get_reaction_zone_service(self.root_dir)

        macro = macro_svc.get_macro_radar_telemetry()
        mtfa = rz_svc.get_multi_timeframe_state("NIFTY")
        zones = rz_svc.scan_reaction_zones("NIFTY")
        setups = rz_svc.get_active_swing_setups("NIFTY")
        current_spot = float(zones.get("spot") or mtfa.get("spot") or 0.0)

        closed_trades: List[Dict[str, Any]] = []
        executed_trades: List[Dict[str, Any]] = []

        if market_open:
            closed_trades = self._monitor_open_swing_trades(current_spot)

            if auto_execute:
                for setup in setups:
                    if str(setup.get("status", "")).upper() != "TRIGGERED":
                        continue
                    setup_id = setup.get("setup_id")
                    direction = str(setup.get("direction", "BULLISH")).upper()
                    with self._state_lock:
                        already_open = any(
                            t.get("status") == "OPEN"
                            and (t.get("setup_id") == setup_id or t.get("direction") == direction)
                            for t in self.active_swing_trades
                        )
                    if already_open:
                        continue
                    try:
                        trade_rec = self.execute_swing_paper_trade(setup)
                        executed_trades.append(trade_rec)
                    except Exception as ex:
                        logger.warning("Swing auto-execution skipped for %s: %s", setup_id, ex)

        self.last_scan_time = now_str
        self.last_status = "MONITORING_ACTIVE" if market_open else "EXCHANGE_CLOSED (Standby until 09:15 IST)"

        return {
            "status": "ok",
            "timestamp": now_str,
            "agent_state": "ACTIVE_SCANNING" if market_open else "OFF_MARKET_MONITORING",
            "is_market_open": market_open,
            "macro": macro,
            "mtfa": mtfa,
            "reaction_zones": zones,
            "setups": setups,
            "executed_trades": executed_trades,
            "closed_trades": closed_trades,
            "active_positions": self.active_swing_trades,
        }

    def clear_active_trades(self) -> None:
        """Clears all active/monitored swing trades."""
        with self._state_lock:
            self.active_swing_trades.clear()
            self._save_state()
        logger.info("All active swing trade positions cleared.")

    def get_status(self) -> Dict[str, Any]:
        """Returns the current operational status of the agent."""
        return {
            "is_running": self.is_running,
            "last_scan_time": self.last_scan_time,
            "status": self.last_status,
            "scan_interval_seconds": self.scan_interval,
            "active_trades": self.active_swing_trades,
            "active_positions_count": len(self.active_swing_trades),
            "closed_trades_count": len(self.closed_swing_trades),
        }

    def execute_swing_paper_trade(
        self,
        setup_data: Optional[Dict[str, Any]] = None,
        bypass_market_hours: bool = False,
    ) -> Dict[str, Any]:
        """
        Executes a swing trade enforcing strictly 1-Strike ITM on Monthly Expiry,
        logs state, plays audio alert, dispatches Telegram card, and generates PDF report.
        """
        if not self.enabled:
            raise RuntimeError("Swing trading is disabled (day-trade-only mode).")
        now = datetime.now(IST)
        if not self.is_nse_market_open(now) and not bypass_market_hours:
            raise ValueError(
                f"Exchange Closed: Cannot place trades at {now.strftime('%H:%M:%S IST')}. "
                "NSE Market trading hours are strictly 09:15 - 15:30 IST (Mon-Fri)."
            )

        from nifty_trader.market_data.option_chain_service import get_option_chain_service
        ocs = get_option_chain_service(self.root_dir)

        data = dict(setup_data) if setup_data else {}
        symbol = data.get("symbol", "NIFTY")
        direction = str(data.get("direction", "BULLISH")).upper()
        spot_now = float(data.get("entry_level") or ocs.get_current_spot(symbol) or 25600.0)

        # Always enforce Monthly Expiry + 1-Strike ITM contract selection
        monthly_exp = data.get("expiry") or data.get("monthly_expiry") or ocs.resolve_monthly_expiry(symbol)
        contract_info = ocs.select_itm_contract(
            symbol=symbol,
            spot=spot_now,
            direction=direction,
            expiry=monthly_exp,
            expiry_type="MONTHLY",
        )
        strike = int(data.get("strike") or contract_info["strike"])
        opt_type = str(data.get("option_type") or contract_info["option_type"]).upper()
        entry_premium = float(data.get("premium") or contract_info["premium"])
        lots = int(data.get("lots") or 1)
        lot_size = int(data.get("lot_size") or contract_info["lot_size"])
        qty = lots * lot_size
        exp_display = contract_info["expiry_display"] or monthly_exp

        sl_pts = float(data.get("stop_loss_pts") or 50.0)
        tgt_pts = float(data.get("target_pts") or 300.0)
        if direction == "BULLISH":
            sl_price = float(data.get("stop_loss_price") or round(spot_now - sl_pts, 2))
            tgt_price = float(data.get("target_price") or round(spot_now + tgt_pts, 2))
        else:
            sl_price = float(data.get("stop_loss_price") or round(spot_now + sl_pts, 2))
            tgt_price = float(data.get("target_price") or round(spot_now - tgt_pts, 2))

        contract_label = data.get("recommended_contract") or (
            f"{contract_info['symbol']} {exp_display} {strike} {opt_type} (ITM Monthly)"
        )
        trade_id = f"SWING_{int(now.timestamp())}"

        trade_record = {
            "trade_id": trade_id,
            "setup_id": data.get("setup_id", "SWING_MANUAL"),
            "date": now.strftime("%Y-%m-%d"),
            "entry_time": now.strftime("%Y-%m-%d %H:%M:%S IST"),
            "symbol": symbol,
            "contract": contract_label,
            "strike": strike,
            "option_type": opt_type,
            "moneyness": "ITM",
            "expiry": monthly_exp,
            "expiry_type": "MONTHLY",
            "lots": lots,
            "qty": qty,
            "direction": direction,
            "setup_name": data.get("name", "Liquidity Sweep & FII Squeeze"),
            "entry_spot": round(spot_now, 2),
            "current_spot": round(spot_now, 2),
            "entry_premium": round(entry_premium, 2),
            "current_premium": round(entry_premium, 2),
            "sl_price": round(sl_price, 2),
            "tgt_price": round(tgt_price, 2),
            "target": round(tgt_price, 2),
            "stop_loss": round(sl_price, 2),
            "sl_pts": sl_pts,
            "tgt_pts": tgt_pts,
            "risk_reward": "1 : 6.0",
            "mtm_pnl": 0.0,
            "status": "OPEN",
            "why_selected": data.get(
                "why_selected",
                f"Price tested confluence reaction zone; 1H trigger confirmed 1-Lot ITM {strike} {opt_type} on Monthly Expiry {monthly_exp}.",
            ),
        }

        with self._state_lock:
            self.active_swing_trades.append(trade_record)
            self._save_state()

        _play_swing_beep("ENTRY")

        from nifty_trader.swing.swing_report_service import get_swing_report_service
        pdf_res = get_swing_report_service(self.root_dir).generate_executed_swing_trade_pdf(trade_record)
        trade_record["pdf_report"] = pdf_res.get("pdf_path")

        with self._state_lock:
            self._save_state()

        self._notify_telegram(
            f"🌊 <b>[SWING TRADE AUTO-EXECUTED]</b> ⚡\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🎯 <b>{contract_info['symbol']} {strike} {opt_type} (ITM)</b>\n"
            f"📅 Expiry: <b>{monthly_exp} (Monthly Expiry)</b>\n"
            f"💵 Entry Spot: ₹{spot_now:,.2f} | Opt Entry: ₹{entry_premium:.2f} | {lots} Lot ({qty} Qty)\n"
            f"🛡 SL: ₹{sl_price:,.2f} (-{sl_pts:.0f} pts) | 🚀 Target: ₹{tgt_price:,.2f} (+{tgt_pts:.0f} pts)\n"
            f"⚖ <b>Risk:Reward = 1 : 6.0</b> | 🆔 <code>{trade_id}</code>\n"
            f"📄 Report: <code>{pdf_res.get('pdf_name', '')}</code>"
        )

        logger.info("Executed Swing Trade logged & PDF created: %s (%s)", trade_id, trade_record["contract"])
        return trade_record


def get_swing_agent(root_dir: Optional[Path] = None) -> HermesSwingAgent:
    return HermesSwingAgent.get_instance(root_dir=root_dir)
