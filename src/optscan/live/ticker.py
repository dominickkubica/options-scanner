"""Fan the push feeds out to open browsers.

One socket per vendor for the whole process, however many tabs are open: Alpaca's free
plan allows a single connection, so a socket per tab would have the second tab evict the
first. Sockets open with the first subscriber and close a little after the last one
leaves. Nothing connects while the market is closed.

This is not the option chain feed in `hub.py`. That one polls, solves and versions whole
chains. This one forwards last trades and keeps nothing but the newest per symbol.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime

from optscan.logging import get_logger
from optscan.market_calendar import SessionState, session_state
from optscan.providers.tick_sources import STAND_INS, QuotePoll, Tick, TickSource

log = get_logger("optscan.live.ticker")

#: Trades held for a browser that has stopped reading. Past this the oldest go, because
#: a tab that is behind wants the current price more than the ones it missed.
MAX_PENDING = 1000

#: Seconds the sockets stay up after the last subscriber leaves, so a page reload does
#: not cost a reconnect.
LINGER_SECONDS = 20.0

#: First and longest wait between reconnects.
BACKOFF_SECONDS = (0.5, 15.0)

#: How often an idle source looks for a reason to connect.
IDLE_CHECK_SECONDS = 1.0


#: How fresh a trade must be to anchor an estimate, and how far a contract may sit from the
#: stock it is named after before it is taken for something else entirely.
ANCHOR_SECONDS = 15.0
SAME_THING = 0.03

#: The source an estimate carries, which is how everything downstream tells it from a trade.
ESTIMATE = "estimate"

#: Which feed's estimate is shown when several have one, best first, and how long a better
#: one may be silent before the next takes over.
ESTIMATE_ORDER = ("index", "hyperliquid", "okx")
TAKEOVER_SECONDS = 30.0

#: How old the last trade must be before an estimate is closer to the truth than it is.
#: Measured separately for the index, which is why its wait is so much shorter.
ESTIMATE_WAIT_SECONDS = {"index": 5.0}
DEFAULT_WAIT_SECONDS = 60.0

#: How far behind the newest trade another may arrive and still be worth sending. Yahoo runs
#: a second or two behind IEX, and a one second candle needs both.
LATE_SECONDS = 15.0

#: The trades remembered for each symbol, so a second by second chart opens with a past.
TAPE_SECONDS = 3600.0
TAPE_KEPT = 40_000

#: Midpoints kept per feed, to find the one that was true when a trade happened.
MIDS_KEPT = 120


def estimate_wait(source: str) -> float:
    return ESTIMATE_WAIT_SECONDS.get(source.removeprefix(f"{ESTIMATE} "), DEFAULT_WAIT_SECONDS)


class TickSubscription:
    """One browser's symbols, and the trades it has not been sent yet."""

    def __init__(self, symbols: frozenset[str]) -> None:
        self.symbols = symbols
        self._pending: deque[Tick] = deque(maxlen=MAX_PENDING)
        self._ready = threading.Event()

    def offer(self, tick: Tick) -> None:
        self._pending.append(tick)
        self._ready.set()

    def take(self, timeout: float) -> list[Tick]:
        """Everything waiting, blocking up to `timeout` for the first one."""
        self._ready.wait(timeout)
        self._ready.clear()
        out: list[Tick] = []
        while self._pending:
            out.append(self._pending.popleft())
        return out


class TickHub:
    def __init__(
        self,
        sources: Callable[[], Sequence[TickSource]],
        *,
        max_symbols: int,
        market: Callable[[], SessionState] | None = None,
    ) -> None:
        self._sources = sources
        self._max_symbols = max_symbols
        self._market = market or (lambda: session_state(datetime.now(UTC)))
        self._lock = threading.Lock()
        self._subscriptions: list[TickSubscription] = []
        self._last: dict[str, Tick] = {}
        #: Per symbol, every trade heard as (time, price), in the order they arrived.
        self._tape: dict[str, deque[tuple[float, float]]] = {}
        #: When each symbol was last heard about, on this machine's clock.
        self._heard: dict[str, float] = {}
        #: Per symbol and feed: recent (time, midpoint) pairs, when the feed last spoke, and
        #: the (trade, midpoint) pair that was true at the same moment.
        self._mids: dict[tuple[str, str], deque[tuple[float, float]]] = {}
        self._mid_heard: dict[tuple[str, str], float] = {}
        self._anchors: dict[tuple[str, str], tuple[float, float]] = {}
        self._empty_since: float | None = None
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    @property
    def market(self) -> SessionState:
        return self._market()

    def subscribe(self, symbols: Sequence[str]) -> TickSubscription:
        """Follow these symbols. Raises ValueError past the free plan's ceiling."""
        asked = frozenset(symbol.strip().upper() for symbol in symbols if symbol.strip())
        if not asked:
            raise ValueError("No symbols were given.")
        subscription = TickSubscription(asked)
        with self._lock:
            following = asked.union(*(sub.symbols for sub in self._subscriptions))
            if len(following) > self._max_symbols:
                raise ValueError(
                    f"{len(following)} symbols is more than the {self._max_symbols} the "
                    "free live feed follows at once."
                )
            self._subscriptions.append(subscription)
            self._empty_since = None
            if not self._threads:
                self._start()
            # What is already known, so a second tab does not open on nothing.
            for symbol in asked & self._last.keys():
                subscription.offer(self._last[symbol])
        return subscription

    def release(self, subscription: TickSubscription) -> None:
        with self._lock:
            if subscription in self._subscriptions:
                self._subscriptions.remove(subscription)
            if not self._subscriptions:
                self._empty_since = time.monotonic()

    def stop(self) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=3.0)
        self._threads = []

    def accept(self, tick: Tick) -> None:
        """Take one trade from any feed. Only a newer one becomes the last price."""
        with self._lock:
            self._heard[tick.symbol] = time.monotonic()
            held = self._last.get(tick.symbol)
            if held is not None and tick.at < held.at:
                if held.at - tick.at > LATE_SECONDS:
                    return
                tick = replace(tick, late=True)
            else:
                self._last[tick.symbol] = tick
                self._anchor(tick)
            self._tape.setdefault(tick.symbol, deque(maxlen=TAPE_KEPT)).append(
                (tick.at, tick.price)
            )
            for subscription in self._subscriptions:
                if tick.symbol in subscription.symbols:
                    subscription.offer(tick)

    def tape(self, symbol: str, seconds: float = TAPE_SECONDS) -> list[tuple[float, float]]:
        """The trades heard in a symbol over the last `seconds`, oldest first."""
        since = time.time() - seconds
        with self._lock:
            held = list(self._tape.get(symbol, ()))
        return sorted((row for row in held if row[0] >= since), key=lambda row: row[0])

    def _anchor(self, trade: Tick) -> None:
        fresh = time.time() - trade.at <= ANCHOR_SECONDS
        for source in ESTIMATE_ORDER:
            key = (trade.symbol, source)
            mids = self._mids.get(key)
            if not mids:
                continue
            # The midpoint when the trade happened, not when word of it arrived: a feed that
            # is two seconds behind would otherwise borrow two seconds of the wrong move.
            mid = next((price for at, price in reversed(mids) if at <= trade.at), None)
            if mid is None:
                # Nothing was held that far back. The first one after will do for a trade
                # that has only just happened, and for an older one nothing will.
                if not fresh:
                    continue
                mid = mids[0][1]
            other_units = trade.symbol in STAND_INS and source != "okx"
            if not other_units and abs(mid / trade.price - 1) > SAME_THING:
                self._anchors.pop(key, None)
                continue
            self._anchors[key] = (trade.price, mid)

    def estimate(self, mid: Tick) -> None:
        """Move the last trade by as much as the thing tracking it has moved since.

        Only the move is borrowed. A contract's own level carries a premium, and for a fund
        it is an index in different units.
        """
        key = (mid.symbol, mid.source)
        with self._lock:
            now = time.monotonic()
            self._mids.setdefault(key, deque(maxlen=MIDS_KEPT)).append((mid.at, mid.price))
            self._mid_heard[key] = now
            if key not in self._anchors and mid.symbol in self._last:
                self._anchor(self._last[mid.symbol])
            anchor = self._anchors.get(key)
            better = ESTIMATE_ORDER[: ESTIMATE_ORDER.index(mid.source)]
            if anchor is None or any(
                (mid.symbol, source) in self._anchors
                and now - self._mid_heard[(mid.symbol, source)] < TAKEOVER_SECONDS
                for source in better
            ):
                return
            price, then = anchor
            source = f"{ESTIMATE} {mid.source}"
            guess = Tick(mid.symbol, round(price * mid.price / then, 4), mid.at, source)
            for subscription in self._subscriptions:
                if mid.symbol in subscription.symbols:
                    subscription.offer(guess)

    def _wanted(self) -> frozenset[str]:
        with self._lock:
            return frozenset().union(*(sub.symbols for sub in self._subscriptions))

    def quiet(self, seconds: float) -> frozenset[str]:
        """The followed symbols no feed has mentioned for this long."""
        now = time.monotonic()
        return frozenset(
            symbol
            for symbol in self._wanted()
            if now - self._heard.get(symbol, float("-inf")) >= seconds
        )

    def _start(self) -> None:
        for source in self._sources():
            thread = threading.Thread(
                target=self._supervise, args=(source,), name=f"ticks-{source.name}", daemon=True
            )
            self._threads.append(thread)
            thread.start()

    def _should_run(self) -> bool:
        if self._stop.is_set() or self._market() is SessionState.CLOSED:
            return False
        with self._lock:
            if self._subscriptions:
                return True
            idle = self._empty_since
        return idle is not None and time.monotonic() - idle < LINGER_SECONDS

    def _supervise(self, source: TickSource) -> None:
        """Keep one source connected while somebody is watching an open market."""
        wait, longest = BACKOFF_SECONDS
        while not self._stop.is_set():
            if not (self._should_run() and self._wanted()):
                self._stop.wait(IDLE_CHECK_SECONDS)
                continue
            began = time.monotonic()
            try:
                until = _Until(self._should_run)
                if isinstance(source, QuotePoll):
                    source.run(self._wanted, self.accept, until, self.quiet)
                else:
                    take = self.estimate if source.estimates else self.accept
                    source.run(self._wanted, take, until)
                wait = BACKOFF_SECONDS[0]
            except Exception as error:  # a feed must never take the server with it
                # The type, not the message: a handshake error can quote its request.
                log.warning("tick feed dropped", feed=source.name, error=type(error).__name__)
                if time.monotonic() - began > longest:
                    wait = BACKOFF_SECONDS[0]
                self._stop.wait(wait)
                wait = min(wait * 2, longest)


class _Until(threading.Event):
    """An Event that reads as set once a condition stops holding."""

    def __init__(self, holds: Callable[[], bool]) -> None:
        super().__init__()
        self._holds = holds

    def is_set(self) -> bool:
        return not self._holds()
