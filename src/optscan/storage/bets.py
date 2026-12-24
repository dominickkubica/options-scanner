"""Paper bets on Polymarket rounds, one row each time a rule triggers.

A row is written when the rule triggers and completed once when the round settles. One
with no price is a trigger that could not be bet, kept so the gaps can be counted.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, fields


@dataclass(frozen=True, slots=True)
class PaperBet:
    rule: str
    slug: str
    opens: int
    ends: int
    side: str
    #: The move that triggered it and the one it needed, in dollars.
    move: float
    needed: float
    placed_at: float
    stake: float
    fee_rate: float
    #: Average paid a share, before the fee. None when there was nothing to buy.
    price: float | None
    won: bool | None = None

    @property
    def cost(self) -> float | None:
        """A share with its fee, which is also how often it must win to come out even."""
        if self.price is None:
            return None
        return self.price + self.fee_rate * self.price * (1 - self.price)

    @property
    def result(self) -> float | None:
        """Return on the stake, or None until it settles."""
        if self.cost is None or self.won is None:
            return None
        return self.won / self.cost - 1


@dataclass(frozen=True, slots=True)
class Record:
    settled: int
    open: int
    #: Triggers with no price to bet at.
    missed: int
    won: float | None
    needed: float | None
    average: float | None
    profit: float


_COLUMNS = [field.name for field in fields(PaperBet)]


def add(conn: sqlite3.Connection, bet: PaperBet) -> bool:
    """Write a bet. False when this rule already has one on the round."""
    cursor = conn.execute(
        f"INSERT OR IGNORE INTO paper_bet ({', '.join(_COLUMNS)}) "
        f"VALUES ({', '.join('?' * len(_COLUMNS))})",
        [getattr(bet, name) for name in _COLUMNS],
    )
    return cursor.rowcount > 0


def settle(conn: sqlite3.Connection, bet: PaperBet, winner: str) -> None:
    """Complete a bet. One that is already settled is left as it was."""
    conn.execute(
        "UPDATE paper_bet SET won = ? WHERE rule = ? AND slug = ? AND won IS NULL",
        (int(bet.side == winner), bet.rule, bet.slug),
    )


def bets(conn: sqlite3.Connection, rule: str) -> list[PaperBet]:
    """Every bet by a rule, newest first."""
    rows = conn.execute(
        f"SELECT {', '.join(_COLUMNS)} FROM paper_bet WHERE rule = ? ORDER BY opens DESC", (rule,)
    )
    return [PaperBet(*row[:-1], won=None if row[-1] is None else bool(row[-1])) for row in rows]


def record(found: Iterable[PaperBet]) -> Record:
    found = list(found)
    done = [bet for bet in found if bet.result is not None]
    count = len(done)
    return Record(
        settled=count,
        open=sum(bet.price is not None and bet.won is None for bet in found),
        missed=sum(bet.price is None for bet in found),
        won=sum(bool(bet.won) for bet in done) / count if count else None,
        needed=sum(bet.cost or 0 for bet in done) / count if count else None,
        average=sum(bet.result or 0 for bet in done) / count if count else None,
        profit=sum((bet.result or 0) * bet.stake for bet in done),
    )
