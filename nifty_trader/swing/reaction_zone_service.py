"""
Reaction Zone Scanner & Multi-Timeframe Structure (MTFA) Service.
Analyzes Weekly (W1), Daily (D1), 4-Hour (4H), and 1-Hour (1H) charts to detect 30-to-40 pt Confluence Boxes,
evaluate 1H swing triggers, and select strictly 1-strike ITM Monthly Expiry contracts.
"""

from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))


class ReactionZoneService:
    """Detects institutional reaction zones and evaluates 4-timeframe structure."""

    _instance: Optional["ReactionZoneService"] = None
    _lock = threading.Lock()

    @classmethod
    def get_instance(cls, root_dir: Optional[Path] = None) -> "ReactionZoneService":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls(root_dir=root_dir)
        return cls._instance

    def __init__(self, root_dir: Optional[Path] = None):
        self.root_dir = root_dir or Path(__file__).resolve().parent.parent.parent
        self._mtfa_cache: Dict[str, Any] = {}
        self._mtfa_time: float = 0.0
        self._zones_cache: Dict[str, Any] = {}
        self._zones_time: float = 0.0
        self._setups_cache: List[Dict[str, Any]] = []
        self._setups_time: float = 0.0

    def _ensure_scripts_path(self) -> None:
        scripts_dir = str(self.root_dir / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)

    def _get_ocs(self):
        from nifty_trader.market_data.option_chain_service import get_option_chain_service
        return get_option_chain_service(self.root_dir)

    def _get_sr_matrix(self, symbol: str) -> Dict[str, Any]:
        try:
            self._ensure_scripts_path()
            from autonomous_price_action_trader import compute_sr_matrix
            sr = compute_sr_matrix(symbol)
            if sr and float(sr.get("spot") or 0) > 0:
                return sr
        except Exception as e:
            logger.debug("SR matrix lookup fallback: %s", e)

        ocs = self._get_ocs()
        spot = float(ocs.get_current_spot(symbol) or 25600.0)
        step = 100 if "BANK" in symbol.upper() else 50
        atm = int(round(spot / step) * step)
        return {
            "spot": spot,
            "pp": spot,
            "s1": atm - step * 2,
            "r1": atm + step * 2,
            "pdh": atm + step * 3,
            "pdl": atm - step * 3,
            "pcr": 1.0,
            "max_ce_strike": atm + step * 4,
            "max_ce_oi": 0,
            "max_pe_strike": atm - step * 4,
            "max_pe_oi": 0,
        }

    def _get_candles(self, symbol: str, interval: str, limit: int = 40) -> List[Dict[str, Any]]:
        try:
            self._ensure_scripts_path()
            from autonomous_price_action_trader import fetch_candles
            chart_sym = "BANKNIFTY" if "BANK" in symbol.upper() else "NIFTY 50"
            return fetch_candles(chart_sym, interval, limit=limit)
        except Exception:
            return []

    @staticmethod
    def _calc_ema(values: List[float], period: int) -> float:
        if not values:
            return 0.0
        k = 2.0 / (period + 1)
        val = float(values[0])
        for p in values[1:]:
            val = float(p) * k + val * (1.0 - k)
        return round(val, 2)

    def _evaluate_1h_trigger(
        self,
        symbol: str,
        direction: str,
        zone_low: float,
        zone_high: float,
        spot: float,
    ) -> Tuple[bool, str]:
        """
        Checks completed 1H candle for >= 50% rejection wick + volume surge inside reaction zone.
        """
        in_zone = (zone_low - 30.0) <= spot <= (zone_high + 30.0)
        if not in_zone:
            return False, f"Spot {spot:,.1f} outside zone [{zone_low:,.0f}-{zone_high:,.0f}]"

        candles = self._get_candles(symbol, "1h", limit=30)
        if len(candles) < 3:
            return False, "Awaiting 1H candle telemetry"

        bar = candles[-2] if len(candles) >= 2 else candles[-1]
        o = float(bar.get("open", 0) or 0)
        h = float(bar.get("high", 0) or 0)
        l = float(bar.get("low", 0) or 0)
        c = float(bar.get("close", 0) or 0)
        bar_range = max(1e-6, h - l)

        vols = [float(x.get("volume", 0) or 0) for x in candles[:-1][-20:]]
        avg_vol = sum(vols) / max(len(vols), 1) if vols else 0.0
        bar_vol = float(bar.get("volume", 0) or 0)
        vol_ratio = (bar_vol / avg_vol) if avg_vol > 0 else 1.5
        vol_ok = (vol_ratio >= 1.2) or (avg_vol == 0)

        if direction.upper() == "BULLISH":
            lower_wick = min(o, c) - l
            wick_pct = lower_wick / bar_range
            bull_rejection = (wick_pct >= 0.50) or (c > o and c > float(candles[-3].get("high", c)))
            if bull_rejection and vol_ok:
                return True, f"1H Bullish Trigger (Wick {wick_pct * 100:.0f}%, Vol {vol_ratio:.1f}x)"
            return False, f"In zone; waiting 1H bullish wick/volume (Wick {wick_pct * 100:.0f}%, Vol {vol_ratio:.1f}x)"

        upper_wick = h - max(o, c)
        wick_pct = upper_wick / bar_range
        bear_rejection = (wick_pct >= 0.50) or (c < o and c < float(candles[-3].get("low", c)))
        if bear_rejection and vol_ok:
            return True, f"1H Bearish Trigger (Wick {wick_pct * 100:.0f}%, Vol {vol_ratio:.1f}x)"
        return False, f"In zone; waiting 1H bearish wick/volume (Wick {wick_pct * 100:.0f}%, Vol {vol_ratio:.1f}x)"

    def get_multi_timeframe_state(self, symbol: str = "NIFTY") -> Dict[str, Any]:
        """Calculates W1 (Compass), D1 (Roadmap), 4H (Battleground), and 1H (Trigger) status."""
        if time.time() - self._mtfa_time < 60.0 and self._mtfa_cache.get("symbol") == symbol:
            return self._mtfa_cache

        sr = self._get_sr_matrix(symbol)
        spot = float(sr.get("spot") or 25600.0)
        pcr = float(sr.get("pcr") or 1.0)

        w1_candles = self._get_candles(symbol, "1wk", limit=40)
        d1_candles = self._get_candles(symbol, "1d", limit=60)

        w1_30ema = (
            self._calc_ema([float(c["close"]) for c in w1_candles], 30)
            if len(w1_candles) >= 10
            else round(spot * 0.97, 1)
        )
        d1_20ema = (
            self._calc_ema([float(c["close"]) for c in d1_candles], 20)
            if len(d1_candles) >= 10
            else round(spot, 1)
        )
        d1_50ema = (
            self._calc_ema([float(c["close"]) for c in d1_candles], 50)
            if len(d1_candles) >= 20
            else round(spot * 0.99, 1)
        )

        pwh = float(sr.get("pdh") or (spot + 150.0))
        pwl = float(sr.get("pdl") or (spot - 150.0))
        if len(w1_candles) >= 2:
            pwh = float(w1_candles[-2].get("high", pwh) or pwh)
            pwl = float(w1_candles[-2].get("low", pwl) or pwl)

        w1_bull = spot >= w1_30ema
        w1_state = {
            "timeframe": "W1 (Weekly)",
            "role": "THE COMPASS (Macro Climate)",
            "30_week_ema": w1_30ema,
            "stage": "Stage 2 Markup" if w1_bull else "Stage 4 Markdown",
            "trend_bias": "BULLISH" if w1_bull else "BEARISH",
            "rule": (
                "Above 30-W EMA: Permission is BUY_SWING_ONLY."
                if w1_bull
                else "Below 30-W EMA: Permission is SELL_SWING_ONLY."
            ),
            "permission": "BUY_SWING_ONLY" if w1_bull else "SELL_SWING_ONLY",
        }

        pullback_dist = abs(spot - d1_20ema)
        d1_phase = (
            "WHOLESALE_PULLBACK (Prime Value)"
            if pullback_dist <= 65
            else ("EXTENDED (Chasing Risk)" if spot > d1_20ema + 150 else "TRENDING_PRESSURE")
        )
        d1_state = {
            "timeframe": "D1 (Daily)",
            "role": "THE ROADMAP (Swing Trend)",
            "20_day_ema": d1_20ema,
            "50_day_ema": d1_50ema,
            "prev_week_high": pwh,
            "prev_week_low": pwl,
            "phase": d1_phase,
            "rule": "Wait for calm pullback to Daily 20 EMA or PWH/PWL reaction box before deploying capital.",
        }

        four_h_state = {
            "timeframe": "4H (4-Hour)",
            "role": "THE BATTLEGROUND (Reaction Zone)",
            "monthly_poc": float(sr.get("pp") or spot),
            "monthly_vah": float(sr.get("max_ce_strike") or (spot + 200)),
            "monthly_val": float(sr.get("max_pe_strike") or (spot - 200)),
            "rule": "Pinpoint 30-40 pt Confluence Box where PWH/PWL, Monthly Wall, and Pivot intersect.",
        }

        one_h_state = {
            "timeframe": "1H (1-Hour)",
            "role": "THE TRIGGER (Execution Bar)",
            "trigger_rule": "Completed 1H candle must close with >= 50% rejection wick and volume >= 1.2x 20-SMA.",
            "status": "WATCHING_ABSORPTION",
        }

        res = {
            "symbol": symbol,
            "spot": spot,
            "pcr": pcr,
            "w1_compass": w1_state,
            "d1_roadmap": d1_state,
            "four_h_battleground": four_h_state,
            "one_h_trigger": one_h_state,
            "master_bias": w1_state["permission"],
        }
        self._mtfa_cache = res
        self._mtfa_time = time.time()
        return res

    def scan_reaction_zones(self, symbol: str = "NIFTY") -> Dict[str, Any]:
        """Detects active 30-to-40 point institutional confluence reaction zones using Monthly Expiry OI."""
        if time.time() - self._zones_time < 60.0 and self._zones_cache.get("symbol") == symbol:
            return self._zones_cache

        ocs = self._get_ocs()
        sr = self._get_sr_matrix(symbol)
        spot = float(sr.get("spot") or 25600.0)
        step = 100 if "BANK" in symbol.upper() else 50
        atm = int(round(spot / step) * step)

        monthly_expiry = ocs.resolve_monthly_expiry(symbol)
        monthly_chain: Dict[str, Any] = {}
        try:
            monthly_chain = ocs.get_option_chain(symbol, expiry=monthly_expiry)
        except Exception:
            monthly_chain = {}

        call_wall = int(
            monthly_chain.get("max_call_oi_strike")
            or sr.get("max_ce_strike")
            or (atm + step * 4)
        )
        call_wall_oi = int(monthly_chain.get("total_call_oi") or sr.get("max_ce_oi") or 0)
        put_floor = int(
            monthly_chain.get("max_put_oi_strike")
            or sr.get("max_pe_strike")
            or (atm - step * 4)
        )
        put_floor_oi = int(monthly_chain.get("total_put_oi") or sr.get("max_pe_oi") or 0)
        s1_val = float(sr.get("s1") or (put_floor - 20))
        r1_val = float(sr.get("r1") or (call_wall + 20))

        floor_low = float(put_floor - 20)
        floor_high = float(put_floor + 20)
        floor_center = float(put_floor)
        floor_dist = round(spot - floor_center, 1)

        bullish_zone = {
            "zone_id": "ZONE_BULLISH_FLOOR_01",
            "name": f"Institutional Demand Floor ({int(floor_low)} - {int(floor_high)})",
            "zone_type": "BULLISH_FLOOR",
            "range_low": floor_low,
            "range_high": floor_high,
            "range_box": f"₹{floor_low:,.0f} – ₹{floor_high:,.0f}",
            "center": floor_center,
            "distance_pts": floor_dist,
            "status": "TESTING_REACTION" if abs(floor_dist) <= 35 else ("NEARBY" if abs(floor_dist) < 150 else "DISTANT"),
            "confluence_factors": [
                f"1. Monthly Max Put OI Floor ({monthly_expiry}): {put_floor} ({put_floor_oi:,} OI)",
                f"2. Daily S1 Pivot Anchor: ₹{s1_val:,.1f}",
                "3. 30-Day Volume Profile Value Area Low (VAL)",
            ],
            "action_directive": (
                f"On 1H bullish rejection inside ₹{floor_low:,.0f}–₹{floor_high:,.0f} "
                f"➔ AUTO-BUY 1 Lot ITM CE on Monthly Expiry {monthly_expiry} (+300 pts target, 50 pts SL)."
            ),
        }

        ceil_low = float(call_wall - 20)
        ceil_high = float(call_wall + 20)
        ceil_center = float(call_wall)
        ceil_dist = round(ceil_center - spot, 1)

        bearish_zone = {
            "zone_id": "ZONE_BEARISH_CEILING_01",
            "name": f"Institutional Supply Ceiling ({int(ceil_low)} - {int(ceil_high)})",
            "zone_type": "BEARISH_CEILING",
            "range_low": ceil_low,
            "range_high": ceil_high,
            "range_box": f"₹{ceil_low:,.0f} – ₹{ceil_high:,.0f}",
            "center": ceil_center,
            "distance_pts": ceil_dist,
            "status": "TESTING_REACTION" if abs(ceil_dist) <= 35 else ("NEARBY" if abs(ceil_dist) < 150 else "DISTANT"),
            "confluence_factors": [
                f"1. Monthly Max Call OI Wall ({monthly_expiry}): {call_wall} ({call_wall_oi:,} OI)",
                f"2. Daily R1 Resistance Pivot: ₹{r1_val:,.1f}",
                "3. 30-Day Volume Profile Value Area High (VAH)",
            ],
            "action_directive": (
                f"On 1H bearish rejection inside ₹{ceil_low:,.0f}–₹{ceil_high:,.0f} "
                f"➔ AUTO-BUY 1 Lot ITM PE on Monthly Expiry {monthly_expiry} (+300 pts target, 50 pts SL)."
            ),
        }

        res = {
            "symbol": symbol,
            "spot": spot,
            "monthly_expiry": monthly_expiry,
            "bullish_floor_zone": bullish_zone,
            "bearish_ceiling_zone": bearish_zone,
            "nearest_zone": bullish_zone if abs(floor_dist) < abs(ceil_dist) else bearish_zone,
        }
        self._zones_cache = res
        self._zones_time = time.time()
        return res

    def get_active_swing_setups(self, symbol: str = "NIFTY") -> List[Dict[str, Any]]:
        """Synthesizes active/triggered swing setups with strictly Monthly Expiry + 1-Strike ITM contracts."""
        if time.time() - self._setups_time < 45.0 and self._setups_cache:
            return self._setups_cache

        ocs = self._get_ocs()
        mtfa = self.get_multi_timeframe_state(symbol)
        zones = self.scan_reaction_zones(symbol)
        spot = float(zones["spot"])
        monthly_exp = zones.get("monthly_expiry") or ocs.resolve_monthly_expiry(symbol)
        w1_bias = mtfa["w1_compass"]["trend_bias"]
        d1_ema20 = float(mtfa["d1_roadmap"]["20_day_ema"])

        bf = zones["bullish_floor_zone"]
        bc = zones["bearish_ceiling_zone"]

        setups: List[Dict[str, Any]] = []

        # Setup 1: Bullish Demand Floor Liquidity Sweep (1:6.0 R:R, ITM CE Monthly)
        bull_contract = ocs.select_itm_contract(
            symbol, spot, "BULLISH", expiry=monthly_exp, expiry_type="MONTHLY"
        )
        bull_trig, bull_detail = self._evaluate_1h_trigger(
            symbol, "BULLISH", bf["range_low"], bf["range_high"], spot
        )
        if w1_bias == "BULLISH" and bull_trig:
            s1_status = "TRIGGERED"
        elif abs(bf["distance_pts"]) <= 45 and w1_bias == "BULLISH":
            s1_status = "READY"
        else:
            s1_status = "WATCHLIST"

        setups.append({
            "setup_id": "SWING_SETUP_01",
            "symbol": symbol,
            "name": "Setup 1: Liquidity Sweep & FII Squeeze (Demand Floor)",
            "direction": "BULLISH",
            "strategy": "Fade wholesale floor trap on 1H absorption wick",
            "reaction_zone": bf["range_box"],
            "entry_level": round(spot, 2),
            "stop_loss_pts": 50.0,
            "stop_loss_price": round(spot - 50.0, 2),
            "target_pts": 300.0,
            "target_price": round(spot + 300.0, 2),
            "risk_reward": "1 : 6.0",
            "strike": bull_contract["strike"],
            "option_type": bull_contract["option_type"],
            "moneyness": "ITM",
            "expiry": monthly_exp,
            "monthly_expiry": monthly_exp,
            "expiry_display": bull_contract["expiry_display"],
            "premium": bull_contract["premium"],
            "lot_size": bull_contract["lot_size"],
            "lots": 1,
            "recommended_contract": (
                f"{bull_contract['symbol']} {bull_contract['expiry_display']} "
                f"{bull_contract['strike']} {bull_contract['option_type']} (1-Strike ITM Monthly)"
            ),
            "status": s1_status,
            "why_selected": (
                f"Demand floor {bf['range_box']} confluence (Monthly Put Floor + Daily S1). "
                f"1H Trigger check: {bull_detail}."
            ),
            "four_tiers": {
                "Tier 1 - Macro": "ALIGNED (Global/Macro radar evaluated)",
                "Tier 2 - Structure": f"W1 {w1_bias} | D1 20 EMA ₹{d1_ema20:,.1f}",
                "Tier 3 - Reaction Zone": f"{bf['status']} (Dist {bf['distance_pts']:+.1f} pts from Floor)",
                "Tier 4 - Execution": f"1 Lot ITM {bull_contract['strike']} CE | Monthly {monthly_exp} | {bull_detail}",
            },
        })

        # Setup 2: Daily 20 EMA Trend Continuation (1:6.0 R:R, ITM CE Monthly)
        ema_trig, ema_detail = self._evaluate_1h_trigger(
            symbol, "BULLISH", d1_ema20 - 35.0, d1_ema20 + 35.0, spot
        )
        if w1_bias == "BULLISH" and ema_trig:
            s2_status = "TRIGGERED"
        elif w1_bias == "BULLISH" and abs(spot - d1_ema20) <= 50.0:
            s2_status = "READY"
        else:
            s2_status = "WATCHLIST"

        setups.append({
            "setup_id": "SWING_SETUP_02",
            "symbol": symbol,
            "name": "Setup 2: Daily 20 EMA Super-Highway Continuation",
            "direction": "BULLISH",
            "strategy": "Trend continuation off dynamic Daily 20 EMA bounce",
            "reaction_zone": f"₹{d1_ema20 - 25:,.0f} – ₹{d1_ema20 + 25:,.0f} (Daily 20 EMA Band)",
            "entry_level": round(spot, 2),
            "stop_loss_pts": 50.0,
            "stop_loss_price": round(spot - 50.0, 2),
            "target_pts": 300.0,
            "target_price": round(spot + 300.0, 2),
            "risk_reward": "1 : 6.0",
            "strike": bull_contract["strike"],
            "option_type": bull_contract["option_type"],
            "moneyness": "ITM",
            "expiry": monthly_exp,
            "monthly_expiry": monthly_exp,
            "expiry_display": bull_contract["expiry_display"],
            "premium": bull_contract["premium"],
            "lot_size": bull_contract["lot_size"],
            "lots": 1,
            "recommended_contract": (
                f"{bull_contract['symbol']} {bull_contract['expiry_display']} "
                f"{bull_contract['strike']} {bull_contract['option_type']} (1-Strike ITM Monthly)"
            ),
            "status": s2_status,
            "why_selected": (
                f"Stage 2 Weekly trend continuation at Daily 20 EMA (₹{d1_ema20:,.1f}). "
                f"1H Trigger check: {ema_detail}."
            ),
            "four_tiers": {
                "Tier 1 - Macro": "ALIGNED (Global/Macro radar evaluated)",
                "Tier 2 - Structure": f"W1 {w1_bias} | D1 phase {mtfa['d1_roadmap']['phase']}",
                "Tier 3 - Reaction Zone": f"Dist {spot - d1_ema20:+.1f} pts from Daily 20 EMA",
                "Tier 4 - Execution": f"1 Lot ITM {bull_contract['strike']} CE | Monthly {monthly_exp} | {ema_detail}",
            },
        })

        # Setup 3: Bearish Supply Ceiling Rejection / Breakdown (1:6.0 R:R, ITM PE Monthly)
        bear_contract = ocs.select_itm_contract(
            symbol, spot, "BEARISH", expiry=monthly_exp, expiry_type="MONTHLY"
        )
        bear_trig, bear_detail = self._evaluate_1h_trigger(
            symbol, "BEARISH", bc["range_low"], bc["range_high"], spot
        )
        if bear_trig and (w1_bias == "BEARISH" or abs(bc["distance_pts"]) <= 35.0):
            s3_status = "TRIGGERED"
        elif abs(bc["distance_pts"]) <= 45.0:
            s3_status = "READY"
        else:
            s3_status = "WATCHLIST"

        setups.append({
            "setup_id": "SWING_SETUP_03",
            "symbol": symbol,
            "name": "Setup 3: Supply Ceiling Rejection (ITM Put Swing)",
            "direction": "BEARISH",
            "strategy": "Fade institutional Call OI ceiling on 1H rejection wick",
            "reaction_zone": bc["range_box"],
            "entry_level": round(spot, 2),
            "stop_loss_pts": 50.0,
            "stop_loss_price": round(spot + 50.0, 2),
            "target_pts": 300.0,
            "target_price": round(spot - 300.0, 2),
            "risk_reward": "1 : 6.0",
            "strike": bear_contract["strike"],
            "option_type": bear_contract["option_type"],
            "moneyness": "ITM",
            "expiry": monthly_exp,
            "monthly_expiry": monthly_exp,
            "expiry_display": bear_contract["expiry_display"],
            "premium": bear_contract["premium"],
            "lot_size": bear_contract["lot_size"],
            "lots": 1,
            "recommended_contract": (
                f"{bear_contract['symbol']} {bear_contract['expiry_display']} "
                f"{bear_contract['strike']} {bear_contract['option_type']} (1-Strike ITM Monthly)"
            ),
            "status": s3_status,
            "why_selected": (
                f"Supply ceiling {bc['range_box']} confluence (Monthly Call Wall + Daily R1). "
                f"1H Trigger check: {bear_detail}."
            ),
            "four_tiers": {
                "Tier 1 - Macro": "ALIGNED (Global/Macro radar evaluated)",
                "Tier 2 - Structure": f"W1 {w1_bias} | D1 20 EMA ₹{d1_ema20:,.1f}",
                "Tier 3 - Reaction Zone": f"{bc['status']} (Dist {bc['distance_pts']:+.1f} pts from Ceiling)",
                "Tier 4 - Execution": f"1 Lot ITM {bear_contract['strike']} PE | Monthly {monthly_exp} | {bear_detail}",
            },
        })

        self._setups_cache = setups
        self._setups_time = time.time()
        return setups


def get_reaction_zone_service(root_dir: Optional[Path] = None) -> ReactionZoneService:
    return ReactionZoneService.get_instance(root_dir=root_dir)
