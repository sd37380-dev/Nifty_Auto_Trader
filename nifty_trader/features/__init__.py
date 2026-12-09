"""
Future Feature Extension Framework.

Provides modular contracts, lifecycle management, capability discovery,
and schema migration utilities for extending NIFTY Autonomous Trader safely.
"""

from nifty_trader.features.base import FeatureModule, FeatureStatus, FeatureCapability
from nifty_trader.features.registry import FeatureRegistry
from nifty_trader.features.migrations import (
    ConfigMigrationManager,
    DatabaseMigrationManager,
    MigrationStep,
)
from nifty_trader.features.manifest import ReleaseManifestManager
from nifty_trader.features.volume_candles import VolumeBar, VolumeBarAggregator
from nifty_trader.features.volume_signals import VolumePatternDetector
from nifty_trader.features.candle_patterns import (
    PATTERN_CATALOG,
    CandlePatternMatch,
    identify_candle_patterns,
    identify_double_candle_patterns,
    identify_single_candle_patterns,
    identify_triple_candle_patterns,
)
from nifty_trader.features.cpr_levels import (
    calculate_cpr_with_levels,
    resolve_cpr_period,
)
from nifty_trader.features.chart_layouts import ChartLayoutStore
from nifty_trader.features.dow_theory import analyze_dow_theory, detect_swing_points
from nifty_trader.features.trendlines import (
    calculate_auto_trendlines,
    resolve_htf_for_timeframe,
)
from nifty_trader.features.reaction_zones import (
    detect_reaction_zones,
    get_timeframe_rz_profile,
)
from nifty_trader.features.liquidity_radar import (
    detect_liquidity_radar,
    get_timeframe_liq_profile,
)
from nifty_trader.features.liquidity_prediction_monitor import LiquidityPredictionMonitor
from nifty_trader.features.liquidity_self_improver import LiquiditySelfImprover

__all__ = [
    "FeatureModule",
    "FeatureStatus",
    "FeatureCapability",
    "FeatureRegistry",
    "ConfigMigrationManager",
    "DatabaseMigrationManager",
    "MigrationStep",
    "ReleaseManifestManager",
    "VolumeBar",
    "VolumeBarAggregator",
    "VolumePatternDetector",
    "PATTERN_CATALOG",
    "CandlePatternMatch",
    "identify_candle_patterns",
    "identify_double_candle_patterns",
    "identify_single_candle_patterns",
    "identify_triple_candle_patterns",
    "calculate_cpr_with_levels",
    "resolve_cpr_period",
    "ChartLayoutStore",
    "analyze_dow_theory",
    "detect_swing_points",
    "calculate_auto_trendlines",
    "resolve_htf_for_timeframe",
    "detect_reaction_zones",
    "get_timeframe_rz_profile",
    "detect_liquidity_radar",
    "get_timeframe_liq_profile",
    "LiquidityPredictionMonitor",
    "LiquiditySelfImprover",
]
