"""Tests for 100-bot roster integrity, uniqueness, $10 min notional, and anti-pump-and-dump guardrails."""

import json
from config import BOTS_JSON_PATH, MIN_ORDER_NOTIONAL_USD, STRATEGY_ARCHETYPES, TournamentConfig
from engine.indicators import evaluate_strategy_signal


def _parameter_signature(bot: dict) -> str:
    core = {
        "archetype": bot["archetype"],
        "timeframe": bot["timeframe"],
        "direction_bias": bot["direction_bias"],
        "preferred_leverage": bot["preferred_leverage"],
        "position_size_pct": bot["position_size_pct"],
        "stop_loss_pct": bot["stop_loss_pct"],
        "take_profit_pct": bot["take_profit_pct"],
        "trailing_stop_pct": bot["trailing_stop_pct"],
        "avoid_new_tokens": bot["avoid_new_tokens"],
        "params": bot["params"],
    }
    return json.dumps(core, sort_keys=True)


def _make_candles(prices):
    return [
        {"t": float(i * 60000), "o": p * 0.995, "h": p * 1.005, "l": p * 0.99, "c": p, "v": 1000.0}
        for i, p in enumerate(prices)
    ]


def test_100_unique_bots_roster():
    cfg = TournamentConfig()
    bots = json.loads(BOTS_JSON_PATH.read_text(encoding="utf-8"))
    assert len(bots) == 100
    assert len({b["name"] for b in bots}) == 100
    assert len({_parameter_signature(b) for b in bots}) == 100

    counts = {a: 0 for a in STRATEGY_ARCHETYPES}
    for b in bots:
        counts[b["archetype"]] += 1
        assert b["timeframe"] in ("1m", "3m", "5m")
        assert b["parabolic_chase_guard"] is True
        max_possible_notional = cfg.initial_capital_usd * b["preferred_leverage"]
        assert max_possible_notional >= MIN_ORDER_NOTIONAL_USD
    assert all(v == 20 for v in counts.values())


def test_anti_pump_and_dump_blocks_parabolic_new_token():
    bot_allow_new = {
        "id": 1,
        "name": "TestBreakout",
        "archetype": "momentum_breakout",
        "timeframe": "1m",
        "direction_bias": "both",
        "avoid_new_tokens": False,
        "params": {"lookback_bars": 8, "breakout_buffer_pct": 0.05, "min_vol_ratio": 1.0},
    }
    # Steady base then parabolic +30% breakout on the last candle
    prices = [1.0] * 25 + [1.32]
    c1 = _make_candles(prices)
    c1[-1]["v"] = 5000.0
    c5 = _make_candles([1.0] * 26)

    market_new_parabolic = {"is_new_token": True, "change_15m_pct": 32.0, "funding_rate": 0.0}
    sig, reason = evaluate_strategy_signal(bot_allow_new, c1, c5, market_new_parabolic)
    assert sig is None
    assert "BLOCKED_PARABOLIC_PUMP" in reason

    bot_avoid = {**bot_allow_new, "avoid_new_tokens": True}
    sig2, reason2 = evaluate_strategy_signal(bot_avoid, c1, c5, {"is_new_token": True, "change_15m_pct": 5.0})
    assert sig2 is None
    assert reason2 == "NEW_TOKEN_SKIPPED_BY_BOT"
