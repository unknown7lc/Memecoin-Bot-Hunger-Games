"""Tests for Max engine, MTF indicators, exits, legacy DB migration, l2Book guard, live parity, redaction, and red/black UI."""

from __future__ import annotations

import asyncio
import json
import time

import aiohttp
from aiohttp.test_utils import TestClient, TestServer

from config import BLACKLISTED_COINS, DEFAULT_MEMECOINS, TAKER_FEE_RATE, TournamentConfig, WEB_GUI_DIR
from engine.arena_engine import ArenaEngine
from engine.champion_live import LiveChampionRunner, format_hl_trigger_price, load_champion_config
from engine.db import TournamentDB
from engine.hyperliquid_feed import HyperliquidFeed, evaluate_l2_execution
from engine.indicators import adx, aggregate_3m_candles, atr_pct, compute_mtf_regime, evaluate_max_setup
from engine.paper_trader import PaperTrader, build_max_bot_config, downsample_history


def _make_trend_candles(
    base: float = 1.0,
    count: int = 80,
    step_sec: int = 60,
    direction: int = 1,
    drift_per_bar: float = 0.0025,
    breakout_last: bool = False,
    vol_mult_last: float = 1.0,
):
    candles = []
    px = base
    for i in range(count):
        if i == count - 1 and breakout_last:
            px = px * (1.0 + direction * 0.014)
        else:
            px = px * (1.0 + direction * drift_per_bar)
        vol = 1000.0 * (vol_mult_last if i == count - 1 else 1.0)
        hi = px * 1.004
        lo = px * 0.996
        o = px * (0.997 if direction >= 0 else 1.003)
        candles.append(
            {
                "t": float(i * step_sec * 1000),
                "o": o,
                "h": hi,
                "l": lo,
                "c": px,
                "v": vol,
            }
        )
    return candles


def _make_max_bull_dataset(base: float = 1.0, direction: int = 1):
    # Steady higher-timeframe trend on 15m and 1h + consolidating 5m range then clean breakout (not overbought)
    c1h = _make_trend_candles(base, count=75, step_sec=3600, direction=direction, drift_per_bar=0.003)
    c15 = _make_trend_candles(base, count=75, step_sec=900, direction=direction, drift_per_bar=0.0025)
    c5 = []
    for i in range(44):
        px = base * (1.0 + (0.0015 if i % 2 == 0 else -0.0012))
        c5.append({"t": float(i * 300_000), "o": px * 0.999, "h": px * 1.002, "l": px * 0.998, "c": px, "v": 1000.0})
    last_px = base * (1.006 if direction > 0 else 0.994)
    c5.append({"t": float(44 * 300_000), "o": base, "h": last_px * 1.002, "l": last_px * 0.998, "c": last_px, "v": 2500.0})

    c1 = [{"t": float(i * 60_000), "o": base, "h": base * 1.002, "l": base * 0.998, "c": base, "v": 1000.0} for i in range(59)]
    c1.append({
        "t": float(59 * 60_000),
        "o": base,
        "h": last_px * 1.002 if direction > 0 else base * 1.002,
        "l": base * 0.998 if direction > 0 else last_px * 0.998,
        "c": last_px,
        "v": 3000.0,
    })
    return c1, c5, c15, c1h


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

    skewed_book = {
        "levels": [
            [{"px": "0.9995", "sz": "1000"}],
            [{"px": "1.0005", "sz": "10"}, {"px": "1.02", "sz": "1000"}],
        ]
    }
    res_slip = evaluate_l2_execution(skewed_book, "LONG", notional_usd=100.0, max_spread_bps=25.0, max_slippage_bps=35.0)
    assert res_slip["ok"] is False
    assert "SLIPPAGE_TOO_HIGH" in res_slip["reason"]


def test_pump_blacklist_and_max_mtf_indicators(monkeypatch):
    assert "PUMP" in BLACKLISTED_COINS
    assert "PUMP" not in DEFAULT_MEMECOINS
    monkeypatch.setenv("MEMECOIN_UNIVERSE", "DOGE,PUMP,kPEPE")
    cfg = TournamentConfig()
    assert "PUMP" not in cfg.memecoins

    feed = HyperliquidFeed(["DOGE", "PUMP", "kPEPE"])
    assert "PUMP" not in feed.requested_coins

    # MTF indicators & symmetric LONG/SHORT setup scoring
    c1, c5, c15, c1h = _make_max_bull_dataset(1.0, direction=1)
    adx_val, pdi, mdi = adx(c15, 14)
    assert adx_val > 20.0
    assert pdi > mdi
    assert atr_pct(c15, 14) > 0.0
    reg = compute_mtf_regime(c15, c1h)
    assert reg["ready"] is True
    assert reg["dir_15m"] == 1 and reg["dir_1h"] == 1

    # PUMP explicitly rejected even if passed directly
    pump_setup = evaluate_max_setup(
        c1, c5, c15, c1h,
        {"coin": "PUMP", "day_volume_usd": 20_000_000.0, "max_leverage": 10, "change_15m_pct": 1.0},
        build_max_bot_config(),
    )
    assert pump_setup is None

    long_setup = evaluate_max_setup(
        c1, c5, c15, c1h,
        {"coin": "DOGE", "day_volume_usd": 40_000_000.0, "max_leverage": 10, "change_15m_pct": 1.5},
        build_max_bot_config(),
    )
    assert long_setup is not None
    assert long_setup["side"] == "LONG"
    assert 2 <= long_setup["recommended_leverage"] <= 7

    # Symmetric SHORT in bearish 15m/1h regime
    s1, s5, s15, s1h = _make_max_bull_dataset(1.0, direction=-1)
    short_setup = evaluate_max_setup(
        s1, s5, s15, s1h,
        {"coin": "DOGE", "day_volume_usd": 40_000_000.0, "max_leverage": 10, "change_15m_pct": -1.5},
        build_max_bot_config(),
    )
    assert short_setup is not None
    assert short_setup["side"] == "SHORT"

    # Chop veto when 15m/1h are flat (ADX < 18)
    flat = [{"t": float(i * 900_000), "o": 1.0, "h": 1.001, "l": 0.999, "c": 1.0, "v": 1000.0} for i in range(75)]
    assert evaluate_max_setup(c1, c5, flat, flat, {"coin": "DOGE", "day_volume_usd": 40_000_000.0, "max_leverage": 10}, build_max_bot_config()) is None

    # AlphaOracle overextension chase veto when 5m RSI >= 75 and price >= upper BB
    overext_c5 = _make_trend_candles(1.0, count=45, step_sec=300, direction=1, drift_per_bar=0.003, breakout_last=True, vol_mult_last=2.6)
    assert evaluate_max_setup(c1, overext_c5, c15, c1h, {"coin": "DOGE", "day_volume_usd": 40_000_000.0, "max_leverage": 10}, build_max_bot_config()) is None


def test_max_paper_trader_migration_scoring_and_persistence(tmp_path):
    cfg = TournamentConfig()
    db_path = tmp_path / "paper_max.db"
    db = TournamentDB(db_path)
    now = 1_800_000_000.0

    # Seed legacy SavageBlade 'primary' and 'shadow' rows to verify clean auto-migration on boot
    with db.conn:
        for v in ("primary", "shadow"):
            db.conn.execute(
                """
                INSERT INTO paper_accounts (
                    variant, label, subtitle, bot_id, bot_name, initial_capital_usd, usd_inr_rate,
                    equity_usd, realized_pnl_usd, unrealized_pnl_usd, peak_equity_usd, max_drawdown_pct,
                    daily_start_equity_usd, daily_date, cooldown_until, status, created_at, updated_at
                ) VALUES (?, 'SavageBlade', 'Old', 67, 'SavageBlade', 21.5, 93.02, 12.0, -9.5, 0.0, 21.5, 44.0, 12.0, '2026-12-15', 0.0, 'ACTIVE', ?, ?)
                """,
                (v, now - 1000, now - 100),
            )

    feed = HyperliquidFeed(cfg.memecoins)
    c1_hi, c5_hi, c15_hi, c1h_hi = _make_max_bull_dataset(1.0, direction=1)
    feed.active_coins = ["USELESS", "DOGE", "MELANIA"]
    feed.markets = {
        "USELESS": {
            "coin": "USELESS", "mark_px": c5_hi[-1]["c"], "day_volume_usd": 900_000.0,
            "funding_rate": 0.0, "max_leverage": 3, "sz_decimals": 0, "listing_age_days": 60,
            "is_new_token": False, "change_15m_pct": 1.2, "updated_at": now,
        },
        "DOGE": {
            "coin": "DOGE", "mark_px": c5_hi[-1]["c"], "day_volume_usd": 35_000_000.0,
            "funding_rate": 0.0, "max_leverage": 10, "sz_decimals": 0, "listing_age_days": 365,
            "is_new_token": False, "change_15m_pct": 1.2, "updated_at": now,
        },
        "MELANIA": {
            "coin": "MELANIA", "mark_px": c5_hi[-1]["c"], "day_volume_usd": 300_000.0,  # below $750K gate
            "funding_rate": 0.0, "max_leverage": 3, "sz_decimals": 1, "listing_age_days": 60,
            "is_new_token": False, "change_15m_pct": 1.2, "updated_at": now,
        },
    }
    for coin in ("USELESS", "DOGE", "MELANIA"):
        feed.candles_1m[coin] = list(c1_hi)
        feed.candles_5m[coin] = list(c5_hi)
        feed.candles_15m[coin] = list(c15_hi)
        feed.candles_1h[coin] = list(c1h_hi)

    books = {c: _make_l2_book(c5_hi[-1]["c"], spread_bps=5.0, level_usd=5000.0) for c in feed.active_coins}

    trader = PaperTrader(db, feed, build_max_bot_config(), cfg)
    trader.step_sync(now=now, books_by_coin=books)
    snap = trader.get_snapshot()

    # Legacy primary/shadow rows archived and removed; only 'max' active starting from ₹2,000
    assert list(snap["variants"].keys()) == ["max"]
    assert db.conn.execute("SELECT COUNT(*) FROM paper_legacy_archive").fetchone()[0] == 2
    assert db.conn.execute("SELECT COUNT(*) FROM paper_accounts WHERE variant IN ('primary', 'shadow')").fetchone()[0] == 0

    # Highest confluence x liquidity score picks DOGE ($35M) over USELESS ($900K)
    max_v = snap["variants"]["max"]
    assert len(max_v["open_positions"]) == 1
    assert max_v["open_positions"][0]["coin"] == "DOGE"
    assert max_v["total_fees_usd"] > 0

    # Subsequent restart must preserve 'max' ledger (NOT wipe it!)
    db.close()
    db2 = TournamentDB(db_path)
    trader2 = PaperTrader(db2, feed, build_max_bot_config(), cfg)
    snap2 = trader2.get_snapshot()
    assert len(snap2["variants"]["max"]["open_positions"]) == 1
    assert snap2["variants"]["max"]["open_positions"][0]["coin"] == "DOGE"

    # Simulate sub-second WebSocket TAKE_PROFIT exit
    tp_px = float(db2.conn.execute("SELECT take_profit_price FROM paper_positions WHERE variant = 'max'").fetchone()[0]) * 1.005
    feed.markets["DOGE"]["mark_px"] = tp_px
    asyncio.run(trader2.on_mids_tick({"DOGE": tp_px}, now + 10))
    snap3 = trader2.get_snapshot()
    assert len(snap3["variants"]["max"]["open_positions"]) == 0
    assert snap3["variants"]["max"]["wins"] == 1
    assert snap3["variants"]["max"]["exit_reason_counts"].get("TAKE_PROFIT") == 1
    assert snap3["variants"]["max"]["total_return_pct"] > 0
    db2.close()


def test_max_breakeven_delayed_trail_timestop_and_history_windows(tmp_path):
    cfg = TournamentConfig()
    db = TournamentDB(tmp_path / "exits.db")
    feed = HyperliquidFeed(cfg.memecoins)
    now = 1_800_000_000.0
    c1, c5, c15, c1h = _make_max_bull_dataset(1.0, direction=1)
    feed.active_coins = ["kBONK"]
    feed.markets = {
        "kBONK": {
            "coin": "kBONK", "mark_px": c5[-1]["c"], "day_volume_usd": 15_000_000.0,
            "funding_rate": 0.0, "max_leverage": 10, "sz_decimals": 0, "listing_age_days": 120,
            "is_new_token": False, "change_15m_pct": 1.2, "updated_at": now,
        }
    }
    feed.candles_1m["kBONK"] = c1
    feed.candles_5m["kBONK"] = c5
    feed.candles_15m["kBONK"] = c15
    feed.candles_1h["kBONK"] = c1h
    books = {"kBONK": _make_l2_book(c5[-1]["c"], spread_bps=4.0, level_usd=5000.0)}

    trader = PaperTrader(db, feed, build_max_bot_config(), cfg)
    trader.step_sync(now=now, books_by_coin=books)
    pos = db.conn.execute("SELECT * FROM paper_positions WHERE variant = 'max'").fetchone()
    assert pos is not None
    entry = float(pos["entry_price"])

    # 1. Small +0.5% wiggle must NOT arm trailing stop (unlike old SavageBlade's +0.4% bug)
    feed.markets["kBONK"]["mark_px"] = entry * 1.005
    trader.check_exits(now + 2, books_by_coin=books)
    feed.markets["kBONK"]["mark_px"] = entry * 0.992
    trader.check_exits(now + 4, books_by_coin=books)
    assert len(trader.get_snapshot()["variants"]["max"]["open_positions"]) == 1

    # 2. Move +1.9% -> arms BREAKEVEN_STOP (entry + 0.55%), then pull back through +0.55% lock -> exits via BREAKEVEN_STOP
    feed.markets["kBONK"]["mark_px"] = entry * 1.019
    trader.check_exits(now + 6, books_by_coin=books)
    feed.markets["kBONK"]["mark_px"] = entry * 1.0052
    trader.check_exits(now + 8, books_by_coin=books)
    snap = trader.get_snapshot()["variants"]["max"]
    assert len(snap["open_positions"]) == 0
    assert snap["exit_reason_counts"].get("BREAKEVEN_STOP") == 1
    assert snap["wins"] == 1  # Net positive after fees thanks to +0.55% breakeven lock!

    # 3. Verify wide spread blocks entry & delayed TRAILING_STOP works after +3.5% move
    wide = {"kBONK": _make_l2_book(c5[-1]["c"], spread_bps=80.0, level_usd=5000.0)}
    trader.step_sync(now=now + 100, books_by_coin=wide)
    assert len(trader.get_snapshot()["variants"]["max"]["open_positions"]) == 0
    assert trader.get_snapshot()["variants"]["max"]["guard_blocks"] >= 1

    feed.markets["kBONK"]["mark_px"] = c5[-1]["c"]
    trader.step_sync(now=now + 170, books_by_coin=books)
    pos2 = db.conn.execute("SELECT * FROM paper_positions WHERE variant = 'max'").fetchone()
    assert pos2 is not None
    entry2 = float(pos2["entry_price"])
    feed.markets["kBONK"]["mark_px"] = entry2 * 1.036  # arms both BE and delayed trailing stop
    trader.check_exits(now + 172, books_by_coin=books)
    feed.markets["kBONK"]["mark_px"] = entry2 * 1.015  # pullback triggers TRAILING_STOP (still profitable!)
    trader.check_exits(now + 174, books_by_coin=books)
    snap2 = trader.get_snapshot()["variants"]["max"]
    assert snap2["exit_reason_counts"].get("TRAILING_STOP") == 1
    assert snap2["wins"] == 2

    # 4. Verify TIME_STOP triggers after 240m of chop & sets per-coin cooldown
    feed.markets["kBONK"]["mark_px"] = c5[-1]["c"]
    trader.step_sync(now=now + 300, books_by_coin=books)
    pos3 = db.conn.execute("SELECT * FROM paper_positions WHERE variant = 'max'").fetchone()
    assert pos3 is not None
    feed.markets["kBONK"]["mark_px"] = float(pos3["entry_price"]) * 1.001
    trader.check_exits(now + 300 + 245 * 60, books_by_coin=books)
    snap3 = trader.get_snapshot()["variants"]["max"]
    assert snap3["exit_reason_counts"].get("TIME_STOP") == 1
    # Immediately after TIME_STOP, kBONK is on 45m cooldown so no immediate re-entry
    trader.step_sync(now=now + 300 + 245 * 60 + 120, books_by_coin=books)
    assert len(trader.get_snapshot()["variants"]["max"]["open_positions"]) == 0

    # 5. Multi-day equity history spans >4h without LIMIT 240 truncation
    with db.conn:
        for i in range(360):
            ts = now + i * 1800.0  # 30-min intervals over 7.5 days
            db.conn.execute(
                "INSERT INTO paper_equity_history (variant, equity_usd, unrealized_pnl_usd, drawdown_pct, timestamp) VALUES ('max', ?, 0.0, 0.0, ?)",
                (21.5 + (i % 10) * 0.05, ts),
            )
    snap4 = trader.get_snapshot()["variants"]["max"]
    assert len(snap4["equity_history"]) <= 240
    span_hours = (snap4["equity_history"][-1]["timestamp"] - snap4["equity_history"][0]["timestamp"]) / 3600.0
    assert span_hours > 24.0  # Proves 4h cap is gone!
    assert "4h" in snap4["equity_history_windows"] and "7d" in snap4["equity_history_windows"]

    # 6. Daily drawdown breaker pauses account (same UTC day)
    with db.conn:
        db.conn.execute(
            "UPDATE paper_accounts SET realized_pnl_usd = -5.0, equity_usd = 16.48 WHERE variant = 'max'"
        )
    trader.step_sync(now=now + 20_000, books_by_coin=books)
    assert trader.get_snapshot()["variants"]["max"]["status"] == "PAUSED_DRAWDOWN"
    assert len(downsample_history([{"equity_usd": i, "timestamp": i} for i in range(500)], 100)) <= 101
    db.close()


def test_live_runner_testnet_reconciliation_and_subsecond_exits(tmp_path, monkeypatch):
    monkeypatch.setenv("HL_USE_TESTNET", "true")
    cfg = TournamentConfig()
    max_cfg = load_champion_config()
    assert max_cfg["name"] == "Max"
    runner = LiveChampionRunner(max_cfg, cfg=cfg, dry_run=False, state_path=tmp_path / "live_state.json")
    assert runner.use_testnet is True
    assert "hyperliquid-testnet.xyz" in runner.feed.info_url
    assert "hyperliquid-testnet.xyz" in runner.feed.ws_url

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
    assert len(runner._exchange.orders) == 2

    # Sub-second WebSocket allMids rally (+3.5% arms delayed trail) then pullback triggers TRAILING_STOP close
    runner.feed.markets["kBONK"]["mark_px"] = 0.1035
    asyncio.run(runner.on_mids_tick({"kBONK": 0.1035}, 1_800_000_002.0))
    assert "kBONK" in runner.tracked_positions

    runner.feed.markets["kBONK"]["mark_px"] = 0.1010
    asyncio.run(runner.on_mids_tick({"kBONK": 0.1010}, 1_800_000_004.0))
    assert "kBONK" not in runner.tracked_positions
    assert runner._exchange.closed == ["kBONK"]
    assert runner._exchange.cancelled == [("kBONK", 999)]


def test_public_api_redacts_secrets_preserves_paper_and_no_tournament_heartbeat(tmp_path):
    cfg = TournamentConfig()
    engine = ArenaEngine(cfg=cfg, db_path=tmp_path / "arena.db")
    asyncio.run(engine.initialize(reset_db=False))

    import inspect
    loop_src = inspect.getsource(ArenaEngine.run_loop)
    assert "notify_heartbeat" not in loop_src

    assert engine.paper_trader is not None
    with engine.db.conn:
        engine.db.conn.execute("UPDATE paper_accounts SET wins = 7 WHERE variant = 'max'")
    from config import RESTORE_SNAPSHOT_PATH
    if RESTORE_SNAPSHOT_PATH.exists():
        snap = json.loads(RESTORE_SNAPSHOT_PATH.read_text(encoding="utf-8"))
        engine.db.restore_from_snapshot(snap)
        wins_row = engine.db.conn.execute("SELECT wins FROM paper_accounts WHERE variant = 'max'").fetchone()
        assert wins_row["wins"] == 7

    async def _check_http():
        app = engine.build_web_app()
        async with TestClient(TestServer(app)) as client:
            r_state = await client.get("/api/state")
            assert r_state.status == 200
            body = await r_state.text()
            for secret in (
                "max_ensemble",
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
                "breakeven_trigger_pct",
                "trail_activate_pct",
                "preferred_coins",
                "MAX_BRK5M",
            ):
                assert secret not in body, f"Secret leaked in /api/state: {secret}"

            data = json.loads(body)
            assert "paper" in data
            assert list(data["paper"]["variants"].keys()) == ["max"]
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
            assert "max" in paper_data["variants"]

    asyncio.run(_check_http())
    engine.db.close()


def test_frontend_ui_red_black_max_and_no_secret_leaks():
    html_text = (WEB_GUI_DIR / "index.html").read_text(encoding="utf-8")
    js_text = (WEB_GUI_DIR / "app.js").read_text(encoding="utf-8")
    css_text = (WEB_GUI_DIR / "styles.css").read_text(encoding="utf-8")

    # Separate Max Live Paper vs Season 1 Archive modes
    assert 'data-mode="paper"' in html_text
    assert 'data-mode="archive"' in html_text
    assert "Max Live Paper" in html_text
    assert "Season 1 Archive" in html_text
    assert 'data-window="7d"' in html_text
    assert 'data-window="all"' in html_text

    # Red & black obsidian theme tokens + distinct gain/loss readability tokens
    assert "#050507" in css_text
    assert "#e11d48" in css_text.lower()
    assert "#22c55e" in css_text.lower()
    assert "#fb923c" in css_text.lower()

    # No Strategy Configuration JSON box or raw secret leaks in frontend
    assert "modal-json" not in html_text
    assert "modal-json" not in js_text
    for secret in (
        "max_ensemble",
        "ema_crossover_trend",
        "ema_fast",
        "ema_slow",
        "trend_confirm_pct",
        "FARTCOINFrenzy",
        "PepeReaper",
        "KraitFade",
        "MeanRevertBlade",
        "AlphaOracle",
        "4.36",
        "8.28",
        "2.62",
        "65.13",
    ):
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

    rec = runner._build_position_record("kBONK", "LONG", 1.0, 20.0, 10.0, 6, False, now)
    assert runner._place_tpsl_triggers(rec) is True
    for _, _, _, limit_px, otype, reduce_only in runner._exchange.orders:
        assert reduce_only is True
        trig_px = otype["trigger"]["triggerPx"]
        assert limit_px < trig_px

    runner.tracked_positions["kBONK"] = rec
    runner._exchange.reject_close = True
    assert asyncio.run(runner._execute_close("kBONK", "STOP_LOSS", 85.0, now)) is False
    assert "kBONK" in runner.tracked_positions

    runner._exchange.reject_close = False
    paused = asyncio.run(runner.check_daily_drawdown_breaker(85.0, [{"coin": "kBONK"}], now=1_800_000_000.0))
    assert paused is True
    assert runner.cooldown_until > 1_800_000_000.0

    after_cd = runner.cooldown_until + 5.0
    resumed_paused = asyncio.run(runner.check_daily_drawdown_breaker(85.0, [], now=after_cd))
    assert resumed_paused is False
    assert runner.cooldown_until == 0.0
    assert runner.daily_start_equity_usd == 85.0


def test_paper_trader_roundtrip_entry_fee_and_targeted_l2book(tmp_path):
    cfg = TournamentConfig()
    db = TournamentDB(tmp_path / "rt_fee.db")
    feed = HyperliquidFeed(cfg.memecoins)
    now = 1_800_000_000.0
    c1, c5, c15, c1h = _make_max_bull_dataset(1.0, direction=1)
    flat = [{"t": float(i * 60000), "o": 0.2, "h": 0.2, "l": 0.2, "c": 0.2, "v": 100.0} for i in range(90)]

    feed.active_coins = ["kBONK", "DOGE"]
    feed.markets = {
        "kBONK": {
            "coin": "kBONK", "mark_px": c5[-1]["c"], "day_volume_usd": 15_000_000.0,
            "funding_rate": 0.0, "max_leverage": 10, "sz_decimals": 0, "listing_age_days": 120,
            "is_new_token": False, "change_15m_pct": 1.2, "updated_at": now,
        },
        "DOGE": {
            "coin": "DOGE", "mark_px": 0.2, "day_volume_usd": 15_000_000.0,
            "funding_rate": 0.0, "max_leverage": 10, "sz_decimals": 0, "listing_age_days": 120,
            "is_new_token": False, "change_15m_pct": 0.1, "updated_at": now,
        },
    }
    feed.candles_1m = {"kBONK": c1, "DOGE": flat}
    feed.candles_5m = {"kBONK": c5, "DOGE": flat}
    feed.candles_15m = {"kBONK": c15, "DOGE": flat}
    feed.candles_1h = {"kBONK": c1h, "DOGE": flat}

    fetched_coins = []

    async def fake_fetch_l2(_session, coin, max_age_sec=2.0):
        fetched_coins.append(coin)
        book = _make_l2_book(feed.markets[coin]["mark_px"], spread_bps=4.0, level_usd=5000.0)
        feed.l2_books[coin] = book
        return book

    feed.fetch_l2_book = fake_fetch_l2  # type: ignore

    trader = PaperTrader(db, feed, build_max_bot_config(), cfg)

    async def _run_tick():
        async with aiohttp.ClientSession() as session:
            await trader.step_async(session, now=now)

    asyncio.run(_run_tick())

    # Only kBONK had an active signal; DOGE had no signal so l2Book must NOT be fetched for DOGE
    assert fetched_coins == ["kBONK"]

    pos = db.conn.execute("SELECT * FROM paper_positions WHERE variant = 'max'").fetchone()
    assert pos is not None
    tiny_up = float(pos["entry_price"]) * 1.0002
    trader._close_position(pos, tiny_up, "CLOSE", "MANUAL_CLOSE", now + 10, liquidated=False, book=None)
    trader._recompute_account("max", now + 10, record_history=True)
    snap = trader.get_snapshot()["variants"]["max"]
    assert snap["losses"] == 1
    assert snap["wins"] == 0
    assert snap["per_coin_stats"][0]["net_pnl_usd"] < 0
    assert "fee_drag_pct" in snap
    assert "calmar_ratio" in snap
    db.close()


def test_short_exits_and_3m_tail_alignment(tmp_path):
    # 181 1m bars must include the latest live bar in the final 3m candle
    c1_181 = _make_trend_candles(1.0, count=181, step_sec=60, direction=1, drift_per_bar=0.001)
    c3 = aggregate_3m_candles(c1_181)
    assert len(c3) == 60
    assert c3[-1]["c"] == c1_181[-1]["c"]

    # Zero-variance candles must not raise division errors
    zero_c = [{"t": float(i * 60_000), "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0, "v": 0.0} for i in range(80)]
    assert evaluate_max_setup(zero_c, zero_c, zero_c, zero_c, {"coin": "DOGE", "day_volume_usd": 10_000_000.0, "max_leverage": 1}, build_max_bot_config()) is None

    # Symmetric SHORT breakeven & delayed trailing stops across PaperTrader and LiveChampionRunner
    cfg = TournamentConfig()
    db = TournamentDB(tmp_path / "short_exits.db")
    feed = HyperliquidFeed(cfg.memecoins)
    now = 1_800_000_000.0
    s1, s5, s15, s1h = _make_max_bull_dataset(1.0, direction=-1)
    feed.active_coins = ["kBONK"]
    feed.markets = {
        "kBONK": {
            "coin": "kBONK", "mark_px": s5[-1]["c"], "day_volume_usd": 15_000_000.0,
            "funding_rate": 0.0, "max_leverage": 10, "sz_decimals": 0, "listing_age_days": 120,
            "is_new_token": False, "change_15m_pct": -1.2, "updated_at": now,
        }
    }
    feed.candles_1m["kBONK"] = s1
    feed.candles_5m["kBONK"] = s5
    feed.candles_15m["kBONK"] = s15
    feed.candles_1h["kBONK"] = s1h
    books = {"kBONK": _make_l2_book(s5[-1]["c"], spread_bps=4.0, level_usd=5000.0)}

    trader = PaperTrader(db, feed, build_max_bot_config(), cfg)
    trader.step_sync(now=now, books_by_coin=books)
    pos = db.conn.execute("SELECT * FROM paper_positions WHERE variant = 'max'").fetchone()
    assert pos is not None and pos["side"] == "SHORT"
    entry = float(pos["entry_price"])

    feed.markets["kBONK"]["mark_px"] = entry * 0.981
    trader.check_exits(now + 2, books_by_coin=books)
    feed.markets["kBONK"]["mark_px"] = entry * 0.9948
    trader.check_exits(now + 4, books_by_coin=books)
    snap = trader.get_snapshot()["variants"]["max"]
    assert snap["exit_reason_counts"].get("BREAKEVEN_STOP") == 1
    assert snap["wins"] == 1

    feed.markets["kBONK"]["mark_px"] = s5[-1]["c"]
    trader.step_sync(now=now + 100, books_by_coin=books)
    pos2 = db.conn.execute("SELECT * FROM paper_positions WHERE variant = 'max'").fetchone()
    assert pos2 is not None and pos2["side"] == "SHORT"
    entry2 = float(pos2["entry_price"])
    feed.markets["kBONK"]["mark_px"] = entry2 * 0.964
    trader.check_exits(now + 102, books_by_coin=books)
    feed.markets["kBONK"]["mark_px"] = entry2 * 0.985
    trader.check_exits(now + 104, books_by_coin=books)
    snap2 = trader.get_snapshot()["variants"]["max"]
    assert snap2["exit_reason_counts"].get("TRAILING_STOP") == 1
    assert snap2["wins"] == 2

    runner = LiveChampionRunner(build_max_bot_config(), cfg=cfg, dry_run=True, state_path=tmp_path / "live_short.json")
    runner.feed.markets["kBONK"] = {"coin": "kBONK", "mark_px": 1.0, "sz_decimals": 0, "is_new_token": False}
    runner.tracked_positions["kBONK"] = runner._build_position_record("kBONK", "SHORT", 1.0, 20.0, 5.0, 4, False, now)
    runner.feed.markets["kBONK"]["mark_px"] = 0.964
    asyncio.run(runner.on_mids_tick({"kBONK": 0.964}, now + 2))
    runner.feed.markets["kBONK"]["mark_px"] = 0.985
    asyncio.run(runner.on_mids_tick({"kBONK": 0.985}, now + 4))
    assert "kBONK" not in runner.tracked_positions
    db.close()
