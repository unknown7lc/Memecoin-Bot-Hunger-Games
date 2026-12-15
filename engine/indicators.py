"""Lightweight pure-Python technical indicators & strategy signal evaluator."""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from config import BLACKLISTED_COINS, MAX_MIN_24H_VOLUME_USD, PARABOLIC_PUMP_PCT_15M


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
    """Group 1m candles into 3m OHLCV bars anchored to the latest 1m bar."""
    out: List[Dict[str, float]] = []
    start = len(candles_1m) % 3
    for i in range(start, len(candles_1m) - 2, 3):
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


def atr_pct(candles: List[Dict[str, float]], period: int = 14) -> float:
    """Average True Range as a percentage of latest close."""
    if len(candles) < period + 2:
        return 1.0
    trs: List[float] = []
    for i in range(-period, 0):
        h = float(candles[i]["h"])
        l = float(candles[i]["l"])
        pc = float(candles[i - 1]["c"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    px = float(candles[-1]["c"])
    return ((sum(trs) / period) / px) * 100.0 if px > 0.0 else 1.0


def adx(candles: List[Dict[str, float]], period: int = 14) -> Tuple[float, float, float]:
    """Wilder ADX(period) returning (adx, +DI, -DI)."""
    if len(candles) < period * 2 + 2:
        return 0.0, 0.0, 0.0
    bars = candles[-(period * 3) :]
    trs: List[float] = []
    pdms: List[float] = []
    mdms: List[float] = []
    for i in range(1, len(bars)):
        h = float(bars[i]["h"])
        l = float(bars[i]["l"])
        ph = float(bars[i - 1]["h"])
        pl = float(bars[i - 1]["l"])
        pc = float(bars[i - 1]["c"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        up = h - ph
        dn = pl - l
        pdms.append(up if (up > dn and up > 0.0) else 0.0)
        mdms.append(dn if (dn > up and dn > 0.0) else 0.0)
    if len(trs) < period:
        return 0.0, 0.0, 0.0

    atr_s = sum(trs[:period])
    pdm_s = sum(pdms[:period])
    mdm_s = sum(mdms[:period])
    dx_list: List[float] = []
    pdi = 0.0
    mdi = 0.0
    for i in range(period, len(trs)):
        atr_s = atr_s - (atr_s / period) + trs[i]
        pdm_s = pdm_s - (pdm_s / period) + pdms[i]
        mdm_s = mdm_s - (mdm_s / period) + mdms[i]
        if atr_s <= 0.0:
            continue
        pdi = 100.0 * (pdm_s / atr_s)
        mdi = 100.0 * (mdm_s / atr_s)
        denom = pdi + mdi
        dx_list.append(100.0 * abs(pdi - mdi) / denom if denom > 0.0 else 0.0)
    if not dx_list:
        return 0.0, pdi, mdi
    if len(dx_list) < period:
        return sum(dx_list) / len(dx_list), pdi, mdi
    adx_val = sum(dx_list[:period]) / period
    for dx in dx_list[period:]:
        adx_val = ((adx_val * (period - 1)) + dx) / period
    return adx_val, pdi, mdi


def ema_slope_pct(closes: List[float], period: int = 20, lookback: int = 3) -> float:
    if len(closes) < period + lookback + 1:
        return 0.0
    series = ema(closes, period)
    base = series[-1 - lookback]
    if base <= 0.0:
        return 0.0
    return ((series[-1] - base) / base) * 100.0


def compute_mtf_regime(
    candles_15m: List[Dict[str, float]],
    candles_1h: List[Dict[str, float]],
) -> Dict[str, Any]:
    """Compute higher-timeframe 15m + 1h trend direction, ADX strength, and ATR volatility."""
    if len(candles_15m) < 55 or len(candles_1h) < 55:
        return {"ready": False, "dir_15m": 0, "dir_1h": 0, "adx_15m": 0.0, "adx_1h": 0.0, "atr_15m": 1.0}

    c15_cl = [float(x["c"]) for x in candles_15m]
    c1h_cl = [float(x["c"]) for x in candles_1h]
    e20_15 = ema(c15_cl, 20)
    e50_15 = ema(c15_cl, 50)
    e20_1h = ema(c1h_cl, 20)
    e50_1h = ema(c1h_cl, 50)
    slope_15 = ema_slope_pct(c15_cl, 20, 3)
    slope_1h = ema_slope_pct(c1h_cl, 20, 3)

    adx_15, pdi_15, mdi_15 = adx(candles_15m, 14)
    adx_1h, pdi_1h, mdi_1h = adx(candles_1h, 14)
    atr_15 = atr_pct(candles_15m, 14)

    dir_1h = (
        1
        if (e20_1h[-1] > e50_1h[-1] and slope_1h > -0.03)
        else (-1 if (e20_1h[-1] < e50_1h[-1] and slope_1h < 0.03) else 0)
    )
    dir_15 = (
        1
        if (e20_15[-1] > e50_15[-1] and slope_15 > 0.02)
        else (-1 if (e20_15[-1] < e50_15[-1] and slope_15 < -0.02) else 0)
    )

    return {
        "ready": True,
        "dir_15m": dir_15,
        "dir_1h": dir_1h,
        "adx_15m": adx_15,
        "pdi_15m": pdi_15,
        "mdi_15m": mdi_15,
        "adx_1h": adx_1h,
        "pdi_1h": pdi_1h,
        "mdi_1h": mdi_1h,
        "atr_15m": atr_15,
        "slope_15m": slope_15,
        "slope_1h": slope_1h,
    }


def evaluate_max_setup(
    candles_1m: List[Dict[str, float]],
    candles_5m: List[Dict[str, float]],
    candles_15m: List[Dict[str, float]],
    candles_1h: List[Dict[str, float]],
    market_ctx: Dict[str, Any],
    bot_cfg: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Evaluate Max's multi-timeframe ensemble across 4 Season-1 DNA pillars + regime & overextension guards.

    Returns a scored setup dict (internal use only) or None if no valid high-conviction setup exists.
    """
    coin = str(market_ctx.get("coin") or "").strip()
    if coin in BLACKLISTED_COINS:
        return None
    if len(candles_5m) < 30 or len(candles_15m) < 55 or len(candles_1h) < 55:
        return None

    params = (bot_cfg or {}).get("params", {})
    adx_15_min = float(params.get("adx_15_min", 22.0))
    adx_1h_min = float(params.get("adx_1h_min", 18.0))
    tier1_vol_floor = float(params.get("tier1_vol_usd", 3_000_000.0))
    tier1_min_conf = float(params.get("tier1_min_conf", 54.0))
    tier2_min_conf = float(params.get("tier2_min_conf", 80.0))

    regime = compute_mtf_regime(candles_15m, candles_1h)
    if not regime["ready"]:
        return None

    adx_15 = float(regime["adx_15m"])
    adx_1h = float(regime["adx_1h"])
    if adx_15 < adx_15_min or adx_1h < adx_1h_min:
        return None

    dir_15 = int(regime["dir_15m"])
    dir_1h = int(regime["dir_1h"])
    pdi_15 = float(regime["pdi_15m"])
    mdi_15 = float(regime["mdi_15m"])
    atr_15 = max(0.35, float(regime["atr_15m"]))

    cl5 = [float(x["c"]) for x in candles_5m]
    v5 = [float(x["v"]) for x in candles_5m]

    # Pillar 1: 5m Donchian Breakout with volume confirmation (#2 PepeReaper / #19 KraitFade DNA)
    hi5 = max(float(x["h"]) for x in candles_5m[-13:-1])
    lo5 = min(float(x["l"]) for x in candles_5m[-13:-1])
    av5 = max(1e-9, sum(v5[-13:-1]) / 12.0)
    sig_brk5: Optional[str] = None
    if v5[-1] >= av5 * 1.75:
        if cl5[-2] <= hi5 and cl5[-1] > hi5 * 1.002:
            sig_brk5 = "LONG"
        elif cl5[-2] >= lo5 and cl5[-1] < lo5 * 0.998:
            sig_brk5 = "SHORT"

    # Pillar 2: 1m volume-spike expansion (#48 FARTCOINFrenzy) + 3m Donchian confluence (#19 KraitFade)
    sig_vol1: Optional[str] = None
    sig_brk3: Optional[str] = None
    vol_r1 = 1.0
    if len(candles_1m) >= 35:
        cl1 = [float(x["c"]) for x in candles_1m]
        v1 = [float(x["v"]) for x in candles_1m]
        av8 = max(1e-9, sum(v1[-9:-1]) / 8.0)
        vol_r1 = v1[-1] / av8
        mv1 = ((cl1[-1] - cl1[-2]) / max(1e-9, cl1[-2])) * 100.0
        rng1 = max(1e-9, float(candles_1m[-1]["h"]) - float(candles_1m[-1]["l"]))
        cp1 = (cl1[-1] - float(candles_1m[-1]["l"])) / rng1
        if vol_r1 >= 2.2 and abs(mv1) >= 0.7:
            if mv1 > 0.0 and cp1 >= 0.60:
                sig_vol1 = "LONG"
            elif mv1 < 0.0 and cp1 <= 0.40:
                sig_vol1 = "SHORT"

        c3 = aggregate_3m_candles(candles_1m)
        if len(c3) >= 18:
            cl3 = [float(x["c"]) for x in c3]
            v3 = [float(x["v"]) for x in c3]
            hi3 = max(float(x["h"]) for x in c3[-16:-1])
            lo3 = min(float(x["l"]) for x in c3[-16:-1])
            av3 = max(1e-9, sum(v3[-16:-1]) / 15.0)
            if v3[-1] >= av3 * 1.8:
                if cl3[-2] <= hi3 and cl3[-1] > hi3 * 1.002:
                    sig_brk3 = "LONG"
                elif cl3[-2] >= lo3 and cl3[-1] < lo3 * 0.998:
                    sig_brk3 = "SHORT"

    # Pillar 3: Strict symmetric EMA 9/18 trend & crossover confirm (#79 MeanRevertBlade DNA, no long_biased handicap)
    e9 = ema(cl5, 9)
    e18 = ema(cl5, 18)
    ema_bull = e9[-1] > e18[-1] * 1.0012 and cl5[-1] > e9[-1]
    ema_bear = e9[-1] < e18[-1] * 0.9988 and cl5[-1] < e9[-1]
    ema_cross_bull = ema_bull and e9[-2] <= e18[-2] * 1.0012
    ema_cross_bear = ema_bear and e9[-2] >= e18[-2] * 0.9988

    # Pillar 4: 5m RSI(7) + Bollinger Band(20, 1.8) overextension chase veto (#26 AlphaOracle DNA)
    rsi5 = rsi(cl5, 7)
    bb_lo, _, bb_hi = bollinger_bands(cl5, 20, 1.8)

    day_vol = float(market_ctx.get("day_volume_usd", 0.0))
    req_conf = tier2_min_conf if day_vol < tier1_vol_floor else tier1_min_conf
    change_15m = float(market_ctx.get("change_15m_pct", 0.0))
    max_lev_cap = int(market_ctx.get("max_leverage", 5))

    best: Optional[Dict[str, Any]] = None
    for side in ("LONG", "SHORT"):
        if side == "LONG":
            if dir_1h <= 0 or dir_15 <= 0 or pdi_15 < mdi_15:
                continue
            if rsi5 >= 75.0 and cl5[-1] >= bb_hi * 0.998:
                continue
            if change_15m >= PARABOLIC_PUMP_PCT_15M:
                recent_15m_high = max(float(c["h"]) for c in candles_1m[-15:]) if len(candles_1m) >= 15 else cl5[-1]
                if cl5[-1] >= recent_15m_high * 0.975:
                    continue
        else:
            if dir_1h >= 0 or dir_15 >= 0 or mdi_15 < pdi_15:
                continue
            if rsi5 <= 25.0 and cl5[-1] <= bb_lo * 1.002:
                continue

        has_primary_trigger = (
            sig_brk5 == side
            or (ema_cross_bull if side == "LONG" else ema_cross_bear)
            or (sig_brk3 == side and (ema_bull if side == "LONG" else ema_bear))
        )
        if not has_primary_trigger:
            continue

        score = 0.0
        reasons: List[str] = []
        if sig_brk5 == side:
            score += 34.0
            reasons.append("BRK5M")
        if sig_vol1 == side:
            score += 24.0 + min(10.0, (vol_r1 - 2.2) * 4.0)
            reasons.append("VOL1M")
        if sig_brk3 == side:
            score += 12.0
            reasons.append("BRK3M")
        if (side == "LONG" and ema_bull) or (side == "SHORT" and ema_bear):
            score += 20.0
            reasons.append("EMA9_18")
        if (side == "LONG" and ema_cross_bull) or (side == "SHORT" and ema_cross_bear):
            score += 12.0
        score += 15.0 + min(15.0, max(0.0, adx_15 - 18.0) * 0.8)

        conf = min(100.0, score)
        if conf < req_conf:
            continue

        liq_norm = min(1.0, math.log10(max(day_vol, MAX_MIN_24H_VOLUME_USD) / MAX_MIN_24H_VOLUME_USD) / 1.8)
        total_score = conf * (0.45 + 0.55 * liq_norm)

        # ATR-normalized exits & risk-capped dynamic leverage
        sl_pct = max(1.8, min(3.4, atr_15 * 1.8))
        tp_pct = max(5.0, min(12.0, atr_15 * 6.0))
        trail_pct = max(1.4, min(3.0, atr_15 * 2.0))
        be_trigger_pct = max(1.8, atr_15 * 1.2)
        be_lock_pct = 0.55
        trail_activate_pct = max(2.8, atr_15 * 2.2)

        cf = max(0.0, (conf - 50.0) / 50.0)
        raw_lev = 2.0 + cf * 5.0
        if atr_15 > 1.4:
            raw_lev *= 0.75
        rec_lev = max(1, min(int(round(raw_lev)), max_lev_cap, 7))
        # Ensure SL stays safely inside liquidation cushion (< 55% of max lev distance)
        max_safe_lev = max(1, int(55.0 / max(1.0, sl_pct)))
        rec_lev = max(1, min(max_lev_cap, max(2, min(rec_lev, max_safe_lev))))
        risk_budget_pct = 2.2 + cf * 1.4

        if best is None or total_score > best["total_score"]:
            best = {
                "coin": coin,
                "side": side,
                "reason": f"MAX_{'+'.join(reasons) or 'ENSEMBLE'}_{side}",
                "confluence_score": round(conf, 2),
                "liquidity_score": round(liq_norm * 100.0, 2),
                "total_score": round(total_score, 4),
                "atr_pct": round(atr_15, 4),
                "adx_15m": round(adx_15, 2),
                "adx_1h": round(adx_1h, 2),
                "recommended_leverage": rec_lev,
                "risk_budget_pct": round(risk_budget_pct, 2),
                "sl_pct": round(sl_pct, 3),
                "tp_pct": round(tp_pct, 3),
                "trail_pct": round(trail_pct, 3),
                "breakeven_trigger_pct": round(be_trigger_pct, 3),
                "breakeven_lock_pct": be_lock_pct,
                "trail_activate_pct": round(trail_activate_pct, 3),
                "time_stop_minutes": int(params.get("time_stop_minutes", 240)),
            }
    return best


def _apply_direction_bias(signal: Optional[str], bias: str) -> Optional[str]:
    # Every bot supports BOTH LONG and SHORT; bias only prioritizes signals or filters weak ones.
    return signal


def evaluate_strategy_signal(
    bot: Dict[str, Any],
    candles_1m: List[Dict[str, float]],
    candles_5m: List[Dict[str, float]],
    market_ctx: Dict[str, Any],
    candles_15m: Optional[List[Dict[str, float]]] = None,
    candles_1h: Optional[List[Dict[str, float]]] = None,
) -> Tuple[Optional[str], str]:
    """Evaluate a bot's JSON strategy against live candles and anti-pump-and-dump filters.

    Returns (side: 'LONG' | 'SHORT' | None, reason: str).
    """
    archetype = bot["archetype"]
    if archetype == "max_ensemble":
        setup = evaluate_max_setup(
            candles_1m,
            candles_5m,
            candles_15m or [],
            candles_1h or [],
            market_ctx,
            bot_cfg=bot,
        )
        if not setup:
            return None, "NO_SIGNAL"
        return str(setup["side"]), str(setup["reason"])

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
