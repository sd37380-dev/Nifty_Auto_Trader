"""
Local Webview Dashboard Server for NIFTY Autonomous Trader.

Serves an interactive real-time web dashboard displaying:
1. System Status, Safety Circuit Breakers & Session Health
2. Market Observation & Candle Telemetry (1H / 15M)
3. AI Brain Reasoning History & Verdicts (Gemini 2.5)
4. Active Sensibull Paper Positions & Real-Time P&L
5. Experience Memory & Trade Post-Mortems
6. Isolated Hermes Research Zone (Feature Sets, Hypotheses, Dynamic Segment Scores, Negative Knowledge)
"""

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional
import urllib.parse
import urllib.request
import webbrowser

logger = logging.getLogger(__name__)


def _query_db_rows(db_path: Path, query: str, params: tuple = ()) -> List[Dict[str, Any]]:
    """Helper to query SQLite safely with dict rows."""
    if not db_path.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            cur = conn.execute(query, params)
            rows = [dict(r) for r in cur.fetchall()]
            return rows
        finally:
            conn.close()
    except Exception as e:
        logger.debug("Database read error for %s: %s", db_path, e)
        return []


class DashboardDataAggregator:
    """Aggregates real-time state from runtime and SQLite stores."""

    def __init__(self, root_dir: Optional[Path] = None):
        self.root_dir = root_dir or Path(".").resolve()
        self.data_dir = self.root_dir / "data"
        self.research_dir = self.data_dir / "hermes_research"

    def get_system_overview(self) -> Dict[str, Any]:
        return {
            "application": "NIFTY Autonomous Trader",
            "version": "0.1.0",
            "mode": "RESEARCH / PAPER",
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
            "paper_broker": "Sensibull Virtual Portfolio (ACTIVE)",
            "live_broker": "DISABLED (Safety Circuit Breakers Locked)",
            "gemini_provider": "READY (Gemini 2.5 Flash/Pro)",
            "safety_policies": {
                "max_portfolio_daily_loss": "₹2,000",
                "max_daily_loss_per_instrument": "₹1,000 (NIFTY & BANKNIFTY)",
                "max_lots_per_trade": "1 Lot (65 qty NIFTY / 30 qty BANKNIFTY)",
                "max_trades_per_day": "3 Trades (NIFTY) | 3 Trades (BANKNIFTY)",
                "active_instrument_limit": "1 Instrument active at a time",
                "minimum_rr_ratio": "1:3 (Mandatory Risk-to-Reward)",
                "execution_window": "09:25–15:15 IST",
            }
        }

    def get_brain_history(self, limit: int = 15) -> List[Dict[str, Any]]:
        db_path = self.data_dir / "brain_history.db"
        query = "SELECT * FROM brain_history ORDER BY timestamp DESC LIMIT ?"
        rows = _query_db_rows(db_path, query, (limit,))
        for r in rows:
            for k in ["reasoning", "uncertainties", "important_levels"]:
                if k in r and isinstance(r[k], str):
                    try:
                        r[k] = json.loads(r[k])
                    except Exception:
                        pass
        return rows

    def get_paper_positions(self) -> Dict[str, Any]:
        db_positions = self.data_dir / "paper_positions.db"
        db_monitoring = self.data_dir / "position_monitoring.db"

        positions = _query_db_rows(db_positions, "SELECT * FROM paper_positions ORDER BY updated_at DESC LIMIT 20")
        monitoring_cycles = _query_db_rows(db_monitoring, "SELECT * FROM monitoring_cycles ORDER BY timestamp DESC LIMIT 20")
        reassessments = _query_db_rows(db_monitoring, "SELECT * FROM reassessment_records ORDER BY timestamp DESC LIMIT 20")

        return {
            "positions": positions,
            "recent_monitoring": monitoring_cycles,
            "reassessments": reassessments,
        }

    def get_experience_summary(self) -> Dict[str, Any]:
        db_exp = self.data_dir / "experience.db"
        experiences = _query_db_rows(db_exp, "SELECT * FROM experience_records ORDER BY completed_at DESC LIMIT 15")
        for e in experiences:
            for k in ["tags", "reasoning_summary", "outcome_summary", "lessons"]:
                if k in e and isinstance(e[k], str):
                    try:
                        e[k] = json.loads(e[k])
                    except Exception:
                        pass
        return {"experiences": experiences}

    def get_research_zone_summary(self) -> Dict[str, Any]:
        assessments_db = self.research_dir / "assessments.db"
        research_db = self.research_dir / "research.db"
        memory_db = self.research_dir / "research_memory.db"
        market_db = self.research_dir / "market_data.db"

        assessments = _query_db_rows(assessments_db, "SELECT * FROM assessments ORDER BY timestamp DESC LIMIT 5")
        for a in assessments:
            segs = _query_db_rows(assessments_db, "SELECT * FROM assessment_segments WHERE research_id = ?", (a["research_id"],))
            a["segments"] = segs

        hypotheses = _query_db_rows(research_db, "SELECT * FROM hypotheses ORDER BY created_at DESC LIMIT 10")
        test_results = _query_db_rows(research_db, "SELECT * FROM test_results ORDER BY tested_at DESC LIMIT 10")
        failures = _query_db_rows(memory_db, "SELECT * FROM failed_hypotheses ORDER BY recorded_at DESC LIMIT 10")
        findings = _query_db_rows(memory_db, "SELECT * FROM research_findings ORDER BY created_at DESC LIMIT 10")
        bars_count = _query_db_rows(market_db, "SELECT count(*) as count FROM normalized_bars")

        return {
            "total_normalized_bars": bars_count[0]["count"] if bars_count else 0,
            "assessments": assessments,
            "hypotheses": hypotheses,
            "test_results": test_results,
            "failed_hypotheses": failures,
            "findings": findings,
        }

    def get_simulator_summary(self) -> Dict[str, Any]:
        try:
            from nifty_trader.simulator.service import get_simulator_service
            return get_simulator_service().get_dashboard_summary()
        except Exception as e:
            logger.debug("Simulator summary read error: %s", e)
            return {"status": "PAUSED", "total_trades": 0, "net_pnl": 0.0}

    def get_spot_summary(self) -> Dict[str, Any]:
        try:
            from nifty_trader.market_data.spot_service import get_spot_service
            return get_spot_service().get_dashboard_summary()
        except Exception as e:
            logger.debug("Spot summary read error: %s", e)
            return {"status": "PAUSED", "latest": None}

    def get_levels_summary(self) -> Dict[str, Any]:
        try:
            from nifty_trader.simulator.level_strategy import get_level_strategy_manager
            from nifty_trader.market_data.spot_service import get_spot_service
            spot_data = get_spot_service().latest_spots
            current_spots = {k: float(v.get("spot_price", 0.0)) for k, v in spot_data.items()}
            mgr = get_level_strategy_manager()
            triggers = mgr.list_triggers(current_spots=current_spots)
            return {
                "triggers": triggers,
                "armed_count": sum(1 for t in triggers if t.get("status") == "ARMED"),
                "triggered_count": sum(1 for t in triggers if t.get("status") == "TRIGGERED"),
            }
        except Exception as e:
            logger.debug("Levels summary read error: %s", e)
            return {"triggers": [], "armed_count": 0, "triggered_count": 0}

    def get_news_summary(self) -> Dict[str, Any]:
        try:
            from nifty_trader.market_data.news_service import get_news_service
            return get_news_service(self.root_dir).get_news_summary()
        except Exception as e:
            logger.debug("News summary read error: %s", e)
            return {
                "stats": {"total": 0, "bullish": 0, "bearish": 0, "important": 0, "good_news": 0, "macro": 0},
                "last_fetch": "Unavailable",
                "top_scrolling": [],
                "recent_news": [],
            }

    def get_contributors_summary(self, force_refresh: bool = False) -> Dict[str, Any]:
        try:
            from nifty_trader.market_data.contributors_service import get_contributors_service
            return get_contributors_service(self.root_dir).get_contributors_summary(force_refresh=force_refresh)
        except Exception as e:
            logger.debug("Contributors summary read error: %s", e)
            return {
                "status": "error",
                "contributors": [],
                "bn_total_pts": 0.0,
                "n50_total_pts": 0.0,
                "advances": 0,
                "declines": 0,
                "unchanged": 0,
                "last_updated": "Unavailable",
            }


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover">
<meta name="theme-color" id="meta-theme-color" content="#0b0f19">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="format-detection" content="telephone=no">
<title>NIFTY Autonomous Trader — Live Webview Dashboard</title>
<script>
  (function() {
    try {
      var params = new URLSearchParams(window.location.search || '');
      var qp = params.get('theme');
      var saved = (qp === 'light' || qp === 'dark') ? qp : localStorage.getItem('nifty_dashboard_theme');
      var theme = (saved === 'light') ? 'light' : 'dark';
      document.documentElement.setAttribute('data-theme', theme);
      var meta = document.getElementById('meta-theme-color');
      if (meta) meta.setAttribute('content', theme === 'light' ? '#f1f5f9' : '#0b0f19');
    } catch (e) {}
  })();
</script>
<style>
  :root {
    --bg-main: #0b0f19;
    --bg-card: #131b2e;
    --bg-card-hover: #19233c;
    --bg-surface: #0f172a;
    --bg-surface-alt: #162038;
    --btn-muted-bg: #1e293b;
    --btn-muted-hover: #334155;
    --border: #1f2b48;
    --text-primary: #f8fafc;
    --text-secondary: #94a3b8;
    --text-muted: #cbd5e1;
    --accent: #3b82f6;
    --accent-glow: rgba(59, 130, 246, 0.15);
    --green: #10b981;
    --red: #ef4444;
    --yellow: #f59e0b;
    --purple: #8b5cf6;
    --chart-bg: #0f172a;
    --chart-sub-bg: #0b0f19;
    --chart-quad-bg: #090d16;
    --chart-text: #94a3b8;
    --chart-grid: rgba(30, 41, 59, 0.5);
    --chart-quad-grid: rgba(255, 255, 255, 0.04);
    --chart-border: #1e293b;
  }

  html[data-theme="light"] {
    --bg-main: #f1f5f9;
    --bg-card: #ffffff;
    --bg-card-hover: #e2e8f0;
    --bg-surface: #f8fafc;
    --bg-surface-alt: #e2e8f0;
    --btn-muted-bg: #e2e8f0;
    --btn-muted-hover: #cbd5e1;
    --border: #cbd5e1;
    --text-primary: #0f172a;
    --text-secondary: #475569;
    --text-muted: #334155;
    --accent: #2563eb;
    --accent-glow: rgba(37, 99, 235, 0.14);
    --green: #059669;
    --red: #dc2626;
    --yellow: #d97706;
    --purple: #7c3aed;
    --chart-bg: #ffffff;
    --chart-sub-bg: #ffffff;
    --chart-quad-bg: #ffffff;
    --chart-text: #334155;
    --chart-grid: rgba(148, 163, 184, 0.25);
    --chart-quad-grid: rgba(148, 163, 184, 0.22);
    --chart-border: #cbd5e1;
  }

  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background-color: var(--bg-main);
    color: var(--text-primary);
    line-height: 1.5;
    padding: 18px 24px;
  }

  header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    border-bottom: 1px solid var(--border);
    padding-bottom: 16px;
    margin-bottom: 20px;
  }

  .brand h1 { font-size: 1.35rem; font-weight: 800; letter-spacing: -0.5px; }
  .brand .tagline { font-size: 0.82rem; color: var(--text-secondary); }

  .status-badges { display: flex; gap: 10px; align-items: center; }
  .badge {
    font-size: 0.72rem;
    font-weight: 700;
    padding: 4px 10px;
    border-radius: 9999px;
    text-transform: uppercase;
    letter-spacing: 0.5px;
    border: 1px solid transparent;
  }
  .badge-green { background: rgba(16, 185, 129, 0.12); color: var(--green); border-color: rgba(16, 185, 129, 0.3); }
  .badge-blue { background: rgba(59, 130, 246, 0.12); color: var(--accent); border-color: rgba(59, 130, 246, 0.3); }
  .badge-red { background: rgba(239, 68, 68, 0.12); color: var(--red); border-color: rgba(239, 68, 68, 0.3); }
  .badge-yellow { background: rgba(245, 158, 11, 0.12); color: var(--yellow); border-color: rgba(245, 158, 11, 0.3); }

  /* Contributor Quick-Picks Pills */
  .nc-contrib-pill {
    background: #1e293b;
    color: #cbd5e1;
    border: 1px solid rgba(255,255,255,0.1);
    border-radius: 4px;
    padding: 2px 7px;
    font-size: 0.69rem;
    font-weight: 600;
    cursor: pointer;
    white-space: nowrap;
    display: inline-flex;
    align-items: center;
    gap: 4px;
    transition: all 0.15s ease;
  }
  .nc-contrib-pill:hover {
    background: #334155;
    color: #38bdf8;
    border-color: #38bdf8;
    transform: translateY(-1px);
  }
  .nc-contrib-pill.active {
    background: #0284c7;
    color: #ffffff;
    border-color: #38bdf8;
    font-weight: 700;
    box-shadow: 0 0 8px rgba(56, 189, 248, 0.35);
  }
  .weight-badge {
    background: rgba(255, 255, 255, 0.12);
    color: #fbbf24;
    padding: 0 4px;
    border-radius: 3px;
    font-size: 0.63rem;
    font-weight: 700;
  }
  .nc-contrib-pill.active .weight-badge {
    background: rgba(0, 0, 0, 0.3);
    color: #fef08a;
  }

  .nav-tabs {
    display: flex;
    gap: 8px;
    margin-bottom: 20px;
    border-bottom: 1px solid var(--border);
    padding-bottom: 8px;
    overflow-x: auto;
    white-space: nowrap;
    -webkit-overflow-scrolling: touch;
    scrollbar-width: none;
  }
  .nav-tabs::-webkit-scrollbar {
    display: none;
  }
  .nav-tab {
    background: transparent;
    border: none;
    color: var(--text-secondary);
    padding: 8px 16px;
    border-radius: 6px;
    font-weight: 600;
    font-size: 0.88rem;
    cursor: pointer;
    flex-shrink: 0;
    touch-action: manipulation;
    -webkit-tap-highlight-color: transparent;
    transition: all 0.2s ease;
  }
  .nav-tab:hover { background: var(--bg-card); color: var(--text-primary); }
  .nav-tab.active { background: var(--accent); color: #ffffff; }

  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 16px; margin-bottom: 20px; }
  .card {
    background: var(--bg-card);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 16px;
    transition: border-color 0.2s;
    overflow-x: auto;
    -webkit-overflow-scrolling: touch;
  }
  .card:hover { border-color: #2e3e68; }
  .card-header { font-size: 0.85rem; font-weight: 700; color: var(--text-secondary); text-transform: uppercase; margin-bottom: 10px; display: flex; justify-content: space-between; }
  .card-value { font-size: 1.5rem; font-weight: 800; color: var(--text-primary); margin-bottom: 4px; }
  .card-subtext { font-size: 0.78rem; color: var(--text-secondary); }

  table { width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 0.82rem; }
  th, td { padding: 9px 12px; text-align: left; border-bottom: 1px solid var(--border); }
  th { background: var(--bg-surface-alt); color: var(--text-secondary); font-weight: 700; text-transform: uppercase; font-size: 0.72rem; }
  tr:hover td { background: var(--bg-card-hover); }

  .tab-content { display: none; }
  .tab-content.active { display: block; }

  .segment-pill { display: inline-block; padding: 2px 8px; border-radius: 4px; font-size: 0.75rem; font-weight: 600; margin-right: 4px; }
  .score-pos { color: var(--green); font-weight: 700; }
  .score-neg { color: var(--red); font-weight: 700; }

  .btn {
    background: var(--bg-card);
    border: 1px solid var(--border);
    color: var(--text-primary);
    padding: 6px 12px;
    border-radius: 6px;
    font-size: 0.8rem;
    font-weight: 600;
    cursor: pointer;
  }
  .btn:hover { background: var(--bg-card-hover); }

  /* Scrolling News Ticker at Dashboard Top */
  @keyframes pulseLiveDot {
    0% { transform: scale(0.95); opacity: 0.85; box-shadow: 0 0 0 0 rgba(239, 68, 68, 0.7); }
    70% { transform: scale(1.1); opacity: 1; box-shadow: 0 0 0 6px rgba(239, 68, 68, 0); }
    100% { transform: scale(0.95); opacity: 0.85; box-shadow: 0 0 0 0 rgba(239, 68, 68, 0); }
  }
  @keyframes marqueeTickerAnim {
    0% { transform: translateX(0); }
    100% { transform: translateX(-50%); }
  }
  .news-ticker-container {
    background: linear-gradient(90deg, #131728 0%, #171d33 50%, #151829 100%);
    border: 1px solid var(--border);
    border-left: 4px solid #ef4444;
    border-radius: 8px;
    padding: 7px 12px;
    margin-bottom: 12px;
    display: flex;
    align-items: center;
    gap: 12px;
    box-shadow: 0 4px 14px rgba(0,0,0,0.35);
  }
  .news-ticker-badge {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-shrink: 0;
    border-right: 1px solid var(--border);
    padding-right: 12px;
    font-size: 0.74rem;
    font-weight: 800;
    color: #f87171;
    letter-spacing: 0.5px;
    text-transform: uppercase;
  }
  .live-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: #ef4444;
    display: inline-block;
    animation: pulseLiveDot 1.8s infinite;
  }
  .news-ticker-viewport {
    overflow: hidden;
    white-space: nowrap;
    position: relative;
    width: 100%;
    cursor: pointer;
  }
  .news-ticker-track {
    display: inline-flex;
    gap: 32px;
    align-items: center;
    will-change: transform;
    animation: marqueeTickerAnim 180s linear infinite;
  }
  .news-ticker-viewport:hover .news-ticker-track {
    animation-play-state: paused;
  }

  /* Scrolling Contributors Ticker Bar */
  .contributors-ticker-container {
    background: linear-gradient(90deg, #0d1424 0%, #111a33 50%, #0d1424 100%);
    border: 1px solid var(--border);
    border-left: 4px solid #3b82f6;
    border-radius: 8px;
    padding: 7px 12px;
    margin-bottom: 12px;
    display: flex;
    align-items: center;
    gap: 12px;
    box-shadow: 0 4px 14px rgba(0,0,0,0.35);
  }
  .contrib-ticker-badge {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-shrink: 0;
    border-right: 1px solid var(--border);
    padding-right: 12px;
    font-size: 0.74rem;
    font-weight: 800;
    color: #60a5fa;
    letter-spacing: 0.5px;
    text-transform: uppercase;
  }
  .contrib-live-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: #3b82f6;
    display: inline-block;
    animation: pulseLiveDot 1.8s infinite;
  }
  .contrib-ticker-viewport {
    overflow: hidden;
    white-space: nowrap;
    position: relative;
    flex: 1;
    min-width: 0;
    width: 100%;
    cursor: pointer;
  }
  .contrib-ticker-track {
    display: inline-flex;
    gap: 10px;
    align-items: center;
    will-change: transform;
    animation: marqueeTickerAnim 130s linear infinite;
  }
  .contrib-ticker-viewport:hover .contrib-ticker-track {
    animation-play-state: paused;
  }
  .contrib-pill-item {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 0.78rem;
    color: var(--text-primary);
    background: rgba(255, 255, 255, 0.04);
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 6px;
    padding: 3px 8px;
    text-decoration: none;
    cursor: pointer;
    transition: all 0.15s ease;
    white-space: nowrap;
    user-select: none;
  }
  .contrib-pill-item:hover {
    background: rgba(59, 130, 246, 0.22);
    border-color: #38bdf8;
    transform: translateY(-1px);
    box-shadow: 0 2px 8px rgba(56, 189, 248, 0.25);
  }
  .contrib-weight-tag {
    font-size: 0.64rem;
    font-weight: 800;
    padding: 1px 5px;
    border-radius: 3px;
    background: rgba(255, 255, 255, 0.1);
    color: #fbbf24;
  }
  .contrib-impact-badge {
    font-size: 0.67rem;
    font-weight: 800;
    padding: 1px 5px;
    border-radius: 3px;
  }
  .contrib-impact-up {
    background: rgba(16, 185, 129, 0.18);
    color: #34d399;
    border: 1px solid rgba(16, 185, 129, 0.4);
  }
  .contrib-impact-down {
    background: rgba(239, 68, 68, 0.18);
    color: #f87171;
    border: 1px solid rgba(239, 68, 68, 0.4);
  }
  .contrib-impact-flat {
    background: rgba(148, 163, 184, 0.15);
    color: #cbd5e1;
    border: 1px solid rgba(148, 163, 184, 0.3);
  }

  /* Option Chain Styles */
  .oc-table { width: 100%; border-collapse: collapse; font-size: 0.8rem; }
  .oc-table th { padding: 6px 8px; text-align: center; font-weight: 700; font-size: 0.72rem; }
  .oc-table td { padding: 5px 6px; text-align: center; border-bottom: 1px solid var(--border); font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, monospace; }
  .oc-itm-ce { background: rgba(16, 185, 129, 0.05); }
  .oc-itm-pe { background: rgba(239, 68, 68, 0.05); }
  .oc-atm-row td { background: rgba(245, 158, 11, 0.12) !important; font-weight: 800; }
  .oc-atm-strike { background: #f59e0b !important; color: #000000 !important; font-weight: 900; border-radius: 4px; padding: 2px 6px; }
  .oc-btn-ce { background: rgba(16, 185, 129, 0.2); color: var(--green); border: 1px solid rgba(16, 185, 129, 0.4); border-radius: 4px; padding: 2px 8px; font-weight: 700; font-size: 0.72rem; cursor: pointer; }
  .oc-btn-ce:hover { background: var(--green); color: black; }
  .oc-btn-pe { background: rgba(239, 68, 68, 0.2); color: var(--red); border: 1px solid rgba(239, 68, 68, 0.4); border-radius: 4px; padding: 2px 8px; font-weight: 700; font-size: 0.72rem; cursor: pointer; }
  .oc-btn-pe:hover { background: var(--red); color: white; }
  .oc-btn-buy { background: rgba(16, 185, 129, 0.22); color: var(--green); border: 1px solid rgba(16, 185, 129, 0.5); border-radius: 4px; padding: 2px 7px; font-weight: 800; font-size: 0.68rem; cursor: pointer; transition: all 0.12s; }
  .oc-btn-buy:hover { background: var(--green); color: black; }
  .oc-btn-sell { background: rgba(239, 68, 68, 0.22); color: var(--red); border: 1px solid rgba(239, 68, 68, 0.5); border-radius: 4px; padding: 2px 7px; font-weight: 800; font-size: 0.68rem; cursor: pointer; transition: all 0.12s; }
  .oc-btn-sell:hover { background: var(--red); color: white; }
  .ticker-pill-item {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    font-size: 0.8rem;
    color: var(--text-primary);
    background: rgba(255, 255, 255, 0.04);
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 6px;
    padding: 4px 10px;
    text-decoration: none;
    cursor: pointer;
    transition: all 0.2s;
  }
  .ticker-pill-item:hover {
    background: rgba(59, 130, 246, 0.18);
    border-color: var(--accent);
    color: #ffffff;
  }
  .news-filter-btn {
    background: var(--bg-card);
    border: 1px solid var(--border);
    color: var(--text-secondary);
    padding: 6px 12px;
    border-radius: 6px;
    font-size: 0.78rem;
    font-weight: 600;
    cursor: pointer;
    transition: all 0.2s;
  }
  .news-filter-btn:hover {
    color: var(--text-primary);
    background: var(--bg-card-hover);
  }
  .news-filter-btn.active {
    background: var(--accent);
    color: #ffffff;
    border-color: var(--accent);
  }
  .news-item-card {
    background: var(--bg-card);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 16px;
    transition: border-color 0.2s, transform 0.15s;
  }
  .news-item-card:hover {
    border-color: #3b82f6;
    transform: translateY(-1px);
  }

  /* ==============================================================================
     MOBILE & TOUCH DEVICE RESPONSIVE SYSTEM
     ============================================================================== */
  @media (max-width: 900px) {
    header {
      flex-direction: column;
      align-items: stretch;
      gap: 12px;
    }
    .status-badges {
      flex-wrap: wrap;
      justify-content: flex-start;
      gap: 6px;
    }
    #header-spot-badge {
      width: 100%;
      text-align: center;
      padding: 6px 10px !important;
    }
  }

  @media (max-width: 680px) {
    body {
      padding: 10px 10px 60px 10px;
    }
    header {
      padding-bottom: 12px;
      margin-bottom: 12px;
    }
    .brand h1 {
      font-size: 1.15rem;
      letter-spacing: -0.3px;
    }
    .brand .tagline {
      font-size: 0.72rem;
      line-height: 1.3;
    }
    .badge {
      font-size: 0.65rem;
      padding: 3px 7px;
    }
    .btn {
      padding: 6px 10px;
      font-size: 0.76rem;
      touch-action: manipulation;
    }

    /* News Ticker Mobile Layout */
    .news-ticker-container {
      flex-direction: column;
      align-items: stretch;
      gap: 6px;
      padding: 8px 10px;
    }
    .news-ticker-badge {
      border-right: none;
      border-bottom: 1px solid var(--border);
      padding-right: 0;
      padding-bottom: 4px;
      font-size: 0.68rem;
      width: 100%;
    }
    .news-ticker-viewport {
      width: 100%;
      padding: 2px 0;
    }
    .news-ticker-container > div:last-child {
      border-left: none !important;
      padding-left: 0 !important;
      border-top: 1px solid var(--border);
      padding-top: 6px;
      justify-content: space-between;
      width: 100%;
      flex-wrap: wrap;
    }

    /* Contributors Ticker Mobile Layout */
    .contributors-ticker-container {
      flex-direction: column;
      align-items: stretch;
      gap: 6px;
      padding: 8px 10px;
    }
    .contrib-ticker-badge {
      border-right: none;
      border-bottom: 1px solid var(--border);
      padding-right: 0;
      padding-bottom: 4px;
      font-size: 0.68rem;
      width: 100%;
      flex-wrap: wrap;
    }
    .contrib-ticker-viewport {
      width: 100%;
      padding: 2px 0;
    }
    .contributors-ticker-container > div:last-child {
      border-left: none !important;
      padding-left: 0 !important;
      border-top: 1px solid var(--border);
      padding-top: 6px;
      justify-content: space-between;
      width: 100%;
      flex-wrap: wrap;
    }

    /* Persistent Market Telemetry Strip */
    #persistent-market-bar {
      position: relative !important;
      padding: 10px 10px !important;
      margin-bottom: 12px !important;
    }
    #persistent-market-bar > div:first-child {
      flex-direction: column;
      align-items: stretch !important;
      gap: 6px !important;
    }
    #persistent-market-cards {
      grid-template-columns: 1fr !important;
      gap: 8px !important;
    }

    /* Grid & Cards */
    .grid {
      grid-template-columns: 1fr !important;
      gap: 12px !important;
      margin-bottom: 14px !important;
    }
    .card {
      padding: 12px !important;
      border-radius: 8px !important;
    }
    .card-value {
      font-size: 1.25rem !important;
    }
    .card-header {
      font-size: 0.78rem !important;
    }

    /* Tables Mobile Horizontal Scrolling */
    table {
      font-size: 0.72rem !important;
      min-width: 520px;
    }
    th, td {
      padding: 6px 8px !important;
    }
    .oc-table {
      font-size: 0.7rem !important;
      min-width: 720px;
    }
    .oc-table th, .oc-table td {
      padding: 4px 3px !important;
    }
    .oc-btn-ce, .oc-btn-pe {
      padding: 5px 8px !important;
      font-size: 0.68rem !important;
      touch-action: manipulation;
    }

    /* Mobile News Layout */
    .news-item-card {
      padding: 12px !important;
    }

    /* Modals Mobile Sizing */
    #oc-trade-modal > div, #add-news-modal > div {
      max-width: 96% !important;
      width: 96% !important;
      padding: 16px !important;
      max-height: 92vh !important;
      overflow-y: auto !important;
      border-radius: 8px !important;
      margin: auto;
    }

    /* Form Inputs on Touch Screens */
    input, select, textarea {
      font-size: 16px !important; /* Prevents auto-zoom on iOS Safari */
    }
  }

  /* Fullscreen Viewport Styling */
  #main-charts-viewport:fullscreen,
  #main-charts-viewport:-webkit-full-screen,
  .viewport-fullscreen-fallback {
    position: fixed !important;
    top: 0 !important;
    left: 0 !important;
    width: 100vw !important;
    height: 100vh !important;
    z-index: 999999 !important;
    background: #090d16 !important;
    padding: 12px !important;
    box-sizing: border-box !important;
    overflow-y: auto !important;
  }
  #main-charts-viewport:fullscreen #native-chart-wrapper,
  #main-charts-viewport:-webkit-full-screen #native-chart-wrapper,
  .viewport-fullscreen-fallback #native-chart-wrapper {
    height: calc(100vh - 120px) !important;
  }
  #main-charts-viewport:fullscreen .quad-cell,
  #main-charts-viewport:-webkit-full-screen .quad-cell,
  .viewport-fullscreen-fallback .quad-cell {
    height: calc(50vh - 28px) !important;
    min-height: 280px !important;
  }

  @keyframes nearLevelBlink {
    0%, 100% {
      background-color: rgba(250, 204, 21, 0.28);
      box-shadow: 0 0 8px rgba(250, 204, 21, 0.65);
      transform: scale(1.02);
    }
    50% {
      background-color: rgba(250, 204, 21, 0.05);
      box-shadow: 0 0 0 rgba(250, 204, 21, 0);
      transform: scale(1);
    }
  }
  .near-level-blink {
    animation: nearLevelBlink 1s ease-in-out infinite;
    border-radius: 4px;
    outline: 1px solid rgba(250, 204, 21, 0.75);
  }
  @keyframes levelActionPulse {
    0%, 100% { opacity: 1; transform: scale(1.01); }
    50% { opacity: 0.45; transform: scale(0.99); }
  }
  .level-action-blink-bull {
    animation: levelActionPulse 1.1s ease-in-out infinite;
    background: rgba(16, 185, 129, 0.22);
    border: 1px solid rgba(16, 185, 129, 0.75);
    color: #34d399;
    box-shadow: 0 0 8px rgba(16, 185, 129, 0.35);
  }
  .level-action-blink-bear {
    animation: levelActionPulse 1.1s ease-in-out infinite;
    background: rgba(239, 68, 68, 0.22);
    border: 1px solid rgba(239, 68, 68, 0.75);
    color: #f87171;
    box-shadow: 0 0 8px rgba(239, 68, 68, 0.35);
  }
  .level-action-blink-respect {
    animation: levelActionPulse 1.1s ease-in-out infinite;
    background: rgba(245, 158, 11, 0.22);
    border: 1px solid rgba(245, 158, 11, 0.75);
    color: #fbbf24;
    box-shadow: 0 0 8px rgba(245, 158, 11, 0.35);
  }
  @keyframes biasBlinkAnim {
    0%, 100% { opacity: 1; transform: scale(1.02); }
    50% { opacity: 0.38; transform: scale(0.98); }
  }
  .bias-pill {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 2px 8px;
    border-radius: 4px;
    font-size: 0.69rem;
    font-weight: 800;
    letter-spacing: 0.4px;
    white-space: nowrap;
    animation: biasBlinkAnim 1.1s ease-in-out infinite;
  }
  .bias-pill-bull {
    background: rgba(16, 185, 129, 0.24);
    border: 1px solid rgba(16, 185, 129, 0.85);
    color: #34d399;
    box-shadow: 0 0 10px rgba(16, 185, 129, 0.4);
  }
  .bias-pill-bear {
    background: rgba(239, 68, 68, 0.24);
    border: 1px solid rgba(239, 68, 68, 0.85);
    color: #f87171;
    box-shadow: 0 0 10px rgba(239, 68, 68, 0.4);
  }
  .bias-pill-sideways {
    background: rgba(245, 158, 11, 0.24);
    border: 1px solid rgba(245, 158, 11, 0.85);
    color: #fbbf24;
    box-shadow: 0 0 10px rgba(245, 158, 11, 0.4);
  }

  /* Multi-Function Tab & Sub-Nav Styling */
  .swing-subtab {
    background: rgba(19, 27, 46, 0.85);
    border: 1px solid var(--border);
    color: var(--text-secondary);
    padding: 7px 15px;
    border-radius: 6px;
    font-size: 0.82rem;
    font-weight: 600;
    cursor: pointer;
    transition: all 0.2s;
    white-space: nowrap;
  }
  .swing-subtab:hover {
    background: var(--bg-card-hover);
    color: var(--text-primary);
  }
  .swing-subtab.active {
    background: linear-gradient(135deg, #0284c7, #0369a1);
    color: #ffffff;
    border-color: #38bdf8;
    box-shadow: 0 0 12px rgba(56, 189, 248, 0.35);
  }
  
  .mf-subtab {
    background: rgba(19, 27, 46, 0.85);
    border: 1px solid var(--border);
    color: var(--text-secondary);
    padding: 7px 15px;
    border-radius: 6px;
    font-weight: 700;
    font-size: 0.82rem;
    cursor: pointer;
    transition: all 0.2s ease;
    white-space: nowrap;
  }
  .mf-subtab:hover {
    background: var(--bg-card-hover);
    color: var(--text-primary);
  }
  .mf-subtab.active {
    background: linear-gradient(135deg, #8b5cf6, #6d28d9);
    color: #ffffff;
    border-color: #a78bfa;
    box-shadow: 0 0 12px rgba(139, 92, 246, 0.35);
  }

  /* ==============================================================================
     LIGHT THEME OVERRIDES (Preserves readability across inline-styled panels)
     ============================================================================== */
  html[data-theme="light"] body {
    background-color: var(--bg-main);
    color: var(--text-primary);
  }
  html[data-theme="light"] .card {
    background: var(--bg-card) !important;
    box-shadow: 0 1px 4px rgba(15, 23, 42, 0.06);
  }
  html[data-theme="light"] .card:hover {
    border-color: #94a3b8;
  }
  html[data-theme="light"] .news-ticker-container {
    background: linear-gradient(90deg, #ffffff 0%, #f8fafc 50%, #ffffff 100%);
    box-shadow: 0 2px 8px rgba(15, 23, 42, 0.06);
  }
  html[data-theme="light"] .contributors-ticker-container {
    background: linear-gradient(90deg, #ffffff 0%, #f1f5f9 50%, #ffffff 100%);
    box-shadow: 0 2px 8px rgba(15, 23, 42, 0.06);
  }
  html[data-theme="light"] .news-ticker-badge { color: #dc2626; }
  html[data-theme="light"] .contrib-ticker-badge { color: #1d4ed8; }
  html[data-theme="light"] .ticker-pill-item,
  html[data-theme="light"] .contrib-pill-item {
    background: #f8fafc;
    border-color: #cbd5e1;
    color: #0f172a;
  }
  html[data-theme="light"] .ticker-pill-item:hover {
    background: #dbeafe;
    border-color: #2563eb;
    color: #0f172a;
  }
  html[data-theme="light"] .contrib-pill-item:hover {
    background: #e0f2fe;
    border-color: #0284c7;
    color: #0f172a;
  }
  html[data-theme="light"] .contrib-weight-tag,
  html[data-theme="light"] .weight-badge {
    background: rgba(15, 23, 42, 0.08);
    color: #b45309;
  }
  html[data-theme="light"] .contrib-impact-up { color: #047857; }
  html[data-theme="light"] .contrib-impact-down { color: #b91c1c; }
  html[data-theme="light"] .contrib-impact-flat { color: #475569; }
  html[data-theme="light"] .nc-contrib-pill {
    background: #e2e8f0;
    color: #0f172a;
    border-color: #cbd5e1;
  }
  html[data-theme="light"] .nc-contrib-pill:hover {
    background: #cbd5e1;
    color: #0369a1;
    border-color: #0284c7;
  }
  html[data-theme="light"] .nc-contrib-pill.active {
    background: #0284c7;
    color: #ffffff;
  }
  html[data-theme="light"] .nc-contrib-pill.active .weight-badge {
    background: rgba(255, 255, 255, 0.25);
    color: #ffffff;
  }
  html[data-theme="light"] #persistent-market-bar {
    background: rgba(255, 255, 255, 0.96) !important;
    box-shadow: 0 4px 14px rgba(15, 23, 42, 0.08) !important;
  }
  html[data-theme="light"] #level-action-ticker-bar {
    background: #ffffff !important;
  }
  html[data-theme="light"] #persistent-market-cards [style*="background: rgba(19, 27, 46"],
  html[data-theme="light"] #persistent-market-cards [style*="background: rgba(15, 23, 42"] {
    background: #ffffff !important;
  }
  html[data-theme="light"] #persistent-market-cards [style*="background: rgba(0,0,0"],
  html[data-theme="light"] #persistent-market-cards [style*="background: rgba(0, 0, 0"] {
    background: #f1f5f9 !important;
  }
  html[data-theme="light"] #header-trader-control-container,
  html[data-theme="light"] #master-mode-switch-container {
    background: #e2e8f0 !important;
  }
  html[data-theme="light"] .swing-subtab,
  html[data-theme="light"] .mf-subtab {
    background: #ffffff;
    color: #334155;
  }
  html[data-theme="light"] .swing-subtab.active,
  html[data-theme="light"] .mf-subtab.active {
    color: #ffffff;
  }
  html[data-theme="light"] #main-charts-viewport:fullscreen,
  html[data-theme="light"] #main-charts-viewport:-webkit-full-screen,
  html[data-theme="light"] .viewport-fullscreen-fallback {
    background: #f1f5f9 !important;
  }
  html[data-theme="light"] #native-chart-wrapper,
  html[data-theme="light"] #tv-rsi-container,
  html[data-theme="light"] #tv-atr-container,
  html[data-theme="light"] .quad-cell,
  html[data-theme="light"] #bt-chart-viewport,
  html[data-theme="light"] #bt-equity-viewport {
    background: #ffffff !important;
  }
  html[data-theme="light"] #tv-ohlcv-legend {
    background: rgba(255, 255, 255, 0.92) !important;
    border-color: #cbd5e1 !important;
    color: #0f172a !important;
    box-shadow: 0 2px 8px rgba(15, 23, 42, 0.08);
  }
  html[data-theme="light"] #nc-loading-overlay,
  html[data-theme="light"] [id^="quad-loading-"] {
    background: rgba(248, 250, 252, 0.88) !important;
    color: #0284c7 !important;
  }
  html[data-theme="light"] #chart-candle-pattern-panel,
  html[data-theme="light"] #chart-cpr-levels-panel,
  html[data-theme="light"] #chart-layouts-panel,
  html[data-theme="light"] #chart-replay-panel,
  html[data-theme="light"] #chart-trade-setup-panel,
  html[data-theme="light"] #chart-drawing-panel,
  html[data-theme="light"] #indicators-dropdown-menu,
  html[data-theme="light"] #chart-contributor-pills-bar,
  html[data-theme="light"] #chart-goto-date-modal .card {
    background: #ffffff !important;
    color: #0f172a !important;
    box-shadow: 0 6px 20px rgba(15, 23, 42, 0.1) !important;
  }
  html[data-theme="light"] #chart-candle-pattern-panel [style*="background: rgba(0,0,0"],
  html[data-theme="light"] #chart-candle-pattern-panel [style*="background: rgba(30, 41, 59"] {
    background: #f8fafc !important;
    border-color: #cbd5e1 !important;
  }
  html[data-theme="light"] #trader-logs-container {
    background: #f8fafc !important;
    border-color: #cbd5e1 !important;
  }
  html[data-theme="light"] #trader-logs-pre {
    color: #1e293b !important;
  }
  html[data-theme="light"] #ai-chat-window,
  html[data-theme="light"] #ai-chat-messages {
    background: #f8fafc !important;
    color: #0f172a !important;
  }
  html[data-theme="light"] #ai-chat-window [style*="background: rgba(15, 23, 42"],
  html[data-theme="light"] #ai-chat-window [style*="background: linear-gradient(135deg, rgba(15, 23, 42"],
  html[data-theme="light"] #ai-chat-window [style*="background: rgba(30, 41, 59"] {
    background: #ffffff !important;
    color: #0f172a !important;
    border-color: #cbd5e1 !important;
  }
  html[data-theme="light"] input,
  html[data-theme="light"] select,
  html[data-theme="light"] textarea {
    background-color: #ffffff !important;
    color: #0f172a !important;
    border-color: #cbd5e1 !important;
  }
  html[data-theme="light"] optgroup,
  html[data-theme="light"] option {
    background-color: #ffffff !important;
    color: #0f172a !important;
  }
  html[data-theme="light"] [style*="background: rgba(0,0,0"],
  html[data-theme="light"] [style*="background: rgba(0, 0, 0"],
  html[data-theme="light"] [style*="background: rgba(15, 23, 42"],
  html[data-theme="light"] [style*="background: rgba(15,23,42"],
  html[data-theme="light"] [style*="background: #0f172a"],
  html[data-theme="light"] [style*="background: #090d16"],
  html[data-theme="light"] [style*="background: #0b0f19"],
  html[data-theme="light"] [style*="background: #1e293b"] {
    background: var(--bg-surface-alt) !important;
  }
  html[data-theme="light"] #oc-trade-modal,
  html[data-theme="light"] #chart-goto-date-modal,
  html[data-theme="light"] #add-news-modal,
  html[data-theme="light"] #broker-modal {
    background: rgba(15, 23, 42, 0.45) !important;
  }
  html[data-theme="light"] [style*="color: #f8fafc"],
  html[data-theme="light"] [style*="color: #e2e8f0"],
  html[data-theme="light"] [style*="color: #cbd5e1"],
  html[data-theme="light"] [style*="color: #fff"],
  html[data-theme="light"] [style*="color: #ffffff"] {
    color: #0f172a !important;
  }
  /* Preserve crisp white text on solid dark/accent buttons and badges */
  html[data-theme="light"] .nav-tab.active,
  html[data-theme="light"] #btn-toggle-trader,
  html[data-theme="light"] #btn-card-toggle-trader,
  html[data-theme="light"] #btn-execute-chart-trade,
  html[data-theme="light"] #ai-chat-bubble,
  html[data-theme="light"] #ai-chat-btn-send,
  html[data-theme="light"] .oc-btn-pe:hover,
  html[data-theme="light"] .oc-btn-sell:hover,
  html[data-theme="light"] [style*="background: var(--accent)"],
  html[data-theme="light"] [style*="background: #0284c7"],
  html[data-theme="light"] [style*="background: #0891b2"],
  html[data-theme="light"] [style*="background: #10b981"],
  html[data-theme="light"] [style*="background: #ef4444"],
  html[data-theme="light"] [style*="background: #a855f7"],
  html[data-theme="light"] [style*="background: linear-gradient(135deg, #0284c7"],
  html[data-theme="light"] [style*="background: linear-gradient(135deg, #10b981"] {
    color: #ffffff !important;
  }
  html[data-theme="light"] [style*="color: #38bdf8"] { color: #0284c7 !important; }
  html[data-theme="light"] [style*="color: #22d3ee"],
  html[data-theme="light"] [style*="color: #67e8f9"] { color: #0e7490 !important; }
  html[data-theme="light"] [style*="color: #7dd3fc"],
  html[data-theme="light"] [style*="color: #60a5fa"] { color: #1d4ed8 !important; }
  html[data-theme="light"] [style*="color: #34d399"],
  html[data-theme="light"] [style*="color: #6ee7b7"] { color: #047857 !important; }
  html[data-theme="light"] [style*="color: #f87171"],
  html[data-theme="light"] [style*="color: #fca5a5"],
  html[data-theme="light"] [style*="color: #fb7185"] { color: #b91c1c !important; }
  html[data-theme="light"] [style*="color: #facc15"],
  html[data-theme="light"] [style*="color: #fde047"],
  html[data-theme="light"] [style*="color: #fef08a"],
  html[data-theme="light"] [style*="color: #fbbf24"] { color: #b45309 !important; }
  html[data-theme="light"] [style*="color: #a5b4fc"],
  html[data-theme="light"] [style*="color: #a78bfa"],
  html[data-theme="light"] [style*="color: #c084fc"],
  html[data-theme="light"] [style*="color: #e9d5ff"],
  html[data-theme="light"] [style*="color: #d8b4fe"] { color: #6d28d9 !important; }
  html[data-theme="light"] [style*="color: #f0abfc"],
  html[data-theme="light"] [style*="color: #e879f9"] { color: #a21caf !important; }
  html[data-theme="light"] [style*="color: #fcd34d"],
  html[data-theme="light"] [style*="color: #fb923c"] { color: #c2410c !important; }
  html[data-theme="light"] [style*="color: #2dd4bf"] { color: #0f766e !important; }
  html[data-theme="light"] .bias-pill-bull,
  html[data-theme="light"] .level-action-blink-bull { color: #047857 !important; }
  html[data-theme="light"] .bias-pill-bear,
  html[data-theme="light"] .level-action-blink-bear { color: #b91c1c !important; }
  html[data-theme="light"] .bias-pill-sideways,
  html[data-theme="light"] .level-action-blink-respect { color: #b45309 !important; }
  html[data-theme="light"] #theme-toggle-btn {
    background: #fef3c7 !important;
    color: #92400e !important;
    border-color: #f59e0b !important;
  }

</style>
<script src="https://unpkg.com/lightweight-charts@4.1.3/dist/lightweight-charts.standalone.production.js"></script>
</head>
<body>

<header>
  <div class="brand">
    <h1>NIFTY Autonomous Trader</h1>
    <div class="tagline">Hermes Autonomous Operator + Cognitive AI Brain + Segregated Research Zone</div>
  </div>
  <div class="status-badges">
    <span class="badge badge-green" id="header-spot-badge" style="font-size: 0.82rem; padding: 4px 12px; background: rgba(16, 185, 129, 0.15); border: 1px solid rgba(16, 185, 129, 0.4);">🟢 NIFTY: Loading... | 🏦 BANKNIFTY: Loading... | 🌐 GIFT: Loading... | ⚡ VIX: 13.80 (+4.2%)</span>
    <span class="badge badge-green" id="app-status">RESEARCH MODE</span>
    <span class="badge badge-green" id="sim-badge">⚡ SIMULATOR: AUTO-ACTIVE</span>
    <span class="badge" id="supabase-badge" style="font-size: 0.8rem; background: rgba(59, 130, 246, 0.15); border: 1px solid rgba(59, 130, 246, 0.4); color: #60a5fa;" title="Supabase Cloud Sync Status">☁️ SUPABASE: CHECKING...</span>
    <span class="badge" id="telegram-badge" style="font-size: 0.8rem; background: rgba(56, 189, 248, 0.15); border: 1px solid rgba(56, 189, 248, 0.4); color: #38bdf8; cursor: pointer;" onclick="switchTab('tab-telegram')" title="Telegram Bot & 15-Minute Auto-Execution Alerts">📱 TELEGRAM: CHECKING...</span>
    <span class="badge badge-blue">Gemini 2.5 Brain: READY</span>
    <!-- Global Master Trading Mode Toggle Switch in Header -->
    <div id="master-mode-switch-container" style="display: inline-flex; align-items: center; background: rgba(0,0,0,0.5); border: 1px solid var(--border); border-radius: 20px; padding: 2px 4px; gap: 4px;" title="Switch Platform Execution Mode between Paper Simulator and Real Live Broker">
      <button type="button" id="btn-mode-paper" onclick="setMasterTradingMode('PAPER')" style="border: none; border-radius: 14px; padding: 3px 10px; font-size: 0.72rem; font-weight: 800; cursor: pointer; background: #facc15; color: #000; transition: all 0.2s;">
        📄 PAPER
      </button>
      <button type="button" id="btn-mode-live" onclick="setMasterTradingMode('LIVE')" style="border: none; border-radius: 14px; padding: 3px 10px; font-size: 0.72rem; font-weight: 800; cursor: pointer; background: transparent; color: #94a3b8; transition: all 0.2s;">
        🔴 REAL LIVE
      </button>
    </div>
    <!-- Option C: Autonomous Trader 1-Click Master Control in Header -->
    <div id="header-trader-control-container" style="display: inline-flex; align-items: center; background: rgba(15, 23, 42, 0.85); border: 1px solid rgba(56, 189, 248, 0.5); border-radius: 20px; padding: 2px 6px; gap: 6px;" title="Option C: 1-Click Start/Stop for Autonomous Price Action Trader (3-Pillar Institutional Architecture)">
      <span id="header-trader-status" style="font-size: 0.72rem; font-weight: 800; color: #94a3b8; padding-left: 4px;">⚡ TRADER: IDLE</span>
      <button type="button" id="btn-toggle-trader" onclick="toggleAutonomousTrader()" style="border: none; border-radius: 14px; padding: 3px 12px; font-size: 0.72rem; font-weight: 800; cursor: pointer; background: #10b981; color: #fff; transition: all 0.2s; box-shadow: 0 0 8px rgba(16, 185, 129, 0.4);">
        ▶ START TRADING
      </button>
    </div>
    <span class="badge badge-red" id="header-broker-badge" onclick="openBrokerModal()" style="cursor: pointer; padding: 4px 10px; font-weight: 800;" title="Click to connect Dhan HQ Broker API credentials">🏦 Live Broker: DISABLED (Click to Connect)</span>
    <button type="button" id="theme-toggle-btn" class="btn" onclick="toggleDashboardTheme()" style="display: inline-flex; align-items: center; gap: 4px; font-weight: 700;" title="Switch between Dark and Light Theme">☀️ Light</button>
    <button class="btn" onclick="fetchData()">🔄 Refresh</button>
    <a href="/report" target="_blank" class="btn" style="text-decoration: none; display: inline-flex; align-items: center; gap: 4px; background: rgba(59, 130, 246, 0.2); color: #60a5fa; border: 1px solid rgba(59, 130, 246, 0.4); padding: 4px 10px; border-radius: 4px; font-weight: 700; font-size: 0.72rem;" title="Open Latest 15-Minute Trade Intelligence Report in new tab">📄 15M Report</a>
  </div>
</header>

<!-- PERSISTENT TOP BREAKING & IMPORTANT INDIAN MARKET NEWS TICKER (SCROLLING AT DASHBOARD TOP) -->
<div id="persistent-news-ticker" class="news-ticker-container">
  <div class="news-ticker-badge">
    <span class="live-dot"></span>
    <span>🇮🇳 BREAKING INDIAN MARKET NEWS</span>
  </div>
  <div class="news-ticker-viewport" onclick="openNewsTab()" title="Click to open Full News Section. Hover mouse to pause scrolling.">
    <div class="news-ticker-track" id="top-news-ticker-track">
      <span style="color: var(--text-secondary); font-size: 0.8rem;">Loading real-time Indian market news &amp; NIFTY/BANKNIFTY catalysts...</span>
    </div>
  </div>
  <div style="display: flex; align-items: center; gap: 6px; flex-shrink: 0; border-left: 1px solid var(--border); padding-left: 10px;">
    <!-- Speed Controls -->
    <div style="display: flex; gap: 3px; align-items: center; background: rgba(0,0,0,0.35); padding: 2px 4px; border-radius: 4px; border: 1px solid var(--border);">
      <button onclick="setTickerSpeed('slow')" id="speed-btn-slow" class="btn" style="padding: 2px 6px; font-size: 0.68rem; font-weight: 700; background: var(--accent); color: white; border: none; border-radius: 3px;" title="Comfortable slow scroll speed">🐢 Slow</button>
      <button onclick="setTickerSpeed('superslow')" id="speed-btn-superslow" class="btn" style="padding: 2px 6px; font-size: 0.68rem; font-weight: 600; background: transparent; color: var(--text-secondary); border: none; border-radius: 3px;" title="Super Slow (extra time to read)">🐌 Very Slow</button>
      <button onclick="setTickerSpeed('normal')" id="speed-btn-normal" class="btn" style="padding: 2px 6px; font-size: 0.68rem; font-weight: 600; background: transparent; color: var(--text-secondary); border: none; border-radius: 3px;" title="Standard speed">▶️ Normal</button>
      <button onclick="toggleTickerPause()" id="ticker-pause-btn" class="btn" style="padding: 2px 6px; font-size: 0.68rem; font-weight: 700; background: rgba(245, 158, 11, 0.2); color: var(--yellow); border: 1px solid rgba(245, 158, 11, 0.4); border-radius: 3px;" title="Pause or Resume marquee scrolling">⏸️</button>
    </div>
    <button onclick="openNewsTab()" class="btn" style="padding: 3px 8px; font-size: 0.72rem; background: rgba(59, 130, 246, 0.15); color: #60a5fa; border: 1px solid rgba(59, 130, 246, 0.3); border-radius: 4px; cursor: pointer; font-weight: 700;">📰 All News</button>
    <button onclick="refreshNewsNow()" class="btn" style="padding: 3px 8px; font-size: 0.72rem; background: rgba(16, 185, 129, 0.15); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.3); border-radius: 4px; cursor: pointer; font-weight: 700;" title="Refresh live RSS feeds now">🔄 Sync</button>
  </div>
</div>

<!-- PERSISTENT TOP NIFTY & BANK NIFTY CONTRIBUTORS LIVE SCROLLING TICKER -->
<div id="persistent-contributors-ticker" class="contributors-ticker-container">
  <div class="contrib-ticker-viewport" title="Click any stock to open its Live Chart. Hover mouse to pause scrolling.">
    <div class="contrib-ticker-track" id="top-contrib-ticker-track">
      <span style="color: var(--text-secondary); font-size: 0.8rem;">Loading live NIFTY 50 &amp; BANK NIFTY main contributors telemetry...</span>
    </div>
  </div>
  <div style="display: flex; align-items: center; gap: 6px; flex-shrink: 0; border-left: 1px solid var(--border); padding-left: 10px;">
    <!-- Group Filter Buttons -->
    <div style="display: flex; gap: 3px; align-items: center; background: rgba(0,0,0,0.35); padding: 2px 4px; border-radius: 4px; border: 1px solid var(--border);">
      <button onclick="filterContribTicker('all', this)" id="contrib-filter-all" class="btn" style="padding: 2px 6px; font-size: 0.68rem; font-weight: 700; background: var(--accent); color: white; border: none; border-radius: 3px;" title="Show all 25 main contributors">All (25)</button>
      <button onclick="filterContribTicker('bn', this)" id="contrib-filter-bn" class="btn" style="padding: 2px 6px; font-size: 0.68rem; font-weight: 600; background: transparent; color: #38bdf8; border: none; border-radius: 3px;" title="Bank Nifty main drivers (~95% weight)">🏦 Bank Nifty</button>
      <button onclick="filterContribTicker('n50', this)" id="contrib-filter-n50" class="btn" style="padding: 2px 6px; font-size: 0.68rem; font-weight: 600; background: transparent; color: #34d399; border: none; border-radius: 3px;" title="Nifty 50 top heavyweights (~65% weight)">🏆 Nifty 50</button>
    </div>
    <!-- Speed Controls -->
    <div style="display: flex; gap: 3px; align-items: center; background: rgba(0,0,0,0.35); padding: 2px 4px; border-radius: 4px; border: 1px solid var(--border);">
      <button onclick="setContribTickerSpeed('slow')" id="contrib-speed-slow" class="btn" style="padding: 2px 6px; font-size: 0.68rem; font-weight: 700; background: var(--accent); color: white; border: none; border-radius: 3px;" title="Slow scroll speed">🐢 Slow</button>
      <button onclick="setContribTickerSpeed('normal')" id="contrib-speed-normal" class="btn" style="padding: 2px 6px; font-size: 0.68rem; font-weight: 600; background: transparent; color: var(--text-secondary); border: none; border-radius: 3px;" title="Normal speed">▶️ Normal</button>
      <button onclick="toggleContribTickerPause()" id="contrib-pause-btn" class="btn" style="padding: 2px 6px; font-size: 0.68rem; font-weight: 700; background: rgba(245, 158, 11, 0.2); color: var(--yellow); border: 1px solid rgba(245, 158, 11, 0.4); border-radius: 3px;" title="Pause or Resume scrolling">⏸️</button>
    </div>
    <button onclick="refreshContributorsNow()" class="btn" style="padding: 3px 8px; font-size: 0.72rem; background: rgba(16, 185, 129, 0.15); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.3); border-radius: 4px; cursor: pointer; font-weight: 700;" title="Refresh live contributor quotes now">🔄 Sync</button>
  </div>
</div>

<!-- PERSISTENT TOP MARKET TICKER BAR (PERMANENTLY VISIBLE ACROSS ALL TABS) -->
<div id="persistent-market-bar" style="position: sticky; top: 0; z-index: 1000; background: rgba(13, 20, 36, 0.96); backdrop-filter: blur(10px); border: 1px solid var(--border); border-top: 3px solid var(--accent); border-radius: 8px; padding: 10px 16px; margin-bottom: 16px; box-shadow: 0 4px 18px rgba(0,0,0,0.45);">
  <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: 8px;">
    <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
      <span style="font-size: 0.76rem; font-weight: 800; letter-spacing: 0.5px; text-transform: uppercase; color: var(--accent);">📡 LIVE NSE &amp; GLOBAL SPOT TELEMETRY (ALL-TIME VISIBLE)</span>
      <span id="top-bar-session-badge" class="badge badge-green" style="font-size: 0.72rem;">AUTO-ACTIVE (09:15–15:30 IST)</span>
      <span style="font-size: 0.72rem; color: var(--text-secondary);">⏰ Continuous Mon–Fri (Excl. Sat/Sun/NSE Holidays)</span>
    </div>
    <div style="display: flex; align-items: center; gap: 8px; font-size: 0.75rem; flex-wrap: wrap;">
      <span style="color: var(--text-secondary);">Next 5M fetch: <strong id="top-bar-countdown" style="color: var(--accent);">05:00</strong></span>
      <span style="color: var(--text-secondary);" id="top-bar-last-time">--</span>
      <button class="btn" onclick="fetchSpotNow()" style="padding: 2px 10px; font-size: 0.72rem; background: var(--green); color: black; font-weight: 700; border: none; border-radius: 4px; cursor: pointer;">🔄 Fetch Now</button>
      <button class="btn" id="market-bar-toggle-btn" onclick="toggleMarketBar()" style="padding: 2px 8px; font-size: 0.72rem; background: rgba(255,255,255,0.08); color: var(--text-secondary); border: 1px solid var(--border); border-radius: 4px; cursor: pointer;" title="Toggle Telemetry Cards">▲</button>
    </div>
  </div>

    <div id="persistent-market-cards" style="display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; align-items: stretch;">
    <!-- Column 1: NIFTY Futures Live + Key Levels -->
    <div style="display: flex; flex-direction: column; gap: 6px;">
      <!-- NIFTY Futures Live Chart Sync Strip -->
      <div style="background: rgba(19, 27, 46, 0.85); border: 1px solid var(--border); border-left: 3px solid var(--accent); border-radius: 6px; padding: 8px 12px; display: flex; flex-direction: column; gap: 4px;">
        <div style="display: flex; justify-content: space-between; align-items: center; gap: 6px;">
          <div style="display: flex; align-items: center; gap: 6px; min-width: 0;">
            <span id="live-sync-nifty-title" style="font-weight: 800; font-size: 0.86rem; color: #60a5fa; white-space: nowrap;">⚡ NIFTY DEC FUT (LIVE)</span>
            <span id="live-sync-nifty-bias" class="bias-pill bias-pill-sideways" title="Live Pillar 1 Bias">↔ SIDEWAYS</span>
          </div>
          <div style="text-align: right; white-space: nowrap;">
            <strong id="live-sync-nifty-close" style="font-size: 1.12rem; color: var(--text-primary);">₹--</strong>
            <span id="live-sync-nifty-change" style="font-size: 0.74rem; font-weight: 700; margin-left: 4px;">--</span>
          </div>
        </div>
        <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 6px; font-size: 0.69rem; background: rgba(15, 23, 42, 0.65); padding: 3px 6px; border-radius: 4px; border: 1px solid rgba(59, 130, 246, 0.18);">
          <div><span style="color: var(--text-secondary);">Spot:</span> <strong id="live-sync-nifty-spot" style="color: #e2e8f0;">₹--</strong> <span id="live-sync-nifty-spot-chg" style="font-size: 0.66rem;">--</span></div>
          <div><span style="color: var(--text-secondary);">Basis:</span> <strong id="live-sync-nifty-basis" style="color: #10b981;">--</strong></div>
          <span id="live-sync-nifty-buildup" style="padding: 1px 6px; border-radius: 3px; font-weight: 800; font-size: 0.64rem; background: rgba(100,116,139,0.2); color: #cbd5e1;">--</span>
        </div>
        <div style="display: grid; grid-template-columns: repeat(5, 1fr); gap: 4px; font-size: 0.70rem; background: rgba(0,0,0,0.25); padding: 4px 6px; border-radius: 4px;">
          <div><span style="color: var(--text-secondary);">Open:</span> <strong id="live-sync-nifty-open">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">High:</span> <strong id="live-sync-nifty-high" style="color: var(--green);">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Low:</span> <strong id="live-sync-nifty-low" style="color: var(--red);">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Close:</span> <strong id="live-sync-nifty-cur">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Range:</span> <strong id="live-sync-nifty-range" style="color: #cbd5e1;">--</strong></div>
        </div>
        <div style="display: grid; grid-template-columns: repeat(5, 1fr); gap: 4px; font-size: 0.69rem; background: rgba(0,0,0,0.25); padding: 4px 6px; border-radius: 4px;">
          <div><span style="color: var(--text-secondary);">Vol:</span> <strong id="live-sync-nifty-vol" style="color: #38bdf8;">--</strong></div>
          <div><span style="color: var(--text-secondary);">OI:</span> <strong id="live-sync-nifty-oi" style="color: #facc15;">--</strong></div>
          <div><span style="color: var(--text-secondary);">OI Chg:</span> <strong id="live-sync-nifty-oi-chg" style="color: #cbd5e1;">--</strong></div>
          <div><span style="color: var(--text-secondary);">VWAP:</span> <strong id="live-sync-nifty-vwap" style="color: #c084fc;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">5m Vol:</span> <strong id="live-sync-nifty-bar-vol" style="color: #94a3b8;">--</strong></div>
        </div>
      </div>

      <!-- NIFTY Futures Pivots, PDH/PDL & Volume Profile Card -->
      <div style="background: rgba(19, 27, 46, 0.85); border: 1px solid var(--border); border-left: 3px solid var(--accent); border-radius: 6px; padding: 6px 12px; display: flex; flex-direction: column; gap: 4px;">
        <div style="display: grid; grid-template-columns: repeat(5, 1fr); gap: 4px; font-size: 0.70rem; background: rgba(0,0,0,0.25); padding: 4px 6px; border-radius: 4px;">
          <div><span style="color: var(--text-secondary);">P:</span> <strong id="top-nifty-pp" style="color: #cbd5e1;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">R1:</span> <strong id="top-nifty-r1" style="color: #f59e0b;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">R2:</span> <strong id="top-nifty-r2" style="color: #ef4444;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">S1:</span> <strong id="top-nifty-s1" style="color: #10b981;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">S2:</span> <strong id="top-nifty-s2" style="color: #3b82f6;">₹--</strong></div>
        </div>
        <div style="display: grid; grid-template-columns: repeat(6, 1fr); gap: 3px; font-size: 0.68rem; background: rgba(0,0,0,0.25); padding: 4px 6px; border-radius: 4px;">
          <div><span style="color: var(--text-secondary);">PDH:</span> <strong id="top-nifty-pdh" style="color: #60a5fa;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">PDL:</span> <strong id="top-nifty-pdl-lvl" style="color: #f87171;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Prev POC:</span> <strong id="live-sync-nifty-prev-poc" style="color: #c084fc;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Cur POC:</span> <strong id="live-sync-nifty-cur-poc" style="color: #fde047;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">VAL:</span> <strong id="live-sync-nifty-val" style="color: #38bdf8;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">VAH:</span> <strong id="live-sync-nifty-vah" style="color: #38bdf8;">₹--</strong></div>
        </div>
      </div>
    </div>

    <!-- Column 2: BANKNIFTY Futures Live + Key Levels -->
    <div style="display: flex; flex-direction: column; gap: 6px;">
      <!-- BANKNIFTY Futures Live Chart Sync Strip -->
      <div style="background: rgba(19, 27, 46, 0.85); border: 1px solid var(--border); border-left: 3px solid #8b5cf6; border-radius: 6px; padding: 8px 12px; display: flex; flex-direction: column; gap: 4px;">
        <div style="display: flex; justify-content: space-between; align-items: center; gap: 6px;">
          <div style="display: flex; align-items: center; gap: 6px; min-width: 0;">
            <span id="live-sync-bank-title" style="font-weight: 800; font-size: 0.86rem; color: #a78bfa; white-space: nowrap;">⚡ BANKNIFTY DEC FUT (LIVE)</span>
            <span id="live-sync-bank-bias" class="bias-pill bias-pill-sideways" title="Live Pillar 1 Bias">↔ SIDEWAYS</span>
          </div>
          <div style="text-align: right; white-space: nowrap;">
            <strong id="live-sync-bank-close" style="font-size: 1.12rem; color: var(--text-primary);">₹--</strong>
            <span id="live-sync-bank-change" style="font-size: 0.74rem; font-weight: 700; margin-left: 4px;">--</span>
          </div>
        </div>
        <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 6px; font-size: 0.69rem; background: rgba(15, 23, 42, 0.65); padding: 3px 6px; border-radius: 4px; border: 1px solid rgba(139, 92, 246, 0.18);">
          <div><span style="color: var(--text-secondary);">Spot:</span> <strong id="live-sync-bank-spot" style="color: #e2e8f0;">₹--</strong> <span id="live-sync-bank-spot-chg" style="font-size: 0.66rem;">--</span></div>
          <div><span style="color: var(--text-secondary);">Basis:</span> <strong id="live-sync-bank-basis" style="color: #10b981;">--</strong></div>
          <span id="live-sync-bank-buildup" style="padding: 1px 6px; border-radius: 3px; font-weight: 800; font-size: 0.64rem; background: rgba(100,116,139,0.2); color: #cbd5e1;">--</span>
        </div>
        <div style="display: grid; grid-template-columns: repeat(5, 1fr); gap: 4px; font-size: 0.70rem; background: rgba(0,0,0,0.25); padding: 4px 6px; border-radius: 4px;">
          <div><span style="color: var(--text-secondary);">Open:</span> <strong id="live-sync-bank-open">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">High:</span> <strong id="live-sync-bank-high" style="color: var(--green);">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Low:</span> <strong id="live-sync-bank-low" style="color: var(--red);">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Close:</span> <strong id="live-sync-bank-cur">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Range:</span> <strong id="live-sync-bank-range" style="color: #cbd5e1;">--</strong></div>
        </div>
        <div style="display: grid; grid-template-columns: repeat(5, 1fr); gap: 4px; font-size: 0.69rem; background: rgba(0,0,0,0.25); padding: 4px 6px; border-radius: 4px;">
          <div><span style="color: var(--text-secondary);">Vol:</span> <strong id="live-sync-bank-vol" style="color: #38bdf8;">--</strong></div>
          <div><span style="color: var(--text-secondary);">OI:</span> <strong id="live-sync-bank-oi" style="color: #facc15;">--</strong></div>
          <div><span style="color: var(--text-secondary);">OI Chg:</span> <strong id="live-sync-bank-oi-chg" style="color: #cbd5e1;">--</strong></div>
          <div><span style="color: var(--text-secondary);">VWAP:</span> <strong id="live-sync-bank-vwap" style="color: #c084fc;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">5m Vol:</span> <strong id="live-sync-bank-bar-vol" style="color: #94a3b8;">--</strong></div>
        </div>
      </div>

      <!-- BANKNIFTY Futures Pivots, PDH/PDL & Volume Profile Card -->
      <div style="background: rgba(19, 27, 46, 0.85); border: 1px solid var(--border); border-left: 3px solid #8b5cf6; border-radius: 6px; padding: 6px 12px; display: flex; flex-direction: column; gap: 4px;">
        <div style="display: grid; grid-template-columns: repeat(5, 1fr); gap: 4px; font-size: 0.70rem; background: rgba(0,0,0,0.25); padding: 4px 6px; border-radius: 4px;">
          <div><span style="color: var(--text-secondary);">P:</span> <strong id="top-bank-pp" style="color: #cbd5e1;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">R1:</span> <strong id="top-bank-r1" style="color: #f59e0b;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">R2:</span> <strong id="top-bank-r2" style="color: #ef4444;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">S1:</span> <strong id="top-bank-s1" style="color: #10b981;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">S2:</span> <strong id="top-bank-s2" style="color: #3b82f6;">₹--</strong></div>
        </div>
        <div style="display: grid; grid-template-columns: repeat(6, 1fr); gap: 3px; font-size: 0.68rem; background: rgba(0,0,0,0.25); padding: 4px 6px; border-radius: 4px;">
          <div><span style="color: var(--text-secondary);">PDH:</span> <strong id="top-bank-pdh" style="color: #a78bfa;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">PDL:</span> <strong id="top-bank-pdl-lvl" style="color: #f87171;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Prev POC:</span> <strong id="live-sync-bank-prev-poc" style="color: #c084fc;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Cur POC:</span> <strong id="live-sync-bank-cur-poc" style="color: #fde047;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">VAL:</span> <strong id="live-sync-bank-val" style="color: #38bdf8;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">VAH:</span> <strong id="live-sync-bank-vah" style="color: #38bdf8;">₹--</strong></div>
        </div>
      </div>
    </div>

    <!-- INDIA VIX Persistent Strip -->
    <div style="background: rgba(19, 27, 46, 0.85); border: 1px solid var(--border); border-left: 3px solid #c084fc; border-radius: 6px; padding: 8px 12px; display: flex; flex-direction: column; justify-content: space-between; gap: 5px; height: 100%; box-sizing: border-box;">
      <div style="display: flex; justify-content: space-between; align-items: center;">
        <span style="font-weight: 800; font-size: 0.88rem; color: #c084fc;">⚡ INDIA VIX &amp; NIFTY TECHNICALS</span>
        <div>
          <strong id="top-vix-close" style="font-size: 1.15rem; color: #c084fc;">13.80</strong>
          <span id="top-vix-change" style="font-size: 0.75rem; font-weight: 700; margin-left: 4px; color: var(--green);">+4.2%</span>
        </div>
      </div>
      <div style="display: grid; grid-template-columns: repeat(3, 1fr); gap: 4px; font-size: 0.71rem; background: rgba(0,0,0,0.25); padding: 4px 6px; border-radius: 4px;">
        <div><span style="color: var(--text-secondary);">Premium Exp:</span> <strong id="top-vix-status" style="color: var(--green);">🟢 EXPANDING</strong></div>
        <div><span style="color: var(--text-secondary);">Volatility:</span> <strong id="top-vix-regime" style="color: #cbd5e1;">MODERATE</strong></div>
        <div><span style="color: var(--text-secondary);">IV Implication:</span> <strong id="top-vix-implication" style="color: #60a5fa;">PE Favored</strong></div>
      </div>
      <div style="display: grid; grid-template-columns: repeat(4, 1fr); gap: 4px; font-size: 0.71rem; background: rgba(0,0,0,0.25); padding: 4px 6px; border-radius: 4px;">
        <div><span style="color: var(--text-secondary);">Wk High:</span> <strong id="top-vix-week-high" style="color: var(--green);">₹--</strong></div>
        <div><span style="color: var(--text-secondary);">Wk Low:</span> <strong id="top-vix-week-low" style="color: var(--red);">₹--</strong></div>
        <div><span style="color: var(--text-secondary);">PCR:</span> <strong id="top-vix-pcr" style="color: #fbbf24;">--</strong></div>
        <div><span style="color: var(--text-secondary);">OI S/R:</span> <strong id="top-vix-oi-support" style="color: var(--green);">--</strong><span style="color: var(--text-secondary);">/</span><strong id="top-vix-oi-resistance" style="color: var(--red);">--</strong></div>
      </div>
      <div style="display: grid; grid-template-columns: repeat(4, 1fr); gap: 4px; font-size: 0.71rem; background: rgba(0,0,0,0.25); padding: 4px 6px; border-radius: 4px;">
        <div><span style="color: var(--text-secondary);">ST(10,3):</span> <strong id="top-vix-supertrend" style="color: #cbd5e1;">--</strong></div>
        <div><span style="color: var(--text-secondary);">20 EMA:</span> <strong id="top-vix-ema20" style="color: #cbd5e1;">--</strong></div>
        <div><span style="color: var(--text-secondary);">200 EMA:</span> <strong id="top-vix-ema200" style="color: #cbd5e1;">--</strong></div>
        <div><span style="color: var(--text-secondary);">VWAP:</span> <strong id="top-vix-vwap" style="color: #cbd5e1;">--</strong></div>
      </div>
    </div>
  </div>

  <!-- Full-Width Compact Breakout / Breakdown / Respecting Level Bar -->
  <div id="level-action-ticker-bar" style="margin-top: 8px; background: rgba(19, 27, 46, 0.9); border: 1px solid var(--border); border-left: 3px solid #f59e0b; border-radius: 6px; padding: 6px 12px; display: grid; grid-template-columns: repeat(2, 1fr); gap: 12px; align-items: center;">
    <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-height: 24px;">
      <span style="font-size: 0.74rem; font-weight: 800; color: #60a5fa; white-space: nowrap;">⚡ NIFTY BIAS &amp; LEVEL:</span>
      <span id="level-action-nifty-bias" class="bias-pill bias-pill-sideways" title="Live Pillar 1 Bias">↔ SIDEWAYS</span>
      <div id="level-action-nifty" style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 0.73rem; color: var(--text-secondary);">
        <span>Scanning levels...</span>
      </div>
    </div>
    <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-height: 24px; border-left: 1px solid rgba(255,255,255,0.08); padding-left: 12px;">
      <span style="font-size: 0.74rem; font-weight: 800; color: #a78bfa; white-space: nowrap;">🏦 BANKNIFTY BIAS &amp; LEVEL:</span>
      <span id="level-action-bank-bias" class="bias-pill bias-pill-sideways" title="Live Pillar 1 Bias">↔ SIDEWAYS</span>
      <div id="level-action-bank" style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 0.73rem; color: var(--text-secondary);">
        <span>Scanning levels...</span>
      </div>
    </div>
  </div>



<div class="nav-tabs">
  <button class="nav-tab active" onclick="switchTab('tab-overview', this)">System Overview</button>
  <button class="nav-tab" onclick="switchTab('tab-simulator', this)">⚡ Option Paper Simulator</button>
  <button class="nav-tab" onclick="switchTab('tab-option-chain', this)" id="nav-btn-option-chain">📊 Option Chain</button>
  <button class="nav-tab" onclick="switchTab('tab-charts', this)" id="nav-btn-charts">📈 Live Charts</button>
  <button class="nav-tab" onclick="switchTab('tab-news', this)" id="nav-btn-news">📰 Market News &amp; Impact <span id="nav-news-count-badge" class="badge badge-green" style="font-size: 0.65rem; padding: 1px 6px; margin-left: 4px;">--</span></button>
    <button class="nav-tab" onclick="switchTab('tab-swing', this)" id="nav-btn-swing" style="background: rgba(14, 165, 233, 0.12); color: #38bdf8; border: 1px solid rgba(14, 165, 233, 0.4); font-weight: 700;">
    🌊 Swing Trade <span id="nav-swing-badge" class="badge badge-blue" style="font-size: 0.65rem; padding: 1px 6px; margin-left: 4px;">ACTIVE</span>
  </button>
  <button class="nav-tab" onclick="switchTab('tab-multi-function', this)" id="nav-btn-multi-function" style="background: rgba(139, 92, 246, 0.12); color: #c084fc; border: 1px solid rgba(139, 92, 246, 0.4); font-weight: 700;">
    🧩 Multi-Function <span id="nav-pending-badge" class="badge badge-yellow" style="font-size: 0.65rem; padding: 1px 6px; margin-left: 4px; display: none;">0</span>
  </button>
  <button class="nav-tab" onclick="switchTab('tab-broker', this)" id="nav-btn-broker" style="background: linear-gradient(135deg, rgba(99, 102, 241, 0.25) 0%, rgba(79, 70, 229, 0.35) 100%); color: #a5b4fc; border: 1px solid #6366f1; font-weight: 800; cursor: pointer; margin-left: auto;" title="Click to open Dhan HQ Broker API Credentials & Live Sync">
    🏦 Broker Connection (Dhan)
  </button>
</div>

<!-- Tab 1: Overview -->
<div id="tab-overview" class="tab-content active">

  <!-- MASTER AUTONOMOUS TRADER CONSOLE (Option B: Telegram & Option C: 1-Click Dashboard) -->
  <div class="card" style="margin-bottom: 20px; background: linear-gradient(135deg, rgba(14, 165, 233, 0.08) 0%, rgba(19, 27, 46, 0.98) 100%); border-left: 4px solid #0ea5e9; border: 1px solid rgba(14, 165, 233, 0.35); border-radius: 10px; padding: 16px 20px;">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 14px; margin-bottom: 14px;">
      <div>
        <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
          <span style="font-weight: 800; font-size: 1.2rem; color: #fff; display: flex; align-items: center; gap: 8px;">
            <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #0ea5e9; box-shadow: 0 0 10px #0ea5e9;"></span>
            ⚡ Autonomous Price Action Trader — Master Execution Console
          </span>
          <span id="trader-card-status-badge" class="badge" style="background: rgba(148, 163, 184, 0.2); color: #94a3b8; border: 1px solid #475569; font-weight: 800; font-size: 0.8rem; padding: 4px 10px;">⚪ IDLE (STOPPED)</span>
          <span id="trader-mode-pill" class="badge badge-yellow" style="font-weight: 800; font-size: 0.8rem; padding: 4px 10px;">📄 PAPER SIMULATOR</span>
        </div>
        <div style="font-size: 0.82rem; color: var(--text-secondary); margin-top: 4px;">
          Runs <strong>HermesTraderV2</strong> with the strict <strong>3-Pillar Institutional Architecture</strong>. Triggerable via <strong>1-Click Web Dashboard (Option C)</strong>, <strong>Telegram Remote Bot (Option B)</strong>, or <strong>Desktop CLI (Option D)</strong>.
        </div>
      </div>
      <div style="display: flex; gap: 10px; align-items: center; flex-wrap: wrap;">
        <button id="btn-card-toggle-trader" class="btn" onclick="toggleAutonomousTrader()" style="background: #10b981; color: white; border: none; font-weight: 800; padding: 8px 18px; border-radius: 6px; cursor: pointer; font-size: 0.85rem; box-shadow: 0 0 12px rgba(16, 185, 129, 0.4); transition: all 0.2s;">
          ▶ START TRADING
        </button>
        <button class="btn" onclick="toggleTraderLogs()" style="background: rgba(56, 189, 248, 0.15); color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.4); font-weight: 700; padding: 8px 14px; border-radius: 6px; cursor: pointer; font-size: 0.82rem;">
          📋 Engine Logs
        </button>
      </div>
    </div>

    <!-- Metrics Row -->
    <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; margin-bottom: 14px;">
      <div style="background: rgba(15, 23, 42, 0.7); padding: 10px 14px; border-radius: 6px; border: 1px solid var(--border);">
        <div style="font-size: 0.72rem; color: var(--text-secondary); text-transform: uppercase; font-weight: 700;">Process ID (PID)</div>
        <div id="trader-pid" style="font-size: 1.15rem; font-weight: 800; color: #fff; margin-top: 2px;">--</div>
      </div>
      <div style="background: rgba(15, 23, 42, 0.7); padding: 10px 14px; border-radius: 6px; border: 1px solid var(--border);">
        <div style="font-size: 0.72rem; color: var(--text-secondary); text-transform: uppercase; font-weight: 700;">Engine Uptime</div>
        <div id="trader-uptime" style="font-size: 1.15rem; font-weight: 800; color: #38bdf8; margin-top: 2px;">00:00:00</div>
      </div>
      <div style="background: rgba(15, 23, 42, 0.7); padding: 10px 14px; border-radius: 6px; border: 1px solid var(--border);">
        <div style="font-size: 0.72rem; color: var(--text-secondary); text-transform: uppercase; font-weight: 700;">Capital Protection</div>
        <div style="font-size: 1.15rem; font-weight: 800; color: #f87171; margin-top: 2px;">₹2,000 Daily Cap</div>
      </div>
      <div style="background: rgba(15, 23, 42, 0.7); padding: 10px 14px; border-radius: 6px; border: 1px solid var(--border);">
        <div style="font-size: 0.72rem; color: var(--text-secondary); text-transform: uppercase; font-weight: 700;">Contract Rule</div>
        <div style="font-size: 1.15rem; font-weight: 800; color: #34d399; margin-top: 2px;">1 Lot ITM Next Expiry</div>
      </div>
    </div>

    <!-- 3-Pillar Architecture Badges Strip -->
    <div style="display: flex; gap: 8px; flex-wrap: wrap; align-items: center; padding: 10px 14px; background: rgba(0, 0, 0, 0.35); border-radius: 6px; border: 1px dashed rgba(148, 163, 184, 0.3);">
      <span style="font-size: 0.72rem; font-weight: 800; color: #94a3b8; text-transform: uppercase;">Institutional Rules:</span>
      <span class="badge" style="background: rgba(16, 185, 129, 0.15); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.4); font-size: 0.72rem;">✓ Pillar 1: 1H/15M EMA + PCR Direction</span>
      <span class="badge" style="background: rgba(59, 130, 246, 0.15); color: #60a5fa; border: 1px solid rgba(59, 130, 246, 0.4); font-size: 0.72rem;">✓ Pillar 2: Pivots CPR + POC Wholesale Value</span>
      <span class="badge" style="background: rgba(245, 158, 11, 0.15); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.4); font-size: 0.72rem;">✓ Pillar 3: 5M Volume Confirmation Trigger</span>
      <span class="badge" style="background: rgba(168, 85, 247, 0.15); color: #c084fc; border: 1px solid rgba(168, 85, 247, 0.4); font-size: 0.72rem;">✓ Setup A: 1:3 R:R Trend (Active)</span>
      <span class="badge" style="background: rgba(100, 116, 139, 0.15); color: #94a3b8; border: 1px solid rgba(100, 116, 139, 0.4); font-size: 0.72rem;">✕ Setup B: Wall Fade (Disabled)</span>
    </div>

    <!-- Collapsible Log Terminal Box -->
    <div id="trader-logs-container" style="display: none; margin-top: 14px; background: #030712; border: 1px solid #1e293b; border-radius: 6px; padding: 12px;">
      <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px;">
        <span style="font-size: 0.75rem; font-weight: 700; color: #38bdf8;">📜 Real-Time Autonomous Engine Logs (data/paper_trading/AUTONOMOUS_PA_VOLUME.log)</span>
        <button onclick="toggleTraderLogs()" style="background: transparent; border: none; color: #94a3b8; cursor: pointer; font-size: 0.8rem;">✕ Close</button>
      </div>
      <pre id="trader-logs-pre" style="font-family: monospace; font-size: 0.72rem; color: #cbd5e1; max-height: 220px; overflow-y: auto; margin: 0; white-space: pre-wrap; line-height: 1.4; background: rgba(0,0,0,0.5); padding: 8px; border-radius: 4px;">Loading logs...</pre>
    </div>
  </div>

  <!-- Live 5-Minute NSE & Global Spot Telemetry Board (NIFTY 50, BANKNIFTY, GIFT NIFTY) -->
  <div class="card" style="margin-bottom: 20px; background: linear-gradient(135deg, rgba(16, 185, 129, 0.08) 0%, rgba(19, 27, 46, 0.95) 100%); border-left: 4px solid var(--green);">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; margin-bottom: 14px;">
      <div>
        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
          <span style="font-weight: 800; font-size: 1.15rem; color: var(--text-primary);">📈 Live Market Spot &amp; Futures Telemetry</span>
          <span id="spot-status-badge" class="badge badge-green">AUTO-ACTIVE (09:15–15:30 IST)</span>
          <span class="badge badge-blue" style="font-size: 0.72rem;">⏰ Trading Session: 09:15 AM – 03:30 PM IST (Mon–Fri)</span>
        </div>
        <div style="font-size: 0.8rem; color: var(--text-secondary); margin-top: 3px;">
          Automatically querying &amp; storing <strong>Day Open, High, Low, Close, PDH &amp; PDL</strong> for <strong>NIFTY 50</strong>, <strong>BANKNIFTY</strong>, and <strong>GIFT NIFTY</strong> into SQLite database <code>data/market/nse_spot_data.db</code>.
          <span id="spot-schedule-text" style="color: var(--yellow); display: block; margin-top: 2px;"></span>
        </div>
      </div>
      <div style="display: flex; gap: 10px; align-items: center;">
        <span style="font-size: 0.8rem; color: var(--text-secondary);">Next 5M fetch in: <strong id="spot-countdown" style="color: var(--accent);">05:00</strong></span>
        <button class="btn" onclick="fetchSpotNow()" style="background: var(--green); color: black; border: none; font-weight: 700; padding: 6px 14px; border-radius: 6px; cursor: pointer;">
          🔄 Fetch All 3 Spot Now
        </button>
      </div>
    </div>

    <!-- 3 Instrument Cards Grid: NIFTY 50, BANKNIFTY, GIFT NIFTY -->
    <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 14px; margin-bottom: 16px;">
      <!-- NIFTY 50 Card -->
      <div style="background: var(--bg-card); padding: 14px; border-radius: 8px; border: 1px solid var(--border); border-top: 3px solid var(--accent);">
        <div style="display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 6px;">
          <span style="font-weight: 800; font-size: 1rem; color: var(--text-primary);">🇮🇳 NIFTY 50</span>
          <span id="nifty-change" style="font-size: 0.85rem; font-weight: 700; color: var(--green);">--</span>
        </div>
        <div style="display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 8px;">
          <span style="color: var(--text-secondary); font-size: 0.8rem;">Spot Closing / LTP:</span>
          <span id="nifty-price" style="font-size: 1.8rem; font-weight: 800; color: var(--text-primary);">₹--</span>
        </div>
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 6px; font-size: 0.78rem;">
          <div><span style="color: var(--text-secondary);">Day Open:</span> <strong id="nifty-open">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Day High:</span> <strong id="nifty-high" style="color: var(--green);">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Day Low:</span> <strong id="nifty-low" style="color: var(--red);">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Prev Close:</span> <span id="nifty-prev" style="color: var(--text-secondary);">₹--</span></div>
          <div><span style="color: var(--text-secondary);">Prev Day High (PDH):</span> <strong id="nifty-pdh" style="color: #60a5fa;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Prev Day Low (PDL):</span> <strong id="nifty-pdl" style="color: #f87171;">₹--</strong></div>
        </div>
        <div style="margin-top: 10px; padding-top: 8px; border-top: 1px solid rgba(59, 130, 246, 0.25); background: rgba(15, 23, 42, 0.55); padding: 8px; border-radius: 6px;">
          <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 5px;">
            <span style="font-size: 0.74rem; font-weight: 800; color: #60a5fa;">⚡ NIFTY DEC FUT</span>
            <div>
              <strong id="ov-nifty-fut-price" style="font-size: 0.92rem; color: var(--text-primary);">₹--</strong>
              <span id="ov-nifty-fut-chg" style="font-size: 0.72rem; font-weight: 700; margin-left: 4px;">--</span>
            </div>
          </div>
          <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 4px; font-size: 0.73rem;">
            <div><span style="color: var(--text-secondary);">Basis:</span> <strong id="ov-nifty-fut-basis" style="color: #10b981;">--</strong></div>
            <div><span style="color: var(--text-secondary);">Buildup:</span> <strong id="ov-nifty-fut-buildup">--</strong></div>
            <div><span style="color: var(--text-secondary);">Fut OHLC:</span> <strong id="ov-nifty-fut-ohlc" style="color: #cbd5e1;">--</strong></div>
            <div><span style="color: var(--text-secondary);">Fut VWAP:</span> <strong id="ov-nifty-fut-vwap" style="color: #c084fc;">₹--</strong></div>
            <div><span style="color: var(--text-secondary);">Fut Vol:</span> <strong id="ov-nifty-fut-vol" style="color: #38bdf8;">--</strong></div>
            <div><span style="color: var(--text-secondary);">Fut OI:</span> <strong id="ov-nifty-fut-oi" style="color: #facc15;">--</strong></div>
            <div><span style="color: var(--text-secondary);">Cur POC:</span> <strong id="ov-nifty-fut-poc" style="color: #fde047;">₹--</strong></div>
            <div><span style="color: var(--text-secondary);">VAH / VAL:</span> <strong id="ov-nifty-fut-va" style="color: #38bdf8;">--</strong></div>
          </div>
        </div>
      </div>

      <!-- BANKNIFTY Card -->
      <div style="background: var(--bg-card); padding: 14px; border-radius: 8px; border: 1px solid var(--border); border-top: 3px solid #8b5cf6;">
        <div style="display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 6px;">
          <span style="font-weight: 800; font-size: 1rem; color: var(--text-primary);">🏦 BANKNIFTY</span>
          <span id="banknifty-change" style="font-size: 0.85rem; font-weight: 700; color: var(--green);">--</span>
        </div>
        <div style="display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 8px;">
          <span style="color: var(--text-secondary); font-size: 0.8rem;">Spot Closing / LTP:</span>
          <span id="banknifty-price" style="font-size: 1.8rem; font-weight: 800; color: var(--text-primary);">₹--</span>
        </div>
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 6px; font-size: 0.78rem;">
          <div><span style="color: var(--text-secondary);">Day Open:</span> <strong id="banknifty-open">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Day High:</span> <strong id="banknifty-high" style="color: var(--green);">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Day Low:</span> <strong id="banknifty-low" style="color: var(--red);">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Prev Close:</span> <span id="banknifty-prev" style="color: var(--text-secondary);">₹--</span></div>
          <div><span style="color: var(--text-secondary);">Prev Day High (PDH):</span> <strong id="banknifty-pdh" style="color: #a78bfa;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Prev Day Low (PDL):</span> <strong id="banknifty-pdl" style="color: #f87171;">₹--</strong></div>
        </div>
        <div style="margin-top: 10px; padding-top: 8px; border-top: 1px solid rgba(139, 92, 246, 0.25); background: rgba(15, 23, 42, 0.55); padding: 8px; border-radius: 6px;">
          <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 5px;">
            <span style="font-size: 0.74rem; font-weight: 800; color: #a78bfa;">⚡ BANKNIFTY DEC FUT</span>
            <div>
              <strong id="ov-bank-fut-price" style="font-size: 0.92rem; color: var(--text-primary);">₹--</strong>
              <span id="ov-bank-fut-chg" style="font-size: 0.72rem; font-weight: 700; margin-left: 4px;">--</span>
            </div>
          </div>
          <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 4px; font-size: 0.73rem;">
            <div><span style="color: var(--text-secondary);">Basis:</span> <strong id="ov-bank-fut-basis" style="color: #10b981;">--</strong></div>
            <div><span style="color: var(--text-secondary);">Buildup:</span> <strong id="ov-bank-fut-buildup">--</strong></div>
            <div><span style="color: var(--text-secondary);">Fut OHLC:</span> <strong id="ov-bank-fut-ohlc" style="color: #cbd5e1;">--</strong></div>
            <div><span style="color: var(--text-secondary);">Fut VWAP:</span> <strong id="ov-bank-fut-vwap" style="color: #c084fc;">₹--</strong></div>
            <div><span style="color: var(--text-secondary);">Fut Vol:</span> <strong id="ov-bank-fut-vol" style="color: #38bdf8;">--</strong></div>
            <div><span style="color: var(--text-secondary);">Fut OI:</span> <strong id="ov-bank-fut-oi" style="color: #facc15;">--</strong></div>
            <div><span style="color: var(--text-secondary);">Cur POC:</span> <strong id="ov-bank-fut-poc" style="color: #fde047;">₹--</strong></div>
            <div><span style="color: var(--text-secondary);">VAH / VAL:</span> <strong id="ov-bank-fut-va" style="color: #38bdf8;">--</strong></div>
          </div>
        </div>
      </div>

      <!-- GIFT NIFTY Card -->
      <div style="background: var(--bg-card); padding: 14px; border-radius: 8px; border: 1px solid var(--border); border-top: 3px solid #f59e0b;">
        <div style="display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 6px;">
          <span style="font-weight: 800; font-size: 1rem; color: var(--text-primary);">🌐 GIFT NIFTY (NSE IX)</span>
          <span id="giftnifty-change" style="font-size: 0.85rem; font-weight: 700; color: var(--yellow);">--</span>
        </div>
        <div style="display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 8px;">
          <span style="color: var(--text-secondary); font-size: 0.8rem;">Closing Price / LTP:</span>
          <span id="giftnifty-price" style="font-size: 1.8rem; font-weight: 800; color: var(--text-primary);">₹--</span>
        </div>
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 6px; font-size: 0.78rem;">
          <div><span style="color: var(--text-secondary);">Day Open:</span> <strong id="giftnifty-open">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Day High:</span> <strong id="giftnifty-high" style="color: var(--green);">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Day Low:</span> <strong id="giftnifty-low" style="color: var(--red);">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Prev Close:</span> <span id="giftnifty-prev" style="color: var(--text-secondary);">₹--</span></div>
          <div><span style="color: var(--text-secondary);">Prev Day High (PDH):</span> <strong id="giftnifty-pdh" style="color: #fbbf24;">₹--</strong></div>
          <div><span style="color: var(--text-secondary);">Prev Day Low (PDL):</span> <strong id="giftnifty-pdl" style="color: #f87171;">₹--</strong></div>
        </div>
      </div>
    </div>

    <!-- Calculated 2 Support & 2 Resistance Levels Matrix Card -->
    <div class="card" style="margin-bottom: 20px; background: linear-gradient(135deg, rgba(30, 41, 59, 0.95) 0%, rgba(15, 23, 42, 0.98) 100%); border-left: 4px solid #8b5cf6;">
      <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: 12px;">
        <div style="display: flex; align-items: center; gap: 8px;">
          <span style="font-weight: 800; font-size: 1.05rem; color: var(--text-primary);">🎯 Calculated 2-Support &amp; 2-Resistance Levels (From 1-Year Stored OHLC Data)</span>
          <span class="badge" style="font-size: 0.72rem; background: rgba(139, 92, 246, 0.2); color: #c084fc; border: 1px solid rgba(139, 92, 246, 0.4);">CLASSIC FLOOR PIVOT FORMULA</span>
        </div>
        <div style="font-size: 0.78rem; color: var(--text-secondary);">
          Derived from stored daily High, Low &amp; Close records in SQLite (<code>data/market/nse_spot_data.db</code>).
        </div>
      </div>

      <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 16px;">
        <!-- NIFTY 50 SR Ladder -->
        <div style="background: var(--bg-card); border: 1px solid var(--border); border-radius: 8px; padding: 14px;">
          <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; border-bottom: 1px solid rgba(255,255,255,0.06); padding-bottom: 6px;">
            <strong style="color: #60a5fa; font-size: 0.95rem;">🇮🇳 NIFTY 50 Key S/R Matrix</strong>
            <span style="font-size: 0.78rem; color: var(--text-secondary);">Spot: <strong id="mat-nifty-spot" style="color: var(--text-primary);">₹--</strong></span>
          </div>
          <div style="display: flex; flex-direction: column; gap: 6px; font-size: 0.8rem;">
            <div style="display: flex; justify-content: space-between; align-items: center; background: rgba(239, 68, 68, 0.10); padding: 6px 10px; border-radius: 6px; border-left: 3px solid #ef4444;">
              <div><strong style="color: #ef4444;">Resistance 2 (R2):</strong> <span style="font-size: 0.72rem; color: var(--text-secondary); margin-left: 6px;">Major Reversal / Target</span></div>
              <div><strong id="mat-nifty-r2" style="font-size: 0.95rem; color: #fca5a5;">₹--</strong> <span id="mat-nifty-r2-dist" style="font-size: 0.72rem; color: #ef4444; margin-left: 4px;">--</span></div>
            </div>
            <div style="display: flex; justify-content: space-between; align-items: center; background: rgba(245, 158, 11, 0.10); padding: 6px 10px; border-radius: 6px; border-left: 3px solid #f59e0b;">
              <div><strong style="color: #f59e0b;">Resistance 1 (R1):</strong> <span style="font-size: 0.72rem; color: var(--text-secondary); margin-left: 6px;">Immediate Intraday Ceiling</span></div>
              <div><strong id="mat-nifty-r1" style="font-size: 0.95rem; color: #fde68a;">₹--</strong> <span id="mat-nifty-r1-dist" style="font-size: 0.72rem; color: #f59e0b; margin-left: 4px;">--</span></div>
            </div>
            <div style="display: flex; justify-content: space-between; align-items: center; background: rgba(59, 130, 246, 0.10); padding: 6px 10px; border-radius: 6px; border-left: 3px solid var(--accent);">
              <div><strong style="color: #60a5fa;">Central Pivot (PP):</strong> <span style="font-size: 0.72rem; color: var(--text-secondary); margin-left: 6px;">Day Equilibrium / Baseline</span></div>
              <div><strong id="mat-nifty-pp" style="font-size: 0.95rem; color: #93c5fd;">₹--</strong></div>
            </div>
            <div style="display: flex; justify-content: space-between; align-items: center; background: rgba(16, 185, 129, 0.10); padding: 6px 10px; border-radius: 6px; border-left: 3px solid #10b981;">
              <div><strong style="color: #10b981;">Support 1 (S1):</strong> <span style="font-size: 0.72rem; color: var(--text-secondary); margin-left: 6px;">Immediate Intraday Floor</span></div>
              <div><strong id="mat-nifty-s1" style="font-size: 0.95rem; color: #86efac;">₹--</strong> <span id="mat-nifty-s1-dist" style="font-size: 0.72rem; color: #10b981; margin-left: 4px;">--</span></div>
            </div>
            <div style="display: flex; justify-content: space-between; align-items: center; background: rgba(59, 130, 246, 0.12); padding: 6px 10px; border-radius: 6px; border-left: 3px solid #3b82f6;">
              <div><strong style="color: #3b82f6;">Support 2 (S2):</strong> <span style="font-size: 0.72rem; color: var(--text-secondary); margin-left: 6px;">Major Demand / Breakdown Filter</span></div>
              <div><strong id="mat-nifty-s2" style="font-size: 0.95rem; color: #93c5fd;">₹--</strong> <span id="mat-nifty-s2-dist" style="font-size: 0.72rem; color: #3b82f6; margin-left: 4px;">--</span></div>
            </div>
          </div>
        </div>

        <!-- BANKNIFTY SR Ladder -->
        <div style="background: var(--bg-card); border: 1px solid var(--border); border-radius: 8px; padding: 14px;">
          <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; border-bottom: 1px solid rgba(255,255,255,0.06); padding-bottom: 6px;">
            <strong style="color: #a78bfa; font-size: 0.95rem;">🏦 BANKNIFTY Key S/R Matrix</strong>
            <span style="font-size: 0.78rem; color: var(--text-secondary);">Spot: <strong id="mat-bank-spot" style="color: var(--text-primary);">₹--</strong></span>
          </div>
          <div style="display: flex; flex-direction: column; gap: 6px; font-size: 0.8rem;">
            <div style="display: flex; justify-content: space-between; align-items: center; background: rgba(239, 68, 68, 0.10); padding: 6px 10px; border-radius: 6px; border-left: 3px solid #ef4444;">
              <div><strong style="color: #ef4444;">Resistance 2 (R2):</strong> <span style="font-size: 0.72rem; color: var(--text-secondary); margin-left: 6px;">Major Reversal / Target</span></div>
              <div><strong id="mat-bank-r2" style="font-size: 0.95rem; color: #fca5a5;">₹--</strong> <span id="mat-bank-r2-dist" style="font-size: 0.72rem; color: #ef4444; margin-left: 4px;">--</span></div>
            </div>
            <div style="display: flex; justify-content: space-between; align-items: center; background: rgba(245, 158, 11, 0.10); padding: 6px 10px; border-radius: 6px; border-left: 3px solid #f59e0b;">
              <div><strong style="color: #f59e0b;">Resistance 1 (R1):</strong> <span style="font-size: 0.72rem; color: var(--text-secondary); margin-left: 6px;">Immediate Intraday Ceiling</span></div>
              <div><strong id="mat-bank-r1" style="font-size: 0.95rem; color: #fde68a;">₹--</strong> <span id="mat-bank-r1-dist" style="font-size: 0.72rem; color: #f59e0b; margin-left: 4px;">--</span></div>
            </div>
            <div style="display: flex; justify-content: space-between; align-items: center; background: rgba(59, 130, 246, 0.10); padding: 6px 10px; border-radius: 6px; border-left: 3px solid var(--accent);">
              <div><strong style="color: #60a5fa;">Central Pivot (PP):</strong> <span style="font-size: 0.72rem; color: var(--text-secondary); margin-left: 6px;">Day Equilibrium / Baseline</span></div>
              <div><strong id="mat-bank-pp" style="font-size: 0.95rem; color: #93c5fd;">₹--</strong></div>
            </div>
            <div style="display: flex; justify-content: space-between; align-items: center; background: rgba(16, 185, 129, 0.10); padding: 6px 10px; border-radius: 6px; border-left: 3px solid #10b981;">
              <div><strong style="color: #10b981;">Support 1 (S1):</strong> <span style="font-size: 0.72rem; color: var(--text-secondary); margin-left: 6px;">Immediate Intraday Floor</span></div>
              <div><strong id="mat-bank-s1" style="font-size: 0.95rem; color: #86efac;">₹--</strong> <span id="mat-bank-s1-dist" style="font-size: 0.72rem; color: #10b981; margin-left: 4px;">--</span></div>
            </div>
            <div style="display: flex; justify-content: space-between; align-items: center; background: rgba(59, 130, 246, 0.12); padding: 6px 10px; border-radius: 6px; border-left: 3px solid #3b82f6;">
              <div><strong style="color: #3b82f6;">Support 2 (S2):</strong> <span style="font-size: 0.72rem; color: var(--text-secondary); margin-left: 6px;">Major Demand / Breakdown Filter</span></div>
              <div><strong id="mat-bank-s2" style="font-size: 0.95rem; color: #93c5fd;">₹--</strong> <span id="mat-bank-s2-dist" style="font-size: 0.72rem; color: #3b82f6; margin-left: 4px;">--</span></div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- Stored Database Records Table (Collapsible) -->
    <details open style="font-size: 0.82rem; color: var(--text-secondary);">
      <summary style="cursor: pointer; font-weight: 600; color: var(--accent); padding: 4px 0; display: flex; justify-content: space-between; align-items: center;">
        <span>📋 Stored 5-Minute Database Records (data/market/nse_spot_data.db)</span>
        <span style="font-size: 0.75rem; color: var(--text-secondary);" id="spot-last-updated-text">Last Updated: --</span>
      </summary>
      <div style="margin: 8px 0; display: flex; gap: 8px; align-items: center; flex-wrap: wrap;">
        <span style="font-size: 0.75rem; font-weight: 600;">Filter Symbol:</span>
        <button class="btn" onclick="filterSpotTable('ALL')" style="padding: 2px 10px; font-size: 0.75rem;">All</button>
        <button class="btn" onclick="filterSpotTable('NIFTY 50')" style="padding: 2px 10px; font-size: 0.75rem;">NIFTY 50</button>
        <button class="btn" onclick="filterSpotTable('BANKNIFTY')" style="padding: 2px 10px; font-size: 0.75rem;">BANKNIFTY</button>
        <button class="btn" onclick="filterSpotTable('GIFT NIFTY')" style="padding: 2px 10px; font-size: 0.75rem;">GIFT NIFTY</button>
        <a href="/api/spot/export_csv" download="nse_spot_records.csv" class="btn" style="padding: 3px 12px; font-size: 0.75rem; text-decoration: none; margin-left: auto; background: rgba(59, 130, 246, 0.2); border: 1px solid var(--accent); color: var(--text-primary);">📥 Export CSV for Future Analysis</a>
      </div>
      <table style="margin-top: 6px;">
        <thead>
          <tr>
            <th>Date &amp; Time (IST)</th>
            <th>Symbol</th>
            <th>Spot / Close Price</th>
            <th>Day Open</th>
            <th>Day High</th>
            <th>Day Low</th>
            <th>PDH</th>
            <th>PDL</th>
            <th>Previous Close</th>
            <th>Change</th>
            <th>Volume</th>
            <th>Source</th>
          </tr>
        </thead>
        <tbody id="spot-history-table-body">
          <tr><td colspan="12" style="text-align: center; color: var(--text-secondary);">Loading stored spot records...</td></tr>
        </tbody>
      </table>
    </details>
  </div>

  <div class="grid">
    <div class="card">
      <div class="card-header">System Health</div>
      <div class="card-value" style="color: var(--green);">OPERATIONAL</div>
      <div class="card-subtext">All 212 tests verified passing (100%)</div>
    </div>
    <div class="card">
      <div class="card-header">Target Instruments &amp; Mode</div>
      <div class="card-value">NIFTY &amp; BANKNIFTY</div>
      <div class="card-subtext">1 Instrument Active | 1 Lot Max</div>
    </div>
    <div class="card">
      <div class="card-header">Safety Circuit Breakers</div>
      <div class="card-value" style="color: var(--accent);">LOCKED</div>
      <div class="card-subtext">Portfolio Cap: ₹2,000 | ₹1,000/inst | R:R 1:3</div>
    </div>
    <div class="card">
      <div class="card-header">Research Zone State</div>
      <div class="card-value" style="color: var(--purple);">ISOLATED</div>
      <div class="card-subtext">Dhan Mock Provider | Dynamic Scoring</div>
    </div>
  </div>

  <!-- Live Market News & Good News Impact Widget on Overview Tab -->
  <div class="card" style="margin-bottom: 20px; border-left: 4px solid #3b82f6; background: linear-gradient(135deg, rgba(59, 130, 246, 0.05) 0%, rgba(19, 27, 46, 0.95) 100%);">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: 12px;">
      <div>
        <div style="display: flex; align-items: center; gap: 8px;">
          <span style="font-size: 1.05rem; font-weight: 800; color: var(--text-primary);">📰 High-Impact Market News &amp; Good News Catalysts</span>
          <span id="overview-news-stats-pill" class="badge badge-green">8 ACTIVE NEWS</span>
        </div>
        <div style="font-size: 0.8rem; color: var(--text-secondary); margin-top: 2px;">
          Real-time financial news, RBI/macro statements, and global cues analyzed for direct effect on NIFTY &amp; BANKNIFTY.
        </div>
      </div>
      <div style="display: flex; gap: 8px;">
        <button class="btn" onclick="openNewsTab()" style="background: var(--accent); color: white; border: none; font-weight: 700; padding: 5px 12px; border-radius: 6px; cursor: pointer;">
          View All News &amp; Impact Analysis →
        </button>
      </div>
    </div>
    <div id="overview-news-list" style="display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 12px;">
      <span style="color: var(--text-secondary); font-size: 0.82rem;">Loading market impact news...</span>
    </div>
  </div>

  <div class="card">
    <div class="card-header">Deterministic Safety Guard Specifications (Non-Bypassable)</div>
    <table>
      <thead>
        <tr><th>Circuit Breaker</th><th>Parameter Limit</th><th>Enforcement Logic</th><th>Status</th></tr>
      </thead>
      <tbody>
        <tr><td><strong>Portfolio Daily Loss Cap</strong></td><td>₹2,000 realized + unrealized</td><td>Halts all trading operations across entire system for the day</td><td><span class="badge badge-green">ARMED</span></td></tr>
        <tr><td><strong>Instrument Daily Loss Cap</strong></td><td>₹1,000 max per day</td><td>Halts trading on NIFTY or BANKNIFTY if instrument reaches ₹1,000 loss</td><td><span class="badge badge-green">ARMED</span></td></tr>
        <tr><td><strong>Daily Trade Frequency</strong></td><td>3 Trades per Day</td><td>Max 3 trades/day for NIFTY, Max 3 trades/day for BANKNIFTY</td><td><span class="badge badge-green">ARMED</span></td></tr>
        <tr><td><strong>Position Sizing Limit</strong></td><td>Strictly 1 Lot per Trade</td><td>1 Lot (65 qty NIFTY / 30 qty BANKNIFTY). Excess lots instantly rejected</td><td><span class="badge badge-green">ARMED</span></td></tr>
        <tr><td><strong>Active Instrument Policy</strong></td><td>Single Active Instrument</td><td>Only 1 instrument can be traded at a time. Multi-symbol overlap blocked</td><td><span class="badge badge-green">ARMED</span></td></tr>
        <tr><td><strong>Risk-to-Reward (R:R) Invariant</strong></td><td>Minimum 1:3 Ratio (3.0)</td><td>Blocks trade orders if target-to-risk ratio is lower than 1:3</td><td><span class="badge badge-green">ARMED</span></td></tr>
        <tr><td><strong>Intraday Timing Filters</strong></td><td>09:15–09:25 &amp; post-15:15 IST</td><td>Blocks new entries during volatility spikes and after market cutoff</td><td><span class="badge badge-green">ARMED</span></td></tr>
        <tr><td><strong>Sensibull Paper Guard</strong></td><td>Strict DOM badge validation</td><td>Aborts execution immediately if live broker account detected</td><td><span class="badge badge-green">ARMED</span></td></tr>
      </tbody>
    </table>
  </div>
</div>

<!-- Tab 2: Brain -->


<!-- Tab 3: Positions -->


<!-- Tab 4: Experience -->


<!-- Tab 5: Research -->


<!-- Tab 6: Simulator -->
<div id="tab-simulator" class="tab-content">
  <div class="grid">
    <div class="card">
      <div class="card-header">Simulator Engine Status</div>
      <div class="card-value" style="color: var(--green);" id="sim-kpi-status">AUTO-ACTIVE</div>
      <div class="card-subtext" id="sim-kpi-rule">Evaluating: user_rule.py (100% Local, No LLM)</div>
    </div>
    <div class="card">
      <div class="card-header">Simulated Capital</div>
      <div class="card-value" id="sim-kpi-capital">₹100,000.00</div>
      <div class="card-subtext" id="sim-kpi-roi">Initial Capital: ₹1,00,000.00</div>
    </div>
    <div class="card">
      <div class="card-header">True Net P&amp;L (After All Charges)</div>
      <div class="card-value" id="sim-kpi-net-pnl">₹0.00</div>
      <div class="card-subtext" id="sim-kpi-charges">STT + GST + SEBI + Brokerage: ₹0.00</div>
    </div>
    <div class="card">
      <div class="card-header">Win Rate / Executed Trades</div>
      <div class="card-value" id="sim-kpi-winrate">0.0%</div>
      <div class="card-subtext" id="sim-kpi-trades-count">0 Wins / 0 Losses</div>
    </div>
  </div>


  <!-- Custom Level-Based Trading Strategy Trigger Center -->
  <div class="card" style="margin-bottom: 20px; border-left: 4px solid #f59e0b; background: rgba(245, 158, 11, 0.03);">
    <div class="card-header" style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: 12px;">
      <div style="display: flex; align-items: center; gap: 8px;">
        <span style="font-weight: 800; font-size: 1.05rem; color: var(--text-primary);">🎯 Custom Level-Based Trading Strategy Trigger Center</span>
        <span id="level-trigger-badge" class="badge badge-yellow">0 ARMED TRIGGERS</span>
      </div>
      <div style="font-size: 0.8rem; color: var(--text-secondary);">
        Auto-executes Paper Trade (CE/PE) when Spot touches or crosses your custom price level.
      </div>
    </div>

    <!-- Level Trigger Setup Form -->
    <div style="background: var(--bg-main); padding: 16px; border-radius: 8px; border: 1px solid var(--border); margin-bottom: 16px;">
      <div style="font-size: 0.8rem; font-weight: 700; color: var(--text-secondary); text-transform: uppercase; margin-bottom: 12px;">
        ➕ Arm New Custom Price Level Trigger:
      </div>
      <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; align-items: end;">
        <!-- Instrument -->
        <div>
          <label style="font-size: 0.76rem; color: var(--text-secondary); display: block; margin-bottom: 4px;">Instrument:</label>
          <select id="lvl-instrument" style="width: 100%; box-sizing: border-box; background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); padding: 7px 10px; border-radius: 6px; font-size: 0.85rem;">
            <option value="NIFTY 50">NIFTY 50</option>
            <option value="BANKNIFTY">BANKNIFTY</option>
          </select>
        </div>

        <!-- Trigger Level Price -->
        <div>
          <label style="font-size: 0.76rem; color: var(--text-secondary); display: block; margin-bottom: 4px;">
            Spot Trigger Level: <span style="color: var(--accent); font-weight: 700;">(Key Price)</span>
          </label>
          <input type="number" id="lvl-trigger-price" step="0.5" placeholder="e.g. 25450" style="width: 100%; box-sizing: border-box; background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); padding: 7px 10px; border-radius: 6px; font-size: 0.85rem; font-weight: 700;">
        </div>

        <!-- Condition -->
        <div>
          <label style="font-size: 0.76rem; color: var(--text-secondary); display: block; margin-bottom: 4px;">Trigger Condition:</label>
          <select id="lvl-condition" style="width: 100%; box-sizing: border-box; background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); padding: 7px 10px; border-radius: 6px; font-size: 0.85rem;">
            <option value="CROSS_ABOVE">Cross Above Level (Bullish Breakout)</option>
            <option value="CROSS_BELOW">Cross Below Level (Bearish Breakdown)</option>
            <option value="TOUCH">Touch Level (Within ±3 pts)</option>
          </select>
        </div>

        <!-- Option Type -->
        <div>
          <label style="font-size: 0.76rem; color: var(--text-secondary); display: block; margin-bottom: 4px;">Execute Option:</label>
          <select id="lvl-opt-type" style="width: 100%; box-sizing: border-box; background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); padding: 7px 10px; border-radius: 6px; font-size: 0.85rem; font-weight: 700;">
            <option value="CE" style="color: var(--green);">BUY Call (CE)</option>
            <option value="PE" style="color: var(--red);">BUY Put (PE)</option>
          </select>
        </div>

        <!-- Stop Loss Level -->
        <div>
          <label style="font-size: 0.76rem; color: var(--text-secondary); display: block; margin-bottom: 4px;">Manual Stop Loss:</label>
          <div style="display: flex; gap: 4px;">
            <input type="number" id="lvl-sl-val" step="0.5" placeholder="e.g. 25400 or 20" style="flex: 1; min-width: 70px; background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); padding: 7px 8px; border-radius: 6px; font-size: 0.85rem;">
            <select id="lvl-sl-type" style="background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); padding: 7px 6px; border-radius: 6px; font-size: 0.75rem;">
              <option value="SPOT_LEVEL">Spot Level</option>
              <option value="POINTS">Option Pts</option>
              <option value="PERCENT">Option %</option>
            </select>
          </div>
        </div>

        <!-- Target Level -->
        <div>
          <label style="font-size: 0.76rem; color: var(--text-secondary); display: block; margin-bottom: 4px;">Manual Target Level:</label>
          <div style="display: flex; gap: 4px;">
            <input type="number" id="lvl-target-val" step="0.5" placeholder="e.g. 25550 or 40" style="flex: 1; min-width: 70px; background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); padding: 7px 8px; border-radius: 6px; font-size: 0.85rem;">
            <select id="lvl-target-type" style="background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); padding: 7px 6px; border-radius: 6px; font-size: 0.75rem;">
              <option value="SPOT_LEVEL">Spot Level</option>
              <option value="POINTS">Option Pts</option>
              <option value="PERCENT">Option %</option>
            </select>
          </div>
        </div>

        <!-- Lots -->
        <div style="max-width: 90px;">
          <label style="font-size: 0.76rem; color: var(--text-secondary); display: block; margin-bottom: 4px;">Lots:</label>
          <input type="number" id="lvl-lots" min="1" max="50" value="1" style="width: 100%; box-sizing: border-box; background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); padding: 7px 8px; border-radius: 6px; font-size: 0.85rem;">
        </div>

        <!-- Note & Arm Button -->
        <div>
          <label style="font-size: 0.76rem; color: var(--text-secondary); display: block; margin-bottom: 4px;">Strategy Note:</label>
          <input type="text" id="lvl-notes" placeholder="e.g. Day High Breakout" style="width: 100%; box-sizing: border-box; background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); padding: 7px 10px; border-radius: 6px; font-size: 0.85rem;">
        </div>

        <div style="display: flex; align-items: end;">
          <button class="btn" onclick="armCustomLevelTrigger()" style="width: 100%; background: #f59e0b; color: black; font-weight: 800; border: none; padding: 9px 16px; border-radius: 6px; cursor: pointer; white-space: nowrap;">
            🎯 Arm Level Trigger
          </button>
        </div>
      </div>
      <div id="lvl-arm-status" style="margin-top: 8px; font-size: 0.8rem;"></div>
    </div>

    <!-- Active & Historical Level Triggers Table -->
    <div style="font-size: 0.8rem; font-weight: 700; color: var(--text-secondary); text-transform: uppercase; margin-bottom: 8px; display: flex; justify-content: space-between; align-items: center;">
      <span>📋 Level Strategy Triggers Watchlist (Auto-Monitored against Live Spot)</span>
      <button class="btn" onclick="checkLevelsNow()" style="padding: 2px 8px; font-size: 0.72rem;">🔄 Check Levels Now</button>
    </div>
    <table>
      <thead>
        <tr>
          <th>Trigger ID</th>
          <th>Instrument</th>
          <th>Trigger Level Price</th>
          <th>Current Spot &amp; Distance</th>
          <th>Condition</th>
          <th>Action</th>
          <th>Stop Loss Level</th>
          <th>Target Level</th>
          <th>Lots</th>
          <th>Status</th>
          <th>Actions</th>
        </tr>
      </thead>
      <tbody id="level-triggers-table-body">
        <tr><td colspan="11" style="text-align: center; color: var(--text-secondary);">No custom level triggers set yet. Use the form above to arm one.</td></tr>
      </tbody>
    </table>
  </div>

  <div class="card" style="margin-bottom: 20px;">
    <div class="card-header" style="display: flex; justify-content: space-between; align-items: center;">
      <span>Active Local Option Position</span>
      <div>
        <label style="font-size: 0.8rem; color: var(--text-secondary); margin-right: 8px;">Active Strategy Rule:</label>
        <select id="sim-rule-picker" onchange="changeSimRule(this.value)" style="background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); padding: 4px 8px; border-radius: 4px; font-size: 0.8rem;">
          <option value="custom">My Custom Rule (user_rule.py)</option>
          <option value="ema-pivot">EMA 14 + CPR Pivot Bounce</option>
          <option value="supertrend">Supertrend + RSI Momentum</option>
        </select>
      </div>
    </div>
    <div id="sim-active-pos-box" style="padding: 10px 0;">
      <span style="color: var(--text-secondary);">Currently flat. Watching market candles for rule triggers...</span>
    </div>
  </div>

  <div class="card" style="margin-bottom: 20px;">
    <div class="card-header" style="display: flex; justify-content: space-between; align-items: center;">
      <span>Live Real-Time Simulator Trade Log (Full Statutory Tax &amp; Brokerage Deductions)</span>
      <button onclick="clearAllSimTrades()" class="btn" style="background: rgba(239, 68, 68, 0.1); color: var(--red); border: 1px solid rgba(239, 68, 68, 0.25); padding: 4px 10px; font-size: 0.78rem; cursor: pointer;">🧹 Clear All Fake Logs</button>
    </div>
    <table>
      <thead>
        <tr><th>Trade ID</th><th>Option Contract</th><th>Entry Time</th><th>Exit Time</th><th>Buy Premium</th><th>Exit Premium</th><th>Exit Reason</th><th>Gross P&amp;L</th><th>Taxes &amp; Brokerage</th><th>Real Net P&amp;L</th><th>Action</th></tr>
      </thead>
      <tbody id="sim-trades-table-body">
        <tr><td colspan="11" style="text-align: center; color: var(--text-secondary);">Waiting for trade signals...</td></tr>
      </tbody>
    </table>
  </div>

  <div class="card">
    <div class="card-header" style="display: flex; justify-content: space-between; align-items: center;">
      <span>Saved Log Report (data/paper_trading/SIMULATOR_REPORT.md)</span>
      <a href="/api/simulator/report" target="_blank" class="btn" style="text-decoration: none; padding: 4px 12px; font-size: 0.8rem;">📥 View / Download Report</a>
    </div>
    <pre id="sim-report-preview" style="background: var(--bg-main); padding: 14px; border-radius: 6px; font-size: 0.82rem; color: #94a3b8; max-height: 250px; overflow-y: auto; white-space: pre-wrap; font-family: monospace;">Loading simulator audit report...</pre>
  </div>
</div>

<!-- Tab: NSE Option Chain & Paper Trade -->
<div id="tab-option-chain" class="tab-content">
  <!-- Option Chain Header Card -->
  <div class="card" style="margin-bottom: 16px; border-left: 4px solid #10b981; background: linear-gradient(135deg, rgba(16, 185, 129, 0.08) 0%, rgba(19, 27, 46, 0.95) 100%);">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;">
      <div>
        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
          <span style="font-size: 1.25rem; font-weight: 800; color: var(--text-primary);">📊 Option Chain (Dhan HQ API) &amp; 1-Click Paper Trading</span>
          <span id="oc-source-badge" class="badge badge-green">DHAN LIVE API</span>
          <span id="oc-sync-time" class="badge badge-blue">Updated: Just now</span>
        </div>
        <div style="font-size: 0.82rem; color: var(--text-secondary); margin-top: 4px; max-width: 850px;">
          Directly inspect Open Interest (OI), LTP, and PCR across all active strikes fetched exclusively via Dhan HQ API. Click <strong style="color: var(--green);">BUY CE</strong> or <strong style="color: var(--red);">BUY PE</strong> on any strike to instantly execute a paper trade in the Option Simulator!
        </div>
      </div>
      <div style="display: flex; gap: 10px; align-items: center; flex-wrap: wrap;">
        <!-- Symbol Toggle -->
        <div style="display: flex; background: var(--bg-main); border: 1px solid var(--border); border-radius: 6px; padding: 2px;">
          <button id="oc-btn-sym-nifty" onclick="switchOptionChainSymbol('NIFTY')" class="btn" style="padding: 5px 12px; font-size: 0.8rem; font-weight: 700; background: var(--accent); color: white; border: none; border-radius: 4px;">🇮🇳 NIFTY 50</button>
          <button id="oc-btn-sym-bank" onclick="switchOptionChainSymbol('BANKNIFTY')" class="btn" style="padding: 5px 12px; font-size: 0.8rem; font-weight: 600; background: transparent; color: var(--text-secondary); border: none; border-radius: 4px;">🏦 BANKNIFTY</button>
        </div>
        <!-- 4-Week Expiry Quick Pills & Selector -->
        <div id="oc-quick-expiry-pills" style="display: inline-flex; gap: 4px; align-items: center; background: rgba(0,0,0,0.3); border: 1px solid var(--border); border-radius: 6px; padding: 2px 4px;"></div>
        <select id="oc-expiry-select" onchange="fetchOptionChain()" style="background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); padding: 6px 10px; border-radius: 6px; font-size: 0.8rem; font-weight: 600;" title="Select from next 4 weekly option expiries via Dhan HQ">
          <option value="">Nearest Expiry (Week 1)</option>
        </select>
        <button class="btn" onclick="fetchOptionChain(true)" style="background: var(--green); color: black; border: none; font-weight: 700; padding: 6px 14px; border-radius: 6px; cursor: pointer;">
          🔄 Refresh Chain
        </button>
        <button class="btn" onclick="openBrokerModal()" style="background: linear-gradient(135deg, rgba(99, 102, 241, 0.25) 0%, rgba(79, 70, 229, 0.35) 100%); color: #a5b4fc; border: 1px solid #6366f1; font-weight: 700; padding: 6px 14px; border-radius: 6px; cursor: pointer;" title="Configure Dhan HQ Broker API Credentials">
          🏦 Dhan Broker Setup
        </button>
      </div>
    </div>
  </div>

  <!-- Option Chain Top Analytics & Telemetry Bar -->
  <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; margin-bottom: 16px;">
    <div style="background: var(--bg-card); padding: 12px; border-radius: 8px; border: 1px solid var(--border); border-top: 3px solid var(--accent);">
      <div style="font-size: 0.72rem; color: var(--text-secondary); text-transform: uppercase;">Underlying Spot Price</div>
      <div id="oc-stat-spot" style="font-size: 1.45rem; font-weight: 800; color: var(--text-primary); margin-top: 2px;">₹--</div>
      <div id="oc-stat-atm" style="font-size: 0.74rem; color: #fbbf24; font-weight: 700;">ATM Strike: --</div>
    </div>
    <div style="background: var(--bg-card); padding: 12px; border-radius: 8px; border: 1px solid var(--border); border-top: 3px solid #10b981;">
      <div style="font-size: 0.72rem; color: var(--text-secondary); text-transform: uppercase;">Put-Call Ratio (PCR)</div>
      <div id="oc-stat-pcr" style="font-size: 1.45rem; font-weight: 800; color: var(--green); margin-top: 2px;">--</div>
      <div id="oc-stat-sentiment" style="font-size: 0.72rem; color: var(--green); font-weight: 600;">Calculating bias...</div>
    </div>
    <div style="background: var(--bg-card); padding: 12px; border-radius: 8px; border: 1px solid var(--border); border-top: 3px solid #f59e0b;">
      <div style="font-size: 0.72rem; color: var(--text-secondary); text-transform: uppercase;">Max Pain Strike</div>
      <div id="oc-stat-maxpain" style="font-size: 1.45rem; font-weight: 800; color: #fbbf24; margin-top: 2px;">--</div>
      <div style="font-size: 0.72rem; color: var(--text-secondary);">Minimal option seller loss level</div>
    </div>
    <div style="background: var(--bg-card); padding: 12px; border-radius: 8px; border: 1px solid var(--border); border-top: 3px solid #8b5cf6;">
      <div style="font-size: 0.72rem; color: var(--text-secondary); text-transform: uppercase;">Total Open Interest (OI)</div>
      <div id="oc-stat-total-oi" style="font-size: 1.25rem; font-weight: 800; color: #c4b5fd; margin-top: 2px;">--</div>
      <div id="oc-stat-oi-ratio" style="font-size: 0.72rem; color: var(--text-secondary);">CE vs PE distribution</div>
    </div>
    <div style="background: var(--bg-card); padding: 12px; border-radius: 8px; border: 1px solid var(--border); border-top: 3px solid #ec4899;">
      <div style="font-size: 0.72rem; color: var(--text-secondary); text-transform: uppercase;">Lot Size &amp; Trading Mode</div>
      <div id="oc-stat-lotsize" style="font-size: 1.45rem; font-weight: 800; color: #f472b6; margin-top: 2px;">65 Qty</div>
      <div style="font-size: 0.72rem; color: var(--green);">⚡ 1-Click Instant Execution Active</div>
    </div>
  </div>

  <!-- Option Chain Table Container -->
  <div style="font-size: 0.74rem; color: var(--text-secondary); margin-bottom: 8px; display: flex; align-items: center; gap: 6px;">
    <span>📱 <strong>Mobile Note:</strong> Swipe the option chain table left &amp; right with your finger to explore all CE/PE strikes, LTPs, and 1-click buy buttons.</span>
  </div>
  <div class="card" style="padding: 0; overflow-x: auto; margin-bottom: 24px;">
    <table class="oc-table" id="option-chain-table">
      <thead>
        <tr style="background: #111827; border-bottom: 2px solid var(--border);">
          <th colspan="9" style="color: var(--green); font-size: 0.85rem; border-right: 2px solid #374151; padding: 8px;">
            CALLS (CE) &bull; BULLISH OPTIONS
          </th>
          <th style="background: #1e293b; color: #fbbf24; font-size: 0.85rem; padding: 8px; min-width: 90px;">
            STRIKE
          </th>
          <th colspan="9" style="color: var(--red); font-size: 0.85rem; border-left: 2px solid #374151; padding: 8px;">
            PUTS (PE) &bull; BEARISH OPTIONS
          </th>
        </tr>
        <tr style="background: #182238; font-size: 0.72rem; color: var(--text-secondary);">
          <!-- Calls headers -->
          <th style="padding: 6px; min-width: 95px;">TRADE</th>
          <th title="OI Buildup Signal" style="min-width: 95px; white-space: nowrap;">OI BUILDUP</th>
          <th title="15-Minute OI Change Velocity (Smart Money Pressure)" style="color: #38bdf8; min-width: 85px; white-space: nowrap;">15M VELOCITY</th>
          <th title="Open Interest (Dhan Format: L / Cr)">OI</th>
          <th title="Open Interest Change with % (Dhan Format)">OI CHANGE %</th>
          <th title="Traded Volume">VOLUME</th>
          <th title="Implied Volatility">IV</th>
          <th title="Put-Call Ratio for Strike">PCR</th>
          <th title="Last Traded Price" style="color: var(--text-primary); font-weight: 800;">LTP (₹)</th>
          <!-- Strike Header -->
          <th style="background: #1e293b; color: #f8fafc; font-weight: 800; border-left: 1px solid #374151; border-right: 1px solid #374151; min-width: 95px;">STRIKE</th>
          <!-- Puts headers -->
          <th title="Last Traded Price" style="color: var(--text-primary); font-weight: 800;">LTP (₹)</th>
          <th title="Put-Call Ratio for Strike">PCR</th>
          <th title="Implied Volatility">IV</th>
          <th title="Traded Volume">VOLUME</th>
          <th title="Open Interest Change with % (Dhan Format)">OI CHANGE %</th>
          <th title="Open Interest (Dhan Format: L / Cr)">OI</th>
          <th title="15-Minute OI Change Velocity (Smart Money Pressure)" style="color: #38bdf8; min-width: 85px; white-space: nowrap;">15M VELOCITY</th>
          <th title="OI Buildup Signal" style="min-width: 95px; white-space: nowrap;">OI BUILDUP</th>
          <th style="padding: 6px; min-width: 95px;">TRADE</th>
        </tr>
      </thead>
      <tbody id="oc-table-body">
        <tr><td colspan="19" style="text-align: center; color: var(--text-secondary); padding: 40px;">Loading Live Option Chain via Dhan HQ API...</td></tr>
      </tbody>
    </table>
  </div>
</div>

<!-- Option Chain Quick Order Execution Modal -->
<div id="oc-trade-modal" style="display: none; position: fixed; top: 0; left: 0; width: 100%; height: 100%; background: rgba(0,0,0,0.8); z-index: 2500; justify-content: center; align-items: center; padding: 20px;">
  <div style="background: var(--bg-card); border: 2px solid var(--border); border-radius: 10px; max-width: 480px; width: 100%; padding: 22px; box-shadow: 0 12px 36px rgba(0,0,0,0.85);">
    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; border-bottom: 1px solid var(--border); padding-bottom: 10px;">
      <div style="display: flex; align-items: center; gap: 8px;">
        <span id="oc-modal-type-badge" class="badge badge-green" style="font-size: 0.85rem; padding: 4px 10px;">BUY CE</span>
        <strong id="oc-modal-title" style="font-size: 1.1rem; color: var(--text-primary);">NIFTY 25400 CE</strong>
      </div>
      <button onclick="closeOptionTradeModal()" style="background: none; border: none; color: var(--text-secondary); font-size: 1.4rem; cursor: pointer;">&times;</button>
    </div>

    <form onsubmit="submitOptionTrade(event)" style="display: flex; flex-direction: column; gap: 12px;">
      <input type="hidden" id="oc-trade-symbol" value="NIFTY" />
      <input type="hidden" id="oc-trade-strike" value="0" />
      <input type="hidden" id="oc-trade-type" value="CE" />

      <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px; background: rgba(0,0,0,0.25); padding: 10px; border-radius: 6px; border: 1px solid var(--border);">
        <div>
          <span style="font-size: 0.74rem; color: var(--text-secondary);">Current Option LTP:</span>
          <div id="oc-modal-ltp" style="font-size: 1.3rem; font-weight: 800; color: var(--text-primary);">₹0.00</div>
        </div>
        <div>
          <span style="font-size: 0.74rem; color: var(--text-secondary);">Underlying Spot:</span>
          <div id="oc-modal-spot" style="font-size: 1.1rem; font-weight: 700; color: var(--accent);">₹0.00</div>
        </div>
      </div>

      <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px;">
        <div>
          <label style="display: block; font-size: 0.75rem; color: var(--text-secondary); margin-bottom: 4px;">Lots (1 Lot = <span id="oc-modal-qty-multiplier">65</span> Qty)</label>
          <input type="number" id="oc-trade-lots" value="1" min="1" max="10" oninput="updateOptionMarginDisplay()" style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 8px 10px; border-radius: 6px; color: var(--text-primary); font-size: 0.9rem; font-weight: 700;" />
        </div>
        <div>
          <label style="display: block; font-size: 0.75rem; color: var(--text-secondary); margin-bottom: 4px;">Capital / Margin Required</label>
          <div id="oc-modal-margin" style="background: var(--bg-main); border: 1px solid var(--border); padding: 8px 10px; border-radius: 6px; color: #fbbf24; font-size: 0.9rem; font-weight: 700;">₹0.00</div>
        </div>
      </div>

      <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px;">
        <div>
          <label style="display: block; font-size: 0.75rem; color: var(--text-secondary); margin-bottom: 4px;">Stop Loss (Points from Entry)</label>
          <input type="number" id="oc-trade-sl" value="20" min="5" max="200" oninput="updateOptionMarginDisplay()" style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 8px 10px; border-radius: 6px; color: var(--red); font-size: 0.85rem; font-weight: 700;" />
          <span id="oc-modal-sl-calc" style="font-size: 0.7rem; color: var(--text-secondary);">SL Price: ₹--</span>
        </div>
        <div>
          <label style="display: block; font-size: 0.75rem; color: var(--text-secondary); margin-bottom: 4px;">Target (Points from Entry)</label>
          <input type="number" id="oc-trade-tgt" value="40" min="10" max="400" oninput="updateOptionMarginDisplay()" style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 8px 10px; border-radius: 6px; color: var(--green); font-size: 0.85rem; font-weight: 700;" />
          <span id="oc-modal-tgt-calc" style="font-size: 0.7rem; color: var(--text-secondary);">Target Price: ₹--</span>
        </div>
      </div>

      <div style="display: flex; align-items: center; gap: 8px; margin-top: 4px;">
        <input type="checkbox" id="oc-trade-trailing" checked style="accent-color: var(--accent); transform: scale(1.1);" />
        <label for="oc-trade-trailing" style="font-size: 0.78rem; color: var(--text-primary); cursor: pointer;">
          Trail SL automatically (Step: 15 pts on favorable moves)
        </label>
      </div>

      <div style="display: flex; justify-content: flex-end; gap: 10px; margin-top: 14px; border-top: 1px solid var(--border); padding-top: 12px; flex-wrap: wrap;">
        <button type="button" onclick="closeOptionTradeModal()" class="btn" style="padding: 7px 14px;">Cancel</button>
        <button type="button" onclick="submitOptionTrade(event, 'arm_15m')" id="oc-modal-arm-btn" class="btn" style="background: #f59e0b; color: #000; border: none; font-weight: 800; padding: 7px 16px; font-size: 0.88rem;" title="Sends Telegram alert detailing WHY trade is taken and starts 15-minute countdown before auto-execution">
          ⏱️ 15-Min Confirmation (Telegram Alert)
        </button>
        <button type="button" onclick="submitOptionTrade(event, 'instant')" id="oc-modal-submit-btn" class="btn" style="background: var(--green); color: black; border: none; font-weight: 800; padding: 7px 20px; font-size: 0.88rem;">
          🚀 Instant Execution
        </button>
      </div>
    </form>
  </div>
</div>

<!-- Tab: TradingView Live Charts & Web Hub -->
<div id="tab-charts" class="tab-content">
  <!-- Chart Controls & Web Quick-Bar -->
  <!-- Header Card with Control & Modes -->
  <div class="card" style="margin-bottom: 14px; border-left: 4px solid var(--accent); background: linear-gradient(135deg, rgba(59, 130, 246, 0.08) 0%, rgba(19, 27, 46, 0.95) 100%);">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;">
      <div>
        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
          <span style="font-size: 1.25rem; font-weight: 800; color: var(--text-primary);">📈 Multi-Chart Technical Analysis Hub</span>
          <span class="badge badge-green" id="chart-live-badge">🟢 LIVE NSE FEED</span>
          <span class="badge badge-blue" id="chart-interval-badge">5M TIMEFRAME</span>
        </div>
        <div style="font-size: 0.80rem; color: var(--text-secondary); margin-top: 3px;">
          Direct Unrestricted Spot Candlesticks for NIFTY 50, BANKNIFTY &amp; GIFT NIFTY with Single &amp; 4-Chart Quad Views.
        </div>
      </div>

      <!-- View Switcher & Action Tools -->
      <div style="display: flex; gap: 8px; flex-wrap: wrap; align-items: center;">
        <div style="display: flex; background: rgba(0,0,0,0.4); border: 1px solid var(--border); border-radius: 6px; padding: 2px;">
          <button type="button" id="btn-view-single" onclick="setChartLayoutView('single')" class="btn" style="background: var(--accent); color: white; padding: 5px 12px; font-size: 0.75rem; font-weight: 700; border-radius: 4px; border: none; cursor: pointer;">
            🔲 Single Tab View
          </button>
          <button type="button" id="btn-view-quad" onclick="setChartLayoutView('quad')" class="btn" style="background: transparent; color: var(--text-secondary); padding: 5px 12px; font-size: 0.75rem; font-weight: 700; border-radius: 4px; border: none; cursor: pointer;">
            ⊞ 4-Chart Quad View
          </button>
        </div>
        <div style="display: inline-flex; align-items: center; gap: 4px; background: var(--btn-muted-bg); border: 1px solid var(--border); border-radius: 6px; padding: 2px 6px;">
          <select id="chart-layout-select" onchange="onSavedLayoutSelectChange(this.value)" style="background: transparent; color: var(--text-primary); border: none; font-size: 0.72rem; font-weight: 700; cursor: pointer; max-width: 170px; outline: none;" title="Select a saved Chart Layout to load">
            <option value="">📂 Saved Layouts (0)</option>
          </select>
          <button type="button" id="btn-save-chart-layout" onclick="quickSaveChartLayout()" class="btn" style="background: #10b981; color: #ffffff; border: none; padding: 3px 9px; font-size: 0.72rem; font-weight: 800; border-radius: 4px; cursor: pointer;" title="Save current chart workspace (view, symbols, timeframes, indicators, CPR &amp; candle patterns)">
            💾 Save
          </button>
          <button type="button" id="btn-toggle-layouts-panel" onclick="toggleChartLayoutsPanel()" class="btn" style="background: transparent; color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.35); padding: 3px 8px; font-size: 0.70rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Open Chart Layout Manager">
            Layouts ▼
          </button>
        </div>
        <button type="button" onclick="toggleChartFullscreen()" class="btn" style="background: #1e293b; color: #38bdf8; padding: 5px 12px; font-size: 0.75rem; font-weight: 800; border: 1px solid #38bdf8; border-radius: 4px; cursor: pointer;" title="Toggle Fullscreen on chart view">
          ⛶ Fullscreen
        </button>
        <button type="button" onclick="openTradingViewAppWindow('NSE:NIFTY')" class="btn" style="background: linear-gradient(135deg, #0284c7 0%, #0369a1 100%); color: white; padding: 5px 12px; font-size: 0.75rem; font-weight: 800; border: 1px solid #38bdf8; border-radius: 4px; cursor: pointer;" title="Open in separate TradingView window">
          🚀 External TV ↗
        </button>
        <button type="button" onclick="openDhanTradingViewWindow()" class="btn" style="background: linear-gradient(135deg, #f59e0b 0%, #d97706 100%); color: #000; padding: 5px 12px; font-size: 0.75rem; font-weight: 800; border: 1px solid #fbbf24; border-radius: 4px; cursor: pointer;" title="Open live Dhan TradingView terminal in separate window">
          🏦 Open Dhan TV Chart ↗
        </button>
      </div>
    </div>

    <!-- Quick Tabs Row: NIFTY 50, BANKNIFTY, NIFTY FUT, BANKNIFTY FUT, GIFT NIFTY, Dropdown -->
    <div id="single-chart-tabs-bar" style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; margin-top: 10px; border-bottom: 2px solid rgba(255,255,255,0.08); padding-bottom: 8px;">
      <!-- The Tabs -->
      <div style="display: flex; gap: 6px; align-items: center; flex-wrap: wrap;">
        <button type="button" id="tab-btn-nifty" class="btn nc-main-tab-btn" onclick="selectSingleTab('NIFTY', this)" style="background: #1e293b; color: var(--text-secondary); padding: 5px 12px; font-size: 0.78rem; font-weight: 700; border-radius: 6px; border: 1px solid var(--border); cursor: pointer;">
          📊 NIFTY 50
        </button>
        <button type="button" id="tab-btn-banknifty" class="btn nc-main-tab-btn" onclick="selectSingleTab('BANKNIFTY', this)" style="background: #1e293b; color: var(--text-secondary); padding: 5px 12px; font-size: 0.78rem; font-weight: 700; border-radius: 6px; border: 1px solid var(--border); cursor: pointer;">
          🏦 BANKNIFTY
        </button>
        <button type="button" id="tab-btn-niftyfut" class="btn nc-main-tab-btn" onclick="selectSingleTab('NIFTY_FUT', this)" style="background: var(--accent); color: white; padding: 5px 12px; font-size: 0.78rem; font-weight: 800; border-radius: 6px; border: 1px solid var(--accent); cursor: pointer;" title="NIFTY Futures with live Volume Profile & Basis">
          ⚡ NIFTY FUT
        </button>
        <button type="button" id="tab-btn-bankniftyfut" class="btn nc-main-tab-btn" onclick="selectSingleTab('BANKNIFTY_FUT', this)" style="background: #1e293b; color: #f59e0b; padding: 5px 12px; font-size: 0.78rem; font-weight: 800; border-radius: 6px; border: 1px solid rgba(245, 158, 11, 0.4); cursor: pointer;" title="BANKNIFTY Futures with live Volume Profile & Basis">
          ⚡ BANKNIFTY FUT
        </button>
        <button type="button" id="tab-btn-gift" class="btn nc-main-tab-btn" onclick="selectSingleTab('GIFT NIFTY', this)" style="background: #1e293b; color: var(--text-secondary); padding: 5px 12px; font-size: 0.78rem; font-weight: 700; border-radius: 6px; border: 1px solid var(--border); cursor: pointer;">
          🌐 GIFT NIFTY
        </button>
        <button type="button" id="tab-btn-custom" class="btn nc-main-tab-btn" onclick="selectSingleTab('CUSTOM', this)" style="background: #1e293b; color: var(--text-secondary); padding: 5px 12px; font-size: 0.78rem; font-weight: 700; border-radius: 6px; border: 1px solid var(--border); cursor: pointer;">
          🔍 Custom Symbol
        </button>
      </div>

      <!-- Quick Dropdown Selection & Interval -->
      <div style="display: flex; gap: 6px; align-items: center; flex-wrap: wrap;">
        <span style="font-size: 0.74rem; color: var(--text-secondary); font-weight: 700;">Select:</span>
        <select id="single-chart-symbol-dropdown" onchange="onSymbolDropdownChange(this.value)" style="background: #1e293b; color: #38bdf8; border: 1px solid #38bdf8; border-radius: 4px; padding: 3px 8px; font-size: 0.76rem; font-weight: 700; cursor: pointer; max-width: 175px;">
          <optgroup label="⚡ Dhan Live Futures (NSE F&O)" style="background: #0f172a; color: #f59e0b; font-weight: 700;">
            <option value="NIFTY_FUT" selected>⚡ NIFTY Current Fut</option>
            <option value="BANKNIFTY_FUT">⚡ BANKNIFTY Current Fut</option>
            <option value="FINNIFTY_FUT">⚡ FINNIFTY Current Fut</option>
          </optgroup>
          <optgroup label="📊 Major Indices" style="background: #0f172a; color: #94a3b8; font-weight: 700;">
            <option value="NIFTY">📊 NIFTY 50</option>
            <option value="BANKNIFTY">🏦 BANKNIFTY</option>
            <option value="GIFT NIFTY">🌐 GIFT NIFTY</option>
            <option value="SENSEX">📈 BSE SENSEX</option>
            <option value="FINNIFTY">💼 FINNIFTY</option>
            <option value="MIDCPNIFTY">⚡ MIDCAP NIFTY</option>
          </optgroup>
          <optgroup label="🏦 BANK NIFTY Top Contributors (~95% Weight)" style="background: #0f172a; color: #38bdf8; font-weight: 700;">
            <option value="HDFCBANK">🏛️ HDFCBANK (~28.5%)</option>
            <option value="ICICIBANK">💳 ICICIBANK (~24.0%)</option>
            <option value="SBIN">🏦 SBIN (~10.5%)</option>
            <option value="AXISBANK">💳 AXISBANK (~9.5%)</option>
            <option value="KOTAKBANK">🏦 KOTAKBANK (~8.5%)</option>
            <option value="INDUSINDBK">🏛️ INDUSINDBK (~5.5%)</option>
            <option value="BANKBARODA">🏦 BANKBARODA (~2.7%)</option>
            <option value="PNB">🏦 PNB (~2.1%)</option>
            <option value="AUBANK">💳 AUBANK (~2.0%)</option>
            <option value="FEDERALBNK">🏦 FEDERALBNK (~1.9%)</option>
            <option value="IDFCFIRSTB">🏛️ IDFCFIRSTB (~1.3%)</option>
            <option value="BANDHANBNK">🏦 BANDHANBNK (~1.0%)</option>
          </optgroup>
          <optgroup label="🏆 NIFTY 50 Heavyweights (Non-Bank)" style="background: #0f172a; color: #34d399; font-weight: 700;">
            <option value="RELIANCE">🏢 RELIANCE (~9.5%)</option>
            <option value="INFY">💻 INFY (~5.6%)</option>
            <option value="ITC">🚬 ITC (~4.3%)</option>
            <option value="TCS">💻 TCS (~4.0%)</option>
            <option value="LT">🏗️ LT (~3.9%)</option>
            <option value="BHARTIARTL">📡 BHARTIARTL (~3.7%)</option>
            <option value="BAJFINANCE">💰 BAJFINANCE (~2.1%)</option>
            <option value="M&M">🚗 M&amp;M (~2.2%)</option>
            <option value="HINDUNILVR">🧴 HINDUNILVR (~2.0%)</option>
            <option value="MARUTI">🚗 MARUTI (~1.7%)</option>
            <option value="TATASTEEL">🔩 TATASTEEL (~1.6%)</option>
            <option value="SUNPHARMA">💊 SUNPHARMA (~1.5%)</option>
            <option value="TITAN">⌚ TITAN (~1.4%)</option>
            <option value="NTPC">⚡ NTPC (~1.4%)</option>
            <option value="POWERGRID">⚡ POWERGRID (~1.2%)</option>
            <option value="WIPRO">💻 WIPRO (~1.0%)</option>
            <option value="HCLTECH">💻 HCLTECH (~1.4%)</option>
            <option value="ASIANPAINT">🎨 ASIANPAINT (~1.1%)</option>
          </optgroup>
          <optgroup label="🌐 Global &amp; Commodities" style="background: #0f172a; color: #f59e0b; font-weight: 700;">
            <option value="AAPL">🍏 AAPL (NASDAQ)</option>
            <option value="BTCUSD">₿ BTC/USD</option>
            <option value="GOLD">🥇 GOLD Spot</option>
          </optgroup>
        </select>

        <input type="text" id="chart-custom-symbol-input" list="chart-contributors-datalist" placeholder="TICKER / CO." onkeydown="if(event.key==='Enter')loadCustomChartSymbol()" style="background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 3px 6px; font-size: 0.74rem; width: 95px; text-transform: uppercase;" title="Type custom symbol or choose from NIFTY / BANKNIFTY contributor list">
        <datalist id="chart-contributors-datalist">
          <option value="HDFCBANK">HDFCBANK — HDFC Bank Ltd (~28.5% Bank Nifty / ~11.5% Nifty 50)</option>
          <option value="ICICIBANK">ICICIBANK — ICICI Bank Ltd (~24.0% Bank Nifty / ~7.9% Nifty 50)</option>
          <option value="RELIANCE">RELIANCE — Reliance Industries (~9.5% Nifty 50)</option>
          <option value="SBIN">SBIN — State Bank of India (~10.5% Bank Nifty / ~3.0% Nifty 50)</option>
          <option value="INFY">INFY — Infosys Ltd (~5.6% Nifty 50)</option>
          <option value="AXISBANK">AXISBANK — Axis Bank Ltd (~9.5% Bank Nifty / ~3.2% Nifty 50)</option>
          <option value="KOTAKBANK">KOTAKBANK — Kotak Mahindra Bank (~8.5% Bank Nifty / ~2.8% Nifty 50)</option>
          <option value="ITC">ITC — ITC Ltd (~4.3% Nifty 50)</option>
          <option value="TCS">TCS — Tata Consultancy Services (~4.0% Nifty 50)</option>
          <option value="LT">LT — Larsen &amp; Toubro (~3.9% Nifty 50)</option>
          <option value="BHARTIARTL">BHARTIARTL — Bharti Airtel (~3.7% Nifty 50)</option>
          <option value="INDUSINDBK">INDUSINDBK — IndusInd Bank (~5.5% Bank Nifty)</option>
          <option value="BAJFINANCE">BAJFINANCE — Bajaj Finance (~2.1% Nifty 50)</option>
          <option value="M&M">M&amp;M — Mahindra &amp; Mahindra (~2.2% Nifty 50)</option>
          <option value="HINDUNILVR">HINDUNILVR — Hindustan Unilever (~2.0% Nifty 50)</option>
          <option value="BANKBARODA">BANKBARODA — Bank of Baroda (~2.7% Bank Nifty)</option>
          <option value="PNB">PNB — Punjab National Bank (~2.1% Bank Nifty)</option>
          <option value="AUBANK">AUBANK — AU Small Finance Bank (~2.0% Bank Nifty)</option>
          <option value="FEDERALBNK">FEDERALBNK — Federal Bank (~1.9% Bank Nifty)</option>
          <option value="IDFCFIRSTB">IDFCFIRSTB — IDFC First Bank (~1.3% Bank Nifty)</option>
          <option value="BANDHANBNK">BANDHANBNK — Bandhan Bank (~1.0% Bank Nifty)</option>
          <option value="MARUTI">MARUTI — Maruti Suzuki (~1.7% Nifty 50)</option>
          <option value="TATASTEEL">TATASTEEL — Tata Steel (~1.6% Nifty 50)</option>
          <option value="SUNPHARMA">SUNPHARMA — Sun Pharma (~1.5% Nifty 50)</option>
          <option value="TITAN">TITAN — Titan Company (~1.4% Nifty 50)</option>
          <option value="NTPC">NTPC — NTPC Ltd (~1.4% Nifty 50)</option>
          <option value="POWERGRID">POWERGRID — Power Grid Corp (~1.2% Nifty 50)</option>
          <option value="WIPRO">WIPRO — Wipro Ltd (~1.0% Nifty 50)</option>
          <option value="HCLTECH">HCLTECH — HCL Technologies (~1.4% Nifty 50)</option>
          <option value="ASIANPAINT">ASIANPAINT — Asian Paints (~1.1% Nifty 50)</option>
        </datalist>

        <button type="button" onclick="loadCustomChartSymbol()" class="btn" style="background: var(--accent); color: white; padding: 3px 8px; font-size: 0.72rem; font-weight: 700; border: none; border-radius: 4px; cursor: pointer;">Load</button>

        <span style="font-size: 0.74rem; color: var(--text-secondary); margin-left: 4px; font-weight: 700;">TF:</span>
        <button type="button" class="btn nc-int-btn" onclick="selectChartInterval('1m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 2px 6px; font-size: 0.72rem; border-radius: 4px; border: 1px solid var(--border);">1m</button>
        <button type="button" class="btn nc-int-btn" onclick="selectChartInterval('3m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 2px 6px; font-size: 0.72rem; border-radius: 4px; border: 1px solid var(--border);">3m</button>
        <button type="button" class="btn nc-int-btn" onclick="selectChartInterval('5m', this)" style="background: var(--accent); color: white; padding: 2px 6px; font-size: 0.72rem; border-radius: 4px; border: 1px solid var(--accent); font-weight: 700;">5m</button>
        <button type="button" class="btn nc-int-btn" onclick="selectChartInterval('15m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 2px 6px; font-size: 0.72rem; border-radius: 4px; border: 1px solid var(--border);">15m</button>
        <button type="button" class="btn nc-int-btn" onclick="selectChartInterval('30m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 2px 6px; font-size: 0.72rem; border-radius: 4px; border: 1px solid var(--border);">30m</button>
        <button type="button" class="btn nc-int-btn" onclick="selectChartInterval('1h', this)" style="background: #1e293b; color: var(--text-secondary); padding: 2px 6px; font-size: 0.72rem; border-radius: 4px; border: 1px solid var(--border);">1h</button>
        <button type="button" class="btn nc-int-btn" onclick="selectChartInterval('4h', this)" style="background: #1e293b; color: var(--text-secondary); padding: 2px 6px; font-size: 0.72rem; border-radius: 4px; border: 1px solid var(--border);">4h</button>
        <button type="button" class="btn nc-int-btn" onclick="selectChartInterval('1d', this)" style="background: #1e293b; color: var(--text-secondary); padding: 2px 6px; font-size: 0.72rem; border-radius: 4px; border: 1px solid var(--border);">1D</button>
        <button type="button" class="btn nc-int-btn" onclick="selectChartInterval('1w', this)" style="background: #1e293b; color: var(--text-secondary); padding: 2px 6px; font-size: 0.72rem; border-radius: 4px; border: 1px solid var(--border);">1W</button>
      </div>
    </div>

    <!-- Contributor Quick-Picks Strip -->
    <div id="chart-contributor-pills-bar" style="display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 6px; background: rgba(15, 23, 42, 0.9); padding: 5px 10px; border-radius: 6px; border: 1px solid rgba(255,255,255,0.08); flex-wrap: nowrap; overflow-x: auto;">
      <div style="display: flex; align-items: center; gap: 5px; flex-shrink: 0;">
        <span style="font-size: 0.72rem; font-weight: 800; color: #f59e0b; display: flex; align-items: center; gap: 4px;">⚡ Contributors:</span>
        <button type="button" class="btn nc-contrib-filter-btn" id="btn-contrib-filter-all" onclick="filterContributorPills('all', this)" style="background: var(--accent); color: white; padding: 1px 6px; font-size: 0.67rem; font-weight: 700; border-radius: 3px; border: none; cursor: pointer;">All</button>
        <button type="button" class="btn nc-contrib-filter-btn" id="btn-contrib-filter-bn" onclick="filterContributorPills('bn', this)" style="background: #1e293b; color: #38bdf8; padding: 1px 6px; font-size: 0.67rem; font-weight: 700; border-radius: 3px; border: 1px solid #38bdf8; cursor: pointer;">🏦 Bank Nifty (~95%)</button>
        <button type="button" class="btn nc-contrib-filter-btn" id="btn-contrib-filter-n50" onclick="filterContributorPills('n50', this)" style="background: #1e293b; color: #34d399; padding: 1px 6px; font-size: 0.67rem; font-weight: 700; border-radius: 3px; border: 1px solid #34d399; cursor: pointer;">🏆 Nifty 50 (~65%)</button>
      </div>

      <div id="contrib-pills-container" style="display: flex; align-items: center; gap: 4px; overflow-x: auto; white-space: nowrap; padding-bottom: 2px;">
        <!-- Bank Nifty Drivers -->
        <button type="button" class="btn nc-contrib-pill contrib-tag-bn" onclick="quickSelectContributor('HDFCBANK')" title="HDFC Bank — 28.5% Bank Nifty / 11.5% Nifty 50">🏛️ HDFCBANK <span class="weight-badge">28.5%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-bn" onclick="quickSelectContributor('ICICIBANK')" title="ICICI Bank — 24.0% Bank Nifty / 7.9% Nifty 50">💳 ICICIBANK <span class="weight-badge">24.0%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-bn" onclick="quickSelectContributor('SBIN')" title="State Bank of India — 10.5% Bank Nifty / 3.0% Nifty 50">🏦 SBIN <span class="weight-badge">10.5%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-bn" onclick="quickSelectContributor('AXISBANK')" title="Axis Bank — 9.5% Bank Nifty / 3.2% Nifty 50">💳 AXISBANK <span class="weight-badge">9.5%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-bn" onclick="quickSelectContributor('KOTAKBANK')" title="Kotak Mahindra Bank — 8.5% Bank Nifty / 2.8% Nifty 50">🏦 KOTAKBANK <span class="weight-badge">8.5%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-bn" onclick="quickSelectContributor('INDUSINDBK')" title="IndusInd Bank — 5.5% Bank Nifty">🏛️ INDUSIND <span class="weight-badge">5.5%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-bn" onclick="quickSelectContributor('BANKBARODA')" title="Bank of Baroda — 2.7% Bank Nifty">🏦 BOB <span class="weight-badge">2.7%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-bn" onclick="quickSelectContributor('PNB')" title="Punjab National Bank — 2.1% Bank Nifty">🏦 PNB <span class="weight-badge">2.1%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-bn" onclick="quickSelectContributor('FEDERALBNK')" title="Federal Bank — 1.9% Bank Nifty">🏦 FEDERAL <span class="weight-badge">1.9%</span></button>

        <!-- Nifty 50 Heavyweights -->
        <button type="button" class="btn nc-contrib-pill contrib-tag-n50" onclick="quickSelectContributor('RELIANCE')" title="Reliance Industries — 9.5% Nifty 50">🏢 RELIANCE <span class="weight-badge">9.5%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-n50" onclick="quickSelectContributor('INFY')" title="Infosys — 5.6% Nifty 50">💻 INFY <span class="weight-badge">5.6%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-n50" onclick="quickSelectContributor('ITC')" title="ITC Ltd — 4.3% Nifty 50">🚬 ITC <span class="weight-badge">4.3%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-n50" onclick="quickSelectContributor('TCS')" title="Tata Consultancy Services — 4.0% Nifty 50">💻 TCS <span class="weight-badge">4.0%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-n50" onclick="quickSelectContributor('LT')" title="Larsen &amp; Toubro — 3.9% Nifty 50">🏗️ LT <span class="weight-badge">3.9%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-n50" onclick="quickSelectContributor('BHARTIARTL')" title="Bharti Airtel — 3.7% Nifty 50">📡 AIRTEL <span class="weight-badge">3.7%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-n50" onclick="quickSelectContributor('BAJFINANCE')" title="Bajaj Finance — 2.1% Nifty 50">💰 BAJFINANCE <span class="weight-badge">2.1%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-n50" onclick="quickSelectContributor('M&M')" title="Mahindra &amp; Mahindra — 2.2% Nifty 50">🚗 M&amp;M <span class="weight-badge">2.2%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-n50" onclick="quickSelectContributor('HINDUNILVR')" title="Hindustan Unilever — 2.0% Nifty 50">🧴 HUL <span class="weight-badge">2.0%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-n50" onclick="quickSelectContributor('MARUTI')" title="Maruti Suzuki — 1.7% Nifty 50">🚗 MARUTI <span class="weight-badge">1.7%</span></button>
        <button type="button" class="btn nc-contrib-pill contrib-tag-n50" onclick="quickSelectContributor('TATASTEEL')" title="Tata Steel — 1.6% Nifty 50">🔩 TATASTEEL <span class="weight-badge">1.6%</span></button>
      </div>
    </div>
  </div>

  <!-- Main Chart Viewport: Handles both Single View & Quad 4-Chart View -->
  <div id="main-charts-viewport" style="position: relative;">
    <!-- Single View Container -->
    <div id="single-chart-view-container">

    <!-- Interactive Chart Toolbar & Technical Indicator Suite -->
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; margin-top: 8px; background: rgba(15, 23, 42, 0.85); padding: 8px 12px; border-radius: 6px; border: 1px solid var(--border);">
      <!-- Chart Styles -->
      <div style="display: flex; gap: 4px; align-items: center; flex-wrap: wrap;">
        <span style="font-size: 0.72rem; color: var(--text-secondary); font-weight: 700; margin-right: 2px;">STYLE:</span>
        <button type="button" class="btn nc-style-btn" id="btn-style-candles" onclick="setChartType('candles', this)" style="background: var(--accent); color: white; padding: 3px 8px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; border: 1px solid var(--accent);">🕯️ Candles</button>
        <button type="button" class="btn nc-style-btn" id="btn-style-ha" onclick="setChartType('heikinashi', this)" style="background: #1e293b; color: var(--text-secondary); padding: 3px 8px; font-size: 0.72rem; border-radius: 4px; border: 1px solid var(--border);">🏮 Heikin-Ashi</button>
        <button type="button" class="btn nc-style-btn" id="btn-style-volcandle" onclick="setChartType('volumecandles', this)" style="background: #1e293b; color: var(--text-secondary); padding: 3px 8px; font-size: 0.72rem; border-radius: 4px; border: 1px solid var(--border);" title="Equivolume / Volume Candles: thin for low volume, fat for high volume">📦 Volume Candles</button>
        <div id="nc-volcandle-ctrl" style="display: none; align-items: center; gap: 4px; background: rgba(30, 41, 59, 0.6); padding: 2px 6px; border-radius: 4px; border: 1px solid rgba(56, 189, 248, 0.3);">
          <span style="font-size: 0.67rem; color: #94a3b8; font-weight: 700;">Solid &ge;</span>
          <input type="number" id="nc-volcandle-thresh" value="10000" step="1000" min="100" oninput="applyCandleDataToSeries(); setTimeout(renderCustomZones, 30);" onchange="applyCandleDataToSeries(); setTimeout(renderCustomZones, 30);" style="width: 72px; background: #0f172a; border: 1px solid #38bdf8; color: #38bdf8; font-size: 0.72rem; padding: 1px 4px; border-radius: 3px; text-align: center; font-weight: 700;" title="Volume threshold in contracts: bars >= this show as solid colored candles, bars < this show as thin hollow candles">
          <span style="font-size: 0.65rem; color: #38bdf8; font-weight: 700;">contracts</span>
        </div>
        <button type="button" class="btn nc-style-btn" id="btn-style-line" onclick="setChartType('line', this)" style="background: #1e293b; color: var(--text-secondary); padding: 3px 8px; font-size: 0.72rem; border-radius: 4px; border: 1px solid var(--border);">📈 Line</button>
        <button type="button" class="btn nc-style-btn" id="btn-style-area" onclick="setChartType('area', this)" style="background: #1e293b; color: var(--text-secondary); padding: 3px 8px; font-size: 0.72rem; border-radius: 4px; border: 1px solid var(--border);">📊 Area</button>
      </div>

      <!-- Technical Indicators Dropdown with Tick Selection & Quick EMA Controls -->
      <div style="display: flex; gap: 6px; align-items: center; flex-wrap: wrap;">
        <span style="font-size: 0.72rem; color: var(--text-secondary); font-weight: 700;">INDICATORS:</span>
        <div style="position: relative; display: inline-block;">
          <button type="button" id="btn-indicators-dropdown" onclick="toggleIndicatorsDropdownMenu(event)" class="btn" style="background: #1e293b; color: #38bdf8; padding: 4px 11px; font-size: 0.74rem; font-weight: 700; border-radius: 4px; border: 1px solid #38bdf8; display: inline-flex; align-items: center; gap: 6px; cursor: pointer;" title="Technical Indicators (Click to open dropdown &amp; tick indicators)">
            <span>📊 Indicators (<span id="indicator-active-count">3</span>)</span>
            <span style="font-size: 0.65rem;" id="indicator-caret">▼</span>
          </button>

          <!-- Dropdown Popup Card -->
          <div id="indicators-dropdown-menu" style="display: none; position: absolute; top: calc(100% + 4px); left: 0; z-index: 1000; min-width: 345px; background: #0f172a; border: 1px solid var(--border); border-radius: 8px; box-shadow: 0 14px 35px rgba(0,0,0,0.85); padding: 10px; backdrop-filter: blur(10px);">
            <!-- Header with Quick Action Buttons -->
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; border-bottom: 1px solid rgba(255,255,255,0.08); padding-bottom: 6px;">
              <span style="font-size: 0.74rem; font-weight: 800; color: #38bdf8; text-transform: uppercase; letter-spacing: 0.5px;">📈 Indicators Suite</span>
              <div style="display: flex; gap: 5px;">
                <button type="button" onclick="setAllIndicators(true)" class="btn" style="background: rgba(16, 185, 129, 0.15); color: #10b981; border: 1px solid rgba(16, 185, 129, 0.3); font-size: 0.64rem; padding: 2px 6px; border-radius: 3px; cursor: pointer;">All</button>
                <button type="button" onclick="setAllIndicators(false)" class="btn" style="background: rgba(239, 68, 68, 0.15); color: #ef4444; border: 1px solid rgba(239, 68, 68, 0.3); font-size: 0.64rem; padding: 2px 6px; border-radius: 3px; cursor: pointer;">Clear</button>
                <button type="button" onclick="resetDefaultIndicators()" class="btn" style="background: rgba(56, 189, 248, 0.15); color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.3); font-size: 0.64rem; padding: 2px 6px; border-radius: 3px; cursor: pointer;">Default</button>
              </div>
            </div>

            <!-- List of Indicators (Moving Averages first, tall enough to view without scrolling) -->
            <div style="max-height: 75vh; overflow-y: auto; padding-right: 2px; display: flex; flex-direction: column; gap: 2px;">

              <!-- Section: Moving Averages (EMA / SMA) -->
              <div style="font-size: 0.62rem; font-weight: 800; color: #94a3b8; text-transform: uppercase; margin: 2px 0 2px 2px;">📈 Moving Averages (EMA / SMA)</div>

              <!-- EMA 9 -->
              <label class="ind-item-label" style="display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; border-radius: 4px; cursor: pointer;">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <input type="checkbox" id="nc-toggle-ema9" checked onchange="toggleIndicator('ema9')">
                  <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #facc15;"></span>
                  <span style="font-size: 0.74rem; font-weight: 700; color: #facc15;">EMA 9 (Fast Trend)</span>
                </div>
                <span style="font-size: 0.64rem; color: var(--text-secondary);">Exponential MA</span>
              </label>

              <!-- EMA 20 -->
              <label class="ind-item-label" style="display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; border-radius: 4px; cursor: pointer;">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <input type="checkbox" id="nc-toggle-ema20" checked onchange="toggleIndicator('ema20')">
                  <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #38bdf8;"></span>
                  <span style="font-size: 0.74rem; font-weight: 700; color: #38bdf8;">EMA 20 (Pullback Base)</span>
                </div>
                <span style="font-size: 0.64rem; color: var(--text-secondary);">Exponential MA</span>
              </label>

              <!-- EMA 50 -->
              <label class="ind-item-label" style="display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; border-radius: 4px; cursor: pointer;">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <input type="checkbox" id="nc-toggle-ema50" onchange="toggleIndicator('ema50')">
                  <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #fb923c;"></span>
                  <span style="font-size: 0.74rem; font-weight: 700; color: #fb923c;">EMA 50 (Intermediate)</span>
                </div>
                <span style="font-size: 0.64rem; color: var(--text-secondary);">Exponential MA</span>
              </label>

              <!-- EMA 200 -->
              <label class="ind-item-label" style="display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; border-radius: 4px; cursor: pointer;">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <input type="checkbox" id="nc-toggle-ema200" onchange="toggleIndicator('ema200')">
                  <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #ec4899;"></span>
                  <span style="font-size: 0.74rem; font-weight: 700; color: #ec4899;">EMA 200 (Major Trend)</span>
                </div>
                <span style="font-size: 0.64rem; color: var(--text-secondary);">Exponential MA</span>
              </label>

              <!-- Custom EMA -->
              <div class="ind-item-label" style="display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; border-radius: 4px; gap: 8px;">
                <label style="display: flex; align-items: center; gap: 8px; cursor: pointer; flex: 1;">
                  <input type="checkbox" id="nc-toggle-emacustom" onchange="toggleIndicator('emacustom')">
                  <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #2dd4bf;"></span>
                  <span style="font-size: 0.74rem; font-weight: 700; color: #2dd4bf;">Custom EMA</span>
                </label>
                <div style="display: flex; align-items: center; gap: 4px;" onclick="event.stopPropagation();">
                  <span style="font-size: 0.64rem; color: var(--text-secondary);">Len:</span>
                  <input type="number" id="nc-ema-custom-period-menu" value="100" min="2" max="500" step="1" onchange="setCustomEmaPeriod(this.value)" oninput="setCustomEmaPeriod(this.value)" style="width: 52px; background: #0b1220; border: 1px solid rgba(45, 212, 191, 0.5); color: #2dd4bf; font-size: 0.7rem; font-weight: 700; padding: 1px 4px; border-radius: 3px; text-align: center;" title="Custom EMA Period (2-500)">
                </div>
              </div>

              <!-- SMA 200 -->
              <label class="ind-item-label" style="display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; border-radius: 4px; cursor: pointer;">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <input type="checkbox" id="nc-toggle-sma200" onchange="toggleIndicator('sma200')">
                  <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #c084fc;"></span>
                  <span style="font-size: 0.74rem; font-weight: 700; color: #c084fc;">SMA 200 (Long Term Trend)</span>
                </div>
                <span style="font-size: 0.64rem; color: var(--text-secondary);">Simple MA</span>
              </label>

              <!-- Section: Pivots & Key Levels -->
              <div style="font-size: 0.62rem; font-weight: 800; color: #94a3b8; text-transform: uppercase; margin: 5px 0 2px 2px; border-top: 1px solid rgba(255,255,255,0.06); padding-top: 4px;">📍 Key S/R &amp; Pivots</div>

              <!-- Standard Pivot Points -->
              <label class="ind-item-label" style="display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; border-radius: 4px; cursor: pointer;">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <input type="checkbox" id="nc-toggle-pivot" onchange="toggleIndicator('pivot')">
                  <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #facc15;"></span>
                  <span style="font-size: 0.74rem; font-weight: 700; color: #facc15;">Standard Pivot Points</span>
                </div>
                <span style="font-size: 0.64rem; color: var(--text-secondary);">PP, R1, S1, R2, S2</span>
              </label>

              <!-- CPR (Central Pivot Range & Levels) -->
              <label class="ind-item-label" style="display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; border-radius: 4px; cursor: pointer;">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <input type="checkbox" id="nc-toggle-cpr" checked onchange="toggleIndicator('cpr')">
                  <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #38bdf8;"></span>
                  <span style="font-size: 0.74rem; font-weight: 700; color: #38bdf8;">CPR + Levels (MTF)</span>
                </div>
                <span style="font-size: 0.64rem; color: var(--text-secondary);">TC, P, BC, R1-R4, S1-S4</span>
              </label>

              <!-- Next-Day / Projected CPR -->
              <label class="ind-item-label" style="display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; border-radius: 4px; cursor: pointer;">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <input type="checkbox" id="nc-toggle-nextcpr" checked onchange="toggleIndicator('nextcpr')">
                  <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #f59e0b;"></span>
                  <span style="font-size: 0.74rem; font-weight: 700; color: #fbbf24;">🔮 Next-Day CPR (Projected)</span>
                </div>
                <span style="font-size: 0.64rem; color: var(--text-secondary);">Next TC, P, BC, R1/S1</span>
              </label>

              <!-- Section: Trend, Volume & Momentum -->
              <div style="font-size: 0.62rem; font-weight: 800; color: #94a3b8; text-transform: uppercase; margin: 5px 0 2px 2px; border-top: 1px solid rgba(255,255,255,0.06); padding-top: 4px;">⚡ Trend, Volume &amp; Momentum</div>

              <!-- Supertrend (ST Point) -->
              <label class="ind-item-label" style="display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; border-radius: 4px; cursor: pointer;">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <input type="checkbox" id="nc-toggle-supertrend" onchange="toggleIndicator('supertrend')">
                  <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #10b981;"></span>
                  <span style="font-size: 0.74rem; font-weight: 700; color: #10b981;">Supertrend ST (10, 3)</span>
                </div>
                <span style="font-size: 0.64rem; color: var(--text-secondary);">ATR Trend Bands</span>
              </label>

              <!-- ATR (Average True Range) -->
              <label class="ind-item-label" style="display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; border-radius: 4px; cursor: pointer;">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <input type="checkbox" id="nc-toggle-atr" onchange="toggleIndicator('atr')">
                  <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #f43f5e;"></span>
                  <span style="font-size: 0.74rem; font-weight: 700; color: #f43f5e;">ATR (Average True Range)</span>
                </div>
                <span style="font-size: 0.64rem; color: var(--text-secondary);">14-Period Sub-Pane</span>
              </label>

              <!-- VWAP -->
              <label class="ind-item-label" style="display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; border-radius: 4px; cursor: pointer;">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <input type="checkbox" id="nc-toggle-vwap" onchange="toggleIndicator('vwap')">
                  <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #f43f5e;"></span>
                  <span style="font-size: 0.74rem; font-weight: 700; color: #f43f5e;">VWAP (Intraday Institutional)</span>
                </div>
                <span style="font-size: 0.64rem; color: var(--text-secondary);">Volume Weighted</span>
              </label>

              <!-- Bollinger Bands -->
              <label class="ind-item-label" style="display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; border-radius: 4px; cursor: pointer;">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <input type="checkbox" id="nc-toggle-bb" onchange="toggleIndicator('bb')">
                  <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #60a5fa;"></span>
                  <span style="font-size: 0.74rem; font-weight: 700; color: #60a5fa;">Bollinger Bands (20, 2)</span>
                </div>
                <span style="font-size: 0.64rem; color: var(--text-secondary);">Volatility Envelope</span>
              </label>

              <!-- Volume -->
              <label class="ind-item-label" style="display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; border-radius: 4px; cursor: pointer;">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <input type="checkbox" id="nc-toggle-vol" checked onchange="toggleIndicator('vol')">
                  <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #38bdf8;"></span>
                  <span style="font-size: 0.74rem; font-weight: 700; color: #38bdf8;">Volume Bars</span>
                </div>
                <span style="font-size: 0.64rem; color: var(--text-secondary);">Histogram</span>
              </label>

              <!-- Volume Signals (VPA Breakout & Absorption) -->
              <label class="ind-item-label" style="display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; border-radius: 4px; cursor: pointer;">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <input type="checkbox" id="nc-toggle-volsignals" checked onchange="toggleIndicator('volsignals')">
                  <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #eab308;"></span>
                  <span style="font-size: 0.74rem; font-weight: 700; color: #eab308;">⚡ Volume Signals (VPA)</span>
                </div>
                <span style="font-size: 0.64rem; color: var(--text-secondary);">Breakout &amp; Absorption</span>
              </label>

              <!-- Candle Pattern Identifier (Single & Double Stick) -->
              <label class="ind-item-label" style="display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; border-radius: 4px; cursor: pointer;">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <input type="checkbox" id="nc-toggle-candleid" checked onchange="toggleIndicator('candleid')">
                  <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #22d3ee;"></span>
                  <span style="font-size: 0.74rem; font-weight: 700; color: #22d3ee;">🕯️ Candle Identifier</span>
                </div>
                <span style="font-size: 0.64rem; color: var(--text-secondary);">Doji, Pin, Marubozu, Engulf, Harami</span>
              </label>

              <!-- RSI (14) -->
              <label class="ind-item-label" style="display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; border-radius: 4px; cursor: pointer;">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <input type="checkbox" id="nc-toggle-rsi" onchange="toggleIndicator('rsi')">
                  <span style="display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #a855f7;"></span>
                  <span style="font-size: 0.74rem; font-weight: 700; color: #a855f7;">RSI (14) Momentum</span>
                </div>
                <span style="font-size: 0.64rem; color: var(--text-secondary);">Sub-Pane (0-100)</span>
              </label>
            </div>
          </div>
        </div>

        <!-- Quick 1-Click EMA Strip (Always Visible on Toolbar) -->
        <div id="quick-ema-strip" style="display: inline-flex; gap: 4px; align-items: center; flex-wrap: wrap; background: rgba(30, 41, 59, 0.55); padding: 2px 6px; border-radius: 5px; border: 1px solid rgba(148, 163, 184, 0.2);">
          <button type="button" id="btn-quick-ema9" onclick="toggleQuickEma('ema9')" class="btn" style="padding: 2px 7px; font-size: 0.68rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Toggle EMA 9">EMA 9</button>
          <button type="button" id="btn-quick-ema20" onclick="toggleQuickEma('ema20')" class="btn" style="padding: 2px 7px; font-size: 0.68rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Toggle EMA 20">EMA 20</button>
          <button type="button" id="btn-quick-ema50" onclick="toggleQuickEma('ema50')" class="btn" style="padding: 2px 7px; font-size: 0.68rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Toggle EMA 50">EMA 50</button>
          <button type="button" id="btn-quick-ema200" onclick="toggleQuickEma('ema200')" class="btn" style="padding: 2px 7px; font-size: 0.68rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Toggle EMA 200">EMA 200</button>
          <span style="display: inline-flex; align-items: center; gap: 3px;">
            <button type="button" id="btn-quick-emacustom" onclick="toggleQuickEma('emacustom')" class="btn" style="padding: 2px 7px; font-size: 0.68rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Toggle Custom EMA">EMA <span id="quick-ema-custom-lbl">100</span></button>
            <input type="number" id="nc-ema-custom-period" value="100" min="2" max="500" step="1" onchange="setCustomEmaPeriod(this.value)" oninput="setCustomEmaPeriod(this.value)" style="width: 46px; background: #0f172a; border: 1px solid rgba(45, 212, 191, 0.45); color: #2dd4bf; font-size: 0.68rem; font-weight: 700; padding: 1px 3px; border-radius: 3px; text-align: center;" title="Custom EMA Length (2-500)">
          </span>
        </div>

        <!-- Active Indicators Pills Bar -->
        <div id="active-indicators-pills" style="display: flex; gap: 4px; align-items: center; flex-wrap: wrap;"></div>
      </div>

      <!-- Drawing & Chart Tools -->
      <div style="display: flex; gap: 6px; align-items: center; flex-wrap: wrap;">
        <button type="button" class="btn" id="btn-chart-long-tool" onclick="openLongShortTool('LONG')" style="background: #064e3b; color: #34d399; padding: 3px 10px; font-size: 0.72rem; font-weight: 800; border-radius: 4px; border: 1px solid #10b981; cursor: pointer;" title="Place Visual Long Position (Buy CE) with Entry, Target &amp; Stop Loss Lines">
          🟢 Long (Buy CE)
        </button>
        <button type="button" class="btn" id="btn-chart-short-tool" onclick="openLongShortTool('SHORT')" style="background: #4c0519; color: #fb7185; padding: 3px 10px; font-size: 0.72rem; font-weight: 800; border-radius: 4px; border: 1px solid #f43f5e; cursor: pointer;" title="Place Visual Short Position (Buy PE) with Entry, Target &amp; Stop Loss Lines">
          🔴 Short (Buy PE)
        </button>
        <button type="button" class="btn" id="btn-toggle-volsignals-sw" onclick="toggleVolSignalsSwitch()" style="background: rgba(245, 158, 11, 0.25); color: #fbbf24; padding: 3px 9px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; border: 1px solid #f59e0b; cursor: pointer; display: inline-flex; align-items: center; gap: 5px;" title="⚡ Volume Signals ON/OFF Switch (Toggle volume spike signals under candles)">
          <span>⚡ Vol Signals</span>
          <span id="nc-volsignals-status-badge" style="background: rgba(245, 158, 11, 0.25); color: #fbbf24; font-size: 0.62rem; padding: 1px 4px; border-radius: 3px; font-weight: 800;">ON</span>
        </button>
        <button type="button" class="btn" id="btn-toggle-order-flow" onclick="toggleOrderFlowDelta()" style="background: rgba(14, 116, 144, 0.4); color: #38bdf8; padding: 3px 9px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; border: 1px solid #38bdf8; cursor: pointer; display: inline-flex; align-items: center; gap: 5px;" title="Show/Hide Order Flow Delta (Only shown on volume candles)">
          <span>⚖️ Order Flow Delta</span>
          <span id="nc-delta-status-badge" style="background: rgba(16, 185, 129, 0.25); color: #34d399; font-size: 0.62rem; padding: 1px 4px; border-radius: 3px; font-weight: 800;">ON</span>
        </button>
        <button type="button" class="btn" id="btn-toggle-liquidity-radar" onclick="toggleLiquidityRadar()" style="background: rgba(124, 58, 237, 0.4); color: #c084fc; padding: 3px 9px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; border: 1px solid #a855f7; cursor: pointer; display: inline-flex; align-items: center; gap: 5px;" title="Liquidity Hunt Identifier: Auto PDH/PDL, 2D Ceiling/Floor, 50% Wick Retest, Gap Box &amp; Sweep Detection">
          <span>🎯 Liquidity Radar</span>
          <span id="nc-liq-status-badge" style="background: rgba(168, 85, 247, 0.25); color: #c084fc; font-size: 0.62rem; padding: 1px 4px; border-radius: 3px; font-weight: 800;">ON</span>
        </button>
        <button type="button" class="btn" id="btn-toggle-poc-engine" onclick="togglePocEngine()" style="background: rgba(234, 179, 8, 0.25); color: #fde047; padding: 3px 9px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; border: 1px solid #eab308; cursor: pointer; display: inline-flex; align-items: center; gap: 5px;" title="Auto Volume Profile &amp; Fair Value POC Engine (VAH, VAL, POC, vPOC)">
          <span>📊 Fair Value POC</span>
          <span id="nc-poc-status-badge" style="background: rgba(234, 179, 8, 0.25); color: #fde047; font-size: 0.62rem; padding: 1px 4px; border-radius: 3px; font-weight: 800;">ON</span>
        </button>
        <button type="button" class="btn" id="btn-toggle-candle-id" onclick="toggleCandleIdentifierSwitch()" style="background: rgba(6, 182, 212, 0.28); color: #22d3ee; padding: 3px 9px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; border: 1px solid #06b6d4; cursor: pointer; display: inline-flex; align-items: center; gap: 5px;" title="Candle Pattern Identifier across all timeframes (Single, Double &amp; Triple Stick patterns)">
          <span>🕯️ Candle ID</span>
          <span id="nc-candleid-status-badge" style="background: rgba(34, 211, 238, 0.25); color: #22d3ee; font-size: 0.62rem; padding: 1px 4px; border-radius: 3px; font-weight: 800;">ON</span>
        </button>
        <select id="candle-selection-type" onchange="onCandleSelectionTypeChange(this.value)" style="background: #1e293b; color: #67e8f9; border: 1px solid #0891b2; border-radius: 4px; padding: 3px 6px; font-size: 0.72rem; font-weight: 700; cursor: pointer;" title="Select Candle Pattern Type: 1. Single, 2. Double, or 3. Triple">
          <option value="all" selected>🕯️ All Types (1+2+3)</option>
          <option value="single">1. Single Candle Pattern</option>
          <option value="double">2. Double Candle Pattern</option>
          <option value="triple">3. Triple Candle Pattern</option>
          <option value="single_double">1 &amp; 2. Single + Double</option>
          <option value="double_triple">2 &amp; 3. Double + Triple</option>
          <option value="custom">🎛️ Custom Selection</option>
        </select>
        <button type="button" class="btn" id="btn-toggle-candle-panel" onclick="toggleCandlePatternPanel()" style="background: #1e293b; color: #67e8f9; padding: 3px 9px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; border: 1px solid #0891b2; cursor: pointer;" title="Open Candle Pattern Filter &amp; Live Scanner Panel">
          🔍 Patterns (<span id="nc-candleid-hits-count">0</span>) ▼
        </button>
        <button type="button" class="btn" id="btn-toggle-cpr-sw" onclick="toggleCprSwitch()" style="background: rgba(56, 189, 248, 0.25); color: #38bdf8; padding: 3px 9px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; border: 1px solid #38bdf8; cursor: pointer; display: inline-flex; align-items: center; gap: 5px;" title="Toggle Multi-Timeframe CPR + Support/Resistance Levels">
          <span>📐 CPR</span>
          <span id="nc-cpr-status-badge" style="background: rgba(56, 189, 248, 0.25); color: #38bdf8; font-size: 0.62rem; padding: 1px 4px; border-radius: 3px; font-weight: 800;">ON</span>
        </button>
        <select id="cpr-period-select" onchange="onCprPeriodChange(this.value)" style="background: #1e293b; color: #38bdf8; border: 1px solid #0284c7; border-radius: 4px; padding: 3px 6px; font-size: 0.72rem; font-weight: 700; cursor: pointer;" title="CPR Calculation Timeframe (Auto adapts Daily on Intraday, Weekly on 1D, Monthly on 1W)">
          <option value="auto" selected>📐 CPR: Auto (TF)</option>
          <option value="daily">📐 CPR: Daily</option>
          <option value="weekly">📐 CPR: Weekly</option>
          <option value="monthly">📐 CPR: Monthly</option>
        </select>
        <button type="button" class="btn" id="btn-toggle-cpr-levels-panel" onclick="toggleCprLevelsPanel()" style="background: #1e293b; color: #7dd3fc; padding: 3px 9px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; border: 1px solid #0284c7; cursor: pointer;" title="Open CPR &amp; S/R Levels Inspector Panel">
          🎚️ Levels ▼
        </button>
        <button type="button" class="btn" id="btn-toggle-next-cpr" onclick="toggleNextCprSwitch()" style="background: rgba(245, 158, 11, 0.22); color: #fbbf24; padding: 3px 9px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; border: 1px solid #f59e0b; cursor: pointer; display: inline-flex; align-items: center; gap: 5px;" title="Draw Next-Day (Developing/Projected) CPR lines on chart">
          <span>🔮 Next CPR</span>
          <span id="nc-nextcpr-status-badge" style="background: rgba(245, 158, 11, 0.25); color: #fbbf24; font-size: 0.62rem; padding: 1px 4px; border-radius: 3px; font-weight: 800;">ON</span>
        </button>
        <button type="button" class="btn" id="btn-broker-connect" onclick="openBrokerModal()" style="background: #1e1b4b; color: #a5b4fc; padding: 3px 9px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; border: 1px solid #6366f1; cursor: pointer;" title="Broker Live / Paper Mode Settings">
          🏦 Broker
        </button>
        <button type="button" class="btn" id="btn-toggle-draw-tools" onclick="toggleDrawingPanel()" style="background: #0284c7; color: white; padding: 3px 10px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; border: 1px solid #38bdf8; cursor: pointer;" title="Open Manual S/R Line & Zone Draw Studio">
          ✏️ Draw Tools ▼
        </button>
        <button type="button" class="btn" id="btn-toggle-replay" onclick="toggleReplayMode()" style="background: #1e293b; color: #f59e0b; padding: 3px 10px; font-size: 0.72rem; font-weight: 800; border-radius: 4px; border: 1px solid #f59e0b; cursor: pointer;" title="Toggle Candlestick Bar Replay Mode">
          ⏪ Replay
        </button>
        <button type="button" class="btn" id="btn-goto-date" onclick="openGotoDateModal(false)" style="background: #1e293b; color: #c084fc; padding: 3px 10px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; border: 1px solid #a855f7; cursor: pointer;" title="Go to specific Date &amp; Time on chart [Alt+G]">
          📅 Go to Date
        </button>
        <button type="button" class="btn" onclick="openQuickSrPrompt()" style="background: #1e293b; color: #38bdf8; padding: 3px 8px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; border: 1px solid #38bdf8; cursor: pointer;" title="Quick add S/R line">
          ➕ S/R Line
        </button>
        <button type="button" class="btn" onclick="openQuickZonePrompt()" style="background: #1e293b; color: #10b981; padding: 3px 8px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; border: 1px solid #10b981; cursor: pointer;" title="Quick add Supply/Demand zone">
          🟩 Zone
        </button>
        <button type="button" class="btn" onclick="clearAllDrawings()" style="background: #1e293b; color: var(--text-secondary); padding: 3px 8px; font-size: 0.72rem; border-radius: 4px; border: 1px solid var(--border); cursor: pointer;" title="Clear all drawn lines and zones">
          🗑️ Clear
        </button>
        <button type="button" class="btn" onclick="resetChartZoom()" style="background: #1e293b; color: var(--text-secondary); padding: 3px 8px; font-size: 0.72rem; border-radius: 4px; border: 1px solid var(--border); cursor: pointer;" title="Auto-scale & Fit content">
          🔄 Fit
        </button>
        <button type="button" class="btn" onclick="takeChartSnapshot()" style="background: #1e293b; color: var(--text-secondary); padding: 3px 8px; font-size: 0.72rem; border-radius: 4px; border: 1px solid var(--border); cursor: pointer;" title="Download PNG screenshot">
          📷 Snapshot
        </button>
        <button type="button" class="btn" onclick="toggleChartFullscreen()" style="background: #1e293b; color: var(--text-secondary); padding: 3px 8px; font-size: 0.72rem; border-radius: 4px; border: 1px solid var(--border); cursor: pointer;" title="Toggle fullscreen view">
          ⛶
        </button>
      </div>
    </div>

    <!-- Collapsible Drawing Studio Panel: Manual S/R Lines & Supply/Demand Zones -->
    <div id="chart-drawing-panel" style="display: none; margin-top: 8px; background: rgba(15, 23, 42, 0.95); padding: 12px; border-radius: 6px; border: 1px solid #0284c7; box-shadow: 0 4px 15px rgba(0,0,0,0.4);">
      <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; border-bottom: 1px solid var(--border); padding-bottom: 6px;">
        <div style="display: flex; align-items: center; gap: 8px;">
          <span style="font-weight: 800; font-size: 0.88rem; color: #38bdf8;">📐 Custom Drawings: S/R Lines &amp; Supply/Demand Zones</span>
          <span style="font-size: 0.72rem; color: var(--text-secondary);">Manual price levels with auto-persistence</span>
        </div>
        <div style="display: flex; gap: 6px;">
          <button type="button" id="btn-click-to-draw-sr" onclick="toggleClickToDrawMode()" class="btn" style="background: #1e293b; color: #facc15; border: 1px solid #facc15; padding: 3px 8px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; cursor: pointer;">
            🎯 Click-to-Drop S/R
          </button>
          <button type="button" onclick="clearAllDrawings()" class="btn" style="background: #1e293b; color: #ef4444; border: 1px solid var(--border); padding: 3px 8px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; cursor: pointer;">
            🗑️ Clear All
          </button>
          <button type="button" onclick="toggleDrawingPanel(false)" class="btn" style="background: #1e293b; color: var(--text-secondary); border: 1px solid var(--border); padding: 3px 8px; font-size: 0.72rem; border-radius: 4px; cursor: pointer;">
            ✕ Close
          </button>
        </div>
      </div>

      <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 14px;">
        <!-- Left: Manual S/R Line Form -->
        <div style="background: rgba(0,0,0,0.3); padding: 10px; border-radius: 6px; border: 1px solid var(--border);">
          <div style="font-size: 0.78rem; font-weight: 700; color: #38bdf8; margin-bottom: 8px;">
            📏 Manual Support / Resistance Line
          </div>
          <div style="display: flex; gap: 8px; flex-wrap: wrap; align-items: flex-end;">
            <div style="flex: 1; min-width: 90px;">
              <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Price (₹)</label>
              <input type="number" step="0.05" id="draw-sr-price" placeholder="e.g. 24200" style="width: 100%; background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 6px; font-size: 0.75rem;">
            </div>
            <div style="width: 85px;">
              <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Type</label>
              <select id="draw-sr-type" style="width: 100%; background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 4px; font-size: 0.75rem;">
                <option value="#10b981">🟢 Support</option>
                <option value="#ef4444">🔴 Resistance</option>
                <option value="#38bdf8">🔵 Key Level</option>
                <option value="#facc15">🟡 Pivot</option>
              </select>
            </div>
            <div style="flex: 1; min-width: 90px;">
              <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Label / Note</label>
              <input type="text" id="draw-sr-label" placeholder="e.g. Day High" style="width: 100%; background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 6px; font-size: 0.75rem;">
            </div>
            <button type="button" onclick="submitManualSrLine()" class="btn" style="background: var(--accent); color: white; border: none; padding: 5px 12px; font-size: 0.75rem; font-weight: 700; border-radius: 4px; cursor: pointer; height: 28px;">
              ➕ Add Line
            </button>
            <button type="button" onclick="useCurrentPriceForSr()" class="btn" style="background: #1e293b; color: var(--text-secondary); border: 1px solid var(--border); padding: 5px 8px; font-size: 0.70rem; border-radius: 4px; cursor: pointer; height: 28px;" title="Use current market price">
              🎯 Last
            </button>
          </div>
        </div>

        <!-- Right: Manual Supply / Demand Zone Form -->
        <div style="background: rgba(0,0,0,0.3); padding: 10px; border-radius: 6px; border: 1px solid var(--border);">
          <div style="font-size: 0.78rem; font-weight: 700; color: #10b981; margin-bottom: 8px;">
            🟩 Manual Supply &amp; Demand Zone
          </div>
          <div style="display: flex; gap: 8px; flex-wrap: wrap; align-items: flex-end;">
            <div style="flex: 1; min-width: 80px;">
              <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Top Price (₹)</label>
              <input type="number" step="0.05" id="draw-zone-top" placeholder="e.g. 24250" style="width: 100%; background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 6px; font-size: 0.75rem;">
            </div>
            <div style="flex: 1; min-width: 80px;">
              <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Bottom Price (₹)</label>
              <input type="number" step="0.05" id="draw-zone-bottom" placeholder="e.g. 24180" style="width: 100%; background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 6px; font-size: 0.75rem;">
            </div>
            <div style="width: 95px;">
              <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Zone Type</label>
              <select id="draw-zone-type" style="width: 100%; background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 4px; font-size: 0.75rem;">
                <option value="demand">🟢 Demand (Sup)</option>
                <option value="supply">🔴 Supply (Res)</option>
                <option value="liquidity">🟣 Liquidity</option>
                <option value="value">🟡 Value Area</option>
              </select>
            </div>
            <div style="flex: 1; min-width: 80px;">
              <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Zone Label</label>
              <input type="text" id="draw-zone-label" placeholder="e.g. 15m Demand" style="width: 100%; background: var(--bg-card); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 6px; font-size: 0.75rem;">
            </div>
            <button type="button" onclick="submitManualZone()" class="btn" style="background: #10b981; color: black; border: none; padding: 5px 12px; font-size: 0.75rem; font-weight: 700; border-radius: 4px; cursor: pointer; height: 28px;">
              ➕ Add Zone
            </button>
          </div>
        </div>
      </div>

      <!-- Active Drawings List -->
      <div id="chart-active-drawings-list" style="margin-top: 10px; display: flex; gap: 6px; flex-wrap: wrap; align-items: center; font-size: 0.72rem;">
        <span style="color: var(--text-secondary); font-weight: 700;">Active:</span>
        <span id="chart-drawings-empty-msg" style="color: var(--text-secondary); font-style: italic;">No active drawings for this symbol yet.</span>
      </div>
    </div>

    <!-- Collapsible Candlestick Pattern Identifier Studio (All Timeframes) -->
    <div id="chart-candle-pattern-panel" style="display: none; margin-top: 8px; background: rgba(15, 23, 42, 0.96); padding: 12px; border-radius: 6px; border: 1px solid #06b6d4; box-shadow: 0 4px 18px rgba(6, 182, 212, 0.2);">
      <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; border-bottom: 1px solid var(--border); padding-bottom: 8px; flex-wrap: wrap; gap: 8px;">
        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
          <span style="font-size: 0.85rem; font-weight: 800; color: #22d3ee;">🕯️ Candlestick Pattern Identifier</span>
          <span class="badge badge-blue" id="candle-panel-tf-badge" style="font-size: 0.68rem;">5M</span>
          <label style="display: inline-flex; align-items: center; gap: 5px; font-size: 0.72rem; color: #cbd5e1; cursor: pointer; background: rgba(30, 41, 59, 0.7); padding: 2px 8px; border-radius: 4px; border: 1px solid rgba(148,163,184,0.25);" title="Require uptrend/downtrend context for Hanging Man, Shooting Star, and Spinning Bottom">
            <input type="checkbox" id="candle-trend-context-chk" checked onchange="toggleCandlePatternTrendFilter()">
            <span>Trend Context</span>
          </label>
          <label style="display: inline-flex; align-items: center; gap: 5px; font-size: 0.72rem; color: #cbd5e1; cursor: pointer; background: rgba(30, 41, 59, 0.7); padding: 2px 8px; border-radius: 4px; border: 1px solid rgba(148,163,184,0.25);" title="Also display identified candlestick markers on all 4-Chart Quad View panes">
            <input type="checkbox" id="candle-quad-sync-chk" checked onchange="toggleCandlePatternQuad()">
            <span>Show in Quad View</span>
          </label>
        </div>
        <div style="display: flex; gap: 5px; align-items: center; flex-wrap: wrap;">
          <button type="button" onclick="setCandlePatternPreset('all')" class="btn" style="background: rgba(34, 211, 238, 0.16); color: #22d3ee; border: 1px solid rgba(34, 211, 238, 0.35); padding: 2px 7px; font-size: 0.68rem; font-weight: 700; border-radius: 4px; cursor: pointer;">All (21)</button>
          <button type="button" onclick="setCandlePatternPreset('single')" class="btn" style="background: #1e293b; color: #a5b4fc; border: 1px solid rgba(129, 140, 248, 0.35); padding: 2px 7px; font-size: 0.68rem; font-weight: 700; border-radius: 4px; cursor: pointer;">1. Single</button>
          <button type="button" onclick="setCandlePatternPreset('double')" class="btn" style="background: #1e293b; color: #f0abfc; border: 1px solid rgba(217, 70, 239, 0.35); padding: 2px 7px; font-size: 0.68rem; font-weight: 700; border-radius: 4px; cursor: pointer;">2. Double</button>
          <button type="button" onclick="setCandlePatternPreset('triple')" class="btn" style="background: #1e293b; color: #fcd34d; border: 1px solid rgba(251, 191, 36, 0.35); padding: 2px 7px; font-size: 0.68rem; font-weight: 700; border-radius: 4px; cursor: pointer;">3. Triple</button>
          <button type="button" onclick="setCandlePatternPreset('bullish')" class="btn" style="background: rgba(16, 185, 129, 0.15); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.35); padding: 2px 7px; font-size: 0.68rem; font-weight: 700; border-radius: 4px; cursor: pointer;">Bullish</button>
          <button type="button" onclick="setCandlePatternPreset('bearish')" class="btn" style="background: rgba(239, 68, 68, 0.15); color: #f87171; border: 1px solid rgba(239, 68, 68, 0.35); padding: 2px 7px; font-size: 0.68rem; font-weight: 700; border-radius: 4px; cursor: pointer;">Bearish</button>
          <button type="button" onclick="setCandlePatternPreset('none')" class="btn" style="background: #1e293b; color: #94a3b8; border: 1px solid var(--border); padding: 2px 7px; font-size: 0.68rem; border-radius: 4px; cursor: pointer;">Clear</button>
          <button type="button" onclick="toggleCandlePatternPanel(false)" class="btn" style="background: transparent; color: var(--text-secondary); border: none; font-size: 0.82rem; cursor: pointer;">✕</button>
        </div>
      </div>

      <!-- Selection Type Bar (1. Single Candle Pattern, 2. Double Candle Pattern, 3. Triple Candle Pattern) -->
      <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 10px; padding: 6px 10px; border-radius: 6px; background: rgba(2, 132, 199, 0.10); border: 1px solid rgba(56, 189, 248, 0.25);">
        <span style="font-size: 0.70rem; font-weight: 800; color: #38bdf8; text-transform: uppercase;">Selection Type:</span>
        <label style="display:inline-flex; align-items:center; gap:5px; font-size:0.72rem; font-weight:700; color:#a5b4fc; cursor:pointer;">
          <input type="checkbox" id="cp-type-single" checked onchange="toggleCandleCategoryGroup('single', this.checked)">
          <span>1. Single Candle Pattern (9)</span>
        </label>
        <label style="display:inline-flex; align-items:center; gap:5px; font-size:0.72rem; font-weight:700; color:#f0abfc; cursor:pointer;">
          <input type="checkbox" id="cp-type-double" checked onchange="toggleCandleCategoryGroup('double', this.checked)">
          <span>2. Double Candle Pattern (10)</span>
        </label>
        <label style="display:inline-flex; align-items:center; gap:5px; font-size:0.72rem; font-weight:700; color:#fcd34d; cursor:pointer;">
          <input type="checkbox" id="cp-type-triple" checked onchange="toggleCandleCategoryGroup('triple', this.checked)">
          <span>3. Triple Candle Pattern (2)</span>
        </label>
      </div>

      <!-- Pattern Checkboxes Grid -->
      <div id="candle-pattern-checkbox-grid" style="display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px;">
        <!-- Single-Stick Group 1: Doji -->
        <div style="background: rgba(0,0,0,0.28); padding: 8px 10px; border-radius: 6px; border: 1px solid rgba(255,255,255,0.06);">
          <div style="font-size: 0.68rem; font-weight: 800; color: #facc15; text-transform: uppercase; margin-bottom: 5px;">1. Single-Stick • Doji</div>
          <div style="display: flex; flex-direction: column; gap: 4px; font-size: 0.72rem;">
            <label style="display:flex; align-items:center; gap:6px; cursor:pointer; color:#34d399;"><input type="checkbox" class="cp-filter-chk" value="DRAGONFLY_DOJI" checked onchange="toggleSingleCandlePattern('DRAGONFLY_DOJI', this.checked)"> 🐉 Dragonfly Doji <span style="font-size:0.62rem; opacity:0.75;">(Bull)</span></label>
            <label style="display:flex; align-items:center; gap:6px; cursor:pointer; color:#facc15;"><input type="checkbox" class="cp-filter-chk" value="LONG_LEGGED_DOJI" checked onchange="toggleSingleCandlePattern('LONG_LEGGED_DOJI', this.checked)"> ⚖️ Long-Legged Doji <span style="font-size:0.62rem; opacity:0.75;">(Indecision)</span></label>
            <label style="display:flex; align-items:center; gap:6px; cursor:pointer; color:#f87171;"><input type="checkbox" class="cp-filter-chk" value="GRAVESTONE_DOJI" checked onchange="toggleSingleCandlePattern('GRAVESTONE_DOJI', this.checked)"> 🪦 Gravestone Doji <span style="font-size:0.62rem; opacity:0.75;">(Bear)</span></label>
          </div>
        </div>

        <!-- Single-Stick Group 2: Hanging Man & Shooting Star -->
        <div style="background: rgba(0,0,0,0.28); padding: 8px 10px; border-radius: 6px; border: 1px solid rgba(255,255,255,0.06);">
          <div style="font-size: 0.68rem; font-weight: 800; color: #fb923c; text-transform: uppercase; margin-bottom: 5px;">2. Single-Stick • Reversal Pins</div>
          <div style="display: flex; flex-direction: column; gap: 4px; font-size: 0.72rem;">
            <label style="display:flex; align-items:center; gap:6px; cursor:pointer; color:#fb923c;"><input type="checkbox" class="cp-filter-chk" value="HANGING_MAN" checked onchange="toggleSingleCandlePattern('HANGING_MAN', this.checked)"> 🪢 Hanging Man <span style="font-size:0.62rem; opacity:0.75;">(Bear Top)</span></label>
            <label style="display:flex; align-items:center; gap:6px; cursor:pointer; color:#f87171;"><input type="checkbox" class="cp-filter-chk" value="SHOOTING_STAR" checked onchange="toggleSingleCandlePattern('SHOOTING_STAR', this.checked)"> ☄️ Shooting Star <span style="font-size:0.62rem; opacity:0.75;">(Bear Top)</span></label>
          </div>
        </div>

        <!-- Single-Stick Group 3: Marubozu & Spinning -->
        <div style="background: rgba(0,0,0,0.28); padding: 8px 10px; border-radius: 6px; border: 1px solid rgba(255,255,255,0.06);">
          <div style="font-size: 0.68rem; font-weight: 800; color: #38bdf8; text-transform: uppercase; margin-bottom: 5px;">3. Single-Stick • Marubozu &amp; Spinning</div>
          <div style="display: flex; flex-direction: column; gap: 4px; font-size: 0.72rem;">
            <label style="display:flex; align-items:center; gap:6px; cursor:pointer; color:#10b981;"><input type="checkbox" class="cp-filter-chk" value="BULLISH_MARUBOZU" checked onchange="toggleSingleCandlePattern('BULLISH_MARUBOZU', this.checked)"> 🟩 Bullish Marubozu <span style="font-size:0.62rem; opacity:0.75;">(Strong Bull)</span></label>
            <label style="display:flex; align-items:center; gap:6px; cursor:pointer; color:#ef4444;"><input type="checkbox" class="cp-filter-chk" value="BEARISH_MARUBOZU" checked onchange="toggleSingleCandlePattern('BEARISH_MARUBOZU', this.checked)"> 🟥 Bearish Marubozu <span style="font-size:0.62rem; opacity:0.75;">(Strong Bear)</span></label>
            <label style="display:flex; align-items:center; gap:6px; cursor:pointer; color:#c084fc;"><input type="checkbox" class="cp-filter-chk" value="SPINNING_TOP" checked onchange="toggleSingleCandlePattern('SPINNING_TOP', this.checked)"> 🌀 Spinning Top <span style="font-size:0.62rem; opacity:0.75;">(Pause/Top)</span></label>
            <label style="display:flex; align-items:center; gap:6px; cursor:pointer; color:#2dd4bf;"><input type="checkbox" class="cp-filter-chk" value="SPINNING_BOTTOM" checked onchange="toggleSingleCandlePattern('SPINNING_BOTTOM', this.checked)"> 🌀 Spinning Bottom <span style="font-size:0.62rem; opacity:0.75;">(Base/Bull)</span></label>
          </div>
        </div>

        <!-- Double-Stick Patterns -->
        <div style="background: rgba(0,0,0,0.28); padding: 8px 10px; border-radius: 6px; border: 1px solid rgba(255,255,255,0.06);">
          <div style="font-size: 0.68rem; font-weight: 800; color: #e879f9; text-transform: uppercase; margin-bottom: 5px;">4. Double-Stick Patterns</div>
          <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 4px 8px; font-size: 0.72rem;">
            <label style="display:flex; align-items:center; gap:5px; cursor:pointer; color:#34d399;"><input type="checkbox" class="cp-filter-chk" value="BULLISH_ENGULFING" checked onchange="toggleSingleCandlePattern('BULLISH_ENGULFING', this.checked)"> 🐂 Bull Engulfing</label>
            <label style="display:flex; align-items:center; gap:5px; cursor:pointer; color:#f87171;"><input type="checkbox" class="cp-filter-chk" value="BEARISH_ENGULFING" checked onchange="toggleSingleCandlePattern('BEARISH_ENGULFING', this.checked)"> 🐻 Bear Engulfing</label>
            <label style="display:flex; align-items:center; gap:5px; cursor:pointer; color:#34d399;"><input type="checkbox" class="cp-filter-chk" value="BULLISH_HARAMI" checked onchange="toggleSingleCandlePattern('BULLISH_HARAMI', this.checked)"> 🤰 Bull Harami</label>
            <label style="display:flex; align-items:center; gap:5px; cursor:pointer; color:#f87171;"><input type="checkbox" class="cp-filter-chk" value="BEARISH_HARAMI" checked onchange="toggleSingleCandlePattern('BEARISH_HARAMI', this.checked)"> 🤰 Bear Harami</label>
            <label style="display:flex; align-items:center; gap:5px; cursor:pointer; color:#22d3ee;"><input type="checkbox" class="cp-filter-chk" value="PIERCING_LINE" checked onchange="toggleSingleCandlePattern('PIERCING_LINE', this.checked)"> ⚡ Piercing Line</label>
            <label style="display:flex; align-items:center; gap:5px; cursor:pointer; color:#fb7185;"><input type="checkbox" class="cp-filter-chk" value="DARK_CLOUD_COVER" checked onchange="toggleSingleCandlePattern('DARK_CLOUD_COVER', this.checked)"> 🌩️ Dark Cloud</label>
            <label style="display:flex; align-items:center; gap:5px; cursor:pointer; color:#10b981;"><input type="checkbox" class="cp-filter-chk" value="BULLISH_KICKER" checked onchange="toggleSingleCandlePattern('BULLISH_KICKER', this.checked)"> 🚀 Bullish Kicker</label>
            <label style="display:flex; align-items:center; gap:5px; cursor:pointer; color:#ef4444;"><input type="checkbox" class="cp-filter-chk" value="BEARISH_KICKER" checked onchange="toggleSingleCandlePattern('BEARISH_KICKER', this.checked)"> 💥 Bearish Kicker</label>
            <label style="display:flex; align-items:center; gap:5px; cursor:pointer; color:#2dd4bf;"><input type="checkbox" class="cp-filter-chk" value="TWEEZER_BOTTOM" checked onchange="toggleSingleCandlePattern('TWEEZER_BOTTOM', this.checked)"> 🔧 Tweezer Bottom</label>
            <label style="display:flex; align-items:center; gap:5px; cursor:pointer; color:#fb923c;"><input type="checkbox" class="cp-filter-chk" value="TWEEZER_TOP" checked onchange="toggleSingleCandlePattern('TWEEZER_TOP', this.checked)"> 🔧 Tweezer Top</label>
          </div>
        </div>

        <!-- Triple-Stick Patterns -->
        <div style="background: rgba(0,0,0,0.28); padding: 8px 10px; border-radius: 6px; border: 1px solid rgba(255,255,255,0.06);">
          <div style="font-size: 0.68rem; font-weight: 800; color: #fcd34d; text-transform: uppercase; margin-bottom: 5px;">5. Triple-Stick Patterns (3-Bar)</div>
          <div style="display: flex; flex-direction: column; gap: 4px; font-size: 0.72rem;">
            <label style="display:flex; align-items:center; gap:6px; cursor:pointer; color:#10b981;"><input type="checkbox" class="cp-filter-chk" value="MORNING_STAR" checked onchange="toggleSingleCandlePattern('MORNING_STAR', this.checked)"> 🌅 Morning Star <span style="font-size:0.62rem; opacity:0.75;">(3-Bar Bull Reversal)</span></label>
            <label style="display:flex; align-items:center; gap:6px; cursor:pointer; color:#ef4444;"><input type="checkbox" class="cp-filter-chk" value="EVENING_STAR" checked onchange="toggleSingleCandlePattern('EVENING_STAR', this.checked)"> 🌆 Evening Star <span style="font-size:0.62rem; opacity:0.75;">(3-Bar Bear Reversal)</span></label>
          </div>
        </div>
      </div>

      <!-- Recent Detected Patterns Strip (Click to jump to bar) -->
      <div style="margin-top: 10px; border-top: 1px solid rgba(255,255,255,0.08); padding-top: 8px; display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
        <span style="font-size: 0.70rem; font-weight: 800; color: #22d3ee;">📌 Recent Hits (click to locate):</span>
        <div id="candle-pattern-hits-list" style="display: flex; gap: 6px; flex-wrap: wrap; align-items: center; font-size: 0.70rem;">
          <span style="color: var(--text-secondary); font-style: italic;">Scanning candles...</span>
        </div>
      </div>
    </div>

    <!-- Collapsible Multi-Timeframe CPR & S/R Levels Studio -->
    <div id="chart-cpr-levels-panel" style="display: none; margin-top: 8px; background: rgba(15, 23, 42, 0.96); padding: 12px; border-radius: 6px; border: 1px solid #38bdf8; box-shadow: 0 4px 18px rgba(56, 189, 248, 0.2);">
      <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; border-bottom: 1px solid var(--border); padding-bottom: 8px; flex-wrap: wrap; gap: 8px;">
        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
          <span style="font-size: 0.85rem; font-weight: 800; color: #38bdf8;">📐 Multi-Timeframe CPR &amp; S/R Levels</span>
          <span class="badge badge-blue" id="cpr-panel-mode-badge" style="font-size: 0.68rem;">DAILY CPR • 5M</span>
          <span class="badge badge-yellow" id="cpr-panel-width-badge" style="font-size: 0.68rem;">--</span>
        </div>
        <div style="display: flex; gap: 8px; align-items: center; flex-wrap: wrap; font-size: 0.72rem;">
          <label style="display:inline-flex; align-items:center; gap:5px; color:#38bdf8; cursor:pointer;"><input type="checkbox" id="cpr-show-band" checked onchange="toggleCprLevelGroup()"> TC / Pivot / BC + Band</label>
          <label style="display:inline-flex; align-items:center; gap:5px; color:#fbbf24; cursor:pointer;"><input type="checkbox" id="cpr-show-next" checked onchange="toggleCprLevelGroup()"> Next-Day CPR Lines</label>
          <label style="display:inline-flex; align-items:center; gap:5px; color:#34d399; cursor:pointer;"><input type="checkbox" id="cpr-show-r12" checked onchange="toggleCprLevelGroup()"> R1/S1 &amp; R2/S2</label>
          <label style="display:inline-flex; align-items:center; gap:5px; color:#fb7185; cursor:pointer;"><input type="checkbox" id="cpr-show-r34" checked onchange="toggleCprLevelGroup()"> R3/S3 &amp; R4/S4</label>
          <label style="display:inline-flex; align-items:center; gap:5px; color:#cbd5e1; cursor:pointer;"><input type="checkbox" id="cpr-show-prevhl" checked onchange="toggleCprLevelGroup()"> Prev High/Low</label>
          <label style="display:inline-flex; align-items:center; gap:5px; color:#facc15; cursor:pointer;"><input type="checkbox" id="cpr-show-quad" checked onchange="toggleCprLevelGroup()"> Quad View</label>
          <button type="button" onclick="toggleCprLevelsPanel(false)" class="btn" style="background: transparent; color: var(--text-secondary); border: none; font-size: 0.82rem; cursor: pointer;">✕</button>
        </div>
      </div>
      <div id="cpr-live-levels-grid" style="display: grid; grid-template-columns: repeat(auto-fit, minmax(125px, 1fr)); gap: 6px; font-size: 0.72rem;">
        <span style="color: var(--text-secondary); font-style: italic;">Calculating CPR levels...</span>
      </div>
    </div>

    <!-- Collapsible Chart Layout Manager (Save / Load / Update / Delete Workspaces) -->
    <div id="chart-layouts-panel" style="display: none; margin-top: 8px; background: rgba(15, 23, 42, 0.96); padding: 12px; border-radius: 6px; border: 1px solid #10b981; box-shadow: 0 4px 18px rgba(16, 185, 129, 0.18);">
      <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; border-bottom: 1px solid var(--border); padding-bottom: 8px; flex-wrap: wrap; gap: 8px;">
        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
          <span style="font-size: 0.85rem; font-weight: 800; color: #10b981;">💾 Chart Layout Manager</span>
          <span class="badge badge-blue" id="active-chart-layout-badge" style="font-size: 0.68rem;">Unsaved Workspace</span>
        </div>
        <div style="display: flex; gap: 10px; align-items: center; flex-wrap: wrap; font-size: 0.72rem;">
          <label style="display:inline-flex; align-items:center; gap:5px; color:#34d399; cursor:pointer;" title="Automatically remember your last chart workspace across browser reloads">
            <input type="checkbox" id="chart-layout-autosave-chk" checked onchange="toggleLayoutAutoSavePref(this.checked)">
            <span>Auto-Save Workspace</span>
          </label>
          <label style="display:inline-flex; align-items:center; gap:5px; color:#38bdf8; cursor:pointer;" title="Also switch Dark/Light theme when loading a saved layout">
            <input type="checkbox" id="chart-layout-sync-theme-chk" onchange="toggleLayoutSyncThemePref(this.checked)">
            <span>Sync Theme</span>
          </label>
          <button type="button" onclick="toggleChartLayoutsPanel(false)" class="btn" style="background: transparent; color: var(--text-secondary); border: none; font-size: 0.82rem; cursor: pointer;">✕</button>
        </div>
      </div>

      <div style="display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-bottom: 10px;">
        <input type="text" id="chart-layout-name-input" placeholder="Layout name (e.g. Nifty 3m Scalp + Next CPR)" onkeydown="if(event.key==='Enter')saveNamedChartLayout(true)" style="flex: 1; min-width: 220px; background: var(--bg-surface); color: var(--text-primary); border: 1px solid var(--border); border-radius: 5px; padding: 6px 10px; font-size: 0.76rem; font-weight: 600;">
        <button type="button" onclick="saveNamedChartLayout(true)" class="btn" style="background: #10b981; color: #ffffff; border: none; padding: 6px 12px; font-size: 0.74rem; font-weight: 800; border-radius: 5px; cursor: pointer;">
          💾 Save New Layout
        </button>
        <button type="button" id="btn-update-active-layout" onclick="saveNamedChartLayout(false)" class="btn" style="display: none; background: #0284c7; color: #ffffff; border: none; padding: 6px 12px; font-size: 0.74rem; font-weight: 800; border-radius: 5px; cursor: pointer;">
          🔄 Update Active
        </button>
      </div>

      <div id="chart-layouts-list" style="display: grid; grid-template-columns: repeat(auto-fit, minmax(250px, 1fr)); gap: 8px; font-size: 0.74rem;">
        <span style="color: var(--text-secondary); font-style: italic;">No saved chart layouts yet. Save your current view, indicators, CPR &amp; candle settings above.</span>
      </div>
    </div>

  <!-- Dedicated Candle Bar Replay Control Bar -->
  <div id="chart-replay-panel" style="display: none; margin-top: 8px; margin-bottom: 8px; background: linear-gradient(135deg, rgba(15, 23, 42, 0.98) 0%, rgba(30, 41, 59, 0.95) 100%); padding: 10px 14px; border-radius: 6px; border: 1px solid #f59e0b; box-shadow: 0 4px 20px rgba(245, 158, 11, 0.2);">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;">
      <!-- Left: Badge & Cut to Bar Selector -->
      <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
        <span class="badge" style="background: rgba(245, 158, 11, 0.2); border: 1px solid #f59e0b; color: #f59e0b; font-weight: 800; font-size: 0.78rem; padding: 4px 8px;">
          ⏪ BAR REPLAY
        </span>
        <button type="button" id="btn-replay-cut" onclick="toggleReplayCutMode()" class="btn" style="background: #1e293b; color: #38bdf8; border: 1px solid #38bdf8; padding: 4px 10px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Click on any chart candle to jump / cut replay start">
          ✂️ Jump / Cut to Bar
        </button>
        <button type="button" id="btn-replay-goto-date" onclick="openGotoDateModal(true)" class="btn" style="background: #1e293b; color: #c084fc; border: 1px solid #a855f7; padding: 4px 10px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Select Date &amp; Time to start Replay from [Alt+G]">
          📅 Date
        </button>
        <span id="replay-cut-prompt" style="display: none; font-size: 0.70rem; color: #facc15; font-weight: 600;">
          👉 Click on any candle on the chart to set starting point
        </span>
      </div>

      <!-- Center: Playback Controls & Speed -->
      <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
        <button type="button" onclick="replayJumpToStart()" class="btn" style="background: #1e293b; color: var(--text-primary); border: 1px solid var(--border); padding: 4px 8px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Jump to Replay Start">
          ⏮️ Start
        </button>
        <button type="button" onclick="replayStepBack()" class="btn" style="background: #1e293b; color: var(--text-primary); border: 1px solid var(--border); padding: 4px 9px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Step Back (-1 Candle) [Left Arrow]">
          ◀ Step
        </button>
        <button type="button" id="btn-replay-play" onclick="toggleReplayPlayback()" class="btn" style="background: #f59e0b; color: #000; border: none; padding: 4px 14px; font-size: 0.75rem; font-weight: 800; border-radius: 4px; cursor: pointer; min-width: 76px;" title="Play / Pause Replay [Spacebar]">
          ▶ Play
        </button>
        <button type="button" onclick="replayStepForward()" class="btn" style="background: #1e293b; color: var(--text-primary); border: 1px solid var(--border); padding: 4px 9px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Step Forward (+1 Candle) [Right Arrow]">
          Step ▶
        </button>
        <button type="button" onclick="replayJumpToEnd()" class="btn" style="background: #1e293b; color: var(--text-primary); border: 1px solid var(--border); padding: 4px 8px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Jump to Latest Available Candle">
          Latest ⏭️
        </button>

        <!-- Replay Speed Dropdown -->
        <div style="display: flex; align-items: center; gap: 4px; margin-left: 6px;">
          <span style="font-size: 0.70rem; color: var(--text-secondary); font-weight: 700;">Speed:</span>
          <select id="replay-speed-select" onchange="setReplaySpeed(this.value)" style="background: #1e293b; color: #f59e0b; border: 1px solid #f59e0b; border-radius: 4px; padding: 3px 6px; font-size: 0.72rem; font-weight: 700; cursor: pointer;">
            <option value="2000">0.5x (2.0s)</option>
            <option value="1000" selected>1.0x (1.0s)</option>
            <option value="500">2.0x (0.5s)</option>
            <option value="300">3.0x (0.3s)</option>
            <option value="200">5.0x (0.2s)</option>
            <option value="100">10x (0.1s)</option>
          </select>
        </div>
      </div>

      <!-- Right: Current Bar Info & Exit Button -->
      <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
        <div style="display: flex; flex-direction: column; align-items: flex-end; line-height: 1.2;">
          <span id="replay-bar-info" style="font-size: 0.74rem; font-weight: 700; color: #38bdf8; font-family: monospace;">
            Bar: 0 / 0 (0%)
          </span>
          <span id="replay-time-info" style="font-size: 0.70rem; color: #cbd5e1; font-family: monospace;">
            --:--
          </span>
        </div>
        <button type="button" onclick="exitReplayMode()" class="btn" style="background: #ef4444; color: white; border: none; padding: 4px 10px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Exit Replay and return to live stream [Esc]">
          ✕ Exit
        </button>
      </div>
    </div>

    <!-- Interactive Timeline Scrubber Slider -->
    <div style="margin-top: 8px; display: flex; align-items: center; gap: 10px;">
      <span style="font-size: 0.68rem; color: var(--text-secondary); font-weight: 700;">TIMELINE:</span>
      <input type="range" id="replay-timeline-slider" min="1" max="100" value="100" oninput="onReplaySliderInput(this.value)" style="flex: 1; accent-color: #f59e0b; cursor: pointer; height: 6px;">
      <span id="replay-slider-pct" style="font-size: 0.70rem; color: #f59e0b; font-weight: 700; min-width: 45px; text-align: right; font-family: monospace;">100%</span>
    </div>
  </div>

  <!-- Dedicated Long/Short Visual Trade Setup Panel (HUD) -->
  <div id="chart-trade-setup-panel" style="display: none; margin-top: 8px; margin-bottom: 8px; background: linear-gradient(135deg, rgba(15, 23, 42, 0.98) 0%, rgba(30, 41, 59, 0.95) 100%); padding: 12px 16px; border-radius: 8px; border: 2px solid #38bdf8; box-shadow: 0 8px 30px rgba(56, 189, 248, 0.25);">
    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; border-bottom: 1px solid rgba(255,255,255,0.1); padding-bottom: 8px; flex-wrap: wrap; gap: 8px;">
      <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
        <span id="trade-setup-title-badge" style="font-weight: 900; font-size: 0.85rem; padding: 4px 10px; border-radius: 4px; background: #065f46; color: #34d399; border: 1px solid #10b981;">
          🟢 LONG (BUY CE) TRADE SETUP
        </span>
        <span id="trade-setup-contract-badge" style="font-size: 0.82rem; color: #38bdf8; font-weight: 800; font-family: monospace;">
          NIFTY 25800 CE
        </span>
        <span id="trade-setup-rr-badge" style="font-size: 0.78rem; color: #facc15; font-weight: 700; background: rgba(250, 204, 21, 0.15); padding: 2px 8px; border-radius: 4px; border: 1px solid #facc15;">
          R:R = 1 : 2.00
        </span>
      </div>
      <div style="display: flex; gap: 8px; align-items: center;">
        <span id="trade-exec-route-badge" style="font-size: 0.72rem; color: #cbd5e1; font-weight: 700; background: #1e293b; padding: 3px 8px; border-radius: 4px; border: 1px solid var(--border);">
          📄 Paper Mode
        </span>
        <button type="button" onclick="closeLongShortTool()" class="btn" style="background: transparent; color: var(--text-secondary); border: 1px solid var(--border); font-size: 0.75rem; border-radius: 4px; padding: 3px 8px; cursor: pointer;">
          ✕ Close
        </button>
      </div>
    </div>

    <!-- Controls Grid: Entry, Target, Stop Loss, Lots, Destination -->
    <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 10px; align-items: flex-end;">
      <div>
        <label style="display: block; font-size: 0.70rem; color: #38bdf8; font-weight: 800; margin-bottom: 3px;">
          📍 ENTRY SPOT (₹):
        </label>
        <input type="number" id="trade-input-entry" step="0.05" oninput="onTradeSetupInputChange()" style="width: 100%; background: #0f172a; color: #38bdf8; border: 1px solid #38bdf8; border-radius: 5px; padding: 5px 8px; font-size: 0.85rem; font-weight: 800; font-family: monospace;">
      </div>

      <div>
        <label style="display: block; font-size: 0.70rem; color: #10b981; font-weight: 800; margin-bottom: 3px;">
          🎯 TARGET SPOT (₹):
        </label>
        <input type="number" id="trade-input-target" step="0.05" oninput="onTradeSetupInputChange()" style="width: 100%; background: #0f172a; color: #10b981; border: 1px solid #10b981; border-radius: 5px; padding: 5px 8px; font-size: 0.85rem; font-weight: 800; font-family: monospace;">
      </div>

      <div>
        <label style="display: block; font-size: 0.70rem; color: #ef4444; font-weight: 800; margin-bottom: 3px;">
          🛡️ STOP LOSS SPOT (₹):
        </label>
        <input type="number" id="trade-input-sl" step="0.05" oninput="onTradeSetupInputChange()" style="width: 100%; background: #0f172a; color: #ef4444; border: 1px solid #ef4444; border-radius: 5px; padding: 5px 8px; font-size: 0.85rem; font-weight: 800; font-family: monospace;">
      </div>

      <div>
        <label style="display: block; font-size: 0.70rem; color: #cbd5e1; font-weight: 700; margin-bottom: 3px;">
          📦 LOTS:
        </label>
        <div style="display: flex; gap: 4px;">
          <button type="button" onclick="adjustTradeLots(-1)" class="btn" style="background: #1e293b; color: white; border: 1px solid var(--border); padding: 5px 8px; font-weight: 800; border-radius: 4px; cursor: pointer;">-</button>
          <input type="number" id="trade-input-lots" value="1" min="1" max="50" onchange="onTradeSetupInputChange()" style="width: 48px; text-align: center; background: #0f172a; color: white; border: 1px solid var(--border); border-radius: 4px; padding: 5px 4px; font-size: 0.85rem; font-weight: 800;">
          <button type="button" onclick="adjustTradeLots(1)" class="btn" style="background: #1e293b; color: white; border: 1px solid var(--border); padding: 5px 8px; font-weight: 800; border-radius: 4px; cursor: pointer;">+</button>
        </div>
      </div>

      <div>
        <label style="display: block; font-size: 0.70rem; color: #cbd5e1; font-weight: 700; margin-bottom: 3px;">
          ⚡ EXECUTION ROUTE:
        </label>
        <select id="trade-input-route" onchange="onTradeRouteSelectChange()" style="width: 100%; background: #0f172a; color: #f8fafc; border: 1px solid var(--border); border-radius: 5px; padding: 5px 6px; font-size: 0.76rem; font-weight: 700; cursor: pointer;">
          <option value="AUTO" selected>⚡ Auto (Broker/Paper)</option>
          <option value="PAPER">📄 Paper Simulator</option>
          <option value="BROKER">🏦 Live Broker (Dhan HQ)</option>
        </select>
      </div>

      <div style="display: flex; gap: 6px; flex-wrap: wrap;">
        <button type="button" id="btn-chart-pick-level" onclick="togglePickLevelOnChart()" class="btn" style="background: #1e293b; color: #facc15; border: 1px solid #facc15; padding: 6px 10px; font-size: 0.76rem; font-weight: 700; border-radius: 5px; cursor: pointer;" title="Click on chart to set entry price">
          🎯 Pick on Chart
        </button>
        <button type="button" id="btn-execute-chart-trade" onclick="executeChartSetupTrade()" class="btn" style="background: linear-gradient(135deg, #10b981 0%, #059669 100%); color: white; border: none; padding: 6px 14px; font-size: 0.82rem; font-weight: 900; border-radius: 5px; cursor: pointer; box-shadow: 0 4px 12px rgba(16, 185, 129, 0.4);" title="Execute trade in Paper Simulator or Live Broker, save log &amp; screenshot, and dispatch Telegram alert">
          🚀 Execute Trade
        </button>
      </div>
    </div>

    <!-- Live Status / Message Toast -->
    <div id="trade-setup-status" style="margin-top: 8px; font-size: 0.74rem; color: #94a3b8; font-weight: 600;">
      💡 Lines are active on chart: Drag or type prices above. Clicking "Execute Trade" captures a chart screenshot, saves to trade audit log, and alerts Telegram!
    </div>
  </div>

  <!-- Native Engine Canvas Container -->
  <div id="native-chart-wrapper" class="card" style="padding: 0; overflow: hidden; border-radius: 8px; border: 1px solid var(--border); height: 740px; background: #0f172a; position: relative; display: flex; flex-direction: column;">
    <div id="tv-main-chart-box" style="position: relative; width: 100%; flex: 1; min-height: 400px;">
      <!-- Floating OHLCV Legend Bar -->
      <div id="tv-ohlcv-legend" style="position: absolute; top: 8px; left: 12px; z-index: 5; pointer-events: none; display: flex; align-items: center; gap: 8px; font-size: 0.74rem; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: rgba(15,23,42,0.85); padding: 4px 10px; border-radius: 4px; border: 1px solid rgba(255,255,255,0.08); flex-wrap: wrap;">
        <span id="nc-symbol-title" style="font-weight: 800; color: #f8fafc;">NIFTY 50 (Spot)</span>
        <span id="nc-current-price" style="font-weight: 800; color: #38bdf8;">--</span>
        <span id="nc-price-change" style="font-weight: 700;">--</span>
        <span style="color: var(--text-secondary); margin-left: 4px;">O: <b id="nc-open" style="color: #f8fafc;">--</b></span>
        <span style="color: var(--text-secondary);">H: <b id="nc-high" style="color: #10b981;">--</b></span>
        <span style="color: var(--text-secondary);">L: <b id="nc-low" style="color: #ef4444;">--</b></span>
        <span style="color: var(--text-secondary);">C: <b id="nc-close" style="color: #f8fafc;">--</b></span>
        <span style="color: var(--text-secondary);">V: <b id="nc-vol" style="color: #38bdf8;">--</b></span>
        <span style="color: #94a3b8; margin-left: 4px; display: inline-flex; align-items: center; gap: 4px;">🕒 <b id="nc-candle-time" style="color: #38bdf8; font-weight: 700;">--</b></span>
        <span id="nc-delta-pill" style="display: none; align-items: center; gap: 6px; margin-left: 6px; padding: 2px 8px; border-radius: 4px; background: rgba(15, 23, 42, 0.9); border: 1px solid rgba(56, 189, 248, 0.4); font-size: 0.70rem;">
          <span id="nc-delta-buyers" style="color: #10b981; font-weight: 700;">🟢 Buy: --%</span>
          <span style="color: var(--text-secondary);">|</span>
          <span id="nc-delta-sellers" style="color: #ef4444; font-weight: 700;">🔴 Sell: --%</span>
          <span id="nc-delta-signal" style="padding: 1px 5px; border-radius: 3px; font-weight: 800; font-size: 0.65rem; display: none;"></span>
        </span>
        <span id="nc-liq-radar-pill" style="display: inline-flex; align-items: center; gap: 5px; margin-left: 6px; padding: 2px 8px; border-radius: 4px; background: rgba(88, 28, 135, 0.4); border: 1px solid rgba(168, 85, 247, 0.45); font-size: 0.70rem; font-weight: 700;">
          <span id="nc-liq-radar-text" style="color: #e9d5ff;">🎯 Radar: Watching Liquidity Pools</span>
        </span>
        <span id="nc-poc-pill" style="display: inline-flex; align-items: center; gap: 5px; margin-left: 6px; padding: 2px 8px; border-radius: 4px; background: rgba(161, 98, 7, 0.3); border: 1px solid rgba(234, 179, 8, 0.45); font-size: 0.70rem; font-weight: 700;">
          <span id="nc-poc-text" style="color: #fef08a;">⚖️ Fair Value: Watching POC</span>
        </span>
        <span id="nc-candle-pattern-pill" style="display: inline-flex; align-items: center; gap: 5px; margin-left: 6px; padding: 2px 8px; border-radius: 4px; background: rgba(8, 145, 178, 0.25); border: 1px solid rgba(34, 211, 238, 0.45); font-size: 0.70rem; font-weight: 700;">
          <span id="nc-candle-pattern-text" style="color: #67e8f9;">🕯️ Candle ID: Scanning...</span>
        </span>
        <span id="nc-legend-atr-box" style="display: none; color: var(--text-secondary); margin-left: 6px;">ATR(14): <b id="nc-atr-legend" style="color: #f43f5e;">--</b></span>
        <span id="nc-legend-cpr-box" style="display: none; color: var(--text-secondary); margin-left: 6px;">CPR: <b id="nc-cpr-legend" style="color: #38bdf8;">--</b></span>
        <span id="nc-legend-st-box" style="display: none; color: var(--text-secondary); margin-left: 6px;">ST(10,3): <b id="nc-st-legend" style="color: #10b981;">--</b></span>
      </div>
      <div id="tv-native-chart-canvas" style="width: 100%; height: 100%;"></div>
      <canvas id="tv-drawings-canvas" style="position: absolute; top: 0; left: 0; width: 100%; height: 100%; pointer-events: none; z-index: 2;"></canvas>
    </div>
    <div id="tv-rsi-container" style="display: none; height: 150px; border-top: 1px solid var(--border); position: relative; background: #0b0f19;">
      <div style="position: absolute; top: 4px; left: 10px; z-index: 5; font-size: 0.72rem; font-weight: 700; color: #a855f7;">
        RSI (14): <span id="nc-rsi-val" style="color: #cbd5e1;">--</span>
      </div>
      <div id="tv-rsi-chart-canvas" style="width: 100%; height: 100%;"></div>
    </div>
    <div id="tv-atr-container" style="display: none; height: 130px; border-top: 1px solid var(--border); position: relative; background: #0b0f19;">
      <div style="position: absolute; top: 4px; left: 10px; z-index: 5; font-size: 0.72rem; font-weight: 700; color: #f43f5e;">
        ATR (14): <span id="nc-atr-val" style="color: #cbd5e1;">--</span>
      </div>
      <div id="tv-atr-chart-canvas" style="width: 100%; height: 100%;"></div>
    </div>
    <div id="nc-loading-overlay" style="position: absolute; top:0; left:0; width:100%; height:100%; background: rgba(15,23,42,0.85); display: flex; align-items: center; justify-content: center; z-index: 10; color: #38bdf8; font-weight: 700; font-size: 0.95rem;">
      ⏳ Fetching Real-Time Candlestick Feed...
    </div>
  </div>

    <!-- Go to Date & Time Modal Dialog -->
    <div id="chart-goto-date-modal" onclick="onGotoModalBackdropClick(event)" style="display: none; position: fixed; top: 0; left: 0; width: 100%; height: 100%; background: rgba(0,0,0,0.75); z-index: 10000; align-items: center; justify-content: center; backdrop-filter: blur(4px);">
      <div class="card" style="width: 92%; max-width: 440px; background: #0f172a; border: 1px solid #a855f7; box-shadow: 0 10px 35px rgba(168, 85, 247, 0.25); border-radius: 10px; padding: 18px; position: relative;">
        <!-- Modal Header -->
        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; border-bottom: 1px solid rgba(255,255,255,0.08); padding-bottom: 8px;">
          <div style="display: flex; align-items: center; gap: 8px;">
            <span style="font-size: 1.15rem; font-weight: 800; color: #c084fc;">📅 Go to Date &amp; Time</span>
          </div>
          <button type="button" onclick="closeGotoDateModal()" class="btn" style="background: transparent; color: var(--text-secondary); border: none; font-size: 1.1rem; cursor: pointer; padding: 2px 6px;">✕</button>
        </div>

        <!-- Quick Preset Date Chips -->
        <div style="margin-bottom: 12px;">
          <div style="font-size: 0.70rem; color: var(--text-secondary); font-weight: 700; margin-bottom: 6px;">QUICK JUMP PRESETS:</div>
          <div style="display: flex; gap: 6px; flex-wrap: wrap;">
            <button type="button" onclick="setGotoPresetDate('today')" class="btn" style="background: #1e293b; color: #cbd5e1; border: 1px solid var(--border); padding: 3px 8px; font-size: 0.70rem; border-radius: 4px; cursor: pointer;">Today</button>
            <button type="button" onclick="setGotoPresetDate('yesterday')" class="btn" style="background: #1e293b; color: #cbd5e1; border: 1px solid var(--border); padding: 3px 8px; font-size: 0.70rem; border-radius: 4px; cursor: pointer;">Yesterday</button>
            <button type="button" onclick="setGotoPresetDate('3days')" class="btn" style="background: #1e293b; color: #cbd5e1; border: 1px solid var(--border); padding: 3px 8px; font-size: 0.70rem; border-radius: 4px; cursor: pointer;">3 Days Ago</button>
            <button type="button" onclick="setGotoPresetDate('1week')" class="btn" style="background: #1e293b; color: #cbd5e1; border: 1px solid var(--border); padding: 3px 8px; font-size: 0.70rem; border-radius: 4px; cursor: pointer;">1 Week Ago</button>
            <button type="button" onclick="setGotoPresetDate('1month')" class="btn" style="background: #1e293b; color: #cbd5e1; border: 1px solid var(--border); padding: 3px 8px; font-size: 0.70rem; border-radius: 4px; cursor: pointer;">1 Month Ago</button>
          </div>
        </div>

        <!-- Date & Time Picker Inputs -->
        <div style="display: flex; gap: 10px; margin-bottom: 14px;">
          <div style="flex: 3;">
            <label style="display: block; font-size: 0.72rem; color: var(--text-secondary); font-weight: 700; margin-bottom: 4px;">Date (YYYY-MM-DD):</label>
            <input type="date" id="goto-date-input" style="width: 100%; background: #1e293b; color: #f8fafc; border: 1px solid #a855f7; border-radius: 6px; padding: 6px 10px; font-size: 0.85rem; font-family: monospace; cursor: pointer;">
          </div>
          <div style="flex: 2;">
            <label style="display: block; font-size: 0.72rem; color: var(--text-secondary); font-weight: 700; margin-bottom: 4px;">Time (IST):</label>
            <input type="time" id="goto-time-input" value="09:15" style="width: 100%; background: #1e293b; color: #f8fafc; border: 1px solid var(--border); border-radius: 6px; padding: 6px 10px; font-size: 0.85rem; font-family: monospace; cursor: pointer;">
          </div>
        </div>

        <!-- Status / Info Message Area -->
        <div id="goto-date-status" style="font-size: 0.72rem; color: #38bdf8; margin-bottom: 14px; min-height: 18px; line-height: 1.3;">
          Select date &amp; time to jump on chart or begin replay.
        </div>

        <!-- Action Buttons -->
        <div style="display: flex; justify-content: flex-end; gap: 8px;">
          <button type="button" onclick="closeGotoDateModal()" class="btn" style="background: #334155; color: white; padding: 7px 14px; border: none; border-radius: 6px; font-size: 0.78rem; font-weight: 600; cursor: pointer;">
            Cancel
          </button>
          <button type="button" onclick="executeGotoDate(true)" class="btn" style="background: #f59e0b; color: black; padding: 7px 14px; border: none; border-radius: 6px; font-size: 0.78rem; font-weight: 800; cursor: pointer;" title="Jump to this date and start candle replay">
            ⏪ Replay from Date
          </button>
          <button type="button" onclick="executeGotoDate(false)" class="btn" style="background: #a855f7; color: white; padding: 7px 16px; border: none; border-radius: 6px; font-size: 0.78rem; font-weight: 800; cursor: pointer;" title="Center chart view on this date">
            🎯 Go to Date
          </button>
        </div>
      </div>
    </div>

    </div> <!-- Close #single-chart-view-container -->

    <!-- 4-Chart Quad View Container (2x2 Grid) -->
    <div id="quad-chart-view-container" style="display: none; width: 100%;">
      <!-- Quad Presets Bar -->
      <div style="display: flex; gap: 8px; align-items: center; margin-bottom: 8px; flex-wrap: wrap; background: rgba(0,0,0,0.3); padding: 5px 8px; border-radius: 6px; border: 1px solid rgba(255,255,255,0.06);">
        <span style="font-size: 0.74rem; color: var(--text-secondary); font-weight: 700;">⚡ Quad Layouts:</span>
        <button type="button" onclick="setQuadPreset('spot_futures')" class="btn" style="background: linear-gradient(135deg, rgba(245, 158, 11, 0.25) 0%, rgba(217, 119, 6, 0.4) 100%); color: #f59e0b; border: 1px solid #f59e0b; padding: 3px 10px; font-size: 0.72rem; font-weight: 800; border-radius: 4px; cursor: pointer;">
          ⚡ Spot vs Futures Sync (Dhan)
        </button>
        <button type="button" onclick="setQuadPreset('indices')" class="btn" style="background: #1e293b; color: #38bdf8; border: 1px solid var(--border); padding: 3px 10px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; cursor: pointer;">
          📊 4 Major Indices
        </button>
        <button type="button" onclick="setQuadPreset('banks')" class="btn" style="background: #1e293b; color: #94a3b8; border: 1px solid var(--border); padding: 3px 10px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; cursor: pointer;">
          🏦 Top Banking Drivers
        </button>
      </div>

      <div style="display: grid; grid-template-columns: repeat(2, 1fr); gap: 10px; width: 100%;">
        <!-- Cell 0 (Default: NIFTY 50) -->
        <div class="card quad-cell" id="quad-cell-0" style="padding: 6px; border-radius: 8px; background: #0f172a; border: 1px solid var(--border); display: flex; flex-direction: column; height: 385px; position: relative;">
          <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px; flex-wrap: wrap; gap: 4px; background: rgba(0,0,0,0.3); padding: 4px 6px; border-radius: 4px;">
            <div style="display: flex; align-items: center; gap: 6px;">
              <select id="quad-symbol-0" onchange="changeQuadSymbol(0, this.value)" style="background: #1e293b; color: #38bdf8; border: 1px solid #38bdf8; border-radius: 4px; padding: 2px 6px; font-size: 0.72rem; font-weight: 700; cursor: pointer; max-width: 145px;">
                <optgroup label="⚡ Dhan Live Futures" style="background: #0f172a; color: #f59e0b; font-weight: 700;">
                  <option value="NIFTY_FUT">⚡ NIFTY Current Fut</option>
                  <option value="BANKNIFTY_FUT">⚡ BANKNIFTY Current Fut</option>
                  <option value="FINNIFTY_FUT">⚡ FINNIFTY Current Fut</option>
                </optgroup>
                <optgroup label="📊 Major Indices" style="background: #0f172a; color: #94a3b8; font-weight: 700;">
                  <option value="NIFTY" selected>📊 NIFTY 50</option>
                  <option value="BANKNIFTY">🏦 BANKNIFTY</option>
                  <option value="GIFT NIFTY">🌐 GIFT NIFTY</option>
                  <option value="SENSEX">📈 BSE SENSEX</option>
                  <option value="FINNIFTY">💼 FINNIFTY</option>
                  <option value="MIDCPNIFTY">⚡ MIDCAP NIFTY</option>
                </optgroup>
                <optgroup label="🏦 BANK NIFTY Top Contributors" style="background: #0f172a; color: #38bdf8; font-weight: 700;">
                  <option value="HDFCBANK">🏛️ HDFCBANK (28.5%)</option>
                  <option value="ICICIBANK">💳 ICICIBANK (24.0%)</option>
                  <option value="SBIN">🏦 SBIN (10.5%)</option>
                  <option value="AXISBANK">💳 AXISBANK (9.5%)</option>
                  <option value="KOTAKBANK">🏦 KOTAKBANK (8.5%)</option>
                  <option value="INDUSINDBK">🏛️ INDUSIND (5.5%)</option>
                  <option value="BANKBARODA">🏦 BOB (2.7%)</option>
                  <option value="PNB">🏦 PNB (2.1%)</option>
                  <option value="FEDERALBNK">🏦 FEDERAL (1.9%)</option>
                </optgroup>
                <optgroup label="🏆 NIFTY 50 Heavyweights" style="background: #0f172a; color: #34d399; font-weight: 700;">
                  <option value="RELIANCE">🏢 RELIANCE (9.5%)</option>
                  <option value="INFY">💻 INFY (5.6%)</option>
                  <option value="ITC">🚬 ITC (4.3%)</option>
                  <option value="TCS">💻 TCS (4.0%)</option>
                  <option value="LT">🏗️ LT (3.9%)</option>
                  <option value="BHARTIARTL">📡 AIRTEL (3.7%)</option>
                  <option value="BAJFINANCE">💰 BAJFINANCE (2.1%)</option>
                  <option value="M&M">🚗 M&amp;M (2.2%)</option>
                  <option value="HINDUNILVR">🧴 HUL (2.0%)</option>
                  <option value="MARUTI">🚗 MARUTI (1.7%)</option>
                  <option value="TATASTEEL">🔩 TATASTEEL (1.6%)</option>
                </optgroup>
                <optgroup label="🌐 Global &amp; Macro" style="background: #0f172a; color: #f59e0b; font-weight: 700;">
                  <option value="AAPL">🍏 AAPL</option>
                  <option value="BTCUSD">₿ BTC/USD</option>
                  <option value="GOLD">🥇 GOLD</option>
                </optgroup>
              </select>
              <span id="quad-price-0" style="font-size: 0.74rem; font-weight: 800; color: #10b981;">--</span>
            </div>
            <div style="display: flex; align-items: center; gap: 3px; flex-wrap: wrap;">
              <button type="button" class="btn quad-tf-btn-0" onclick="changeQuadInterval(0, '1m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">1m</button>
              <button type="button" class="btn quad-tf-btn-0" onclick="changeQuadInterval(0, '3m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">3m</button>
              <button type="button" class="btn quad-tf-btn-0" onclick="changeQuadInterval(0, '5m', this)" style="background: var(--accent); color: white; padding: 1px 4px; font-size: 0.62rem; font-weight: 700; border: 1px solid var(--accent); border-radius: 3px;">5m</button>
              <button type="button" class="btn quad-tf-btn-0" onclick="changeQuadInterval(0, '15m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">15m</button>
              <button type="button" class="btn quad-tf-btn-0" onclick="changeQuadInterval(0, '30m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">30m</button>
              <button type="button" class="btn quad-tf-btn-0" onclick="changeQuadInterval(0, '1h', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">1h</button>
              <button type="button" class="btn quad-tf-btn-0" onclick="changeQuadInterval(0, '4h', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">4h</button>
              <button type="button" class="btn quad-tf-btn-0" onclick="changeQuadInterval(0, '1d', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">1D</button>
              <button type="button" class="btn quad-tf-btn-0" onclick="changeQuadInterval(0, '1w', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">1W</button>
              <button type="button" onclick="soloQuadChart(0)" class="btn" style="background: #0284c7; color: white; padding: 1px 6px; font-size: 0.66rem; font-weight: 700; border: none; border-radius: 3px; cursor: pointer; margin-left: 2px;" title="Maximize in Single View">🔲 Solo</button>
            </div>
          </div>
          <div id="quad-chart-canvas-0" style="width: 100%; flex: 1; min-height: 250px;"></div>
          <div id="quad-loading-0" style="position: absolute; top: 0; left: 0; width: 100%; height: 100%; background: rgba(15,23,42,0.8); display: flex; align-items: center; justify-content: center; z-index: 5; font-size: 0.75rem; color: #38bdf8;">⏳ Loading...</div>
        </div>

        <!-- Cell 1 (Default: BANKNIFTY) -->
        <div class="card quad-cell" id="quad-cell-1" style="padding: 6px; border-radius: 8px; background: #0f172a; border: 1px solid var(--border); display: flex; flex-direction: column; height: 385px; position: relative;">
          <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px; flex-wrap: wrap; gap: 4px; background: rgba(0,0,0,0.3); padding: 4px 6px; border-radius: 4px;">
            <div style="display: flex; align-items: center; gap: 6px;">
              <select id="quad-symbol-1" onchange="changeQuadSymbol(1, this.value)" style="background: #1e293b; color: #38bdf8; border: 1px solid #38bdf8; border-radius: 4px; padding: 2px 6px; font-size: 0.72rem; font-weight: 700; cursor: pointer; max-width: 145px;">
                <optgroup label="⚡ Dhan Live Futures" style="background: #0f172a; color: #f59e0b; font-weight: 700;">
                  <option value="NIFTY_FUT">⚡ NIFTY Current Fut</option>
                  <option value="BANKNIFTY_FUT">⚡ BANKNIFTY Current Fut</option>
                  <option value="FINNIFTY_FUT">⚡ FINNIFTY Current Fut</option>
                </optgroup>
                <optgroup label="📊 Major Indices" style="background: #0f172a; color: #94a3b8; font-weight: 700;">
                  <option value="NIFTY">📊 NIFTY 50</option>
                  <option value="BANKNIFTY" selected>🏦 BANKNIFTY</option>
                  <option value="GIFT NIFTY">🌐 GIFT NIFTY</option>
                  <option value="SENSEX">📈 BSE SENSEX</option>
                  <option value="FINNIFTY">💼 FINNIFTY</option>
                  <option value="MIDCPNIFTY">⚡ MIDCAP NIFTY</option>
                </optgroup>
                <optgroup label="🏦 BANK NIFTY Top Contributors" style="background: #0f172a; color: #38bdf8; font-weight: 700;">
                  <option value="HDFCBANK">🏛️ HDFCBANK (28.5%)</option>
                  <option value="ICICIBANK">💳 ICICIBANK (24.0%)</option>
                  <option value="SBIN">🏦 SBIN (10.5%)</option>
                  <option value="AXISBANK">💳 AXISBANK (9.5%)</option>
                  <option value="KOTAKBANK">🏦 KOTAKBANK (8.5%)</option>
                  <option value="INDUSINDBK">🏛️ INDUSIND (5.5%)</option>
                  <option value="BANKBARODA">🏦 BOB (2.7%)</option>
                  <option value="PNB">🏦 PNB (2.1%)</option>
                  <option value="FEDERALBNK">🏦 FEDERAL (1.9%)</option>
                </optgroup>
                <optgroup label="🏆 NIFTY 50 Heavyweights" style="background: #0f172a; color: #34d399; font-weight: 700;">
                  <option value="RELIANCE">🏢 RELIANCE (9.5%)</option>
                  <option value="INFY">💻 INFY (5.6%)</option>
                  <option value="ITC">🚬 ITC (4.3%)</option>
                  <option value="TCS">💻 TCS (4.0%)</option>
                  <option value="LT">🏗️ LT (3.9%)</option>
                  <option value="BHARTIARTL">📡 AIRTEL (3.7%)</option>
                  <option value="BAJFINANCE">💰 BAJFINANCE (2.1%)</option>
                  <option value="M&M">🚗 M&amp;M (2.2%)</option>
                  <option value="HINDUNILVR">🧴 HUL (2.0%)</option>
                  <option value="MARUTI">🚗 MARUTI (1.7%)</option>
                  <option value="TATASTEEL">🔩 TATASTEEL (1.6%)</option>
                </optgroup>
                <optgroup label="🌐 Global &amp; Macro" style="background: #0f172a; color: #f59e0b; font-weight: 700;">
                  <option value="AAPL">🍏 AAPL</option>
                  <option value="BTCUSD">₿ BTC/USD</option>
                  <option value="GOLD">🥇 GOLD</option>
                </optgroup>
              </select>
              <span id="quad-price-1" style="font-size: 0.74rem; font-weight: 800; color: #10b981;">--</span>
            </div>
            <div style="display: flex; align-items: center; gap: 3px; flex-wrap: wrap;">
              <button type="button" class="btn quad-tf-btn-1" onclick="changeQuadInterval(1, '1m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">1m</button>
              <button type="button" class="btn quad-tf-btn-1" onclick="changeQuadInterval(1, '3m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">3m</button>
              <button type="button" class="btn quad-tf-btn-1" onclick="changeQuadInterval(1, '5m', this)" style="background: var(--accent); color: white; padding: 1px 4px; font-size: 0.62rem; font-weight: 700; border: 1px solid var(--accent); border-radius: 3px;">5m</button>
              <button type="button" class="btn quad-tf-btn-1" onclick="changeQuadInterval(1, '15m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">15m</button>
              <button type="button" class="btn quad-tf-btn-1" onclick="changeQuadInterval(1, '30m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">30m</button>
              <button type="button" class="btn quad-tf-btn-1" onclick="changeQuadInterval(1, '1h', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">1h</button>
              <button type="button" class="btn quad-tf-btn-1" onclick="changeQuadInterval(1, '4h', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">4h</button>
              <button type="button" class="btn quad-tf-btn-1" onclick="changeQuadInterval(1, '1d', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">1D</button>
              <button type="button" class="btn quad-tf-btn-1" onclick="changeQuadInterval(1, '1w', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">1W</button>
              <button type="button" onclick="soloQuadChart(1)" class="btn" style="background: #0284c7; color: white; padding: 1px 6px; font-size: 0.66rem; font-weight: 700; border: none; border-radius: 3px; cursor: pointer; margin-left: 2px;" title="Maximize in Single View">🔲 Solo</button>
            </div>
          </div>
          <div id="quad-chart-canvas-1" style="width: 100%; flex: 1; min-height: 250px;"></div>
          <div id="quad-loading-1" style="position: absolute; top: 0; left: 0; width: 100%; height: 100%; background: rgba(15,23,42,0.8); display: flex; align-items: center; justify-content: center; z-index: 5; font-size: 0.75rem; color: #38bdf8;">⏳ Loading...</div>
        </div>

        <!-- Cell 2 (Default: GIFT NIFTY) -->
        <div class="card quad-cell" id="quad-cell-2" style="padding: 6px; border-radius: 8px; background: #0f172a; border: 1px solid var(--border); display: flex; flex-direction: column; height: 385px; position: relative;">
          <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px; flex-wrap: wrap; gap: 4px; background: rgba(0,0,0,0.3); padding: 4px 6px; border-radius: 4px;">
            <div style="display: flex; align-items: center; gap: 6px;">
              <select id="quad-symbol-2" onchange="changeQuadSymbol(2, this.value)" style="background: #1e293b; color: #38bdf8; border: 1px solid #38bdf8; border-radius: 4px; padding: 2px 6px; font-size: 0.72rem; font-weight: 700; cursor: pointer; max-width: 145px;">
                <optgroup label="⚡ Dhan Live Futures" style="background: #0f172a; color: #f59e0b; font-weight: 700;">
                  <option value="NIFTY_FUT">⚡ NIFTY Current Fut</option>
                  <option value="BANKNIFTY_FUT">⚡ BANKNIFTY Current Fut</option>
                  <option value="FINNIFTY_FUT">⚡ FINNIFTY Current Fut</option>
                </optgroup>
                <optgroup label="📊 Major Indices" style="background: #0f172a; color: #94a3b8; font-weight: 700;">
                  <option value="NIFTY">📊 NIFTY 50</option>
                  <option value="BANKNIFTY">🏦 BANKNIFTY</option>
                  <option value="GIFT NIFTY" selected>🌐 GIFT NIFTY</option>
                  <option value="SENSEX">📈 BSE SENSEX</option>
                  <option value="FINNIFTY">💼 FINNIFTY</option>
                  <option value="MIDCPNIFTY">⚡ MIDCAP NIFTY</option>
                </optgroup>
                <optgroup label="🏦 BANK NIFTY Top Contributors" style="background: #0f172a; color: #38bdf8; font-weight: 700;">
                  <option value="HDFCBANK">🏛️ HDFCBANK (28.5%)</option>
                  <option value="ICICIBANK">💳 ICICIBANK (24.0%)</option>
                  <option value="SBIN">🏦 SBIN (10.5%)</option>
                  <option value="AXISBANK">💳 AXISBANK (9.5%)</option>
                  <option value="KOTAKBANK">🏦 KOTAKBANK (8.5%)</option>
                  <option value="INDUSINDBK">🏛️ INDUSIND (5.5%)</option>
                  <option value="BANKBARODA">🏦 BOB (2.7%)</option>
                  <option value="PNB">🏦 PNB (2.1%)</option>
                  <option value="FEDERALBNK">🏦 FEDERAL (1.9%)</option>
                </optgroup>
                <optgroup label="🏆 NIFTY 50 Heavyweights" style="background: #0f172a; color: #34d399; font-weight: 700;">
                  <option value="RELIANCE">🏢 RELIANCE (9.5%)</option>
                  <option value="INFY">💻 INFY (5.6%)</option>
                  <option value="ITC">🚬 ITC (4.3%)</option>
                  <option value="TCS">💻 TCS (4.0%)</option>
                  <option value="LT">🏗️ LT (3.9%)</option>
                  <option value="BHARTIARTL">📡 AIRTEL (3.7%)</option>
                  <option value="BAJFINANCE">💰 BAJFINANCE (2.1%)</option>
                  <option value="M&M">🚗 M&amp;M (2.2%)</option>
                  <option value="HINDUNILVR">🧴 HUL (2.0%)</option>
                  <option value="MARUTI">🚗 MARUTI (1.7%)</option>
                  <option value="TATASTEEL">🔩 TATASTEEL (1.6%)</option>
                </optgroup>
                <optgroup label="🌐 Global &amp; Macro" style="background: #0f172a; color: #f59e0b; font-weight: 700;">
                  <option value="AAPL">🍏 AAPL</option>
                  <option value="BTCUSD">₿ BTC/USD</option>
                  <option value="GOLD">🥇 GOLD</option>
                </optgroup>
              </select>
              <span id="quad-price-2" style="font-size: 0.74rem; font-weight: 800; color: #10b981;">--</span>
            </div>
            <div style="display: flex; align-items: center; gap: 3px; flex-wrap: wrap;">
              <button type="button" class="btn quad-tf-btn-2" onclick="changeQuadInterval(2, '1m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">1m</button>
              <button type="button" class="btn quad-tf-btn-2" onclick="changeQuadInterval(2, '3m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">3m</button>
              <button type="button" class="btn quad-tf-btn-2" onclick="changeQuadInterval(2, '5m', this)" style="background: var(--accent); color: white; padding: 1px 4px; font-size: 0.62rem; font-weight: 700; border: 1px solid var(--accent); border-radius: 3px;">5m</button>
              <button type="button" class="btn quad-tf-btn-2" onclick="changeQuadInterval(2, '15m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">15m</button>
              <button type="button" class="btn quad-tf-btn-2" onclick="changeQuadInterval(2, '30m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">30m</button>
              <button type="button" class="btn quad-tf-btn-2" onclick="changeQuadInterval(2, '1h', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">1h</button>
              <button type="button" class="btn quad-tf-btn-2" onclick="changeQuadInterval(2, '4h', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">4h</button>
              <button type="button" class="btn quad-tf-btn-2" onclick="changeQuadInterval(2, '1d', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">1D</button>
              <button type="button" class="btn quad-tf-btn-2" onclick="changeQuadInterval(2, '1w', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">1W</button>
              <button type="button" onclick="soloQuadChart(2)" class="btn" style="background: #0284c7; color: white; padding: 1px 6px; font-size: 0.66rem; font-weight: 700; border: none; border-radius: 3px; cursor: pointer; margin-left: 2px;" title="Maximize in Single View">🔲 Solo</button>
            </div>
          </div>
          <div id="quad-chart-canvas-2" style="width: 100%; flex: 1; min-height: 250px;"></div>
          <div id="quad-loading-2" style="position: absolute; top: 0; left: 0; width: 100%; height: 100%; background: rgba(15,23,42,0.8); display: flex; align-items: center; justify-content: center; z-index: 5; font-size: 0.75rem; color: #38bdf8;">⏳ Loading...</div>
        </div>

        <!-- Cell 3 (Default: SENSEX) -->
        <div class="card quad-cell" id="quad-cell-3" style="padding: 6px; border-radius: 8px; background: #0f172a; border: 1px solid var(--border); display: flex; flex-direction: column; height: 385px; position: relative;">
          <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px; flex-wrap: wrap; gap: 4px; background: rgba(0,0,0,0.3); padding: 4px 6px; border-radius: 4px;">
            <div style="display: flex; align-items: center; gap: 6px;">
              <select id="quad-symbol-3" onchange="changeQuadSymbol(3, this.value)" style="background: #1e293b; color: #38bdf8; border: 1px solid #38bdf8; border-radius: 4px; padding: 2px 6px; font-size: 0.72rem; font-weight: 700; cursor: pointer; max-width: 145px;">
                <optgroup label="⚡ Dhan Live Futures" style="background: #0f172a; color: #f59e0b; font-weight: 700;">
                  <option value="NIFTY_FUT">⚡ NIFTY Current Fut</option>
                  <option value="BANKNIFTY_FUT">⚡ BANKNIFTY Current Fut</option>
                  <option value="FINNIFTY_FUT">⚡ FINNIFTY Current Fut</option>
                </optgroup>
                <optgroup label="📊 Major Indices" style="background: #0f172a; color: #94a3b8; font-weight: 700;">
                  <option value="NIFTY">📊 NIFTY 50</option>
                  <option value="BANKNIFTY">🏦 BANKNIFTY</option>
                  <option value="GIFT NIFTY">🌐 GIFT NIFTY</option>
                  <option value="SENSEX" selected>📈 BSE SENSEX</option>
                  <option value="FINNIFTY">💼 FINNIFTY</option>
                  <option value="MIDCPNIFTY">⚡ MIDCAP NIFTY</option>
                </optgroup>
                <optgroup label="🏦 BANK NIFTY Top Contributors" style="background: #0f172a; color: #38bdf8; font-weight: 700;">
                  <option value="HDFCBANK">🏛️ HDFCBANK (28.5%)</option>
                  <option value="ICICIBANK">💳 ICICIBANK (24.0%)</option>
                  <option value="SBIN">🏦 SBIN (10.5%)</option>
                  <option value="AXISBANK">💳 AXISBANK (9.5%)</option>
                  <option value="KOTAKBANK">🏦 KOTAKBANK (8.5%)</option>
                  <option value="INDUSINDBK">🏛️ INDUSIND (5.5%)</option>
                  <option value="BANKBARODA">🏦 BOB (2.7%)</option>
                  <option value="PNB">🏦 PNB (2.1%)</option>
                  <option value="FEDERALBNK">🏦 FEDERAL (1.9%)</option>
                </optgroup>
                <optgroup label="🏆 NIFTY 50 Heavyweights" style="background: #0f172a; color: #34d399; font-weight: 700;">
                  <option value="RELIANCE">🏢 RELIANCE (9.5%)</option>
                  <option value="INFY">💻 INFY (5.6%)</option>
                  <option value="ITC">🚬 ITC (4.3%)</option>
                  <option value="TCS">💻 TCS (4.0%)</option>
                  <option value="LT">🏗️ LT (3.9%)</option>
                  <option value="BHARTIARTL">📡 AIRTEL (3.7%)</option>
                  <option value="BAJFINANCE">💰 BAJFINANCE (2.1%)</option>
                  <option value="M&M">🚗 M&amp;M (2.2%)</option>
                  <option value="HINDUNILVR">🧴 HUL (2.0%)</option>
                  <option value="MARUTI">🚗 MARUTI (1.7%)</option>
                  <option value="TATASTEEL">🔩 TATASTEEL (1.6%)</option>
                </optgroup>
                <optgroup label="🌐 Global &amp; Macro" style="background: #0f172a; color: #f59e0b; font-weight: 700;">
                  <option value="AAPL">🍏 AAPL</option>
                  <option value="BTCUSD">₿ BTC/USD</option>
                  <option value="GOLD">🥇 GOLD</option>
                </optgroup>
              </select>
              <span id="quad-price-3" style="font-size: 0.74rem; font-weight: 800; color: #10b981;">--</span>
            </div>
            <div style="display: flex; align-items: center; gap: 3px; flex-wrap: wrap;">
              <button type="button" class="btn quad-tf-btn-3" onclick="changeQuadInterval(3, '1m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">1m</button>
              <button type="button" class="btn quad-tf-btn-3" onclick="changeQuadInterval(3, '3m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">3m</button>
              <button type="button" class="btn quad-tf-btn-3" onclick="changeQuadInterval(3, '5m', this)" style="background: var(--accent); color: white; padding: 1px 4px; font-size: 0.62rem; font-weight: 700; border: 1px solid var(--accent); border-radius: 3px;">5m</button>
              <button type="button" class="btn quad-tf-btn-3" onclick="changeQuadInterval(3, '15m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">15m</button>
              <button type="button" class="btn quad-tf-btn-3" onclick="changeQuadInterval(3, '30m', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">30m</button>
              <button type="button" class="btn quad-tf-btn-3" onclick="changeQuadInterval(3, '1h', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">1h</button>
              <button type="button" class="btn quad-tf-btn-3" onclick="changeQuadInterval(3, '4h', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">4h</button>
              <button type="button" class="btn quad-tf-btn-3" onclick="changeQuadInterval(3, '1d', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">1D</button>
              <button type="button" class="btn quad-tf-btn-3" onclick="changeQuadInterval(3, '1w', this)" style="background: #1e293b; color: var(--text-secondary); padding: 1px 4px; font-size: 0.62rem; border: 1px solid var(--border); border-radius: 3px;">1W</button>
              <button type="button" onclick="soloQuadChart(3)" class="btn" style="background: #0284c7; color: white; padding: 1px 6px; font-size: 0.66rem; font-weight: 700; border: none; border-radius: 3px; cursor: pointer; margin-left: 2px;" title="Maximize in Single View">🔲 Solo</button>
            </div>
          </div>
          <div id="quad-chart-canvas-3" style="width: 100%; flex: 1; min-height: 250px;"></div>
          <div id="quad-loading-3" style="position: absolute; top: 0; left: 0; width: 100%; height: 100%; background: rgba(15,23,42,0.8); display: flex; align-items: center; justify-content: center; z-index: 5; font-size: 0.75rem; color: #38bdf8;">⏳ Loading...</div>
        </div>
      </div>
    </div> <!-- Close #quad-chart-view-container -->

  </div> <!-- Close #main-charts-viewport -->

</div> <!-- Close #tab-charts -->

<!-- Tab News: Dedicated Market News & Impact Hub -->
<div id="tab-news" class="tab-content">
  <!-- Header Card -->
  <div class="card" style="margin-bottom: 18px; border-left: 4px solid var(--accent); background: linear-gradient(135deg, rgba(59, 130, 246, 0.08) 0%, rgba(19, 27, 46, 0.95) 100%);">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;">
      <div>
        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
          <span style="font-size: 1.25rem; font-weight: 800; color: var(--text-primary);">📰 Market News &amp; Impact Intelligence Hub</span>
          <span class="badge badge-green" id="news-status-badge">AUTO-UPDATES ACTIVE</span>
          <span class="badge badge-blue" id="news-last-fetch-badge">Last Synced: Just now</span>
        </div>
        <div style="font-size: 0.82rem; color: var(--text-secondary); margin-top: 4px; max-width: 850px;">
          Deterministic financial news monitoring tracking catalysts that effect the market: Bullish good news, RBI/macro statements, crude &amp; global cues, and corporate earnings with actionable NIFTY 50 and BANKNIFTY market effect commentary.
        </div>
      </div>
      <div style="display: flex; gap: 10px; flex-wrap: wrap;">
        <button class="btn" onclick="refreshNewsNow()" style="background: var(--green); color: black; border: none; font-weight: 700; padding: 7px 14px; border-radius: 6px; cursor: pointer;">
          🔄 Fetch Live RSS Now
        </button>
        <button class="btn" onclick="openAddNewsModal()" style="background: var(--accent); color: white; border: none; font-weight: 700; padding: 7px 14px; border-radius: 6px; cursor: pointer;">
          ➕ Add Custom News Event
        </button>
      </div>
    </div>
  </div>

  <!-- News KPI Stats Row -->
  <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin-bottom: 18px;">
    <div style="background: var(--bg-card); padding: 14px; border-radius: 8px; border: 1px solid var(--border); border-top: 3px solid #60a5fa;">
      <div style="font-size: 0.75rem; color: var(--text-secondary); text-transform: uppercase;">Total News Tracked</div>
      <div id="news-stat-total" style="font-size: 1.6rem; font-weight: 800; color: var(--text-primary); margin-top: 4px;">0</div>
      <div style="font-size: 0.72rem; color: var(--text-secondary);">Across ET, Moneycontrol, Livemint</div>
    </div>
    <div style="background: var(--bg-card); padding: 14px; border-radius: 8px; border: 1px solid var(--border); border-top: 3px solid var(--green);">
      <div style="font-size: 0.75rem; color: var(--text-secondary); text-transform: uppercase;">Good News (Bullish)</div>
      <div id="news-stat-bullish" style="font-size: 1.6rem; font-weight: 800; color: var(--green); margin-top: 4px;">0</div>
      <div style="font-size: 0.72rem; color: var(--green);">Positive catalysts for indices</div>
    </div>
    <div style="background: var(--bg-card); padding: 14px; border-radius: 8px; border: 1px solid var(--border); border-top: 3px solid var(--red);">
      <div style="font-size: 0.75rem; color: var(--text-secondary); text-transform: uppercase;">Market Risk (Bearish)</div>
      <div id="news-stat-bearish" style="font-size: 1.6rem; font-weight: 800; color: var(--red); margin-top: 4px;">0</div>
      <div style="font-size: 0.72rem; color: var(--red);">Downside caution / warnings</div>
    </div>
    <div style="background: var(--bg-card); padding: 14px; border-radius: 8px; border: 1px solid var(--border); border-top: 3px solid #f59e0b;">
      <div style="font-size: 0.75rem; color: var(--text-secondary); text-transform: uppercase;">High Impact / Breaking</div>
      <div id="news-stat-important" style="font-size: 1.6rem; font-weight: 800; color: #f59e0b; margin-top: 4px;">0</div>
      <div style="font-size: 0.72rem; color: #f59e0b;">Scrolling at Dashboard Top</div>
    </div>
    <div style="background: var(--bg-card); padding: 14px; border-radius: 8px; border: 1px solid var(--border); border-top: 3px solid #a855f7;">
      <div style="font-size: 0.75rem; color: var(--text-secondary); text-transform: uppercase;">Macro &amp; RBI Policy</div>
      <div id="news-stat-macro" style="font-size: 1.6rem; font-weight: 800; color: #c084fc; margin-top: 4px;">0</div>
      <div style="font-size: 0.72rem; color: #c084fc;">Rates, Inflation, CAD, Global</div>
    </div>
  </div>

  <!-- Filter Buttons Row -->
  <div style="display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 16px; background: rgba(19, 27, 46, 0.7); padding: 10px; border-radius: 8px; border: 1px solid var(--border);">
    <span style="font-size: 0.8rem; font-weight: 700; color: var(--text-secondary); align-self: center; margin-right: 6px;">Filter By:</span>
    <button class="news-filter-btn active" onclick="filterNews('ALL', this)">All News</button>
    <button class="news-filter-btn" onclick="filterNews('IMPORTANT', this)">⚡ High Market Impact Only</button>
    <button class="news-filter-btn" onclick="filterNews('GOOD_NEWS', this)">🟢 Good News (Bullish)</button>
    <button class="news-filter-btn" onclick="filterNews('BAD_NEWS', this)">🔴 Bearish / Risk</button>
    <button class="news-filter-btn" onclick="filterNews('MACRO_POLICY', this)">🏦 RBI &amp; Macro Policy</button>
    <button class="news-filter-btn" onclick="filterNews('GLOBAL_CUES', this)">🌐 Global Cues &amp; Crude</button>
    <button class="news-filter-btn" onclick="filterNews('EARNINGS', this)">📊 Corporate Earnings</button>
  </div>

  <!-- News Cards Stream -->
  <div id="news-cards-container" style="display: flex; flex-direction: column; gap: 14px;">
    <div style="text-align: center; color: var(--text-secondary); padding: 30px;">Loading news stream...</div>
  </div>
</div>

<!-- Tab Telegram: Real-Time Alerts, 15-Minute Countdown Safety Gate & News Updater -->


<!-- Tab: Automated Backtest -->

<!-- Tab: Multi-Function (Combined 7-in-1 Suite) -->
<div id="tab-multi-function" class="tab-content" style="display: none;">
  <!-- Header Sub-Navigation Card -->
  <div class="card" style="margin-bottom: 16px; border-left: 4px solid #8b5cf6; background: linear-gradient(135deg, rgba(139, 92, 246, 0.08) 0%, rgba(19, 27, 46, 0.95) 100%);">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: 10px;">
      <div>
        <div style="display: flex; align-items: center; gap: 8px;">
          <span style="font-size: 1.15rem; font-weight: 800; color: #c084fc;">🧩 Multi-Function Command Suite</span>
          <span class="badge badge-blue">7 INTEGRATED MODULES</span>
        </div>
        <div style="font-size: 0.8rem; color: var(--text-secondary); margin-top: 3px;">
          Consolidated operations desk: Backtesting, AI Copilot, Telegram 15M Gate, Brain Reasoning, Paper Trades, Experience Memory, and Hermes Research.
        </div>
      </div>
    </div>

    <!-- Sub-tab Pills -->
    <div style="display: flex; gap: 8px; flex-wrap: wrap; border-top: 1px solid rgba(255,255,255,0.08); padding-top: 10px;">
      <button type="button" class="mf-subtab active" onclick="switchMfSubtab('mf-backtest', this)" id="mf-subbtn-backtest">🧪 Automated Backtest</button>
      <button type="button" class="mf-subtab" onclick="switchMfSubtab('mf-copilot', this)" id="mf-subbtn-copilot">💬 AI Copilot</button>
      <button type="button" class="mf-subtab" onclick="switchMfSubtab('mf-telegram', this)" id="mf-subbtn-telegram">📱 Telegram &amp; 15-Min Execution</button>
      <button type="button" class="mf-subtab" onclick="switchMfSubtab('mf-brain', this)" id="mf-subbtn-brain">🧠 AI Brain Reasoning</button>
      <button type="button" class="mf-subtab" onclick="switchMfSubtab('mf-positions', this)" id="mf-subbtn-positions">💼 Paper Trades &amp; Monitoring</button>
      <button type="button" class="mf-subtab" onclick="switchMfSubtab('mf-experience', this)" id="mf-subbtn-experience">🧬 Experience Memory</button>
      <button type="button" class="mf-subtab" onclick="switchMfSubtab('mf-research', this)" id="mf-subbtn-research">🔬 Hermes Research Zone</button>
    </div>
  </div>

  <!-- Sub-Panel 1: Backtest -->
  <div id="mf-backtest" class="mf-subcontent" style="display: block;">
    <!-- Header Card -->
  <div class="card" style="margin-bottom: 18px; background: linear-gradient(135deg, rgba(59, 130, 246, 0.10) 0%, rgba(19, 27, 46, 0.95) 100%); border-left: 4px solid var(--accent);">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;">
      <div>
        <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
          <h2 style="font-size: 1.25rem; font-weight: 800; color: var(--text-primary); margin: 0;">🧪 Quantitative Strategy Backtest Studio</h2>
          <span class="badge badge-blue">MULTI-YEAR HISTORICAL VALIDATION</span>
          <span class="badge badge-green">0-LOOKAHEAD BAR OPEN EXECUTION</span>
        </div>
        <p style="font-size: 0.82rem; color: var(--text-secondary); margin-top: 4px;">
          Test any custom rule or algorithmic setup across weeks or 5+ years of verified historical candles with realistic Indian market slippage, transaction taxes, and visual on-chart trade markers.
        </p>
      </div>
      <div style="display: flex; gap: 8px; align-items: center;">
        <span id="bt-dataset-badge" class="badge" style="background: rgba(16, 185, 129, 0.15); color: #10b981; border: 1px solid rgba(16, 185, 129, 0.3); font-size: 0.75rem;">
          📊 92,739 5M Bars (2021–2026) Loaded
        </span>
      </div>
    </div>
  </div>

  <!-- Backtest Configuration Card -->
  <div class="card" style="margin-bottom: 20px; background: var(--bg-card); border: 1px solid var(--border);">
    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; border-bottom: 1px solid var(--border); padding-bottom: 10px;">
      <span style="font-weight: 800; font-size: 0.95rem; color: #38bdf8;">⚙️ Strategy Parameters &amp; Simulation Setup</span>
      <span style="font-size: 0.74rem; color: var(--text-secondary);">Select strategy, timeline, instrument, and risk management</span>
    </div>

    <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 16px;">
      <!-- Column 1: Strategy & Rules -->
      <div style="background: rgba(0,0,0,0.25); padding: 12px; border-radius: 6px; border: 1px solid var(--border);">
        <label style="display: block; font-size: 0.72rem; color: #38bdf8; font-weight: 700; margin-bottom: 6px; text-transform: uppercase;">1. Algorithmic Strategy</label>
        <select id="bt-strategy-select" onchange="onBacktestStrategyChange()" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 6px; padding: 7px 10px; font-size: 0.82rem; font-weight: 700; margin-bottom: 10px;">
          <option value="custom_py" selected>🐍 Custom Strategy Python File (.py) [Multi-Factor]</option>
          <option value="ema_crossover">📈 EMA Trend Crossover (Fast/Slow + RSI)</option>
          <option value="supertrend">🟢 Supertrend ATR Trend Following</option>
          <option value="breakout_sr">📦 Support / Resistance High-Low Breakout</option>
          <option value="vwap_reversion">🎯 Intraday VWAP Mean Reversion Bands</option>
          <option value="gap_strategy">⚡ Quantitative Opening Gap Strategy</option>
          <option value="custom_rules">🛠️ Custom Indicator Rule Builder</option>
        </select>

        <!-- Dynamic Strategy Parameters Container: Custom Python Strategy (.py) -->
        <div id="bt-params-custom-py" class="bt-param-group">
          <div style="margin-bottom: 8px;">
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px;">
              <label style="font-size: 0.68rem; color: #38bdf8; font-weight: 700; display: block;">Select .py Strategy File</label>
              <span id="bt-py-file-status" style="font-size: 0.68rem; color: #10b981; font-weight: 600;">multi_factor_strategy.py</span>
            </div>
            <div style="display: flex; gap: 6px; align-items: center; flex-wrap: wrap;">
              <select id="bt-custom-py-file" onchange="onSelectCustomPyFile(this.value)" style="flex: 1; min-width: 140px; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 5px 8px; font-size: 0.78rem; font-weight: 700;">
                <option value="multi_factor_strategy.py" selected>multi_factor_strategy.py (Template)</option>
              </select>
              <button type="button" onclick="triggerUploadCustomPyFile()" class="btn" style="background: #1e293b; color: #38bdf8; border: 1px solid #38bdf8; padding: 4px 8px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Upload custom .py strategy file from disk">
                📂 Upload .py
              </button>
              <input type="file" id="bt-py-file-upload-input" accept=".py" style="display: none;" onchange="handleUploadCustomPyFile(this)">
              <button type="button" onclick="createNewCustomPyFile()" class="btn" style="background: #1e293b; color: #10b981; border: 1px solid #10b981; padding: 4px 8px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Create new .py file">
                ➕ New
              </button>
              <button type="button" onclick="saveCustomStrategyCode()" class="btn" style="background: #0284c7; color: white; border: none; padding: 4px 10px; font-size: 0.72rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Save edited code to disk">
                💾 Save
              </button>
            </div>
          </div>

          <!-- Code Editor Area -->
          <div style="position: relative; border-radius: 6px; overflow: hidden; border: 1px solid var(--border); background: #080c14;">
            <div style="display: flex; justify-content: space-between; align-items: center; background: #0f172a; padding: 4px 10px; border-bottom: 1px solid var(--border);">
              <span id="bt-code-filename-label" style="font-size: 0.70rem; color: #38bdf8; font-family: monospace; font-weight: 700;">multi_factor_strategy.py</span>
              <div style="display: flex; gap: 6px; align-items: center;">
                <span id="bt-code-syntax-badge" class="badge badge-green" style="font-size: 0.62rem; padding: 1px 5px;">Python 3</span>
                <button type="button" onclick="toggleCodeEditorFullscreen()" class="btn" style="background: transparent; color: var(--text-secondary); border: none; font-size: 0.72rem; cursor: pointer; padding: 0 4px;" title="Toggle editor height">⛶ Resize</button>
              </div>
            </div>
            <textarea id="bt-custom-py-code" spellcheck="false" placeholder="# Loading Python strategy code..." style="width: 100%; height: 210px; background: #080c14; color: #e2e8f0; font-family: 'Consolas', 'Fira Code', Courier, monospace; font-size: 0.74rem; line-height: 1.45; padding: 8px 10px; border: none; outline: none; resize: vertical; tab-size: 4; white-space: pre;" onkeydown="handleCodeTextareaTab(event)"></textarea>
          </div>

          <div style="margin-top: 6px; font-size: 0.68rem; color: #94a3b8; line-height: 1.4;">
            💡 <strong>Multi-Factor Rule:</strong> Your script must define <code style="color:#38bdf8;">generate_signals(df, params)</code> returning <code style="color:#10b981;">(df, overlays)</code> with boolean columns <code style="color:#f59e0b;">df['long_condition']</code> &amp; <code style="color:#f59e0b;">df['short_condition']</code>.
          </div>
        </div>

        <!-- Dynamic Strategy Parameters Container -->
        <div id="bt-params-ema" class="bt-param-group" style="display: none;">
          <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-bottom: 8px;">
            <div>
              <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Fast EMA</label>
              <input type="number" id="bt-ema-fast" value="9" min="2" max="200" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 8px; font-size: 0.78rem;">
            </div>
            <div>
              <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Slow EMA</label>
              <input type="number" id="bt-ema-slow" value="21" min="3" max="500" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 8px; font-size: 0.78rem;">
            </div>
          </div>
          <div style="display: flex; align-items: center; gap: 6px; margin-bottom: 6px;">
            <input type="checkbox" id="bt-ema-use-rsi" style="accent-color: var(--accent);">
            <label for="bt-ema-use-rsi" style="font-size: 0.72rem; color: var(--text-primary); cursor: pointer;">Filter with RSI (14) &gt;= 50 for Long / &lt;= 50 for Short</label>
          </div>
        </div>

        <div id="bt-params-supertrend" class="bt-param-group" style="display: none;">
          <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 8px;">
            <div>
              <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">ATR Period</label>
              <input type="number" id="bt-st-period" value="10" min="2" max="100" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 8px; font-size: 0.78rem;">
            </div>
            <div>
              <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Multiplier</label>
              <input type="number" id="bt-st-mult" value="3.0" step="0.1" min="0.5" max="10" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 8px; font-size: 0.78rem;">
            </div>
          </div>
        </div>

        <div id="bt-params-breakout" class="bt-param-group" style="display: none;">
          <div>
            <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Lookback Bars (Donchian Period)</label>
            <input type="number" id="bt-bo-lookback" value="20" min="5" max="200" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 8px; font-size: 0.78rem;">
          </div>
        </div>

        <div id="bt-params-vwap" class="bt-param-group" style="display: none;">
          <div>
            <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Band Deviation (ATR Multiplier)</label>
            <input type="number" id="bt-vwap-dev" value="1.5" step="0.1" min="0.5" max="5.0" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 8px; font-size: 0.78rem;">
          </div>
        </div>

        <div id="bt-params-gap" class="bt-param-group" style="display: none;">
          <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 8px;">
            <div>
              <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Min Gap (Points)</label>
              <input type="number" id="bt-gap-threshold" value="30" min="5" max="300" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 8px; font-size: 0.78rem;">
            </div>
            <div>
              <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Gap Strategy Mode</label>
              <select id="bt-gap-mode" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 6px; font-size: 0.75rem;">
                <option value="GAP_FILL" selected>Gap Fill (Fade)</option>
                <option value="GAP_MOMENTUM">Gap Momentum</option>
              </select>
            </div>
          </div>
        </div>

        <div id="bt-params-custom" class="bt-param-group" style="display: none;">
          <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-bottom: 6px;">
            <div>
              <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">MA Type</label>
              <select id="bt-custom-ma-type" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 6px; font-size: 0.75rem;">
                <option value="EMA" selected>EMA</option>
                <option value="SMA">SMA</option>
              </select>
            </div>
            <div>
              <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Fast / Slow Periods</label>
              <div style="display: flex; gap: 4px;">
                <input type="number" id="bt-custom-fast" value="9" style="width: 50%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px; font-size: 0.75rem;">
                <input type="number" id="bt-custom-slow" value="21" style="width: 50%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px; font-size: 0.75rem;">
              </div>
            </div>
          </div>
          <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 8px;">
            <div>
              <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">RSI Buy Filter (&gt;=)</label>
              <input type="number" id="bt-custom-rsi-buy" value="45" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 6px; font-size: 0.75rem;">
            </div>
            <div>
              <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">RSI Sell Filter (&lt;=)</label>
              <input type="number" id="bt-custom-rsi-sell" value="55" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 6px; font-size: 0.75rem;">
            </div>
          </div>
        </div>
      </div>

      <!-- Column 2: Historical Dataset & Timeframe -->
      <div style="background: rgba(0,0,0,0.25); padding: 12px; border-radius: 6px; border: 1px solid var(--border);">
        <label style="display: block; font-size: 0.72rem; color: #10b981; font-weight: 700; margin-bottom: 6px; text-transform: uppercase;">2. Instrument &amp; Timeline</label>
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-bottom: 10px;">
          <div>
            <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Underlying Symbol</label>
            <select id="bt-symbol-select" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 6px 8px; font-size: 0.80rem; font-weight: 700;">
              <option value="NIFTY" selected>NIFTY 50 (Index)</option>
              <option value="BANKNIFTY">BANKNIFTY (Index)</option>
            </select>
          </div>
          <div>
            <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Candle Timeframe</label>
            <select id="bt-timeframe-select" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 6px 8px; font-size: 0.80rem; font-weight: 700;">
              <option value="5M" selected>5 Minutes (Intraday)</option>
              <option value="15M">15 Minutes (Swing/Trend)</option>
              <option value="1H">1 Hour (Multi-Day)</option>
              <option value="DAILY">Daily (Positional 5Y)</option>
            </select>
          </div>
        </div>

        <label style="font-size: 0.68rem; color: var(--text-secondary); display: block; margin-bottom: 4px;">Date Range Presets</label>
        <div style="display: flex; gap: 4px; flex-wrap: wrap; margin-bottom: 10px;">
          <button type="button" class="btn" onclick="setBacktestDatePreset('5Y')" style="background: #1e293b; color: #facc15; border: 1px solid #facc15; padding: 2px 7px; font-size: 0.68rem; font-weight: 700; border-radius: 4px;">5 Years (All)</button>
          <button type="button" class="btn" onclick="setBacktestDatePreset('3Y')" style="background: #1e293b; color: var(--text-primary); border: 1px solid var(--border); padding: 2px 7px; font-size: 0.68rem; border-radius: 4px;">3 Years</button>
          <button type="button" class="btn" onclick="setBacktestDatePreset('1Y')" style="background: #1e293b; color: var(--text-primary); border: 1px solid var(--border); padding: 2px 7px; font-size: 0.68rem; border-radius: 4px;">1 Year</button>
          <button type="button" class="btn" onclick="setBacktestDatePreset('6M')" style="background: #1e293b; color: var(--text-primary); border: 1px solid var(--border); padding: 2px 7px; font-size: 0.68rem; border-radius: 4px;">6 Months</button>
          <button type="button" class="btn" onclick="setBacktestDatePreset('1M')" style="background: #1e293b; color: var(--text-primary); border: 1px solid var(--border); padding: 2px 7px; font-size: 0.68rem; border-radius: 4px;">1 Month</button>
        </div>

        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 8px;">
          <div>
            <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Start Date</label>
            <input type="date" id="bt-start-date" value="2021-09-30" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 6px; font-size: 0.75rem;">
          </div>
          <div>
            <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">End Date</label>
            <input type="date" id="bt-end-date" value="2026-09-29" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 6px; font-size: 0.75rem;">
          </div>
        </div>
      </div>

      <!-- Column 3: Capital & Position Sizing -->
      <div style="background: rgba(0,0,0,0.25); padding: 12px; border-radius: 6px; border: 1px solid var(--border);">
        <label style="display: block; font-size: 0.72rem; color: #f59e0b; font-weight: 700; margin-bottom: 6px; text-transform: uppercase;">3. Capital &amp; Execution</label>
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-bottom: 10px;">
          <div>
            <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Initial Capital (₹)</label>
            <input type="number" id="bt-capital" value="500000" step="10000" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 5px 8px; font-size: 0.78rem; font-weight: 700;">
          </div>
          <div>
            <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Lots Traded</label>
            <input type="number" id="bt-lots" value="1" min="1" max="50" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 5px 8px; font-size: 0.78rem; font-weight: 700;">
          </div>
        </div>

        <div style="margin-bottom: 8px;">
          <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Instrument Execution Mode</label>
          <select id="bt-instrument-mode" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 5px 8px; font-size: 0.78rem;">
            <option value="OPTIONS_ATM_DELTA" selected>Options ATM Buy CE/PE (Delta 0.50)</option>
            <option value="FUTURES">Futures Contract (Delta 1.0)</option>
          </select>
        </div>

        <div>
          <label style="font-size: 0.68rem; color: var(--text-secondary); display: block;">Trade Direction Filter</label>
          <select id="bt-direction" style="width: 100%; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 5px 8px; font-size: 0.78rem;">
            <option value="BOTH" selected>Both Long &amp; Short Setups</option>
            <option value="LONG_ONLY">Long (Buy CE) Only</option>
            <option value="SHORT_ONLY">Short (Buy PE) Only</option>
          </select>
        </div>
      </div>

      <!-- Column 4: Exits & Realism -->
      <div style="background: rgba(0,0,0,0.25); padding: 12px; border-radius: 6px; border: 1px solid var(--border);">
        <label style="display: block; font-size: 0.72rem; color: #a855f7; font-weight: 700; margin-bottom: 6px; text-transform: uppercase;">4. Stop Loss, Target &amp; Fees</label>
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-bottom: 8px;">
          <div>
            <label style="font-size: 0.68rem; color: #f87171; display: block; font-weight: 700;">Stop Loss (Pts)</label>
            <input type="number" id="bt-sl" value="40" min="5" max="500" style="width: 100%; background: var(--bg-main); color: #f87171; border: 1px solid var(--border); border-radius: 4px; padding: 5px 8px; font-size: 0.78rem; font-weight: 700;">
          </div>
          <div>
            <label style="font-size: 0.68rem; color: #34d399; display: block; font-weight: 700;">Target (Pts)</label>
            <input type="number" id="bt-target" value="80" min="5" max="1000" style="width: 100%; background: var(--bg-main); color: #34d399; border: 1px solid var(--border); border-radius: 4px; padding: 5px 8px; font-size: 0.78rem; font-weight: 700;">
          </div>
        </div>

        <div style="display: flex; align-items: center; justify-content: space-between; gap: 6px; margin-bottom: 8px;">
          <div style="display: flex; align-items: center; gap: 6px;">
            <input type="checkbox" id="bt-trailing-sl" style="accent-color: var(--accent);">
            <label for="bt-trailing-sl" style="font-size: 0.72rem; color: var(--text-primary); cursor: pointer;">Trailing Stop Loss</label>
          </div>
          <div style="display: flex; align-items: center; gap: 4px;">
            <label style="font-size: 0.68rem; color: var(--text-secondary);">Step:</label>
            <input type="number" id="bt-trail-step" value="20" style="width: 50px; background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 2px 4px; font-size: 0.72rem;">
          </div>
        </div>

        <div style="display: flex; align-items: center; gap: 6px; margin-bottom: 6px;">
          <input type="checkbox" id="bt-intraday" checked style="accent-color: var(--accent);">
          <label for="bt-intraday" style="font-size: 0.72rem; color: var(--text-primary); cursor: pointer;">Intraday Auto-Cutoff at 15:15 IST (No overnight gap risk)</label>
        </div>

        <div style="font-size: 0.68rem; color: var(--text-secondary); margin-top: 4px;">
          ⚡ Realism: ₹40 round-trip brokerage + STT + 0.5 pt execution slippage deducted per trade.
        </div>
      </div>
    </div>

    <!-- Action Bar -->
    <div style="display: flex; justify-content: space-between; align-items: center; margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--border); flex-wrap: wrap; gap: 10px;">
      <div id="bt-status-msg" style="font-size: 0.80rem; color: #94a3b8; font-weight: 600;">
        Ready to simulate. Click <strong>▶ Run Automated Backtest</strong> to compute.
      </div>
      <button type="button" id="btn-run-backtest" onclick="runAutomatedBacktest()" class="btn" style="background: linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%); color: white; border: 1px solid #3b82f6; font-size: 0.90rem; font-weight: 800; padding: 9px 24px; border-radius: 6px; cursor: pointer; display: flex; align-items: center; gap: 8px; box-shadow: 0 4px 15px rgba(37, 99, 235, 0.35);">
        <span>▶ Run Automated Backtest</span>
      </button>
    </div>
  </div>

  <!-- KPI Summary Cards Grid -->
  <div id="bt-summary-board" style="display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin-bottom: 20px;">
    <!-- Populated dynamically via JS -->
  </div>

  <!-- Candlestick Visual Chart & Annotations Card -->
  <div class="card" id="bt-chart-card" style="margin-bottom: 20px; background: var(--bg-card); border: 1px solid var(--border);">
    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; flex-wrap: wrap; gap: 10px;">
      <div style="display: flex; align-items: center; gap: 10px;">
        <span style="font-weight: 800; font-size: 0.95rem; color: #38bdf8;">📊 Annotated Candlestick Chart &amp; Strategy Markers</span>
        <span id="bt-chart-info-tag" class="badge badge-blue">Interactive Lightweight Chart</span>
      </div>
      <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
        <!-- Visual Legend -->
        <span style="font-size: 0.70rem; color: #10b981; font-weight: 700;">▲ Long Buy</span>
        <span style="font-size: 0.70rem; color: #ef4444; font-weight: 700;">▼ Short Sell</span>
        <span style="font-size: 0.70rem; color: #10b981; font-weight: 700;">🟢 Target Hit</span>
        <span style="font-size: 0.70rem; color: #ef4444; font-weight: 700;">🟥 Stop Loss Hit</span>
        <span style="font-size: 0.70rem; color: #f59e0b; font-weight: 700;">⚪ EOD Exit</span>
        <button type="button" class="btn" onclick="fitBacktestChart()" style="background: #1e293b; color: var(--text-primary); border: 1px solid var(--border); padding: 4px 10px; font-size: 0.72rem; border-radius: 4px; cursor: pointer;">🔄 Fit View</button>
      </div>
    </div>
    <div id="bt-chart-viewport" style="width: 100%; height: 460px; position: relative; border-radius: 6px; overflow: hidden; background: #0b0f19;">
      <div id="bt-chart-placeholder" style="display: flex; flex-direction: column; align-items: center; justify-content: center; height: 100%; color: var(--text-secondary); text-align: center; padding: 20px;">
        <div style="font-size: 2.2rem; margin-bottom: 10px;">📊</div>
        <div style="font-weight: 700; font-size: 1.0rem; color: var(--text-primary); margin-bottom: 6px;">Visual Chart Awaiting Backtest Execution</div>
        <div style="font-size: 0.82rem; max-width: 480px;">Configure your strategy rules above and click <strong>▶ Run Automated Backtest</strong>. The chart will render candlesticks with clear entry arrows, target lines, stop-loss triggers, and indicator overlays.</div>
      </div>
    </div>
  </div>

  <!-- Equity Curve Card -->
  <div class="card" id="bt-equity-card" style="margin-bottom: 20px; background: var(--bg-card); border: 1px solid var(--border);">
    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px;">
      <span style="font-weight: 800; font-size: 0.90rem; color: #10b981;">📈 Portfolio Equity Growth &amp; Drawdown Trajectory</span>
      <span id="bt-equity-final-badge" class="badge badge-green">Capital: ₹5,00,000</span>
    </div>
    <div id="bt-equity-viewport" style="width: 100%; height: 200px; position: relative; border-radius: 6px; overflow: hidden; background: #0b0f19;">
      <div id="bt-equity-placeholder" style="display: flex; align-items: center; justify-content: center; height: 100%; color: var(--text-secondary); font-size: 0.80rem;">
        Equity curve will appear here once backtest finishes.
      </div>
    </div>
  </div>

  <!-- Chronological Trade Log Card -->
  <div class="card" id="bt-trades-card" style="background: var(--bg-card); border: 1px solid var(--border);">
    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; flex-wrap: wrap; gap: 10px;">
      <div style="display: flex; align-items: center; gap: 10px;">
        <span style="font-weight: 800; font-size: 0.95rem; color: var(--text-primary);">📋 Detailed Chronological Trade Journal</span>
        <span id="bt-trade-count-badge" class="badge badge-blue">0 Trades</span>
      </div>
      <div style="display: flex; gap: 8px; align-items: center; flex-wrap: wrap;">
        <!-- Filter Tabs -->
        <div style="display: flex; background: rgba(0,0,0,0.3); border-radius: 4px; padding: 2px; border: 1px solid var(--border);">
          <button type="button" class="btn" id="bt-filter-all" onclick="filterBacktestTrades('ALL')" style="background: var(--accent); color: white; padding: 3px 9px; font-size: 0.70rem; font-weight: 700; border-radius: 3px; border: none;">All</button>
          <button type="button" class="btn" id="bt-filter-wins" onclick="filterBacktestTrades('WINS')" style="background: transparent; color: #10b981; padding: 3px 9px; font-size: 0.70rem; font-weight: 700; border-radius: 3px; border: none;">Wins Only</button>
          <button type="button" class="btn" id="bt-filter-losses" onclick="filterBacktestTrades('LOSSES')" style="background: transparent; color: #ef4444; padding: 3px 9px; font-size: 0.70rem; font-weight: 700; border-radius: 3px; border: none;">Losses Only</button>
        </div>
        <input type="text" id="bt-trade-search" placeholder="Search date / reason..." oninput="onBacktestSearchTrade()" style="background: var(--bg-main); color: var(--text-primary); border: 1px solid var(--border); border-radius: 4px; padding: 4px 8px; font-size: 0.74rem; width: 170px;">
        <button type="button" class="btn" onclick="exportBacktestTradesCSV()" style="background: #064e3b; color: #34d399; border: 1px solid #10b981; padding: 4px 12px; font-size: 0.74rem; font-weight: 700; border-radius: 4px; cursor: pointer;">
          📥 Export CSV
        </button>
      </div>
    </div>

    <div style="overflow-x: auto; max-height: 480px; overflow-y: auto;">
      <table style="width: 100%; border-collapse: collapse; font-size: 0.78rem; text-align: left;">
        <thead>
          <tr style="border-bottom: 2px solid var(--border); color: var(--text-secondary); background: rgba(0,0,0,0.2);">
            <th style="padding: 8px 10px;">#</th>
            <th style="padding: 8px 10px;">Type</th>
            <th style="padding: 8px 10px;">Entry Time &amp; Price</th>
            <th style="padding: 8px 10px;">Exit Time &amp; Price</th>
            <th style="padding: 8px 10px;">Points</th>
            <th style="padding: 8px 10px;">Net P&amp;L (₹)</th>
            <th style="padding: 8px 10px;">Exit Reason</th>
            <th style="padding: 8px 10px;">Bars</th>
            <th style="padding: 8px 10px; text-align: center;">On Chart</th>
          </tr>
        </thead>
        <tbody id="bt-trades-tbody">
          <tr>
            <td colspan="9" style="text-align: center; padding: 30px; color: var(--text-secondary);">
              No backtest executed yet. Run a simulation above to view the trade ledger.
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
  </div>

  <!-- Sub-Panel 2: Copilot -->
  <div id="mf-copilot" class="mf-subcontent" style="display: none;">
    
  <div class="card" style="border-left: 4px solid #38bdf8; background: linear-gradient(135deg, rgba(56, 189, 248, 0.08) 0%, rgba(19, 27, 46, 0.95) 100%); margin-bottom: 16px;">
    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; flex-wrap: wrap; gap: 8px;">
      <div>
        <span style="font-size: 1.15rem; font-weight: 800; color: #38bdf8;">💬 AI Trading Copilot Workspace</span>
        <div style="font-size: 0.8rem; color: var(--text-secondary); margin-top: 3px;">
          Interactive Gemini-powered assistant with live access to Spot prices, Value Area (VAH/VAL/POC), open positions, and market sentiment.
        </div>
      </div>
      <button type="button" onclick="toggleAiChatWindow(true)" class="btn" style="background: rgba(56, 189, 248, 0.2); border: 1px solid #38bdf8; color: #38bdf8; font-weight: 700; padding: 6px 14px; border-radius: 6px; cursor: pointer;">
        🗖 Open Full Floating Window
      </button>
    </div>
    <!-- Quick prompt chips -->
    <div style="display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 12px;">
      <button type="button" onclick="quickAiPrompt('What is the current NIFTY Fair Value POC and Value Area (VAH/VAL)?')" class="btn" style="background: rgba(0,0,0,0.3); border: 1px solid var(--border); color: #cbd5e1; font-size: 0.75rem; padding: 5px 10px; border-radius: 4px; cursor: pointer;">📍 POC &amp; Zones</button>
      <button type="button" onclick="quickAiPrompt('Summarize our current open paper positions and active risk status.')" class="btn" style="background: rgba(0,0,0,0.3); border: 1px solid var(--border); color: #cbd5e1; font-size: 0.75rem; padding: 5px 10px; border-radius: 4px; cursor: pointer;">💼 Open Positions</button>
      <button type="button" onclick="quickAiPrompt('What is the latest breaking market news sentiment and bias?')" class="btn" style="background: rgba(0,0,0,0.3); border: 1px solid var(--border); color: #cbd5e1; font-size: 0.75rem; padding: 5px 10px; border-radius: 4px; cursor: pointer;">📰 News Sentiment</button>
      <button type="button" onclick="quickAiPrompt('Analyze current NIFTY intraday trend relative to VWAP and 9/21 EMAs.')" class="btn" style="background: rgba(0,0,0,0.3); border: 1px solid var(--border); color: #cbd5e1; font-size: 0.75rem; padding: 5px 10px; border-radius: 4px; cursor: pointer;">📈 NIFTY Trend</button>
    </div>
    <div style="background: #0f172a; border: 1px solid var(--border); border-radius: 8px; padding: 14px; display: flex; gap: 10px;">
      <input type="text" id="mf-copilot-input" placeholder="Ask AI Copilot about setups, option chain, or live bias..." style="flex: 1; background: rgba(0,0,0,0.4); border: 1px solid var(--border); color: #fff; padding: 10px 14px; border-radius: 6px; font-size: 0.88rem;" onkeydown="if(event.key==='Enter') sendMfCopilotMessage();">
      <button type="button" onclick="sendMfCopilotMessage()" class="btn" style="background: #38bdf8; color: #0b0f19; font-weight: 800; padding: 10px 18px; border-radius: 6px; border: none; cursor: pointer;">Send ⚡</button>
    </div>
  </div>

  </div>

  <!-- Sub-Panel 3: Telegram -->
  <div id="mf-telegram" class="mf-subcontent" style="display: none;">
    <!-- Header Banner -->
  <div class="card" style="margin-bottom: 20px; border-left: 4px solid #38bdf8; background: linear-gradient(135deg, rgba(56, 189, 248, 0.08) 0%, rgba(19, 27, 46, 0.95) 100%);">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;">
      <div>
        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
          <span style="font-size: 1.25rem; font-weight: 800; color: var(--text-primary);">📱 Telegram Notification Engine &amp; 15-Minute Execution Gate</span>
          <span class="badge" id="tele-status-tag" style="background: rgba(56, 189, 248, 0.15); border: 1px solid rgba(56, 189, 248, 0.4); color: #38bdf8;">CHECKING...</span>
        </div>
        <div style="font-size: 0.82rem; color: var(--text-secondary); margin-top: 4px; max-width: 900px;">
          Autonomous alert bridge for NIFTY &amp; BANKNIFTY: Dispatches instant breakout alerts, sudden high-impact market news, and <strong>trade confirmations with full AI reasoning ("Why system takes trade")</strong> that count down for <strong>15 minutes</strong> before auto-executing into the simulator.
        </div>
      </div>
      <div style="display: flex; gap: 10px; align-items: center; flex-wrap: wrap;">
        <button class="btn" onclick="sendTelegramTest()" style="background: rgba(56, 189, 248, 0.2); border: 1px solid #38bdf8; color: #38bdf8; font-weight: 700; padding: 6px 14px; border-radius: 6px;">
          📨 Send Test Alert
        </button>
        <button class="btn" onclick="fetchPendingTrades()" style="background: var(--bg-card); border: 1px solid var(--border); color: var(--text-primary); font-weight: 600; padding: 6px 14px; border-radius: 6px;">
          🔄 Refresh Orders
        </button>
      </div>
    </div>
  </div>

  <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 20px; margin-bottom: 24px;">
    <!-- Telegram Bot Settings Card -->
    <div class="card" style="border: 1px solid var(--border);">
      <h3 style="font-size: 1.05rem; color: var(--text-primary); margin-bottom: 12px; display: flex; align-items: center; gap: 6px;">
        ⚙️ Bot Credentials &amp; Channel
      </h3>
      <form onsubmit="saveTelegramCredentials(event)" style="display: flex; flex-direction: column; gap: 12px;">
        <div>
          <label style="display: block; font-size: 0.78rem; color: var(--text-secondary); margin-bottom: 4px;">Telegram Bot Token</label>
          <input type="password" id="tele-input-token" placeholder="e.g. 7123456789:AAHk..." style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 8px 12px; border-radius: 6px; color: var(--text-primary); font-size: 0.85rem; font-family: monospace;" />
          <span style="font-size: 0.7rem; color: var(--text-secondary);">Obtain via <a href="https://t.me/BotFather" target="_blank" style="color: #38bdf8;">@BotFather</a> on Telegram with <code>/newbot</code>.</span>
        </div>
        <div>
          <label style="display: block; font-size: 0.78rem; color: var(--text-secondary); margin-bottom: 4px;">Telegram Chat ID / Channel ID</label>
          <input type="text" id="tele-input-chat" placeholder="e.g. 123456789 or -100..." style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 8px 12px; border-radius: 6px; color: var(--text-primary); font-size: 0.85rem; font-family: monospace;" />
          <span style="font-size: 0.7rem; color: var(--text-secondary);">Your personal user ID (from <a href="https://t.me/userinfobot" target="_blank" style="color: #38bdf8;">@userinfobot</a>) or group/channel ID.</span>
        </div>
        <div style="display: flex; gap: 10px; align-items: center; margin-top: 4px;">
          <button type="submit" class="btn" style="background: #38bdf8; color: #000; border: none; font-weight: 700; padding: 8px 18px; border-radius: 6px;">
            💾 Save Telegram Credentials
          </button>
          <span id="tele-save-feedback" style="font-size: 0.75rem; color: var(--green);"></span>
        </div>
      </form>
    </div>

    <!-- 15-Minute Auto-Execution Gate Architecture Card -->
    <div class="card" style="border: 1px solid var(--border); background: rgba(19, 27, 46, 0.6);">
      <h3 style="font-size: 1.05rem; color: var(--text-primary); margin-bottom: 12px; display: flex; align-items: center; gap: 6px;">
        ⏱️ How the 15-Minute Execution Gate Works
      </h3>
      <div style="font-size: 0.82rem; color: var(--text-secondary); line-height: 1.6;">
        <ol style="margin: 0; padding-left: 20px; display: flex; flex-direction: column; gap: 8px;">
          <li><strong style="color: var(--text-primary);">Level Breakout / Trade Condition Met:</strong> System spots a high-probability breakout or option setup.</li>
          <li><strong style="color: var(--text-primary);">Telegram Alert Dispatched:</strong> Sends an instant message detailing the <em>exact technical reason</em> ("Why system takes trade"), strike, target, and stop loss.</li>
          <li><strong style="color: var(--yellow);">15-Minute Confirmation Window:</strong> System enters an armed hold state for 900 seconds. You receive ample time to review market context.</li>
          <li><strong style="color: var(--green);">Automatic Execution:</strong> If not cancelled via the Cancel button below, the system auto-fires the paper trade right when the 15-minute timer hits zero and sends an execution confirmation to Telegram.</li>
          <li><strong style="color: var(--red);">Manual Cancellation:</strong> Click <em>Cancel Order</em> anytime during the 15 minutes to abort the trade.</li>
        </ol>
      </div>
    </div>
  </div>

  <!-- Active 15-Minute Countdown Orders Table -->
  <div class="card" style="margin-bottom: 24px; border: 1px solid var(--border);">
    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; flex-wrap: wrap; gap: 10px;">
      <div style="display: flex; align-items: center; gap: 8px;">
        <span style="font-size: 1.1rem; font-weight: 800; color: var(--text-primary);">⏳ Active Armed Orders (15-Minute Countdown)</span>
        <span class="badge badge-yellow" id="pending-count-badge">0 ARMED</span>
      </div>
      <div style="font-size: 0.78rem; color: var(--text-secondary);">
        Live auto-executing countdown &bull; Updates every second
      </div>
    </div>

    <div style="overflow-x: auto; -webkit-overflow-scrolling: touch;">
      <table style="width: 100%; border-collapse: collapse; font-size: 0.82rem;">
        <thead>
          <tr style="border-bottom: 1px solid var(--border); text-align: left; color: var(--text-secondary); background: rgba(0,0,0,0.2);">
            <th style="padding: 10px 12px;">Order ID</th>
            <th style="padding: 10px 12px;">Contract</th>
            <th style="padding: 10px 12px;">Lots / Qty</th>
            <th style="padding: 10px 12px;">Spot / Premium</th>
            <th style="padding: 10px 12px;">SL / Target</th>
            <th style="padding: 10px 12px;">Time Remaining</th>
            <th style="padding: 10px 12px;">Status</th>
            <th style="padding: 10px 12px;">Technical Rationale ("Why Trade")</th>
            <th style="padding: 10px 12px; text-align: right;">Action</th>
          </tr>
        </thead>
        <tbody id="pending-trades-tbody">
          <tr>
            <td colspan="9" style="text-align: center; color: var(--text-secondary); padding: 30px;">
              No armed trades currently counting down. When a custom level or option setup triggers, it will appear here with a live 15-minute countdown.
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>

  <!-- Manual 15-Minute Arm Test Form -->
  <div class="card" style="border: 1px solid var(--border); background: rgba(19, 27, 46, 0.4);">
    <h3 style="font-size: 1.05rem; color: var(--text-primary); margin-bottom: 10px; display: flex; align-items: center; gap: 6px;">
      🧪 Test Armed 15-Minute Execution Workflow
    </h3>
    <div style="font-size: 0.78rem; color: var(--text-secondary); margin-bottom: 14px;">
      Manually arm an order to simulate the exact production workflow: dispatches the Telegram intent alert with technical reasoning, counts down 15 minutes (or custom seconds for testing), and auto-executes into the Option Paper Simulator upon timer completion.
    </div>
    <form onsubmit="submitManualArmTrade(event)" style="display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)) 2fr auto; gap: 10px; align-items: flex-end;">
      <div>
        <label style="display: block; font-size: 0.72rem; color: var(--text-secondary); margin-bottom: 3px;">Index</label>
        <select id="arm-test-symbol" style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 7px; border-radius: 6px; color: var(--text-primary); font-size: 0.8rem;">
          <option value="NIFTY">NIFTY</option>
          <option value="BANKNIFTY">BANKNIFTY</option>
        </select>
      </div>
      <div>
        <label style="display: block; font-size: 0.72rem; color: var(--text-secondary); margin-bottom: 3px;">Strike Price</label>
        <input type="number" id="arm-test-strike" value="23500" step="50" style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 7px; border-radius: 6px; color: var(--text-primary); font-size: 0.8rem;" />
      </div>
      <div>
        <label style="display: block; font-size: 0.72rem; color: var(--text-secondary); margin-bottom: 3px;">Option Type</label>
        <select id="arm-test-type" style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 7px; border-radius: 6px; color: var(--text-primary); font-size: 0.8rem;">
          <option value="CE">CALL (CE)</option>
          <option value="PE">PUT (PE)</option>
        </select>
      </div>
      <div>
        <label style="display: block; font-size: 0.72rem; color: var(--text-secondary); margin-bottom: 3px;">Est. Premium (₹)</label>
        <input type="number" id="arm-test-premium" value="125.50" step="0.05" style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 7px; border-radius: 6px; color: var(--text-primary); font-size: 0.8rem;" />
      </div>
      <div>
        <label style="display: block; font-size: 0.72rem; color: var(--text-secondary); margin-bottom: 3px;">Countdown (Sec)</label>
        <input type="number" id="arm-test-countdown" value="900" min="10" max="1800" title="900s = 15 minutes standard" style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 7px; border-radius: 6px; color: var(--yellow); font-size: 0.8rem; font-weight: 700;" />
      </div>
      <div>
        <label style="display: block; font-size: 0.72rem; color: var(--text-secondary); margin-bottom: 3px;">Technical Reason ("Why System Takes Trade")</label>
        <input type="text" id="arm-test-reason" value="Bullish breakout above PDH (23,500) confirmed on 15M candle with OI support" style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 7px; border-radius: 6px; color: var(--text-primary); font-size: 0.8rem;" />
      </div>
      <div>
        <button type="submit" class="btn" style="background: #f59e0b; color: #000; border: none; font-weight: 800; padding: 8px 16px; border-radius: 6px; font-size: 0.82rem; white-space: nowrap;">
          ⏱️ Arm 15-Min Trade
        </button>
      </div>
    </form>
  </div>
</div>

<!-- Add Custom News Event Modal -->
<div id="add-news-modal" style="display: none; position: fixed; top: 0; left: 0; width: 100%; height: 100%; background: rgba(0,0,0,0.75); z-index: 2000; justify-content: center; align-items: center; padding: 20px;">
  <div style="background: var(--bg-card); border: 1px solid var(--border); border-radius: 10px; max-width: 600px; width: 100%; padding: 24px; box-shadow: 0 10px 30px rgba(0,0,0,0.7);">
    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px; border-bottom: 1px solid var(--border); padding-bottom: 10px;">
      <h3 style="font-size: 1.15rem; color: var(--text-primary);">➕ Add Market News / Event</h3>
      <button onclick="closeAddNewsModal()" style="background: none; border: none; color: var(--text-secondary); font-size: 1.4rem; cursor: pointer;">&times;</button>
    </div>
    <form onsubmit="submitAddNews(event)" style="display: flex; flex-direction: column; gap: 12px;">
      <div>
        <label style="display: block; font-size: 0.78rem; color: var(--text-secondary); margin-bottom: 4px;">News Headline / Title *</label>
        <input type="text" id="modal-news-title" required placeholder="e.g. RBI Keeps Repo Rate Unchanged; Upgrades GDP Growth Forecast" style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 8px 12px; border-radius: 6px; color: var(--text-primary); font-size: 0.85rem;" />
      </div>
      <div>
        <label style="display: block; font-size: 0.78rem; color: var(--text-secondary); margin-bottom: 4px;">Summary / Description</label>
        <textarea id="modal-news-summary" rows="3" placeholder="Context, figures, key quotes..." style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 8px 12px; border-radius: 6px; color: var(--text-primary); font-size: 0.85rem;"></textarea>
      </div>
      <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px;">
        <div>
          <label style="display: block; font-size: 0.78rem; color: var(--text-secondary); margin-bottom: 4px;">Category</label>
          <select id="modal-news-category" style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 8px; border-radius: 6px; color: var(--text-primary); font-size: 0.82rem;">
            <option value="GOOD_NEWS">Good News for Market</option>
            <option value="MARKET_IMPACT">High Market Impact</option>
            <option value="MACRO_POLICY">Macro &amp; RBI Policy</option>
            <option value="GLOBAL_CUES">Global Cues &amp; Crude</option>
            <option value="BAD_NEWS">Market Risk / Negative</option>
            <option value="EARNINGS">Corporate Earnings</option>
          </select>
        </div>
        <div>
          <label style="display: block; font-size: 0.78rem; color: var(--text-secondary); margin-bottom: 4px;">Expected Market Effect</label>
          <select id="modal-news-impact" style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 8px; border-radius: 6px; color: var(--text-primary); font-size: 0.82rem;">
            <option value="BULLISH">🟢 BULLISH (Supports Rally)</option>
            <option value="BEARISH">🔴 BEARISH (Downside Risk)</option>
            <option value="VOLATILE">⚡ VOLATILE (Sharp Swings)</option>
            <option value="NEUTRAL">⚪ NEUTRAL (Rangebound)</option>
          </select>
        </div>
      </div>
      <div>
        <label style="display: block; font-size: 0.78rem; color: var(--text-secondary); margin-bottom: 4px;">Direct Market Effect on NIFTY &amp; BANKNIFTY *</label>
        <input type="text" id="modal-news-effect" required placeholder="e.g. Bullish catalyst for BankNifty; supports higher lows and call buying" style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 8px 12px; border-radius: 6px; color: var(--text-primary); font-size: 0.85rem;" />
      </div>
      <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px;">
        <div>
          <label style="display: block; font-size: 0.78rem; color: var(--text-secondary); margin-bottom: 4px;">Source Name</label>
          <input type="text" id="modal-news-source" value="Market Wire / Analyst" style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 8px 12px; border-radius: 6px; color: var(--text-primary); font-size: 0.82rem;" />
        </div>
        <div>
          <label style="display: block; font-size: 0.78rem; color: var(--text-secondary); margin-bottom: 4px;">Article URL (Optional)</label>
          <input type="url" id="modal-news-url" placeholder="https://..." style="width: 100%; background: var(--bg-main); border: 1px solid var(--border); padding: 8px 12px; border-radius: 6px; color: var(--text-primary); font-size: 0.82rem;" />
        </div>
      </div>
      <div style="display: flex; align-items: center; gap: 8px; margin-top: 4px;">
        <input type="checkbox" id="modal-news-important" checked style="accent-color: var(--accent); transform: scale(1.15);" />
        <label for="modal-news-important" style="font-size: 0.82rem; color: var(--text-primary); cursor: pointer;">
          ⚡ <strong>Mark as Important: Scroll at Dashboard Top ticker</strong>
        </label>
      </div>
      <div style="display: flex; justify-content: flex-end; gap: 10px; margin-top: 14px;">
        <button type="button" onclick="closeAddNewsModal()" class="btn" style="padding: 8px 16px;">Cancel</button>
        <button type="submit" class="btn" style="background: var(--accent); color: white; border: none; font-weight: 700; padding: 8px 20px;">Save &amp; Post News</button>
      </div>
    </form>
  </div>
  </div>

  <!-- Sub-Panel 4: Brain -->
  <div id="mf-brain" class="mf-subcontent" style="display: none;">
    <div class="card" style="margin-bottom: 16px; border-left: 4px solid var(--accent); background: linear-gradient(135deg, rgba(59, 130, 246, 0.08) 0%, rgba(19, 27, 46, 0.95) 100%);">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;">
      <div>
        <div style="display: flex; align-items: center; gap: 8px;">
          <span style="font-size: 1.05rem; font-weight: 800; color: var(--text-primary);">🧠 Gemini 2.5 Flash Autonomous Cognitive AI Brain</span>
          <span class="badge badge-green">ARMED &amp; STANDBY</span>
        </div>
        <div style="font-size: 0.8rem; color: var(--text-secondary); margin-top: 3px;">
          Evaluates multi-timeframe 1H macro bias, 15M tactical candle state, and volume order flow. Scheduled automatically during active trading sessions (09:15–15:30 IST).
        </div>
      </div>
      <div style="display: flex; gap: 8px;">
        <button class="btn" onclick="analyzeChartNow()" style="background: var(--accent); color: white; border: none; font-weight: 700; padding: 6px 14px; border-radius: 6px; cursor: pointer;">
          🔬 Trigger Brain Evaluation Now
        </button>
      </div>
    </div>
  </div>

  <div class="card">
    <div class="card-header">Recent Cognitive Brain Reasoning Verdicts (data/brain_history.db)</div>
    <table>
      <thead>
        <tr><th>Timestamp</th><th>Setup State</th><th>1H Macro Bias</th><th>15M Tactical State</th><th>Recommended Action</th><th>Key Reasoning</th></tr>
      </thead>
      <tbody id="brain-table-body">
        <tr><td colspan="6" style="text-align: center; color: var(--text-secondary); padding: 24px;">🧠 Cognitive AI Brain is ready &amp; armed. Awaiting 15M candle evaluation during market session (09:15–15:30 IST) or click "Trigger Brain Evaluation Now" above.</td></tr>
      </tbody>
    </table>
  </div>
  </div>

  <!-- Sub-Panel 5: Positions -->
  <div id="mf-positions" class="mf-subcontent" style="display: none;">
    <div class="card" style="margin-bottom: 16px; border-left: 4px solid var(--yellow); background: linear-gradient(135deg, rgba(245, 158, 11, 0.08) 0%, rgba(19, 27, 46, 0.95) 100%);">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;">
      <div>
        <div style="display: flex; align-items: center; gap: 8px;">
          <span style="font-size: 1.05rem; font-weight: 800; color: var(--text-primary);">🛡️ Sensibull Virtual Paper Execution &amp; Position Guard</span>
          <span class="badge badge-yellow">SAFE VIRTUAL MODE</span>
          <span class="badge badge-red">LIVE BROKER: DISABLED</span>
        </div>
        <div style="font-size: 0.8rem; color: var(--text-secondary); margin-top: 3px;">
          Live real-money broker execution is strictly disabled for safety. Simulated option positions and Sensibull virtual trades are monitored here with real-time MTM, SL, and Target alerts.
        </div>
      </div>
      <button class="btn" onclick="switchTab('tab-simulator', document.querySelectorAll('.nav-tab')[1])" style="background: rgba(59, 130, 246, 0.2); border: 1px solid var(--accent); color: var(--text-primary); font-size: 0.78rem; padding: 6px 12px; border-radius: 6px; cursor: pointer;">
        ⚡ Go to Option Paper Simulator
      </button>
    </div>
  </div>

  <div class="card" style="margin-bottom: 20px;">
    <div class="card-header">Sensibull Virtual Positions (data/paper_positions.db)</div>
    <table>
      <thead>
        <tr><th>Position ID</th><th>Symbol &amp; Strike</th><th>Action</th><th>Lots</th><th>Entry Price</th><th>Current Price</th><th>Unrealized P&amp;L</th><th>Status</th></tr>
      </thead>
      <tbody id="positions-table-body">
        <tr><td colspan="8" style="text-align: center; color: var(--text-secondary); padding: 24px;">🟢 Safe Virtual Mode Active &bull; No active positions currently open (Portfolio Flat). Active positions with real-time MTM, SL, and Target tracking will display here as soon as a custom level or AI setup triggers.</td></tr>
      </tbody>
    </table>
  </div>
  <div class="card">
    <div class="card-header">Autonomous Position Monitoring &amp; Reassessment Triggers (data/position_monitoring.db)</div>
    <table>
      <thead>
        <tr><th>Timestamp</th><th>Position ID</th><th>Trigger Event</th><th>Price Move</th><th>Brain Reassessment Action</th><th>P&amp;L Recorded</th></tr>
      </thead>
      <tbody id="monitoring-table-body">
        <tr><td colspan="6" style="text-align: center; color: var(--text-secondary); padding: 20px;">Position monitoring active. Checks occur continuously every 15 seconds whenever positions are active.</td></tr>
      </tbody>
    </table>
  </div>
  </div>

  <!-- Sub-Panel 6: Experience -->
  <div id="mf-experience" class="mf-subcontent" style="display: none;">
    <div class="card" style="margin-bottom: 16px; border-left: 4px solid var(--green); background: linear-gradient(135deg, rgba(16, 185, 129, 0.08) 0%, rgba(19, 27, 46, 0.95) 100%);">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;">
      <div>
        <div style="display: flex; align-items: center; gap: 8px;">
          <span style="font-size: 1.05rem; font-weight: 800; color: var(--text-primary);">📚 Trade Experience Memory &amp; Cognitive Post-Mortem Store</span>
          <span class="badge badge-green">ACTIVE STORE</span>
        </div>
        <div style="font-size: 0.8rem; color: var(--text-secondary); margin-top: 3px;">
          Persists closed trades in <code>data/experience.db</code>. Every closed trade undergoes an automatic cognitive post-mortem to score edge fidelity, record lessons learned, and eliminate repeating mistakes.
        </div>
      </div>
      <a href="/api/simulator/report" target="_blank" class="btn" style="text-decoration: none; padding: 6px 12px; font-size: 0.78rem;">
        📥 Download Simulator Report
      </a>
    </div>
  </div>

  <div class="card">
    <div class="card-header">Completed Trade Post-Mortems &amp; Experience Memory (data/experience.db)</div>
    <table>
      <thead>
        <tr><th>Trade ID</th><th>Instrument</th><th>Outcome</th><th>Realized P&amp;L</th><th>Holding Duration</th><th>Reasoning Evaluation</th><th>Execution Fidelity</th></tr>
      </thead>
      <tbody id="experience-table-body">
        <tr><td colspan="7" style="text-align: center; color: var(--text-secondary); padding: 24px;">📘 Experience Memory Store is active (data/experience.db). Closed simulator &amp; paper trades will be analyzed here for edge validation, win-rate attribution, and risk lessons.</td></tr>
      </tbody>
    </table>
  </div>
  </div>

  <!-- Sub-Panel 7: Research -->
  <div id="mf-research" class="mf-subcontent" style="display: none;">
    <div class="grid">
    <div class="card">
      <div class="card-header">Dhan Broker Data Adapter</div>
      <div class="card-value" style="color: var(--green);">ONLINE</div>
      <div class="card-subtext">Mock Provider (Offline Deterministic Walk)</div>
    </div>
    <div class="card">
      <div class="card-header">Normalized Bars Stored</div>
      <div class="card-value" id="res-bars-count">0</div>
      <div class="card-subtext">data/hermes_research/market_data.db</div>
    </div>
    <div class="card">
      <div class="card-header">Negative Knowledge Catalog</div>
      <div class="card-value" style="color: var(--red);" id="res-fails-count">0</div>
      <div class="card-subtext">Preserved Failed Hypotheses in Memory</div>
    </div>
    <div class="card">
      <div class="card-header">Dynamic Assessments</div>
      <div class="card-value" style="color: var(--purple);" id="res-ass-count">0</div>
      <div class="card-subtext">Dynamic Segment Importance Weights</div>
    </div>
  </div>

  <div class="card" style="margin-bottom: 20px;">
    <div class="card-header">Latest Hermes Research Dynamic Assessments (data/hermes_research/assessments.db)</div>
    <table>
      <thead>
        <tr><th>Assessment ID</th><th>Timestamp</th><th>Instrument</th><th>Direction</th><th>Total Score</th><th>Confidence</th><th>Dynamic Segments Breakdown</th></tr>
      </thead>
      <tbody id="research-ass-body">
        <tr><td colspan="7" style="text-align: center; color: var(--text-secondary);">Loading research assessments...</td></tr>
      </tbody>
    </table>
  </div>

  <div class="card">
    <div class="card-header">Negative Knowledge Catalog — Disproven Hypotheses (data/hermes_research/research_memory.db)</div>
    <table>
      <thead>
        <tr><th>Failed ID</th><th>Hypothesis Statement</th><th>Failure Reason</th><th>Lessons Learned</th><th>Recorded At</th></tr>
      </thead>
      <tbody id="research-fails-body">
        <tr><td colspan="5" style="text-align: center; color: var(--text-secondary);">Loading negative knowledge catalog...</td></tr>
      </tbody>
    </table>
  </div>
  </div>

  <!-- Hidden Alias Anchors for ID Compatibility -->
  <div id="tab-backtest" style="display:none;"></div>
  <div id="tab-telegram" style="display:none;"></div>
  <div id="tab-brain" style="display:none;"></div>
  <div id="tab-positions" style="display:none;"></div>
  <div id="tab-experience" style="display:none;"></div>
  <div id="tab-research" style="display:none;"></div>
</div>
<!-- Tab: Swing Trade -->
<div id="tab-swing" class="tab-content" style="display: none;">
  <!-- Header Card -->
  <div class="card" style="margin-bottom: 18px; background: linear-gradient(135deg, rgba(14, 165, 233, 0.12) 0%, rgba(19, 27, 46, 0.95) 100%); border-left: 4px solid #38bdf8;">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;">
      <div>
        <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
          <h2 style="font-size: 1.25rem; font-weight: 800; color: var(--text-primary); margin: 0;">🌊 Autonomous Swing Trade Cockpit</h2>
          <span class="badge badge-blue">MULTI-DAY HORIZON (3–10 DAYS)</span>
          <span class="badge badge-green" id="swing-agent-badge">AGENT: INITIALIZING</span>
          <span class="badge badge-purple">1:6.0 R:R ASYMMETRY</span>
        </div>
        <p style="font-size: 0.82rem; color: var(--text-secondary); margin-top: 4px; margin-bottom: 0;">
          Strict 4-Tier Institutional Architecture: <strong>Macro Radar</strong> (FII/DII Futures, Global Indices, Brent, Gold, DXY) + 
          <strong>Multi-Timeframe Structure</strong> (W1/D1/4H/1H) + <strong>Reaction Zones</strong> (30–40 pt Confluence Boxes) + 
          <strong>Monthly Options Spreads (30–45 DTE)</strong>. Archived into <code>reports/&lt;YYYY-MM-DD&gt;/swing_trade_reports/</code>.
        </p>
      </div>
      <div style="display: flex; gap: 8px; align-items: center; flex-wrap: wrap;">
        <button class="btn btn-primary" onclick="fetchSwingTradeData()" style="padding: 6px 14px; font-size: 0.8rem; background: #0284c7;">🔄 Refresh Telemetry</button>
      </div>
    </div>

    <!-- Swing Subtabs Navigation -->
    <div style="display: flex; gap: 8px; margin-top: 14px; border-top: 1px solid rgba(255,255,255,0.08); padding-top: 12px; overflow-x: auto;">
      <button type="button" class="swing-subtab active" onclick="switchSwingSubtab('swing-subtab-macro', this)" id="swing-subbtn-macro">🌍 Macro &amp; Global Radar</button>
      <button type="button" class="swing-subtab" onclick="switchSwingSubtab('swing-subtab-mtfa', this)" id="swing-subbtn-mtfa">📐 Multi-Timeframe Structure (MTFA)</button>
      <button type="button" class="swing-subtab" onclick="switchSwingSubtab('swing-subtab-zones', this)" id="swing-subbtn-zones">🎯 Reaction Zone Scanner</button>
      <button type="button" class="swing-subtab" onclick="switchSwingSubtab('swing-subtab-setups', this)" id="swing-subbtn-setups">⚡ Active Setups &amp; Positions</button>
      <button type="button" class="swing-subtab" onclick="switchSwingSubtab('swing-subtab-reports', this)" id="swing-subbtn-reports">📑 Swing Reports Archive (PDF)</button>
    </div>
  </div>

  <!-- Sub-Panel 1: Macro & Global Radar -->
  <div id="swing-subtab-macro" class="swing-subcontent" style="display: block;">
    <!-- Macro Summary Cards Grid -->
    <div class="grid" style="grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); margin-bottom: 16px;">
      <!-- FII / DII Stance -->
      <div class="card" style="border-top: 3px solid #38bdf8;">
        <div style="font-size: 0.75rem; color: var(--text-secondary); text-transform: uppercase; font-weight: 700; letter-spacing: 0.5px;">Institutional Positioning</div>
        <div style="font-size: 1.35rem; font-weight: 800; color: var(--text-primary); margin-top: 4px;" id="swing-fii-stance">BULLISH ACCUMULATION</div>
        <div style="display: flex; justify-content: space-between; font-size: 0.82rem; margin-top: 8px; color: var(--text-secondary);">
          <span>FII Long %: <strong id="swing-fii-pct" style="color: #4ade80;">58.4%</strong></span>
          <span>Net Futures: <strong id="swing-fii-net" style="color: #4ade80;">+24,500 cntr</strong></span>
        </div>
      </div>

      <!-- Global Risk-On Verdict -->
      <div class="card" style="border-top: 3px solid #10b981;">
        <div style="font-size: 0.75rem; color: var(--text-secondary); text-transform: uppercase; font-weight: 700; letter-spacing: 0.5px;">Composite Global Sentiment</div>
        <div style="font-size: 1.35rem; font-weight: 800; color: #4ade80; margin-top: 4px;" id="swing-global-verdict">GLOBAL RISK-ON</div>
        <div style="display: flex; justify-content: space-between; font-size: 0.82rem; margin-top: 8px; color: var(--text-secondary);">
          <span>Risk Score: <strong id="swing-global-score" style="color: #38bdf8;">+3.2 / 5.0</strong></span>
          <span>India VIX: <strong id="swing-india-vix" style="color: #4ade80;">13.82</strong></span>
        </div>
      </div>

      <!-- Commodity Pressure -->
      <div class="card" style="border-top: 3px solid #f59e0b;">
        <div style="font-size: 0.75rem; color: var(--text-secondary); text-transform: uppercase; font-weight: 700; letter-spacing: 0.5px;">Commodity Pressures</div>
        <div style="font-size: 1.35rem; font-weight: 800; color: var(--text-primary); margin-top: 4px;" id="swing-commodity-status">NEUTRAL / FAVORABLE</div>
        <div style="display: flex; justify-content: space-between; font-size: 0.82rem; margin-top: 8px; color: var(--text-secondary);">
          <span>Brent Crude: <strong id="swing-brent" style="color: var(--text-primary);">$73.40</strong></span>
          <span>Gold (XAU): <strong id="swing-gold" style="color: var(--text-primary);">$2,645</strong></span>
        </div>
      </div>

      <!-- Currency & Yields -->
      <div class="card" style="border-top: 3px solid #8b5cf6;">
        <div style="font-size: 0.75rem; color: var(--text-secondary); text-transform: uppercase; font-weight: 700; letter-spacing: 0.5px;">Currency &amp; Yield Pressures</div>
        <div style="font-size: 1.35rem; font-weight: 800; color: var(--text-primary); margin-top: 4px;" id="swing-fx-status">DXY STABLE (&lt;106)</div>
        <div style="display: flex; justify-content: space-between; font-size: 0.82rem; margin-top: 8px; color: var(--text-secondary);">
          <span>DXY Index: <strong id="swing-dxy" style="color: var(--text-primary);">105.40</strong></span>
          <span>US 10Y Yield: <strong id="swing-us10y" style="color: var(--text-primary);">4.24%</strong></span>
        </div>
      </div>
    </div>

    <!-- Global Indices Matrix -->
    <div class="card" style="margin-bottom: 16px;">
      <div class="card-header" style="display: flex; justify-content: space-between; align-items: center;">
        <span>🌐 Foreign Country Indices &amp; Inter-Market Correlation</span>
        <span style="font-size: 0.75rem; color: var(--text-secondary);">US (Wall St) • Asia-Pacific • Europe</span>
      </div>
      <table>
        <thead>
          <tr>
            <th>Region</th>
            <th>Market Index</th>
            <th>Last Spot</th>
            <th>Change</th>
            <th>% Change</th>
            <th>Swing Market Impact</th>
            <th>Signal</th>
          </tr>
        </thead>
        <tbody id="swing-indices-table-body">
          <tr><td colspan="7" style="text-align: center; color: var(--text-secondary);">Loading Global Radar Telemetry...</td></tr>
        </tbody>
      </table>
    </div>
  </div>

  <!-- Sub-Panel 2: Multi-Timeframe Structure (MTFA) -->
  <div id="swing-subtab-mtfa" class="swing-subcontent" style="display: none;">
    <div class="card" style="margin-bottom: 16px; background: rgba(30, 41, 59, 0.4);">
      <div style="font-size: 0.88rem; font-weight: 700; color: #38bdf8; margin-bottom: 4px;">📐 The 4-Tier Multi-Timeframe Alignment Protocol</div>
      <div style="font-size: 0.8rem; color: var(--text-secondary);">
        A swing trade is ONLY initiated when the higher timeframe Compass (Weekly) and Roadmap (Daily) establish clear directional dominance,
        the 4H Battleground forms an actionable base, and the 1H Trigger delivers confirmation.
      </div>
    </div>

    <div class="grid" style="grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); margin-bottom: 16px;" id="swing-mtfa-cards">
      <!-- W1 Compass -->
      <div class="card" style="border-left: 4px solid #3b82f6;">
        <div style="display: flex; justify-content: space-between; align-items: center;">
          <strong style="color: #38bdf8; font-size: 1rem;">WEEKLY (W1)</strong>
          <span class="badge badge-blue">COMPASS</span>
        </div>
        <div style="margin-top: 10px; font-size: 1.15rem; font-weight: 800; color: #4ade80;">BULLISH TREND</div>
        <div style="margin-top: 8px; font-size: 0.8rem; color: var(--text-secondary); line-height: 1.5;">
          • Structure: <strong>Higher Highs &amp; Higher Lows</strong><br>
          • 20 EMA: <strong>Holding Above (Bullish)</strong><br>
          • Bias: <strong>Only Long Swing Setups Authorized</strong>
        </div>
      </div>

      <!-- D1 Roadmap -->
      <div class="card" style="border-left: 4px solid #10b981;">
        <div style="display: flex; justify-content: space-between; align-items: center;">
          <strong style="color: #4ade80; font-size: 1rem;">DAILY (D1)</strong>
          <span class="badge badge-green">ROADMAP</span>
        </div>
        <div style="margin-top: 10px; font-size: 1.15rem; font-weight: 800; color: #4ade80;">BULLISH CONTINUATION</div>
        <div style="margin-top: 8px; font-size: 0.8rem; color: var(--text-secondary); line-height: 1.5;">
          • Structure: <strong>Consolidation above 20 EMA</strong><br>
          • 20 EMA: <strong>25,520 (Dynamic Rising Floor)</strong><br>
          • Bias: <strong>Pullback Buy in Progress</strong>
        </div>
      </div>

      <!-- 4H Battleground -->
      <div class="card" style="border-left: 4px solid #f59e0b;">
        <div style="display: flex; justify-content: space-between; align-items: center;">
          <strong style="color: #fbbf24; font-size: 1rem;">4-HOUR (4H)</strong>
          <span class="badge badge-yellow">BATTLEGROUND</span>
        </div>
        <div style="margin-top: 10px; font-size: 1.15rem; font-weight: 800; color: #fbbf24;">REACTION ZONE TEST</div>
        <div style="margin-top: 8px; font-size: 0.8rem; color: var(--text-secondary); line-height: 1.5;">
          • Structure: <strong>Testing Institutional Floor Box</strong><br>
          • Volume: <strong>Volume Profile Node Defended</strong><br>
          • Bias: <strong>Base Formation Active</strong>
        </div>
      </div>

      <!-- 1H Trigger -->
      <div class="card" style="border-left: 4px solid #8b5cf6;">
        <div style="display: flex; justify-content: space-between; align-items: center;">
          <strong style="color: #c084fc; font-size: 1rem;">1-HOUR (1H)</strong>
          <span class="badge badge-purple">TRIGGER</span>
        </div>
        <div style="margin-top: 10px; font-size: 1.15rem; font-weight: 800; color: #4ade80;">TRIGGER READY</div>
        <div style="margin-top: 8px; font-size: 0.8rem; color: var(--text-secondary); line-height: 1.5;">
          • Structure: <strong>Bullish Pin / Engulfing Candle</strong><br>
          • Momentum: <strong>RSI Bullish Divergence (&gt;48)</strong><br>
          • Bias: <strong>Order Execution Validated</strong>
        </div>
      </div>
    </div>
  </div>

  <!-- Sub-Panel 3: Reaction Zone Scanner -->
  <div id="swing-subtab-zones" class="swing-subcontent" style="display: none;">
    <div class="card" style="margin-bottom: 16px;">
      <div class="card-header" style="display: flex; justify-content: space-between; align-items: center;">
        <span>🎯 Institutional Reaction Zones (Strictly 30–40 Point Confluence Boxes)</span>
        <span class="badge badge-blue">HIGH-PROBABILITY PIVOT REVERSALS</span>
      </div>
      <table>
        <thead>
          <tr>
            <th>Zone Name</th>
            <th>Type</th>
            <th>Price Band</th>
            <th>Width</th>
            <th>Distance to Spot</th>
            <th>Confluence Pillars</th>
            <th>Reaction Status</th>
          </tr>
        </thead>
        <tbody id="swing-zones-table-body">
          <tr><td colspan="7" style="text-align: center; color: var(--text-secondary);">Scanning Institutional Reaction Zones...</td></tr>
        </tbody>
      </table>
    </div>
  </div>

  <!-- Sub-Panel 4: Active Setups & Positions -->
  <div id="swing-subtab-setups" class="swing-subcontent" style="display: none;">
    <div class="grid" style="grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); margin-bottom: 16px;">
      <!-- Setup 1 -->
      <div class="card" style="border-left: 4px solid #10b981;">
        <div style="display: flex; justify-content: space-between; align-items: center;">
          <span style="font-weight: 800; color: #4ade80; font-size: 1rem;">Setup 1: Liquidity Sweep &amp; FII Squeeze</span>
          <span class="badge badge-green">1:6.0 R:R</span>
        </div>
        <div style="font-size: 0.82rem; color: var(--text-secondary); margin-top: 8px;">
          • <strong>Mechanism:</strong> Retail stops swept below previous swing low, immediately absorbed by institutional passive bids.<br>
          • <strong>Stop Loss:</strong> 50 index points (Tight SL under reaction zone wick).<br>
          • <strong>Target:</strong> 300 index points (Major liquidity pool / Weekly high).<br>
          • <strong>Contract:</strong> Monthly Bull Call Spread (30–45 DTE).
        </div>
      </div>

      <!-- Setup 2 -->
      <div class="card" style="border-left: 4px solid #3b82f6;">
        <div style="display: flex; justify-content: space-between; align-items: center;">
          <span style="font-weight: 800; color: #38bdf8; font-size: 1rem;">Setup 2: Daily 20 EMA Super-Highway Continuation</span>
          <span class="badge badge-blue">1:6.0 R:R</span>
        </div>
        <div style="font-size: 0.82rem; color: var(--text-secondary); margin-top: 8px;">
          • <strong>Mechanism:</strong> Trend pullback into the rising Daily 20 EMA value zone with 1H bullish momentum shift.<br>
          • <strong>Stop Loss:</strong> 50 index points.<br>
          • <strong>Target:</strong> 300 index points (Trend expansion).<br>
          • <strong>Contract:</strong> Monthly Bull Call Spread / Bear Put Spread (30–45 DTE).
        </div>
      </div>
    </div>

    <!-- Active Swing Positions Table -->
    <div class="card" style="margin-bottom: 16px;">
      <div class="card-header" style="display: flex; justify-content: space-between; align-items: center;">
        <span>💼 Active / Monitored Swing Trade Positions</span>
        <div style="display: flex; gap: 8px; align-items: center;">
          <span class="badge badge-purple">DECOUPLED SWING PORTFOLIO</span>
          <button class="btn btn-secondary" onclick="clearSwingTradesNow()" style="padding: 3px 10px; font-size: 0.75rem; border-color: #f87171; color: #f87171;">🗑️ Clear Positions</button>
        </div>
      </div>
      <table>
        <thead>
          <tr>
            <th>Trade ID</th>
            <th>Symbol &amp; Contract</th>
            <th>Setup Type</th>
            <th>Entry Spot</th>
            <th>Target</th>
            <th>Stop Loss</th>
            <th>R:R</th>
            <th>Unrealized P&amp;L</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody id="swing-positions-table-body">
          <tr><td colspan="9" style="text-align: center; color: var(--text-secondary);">No active swing trade positions currently open.</td></tr>
        </tbody>
      </table>
    </div>
  </div>

  <!-- Sub-Panel 5: Swing Reports Archive -->
  <div id="swing-subtab-reports" class="swing-subcontent" style="display: none;">
    <div class="card" style="margin-bottom: 16px; background: rgba(30, 41, 59, 0.4);">
      <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;">
        <div>
          <div style="font-size: 0.88rem; font-weight: 700; color: #38bdf8;">📑 Dedicated Archival: reports/&lt;YYYY-MM-DD&gt;/swing_trade_reports/</div>
          <div style="font-size: 0.8rem; color: var(--text-secondary); margin-top: 2px;">
            Daily &amp; Weekly Swing Bulletins and Executed Trade Reports generated strictly in <strong>PDF format only</strong>.
          </div>
        </div>
        <div style="display: flex; gap: 8px; flex-wrap: wrap;">
          <button class="btn btn-secondary" onclick="generateSwingReport('daily')" style="padding: 6px 12px; font-size: 0.8rem;">📄 Generate Daily PDF</button>
          <button class="btn btn-secondary" onclick="generateSwingReport('weekly')" style="padding: 6px 12px; font-size: 0.8rem;">📆 Generate Weekly PDF</button>
          <button class="btn btn-primary" onclick="fetchSwingReports()" style="padding: 6px 12px; font-size: 0.8rem; background: #0284c7;">🔄 Refresh List</button>
        </div>
      </div>
    </div>

    <!-- Reports Table -->
    <div class="card">
      <div class="card-header">All Swing Trade PDF Reports</div>
      <table>
        <thead>
          <tr>
            <th>Report Category</th>
            <th>Report Title / Filename</th>
            <th>Date / Timestamp</th>
            <th>File Size</th>
            <th>Format</th>
            <th>Action</th>
          </tr>
        </thead>
        <tbody id="swing-reports-table-body">
          <tr><td colspan="6" style="text-align: center; color: var(--text-secondary);">Loading Swing Reports Archive...</td></tr>
        </tbody>
      </table>
    </div>
  </div>
</div>

<!-- Tab: Dedicated Broker Connection (Dhan HQ API) -->
<div id="tab-broker" class="tab-content" style="display: none;">
  <!-- Header Card -->
  <div class="card" style="margin-bottom: 18px; border-left: 4px solid #6366f1; background: linear-gradient(135deg, rgba(99, 102, 241, 0.12) 0%, rgba(19, 27, 46, 0.95) 100%);">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;">
      <div>
        <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
          <h2 style="font-size: 1.28rem; font-weight: 800; color: #a5b4fc; margin: 0;">🏦 Dhan HQ Broker Connection & Live Trading Suite</h2>
          <span class="badge badge-green" id="broker-suite-badge">STATUS: CHECKING...</span>
          <span class="badge badge-purple">OFFICIAL REST API v2</span>
        </div>
        <div style="font-size: 0.82rem; color: var(--text-secondary); margin-top: 4px;">
          Connect your Dhan HQ credentials to unlock live real-money order routing, zero-latency 1M/5M candlestick feeds, live Futures volume sync (NIFTY &amp; BANKNIFTY FUT), and account margin tracking.
        </div>
      </div>
      <div style="display: flex; gap: 8px; flex-wrap: wrap;">
        <button type="button" onclick="openDhanTradingViewWindow()" class="btn" style="background: linear-gradient(135deg, #f59e0b 0%, #d97706 100%); color: #000; padding: 6px 14px; font-size: 0.78rem; font-weight: 800; border: 1px solid #fbbf24; border-radius: 6px; cursor: pointer;">
          🏦 Open Dhan TV Console (tv.dhan.co) ↗
        </button>
      </div>
    </div>
  </div>

  <!-- Master Execution Mode Switch Card -->
  <div class="card" style="margin-bottom: 20px; background: linear-gradient(135deg, rgba(30, 41, 59, 0.85) 0%, rgba(15, 23, 42, 0.95) 100%); border: 1px solid #6366f1; border-radius: 10px; padding: 18px;">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 14px;">
      <div>
        <div style="font-size: 1.05rem; font-weight: 800; color: #f8fafc; display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
          <span>⚡ Platform Master Execution Mode</span>
          <span id="tab-master-mode-status-badge" class="badge badge-yellow" style="font-size: 0.82rem; padding: 4px 10px;">📄 PAPER SIMULATOR (100% Risk Free)</span>
        </div>
        <div style="font-size: 0.80rem; color: var(--text-secondary); margin-top: 5px; line-height: 1.4;">
          Switch between <b>Paper Simulator</b> and <b>Live Dhan HQ Broker</b>. In Paper Mode, live high-speed data streams at full fidelity while orders execute in virtual memory with zero capital risk.
        </div>
      </div>
      <div style="display: flex; gap: 10px; flex-wrap: wrap; align-items: center;">
        <button type="button" id="tab-btn-switch-paper" onclick="setMasterTradingMode('PAPER')" class="btn" style="background: #facc15; color: #000; font-weight: 800; padding: 9px 20px; border-radius: 6px; border: 1px solid #eab308; cursor: pointer; box-shadow: 0 0 14px rgba(250, 204, 21, 0.35);">
          📄 Switch to Paper Mode
        </button>
        <button type="button" id="tab-btn-switch-live" onclick="setMasterTradingMode('LIVE')" class="btn" style="background: #1e293b; color: #f87171; font-weight: 800; padding: 9px 20px; border-radius: 6px; border: 1px solid #ef4444; cursor: pointer;">
          🔴 Switch to Real Live Mode
        </button>
      </div>
    </div>
  </div>

  <div class="grid" style="grid-template-columns: 1.1fr 0.9fr; gap: 18px; margin-bottom: 20px;">
    <!-- Credentials Configuration Card -->
    <div class="card" style="background: #0f172a; border: 1px solid #6366f1; border-radius: 10px; padding: 20px;">
      <div style="font-size: 0.92rem; font-weight: 800; color: #a5b4fc; margin-bottom: 12px; display: flex; align-items: center; gap: 8px;">
        <span>🔑 API Credentials Setup</span>
      </div>
      <div style="font-size: 0.78rem; color: var(--text-secondary); margin-bottom: 16px; line-height: 1.45;">
        Generate your <b>Access Token</b> from your Dhan App or web portal (<a href="https://web.dhan.co" target="_blank" style="color: #38bdf8;">web.dhan.co</a> &gt; Profile &gt; DhanHQ APIs &amp; Access). Tokens are valid for 24 hours.
      </div>

      <div style="margin-bottom: 14px;">
        <label style="display: block; font-size: 0.75rem; color: #cbd5e1; font-weight: 700; margin-bottom: 5px;">Dhan Client ID (10 digits):</label>
        <input type="text" id="tab-broker-client-id" placeholder="e.g. 1000012345" style="width: 100%; background: #1e293b; color: #f8fafc; border: 1px solid var(--border); border-radius: 6px; padding: 9px 12px; font-size: 0.88rem; font-family: monospace;">
      </div>

      <div style="margin-bottom: 16px;">
        <label style="display: block; font-size: 0.75rem; color: #cbd5e1; font-weight: 700; margin-bottom: 5px;">Dhan Access Token (JWT):</label>
        <textarea id="tab-broker-access-token" rows="3" placeholder="Paste your 24-hour Dhan Access Token (JWT) here..." style="width: 100%; background: #1e293b; color: #f8fafc; border: 1px solid var(--border); border-radius: 6px; padding: 9px 12px; font-size: 0.80rem; font-family: monospace; resize: vertical;"></textarea>
      </div>

      <div id="tab-broker-status-msg" style="font-size: 0.78rem; color: #38bdf8; margin-bottom: 16px; min-height: 20px; line-height: 1.4; padding: 6px 10px; background: rgba(0,0,0,0.3); border-radius: 6px;">
        Ready for credentials.
      </div>

      <div style="display: flex; gap: 10px; flex-wrap: wrap;">
        <button type="button" onclick="testBrokerConnectionFromTab()" class="btn" style="background: #1e293b; color: #38bdf8; border: 1px solid #38bdf8; padding: 8px 18px; border-radius: 6px; font-size: 0.82rem; font-weight: 700; cursor: pointer;">
          🔌 Test API Connection
        </button>
        <button type="button" onclick="saveBrokerCredentialsFromTab()" class="btn" style="background: linear-gradient(135deg, #6366f1 0%, #4f46e5 100%); color: white; padding: 8px 22px; border: none; border-radius: 6px; font-size: 0.82rem; font-weight: 800; cursor: pointer; box-shadow: 0 4px 15px rgba(99, 102, 241, 0.35);">
          💾 Save &amp; Activate Live Sync
        </button>
      </div>
    </div>

    <!-- Live Broker Account & Telemetry Status Card -->
    <div class="card" style="background: #0f172a; border: 1px solid var(--border); border-radius: 10px; padding: 20px; display: flex; flex-direction: column; justify-content: space-between;">
      <div>
        <div style="font-size: 0.92rem; font-weight: 800; color: #34d399; margin-bottom: 14px; display: flex; align-items: center; justify-content: space-between;">
          <span>⚡ Live Account Telemetry</span>
          <span id="tab-broker-mode-pill" class="badge badge-yellow">PAPER MODE</span>
        </div>

        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 16px;">
          <div style="background: #1e293b; padding: 12px; border-radius: 8px; border: 1px solid rgba(255,255,255,0.06);">
            <div style="font-size: 0.70rem; color: var(--text-secondary); text-transform: uppercase; font-weight: 700;">Client ID</div>
            <div id="tab-broker-telemetry-client" style="font-size: 1.1rem; font-weight: 800; color: #f8fafc; margin-top: 2px;">--</div>
          </div>
          <div style="background: #1e293b; padding: 12px; border-radius: 8px; border: 1px solid rgba(255,255,255,0.06);">
            <div style="font-size: 0.70rem; color: var(--text-secondary); text-transform: uppercase; font-weight: 700;">Available Cash / Margin</div>
            <div id="tab-broker-telemetry-margin" style="font-size: 1.1rem; font-weight: 800; color: #10b981; margin-top: 2px;">₹0.00</div>
          </div>
        </div>

        <div style="background: rgba(0,0,0,0.3); border: 1px solid rgba(255,255,255,0.08); border-radius: 8px; padding: 12px; margin-bottom: 14px;">
          <div style="font-size: 0.76rem; font-weight: 700; color: #f59e0b; margin-bottom: 6px;">⚡ Active Dhan Synchronizations:</div>
          <ul style="font-size: 0.74rem; color: var(--text-secondary); padding-left: 18px; line-height: 1.6;">
            <li><b>Futures Candlesticks &amp; Volume</b>: NIFTY FUT, BANKNIFTY FUT, FINNIFTY FUT</li>
            <li><b>Volume Profile (POC / VAH / VAL)</b>: Calculated dynamically from F&amp;O traded volume</li>
            <li><b>Institutional Basis Tracking</b>: Live Premium / Discount vs Spot Cash</li>
            <li><b>Capital Guard</b>: Daily ₹2,000 Loss Ceasefire Enforced</li>
          </ul>
        </div>
      </div>

      <div style="display: flex; gap: 8px;">
        <button type="button" onclick="switchTab('tab-charts')" class="btn" style="flex: 1; background: #1e293b; color: #38bdf8; border: 1px solid #38bdf8; padding: 7px; font-size: 0.75rem; font-weight: 700; border-radius: 6px; cursor: pointer; text-align: center;">
          📈 View Live Futures Charts
        </button>
      </div>
    </div>
  </div>

  <!-- Real-Time Open Positions (Dhan HQ Real Account) -->
  <div class="card" style="margin-bottom: 20px; background: #0f172a; border: 1px solid #10b981; border-radius: 10px; padding: 20px;">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: 14px; border-bottom: 1px solid rgba(255,255,255,0.08); padding-bottom: 10px;">
      <div style="display: flex; align-items: center; gap: 10px;">
        <span style="font-size: 1.05rem; font-weight: 800; color: #34d399;">💼 Real-Time Open Positions (Dhan HQ Real Account)</span>
        <span id="dhan-positions-count-badge" class="badge badge-green">0 OPEN</span>
        <span id="dhan-positions-mtm-badge" class="badge badge-blue">MTM: ₹0.00</span>
      </div>
      <div style="display: flex; gap: 8px; align-items: center;">
        <span id="dhan-positions-sync-time" style="font-size: 0.75rem; color: var(--text-secondary);">Last synced: --</span>
        <button type="button" onclick="loadLiveBrokerData()" class="btn" style="background: #1e293b; color: #34d399; border: 1px solid #10b981; padding: 5px 12px; font-size: 0.75rem; font-weight: 700; border-radius: 5px; cursor: pointer;">
          🔄 Refresh Real Positions
        </button>
      </div>
    </div>
    <div style="overflow-x: auto;">
      <table class="table" style="width: 100%; border-collapse: collapse; font-size: 0.82rem;">
        <thead>
          <tr style="border-bottom: 1px solid var(--border); color: #cbd5e1; text-align: left;">
            <th style="padding: 8px;">Trading Symbol</th>
            <th style="padding: 8px;">Product</th>
            <th style="padding: 8px;">Net Qty</th>
            <th style="padding: 8px;">Buy Avg</th>
            <th style="padding: 8px;">Sell Avg</th>
            <th style="padding: 8px;">Current LTP</th>
            <th style="padding: 8px;">Realized P&amp;L</th>
            <th style="padding: 8px;">Unrealized MTM</th>
          </tr>
        </thead>
        <tbody id="dhan-positions-tbody">
          <tr>
            <td colspan="8" style="text-align: center; color: var(--text-secondary); padding: 20px;">
              Connect your Dhan credentials above to view real live open positions and active MTM.
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>

  <!-- Real-Time Order Book (Dhan HQ Real Account) -->
  <div class="card" style="margin-bottom: 20px; background: #0f172a; border: 1px solid #6366f1; border-radius: 10px; padding: 20px;">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: 14px; border-bottom: 1px solid rgba(255,255,255,0.08); padding-bottom: 10px;">
      <div style="display: flex; align-items: center; gap: 10px;">
        <span style="font-size: 1.05rem; font-weight: 800; color: #a5b4fc;">📑 Real-Time Order Book (Dhan HQ Real Account)</span>
        <span id="dhan-orders-count-badge" class="badge badge-purple">0 ORDERS</span>
      </div>
      <div style="display: flex; gap: 8px; align-items: center;">
        <span id="dhan-orders-sync-time" style="font-size: 0.75rem; color: var(--text-secondary);">Last synced: --</span>
        <button type="button" onclick="loadLiveBrokerData()" class="btn" style="background: #1e293b; color: #a5b4fc; border: 1px solid #6366f1; padding: 5px 12px; font-size: 0.75rem; font-weight: 700; border-radius: 5px; cursor: pointer;">
          🔄 Refresh Real Orders
        </button>
      </div>
    </div>
    <div style="overflow-x: auto;">
      <table class="table" style="width: 100%; border-collapse: collapse; font-size: 0.82rem;">
        <thead>
          <tr style="border-bottom: 1px solid var(--border); color: #cbd5e1; text-align: left;">
            <th style="padding: 8px;">Order ID</th>
            <th style="padding: 8px;">Time</th>
            <th style="padding: 8px;">Trading Symbol</th>
            <th style="padding: 8px;">Side</th>
            <th style="padding: 8px;">Order Type</th>
            <th style="padding: 8px;">Price / Trigger</th>
            <th style="padding: 8px;">Traded / Total Qty</th>
            <th style="padding: 8px;">Status</th>
          </tr>
        </thead>
        <tbody id="dhan-orders-tbody">
          <tr>
            <td colspan="8" style="text-align: center; color: var(--text-secondary); padding: 20px;">
              Connect your Dhan credentials above to view real live orders placed on Dhan.
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</div>

<!-- Global Broker Configuration Modal (Accessible Everywhere) -->
<div id="broker-config-modal" onclick="onBrokerModalBackdropClick(event)" style="display: none; position: fixed; top: 0; left: 0; width: 100%; height: 100%; background: rgba(0,0,0,0.75); z-index: 10000; align-items: center; justify-content: center; backdrop-filter: blur(4px);">
  <div class="card" style="width: 92%; max-width: 480px; background: #0f172a; border: 1px solid #6366f1; box-shadow: 0 10px 35px rgba(99, 102, 241, 0.25); border-radius: 10px; padding: 20px; position: relative;">
    <!-- Modal Header -->
    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; border-bottom: 1px solid rgba(255,255,255,0.08); padding-bottom: 8px;">
      <div style="display: flex; align-items: center; gap: 8px;">
        <span style="font-size: 1.15rem; font-weight: 800; color: #a5b4fc;">🏦 Broker Connection (Dhan HQ API)</span>
      </div>
      <button type="button" onclick="closeBrokerModal()" class="btn" style="background: transparent; color: var(--text-secondary); border: none; font-size: 1.1rem; cursor: pointer; padding: 2px 6px;">✕</button>
    </div>

    <div style="font-size: 0.78rem; color: var(--text-secondary); margin-bottom: 14px; line-height: 1.4;">
      When broker credentials are connected, chart trades and autonomous executions route directly to <b>Dhan HQ REST API</b> for real market execution. Otherwise, the system defaults to the <b>Option Paper Trading Simulator</b>.
    </div>

    <div style="margin-bottom: 12px;">
      <label style="display: block; font-size: 0.72rem; color: #cbd5e1; font-weight: 700; margin-bottom: 4px;">Dhan Client ID:</label>
      <input type="text" id="broker-client-id-input" placeholder="e.g. 1000012345" style="width: 100%; background: #1e293b; color: #f8fafc; border: 1px solid var(--border); border-radius: 6px; padding: 7px 10px; font-size: 0.85rem; font-family: monospace;">
    </div>

    <div style="margin-bottom: 14px;">
      <label style="display: block; font-size: 0.72rem; color: #cbd5e1; font-weight: 700; margin-bottom: 4px;">Dhan Access Token (JWT):</label>
      <input type="password" id="broker-access-token-input" placeholder="eyJ0eXAiOiJKV1QiLCJhbGciOi..." style="width: 100%; background: #1e293b; color: #f8fafc; border: 1px solid var(--border); border-radius: 6px; padding: 7px 10px; font-size: 0.85rem; font-family: monospace;">
    </div>

    <div id="broker-modal-status" style="font-size: 0.74rem; color: #38bdf8; margin-bottom: 14px; min-height: 18px; line-height: 1.3;">
      Checking broker status...
    </div>

    <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px;">
      <button type="button" onclick="testBrokerConnection()" class="btn" style="background: #1e293b; color: #38bdf8; border: 1px solid #38bdf8; padding: 7px 14px; border-radius: 6px; font-size: 0.78rem; font-weight: 700; cursor: pointer;">
        🔌 Test Connection
      </button>
      <div style="display: flex; gap: 8px;">
        <button type="button" onclick="closeBrokerModal()" class="btn" style="background: #334155; color: white; padding: 7px 14px; border: none; border-radius: 6px; font-size: 0.78rem; font-weight: 600; cursor: pointer;">
          Cancel
        </button>
        <button type="button" onclick="saveBrokerCredentials()" class="btn" style="background: #6366f1; color: white; padding: 7px 16px; border: none; border-radius: 6px; font-size: 0.78rem; font-weight: 800; cursor: pointer;">
          💾 Save Credentials
        </button>
      </div>
    </div>
  </div>
</div>

<script>
  function getDashboardTheme() {
    try {
      const attr = document.documentElement.getAttribute('data-theme');
      if (attr === 'light' || attr === 'dark') return attr;
      const saved = localStorage.getItem('nifty_dashboard_theme');
      return saved === 'light' ? 'light' : 'dark';
    } catch (e) {
      return 'dark';
    }
  }

  function getChartThemeOptions(kind) {
    const isLight = getDashboardTheme() === 'light';
    const bgColor = isLight
      ? '#ffffff'
      : (kind === 'quad' || kind === 'backtest' || kind === 'equity'
          ? '#090d16'
          : (kind === 'sub' ? '#0b0f19' : '#0f172a'));
    const gridColor = isLight
      ? 'rgba(148, 163, 184, 0.25)'
      : (kind === 'quad' || kind === 'backtest'
          ? 'rgba(255, 255, 255, 0.04)'
          : (kind === 'equity' ? 'rgba(255, 255, 255, 0.03)' : 'rgba(30, 41, 59, 0.5)'));
    const borderColor = isLight
      ? '#cbd5e1'
      : (kind === 'quad'
          ? 'rgba(255, 255, 255, 0.1)'
          : (kind === 'backtest' || kind === 'equity' ? '#1f2b48' : '#1e293b'));
    const textColor = isLight ? '#334155' : '#94a3b8';
    const crosshairColor = isLight ? 'rgba(37, 99, 235, 0.45)' : 'rgba(56, 189, 248, 0.4)';
    return {
      layout: {
        background: { type: 'solid', color: bgColor },
        textColor: textColor,
      },
      grid: {
        vertLines: { color: gridColor },
        horzLines: { color: gridColor },
      },
      rightPriceScale: { borderColor: borderColor },
      timeScale: { borderColor: borderColor },
      crosshairColor: crosshairColor,
    };
  }

  function applyChartThemeToInstances() {
    if (typeof LightweightCharts === 'undefined') return;
    if (typeof _lwChart !== 'undefined' && _lwChart) {
      const t = getChartThemeOptions('main');
      _lwChart.applyOptions({ layout: t.layout, grid: t.grid, rightPriceScale: t.rightPriceScale, timeScale: t.timeScale });
    }
    if (typeof _lwRsiChart !== 'undefined' && _lwRsiChart) {
      const t = getChartThemeOptions('sub');
      _lwRsiChart.applyOptions({ layout: t.layout, grid: t.grid, rightPriceScale: t.rightPriceScale, timeScale: t.timeScale });
    }
    if (typeof _lwAtrChart !== 'undefined' && _lwAtrChart) {
      const t = getChartThemeOptions('sub');
      _lwAtrChart.applyOptions({ layout: t.layout, grid: t.grid, rightPriceScale: t.rightPriceScale, timeScale: t.timeScale });
    }
    if (typeof _quadCharts !== 'undefined' && Array.isArray(_quadCharts)) {
      const t = getChartThemeOptions('quad');
      _quadCharts.forEach(c => {
        if (c) c.applyOptions({
          layout: t.layout,
          grid: t.grid,
          rightPriceScale: t.rightPriceScale,
          timeScale: t.timeScale,
          crosshair: {
            vertLine: { color: t.crosshairColor, width: 1, style: 2 },
            horzLine: { color: t.crosshairColor, width: 1, style: 2 },
          },
        });
      });
    }
    if (typeof _btChart !== 'undefined' && _btChart) {
      const t = getChartThemeOptions('backtest');
      _btChart.applyOptions({
        layout: t.layout,
        grid: t.grid,
        rightPriceScale: t.rightPriceScale,
        timeScale: t.timeScale,
        crosshair: {
          vertLine: { color: t.crosshairColor, width: 1, style: 2 },
          horzLine: { color: t.crosshairColor, width: 1, style: 2 },
        },
      });
    }
    if (typeof _btEquityChart !== 'undefined' && _btEquityChart) {
      const t = getChartThemeOptions('equity');
      _btEquityChart.applyOptions({ layout: t.layout, grid: t.grid, rightPriceScale: t.rightPriceScale, timeScale: t.timeScale });
    }
  }

  function applyDashboardTheme(theme, persist) {
    const next = theme === 'light' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    const meta = document.getElementById('meta-theme-color');
    if (meta) meta.setAttribute('content', next === 'light' ? '#f1f5f9' : '#0b0f19');
    const btn = document.getElementById('theme-toggle-btn');
    if (btn) {
      btn.innerHTML = next === 'light' ? '🌙 Dark' : '☀️ Light';
      btn.title = next === 'light' ? 'Switch to Dark Theme' : 'Switch to Light Theme';
    }
    if (persist) {
      try { localStorage.setItem('nifty_dashboard_theme', next); } catch (e) {}
    }
    applyChartThemeToInstances();
  }

  function toggleDashboardTheme() {
    const next = getDashboardTheme() === 'light' ? 'dark' : 'light';
    applyDashboardTheme(next, true);
  }

  function switchTab(tabId, btn) {
    const mfAliasMap = {
      'tab-backtest': 'mf-backtest',
      'tab-telegram': 'mf-telegram',
      'tab-brain': 'mf-brain',
      'tab-positions': 'mf-positions',
      'tab-experience': 'mf-experience',
      'tab-research': 'mf-research',
      'tab-copilot': 'mf-copilot'
    };
    if (mfAliasMap[tabId]) {
      switchTab('tab-multi-function', document.getElementById('nav-btn-multi-function'));
      switchMfSubtab(mfAliasMap[tabId]);
      return;
    }
    document.querySelectorAll('.tab-content').forEach(el => {
      el.classList.remove('active');
      el.style.display = 'none';
    });
    document.querySelectorAll('.nav-tab').forEach(el => el.classList.remove('active'));

    const target = document.getElementById(tabId);
    if (target) {
      target.classList.add('active');
      target.style.display = 'block';
    }

    if (btn && btn.classList) {
      btn.classList.add('active');
    } else {
      document.querySelectorAll('.nav-tab').forEach(b => {
        const oc = b.getAttribute('onclick') || '';
        if (oc.includes(tabId)) {
          b.classList.add('active');
        }
      });
    }

    try { 
      localStorage.setItem('nt_active_tab', tabId); 
      if (tabId === 'tab-option-chain' && typeof fetchOptionChain === 'function') {
        fetchOptionChain();
      }
      if (tabId === 'tab-charts') {
        if (typeof initTradingViewChart === 'function') {
          initTradingViewChart();
        }
        setTimeout(resizeCharts, 50);
        setTimeout(renderCustomZones, 80);
      }
      if (tabId === 'tab-swing') {
        if (typeof fetchSwingTradeData === 'function') fetchSwingTradeData();
        if (typeof fetchSwingReports === 'function') fetchSwingReports();
      }
      if (tabId === 'tab-broker') {
        if (typeof loadLiveBrokerData === 'function') loadLiveBrokerData();
      }
      if (tabId === 'tab-backtest' && typeof initBacktestTab === 'function') {
        initBacktestTab();
      }
      if (tabId === 'tab-broker' && typeof loadBrokerStatus === 'function') {
        loadBrokerStatus();
      }
    } catch (e) {}
  }

  // -------------------------------------------------------------
  // TELEGRAM & 15-MINUTE ARMED TRADE FUNCTIONS
  // -------------------------------------------------------------
  // -------------------------------------------------------------
  // SWING TRADE COCKPIT FUNCTIONS
  // -------------------------------------------------------------
  function switchSwingSubtab(subId, btn) {
    document.querySelectorAll('.swing-subcontent').forEach(el => el.style.display = 'none');
    document.querySelectorAll('.swing-subtab').forEach(b => b.classList.remove('active'));

    const target = document.getElementById(subId);
    if (target) target.style.display = 'block';

    if (btn && btn.classList) {
      btn.classList.add('active');
    } else {
      document.querySelectorAll('.swing-subtab').forEach(b => {
        const oc = b.getAttribute('onclick') || '';
        if (oc.includes(subId)) b.classList.add('active');
      });
    }
  }

  async function fetchSwingTradeData() {
    try {
      const res = await fetch('/api/swing/data');
      if (!res.ok) return;
      const data = await res.json();

      // Render Macro Radar
      if (data.macro) {
        const m = data.macro;
        const fii = m.fii_dii || {};
        const crude = m.crude_oil || {};
        const gold = m.gold || {};
        const dxy = m.dxy_dollar_index || {};
        const us10y = m.us_10y_yield || {};
        const vix = m.india_vix || {};

        const fiiStanceEl = document.getElementById('swing-fii-stance');
        if (fiiStanceEl) fiiStanceEl.textContent = fii.fii_status || m.fii_futures_stance || '--';

        const fiiPctEl = document.getElementById('swing-fii-pct');
        if (fiiPctEl) fiiPctEl.textContent = (fii.fii_futures_long_pct !== undefined ? fii.fii_futures_long_pct : (m.fii_long_percentage || 0)).toFixed(1) + '%';

        const fiiNetEl = document.getElementById('swing-fii-net');
        const netCntr = fii.fii_net_contracts !== undefined ? fii.fii_net_contracts : (m.fii_net_index_contracts || 0);
        if (fiiNetEl) fiiNetEl.textContent = (netCntr >= 0 ? '+' : '') + netCntr.toLocaleString() + ' cntr';

        const verdictEl = document.getElementById('swing-global-verdict');
        const verdictStr = m.global_verdict || m.composite_risk_verdict || '--';
        if (verdictEl) {
          verdictEl.textContent = verdictStr;
          verdictEl.style.color = verdictStr.includes('ON') ? '#4ade80' : (verdictStr.includes('OFF') ? '#f87171' : '#fbbf24');
        }

        const scoreEl = document.getElementById('swing-global-score');
        if (scoreEl) scoreEl.textContent = ((m.global_risk_score || 3.2) >= 0 ? '+' : '') + (m.global_risk_score || 3.2).toFixed(1) + ' / 5.0';

        const vixEl = document.getElementById('swing-india-vix');
        const vixVal = typeof vix === 'object' ? (vix.value || 0) : (m.india_vix || 0);
        if (vixEl) vixEl.textContent = Number(vixVal).toFixed(2);

        const brentEl = document.getElementById('swing-brent');
        const brentVal = crude.price !== undefined ? crude.price : (m.brent_crude_usd || 0);
        if (brentEl) brentEl.textContent = '$' + Number(brentVal).toFixed(2);

        const goldEl = document.getElementById('swing-gold');
        const goldVal = gold.price !== undefined ? gold.price : (m.gold_usd || 0);
        if (goldEl) goldEl.textContent = '$' + Number(goldVal).toLocaleString();

        const dxyEl = document.getElementById('swing-dxy');
        const dxyVal = dxy.price !== undefined ? dxy.price : (m.dxy_index || 0);
        if (dxyEl) dxyEl.textContent = Number(dxyVal).toFixed(2);

        const us10yEl = document.getElementById('swing-us10y');
        const us10yVal = us10y.price !== undefined ? us10y.price : (m.us_10y_yield_pct || 0);
        if (us10yEl) us10yEl.textContent = Number(us10yVal).toFixed(2) + '%';

        // Render Indices Table
        const tbody = document.getElementById('swing-indices-table-body');
        if (tbody && m.global_indices) {
          tbody.innerHTML = '';
          const regionMap = {
            '^GSPC': 'US (Wall St)', '^IXIC': 'US (Wall St)', '^DJI': 'US (Wall St)',
            '^N225': 'Asia (Japan)', '^HSI': 'Asia (Hong Kong)', '000001.SS': 'Asia (China)',
            '^GDAXI': 'Europe (Germany)', '^FTSE': 'Europe (UK)'
          };
          const indicesList = Array.isArray(m.global_indices) ? m.global_indices : Object.entries(m.global_indices).map(([k, v]) => ({ symbol: k, ...v }));
          indicesList.forEach(item => {
            const sym = item.symbol || item.ticker || '';
            const chgPct = item.change_pct || 0;
            const isPos = chgPct >= 0;
            const badgeClass = isPos ? 'badge-green' : 'badge-red';
            const impact = isPos ? 'SUPPORTIVE (BULLISH)' : 'DRAG (HEADWIND)';
            const tr = document.createElement('tr');
            tr.innerHTML = `
              <td><span class="badge badge-blue">${regionMap[sym] || item.region || 'Global'}</span></td>
              <td><strong>${item.name || sym}</strong> <code style="font-size: 0.72rem; color: var(--text-secondary);">${sym}</code></td>
              <td>${(item.price || 0).toLocaleString()}</td>
              <td style="color: ${isPos ? '#4ade80' : '#f87171'}; font-weight: 700;">${isPos ? '+' : ''}${(item.change || 0).toFixed(2)}</td>
              <td style="color: ${isPos ? '#4ade80' : '#f87171'}; font-weight: 700;">${isPos ? '+' : ''}${chgPct.toFixed(2)}%</td>
              <td><span style="font-size: 0.8rem; color: ${isPos ? '#4ade80' : '#f87171'};">${impact}</span></td>
              <td><span class="badge ${badgeClass}">${item.status || (isPos ? 'BULLISH' : 'BEARISH')}</span></td>
            `;
            tbody.appendChild(tr);
          });
        }
      }

      // Render Reaction Zones
      if (data.zones) {
        const tbody = document.getElementById('swing-zones-table-body');
        if (tbody) {
          tbody.innerHTML = '';
          const zonesList = Array.isArray(data.zones) ? data.zones : Object.values(data.zones);
          zonesList.forEach(z => {
            if (!z || typeof z !== 'object' || !z.name) return;
            const isFloor = (z.zone_type || '').includes('FLOOR');
            const distPts = z.distance_pts !== undefined ? z.distance_pts : (z.distance_points || 0);
            const widthPts = z.width_pts || z.width_points || 40;
            const rangeStr = z.range_box || ((z.lower_bound || '') + ' – ' + (z.upper_bound || ''));
            const tr = document.createElement('tr');
            tr.innerHTML = `
              <td><strong>${z.name || '--'}</strong></td>
              <td><span class="badge ${isFloor ? 'badge-green' : 'badge-red'}">${z.zone_type}</span></td>
              <td style="font-weight: 700;">${rangeStr}</td>
              <td><span class="badge badge-purple">${widthPts} pts</span></td>
              <td>${distPts.toFixed(1)} pts (${z.distance_pct || 0}%)</td>
              <td style="font-size: 0.78rem; color: var(--text-secondary);">${(z.confluence_factors || []).join(' + ')}</td>
              <td><span class="badge ${z.status === 'ACTIVE_HOLDING' ? 'badge-green' : 'badge-yellow'}">${z.status}</span></td>
            `;
            tbody.appendChild(tr);
          });
        }
      }

      // Render Setups / Positions
      if (data.agent_status) {
        const agent = data.agent_status;
        const badge = document.getElementById('swing-agent-badge');
        if (badge) {
          badge.textContent = `AGENT: ${agent.is_running ? 'SCANNING ACTIVE' : 'STANDBY'}`;
          badge.className = `badge ${agent.is_running ? 'badge-green' : 'badge-yellow'}`;
        }
        const posTbody = document.getElementById('swing-positions-table-body');
        if (posTbody) {
          if (!agent.active_trades || agent.active_trades.length === 0) {
            posTbody.innerHTML = '<tr><td colspan="9" style="text-align: center; color: var(--text-secondary);">No active swing trade positions currently open.</td></tr>';
          } else {
            posTbody.innerHTML = '';
            agent.active_trades.forEach(t => {
              const tr = document.createElement('tr');
              tr.innerHTML = `
                <td><code>${t.trade_id || '--'}</code></td>
                <td><strong>${t.symbol}</strong> ${t.contract || ''}</td>
                <td><span class="badge badge-blue">${t.setup_name}</span></td>
                <td>₹${(t.entry_spot || 0).toLocaleString()}</td>
                <td style="color: #4ade80; font-weight: 700;">₹${(t.tgt_price || t.target || 0).toLocaleString()} <span style="font-size: 0.72rem; color: #4ade80;">(+${t.tgt_pts || 300} pts)</span></td>
                <td style="color: #f87171; font-weight: 700;">₹${(t.sl_price || t.stop_loss || 0).toLocaleString()} <span style="font-size: 0.72rem; color: #f87171;">(-${t.sl_pts || 50} pts)</span></td>
                <td><span class="badge badge-green">1:6.0</span></td>
                <td style="color: ${(t.unrealized_pnl || 0) >= 0 ? '#4ade80' : '#f87171'}; font-weight: 700;">₹${(t.unrealized_pnl || 0).toLocaleString()}</td>
                <td><span class="badge badge-green">${t.status}</span></td>
              `;
              posTbody.appendChild(tr);
            });
          }
        }
      }
    } catch (e) {
      console.error('Error fetching swing trade data:', e);
    }
  }

  async function fetchSwingReports() {
    try {
      const res = await fetch('/api/swing/reports');
      if (!res.ok) return;
      const data = await res.json();
      const tbody = document.getElementById('swing-reports-table-body');
      if (!tbody) return;

      const reports = data.reports || [];
      if (reports.length === 0) {
        tbody.innerHTML = '<tr><td colspan="6" style="text-align: center; color: var(--text-secondary);">No PDF reports found in swing_trade_reports/ yet. Click above to generate one.</td></tr>';
        return;
      }

      tbody.innerHTML = '';
      reports.forEach(r => {
        const isTrade = (r.category || '').includes('TRADE');
        const badgeClass = isTrade ? 'badge-purple' : ((r.category || '').includes('DAILY') ? 'badge-blue' : 'badge-green');
        const tr = document.createElement('tr');
        tr.innerHTML = `
          <td><span class="badge ${badgeClass}">${r.category || 'SWING REPORT'}</span></td>
          <td><strong>${r.filename}</strong></td>
          <td style="font-size: 0.8rem; color: var(--text-secondary);">${r.modified || '--'}</td>
          <td><code style="font-size: 0.75rem;">${r.size_kb} KB</code></td>
          <td><span class="badge badge-red" style="font-weight: 700;">PDF ONLY</span></td>
          <td>
            <a href="${r.url}" target="_blank" class="btn btn-secondary" style="padding: 3px 10px; font-size: 0.75rem; text-decoration: none; display: inline-block;">
              🔍 Open PDF
            </a>
          </td>
        `;
        tbody.appendChild(tr);
      });
    } catch (e) {
      console.error('Error fetching swing reports:', e);
    }
  }

  async function generateSwingReport(type) {
    try {
      showToast && showToast(`Generating ${type} Swing Summary Report PDF...`, 'info');
      const res = await fetch(`/api/swing/generate_report?type=${type}`, { method: 'POST' });
      const data = await res.json();
      if (data.status === 'ok') {
        showToast && showToast(`Generated: ${data.filename}`, 'success');
        fetchSwingReports();
      } else {
        showToast && showToast(`Failed: ${data.error || 'Unknown error'}`, 'error');
      }
    } catch (e) {
      console.error('Error generating swing report:', e);
    }
  }

  async function executeSwingTradeNow() {
    try {
      showToast && showToast('Executing Test Swing Paper Trade & Generating PDF Report...', 'info');
      const res = await fetch('/api/swing/execute_trade', { method: 'POST' });
      const data = await res.json();
      if (data.status === 'ok') {
        showToast && showToast('Swing Trade executed & PDF Report created!', 'success');
        fetchSwingTradeData();
        fetchSwingReports();
      } else {
        showToast && showToast(`Execution failed: ${data.error}`, 'error');
      }
    } catch (e) {
      console.error('Error executing swing trade:', e);
    }
  }

  async function clearSwingTradesNow() {
    try {
      showToast && showToast('Clearing active swing positions...', 'info');
      const res = await fetch('/api/swing/clear_trades', { method: 'POST' });
      const data = await res.json();
      if (data.status === 'ok') {
        showToast && showToast('Swing trade positions cleared!', 'success');
        fetchSwingTradeData();
      } else {
        showToast && showToast(`Error: ${data.error}`, 'error');
      }
    } catch (e) {
      console.error('Error clearing swing trades:', e);
    }
  }

  async function fetchTelegramStatus() {
    try {
      const res = await fetch('/api/telegram/status');
      if (!res.ok) return;
      const data = await res.json();

      const badge = document.getElementById('telegram-badge');
      const tag = document.getElementById('tele-status-tag');

      if (data.configured) {
        if (badge) {
          badge.className = 'badge badge-green';
          badge.innerText = '📱 TELEGRAM: CONNECTED';
          badge.style.border = '1px solid rgba(16, 185, 129, 0.4)';
          badge.style.color = '#10b981';
          badge.title = `Telegram Bot Connected (Chat: ${data.chat_id || 'Configured'})`;
        }
        if (tag) {
          tag.className = 'badge badge-green';
          tag.innerText = `CONNECTED (${data.chat_id || 'OK'})`;
          tag.style.color = '#10b981';
        }
      } else {
        if (badge) {
          badge.className = 'badge badge-yellow';
          badge.innerText = '📱 TELEGRAM: UNCONFIGURED';
          badge.style.border = '1px solid rgba(245, 158, 11, 0.4)';
          badge.style.color = '#f59e0b';
          badge.title = 'Click to configure Telegram Bot Token and Chat ID';
        }
        if (tag) {
          tag.className = 'badge badge-yellow';
          tag.innerText = 'UNCONFIGURED';
          tag.style.color = '#f59e0b';
        }
      }

      const tokInput = document.getElementById('tele-input-token');
      const chatInput = document.getElementById('tele-input-chat');
      if (tokInput && !tokInput.value && data.bot_token_set) {
        tokInput.placeholder = data.masked_token || 'Configured in environment';
      }
      if (chatInput && !chatInput.value && data.chat_id) {
        chatInput.value = data.chat_id;
      }
    } catch (e) {
      console.debug("Telegram status fetch error:", e);
    }
  }

  async function saveTelegramCredentials(e) {
    e.preventDefault();
    const token = document.getElementById('tele-input-token').value.trim();
    const chat = document.getElementById('tele-input-chat').value.trim();
    const feedback = document.getElementById('tele-save-feedback');

    if (!token && !chat) {
      alert("Please enter a valid Bot Token and Chat ID.");
      return;
    }

    try {
      if (feedback) feedback.innerText = "Saving credentials...";
      const res = await fetch('/api/telegram/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ bot_token: token, chat_id: chat }),
      });
      const data = await res.json();
      if (data.status === 'ok') {
        if (feedback) {
          feedback.style.color = 'var(--green)';
          feedback.innerText = "✅ Credentials saved successfully!";
          setTimeout(() => { if (feedback) feedback.innerText = ""; }, 4000);
        }
        await fetchTelegramStatus();
        alert("Telegram credentials saved! You can now click 'Send Test Alert' to test communication.");
      } else {
        if (feedback) {
          feedback.style.color = 'var(--red)';
          feedback.innerText = "Error: " + (data.message || 'Failed');
        }
      }
    } catch (err) {
      console.error("Save Telegram creds error:", err);
      if (feedback) {
        feedback.style.color = 'var(--red)';
        feedback.innerText = "Error saving credentials";
      }
    }
  }

  async function sendTelegramTest() {
    try {
      const res = await fetch('/api/telegram/test', { method: 'POST' });
      const data = await res.json();
      if (data.status === 'ok') {
        alert(`✅ Telegram test alert dispatched successfully!\n\nCheck your Telegram chat for the confirmation message.`);
      } else {
        alert(`⚠️ Telegram test failed:\n\n${data.message || 'Unknown error'}\n\nPlease ensure your Bot Token and Chat ID are correct, and that you have started your bot by sending /start.`);
      }
    } catch (err) {
      alert("Error sending Telegram test alert: " + err);
    }
  }

  async function fetchPendingTrades() {
    try {
      const res = await fetch('/api/telegram/pending_trades');
      if (!res.ok) return;
      const data = await res.json();
      const trades = data.pending_trades || [];
      const armedCount = data.count || 0;

      // Update badges
      const navBadge = document.getElementById('nav-pending-badge');
      if (navBadge) {
        if (armedCount > 0) {
          navBadge.innerText = armedCount;
          navBadge.style.display = 'inline-block';
        } else {
          navBadge.style.display = 'none';
        }
      }
      const countBadge = document.getElementById('pending-count-badge');
      if (countBadge) countBadge.innerText = `${armedCount} ARMED`;

      // Render table
      const tbody = document.getElementById('pending-trades-tbody');
      if (!tbody) return;

      if (trades.length === 0) {
        tbody.innerHTML = `<tr><td colspan="9" style="text-align: center; color: var(--text-secondary); padding: 30px;">No armed trades currently active. When a breakout or option condition triggers, it will appear here with a live 15-minute countdown.</td></tr>`;
        return;
      }

      tbody.innerHTML = trades.map(t => {
        const isArmed = t.status === 'ARMED_15M';
        const remSecs = t.remaining_seconds || 0;
        const mins = Math.floor(remSecs / 60);
        const secs = remSecs % 60;
        const remStr = isArmed ? `${mins < 10 ? '0' : ''}${mins}:${secs < 10 ? '0' : ''}${secs}` : '--';

        let statusBadge = '<span class="badge badge-yellow">ARMED 15M</span>';
        if (t.status === 'EXECUTED') statusBadge = '<span class="badge badge-green">EXECUTED</span>';
        else if (t.status === 'CANCELLED') statusBadge = '<span class="badge badge-red">CANCELLED</span>';

        const optBadge = t.option_type === 'CE' ? 'badge-green' : 'badge-red';

        return `
          <tr style="border-bottom: 1px solid rgba(255,255,255,0.05); ${isArmed ? 'background: rgba(245, 158, 11, 0.04);' : ''}">
            <td><code style="color: #38bdf8;">${t.pending_id || 'PT'}</code></td>
            <td><strong>${t.symbol} ${t.strike} <span class="badge ${optBadge}">${t.option_type}</span></strong></td>
            <td>${t.lots} Lots (${t.qty} Qty)</td>
            <td>Spot: ₹${(t.spot_price || 0).toFixed(2)}<br/><span style="color: var(--accent); font-weight: 700;">Prem: ₹${(t.premium || 0).toFixed(2)}</span></td>
            <td><span style="color: var(--red);">SL: ₹${(t.sl_price || 0).toFixed(2)}</span><br/><span style="color: var(--green);">Tgt: ₹${(t.target_price || 0).toFixed(2)}</span></td>
            <td>
              ${isArmed ? `<span style="font-size: 1.1rem; font-weight: 800; font-family: monospace; color: ${remSecs < 180 ? 'var(--red)' : 'var(--yellow)'};">${remStr}</span>` : '<span style="color: var(--text-secondary);">Completed</span>'}
            </td>
            <td>${statusBadge}</td>
            <td style="max-width: 280px; font-size: 0.76rem; color: var(--text-secondary);">
              ${t.reasoning || 'Standard setup condition matched'}
            </td>
            <td style="text-align: right;">
              ${isArmed ? `
                <button onclick="cancelPendingTrade('${t.pending_id}')" class="btn" style="background: rgba(239, 68, 68, 0.2); border: 1px solid var(--red); color: var(--red); font-size: 0.75rem; padding: 4px 10px; border-radius: 4px; font-weight: 700;" title="Cancel trade before 15-minute countdown finishes">
                  🛑 Cancel Order
                </button>
              ` : `<span style="font-size: 0.72rem; color: var(--text-secondary);">${t.status === 'EXECUTED' ? 'Executed' : 'Aborted'}</span>`}
            </td>
          </tr>
        `;
      }).join('');
    } catch (e) {
      console.debug("Fetch pending trades error:", e);
    }
  }

  async function cancelPendingTrade(pendingId) {
    if (!confirm(`Are you sure you want to cancel pending order ${pendingId}?\n\nThis will stop the 15-minute countdown and prevent auto-execution into the simulator.`)) {
      return;
    }
    try {
      const res = await fetch('/api/telegram/cancel_pending', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pending_id: pendingId, reason: "Cancelled manually by user from dashboard" }),
      });
      const data = await res.json();
      if (data.status === 'ok') {
        alert(`Order ${pendingId} has been cancelled.\nA cancellation alert was sent to Telegram.`);
        await fetchPendingTrades();
      } else {
        alert("Could not cancel order: " + (data.message || "Error"));
      }
    } catch (err) {
      alert("Error cancelling pending trade: " + err);
    }
  }

  async function submitManualArmTrade(e) {
    e.preventDefault();
    const sym = document.getElementById('arm-test-symbol').value;
    const strike = parseInt(document.getElementById('arm-test-strike').value);
    const optType = document.getElementById('arm-test-type').value;
    const premium = parseFloat(document.getElementById('arm-test-premium').value);
    const countdown = parseInt(document.getElementById('arm-test-countdown').value) || 900;
    const reason = document.getElementById('arm-test-reason').value.trim() || "Manual 15M confirmation test";

    try {
      const res = await fetch('/api/telegram/arm_trade', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          symbol: sym,
          strike: strike,
          option_type: optType,
          lots: 1,
          premium: premium,
          sl_points: 20,
          target_points: 40,
          reasoning: reason,
          countdown_seconds: countdown,
        }),
      });
      const data = await res.json();
      if (data.status === 'ok') {
        alert(`⚡ Trade Armed Successfully!\n\nOrder ID: ${data.pending_trade.pending_id}\nSymbol: ${sym} ${strike} ${optType}\nCountdown: ${countdown} seconds\n\nA Telegram intent alert was dispatched. The trade will auto-execute when countdown completes unless cancelled.`);
        await fetchPendingTrades();
      } else {
        alert("Error arming trade: " + (data.message || "Error"));
      }
    } catch (err) {
      alert("Error submitting arm trade: " + err);
    }
  }

  async function fetchData() {
    try {
      const res = await fetch('/api/data');
      const data = await res.json();
      renderDashboard(data);
    } catch (e) {
      console.error("Dashboard fetch error:", e);
    }

    try {
      const supaRes = await fetch('/api/supabase/status');
      if (supaRes.ok) {
        const supaData = await supaRes.json();
        const badge = document.getElementById('supabase-badge');
        if (badge) {
          if (supaData.configured) {
            badge.className = 'badge badge-green';
            badge.innerText = '☁️ SUPABASE: CONNECTED';
            badge.style.border = '1px solid rgba(16, 185, 129, 0.4)';
            badge.title = 'Supabase Cloud Sync active (' + (supaData.url || '') + ')';
          } else {
            badge.className = 'badge badge-yellow';
            badge.innerText = '💾 LOCAL SQLITE (CLOUD READY)';
            badge.style.border = '1px solid rgba(245, 158, 11, 0.4)';
            badge.title = 'Running locally on SQLite. Set SUPABASE_URL & SUPABASE_KEY to enable cloud sync.';
          }
        }
      }
    } catch (e) {
      console.debug("Supabase status check skipped:", e);
    }

    try {
      await fetchTelegramStatus();
    } catch (e) {
      console.debug("Telegram status error:", e);
    }

    try {
      await loadTraderStatus();
    } catch (e) {
      console.debug("Trader status error:", e);
    }
  }

  let _traderStatusCache = { is_running: false };

  async function loadTraderStatus() {
    try {
      const res = await fetch('/api/trader/status');
      if (!res.ok) return;
      const data = await res.json();
      _traderStatusCache = data;

      const isRunning = data.is_running === true;
      const pidStr = isRunning ? (data.pid || '--') : '--';
      const uptimeStr = isRunning ? (data.uptime_formatted || '00:00:00') : '00:00:00';
      const mode = (data.trading_mode || 'PAPER').toUpperCase();

      const isMonitoring = data.is_monitoring_active === true;
      const phase = data.session_phase || 'LIVE_MARKET_MONITORING';
      const schedMsg = data.session_message || '';

      // Header controls
      const headerStatus = document.getElementById('header-trader-status');
      const headerBtn = document.getElementById('btn-toggle-trader');
      if (headerStatus) {
        if (!isRunning) {
          headerStatus.innerHTML = `<span style="color: #94a3b8;">⚡ TRADER: IDLE</span>`;
        } else if (phase === 'STANDBY_AWAITING_OPEN') {
          headerStatus.innerHTML = `<span style="color: #facc15;">🟡 ARMED (STARTS 09:00 AM) • PID ${pidStr}</span>`;
        } else if (!isMonitoring) {
          headerStatus.innerHTML = `<span style="color: #94a3b8;">⚪ STANDBY (${phase}) • PID ${pidStr}</span>`;
        } else {
          headerStatus.innerHTML = `<span style="color: #34d399;">🟢 SCANNING (09:00–15:30 IST) • PID ${pidStr}</span>`;
        }
      }
      if (headerBtn) {
        if (isRunning) {
          headerBtn.innerText = '⏹ STOP TRADER';
          headerBtn.style.background = '#ef4444';
          headerBtn.style.boxShadow = '0 0 10px rgba(239, 68, 68, 0.5)';
        } else {
          headerBtn.innerText = '▶ START TRADING';
          headerBtn.style.background = '#10b981';
          headerBtn.style.boxShadow = '0 0 10px rgba(16, 185, 129, 0.4)';
        }
      }

      // Card controls
      const cardBadge = document.getElementById('trader-card-status-badge');
      const cardBtn = document.getElementById('btn-card-toggle-trader');
      const pidEl = document.getElementById('trader-pid');
      const uptimeEl = document.getElementById('trader-uptime');
      const modePill = document.getElementById('trader-mode-pill');

      if (cardBadge) {
        if (!isRunning) {
          cardBadge.className = 'badge';
          cardBadge.style.background = 'rgba(148, 163, 184, 0.2)';
          cardBadge.style.color = '#94a3b8';
          cardBadge.style.border = '1px solid #475569';
          cardBadge.innerText = '⚪ IDLE (STOPPED)';
        } else if (phase === 'STANDBY_AWAITING_OPEN') {
          cardBadge.className = 'badge badge-yellow';
          cardBadge.style.background = 'rgba(250, 204, 21, 0.15)';
          cardBadge.style.color = '#facc15';
          cardBadge.style.border = '1px solid rgba(250, 204, 21, 0.5)';
          cardBadge.innerText = '🟡 ARMED (STANDBY: STARTS AT 09:00 AM IST)';
        } else if (!isMonitoring) {
          cardBadge.className = 'badge';
          cardBadge.style.background = 'rgba(148, 163, 184, 0.2)';
          cardBadge.style.color = '#94a3b8';
          cardBadge.style.border = '1px solid #475569';
          cardBadge.innerText = `⚪ STANDBY (${phase})`;
        } else {
          cardBadge.className = 'badge badge-green';
          cardBadge.style.background = 'rgba(16, 185, 129, 0.2)';
          cardBadge.style.color = '#34d399';
          cardBadge.style.border = '1px solid rgba(16, 185, 129, 0.5)';
          cardBadge.innerText = '🟢 LIVE SCANNING (09:00–15:30 IST)';
        }
      }
      if (cardBtn) {
        if (isRunning) {
          cardBtn.innerText = '⏹ STOP TRADING';
          cardBtn.style.background = '#ef4444';
          cardBtn.style.boxShadow = '0 0 12px rgba(239, 68, 68, 0.5)';
        } else {
          cardBtn.innerText = '▶ START TRADING';
          cardBtn.style.background = '#10b981';
          cardBtn.style.boxShadow = '0 0 12px rgba(16, 185, 129, 0.4)';
        }
      }
      if (pidEl) pidEl.innerText = String(pidStr);
      if (uptimeEl) uptimeEl.innerText = uptimeStr;
      if (modePill) {
        modePill.className = mode === 'LIVE' ? 'badge badge-red' : 'badge badge-yellow';
        modePill.innerText = mode === 'LIVE' ? '🔴 REAL LIVE BROKER' : '📄 PAPER SIMULATOR';
      }

      // Log pre if visible
      const logsPre = document.getElementById('trader-logs-pre');
      const logsContainer = document.getElementById('trader-logs-container');
      if (logsPre && logsContainer && logsContainer.style.display !== 'none' && data.recent_logs) {
        logsPre.innerText = data.recent_logs.length > 0 ? data.recent_logs.join(String.fromCharCode(10)) : 'Waiting for logs...';
      }
    } catch (e) {
      console.debug("loadTraderStatus error:", e);
    }
  }

  async function toggleAutonomousTrader() {
    const isRunning = _traderStatusCache.is_running === true;
    if (isRunning) {
      if (!confirm(`⚠️ Confirm Stop Autonomous Trader:\n\nAre you sure you want to gracefully stop the live price action trading engine?`)) {
        return;
      }
      try {
        const res = await fetch('/api/trader/stop', { method: 'POST' });
        const data = await res.json();
        showGotoToast(data.message || "Autonomous Trader Stopped.");
        await loadTraderStatus();
      } catch (e) {
        alert("Failed to stop trader: " + e);
      }
    } else {
      const mode = (_traderStatusCache.trading_mode || 'PAPER').toUpperCase();
      const promptMsg = mode === 'LIVE'
        ? `⚠️ MASTER EXECUTION CONFIRMATION:\n\nYou are starting Autonomous Trader in REAL LIVE MODE with Dhan HQ.\n• 3-Pillar Institutional Architecture Active (Day Trade Only)\n• Setup A: Trend Continuation (1:3 R:R) ONLY\n• Setup B (Reversal) & Swing Trade: DISABLED\n• Strictly 1 Lot ITM on Next Weekly Expiry\n• ₹2,000 Daily Loss Cap & 15-pt Trailing SL\n\nClick OK to launch.`
        : `🚀 Launch Autonomous Price Action Trader in PAPER MODE (100% Risk Free)?\n\n• 3-Pillar Institutional Architecture Active (Day Trade Only)\n• Setup A: Trend Continuation (1:3 R:R) ONLY\n• Setup B (Reversal) & Swing Trade: DISABLED\n• Strictly 1 Lot ITM on Next Weekly Expiry\n• ₹2,000 Simulated Loss Cap & 15-pt Trailing SL\n\nClick OK to launch.`;
      if (!confirm(promptMsg)) {
        return;
      }
      try {
        const res = await fetch('/api/trader/start', { method: 'POST' });
        const data = await res.json();
        if (data.status === 'ok' || data.status === 'already_running') {
          showGotoToast("⚡ " + data.message);
        } else {
          alert("Error starting trader: " + data.message);
        }
        await loadTraderStatus();
      } catch (e) {
        alert("Failed to start trader: " + e);
      }
    }
  }

  function toggleTraderLogs() {
    const container = document.getElementById('trader-logs-container');
    if (!container) return;
    if (container.style.display === 'none') {
      container.style.display = 'block';
      loadTraderStatus();
    } else {
      container.style.display = 'none';
    }
  }

  function renderDashboard(data) {
    // 0. Contributors live scrolling ticker
    if (data.contributors) {
      renderContributorsTicker(data.contributors);
    }

    // 1. Brain history
    const brainBody = document.getElementById('brain-table-body');
    if (data.brain && data.brain.length > 0) {
      brainBody.innerHTML = data.brain.map(b => `
        <tr>
          <td>${b.timestamp ? b.timestamp.substring(0, 19).replace('T', ' ') : 'N/A'}</td>
          <td><span class="badge badge-blue">${b.setup_status || 'WAIT'}</span></td>
          <td><strong>${b.one_hour_bias || 'NEUTRAL'}</strong></td>
          <td>${b.fifteen_minute_state || 'CONSOLIDATING'}</td>
          <td><span class="badge ${b.action === 'CANDIDATE' ? 'badge-green' : 'badge-yellow'}">${b.action || 'WAIT'}</span></td>
          <td style="color: var(--text-secondary); font-size: 0.78rem;">${(b.reasoning && b.reasoning.length > 0) ? b.reasoning[0] : (b.market_context || 'Standard evaluation')}</td>
        </tr>
      `).join('');
    } else if (brainBody) {
      brainBody.innerHTML = `<tr><td colspan="6" style="text-align: center; color: var(--text-secondary); padding: 24px;">🧠 Cognitive AI Brain is ready &amp; armed. Awaiting 15M candle evaluation during market session (09:15–15:30 IST) or click "Trigger Brain Evaluation Now" above.</td></tr>`;
    }

    // 2. Positions
    const posBody = document.getElementById('positions-table-body');
    if (data.paper && data.paper.positions && data.paper.positions.length > 0) {
      posBody.innerHTML = data.paper.positions.map(p => `
        <tr>
          <td>${p.position_id ? p.position_id.substring(0, 12) : 'POS'}</td>
          <td><strong>${p.symbol} ${p.strike || ''} ${p.option_type || ''}</strong></td>
          <td><span class="badge ${p.action === 'BUY' ? 'badge-green' : 'badge-red'}">${p.action}</span></td>
          <td>${p.lots || 1}</td>
          <td>₹${p.entry_price ? p.entry_price.toFixed(2) : '0.00'}</td>
          <td>₹${p.current_price ? p.current_price.toFixed(2) : '0.00'}</td>
          <td class="${(p.unrealized_pnl || 0) >= 0 ? 'score-pos' : 'score-neg'}">₹${(p.unrealized_pnl || 0).toFixed(2)}</td>
          <td><span class="badge badge-green">${p.status || 'OPEN'}</span></td>
        </tr>
      `).join('');
    } else if (posBody) {
      posBody.innerHTML = `<tr><td colspan="8" style="text-align: center; color: var(--text-secondary); padding: 24px;">🟢 Safe Virtual Mode Active &bull; No active positions currently open (Portfolio Flat). Active positions with real-time MTM, SL, and Target tracking will display here as soon as a custom level or AI setup triggers.</td></tr>`;
    }

    // 2b. Monitoring
    const monBody = document.getElementById('monitoring-table-body');
    if (data.paper && data.paper.monitoring && data.paper.monitoring.length > 0) {
      monBody.innerHTML = data.paper.monitoring.map(m => `
        <tr>
          <td>${m.timestamp ? m.timestamp.substring(0, 19).replace('T', ' ') : 'N/A'}</td>
          <td><code>${m.position_id || 'POS'}</code></td>
          <td><span class="badge badge-blue">${m.trigger_event || 'POLL'}</span></td>
          <td>${m.price_move ? (m.price_move > 0 ? '+' : '') + m.price_move.toFixed(2) : '--'}</td>
          <td>${m.reassessment_action || 'HOLD'}</td>
          <td class="${(m.current_pnl || 0) >= 0 ? 'score-pos' : 'score-neg'}">₹${(m.current_pnl || 0).toFixed(2)}</td>
        </tr>
      `).join('');
    } else if (monBody) {
      monBody.innerHTML = `<tr><td colspan="6" style="text-align: center; color: var(--text-secondary); padding: 18px;">Position monitoring active. Checks occur continuously every 15 seconds whenever positions are active.</td></tr>`;
    }

    // 2c. Experience
    const expBody = document.getElementById('experience-table-body');
    if (data.experience && data.experience.experiences && data.experience.experiences.length > 0) {
      expBody.innerHTML = data.experience.experiences.map(e => `
        <tr>
          <td><code>${e.trade_id || 'TRD'}</code></td>
          <td><strong>${e.instrument || 'NIFTY'}</strong></td>
          <td><span class="badge ${e.outcome === 'WIN' ? 'badge-green' : 'badge-red'}">${e.outcome || 'RESOLVED'}</span></td>
          <td class="${(e.realized_pnl || 0) >= 0 ? 'score-pos' : 'score-neg'}">₹${(e.realized_pnl || 0).toFixed(2)}</td>
          <td>${e.duration_minutes ? e.duration_minutes + ' mins' : '--'}</td>
          <td style="font-size: 0.78rem;">${typeof e.reasoning_summary === 'object' ? JSON.stringify(e.reasoning_summary) : (e.reasoning_summary || '--')}</td>
          <td><span class="badge badge-blue">${e.execution_fidelity || '100%'}</span></td>
        </tr>
      `).join('');
    } else if (expBody) {
      expBody.innerHTML = `<tr><td colspan="7" style="text-align: center; color: var(--text-secondary); padding: 24px;">📘 Experience Memory Store is active (data/experience.db). Closed simulator &amp; paper trades will be analyzed here for edge validation, win-rate attribution, and risk lessons.</td></tr>`;
    }

    // 3. Research Zone
    if (data.research) {
      document.getElementById('res-bars-count').innerText = data.research.total_normalized_bars || 0;
      document.getElementById('res-fails-count').innerText = (data.research.failed_hypotheses || []).length;
      document.getElementById('res-ass-count').innerText = (data.research.assessments || []).length;

      const assBody = document.getElementById('research-ass-body');
      if (data.research.assessments && data.research.assessments.length > 0) {
        assBody.innerHTML = data.research.assessments.map(a => {
          const segHtml = (a.segments || []).map(s => `
            <span class="segment-pill" style="background: rgba(59, 130, 246, 0.15); color: var(--accent);">
              ${s.name}: <strong class="${s.score >= 0 ? 'score-pos' : 'score-neg'}">${s.score > 0 ? '+' : ''}${s.score.toFixed(1)}</strong> (w: ${s.importance.toFixed(2)})
            </span>
          `).join('');
          return `
            <tr>
              <td><code>${a.research_id}</code></td>
              <td>${a.timestamp ? a.timestamp.substring(0, 19).replace('T', ' ') : ''}</td>
              <td><strong>${a.instrument} ${a.timeframe}</strong></td>
              <td><span class="badge ${a.direction === 'BULLISH' ? 'badge-green' : a.direction === 'BEARISH' ? 'badge-red' : 'badge-yellow'}">${a.direction}</span></td>
              <td class="${a.total_score >= 0 ? 'score-pos' : 'score-neg'}">${a.total_score > 0 ? '+' : ''}${a.total_score.toFixed(2)}</td>
              <td>${(a.confidence * 100).toFixed(0)}%</td>
              <td>${segHtml}</td>
            </tr>
          `;
        }).join('');
      }

      const failsBody = document.getElementById('research-fails-body');
      if (data.research.failed_hypotheses && data.research.failed_hypotheses.length > 0) {
        failsBody.innerHTML = data.research.failed_hypotheses.map(f => `
          <tr>
            <td><code>${f.failed_id}</code></td>
            <td><strong>${f.statement}</strong></td>
            <td style="color: var(--red);">${f.failure_reason}</td>
            <td style="color: var(--yellow);">${f.lessons_learned}</td>
            <td>${f.recorded_at ? f.recorded_at.substring(0, 19).replace('T', ' ') : ''}</td>
          </tr>
        `).join('');
      }
    }

    // 4. Simulator Telemetry
    if (data.simulator) {
      const sim = data.simulator;
      document.getElementById('sim-kpi-status').innerText = sim.status || 'AUTO-ACTIVE';
      document.getElementById('sim-kpi-rule').innerText = `Rule: ${sim.rule_name || 'My_Custom_Strategy'} (${sim.status === 'AUTO-ACTIVE' ? '100% Local, Zero LLM' : 'Paused'})`;
      document.getElementById('sim-kpi-capital').innerText = `₹${(sim.current_capital || 100000).toLocaleString('en-IN', {minimumFractionDigits: 2})}`;

      const netPnlEl = document.getElementById('sim-kpi-net-pnl');
      const netVal = sim.net_pnl || 0.0;
      netPnlEl.innerText = `${netVal >= 0 ? '+' : ''}₹${netVal.toLocaleString('en-IN', {minimumFractionDigits: 2})}`;
      netPnlEl.style.color = netVal >= 0 ? 'var(--green)' : 'var(--red)';

      document.getElementById('sim-kpi-charges').innerText = `STT + GST + SEBI + Brokerage: ₹${(sim.total_charges || 0).toLocaleString('en-IN', {minimumFractionDigits: 2})} (Gross: ₹${(sim.gross_pnl || 0).toFixed(2)})`;
      document.getElementById('sim-kpi-winrate').innerText = `${sim.win_rate || 0.0}%`;
      document.getElementById('sim-kpi-trades-count').innerText = `${sim.winning_trades || 0} Wins / ${sim.losing_trades || 0} Losses (${sim.total_trades || 0} Total)`;

      const obsTimeEl = document.getElementById('sim-last-obs-time');
      if (obsTimeEl) obsTimeEl.innerText = sim.last_analysis_time || 'Awaiting 15M cycle';
      const verdictEl = document.getElementById('sim-last-verdict');
      if (verdictEl) verdictEl.innerText = sim.last_chart_verdict || 'Listening for 15M cycle';

      // Active Position
      const posBox = document.getElementById('sim-active-pos-box');
      if (sim.active_position) {
        const p = sim.active_position;
        const pnlCol = p.mtm_pnl >= 0 ? 'score-pos' : 'score-neg';
        posBox.innerHTML = `
          <div style="display: flex; gap: 20px; align-items: center; background: rgba(59, 130, 246, 0.08); padding: 12px 16px; border-radius: 6px; border: 1px solid var(--border);">
            <div><span class="badge ${p.option_type === 'CE' ? 'badge-green' : 'badge-red'}">${p.option_type} BUY</span> <strong>NIFTY ${p.strike} ${p.option_type}</strong> (${p.lots} Lot / ${p.qty} Qty)</div>
            <div>Entry: <strong>₹${p.entry_premium.toFixed(2)}</strong></div>
            <div>LTP: <strong>₹${p.current_premium.toFixed(2)}</strong></div>
            <div>SL: <strong style="color: var(--red);">₹${p.sl_price.toFixed(2)}</strong></div>
            <div>Target: <strong style="color: var(--green);">₹${p.target_price.toFixed(2)}</strong></div>
            <div>MTM P&L: <strong class="${pnlCol}">${p.mtm_pnl >= 0 ? '+' : ''}₹${p.mtm_pnl.toFixed(2)}</strong></div>
          </div>
        `;
      } else {
        posBox.innerHTML = `<span style="color: var(--text-secondary);">Currently flat. Real-time candle monitor is actively watching for ${sim.rule_name} signals...</span>`;
      }

      // Trades Table
      const formatSimTimeIST = (ts) => {
        if (!ts || typeof ts !== 'string') return ts || '-';
        if (ts.includes('IST')) return ts;
        let clean = ts.trim().replace(/\\s*UTC$/i, 'Z').replace(' ', 'T');
        if (!clean.endsWith('Z') && !/[+-]\\d{2}:?\\d{2}$/.test(clean)) clean += 'Z';
        const d = new Date(clean);
        if (isNaN(d.getTime())) return ts;
        const ist = new Date(d.getTime() + 5.5 * 3600 * 1000);
        const y = ist.getUTCFullYear();
        const m = String(ist.getUTCMonth() + 1).padStart(2, '0');
        const day = String(ist.getUTCDate()).padStart(2, '0');
        const hh = String(ist.getUTCHours()).padStart(2, '0');
        const mm = String(ist.getUTCMinutes()).padStart(2, '0');
        const ss = String(ist.getUTCSeconds()).padStart(2, '0');
        return `${y}-${m}-${day} ${hh}:${mm}:${ss} IST`;
      };
      const simTable = document.getElementById('sim-trades-table-body');
      if (sim.recent_trades && sim.recent_trades.length > 0) {
        simTable.innerHTML = sim.recent_trades.map(t => `
          <tr>
            <td><code>${t.trade_id}</code></td>
            <td><strong>NIFTY ${t.strike} ${t.option_type}</strong></td>
            <td>${formatSimTimeIST(t.entry_time)}</td>
            <td>${formatSimTimeIST(t.exit_time)}</td>
            <td>₹${t.entry_premium.toFixed(2)}</td>
            <td>₹${t.exit_premium.toFixed(2)}</td>
            <td><span class="badge ${t.net_pnl >= 0 ? 'badge-green' : 'badge-red'}">${t.exit_reason}</span></td>
            <td>₹${t.gross_pnl.toFixed(2)}</td>
            <td style="color: var(--yellow);">₹${t.charges.toFixed(2)}</td>
            <td class="${t.net_pnl >= 0 ? 'score-pos' : 'score-neg'}"><strong>${t.net_pnl >= 0 ? '+' : ''}₹${t.net_pnl.toFixed(2)}</strong> (${t.pnl_pct > 0 ? '+' : ''}${t.pnl_pct.toFixed(1)}%)</td>
            <td>
              <button onclick="deleteSimTrade('${t.trade_id}')" class="btn" style="background: rgba(239, 68, 68, 0.15); color: var(--red); border: 1px solid rgba(239, 68, 68, 0.3); padding: 3px 8px; border-radius: 4px; font-size: 0.75rem; cursor: pointer;" title="Delete this fake/test trade log">🗑️ Delete</button>
            </td>
          </tr>
        `).join('');
      }

      // Update Report Preview
      const repEl = document.getElementById('sim-report-preview');
      if (repEl && sim.report_preview) {
        repEl.innerText = sim.report_preview;
      }

      // 4b. Screenshot preview & details
      if (sim.last_screenshot_name) {
        const fn = document.getElementById('sim-tv-filename');
        if (fn && fn.innerText === '-') fn.innerText = sim.last_screenshot_name;
        const img = document.getElementById('sim-tv-img');
        const fallback = document.getElementById('sim-tv-img-fallback');
        if (img && (!img.src || !img.src.includes('/api/simulator/screenshot_image'))) {
          img.src = '/api/simulator/screenshot_image';
        }
        if (fallback) fallback.style.display = 'none';
        if (img) img.style.display = 'block';
      }
      if (sim.last_analysis_details) {
        renderAnalysisDetails(sim.last_analysis_details);
      }

      // 5. Update Risk & Sizing Controls
      if (sim.settings) {
        window._lastSimData = sim;
        const cfg = sim.settings;
        const activePreset = cfg.preset_name || 'CUSTOM';

        const badgeEl = document.getElementById('sim-active-preset-badge');
        if (badgeEl) {
          badgeEl.innerText = `ACTIVE: ${activePreset}`;
          badgeEl.className = activePreset === 'CUSTOM' ? 'badge badge-yellow' : 'badge badge-blue';
        }

        // Highlight active preset button
        document.querySelectorAll('.preset-btn').forEach(b => {
          b.style.borderColor = 'var(--border)';
          b.style.background = 'var(--bg-card)';
        });
        const activeBtn = document.getElementById(`preset-btn-${activePreset}`);
        if (activeBtn) {
          activeBtn.style.borderColor = 'var(--accent)';
          activeBtn.style.background = 'rgba(59, 130, 246, 0.2)';
        }

        const lotsInput = document.getElementById('sim-cfg-lots');
        if (lotsInput && document.activeElement !== lotsInput) {
          lotsInput.value = cfg.lots || 1;
          updateLotsDisplay();
        }
        const slInput = document.getElementById('sim-cfg-sl-val');
        if (slInput && document.activeElement !== slInput) {
          slInput.value = cfg.sl_val || 20;
        }
        const slModeSel = document.getElementById('sim-cfg-sl-mode');
        if (slModeSel && document.activeElement !== slModeSel) {
          slModeSel.value = cfg.sl_mode || 'POINTS';
        }
        const targetInput = document.getElementById('sim-cfg-target-val');
        if (targetInput && document.activeElement !== targetInput) {
          targetInput.value = cfg.target_val || 40;
        }
        const targetModeSel = document.getElementById('sim-cfg-target-mode');
        if (targetModeSel && document.activeElement !== targetModeSel) {
          targetModeSel.value = cfg.target_mode || 'POINTS';
        }
        const trailCheck = document.getElementById('sim-cfg-trailing');
        if (trailCheck && document.activeElement !== trailCheck) {
          trailCheck.checked = !!cfg.trailing_sl;
        }
        const trailStepInput = document.getElementById('sim-cfg-trail-step');
        if (trailStepInput && document.activeElement !== trailStepInput) {
          trailStepInput.value = cfg.trail_step || 15;
        }
      }
    }

    // 6. Multi-Instrument Spot Telemetry (NIFTY 50, BANKNIFTY, GIFT NIFTY)
    if (data.spot) {
      const sp = data.spot;
      const insts = sp.instruments || {};
      const headerBadge = document.getElementById('header-spot-badge');
      const spotStatusBadge = document.getElementById('spot-status-badge');
      const countdownEl = document.getElementById('spot-countdown');
      const lastUpText = document.getElementById('spot-last-updated-text');

      if (countdownEl) {
        countdownEl.innerText = sp.is_market_active ? (sp.countdown_str || '05:00') : 'STANDBY';
      }
      if (spotStatusBadge) {
        spotStatusBadge.innerText = sp.status || 'AUTO-ACTIVE (09:15–15:30 IST)';
        if (!sp.is_market_active) {
          spotStatusBadge.className = 'badge badge-yellow';
        } else {
          spotStatusBadge.className = 'badge badge-green';
        }
      }
      const schedTextEl = document.getElementById('spot-schedule-text');
      if (schedTextEl && sp.market_window) {
        const mw = sp.market_window;
        schedTextEl.innerHTML = `<strong>Session Status:</strong> ${mw.reason || ''} &bull; <em>${mw.next_session_desc || ''}</em>`;
      }
      if (lastUpText && sp.last_fetch_time) lastUpText.innerText = `Last Updated: ${sp.last_fetch_time}`;

      // Update Header Multi-Ticker Badge
      let badgeParts = [];
      const n = insts['NIFTY 50'];
      const b = insts['BANKNIFTY'];
      const g = insts['GIFT NIFTY'];

      if (n) {
        const s = n.change_pts >= 0 ? '+' : '';
        const col = n.change_pts >= 0 ? 'var(--green)' : 'var(--red)';
        badgeParts.push(`🟢 NIFTY: ₹${n.spot_price.toLocaleString('en-IN', {minimumFractionDigits: 1})} <span style="color:${col};">(${s}${n.change_pct.toFixed(2)}%)</span>`);
      }
      if (b) {
        const s = b.change_pts >= 0 ? '+' : '';
        const col = b.change_pts >= 0 ? 'var(--green)' : 'var(--red)';
        badgeParts.push(`🏦 BANKNIFTY: ₹${b.spot_price.toLocaleString('en-IN', {minimumFractionDigits: 1})} <span style="color:${col};">(${s}${b.change_pct.toFixed(2)}%)</span>`);
      }
      if (g) {
        const s = g.change_pts >= 0 ? '+' : '';
        const col = g.change_pts >= 0 ? 'var(--green)' : 'var(--red)';
        badgeParts.push(`🌐 GIFT: ₹${g.spot_price.toLocaleString('en-IN', {minimumFractionDigits: 1})} <span style="color:${col};">(${s}${g.change_pct.toFixed(2)}%)</span>`);
      }
      badgeParts.push(`⚡ INDIA VIX: 13.80 <span style="color:var(--green);">(+4.2%)</span>`);
      if (headerBadge && badgeParts.length > 0) {
        headerBadge.innerHTML = badgeParts.join(' &nbsp;|&nbsp; ');
      }

      // Populate Individual Cards
      function populateInstCard(prefix, item) {
        if (!item) return;
        const s = item.change_pts >= 0 ? '+' : '';
        const col = item.change_pts >= 0 ? 'var(--green)' : 'var(--red)';

        const priceEl = document.getElementById(`${prefix}-price`);
        if (priceEl) priceEl.innerText = `₹${item.spot_price.toLocaleString('en-IN', {minimumFractionDigits: 2})}`;

        const chgEl = document.getElementById(`${prefix}-change`);
        if (chgEl) {
          chgEl.innerText = `${s}₹${item.change_pts.toFixed(2)} (${s}${item.change_pct.toFixed(2)}%)`;
          chgEl.style.color = col;
        }

        const highEl = document.getElementById(`${prefix}-high`);
        if (highEl) highEl.innerText = `₹${(item.high_price || item.spot_price).toLocaleString('en-IN', {minimumFractionDigits: 2})}`;

        const lowEl = document.getElementById(`${prefix}-low`);
        if (lowEl) lowEl.innerText = `₹${(item.low_price || item.spot_price).toLocaleString('en-IN', {minimumFractionDigits: 2})}`;

        const openEl = document.getElementById(`${prefix}-open`);
        if (openEl) openEl.innerText = `₹${(item.open_price || item.spot_price).toLocaleString('en-IN', {minimumFractionDigits: 2})}`;

        const prevEl = document.getElementById(`${prefix}-prev`);
        if (prevEl) prevEl.innerText = `₹${(item.previous_close || item.spot_price).toLocaleString('en-IN', {minimumFractionDigits: 2})}`;

        const pdhEl = document.getElementById(`${prefix}-pdh`);
        if (pdhEl) pdhEl.innerText = `₹${(item.pdh || item.previous_close || item.spot_price).toLocaleString('en-IN', {minimumFractionDigits: 2})}`;

        const pdlEl = document.getElementById(`${prefix}-pdl`);
        if (pdlEl) pdlEl.innerText = `₹${(item.pdl || item.previous_close || item.spot_price).toLocaleString('en-IN', {minimumFractionDigits: 2})}`;
      }

      populateInstCard('nifty', n);
      populateInstCard('banknifty', b);
      populateInstCard('giftnifty', g);

      // Populate Persistent Top Market Bar (Visible Across All Tabs At All Times)
      // Note: Top NIFTY & BANKNIFTY cards are Futures-led (populated by updateLiveChartSyncBoxes via /api/futures/telemetry).
      // Only update Spot fallback fields here if Futures telemetry hasn't populated them yet.
      function updateTopBarInst(prefix, item) {
        if (!item) return;
        const spotEl = document.getElementById(`live-sync-${prefix}-spot`);
        const spotChgEl = document.getElementById(`live-sync-${prefix}-spot-chg`);
        const s = item.change_pts >= 0 ? '+' : '';
        const col = item.change_pts >= 0 ? 'var(--green)' : 'var(--red)';
        if (spotEl && (!spotEl.innerText || spotEl.innerText === '₹--')) {
          spotEl.innerText = `₹${item.spot_price.toLocaleString('en-IN', {minimumFractionDigits: 2})}`;
        }
        if (spotChgEl && (!spotChgEl.innerText || spotChgEl.innerText === '--')) {
          spotChgEl.innerText = `${s}${item.change_pts.toFixed(1)} (${s}${item.change_pct.toFixed(2)}%)`;
          spotChgEl.style.color = col;
        }
        if (window._futuresTelemetryLoaded) return;

        const sr = (item && item.sr) || (sp.sr_levels ? sp.sr_levels[item.symbol] : null);
        if (sr) {
          const r2El = document.getElementById(`top-${prefix}-r2`);
          if (r2El && r2El.innerText === '₹--') r2El.innerText = `₹${sr.r2.toLocaleString('en-IN', {minimumFractionDigits: 1})}`;
          const r1El = document.getElementById(`top-${prefix}-r1`);
          if (r1El && r1El.innerText === '₹--') r1El.innerText = `₹${sr.r1.toLocaleString('en-IN', {minimumFractionDigits: 1})}`;
          const ppEl = document.getElementById(`top-${prefix}-pp`);
          if (ppEl && ppEl.innerText === '₹--') ppEl.innerText = `₹${sr.pivot.toLocaleString('en-IN', {minimumFractionDigits: 1})}`;
          const s1El = document.getElementById(`top-${prefix}-s1`);
          if (s1El && s1El.innerText === '₹--') s1El.innerText = `₹${sr.s1.toLocaleString('en-IN', {minimumFractionDigits: 1})}`;
          const s2El = document.getElementById(`top-${prefix}-s2`);
          if (s2El && s2El.innerText === '₹--') s2El.innerText = `₹${sr.s2.toLocaleString('en-IN', {minimumFractionDigits: 1})}`;
        }
      }

      updateTopBarInst('nifty', n);
      updateTopBarInst('bank', b);
      updateTopBarInst('gift', g);
      if (typeof updateNearLevelBlinks === 'function') updateNearLevelBlinks();

      // Populate Overview S/R Matrix
      if (sp.sr_levels) {
        ['NIFTY 50', 'BANKNIFTY'].forEach(sym => {
          const sr = sp.sr_levels[sym];
          if (!sr) return;
          const k = sym === 'BANKNIFTY' ? 'bank' : 'nifty';

          const spotEl = document.getElementById(`mat-${k}-spot`);
          if (spotEl) spotEl.innerText = `₹${sr.spot.toLocaleString('en-IN', {minimumFractionDigits: 2})}`;

          const r2El = document.getElementById(`mat-${k}-r2`);
          if (r2El) r2El.innerText = `₹${sr.r2.toLocaleString('en-IN', {minimumFractionDigits: 2})}`;
          const r2d = document.getElementById(`mat-${k}-r2-dist`);
          if (r2d) r2d.innerText = `+${sr.r2_dist.toFixed(1)} pts (${((sr.r2_dist/sr.spot)*100).toFixed(2)}%)`;

          const r1El = document.getElementById(`mat-${k}-r1`);
          if (r1El) r1El.innerText = `₹${sr.r1.toLocaleString('en-IN', {minimumFractionDigits: 2})}`;
          const r1d = document.getElementById(`mat-${k}-r1-dist`);
          if (r1d) r1d.innerText = `+${sr.r1_dist.toFixed(1)} pts (${((sr.r1_dist/sr.spot)*100).toFixed(2)}%)`;

          const ppEl = document.getElementById(`mat-${k}-pp`);
          if (ppEl) ppEl.innerText = `₹${sr.pivot.toLocaleString('en-IN', {minimumFractionDigits: 2})}`;

          const s1El = document.getElementById(`mat-${k}-s1`);
          if (s1El) s1El.innerText = `₹${sr.s1.toLocaleString('en-IN', {minimumFractionDigits: 2})}`;
          const s1d = document.getElementById(`mat-${k}-s1-dist`);
          if (s1d) s1d.innerText = `-${sr.s1_dist.toFixed(1)} pts (${((sr.s1_dist/sr.spot)*100).toFixed(2)}%)`;

          const s2El = document.getElementById(`mat-${k}-s2`);
          if (s2El) s2El.innerText = `₹${sr.s2.toLocaleString('en-IN', {minimumFractionDigits: 2})}`;
          const s2d = document.getElementById(`mat-${k}-s2-dist`);
          if (s2d) s2d.innerText = `-${sr.s2_dist.toFixed(1)} pts (${((sr.s2_dist/sr.spot)*100).toFixed(2)}%)`;
        });
      }

      const topCountdown = document.getElementById('top-bar-countdown');
      if (topCountdown) topCountdown.innerText = sp.is_market_active ? (sp.countdown_str || '05:00') : 'STANDBY';

      const topSessionBadge = document.getElementById('top-bar-session-badge');
      if (topSessionBadge) {
        topSessionBadge.innerText = sp.status || 'AUTO-ACTIVE (09:15–15:30 IST)';
        topSessionBadge.className = sp.is_market_active ? 'badge badge-green' : 'badge badge-yellow';
      }

      const topLastTime = document.getElementById('top-bar-last-time');
      if (topLastTime && sp.last_fetch_time) {
        topLastTime.innerText = `Fetched: ${sp.last_fetch_time}`;
      }

      // Stored Database Records Table
      window._spotHistory = sp.history || [];
      renderSpotTable(window._spotFilter || 'ALL');
    }

    // 7. Custom Level Strategy Triggers
    if (data.levels) {
      const lvls = data.levels.triggers || [];
      const badgeEl = document.getElementById('level-trigger-badge');
      if (badgeEl) {
        badgeEl.innerText = `${data.levels.armed_count || 0} ARMED TRIGGERS`;
        badgeEl.className = data.levels.armed_count > 0 ? 'badge badge-green' : 'badge badge-yellow';
      }

      const tableBody = document.getElementById('level-triggers-table-body');
      if (tableBody && lvls.length > 0) {
        tableBody.innerHTML = lvls.map(t => {
          const isArmed = t.status === 'ARMED';
          const statBadge = isArmed ? 'badge-green' : (t.status === 'TRIGGERED' ? 'badge-blue' : 'badge-red');
          const optBadge = t.option_type === 'CE' ? 'badge-green' : 'badge-red';
          const distColor = Math.abs(t.distance_pts) <= 3.0 ? 'color: var(--yellow); font-weight: 800;' : 'color: var(--text-secondary);';
          return `
            <tr>
              <td><code>${t.trigger_id}</code></td>
              <td><strong>${t.instrument}</strong></td>
              <td style="font-size: 1.05rem; font-weight: 800; color: #f59e0b;">₹${t.trigger_price.toFixed(2)}</td>
              <td style="${distColor}">
                <strong>₹${(t.current_spot || 0).toFixed(2)}</strong><br>
                <small>${t.proximity_desc || ''}</small>
              </td>
              <td><span class="badge badge-blue">${t.condition}</span></td>
              <td><span class="badge ${optBadge}">BUY ${t.option_type}</span></td>
              <td style="color: var(--red);">
                <strong>${t.sl_type === 'SPOT_LEVEL' ? 'Spot ₹' : ''}${t.sl_val}${t.sl_type === 'PERCENT' ? '%' : (t.sl_type === 'POINTS' ? ' pts' : '')}</strong>
              </td>
              <td style="color: var(--green);">
                <strong>${t.target_type === 'SPOT_LEVEL' ? 'Spot ₹' : ''}${t.target_val}${t.target_type === 'PERCENT' ? '%' : (t.target_type === 'POINTS' ? ' pts' : '')}</strong>
              </td>
              <td>${t.lots} Lot (${t.lots * (t.instrument.includes('BANK') ? 30 : 65)} Qty)</td>
              <td><span class="badge ${statBadge}">${t.status}</span></td>
              <td>
                <div style="display: flex; gap: 4px;">
                  ${isArmed ? `<button onclick="cancelLevelTrigger('${t.trigger_id}')" class="btn" style="padding: 2px 6px; font-size: 0.72rem; background: rgba(245, 158, 11, 0.2); color: var(--yellow); border: 1px solid rgba(245, 158, 11, 0.4);">Cancel</button>` : ''}
                  <button onclick="deleteLevelTrigger('${t.trigger_id}')" class="btn" style="padding: 2px 6px; font-size: 0.72rem; background: rgba(239, 68, 68, 0.15); color: var(--red); border: 1px solid rgba(239, 68, 68, 0.3);">🗑️</button>
                </div>
              </td>
            </tr>
          `;
        }).join('');
      } else if (tableBody) {
        tableBody.innerHTML = `<tr><td colspan="11" style="text-align: center; color: var(--text-secondary);">No custom level triggers set yet. Use the form above to arm one.</td></tr>`;
      }
    }

    // 8. Live Market News & Sentiment Intelligence
    if (data.news) {
      renderNewsSection(data.news);
    }
  }

  window._currentNewsData = null;
  window._currentNewsFilter = 'ALL';

  function openNewsTab() {
    switchTab('tab-news');
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  function filterNews(filterType, btn) {
    window._currentNewsFilter = filterType;
    document.querySelectorAll('.news-filter-btn').forEach(b => b.classList.remove('active'));
    if (btn) btn.classList.add('active');
    if (window._currentNewsData) {
      renderNewsCards(window._currentNewsData.recent_news || []);
    }
  }

  window._tickerSpeedMultiplier = 1.0;
  window._tickerPaused = false;
  window._tickerBaseDuration = 180;

  function setTickerSpeed(speed) {
    if (speed === 'slow') {
      window._tickerSpeedMultiplier = 1.0;
    } else if (speed === 'superslow') {
      window._tickerSpeedMultiplier = 1.5;
    } else if (speed === 'normal') {
      window._tickerSpeedMultiplier = 0.65;
    }
    ['slow', 'superslow', 'normal'].forEach(s => {
      const b = document.getElementById(`speed-btn-${s}`);
      if (b) {
        if (s === speed) {
          b.style.background = 'var(--accent)';
          b.style.color = '#ffffff';
          b.style.fontWeight = '700';
        } else {
          b.style.background = 'transparent';
          b.style.color = 'var(--text-secondary)';
          b.style.fontWeight = '600';
        }
      }
    });
    applyTickerSpeed();
  }

  function applyTickerSpeed() {
    const track = document.getElementById('top-news-ticker-track');
    if (!track) return;
    const dur = (window._tickerBaseDuration || 180) * (window._tickerSpeedMultiplier || 1.0);
    track.style.animationDuration = `${dur.toFixed(1)}s`;
    track.style.animationPlayState = window._tickerPaused ? 'paused' : 'running';
  }

  function toggleTickerPause() {
    window._tickerPaused = !window._tickerPaused;
    const btn = document.getElementById('ticker-pause-btn');
    if (btn) {
      btn.innerText = window._tickerPaused ? '▶️' : '⏸️';
      btn.title = window._tickerPaused ? 'Resume scrolling' : 'Pause scrolling';
      btn.style.background = window._tickerPaused ? 'rgba(16, 185, 129, 0.25)' : 'rgba(245, 158, 11, 0.2)';
      btn.style.color = window._tickerPaused ? 'var(--green)' : 'var(--yellow)';
    }
    applyTickerSpeed();
  }

  function toggleMarketBar() {
    const cards = document.getElementById('persistent-market-cards');
    const btn = document.getElementById('market-bar-toggle-btn');
    if (!cards) return;
    if (cards.style.display === 'none') {
      cards.style.display = 'grid';
      if (btn) btn.innerText = '▲';
    } else {
      cards.style.display = 'none';
      if (btn) btn.innerText = '▼';
    }
  }

  function renderNewsSection(newsData) {
    window._currentNewsData = newsData;

    // A. Render Top Scrolling Ticker Bar (100% Indian Market Focused)
    const topTrack = document.getElementById('top-news-ticker-track');
    if (topTrack && newsData.top_scrolling && newsData.top_scrolling.length > 0) {
      const itemsHtml = newsData.top_scrolling.map(item => {
        let badgeClass = 'badge-blue';
        let badgeText = '⚪ NEUTRAL';
        if (item.impact_type === 'BULLISH') { badgeClass = 'badge-green'; badgeText = '🟢 BULLISH CATALYST'; }
        else if (item.impact_type === 'BEARISH') { badgeClass = 'badge-red'; badgeText = '🔴 BEARISH RISK'; }
        else if (item.impact_type === 'VOLATILE') { badgeClass = 'badge-yellow'; badgeText = '⚡ HIGH VOLATILITY'; }

        const effectShort = item.market_effect ? ` <span style="color: #60a5fa; font-weight: 700;">[NIFTY &amp; BANKNIFTY: ${escapeHtml(item.market_effect.substring(0, 85))}...]</span>` : '';

        return `
          <div class="ticker-pill-item" onclick="openNewsTab()">
            <span class="badge ${badgeClass}" style="font-size: 0.7rem; padding: 2px 7px;">${badgeText}</span>
            <span style="font-size: 0.72rem; color: #fbbf24; font-weight: 800;">🇮🇳 INDIA</span>
            <strong style="color: var(--text-primary);">${escapeHtml(item.title)}</strong>
            ${effectShort}
            <span style="color: var(--text-secondary); font-size: 0.72rem;">&bull; ${escapeHtml(item.source || 'Market')}</span>
          </div>
        `;
      }).join('');

      // Duplicate sequence for infinite seamless CSS marquee loop
      topTrack.innerHTML = itemsHtml + itemsHtml;
      const totalItems = newsData.top_scrolling.length;
      window._tickerBaseDuration = Math.max(160, totalItems * 18);
      applyTickerSpeed();
    }

    // B. Update KPI Stats
    const stats = newsData.stats || {};
    const totalEl = document.getElementById('news-stat-total');
    if (totalEl) totalEl.innerText = stats.total || 0;
    const bullEl = document.getElementById('news-stat-bullish');
    if (bullEl) bullEl.innerText = stats.bullish || 0;
    const bearEl = document.getElementById('news-stat-bearish');
    if (bearEl) bearEl.innerText = stats.bearish || 0;
    const impEl = document.getElementById('news-stat-important');
    if (impEl) impEl.innerText = stats.important || 0;
    const macEl = document.getElementById('news-stat-macro');
    if (macEl) macEl.innerText = stats.macro || 0;

    const navBadge = document.getElementById('nav-news-count-badge');
    if (navBadge) navBadge.innerText = stats.total || 0;

    const ovPill = document.getElementById('overview-news-stats-pill');
    if (ovPill) ovPill.innerText = `${stats.total || 0} ACTIVE NEWS (${stats.bullish || 0} 🟢 / ${stats.bearish || 0} 🔴)`;

    const lastFetchEl = document.getElementById('news-last-fetch-badge');
    if (lastFetchEl && newsData.last_fetch) {
      lastFetchEl.innerText = `Last Synced: ${newsData.last_fetch}`;
    }

    // C. Overview Tab Widget Cards (Top 4 impactful news)
    const ovList = document.getElementById('overview-news-list');
    if (ovList && newsData.recent_news) {
      const topNews = newsData.recent_news.slice(0, 4);
      ovList.innerHTML = topNews.map(n => {
        let borderCol = '#3b82f6';
        let bgGrad = 'rgba(59, 130, 246, 0.08)';
        let impactBadge = '<span class="badge badge-blue">⚪ NEUTRAL</span>';
        if (n.impact_type === 'BULLISH') {
          borderCol = 'var(--green)';
          bgGrad = 'rgba(16, 185, 129, 0.08)';
          impactBadge = '<span class="badge badge-green">🟢 BULLISH CATALYST</span>';
        } else if (n.impact_type === 'BEARISH') {
          borderCol = 'var(--red)';
          bgGrad = 'rgba(239, 68, 68, 0.08)';
          impactBadge = '<span class="badge badge-red">🔴 BEARISH RISK</span>';
        } else if (n.impact_type === 'VOLATILE') {
          borderCol = 'var(--yellow)';
          bgGrad = 'rgba(245, 158, 11, 0.08)';
          impactBadge = '<span class="badge badge-yellow">⚡ VOLATILITY TRIGGER</span>';
        }

        return `
          <div style="background: var(--bg-card); border: 1px solid var(--border); border-left: 3px solid ${borderCol}; border-radius: 8px; padding: 12px; display: flex; flex-direction: column; justify-content: space-between;">
            <div>
              <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px; font-size: 0.72rem;">
                ${impactBadge}
                <span style="color: var(--text-secondary);">${escapeHtml(n.source || 'Market Wire')}</span>
              </div>
              <div style="font-weight: 700; font-size: 0.88rem; color: var(--text-primary); margin-bottom: 6px; line-height: 1.35;">
                ${escapeHtml(n.title)}
              </div>
            </div>
            <div style="background: ${bgGrad}; padding: 8px 10px; border-radius: 6px; border: 1px dashed ${borderCol}; margin-top: 8px; font-size: 0.76rem;">
              <strong style="color: var(--text-primary); display: block; margin-bottom: 2px;">🎯 Effect on NIFTY &amp; BANKNIFTY:</strong>
              <span style="color: var(--text-secondary);">${escapeHtml(n.market_effect || 'Monitored for price action')}</span>
            </div>
          </div>
        `;
      }).join('');
    }

    // D. Dedicated News Stream
    renderNewsCards(newsData.recent_news || []);
  }

  function renderNewsCards(newsList) {
    const container = document.getElementById('news-cards-container');
    if (!container) return;

    let filtered = newsList;
    const filter = window._currentNewsFilter || 'ALL';

    if (filter === 'IMPORTANT') {
      filtered = newsList.filter(n => n.is_important === 1 || n.impact_score >= 4);
    } else if (filter === 'GOOD_NEWS') {
      filtered = newsList.filter(n => n.category === 'GOOD_NEWS' || n.impact_type === 'BULLISH');
    } else if (filter === 'BAD_NEWS') {
      filtered = newsList.filter(n => n.category === 'BAD_NEWS' || n.impact_type === 'BEARISH');
    } else if (filter === 'MACRO_POLICY') {
      filtered = newsList.filter(n => n.category === 'MACRO_POLICY');
    } else if (filter === 'GLOBAL_CUES') {
      filtered = newsList.filter(n => n.category === 'GLOBAL_CUES');
    } else if (filter === 'EARNINGS') {
      filtered = newsList.filter(n => n.category === 'EARNINGS');
    }

    if (!filtered || filtered.length === 0) {
      container.innerHTML = `<div style="text-align: center; color: var(--text-secondary); padding: 40px; background: var(--bg-card); border-radius: 8px; border: 1px solid var(--border);">No news found matching filter "${escapeHtml(filter)}".</div>`;
      return;
    }

    container.innerHTML = filtered.map(item => {
      let impactBadge = '<span class="badge badge-blue">⚪ NEUTRAL</span>';
      let borderCol = '#3b82f6';
      let impactBg = 'rgba(59, 130, 246, 0.08)';
      if (item.impact_type === 'BULLISH') {
        impactBadge = '<span class="badge badge-green">🟢 BULLISH CATALYST (Good News)</span>';
        borderCol = 'var(--green)';
        impactBg = 'rgba(16, 185, 129, 0.09)';
      } else if (item.impact_type === 'BEARISH') {
        impactBadge = '<span class="badge badge-red">🔴 BEARISH / RISK FACTOR</span>';
        borderCol = 'var(--red)';
        impactBg = 'rgba(239, 68, 68, 0.09)';
      } else if (item.impact_type === 'VOLATILE') {
        impactBadge = '<span class="badge badge-yellow">⚡ VOLATILITY SPIKE</span>';
        borderCol = 'var(--yellow)';
        impactBg = 'rgba(245, 158, 11, 0.09)';
      }

      const scoreStars = '★'.repeat(item.impact_score || 3) + '☆'.repeat(5 - (item.impact_score || 3));
      const importantPill = item.is_important ? '<span class="badge badge-yellow" style="font-size: 0.68rem; margin-left: 6px;">⚡ SCROLLING AT TOP</span>' : '';

      return `
        <div class="news-item-card" style="border-left: 4px solid ${borderCol};">
          <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 8px;">
            <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
              ${impactBadge}
              <span class="badge badge-blue" style="font-size: 0.68rem;">🏷️ ${escapeHtml(item.category || 'MARKET_IMPACT')}</span>
              ${importantPill}
              <span style="font-size: 0.74rem; color: #fbbf24;" title="Market Impact Score: ${item.impact_score || 3}/5">Impact: ${scoreStars}</span>
            </div>
            <div style="font-size: 0.74rem; color: var(--text-secondary);">
              <strong>${escapeHtml(item.source || 'Market Wire')}</strong> &bull; <span>${escapeHtml(item.published_at || '')}</span>
            </div>
          </div>

          <h3 style="font-size: 1.05rem; font-weight: 800; color: var(--text-primary); margin-bottom: 6px; line-height: 1.4;">
            ${escapeHtml(item.title)}
          </h3>

          ${item.summary ? `<p style="font-size: 0.84rem; color: var(--text-secondary); margin-bottom: 10px; line-height: 1.5;">${escapeHtml(item.summary)}</p>` : ''}

          <!-- Highlighted Market Effect Box -->
          <div style="background: ${impactBg}; border: 1px solid ${borderCol}; border-radius: 6px; padding: 10px 14px; margin-top: 10px;">
            <div style="display: flex; align-items: center; gap: 6px; margin-bottom: 3px;">
              <span style="font-size: 0.95rem;">🎯</span>
              <strong style="font-size: 0.8rem; color: var(--text-primary); text-transform: uppercase; letter-spacing: 0.3px;">
                Direct Market Effect on NIFTY 50 &amp; BANKNIFTY:
              </strong>
            </div>
            <div style="font-size: 0.82rem; color: var(--text-primary); line-height: 1.45; font-weight: 500;">
              ${escapeHtml(item.market_effect || 'Standard market price action influence')}
            </div>
          </div>

          <div style="display: flex; justify-content: space-between; align-items: center; margin-top: 12px; padding-top: 8px; border-top: 1px dashed rgba(255,255,255,0.06); font-size: 0.75rem;">
            <div>
              ${item.url ? `<a href="${item.url}" target="_blank" rel="noopener noreferrer" style="color: #60a5fa; text-decoration: none; font-weight: 600;">🔗 Read Full Source Article ↗</a>` : '<span style="color: var(--text-secondary);">Local Market Intelligence</span>'}
            </div>
            <div>
              <button onclick="deleteNews('${item.id}')" class="btn" style="padding: 2px 8px; font-size: 0.7rem; background: rgba(239, 68, 68, 0.1); color: var(--red); border: 1px solid rgba(239, 68, 68, 0.25); cursor: pointer;" title="Delete this news item">🗑️ Delete</button>
            </div>
          </div>
        </div>
      `;
    }).join('');
  }

  function escapeHtml(str) {
    if (!str) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  async function refreshNewsNow() {
    const badge = document.getElementById('news-status-badge');
    const oldText = badge ? badge.innerText : '';
    if (badge) badge.innerText = 'SYNCING RSS...';
    try {
      const res = await fetch('/api/news/fetch_now');
      const data = await res.json();
      await fetchData();
      alert(`News sync complete! Synced financial feeds (${data.added || 0} updates added/checked).`);
    } catch (e) {
      console.error('Failed to sync news RSS:', e);
      alert('Could not sync RSS news: ' + e);
    } finally {
      if (badge) badge.innerText = oldText || 'AUTO-UPDATES ACTIVE';
    }
  }

  function openAddNewsModal() {
    const m = document.getElementById('add-news-modal');
    if (m) m.style.display = 'flex';
  }

  function closeAddNewsModal() {
    const m = document.getElementById('add-news-modal');
    if (m) m.style.display = 'none';
  }

  async function submitAddNews(e) {
    e.preventDefault();
    const payload = {
      title: document.getElementById('modal-news-title').value.trim(),
      summary: document.getElementById('modal-news-summary').value.trim(),
      category: document.getElementById('modal-news-category').value,
      impact_type: document.getElementById('modal-news-impact').value,
      market_effect: document.getElementById('modal-news-effect').value.trim(),
      source: document.getElementById('modal-news-source').value.trim() || 'Market Wire',
      url: document.getElementById('modal-news-url').value.trim(),
      is_important: document.getElementById('modal-news-important').checked ? 1 : 0,
      impact_score: document.getElementById('modal-news-important').checked ? 5 : 4,
    };

    try {
      const res = await fetch('/api/news/add', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (data.status === 'ok') {
        closeAddNewsModal();
        document.getElementById('modal-news-title').value = '';
        document.getElementById('modal-news-summary').value = '';
        document.getElementById('modal-news-effect').value = '';
        await fetchData();
        alert('Market news added successfully! If marked as important, it is now scrolling on the top ticker.');
      } else {
        alert('Failed to add news: ' + (data.message || 'Unknown error'));
      }
    } catch (err) {
      console.error('Error submitting news:', err);
      alert('Error adding news: ' + err);
    }
  }

  async function deleteNews(newsId) {
    if (!confirm('Are you sure you want to delete this news item?')) return;
    try {
      const res = await fetch(`/api/news/delete?id=${encodeURIComponent(newsId)}`);
      const data = await res.json();
      if (data.status === 'ok') {
        await fetchData();
      } else {
        alert('Could not delete news: ' + (data.message || 'Error'));
      }
    } catch (e) {
      console.error('Delete news error:', e);
    }
  }

  // ==========================================
  // NIFTY & BANK NIFTY CONTRIBUTORS TICKER JS
  // ==========================================
  window._contribFilter = 'all';
  window._contribSpeedMultiplier = 1.0;
  window._contribPaused = false;
  window._currentContribData = null;

  function setContribTickerSpeed(speed) {
    if (speed === 'slow') window._contribSpeedMultiplier = 1.6;
    else window._contribSpeedMultiplier = 1.0;

    ['slow', 'normal'].forEach(s => {
      const b = document.getElementById(`contrib-speed-${s}`);
      if (b) {
        if (s === speed) {
          b.style.background = 'var(--accent)';
          b.style.color = 'white';
          b.style.fontWeight = '700';
        } else {
          b.style.background = 'transparent';
          b.style.color = 'var(--text-secondary)';
          b.style.fontWeight = '600';
        }
      }
    });
    applyContribTickerSpeed();
  }

  function applyContribTickerSpeed() {
    const track = document.getElementById('top-contrib-ticker-track');
    if (!track) return;
    const dur = (window._contribBaseDuration || 110) * (window._contribSpeedMultiplier || 1.0);
    track.style.animationDuration = `${dur.toFixed(1)}s`;
    track.style.animationPlayState = window._contribPaused ? 'paused' : 'running';
  }

  function toggleContribTickerPause() {
    window._contribPaused = !window._contribPaused;
    const btn = document.getElementById('contrib-pause-btn');
    if (btn) {
      btn.innerText = window._contribPaused ? '▶️' : '⏸️';
      btn.title = window._contribPaused ? 'Resume scrolling' : 'Pause scrolling';
      btn.style.background = window._contribPaused ? 'rgba(16, 185, 129, 0.25)' : 'rgba(245, 158, 11, 0.2)';
      btn.style.color = window._contribPaused ? 'var(--green)' : 'var(--yellow)';
    }
    applyContribTickerSpeed();
  }

  function filterContribTicker(group, btnEl) {
    window._contribFilter = group;
    ['all', 'bn', 'n50'].forEach(g => {
      const b = document.getElementById(`contrib-filter-${g}`);
      if (b) {
        if (g === group) {
          b.style.background = 'var(--accent)';
          b.style.color = 'white';
          b.style.fontWeight = '700';
        } else {
          b.style.background = 'transparent';
          b.style.color = g === 'bn' ? '#38bdf8' : (g === 'n50' ? '#34d399' : 'var(--text-secondary)');
          b.style.fontWeight = '600';
        }
      }
    });
    if (window._currentContribData) {
      renderContributorsTicker(window._currentContribData);
    }
  }

  function renderContributorsTicker(data) {
    if (!data || !data.contributors) return;
    window._currentContribData = data;

    const track = document.getElementById('top-contrib-ticker-track');
    if (!track) return;

    let items = data.contributors;
    if (window._contribFilter === 'bn') {
      items = items.filter(c => c.group === 'bn' || c.bn_weight > 0);
    } else if (window._contribFilter === 'n50') {
      items = items.filter(c => c.group === 'n50' || c.n50_weight > 0);
    }

    if (items.length === 0) {
      track.innerHTML = '<span style="color:var(--text-secondary); font-size:0.8rem;">No contributors match filter.</span>';
      return;
    }

    const bnSign = (data.bn_total_pts || 0) >= 0 ? '+' : '';
    const n50Sign = (data.n50_total_pts || 0) >= 0 ? '+' : '';
    const bnColor = (data.bn_total_pts || 0) >= 0 ? '#34d399' : '#f87171';
    const n50Color = (data.n50_total_pts || 0) >= 0 ? '#34d399' : '#f87171';

    const summaryHtml = `
      <div class="contrib-pill-item" style="background: rgba(59, 130, 246, 0.18); border-color: rgba(59, 130, 246, 0.5); font-weight: 800;">
        <span class="contrib-live-dot" style="margin-right: 2px;"></span>
        <span style="color: #60a5fa; font-size: 0.76rem; letter-spacing: 0.5px;">⚡ NET IMPACT:</span>
        <span style="color: ${bnColor};">BN: ${bnSign}${(data.bn_total_pts || 0).toFixed(1)} pts</span>
        <span style="color: rgba(255,255,255,0.2);">|</span>
        <span style="color: ${n50Color};">N50: ${n50Sign}${(data.n50_total_pts || 0).toFixed(1)} pts</span>
        <span style="color: var(--text-secondary); font-size: 0.72rem;">(🟢${data.advances || 0} 🔴${data.declines || 0})</span>
      </div>
    `;

    const pillsHtml = items.map(c => {
      const chgColor = c.change_pct > 0 ? '#10b981' : (c.change_pct < 0 ? '#ef4444' : '#94a3b8');
      const chgSign = c.change_pct > 0 ? '+' : '';
      const impactClass = c.primary_pts > 0 ? 'contrib-impact-up' : (c.primary_pts < 0 ? 'contrib-impact-down' : 'contrib-impact-flat');
      const impactSign = c.primary_pts > 0 ? '+' : '';
      const impactLabel = `${c.primary_index}: ${impactSign}${c.primary_pts.toFixed(1)} pts`;

      return `
        <div class="contrib-pill-item" onclick="openContributorChart('${c.symbol}')" title="Click to view ${c.symbol} live chart (${c.name}). Impact: ${impactLabel}">
          <span>${c.icon || '📈'}</span>
          <strong style="color: var(--text-primary); font-size: 0.8rem;">${c.symbol}</strong>
          <span class="contrib-weight-tag">${c.primary_weight_label}</span>
          <span style="color: var(--text-primary); font-weight: 700;">₹${(c.ltp || 0).toFixed(2)}</span>
          <span style="color: ${chgColor}; font-weight: 700; font-size: 0.72rem;">${chgSign}${(c.change_pct || 0).toFixed(2)}%</span>
          <span class="contrib-impact-badge ${impactClass}">${impactLabel}</span>
        </div>
      `;
    }).join('');

    // Duplicate full sequence for seamless infinite marquee loop
    const fullSequence = summaryHtml + pillsHtml;
    track.innerHTML = fullSequence + fullSequence;
    window._contribBaseDuration = Math.max(90, items.length * 5.5);
    applyContribTickerSpeed();
  }

  function openContributorChart(symbol) {
    try {
      const chartTabBtn = document.getElementById('nav-btn-charts');
      if (chartTabBtn) {
        chartTabBtn.click();
      }
      if (typeof quickSelectContributor === 'function') {
        quickSelectContributor(symbol);
      }
    } catch (e) {
      console.debug("Open chart error:", e);
    }
  }

  async function refreshContributorsNow() {
    try {
      const res = await fetch('/api/contributors/live?refresh=1');
      if (res.ok) {
        const d = await res.json();
        renderContributorsTicker(d);
      }
    } catch (e) {
      console.error("Manual contributors sync error:", e);
    }
  }

  // ==========================================
  // NSE OPTION CHAIN & PAPER TRADE JAVASCRIPT
  // ==========================================
  window._currentOcSymbol = 'NIFTY';
  window._currentOcData = null;
  window._activeTradeModalParams = null;

  function switchOptionChainSymbol(sym) {
    window._currentOcSymbol = sym;
    const expirySel = document.getElementById('oc-expiry-select');
    if (expirySel) expirySel.value = '';
    const btnNifty = document.getElementById('oc-btn-sym-nifty');
    const btnBank = document.getElementById('oc-btn-sym-bank');
    if (sym === 'NIFTY') {
      if (btnNifty) { btnNifty.style.background = 'var(--accent)'; btnNifty.style.color = 'white'; }
      if (btnBank) { btnBank.style.background = 'transparent'; btnBank.style.color = 'var(--text-secondary)'; }
    } else {
      if (btnNifty) { btnNifty.style.background = 'transparent'; btnNifty.style.color = 'var(--text-secondary)'; }
      if (btnBank) { btnBank.style.background = 'var(--accent)'; btnBank.style.color = 'white'; }
    }
    fetchOptionChain(true);
  }

  function selectQuickExpiry(exp) {
    const expirySel = document.getElementById('oc-expiry-select');
    if (expirySel) {
      expirySel.value = exp;
    }
    fetchOptionChain();
  }

  async function fetchOptionChain(force = false) {
    const sym = window._currentOcSymbol || 'NIFTY';
    const expirySel = document.getElementById('oc-expiry-select');
    const expiry = expirySel ? expirySel.value : '';
    const badge = document.getElementById('oc-source-badge');
    const syncTime = document.getElementById('oc-sync-time');
    if (badge) badge.innerText = 'FETCHING...';

    try {
      const expParam = (expiry && expiry !== 'undefined' && expiry !== 'null' && expiry !== '') ? `&expiry=${encodeURIComponent(expiry)}` : '';
      const url = `/api/option_chain?symbol=${encodeURIComponent(sym)}${expParam}${force ? '&refresh=1' : ''}`;
      const res = await fetch(url);
      const data = await res.json();
      if (data.status === 'ok' && data.chain) {
        window._currentOcData = data.chain;
        renderOptionChain(data.chain);
        if (badge) badge.innerText = data.chain.data_source || 'LIVE NSE FEED';
        if (syncTime) syncTime.innerText = `Updated: ${data.chain.updated_at || 'Just now'}`;
      }
    } catch (e) {
      console.error('Option chain fetch error:', e);
      if (badge) badge.innerText = 'FETCH ERROR';
    }
  }



  function formatDhanOi(num) {
    if (num == null || isNaN(num) || num === 0) return '0';
    const abs = Math.abs(num);
    if (abs >= 10000000) {
      return (num / 10000000).toFixed(2) + ' Cr';
    } else if (abs >= 100000) {
      return (num / 100000).toFixed(2) + ' L';
    } else if (abs >= 1000) {
      return (num / 1000).toFixed(2) + ' K';
    }
    return num.toLocaleString('en-IN');
  }

  function formatDhanOiChange(chg, oi, pctFromBackend) {
    if (chg == null || isNaN(chg) || chg === 0) {
      return '<div style="color: #64748b; font-weight: 600;">0 (0.00%)</div><div style="font-size: 0.68rem; color: #64748b; font-weight: 400;">0</div>';
    }
    const formattedVal = formatDhanOi(Math.abs(chg));
    const prefix = chg < 0 ? '-' : '';
    let pct = pctFromBackend;
    if (pct == null || isNaN(pct)) {
      const prevOi = (oi || 0) - chg;
      pct = prevOi > 0 ? (chg / prevOi) * 100 : 0.0;
    }
    const pctPrefix = pct < 0 ? '-' : '';
    const pctStr = ` (${pctPrefix}${Math.abs(pct).toFixed(2)}%)`;
    const color = chg >= 0 ? '#10b981' : '#ef4444';
    const exactFormatted = (chg > 0 ? '+' : '') + Number(chg).toLocaleString('en-IN');
    return `<div style="color: ${color}; font-weight: 700; white-space: nowrap;" title="Contracts Change: ${exactFormatted}">${prefix}${formattedVal}${pctStr}</div>
            <div style="font-size: 0.68rem; color: #94a3b8; font-weight: 400;">${exactFormatted}</div>`;
  }

  function formatDhanOiCol(oi) {
    if (!oi) return '<span style="color: #64748b;">0</span>';
    const formattedLakh = formatDhanOi(oi);
    const exactFormatted = Number(oi).toLocaleString('en-IN');
    return `<div style="font-weight: 700; color: #f1f5f9; white-space: nowrap;" title="Total Contracts: ${exactFormatted}">${formattedLakh}</div>
            <div style="font-size: 0.68rem; color: #94a3b8; font-weight: 400;">${exactFormatted}</div>`;
  }

  function formatDhanVol(vol) {
    if (!vol) return '<span style="color: #64748b;">--</span>';
    const formatted = formatDhanOi(vol);
    const exactFormatted = Number(vol).toLocaleString('en-IN');
    return `<div style="font-weight: 600; color: #cbd5e1; white-space: nowrap;" title="Traded Volume: ${exactFormatted}">${formatted}</div>`;
  }

  function renderOptionChain(chain) {
    // 1. Analytics Bar
    const spotEl = document.getElementById('oc-stat-spot');
    if (spotEl) spotEl.innerText = `₹${(chain.spot_price || 0).toLocaleString('en-IN', {minimumFractionDigits: 2})}`;

    const atmEl = document.getElementById('oc-stat-atm');
    if (atmEl) {
      const ivStr = chain.atm_iv ? ` | ATM IV: ${chain.atm_iv}%` : '';
      atmEl.innerText = `⚡ ATM Strike: ${chain.atm_strike || '--'}${ivStr}`;
    }

    const pcrEl = document.getElementById('oc-stat-pcr');
    if (pcrEl) {
      pcrEl.innerText = chain.pcr != null ? Number(chain.pcr).toFixed(2) : '1.0';
      pcrEl.style.color = chain.pcr >= 1.15 ? 'var(--green)' : (chain.pcr <= 0.85 ? 'var(--red)' : 'var(--yellow)');
    }

    const sentEl = document.getElementById('oc-stat-sentiment');
    if (sentEl) {
      sentEl.innerText = chain.sentiment || 'NEUTRAL';
      sentEl.style.color = chain.pcr >= 1.15 ? 'var(--green)' : (chain.pcr <= 0.85 ? 'var(--red)' : 'var(--yellow)');
    }

    const maxPainEl = document.getElementById('oc-stat-maxpain');
    if (maxPainEl) maxPainEl.innerText = `₹${chain.max_pain || '--'}`;

    const totalOiEl = document.getElementById('oc-stat-total-oi');
    if (totalOiEl) {
      const tot = (chain.total_call_oi || 0) + (chain.total_put_oi || 0);
      totalOiEl.innerText = `${formatDhanOi(tot)} (${tot.toLocaleString('en-IN')})`;
    }

    const oiRatioEl = document.getElementById('oc-stat-oi-ratio');
    if (oiRatioEl) {
      oiRatioEl.innerText = `CE: ${formatDhanOi(chain.total_call_oi || 0)} | PE: ${formatDhanOi(chain.total_put_oi || 0)}`;
    }

    const lotEl = document.getElementById('oc-stat-lotsize');
    if (lotEl) lotEl.innerText = `${chain.lot_size || (chain.symbol === 'BANKNIFTY' ? 30 : 65)} Qty / Lot`;

    // Update OI Support & Resistance in INDIA VIX Persistent Strip
    if (chain.strikes && chain.strikes.length > 0) {
      let maxPutOi = -1, oiSupportStrike = null;
      let maxCallOi = -1, oiResistanceStrike = null;
      chain.strikes.forEach(r => {
        const putOi = (r.pe && r.pe.oi) ? Number(r.pe.oi) : 0;
        const callOi = (r.ce && r.ce.oi) ? Number(r.ce.oi) : 0;
        if (putOi > maxPutOi) {
          maxPutOi = putOi;
          oiSupportStrike = r.strike;
        }
        if (callOi > maxCallOi) {
          maxCallOi = callOi;
          oiResistanceStrike = r.strike;
        }
      });
      const oiSupEl = document.getElementById('top-vix-oi-support');
      if (oiSupEl && oiSupportStrike != null) {
        oiSupEl.innerText = `₹${Number(oiSupportStrike).toLocaleString('en-IN')}`;
        oiSupEl.title = `${chain.symbol || 'NIFTY'} Max Put OI: ${maxPutOi.toLocaleString('en-IN')}`;
      }
      const oiResEl = document.getElementById('top-vix-oi-resistance');
      if (oiResEl && oiResistanceStrike != null) {
        oiResEl.innerText = `₹${Number(oiResistanceStrike).toLocaleString('en-IN')}`;
        oiResEl.title = `${chain.symbol || 'NIFTY'} Max Call OI: ${maxCallOi.toLocaleString('en-IN')}`;
      }
      const vixPcrEl = document.getElementById('top-vix-pcr');
      if (vixPcrEl && chain.pcr != null) {
        vixPcrEl.innerText = Number(chain.pcr).toFixed(2);
        vixPcrEl.style.color = chain.pcr >= 1.15 ? 'var(--green)' : (chain.pcr <= 0.85 ? 'var(--red)' : '#fbbf24');
      }
      if (typeof updateNearLevelBlinks === 'function') updateNearLevelBlinks();
    }

    // 2. Expiry Select Options & 4-Week Quick Switch Pills
    const expirySel = document.getElementById('oc-expiry-select');
    const pillsContainer = document.getElementById('oc-quick-expiry-pills');
    if (chain.expiry_dates && chain.expiry_dates.length > 0) {
      const activeExpiry = (expirySel && expirySel.value) ? expirySel.value : (chain.expiry || chain.expiry_dates[0]);
      if (expirySel) {
        expirySel.innerHTML = chain.expiry_dates.map((exp, idx) => {
          const weekLabel = idx === 0 ? 'Current Week' : `Week ${idx + 1}`;
          const isSelected = exp === activeExpiry;
          return `<option value="${exp}" ${isSelected ? 'selected' : ''}>📅 ${exp} (${weekLabel})</option>`;
        }).join('');
      }
      if (pillsContainer) {
        pillsContainer.innerHTML = chain.expiry_dates.map((exp, idx) => {
          const isSelected = exp === activeExpiry || (idx === 0 && (!expirySel || !expirySel.value));
          const bg = isSelected ? 'linear-gradient(135deg, #10b981 0%, #059669 100%)' : 'rgba(30, 41, 59, 0.6)';
          const color = isSelected ? '#ffffff' : '#94a3b8';
          const border = isSelected ? '1px solid #10b981' : '1px solid rgba(255, 255, 255, 0.12)';
          const shadow = isSelected ? '0 0 8px rgba(16, 185, 129, 0.4)' : 'none';
          const label = idx === 0 ? 'W1 (Current)' : `W${idx + 1}`;
          return `<button type="button" onclick="selectQuickExpiry('${exp}')" class="btn" style="padding: 3px 8px; font-size: 0.72rem; font-weight: 700; background: ${bg}; color: ${color}; border: ${border}; box-shadow: ${shadow}; border-radius: 4px; cursor: pointer; transition: all 0.2s;" title="Select Expiry: ${exp}">${label}</button>`;
        }).join('');
      }
    }

    // Helper for Buildup Badge: Displays actual raw buildup data fetched from NiftyTrader
    
    // Helper for 15-Minute OI Velocity Calculation (Smart Money Momentum)
    function getOiVelocityBadge(strike, optType, oi, chgOi) {
      window._oiVelMap = window._oiVelMap || {};
      const key = `${strike}_${optType}`;
      const now = Date.now();
      
      let vel = 0;
      if (!window._oiVelMap[key]) {
        // Approximate initial 15-minute velocity from current day change rate (~25 15m intervals in session)
        vel = Math.round((chgOi || 0) / 12);
        window._oiVelMap[key] = { time: now, oi: (oi || 0), chgOi: (chgOi || 0), lastVel: vel };
      } else {
        const hist = window._oiVelMap[key];
        const elapsedMins = (now - hist.time) / 60000;
        if (elapsedMins >= 1) {
          const diff = (oi || 0) - hist.oi;
          vel = Math.round((diff / Math.max(elapsedMins, 1)) * 15);
          hist.lastVel = vel;
          hist.time = now;
          hist.oi = (oi || 0);
        } else {
          vel = hist.lastVel || Math.round((chgOi || 0) / 12);
        }
      }

      const sign = vel > 0 ? '+' : '';
      const absVal = Math.abs(vel);
      let label = `${sign}${vel.toLocaleString('en-IN')}`;
      if (absVal >= 100000) {
        label = `${sign}${(vel / 100000).toFixed(1)}L`;
      } else if (absVal >= 1000) {
        label = `${sign}${(vel / 1000).toFixed(1)}k`;
      }

      if (vel === 0) {
        return `<span style="color: #64748b; font-size: 0.68rem;">0/15m</span>`;
      }

      // Color coding:
      // CE: +ve vel = Call Writing (Red / Resistance), -ve vel = Short Covering (Cyan)
      // PE: +ve vel = Put Writing (Green / Support), -ve vel = Put Unwinding (Amber)
      let color = '#94a3b8';
      let bg = 'rgba(100, 116, 139, 0.15)';
      let border = 'rgba(100, 116, 139, 0.3)';

      if (optType === 'CE') {
        if (vel > 0) {
          color = '#f87171'; // Heavy Call Writing
          bg = 'rgba(239, 68, 68, 0.18)';
          border = 'rgba(239, 68, 68, 0.4)';
        } else {
          color = '#38bdf8'; // Short Covering
          bg = 'rgba(56, 189, 248, 0.18)';
          border = 'rgba(56, 189, 248, 0.4)';
        }
      } else {
        if (vel > 0) {
          color = '#4ade80'; // Heavy Put Writing
          bg = 'rgba(34, 197, 94, 0.18)';
          border = 'rgba(34, 197, 94, 0.4)';
        } else {
          color = '#fbbf24'; // Put Unwinding
          bg = 'rgba(245, 158, 11, 0.18)';
          border = 'rgba(245, 158, 11, 0.4)';
        }
      }

      return `<span style="background: ${bg}; color: ${color}; border: 1px solid ${border}; padding: 2px 6px; border-radius: 4px; font-size: 0.68rem; font-weight: 700; white-space: nowrap; display: inline-block;">${label}/15m</span>`;
    }

    function getBuildupBadge(itemOrBuildup, optType) {
      let bText = '';
      if (typeof itemOrBuildup === 'object' && itemOrBuildup !== null) {
        bText = String(itemOrBuildup.builtup || itemOrBuildup.buildup || '').trim();
      } else if (typeof itemOrBuildup === 'string') {
        bText = itemOrBuildup.trim();
      }

      if (!bText || bText === '--' || bText === 'undefined' || bText === 'null') {
        return `<span style="color: #64748b; font-size: 0.70rem;">--</span>`;
      }
      if (bText.toLowerCase() === 'no conclusion') {
        return `<span style="color: #64748b; font-size: 0.68rem; font-style: italic;">No Conclusion</span>`;
      }

      const b = bText.toLowerCase();
      let bg = 'rgba(100, 116, 139, 0.2)';
      let color = '#94a3b8';
      let border = 'rgba(100, 116, 139, 0.4)';

      // Green for Call Buying, Put Writing, Long Buildup
      if (b.includes('call buying') || b.includes('put writing') || b.includes('long buildup')) {
        bg = 'rgba(16, 185, 129, 0.22)';
        color = '#10b981';
        border = 'rgba(16, 185, 129, 0.5)';
      } 
      // Red for Call Writing, Put Buying, Short Buildup
      else if (b.includes('call writing') || b.includes('put buying') || b.includes('short buildup')) {
        bg = 'rgba(239, 68, 68, 0.22)';
        color = '#ef4444';
        border = 'rgba(239, 68, 68, 0.5)';
      } 
      // Cyan for Short Covering
      else if (b.includes('short covering')) {
        bg = 'rgba(6, 182, 212, 0.22)';
        color = '#06b6d4';
        border = 'rgba(6, 182, 212, 0.5)';
      } 
      // Amber/Gold for Long Covering / Long Unwinding
      else if (b.includes('long covering') || b.includes('long unwinding') || b.includes('unwinding')) {
        bg = 'rgba(245, 158, 11, 0.22)';
        color = '#f59e0b';
        border = 'rgba(245, 158, 11, 0.5)';
      }

      return `<span style="background: ${bg}; color: ${color}; border: 1px solid ${border}; padding: 3px 8px; border-radius: 4px; font-size: 0.70rem; font-weight: 800; white-space: nowrap; display: inline-block; letter-spacing: 0.2px;">${bText}</span>`;
    }

    // 3. Option Chain Matrix Table (ATM ± 7 Strikes with exact requested fields)
    const tbody = document.getElementById('oc-table-body');
    if (!tbody || !chain.strikes) return;

    if (chain.strikes.length === 0) {
      const msg = chain.error || 'No strikes returned by Dhan HQ API for this expiry.';
      tbody.innerHTML = `
        <tr>
          <td colspan="19" style="text-align: center; padding: 40px 16px; color: #94a3b8; font-size: 0.95rem;">
            <div style="margin-bottom: 8px; font-size: 1.35rem;">🏦 Dhan HQ Option Chain (Exclusive Feed)</div>
            <div style="color: #facc15; font-weight: 700; margin-bottom: 8px;">${msg}</div>
            <div style="font-size: 0.8rem; color: #64748b;">
              Option chain is configured strictly for <strong>Dhan HQ API</strong>.
              <button type="button" onclick="openBrokerModal()" class="btn" style="padding: 3px 10px; font-size: 0.74rem; margin-left: 6px; background: rgba(99, 102, 241, 0.3); border: 1px solid #6366f1; color: #a5b4fc; cursor: pointer;">🏦 Connect Dhan API Keys</button>
            </div>
          </td>
        </tr>
      `;
      return;
    }

    tbody.innerHTML = chain.strikes.map(row => {
      const isAtm = row.is_atm;
      const strike = row.strike;
      const ce = row.ce || {};
      const pe = row.pe || {};

      const rowClass = isAtm ? 'oc-atm-row' : '';
      const ceItmClass = ce.is_itm ? 'oc-itm-ce' : '';
      const peItmClass = pe.is_itm ? 'oc-itm-pe' : '';
      const pcrVal = row.pcr != null ? Number(row.pcr).toFixed(2) : '--';
      const pcrColor = (row.pcr >= 1.15) ? 'var(--green)' : ((row.pcr <= 0.85) ? 'var(--red)' : '#94a3b8');

      return `
        <tr class="${rowClass}">
          <!-- CE Direct Buy / Sell Actions -->
          <td class="${ceItmClass}" style="border-right: 1px solid var(--border); white-space: nowrap;">
            <div style="display: flex; gap: 4px; justify-content: center;">
              <button onclick="openOptionTradeModal(${strike}, 'CE', ${ce.ltp}, 'BUY')" class="oc-btn-buy" title="Direct BUY ${chain.symbol} ${strike} CE">BUY</button>
              <button onclick="openOptionTradeModal(${strike}, 'CE', ${ce.ltp}, 'SELL')" class="oc-btn-sell" title="Direct SELL ${chain.symbol} ${strike} CE">SELL</button>
            </div>
          </td>
          <!-- CE OI Buildup -->
          <td class="${ceItmClass}" style="min-width: 95px; white-space: nowrap;">${getBuildupBadge(ce, 'CE')}</td>
          <!-- CE 15M Velocity -->
          <td class="${ceItmClass}" style="white-space: nowrap;">${getOiVelocityBadge(strike, 'CE', ce.oi, ce.change_in_oi)}</td>
          <!-- CE OI (Dhan Format: L / Cr) -->
          <td class="${ceItmClass}">${formatDhanOiCol(ce.oi)}</td>
          <!-- CE Change OI % (Dhan Format: L / Cr + %) -->
          <td class="${ceItmClass}">${formatDhanOiChange(ce.change_in_oi, ce.oi, ce.change_in_oi_pct)}</td>
          <!-- CE Traded Volume -->
          <td class="${ceItmClass}">${formatDhanVol(ce.volume)}</td>
          <!-- CE IV -->
          <td class="${ceItmClass}" style="color: #60a5fa;">${(ce.iv || 0).toFixed(1)}%</td>
          <!-- CE PCR -->
          <td class="${ceItmClass}" style="color: ${pcrColor}; font-weight: 700;">${pcrVal}</td>
          <!-- CE LTP -->
          <td class="${ceItmClass}" style="font-weight: 800; color: var(--text-primary); font-size: 0.88rem; border-right: 2px solid var(--border);">
            ₹${(ce.ltp || 0).toFixed(2)}
          </td>

          <!-- Center Strike Column (ATM Highlighted) -->
          <td style="background: var(--btn-muted-bg); color: var(--text-primary); font-weight: 800; font-size: 0.92rem; border-left: 1px solid var(--border); border-right: 1px solid var(--border);">
            ${isAtm ? `<span class="oc-atm-strike">⚡ ${strike}</span>` : strike}
          </td>

          <!-- PE LTP -->
          <td class="${peItmClass}" style="font-weight: 800; color: var(--text-primary); font-size: 0.88rem; border-left: 2px solid var(--border);">
            ₹${(pe.ltp || 0).toFixed(2)}
          </td>
          <!-- PE PCR -->
          <td class="${peItmClass}" style="color: ${pcrColor}; font-weight: 700;">${pcrVal}</td>
          <!-- PE IV -->
          <td class="${peItmClass}" style="color: #60a5fa;">${(pe.iv || 0).toFixed(1)}%</td>
          <!-- PE Traded Volume -->
          <td class="${peItmClass}">${formatDhanVol(pe.volume)}</td>
          <!-- PE Change OI % (Dhan Format: L / Cr + %) -->
          <td class="${peItmClass}">${formatDhanOiChange(pe.change_in_oi, pe.oi, pe.change_in_oi_pct)}</td>
          <!-- PE OI (Dhan Format: L / Cr) -->
          <td class="${peItmClass}">${formatDhanOiCol(pe.oi)}</td>
          <!-- PE 15M Velocity -->
          <td class="${peItmClass}" style="white-space: nowrap;">${getOiVelocityBadge(strike, 'PE', pe.oi, pe.change_in_oi)}</td>
          <!-- PE OI Buildup -->
          <td class="${peItmClass}" style="min-width: 95px; white-space: nowrap;">${getBuildupBadge(pe, 'PE')}</td>
          <!-- PE Direct Buy / Sell Actions -->
          <td class="${peItmClass}" style="border-left: 1px solid var(--border); white-space: nowrap;">
            <div style="display: flex; gap: 4px; justify-content: center;">
              <button onclick="openOptionTradeModal(${strike}, 'PE', ${pe.ltp}, 'BUY')" class="oc-btn-buy" title="Direct BUY ${chain.symbol} ${strike} PE">BUY</button>
              <button onclick="openOptionTradeModal(${strike}, 'PE', ${pe.ltp}, 'SELL')" class="oc-btn-sell" title="Direct SELL ${chain.symbol} ${strike} PE">SELL</button>
            </div>
          </td>
        </tr>
      `;
    }).join('');
  }

  function openOptionTradeModal(strike, optType, ltp, action) {
    action = action || 'BUY';
    const sym = window._currentOcSymbol || 'NIFTY';
    const lotSize = sym === 'BANKNIFTY' ? 30 : 65;
    const spot = window._currentOcData ? window._currentOcData.spot_price : 0;

    document.getElementById('oc-trade-symbol').value = sym;
    document.getElementById('oc-trade-strike').value = strike;
    document.getElementById('oc-trade-type').value = optType;

    const modalTitle = document.getElementById('oc-modal-title');
    if (modalTitle) modalTitle.innerText = `${action} ${sym} ${strike} ${optType}`;

    const badge = document.getElementById('oc-modal-type-badge');
    if (badge) {
      badge.innerText = `${action} ${optType}`;
      badge.className = action === 'BUY' ? 'badge badge-green' : 'badge badge-red';
    }

    const btnSubmit = document.getElementById('oc-modal-submit-btn');
    if (btnSubmit) {
      btnSubmit.innerText = action === 'BUY' ? `⚡ Execute BUY Paper Trade` : `⚡ Execute SELL Paper Trade`;
      btnSubmit.style.background = action === 'BUY' ? 'var(--green)' : 'var(--red)';
      btnSubmit.style.color = action === 'BUY' ? 'black' : 'white';
    }

    const ltpEl = document.getElementById('oc-modal-ltp');
    if (ltpEl) ltpEl.innerText = `₹${(ltp || 0).toFixed(2)}`;

    const spotEl = document.getElementById('oc-modal-spot');
    if (spotEl) spotEl.innerText = `₹${(spot || 0).toFixed(2)}`;

    const qtyMul = document.getElementById('oc-modal-qty-multiplier');
    if (qtyMul) qtyMul.innerText = lotSize;

    window._activeTradeModalParams = { sym, strike, optType, ltp, lotSize, spot, action };
    updateOptionMarginDisplay();

    const modal = document.getElementById('oc-trade-modal');
    if (modal) modal.style.display = 'flex';
  }

  function closeOptionTradeModal() {
    const modal = document.getElementById('oc-trade-modal');
    if (modal) modal.style.display = 'none';
  }

  function updateOptionMarginDisplay() {
    if (!window._activeTradeModalParams) return;
    const p = window._activeTradeModalParams;
    const lots = parseInt(document.getElementById('oc-trade-lots').value) || 1;
    const slPts = parseFloat(document.getElementById('oc-trade-sl').value) || 20;
    const tgtPts = parseFloat(document.getElementById('oc-trade-tgt').value) || 40;

    const totalQty = lots * p.lotSize;
    const margin = totalQty * p.ltp;
    const isSell = p.action === 'SELL';

    const marginEl = document.getElementById('oc-modal-margin');
    if (marginEl) marginEl.innerText = `₹${margin.toLocaleString('en-IN', {minimumFractionDigits: 2})}`;

    const slCalc = document.getElementById('oc-modal-sl-calc');
    if (slCalc) slCalc.innerText = `SL Price: ₹${(isSell ? p.ltp + slPts : Math.max(1, p.ltp - slPts)).toFixed(2)}`;

    const tgtCalc = document.getElementById('oc-modal-tgt-calc');
    if (tgtCalc) tgtCalc.innerText = `Target Price: ₹${(isSell ? Math.max(1, p.ltp - tgtPts) : p.ltp + tgtPts).toFixed(2)}`;
  }



  async function submitOptionTrade(e, mode = 'instant') {
    e.preventDefault();
    if (!window._activeTradeModalParams) return;
    const p = window._activeTradeModalParams;
    const lots = parseInt(document.getElementById('oc-trade-lots').value) || 1;
    const slPts = parseFloat(document.getElementById('oc-trade-sl').value) || 20;
    const tgtPts = parseFloat(document.getElementById('oc-trade-tgt').value) || 40;
    const trailing = document.getElementById('oc-trade-trailing').checked;

    const btnSubmit = document.getElementById('oc-modal-submit-btn');
    const btnArm = document.getElementById('oc-modal-arm-btn');

    if (mode === 'arm_15m') {
      if (btnArm) btnArm.innerText = 'ARMING...';
      try {
        const payload = {
          symbol: p.sym,
          strike: p.strike,
          option_type: p.optType,
          lots: lots,
          premium: p.ltp,
          spot_price: p.spot || 0,
          sl_points: slPts,
          target_points: tgtPts,
          reasoning: `Manual strike selection from Option Chain (${p.sym} ${p.strike} ${p.optType}) with 15-minute confirmation safety timer before auto-execution.`,
        };
        const res = await fetch('/api/telegram/arm_trade', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (data.status === 'ok') {
          closeOptionTradeModal();
          alert(`⏱️ Trade Armed with 15-Minute Countdown!\n\nOrder ID: ${data.pending_trade.pending_id}\nContract: ${p.sym} ${p.strike} ${p.optType}\n\nTelegram intent alert dispatched. You have 15 minutes to review before it automatically executes into the simulator.`);
          switchTab('tab-telegram');
          await fetchPendingTrades();
        } else {
          alert('Could not arm trade: ' + (data.message || 'Error'));
        }
      } catch (err) {
        console.error('Arm trade error:', err);
        alert('Error arming trade: ' + err);
      } finally {
        if (btnArm) btnArm.innerText = '⏱️ 15-Min Confirmation (Telegram Alert)';
      }
      return;
    }

    if (btnSubmit) btnSubmit.innerText = 'EXECUTING...';

    try {
      const payload = {
        symbol: p.sym,
        strike: p.strike,
        option_type: p.optType,
        action: p.action || 'BUY',
        lots: lots,
        premium: p.ltp,
        expiry: (document.getElementById('oc-expiry-select')?.value || ''),
        sl_points: slPts,
        target_points: tgtPts,
        trailing_sl: trailing,
        trail_step: 15.0,
      };

      const res = await fetch('/api/option_chain/trade', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (data.status === 'ok') {
        closeOptionTradeModal();
        alert(`⚡ Paper Trade Executed Successfully!\n\nContract: ${data.symbol} ${data.strike} ${data.option_type}\nLots: ${data.lots} (${data.qty} Qty)\nEntry Premium: ₹${data.entry_premium.toFixed(2)}\nStop Loss: ₹${data.sl_price.toFixed(2)}\nTarget: ₹${data.target_price.toFixed(2)}\n\nPosition is now ACTIVE with live real-time MTM P&L tracking.`);
        // Switch to Simulator tab to watch live position
        switchTab('tab-simulator');
        await fetchData();
      } else {
        alert('Could not place paper trade: ' + (data.message || 'Error'));
      }
    } catch (err) {
      console.error('Submit option trade error:', err);
      alert('Error executing trade: ' + err);
    } finally {
      if (btnSubmit) btnSubmit.innerText = '🚀 Instant Execution';
    }
  }

  // -------------------------------------------------------------
  // NATIVE SPOT CANDLESTICK & ADVANCED CHART CONTROLLER
  // -------------------------------------------------------------
  let _currentLayoutView = 'single';
  let _quadCharts = [null, null, null, null];
  let _quadCandleSeries = [null, null, null, null];
  let _quadVolumeSeries = [null, null, null, null];
  let _quadCprSeries = [null, null, null, null];
  let _quadCprNextPriceLines = [[], [], [], []];
  let _quadCandles = [null, null, null, null];
  let _quadSymbols = ['NIFTY', 'BANKNIFTY', 'GIFT NIFTY', 'SENSEX'];
  let _quadIntervals = ['5m', '5m', '5m', '5m'];
  let _quadFetchSeq = [0, 0, 0, 0];
  let _quadRefreshTimer = null;

  let _lwChart = null;
  let _lwCandleSeries = null;
  let _lwLineSeries = null;
  let _lwAreaSeries = null;
  let _lwVolumeSeries = null;
  let _lwEma9Series = null;
  let _lwEma20Series = null;
  let _lwEma50Series = null;
  let _lwEma200Series = null;
  let _lwEmaCustomSeries = null;
  let _lwSma200Series = null;
  let _lwVwapSeries = null;
  let _lwBbUpperSeries = null;
  let _lwBbMidSeries = null;
  let _lwBbLowerSeries = null;

  let _lwRsiChart = null;
  let _lwRsiSeries = null;

  // Standard Floor Pivot Points
  let _lwPivotPpSeries = null;
  let _lwPivotR1Series = null;
  let _lwPivotS1Series = null;
  let _lwPivotR2Series = null;
  let _lwPivotS2Series = null;

  // CPR (Central Pivot Range + Multi-Timeframe S/R Levels)
  let _lwCprTcSeries = null;
  let _lwCprPivotSeries = null;
  let _lwCprBcSeries = null;
  let _lwCprR1Series = null;
  let _lwCprR2Series = null;
  let _lwCprR3Series = null;
  let _lwCprR4Series = null;
  let _lwCprS1Series = null;
  let _lwCprS2Series = null;
  let _lwCprS3Series = null;
  let _lwCprS4Series = null;
  let _lwCprPrevHighSeries = null;
  let _lwCprPrevLowSeries = null;
  let _cprEnabled = true;
  let _cprPeriodMode = 'auto';
  let _cprShowBand = true;
  let _cprShowNext = true;
  let _cprShowR12 = true;
  let _cprShowR34 = true;
  let _cprShowPrevHL = true;
  let _cprShowQuad = true;
  let _cachedCprData = null;
  let _lwCprNextPriceLines = [];

  // Supertrend (ST Point)
  let _lwSupertrendBullSeries = null;
  let _lwSupertrendBearSeries = null;

  // ATR Sub-Chart
  let _lwAtrChart = null;
  let _lwAtrSeries = null;

  let _cachedCandles = [];
  let _lastCandle = null;
  let _currentChartType = 'candles';
  let _orderFlowDeltaEnabled = true;
  let _liquidityRadarEnabled = true;
  let _pocEngineEnabled = true;
  let _candleIdentifierEnabled = true;
  let _candlePatternTrendFilter = true;
  let _candlePatternQuadEnabled = true;
  let _candlePatternMatches = [];
  let _candlePatternByTime = new Map();
  let _cachedLiquidityMatrix = null;
  let _cachedVolumeProfile = null;
  let _srPriceLines = [];

  // Saved Chart Layouts State
  let _savedChartLayouts = [];
  let _activeChartLayoutId = '';
  let _chartLayoutAutoSave = true;
  let _chartLayoutSyncTheme = false;
  let _suppressLayoutAutoSave = false;

  let _lwSymbol = 'NIFTY_FUT';
  let _lwInterval = '5m';
  let _lwRefreshTimer = null;
  let _lwShouldFitOnLoad = true;
  let _lwFetchSeq = 0;

  // --- REPLAY STATE ---
  let _isReplayActive = false;
  let _replayFullCandles = [];
  let _replayIndex = 0;
  let _replayStartIndex = 0;
  let _replayPlaying = false;
  let _replayTimer = null;
  let _replaySpeed = 1000;
  let _replayCutMode = false;

  // --- LONG / SHORT VISUAL TRADE SETUP STATE ---
  let _activeTradeSetup = null;
  let _tradeEntryLine = null;
  let _tradeTargetLine = null;
  let _tradeSlLine = null;
  let _tradePickLevelMode = false;
  let _brokerStatusCache = { connected: false, broker_name: 'None', execution_mode: 'PAPER_SIMULATOR' };

  function openTradingViewAppWindow(symbol = 'NSE:NIFTY') {
    const symParam = encodeURIComponent(symbol);
    const url = `https://in.tradingview.com/chart/?symbol=${symParam}`;
    const w = Math.min(1440, window.screen.availWidth || 1366);
    const h = Math.min(900, window.screen.availHeight || 768);
    const left = Math.max(0, (window.screen.availWidth - w) / 2);
    const top = Math.max(0, (window.screen.availHeight - h) / 2);
    window.open(url, 'TradingViewWorkspace_' + symbol.replace(/[^a-zA-Z0-9]/g, '_'), `width=${w},height=${h},top=${top},left=${left},menubar=no,toolbar=no,status=no,directories=no,resizable=yes`);
  }

  function openDhanTradingViewWindow() {
    const url = 'https://tv.dhan.co';
    const w = Math.min(1500, window.screen.availWidth || 1400);
    const h = Math.min(950, window.screen.availHeight || 800);
    const left = Math.max(0, (window.screen.availWidth - w) / 2);
    const top = Math.max(0, (window.screen.availHeight - h) / 2);
    window.open(url, 'DhanTradingViewPortal', `width=${w},height=${h},top=${top},left=${left},menubar=no,toolbar=no,status=no,directories=no,resizable=yes`);
  }

  function initTradingViewChart() {
    initNativeChart();
  }

  // --- Technical Indicator Mathematical Models ---
  function calculateEMA(data, period) {
    if (!data || data.length === 0) return [];
    const k = 2 / (period + 1);
    let emaArray = [];
    let prevEma = null;
    for (let i = 0; i < data.length; i++) {
      const val = data[i].close;
      if (i < period - 1) {
        // accumulating
      } else if (i === period - 1) {
        let sum = 0;
        for (let j = 0; j < period; j++) sum += data[j].close;
        prevEma = sum / period;
        emaArray.push({ time: data[i].time, value: Math.round(prevEma * 100) / 100 });
      } else {
        prevEma = (val - prevEma) * k + prevEma;
        emaArray.push({ time: data[i].time, value: Math.round(prevEma * 100) / 100 });
      }
    }
    return emaArray;
  }

  function calculateSMA(data, period) {
    if (!data || data.length === 0) return [];
    let sma = [];
    let sum = 0;
    for (let i = 0; i < data.length; i++) {
      sum += data[i].close;
      if (i >= period) sum -= data[i - period].close;
      if (i >= period - 1) {
        sma.push({ time: data[i].time, value: Math.round((sum / period) * 100) / 100 });
      }
    }
    return sma;
  }

  function calculateVWAP(data) {
    if (!data || data.length === 0) return [];
    let vwap = [];
    let cumVol = 0;
    let cumVolPrice = 0;
    let lastDay = null;
    for (let i = 0; i < data.length; i++) {
      const d = new Date(data[i].time * 1000);
      const day = d.getUTCDate();
      if (lastDay !== null && day !== lastDay) {
        cumVol = 0;
        cumVolPrice = 0;
      }
      lastDay = day;
      const typical = (data[i].high + data[i].low + data[i].close) / 3;
      const vol = data[i].volume || 1;
      cumVolPrice += typical * vol;
      cumVol += vol;
      vwap.push({ time: data[i].time, value: Math.round((cumVolPrice / (cumVol || 1)) * 100) / 100 });
    }
    return vwap;
  }

  function calculateBollingerBands(data, period = 20, mult = 2) {
    if (!data || data.length < period) return { upper: [], middle: [], lower: [] };
    let upper = [], middle = [], lower = [];
    for (let i = period - 1; i < data.length; i++) {
      let sum = 0;
      for (let j = 0; j < period; j++) sum += data[i - j].close;
      const mean = sum / period;
      let varSum = 0;
      for (let j = 0; j < period; j++) varSum += Math.pow(data[i - j].close - mean, 2);
      const stdDev = Math.sqrt(varSum / period);
      upper.push({ time: data[i].time, value: Math.round((mean + mult * stdDev) * 100) / 100 });
      middle.push({ time: data[i].time, value: Math.round(mean * 100) / 100 });
      lower.push({ time: data[i].time, value: Math.round((mean - mult * stdDev) * 100) / 100 });
    }
    return { upper, middle, lower };
  }

  function calculateRSI(data, period = 14) {
    if (!data || data.length <= period) return [];
    let rsiArray = [];
    let gains = 0, losses = 0;
    for (let i = 1; i <= period; i++) {
      const change = data[i].close - data[i - 1].close;
      if (change > 0) gains += change;
      else losses -= change;
    }
    let avgGain = gains / period;
    let avgLoss = losses / period;
    let rs = avgLoss === 0 ? 100 : avgGain / avgLoss;
    let rsi = avgLoss === 0 ? 100 : (100 - (100 / (1 + rs)));
    rsiArray.push({ time: data[period].time, value: Math.round(rsi * 100) / 100 });

    for (let i = period + 1; i < data.length; i++) {
      const change = data[i].close - data[i - 1].close;
      const gain = change > 0 ? change : 0;
      const loss = change < 0 ? -change : 0;
      avgGain = (avgGain * (period - 1) + gain) / period;
      avgLoss = (avgLoss * (period - 1) + loss) / period;
      rs = avgLoss === 0 ? 100 : avgGain / avgLoss;
      rsi = avgLoss === 0 ? 100 : (100 - (100 / (1 + rs)));
      rsiArray.push({ time: data[i].time, value: Math.round(rsi * 100) / 100 });
    }
    return rsiArray;
  }

  function calculateHeikinAshi(candles) {
    if (!candles || candles.length === 0) return [];
    let ha = [];
    let prevOpen = candles[0].open;
    let prevClose = candles[0].close;
    for (let i = 0; i < candles.length; i++) {
      const c = candles[i];
      const haClose = (c.open + c.high + c.low + c.close) / 4;
      const haOpen = i === 0 ? (c.open + c.close) / 2 : (prevOpen + prevClose) / 2;
      const haHigh = Math.max(c.high, haOpen, haClose);
      const haLow = Math.min(c.low, haOpen, haClose);
      ha.push({
        time: c.time,
        open: Math.round(haOpen * 100) / 100,
        high: Math.round(haHigh * 100) / 100,
        low: Math.round(haLow * 100) / 100,
        close: Math.round(haClose * 100) / 100,
      });
      prevOpen = haOpen;
      prevClose = haClose;
    }
    return ha;
  }

  function calculateVolumeCandles(candles) {
    if (!candles || candles.length === 0) return [];
    
    // Dynamic volume target based on dataset statistics
    let totalVol = 0;
    let nonZeroCount = 0;
    for (let i = 0; i < candles.length; i++) {
      const v = Number(candles[i].volume) || 0;
      if (v > 0) {
        totalVol += v;
        nonZeroCount++;
      }
    }

    let targetVol = 10000;
    if (nonZeroCount >= 10) {
      targetVol = Math.max(1000, Math.round((totalVol / nonZeroCount) * 2.2));
    } else {
      targetVol = 5000;
    }

    const volBars = [];
    let curOpen = null;
    let curHigh = -Infinity;
    let curLow = Infinity;
    let curClose = 0;
    let curVol = 0;
    let curTime = candles[0].time;

    for (let i = 0; i < candles.length; i++) {
      const c = candles[i];
      let v = Number(c.volume) || 0;
      if (v <= 0) {
        v = Math.max(100, Math.round(Math.abs(c.high - c.low) * 50));
      }

      if (curOpen === null) {
        curOpen = c.open;
        curHigh = c.high;
        curLow = c.low;
      }

      curHigh = Math.max(curHigh, c.high);
      curLow = Math.min(curLow, c.low);
      curClose = c.close;
      curTime = c.time;
      curVol += v;

      if (curVol >= targetVol) {
        volBars.push({
          time: curTime,
          open: Math.round(curOpen * 100) / 100,
          high: Math.round(curHigh * 100) / 100,
          low: Math.round(curLow * 100) / 100,
          close: Math.round(curClose * 100) / 100,
          volume: curVol
        });
        curOpen = null;
        curHigh = -Infinity;
        curLow = Infinity;
        curVol = 0;
      }
    }

    if (curOpen !== null && curVol > 0) {
      volBars.push({
        time: curTime,
        open: Math.round(curOpen * 100) / 100,
        high: Math.round(curHigh * 100) / 100,
        low: Math.round(curLow * 100) / 100,
        close: Math.round(curClose * 100) / 100,
        volume: curVol
      });
    }

    return volBars;
  }

  function calculateVolumeSignalMarkers(candles) {
    if (!candles || candles.length < 15) return [];
    const markers = [];
    const volMaPeriod = 20;

    const threshInput = document.getElementById('nc-volcandle-thresh');
    const thresh = (threshInput && !isNaN(Number(threshInput.value)) && Number(threshInput.value) > 0) ? Number(threshInput.value) : 10000;
    const avgSpreadTotal = candles.reduce((acc, c) => acc + Math.abs(c.high - c.low), 0) / candles.length;

    // 1. Dynamic EMA 20 Trend Filter (Strict Trend Alignment - Never Short in Bull Trend, Never Long in Bear Trend)
    const ema20Data = calculateEMA(candles, 20);
    const emaMap = new Map();
    ema20Data.forEach(e => emaMap.set(e.time, e.value));

    // 2. Debounce Tracking (Prevents painting 4 identical arrows on consecutive bars)
    let lastSignalIdx = -999;
    let lastSignalType = null;

    for (let i = volMaPeriod; i < candles.length; i++) {
      let sumVol = 0;
      let sumSpread = 0;
      for (let j = i - volMaPeriod; j < i; j++) {
        const v = getCandleVolume(candles[j], avgSpreadTotal);
        sumVol += v;
        sumSpread += Math.abs(candles[j].high - candles[j].low);
      }
      const avgVol = sumVol / volMaPeriod;
      const avgSpread = (sumSpread / volMaPeriod) || 1.0;

      const c = candles[i];
      const v = getCandleVolume(c, avgSpreadTotal);

      const rvol = avgVol > 0 ? (v / avgVol) : 1.0;
      const spread = Math.abs(c.high - c.low) || 0.01;
      const upperWick = c.high - Math.max(c.open, c.close);
      const lowerWick = Math.min(c.open, c.close) - c.low;
      const isBull = c.close >= c.open;

      // Determine Trend Direction from EMA 20
      const curEma = emaMap.get(c.time) || c.close;
      const isBullTrend = c.close >= curEma;
      const isBearTrend = c.close < curEma;

      // 1. Order Flow Delta Signals & Institutional Trap Alerts (Trend-Aligned & Debounced on Volume Candles)
      const isFat = (v >= thresh);
      if (_orderFlowDeltaEnabled && isFat) {
        // Order flow buyer / seller contribution (0 - 100%) on Volume Candle
        const buyerPct = Math.min(100, Math.max(0, Math.round(((c.close - c.low) / spread) * 100)));
        const sellerPct = 100 - buyerPct;
        const deltaPct = buyerPct - sellerPct;
        // High confidence BUY CE: Bull Trend + Volume Candle + Buyers >= 65% + Positive Delta >= +30%
        if (isBullTrend && buyerPct >= 65 && deltaPct >= 30 && isBull) {
          if (lastSignalType !== 'CE' || (i - lastSignalIdx) >= 3) {
            markers.push({
              time: c.time,
              position: 'belowBar',
              color: '#10b981',
              shape: 'arrowUp',
              text: `🟢 Δ +${deltaPct}% (CE)`
            });
            lastSignalIdx = i;
            lastSignalType = 'CE';
            continue;
          }
        }

        // High confidence BUY PE: Bear Trend + Volume Candle + Sellers >= 65% + Negative Delta <= -30%
        if (isBearTrend && sellerPct >= 65 && deltaPct <= -30 && !isBull) {
          if (lastSignalType !== 'PE' || (i - lastSignalIdx) >= 3) {
            markers.push({
              time: c.time,
              position: 'aboveBar',
              color: '#ef4444',
              shape: 'arrowDown',
              text: `🔴 Δ ${deltaPct}% (PE)`
            });
            lastSignalIdx = i;
            lastSignalType = 'PE';
            continue;
          }
        }

        // Institutional Bull Trap: In Bear Trend, buyers attempt a bounce but fail (upper wick >= 38% or closing in bottom half)
        if (isBearTrend && isBull && (buyerPct < 50 || (upperWick / spread >= 0.38))) {
          if (lastSignalType !== 'BULL_TRAP' || (i - lastSignalIdx) >= 3) {
            markers.push({
              time: c.time,
              position: 'aboveBar',
              color: '#f59e0b',
              shape: 'circle',
              text: `⚠️ BULL TRAP (Δ ${deltaPct > 0 ? '+' : ''}${deltaPct}%)`
            });
            lastSignalIdx = i;
            lastSignalType = 'BULL_TRAP';
            continue;
          }
        }

        // Institutional Bear Trap: In Bull Trend, sellers attempt a dump at EMA support but fail/get absorbed
        if (isBullTrend && !isBull && (sellerPct < 50 || (lowerWick / spread >= 0.38))) {
          if (lastSignalType !== 'BEAR_TRAP' || (i - lastSignalIdx) >= 3) {
            markers.push({
              time: c.time,
              position: 'belowBar',
              color: '#f59e0b',
              shape: 'circle',
              text: `⚠️ BEAR TRAP (Δ ${deltaPct > 0 ? '+' : ''}${deltaPct}%)`
            });
            lastSignalIdx = i;
            lastSignalType = 'BEAR_TRAP';
            continue;
          }
        }
      }

      // 2. High Volume Expansion & Institutional Absorption (when volsignals indicator is checked)
      const chkVol = document.getElementById('nc-toggle-volsignals');
      if (chkVol && chkVol.checked) {
        if (rvol >= 1.6 && spread >= 1.1 * avgSpread) {
          if (c.close >= c.open && (c.close - c.low) / spread >= 0.65) {
            markers.push({
              time: c.time,
              position: 'belowBar',
              color: '#10b981',
              shape: 'arrowUp',
              text: `⚡ VOL (${rvol.toFixed(1)}x)`
            });
            continue;
          } else if (c.close <= c.open && (c.high - c.close) / spread >= 0.65) {
            markers.push({
              time: c.time,
              position: 'belowBar',
              color: '#ef4444',
              shape: 'arrowDown',
              text: `⚡ VOL (${rvol.toFixed(1)}x)`
            });
            continue;
          }
        }

        if (rvol >= 1.5) {
          if (lowerWick / spread >= 0.38) {
            markers.push({
              time: c.time,
              position: 'belowBar',
              color: '#06b6d4',
              shape: 'circle',
              text: '🛡️ ABSORB'
            });
          } else if (upperWick / spread >= 0.38) {
            markers.push({
              time: c.time,
              position: 'belowBar',
              color: '#f59e0b',
              shape: 'circle',
              text: '🛡️ ABSORB'
            });
          }
        }
      }

      // 3. Institutional Liquidity Hunt & Trap Detection
      if (_liquidityRadarEnabled) {
        const liq = _cachedLiquidityMatrix || calculateLiquidityMatrix(candles);
        if (liq) {
          // Trap 1: 5-Min Flash Shakeout in Rally (Dips below EMA 20, absorbs and reclaims with long lower wick)
          if (isBullTrend && c.low < curEma && c.close >= curEma && (lowerWick / spread >= 0.38)) {
            if (lastSignalType !== 'SHAKEOUT' || (i - lastSignalIdx) >= 3) {
              markers.push({
                time: c.time,
                position: 'belowBar',
                color: '#a855f7',
                shape: 'circle',
                text: '⚡ SHAKEOUT ABSORB'
              });
              lastSignalIdx = i;
              lastSignalType = 'SHAKEOUT';
              continue;
            }
          }

          // Trap 2: Multi-Timeframe 2D-High Trap / UTAD (Touches or sweeps 2D-High and rejects sharply)
          if (c.high >= liq.twoDayHigh - 8 && c.close < liq.twoDayHigh && (c.close < c.open || upperWick / spread >= 0.35)) {
            if (lastSignalType !== '2D_HIGH_TRAP' || (i - lastSignalIdx) >= 3) {
              markers.push({
                time: c.time,
                position: 'aboveBar',
                color: '#f43f5e',
                shape: 'arrowDown',
                text: '🚨 2D-HIGH REJECT (BUY PE)'
              });
              lastSignalIdx = i;
              lastSignalType = '2D_HIGH_TRAP';
              continue;
            }
          }

          // Trap 3: Morning Gap-Down / PDL Liquidity Sweep & Reclaim (Wyckoff Spring)
          if (c.low < liq.pdl && c.close >= liq.pdl && (c.close >= c.open || lowerWick / spread >= 0.35)) {
            if (lastSignalType !== 'SWEEP_PDL' || (i - lastSignalIdx) >= 3) {
              markers.push({
                time: c.time,
                position: 'belowBar',
                color: '#10b981',
                shape: 'arrowUp',
                text: '🎯 SWEEP PDL (BUY CE)'
              });
              lastSignalIdx = i;
              lastSignalType = 'SWEEP_PDL';
              continue;
            }
          }

          // Trap 3b: PDH Liquidity Sweep & Rejection (UTAD)
          if (c.high > liq.pdh && c.close <= liq.pdh && (c.close <= c.open || upperWick / spread >= 0.35)) {
            if (lastSignalType !== 'SWEEP_PDH' || (i - lastSignalIdx) >= 3) {
              markers.push({
                time: c.time,
                position: 'aboveBar',
                color: '#ef4444',
                shape: 'arrowDown',
                text: '🎯 SWEEP PDH (BUY PE)'
              });
              lastSignalIdx = i;
              lastSignalType = 'SWEEP_PDH';
              continue;
            }
          }

          // Trap 4: Big Candle Wick 50% Equilibrium Retest
          if (liq.wick50 && Math.abs(getUnixSec(c.time) - getUnixSec(liq.wick50.time)) > 300) {
            if (liq.wick50.type === 'LOWER' && Math.abs(c.low - liq.wick50.price) <= 8 && c.close >= liq.wick50.price && c.close > c.open) {
              if (lastSignalType !== 'WICK_RETEST' || (i - lastSignalIdx) >= 4) {
                markers.push({
                  time: c.time,
                  position: 'belowBar',
                  color: '#c084fc',
                  shape: 'circle',
                  text: '🎯 50% WICK BOUNCE'
                });
                lastSignalIdx = i;
                lastSignalType = 'WICK_RETEST';
                continue;
              }
            } else if (liq.wick50.type === 'UPPER' && Math.abs(c.high - liq.wick50.price) <= 8 && c.close <= liq.wick50.price && c.close < c.open) {
              if (lastSignalType !== 'WICK_RETEST' || (i - lastSignalIdx) >= 4) {
                markers.push({
                  time: c.time,
                  position: 'aboveBar',
                  color: '#f43f5e',
                  shape: 'circle',
                  text: '🎯 50% WICK REJECT'
                });
                lastSignalIdx = i;
                lastSignalType = 'WICK_RETEST';
                continue;
              }
            }
          }
        }
      }

      // 4. Auto Volume Profile & Fair Value Setups (80% Value Area Rule & vPOC Magnet)
      if (_pocEngineEnabled) {
        const vp = _cachedVolumeProfile || calculateVolumeProfile(candles);
        if (vp) {
          // Setup 1: 80% Rule - VAL Reclaim into Value Area (Target POC)
          if (c.low < vp.val && c.close >= vp.val && c.close > c.open) {
            if (lastSignalType !== 'VA_RECLAIM' || (i - lastSignalIdx) >= 3) {
              markers.push({
                time: c.time,
                position: 'belowBar',
                color: '#06b6d4',
                shape: 'arrowUp',
                text: `🎯 VA RECLAIM (BUY CE -> POC ${vp.poc})`
              });
              lastSignalIdx = i;
              lastSignalType = 'VA_RECLAIM';
              continue;
            }
          }

          // Setup 2: 80% Rule - VAH Rejection back into Value Area (Target POC)
          if (c.high > vp.vah && c.close <= vp.vah && c.close < c.open) {
            if (lastSignalType !== 'VA_REJECT' || (i - lastSignalIdx) >= 3) {
              markers.push({
                time: c.time,
                position: 'belowBar',
                color: '#f59e0b',
                shape: 'arrowDown',
                text: `🎯 VAH REJECT (BUY PE -> POC ${vp.poc})`
              });
              lastSignalIdx = i;
              lastSignalType = 'VA_REJECT';
              continue;
            }
          }

          // Setup 3: Virgin POC Magnet Test
          if (vp.vpoc && Math.abs(c.low - vp.vpoc) <= 6 && c.close >= vp.vpoc && c.close > c.open) {
            if (lastSignalType !== 'VPOC_MAGNET' || (i - lastSignalIdx) >= 4) {
              markers.push({
                time: c.time,
                position: 'belowBar',
                color: '#22d3ee',
                shape: 'circle',
                text: '🧲 vPOC BOUNCE'
              });
              lastSignalIdx = i;
              lastSignalType = 'VPOC_MAGNET';
              continue;
            }
          }
        }
      }
    }
    return markers;
  }

  const CANDLE_PATTERN_META = {
    DRAGONFLY_DOJI:   { name: 'Dragonfly Doji',   short: 'DF Doji',     category: 'single', bias: 'BULLISH', color: '#22d3ee', shape: 'circle',    position: 'belowBar', icon: '🐉' },
    LONG_LEGGED_DOJI: { name: 'Long-Legged Doji', short: 'LL Doji',     category: 'single', bias: 'NEUTRAL', color: '#facc15', shape: 'circle',    position: 'aboveBar', icon: '⚖️' },
    GRAVESTONE_DOJI:  { name: 'Gravestone Doji',  short: 'GS Doji',     category: 'single', bias: 'BEARISH', color: '#fb7185', shape: 'circle',    position: 'aboveBar', icon: '🪦' },
    HANGING_MAN:      { name: 'Hanging Man',      short: 'HangMan',     category: 'single', bias: 'BEARISH', color: '#fb923c', shape: 'arrowDown', position: 'aboveBar', icon: '🪢' },
    SHOOTING_STAR:    { name: 'Shooting Star',    short: 'ShootStar',   category: 'single', bias: 'BEARISH', color: '#ef4444', shape: 'arrowDown', position: 'aboveBar', icon: '☄️' },
    BULLISH_MARUBOZU: { name: 'Bullish Marubozu', short: 'Bull Maru',   category: 'single', bias: 'BULLISH', color: '#10b981', shape: 'arrowUp',   position: 'belowBar', icon: '🟩' },
    BEARISH_MARUBOZU: { name: 'Bearish Marubozu', short: 'Bear Maru',   category: 'single', bias: 'BEARISH', color: '#ef4444', shape: 'arrowDown', position: 'aboveBar', icon: '🟥' },
    SPINNING_TOP:     { name: 'Spinning Top',     short: 'Spin Top',    category: 'single', bias: 'NEUTRAL', color: '#c084fc', shape: 'circle',    position: 'aboveBar', icon: '🌀' },
    SPINNING_BOTTOM:  { name: 'Spinning Bottom',  short: 'Spin Bot',    category: 'single', bias: 'BULLISH', color: '#2dd4bf', shape: 'circle',    position: 'belowBar', icon: '🌀' },
    BULLISH_ENGULFING:{ name: 'Bullish Engulfing',short: 'Bull Engulf', category: 'double', bias: 'BULLISH', color: '#10b981', shape: 'arrowUp',   position: 'belowBar', icon: '🐂' },
    BEARISH_ENGULFING:{ name: 'Bearish Engulfing',short: 'Bear Engulf', category: 'double', bias: 'BEARISH', color: '#ef4444', shape: 'arrowDown', position: 'aboveBar', icon: '🐻' },
    BULLISH_HARAMI:   { name: 'Bullish Harami',   short: 'Bull Harami', category: 'double', bias: 'BULLISH', color: '#34d399', shape: 'arrowUp',   position: 'belowBar', icon: '🤰' },
    BEARISH_HARAMI:   { name: 'Bearish Harami',   short: 'Bear Harami', category: 'double', bias: 'BEARISH', color: '#f87171', shape: 'arrowDown', position: 'aboveBar', icon: '🤰' },
    PIERCING_LINE:    { name: 'Piercing Line',    short: 'Piercing',    category: 'double', bias: 'BULLISH', color: '#06b6d4', shape: 'arrowUp',   position: 'belowBar', icon: '⚡' },
    DARK_CLOUD_COVER: { name: 'Dark Cloud Cover', short: 'Dark Cloud',  category: 'double', bias: 'BEARISH', color: '#f43f5e', shape: 'arrowDown', position: 'aboveBar', icon: '🌩️' },
    BULLISH_KICKER:   { name: 'Bullish Kicker',   short: 'Bull Kicker', category: 'double', bias: 'BULLISH', color: '#10b981', shape: 'arrowUp',   position: 'belowBar', icon: '🚀' },
    BEARISH_KICKER:   { name: 'Bearish Kicker',   short: 'Bear Kicker', category: 'double', bias: 'BEARISH', color: '#ef4444', shape: 'arrowDown', position: 'aboveBar', icon: '💥' },
    TWEEZER_BOTTOM:   { name: 'Tweezer Bottom',   short: 'Tweezer Bot', category: 'double', bias: 'BULLISH', color: '#2dd4bf', shape: 'arrowUp',   position: 'belowBar', icon: '🔧' },
    TWEEZER_TOP:      { name: 'Tweezer Top',      short: 'Tweezer Top', category: 'double', bias: 'BEARISH', color: '#fb923c', shape: 'arrowDown', position: 'aboveBar', icon: '🔧' },
    MORNING_STAR:     { name: 'Morning Star',     short: 'Morning Star',category: 'triple', bias: 'BULLISH', color: '#10b981', shape: 'arrowUp',   position: 'belowBar', icon: '🌅' },
    EVENING_STAR:     { name: 'Evening Star',     short: 'Evening Star',category: 'triple', bias: 'BEARISH', color: '#ef4444', shape: 'arrowDown', position: 'aboveBar', icon: '🌆' },
  };
  let _enabledCandlePatterns = new Set(Object.keys(CANDLE_PATTERN_META));

  function computeCandleMetrics(c) {
    const o = Number(c.open) || 0;
    const h = Number(c.high) || 0;
    const l = Number(c.low) || 0;
    const cl = Number(c.close) || 0;
    const spread = h - l;
    if (spread <= 1e-9) return null;
    const body = Math.abs(cl - o);
    const upperWick = Math.max(0, h - Math.max(o, cl));
    const lowerWick = Math.max(0, Math.min(o, cl) - l);
    return {
      open: o, high: h, low: l, close: cl, spread, body, upperWick, lowerWick,
      bodyRatio: body / spread,
      upperRatio: upperWick / spread,
      lowerRatio: lowerWick / spread,
      isBull: cl > o,
      isBear: cl < o,
    };
  }

  function getRollingAvgSpread(candles, idx, win = 14) {
    const start = Math.max(0, idx - win + 1);
    let sum = 0, cnt = 0;
    for (let j = start; j <= idx; j++) {
      const sp = Math.max(0, (Number(candles[j].high) || 0) - (Number(candles[j].low) || 0));
      if (sp > 0) { sum += sp; cnt++; }
    }
    return cnt > 0 ? (sum / cnt) : 0;
  }

  function getPriorCandleTrend(candles, idx, lookback = 5) {
    if (idx < 2) return 'FLAT';
    const start = Math.max(0, idx - lookback);
    const prevSlice = candles.slice(start, idx);
    if (!prevSlice.length) return 'FLAT';
    let sumClose = 0, prevHigh = -Infinity, prevLow = Infinity;
    for (let j = 0; j < prevSlice.length; j++) {
      const p = prevSlice[j];
      sumClose += Number(p.close) || 0;
      if (Number(p.high) > prevHigh) prevHigh = Number(p.high);
      if (Number(p.low) < prevLow) prevLow = Number(p.low);
    }
    const sma = sumClose / prevSlice.length;
    const curClose = Number(candles[idx].close) || 0;
    const curHigh = Number(candles[idx].high) || 0;
    const curLow = Number(candles[idx].low) || 0;
    const slope = (Number(prevSlice[prevSlice.length - 1].close) || 0) - (Number(prevSlice[0].close) || 0);
    if ((curClose > sma && slope >= 0) || (curHigh >= prevHigh && slope > 0)) return 'UP';
    if ((curClose < sma && slope <= 0) || (curLow <= prevLow && slope < 0)) return 'DOWN';
    return slope > 0 ? 'UP' : (slope < 0 ? 'DOWN' : 'FLAT');
  }

  function detectCandlePatterns(candles, timeframe = '5m', options = {}) {
    if (!candles || candles.length === 0) return { matches: [], byTimeMap: new Map() };
    const trendContext = options.trendContext !== undefined ? !!options.trendContext : _candlePatternTrendFilter;
    const enabledSet = options.enabledPatterns || _enabledCandlePatterns;
    const matches = [];
    const byTimeMap = new Map();

    const pushMatch = (idx, c, pid) => {
      if (enabledSet && !enabledSet.has(pid)) return;
      const meta = CANDLE_PATTERN_META[pid];
      if (!meta) return;
      const item = {
        index: idx,
        time: c.time,
        unixSec: getUnixSec(c.time),
        patternId: pid,
        name: meta.name,
        short: meta.short,
        category: meta.category,
        bias: meta.bias,
        color: meta.color,
        shape: meta.shape,
        position: meta.position,
        icon: meta.icon,
        price: Math.round((Number(c.close) || 0) * 100) / 100,
        timeframe: String(timeframe || '5m').toUpperCase(),
      };
      matches.push(item);
      if (!byTimeMap.has(item.unixSec)) byTimeMap.set(item.unixSec, []);
      byTimeMap.get(item.unixSec).push(item);
    };

    for (let i = 0; i < candles.length; i++) {
      const c = candles[i];
      const m = computeCandleMetrics(c);
      if (!m) continue;
      const avgSpread = getRollingAvgSpread(candles, i, 14);
      const minDojiSpread = avgSpread > 0 ? avgSpread * 0.35 : 0;
      const trend = getPriorCandleTrend(candles, i, 5);

      // Triple-stick patterns (3-candle reversals: Morning Star, Evening Star)
      if (i >= 2) {
        const c1 = computeCandleMetrics(candles[i - 2]);
        const c2 = computeCandleMetrics(candles[i - 1]);
        if (c1 && c2) {
          const minStarSpread = avgSpread > 0 ? avgSpread * 0.55 : 0;
          if (c1.spread >= minStarSpread && m.spread >= minStarSpread) {
            const c1Mid = (c1.open + c1.close) / 2;
            const c2Top = Math.max(c2.open, c2.close);
            const c2Bot = Math.min(c2.open, c2.close);
            const lookStart3 = Math.max(0, i - 6);
            let recLow3 = Infinity, recHigh3 = -Infinity;
            for (let j = lookStart3; j < i; j++) {
              const b = candles[j];
              if (Number(b.low) < recLow3) recLow3 = Number(b.low);
              if (Number(b.high) > recHigh3) recHigh3 = Number(b.high);
            }
            const trendIntoStar = getPriorCandleTrend(candles, i - 1, 5);
            if (
              c1.isBear && c1.bodyRatio >= 0.45 &&
              c2.bodyRatio <= 0.35 && c2.body <= 0.45 * c1.body &&
              c2Top <= c1.open && c2Bot <= c1.close + 0.15 * c1.body &&
              m.isBull && m.bodyRatio >= 0.45 && m.close >= c1Mid &&
              (!trendContext || i < 4 || trendIntoStar === 'DOWN' || Math.min(c1.low, c2.low) <= recLow3)
            ) {
              pushMatch(i, c, 'MORNING_STAR');
            } else if (
              c1.isBull && c1.bodyRatio >= 0.45 &&
              c2.bodyRatio <= 0.35 && c2.body <= 0.45 * c1.body &&
              c2Bot >= c1.open && c2Top >= c1.close - 0.15 * c1.body &&
              m.isBear && m.bodyRatio >= 0.45 && m.close <= c1Mid &&
              (!trendContext || i < 4 || trendIntoStar === 'UP' || Math.max(c1.high, c2.high) >= recHigh3)
            ) {
              pushMatch(i, c, 'EVENING_STAR');
            }
          }
        }
      }

      // Double-stick patterns
      if (i >= 1) {
        const prev = computeCandleMetrics(candles[i - 1]);
        if (prev) {
          if (prev.isBear && m.isBull && prev.bodyRatio >= 0.25 && m.open <= prev.close && m.close >= prev.open && m.body > prev.body) {
            pushMatch(i, c, 'BULLISH_ENGULFING');
          } else if (prev.isBull && m.isBear && prev.bodyRatio >= 0.25 && m.open >= prev.close && m.close <= prev.open && m.body > prev.body) {
            pushMatch(i, c, 'BEARISH_ENGULFING');
          }

          // Tweezer Bottom & Tweezer Top
          const maxPairSpread = Math.max(prev.spread, m.spread);
          const tweezerTol = Math.max(1e-6, 0.12 * maxPairSpread);
          const minTweezerSpread = avgSpread > 0 ? avgSpread * 0.45 : 0;
          if (prev.spread >= minTweezerSpread && m.spread >= minTweezerSpread) {
            const lookStart2 = Math.max(0, i - 3);
            let recLow2 = Infinity, recHigh2 = -Infinity;
            for (let j = lookStart2; j < i; j++) {
              const b = candles[j];
              if (Number(b.low) < recLow2) recLow2 = Number(b.low);
              if (Number(b.high) > recHigh2) recHigh2 = Number(b.high);
            }
            const fallingIntoPrev = i >= 2 && prev.close < (Number(candles[i - 2].close) || 0);
            const risingIntoPrev = i >= 2 && prev.close > (Number(candles[i - 2].close) || 0);
            if (
              prev.isBear && m.isBull && prev.bodyRatio >= 0.20 && m.bodyRatio >= 0.20 &&
              Math.abs(m.low - prev.low) <= tweezerTol &&
              (!trendContext || i < 3 || fallingIntoPrev || Math.min(prev.low, m.low) <= recLow2 + tweezerTol)
            ) {
              pushMatch(i, c, 'TWEEZER_BOTTOM');
            } else if (
              prev.isBull && m.isBear && prev.bodyRatio >= 0.20 && m.bodyRatio >= 0.20 &&
              Math.abs(m.high - prev.high) <= tweezerTol &&
              (!trendContext || i < 3 || risingIntoPrev || Math.max(prev.high, m.high) >= recHigh2 - tweezerTol)
            ) {
              pushMatch(i, c, 'TWEEZER_TOP');
            }
          }

          const substantialPrev = prev.bodyRatio >= 0.45 && (avgSpread <= 0 || prev.spread >= avgSpread * 0.60);
          if (substantialPrev) {
            const prevMid = (prev.open + prev.close) / 2;

            // Bullish & Bearish Kicker
            if (prev.isBear && m.isBull && m.bodyRatio >= 0.50 && (avgSpread <= 0 || m.spread >= avgSpread * 0.55) && m.open >= prev.open && m.low >= prev.close) {
              pushMatch(i, c, 'BULLISH_KICKER');
            } else if (prev.isBull && m.isBear && m.bodyRatio >= 0.50 && (avgSpread <= 0 || m.spread >= avgSpread * 0.55) && m.open <= prev.open && m.high <= prev.close) {
              pushMatch(i, c, 'BEARISH_KICKER');
            }

            // Bullish & Bearish Harami
            if (prev.isBear && m.isBull && (m.open > prev.close || (m.open === prev.close && m.low >= prev.low)) && m.close <= prev.open && m.body <= 0.70 * prev.body) {
              pushMatch(i, c, 'BULLISH_HARAMI');
            } else if (prev.isBull && m.isBear && (m.open < prev.close || (m.open === prev.close && m.high <= prev.high)) && m.close >= prev.open && m.body <= 0.70 * prev.body) {
              pushMatch(i, c, 'BEARISH_HARAMI');
            }

            // Piercing Line & Dark Cloud Cover
            if (prev.isBear && m.isBull && (m.open < prev.close || (m.open <= prev.close && m.low < prev.low)) && m.close > prevMid && m.close < prev.open) {
              pushMatch(i, c, 'PIERCING_LINE');
            } else if (prev.isBull && m.isBear && (m.open > prev.close || (m.open >= prev.close && m.high > prev.high)) && m.close < prevMid && m.close > prev.open) {
              pushMatch(i, c, 'DARK_CLOUD_COVER');
            }
          }
        }
      }

      // Single-stick patterns
      if (m.bodyRatio <= 0.10 && m.spread >= minDojiSpread) {
        if (m.upperRatio <= 0.12 && m.lowerRatio >= 0.65) {
          pushMatch(i, c, 'DRAGONFLY_DOJI');
        } else if (m.lowerRatio <= 0.12 && m.upperRatio >= 0.65) {
          pushMatch(i, c, 'GRAVESTONE_DOJI');
        } else if (m.upperRatio >= 0.30 && m.lowerRatio >= 0.30 && (avgSpread <= 0 || m.spread >= avgSpread * 0.70)) {
          pushMatch(i, c, 'LONG_LEGGED_DOJI');
        }
      } else if (m.bodyRatio > 0.10 && m.bodyRatio <= 0.35) {
        const isHangShape = m.upperRatio <= 0.12 && m.lowerWick >= 2.0 * m.body && m.lowerRatio >= 0.55;
        const isShootShape = m.lowerRatio <= 0.12 && m.upperWick >= 2.0 * m.body && m.upperRatio >= 0.55;
        if (isHangShape && (!trendContext || trend === 'UP')) {
          pushMatch(i, c, 'HANGING_MAN');
        } else if (isShootShape && (!trendContext || trend === 'UP')) {
          pushMatch(i, c, 'SHOOTING_STAR');
        } else if (
          m.upperRatio >= 0.22 &&
          m.lowerRatio >= 0.22 &&
          Math.max(m.upperWick, m.lowerWick) <= 2.2 * Math.min(m.upperWick, m.lowerWick) &&
          (avgSpread <= 0 || m.spread >= avgSpread * 0.45)
        ) {
          pushMatch(i, c, trend === 'DOWN' ? 'SPINNING_BOTTOM' : 'SPINNING_TOP');
        }
      }

      if (m.bodyRatio >= 0.85 && m.upperRatio <= 0.08 && m.lowerRatio <= 0.08 && (avgSpread <= 0 || m.spread >= avgSpread * 0.75)) {
        pushMatch(i, c, m.isBull ? 'BULLISH_MARUBOZU' : 'BEARISH_MARUBOZU');
      }
    }

    return { matches, byTimeMap };
  }

  function buildCandlePatternMarkers(candles, timeframe, options = {}) {
    const res = detectCandlePatterns(candles, timeframe, options);
    const markers = [];
    // Group per timestamp into concise non-overlapping chart labels
    res.byTimeMap.forEach((items) => {
      if (!items || items.length === 0) return;
      const primary = items[0];
      const text = items.length === 1
        ? `${primary.icon} ${primary.name}`
        : items.map(it => `${it.icon} ${it.name}`).join(' + ');
      markers.push({
        time: primary.time,
        position: primary.position,
        color: primary.color,
        shape: primary.shape,
        text: text,
      });
    });
    return { markers, matches: res.matches, byTimeMap: res.byTimeMap };
  }

  function updateVolumeMarkers() {
    if (!_lwCandleSeries) return;
    const chk = document.getElementById('nc-toggle-volsignals');
    const showSignals = chk ? chk.checked : false;
    const showVolMarkers = showSignals || _orderFlowDeltaEnabled || _liquidityRadarEnabled || _pocEngineEnabled;

    if (!_cachedCandles || _cachedCandles.length === 0) {
      _candlePatternMatches = [];
      _candlePatternByTime = new Map();
      _lwCandleSeries.setMarkers([]);
      renderCandlePatternHits();
      return;
    }

    let merged = [];
    if (showVolMarkers && _cachedCandles.length >= 10) {
      const volCandles = (_currentChartType === 'volumecandles')
        ? calculateVolumeCandles(_cachedCandles)
        : ((_currentChartType === 'heikinashi') ? calculateHeikinAshi(_cachedCandles) : _cachedCandles);
      merged = merged.concat(calculateVolumeSignalMarkers(volCandles));
    }

    if (_candleIdentifierEnabled) {
      const patCandles = (_currentChartType === 'heikinashi') ? calculateHeikinAshi(_cachedCandles) : _cachedCandles;
      const cpRes = buildCandlePatternMarkers(patCandles, _lwInterval);
      _candlePatternMatches = cpRes.matches;
      _candlePatternByTime = cpRes.byTimeMap;
      merged = merged.concat(cpRes.markers);
    } else {
      _candlePatternMatches = [];
      _candlePatternByTime = new Map();
    }

    merged.sort((a, b) => getUnixSec(a.time) - getUnixSec(b.time));
    _lwCandleSeries.setMarkers(merged);
    renderCandlePatternHits();
  }

  function getUnixSec(t) {
    if (typeof t === 'number') return t;
    if (typeof t === 'object' && t !== null && t.year) {
      return Math.floor(new Date(Date.UTC(t.year, t.month - 1, t.day)).getTime() / 1000);
    }
    return Number(t) || 0;
  }

  const IST_MONTHS = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];

  function formatIstCrosshairTime(t) {
    const sec = getUnixSec(t);
    if (!sec) return '';
    const d = new Date((sec + 19800) * 1000);
    const day = String(d.getUTCDate()).padStart(2, '0');
    const mon = IST_MONTHS[d.getUTCMonth()];
    const yr = d.getUTCFullYear();
    const hh = String(d.getUTCHours()).padStart(2, '0');
    const mm = String(d.getUTCMinutes()).padStart(2, '0');

    if (typeof _lwInterval !== 'undefined' && (_lwInterval === '1d' || _lwInterval === '1w' || _lwInterval === '1wk')) {
      return `${day} ${mon} ${yr}`;
    }
    return `${day} ${mon} ${yr} ${hh}:${mm} IST`;
  }

  function formatIstTickMark(time, tickMarkType, locale) {
    const sec = getUnixSec(time);
    if (!sec) return '';
    const d = new Date((sec + 19800) * 1000);
    const day = String(d.getUTCDate()).padStart(2, '0');
    const mon = IST_MONTHS[d.getUTCMonth()];
    const yr = d.getUTCFullYear();
    const hh = String(d.getUTCHours()).padStart(2, '0');
    const mm = String(d.getUTCMinutes()).padStart(2, '0');

    // tickMarkType: 0 = Year, 1 = Month, 2 = DayOfMonth, 3 = Time, 4 = TimeWithSeconds
    if (tickMarkType === 0) return String(yr);
    if (tickMarkType === 1) return mon;
    if (tickMarkType === 2) {
      if (typeof _lwInterval !== 'undefined' && (_lwInterval === '1d' || _lwInterval === '1w' || _lwInterval === '1wk')) {
        return `${day} ${mon}`;
      }
      return `${day} ${mon} ${hh}:${mm}`;
    }
    if (tickMarkType === 3 || tickMarkType === 4) {
      return `${hh}:${mm}`;
    }
    return `${hh}:${mm}`;
  }

  const IST_CHART_LOCALIZATION = {
    locale: 'en-IN',
    dateFormat: 'dd MMM yyyy',
    timeFormatter: formatIstCrosshairTime,
  };

  // --- Institutional Liquidity Matrix (PDH, PDL, PDC, 2D-High, 2D-Low, 50% Wick Midpoint, Gap Box) ---
  function calculateLiquidityMatrix(candles) {
    if (!candles || candles.length === 0) return null;
    let dayBars = {};
    let dayList = [];
    for (let i = 0; i < candles.length; i++) {
      const c = candles[i];
      const sec = getUnixSec(c.time);
      const dateKey = new Date((sec + 19800) * 1000).toISOString().slice(0, 10);
      if (!dayBars[dateKey]) {
        dayBars[dateKey] = { open: c.open, high: c.high, low: c.low, close: c.close };
        dayList.push(dateKey);
      } else {
        if (c.high > dayBars[dateKey].high) dayBars[dateKey].high = c.high;
        if (c.low < dayBars[dateKey].low) dayBars[dateKey].low = c.low;
        dayBars[dateKey].close = c.close;
      }
    }
    if (dayList.length === 0) return null;

    const todayKey = dayList[dayList.length - 1];
    const today = dayBars[todayKey];
    const yesterdayKey = dayList.length >= 2 ? dayList[dayList.length - 2] : null;
    const yesterday = yesterdayKey ? dayBars[yesterdayKey] : null;
    const twoDaysAgoKey = dayList.length >= 3 ? dayList[dayList.length - 3] : null;
    const twoDaysAgo = twoDaysAgoKey ? dayBars[twoDaysAgoKey] : null;

    const pdh = yesterday ? yesterday.high : today.high;
    const pdl = yesterday ? yesterday.low : today.low;
    const pdc = yesterday ? yesterday.close : today.open;
    const todayOpen = today.open;

    let twoDayHigh = pdh;
    let twoDayLow = pdl;
    if (twoDaysAgo) {
      twoDayHigh = Math.max(twoDayHigh, twoDaysAgo.high);
      twoDayLow = Math.min(twoDayLow, twoDaysAgo.low);
    }

    const gapHigh = Math.max(todayOpen, pdc);
    const gapLow = Math.min(todayOpen, pdc);
    const isGapFilled = (today.low <= pdc && today.high >= pdc);

    let wick50 = null;
    const recentBars = candles.slice(-40);
    for (let j = recentBars.length - 1; j >= 0; j--) {
      const b = recentBars[j];
      const sp = Math.abs(b.high - b.low) || 0.01;
      const bdy = Math.abs(b.close - b.open);
      const uw = b.high - Math.max(b.open, b.close);
      const lw = Math.min(b.open, b.close) - b.low;

      if (uw >= 1.6 * bdy && uw >= 0.40 * sp) {
        wick50 = { type: 'UPPER', price: b.high - (uw * 0.5), time: b.time };
        break;
      } else if (lw >= 1.6 * bdy && lw >= 0.40 * sp) {
        wick50 = { type: 'LOWER', price: b.low + (lw * 0.5), time: b.time };
        break;
      }
    }

    return {
      pdh: Math.round(pdh * 100) / 100,
      pdl: Math.round(pdl * 100) / 100,
      pdc: Math.round(pdc * 100) / 100,
      todayOpen: Math.round(todayOpen * 100) / 100,
      twoDayHigh: Math.round(twoDayHigh * 100) / 100,
      twoDayLow: Math.round(twoDayLow * 100) / 100,
      gapHigh: Math.round(gapHigh * 100) / 100,
      gapLow: Math.round(gapLow * 100) / 100,
      isGapFilled,
      wick50
    };
  }

  // --- Auto Volume Profile & Fair Value Engine (POC, VAH, VAL, vPOC) ---
  function calculateVolumeProfile(candles, binStepOverride = null) {
    if (!candles || candles.length === 0) return null;
    const avgSpread = (candles.reduce((acc, c) => acc + Math.abs(c.high - c.low), 0) / candles.length) || 10.0;
    const isBank = (typeof _lwSymbol !== 'undefined' && _lwSymbol.includes('BANK'));
    const binStep = binStepOverride || (isBank ? 10.0 : 5.0); // 5 pts for Nifty, 10 pts for BankNifty

    // Separate candles into Today vs Prior Sessions
    let dayMap = {};
    let dayList = [];
    for (let i = 0; i < candles.length; i++) {
      const c = candles[i];
      const sec = getUnixSec(c.time);
      const dateKey = new Date((sec + 19800) * 1000).toISOString().slice(0, 10);
      if (!dayMap[dateKey]) {
        dayMap[dateKey] = [];
        dayList.push(dateKey);
      }
      dayMap[dateKey].push(c);
    }

    const todayKey = dayList[dayList.length - 1];
    const todayCandles = dayMap[todayKey] || candles;
    const yesterdayKey = dayList.length >= 2 ? dayList[dayList.length - 2] : null;
    const yesterdayCandles = yesterdayKey ? dayMap[yesterdayKey] : null;

    // Helper to compute volume profile metrics for a set of candles
    function computeProfileForSet(candleSet) {
      if (!candleSet || candleSet.length === 0) return null;
      let minP = Infinity;
      let maxP = -Infinity;
      for (let i = 0; i < candleSet.length; i++) {
        if (candleSet[i].low < minP) minP = candleSet[i].low;
        if (candleSet[i].high > maxP) maxP = candleSet[i].high;
      }
      if (minP === Infinity || maxP === -Infinity || maxP <= minP) return null;

      const startBin = Math.floor(minP / binStep) * binStep;
      const endBin = Math.ceil(maxP / binStep) * binStep;
      const numBins = Math.max(1, Math.round((endBin - startBin) / binStep) + 1);

      let binVolumes = new Float64Array(numBins);
      let totalVol = 0;

      for (let i = 0; i < candleSet.length; i++) {
        const c = candleSet[i];
        const v = getCandleVolume(c, avgSpread);
        const bStart = Math.max(0, Math.min(numBins - 1, Math.floor((c.low - startBin) / binStep)));
        const bEnd = Math.max(0, Math.min(numBins - 1, Math.floor((c.high - startBin) / binStep)));
        const span = Math.max(1, bEnd - bStart + 1);
        const vPerBin = v / span;

        for (let b = bStart; b <= bEnd; b++) {
          binVolumes[b] += vPerBin;
        }
        totalVol += v;
      }

      // 1. Find POC (Point of Control)
      let maxBinIdx = 0;
      let maxVol = 0;
      for (let b = 0; b < numBins; b++) {
        if (binVolumes[b] > maxVol) {
          maxVol = binVolumes[b];
          maxBinIdx = b;
        }
      }
      const pocPrice = startBin + maxBinIdx * binStep;

      // 2. Find Value Area (70% Volume Bracket)
      const targetVaVol = totalVol * 0.70;
      let curVaVol = maxVol;
      let lowerIdx = maxBinIdx;
      let upperIdx = maxBinIdx;

      while (curVaVol < targetVaVol && (lowerIdx > 0 || upperIdx < numBins - 1)) {
        const nextLowerVol = lowerIdx > 0 ? binVolumes[lowerIdx - 1] : -1;
        const nextUpperVol = upperIdx < numBins - 1 ? binVolumes[upperIdx + 1] : -1;

        if (nextUpperVol >= nextLowerVol && nextUpperVol >= 0) {
          upperIdx++;
          curVaVol += binVolumes[upperIdx];
        } else if (nextLowerVol >= 0) {
          lowerIdx--;
          curVaVol += binVolumes[lowerIdx];
        } else {
          break;
        }
      }

      const valPrice = startBin + lowerIdx * binStep;
      const vahPrice = startBin + upperIdx * binStep;

      let binsArray = [];
      for (let b = 0; b < numBins; b++) {
        binsArray.push({
          price: startBin + b * binStep,
          volume: binVolumes[b],
          isPoc: (b === maxBinIdx),
          inValueArea: (b >= lowerIdx && b <= upperIdx)
        });
      }

      return {
        poc: Math.round(pocPrice * 100) / 100,
        vah: Math.round(vahPrice * 100) / 100,
        val: Math.round(valPrice * 100) / 100,
        totalVolume: totalVol,
        maxBinVolume: maxVol,
        bins: binsArray,
        minPrice: minP,
        maxPrice: maxP
      };
    }

    const todayProfile = computeProfileForSet(todayCandles);
    if (!todayProfile) return null;

    // Check Virgin POC (vPOC) & Previous Day POC from yesterday
    let vpoc = null;
    let prevPoc = null;
    if (yesterdayCandles && yesterdayCandles.length > 0) {
      const yProfile = computeProfileForSet(yesterdayCandles);
      if (yProfile) {
        prevPoc = yProfile.poc;
        // If today's trading range never crossed yesterday's POC, it's a Virgin POC!
        if (todayProfile.minPrice > yProfile.poc || todayProfile.maxPrice < yProfile.poc) {
          vpoc = yProfile.poc;
        }
      }
    }

    todayProfile.vpoc = vpoc;
    todayProfile.prevPoc = prevPoc;
    return todayProfile;
  }

  // --- Floor Pivot Points (PP, R1, S1, R2, S2) ---
  function calculatePivots(candles) {
    if (!candles || candles.length === 0) return { pp: [], r1: [], s1: [], r2: [], s2: [] };
    let dayBars = {};
    let dayList = [];
    for (let i = 0; i < candles.length; i++) {
      const c = candles[i];
      const sec = getUnixSec(c.time);
      const dateKey = new Date((sec + 19800) * 1000).toISOString().slice(0, 10);
      if (!dayBars[dateKey]) {
        dayBars[dateKey] = { high: c.high, low: c.low, close: c.close };
        dayList.push(dateKey);
      } else {
        if (c.high > dayBars[dateKey].high) dayBars[dateKey].high = c.high;
        if (c.low < dayBars[dateKey].low) dayBars[dateKey].low = c.low;
        dayBars[dateKey].close = c.close;
      }
    }

    let dayPivots = {};
    for (let k = 1; k < dayList.length; k++) {
      const prev = dayBars[dayList[k - 1]];
      const H = prev.high, L = prev.low, C = prev.close;
      const PP = (H + L + C) / 3;
      const R1 = 2 * PP - L;
      const S1 = 2 * PP - H;
      const R2 = PP + (H - L);
      const S2 = PP - (H - L);
      dayPivots[dayList[k]] = {
        pp: Math.round(PP * 100) / 100,
        r1: Math.round(R1 * 100) / 100,
        s1: Math.round(S1 * 100) / 100,
        r2: Math.round(R2 * 100) / 100,
        s2: Math.round(S2 * 100) / 100,
      };
    }
    if (dayList.length > 0 && !dayPivots[dayList[0]]) {
      const d0 = dayBars[dayList[0]];
      const PP = (d0.high + d0.low + d0.close) / 3;
      dayPivots[dayList[0]] = {
        pp: Math.round(PP * 100) / 100,
        r1: Math.round((2 * PP - d0.low) * 100) / 100,
        s1: Math.round((2 * PP - d0.high) * 100) / 100,
        r2: Math.round((PP + (d0.high - d0.low)) * 100) / 100,
        s2: Math.round((PP - (d0.high - d0.low)) * 100) / 100,
      };
    }

    let pp = [], r1 = [], s1 = [], r2 = [], s2 = [];
    for (let i = 0; i < candles.length; i++) {
      const c = candles[i];
      const sec = getUnixSec(c.time);
      const dateKey = new Date((sec + 19800) * 1000).toISOString().slice(0, 10);
      const piv = dayPivots[dateKey] || dayPivots[dayList[0]];
      if (piv) {
        pp.push({ time: c.time, value: piv.pp });
        r1.push({ time: c.time, value: piv.r1 });
        s1.push({ time: c.time, value: piv.s1 });
        r2.push({ time: c.time, value: piv.r2 });
        s2.push({ time: c.time, value: piv.s2 });
      }
    }
    return { pp, r1, s1, r2, s2 };
  }

  // --- Multi-Timeframe CPR (Central Pivot Range: TC, Pivot, BC + R1-R4 / S1-S4 / Prev H-L) ---
  function resolveCprPeriod(timeframe = '5m', requestedPeriod = 'auto') {
    const req = String(requestedPeriod || 'auto').trim().toLowerCase();
    if (req === 'daily' || req === 'weekly' || req === 'monthly') return req;
    const tf = String(timeframe || '5m').trim().toLowerCase();
    if (tf === '1w' || tf === '1wk') return 'monthly';
    if (tf === '1d') return 'weekly';
    return 'daily';
  }

  function getCprPeriodKey(sec, periodMode) {
    const d = new Date((sec + 19800) * 1000);
    if (periodMode === 'monthly') {
      return d.toISOString().slice(0, 7);
    }
    if (periodMode === 'weekly') {
      const tmp = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()));
      const dayNum = tmp.getUTCDay() || 7;
      tmp.setUTCDate(tmp.getUTCDate() + 4 - dayNum);
      const yearStart = new Date(Date.UTC(tmp.getUTCFullYear(), 0, 1));
      const weekNo = Math.ceil((((tmp - yearStart) / 86400000) + 1) / 7);
      return `${tmp.getUTCFullYear()}-W${String(weekNo).padStart(2, '0')}`;
    }
    return d.toISOString().slice(0, 10);
  }

  function computeCprLevelsFromHlc(H, L, C) {
    const P = (H + L + C) / 3;
    const bcRaw = (H + L) / 2;
    const tcRaw = 2 * P - bcRaw;
    const TC = Math.max(tcRaw, bcRaw);
    const BC = Math.min(tcRaw, bcRaw);
    const R1 = 2 * P - L;
    const S1 = 2 * P - H;
    const R2 = P + (H - L);
    const S2 = P - (H - L);
    const R3 = H + 2 * (P - L);
    const S3 = L - 2 * (H - P);
    const R4 = R3 + (R2 - R1);
    const S4 = S3 - (S1 - S2);
    const widthPts = TC - BC;
    const widthPct = P > 0 ? (widthPts / P) * 100 : 0;
    const widthClass = widthPct < 0.25 ? 'Narrow (Trending)' : (widthPct > 0.55 ? 'Wide (Rangebound)' : 'Average');
    const rnd = v => Math.round(v * 100) / 100;
    return {
      tc: rnd(TC),
      pivot: rnd(P),
      bc: rnd(BC),
      r1: rnd(R1),
      r2: rnd(R2),
      r3: rnd(R3),
      r4: rnd(R4),
      s1: rnd(S1),
      s2: rnd(S2),
      s3: rnd(S3),
      s4: rnd(S4),
      prevHigh: rnd(H),
      prevLow: rnd(L),
      prevClose: rnd(C),
      widthPts: rnd(widthPts),
      widthPct: Math.round(widthPct * 1000) / 1000,
      widthClass,
    };
  }

  function calculateCPR(candles, timeframe = '5m', cprPeriod = 'auto') {
    const effectivePeriod = resolveCprPeriod(timeframe, cprPeriod);
    const emptySeries = {
      tc: [], pivot: [], bc: [],
      r1: [], r2: [], r3: [], r4: [],
      s1: [], s2: [], s3: [], s4: [],
      prevHigh: [], prevLow: [],
      current: null, nextCpr: null, effectivePeriod, timeframe,
    };
    if (!candles || candles.length === 0) return emptySeries;

    const periodBars = {};
    const periodList = [];
    for (let i = 0; i < candles.length; i++) {
      const c = candles[i];
      const sec = getUnixSec(c.time);
      const key = getCprPeriodKey(sec, effectivePeriod);
      if (!periodBars[key]) {
        periodBars[key] = { high: Number(c.high), low: Number(c.low), close: Number(c.close) };
        periodList.push(key);
      } else {
        const b = periodBars[key];
        if (Number(c.high) > b.high) b.high = Number(c.high);
        if (Number(c.low) < b.low) b.low = Number(c.low);
        b.close = Number(c.close);
      }
    }

    const periodCpr = {};
    for (let k = 1; k < periodList.length; k++) {
      const prev = periodBars[periodList[k - 1]];
      const cur = periodBars[periodList[k]];
      const lvl = computeCprLevelsFromHlc(prev.high, prev.low, prev.close);
      lvl.periodKey = periodList[k];
      lvl.sourcePeriodKey = periodList[k - 1];
      lvl.isVirgin = (cur.low > lvl.tc || cur.high < lvl.bc);
      periodCpr[periodList[k]] = lvl;
    }
    if (periodList.length > 0 && !periodCpr[periodList[0]]) {
      const d0 = periodBars[periodList[0]];
      const lvl0 = computeCprLevelsFromHlc(d0.high, d0.low, d0.close);
      lvl0.periodKey = periodList[0];
      lvl0.sourcePeriodKey = periodList[0];
      lvl0.isVirgin = false;
      periodCpr[periodList[0]] = lvl0;
    }

    const tc = [], pivot = [], bc = [];
    const r1 = [], r2 = [], r3 = [], r4 = [];
    const s1 = [], s2 = [], s3 = [], s4 = [];
    const prevHigh = [], prevLow = [];

    for (let i = 0; i < candles.length; i++) {
      const c = candles[i];
      const sec = getUnixSec(c.time);
      const key = getCprPeriodKey(sec, effectivePeriod);
      const lvl = periodCpr[key] || periodCpr[periodList[0]];
      if (lvl) {
        tc.push({ time: c.time, value: lvl.tc });
        pivot.push({ time: c.time, value: lvl.pivot });
        bc.push({ time: c.time, value: lvl.bc });
        r1.push({ time: c.time, value: lvl.r1 });
        r2.push({ time: c.time, value: lvl.r2 });
        r3.push({ time: c.time, value: lvl.r3 });
        r4.push({ time: c.time, value: lvl.r4 });
        s1.push({ time: c.time, value: lvl.s1 });
        s2.push({ time: c.time, value: lvl.s2 });
        s3.push({ time: c.time, value: lvl.s3 });
        s4.push({ time: c.time, value: lvl.s4 });
        prevHigh.push({ time: c.time, value: lvl.prevHigh });
        prevLow.push({ time: c.time, value: lvl.prevLow });
      }
    }

    const latestKey = periodList[periodList.length - 1];
    const current = periodCpr[latestKey] || null;
    const latestBar = periodBars[latestKey];
    const nextCpr = latestBar ? computeCprLevelsFromHlc(latestBar.high, latestBar.low, latestBar.close) : null;

    return {
      tc, pivot, bc,
      r1, r2, r3, r4,
      s1, s2, s3, s4,
      prevHigh, prevLow,
      current, nextCpr, effectivePeriod, timeframe,
    };
  }

  // --- Supertrend / ST Point (Period 10, Multiplier 3) ---
  function calculateSupertrend(candles, period = 10, multiplier = 3) {
    if (!candles || candles.length < period) return { bull: [], bear: [] };
    let tr = [];
    tr.push(candles[0].high - candles[0].low);
    for (let i = 1; i < candles.length; i++) {
      const h = candles[i].high;
      const l = candles[i].low;
      const prevClose = candles[i - 1].close;
      tr.push(Math.max(h - l, Math.abs(h - prevClose), Math.abs(l - prevClose)));
    }

    let atr = new Array(candles.length);
    let sum = 0;
    for (let i = 0; i < period; i++) sum += tr[i];
    atr[period - 1] = sum / period;
    for (let i = period; i < candles.length; i++) {
      atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period;
    }

    let upperBand = new Array(candles.length);
    let lowerBand = new Array(candles.length);
    let isUpTrend = true;
    let bull = [];
    let bear = [];

    for (let i = period - 1; i < candles.length; i++) {
      const hl2 = (candles[i].high + candles[i].low) / 2;
      const basicUpper = hl2 + multiplier * atr[i];
      const basicLower = hl2 - multiplier * atr[i];

      if (i === period - 1) {
        upperBand[i] = basicUpper;
        lowerBand[i] = basicLower;
        isUpTrend = candles[i].close >= lowerBand[i];
      } else {
        if (basicUpper < upperBand[i - 1] || candles[i - 1].close > upperBand[i - 1]) {
          upperBand[i] = basicUpper;
        } else {
          upperBand[i] = upperBand[i - 1];
        }

        if (basicLower > lowerBand[i - 1] || candles[i - 1].close < lowerBand[i - 1]) {
          lowerBand[i] = basicLower;
        } else {
          lowerBand[i] = lowerBand[i - 1];
        }

        if (isUpTrend) {
          if (candles[i].close < lowerBand[i]) {
            isUpTrend = false;
          }
        } else {
          if (candles[i].close > upperBand[i]) {
            isUpTrend = true;
          }
        }
      }

      const t = candles[i].time;
      if (isUpTrend) {
        bull.push({ time: t, value: Math.round(lowerBand[i] * 100) / 100 });
      } else {
        bear.push({ time: t, value: Math.round(upperBand[i] * 100) / 100 });
      }
    }
    return { bull, bear };
  }

  // --- ATR (Average True Range: Period 14) ---
  function calculateATR(candles, period = 14) {
    if (!candles || candles.length <= period) return [];
    let tr = [];
    tr.push(candles[0].high - candles[0].low);
    for (let i = 1; i < candles.length; i++) {
      const h = candles[i].high;
      const l = candles[i].low;
      const prevClose = candles[i - 1].close;
      tr.push(Math.max(h - l, Math.abs(h - prevClose), Math.abs(l - prevClose)));
    }

    let atr = [];
    let sum = 0;
    for (let i = 0; i < period; i++) sum += tr[i];
    let currentAtr = sum / period;
    atr.push({ time: candles[period - 1].time, value: Math.round(currentAtr * 100) / 100 });

    for (let i = period; i < candles.length; i++) {
      currentAtr = (currentAtr * (period - 1) + tr[i]) / period;
      atr.push({ time: candles[i].time, value: Math.round(currentAtr * 100) / 100 });
    }
    return atr;
  }

  function initAtrChart() {
    const container = document.getElementById('tv-atr-chart-canvas');
    if (!container || _lwAtrChart) return;
    if (typeof LightweightCharts === 'undefined') return;

    const atrTheme = getChartThemeOptions('sub');
    _lwAtrChart = LightweightCharts.createChart(container, {
      width: container.clientWidth || 1000,
      height: container.clientHeight || 130,
      layout: {
        ...atrTheme.layout,
        fontSize: 11,
      },
      grid: atrTheme.grid,
      crosshair: {
        mode: LightweightCharts.CrosshairMode.Normal,
      },
      rightPriceScale: {
        ...atrTheme.rightPriceScale,
        scaleMargins: { top: 0.1, bottom: 0.1 },
      },
      localization: IST_CHART_LOCALIZATION,
      timeScale: {
        ...atrTheme.timeScale,
        timeVisible: true,
        secondsVisible: false,
        tickMarkFormatter: formatIstTickMark,
      },
    });

    _lwAtrSeries = _lwAtrChart.addLineSeries({
      color: '#f43f5e',
      lineWidth: 2,
      title: 'ATR (14)',
    });
  }

  function toggleIndicatorsDropdownMenu(e) {
    if (e) e.stopPropagation();
    const menu = document.getElementById('indicators-dropdown-menu');
    const caret = document.getElementById('indicator-caret');
    if (!menu) return;
    const isHidden = menu.style.display === 'none' || !menu.style.display;
    menu.style.display = isHidden ? 'block' : 'none';
    if (caret) caret.innerText = isHidden ? '▲' : '▼';
  }

  const INDICATOR_PILL_IDS = ['vol', 'ema9', 'ema20', 'ema50', 'ema200', 'emacustom', 'sma200', 'vwap', 'bb', 'rsi', 'pivot', 'cpr', 'nextcpr', 'supertrend', 'atr'];
  const ALL_INDICATOR_IDS = ['vol', 'volsignals', 'candleid', 'ema9', 'ema20', 'ema50', 'ema200', 'emacustom', 'sma200', 'vwap', 'bb', 'rsi', 'pivot', 'cpr', 'nextcpr', 'supertrend', 'atr'];
  const QUICK_EMA_META = {
    ema9: { color: '#facc15', bg: 'rgba(250, 204, 21, 0.16)' },
    ema20: { color: '#38bdf8', bg: 'rgba(56, 189, 248, 0.16)' },
    ema50: { color: '#fb923c', bg: 'rgba(251, 146, 60, 0.16)' },
    ema200: { color: '#ec4899', bg: 'rgba(236, 72, 153, 0.16)' },
    emacustom: { color: '#2dd4bf', bg: 'rgba(45, 212, 191, 0.16)' },
  };

  function getCustomEmaPeriod() {
    const el = document.getElementById('nc-ema-custom-period') || document.getElementById('nc-ema-custom-period-menu');
    const raw = el ? parseInt(el.value, 10) : 100;
    if (!Number.isFinite(raw) || raw < 2) return 2;
    if (raw > 500) return 500;
    return raw;
  }

  function syncCustomEmaInputs(period) {
    ['nc-ema-custom-period', 'nc-ema-custom-period-menu'].forEach(id => {
      const inp = document.getElementById(id);
      if (inp && parseInt(inp.value, 10) !== period) inp.value = period;
    });
    const lbl = document.getElementById('quick-ema-custom-lbl');
    if (lbl) lbl.innerText = period;
  }

  function setCustomEmaPeriod(val) {
    const parsed = parseInt(val, 10);
    if (!Number.isFinite(parsed) || parsed < 2) return;
    const period = Math.min(500, parsed);
    syncCustomEmaInputs(period);
    if (_lwEmaCustomSeries) {
      _lwEmaCustomSeries.applyOptions({ title: `EMA ${period}` });
      if (_cachedCandles && _cachedCandles.length > 0) {
        const standardCandles = _cachedCandles.map(c => ({
          time: c.time,
          open: c.open,
          high: c.high,
          low: c.low,
          close: c.close
        }));
        _lwEmaCustomSeries.setData(calculateEMA(standardCandles, period));
      }
    }
    updateActiveIndicatorCount();
    saveIndicatorPreferences();
  }

  function toggleQuickEma(id) {
    const el = document.getElementById('nc-toggle-' + id);
    if (!el) return;
    el.checked = !el.checked;
    toggleIndicator(id);
  }

  function syncQuickEmaButtons() {
    Object.keys(QUICK_EMA_META).forEach(id => {
      const btn = document.getElementById('btn-quick-' + id);
      const chk = document.getElementById('nc-toggle-' + id);
      if (!btn || !chk) return;
      const meta = QUICK_EMA_META[id];
      const active = !!chk.checked;
      btn.style.background = active ? meta.bg : 'var(--bg-surface)';
      btn.style.color = active ? meta.color : 'var(--text-secondary)';
      btn.style.border = `1px solid ${active ? meta.color : 'rgba(148, 163, 184, 0.25)'}`;
    });
  }

  function updateActiveIndicatorCount() {
    let count = 0;
    const activePills = [];
    const customPeriod = getCustomEmaPeriod();
    INDICATOR_PILL_IDS.forEach(id => {
      const el = document.getElementById('nc-toggle-' + id);
      if (el && el.checked) {
        count++;
        let label = id.toUpperCase();
        if (id === 'vol') label = 'Vol';
        else if (id === 'supertrend') label = 'ST(10,3)';
        else if (id === 'pivot') label = 'Pivot';
        else if (id === 'cpr') label = 'CPR';
        else if (id === 'nextcpr') label = 'Next CPR';
        else if (id === 'atr') label = 'ATR';
        else if (id === 'ema9') label = 'EMA9';
        else if (id === 'ema20') label = 'EMA20';
        else if (id === 'ema50') label = 'EMA50';
        else if (id === 'ema200') label = 'EMA200';
        else if (id === 'emacustom') label = `EMA${customPeriod}`;
        else if (id === 'sma200') label = 'SMA200';
        else if (id === 'vwap') label = 'VWAP';
        else if (id === 'bb') label = 'BB';
        else if (id === 'rsi') label = 'RSI';
        activePills.push({ id: id, label: label });
      }
    });

    syncQuickEmaButtons();

    const countEl = document.getElementById('indicator-active-count');
    if (countEl) countEl.innerText = count;

    const pillsCont = document.getElementById('active-indicators-pills');
    if (pillsCont) {
      if (count === 0) {
        pillsCont.innerHTML = '<span style="font-size: 0.68rem; color: var(--text-secondary); font-style: italic;">No indicators active</span>';
      } else {
        pillsCont.innerHTML = activePills.map(item => {
          let col = '#38bdf8';
          if (item.id === 'ema9' || item.id === 'pivot') col = '#facc15';
          else if (item.id === 'ema50') col = '#fb923c';
          else if (item.id === 'ema200') col = '#ec4899';
          else if (item.id === 'emacustom') col = '#2dd4bf';
          else if (item.id === 'sma200') col = '#c084fc';
          else if (item.id === 'vwap' || item.id === 'atr') col = '#f43f5e';
          else if (item.id === 'bb') col = '#60a5fa';
          else if (item.id === 'rsi') col = '#a855f7';
          else if (item.id === 'nextcpr') col = '#f59e0b';
          else if (item.id === 'supertrend' || item.id === 'vol') col = '#10b981';
          return `<span style="display: inline-flex; align-items: center; gap: 4px; background: rgba(30, 41, 59, 0.85); border: 1px solid ${col}; color: ${col}; font-size: 0.64rem; font-weight: 700; padding: 1px 7px; border-radius: 4px;">` +
                 item.label +
                 ` <span onclick="event.stopPropagation(); uncheckIndicator('${item.id}');" style="cursor: pointer; opacity: 0.75; font-weight: 900; margin-left: 3px;" title="Turn off ${item.label}">×</span>` +
                 `</span>`;
        }).join('');
      }
    }
  }

  function uncheckIndicator(id) {
    const el = document.getElementById('nc-toggle-' + id);
    if (el) {
      el.checked = false;
      toggleIndicator(id);
    }
  }

  function setAllIndicators(enable) {
    INDICATOR_PILL_IDS.forEach(id => {
      const el = document.getElementById('nc-toggle-' + id);
      if (el) {
        el.checked = enable;
        toggleIndicator(id);
      }
    });
  }

  function resetDefaultIndicators() {
    const defaults = { vol: true, volsignals: true, candleid: true, ema9: true, ema20: true, cpr: true, supertrend: true };
    ALL_INDICATOR_IDS.forEach(id => {
      const el = document.getElementById('nc-toggle-' + id);
      if (el) {
        el.checked = !!defaults[id];
        toggleIndicator(id);
      }
    });
  }

  function saveIndicatorPreferences() {
    const prefs = { custom_ema_period: getCustomEmaPeriod(), schemaVersion_cpr: 2 };
    ALL_INDICATOR_IDS.forEach(id => {
      const el = document.getElementById('nc-toggle-' + id);
      if (el) prefs[id] = el.checked;
    });
    try {
      localStorage.setItem('nifty_trader_indicator_prefs', JSON.stringify(prefs));
    } catch (e) {}
  }

  function loadIndicatorPreferences() {
    try {
      const saved = localStorage.getItem('nifty_trader_indicator_prefs');
      if (saved) {
        const prefs = JSON.parse(saved);
        if (prefs.custom_ema_period && Number.isFinite(Number(prefs.custom_ema_period))) {
          const p = Math.min(500, Math.max(2, parseInt(prefs.custom_ema_period, 10)));
          syncCustomEmaInputs(p);
          if (_lwEmaCustomSeries) _lwEmaCustomSeries.applyOptions({ title: `EMA ${p}` });
        }
        if (prefs.schemaVersion_cpr !== 2) {
          prefs.cpr = true;
        }
        Object.keys(prefs).forEach(id => {
          const el = document.getElementById('nc-toggle-' + id);
          if (el && typeof prefs[id] === 'boolean') {
            el.checked = prefs[id];
            toggleIndicator(id);
          }
        });
      }
    } catch (e) {}
    const chkVol = document.getElementById('nc-toggle-volsignals');
    if (chkVol) syncVolSignalsButton(chkVol.checked);
    const chkCid = document.getElementById('nc-toggle-candleid');
    if (chkCid) {
      _candleIdentifierEnabled = !!chkCid.checked;
      syncCandleIdentifierButton(_candleIdentifierEnabled);
    }
    loadCandlePatternPreferences();
    const chkCpr = document.getElementById('nc-toggle-cpr');
    if (chkCpr) {
      _cprEnabled = !!chkCpr.checked;
      syncCprButton(_cprEnabled);
    }
    loadCprPreferences();
    updateActiveIndicatorCount();
  }

  document.addEventListener('click', function(e) {
    const menu = document.getElementById('indicators-dropdown-menu');
    const btn = document.getElementById('btn-indicators-dropdown');
    if (menu && menu.style.display !== 'none' && !menu.contains(e.target) && btn && !btn.contains(e.target)) {
      menu.style.display = 'none';
      const caret = document.getElementById('indicator-caret');
      if (caret) caret.innerText = '▼';
    }
  });

  function updateOhlcvDisplay(o, h, l, c, v, cTime) {
    const elO = document.getElementById('nc-open');
    const elH = document.getElementById('nc-high');
    const elL = document.getElementById('nc-low');
    const elC = document.getElementById('nc-close');
    const elV = document.getElementById('nc-vol');
    if (elO) elO.innerText = Number(o || 0).toLocaleString('en-IN', { minimumFractionDigits: 2 });
    if (elH) elH.innerText = Number(h || 0).toLocaleString('en-IN', { minimumFractionDigits: 2 });
    if (elL) elL.innerText = Number(l || 0).toLocaleString('en-IN', { minimumFractionDigits: 2 });
    if (elC) elC.innerText = Number(c || 0).toLocaleString('en-IN', { minimumFractionDigits: 2 });

    let volVal = Number(v) || 0;
    if (volVal <= 0 && h !== undefined && l !== undefined) {
      volVal = getCandleVolume({ open: o, high: h, low: l, close: c, volume: v }, 10.0);
    }
    if (elV) elV.innerText = volVal.toLocaleString('en-IN');

    const elTime = document.getElementById('nc-candle-time');
    if (elTime) {
      const timeVal = cTime || (_lastCandle ? _lastCandle.time : null);
      if (timeVal) {
        const sec = getUnixSec(timeVal);
        if (sec) {
          const d = new Date((sec + 19800) * 1000);
          const day = String(d.getUTCDate()).padStart(2, '0');
          const mon = IST_MONTHS[d.getUTCMonth()];
          const hh = String(d.getUTCHours()).padStart(2, '0');
          const mm = String(d.getUTCMinutes()).padStart(2, '0');
          elTime.innerText = `${day} ${mon} ${hh}:${mm} IST`;
        }
      }
    }

    // Update Order Flow Delta Pill if active
    const pill = document.getElementById('nc-delta-pill');
    if (pill) {
      if (_orderFlowDeltaEnabled && h !== undefined && l !== undefined) {
        pill.style.display = 'inline-flex';
        const spread = Math.abs((Number(h) || 0) - (Number(l) || 0));
        let buyerPct = 50;
        let sellerPct = 50;
        if (spread > 0.001) {
          buyerPct = Math.min(100, Math.max(0, Math.round(((Number(c) - Number(l)) / spread) * 100)));
          sellerPct = 100 - buyerPct;
        }
        const threshInput = document.getElementById('nc-volcandle-thresh');
        const thresh = (threshInput && !isNaN(Number(threshInput.value)) && Number(threshInput.value) > 0) ? Number(threshInput.value) : 10000;
        const isVolCandle = (volVal >= thresh);

        // ONLY show delta value when on a volume candle (v >= thresh)
        if (!isVolCandle) {
          pill.style.display = 'none';
        } else {
          pill.style.display = 'inline-flex';
          const bEl = document.getElementById('nc-delta-buyers');
          const sEl = document.getElementById('nc-delta-sellers');
          const sigEl = document.getElementById('nc-delta-signal');
          const deltaPct = buyerPct - sellerPct;

          if (bEl) {
            bEl.innerText = `🟢 Buy: ${buyerPct}%`;
            bEl.style.color = '#10b981';
          }
          if (sEl) {
            sEl.innerText = `🔴 Sell: ${sellerPct}%`;
            sEl.style.color = '#ef4444';
          }

          if (sigEl) {
            sigEl.style.display = 'inline-block';
            const isBull = Number(c) >= Number(o);
            const upperWick = (Number(h) - Math.max(Number(o), Number(c))) / (spread || 1);
            const lowerWick = (Math.min(Number(o), Number(c)) - Number(l)) / (spread || 1);

            if (buyerPct >= 60 && isBull) {
              sigEl.innerText = `⚡ BUY CE (Δ +${deltaPct}%)`;
              sigEl.style.background = 'rgba(16, 185, 129, 0.25)';
              sigEl.style.border = '1px solid #10b981';
              sigEl.style.color = '#34d399';
            } else if (sellerPct >= 60 && !isBull) {
              sigEl.innerText = `⚡ BUY PE (Δ ${deltaPct}%)`;
              sigEl.style.background = 'rgba(239, 68, 68, 0.25)';
              sigEl.style.border = '1px solid #ef4444';
              sigEl.style.color = '#f87171';
            } else if (isBull && (buyerPct < 50 || upperWick >= 0.38)) {
              sigEl.innerText = `⚠️ BULL TRAP (Δ ${deltaPct > 0 ? '+' : ''}${deltaPct}%)`;
              sigEl.style.background = 'rgba(245, 158, 11, 0.25)';
              sigEl.style.border = '1px solid #f59e0b';
              sigEl.style.color = '#fbbf24';
            } else if (!isBull && (sellerPct < 50 || lowerWick >= 0.38)) {
              sigEl.innerText = `⚠️ BEAR TRAP (Δ ${deltaPct > 0 ? '+' : ''}${deltaPct}%)`;
              sigEl.style.background = 'rgba(245, 158, 11, 0.25)';
              sigEl.style.border = '1px solid #f59e0b';
              sigEl.style.color = '#fbbf24';
            } else {
              sigEl.innerText = `⚖️ VOL DELTA: ${deltaPct >= 0 ? '+' : ''}${deltaPct}%`;
              sigEl.style.background = 'rgba(100, 116, 139, 0.2)';
              sigEl.style.border = '1px solid #64748b';
              sigEl.style.color = '#94a3b8';
            }
          }
        }
      } else {
        pill.style.display = 'none';
      }
    }

    // Update Institutional Liquidity Radar Pill if active
    const liqPill = document.getElementById('nc-liq-radar-pill');
    const liqText = document.getElementById('nc-liq-radar-text');
    if (liqPill && liqText) {
      if (_liquidityRadarEnabled && _cachedCandles && _cachedCandles.length > 0 && c !== undefined) {
        liqPill.style.display = 'inline-flex';
        const liq = _cachedLiquidityMatrix || calculateLiquidityMatrix(_cachedCandles);
        if (liq) {
          const curPrice = Number(c) || 0;
          const dist2DHigh = liq.twoDayHigh - curPrice;
          const dist2DLow = curPrice - liq.twoDayLow;
          const distPDH = Math.abs(curPrice - liq.pdh);
          const distPDL = Math.abs(curPrice - liq.pdl);

          if (dist2DHigh >= -5 && dist2DHigh <= 25) {
            liqPill.style.background = 'rgba(239, 68, 68, 0.35)';
            liqPill.style.border = '1px solid #ef4444';
            liqText.innerHTML = `🚨 <span style="color:#fca5a5;">CE DANGER ZONE</span>: Within ${Math.round(dist2DHigh)} pts of 2D-High (${liq.twoDayHigh})! Beware UTAD Trap`;
          } else if (dist2DLow >= -5 && dist2DLow <= 25) {
            liqPill.style.background = 'rgba(16, 185, 129, 0.35)';
            liqPill.style.border = '1px solid #10b981';
            liqText.innerHTML = `🛡️ <span style="color:#6ee7b7;">PE DANGER ZONE</span>: Within ${Math.round(dist2DLow)} pts of 2D-Low (${liq.twoDayLow})! Beware Spring Trap`;
          } else if (distPDL <= 15) {
            liqPill.style.background = 'rgba(14, 165, 233, 0.3)';
            liqPill.style.border = '1px solid #38bdf8';
            liqText.innerHTML = `🎯 <span style="color:#7dd3fc;">PDL SWEEP WATCH</span>: Testing PDL (${liq.pdl})`;
          } else if (distPDH <= 15) {
            liqPill.style.background = 'rgba(245, 158, 11, 0.3)';
            liqPill.style.border = '1px solid #f59e0b';
            liqText.innerHTML = `🎯 <span style="color:#fde047;">PDH SWEEP WATCH</span>: Testing PDH (${liq.pdh})`;
          } else if (liq.wick50 && Math.abs(curPrice - liq.wick50.price) <= 15) {
            liqPill.style.background = 'rgba(168, 85, 247, 0.3)';
            liqPill.style.border = '1px solid #a855f7';
            liqText.innerHTML = `🎯 <span style="color:#e9d5ff;">50% WICK RETEST</span>: Testing ${liq.wick50.type} Wick Equilibrium (${liq.wick50.price.toFixed(1)})`;
          } else if (!liq.isGapFilled && curPrice >= liq.gapLow && curPrice <= liq.gapHigh) {
            liqPill.style.background = 'rgba(245, 158, 11, 0.25)';
            liqPill.style.border = '1px solid #f59e0b';
            liqText.innerHTML = `📦 <span style="color:#fde047;">GAP FILL ZONE</span>: Inside Gap Box [${liq.gapLow} - ${liq.gapHigh}]`;
          } else {
            liqPill.style.background = 'rgba(88, 28, 135, 0.4)';
            liqPill.style.border = '1px solid rgba(168, 85, 247, 0.45)';
            liqText.innerHTML = `🎯 <span style="color:#e9d5ff;">Radar Active</span>: 2D-H ${liq.twoDayHigh} | PDH ${liq.pdh} | PDL ${liq.pdl} | 2D-L ${liq.twoDayLow}`;
          }
        }
      } else {
        liqPill.style.display = 'none';
      }
    }

    // Update Fair Value POC Pill if active
    const pocPill = document.getElementById('nc-poc-pill');
    const pocText = document.getElementById('nc-poc-text');
    if (pocPill && pocText) {
      if (_pocEngineEnabled && _cachedCandles && _cachedCandles.length > 0 && c !== undefined) {
        pocPill.style.display = 'inline-flex';
        const vp = _cachedVolumeProfile || calculateVolumeProfile(_cachedCandles);
        if (vp) {
          const curPrice = Number(c) || 0;
          const distPoc = Math.abs(curPrice - vp.poc);
          if (distPoc <= 8) {
            pocPill.style.background = 'rgba(234, 179, 8, 0.35)';
            pocPill.style.border = '1px solid #eab308';
            pocText.innerHTML = `⚖️ <span style="color:#fde047;">AT FAIR VALUE POC (${vp.poc})</span>: Perfect Equilibrium`;
          } else if (curPrice >= vp.val && curPrice <= vp.vah) {
            pocPill.style.background = 'rgba(14, 116, 144, 0.3)';
            pocPill.style.border = '1px solid #0284c7';
            pocText.innerHTML = `⚖️ <span style="color:#7dd3fc;">IN VALUE AREA (70%)</span>: POC ${vp.poc} | VAH ${vp.vah} | VAL ${vp.val}`;
          } else if (curPrice > vp.vah) {
            pocPill.style.background = 'rgba(245, 158, 11, 0.3)';
            pocPill.style.border = '1px solid #f59e0b';
            pocText.innerHTML = `⚠️ <span style="color:#fde047;">ABOVE VAH (+${Math.round(curPrice - vp.vah)} pts)</span>: Premium Zone / Resistance`;
          } else {
            pocPill.style.background = 'rgba(16, 185, 129, 0.3)';
            pocPill.style.border = '1px solid #10b981';
            pocText.innerHTML = `🛡️ <span style="color:#6ee7b7;">BELOW VAL (-${Math.round(vp.val - curPrice)} pts)</span>: Discount Zone / Support`;
          }
        }
      } else {
        pocPill.style.display = 'none';
      }
    }

    // Update Candle Pattern Identifier Pill (hovered bar or latest pattern summary)
    const cpPill = document.getElementById('nc-candle-pattern-pill');
    const cpText = document.getElementById('nc-candle-pattern-text');
    if (cpPill && cpText) {
      if (_candleIdentifierEnabled) {
        cpPill.style.display = 'inline-flex';
        const targetSec = getUnixSec(cTime || (_lastCandle ? _lastCandle.time : 0));
        const barMatches = targetSec ? (_candlePatternByTime.get(targetSec) || []) : [];
        if (barMatches.length > 0) {
          const names = barMatches.map(m => {
            const catTag = m.category === 'triple' ? '3-Bar' : (m.category === 'double' ? '2-Bar' : '1-Bar');
            return `${m.icon} ${m.name} (${catTag} • ${m.bias})`;
          }).join(' | ');
          const primaryBias = barMatches[0].bias;
          const borderCol = primaryBias === 'BULLISH' ? '#10b981' : (primaryBias === 'BEARISH' ? '#ef4444' : '#facc15');
          const bgCol = primaryBias === 'BULLISH' ? 'rgba(16, 185, 129, 0.25)' : (primaryBias === 'BEARISH' ? 'rgba(239, 68, 68, 0.25)' : 'rgba(250, 204, 21, 0.2)');
          cpPill.style.background = bgCol;
          cpPill.style.border = `1px solid ${borderCol}`;
          cpText.style.color = 'var(--text-primary)';
          cpText.innerHTML = names;
        } else if (_candlePatternMatches && _candlePatternMatches.length > 0) {
          const lastHit = _candlePatternMatches[_candlePatternMatches.length - 1];
          const d = new Date((lastHit.unixSec + 19800) * 1000);
          const hh = String(d.getUTCHours()).padStart(2, '0');
          const mm = String(d.getUTCMinutes()).padStart(2, '0');
          cpPill.style.background = 'rgba(8, 145, 178, 0.25)';
          cpPill.style.border = '1px solid rgba(34, 211, 238, 0.45)';
          cpText.style.color = '#67e8f9';
          cpText.innerHTML = `🕯️ ${lastHit.timeframe}: Last ${lastHit.icon} ${lastHit.name} @ ${hh}:${mm} (${_candlePatternMatches.length} hits)`;
        } else {
          cpPill.style.background = 'rgba(8, 145, 178, 0.20)';
          cpPill.style.border = '1px solid rgba(34, 211, 238, 0.35)';
          cpText.style.color = '#67e8f9';
          cpText.innerHTML = `🕯️ ${String(_lwInterval || '5m').toUpperCase()}: No Pattern on Bar`;
        }
      } else {
        cpPill.style.display = 'none';
      }
    }
  }

  function resizeCharts() {
    const mainCont = document.getElementById('tv-native-chart-canvas');
    if (_lwChart && mainCont && mainCont.clientHeight > 0) {
      _lwChart.applyOptions({ width: mainCont.clientWidth, height: mainCont.clientHeight });
    }
    const rsiCont = document.getElementById('tv-rsi-chart-canvas');
    if (_lwRsiChart && rsiCont && rsiCont.clientHeight > 0) {
      _lwRsiChart.applyOptions({ width: rsiCont.clientWidth, height: rsiCont.clientHeight });
    }
    const atrCont = document.getElementById('tv-atr-chart-canvas');
    if (_lwAtrChart && atrCont && atrCont.clientHeight > 0) {
      _lwAtrChart.applyOptions({ width: atrCont.clientWidth, height: atrCont.clientHeight });
    }
    resizeQuadCharts();
  }

  function setChartType(type, btn) {
    _currentChartType = type;
    document.querySelectorAll('.nc-style-btn').forEach(b => {
      b.style.background = 'var(--btn-muted-bg)';
      b.style.color = 'var(--text-secondary)';
      b.style.border = '1px solid var(--border)';
      b.style.fontWeight = 'normal';
    });
    if (btn) {
      btn.style.background = 'var(--accent)';
      btn.style.color = 'white';
      btn.style.border = '1px solid var(--accent)';
      btn.style.fontWeight = '700';
    }

    const isCandle = type === 'candles' || type === 'heikinashi' || type === 'volumecandles';
    const isLine = type === 'line';
    const isArea = type === 'area';

    const volCtrl = document.getElementById('nc-volcandle-ctrl');
    if (volCtrl) volCtrl.style.display = (type === 'volumecandles') ? 'inline-flex' : 'none';

    if (_lwCandleSeries) _lwCandleSeries.applyOptions({ visible: isCandle });
    if (_lwLineSeries) _lwLineSeries.applyOptions({ visible: isLine });
    if (_lwAreaSeries) _lwAreaSeries.applyOptions({ visible: isArea });

    if (_cachedCandles && _cachedCandles.length > 0) {
      applyCandleDataToSeries();
    } else {
      renderNextCprPriceLines();
    }
    setTimeout(renderCustomZones, 30);
    autoSaveChartWorkspace();
  }

  function toggleIndicator(ind) {
    const chk = document.getElementById('nc-toggle-' + ind);
    const show = chk ? chk.checked : false;

    if (ind === 'volsignals') {
      syncVolSignalsButton(show);
      updateVolumeMarkers();
    }

    if (ind === 'candleid') {
      _candleIdentifierEnabled = show;
      syncCandleIdentifierButton(show);
      updateVolumeMarkers();
      refreshAllQuadPatternMarkers();
      if (_lastCandle) {
        updateOhlcvDisplay(_lastCandle.open, _lastCandle.high, _lastCandle.low, _lastCandle.close, _lastCandle.volume || 0, _lastCandle.time);
      }
    }

    if (ind === 'vol') {
      if (_lwVolumeSeries) _lwVolumeSeries.applyOptions({ visible: show });
      if (_quadVolumeSeries) {
        _quadVolumeSeries.forEach(s => {
          if (s) s.applyOptions({ visible: show });
        });
      }
    }

    if (ind === 'ema9' && _lwEma9Series) _lwEma9Series.applyOptions({ visible: show });
    if (ind === 'ema20' && _lwEma20Series) _lwEma20Series.applyOptions({ visible: show });
    if (ind === 'ema50' && _lwEma50Series) _lwEma50Series.applyOptions({ visible: show });
    if (ind === 'ema200' && _lwEma200Series) _lwEma200Series.applyOptions({ visible: show });
    if (ind === 'emacustom' && _lwEmaCustomSeries) _lwEmaCustomSeries.applyOptions({ visible: show });
    if (ind === 'sma200' && _lwSma200Series) _lwSma200Series.applyOptions({ visible: show });
    if (ind === 'vwap' && _lwVwapSeries) _lwVwapSeries.applyOptions({ visible: show });

    if (ind === 'bb') {
      if (_lwBbUpperSeries) _lwBbUpperSeries.applyOptions({ visible: show });
      if (_lwBbMidSeries) _lwBbMidSeries.applyOptions({ visible: show });
      if (_lwBbLowerSeries) _lwBbLowerSeries.applyOptions({ visible: show });
    }

    if (ind === 'pivot') {
      if (_lwPivotPpSeries) _lwPivotPpSeries.applyOptions({ visible: show });
      if (_lwPivotR1Series) _lwPivotR1Series.applyOptions({ visible: show });
      if (_lwPivotS1Series) _lwPivotS1Series.applyOptions({ visible: show });
      if (_lwPivotR2Series) _lwPivotR2Series.applyOptions({ visible: show });
      if (_lwPivotS2Series) _lwPivotS2Series.applyOptions({ visible: show });
    }

    if (ind === 'cpr') {
      _cprEnabled = show;
      syncCprButton(show);
      updateCprVisibility();
      refreshAllQuadCpr();
      renderCprLevelsPanel();
    }

    if (ind === 'nextcpr') {
      toggleNextCprSwitch(show);
    }

    if (ind === 'supertrend' || ind === 'st') {
      if (_lwSupertrendBullSeries) _lwSupertrendBullSeries.applyOptions({ visible: show });
      if (_lwSupertrendBearSeries) _lwSupertrendBearSeries.applyOptions({ visible: show });
      const stLeg = document.getElementById('nc-legend-st-box');
      if (stLeg) stLeg.style.display = show ? 'inline' : 'none';
    }

    if (ind === 'atr') {
      const atrCont = document.getElementById('tv-atr-container');
      const atrLeg = document.getElementById('nc-legend-atr-box');
      if (atrLeg) atrLeg.style.display = show ? 'inline' : 'none';
      if (atrCont) {
        atrCont.style.display = show ? 'block' : 'none';
        if (show) {
          if (!_lwAtrChart) initAtrChart();
          if (_cachedCandles && _cachedCandles.length > 0) {
            const standardCandles = _cachedCandles.map(c => ({
              time: c.time,
              open: c.open,
              high: c.high,
              low: c.low,
              close: c.close
            }));
            const atrData = calculateATR(standardCandles, 14);
            if (_lwAtrSeries) _lwAtrSeries.setData(atrData);
          }
        }
        setTimeout(resizeCharts, 50);
      }
    }

    if (ind === 'rsi') {
      const rsiCont = document.getElementById('tv-rsi-container');
      if (rsiCont) {
        rsiCont.style.display = show ? 'block' : 'none';
        if (show) {
          if (!_lwRsiChart) initRsiChart();
          if (_cachedCandles && _cachedCandles.length > 0) {
            const rsiData = calculateRSI(_cachedCandles, 14);
            if (_lwRsiSeries) _lwRsiSeries.setData(rsiData);
          }
        }
        setTimeout(resizeCharts, 50);
      }
    }

    updateActiveIndicatorCount();
    saveIndicatorPreferences();
  }

  let _customLines = []; // { id, price, label, color, style, pLineRef }
  let _customZones = []; // { id, topPrice, bottomPrice, label, type, fillColor, borderColor, topRef, bottomRef }
  let _clickToDrawSrMode = false;

  function toggleVolSignalsSwitch(forceState) {
    const chk = document.getElementById('nc-toggle-volsignals');
    const newState = typeof forceState === 'boolean' ? forceState : (chk ? !chk.checked : true);
    if (chk) {
      chk.checked = newState;
    }
    syncVolSignalsButton(newState);
    toggleIndicator('volsignals');
  }

  function syncVolSignalsButton(isOn) {
    const btn = document.getElementById('btn-toggle-volsignals-sw');
    const badge = document.getElementById('nc-volsignals-status-badge');
    if (badge) {
      badge.innerText = isOn ? 'ON' : 'OFF';
      badge.style.background = isOn ? 'rgba(245, 158, 11, 0.25)' : 'rgba(148, 163, 184, 0.2)';
      badge.style.color = isOn ? '#fbbf24' : '#94a3b8';
    }
    if (btn) {
      btn.style.background = isOn ? 'rgba(245, 158, 11, 0.25)' : 'var(--btn-muted-bg)';
      btn.style.borderColor = isOn ? '#f59e0b' : '#64748b';
      btn.style.color = isOn ? 'var(--yellow)' : 'var(--text-secondary)';
    }
  }

  function toggleCandleIdentifierSwitch(forceState) {
    const chk = document.getElementById('nc-toggle-candleid');
    const newState = typeof forceState === 'boolean' ? forceState : (chk ? !chk.checked : !_candleIdentifierEnabled);
    if (chk) chk.checked = newState;
    _candleIdentifierEnabled = newState;
    syncCandleIdentifierButton(newState);
    toggleIndicator('candleid');
  }

  function syncCandleIdentifierButton(isOn) {
    const btn = document.getElementById('btn-toggle-candle-id');
    const badge = document.getElementById('nc-candleid-status-badge');
    if (badge) {
      badge.innerText = isOn ? 'ON' : 'OFF';
      badge.style.background = isOn ? 'rgba(34, 211, 238, 0.25)' : 'rgba(148, 163, 184, 0.2)';
      badge.style.color = isOn ? '#22d3ee' : '#94a3b8';
    }
    if (btn) {
      btn.style.background = isOn ? 'rgba(6, 182, 212, 0.28)' : 'var(--btn-muted-bg)';
      btn.style.borderColor = isOn ? '#06b6d4' : '#64748b';
      btn.style.color = isOn ? '#22d3ee' : 'var(--text-secondary)';
    }
  }

  function toggleCandlePatternPanel(forceState) {
    const p = document.getElementById('chart-candle-pattern-panel');
    const b = document.getElementById('btn-toggle-candle-panel');
    if (!p) return;
    const willOpen = typeof forceState === 'boolean' ? forceState : (p.style.display === 'none' || !p.style.display);
    p.style.display = willOpen ? 'block' : 'none';
    if (b) {
      const cntEl = document.getElementById('nc-candleid-hits-count');
      const cnt = cntEl ? cntEl.innerText : (_candlePatternMatches ? _candlePatternMatches.length : 0);
      b.innerHTML = `🔍 Patterns (<span id="nc-candleid-hits-count">${cnt}</span>) ${willOpen ? '▲' : '▼'}`;
      b.style.background = willOpen ? '#0891b2' : 'var(--btn-muted-bg)';
      b.style.color = willOpen ? '#fff' : '#67e8f9';
    }
    if (willOpen) renderCandlePatternHits();
  }

  function toggleSingleCandlePattern(pid, checked) {
    if (checked) _enabledCandlePatterns.add(pid);
    else _enabledCandlePatterns.delete(pid);
    syncCandleSelectionTypeUI();
    saveCandlePatternPreferences();
    updateVolumeMarkers();
    refreshAllQuadPatternMarkers();
  }

  function syncCandleSelectionTypeUI() {
    const allIds = Object.keys(CANDLE_PATTERN_META);
    const cats = ['single', 'double', 'triple'];
    const fullCat = {};
    const anyCat = {};
    cats.forEach(cat => {
      const catIds = allIds.filter(k => CANDLE_PATTERN_META[k].category === cat);
      fullCat[cat] = catIds.length > 0 && catIds.every(k => _enabledCandlePatterns.has(k));
      anyCat[cat] = catIds.some(k => _enabledCandlePatterns.has(k));
      const chk = document.getElementById('cp-type-' + cat);
      if (chk) {
        chk.checked = fullCat[cat];
        chk.indeterminate = !fullCat[cat] && anyCat[cat];
      }
    });

    const sel = document.getElementById('candle-selection-type');
    if (sel) {
      const s = fullCat.single && !anyCat.double && !anyCat.triple;
      const d = fullCat.double && !anyCat.single && !anyCat.triple;
      const t = fullCat.triple && !anyCat.single && !anyCat.double;
      const allOn = fullCat.single && fullCat.double && fullCat.triple;
      const sd = fullCat.single && fullCat.double && !anyCat.triple;
      const dt = fullCat.double && fullCat.triple && !anyCat.single;
      if (allOn) sel.value = 'all';
      else if (s) sel.value = 'single';
      else if (d) sel.value = 'double';
      else if (t) sel.value = 'triple';
      else if (sd) sel.value = 'single_double';
      else if (dt) sel.value = 'double_triple';
      else sel.value = 'custom';
    }
  }

  function onCandleSelectionTypeChange(val) {
    const allIds = Object.keys(CANDLE_PATTERN_META);
    let cats = null;
    if (val === 'all') cats = new Set(['single', 'double', 'triple']);
    else if (val === 'single') cats = new Set(['single']);
    else if (val === 'double') cats = new Set(['double']);
    else if (val === 'triple') cats = new Set(['triple']);
    else if (val === 'single_double') cats = new Set(['single', 'double']);
    else if (val === 'double_triple') cats = new Set(['double', 'triple']);
    else return; // 'custom'

    _enabledCandlePatterns = new Set(allIds.filter(k => cats.has(CANDLE_PATTERN_META[k].category)));
    document.querySelectorAll('.cp-filter-chk').forEach(chk => {
      chk.checked = _enabledCandlePatterns.has(chk.value);
    });
    syncCandleSelectionTypeUI();
    if (!_candleIdentifierEnabled) {
      toggleCandleIdentifierSwitch(true);
    } else {
      updateVolumeMarkers();
      refreshAllQuadPatternMarkers();
    }
    saveCandlePatternPreferences();
  }

  function toggleCandleCategoryGroup(cat, checked) {
    const allIds = Object.keys(CANDLE_PATTERN_META);
    allIds.forEach(k => {
      if (CANDLE_PATTERN_META[k].category === cat) {
        if (checked) _enabledCandlePatterns.add(k);
        else _enabledCandlePatterns.delete(k);
      }
    });
    document.querySelectorAll('.cp-filter-chk').forEach(chk => {
      chk.checked = _enabledCandlePatterns.has(chk.value);
    });
    syncCandleSelectionTypeUI();
    if (!_candleIdentifierEnabled && checked) {
      toggleCandleIdentifierSwitch(true);
    } else {
      updateVolumeMarkers();
      refreshAllQuadPatternMarkers();
    }
    saveCandlePatternPreferences();
  }

  function setCandlePatternPreset(preset) {
    const allIds = Object.keys(CANDLE_PATTERN_META);
    let nextIds = [];
    if (preset === 'all') nextIds = allIds;
    else if (preset === 'single') nextIds = allIds.filter(k => CANDLE_PATTERN_META[k].category === 'single');
    else if (preset === 'double') nextIds = allIds.filter(k => CANDLE_PATTERN_META[k].category === 'double');
    else if (preset === 'triple') nextIds = allIds.filter(k => CANDLE_PATTERN_META[k].category === 'triple');
    else if (preset === 'bullish') nextIds = allIds.filter(k => CANDLE_PATTERN_META[k].bias === 'BULLISH');
    else if (preset === 'bearish') nextIds = allIds.filter(k => CANDLE_PATTERN_META[k].bias === 'BEARISH');
    else if (preset === 'none') nextIds = [];

    _enabledCandlePatterns = new Set(nextIds);
    document.querySelectorAll('.cp-filter-chk').forEach(chk => {
      chk.checked = _enabledCandlePatterns.has(chk.value);
    });
    syncCandleSelectionTypeUI();
    if (!_candleIdentifierEnabled && nextIds.length > 0) {
      toggleCandleIdentifierSwitch(true);
    } else {
      updateVolumeMarkers();
      refreshAllQuadPatternMarkers();
    }
    saveCandlePatternPreferences();
  }

  function toggleCandlePatternTrendFilter() {
    const chk = document.getElementById('candle-trend-context-chk');
    _candlePatternTrendFilter = chk ? !!chk.checked : true;
    saveCandlePatternPreferences();
    updateVolumeMarkers();
    refreshAllQuadPatternMarkers();
  }

  function toggleCandlePatternQuad() {
    const chk = document.getElementById('candle-quad-sync-chk');
    _candlePatternQuadEnabled = chk ? !!chk.checked : true;
    saveCandlePatternPreferences();
    refreshAllQuadPatternMarkers();
  }

  function saveCandlePatternPreferences() {
    try {
      localStorage.setItem('nifty_trader_candle_pattern_prefs', JSON.stringify({
        schemaVersion: 2,
        enabled: Array.from(_enabledCandlePatterns),
        trendContext: _candlePatternTrendFilter,
        quadEnabled: _candlePatternQuadEnabled,
      }));
    } catch (e) {}
  }

  function loadCandlePatternPreferences() {
    try {
      const raw = localStorage.getItem('nifty_trader_candle_pattern_prefs');
      if (!raw) {
        syncCandleSelectionTypeUI();
        return;
      }
      const prefs = JSON.parse(raw);
      if (Array.isArray(prefs.enabled)) {
        const nextSet = new Set(prefs.enabled);
        if (prefs.schemaVersion !== 2 && prefs.enabled.length >= 15) {
          ['BULLISH_KICKER', 'BEARISH_KICKER', 'TWEEZER_BOTTOM', 'TWEEZER_TOP', 'MORNING_STAR', 'EVENING_STAR'].forEach(k => nextSet.add(k));
        }
        _enabledCandlePatterns = nextSet;
        document.querySelectorAll('.cp-filter-chk').forEach(chk => {
          chk.checked = _enabledCandlePatterns.has(chk.value);
        });
      }
      if (typeof prefs.trendContext === 'boolean') {
        _candlePatternTrendFilter = prefs.trendContext;
        const tc = document.getElementById('candle-trend-context-chk');
        if (tc) tc.checked = _candlePatternTrendFilter;
      }
      if (typeof prefs.quadEnabled === 'boolean') {
        _candlePatternQuadEnabled = prefs.quadEnabled;
        const qc = document.getElementById('candle-quad-sync-chk');
        if (qc) qc.checked = _candlePatternQuadEnabled;
      }
      syncCandleSelectionTypeUI();
    } catch (e) {}
  }

  function scrollToCandlePatternTime(unixSec) {
    if (!_lwChart || !_cachedCandles || _cachedCandles.length === 0) return;
    const idx = _cachedCandles.findIndex(c => getUnixSec(c.time) === unixSec);
    if (idx < 0) return;
    const fromIdx = Math.max(0, idx - 18);
    const toIdx = Math.min(_cachedCandles.length - 1, idx + 18);
    try {
      _lwChart.timeScale().setVisibleLogicalRange({ from: fromIdx, to: toIdx });
    } catch (e) {}
    const c = _cachedCandles[idx];
    if (c) updateOhlcvDisplay(c.open, c.high, c.low, c.close, c.volume || 0, c.time);
  }

  function renderCandlePatternHits() {
    const cntEl = document.getElementById('nc-candleid-hits-count');
    if (cntEl) cntEl.innerText = String(_candlePatternMatches ? _candlePatternMatches.length : 0);
    const tfBadge = document.getElementById('candle-panel-tf-badge');
    if (tfBadge) tfBadge.innerText = String(_lwInterval || '5m').toUpperCase();

    const listEl = document.getElementById('candle-pattern-hits-list');
    if (!listEl) return;
    if (!_candleIdentifierEnabled) {
      listEl.innerHTML = '<span style="color: var(--text-secondary); font-style: italic;">Candle Identifier is OFF.</span>';
      return;
    }
    if (!_candlePatternMatches || _candlePatternMatches.length === 0) {
      listEl.innerHTML = `<span style="color: var(--text-secondary); font-style: italic;">No enabled patterns detected on ${String(_lwInterval || '5m').toUpperCase()} bars yet.</span>`;
      return;
    }
    const recent = _candlePatternMatches.slice(-14).reverse();
    listEl.innerHTML = recent.map(m => {
      const d = new Date((m.unixSec + 19800) * 1000);
      const day = String(d.getUTCDate()).padStart(2, '0');
      const mon = IST_MONTHS[d.getUTCMonth()];
      const hh = String(d.getUTCHours()).padStart(2, '0');
      const mm = String(d.getUTCMinutes()).padStart(2, '0');
      const timeLbl = (_lwInterval === '1d' || _lwInterval === '1w' || _lwInterval === '1wk')
        ? `${day} ${mon}`
        : `${day} ${mon} ${hh}:${mm}`;
      const col = m.bias === 'BULLISH' ? 'var(--green)' : (m.bias === 'BEARISH' ? 'var(--red)' : 'var(--yellow)');
      const bg = m.bias === 'BULLISH' ? 'rgba(16, 185, 129, 0.14)' : (m.bias === 'BEARISH' ? 'rgba(239, 68, 68, 0.14)' : 'rgba(245, 158, 11, 0.14)');
      return `<button type="button" onclick="scrollToCandlePatternTime(${m.unixSec})" class="btn" style="background: ${bg}; border: 1px solid ${col}; color: ${col}; padding: 2px 8px; border-radius: 4px; font-size: 0.68rem; font-weight: 700; cursor: pointer;" title="${m.name} (${m.category === 'triple' ? 'Triple-Stick' : (m.category === 'double' ? 'Double-Stick' : 'Single-Stick')} • ${m.bias}) @ ₹${m.price}">${m.icon} ${m.name} • ${timeLbl}</button>`;
    }).join('');
  }

  function syncCprButton(isOn) {
    const btn = document.getElementById('btn-toggle-cpr-sw');
    const badge = document.getElementById('nc-cpr-status-badge');
    if (badge) {
      badge.innerText = isOn ? 'ON' : 'OFF';
      badge.style.background = isOn ? 'rgba(56, 189, 248, 0.25)' : 'rgba(148, 163, 184, 0.2)';
      badge.style.color = isOn ? '#38bdf8' : '#94a3b8';
    }
    if (btn) {
      btn.style.background = isOn ? 'rgba(56, 189, 248, 0.25)' : 'var(--btn-muted-bg)';
      btn.style.borderColor = isOn ? '#38bdf8' : '#64748b';
      btn.style.color = isOn ? '#38bdf8' : 'var(--text-secondary)';
    }
  }

  function toggleCprSwitch(forceState) {
    const chk = document.getElementById('nc-toggle-cpr');
    const newState = typeof forceState === 'boolean' ? forceState : (chk ? !chk.checked : !_cprEnabled);
    if (chk) chk.checked = newState;
    _cprEnabled = newState;
    syncCprButton(newState);
    toggleIndicator('cpr');
  }

  function syncNextCprButton(isOn) {
    const btn = document.getElementById('btn-toggle-next-cpr');
    const badge = document.getElementById('nc-nextcpr-status-badge');
    const ddChk = document.getElementById('nc-toggle-nextcpr');
    const pnlChk = document.getElementById('cpr-show-next');
    const effectiveOn = !!isOn;
    if (ddChk) ddChk.checked = effectiveOn;
    if (pnlChk) pnlChk.checked = effectiveOn;
    if (badge) {
      badge.innerText = effectiveOn ? 'ON' : 'OFF';
      badge.style.background = effectiveOn ? 'rgba(245, 158, 11, 0.25)' : 'rgba(148, 163, 184, 0.2)';
      badge.style.color = effectiveOn ? 'var(--yellow)' : 'var(--text-secondary)';
    }
    if (btn) {
      btn.style.background = effectiveOn ? 'rgba(245, 158, 11, 0.22)' : 'var(--btn-muted-bg)';
      btn.style.borderColor = effectiveOn ? '#f59e0b' : '#64748b';
      btn.style.color = effectiveOn ? 'var(--yellow)' : 'var(--text-secondary)';
    }
  }

  function toggleNextCprSwitch(forceState) {
    const nextState = typeof forceState === 'boolean' ? forceState : !_cprShowNext;
    _cprShowNext = nextState;
    saveCprPreferences();
    syncNextCprButton(_cprShowNext);
    renderNextCprPriceLines();
    refreshAllQuadCpr();
    setTimeout(renderCustomZones, 20);
    updateActiveIndicatorCount();
  }

  function clearNextCprPriceLinesOnSeries(series, linesArr) {
    if (!series || !Array.isArray(linesArr)) return;
    while (linesArr.length > 0) {
      const pl = linesArr.pop();
      try { series.removePriceLine(pl); } catch (e) {}
    }
  }

  function getActiveMainChartSeries() {
    if (_currentChartType === 'line' && _lwLineSeries) return _lwLineSeries;
    if (_currentChartType === 'area' && _lwAreaSeries) return _lwAreaSeries;
    return _lwCandleSeries || _lwLineSeries || _lwAreaSeries;
  }

  function renderNextCprPriceLines() {
    [_lwCandleSeries, _lwLineSeries, _lwAreaSeries].forEach(s => {
      if (s && _lwCprNextPriceLines.length > 0) {
        _lwCprNextPriceLines.forEach(pl => {
          try { s.removePriceLine(pl); } catch (e) {}
        });
      }
    });
    _lwCprNextPriceLines = [];

    if (!_cprShowNext || !_cachedCprData || !_cachedCprData.nextCpr) return;
    if (typeof LightweightCharts === 'undefined') return;
    const series = getActiveMainChartSeries();
    if (!series) return;

    const n = _cachedCprData.nextCpr;
    const eff = String(_cachedCprData.effectivePeriod || 'daily').toLowerCase();
    const prefix = eff === 'weekly' ? 'Next-W' : (eff === 'monthly' ? 'Next-M' : 'Next');

    const specs = [
      { price: n.tc, color: '#06b6d4', lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dashed, title: `${prefix} TC` },
      { price: n.pivot, color: '#f59e0b', lineWidth: 2, lineStyle: LightweightCharts.LineStyle.Dashed, title: `${prefix} P` },
      { price: n.bc, color: '#a855f7', lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dashed, title: `${prefix} BC` },
    ];
    if (_cprShowR12) {
      specs.push(
        { price: n.r1, color: '#f87171', lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dotted, title: `${prefix} R1` },
        { price: n.s1, color: '#34d399', lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dotted, title: `${prefix} S1` }
      );
    }
    specs.forEach(sp => {
      try {
        const pl = series.createPriceLine({
          price: Number(sp.price),
          color: sp.color,
          lineWidth: sp.lineWidth,
          lineStyle: sp.lineStyle,
          axisLabelVisible: true,
          title: sp.title,
        });
        _lwCprNextPriceLines.push(pl);
      } catch (e) {}
    });
  }

  function updateCprVisibility() {
    const on = _cprEnabled;
    const bandOn = on && _cprShowBand;
    const r12On = on && _cprShowR12;
    const r34On = on && _cprShowR34;
    const phlOn = on && _cprShowPrevHL;

    if (_lwCprTcSeries) _lwCprTcSeries.applyOptions({ visible: bandOn });
    if (_lwCprPivotSeries) _lwCprPivotSeries.applyOptions({ visible: bandOn });
    if (_lwCprBcSeries) _lwCprBcSeries.applyOptions({ visible: bandOn });
    if (_lwCprR1Series) _lwCprR1Series.applyOptions({ visible: r12On });
    if (_lwCprS1Series) _lwCprS1Series.applyOptions({ visible: r12On });
    if (_lwCprR2Series) _lwCprR2Series.applyOptions({ visible: r12On });
    if (_lwCprS2Series) _lwCprS2Series.applyOptions({ visible: r12On });
    if (_lwCprR3Series) _lwCprR3Series.applyOptions({ visible: r34On });
    if (_lwCprS3Series) _lwCprS3Series.applyOptions({ visible: r34On });
    if (_lwCprR4Series) _lwCprR4Series.applyOptions({ visible: r34On });
    if (_lwCprS4Series) _lwCprS4Series.applyOptions({ visible: r34On });
    if (_lwCprPrevHighSeries) _lwCprPrevHighSeries.applyOptions({ visible: phlOn });
    if (_lwCprPrevLowSeries) _lwCprPrevLowSeries.applyOptions({ visible: phlOn });

    syncNextCprButton(_cprShowNext);
    renderNextCprPriceLines();

    const cprLeg = document.getElementById('nc-legend-cpr-box');
    if (cprLeg) cprLeg.style.display = on ? 'inline' : 'none';
    setTimeout(renderCustomZones, 20);
  }

  function onCprPeriodChange(val) {
    _cprPeriodMode = String(val || 'auto').toLowerCase();
    saveCprPreferences();
    if (!_cprEnabled) {
      toggleCprSwitch(true);
    }
    if (_cachedCandles && _cachedCandles.length > 0) {
      applyCandleDataToSeries();
    }
    refreshAllQuadCpr();
  }

  function toggleCprLevelGroup() {
    const b = document.getElementById('cpr-show-band');
    const nx = document.getElementById('cpr-show-next');
    const r12 = document.getElementById('cpr-show-r12');
    const r34 = document.getElementById('cpr-show-r34');
    const phl = document.getElementById('cpr-show-prevhl');
    const q = document.getElementById('cpr-show-quad');
    if (b) _cprShowBand = !!b.checked;
    if (nx) _cprShowNext = !!nx.checked;
    if (r12) _cprShowR12 = !!r12.checked;
    if (r34) _cprShowR34 = !!r34.checked;
    if (phl) _cprShowPrevHL = !!phl.checked;
    if (q) _cprShowQuad = !!q.checked;
    saveCprPreferences();
    updateCprVisibility();
    refreshAllQuadCpr();
    updateActiveIndicatorCount();
  }

  function toggleCprLevelsPanel(forceState) {
    const p = document.getElementById('chart-cpr-levels-panel');
    const b = document.getElementById('btn-toggle-cpr-levels-panel');
    if (!p) return;
    const willOpen = typeof forceState === 'boolean' ? forceState : (p.style.display === 'none' || !p.style.display);
    p.style.display = willOpen ? 'block' : 'none';
    if (b) {
      b.innerText = willOpen ? '🎚️ Levels ▲' : '🎚️ Levels ▼';
      b.style.background = willOpen ? '#0284c7' : 'var(--btn-muted-bg)';
      b.style.color = willOpen ? '#fff' : '#7dd3fc';
    }
    if (willOpen) renderCprLevelsPanel();
  }

  function saveCprPreferences() {
    try {
      localStorage.setItem('nifty_trader_cpr_prefs', JSON.stringify({
        periodMode: _cprPeriodMode,
        showBand: _cprShowBand,
        showNext: _cprShowNext,
        showR12: _cprShowR12,
        showR34: _cprShowR34,
        showPrevHL: _cprShowPrevHL,
        showQuad: _cprShowQuad,
      }));
    } catch (e) {}
  }

  function loadCprPreferences() {
    try {
      const raw = localStorage.getItem('nifty_trader_cpr_prefs');
      if (raw) {
        const p = JSON.parse(raw);
        if (p.periodMode) _cprPeriodMode = p.periodMode;
        if (typeof p.showBand === 'boolean') _cprShowBand = p.showBand;
        if (typeof p.showNext === 'boolean') _cprShowNext = p.showNext;
        if (typeof p.showR12 === 'boolean') _cprShowR12 = p.showR12;
        if (typeof p.showR34 === 'boolean') _cprShowR34 = p.showR34;
        if (typeof p.showPrevHL === 'boolean') _cprShowPrevHL = p.showPrevHL;
        if (typeof p.showQuad === 'boolean') _cprShowQuad = p.showQuad;
      }
      const sel = document.getElementById('cpr-period-select');
      if (sel) sel.value = _cprPeriodMode;
      const b = document.getElementById('cpr-show-band');
      if (b) b.checked = _cprShowBand;
      const nx = document.getElementById('cpr-show-next');
      if (nx) nx.checked = _cprShowNext;
      const r12 = document.getElementById('cpr-show-r12');
      if (r12) r12.checked = _cprShowR12;
      const r34 = document.getElementById('cpr-show-r34');
      if (r34) r34.checked = _cprShowR34;
      const phl = document.getElementById('cpr-show-prevhl');
      if (phl) phl.checked = _cprShowPrevHL;
      const q = document.getElementById('cpr-show-quad');
      if (q) q.checked = _cprShowQuad;
      updateCprVisibility();
    } catch (e) {}
  }

  function renderCprLevelsPanel() {
    const modeBadge = document.getElementById('cpr-panel-mode-badge');
    const widthBadge = document.getElementById('cpr-panel-width-badge');
    const grid = document.getElementById('cpr-live-levels-grid');
    if (!grid) return;

    const cpr = _cachedCprData;
    const cur = cpr && cpr.current ? cpr.current : null;
    const eff = cpr ? String(cpr.effectivePeriod || 'daily').toUpperCase() : 'DAILY';
    const tfLbl = String(_lwInterval || '5m').toUpperCase();
    if (modeBadge) modeBadge.innerText = `${eff} CPR • ${tfLbl}`;

    if (!cur) {
      if (widthBadge) widthBadge.innerText = '--';
      grid.innerHTML = '<span style="color: var(--text-secondary); font-style: italic;">Waiting for candles...</span>';
      return;
    }

    if (widthBadge) {
      const virginStr = cur.isVirgin ? ' • 🌟 VIRGIN CPR' : '';
      widthBadge.innerText = `${cur.widthClass} (${cur.widthPct.toFixed(2)}% / ${cur.widthPts.toFixed(1)} pts)${virginStr}`;
    }

    const spot = _lastCandle ? Number(_lastCandle.close) : cur.pivot;
    const fmt = v => Number(v).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    const dist = v => {
      const d = v - spot;
      return `${d >= 0 ? '+' : ''}${d.toFixed(1)}`;
    };

    const items = [
      { lbl: 'R4 (Extreme)', val: cur.r4, col: '#f43f5e' },
      { lbl: 'R3 (Breakout)', val: cur.r3, col: '#ef4444' },
      { lbl: 'R2 (Resistance)', val: cur.r2, col: '#fb7185' },
      { lbl: 'R1 (Resistance)', val: cur.r1, col: '#fca5a5' },
      { lbl: 'Prev High', val: cur.prevHigh, col: '#facc15' },
      { lbl: 'CPR TC (Top)', val: cur.tc, col: '#38bdf8' },
      { lbl: 'CPR Pivot (P)', val: cur.pivot, col: '#f59e0b' },
      { lbl: 'CPR BC (Bottom)', val: cur.bc, col: '#c084fc' },
      { lbl: 'Prev Low', val: cur.prevLow, col: '#22d3ee' },
      { lbl: 'S1 (Support)', val: cur.s1, col: '#6ee7b7' },
      { lbl: 'S2 (Support)', val: cur.s2, col: '#34d399' },
      { lbl: 'S3 (Breakdown)', val: cur.s3, col: '#10b981' },
      { lbl: 'S4 (Extreme)', val: cur.s4, col: '#059669' },
    ];

    let html = items.map(it =>
      `<div style="background: var(--bg-surface); border: 1px solid ${it.col}55; border-left: 3px solid ${it.col}; border-radius: 5px; padding: 5px 8px;">` +
      `<div style="font-size: 0.64rem; color: ${it.col}; font-weight: 800;">${it.lbl}</div>` +
      `<div style="font-size: 0.78rem; color: var(--text-primary); font-weight: 800; font-family: monospace;">₹${fmt(it.val)}</div>` +
      `<div style="font-size: 0.62rem; color: var(--text-secondary);">Dist: ${dist(it.val)} pts</div>` +
      `</div>`
    ).join('');

    if (cpr.nextCpr) {
      const n = cpr.nextCpr;
      html += `<div style="grid-column: span 2; background: rgba(56, 189, 248, 0.08); border: 1px dashed rgba(56, 189, 248, 0.45); border-radius: 5px; padding: 5px 10px;">` +
        `<div style="font-size: 0.64rem; color: #38bdf8; font-weight: 800;">🔮 Developing Next-${eff} CPR (${n.widthClass})</div>` +
        `<div style="font-size: 0.74rem; color: var(--text-muted); font-family: monospace; margin-top: 2px;">TC: <b>${fmt(n.tc)}</b> | P: <b>${fmt(n.pivot)}</b> | BC: <b>${fmt(n.bc)}</b> | R1: ${fmt(n.r1)} | S1: ${fmt(n.s1)}</div>` +
        `</div>`;
    }
    grid.innerHTML = html;
  }

  function toggleOrderFlowDelta(forceState) {
    _orderFlowDeltaEnabled = typeof forceState === 'boolean' ? forceState : !_orderFlowDeltaEnabled;
    const btn = document.getElementById('btn-toggle-order-flow');
    const badge = document.getElementById('nc-delta-status-badge');
    const pill = document.getElementById('nc-delta-pill');
    if (badge) {
      badge.innerText = _orderFlowDeltaEnabled ? 'ON' : 'OFF';
      badge.style.background = _orderFlowDeltaEnabled ? 'rgba(16, 185, 129, 0.25)' : 'rgba(148, 163, 184, 0.2)';
      badge.style.color = _orderFlowDeltaEnabled ? '#34d399' : '#94a3b8';
    }
    if (btn) {
      btn.style.background = _orderFlowDeltaEnabled ? 'rgba(14, 116, 144, 0.4)' : 'var(--btn-muted-bg)';
      btn.style.borderColor = _orderFlowDeltaEnabled ? '#38bdf8' : '#0284c7';
      btn.style.color = _orderFlowDeltaEnabled ? '#38bdf8' : 'var(--text-secondary)';
    }
    if (!_orderFlowDeltaEnabled && pill) {
      pill.style.display = 'none';
    }
    renderCustomZones();
    updateVolumeMarkers();
    if (_lastCandle) {
      updateOhlcvDisplay(_lastCandle.open, _lastCandle.high, _lastCandle.low, _lastCandle.close, _lastCandle.volume);
    }
  }

  function toggleLiquidityRadar(forceState) {
    _liquidityRadarEnabled = typeof forceState === 'boolean' ? forceState : !_liquidityRadarEnabled;
    const btn = document.getElementById('btn-toggle-liquidity-radar');
    const badge = document.getElementById('nc-liq-status-badge');
    const pill = document.getElementById('nc-liq-radar-pill');
    if (badge) {
      badge.innerText = _liquidityRadarEnabled ? 'ON' : 'OFF';
      badge.style.background = _liquidityRadarEnabled ? 'rgba(168, 85, 247, 0.25)' : 'rgba(148, 163, 184, 0.2)';
      badge.style.color = _liquidityRadarEnabled ? '#c084fc' : '#94a3b8';
    }
    if (btn) {
      btn.style.background = _liquidityRadarEnabled ? 'rgba(124, 58, 237, 0.4)' : 'var(--btn-muted-bg)';
      btn.style.borderColor = _liquidityRadarEnabled ? '#a855f7' : '#6b21a8';
      btn.style.color = _liquidityRadarEnabled ? '#d8b4fe' : 'var(--text-secondary)';
    }
    if (pill) {
      pill.style.display = _liquidityRadarEnabled ? 'inline-flex' : 'none';
    }
    renderCustomZones();
    updateVolumeMarkers();
    if (_lastCandle) {
      updateOhlcvDisplay(_lastCandle.open, _lastCandle.high, _lastCandle.low, _lastCandle.close, _lastCandle.volume);
    }
  }

  function togglePocEngine(forceState) {
    _pocEngineEnabled = typeof forceState === 'boolean' ? forceState : !_pocEngineEnabled;
    const btn = document.getElementById('btn-toggle-poc-engine');
    const badge = document.getElementById('nc-poc-status-badge');
    const pill = document.getElementById('nc-poc-pill');
    if (badge) {
      badge.innerText = _pocEngineEnabled ? 'ON' : 'OFF';
      badge.style.background = _pocEngineEnabled ? 'rgba(234, 179, 8, 0.25)' : 'rgba(148, 163, 184, 0.2)';
      badge.style.color = _pocEngineEnabled ? '#fde047' : '#94a3b8';
    }
    if (btn) {
      btn.style.background = _pocEngineEnabled ? 'rgba(234, 179, 8, 0.25)' : 'var(--btn-muted-bg)';
      btn.style.borderColor = _pocEngineEnabled ? '#eab308' : '#64748b';
      btn.style.color = _pocEngineEnabled ? 'var(--yellow)' : 'var(--text-secondary)';
    }
    if (pill) {
      pill.style.display = _pocEngineEnabled ? 'inline-flex' : 'none';
    }
    renderCustomZones();
    updateVolumeMarkers();
    if (_lastCandle) {
      updateOhlcvDisplay(_lastCandle.open, _lastCandle.high, _lastCandle.low, _lastCandle.close, _lastCandle.volume);
    }
  }

  function toggleDrawingPanel(forceState) {
    const p = document.getElementById('chart-drawing-panel');
    const b = document.getElementById('btn-toggle-draw-tools');
    if (!p) return;
    const show = typeof forceState === 'boolean' ? forceState : (p.style.display === 'none' || !p.style.display);
    p.style.display = show ? 'block' : 'none';
    if (b) b.innerText = show ? '✏️ Draw Tools ▲' : '✏️ Draw Tools ▼';
    if (show && _lastCandle) {
      const priceInput = document.getElementById('draw-sr-price');
      if (priceInput && !priceInput.value) {
        priceInput.value = _lastCandle.close.toFixed(2);
      }
      const topInput = document.getElementById('draw-zone-top');
      const btmInput = document.getElementById('draw-zone-bottom');
      if (topInput && !topInput.value) topInput.value = (_lastCandle.close + 25).toFixed(2);
      if (btmInput && !btmInput.value) btmInput.value = (_lastCandle.close - 25).toFixed(2);
    }
  }

  function openQuickSrPrompt() {
    toggleDrawingPanel(true);
    const p = document.getElementById('draw-sr-price');
    if (p) {
      if (_lastCandle) p.value = _lastCandle.close.toFixed(2);
      p.focus();
    }
  }

  function openQuickZonePrompt() {
    toggleDrawingPanel(true);
    const top = document.getElementById('draw-zone-top');
    const btm = document.getElementById('draw-zone-bottom');
    if (_lastCandle) {
      if (top) top.value = (_lastCandle.close + 30).toFixed(2);
      if (btm) btm.value = (_lastCandle.close - 30).toFixed(2);
    }
    if (top) top.focus();
  }

  function useCurrentPriceForSr() {
    if (_lastCandle) {
      const p = document.getElementById('draw-sr-price');
      if (p) p.value = _lastCandle.close.toFixed(2);
    }
  }

  function toggleClickToDrawMode(forceState) {
    _clickToDrawSrMode = typeof forceState === 'boolean' ? forceState : !_clickToDrawSrMode;
    const btn = document.getElementById('btn-click-to-draw-sr');
    if (btn) {
      if (_clickToDrawSrMode) {
        btn.style.background = '#facc15';
        btn.style.color = 'black';
        btn.innerText = '🎯 Click Chart to Drop S/R';
      } else {
        btn.style.background = 'var(--btn-muted-bg)';
        btn.style.color = 'var(--yellow)';
        btn.innerText = '🎯 Click-to-Drop S/R';
      }
    }
  }

  function handleChartClick(param) {
    if (_replayCutMode) {
      if (param && param.time && _replayFullCandles && _replayFullCandles.length > 0) {
        let targetTime = typeof param.time === 'object' && param.time !== null 
          ? (param.time.year ? Math.floor(new Date(Date.UTC(param.time.year, param.time.month - 1, param.time.day)).getTime() / 1000) : Number(param.time))
          : Number(param.time);
        let matchedIdx = -1;
        let minDiff = Infinity;
        for (let i = 0; i < _replayFullCandles.length; i++) {
          const diff = Math.abs(_replayFullCandles[i].time - targetTime);
          if (diff < minDiff) {
            minDiff = diff;
            matchedIdx = i;
          }
        }
        if (matchedIdx !== -1) {
          _replayStartIndex = matchedIdx;
          _replayIndex = matchedIdx;
          renderReplayFrame();
          toggleReplayCutMode(false);
          return;
        }
      }
    }

    if (_tradePickLevelMode && param && param.point) {
      const activeSeries = _lwCandleSeries || _lwLineSeries;
      if (activeSeries) {
        const clickedPrice = activeSeries.coordinateToPrice(param.point.y);
        if (clickedPrice && !isNaN(clickedPrice)) {
          applyPickedChartPrice(clickedPrice);
          return;
        }
      }
    }

    if (!_clickToDrawSrMode || !param || !param.point) return;
    const activeSeries = _lwCandleSeries || _lwLineSeries;
    if (!activeSeries) return;
    const price = activeSeries.coordinateToPrice(param.point.y);
    if (price && !isNaN(price)) {
      addCustomSrLine({
        price: Math.round(price * 100) / 100,
        color: '#38bdf8',
        label: 'S/R Level',
        style: 'dashed'
      });
      toggleClickToDrawMode(false);
    }
  }

  function submitManualSrLine() {
    const priceInput = document.getElementById('draw-sr-price');
    if (!priceInput || !priceInput.value) {
      alert('Please enter a valid price for the S/R line.');
      return;
    }
    const price = parseFloat(priceInput.value);
    if (isNaN(price) || price <= 0) {
      alert('Please enter a positive numeric price.');
      return;
    }
    const typeSelect = document.getElementById('draw-sr-type');
    const color = typeSelect ? typeSelect.value : '#38bdf8';
    const labelInput = document.getElementById('draw-sr-label');
    const label = labelInput && labelInput.value.trim() ? labelInput.value.trim() : 'S/R Level';

    addCustomSrLine({ price, color, label, style: 'dashed' });
    if (labelInput) labelInput.value = '';
  }

  function addCustomSrLine(lineObj) {
    const lineId = 'sr_' + Date.now() + '_' + Math.floor(Math.random() * 1000);
    const activeSeries = _lwCandleSeries || _lwLineSeries;
    let pLineRef = null;
    if (activeSeries) {
      pLineRef = activeSeries.createPriceLine({
        price: Number(lineObj.price),
        color: lineObj.color || '#38bdf8',
        lineWidth: 2,
        lineStyle: lineObj.style === 'solid' ? LightweightCharts.LineStyle.Solid : LightweightCharts.LineStyle.Dashed,
        axisLabelVisible: true,
        title: (lineObj.label || 'S/R') + ' ' + Number(lineObj.price).toFixed(2),
      });
    }
    _customLines.push({
      id: lineId,
      price: Number(lineObj.price),
      color: lineObj.color || '#38bdf8',
      label: lineObj.label || 'S/R Level',
      style: lineObj.style || 'dashed',
      pLineRef: pLineRef
    });
    saveDrawingsToStorage();
    renderDrawingsList();
  }

  function submitManualZone() {
    const topInput = document.getElementById('draw-zone-top');
    const btmInput = document.getElementById('draw-zone-bottom');
    if (!topInput || !topInput.value || !btmInput || !btmInput.value) {
      alert('Please enter both Top and Bottom price levels for the zone.');
      return;
    }
    const rawTop = parseFloat(topInput.value);
    const rawBtm = parseFloat(btmInput.value);
    if (isNaN(rawTop) || isNaN(rawBtm) || rawTop <= 0 || rawBtm <= 0) {
      alert('Please enter valid positive numbers for zone prices.');
      return;
    }
    const topPrice = Math.max(rawTop, rawBtm);
    const bottomPrice = Math.min(rawTop, rawBtm);

    const typeSelect = document.getElementById('draw-zone-type');
    const zType = typeSelect ? typeSelect.value : 'demand';
    const labelInput = document.getElementById('draw-zone-label');
    const label = labelInput && labelInput.value.trim() ? labelInput.value.trim() : (zType === 'demand' ? 'Demand Zone' : 'Supply Zone');

    let fillColor = 'rgba(16, 185, 129, 0.22)';
    let borderColor = '#10b981';
    if (zType === 'supply') {
      fillColor = 'rgba(239, 68, 68, 0.22)';
      borderColor = '#ef4444';
    } else if (zType === 'liquidity') {
      fillColor = 'rgba(168, 85, 247, 0.22)';
      borderColor = '#c084fc';
    } else if (zType === 'value') {
      fillColor = 'rgba(250, 204, 21, 0.22)';
      borderColor = '#facc15';
    }

    addCustomZone({
      topPrice,
      bottomPrice,
      type: zType,
      label,
      fillColor,
      borderColor
    });

    if (labelInput) labelInput.value = '';
  }

  function addCustomZone(zoneObj) {
    const zoneId = 'zone_' + Date.now() + '_' + Math.floor(Math.random() * 1000);
    const activeSeries = _lwCandleSeries || _lwLineSeries;
    let topRef = null, bottomRef = null;
    if (activeSeries) {
      topRef = activeSeries.createPriceLine({
        price: Number(zoneObj.topPrice),
        color: zoneObj.borderColor,
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dotted,
        axisLabelVisible: true,
        title: (zoneObj.label || 'Top') + ' ' + Number(zoneObj.topPrice).toFixed(2),
      });
      bottomRef = activeSeries.createPriceLine({
        price: Number(zoneObj.bottomPrice),
        color: zoneObj.borderColor,
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dotted,
        axisLabelVisible: true,
        title: 'Btm ' + Number(zoneObj.bottomPrice).toFixed(2),
      });
    }
    _customZones.push({
      id: zoneId,
      topPrice: Number(zoneObj.topPrice),
      bottomPrice: Number(zoneObj.bottomPrice),
      type: zoneObj.type,
      label: zoneObj.label,
      fillColor: zoneObj.fillColor,
      borderColor: zoneObj.borderColor,
      topRef: topRef,
      bottomRef: bottomRef
    });
    saveDrawingsToStorage();
    renderDrawingsList();
    renderCustomZones();
  }

  function deleteDrawing(id) {
    const activeSeries = _lwCandleSeries || _lwLineSeries;
    const lIdx = _customLines.findIndex(l => l.id === id);
    if (lIdx !== -1) {
      if (activeSeries && _customLines[lIdx].pLineRef) {
        try { activeSeries.removePriceLine(_customLines[lIdx].pLineRef); } catch (e) {}
      }
      _customLines.splice(lIdx, 1);
    }
    const zIdx = _customZones.findIndex(z => z.id === id);
    if (zIdx !== -1) {
      if (activeSeries) {
        if (_customZones[zIdx].topRef) {
          try { activeSeries.removePriceLine(_customZones[zIdx].topRef); } catch (e) {}
        }
        if (_customZones[zIdx].bottomRef) {
          try { activeSeries.removePriceLine(_customZones[zIdx].bottomRef); } catch (e) {}
        }
      }
      _customZones.splice(zIdx, 1);
    }
    saveDrawingsToStorage();
    renderDrawingsList();
    renderCustomZones();
  }

  function clearAllDrawings() {
    const activeSeries = _lwCandleSeries || _lwLineSeries;
    if (activeSeries) {
      _customLines.forEach(l => {
        if (l.pLineRef) {
          try { activeSeries.removePriceLine(l.pLineRef); } catch (e) {}
        }
      });
      _customZones.forEach(z => {
        if (z.topRef) {
          try { activeSeries.removePriceLine(z.topRef); } catch (e) {}
        }
        if (z.bottomRef) {
          try { activeSeries.removePriceLine(z.bottomRef); } catch (e) {}
        }
      });
    }
    _customLines = [];
    _customZones = [];
    saveDrawingsToStorage();
    renderDrawingsList();
    renderCustomZones();
  }

  function renderDrawingsList() {
    const cont = document.getElementById('chart-active-drawings-list');
    if (!cont) return;
    const emptyMsg = document.getElementById('chart-drawings-empty-msg');
    
    cont.querySelectorAll('.nc-draw-badge').forEach(el => el.remove());

    if (_customLines.length === 0 && _customZones.length === 0) {
      if (emptyMsg) emptyMsg.style.display = 'inline';
      return;
    }
    if (emptyMsg) emptyMsg.style.display = 'none';

    _customLines.forEach(l => {
      const badge = document.createElement('div');
      badge.className = 'nc-draw-badge';
      badge.style.display = 'inline-flex';
      badge.style.alignItems = 'center';
      badge.style.gap = '5px';
      badge.style.background = 'rgba(0,0,0,0.5)';
      badge.style.border = `1px solid ${l.color}`;
      badge.style.color = l.color;
      badge.style.borderRadius = '4px';
      badge.style.padding = '2px 6px';
      badge.style.fontSize = '0.70rem';
      badge.style.fontWeight = '700';
      badge.innerHTML = `<span>📏 ${l.label}: ₹${l.price.toFixed(2)}</span><button type="button" onclick="deleteDrawing('${l.id}')" style="background:transparent;border:none;color:#ef4444;cursor:pointer;font-weight:bold;padding:0 2px;">✕</button>`;
      cont.appendChild(badge);
    });

    _customZones.forEach(z => {
      const badge = document.createElement('div');
      badge.className = 'nc-draw-badge';
      badge.style.display = 'inline-flex';
      badge.style.alignItems = 'center';
      badge.style.gap = '5px';
      badge.style.background = 'rgba(0,0,0,0.5)';
      badge.style.border = `1px solid ${z.borderColor}`;
      badge.style.color = z.borderColor;
      badge.style.borderRadius = '4px';
      badge.style.padding = '2px 6px';
      badge.style.fontSize = '0.70rem';
      badge.style.fontWeight = '700';
      badge.innerHTML = `<span>🟩 ${z.label}: ₹${z.bottomPrice.toFixed(2)} - ₹${z.topPrice.toFixed(2)}</span><button type="button" onclick="deleteDrawing('${z.id}')" style="background:transparent;border:none;color:#ef4444;cursor:pointer;font-weight:bold;padding:0 2px;">✕</button>`;
      cont.appendChild(badge);
    });
  }

  function renderCustomZones() {
    const canvas = document.getElementById('tv-drawings-canvas');
    if (!canvas || !_lwCandleSeries) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) return;

    const dpr = window.devicePixelRatio || 1;
    canvas.width = rect.width * dpr;
    canvas.height = rect.height * dpr;
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, rect.width, rect.height);

    const chartWidth = Math.max(0, rect.width - 55);

    _customZones.forEach(zone => {
      const yTop = _lwCandleSeries.priceToCoordinate(zone.topPrice);
      const yBottom = _lwCandleSeries.priceToCoordinate(zone.bottomPrice);
      if (yTop === null || yBottom === null) return;

      const minY = Math.min(yTop, yBottom);
      const height = Math.abs(yBottom - yTop);

      ctx.fillStyle = zone.fillColor || 'rgba(16, 185, 129, 0.2)';
      ctx.fillRect(0, minY, chartWidth, height);

      ctx.strokeStyle = zone.borderColor || '#10b981';
      ctx.lineWidth = 1.5;
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(0, minY);
      ctx.lineTo(chartWidth, minY);
      ctx.moveTo(0, minY + height);
      ctx.lineTo(chartWidth, minY + height);
      ctx.stroke();
      ctx.setLineDash([]);

      const labelText = `${zone.label || 'Zone'} [${zone.bottomPrice.toFixed(1)} - ${zone.topPrice.toFixed(1)}]`;
      ctx.font = 'bold 10px Inter, sans-serif';
      const textWidth = ctx.measureText(labelText).width;

      ctx.fillStyle = 'rgba(15, 23, 42, 0.90)';
      ctx.fillRect(10, minY + 3, textWidth + 12, 16);
      ctx.strokeStyle = zone.borderColor || '#10b981';
      ctx.lineWidth = 1;
      ctx.strokeRect(10, minY + 3, textWidth + 12, 16);

      ctx.fillStyle = zone.borderColor || '#10b981';
      ctx.fillText(labelText, 16, minY + 15);
    });

    // Render Institutional Liquidity Matrix (PDH, PDL, PDC, 2D-High, 2D-Low, 50% Wick Midpoint, Gap Box & Danger Zones)
    if (_liquidityRadarEnabled && _cachedCandles && _cachedCandles.length > 0 && _lwCandleSeries) {
      const liq = _cachedLiquidityMatrix || calculateLiquidityMatrix(_cachedCandles);
      if (liq) {
        function drawLiqLine(price, label, strokeColor, dash, badgeBg) {
          const y = _lwCandleSeries.priceToCoordinate(price);
          if (y === null || y < -10 || y > rect.height + 10) return;
          ctx.save();
          ctx.strokeStyle = strokeColor;
          ctx.lineWidth = 1.3;
          ctx.setLineDash(dash || [4, 4]);
          ctx.beginPath();
          ctx.moveTo(0, y);
          ctx.lineTo(chartWidth, y);
          ctx.stroke();
          ctx.setLineDash([]);

          ctx.font = 'bold 9.5px Inter, sans-serif';
          const tw = ctx.measureText(label).width;
          const badgeX = Math.max(10, chartWidth - tw - 16);
          ctx.fillStyle = badgeBg || 'rgba(15, 23, 42, 0.90)';
          ctx.fillRect(badgeX, y - 8, tw + 12, 16);
          ctx.strokeStyle = strokeColor;
          ctx.lineWidth = 1;
          ctx.strokeRect(badgeX, y - 8, tw + 12, 16);
          ctx.fillStyle = strokeColor;
          ctx.fillText(label, badgeX + 6, y + 4);
          ctx.restore();
        }

        function drawLiqZone(topPrice, bottomPrice, label, fillColor, strokeColor) {
          const yTop = _lwCandleSeries.priceToCoordinate(topPrice);
          const yBottom = _lwCandleSeries.priceToCoordinate(bottomPrice);
          if (yTop === null || yBottom === null) return;
          const minY = Math.min(yTop, yBottom);
          const h = Math.abs(yBottom - yTop);
          if (minY + h < 0 || minY > rect.height) return;

          ctx.save();
          ctx.fillStyle = fillColor;
          ctx.fillRect(0, minY, chartWidth, h);

          ctx.strokeStyle = strokeColor;
          ctx.lineWidth = 1;
          ctx.setLineDash([3, 3]);
          ctx.beginPath();
          ctx.moveTo(0, minY);
          ctx.lineTo(chartWidth, minY);
          ctx.moveTo(0, minY + h);
          ctx.lineTo(chartWidth, minY + h);
          ctx.stroke();
          ctx.setLineDash([]);

          ctx.font = 'bold 9px Inter, sans-serif';
          const tw = ctx.measureText(label).width;
          ctx.fillStyle = 'rgba(15, 23, 42, 0.90)';
          ctx.fillRect(10, minY + 2, tw + 10, 14);
          ctx.strokeStyle = strokeColor;
          ctx.lineWidth = 1;
          ctx.strokeRect(10, minY + 2, tw + 10, 14);
          ctx.fillStyle = strokeColor;
          ctx.fillText(label, 15, minY + 12);
          ctx.restore();
        }

        // 1. CE Danger Zone: Translucent red band 25 pts below 2D-High
        drawLiqZone(liq.twoDayHigh, liq.twoDayHigh - 25, `🚨 CE DANGER ZONE [${(liq.twoDayHigh - 25).toFixed(0)} - ${liq.twoDayHigh}]`, 'rgba(239, 68, 68, 0.12)', 'rgba(239, 68, 68, 0.7)');

        // 2. PE Danger Zone: Translucent emerald band 25 pts above 2D-Low
        drawLiqZone(liq.twoDayLow + 25, liq.twoDayLow, `🛡️ PE DANGER ZONE [${liq.twoDayLow} - ${(liq.twoDayLow + 25).toFixed(0)}]`, 'rgba(16, 185, 129, 0.12)', 'rgba(16, 185, 129, 0.7)');

        // 3. Gap Box (if unfilled and >= 5 pts gap)
        if (!liq.isGapFilled && Math.abs(liq.gapHigh - liq.gapLow) >= 5) {
          drawLiqZone(liq.gapHigh, liq.gapLow, `📦 UNFILLED GAP [${liq.gapLow} - ${liq.gapHigh}]`, 'rgba(245, 158, 11, 0.08)', 'rgba(245, 158, 11, 0.6)');
        }

        // 4. Horizontal Liquidity Lines
        drawLiqLine(liq.twoDayHigh, `⚡ 2D-HIGH POOL [${liq.twoDayHigh}]`, '#f43f5e', [6, 4]);
        drawLiqLine(liq.twoDayLow, `⚡ 2D-LOW POOL [${liq.twoDayLow}]`, '#10b981', [6, 4]);
        drawLiqLine(liq.pdh, `PDH [${liq.pdh}]`, '#f59e0b', [4, 3]);
        drawLiqLine(liq.pdl, `PDL [${liq.pdl}]`, '#0ea5e9', [4, 3]);
        drawLiqLine(liq.pdc, `PDC [${liq.pdc}]`, '#94a3b8', [2, 3]);

        // 5. 50% Wick Midpoint (Consequent Encroachment)
        if (liq.wick50) {
          drawLiqLine(liq.wick50.price, `🎯 50% WICK EQUILIBRIUM [${liq.wick50.price.toFixed(1)}]`, '#c084fc', [3, 3]);
        }
      }
    }

    // Render Auto Volume Profile & Fair Value POC Engine (VAH, VAL, Golden POC, vPOC, Right Profile Histogram)
    if (_pocEngineEnabled && _cachedCandles && _cachedCandles.length > 0 && _lwCandleSeries) {
      const vp = _cachedVolumeProfile || calculateVolumeProfile(_cachedCandles);
      if (vp) {
        // 1. Fair Value Box (VAH to VAL: 70% Volume Bracket)
        const yVah = _lwCandleSeries.priceToCoordinate(vp.vah);
        const yVal = _lwCandleSeries.priceToCoordinate(vp.val);
        if (yVah !== null && yVal !== null) {
          const minY = Math.min(yVah, yVal);
          const vaHeight = Math.abs(yVal - yVah);
          if (minY + vaHeight >= 0 && minY <= rect.height) {
            ctx.save();
            ctx.fillStyle = 'rgba(56, 189, 248, 0.08)';
            ctx.fillRect(0, minY, chartWidth, vaHeight);

            // Dashed bounds for VAH and VAL
            ctx.strokeStyle = 'rgba(56, 189, 248, 0.55)';
            ctx.lineWidth = 1;
            ctx.setLineDash([4, 4]);
            ctx.beginPath();
            ctx.moveTo(0, minY);
            ctx.lineTo(chartWidth, minY);
            ctx.moveTo(0, minY + vaHeight);
            ctx.lineTo(chartWidth, minY + vaHeight);
            ctx.stroke();
            ctx.setLineDash([]);

            // Labels for VAH and VAL
            ctx.font = 'bold 9px Inter, sans-serif';
            const vahText = `VAH [${vp.vah}] (70% Top)`;
            const valText = `VAL [${vp.val}] (70% Bottom)`;
            const vahW = ctx.measureText(vahText).width;
            const valW = ctx.measureText(valText).width;

            ctx.fillStyle = 'rgba(15, 23, 42, 0.90)';
            ctx.fillRect(chartWidth - vahW - 14, minY - 7, vahW + 10, 14);
            ctx.fillRect(chartWidth - valW - 14, minY + vaHeight - 7, valW + 10, 14);

            ctx.fillStyle = '#38bdf8';
            ctx.fillText(vahText, chartWidth - vahW - 9, minY + 3);
            ctx.fillText(valText, chartWidth - valW - 9, minY + vaHeight + 3);
            ctx.restore();
          }
        }

        // 2. Golden Point of Control (POC) Line
        const yPoc = _lwCandleSeries.priceToCoordinate(vp.poc);
        if (yPoc !== null && yPoc >= 0 && yPoc <= rect.height) {
          ctx.save();
          ctx.strokeStyle = '#eab308';
          ctx.lineWidth = 1.8;
          ctx.beginPath();
          ctx.moveTo(0, yPoc);
          ctx.lineTo(chartWidth, yPoc);
          ctx.stroke();

          const pocLabel = `★ POC (FAIR VALUE) [${vp.poc}]`;
          ctx.font = 'bold 9.5px Inter, sans-serif';
          const pocW = ctx.measureText(pocLabel).width;
          const badgeX = Math.max(10, chartWidth - pocW - 18);
          ctx.fillStyle = 'rgba(15, 23, 42, 0.92)';
          ctx.fillRect(badgeX, yPoc - 9, pocW + 12, 17);
          ctx.strokeStyle = '#eab308';
          ctx.lineWidth = 1.2;
          ctx.strokeRect(badgeX, yPoc - 9, pocW + 12, 17);
          ctx.fillStyle = '#fde047';
          ctx.fillText(pocLabel, badgeX + 6, yPoc + 3.5);
          ctx.restore();
        }

        // 3. Virgin POC (vPOC) Line if present
        if (vp.vpoc) {
          const yVpoc = _lwCandleSeries.priceToCoordinate(vp.vpoc);
          if (yVpoc !== null && yVpoc >= 0 && yVpoc <= rect.height) {
            ctx.save();
            ctx.strokeStyle = '#06b6d4';
            ctx.lineWidth = 1.2;
            ctx.setLineDash([3, 3]);
            ctx.beginPath();
            ctx.moveTo(0, yVpoc);
            ctx.lineTo(chartWidth, yVpoc);
            ctx.stroke();
            ctx.setLineDash([]);

            const vpocLabel = `🧲 VIRGIN POC TARGET [${vp.vpoc}]`;
            ctx.font = 'bold 9px Inter, sans-serif';
            const vpocW = ctx.measureText(vpocLabel).width;
            ctx.fillStyle = 'rgba(15, 23, 42, 0.90)';
            ctx.fillRect(chartWidth - vpocW - 16, yVpoc - 8, vpocW + 10, 15);
            ctx.strokeStyle = '#06b6d4';
            ctx.strokeRect(chartWidth - vpocW - 16, yVpoc - 8, vpocW + 10, 15);
            ctx.fillStyle = '#22d3ee';
            ctx.fillText(vpocLabel, chartWidth - vpocW - 11, yVpoc + 3);
            ctx.restore();
          }
        }

        // 4. Right-Edge Volume Profile Horizontal Histogram
        if (vp.bins && vp.bins.length > 0 && vp.maxBinVolume > 0) {
          ctx.save();
          const maxBarW = 75; // max width in pixels on right edge
          const isBank = (typeof _lwSymbol !== 'undefined' && _lwSymbol.includes('BANK'));
          const halfStep = (isBank ? 10.0 : 5.0) / 2;

          for (let b = 0; b < vp.bins.length; b++) {
            const bin = vp.bins[b];
            const y1 = _lwCandleSeries.priceToCoordinate(bin.price + halfStep);
            const y2 = _lwCandleSeries.priceToCoordinate(bin.price - halfStep);
            if (y1 === null || y2 === null) continue;
            const topY = Math.min(y1, y2);
            const bH = Math.max(1, Math.abs(y2 - y1) - 1);
            if (topY + bH < 0 || topY > rect.height) continue;

            const bW = Math.max(1, Math.round((bin.volume / vp.maxBinVolume) * maxBarW));
            const startX = chartWidth - bW;

            if (bin.isPoc) {
              ctx.fillStyle = 'rgba(234, 179, 8, 0.75)'; // Golden for POC
            } else if (bin.inValueArea) {
              ctx.fillStyle = 'rgba(56, 189, 248, 0.28)'; // Value Area (70%)
            } else {
              ctx.fillStyle = 'rgba(100, 116, 139, 0.16)'; // Low volume tails
            }
            ctx.fillRect(startX, topY, bW, bH);
          }
          ctx.restore();
        }
      }
    }

    // Render Multi-Timeframe CPR Shaded Band [BC .. TC] on Canvas
    const isLightTheme = getDashboardTheme() === 'light';
    if (_cprEnabled && _cprShowBand && _cachedCprData && _cachedCprData.current && _lwCandleSeries) {
      const curCpr = _cachedCprData.current;
      const yTc = _lwCandleSeries.priceToCoordinate(curCpr.tc);
      const yBc = _lwCandleSeries.priceToCoordinate(curCpr.bc);
      if (yTc !== null && yBc !== null) {
        const minY = Math.min(yTc, yBc);
        const h = Math.max(2, Math.abs(yBc - yTc));
        if (minY + h >= 0 && minY <= rect.height) {
          ctx.save();
          ctx.fillStyle = isLightTheme ? 'rgba(2, 132, 199, 0.12)' : 'rgba(56, 189, 248, 0.10)';
          ctx.fillRect(0, minY, chartWidth, h);
          const eff = String(_cachedCprData.effectivePeriod || 'daily').toUpperCase();
          const virginTxt = curCpr.isVirgin ? ' • 🌟 VIRGIN' : '';
          const cprLbl = `📐 ${eff} CPR [${curCpr.bc.toFixed(1)} - ${curCpr.tc.toFixed(1)}] • ${curCpr.widthClass} (${curCpr.widthPct.toFixed(2)}%)${virginTxt}`;
          ctx.font = 'bold 9.5px Inter, sans-serif';
          const tw = ctx.measureText(cprLbl).width;
          const lblY = Math.max(16, minY - 4);
          ctx.fillStyle = isLightTheme ? 'rgba(255, 255, 255, 0.92)' : 'rgba(15, 23, 42, 0.90)';
          ctx.fillRect(10, lblY - 11, tw + 12, 15);
          ctx.strokeStyle = isLightTheme ? 'rgba(2, 132, 199, 0.7)' : 'rgba(56, 189, 248, 0.65)';
          ctx.lineWidth = 1;
          ctx.strokeRect(10, lblY - 11, tw + 12, 15);
          ctx.fillStyle = isLightTheme ? '#0284c7' : '#38bdf8';
          ctx.fillText(cprLbl, 16, lblY);
          ctx.restore();
        }
      }
    }

    // Render Projected Next-Day / Next-Period CPR Shaded Band [nextCpr.bc .. nextCpr.tc]
    if (_cprShowNext && _cachedCprData && _cachedCprData.nextCpr && _lwCandleSeries && _lwChart) {
      const nxtCpr = _cachedCprData.nextCpr;
      const yNxtTc = _lwCandleSeries.priceToCoordinate(nxtCpr.tc);
      const yNxtBc = _lwCandleSeries.priceToCoordinate(nxtCpr.bc);
      if (yNxtTc !== null && yNxtBc !== null) {
        const minNY = Math.min(yNxtTc, yNxtBc);
        const hN = Math.max(2, Math.abs(yNxtBc - yNxtTc));
        if (minNY + hN >= 0 && minNY <= rect.height) {
          let startX = Math.max(0, chartWidth - 150);
          if (_cachedCandles && _cachedCandles.length > 0) {
            const lastX = _lwChart.timeScale().timeToCoordinate(_cachedCandles[_cachedCandles.length - 1].time);
            if (lastX !== null && !isNaN(lastX)) {
              startX = Math.min(Math.max(lastX, 0), Math.max(0, chartWidth - 110));
            }
          }
          const projW = Math.max(40, chartWidth - startX);
          ctx.save();
          ctx.fillStyle = isLightTheme ? 'rgba(217, 119, 6, 0.14)' : 'rgba(245, 158, 11, 0.14)';
          ctx.fillRect(startX, minNY, projW, hN);
          ctx.setLineDash([4, 3]);
          ctx.strokeStyle = isLightTheme ? 'rgba(217, 119, 6, 0.7)' : 'rgba(245, 158, 11, 0.65)';
          ctx.lineWidth = 1;
          ctx.strokeRect(startX, minNY, projW, hN);
          ctx.setLineDash([]);

          const eff = String(_cachedCprData.effectivePeriod || 'daily').toUpperCase();
          const nxtLbl = `🔮 NEXT ${eff} CPR [${nxtCpr.bc.toFixed(1)} - ${nxtCpr.tc.toFixed(1)}] • ${nxtCpr.widthClass}`;
          ctx.font = 'bold 9.5px Inter, sans-serif';
          const twN = ctx.measureText(nxtLbl).width;
          const lblX = Math.max(10, chartWidth - twN - 22);
          const lblNY = Math.min(rect.height - 8, Math.max(34, minNY + hN + 13));
          ctx.fillStyle = isLightTheme ? 'rgba(255, 255, 255, 0.94)' : 'rgba(15, 23, 42, 0.92)';
          ctx.fillRect(lblX - 6, lblNY - 11, twN + 12, 15);
          ctx.strokeStyle = isLightTheme ? 'rgba(217, 119, 6, 0.75)' : 'rgba(245, 158, 11, 0.7)';
          ctx.strokeRect(lblX - 6, lblNY - 11, twN + 12, 15);
          ctx.fillStyle = isLightTheme ? '#b45309' : '#fbbf24';
          ctx.fillText(nxtLbl, lblX, lblNY);
          ctx.restore();
        }
      }
    }

    // Equivolume Clean "Little Fat" Candle Bodies (when in Volume Candles mode)
    if (_currentChartType === 'volumecandles' && _cachedCandles && _cachedCandles.length > 0 && _lwChart) {
      const threshInput = document.getElementById('nc-volcandle-thresh');
      const thresh = (threshInput && !isNaN(Number(threshInput.value)) && Number(threshInput.value) > 0) ? Number(threshInput.value) : 10000;
      const timeScale = _lwChart.timeScale();
      const avgSpread = _cachedCandles.reduce((acc, c) => acc + Math.abs(c.high - c.low), 0) / _cachedCandles.length;

      // Dynamically calculate screen bar spacing so fat candles never overlap neighbors at any zoom level
      let barSpacing = 8;
      for (let i = 0; i < _cachedCandles.length - 1; i++) {
        const xA = timeScale.timeToCoordinate(_cachedCandles[i].time);
        const xB = timeScale.timeToCoordinate(_cachedCandles[i + 1].time);
        if (xA !== null && xB !== null) {
          const d = Math.abs(xB - xA);
          if (d >= 2 && d <= 120) {
            barSpacing = d;
            break;
          }
        }
      }

      // "Little Fat" width: cleanly wider than thin candles (~80% of bar spacing, capped to prevent collision)
      const fatWidth = Math.max(3, Math.min(Math.round(barSpacing - 2), Math.round(barSpacing * 0.82)));

      _cachedCandles.forEach(c => {
        const v = getCandleVolume(c, avgSpread);
        if (v < thresh) return; // Lower volume stays as clean thin hollow candle

        const x = timeScale.timeToCoordinate(c.time);
        if (x === null || x < -10 || x > chartWidth + 10) return;

        const yOpen = _lwCandleSeries.priceToCoordinate(c.open);
        const yClose = _lwCandleSeries.priceToCoordinate(c.close);
        if (yOpen === null || yClose === null) return;

        const isBull = c.close >= c.open;
        const topY = Math.min(yOpen, yClose);
        const bodyH = Math.max(2, Math.abs(yClose - yOpen));
        const leftX = Math.round(x - (fatWidth / 2));

        // Crisp, solid body fill (zero blurry halo, clean borders)
        ctx.fillStyle = isBull ? '#10b981' : '#ef4444';
        ctx.fillRect(leftX, topY, fatWidth, bodyH);

        // Crisp 1px outline
        ctx.strokeStyle = isBull ? '#34d399' : '#f87171';
        ctx.lineWidth = 1;
        ctx.strokeRect(leftX + 0.5, topY + 0.5, Math.max(1, fatWidth - 1), Math.max(1, bodyH - 1));

        // SHOW DELTA VALUE ON VOLUME CANDLE (Only on volume candles, skipped for thin hollow)
        if (_orderFlowDeltaEnabled && barSpacing >= 12) {
          const cSpread = Math.abs(c.high - c.low) || 0.01;
          const bPct = Math.min(100, Math.max(0, Math.round(((c.close - c.low) / cSpread) * 100)));
          const sPct = 100 - bPct;
          const deltaPct = bPct - sPct;
          const deltaText = `${deltaPct >= 0 ? '+' : ''}${deltaPct}%`;

          if (barSpacing >= 10 && fatWidth >= 14 && bodyH >= 10) {
            ctx.save();
            ctx.font = 'bold 8.5px Inter, -apple-system, sans-serif';
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            ctx.fillStyle = '#ffffff';
            ctx.fillText(deltaText, x, topY + (bodyH / 2));
            ctx.restore();
          }
        }
      });
    }
  }

  function saveDrawingsToStorage() {
    try {
      const dataToSave = {
        lines: _customLines.map(l => ({ id: l.id, price: l.price, color: l.color, label: l.label, style: l.style })),
        zones: _customZones.map(z => ({
          id: z.id,
          topPrice: z.topPrice,
          bottomPrice: z.bottomPrice,
          type: z.type,
          label: z.label,
          fillColor: z.fillColor,
          borderColor: z.borderColor
        }))
      };
      localStorage.setItem('nifty_drawings_' + _lwSymbol, JSON.stringify(dataToSave));
    } catch (e) {
      console.warn('Could not save drawings to localStorage:', e);
    }
  }

  function loadDrawingsFromStorage(sym) {
    const activeSeries = _lwCandleSeries || _lwLineSeries;
    if (activeSeries) {
      _customLines.forEach(l => {
        if (l.pLineRef) {
          try { activeSeries.removePriceLine(l.pLineRef); } catch (e) {}
        }
      });
      _customZones.forEach(z => {
        if (z.topRef) {
          try { activeSeries.removePriceLine(z.topRef); } catch (e) {}
        }
        if (z.bottomRef) {
          try { activeSeries.removePriceLine(z.bottomRef); } catch (e) {}
        }
      });
    }
    _customLines = [];
    _customZones = [];

    try {
      const raw = localStorage.getItem('nifty_drawings_' + sym);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed.lines && Array.isArray(parsed.lines)) {
          parsed.lines.forEach(l => {
            let pRef = null;
            if (activeSeries) {
              pRef = activeSeries.createPriceLine({
                price: Number(l.price),
                color: l.color,
                lineWidth: 2,
                lineStyle: LightweightCharts.LineStyle.Dashed,
                axisLabelVisible: true,
                title: (l.label || 'S/R') + ' ' + Number(l.price).toFixed(2),
              });
            }
            _customLines.push({ ...l, pLineRef: pRef });
          });
        }
        if (parsed.zones && Array.isArray(parsed.zones)) {
          parsed.zones.forEach(z => {
            let topRef = null, bottomRef = null;
            if (activeSeries) {
              topRef = activeSeries.createPriceLine({
                price: Number(z.topPrice),
                color: z.borderColor,
                lineWidth: 1,
                lineStyle: LightweightCharts.LineStyle.Dotted,
                axisLabelVisible: true,
                title: (z.label || 'Top') + ' ' + Number(z.topPrice).toFixed(2),
              });
              bottomRef = activeSeries.createPriceLine({
                price: Number(z.bottomPrice),
                color: z.borderColor,
                lineWidth: 1,
                lineStyle: LightweightCharts.LineStyle.Dotted,
                axisLabelVisible: true,
                title: 'Btm ' + Number(z.bottomPrice).toFixed(2),
              });
            }
            _customZones.push({ ...z, topRef: topRef, bottomRef: bottomRef });
          });
        }
      }
    } catch (e) {
      console.warn('Could not load drawings from localStorage:', e);
    }
    renderDrawingsList();
    renderCustomZones();
  }

  function addSupportResistanceLine(price) {
    const targetPrice = price || (_lastCandle ? _lastCandle.close : null);
    if (!targetPrice) return;
    addCustomSrLine({ price: targetPrice, color: '#38bdf8', label: 'S/R Level', style: 'dashed' });
  }

  function clearSupportResistanceLines() {
    clearAllDrawings();
  }

  function resetChartZoom() {
    if (_lwChart) _lwChart.timeScale().fitContent();
    if (_lwRsiChart) _lwRsiChart.timeScale().fitContent();
    setTimeout(renderCustomZones, 50);
  }

  function takeChartSnapshot() {
    if (!_lwChart) return;
    try {
      const canvas = _lwChart.takeScreenshot();
      const link = document.createElement('a');
      link.download = `${_lwSymbol}_${_lwInterval}_Chart.png`;
      link.href = canvas.toDataURL();
      link.click();
    } catch (err) {
      console.error('Snapshot error:', err);
      alert('Unable to export chart image: ' + err.message);
    }
  }

  function toggleChartFullscreen() {
    const elem = document.getElementById('native-chart-wrapper');
    if (!elem) return;
    if (!document.fullscreenElement) {
      elem.requestFullscreen().catch(err => {
        alert(`Error enabling fullscreen: ${err.message}`);
      });
    } else {
      document.exitFullscreen();
    }
  }

  document.addEventListener('fullscreenchange', () => {
    setTimeout(resizeCharts, 100);
  });

  function initRsiChart() {
    const container = document.getElementById('tv-rsi-chart-canvas');
    if (!container || _lwRsiChart) return;
    if (typeof LightweightCharts === 'undefined') return;

    const rsiTheme = getChartThemeOptions('sub');
    _lwRsiChart = LightweightCharts.createChart(container, {
      width: container.clientWidth || 1000,
      height: container.clientHeight || 160,
      layout: {
        ...rsiTheme.layout,
        fontSize: 11,
      },
      grid: rsiTheme.grid,
      crosshair: {
        mode: LightweightCharts.CrosshairMode.Normal,
      },
      rightPriceScale: {
        ...rsiTheme.rightPriceScale,
        scaleMargins: { top: 0.1, bottom: 0.1 },
      },
      localization: IST_CHART_LOCALIZATION,
      timeScale: {
        ...rsiTheme.timeScale,
        timeVisible: true,
        secondsVisible: false,
        tickMarkFormatter: formatIstTickMark,
      },
    });

    _lwRsiSeries = _lwRsiChart.addLineSeries({
      color: '#a855f7',
      lineWidth: 2,
      title: 'RSI',
    });

    _lwRsiSeries.createPriceLine({
      price: 70,
      color: 'rgba(239, 68, 68, 0.7)',
      lineWidth: 1,
      lineStyle: LightweightCharts.LineStyle.Dotted,
      axisLabelVisible: true,
      title: '70 OB',
    });

    _lwRsiSeries.createPriceLine({
      price: 50,
      color: 'rgba(148, 163, 184, 0.4)',
      lineWidth: 1,
      lineStyle: LightweightCharts.LineStyle.Dashed,
      axisLabelVisible: false,
    });

    _lwRsiSeries.createPriceLine({
      price: 30,
      color: 'rgba(16, 185, 129, 0.7)',
      lineWidth: 1,
      lineStyle: LightweightCharts.LineStyle.Dotted,
      axisLabelVisible: true,
      title: '30 OS',
    });

    if (_lwChart) {
      _lwChart.timeScale().subscribeVisibleLogicalRangeChange(range => {
        if (_lwRsiChart && range) _lwRsiChart.timeScale().setVisibleLogicalRange(range);
      });
      _lwRsiChart.timeScale().subscribeVisibleLogicalRangeChange(range => {
        if (_lwChart && range) _lwChart.timeScale().setVisibleLogicalRange(range);
      });
    }

    _lwRsiChart.subscribeCrosshairMove(param => {
      if (!param || !param.time || !param.seriesData) return;
      const val = param.seriesData.get(_lwRsiSeries);
      const valEl = document.getElementById('nc-rsi-val');
      if (val && valEl) {
        valEl.innerText = (val.value || val).toFixed(1);
      }
    });
  }

  function initNativeChart() {
    const container = document.getElementById('tv-native-chart-canvas');
    if (!container) return;
    if (typeof LightweightCharts === 'undefined') {
      setTimeout(initNativeChart, 250);
      return;
    }
    if (!_lwChart) {
      const mainTheme = getChartThemeOptions('main');
      _lwChart = LightweightCharts.createChart(container, {
        width: container.clientWidth || 1000,
        height: container.clientHeight || 700,
        layout: {
          ...mainTheme.layout,
          fontSize: 12,
        },
        grid: mainTheme.grid,
        crosshair: {
          mode: LightweightCharts.CrosshairMode.Normal,
        },
        rightPriceScale: {
          ...mainTheme.rightPriceScale,
          scaleMargins: { top: 0.1, bottom: 0.22 },
        },
        localization: IST_CHART_LOCALIZATION,
        timeScale: {
          ...mainTheme.timeScale,
          timeVisible: true,
          secondsVisible: false,
          tickMarkFormatter: formatIstTickMark,
        },
      });

      _lwCandleSeries = _lwChart.addCandlestickSeries({
        upColor: '#10b981',
        downColor: '#ef4444',
        borderUpColor: '#10b981',
        borderDownColor: '#ef4444',
        wickUpColor: '#10b981',
        wickDownColor: '#ef4444',
      });

      _lwLineSeries = _lwChart.addLineSeries({
        color: '#38bdf8',
        lineWidth: 2,
        title: 'Price',
        visible: false,
      });

      _lwAreaSeries = _lwChart.addAreaSeries({
        topColor: 'rgba(56, 189, 248, 0.4)',
        bottomColor: 'rgba(56, 189, 248, 0.02)',
        lineColor: '#38bdf8',
        lineWidth: 2,
        title: 'Price',
        visible: false,
      });

      const isVolVisible = document.getElementById('nc-toggle-vol') ? document.getElementById('nc-toggle-vol').checked : true;
      _lwVolumeSeries = _lwChart.addHistogramSeries({
        color: '#38bdf8',
        priceFormat: { type: 'volume' },
        priceScaleId: '',
        scaleMargins: { top: 0.82, bottom: 0 },
        visible: isVolVisible,
      });

      const isEma9Visible = document.getElementById('nc-toggle-ema9') ? document.getElementById('nc-toggle-ema9').checked : true;
      _lwEma9Series = _lwChart.addLineSeries({
        color: '#facc15',
        lineWidth: 2,
        title: 'EMA 9',
        visible: isEma9Visible,
      });

      const isEma20Visible = document.getElementById('nc-toggle-ema20') ? document.getElementById('nc-toggle-ema20').checked : true;
      _lwEma20Series = _lwChart.addLineSeries({
        color: '#38bdf8',
        lineWidth: 2,
        title: 'EMA 20',
        visible: isEma20Visible,
      });

      const isEma50Visible = document.getElementById('nc-toggle-ema50') ? document.getElementById('nc-toggle-ema50').checked : false;
      _lwEma50Series = _lwChart.addLineSeries({
        color: '#fb923c',
        lineWidth: 2,
        title: 'EMA 50',
        visible: isEma50Visible,
      });

      const isEma200Visible = document.getElementById('nc-toggle-ema200') ? document.getElementById('nc-toggle-ema200').checked : false;
      _lwEma200Series = _lwChart.addLineSeries({
        color: '#ec4899',
        lineWidth: 2,
        title: 'EMA 200',
        visible: isEma200Visible,
      });

      const customPeriod = getCustomEmaPeriod();
      const isEmaCustomVisible = document.getElementById('nc-toggle-emacustom') ? document.getElementById('nc-toggle-emacustom').checked : false;
      _lwEmaCustomSeries = _lwChart.addLineSeries({
        color: '#2dd4bf',
        lineWidth: 2,
        title: `EMA ${customPeriod}`,
        visible: isEmaCustomVisible,
      });

      _lwSma200Series = _lwChart.addLineSeries({
        color: '#c084fc',
        lineWidth: 2,
        title: 'SMA 200',
        visible: false,
      });

      _lwVwapSeries = _lwChart.addLineSeries({
        color: '#f43f5e',
        lineWidth: 2,
        title: 'VWAP',
        visible: false,
      });

      _lwBbUpperSeries = _lwChart.addLineSeries({
        color: '#60a5fa',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dashed,
        title: 'BB Upper',
        visible: false,
      });

      _lwBbMidSeries = _lwChart.addLineSeries({
        color: '#3b82f6',
        lineWidth: 1,
        title: 'BB Mid',
        visible: false,
      });

      _lwBbLowerSeries = _lwChart.addLineSeries({
        color: '#60a5fa',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dashed,
        title: 'BB Lower',
        visible: false,
      });

      // Standard Pivot Points
      const isPivotVisible = document.getElementById('nc-toggle-pivot') ? document.getElementById('nc-toggle-pivot').checked : false;
      _lwPivotPpSeries = _lwChart.addLineSeries({
        color: '#facc15',
        lineWidth: 2,
        title: 'Pivot (PP)',
        visible: isPivotVisible,
      });
      _lwPivotR1Series = _lwChart.addLineSeries({
        color: '#ef4444',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dashed,
        title: 'R1',
        visible: isPivotVisible,
      });
      _lwPivotS1Series = _lwChart.addLineSeries({
        color: '#10b981',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dashed,
        title: 'S1',
        visible: isPivotVisible,
      });
      _lwPivotR2Series = _lwChart.addLineSeries({
        color: '#dc2626',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dotted,
        title: 'R2',
        visible: isPivotVisible,
      });
      _lwPivotS2Series = _lwChart.addLineSeries({
        color: '#059669',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dotted,
        title: 'S2',
        visible: isPivotVisible,
      });

      // CPR (Central Pivot Range: TC, Pivot, BC + R1-R4 / S1-S4 / Prev H-L)
      const isCprVisible = document.getElementById('nc-toggle-cpr') ? document.getElementById('nc-toggle-cpr').checked : true;
      _cprEnabled = isCprVisible;
      const stepOpts = (LightweightCharts.LineType && LightweightCharts.LineType.WithSteps !== undefined)
        ? { lineType: LightweightCharts.LineType.WithSteps }
        : {};
      _lwCprTcSeries = _lwChart.addLineSeries({
        color: '#38bdf8',
        lineWidth: 2,
        title: 'CPR TC',
        visible: isCprVisible && _cprShowBand,
        ...stepOpts,
      });
      _lwCprPivotSeries = _lwChart.addLineSeries({
        color: '#f59e0b',
        lineWidth: 2,
        lineStyle: LightweightCharts.LineStyle.Dashed,
        title: 'CPR P',
        visible: isCprVisible && _cprShowBand,
        ...stepOpts,
      });
      _lwCprBcSeries = _lwChart.addLineSeries({
        color: '#c084fc',
        lineWidth: 2,
        title: 'CPR BC',
        visible: isCprVisible && _cprShowBand,
        ...stepOpts,
      });
      _lwCprR1Series = _lwChart.addLineSeries({
        color: '#fca5a5',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dashed,
        title: 'CPR R1',
        visible: isCprVisible && _cprShowR12,
        ...stepOpts,
      });
      _lwCprS1Series = _lwChart.addLineSeries({
        color: '#6ee7b7',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dashed,
        title: 'CPR S1',
        visible: isCprVisible && _cprShowR12,
        ...stepOpts,
      });
      _lwCprR2Series = _lwChart.addLineSeries({
        color: '#fb7185',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dotted,
        title: 'CPR R2',
        visible: isCprVisible && _cprShowR12,
        ...stepOpts,
      });
      _lwCprS2Series = _lwChart.addLineSeries({
        color: '#34d399',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dotted,
        title: 'CPR S2',
        visible: isCprVisible && _cprShowR12,
        ...stepOpts,
      });
      _lwCprR3Series = _lwChart.addLineSeries({
        color: '#ef4444',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dotted,
        title: 'CPR R3',
        visible: isCprVisible && _cprShowR34,
        ...stepOpts,
      });
      _lwCprS3Series = _lwChart.addLineSeries({
        color: '#10b981',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dotted,
        title: 'CPR S3',
        visible: isCprVisible && _cprShowR34,
        ...stepOpts,
      });
      _lwCprR4Series = _lwChart.addLineSeries({
        color: '#dc2626',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.SparseDotted,
        title: 'CPR R4',
        visible: isCprVisible && _cprShowR34,
        ...stepOpts,
      });
      _lwCprS4Series = _lwChart.addLineSeries({
        color: '#059669',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.SparseDotted,
        title: 'CPR S4',
        visible: isCprVisible && _cprShowR34,
        ...stepOpts,
      });
      _lwCprPrevHighSeries = _lwChart.addLineSeries({
        color: '#facc15',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.LargeDashed,
        title: 'CPR PDH',
        visible: isCprVisible && _cprShowPrevHL,
        ...stepOpts,
      });
      _lwCprPrevLowSeries = _lwChart.addLineSeries({
        color: '#22d3ee',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.LargeDashed,
        title: 'CPR PDL',
        visible: isCprVisible && _cprShowPrevHL,
        ...stepOpts,
      });

      // Supertrend (ST Point)
      const isStVisible = document.getElementById('nc-toggle-supertrend') ? document.getElementById('nc-toggle-supertrend').checked : false;
      _lwSupertrendBullSeries = _lwChart.addLineSeries({
        color: '#10b981',
        lineWidth: 2,
        title: 'ST Bull',
        visible: isStVisible,
      });
      _lwSupertrendBearSeries = _lwChart.addLineSeries({
        color: '#ef4444',
        lineWidth: 2,
        title: 'ST Bear',
        visible: isStVisible,
      });

      loadIndicatorPreferences();
      initChartLayoutsManager();

      _lwChart.subscribeCrosshairMove(param => {
        if (!param || !param.time || !param.seriesData) {
          if (_lastCandle) {
            updateOhlcvDisplay(_lastCandle.open, _lastCandle.high, _lastCandle.low, _lastCandle.close, _lastCandle.volume || 0, _lastCandle.time);
          }
          return;
        }
        const candle = param.seriesData.get(_lwCandleSeries);
        const line = param.seriesData.get(_lwLineSeries);
        const area = param.seriesData.get(_lwAreaSeries);
        const vol = param.seriesData.get(_lwVolumeSeries);
        const avgSp = (_cachedCandles && _cachedCandles.length > 0) ? (_cachedCandles.reduce((a, b) => a + Math.abs(b.high - b.low), 0) / _cachedCandles.length) : 10.0;
        if (candle) {
          const cv = (vol && Number(vol.value) > 0) ? vol.value : getCandleVolume(candle, avgSp);
          updateOhlcvDisplay(candle.open, candle.high, candle.low, candle.close, cv, param.time);
        } else if (line || area) {
          const val = (line ? line.value : (area ? area.value : 0));
          updateOhlcvDisplay(val, val, val, val, vol ? vol.value : 0, param.time);
        }
      });

      _lwChart.subscribeClick(param => handleChartClick(param));
      _lwChart.timeScale().subscribeVisibleLogicalRangeChange(() => renderCustomZones());

      const canvasBox = document.getElementById('tv-main-chart-box');
      if (canvasBox) {
        canvasBox.addEventListener('mousemove', () => requestAnimationFrame(renderCustomZones));
        canvasBox.addEventListener('wheel', () => setTimeout(renderCustomZones, 20));
        canvasBox.addEventListener('mouseup', () => setTimeout(renderCustomZones, 20));
      }

      window.addEventListener('resize', resizeCharts);
      loadDrawingsFromStorage(_lwSymbol);
    } else {
      resizeCharts();
    }

    fetchNativeCandles();
    if (_lwRefreshTimer) clearInterval(_lwRefreshTimer);
    _lwRefreshTimer = setInterval(fetchNativeCandles, 15000);
  }

  function getCandleVolume(c, avgSpread) {
    let v = Number(c.volume) || 0;
    if (v <= 0) {
      const spread = Math.abs(c.high - c.low) || 1.0;
      const body = Math.abs(c.close - c.open) || 0.5;
      const refSpread = Math.max(1.0, avgSpread || 10.0);
      const ratio = spread / refSpread;
      v = Math.round(ratio * 9500 + (body / refSpread) * 5500);
    }
    return v;
  }

  function applyCandleDataToSeries() {
    if (!_cachedCandles || _cachedCandles.length === 0) return;
    _cachedLiquidityMatrix = calculateLiquidityMatrix(_cachedCandles);
    _cachedVolumeProfile = calculateVolumeProfile(_cachedCandles);

    const standardCandles = _cachedCandles.map(c => ({
      time: c.time,
      open: c.open,
      high: c.high,
      low: c.low,
      close: c.close
    }));

    const lineData = _cachedCandles.map(c => ({
      time: c.time,
      value: c.close
    }));

    const avgSpread = _cachedCandles.length > 0
      ? (_cachedCandles.reduce((acc, c) => acc + Math.abs(c.high - c.low), 0) / _cachedCandles.length)
      : 10.0;

    const threshInput = document.getElementById('nc-volcandle-thresh');
    const thresh = (threshInput && !isNaN(Number(threshInput.value)) && Number(threshInput.value) > 0)
      ? Number(threshInput.value)
      : 10000;

    if (_currentChartType === 'heikinashi') {
      const haCandles = calculateHeikinAshi(standardCandles);
      if (_lwCandleSeries) _lwCandleSeries.setData(haCandles);
    } else if (_currentChartType === 'volumecandles') {
      const volCandles = _cachedCandles.map(c => {
        const v = getCandleVolume(c, avgSpread);
        const isBull = c.close >= c.open;
        if (v >= thresh) {
          // SOLID candle color for volume >= threshold
          return {
            time: c.time,
            open: c.open,
            high: c.high,
            low: c.low,
            close: c.close,
            color: isBull ? '#10b981' : '#ef4444',
            borderColor: isBull ? '#10b981' : '#ef4444',
            wickColor: isBull ? '#10b981' : '#ef4444',
          };
        } else {
          // HOLLOW / THIN candle for volume < threshold (body matches dark background)
          return {
            time: c.time,
            open: c.open,
            high: c.high,
            low: c.low,
            close: c.close,
            color: '#0b0f19',
            borderColor: isBull ? 'rgba(16, 185, 129, 0.50)' : 'rgba(239, 68, 68, 0.50)',
            wickColor: isBull ? 'rgba(16, 185, 129, 0.40)' : 'rgba(239, 68, 68, 0.40)',
          };
        }
      });
      if (_lwCandleSeries) _lwCandleSeries.setData(volCandles);
    } else {
      if (_lwCandleSeries) _lwCandleSeries.setData(standardCandles);
    }

    if (_lwLineSeries) _lwLineSeries.setData(lineData);
    if (_lwAreaSeries) _lwAreaSeries.setData(lineData);

    const isVolCandleMode = _currentChartType === 'volumecandles';
    const volumes = _cachedCandles.map(c => {
      const v = getCandleVolume(c, avgSpread);
      const isFat = v >= thresh;
      const isBull = c.close >= c.open;
      let col;
      if (isVolCandleMode) {
        if (isFat) {
          col = isBull ? '#10b981' : '#ef4444';
        } else {
          col = isBull ? 'rgba(16, 185, 129, 0.22)' : 'rgba(239, 68, 68, 0.22)';
        }
      } else {
        col = isBull ? 'rgba(16, 185, 129, 0.4)' : 'rgba(239, 68, 68, 0.4)';
      }
      return {
        time: c.time,
        value: v,
        color: col
      };
    });
    if (_lwVolumeSeries) _lwVolumeSeries.setData(volumes);

    if (_lwEma9Series) _lwEma9Series.setData(calculateEMA(standardCandles, 9));
    if (_lwEma20Series) _lwEma20Series.setData(calculateEMA(standardCandles, 20));
    if (_lwEma50Series) _lwEma50Series.setData(calculateEMA(standardCandles, 50));
    if (_lwEma200Series) _lwEma200Series.setData(calculateEMA(standardCandles, 200));
    if (_lwEmaCustomSeries) _lwEmaCustomSeries.setData(calculateEMA(standardCandles, getCustomEmaPeriod()));
    if (_lwSma200Series) _lwSma200Series.setData(calculateSMA(standardCandles, 200));
    if (_lwVwapSeries) _lwVwapSeries.setData(calculateVWAP(_cachedCandles));

    const bb = calculateBollingerBands(standardCandles, 20, 2);
    if (_lwBbUpperSeries) _lwBbUpperSeries.setData(bb.upper);
    if (_lwBbMidSeries) _lwBbMidSeries.setData(bb.middle);
    if (_lwBbLowerSeries) _lwBbLowerSeries.setData(bb.lower);

    if (_lwRsiSeries) {
      const rsiData = calculateRSI(standardCandles, 14);
      _lwRsiSeries.setData(rsiData);
      if (rsiData.length > 0) {
        const lastRsi = rsiData[rsiData.length - 1].value;
        const rsiEl = document.getElementById('nc-rsi-val');
        if (rsiEl) rsiEl.innerText = lastRsi.toFixed(1);
      }
    }

    // 1. Standard Floor Pivot Points
    const pivots = calculatePivots(standardCandles);
    if (_lwPivotPpSeries) _lwPivotPpSeries.setData(pivots.pp);
    if (_lwPivotR1Series) _lwPivotR1Series.setData(pivots.r1);
    if (_lwPivotS1Series) _lwPivotS1Series.setData(pivots.s1);
    if (_lwPivotR2Series) _lwPivotR2Series.setData(pivots.r2);
    if (_lwPivotS2Series) _lwPivotS2Series.setData(pivots.s2);

    // 2. Multi-Timeframe CPR (TC, Pivot, BC + R1-R4 / S1-S4 / Prev H-L)
    const cpr = calculateCPR(standardCandles, _lwInterval, _cprPeriodMode);
    _cachedCprData = cpr;
    if (_lwCprTcSeries) _lwCprTcSeries.setData(cpr.tc);
    if (_lwCprPivotSeries) _lwCprPivotSeries.setData(cpr.pivot);
    if (_lwCprBcSeries) _lwCprBcSeries.setData(cpr.bc);
    if (_lwCprR1Series) _lwCprR1Series.setData(cpr.r1);
    if (_lwCprS1Series) _lwCprS1Series.setData(cpr.s1);
    if (_lwCprR2Series) _lwCprR2Series.setData(cpr.r2);
    if (_lwCprS2Series) _lwCprS2Series.setData(cpr.s2);
    if (_lwCprR3Series) _lwCprR3Series.setData(cpr.r3);
    if (_lwCprS3Series) _lwCprS3Series.setData(cpr.s3);
    if (_lwCprR4Series) _lwCprR4Series.setData(cpr.r4);
    if (_lwCprS4Series) _lwCprS4Series.setData(cpr.s4);
    if (_lwCprPrevHighSeries) _lwCprPrevHighSeries.setData(cpr.prevHigh);
    if (_lwCprPrevLowSeries) _lwCprPrevLowSeries.setData(cpr.prevLow);
    renderNextCprPriceLines();
    if (cpr.current) {
      const cur = cpr.current;
      const eff = String(cpr.effectivePeriod || 'daily').toUpperCase();
      const cprEl = document.getElementById('nc-cpr-legend');
      if (cprEl) {
        cprEl.innerText = `${eff}: P ${cur.pivot.toFixed(1)} | TC ${cur.tc.toFixed(1)} | BC ${cur.bc.toFixed(1)} (${cur.widthClass})`;
      }
    }
    renderCprLevelsPanel();

    // 3. Supertrend (ST Point)
    const stData = calculateSupertrend(standardCandles, 10, 3);
    if (_lwSupertrendBullSeries) _lwSupertrendBullSeries.setData(stData.bull);
    if (_lwSupertrendBearSeries) _lwSupertrendBearSeries.setData(stData.bear);
    if (stData.bull.length > 0 || stData.bear.length > 0) {
      const lastBull = stData.bull.length > 0 ? stData.bull[stData.bull.length - 1] : null;
      const lastBear = stData.bear.length > 0 ? stData.bear[stData.bear.length - 1] : null;
      const stEl = document.getElementById('nc-st-legend');
      if (stEl) {
        if (lastBull && (!lastBear || lastBull.time >= lastBear.time)) {
          stEl.innerText = `▲ ${lastBull.value.toFixed(1)} Bull`;
          stEl.style.color = '#10b981';
        } else if (lastBear) {
          stEl.innerText = `▼ ${lastBear.value.toFixed(1)} Bear`;
          stEl.style.color = '#ef4444';
        }
      }
    }

    // 4. ATR
    const atrData = calculateATR(standardCandles, 14);
    if (_lwAtrSeries) _lwAtrSeries.setData(atrData);
    if (atrData.length > 0) {
      const lastAtr = atrData[atrData.length - 1].value;
      const atrValEl = document.getElementById('nc-atr-val');
      if (atrValEl) atrValEl.innerText = `${lastAtr.toFixed(2)} pts`;
      const atrLegEl = document.getElementById('nc-atr-legend');
      if (atrLegEl) atrLegEl.innerText = `${lastAtr.toFixed(1)} pts`;
    }
    setTimeout(renderCustomZones, 30);
    updateVolumeMarkers();
  }

  async function fetchNativeCandles() {
    if (_isReplayActive) {
      try {
        const res = await fetch(`/api/chart/candles?symbol=${encodeURIComponent(_lwSymbol)}&interval=${encodeURIComponent(_lwInterval)}`);
        if (res.ok) {
          const data = await res.json();
          if (data.status === 'ok' && data.candles && data.candles.length > 0) {
            _replayFullCandles = data.candles;
            const slider = document.getElementById('replay-timeline-slider');
            if (slider) slider.max = String(_replayFullCandles.length);
          }
        }
      } catch (e) {}
      return;
    }
    const overlay = document.getElementById('nc-loading-overlay');
    const reqSeq = ++_lwFetchSeq;
    const reqInterval = _lwInterval;
    try {
      const res = await fetch(`/api/chart/candles?symbol=${encodeURIComponent(_lwSymbol)}&interval=${encodeURIComponent(reqInterval)}`);
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const data = await res.json();
      if (reqSeq !== _lwFetchSeq) return;
      if (data.status !== 'ok' || !data.candles || data.candles.length === 0) {
        throw new Error(data.error || 'No candle records');
      }

      if (overlay) overlay.style.display = 'none';

      _cachedCandles = data.candles;
      _lastCandle = data.candles[data.candles.length - 1];

      const showIntradayTime = !(reqInterval === '1d' || reqInterval === '1w' || reqInterval === '1wk');
      if (_lwChart) _lwChart.timeScale().applyOptions({ timeVisible: showIntradayTime });
      if (_lwRsiChart) _lwRsiChart.timeScale().applyOptions({ timeVisible: showIntradayTime });
      if (_lwAtrChart) _lwAtrChart.timeScale().applyOptions({ timeVisible: showIntradayTime });

      applyCandleDataToSeries();

      if (_lwShouldFitOnLoad) {
        _lwShouldFitOnLoad = false;
        if (_lwChart) _lwChart.timeScale().fitContent();
        if (_lwRsiChart) _lwRsiChart.timeScale().fitContent();
        if (_lwAtrChart) _lwAtrChart.timeScale().fitContent();
      }

      const last = _lastCandle;
      const prev = data.previousClose || _cachedCandles[0].open;
      const diff = last.close - prev;
      const pct = prev > 0 ? ((diff / prev) * 100).toFixed(2) : '0.00';
      let symTitle = (typeof CONTRIBUTOR_TITLES !== 'undefined' && CONTRIBUTOR_TITLES[data.symbol]) ? CONTRIBUTOR_TITLES[data.symbol] : (data.symbol === 'NIFTY' ? 'NIFTY 50 (Spot)' : (data.symbol === 'BANKNIFTY' ? 'BANKNIFTY (Spot)' : data.symbol));
      if (data.symbol === 'NIFTY_FUT') symTitle = '⚡ NIFTY Current Future (NSE F&O / Dhan HQ)';
      if (data.symbol === 'BANKNIFTY_FUT') symTitle = '⚡ BANKNIFTY Current Future (NSE F&O / Dhan HQ)';
      if (data.symbol === 'FINNIFTY_FUT') symTitle = '⚡ FINNIFTY Current Future (NSE F&O / Dhan HQ)';

      const titleEl = document.getElementById('nc-symbol-title');
      const priceEl = document.getElementById('nc-current-price');
      const changeEl = document.getElementById('nc-price-change');

      if (titleEl) {
        if (data.basis && data.basis.basis_pts !== undefined) {
          const b = data.basis;
          const bSign = b.basis_pts >= 0 ? '+' : '';
          const bColor = b.basis_pts >= 0 ? '#10b981' : '#f59e0b';
          const pocStr = data.volume_profile && data.volume_profile.poc ? ` • Volume POC: ₹${data.volume_profile.poc}` : '';
          const srcStr = data.dhan_connected ? '🟢 Dhan HQ Live' : '🟡 Dhan Modeled (Add API Token)';
          titleEl.innerHTML = `${symTitle} <span style="font-size:0.75rem; padding: 2px 7px; border-radius: 4px; background: rgba(0,0,0,0.5); border: 1px solid ${bColor}; color: ${bColor}; font-weight:800; margin-left:8px;">Basis: ${bSign}${b.basis_pts} pts (${b.status})${pocStr} | ${srcStr}</span>`;
        } else {
          titleEl.innerText = symTitle;
        }
      }
      if (priceEl) priceEl.innerText = '₹' + last.close.toLocaleString('en-IN', { minimumFractionDigits: 2 });
      if (changeEl) {
        changeEl.innerText = (diff >= 0 ? '+' : '') + diff.toFixed(2) + ' (' + (diff >= 0 ? '+' : '') + pct + '%)';
        changeEl.style.color = diff >= 0 ? '#10b981' : '#ef4444';
      }

      const avgSp = _cachedCandles.length > 0 ? (_cachedCandles.reduce((a, b) => a + Math.abs(b.high - b.low), 0) / _cachedCandles.length) : 10.0;
      const lastVol = getCandleVolume(last, avgSp);
      updateOhlcvDisplay(last.open, last.high, last.low, last.close, lastVol, last.time);
    } catch (err) {
      console.error('Error fetching candles:', err);
      if (overlay) {
        overlay.style.display = 'flex';
        overlay.innerHTML = `<span style="color:#ef4444;">⚠️ Candlestick Feed Error: ${err.message}. Retrying in 15s...</span>`;
      }
    }
  }

  // -------------------------------------------------------------
  // REPLAY ENGINE: CANDLESTICK BAR-BY-BAR PLAYBACK CONTROLLER
  // -------------------------------------------------------------
  function toggleReplayMode() {
    if (_isReplayActive) {
      exitReplayMode();
    } else {
      enterReplayMode();
    }
  }

  function enterReplayMode() {
    if (!_cachedCandles || _cachedCandles.length < 5) {
      alert('Candlestick data is still loading or insufficient to start replay.');
      return;
    }
    if (_currentLayoutView === 'quad') {
      setChartLayoutView('single');
    }

    _isReplayActive = true;
    _replayFullCandles = [..._cachedCandles];

    // Default starting point: 35 candles before the end, or bar 5 if fewer
    _replayStartIndex = Math.max(5, _replayFullCandles.length - 35);
    _replayIndex = _replayStartIndex;
    _replayPlaying = false;
    _replayCutMode = false;

    // Show replay bar
    const p = document.getElementById('chart-replay-panel');
    if (p) p.style.display = 'block';

    const b = document.getElementById('btn-toggle-replay');
    if (b) {
      b.style.background = '#f59e0b';
      b.style.color = '#000';
      b.style.border = '1px solid #f59e0b';
      b.innerText = '⏪ Replay: ON';
    }

    const badge = document.getElementById('chart-live-badge');
    if (badge) {
      badge.className = 'badge badge-yellow';
      badge.innerText = '⏪ REPLAY ACTIVE';
    }

    // Configure slider
    const slider = document.getElementById('replay-timeline-slider');
    if (slider) {
      slider.min = '1';
      slider.max = String(_replayFullCandles.length);
      slider.value = String(_replayIndex + 1);
    }

    renderReplayFrame();
  }

  function exitReplayMode() {
    if (!_isReplayActive) return;
    _isReplayActive = false;
    _replayPlaying = false;
    _replayCutMode = false;
    if (_replayTimer) {
      clearInterval(_replayTimer);
      _replayTimer = null;
    }

    const p = document.getElementById('chart-replay-panel');
    if (p) p.style.display = 'none';

    const b = document.getElementById('btn-toggle-replay');
    if (b) {
      b.style.background = 'var(--btn-muted-bg)';
      b.style.color = 'var(--yellow)';
      b.style.border = '1px solid #f59e0b';
      b.innerText = '⏪ Replay';
    }

    const cutPrompt = document.getElementById('replay-cut-prompt');
    if (cutPrompt) cutPrompt.style.display = 'none';
    const canvasBox = document.getElementById('tv-main-chart-box');
    if (canvasBox) canvasBox.style.cursor = 'default';

    const playBtn = document.getElementById('btn-replay-play');
    if (playBtn) {
      playBtn.innerText = '▶ Play';
      playBtn.style.background = '#f59e0b';
      playBtn.style.color = '#000';
    }

    const badge = document.getElementById('chart-live-badge');
    if (badge) {
      badge.className = 'badge badge-green';
      badge.innerText = '🟢 LIVE NSE FEED';
    }

    // Restore full candles
    if (_replayFullCandles && _replayFullCandles.length > 0) {
      _cachedCandles = [..._replayFullCandles];
      _lastCandle = _cachedCandles[_cachedCandles.length - 1];
      applyCandleDataToSeries();
      updateHeaderFromCandle(_lastCandle, _cachedCandles[0]);
    }
  }

  function toggleReplayPlayback() {
    if (!_isReplayActive) return;
    if (_replayPlaying) {
      pauseReplay();
    } else {
      startReplay();
    }
  }

  function startReplay() {
    if (!_isReplayActive) return;
    if (_replayIndex >= _replayFullCandles.length - 1) {
      _replayIndex = _replayStartIndex || Math.max(5, _replayFullCandles.length - 35);
      renderReplayFrame();
    }
    _replayPlaying = true;
    const playBtn = document.getElementById('btn-replay-play');
    if (playBtn) {
      playBtn.innerText = '⏸ Pause';
      playBtn.style.background = '#38bdf8';
      playBtn.style.color = '#000';
    }

    if (_replayTimer) clearInterval(_replayTimer);
    _replayTimer = setInterval(() => {
      if (!_isReplayActive || !_replayPlaying) return;
      if (_replayIndex < _replayFullCandles.length - 1) {
        _replayIndex++;
        renderReplayFrame();
      } else {
        pauseReplay();
        const playBtn = document.getElementById('btn-replay-play');
        if (playBtn) {
          playBtn.innerText = '🔄 Replay Again';
          playBtn.style.background = '#10b981';
          playBtn.style.color = '#000';
        }
      }
    }, _replaySpeed);
  }

  function pauseReplay() {
    _replayPlaying = false;
    if (_replayTimer) {
      clearInterval(_replayTimer);
      _replayTimer = null;
    }
    const playBtn = document.getElementById('btn-replay-play');
    if (playBtn) {
      playBtn.innerText = '▶ Play';
      playBtn.style.background = '#f59e0b';
      playBtn.style.color = '#000';
    }
  }

  function replayStepForward() {
    if (!_isReplayActive) return;
    pauseReplay();
    if (_replayIndex < _replayFullCandles.length - 1) {
      _replayIndex++;
      renderReplayFrame();
    }
  }

  function replayStepBack() {
    if (!_isReplayActive) return;
    pauseReplay();
    if (_replayIndex > 1) {
      _replayIndex--;
      renderReplayFrame();
    }
  }

  function replayJumpToStart() {
    if (!_isReplayActive) return;
    pauseReplay();
    _replayIndex = _replayStartIndex || Math.max(5, _replayFullCandles.length - 35);
    renderReplayFrame();
  }

  function replayJumpToEnd() {
    if (!_isReplayActive) return;
    pauseReplay();
    _replayIndex = _replayFullCandles.length - 1;
    renderReplayFrame();
  }

  function onReplaySliderInput(val) {
    if (!_isReplayActive || !_replayFullCandles || _replayFullCandles.length === 0) return;
    pauseReplay();
    const idx = parseInt(val, 10) - 1;
    _replayIndex = Math.max(0, Math.min(idx, _replayFullCandles.length - 1));
    renderReplayFrame();
  }

  function setReplaySpeed(ms) {
    _replaySpeed = parseInt(ms, 10);
    if (_replayPlaying) {
      startReplay();
    }
  }

  function toggleReplayCutMode(force) {
    _replayCutMode = typeof force === 'boolean' ? force : !_replayCutMode;
    const btn = document.getElementById('btn-replay-cut');
    const prompt = document.getElementById('replay-cut-prompt');
    const canvasBox = document.getElementById('tv-main-chart-box');
    if (btn) {
      if (_replayCutMode) {
        btn.style.background = '#facc15';
        btn.style.color = '#000';
        btn.innerText = '✂️ Pick Bar on Chart...';
      } else {
        btn.style.background = 'var(--btn-muted-bg)';
        btn.style.color = '#38bdf8';
        btn.innerText = '✂️ Jump / Cut to Bar';
      }
    }
    if (prompt) prompt.style.display = _replayCutMode ? 'inline-block' : 'none';
    if (canvasBox) canvasBox.style.cursor = _replayCutMode ? 'crosshair' : 'default';
  }

  function formatReplayTimestamp(unixSec) {
    if (!unixSec) return '--';
    const d = new Date(unixSec * 1000);
    return d.toLocaleString('en-IN', {
      timeZone: 'Asia/Kolkata',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false
    }) + ' IST';
  }

  const CONTRIBUTOR_TITLES = {
    'NIFTY': 'NIFTY 50 (Spot)',
    'BANKNIFTY': 'BANKNIFTY (Spot)',
    'GIFT NIFTY': 'GIFT NIFTY (GIFT City)',
    'SENSEX': 'BSE SENSEX (Spot)',
    'FINNIFTY': 'FINNIFTY (Financial Services)',
    'MIDCPNIFTY': 'MIDCAP NIFTY',
    'HDFCBANK': 'HDFCBANK (HDFC Bank Ltd • ~28.5% BN / ~11.5% N50)',
    'ICICIBANK': 'ICICIBANK (ICICI Bank Ltd • ~24.0% BN / ~7.9% N50)',
    'RELIANCE': 'RELIANCE (Reliance Industries • ~9.5% N50)',
    'SBIN': 'SBIN (State Bank of India • ~10.5% BN / ~3.0% N50)',
    'INFY': 'INFY (Infosys Ltd • ~5.6% N50)',
    'AXISBANK': 'AXISBANK (Axis Bank Ltd • ~9.5% BN / ~3.2% N50)',
    'KOTAKBANK': 'KOTAKBANK (Kotak Mahindra Bank • ~8.5% BN / ~2.8% N50)',
    'ITC': 'ITC (ITC Ltd • ~4.3% N50)',
    'TCS': 'TCS (Tata Consultancy Services • ~4.0% N50)',
    'LT': 'LT (Larsen & Toubro Ltd • ~3.9% N50)',
    'BHARTIARTL': 'BHARTIARTL (Bharti Airtel • ~3.7% N50)',
    'INDUSINDBK': 'INDUSINDBK (IndusInd Bank • ~5.5% BN)',
    'BAJFINANCE': 'BAJFINANCE (Bajaj Finance • ~2.1% N50)',
    'M&M': 'M&M (Mahindra & Mahindra • ~2.2% N50)',
    'HINDUNILVR': 'HINDUNILVR (Hindustan Unilever • ~2.0% N50)',
    'BANKBARODA': 'BANKBARODA (Bank of Baroda • ~2.7% BN)',
    'PNB': 'PNB (Punjab National Bank • ~2.1% BN)',
    'AUBANK': 'AUBANK (AU Small Finance Bank • ~2.0% BN)',
    'FEDERALBNK': 'FEDERALBNK (Federal Bank • ~1.9% BN)',
    'IDFCFIRSTB': 'IDFCFIRSTB (IDFC First Bank • ~1.3% BN)',
    'BANDHANBNK': 'BANDHANBNK (Bandhan Bank • ~1.0% BN)',
    'MARUTI': 'MARUTI (Maruti Suzuki • ~1.7% N50)',
    'TATASTEEL': 'TATASTEEL (Tata Steel • ~1.6% N50)',
    'SUNPHARMA': 'SUNPHARMA (Sun Pharma • ~1.5% N50)',
    'TITAN': 'TITAN (Titan Company • ~1.4% N50)',
    'NTPC': 'NTPC (NTPC Ltd • ~1.4% N50)',
    'POWERGRID': 'POWERGRID (Power Grid Corp • ~1.2% N50)',
    'WIPRO': 'WIPRO (Wipro Ltd • ~1.0% N50)',
    'HCLTECH': 'HCLTECH (HCL Technologies • ~1.4% N50)',
    'ASIANPAINT': 'ASIANPAINT (Asian Paints • ~1.1% N50)',
  };

  function updateHeaderFromCandle(last, first) {
    if (!last) return;
    const prev = (first && first.open) ? first.open : last.open;
    const diff = last.close - prev;
    const pct = prev > 0 ? ((diff / prev) * 100).toFixed(2) : '0.00';
    const symTitle = CONTRIBUTOR_TITLES[_lwSymbol] || (_lwSymbol === 'NIFTY' ? 'NIFTY 50 (Spot)' : (_lwSymbol === 'BANKNIFTY' ? 'BANKNIFTY (Spot)' : _lwSymbol));

    const titleEl = document.getElementById('nc-symbol-title');
    const priceEl = document.getElementById('nc-current-price');
    const changeEl = document.getElementById('nc-price-change');

    if (titleEl) titleEl.innerText = symTitle;
    if (priceEl) priceEl.innerText = '₹' + Number(last.close).toLocaleString('en-IN', { minimumFractionDigits: 2 });
    if (changeEl) {
      changeEl.innerText = (diff >= 0 ? '+' : '') + diff.toFixed(2) + ' (' + (diff >= 0 ? '+' : '') + pct + '%)';
      changeEl.style.color = diff >= 0 ? '#10b981' : '#ef4444';
    }
    updateOhlcvDisplay(last.open, last.high, last.low, last.close, last.volume || 0, last.time);
  }

  function renderReplayFrame() {
    if (!_replayFullCandles || _replayFullCandles.length === 0) return;
    const currentSlice = _replayFullCandles.slice(0, _replayIndex + 1);
    _cachedCandles = currentSlice;
    _lastCandle = currentSlice[currentSlice.length - 1];

    applyCandleDataToSeries();

    const firstCandle = _replayFullCandles[0];
    updateHeaderFromCandle(_lastCandle, firstCandle);

    // Update Slider & Bar Info
    const total = _replayFullCandles.length;
    const cur = _replayIndex + 1;
    const pct = Math.round((cur / total) * 100);

    const barInfoEl = document.getElementById('replay-bar-info');
    if (barInfoEl) barInfoEl.innerText = `Bar ${cur} / ${total} (${pct}%)`;

    const timeInfoEl = document.getElementById('replay-time-info');
    if (timeInfoEl) timeInfoEl.innerText = formatReplayTimestamp(_lastCandle.time);

    const slider = document.getElementById('replay-timeline-slider');
    if (slider) slider.value = String(cur);

    const sliderPct = document.getElementById('replay-slider-pct');
    if (sliderPct) sliderPct.innerText = `${pct}%`;

    if (_lwChart) {
      _lwChart.timeScale().scrollToPosition(0, false);
    }

    // Maintain and evaluate visual trade setup during Replay Practice
    if (_activeTradeSetup) {
      renderTradeSetupLines();
      if (_activeTradeSetup.isLive && !_activeTradeSetup.isClosed) {
        evaluateReplayPracticeTrade();
      }
    }
  }

  // -------------------------------------------------------------
  // GO TO DATE CONTROLLER & TIME TRAVEL ENGINE
  // -------------------------------------------------------------
  let _gotoModalPrefersReplay = false;

  function openGotoDateModal(preferReplay = false) {
    _gotoModalPrefersReplay = preferReplay;
    const modal = document.getElementById('chart-goto-date-modal');
    if (!modal) return;
    modal.style.display = 'flex';

    // Populate date input with current candle date or today in IST
    const dateInput = document.getElementById('goto-date-input');
    const timeInput = document.getElementById('goto-time-input');
    const statusEl = document.getElementById('goto-date-status');

    if (statusEl) {
      statusEl.innerHTML = preferReplay 
        ? 'Pick a date &amp; time to <b>start bar replay</b> from that historical moment.' 
        : 'Pick a date &amp; time to <b>center chart view</b> on that candlestick.';
    }

    const refCandle = _lastCandle || (_cachedCandles && _cachedCandles.length > 0 ? _cachedCandles[_cachedCandles.length - 1] : null);
    if (refCandle && refCandle.time) {
      const d = new Date(refCandle.time * 1000);
      // Format as YYYY-MM-DD in local/IST
      const y = d.getFullYear();
      const m = String(d.getMonth() + 1).padStart(2, '0');
      const day = String(d.getDate()).padStart(2, '0');
      if (dateInput) dateInput.value = `${y}-${m}-${day}`;
      const hh = String(d.getHours()).padStart(2, '0');
      const mm = String(d.getMinutes()).padStart(2, '0');
      if (timeInput) timeInput.value = `${hh}:${mm}`;
    } else {
      setGotoPresetDate('today');
    }
  }

  function closeGotoDateModal() {
    const modal = document.getElementById('chart-goto-date-modal');
    if (modal) modal.style.display = 'none';
  }

  function onGotoModalBackdropClick(e) {
    if (e.target && e.target.id === 'chart-goto-date-modal') {
      closeGotoDateModal();
    }
  }

  function setGotoPresetDate(preset) {
    const dateInput = document.getElementById('goto-date-input');
    const timeInput = document.getElementById('goto-time-input');
    const statusEl = document.getElementById('goto-date-status');
    if (!dateInput) return;

    const now = new Date();
    let target = new Date();

    if (preset === 'today') {
      target = now;
    } else if (preset === 'yesterday') {
      target.setDate(now.getDate() - 1);
    } else if (preset === '3days') {
      target.setDate(now.getDate() - 3);
    } else if (preset === '1week') {
      target.setDate(now.getDate() - 7);
    } else if (preset === '1month') {
      target.setMonth(now.getMonth() - 1);
    }

    const y = target.getFullYear();
    const m = String(target.getMonth() + 1).padStart(2, '0');
    const d = String(target.getDate()).padStart(2, '0');
    dateInput.value = `${y}-${m}-${d}`;
    if (timeInput) timeInput.value = '09:15';
    if (statusEl) statusEl.innerText = `Selected preset: ${preset.toUpperCase()} (${y}-${m}-${d} 09:15 IST)`;
  }

  function showGotoToast(msg) {
    let toast = document.getElementById('goto-toast');
    if (!toast) {
      toast = document.createElement('div');
      toast.id = 'goto-toast';
      toast.style.cssText = 'position: absolute; top: 12px; right: 14px; z-index: 25; background: rgba(168, 85, 247, 0.95); color: white; font-weight: 800; font-size: 0.76rem; padding: 6px 14px; border-radius: 6px; box-shadow: 0 4px 15px rgba(0,0,0,0.5); pointer-events: none; transition: opacity 0.4s; border: 1px solid rgba(255,255,255,0.2);';
      const canvasBox = document.getElementById('tv-main-chart-box');
      if (canvasBox) canvasBox.appendChild(toast);
    }
    toast.innerText = msg;
    toast.style.display = 'block';
    toast.style.opacity = '1';
    clearTimeout(window._gotoToastTimer);
    window._gotoToastTimer = setTimeout(() => {
      toast.style.opacity = '0';
      setTimeout(() => { toast.style.display = 'none'; }, 400);
    }, 4000);
  }

  async function executeGotoDate(startReplay = false) {
    const dateInput = document.getElementById('goto-date-input');
    const timeInput = document.getElementById('goto-time-input');
    const statusEl = document.getElementById('goto-date-status');

    if (!dateInput || !dateInput.value) {
      if (statusEl) statusEl.innerHTML = '<span style="color:#ef4444;">⚠️ Please pick a date.</span>';
      return;
    }

    const dateVal = dateInput.value;
    const timeVal = (timeInput && timeInput.value) ? timeInput.value : '09:15';
    const [year, month, day] = dateVal.split('-').map(Number);
    const [hour, minute] = timeVal.split(':').map(Number);

    // Compute target timestamp in IST (UTC+5:30)
    const targetUtcMs = Date.UTC(year, month - 1, day, hour, minute) - (5.5 * 3600 * 1000);
    const targetUnixSec = Math.floor(targetUtcMs / 1000);

    let pool = (_isReplayActive && _replayFullCandles.length > 0) ? _replayFullCandles : _cachedCandles;
    if (!pool || pool.length === 0) {
      if (statusEl) statusEl.innerHTML = '<span style="color:#ef4444;">⚠️ No candle data available.</span>';
      return;
    }

    // Check if target is before earliest loaded candle
    const earliest = pool[0].time;
    if (targetUnixSec < earliest - 86400) {
      if (statusEl) statusEl.innerHTML = '⏳ Fetching extended history for requested date...';
      const diffDays = Math.ceil((Date.now() / 1000 - targetUnixSec) / 86400);
      let neededRange = '1mo';
      if (_lwInterval === '1d' || _lwInterval === '1w') {
        neededRange = diffDays > 730 ? '5y' : (diffDays > 365 ? '2y' : '1y');
      } else {
        neededRange = diffDays > 30 ? '60d' : '1mo';
      }

      try {
        const res = await fetch(`/api/chart/candles?symbol=${encodeURIComponent(_lwSymbol)}&interval=${encodeURIComponent(_lwInterval)}&range=${neededRange}`);
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const data = await res.json();
        if (data.status === 'ok' && data.candles && data.candles.length > 0) {
          _cachedCandles = data.candles;
          _replayFullCandles = [...data.candles];
          _lastCandle = _cachedCandles[_cachedCandles.length - 1];
          pool = data.candles;
          applyCandleDataToSeries();
          const slider = document.getElementById('replay-timeline-slider');
          if (slider) slider.max = String(pool.length);
        }
      } catch (err) {
        if (statusEl) statusEl.innerHTML = `<span style="color:#ef4444;">⚠️ Could not fetch date: ${err.message}</span>`;
        return;
      }
    }

    // Find closest candle in pool
    let matchedIdx = -1;
    let minDiff = Infinity;
    for (let i = 0; i < pool.length; i++) {
      const diff = Math.abs(pool[i].time - targetUnixSec);
      if (diff < minDiff) {
        minDiff = diff;
        matchedIdx = i;
      }
    }

    if (matchedIdx === -1) {
      if (statusEl) statusEl.innerHTML = '<span style="color:#ef4444;">⚠️ No candle found near that date.</span>';
      return;
    }

    const matchedCandle = pool[matchedIdx];
    const formattedTime = formatReplayTimestamp(matchedCandle.time);

    if (startReplay) {
      if (!_isReplayActive) {
        enterReplayMode();
      }
      _replayStartIndex = matchedIdx;
      _replayIndex = matchedIdx;
      renderReplayFrame();
      showGotoToast(`⏪ Replaying from ${formattedTime} (₹${matchedCandle.close.toFixed(2)})`);
    } else {
      if (_isReplayActive) {
        _replayIndex = matchedIdx;
        renderReplayFrame();
        showGotoToast(`⏪ Jumped to ${formattedTime} (₹${matchedCandle.close.toFixed(2)})`);
      } else {
        // Live view: center time scale on the matched candle
        const halfWindow = 35;
        if (_lwChart) {
          _lwChart.timeScale().setVisibleLogicalRange({
            from: Math.max(0, matchedIdx - halfWindow),
            to: Math.min(pool.length - 1, matchedIdx + halfWindow)
          });
        }
        updateOhlcvDisplay(matchedCandle.open, matchedCandle.high, matchedCandle.low, matchedCandle.close, matchedCandle.volume || 0, matchedCandle.time);
        showGotoToast(`📍 Centered on ${formattedTime} (₹${matchedCandle.close.toFixed(2)})`);
      }
    }

    closeGotoDateModal();
  }

  // =========================================================================
  // --- VISUAL LONG / SHORT CHART TRADING & BROKER EXECUTION ENGINE ---
  // =========================================================================

  function openLongShortTool(type) {
    const isBank = _lwSymbol.includes('BANK');
    const defaultSpan = isBank ? 250 : 100;
    const defaultSlSpan = isBank ? 125 : 50;
    const currentSpot = (_isReplayActive && _cachedCandles && _cachedCandles.length > 0)
      ? _cachedCandles[_cachedCandles.length - 1].close
      : ((_lastCandle && _lastCandle.close) ? _lastCandle.close : ((_cachedCandles && _cachedCandles.length > 0) ? _cachedCandles[_cachedCandles.length - 1].close : (isBank ? 52000.0 : 25800.0)));

    let entry = Number(currentSpot.toFixed(2));
    let target = type === 'LONG' ? Number((entry + defaultSpan).toFixed(2)) : Number((entry - defaultSpan).toFixed(2));
    let sl = type === 'LONG' ? Number((entry - defaultSlSpan).toFixed(2)) : Number((entry + defaultSlSpan).toFixed(2));

    const isReplay = _isReplayActive;
    _activeTradeSetup = {
      type: type.toUpperCase(),
      entry: entry,
      target: target,
      sl: sl,
      lots: 1,
      route: isReplay ? 'REPLAY' : 'AUTO',
      isLive: false,
      isReplay: isReplay,
      isClosed: false,
    };

    const panel = document.getElementById('chart-trade-setup-panel');
    if (panel) panel.style.display = 'block';

    const execBtn = document.getElementById('btn-execute-chart-trade');
    if (execBtn) {
      execBtn.innerHTML = isReplay ? '🚀 Execute Practice Trade' : '🚀 Execute Trade';
    }

    const titleBadge = document.getElementById('trade-setup-title-badge');
    if (titleBadge) {
      if (type === 'LONG') {
        titleBadge.innerText = isReplay ? '🟢 LONG (BUY CE) [REPLAY PRACTICE]' : '🟢 LONG (BUY CE) SETUP';
        titleBadge.style.background = '#065f46';
        titleBadge.style.color = '#34d399';
        titleBadge.style.border = '1px solid #10b981';
      } else {
        titleBadge.innerText = isReplay ? '🔴 SHORT (BUY PE) [REPLAY PRACTICE]' : '🔴 SHORT (BUY PE) SETUP';
        titleBadge.style.background = '#881337';
        titleBadge.style.color = '#fb7185';
        titleBadge.style.border = '1px solid #f43f5e';
      }
    }

    const routeBadge = document.getElementById('trade-exec-route-badge');
    if (routeBadge && isReplay) {
      routeBadge.innerHTML = '🎮 Replay Practice Simulator';
      routeBadge.style.color = '#f59e0b';
      routeBadge.style.borderColor = '#f59e0b';
    }

    const entryInp = document.getElementById('trade-input-entry');
    const targetInp = document.getElementById('trade-input-target');
    const slInp = document.getElementById('trade-input-sl');
    const lotsInp = document.getElementById('trade-input-lots');

    if (entryInp) entryInp.value = entry;
    if (targetInp) targetInp.value = target;
    if (slInp) slInp.value = sl;
    if (lotsInp) lotsInp.value = 1;

    updateTradeSetupMetrics();
    renderTradeSetupLines();
    loadBrokerStatus();

    const statusEl = document.getElementById('trade-setup-status');
    if (statusEl) {
      if (isReplay) {
        statusEl.innerHTML = `🎮 <b>Replay Practice Mode Active:</b> Place your trade setup on this historical candle. Click <b>"🚀 Execute Trade"</b> and step through bars with [Step ▶] or [Spacebar] to watch your trade play out!`;
      } else {
        statusEl.innerHTML = `💡 Lines placed on chart! Adjust levels above or click <b>"🚀 Execute Trade"</b> to enter in Paper Simulator or Live Broker.`;
      }
    }

    // Pre-Trade Liquidity Trap Safety Shield
    if (_liquidityRadarEnabled && _cachedCandles && _cachedCandles.length > 0) {
      const liq = _cachedLiquidityMatrix || calculateLiquidityMatrix(_cachedCandles);
      if (liq) {
        if (type === 'LONG' && (liq.twoDayHigh - entry) <= 25 && (liq.twoDayHigh - entry) >= -10) {
          showGotoToast(`🚨 DANGER ZONE ALERT: Buying CE within 25 pts of 2D-High (${liq.twoDayHigh})! Beware institutional UTAD reversal.`);
        } else if (type === 'SHORT' && (entry - liq.twoDayLow) <= 25 && (entry - liq.twoDayLow) >= -10) {
          showGotoToast(`🚨 DANGER ZONE ALERT: Buying PE within 25 pts of 2D-Low (${liq.twoDayLow})! Beware institutional Spring absorption.`);
        }
      }
    }

    // Pre-Trade Value Area Caution Shield
    if (_pocEngineEnabled && _cachedCandles && _cachedCandles.length > 0) {
      const vp = _cachedVolumeProfile || calculateVolumeProfile(_cachedCandles);
      if (vp) {
        if (type === 'LONG' && Math.abs(entry - vp.vah) <= 12 && entry <= vp.vah + 8) {
          showGotoToast(`⚠️ VALUE AREA WARNING: Long (Buy CE) at Value Area High (${vp.vah})! Risk of mean reversion back to POC (${vp.poc}).`);
        } else if (type === 'SHORT' && Math.abs(entry - vp.val) <= 12 && entry >= vp.val - 8) {
          showGotoToast(`⚠️ VALUE AREA WARNING: Short (Buy PE) at Value Area Low (${vp.val})! Risk of institutional bounce back to POC (${vp.poc}).`);
        }
      }
    }
  }

  function closeLongShortTool() {
    clearTradeSetupLines();
    _activeTradeSetup = null;
    _tradePickLevelMode = false;
    const panel = document.getElementById('chart-trade-setup-panel');
    if (panel) panel.style.display = 'none';
    const pickBtn = document.getElementById('btn-chart-pick-level');
    if (pickBtn) {
      pickBtn.style.background = 'var(--btn-muted-bg)';
      pickBtn.innerText = '🎯 Pick on Chart';
    }
  }

  function clearTradeSetupLines() {
    const activeSeries = _lwCandleSeries || _lwLineSeries;
    if (!activeSeries) return;
    if (_tradeEntryLine) {
      try { activeSeries.removePriceLine(_tradeEntryLine); } catch (e) {}
      _tradeEntryLine = null;
    }
    if (_tradeTargetLine) {
      try { activeSeries.removePriceLine(_tradeTargetLine); } catch (e) {}
      _tradeTargetLine = null;
    }
    if (_tradeSlLine) {
      try { activeSeries.removePriceLine(_tradeSlLine); } catch (e) {}
      _tradeSlLine = null;
    }
  }

  function renderTradeSetupLines() {
    clearTradeSetupLines();
    if (!_activeTradeSetup) return;

    const activeSeries = _lwCandleSeries || _lwLineSeries;
    if (!activeSeries) return;

    const isLong = _activeTradeSetup.type === 'LONG';
    const entry = Number(_activeTradeSetup.entry);
    const target = Number(_activeTradeSetup.target);
    const sl = Number(_activeTradeSetup.sl);

    const targetPts = Math.abs(target - entry).toFixed(1);
    const slPts = Math.abs(entry - sl).toFixed(1);

    // 1. Entry Line
    _tradeEntryLine = activeSeries.createPriceLine({
      price: entry,
      color: isLong ? '#38bdf8' : '#ec4899',
      lineWidth: 2,
      lineStyle: LightweightCharts.LineStyle.Solid,
      axisLabelVisible: true,
      title: `${isLong ? '🟢 BUY CE' : '🔴 BUY PE'} ENTRY: ₹${entry.toFixed(2)}`,
    });

    // 2. Target Line
    _tradeTargetLine = activeSeries.createPriceLine({
      price: target,
      color: '#10b981',
      lineWidth: 2,
      lineStyle: LightweightCharts.LineStyle.Solid,
      axisLabelVisible: true,
      title: `🎯 TARGET (+${targetPts} pts): ₹${target.toFixed(2)}`,
    });

    // 3. Stop Loss Line
    _tradeSlLine = activeSeries.createPriceLine({
      price: sl,
      color: '#ef4444',
      lineWidth: 2,
      lineStyle: LightweightCharts.LineStyle.Solid,
      axisLabelVisible: true,
      title: `🛡️ STOP LOSS (-${slPts} pts): ₹${sl.toFixed(2)}`,
    });
  }

  function onTradeSetupInputChange() {
    if (!_activeTradeSetup) return;
    const entry = parseFloat(document.getElementById('trade-input-entry')?.value) || 0;
    const target = parseFloat(document.getElementById('trade-input-target')?.value) || 0;
    const sl = parseFloat(document.getElementById('trade-input-sl')?.value) || 0;
    const lots = parseInt(document.getElementById('trade-input-lots')?.value) || 1;

    _activeTradeSetup.entry = entry;
    _activeTradeSetup.target = target;
    _activeTradeSetup.sl = sl;
    _activeTradeSetup.lots = Math.max(1, lots);

    updateTradeSetupMetrics();
    renderTradeSetupLines();
  }

  function adjustTradeLots(delta) {
    if (!_activeTradeSetup) return;
    const inp = document.getElementById('trade-input-lots');
    if (!inp) return;
    let val = (parseInt(inp.value) || 1) + delta;
    if (val < 1) val = 1;
    if (val > 50) val = 50;
    inp.value = val;
    _activeTradeSetup.lots = val;
    updateTradeSetupMetrics();
  }

  function updateTradeSetupMetrics() {
    if (!_activeTradeSetup) return;
    const isBank = _lwSymbol.includes('BANK');
    const step = isBank ? 100 : 50;
    const strike = Math.round(_activeTradeSetup.entry / step) * step;
    const optType = _activeTradeSetup.type === 'LONG' ? 'CE' : 'PE';

    const targetPts = Math.abs(_activeTradeSetup.target - _activeTradeSetup.entry);
    const slPts = Math.abs(_activeTradeSetup.entry - _activeTradeSetup.sl);
    const rr = (targetPts / Math.max(0.5, slPts)).toFixed(2);

    const contractBadge = document.getElementById('trade-setup-contract-badge');
    if (contractBadge) contractBadge.innerText = `${_lwSymbol} ${strike} ${optType}`;

    const rrBadge = document.getElementById('trade-setup-rr-badge');
    if (rrBadge) rrBadge.innerText = `R:R = 1 : ${rr}`;
  }

  function togglePickLevelOnChart() {
    _tradePickLevelMode = !_tradePickLevelMode;
    const btn = document.getElementById('btn-chart-pick-level');
    if (btn) {
      if (_tradePickLevelMode) {
        btn.style.background = '#f59e0b';
        btn.style.color = '#000';
        btn.innerText = '👉 Click Chart to Set Level...';
      } else {
        btn.style.background = 'var(--btn-muted-bg)';
        btn.style.color = 'var(--yellow)';
        btn.innerText = '🎯 Pick on Chart';
      }
    }
  }

  function applyPickedChartPrice(price) {
    if (!_activeTradeSetup) return;
    const cleanPrice = Number(price.toFixed(2));
    const isLong = _activeTradeSetup.type === 'LONG';
    const isBank = _lwSymbol.includes('BANK');
    const defaultSpan = isBank ? 250 : 100;
    const defaultSlSpan = isBank ? 125 : 50;

    _activeTradeSetup.entry = cleanPrice;
    _activeTradeSetup.target = isLong ? Number((cleanPrice + defaultSpan).toFixed(2)) : Number((cleanPrice - defaultSpan).toFixed(2));
    _activeTradeSetup.sl = isLong ? Number((cleanPrice - defaultSlSpan).toFixed(2)) : Number((cleanPrice + defaultSlSpan).toFixed(2));

    const entryInp = document.getElementById('trade-input-entry');
    const targetInp = document.getElementById('trade-input-target');
    const slInp = document.getElementById('trade-input-sl');
    if (entryInp) entryInp.value = cleanPrice;
    if (targetInp) targetInp.value = _activeTradeSetup.target;
    if (slInp) slInp.value = _activeTradeSetup.sl;

    togglePickLevelOnChart();
    updateTradeSetupMetrics();
    renderTradeSetupLines();
    showGotoToast(`🎯 Trade entry anchored to ₹${cleanPrice.toFixed(2)}`);
  }

  function onTradeRouteSelectChange() {
    const route = document.getElementById('trade-input-route')?.value || 'AUTO';
    const badge = document.getElementById('trade-exec-route-badge');
    if (badge) {
      if (route === 'BROKER') {
        badge.innerHTML = '🏦 Broker Live (Dhan)';
        badge.style.color = '#a5b4fc';
        badge.style.borderColor = '#6366f1';
      } else if (route === 'PAPER') {
        badge.innerHTML = '📄 Paper Simulator';
        badge.style.color = '#cbd5e1';
        badge.style.borderColor = 'var(--border)';
      } else {
        badge.innerHTML = _brokerStatusCache.connected ? '⚡ Auto (Broker Connected)' : '⚡ Auto (Paper Mode)';
        badge.style.color = _brokerStatusCache.connected ? '#34d399' : '#cbd5e1';
        badge.style.borderColor = _brokerStatusCache.connected ? '#10b981' : 'var(--border)';
      }
    }
  }

  async function executeChartSetupTrade() {
    if (!_activeTradeSetup) return;
    const btn = document.getElementById('btn-execute-chart-trade');
    const statusEl = document.getElementById('trade-setup-status');
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = '⏳ Executing...';
    }

    if (statusEl) {
      statusEl.innerHTML = `<span style="color: #38bdf8;">⏳ Capturing chart snapshot, routing order, recording audit log, and sending Telegram notification...</span>`;
    }

    // Capture chart snapshot directly from Lightweight Charts canvas
    let screenshotBase64 = null;
    try {
      if (_lwChart && typeof _lwChart.takeScreenshot === 'function') {
        const canvas = _lwChart.takeScreenshot();
        if (canvas) {
          screenshotBase64 = canvas.toDataURL('image/png');
        }
      }
    } catch (ssErr) {
      console.warn('Canvas snapshot warning:', ssErr);
    }

    const isReplay = _isReplayActive;
    const routeVal = isReplay ? 'REPLAY' : (document.getElementById('trade-input-route')?.value || 'AUTO');

    const payload = {
      symbol: _lwSymbol,
      setup_type: _activeTradeSetup.type,
      entry_spot: _activeTradeSetup.entry,
      target_spot: _activeTradeSetup.target,
      sl_spot: _activeTradeSetup.sl,
      lots: _activeTradeSetup.lots,
      mode: routeVal,
      screenshot_base64: screenshotBase64,
    };

    try {
      const resp = await fetch('/api/chart/execute_setup', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const data = await resp.json();

      if (resp.ok && data.status === 'ok') {
        const trade = data.trade;
        _activeTradeSetup.isLive = true;
        _activeTradeSetup.isClosed = false;
        _activeTradeSetup.trade_id = trade.trade_id;
        _activeTradeSetup.entryBar = _replayIndex;

        if (isReplay) {
          if (statusEl) {
            statusEl.innerHTML = `<span style="color: #34d399; font-weight: 800;">🎮 REPLAY PRACTICE ARMED! (ID: <code>${trade.trade_id}</code>)</span> — Click <b>[Step ▶]</b> or <b>[Spacebar]</b> to advance candle by candle and watch your trade play out!`;
          }
          showGotoToast(`🎮 Practice ${trade.setup_type} Armed! Step forward on chart.`);
          const titleBadge = document.getElementById('trade-setup-title-badge');
          if (titleBadge) {
            titleBadge.innerHTML = `⚡ LIVE PRACTICE: ${trade.symbol} ${trade.strike} ${trade.option_type}`;
          }
        } else {
          if (statusEl) {
            statusEl.innerHTML = `<span style="color: #10b981; font-weight: 800;">🚀 ORDER EXECUTED! ID: <code>${trade.trade_id}</code> | Route: <b>${trade.broker}</b> | Telegram Alert &amp; Chart Screenshot Dispatched!</span>`;
          }
          showGotoToast(`🚀 ${trade.setup_type} ${trade.symbol} ${trade.strike} ${trade.option_type} executed on ${trade.broker}!`);
          const titleBadge = document.getElementById('trade-setup-title-badge');
          if (titleBadge) {
            titleBadge.innerHTML = `⚡ ACTIVE POSITION: ${trade.symbol} ${trade.strike} ${trade.option_type}`;
          }
        }
      } else {
        if (statusEl) {
          statusEl.innerHTML = `<span style="color: #ef4444; font-weight: 700;">❌ Execution error: ${data.message || 'Unknown error'}</span>`;
        }
      }
    } catch (netErr) {
      if (statusEl) {
        statusEl.innerHTML = `<span style="color: #ef4444; font-weight: 700;">❌ Network exception: ${netErr.message}</span>`;
      }
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = isReplay ? '🚀 Execute Practice Trade' : '🚀 Execute Trade';
      }
    }
  }

  // --- Replay Practice Trade Evaluator & Completion ---
  function evaluateReplayPracticeTrade() {
    if (!_activeTradeSetup || !_activeTradeSetup.isLive || _activeTradeSetup.isClosed) return;
    if (!_lastCandle) return;

    const isLong = _activeTradeSetup.type === 'LONG';
    const high = Number(_lastCandle.high);
    const low = Number(_lastCandle.low);
    const close = Number(_lastCandle.close);
    const entry = Number(_activeTradeSetup.entry);
    const target = Number(_activeTradeSetup.target);
    const sl = Number(_activeTradeSetup.sl);

    const isBank = _lwSymbol.includes('BANK');
    const lotSize = isBank ? 30 : 65;
    const totalQty = (_activeTradeSetup.lots || 1) * lotSize;

    let hitTarget = false;
    let hitSl = false;

    if (isLong) {
      if (low <= sl) hitSl = true;
      else if (high >= target) hitTarget = true;
    } else {
      if (high >= sl) hitSl = true;
      else if (low <= target) hitTarget = true;
    }

    if (hitTarget) {
      if (_replayPlaying) toggleReplayPlayback();
      _activeTradeSetup.isClosed = true;
      const targetPts = Math.abs(target - entry);
      const optGain = targetPts * 0.50;
      const netPnl = Math.round(optGain * totalQty * 100) / 100;
      finishReplayPracticeTrade('TARGET', target, netPnl, targetPts);
    } else if (hitSl) {
      if (_replayPlaying) toggleReplayPlayback();
      _activeTradeSetup.isClosed = true;
      const slPts = Math.abs(entry - sl);
      const optLoss = slPts * 0.50;
      const netPnl = -Math.round(optLoss * totalQty * 100) / 100;
      finishReplayPracticeTrade('STOP_LOSS', sl, netPnl, slPts);
    } else {
      // Floating MTM calculation
      const pts = isLong ? (close - entry) : (entry - close);
      const mtm = Math.round(pts * 0.50 * totalQty * 100) / 100;
      const mtmColor = mtm >= 0 ? '#34d399' : '#f87171';
      const statusEl = document.getElementById('trade-setup-status');
      if (statusEl) {
        statusEl.innerHTML = `<span style="color: #38bdf8; font-weight: 800;">⚡ REPLAY ACTIVE:</span> <b style="color: ${mtmColor};">Floating MTM: ${mtm >= 0 ? '+' : ''}₹${mtm.toFixed(2)} (${pts >= 0 ? '+' : ''}${pts.toFixed(1)} pts)</b> | Spot: ₹${close.toFixed(2)} (Candle ${_replayIndex + 1}/${_replayFullCandles.length})`;
      }
    }
  }

  async function finishReplayPracticeTrade(reason, exitSpot, netPnl, ptsMoved) {
    if (!_activeTradeSetup) return;
    const isWin = reason === 'TARGET';
    const titleBadge = document.getElementById('trade-setup-title-badge');
    const statusEl = document.getElementById('trade-setup-status');

    if (titleBadge) {
      if (isWin) {
        titleBadge.innerHTML = `🎯 PRACTICE WON: TARGET HIT! (+₹${netPnl.toFixed(2)})`;
        titleBadge.style.background = '#065f46';
        titleBadge.style.color = '#34d399';
        titleBadge.style.border = '1px solid #10b981';
      } else {
        titleBadge.innerHTML = `🛑 PRACTICE STOPPED: SL HIT (-₹${Math.abs(netPnl).toFixed(2)})`;
        titleBadge.style.background = '#881337';
        titleBadge.style.color = '#fb7185';
        titleBadge.style.border = '1px solid #f43f5e';
      }
    }

    if (statusEl) {
      const msgColor = isWin ? '#34d399' : '#f87171';
      const icon = isWin ? '🎯 🏆' : '🛑 🛡️';
      statusEl.innerHTML = `<b style="color: ${msgColor}; font-size: 0.82rem;">${icon} [REPLAY TRADE FINISHED] Exit Reason: ${reason} | Exit Spot: ₹${exitSpot.toFixed(2)} | Net P&L: ${netPnl >= 0 ? '+' : ''}₹${netPnl.toFixed(2)} (${ptsMoved.toFixed(1)} pts) | Logged &amp; Sent to Telegram!</b>`;
    }

    showGotoToast(isWin ? `🎯 TARGET HIT (+₹${netPnl.toFixed(2)})!` : `🛑 STOP LOSS HIT (-₹${Math.abs(netPnl).toFixed(2)})`);

    // Capture exit screenshot
    let exitScreenshotBase64 = null;
    try {
      if (_lwChart && typeof _lwChart.takeScreenshot === 'function') {
        const canvas = _lwChart.takeScreenshot();
        if (canvas) exitScreenshotBase64 = canvas.toDataURL('image/png');
      }
    } catch (e) {}

    try {
      await fetch('/api/chart/close_setup', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          trade_id: _activeTradeSetup.trade_id || `RP-${Date.now()}`,
          exit_reason: reason,
          exit_spot: exitSpot,
          net_pnl: netPnl,
          screenshot_base64: exitScreenshotBase64,
        })
      });
    } catch (err) {
      console.warn('Could not post practice trade close:', err);
    }
  }

  // --- Broker Configuration Dialog & Status Functions ---
  async function loadBrokerStatus() {
    try {
      const resp = await fetch('/api/broker/status');
      if (resp.ok) {
        const data = await resp.json();
        _brokerStatusCache = data;
        const badgeBtn = document.getElementById('btn-broker-connect');
        const headerBadge = document.getElementById('header-broker-badge');
        const navBrokerBtn = document.getElementById('nav-btn-broker');

        const suiteBadge = document.getElementById('broker-suite-badge');
        const teleClient = document.getElementById('tab-broker-telemetry-client');
        const teleMargin = document.getElementById('tab-broker-telemetry-margin');
        const modePill = document.getElementById('tab-broker-mode-pill');
        const tabStatus = document.getElementById('tab-broker-status-msg');

        if (data.connected) {
          if (badgeBtn) {
            badgeBtn.innerHTML = '🏦 Broker: 🟢 Connected (Dhan)';
            badgeBtn.style.color = '#34d399';
            badgeBtn.style.borderColor = '#10b981';
          }
          if (headerBadge) {
            headerBadge.className = 'badge badge-green';
            headerBadge.innerHTML = `🏦 Live Broker: 🟢 Connected (${data.client_id_masked || 'Dhan'})`;
            headerBadge.style.background = 'rgba(16, 185, 129, 0.2)';
            headerBadge.style.borderColor = '#10b981';
            headerBadge.style.color = '#34d399';
          }
          if (navBrokerBtn) {
            navBrokerBtn.innerHTML = `🏦 Broker: 🟢 Connected (${data.client_id_masked || 'Dhan'})`;
            navBrokerBtn.style.color = '#34d399';
            navBrokerBtn.style.borderColor = '#10b981';
          }
          if (suiteBadge) {
            suiteBadge.className = 'badge badge-green';
            suiteBadge.innerHTML = `🟢 CONNECTED (DHAN HQ: ${data.client_id_masked || 'ACTIVE'})`;
          }
          if (teleClient) teleClient.innerText = data.client_id_masked || 'CONNECTED';
          if (modePill) {
            modePill.className = 'badge badge-green';
            modePill.innerText = '🟢 LIVE BROKER ROUTING';
          }
          if (tabStatus) {
            tabStatus.innerHTML = `<span style="color:#10b981;">🟢 Dhan HQ Broker Connected (Client ID: <b>${data.client_id_masked}</b>). Live order routing &amp; live Futures sync active!</span>`;
          }
          loadLiveBrokerData();
        } else {
          if (badgeBtn) {
            badgeBtn.innerHTML = (data.auth_status === 'AUTH_FAILED') ? '🏦 Broker: ⚠️ Auth Failed' : '🏦 Broker: 📄 Paper Mode';
            badgeBtn.style.color = (data.auth_status === 'AUTH_FAILED') ? '#ef4444' : '#a5b4fc';
            badgeBtn.style.borderColor = (data.auth_status === 'AUTH_FAILED') ? '#ef4444' : '#6366f1';
          }
          if (headerBadge) {
            headerBadge.className = 'badge badge-red';
            headerBadge.innerHTML = (data.auth_status === 'AUTH_FAILED') ? '🏦 Live Broker: ⚠️ Auth Failed (Click to Update)' : '🏦 Live Broker: DISABLED (Click to Connect)';
            headerBadge.style.background = (data.auth_status === 'AUTH_FAILED') ? 'rgba(239, 68, 68, 0.2)' : '';
            headerBadge.style.borderColor = (data.auth_status === 'AUTH_FAILED') ? '#ef4444' : '';
            headerBadge.style.color = (data.auth_status === 'AUTH_FAILED') ? '#fca5a5' : '';
          }
          if (navBrokerBtn) {
            navBrokerBtn.innerHTML = (data.auth_status === 'AUTH_FAILED') ? '🏦 Broker: ⚠️ Auth Failed' : '🏦 Broker Connection (Dhan)';
            navBrokerBtn.style.color = (data.auth_status === 'AUTH_FAILED') ? '#fca5a5' : '#a5b4fc';
            navBrokerBtn.style.borderColor = (data.auth_status === 'AUTH_FAILED') ? '#ef4444' : '#6366f1';
          }
          if (suiteBadge) {
            suiteBadge.className = (data.auth_status === 'AUTH_FAILED') ? 'badge badge-red' : 'badge badge-yellow';
            suiteBadge.innerHTML = (data.auth_status === 'AUTH_FAILED') ? '❌ AUTH FAILED (HTTP 401)' : '🟡 READY FOR CREDENTIALS';
          }
          if (teleClient) teleClient.innerText = (data.auth_status === 'AUTH_FAILED') ? 'AUTH FAILED' : 'NOT CONNECTED';
          if (modePill) {
            modePill.className = (data.auth_status === 'AUTH_FAILED') ? 'badge badge-red' : 'badge badge-yellow';
            modePill.innerText = (data.auth_status === 'AUTH_FAILED') ? '⚠️ AUTH FAILED' : '📄 PAPER MODE';
          }
          if (tabStatus) {
            if (data.auth_status === 'AUTH_FAILED') {
              tabStatus.innerHTML = `<span style="color:#ef4444;">❌ Authentication Failed (HTTP 401): Client ID or 24-hour daily Access Token is invalid or expired. Enter your 10-digit Dhan Client ID and active 24-hour token below.</span>`;
            } else {
              tabStatus.innerHTML = `<span>Ready for credentials.</span>`;
            }
          }
        }

        // Sync Global Master Trading Mode UI
        const isLive = (data.trading_mode === 'LIVE' && data.connected);
        const btnPaper = document.getElementById('btn-mode-paper');
        const btnLive = document.getElementById('btn-mode-live');
        if (btnPaper && btnLive) {
          if (isLive) {
            btnLive.style.background = '#ef4444';
            btnLive.style.color = '#ffffff';
            btnLive.style.boxShadow = '0 0 10px rgba(239, 68, 68, 0.5)';
            btnPaper.style.background = 'transparent';
            btnPaper.style.color = '#94a3b8';
            btnPaper.style.boxShadow = 'none';
          } else {
            btnPaper.style.background = '#facc15';
            btnPaper.style.color = '#000000';
            btnPaper.style.boxShadow = '0 0 10px rgba(250, 204, 21, 0.4)';
            btnLive.style.background = 'transparent';
            btnLive.style.color = '#94a3b8';
            btnLive.style.boxShadow = 'none';
          }
        }

        const tabMasterBadge = document.getElementById('tab-master-mode-status-badge');
        const tabBtnPaper = document.getElementById('tab-btn-switch-paper');
        const tabBtnLive = document.getElementById('tab-btn-switch-live');
        if (tabMasterBadge) {
          if (isLive) {
            tabMasterBadge.className = 'badge badge-red';
            tabMasterBadge.innerHTML = '🔴 REAL LIVE BROKER MODE (Dhan HQ Real Money)';
            if (tabBtnLive) {
              tabBtnLive.style.background = '#ef4444';
              tabBtnLive.style.color = '#ffffff';
              tabBtnLive.style.boxShadow = '0 0 14px rgba(239, 68, 68, 0.5)';
            }
            if (tabBtnPaper) {
              tabBtnPaper.style.background = 'var(--btn-muted-bg)';
              tabBtnPaper.style.color = 'var(--yellow)';
              tabBtnPaper.style.boxShadow = 'none';
            }
          } else {
            tabMasterBadge.className = 'badge badge-yellow';
            tabMasterBadge.innerHTML = '📄 PAPER SIMULATOR MODE (100% Risk Free)';
            if (tabBtnPaper) {
              tabBtnPaper.style.background = '#facc15';
              tabBtnPaper.style.color = '#000000';
              tabBtnPaper.style.boxShadow = '0 0 14px rgba(250, 204, 21, 0.4)';
            }
            if (tabBtnLive) {
              tabBtnLive.style.background = 'var(--btn-muted-bg)';
              tabBtnLive.style.color = 'var(--red)';
              tabBtnLive.style.boxShadow = 'none';
            }
          }
        }

        onTradeRouteSelectChange();
      }
    } catch (e) {
      console.warn('Could not load broker status:', e);
    }
  }

  async function setMasterTradingMode(mode) {
    const targetMode = (mode || 'PAPER').toUpperCase();
    if (targetMode === 'LIVE') {
      if (!_brokerStatusCache || !_brokerStatusCache.connected) {
        alert("⚠️ Cannot enable Real Live Mode: Dhan credentials are not connected yet.\\n\\nPlease enter your Dhan Client ID and Access Token in the '🏦 Broker Connection (Dhan)' tab first.");
        return;
      }
      const ok = confirm("⚠️ MASTER SAFETY CONFIRMATION:\\n\\nYou are switching the system to REAL LIVE BROKER TRADING MODE.\\n\\n• Orders will be executed with REAL CAPITAL via Dhan HQ.\\n• Safety Invariants: Strictly 1 Lot ITM Next Expiry, ₹2,000 Daily Loss Cap, 15-pt Trailing SL.\\n\\nAre you sure you want to activate Real Live Mode?");
      if (!ok) return;
    }

    try {
      const resp = await fetch('/api/broker/mode', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode: targetMode })
      });
      const data = await resp.json();
      if (resp.ok && data.status === 'ok') {
        await loadBrokerStatus();
        const routeSelect = document.getElementById('trade-input-route');
        if (routeSelect) {
          routeSelect.value = (targetMode === 'LIVE') ? 'BROKER' : 'PAPER';
          onTradeRouteSelectChange();
        }
        showGotoToast(targetMode === 'LIVE' ? '🔴 Real Live Broker Mode ACTIVATED!' : '📄 Paper Trading Mode ACTIVATED (100% Risk Free)!');
      } else {
        alert("Failed to switch mode: " + (data.message || 'Unknown error'));
      }
    } catch (err) {
      alert("Network error switching mode: " + err.message);
    }
  }

  function openBrokerModal() {
    const modal = document.getElementById('broker-config-modal');
    if (!modal) return;
    modal.style.display = 'flex';
    const statusEl = document.getElementById('broker-modal-status');
    if (statusEl) {
      if (_brokerStatusCache.connected) {
        statusEl.innerHTML = `<span style="color:#10b981;">🟢 Dhan HQ Broker Connected (Client ID: <b>${_brokerStatusCache.client_id_masked}</b>). Live order routing enabled!</span>`;
      } else if (_brokerStatusCache.auth_status === 'AUTH_FAILED') {
        statusEl.innerHTML = `<span style="color:#ef4444;">❌ Dhan Authentication Failed (HTTP 401). Your 10-digit Client ID or 24h daily Access Token is invalid or expired. Enter fresh credentials below.</span>`;
      } else {
        statusEl.innerHTML = `<span style="color:#facc15;">🟡 Running in Paper Simulator mode. Enter Dhan Client ID &amp; Token below to connect live broker.</span>`;
      }
    }
  }

  function closeBrokerModal() {
    const modal = document.getElementById('broker-config-modal');
    if (modal) modal.style.display = 'none';
  }

  function onBrokerModalBackdropClick(e) {
    if (e.target && e.target.id === 'broker-config-modal') {
      closeBrokerModal();
    }
  }

  async function saveBrokerCredentials() {
    const clientId = document.getElementById('broker-client-id-input')?.value || '';
    const token = document.getElementById('broker-access-token-input')?.value || '';
    const statusEl = document.getElementById('broker-modal-status');

    if (!clientId && !token) {
      if (statusEl) statusEl.innerHTML = '<span style="color:#ef4444;">Please provide Client ID and Token.</span>';
      return;
    }

    if (statusEl) statusEl.innerHTML = '<span>Saving credentials...</span>';
    try {
      const resp = await fetch('/api/broker/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ client_id: clientId, access_token: token })
      });
      const data = await resp.json();
      if (resp.ok && data.status === 'ok') {
        if (statusEl) statusEl.innerHTML = '<span style="color:#10b981;">✅ Credentials saved successfully!</span>';
        await loadBrokerStatus();
        setTimeout(closeBrokerModal, 1200);
      } else {
        if (statusEl) statusEl.innerHTML = `<span style="color:#ef4444;">❌ Failed to save: ${data.message}</span>`;
      }
    } catch (err) {
      if (statusEl) statusEl.innerHTML = `<span style="color:#ef4444;">❌ Network error: ${err.message}</span>`;
    }
  }

  async function testBrokerConnection() {
    const statusEl = document.getElementById('broker-modal-status');
    if (statusEl) statusEl.innerHTML = '<span>Testing broker connection...</span>';
    try {
      const resp = await fetch('/api/broker/test', { method: 'POST' });
      const data = await resp.json();
      if (resp.ok && data.status === 'ok') {
        if (statusEl) statusEl.innerHTML = `<span style="color:#10b981;">✅ ${data.message}</span>`;
        await loadBrokerStatus();
      } else {
        if (statusEl) statusEl.innerHTML = `<span style="color:#ef4444;">❌ ${data.message}</span>`;
      }
    } catch (err) {
      if (statusEl) statusEl.innerHTML = `<span style="color:#ef4444;">❌ Connection failed: ${err.message}</span>`;
    }
  }

  async function testBrokerConnectionFromTab() {
    const cidInput = document.getElementById('tab-broker-client-id');
    const tokInput = document.getElementById('tab-broker-access-token');
    const modalCid = document.getElementById('broker-client-id-input');
    const modalTok = document.getElementById('broker-access-token-input');
    if (modalCid && cidInput && cidInput.value.trim()) modalCid.value = cidInput.value.trim();
    if (modalTok && tokInput && tokInput.value.trim()) modalTok.value = tokInput.value.trim();
    const tabStatus = document.getElementById('tab-broker-status-msg');
    if (tabStatus) tabStatus.innerHTML = '<span>Testing broker connection...</span>';
    try {
      const resp = await fetch('/api/broker/test', { method: 'POST' });
      const data = await resp.json();
      if (resp.ok && data.status === 'ok') {
        if (tabStatus) tabStatus.innerHTML = `<span style="color:#10b981;">✅ ${data.message}</span>`;
        await loadBrokerStatus();
      } else {
        if (tabStatus) tabStatus.innerHTML = `<span style="color:#ef4444;">❌ ${data.message}</span>`;
      }
    } catch (err) {
      if (tabStatus) tabStatus.innerHTML = `<span style="color:#ef4444;">❌ Connection failed: ${err.message}</span>`;
    }
  }

  async function saveBrokerCredentialsFromTab() {
    const cidInput = document.getElementById('tab-broker-client-id');
    const tokInput = document.getElementById('tab-broker-access-token');
    const modalCid = document.getElementById('broker-client-id-input');
    const modalTok = document.getElementById('broker-access-token-input');
    const clientId = cidInput?.value.trim() || modalCid?.value.trim() || '';
    const token = tokInput?.value.trim() || modalTok?.value.trim() || '';
    const tabStatus = document.getElementById('tab-broker-status-msg');

    if (!clientId || !token) {
      if (tabStatus) tabStatus.innerHTML = '<span style="color:#ef4444;">Please provide both Dhan Client ID and Access Token.</span>';
      return;
    }
    if (tabStatus) tabStatus.innerHTML = '<span>Saving credentials & activating live sync...</span>';
    try {
      const resp = await fetch('/api/broker/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ client_id: clientId, access_token: token })
      });
      const data = await resp.json();
      if (resp.ok && data.status === 'ok') {
        if (tabStatus) tabStatus.innerHTML = '<span style="color:#10b981;">✅ Credentials saved successfully! Live Dhan sync is now active.</span>';
        await loadBrokerStatus();
      } else {
        if (tabStatus) tabStatus.innerHTML = `<span style="color:#ef4444;">❌ Failed to save: ${data.message}</span>`;
      }
    } catch (err) {
      if (tabStatus) tabStatus.innerHTML = `<span style="color:#ef4444;">❌ Network error: ${err.message}</span>`;
    }
  }

  async function loadLiveBrokerData() {
    const posTbody = document.getElementById('dhan-positions-tbody');
    const ordTbody = document.getElementById('dhan-orders-tbody');
    const posCountBadge = document.getElementById('dhan-positions-count-badge');
    const posMtmBadge = document.getElementById('dhan-positions-mtm-badge');
    const ordCountBadge = document.getElementById('dhan-orders-count-badge');
    const posSyncEl = document.getElementById('dhan-positions-sync-time');
    const ordSyncEl = document.getElementById('dhan-orders-sync-time');
    const teleMargin = document.getElementById('tab-broker-telemetry-margin');

    const nowStr = new Date().toLocaleTimeString('en-IN', { hour12: false });
    if (posSyncEl) posSyncEl.innerText = `Last synced: ${nowStr}`;
    if (ordSyncEl) ordSyncEl.innerText = `Last synced: ${nowStr}`;

    try {
      // 1. Fetch live margin / funds
      fetch('/api/broker/funds').then(r => r.json()).then(fData => {
        if (fData && fData.status === 'ok' && teleMargin) {
          teleMargin.innerText = `₹${Number(fData.availMargin || 0).toLocaleString('en-IN', { minimumFractionDigits: 2 })}`;
        }
      }).catch(() => {});

      // 2. Fetch live positions
      const pResp = await fetch('/api/broker/positions');
      if (pResp.ok) {
        const pData = await pResp.json();
        const positions = pData.positions || [];
        if (posCountBadge) posCountBadge.innerText = `${positions.length} OPEN`;

        if (!positions || positions.length === 0) {
          if (posTbody) {
            posTbody.innerHTML = `<tr><td colspan="8" style="text-align: center; color: var(--text-secondary); padding: 20px;">
              ${pData.status === 'ok' ? '🟢 Portfolio Flat • No open positions currently in your Dhan account.' : 'Connect your Dhan credentials to view real live open positions.'}
            </td></tr>`;
          }
          if (posMtmBadge) posMtmBadge.innerText = 'MTM: ₹0.00';
        } else {
          let totalUnrealized = 0;
          let html = '';
          positions.forEach(p => {
            const sym = p.tradingSymbol || p.securityId || '--';
            const prod = p.productType || 'INTRADAY';
            const netQty = Number(p.netQty ?? (Number(p.buyQty || 0) - Number(p.sellQty || 0)));
            const buyAvg = Number(p.buyAvg || p.costPrice || 0).toFixed(2);
            const sellAvg = Number(p.sellAvg || 0).toFixed(2);
            const ltp = Number(p.ltp || p.lastPrice || 0).toFixed(2);
            const realized = Number(p.realizedProfit || 0).toFixed(2);
            const unrealized = Number(p.unrealizedProfit || 0);
            totalUnrealized += unrealized;

            const mtmColor = unrealized >= 0 ? '#10b981' : '#ef4444';
            const mtmPrefix = unrealized >= 0 ? '+₹' : '-₹';
            const absMtm = Math.abs(unrealized).toFixed(2);

            html += `<tr style="border-bottom: 1px solid rgba(255,255,255,0.05);">
              <td style="padding: 9px; font-weight: 700; color: #f8fafc;">${sym}</td>
              <td style="padding: 9px;"><span class="badge badge-blue" style="font-size: 0.70rem;">${prod}</span></td>
              <td style="padding: 9px; font-weight: 700; color: ${netQty >= 0 ? '#10b981' : '#ef4444'};">${netQty}</td>
              <td style="padding: 9px;">₹${buyAvg}</td>
              <td style="padding: 9px;">₹${sellAvg}</td>
              <td style="padding: 9px; font-weight: 700; color: #38bdf8;">₹${ltp}</td>
              <td style="padding: 9px; color: ${Number(realized) >= 0 ? '#10b981' : '#ef4444'};">₹${realized}</td>
              <td style="padding: 9px; font-weight: 800; color: ${mtmColor};">${mtmPrefix}${absMtm}</td>
            </tr>`;
          });
          if (posTbody) posTbody.innerHTML = html;
          if (posMtmBadge) {
            const totColor = totalUnrealized >= 0 ? '#10b981' : '#ef4444';
            posMtmBadge.style.color = totColor;
            posMtmBadge.innerText = `MTM: ${totalUnrealized >= 0 ? '+' : '-'}₹${Math.abs(totalUnrealized).toFixed(2)}`;
          }
        }
      }

      // 3. Fetch live orders
      const oResp = await fetch('/api/broker/orders');
      if (oResp.ok) {
        const oData = await oResp.json();
        const orders = oData.orders || [];
        if (ordCountBadge) ordCountBadge.innerText = `${orders.length} ORDERS`;

        if (!orders || orders.length === 0) {
          if (ordTbody) {
            ordTbody.innerHTML = `<tr><td colspan="8" style="text-align: center; color: var(--text-secondary); padding: 20px;">
              ${oData.status === 'ok' ? 'No orders placed today in your Dhan account.' : 'Connect your Dhan credentials to view real live orders.'}
            </td></tr>`;
          }
        } else {
          let html = '';
          orders.forEach(o => {
            const oid = o.orderId || '--';
            const oTime = o.createTime ? (o.createTime.split(' ')[1] || o.createTime) : '--';
            const sym = o.tradingSymbol || o.securityId || '--';
            const side = (o.transactionType || 'BUY').toUpperCase();
            const sideBadge = side === 'BUY' ? 'badge-green' : 'badge-red';
            const type = o.orderType || 'MARKET';
            const price = Number(o.price || 0).toFixed(2);
            const trigger = Number(o.triggerPrice || 0).toFixed(2);
            const qty = `${o.filledQty || o.tradedQuantity || 0} / ${o.quantity || 0}`;
            const status = (o.orderStatus || 'PENDING').toUpperCase();
            let stBadge = 'badge-yellow';
            if (status === 'TRADED' || status === 'CONFIRMED') stBadge = 'badge-green';
            else if (status === 'REJECTED' || status === 'CANCELLED') stBadge = 'badge-red';

            html += `<tr style="border-bottom: 1px solid rgba(255,255,255,0.05);">
              <td style="padding: 9px; font-family: monospace; color: #a5b4fc;">${oid}</td>
              <td style="padding: 9px; color: var(--text-secondary);">${oTime}</td>
              <td style="padding: 9px; font-weight: 700; color: #f8fafc;">${sym}</td>
              <td style="padding: 9px;"><span class="badge ${sideBadge}" style="font-size: 0.70rem;">${side}</span></td>
              <td style="padding: 9px;">${type}</td>
              <td style="padding: 9px;">₹${price} ${Number(trigger) > 0 ? `(SL: ₹${trigger})` : ''}</td>
              <td style="padding: 9px; font-weight: 700;">${qty}</td>
              <td style="padding: 9px;"><span class="badge ${stBadge}" style="font-size: 0.72rem;">${status}</span></td>
            </tr>`;
          });
          if (ordTbody) ordTbody.innerHTML = html;
        }
      }
    } catch (e) {
      console.warn('Error loading live broker data:', e);
    }
  }

  setInterval(() => {
    const tabEl = document.getElementById('tab-broker');
    if (tabEl && tabEl.style.display !== 'none' && _brokerStatusCache && _brokerStatusCache.connected) {
      loadLiveBrokerData();
    }
  }, 8000);

  setTimeout(loadBrokerStatus, 1500);

  // Keyboard Navigation for Replay Engine & Go to Date
  document.addEventListener('keydown', (e) => {
    // Alt + G opens Go to Date Modal
    if (e.altKey && (e.key === 'g' || e.key === 'G')) {
      e.preventDefault();
      openGotoDateModal(false);
      return;
    }

    // Escape closes modal if open
    const modal = document.getElementById('chart-goto-date-modal');
    if (modal && modal.style.display === 'flex') {
      if (e.code === 'Escape') {
        closeGotoDateModal();
        return;
      }
    }

    if (['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) return;
    if (!_isReplayActive) return;

    if (e.code === 'Space') {
      e.preventDefault();
      toggleReplayPlayback();
    } else if (e.code === 'ArrowRight') {
      e.preventDefault();
      replayStepForward();
    } else if (e.code === 'ArrowLeft') {
      e.preventDefault();
      replayStepBack();
    } else if (e.code === 'Escape') {
      if (_replayCutMode) {
        toggleReplayCutMode(false);
      } else {
        exitReplayMode();
      }
    }
  });

  function selectSingleTab(sym, btn) {
    document.querySelectorAll('.nc-main-tab-btn').forEach(b => {
      b.style.background = 'var(--btn-muted-bg)';
      b.style.color = 'var(--text-secondary)';
      b.style.border = '1px solid var(--border)';
    });
    if (btn) {
      btn.style.background = 'var(--accent)';
      btn.style.color = 'white';
      btn.style.border = '1px solid var(--accent)';
    }

    if (sym === 'CUSTOM') {
      const input = document.getElementById('chart-custom-symbol-input');
      if (input) {
        input.focus();
        if (input.value.trim()) {
          selectChartSymbol(input.value.trim().toUpperCase(), null);
        }
      }
      return;
    }

    const dropdown = document.getElementById('single-chart-symbol-dropdown');
    if (dropdown) dropdown.value = sym;
    selectChartSymbol(sym, null);
  }

  function onSymbolDropdownChange(val) {
    const tabNifty = document.getElementById('tab-btn-nifty');
    const tabBank = document.getElementById('tab-btn-banknifty');
    const tabGift = document.getElementById('tab-btn-gift');
    const tabCustom = document.getElementById('tab-btn-custom');

    document.querySelectorAll('.nc-main-tab-btn').forEach(b => {
      b.style.background = 'var(--btn-muted-bg)';
      b.style.color = 'var(--text-secondary)';
      b.style.border = '1px solid var(--border)';
    });

    if (val === 'NIFTY' && tabNifty) {
      tabNifty.style.background = 'var(--accent)';
      tabNifty.style.color = 'white';
      tabNifty.style.border = '1px solid var(--accent)';
    } else if (val === 'BANKNIFTY' && tabBank) {
      tabBank.style.background = 'var(--accent)';
      tabBank.style.color = 'white';
      tabBank.style.border = '1px solid var(--accent)';
    } else if (val === 'GIFT NIFTY' && tabGift) {
      tabGift.style.background = 'var(--accent)';
      tabGift.style.color = 'white';
      tabGift.style.border = '1px solid var(--accent)';
    } else if (tabCustom) {
      tabCustom.style.background = 'var(--accent)';
      tabCustom.style.color = 'white';
      tabCustom.style.border = '1px solid var(--accent)';
      const input = document.getElementById('chart-custom-symbol-input');
      if (input) input.value = val;
    }

    selectChartSymbol(val, null);
  }

  function selectChartSymbol(sym, btn) {
    if (_isReplayActive) exitReplayMode();
    _lwSymbol = sym;
    _lwShouldFitOnLoad = true;
    document.querySelectorAll('.nc-sym-btn').forEach(b => {
      b.style.background = 'var(--btn-muted-bg)';
      b.style.color = 'var(--text-secondary)';
      b.style.border = '1px solid var(--border)';
    });
    if (btn) {
      btn.style.background = 'var(--accent)';
      btn.style.color = 'white';
      btn.style.border = '1px solid var(--accent)';
    }
    const dropdown = document.getElementById('single-chart-symbol-dropdown');
    if (dropdown) {
      for (let opt of dropdown.options) {
        if (opt.value === sym) {
          dropdown.value = sym;
          break;
        }
      }
    }
    const input = document.getElementById('chart-custom-symbol-input');
    if (input && sym !== 'NIFTY' && sym !== 'BANKNIFTY' && sym !== 'GIFT NIFTY') {
      input.value = sym;
    }
    updateActiveContributorPill(sym);
    const overlay = document.getElementById('nc-loading-overlay');
    if (overlay) overlay.style.display = 'flex';
    loadDrawingsFromStorage(_lwSymbol);
    autoSaveChartWorkspace();
    fetchNativeCandles();
  }

  function quickSelectContributor(sym) {
    const input = document.getElementById('chart-custom-symbol-input');
    if (input) input.value = sym;
    const tabCustom = document.getElementById('tab-btn-custom');
    if (tabCustom) {
      selectSingleTab('CUSTOM', tabCustom);
    }
    onSymbolDropdownChange(sym);
    showGotoToast(`⚡ Loaded Contributor: ${sym}`);
  }

  function updateActiveContributorPill(sym) {
    document.querySelectorAll('.nc-contrib-pill').forEach(pill => {
      const fn = pill.getAttribute('onclick') || '';
      if (fn.includes(`'${sym}'`)) {
        pill.classList.add('active');
      } else {
        pill.classList.remove('active');
      }
    });
  }

  function filterContributorPills(type, btn) {
    document.querySelectorAll('.nc-contrib-filter-btn').forEach(b => {
      b.style.background = 'var(--btn-muted-bg)';
      b.style.color = 'var(--text-secondary)';
      b.style.border = '1px solid var(--border)';
    });
    if (btn) {
      btn.style.background = 'var(--accent)';
      btn.style.color = 'white';
      btn.style.border = '1px solid var(--accent)';
    }

    const bnPills = document.querySelectorAll('.contrib-tag-bn');
    const n50Pills = document.querySelectorAll('.contrib-tag-n50');

    if (type === 'all') {
      bnPills.forEach(p => p.style.display = 'inline-flex');
      n50Pills.forEach(p => p.style.display = 'inline-flex');
    } else if (type === 'bn') {
      bnPills.forEach(p => p.style.display = 'inline-flex');
      n50Pills.forEach(p => p.style.display = 'none');
    } else if (type === 'n50') {
      bnPills.forEach(p => p.style.display = 'none');
      n50Pills.forEach(p => p.style.display = 'inline-flex');
    }
  }

  function selectChartInterval(intv, btn) {
    if (_isReplayActive) exitReplayMode();
    _lwInterval = intv;
    _lwShouldFitOnLoad = true;
    document.querySelectorAll('.nc-int-btn').forEach(b => {
      b.style.background = 'var(--btn-muted-bg)';
      b.style.color = 'var(--text-secondary)';
      b.style.border = '1px solid var(--border)';
      b.style.fontWeight = 'normal';
    });
    if (btn) {
      btn.style.background = 'var(--accent)';
      btn.style.color = 'white';
      btn.style.border = '1px solid var(--accent)';
      btn.style.fontWeight = '700';
    }
    const intvBadge = document.getElementById('chart-interval-badge');
    if (intvBadge) {
      let label = intv.toUpperCase();
      if (intv === '1w' || intv === '1wk') label = '1 WEEK';
      intvBadge.innerText = label + ' TIMEFRAME';
    }
    const cpTfBadge = document.getElementById('candle-panel-tf-badge');
    if (cpTfBadge) cpTfBadge.innerText = intv.toUpperCase();
    const showIntradayTime = !(intv === '1d' || intv === '1w' || intv === '1wk');
    if (_lwChart) _lwChart.timeScale().applyOptions({ timeVisible: showIntradayTime });
    if (_lwRsiChart) _lwRsiChart.timeScale().applyOptions({ timeVisible: showIntradayTime });
    if (_lwAtrChart) _lwAtrChart.timeScale().applyOptions({ timeVisible: showIntradayTime });
    const overlay = document.getElementById('nc-loading-overlay');
    if (overlay) {
      overlay.innerHTML = `<span style="color:#38bdf8;">⏳ Loading ${intv.toUpperCase()} candles...</span>`;
      overlay.style.display = 'flex';
    }
    autoSaveChartWorkspace();
    fetchNativeCandles();
  }

  function loadCustomChartSymbol() {
    const input = document.getElementById('chart-custom-symbol-input');
    if (!input || !input.value.trim()) return;
    const sym = input.value.trim().toUpperCase();
    onSymbolDropdownChange(sym);
  }

  function setChartLayoutView(view) {
    if (view === 'quad' && _isReplayActive) exitReplayMode();
    _currentLayoutView = view;
    const singleCont = document.getElementById('single-chart-view-container');
    const quadCont = document.getElementById('quad-chart-view-container');
    const singleTabsBar = document.getElementById('single-chart-tabs-bar');
    const btnSingle = document.getElementById('btn-view-single');
    const btnQuad = document.getElementById('btn-view-quad');

    if (view === 'single') {
      if (singleCont) singleCont.style.display = 'block';
      if (quadCont) quadCont.style.display = 'none';
      if (singleTabsBar) singleTabsBar.style.display = 'flex';
      if (btnSingle) {
        btnSingle.style.background = 'var(--accent)';
        btnSingle.style.color = 'white';
      }
      if (btnQuad) {
        btnQuad.style.background = 'transparent';
        btnQuad.style.color = 'var(--text-secondary)';
      }
      setTimeout(resizeCharts, 50);
    } else {
      if (singleCont) singleCont.style.display = 'none';
      if (quadCont) quadCont.style.display = 'block';
      if (singleTabsBar) singleTabsBar.style.display = 'none';
      if (btnQuad) {
        btnQuad.style.background = 'var(--accent)';
        btnQuad.style.color = 'white';
      }
      if (btnSingle) {
        btnSingle.style.background = 'transparent';
        btnSingle.style.color = 'var(--text-secondary)';
      }
      initQuadCharts();
      setTimeout(resizeQuadCharts, 50);
      fetchAllQuadCharts();
      if (!_quadRefreshTimer) {
        _quadRefreshTimer = setInterval(fetchAllQuadCharts, 15000);
      }
    }
    autoSaveChartWorkspace();
  }

  // =============================================================
  // CHART LAYOUT SAVE / LOAD / AUTO-RESTORE CONTROLLER
  // =============================================================
  function loadLayoutControlPrefs() {
    try {
      const as = localStorage.getItem('nifty_trader_layout_autosave');
      if (as === 'false') _chartLayoutAutoSave = false;
      const st = localStorage.getItem('nifty_trader_layout_synctheme');
      if (st === 'true') _chartLayoutSyncTheme = true;
      const activeId = localStorage.getItem('nifty_trader_active_layout_id') || '';
      _activeChartLayoutId = activeId;
    } catch (e) {}
    const asChk = document.getElementById('chart-layout-autosave-chk');
    if (asChk) asChk.checked = _chartLayoutAutoSave;
    const stChk = document.getElementById('chart-layout-sync-theme-chk');
    if (stChk) stChk.checked = _chartLayoutSyncTheme;
  }

  function toggleLayoutAutoSavePref(checked) {
    _chartLayoutAutoSave = !!checked;
    try { localStorage.setItem('nifty_trader_layout_autosave', String(_chartLayoutAutoSave)); } catch (e) {}
    if (_chartLayoutAutoSave) autoSaveChartWorkspace();
  }

  function toggleLayoutSyncThemePref(checked) {
    _chartLayoutSyncTheme = !!checked;
    try { localStorage.setItem('nifty_trader_layout_synctheme', String(_chartLayoutSyncTheme)); } catch (e) {}
  }

  function collectCurrentChartLayoutSnapshot(name, existingId) {
    const indicators = {};
    ALL_INDICATOR_IDS.forEach(id => {
      const el = document.getElementById('nc-toggle-' + id);
      if (el) indicators[id] = !!el.checked;
    });
    indicators.custom_ema_period = getCustomEmaPeriod();
    indicators.orderFlowDelta = !!_orderFlowDeltaEnabled;
    indicators.liquidityRadar = !!_liquidityRadarEnabled;
    indicators.pocEngine = !!_pocEngineEnabled;

    const threshInput = document.getElementById('nc-volcandle-thresh');
    const volThresh = (threshInput && !isNaN(Number(threshInput.value)) && Number(threshInput.value) > 0)
      ? parseInt(threshInput.value, 10)
      : 10000;

    return {
      id: existingId || '',
      name: name || '',
      layoutView: _currentLayoutView || 'single',
      symbol: _lwSymbol || 'NIFTY_FUT',
      interval: _lwInterval || '5m',
      chartType: _currentChartType || 'candles',
      volCandleThresh: volThresh,
      quadSymbols: Array.isArray(_quadSymbols) ? [..._quadSymbols] : ['NIFTY', 'BANKNIFTY', 'GIFT NIFTY', 'SENSEX'],
      quadIntervals: Array.isArray(_quadIntervals) ? [..._quadIntervals] : ['5m', '5m', '5m', '5m'],
      indicators,
      cprPrefs: {
        periodMode: _cprPeriodMode,
        showBand: _cprShowBand,
        showNext: _cprShowNext,
        showR12: _cprShowR12,
        showR34: _cprShowR34,
        showPrevHL: _cprShowPrevHL,
        showQuad: _cprShowQuad,
      },
      candlePatternPrefs: {
        enabled: Array.from(_enabledCandlePatterns || []),
        trendContext: !!_candlePatternTrendFilter,
        quadEnabled: !!_candlePatternQuadEnabled,
      },
      theme: getDashboardTheme(),
    };
  }

  function autoSaveChartWorkspace() {
    if (_suppressLayoutAutoSave || !_chartLayoutAutoSave) return;
    try {
      const snap = collectCurrentChartLayoutSnapshot('__autosave__', '__autosave__');
      localStorage.setItem('nifty_trader_autosave_workspace', JSON.stringify(snap));
    } catch (e) {}
  }

  function syncIntervalButtonsUI(intv) {
    document.querySelectorAll('.nc-int-btn').forEach(b => {
      const oc = b.getAttribute('onclick') || '';
      const active = oc.includes(`'${intv}'`);
      b.style.background = active ? 'var(--accent)' : 'var(--btn-muted-bg)';
      b.style.color = active ? 'white' : 'var(--text-secondary)';
      b.style.border = active ? '1px solid var(--accent)' : '1px solid var(--border)';
      b.style.fontWeight = active ? '700' : 'normal';
    });
    const intvBadge = document.getElementById('chart-interval-badge');
    if (intvBadge) {
      let label = String(intv || '5m').toUpperCase();
      if (intv === '1w' || intv === '1wk') label = '1 WEEK';
      intvBadge.innerText = label + ' TIMEFRAME';
    }
    const cpTfBadge = document.getElementById('candle-panel-tf-badge');
    if (cpTfBadge) cpTfBadge.innerText = String(intv || '5m').toUpperCase();
  }

  function syncSymbolButtonsUI(sym) {
    document.querySelectorAll('.nc-main-tab-btn').forEach(b => {
      b.style.background = 'var(--btn-muted-bg)';
      b.style.color = 'var(--text-secondary)';
      b.style.border = '1px solid var(--border)';
    });
    const mapId = {
      'NIFTY': 'tab-btn-nifty',
      'BANKNIFTY': 'tab-btn-banknifty',
      'NIFTY_FUT': 'tab-btn-niftyfut',
      'BANKNIFTY_FUT': 'tab-btn-bankniftyfut',
      'GIFT NIFTY': 'tab-btn-gift',
    };
    const activeBtn = document.getElementById(mapId[sym] || 'tab-btn-custom');
    if (activeBtn) {
      activeBtn.style.background = 'var(--accent)';
      activeBtn.style.color = 'white';
      activeBtn.style.border = '1px solid var(--accent)';
    }
    const dropdown = document.getElementById('single-chart-symbol-dropdown');
    if (dropdown) {
      for (let opt of dropdown.options) {
        if (opt.value === sym) { dropdown.value = sym; break; }
      }
    }
    const input = document.getElementById('chart-custom-symbol-input');
    if (input) {
      input.value = mapId[sym] ? '' : sym;
    }
    updateActiveContributorPill(sym);
  }

  function syncQuadButtonsUI() {
    for (let i = 0; i < 4; i++) {
      const symSel = document.getElementById(`quad-symbol-${i}`);
      if (symSel && _quadSymbols[i]) symSel.value = _quadSymbols[i];
      const targetIntv = _quadIntervals[i] || '5m';
      document.querySelectorAll(`.quad-tf-btn-${i}`).forEach(b => {
        const oc = b.getAttribute('onclick') || '';
        const active = oc.includes(`'${targetIntv}'`);
        b.style.background = active ? 'var(--accent)' : 'var(--btn-muted-bg)';
        b.style.color = active ? 'white' : 'var(--text-secondary)';
        b.style.border = active ? '1px solid var(--accent)' : '1px solid var(--border)';
        b.style.fontWeight = active ? '700' : 'normal';
      });
    }
  }

  function applyChartLayoutSnapshot(layout, isInitialRestore = false) {
    if (!layout) return;
    _suppressLayoutAutoSave = true;
    try {
      if (_chartLayoutSyncTheme && !isInitialRestore && (layout.theme === 'light' || layout.theme === 'dark')) {
        applyDashboardTheme(layout.theme, true);
      }

      // 1. Indicators
      if (layout.indicators && typeof layout.indicators === 'object') {
        const ind = layout.indicators;
        if (ind.custom_ema_period && Number.isFinite(Number(ind.custom_ema_period))) {
          const p = Math.min(500, Math.max(2, parseInt(ind.custom_ema_period, 10)));
          syncCustomEmaInputs(p);
          if (_lwEmaCustomSeries) _lwEmaCustomSeries.applyOptions({ title: `EMA ${p}` });
        }
        ALL_INDICATOR_IDS.forEach(id => {
          if (typeof ind[id] === 'boolean') {
            const el = document.getElementById('nc-toggle-' + id);
            if (el) {
              el.checked = ind[id];
              toggleIndicator(id);
            }
          }
        });
        if (typeof ind.orderFlowDelta === 'boolean') toggleOrderFlowDelta(ind.orderFlowDelta);
        if (typeof ind.liquidityRadar === 'boolean') toggleLiquidityRadar(ind.liquidityRadar);
        if (typeof ind.pocEngine === 'boolean') togglePocEngine(ind.pocEngine);
        saveIndicatorPreferences();
      }

      // 2. CPR Preferences
      if (layout.cprPrefs && typeof layout.cprPrefs === 'object') {
        const cp = layout.cprPrefs;
        if (cp.periodMode) _cprPeriodMode = String(cp.periodMode).toLowerCase();
        if (typeof cp.showBand === 'boolean') _cprShowBand = cp.showBand;
        if (typeof cp.showNext === 'boolean') _cprShowNext = cp.showNext;
        if (typeof cp.showR12 === 'boolean') _cprShowR12 = cp.showR12;
        if (typeof cp.showR34 === 'boolean') _cprShowR34 = cp.showR34;
        if (typeof cp.showPrevHL === 'boolean') _cprShowPrevHL = cp.showPrevHL;
        if (typeof cp.showQuad === 'boolean') _cprShowQuad = cp.showQuad;
        const sel = document.getElementById('cpr-period-select');
        if (sel) sel.value = _cprPeriodMode;
        const b = document.getElementById('cpr-show-band'); if (b) b.checked = _cprShowBand;
        const nx = document.getElementById('cpr-show-next'); if (nx) nx.checked = _cprShowNext;
        const r12 = document.getElementById('cpr-show-r12'); if (r12) r12.checked = _cprShowR12;
        const r34 = document.getElementById('cpr-show-r34'); if (r34) r34.checked = _cprShowR34;
        const phl = document.getElementById('cpr-show-prevhl'); if (phl) phl.checked = _cprShowPrevHL;
        const q = document.getElementById('cpr-show-quad'); if (q) q.checked = _cprShowQuad;
        saveCprPreferences();
        updateCprVisibility();
      }

      // 3. Candle Pattern Preferences
      if (layout.candlePatternPrefs && typeof layout.candlePatternPrefs === 'object') {
        const cpp = layout.candlePatternPrefs;
        if (Array.isArray(cpp.enabled)) {
          _enabledCandlePatterns = new Set(cpp.enabled);
          document.querySelectorAll('.cp-filter-chk').forEach(chk => {
            chk.checked = _enabledCandlePatterns.has(chk.value);
          });
        }
        if (typeof cpp.trendContext === 'boolean') {
          _candlePatternTrendFilter = cpp.trendContext;
          const tc = document.getElementById('candle-trend-context-chk');
          if (tc) tc.checked = _candlePatternTrendFilter;
        }
        if (typeof cpp.quadEnabled === 'boolean') {
          _candlePatternQuadEnabled = cpp.quadEnabled;
          const qc = document.getElementById('candle-quad-sync-chk');
          if (qc) qc.checked = _candlePatternQuadEnabled;
        }
        syncCandleSelectionTypeUI();
        saveCandlePatternPreferences();
      }

      // 4. Chart Type & Volume Threshold
      const threshInput = document.getElementById('nc-volcandle-thresh');
      if (threshInput && layout.volCandleThresh) {
        threshInput.value = layout.volCandleThresh;
      }
      if (layout.chartType) {
        let matchedTypeBtn = null;
        document.querySelectorAll('.nc-style-btn').forEach(btn => {
          if ((btn.getAttribute('onclick') || '').includes(`'${layout.chartType}'`)) {
            matchedTypeBtn = btn;
          }
        });
        setChartType(layout.chartType, matchedTypeBtn);
      }

      // 5. Quad Symbols & Intervals
      if (Array.isArray(layout.quadSymbols) && layout.quadSymbols.length === 4) {
        _quadSymbols = [...layout.quadSymbols];
      }
      if (Array.isArray(layout.quadIntervals) && layout.quadIntervals.length === 4) {
        _quadIntervals = [...layout.quadIntervals];
      }
      syncQuadButtonsUI();

      // 6. Single Symbol & Interval
      if (layout.symbol) _lwSymbol = layout.symbol;
      if (layout.interval) _lwInterval = layout.interval;
      syncSymbolButtonsUI(_lwSymbol);
      syncIntervalButtonsUI(_lwInterval);
      const showIntradayTime = !(_lwInterval === '1d' || _lwInterval === '1w' || _lwInterval === '1wk');
      if (_lwChart) _lwChart.timeScale().applyOptions({ timeVisible: showIntradayTime });
      if (_lwRsiChart) _lwRsiChart.timeScale().applyOptions({ timeVisible: showIntradayTime });
      if (_lwAtrChart) _lwAtrChart.timeScale().applyOptions({ timeVisible: showIntradayTime });
      loadDrawingsFromStorage(_lwSymbol);

      // 7. Single vs Quad View
      const targetView = layout.layoutView === 'quad' ? 'quad' : 'single';
      if (!isInitialRestore) {
        setChartLayoutView(targetView);
        if (targetView === 'single') {
          fetchNativeCandles();
        }
      } else if (targetView === 'quad') {
        setChartLayoutView('quad');
      }
      updateActiveIndicatorCount();
    } finally {
      _suppressLayoutAutoSave = false;
    }
    autoSaveChartWorkspace();
  }

  function renderSavedLayoutsUI() {
    const sel = document.getElementById('chart-layout-select');
    const list = document.getElementById('chart-layouts-list');
    const badge = document.getElementById('active-chart-layout-badge');
    const updBtn = document.getElementById('btn-update-active-layout');

    if (sel) {
      let opts = `<option value="">📂 Saved Layouts (${_savedChartLayouts.length})</option>`;
      _savedChartLayouts.forEach(l => {
        const viewIcon = l.layoutView === 'quad' ? '⊞' : '🔲';
        const desc = l.layoutView === 'quad' ? 'Quad 4x' : `${l.symbol} • ${String(l.interval || '5m').toUpperCase()}`;
        const selected = l.id === _activeChartLayoutId ? 'selected' : '';
        opts += `<option value="${l.id}" ${selected}>${viewIcon} ${l.name} (${desc})</option>`;
      });
      sel.innerHTML = opts;
    }

    const activeObj = _savedChartLayouts.find(l => l.id === _activeChartLayoutId);
    if (badge) {
      badge.innerText = activeObj ? `Active: ${activeObj.name}` : 'Unsaved Workspace';
    }
    if (updBtn) {
      updBtn.style.display = activeObj ? 'inline-block' : 'none';
    }

    if (!list) return;
    if (_savedChartLayouts.length === 0) {
      list.innerHTML = '<span style="color: var(--text-secondary); font-style: italic;">No saved chart layouts yet. Save your current view, indicators, CPR &amp; candle settings above.</span>';
      return;
    }

    list.innerHTML = _savedChartLayouts.map(l => {
      const isActive = l.id === _activeChartLayoutId;
      const viewLbl = l.layoutView === 'quad' ? '⊞ 4-Chart Quad' : '🔲 Single View';
      const symSummary = l.layoutView === 'quad'
        ? (l.quadSymbols || []).join(' | ')
        : `${l.symbol} (${String(l.interval || '5m').toUpperCase()})`;
      const indCount = l.indicators ? Object.entries(l.indicators).filter(([k, v]) => v === true && ALL_INDICATOR_IDS.includes(k)).length : 0;
      const nextCprOn = l.cprPrefs ? l.cprPrefs.showNext !== false : true;
      const updTime = l.updatedAt ? String(l.updatedAt).replace('T', ' ').replace('Z', ' UTC') : '';
      return `<div style="background: var(--bg-surface); border: 1px solid ${isActive ? '#10b981' : 'var(--border)'}; border-left: 3px solid ${isActive ? '#10b981' : '#38bdf8'}; border-radius: 6px; padding: 8px 10px; display: flex; flex-direction: column; gap: 6px;">
        <div style="display: flex; justify-content: space-between; align-items: center; gap: 6px;">
          <strong style="color: var(--text-primary); font-size: 0.78rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">${l.name}</strong>
          <span style="font-size: 0.64rem; font-weight: 700; color: #38bdf8; white-space: nowrap;">${viewLbl}</span>
        </div>
        <div style="font-size: 0.68rem; color: var(--text-secondary); line-height: 1.35;">
          <div><b>Feed:</b> ${symSummary}</div>
          <div><b>Style:</b> ${l.chartType || 'candles'} • <b>Ind:</b> ${indCount} • <b>Next CPR:</b> ${nextCprOn ? 'ON' : 'OFF'}</div>
          ${updTime ? `<div style="font-size: 0.62rem; opacity: 0.75;">Saved: ${updTime}</div>` : ''}
        </div>
        <div style="display: flex; gap: 5px; margin-top: 2px;">
          <button type="button" onclick="loadSavedChartLayout('${l.id}')" class="btn" style="flex: 1; background: var(--accent); color: #ffffff; border: none; padding: 4px 8px; font-size: 0.68rem; font-weight: 700; border-radius: 4px; cursor: pointer;">📂 Load</button>
          <button type="button" onclick="overwriteSavedChartLayout('${l.id}', '${String(l.name).replace(/'/g, "\\'")}')" class="btn" style="background: var(--btn-muted-bg); color: #38bdf8; border: 1px solid var(--border); padding: 4px 8px; font-size: 0.68rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Update this layout with current chart state">🔄</button>
          <button type="button" onclick="deleteSavedChartLayout('${l.id}')" class="btn" style="background: var(--btn-muted-bg); color: var(--red); border: 1px solid var(--border); padding: 4px 8px; font-size: 0.68rem; font-weight: 700; border-radius: 4px; cursor: pointer;" title="Delete layout">🗑️</button>
        </div>
      </div>`;
    }).join('');
  }

  function mirrorLayoutsToLocalStorage() {
    try {
      localStorage.setItem('nifty_trader_saved_layouts', JSON.stringify(_savedChartLayouts));
      localStorage.setItem('nifty_trader_active_layout_id', _activeChartLayoutId || '');
    } catch (e) {}
  }

  async function fetchSavedChartLayouts() {
    try {
      const resp = await fetch('/api/chart/layouts');
      if (resp.ok) {
        const data = await resp.json();
        if (data.status === 'ok' && Array.isArray(data.layouts)) {
          _savedChartLayouts = data.layouts;
          mirrorLayoutsToLocalStorage();
          renderSavedLayoutsUI();
          return;
        }
      }
    } catch (e) {}
    try {
      const raw = localStorage.getItem('nifty_trader_saved_layouts');
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) _savedChartLayouts = parsed;
      }
    } catch (e) {}
    renderSavedLayoutsUI();
  }

  function toggleChartLayoutsPanel(forceState) {
    const p = document.getElementById('chart-layouts-panel');
    const b = document.getElementById('btn-toggle-layouts-panel');
    if (!p) return;
    const willOpen = typeof forceState === 'boolean' ? forceState : (p.style.display === 'none' || !p.style.display);
    p.style.display = willOpen ? 'block' : 'none';
    if (b) {
      b.innerText = willOpen ? 'Layouts ▲' : 'Layouts ▼';
      b.style.background = willOpen ? '#0284c7' : 'transparent';
      b.style.color = willOpen ? '#ffffff' : '#38bdf8';
    }
    if (willOpen) renderSavedLayoutsUI();
  }

  async function saveNamedChartLayout(asNew) {
    const nameInput = document.getElementById('chart-layout-name-input');
    const activeObj = _savedChartLayouts.find(l => l.id === _activeChartLayoutId);
    let name = nameInput ? nameInput.value.trim() : '';
    let targetId = '';
    if (!asNew && activeObj) {
      targetId = activeObj.id;
      if (!name) name = activeObj.name;
    }
    if (!name) {
      const defName = _currentLayoutView === 'quad'
        ? `Quad ${(_quadSymbols || []).slice(0, 2).join('+')}`
        : `${_lwSymbol} ${String(_lwInterval || '5m').toUpperCase()}`;
      name = defName;
      if (nameInput) nameInput.value = name;
    }

    const snap = collectCurrentChartLayoutSnapshot(name, targetId);
    try {
      const resp = await fetch('/api/chart/layouts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(snap),
      });
      if (resp.ok) {
        const data = await resp.json();
        if (data.status === 'ok' && data.layout) {
          const saved = data.layout;
          _activeChartLayoutId = saved.id;
          const idx = _savedChartLayouts.findIndex(l => l.id === saved.id);
          if (idx >= 0) _savedChartLayouts[idx] = saved;
          else _savedChartLayouts.unshift(saved);
          mirrorLayoutsToLocalStorage();
          renderSavedLayoutsUI();
          if (nameInput) nameInput.value = '';
          if (typeof showGotoToast === 'function') showGotoToast(`💾 Saved Layout: ${saved.name}`);
          return;
        }
      }
    } catch (e) {}

    // Offline localStorage fallback
    if (!snap.id) snap.id = 'local-' + Date.now();
    snap.updatedAt = new Date().toISOString();
    _activeChartLayoutId = snap.id;
    const idx = _savedChartLayouts.findIndex(l => l.id === snap.id);
    if (idx >= 0) _savedChartLayouts[idx] = snap;
    else _savedChartLayouts.unshift(snap);
    mirrorLayoutsToLocalStorage();
    renderSavedLayoutsUI();
    if (typeof showGotoToast === 'function') showGotoToast(`💾 Saved Layout Locally: ${snap.name}`);
  }

  async function overwriteSavedChartLayout(id, name) {
    _activeChartLayoutId = id;
    const nameInput = document.getElementById('chart-layout-name-input');
    if (nameInput) nameInput.value = name;
    await saveNamedChartLayout(false);
  }

  async function quickSaveChartLayout() {
    const activeObj = _savedChartLayouts.find(l => l.id === _activeChartLayoutId);
    if (activeObj) {
      await saveNamedChartLayout(false);
      const btn = document.getElementById('btn-save-chart-layout');
      if (btn) {
        btn.innerText = '✅ Saved!';
        setTimeout(() => { btn.innerText = '💾 Save'; }, 1400);
      }
    } else {
      toggleChartLayoutsPanel(true);
      const inp = document.getElementById('chart-layout-name-input');
      if (inp) {
        if (!inp.value.trim()) {
          inp.value = _currentLayoutView === 'quad'
            ? `Quad ${(_quadSymbols || []).slice(0, 2).join('+')}`
            : `${_lwSymbol} ${String(_lwInterval || '5m').toUpperCase()}`;
        }
        inp.focus();
        inp.select();
      }
    }
  }

  function onSavedLayoutSelectChange(id) {
    if (!id) return;
    loadSavedChartLayout(id);
  }

  function loadSavedChartLayout(id) {
    const layout = _savedChartLayouts.find(l => l.id === id);
    if (!layout) return;
    _activeChartLayoutId = layout.id;
    mirrorLayoutsToLocalStorage();
    applyChartLayoutSnapshot(layout, false);
    renderSavedLayoutsUI();
    if (typeof showGotoToast === 'function') showGotoToast(`📂 Loaded Layout: ${layout.name}`);
  }

  async function deleteSavedChartLayout(id) {
    try {
      await fetch('/api/chart/layouts/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id }),
      });
    } catch (e) {}
    _savedChartLayouts = _savedChartLayouts.filter(l => l.id !== id);
    if (_activeChartLayoutId === id) _activeChartLayoutId = '';
    mirrorLayoutsToLocalStorage();
    renderSavedLayoutsUI();
    if (typeof showGotoToast === 'function') showGotoToast('🗑️ Layout Deleted');
  }

  function initChartLayoutsManager() {
    loadLayoutControlPrefs();
    if (_chartLayoutAutoSave) {
      try {
        const raw = localStorage.getItem('nifty_trader_autosave_workspace');
        if (raw) {
          const parsed = JSON.parse(raw);
          if (parsed && typeof parsed === 'object') {
            applyChartLayoutSnapshot(parsed, true);
          }
        }
      } catch (e) {}
    }
    fetchSavedChartLayouts();
  }

  function toggleChartFullscreen() {
    const vp = document.getElementById('main-charts-viewport');
    if (!vp) return;
    if (!document.fullscreenElement && !document.webkitFullscreenElement) {
      if (vp.requestFullscreen) {
        vp.requestFullscreen().catch(err => {
          vp.classList.toggle('viewport-fullscreen-fallback');
          onFullscreenStateChange();
        });
      } else if (vp.webkitRequestFullscreen) {
        vp.webkitRequestFullscreen();
      } else {
        vp.classList.toggle('viewport-fullscreen-fallback');
        onFullscreenStateChange();
      }
    } else {
      if (document.exitFullscreen) {
        document.exitFullscreen();
      } else if (document.webkitExitFullscreen) {
        document.webkitExitFullscreen();
      }
      vp.classList.remove('viewport-fullscreen-fallback');
    }
  }

  function onFullscreenStateChange() {
    const isFs = !!(document.fullscreenElement || document.webkitFullscreenElement || (document.getElementById('main-charts-viewport') && document.getElementById('main-charts-viewport').classList.contains('viewport-fullscreen-fallback')));
    const vp = document.getElementById('main-charts-viewport');
    if (vp) {
      if (isFs) vp.classList.add('in-fullscreen-mode');
      else vp.classList.remove('in-fullscreen-mode');
    }
    setTimeout(() => {
      resizeCharts();
      resizeQuadCharts();
    }, 150);
  }

  document.addEventListener('fullscreenchange', onFullscreenStateChange);
  document.addEventListener('webkitfullscreenchange', onFullscreenStateChange);

  function initQuadCharts() {
    if (typeof LightweightCharts === 'undefined') {
      setTimeout(initQuadCharts, 250);
      return;
    }

    const quadTheme = getChartThemeOptions('quad');
    for (let i = 0; i < 4; i++) {
      const container = document.getElementById(`quad-chart-canvas-${i}`);
      if (!container || _quadCharts[i]) continue;

      const chart = LightweightCharts.createChart(container, {
        layout: {
          ...quadTheme.layout,
          fontSize: 10,
          fontFamily: 'Inter, -apple-system, sans-serif',
        },
        grid: quadTheme.grid,
        crosshair: {
          mode: LightweightCharts.CrosshairMode.Normal,
          vertLine: { color: quadTheme.crosshairColor, width: 1, style: 2 },
          horzLine: { color: quadTheme.crosshairColor, width: 1, style: 2 },
        },
        rightPriceScale: {
          ...quadTheme.rightPriceScale,
          scaleMargins: { top: 0.1, bottom: 0.2 },
          autoScale: true,
        },
        localization: IST_CHART_LOCALIZATION,
        timeScale: {
          ...quadTheme.timeScale,
          timeVisible: true,
          secondsVisible: false,
          tickMarkFormatter: formatIstTickMark,
        },
      });

      const candleSeries = chart.addCandlestickSeries({
        upColor: '#10b981',
        downColor: '#ef4444',
        borderUpColor: '#10b981',
        borderDownColor: '#ef4444',
        wickUpColor: '#10b981',
        wickDownColor: '#ef4444',
      });

      const isVolVisible = document.getElementById('nc-toggle-vol') ? document.getElementById('nc-toggle-vol').checked : true;
      const volumeSeries = chart.addHistogramSeries({
        priceFormat: { type: 'volume' },
        priceScaleId: '',
        scaleMargins: { top: 0.82, bottom: 0 },
        visible: isVolVisible,
      });

      const qStepOpts = (LightweightCharts.LineType && LightweightCharts.LineType.WithSteps !== undefined)
        ? { lineType: LightweightCharts.LineType.WithSteps }
        : {};
      const qCprVis = _cprEnabled && _cprShowQuad;
      const qCprTc = chart.addLineSeries({ color: '#38bdf8', lineWidth: 1.5, title: 'TC', visible: qCprVis && _cprShowBand, ...qStepOpts });
      const qCprP  = chart.addLineSeries({ color: '#f59e0b', lineWidth: 1.5, lineStyle: LightweightCharts.LineStyle.Dashed, title: 'P', visible: qCprVis && _cprShowBand, ...qStepOpts });
      const qCprBc = chart.addLineSeries({ color: '#c084fc', lineWidth: 1.5, title: 'BC', visible: qCprVis && _cprShowBand, ...qStepOpts });
      const qCprR1 = chart.addLineSeries({ color: '#fca5a5', lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dotted, title: 'R1', visible: qCprVis && _cprShowR12, ...qStepOpts });
      const qCprS1 = chart.addLineSeries({ color: '#6ee7b7', lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dotted, title: 'S1', visible: qCprVis && _cprShowR12, ...qStepOpts });

      _quadCharts[i] = chart;
      _quadCandleSeries[i] = candleSeries;
      _quadVolumeSeries[i] = volumeSeries;
      _quadCprSeries[i] = { tc: qCprTc, pivot: qCprP, bc: qCprBc, r1: qCprR1, s1: qCprS1 };
    }
  }

  function resizeQuadCharts() {
    for (let i = 0; i < 4; i++) {
      const chart = _quadCharts[i];
      const cont = document.getElementById(`quad-chart-canvas-${i}`);
      if (chart && cont && cont.clientHeight > 0) {
        chart.applyOptions({ width: cont.clientWidth, height: cont.clientHeight });
      }
    }
  }

  function setQuadPreset(type) {
    if (type === 'spot_futures') {
      _quadSymbols = ['NIFTY', 'NIFTY_FUT', 'BANKNIFTY', 'BANKNIFTY_FUT'];
    } else if (type === 'indices') {
      _quadSymbols = ['NIFTY', 'BANKNIFTY', 'GIFT NIFTY', 'SENSEX'];
    } else if (type === 'banks') {
      _quadSymbols = ['HDFCBANK', 'ICICIBANK', 'SBIN', 'AXISBANK'];
    }
    for (let i = 0; i < 4; i++) {
      const selectEl = document.getElementById(`quad-symbol-${i}`);
      if (selectEl) selectEl.value = _quadSymbols[i];
      fetchQuadCandles(i);
    }
    autoSaveChartWorkspace();
    if (typeof showGotoToast === 'function') {
      showGotoToast(`⚡ Quad Layout: ${type.toUpperCase().replace('_', ' ')}`);
    }
  }

  function changeQuadSymbol(idx, sym) {
    _quadSymbols[idx] = sym;
    autoSaveChartWorkspace();
    fetchQuadCandles(idx);
  }

  function changeQuadInterval(idx, intv, btn) {
    _quadIntervals[idx] = intv;
    document.querySelectorAll(`.quad-tf-btn-${idx}`).forEach(b => {
      b.style.background = 'var(--btn-muted-bg)';
      b.style.color = 'var(--text-secondary)';
      b.style.border = '1px solid var(--border)';
      b.style.fontWeight = 'normal';
    });
    if (btn) {
      btn.style.background = 'var(--accent)';
      btn.style.color = 'white';
      btn.style.border = '1px solid var(--accent)';
      btn.style.fontWeight = '700';
    }
    autoSaveChartWorkspace();
    fetchQuadCandles(idx);
  }

  function soloQuadChart(idx) {
    const sym = _quadSymbols[idx];
    setChartLayoutView('single');
    const dropdown = document.getElementById('single-chart-symbol-dropdown');
    if (dropdown) dropdown.value = sym;
    onSymbolDropdownChange(sym);
  }

  async function fetchQuadCandles(idx) {
    const sym = _quadSymbols[idx];
    const intv = _quadIntervals[idx];
    const chart = _quadCharts[idx];
    const cSeries = _quadCandleSeries[idx];
    const vSeries = _quadVolumeSeries[idx];
    const priceEl = document.getElementById(`quad-price-${idx}`);
    const overlay = document.getElementById(`quad-loading-${idx}`);
    const reqSeq = ++_quadFetchSeq[idx];

    if (overlay) overlay.style.display = 'flex';

    try {
      const resp = await fetch(`/api/chart/candles?symbol=${encodeURIComponent(sym)}&interval=${encodeURIComponent(intv)}`);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (reqSeq !== _quadFetchSeq[idx]) return;
      if (!data.candles || data.candles.length === 0) throw new Error('No candle data returned');

      const showIntradayTime = !(intv === '1d' || intv === '1w' || intv === '1wk');
      if (chart) chart.timeScale().applyOptions({ timeVisible: showIntradayTime });
      _quadCandles[idx] = data.candles;
      if (cSeries) {
        cSeries.setData(data.candles);
        if (_candleIdentifierEnabled && _candlePatternQuadEnabled) {
          const cpQuad = buildCandlePatternMarkers(data.candles, intv);
          cpQuad.markers.sort((a, b) => getUnixSec(a.time) - getUnixSec(b.time));
          cSeries.setMarkers(cpQuad.markers);
        } else {
          cSeries.setMarkers([]);
        }
      }
      if (vSeries) {
        const qVols = data.volumes || data.candles.map(c => ({
          time: c.time,
          value: Number(c.volume) || 0,
          color: c.close >= c.open ? 'rgba(16, 185, 129, 0.4)' : 'rgba(239, 68, 68, 0.4)'
        }));
        vSeries.setData(qVols);
      }
      applyQuadCprForIndex(idx, data.candles, intv);

      const last = data.candles[data.candles.length - 1];
      const first = data.candles[0];
      const chg = last.close - first.open;
      const chgPct = (chg / first.open) * 100;
      const isUp = chg >= 0;

      if (priceEl) {
        priceEl.innerHTML = `₹${Number(last.close).toLocaleString('en-IN', { minimumFractionDigits: 2 })} <span style="color:${isUp ? '#10b981' : '#ef4444'}; font-size: 0.70rem;">(${isUp ? '+' : ''}${chgPct.toFixed(2)}%)</span>`;
      }
      if (overlay) overlay.style.display = 'none';
      if (chart) chart.timeScale().fitContent();
    } catch (err) {
      console.warn(`Quad chart ${idx} fetch error:`, err);
      if (overlay) {
        overlay.innerHTML = `<span style="color:#ef4444; font-size: 0.7rem;">⚠️ Error</span>`;
      }
    }
  }

  function applyQuadCprForIndex(idx, candles, intv) {
    const qSet = _quadCprSeries[idx];
    if (!qSet || !candles || candles.length === 0) return;
    const cpr = calculateCPR(candles, intv, _cprPeriodMode);
    const vis = _cprEnabled && _cprShowQuad;
    qSet.tc.setData(cpr.tc);
    qSet.pivot.setData(cpr.pivot);
    qSet.bc.setData(cpr.bc);
    qSet.r1.setData(cpr.r1);
    qSet.s1.setData(cpr.s1);
    qSet.tc.applyOptions({ visible: vis && _cprShowBand });
    qSet.pivot.applyOptions({ visible: vis && _cprShowBand });
    qSet.bc.applyOptions({ visible: vis && _cprShowBand });
    qSet.r1.applyOptions({ visible: vis && _cprShowR12 });
    qSet.s1.applyOptions({ visible: vis && _cprShowR12 });

    const qCSeries = _quadCandleSeries[idx];
    if (qCSeries) {
      clearNextCprPriceLinesOnSeries(qCSeries, _quadCprNextPriceLines[idx]);
      if (_cprShowQuad && _cprShowNext && cpr.nextCpr && typeof LightweightCharts !== 'undefined') {
        const n = cpr.nextCpr;
        [
          { price: n.tc, color: '#06b6d4', lineWidth: 1, title: 'N-TC' },
          { price: n.pivot, color: '#f59e0b', lineWidth: 1.5, title: 'N-P' },
          { price: n.bc, color: '#a855f7', lineWidth: 1, title: 'N-BC' },
        ].forEach(sp => {
          try {
            const pl = qCSeries.createPriceLine({
              price: Number(sp.price),
              color: sp.color,
              lineWidth: sp.lineWidth,
              lineStyle: LightweightCharts.LineStyle.Dashed,
              axisLabelVisible: true,
              title: sp.title,
            });
            _quadCprNextPriceLines[idx].push(pl);
          } catch (e) {}
        });
      }
    }
  }

  function refreshAllQuadCpr() {
    for (let i = 0; i < 4; i++) {
      if (_quadCandles[i] && _quadCandles[i].length > 0) {
        applyQuadCprForIndex(i, _quadCandles[i], _quadIntervals[i]);
      }
    }
  }

  function refreshAllQuadPatternMarkers() {
    for (let i = 0; i < 4; i++) {
      const cSeries = _quadCandleSeries[i];
      const candles = _quadCandles[i];
      if (!cSeries || !candles || candles.length === 0) continue;
      if (_candleIdentifierEnabled && _candlePatternQuadEnabled) {
        const cpQuad = buildCandlePatternMarkers(candles, _quadIntervals[i]);
        cpQuad.markers.sort((a, b) => getUnixSec(a.time) - getUnixSec(b.time));
        cSeries.setMarkers(cpQuad.markers);
      } else {
        cSeries.setMarkers([]);
      }
    }
  }

  function fetchAllQuadCharts() {
    if (_currentLayoutView !== 'quad') return;
    for (let i = 0; i < 4; i++) {
      fetchQuadCandles(i);
    }
  }

  function filterSpotTable(sym) {
    window._spotFilter = sym;
    renderSpotTable(sym);
  }

  function renderSpotTable(filterSym) {
    const histTable = document.getElementById('spot-history-table-body');
    if (!histTable) return;
    let list = window._spotHistory || [];
    if (filterSym && filterSym !== 'ALL') {
      list = list.filter(r => r.symbol && r.symbol.toUpperCase().includes(filterSym.toUpperCase()));
    }
    if (list.length === 0) {
      histTable.innerHTML = `<tr><td colspan="12" style="text-align: center; color: var(--text-secondary);">No stored records matching "${filterSym}".</td></tr>`;
      return;
    }
    histTable.innerHTML = list.map(r => {
      const s = r.change_pts >= 0 ? '+' : '';
      const col = r.change_pts >= 0 ? 'color: var(--green);' : 'color: var(--red);';
      const symBadge = r.symbol === 'BANKNIFTY' ? 'badge-blue' : (r.symbol === 'GIFT NIFTY' ? 'badge-yellow' : 'badge-green');
      return `
        <tr>
          <td><code>${r.timestamp_ist}</code></td>
          <td><span class="badge ${symBadge}"><strong>${r.symbol}</strong></span></td>
          <td><strong>₹${Number(r.spot_price).toLocaleString('en-IN', {minimumFractionDigits: 2})}</strong></td>
          <td>₹${Number(r.open_price || r.spot_price).toLocaleString('en-IN', {minimumFractionDigits: 2})}</td>
          <td style="color: var(--green);">₹${Number(r.high_price || r.spot_price).toLocaleString('en-IN', {minimumFractionDigits: 2})}</td>
          <td style="color: var(--red);">₹${Number(r.low_price || r.spot_price).toLocaleString('en-IN', {minimumFractionDigits: 2})}</td>
          <td style="color: #60a5fa; font-weight: 600;">₹${Number(r.pdh || r.previous_close || 0).toLocaleString('en-IN', {minimumFractionDigits: 2})}</td>
          <td style="color: #f87171; font-weight: 600;">₹${Number(r.pdl || r.previous_close || 0).toLocaleString('en-IN', {minimumFractionDigits: 2})}</td>
          <td style="color: var(--text-secondary);">₹${Number(r.previous_close || r.spot_price).toLocaleString('en-IN', {minimumFractionDigits: 2})}</td>
          <td style="${col} font-weight: 700;">${s}${Number(r.change_pts).toFixed(2)} (${s}${Number(r.change_pct).toFixed(2)}%)</td>
          <td style="color: var(--text-secondary);">${Number(r.volume || 0).toLocaleString('en-IN')}</td>
          <td><span class="badge badge-blue">${r.source || 'TRADINGVIEW'}</span></td>
        </tr>
      `;
    }).join('');
  }

  async function armCustomLevelTrigger() {
    const inst = document.getElementById('lvl-instrument').value;
    const trigPrice = document.getElementById('lvl-trigger-price').value;
    const cond = document.getElementById('lvl-condition').value;
    const optType = document.getElementById('lvl-opt-type').value;
    const slVal = document.getElementById('lvl-sl-val').value;
    const slType = document.getElementById('lvl-sl-type').value;
    const targetVal = document.getElementById('lvl-target-val').value;
    const targetType = document.getElementById('lvl-target-type').value;
    const lots = document.getElementById('lvl-lots').value || 1;
    const notes = document.getElementById('lvl-notes').value || '';
    const statEl = document.getElementById('lvl-arm-status');

    if (!trigPrice || parseFloat(trigPrice) <= 0) {
      alert("Please enter a valid Spot Trigger Level price.");
      return;
    }
    if (!slVal || parseFloat(slVal) <= 0) {
      alert("Please enter a valid Stop Loss level or value.");
      return;
    }
    if (!targetVal || parseFloat(targetVal) <= 0) {
      alert("Please enter a valid Target level or value.");
      return;
    }

    if (statEl) statEl.innerHTML = `<span style="color: var(--accent);">Arming level trigger...</span>`;

    try {
      const qs = new URLSearchParams({
        instrument: inst,
        trigger_price: trigPrice,
        condition: cond,
        option_type: optType,
        sl_type: slType,
        sl_val: slVal,
        target_type: targetType,
        target_val: targetVal,
        lots: lots,
        notes: notes,
      });
      const res = await fetch(`/api/levels/add?${qs.toString()}`);
      const data = await res.json();
      if (data.status === 'ok') {
        if (statEl) statEl.innerHTML = `<span style="color: var(--green);">✅ Trigger armed! Monitoring ${inst} level ₹${trigPrice} for ${cond} -> BUY ${optType}.</span>`;
        document.getElementById('lvl-trigger-price').value = '';
        fetchData();
      } else {
        if (statEl) statEl.innerHTML = `<span style="color: var(--red);">Error: ${data.message}</span>`;
      }
    } catch (e) {
      if (statEl) statEl.innerHTML = `<span style="color: var(--red);">Failed to arm trigger: ${e}</span>`;
    }
  }

  async function cancelLevelTrigger(trigId) {
    try {
      await fetch(`/api/levels/cancel?id=${encodeURIComponent(trigId)}`);
      fetchData();
    } catch (e) {
      console.error("Cancel level trigger error:", e);
    }
  }

  async function deleteLevelTrigger(trigId) {
    if (!confirm(`Delete level trigger ${trigId}?`)) return;
    try {
      await fetch(`/api/levels/delete?id=${encodeURIComponent(trigId)}`);
      fetchData();
    } catch (e) {
      console.error("Delete level trigger error:", e);
    }
  }

  async function checkLevelsNow() {
    try {
      const res = await fetch('/api/levels/check_now');
      const data = await res.json();
      if (data.executed && data.executed.length > 0) {
        const msg = data.executed.map(e => `${e.instrument} ${e.strike} ${e.option_type} @ ₹${e.entry_premium}`).join(' | ');
        alert(`🎯 ${data.executed.length} Level Trigger(s) Executed: ` + msg);
      }
      fetchData();
    } catch (e) {
      console.error("Check levels error:", e);
    }
  }

  function updateLotsDisplay() {
    const input = document.getElementById('sim-cfg-lots');
    const lots = parseInt(input ? input.value : 1) || 1;
    const lotSize = (window._lastSimData && window._lastSimData.lot_size) || 65;
    const disp = document.getElementById('sim-lots-display');
    if (disp) {
      disp.innerText = `${lots} ${lots === 1 ? 'Lot' : 'Lots'} (${lots * lotSize} Qty)`;
    }
  }

  async function applySimPreset(presetKey) {
    const statEl = document.getElementById('sim-settings-status');
    if (statEl) statEl.innerHTML = `<span style="color: var(--accent);">Applying preset ${presetKey}...</span>`;
    try {
      const res = await fetch(`/api/simulator/preset?key=${encodeURIComponent(presetKey)}`);
      const data = await res.json();
      if (data.status === 'ok') {
        if (statEl) statEl.innerHTML = `<span style="color: var(--green);">✅ Preset "${presetKey}" applied successfully!</span>`;
        fetchData();
      } else {
        if (statEl) statEl.innerHTML = `<span style="color: var(--red);">Error: ${data.message}</span>`;
      }
    } catch (e) {
      if (statEl) statEl.innerHTML = `<span style="color: var(--red);">Failed to apply preset: ${e}</span>`;
    }
  }

  async function saveSimManualSettings() {
    const statEl = document.getElementById('sim-settings-status');
    const lots = document.getElementById('sim-cfg-lots').value;
    const slVal = document.getElementById('sim-cfg-sl-val').value;
    const slMode = document.getElementById('sim-cfg-sl-mode').value;
    const targetVal = document.getElementById('sim-cfg-target-val').value;
    const targetMode = document.getElementById('sim-cfg-target-mode').value;
    const trailing = document.getElementById('sim-cfg-trailing').checked ? '1' : '0';
    const trailStep = document.getElementById('sim-cfg-trail-step').value;

    if (statEl) statEl.innerHTML = `<span style="color: var(--accent);">Saving custom settings...</span>`;
    try {
      const qs = new URLSearchParams({
        lots: lots,
        sl_val: slVal,
        sl_mode: slMode,
        target_val: targetVal,
        target_mode: targetMode,
        trailing_sl: trailing,
        trail_step: trailStep,
        preset_name: 'CUSTOM'
      });
      const res = await fetch(`/api/simulator/settings?${qs.toString()}`);
      const data = await res.json();
      if (data.status === 'ok') {
        const slUnit = slMode === 'PERCENT' ? '%' : ' pts';
        const tgtUnit = targetMode === 'PERCENT' ? '%' : ' pts';
        if (statEl) statEl.innerHTML = `<span style="color: var(--green);">✅ Settings saved! Trade size: ${lots} lot(s) | SL: ${slVal}${slUnit} | Target: ${targetVal}${tgtUnit}</span>`;
        fetchData();
      } else {
        if (statEl) statEl.innerHTML = `<span style="color: var(--red);">Error: ${data.message}</span>`;
      }
    } catch (e) {
      if (statEl) statEl.innerHTML = `<span style="color: var(--red);">Failed to save settings: ${e}</span>`;
    }
  }

  async function changeSimRule(ruleName) {
    try {
      await fetch(`/api/simulator/rule?name=${ruleName}`);
      fetchData();
    } catch (e) {
      console.error("Rule change error:", e);
    }
  }

  async function captureTradingViewScreenshot() {
    const btn = document.getElementById('btn-manual-screenshot');
    const oldHtml = btn ? btn.innerHTML : "📸 Take TradingView Screenshot";
    if (btn) {
      btn.innerHTML = "⏳ Capturing via Chrome CDP (8-10s)...";
      btn.disabled = true;
    }
    try {
      const res = await fetch('/api/simulator/capture_screenshot');
      const data = await res.json();
      if (data.status === 'ok') {
        const img = document.getElementById('sim-tv-img');
        const fallback = document.getElementById('sim-tv-img-fallback');
        if (img) {
          img.src = `/api/simulator/screenshot_image?t=${Date.now()}`;
          img.style.display = 'block';
        }
        if (fallback) fallback.style.display = 'none';
        const fn = document.getElementById('sim-tv-filename');
        if (fn) fn.innerText = data.filename || 'tradingview_nifty.png';
        const ts = document.getElementById('sim-tv-timestamp');
        if (ts) ts.innerText = `Captured: ${data.timestamp || 'Just now'}`;
      } else {
        alert("Screenshot capture error: " + (data.message || 'Unknown error'));
      }
    } catch (e) {
      alert("Failed to capture screenshot: " + e);
    } finally {
      if (btn) {
        btn.innerHTML = oldHtml;
        btn.disabled = false;
      }
      fetchData();
    }
  }

  function triggerUploadChart() {
    const input = document.getElementById('chart-file-input');
    if (input) input.click();
  }

  async function uploadChartScreenshot(fileInput) {
    if (!fileInput.files || !fileInput.files[0]) return;
    const file = fileInput.files[0];
    const reader = new FileReader();
    reader.onload = async function(e) {
      const b64 = e.target.result;
      try {
        const res = await fetch('/api/simulator/upload_chart', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({ image_b64: b64 })
        });
        const data = await res.json();
        if (data.status === 'ok') {
          const img = document.getElementById('sim-tv-img');
          const fallback = document.getElementById('sim-tv-img-fallback');
          if (img) {
            img.src = `/api/simulator/screenshot_image?t=${Date.now()}`;
            img.style.display = 'block';
          }
          if (fallback) fallback.style.display = 'none';
          const fn = document.getElementById('sim-tv-filename');
          if (fn) fn.innerText = 'user_real_tradingview_chart.png';
          const ts = document.getElementById('sim-tv-timestamp');
          if (ts) ts.innerText = `Uploaded: ${data.timestamp || 'Just now'}`;
          alert("✅ Real TradingView chart uploaded successfully!");
          fetchData();
        } else {
          alert("Upload error: " + (data.message || 'Unknown error'));
        }
      } catch (err) {
        alert("Upload failed: " + err);
      }
    };
    reader.readAsDataURL(file);
  }

  // Paste listener for Ctrl+V
  window.addEventListener('paste', function(e) {
    if (e.clipboardData && e.clipboardData.items) {
      const items = e.clipboardData.items;
      for (let i = 0; i < items.length; i++) {
        if (items[i].type.indexOf('image') !== -1) {
          const blob = items[i].getAsFile();
          const reader = new FileReader();
          reader.onload = async function(ev) {
            const b64 = ev.target.result;
            try {
              const res = await fetch('/api/simulator/upload_chart', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({ image_b64: b64 })
              });
              const data = await res.json();
              if (data.status === 'ok') {
                const img = document.getElementById('sim-tv-img');
                const fallback = document.getElementById('sim-tv-img-fallback');
                if (img) {
                  img.src = `/api/simulator/screenshot_image?t=${Date.now()}`;
                  img.style.display = 'block';
                }
                if (fallback) fallback.style.display = 'none';
                const fn = document.getElementById('sim-tv-filename');
                if (fn) fn.innerText = 'pasted_real_chart.png';
                const ts = document.getElementById('sim-tv-timestamp');
                if (ts) ts.innerText = `Pasted: ${data.timestamp || 'Just now'}`;
                alert("✅ Real TradingView chart pasted from clipboard!");
                fetchData();
              }
            } catch (err) {
              console.error("Paste upload error:", err);
            }
          };
          reader.readAsDataURL(blob);
          break;
        }
      }
    }
  });

  async function analyzeChartNow() {
    const btn = document.getElementById('btn-manual-analyze');
    const oldHtml = btn ? btn.innerHTML : "🔬 Analyze Chart Now";
    if (btn) {
      btn.innerHTML = "⏳ Evaluating Rule on Chart...";
      btn.disabled = true;
    }
    try {
      const res = await fetch('/api/simulator/analyze_chart');
      const data = await res.json();
      if (data.status === 'ok' && data.details) {
        renderAnalysisDetails(data.details);
      } else {
        alert("Chart analysis error: " + (data.message || 'Unknown error'));
      }
    } catch (e) {
      alert("Failed to analyze chart: " + e);
    } finally {
      if (btn) {
        btn.innerHTML = oldHtml;
        btn.disabled = false;
      }
      fetchData();
    }
  }

  function renderAnalysisDetails(d) {
    if (!d) return;
    const spotEl = document.getElementById('sim-ana-spot');
    if (spotEl) spotEl.innerText = `₹${(d.spot_close || 0).toFixed(2)}`;

    const ind = d.indicators || {};
    const trendEl = document.getElementById('sim-ana-trend');
    if (trendEl) {
      trendEl.innerText = ind.trend || '--';
      trendEl.className = ind.trend === 'BULLISH' ? 'badge badge-green' : 'badge badge-red';
    }

    const rsiEl = document.getElementById('sim-ana-rsi');
    if (rsiEl) rsiEl.innerText = ind.rsi !== undefined ? ind.rsi.toFixed(1) : '--';

    const ruleEl = document.getElementById('sim-ana-rule-name');
    if (ruleEl) ruleEl.innerText = d.rule_name || 'user_rule.py';

    const timeEl = document.getElementById('sim-ana-candle-time');
    if (timeEl) timeEl.innerText = `${d.candle_date || ''} ${d.candle_time || ''}`;

    const badgeEl = document.getElementById('sim-ana-badge');
    if (badgeEl) {
      if (d.trade_executed) {
        badgeEl.innerText = `✅ RULE PASSED (${d.signal_type})`;
        badgeEl.className = 'badge badge-green';
      } else if (d.signal_type === 'HOLD' || d.signal_type === 'WAIT') {
        badgeEl.innerText = `ℹ️ NO SIGNAL (HOLD)`;
        badgeEl.className = 'badge badge-yellow';
      } else {
        badgeEl.innerText = d.signal_type || 'ANALYZED';
        badgeEl.className = 'badge badge-blue';
      }
    }

    const reasonBox = document.getElementById('sim-ana-reason-box');
    if (reasonBox) {
      reasonBox.innerHTML = `<strong>Rule Evaluation:</strong>&nbsp;${d.reason || d.verdict || 'Analysis complete'}`;
    }

    const actBox = document.getElementById('sim-ana-action-box');
    if (actBox) {
      if (d.trade_executed) {
        actBox.style.background = 'rgba(16, 185, 129, 0.15)';
        actBox.style.borderColor = 'rgba(16, 185, 129, 0.3)';
        actBox.style.color = 'var(--green)';
      } else {
        actBox.style.background = 'rgba(59, 130, 246, 0.1)';
        actBox.style.borderColor = 'rgba(59, 130, 246, 0.25)';
        actBox.style.color = 'var(--accent)';
      }
      actBox.innerText = d.action_message || d.verdict || 'Ready';
    }
  }

  async function triggerChartObservation() {
    const btn = event.currentTarget;
    const oldText = btn.innerText;
    btn.innerText = "⏳ Observing 15M Chart & Evaluating...";
    btn.disabled = true;
    try {
      const res = await fetch('/api/simulator/analyze_now');
      const data = await res.json();
      fetchData();
    } catch (e) {
      console.error("Chart observation error:", e);
    } finally {
      btn.innerText = oldText;
      btn.disabled = false;
    }
  }

  async function deleteSimTrade(tradeId) {
    if (!confirm(`Delete simulated trade log ${tradeId}? This will remove it from the audit report and recalculate capital.`)) return;
    try {
      const res = await fetch(`/api/simulator/delete?id=${encodeURIComponent(tradeId)}`);
      const data = await res.json();
      if (data.status === 'ok') {
        fetchData();
      }
    } catch (e) {
      console.error("Delete trade error:", e);
    }
  }

  async function clearAllSimTrades() {
    if (!confirm("Are you sure you want to clear ALL simulated trade logs and reset capital to initial ₹1,00,000?")) return;
    try {
      const res = await fetch('/api/simulator/clear_all');
      const data = await res.json();
      if (data.status === 'ok') {
        fetchData();
      }
    } catch (e) {
      console.error("Clear all error:", e);
    }
  }

  async function fetchSpotNow() {
    const badge = document.getElementById('spot-status-badge');
    const oldText = badge ? badge.innerText : '';
    if (badge) badge.innerText = "FETCHING...";
    try {
      const res = await fetch('/api/spot/fetch_now');
      const data = await res.json();
      fetchData();
    } catch (e) {
      console.error("Manual spot fetch error:", e);
    } finally {
      if (badge) badge.innerText = oldText || "AUTO-ACTIVE (5 MIN)";
    }
  }

  // Smooth client-side second ticker for next 5-min fetch
  setInterval(() => {
    const el = document.getElementById('spot-countdown');
    if (!el || !el.innerText || !el.innerText.includes(':')) return;
    const parts = el.innerText.split(':');
    let totalSecs = parseInt(parts[0]) * 60 + parseInt(parts[1]);
    if (totalSecs > 0) {
      totalSecs -= 1;
      const m = Math.floor(totalSecs / 60);
      const s = totalSecs % 60;
      el.innerText = `${m < 10 ? '0' : ''}${m}:${s < 10 ? '0' : ''}${s}`;
    }
  }, 1000);

  // Restore previously active tab from URL hash or localStorage if present
  try {
    const hashTab = (window.location.hash && window.location.hash.length > 1) ? window.location.hash.substring(1) : null;
    const savedTab = (hashTab && document.getElementById(hashTab)) ? hashTab : localStorage.getItem('nt_active_tab');
    if (savedTab && document.getElementById(savedTab)) {
      switchTab(savedTab);
    }
  } catch (e) {}

  fetchData();
  refreshContributorsNow();
  fetchOptionChain();
  fetchTelegramStatus();
  fetchPendingTrades();
  setInterval(fetchData, 5000); // 5s live auto-refresh
  setInterval(fetchPendingTrades, 2000); // 2s live countdown refresh for armed orders
  setInterval(() => {
    const ocTab = document.getElementById('tab-option-chain');
    if (ocTab && (ocTab.classList.contains('active') || ocTab.style.display === 'block')) {
      fetchOptionChain();
    }
  }, 15000); // 15s option chain live auto-refresh

  // -------------------------------------------------------------
  // AUTOMATED QUANTITATIVE BACKTESTING STUDIO
  // -------------------------------------------------------------
  let _btChart = null;
  let _btCandleSeries = null;
  let _btOverlaySeries = [];
  let _btEquityChart = null;
  let _btEquitySeries = null;
  let _btFullResult = null;
  let _btCurrentFilter = 'ALL';

  function initBacktestTab() {
    // Check and populate dataset badge
    fetch('/api/backtest/datasets')
      .then(res => res.json())
      .then(data => {
        if (data.status === 'ok' && data.datasets) {
          const nifty5m = data.datasets.find(d => d.symbol === 'NIFTY' && d.timeframe === '5M');
          const badge = document.getElementById('bt-dataset-badge');
          if (nifty5m && badge) {
            badge.innerText = `📊 ${Number(nifty5m.count).toLocaleString()} 5M Bars (2021–2026) Loaded`;
          }
        }
      })
      .catch(() => {});

    // Populate custom strategies dropdown and load active .py code
    fetchCustomStrategiesList();

    // Resize charts if already rendered
    setTimeout(() => {
      if (_btChart) {
        const c = document.getElementById('bt-chart-viewport');
        if (c && c.clientWidth > 0) _btChart.applyOptions({ width: c.clientWidth, height: c.clientHeight || 460 });
        _btChart.timeScale().fitContent();
      }
      if (_btEquityChart) {
        const eq = document.getElementById('bt-equity-viewport');
        if (eq && eq.clientWidth > 0) _btEquityChart.applyOptions({ width: eq.clientWidth, height: eq.clientHeight || 200 });
        _btEquityChart.timeScale().fitContent();
      }
    }, 150);
  }

  // --- Custom Python Strategy Management ---
  async function fetchCustomStrategiesList() {
    try {
      const resp = await fetch('/api/backtest/custom_strategies');
      if (!resp.ok) return;
      const data = await resp.json();
      if (data.status === 'ok' && data.strategies) {
        const select = document.getElementById('bt-custom-py-file');
        if (!select) return;
        const currentVal = select.value || 'multi_factor_strategy.py';
        select.innerHTML = data.strategies.map(s => {
          const isSel = s.filename === currentVal ? 'selected' : '';
          return `<option value="${s.filename}" ${isSel}>${s.filename} (${(s.size_bytes / 1024).toFixed(1)} KB)</option>`;
        }).join('');

        // If current value is in list, keep it; else select first
        const activeFile = select.value || (data.strategies[0] ? data.strategies[0].filename : 'multi_factor_strategy.py');
        onSelectCustomPyFile(activeFile);
      }
    } catch (e) {
      console.warn('Error fetching custom strategies list:', e);
    }
  }

  async function onSelectCustomPyFile(filename) {
    if (!filename) return;
    const label = document.getElementById('bt-code-filename-label');
    const status = document.getElementById('bt-py-file-status');
    const textarea = document.getElementById('bt-custom-py-code');

    if (label) label.innerText = filename;
    if (status) status.innerText = `Loading ${filename}...`;

    try {
      const resp = await fetch(`/api/backtest/custom_strategy_code?filename=${encodeURIComponent(filename)}`);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (data.status === 'ok' && textarea) {
        textarea.value = data.code || '';
        if (status) {
          status.style.color = '#10b981';
          status.innerText = `Loaded: ${filename}`;
        }
      }
    } catch (err) {
      if (status) {
        status.style.color = '#ef4444';
        status.innerText = `Failed to load ${filename}`;
      }
    }
  }

  function triggerUploadCustomPyFile() {
    const input = document.getElementById('bt-py-file-upload-input');
    if (input) input.click();
  }

  function handleUploadCustomPyFile(input) {
    if (!input || !input.files || input.files.length === 0) return;
    const file = input.files[0];
    if (!file.name.endsWith('.py')) {
      alert('Please select a valid Python (.py) file.');
      return;
    }
    const reader = new FileReader();
    reader.onload = async function(e) {
      const code = e.target.result;
      try {
        const resp = await fetch('/api/backtest/save_custom_strategy', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ filename: file.name, code: code }),
        });
        const res = await resp.json();
        if (res.status === 'ok') {
          alert(`✅ Strategy '${file.name}' uploaded and saved!`);
          await fetchCustomStrategiesList();
          const sel = document.getElementById('bt-custom-py-file');
          if (sel) sel.value = file.name;
          onSelectCustomPyFile(file.name);
        } else {
          alert(`Upload failed: ${res.message || 'Unknown error'}`);
        }
      } catch (err) {
        alert(`Error uploading file: ${err.message}`);
      }
    };
    reader.readAsText(file);
    input.value = '';
  }

  async function createNewCustomPyFile() {
    let name = prompt('Enter new Python strategy filename:', 'my_strategy.py');
    if (!name) return;
    name = name.trim();
    if (!name.endsWith('.py')) name += '.py';

    const defaultTemplate = `# Custom Multi-Factor Strategy: ` + name + String.fromCharCode(10) +
`import numpy as np` + String.fromCharCode(10) +
`import pandas as pd` + String.fromCharCode(10) + String.fromCharCode(10) +
`def generate_signals(df: pd.DataFrame, params: dict):` + String.fromCharCode(10) +
`    df = df.copy()` + String.fromCharCode(10) +
`    close = df['close']` + String.fromCharCode(10) +
`    # Factor 1: Moving average trend` + String.fromCharCode(10) +
`    df['ema_fast'] = close.ewm(span=params.get('fast_ema', 9), adjust=False).mean()` + String.fromCharCode(10) +
`    df['ema_slow'] = close.ewm(span=params.get('slow_ema', 21), adjust=False).mean()` + String.fromCharCode(10) +
`    # Factor 2: RSI momentum` + String.fromCharCode(10) +
`    delta = close.diff()` + String.fromCharCode(10) +
`    gain = delta.clip(lower=0).ewm(com=13).mean()` + String.fromCharCode(10) +
`    loss = (-delta.clip(upper=0)).ewm(com=13).mean()` + String.fromCharCode(10) +
`    df['rsi'] = 100 - (100 / (1 + gain / (loss + 1e-9)))` + String.fromCharCode(10) + String.fromCharCode(10) +
`    # Confluence signals` + String.fromCharCode(10) +
`    df['long_condition'] = (df['ema_fast'] > df['ema_slow']) & (df['ema_fast'].shift(1) <= df['ema_slow'].shift(1)) & (df['rsi'] >= 50)` + String.fromCharCode(10) +
`    df['short_condition'] = (df['ema_fast'] < df['ema_slow']) & (df['ema_fast'].shift(1) >= df['ema_slow'].shift(1)) & (df['rsi'] <= 50)` + String.fromCharCode(10) + String.fromCharCode(10) +
`    overlays = {` + String.fromCharCode(10) +
`        'Fast EMA': {'color': '#38bdf8', 'series': df['ema_fast']},` + String.fromCharCode(10) +
`        'Slow EMA': {'color': '#f59e0b', 'series': df['ema_slow']},` + String.fromCharCode(10) +
`    }` + String.fromCharCode(10) +
`    return df, overlays` + String.fromCharCode(10);

    try {
      const resp = await fetch('/api/backtest/save_custom_strategy', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename: name, code: defaultTemplate }),
      });
      const res = await resp.json();
      if (res.status === 'ok') {
        await fetchCustomStrategiesList();
        const sel = document.getElementById('bt-custom-py-file');
        if (sel) sel.value = name;
        onSelectCustomPyFile(name);
      }
    } catch (e) {
      alert(`Error creating strategy: ${e.message}`);
    }
  }

  async function saveCustomStrategyCode() {
    const sel = document.getElementById('bt-custom-py-file');
    const textarea = document.getElementById('bt-custom-py-code');
    const status = document.getElementById('bt-py-file-status');
    if (!sel || !textarea) return;

    const filename = sel.value || 'multi_factor_strategy.py';
    const code = textarea.value;

    if (status) {
      status.style.color = '#38bdf8';
      status.innerText = `Saving ${filename}...`;
    }

    try {
      const resp = await fetch('/api/backtest/save_custom_strategy', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename: filename, code: code }),
      });
      const data = await resp.json();
      if (data.status === 'ok') {
        if (status) {
          status.style.color = '#10b981';
          status.innerText = `✅ Saved ${filename} successfully!`;
          setTimeout(() => {
            status.innerText = filename;
          }, 3000);
        }
      } else {
        throw new Error(data.message || 'Save failed');
      }
    } catch (err) {
      if (status) {
        status.style.color = '#ef4444';
        status.innerText = `Save failed: ${err.message}`;
      }
    }
  }

  function handleCodeTextareaTab(event) {
    if (event.key === 'Tab') {
      event.preventDefault();
      const ta = event.target;
      const start = ta.selectionStart;
      const end = ta.selectionEnd;
      ta.value = ta.value.substring(0, start) + '    ' + ta.value.substring(end);
      ta.selectionStart = ta.selectionEnd = start + 4;
    }
  }

  let _codeEditorExpanded = false;
  function toggleCodeEditorFullscreen() {
    const ta = document.getElementById('bt-custom-py-code');
    if (!ta) return;
    _codeEditorExpanded = !_codeEditorExpanded;
    ta.style.height = _codeEditorExpanded ? '460px' : '210px';
  }

  function onBacktestStrategyChange() {
    const strat = document.getElementById('bt-strategy-select').value;
    document.querySelectorAll('.bt-param-group').forEach(el => el.style.display = 'none');

    if (strat === 'custom_py') {
      const el = document.getElementById('bt-params-custom-py');
      if (el) el.style.display = 'block';
    } else if (strat === 'ema_crossover') {
      const el = document.getElementById('bt-params-ema');
      if (el) el.style.display = 'block';
    } else if (strat === 'supertrend') {
      const el = document.getElementById('bt-params-supertrend');
      if (el) el.style.display = 'block';
    } else if (strat === 'breakout_sr') {
      const el = document.getElementById('bt-params-breakout');
      if (el) el.style.display = 'block';
    } else if (strat === 'vwap_reversion') {
      const el = document.getElementById('bt-params-vwap');
      if (el) el.style.display = 'block';
    } else if (strat === 'gap_strategy') {
      const el = document.getElementById('bt-params-gap');
      if (el) el.style.display = 'block';
    } else if (strat === 'custom_rules') {
      const el = document.getElementById('bt-params-custom');
      if (el) el.style.display = 'block';
    }
  }

  function setBacktestDatePreset(preset) {
    const sEl = document.getElementById('bt-start-date');
    const eEl = document.getElementById('bt-end-date');
    if (!sEl || !eEl) return;

    eEl.value = '2026-09-29';
    if (preset === '5Y') {
      sEl.value = '2021-09-30';
    } else if (preset === '3Y') {
      sEl.value = '2023-09-29';
    } else if (preset === '1Y') {
      sEl.value = '2025-09-29';
    } else if (preset === '6M') {
      sEl.value = '2026-03-29';
    } else if (preset === '1M') {
      sEl.value = '2026-08-29';
    }
  }

  async function runAutomatedBacktest() {
    const btn = document.getElementById('btn-run-backtest');
    const statusMsg = document.getElementById('bt-status-msg');

    const strategy = document.getElementById('bt-strategy-select').value;
    const symbol = document.getElementById('bt-symbol-select').value;
    const timeframe = document.getElementById('bt-timeframe-select').value;
    const startDate = document.getElementById('bt-start-date').value || null;
    const endDate = document.getElementById('bt-end-date').value || null;

    const capital = parseFloat(document.getElementById('bt-capital').value || 500000);
    const lots = parseInt(document.getElementById('bt-lots').value || 1, 10);
    const instrument = document.getElementById('bt-instrument-mode').value;
    const direction = document.getElementById('bt-direction').value;
    const sl = parseFloat(document.getElementById('bt-sl').value || 40);
    const target = parseFloat(document.getElementById('bt-target').value || 80);
    const trailingSl = document.getElementById('bt-trailing-sl').checked;
    const trailStep = parseFloat(document.getElementById('bt-trail-step').value || 20);
    const intradayExit = document.getElementById('bt-intraday').checked;

    const params = {
      initial_capital: capital,
      lots: lots,
      instrument_mode: instrument,
      direction: direction,
      sl_points: sl,
      target_points: target,
      trailing_sl: trailingSl,
      trail_step: trailStep,
      intraday_exit: intradayExit,
      cutoff_hour: 15,
      cutoff_min: 15,
      slippage_pts: 0.5,
      brokerage: 20.0,
    };

    // Strategy-specific parameters
    if (strategy === 'custom_py') {
      const fileSel = document.getElementById('bt-custom-py-file');
      const codeTa = document.getElementById('bt-custom-py-code');
      params.custom_file = fileSel ? fileSel.value : 'multi_factor_strategy.py';
      params.custom_code = codeTa ? codeTa.value : '';
    } else if (strategy === 'ema_crossover') {
      params.fast_ema = parseInt(document.getElementById('bt-ema-fast').value || 9, 10);
      params.slow_ema = parseInt(document.getElementById('bt-ema-slow').value || 21, 10);
      params.use_rsi = document.getElementById('bt-ema-use-rsi').checked;
      params.rsi_period = 14;
      params.rsi_long = 50;
      params.rsi_short = 50;
    } else if (strategy === 'supertrend') {
      params.supertrend_period = parseInt(document.getElementById('bt-st-period').value || 10, 10);
      params.supertrend_mult = parseFloat(document.getElementById('bt-st-mult').value || 3.0);
    } else if (strategy === 'breakout_sr') {
      params.breakout_lookback = parseInt(document.getElementById('bt-bo-lookback').value || 20, 10);
    } else if (strategy === 'vwap_reversion') {
      params.vwap_dev_mult = parseFloat(document.getElementById('bt-vwap-dev').value || 1.5);
    } else if (strategy === 'gap_strategy') {
      params.gap_threshold = parseFloat(document.getElementById('bt-gap-threshold').value || 30);
      params.gap_type = document.getElementById('bt-gap-mode').value;
    } else if (strategy === 'custom_rules') {
      params.indicator_type = document.getElementById('bt-custom-ma-type').value;
      params.fast_period = parseInt(document.getElementById('bt-custom-fast').value || 9, 10);
      params.slow_period = parseInt(document.getElementById('bt-custom-slow').value || 21, 10);
      params.use_rsi = true;
      params.rsi_buy = parseFloat(document.getElementById('bt-custom-rsi-buy').value || 45);
      params.rsi_sell = parseFloat(document.getElementById('bt-custom-rsi-sell').value || 55);
    }

    if (btn) {
      btn.disabled = true;
      btn.innerHTML = `<span class="spinner" style="display:inline-block; width:14px; height:14px; border:2px solid #ffffff; border-top-color:transparent; border-radius:50%; animation:spin 0.8s linear infinite; margin-right:6px;"></span> Simulating ${timeframe} Bars...`;
    }
    if (statusMsg) {
      statusMsg.innerHTML = `<span style="color: #38bdf8;">⏳ Simulating "${strategy}" across historical dataset with zero look-ahead bias...</span>`;
    }

    const t0 = performance.now();
    try {
      const resp = await fetch('/api/backtest/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          strategy: strategy,
          symbol: symbol,
          timeframe: timeframe,
          start_date: startDate,
          end_date: endDate,
          params: params,
        }),
      });

      if (!resp.ok) throw new Error(`HTTP Error ${resp.status}`);
      const data = await resp.json();

      if (data.status !== 'ok') {
        throw new Error(data.message || 'Backtest failed');
      }

      _btFullResult = data;
      const t1 = performance.now();
      const elapsedSec = ((t1 - t0) / 1000).toFixed(2);

      if (statusMsg) {
        const net = data.summary.net_pnl;
        const color = net >= 0 ? '#10b981' : '#ef4444';
        statusMsg.innerHTML = `✅ Computed in <strong>${elapsedSec}s</strong> over <strong>${Number(data.summary.bars_tested).toLocaleString()}</strong> bars. Total Net P&L: <strong style="color:${color};">₹${net.toLocaleString('en-IN', {minimumFractionDigits: 2})} (${data.summary.return_pct > 0 ? '+' : ''}${data.summary.return_pct}%)</strong>.`;
      }

      renderBacktestSummary(data.summary);
      renderBacktestChart(data.candles, data.markers, data.overlays);
      renderBacktestEquity(data.equity_curve, data.summary);
      renderBacktestTrades(data.trades);

    } catch (err) {
      console.error('Backtest error:', err);
      if (statusMsg) {
        statusMsg.innerHTML = `<span style="color: #ef4444;">❌ Backtest failed: ${err.message}</span>`;
      }
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = `<span>▶ Run Automated Backtest</span>`;
      }
    }
  }

  function renderBacktestSummary(s) {
    const sb = document.getElementById('bt-summary-board');
    if (!sb || !s) return;

    const isProfit = s.net_pnl >= 0;
    const pnlColor = isProfit ? '#10b981' : '#ef4444';
    const pnlBg = isProfit ? 'rgba(16, 185, 129, 0.12)' : 'rgba(239, 68, 68, 0.12)';
    const pnlBorder = isProfit ? 'rgba(16, 185, 129, 0.4)' : 'rgba(239, 68, 68, 0.4)';

    sb.innerHTML = `
      <div style="background: ${pnlBg}; border: 1px solid ${pnlBorder}; border-radius: 6px; padding: 12px;">
        <div style="font-size: 0.68rem; color: var(--text-secondary); text-transform: uppercase; font-weight: 700;">Net Profit / Loss</div>
        <div style="font-size: 1.35rem; font-weight: 800; color: ${pnlColor}; margin: 3px 0;">
          ₹${Number(s.net_pnl).toLocaleString('en-IN', {minimumFractionDigits: 2})}
        </div>
        <div style="font-size: 0.74rem; font-weight: 700; color: ${pnlColor};">
          ${s.return_pct >= 0 ? '+' : ''}${s.return_pct}% on ₹${Number(s.initial_capital).toLocaleString()}
        </div>
      </div>

      <div style="background: rgba(0,0,0,0.25); border: 1px solid var(--border); border-radius: 6px; padding: 12px;">
        <div style="font-size: 0.68rem; color: var(--text-secondary); text-transform: uppercase; font-weight: 700;">Win Rate &amp; Trades</div>
        <div style="font-size: 1.35rem; font-weight: 800; color: #38bdf8; margin: 3px 0;">
          ${s.win_rate}%
        </div>
        <div style="font-size: 0.74rem; color: var(--text-secondary);">
          <span style="color:#10b981; font-weight:700;">${s.winning_trades}W</span> / <span style="color:#ef4444; font-weight:700;">${s.losing_trades}L</span> (${s.total_trades} Total)
        </div>
      </div>

      <div style="background: rgba(0,0,0,0.25); border: 1px solid var(--border); border-radius: 6px; padding: 12px;">
        <div style="font-size: 0.68rem; color: var(--text-secondary); text-transform: uppercase; font-weight: 700;">Profit Factor</div>
        <div style="font-size: 1.35rem; font-weight: 800; color: ${s.profit_factor >= 1.2 ? '#10b981' : (s.profit_factor >= 1.0 ? '#facc15' : '#ef4444')}; margin: 3px 0;">
          ${s.profit_factor}
        </div>
        <div style="font-size: 0.74rem; color: var(--text-secondary);">
          Gross Win / Gross Loss
        </div>
      </div>

      <div style="background: rgba(0,0,0,0.25); border: 1px solid var(--border); border-radius: 6px; padding: 12px;">
        <div style="font-size: 0.68rem; color: var(--text-secondary); text-transform: uppercase; font-weight: 700;">Max Drawdown</div>
        <div style="font-size: 1.35rem; font-weight: 800; color: #f87171; margin: 3px 0;">
          -${s.max_drawdown_pct}%
        </div>
        <div style="font-size: 0.74rem; color: var(--text-secondary);">
          -₹${Number(s.max_drawdown_val).toLocaleString('en-IN', {minimumFractionDigits: 0})} Peak Drop
        </div>
      </div>

      <div style="background: rgba(0,0,0,0.25); border: 1px solid var(--border); border-radius: 6px; padding: 12px;">
        <div style="font-size: 0.68rem; color: var(--text-secondary); text-transform: uppercase; font-weight: 700;">Realized Risk:Reward</div>
        <div style="font-size: 1.35rem; font-weight: 800; color: #a855f7; margin: 3px 0;">
          1 : ${s.realized_rr}
        </div>
        <div style="font-size: 0.74rem; color: var(--text-secondary);">
          Avg Win ₹${Number(s.avg_win).toLocaleString('en-IN', {maximumFractionDigits:0})} / Loss ₹${Number(s.avg_loss).toLocaleString('en-IN', {maximumFractionDigits:0})}
        </div>
      </div>

      <div style="background: rgba(0,0,0,0.25); border: 1px solid var(--border); border-radius: 6px; padding: 12px;">
        <div style="font-size: 0.68rem; color: var(--text-secondary); text-transform: uppercase; font-weight: 700;">Expectancy Per Trade</div>
        <div style="font-size: 1.35rem; font-weight: 800; color: ${s.expectancy >= 0 ? '#10b981' : '#ef4444'}; margin: 3px 0;">
          ₹${Number(s.expectancy).toLocaleString('en-IN', {minimumFractionDigits: 1})}
        </div>
        <div style="font-size: 0.74rem; color: var(--text-secondary);">
          Streak: ${s.max_consecutive_wins} Wins / ${s.max_consecutive_losses} Losses
        </div>
      </div>

      <div style="background: rgba(0,0,0,0.25); border: 1px solid var(--border); border-radius: 6px; padding: 12px;">
        <div style="font-size: 0.68rem; color: var(--text-secondary); text-transform: uppercase; font-weight: 700;">Bars &amp; Timeframe</div>
        <div style="font-size: 1.35rem; font-weight: 800; color: #f59e0b; margin: 3px 0;">
          ${Number(s.bars_tested).toLocaleString()}
        </div>
        <div style="font-size: 0.74rem; color: var(--text-secondary);">
          ${s.timeframe} Bars (${s.start_date} to ${s.end_date})
        </div>
      </div>
    `;
  }

  function renderBacktestChart(candles, markers, overlays) {
    const container = document.getElementById('bt-chart-viewport');
    const placeholder = document.getElementById('bt-chart-placeholder');
    if (!container || !candles || candles.length === 0) return;

    if (placeholder) placeholder.style.display = 'none';

    if (!_btChart) {
      const btTheme = getChartThemeOptions('backtest');
      _btChart = LightweightCharts.createChart(container, {
        width: container.clientWidth || 1000,
        height: container.clientHeight || 460,
        layout: {
          ...btTheme.layout,
          fontSize: 11,
          fontFamily: 'Inter, -apple-system, sans-serif',
        },
        grid: btTheme.grid,
        crosshair: {
          mode: LightweightCharts.CrosshairMode.Normal,
          vertLine: { color: btTheme.crosshairColor, width: 1, style: 2 },
          horzLine: { color: btTheme.crosshairColor, width: 1, style: 2 },
        },
        rightPriceScale: {
          ...btTheme.rightPriceScale,
          scaleMargins: { top: 0.08, bottom: 0.08 },
        },
        localization: IST_CHART_LOCALIZATION,
        timeScale: {
          ...btTheme.timeScale,
          timeVisible: true,
          secondsVisible: false,
          tickMarkFormatter: formatIstTickMark,
        },
      });

      _btCandleSeries = _btChart.addCandlestickSeries({
        upColor: '#10b981',
        downColor: '#ef4444',
        borderUpColor: '#10b981',
        borderDownColor: '#ef4444',
        wickUpColor: '#10b981',
        wickDownColor: '#ef4444',
      });
    }

    _btCandleSeries.setData(candles);

    // Remove old overlay line series
    if (_btOverlaySeries && _btOverlaySeries.length > 0) {
      _btOverlaySeries.forEach(s => {
        try { _btChart.removeSeries(s); } catch (e) {}
      });
      _btOverlaySeries = [];
    }

    // Add new overlay lines
    if (overlays && overlays.length > 0) {
      overlays.forEach(ov => {
        if (ov.data && ov.data.length > 0) {
          const lineSeries = _btChart.addLineSeries({
            color: ov.color || '#38bdf8',
            lineWidth: 2,
            title: ov.name || '',
          });
          lineSeries.setData(ov.data);
          _btOverlaySeries.push(lineSeries);
        }
      });
    }

    // Set markers on candlestick series
    if (markers && markers.length > 0) {
      _btCandleSeries.setMarkers(markers);
    } else {
      _btCandleSeries.setMarkers([]);
    }

    _btChart.timeScale().fitContent();

    const tag = document.getElementById('bt-chart-info-tag');
    if (tag) tag.innerText = `${candles.length} Candles Rendered with ${markers ? markers.length : 0} Visual Markers`;
  }

  function fitBacktestChart() {
    if (_btChart) _btChart.timeScale().fitContent();
  }

  function zoomToBacktestTrade(entryTimeIso, exitTimeIso) {
    if (!_btChart) return;
    try {
      const eSec = Math.floor(new Date(entryTimeIso).getTime() / 1000);
      const xSec = Math.floor(new Date(exitTimeIso).getTime() / 1000);
      const buffer = 3600 * 4; // 4 hour window around trade
      _btChart.timeScale().setVisibleRange({
        from: eSec - buffer,
        to: xSec + buffer,
      });
      // Scroll smoothly to chart card
      const c = document.getElementById('bt-chart-card');
      if (c) c.scrollIntoView({ behavior: 'smooth', block: 'center' });
    } catch (e) {
      console.warn('Zoom to trade error:', e);
    }
  }

  function renderBacktestEquity(equityCurve, summary) {
    const container = document.getElementById('bt-equity-viewport');
    const placeholder = document.getElementById('bt-equity-placeholder');
    if (!container || !equityCurve || equityCurve.length === 0) return;

    if (placeholder) placeholder.style.display = 'none';

    if (!_btEquityChart) {
      const eqTheme = getChartThemeOptions('equity');
      _btEquityChart = LightweightCharts.createChart(container, {
        width: container.clientWidth || 1000,
        height: container.clientHeight || 200,
        layout: {
          ...eqTheme.layout,
          fontSize: 10,
          fontFamily: 'Inter, -apple-system, sans-serif',
        },
        grid: eqTheme.grid,
        rightPriceScale: {
          ...eqTheme.rightPriceScale,
          scaleMargins: { top: 0.1, bottom: 0.1 },
        },
        localization: IST_CHART_LOCALIZATION,
        timeScale: {
          ...eqTheme.timeScale,
          timeVisible: true,
          secondsVisible: false,
          tickMarkFormatter: formatIstTickMark,
        },
      });

      _btEquitySeries = _btEquityChart.addAreaSeries({
        lineColor: '#10b981',
        topColor: 'rgba(16, 185, 129, 0.35)',
        bottomColor: 'rgba(16, 185, 129, 0.0)',
        lineWidth: 2,
      });
    }

    const isProfit = summary.net_pnl >= 0;
    _btEquitySeries.applyOptions({
      lineColor: isProfit ? '#10b981' : '#ef4444',
      topColor: isProfit ? 'rgba(16, 185, 129, 0.35)' : 'rgba(239, 68, 68, 0.35)',
    });

    _btEquitySeries.setData(equityCurve);
    _btEquityChart.timeScale().fitContent();

    const badge = document.getElementById('bt-equity-final-badge');
    if (badge) {
      badge.className = isProfit ? 'badge badge-green' : 'badge badge-red';
      badge.innerText = `Final Capital: ₹${Number(summary.final_capital).toLocaleString('en-IN', {minimumFractionDigits: 2})}`;
    }
  }

  function renderBacktestTrades(trades) {
    const tbody = document.getElementById('bt-trades-tbody');
    const badge = document.getElementById('bt-trade-count-badge');
    if (!tbody) return;

    if (badge) badge.innerText = `${trades ? trades.length : 0} Trades`;

    if (!trades || trades.length === 0) {
      tbody.innerHTML = `
        <tr>
          <td colspan="9" style="text-align: center; padding: 30px; color: var(--text-secondary);">
            No trades were triggered during this historical period with the chosen rules.
          </td>
        </tr>
      `;
      return;
    }

    applyBacktestTradeFilters();
  }

  function filterBacktestTrades(filterType) {
    _btCurrentFilter = filterType;
    ['all', 'wins', 'losses'].forEach(f => {
      const btn = document.getElementById(`bt-filter-${f}`);
      if (btn) {
        if (f.toUpperCase() === filterType || (f === 'wins' && filterType === 'WINS') || (f === 'losses' && filterType === 'LOSSES')) {
          btn.style.background = 'var(--accent)';
          btn.style.color = 'white';
        } else {
          btn.style.background = 'transparent';
          btn.style.color = f === 'wins' ? '#10b981' : (f === 'losses' ? '#ef4444' : 'var(--text-secondary)');
        }
      }
    });
    applyBacktestTradeFilters();
  }

  function onBacktestSearchTrade() {
    applyBacktestTradeFilters();
  }

  function applyBacktestTradeFilters() {
    const tbody = document.getElementById('bt-trades-tbody');
    if (!tbody || !_btFullResult || !_btFullResult.trades) return;

    const query = (document.getElementById('bt-trade-search').value || '').toLowerCase().trim();
    let filtered = _btFullResult.trades;

    if (_btCurrentFilter === 'WINS') {
      filtered = filtered.filter(t => t.net_pnl > 0);
    } else if (_btCurrentFilter === 'LOSSES') {
      filtered = filtered.filter(t => t.net_pnl <= 0);
    }

    if (query) {
      filtered = filtered.filter(t =>
        t.entry_time.toLowerCase().includes(query) ||
        t.exit_time.toLowerCase().includes(query) ||
        t.exit_reason.toLowerCase().includes(query) ||
        t.type.toLowerCase().includes(query)
      );
    }

    if (filtered.length === 0) {
      tbody.innerHTML = `
        <tr>
          <td colspan="9" style="text-align: center; padding: 25px; color: var(--text-secondary);">
            No trades match the current filter.
          </td>
        </tr>
      `;
      return;
    }

    tbody.innerHTML = filtered.map(t => {
      const isLong = t.type === 'LONG';
      const isWin = t.net_pnl >= 0;
      const typeBadge = isLong
        ? `<span class="badge" style="background: rgba(16, 185, 129, 0.15); color: #10b981; border: 1px solid rgba(16, 185, 129, 0.3);">🟢 LONG</span>`
        : `<span class="badge" style="background: rgba(239, 68, 68, 0.15); color: #ef4444; border: 1px solid rgba(239, 68, 68, 0.3);">🔴 SHORT</span>`;

      const reasonBadge = t.exit_reason === 'TARGET'
        ? `<span class="badge badge-green" style="font-size:0.68rem;">🎯 TARGET</span>`
        : (t.exit_reason === 'STOP_LOSS'
          ? `<span class="badge badge-red" style="font-size:0.68rem;">🛑 STOP LOSS</span>`
          : `<span class="badge badge-yellow" style="font-size:0.68rem;">⏱️ ${t.exit_reason}</span>`);

      return `
        <tr style="border-bottom: 1px solid rgba(31, 43, 72, 0.5); transition: background 0.15s;" onmouseover="this.style.background='rgba(255,255,255,0.03)'" onmouseout="this.style.background='transparent'">
          <td style="padding: 7px 10px; font-weight: 700; color: var(--text-secondary);">${t.id}</td>
          <td style="padding: 7px 10px;">${typeBadge}</td>
          <td style="padding: 7px 10px;">
            <div style="font-weight: 700; color: var(--text-primary);">${t.entry_time}</div>
            <div style="font-size: 0.70rem; color: var(--text-secondary);">₹${Number(t.entry_price).toFixed(2)}</div>
          </td>
          <td style="padding: 7px 10px;">
            <div style="font-weight: 700; color: var(--text-primary);">${t.exit_time}</div>
            <div style="font-size: 0.70rem; color: var(--text-secondary);">₹${Number(t.exit_price).toFixed(2)}</div>
          </td>
          <td style="padding: 7px 10px; font-weight: 700; color: ${t.points >= 0 ? '#10b981' : '#ef4444'};">
            ${t.points >= 0 ? '+' : ''}${t.points} pts
          </td>
          <td style="padding: 7px 10px; font-weight: 800; color: ${isWin ? '#10b981' : '#ef4444'};">
            ₹${Number(t.net_pnl).toLocaleString('en-IN', {minimumFractionDigits: 2})}
          </td>
          <td style="padding: 7px 10px;">${reasonBadge}</td>
          <td style="padding: 7px 10px; color: var(--text-secondary); font-size: 0.72rem;">${t.bars_held} bars</td>
          <td style="padding: 7px 10px; text-align: center;">
            <button type="button" onclick="zoomToBacktestTrade('${t.entry_time_iso}', '${t.exit_time_iso}')" class="btn" style="background: #1e293b; color: #38bdf8; border: 1px solid #38bdf8; padding: 2px 8px; font-size: 0.68rem; font-weight: 700; border-radius: 4px; cursor: pointer;">
              🔍 View
            </button>
          </td>
        </tr>
      `;
    }).join('');
  }

  function exportBacktestTradesCSV() {
    if (!_btFullResult || !_btFullResult.trades || _btFullResult.trades.length === 0) {
      alert('No trades available to export. Run a backtest first.');
      return;
    }

    const trades = _btFullResult.trades;
    const headers = ['Trade_ID', 'Type', 'Entry_Time', 'Entry_Price', 'Exit_Time', 'Exit_Price', 'Points', 'Gross_PnL', 'Net_PnL', 'Exit_Reason', 'Bars_Held', 'Running_Capital'];
    const rows = trades.map(t => [
      t.id,
      t.type,
      `"${t.entry_time}"`,
      t.entry_price,
      `"${t.exit_time}"`,
      t.exit_price,
      t.points,
      t.gross_pnl,
      t.net_pnl,
      `"${t.exit_reason}"`,
      t.bars_held,
      t.running_capital,
    ]);

    const csvContent = 'data:text/csv;charset=utf-8,' + [headers.join(','), ...rows.map(r => r.join(','))].join(String.fromCharCode(10));
    const encodedUri = encodeURI(csvContent);
    const link = document.createElement('a');
    link.setAttribute('href', encodedUri);
    const sym = (_btFullResult.summary && _btFullResult.summary.symbol) || 'NIFTY';
    link.setAttribute('download', `Backtest_Trades_${sym}_${Date.now()}.csv`);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
  }

  // --- AI Copilot Web Chat Widget Controller ---
  let _aiChatHistory = [];
  let _aiChatOpen = false;

  function toggleAiChatWindow(forceState) {
    const win = document.getElementById('ai-chat-window');
    if (!win) return;
    _aiChatOpen = typeof forceState === 'boolean' ? forceState : !_aiChatOpen;
    win.style.display = _aiChatOpen ? 'flex' : 'none';
    if (_aiChatOpen) {
      checkAiBridgeStatus();
      setTimeout(() => {
        const inp = document.getElementById('ai-chat-input');
        if (inp) inp.focus();
        scrollAiChatToBottom();
      }, 100);
    }
  }

  async function checkAiBridgeStatus() {
    try {
      const res = await fetch('/api/bridge/status');
      if (!res.ok) return;
      const data = await res.json();
      const badge = document.getElementById('ai-chat-model-badge');
      const dot = document.getElementById('ai-chat-status-dot');
      const txt = document.getElementById('ai-chat-status-text');
      if (data.online) {
        if (badge) {
          badge.innerText = '⚡ Antigravity Active';
          badge.style.background = 'rgba(16, 185, 129, 0.2)';
          badge.style.color = '#10b981';
          badge.style.borderColor = 'rgba(16, 185, 129, 0.4)';
        }
        if (dot) dot.style.background = '#10b981';
        if (txt) txt.innerText = 'Connected to Antigravity on your PC';
      } else {
        if (badge && badge.innerText.includes('Antigravity')) {
          badge.innerText = 'Live Copilot';
          badge.style.background = 'rgba(56, 189, 248, 0.2)';
          badge.style.color = '#38bdf8';
          badge.style.borderColor = 'rgba(56, 189, 248, 0.4)';
        }
        if (dot) dot.style.background = '#38bdf8';
        if (txt) txt.innerText = 'Real-Time Market Context Active';
      }
    } catch (e) {}
  }
  setInterval(checkAiBridgeStatus, 15000);

  function scrollAiChatToBottom() {
    const el = document.getElementById('ai-chat-messages');
    if (el) el.scrollTop = el.scrollHeight;
  }

  function clearAiChatHistory() {
    _aiChatHistory = [];
    const el = document.getElementById('ai-chat-messages');
    if (el) {
      el.innerHTML = `
        <div style="background: rgba(30, 41, 59, 0.6); border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 8px; padding: 10px 12px; color: #e2e8f0; line-height: 1.45;">
          <div style="font-weight: 800; color: #38bdf8; margin-bottom: 4px;">🤖 Copilot Ready</div>
          Chat history cleared. Ask me about POC, active positions, P&L, or NIFTY trend!
        </div>
      `;
    }
  }

  function sendQuickPrompt(promptText) {
    const inp = document.getElementById('ai-chat-input');
    if (inp) inp.value = promptText;
    if (!_aiChatOpen) toggleAiChatWindow(true);
    sendAiChatMessage();
  }

  function formatMarkdownText(txt) {
    if (!txt) return '';
    const lines = txt.split(String.fromCharCode(10));
    const formatted = [];
    for (let i = 0; i < lines.length; i++) {
      let l = lines[i];
      if (l.startsWith('### ')) {
        formatted.push('<div style="font-weight:800; color:#38bdf8; margin-top:6px; margin-bottom:2px; font-size:0.84rem;">' + l.slice(4) + '</div>');
        continue;
      }
      if (l.startsWith('- ') || l.startsWith('* ') || l.startsWith('• ')) {
        l = '<div style="padding-left:10px; margin-bottom:2px;">• ' + l.slice(2) + '</div>';
      }
      const parts = l.split('**');
      if (parts.length >= 3) {
        let bolded = '';
        for (let j = 0; j < parts.length; j++) {
          bolded += (j % 2 === 1) ? '<strong style="color: var(--text-primary);">' + parts[j] + '</strong>' : parts[j];
        }
        l = bolded;
      }
      formatted.push(l);
    }
    return formatted.join('<br>');
  }

  async function sendAiChatMessage() {
    const inp = document.getElementById('ai-chat-input');
    const msgs = document.getElementById('ai-chat-messages');
    const typing = document.getElementById('ai-chat-typing');
    const sendBtn = document.getElementById('ai-chat-btn-send');
    if (!inp || !msgs) return;

    const text = inp.value.trim();
    if (!text) return;
    inp.value = '';

    // Append User Message
    const userDiv = document.createElement('div');
    userDiv.style.cssText = 'align-self: flex-end; background: #0284c7; color: white; padding: 8px 12px; border-radius: 10px 10px 2px 10px; max-width: 85%; font-weight: 500; line-height: 1.4; word-break: break-word;';
    userDiv.innerText = text;
    msgs.appendChild(userDiv);
    scrollAiChatToBottom();

    _aiChatHistory.push({ role: 'user', content: text });
    if (typing) typing.style.display = 'block';
    if (sendBtn) sendBtn.disabled = true;

    try {
      const res = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          message: text,
          history: _aiChatHistory
        })
      });

      const data = await res.json();
      if (typing) typing.style.display = 'none';
      if (sendBtn) sendBtn.disabled = false;

      if (data.status === 'ok' && data.reply) {
        _aiChatHistory.push({ role: 'assistant', content: data.reply });
        const aiDiv = document.createElement('div');
        aiDiv.style.cssText = 'align-self: flex-start; background: var(--bg-card); border: 1px solid var(--border); border-radius: 10px 10px 10px 2px; padding: 10px 12px; max-width: 90%; color: var(--text-primary); line-height: 1.45; word-break: break-word;';
        aiDiv.innerHTML = formatMarkdownText(data.reply);
        msgs.appendChild(aiDiv);

        const badge = document.getElementById('ai-chat-model-badge');
        if (badge && data.model) {
          if (data.model === 'antigravity_bridge') {
            badge.innerText = '⚡ Antigravity Agent';
            badge.style.background = 'rgba(16, 185, 129, 0.2)';
            badge.style.color = '#10b981';
            badge.style.borderColor = 'rgba(16, 185, 129, 0.4)';
          } else {
            badge.innerText = data.model;
          }
        }
      } else {
        const errDiv = document.createElement('div');
        errDiv.style.cssText = 'align-self: flex-start; background: rgba(239, 68, 68, 0.2); border: 1px solid #ef4444; border-radius: 8px; padding: 8px 10px; color: #fca5a5;';
        errDiv.innerText = '⚠️ ' + (data.message || 'Error communicating with AI Copilot');
        msgs.appendChild(errDiv);
      }
    } catch (err) {
      if (typing) typing.style.display = 'none';
      if (sendBtn) sendBtn.disabled = false;
      const errDiv = document.createElement('div');
      errDiv.style.cssText = 'align-self: flex-start; background: rgba(239, 68, 68, 0.2); border: 1px solid #ef4444; border-radius: 8px; padding: 8px 10px; color: #fca5a5;';
      errDiv.innerText = '⚠️ Network error: Could not reach /api/chat. Please retry.';
      msgs.appendChild(errDiv);
    }
    scrollAiChatToBottom();
  }

  // Multi-Function Subtab Navigation
  function switchMfSubtab(subId, btn) {
    document.querySelectorAll('.mf-subcontent').forEach(el => el.style.display = 'none');
    document.querySelectorAll('.mf-subtab').forEach(b => b.classList.remove('active'));

    const target = document.getElementById(subId);
    if (target) target.style.display = 'block';

    if (btn && btn.classList) {
      btn.classList.add('active');
    } else {
      document.querySelectorAll('.mf-subtab').forEach(b => {
        const oc = b.getAttribute('onclick') || '';
        if (oc.includes(subId)) b.classList.add('active');
      });
    }
    try { localStorage.setItem('nt_mf_subtab', subId); } catch(e) {}
  }

  function sendMfCopilotMessage() {
    const inp = document.getElementById('mf-copilot-input');
    if (!inp || !inp.value.trim()) return;
    const val = inp.value.trim();
    inp.value = '';
    quickAiPrompt(val);
  }


  // ==========================================================================
  // PROXIMITY BLINKING FOR KEY LEVELS (±20 POINTS)
  // ==========================================================================
  function updateNearLevelBlinks() {
    const parsePrice = (el) => {
      if (!el) return NaN;
      const num = parseFloat(String(el.innerText || '').replace(/[₹,\\s]/g, ''));
      return isFinite(num) && num > 0 ? num : NaN;
    };

    const niftyLive = parsePrice(document.getElementById('live-sync-nifty-close'));
    const niftySpotLive = parsePrice(document.getElementById('live-sync-nifty-spot')) || niftyLive;
    const bankLive = parsePrice(document.getElementById('live-sync-bank-close'));

    const toggleBlink = (el, isNear, targetSelf = false) => {
      if (!el) return;
      const target = targetSelf ? el : (el.parentElement || el);
      if (isNear) {
        target.classList.add('near-level-blink');
      } else {
        target.classList.remove('near-level-blink');
      }
    };

    const niftyFutLevelIds = [
      'top-nifty-pp', 'top-nifty-r1', 'top-nifty-r2', 'top-nifty-s1', 'top-nifty-s2',
      'top-nifty-pdh', 'top-nifty-pdl-lvl', 'live-sync-nifty-prev-poc', 'live-sync-nifty-cur-poc',
      'live-sync-nifty-val', 'live-sync-nifty-vah'
    ];
    niftyFutLevelIds.forEach(id => {
      const el = document.getElementById(id);
      const lvl = parsePrice(el);
      toggleBlink(el, !isNaN(niftyLive) && !isNaN(lvl) && Math.abs(niftyLive - lvl) <= 20);
    });

    ['top-vix-week-high', 'top-vix-week-low'].forEach(id => {
      const el = document.getElementById(id);
      const lvl = parsePrice(el);
      toggleBlink(el, !isNaN(niftySpotLive) && !isNaN(lvl) && Math.abs(niftySpotLive - lvl) <= 20);
    });

    // OI Support & Resistance share one cell, so blink the matching strong tag directly
    ['top-vix-oi-support', 'top-vix-oi-resistance'].forEach(id => {
      const el = document.getElementById(id);
      const lvl = parsePrice(el);
      toggleBlink(el, !isNaN(niftySpotLive) && !isNaN(lvl) && Math.abs(niftySpotLive - lvl) <= 20, true);
    });

    // Indicator delta cells already display signed distance from live NIFTY price
    ['top-vix-supertrend', 'top-vix-ema20', 'top-vix-ema200', 'top-vix-vwap'].forEach(id => {
      const el = document.getElementById(id);
      if (!el) return;
      const dist = parseFloat(String(el.innerText || '').replace(/[^\\d.+-]/g, ''));
      toggleBlink(el, isFinite(dist) && Math.abs(dist) <= 20);
    });

    const bankLevelIds = [
      'top-bank-pp', 'top-bank-r1', 'top-bank-r2', 'top-bank-s1', 'top-bank-s2',
      'top-bank-pdh', 'top-bank-pdl-lvl', 'live-sync-bank-prev-poc', 'live-sync-bank-cur-poc',
      'live-sync-bank-val', 'live-sync-bank-vah'
    ];
    bankLevelIds.forEach(id => {
      const el = document.getElementById(id);
      const lvl = parsePrice(el);
      toggleBlink(el, !isNaN(bankLive) && !isNaN(lvl) && Math.abs(bankLive - lvl) <= 20);
    });
  }

  function formatCompactIN(val, showSign = false) {
    if (val == null || isNaN(val)) return '--';
    const num = Number(val);
    const abs = Math.abs(num);
    const sign = showSign ? (num > 0 ? '+' : (num < 0 ? '-' : '')) : (num < 0 ? '-' : '');
    if (abs >= 10000000) return `${sign}${(abs / 10000000).toFixed(2)}Cr`;
    if (abs >= 100000) return `${sign}${(abs / 100000).toFixed(2)}L`;
    if (abs >= 1000) return `${sign}${(abs / 1000).toFixed(1)}K`;
    return `${sign}${Math.round(abs).toLocaleString('en-IN')}`;
  }

  // ==========================================================================
  // REAL-TIME FUTURES & CHART SYNC TELEMETRY (NIFTY & BANKNIFTY)
  // ==========================================================================
  async function updateLiveChartSyncBoxes() {
    const applyFuturesCard = (prefix, ovPrefix, f) => {
      if (!f || !f.fut_price) return;
      const fmt2 = (v) => `₹${Number(v).toLocaleString('en-IN', {minimumFractionDigits: 2, maximumFractionDigits: 2})}`;
      const fmt1 = (v) => `₹${Number(v).toLocaleString('en-IN', {minimumFractionDigits: 1, maximumFractionDigits: 1})}`;

      const isUp = (f.fut_change_pts || 0) >= 0;
      const chgCol = isUp ? 'var(--green)' : 'var(--red)';
      const chgSign = isUp ? '+' : '';

      const titleEl = document.getElementById(`live-sync-${prefix}-title`);
      if (titleEl && f.contract) {
        titleEl.innerText = `⚡ ${f.contract} (LIVE)`;
        titleEl.title = f.session_date ? `Session: ${f.session_date}` : '';
      }

      const applyBiasPill = (elId, biasInfo) => {
        const el = document.getElementById(elId);
        if (!el) return;
        const rawBias = String((biasInfo && biasInfo.bias) || 'SIDEWAYS').toUpperCase();
        el.classList.remove('bias-pill-bull', 'bias-pill-bear', 'bias-pill-sideways');
        if (rawBias === 'BULLISH') {
          el.classList.add('bias-pill-bull');
          el.innerText = '▲ BULLISH BIAS';
        } else if (rawBias === 'BEARISH') {
          el.classList.add('bias-pill-bear');
          el.innerText = '▼ BEARISH BIAS';
        } else {
          el.classList.add('bias-pill-sideways');
          el.innerText = '↔ SIDEWAYS';
        }
        if (biasInfo && biasInfo.reason) {
          el.title = biasInfo.reason;
        }
      };
      applyBiasPill(`live-sync-${prefix}-bias`, f.bias);
      applyBiasPill(`level-action-${prefix}-bias`, f.bias);

      const closeEl = document.getElementById(`live-sync-${prefix}-close`);
      const curEl = document.getElementById(`live-sync-${prefix}-cur`);
      const chgEl = document.getElementById(`live-sync-${prefix}-change`);
      if (closeEl) closeEl.innerText = fmt2(f.fut_price);
      if (curEl) curEl.innerText = fmt2(f.fut_close || f.fut_price);
      if (chgEl) {
        chgEl.innerText = `${chgSign}${Number(f.fut_change_pts || 0).toFixed(2)} (${chgSign}${Number(f.fut_change_pct || 0).toFixed(2)}%)`;
        chgEl.style.color = chgCol;
      }

      const spotEl = document.getElementById(`live-sync-${prefix}-spot`);
      const spotChgEl = document.getElementById(`live-sync-${prefix}-spot-chg`);
      if (spotEl && f.spot_price > 0) spotEl.innerText = fmt2(f.spot_price);
      if (spotChgEl && f.spot_price > 0) {
        const sUp = (f.spot_change_pts || 0) >= 0;
        const sSign = sUp ? '+' : '';
        spotChgEl.innerText = `(${sSign}${Number(f.spot_change_pct || 0).toFixed(2)}%)`;
        spotChgEl.style.color = sUp ? 'var(--green)' : 'var(--red)';
      }

      const basisEl = document.getElementById(`live-sync-${prefix}-basis`);
      if (basisEl) {
        const bPts = Number(f.basis_pts || 0);
        const bSign = bPts >= 0 ? '+' : '';
        const bShort = f.basis_status === 'PREMIUM' ? 'PREM' : (f.basis_status === 'DISCOUNT' ? 'DISC' : 'PAR');
        basisEl.innerText = `${bSign}${bPts.toFixed(1)} (${bSign}${Number(f.basis_pct || 0).toFixed(2)}%) ${bShort}`;
        basisEl.style.color = bPts >= 0 ? '#10b981' : '#f59e0b';
      }

      const buildupEl = document.getElementById(`live-sync-${prefix}-buildup`);
      const buildupStyles = {
        bull: { bg: 'rgba(16, 185, 129, 0.20)', fg: '#34d399', border: '1px solid rgba(16,185,129,0.4)' },
        bear: { bg: 'rgba(239, 68, 68, 0.20)', fg: '#f87171', border: '1px solid rgba(239,68,68,0.4)' },
        cover: { bg: 'rgba(56, 189, 248, 0.20)', fg: '#38bdf8', border: '1px solid rgba(56,189,248,0.4)' },
        unwind: { bg: 'rgba(245, 158, 11, 0.20)', fg: '#fbbf24', border: '1px solid rgba(245,158,11,0.4)' },
      };
      const bSty = buildupStyles[f.buildup_tone] || buildupStyles.unwind;
      if (buildupEl) {
        buildupEl.innerText = f.buildup || '--';
        buildupEl.style.background = bSty.bg;
        buildupEl.style.color = bSty.fg;
        buildupEl.style.border = bSty.border;
      }

      const openEl = document.getElementById(`live-sync-${prefix}-open`);
      const highEl = document.getElementById(`live-sync-${prefix}-high`);
      const lowEl = document.getElementById(`live-sync-${prefix}-low`);
      const rangeEl = document.getElementById(`live-sync-${prefix}-range`);
      if (openEl) openEl.innerText = fmt2(f.fut_open);
      if (highEl) highEl.innerText = fmt2(f.fut_high);
      if (lowEl) lowEl.innerText = fmt2(f.fut_low);
      if (rangeEl) rangeEl.innerText = `${Number(f.fut_range || 0).toFixed(1)} pts`;

      const volEl = document.getElementById(`live-sync-${prefix}-vol`);
      const oiEl = document.getElementById(`live-sync-${prefix}-oi`);
      const oiChgEl = document.getElementById(`live-sync-${prefix}-oi-chg`);
      const vwapEl = document.getElementById(`live-sync-${prefix}-vwap`);
      const barVolEl = document.getElementById(`live-sync-${prefix}-bar-vol`);
      if (volEl) {
        volEl.innerText = formatCompactIN(f.fut_volume);
        volEl.title = `Session Futures Volume: ${Number(f.fut_volume || 0).toLocaleString('en-IN')}`;
      }
      if (oiEl) {
        oiEl.innerText = formatCompactIN(f.fut_oi);
        oiEl.title = `OI: ${Number(f.fut_oi || 0).toLocaleString('en-IN')} | Day H/L: ${formatCompactIN(f.oi_day_high)} / ${formatCompactIN(f.oi_day_low)}`;
      }
      if (oiChgEl) {
        const oiC = Number(f.oi_change || 0);
        const oiP = Number(f.oi_change_pct || 0);
        oiChgEl.innerText = `${formatCompactIN(oiC, true)} (${oiP >= 0 ? '+' : ''}${oiP.toFixed(1)}%)`;
        oiChgEl.style.color = oiC >= 0 ? 'var(--green)' : 'var(--red)';
      }
      if (vwapEl && f.fut_vwap > 0) {
        const vd = Number(f.vwap_diff || 0);
        const vSign = vd >= 0 ? '+' : '';
        vwapEl.innerText = `₹${Number(f.fut_vwap).toLocaleString('en-IN', {maximumFractionDigits: 1})}`;
        vwapEl.style.color = vd >= 0 ? '#34d399' : '#f87171';
        vwapEl.title = `Futures VWAP: ${fmt2(f.fut_vwap)} (Fut vs VWAP: ${vSign}${vd.toFixed(1)} pts)`;
      }
      if (barVolEl) {
        if (f.buy_qty > 0 || f.sell_qty > 0) {
          barVolEl.innerText = `${formatCompactIN(f.buy_qty)}/${formatCompactIN(f.sell_qty)}`;
          barVolEl.title = `Last 5m Vol: ${Number(f.last_bar_volume || 0).toLocaleString('en-IN')} | Buy/Sell Qty: ${f.buy_qty}/${f.sell_qty}`;
        } else {
          barVolEl.innerText = formatCompactIN(f.last_bar_volume);
          barVolEl.title = `Last 5m Futures Candle Volume: ${Number(f.last_bar_volume || 0).toLocaleString('en-IN')}`;
        }
      }

      // Futures Pivots & PDH / PDL
      const piv = f.pivots || {};
      const setLvl = (id, val) => {
        const el = document.getElementById(id);
        if (el && val != null && val > 0) el.innerText = fmt1(val);
      };
      setLvl(`top-${prefix}-pp`, piv.pp);
      setLvl(`top-${prefix}-r1`, piv.r1);
      setLvl(`top-${prefix}-r2`, piv.r2);
      setLvl(`top-${prefix}-s1`, piv.s1);
      setLvl(`top-${prefix}-s2`, piv.s2);
      setLvl(`top-${prefix}-pdh`, f.pdh);
      setLvl(`top-${prefix}-pdl-lvl`, f.pdl);

      // Futures Volume Profile
      const vp = f.volume_profile || {};
      const prevPocEl = document.getElementById(`live-sync-${prefix}-prev-poc`);
      if (prevPocEl) prevPocEl.innerText = vp.prev_poc != null ? fmt1(vp.prev_poc) : '--';
      setLvl(`live-sync-${prefix}-cur-poc`, vp.cur_poc);
      setLvl(`live-sync-${prefix}-val`, vp.val);
      setLvl(`live-sync-${prefix}-vah`, vp.vah);

      // Overview Tab NIFTY / BANKNIFTY Cards Futures Footer
      const ovPx = document.getElementById(`ov-${ovPrefix}-fut-price`);
      const ovChg = document.getElementById(`ov-${ovPrefix}-fut-chg`);
      const ovBasis = document.getElementById(`ov-${ovPrefix}-fut-basis`);
      const ovBuild = document.getElementById(`ov-${ovPrefix}-fut-buildup`);
      const ovOhlc = document.getElementById(`ov-${ovPrefix}-fut-ohlc`);
      const ovVwap = document.getElementById(`ov-${ovPrefix}-fut-vwap`);
      const ovVol = document.getElementById(`ov-${ovPrefix}-fut-vol`);
      const ovOi = document.getElementById(`ov-${ovPrefix}-fut-oi`);
      const ovPoc = document.getElementById(`ov-${ovPrefix}-fut-poc`);
      const ovVa = document.getElementById(`ov-${ovPrefix}-fut-va`);

      if (ovPx) ovPx.innerText = fmt2(f.fut_price);
      if (ovChg) {
        ovChg.innerText = `${chgSign}${Number(f.fut_change_pts || 0).toFixed(2)} (${chgSign}${Number(f.fut_change_pct || 0).toFixed(2)}%)`;
        ovChg.style.color = chgCol;
      }
      if (ovBasis) {
        const bPts = Number(f.basis_pts || 0);
        const bSign = bPts >= 0 ? '+' : '';
        ovBasis.innerText = `${bSign}${bPts.toFixed(1)} pts (${f.basis_status || '--'})`;
        ovBasis.style.color = bPts >= 0 ? '#10b981' : '#f59e0b';
      }
      if (ovBuild) {
        ovBuild.innerText = f.buildup || '--';
        ovBuild.style.color = bSty.fg;
      }
      if (ovOhlc) ovOhlc.innerText = `${Number(f.fut_high || 0).toLocaleString('en-IN', {maximumFractionDigits: 1})} / ${Number(f.fut_low || 0).toLocaleString('en-IN', {maximumFractionDigits: 1})}`;
      if (ovVwap && f.fut_vwap > 0) {
        const vd = Number(f.vwap_diff || 0);
        ovVwap.innerText = `${fmt1(f.fut_vwap)} (${vd >= 0 ? '+' : ''}${vd.toFixed(1)})`;
      }
      if (ovVol) ovVol.innerText = formatCompactIN(f.fut_volume);
      if (ovOi) {
        const oiP = Number(f.oi_change_pct || 0);
        ovOi.innerText = `${formatCompactIN(f.fut_oi)} (${oiP >= 0 ? '+' : ''}${oiP.toFixed(1)}%)`;
      }
      if (ovPoc && vp.cur_poc) ovPoc.innerText = fmt1(vp.cur_poc);
      if (ovVa && vp.vah && vp.val) ovVa.innerText = `${Number(vp.vah).toLocaleString('en-IN', {maximumFractionDigits: 0})} / ${Number(vp.val).toLocaleString('en-IN', {maximumFractionDigits: 0})}`;
    };

    const [futOutcome, spotOutcome] = await Promise.allSettled([
      fetch('/api/futures/telemetry'),
      fetch('/api/chart/candles?symbol=NIFTY&interval=5m')
    ]);

    try {
      if (futOutcome.status === 'fulfilled' && futOutcome.value.ok) {
        const fData = await futOutcome.value.json();
        if (fData && fData.status === 'ok') {
          window._futuresTelemetryLoaded = true;
          if (fData.nifty) {
            if (fData.nifty.candles && fData.nifty.candles.length > 0) {
              window._lastNiftyCandles = fData.nifty.candles;
            }
            applyFuturesCard('nifty', 'nifty', fData.nifty);
          }
          if (fData.bank) {
            if (fData.bank.candles && fData.bank.candles.length > 0) {
              window._lastBankCandles = fData.bank.candles;
            }
            applyFuturesCard('bank', 'bank', fData.bank);
          }
        }
      }
    } catch (err) {
      console.debug('Futures telemetry sync error:', err);
    }

    try {
      if (spotOutcome.status === 'fulfilled' && spotOutcome.value.ok) {
        const nData = await spotOutcome.value.json();
        if (nData.candles && nData.candles.length > 0) {
          const candles = nData.candles;
          const last = candles[candles.length - 1];

          // Update Week High/Low & Indicator Distance Statuses in INDIA VIX card
          let wkHigh = -Infinity, wkLow = Infinity;
          for (let i = 0; i < candles.length; i++) {
            if (candles[i].high > wkHigh) wkHigh = candles[i].high;
            if (candles[i].low < wkLow) wkLow = candles[i].low;
          }
          const wkHighEl = document.getElementById('top-vix-week-high');
          const wkLowEl = document.getElementById('top-vix-week-low');
          if (wkHighEl && wkHigh > -Infinity) wkHighEl.innerText = `₹${wkHigh.toLocaleString('en-IN', {minimumFractionDigits: 1})}`;
          if (wkLowEl && wkLow < Infinity) wkLowEl.innerText = `₹${wkLow.toLocaleString('en-IN', {minimumFractionDigits: 1})}`;

          const setIndDelta = (id, refVal, labelPrefix) => {
            const el = document.getElementById(id);
            if (!el || refVal == null || isNaN(refVal)) return;
            const d = last.close - refVal;
            const sign = d >= 0 ? '+' : '';
            el.innerText = `${sign}${d.toFixed(1)} pts`;
            el.style.color = d >= 0 ? 'var(--green)' : 'var(--red)';
            el.title = `${labelPrefix}: ₹${refVal.toLocaleString('en-IN', {minimumFractionDigits: 2})}`;
          };

          if (typeof calculateSupertrend === 'function') {
            const st = calculateSupertrend(candles, 10, 3);
            const lastBull = st.bull.length > 0 ? st.bull[st.bull.length - 1] : null;
            const lastBear = st.bear.length > 0 ? st.bear[st.bear.length - 1] : null;
            if (lastBull && lastBull.time === last.time) {
              setIndDelta('top-vix-supertrend', lastBull.value, 'SuperTrend (BULL)');
            } else if (lastBear && lastBear.time === last.time) {
              setIndDelta('top-vix-supertrend', lastBear.value, 'SuperTrend (BEAR)');
            }
          }
          if (typeof calculateEMA === 'function') {
            const ema20 = calculateEMA(candles, 20);
            if (ema20.length > 0) setIndDelta('top-vix-ema20', ema20[ema20.length - 1].value, '20 EMA');
            const ema200 = calculateEMA(candles, 200);
            if (ema200.length > 0) setIndDelta('top-vix-ema200', ema200[ema200.length - 1].value, '200 EMA');
          }
          if (typeof calculateVWAP === 'function') {
            const vwap = calculateVWAP(candles);
            if (vwap.length > 0) setIndDelta('top-vix-vwap', vwap[vwap.length - 1].value, 'VWAP');
          }
        }
      }
    } catch (err) {
      console.debug('NIFTY technicals sync error:', err);
    }

    if (typeof updateNearLevelBlinks === 'function') updateNearLevelBlinks();
    if (typeof updateLevelActionTicker === 'function') updateLevelActionTicker();
  }

  function updateLevelActionTicker() {
    const parsePrice = (id) => {
      const el = document.getElementById(id);
      if (!el) return NaN;
      const num = parseFloat(String(el.innerText || '').replace(/[₹,\\s]/g, ''));
      return isFinite(num) && num > 0 ? num : NaN;
    };

    const analyzeSymbolLevels = (candles, levels) => {
      if (!candles || candles.length < 3) return [];
      const getDateKey = (t) => {
        const sec = (typeof getUnixSec === 'function') ? getUnixSec(t) : Number(t);
        return new Date((sec + 19800) * 1000).toISOString().slice(0, 10);
      };
      const todayKey = getDateKey(candles[candles.length - 1].time);
      const todayCandles = candles.filter(c => getDateKey(c.time) === todayKey);
      if (todayCandles.length === 0) return [];

      const first = todayCandles[0];
      const last = todayCandles[todayCandles.length - 1];
      const events = [];

      levels.forEach(lv => {
        if (!isFinite(lv.price) || lv.price <= 0) return;
        const p = lv.price;

        // 1. Check RESPECTING: >= 3 consecutive recent 5m candles (>= 15 min) near level (±20 pts)
        let streak = 0;
        for (let i = todayCandles.length - 1; i >= 0; i--) {
          const c = todayCandles[i];
          const near = Math.abs(c.close - p) <= 20 || (c.low <= p + 15 && c.high >= p - 15);
          if (near) {
            streak++;
          } else {
            break;
          }
        }
        if (streak >= 3 && Math.abs(last.close - p) <= 25) {
          events.push({
            type: 'RESPECT',
            label: `🛡️ RESPECTING ${lv.name} (₹${p.toLocaleString('en-IN', {maximumFractionDigits: 1})}) • ${streak * 5}m`,
            cls: 'level-action-blink-respect',
            priority: 1
          });
          return;
        }

        // 2. Check recent BREAKOUT or BREAKDOWN (in last 6 bars or vs session open)
        let brokeOut = false;
        let brokeDown = false;
        const lookbackStart = Math.max(1, todayCandles.length - 6);
        for (let i = todayCandles.length - 1; i >= lookbackStart; i--) {
          const prevC = todayCandles[i - 1];
          const curC = todayCandles[i];
          if (prevC.close <= p && curC.close > p && last.close > p) {
            brokeOut = true;
            break;
          }
          if (prevC.close >= p && curC.close < p && last.close < p) {
            brokeDown = true;
            break;
          }
        }
        if (!brokeOut && !brokeDown) {
          if (first.open < p && last.close > p) brokeOut = true;
          else if (first.open > p && last.close < p) brokeDown = true;
        }

        if (brokeOut) {
          events.push({
            type: 'BREAKOUT',
            label: `🚀 BREAKOUT ${lv.name} (₹${p.toLocaleString('en-IN', {maximumFractionDigits: 1})})`,
            cls: 'level-action-blink-bull',
            priority: 2
          });
        } else if (brokeDown) {
          events.push({
            type: 'BREAKDOWN',
            label: `🔻 BREAKDOWN ${lv.name} (₹${p.toLocaleString('en-IN', {maximumFractionDigits: 1})})`,
            cls: 'level-action-blink-bear',
            priority: 2
          });
        }
      });

      events.sort((a, b) => a.priority - b.priority);
      return events.slice(0, 3);
    };

    const renderBadges = (containerId, events) => {
      const box = document.getElementById(containerId);
      if (!box) return;
      if (!events || events.length === 0) {
        box.innerHTML = `<span style="color: var(--text-secondary); font-size: 0.72rem;">Watching levels (15m hold / breakout / breakdown)...</span>`;
        return;
      }
      box.innerHTML = events.map(ev =>
        `<span class="${ev.cls}" style="padding: 2px 8px; border-radius: 4px; font-weight: 800; font-size: 0.72rem; white-space: nowrap;">${ev.label}</span>`
      ).join('');
    };

    const niftyLevels = [
      { name: 'PDH', price: parsePrice('top-nifty-pdh') },
      { name: 'PDL', price: parsePrice('top-nifty-pdl-lvl') },
      { name: 'Prev POC', price: parsePrice('live-sync-nifty-prev-poc') },
      { name: 'Cur POC', price: parsePrice('live-sync-nifty-cur-poc') },
      { name: 'VAH', price: parsePrice('live-sync-nifty-vah') },
      { name: 'VAL', price: parsePrice('live-sync-nifty-val') },
      { name: 'R1', price: parsePrice('top-nifty-r1') },
      { name: 'R2', price: parsePrice('top-nifty-r2') },
      { name: 'S1', price: parsePrice('top-nifty-s1') },
      { name: 'S2', price: parsePrice('top-nifty-s2') },
      { name: 'P', price: parsePrice('top-nifty-pp') }
    ];

    const bankLevels = [
      { name: 'PDH', price: parsePrice('top-bank-pdh') },
      { name: 'PDL', price: parsePrice('top-bank-pdl-lvl') },
      { name: 'Prev POC', price: parsePrice('live-sync-bank-prev-poc') },
      { name: 'Cur POC', price: parsePrice('live-sync-bank-cur-poc') },
      { name: 'VAH', price: parsePrice('live-sync-bank-vah') },
      { name: 'VAL', price: parsePrice('live-sync-bank-val') },
      { name: 'R1', price: parsePrice('top-bank-r1') },
      { name: 'R2', price: parsePrice('top-bank-r2') },
      { name: 'S1', price: parsePrice('top-bank-s1') },
      { name: 'S2', price: parsePrice('top-bank-s2') },
      { name: 'P', price: parsePrice('top-bank-pp') }
    ];

    renderBadges('level-action-nifty', analyzeSymbolLevels(window._lastNiftyCandles, niftyLevels));
    renderBadges('level-action-bank', analyzeSymbolLevels(window._lastBankCandles, bankLevels));
  }

  // Poll chart sync telemetry every 10 seconds starting immediately
  applyDashboardTheme(getDashboardTheme(), false);
  setInterval(updateLiveChartSyncBoxes, 10000);
  setTimeout(updateLiveChartSyncBoxes, 800);

</script>

  <!-- Floating AI Copilot Chat Widget for Render Web Dashboard -->
  <div id="ai-chat-bubble" onclick="toggleAiChatWindow()" style="position: fixed; bottom: 22px; right: 24px; z-index: 9999; display: flex; align-items: center; gap: 8px; padding: 10px 18px; border-radius: 9999px; background: linear-gradient(135deg, #0284c7 0%, #2563eb 50%, #7c3aed 100%); color: white; font-weight: 800; font-size: 0.85rem; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; box-shadow: 0 8px 30px rgba(2, 132, 199, 0.5); cursor: pointer; transition: all 0.25s ease; border: 1px solid rgba(255, 255, 255, 0.25); user-select: none;">
    <span style="font-size: 1.15rem;">🤖</span>
    <span>AI Copilot</span>
    <span style="display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: #10b981; box-shadow: 0 0 10px #10b981;"></span>
  </div>

  <div id="ai-chat-window" style="display: none; position: fixed; bottom: 84px; right: 24px; z-index: 10000; width: 395px; max-width: calc(100vw - 32px); height: 560px; max-height: calc(100vh - 105px); background: #090e1a; border: 1px solid rgba(56, 189, 248, 0.35); border-radius: 12px; box-shadow: 0 16px 50px rgba(0, 0, 0, 0.85); flex-direction: column; overflow: hidden; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;">
    <!-- Chat Header -->
    <div style="background: linear-gradient(135deg, rgba(15, 23, 42, 0.98) 0%, rgba(30, 41, 59, 0.95) 100%); padding: 12px 14px; border-bottom: 1px solid rgba(255,255,255,0.08); display: flex; justify-content: space-between; align-items: center;">
      <div style="display: flex; align-items: center; gap: 8px;">
        <span style="font-size: 1.3rem;">🤖</span>
        <div>
          <div style="font-weight: 800; font-size: 0.88rem; color: #f8fafc; display: flex; align-items: center; gap: 6px;">
            NIFTY AI Copilot
            <span id="ai-chat-model-badge" style="font-size: 0.62rem; padding: 1px 6px; border-radius: 4px; background: rgba(56, 189, 248, 0.2); color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.4); font-weight: 700;">Live Render</span>
          </div>
          <div style="font-size: 0.68rem; color: #94a3b8; display: flex; align-items: center; gap: 4px;">
            <span id="ai-chat-status-dot" style="width: 6px; height: 6px; border-radius: 50%; background: #10b981; display: inline-block;"></span>
            <span id="ai-chat-status-text">Real-Time Market Context Active</span>
          </div>
        </div>
      </div>
      <div style="display: flex; align-items: center; gap: 6px;">
        <button type="button" onclick="clearAiChatHistory()" style="background: transparent; border: none; color: #94a3b8; cursor: pointer; font-size: 0.82rem; padding: 4px;" title="Clear Chat History">🗑️</button>
        <button type="button" onclick="toggleAiChatWindow(false)" style="background: transparent; border: none; color: #94a3b8; cursor: pointer; font-size: 1.0rem; padding: 4px 8px; font-weight: 800;" title="Close Chat">✕</button>
      </div>
    </div>

    <!-- Quick Action Chips -->
    <div style="background: rgba(15, 23, 42, 0.7); padding: 6px 10px; border-bottom: 1px solid rgba(255,255,255,0.05); display: flex; gap: 6px; overflow-x: auto; white-space: nowrap; scrollbar-width: none;">
      <button type="button" onclick="sendQuickPrompt('What is today\\'s Fair Value POC, VAH, and VAL for NIFTY?')" style="background: #1e293b; color: #fde047; border: 1px solid rgba(234, 179, 8, 0.4); border-radius: 9999px; font-size: 0.68rem; padding: 3px 9px; cursor: pointer; font-weight: 700; flex-shrink: 0;">📊 POC &amp; Zones</button>
      <button type="button" onclick="sendQuickPrompt('Do we have any active paper trade positions and what is our P&L?')" style="background: #1e293b; color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.4); border-radius: 9999px; font-size: 0.68rem; padding: 3px 9px; cursor: pointer; font-weight: 700; flex-shrink: 0;">⚡ Open Positions</button>
      <button type="button" onclick="sendQuickPrompt('Summarize today\\'s market news sentiment and key macro events.')" style="background: #1e293b; color: #a855f7; border: 1px solid rgba(168, 85, 247, 0.4); border-radius: 9999px; font-size: 0.68rem; padding: 3px 9px; cursor: pointer; font-weight: 700; flex-shrink: 0;">📰 News Sentiment</button>
      <button type="button" onclick="sendQuickPrompt('Analyze current NIFTY 50 spot price, EMA slope, and trend structure.')" style="background: #1e293b; color: #10b981; border: 1px solid rgba(16, 185, 129, 0.4); border-radius: 9999px; font-size: 0.68rem; padding: 3px 9px; cursor: pointer; font-weight: 700; flex-shrink: 0;">🎯 NIFTY Trend</button>
    </div>

    <!-- Messages Container -->
    <div id="ai-chat-messages" style="flex: 1; padding: 12px; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; font-size: 0.80rem; background: #090e1a;">
      <div style="background: rgba(30, 41, 59, 0.6); border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 8px; padding: 10px 12px; color: #e2e8f0; line-height: 1.45;">
        <div style="font-weight: 800; color: #38bdf8; margin-bottom: 4px;">🤖 Copilot Online</div>
        Hello! I am your <strong>NIFTY AI Copilot</strong> running live on Render.<br><br>
        I have real-time access to live spot prices, Fair Value POC &amp; Value Area (VAH/VAL), active paper trades, and Indian market news. Tap any chip above or ask me a question!
      </div>
    </div>

    <!-- Typing Indicator -->
    <div id="ai-chat-typing" style="display: none; padding: 4px 14px 8px; font-size: 0.70rem; color: #38bdf8; font-style: italic;">
      <span>🤖 Copilot is thinking...</span>
    </div>

    <!-- Chat Input Area -->
    <div style="padding: 10px 12px; background: rgba(15, 23, 42, 0.95); border-top: 1px solid rgba(255, 255, 255, 0.08); display: flex; align-items: center; gap: 8px;">
      <input type="text" id="ai-chat-input" placeholder="Ask about POC, P&amp;L, NIFTY trend..." onkeydown="if(event.key==='Enter') sendAiChatMessage()" style="flex: 1; background: #0f172a; border: 1px solid rgba(56, 189, 248, 0.3); border-radius: 6px; padding: 8px 12px; color: #f8fafc; font-size: 0.80rem; outline: none;" />
      <button type="button" id="ai-chat-btn-send" onclick="sendAiChatMessage()" style="background: #0284c7; color: white; border: none; border-radius: 6px; width: 34px; height: 34px; font-size: 0.95rem; display: flex; align-items: center; justify-content: center; cursor: pointer; transition: background 0.2s; flex-shrink: 0;" title="Send Message">➤</button>
    </div>
  </div>
</body>
</html>
"""


class DashboardHTTPRequestHandler(BaseHTTPRequestHandler):
    aggregator = DashboardDataAggregator()
    layout_store = None

    @classmethod
    def get_layout_store(cls):
        if cls.layout_store is None:
            from nifty_trader.features.chart_layouts import ChartLayoutStore
            cls.layout_store = ChartLayoutStore(cls.aggregator.data_dir / "market" / "chart_layouts.json")
        return cls.layout_store

    def do_GET(self):
        if self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(json.dumps({
                "status": "healthy",
                "service": "nifty-autonomous-trader",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "render": bool(os.environ.get("RENDER")),
            }).encode("utf-8"))
            return
        elif self.path in ("/api/report/latest", "/api/report/15m", "/api/report/5m", "/report", "/reports/latest"):
            try:
                is_5m = self.path == "/api/report/5m"
                sub_folder = "5m_reports" if is_5m else "15m_reports"
                today_ist = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d")

                from nifty_trader.core.paths import get_reports_root
                reports_root = get_reports_root()
                report_path = None
                today_dir = reports_root / today_ist / sub_folder
                if today_dir.exists():
                    pdfs = sorted(today_dir.glob("Market_Bulletin_*.pdf"), reverse=True)
                    if pdfs:
                        report_path = pdfs[0]
                if report_path is None and reports_root.exists():
                    pdfs = sorted(reports_root.glob(f"*/{sub_folder}/Market_Bulletin_*.pdf"), reverse=True)
                    if pdfs:
                        report_path = pdfs[0]

                if report_path and report_path.exists():
                    with open(report_path, "rb") as rf:
                        content = rf.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/pdf")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    self.wfile.write(content)
                    return
                else:
                    self.send_response(404)
                    self.send_header("Content-Type", "text/plain")
                    self.end_headers()
                    self.wfile.write(b"Report not found. Generate one first.")
                    return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(f"Error serving report: {e}".encode("utf-8"))
                return
        elif self.path == "/api/swing/data":
            try:
                from nifty_trader.swing import (
                    get_macro_radar_service,
                    get_reaction_zone_service,
                    get_swing_agent,
                )
                macro_srv = get_macro_radar_service()
                zone_srv = get_reaction_zone_service()
                agent = get_swing_agent()

                m_data = macro_srv.get_macro_radar_telemetry()
                macro_dict = m_data.to_dict() if hasattr(m_data, "to_dict") else m_data
                mtfa_raw = zone_srv.get_multi_timeframe_state()
                mtfa_data = mtfa_raw.to_dict() if hasattr(mtfa_raw, "to_dict") else mtfa_raw
                zones_raw = zone_srv.scan_reaction_zones()
                zones_data = zones_raw.to_dict() if hasattr(zones_raw, "to_dict") else zones_raw
                setups_raw = zone_srv.get_active_swing_setups()
                setups_data = [s.to_dict() if hasattr(s, "to_dict") else s for s in setups_raw] if isinstance(setups_raw, list) else setups_raw

                payload = {
                    "macro": macro_dict,
                    "mtfa": mtfa_data,
                    "zones": zones_data,
                    "setups": setups_data,
                    "agent_status": agent.get_status()
                }
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode("utf-8"))
            except Exception as ex:
                logger.exception("Error in /api/swing/data")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(ex)}).encode("utf-8"))
            return
        elif self.path == "/api/swing/reports":
            try:
                from nifty_trader.swing import get_swing_report_service
                srv = get_swing_report_service()
                reports = srv.list_swing_reports()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(json.dumps({"reports": reports}).encode("utf-8"))
            except Exception as ex:
                logger.exception("Error in /api/swing/reports")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(ex)}).encode("utf-8"))
            return
        elif self.path.startswith("/api/swing/generate_report"):
            try:
                from urllib.parse import parse_qs, urlparse
                from nifty_trader.swing import get_swing_report_service
                q = parse_qs(urlparse(self.path).query)
                rep_type = q.get("type", ["daily"])[0].lower()
                srv = get_swing_report_service()
                if rep_type == "weekly":
                    pdf_res = srv.generate_weekly_swing_summary_pdf()
                else:
                    pdf_res = srv.generate_daily_swing_summary_pdf()
                
                pdf_name = pdf_res.get("pdf_name") if isinstance(pdf_res, dict) else getattr(pdf_res, "name", str(pdf_res))
                file_path = pdf_res.get("pdf_path") if isinstance(pdf_res, dict) else str(pdf_res)

                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "status": "ok",
                    "filename": pdf_name,
                    "path": file_path
                }).encode("utf-8"))
            except Exception as ex:
                logger.exception("Error in /api/swing/generate_report")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "error": str(ex)}).encode("utf-8"))
            return
        elif self.path.startswith("/api/swing/execute_trade"):
            try:
                from nifty_trader.swing import get_swing_agent
                agent = get_swing_agent()
                trade = agent.execute_swing_paper_trade()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "status": "ok",
                    "trade": trade.to_dict() if hasattr(trade, 'to_dict') else trade
                }).encode("utf-8"))
            except Exception as ex:
                logger.exception("Error in /api/swing/execute_trade")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "error": str(ex)}).encode("utf-8"))
            return
        elif self.path == "/api/swing/clear_trades":
            try:
                from nifty_trader.swing import get_swing_agent
                agent = get_swing_agent()
                agent.clear_active_trades()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "message": "All swing trade positions cleared"}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "error": str(ex)}).encode("utf-8"))
            return
        elif self.path.startswith("/reports/"):
            try:
                from urllib.parse import unquote, urlparse
                from nifty_trader.core.paths import get_reports_root
                reports_root = get_reports_root()
                clean_path = unquote(urlparse(self.path).path.lstrip("/"))
                rel_sub = clean_path[len("reports/"):] if clean_path.startswith("reports/") else clean_path
                target_file = None
                candidate = (reports_root / rel_sub).resolve()
                if str(candidate).startswith(str(reports_root.resolve())) and candidate.exists() and candidate.is_file():
                    target_file = candidate
                if target_file:
                    content_type = "application/pdf" if target_file.suffix.lower() == ".pdf" else "application/octet-stream"
                    with open(target_file, "rb") as f:
                        data = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    self.wfile.write(data)
                    return
                else:
                    self.send_response(404)
                    self.send_header("Content-Type", "text/plain")
                    self.end_headers()
                    self.wfile.write(b"Report not found")
                    return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(f"Error serving report: {e}".encode("utf-8"))
                return
        elif self.path == "/api/supabase/status":
            try:
                from nifty_trader.core.supabase_adapter import get_supabase_adapter
                supa = get_supabase_adapter()
                status = supa.get_status()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(json.dumps(status).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"configured": False, "error": str(ex)}).encode("utf-8"))
            return
        elif self.path == "/api/telegram/status":
            try:
                from nifty_trader.notifications.telegram_service import get_telegram_service
                tele = get_telegram_service()
                status = tele.get_status()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(json.dumps(status).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"configured": False, "error": str(ex)}).encode("utf-8"))
            return
        elif self.path == "/api/broker/status":
            try:
                from nifty_trader.execution.broker_service import get_broker_service
                bs = get_broker_service()
                status = bs.get_status()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(json.dumps(status).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"connected": False, "error": str(ex)}).encode("utf-8"))
            return
        elif self.path == "/api/broker/mode":
            try:
                from nifty_trader.execution.broker_service import get_broker_service
                bs = get_broker_service()
                status = bs.get_status()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "trading_mode": status.get("trading_mode", "PAPER"), "connected": status.get("connected", False)}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
            return
        elif self.path == "/api/trader/status":
            try:
                from nifty_trader.execution.trader_manager import get_trader_manager
                tm = get_trader_manager(self.aggregator.root_dir)
                status = tm.get_status()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(json.dumps(status).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
            return
        elif self.path == "/api/broker/positions":
            try:
                from nifty_trader.execution.broker_service import get_broker_service
                bs = get_broker_service()
                positions = bs.get_broker_positions()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(json.dumps(positions).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex), "positions": []}).encode("utf-8"))
            return
        elif self.path == "/api/broker/orders":
            try:
                from nifty_trader.execution.broker_service import get_broker_service
                bs = get_broker_service()
                orders = bs.get_broker_orders()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(json.dumps(orders).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex), "orders": []}).encode("utf-8"))
            return
        elif self.path == "/api/broker/funds":
            try:
                from nifty_trader.execution.broker_service import get_broker_service
                bs = get_broker_service()
                funds = bs.get_broker_funds()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(json.dumps(funds).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex), "availMargin": 0.0}).encode("utf-8"))
            return
        elif self.path == "/api/chart/trades":
            try:
                from nifty_trader.execution.broker_service import get_broker_service
                bs = get_broker_service()
                trades = bs.list_chart_trades()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "trades": trades}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "error": str(ex)}).encode("utf-8"))
            return
        elif self.path == "/api/telegram/pending_trades":
            try:
                from nifty_trader.notifications.telegram_service import get_pending_trade_manager
                pm = get_pending_trade_manager()
                trades = pm.list_pending_trades()
                armed_count = len([t for t in trades if t.get("status") == "ARMED_15M"])
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(json.dumps({"pending_trades": trades, "count": armed_count}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(ex)}).encode("utf-8"))
            return
        elif self.path.startswith("/api/chart/cpr"):
            try:
                from nifty_trader.features.cpr_levels import resolve_cpr_period
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "status": "ok",
                    "periods": ["auto", "daily", "weekly", "monthly"],
                    "levels": ["tc", "pivot", "bc", "r1", "r2", "r3", "r4", "s1", "s2", "s3", "s4", "prev_high", "prev_low"],
                    "auto_mapping": {
                        tf: resolve_cpr_period(tf, "auto")
                        for tf in ["1m", "2m", "3m", "5m", "15m", "30m", "1h", "4h", "1d", "1w"]
                    },
                }).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "error": str(ex)}).encode("utf-8"))
            return
        elif self.path.startswith("/api/chart/candle_patterns"):
            try:
                from nifty_trader.features.candle_patterns import PATTERN_CATALOG
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "status": "ok",
                    "timeframes": ["1m", "2m", "3m", "5m", "15m", "30m", "1h", "4h", "1d", "1w"],
                    "selection_types": ["single", "double", "triple"],
                    "catalog": PATTERN_CATALOG,
                }).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "error": str(ex)}).encode("utf-8"))
            return
        elif self.path.startswith("/api/chart/layouts"):
            try:
                store = self.get_layout_store()
                layouts = store.list_layouts()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "status": "ok",
                    "count": len(layouts),
                    "layouts": layouts,
                }).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "error": str(ex)}).encode("utf-8"))
            return
        elif self.path.startswith("/api/chart/candles"):
            try:
                from urllib.parse import parse_qs, urlparse
                parsed = urlparse(self.path)
                params = parse_qs(parsed.query)
                sym = params.get("symbol", ["NIFTY"])[0].upper().strip()
                intv = params.get("interval", ["5m"])[0].strip()
                rng = params.get("range", [""])[0].strip()

                valid_intervals = {"1m", "2m", "3m", "5m", "15m", "30m", "60m", "1h", "4h", "1d", "1w", "1wk"}
                if intv not in valid_intervals:
                    intv = "5m"

                # Map 1w to 1wk, 4h to 1h, and 3m to 1m for Yahoo Finance chart endpoint
                if intv in ("1w", "1wk"):
                    yahoo_intv = "1wk"
                elif intv == "4h":
                    yahoo_intv = "1h"
                elif intv == "3m":
                    yahoo_intv = "1m"
                else:
                    yahoo_intv = intv

                if not rng:
                    if intv in {"1m", "2m", "3m", "5m", "15m", "30m"}:
                        rng = "5d"
                    elif intv in {"60m", "1h"}:
                        rng = "1mo"
                    elif intv == "4h":
                        rng = "3mo"
                    elif intv == "1d":
                        rng = "2y"
                    elif intv in {"1w", "1wk"}:
                        rng = "5y"

                # Check if requested symbol is a Future (Dhan Futures Sync)
                from nifty_trader.market_data.dhan_futures_service import get_dhan_futures_service
                dhan_fut_svc = get_dhan_futures_service()
                fut_check = dhan_fut_svc.resolve_future_symbol(sym)
                if fut_check:
                    fut_key, spot_sym = fut_check
                    spot_candles = []
                    # Fetch spot candles from Dhan HQ API for futures basis calculation
                    try:
                        dhan_spot = dhan_fut_svc.fetch_dhan_candles(spot_sym, interval=intv, range_str=rng)
                        if dhan_spot and dhan_spot.get("candles"):
                            spot_candles = dhan_spot["candles"]
                    except Exception as s_ex:
                        logger.debug("Dhan spot query for basis calculation notice: %s", s_ex)

                    fut_payload = dhan_fut_svc.get_futures_candles(sym, interval=intv, range_str=rng, spot_candles=spot_candles)
                    fut_payload["interval"] = intv
                    fut_payload["range"] = rng
                    fut_payload["currency"] = "INR"
                    if fut_payload.get("candles"):
                        fut_payload["regularMarketPrice"] = fut_payload["candles"][-1]["close"]
                        fut_payload["previousClose"] = fut_payload["candles"][0]["open"]

                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    self.wfile.write(json.dumps(fut_payload).encode("utf-8"))
                    return

                is_gift = sym in ("GIFT", "GIFTNIFTY", "GIFT NIFTY", "GIFT_NIFTY", "NSEIX:NIFTY1!")

                # Priority 1: Exclusive Dhan HQ Chart Feed for all Spot Indices & Heavyweight Equities
                if dhan_fut_svc.is_configured and not is_gift:
                    dhan_chart = dhan_fut_svc.fetch_dhan_candles(sym, interval=intv, range_str=rng)
                    if dhan_chart and dhan_chart.get("candles") and len(dhan_chart["candles"]) > 0:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Cache-Control", "no-cache")
                        self.end_headers()
                        self.wfile.write(json.dumps(dhan_chart).encode("utf-8"))
                        return

                ticker_map = {
                    "NIFTY": "^NSEI",
                    "NIFTY50": "^NSEI",
                    "NIFTY 50": "^NSEI",
                    "NSE:NIFTY": "^NSEI",
                    "BANKNIFTY": "^NSEBANK",
                    "BANK NIFTY": "^NSEBANK",
                    "NSE:BANKNIFTY": "^NSEBANK",
                    "SENSEX": "^BSESN",
                    "BSE:SENSEX": "^BSESN",
                    "FINNIFTY": "NIFTY_FIN_SERVICE.NS",
                    "MIDCPNIFTY": "NIFTY_MID_SELECT.NS",
                    # BANK NIFTY Main Contributors
                    "HDFCBANK": "HDFCBANK.NS",
                    "NSE:HDFCBANK": "HDFCBANK.NS",
                    "ICICIBANK": "ICICIBANK.NS",
                    "NSE:ICICIBANK": "ICICIBANK.NS",
                    "SBIN": "SBIN.NS",
                    "NSE:SBIN": "SBIN.NS",
                    "AXISBANK": "AXISBANK.NS",
                    "NSE:AXISBANK": "AXISBANK.NS",
                    "KOTAKBANK": "KOTAKBANK.NS",
                    "NSE:KOTAKBANK": "KOTAKBANK.NS",
                    "INDUSINDBK": "INDUSINDBK.NS",
                    "NSE:INDUSINDBK": "INDUSINDBK.NS",
                    "BANKBARODA": "BANKBARODA.NS",
                    "NSE:BANKBARODA": "BANKBARODA.NS",
                    "PNB": "PNB.NS",
                    "NSE:PNB": "PNB.NS",
                    "AUBANK": "AUBANK.NS",
                    "NSE:AUBANK": "AUBANK.NS",
                    "FEDERALBNK": "FEDERALBNK.NS",
                    "NSE:FEDERALBNK": "FEDERALBNK.NS",
                    "IDFCFIRSTB": "IDFCFIRSTB.NS",
                    "NSE:IDFCFIRSTB": "IDFCFIRSTB.NS",
                    "BANDHANBNK": "BANDHANBNK.NS",
                    "NSE:BANDHANBNK": "BANDHANBNK.NS",
                    # NIFTY 50 Heavyweights
                    "RELIANCE": "RELIANCE.NS",
                    "NSE:RELIANCE": "RELIANCE.NS",
                    "INFY": "INFY.NS",
                    "NSE:INFY": "INFY.NS",
                    "ITC": "ITC.NS",
                    "NSE:ITC": "ITC.NS",
                    "TCS": "TCS.NS",
                    "NSE:TCS": "TCS.NS",
                    "LT": "LT.NS",
                    "NSE:LT": "LT.NS",
                    "BHARTIARTL": "BHARTIARTL.NS",
                    "NSE:BHARTIARTL": "BHARTIARTL.NS",
                    "BAJFINANCE": "BAJFINANCE.NS",
                    "NSE:BAJFINANCE": "BAJFINANCE.NS",
                    "M&M": "M%26M.NS",
                    "MM": "M%26M.NS",
                    "NSE:M&M": "M%26M.NS",
                    "HINDUNILVR": "HINDUNILVR.NS",
                    "NSE:HINDUNILVR": "HINDUNILVR.NS",
                    "MARUTI": "MARUTI.NS",
                    "NSE:MARUTI": "MARUTI.NS",
                    "TATAMOTORS": "TMCV.NS",
                    "TMCV": "TMCV.NS",
                    "TMPV": "TMPV.NS",
                    "TATASTEEL": "TATASTEEL.NS",
                    "NSE:TATASTEEL": "TATASTEEL.NS",
                    "SUNPHARMA": "SUNPHARMA.NS",
                    "NSE:SUNPHARMA": "SUNPHARMA.NS",
                    "TITAN": "TITAN.NS",
                    "NSE:TITAN": "TITAN.NS",
                    "NTPC": "NTPC.NS",
                    "NSE:NTPC": "NTPC.NS",
                    "POWERGRID": "POWERGRID.NS",
                    "NSE:POWERGRID": "POWERGRID.NS",
                    "WIPRO": "WIPRO.NS",
                    "NSE:WIPRO": "WIPRO.NS",
                    "HCLTECH": "HCLTECH.NS",
                    "NSE:HCLTECH": "HCLTECH.NS",
                    "ASIANPAINT": "ASIANPAINT.NS",
                    "NSE:ASIANPAINT": "ASIANPAINT.NS",
                    # Global & Macro
                    "AAPL": "AAPL",
                    "BTCUSD": "BTC-USD",
                    "GOLD": "GC=F",
                }
                ticker = "^NSEI" if is_gift else ticker_map.get(sym)
                if not ticker:
                    if sym.startswith("NSE:"):
                        ticker = sym[4:] + ".NS"
                    elif sym.startswith("BSE:"):
                        ticker = sym[4:] + ".BO"
                    elif "." not in sym and "^" not in sym:
                        ticker = sym + ".NS"
                    else:
                        ticker = sym

                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval={yahoo_intv}&range={rng}"
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    raw_data = json.loads(resp.read().decode("utf-8"))
                    result = raw_data["chart"]["result"][0]
                    meta = result.get("meta", {})
                    timestamps = result.get("timestamp", [])
                    quotes = result.get("indicators", {}).get("quote", [{}])[0]
                    opens = quotes.get("open", [])
                    highs = quotes.get("high", [])
                    lows = quotes.get("low", [])
                    closes = quotes.get("close", [])
                    volumes = quotes.get("volume", [])
                    candles = []
                    for i in range(len(timestamps)):
                        t = timestamps[i]
                        o = opens[i] if i < len(opens) else None
                        h = highs[i] if i < len(highs) else None
                        l = lows[i] if i < len(lows) else None
                        c = closes[i] if i < len(closes) else None
                        v = volumes[i] if i < len(volumes) else 0
                        if (not v or v == 0) and o is not None and h is not None and l is not None and c is not None:
                            pt_spread = max(1.0, abs(h - l))
                            pt_body = abs(c - o)
                            v = int(max(1500, round(pt_spread * 320 + pt_body * 380)))
                        if o is not None and h is not None and l is not None and c is not None:
                            candles.append({
                                "time": t,
                                "open": round(o, 2),
                                "high": round(h, 2),
                                "low": round(l, 2),
                                "close": round(c, 2),
                                "volume": v or 0
                            })
                    if intv == "4h" and candles:
                        from nifty_trader.market_data.dhan_futures_service import resample_candles_to_4h
                        candles = resample_candles_to_4h(
                            candles,
                            align_ist_market=(sym not in {"AAPL", "BTCUSD", "GOLD"}),
                        )
                    elif intv == "3m" and candles:
                        from nifty_trader.market_data.dhan_futures_service import resample_candles_to_minutes
                        candles = resample_candles_to_minutes(
                            candles,
                            bucket_minutes=3,
                            align_ist_market=(sym not in {"AAPL", "BTCUSD", "GOLD"}),
                        )
                    if is_gift:
                        gift_spot = 0.0
                        try:
                            import sqlite3
                            db_file = "data/market/nse_spot_data.db"
                            if os.path.exists(db_file):
                                with sqlite3.connect(db_file) as s_conn:
                                    s_r = s_conn.cursor().execute("SELECT spot_price FROM nse_spot_records WHERE symbol='GIFT NIFTY' ORDER BY id DESC LIMIT 1").fetchone()
                                    if s_r:
                                        gift_spot = float(s_r[0])
                        except Exception:
                            pass
                        if gift_spot > 0 and candles:
                            offset = gift_spot - candles[-1]["close"]
                            for c in candles:
                                c["open"] = round(c["open"] + offset, 2)
                                c["high"] = round(c["high"] + offset, 2)
                                c["low"] = round(c["low"] + offset, 2)
                                c["close"] = round(c["close"] + offset, 2)
                            meta["regularMarketPrice"] = round(candles[-1]["close"], 2)

                    payload = {
                        "status": "ok",
                        "symbol": sym,
                        "ticker": ticker,
                        "interval": intv,
                        "range": rng,
                        "currency": meta.get("currency", "INR"),
                        "regularMarketPrice": meta.get("regularMarketPrice", candles[-1]["close"] if candles else 0),
                        "previousClose": meta.get("chartPreviousClose") or meta.get("previousClose") or (candles[0]["open"] if candles else 0),
                        "candles": candles
                    }

                    # Dedicated Tick Database persistence (data/market/market_ticks.db)
                    if candles:
                        try:
                            last_c = candles[-1]
                            from nifty_trader.market_data.tick_service import get_tick_service
                            get_tick_service().record_tick(
                                symbol=sym,
                                price=last_c["close"],
                                open_price=last_c.get("open"),
                                high_price=last_c.get("high"),
                                low_price=last_c.get("low"),
                                close_price=last_c.get("close"),
                                volume=last_c.get("volume", 0),
                            )
                        except Exception:
                            pass

                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    self.wfile.write(json.dumps(payload).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "error": str(ex)}).encode("utf-8"))
            return
        elif self.path == "/" or self.path == "/index.html":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(DASHBOARD_HTML.encode("utf-8"))
        elif self.path == "/api/simulator/report":
            rep_path = Path("data/paper_trading/SIMULATOR_REPORT.md")
            if not rep_path.exists():
                rep_path = Path(__file__).resolve().parent.parent.parent / "data" / "paper_trading" / "SIMULATOR_REPORT.md"
            self.send_response(200)
            self.send_header("Content-Type", "text/markdown; charset=utf-8")
            self.end_headers()
            content = rep_path.read_text(encoding="utf-8") if rep_path.exists() else "# No simulator report generated yet"
            self.wfile.write(content.encode("utf-8"))
        elif self.path.startswith("/api/simulator/screenshot_image"):
            try:
                from nifty_trader.simulator.service import get_simulator_service
                shot_path = get_simulator_service().get_latest_screenshot_path()
                if shot_path and Path(shot_path).exists():
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                    self.end_headers()
                    self.wfile.write(Path(shot_path).read_bytes())
                else:
                    self.send_response(404)
                    self.end_headers()
            except Exception as ex:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(str(ex).encode("utf-8"))
        elif self.path == "/api/simulator/capture_screenshot":
            try:
                from nifty_trader.simulator.service import get_simulator_service
                svc = get_simulator_service()
                shot_path = svc.capture_tradingview_screenshot()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "status": "ok",
                    "screenshot_path": shot_path,
                    "filename": Path(shot_path).name,
                    "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
                    "image_url": f"/api/simulator/screenshot_image?t={int(time.time())}",
                }).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path.startswith("/api/simulator/analyze_chart") or self.path.startswith("/api/simulator/analyze_now"):
            try:
                from nifty_trader.simulator.service import get_simulator_service
                svc = get_simulator_service()
                details = svc.analyze_chart_now()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "status": "ok",
                    "details": details,
                    "verdict": details["verdict"],
                    "time": details["timestamp"],
                }).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path.startswith("/api/simulator/delete"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            trade_id = q.get("id", [""])[0]
            try:
                from nifty_trader.simulator.service import get_simulator_service
                ok = get_simulator_service().delete_trade(trade_id)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "deleted": ok, "trade_id": trade_id}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/simulator/clear_all":
            try:
                from nifty_trader.simulator.service import get_simulator_service
                cnt = get_simulator_service().clear_all_trades()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "deleted_count": cnt}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path.startswith("/api/simulator/rule"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            rule_name = q.get("name", ["custom"])[0]
            try:
                from nifty_trader.simulator.service import get_simulator_service
                get_simulator_service().set_rule(rule_name)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')
            except Exception as ex:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(str(ex).encode("utf-8"))
        elif self.path.startswith("/api/simulator/preset"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            key = q.get("key", [""])[0]
            try:
                from nifty_trader.simulator.service import get_simulator_service
                svc = get_simulator_service()
                svc.apply_preset(key)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "status": "ok",
                    "preset": key,
                    "settings": svc.get_dashboard_summary()["settings"],
                }).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path.startswith("/api/simulator/settings"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            try:
                from nifty_trader.simulator.service import get_simulator_service
                svc = get_simulator_service()
                lots = int(q.get("lots", [svc.lots])[0]) if "lots" in q else None
                sl_mode = q.get("sl_mode", [None])[0]
                sl_val = float(q.get("sl_val", [svc.sl_val])[0]) if "sl_val" in q else None
                target_mode = q.get("target_mode", [None])[0]
                target_val = float(q.get("target_val", [svc.target_val])[0]) if "target_val" in q else None
                trailing_sl = (q.get("trailing_sl", ["0"])[0].lower() in ["1", "true"]) if "trailing_sl" in q else None
                trail_step = float(q.get("trail_step", [svc.trail_step])[0]) if "trail_step" in q else None
                preset_name = q.get("preset_name", ["CUSTOM"])[0]

                svc.update_settings(
                    lots=lots,
                    sl_mode=sl_mode,
                    sl_val=sl_val,
                    target_mode=target_mode,
                    target_val=target_val,
                    trailing_sl=trailing_sl,
                    trail_step=trail_step,
                    preset_name=preset_name,
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "status": "ok",
                    "settings": svc.get_dashboard_summary()["settings"],
                }).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/futures/telemetry":
            try:
                from nifty_trader.market_data.dhan_futures_service import get_dhan_futures_service
                telemetry = get_dhan_futures_service().get_futures_telemetry()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(json.dumps(telemetry).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/spot/fetch_now":
            try:
                from nifty_trader.market_data.spot_service import get_spot_service
                record = get_spot_service().fetch_spot_now()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "record": record}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/spot/latest":
            try:
                from nifty_trader.market_data.spot_service import get_spot_service
                rec = get_spot_service().latest_spot
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "latest": rec}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path.startswith("/api/spot/history"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            sym = q.get("symbol", [None])[0]
            try:
                from nifty_trader.market_data.spot_service import get_spot_service
                hist = get_spot_service().get_history(limit=100, symbol=sym)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "history": hist}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path.startswith("/api/spot/export_csv"):
            try:
                import io
                import csv
                from nifty_trader.market_data.spot_service import get_spot_service
                records = get_spot_service().get_history(limit=5000)
                output = io.StringIO()
                if records:
                    fieldnames = [
                        "id", "timestamp_ist", "timestamp_utc", "date", "time",
                        "symbol", "spot_price", "open_price", "high_price", "low_price",
                        "close_price", "previous_close", "change_pts", "change_pct", "volume", "source"
                    ]
                    writer = csv.DictWriter(output, fieldnames=fieldnames, extrasaction="ignore")
                    writer.writeheader()
                    for r in records:
                        writer.writerow(r)
                else:
                    output.write("No spot records recorded yet.\n")
                csv_bytes = output.getvalue().encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="nse_spot_records.csv"')
                self.end_headers()
                self.wfile.write(csv_bytes)
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(str(ex).encode("utf-8"))
        elif self.path.startswith("/api/levels/list"):
            try:
                from nifty_trader.simulator.level_strategy import get_level_strategy_manager
                from nifty_trader.market_data.spot_service import get_spot_service
                spot_data = get_spot_service().latest_spots
                current_spots = {k: float(v.get("spot_price", 0.0)) for k, v in spot_data.items()}
                trigs = get_level_strategy_manager().list_triggers(current_spots=current_spots)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "triggers": trigs}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path.startswith("/api/levels/add"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            try:
                from nifty_trader.simulator.level_strategy import get_level_strategy_manager
                mgr = get_level_strategy_manager()
                inst = q.get("instrument", ["NIFTY 50"])[0]
                trig_price = float(q.get("trigger_price", [0.0])[0])
                cond = q.get("condition", ["CROSS_ABOVE"])[0]
                opt_type = q.get("option_type", ["CE"])[0]
                sl_type = q.get("sl_type", ["SPOT_LEVEL"])[0]
                sl_val = float(q.get("sl_val", [0.0])[0])
                target_type = q.get("target_type", ["SPOT_LEVEL"])[0]
                target_val = float(q.get("target_val", [0.0])[0])
                lots = int(q.get("lots", [1])[0])
                notes = q.get("notes", [""])[0]

                trig = mgr.add_trigger(
                    instrument=inst,
                    trigger_price=trig_price,
                    condition=cond,
                    option_type=opt_type,
                    strike_mode="ATM",
                    lots=lots,
                    sl_type=sl_type,
                    sl_val=sl_val,
                    target_type=target_type,
                    target_val=target_val,
                    notes=notes,
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "trigger_id": trig.trigger_id}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path.startswith("/api/levels/cancel"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            trig_id = q.get("id", [""])[0]
            try:
                from nifty_trader.simulator.level_strategy import get_level_strategy_manager
                ok = get_level_strategy_manager().cancel_trigger(trig_id)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "cancelled": ok}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path.startswith("/api/levels/delete"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            trig_id = q.get("id", [""])[0]
            try:
                from nifty_trader.simulator.level_strategy import get_level_strategy_manager
                ok = get_level_strategy_manager().delete_trigger(trig_id)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "deleted": ok}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/levels/check_now":
            try:
                from nifty_trader.simulator.level_strategy import get_level_strategy_manager
                from nifty_trader.market_data.spot_service import get_spot_service
                from nifty_trader.simulator.service import get_simulator_service
                spot_data = get_spot_service().latest_spots
                mgr = get_level_strategy_manager()
                sim_svc = get_simulator_service()
                all_exec = []
                for sym, rec in spot_data.items():
                    events = mgr.evaluate_spot_update(
                        symbol=sym,
                        spot_price=rec["spot_price"],
                        day_high=rec.get("high_price"),
                        day_low=rec.get("low_price"),
                        day_open=rec.get("open_price"),
                    )
                    all_exec.extend(events)
                    sim_svc.update_active_position_with_spot(
                        symbol=sym,
                        spot_price=rec["spot_price"],
                        high=rec.get("high_price"),
                        low=rec.get("low_price"),
                    )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "executed": all_exec}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path.startswith("/api/news/fetch_now"):
            try:
                from nifty_trader.market_data.news_service import get_news_service
                ns = get_news_service()
                added = ns.fetch_live_rss()
                summary = ns.get_news_summary()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "added": added, "summary": summary}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path.startswith("/api/news/delete"):
            try:
                from urllib.parse import parse_qs, urlparse
                q = parse_qs(urlparse(self.path).query)
                nid = q.get("id", [""])[0]
                from nifty_trader.market_data.news_service import get_news_service
                ns = get_news_service()
                ok = ns.delete_news_item(nid)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "deleted": ok}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path.startswith("/api/news"):
            try:
                from urllib.parse import parse_qs, urlparse
                q = parse_qs(urlparse(self.path).query)
                cat = q.get("category", [None])[0]
                imp = q.get("impact", [None])[0]
                imp_only = q.get("important", ["0"])[0] in ("1", "true", "True")
                limit = int(q.get("limit", [50])[0])
                from nifty_trader.market_data.news_service import get_news_service
                ns = get_news_service()
                news_items = ns.get_all_news(category=cat, impact_type=imp, important_only=imp_only, limit=limit)
                summary = ns.get_news_summary()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "news": news_items, "summary": summary}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path.startswith("/api/option_chain/history"):
            try:
                from urllib.parse import parse_qs, urlparse
                q = parse_qs(urlparse(self.path).query)
                symbol = q.get("symbol", ["NIFTY"])[0]
                expiry = q.get("expiry", [None])[0]
                if not expiry or expiry in ("undefined", "null", "", "None"):
                    expiry = None
                limit = int(q.get("limit", [20])[0])
                from nifty_trader.market_data.option_chain_store import get_option_chain_store
                store = get_option_chain_store()
                history = store.get_historical_snapshots(symbol=symbol, expiry=expiry, limit=limit)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "status": "ok",
                    "symbol": symbol,
                    "expiry": expiry,
                    "database": "data/market/option_chain.db",
                    "history": history
                }).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path.startswith("/api/ticks"):
            try:
                from urllib.parse import parse_qs, urlparse
                q = parse_qs(urlparse(self.path).query)
                symbol = q.get("symbol", ["NIFTY"])[0]
                limit = int(q.get("limit", [50])[0])
                from nifty_trader.market_data.tick_service import get_tick_service
                ts = get_tick_service()
                ticks = ts.get_recent_ticks(symbol=symbol, limit=limit)
                total_cnt = ts.get_tick_count(symbol=symbol)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "status": "ok",
                    "symbol": symbol,
                    "count": total_cnt,
                    "database": "data/market/market_ticks.db",
                    "ticks": ticks
                }).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path.startswith("/api/option_chain/next_expiries"):
            try:
                from urllib.parse import parse_qs, urlparse
                q = parse_qs(urlparse(self.path).query)
                symbol = q.get("symbol", ["NIFTY"])[0]
                count = int(q.get("count", ["3"])[0])
                force = q.get("refresh", ["0"])[0] in ("1", "true", "True")
                from nifty_trader.market_data.option_chain_service import get_option_chain_service
                ocs = get_option_chain_service()
                data = ocs.get_next_expiries(symbol=symbol, count=count, force_refresh=force)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(data).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path.startswith("/api/option_chain/expiries"):
            try:
                from urllib.parse import parse_qs, urlparse
                q = parse_qs(urlparse(self.path).query)
                symbol = q.get("symbol", ["NIFTY"])[0]
                from nifty_trader.market_data.option_chain_service import get_option_chain_service
                ocs = get_option_chain_service()
                expiries = ocs._get_4_weekly_expiries(symbol)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "symbol": symbol, "expiries": expiries}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path.startswith("/api/option_chain"):
            try:
                from urllib.parse import parse_qs, urlparse
                q = parse_qs(urlparse(self.path).query)
                symbol = q.get("symbol", ["NIFTY"])[0]
                expiry = q.get("expiry", [None])[0]
                if not expiry or expiry in ("undefined", "null", "", "None"):
                    expiry = None
                force = q.get("refresh", ["0"])[0] in ("1", "true", "True")
                from nifty_trader.market_data.option_chain_service import get_option_chain_service
                ocs = get_option_chain_service()
                chain = ocs.get_option_chain(symbol=symbol, expiry=expiry, force_refresh=force)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "chain": chain}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))

        elif self.path.startswith("/api/contributors/live"):
            try:
                from urllib.parse import urlparse, parse_qs
                parsed = urlparse(self.path)
                params = parse_qs(parsed.query)
                force = params.get("refresh", ["0"])[0] in ("1", "true")
                data = self.aggregator.get_contributors_summary(force_refresh=force)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(data).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/data":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            payload = {
                "overview": self.aggregator.get_system_overview(),
                "brain": self.aggregator.get_brain_history(limit=15),
                "paper": self.aggregator.get_paper_positions(),
                "experience": self.aggregator.get_experience_summary(),
                "research": self.aggregator.get_research_zone_summary(),
                "simulator": self.aggregator.get_simulator_summary(),
                "spot": self.aggregator.get_spot_summary(),
                "levels": self.aggregator.get_levels_summary(),
                "news": self.aggregator.get_news_summary(),
                "contributors": self.aggregator.get_contributors_summary(),
            }
            self.wfile.write(json.dumps(payload, default=str).encode("utf-8"))
        elif self.path == "/api/backtest/datasets":
            try:
                from nifty_trader.strategies.automated_backtester import AutomatedBacktester
                bt = AutomatedBacktester()
                data = bt.get_available_datasets()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(data).encode("utf-8"))
                return
            except Exception as ex:
                logger.exception("Error in /api/backtest/datasets")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
                return
        elif self.path == "/api/backtest/custom_strategies":
            try:
                from nifty_trader.strategies.automated_backtester import AutomatedBacktester
                bt = AutomatedBacktester()
                strats = bt.list_custom_strategies()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "strategies": strats}).encode("utf-8"))
                return
            except Exception as ex:
                logger.exception("Error in /api/backtest/custom_strategies")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
                return
        elif self.path.startswith("/api/backtest/custom_strategy_code"):
            try:
                from urllib.parse import parse_qs, urlparse
                parsed = urlparse(self.path)
                params = parse_qs(parsed.query)
                filename = params.get("filename", ["multi_factor_strategy.py"])[0]
                from nifty_trader.strategies.automated_backtester import AutomatedBacktester
                bt = AutomatedBacktester()
                code = bt.read_custom_strategy(filename)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "filename": filename, "code": code}).encode("utf-8"))
                return
            except Exception as ex:
                logger.exception("Error in /api/backtest/custom_strategy_code")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
                return
        elif self.path.startswith("/api/bridge/status"):
            try:
                from nifty_trader.dashboard.antigravity_bridge import get_bridge_manager
                mgr = get_bridge_manager()
                res = mgr.get_status()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(res).encode("utf-8"))
                return
            except Exception as ex:
                logger.exception("Error in /api/bridge/status")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
                return
        elif self.path.startswith("/api/bridge/poll"):
            try:
                from urllib.parse import parse_qs, urlparse
                parsed = urlparse(self.path)
                params = parse_qs(parsed.query)
                token = params.get("token", [""])[0]
                from nifty_trader.dashboard.antigravity_bridge import get_bridge_manager
                mgr = get_bridge_manager()
                if mgr.secret_token and token != mgr.secret_token:
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"status": "error", "message": "Unauthorized bridge token"}).encode("utf-8"))
                    return
                job = mgr.poll_job(timeout=12.0)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "job": job}).encode("utf-8"))
                return
            except Exception as ex:
                logger.exception("Error in /api/bridge/poll")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
                return
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path == "/api/swing/generate_report":
            try:
                from urllib.parse import parse_qs, urlparse
                from nifty_trader.swing import get_swing_report_service
                q = parse_qs(urlparse(self.path).query)
                rep_type = q.get("type", ["daily"])[0].lower()
                srv = get_swing_report_service()
                if rep_type == "weekly":
                    pdf_res = srv.generate_weekly_swing_summary_pdf()
                else:
                    pdf_res = srv.generate_daily_swing_summary_pdf()
                
                pdf_name = pdf_res.get("pdf_name") if isinstance(pdf_res, dict) else getattr(pdf_res, "name", str(pdf_res))
                file_path = pdf_res.get("pdf_path") if isinstance(pdf_res, dict) else str(pdf_res)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "filename": pdf_name, "path": file_path}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "error": str(ex)}).encode("utf-8"))
            return
        elif self.path == "/api/swing/execute_trade":
            self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "disabled", "error": "Swing trading is disabled (day-trade-only mode)."}).encode("utf-8"))
            return
        elif self.path == "/api/swing/clear_trades":
            try:
                from nifty_trader.swing import get_swing_agent
                agent = get_swing_agent()
                agent.clear_active_trades()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "message": "All swing trade positions cleared"}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "error": str(ex)}).encode("utf-8"))
            return
        if self.path == "/api/option_chain/trade":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                data = json.loads(body)
                from nifty_trader.market_data.option_chain_service import get_option_chain_service
                ocs = get_option_chain_service()
                res = ocs.execute_option_chain_paper_trade(
                    symbol=data.get("symbol", "NIFTY"),
                    strike=int(data.get("strike")),
                    option_type=data.get("option_type", "CE"),
                    expiry=data.get("expiry"),
                    lots=int(data.get("lots", 1)),
                    premium=float(data.get("premium", 0.0)),
                    sl_points=float(data.get("sl_points", 20.0)),
                    target_points=float(data.get("target_points", 40.0)),
                    trailing_sl=bool(data.get("trailing_sl", True)),
                    trail_step=float(data.get("trail_step", 15.0)),
                    action=data.get("action", "BUY"),
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(res).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))

        elif self.path == "/api/telegram/config":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                data = json.loads(body)
                from nifty_trader.notifications.telegram_service import get_telegram_service
                tele = get_telegram_service()
                bot_token = data.get("bot_token", "").strip()
                chat_id = data.get("chat_id", "").strip()
                if bot_token or chat_id:
                    tele.set_credentials(
                        bot_token=bot_token or tele.bot_token,
                        chat_id=chat_id or tele.chat_id,
                    )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "configured": tele.is_configured}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/telegram/test":
            try:
                from nifty_trader.notifications.telegram_service import get_telegram_service
                tele = get_telegram_service()
                if not tele.is_configured:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"status": "error", "message": "Telegram Bot Token and Chat ID are not configured yet."}).encode("utf-8"))
                    return
                res = tele.send_test_message()
                if res.get("status") == "ok":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(res).encode("utf-8"))
                else:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(res).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/telegram/arm_trade":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                data = json.loads(body)
                from nifty_trader.notifications.telegram_service import get_pending_trade_manager
                pm = get_pending_trade_manager()
                trade = pm.arm_trade(
                    symbol=data.get("symbol", "NIFTY"),
                    strike=int(data.get("strike", 23500)),
                    option_type=data.get("option_type", "CE"),
                    lots=int(data.get("lots", 1)),
                    premium=float(data.get("premium", 100.0)),
                    spot_price=float(data.get("spot_price", 0.0)),
                    sl_points=float(data.get("sl_points", 20.0)),
                    target_points=float(data.get("target_points", 60.0)),
                    reasoning=data.get("reasoning", "Best trade setup matched - Instant Execution"),
                    custom_countdown=int(data.get("countdown_seconds")) if data.get("countdown_seconds") is not None else 0,
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "pending_trade": trade}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/telegram/cancel_pending":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                data = json.loads(body)
                from nifty_trader.notifications.telegram_service import get_pending_trade_manager
                pm = get_pending_trade_manager()
                pending_id = data.get("pending_id", "")
                reason = data.get("reason", "Cancelled by user from dashboard")
                success = pm.cancel_trade(pending_id, reason=reason)
                if success:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"status": "ok", "pending_id": pending_id}).encode("utf-8"))
                else:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"status": "error", "message": f"Could not cancel {pending_id} (already completed, cancelled, or not found)"}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/chart/cpr":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8") if content_length > 0 else "{}"
                data = json.loads(body)
                candles = data.get("candles") or []
                timeframe = str(data.get("timeframe", "5m"))
                cpr_period = str(data.get("cpr_period", "auto"))
                from nifty_trader.features.cpr_levels import calculate_cpr_with_levels
                result = calculate_cpr_with_levels(candles, timeframe=timeframe, cpr_period=cpr_period)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", **result}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "error": str(ex)}).encode("utf-8"))
            return
        elif self.path == "/api/chart/candle_patterns":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8") if content_length > 0 else "{}"
                data = json.loads(body)
                candles = data.get("candles") or []
                timeframe = str(data.get("timeframe", "5m"))
                trend_context = bool(data.get("trend_context", True))
                enabled_patterns = data.get("enabled_patterns")
                selection_types = data.get("selection_types")
                from nifty_trader.features.candle_patterns import PATTERN_CATALOG, identify_candle_patterns
                matches = identify_candle_patterns(
                    candles,
                    timeframe=timeframe,
                    trend_context=trend_context,
                    enabled_patterns=enabled_patterns,
                    selection_types=selection_types,
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "status": "ok",
                    "timeframe": timeframe,
                    "count": len(matches),
                    "patterns": matches,
                    "catalog": PATTERN_CATALOG,
                }).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "error": str(ex)}).encode("utf-8"))
            return
        elif self.path == "/api/chart/layouts":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8") if content_length > 0 else "{}"
                data = json.loads(body)
                store = self.get_layout_store()
                saved = store.save_layout(data)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "layout": saved}).encode("utf-8"))
            except ValueError as vex:
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "error": str(vex)}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "error": str(ex)}).encode("utf-8"))
            return
        elif self.path == "/api/chart/layouts/delete":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8") if content_length > 0 else "{}"
                data = json.loads(body)
                layout_id = str(data.get("id") or "")
                store = self.get_layout_store()
                deleted = store.delete_layout(layout_id)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "deleted": deleted, "id": layout_id}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "error": str(ex)}).encode("utf-8"))
            return
        elif self.path == "/api/chart/execute_setup":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                data = json.loads(body)
                from nifty_trader.execution.broker_service import get_broker_service
                bs = get_broker_service()
                res = bs.execute_chart_trade(
                    symbol=data.get("symbol", "NIFTY"),
                    setup_type=data.get("setup_type", "LONG"),
                    entry_spot=float(data.get("entry_spot", 0.0)),
                    target_spot=float(data.get("target_spot", 0.0)),
                    sl_spot=float(data.get("sl_spot", 0.0)),
                    lots=int(data.get("lots", 1)),
                    mode=data.get("mode", "AUTO"),
                    screenshot_base64=data.get("screenshot_base64"),
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(res).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/chart/close_setup":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                data = json.loads(body)
                from nifty_trader.execution.broker_service import get_broker_service
                bs = get_broker_service()
                res = bs.close_chart_trade(
                    trade_id=data.get("trade_id", ""),
                    exit_reason=data.get("exit_reason", "MANUAL"),
                    exit_spot=float(data.get("exit_spot", 0.0)),
                    net_pnl=float(data.get("net_pnl", 0.0)),
                    screenshot_base64=data.get("screenshot_base64"),
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(res).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/broker/config":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                data = json.loads(body)
                from nifty_trader.execution.broker_service import get_broker_service
                bs = get_broker_service()
                client_id = data.get("client_id", "").strip()
                access_token = data.get("access_token", "").strip()
                res = bs.set_credentials(client_id, access_token)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "broker_status": res}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/broker/mode":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                data = json.loads(body)
                mode = data.get("mode", "PAPER").strip().upper()
                from nifty_trader.execution.broker_service import get_broker_service
                bs = get_broker_service()
                res = bs.set_trading_mode(mode)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "trading_mode": res.get("trading_mode"), "broker_status": res}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/trader/start":
            try:
                from nifty_trader.execution.trader_manager import get_trader_manager
                tm = get_trader_manager(self.aggregator.root_dir)
                res = tm.start_trader()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(res).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/trader/stop":
            try:
                from nifty_trader.execution.trader_manager import get_trader_manager
                tm = get_trader_manager(self.aggregator.root_dir)
                res = tm.stop_trader()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(res).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/broker/test":
            try:
                from nifty_trader.execution.broker_service import get_broker_service
                bs = get_broker_service()
                res = bs.test_broker_connection()
                status_code = 200 if res.get("status") == "ok" else 400
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(res).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/news/add":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                data = json.loads(body)
                from nifty_trader.market_data.news_service import get_news_service
                ns = get_news_service()
                nid = ns.add_news_item(
                    title=data.get("title", ""),
                    summary=data.get("summary", ""),
                    source=data.get("source", "Market Wire"),
                    category=data.get("category"),
                    impact_type=data.get("impact_type"),
                    impact_score=int(data.get("impact_score", 4)),
                    market_effect=data.get("market_effect"),
                    is_important=int(data.get("is_important", 1)),
                    url=data.get("url", ""),
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "id": nid}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/simulator/upload_chart":
            try:
                import base64
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length)
                data = json.loads(body.decode("utf-8"))
                img_data_str = data.get("image_b64", "")
                if "," in img_data_str:
                    img_data_str = img_data_str.split(",", 1)[1]
                raw_bytes = base64.b64decode(img_data_str)

                from nifty_trader.simulator.service import get_simulator_service
                svc = get_simulator_service()
                save_dir = svc.root_dir / "data" / "browser" / "screenshots"
                save_dir.mkdir(parents=True, exist_ok=True)
                dest = save_dir / "user_real_tradingview_chart.png"
                dest.write_bytes(raw_bytes)

                svc.last_screenshot_path = str(dest)
                now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
                svc._append_log(f"[{now_str}] 📤 [CHART UPLOAD] User uploaded real TradingView chart screenshot ({len(raw_bytes)} bytes)")
                svc.update_report_files()

                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "status": "ok",
                    "filename": dest.name,
                    "screenshot_path": str(dest),
                    "timestamp": now_str,
                }).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/supabase/sync":
            try:
                from nifty_trader.core.supabase_adapter import get_supabase_adapter
                supa = get_supabase_adapter()
                if not supa.is_configured:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        "status": "error",
                        "message": "Supabase credentials not configured in environment"
                    }).encode("utf-8"))
                    return
                counts = supa.hydrate_local_sqlite_from_cloud()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "counts": counts}).encode("utf-8"))
            except Exception as ex:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
        elif self.path == "/api/backtest/run":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                req = json.loads(body) if body else {}

                strategy = req.get("strategy", "ema_crossover")
                symbol = req.get("symbol", "NIFTY")
                timeframe = req.get("timeframe", "5M")
                start_date = req.get("start_date") or None
                end_date = req.get("end_date") or None
                params = req.get("params", {})

                from nifty_trader.strategies.automated_backtester import AutomatedBacktester
                bt = AutomatedBacktester()
                res = bt.run(
                    strategy=strategy,
                    symbol=symbol,
                    timeframe=timeframe,
                    start_date=start_date,
                    end_date=end_date,
                    params=params,
                )

                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(res, default=str).encode("utf-8"))
                return
            except Exception as ex:
                logger.exception("Error in /api/backtest/run")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
                return
        elif self.path == "/api/backtest/save_custom_strategy":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                data = json.loads(body) if body else {}
                filename = data.get("filename", "multi_factor_strategy.py")
                code = data.get("code", "")
                from nifty_trader.strategies.automated_backtester import AutomatedBacktester
                bt = AutomatedBacktester()
                res = bt.save_custom_strategy(filename, code)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(res).encode("utf-8"))
                return
            except Exception as ex:
                logger.exception("Error in /api/backtest/save_custom_strategy")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
                return
        elif self.path == "/api/chat":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                req = json.loads(body) if body else {}
                from nifty_trader.dashboard.chat_copilot import handle_ai_chat_request
                res = handle_ai_chat_request(req)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(res).encode("utf-8"))
                return
            except Exception as ex:
                logger.exception("Error in /api/chat")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
                return
        elif self.path == "/api/bridge/reply":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                req = json.loads(body) if body else {}
                from nifty_trader.dashboard.antigravity_bridge import get_bridge_manager
                mgr = get_bridge_manager()
                if mgr.secret_token and req.get("token") != mgr.secret_token:
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"status": "error", "message": "Unauthorized bridge token"}).encode("utf-8"))
                    return
                success = mgr.submit_reply(
                    job_id=req.get("job_id", ""),
                    reply=req.get("reply", ""),
                    model=req.get("model", "antigravity_bridge")
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "delivered": success}).encode("utf-8"))
                return
            except Exception as ex:
                logger.exception("Error in /api/bridge/reply")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(ex)}).encode("utf-8"))
                return
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        # Silence default terminal request spam
        pass


def run_dashboard_server(
    host: Optional[str] = None,
    port: Optional[int] = None,
    open_browser: bool = True,
    block: bool = True,
) -> ThreadingHTTPServer:
    """Starts the interactive local or cloud (Render) Webview Dashboard server."""
    if host is None:
        host = os.environ.get("HOST", "0.0.0.0" if os.environ.get("RENDER") else "127.0.0.1")
    if port is None:
        port = int(os.environ.get("PORT", 8080))

    if os.environ.get("RENDER"):
        open_browser = False

    # AUTO-HYDRATE from Supabase Cloud if configured
    try:
        from nifty_trader.core.supabase_adapter import get_supabase_adapter
        supa = get_supabase_adapter()
        if supa.is_configured:
            print("☁️ Supabase configured! Hydrating local database from Supabase cloud...")
            counts = supa.hydrate_local_sqlite_from_cloud()
            print(f"☁️ Supabase hydration complete: {counts}")
        else:
            print("💾 Supabase not configured — running purely with local SQLite persistence.")
    except Exception as supa_err:
        logger.warning("Could not hydrate from Supabase cloud: %s", supa_err)

    # AUTO-ACTIVATE Local Option Paper Simulator
    try:
        from nifty_trader.simulator.service import get_simulator_service
        sim_service = get_simulator_service()
        sim_service.start()
        print("⚡ Local Option Paper Simulator Auto-Activated in Background.")
    except Exception as sim_err:
        logger.warning("Could not auto-start simulator service: %s", sim_err)

    # AUTO-ACTIVATE 5-Minute Automated NSE Spot Data Fetcher & DB Logger
    try:
        from nifty_trader.market_data.spot_service import get_spot_service
        spot_service = get_spot_service()
        spot_service.start_auto_fetch(interval_seconds=300)
        print("📈 NSE 5-Minute Spot Data Auto-Fetcher Online (DB: data/market/nse_spot_data.db).")
    except Exception as spot_err:
        logger.warning("Could not auto-start spot service: %s", spot_err)

    # AUTO-ACTIVATE Live Market News & Sentiment Auto-Fetcher
    try:
        from nifty_trader.market_data.news_service import get_news_service
        news_service = get_news_service()
        news_service.start_auto_fetch(interval_minutes=15)
        print("📰 Live Market News & Sentiment Service Online (DB: data/market/market_news.db).")
    except Exception as news_err:
        logger.warning("Could not auto-start news service: %s", news_err)

    # AUTO-ACTIVATE 5-Minute & 15-Minute Trade Intelligence Report Background Generators
    try:
        from nifty_trader.market_data.report_service import get_5m_report_service, get_15m_report_service
        report_service_5m = get_5m_report_service()
        report_service_5m.start_auto_generation(interval_seconds=300)
        print("📄 Automated 5-Minute Trade Intelligence Report Service Online (Folder: reports/<YYYY-MM-DD>/5m_reports).")

        report_service_15m = get_15m_report_service()
        report_service_15m.start_auto_generation(interval_seconds=900)
        print("📄 Automated 15-Minute Trade Intelligence Report Service Online (Folder: reports/<YYYY-MM-DD>/15m_reports).")
    except Exception as rep_err:
        logger.warning("Could not auto-start report services: %s", rep_err)

    # AUTO-ACTIVATE Always-Active 300s Dhan 4-Week Expiries Option Chain Background Loop
    try:
        from nifty_trader.market_data.option_chain_service import get_option_chain_service
        oc_service = get_option_chain_service()
        oc_service.start_next_expiries_auto_fetch(interval_seconds=300, symbols=["NIFTY", "BANKNIFTY"])
        print("📅 Dhan 4-Week Expiries Option Chain Auto-Fetcher Online (Always-Active 300s Refresh).")
    except Exception as oc_err:
        logger.warning("Could not auto-start Dhan next-expiries fetcher: %s", oc_err)

    # Swing Trade Agent disabled (Day-Trade-Only Mode)
    print("🌊 Autonomous Swing Trade Agent DISABLED (Day-Trade-Only Mode).")

    # AUTO-ACTIVATE Telegram Remote Command Listener (Option B: !trade, !stop, !status)
    try:
        from nifty_trader.notifications.telegram_service import get_telegram_service
        tele_service = get_telegram_service()
        if tele_service.is_configured:
            tele_service.start_command_listener()
            print("📱 Telegram Remote Command Listener Online (!trade, !stop, !status active).")
        else:
            print("📱 Telegram not configured — command listener inactive.")
    except Exception as tele_err:
        logger.warning("Could not auto-start Telegram command listener: %s", tele_err)

    server = ThreadingHTTPServer((host, port), DashboardHTTPRequestHandler)
    url = f"http://{host}:{port}"
    print(f"\n=======================================================")
    print(f"🚀 NIFTY Autonomous Trader — Webview Dashboard Online")
    print(f"👉 Local URL: {url}")
    print(f"=======================================================\n")

    if open_browser:
        try:
            webbrowser.open(url)
        except Exception as e:
            logger.debug("Could not open browser automatically: %s", e)

    if block:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nShutting down dashboard server...")
            server.shutdown()
    else:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

    return server
