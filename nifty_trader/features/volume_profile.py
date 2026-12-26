"""
Volume Profile Tool & Institutional Market Profile Engine.

Computes horizontal price-level volume distributions from OHLCV candles:
- Point of Control (POC)
- Value Area High (VAH) & Value Area Low (VAL) via contiguous 70% expansion
- High Volume Nodes (HVN) & Low Volume Nodes (LVN)
- Buy / Sell volume split & delta per price bin
- Session VWAP & developing POC series
- Profile shape classification (P-shape, b-shape, D-shape, Double-Distribution)
- Pillar 2 location diagnostics (Above VAH, Inside VA, At POC, Below VAL)
- High-resolution dark-navy Matplotlib PNG chart renderer
- Standalone interactive HTML report exporter with hover tooltips

Supports:
- pandas DataFrame (open, high, low, close, volume[, time|timestamp])
- List of dicts
- List of NormalizedBar objects
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import html
import json
import math
from pathlib import Path
from typing import Any, Dict, Iterable, List, Literal, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

IST = timezone(timedelta(hours=5, minutes=30))

DistributionMethod = Literal["overlap", "typical"]


class VolumeProfileBin(BaseModel):
    """Single horizontal price bucket in a volume profile."""

    index: int
    price_low: float
    price_high: float
    price_mid: float
    total_volume: float = 0.0
    buy_volume: float = 0.0
    sell_volume: float = 0.0
    delta: float = 0.0
    pct_of_total: float = 0.0
    in_value_area: bool = False
    is_poc: bool = False


class VolumeNode(BaseModel):
    """Detected High Volume Node (HVN) or Low Volume Node (LVN)."""

    node_type: Literal["HVN", "LVN"]
    price: float
    price_low: float
    price_high: float
    volume: float
    pct_of_poc: float


class VolumeProfileResult(BaseModel):
    """Complete computed volume profile for a session or composite window."""

    symbol: str = "NIFTY"
    session_label: str = "SESSION"
    method: DistributionMethod = "overlap"
    value_area_pct: float = 0.70
    bars_count: int = 0
    total_volume: float = 0.0
    total_buy_volume: float = 0.0
    total_sell_volume: float = 0.0
    net_delta: float = 0.0
    price_low: float = 0.0
    price_high: float = 0.0
    bin_size: float = 0.0
    poc: float = 0.0
    poc_volume: float = 0.0
    vah: float = 0.0
    val: float = 0.0
    va_volume_pct: float = 0.0
    vwap: float = 0.0
    last_close: float = 0.0
    price_location: str = "UNKNOWN"
    distance_from_poc: float = 0.0
    profile_shape: str = "BALANCED"
    pillar2_bias: str = "NEUTRAL"
    bins: List[VolumeProfileBin] = Field(default_factory=list)
    hvn_nodes: List[VolumeNode] = Field(default_factory=list)
    lvn_nodes: List[VolumeNode] = Field(default_factory=list)
    developing_poc: List[float] = Field(default_factory=list)

    def to_flat_dict(self) -> Dict[str, Any]:
        """Return compact summary dictionary suitable for dashboards and reports."""
        return {
            "symbol": self.symbol,
            "session_label": self.session_label,
            "method": self.method,
            "bars_count": self.bars_count,
            "total_volume": round(self.total_volume, 2),
            "net_delta": round(self.net_delta, 2),
            "poc": self.poc,
            "vah": self.vah,
            "val": self.val,
            "va_volume_pct": round(self.va_volume_pct * 100.0, 2),
            "vwap": self.vwap,
            "last_close": self.last_close,
            "price_location": self.price_location,
            "distance_from_poc": self.distance_from_poc,
            "profile_shape": self.profile_shape,
            "pillar2_bias": self.pillar2_bias,
            "hvn_prices": [n.price for n in self.hvn_nodes],
            "lvn_prices": [n.price for n in self.lvn_nodes],
        }


def _normalize_bars_to_df(data: Union[pd.DataFrame, Sequence[Any]]) -> pd.DataFrame:
    """Convert DataFrame, list of dicts, or NormalizedBars into a clean OHLCV DataFrame."""
    if isinstance(data, pd.DataFrame):
        df = data.copy()
    else:
        rows: List[Dict[str, Any]] = []
        for item in data:
            if isinstance(item, dict):
                rows.append(dict(item))
            elif hasattr(item, "model_dump"):
                rows.append(item.model_dump())
            else:
                rows.append(
                    {
                        "timestamp": getattr(item, "timestamp", None),
                        "open": getattr(item, "open", 0.0),
                        "high": getattr(item, "high", 0.0),
                        "low": getattr(item, "low", 0.0),
                        "close": getattr(item, "close", 0.0),
                        "volume": getattr(item, "volume", 0.0),
                    }
                )
        df = pd.DataFrame(rows)

    if df.empty:
        return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume"])

    # Standardize column names case-insensitively
    rename_map: Dict[str, str] = {}
    for col in df.columns:
        low_c = str(col).strip().lower()
        if low_c in ("open", "o"):
            rename_map[col] = "open"
        elif low_c in ("high", "h"):
            rename_map[col] = "high"
        elif low_c in ("low", "l"):
            rename_map[col] = "low"
        elif low_c in ("close", "c"):
            rename_map[col] = "close"
        elif low_c in ("volume", "vol", "v"):
            rename_map[col] = "volume"
        elif low_c in ("timestamp", "time", "datetime", "date"):
            rename_map[col] = "timestamp"
    df = df.rename(columns=rename_map)

    for req in ("open", "high", "low", "close"):
        if req not in df.columns:
            raise ValueError(f"Missing required OHLC column: '{req}'")
        df[req] = pd.to_numeric(df[req], errors="coerce")

    if "volume" not in df.columns:
        df["volume"] = 0.0
    else:
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0).clip(lower=0.0)

    df = df.dropna(subset=["open", "high", "low", "close"]).copy()

    # Ensure high >= max(open, close) and low <= min(open, close)
    df["high"] = np.maximum(df["high"], np.maximum(df["open"], df["close"]))
    df["low"] = np.minimum(df["low"], np.minimum(df["open"], df["close"]))

    if "timestamp" in df.columns:
        ts = df["timestamp"]
        if pd.api.types.is_numeric_dtype(ts):
            unit = "ms" if ts.abs().median() > 1e12 else "s"
            df["timestamp"] = pd.to_datetime(ts, unit=unit, utc=True).dt.tz_convert(IST)
        else:
            parsed = pd.to_datetime(ts, errors="coerce", utc=False)
            if getattr(parsed.dt, "tz", None) is None:
                df["timestamp"] = parsed.dt.tz_localize(IST, ambiguous="NaT", nonexistent="shift_forward")
            else:
                df["timestamp"] = parsed.dt.tz_convert(IST)
        df = df.sort_values("timestamp").reset_index(drop=True)
    else:
        start = datetime(2026, 12, 26, 9, 15, tzinfo=IST)
        df["timestamp"] = [start + timedelta(minutes=5 * i) for i in range(len(df))]

    return df


def generate_demo_bars(
    symbol: str = "NIFTY",
    bars: int = 75,
    base_price: float = 24500.0,
    seed: int = 42,
) -> pd.DataFrame:
    """Generate deterministic intraday 5M OHLCV bars mimicking an Indian index session."""
    rng = np.random.default_rng(seed)
    scale = 1.0 if symbol.upper() == "NIFTY" else 2.2
    start = datetime(2026, 12, 26, 9, 15, tzinfo=IST)

    rows = []
    price = base_price
    for i in range(bars):
        # Create opening drive, midday balance around a POC zone, and late breakout
        if i < 12:
            drift = rng.normal(4.5 * scale, 9.0 * scale)
            vol_mult = rng.uniform(1.8, 3.0)
        elif i < 52:
            anchor = base_price + 45.0 * scale
            drift = (anchor - price) * 0.14 + rng.normal(0.0, 6.5 * scale)
            vol_mult = rng.uniform(0.9, 1.6)
        else:
            drift = rng.normal(3.2 * scale, 8.0 * scale)
            vol_mult = rng.uniform(1.4, 2.4)

        op = price
        cl = op + drift
        wick_up = abs(rng.normal(5.0 * scale, 3.0 * scale))
        wick_dn = abs(rng.normal(5.0 * scale, 3.0 * scale))
        hi = max(op, cl) + wick_up
        lo = min(op, cl) - wick_dn
        vol = float(int(rng.uniform(4500, 9500) * vol_mult))

        rows.append(
            {
                "timestamp": start + timedelta(minutes=5 * i),
                "open": round(op, 2),
                "high": round(hi, 2),
                "low": round(lo, 2),
                "close": round(cl, 2),
                "volume": vol,
            }
        )
        price = cl

    return pd.DataFrame(rows)


class VolumeProfileCalculator:
    """Computes institutional Volume Profile metrics, nodes, shapes, and visuals."""

    def __init__(
        self,
        num_bins: int = 32,
        tick_size: Optional[float] = None,
        value_area_pct: float = 0.70,
        method: DistributionMethod = "overlap",
        hvn_ratio: float = 0.65,
        lvn_ratio: float = 0.35,
    ):
        if num_bins < 4:
            raise ValueError(f"num_bins must be >= 4, got {num_bins}")
        if not (0.1 <= value_area_pct <= 0.99):
            raise ValueError(f"value_area_pct must be between 0.1 and 0.99, got {value_area_pct}")
        if tick_size is not None and tick_size <= 0:
            raise ValueError(f"tick_size must be > 0, got {tick_size}")

        self.num_bins = num_bins
        self.tick_size = tick_size
        self.value_area_pct = value_area_pct
        self.method = method
        self.hvn_ratio = hvn_ratio
        self.lvn_ratio = lvn_ratio

    def _build_edges(self, lo: float, hi: float) -> Tuple[np.ndarray, float]:
        if hi <= lo:
            step = self.tick_size if self.tick_size else 1.0
            edges = np.array([lo - step / 2.0, lo + step / 2.0], dtype=float)
            return edges, step

        if self.tick_size is not None:
            aligned_lo = math.floor(lo / self.tick_size) * self.tick_size
            aligned_hi = math.ceil(hi / self.tick_size) * self.tick_size
            n_bins = max(4, int(round((aligned_hi - aligned_lo) / self.tick_size)))
            # Cap extreme bin counts on huge ranges
            if n_bins > 200:
                step = (hi - lo) / 200.0
                edges = np.linspace(lo, hi, 201)
                return edges, step
            edges = np.linspace(aligned_lo, aligned_lo + n_bins * self.tick_size, n_bins + 1)
            return edges, float(self.tick_size)

        step = (hi - lo) / float(self.num_bins)
        edges = np.linspace(lo, hi, self.num_bins + 1)
        return edges, step

    @staticmethod
    def _estimate_buy_ratio(open_: float, high: float, low: float, close: float) -> float:
        """
        Estimate buy-side share of candle volume in [0, 1].
        Combines close location within range with directional bias.
        """
        rng = high - low
        if rng <= 1e-9:
            return 0.5 if close == open_ else (0.75 if close > open_ else 0.25)
        clv = (close - low) / rng
        dir_bonus = 0.15 if close > open_ else (-0.15 if close < open_ else 0.0)
        return float(np.clip(0.5 + (clv - 0.5) * 0.7 + dir_bonus, 0.1, 0.9))

    def _distribute_bar(
        self,
        op: float,
        hi: float,
        lo: float,
        cl: float,
        vol: float,
        edges: np.ndarray,
        total_hist: np.ndarray,
        buy_hist: np.ndarray,
        sell_hist: np.ndarray,
    ) -> None:
        n_bins = len(total_hist)
        buy_ratio = self._estimate_buy_ratio(op, hi, lo, cl)
        buy_vol = vol * buy_ratio
        sell_vol = vol - buy_vol

        if self.method == "typical" or hi <= lo + 1e-9:
            tp = (hi + lo + cl) / 3.0
            idx = int(np.searchsorted(edges, tp, side="right") - 1)
            idx = min(n_bins - 1, max(0, idx))
            total_hist[idx] += vol
            buy_hist[idx] += buy_vol
            sell_hist[idx] += sell_vol
            return

        # Overlap distribution: allocate volume proportionally across overlapped bins
        start_i = max(0, int(np.searchsorted(edges, lo, side="right") - 1))
        end_i = min(n_bins - 1, int(np.searchsorted(edges, hi, side="left")))
        bar_span = hi - lo

        weights = np.zeros(end_i - start_i + 1, dtype=float)
        for offset, idx in enumerate(range(start_i, end_i + 1)):
            ov_lo = max(lo, edges[idx])
            ov_hi = min(hi, edges[idx + 1])
            if ov_hi > ov_lo:
                weights[offset] = (ov_hi - ov_lo) / bar_span

        w_sum = weights.sum()
        if w_sum <= 0:
            tp = (hi + lo + cl) / 3.0
            idx = min(n_bins - 1, max(0, int(np.searchsorted(edges, tp, side="right") - 1)))
            total_hist[idx] += vol
            buy_hist[idx] += buy_vol
            sell_hist[idx] += sell_vol
            return

        norm_w = weights / w_sum
        for offset, idx in enumerate(range(start_i, end_i + 1)):
            w = norm_w[offset]
            if w > 0:
                total_hist[idx] += vol * w
                buy_hist[idx] += buy_vol * w
                sell_hist[idx] += sell_vol * w

    def _compute_value_area(
        self, total_hist: np.ndarray, poc_idx: int
    ) -> Tuple[int, int, float]:
        total_vol = float(total_hist.sum())
        if total_vol <= 0:
            return poc_idx, poc_idx, 0.0

        target = total_vol * self.value_area_pct
        covered = float(total_hist[poc_idx])
        low_i = poc_idx
        high_i = poc_idx
        n_bins = len(total_hist)

        while covered < target and (low_i > 0 or high_i < n_bins - 1):
            up_v = float(total_hist[high_i + 1]) if high_i + 1 < n_bins else -1.0
            dn_v = float(total_hist[low_i - 1]) if low_i - 1 >= 0 else -1.0
            if up_v >= dn_v:
                high_i += 1
                covered += max(0.0, up_v)
            else:
                low_i -= 1
                covered += max(0.0, dn_v)

        return low_i, high_i, covered / total_vol

    def _detect_nodes(
        self, total_hist: np.ndarray, edges: np.ndarray
    ) -> Tuple[List[VolumeNode], List[VolumeNode]]:
        n_bins = len(total_hist)
        poc_vol = float(total_hist.max()) if n_bins else 0.0
        if poc_vol <= 0 or n_bins < 3:
            return [], []

        hvns: List[VolumeNode] = []
        lvns: List[VolumeNode] = []

        for i in range(n_bins):
            v = float(total_hist[i])
            left = float(total_hist[i - 1]) if i > 0 else 0.0
            right = float(total_hist[i + 1]) if i < n_bins - 1 else 0.0
            mid = round((edges[i] + edges[i + 1]) / 2.0, 2)
            ratio = v / poc_vol

            if v >= left and v >= right and ratio >= self.hvn_ratio:
                hvns.append(
                    VolumeNode(
                        node_type="HVN",
                        price=mid,
                        price_low=round(float(edges[i]), 2),
                        price_high=round(float(edges[i + 1]), 2),
                        volume=round(v, 2),
                        pct_of_poc=round(ratio * 100.0, 1),
                    )
                )
            elif 0 < i < n_bins - 1 and v <= left and v <= right and ratio <= self.lvn_ratio:
                lvns.append(
                    VolumeNode(
                        node_type="LVN",
                        price=mid,
                        price_low=round(float(edges[i]), 2),
                        price_high=round(float(edges[i + 1]), 2),
                        volume=round(v, 2),
                        pct_of_poc=round(ratio * 100.0, 1),
                    )
                )

        hvns.sort(key=lambda n: n.volume, reverse=True)
        lvns.sort(key=lambda n: n.volume)
        return hvns[:5], lvns[:5]

    @staticmethod
    def _classify_shape(poc_idx: int, n_bins: int, hvns: List[VolumeNode]) -> str:
        if n_bins < 4:
            return "BALANCED"
        pos = poc_idx / float(n_bins - 1)
        if len(hvns) >= 2:
            top_two_sep = abs(hvns[0].price - hvns[1].price)
            if top_two_sep > 0 and n_bins >= 10:
                p_low = hvns[0].price_low
                p_high = hvns[1].price_high
                if abs(p_high - p_low) > 0:
                    # True double distribution only if strong nodes are well separated
                    if hvns[1].pct_of_poc >= 75.0:
                        return "DOUBLE_DISTRIBUTION"
        if pos >= 0.65:
            return "P_SHAPE"
        if pos <= 0.35:
            return "b_SHAPE"
        return "D_SHAPE"

    @staticmethod
    def _classify_location(last_close: float, poc: float, vah: float, val: float, step: float) -> Tuple[str, str]:
        poc_tol = max(step * 0.5, 1e-6)
        if last_close > vah:
            return "ABOVE_VAH", "BULLISH_VALUE_ACCEPTANCE"
        if last_close < val:
            return "BELOW_VAL", "BEARISH_VALUE_ACCEPTANCE"
        if abs(last_close - poc) <= poc_tol:
            return "AT_POC", "NEUTRAL_AT_FAIR_VALUE"
        if last_close > poc:
            return "INSIDE_VA_ABOVE_POC", "BULLISH_ABOVE_POC"
        return "INSIDE_VA_BELOW_POC", "BEARISH_BELOW_POC"

    def compute(
        self,
        data: Union[pd.DataFrame, Sequence[Any]],
        symbol: str = "NIFTY",
        session_label: str = "SESSION",
    ) -> VolumeProfileResult:
        """Compute full Volume Profile for the supplied OHLCV bars."""
        df = _normalize_bars_to_df(data)
        if df.empty:
            return VolumeProfileResult(symbol=symbol, session_label=session_label, method=self.method)

        lo = float(df["low"].min())
        hi = float(df["high"].max())
        edges, step = self._build_edges(lo, hi)
        n_bins = len(edges) - 1

        total_hist = np.zeros(n_bins, dtype=float)
        buy_hist = np.zeros(n_bins, dtype=float)
        sell_hist = np.zeros(n_bins, dtype=float)

        # Fallback to candle range if all volumes are zero
        raw_vol_sum = float(df["volume"].sum())
        use_range_weight = raw_vol_sum <= 0

        developing_poc: List[float] = []
        cum_pv = 0.0
        cum_vol = 0.0

        for row in df.itertuples(index=False):
            op = float(row.open)
            r_hi = float(row.high)
            r_lo = float(row.low)
            cl = float(row.close)
            vol = float(row.volume) if not use_range_weight else max(1.0, r_hi - r_lo)

            tp = (r_hi + r_lo + cl) / 3.0
            cum_pv += tp * vol
            cum_vol += vol

            self._distribute_bar(op, r_hi, r_lo, cl, vol, edges, total_hist, buy_hist, sell_hist)
            cur_poc_idx = int(np.argmax(total_hist))
            developing_poc.append(round((edges[cur_poc_idx] + edges[cur_poc_idx + 1]) / 2.0, 2))

        poc_idx = int(np.argmax(total_hist))
        poc = float((edges[poc_idx] + edges[poc_idx + 1]) / 2.0)
        poc_vol = float(total_hist[poc_idx])

        low_i, high_i, va_cov = self._compute_value_area(total_hist, poc_idx)
        val = float(edges[low_i])
        vah = float(edges[high_i + 1])
        vwap = (cum_pv / cum_vol) if cum_vol > 0 else poc

        total_vol = float(total_hist.sum())
        total_buy = float(buy_hist.sum())
        total_sell = float(sell_hist.sum())
        last_close = float(df["close"].iloc[-1])

        bins: List[VolumeProfileBin] = []
        for i in range(n_bins):
            t_v = float(total_hist[i])
            b_v = float(buy_hist[i])
            s_v = float(sell_hist[i])
            bins.append(
                VolumeProfileBin(
                    index=i,
                    price_low=round(float(edges[i]), 2),
                    price_high=round(float(edges[i + 1]), 2),
                    price_mid=round((float(edges[i]) + float(edges[i + 1])) / 2.0, 2),
                    total_volume=round(t_v, 2),
                    buy_volume=round(b_v, 2),
                    sell_volume=round(s_v, 2),
                    delta=round(b_v - s_v, 2),
                    pct_of_total=round((t_v / total_vol * 100.0) if total_vol > 0 else 0.0, 2),
                    in_value_area=(low_i <= i <= high_i),
                    is_poc=(i == poc_idx),
                )
            )

        hvns, lvns = self._detect_nodes(total_hist, edges)
        shape = self._classify_shape(poc_idx, n_bins, hvns)
        location, bias = self._classify_location(last_close, poc, vah, val, step)

        return VolumeProfileResult(
            symbol=symbol.upper(),
            session_label=session_label,
            method=self.method,
            value_area_pct=self.value_area_pct,
            bars_count=len(df),
            total_volume=round(total_vol, 2),
            total_buy_volume=round(total_buy, 2),
            total_sell_volume=round(total_sell, 2),
            net_delta=round(total_buy - total_sell, 2),
            price_low=round(float(edges[0]), 2),
            price_high=round(float(edges[-1]), 2),
            bin_size=round(step, 4),
            poc=round(poc, 2),
            poc_volume=round(poc_vol, 2),
            vah=round(vah, 2),
            val=round(val, 2),
            va_volume_pct=round(va_cov, 4),
            vwap=round(vwap, 2),
            last_close=round(last_close, 2),
            price_location=location,
            distance_from_poc=round(last_close - poc, 2),
            profile_shape=shape,
            pillar2_bias=bias,
            bins=bins,
            hvn_nodes=hvns,
            lvn_nodes=lvns,
            developing_poc=developing_poc,
        )

    def compute_by_session(
        self,
        data: Union[pd.DataFrame, Sequence[Any]],
        symbol: str = "NIFTY",
    ) -> Dict[str, VolumeProfileResult]:
        """Compute one VolumeProfileResult per IST trading day."""
        df = _normalize_bars_to_df(data)
        if df.empty:
            return {}
        df["_session"] = df["timestamp"].dt.strftime("%Y-%m-%d")
        results: Dict[str, VolumeProfileResult] = {}
        for day, group in df.groupby("_session", sort=True):
            results[str(day)] = self.compute(
                group.drop(columns=["_session"]),
                symbol=symbol,
                session_label=str(day),
            )
        return results

    def plot_volume_profile(
        self,
        data: Union[pd.DataFrame, Sequence[Any]],
        result: VolumeProfileResult,
        output_path: Union[str, Path],
        title: Optional[str] = None,
        show_delta: bool = True,
        show_developing_poc: bool = True,
    ) -> Path:
        """Render a high-resolution dark-navy candlestick + Volume Profile PNG chart."""
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.gridspec import GridSpec
        from matplotlib.patches import Rectangle

        df = _normalize_bars_to_df(data)
        out_path = Path(output_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        bg = "#0b1220"
        panel_bg = "#111b2e"
        grid_col = "#1f2d47"
        text_col = "#e2e8f0"
        muted_col = "#94a3b8"
        bull_col = "#22c55e"
        bear_col = "#ef4444"
        poc_col = "#f59e0b"
        va_col = "#38bdf8"
        vwap_col = "#a855f7"

        fig = plt.figure(figsize=(14, 8), facecolor=bg)
        gs = GridSpec(
            2,
            2,
            width_ratios=[3.6, 1.35],
            height_ratios=[3.2, 1.0],
            wspace=0.04,
            hspace=0.08,
            figure=fig,
        )

        ax_price = fig.add_subplot(gs[0, 0], facecolor=panel_bg)
        ax_vp = fig.add_subplot(gs[0, 1], sharey=ax_price, facecolor=panel_bg)
        ax_vol = fig.add_subplot(gs[1, 0], sharex=ax_price, facecolor=panel_bg)
        ax_info = fig.add_subplot(gs[1, 1], facecolor=panel_bg)

        # 1) Candlestick chart
        xs = np.arange(len(df))
        for i, row in enumerate(df.itertuples(index=False)):
            op, hi, lo, cl = float(row.open), float(row.high), float(row.low), float(row.close)
            col = bull_col if cl >= op else bear_col
            ax_price.plot([i, i], [lo, hi], color=col, linewidth=1.0, zorder=2)
            body_lo = min(op, cl)
            body_h = max(abs(cl - op), (result.price_high - result.price_low) * 0.0025 or 0.5)
            ax_price.add_patch(
                Rectangle((i - 0.34, body_lo), 0.68, body_h, facecolor=col, edgecolor=col, linewidth=0.5, zorder=3)
            )
            ax_vol.bar(i, float(row.volume), width=0.68, color=col, alpha=0.72)

        # Value area shading on price chart
        if result.vah > result.val:
            ax_price.axhspan(result.val, result.vah, color=va_col, alpha=0.07, zorder=1)
        ax_price.axhline(result.poc, color=poc_col, linestyle="-", linewidth=1.7, label=f"POC {result.poc:,.2f}", zorder=4)
        ax_price.axhline(result.vah, color=va_col, linestyle="--", linewidth=1.2, label=f"VAH {result.vah:,.2f}", zorder=4)
        ax_price.axhline(result.val, color=va_col, linestyle="--", linewidth=1.2, label=f"VAL {result.val:,.2f}", zorder=4)
        ax_price.axhline(result.vwap, color=vwap_col, linestyle=":", linewidth=1.4, label=f"VWAP {result.vwap:,.2f}", zorder=4)

        if show_developing_poc and len(result.developing_poc) == len(df):
            ax_price.plot(xs, result.developing_poc, color="#fbbf24", linestyle="-.", linewidth=1.0, alpha=0.75, label="Dev POC")

        # 2) Horizontal Volume Profile histogram
        bin_h = result.bin_size * 0.90 if result.bin_size > 0 else 1.0
        for b in result.bins:
            if show_delta:
                b_col = "#16a34a" if b.in_value_area else "#1e3a5f"
                s_col = "#dc2626" if b.in_value_area else "#334155"
                if b.is_poc:
                    b_col = poc_col
                    s_col = "#d97706"
                ax_vp.barh(b.price_mid, b.buy_volume, height=bin_h, color=b_col, alpha=0.88, edgecolor="none")
                ax_vp.barh(b.price_mid, b.sell_volume, left=b.buy_volume, height=bin_h, color=s_col, alpha=0.88, edgecolor="none")
            else:
                col = poc_col if b.is_poc else (va_col if b.in_value_area else "#475569")
                ax_vp.barh(b.price_mid, b.total_volume, height=bin_h, color=col, alpha=0.88, edgecolor="none")

        ax_vp.axhline(result.poc, color=poc_col, linestyle="-", linewidth=1.5)
        ax_vp.axhline(result.vah, color=va_col, linestyle="--", linewidth=1.1)
        ax_vp.axhline(result.val, color=va_col, linestyle="--", linewidth=1.1)

        # Mark LVN pockets subtly
        for lvn in result.lvn_nodes[:2]:
            ax_vp.axhline(lvn.price, color="#f43f5e", linestyle=":", linewidth=0.9, alpha=0.65)

        # Formatting
        chart_title = title or (
            f"{result.symbol} — Volume Profile ({result.session_label}) | "
            f"POC {result.poc:,.2f} | VA {result.val:,.2f} – {result.vah:,.2f} | {result.profile_shape}"
        )
        fig.suptitle(chart_title, color=text_col, fontsize=13, fontweight="bold", y=0.96)

        ax_price.legend(loc="upper left", facecolor="#0f172a", edgecolor=grid_col, labelcolor=text_col, fontsize=8.5, ncol=3)
        ax_price.grid(True, color=grid_col, linewidth=0.5, alpha=0.7)
        ax_vp.grid(True, axis="x", color=grid_col, linewidth=0.5, alpha=0.5)
        ax_vol.grid(True, color=grid_col, linewidth=0.5, alpha=0.5)

        ax_price.tick_params(colors=muted_col, labelsize=8.5, labelbottom=False)
        ax_vp.tick_params(colors=muted_col, labelsize=8, labelleft=False)
        ax_vol.tick_params(colors=muted_col, labelsize=8)
        ax_vp.set_xlabel("Volume (Buy / Sell)", color=muted_col, fontsize=8.5)
        ax_vol.set_ylabel("Bar Vol", color=muted_col, fontsize=8.5)

        # Time ticks on bottom-left axis
        if len(df) > 0:
            step_t = max(1, len(df) // 8)
            tick_idx = list(range(0, len(df), step_t))
            tick_labels = [df["timestamp"].iloc[i].strftime("%H:%M") for i in tick_idx]
            ax_vol.set_xticks(tick_idx)
            ax_vol.set_xticklabels(tick_labels, rotation=0)

        for ax in (ax_price, ax_vp, ax_vol, ax_info):
            for spine in ax.spines.values():
                spine.set_color(grid_col)

        # Summary telemetry panel in bottom-right
        ax_info.set_xticks([])
        ax_info.set_yticks([])
        delta_sign = "+" if result.net_delta >= 0 else ""
        summary_lines = [
            ("SPOT", f"{result.last_close:,.2f}"),
            ("POC", f"{result.poc:,.2f}"),
            ("VAH / VAL", f"{result.vah:,.2f} / {result.val:,.2f}"),
            ("VWAP", f"{result.vwap:,.2f}"),
            ("SHAPE", result.profile_shape),
            ("LOCATION", result.price_location),
            ("NET DELTA", f"{delta_sign}{result.net_delta:,.0f}"),
            ("VA COVER", f"{result.va_volume_pct * 100:.1f}%"),
        ]
        y_pos = 0.88
        for k, v in summary_lines:
            ax_info.text(0.06, y_pos, k, transform=ax_info.transAxes, color=muted_col, fontsize=7.8, fontweight="bold")
            ax_info.text(0.94, y_pos, v, transform=ax_info.transAxes, color=text_col, fontsize=8.0, ha="right", fontweight="bold")
            y_pos -= 0.11

        fig.savefig(out_path, dpi=150, bbox_inches="tight", facecolor=bg)
        plt.close(fig)
        return out_path

    def export_html_report(
        self,
        result: VolumeProfileResult,
        output_path: Union[str, Path],
        title: Optional[str] = None,
    ) -> Path:
        """Export a standalone interactive dark-navy HTML Volume Profile report."""
        out_path = Path(output_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        page_title = html.escape(title or f"{result.symbol} Volume Profile — {result.session_label}")
        bins_json = json.dumps([b.model_dump() for b in reversed(result.bins)])
        max_vol = max((b.total_volume for b in result.bins), default=1.0) or 1.0
        delta_sign = "+" if result.net_delta >= 0 else ""
        delta_color = "#22c55e" if result.net_delta >= 0 else "#ef4444"

        hvn_rows = "".join(
            f"<tr><td><span class='badge hvn'>HVN</span></td><td>{n.price:,.2f}</td>"
            f"<td>{n.price_low:,.2f} – {n.price_high:,.2f}</td><td>{n.volume:,.0f}</td><td>{n.pct_of_poc:.1f}%</td></tr>"
            for n in result.hvn_nodes
        ) or "<tr><td colspan='5' style='color:#94a3b8'>None detected</td></tr>"

        lvn_rows = "".join(
            f"<tr><td><span class='badge lvn'>LVN</span></td><td>{n.price:,.2f}</td>"
            f"<td>{n.price_low:,.2f} – {n.price_high:,.2f}</td><td>{n.volume:,.0f}</td><td>{n.pct_of_poc:.1f}%</td></tr>"
            for n in result.lvn_nodes
        ) or "<tr><td colspan='5' style='color:#94a3b8'>None detected</td></tr>"

        html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{page_title}</title>
<style>
  body {{ margin:0; padding:24px; background:#0b1220; color:#e2e8f0; font-family:Inter,Segoe UI,Arial,sans-serif; }}
  .wrap {{ max-width:1180px; margin:0 auto; }}
  .header {{ display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; margin-bottom:18px; }}
  h1 {{ margin:0; font-size:20px; color:#f8fafc; }}
  .sub {{ color:#94a3b8; font-size:13px; }}
  .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px; margin-bottom:18px; }}
  .card {{ background:#111b2e; border:1px solid #1f2d47; border-radius:10px; padding:12px 14px; }}
  .card .k {{ font-size:11px; color:#94a3b8; text-transform:uppercase; letter-spacing:.05em; }}
  .card .v {{ font-size:17px; font-weight:700; margin-top:4px; }}
  .panel {{ background:#111b2e; border:1px solid #1f2d47; border-radius:12px; padding:16px; margin-bottom:18px; }}
  .profile-row {{ display:grid; grid-template-columns:92px 1fr 110px; align-items:center; gap:8px; margin:2px 0; font-size:12px; }}
  .profile-row:hover {{ background:rgba(56,189,248,0.08); border-radius:4px; }}
  .bar-track {{ height:14px; background:#0f172a; border-radius:3px; overflow:hidden; display:flex; }}
  .bar-buy {{ height:100%; background:#16a34a; }}
  .bar-sell {{ height:100%; background:#dc2626; }}
  .bar-poc {{ background:#f59e0b !important; }}
  .bar-va {{ opacity:0.95; }}
  .bar-out {{ opacity:0.42; }}
  .tag {{ font-size:10px; padding:1px 5px; border-radius:4px; margin-left:4px; font-weight:700; }}
  .tag-poc {{ background:rgba(245,158,11,.2); color:#fbbf24; }}
  .tag-va {{ background:rgba(56,189,248,.16); color:#38bdf8; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ padding:8px 10px; border-bottom:1px solid #1f2d47; text-align:left; }}
  th {{ color:#94a3b8; font-size:11px; text-transform:uppercase; }}
  .badge {{ padding:2px 8px; border-radius:999px; font-size:11px; font-weight:700; }}
  .hvn {{ background:rgba(34,197,94,.18); color:#4ade80; }}
  .lvn {{ background:rgba(244,63,94,.18); color:#fb7185; }}
  #tooltip {{ position:fixed; display:none; background:#0f172a; border:1px solid #38bdf8; border-radius:8px; padding:8px 10px; font-size:12px; pointer-events:none; box-shadow:0 8px 24px rgba(0,0,0,.45); }}
</style>
</head>
<body>
<div class="wrap">
  <div class="header">
    <div>
      <h1>{page_title}</h1>
      <div class="sub">Method: {result.method} · Bars: {result.bars_count} · Shape: {result.profile_shape} · Pillar 2: {result.pillar2_bias}</div>
    </div>
    <div class="sub">Total Volume: <strong>{result.total_volume:,.0f}</strong></div>
  </div>
  <div class="cards">
    <div class="card"><div class="k">Spot / Close</div><div class="v">{result.last_close:,.2f}</div></div>
    <div class="card"><div class="k">POC</div><div class="v" style="color:#fbbf24">{result.poc:,.2f}</div></div>
    <div class="card"><div class="k">VAH</div><div class="v" style="color:#38bdf8">{result.vah:,.2f}</div></div>
    <div class="card"><div class="k">VAL</div><div class="v" style="color:#38bdf8">{result.val:,.2f}</div></div>
    <div class="card"><div class="k">VWAP</div><div class="v" style="color:#c084fc">{result.vwap:,.2f}</div></div>
    <div class="card"><div class="k">Net Delta</div><div class="v" style="color:{delta_color}">{delta_sign}{result.net_delta:,.0f}</div></div>
  </div>
  <div class="panel">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
      <strong>Horizontal Volume Distribution (Buy / Sell Split)</strong>
      <span class="sub">Hover any level for exact Buy, Sell & Delta breakdown</span>
    </div>
    <div id="histogram"></div>
  </div>
  <div class="panel">
    <strong>Key Structural Nodes (HVN / LVN)</strong>
    <table style="margin-top:10px;">
      <thead><tr><th>Type</th><th>Price</th><th>Range</th><th>Volume</th><th>% of POC</th></tr></thead>
      <tbody>{hvn_rows}{lvn_rows}</tbody>
    </table>
  </div>
</div>
<div id="tooltip"></div>
<script>
const bins = {bins_json};
const maxVol = {max_vol};
const hist = document.getElementById('histogram');
const tip = document.getElementById('tooltip');

bins.forEach(b => {{
  const row = document.createElement('div');
  row.className = 'profile-row';
  const buyPct = (b.buy_volume / maxVol) * 100;
  const sellPct = (b.sell_volume / maxVol) * 100;
  const cls = b.in_value_area ? 'bar-va' : 'bar-out';
  const pocCls = b.is_poc ? 'bar-poc' : '';
  const tag = b.is_poc ? '<span class="tag tag-poc">POC</span>' : (b.in_value_area ? '<span class="tag tag-va">VA</span>' : '');
  row.innerHTML = `
    <div>${{b.price_mid.toFixed(2)}}</div>
    <div class="bar-track">
      <div class="bar-buy ${{cls}} ${{pocCls}}" style="width:${{buyPct.toFixed(2)}}%"></div>
      <div class="bar-sell ${{cls}} ${{pocCls}}" style="width:${{sellPct.toFixed(2)}}%"></div>
    </div>
    <div style="text-align:right">${{Math.round(b.total_volume).toLocaleString()}}${{tag}}</div>
  `;
  row.addEventListener('mousemove', e => {{
    tip.style.display = 'block';
    tip.style.left = (e.clientX + 14) + 'px';
    tip.style.top = (e.clientY + 14) + 'px';
    tip.innerHTML = `
      <strong>${{b.price_low.toFixed(2)}} – ${{b.price_high.toFixed(2)}}</strong><br/>
      Total: ${{Math.round(b.total_volume).toLocaleString()}} (${{b.pct_of_total.toFixed(2)}}%)<br/>
      Buy: <span style="color:#4ade80">${{Math.round(b.buy_volume).toLocaleString()}}</span> ·
      Sell: <span style="color:#f87171">${{Math.round(b.sell_volume).toLocaleString()}}</span><br/>
      Delta: ${{Math.round(b.delta).toLocaleString()}}
    `;
  }});
  row.addEventListener('mouseleave', () => {{ tip.style.display = 'none'; }});
  hist.appendChild(row);
}});
</script>
</body>
</html>
"""
        out_path.write_text(html_doc, encoding="utf-8")
        return out_path
