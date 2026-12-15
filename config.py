"""Central configuration for the 100-Bot Hyperliquid Hunger Games Tournament."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

_DATA_DIR = os.getenv("RAILWAY_VOLUME_MOUNT_PATH") or os.getenv("DATA_DIR")
DB_PATH = (Path(_DATA_DIR) / "tournament.db") if _DATA_DIR else (BASE_DIR / "tournament.db")
LIVE_STATE_PATH = (Path(_DATA_DIR) / "live_state.json") if _DATA_DIR else (BASE_DIR / "live_state.json")
BOTS_JSON_PATH = BASE_DIR / "engine" / "bots.json"
RESTORE_SNAPSHOT_PATH = BASE_DIR / "engine" / "restore_snapshot.json"
WEB_GUI_DIR = BASE_DIR / "web_gui"

HYPERLIQUID_INFO_URL = "https://api.hyperliquid.xyz/info"
HYPERLIQUID_WS_URL = "https://api.hyperliquid.xyz/ws"
HYPERLIQUID_TESTNET_INFO_URL = "https://api.hyperliquid-testnet.xyz/info"
HYPERLIQUID_TESTNET_WS_URL = "https://api.hyperliquid-testnet.xyz/ws"

# Hyperliquid trading rules & fees
TAKER_FEE_RATE = 0.00045  # 0.045% per side on notional
MIN_ORDER_NOTIONAL_USD = 10.50  # $10 Hyperliquid min + $0.50 safety buffer
DEFAULT_USD_INR_RATE = 93.02  # ₹2,000 ≈ $21.50

# Anti-pump-and-dump & execution guard thresholds
BLACKLISTED_COINS: frozenset[str] = frozenset({"PUMP"})
NEW_TOKEN_MIN_LISTING_DAYS = 21
NEW_TOKEN_MIN_24H_VOLUME_USD = 3_000_000.0
MAX_MIN_24H_VOLUME_USD = 750_000.0
SHADOW_MIN_24H_VOLUME_USD = MAX_MIN_24H_VOLUME_USD
PARABOLIC_PUMP_PCT_15M = 25.0  # Block blind market buys if 15m spike > 25% without pullback
NEW_TOKEN_SIZE_MULTIPLIER = 0.60
NEW_TOKEN_TRAIL_MULTIPLIER = 0.65

DEFAULT_MAX_SPREAD_BPS = 25.0
DEFAULT_MAX_SLIPPAGE_BPS = 35.0
DEFAULT_DAILY_MAX_DRAWDOWN_PCT = 12.0
DEFAULT_DAILY_COOLDOWN_MIN = 240
SIMULATED_BASE_SLIPPAGE_BPS = 3.0

DEFAULT_MEMECOINS: List[str] = [
    "DOGE",
    "kPEPE",
    "kBONK",
    "kSHIB",
    "WIF",
    "FARTCOIN",
    "TRUMP",
    "SPX",
    "PENGU",
    "POPCAT",
    "PNUT",
    "MOODENG",
    "MEME",
    "TURBO",
    "MELANIA",
    "CASHCAT",
    "USELESS",
]

STRATEGY_ARCHETYPES: List[str] = [
    "momentum_breakout",
    "rsi_bollinger_reversion",
    "volatility_volume_spike",
    "ema_crossover_trend",
    "funding_liquidation_fade",
]


def get_env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def get_env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass
class TournamentConfig:
    initial_capital_inr: float = field(
        default_factory=lambda: get_env_float("INITIAL_CAPITAL_INR", 2000.0)
    )
    usd_inr_rate: float = field(
        default_factory=lambda: get_env_float("USD_INR_RATE", DEFAULT_USD_INR_RATE)
    )
    live_kill_switch_inr: float = field(
        default_factory=lambda: get_env_float("LIVE_KILL_SWITCH_INR", 1000.0)
    )
    memecoins: List[str] = field(
        default_factory=lambda: [
            c.strip()
            for c in os.getenv("MEMECOIN_UNIVERSE", ",".join(DEFAULT_MEMECOINS)).split(",")
            if c.strip() and c.strip() not in BLACKLISTED_COINS
        ]
    )
    round_durations_min: Dict[str, int] = field(
        default_factory=lambda: {
            "PRELIM": get_env_int("PRELIM_DURATION_MIN", 720),
            "R64": get_env_int("R64_DURATION_MIN", 540),
            "R32": get_env_int("R32_DURATION_MIN", 540),
            "S16": get_env_int("S16_DURATION_MIN", 720),
            "E8": get_env_int("E8_DURATION_MIN", 720),
            "F4": get_env_int("F4_DURATION_MIN", 1080),
            "FINALE": get_env_int("FINALE_DURATION_MIN", 1440),
        }
    )
    api_host: str = field(default_factory=lambda: os.getenv("API_HOST", "0.0.0.0"))
    api_port: int = field(
        default_factory=lambda: get_env_int("PORT", get_env_int("API_PORT", 8080))
    )
    tick_interval_sec: float = 5.0
    candle_refresh_sec: float = 20.0
    heartbeat_interval_sec: float = 6 * 3600.0

    @property
    def initial_capital_usd(self) -> float:
        return round(self.initial_capital_inr / self.usd_inr_rate, 2)

    @property
    def kill_switch_usd(self) -> float:
        return round(self.live_kill_switch_inr / self.usd_inr_rate, 2)
