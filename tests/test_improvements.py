"""Tests for paper trading ledger, shadow comparison, l2Book guard, live exits, reconciliation, secret redaction, and UI separation."""

from __future__ import annotations

import asyncio
import json
import time

from aiohttp.test_utils import TestClient, TestServer

from config import TAKER_FEE_RATE, TournamentConfig, WEB_GUI_DIR
from engine.arena_engine import ArenaEngine
from engine.champion_live import LiveChampionRunner, format_hl_trigger_price, load_champion_config
from engine.db import TournamentDB
from engine.hyperliquid_feed import HyperliquidFeed, evaluate_l2_execution
from engine.paper_trader import PaperTrader


def _make_ema_cross_candles(base: float = 1.0, count: int = 35, bull_cross: bool = True):
    candles = []
    # Build steady flat/slightly declining series then sharp turn on last candle so EMA(3) crosses EMA(19)
    for i in range(count):
        if bull_cross:
            px = base * (1.0 - 0.001 * i) if i < count - 1 else base * 1.04
        else:
            px = base * (1.0 + 0.001 * i) if i < count - 1 else base * 0.96
        candles.append(
            {
                "t": float(i * 60000),
                "o": px * 0.999,
                "h": px * 1.002,
                "l": px * 0.998,
                "c": px,
                "v": 5000.0,
            }
        )
    return candles


def _make_l2_book(mid: float = 1.0, spread_bps: float = 6.0, level_usd: float = 5000.0):
    half = mid * (spread_bps / 20_000.0)
    bid = mid - half
    ask = mid + half
    return {
        "levels": [
            [{"px": str(bid), "sz": str(level_usd / bid)}, {"px": str(bid * 0.998), "sz": str(level_usd / bid)}],
            [{"px": str(ask), "sz": str(level_usd / ask)}, {"px": str(ask * 1.002), "sz": str(level_usd / ask)}],
        ]
    }


def test_l2book_spread_and_depth_guard():
    good_book = _make_l2_book(mid=1.0, spread_bps=8.0, level_usd=2000.0)
    res_ok = evaluate_l2_execution(good_book, "LONG", notional_usd=100.0, max_spread_bps=25.0, max_slippage_bps=35.0)
    assert res_ok["ok"] is True
    assert res_ok["spread_bps"] < 9.0
    assert res_ok["slippage_bps"] < 10.0

    wide_book = _make_l2_book(mid=1.0, spread_bps=60.0, level_usd=2000.0)
    res_wide = evaluate_l2_execution(wide_book, "LONG", notional_usd=100.0, max_spread_bps=25.0, max_slippage_bps=35.0)
    assert res_wide["ok"] is False
    assert "SPREAD_TOO_WIDE" in res_wide["reason"]

    thin_book = _make_l2_book(mid=1.0, spread_bps=6.0, level_usd=20.0)
    res_thin = evaluate_l2_execution(thin_book, "LONG", notional_usd=100.0, max_spread_bps=25.0, max_slippage_bps=35.0)
    assert res_thin["ok"] is False
    assert "INSUFFICIENT_DEPTH" in res_thin["reason"]

    # High slippage when deep levels sit far away
    skewed_book = {
        "levels": [
            [{"px": "0.9995", "sz": "1000"}],
            [{"px": "1.0005", "sz": "10"}, {"px": "1.02", "sz": "1000"}],
        ]
    }
    res_slip = evaluate_l2_execution(skewed_book, "LONG", notional_usd=100.0, max_spread_bps=25.0, max_slippage_bps=35.0)
    assert res_slip["ok"] is False
    assert "SLIPPAGE_TOO_HIGH" in res_slip["reason"]


def test_paper_trader_primary_vs_shadow_and_persistence(tmp_path):
    cfg = TournamentConfig()
    db_path = tmp_path / "paper.db"
    db = TournamentDB(db_path)
    champ_cfg = load_champion_config(db_path=tmp_path / "no.db", bot_id=67)
    assert champ_cfg["name"] == "SavageBlade"
    feed = HyperliquidFeed(cfg.memecoins)
    now = 1_800_000_000.0

    # MELANIA has $1.2M volume (below primary $3M gate, above shadow $750K gate) and >21d age
    # Wait: first verify market-wide freeze (< $3M on all coins): Primary stands by, Shadow enters MELANIA ($1.2M >= $750K)
    feed.active_coins = ["MELANIA", "USELESS"]
    feed.markets = {
        "MELANIA": {
            "coin": "MELANIA",
            "mark_px": 1.0,
            "day_volume_usd": 1_200_000.0,
            "funding_rate": 0.0,
            "max_leverage": 6,
            "sz_decimals": 1,
            "listing_age_days": 45,
            "is_new_token": True,
            "change_15m_pct": 1.5,
            "updated_at": now,
        },
        "USELESS": {
            "coin": "USELESS",
            "mark_px": 0.5,
            "day_volume_usd": 800_000.0,
            "funding_rate": 0.0,
            "max_leverage": 3,
            "sz_decimals": 0,
            "listing_age_days": 60,
            "is_new_token": True,
            "change_15m_pct": 1.5,
            "updated_at": now,
        },
    }
    feed.candles_1m = {
        "MELANIA": _make_ema_cross_candles(1.0, count=90, bull_cross=True),
        "USELESS": _make_ema_cross_candles(0.5, count=90, bull_cross=True),
    }
    feed.candles_5m = dict(feed.candles_1m)

    books = {
        "MELANIA": _make_l2_book(1.0, spread_bps=6.0, level_usd=5000.0),
        "USELESS": _make_l2_book(0.5, spread_bps=6.0, level_usd=5000.0),
    }

    trader = PaperTrader(db, feed, champ_cfg, cfg)
    trader.step_sync(now=now, books_by_coin=books)
    snap = trader.get_snapshot()

    # Primary stays idle with a clear LIQUIDITY_GATE event; Shadow picks highest-volume eligible coin (MELANIA $1.2M > USELESS $800K)!
    assert len(snap["variants"]["primary"]["open_positions"]) == 0
    assert any(e["event_type"] == "LIQUIDITY_GATE" for e in snap["variants"]["primary"]["recent_events"])
    assert len(snap["variants"]["shadow"]["open_positions"]) == 1
    assert snap["variants"]["shadow"]["open_positions"][0]["coin"] == "MELANIA"
    assert snap["variants"]["shadow"]["total_fees_usd"] > 0
    assert snap["variants"]["shadow"]["total_slippage_usd"] > 0

    # Once a liquid watchlist perp (DOGE $20M) clears $3M, Primary rotates into it automatically sorted by liquidity!
    feed.active_coins.append("DOGE")
    feed.markets["DOGE"] = {
        "coin": "DOGE",
        "mark_px": 0.2,
        "day_volume_usd": 20_000_000.0,
        "funding_rate": 0.0,
        "max_leverage": 10,
        "sz_decimals": 0,
        "listing_age_days": 365,
        "is_new_token": False,
        "change_15m_pct": 1.5,
        "updated_at": now,
    }
    feed.candles_1m["DOGE"] = _make_ema_cross_candles(0.2, count=90, bull_cross=True)
    feed.candles_5m["DOGE"] = feed.candles_1m["DOGE"]
    books["DOGE"] = _make_l2_book(0.2, spread_bps=6.0, level_usd=5000.0)
    trader.step_sync(now=now + 1.0, books_by_coin=books)
    snap_rot = trader.get_snapshot()
    assert len(snap_rot["variants"]["primary"]["open_positions"]) == 1
    assert snap_rot["variants"]["primary"]["open_positions"][0]["coin"] == "DOGE"

    # Verify persistence across new DB + PaperTrader instance
    db.close()
    db2 = TournamentDB(db_path)
    trader2 = PaperTrader(db2, feed, champ_cfg, cfg)
    snap2 = trader2.get_snapshot()
    assert len(snap2["variants"]["shadow"]["open_positions"]) == 1

    # Simulate sub-second WebSocket allMids pump +9% -> triggers TAKE_PROFIT!
    feed.markets["MELANIA"]["mark_px"] = 1.095
    asyncio.run(trader2.on_mids_tick({"MELANIA": 1.095}, now + 5))
    snap3 = trader2.get_snapshot()
    assert len(snap3["variants"]["shadow"]["open_positions"]) == 0
    assert snap3["variants"]["shadow"]["wins"] == 1
    assert snap3["variants"]["shadow"]["exit_reason_counts"].get("TAKE_PROFIT") == 1
    assert snap3["variants"]["shadow"]["total_return_pct"] > 0
    db2.close()


def test_paper_trader_trailing_stop_and_drawdown_breaker(tmp_path):
    cfg = TournamentConfig()
    db = TournamentDB(tmp_path / "trail.db")
    champ_cfg = load_champion_config(db_path=tmp_path / "no.db", bot_id=67)
    assert champ_cfg["name"] == "SavageBlade"
    feed = HyperliquidFeed(cfg.memecoins)
    now = 1_800_000_000.0

    feed.active_coins = ["kBONK"]
    feed.markets = {
        "kBONK": {
            "coin": "kBONK",
            "mark_px": 1.0,
            "day_volume_usd": 15_000_000.0,
            "funding_rate": 0.0,
            "max_leverage": 10,
            "sz_decimals": 0,
            "listing_age_days": 120,
            "is_new_token": False,
            "change_15m_pct": 1.2,
            "updated_at": now,
        }
    }
    feed.candles_1m = {"kBONK": _make_ema_cross_candles(1.0, count=90, bull_cross=True)}
    feed.candles_5m = dict(feed.candles_1m)
    books = {"kBONK": _make_l2_book(1.0, spread_bps=4.0, level_usd=5000.0)}

    trader = PaperTrader(db, feed, champ_cfg, cfg)
    trader.step_sync(now=now, books_by_coin=books)
    assert len(trader.get_snapshot()["variants"]["primary"]["open_positions"]) == 1

    # Price rallies +4% (peak 1.04) then drops -3% to 1.008 -> breaches 2.62% trailing stop!
    feed.markets["kBONK"]["mark_px"] = 1.04
    trader.check_exits(now + 2, books_by_coin=books)
    assert len(trader.get_snapshot()["variants"]["primary"]["open_positions"]) == 1

    feed.markets["kBONK"]["mark_px"] = 1.005
    trader.check_exits(now + 4, books_by_coin=books)
    snap = trader.get_snapshot()
    assert len(snap["variants"]["primary"]["open_positions"]) == 0
    assert snap["variants"]["primary"]["exit_reason_counts"].get("TRAILING_STOP") == 1

    # Test wide spread blocks primary entry
    wide = {"kBONK": _make_l2_book(1.0, spread_bps=80.0, level_usd=5000.0)}
    trader.step_sync(now=now + 100, books_by_coin=wide)
    assert len(trader.get_snapshot()["variants"]["primary"]["open_positions"]) == 0
    assert trader.get_snapshot()["variants"]["primary"]["guard_blocks"] >= 1

    # Test daily drawdown breaker pauses account
    with db.conn:
        db.conn.execute(
            "UPDATE paper_accounts SET realized_pnl_usd = -5.0, equity_usd = 16.48 WHERE variant = 'primary'"
        )
    trader.step_sync(now=now + 105, books_by_coin=books)
    assert trader.get_snapshot()["variants"]["primary"]["status"] == "PAUSED_DRAWDOWN"
    db.close()


def test_live_runner_testnet_reconciliation_and_subsecond_exits(tmp_path, monkeypatch):
    monkeypatch.setenv("HL_USE_TESTNET", "true")
    cfg = TournamentConfig()
    champ_cfg = load_champion_config(db_path=tmp_path / "no.db", bot_id=67)
    runner = LiveChampionRunner(champ_cfg, cfg=cfg, dry_run=False, state_path=tmp_path / "live_state.json")
    assert runner.use_testnet is True
    assert "hyperliquid-testnet.xyz" in runner.feed.info_url
    assert "hyperliquid-testnet.xyz" in runner.feed.ws_url

    # Verify Hyperliquid trigger price rounding <= 5 sig-figs
    assert format_hl_trigger_price(0.01234567, sz_decimals=0) == 0.012346
    assert format_hl_trigger_price(1.23456, sz_decimals=2) == 1.2346

    class FakeInfo:
        def user_state(self, _addr):
            return {
                "marginSummary": {"accountValue": "25.0"},
                "assetPositions": [
                    {"position": {"coin": "kBONK", "szi": "100", "entryPx": "0.10", "unrealizedPnl": "0.5"}}
                ],
            }

        def open_orders(self, _addr):
            return [{"coin": "kBONK", "oid": 999}]

    class FakeExchange:
        def __init__(self):
            self.orders = []
            self.closed = []
            self.cancelled = []

        def order(self, coin, is_buy, sz, limit_px, order_type, reduce_only=False):
            self.orders.append((coin, is_buy, sz, limit_px, order_type, reduce_only))

        def market_close(self, coin):
            self.closed.append(coin)

        def cancel(self, coin, oid):
            self.cancelled.append((coin, oid))

    runner._info = FakeInfo()
    runner._exchange = FakeExchange()
    runner.feed.markets["kBONK"] = {"coin": "kBONK", "mark_px": 0.10, "sz_decimals": 0, "is_new_token": False}

    recon = runner.reconcile_positions(now=1_800_000_000.0)
    assert recon["added"] == ["kBONK"]
    assert "kBONK" in runner.tracked_positions
    assert len(runner._exchange.orders) == 2  # SL + TP exchange triggers placed!

    # Sub-second WebSocket allMids rally then pullback triggers TRAILING_STOP close
    runner.feed.markets["kBONK"]["mark_px"] = 0.105
    asyncio.run(runner.on_mids_tick({"kBONK": 0.105}, 1_800_000_002.0))
    assert "kBONK" in runner.tracked_positions

    runner.feed.markets["kBONK"]["mark_px"] = 0.101
    asyncio.run(runner.on_mids_tick({"kBONK": 0.101}, 1_800_000_004.0))
    assert "kBONK" not in runner.tracked_positions
    assert runner._exchange.closed == ["kBONK"]
    assert runner._exchange.cancelled == [("kBONK", 999)]


def test_public_api_redacts_secrets_preserves_paper_and_no_tournament_heartbeat(tmp_path, monkeypatch):
    cfg = TournamentConfig()
    engine = ArenaEngine(cfg=cfg, db_path=tmp_path / "arena.db")
    asyncio.run(engine.initialize(reset_db=False))

    # 1. Tournament heartbeat must NOT be in run_loop
    import inspect
    loop_src = inspect.getsource(ArenaEngine.run_loop)
    assert "notify_heartbeat" not in loop_src

    # 2. Paper trader initialized & preserved across restore_from_snapshot
    assert engine.paper_trader is not None
    with engine.db.conn:
        engine.db.conn.execute("UPDATE paper_accounts SET wins = 7 WHERE variant = 'primary'")
    snap_path = tmp_path / "snap.json"
    from config import RESTORE_SNAPSHOT_PATH
    if RESTORE_SNAPSHOT_PATH.exists():
        snap = json.loads(RESTORE_SNAPSHOT_PATH.read_text(encoding="utf-8"))
        engine.db.restore_from_snapshot(snap)
        wins_row = engine.db.conn.execute("SELECT wins FROM paper_accounts WHERE variant = 'primary'").fetchone()
        assert wins_row["wins"] == 7

    # 3. Public HTTP endpoints must redact ALL strategy secrets
    async def _check_http():
        app = engine.build_web_app()
        async with TestClient(TestServer(app)) as client:
            r_state = await client.get("/api/state")
            assert r_state.status == 200
            body = await r_state.text()
            for secret in (
                "ema_crossover_trend",
                "ema_fast",
                "ema_slow",
                "trend_confirm_pct",
                "EMA_BULL_CROSS",
                "stop_loss_pct",
                "take_profit_pct",
                "trailing_stop_pct",
                "stop_loss_price",
                "take_profit_price",
                "position_size_pct",
                "preferred_coins",
            ):
                assert secret not in body, f"Secret leaked in /api/state: {secret}"

            data = json.loads(body)
            assert "paper" in data
            assert "primary" in data["paper"]["variants"]
            assert "shadow" in data["paper"]["variants"]
            assert all("config" not in b for b in data["bots"])

            r_bot = await client.get("/api/bot/67")
            assert r_bot.status == 200
            bot_body = await r_bot.text()
            for secret in ("ema_crossover_trend", "ema_fast", "ema_slow", "EMA_BULL_CROSS"):
                assert secret not in bot_body
            bot_data = json.loads(bot_body)
            assert "config" not in bot_data

            r_paper = await client.get("/api/paper")
            assert r_paper.status == 200
            paper_data = await r_paper.json()
            assert "primary" in paper_data["variants"]

            r_x = await client.get("/api/x-posts")
            assert r_x.status == 404

    asyncio.run(_check_http())
    engine.db.close()


def test_frontend_ui_separation_and_no_secret_leaks():
    html_text = (WEB_GUI_DIR / "index.html").read_text(encoding="utf-8")
    js_text = (WEB_GUI_DIR / "app.js").read_text(encoding="utf-8")
    css_text = (WEB_GUI_DIR / "styles.css").read_text(encoding="utf-8")

    # Separate Paper Trading vs Tournament Archive modes
    assert 'data-mode="paper"' in html_text
    assert 'data-mode="archive"' in html_text
    assert "Paper Trading" in html_text
    assert "Tournament Archive" in html_text

    # No Strategy Configuration JSON box or raw secret leaks in frontend
    assert "modal-json" not in html_text
    assert "modal-json" not in js_text
    for secret in ("ema_crossover_trend", "ema_fast", "ema_slow", "trend_confirm_pct", "4.36", "8.28", "2.62", "65.13"):
        assert secret not in html_text
        assert secret not in js_text
    assert len(css_text) > 1000


def test_live_same_day_cooldown_reset_and_order_error_guards(tmp_path, monkeypatch):
    monkeypatch.setenv("HL_USE_TESTNET", "true")
    cfg = TournamentConfig()
    champ_cfg = load_champion_config(db_path=tmp_path / "no.db", bot_id=67)
    runner = LiveChampionRunner(champ_cfg, cfg=cfg, dry_run=False, state_path=tmp_path / "state.json")

    now = 1_800_000_000.0
    runner.daily_date = "2027-01-15"
    runner.daily_start_equity_usd = 100.0
    runner.cooldown_until = 0.0

    class FakeExchange:
        def __init__(self):
            self.orders = []
            self.closed = []
            self.cancelled = []
            self.reject_close = False

        def order(self, coin, is_buy, sz, limit_px, order_type, reduce_only=False):
            self.orders.append((coin, is_buy, sz, limit_px, order_type, reduce_only))
            return {"status": "ok", "response": {"type": "order", "data": {"statuses": [{"resting": {"oid": 1}}]}}}

        def market_close(self, coin):
            if self.reject_close:
                return {"status": "err", "response": "Simulated close rejection"}
            self.closed.append(coin)
            return {"status": "ok"}

        def cancel(self, coin, oid):
            self.cancelled.append((coin, oid))

    class FakeInfo:
        def open_orders(self, _addr):
            return [{"coin": "kBONK", "oid": 555}]

    runner._info = FakeInfo()
    runner._exchange = FakeExchange()
    runner.feed.markets["kBONK"] = {"coin": "kBONK", "mark_px": 1.0, "sz_decimals": 0, "is_new_token": False}

    # Verify SL/TP triggers have 5% slippage cushion on limit_px (different from triggerPx)
    rec = runner._build_position_record("kBONK", "LONG", 1.0, 20.0, 10.0, 6, False, now)
    assert runner._place_tpsl_triggers(rec) is True
    for _, _, _, limit_px, otype, reduce_only in runner._exchange.orders:
        assert reduce_only is True
        trig_px = otype["trigger"]["triggerPx"]
        assert limit_px < trig_px  # Selling to close LONG -> limit_px below triggerPx for fill room

    # Verify rejected market_close keeps position tracked
    runner.tracked_positions["kBONK"] = rec
    runner._exchange.reject_close = True
    assert asyncio.run(runner._execute_close("kBONK", "STOP_LOSS", 85.0, now)) is False
    assert "kBONK" in runner.tracked_positions

    # Trigger daily drawdown breaker (equity 85 <= -12% from 100)
    runner._exchange.reject_close = False
    paused = asyncio.run(runner.check_daily_drawdown_breaker(85.0, [{"coin": "kBONK"}], now=1_800_000_000.0))
    assert paused is True
    assert runner.cooldown_until > 1_800_000_000.0

    # After cooldown expires on SAME UTC day, daily_start_equity_usd must reset to 85.0 and resume!
    after_cd = runner.cooldown_until + 5.0
    resumed_paused = asyncio.run(runner.check_daily_drawdown_breaker(85.0, [], now=after_cd))
    assert resumed_paused is False
    assert runner.cooldown_until == 0.0
    assert runner.daily_start_equity_usd == 85.0


def test_paper_trader_roundtrip_entry_fee_and_targeted_l2book(tmp_path):
    cfg = TournamentConfig()
    db = TournamentDB(tmp_path / "rt_fee.db")
    champ_cfg = load_champion_config(db_path=tmp_path / "no.db", bot_id=67)
    feed = HyperliquidFeed(cfg.memecoins)
    now = 1_800_000_000.0
    feed.active_coins = ["kBONK", "DOGE"]
    feed.markets = {
        "kBONK": {
            "coin": "kBONK",
            "mark_px": 1.0,
            "day_volume_usd": 15_000_000.0,
            "funding_rate": 0.0,
            "max_leverage": 10,
            "sz_decimals": 0,
            "listing_age_days": 120,
            "is_new_token": False,
            "change_15m_pct": 1.2,
            "updated_at": now,
        },
        "DOGE": {
            "coin": "DOGE",
            "mark_px": 0.2,
            "day_volume_usd": 15_000_000.0,
            "funding_rate": 0.0,
            "max_leverage": 10,
            "sz_decimals": 0,
            "listing_age_days": 120,
            "is_new_token": False,
            "change_15m_pct": 0.1,
            "updated_at": now,
        },
    }
    feed.candles_1m = {
        "kBONK": _make_ema_cross_candles(1.0, count=90, bull_cross=True),
        "DOGE": [{"t": float(i * 60000), "o": 0.2, "h": 0.2, "l": 0.2, "c": 0.2, "v": 100.0} for i in range(90)],
    }
    feed.candles_5m = dict(feed.candles_1m)

    fetched_coins = []
    async def fake_fetch_l2(_session, coin, max_age_sec=2.0):
        fetched_coins.append(coin)
        book = _make_l2_book(feed.markets[coin]["mark_px"], spread_bps=4.0, level_usd=5000.0)
        feed.l2_books[coin] = book
        return book
    feed.fetch_l2_book = fake_fetch_l2  # type: ignore

    trader = PaperTrader(db, feed, champ_cfg, cfg)
    import aiohttp
    async def _run_tick():
        async with aiohttp.ClientSession() as session:
            await trader.step_async(session, now=now)
    asyncio.run(_run_tick())

    # Only kBONK had an active signal; DOGE had no signal so l2Book must NOT be fetched for DOGE
    assert fetched_coins == ["kBONK"]

    # Force a tiny gross gain that is STILL net-negative after entry+exit fees (~0.09% round-trip + slippage)
    pos = db.conn.execute("SELECT * FROM paper_positions WHERE variant = 'primary'").fetchone()
    assert pos is not None
    tiny_up = float(pos["entry_price"]) * 1.0002
    trader._close_position(pos, tiny_up, "CLOSE", "MANUAL_CLOSE", now + 10, liquidated=False, book=None)
    trader._recompute_account("primary", now + 10, record_history=True)
    snap = trader.get_snapshot()["variants"]["primary"]
    assert snap["losses"] == 1
    assert snap["wins"] == 0
    assert snap["per_coin_stats"][0]["net_pnl_usd"] < 0
    assert "fee_drag_pct" in snap
    assert "calmar_ratio" in snap
    db.close()
