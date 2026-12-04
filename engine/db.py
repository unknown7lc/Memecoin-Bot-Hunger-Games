"""SQLite persistence layer for tournament.db (WAL mode, zero-config)."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import DB_PATH


class TournamentDB:
    """Thin, deterministic SQLite wrapper for tournament state, bots, trades, and bracket."""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tournament_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                phase TEXT NOT NULL,
                current_round TEXT NOT NULL,
                round_started_at REAL NOT NULL,
                round_ends_at REAL NOT NULL,
                usd_inr_rate REAL NOT NULL,
                initial_capital_inr REAL NOT NULL,
                initial_capital_usd REAL NOT NULL,
                champion_bot_id INTEGER,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS bots (
                id INTEGER PRIMARY KEY,
                name TEXT UNIQUE NOT NULL,
                archetype TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                direction_bias TEXT NOT NULL,
                preferred_leverage INTEGER NOT NULL,
                avoid_new_tokens INTEGER NOT NULL,
                config_json TEXT NOT NULL,
                seed INTEGER,
                status TEXT NOT NULL,
                equity_usd REAL NOT NULL,
                realized_pnl_usd REAL NOT NULL DEFAULT 0.0,
                unrealized_pnl_usd REAL NOT NULL DEFAULT 0.0,
                pnl_pct REAL NOT NULL DEFAULT 0.0,
                wins INTEGER NOT NULL DEFAULT 0,
                losses INTEGER NOT NULL DEFAULT 0,
                long_trades INTEGER NOT NULL DEFAULT 0,
                short_trades INTEGER NOT NULL DEFAULT 0,
                max_leverage_used INTEGER NOT NULL DEFAULT 0,
                liquidated_at REAL,
                equity_history_json TEXT NOT NULL DEFAULT '[]'
            );

            CREATE TABLE IF NOT EXISTS positions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bot_id INTEGER NOT NULL,
                round_code TEXT NOT NULL,
                coin TEXT NOT NULL,
                side TEXT NOT NULL,
                entry_price REAL NOT NULL,
                mark_price REAL NOT NULL,
                qty REAL NOT NULL,
                margin_usd REAL NOT NULL,
                notional_usd REAL NOT NULL,
                leverage INTEGER NOT NULL,
                liquidation_price REAL NOT NULL,
                stop_loss_price REAL NOT NULL,
                take_profit_price REAL NOT NULL,
                trailing_stop_pct REAL NOT NULL,
                peak_price REAL NOT NULL,
                unrealized_pnl_usd REAL NOT NULL DEFAULT 0.0,
                is_new_token INTEGER NOT NULL DEFAULT 0,
                opened_at REAL NOT NULL,
                UNIQUE(bot_id, coin)
            );

            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bot_id INTEGER NOT NULL,
                bot_name TEXT NOT NULL,
                round_code TEXT NOT NULL,
                coin TEXT NOT NULL,
                side TEXT NOT NULL,
                action TEXT NOT NULL,
                entry_price REAL NOT NULL,
                exit_price REAL,
                qty REAL NOT NULL,
                margin_usd REAL NOT NULL,
                notional_usd REAL NOT NULL,
                leverage INTEGER NOT NULL,
                fee_usd REAL NOT NULL,
                pnl_usd REAL NOT NULL DEFAULT 0.0,
                is_new_token INTEGER NOT NULL DEFAULT 0,
                reason TEXT NOT NULL,
                timestamp REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS matchups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                round_code TEXT NOT NULL,
                match_index INTEGER NOT NULL,
                bot_a_id INTEGER NOT NULL,
                bot_b_id INTEGER NOT NULL,
                bot_a_seed INTEGER NOT NULL,
                bot_b_seed INTEGER NOT NULL,
                bot_a_pnl_pct REAL NOT NULL DEFAULT 0.0,
                bot_b_pnl_pct REAL NOT NULL DEFAULT 0.0,
                bot_a_equity_usd REAL NOT NULL DEFAULT 0.0,
                bot_b_equity_usd REAL NOT NULL DEFAULT 0.0,
                winner_id INTEGER,
                is_upset INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'ACTIVE',
                started_at REAL NOT NULL,
                ended_at REAL,
                UNIQUE(round_code, match_index)
            );

            CREATE TABLE IF NOT EXISTS kill_feed (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                message TEXT NOT NULL,
                coin TEXT,
                bot_id INTEGER,
                seed INTEGER,
                timestamp REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS market_snapshot (
                coin TEXT PRIMARY KEY,
                mark_px REAL NOT NULL,
                day_volume_usd REAL NOT NULL,
                funding_rate REAL NOT NULL,
                max_leverage INTEGER NOT NULL,
                is_new_token INTEGER NOT NULL DEFAULT 0,
                change_15m_pct REAL NOT NULL DEFAULT 0.0,
                updated_at REAL NOT NULL
            );
            """
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def seed_bots(self, bots: List[Dict[str, Any]], initial_usd: float) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM positions")
            self.conn.execute("DELETE FROM trades")
            self.conn.execute("DELETE FROM matchups")
            self.conn.execute("DELETE FROM kill_feed")
            self.conn.execute("DELETE FROM bots")
            for b in bots:
                self.conn.execute(
                    """
                    INSERT INTO bots (
                        id, name, archetype, timeframe, direction_bias, preferred_leverage,
                        avoid_new_tokens, config_json, seed, status, equity_usd,
                        realized_pnl_usd, unrealized_pnl_usd, pnl_pct, equity_history_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, 'ALIVE', ?, 0.0, 0.0, 0.0, ?)
                    """,
                    (
                        b["id"],
                        b["name"],
                        b["archetype"],
                        b["timeframe"],
                        b["direction_bias"],
                        int(b["preferred_leverage"]),
                        1 if b.get("avoid_new_tokens", False) else 0,
                        json.dumps(b),
                        initial_usd,
                        json.dumps([round(initial_usd, 4)]),
                    ),
                )

    def upsert_tournament_state(
        self,
        phase: str,
        current_round: str,
        round_started_at: float,
        round_ends_at: float,
        usd_inr_rate: float,
        initial_capital_inr: float,
        initial_capital_usd: float,
        champion_bot_id: Optional[int] = None,
    ) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO tournament_state (
                    id, phase, current_round, round_started_at, round_ends_at,
                    usd_inr_rate, initial_capital_inr, initial_capital_usd, champion_bot_id, updated_at
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    phase = excluded.phase,
                    current_round = excluded.current_round,
                    round_started_at = excluded.round_started_at,
                    round_ends_at = excluded.round_ends_at,
                    usd_inr_rate = excluded.usd_inr_rate,
                    initial_capital_inr = excluded.initial_capital_inr,
                    initial_capital_usd = excluded.initial_capital_usd,
                    champion_bot_id = COALESCE(excluded.champion_bot_id, tournament_state.champion_bot_id),
                    updated_at = excluded.updated_at
                """,
                (
                    phase,
                    current_round,
                    round_started_at,
                    round_ends_at,
                    usd_inr_rate,
                    initial_capital_inr,
                    initial_capital_usd,
                    champion_bot_id,
                    time.time(),
                ),
            )

    def log_kill_event(
        self,
        event_type: str,
        message: str,
        coin: Optional[str] = None,
        bot_id: Optional[int] = None,
        seed: Optional[int] = None,
    ) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO kill_feed (event_type, message, coin, bot_id, seed, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
                (event_type, message, coin, bot_id, seed, time.time()),
            )

    def get_state_snapshot(self) -> Dict[str, Any]:
        st = self.conn.execute("SELECT * FROM tournament_state WHERE id = 1").fetchone()
        bots = [dict(r) for r in self.conn.execute("SELECT * FROM bots ORDER BY COALESCE(seed, 999), pnl_pct DESC, id ASC")]
        for b in bots:
            b["config"] = json.loads(b.pop("config_json"))
            b["equity_history"] = json.loads(b.pop("equity_history_json"))
        positions = [dict(r) for r in self.conn.execute("SELECT * FROM positions ORDER BY opened_at DESC")]
        matchups = [dict(r) for r in self.conn.execute("SELECT * FROM matchups ORDER BY id ASC")]
        kill_feed = [dict(r) for r in self.conn.execute("SELECT * FROM kill_feed ORDER BY id DESC LIMIT 60")]
        trades = [dict(r) for r in self.conn.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 120")]
        markets = [dict(r) for r in self.conn.execute("SELECT * FROM market_snapshot ORDER BY day_volume_usd DESC")]

        return {
            "tournament": dict(st) if st else None,
            "bots": bots,
            "positions": positions,
            "matchups": matchups,
            "kill_feed": kill_feed,
            "recent_trades": trades,
            "markets": markets,
            "server_time": time.time(),
        }

    def get_bot_detail(self, bot_id: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM bots WHERE id = ?", (bot_id,)).fetchone()
        if not row:
            return None
        bot = dict(row)
        bot["config"] = json.loads(bot.pop("config_json"))
        bot["equity_history"] = json.loads(bot.pop("equity_history_json"))
        bot["open_positions"] = [
            dict(r) for r in self.conn.execute("SELECT * FROM positions WHERE bot_id = ?", (bot_id,))
        ]
        bot["trade_history"] = [
            dict(r) for r in self.conn.execute(
                "SELECT * FROM trades WHERE bot_id = ? ORDER BY id DESC LIMIT 100", (bot_id,)
            )
        ]
        return bot
