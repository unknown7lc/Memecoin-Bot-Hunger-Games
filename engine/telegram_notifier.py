"""Phase 5: Telegram Phone Notification Client (Zero-cost Bot API)."""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

import aiohttp


def fmt_dual(usd: float, fx_rate: float) -> str:
    inr = usd * fx_rate
    return f"₹{inr:,.0f} (${usd:.2f} USDC)"


class TelegramNotifier:
    """Async Telegram Bot API client with graceful no-op when unconfigured."""

    def __init__(
        self,
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
    ) -> None:
        self.bot_token = (bot_token or os.getenv("TELEGRAM_BOT_TOKEN", "")).strip()
        self.chat_id = (chat_id or os.getenv("TELEGRAM_CHAT_ID", "")).strip()

    @property
    def enabled(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    async def send(self, text: str, disable_notification: bool = False) -> bool:
        if not self.enabled:
            return False
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_notification": disable_notification,
        }
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(url, json=payload, timeout=12) as resp:
                    return resp.status == 200
        except Exception:
            return False

    async def send_photo(self, photo_path: str, caption: str = "") -> bool:
        try:
            with open(photo_path, "rb") as f:
                return await self.send_photo_bytes(f.read(), caption=caption)
        except Exception:
            return False

    async def send_photo_bytes(self, png_bytes: bytes, caption: str = "") -> bool:
        if not self.enabled or not png_bytes:
            return False
        url = f"https://api.telegram.org/bot{self.bot_token}/sendPhoto"
        try:
            data = aiohttp.FormData()
            data.add_field("chat_id", self.chat_id)
            if caption:
                data.add_field("caption", caption[:1024])
            data.add_field("photo", png_bytes, filename="screenshot.png", content_type="image/png")
            async with aiohttp.ClientSession() as session:
                async with session.post(url, data=data, timeout=25) as resp:
                    return resp.status == 200
        except Exception:
            return False

    async def send_media_group(self, photos: List[tuple[str, bytes]], caption: str = "") -> bool:
        """Send multiple PNG screenshots together as one Telegram album with the X caption."""
        if not self.enabled or not photos:
            return False
        if len(photos) == 1:
            return await self.send_photo_bytes(photos[0][1], caption=caption)

        import json as _json

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMediaGroup"
        try:
            data = aiohttp.FormData()
            data.add_field("chat_id", self.chat_id)
            media = []
            for idx, (label, png_bytes) in enumerate(photos[:10]):
                field_name = f"photo_{idx}"
                item: Dict[str, Any] = {"type": "photo", "media": f"attach://{field_name}"}
                if idx == 0 and caption:
                    item["caption"] = caption[:1024]
                media.append(item)
                data.add_field(field_name, png_bytes, filename=f"{label}.png", content_type="image/png")
            data.add_field("media", _json.dumps(media))

            async with aiohttp.ClientSession() as session:
                async with session.post(url, data=data, timeout=35) as resp:
                    if resp.status == 200:
                        return True
        except Exception:
            pass

        # Fallback: send photos individually
        ok = False
        for idx, (_, png_bytes) in enumerate(photos):
            res = await self.send_photo_bytes(png_bytes, caption=caption if idx == 0 else "")
            ok = ok or res
        return ok

    async def notify_prelim_finished(
        self,
        top5: List[Dict[str, Any]],
        cutoff_64: Dict[str, Any],
        worst_100: Dict[str, Any],
        fx_rate: float,
    ) -> bool:
        lines = ["<b>🏹 PRELIMINARY ROUND COMPLETE (100 → 64)</b>", "", "<b>Top 5 Seeds:</b>"]
        for b in top5:
            lines.append(
                f"#{b['seed']} <b>{b['name']}</b>: {b['pnl_pct']:+.2f}% | {fmt_dual(b['equity_usd'], fx_rate)}"
            )
        lines.extend(
            [
                "",
                f"<b>#64 Bubble Cutoff:</b> {cutoff_64['name']} ({cutoff_64['pnl_pct']:+.2f}%)",
                f"<b>#100 Last Place:</b> {worst_100['name']} ({worst_100['pnl_pct']:+.2f}%)",
                "36 bots eliminated. 64-Bot Single Elimination begins now!",
            ]
        )
        return await self.send("\n".join(lines))

    async def notify_round_completed(
        self,
        round_code: str,
        survivors: int,
        biggest_upset: Optional[str],
        total_liquidations: int,
    ) -> bool:
        lines = [
            f"<b>⚔️ BRACKET ROUND COMPLETE: {round_code}</b>",
            f"Survivors Advancing: <b>{survivors}</b>",
            f"Liquidations in Round: <b>{total_liquidations} 💀</b>",
        ]
        if biggest_upset:
            lines.append(f"Biggest Upset: {biggest_upset}")
        return await self.send("\n".join(lines))

    async def notify_live_trade(
        self,
        bot_name: str,
        coin: str,
        side: str,
        action: str,
        margin_usd: float,
        leverage: int,
        entry_px: float,
        exit_px: Optional[float],
        new_equity_usd: float,
        fx_rate: float,
        is_new_token: bool = False,
    ) -> bool:
        badge = " ⚠️ NEW TOKEN" if is_new_token else ""
        px_line = f"Entry: ${entry_px:.6g}" + (f" | Exit: ${exit_px:.6g}" if exit_px else "")
        msg = (
            f"<b>🤖 LIVE CHAMPION {action}: {bot_name}</b>\n"
            f"Asset: <b>{coin}</b>{badge} | <b>{leverage}x {side}</b>\n"
            f"Margin: {fmt_dual(margin_usd, fx_rate)}\n"
            f"{px_line}\n"
            f"Balance: <b>{fmt_dual(new_equity_usd, fx_rate)}</b>"
        )
        return await self.send(msg)

    async def notify_heartbeat(
        self,
        phase: str,
        current_round: str,
        alive_count: int,
        leader_name: str,
        equity_usd: float,
        fx_rate: float,
    ) -> bool:
        msg = (
            f"<b>💓 6H HEARTBEAT — System Healthy</b>\n"
            f"Phase: <b>{phase}</b> ({current_round})\n"
            f"Alive Bots: <b>{alive_count}</b>\n"
            f"Leader ({leader_name}): <b>{fmt_dual(equity_usd, fx_rate)}</b>"
        )
        return await self.send(msg, disable_notification=True)

    async def notify_kill_switch(self, equity_usd: float, fx_rate: float, reason: str) -> bool:
        msg = (
            f"<b>🚨 EMERGENCY KILL-SWITCH TRIGGERED 🚨</b>\n"
            f"Reason: {reason}\n"
            f"Equity fell to: <b>{fmt_dual(equity_usd, fx_rate)}</b> (below ₹1,000 limit)\n"
            f"All positions closed and live trading PAUSED."
        )
        return await self.send(msg)
