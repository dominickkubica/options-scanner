"""Bitcoin by the second, kept from Coinbase's public trades.

The page hears each trade straight from Coinbase itself. This is what it draws behind them:
Coinbase serves no candle under a minute, and its trades come a thousand at a time, which at
thirty a second is half a minute of chart for each request. So the server collects them from
the moment it starts, both forwards and back, and the page asks once for everything held.

Trades are numbered without gaps, so what is held is a run of numbers with two ends. Nothing
is served from outside that run, and a break in the socket is filled by number.

Prices only. Nothing here is stored or reaches a volatility.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

import httpx
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect as websocket_connect

from optscan.logging import get_logger
from optscan.providers.errors import ProviderError

log = get_logger("optscan.providers.coinbase")

SOCKET_URL = "wss://ws-feed.exchange.coinbase.com"
TRADES_URL = "https://api.exchange.coinbase.com/products/BTC-USD/trades"
CANDLES_URL = "https://api.exchange.coinbase.com/products/BTC-USD/candles"
#: The most Coinbase gives at once. More than the four hours anything here looks back.
CANDLES = 299

#: How far back the seconds go.
SPAN_SECONDS = 6 * 3600

#: The most trades one request answers with.
PAGE = 1000

#: Requests in flight and the least time between two. The limit is ten a second for this
#: whole address, and the page has its own to make.
WORKERS = 4
SPACING_SECONDS = 0.18

#: Trades missed in a break past which starting again is quicker than filling it.
MOST_MISSED = 60 * PAGE

#: The heartbeat comes every second, so this much silence is a dead connection.
SILENT_SECONDS = 5.0
RETRY_SECONDS = 2.0

#: Between looks for seconds old enough to forget.
TRIM_EVERY_SECONDS = 60.0

#: `[second, open, high, low, close, volume]`, oldest first.
Row = list[float]


class Trade:
    __slots__ = ("at", "id", "price", "size")

    def __init__(self, row: dict[str, Any]) -> None:
        self.id = int(row["trade_id"])
        self.price = float(row["price"])
        self.size = float(row["size"])
        self.at = datetime.fromisoformat(row["time"]).timestamp()


class Seconds:
    """One second candles built from numbered trades laid in any order."""

    def __init__(self) -> None:
        # second: [open, high, low, close, volume, first trade, last trade]
        self._held: dict[int, list[float]] = {}
        self._lock = threading.Lock()
        self.first: int | None = None
        self.last: int | None = None

    def lay(self, trades: Iterable[Trade]) -> None:
        """Add trades that follow on from either end of what is held."""
        with self._lock:
            for trade in trades:
                self._lay(trade)

    def _lay(self, trade: Trade) -> None:
        second = int(trade.at)
        bar = self._held.get(second)
        if bar is None:
            price = trade.price
            self._held[second] = [price, price, price, price, trade.size, trade.id, trade.id]
        else:
            bar[1] = max(bar[1], trade.price)
            bar[2] = min(bar[2], trade.price)
            bar[4] += trade.size
            if trade.id < bar[5]:
                bar[0], bar[5] = trade.price, trade.id
            if trade.id > bar[6]:
                bar[3], bar[6] = trade.price, trade.id
        self.first = trade.id if self.first is None else min(self.first, trade.id)
        self.last = trade.id if self.last is None else max(self.last, trade.id)

    def rows(self) -> tuple[list[Row], int | None, int | None]:
        """Every second something traded in, with the trades they start and end on."""
        with self._lock:
            rows = [[second, *bar[:5]] for second, bar in sorted(self._held.items())]
            return rows, self.first, self.last

    def span(self) -> int:
        with self._lock:
            return max(self._held) - min(self._held) if self._held else 0

    def trim(self, seconds: int) -> None:
        """Forget what is older than `seconds` before the newest."""
        with self._lock:
            if not self._held:
                return
            edge = max(self._held) - seconds
            for second in [second for second in self._held if second < edge]:
                del self._held[second]
            self.first = int(min(bar[5] for bar in self._held.values()))

    def clear(self) -> None:
        with self._lock:
            self._held.clear()
            self.first = self.last = None


class BitcoinMinutes:
    """The close of each minute: from live trades, and from candles for before them.

    Coinbase hands out candles up to five minutes old, so the last minutes are only ever
    taken from the trades. A minute's last trade is its close however late the trades began.
    """

    def __init__(self, seconds: Seconds, client: httpx.Client | None = None) -> None:
        self._seconds = seconds
        self._client = client or httpx.Client(timeout=4.0)
        self._older: dict[int, float] = {}

    def closes(self) -> dict[int, float]:
        """Keyed by the second each minute began, the running one included.

        Empty until a trade has been heard. Raises ProviderError.
        """
        rows, _, _ = self._seconds.rows()
        if not rows:
            return {}
        traded = {int(row[0]) // 60 * 60: float(row[4]) for row in rows}
        first = min(traded)
        if max(traded) - first < CANDLES * 60 and first - 60 not in self._older:
            self._older = self._before(first)
        return {**{at: close for at, close in self._older.items() if at < first}, **traded}

    def _before(self, first: int) -> dict[int, float]:
        span = {"granularity": 60, "start": first - CANDLES * 60, "end": first - 60}
        try:
            reply = self._client.get(CANDLES_URL, params=span)
            reply.raise_for_status()
            return {int(row[0]): float(row[4]) for row in reply.json()}
        except (httpx.HTTPError, ValueError, TypeError, IndexError) as error:
            raise ProviderError(f"Coinbase did not answer: {error}") from error


class BitcoinRecorder:
    """Keeps `Seconds` full: a socket for the trades now, requests for the ones before."""

    def __init__(
        self,
        get: Callable[..., Any] | None = None,
        connect: Callable[..., Any] = websocket_connect,
    ) -> None:
        self.seconds = Seconds()
        self._client = httpx.Client(timeout=10.0) if get is None else None
        self._get = get or self._client.get  # type: ignore[union-attr]
        self._connect = connect
        self._stop = threading.Event()
        self._pace = threading.Lock()
        self._next_at = 0.0
        self._era = 0

    def start(self) -> None:
        for job in (self._listen, self._reach_back):
            threading.Thread(target=job, daemon=True, name=f"bitcoin{job.__name__}").start()

    def stop(self) -> None:
        self._stop.set()

    def _page(self, start: int, end: int) -> list[Trade]:
        """Trades numbered from `start` up to but not including `end`, at most a page."""
        with self._pace:
            wait = self._next_at - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._next_at = time.monotonic() + SPACING_SECONDS
        response = self._get(TRADES_URL, params={"limit": PAGE, "after": end})
        response.raise_for_status()
        trades = [Trade(row) for row in response.json()]
        return [trade for trade in trades if start <= trade.id < end]

    def between(self, start: int, end: int) -> list[Trade]:
        """The same for any number of pages. Raises if one cannot be had."""
        edges = [(max(start, top - PAGE), top) for top in range(end, start, -PAGE)]
        with ThreadPoolExecutor(WORKERS) as pool:
            pages = list(pool.map(lambda edge: self._page(*edge), edges))
        return [trade for page in pages for trade in page]

    def take(self, trade: Trade) -> None:
        """Lay a trade from the socket, after any missed since the last."""
        last = self.seconds.last
        if last is not None:
            if trade.id <= last:
                return
            missed = trade.id - last - 1
            if missed > MOST_MISSED:
                self._restart()
            elif missed:
                try:
                    self.seconds.lay(self.between(last + 1, trade.id))
                except (httpx.HTTPError, ValueError, KeyError) as error:
                    log.warning("bitcoin trades missed", missed=missed, error=str(error))
                    self._restart()
        self.seconds.lay([trade])

    def _restart(self) -> None:
        self._era += 1
        self.seconds.clear()

    def _listen(self) -> None:
        while not self._stop.is_set():
            try:
                self._hear()
            except (OSError, WebSocketException, ValueError, KeyError) as error:
                log.warning("bitcoin feed dropped", error=str(error))
            self._stop.wait(RETRY_SECONDS)

    def _hear(self) -> None:
        with self._connect(SOCKET_URL, open_timeout=10.0) as socket:
            channels = ["matches", "heartbeat"]
            socket.send(
                json.dumps({"type": "subscribe", "product_ids": ["BTC-USD"], "channels": channels})
            )
            trimmed = time.monotonic()
            while not self._stop.is_set():
                message = json.loads(socket.recv(timeout=SILENT_SECONDS))
                if message.get("type") == "match":
                    self.take(Trade(message))
                if time.monotonic() - trimmed > TRIM_EVERY_SECONDS:
                    trimmed = time.monotonic()
                    self.seconds.trim(SPAN_SECONDS)

    def _reach_back(self) -> None:
        """Fill in from before the server started, nearest first, until the span is held."""
        while not self._stop.wait(0.2):
            first, era = self.seconds.first, self._era
            if first is None or self.seconds.span() >= SPAN_SECONDS - 120:
                continue
            try:
                older = self.between(first - PAGE * WORKERS, first)
            except (httpx.HTTPError, ValueError, KeyError) as error:
                log.warning("older bitcoin trades unavailable", error=str(error))
                self._stop.wait(10)
                continue
            if era == self._era:
                self.seconds.lay(older)
