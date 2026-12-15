"""SQLite persistence layer for tournament.db (WAL mode, zero-config)."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import BOTS_JSON_PATH, DB_PATH


class TournamentDB:
    """Thin, deterministic SQLite wrapper for tournament state, bots, trades, rounds, and bracket."""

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
                prior_rounds_pnl_usd REAL NOT NULL DEFAULT 0.0,
                cumulative_pnl_usd REAL NOT NULL DEFAULT 0.0,
                cumulative_pnl_pct REAL NOT NULL DEFAULT 0.0,
                champion_prob_pct REAL NOT NULL DEFAULT 0.0,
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

            CREATE TABLE IF NOT EXISTS round_history (
                round_code TEXT PRIMARY KEY,
                phase TEXT NOT NULL,
                participants_count INTEGER NOT NULL,
                survivors_count INTEGER NOT NULL,
                liquidations_count INTEGER NOT NULL DEFAULT 0,
                upsets_count INTEGER NOT NULL DEFAULT 0,
                biggest_upset TEXT,
                top3_json TEXT NOT NULL,
                ended_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS bot_round_stats (
                bot_id INTEGER NOT NULL,
                round_code TEXT NOT NULL,
                seed INTEGER,
                starting_usd REAL NOT NULL,
                ending_usd REAL NOT NULL,
                pnl_usd REAL NOT NULL,
                pnl_pct REAL NOT NULL,
                trades_count INTEGER NOT NULL DEFAULT 0,
                wins INTEGER NOT NULL DEFAULT 0,
                losses INTEGER NOT NULL DEFAULT 0,
                outcome TEXT NOT NULL,
                updated_at REAL NOT NULL,
                PRIMARY KEY (bot_id, round_code)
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

            CREATE TABLE IF NOT EXISTS paper_accounts (
                variant TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                subtitle TEXT NOT NULL,
                bot_id INTEGER NOT NULL,
                bot_name TEXT NOT NULL,
                initial_capital_usd REAL NOT NULL,
                usd_inr_rate REAL NOT NULL,
                equity_usd REAL NOT NULL,
                realized_pnl_usd REAL NOT NULL DEFAULT 0.0,
                unrealized_pnl_usd REAL NOT NULL DEFAULT 0.0,
                peak_equity_usd REAL NOT NULL,
                max_drawdown_pct REAL NOT NULL DEFAULT 0.0,
                daily_start_equity_usd REAL NOT NULL,
                daily_date TEXT NOT NULL,
                cooldown_until REAL NOT NULL DEFAULT 0.0,
                wins INTEGER NOT NULL DEFAULT 0,
                losses INTEGER NOT NULL DEFAULT 0,
                long_trades INTEGER NOT NULL DEFAULT 0,
                short_trades INTEGER NOT NULL DEFAULT 0,
                total_fees_usd REAL NOT NULL DEFAULT 0.0,
                total_slippage_usd REAL NOT NULL DEFAULT 0.0,
                total_volume_usd REAL NOT NULL DEFAULT 0.0,
                signals_evaluated INTEGER NOT NULL DEFAULT 0,
                guard_blocks INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'ACTIVE',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS paper_positions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                variant TEXT NOT NULL,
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
                entry_fee_usd REAL NOT NULL DEFAULT 0.0,
                entry_slippage_usd REAL NOT NULL DEFAULT 0.0,
                is_new_token INTEGER NOT NULL DEFAULT 0,
                breakeven_trigger_pct REAL NOT NULL DEFAULT 1.5,
                breakeven_lock_pct REAL NOT NULL DEFAULT 0.4,
                trail_activate_pct REAL NOT NULL DEFAULT 2.8,
                breakeven_armed INTEGER NOT NULL DEFAULT 0,
                trail_armed INTEGER NOT NULL DEFAULT 0,
                time_stop_minutes INTEGER NOT NULL DEFAULT 240,
                atr_pct REAL NOT NULL DEFAULT 1.0,
                opened_at REAL NOT NULL,
                UNIQUE(variant, coin)
            );

            CREATE TABLE IF NOT EXISTS paper_legacy_archive (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                variant TEXT NOT NULL,
                bot_name TEXT NOT NULL,
                summary_json TEXT NOT NULL,
                archived_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS paper_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                variant TEXT NOT NULL,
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
                entry_fee_usd REAL NOT NULL DEFAULT 0.0,
                slippage_bps REAL NOT NULL DEFAULT 0.0,
                slippage_usd REAL NOT NULL DEFAULT 0.0,
                pnl_usd REAL NOT NULL DEFAULT 0.0,
                hold_seconds REAL NOT NULL DEFAULT 0.0,
                is_new_token INTEGER NOT NULL DEFAULT 0,
                reason TEXT NOT NULL,
                timestamp REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS paper_equity_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                variant TEXT NOT NULL,
                equity_usd REAL NOT NULL,
                unrealized_pnl_usd REAL NOT NULL DEFAULT 0.0,
                drawdown_pct REAL NOT NULL DEFAULT 0.0,
                timestamp REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS paper_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                variant TEXT NOT NULL,
                event_type TEXT NOT NULL,
                coin TEXT,
                message TEXT NOT NULL,
                timestamp REAL NOT NULL
            );
            """
        )
        # Safe additive migrations for older DB files
        existing_cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(bots)")}
        for col, ddl in (
            ("prior_rounds_pnl_usd", "REAL NOT NULL DEFAULT 0.0"),
            ("cumulative_pnl_usd", "REAL NOT NULL DEFAULT 0.0"),
            ("cumulative_pnl_pct", "REAL NOT NULL DEFAULT 0.0"),
            ("champion_prob_pct", "REAL NOT NULL DEFAULT 0.0"),
        ):
            if col not in existing_cols:
                self.conn.execute(f"ALTER TABLE bots ADD COLUMN {col} {ddl}")
        paper_trade_cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(paper_trades)")}
        if "entry_fee_usd" not in paper_trade_cols:
            self.conn.execute("ALTER TABLE paper_trades ADD COLUMN entry_fee_usd REAL NOT NULL DEFAULT 0.0")
        paper_pos_cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(paper_positions)")}
        for col, ddl in (
            ("breakeven_trigger_pct", "REAL NOT NULL DEFAULT 1.5"),
            ("breakeven_lock_pct", "REAL NOT NULL DEFAULT 0.4"),
            ("trail_activate_pct", "REAL NOT NULL DEFAULT 2.8"),
            ("breakeven_armed", "INTEGER NOT NULL DEFAULT 0"),
            ("trail_armed", "INTEGER NOT NULL DEFAULT 0"),
            ("time_stop_minutes", "INTEGER NOT NULL DEFAULT 240"),
            ("atr_pct", "REAL NOT NULL DEFAULT 1.0"),
        ):
            if col not in paper_pos_cols:
                self.conn.execute(f"ALTER TABLE paper_positions ADD COLUMN {col} {ddl}")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def seed_bots(self, bots: List[Dict[str, Any]], initial_usd: float) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM positions")
            self.conn.execute("DELETE FROM trades")
            self.conn.execute("DELETE FROM matchups")
            self.conn.execute("DELETE FROM round_history")
            self.conn.execute("DELETE FROM bot_round_stats")
            self.conn.execute("DELETE FROM kill_feed")
            self.conn.execute("DELETE FROM bots")
            for b in bots:
                self.conn.execute(
                    """
                    INSERT INTO bots (
                        id, name, archetype, timeframe, direction_bias, preferred_leverage,
                        avoid_new_tokens, config_json, seed, status, equity_usd,
                        realized_pnl_usd, unrealized_pnl_usd, pnl_pct,
                        prior_rounds_pnl_usd, cumulative_pnl_usd, cumulative_pnl_pct, champion_prob_pct,
                        equity_history_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, 'ALIVE', ?, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, ?)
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

    def restore_from_snapshot(self, snap: Dict[str, Any]) -> None:
        """Restore live tournament state, round history, and per-bot round stats from a snapshot."""
        t = snap["tournament"]
        init_usd = float(t["initial_capital_usd"])
        now = time.time()
        bots_detail = snap.get("bots_detail") or snap.get("bots") or []
        bots_fallback: Dict[int, Dict[str, Any]] = {}
        if BOTS_JSON_PATH.exists():
            try:
                for fb in json.loads(BOTS_JSON_PATH.read_text(encoding="utf-8")):
                    bots_fallback[int(fb["id"])] = fb
            except Exception:
                pass
        snap_round_history = snap.get("round_history") or []
        snap_bot_round_stats = snap.get("bot_round_stats") or []
        has_native_history = bool(snap_round_history or snap_bot_round_stats)

        with self.conn:
            for tbl in (
                "positions",
                "trades",
                "matchups",
                "round_history",
                "bot_round_stats",
                "kill_feed",
                "bots",
                "tournament_state",
            ):
                self.conn.execute(f"DELETE FROM {tbl}")

            self.conn.execute(
                """
                INSERT INTO tournament_state (
                    id, phase, current_round, round_started_at, round_ends_at,
                    usd_inr_rate, initial_capital_inr, initial_capital_usd, champion_bot_id, updated_at
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    t["phase"],
                    t["current_round"],
                    float(t["round_started_at"]),
                    float(t["round_ends_at"]),
                    float(t["usd_inr_rate"]),
                    float(t["initial_capital_inr"]),
                    init_usd,
                    t.get("champion_bot_id"),
                    now,
                ),
            )

            seen_trades = set()
            prelim_rows: List[Dict[str, Any]] = []

            for b in bots_detail:
                trade_history = b.get("trade_history", [])
                prelim_trades = [tr for tr in trade_history if tr.get("round_code") == "PRELIM"]
                prelim_pnl = sum(float(tr.get("pnl_usd", 0.0)) for tr in prelim_trades)
                prelim_wins = sum(
                    1 for tr in prelim_trades if tr.get("action") != "OPEN" and float(tr.get("pnl_usd", 0.0)) > 0
                )
                prelim_losses = sum(
                    1 for tr in prelim_trades if tr.get("action") != "OPEN" and float(tr.get("pnl_usd", 0.0)) <= 0
                )

                if "prior_rounds_pnl_usd" in b:
                    prior_pnl = float(b["prior_rounds_pnl_usd"])
                    cum_usd = float(b.get("cumulative_pnl_usd", prior_pnl + float(b.get("realized_pnl_usd", 0.0)) + float(b.get("unrealized_pnl_usd", 0.0))))
                else:
                    # Legacy pre-v2 fallback: reconstruct prior PnL from PRELIM trades
                    is_prelim_only = b.get("status") == "ELIMINATED" and (b.get("seed") or 999) > 64
                    if is_prelim_only:
                        prelim_pnl = float(b.get("realized_pnl_usd", prelim_pnl))
                        prior_pnl = 0.0
                        cum_usd = float(b["equity_usd"]) - init_usd
                    elif t["current_round"] != "PRELIM":
                        prior_pnl = prelim_pnl
                        cum_usd = prior_pnl + float(b.get("realized_pnl_usd", 0.0)) + float(b.get("unrealized_pnl_usd", 0.0))
                    else:
                        prior_pnl = 0.0
                        cum_usd = float(b["equity_usd"]) - init_usd

                cum_pct = float(b["cumulative_pnl_pct"]) if "cumulative_pnl_pct" in b else ((cum_usd / init_usd) * 100.0 if init_usd > 0 else 0.0)

                self.conn.execute(
                    """
                    INSERT INTO bots (
                        id, name, archetype, timeframe, direction_bias, preferred_leverage,
                        avoid_new_tokens, config_json, seed, status, equity_usd,
                        realized_pnl_usd, unrealized_pnl_usd, pnl_pct,
                        prior_rounds_pnl_usd, cumulative_pnl_usd, cumulative_pnl_pct, champion_prob_pct,
                        wins, losses, long_trades, short_trades, max_leverage_used,
                        liquidated_at, equity_history_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        b["id"],
                        b["name"],
                        b["archetype"],
                        b["timeframe"],
                        b["direction_bias"],
                        int(b["preferred_leverage"]),
                        int(b.get("avoid_new_tokens", 0)),
                        json.dumps(b.get("config") or bots_fallback.get(int(b["id"]), {})),
                        b.get("seed"),
                        b["status"],
                        float(b["equity_usd"]),
                        float(b.get("realized_pnl_usd", 0.0)),
                        float(b.get("unrealized_pnl_usd", 0.0)),
                        float(b.get("pnl_pct", 0.0)),
                        prior_pnl,
                        cum_usd,
                        cum_pct,
                        float(b.get("champion_prob_pct", 0.0)),
                        int(b.get("wins", 0)),
                        int(b.get("losses", 0)),
                        int(b.get("long_trades", 0)),
                        int(b.get("short_trades", 0)),
                        int(b.get("max_leverage_used", 0)),
                        b.get("liquidated_at"),
                        json.dumps(b.get("equity_history", [round(init_usd, 4)])),
                    ),
                )

                if not has_native_history and t["current_round"] != "PRELIM":
                    prelim_end = max(0.0, init_usd + prelim_pnl)
                    prelim_pct = ((prelim_end - init_usd) / init_usd) * 100.0 if init_usd > 0 else 0.0
                    prelim_outcome = "ADVANCED" if (b.get("seed") or 999) <= 64 else "ELIMINATED"
                    self.conn.execute(
                        """
                        INSERT OR REPLACE INTO bot_round_stats (
                            bot_id, round_code, seed, starting_usd, ending_usd,
                            pnl_usd, pnl_pct, trades_count, wins, losses, outcome, updated_at
                        ) VALUES (?, 'PRELIM', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            b["id"],
                            b.get("seed"),
                            init_usd,
                            prelim_end,
                            prelim_pnl,
                            prelim_pct,
                            len([tr for tr in prelim_trades if tr.get("action") == "OPEN"]),
                            prelim_wins,
                            prelim_losses,
                            prelim_outcome,
                            float(t["round_started_at"]),
                        ),
                    )
                    prelim_rows.append(
                        {
                            "bot_id": b["id"],
                            "name": b["name"],
                            "seed": b.get("seed"),
                            "archetype": b["archetype"],
                            "pnl_usd": round(prelim_pnl, 2),
                            "pnl_pct": round(prelim_pct, 2),
                            "ending_usd": round(prelim_end, 2),
                            "wins": prelim_wins,
                            "losses": prelim_losses,
                        }
                    )

                for tr in reversed(trade_history):
                    tid = tr.get("id")
                    if tid in seen_trades:
                        continue
                    seen_trades.add(tid)
                    self.conn.execute(
                        """
                        INSERT INTO trades (
                            bot_id, bot_name, round_code, coin, side, action, entry_price, exit_price,
                            qty, margin_usd, notional_usd, leverage, fee_usd, pnl_usd, is_new_token, reason, timestamp
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            tr["bot_id"],
                            tr["bot_name"],
                            tr["round_code"],
                            tr["coin"],
                            tr["side"],
                            tr["action"],
                            float(tr["entry_price"]),
                            tr.get("exit_price"),
                            float(tr["qty"]),
                            float(tr["margin_usd"]),
                            float(tr["notional_usd"]),
                            int(tr["leverage"]),
                            float(tr["fee_usd"]),
                            float(tr["pnl_usd"]),
                            int(tr.get("is_new_token", 0)),
                            tr["reason"],
                            float(tr["timestamp"]),
                        ),
                    )

            for rh in snap_round_history:
                self.conn.execute(
                    """
                    INSERT OR REPLACE INTO round_history (
                        round_code, phase, participants_count, survivors_count,
                        liquidations_count, upsets_count, biggest_upset, top3_json, ended_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rh["round_code"],
                        rh["phase"],
                        int(rh["participants_count"]),
                        int(rh["survivors_count"]),
                        int(rh.get("liquidations_count", 0)),
                        int(rh.get("upsets_count", 0)),
                        rh.get("biggest_upset"),
                        json.dumps(rh.get("top3", [])),
                        float(rh["ended_at"]),
                    ),
                )

            all_round_stats = list(snap_bot_round_stats)
            if not all_round_stats:
                for b in bots_detail:
                    all_round_stats.extend(b.get("round_stats", []))
            for rs in all_round_stats:
                self.conn.execute(
                    """
                    INSERT OR REPLACE INTO bot_round_stats (
                        bot_id, round_code, seed, starting_usd, ending_usd,
                        pnl_usd, pnl_pct, trades_count, wins, losses, outcome, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(rs["bot_id"]),
                        rs["round_code"],
                        rs.get("seed"),
                        float(rs["starting_usd"]),
                        float(rs["ending_usd"]),
                        float(rs["pnl_usd"]),
                        float(rs["pnl_pct"]),
                        int(rs.get("trades_count", 0)),
                        int(rs.get("wins", 0)),
                        int(rs.get("losses", 0)),
                        rs["outcome"],
                        float(rs["updated_at"]),
                    ),
                )

            if not has_native_history and t["current_round"] != "PRELIM" and prelim_rows:
                prelim_rows.sort(key=lambda r: (r["seed"] or 999))
                prelim_liqs = sum(
                    1
                    for tr in self.conn.execute("SELECT 1 FROM trades WHERE round_code = 'PRELIM' AND action = 'LIQUIDATED'")
                )
                self.conn.execute(
                    """
                    INSERT OR REPLACE INTO round_history (
                        round_code, phase, participants_count, survivors_count,
                        liquidations_count, upsets_count, biggest_upset, top3_json, ended_at
                    ) VALUES ('PRELIM', 'PRELIM', 100, 64, ?, 0, NULL, ?, ?)
                    """,
                    (prelim_liqs, json.dumps(prelim_rows[:3]), float(t["round_started_at"])),
                )

            for p in snap.get("positions", []):
                self.conn.execute(
                    """
                    INSERT INTO positions (
                        bot_id, round_code, coin, side, entry_price, mark_price, qty,
                        margin_usd, notional_usd, leverage, liquidation_price,
                        stop_loss_price, take_profit_price, trailing_stop_pct, peak_price,
                        unrealized_pnl_usd, is_new_token, opened_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        p["bot_id"],
                        p["round_code"],
                        p["coin"],
                        p["side"],
                        float(p["entry_price"]),
                        float(p["mark_price"]),
                        float(p["qty"]),
                        float(p["margin_usd"]),
                        float(p["notional_usd"]),
                        int(p["leverage"]),
                        float(p["liquidation_price"]),
                        float(p["stop_loss_price"]),
                        float(p["take_profit_price"]),
                        float(p["trailing_stop_pct"]),
                        float(p["peak_price"]),
                        float(p["unrealized_pnl_usd"]),
                        int(p.get("is_new_token", 0)),
                        float(p["opened_at"]),
                    ),
                )

            for m in snap.get("matchups", []):
                self.conn.execute(
                    """
                    INSERT INTO matchups (
                        round_code, match_index, bot_a_id, bot_b_id, bot_a_seed, bot_b_seed,
                        bot_a_pnl_pct, bot_b_pnl_pct, bot_a_equity_usd, bot_b_equity_usd,
                        winner_id, is_upset, status, started_at, ended_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        m["round_code"],
                        int(m["match_index"]),
                        int(m["bot_a_id"]),
                        int(m["bot_b_id"]),
                        int(m["bot_a_seed"]),
                        int(m["bot_b_seed"]),
                        float(m.get("bot_a_pnl_pct", 0.0)),
                        float(m.get("bot_b_pnl_pct", 0.0)),
                        float(m.get("bot_a_equity_usd", init_usd)),
                        float(m.get("bot_b_equity_usd", init_usd)),
                        m.get("winner_id"),
                        int(m.get("is_upset", 0)),
                        m["status"],
                        float(m["started_at"]),
                        m.get("ended_at"),
                    ),
                )

            for kf in reversed(snap.get("kill_feed", [])):
                self.conn.execute(
                    "INSERT INTO kill_feed (event_type, message, coin, bot_id, seed, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        kf["event_type"],
                        kf["message"],
                        kf.get("coin"),
                        kf.get("bot_id"),
                        kf.get("seed"),
                        float(kf["timestamp"]),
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
        bots = [
            dict(r)
            for r in self.conn.execute(
                "SELECT * FROM bots ORDER BY COALESCE(seed, 999), pnl_pct DESC, id ASC"
            )
        ]
        for b in bots:
            b["config"] = json.loads(b.pop("config_json"))
            b["equity_history"] = json.loads(b.pop("equity_history_json"))

        round_history = [
            dict(r) for r in self.conn.execute("SELECT * FROM round_history ORDER BY ended_at ASC")
        ]
        for rh in round_history:
            rh["top3"] = json.loads(rh.pop("top3_json"))

        bot_round_stats = [
            dict(r)
            for r in self.conn.execute(
                "SELECT * FROM bot_round_stats ORDER BY bot_id ASC, updated_at ASC"
            )
        ]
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
            "round_history": round_history,
            "bot_round_stats": bot_round_stats,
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
        bot["round_stats"] = [
            dict(r)
            for r in self.conn.execute(
                "SELECT * FROM bot_round_stats WHERE bot_id = ? ORDER BY updated_at ASC", (bot_id,)
            )
        ]
        return bot
