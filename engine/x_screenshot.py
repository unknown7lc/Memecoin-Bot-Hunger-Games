"""Capture clean high-resolution dashboard screenshots for X posts using local Edge/Chrome + Playwright."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import X_POSTS_DIR  # noqa: E402
from engine.telegram_notifier import TelegramNotifier  # noqa: E402

EDGE_PATH = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
CHROME_PATH = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")


def _find_browser() -> Optional[str]:
    for p in (CHROME_PATH, EDGE_PATH):
        if p.exists():
            return str(p)
    return None


async def capture_screenshots(
    url: str,
    view: str = "all",
    out_dir: Path = X_POSTS_DIR,
    send_telegram: bool = False,
) -> dict[str, Path]:
    from playwright.async_api import async_playwright

    out_dir.mkdir(parents=True, exist_ok=True)
    exe = _find_browser()
    saved: dict[str, Path] = {}

    async with async_playwright() as p:
        launch_kwargs = {"headless": True}
        if exe:
            launch_kwargs["executable_path"] = exe
        browser = await p.chromium.launch(**launch_kwargs)
        page = await browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
        await page.goto(url, wait_until="networkidle", timeout=30000)
        await page.wait_for_selector("#leaderboard-body tr, #bracket-tree .match-card", timeout=15000)
        await page.wait_for_timeout(1500)

        if view in ("all", "bracket", "kickoff"):
            compact_btn = page.locator("#zoom-fit-btn")
            if await compact_btn.is_visible():
                await compact_btn.click()
                await page.wait_for_timeout(400)
            p_bracket = out_dir / "shot_bracket.png"
            await page.screenshot(path=str(p_bracket), full_page=False)
            saved["bracket"] = p_bracket

        if view in ("all", "leaderboard", "kickoff"):
            await page.click('button.tab-btn[data-tab="leaderboard"]')
            await page.wait_for_timeout(700)
            p_lb = out_dir / "shot_leaderboard.png"
            await page.screenshot(path=str(p_lb), full_page=False)
            saved["leaderboard"] = p_lb

        if view in ("all", "inspector", "kickoff"):
            await page.click('button.tab-btn[data-tab="leaderboard"]')
            await page.wait_for_timeout(400)
            first_row = page.locator("#leaderboard-body tr[data-bot-id]").first
            if await first_row.count():
                await first_row.click()
                await page.wait_for_timeout(800)
                p_modal = out_dir / "shot_bot_inspector.png"
                await page.screenshot(path=str(p_modal), full_page=False)
                saved["inspector"] = p_modal

        await browser.close()

    if send_telegram and saved:
        tg = TelegramNotifier()
        for label, path in saved.items():
            await tg.send_photo(str(path), caption=f"Memecoin Bot Hunger Games — {label} screenshot")

    return saved


def main() -> None:
    parser = argparse.ArgumentParser(description="Capture X-ready dashboard screenshots.")
    parser.add_argument("--url", default="https://hunger-games-arena-production.up.railway.app")
    parser.add_argument("--view", default="all", choices=["all", "kickoff", "bracket", "leaderboard", "inspector"])
    parser.add_argument("--telegram", action="store_true", help="Also push screenshots to Telegram.")
    args = parser.parse_args()

    res = asyncio.run(capture_screenshots(args.url, view=args.view, send_telegram=args.telegram))
    for k, v in res.items():
        print(f"{k}: {v}")


if __name__ == "__main__":
    main()
