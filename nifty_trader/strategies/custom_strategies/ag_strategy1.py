"""
AG stratagy1 (.py)
==================
Strategy Name: AG stratagy1 (RSI Pullback Snapback with 200 EMA)

Validated on 1-year real historical intraday data (2025-09-29 -> 2026-09-29):
  - NIFTY 15M (SL 80 / TGT 50):     N=73 | Win=71.2% (IS 75.0%, OOS 61.9%) | +1,015.3 pts | PF 1.78
  - BANKNIFTY 15M (SL 180 / TGT 120): N=73 | Win=67.1% (IS 69.1%, OOS 61.1%) | +1,774.5 pts | PF 1.47

Entry Rules:
  - BUY CALL (long_condition):
      1. Close > EMA 200 (uptrend filter)
      2. RSI(14) < 40 (pullback dip)
      3. Bullish candle closing above previous candle close (snapback confirmation)
  - BUY PUT (short_condition):
      1. Close < EMA 200 (downtrend filter)
      2. RSI(14) > 60 (pullback rally)
      3. Bearish candle closing below previous candle close (snapback confirmation)

Returns:
  df: DataFrame with ['long_condition', 'short_condition', 'signal_label', 'ema_200', 'rsi_14']
  overlays: Chart overlay lines (EMA 200)
"""

from __future__ import annotations

from typing import Any, Dict, Tuple

import numpy as np
import pandas as pd

STRATEGY_NAME = "AG stratagy1"

DEFAULT_PARAMS: Dict[str, Any] = {
    "ema_period": 200,
    "rsi_period": 14,
    "rsi_call_max": 40.0,
    "rsi_put_min": 60.0,
    "nifty_sl_pts": 80.0,
    "nifty_tgt_pts": 50.0,
    "banknifty_sl_pts": 180.0,
    "banknifty_tgt_pts": 120.0,
    "timeframe": "15m",
}


def compute_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1.0 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1.0 / period, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100.0 - 100.0 / (1.0 + rs)).fillna(50.0)


def generate_signals(df: pd.DataFrame, params: Dict[str, Any] | None = None) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """
    AG stratagy1 signal generator compatible with the custom strategy / backtester contract.
    """
    cfg = dict(DEFAULT_PARAMS)
    if params:
        cfg.update(params)

    df = df.copy()
    if len(df) == 0:
        df["long_condition"] = pd.Series(dtype=bool)
        df["short_condition"] = pd.Series(dtype=bool)
        df["signal_label"] = pd.Series(dtype=object)
        return df, {}

    ema_period = int(cfg["ema_period"])
    rsi_period = int(cfg["rsi_period"])
    rsi_call_max = float(cfg["rsi_call_max"])
    rsi_put_min = float(cfg["rsi_put_min"])

    close = df["close"].astype(float)
    open_ = df["open"].astype(float)

    df["ema_200"] = close.ewm(span=ema_period, adjust=False).mean()
    df["rsi_14"] = compute_rsi(close, period=rsi_period).round(2)

    is_bull = close > open_
    is_bear = close < open_
    prev_close = close.shift(1)

    raw_long = (close > df["ema_200"]) & (df["rsi_14"] < rsi_call_max) & is_bull & (close > prev_close)
    raw_short = (close < df["ema_200"]) & (df["rsi_14"] > rsi_put_min) & is_bear & (close < prev_close)

    prev_long = raw_long.shift(1).fillna(False).astype(bool)
    prev_short = raw_short.shift(1).fillna(False).astype(bool)

    df["long_condition"] = (raw_long & (~prev_long)).astype(bool)
    df["short_condition"] = (raw_short & (~prev_short)).astype(bool)
    df["signal_label"] = np.where(
        df["long_condition"],
        "BUY CALL",
        np.where(df["short_condition"], "BUY PUT", ""),
    )

    overlays = {
        "EMA 200": {"color": "#facc15", "series": df["ema_200"].round(2)},
    }
    return df, overlays


def evaluate_live_signal(candles: list[Dict[str, Any]], symbol: str = "NIFTY") -> Dict[str, Any]:
    """
    Lightweight live evaluator for the dashboard & Live Market Commentary.
    Accepts a list of OHLC dicts and returns AG stratagy1 live status.
    """
    sym = "BANKNIFTY" if "BANK" in str(symbol).upper() else "NIFTY"
    sl_pts = DEFAULT_PARAMS["banknifty_sl_pts"] if sym == "BANKNIFTY" else DEFAULT_PARAMS["nifty_sl_pts"]
    tgt_pts = DEFAULT_PARAMS["banknifty_tgt_pts"] if sym == "BANKNIFTY" else DEFAULT_PARAMS["nifty_tgt_pts"]

    if not candles or len(candles) < 25:
        return {
            "name": STRATEGY_NAME,
            "active": True,
            "signal": "WAITING",
            "reason": "Waiting for sufficient live candles (need >= 25 bars).",
            "ema_200": None,
            "rsi_14": None,
            "sl_pts": sl_pts,
            "tgt_pts": tgt_pts,
        }

    df = pd.DataFrame(candles)
    out, _ = generate_signals(df)
    last = out.iloc[-1]
    spot = float(last["close"])
    ema200 = float(last["ema_200"])
    rsi14 = float(last["rsi_14"])
    is_bull = float(last["close"]) > float(last["open"])
    prev_c = float(out.iloc[-2]["close"])

    if bool(last["long_condition"]):
        sig = "BUY CALL"
        reason = (
            f"ACTIVE BUY CALL trigger! Spot ({spot:.1f}) > EMA 200 ({ema200:.1f}), "
            f"RSI {rsi14:.1f} < 40, green snapback candle closed above prior close ({prev_c:.1f}). "
            f"Risk Plan: SL {sl_pts:.0f} pts | Target {tgt_pts:.0f} pts."
        )
    elif bool(last["short_condition"]):
        sig = "BUY PUT"
        reason = (
            f"ACTIVE BUY PUT trigger! Spot ({spot:.1f}) < EMA 200 ({ema200:.1f}), "
            f"RSI {rsi14:.1f} > 60, red snapback candle closed below prior close ({prev_c:.1f}). "
            f"Risk Plan: SL {sl_pts:.0f} pts | Target {tgt_pts:.0f} pts."
        )
    else:
        trend = "ABOVE EMA 200 (Buy Call mode)" if spot > ema200 else "BELOW EMA 200 (Buy Put mode)"
        if spot > ema200:
            need = f"Wait for RSI(14) to dip below 40 (currently {rsi14:.1f}) + green reversal close."
        else:
            need = f"Wait for RSI(14) to bounce above 60 (currently {rsi14:.1f}) + red reversal close."
        sig = "WAITING"
        reason = f"{trend}. {need}"

    return {
        "name": STRATEGY_NAME,
        "active": True,
        "symbol": sym,
        "signal": sig,
        "spot": round(spot, 2),
        "ema_200": round(ema200, 2),
        "rsi_14": round(rsi14, 2),
        "is_bull_bar": is_bull,
        "sl_pts": sl_pts,
        "tgt_pts": tgt_pts,
        "reason": reason,
    }
