"""Free feeds of last trades: Yahoo's streamer, Alpaca's IEX socket, and a polled backstop.

Measured together on 2026-12-23 at 14:52 New York, 42 seconds, updates per symbol:

    feed     QQQ  SPY  AAPL  NVDA  TJX   O   GLD  IWM    lag, median
    yahoo     40   36    38    41   25   21    22   26    1.6s to 8.6s
    iex        4    8    17    50    0    1     1    5    0.45s

Neither is enough alone. Yahoo covers the whole market, including names IEX does not
trade for minutes at a time, and stamps to the second. IEX is one exchange and nearly
immediate. Both are read and the newer trade wins, which is the rule the polled quotes
already follow. Yahoo's streamer is unofficial, so it is also the one that may vanish
without notice, and then IEX still moves the liquid names.

After hours both go quiet: on the same day at 17:15, IEX had closed and Yahoo sent QQQ one
update in 40 seconds. `QuotePoll` asks about whatever has gone quiet. It cannot invent a
trade, so a price that has stopped then means nothing free has seen one.

These carry prices only. Nothing here is stored or reaches a volatility.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from google.protobuf.message import DecodeError
from websockets.sync.client import connect as websocket_connect

from optscan.config import Settings
from optscan.market_calendar import SessionState, session_state
from optscan.models import LiveQuote
from optscan.providers.yfinance_provider import YFinanceProvider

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
    #: Arrived after a newer trade in the same symbol. It belongs to an earlier candle and
    #: is never the current price.
    late: bool = False


#: How long a feed may say nothing during market hours before its connection is replaced.
#: A socket can stay open and stop delivering, and nothing else would ever notice.
SILENT_SECONDS = 15.0

#: How often the backup quote is asked for, in and out of market hours, and how long a
#: symbol goes without news before it is asked about at all.
POLL_SECONDS = 2.0
POLL_QUIET_SECONDS = 3.0


class TickSourceError(Exception):
    """The feed refused or ended. The hub waits and tries again."""


class TickSource(ABC):
    """One socket. `run` blocks until stopped, or raises when the connection is lost."""

    name: str
    url: str
    #: Seconds of silence that mean the connection is dead, or None where a quiet feed is
    #: normal: one exchange can go a long time without a trade in the names followed.
    silent_after: float | None = None
    #: True for a feed of something that tracks the stock, whose prices are never trades.
    estimates = False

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
            heard = time.monotonic()
            while not stop.is_set():
                target = wanted()
                if target != following:
                    self.follow(socket, sorted(target - following), sorted(following - target))
                    following = target
                try:
                    raw = socket.recv(timeout=READ_SECONDS)
                except TimeoutError:
                    quiet = time.monotonic() - heard
                    if self.silent_after is not None and quiet > self.silent_after and trading():
                        raise TickSourceError(f"nothing received for {quiet:.0f}s") from None
                    continue
                heard = time.monotonic()
                for tick in self.parse(raw):
                    emit(tick)

    def greet(self, socket: Any) -> None:  # noqa: B027  (most feeds need nothing)
        """Whatever the feed needs before it accepts a subscription."""

    @abstractmethod
    def follow(self, socket: Any, add: list[str], drop: list[str]) -> None: ...

    @abstractmethod
    def parse(self, raw: str | bytes) -> Iterable[Tick]: ...


def trading() -> bool:
    return session_state(datetime.now(UTC)) is SessionState.OPEN


class YahooTicks(TickSource):
    name = "yahoo"
    url = YAHOO_URL
    silent_after = SILENT_SECONDS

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


class QuotePoll(TickSource):
    """Asks for the last trade of any symbol the sockets have gone quiet on.

    The backstop. While the sockets deliver it sends nothing. When one stalls, drops, or
    simply has no trade to report, a price is still at most a few seconds old. One request
    covers every quiet symbol.
    """

    name = "yahoo quote"

    def __init__(self, quotes: Callable[[list[str]], dict[str, LiveQuote]]) -> None:
        super().__init__()
        self._quotes = quotes

    def run(
        self,
        wanted: Callable[[], frozenset[str]],
        emit: Callable[[Tick], None],
        stop: threading.Event,
        quiet: Callable[[float], frozenset[str]] | None = None,
    ) -> None:
        seen: dict[str, tuple[float, float]] = {}
        while not stop.is_set():
            asked = sorted(quiet(POLL_QUIET_SECONDS) if quiet else wanted())
            for symbol, quote in (self._quotes(asked) if asked else {}).items():
                price, when = (
                    (quote.extended, quote.extended_at)
                    if quote.extended is not None
                    else (quote.last, quote.as_of)
                )
                if price is None or when is None:
                    continue
                trade = (price, when.timestamp())
                # The same trade as last time is not news, and must not look like it.
                if seen.get(symbol) != trade:
                    seen[symbol] = trade
                    emit(Tick(symbol, price, trade[1], self.name, quote.volume))
            # Outside market hours trades are minutes apart, so asking as often buys nothing.
            time.sleep(POLL_SECONDS if trading() else POLL_SECONDS * 2)

    def follow(self, socket: Any, add: list[str], drop: list[str]) -> None:
        raise NotImplementedError

    def parse(self, raw: str | bytes) -> Iterable[Tick]:
        raise NotImplementedError


#: Funds followed through the contract on what they hold. Hyperliquid lists no QQQ.
STAND_INS = {"QQQ": "XYZ100", "SPY": "SP500", "GLD": "GOLD"}

#: Names on that venue that are a commodity there and a company on the stock market.
NOT_THE_STOCK = frozenset({"CL", "GOLD", "SILVER", "COPPER", "HO", "EUR", "GBP", "JPY"})


class PerpMids(TickSource):
    """Mid prices of the contracts that track a stock, from Hyperliquid's public feed.

    **Not trades in the stock.** They trade around the clock, so they say roughly where a
    stock would be when nothing has printed in it for a while. The hub turns them into an
    estimate anchored on the last real trade, and keeps that apart from every real price.

    The midpoint and not the last trade: trades bounce between bid and ask, which looks
    like a price moving every second and is not one.
    """

    name = "hyperliquid"
    estimates = True
    url = "wss://api.hyperliquid.xyz/ws"
    INFO_URL = "https://api.hyperliquid.xyz/info"

    def __init__(
        self,
        connect: Callable[..., Any] = websocket_connect,
        listed: Callable[[], frozenset[str]] | None = None,
    ) -> None:
        super().__init__(connect)
        self._listed = listed or self._fetch_listed
        self._names: frozenset[str] = frozenset()

    def _fetch_listed(self) -> frozenset[str]:
        reply = httpx.post(self.INFO_URL, json={"type": "meta", "dex": "xyz"}, timeout=OPEN_SECONDS)
        reply.raise_for_status()
        return frozenset(
            row["name"].removeprefix("xyz:")
            for row in reply.json()["universe"]
            if not row.get("isDelisted")
        )

    def greet(self, socket: Any) -> None:
        self._names = self._listed()

    def contract(self, symbol: str) -> str | None:
        name = STAND_INS.get(symbol) or (None if symbol in NOT_THE_STOCK else symbol)
        return f"xyz:{name}" if name in self._names else None

    def follow(self, socket: Any, add: list[str], drop: list[str]) -> None:
        for method, symbols in (("subscribe", add), ("unsubscribe", drop)):
            for coin in filter(None, map(self.contract, symbols)):
                wanted = {"type": "bbo", "coin": coin}
                socket.send(json.dumps({"method": method, "subscription": wanted}))

    def parse(self, raw: str | bytes) -> Iterable[Tick]:
        try:
            message = json.loads(raw)
            if message.get("channel") != "bbo":
                return
            data = message["data"]
            bid, ask = (float(side["px"]) for side in data["bbo"])
        except (KeyError, TypeError, ValueError):
            return
        name = data["coin"].removeprefix("xyz:")
        symbol = next((held for held, stand_in in STAND_INS.items() if stand_in == name), name)
        yield Tick(symbol, (bid + ask) / 2, data["time"] / 1000, self.name)


class OkxMarks(TickSource):
    """Mark prices of OKX's stock contracts, by push.

    A second venue, so one of them going down does not take the estimates with it, and the
    only one here that lists IWM. A name that belongs to something else on this venue (its O
    is not Realty Income) sits far from the stock's price, and the hub drops it for that.
    """

    name = "okx"
    url = "wss://ws.okx.com/ws/v5/public"
    estimates = True
    INFO_URL = "https://www.okx.com/api/v5/public/instruments"
    #: It pushes five a second for each contract, which is more than anybody can read.
    EVERY_SECONDS = 1.0

    def __init__(
        self,
        connect: Callable[..., Any] = websocket_connect,
        listed: Callable[[], frozenset[str]] | None = None,
    ) -> None:
        super().__init__(connect)
        self._listed = listed or self._fetch_listed
        self._names: frozenset[str] = frozenset()
        self._sent: dict[str, float] = {}

    def _fetch_listed(self) -> frozenset[str]:
        reply = httpx.get(self.INFO_URL, params={"instType": "SWAP"}, timeout=OPEN_SECONDS)
        reply.raise_for_status()
        return frozenset(row["instId"] for row in reply.json()["data"])

    def greet(self, socket: Any) -> None:
        self._names = self._listed()

    def follow(self, socket: Any, add: list[str], drop: list[str]) -> None:
        for op, symbols in (("subscribe", add), ("unsubscribe", drop)):
            contracts = [f"{s}-USDT-SWAP" for s in symbols if f"{s}-USDT-SWAP" in self._names]
            if contracts:
                args = [{"channel": "mark-price", "instId": name} for name in contracts]
                socket.send(json.dumps({"op": op, "args": args}))

    def parse(self, raw: str | bytes) -> Iterable[Tick]:
        try:
            rows = json.loads(raw).get("data", [])
            for row in rows:
                symbol = row["instId"].removesuffix("-USDT-SWAP")
                at = int(row["ts"]) / 1000
                if at - self._sent.get(symbol, 0.0) >= self.EVERY_SECONDS:
                    self._sent[symbol] = at
                    yield Tick(symbol, float(row["markPx"]), at, self.name)
        except (AttributeError, KeyError, TypeError, ValueError):
            return


#: Funds with an index, or a metal, that prints every second of the regular session.
INDEXES = {"QQQ": "equity:usa100", "SPY": "equity:usa500", "GLD": "commodity:gold"}


class IndexPrices(TickSource):
    """The index a fund holds, once a second, from Polymarket US's public price history.

    Regular session only, which is when the index is published. No account or key. Measured
    against consolidated trades it beats the last trade once that is five seconds old, but
    only while the feed runs within about two seconds of now, so a late price is dropped.
    """

    name = "index"
    url = "https://gateway.polymarket.us/v1/asset-prices/history"
    estimates = True
    EVERY_SECONDS = 1.0
    LATE_SECONDS = 3.0
    LOOK_BACK_SECONDS = 10

    def __init__(self, get: Callable[..., Any] = httpx.get) -> None:
        super().__init__()
        self._get = get

    def run(
        self,
        wanted: Callable[[], frozenset[str]],
        emit: Callable[[Tick], None],
        stop: threading.Event,
    ) -> None:
        sent: dict[str, float] = {}
        while not stop.is_set():
            asked = {INDEXES[s].split(":")[1]: s for s in sorted(wanted() & INDEXES.keys())}
            if asked and trading():
                for tick in self._read(asked):
                    late = time.time() - tick.at > self.LATE_SECONDS
                    if tick.at > sent.get(tick.symbol, 0.0) and not late:
                        sent[tick.symbol] = tick.at
                        emit(tick)
            time.sleep(self.EVERY_SECONDS)

    def _read(self, asked: dict[str, str]) -> list[Tick]:
        reply = self._get(
            self.url,
            params={
                "assets": [INDEXES[symbol] for symbol in asked.values()],
                "from": int(time.time()) - self.LOOK_BACK_SECONDS,
                "to": 0,
                "bucket": "ASSET_PRICE_BUCKET_1S",
            },
            timeout=OPEN_SECONDS,
        )
        reply.raise_for_status()
        return [
            Tick(
                asked[row["asset"]["symbol"]], float(bar["close"]), int(bar["timestamp"]), self.name
            )
            for row in reply.json()["series"]
            for bar in row["candles"]
            # A second nothing was published for repeats the last price under a new time.
            if bar.get("tickCount")
        ]

    def follow(self, socket: Any, add: list[str], drop: list[str]) -> None:
        raise NotImplementedError

    def parse(self, raw: str | bytes) -> Iterable[Tick]:
        raise NotImplementedError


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
    sources.append(QuotePoll(YFinanceProvider().get_live_quotes))
    if settings.tick_estimates_enabled:
        sources.extend((IndexPrices(), PerpMids(), OkxMarks()))
    return sources
