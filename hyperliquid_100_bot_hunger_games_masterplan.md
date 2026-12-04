# MASTERPLAN: 100-Bot Hunger Games Trading Tournament & Autonomous Live Hyperliquid Bot

> **SYSTEM DIRECTIVE FOR ANTIGRAVITY IDE:**  
> You are the lead autonomous software architect and builder for this project. Your goal is to set up, code, test, and deploy this entire system end-to-end with **$0 monetary cost**, **NO credit card**, and optimized for a host machine with **8 GB RAM and NO GPU**.  
> Before writing code, **first walk the user through connecting the MCP servers listed in Section 1** so you can autonomously manage GitHub, cloud hosting, local files, SQLite, and browser verification.

---

## 0. Project Overview & Core Constraints

* **Total Setup & Operating Budget:** **$0 / month** (strictly free tiers + **no-credit-card student benefits**).
* **Local Hardware:** Laptop with **8 GB RAM, CPU-only (no GPU)**. **DO NOT** install local LLMs (Ollama, llama.cpp, etc.). All AI inference must be offloaded to free cloud APIs.
* **Capital Parity (Paper = Live):** Every bot starts every round with **₹2,000 (~$21.50 USDC)**—matching the exact real capital the winning champion will trade. Display balances in both **₹ (INR)** and **USDC** across the Web GUI and Telegram alerts.
* **Trading Venue:** **Hyperliquid** (Decentralized Perpetuals Exchange) via official free API & `hyperliquid-python-sdk` using an isolated **Agent/API Wallet** (trade-only permissions, no withdrawal rights).
* **Trading Direction, Assets & Leverage:**
  * Primary focus is **meme coin perpetuals** on Hyperliquid (e.g., `DOGE`, `kPEPE`, `kBONK`, `kSHIB`, `WIF`, `FARTCOIN`, `TRUMP`, `PUMP`).
  * Every bot must support both **LONG** and **SHORT** positions and is allowed to use **up to the maximum leverage Hyperliquid permits** on each asset.
  * **Anti-Pump-and-Dump Rule:** All bots must be explicitly programmed and prompted to be **cautious of newly launched tokens** (high risk of pump-and-dump schemes and instant rug/wick liquidations). See Section 3 for mandatory safety filters.
* **Live Funding (LTC Conversion Handoff):** The user currently holds **LTC (Litecoin)** for the live ₹2,000 deployment. **When Phase 6 (Live Deployment) is reached**, Antigravity IDE must guide the user **step-by-step** through converting their LTC into **USDC on Arbitrum** (plus a tiny amount of Arbitrum ETH for gas) and bridging it to Hyperliquid (noting the 5 USDC minimum deposit and one-time 1 USDC activation fee).
* **Autonomy & Mobile Updates:** Fully autonomous 24/7 operation with zero manual intervention required. All round results, bracket upsets, live trades, and risk alerts must be pushed automatically to the user's phone via **Telegram Bot API**.

---

## 1. MCP Server Setup (Execute First in Antigravity IDE)

**Instruction to Antigravity IDE:** Before scaffolding the project, prompt the user to connect the following free MCP (Model Context Protocol) servers so you can automate repository creation, database inspection, cloud deployment, and UI testing/screenshots:

1. **Filesystem MCP** — Read/write project files, strategy JSONs, and SQLite databases directly.
2. **GitHub MCP** — Autonomously create repositories (leveraging the user's **GitHub Student Pro** account), push commits, and configure GitHub Actions / GitHub Pages.
3. **Cloudflare MCP** — Set up Cloudflare Pages (to host the Web GUI for free) and configure Workers AI access (no credit card required).
4. **SQLite MCP** — Create, query, and inspect the tournament database (`tournament.db`) for debugging bot PnL, seedings, and bracket states.
5. **Playwright / Puppeteer MCP** — Launch the Web GUI locally, verify the 64-bot bracket renders cleanly without layout bugs, and **automatically capture clean screenshots** for the user's X (Twitter) documentation posts.
6. **Fetch MCP** — Pull live Hyperliquid API metadata (`/info` endpoint for exact max leverage, listing age, volume, and tick sizes) during development.

---

## 2. Free Student + Zero-Card Tech Stack (<150 MB Local RAM)

> **CRITICAL NO-CREDIT-CARD RULE:** The user is a student with a **GitHub Student Pro** account and **NO credit card**. **DO NOT** suggest or require services that demand a credit card for verification (such as Oracle Cloud, DigitalOcean, AWS, or GCP). Use only the **card-free** stack below:

| Component | Technology / Service | Free / Student Limit (No Card) | Purpose |
| :--- | :--- | :--- | :--- |
| **24/7 Cloud VM (Best Option)** | **Microsoft Azure for Students** | **$100 free credit / 12 months** (verified via student email, **no credit card required**) | Runs a lightweight Linux VM (e.g., `B1s` / `B1ms`) 24/7 for the live tournament engine, WebSocket feed, and champion bot—zero strain on the 8 GB laptop. |
| **Repo, CI/CD & Cloud Dev** | **GitHub Student Pro** | **3,000 private Actions min/mo**, **Unlimited public Actions min**, **GitHub Codespaces (180 core-hrs/mo)**, **Private GitHub Pages** | Hosts code, runs backup/scheduled cron jobs, hosts the Web GUI privately or publicly, and allows cloud debugging via Codespaces. |
| **AI Strategy Generator** | **Cloudflare Workers AI** + **Groq Free Tier** | CF: 10,000 Neurons/day; Groq: 30 RPM / 1,000 RPD | Generates 100 unique bot names & strategy JSONs once before seeding; optionally advises top 8 finalists. |
| **Core Engine** | **Python 3.11+ (`asyncio`, `aiohttp`)** | Lightweight (<150 MB RAM) | Runs all 100 bots simultaneously against live Hyperliquid price feeds. |
| **Market Data & Live Execution** | **Hyperliquid Public API + `hyperliquid-python-sdk`** | Free (1,200 weight/min REST + WebSocket) | Real-time meme coin prices; paper-trading price feed & live champion execution. |
| **Database** | **SQLite** (`tournament.db`) | Free, zero-config | Stores 100 bots, unique names, strategies, trades, PnL history, seedings, and bracket matchups. |
| **Web GUI** | **Single-Page Web App (HTML/Tailwind/JS or React + Vite)** | Hosted free on **GitHub Pages (Pro)** or **Cloudflare Pages** | Live Hunger Games 64-bot interactive bracket, leaderboard, bot inspector, and live trade feed. |
| **Phone Notifications** | **Telegram Bot API** | Free (~1 msg/sec per chat) | Pushes round summaries, upsets, live trade fills, and kill-switch alerts to the user's phone. |

---

## 3. Tournament Rules: Preliminary Seeding + 64-Bot Single Elimination

### Phase 0: Bot Genesis (100 Unique Bots)
* Use **Cloudflare Workers AI** (`@cf/meta/llama-3.2-3b-instruct` or `@cf/zai-org/glm-4.7-flash`) or **Groq** to generate **100 unique bots**.
* Every bot must receive:
  1. **A Unique Memorable Name** (e.g., *ViperScalp*, *PepeReaper*, *RugDodger*, *LeverageGoblin*, *MeanRevertMax*).
  2. **A Unique Strategy Config (JSON)** — no two bots may share identical parameters. Mix across:
     * Momentum Breakout (Long & Short)
     * RSI / Bollinger Mean Reversion (Long & Short)
     * Volatility / Volume Spike Chaser
     * EMA Crossover Trend Follower
     * Funding Rate / Liquidation Fade
  3. **Custom Risk & Leverage Profile:** Each bot chooses its own leverage up to Hyperliquid's asset maximum, stop-loss, take-profit, and position sizing (respecting Hyperliquid's **$10 USDC minimum order notional**).

### Mandatory Anti-Pump-and-Dump Guardrails (Newly Launched Tokens)
Both the AI strategy prompts and the Python trading engine (`arena_engine.py`) must enforce protection against newly launched pump-and-dump tokens:
1. **Listing Age & Liquidity Filter:** Flag any Hyperliquid meme coin with low 24h volume or very recent listing history as `HIGH_RISK_NEW_TOKEN`.
2. **Pump-and-Dump Defense Rules:**
   * Bots must **not blindly market-buy vertical parabolic spikes** (e.g., >25% move in 5–15 minutes) on newly listed tokens without pullback confirmation.
   * When trading a `HIGH_RISK_NEW_TOKEN`, bots must automatically enforce **tighter trailing stop-losses** or **reduced position sizing** (or skip the token entirely depending on their strategy risk profile) to avoid instant dump liquidations.
   * Display a `⚠️ NEW TOKEN` warning badge next to newly launched coins in the Web GUI and Telegram alerts.

### Phase 1: Preliminary Seeding Round (100 Bots → Ranked #1 to #100)
* **Starting Balance:** Every bot starts with **₹2,000 (~$21.50 USDC)** virtual margin.
* **Duration:** 2 to 4 hours of live Hyperliquid market data (configurable).
* **Simulation Realism:** Paper engine must deduct Hyperliquid's real taker fee (**0.045%** on notional) and simulate **instant liquidation** if margin drops to maintenance margin.
* **Seeding:** At the end of the Preliminary Round, rank all 100 bots **#1 through #100** strictly by realized + unrealized PnL (%).
* **Cut:** Seeds **#65 to #100 are immediately eliminated**. Seeds **#1 to #64** advance to the Hunger Games Bracket.

### Phase 2: 64-Bot Single-Elimination Bracket
* Standard tournament seeding: **#1 vs #64**, **#2 vs #63**, **#3 vs #62**, ..., **#32 vs #33**.
* **Balance Reset:** At the start of every bracket round, surviving bots reset to **₹2,000 (~$21.50 USDC)** so every head-to-head matchup is fair.
* **Progression:**
  * **Round of 64** (64 → 32) — 60 min
  * **Round of 32** (32 → 16) — 60 min
  * **Sweet 16** (16 → 8) — 90 min
  * **Elite 8** (8 → 4) — 120 min
  * **Final 4** (4 → 2) — 180 min
  * **Grand Finale** (2 → 1 Champion) — 360 min
* **Tie-Breaker:** If both bots in a matchup finish with identical PnL (or both get liquidated), the bot with the **higher initial seed** (or longer survival time before liquidation) advances.

### Phase 3: Champion Deployment (Real ₹2,000 on Hyperliquid)
* The **#1 Champion Bot** is promoted to the private live-trading deployment (Azure for Students VM or Private GitHub Actions).
* **Safety Kill-Switch:** Hard-coded emergency stop that closes all open positions and pauses the bot if real equity drops below **₹1,000 (~$10.75 USDC)**, sending an immediate high-priority Telegram alert.

---

## 4. Web-Based GUI Specification ("Hunger Games Arena")

Build a sleek, dark-mode, high-contrast **Web Dashboard** (ideal for X screenshots) that updates automatically via JSON polling or WebSockets:

1. **Interactive 64-Bot Tournament Bracket View:**
   * Full visual single-elimination bracket (64 → 32 → 16 → 8 → 4 → 2 → Champion) styled like a sports/esports tournament tree.
   * Each matchup card displays: **Seed #**, **Bot Name**, **Current Balance (₹ & $)**, **PnL %** (green/red), **Status** (`ALIVE`, `ELIMINATED`, `LIQUIDATED 💀`).
2. **Preliminary Seeding Leaderboard (1–100):**
   * Sortable table showing all 100 bots, their unique names, strategy archetype, win rate, Long/Short ratio, max leverage used, and current ₹2,000 equity curve.
3. **Live Bot Inspector Modal (Click Any Bot):**
   * Shows the bot's exact strategy JSON, currently open **LONG/SHORT** positions (asset, entry price, leverage, liquidation price, unrealized PnL), and full trade history.
4. **Live Market & Kill Feed Sidebar:**
   * Real-time meme coin ticker (with `⚠️ NEW TOKEN` pump-and-dump badges) + a "Hunger Games Cannon" feed announcing every liquidation and upset in real time (e.g., *"💀 #58 MemeSniper was LIQUIDATED on 10x SHORT kPEPE!"*).

---

## 5. Built-In X (Twitter) Documentation Playbook & Auto-Drafter

**Instruction to Antigravity IDE:** Include a module (`x_content_generator.py`) that automatically generates ready-to-post X (Twitter) copy + exact screenshot instructions at every milestone and saves them to `x_posts/` (and optionally sends them to the user's Telegram):

| Milestone | Post Angle / Hook | Exact Screenshot / Photo to Attach |
| :--- | :--- | :--- |
| **1. Kickoff / Setup** | *"I have ₹2,000, an 8GB RAM laptop with no GPU, and $0 for APIs. So I'm building a 100-bot Hunger Games trading tournament using free student cloud credits. The sole survivor gets my real ₹2,000 on Hyperliquid 🧵"* | Photo of the laptop + screenshot of Antigravity IDE with MCP servers connected and the 100 generated bot names. |
| **2. Preliminary Round** | *"100 AI-designed bots just entered the arena with ₹2,000 each trading meme coins (Long & Short, max leverage, with anti-rug filters). Bottom 36 get eliminated. Top 64 make the bracket."* | Screenshot of the **Preliminary Leaderboard (1–100)** showing the #1 leader and the #64 cutoff line. |
| **3. Bracket Reveal** | *"The 64-bot Hunger Games bracket is LOCKED. #1 [Bot Name] (+X%) vs #64 [Bot Name]. Single elimination starts now."* | Full-screen screenshot of the **64-Bot Web GUI Bracket** (captured via Playwright MCP). |
| **4. First Big Upset / Liquidation** | *"BRUTAL upset in Round 1: #[Seed] [Underdog] just knocked out #[Seed] [Favorite] after a 10x short liquidation on [Coin]."* | Cropped screenshot of the **Matchup Card + Kill Feed** showing the liquidation. |
| **5. Final 4 & Grand Finale** | *"96 bots are dead. Only 4 remain fighting for my real ₹2,000. Here are their exact strategies:"* | Screenshot of the **Final 4 Bracket** + **Bot Inspector Modal** showing the two finalists' strategies. |
| **6. Champion Live Launch** | *"Meet [Champion Name]—the sole survivor of 100 bots. I just funded Hyperliquid and handed it ₹2,000 real money. Live phone updates below."* | Screenshot of the **Champion Banner** + **Telegram Phone Notification** showing its first real live trade. |

---

## 6. Telegram Phone Notification Spec

Create `telegram_notifier.py` using `https://api.telegram.org/bot<TOKEN>/sendMessage`:
* **Automated Triggers:**
  * Preliminary Round finished (Top 5 seeds + #64 cutoff + #100 worst bot).
  * Every Bracket Round completion (winners, biggest upset, total liquidations).
  * Live Champion trade opened/closed (Asset, LONG/SHORT, Margin, Leverage, Entry/Exit, New Balance in ₹ and $).
  * 6-hour autonomous heartbeat ("System Healthy | Equity: ₹X,XXX").
  * Instant Kill-Switch alert if live balance drops below ₹1,000.

---

## 7. Execution Roadmap for Antigravity IDE

Execute these phases in order, confirming with the user only when credentials (API keys / Telegram token / Hyperliquid Agent Wallet) are needed:

1. **Phase 1 — MCP, Student Cloud & Repo Setup:** Connect MCP servers; help the user activate **Azure for Students** ($100 credit, no card) and configure their **GitHub Student Pro** repos; scaffold project folders (`engine/`, `web_gui/`, `x_posts/`, `.github/workflows/`).
2. **Phase 2 — Strategy Genesis:** Build `generate_bots.py` using Cloudflare Workers AI / Groq to create 100 uniquely named bots (`bots.json`) with distinct Long/Short meme coin strategies and built-in pump-and-dump caution.
3. **Phase 3 — Paper Engine & Bracket Manager:** Build `arena_engine.py` + `tournament.db` supporting Hyperliquid live meme coin prices, anti-pump-and-dump filters, ₹2,000 starting equity, 0.045% fees, max-leverage liquidations, Preliminary 1–100 seeding, and 64-bot single elimination.
4. **Phase 4 — Hunger Games Web GUI:** Build the interactive 64-bot bracket UI, leaderboard, and bot inspector; verify and screenshot using Playwright MCP; deploy to GitHub Pages (Pro) or Cloudflare Pages.
5. **Phase 5 — Telegram & X Content Module:** Wire up `telegram_notifier.py` and `x_content_generator.py`.
6. **Phase 6 — 24/7 Autonomous Hosting & Step-by-Step LTC Funding Walkthrough:**
   * Deploy the winning champion bot to the **Azure for Students Linux VM** (or Private GitHub Actions with Encrypted Secrets).
   * **Interactive Funding Guide:** Walk the user step-by-step through converting their **LTC** into **Arbitrum USDC** (+ a small amount of Arbitrum ETH for gas), bridging it to Hyperliquid, and generating a trade-only **Hyperliquid Agent Wallet** so the champion can begin live trading safely.