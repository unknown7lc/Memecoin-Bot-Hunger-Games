"""Lightweight pure-Python technical indicators & strategy signal evaluator."""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from config import PARABOLIC_PUMP_PCT_15M


def ema(values: List[float], period: int) -> List[float]:
    if not values or period <= 1:
        return list(values)
    k = 2.0 / (period + 1)
    out = [values[0]]
    for val in values[1:]:
        out.append(val * k + out[-1] * (1.0 - k))
    return out


def rsi(closes: List[float], period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    gains = 0.0
    losses = 0.0
    for i in range(-period, 0):
        diff = closes[i] - closes[i - 1]
        if diff >= 0:
            gains += diff
        else:
            losses -= diff
    avg_gain = gains / period
    avg_loss = losses / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def bollinger_bands(closes: List[float], period: int = 20, std_mult: float = 2.0) -> Tuple[float, float, float]:
    if len(closes) < period:
        last = closes[-1] if closes else 0.0
        return last, last, last
    window = closes[-period:]
    mean = sum(window) / period
    var = sum((x - mean) ** 2 for x in window) / period
    std = math.sqrt(var)
    return mean - std_mult * std, mean, mean + std_mult * std


def aggregate_3m_candles(candles_1m: List[Dict[str, float]]) -> List[Dict[str, float]]:
    """Group 1m candles into 3m OHLCV bars cleanly."""
    out: List[Dict[str, float]] = []
    for i in range(0, len(candles_1m) - 2, 3):
        grp = candles_1m[i : i + 3]
        out.append(
            {
                "t": grp[0]["t"],
                "o": grp[0]["o"],
                "h": max(c["h"] for c in grp),
                "l": min(c["l"] for c in grp),
                "c": grp[-1]["c"],
                "v": sum(c["v"] for c in grp),
            }
        )
    return out


def _apply_direction_bias(signal: Optional[str], bias: str) -> Optional[str]:
    # Every bot supports BOTH LONG and SHORT; bias only prioritizes signals or filters weak ones.
    return signal


def evaluate_strategy_signal(
    bot: Dict[str, Any],
    candles_1m: List[Dict[str, float]],
    candles_5m: List[Dict[str, float]],
    market_ctx: Dict[str, Any],
) -> Tuple[Optional[str], str]:
    """Evaluate a bot's JSON strategy against live candles and anti-pump-and-dump filters.

    Returns (side: 'LONG' | 'SHORT' | None, reason: str).
    """
    tf = bot.get("timeframe", "1m")
    if tf == "1m":
        candles = candles_1m
    elif tf == "3m":
        candles = aggregate_3m_candles(candles_1m)
    else:
        candles = candles_5m

    if len(candles) < 25:
        return None, "INSUFFICIENT_CANDLES"

    closes = [c["c"] for c in candles]
    highs = [c["h"] for c in candles]
    lows = [c["l"] for c in candles]
    vols = [c["v"] for c in candles]
    last_close = closes[-1]
    prev_close = closes[-2]
    params = bot.get("params", {})
    archetype = bot["archetype"]
    bias = bot.get("direction_bias", "both")

    signal: Optional[str] = None
    reason = "NO_SIGNAL"

    if archetype == "momentum_breakout":
        lb = min(len(candles) - 2, max(4, int(params.get("lookback_bars", 10))))
        buf = float(params.get("breakout_buffer_pct", 0.15)) / 100.0
        min_vol_ratio = float(params.get("min_vol_ratio", 1.3))
        recent_high = max(highs[-lb - 1 : -1])
        recent_low = min(lows[-lb - 1 : -1])
        avg_vol = max(1e-9, sum(vols[-lb - 1 : -1]) / lb)
        vol_ok = vols[-1] >= avg_vol * min_vol_ratio
        if vol_ok and last_close > recent_high * (1.0 + buf):
            signal, reason = "LONG", "MOMENTUM_BREAKOUT_UP"
        elif vol_ok and last_close < recent_low * (1.0 - buf):
            signal, reason = "SHORT", "MOMENTUM_BREAKOUT_DOWN"

    elif archetype == "rsi_bollinger_reversion":
        rsi_val = rsi(closes, int(params.get("rsi_period", 14)))
        low_b, _, high_b = bollinger_bands(
            closes, int(params.get("bb_period", 20)), float(params.get("bb_std", 2.0))
        )
        oversold = float(params.get("rsi_oversold", 30))
        overbought = float(params.get("rsi_overbought", 70))
        if rsi_val <= oversold and last_close <= low_b * 1.002:
            signal, reason = "LONG", f"RSI_BB_OVERSOLD ({rsi_val:.1f})"
        elif rsi_val >= overbought and last_close >= high_b * 0.998:
            signal, reason = "SHORT", f"RSI_BB_OVERBOUGHT ({rsi_val:.1f})"

    elif archetype == "volatility_volume_spike":
        win = min(len(candles) - 2, max(5, int(params.get("vol_window", 12))))
        avg_vol = max(1e-9, sum(vols[-win - 1 : -1]) / win)
        mult = float(params.get("vol_spike_mult", 2.0))
        min_move = float(params.get("min_candle_move_pct", 0.4))
        move_pct = ((last_close - prev_close) / max(1e-9, prev_close)) * 100.0
        if vols[-1] >= avg_vol * mult and abs(move_pct) >= min_move:
            fade = bool(params.get("fade_extreme_wick", False))
            if move_pct > 0:
                signal = "SHORT" if fade else "LONG"
            else:
                signal = "LONG" if fade else "SHORT"
            reason = f"VOL_SPIKE_{'FADE' if fade else 'CHASE'} ({move_pct:+.2f}%)"

    elif archetype == "ema_crossover_trend":
        fast_p = int(params.get("ema_fast", 5))
        slow_p = int(params.get("ema_slow", 15))
        confirm = float(params.get("trend_confirm_pct", 0.05)) / 100.0
        fast_series = ema(closes, fast_p)
        slow_series = ema(closes, slow_p)
        if fast_series[-2] <= slow_series[-2] and fast_series[-1] > slow_series[-1] * (1.0 + confirm):
            signal, reason = "LONG", f"EMA_BULL_CROSS ({fast_p}/{slow_p})"
        elif fast_series[-2] >= slow_series[-2] and fast_series[-1] < slow_series[-1] * (1.0 - confirm):
            signal, reason = "SHORT", f"EMA_BEAR_CROSS ({fast_p}/{slow_p})"

    elif archetype == "funding_liquidation_fade":
        funding = float(market_ctx.get("funding_rate", 0.0))
        thresh = float(params.get("funding_threshold", 0.00004))
        wick_pct = float(params.get("wick_reversion_pct", 0.8))
        rsi_filter = float(params.get("rsi_filter", 65))
        rsi_val = rsi(closes, 14)
        bar_move = ((last_close - candles[-1]["o"]) / max(1e-9, candles[-1]["o"])) * 100.0
        if (funding >= thresh or bar_move >= wick_pct) and rsi_val >= rsi_filter:
            signal, reason = "SHORT", f"CROWDED_LONG_FADE (RSI {rsi_val:.1f})"
        elif (funding <= -thresh or bar_move <= -wick_pct) and rsi_val <= (100.0 - rsi_filter):
            signal, reason = "LONG", f"CROWDED_SHORT_FADE (RSI {rsi_val:.1f})"

    if signal is None:
        return None, reason

    # Apply mild directional preference when biased (only allow counter-bias on stronger moves)
    if bias == "long_biased" and signal == "SHORT" and abs(market_ctx.get("change_15m_pct", 0.0)) < 0.8:
        return None, "DIRECTION_BIAS_FILTER"
    if bias == "short_biased" and signal == "LONG" and abs(market_ctx.get("change_15m_pct", 0.0)) < 0.8:
        return None, "DIRECTION_BIAS_FILTER"

    # === Mandatory Anti-Pump-and-Dump Guardrails ===
    is_new_token = bool(market_ctx.get("is_new_token", False))
    change_15m = float(market_ctx.get("change_15m_pct", 0.0))
    if is_new_token:
        if bot.get("avoid_new_tokens", False):
            return None, "NEW_TOKEN_SKIPPED_BY_BOT"
        if signal == "LONG" and change_15m >= PARABOLIC_PUMP_PCT_15M:
            # Block blind parabolic LONG chases unless price pulled back >2.5% from 15m peak
            recent_15m_high = max(c["h"] for c in candles_1m[-15:]) if len(candles_1m) >= 15 else last_close
            if last_close >= recent_15m_high * 0.975:
                return None, f"BLOCKED_PARABOLIC_PUMP (+{change_15m:.1f}% in 15m)"

    return _apply_direction_bias(signal, bias), reason
