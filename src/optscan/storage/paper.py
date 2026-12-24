"""Paper trades: what each lead would have done since its rules were fixed.

One row per trade. A row is written when the trade opens, at the prices quoted then, and
completed once when it closes. Neither half is ever rewritten.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import date


@dataclass(frozen=True, slots=True)
class PaperTrade:
    lead: str
    symbol: str
    opened_on: date
    due_on: date | None
    #: Paid to open, negative when it was a credit. Per share.
    paid: float
    #: The most the position can lose, per share. Returns are over this.
    risk: float
    #: Contracts as {quantity, right, strike, expiry}. Empty when the trade is shares.
    legs: tuple[dict, ...] = field(default=())
    closed_on: date | None = None
    value: float | None = None
    result: float | None = None
    benchmark: float | None = None
    id: int | None = None


def add(conn: sqlite3.Connection, trade: PaperTrade) -> bool:
    """Open a trade. False when this lead already opened this symbol that day."""
    cursor = conn.execute(
        "INSERT OR IGNORE INTO paper_trade "
        "(lead, symbol, opened_on, due_on, paid, risk, legs) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            trade.lead,
            trade.symbol,
            trade.opened_on.isoformat(),
            trade.due_on.isoformat() if trade.due_on else None,
            trade.paid,
            trade.risk,
            json.dumps(trade.legs),
        ),
    )
    return cursor.rowcount > 0


def close(
    conn: sqlite3.Connection,
    trade: PaperTrade,
    *,
    on: date,
    value: float,
    result: float,
    benchmark: float | None = None,
) -> None:
    """Complete a trade. A trade that has already closed is left as it was."""
    conn.execute(
        "UPDATE paper_trade SET closed_on = ?, value = ?, result = ?, benchmark = ? "
        "WHERE id = ? AND closed_on IS NULL",
        (on.isoformat(), value, result, benchmark, trade.id),
    )


def _trade(row: sqlite3.Row) -> PaperTrade:
    return PaperTrade(
        id=row["id"],
        lead=row["lead"],
        symbol=row["symbol"],
        opened_on=date.fromisoformat(row["opened_on"]),
        due_on=date.fromisoformat(row["due_on"]) if row["due_on"] else None,
        paid=row["paid"],
        risk=row["risk"],
        legs=tuple(json.loads(row["legs"])),
        closed_on=date.fromisoformat(row["closed_on"]) if row["closed_on"] else None,
        value=row["value"],
        result=row["result"],
        benchmark=row["benchmark"],
    )


def trades(conn: sqlite3.Connection, lead: str | None = None) -> list[PaperTrade]:
    """Every trade, or one lead's, oldest first."""
    rows = conn.execute(
        "SELECT * FROM paper_trade WHERE ? IS NULL OR lead = ? ORDER BY opened_on, symbol",
        (lead, lead),
    )
    return [_trade(row) for row in rows]
