"""Public response sanitizer to prevent strategy & parameter leaks on public endpoints."""

from __future__ import annotations

import copy
from typing import Any, Dict, List

PUBLIC_EXIT_REASONS = {
    "TAKE_PROFIT",
    "STOP_LOSS",
    "TRAILING_STOP",
    "BREAKEVEN_STOP",
    "TIME_STOP",
    "REGIME_EXIT",
    "LIQUIDATED",
    "ROUND_END_SETTLEMENT",
    "DRAWDOWN_BREAKER",
    "KILL_SWITCH",
    "MANUAL_CLOSE",
    "EXCHANGE_TRIGGER",
    "RECONCILED_CLOSE",
}


def sanitize_trade_reason(reason: Any) -> str:
    r = str(reason or "").strip()
    if r in PUBLIC_EXIT_REASONS:
        return r
    return "PROPRIETARY_SIGNAL"


def sanitize_position(pos: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(pos)
    for secret_key in (
        "stop_loss_price",
        "take_profit_price",
        "trailing_stop_pct",
        "peak_price",
        "breakeven_trigger_pct",
        "breakeven_lock_pct",
        "trail_activate_pct",
        "time_stop_minutes",
        "atr_pct",
    ):
        out.pop(secret_key, None)
    out["protected"] = True
    return out


def sanitize_trade(tr: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(tr)
    out["reason"] = sanitize_trade_reason(out.get("reason"))
    return out


def sanitize_bot(bot: Dict[str, Any], include_details: bool = False) -> Dict[str, Any]:
    out = dict(bot)
    out.pop("config", None)
    out.pop("config_json", None)
    out["archetype"] = "Proprietary"
    out["timeframe"] = "Adaptive"
    out["direction_bias"] = "Dual"
    out.pop("preferred_leverage", None)
    if include_details:
        out["open_positions"] = [sanitize_position(p) for p in out.get("open_positions", [])]
        out["trade_history"] = [sanitize_trade(t) for t in out.get("trade_history", [])]
    return out


def sanitize_paper_snapshot(paper: Dict[str, Any]) -> Dict[str, Any]:
    if not paper:
        return paper
    out = copy.deepcopy(paper)
    public_meta = {
        "max": {
            "label": "Max · Multi-Regime Ensemble",
            "subtitle": "24/7 Hyperliquid perpetuals engine with multi-timeframe regime alignment, dynamic leverage & orderbook depth guard",
        },
    }
    variants = out.get("variants") or {}
    for key, v in variants.items():
        if key in public_meta:
            v["label"] = public_meta[key]["label"]
            v["subtitle"] = public_meta[key]["subtitle"]
        v.pop("config", None)
        v.pop("min_24h_volume_usd", None)
        v.pop("min_listing_days", None)
        v.pop("allowed_coins", None)
        v["open_positions"] = [sanitize_position(p) for p in v.get("open_positions", [])]
        v["recent_trades"] = [sanitize_trade(t) for t in v.get("recent_trades", [])]
    return out


def sanitize_public_state(state: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(state)
    out["bots"] = [sanitize_bot(b) for b in state.get("bots", [])]
    out["positions"] = [sanitize_position(p) for p in state.get("positions", [])]
    out["recent_trades"] = [sanitize_trade(t) for t in state.get("recent_trades", [])]
    rh_list: List[Dict[str, Any]] = []
    for rh in state.get("round_history", []):
        rh_copy = dict(rh)
        rh_copy["top3"] = [
            {**t, "archetype": "Proprietary"} for t in (rh.get("top3") or [])
        ]
        rh_list.append(rh_copy)
    out["round_history"] = rh_list
    if "paper" in out and out["paper"]:
        out["paper"] = sanitize_paper_snapshot(out["paper"])
    return out
