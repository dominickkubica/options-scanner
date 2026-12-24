"""Live prices for Polymarket's bitcoin up or down rounds, from its public order book.

Read only. There is no account, key or order here, and nothing is stored. A round is named
by the second it starts, so the one being played is known without searching for it.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from optscan.providers.errors import ProviderError

EVENTS_URL = "https://gamma-api.polymarket.com/events"
BOOKS_URL = "https://clob.polymarket.com/books"

LENGTHS = {"5m": 300, "15m": 900, "1h": 3600}

#: One look at the books answers every page asking within this long.
KEEP_SECONDS = 0.7
#: The next round is looked up this long before it starts, so the change has no gap.
AHEAD_SECONDS = 20
#: Between tries for a round that was not found.
RETRY_SECONDS = 5.0
TIMEOUT_SECONDS = 4.0

Offers = list[tuple[float, float]]


@dataclass(frozen=True, slots=True)
class Market:
    up: str
    down: str
    fee_rate: float


@dataclass(frozen=True, slots=True)
class Side:
    bids: Offers
    asks: Offers

    @property
    def best_bid(self) -> float | None:
        return max((price for price, _ in self.bids), default=None)


@dataclass(frozen=True, slots=True)
class Round:
    length: str
    slug: str
    ends: int
    fee_rate: float
    up: Side
    down: Side


def _offers(rows: Any) -> Offers:
    return [(float(row["price"]), float(row["size"])) for row in rows or []]


class BitcoinRounds:
    """The rounds being played now, with their books."""

    def __init__(
        self, client: httpx.Client | None = None, clock: Callable[[], float] = time.time
    ) -> None:
        self._client = client or httpx.Client(timeout=TIMEOUT_SECONDS)
        self._clock = clock
        self._lock = threading.Lock()
        self._markets: dict[str, Market] = {}
        self._tried: dict[str, float] = {}
        self._held: tuple[float, list[Round]] | None = None

    def now(self) -> tuple[float, list[Round]]:
        """When the books were read, and each round with one. Raises ProviderError."""
        with self._lock:
            if self._held and 0 <= self._clock() - self._held[0] < KEEP_SECONDS:
                return self._held
            try:
                self._held = self._read()
            except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError) as error:
                raise ProviderError(f"Polymarket did not answer: {error}") from error
            return self._held

    def winner(self, slug: str) -> str | None:
        """Which side a round paid, or None until it has settled. Raises ProviderError."""
        try:
            reply = self._client.get(EVENTS_URL, params={"slug": slug})
            reply.raise_for_status()
            if not (found := reply.json()):
                return None
            market = found[0]["markets"][0]
            paid = dict(
                zip(
                    json.loads(market["outcomes"]),
                    map(float, json.loads(market["outcomePrices"])),
                    strict=True,
                )
            )
        except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError) as error:
            raise ProviderError(f"Polymarket did not answer: {error}") from error
        # Before it settles these are prices, which can sit very close to one.
        if not market.get("closed") or sorted(paid.values()) != [0, 1]:
            return None
        return "up" if paid["Up"] == 1 else "down"

    def _read(self) -> tuple[float, list[Round]]:
        now = self._clock()
        playing: list[tuple[str, str, int, Market]] = []
        wanted: set[str] = set()
        for length, seconds in LENGTHS.items():
            start = int(now // seconds) * seconds
            slug = f"btc-updown-{length}-{start}"
            wanted.add(slug)
            if market := self._market(slug, now):
                playing.append((length, slug, start + seconds, market))
            if start + seconds - now < AHEAD_SECONDS:
                following = f"btc-updown-{length}-{start + seconds}"
                wanted.add(following)
                self._market(following, now)
        self._markets = {slug: held for slug, held in self._markets.items() if slug in wanted}
        self._tried = {slug: at for slug, at in self._tried.items() if slug in wanted}
        if not playing:
            return now, []

        tokens = [token for *_, market in playing for token in (market.up, market.down)]
        reply = self._client.post(BOOKS_URL, json=[{"token_id": token} for token in tokens])
        reply.raise_for_status()
        sides = {
            book["asset_id"]: Side(_offers(book["bids"]), _offers(book["asks"]))
            for book in reply.json()
        }
        nothing = Side([], [])
        return self._clock(), [
            Round(
                length,
                slug,
                ends,
                market.fee_rate,
                sides.get(market.up, nothing),
                sides.get(market.down, nothing),
            )
            for length, slug, ends, market in playing
        ]

    def _market(self, slug: str, now: float) -> Market | None:
        if held := self._markets.get(slug):
            return held
        if now - self._tried.get(slug, 0.0) < RETRY_SECONDS:
            return None
        self._tried[slug] = now
        reply = self._client.get(EVENTS_URL, params={"slug": slug})
        reply.raise_for_status()
        if not (found := reply.json()):
            return None
        market = found[0]["markets"][0]
        tokens = dict(
            zip(json.loads(market["outcomes"]), json.loads(market["clobTokenIds"]), strict=True)
        )
        # Without a stated fee the light would call a price cheaper than it is.
        rate = float(market["feeSchedule"]["rate"])
        self._markets[slug] = Market(tokens["Up"], tokens["Down"], rate)
        return self._markets[slug]
