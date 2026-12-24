"""Ten thousand strategies at once, each against every shift of its own calendar.

The backtester answers one question carefully: it walks bars, and it judges a rule by
moving the whole entry pattern along the calendar a few hundred times (`shift_null`).
Walking bars costs about a second a rule, which is right for one rule and hopeless for a
search. Two changes of representation buy the search:

**A strategy is a matrix.** Sessions down, symbols across, true where it enters. A
holding period is a matrix of forward returns the same shape, worked out once and shared
by every strategy, so a result is a sum of products and nothing walks anything.

**Every shift is one transform.** Moving the entries `k` sessions and re-scoring them is
the `k`th term of a circular cross-correlation, and the convolution theorem gives all of
them together. The null is therefore the complete set of shifts, not a sample of 300, and
costs less than one shift did.

## What the search has to pay for

The best of ten thousand coin flips looks brilliant. `family_bar` prices that exactly:
at each shift every strategy is scored at once, and the best score at that shift is one
draw of "the best of this whole search when timing means nothing". Strategies that
resemble each other move together under a shift, so near copies are not charged for twice,
which a count of tests cannot do.

That bar is still only about one stretch of history. `jobs/sweep.py` ranks on the first
part and scores the second, and the number to read first is the carry: whether
strategies that ranked well early also ranked well late, across all of them. Near zero
means the ranking was noise, whatever the leader returned.

Entries are taken at the next session's open and held open to open, because a rule that
uses a close cannot also trade it.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from scipy import fft

Floats = NDArray[np.float32]
Mask = NDArray[np.bool_]

HORIZONS = (1, 2, 3, 5, 10, 21, 63, 126)

#: Entries a strategy needs in a window before it is scored at all.
MIN_TRADES = 60
#: Separate stretches, each one hold long, with an entry in them. Two hundred names on one
#: day are one observation, and so are entries on sixty days running held for half a year:
#: without this the top of the first sweep was "buy when the VIX is high and hold six
#: months", scored on two crashes. It also means a hold too long for the window is not scored.
MIN_EPISODES = 12
#: Names a session needs before ranking them against each other means anything.
MIN_NAMES = 20
#: A one day move past this, in logs, is a reorganisation rather than a return.
BREAK = 0.9
#: Shifts a null needs before its spread is worth dividing by.
MIN_SHIFTS = 100
#: Half the cores this was measured on, so a sweep does not take the machine with it.
WORKERS = 4
#: Share of names in each tail, on the way in.
TAILS = (0.05, 0.10, 0.20)
#: The tail for each half of a pair. Wider, because two of them have to overlap.
PAIR_TAIL = 0.20
SLIDE, FEARFUL, CALM = -0.02, 25, 15
FAMILY_PERCENTILE = 95.0
SESSIONS_PER_YEAR = 252


@dataclass(frozen=True)
class Market:
    """Prices as matrices, sessions by symbols. NaN where a symbol did not trade."""

    days: NDArray[np.datetime64]
    symbols: tuple[str, ...]
    open: Floats
    high: Floats
    low: Floats
    close: Floats
    volume: Floats

    def between(self, start: int, stop: int) -> Market:
        return Market(
            self.days[start:stop],
            self.symbols,
            *(getattr(self, name)[start:stop] for name in ("open", "high", "low", "close")),
            volume=self.volume[start:stop],
        )


def unbroken(market: Market) -> Market:
    """The market with each symbol cut to its longest stretch free of impossible jumps.

    Adjusted bars account for splits and dividends and not for spin-offs or a
    bankruptcy's new shares: AA reads -73% in a day, WOLF +1,726%. One of those is enough
    to invent the best strategy in a search. A real move that size is cut too, which
    costs a little history and flatters nothing.
    """
    close = market.close
    with np.errstate(invalid="ignore", divide="ignore"):
        jump = np.abs(np.log(close / lag(close, 1))) > BREAK
    keep = np.ones_like(close, dtype=bool)
    for column in np.flatnonzero(jump.any(axis=0)):
        edges = [0, *np.flatnonzero(jump[:, column]), len(close)]
        start, stop = max(itertools.pairwise(edges), key=lambda pair: pair[1] - pair[0])
        keep[:start, column] = keep[stop:, column] = False
    parts = {
        name: np.where(keep, getattr(market, name), np.nan)
        for name in ("open", "high", "low", "close", "volume")
    }
    return Market(market.days, market.symbols, **parts)


def lag(values: Floats, by: int) -> Floats:
    """Yesterday's row today. Rows with no yesterday are NaN."""
    out = np.full_like(values, np.nan)
    if by < len(values):
        out[by:] = values[: len(values) - by]
    return out


def rolling_mean(values: Floats, window: int) -> Floats:
    """Trailing mean including today, NaN unless every session in the window is there."""
    present = np.isfinite(values)
    total = np.cumsum(np.where(present, values, 0.0), axis=0, dtype=np.float64)
    count = np.cumsum(present, axis=0)
    total[window:] = total[window:] - total[:-window]
    count[window:] = count[window:] - count[:-window]
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(count == window, total / window, np.nan).astype(np.float32)


def rolling_extreme(values: Floats, window: int, *, highest: bool) -> Floats:
    from scipy.ndimage import maximum_filter1d, minimum_filter1d  # noqa: PLC0415

    fill = -np.inf if highest else np.inf
    filled = np.where(np.isfinite(values), values, fill)
    # The filter is centred; the origin moves it so the window ends today.
    pick = maximum_filter1d if highest else minimum_filter1d
    out = pick(filled, window, axis=0, origin=(window - 1) // 2, mode="constant", cval=fill)
    out = np.where(np.isfinite(out) & np.isfinite(values), out, np.nan)
    out[: window - 1] = np.nan
    return out.astype(np.float32)


def wilder(values: Floats, period: int) -> Floats:
    """Wilder's average down each column, starting where the column does."""
    out = np.full_like(values, np.nan)
    state = np.full(values.shape[1], np.nan, dtype=np.float32)
    for row in range(len(values)):
        fresh = values[row]
        seen = np.isfinite(fresh)
        started = np.isfinite(state)
        state = np.where(
            seen & started, state + (fresh - state) / period, np.where(seen, fresh, state)
        )
        out[row] = np.where(seen, state, np.nan)
    out[:period] = np.nan
    return out


def rsi(close: Floats, period: int) -> Floats:
    change = close - lag(close, 1)
    gain, loss = wilder(np.maximum(change, 0), period), wilder(np.maximum(-change, 0), period)
    with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
        return (100 - 100 / (1 + gain / loss)).astype(np.float32)


def features(market: Market) -> dict[str, Floats]:
    """Everything a strategy may condition on, known at that session's close.

    The price itself is deliberately not here. These are adjusted prices, so a name that
    went on to split ten for one looked cheap all along, and "buy the lowest priced"
    picked the future winners.
    """
    close = market.close
    daily = close / lag(close, 1) - 1
    out: dict[str, Floats] = {}
    # A symbol that did not trade divides by nothing. The last line turns that into NaN.
    quiet = np.errstate(invalid="ignore", divide="ignore", over="ignore")
    with quiet:
        _fill(out, market, daily)
    return {name: np.where(np.isfinite(v), v, np.nan).astype(np.float32) for name, v in out.items()}


def _fill(out: dict[str, Floats], market: Market, daily: Floats) -> None:
    close, volume = market.close, market.volume
    for days in (1, 2, 3, 5, 10, 21, 63, 126, 252):
        out[f"return {days}d"] = close / lag(close, days) - 1
    out["momentum 12-1"] = lag(close, 21) / lag(close, 252) - 1
    for period in (2, 5, 14):
        out[f"RSI {period}"] = rsi(close, period)
    for days in (10, 20, 50, 200):
        out[f"distance from {days}d average"] = close / rolling_mean(close, days) - 1
    out["distance from 1y high"] = close / rolling_extreme(market.high, 252, highest=True) - 1
    out["distance from 1y low"] = close / rolling_extreme(market.low, 252, highest=False) - 1
    out["distance from 20d high"] = close / rolling_extreme(market.high, 20, highest=True) - 1
    square = rolling_mean(daily * daily, 20)
    out["volatility 20d"] = np.sqrt(square)
    out["volatility 5d over 60d"] = np.sqrt(
        rolling_mean(daily * daily, 5) / rolling_mean(daily * daily, 60)
    )
    out["return 5d in its own volatility"] = out["return 5d"] / (np.sqrt(square) * np.sqrt(5))
    average = rolling_mean(volume, 20)
    out["volume over average"] = volume / average
    out["volume 5d over 60d"] = rolling_mean(volume, 5) / rolling_mean(volume, 60)
    out["dollar volume"] = rolling_mean(volume * close, 20)
    # A thinly traded name moves further per dollar (Amihud).
    out["illiquidity"] = rolling_mean(np.abs(daily) / (volume * close), 20)
    overnight = market.open / lag(close, 1) - 1
    intraday = close / market.open - 1
    out["gap"] = overnight
    out["overnight 20d"] = rolling_mean(overnight, 20)
    out["intraday 20d"] = rolling_mean(intraday, 20)
    span = market.high - market.low
    out["close within range"] = np.where(span > 0, (close - market.low) / span, np.nan)
    out["range over average"] = (span / close) / rolling_mean(span / close, 20)
    out["biggest day in 21"] = rolling_extreme(daily, 21, highest=True)
    out["worst day in 21"] = rolling_extreme(daily, 21, highest=False)


def ranks(values: Floats) -> Floats:
    """Where each name sits among that session's names, 0 to 1."""
    order = np.argsort(np.argsort(values, axis=1), axis=1).astype(np.float32)
    count = np.isfinite(values).sum(axis=1, keepdims=True)
    with np.errstate(invalid="ignore", divide="ignore"):
        place = (order + 0.5) / count
    return np.where(np.isfinite(values) & (count >= MIN_NAMES), place, np.nan)


def regimes(market: Market, benchmark: str | None, fear: Floats | None) -> dict[str, Mask]:
    """Market-wide conditions, one flag a session. `any` is always there."""
    out: dict[str, Mask] = {"any": np.ones(len(market.days), dtype=bool)}
    if benchmark in market.symbols:
        line = market.close[:, [market.symbols.index(benchmark)]]
        above = (line / rolling_mean(line, 200) - 1)[:, 0]
        out["market above its 200d"] = above > 0
        out["market below its 200d"] = above < 0
        fell = (line / lag(line, 5) - 1)[:, 0]
        out["market down 2% in 5d"] = fell < SLIDE
    if fear is not None:
        out["VIX above 25"] = fear > FEARFUL
        out["VIX below 15"] = fear < CALM
    return out


@dataclass(frozen=True, slots=True)
class Entry:
    label: str
    mask: Mask


#: Features paired with each other. A pair is two weak facts at once.
PAIRED = (
    "return 1d",
    "return 5d",
    "return 21d",
    "momentum 12-1",
    "RSI 2",
    "RSI 14",
    "distance from 200d average",
    "distance from 1y high",
    "volatility 20d",
    "volume over average",
    "gap",
    "close within range",
    "overnight 20d",
    "illiquidity",
)


def _tail(place: Floats, side: str) -> Mask:
    return place <= PAIR_TAIL if side == "lowest" else place >= 1 - PAIR_TAIL


def entries(
    known: dict[str, Floats], when: dict[str, Mask], *, pairs: bool = True
) -> Iterator[Entry]:
    """Every entry condition in the search, one matrix at a time."""
    placed = {name: ranks(values) for name, values in known.items()}
    for name, place in placed.items():
        for tail in TAILS:
            for side, mask in (("lowest", place <= tail), ("highest", place >= 1 - tail)):
                for regime, flag in when.items():
                    label = f"{name}: {side} {tail:.0%}"
                    label += "" if regime == "any" else f", {regime}"
                    yield Entry(label, mask & flag[:, None])
    if not pairs:
        return
    names = [name for name in PAIRED if name in placed]
    for index, first in enumerate(names):
        for second in names[index + 1 :]:
            for a in ("lowest", "highest"):
                left = _tail(placed[first], a)
                for b in ("lowest", "highest"):
                    both = left & _tail(placed[second], b)
                    yield Entry(f"{first}: {a} 20% + {second}: {b} 20%", both)


def forward(market: Market, horizon: int) -> Floats:
    """Return from the next open, held `horizon` sessions, open to open."""
    out = np.full_like(market.open, np.nan)
    last = len(market.open) - horizon - 1
    if last > 0:
        out[:last] = market.open[1 + horizon :][:last] / market.open[1:][:last] - 1
    return out


class Scorer:
    """One window's forward returns, transformed once and reused by every strategy."""

    def __init__(
        self, market: Market, horizons: Sequence[int] = HORIZONS, *, relative: bool = False
    ) -> None:
        self.horizons = tuple(horizons)
        self.sessions = len(market.days)
        self._returns, self._present = [], []
        for horizon in self.horizons:
            table = forward(market, horizon)
            there = np.isfinite(table)
            if relative:
                # Against the average name over the same sessions: picking, without timing.
                named = np.maximum(there.sum(axis=1, keepdims=True), 1)
                table = table - np.where(there, table, 0).sum(axis=1, keepdims=True) / named
            self._returns.append(fft.rfft(np.where(there, table, 0).astype(np.float32), axis=0))
            self._present.append(fft.rfft(there.astype(np.float32), axis=0))

    def shifts(self, mask: Mask) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
        """Mean return and trade count at every shift, horizons by shifts. Shift 0 is real."""
        moved = np.conj(fft.rfft(mask.astype(np.float32), axis=0))
        used = mask.any(axis=0)
        moved = moved[:, used]
        spectra = [np.einsum("ij,ij->i", moved, table[:, used]) for table in self._returns]
        spectra += [np.einsum("ij,ij->i", moved, table[:, used]) for table in self._present]
        lines = fft.irfft(np.array(spectra), n=self.sessions, axis=1)
        total, count = np.split(lines, 2)
        count = np.rint(count)
        with np.errstate(invalid="ignore", divide="ignore"):
            return np.where(count > 0, total / count, np.nan), count


@dataclass(frozen=True)
class Table:
    """Every strategy's score in one window. Rows are entry by horizon, long side up."""

    labels: list[str]
    horizons: list[int]
    trades: NDArray[np.float64]
    mean: NDArray[np.float64]
    #: The average over every shift: what the same trades earn at arbitrary times.
    null: NDArray[np.float64]
    z: NDArray[np.float64]
    #: Two sided, by counting shifts.
    p: NDArray[np.float64]
    #: The largest absolute z any strategy reaches, at each shift.
    best_by_shift: NDArray[np.float64]


@dataclass(frozen=True)
class Window:
    """A stretch of history to score in: its sessions and their transformed returns."""

    start: int
    stop: int
    scorer: Scorer

    @classmethod
    def over(
        cls, market: Market, start: int, stop: int, horizons=HORIZONS, *, relative: bool = False
    ) -> Window:
        return cls(start, stop, Scorer(market.between(start, stop), horizons, relative=relative))


def _judge(mask: Mask, scorer: Scorer) -> tuple[list[tuple], NDArray[np.float64]]:
    """One entry in one window: a row per horizon, and its largest |z| at each shift."""
    line, count = scorer.shifts(mask)
    active = np.flatnonzero(mask.any(axis=1))
    sessions = scorer.sessions
    distance = np.minimum(np.arange(sessions), sessions - np.arange(sessions))
    best, rows = np.zeros(sessions), []
    for row, horizon in enumerate(scorer.horizons):
        real, trades = line[row, 0], count[row, 0]
        # A shift shorter than the hold still overlaps the real trades.
        apart = (distance > horizon) & (count[row] >= 0.5 * max(trades, 1))
        drawn = line[row, apart]
        episodes = len(np.unique(active // horizon))
        enough = trades >= MIN_TRADES and episodes >= MIN_EPISODES and len(drawn) > MIN_SHIFTS
        spread = drawn.std() if enough else 0.0
        if not spread > 0:
            rows.append((trades, np.nan, np.nan, np.nan, np.nan))
            continue
        middle = drawn.mean()
        away = np.where(apart, np.abs(line[row] - middle), 0.0)
        np.maximum(best, away / spread, out=best)
        rarer = 1 + int((away[apart] >= abs(real - middle)).sum())
        rows.append((trades, real, middle, (real - middle) / spread, rarer / (len(drawn) + 1)))
    return rows, best


def score(
    found: Iterator[Entry], windows: Sequence[Window], *, workers: int = WORKERS
) -> list[Table]:
    """Score a stream of entries in every window at once, one table a window.

    Entries are built, judged and dropped a batch at a time, so ten thousand strategies
    need no more memory than a few dozen. The transforms release the interpreter lock,
    which is what makes threads worth having here.
    """
    labels: list[str] = []
    kept: list[list[tuple]] = [[] for _ in windows]
    best = [np.zeros(window.scorer.sessions) for window in windows]

    def judge(entry: Entry):
        return [_judge(entry.mask[w.start : w.stop], w.scorer) for w in windows]

    with ThreadPoolExecutor(workers) as pool:
        while batch := list(itertools.islice(found, workers * 4)):
            for entry, judged in zip(batch, pool.map(judge, batch), strict=True):
                labels.append(entry.label)
                for index, (rows, top) in enumerate(judged):
                    kept[index].extend(rows)
                    np.maximum(best[index], top, out=best[index])

    tables = []
    for window, rows, top in zip(windows, kept, best, strict=True):
        horizons = window.scorer.horizons
        columns = np.array(rows, dtype=float).reshape(-1, 5).T
        far = np.arange(len(top))
        far = np.minimum(far, len(top) - far) > max(horizons)
        tables.append(
            Table(
                labels=[label for label in labels for _ in horizons],
                horizons=list(horizons) * len(labels),
                trades=columns[0],
                mean=columns[1],
                null=columns[2],
                z=columns[3],
                p=columns[4],
                best_by_shift=top[far],
            )
        )
    return tables


def family_bar(table: Table, percentile: float = FAMILY_PERCENTILE) -> float:
    """The z the best of this whole search reaches by luck, that share of the time."""
    return float(np.percentile(table.best_by_shift, percentile))


def rank_carry(first: NDArray[np.float64], second: NDArray[np.float64]) -> float:
    """Rank correlation between two windows' scores, over strategies scored in both."""
    both = np.isfinite(first) & np.isfinite(second)
    if not both.any():
        return float("nan")
    a, b = (np.argsort(np.argsort(x[both])).astype(float) for x in (first, second))
    return float(np.corrcoef(a, b)[0, 1])


@dataclass(frozen=True, slots=True)
class Account:
    """One account trading one strategy: equal weight across open positions, else cash."""

    annual: float
    volatility: float
    sharpe: float
    drawdown: float
    #: Share of sessions with a position on.
    invested: float
    #: Average names held on those sessions.
    names: float


def account(
    market: Market, mask: Mask, horizon: int, *, short: bool = False, costs: Floats | None = None
) -> Account:
    """Run a strategy as money. `costs` is each symbol's round trip cost.

    A mean per trade ignores that trades overlap and that money sits idle, so two
    strategies with the same mean can be far apart as an account. This is the figure to
    compare with owning the market.
    """
    move = np.zeros_like(market.open)
    move[:-1] = market.open[1:] / market.open[:-1] - 1
    priced = np.isfinite(move)
    move = np.where(priced, move, 0.0)
    # A signal at close t is a position from open t+1 for `horizon` sessions.
    started = np.cumsum(mask, axis=0, dtype=np.int32)
    held = started.copy()
    held[horizon:] -= started[:-horizon]
    held = np.vstack([np.zeros((1, held.shape[1]), np.int32), held[:-1]]) * priced
    total = held.sum(axis=1, keepdims=True)
    weight = held / np.maximum(total, 1)
    daily = (weight * move).sum(axis=1) * (-1 if short else 1)
    if costs is not None:
        # What moved today beyond drift, at half the round trip each way.
        traded = np.abs(np.diff(weight, axis=0, prepend=np.zeros((1, weight.shape[1]))))
        daily = daily - (traded * (costs / 2)).sum(axis=1)
    return summarise(daily, on=total[:, 0] > 0, names=(held > 0).sum(axis=1))


def summarise(
    daily: NDArray[np.float64],
    *,
    on: Mask | None = None,
    names: NDArray[np.int64] | None = None,
    per_year: int = SESSIONS_PER_YEAR,
) -> Account:
    """Annual return, risk and worst fall of a daily return series."""
    curve = np.cumprod(1 + np.maximum(daily, -1.0))
    years = max(len(daily) / per_year, 1e-9)
    deviation = float(daily.std() * np.sqrt(per_year))
    on = np.ones(len(daily), dtype=bool) if on is None else on
    peak = np.maximum.accumulate(np.maximum(curve, 1.0))
    return Account(
        annual=float(max(curve[-1], 0.0) ** (1 / years) - 1),
        volatility=deviation,
        sharpe=float(daily.mean() * per_year / deviation) if deviation > 0 else 0.0,
        drawdown=float((curve / peak - 1).min()),
        invested=float(on.mean()),
        names=float(names[on].mean()) if names is not None and on.any() else 0.0,
    )
