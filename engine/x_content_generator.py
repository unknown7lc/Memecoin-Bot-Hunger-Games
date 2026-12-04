"""Phase 5: X (Twitter) Content Auto-Drafter for Tournament Milestones."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from config import X_POSTS_DIR


def _write_post(filename: str, title: str, post_text: str, screenshot_guide: str, out_dir: Path = X_POSTS_DIR) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / filename
    content = (
        f"# {title}\n\n"
        f"## Ready-to-Post X Copy\n\n"
        f"{post_text.strip()}\n\n"
        f"## Exact Screenshot / Photo to Attach\n\n"
        f"{screenshot_guide.strip()}\n"
    )
    path.write_text(content, encoding="utf-8")
    return path


def generate_kickoff_post(bot_count: int = 100, out_dir: Path = X_POSTS_DIR) -> Path:
    post = (
        f"I have ₹2,000, an 8GB RAM laptop with no GPU, and $0 for APIs.\n\n"
        f"So I'm building a {bot_count}-bot Hunger Games trading tournament using free student cloud credits.\n\n"
        f"The sole survivor gets my real ₹2,000 on Hyperliquid 🧵"
    )
    guide = "Photo of your 8GB laptop + screenshot of Antigravity IDE with the 100 generated bot names (`engine/bots.json`)."
    return _write_post("01_kickoff_setup.md", "Milestone 1: Kickoff / Setup", post, guide, out_dir)


def generate_prelim_post(
    leader_name: str,
    leader_pnl_pct: float,
    cutoff_name: str,
    cutoff_pnl_pct: float,
    out_dir: Path = X_POSTS_DIR,
) -> Path:
    post = (
        f"100 AI-designed bots just finished the Preliminary Arena with ₹2,000 each trading meme coins "
        f"(Long & Short, max leverage, with anti-rug filters).\n\n"
        f"#1 Seed: {leader_name} ({leader_pnl_pct:+.2f}%)\n"
        f"#64 Cutoff: {cutoff_name} ({cutoff_pnl_pct:+.2f}%)\n\n"
        f"Bottom 36 are ELIMINATED. Top 64 enter the single-elimination bracket."
    )
    guide = "Screenshot of the Preliminary Leaderboard (1-100) showing #1 leader and the #64 cutoff line."
    return _write_post("02_preliminary_round.md", "Milestone 2: Preliminary Round", post, guide, out_dir)


def generate_bracket_reveal_post(
    seed1_name: str,
    seed1_pnl: float,
    seed64_name: str,
    out_dir: Path = X_POSTS_DIR,
) -> Path:
    post = (
        f"The 64-bot Hunger Games bracket is LOCKED.\n\n"
        f"#1 {seed1_name} ({seed1_pnl:+.2f}%) vs #64 {seed64_name}.\n\n"
        f"Every surviving bot resets to ₹2,000 (~$21.50 USDC) per round. Single elimination starts NOW."
    )
    guide = "Full-screen screenshot of the 64-Bot Web GUI Bracket (`web_gui`)."
    return _write_post("03_bracket_reveal.md", "Milestone 3: Bracket Reveal", post, guide, out_dir)


def generate_upset_post(
    underdog_seed: int,
    underdog_name: str,
    favorite_seed: int,
    favorite_name: str,
    coin: str,
    leverage: int = 10,
    out_dir: Path = X_POSTS_DIR,
) -> Path:
    post = (
        f"BRUTAL upset in the Arena:\n\n"
        f"#{underdog_seed} {underdog_name} just knocked out #{favorite_seed} {favorite_name} "
        f"after a {leverage}x liquidation on {coin}. 💀"
    )
    guide = "Cropped screenshot of the Matchup Card + Kill Feed showing the liquidation."
    return _write_post("04_first_big_upset.md", "Milestone 4: First Big Upset / Liquidation", post, guide, out_dir)


def generate_final4_post(finalists: List[Dict[str, Any]], out_dir: Path = X_POSTS_DIR) -> Path:
    bullets = "\n".join(
        f"• #{b.get('seed', '?')} {b['name']} ({b['archetype']}, {b['preferred_leverage']}x) — {b.get('pnl_pct', 0.0):+.2f}%"
        for b in finalists[:4]
    )
    post = (
        f"96 bots are dead. Only 4 remain fighting for my real ₹2,000.\n\n"
        f"Here are the survivors and their strategies:\n{bullets}"
    )
    guide = "Screenshot of the Final 4 Bracket + Bot Inspector Modal showing the finalists' strategy JSONs."
    return _write_post("05_final_4_and_finale.md", "Milestone 5: Final 4 & Grand Finale", post, guide, out_dir)


def generate_champion_post(
    champion_name: str,
    champion_archetype: str,
    equity_inr: float,
    equity_usd: float,
    out_dir: Path = X_POSTS_DIR,
) -> Path:
    post = (
        f"Meet {champion_name} ({champion_archetype}) — the sole survivor of 100 bots.\n\n"
        f"I just funded Hyperliquid and handed it ₹{equity_inr:,.0f} (~${equity_usd:.2f} USDC) real money "
        f"(with a hard ₹1,000 kill-switch). Live phone updates below."
    )
    guide = "Screenshot of the Champion Banner + Telegram Phone Notification showing its first live trade."
    return _write_post("06_champion_live_launch.md", "Milestone 6: Champion Live Launch", post, guide, out_dir)


def generate_round_post(
    round_code: str,
    survivors_count: int,
    leader_name: str,
    leader_pnl_pct: float,
    liquidations_count: int,
    biggest_upset: Optional[str] = None,
    out_dir: Path = X_POSTS_DIR,
) -> Path:
    upset_line = f"\nBiggest upset: {biggest_upset}\n" if biggest_upset else "\n"
    post = (
        f"{round_code} is COMPLETE in the Memecoin Bot Hunger Games.\n\n"
        f"{survivors_count} bots advance and reset to ₹2,000 (~$21.50 USDC) for the next round.\n"
        f"Top performer: {leader_name} ({leader_pnl_pct:+.2f}%) | Liquidations: {liquidations_count}"
        f"{upset_line}"
        f"\nNext elimination round is live now."
    )
    guide = f"Screenshot of the updated {round_code} bracket advancing to the next round."
    return _write_post(f"round_{round_code.lower()}.md", f"Round Complete: {round_code}", post, guide, out_dir)
