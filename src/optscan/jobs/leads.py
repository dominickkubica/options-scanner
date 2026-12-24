"""Trade every lead on paper, by itself, and say when one has passed or failed.

A lead is an idea that looked good in a search and could still be luck. The only thing
that settles it is data from after the rules were written down, so this job applies each
rule to every new session, opens at the quoted price, closes when the rule says, and keeps
the score. It places no orders and never will.

- **The rules are frozen.** They start at `STARTED` with the numbers the study used. A
  change to one is a new lead under a new key, starting from zero.
- **Fills are the bad side of the market.** Buy at the ask, sell at the bid, on every leg,
  both ways. A leg with no bid sells for nothing.
- **A missed day is caught up** from the stored captures, at the prices captured that day.
- **A verdict needs `MIN_WEEKS` weeks and `MIN_TRADES` trades.** Trades opened in one week
  mostly share one market, so the week is the unit and the t statistic is over weeks.
"""

from __future__ import annotations

import math
import sqlite3
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from optscan.analytics import mass
from optscan.analytics.vector_bsm import implied_vol
from optscan.config import Settings
from optscan.jobs import sweep
from optscan.jobs.validate import _closes, _settlement_price
from optscan.logging import get_logger
from optscan.market_calendar import session_bounds
from optscan.providers.base import MarketDataProvider
from optscan.storage import db, paper
from optscan.storage.paper import PaperTrade
from optscan.storage.snapshots import read_snapshots, snapshot_files

log = get_logger(__name__)

STARTED = date(2026, 12, 24)
MIN_WEEKS, MIN_TRADES = 12, 30
PASS_T = 2.0
#: Sessions looked back over for a day the machine was off.
CATCH_UP = 15
HOLD_SESSIONS = 5
#: Sessions an exit waits for a capture before the spread is taken at intrinsic value.
EXIT_PATIENCE = 2

#: At-the-money quotes wider than this share of mid are not a market.
MAX_ATM_SPREAD = 0.15
ATM_REACH = 0.03
#: How far, in sigmas, a listed strike may sit from the one the rule asks for.
STRIKE_REACH = 0.3
MIN_RISK = 0.02
HALF_DAY = 0.5
#: The near strike opened beside the price. This far from it since means a split.
SPLIT_RANGE = (0.6, 1.67)

NEAR_HIGH = 0.98
OVERSOLD = 30
RSI_DAYS = 14
HIGH_FEAR = 25.0
WORST_SHARE = 0.10
DROP_DAYS = 3

BITCOIN = "BTC-USD"
TREND_DAYS = 200
BITCOIN_HISTORY_DAYS = 400
BITCOIN_COST = 0.005


@dataclass(frozen=True, slots=True)
class Lead:
    key: str
    title: str
    rule: str
    #: What the study found on the data it was found in, in one line.
    found: str


@dataclass(frozen=True, slots=True)
class SpreadRule:
    """A vertical call spread: which leg, how far, how long."""

    #: +1 buys the near strike and sells the far one. -1 is the reverse.
    side: int
    far: float
    dte: tuple[int, int, int]
    #: Sessions held, or None for expiry.
    hold: int | None


LEADS = (
    Lead(
        "high-call-spread",
        "Sell call spreads on names near their high",
        "Stock closed within 2% of its one year high. Sell the at the money call, buy the "
        "one a sigma above, 11 to 20 days out, hold to expiry.",
        "+19% per dollar at risk over 16 falling weeks, 76% won.",
    ),
    Lead(
        "oversold-call-spread",
        "Buy call spreads on oversold names",
        "14 day RSI at 30 or less. Buy the at the money call, sell the one 0.84 sigmas "
        "above, 10 to 21 days out, close after five sessions.",
        "+16.5% on modelled prices, -3% at real quotes over 16 weeks.",
    ),
    Lead(
        "fear-bounce",
        "Buy the worst stocks when fear is high",
        "VIX closed above 25. Buy the tenth of names that fell most over three sessions at "
        "the next open, sell five sessions later.",
        "+1.0% a trade over the average stock since 2022. Same sign since 1998 with failed "
        "companies included.",
    ),
    Lead(
        "bitcoin-trend",
        "Hold bitcoin only above its 200 day average",
        "Buy when it closes above the average, sell when it closes below.",
        "24% a year since 2022 with a 33% worst fall, against 5% and 67% for holding.",
    ),
)
SPREADS = {
    "high-call-spread": SpreadRule(side=-1, far=1.0, dte=(11, 20, 15), hold=None),
    "oversold-call-spread": SpreadRule(side=1, far=0.84, dte=(10, 21, 15), hold=HOLD_SESSIONS),
}


@dataclass(slots=True)
class LeadsResult:
    opened: int
    closed: int
    notes: list[str]


class Captures:
    """Option quotes by symbol and session, read once each."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._files: dict[str, dict[date, list[Path]]] = {}
        self._read: dict[tuple[str, date], pd.DataFrame | None] = {}

    def on(self, symbol: str, day: date) -> pd.DataFrame | None:
        """The day's last capture taken while the market was open, or None."""
        if symbol not in self._files:
            found: dict[date, list[Path]] = {}
            for path in snapshot_files(self._root, symbol):
                session = date.fromisoformat(path.parent.name.partition("=")[2])
                found.setdefault(session, []).append(path)
            self._files[symbol] = found
        key = (symbol, day)
        if key not in self._read:
            self._read[key] = self._load(self._files[symbol].get(day, []), day)
        return self._read[key]

    @staticmethod
    def _load(files: list[Path], day: date) -> pd.DataFrame | None:
        bounds = session_bounds(day)
        if bounds is None:
            return None
        for path in sorted(files, reverse=True):
            taken = datetime.strptime(path.stem.partition("-")[0], "%Y%m%dT%H%M%SZ")
            if bounds[0] <= taken.replace(tzinfo=bounds[0].tzinfo) <= bounds[1]:
                rows = read_snapshots(path.parent, files=[path])
                rows["expiry"] = pd.to_datetime(rows["expiry"]).dt.date
                return rows
        return None


def spread_at(  # noqa: PLR0911
    chain: pd.DataFrame, day: date, rule: SpreadRule, rate: float
) -> dict | None:
    """The spread a rule opens on this chain at the bad side of the quote, or None."""
    low, high, target = rule.dte
    quoted = chain[(chain["bid"] > 0) & (chain["ask"] >= chain["bid"])]
    listed = {(item - day).days: item for item in quoted["expiry"].unique()}
    usable = [dte for dte in listed if low <= dte <= high]
    if not usable:
        return None
    dte = min(usable, key=lambda item: (abs(item - target), item))
    rows = quoted[quoted["expiry"] == listed[dte]].copy()
    spot = float(rows["underlying_price"].iloc[0])
    rows["away"] = (rows["strike"] / spot - 1).abs()
    rows["mid"] = (rows["bid"] + rows["ask"]) / 2
    years = max(dte, HALF_DAY) / 365
    vols = []
    for right in ("C", "P"):
        near = rows[rows["right"] == right].nsmallest(1, "away")
        if near.empty or near["away"].iloc[0] >= ATM_REACH:
            return None
        quote = near.iloc[0]
        if (quote["ask"] - quote["bid"]) / quote["mid"] > MAX_ATM_SPREAD:
            return None
        vols.append(implied_vol(right == "C", quote["mid"], spot, quote["strike"], years, rate))
    sigma = float(np.mean(vols)) * math.sqrt(years)
    if not sigma > 0:
        return None
    calls = rows[rows["right"] == "C"]
    distance = np.log(calls["strike"] / spot) / sigma
    legs, paid = [], 0.0
    for quantity, offset in ((rule.side, 0.0), (-rule.side, rule.far)):
        gap = (distance - offset).abs()
        if gap.min() >= STRIKE_REACH:
            return None
        leg = calls.loc[gap.idxmin()]
        paid += leg["ask"] if quantity > 0 else -leg["bid"]
        legs.append(
            {
                "quantity": quantity,
                "right": "C",
                "strike": float(leg["strike"]),
                "expiry": listed[dte].isoformat(),
            }
        )
    width = legs[1]["strike"] - legs[0]["strike"]
    risk = paid if rule.side > 0 else width + paid
    # A credit of nothing, or a debit of the whole width, is a broken quote.
    if width <= 0 or risk <= MIN_RISK or not 0 < abs(paid) < width or (paid > 0) != (rule.side > 0):
        return None
    return {"legs": tuple(legs), "paid": float(paid), "risk": float(risk), "expiry": listed[dte]}


def worth_at_expiry(trade: PaperTrade, price: float) -> float:
    return sum(leg["quantity"] * max(price - leg["strike"], 0.0) for leg in trade.legs)


def worth_to_close(trade: PaperTrade, chain: pd.DataFrame) -> float:
    """What closing now brings in, selling at the bid and buying at the ask."""
    total = 0.0
    spot = float(chain["underlying_price"].iloc[0])
    for leg in trade.legs:
        found = chain[
            (chain["right"] == leg["right"])
            & (chain["strike"] == leg["strike"])
            & (chain["expiry"] == date.fromisoformat(leg["expiry"]))
        ]
        ask = float(found["ask"].iloc[0]) if len(found) else math.nan
        if ask > 0:
            bid = float(np.nan_to_num(found["bid"].iloc[0]))
            total += leg["quantity"] * (bid if leg["quantity"] > 0 else ask)
        else:
            total += leg["quantity"] * max(spot - leg["strike"], 0.0)
    return total


def _split_since(trade: PaperTrade, price: float) -> bool:
    low, high = SPLIT_RANGE
    return not low < price / trade.legs[0]["strike"] < high


def _returned(trade: PaperTrade, value: float) -> float:
    return max((value - trade.paid) / trade.risk, -1.0)


class _Run:
    """One pass over the sessions that have arrived since the last."""

    def __init__(
        self, settings: Settings, conn: sqlite3.Connection, started: date, today: date
    ) -> None:
        self.settings = settings
        self.conn = conn
        self.today = today
        self.market = sweep.load_market(settings)
        self.days = [pd.Timestamp(day).date() for day in self.market.days]
        self.captures = Captures(settings.snapshot_path)
        #: Sessions to look at: finished ones with bars, and today's if it was captured.
        self.sessions = [day for day in self.days if started <= day <= today][-CATCH_UP:]
        if today not in self.sessions and today >= started and session_bounds(today) is not None:
            self.sessions.append(today)
        self.opened = self.closed = 0
        self.notes: list[str] = []
        close = self.market.close
        year_high = mass.rolling_extreme(self.market.high, mass.SESSIONS_PER_YEAR, highest=True)
        #: Every table is read at the row of the session before, never the day itself.
        self.triggers = {
            "high-call-spread": close >= NEAR_HIGH * year_high,
            "oversold-call-spread": mass.rsi(close, RSI_DAYS) <= OVERSOLD,
        }
        self.fell = close / mass.lag(close, DROP_DAYS) - 1
        self.costs = sweep.spread_costs(self.market)
        self.closes: dict[str, dict[date, float]] = {}
        self.fear = sweep.fear_line(settings, self.market)
        if self.fear is None:
            self.notes.append("No VIX history is stored, so the fear lead was not checked.")

    def before(self, day: date) -> int | None:
        """Row of the last session before `day`, whose close was known when it opened."""
        row = int(np.searchsorted(self.market.days, np.datetime64(day))) - 1
        # Bars that stopped days ago are not yesterday's close.
        if row < 0 or (day - self.days[row]).days > HOLD_SESSIONS:
            return None
        return row

    def held(self, lead: str, day: date) -> set[str]:
        """What the lead owned once that day's closing was done, also when asked again later."""
        return {
            trade.symbol
            for trade in paper.trades(self.conn, lead)
            if trade.opened_on <= day and (trade.closed_on is None or trade.closed_on > day)
        }

    def add(self, trade: PaperTrade) -> None:
        self.opened += paper.add(self.conn, trade)

    def close(self, trade: PaperTrade, on: date, value: float, benchmark: float | None) -> None:
        result = _returned(trade, value)
        paper.close(self.conn, trade, on=on, value=value, result=result, benchmark=benchmark)
        self.closed += 1

    # Option spreads

    def open_spreads(self, day: date) -> None:
        row = self.before(day)
        if row is None:
            return
        for key, table in self.triggers.items():
            held = self.held(key, day)
            for column in np.flatnonzero(table[row]):
                symbol = self.market.symbols[column]
                if symbol not in held:
                    self._open_spread(key, symbol, day)

    def _open_spread(self, key: str, symbol: str, day: date) -> None:
        chain = self.captures.on(symbol, day)
        if chain is None:
            return
        rule = SPREADS[key]
        spread = spread_at(chain, day, rule, self.settings.risk_free_rate)
        if spread is None:
            return
        due = spread["expiry"]
        if rule.hold is not None:
            due = min(due, _sessions_after(day, rule.hold))
        self.add(PaperTrade(key, symbol, day, due, spread["paid"], spread["risk"], spread["legs"]))

    def close_spreads(self, provider: MarketDataProvider | None) -> None:
        closes = self.closes
        for key, rule in SPREADS.items():
            for trade in paper.trades(self.conn, key):
                if trade.closed_on is not None or trade.due_on > self.today:
                    continue
                expiry = date.fromisoformat(trade.legs[0]["expiry"])
                if rule.hold is not None and self._close_early(trade, expiry):
                    continue
                if expiry > self.today or provider is None:
                    continue
                if trade.symbol not in closes:
                    closes[trade.symbol] = _closes(provider, trade.symbol, self.notes)
                price, used = _settlement_price(closes[trade.symbol], expiry, self.settings)
                then = closes[trade.symbol].get(trade.opened_on)
                if price is not None and then is not None and _split_since(trade, then):
                    self.notes.append(f"{trade.symbol} split while held, so it was not settled.")
                elif price is not None:
                    self.close(trade, used, worth_at_expiry(trade, price), None)

    def _close_early(self, trade: PaperTrade, expiry: date) -> bool:
        """Close at the first capture on or just after the planned session."""
        day = trade.due_on
        for _ in range(EXIT_PATIENCE + 1):
            if day > self.today or day >= expiry:
                return False
            chain = self.captures.on(trade.symbol, day)
            if chain is not None:
                if _split_since(trade, float(chain["underlying_price"].iloc[0])):
                    return False
                self.close(trade, day, worth_to_close(trade, chain), None)
                return True
            day = _sessions_after(day, 1)
        return False

    # Shares

    def open_fear(self, day: date) -> None:
        row = self.before(day)
        if self.fear is None or row is None or not self.fear[row] > HIGH_FEAR:
            return
        if day not in self.days:
            return
        fell = self.fell[row]
        order = np.argsort(np.where(np.isfinite(fell), fell, np.inf))
        count = int(np.isfinite(fell).sum() * WORST_SHARE)
        held = self.held("fear-bounce", day)
        for column in order[:count]:
            symbol = self.market.symbols[column]
            price = float(self.market.open[row + 1, column])
            if symbol not in held and math.isfinite(price):
                due = _sessions_after(day, HOLD_SESSIONS)
                self.add(PaperTrade("fear-bounce", symbol, day, due, price, price))

    def close_fear(self) -> None:
        at = {day: row for row, day in enumerate(self.days)}
        for trade in paper.trades(self.conn, "fear-bounce"):
            if trade.closed_on is not None or trade.due_on not in at or trade.due_on > self.today:
                continue
            first, last = at[trade.opened_on], at[trade.due_on]
            # Both opens are read now, so a split in between moves them together.
            moves = self.market.open[last] / self.market.open[first] - 1
            column = self.market.symbols.index(trade.symbol)
            if math.isfinite(moves[column]):
                value = trade.paid * (1 + float(moves[column] - self.costs[column]))
                self.close(trade, trade.due_on, value, float(np.nanmean(moves)))

    def bitcoin(self, provider: MarketDataProvider | None) -> None:
        if provider is None:
            return
        closes = _closes(provider, BITCOIN, self.notes)
        line = pd.Series(closes).sort_index()
        # The last bar is still trading: a bitcoin day ends at midnight UTC.
        line = line[line.index < self.today].tail(BITCOIN_HISTORY_DAYS)
        if len(line) <= TREND_DAYS:
            self.notes.append("Too little bitcoin history to work out its 200 day average.")
            return
        above = line > line.rolling(TREND_DAYS).mean()
        started = self.sessions[0] if self.sessions else self.today
        for day in line.index[line.index >= started]:
            held = [t for t in paper.trades(self.conn, "bitcoin-trend") if t.closed_on is None]
            price = float(line[day])
            if above[day] and not held:
                self.add(PaperTrade("bitcoin-trend", BITCOIN, day, None, price, price))
            elif held and not above[day] and day > held[0].opened_on:
                self.close(held[0], day, price * (1 - BITCOIN_COST), None)


def _sessions_after(day: date, count: int) -> date:
    while count:
        day += timedelta(days=1)
        count -= session_bounds(day) is not None
    return day


def run_leads(
    settings: Settings,
    provider: MarketDataProvider | None = None,
    *,
    started: date = STARTED,
    today: date,
) -> LeadsResult:
    """Open and close whatever the rules say up to `today`. Safe to run any number of times."""
    with db.session(settings.sqlite_path) as conn:
        run = _Run(settings, conn, started, today)
        # One day at a time, closing first, so a week caught up equals a week run daily.
        for day in run.sessions:
            run.today = day
            run.close_spreads(provider)
            run.close_fear()
            run.open_spreads(day)
            run.open_fear(day)
        run.today = today
        run.close_spreads(provider)
        run.bitcoin(provider)
    log.info("leads_updated", opened=run.opened, closed=run.closed)
    return LeadsResult(run.opened, run.closed, run.notes)


@dataclass(slots=True)
class Standing:
    """One lead's record since its rules were fixed."""

    key: str
    title: str
    rule: str
    found: str
    since: str
    open: int
    closed: int
    weeks: int
    win_rate: float | None
    average: float | None
    over_benchmark: float | None
    t: float | None
    verdict: str
    holding: list[str]


def _verdict(weeks: int, closed: int, t: float | None) -> str:
    if weeks < MIN_WEEKS or closed < MIN_TRADES or t is None:
        return "too early"
    if t >= PASS_T:
        return "passed"
    return "failed" if t <= 0 else "not shown"


def standings(settings: Settings) -> list[Standing]:
    with db.session(settings.sqlite_path) as conn:
        everything = paper.trades(conn)
    out = []
    for lead in LEADS:
        mine = [trade for trade in everything if trade.lead == lead.key]
        done = [trade for trade in mine if trade.result is not None]
        results = [trade.result for trade in done]
        extra = [t.result - t.benchmark for t in done if t.benchmark is not None]
        judged = pd.Series(
            [t.result - (t.benchmark or 0.0) for t in done],
            index=[t.opened_on.isocalendar()[:2] for t in done],
            dtype=float,
        )
        weekly = judged.groupby(level=0).mean().to_numpy() if done else np.array([])
        t = None
        if len(weekly) > 1 and weekly.std(ddof=1) > 0:
            t = float(weekly.mean() / (weekly.std(ddof=1) / math.sqrt(len(weekly))))
        out.append(
            Standing(
                **asdict(lead),
                since=STARTED.isoformat(),
                open=len(mine) - len(done),
                closed=len(done),
                weeks=len(weekly),
                win_rate=float(np.mean([r > 0 for r in results])) if results else None,
                average=float(np.mean(results)) if results else None,
                over_benchmark=float(np.mean(extra)) if extra else None,
                t=t,
                verdict=_verdict(len(weekly), len(done), t),
                holding=sorted({trade.symbol for trade in mine if trade.closed_on is None}),
            )
        )
    return out
