"""
Manual Trade PDF Report Generator.

Generates comprehensive A4 PDF reports for manual trades (e.g. Option Chain direct buys,
trade_id starting with ``oc_`` or ``manual_``) under the date-partitioned folder:
    d:/AI_Trading/reports/<YYYY-MM-DD>/manual_trade_reports/

Uses matplotlib (dark-navy candlestick chart) + headless Microsoft Edge (--print-to-pdf)
matching the existing 5M/15M bulletin house style.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import subprocess
import tempfile
from typing import Any, Dict, List, Optional

from nifty_trader.core.paths import get_date_reports_dir

logger = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))
EDGE_EXE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"


def is_manual_trade_id(trade_id: str) -> bool:
    """Returns True if the trade_id explicitly belongs to a manual trade."""
    tid = str(trade_id or "").strip().lower()
    return tid.startswith(("manual_", "man_"))


def classify_trade_source(trade_id: str, rule_name: str = "") -> str:
    """
    Accurately classifies a trade as 'MANUAL' or 'AUTO':
      1. Explicit trade_id prefix (man_/manual_ -> MANUAL, auto_ -> AUTO)
      2. Explicit rule_name tag (MANUAL* -> MANUAL, AUTO*/SETUP_*/HERMES*/AGENT* -> AUTO)
      3. Ground-truth report archive lookup for legacy oc_* IDs
         (reports/*/trade_reports/ -> AUTO, reports/*/manual_trade_reports/ -> MANUAL)
    """
    tid = str(trade_id or "").strip().lower()
    rn = str(rule_name or "").strip().upper()
    if tid.startswith(("manual_", "man_")):
        return "MANUAL"
    if tid.startswith("auto_"):
        return "AUTO"
    if "MANUAL" in rn:
        return "MANUAL"
    if any(k in rn for k in ("AUTO", "SETUP_", "HERMES", "AGENT", "TREND_CONTINUATION", "WALL_REVERSAL")):
        return "AUTO"

    # Legacy oc_* cross-check against reports archive
    if tid:
        try:
            from nifty_trader.core.paths import get_reports_root
            r_root = get_reports_root()
            if r_root.exists():
                for _ in r_root.glob(f"*/manual_trade_reports/*{trade_id}*"):
                    return "MANUAL"
                for _ in r_root.glob(f"*/trade_reports/*{trade_id}*"):
                    return "AUTO"
        except Exception:
            pass
    return "AUTO"


def _parse_ist_date(ts_str: str) -> str:
    """Extracts YYYY-MM-DD from an IST timestamp string, falling back to today (IST)."""
    s = str(ts_str or "").strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    return datetime.now(IST).strftime("%Y-%m-%d")


def _parse_ist_hhmmss(ts_str: str) -> str:
    """Extracts HHMMSS from a timestamp string like '2026-12-23 11:44:33 IST'."""
    s = str(ts_str or "").strip()
    parts = s.split()
    for p in parts:
        if ":" in p:
            return p.replace(":", "")[:6]
    return datetime.now(IST).strftime("%H%M%S")


def _safe_sym_tag(symbol: str) -> str:
    s = str(symbol or "NIFTY").upper().replace(" ", "")
    return s


def _fetch_intraday_candles(symbol: str, trade_date: str) -> List[Dict[str, Any]]:
    """Attempts to fetch 5M intraday candles for the chart from Dhan futures service or local dashboard."""
    sym_key = "BANKNIFTY" if "BANK" in str(symbol).upper() else "NIFTY"
    candles: List[Dict[str, Any]] = []
    try:
        from nifty_trader.market_data.dhan_futures_service import get_dhan_futures_service
        df_svc = get_dhan_futures_service()
        res = df_svc.fetch_intraday_candles(symbol=f"{sym_key}_FUT", interval="5m", days=1)
        raw = res if isinstance(res, list) else (res.get("candles") or [])
        for c in raw:
            ts = int(c.get("time", 0) or 0)
            if ts <= 0:
                continue
            dt = datetime.fromtimestamp(ts, tz=IST)
            if dt.strftime("%Y-%m-%d") == trade_date:
                candles.append({
                    "time": ts,
                    "label": dt.strftime("%H:%M"),
                    "open": float(c["open"]),
                    "high": float(c["high"]),
                    "low": float(c["low"]),
                    "close": float(c["close"]),
                    "volume": float(c.get("volume", 0) or 0),
                })
    except Exception as e:
        logger.debug("Manual report candle fetch skipped: %s", e)
    return candles


def _plot_trade_chart(
    candles: List[Dict[str, Any]],
    out_png: Path,
    title: str,
    entry_spot: float = 0.0,
    exit_spot: float = 0.0,
    strike: int = 0,
) -> bool:
    """Renders a dark-navy 5M candlestick chart with volume sub-bars and entry/exit markers."""
    if not candles:
        return False
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import matplotlib.patches as patches

        fig, (ax, ax_vol) = plt.subplots(
            2, 1, figsize=(10.5, 4.4), gridspec_kw={"height_ratios": [3.4, 1]}, sharex=True
        )
        fig.patch.set_facecolor("#0b1220")
        for a in (ax, ax_vol):
            a.set_facecolor("#0f172a")
            a.tick_params(colors="#94a3b8", labelsize=8)
            a.grid(True, color="#1e293b", linestyle="--", linewidth=0.5, alpha=0.8)
            for spine in a.spines.values():
                spine.set_color("#334155")

        xs = list(range(len(candles)))
        vols = [float(c.get("volume", 0) or 0) for c in candles]
        for i, c in enumerate(candles):
            o, h, l, cl = float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"])
            col = "#22c55e" if cl >= o else "#ef4444"
            ax.plot([i, i], [l, h], color=col, linewidth=1.0, zorder=2)
            body_l = min(o, cl)
            body_h = max(abs(cl - o), 0.3)
            ax.add_patch(patches.Rectangle((i - 0.32, body_l), 0.64, body_h, facecolor=col, edgecolor=col, zorder=3))
            ax_vol.bar(i, vols[i], color=col, alpha=0.55, width=0.64)

        if entry_spot > 0:
            ax.axhline(entry_spot, color="#38bdf8", linestyle="--", linewidth=1.1, label=f"Entry Spot {entry_spot:,.2f}")
        if exit_spot > 0:
            ax.axhline(exit_spot, color="#f59e0b", linestyle="--", linewidth=1.1, label=f"Exit Spot {exit_spot:,.2f}")
        if strike > 0:
            ax.axhline(strike, color="#a78bfa", linestyle=":", linewidth=1.0, label=f"Strike {strike}")

        ax.set_title(title, color="#e2e8f0", fontsize=11, fontweight="bold", pad=10)
        ax.set_ylabel("Price", color="#cbd5e1", fontsize=8)
        ax_vol.set_ylabel("Vol", color="#cbd5e1", fontsize=8)
        step = max(1, len(candles) // 10)
        ax_vol.set_xticks(xs[::step])
        ax_vol.set_xticklabels([candles[i]["label"] for i in xs[::step]], color="#94a3b8", fontsize=8)
        ax.legend(loc="upper left", facecolor="#0f172a", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=7.5)

        plt.tight_layout()
        fig.savefig(str(out_png), dpi=150, facecolor=fig.get_facecolor(), bbox_inches="tight")
        plt.close(fig)
        return out_png.exists()
    except Exception as e:
        logger.warning("Manual trade chart render failed: %s", e)
        return False


def _html_to_pdf(html_path: Path, pdf_path: Path) -> bool:
    """Converts HTML report to A4 PDF using headless Microsoft Edge."""
    edge_path = Path(EDGE_EXE)
    if not edge_path.exists():
        logger.warning("Microsoft Edge not found at %s; PDF skipped.", EDGE_EXE)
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


def _build_html(
    trade: Dict[str, Any],
    event_type: str,
    chart_uri: Optional[str] = None,
) -> str:
    is_exit = event_type.upper() == "EXIT"
    trade_id = str(trade.get("trade_id", "-"))
    symbol = str(trade.get("symbol", "NIFTY 50"))
    strike = int(trade.get("strike", 0) or 0)
    opt_type = str(trade.get("option_type", "CE")).upper()
    lots = int(trade.get("lots", 1) or 1)
    qty = int(trade.get("qty", lots * 65) or 65)
    entry_time = str(trade.get("entry_time", "-"))
    exit_time = str(trade.get("exit_time", "-")) if is_exit else "OPEN"
    entry_spot = float(trade.get("entry_spot", 0.0) or 0.0)
    exit_spot = float(trade.get("exit_spot", 0.0) or 0.0)
    entry_prem = float(trade.get("entry_premium", 0.0) or 0.0)
    exit_prem = float(trade.get("exit_premium", 0.0) or 0.0)
    sl_price = float(trade.get("sl_price", 0.0) or 0.0)
    tgt_price = float(trade.get("target_price", 0.0) or 0.0)
    exit_reason = str(trade.get("exit_reason", "OPEN" if not is_exit else "-"))
    gross_pnl = float(trade.get("gross_pnl", 0.0) or 0.0)
    brokerage = float(trade.get("brokerage", 0.0) or 0.0)
    taxes = float(trade.get("taxes", 0.0) or 0.0)
    total_charges = float(trade.get("total_charges", 0.0) or 0.0)
    net_pnl = float(trade.get("net_pnl", 0.0) or 0.0)
    pnl_pct = float(trade.get("pnl_pct", 0.0) or 0.0)
    duration = int(trade.get("duration_minutes", 0) or 0)
    moneyness = str(trade.get("moneyness", "ITM"))
    expiry = str(trade.get("expiry", "-"))
    rule_name = str(trade.get("rule_name", "MANUAL_OPTION_CHAIN"))

    pnl_color = "#22c55e" if net_pnl >= 0 else "#ef4444"
    status_badge = (
        f'<span class="badge {"badge-green" if net_pnl >= 0 else "badge-red"}">{exit_reason}</span>'
        if is_exit
        else '<span class="badge badge-blue">OPEN (MANUAL ENTRY)</span>'
    )
    opt_badge = f'<span class="badge {"badge-green" if opt_type == "CE" else "badge-red"}">BUY {opt_type}</span>'

    chart_block = (
        f'<div class="card"><h3>Intraday 5M Price Action &amp; Execution Levels</h3><img src="{chart_uri}" style="width:100%;border-radius:6px;" /></div>'
        if chart_uri
        else '<div class="card"><h3>Intraday 5M Price Action</h3><p class="muted">Intraday candle series was unavailable at report generation time.</p></div>'
    )

    if is_exit:
        pnl_row_html = f"""
        <div class="kpi-grid">
          <div class="kpi"><div class="kpi-label">Gross P&amp;L</div><div class="kpi-val" style="color:{'#22c55e' if gross_pnl >= 0 else '#ef4444'}">₹{gross_pnl:+,.2f}</div></div>
          <div class="kpi"><div class="kpi-label">Total Charges</div><div class="kpi-val">₹{total_charges:,.2f}</div><div class="kpi-sub">Brk ₹{brokerage:.2f} • Tax ₹{taxes:.2f}</div></div>
          <div class="kpi"><div class="kpi-label">Net P&amp;L</div><div class="kpi-val" style="color:{pnl_color}">₹{net_pnl:+,.2f}</div><div class="kpi-sub">{pnl_pct:+.2f}% on premium</div></div>
          <div class="kpi"><div class="kpi-label">Duration</div><div class="kpi-val">{duration} min</div><div class="kpi-sub">{exit_reason}</div></div>
        </div>
        """
        summary_text = (
            f"Manual Option Chain trade <strong>{trade_id}</strong> ({symbol} {strike} {opt_type}, "
            f"{lots} Lot / {qty} Qty) entered at <strong>₹{entry_prem:.2f}</strong> (Spot ₹{entry_spot:,.2f}) "
            f"and closed via <strong>{exit_reason}</strong> at <strong>₹{exit_prem:.2f}</strong> (Spot ₹{exit_spot:,.2f}) "
            f"after <strong>{duration} minutes</strong>. Net P&amp;L after statutory charges: "
            f"<strong style='color:{pnl_color}'>₹{net_pnl:+,.2f} ({pnl_pct:+.2f}%)</strong>."
        )
        exec_rows = f"""
        <tr><td>Entry Time (IST)</td><td><strong>{entry_time}</strong></td><td>PASS</td><td>Manual order executed from Option Chain.</td></tr>
        <tr><td>Exit Time (IST)</td><td><strong>{exit_time}</strong></td><td>{exit_reason}</td><td>Closed after {duration} minutes holding time.</td></tr>
        <tr><td>Entry / Exit Spot</td><td>₹{entry_spot:,.2f} → ₹{exit_spot:,.2f}</td><td>{exit_spot - entry_spot:+.2f} pts</td><td>Underlying index move during trade window.</td></tr>
        <tr><td>Entry / Exit Premium</td><td>₹{entry_prem:.2f} → ₹{exit_prem:.2f}</td><td>{exit_prem - entry_prem:+.2f} pts</td><td>Realized option premium change ({pnl_pct:+.2f}%).</td></tr>
        <tr><td>Charges Breakdown</td><td>Brk ₹{brokerage:.2f} | Tax ₹{taxes:.2f}</td><td>₹{total_charges:.2f}</td><td>Total statutory &amp; brokerage deductions.</td></tr>
        """
    else:
        pnl_row_html = f"""
        <div class="kpi-grid">
          <div class="kpi"><div class="kpi-label">Entry Premium</div><div class="kpi-val">₹{entry_prem:.2f}</div></div>
          <div class="kpi"><div class="kpi-label">Stop Loss</div><div class="kpi-val" style="color:#ef4444">₹{sl_price:.2f}</div><div class="kpi-sub">-{max(0.0, entry_prem - sl_price):.2f} pts</div></div>
          <div class="kpi"><div class="kpi-label">Target</div><div class="kpi-val" style="color:#22c55e">₹{tgt_price:.2f}</div><div class="kpi-sub">+{max(0.0, tgt_price - entry_prem):.2f} pts</div></div>
          <div class="kpi"><div class="kpi-label">Exposure</div><div class="kpi-val">₹{entry_prem * qty:,.2f}</div><div class="kpi-sub">{lots} Lot / {qty} Qty</div></div>
        </div>
        """
        summary_text = (
            f"Manual Option Chain entry <strong>{trade_id}</strong> ({symbol} {strike} {opt_type}, "
            f"{moneyness}, Expiry {expiry}) placed at <strong>₹{entry_prem:.2f}</strong> (Spot ₹{entry_spot:,.2f}). "
            f"Protected with Stop Loss at <strong>₹{sl_price:.2f}</strong> and Target at <strong>₹{tgt_price:.2f}</strong>. "
            f"Live MTM monitoring is active at 3-second intervals."
        )
        exec_rows = f"""
        <tr><td>Entry Time (IST)</td><td><strong>{entry_time}</strong></td><td>OPEN</td><td>Manual direct buy placed from Option Chain.</td></tr>
        <tr><td>Contract &amp; Expiry</td><td>{symbol} {strike} {opt_type} ({moneyness})</td><td>{expiry}</td><td>Selected strike &amp; expiry from Option Chain.</td></tr>
        <tr><td>Entry Spot</td><td>₹{entry_spot:,.2f}</td><td>LIVE</td><td>Spot reference recorded at execution time.</td></tr>
        <tr><td>Risk Parameters</td><td>SL ₹{sl_price:.2f} | Tgt ₹{tgt_price:.2f}</td><td>ACTIVE</td><td>Automated SL/Target &amp; trailing stop active.</td></tr>
        """

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Manual Trade Report — {trade_id}</title>
<style>
  @page {{ size: A4; margin: 12mm; }}
  body {{ font-family: 'Segoe UI', Arial, sans-serif; background: #0b1220; color: #e2e8f0; margin: 0; padding: 18px; }}
  .header {{ display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #334155; padding-bottom: 12px; margin-bottom: 16px; }}
  .title {{ font-size: 20px; font-weight: 700; color: #f8fafc; }}
  .subtitle {{ font-size: 12px; color: #94a3b8; margin-top: 4px; }}
  .badge {{ display: inline-block; padding: 3px 9px; border-radius: 4px; font-size: 11px; font-weight: 700; margin-left: 6px; }}
  .badge-green {{ background: rgba(34,197,94,0.18); color: #4ade80; border: 1px solid rgba(34,197,94,0.4); }}
  .badge-red {{ background: rgba(239,68,68,0.18); color: #f87171; border: 1px solid rgba(239,68,68,0.4); }}
  .badge-blue {{ background: rgba(56,189,248,0.18); color: #38bdf8; border: 1px solid rgba(56,189,248,0.4); }}
  .kpi-grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 14px; }}
  .kpi {{ background: #0f172a; border: 1px solid #1e293b; border-radius: 8px; padding: 11px 13px; }}
  .kpi-label {{ font-size: 10px; color: #94a3b8; text-transform: uppercase; letter-spacing: 0.5px; }}
  .kpi-val {{ font-size: 18px; font-weight: 700; margin-top: 4px; color: #f8fafc; }}
  .kpi-sub {{ font-size: 10px; color: #64748b; margin-top: 2px; }}
  .card {{ background: #0f172a; border: 1px solid #1e293b; border-radius: 8px; padding: 13px 15px; margin-bottom: 14px; }}
  .card h3 {{ margin: 0 0 10px 0; font-size: 13px; color: #38bdf8; text-transform: uppercase; letter-spacing: 0.5px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 11.5px; }}
  th, td {{ text-align: left; padding: 7px 8px; border-bottom: 1px solid #1e293b; }}
  th {{ color: #94a3b8; font-weight: 600; font-size: 10.5px; text-transform: uppercase; }}
  .muted {{ color: #94a3b8; font-size: 11.5px; }}
  .footer {{ margin-top: 10px; font-size: 10px; color: #64748b; display: flex; justify-content: space-between; }}
</style>
</head>
<body>
  <div class="header">
    <div>
      <div class="title">MANUAL TRADE INTELLIGENCE REPORT {opt_badge} {status_badge}</div>
      <div class="subtitle">Trade ID: <code>{trade_id}</code> &bull; Contract: <strong>{symbol} {strike} {opt_type}</strong> &bull; Source: {rule_name}</div>
    </div>
    <div style="text-align:right;">
      <div style="font-size:12px;color:#cbd5e1;font-weight:600;">{event_type.upper()} REPORT</div>
      <div style="font-size:10px;color:#64748b;">Generated {datetime.now(IST).strftime('%Y-%m-%d %H:%M:%S IST')}</div>
    </div>
  </div>

  {pnl_row_html}

  <div class="card">
    <h3>Execution Audit &amp; Quantitative Breakdown</h3>
    <table>
      <thead><tr><th>Component</th><th>Metric</th><th>Status</th><th>Institutional Reason</th></tr></thead>
      <tbody>
        {exec_rows}
      </tbody>
    </table>
  </div>

  {chart_block}

  <div class="card">
    <h3>Executive Summary &amp; Tactical Conclusion</h3>
    <p style="font-size:12px;line-height:1.55;margin:0;color:#cbd5e1;">{summary_text}</p>
  </div>

  <div class="footer">
    <span>Folder: reports/{_parse_ist_date(exit_time if is_exit else entry_time)}/manual_trade_reports/</span>
    <span>NIFTY Autonomous Trader &bull; Manual Option Chain Archive</span>
  </div>
</body>
</html>"""


def generate_manual_trade_report(
    trade: Dict[str, Any],
    event_type: str = "EXIT",
    include_chart: bool = True,
) -> Dict[str, Any]:
    """
    Generates a manual trade PDF report under:
        d:/AI_Trading/reports/<YYYY-MM-DD>/manual_trade_reports/
    """
    is_exit = event_type.upper() == "EXIT"
    ref_time = str(trade.get("exit_time") if is_exit else trade.get("entry_time"))
    date_str = _parse_ist_date(ref_time)
    hhmmss = _parse_ist_hhmmss(ref_time)
    out_dir = get_date_reports_dir(date_str, category="manual_trade_reports")

    sym_tag = _safe_sym_tag(trade.get("symbol", "NIFTY50"))
    strike = int(trade.get("strike", 0) or 0)
    opt_type = str(trade.get("option_type", "CE")).upper()
    trade_id = str(trade.get("trade_id", "manual"))
    prefix = "MANUAL_TRADE" if is_exit else "MANUAL_ENTRY"
    stem = f"{prefix}_{sym_tag}_{strike}{opt_type}_{date_str.replace('-', '')}_{hhmmss}_{trade_id}"
    pdf_path = out_dir / f"{stem}.pdf"

    chart_uri: Optional[str] = None
    tmp_dir_obj = tempfile.TemporaryDirectory()
    tmp_dir = Path(tmp_dir_obj.name)
    try:
        if include_chart:
            candles = _fetch_intraday_candles(str(trade.get("symbol", "NIFTY 50")), date_str)
            if candles:
                chart_png = tmp_dir / f"{stem}_chart.png"
                ok = _plot_trade_chart(
                    candles,
                    chart_png,
                    title=f"{trade.get('symbol', 'NIFTY 50')} {strike} {opt_type} — {date_str} ({event_type.upper()})",
                    entry_spot=float(trade.get("entry_spot", 0.0) or 0.0),
                    exit_spot=float(trade.get("exit_spot", 0.0) or 0.0) if is_exit else 0.0,
                    strike=strike,
                )
                if ok:
                    chart_uri = chart_png.resolve().as_uri()

        html_content = _build_html(trade, event_type=event_type, chart_uri=chart_uri)
        html_path = tmp_dir / f"{stem}.html"
        html_path.write_text(html_content, encoding="utf-8")

        pdf_ok = _html_to_pdf(html_path, pdf_path)
        if not pdf_ok:
            # Save HTML fallback in report folder if Edge PDF fails
            fallback_html = out_dir / f"{stem}.html"
            fallback_html.write_text(html_content, encoding="utf-8")
            logger.warning("Saved HTML fallback manual trade report: %s", fallback_html)
            return {"status": "html_fallback", "path": str(fallback_html), "pdf_ok": False}

        logger.info("Manual trade PDF report generated: %s", pdf_path)
        return {"status": "ok", "path": str(pdf_path), "pdf_ok": True}
    finally:
        tmp_dir_obj.cleanup()
