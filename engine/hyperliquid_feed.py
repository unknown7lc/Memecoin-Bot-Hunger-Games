"""Hyperliquid Public REST + WebSocket market feed and Anti-Pump-and-Dump token classifier."""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any, Dict, List, Optional

import aiohttp
import websockets

from config import (
    DEFAULT_USD_INR_RATE,
    HYPERLIQUID_INFO_URL,
    HYPERLIQUID_WS_URL,
    NEW_TOKEN_MIN_24H_VOLUME_USD,
    NEW_TOKEN_MIN_LISTING_DAYS,
)


class HyperliquidFeed:
    """Streams real-time Hyperliquid meme coin prices, candles, funding, and risk flags."""

    def __init__(self, coins: List[str]) -> None:
        self.requested_coins = list(coins)
        self.active_coins: List[str] = []
        self.markets: Dict[str, Dict[str, Any]] = {}
        self.candles_1m: Dict[str, List[Dict[str, float]]] = {}
        self.candles_5m: Dict[str, List[Dict[str, float]]] = {}
        self.listing_age_days: Dict[str, int] = {}
        self._ws_task: Optional[asyncio.Task[None]] = None
        self._running = False

    async def fetch_usd_inr_rate(self, session: aiohttp.ClientSession) -> float:
        override = os.getenv("USD_INR_RATE", "").strip()
        if override:
            try:
                return float(override)
            except ValueError:
                pass
        try:
            async with session.get("https://open.er-api.com/v6/latest/USD", timeout=8) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    inr = data.get("rates", {}).get("INR")
                    if inr:
                        return round(float(inr), 2)
        except Exception:
            pass
        return DEFAULT_USD_INR_RATE

    async def _post_info(self, session: aiohttp.ClientSession, payload: Dict[str, Any]) -> Any:
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            try:
                async with session.post(HYPERLIQUID_INFO_URL, json=payload, timeout=15) as resp:
                    if resp.status == 200:
                        return await resp.json()
                    text = await resp.text()
                    last_exc = RuntimeError(f"Hyperliquid /info HTTP {resp.status}: {text[:200]}")
                    if resp.status < 500 and resp.status != 429:
                        raise last_exc
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                last_exc = exc
            if attempt < 2:
                await asyncio.sleep(1.5 * (2 ** attempt))
        assert last_exc is not None
        raise last_exc

    async def refresh_metadata(self, session: aiohttp.ClientSession, check_listing_age: bool = False) -> None:
        data = await self._post_info(session, {"type": "metaAndAssetCtxs"})
        universe = data[0]["universe"]
        ctxs = data[1]

        now_ms = int(time.time() * 1000)
        new_active: List[str] = []

        for idx, asset in enumerate(universe):
            name = asset["name"]
            if name not in self.requested_coins:
                continue
            if asset.get("isDelisted"):
                continue
            ctx = ctxs[idx]
            day_vol = float(ctx.get("dayNtlVlm") or 0.0)
            mark_px = float(ctx.get("markPx") or ctx.get("midPx") or 0.0)
            if day_vol <= 0.0 or mark_px <= 0.0:
                continue

            if check_listing_age or name not in self.listing_age_days:
                try:
                    daily = await self._post_info(
                        session,
                        {
                            "type": "candleSnapshot",
                            "req": {
                                "coin": name,
                                "interval": "1d",
                                "startTime": now_ms - 30 * 86400 * 1000,
                                "endTime": now_ms,
                            },
                        },
                    )
                    self.listing_age_days[name] = len(daily) if isinstance(daily, list) else 30
                except Exception:
                    self.listing_age_days[name] = 30

            age_days = self.listing_age_days.get(name, 30)
            is_new_token = (
                age_days < NEW_TOKEN_MIN_LISTING_DAYS
                or day_vol < NEW_TOKEN_MIN_24H_VOLUME_USD
            )

            prev = self.markets.get(name, {})
            self.markets[name] = {
                "coin": name,
                "mark_px": mark_px,
                "day_volume_usd": day_vol,
                "funding_rate": float(ctx.get("funding") or 0.0),
                "max_leverage": int(asset.get("maxLeverage") or 5),
                "sz_decimals": int(asset.get("szDecimals") or 0),
                "listing_age_days": age_days,
                "is_new_token": is_new_token,
                "change_15m_pct": prev.get("change_15m_pct", 0.0),
                "updated_at": time.time(),
            }
            new_active.append(name)

        self.active_coins = new_active

    async def refresh_candles(self, session: aiohttp.ClientSession) -> None:
        now_ms = int(time.time() * 1000)

        async def _load_coin(coin: str) -> None:
            try:
                raw_1m = await self._post_info(
                    session,
                    {
                        "type": "candleSnapshot",
                        "req": {
                            "coin": coin,
                            "interval": "1m",
                            "startTime": now_ms - 180 * 60 * 1000,
                            "endTime": now_ms,
                        },
                    },
                )
                raw_5m = await self._post_info(
                    session,
                    {
                        "type": "candleSnapshot",
                        "req": {
                            "coin": coin,
                            "interval": "5m",
                            "startTime": now_ms - 12 * 3600 * 1000,
                            "endTime": now_ms,
                        },
                    },
                )
                c1 = [
                    {
                        "t": float(c["t"]),
                        "o": float(c["o"]),
                        "h": float(c["h"]),
                        "l": float(c["l"]),
                        "c": float(c["c"]),
                        "v": float(c["v"]),
                    }
                    for c in (raw_1m or [])
                ]
                c5 = [
                    {
                        "t": float(c["t"]),
                        "o": float(c["o"]),
                        "h": float(c["h"]),
                        "l": float(c["l"]),
                        "c": float(c["c"]),
                        "v": float(c["v"]),
                    }
                    for c in (raw_5m or [])
                ]
                if c1:
                    self.candles_1m[coin] = c1
                    if len(c1) >= 16:
                        base_px = c1[-16]["c"]
                        last_px = c1[-1]["c"]
                        if base_px > 0 and coin in self.markets:
                            self.markets[coin]["change_15m_pct"] = ((last_px - base_px) / base_px) * 100.0
                if c5:
                    self.candles_5m[coin] = c5
            except Exception:
                pass

        # Fetch in polite batches of 4
        for i in range(0, len(self.active_coins), 4):
            batch = self.active_coins[i : i + 4]
            await asyncio.gather(*(_load_coin(c) for c in batch))
            await asyncio.sleep(0.15)

    async def start_ws(self) -> None:
        self._running = True
        self._ws_task = asyncio.create_task(self._ws_loop())

    async def stop_ws(self) -> None:
        self._running = False
        if self._ws_task and not self._ws_task.done():
            self._ws_task.cancel()
            try:
                await self._ws_task
            except asyncio.CancelledError:
                pass

    async def _ws_loop(self) -> None:
        while self._running:
            try:
                async with websockets.connect(HYPERLIQUID_WS_URL, ping_interval=20, ping_timeout=20) as ws:
                    await ws.send(json.dumps({"method": "subscribe", "subscription": {"type": "allMids"}}))
                    while self._running:
                        raw = await asyncio.wait_for(ws.recv(), timeout=30)
                        msg = json.loads(raw)
                        if msg.get("channel") == "allMids":
                            mids = msg.get("data", {}).get("mids", {})
                            now = time.time()
                            for coin in self.active_coins:
                                if coin in mids:
                                    px = float(mids[coin])
                                    if px > 0 and coin in self.markets:
                                        self.markets[coin]["mark_px"] = px
                                        self.markets[coin]["updated_at"] = now
                                        c1 = self.candles_1m.get(coin)
                                        if c1:
                                            c1[-1]["c"] = px
                                            c1[-1]["h"] = max(c1[-1]["h"], px)
                                            c1[-1]["l"] = min(c1[-1]["l"], px)
            except asyncio.CancelledError:
                break
            except Exception:
                await asyncio.sleep(3)
