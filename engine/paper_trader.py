"""Stateful SavageBlade Paper Trading Engine & Shadow Comparison Lab.

Runs two persistent paper-trading tracks in SQLite without altering SavageBlade's core strategy:
1. primary: Live-Parity SavageBlade (exact preferred coins, $3M 24h volume gate, 21d age gate,
   l2Book spread/depth guard, 0.045% taker fees, simulated/book slippage, sub-second WS exits).
2. shadow: Broad-Meme Shadow Benchmark (same core strategy & 21d age gate, relaxed $750K
   24h volume gate across the established meme universe for A/B comparison).
"""

from __future__ import annotations

import asyncio
import datetime
import time
from typing import Any, Dict, List, Optional, Tuple

import aiohttp

from config import (
    DEFAULT_DAILY_COOLDOWN_MIN,
    DEFAULT_DAILY_MAX_DRAWDOWN_PCT,
    DEFAULT_MAX_SLIPPAGE_BPS,
    DEFAULT_MAX_SPREAD_BPS,
    NEW_TOKEN_MIN_24H_VOLUME_USD,
    NEW_TOKEN_MIN_LISTING_DAYS,
    NEW_TOKEN_SIZE_MULTIPLIER,
    NEW_TOKEN_TRAIL_MULTIPLIER,
    MIN_ORDER_NOTIONAL_USD,
    SHADOW_MIN_24H_VOLUME_USD,
    SIMULATED_BASE_SLIPPAGE_BPS,
    TAKER_FEE_RATE,
    TournamentConfig,
    get_env_float,
    get_env_int,
)
from engine.db import TournamentDB
from engine.hyperliquid_feed import HyperliquidFeed, evaluate_l2_execution, rank_coins_by_liquidity
from engine.indicators import evaluate_strategy_signal


def _utc_day(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime("%Y-%m-%d")


class PaperTrader:
    """Persistent dual-track paper trader for the winning SavageBlade strategy."""

    def __init__(
        self,
        db: TournamentDB,
        feed: HyperliquidFeed,
        bot_cfg: Dict[str, Any],
        cfg: Optional[TournamentConfig] = None,
    ) -> None:
        self.db = db
        self.feed = feed
        self.bot_cfg = dict(bot_cfg)
        self.cfg = cfg or TournamentConfig()
        self.max_spread_bps = get_env_float("MAX_SPREAD_BPS", DEFAULT_MAX_SPREAD_BPS)
        self.max_slippage_bps = get_env_float("MAX_SLIPPAGE_BPS", DEFAULT_MAX_SLIPPAGE_BPS)
        self.daily_max_drawdown_pct = get_env_float("DAILY_MAX_DRAWDOWN_PCT", DEFAULT_DAILY_MAX_DRAWDOWN_PCT)
        self.daily_cooldown_sec = get_env_int("DAILY_COOLDOWN_MIN", DEFAULT_DAILY_COOLDOWN_MIN) * 60
        self.shadow_min_vol_usd = get_env_float("SHADOW_MIN_24H_VOLUME_USD", SHADOW_MIN_24H_VOLUME_USD)
        self._last_trade_ts: Dict[str, float] = {}
        self._last_pos_write_ts: Dict[int, float] = {}
        self._last_history_ts: Dict[str, float] = {}
        self._last_guard_log_ts: Dict[str, float] = {}
        self._lock = asyncio.Lock()

        preferred = list(self.bot_cfg.get("preferred_coins", []))
        universe_coins = list(preferred)
        for c in self.cfg.memecoins:
            if c not in universe_coins:
                universe_coins.append(c)

        self.variants: Dict[str, Dict[str, Any]] = {
            "primary": {
                "variant": "primary",
                "label": "SavageBlade · Live-Parity",
                "subtitle": "Liquidity-ranked rotation across established memecoins ($3M 24h vol gate) & l2Book guard",
                "min_24h_volume_usd": NEW_TOKEN_MIN_24H_VOLUME_USD,
                "min_listing_days": NEW_TOKEN_MIN_LISTING_DAYS,
                "coins": universe_coins,
            },
            "shadow": {
                "variant": "shadow",
                "label": "SavageBlade · Broad-Meme Shadow",
                "subtitle": "Liquidity-ranked A/B benchmark ($750K established-meme gate across watchlist)",
                "min_24h_volume_usd": self.shadow_min_vol_usd,
                "min_listing_days": NEW_TOKEN_MIN_LISTING_DAYS,
                "coins": universe_coins,
            },
        }

    def ensure_initialized(self, now: Optional[float] = None) -> None:
        now = now or time.time()
        init_usd = self.cfg.initial_capital_usd
        day_str = _utc_day(now)
        with self.db.conn:
            for key, meta in self.variants.items():
                existing = self.db.conn.execute(
                    "SELECT variant FROM paper_accounts WHERE variant = ?", (key,)
                ).fetchone()
                if existing:
                    continue
                self.db.conn.execute(
                    """
                    INSERT INTO paper_accounts (
                        variant, label, subtitle, bot_id, bot_name,
                        initial_capital_usd, usd_inr_rate, equity_usd,
                        realized_pnl_usd, unrealized_pnl_usd, peak_equity_usd,
                        max_drawdown_pct, daily_start_equity_usd, daily_date,
                        cooldown_until, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0.0, 0.0, ?, 0.0, ?, ?, 0.0, 'ACTIVE', ?, ?)
                    """,
                    (
                        key,
                        meta["label"],
                        meta["subtitle"],
                        int(self.bot_cfg.get("id", 67)),
                        str(self.bot_cfg.get("name", "SavageBlade")),
                        init_usd,
                        self.cfg.usd_inr_rate,
                        init_usd,
                        init_usd,
                        init_usd,
                        day_str,
                        now,
                        now,
                    ),
                )
                self.db.conn.execute(
                    "INSERT INTO paper_equity_history (variant, equity_usd, unrealized_pnl_usd, drawdown_pct, timestamp) VALUES (?, ?, 0.0, 0.0, ?)",
                    (key, init_usd, now),
                )
                self._log_event_unlocked(
                    key,
                    "ENGINE_INIT",
                    None,
                    f"Paper ledger initialized with ₹{self.cfg.initial_capital_inr:,.0f} (${init_usd:.2f} USDC)",
                    now,
                )

    def _log_event_unlocked(
        self,
        variant: str,
        event_type: str,
        coin: Optional[str],
        message: str,
        now: float,
    ) -> None:
        self.db.conn.execute(
            "INSERT INTO paper_events (variant, event_type, coin, message, timestamp) VALUES (?, ?, ?, ?, ?)",
            (variant, event_type, coin, message, now),
        )

    def _log_guard_throttled(
        self,
        variant: str,
        event_type: str,
        coin: str,
        message: str,
        now: float,
        min_interval_sec: float = 300.0,
    ) -> None:
        key = f"{variant}:{event_type}:{coin}"
        if now - self._last_guard_log_ts.get(key, 0.0) < min_interval_sec:
            return
        self._last_guard_log_ts[key] = now
        with self.db.conn:
            self._log_event_unlocked(variant, event_type, coin, message, now)

    def _free_cash_usd(self, variant: str, equity_usd: float) -> float:
        locked = self.db.conn.execute(
            "SELECT COALESCE(SUM(margin_usd), 0.0) AS m FROM paper_positions WHERE variant = ?",
            (variant,),
        ).fetchone()["m"]
        return max(0.0, equity_usd - float(locked))

    def _roll_daily_and_check_breaker(self, variant: str, now: float, books_by_coin: Optional[Dict[str, Any]] = None) -> bool:
        """Roll UTC day baseline and enforce daily max-drawdown circuit breaker. Returns True if trading paused."""
        acct = self.db.conn.execute("SELECT * FROM paper_accounts WHERE variant = ?", (variant,)).fetchone()
        if not acct:
            return True

        today = _utc_day(now)
        equity = float(acct["equity_usd"])
        status = acct["status"]
        cooldown_until = float(acct["cooldown_until"])
        daily_start = float(acct["daily_start_equity_usd"])

        if acct["daily_date"] != today:
            daily_start = max(equity, 0.01)
            new_status = "ACTIVE" if status == "PAUSED_DRAWDOWN" and now >= cooldown_until else status
            with self.db.conn:
                self.db.conn.execute(
                    "UPDATE paper_accounts SET daily_date = ?, daily_start_equity_usd = ?, status = ?, updated_at = ? WHERE variant = ?",
                    (today, daily_start, new_status, now, variant),
                )
            status = new_status

        if status == "PAUSED_DRAWDOWN":
            if now >= cooldown_until and acct["daily_date"] == today:
                with self.db.conn:
                    self.db.conn.execute(
                        "UPDATE paper_accounts SET status = 'ACTIVE', daily_start_equity_usd = ?, updated_at = ? WHERE variant = ?",
                        (max(equity, 0.01), now, variant),
                    )
                    self._log_event_unlocked(variant, "BREAKER_RESUMED", None, "Daily drawdown cooldown elapsed; paper trading resumed.", now)
                return False
            return True

        if daily_start > 0.0:
            daily_dd_pct = ((daily_start - equity) / daily_start) * 100.0
            if daily_dd_pct >= self.daily_max_drawdown_pct:
                open_pos = self.db.conn.execute(
                    "SELECT * FROM paper_positions WHERE variant = ?", (variant,)
                ).fetchall()
                for pos in open_pos:
                    mkt = self.feed.markets.get(pos["coin"])
                    px = float(mkt["mark_px"]) if mkt else float(pos["mark_price"])
                    book = (books_by_coin or {}).get(pos["coin"]) or self.feed.l2_books.get(pos["coin"])
                    self._close_position(pos, px, "CLOSE", "DRAWDOWN_BREAKER", now, liquidated=False, book=book)

                with self.db.conn:
                    self.db.conn.execute(
                        "UPDATE paper_accounts SET status = 'PAUSED_DRAWDOWN', cooldown_until = ?, updated_at = ? WHERE variant = ?",
                        (now + self.daily_cooldown_sec, now, variant),
                    )
                    self._log_event_unlocked(
                        variant,
                        "DRAWDOWN_BREAKER",
                        None,
                        f"Daily drawdown {daily_dd_pct:.2f}% hit {self.daily_max_drawdown_pct:.1f}% limit; paused for {self.daily_cooldown_sec // 60}m.",
                        now,
                    )
                self._recompute_account(variant, now, record_history=True)
                return True

        return status != "ACTIVE"

    def _compute_simulated_exit_fill(
        self,
        side: str,
        mark_px: float,
        notional_usd: float,
        book: Optional[Dict[str, Any]],
    ) -> Tuple[float, float]:
        exit_side = "SHORT" if side == "LONG" else "LONG"
        if book:
            check = evaluate_l2_execution(
                book,
                exit_side,
                notional_usd,
                max_spread_bps=max(self.max_spread_bps * 4.0, 150.0),
                max_slippage_bps=max(self.max_slippage_bps * 4.0, 200.0),
            )
            if check.get("vwap_px"):
                return float(check["vwap_px"]), float(check["slippage_bps"])
        slip_bps = SIMULATED_BASE_SLIPPAGE_BPS
        slip_frac = slip_bps / 10_000.0
        fill_px = mark_px * (1.0 - slip_frac) if side == "LONG" else mark_px * (1.0 + slip_frac)
        return fill_px, slip_bps

    def check_exits(
        self,
        now: Optional[float] = None,
        books_by_coin: Optional[Dict[str, Any]] = None,
        persist_marks: bool = True,
    ) -> int:
        """Evaluate all open paper positions for liquidation, SL, TP, or trailing stop. Returns exits count."""
        now = now or time.time()
        positions = self.db.conn.execute("SELECT * FROM paper_positions").fetchall()
        exits = 0
        touched_variants: set[str] = set()

        for pos in positions:
            coin = pos["coin"]
            market = self.feed.markets.get(coin)
            if not market:
                continue
            mark_px = float(market["mark_px"])
            entry_px = float(pos["entry_price"])
            qty = float(pos["qty"])
            side = pos["side"]
            liq_px = float(pos["liquidation_price"])
            sl_px = float(pos["stop_loss_price"])
            tp_px = float(pos["take_profit_price"])
            trail_pct = float(pos["trailing_stop_pct"]) / 100.0

            upnl = (mark_px - entry_px) * qty if side == "LONG" else (entry_px - mark_px) * qty
            peak_px = max(float(pos["peak_price"]), mark_px) if side == "LONG" else min(float(pos["peak_price"]), mark_px)

            liquidated = (side == "LONG" and mark_px <= liq_px) or (side == "SHORT" and mark_px >= liq_px)
            if liquidated:
                self._close_position(pos, mark_px, "LIQUIDATED", "LIQUIDATED", now, liquidated=True)
                exits += 1
                touched_variants.add(pos["variant"])
                continue

            close_reason: Optional[str] = None
            if side == "LONG":
                trail_stop_px = peak_px * (1.0 - trail_pct)
                if mark_px >= tp_px:
                    close_reason = "TAKE_PROFIT"
                elif mark_px <= sl_px:
                    close_reason = "STOP_LOSS"
                elif peak_px > entry_px * 1.004 and mark_px <= trail_stop_px:
                    close_reason = "TRAILING_STOP"
            else:
                trail_stop_px = peak_px * (1.0 + trail_pct)
                if mark_px <= tp_px:
                    close_reason = "TAKE_PROFIT"
                elif mark_px >= sl_px:
                    close_reason = "STOP_LOSS"
                elif peak_px < entry_px * 0.996 and mark_px >= trail_stop_px:
                    close_reason = "TRAILING_STOP"

            if close_reason:
                book = (books_by_coin or {}).get(coin) or self.feed.l2_books.get(coin)
                self._close_position(pos, mark_px, "CLOSE", close_reason, now, liquidated=False, book=book)
                exits += 1
                touched_variants.add(pos["variant"])
            else:
                prev_mark = float(pos["mark_price"])
                move_frac = abs(mark_px - prev_mark) / max(1e-9, prev_mark)
                last_w = self._last_pos_write_ts.get(int(pos["id"]), 0.0)
                if persist_marks or move_frac >= 0.0005 or (now - last_w) >= 2.0:
                    with self.db.conn:
                        self.db.conn.execute(
                            "UPDATE paper_positions SET mark_price = ?, peak_price = ?, unrealized_pnl_usd = ? WHERE id = ?",
                            (mark_px, peak_px, upnl, pos["id"]),
                        )
                    self._last_pos_write_ts[int(pos["id"])] = now
                    touched_variants.add(pos["variant"])

        for variant in touched_variants:
            self._recompute_account(variant, now, record_history=(exits > 0))
        return exits

    def _close_position(
        self,
        pos: Any,
        mark_px: float,
        action: str,
        reason: str,
        now: float,
        liquidated: bool = False,
        book: Optional[Dict[str, Any]] = None,
    ) -> None:
        variant = pos["variant"]
        acct = self.db.conn.execute("SELECT * FROM paper_accounts WHERE variant = ?", (variant,)).fetchone()
        if not acct:
            return

        qty = float(pos["qty"])
        entry_px = float(pos["entry_price"])
        margin = float(pos["margin_usd"])
        side = pos["side"]
        est_notional = qty * mark_px

        if liquidated:
            exit_px = mark_px
            slip_bps = 0.0
            slip_usd = 0.0
            exit_fee = 0.0
            exit_notional = est_notional
            net_pnl = -margin
        else:
            exit_px, slip_bps = self._compute_simulated_exit_fill(side, mark_px, est_notional, book)
            exit_notional = qty * exit_px
            slip_usd = abs(exit_px - mark_px) * qty
            exit_fee = exit_notional * TAKER_FEE_RATE
            raw_pnl = (exit_px - entry_px) * qty if side == "LONG" else (entry_px - exit_px) * qty
            net_pnl = max(-margin, raw_pnl - exit_fee)

        hold_seconds = max(0.0, now - float(pos["opened_at"]))
        entry_fee = float(pos["entry_fee_usd"] or 0.0)
        rt_net_pnl = net_pnl - entry_fee
        is_win = rt_net_pnl > 0.0

        with self.db.conn:
            self.db.conn.execute("DELETE FROM paper_positions WHERE id = ?", (pos["id"],))
            self.db.conn.execute(
                """
                INSERT INTO paper_trades (
                    variant, coin, side, action, entry_price, exit_price,
                    qty, margin_usd, notional_usd, leverage, fee_usd, entry_fee_usd,
                    slippage_bps, slippage_usd, pnl_usd, hold_seconds,
                    is_new_token, reason, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    variant,
                    pos["coin"],
                    side,
                    action,
                    entry_px,
                    exit_px,
                    qty,
                    margin,
                    exit_notional,
                    int(pos["leverage"]),
                    exit_fee,
                    entry_fee,
                    slip_bps,
                    slip_usd,
                    net_pnl,
                    hold_seconds,
                    int(pos["is_new_token"]),
                    reason,
                    now,
                ),
            )
            self.db.conn.execute(
                """
                UPDATE paper_accounts SET
                    realized_pnl_usd = realized_pnl_usd + ?,
                    wins = wins + ?,
                    losses = losses + ?,
                    total_fees_usd = total_fees_usd + ?,
                    total_slippage_usd = total_slippage_usd + ?,
                    total_volume_usd = total_volume_usd + ?,
                    updated_at = ?
                WHERE variant = ?
                """,
                (
                    net_pnl,
                    1 if is_win else 0,
                    0 if is_win else 1,
                    exit_fee,
                    slip_usd,
                    exit_notional,
                    now,
                    variant,
                ),
            )
            self._log_event_unlocked(
                variant,
                "POSITION_CLOSE" if not liquidated else "LIQUIDATION",
                pos["coin"],
                f"Closed {pos['leverage']}x {side} {pos['coin']} ({reason}) | Net {net_pnl:+.2f} USDC | Slip {slip_bps:.1f}bps",
                now,
            )

    def _maybe_open_variant(
        self,
        variant: str,
        now: float,
        books_by_coin: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        acct = self.db.conn.execute("SELECT * FROM paper_accounts WHERE variant = ?", (variant,)).fetchone()
        if not acct or acct["status"] != "ACTIVE":
            return None

        cooldown = float(self.bot_cfg.get("params", {}).get("cooldown_sec", 60))
        if now - self._last_trade_ts.get(variant, 0.0) < cooldown:
            return None

        open_rows = self.db.conn.execute(
            "SELECT coin FROM paper_positions WHERE variant = ?", (variant,)
        ).fetchall()
        if len(open_rows) >= int(self.bot_cfg.get("max_open_positions", 1)):
            return None
        open_coins = {r["coin"] for r in open_rows}

        free_cash = self._free_cash_usd(variant, float(acct["equity_usd"]))
        if free_cash < 1.50:
            return None

        meta = self.variants[variant]
        min_vol = float(meta["min_24h_volume_usd"])
        min_days = int(meta["min_listing_days"])
        eval_count = 0
        eligible_count = 0
        opened_coin: Optional[str] = None

        ranked_coins = rank_coins_by_liquidity(self.feed.markets, meta["coins"])
        for coin in ranked_coins:
            if coin in open_coins:
                continue
            market = self.feed.markets.get(coin)
            if not market:
                continue

            age_days = int(market.get("listing_age_days", 30))
            day_vol = float(market.get("day_volume_usd", 0.0))
            variant_is_new = age_days < min_days or day_vol < min_vol
            if not variant_is_new:
                eligible_count += 1
            variant_market = {**market, "is_new_token": variant_is_new}

            c1 = self.feed.candles_1m.get(coin, [])
            c5 = self.feed.candles_5m.get(coin, [])
            eval_count += 1

            side, reason = evaluate_strategy_signal(self.bot_cfg, c1, c5, variant_market)
            if not side:
                if "BLOCKED_PARABOLIC_PUMP" in reason:
                    with self.db.conn:
                        self.db.conn.execute(
                            "UPDATE paper_accounts SET guard_blocks = guard_blocks + 1 WHERE variant = ?",
                            (variant,),
                        )
                    self._log_guard_throttled(
                        variant,
                        "PUMP_GUARD",
                        coin,
                        f"Blocked parabolic chase entry on {coin}",
                        now,
                    )
                continue

            max_lev = int(market.get("max_leverage", 5))
            eff_lev = max(1, min(int(self.bot_cfg["preferred_leverage"]), max_lev))
            raw_margin = free_cash * (float(self.bot_cfg["position_size_pct"]) / 100.0)
            if variant_is_new:
                raw_margin *= NEW_TOKEN_SIZE_MULTIPLIER

            notional = raw_margin * eff_lev
            if notional < MIN_ORDER_NOTIONAL_USD:
                if self.bot_cfg.get("auto_scale_min_notional", True) and not variant_is_new:
                    needed_margin = MIN_ORDER_NOTIONAL_USD / eff_lev
                    if needed_margin <= free_cash * 0.88:
                        raw_margin = needed_margin
                        notional = raw_margin * eff_lev
                    else:
                        continue
                else:
                    continue

            open_fee = notional * TAKER_FEE_RATE
            if raw_margin + open_fee > free_cash:
                raw_margin = max(0.0, free_cash - open_fee - 0.01)
                notional = raw_margin * eff_lev
                if notional < 10.02:
                    continue
                open_fee = notional * TAKER_FEE_RATE

            mark_px = float(market["mark_px"])
            book = (books_by_coin or {}).get(coin) or self.feed.l2_books.get(coin)
            if book:
                guard = evaluate_l2_execution(
                    book,
                    side,
                    notional,
                    max_spread_bps=self.max_spread_bps,
                    max_slippage_bps=self.max_slippage_bps,
                )
                if not guard["ok"]:
                    with self.db.conn:
                        self.db.conn.execute(
                            "UPDATE paper_accounts SET guard_blocks = guard_blocks + 1 WHERE variant = ?",
                            (variant,),
                        )
                    self._log_guard_throttled(
                        variant,
                        "L2_GUARD",
                        coin,
                        f"Orderbook guard blocked {side} {coin}: {guard['reason']}",
                        now,
                    )
                    continue
                entry_px = float(guard["vwap_px"])
                mid_ref = float(guard["mid_px"])
                slip_bps = float(guard["slippage_bps"])
            else:
                slip_bps = SIMULATED_BASE_SLIPPAGE_BPS
                slip_frac = slip_bps / 10_000.0
                mid_ref = mark_px
                entry_px = mark_px * (1.0 + slip_frac) if side == "LONG" else mark_px * (1.0 - slip_frac)

            qty = notional / entry_px
            slip_usd = abs(entry_px - mid_ref) * qty
            maint_rate = 1.0 / (2.0 * max_lev)
            margin_ratio = raw_margin / notional

            if side == "LONG":
                liq_px = entry_px * max(0.000001, 1.0 - margin_ratio + maint_rate + TAKER_FEE_RATE)
                sl_px = entry_px * (1.0 - float(self.bot_cfg["stop_loss_pct"]) / 100.0)
                tp_px = entry_px * (1.0 + float(self.bot_cfg["take_profit_pct"]) / 100.0)
            else:
                liq_px = entry_px * (1.0 + margin_ratio - maint_rate - TAKER_FEE_RATE)
                sl_px = entry_px * (1.0 + float(self.bot_cfg["stop_loss_pct"]) / 100.0)
                tp_px = entry_px * (1.0 - float(self.bot_cfg["take_profit_pct"]) / 100.0)

            trail_pct = float(self.bot_cfg["trailing_stop_pct"]) * (NEW_TOKEN_TRAIL_MULTIPLIER if variant_is_new else 1.0)

            with self.db.conn:
                self.db.conn.execute(
                    """
                    INSERT INTO paper_positions (
                        variant, coin, side, entry_price, mark_price, qty,
                        margin_usd, notional_usd, leverage, liquidation_price,
                        stop_loss_price, take_profit_price, trailing_stop_pct, peak_price,
                        unrealized_pnl_usd, entry_fee_usd, entry_slippage_usd, is_new_token, opened_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?, ?, ?)
                    """,
                    (
                        variant,
                        coin,
                        side,
                        entry_px,
                        mark_px,
                        qty,
                        raw_margin,
                        notional,
                        eff_lev,
                        liq_px,
                        sl_px,
                        tp_px,
                        trail_pct,
                        entry_px,
                        open_fee,
                        slip_usd,
                        1 if variant_is_new else 0,
                        now,
                    ),
                )
                self.db.conn.execute(
                    """
                    INSERT INTO paper_trades (
                        variant, coin, side, action, entry_price, exit_price,
                        qty, margin_usd, notional_usd, leverage, fee_usd,
                        slippage_bps, slippage_usd, pnl_usd, hold_seconds,
                        is_new_token, reason, timestamp
                    ) VALUES (?, ?, ?, 'OPEN', ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?, ?)
                    """,
                    (
                        variant,
                        coin,
                        side,
                        entry_px,
                        qty,
                        raw_margin,
                        notional,
                        eff_lev,
                        open_fee,
                        slip_bps,
                        slip_usd,
                        -open_fee,
                        1 if variant_is_new else 0,
                        reason,
                        now,
                    ),
                )
                col_trade = "long_trades" if side == "LONG" else "short_trades"
                self.db.conn.execute(
                    f"""
                    UPDATE paper_accounts SET
                        realized_pnl_usd = realized_pnl_usd - ?,
                        {col_trade} = {col_trade} + 1,
                        total_fees_usd = total_fees_usd + ?,
                        total_slippage_usd = total_slippage_usd + ?,
                        total_volume_usd = total_volume_usd + ?,
                        updated_at = ?
                    WHERE variant = ?
                    """,
                    (open_fee, open_fee, slip_usd, notional, now, variant),
                )
                self._log_event_unlocked(
                    variant,
                    "POSITION_OPEN",
                    coin,
                    f"Opened {eff_lev}x {side} {coin} (${notional:.2f} notional | Fee ${open_fee:.3f} | Slip {slip_bps:.1f}bps)",
                    now,
                )
            self._last_trade_ts[variant] = now
            opened_coin = coin
            break

        if eval_count > 0:
            with self.db.conn:
                self.db.conn.execute(
                    "UPDATE paper_accounts SET signals_evaluated = signals_evaluated + ? WHERE variant = ?",
                    (eval_count, variant),
                )
            if eligible_count == 0 and not opened_coin:
                self._log_guard_throttled(
                    variant,
                    "LIQUIDITY_GATE",
                    "ALL",
                    "No watchlist perpetuals currently meet institutional liquidity thresholds; standing by",
                    now,
                    min_interval_sec=3600.0,
                )
        return opened_coin

    def _recompute_account(self, variant: str, now: float, record_history: bool = False) -> None:
        acct = self.db.conn.execute("SELECT * FROM paper_accounts WHERE variant = ?", (variant,)).fetchone()
        if not acct:
            return
        upnl = float(
            self.db.conn.execute(
                "SELECT COALESCE(SUM(unrealized_pnl_usd), 0.0) AS u FROM paper_positions WHERE variant = ?",
                (variant,),
            ).fetchone()["u"]
        )
        init_usd = float(acct["initial_capital_usd"])
        real_pnl = float(acct["realized_pnl_usd"])
        equity = max(0.0, init_usd + real_pnl + upnl)
        peak = max(float(acct["peak_equity_usd"]), equity)
        cur_dd_pct = ((peak - equity) / peak) * 100.0 if peak > 0 else 0.0
        max_dd_pct = max(float(acct["max_drawdown_pct"]), cur_dd_pct)

        with self.db.conn:
            self.db.conn.execute(
                """
                UPDATE paper_accounts SET
                    usd_inr_rate = ?,
                    unrealized_pnl_usd = ?,
                    equity_usd = ?,
                    peak_equity_usd = ?,
                    max_drawdown_pct = ?,
                    updated_at = ?
                WHERE variant = ?
                """,
                (self.cfg.usd_inr_rate, upnl, equity, peak, max_dd_pct, now, variant),
            )
            last_h = self._last_history_ts.get(variant, 0.0)
            if record_history or (now - last_h) >= 60.0:
                self.db.conn.execute(
                    "INSERT INTO paper_equity_history (variant, equity_usd, unrealized_pnl_usd, drawdown_pct, timestamp) VALUES (?, ?, ?, ?, ?)",
                    (variant, round(equity, 4), round(upnl, 4), round(cur_dd_pct, 4), now),
                )
                self._last_history_ts[variant] = now

    def step_sync(
        self,
        now: Optional[float] = None,
        books_by_coin: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Synchronous simulation tick (used directly by unit tests or wrapped by step_async)."""
        now = now or time.time()
        self.ensure_initialized(now)
        self.check_exits(now, books_by_coin=books_by_coin, persist_marks=True)
        for variant in self.variants:
            if not self._roll_daily_and_check_breaker(variant, now, books_by_coin=books_by_coin):
                self._maybe_open_variant(variant, now, books_by_coin=books_by_coin)
            self._recompute_account(variant, now, record_history=False)

    async def step_async(self, session: aiohttp.ClientSession, now: Optional[float] = None) -> None:
        """Async paper trading tick that refreshes l2Book depth for active signals and open positions."""
        now = now or time.time()
        coins_to_book: set[str] = set()
        for row in self.db.conn.execute("SELECT DISTINCT coin FROM paper_positions").fetchall():
            coins_to_book.add(str(row["coin"]))

        # Pre-screen candidate coins in pure Python so l2Book REST calls only fire on live signals
        for meta in self.variants.values():
            min_vol = float(meta["min_24h_volume_usd"])
            min_days = int(meta["min_listing_days"])
            for coin in rank_coins_by_liquidity(self.feed.markets, meta["coins"]):
                if coin in coins_to_book:
                    continue
                market = self.feed.markets.get(coin)
                if not market:
                    continue
                age_days = int(market.get("listing_age_days", 30))
                day_vol = float(market.get("day_volume_usd", 0.0))
                variant_market = {**market, "is_new_token": (age_days < min_days or day_vol < min_vol)}
                side, _ = evaluate_strategy_signal(
                    self.bot_cfg,
                    self.feed.candles_1m.get(coin, []),
                    self.feed.candles_5m.get(coin, []),
                    variant_market,
                )
                if side:
                    coins_to_book.add(coin)

        if coins_to_book:
            await asyncio.gather(
                *(self.feed.fetch_l2_book(session, c, max_age_sec=3.0) for c in coins_to_book),
                return_exceptions=True,
            )

        async with self._lock:
            self.step_sync(now=now, books_by_coin=self.feed.l2_books)

    async def on_mids_tick(self, _updated_mids: Dict[str, float], now: float) -> None:
        """Sub-second Hyperliquid allMids WebSocket callback for instant SL/TP/trailing exits."""
        async with self._lock:
            has_open = self.db.conn.execute("SELECT 1 FROM paper_positions LIMIT 1").fetchone()
            if has_open:
                self.check_exits(now=now, books_by_coin=self.feed.l2_books, persist_marks=False)

    def get_snapshot(self) -> Dict[str, Any]:
        self.ensure_initialized()
        variants_out: Dict[str, Any] = {}
        now = time.time()

        for key in self.variants:
            acct = self.db.conn.execute("SELECT * FROM paper_accounts WHERE variant = ?", (key,)).fetchone()
            if not acct:
                continue
            a = dict(acct)
            fx = float(a["usd_inr_rate"] or self.cfg.usd_inr_rate)
            init_usd = float(a["initial_capital_usd"])
            equity = float(a["equity_usd"])
            peak = float(a["peak_equity_usd"])
            daily_start = float(a["daily_start_equity_usd"])
            net_pnl_usd = equity - init_usd
            total_return_pct = (net_pnl_usd / init_usd) * 100.0 if init_usd > 0 else 0.0
            cur_dd_pct = ((peak - equity) / peak) * 100.0 if peak > 0 else 0.0
            daily_pnl_usd = equity - daily_start
            daily_pnl_pct = (daily_pnl_usd / daily_start) * 100.0 if daily_start > 0 else 0.0

            closed = [
                dict(r)
                for r in self.db.conn.execute(
                    "SELECT * FROM paper_trades WHERE variant = ? AND action != 'OPEN' ORDER BY id DESC",
                    (key,),
                )
            ]
            all_trades = []
            for r in self.db.conn.execute(
                "SELECT * FROM paper_trades WHERE variant = ? ORDER BY id DESC LIMIT 120",
                (key,),
            ):
                td = dict(r)
                if td["action"] != "OPEN":
                    td["net_pnl_usd"] = round(float(td["pnl_usd"]) - float(td.get("entry_fee_usd") or 0.0), 4)
                else:
                    td["net_pnl_usd"] = round(float(td["pnl_usd"]), 4)
                all_trades.append(td)
            open_pos = [
                dict(r)
                for r in self.db.conn.execute(
                    "SELECT * FROM paper_positions WHERE variant = ? ORDER BY opened_at DESC",
                    (key,),
                )
            ]
            hist_rows = [
                dict(r)
                for r in self.db.conn.execute(
                    "SELECT equity_usd, unrealized_pnl_usd, drawdown_pct, timestamp FROM paper_equity_history WHERE variant = ? ORDER BY id DESC LIMIT 240",
                    (key,),
                )
            ]
            hist_rows.reverse()
            events = [
                dict(r)
                for r in self.db.conn.execute(
                    "SELECT * FROM paper_events WHERE variant = ? ORDER BY id DESC LIMIT 60",
                    (key,),
                )
            ]

            def _rt_pnl(t: Dict[str, Any]) -> float:
                return float(t["pnl_usd"]) - float(t.get("entry_fee_usd") or 0.0)

            rt_pnls = [_rt_pnl(t) for t in closed]
            win_pnls = [p for p in rt_pnls if p > 0]
            loss_pnls = [p for p in rt_pnls if p <= 0]
            gross_win = sum(win_pnls)
            gross_loss = abs(sum(loss_pnls))
            profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (99.9 if gross_win > 0 else 0.0)
            total_closed = len(closed)
            wins = len(win_pnls)
            losses = len(loss_pnls)
            win_rate_pct = (wins / total_closed) * 100.0 if total_closed > 0 else 0.0
            expectancy_usd = (sum(rt_pnls) / total_closed) if total_closed > 0 else 0.0
            avg_win_usd = (gross_win / wins) if wins > 0 else 0.0
            avg_loss_usd = -(gross_loss / losses) if losses > 0 else 0.0
            best_trade_usd = max(rt_pnls, default=0.0)
            worst_trade_usd = min(rt_pnls, default=0.0)
            avg_hold_sec = (
                sum(float(t["hold_seconds"]) for t in closed) / total_closed if total_closed > 0 else 0.0
            )
            avg_leverage = (
                sum(float(t["leverage"]) for t in closed) / total_closed if total_closed > 0 else float(self.bot_cfg.get("preferred_leverage", 0))
            )
            long_closed = [t for t in closed if t["side"] == "LONG"]
            short_closed = [t for t in closed if t["side"] == "SHORT"]
            long_wr = (
                sum(1 for t in long_closed if _rt_pnl(t) > 0) / len(long_closed) * 100.0
                if long_closed
                else 0.0
            )
            short_wr = (
                sum(1 for t in short_closed if _rt_pnl(t) > 0) / len(short_closed) * 100.0
                if short_closed
                else 0.0
            )
            long_pnl_usd = sum(_rt_pnl(t) for t in long_closed)
            short_pnl_usd = sum(_rt_pnl(t) for t in short_closed)

            # Win/Loss streaks in chronological order
            max_win_streak = 0
            max_loss_streak = 0
            cur_w = 0
            cur_l = 0
            current_streak = 0
            for t in reversed(closed):
                if _rt_pnl(t) > 0:
                    cur_w += 1
                    cur_l = 0
                    max_win_streak = max(max_win_streak, cur_w)
                    current_streak = cur_w
                else:
                    cur_l += 1
                    cur_w = 0
                    max_loss_streak = max(max_loss_streak, cur_l)
                    current_streak = -cur_l

            max_dd = float(a["max_drawdown_pct"])
            calmar_ratio = (total_return_pct / max_dd) if max_dd > 0.05 else 0.0
            fee_drag_pct = (float(a["total_fees_usd"]) / init_usd) * 100.0 if init_usd > 0 else 0.0

            slip_trades = [float(t["slippage_bps"]) for t in all_trades if t["action"] != "LIQUIDATED"]
            avg_slip_bps = (sum(slip_trades) / len(slip_trades)) if slip_trades else 0.0

            exit_reason_counts: Dict[str, int] = {}
            coin_map: Dict[str, Dict[str, Any]] = {}
            for t in closed:
                rsn = t["reason"]
                exit_reason_counts[rsn] = exit_reason_counts.get(rsn, 0) + 1
                c = t["coin"]
                cm = coin_map.setdefault(
                    c, {"coin": c, "trades": 0, "wins": 0, "losses": 0, "net_pnl_usd": 0.0, "volume_usd": 0.0}
                )
                rt = _rt_pnl(t)
                cm["trades"] += 1
                if rt > 0:
                    cm["wins"] += 1
                else:
                    cm["losses"] += 1
                cm["net_pnl_usd"] += rt
                cm["volume_usd"] += float(t["notional_usd"])

            per_coin_stats = sorted(
                [
                    {
                        **cm,
                        "win_rate_pct": (cm["wins"] / cm["trades"]) * 100.0 if cm["trades"] else 0.0,
                        "net_pnl_usd": round(cm["net_pnl_usd"], 4),
                        "volume_usd": round(cm["volume_usd"], 2),
                    }
                    for cm in coin_map.values()
                ],
                key=lambda x: x["net_pnl_usd"],
                reverse=True,
            )

            variants_out[key] = {
                "variant": key,
                "label": a["label"],
                "subtitle": a["subtitle"],
                "bot_id": a["bot_id"],
                "bot_name": a["bot_name"],
                "status": a["status"],
                "cooldown_remaining_sec": max(0, int(float(a["cooldown_until"]) - now)) if a["status"] == "PAUSED_DRAWDOWN" else 0,
                "initial_capital_usd": init_usd,
                "initial_capital_inr": round(init_usd * fx, 2),
                "usd_inr_rate": fx,
                "equity_usd": round(equity, 4),
                "equity_inr": round(equity * fx, 2),
                "net_pnl_usd": round(net_pnl_usd, 4),
                "total_return_pct": round(total_return_pct, 2),
                "realized_pnl_usd": round(float(a["realized_pnl_usd"]), 4),
                "unrealized_pnl_usd": round(float(a["unrealized_pnl_usd"]), 4),
                "peak_equity_usd": round(peak, 4),
                "max_drawdown_pct": round(float(a["max_drawdown_pct"]), 2),
                "current_drawdown_pct": round(cur_dd_pct, 2),
                "daily_pnl_usd": round(daily_pnl_usd, 4),
                "daily_pnl_pct": round(daily_pnl_pct, 2),
                "daily_limit_pct": self.daily_max_drawdown_pct,
                "total_closed_trades": total_closed,
                "open_positions_count": len(open_pos),
                "wins": wins,
                "losses": losses,
                "win_rate_pct": round(win_rate_pct, 2),
                "long_trades": int(a["long_trades"]),
                "short_trades": int(a["short_trades"]),
                "long_win_rate_pct": round(long_wr, 2),
                "short_win_rate_pct": round(short_wr, 2),
                "long_pnl_usd": round(long_pnl_usd, 4),
                "short_pnl_usd": round(short_pnl_usd, 4),
                "max_win_streak": max_win_streak,
                "max_loss_streak": max_loss_streak,
                "current_streak": current_streak,
                "calmar_ratio": round(calmar_ratio, 2),
                "fee_drag_pct": round(fee_drag_pct, 2),
                "avg_leverage": round(avg_leverage, 1),
                "profit_factor": round(profit_factor, 2),
                "expectancy_usd": round(expectancy_usd, 4),
                "avg_win_usd": round(avg_win_usd, 4),
                "avg_loss_usd": round(avg_loss_usd, 4),
                "best_trade_usd": round(best_trade_usd, 4),
                "worst_trade_usd": round(worst_trade_usd, 4),
                "avg_hold_seconds": round(avg_hold_sec, 1),
                "total_fees_usd": round(float(a["total_fees_usd"]), 4),
                "total_slippage_usd": round(float(a["total_slippage_usd"]), 4),
                "avg_slippage_bps": round(avg_slip_bps, 2),
                "total_volume_usd": round(float(a["total_volume_usd"]), 2),
                "signals_evaluated": int(a["signals_evaluated"]),
                "guard_blocks": int(a["guard_blocks"]),
                "exit_reason_counts": exit_reason_counts,
                "per_coin_stats": per_coin_stats,
                "equity_history": hist_rows,
                "open_positions": open_pos,
                "recent_trades": all_trades,
                "recent_events": events,
            }

        return {
            "bot_id": int(self.bot_cfg.get("id", 67)),
            "bot_name": str(self.bot_cfg.get("name", "SavageBlade")),
            "guards": {
                "ws_subsecond_exits": True,
                "l2book_depth_guard": True,
                "isolated_margin": True,
                "daily_drawdown_breaker": True,
                "anti_pump_filter": True,
                "taker_fee_pct": round(TAKER_FEE_RATE * 100.0, 3),
            },
            "variants": variants_out,
            "updated_at": now,
        }
