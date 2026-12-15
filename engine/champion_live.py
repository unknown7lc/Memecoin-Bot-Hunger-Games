"""Phase 6: Autonomous Live Champion Runner on Hyperliquid (Trade-Only Agent Wallet).

Production safeguards:
- Hard-coded ₹1,000 emergency kill-switch
- Daily max-drawdown cooldown / circuit breaker
- Startup user_state position reconciliation
- Sub-second Hyperliquid allMids WebSocket SL / TP / Trailing-Stop monitoring
- Exchange-side reduce-only SL / TP trigger orders on Hyperliquid
- Hyperliquid l2Book spread & depth slippage guard before entry
- Full HL_USE_TESTNET=true support across both SDK and market feed
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiohttp

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import (  # noqa: E402
    BLACKLISTED_COINS,
    BOTS_JSON_PATH,
    DB_PATH,
    DEFAULT_DAILY_COOLDOWN_MIN,
    DEFAULT_DAILY_MAX_DRAWDOWN_PCT,
    DEFAULT_MAX_SLIPPAGE_BPS,
    DEFAULT_MAX_SPREAD_BPS,
    LIVE_STATE_PATH,
    MAX_MIN_24H_VOLUME_USD,
    MIN_ORDER_NOTIONAL_USD,
    NEW_TOKEN_MIN_LISTING_DAYS,
    NEW_TOKEN_SIZE_MULTIPLIER,
    NEW_TOKEN_TRAIL_MULTIPLIER,
    RESTORE_SNAPSHOT_PATH,
    TournamentConfig,
    get_env_float,
    get_env_int,
)
from engine.db import TournamentDB  # noqa: E402
from engine.hyperliquid_feed import HyperliquidFeed, evaluate_l2_execution, rank_coins_by_liquidity  # noqa: E402
from engine.indicators import evaluate_max_setup, evaluate_strategy_signal  # noqa: E402
from engine.paper_trader import build_max_bot_config  # noqa: E402
from engine.telegram_notifier import TelegramNotifier  # noqa: E402


def _utc_day(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime("%Y-%m-%d")


def format_hl_trigger_price(px: float, sz_decimals: int = 0) -> float:
    """Format trigger/limit price to Hyperliquid's <=5 sig-figs and <=6-szDecimals rule."""
    if px <= 0:
        return px
    sig = float(f"{px:.5g}")
    max_dec = max(0, 6 - int(sz_decimals))
    return round(sig, max_dec)


def _parse_hl_order_error(resp: Any) -> Optional[str]:
    """Return an error string if a Hyperliquid SDK response indicates rejection, else None."""
    if not isinstance(resp, dict):
        return None
    if resp.get("status") == "err":
        return str(resp.get("response") or resp)
    inner = resp.get("response")
    if isinstance(inner, dict):
        statuses = (inner.get("data") or {}).get("statuses") or []
        for st in statuses:
            if isinstance(st, dict) and st.get("error"):
                return str(st["error"])
    return None


def load_champion_config(
    db_path: Path = DB_PATH,
    bots_path: Path = BOTS_JSON_PATH,
    snapshot_path: Path = RESTORE_SNAPSHOT_PATH,
    bot_id: Optional[int] = None,
) -> Dict[str, Any]:
    if bot_id is None or int(bot_id) == 101:
        return build_max_bot_config()

    target_id = int(bot_id)
    if db_path.exists():
        db = TournamentDB(db_path)
        try:
            row = db.conn.execute("SELECT config_json FROM bots WHERE id = ?", (target_id,)).fetchone()
            if row:
                cfg_data = json.loads(row["config_json"])
                if cfg_data:
                    return cfg_data
        finally:
            db.close()

    if snapshot_path.exists():
        try:
            snap = json.loads(snapshot_path.read_text(encoding="utf-8"))
            for b in snap.get("bots_detail") or snap.get("bots") or []:
                if int(b["id"]) == target_id and b.get("config"):
                    return b["config"]
        except Exception:
            pass

    if bots_path.exists():
        bots = json.loads(bots_path.read_text(encoding="utf-8"))
        for b in bots:
            if int(b["id"]) == target_id:
                return b
        return bots[0]
    raise FileNotFoundError("No champion bot found in tournament.db, restore_snapshot.json, or engine/bots.json.")


class LiveChampionRunner:
    """Executes the winning Hunger Games bot on Hyperliquid with an Agent Wallet."""

    def __init__(
        self,
        bot_cfg: Dict[str, Any],
        cfg: Optional[TournamentConfig] = None,
        dry_run: bool = False,
        state_path: Path = LIVE_STATE_PATH,
    ) -> None:
        self.bot_cfg = bot_cfg
        self.cfg = cfg or TournamentConfig()
        self.dry_run = dry_run
        self.state_path = Path(state_path)
        self.account_address = os.getenv("HL_ACCOUNT_ADDRESS", "").strip()
        self.agent_key = os.getenv("HL_AGENT_PRIVATE_KEY", "").strip()
        self.use_testnet = os.getenv("HL_USE_TESTNET", "false").lower() == "true"
        self.feed = HyperliquidFeed(self.cfg.memecoins, use_testnet=self.use_testnet)
        self.telegram = TelegramNotifier()

        self.max_spread_bps = get_env_float("MAX_SPREAD_BPS", DEFAULT_MAX_SPREAD_BPS)
        self.max_slippage_bps = get_env_float("MAX_SLIPPAGE_BPS", DEFAULT_MAX_SLIPPAGE_BPS)
        self.daily_max_drawdown_pct = get_env_float("DAILY_MAX_DRAWDOWN_PCT", DEFAULT_DAILY_MAX_DRAWDOWN_PCT)
        self.daily_cooldown_sec = get_env_int("DAILY_COOLDOWN_MIN", DEFAULT_DAILY_COOLDOWN_MIN) * 60
        self.heartbeat_enabled = os.getenv("LIVE_HEARTBEAT_ENABLED", "false").lower() == "true"

        self.max_min_vol_usd = get_env_float(
            "MAX_MIN_24H_VOLUME_USD",
            get_env_float("SHADOW_MIN_24H_VOLUME_USD", MAX_MIN_24H_VOLUME_USD),
        )
        self.kill_switch_triggered = False
        self._last_trade_ts = 0.0
        self._coin_cooldown_until: Dict[str, float] = {}
        self._last_heartbeat_ts = time.time()
        self._info: Any = None
        self._exchange: Any = None
        self._lock = asyncio.Lock()

        self.tracked_positions: Dict[str, Dict[str, Any]] = {}
        self.daily_date: str = _utc_day(time.time())
        self.daily_start_equity_usd: float = 0.0
        self.cooldown_until: float = 0.0
        self._load_local_state()

    def _load_local_state(self) -> None:
        if not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            self.tracked_positions = data.get("positions", {})
            self.daily_date = data.get("daily_date", self.daily_date)
            self.daily_start_equity_usd = float(data.get("daily_start_equity_usd", 0.0))
            self.cooldown_until = float(data.get("cooldown_until", 0.0))
        except Exception:
            pass

    def _save_local_state(self) -> None:
        if self.dry_run and self.state_path == LIVE_STATE_PATH:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "positions": self.tracked_positions,
                "daily_date": self.daily_date,
                "daily_start_equity_usd": self.daily_start_equity_usd,
                "cooldown_until": self.cooldown_until,
                "updated_at": time.time(),
            }
            self.state_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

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
        if self.dry_run and self._info is None:
            positions = []
            upnl_total = 0.0
            for coin, tp in self.tracked_positions.items():
                mark_px = float(self.feed.markets.get(coin, {}).get("mark_px", tp["entry_price"]))
                qty = float(tp["qty"])
                entry = float(tp["entry_price"])
                upnl = (mark_px - entry) * qty if tp["side"] == "LONG" else (entry - mark_px) * qty
                upnl_total += upnl
                positions.append(
                    {
                        "coin": coin,
                        "szi": qty if tp["side"] == "LONG" else -qty,
                        "side": tp["side"],
                        "entry_px": entry,
                        "unrealized_pnl": upnl,
                    }
                )
            return {"equity_usd": self.cfg.initial_capital_usd + upnl_total, "positions": positions}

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

    def _build_position_record(
        self,
        coin: str,
        side: str,
        entry_px: float,
        qty: float,
        margin_usd: float,
        leverage: int,
        is_new_token: bool,
        now: float,
        setup: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        is_max = self.bot_cfg.get("archetype") == "max_ensemble"
        if setup:
            sl_pct = float(setup["sl_pct"]) / 100.0
            tp_pct = float(setup["tp_pct"]) / 100.0
            trail_pct = float(setup["trail_pct"])
            be_trig = float(setup.get("breakeven_trigger_pct", 1.8))
            be_lock = float(setup.get("breakeven_lock_pct", 0.55))
            trail_act = float(setup.get("trail_activate_pct", 2.8))
            time_stop_min = int(setup.get("time_stop_minutes", 240))
        else:
            sl_pct = float(self.bot_cfg.get("stop_loss_pct", 2.5)) / 100.0
            tp_pct = float(self.bot_cfg.get("take_profit_pct", 7.5)) / 100.0
            trail_pct = float(self.bot_cfg.get("trailing_stop_pct", 2.0)) * (
                NEW_TOKEN_TRAIL_MULTIPLIER if is_new_token else 1.0
            )
            be_trig = 1.8 if is_max else 999.0
            be_lock = 0.55 if is_max else 0.0
            trail_act = 2.8 if is_max else 0.4
            time_stop_min = int(self.bot_cfg.get("params", {}).get("time_stop_minutes", 240)) if is_max else 0

        if side == "LONG":
            sl_px = entry_px * (1.0 - sl_pct)
            tp_px = entry_px * (1.0 + tp_pct)
        else:
            sl_px = entry_px * (1.0 + sl_pct)
            tp_px = entry_px * (1.0 - tp_pct)

        return {
            "coin": coin,
            "side": side,
            "entry_price": entry_px,
            "qty": qty,
            "margin_usd": margin_usd,
            "leverage": leverage,
            "stop_loss_price": sl_px,
            "take_profit_price": tp_px,
            "trailing_stop_pct": trail_pct,
            "breakeven_trigger_pct": be_trig,
            "breakeven_lock_pct": be_lock,
            "trail_activate_pct": trail_act,
            "breakeven_armed": False,
            "trail_armed": False,
            "time_stop_minutes": time_stop_min,
            "peak_price": entry_px,
            "is_new_token": is_new_token,
            "opened_at": now,
            "triggers_placed": False,
        }

    def _place_tpsl_triggers(self, pos_rec: Dict[str, Any]) -> bool:
        """Place exchange-side reduce-only SL and TP trigger orders on Hyperliquid."""
        if self.dry_run or self._exchange is None:
            return False
        coin = pos_rec["coin"]
        is_long = pos_rec["side"] == "LONG"
        close_is_buy = not is_long
        qty = float(pos_rec["qty"])
        sz_dec = int(self.feed.markets.get(coin, {}).get("sz_decimals", 0))
        sl_px = format_hl_trigger_price(float(pos_rec["stop_loss_price"]), sz_dec)
        tp_px = format_hl_trigger_price(float(pos_rec["take_profit_price"]), sz_dec)
        placed_any = False

        for kind, trig_px in (("sl", sl_px), ("tp", tp_px)):
            # Give market triggers a 5% slippage cushion on limit_px so fast wicks still fill
            slip_mult = 1.05 if close_is_buy else 0.95
            limit_px = format_hl_trigger_price(trig_px * slip_mult, sz_dec)
            try:
                resp = self._exchange.order(
                    coin,
                    close_is_buy,
                    qty,
                    limit_px,
                    {"trigger": {"triggerPx": trig_px, "isMarket": True, "tpsl": kind}},
                    reduce_only=True,
                )
                err = _parse_hl_order_error(resp)
                if err:
                    print(f"[ChampionLive] Exchange {kind.upper()} trigger rejected for {coin}: {err}")
                else:
                    placed_any = True
            except Exception as exc:
                print(f"[ChampionLive] Exchange {kind.upper()} trigger warning for {coin}: {exc}")
        pos_rec["triggers_placed"] = placed_any
        return placed_any

    def _cancel_coin_orders(self, coin: str) -> None:
        if self.dry_run or self._exchange is None or self._info is None:
            return
        try:
            open_orders = self._info.open_orders(self.account_address) or []
            for o in open_orders:
                if o.get("coin") == coin and o.get("oid") is not None:
                    try:
                        self._exchange.cancel(coin, int(o["oid"]))
                    except Exception:
                        pass
        except Exception as exc:
            print(f"[ChampionLive] Cancel orders warning for {coin}: {exc}")

    def reconcile_positions(self, now: Optional[float] = None) -> Dict[str, Any]:
        """Reconcile tracked local SL/TP/trailing metadata against Hyperliquid user_state."""
        now = now or time.time()
        acct = self.fetch_live_account_state()
        live_by_coin = {p["coin"]: p for p in acct["positions"]}
        added: List[str] = []
        removed: List[str] = []

        for coin in list(self.tracked_positions.keys()):
            if coin not in live_by_coin:
                self.tracked_positions.pop(coin, None)
                removed.append(coin)

        for coin, live_pos in live_by_coin.items():
            if coin not in self.tracked_positions:
                entry_px = float(live_pos["entry_px"]) or float(self.feed.markets.get(coin, {}).get("mark_px", 0.0))
                qty = abs(float(live_pos["szi"]))
                lev = int(self.bot_cfg.get("preferred_leverage", 5))
                margin = (entry_px * qty) / max(1, lev)
                is_new = bool(self.feed.markets.get(coin, {}).get("is_new_token", False))
                rec = self._build_position_record(
                    coin, live_pos["side"], entry_px, qty, margin, lev, is_new, now
                )
                self._place_tpsl_triggers(rec)
                self.tracked_positions[coin] = rec
                added.append(coin)

        if self.daily_start_equity_usd <= 0.0:
            self.daily_start_equity_usd = float(acct["equity_usd"])
            self.daily_date = _utc_day(now)

        self._save_local_state()
        return {"equity_usd": acct["equity_usd"], "added": added, "removed": removed, "open_count": len(live_by_coin)}

    async def check_kill_switch(self, equity_usd: float, open_positions: list[Dict[str, Any]]) -> bool:
        """Hard-coded emergency stop if real equity falls below ₹1,000."""
        equity_inr = equity_usd * self.cfg.usd_inr_rate
        if equity_inr < self.cfg.live_kill_switch_inr:
            self.kill_switch_triggered = True
            if not self.dry_run and self._exchange is not None:
                for p in open_positions:
                    try:
                        self._cancel_coin_orders(p["coin"])
                        self._exchange.market_close(p["coin"])
                    except Exception as exc:
                        print(f"[KILL-SWITCH] Error closing {p['coin']}: {exc}")
            self.tracked_positions.clear()
            self._save_local_state()
            await self.telegram.notify_kill_switch(
                equity_usd,
                self.cfg.usd_inr_rate,
                f"Live equity ₹{equity_inr:,.0f} breached ₹{self.cfg.live_kill_switch_inr:,.0f} floor",
            )
            return True
        return False

    async def check_daily_drawdown_breaker(
        self,
        equity_usd: float,
        open_positions: list[Dict[str, Any]],
        now: Optional[float] = None,
    ) -> bool:
        """Pause live trading for cooldown window if daily drawdown exceeds threshold."""
        now = now or time.time()
        today = _utc_day(now)
        if self.daily_date != today or self.daily_start_equity_usd <= 0.0:
            self.daily_date = today
            self.daily_start_equity_usd = max(equity_usd, 0.01)
            if now >= self.cooldown_until:
                self.cooldown_until = 0.0
            self._save_local_state()
        elif self.cooldown_until > 0.0 and now >= self.cooldown_until:
            # Cooldown expired on the same UTC day: reset daily baseline so trading can resume cleanly
            self.cooldown_until = 0.0
            self.daily_start_equity_usd = max(equity_usd, 0.01)
            self._save_local_state()

        if now < self.cooldown_until:
            return True

        dd_pct = ((self.daily_start_equity_usd - equity_usd) / self.daily_start_equity_usd) * 100.0
        if dd_pct >= self.daily_max_drawdown_pct:
            self.cooldown_until = now + self.daily_cooldown_sec
            for p in open_positions:
                closed = await self._execute_close(p["coin"], "DRAWDOWN_BREAKER", equity_usd, now)
                if not closed and not self.dry_run and self._exchange is not None:
                    try:
                        self._cancel_coin_orders(p["coin"])
                        self._exchange.market_close(p["coin"])
                    except Exception as exc:
                        print(f"[ChampionLive] Drawdown close fallback warning for {p['coin']}: {exc}")
            self._save_local_state()
            await self.telegram.send(
                f"<b>⏸️ DAILY DRAWDOWN BREAKER ({self.bot_cfg['name']})</b>\n"
                f"Daily drawdown hit <b>{dd_pct:.2f}%</b> (limit {self.daily_max_drawdown_pct:.1f}%).\n"
                f"Open positions closed. Cooldown for {self.daily_cooldown_sec // 60} min."
            )
            return True
        return False

    async def _execute_close(
        self,
        coin: str,
        reason: str,
        equity_usd: float,
        now: float,
    ) -> bool:
        rec = self.tracked_positions.get(coin)
        if not rec:
            return False
        mark_px = float(self.feed.markets.get(coin, {}).get("mark_px", rec["entry_price"]))
        if self.dry_run:
            print(
                f"[DRY-RUN CLOSE] {self.bot_cfg['name']} -> CLOSE {rec['side']} {coin} "
                f"@ ${mark_px:.6g} ({reason})"
            )
        else:
            self._cancel_coin_orders(coin)
            try:
                resp = self._exchange.market_close(coin)
                err = _parse_hl_order_error(resp)
                if err:
                    print(f"[ChampionLive] market_close rejected for {coin}: {err}")
                    return False
            except Exception as exc:
                print(f"[ChampionLive] market_close error for {coin}: {exc}")
                return False

        self.tracked_positions.pop(coin, None)
        self._save_local_state()
        await self.telegram.notify_live_trade(
            self.bot_cfg["name"],
            coin,
            rec["side"],
            f"CLOSE ({reason})",
            float(rec["margin_usd"]),
            int(rec["leverage"]),
            float(rec["entry_price"]),
            mark_px,
            equity_usd,
            self.cfg.usd_inr_rate,
            is_new_token=bool(rec.get("is_new_token", False)),
        )
        return True

    async def evaluate_open_exits(self, now: Optional[float] = None, equity_usd: Optional[float] = None) -> List[str]:
        """Check TP / Breakeven / Delayed Trail / SL / Time-Stop on tracked live positions."""
        now = now or time.time()
        closed_coins: List[str] = []
        if not self.tracked_positions:
            return closed_coins

        if equity_usd is None:
            equity_usd = self.daily_start_equity_usd or self.cfg.initial_capital_usd
        coin_cd_sec = float(self.bot_cfg.get("params", {}).get("coin_cooldown_sec", 2700))
        is_max = self.bot_cfg.get("archetype") == "max_ensemble"

        for coin in list(self.tracked_positions.keys()):
            rec = self.tracked_positions.get(coin)
            if not rec:
                continue
            mkt = self.feed.markets.get(coin)
            if not mkt:
                continue
            mark_px = float(mkt["mark_px"])
            entry_px = float(rec["entry_price"])
            side = rec["side"]
            sl_px = float(rec["stop_loss_price"])
            tp_px = float(rec["take_profit_price"])
            trail_pct = float(rec["trailing_stop_pct"]) / 100.0
            be_trig = float(rec.get("breakeven_trigger_pct", 1.8 if is_max else 999.0))
            be_lock = float(rec.get("breakeven_lock_pct", 0.55 if is_max else 0.0))
            trail_act = float(rec.get("trail_activate_pct", 2.8 if is_max else 0.4))
            time_stop_min = float(rec.get("time_stop_minutes", 240 if is_max else 0))

            peak_px = (
                max(float(rec["peak_price"]), mark_px)
                if side == "LONG"
                else min(float(rec["peak_price"]), mark_px)
            )
            rec["peak_price"] = peak_px
            peak_gain_pct = (
                ((peak_px - entry_px) / max(1e-9, entry_px)) * 100.0
                if side == "LONG"
                else ((entry_px - peak_px) / max(1e-9, entry_px)) * 100.0
            )
            if peak_gain_pct >= be_trig:
                rec["breakeven_armed"] = True
            if peak_gain_pct >= trail_act:
                rec["trail_armed"] = True
            be_armed = bool(rec.get("breakeven_armed", False))
            trail_armed = bool(rec.get("trail_armed", False))

            close_reason: Optional[str] = None
            if side == "LONG":
                be_stop_px = entry_px * (1.0 + be_lock / 100.0)
                eff_sl = sl_px
                if be_armed:
                    eff_sl = max(eff_sl, be_stop_px)
                if trail_armed:
                    eff_sl = max(eff_sl, peak_px * (1.0 - trail_pct))
                if mark_px >= tp_px:
                    close_reason = "TAKE_PROFIT"
                elif mark_px <= eff_sl:
                    if trail_armed and (not is_max or eff_sl > be_stop_px + 1e-12):
                        close_reason = "TRAILING_STOP"
                    elif be_armed and eff_sl >= be_stop_px - 1e-12:
                        close_reason = "BREAKEVEN_STOP"
                    else:
                        close_reason = "STOP_LOSS"
            else:
                be_stop_px = entry_px * (1.0 - be_lock / 100.0)
                eff_sl = sl_px
                if be_armed:
                    eff_sl = min(eff_sl, be_stop_px)
                if trail_armed:
                    eff_sl = min(eff_sl, peak_px * (1.0 + trail_pct))
                if mark_px <= tp_px:
                    close_reason = "TAKE_PROFIT"
                elif mark_px >= eff_sl:
                    if trail_armed and (not is_max or eff_sl < be_stop_px - 1e-12):
                        close_reason = "TRAILING_STOP"
                    elif be_armed and eff_sl <= be_stop_px + 1e-12:
                        close_reason = "BREAKEVEN_STOP"
                    else:
                        close_reason = "STOP_LOSS"

            if not close_reason and time_stop_min > 0:
                hold_min = (now - float(rec["opened_at"])) / 60.0
                move_pct = abs((mark_px - entry_px) / max(1e-9, entry_px)) * 100.0
                if hold_min >= time_stop_min and move_pct < 0.6:
                    close_reason = "TIME_STOP"

            if close_reason:
                if await self._execute_close(coin, close_reason, equity_usd, now):
                    if close_reason in ("STOP_LOSS", "TIME_STOP"):
                        self._coin_cooldown_until[coin] = now + coin_cd_sec
                    closed_coins.append(coin)
        self._save_local_state()
        return closed_coins

    async def on_mids_tick(self, updated_mids: Dict[str, float], now: float) -> None:
        """Sub-second allMids WebSocket callback for live SL/TP/trailing exits."""
        if not any(c in self.tracked_positions for c in updated_mids):
            return
        async with self._lock:
            try:
                await self.evaluate_open_exits(now=now)
            except Exception as exc:
                print(f"[ChampionLive] WS exit evaluation warning: {exc}")

    async def step_once(self, session: aiohttp.ClientSession) -> None:
        await self.feed.refresh_metadata(session, check_listing_age=False)
        await self.feed.refresh_candles(session)

        async with self._lock:
            acct = self.fetch_live_account_state()
            equity_usd = acct["equity_usd"]
            positions = acct["positions"]

            if await self.check_kill_switch(equity_usd, positions):
                return

            now = time.time()
            # Reconcile tracked metadata if exchange closed via trigger while between loops
            live_coins = {p["coin"] for p in positions}
            for c in list(self.tracked_positions.keys()):
                if c not in live_coins:
                    rec = self.tracked_positions.pop(c, None)
                    self._cancel_coin_orders(c)
                    if rec:
                        mark_px = float(self.feed.markets.get(c, {}).get("mark_px", rec["entry_price"]))
                        await self.telegram.notify_live_trade(
                            self.bot_cfg["name"],
                            c,
                            rec["side"],
                            "CLOSE (EXCHANGE_TRIGGER)",
                            float(rec["margin_usd"]),
                            int(rec["leverage"]),
                            float(rec["entry_price"]),
                            mark_px,
                            equity_usd,
                            self.cfg.usd_inr_rate,
                            is_new_token=bool(rec.get("is_new_token", False)),
                        )
            if not self.dry_run and any(c not in self.tracked_positions for c in live_coins):
                self.reconcile_positions(now=now)
            self._save_local_state()

            # Check SL/TP/Trailing exits immediately
            await self.evaluate_open_exits(now=now, equity_usd=equity_usd)
            if await self.check_daily_drawdown_breaker(equity_usd, positions, now=now):
                return

            if self.heartbeat_enabled and now - self._last_heartbeat_ts >= self.cfg.heartbeat_interval_sec:
                self._last_heartbeat_ts = now
                await self.telegram.notify_heartbeat(
                    "LIVE_CHAMPION",
                    "TESTNET" if self.use_testnet else "LIVE",
                    1,
                    self.bot_cfg["name"],
                    equity_usd,
                    self.cfg.usd_inr_rate,
                )

            # Re-check open positions count after exits
            acct = self.fetch_live_account_state()
            positions = acct["positions"]
            cooldown = float(self.bot_cfg.get("params", {}).get("cooldown_sec", 30))
            if len(positions) >= int(self.bot_cfg.get("max_open_positions", 1)):
                return
            if now - self._last_trade_ts < cooldown:
                return

            open_coins = {p["coin"] for p in positions}
            candidate_coins = rank_coins_by_liquidity(
                self.feed.markets,
                list(self.bot_cfg.get("preferred_coins", [])) + list(self.cfg.memecoins),
            )
            is_max = self.bot_cfg.get("archetype") == "max_ensemble"
            scored_candidates: List[Dict[str, Any]] = []
            for coin in candidate_coins:
                if coin in BLACKLISTED_COINS or coin in open_coins:
                    continue
                if now < self._coin_cooldown_until.get(coin, 0.0):
                    continue
                market = self.feed.markets.get(coin)
                if not market:
                    continue
                c1 = self.feed.candles_1m.get(coin, [])
                c5 = self.feed.candles_5m.get(coin, [])
                c15 = self.feed.candles_15m.get(coin, [])
                c1h = self.feed.candles_1h.get(coin, [])

                if is_max:
                    if int(market.get("listing_age_days", 30)) < NEW_TOKEN_MIN_LISTING_DAYS:
                        continue
                    if float(market.get("day_volume_usd", 0.0)) < self.max_min_vol_usd:
                        continue
                    setup = evaluate_max_setup(c1, c5, c15, c1h, {**market, "is_new_token": False}, self.bot_cfg)
                    if setup:
                        scored_candidates.append({"coin": coin, "market": market, "setup": setup})
                else:
                    side, reason = evaluate_strategy_signal(self.bot_cfg, c1, c5, market, candles_15m=c15, candles_1h=c1h)
                    if side:
                        scored_candidates.append(
                            {
                                "coin": coin,
                                "market": market,
                                "setup": {
                                    "coin": coin,
                                    "side": side,
                                    "reason": reason,
                                    "total_score": float(market.get("day_volume_usd", 0.0)),
                                    "recommended_leverage": int(self.bot_cfg.get("preferred_leverage", 5)),
                                    "risk_budget_pct": 0.0,
                                    "sl_pct": float(self.bot_cfg.get("stop_loss_pct", 4.36)),
                                    "tp_pct": float(self.bot_cfg.get("take_profit_pct", 8.28)),
                                    "trail_pct": float(self.bot_cfg.get("trailing_stop_pct", 2.62)),
                                },
                            }
                        )

            scored_candidates.sort(key=lambda item: float(item["setup"]["total_score"]), reverse=True)
            for item in scored_candidates:
                coin = item["coin"]
                market = item["market"]
                setup = item["setup"]
                side = str(setup["side"])
                reason = str(setup["reason"])

                is_new = False if is_max else bool(market.get("is_new_token", False))
                max_lev = int(market.get("max_leverage", 5))
                eff_lev = max(1, min(int(setup["recommended_leverage"]), max_lev))
                if is_max:
                    sl_pct = float(setup["sl_pct"])
                    risk_usd = equity_usd * (float(setup["risk_budget_pct"]) / 100.0)
                    notional = risk_usd / max(0.005, sl_pct / 100.0)
                    margin = min(equity_usd * 0.60, notional / eff_lev)
                    notional = margin * eff_lev
                    if notional < MIN_ORDER_NOTIONAL_USD:
                        needed = MIN_ORDER_NOTIONAL_USD / eff_lev
                        max_sl_loss = MIN_ORDER_NOTIONAL_USD * (sl_pct / 100.0)
                        if needed <= equity_usd * 0.75 and max_sl_loss <= equity_usd * 0.055:
                            margin = needed
                            notional = MIN_ORDER_NOTIONAL_USD
                        else:
                            continue
                else:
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

                # l2Book spread & depth slippage guard before live entry
                book = await self.feed.fetch_l2_book(session, coin, max_age_sec=1.5)
                if book:
                    guard = evaluate_l2_execution(
                        book,
                        side,
                        notional,
                        max_spread_bps=self.max_spread_bps,
                        max_slippage_bps=self.max_slippage_bps,
                    )
                    if not guard["ok"]:
                        print(f"[ChampionLive] L2 guard blocked {side} {coin}: {guard['reason']}")
                        continue

                mark_px = float(market["mark_px"])
                sz_decimals = int(market.get("sz_decimals", 0))
                qty = round(notional / mark_px, sz_decimals)
                if qty * mark_px < 10.05:
                    step = 10.0 ** sz_decimals
                    qty = math.ceil((MIN_ORDER_NOTIONAL_USD / mark_px) * step) / step
                    adj_notional = qty * mark_px
                    adj_margin = adj_notional / eff_lev
                    if adj_margin > equity_usd * 0.88:
                        continue
                    notional = adj_notional
                    margin = adj_margin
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
                    open_resp = self._exchange.market_open(coin, is_buy, qty, None, 0.01)
                    open_err = _parse_hl_order_error(open_resp)
                    if open_err:
                        print(f"[ChampionLive] market_open rejected for {coin}: {open_err}")
                        continue

                rec = self._build_position_record(
                    coin, side, mark_px, qty, margin, eff_lev, is_new, now, setup=(setup if is_max else None)
                )
                if not self.dry_run:
                    self._place_tpsl_triggers(rec)
                self.tracked_positions[coin] = rec
                self._save_local_state()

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
        self.feed.add_mids_callback(self.on_mids_tick)
        await self.feed.start_ws()
        try:
            async with aiohttp.ClientSession() as session:
                self.cfg.usd_inr_rate = await self.feed.fetch_usd_inr_rate(session)
                await self.feed.refresh_metadata(session, check_listing_age=True)
                recon = self.reconcile_positions()
                net_label = "TESTNET" if self.use_testnet else "MAINNET"
                print(
                    f"[ChampionLive] Running {self.bot_cfg['name']} ({net_label}, dry_run={self.dry_run}) | "
                    f"Equity=${recon['equity_usd']:.2f} | Reconciled open={recon['open_count']}"
                )
                while not self.kill_switch_triggered:
                    try:
                        await self.step_once(session)
                    except Exception as exc:
                        print(f"[ChampionLive] Tick warning: {exc}")
                    await asyncio.sleep(15)
        finally:
            await self.feed.stop_ws()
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
