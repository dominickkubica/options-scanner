"""Watch for the big run rule and follow it on paper for as long as the server is up.

Each round is judged once, as it opens, on finished minutes only. The bet goes in five
seconds later at the asking price, which is when the study bought. A round that opened
while the server was off is not filled in afterwards: its asking price is gone.

It places no orders and has no way to.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from optscan.analytics.big_run import MINUTE, RULE, Run, measure
from optscan.analytics.price_light import average_price
from optscan.logging import get_logger
from optscan.providers.errors import ProviderError
from optscan.providers.polymarket import Round
from optscan.storage import bets, db
from optscan.storage.bets import PaperBet

log = get_logger(__name__)

LENGTH = "5m"
SECONDS = 300
STAKE = 10.0

#: The study bought 5 to 20 seconds into the round.
JUDGE_AFTER = 0.7
BUY_AFTER = 5.0
BUY_BEFORE = 20.0
CHEAPEST, DEAREST = 0.02, 0.98

#: For a trigger that never saw its round, where the fee was not read.
USUAL_FEE = 0.05

#: Between readings of the run while nothing is due, and between asks for a result.
READ_EVERY = 5.0
SETTLE_EVERY = 15.0
TICK_SECONDS = 0.5


class Rounds(Protocol):
    def now(self) -> tuple[float, list[Round]]: ...

    def winner(self, slug: str) -> str | None: ...


@dataclass(frozen=True, slots=True)
class Reading:
    at: float
    run: Run


@dataclass(frozen=True, slots=True)
class Signal:
    opens: int
    run: Run
    side: str


class BigRunWatcher:
    def __init__(
        self,
        path: Path,
        closes: Callable[[], Mapping[int, float]],
        rounds: Rounds,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._path = path
        self._closes = closes
        self._rounds = rounds
        self._clock = clock
        self._stop = threading.Event()
        self._judged = 0
        self._read_at = 0.0
        self._settled_at = 0.0
        #: The run as it stands, and the round it triggered on if that is being played.
        self.reading: Reading | None = None
        self.signal: Signal | None = None
        self._due: Signal | None = None

    def start(self) -> None:
        threading.Thread(target=self._watch, daemon=True, name="big-run").start()

    def stop(self) -> None:
        self._stop.set()

    def _watch(self) -> None:
        while not self._stop.wait(TICK_SECONDS):
            try:
                self.step()
            except (ProviderError, sqlite3.Error, OSError) as error:
                log.warning("big run watch", error=str(error))
                self._stop.wait(1)

    def step(self) -> None:
        """Do whatever is due now. Safe to call at any moment."""
        now = self._clock()
        opens = int(now // SECONDS) * SECONDS
        into = now - opens
        if self.signal and self.signal.opens != opens:
            self.signal = None
        if self._due and now - self._due.opens > BUY_BEFORE:
            # Kept with no price, so a trigger nobody could bet is counted and not lost.
            missed, self._due = self._due, None
            self._write(missed, now, None, USUAL_FEE)

        if self._judged != opens and into >= JUDGE_AFTER:
            self._judge(opens, late=into > BUY_BEFORE)
        elif self._due and into >= BUY_AFTER:
            self._bet(self._due, now)
            self._due = None
        elif now - self._settled_at >= SETTLE_EVERY:
            self._settled_at = now
            self._settle(now)
        elif now - self._read_at >= READ_EVERY:
            self._read(now)

    def _judge(self, opens: int, *, late: bool) -> None:
        if late:
            self._judged = opens
            log.warning("round not judged, its prices came too late", opens=opens)
            return
        # Not marked as judged until there is an answer, so a slow reply is asked again. A
        # trade inside the round is the proof that the minute before it is complete.
        closes = self._closes()
        run = measure(closes, opens) if opens in closes else None
        if run is None:
            return
        self._judged = opens
        if run.side:
            self.signal = self._due = Signal(opens, run, run.side)
            log.info("big run", side=run.side, move=round(run.dollars), needed=round(run.needs))

    def _bet(self, signal: Signal, now: float) -> None:
        _, playing = self._rounds.now()
        found = next(
            (item for item in playing if item.length == LENGTH and item.ends > signal.opens), None
        )
        # The reader can hold the round before for a moment. It is asked again in time.
        if found is None or found.ends != signal.opens + SECONDS:
            raise ProviderError("the round that triggered is not listed yet")
        asks = (found.up if signal.side == "up" else found.down).asks
        price = average_price(asks, STAKE)
        if price is not None and not CHEAPEST <= price <= DEAREST:
            price = None
        self._write(signal, now, price, found.fee_rate)

    def _write(self, signal: Signal, now: float, price: float | None, fee_rate: float) -> None:
        bet = PaperBet(
            rule=RULE,
            slug=f"btc-updown-{LENGTH}-{signal.opens}",
            opens=signal.opens,
            ends=signal.opens + SECONDS,
            side=signal.side,
            move=signal.run.dollars,
            needed=signal.run.needs,
            placed_at=now,
            stake=STAKE,
            fee_rate=fee_rate,
            price=price,
        )
        with db.session(self._path) as conn:
            bets.add(conn, bet)

    def _read(self, now: float) -> None:
        """How the run would stand if a round opened this minute."""
        self._read_at = now
        closes = self._closes()
        if closes and (run := measure(closes, max(closes) + MINUTE)):
            # As old as its newest price, so a feed that stops cannot look current.
            self.reading = Reading(min(now, max(closes) + MINUTE), run)

    def _settle(self, now: float) -> None:
        with db.session(self._path) as conn:
            waiting = [
                bet
                for bet in bets.bets(conn, RULE)
                if bet.price is not None and bet.won is None and bet.ends < now
            ]
        for bet in waiting:
            if winner := self._rounds.winner(bet.slug):
                with db.session(self._path) as conn:
                    bets.settle(conn, bet, winner)
