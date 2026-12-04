# Hyperliquid 100-Bot Hunger Games Arena

Autonomous 100-bot meme-coin perpetuals tournament and live Hyperliquid champion trader built for **$0/month** (no credit card), **<150 MB RAM** (8 GB CPU-only laptop), and **₹2,000 (~$21.50 USDC) capital parity**.

## Project Structure

- `config.py` — Tournament settings, Hyperliquid rules (`0.045%` taker fee, `$10.50` min notional guard), FX rate, and anti-pump-and-dump thresholds.
- `engine/generate_bots.py` — Generates 100 uniquely named bots across 5 archetypes (`Cloudflare Workers AI` / `Groq` free tier + deterministic validator/fallback).
- `engine/hyperliquid_feed.py` — Live Hyperliquid REST `/info` + WebSocket `allMids` feed and `HIGH_RISK_NEW_TOKEN` classifier (`<21d` listing age or `<$3M` 24h volume).
- `engine/indicators.py` — Pure-Python 1m/3m/5m indicators and mandatory parabolic pump-and-dump blocks.
- `engine/arena_engine.py` — Paper engine, SQLite `tournament.db` state, 100→64 Preliminary + 64-bot Single-Elimination bracket, and `aiohttp` REST + WebSocket server.
- `engine/telegram_notifier.py` — Phone notifications (prelim results, round upsets, live trades, 6h heartbeat, ₹1,000 kill-switch).
- `engine/x_content_generator.py` — Auto-drafts X (Twitter) posts + screenshot guides into `x_posts/`.
- `engine/champion_live.py` — Live Hyperliquid runner using a trade-only **Agent Wallet** and hard-coded **₹1,000 kill-switch**.
- `web_gui/` — Dark-mode Hunger Games Arena dashboard (64-bot bracket, 1–100 leaderboard, Bot Inspector modal, Kill Feed).
- `deploy/azure_setup.sh` — 24/7 Azure for Students VM + `cloudflared` HTTPS/WSS tunnel setup.

## Quick Start (Windows `cmd`, single-line commands)

```bat
.venv\Scripts\python -m pytest -v
.venv\Scripts\python engine\generate_bots.py --no-ai
.venv\Scripts\python -m engine.arena_engine --reset
```

Open `http://localhost:8080` in your browser. For a fast bracket dry-run (2-minute Preliminary, 1-minute bracket rounds):

```bat
.venv\Scripts\python -m engine.arena_engine --reset --prelim-min 2 --round-min 1
```

## Phase 6: Live Champion & LTC → Hyperliquid Funding Guide

1. **Convert LTC to Arbitrum USDC + Arbitrum ETH (gas):** Send your LTC to a non-custodial swap or exchange supporting Arbitrum withdrawals, withdraw **USDC on Arbitrum One** (at least `6–10 USDC`; Hyperliquid requires a `5 USDC` minimum deposit and a one-time `1 USDC` activation fee) plus `~$0.50–$1.00` of **ETH on Arbitrum One** for gas.
2. **Deposit to Hyperliquid:** Connect your Arbitrum wallet at `https://app.hyperliquid.xyz`, click **Deposit**, and bridge your Arbitrum USDC into Hyperliquid Perps.
3. **Create a Trade-Only Agent Wallet:** On Hyperliquid go to **More → API**, generate an **Agent Wallet** (which has **no withdrawal rights**), authorize it, and put `HL_ACCOUNT_ADDRESS` (your main Arbitrum address) and `HL_AGENT_PRIVATE_KEY` (the Agent Wallet key) into `.env`.
4. **Test & Launch Live Champion:**
   - Dry-run first: `.venv\Scripts\python -m engine.champion_live --dry-run`
   - Live run (with hard ₹1,000 kill-switch): `.venv\Scripts\python -m engine.champion_live`
