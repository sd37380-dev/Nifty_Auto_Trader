"""
Canonical Report Path Management.

All reports across the entire trading system (5M bulletins, 15M bulletins,
intraday trade PDFs, swing trade PDFs, charts, and research PDFs) are stored
exclusively in one unified date-partitioned root directory:
    <workspace_root>/reports/<YYYY-MM-DD>/<category>/
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

IST = timezone(timedelta(hours=5, minutes=30))

# Project root: d:\AI_Trading\nifty-autonomous-trader
PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent.parent
# Workspace root: d:\AI_Trading
WORKSPACE_ROOT: Path = PROJECT_ROOT.parent
# Single canonical reports root: d:\AI_Trading\reports
REPORTS_ROOT: Path = WORKSPACE_ROOT / "reports"

REPORT_CATEGORIES = (
    "5m_reports",
    "15m_reports",
    "trade_reports",
    "manual_trade_reports",
    "swing_trade_reports",
    "charts",
    "research_reports",
)


def get_reports_root() -> Path:
    """Returns the single canonical reports root directory (d:/AI_Trading/reports)."""
    REPORTS_ROOT.mkdir(parents=True, exist_ok=True)
    return REPORTS_ROOT


def get_date_reports_dir(
    date_str: Optional[str] = None,
    category: str = "trade_reports",
) -> Path:
    """
    Returns and ensures the canonical date-wise report subfolder:
        d:/AI_Trading/reports/<YYYY-MM-DD>/<category>/
    """
    d_str = (date_str or datetime.now(IST).strftime("%Y-%m-%d")).strip()
    target = get_reports_root() / d_str
    if category:
        target = target / category.strip("/")
    target.mkdir(parents=True, exist_ok=True)
    return target
