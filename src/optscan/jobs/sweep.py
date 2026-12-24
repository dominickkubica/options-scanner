"""Sweep every strategy the feature set can express over stored history.

`analytics/mass.py` is the arithmetic. This loads the bars, splits them, ranks on the
first part and reports the second, and writes the result where the dashboard reads it.

Three things about reading one, in the order they matter:

- **Carry first.** If strategies that did well before the split did no better after it,
  the leaderboard is a list of coincidences and its top row is only the largest.
- **The universe was chosen in 2026.** These are names somebody found interesting this
  year, so owning all of them did better than anybody could have done at the time. Compare
  an account with `held`, the same names simply owned, and never with zero.
- **The later window has been looked at before.** Earlier studies in DECISIONS.md used the
  same years. It is a check, not an untouched test.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from optscan.analytics import mass
from optscan.analytics.premium_stats import benjamini_hochberg
from optscan.config import Settings
from optscan.logging import get_logger
from optscan.storage import db

log = get_logger(__name__)

BENCHMARK = "SPY"
FEAR = "^VIX"
DEFAULT_SPLIT = date(2022, 1, 1)
#: Sessions left out after the split, so no early trade settles inside the later window.
EMBARGO = 21
#: Strategies followed as money, best early score first.
FOLLOWED = 400
#: What a round trip costs where the stored bars cannot say.
FALLBACK_COST = 0.0047
#: A name's cost is capped here; above it the estimate is measuring volatility.
COST_RANGE = (0.0005, 0.03)
CONFIRMED_Q = 0.05
#: Rank correlations worth the words "weakly" and "clearly".
CARRY_WEAK, CARRY_CLEAR = 0.1, 0.3
RESULT = "sweep.json"
STALE_DAYS = 6


@dataclass(frozen=True, slots=True)
class Row:
    """One strategy, early window against late."""

    strategy: str
    direction: str
    hold: int
    trades: int
    #: Per trade, above what the same trades earn at arbitrary times. Before cost.
    edge_before: float
    edge_after: float
    z_before: float
    z_after: float
    #: q after correcting for every strategy followed.
    q_after: float | None
    #: Annual return of the account after costs, early and late.
    annual_before: float
    annual_after: float
    sharpe_after: float
    drawdown_after: float
    invested: float
    verdict: str


def load_market(settings: Settings, source: str | None = None) -> mass.Market:
    """Every symbol's daily bars as matrices, from the source holding the most of them."""
    with db.session(settings.sqlite_path) as conn:
        source = source or _widest_source(conn)
        rows = pd.read_sql_query(
            "SELECT symbol, session_date, open, high, low, close, volume FROM vendor_daily "
            "WHERE source = ?",
            conn,
            params=(source,),
        )
    if rows.empty:
        raise ValueError("No daily bars are stored. Run `optscan prices` first.")
    grid = rows.pivot(index="session_date", columns="symbol")
    parts = {
        name: grid[name].to_numpy(np.float32) for name in ("open", "high", "low", "close", "volume")
    }
    days = pd.to_datetime(grid.index).to_numpy()
    return mass.unbroken(mass.Market(days=days, symbols=tuple(grid["close"].columns), **parts))


def _widest_source(conn: sqlite3.Connection) -> str | None:
    row = conn.execute(
        "SELECT source FROM vendor_daily GROUP BY source ORDER BY COUNT(DISTINCT symbol) DESC"
    ).fetchone()
    return row[0] if row else None


def fear_line(settings: Settings, market: mass.Market) -> np.ndarray | None:
    """The VIX close for each session, or None when none is stored."""
    with db.session(settings.sqlite_path) as conn:
        rows = conn.execute(
            "SELECT session_date, close FROM vol_index WHERE index_symbol = ?", (FEAR,)
        ).fetchall()
    if not rows:
        return None
    line = pd.Series({pd.Timestamp(row[0]): row[1] for row in rows}).sort_index()
    return line.reindex(pd.DatetimeIndex(market.days)).ffill(limit=3).to_numpy(np.float32)


def spread_costs(market: mass.Market) -> np.ndarray:
    """Each symbol's round trip cost, by Corwin and Schultz over the whole matrix.

    The same estimator as `analytics/costs.py`, which walks one symbol at a time.
    """
    high, low, close = market.high, market.low, market.close
    before = mass.lag(close, 1)
    # Remove the overnight jump, which is not part of anybody's spread.
    up, down = np.maximum(before - high, 0), np.maximum(low - before, 0)
    high, low = high + up - down, low + up - down
    with np.errstate(invalid="ignore", divide="ignore"):
        single = np.log(high / low) ** 2
        beta = single + mass.lag(single, 1)
        both_high = np.fmax(high, mass.lag(high, 1))
        both_low = np.fmin(low, mass.lag(low, 1))
        gamma = np.log(both_high / both_low) ** 2
        root = 3 - 2 * np.sqrt(2)
        alpha = (np.sqrt(2 * beta) - np.sqrt(beta)) / root - np.sqrt(gamma / root)
        spread = 2 * (np.exp(alpha) - 1) / (1 + np.exp(alpha))
    known = np.isfinite(spread).sum(axis=0) > mass.SESSIONS_PER_YEAR
    average = np.nanmean(np.where(known, np.maximum(spread, 0), 0), axis=0)
    return np.where(known, np.clip(average, *COST_RANGE), FALLBACK_COST).astype(np.float32)


def run_sweep(
    settings: Settings,
    *,
    split: date = DEFAULT_SPLIT,
    followed: int = FOLLOWED,
    market: mass.Market | None = None,
    pairs: bool = True,
    relative: bool = False,
) -> dict:
    """Score everything before `split`, follow the best after it. Returns the report.

    `relative` scores each trade against the average name over the same sessions, which
    asks whether a rule picks stocks rather than whether it picks moments to be invested.
    """
    started = time.perf_counter()
    market = market or load_market(settings)
    cut = int(np.searchsorted(market.days, np.datetime64(split)))
    known = mass.features(market)
    when = mass.regimes(market, BENCHMARK, fear_line(settings, market))
    early = mass.Window.over(market, 0, cut, relative=relative)
    late = mass.Window.over(market, cut + EMBARGO, len(market.days), relative=relative)
    before, after = mass.score(mass.entries(known, when, pairs=pairs), [early, late])

    scored = np.isfinite(before.z)
    order = np.argsort(-np.where(scored, np.abs(before.z), -1))
    chosen = [int(i) for i in order[:followed] if scored[i] and np.isfinite(after.z[i])]
    rows = _follow(market, known, when, pairs, before, after, chosen, early, late)
    held = {
        name: asdict(_owned(market.between(window.start, window.stop)))
        for name, window in (("before", early), ("after", late))
    }
    bar = mass.family_bar(before)
    carry = mass.rank_carry(before.z, after.z)
    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "strategies": int(scored.sum()) * 2,
        "symbols": len(market.symbols),
        "split": split.isoformat(),
        "first_day": str(market.days[0])[:10],
        "last_day": str(market.days[-1])[:10],
        "luck_bar": bar,
        "past_luck_bar": int((np.abs(before.z[scored]) > bar).sum()),
        "carry": carry,
        "relative": relative,
        "followed": len(rows),
        "beat_owning": sum(row.annual_after > held["after"]["annual"] for row in rows),
        "held": held,
        "rows": [asdict(row) for row in rows],
        "seconds": round(time.perf_counter() - started, 1),
    }
    report["notes"] = _notes(report)
    log.info("sweep finished", strategies=report["strategies"], seconds=report["seconds"])
    return report


def _follow(  # noqa: PLR0917
    market, known, when, pairs, before, after, chosen, early, late
) -> list[Row]:
    """The chosen strategies as accounts. Masks are rebuilt, since scoring dropped them."""
    wanted: dict[str, list[int]] = {}
    for index in chosen:
        wanted.setdefault(before.labels[index], []).append(index)
    costs = spread_costs(market.between(0, early.stop))
    halves = [market.between(w.start, w.stop) for w in (early, late)]
    # One sided from here: the direction was fixed by the early window.
    signs = {i: 1 if before.z[i] > 0 else -1 for i in chosen}
    one_sided = [
        after.p[i] / 2 if after.z[i] * signs[i] > 0 else 1 - after.p[i] / 2 for i in chosen
    ]
    qs = dict(zip(chosen, benjamini_hochberg(one_sided), strict=True))
    bar = mass.family_bar(before)
    rows = []
    for entry in mass.entries(known, when, pairs=pairs):
        for index in wanted.get(entry.label, ()):
            sign, hold = signs[index], before.horizons[index]
            money = [
                mass.account(half, entry.mask[w.start : w.stop], hold, short=sign < 0, costs=costs)
                for half, w in zip(halves, (early, late), strict=True)
            ]
            edge = [sign * (t.mean[index] - t.null[index]) for t in (before, after)]
            q = qs[index]
            verdict = "faded"
            if q is not None and q < CONFIRMED_Q:
                verdict = "held up" if abs(before.z[index]) > bar else "lead"
            elif edge[1] > 0:
                verdict = "unclear"
            rows.append(
                Row(
                    strategy=entry.label,
                    direction="long" if sign > 0 else "short",
                    hold=hold,
                    trades=int(before.trades[index] + after.trades[index]),
                    edge_before=float(edge[0]),
                    edge_after=float(edge[1]),
                    z_before=float(sign * before.z[index]),
                    z_after=float(sign * after.z[index]),
                    q_after=q,
                    annual_before=money[0].annual,
                    annual_after=money[1].annual,
                    sharpe_after=money[1].sharpe,
                    drawdown_after=money[1].drawdown,
                    invested=money[1].invested,
                    verdict=verdict,
                )
            )
    standing = {"held up": 0, "lead": 1, "unclear": 2, "faded": 3}
    return sorted(rows, key=lambda row: (standing[row.verdict], -row.annual_after))


def _owned(market: mass.Market) -> mass.Account:
    """Owning every name in equal parts, the thing a strategy has to beat."""
    return mass.account(market, np.isfinite(market.close), 1)


def _notes(report: dict) -> list[str]:
    held_up = sum(row["verdict"] == "held up" for row in report["rows"])
    leads = sum(row["verdict"] == "lead" for row in report["rows"])
    carry = report["carry"]
    said = "clearly" if carry >= CARRY_CLEAR else "weakly" if carry >= CARRY_WEAK else "barely"
    if carry <= -CARRY_WEAK:
        said = "backwards"
    return [
        f"{report['strategies']:,} strategies, ranked before {report['split']} and checked after.",
        f"Rankings carried over {said} (correlation {carry:+.2f}).",
        f"{held_up} beat the luck of the whole search early and kept working. "
        f"{leads} more kept working but could have been luck early.",
        f"Of the {report['followed']} best early strategies, {report['beat_owning']} then beat "
        "simply owning every name, after costs.",
        "The names were picked in 2026, so owning them all looks better than it could have "
        "been. Compare each account with owning everything, not with zero.",
    ]


def result_path(settings: Settings) -> Path:
    return Path(settings.sqlite_path).parent / RESULT


def save(settings: Settings, report: dict) -> Path:
    path = result_path(settings)
    path.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return path


def is_stale(settings: Settings) -> bool:
    """Whether the saved sweep is a week old, or missing."""
    report = latest(settings)
    if report is None:
        return True
    age = datetime.now(UTC) - datetime.fromisoformat(report["generated_at"])
    return age.days >= STALE_DAYS


def latest(settings: Settings) -> dict | None:
    """The last saved sweep, or None before the first."""
    path = result_path(settings)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
