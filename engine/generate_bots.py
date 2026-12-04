"""Phase 2: 100-Bot Strategy Genesis (Cloudflare Workers AI / Groq + Deterministic Validator).

Generates 100 uniquely named meme-coin perpetual bots with distinct strategy JSONs,
Hyperliquid $10 minimum notional awareness, and mandatory anti-pump-and-dump guardrails.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import aiohttp

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import (  # noqa: E402
    BOTS_JSON_PATH,
    DEFAULT_MEMECOINS,
    MIN_ORDER_NOTIONAL_USD,
    STRATEGY_ARCHETYPES,
    TournamentConfig,
)

CURATED_PREFIXES = [
    "Viper", "Pepe", "Rug", "Leverage", "MeanRevert", "Bonk", "Shib", "Doge",
    "Wif", "Fart", "Trump", "Pump", "Neon", "Shadow", "Apex", "Turbo",
    "Hyper", "Phantom", "Quantum", "Nitro", "Razor", "Blitz", "Crimson", "Obsidian",
    "Cyber", "Ghost", "Savage", "Iron", "Velvet", "Solar", "Lunar", "Frost",
    "Venom", "Titan", "Rogue", "Omega", "Delta", "Gamma", "Sigma", "Alpha",
    "Theta", "Zeta", "Krait", "Mamba", "Cobra", "Falcon", "Hawk", "Wolf",
    "Jackal", "Sniper",
]

CURATED_SUFFIXES = [
    "Scalp", "Reaper", "Dodger", "Goblin", "Max", "Hunter", "Fade", "Sniper",
    "Whale", "Degen", "Quant", "Bot", "Strike", "Pulse", "Breaker", "Rider",
    "Vortex", "Shifter", "Chaser", "Edge", "Guard", "Blade", "Phantom", "Drifter",
    "Surfer", "Crusher", "Wizard", "Monk", "Baron", "Shark", "Prowler", "Bandit",
    "Oracle", "Vector", "Matrix", "Runner", "Miner", "Trader", "Arbit", "Bouncer",
]

SEED_EXAMPLE_NAMES = [
    "ViperScalp",
    "PepeReaper",
    "RugDodger",
    "LeverageGoblin",
    "MeanRevertMax",
]

ARCHETYPE_THESES = {
    "momentum_breakout": "Chases confirmed 1m/3m/5m range breakouts Long or Short while blocking vertical pump-and-dump spikes.",
    "rsi_bollinger_reversion": "Fades stretched RSI and Bollinger Band extremes back toward mean equilibrium with tight stops.",
    "volatility_volume_spike": "Hunts sudden volume surges and ATR expansions across meme coin perps, scaling down on new tokens.",
    "ema_crossover_trend": "Rides fast-vs-slow EMA crossovers in both directions with trailing stops to capture sustained meme trends.",
    "funding_liquidation_fade": "Fades crowded funding rates and liquidation wicks while avoiding unconfirmed new-token parabolic pumps.",
}


def _clean_name(raw: str) -> str:
    text = (raw or "").strip()
    # Reject robotic parameter-dump names from small LLMs (e.g. "PENGU_1m_both_5_60_4_14_")
    if "_" in text or any(tf in text.lower() for tf in ("1m", "3m", "5m", "both", "biased")):
        return ""
    cleaned = re.sub(r"[^A-Za-z0-9]", "", text)
    if len(cleaned) < 4 or cleaned.isdigit():
        return ""
    return cleaned[:22]


def _archetype_params(archetype: str, rng: random.Random, idx: int) -> Dict[str, Any]:
    if archetype == "momentum_breakout":
        return {
            "lookback_bars": rng.choice([6, 8, 10, 12, 15, 18, 20, 24]) + (idx % 3),
            "breakout_buffer_pct": round(rng.uniform(0.05, 0.45), 3),
            "min_vol_ratio": round(rng.uniform(1.1, 2.5), 2),
            "cooldown_sec": rng.choice([20, 30, 45, 60, 90]),
        }
    if archetype == "rsi_bollinger_reversion":
        rsi_low = rng.randint(20, 36)
        rsi_high = rng.randint(64, 80)
        return {
            "rsi_period": rng.choice([7, 9, 11, 14, 18]),
            "rsi_oversold": rsi_low,
            "rsi_overbought": rsi_high,
            "bb_period": rng.choice([12, 15, 20, 24]),
            "bb_std": round(rng.uniform(1.6, 2.4), 2),
            "cooldown_sec": rng.choice([20, 30, 45, 60]),
        }
    if archetype == "volatility_volume_spike":
        return {
            "vol_window": rng.choice([8, 10, 14, 20]),
            "vol_spike_mult": round(rng.uniform(1.5, 3.8), 2),
            "min_candle_move_pct": round(rng.uniform(0.25, 1.4), 2),
            "fade_extreme_wick": rng.choice([True, False]),
            "cooldown_sec": rng.choice([15, 30, 45, 60]),
        }
    if archetype == "ema_crossover_trend":
        fast = rng.choice([3, 5, 7, 9, 12])
        slow = fast + rng.choice([6, 9, 12, 16, 21])
        return {
            "ema_fast": fast,
            "ema_slow": slow,
            "trend_confirm_pct": round(rng.uniform(0.02, 0.25), 3),
            "cooldown_sec": rng.choice([30, 45, 60, 90]),
        }
    # funding_liquidation_fade
    return {
        "funding_threshold": round(rng.uniform(0.000015, 0.00015), 6),
        "wick_reversion_pct": round(rng.uniform(0.4, 2.2), 2),
        "rsi_filter": rng.randint(58, 76),
        "cooldown_sec": rng.choice([25, 40, 60, 90]),
    }


def _parameter_signature(bot: Dict[str, Any]) -> str:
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


def normalize_and_validate_bot(
    raw: Dict[str, Any],
    bot_id: int,
    archetype: str,
    rng: random.Random,
    cfg: TournamentConfig,
    used_names: set[str],
    used_sigs: set[str],
) -> Dict[str, Any]:
    """Coerce an AI-generated or fallback bot dict into a valid, unique strategy config."""
    # Name uniqueness
    name = _clean_name(str(raw.get("name", "")))
    if not name or name in used_names:
        if bot_id <= len(SEED_EXAMPLE_NAMES) and SEED_EXAMPLE_NAMES[bot_id - 1] not in used_names:
            name = SEED_EXAMPLE_NAMES[bot_id - 1]
        else:
            for _ in range(200):
                cand = f"{rng.choice(CURATED_PREFIXES)}{rng.choice(CURATED_SUFFIXES)}"
                if cand not in used_names:
                    name = cand
                    break
            else:
                name = f"ArenaBot{bot_id:03d}"
    used_names.add(name)

    if archetype not in STRATEGY_ARCHETYPES:
        archetype = STRATEGY_ARCHETYPES[(bot_id - 1) % len(STRATEGY_ARCHETYPES)]

    timeframe = raw.get("timeframe", rng.choice(["1m", "3m", "5m"]))
    if timeframe not in ("1m", "3m", "5m"):
        timeframe = rng.choice(["1m", "3m", "5m"])

    direction_bias = raw.get("direction_bias", rng.choice(["both", "long_biased", "short_biased"]))
    if direction_bias not in ("both", "long_biased", "short_biased"):
        direction_bias = "both"

    # Leverage & sizing calibrated so Hyperliquid's $10 minimum notional is reachable on ₹2,000 (~$21.50)
    try:
        lev = int(raw.get("preferred_leverage", rng.choice([3, 4, 5, 6, 7, 8, 10])))
    except (TypeError, ValueError):
        lev = rng.choice([3, 5, 8, 10])
    lev = max(2, min(10, lev))

    min_pct_needed = (MIN_ORDER_NOTIONAL_USD / (cfg.initial_capital_usd * lev)) * 100.0
    try:
        size_pct = float(raw.get("position_size_pct", rng.uniform(25.0, 80.0)))
    except (TypeError, ValueError):
        size_pct = rng.uniform(25.0, 80.0)
    size_pct = round(max(max(20.0, min_pct_needed + 2.0), min(90.0, size_pct)), 2)

    try:
        sl = float(raw.get("stop_loss_pct", rng.uniform(1.8, 10.0)))
    except (TypeError, ValueError):
        sl = rng.uniform(2.0, 9.0)
    sl = round(max(1.2, min(15.0, sl)), 2)

    try:
        tp = float(raw.get("take_profit_pct", sl * rng.uniform(1.4, 3.0)))
    except (TypeError, ValueError):
        tp = sl * 2.0
    tp = round(max(sl * 1.15, min(35.0, tp)), 2)

    try:
        trail = float(raw.get("trailing_stop_pct", sl * rng.uniform(0.5, 0.9)))
    except (TypeError, ValueError):
        trail = sl * 0.7
    trail = round(max(0.8, min(sl, trail)), 2)

    coins = raw.get("preferred_coins")
    available = [c for c in cfg.memecoins] or list(DEFAULT_MEMECOINS)
    if not isinstance(coins, list) or not all(isinstance(c, str) and c in available for c in coins) or len(coins) < 2:
        k = rng.randint(3, min(7, len(available)))
        coins = rng.sample(available, k=k)

    avoid_new = bool(raw.get("avoid_new_tokens", rng.choice([True, False])))
    params = raw.get("params") if isinstance(raw.get("params"), dict) and raw.get("params") else _archetype_params(archetype, rng, bot_id)

    bot: Dict[str, Any] = {
        "id": bot_id,
        "name": name,
        "archetype": archetype,
        "timeframe": timeframe,
        "direction_bias": direction_bias,
        "preferred_coins": coins,
        "preferred_leverage": lev,
        "position_size_pct": size_pct,
        "auto_scale_min_notional": True,
        "stop_loss_pct": sl,
        "take_profit_pct": tp,
        "trailing_stop_pct": trail,
        "max_open_positions": 1 if size_pct > 55 else rng.choice([1, 2]),
        "avoid_new_tokens": avoid_new,
        "parabolic_chase_guard": True,  # Mandatory anti-pump-and-dump protection
        "params": params,
        "thesis": str(raw.get("thesis") or ARCHETYPE_THESES[archetype])[:220],
    }

    # Guarantee unique parameter signature across all 100 bots
    attempts = 0
    while _parameter_signature(bot) in used_sigs and attempts < 50:
        attempts += 1
        bot["params"] = _archetype_params(archetype, rng, bot_id + attempts)
        bot["stop_loss_pct"] = round(max(1.2, min(15.0, bot["stop_loss_pct"] + rng.uniform(-0.35, 0.35))), 2)
        bot["take_profit_pct"] = round(max(bot["stop_loss_pct"] * 1.15, bot["take_profit_pct"] + rng.uniform(-0.5, 0.5)), 2)
    used_sigs.add(_parameter_signature(bot))
    return bot


async def _call_groq_batch(
    session: aiohttp.ClientSession,
    api_key: str,
    archetype: str,
    count: int,
    coins: List[str],
) -> List[Dict[str, Any]]:
    prompt = (
        f"Generate exactly {count} unique crypto perpetual trading bot configs as a JSON array. "
        f"Archetype for all {count}: '{archetype}'. Allowed coins: {coins}. "
        "Each bot trades meme coin perpetuals LONG and SHORT with $21.50 (₹2,000) capital, must respect a $10 minimum notional, "
        "and MUST defend against newly launched pump-and-dump tokens. "
        "Return ONLY a JSON array of objects with keys: "
        "name (CamelCase <=20 chars), timeframe ('1m'|'3m'|'5m'), direction_bias ('both'|'long_biased'|'short_biased'), "
        "preferred_leverage (int 2..10), position_size_pct (float 25..85), stop_loss_pct (float 1.5..10), "
        "take_profit_pct (float 3..25), trailing_stop_pct (float 1..6), avoid_new_tokens (bool), "
        "preferred_coins (list of 3-6 coins from allowed coins), thesis (1 concise sentence)."
    )
    payload = {
        "model": os.getenv("GROQ_MODEL", "llama-3.1-8b-instant"),
        "messages": [
            {"role": "system", "content": "You output strictly valid JSON arrays with no markdown."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.9,
        "max_tokens": 3500,
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    async with session.post("https://api.groq.com/openai/v1/chat/completions", json=payload, headers=headers, timeout=45) as resp:
        if resp.status != 200:
            raise RuntimeError(f"Groq HTTP {resp.status}: {await resp.text()}")
        data = await resp.json()
        text = data["choices"][0]["message"]["content"]
        return _extract_json_array(text)


async def _call_cf_workers_ai_batch(
    session: aiohttp.ClientSession,
    account_id: str,
    api_token: str,
    model: str,
    archetype: str,
    count: int,
    coins: List[str],
) -> List[Dict[str, Any]]:
    url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}"
    prompt = (
        f"Generate exactly {count} unique crypto perp trading bot configs as a JSON array for archetype '{archetype}'. "
        f"Allowed coins: {coins}. Return ONLY a JSON array of objects with keys: "
        "name, timeframe ('1m'|'3m'|'5m'), direction_bias ('both'|'long_biased'|'short_biased'), "
        "preferred_leverage (2..10), position_size_pct (25..85), stop_loss_pct (1.5..10), "
        "take_profit_pct (3..25), trailing_stop_pct (1..6), avoid_new_tokens (bool), preferred_coins (list), thesis (string)."
    )
    payload = {
        "messages": [
            {"role": "system", "content": "Output strictly a valid JSON array with no prose."},
            {"role": "user", "content": prompt},
        ],
        "max_tokens": 3000,
        "temperature": 0.85,
    }
    headers = {"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"}
    async with session.post(url, json=payload, headers=headers, timeout=45) as resp:
        if resp.status != 200:
            raise RuntimeError(f"Cloudflare AI HTTP {resp.status}: {await resp.text()}")
        data = await resp.json()
        text = data.get("result", {}).get("response", "")
        return _extract_json_array(text)


def _extract_json_array(text: str) -> List[Dict[str, Any]]:
    match = re.search(r"\[.*\]", text, re.DOTALL)
    if not match:
        return []
    try:
        parsed = json.loads(match.group(0))
        return [x for x in parsed if isinstance(x, dict)]
    except json.JSONDecodeError:
        return []


async def generate_100_bots(
    cfg: Optional[TournamentConfig] = None,
    seed: int = 42,
    use_ai: bool = True,
) -> Tuple[List[Dict[str, Any]], str]:
    """Generate and validate exactly 100 unique bots. Returns (bots, source_label)."""
    cfg = cfg or TournamentConfig()
    rng = random.Random(seed)
    per_archetype = 100 // len(STRATEGY_ARCHETYPES)  # 20 each

    cf_account = os.getenv("CF_ACCOUNT_ID", "").strip()
    cf_token = os.getenv("CF_API_TOKEN", "").strip()
    cf_model = os.getenv("CF_AI_MODEL", "@cf/meta/llama-3.2-3b-instruct").strip()
    groq_key = os.getenv("GROQ_API_KEY", "").strip()

    ai_candidates: Dict[str, List[Dict[str, Any]]] = {a: [] for a in STRATEGY_ARCHETYPES}
    source = "deterministic_parametric_fallback"

    if use_ai and (groq_key or (cf_account and cf_token)):
        async with aiohttp.ClientSession() as session:
            for archetype in STRATEGY_ARCHETYPES:
                try:
                    if cf_account and cf_token:
                        batch = await _call_cf_workers_ai_batch(
                            session, cf_account, cf_token, cf_model, archetype, per_archetype, cfg.memecoins
                        )
                        source = f"cloudflare_workers_ai ({cf_model})"
                    else:
                        batch = await _call_groq_batch(
                            session, groq_key, archetype, per_archetype, cfg.memecoins
                        )
                        source = "groq_free_tier"
                    ai_candidates[archetype] = batch
                except Exception as exc:
                    print(f"[generate_bots] AI batch warning for {archetype}: {exc}")

    bots: List[Dict[str, Any]] = []
    used_names: set[str] = set()
    used_sigs: set[str] = set()

    bot_id = 1
    for archetype in STRATEGY_ARCHETYPES:
        raw_list = ai_candidates.get(archetype, [])
        for i in range(per_archetype):
            raw = raw_list[i] if i < len(raw_list) else {}
            bot = normalize_and_validate_bot(raw, bot_id, archetype, rng, cfg, used_names, used_sigs)
            bots.append(bot)
            bot_id += 1

    return bots, source


def save_bots(bots: List[Dict[str, Any]], path: Path = BOTS_JSON_PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(bots, indent=2), encoding="utf-8")
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate 100 unique Hunger Games bots.")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--no-ai", action="store_true", help="Skip cloud AI calls and use deterministic generator.")
    parser.add_argument("--out", type=Path, default=BOTS_JSON_PATH)
    args = parser.parse_args()

    bots, source = asyncio.run(generate_100_bots(seed=args.seed, use_ai=not args.no_ai))
    out_path = save_bots(bots, args.out)
    print(f"Generated {len(bots)} unique bots via [{source}] -> {out_path}")


if __name__ == "__main__":
    main()
