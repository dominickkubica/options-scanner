"""Bet against a big run: the rule, frozen on 2026-12-24.

When a five minute round opens and bitcoin has just moved at least twice its normal
fifteen minute move, bet the other way at the asking price and hold to the end.

On 4,679 real rounds, February to December 2026, it returned +1.1% a bet after the fee,
with a likely range of -1.6% to +3.8%. That is not proven, so it is followed on paper. A
change to any number here is a new rule under a new key, starting from zero.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping
from dataclasses import dataclass

RULE = "big-run-2x"
TIMES = 2.0
RUN_MINUTES = 15
NORMAL_MINUTES = 240
MINUTE = 60


@dataclass(frozen=True, slots=True)
class Run:
    #: Bitcoin now and a run ago.
    price: float
    before: float
    #: Both as natural logs, so a rise and a fall of one size count the same.
    move: float
    normal: float

    @property
    def times(self) -> float:
        return abs(self.move) / self.normal if self.normal else 0.0

    @property
    def side(self) -> str | None:
        """The side the rule bets, or None when the run is not big enough."""
        if self.times < TIMES:
            return None
        return "down" if self.move > 0 else "up"

    @property
    def dollars(self) -> float:
        return self.price - self.before

    @property
    def needs(self) -> float:
        """The move in dollars that triggers it."""
        return self.before * math.expm1(TIMES * self.normal)


def measure(closes: Mapping[int, float], at: int) -> Run | None:
    """The run into `at`, from closes keyed by the second their minute began.

    Only minutes finished by `at` are read. A minute nothing traded in keeps the price
    before it. None when the last minute or the start of the history is missing.
    """
    first = at - (NORMAL_MINUTES + 1) * MINUTE
    if first not in closes or at - MINUTE not in closes:
        return None
    path: list[float] = []
    for minute in range(first, at, MINUTE):
        path.append(closes.get(minute) or path[-1])
    steps = [math.log(after / before) for before, after in itertools.pairwise(path)]
    normal = math.sqrt(sum(step * step for step in steps) / len(steps) * RUN_MINUTES)
    before = path[-1 - RUN_MINUTES]
    return Run(path[-1], before, math.log(path[-1] / before), normal)
