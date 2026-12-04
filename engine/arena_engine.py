"""Phase 3: 100-Bot Hunger Games Paper Engine, Bracket Manager & Live HTTP/WS API Server."""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import aiohttp
from aiohttp import web

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import (  # noqa: E402
    BOTS_JSON_PATH,
    DB_PATH,
    MIN_ORDER_NOTIONAL_USD,
    NEW_TOKEN_SIZE_MULTIPLIER,
    NEW_TOKEN_TRAIL_MULTIPLIER,
    TAKER_FEE_RATE,
    WEB_GUI_DIR,
    X_POSTS_DIR,
    TournamentConfig,
)
from engine.db import TournamentDB  # noqa: E402
from engine.generate_bots import generate_100_bots, save_bots  # noqa: E402
from engine.hyperliquid_feed import HyperliquidFeed  # noqa: E402
from engine.indicators import evaluate_strategy_signal  # noqa: E402
from engine.telegram_notifier import TelegramNotifier  # noqa: E402
from engine.x_content_generator import (  # noqa: E402
    generate_bracket_reveal_post,
    generate_champion_post,
    generate_final4_post,
    generate_kickoff_post,
    generate_prelim_post,
    generate_round_post,
    generate_upset_post,
)

ROUND_SEQUENCE = ["PRELIM", "R64", "R32", "S16", "E8", "F4", "FINALE"]


def build_standard_bracket_order(n: int = 64) -> List[int]:
    """Return standard single-elimination seeding order so #1 & #2 only meet in the Finale."""
    seeds = [1, 2]
    while len(seeds) < n:
        next_sum = len(seeds) * 2 + 1
        expanded: List[int] = []
        for s in seeds:
            expanded.append(s)
            expanded.append(next_sum - s)
        seeds = expanded
    return seeds


class ArenaEngine:
    """Autonomous 100-bot paper trading arena and bracket state machine."""

    def __init__(
        self,
        cfg: Optional[TournamentConfig] = None,
        db_path: Path = DB_PATH,
        bots_path: Path = BOTS_JSON_PATH,
    ) -> None:
        self.cfg = cfg or TournamentConfig()
        self.db = TournamentDB(db_path)
        self.bots_path = bots_path
        self.feed = HyperliquidFeed(self.cfg.memecoins)
        self.telegram = TelegramNotifier()
        self.ws_clients: Set[web.WebSocketResponse] = set()
        self._last_trade_ts: Dict[int, float] = {}
        self._last_heartbeat_ts: float = time.time()
        self._upset_posted: bool = False
        self._round_liquidations: int = 0
        self._running: bool = False

    async def initialize(self, reset_db: bool = False) -> None:
        async with aiohttp.ClientSession() as session:
            self.cfg.usd_inr_rate = await self.feed.fetch_usd_inr_rate(session)
            await self.feed.refresh_metadata(session, check_listing_age=True)
            await self.feed.refresh_candles(session)

        self._sync_market_snapshot()

        if not self.bots_path.exists():
            bots, src = await generate_100_bots(self.cfg, use_ai=True)
            save_bots(bots, self.bots_path)
            print(f"[Arena] Generated 100 bots via {src}")
        else:
            bots = json.loads(self.bots_path.read_text(encoding="utf-8"))

        existing_state = self.db.conn.execute("SELECT * FROM tournament_state WHERE id = 1").fetchone()
        if reset_db or not existing_state:
            now = time.time()
            dur_sec = self.cfg.round_durations_min["PRELIM"] * 60
            self.db.seed_bots(bots, self.cfg.initial_capital_usd)
            self.db.upsert_tournament_state(
                phase="PRELIM",
                current_round="PRELIM",
                round_started_at=now,
                round_ends_at=now + dur_sec,
                usd_inr_rate=self.cfg.usd_inr_rate,
                initial_capital_inr=self.cfg.initial_capital_inr,
                initial_capital_usd=self.cfg.initial_capital_usd,
            )
            self.db.log_kill_event(
                "ROUND_START",
                f"100 bots entered the Preliminary Arena with ₹{self.cfg.initial_capital_inr:,.0f} (${self.cfg.initial_capital_usd:.2f} USDC) each!",
            )
            p = generate_kickoff_post(len(bots))
            await self._push_x_post_telegram(p, view="all")

    @staticmethod
    def _extract_x_copy(path: Path) -> str:
        raw = path.read_text(encoding="utf-8")
        if "## Ready-to-Post X Copy" in raw and "## Exact Screenshot" in raw:
            after = raw.split("## Ready-to-Post X Copy", 1)[1]
            return after.split("## Exact Screenshot", 1)[0].strip()
        return raw.strip()

    async def _push_x_post_telegram(
        self,
        path: Path,
        view: str = "all",
        bot_id: Optional[int] = None,
    ) -> None:
        if not self.telegram.enabled:
            return
        try:
            x_copy = self._extract_x_copy(path)
            dashboard_url = os.getenv(
                "PUBLIC_DASHBOARD_URL", "https://hunger-games-arena-production.up.railway.app"
            ).strip()

            # Option A: Cloudflare Browser Rendering REST API (free tier) — capture all 3 views
            cf_acc = os.getenv("CF_ACCOUNT_ID", "").strip()
            cf_tok = os.getenv("CF_API_TOKEN", "").strip()
            if cf_acc and cf_tok and dashboard_url:
                views_to_capture = ["bracket", "leaderboard", "inspector"] if view == "all" else [view]
                cf_url = f"https://api.cloudflare.com/client/v4/accounts/{cf_acc}/browser-rendering/screenshot"
                headers = {"Authorization": f"Bearer {cf_tok}", "Content-Type": "application/json"}
                photos: List[tuple[str, bytes]] = []
                try:
                    async with aiohttp.ClientSession() as session:
                        for v in views_to_capture:
                            if v == "bracket":
                                tab_js = (
                                    "setTimeout(() => {"
                                    " const br = document.querySelector('button.tab-btn[data-tab=\"bracket\"]');"
                                    " if (br) br.click();"
                                    " const z = document.getElementById('zoom-fit-btn');"
                                    " if (z && z.textContent.includes('Compact')) z.click();"
                                    "}, 1200);"
                                )
                            elif v == "leaderboard":
                                tab_js = (
                                    "setTimeout(() => {"
                                    " const lb = document.querySelector('button.tab-btn[data-tab=\"leaderboard\"]');"
                                    " if (lb) lb.click();"
                                    "}, 1200);"
                                )
                            else:
                                tab_js = (
                                    "setTimeout(() => {"
                                    " const lb = document.querySelector('button.tab-btn[data-tab=\"leaderboard\"]');"
                                    " if (lb) lb.click();"
                                    f" setTimeout(() => {{ const r = document.querySelector('#leaderboard-body tr[data-bot-id=\"{bot_id or ''}\"]') || document.querySelector('#leaderboard-body tr[data-bot-id]'); if (r) r.click(); }}, 450);"
                                    "}, 1200);"
                                )
                            cf_payload = {
                                "url": dashboard_url,
                                "viewport": {"width": 1680, "height": 950, "deviceScaleFactor": 2},
                                "gotoOptions": {"waitUntil": "networkidle0", "timeout": 30000},
                                "addScriptTag": [{"content": tab_js}],
                                "waitForTimeout": 2600,
                            }
                            async with session.post(cf_url, json=cf_payload, headers=headers, timeout=45) as resp:
                                if resp.status == 200 and resp.content_type.startswith("image/"):
                                    photos.append((v, await resp.read()))
                                else:
                                    break
                    if photos and await self.telegram.send_media_group(photos, caption=x_copy):
                        return
                except Exception:
                    pass

            # Option B: GitHub Actions Playwright dispatch (Student Pro 3,000 min/mo free)
            gh_tok = os.getenv("GH_DISPATCH_TOKEN", "").strip()
            gh_repo = os.getenv("GH_REPO", "unknown7lc/Memecoin-Bot-Hunger-Games").strip()
            if gh_tok and gh_repo and dashboard_url:
                try:
                    gh_url = f"https://api.github.com/repos/{gh_repo}/dispatches"
                    gh_headers = {
                        "Authorization": f"Bearer {gh_tok}",
                        "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28",
                    }
                    gh_payload = {
                        "event_type": "x-milestone",
                        "client_payload": {
                            "view": "all",
                            "bot_id": str(bot_id) if bot_id else "",
                            "caption": x_copy[:1000],
                            "url": dashboard_url,
                        },
                    }
                    async with aiohttp.ClientSession() as session:
                        async with session.post(gh_url, json=gh_payload, headers=gh_headers, timeout=15) as resp:
                            if resp.status in (200, 204):
                                return
                except Exception:
                    pass

            # Option C: Fallback text delivery if screenshot triggers aren't configured
            text = html.escape(path.read_text(encoding="utf-8")[:3500])
            await self.telegram.send(f"<b>X Draft Ready ({html.escape(path.name)})</b>\n\n{text}")
        except Exception:
            pass

    def _sync_market_snapshot(self) -> None:
        with self.db.conn:
            for coin, m in self.feed.markets.items():
                self.db.conn.execute(
                    """
                    INSERT INTO market_snapshot (
                        coin, mark_px, day_volume_usd, funding_rate, max_leverage, is_new_token, change_15m_pct, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(coin) DO UPDATE SET
                        mark_px = excluded.mark_px,
                        day_volume_usd = excluded.day_volume_usd,
                        funding_rate = excluded.funding_rate,
                        max_leverage = excluded.max_leverage,
                        is_new_token = excluded.is_new_token,
                        change_15m_pct = excluded.change_15m_pct,
                        updated_at = excluded.updated_at
                    """,
                    (
                        coin,
                        m["mark_px"],
                        m["day_volume_usd"],
                        m["funding_rate"],
                        m["max_leverage"],
                        1 if m["is_new_token"] else 0,
                        m.get("change_15m_pct", 0.0),
                        m["updated_at"],
                    ),
                )

    def _active_bot_ids_for_round(self, current_round: str) -> List[int]:
        if current_round == "PRELIM":
            rows = self.db.conn.execute("SELECT id FROM bots WHERE status = 'ALIVE'").fetchall()
            return [r["id"] for r in rows]
        rows = self.db.conn.execute(
            "SELECT bot_a_id, bot_b_id FROM matchups WHERE round_code = ? AND status = 'ACTIVE'",
            (current_round,),
        ).fetchall()
        ids: List[int] = []
        for r in rows:
            ids.extend([r["bot_a_id"], r["bot_b_id"]])
        return ids

    def _free_cash_usd(self, bot_id: int, equity_usd: float) -> float:
        locked = self.db.conn.execute(
            "SELECT COALESCE(SUM(margin_usd), 0.0) AS m FROM positions WHERE bot_id = ?",
            (bot_id,),
        ).fetchone()["m"]
        return max(0.0, equity_usd - float(locked))

    def step_simulation(self, now: Optional[float] = None) -> bool:
        """Run one full mark-to-market, liquidation, signal evaluation, and return True if round timer expired."""
        now = now or time.time()
        st = self.db.conn.execute("SELECT * FROM tournament_state WHERE id = 1").fetchone()
        if not st or st["phase"] == "COMPLETED":
            return False

        current_round = st["current_round"]
        initial_usd = float(st["initial_capital_usd"])
        active_ids = set(self._active_bot_ids_for_round(current_round))

        # 1. Update open positions, check liquidations & SL/TP/trailing stops
        self._update_open_positions(current_round, now)

        # 2. Evaluate new signals for ALIVE bots in current round
        bots = self.db.conn.execute(
            "SELECT * FROM bots WHERE status = 'ALIVE'"
        ).fetchall()
        for bot_row in bots:
            bot_id = bot_row["id"]
            if bot_id not in active_ids:
                continue
            bot_cfg = json.loads(bot_row["config_json"])
            self._maybe_open_position(bot_row, bot_cfg, current_round, now)

        # 3. Recompute total equity & PnL % for all bots and active matchups
        self._recompute_bot_metrics(initial_usd, current_round)

        # 4. Return whether round timer expired
        return now >= float(st["round_ends_at"])

    def _update_open_positions(self, round_code: str, now: float) -> None:
        positions = self.db.conn.execute("SELECT * FROM positions").fetchall()
        for pos in positions:
            coin = pos["coin"]
            market = self.feed.markets.get(coin)
            if not market:
                continue
            mark_px = float(market["mark_px"])
            entry_px = float(pos["entry_price"])
            qty = float(pos["qty"])
            margin = float(pos["margin_usd"])
            side = pos["side"]
            liq_px = float(pos["liquidation_price"])

            upnl = (mark_px - entry_px) * qty if side == "LONG" else (entry_px - mark_px) * qty
            peak_px = max(float(pos["peak_price"]), mark_px) if side == "LONG" else min(float(pos["peak_price"]), mark_px)

            # Check instant liquidation
            liquidated = (side == "LONG" and mark_px <= liq_px) or (side == "SHORT" and mark_px >= liq_px)
            if liquidated:
                self._close_position(pos, mark_px, round_code, "LIQUIDATED", "LIQUIDATED", now, liquidated=True)
                continue

            # Check Take Profit / Stop Loss / Trailing Stop
            sl_px = float(pos["stop_loss_price"])
            tp_px = float(pos["take_profit_price"])
            trail_pct = float(pos["trailing_stop_pct"]) / 100.0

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
                self._close_position(pos, mark_px, round_code, "CLOSE", close_reason, now, liquidated=False)
            else:
                with self.db.conn:
                    self.db.conn.execute(
                        "UPDATE positions SET mark_price = ?, peak_price = ?, unrealized_pnl_usd = ? WHERE id = ?",
                        (mark_px, peak_px, upnl, pos["id"]),
                    )

    def _close_position(
        self,
        pos: Any,
        exit_px: float,
        round_code: str,
        action: str,
        reason: str,
        now: float,
        liquidated: bool = False,
    ) -> None:
        bot_id = pos["bot_id"]
        bot = self.db.conn.execute("SELECT * FROM bots WHERE id = ?", (bot_id,)).fetchone()
        if not bot:
            return

        qty = float(pos["qty"])
        entry_px = float(pos["entry_price"])
        margin = float(pos["margin_usd"])
        side = pos["side"]
        exit_notional = qty * exit_px
        fee = 0.0 if liquidated else exit_notional * TAKER_FEE_RATE

        if liquidated:
            net_pnl = -margin
        else:
            raw_pnl = (exit_px - entry_px) * qty if side == "LONG" else (entry_px - exit_px) * qty
            net_pnl = max(-margin, raw_pnl - fee)

        new_realized = float(bot["realized_pnl_usd"]) + net_pnl
        wins = int(bot["wins"]) + (1 if net_pnl > 0 else 0)
        losses = int(bot["losses"]) + (1 if net_pnl <= 0 else 0)

        with self.db.conn:
            self.db.conn.execute("DELETE FROM positions WHERE id = ?", (pos["id"],))
            self.db.conn.execute(
                """
                INSERT INTO trades (
                    bot_id, bot_name, round_code, coin, side, action, entry_price, exit_price,
                    qty, margin_usd, notional_usd, leverage, fee_usd, pnl_usd, is_new_token, reason, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    bot_id,
                    bot["name"],
                    round_code,
                    pos["coin"],
                    side,
                    action,
                    entry_px,
                    exit_px,
                    qty,
                    margin,
                    exit_notional,
                    pos["leverage"],
                    fee,
                    net_pnl,
                    pos["is_new_token"],
                    reason,
                    now,
                ),
            )

            # Check if bot's free equity after closing is wiped out
            remaining_row = self.db.conn.execute(
                "SELECT COUNT(*) AS c, COALESCE(SUM(unrealized_pnl_usd), 0.0) AS u FROM positions WHERE bot_id = ?",
                (bot_id,),
            ).fetchone()
            remaining_pos = remaining_row["c"]
            st_row = self.db.conn.execute("SELECT initial_capital_usd FROM tournament_state WHERE id = 1").fetchone()
            base_usd = float(st_row["initial_capital_usd"]) if st_row else self.cfg.initial_capital_usd
            new_equity = max(0.0, base_usd + new_realized + float(remaining_row["u"]))

            status = bot["status"]
            liq_at = bot["liquidated_at"]
            if liquidated:
                self._round_liquidations += 1
                seed_tag = f"#{bot['seed']} " if bot["seed"] else ""
                new_badge = " ⚠️ NEW TOKEN" if pos["is_new_token"] else ""
                self.db.conn.execute(
                    "INSERT INTO kill_feed (event_type, message, coin, bot_id, seed, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        "LIQUIDATION",
                        f"💀 {seed_tag}{bot['name']} was LIQUIDATED on {pos['leverage']}x {side} {pos['coin']}{new_badge}!",
                        pos["coin"],
                        bot_id,
                        bot["seed"],
                        now,
                    ),
                )
                if remaining_pos == 0 and new_equity < 1.50:
                    status = "LIQUIDATED"
                    liq_at = now

            self.db.conn.execute(
                """
                UPDATE bots SET
                    realized_pnl_usd = ?,
                    wins = ?,
                    losses = ?,
                    status = ?,
                    liquidated_at = ?
                WHERE id = ?
                """,
                (new_realized, wins, losses, status, liq_at, bot_id),
            )

    def _maybe_open_position(
        self,
        bot_row: Any,
        bot_cfg: Dict[str, Any],
        round_code: str,
        now: float,
    ) -> None:
        bot_id = bot_row["id"]
        cooldown = float(bot_cfg.get("params", {}).get("cooldown_sec", 30))
        if now - self._last_trade_ts.get(bot_id, 0.0) < cooldown:
            return

        open_positions = self.db.conn.execute(
            "SELECT coin FROM positions WHERE bot_id = ?", (bot_id,)
        ).fetchall()
        if len(open_positions) >= int(bot_cfg.get("max_open_positions", 1)):
            return
        open_coins = {r["coin"] for r in open_positions}

        free_cash = self._free_cash_usd(bot_id, float(bot_row["equity_usd"]))
        if free_cash < 1.50:
            return

        for coin in bot_cfg.get("preferred_coins", []):
            if coin in open_coins:
                continue
            market = self.feed.markets.get(coin)
            if not market:
                continue
            c1 = self.feed.candles_1m.get(coin, [])
            c5 = self.feed.candles_5m.get(coin, [])
            side, reason = evaluate_strategy_signal(bot_cfg, c1, c5, market)
            if not side:
                continue

            is_new = bool(market.get("is_new_token", False))
            max_lev = int(market.get("max_leverage", 5))
            eff_lev = max(1, min(int(bot_cfg["preferred_leverage"]), max_lev))

            raw_margin = free_cash * (float(bot_cfg["position_size_pct"]) / 100.0)
            if is_new:
                raw_margin *= NEW_TOKEN_SIZE_MULTIPLIER

            notional = raw_margin * eff_lev
            if notional < MIN_ORDER_NOTIONAL_USD:
                if bot_cfg.get("auto_scale_min_notional", True) and not is_new:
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

            entry_px = float(market["mark_px"])
            qty = notional / entry_px
            maint_rate = 1.0 / (2.0 * max_lev)
            margin_ratio = raw_margin / notional

            if side == "LONG":
                liq_px = entry_px * max(0.000001, 1.0 - margin_ratio + maint_rate + TAKER_FEE_RATE)
                sl_px = entry_px * (1.0 - float(bot_cfg["stop_loss_pct"]) / 100.0)
                tp_px = entry_px * (1.0 + float(bot_cfg["take_profit_pct"]) / 100.0)
            else:
                liq_px = entry_px * (1.0 + margin_ratio - maint_rate - TAKER_FEE_RATE)
                sl_px = entry_px * (1.0 + float(bot_cfg["stop_loss_pct"]) / 100.0)
                tp_px = entry_px * (1.0 - float(bot_cfg["take_profit_pct"]) / 100.0)

            trail_pct = float(bot_cfg["trailing_stop_pct"]) * (NEW_TOKEN_TRAIL_MULTIPLIER if is_new else 1.0)

            with self.db.conn:
                self.db.conn.execute(
                    """
                    INSERT INTO positions (
                        bot_id, round_code, coin, side, entry_price, mark_price, qty,
                        margin_usd, notional_usd, leverage, liquidation_price,
                        stop_loss_price, take_profit_price, trailing_stop_pct, peak_price,
                        unrealized_pnl_usd, is_new_token, opened_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?)
                    """,
                    (
                        bot_id,
                        round_code,
                        coin,
                        side,
                        entry_px,
                        entry_px,
                        qty,
                        raw_margin,
                        notional,
                        eff_lev,
                        liq_px,
                        sl_px,
                        tp_px,
                        trail_pct,
                        entry_px,
                        1 if is_new else 0,
                        now,
                    ),
                )
                self.db.conn.execute(
                    """
                    INSERT INTO trades (
                        bot_id, bot_name, round_code, coin, side, action, entry_price, exit_price,
                        qty, margin_usd, notional_usd, leverage, fee_usd, pnl_usd, is_new_token, reason, timestamp
                    ) VALUES (?, ?, ?, ?, ?, 'OPEN', ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        bot_id,
                        bot_row["name"],
                        round_code,
                        coin,
                        side,
                        entry_px,
                        qty,
                        raw_margin,
                        notional,
                        eff_lev,
                        open_fee,
                        -open_fee,
                        1 if is_new else 0,
                        reason,
                        now,
                    ),
                )
                col_trade = "long_trades" if side == "LONG" else "short_trades"
                self.db.conn.execute(
                    f"""
                    UPDATE bots SET
                        realized_pnl_usd = realized_pnl_usd - ?,
                        {col_trade} = {col_trade} + 1,
                        max_leverage_used = MAX(max_leverage_used, ?)
                    WHERE id = ?
                    """,
                    (open_fee, eff_lev, bot_id),
                )
            self._last_trade_ts[bot_id] = now
            break

    def _recompute_bot_metrics(self, initial_usd: float, current_round: str) -> None:
        bots = self.db.conn.execute("SELECT id, realized_pnl_usd, status, equity_history_json FROM bots").fetchall()
        with self.db.conn:
            for b in bots:
                upnl_row = self.db.conn.execute(
                    "SELECT COALESCE(SUM(unrealized_pnl_usd), 0.0) AS u FROM positions WHERE bot_id = ?",
                    (b["id"],),
                ).fetchone()
                upnl = float(upnl_row["u"])
                equity = max(0.0, initial_usd + float(b["realized_pnl_usd"]) + upnl)
                pnl_pct = ((equity - initial_usd) / initial_usd) * 100.0 if initial_usd > 0 else 0.0

                hist = json.loads(b["equity_history_json"])
                if not hist or abs(hist[-1] - equity) >= 0.01:
                    hist.append(round(equity, 4))
                    if len(hist) > 60:
                        hist = hist[-60:]

                self.db.conn.execute(
                    """
                    UPDATE bots SET
                        unrealized_pnl_usd = ?,
                        equity_usd = ?,
                        pnl_pct = ?,
                        equity_history_json = ?
                    WHERE id = ?
                    """,
                    (upnl, equity, pnl_pct, json.dumps(hist), b["id"]),
                )

            if current_round != "PRELIM":
                matchups = self.db.conn.execute(
                    "SELECT * FROM matchups WHERE round_code = ? AND status = 'ACTIVE'",
                    (current_round,),
                ).fetchall()
                for m in matchups:
                    ba = self.db.conn.execute("SELECT pnl_pct, equity_usd FROM bots WHERE id = ?", (m["bot_a_id"],)).fetchone()
                    bb = self.db.conn.execute("SELECT pnl_pct, equity_usd FROM bots WHERE id = ?", (m["bot_b_id"],)).fetchone()
                    if ba and bb:
                        self.db.conn.execute(
                            """
                            UPDATE matchups SET
                                bot_a_pnl_pct = ?, bot_b_pnl_pct = ?,
                                bot_a_equity_usd = ?, bot_b_equity_usd = ?
                            WHERE id = ?
                            """,
                            (ba["pnl_pct"], bb["pnl_pct"], ba["equity_usd"], bb["equity_usd"], m["id"]),
                        )

    def _force_close_all_positions(self, round_code: str, now: float) -> None:
        positions = self.db.conn.execute("SELECT * FROM positions").fetchall()
        for pos in positions:
            market = self.feed.markets.get(pos["coin"])
            exit_px = float(market["mark_px"]) if market else float(pos["mark_price"])
            self._close_position(pos, exit_px, round_code, "CLOSE", "ROUND_END_SETTLEMENT", now, liquidated=False)

    async def advance_round(self, now: Optional[float] = None) -> str:
        """Close open round, crown advancing seeds/winners, reset survivors to ₹2,000, and start next round."""
        now = now or time.time()
        st = self.db.conn.execute("SELECT * FROM tournament_state WHERE id = 1").fetchone()
        if not st:
            return "NONE"
        current_round = st["current_round"]
        initial_usd = float(st["initial_capital_usd"])
        self._force_close_all_positions(current_round, now)
        self._recompute_bot_metrics(initial_usd, current_round)

        if current_round == "PRELIM":
            ranked = self.db.conn.execute(
                """
                SELECT * FROM bots
                ORDER BY pnl_pct DESC, wins DESC, losses ASC, id ASC
                """
            ).fetchall()
            seed_map: Dict[int, Any] = {}
            with self.db.conn:
                for idx, bot in enumerate(ranked, start=1):
                    new_status = "ALIVE" if idx <= 64 else "ELIMINATED"
                    reset_eq = initial_usd if idx <= 64 else float(bot["equity_usd"])
                    self.db.conn.execute(
                        """
                        UPDATE bots SET
                            seed = ?,
                            status = ?,
                            equity_usd = ?,
                            realized_pnl_usd = ?,
                            unrealized_pnl_usd = 0.0,
                            pnl_pct = ?,
                            equity_history_json = ?
                        WHERE id = ?
                        """,
                        (
                            idx,
                            new_status,
                            reset_eq,
                            0.0 if idx <= 64 else bot["realized_pnl_usd"],
                            0.0 if idx <= 64 else bot["pnl_pct"],
                            json.dumps([round(reset_eq, 4)]) if idx <= 64 else bot["equity_history_json"],
                            bot["id"],
                        ),
                    )
                    seed_map[idx] = dict(bot)
                    seed_map[idx]["seed"] = idx

                # Create 32 R64 matchups in standard tournament order
                order = build_standard_bracket_order(64)
                for m_idx in range(32):
                    sa = order[2 * m_idx]
                    sb = order[2 * m_idx + 1]
                    ba = seed_map[sa]
                    bb = seed_map[sb]
                    self.db.conn.execute(
                        """
                        INSERT INTO matchups (
                            round_code, match_index, bot_a_id, bot_b_id, bot_a_seed, bot_b_seed,
                            bot_a_equity_usd, bot_b_equity_usd, status, started_at
                        ) VALUES ('R64', ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?)
                        """,
                        (m_idx, ba["id"], bb["id"], sa, sb, initial_usd, initial_usd, now),
                    )

            next_round = "R64"
            dur_sec = self.cfg.round_durations_min[next_round] * 60
            self.db.upsert_tournament_state(
                phase="BRACKET",
                current_round=next_round,
                round_started_at=now,
                round_ends_at=now + dur_sec,
                usd_inr_rate=self.cfg.usd_inr_rate,
                initial_capital_inr=self.cfg.initial_capital_inr,
                initial_capital_usd=initial_usd,
            )
            self.db.log_kill_event(
                "ROUND_END",
                f"Preliminary complete! #1 {seed_map[1]['name']} ({seed_map[1]['pnl_pct']:+.2f}%) leads 64 survivors. 36 bots eliminated.",
            )
            top5 = [seed_map[i] for i in range(1, 6)]
            p1 = generate_prelim_post(
                seed_map[1]["name"], seed_map[1]["pnl_pct"], seed_map[64]["name"], seed_map[64]["pnl_pct"]
            )
            p2 = generate_bracket_reveal_post(seed_map[1]["name"], seed_map[1]["pnl_pct"], seed_map[64]["name"])
            await self.telegram.notify_prelim_finished(top5, seed_map[64], seed_map[100], self.cfg.usd_inr_rate)
            await self._push_x_post_telegram(p1, view="all")
            await self._push_x_post_telegram(p2, view="bracket")
            self._round_liquidations = 0
            return next_round

        # Bracket round progression
        matchups = self.db.conn.execute(
            "SELECT * FROM matchups WHERE round_code = ? ORDER BY match_index ASC",
            (current_round,),
        ).fetchall()

        winners: List[Dict[str, Any]] = []
        biggest_upset_msg: Optional[str] = None
        biggest_upset_gap = 0

        with self.db.conn:
            for m in matchups:
                ba = dict(self.db.conn.execute("SELECT * FROM bots WHERE id = ?", (m["bot_a_id"],)).fetchone())
                bb = dict(self.db.conn.execute("SELECT * FROM bots WHERE id = ?", (m["bot_b_id"],)).fetchone())

                winner, loser = self._resolve_matchup(ba, bb)
                is_upset = 1 if int(winner["seed"]) > int(loser["seed"]) else 0

                self.db.conn.execute(
                    """
                    UPDATE matchups SET
                        bot_a_pnl_pct = ?, bot_b_pnl_pct = ?,
                        bot_a_equity_usd = ?, bot_b_equity_usd = ?,
                        winner_id = ?, is_upset = ?, status = 'COMPLETED', ended_at = ?
                    WHERE id = ?
                    """,
                    (
                        ba["pnl_pct"],
                        bb["pnl_pct"],
                        ba["equity_usd"],
                        bb["equity_usd"],
                        winner["id"],
                        is_upset,
                        now,
                        m["id"],
                    ),
                )
                if loser["status"] != "LIQUIDATED":
                    self.db.conn.execute("UPDATE bots SET status = 'ELIMINATED' WHERE id = ?", (loser["id"],))
                winners.append(winner)

                if is_upset:
                    gap = int(winner["seed"]) - int(loser["seed"])
                    if gap > biggest_upset_gap:
                        biggest_upset_gap = gap
                        biggest_upset_msg = f"#{winner['seed']} {winner['name']} knocked out #{loser['seed']} {loser['name']} ({winner['pnl_pct']:+.2f}% vs {loser['pnl_pct']:+.2f}%)"
                    if not self._upset_posted:
                        self._upset_posted = True
                        up_path = generate_upset_post(
                            int(winner["seed"]),
                            winner["name"],
                            int(loser["seed"]),
                            loser["name"],
                            "MEMECOIN",
                            int(winner["preferred_leverage"]),
                        )
                        await self._push_x_post_telegram(up_path, view="all", bot_id=int(winner["id"]))

        if biggest_upset_msg:
            self.db.log_kill_event("UPSET", f"🔥 UPSET: {biggest_upset_msg}")

        idx_in_seq = ROUND_SEQUENCE.index(current_round)
        if idx_in_seq >= len(ROUND_SEQUENCE) - 1:
            # Grand Finale finished -> Crown Champion!
            champ = winners[0]
            with self.db.conn:
                self.db.conn.execute("UPDATE bots SET status = 'CHAMPION' WHERE id = ?", (champ["id"],))
            self.db.upsert_tournament_state(
                phase="COMPLETED",
                current_round="CHAMPION",
                round_started_at=now,
                round_ends_at=now,
                usd_inr_rate=self.cfg.usd_inr_rate,
                initial_capital_inr=self.cfg.initial_capital_inr,
                initial_capital_usd=initial_usd,
                champion_bot_id=champ["id"],
            )
            self.db.log_kill_event(
                "CHAMPION",
                f"👑 {champ['name']} (Seed #{champ['seed']}) is the SOLE SURVIVOR & HUNGER GAMES CHAMPION!",
                bot_id=champ["id"],
                seed=champ["seed"],
            )
            champ_path = generate_champion_post(
                champ["name"],
                champ["archetype"],
                self.cfg.initial_capital_inr,
                initial_usd,
            )
            await self.telegram.notify_round_completed(
                current_round, 1, biggest_upset_msg, self._round_liquidations
            )
            await self._push_x_post_telegram(champ_path, view="all", bot_id=int(champ["id"]))
            self._round_liquidations = 0
            return "CHAMPION"

        next_round = ROUND_SEQUENCE[idx_in_seq + 1]
        # Reset surviving bots to ₹2,000 for fair next round
        with self.db.conn:
            for w in winners:
                self.db.conn.execute(
                    """
                    UPDATE bots SET
                        status = 'ALIVE',
                        equity_usd = ?,
                        realized_pnl_usd = 0.0,
                        unrealized_pnl_usd = 0.0,
                        pnl_pct = 0.0,
                        liquidated_at = NULL,
                        equity_history_json = ?
                    WHERE id = ?
                    """,
                    (initial_usd, json.dumps([round(initial_usd, 4)]), w["id"]),
                )
            for m_idx in range(len(winners) // 2):
                wa = winners[2 * m_idx]
                wb = winners[2 * m_idx + 1]
                self.db.conn.execute(
                    """
                    INSERT INTO matchups (
                        round_code, match_index, bot_a_id, bot_b_id, bot_a_seed, bot_b_seed,
                        bot_a_equity_usd, bot_b_equity_usd, status, started_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?)
                    """,
                    (next_round, m_idx, wa["id"], wb["id"], wa["seed"], wb["seed"], initial_usd, initial_usd, now),
                )

        if next_round == "F4":
            f4_path = generate_final4_post(winners)
            await self._push_x_post_telegram(f4_path, view="all")
        else:
            top_w = max(winners, key=lambda b: float(b.get("pnl_pct", 0.0)))
            rnd_path = generate_round_post(
                current_round,
                len(winners),
                top_w["name"],
                float(top_w.get("pnl_pct", 0.0)),
                self._round_liquidations,
                biggest_upset_msg,
            )
            await self._push_x_post_telegram(rnd_path, view="all")

        dur_sec = self.cfg.round_durations_min[next_round] * 60
        self.db.upsert_tournament_state(
            phase="BRACKET",
            current_round=next_round,
            round_started_at=now,
            round_ends_at=now + dur_sec,
            usd_inr_rate=self.cfg.usd_inr_rate,
            initial_capital_inr=self.cfg.initial_capital_inr,
            initial_capital_usd=initial_usd,
        )
        self.db.log_kill_event(
            "ROUND_END",
            f"⚔️ {current_round} finished! {len(winners)} survivors reset to ₹{self.cfg.initial_capital_inr:,.0f} for {next_round}.",
        )
        await self.telegram.notify_round_completed(
            current_round, len(winners), biggest_upset_msg, self._round_liquidations
        )
        self._round_liquidations = 0
        return next_round

    @staticmethod
    def _resolve_matchup(ba: Dict[str, Any], bb: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        a_liq = ba["status"] == "LIQUIDATED"
        b_liq = bb["status"] == "LIQUIDATED"
        if a_liq and not b_liq:
            return bb, ba
        if b_liq and not a_liq:
            return ba, bb
        if a_liq and b_liq:
            a_t = float(ba["liquidated_at"] or 0.0)
            b_t = float(bb["liquidated_at"] or 0.0)
            if abs(a_t - b_t) > 1e-6:
                return (ba, bb) if a_t > b_t else (bb, ba)
            return (ba, bb) if int(ba["seed"]) < int(bb["seed"]) else (bb, ba)

        a_pnl = round(float(ba["pnl_pct"]), 6)
        b_pnl = round(float(bb["pnl_pct"]), 6)
        if a_pnl != b_pnl:
            return (ba, bb) if a_pnl > b_pnl else (bb, ba)
        return (ba, bb) if int(ba["seed"]) < int(bb["seed"]) else (bb, ba)

    async def broadcast_ws(self) -> None:
        if not self.ws_clients:
            return
        payload = json.dumps(self.db.get_state_snapshot())
        dead: List[web.WebSocketResponse] = []
        for ws in list(self.ws_clients):
            try:
                await ws.send_str(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.ws_clients.discard(ws)

    async def run_loop(self) -> None:
        self._running = True
        await self.feed.start_ws()
        last_candle_fetch = 0.0
        last_meta_fetch = 0.0
        try:
            async with aiohttp.ClientSession() as session:
                while self._running:
                    now = time.time()
                    if now - last_meta_fetch >= 60.0:
                        await self.feed.refresh_metadata(session, check_listing_age=False)
                        last_meta_fetch = now
                    if now - last_candle_fetch >= self.cfg.candle_refresh_sec:
                        await self.feed.refresh_candles(session)
                        last_candle_fetch = now

                    self._sync_market_snapshot()
                    if self.step_simulation(now):
                        await self.advance_round(now)
                    await self.broadcast_ws()

                    if now - self._last_heartbeat_ts >= self.cfg.heartbeat_interval_sec:
                        self._last_heartbeat_ts = now
                        snap = self.db.get_state_snapshot()
                        alive = [b for b in snap["bots"] if b["status"] == "ALIVE"]
                        leader = alive[0] if alive else snap["bots"][0]
                        st = snap["tournament"]
                        if st:
                            await self.telegram.notify_heartbeat(
                                st["phase"],
                                st["current_round"],
                                len(alive),
                                leader["name"],
                                leader["equity_usd"],
                                st["usd_inr_rate"],
                            )

                    await asyncio.sleep(self.cfg.tick_interval_sec)
        finally:
            await self.feed.stop_ws()

    def build_web_app(self) -> web.Application:
        @web.middleware
        async def cors_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
            if request.method == "OPTIONS":
                resp = web.Response(status=204)
            else:
                resp = await handler(request)
            resp.headers["Access-Control-Allow-Origin"] = "*"
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
            resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
            if request.path == "/" or request.path.endswith((".html", ".css", ".js")):
                resp.headers["Cache-Control"] = "no-cache, must-revalidate"
            return resp

        app = web.Application(middlewares=[cors_middleware])

        async def handle_health(_: web.Request) -> web.Response:
            return web.json_response({"ok": True, "time": time.time()})

        async def handle_state(_: web.Request) -> web.Response:
            return web.json_response(self.db.get_state_snapshot())

        async def handle_bot(request: web.Request) -> web.Response:
            bot_id = int(request.match_info["bot_id"])
            detail = self.db.get_bot_detail(bot_id)
            if not detail:
                return web.json_response({"error": "Bot not found"}, status=404)
            return web.json_response(detail)

        async def handle_ws(request: web.Request) -> web.WebSocketResponse:
            ws = web.WebSocketResponse(heartbeat=25)
            await ws.prepare(request)
            self.ws_clients.add(ws)
            await ws.send_str(json.dumps(self.db.get_state_snapshot()))
            try:
                async for _ in ws:
                    pass
            finally:
                self.ws_clients.discard(ws)
            return ws

        async def handle_x_posts(_: web.Request) -> web.Response:
            posts = []
            if X_POSTS_DIR.exists():
                for fp in sorted(X_POSTS_DIR.glob("*.md")):
                    raw = fp.read_text(encoding="utf-8")
                    title = raw.splitlines()[0].lstrip("# ").strip() if raw else fp.stem
                    copy_part = ""
                    shot_part = ""
                    if "## Ready-to-Post X Copy" in raw and "## Exact Screenshot" in raw:
                        after_copy = raw.split("## Ready-to-Post X Copy", 1)[1]
                        copy_part, rest = after_copy.split("## Exact Screenshot / Photo to Attach", 1)
                        copy_part = copy_part.strip()
                        shot_part = rest.strip()
                    posts.append({"file": fp.name, "title": title, "copy": copy_part, "screenshot": shot_part})
            return web.json_response({"posts": posts})

        async def handle_index(_: web.Request) -> web.FileResponse:
            return web.FileResponse(WEB_GUI_DIR / "index.html")

        app.router.add_get("/api/health", handle_health)
        app.router.add_get("/api/state", handle_state)
        app.router.add_get("/api/bot/{bot_id}", handle_bot)
        app.router.add_get("/api/x-posts", handle_x_posts)
        app.router.add_get("/ws", handle_ws)
        app.router.add_get("/", handle_index)
        if WEB_GUI_DIR.exists():
            app.router.add_static("/", WEB_GUI_DIR, show_index=False)
        return app


async def _serve(reset: bool, prelim_min: Optional[int], round_min: Optional[int]) -> None:
    cfg = TournamentConfig()
    if prelim_min is not None:
        cfg.round_durations_min["PRELIM"] = prelim_min
    if round_min is not None:
        for k in ("R64", "R32", "S16", "E8", "F4", "FINALE"):
            cfg.round_durations_min[k] = round_min

    engine = ArenaEngine(cfg)
    await engine.initialize(reset_db=reset)

    app = engine.build_web_app()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, cfg.api_host, cfg.api_port)
    await site.start()
    print(f"[Arena] Web GUI & API running at http://localhost:{cfg.api_port}")

    try:
        await engine.run_loop()
    finally:
        await runner.cleanup()
        engine.db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run 100-Bot Hunger Games Paper Engine & Web API.")
    parser.add_argument("--reset", action="store_true", help="Reset tournament.db and restart from PRELIM.")
    parser.add_argument("--prelim-min", type=int, default=None, help="Override Preliminary duration (minutes).")
    parser.add_argument("--round-min", type=int, default=None, help="Override all bracket round durations (minutes).")
    args = parser.parse_args()
    asyncio.run(_serve(args.reset, args.prelim_min, args.round_min))


if __name__ == "__main__":
    main()
