"""Whether a bitcoin up or down round is being sold at a decent price.

It grades the price and nothing else. It does not know which side will win, and no rule
tested here does: every band below lost money or came close to even.

`PAST` is what buying at each price has returned, after the fee, held to the end. Measured
2026-12-24 on real Polymarket trades: 6,663 five minute, 6,871 fifteen minute and 8,000 one
hour rounds, sampled every tenth of the round on both sides. The cheap sides are the bad
ones. A side bought under 20 cents wins less often than its price says, and the fee is a
larger share of a small price.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

#: Top of each band, then the average return of buys in it, by length of round.
PAST: dict[str, tuple[tuple[float, float], ...]] = {
    "5m": (
        (0.10, -0.386),
        (0.20, -0.139),
        (0.35, -0.074),
        (0.50, -0.043),
        (0.65, -0.029),
        (0.80, -0.021),
        (0.90, -0.004),
        (1.00, 0.005),
    ),
    "15m": (
        (0.10, -0.293),
        (0.20, -0.140),
        (0.35, -0.072),
        (0.50, -0.051),
        (0.65, -0.026),
        (0.80, -0.017),
        (0.90, 0.001),
        (1.00, 0.000),
    ),
    "1h": (
        (0.10, -0.397),
        (0.20, -0.144),
        (0.35, -0.020),
        (0.50, -0.015),
        (0.65, -0.019),
        (0.80, -0.012),
        (0.90, 0.006),
        (1.00, 0.008),
    ),
}

#: What the graded buy spends. A thin best price should not turn the light green alone.
STAKE = 25.0

CENT = 0.01

DECENT_PAST = -0.03
BAD_PAST = -0.10

#: Paid over the middle of the market. A one cent gap costs half a cent.
DECENT_OVER = 0.0101
BAD_OVER = 0.025

#: At this price a win pays two cents on the dollar or less.
NOTHING_LEFT = 0.98


class Light(StrEnum):
    DECENT = "decent"
    SO_SO = "so-so"
    BAD = "bad"
    #: Nothing to grade: no price, or not enough on offer.
    NONE = "none"


@dataclass(frozen=True, slots=True)
class Grade:
    light: Light
    why: str
    #: Average paid for the stake, before the fee.
    price: float | None = None
    #: Share of buys at this price that must win to come out even, after the fee.
    needs: float | None = None
    past: float | None = None


def average_price(asks: Sequence[tuple[float, float]], stake: float = STAKE) -> float | None:
    """What spending the stake costs a share, or None when the offers run out first."""
    left, shares = stake, 0.0
    for price, size in sorted(asks):
        if price <= 0:
            continue
        spent = min(left, price * size)
        shares += spent / price
        left -= spent
        if left < CENT:
            return (stake - left) / shares
    return None


def past_return(length: str, price: float) -> float:
    return next(value for top, value in PAST[length] if price < top or top >= 1)


def grade(
    length: str,
    asks: Sequence[tuple[float, float]],
    best_bid: float | None,
    fee_rate: float,
) -> Grade:
    """Grade buying one side now. The worst thing true of the price decides."""
    price = average_price(asks)
    if price is None or best_bid is None:
        return Grade(Light.NONE, "Not enough on offer")
    needs = price + fee_rate * price * (1 - price)
    past = past_return(length, price)
    over = price - (min(ask for ask, _ in asks) + best_bid) / 2

    def result(light: Light, why: str) -> Grade:
        return Grade(light, why, price, needs, past)

    if past < BAD_PAST:
        return result(Light.BAD, "Long shots pay badly")
    if over > BAD_OVER:
        return result(Light.BAD, "Wide buy and sell gap")
    if price >= NOTHING_LEFT:
        return result(Light.SO_SO, "Little left to win")
    if over > DECENT_OVER:
        return result(Light.SO_SO, "A little over the going rate")
    if past < DECENT_PAST:
        return result(Light.SO_SO, "Steep fee at this price")
    return result(Light.DECENT, "Close to the going rate")
