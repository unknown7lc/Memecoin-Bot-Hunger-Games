"""Phase 6: Autonomous Live Champion Runner on Hyperliquid (Trade-Only Agent Wallet).

Includes hard-coded ₹1,000 emergency kill-switch, anti-pump-and-dump guardrails,
and real-time Telegram notifications for every fill and 6h heartbeat.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

import aiohttp

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import (  # noqa: E402
    BOTS_JSON_PATH,
    DB_PATH,
    MIN_ORDER_NOTIONAL_USD,
    NEW_TOKEN_SIZE_MULTIPLIER,
    TournamentConfig,
)
from engine.db import TournamentDB  # noqa: E402
from engine.hyperliquid_feed import HyperliquidFeed  # noqa: E402
from engine.indicators import evaluate_strategy_signal  # noqa: E402
from engine.telegram_notifier import TelegramNotifier  # noqa: E402


def load_champion_config(
    db_path: Path = DB_PATH,
    bots_path: Path = BOTS_JSON_PATH,
    bot_id: Optional[int] = None,
) -> Dict[str, Any]:
    if db_path.exists():
        db = TournamentDB(db_path)
        try:
            target_id = bot_id
            if target_id is None:
                st = db.conn.execute("SELECT champion_bot_id FROM tournament_state WHERE id = 1").fetchone()
                if st and st["champion_bot_id"]:
                    target_id = int(st["champion_bot_id"])
            if target_id is not None:
                row = db.conn.execute("SELECT config_json FROM bots WHERE id = ?", (target_id,)).fetchone()
                if row:
                    return json.loads(row["config_json"])
        finally:
            db.close()

    if bots_path.exists():
        bots = json.loads(bots_path.read_text(encoding="utf-8"))
        if bot_id is not None:
            for b in bots:
                if b["id"] == bot_id:
                    return b
        return bots[0]
    raise FileNotFoundError("No champion bot found in tournament.db or engine/bots.json.")


class LiveChampionRunner:
    """Executes the winning Hunger Games bot on Hyperliquid with an Agent Wallet."""

    def __init__(
        self,
        bot_cfg: Dict[str, Any],
        cfg: Optional[TournamentConfig] = None,
        dry_run: bool = False,
    ) -> None:
        self.bot_cfg = bot_cfg
        self.cfg = cfg or TournamentConfig()
        self.dry_run = dry_run
        self.feed = HyperliquidFeed(self.cfg.memecoins)
        self.telegram = TelegramNotifier()
        self.account_address = os.getenv("HL_ACCOUNT_ADDRESS", "").strip()
        self.agent_key = os.getenv("HL_AGENT_PRIVATE_KEY", "").strip()
        self.use_testnet = os.getenv("HL_USE_TESTNET", "false").lower() == "true"
        self.kill_switch_triggered = False
        self._last_trade_ts = 0.0
        self._last_heartbeat_ts = time.time()
        self._info: Any = None
        self._exchange: Any = None

    def _init_hl_clients(self) -> None:
        if self.dry_run:
            return
        if not self.account_address or not self.agent_key:
            raise RuntimeError(
                "Missing HL_ACCOUNT_ADDRESS or HL_AGENT_PRIVATE_KEY in .env. "
                "Generate a trade-only Agent Wallet on Hyperliquid before running live."
            )
        from eth_account import Account  # type: ignore
        from hyperliquid.exchange import Exchange  # type: ignore
        from hyperliquid.info import Info  # type: ignore
        from hyperliquid.utils import constants  # type: ignore

        base_url = constants.TESTNET_API_URL if self.use_testnet else constants.MAINNET_API_URL
        wallet = Account.from_key(self.agent_key)
        self._info = Info(base_url, skip_ws=True)
        self._exchange = Exchange(wallet, base_url, account_address=self.account_address)

    def fetch_live_account_state(self) -> Dict[str, Any]:
        if self.dry_run:
            return {"equity_usd": self.cfg.initial_capital_usd, "positions": []}
        state = self._info.user_state(self.account_address)
        equity_usd = float(state["marginSummary"]["accountValue"])
        open_positions = []
        for item in state.get("assetPositions", []):
            pos = item.get("position", {})
            szi = float(pos.get("szi", 0.0))
            if abs(szi) > 0:
                open_positions.append(
                    {
                        "coin": pos["coin"],
                        "szi": szi,
                        "side": "LONG" if szi > 0 else "SHORT",
                        "entry_px": float(pos.get("entryPx", 0.0)),
                        "unrealized_pnl": float(pos.get("unrealizedPnl", 0.0)),
                    }
                )
        return {"equity_usd": equity_usd, "positions": open_positions}

    async def check_kill_switch(self, equity_usd: float, open_positions: list[Dict[str, Any]]) -> bool:
        """Hard-coded emergency stop if real equity falls below ₹1,000."""
        equity_inr = equity_usd * self.cfg.usd_inr_rate
        if equity_inr < self.cfg.live_kill_switch_inr:
            self.kill_switch_triggered = True
            if not self.dry_run and self._exchange is not None:
                for p in open_positions:
                    try:
                        self._exchange.market_close(p["coin"])
                    except Exception as exc:
                        print(f"[KILL-SWITCH] Error closing {p['coin']}: {exc}")
            await self.telegram.notify_kill_switch(
                equity_usd,
                self.cfg.usd_inr_rate,
                f"Live equity ₹{equity_inr:,.0f} breached ₹{self.cfg.live_kill_switch_inr:,.0f} floor",
            )
            return True
        return False

    async def step_once(self, session: aiohttp.ClientSession) -> None:
        await self.feed.refresh_metadata(session, check_listing_age=False)
        await self.feed.refresh_candles(session)

        acct = self.fetch_live_account_state()
        equity_usd = acct["equity_usd"]
        positions = acct["positions"]

        if await self.check_kill_switch(equity_usd, positions):
            return

        now = time.time()
        if now - self._last_heartbeat_ts >= self.cfg.heartbeat_interval_sec:
            self._last_heartbeat_ts = now
            await self.telegram.notify_heartbeat(
                "LIVE_CHAMPION",
                "LIVE",
                1,
                self.bot_cfg["name"],
                equity_usd,
                self.cfg.usd_inr_rate,
            )

        cooldown = float(self.bot_cfg.get("params", {}).get("cooldown_sec", 30))
        if len(positions) >= int(self.bot_cfg.get("max_open_positions", 1)):
            return
        if now - self._last_trade_ts < cooldown:
            return

        open_coins = {p["coin"] for p in positions}
        for coin in self.bot_cfg.get("preferred_coins", []):
            if coin in open_coins:
                continue
            market = self.feed.markets.get(coin)
            if not market:
                continue
            side, reason = evaluate_strategy_signal(
                self.bot_cfg,
                self.feed.candles_1m.get(coin, []),
                self.feed.candles_5m.get(coin, []),
                market,
            )
            if not side:
                continue

            is_new = bool(market.get("is_new_token", False))
            max_lev = int(market.get("max_leverage", 5))
            eff_lev = max(1, min(int(self.bot_cfg["preferred_leverage"]), max_lev))
            margin = equity_usd * (float(self.bot_cfg["position_size_pct"]) / 100.0)
            if is_new:
                margin *= NEW_TOKEN_SIZE_MULTIPLIER
            notional = margin * eff_lev
            if notional < MIN_ORDER_NOTIONAL_USD:
                if self.bot_cfg.get("auto_scale_min_notional", True) and not is_new:
                    needed = MIN_ORDER_NOTIONAL_USD / eff_lev
                    if needed <= equity_usd * 0.85:
                        margin = needed
                        notional = margin * eff_lev
                    else:
                        continue
                else:
                    continue

            mark_px = float(market["mark_px"])
            sz_decimals = int(market.get("sz_decimals", 0))
            qty = round(notional / mark_px, sz_decimals)
            if qty <= 0:
                continue

            if self.dry_run:
                print(
                    f"[DRY-RUN LIVE] {self.bot_cfg['name']} -> {eff_lev}x {side} {coin} "
                    f"qty={qty} notional=${notional:.2f} ({reason})"
                )
            else:
                self._exchange.update_leverage(eff_lev, coin, is_cross=False)
                is_buy = side == "LONG"
                self._exchange.market_open(coin, is_buy, qty, None, 0.01)

            self._last_trade_ts = now
            await self.telegram.notify_live_trade(
                self.bot_cfg["name"],
                coin,
                side,
                "OPEN",
                margin,
                eff_lev,
                mark_px,
                None,
                equity_usd,
                self.cfg.usd_inr_rate,
                is_new_token=is_new,
            )
            break

    async def run(self) -> None:
        self._init_hl_clients()
        async with aiohttp.ClientSession() as session:
            self.cfg.usd_inr_rate = await self.feed.fetch_usd_inr_rate(session)
            await self.feed.refresh_metadata(session, check_listing_age=True)
            print(f"[ChampionLive] Running {self.bot_cfg['name']} (dry_run={self.dry_run})")
            while not self.kill_switch_triggered:
                try:
                    await self.step_once(session)
                except Exception as exc:
                    print(f"[ChampionLive] Tick warning: {exc}")
                await asyncio.sleep(15)
        print("[ChampionLive] Stopped (kill-switch triggered).")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run winning Hunger Games champion live on Hyperliquid.")
    parser.add_argument("--bot-id", type=int, default=None, help="Explicit bot ID override.")
    parser.add_argument("--dry-run", action="store_true", help="Simulate live execution without sending orders.")
    args = parser.parse_args()

    bot_cfg = load_champion_config(bot_id=args.bot_id)
    runner = LiveChampionRunner(bot_cfg, dry_run=args.dry_run)
    asyncio.run(runner.run())


if __name__ == "__main__":
    main()
