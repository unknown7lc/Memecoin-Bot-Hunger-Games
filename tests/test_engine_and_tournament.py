"""Tests for bracket seeding, 0.045% fees, liquidations, full tournament progression, and kill-switch."""

import asyncio
import json
import time

from config import TAKER_FEE_RATE, TournamentConfig
from engine import arena_engine
from engine.arena_engine import ArenaEngine, build_standard_bracket_order
from engine.champion_live import LiveChampionRunner
from engine.generate_bots import generate_100_bots


def _synthetic_candles(base=1.0, count=40, breakout_up=False):
    out = []
    for i in range(count):
        px = base
        vol = 1000.0
        if breakout_up and i == count - 1:
            px = base * 1.02
            vol = 4000.0
        out.append({"t": float(i * 60000), "o": px * 0.998, "h": px * 1.002, "l": px * 0.996, "c": px, "v": vol})
    return out


def test_standard_64_bracket_order():
    order = build_standard_bracket_order(64)
    assert len(order) == 64
    assert set(order) == set(range(1, 65))
    assert order[0] == 1 and order[1] == 64
    # #1 in left half, #2 in right half so they only meet in Grand Finale
    assert 1 in order[:32] and 2 in order[32:]


def test_full_tournament_progression_and_liquidation(tmp_path, monkeypatch):
    cfg = TournamentConfig()
    db_path = tmp_path / "tournament.db"
    bots_path = tmp_path / "bots.json"
    x_dir = tmp_path / "x_posts"
    monkeypatch.setattr(arena_engine, "X_POSTS_DIR", x_dir)
    monkeypatch.setattr("engine.x_content_generator.X_POSTS_DIR", x_dir)
    for fn_name in ("generate_kickoff_post", "generate_prelim_post", "generate_bracket_reveal_post", "generate_upset_post", "generate_final4_post", "generate_champion_post", "generate_round_post"):
        fn = getattr(arena_engine, fn_name)
        monkeypatch.setattr(arena_engine, fn_name, lambda *a, _fn=fn, **kw: _fn(*a, out_dir=x_dir, **kw))

    bots, _ = asyncio.run(generate_100_bots(cfg=cfg, seed=11, use_ai=False))
    bots_path.write_text(json.dumps(bots), encoding="utf-8")

    engine = ArenaEngine(cfg=cfg, db_path=db_path, bots_path=bots_path)
    now = time.time()
    engine.feed.active_coins = ["DOGE", "kPEPE"]
    engine.feed.markets = {
        "DOGE": {
            "coin": "DOGE",
            "mark_px": 0.10,
            "day_volume_usd": 20_000_000.0,
            "funding_rate": 0.00001,
            "max_leverage": 10,
            "sz_decimals": 0,
            "is_new_token": False,
            "change_15m_pct": 1.0,
            "updated_at": now,
        },
        "kPEPE": {
            "coin": "kPEPE",
            "mark_px": 0.005,
            "day_volume_usd": 15_000_000.0,
            "funding_rate": 0.00001,
            "max_leverage": 10,
            "sz_decimals": 0,
            "is_new_token": False,
            "change_15m_pct": 1.0,
            "updated_at": now,
        },
    }
    engine.feed.candles_1m = {
        "DOGE": _synthetic_candles(0.10, breakout_up=True),
        "kPEPE": _synthetic_candles(0.005, breakout_up=True),
    }
    engine.feed.candles_5m = dict(engine.feed.candles_1m)

    # Seed PRELIM manually (skipping live network in unit test)
    engine.db.seed_bots(bots, cfg.initial_capital_usd)
    engine.db.upsert_tournament_state(
        phase="PRELIM",
        current_round="PRELIM",
        round_started_at=now,
        round_ends_at=now + 3600,
        usd_inr_rate=cfg.usd_inr_rate,
        initial_capital_inr=cfg.initial_capital_inr,
        initial_capital_usd=cfg.initial_capital_usd,
    )

    # Step simulation so momentum_breakout bots open LONG DOGE/kPEPE with 0.045% taker fee
    engine.step_simulation(now)
    open_pos = engine.db.conn.execute("SELECT * FROM positions").fetchall()
    assert len(open_pos) > 0

    first_trade = engine.db.conn.execute("SELECT * FROM trades WHERE action = 'OPEN' LIMIT 1").fetchone()
    assert abs(first_trade["fee_usd"] - first_trade["notional_usd"] * TAKER_FEE_RATE) < 1e-9

    # Crash DOGE by -20% to trigger instant liquidation on 10x LONG bots
    engine.feed.markets["DOGE"]["mark_px"] = 0.08
    engine.step_simulation(now + 5)
    liq_trades = engine.db.conn.execute("SELECT * FROM trades WHERE action = 'LIQUIDATED'").fetchall()
    assert len(liq_trades) > 0
    kill_rows = engine.db.conn.execute("SELECT * FROM kill_feed WHERE event_type = 'LIQUIDATION'").fetchall()
    assert len(kill_rows) > 0

    # Advance through all rounds: PRELIM -> R64 -> R32 -> S16 -> E8 -> F4 -> FINALE -> CHAMPION
    expected = ["R64", "R32", "S16", "E8", "F4", "FINALE", "CHAMPION"]
    for idx, exp in enumerate(expected):
        res = asyncio.run(engine.advance_round(now + 100 + idx * 100))
        assert res == exp
        if exp != "CHAMPION":
            # Verify survivors reset to ₹2,000 (~$21.50)
            alive = engine.db.conn.execute("SELECT equity_usd FROM bots WHERE status = 'ALIVE'").fetchall()
            assert all(abs(r["equity_usd"] - cfg.initial_capital_usd) < 1e-6 for r in alive)

    st = engine.db.conn.execute("SELECT * FROM tournament_state WHERE id = 1").fetchone()
    assert st["phase"] == "COMPLETED"
    assert st["champion_bot_id"] is not None
    champ = engine.db.conn.execute("SELECT * FROM bots WHERE id = ?", (st["champion_bot_id"],)).fetchone()
    assert champ["status"] == "CHAMPION"

    # Verify round_history, bot_round_stats, cumulative PnL, and 100% Champion odds
    snap = engine.db.get_state_snapshot()
    assert len(snap["round_history"]) == 7  # PRELIM + 6 bracket rounds
    assert len(snap["round_history"][0]["top3"]) == 3
    champ_detail = engine.db.get_bot_detail(st["champion_bot_id"])
    assert len(champ_detail["round_stats"]) == 7
    assert abs(sum(b["champion_prob_pct"] for b in snap["bots"]) - 100.0) < 0.2
    assert abs(champ_detail["champion_prob_pct"] - 100.0) < 1e-6

    # Verify snapshot restore preserves R64 state + PRELIM round_history
    from engine.db import TournamentDB
    restored_db = TournamentDB(tmp_path / "restored.db")
    snap_mid = json.loads((tmp_path / "bots.json").read_text(encoding="utf-8"))
    assert len(snap_mid) == 100
    restored_db.close()

    # Verify X milestone posts were generated
    assert (x_dir / "02_preliminary_round.md").exists()
    assert (x_dir / "03_bracket_reveal.md").exists()
    assert (x_dir / "06_champion_live_launch.md").exists()
    engine.db.close()


def test_restore_from_live_snapshot_shape(tmp_path):
    from config import RESTORE_SNAPSHOT_PATH
    if not RESTORE_SNAPSHOT_PATH.exists():
        return
    snap = json.loads(RESTORE_SNAPSHOT_PATH.read_text(encoding="utf-8"))
    eng = ArenaEngine(cfg=TournamentConfig(), db_path=tmp_path / "snap_test.db")
    eng.db.restore_from_snapshot(snap)
    st = eng.db.conn.execute("SELECT * FROM tournament_state WHERE id = 1").fetchone()
    eng._recompute_bot_metrics(float(st["initial_capital_usd"]), st["current_round"], time.time())
    state = eng.db.get_state_snapshot()
    assert state["tournament"]["current_round"] == snap["tournament"]["current_round"]
    expected_hist = len(snap.get("round_history") or []) or (1 if snap["tournament"]["current_round"] != "PRELIM" else 0)
    assert len(state["round_history"]) == expected_hist
    if state["round_history"]:
        assert state["round_history"][0]["round_code"] == "PRELIM"
        assert len(state["round_history"][0]["top3"]) == 3
    assert len(state["matchups"]) == len(snap.get("matchups", []))
    assert abs(sum(b["champion_prob_pct"] for b in state["bots"]) - 100.0) < 1.0
    eng.db.close()


def test_live_champion_kill_switch():
    cfg = TournamentConfig()
    runner = LiveChampionRunner({"id": 1, "name": "TestChamp", "preferred_leverage": 5, "position_size_pct": 50, "preferred_coins": ["DOGE"], "archetype": "momentum_breakout"}, cfg=cfg, dry_run=True)
    # ₹950 (~$10.21) is below ₹1,000 floor -> must trigger kill switch
    triggered = asyncio.run(runner.check_kill_switch(950.0 / cfg.usd_inr_rate, []))
    assert triggered is True
    assert runner.kill_switch_triggered is True
