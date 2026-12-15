"""Hyperliquid Public REST + WebSocket market feed and Anti-Pump-and-Dump token classifier."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import time
from typing import Any, Callable, Dict, List, Optional

import aiohttp
import websockets

from config import (
    BLACKLISTED_COINS,
    DEFAULT_MAX_SLIPPAGE_BPS,
    DEFAULT_MAX_SPREAD_BPS,
    DEFAULT_USD_INR_RATE,
    HYPERLIQUID_INFO_URL,
    HYPERLIQUID_TESTNET_INFO_URL,
    HYPERLIQUID_TESTNET_WS_URL,
    HYPERLIQUID_WS_URL,
    NEW_TOKEN_MIN_24H_VOLUME_USD,
    NEW_TOKEN_MIN_LISTING_DAYS,
)


def rank_coins_by_liquidity(
    markets: Dict[str, Dict[str, Any]],
    candidate_coins: List[str],
) -> List[str]:
    """Deduplicate coins and rank highest 24h USD volume first so deep books take priority."""
    seen: set[str] = set()
    unique: List[str] = []
    for coin in candidate_coins:
        if coin and coin not in seen:
            seen.add(coin)
            unique.append(coin)
    return sorted(
        unique,
        key=lambda c: float((markets.get(c) or {}).get("day_volume_usd", 0.0)),
        reverse=True,
    )


def evaluate_l2_execution(
    book: Optional[Dict[str, Any]],
    side: str,
    notional_usd: float,
    max_spread_bps: float = DEFAULT_MAX_SPREAD_BPS,
    max_slippage_bps: float = DEFAULT_MAX_SLIPPAGE_BPS,
) -> Dict[str, Any]:
    """Check Hyperliquid l2Book spread and depth slippage before placing an order."""
    if not book or not isinstance(book, dict):
        return {"ok": False, "reason": "L2BOOK_UNAVAILABLE", "spread_bps": 0.0, "slippage_bps": 0.0}

    levels = book.get("levels") or []
    if len(levels) < 2 or not levels[0] or not levels[1]:
        return {"ok": False, "reason": "L2BOOK_EMPTY", "spread_bps": 0.0, "slippage_bps": 0.0}

    bids = levels[0]
    asks = levels[1]
    try:
        best_bid = float(bids[0]["px"])
        best_ask = float(asks[0]["px"])
    except (KeyError, TypeError, ValueError, IndexError):
        return {"ok": False, "reason": "L2BOOK_MALFORMED", "spread_bps": 0.0, "slippage_bps": 0.0}

    if best_bid <= 0.0 or best_ask <= 0.0 or best_ask < best_bid:
        return {"ok": False, "reason": "L2BOOK_CROSSED", "spread_bps": 0.0, "slippage_bps": 0.0}

    mid_px = (best_bid + best_ask) / 2.0
    spread_bps = ((best_ask - best_bid) / mid_px) * 10_000.0
    if spread_bps > max_spread_bps:
        return {
            "ok": False,
            "reason": f"SPREAD_TOO_WIDE ({spread_bps:.1f}bps > {max_spread_bps:.1f}bps)",
            "mid_px": mid_px,
            "best_bid": best_bid,
            "best_ask": best_ask,
            "spread_bps": spread_bps,
            "slippage_bps": spread_bps / 2.0,
        }

    is_buy = side.upper() in ("LONG", "BUY")
    book_side = asks if is_buy else bids
    target_notional = max(0.0, float(notional_usd))

    remaining = target_notional
    filled_notional = 0.0
    filled_qty = 0.0
    total_depth_usd = 0.0

    for lvl in book_side:
        try:
            px = float(lvl["px"])
            sz = float(lvl["sz"])
        except (KeyError, TypeError, ValueError):
            continue
        if px <= 0.0 or sz <= 0.0:
            continue
        lvl_notional = px * sz
        total_depth_usd += lvl_notional
        if remaining > 0.0:
            take_notional = min(remaining, lvl_notional)
            filled_notional += take_notional
            filled_qty += take_notional / px
            remaining -= take_notional

    if target_notional > 0.0 and (filled_qty <= 0.0 or filled_notional < target_notional * 0.999):
        return {
            "ok": False,
            "reason": f"INSUFFICIENT_DEPTH (${total_depth_usd:.2f} < ${target_notional:.2f})",
            "mid_px": mid_px,
            "best_bid": best_bid,
            "best_ask": best_ask,
            "spread_bps": spread_bps,
            "slippage_bps": 999.0,
            "available_depth_usd": total_depth_usd,
        }

    vwap_px = (filled_notional / filled_qty) if filled_qty > 0.0 else (best_ask if is_buy else best_bid)
    slippage_bps = (abs(vwap_px - mid_px) / mid_px) * 10_000.0
    if slippage_bps > max_slippage_bps:
        return {
            "ok": False,
            "reason": f"SLIPPAGE_TOO_HIGH ({slippage_bps:.1f}bps > {max_slippage_bps:.1f}bps)",
            "mid_px": mid_px,
            "best_bid": best_bid,
            "best_ask": best_ask,
            "spread_bps": spread_bps,
            "vwap_px": vwap_px,
            "slippage_bps": slippage_bps,
            "available_depth_usd": total_depth_usd,
        }

    return {
        "ok": True,
        "reason": "OK",
        "mid_px": mid_px,
        "best_bid": best_bid,
        "best_ask": best_ask,
        "spread_bps": spread_bps,
        "vwap_px": vwap_px,
        "slippage_bps": slippage_bps,
        "available_depth_usd": total_depth_usd,
    }


class HyperliquidFeed:
    """Streams real-time Hyperliquid meme coin prices, candles, l2Book, funding, and risk flags."""

    def __init__(self, coins: List[str], use_testnet: bool = False) -> None:
        self.requested_coins = [c for c in coins if c and c not in BLACKLISTED_COINS]
        self.use_testnet = bool(use_testnet)
        self.info_url = HYPERLIQUID_TESTNET_INFO_URL if self.use_testnet else HYPERLIQUID_INFO_URL
        self.ws_url = HYPERLIQUID_TESTNET_WS_URL if self.use_testnet else HYPERLIQUID_WS_URL
        self.active_coins: List[str] = []
        self.markets: Dict[str, Dict[str, Any]] = {}
        self.candles_1m: Dict[str, List[Dict[str, float]]] = {}
        self.candles_5m: Dict[str, List[Dict[str, float]]] = {}
        self.candles_15m: Dict[str, List[Dict[str, float]]] = {}
        self.candles_1h: Dict[str, List[Dict[str, float]]] = {}
        self._last_15m_fetch_at: float = 0.0
        self._last_1h_fetch_at: float = 0.0
        self.l2_books: Dict[str, Dict[str, Any]] = {}
        self._l2_fetched_at: Dict[str, float] = {}
        self.listing_age_days: Dict[str, int] = {}
        self._ws_task: Optional[asyncio.Task[None]] = None
        self._mids_callbacks: List[Callable[[Dict[str, float], float], Any]] = []
        self.last_ws_msg_at: float = 0.0
        self._running = False

    def add_mids_callback(self, cb: Callable[[Dict[str, float], float], Any]) -> None:
        if cb not in self._mids_callbacks:
            self._mids_callbacks.append(cb)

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
                async with session.post(self.info_url, json=payload, timeout=15) as resp:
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
            if name in BLACKLISTED_COINS or name not in self.requested_coins:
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

    @staticmethod
    def _parse_candles(raw: Any) -> List[Dict[str, float]]:
        return [
            {
                "t": float(c["t"]),
                "o": float(c["o"]),
                "h": float(c["h"]),
                "l": float(c["l"]),
                "c": float(c["c"]),
                "v": float(c["v"]),
            }
            for c in (raw or [])
        ]

    async def refresh_candles(self, session: aiohttp.ClientSession) -> None:
        now = time.time()
        now_ms = int(now * 1000)
        fetch_15m_all = (now - self._last_15m_fetch_at) >= 60.0
        fetch_1h_all = (now - self._last_1h_fetch_at) >= 180.0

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
                c1 = self._parse_candles(raw_1m)
                c5 = self._parse_candles(raw_5m)
                if c1:
                    self.candles_1m[coin] = c1
                    if len(c1) >= 16:
                        base_px = c1[-16]["c"]
                        last_px = c1[-1]["c"]
                        if base_px > 0 and coin in self.markets:
                            self.markets[coin]["change_15m_pct"] = ((last_px - base_px) / base_px) * 100.0
                if c5:
                    self.candles_5m[coin] = c5

                if fetch_15m_all or not self.candles_15m.get(coin):
                    raw_15m = await self._post_info(
                        session,
                        {
                            "type": "candleSnapshot",
                            "req": {
                                "coin": coin,
                                "interval": "15m",
                                "startTime": now_ms - 48 * 3600 * 1000,
                                "endTime": now_ms,
                            },
                        },
                    )
                    c15 = self._parse_candles(raw_15m)
                    if c15:
                        self.candles_15m[coin] = c15

                if fetch_1h_all or not self.candles_1h.get(coin):
                    raw_1h = await self._post_info(
                        session,
                        {
                            "type": "candleSnapshot",
                            "req": {
                                "coin": coin,
                                "interval": "1h",
                                "startTime": now_ms - 96 * 3600 * 1000,
                                "endTime": now_ms,
                            },
                        },
                    )
                    c1h = self._parse_candles(raw_1h)
                    if c1h:
                        self.candles_1h[coin] = c1h
            except Exception:
                pass

        # Fetch in polite batches of 4
        for i in range(0, len(self.active_coins), 4):
            batch = self.active_coins[i : i + 4]
            await asyncio.gather(*(_load_coin(c) for c in batch))
            await asyncio.sleep(0.15)

        if fetch_15m_all and self.candles_15m:
            self._last_15m_fetch_at = now
        if fetch_1h_all and self.candles_1h:
            self._last_1h_fetch_at = now

    async def fetch_l2_book(
        self,
        session: aiohttp.ClientSession,
        coin: str,
        max_age_sec: float = 2.0,
    ) -> Optional[Dict[str, Any]]:
        now = time.time()
        cached = self.l2_books.get(coin)
        if cached and (now - self._l2_fetched_at.get(coin, 0.0)) < max_age_sec:
            return cached
        try:
            book = await self._post_info(session, {"type": "l2Book", "coin": coin})
            if isinstance(book, dict) and book.get("levels"):
                self.l2_books[coin] = book
                self._l2_fetched_at[coin] = now
                return book
        except Exception:
            pass
        return cached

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
                async with websockets.connect(self.ws_url, ping_interval=20, ping_timeout=20) as ws:
                    await ws.send(json.dumps({"method": "subscribe", "subscription": {"type": "allMids"}}))
                    while self._running:
                        raw = await asyncio.wait_for(ws.recv(), timeout=30)
                        msg = json.loads(raw)
                        if msg.get("channel") == "allMids":
                            mids = msg.get("data", {}).get("mids", {})
                            now = time.time()
                            self.last_ws_msg_at = now
                            updated_mids: Dict[str, float] = {}
                            for coin in self.active_coins:
                                if coin in mids:
                                    px = float(mids[coin])
                                    if px > 0 and coin in self.markets:
                                        self.markets[coin]["mark_px"] = px
                                        self.markets[coin]["updated_at"] = now
                                        updated_mids[coin] = px
                                        for cmap in (self.candles_1m, self.candles_5m, self.candles_15m, self.candles_1h):
                                            bars = cmap.get(coin)
                                            if bars:
                                                bars[-1]["c"] = px
                                                bars[-1]["h"] = max(bars[-1]["h"], px)
                                                bars[-1]["l"] = min(bars[-1]["l"], px)
                            if updated_mids and self._mids_callbacks:
                                for cb in list(self._mids_callbacks):
                                    try:
                                        res = cb(updated_mids, now)
                                        if inspect.isawaitable(res):
                                            await res
                                    except Exception as cb_exc:
                                        print(f"[HyperliquidFeed] WS callback warning: {cb_exc}")
            except asyncio.CancelledError:
                break
            except Exception:
                await asyncio.sleep(3)
