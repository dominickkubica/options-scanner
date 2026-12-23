"""Free push feeds of last trades: Yahoo's streamer and Alpaca's IEX socket.

Measured together on 2026-12-23 at 14:52 New York, 42 seconds, updates per symbol:

    feed     QQQ  SPY  AAPL  NVDA  TJX   O   GLD  IWM    lag, median
    yahoo     40   36    38    41   25   21    22   26    1.6s to 8.6s
    iex        4    8    17    50    0    1     1    5    0.45s

Neither is enough alone. Yahoo covers the whole market, including names IEX does not
trade for minutes at a time, and stamps to the second. IEX is one exchange and nearly
immediate. Both are read and the newer trade wins, which is the rule the polled quotes
already follow. Yahoo's streamer is unofficial, so it is also the one that may vanish
without notice, and then IEX still moves the liquid names.

These carry prices only. Nothing here is stored or reaches a volatility.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from google.protobuf.message import DecodeError
from websockets.sync.client import connect as websocket_connect

from optscan.config import Settings

#: Seconds one read waits before checking for a stop or a changed symbol list.
READ_SECONDS = 1.0

#: Seconds to allow for the handshake.
OPEN_SECONDS = 10.0

YAHOO_URL = "wss://streamer.finance.yahoo.com/?version=2"
ALPACA_IEX_URL = "wss://stream.data.alpaca.markets/v2/iex"

#: The socket library logs whole frames at debug, and one of ours carries the Alpaca
#: secret. It gets a logger that cannot go that low whatever the app's level is.
_quiet = logging.getLogger("optscan.ticks.socket")
_quiet.setLevel(logging.WARNING)


@dataclass(frozen=True, slots=True)
class Tick:
    """One trade. `at` is the trade's own time in epoch seconds, not when it arrived."""

    symbol: str
    price: float
    at: float
    source: str
    #: Whole market volume so far today, where the feed knows it. IEX does not.
    day_volume: int | None = None


class TickSourceError(Exception):
    """The feed refused or ended. The hub waits and tries again."""


class TickSource(ABC):
    """One socket. `run` blocks until stopped, or raises when the connection is lost."""

    name: str
    url: str

    def __init__(self, connect: Callable[..., Any] = websocket_connect) -> None:
        self._connect = connect

    def run(
        self,
        wanted: Callable[[], frozenset[str]],
        emit: Callable[[Tick], None],
        stop: threading.Event,
    ) -> None:
        with self._connect(self.url, open_timeout=OPEN_SECONDS, logger=_quiet) as socket:
            self.greet(socket)
            following: frozenset[str] = frozenset()
            while not stop.is_set():
                target = wanted()
                if target != following:
                    self.follow(socket, sorted(target - following), sorted(following - target))
                    following = target
                try:
                    raw = socket.recv(timeout=READ_SECONDS)
                except TimeoutError:
                    continue
                for tick in self.parse(raw):
                    emit(tick)

    def greet(self, socket: Any) -> None:  # noqa: B027  (most feeds need nothing)
        """Whatever the feed needs before it accepts a subscription."""

    @abstractmethod
    def follow(self, socket: Any, add: list[str], drop: list[str]) -> None: ...

    @abstractmethod
    def parse(self, raw: str | bytes) -> Iterable[Tick]: ...


class YahooTicks(TickSource):
    name = "yahoo"
    url = YAHOO_URL

    def follow(self, socket: Any, add: list[str], drop: list[str]) -> None:
        if add:
            socket.send(json.dumps({"subscribe": add}))
        if drop:
            socket.send(json.dumps({"unsubscribe": drop}))

    def parse(self, raw: str | bytes) -> Iterable[Tick]:
        # Imported here so a yfinance release that moves this module costs one feed
        # rather than the whole server.
        from yfinance.pricing_pb2 import PricingData  # noqa: PLC0415

        try:
            message = PricingData()
            message.ParseFromString(base64.b64decode(json.loads(raw)["message"]))
        except (KeyError, TypeError, ValueError, binascii.Error, DecodeError):
            return
        if message.id and message.price > 0 and message.time > 0:
            yield Tick(
                symbol=message.id.upper(),
                # Sent as a 32 bit float, so 342.52 arrives as 342.5199890136719.
                price=round(message.price, 4),
                at=message.time / 1000,
                source=self.name,
                day_volume=int(message.day_volume) or None,
            )


class AlpacaIexTicks(TickSource):
    name = "iex"
    url = ALPACA_IEX_URL

    def __init__(self, settings: Settings, connect: Callable[..., Any] = websocket_connect) -> None:
        super().__init__(connect)
        self._settings = settings

    def greet(self, socket: Any) -> None:
        key, secret = self._settings.alpaca_key_id, self._settings.alpaca_secret_key
        if key is None or secret is None:
            raise TickSourceError("alpaca credentials are not set")
        socket.recv(timeout=OPEN_SECONDS)
        socket.send(
            json.dumps(
                {
                    "action": "auth",
                    "key": key.get_secret_value(),
                    "secret": secret.get_secret_value(),
                }
            )
        )
        reply = json.loads(socket.recv(timeout=OPEN_SECONDS))
        if not any(row.get("msg") == "authenticated" for row in reply):
            # The code only. 406 means another connection already holds the one the free
            # plan allows.
            codes = [row.get("code") for row in reply]
            raise TickSourceError(f"alpaca refused the stream: {codes}")

    def follow(self, socket: Any, add: list[str], drop: list[str]) -> None:
        if add:
            socket.send(json.dumps({"action": "subscribe", "trades": add}))
        if drop:
            socket.send(json.dumps({"action": "unsubscribe", "trades": drop}))

    def parse(self, raw: str | bytes) -> Iterable[Tick]:
        try:
            rows = json.loads(raw)
        except ValueError:
            return
        for row in rows:
            if row.get("T") == "error":
                raise TickSourceError(f"alpaca stream error {row.get('code')}")
            if row.get("T") != "t":
                continue
            at = _epoch(row.get("t"))
            price = row.get("p")
            if at is not None and price and price > 0:
                yield Tick(symbol=row["S"], price=float(price), at=at, source=self.name)


def _epoch(stamp: str | None) -> float | None:
    """An RFC 3339 time with nanoseconds. Python reads six fractional digits, not nine."""
    if not stamp:
        return None
    head, _, fraction = stamp.rstrip("Z").partition(".")
    try:
        moment = datetime.fromisoformat(f"{head}+00:00").timestamp()
        return moment + (float(f"0.{fraction}") if fraction else 0.0)
    except ValueError:
        return None


def tick_sources(settings: Settings) -> list[TickSource]:
    """Every push feed this install can use."""
    sources: list[TickSource] = [YahooTicks()]
    if settings.alpaca_credentials_set:
        sources.append(AlpacaIexTicks(settings))
    return sources
