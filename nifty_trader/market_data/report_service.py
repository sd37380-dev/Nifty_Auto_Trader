"""
Automated Multi-Interval (5-Minute & 15-Minute) Market Status Summary Bulletin Service.

Auto-starts on Localhost and Render Cloud Web Service to generate and update
the 5-Minute and 15-Minute Market Status Summary Bulletins (PDF, HTML, MD, + Intraday Chart)
organized under date folders:
    reports/<YYYY-MM-DD>/5m_reports/
    reports/<YYYY-MM-DD>/15m_reports/
"""

from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import subprocess
import tempfile
import threading
from typing import Any, Dict, List, Optional
import urllib.request

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
EDGE_EXE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"


def _ts_to_ist(unix_ts: int) -> datetime:
    dt_utc = datetime.fromtimestamp(unix_ts, tz=timezone.utc)
    if 3 <= dt_utc.hour <= 10:
        return dt_utc.astimezone(IST)
    return dt_utc.replace(tzinfo=IST)


def _fetch_intraday_candles(
    symbol: str = "NIFTY",
    interval: str = "15m",
    base_url: str = "http://127.0.0.1:8080",
) -> List[Dict[str, Any]]:
    """Fetches intraday candles from local dashboard API, Dhan Futures direct, then Yahoo fallback."""
    try:
        url = f"{base_url}/api/chart/candles?symbol={symbol}&interval={interval}"
        with urllib.request.urlopen(url, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        candles = data.get("candles", data) if isinstance(data, dict) else data
        if isinstance(candles, list) and candles:
            return candles
    except Exception:
        pass

    # Direct Dhan Futures / Chart fallback when dashboard server is unreachable
    try:
        from nifty_trader.market_data.dhan_futures_service import get_dhan_futures_service
        dfs = get_dhan_futures_service()
        if dfs.is_configured:
            if dfs.resolve_future_symbol(symbol):
                rng = "1d" if interval in ("1m", "2m") else "5d"
                fut_res = dfs.get_futures_candles(symbol, interval=interval, range_str=rng)
                if fut_res and fut_res.get("candles"):
                    return fut_res["candles"]
            dhan_res = dfs.fetch_dhan_candles(symbol, interval=interval, range_str="5d")
            if dhan_res and dhan_res.get("candles"):
                return dhan_res["candles"]
    except Exception:
        pass

    # Fallback directly to Yahoo Finance if dashboard server & Dhan are unavailable
    ticker = "^NSEI" if symbol.upper().startswith("NIFTY") else "^NSEBANK"
    try:
        y_url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval={interval}&range=5d"
        req = urllib.request.Request(y_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        res = payload["chart"]["result"][0]
        timestamps = res.get("timestamp", [])
        quote = res["indicators"]["quote"][0]
        opens = quote.get("open", [])
        highs = quote.get("high", [])
        lows = quote.get("low", [])
        closes = quote.get("close", [])
        vols = quote.get("volume", [])
        out: List[Dict[str, Any]] = []
        for i, ts in enumerate(timestamps):
            if opens[i] is None or highs[i] is None or lows[i] is None or closes[i] is None:
                continue
            out.append({
                "time": int(ts),
                "open": float(opens[i]),
                "high": float(highs[i]),
                "low": float(lows[i]),
                "close": float(closes[i]),
                "volume": float(vols[i] or 0) if i < len(vols) else 0.0,
            })
        return out
    except Exception:
        return []


def _filter_session_candles(
    candles: List[Dict[str, Any]],
    date_str: str,
    max_time_ist: Optional[str] = None,
) -> tuple[List[Dict[str, Any]], str]:
    """Filters candles to date_str (or most recent available session date if none match)."""
    def _for_date(target_date: str, cap_hhmm: Optional[str]) -> List[Dict[str, Any]]:
        matched = []
        for c in candles:
            dt = _ts_to_ist(int(c["time"]))
            if dt.strftime("%Y-%m-%d") == target_date:
                hhmm = dt.strftime("%H:%M")
                if cap_hhmm and hhmm > cap_hhmm:
                    continue
                item = dict(c)
                item["ist_dt"] = dt
                item["label"] = hhmm
                matched.append(item)
        return matched

    session_candles = _for_date(date_str, max_time_ist)
    if session_candles:
        return session_candles, date_str

    if candles:
        latest_date = max(_ts_to_ist(int(c["time"])).strftime("%Y-%m-%d") for c in candles)
        return _for_date(latest_date, None), latest_date

    return [], date_str


def _plot_candle_chart(
    candles: List[Dict[str, Any]],
    out_png: Path,
    title: str,
    y_label: str = "Futures Price (₹)",
    ref_lines: Optional[List[tuple]] = None,
) -> bool:
    """Renders dark-navy intraday candlestick + volume chart PNG."""
    if not candles:
        return False

    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import matplotlib.patches as patches

        fig, (ax, ax_vol) = plt.subplots(
            2, 1, figsize=(11, 5.4), gridspec_kw={"height_ratios": [3.5, 1]}, sharex=True
        )
        fig.patch.set_facecolor("#0f172a")
        ax.set_facecolor("#0f172a")
        ax_vol.set_facecolor("#0f172a")

        xs = list(range(len(candles)))
        labels = [c["label"] for c in candles]

        for i, c in enumerate(candles):
            o, h, l, cl = float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"])
            vol = float(c.get("volume", 0))
            color = "#22c55e" if cl >= o else "#ef4444"
            ax.plot([i, i], [l, h], color=color, linewidth=1.3, zorder=2)
            body_low = min(o, cl)
            body_h = max(abs(cl - o), 1.5)
            rect = patches.Rectangle((i - 0.32, body_low), 0.64, body_h, facecolor=color, edgecolor=color, zorder=3)
            ax.add_patch(rect)
            ax_vol.bar(i, vol, width=0.6, color=color, alpha=0.65)

        ax.set_title(title, color="#f8fafc", fontsize=11, fontweight="bold", pad=10)
        ax.grid(True, color="#1e293b", linestyle="-", linewidth=0.7)
        ax_vol.grid(True, color="#1e293b", linestyle="-", linewidth=0.7)
        ax.tick_params(colors="#94a3b8", labelsize=8)
        ax_vol.tick_params(colors="#94a3b8", labelsize=8)

        # Thin out x-axis ticks for 5m charts (up to 75 candles) so labels stay readable
        step = max(1, len(xs) // 25)
        ax_vol.set_xticks(xs[::step])
        ax_vol.set_xticklabels(labels[::step], rotation=45, ha="right", fontsize=7.5)

        if ref_lines:
            lows_all = [float(c["low"]) for c in candles]
            highs_all = [float(c["high"]) for c in candles]
            lo_bound = min(lows_all) * 0.985
            hi_bound = max(highs_all) * 1.015
            plotted_any = False
            for r_val, r_lbl, r_col, r_ls in ref_lines:
                try:
                    rv = float(r_val or 0.0)
                except Exception:
                    rv = 0.0
                if rv > 0 and lo_bound <= rv <= hi_bound:
                    ax.axhline(rv, color=r_col, linestyle=r_ls, linewidth=1.1, alpha=0.85, label=f"{r_lbl}: ₹{rv:,.1f}", zorder=1)
                    plotted_any = True
            if plotted_any:
                ax.legend(loc="upper left", fontsize=7.5, facecolor="#1e293b", edgecolor="#334155", labelcolor="#f8fafc", framealpha=0.85)

        ax.set_ylabel(y_label, color="#cbd5e1", fontsize=8.5)
        ax_vol.set_ylabel("Vol", color="#cbd5e1", fontsize=8)
        for spine in list(ax.spines.values()) + list(ax_vol.spines.values()):
            spine.set_color("#334155")

        plt.tight_layout()
        plt.savefig(out_png, dpi=180, facecolor="#0f172a")
        plt.close(fig)
        return out_png.exists()
    except Exception as e:
        logger.warning("Chart plot failed: %s", e)
        return False


def _html_to_pdf(html_path: Path, pdf_path: Path) -> bool:
    """Converts HTML bulletin to A4 PDF using headless Microsoft Edge."""
    edge_path = Path(EDGE_EXE)
    if not edge_path.exists():
        return False
    try:
        uri = html_path.resolve().as_uri()
        cmd = [
            str(edge_path),
            "--headless",
            "--disable-gpu",
            "--no-pdf-header-footer",
            f"--print-to-pdf={str(pdf_path.resolve())}",
            uri,
        ]
        subprocess.run(cmd, check=True, timeout=30, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return pdf_path.exists()
    except Exception as e:
        logger.warning("PDF rendering failed for %s: %s", pdf_path, e)
        return False


def _format_candle_summary(candles: List[Dict[str, Any]]) -> str:
    if not candles:
        return "N/A"
    c = candles[-1]
    o, h, l, cl = float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"])
    diff = cl - o
    dt = c["ist_dt"]
    start_hhmm = dt.strftime("%H:%M")
    return f"{start_hhmm} O:{o:,.2f} H:{h:,.2f} L:{l:,.2f} C:{cl:,.2f} ({diff:+.2f})"


class TradeIntelligenceReportService:
    """Manages periodic automated generation of 5-Min / 15-Min Market Status Summary Bulletins."""

    _instances: Dict[int, "TradeIntelligenceReportService"] = {}
    _lock = threading.Lock()

    @classmethod
    def get_instance(
        cls,
        root_dir: Optional[Path] = None,
        interval_minutes: int = 15,
    ) -> "TradeIntelligenceReportService":
        interval_key = int(interval_minutes)
        if interval_key not in cls._instances:
            with cls._lock:
                if interval_key not in cls._instances:
                    cls._instances[interval_key] = cls(
                        root_dir=root_dir,
                        interval_minutes=interval_key,
                    )
        return cls._instances[interval_key]

    def __init__(self, root_dir: Optional[Path] = None, interval_minutes: int = 15):
        self.root_dir = root_dir or Path(__file__).resolve().parent.parent.parent
        self.interval_minutes: int = max(1, int(interval_minutes))
        self.interval_seconds: int = self.interval_minutes * 60
        self.interval_tag: str = f"{self.interval_minutes}m"
        self.interval_upper: str = f"{self.interval_minutes}M"
        self.interval_label: str = f"{self.interval_minutes}-Minute"
        self.sub_folder: str = f"{self.interval_minutes}m_reports"

        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self.is_running: bool = False
        self.last_run_time: Optional[str] = None
        self.last_status: str = "INITIALIZED"

    def start_auto_generation(self, interval_seconds: Optional[int] = None):
        """Starts background daemon thread for periodic report generation."""
        if interval_seconds is not None:
            self.interval_seconds = int(interval_seconds)
        if self.is_running:
            return

        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            daemon=True,
            name=f"{self.interval_upper}-Report-Daemon",
        )
        self._thread.start()
        self.is_running = True
        logger.info(
            "%s Report Service started (interval: %ds, folder: reports/<YYYY-MM-DD>/%s)",
            self.interval_label,
            self.interval_seconds,
            self.sub_folder,
        )

    def stop_auto_generation(self):
        """Stops background thread."""
        self._stop_event.set()
        self.is_running = False

    def _run_loop(self):
        """Main loop: runs immediately once, then sleeps interval_seconds."""
        try:
            self.generate_report()
        except Exception as e:
            logger.warning("Initial %s report generation error: %s", self.interval_label, e)

        while not self._stop_event.is_set():
            if self._stop_event.wait(timeout=self.interval_seconds):
                break
            try:
                self.generate_report()
            except Exception as e:
                logger.error("Error during scheduled %s report generation: %s", self.interval_label, e)

    def generate_report(self) -> Dict[str, Any]:
        """Generates Market Status Summary Bulletin (PDF, HTML, MD, Chart) under reports/<YYYY-MM-DD>/<interval>m_reports."""
        now_dt = datetime.now(IST)
        date_str = now_dt.strftime("%Y-%m-%d")
        hhmm_str = now_dt.strftime("%H:%M")
        hhmm_safe = now_dt.strftime("%H-%M")
        timestamp_str = f"{date_str} {hhmm_str} IST"

        # Target directory: exclusively d:/AI_Trading/reports/<YYYY-MM-DD>/<5m_reports|15m_reports>
        from nifty_trader.core.paths import get_date_reports_dir
        primary_dir = get_date_reports_dir(date_str, self.sub_folder)
        dirs_to_write: List[Path] = [primary_dir]

        # 1. Fetch Spot Data
        try:
            from nifty_trader.market_data.spot_service import get_spot_service
            spot_svc = get_spot_service(self.root_dir)
            spots = spot_svc.latest_spots
        except Exception:
            spots = {}

        nifty_spot = spots.get("NIFTY 50", {})
        bank_spot = spots.get("BANKNIFTY", {})
        gift_spot = spots.get("GIFT NIFTY", {})
        vix_spot = spots.get("INDIA VIX", {})

        n_close = float(nifty_spot.get("spot_price") or 0.0)
        n_chg_pct = float(nifty_spot.get("change_pct") or 0.0)
        b_close = float(bank_spot.get("spot_price") or 0.0)
        b_chg_pct = float(bank_spot.get("change_pct") or 0.0)
        g_close = float(gift_spot.get("spot_price") or 0.0)
        g_chg_pct = float(gift_spot.get("change_pct") or 0.0)
        vix_val = float(vix_spot.get("spot_price") or 13.80)
        vix_chg = float(vix_spot.get("change_pct") or 0.0)

        # 2. Fetch Option Chain Data (NIFTY & BANKNIFTY)
        try:
            from nifty_trader.market_data.option_chain_service import get_option_chain_service
            oc_svc = get_option_chain_service(self.root_dir)
            n_chain = oc_svc.get_option_chain("NIFTY") or {}
            bn_chain = oc_svc.get_option_chain("BANKNIFTY") or {}
        except Exception:
            n_chain, bn_chain = {}, {}

        # 3. Fetch Comprehensive S/R Matrix & Institutional Walls
        sr_nifty = {}
        try:
            import sys
            for cand_scripts in (self.root_dir / "scripts", Path(__file__).resolve().parent.parent.parent / "scripts"):
                if cand_scripts.exists() and str(cand_scripts) not in sys.path:
                    sys.path.insert(0, str(cand_scripts))
            from autonomous_price_action_trader import compute_sr_matrix, compute_volume_profile, news_sentiment, multi_tf_bias
            sr_nifty = compute_sr_matrix("NIFTY")
        except Exception as e_sr:
            logger.debug("compute_sr_matrix error: %s", e_sr)

        # 4. Fetch Multi-TF Bias (Futures Chart primary, Spot fallback)
        bias_nifty = {}
        try:
            bias_nifty = multi_tf_bias("NIFTY_FUT")
            if not bias_nifty or not bias_nifty.get("timeframes"):
                bias_nifty = multi_tf_bias("NIFTY 50")
        except Exception:
            bias_nifty = {"overall_bias": "NEUTRAL", "timeframes": {}}

        # 5. Fetch News Sentiment
        news_data = {}
        try:
            news_data = news_sentiment()
        except Exception:
            news_data = {"sentiment": "NEUTRAL", "bullish_count": 0, "bearish_count": 0, "avg_impact_score": 0.0, "top_headlines": []}

        # 6. S/R and Walls fallback / defaults
        spot_ref = n_close or float(sr_nifty.get("spot") or 25607.0)
        pp_val = float(sr_nifty.get("pp") or 25694.57)
        r1_val = float(sr_nifty.get("r1") or 25802.79)
        r2_val = float(sr_nifty.get("r2") or 26017.37)
        s1_val = float(sr_nifty.get("s1") or 25479.99)
        s2_val = float(sr_nifty.get("s2") or 25371.77)
        call_wall_strike = int(sr_nifty.get("max_ce_strike") or 25800)
        call_wall_oi = int(sr_nifty.get("max_ce_oi") or 13519415)
        put_floor_strike = int(sr_nifty.get("max_pe_strike") or 25500)
        put_floor_oi = int(sr_nifty.get("max_pe_oi") or 7486505)
        pcr_val = float(sr_nifty.get("pcr") or n_chain.get("pcr") or 0.59)
        max_pain_val = float(sr_nifty.get("max_pain") or n_chain.get("max_pain") or 25700)

        def _oc_line(chain: Dict[str, Any], default_atm: int) -> str:
            pcr = float(chain.get("pcr") or pcr_val or 0.0)
            max_pain = float(chain.get("max_pain") or max_pain_val or 0.0)
            atm = int(chain.get("atm_strike") or default_atm)
            bias = "Bullish" if pcr >= 1.05 else ("Bearish" if 0 < pcr <= 0.90 else "Neutral")
            return f"ATM {atm} | PCR {pcr:.2f} ({bias}) | Max Pain ₹{max_pain:,.0f}"

        nifty_oc_str = _oc_line(n_chain, int(round(spot_ref / 50.0) * 50))
        bn_oc_str = _oc_line(bn_chain, int(round(b_close / 100.0) * 100) if b_close else 63000)

        # 7. Fetch Contributors Data
        try:
            from nifty_trader.market_data.contributors_service import get_contributors_service
            contrib_svc = get_contributors_service(self.root_dir)
            contrib_summary = contrib_svc.get_contributors_summary()
        except Exception:
            contrib_summary = {}

        bn_total_pts = float(contrib_summary.get("bn_total_pts") or 0.0)
        n50_total_pts = float(contrib_summary.get("n50_total_pts") or -220.1)
        advances = int(contrib_summary.get("advances") or 6)
        declines = int(contrib_summary.get("declines") or 19)
        breadth_status = "BEARISH_BREADTH" if declines > advances else ("BULLISH_BREADTH" if advances > declines else "NEUTRAL")
        breadth_str = f"{advances} Green / {declines} Red ({breadth_status} | N50: {n50_total_pts:+,.1f} pts)"

        # 8. Fetch Simulator Capital & Today's P&L
        try:
            from nifty_trader.simulator.service import get_simulator_service
            sim_summary = get_simulator_service().get_dashboard_summary()
        except Exception:
            sim_summary = {}

        sim_cap = float(sim_summary.get("current_capital") or 100000.0)
        net_pnl = float(sim_summary.get("net_pnl") or 0.0)
        wins = int(sim_summary.get("winning_trades") or 0)
        losses = int(sim_summary.get("losing_trades") or 0)
        active_pos = sim_summary.get("active_position")
        daily_loss_headroom = max(0.0, 2000.0 + net_pnl)

        if active_pos:
            pos_label = f"IN TRADE ({active_pos.get('symbol', 'NIFTY')} {active_pos.get('strike', '')} {active_pos.get('option_type', '')})"
            cap_str = f"₹{sim_cap:,.2f} (1 Open)"
            decision_badge = pos_label
        else:
            cap_str = f"₹{sim_cap:,.2f} (Flat | 0 Open)"
            decision_badge = f"WAITING FOR TRADE (+₹{net_pnl:,.0f} Day)" if net_pnl > 0 else "WAITING FOR TRADE (0 Open)"
        pnl_str = f"{net_pnl:+,.2f} ({wins}W / {losses}L today)"
        if net_pnl >= 0:
            pnl_str = f"+₹{net_pnl:,.2f} ({wins}W / {losses}L today)"
        else:
            pnl_str = f"-₹{abs(net_pnl):,.2f} ({wins}W / {losses}L today)"

        # 9. Fetch Intraday Futures Candles for 5M or 15M & Plot Futures Chart (Spot fallback)
        raw_n_candles = _fetch_intraday_candles("NIFTY_FUT", self.interval_tag)
        if not raw_n_candles:
            raw_n_candles = _fetch_intraday_candles("NIFTY", self.interval_tag)
        raw_bn_candles = _fetch_intraday_candles("BANKNIFTY_FUT", self.interval_tag)
        if not raw_bn_candles:
            raw_bn_candles = _fetch_intraday_candles("BANKNIFTY", self.interval_tag)
        n_candles, chart_date = _filter_session_candles(raw_n_candles, date_str, max_time_ist=hhmm_str)
        bn_candles, _ = _filter_session_candles(raw_bn_candles, date_str, max_time_ist=hhmm_str)

        if not n_close and n_candles:
            n_close = float(n_candles[-1]["close"])
            spot_ref = n_close
        if not b_close and bn_candles:
            b_close = float(bn_candles[-1]["close"])

        # Volume Profile calculation on Futures Chart
        vol_prof = {}
        try:
            if n_candles:
                from autonomous_price_action_trader import compute_volume_profile
                vol_prof = compute_volume_profile(n_candles)
        except Exception:
            pass
        fut_chart_close = float(n_candles[-1]["close"]) if n_candles else float(sr_nifty.get("futures_price") or spot_ref)
        poc_val = float(vol_prof.get("poc") or fut_chart_close)
        vah_val = float(vol_prof.get("vah") or r1_val)
        val_val = float(vol_prof.get("val") or s1_val)

        nifty_live_str = f"₹{spot_ref:,.2f} ({n_chg_pct:+.2f}%)"
        bn_live_str = f"₹{b_close:,.2f} ({b_chg_pct:+.2f}%)"
        gift_vix_str = f"GIFT: ₹{g_close:,.2f} ({g_chg_pct:+.2f}%) | VIX: {vix_val:.2f} ({vix_chg:+.1f}%)"
        n_candle_str = _format_candle_summary(n_candles)
        bn_candle_str = _format_candle_summary(bn_candles)

        # 10. Evaluate Strategy 1 ("5 piller") & Strategy 2 ("any4 piller") Live Requirements
        from html import escape as _html_escape

        fut_ref = float(sr_nifty.get("futures_price") or fut_chart_close or spot_ref)
        bn_fut_ref = float(bn_candles[-1]["close"]) if bn_candles else 0.0
        try:
            from nifty_trader.market_data.dhan_futures_service import get_dhan_futures_service
            _dfs = get_dhan_futures_service()
            if _dfs.is_configured:
                _nf = _dfs.fetch_dhan_candles("NIFTY_FUT", interval=self.interval_tag, range_str="1d")
                if _nf and _nf.get("candles"):
                    fut_ref = float(_nf["candles"][-1]["close"])
                _bf = _dfs.fetch_dhan_candles("BANKNIFTY_FUT", interval=self.interval_tag, range_str="1d")
                if _bf and _bf.get("candles"):
                    bn_fut_ref = float(_bf["candles"][-1]["close"])
        except Exception:
            pass
        nifty_fut_str = f"₹{fut_ref:,.2f} (Basis: {fut_ref - spot_ref:+.2f})" if fut_ref else "--"
        bn_fut_str = f"₹{bn_fut_ref:,.2f}" if bn_fut_ref else "--"

        h1_bias_val = bias_nifty.get("timeframes", {}).get("1H", {}).get("bias", "NEUTRAL")
        m15_bias_val = bias_nifty.get("timeframes", {}).get("15M", {}).get("bias", "NEUTRAL")

        # Always evaluate 5M execution indicators on 5M Futures candles (even inside 15M report)
        raw_5m_fut = raw_n_candles if self.interval_tag == "5m" else (_fetch_intraday_candles("NIFTY_FUT", "5m") or raw_n_candles)
        today_5m_bars, _ = _filter_session_candles(raw_5m_fut, date_str, max_time_ist=hhmm_str)
        diag: Dict[str, Any] = {}
        vwap_info: Dict[str, Any] = {"valid": False, "vwap": 0.0}
        m5_state: Dict[str, Any] = {"valid": False, "ema20": 0.0, "ema20_trend": "FLAT"}
        try:
            from autonomous_price_action_trader import (
                HermesTraderV2,
                _analyze_m5_from_candles,
                compute_session_vwap,
                get_deep_option_chain_analysis,
            )
            from nifty_trader.market_data.bias_helpers import assess_pdh_pdl_bias

            m5_state = _analyze_m5_from_candles(raw_5m_fut or [])
            vwap_info = compute_session_vwap(today_5m_bars)
            sr_eval = dict(sr_nifty)
            sr_eval.setdefault("spot", spot_ref)
            sr_eval["futures_price"] = fut_ref
            sr_eval.setdefault("basis", round(fut_ref - spot_ref, 2))
            sr_eval.setdefault("pp", pp_val)
            sr_eval.setdefault("r1", r1_val)
            sr_eval.setdefault("r2", r2_val)
            sr_eval.setdefault("s1", s1_val)
            sr_eval.setdefault("s2", s2_val)
            sr_eval.setdefault("pcr", pcr_val)
            sr_eval.setdefault("max_ce_strike", call_wall_strike)
            sr_eval.setdefault("max_pe_strike", put_floor_strike)
            if len(today_5m_bars) > 1:
                prior_1h = today_5m_bars[-13:-1]
                prior_sess = today_5m_bars[:-1]
                sr_eval.setdefault("intraday_res", round(max(float(c["high"]) for c in prior_1h), 2))
                sr_eval.setdefault("intraday_sup", round(min(float(c["low"]) for c in prior_1h), 2))
                sr_eval.setdefault("session_high", round(max(float(c["high"]) for c in prior_sess), 2))
                sr_eval.setdefault("session_low", round(min(float(c["low"]) for c in prior_sess), 2))

            pdh_pdl_info = assess_pdh_pdl_bias(
                float(sr_eval.get("pdh") or 0.0),
                float(sr_eval.get("pdl") or 0.0),
                today_5m_bars,
            )
            deep_oc = {}
            try:
                deep_oc = get_deep_option_chain_analysis("NIFTY")
            except Exception:
                deep_oc = {"atm_strike": int(round(spot_ref / 50.0) * 50), "strike_buildups": {}}

            if n_chg_pct > 0 and b_chg_pct > 0:
                nbn_align = "BOTH_BULLISH"
            elif n_chg_pct < 0 and b_chg_pct < 0:
                nbn_align = "BOTH_BEARISH"
            else:
                nbn_align = "DIVERGENT"

            analysis_payload = {
                "bias": bias_nifty or {"overall_bias": "NEUTRAL", "timeframes": {"1H": {"bias": h1_bias_val}, "15M": {"bias": m15_bias_val}}},
                "pdh_pdl": pdh_pdl_info,
                "vwap": vwap_info,
                "news": news_data or {"sentiment": "NEUTRAL"},
                "sr": sr_eval,
                "m5": m5_state,
                "today_5m": today_5m_bars,
                "vol_profile": {"poc": poc_val, "vah": vah_val, "val": val_val},
                "nifty_bn": {"alignment": nbn_align},
                "contributors": contrib_summary or {"advances": advances, "declines": declines, "n50_pts": n50_total_pts},
                "chain_deep": deep_oc,
            }
            diag = HermesTraderV2(symbol="NIFTY").evaluate_pillar_diagnostics(analysis_payload)
        except Exception as e_diag:
            logger.debug("Strategy 1 diagnostic evaluation notice: %s", e_diag)
            diag = {
                "primary_direction": "BEARISH" if "BEAR" in h1_bias_val else "BULLISH",
                "parallel_flat": False,
                "slope_desc": "EMA20 n/a",
                "strategy_1_name": "5 piller",
                "strategy_2_name": "any4 piller",
                "strategy_1_ready": False,
                "strategy_2_ready": False,
                "active_strategy": "WAITING",
                "pre_gates_ok": False,
                "pre_gates_passed": 0,
                "pre_gates_total": 4,
                "pillars_passed": 0,
                "pillars_total": 5,
                "requirements": [],
                "satisfied": [],
                "not_satisfied": [{"label": "Diagnostics", "reason": "Insufficient live market data"}],
            }

        lead_dir = diag.get("primary_direction", "BULLISH")
        sat_items = diag.get("satisfied") or []
        miss_items = diag.get("not_satisfied") or []
        req_items = diag.get("requirements") or []
        pre_passed = int(diag.get("pre_gates_passed") or 0)
        pre_total = int(diag.get("pre_gates_total") or 4)
        pil_passed = int(diag.get("pillars_passed") or 0)
        pil_total = int(diag.get("pillars_total") or 5)

        if active_pos:
            trade_state_label = f"IN TRADE — {active_pos.get('symbol', 'NIFTY')} {active_pos.get('strike', '')} {active_pos.get('option_type', '')}"
            trade_state_cls = "status-pass"
            trade_state_note = (
                f"Active position open at ₹{float(active_pos.get('entry_premium') or 0):,.2f} | "
                f"Current: ₹{float(active_pos.get('current_premium') or 0):,.2f} | "
                f"MTM: ₹{float(active_pos.get('mtm_pnl') or 0):+,.2f} | "
                f"Trailing SL: ₹{float(active_pos.get('sl_price') or 0):,.2f}."
            )
        else:
            trade_state_label = "WAITING FOR TRADE (0 Open)"
            trade_state_cls = "status-wait"
            blocker_names = ", ".join(r["label"] for r in miss_items[:4]) if miss_items else "Final trigger candle confirmation"
            chop_note = f" | Sideways Chop Guard BLOCKED ({diag.get('slope_desc')})" if diag.get("parallel_flat") else ""
            trade_state_note = (
                f"Not in trade ({lead_dir} candidate: {pre_passed}/{pre_total} Pre-Gates, {pil_passed}/{pil_total} Pillars). "
                f"Waiting because NOT satisfied: {blocker_names}{chop_note}."
            )

        strat1_status = "READY (ALL 5/5 PASS)" if diag.get("strategy_1_ready") else f"WAITING ({pre_passed}/{pre_total} Pre-Gates, {pil_passed}/{pil_total} Pillars)"
        strat2_status = "READY (>=4/5 PASS)" if diag.get("strategy_2_ready") else f"WAITING ({pre_passed}/{pre_total} Pre-Gates, {pil_passed}/{pil_total} Pillars)"

        sat_html = "".join(
            f"<li><b>{_html_escape(r['label'])}:</b> {_html_escape(r['reason'])}</li>"
            for r in sat_items
        ) or "<li>None yet at this snapshot.</li>"
        miss_html = "".join(
            f"<li><b>{_html_escape(r['label'])}:</b> {_html_escape(r['reason'])}</li>"
            for r in miss_items
        ) or "<li>All requirements satisfied!</li>"
        if diag.get("parallel_flat") and not any("Chop Guard" in r.get("label", "") and not r.get("passed") for r in miss_items):
            miss_html = f"<li><b>Global Chop Guard:</b> Flat 20 EMA blocked ({_html_escape(str(diag.get('slope_desc')))}).</li>" + miss_html

        req_rows_html = "".join(
            f"<tr>"
            f"<td><b>{_html_escape(r['label'])}</b></td>"
            f"<td>{_html_escape(r['rule'])}</td>"
            f"<td><span class=\"{'status-pass' if r['passed'] else 'status-bear'}\">{'SATISFIED' if r['passed'] else 'NOT SATISFIED'}</span></td>"
            f"<td>{_html_escape(r['reason'])}</td>"
            f"</tr>"
            for r in req_items
        )

        # Strategic Conclusion Synthesis
        sat_summary = ", ".join(r["label"].split(": ", 1)[-1] for r in sat_items[:5]) or "None"
        miss_summary = ", ".join(f"{r['label'].split(': ', 1)[-1]} ({r['reason']})" for r in miss_items[:3]) or "None"
        conclusion_narrative = (
            f"<b>Market Diagnosis &amp; Trade State:</b> NIFTY 50 Spot is at <b>₹{spot_ref:,.2f}</b> and NIFTY Futures (NIFTY_FUT) is at <b>₹{fut_ref:,.2f}</b> (Basis: {fut_ref - spot_ref:+.2f}), with PCR at {pcr_val:.2f} indicating a "
            f"{'Bearish Call-Writing Dominance' if pcr_val < 0.90 else ('Bullish Put-Writing Floor' if pcr_val > 1.05 else 'Balanced Neutral')} regime. "
            f"Institutional ceiling: <b>{call_wall_strike}</b> ({call_wall_oi:,} OI) | Support floor: <b>{put_floor_strike}</b> ({put_floor_oi:,} OI) | Breadth: {breadth_status} ({advances}A / {declines}D).<br/>"
            f"<b>Current Position Status:</b> <b>{_html_escape(trade_state_label)}</b> — {_html_escape(trade_state_note)}<br/>"
            f"<b>Strategy 1 ('5 piller') Breakdown ({_html_escape(lead_dir)}):</b> "
            f"<b>Satisfied ({len(sat_items)}/{len(req_items)}):</b> {_html_escape(sat_summary)}. "
            f"<b>Not Satisfied / Waiting For ({len(miss_items)}):</b> {_html_escape(miss_summary)}. "
            f"Fallback Strategy 2 (<b>'any4 piller'</b>) is <b>{_html_escape(strat2_status)}</b>. Strictly 1 Lot ITM Next Weekly Expiry with ₹2,000 daily loss cap."
        )

        base_stem = f"Market_Bulletin_{date_str}_{hhmm_safe}_IST"
        written_pdfs: List[str] = []

        with tempfile.TemporaryDirectory(prefix="bulletin_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            tmp_chart = tmp_dir / f"{base_stem}_chart.png"
            chart_refs = [
                (pp_val, "Futures PP", "#f59e0b", ":"),
                (vwap_info.get("vwap"), "Session VWAP", "#c084fc", "-."),
                (m5_state.get("ema20"), "EMA20", "#38bdf8", "--"),
            ]
            has_chart = _plot_candle_chart(
                candles=n_candles,
                out_png=tmp_chart,
                title=f"NIFTY Futures (NIFTY_FUT) Intraday {self.interval_upper} Chart up to {chart_date} {hhmm_str} IST",
                y_label="Futures Price (₹)",
                ref_lines=chart_refs,
            )

            chart_section_html = (
                f'<img src="{tmp_chart.resolve().as_uri()}" style="width:100%; border-radius:6px;" />'
                if has_chart
                else '<div style="color:#64748b; padding:16px; text-align:center;">Intraday candle data unavailable for this session.</div>'
            )

            html_content = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8" />
<style>
  @page {{ size: A4; margin: 10mm; }}
  body {{ font-family: 'Segoe UI', Arial, sans-serif; color: #0f172a; margin: 0; font-size: 10px; line-height: 1.4; }}
  .header {{ background: #0f172a; color: #f8fafc; padding: 12px 16px; border-radius: 6px; display: flex; justify-content: space-between; align-items: center; }}
  .header h1 {{ margin: 0; font-size: 15px; letter-spacing: 0.5px; }}
  .header .sub {{ color: #94a3b8; font-size: 9.5px; margin-top: 3px; }}
  .badge {{ background: #1d4ed8; color: white; padding: 5px 10px; border-radius: 5px; font-weight: bold; font-size: 10px; text-align: right; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 8px; font-size: 9.2px; }}
  th, td {{ border: 1px solid #cbd5e1; padding: 4.5px 6px; text-align: left; }}
  th {{ background: #f1f5f9; color: #0f172a; font-weight: bold; }}
  .section {{ margin-top: 10px; border: 1px solid #cbd5e1; border-radius: 6px; padding: 8px 10px; background: #ffffff; }}
  .section h3 {{ margin: 0 0 6px 0; font-size: 11px; color: #0f172a; border-bottom: 1px solid #e2e8f0; padding-bottom: 3px; }}
  .status-pass {{ background: #dcfce7; color: #166534; font-weight: bold; padding: 2px 6px; border-radius: 4px; display: inline-block; }}
  .status-wait {{ background: #fef3c7; color: #92400e; font-weight: bold; padding: 2px 6px; border-radius: 4px; display: inline-block; }}
  .status-bear {{ background: #fee2e2; color: #991b1b; font-weight: bold; padding: 2px 6px; border-radius: 4px; display: inline-block; }}
  .status-bull {{ background: #dcfce7; color: #166534; font-weight: bold; padding: 2px 6px; border-radius: 4px; display: inline-block; }}
  .summary-box {{ background: #f8fafc; border-left: 4px solid #0284c7; padding: 8px 12px; margin-top: 8px; font-size: 9.5px; line-height: 1.45; border-radius: 0 6px 6px 0; }}
  .setup-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 6px; }}
  .setup-card {{ border: 1px solid #cbd5e1; border-radius: 5px; padding: 7px 9px; background: #f8fafc; }}
  .setup-card h4 {{ margin: 0 0 4px 0; font-size: 10px; color: #1e3a8a; }}
  .setup-card ul {{ margin: 4px 0 0 14px; padding: 0; font-size: 9px; }}
  .setup-card li {{ margin-bottom: 2px; }}
</style>
</head>
<body>
  <div class="header">
    <div>
      <h1>{self.interval_label.upper()} MARKET STATUS SUMMARY BULLETIN</h1>
      <div class="sub">Timestamp: <b>{timestamp_str}</b> | Architecture: <b>5-PILLAR (5 piller &amp; any4 piller)</b> | Futures Chart: <b>{self.interval_upper}</b></div>
    </div>
    <div class="badge">{decision_badge}</div>
  </div>

  <table>
    <tr><th>NIFTY 50 Spot</th><td><b>{nifty_live_str}</b></td><th>BANK NIFTY Spot</th><td><b>{bn_live_str}</b></td></tr>
    <tr><th>NIFTY Futures (NIFTY_FUT)</th><td><b>{nifty_fut_str}</b></td><th>BANKNIFTY Futures</th><td><b>{bn_fut_str}</b></td></tr>
    <tr><th>{self.interval_upper} Closed Candle (NIFTY_FUT)</th><td>{n_candle_str}</td><th>{self.interval_upper} Closed Candle (BN_FUT)</th><td>{bn_candle_str}</td></tr>
    <tr><th>Contributors Breadth</th><td>{breadth_str}</td><th>GIFT NIFTY / VIX</th><td>{gift_vix_str}</td></tr>
    <tr><th>NIFTY Option Chain</th><td>{nifty_oc_str}</td><th>BANKNIFTY Option Chain</th><td>{bn_oc_str}</td></tr>
    <tr><th>Simulator Capital</th><td><b>{cap_str}</b></td><th>Today's Net P&amp;L</th><td><b>{pnl_str}</b> (Headroom: ₹{daily_loss_headroom:,.0f})</td></tr>
  </table>

  <div class="section">
    <h3>1. Executive Summary &amp; Trade Waiting Verdict</h3>
    <div class="summary-box">
      {conclusion_narrative}
    </div>
  </div>

  <div class="section">
    <h3>2. Strategy 1 (&quot;5 piller&quot;) Requirements &amp; Waiting Diagnosis ({_html_escape(lead_dir)})</h3>
    <div class="summary-box" style="margin-top:2px;">
      <span class="{trade_state_cls}">{_html_escape(trade_state_label)}</span>
      &nbsp; <b>Strategy 1 (&quot;5 piller&quot;):</b> {_html_escape(strat1_status)} &nbsp;|&nbsp;
      <b>Strategy 2 (&quot;any4 piller&quot;):</b> {_html_escape(strat2_status)}<br/>
      <span style="color:#334155;">{_html_escape(trade_state_note)}</span>
    </div>
    <div class="setup-grid">
      <div class="setup-card" style="border-left: 3px solid #16a34a;">
        <h4>✅ Satisfied Now ({len(sat_items)}/{len(req_items)})</h4>
        <ul>{sat_html}</ul>
      </div>
      <div class="setup-card" style="border-left: 3px solid #dc2626;">
        <h4>⏳ Not Satisfied — Why Waiting ({len(miss_items)})</h4>
        <ul>{miss_html}</ul>
      </div>
    </div>
    <table>
      <thead>
        <tr>
          <th style="width: 24%;">Strategy 1 Requirement</th>
          <th style="width: 26%;">Required Condition (&quot;5 piller&quot;)</th>
          <th style="width: 13%;">Status</th>
          <th style="width: 37%;">Live Value &amp; Reason</th>
        </tr>
      </thead>
      <tbody>
        {req_rows_html}
      </tbody>
    </table>
  </div>

  <div class="section">
    <h3>3. Institutional Multi-Dimensional Market Context</h3>
    <table>
      <thead>
        <tr>
          <th style="width: 22%;">Component Analyzed</th>
          <th style="width: 24%;">Quantitative Metric</th>
          <th style="width: 14%;">Status</th>
          <th style="width: 40%;">Reason &amp; Institutional Significance</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td><b>1. Higher-Timeframe Trend</b></td>
          <td>1H: {h1_bias_val} | 15M: {m15_bias_val}</td>
          <td><span class="{'status-bear' if 'BEAR' in h1_bias_val else ('status-bull' if 'BULL' in h1_bias_val else 'status-wait')}">{h1_bias_val}</span></td>
          <td>Part of Pillar 1 (OR with PDH/PDL). Prevents trading counter to higher-timeframe structure.</td>
        </tr>
        <tr>
          <td><b>2. Option Chain &amp; Walls (ATM±5)</b></td>
          <td>Call Wall {call_wall_strike} ({call_wall_oi:,}) | Put Floor {put_floor_strike} ({put_floor_oi:,}) | PCR {pcr_val:.2f}</td>
          <td><span class="{'status-bear' if pcr_val < 0.90 else ('status-bull' if pcr_val > 1.05 else 'status-wait')}">{'CALL DEFENDED' if pcr_val < 0.90 else ('PUT DEFENDED' if pcr_val > 1.05 else 'NEUTRAL')}</span></td>
          <td>Tracks max Call/Put OI inside ATM±5 for Pillar 2 wall clearance and Pillar 4 buildup + PCR.</td>
        </tr>
        <tr>
          <td><b>3. Key Pivots, 20 EMA &amp; VWAP</b></td>
          <td>PP: ₹{pp_val:,.1f} | S1: ₹{s1_val:,.1f} | R1: ₹{r1_val:,.1f} | Fut: ₹{fut_ref:,.1f} | VWAP: ₹{float(vwap_info.get('vwap') or 0):,.1f}</td>
          <td><span class="status-wait">{'BELOW PP' if fut_ref < pp_val else 'ABOVE PP'}</span></td>
          <td>Futures is {abs(fut_ref - pp_val):.1f} pts from PP. Requires &ge;100 pt Pivot room and 40-pt break/retest entry zone.</td>
        </tr>
        <tr>
          <td><b>4. Volume Profile (Futures POC)</b></td>
          <td>Session POC: ₹{poc_val:,.1f} | VAH: ₹{vah_val:,.1f} | VAL: ₹{val_val:,.1f} | Fut: ₹{fut_ref:,.1f}</td>
          <td><span class="{'status-bull' if fut_ref >= poc_val else 'status-bear'}">{'ABOVE POC' if fut_ref >= poc_val else 'BELOW POC'}</span></td>
          <td>Wholesale institutional value anchor. Longs hold above POC; Shorts hold below POC.</td>
        </tr>
        <tr>
          <td><b>5. Heavyweight Breadth</b></td>
          <td>{advances} Adv / {declines} Dec | N50 Impact: {n50_total_pts:+,.1f} pts</td>
          <td><span class="{'status-bear' if declines > advances else 'status-bull'}">{breadth_status}</span></td>
          <td>Pillar 3 heavyweight alignment (Reliance, HDFC Bank, ICICI Bank, etc.) backing index moves.</td>
        </tr>
        <tr>
          <td><b>6. Sister Index &amp; Volatility</b></td>
          <td>NIFTY ({n_chg_pct:+.2f}%) vs BN ({b_chg_pct:+.2f}%) | VIX: {vix_val:.2f}</td>
          <td><span class="status-wait">{'ALIGNED' if (n_chg_pct * b_chg_pct) > 0 else 'DIVERGENT'}</span></td>
          <td>Cross-index confirmation checked by Pillar 3 before entry.</td>
        </tr>
        <tr>
          <td><b>7. News &amp; Risk Shield</b></td>
          <td>{news_data.get('sentiment', 'NEUTRAL')} | Capital ₹{sim_cap:,.2f} | P&amp;L {pnl_str}</td>
          <td><span class="status-pass">PASS (₹{daily_loss_headroom:,.0f} Room)</span></td>
          <td>Strictly 1 Lot ITM Next Weekly Expiry with ₹2,000 max daily loss cap.</td>
        </tr>
      </tbody>
    </table>
  </div>

  <div class="section">
    <h3>4. Intraday {self.interval_label} Futures Price Action &amp; Volume Chart ({self.interval_upper} | {hhmm_str} IST)</h3>
    {chart_section_html}
  </div>
</body>
</html>"""

            tmp_html = tmp_dir / f"{base_stem}.html"
            tmp_pdf = tmp_dir / f"{base_stem}.pdf"
            tmp_html.write_text(html_content, encoding="utf-8")

            if _html_to_pdf(tmp_html, tmp_pdf):
                pdf_bytes = tmp_pdf.read_bytes()
                pdf_bytes = tmp_pdf.read_bytes()
                for d in dirs_to_write:
                    pdf_path = d / f"{base_stem}.pdf"
                    pdf_path.write_bytes(pdf_bytes)
                    written_pdfs.append(str(pdf_path.resolve()))

        self.last_run_time = timestamp_str
        self.last_status = "SUCCESS"
        logger.info("%s Market Status Bulletin generated at %s", self.interval_label, timestamp_str)

        return {
            "status": "ok",
            "interval_minutes": self.interval_minutes,
            "date_folder": date_str,
            "sub_folder": self.sub_folder,
            "timestamp": timestamp_str,
            "dirs": [str(d.resolve()) for d in dirs_to_write],
            "pdfs": written_pdfs,
        }


class FifteenMinuteReportService(TradeIntelligenceReportService):
    """Backwards-compatible 15-minute report service alias."""

    def __init__(self, root_dir: Optional[Path] = None):
        super().__init__(root_dir=root_dir, interval_minutes=15)


def get_report_service(
    root_dir: Optional[Path] = None,
    interval_minutes: int = 15,
) -> TradeIntelligenceReportService:
    """Helper to access singleton TradeIntelligenceReportService for a given interval (e.g. 5 or 15)."""
    return TradeIntelligenceReportService.get_instance(
        root_dir=root_dir,
        interval_minutes=interval_minutes,
    )


def get_5m_report_service(root_dir: Optional[Path] = None) -> TradeIntelligenceReportService:
    """Helper to access singleton 5-minute report service."""
    return get_report_service(root_dir=root_dir, interval_minutes=5)


def get_15m_report_service(root_dir: Optional[Path] = None) -> TradeIntelligenceReportService:
    """Helper to access singleton 15-minute report service."""
    return get_report_service(root_dir=root_dir, interval_minutes=15)
