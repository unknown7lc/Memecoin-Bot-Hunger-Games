# Hyperliquid 100-Bot Hunger Games Arena

Autonomous 100-bot meme-coin perpetuals tournament and live Hyperliquid champion trader built for **$0/month** (no credit card), **<150 MB RAM** (8 GB CPU-only laptop), and **₹2,000 (~$21.50 USDC) capital parity**.

## Project Structure

- `config.py` — Tournament settings, Hyperliquid rules (`0.045%` taker fee, `$10.50` min notional guard), FX rate, and anti-pump-and-dump thresholds.
- `engine/generate_bots.py` — Generates 100 uniquely named bots across 5 archetypes (`Cloudflare Workers AI` / `Groq` free tier + deterministic validator/fallback).
- `engine/hyperliquid_feed.py` — Live Hyperliquid REST `/info` (mainnet + testnet), `l2Book` spread/depth slippage guard, WebSocket `allMids` sub-second callbacks, and token risk classifier.
- `engine/indicators.py` — Pure-Python 1m/3m/5m indicators and mandatory parabolic pump-and-dump blocks.
- `engine/paper_trader.py` — Persistent SQLite paper-trading ledger for SavageBlade (`primary` live-parity vs `shadow` expanded-universe comparison) with `0.045%` taker fees, simulated/book slippage, SL/TP/trailing stops, and daily drawdown circuit breaker.
- `engine/public_sanitizer.py` — Redacts proprietary strategy configs, indicator parameters, and SL/TP formulas from public API/WebSocket responses.
- `engine/arena_engine.py` — Tournament archive state machine, Paper Trading runner, and `aiohttp` REST + WebSocket server.
- `engine/telegram_notifier.py` — Phone notifications (live trades, daily drawdown alerts, ₹1,000 kill-switch).
- `engine/champion_live.py` — Live Hyperliquid runner using a trade-only **Agent Wallet**, startup `user_state` position reconciliation, `allMids` sub-second exit monitoring, exchange-side SL/TP triggers, `l2Book` spread/depth guard, daily drawdown cooldown, and hard-coded **₹1,000 kill-switch**.
- `web_gui/` — Public dashboard separating **Paper Trading** (flagship vs shadow comparison, equity curve, quant stats, ledger) from **Tournament Archive** (preserved Season 1 64-bot bracket, 1–100 standings, and 7-round podiums).
- `deploy/azure_setup.sh` — 24/7 Microsoft Azure VM + persistent `DATA_DIR` + `cloudflared` HTTPS/WSS tunnel setup.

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
