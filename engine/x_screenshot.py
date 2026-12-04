"""Capture clean high-resolution dashboard screenshots for X posts and push to Telegram."""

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
    bot_id: Optional[int] = None,
    caption: str = "",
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
        page = await browser.new_page(viewport={"width": 1680, "height": 950}, device_scale_factor=2)
        await page.goto(url, wait_until="networkidle", timeout=35000)
        await page.wait_for_selector("#leaderboard-body tr, #bracket-tree .match-card", timeout=20000)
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
            target_row = (
                page.locator(f'#leaderboard-body tr[data-bot-id="{bot_id}"]').first
                if bot_id
                else page.locator("#leaderboard-body tr[data-bot-id]").first
            )
            if await target_row.count():
                await target_row.click()
                await page.wait_for_timeout(900)
                p_modal = out_dir / "shot_bot_inspector.png"
                await page.screenshot(path=str(p_modal), full_page=False)
                saved["inspector"] = p_modal

        await browser.close()

    if send_telegram and saved:
        tg = TelegramNotifier()
        msg_caption = caption if caption else "Memecoin Bot Hunger Games — Live Update"
        photos = [(label, path.read_bytes()) for label, path in saved.items()]
        await tg.send_media_group(photos, caption=msg_caption)

    return saved


def main() -> None:
    parser = argparse.ArgumentParser(description="Capture X-ready dashboard screenshots.")
    parser.add_argument("--url", default="https://hunger-games-arena-production.up.railway.app")
    parser.add_argument("--view", default="all", choices=["all", "kickoff", "bracket", "leaderboard", "inspector"])
    parser.add_argument("--bot-id", type=int, default=None)
    parser.add_argument("--caption", default="")
    parser.add_argument("--telegram", action="store_true", help="Also push screenshots to Telegram.")
    args = parser.parse_args()

    res = asyncio.run(
        capture_screenshots(
            args.url,
            view=args.view,
            bot_id=args.bot_id,
            caption=args.caption,
            send_telegram=args.telegram,
        )
    )
    for k, v in res.items():
        print(f"{k}: {v}")


if __name__ == "__main__":
    main()
