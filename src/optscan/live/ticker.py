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
from datetime import UTC, datetime

from optscan.logging import get_logger
from optscan.market_calendar import SessionState, session_state
from optscan.providers.tick_sources import Tick, TickSource

log = get_logger("optscan.live.ticker")

#: Trades held for a browser that has stopped reading. Past this the oldest go, because
#: a tab that is behind wants the current price more than the ones it missed.
MAX_PENDING = 1000

#: Seconds the sockets stay up after the last subscriber leaves, so a page reload does
#: not cost a reconnect.
LINGER_SECONDS = 20.0

#: First and longest wait between reconnects.
BACKOFF_SECONDS = (2.0, 60.0)

#: How often an idle source looks for a reason to connect.
IDLE_CHECK_SECONDS = 1.0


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
        """Take one trade from any feed, unless a newer one has already been seen."""
        with self._lock:
            held = self._last.get(tick.symbol)
            if held is not None and tick.at < held.at:
                return
            self._last[tick.symbol] = tick
            for subscription in self._subscriptions:
                if tick.symbol in subscription.symbols:
                    subscription.offer(tick)

    def _wanted(self) -> frozenset[str]:
        with self._lock:
            return frozenset().union(*(sub.symbols for sub in self._subscriptions))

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
                source.run(self._wanted, self.accept, _Until(self._should_run))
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
