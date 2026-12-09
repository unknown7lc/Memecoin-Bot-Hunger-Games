"""Snapshot live tournament state from Railway API for zero-progress-loss upgrades."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

import aiohttp

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

SNAPSHOT_PATH = ROOT_DIR / "engine" / "restore_snapshot.json"


async def fetch_full_snapshot(base_url: str) -> Dict[str, Any]:
    base = base_url.rstrip("/")
    token = os.getenv("ADMIN_API_TOKEN", "").strip()
    headers = {"X-Admin-Token": token} if token else {}
    async with aiohttp.ClientSession(headers=headers) as session:
        async with session.get(f"{base}/api/state", timeout=20) as resp:
            resp.raise_for_status()
            state = await resp.json()

        async def _get_bot(bot_id: int) -> Dict[str, Any]:
            async with session.get(f"{base}/api/bot/{bot_id}", timeout=20) as r:
                r.raise_for_status()
                return await r.json()

        bots_detail: List[Dict[str, Any]] = []
        ids = [b["id"] for b in state["bots"]]
        for i in range(0, len(ids), 20):
            batch = await asyncio.gather(*(_get_bot(bid) for bid in ids[i : i + 20]))
            bots_detail.extend(batch)

        state["bots_detail"] = bots_detail
        return state


def main() -> None:
    url = sys.argv[1] if len(sys.argv) > 1 else "https://hunger-games-arena-production.up.railway.app"
    snap = asyncio.run(fetch_full_snapshot(url))
    SNAPSHOT_PATH.write_text(json.dumps(snap, indent=2), encoding="utf-8")
    t = snap["tournament"]
    prelim_trades = sum(
        1 for b in snap["bots_detail"] for tr in b.get("trade_history", []) if tr["round_code"] == "PRELIM"
    )
    r64_trades = sum(
        1 for b in snap["bots_detail"] for tr in b.get("trade_history", []) if tr["round_code"] == "R64"
    )
    print(
        f"Snapshot saved -> {SNAPSHOT_PATH} | Round={t['current_round']} | "
        f"Bots={len(snap['bots_detail'])} | Positions={len(snap['positions'])} | "
        f"Matchups={len(snap['matchups'])} | PrelimTrades={prelim_trades} | R64Trades={r64_trades}"
    )


if __name__ == "__main__":
    main()
