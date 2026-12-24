"""Calendar and cycle effects across markets, registered before running (2026-12-23).

Two questions. Do the textbook calendar effects still pay after they were published? And
does any other slot in the calendar, for any of some seventy funds and indexes, stand out
from a search of all of them?

## Registered before running

Data: Yahoo daily bars, adjusted for dividends and splits. Weights are set from the calendar
or from closes already printed, and earn the next close to close. Idle money earns the
T-bill rate less 0.3%. Costs are per side: 1bp for the largest funds, 3bp sector and country
funds, 5bp commodity and volatility funds, 10bp bitcoin. Shorts pay 1% a year to borrow.

Part A, one row per published effect, in its published direction, judged only on data after
its publication year (earlier data is shown as "before"):

  turn of month (Ariel 1987; Lakonishok and Smidt 1988): last day and first three. SPY
  pre-holiday (Ariel 1990): the session before a scheduled market holiday. SPY
  Santa rally (Hirsch 1972): last five sessions of the year, first two of the next. S&P
  sell in May (Bouman and Jacobsen 2002): November to April only. SPY, and ten countries
  FOMC day (Lucca and Moench, circulated 2011): close before to close of the scheduled day
  FOMC even weeks (Cieslak et al., circulated 2014): weeks 0, 2, 4, 6 of the cycle
  expiry week (Stivers and Sun 2013): Monday to Friday of the third Friday's week
  overnight (Cooper et al. 2008): held close to open only. SPY, QQQ, IWM
  Monday (French 1980): out on Mondays. Turnaround Tuesday: Tuesday after a down Monday
  January small caps (Keim 1983): long IWM, short SPY, January
  Treasuries at month end (Hartley and Schwarz 2019): long TLT, last five sessions
  30 year auctions (Lou, Yan, Zhang 2013): short TLT five sessions into it, long five after
  gold in autumn (Baur 2013): September and November
  gas: long UNG March to June. grains: long CORN and SOYB December to May (Hirsch almanac)
  volatility roll (Simon and Campasano 2014): long SVXY, or short VIXY, while VIX < VIX3M
  GLD against SLV: against a two sigma move in their 60 day ratio, until it crosses back
  sector momentum (Moskowitz and Grinblatt 1999): top three of nine by 12-1 month return
  dual momentum (Antonacci 2012): SPY or EFA by 12 month return, else AGG
  60/40 with trend (Faber 2007): SPY and IEF, each only above its 10 month average

Judged by excess over T-bills against the same weights at every circular shift of the
calendar, which keeps how long and how much was held and moves only when. Confirmed needs a
Benjamini-Hochberg q < 0.10 across Part A, a net account ahead of T-bills, and either a
higher return than holding the same asset or a higher return per unit of worst fall. A lead
is p < 0.10 with the same account conditions. Anything else is no edge.

Part B, the sweep: every fund and index, times every slot (ten sessions each side of the
month end, weekday, month, week of year, five sessions around holidays, expiry, and Fed
days), times holds of 1, 2, 3, 5, 10, 21 and 63 sessions, both directions. Chosen on data to
the end of 2014, confirmed from 2015. The bar is the 95th percentile of the best |z| any cell
reaches when the calendar is shifted. Confirmed: past that bar early and one sided q < 0.05
late across the cells that passed.

Left out on purpose: Yahoo's continuous futures, whose series jump at each roll, on the same
sessions every month, which is a calendar effect nobody can earn (the size is printed); and
its currency closes, which are stamped at inconsistent hours. The funds stand in for both.

## Changed after the first run (which had already been read)

  - Two meetings spanning a month end (1995, 1998, 2012) were missed by the date reader, and
    one 2003 pre-meeting was counted. Fixed.
  - CPER has two bad prints (2014-12-04, 2015-02-02). A close a quarter away from both its
    neighbours is now treated as missing, except in volatility funds and crypto.
  - The first luck bar (6.82) was set by slots with a dozen episodes, whose shifted scores
    have fat tails, so no well sampled cell could pass it. A second bar covers only cells with
    60 early episodes or more. It was added after seeing the first, so a pass on it is a lead.
  - Stress rows for the effects that passed: acted on one session late, at triple cost, and in
    three equal parts; Turnaround Tuesday against buying after any down day; and IWM for ten
    sessions from three before the last session ahead of a holiday, picked out of the sweep.

Run:  python scripts/studies/cycle_study.py <data folder>
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pandas_market_calendars as mcal
from scipy import fft

from optscan.analytics.premium_stats import benjamini_hochberg

CHEAP = {"SPY", "QQQ", "IWM", "DIA", "TLT", "IEF", "GLD", "VTI", "AGG", "SHY", "BIL", "HYG", "LQD"}
BORROW = 0.01
#: A pre-meeting in 2003, and the unscheduled and cancelled meetings of March 2020.
DROPPED = set(pd.to_datetime(["2003-09-15", "2020-03-02", "2020-03-15", "2020-03-18"]))
BAD = 0.25
WELL_SAMPLED = 60
YEAR = 252
HOLDS = (1, 2, 3, 5, 10, 21, 63)
SPLIT = pd.Timestamp("2015-01-01")
MIN_EPISODES = 10
#: Closures nobody could have known about the session before.
UNPLANNED = pd.to_datetime(
    [
        "1994-04-26",
        "2001-09-10",
        "2004-06-10",
        "2006-12-29",
        "2012-10-26",
        "2018-12-04",
        "2025-01-08",
    ]
)
COUNTRIES = ["EWJ", "EWG", "EWU", "EWC", "EWA", "EWZ", "EWH", "EWY", "EWT", "EWQ"]
SECTORS = ["XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY"]


def side_cost(symbol: str, group: str) -> float:
    if symbol in CHEAP or group == "index":
        return 0.0001
    return {"commodity": 0.0005, "vol": 0.0005, "crypto": 0.001}.get(group, 0.0003)


def load(folder: Path):
    raw = pd.read_parquet(folder / "prices.parquet")
    raw = raw.drop_duplicates(["symbol", "day"])
    grid = raw.pivot(index="day", columns="symbol")
    days = grid.index[grid["close"]["^GSPC"].notna()]
    close, adjusted = grid["close"], grid["adj_close"]
    held = [g for g in ("index", "etf", "sector", "country", "bond", "commodity", "vol", "crypto")]
    groups = raw.groupby("symbol").group.first()
    names = [s for s in groups.index if groups[s] in held and not s.startswith("^VIX")]
    # A close missing on a New York session is a foreign holiday: no move, not a gap.
    line = adjusted[names].where(adjusted[names] > 0).reindex(days)
    inside = line.ffill(limit=5).where(line.bfill().notna())
    odd = ((inside / inside.shift(1) - 1).abs() > BAD) & (
        (inside / inside.shift(-1) - 1).abs() > BAD
    )
    odd &= (inside.shift(-1) / inside.shift(1) - 1).abs() < BAD / 4
    odd[[name for name in names if groups[name] in {"vol", "crypto"}]] = False
    print(
        "bad prints dropped:",
        [(str(day.date()), name) for day, name in odd.stack()[lambda x: x].index],
    )
    inside = inside.mask(odd).ffill(limit=1)
    moves = inside.pct_change(fill_method=None)
    ratio = (adjusted / close)[names].reindex(days)
    night = grid["open"][names].reindex(days) * ratio / line.shift(1) - 1
    bill = grid["close"]["^IRX"].reindex(days).ffill() / 100 / YEAR
    fear = grid["close"][["^VIX", "^VIX3M"]].reindex(days).ffill(limit=3)
    return days, moves, night, line.ffill(limit=5), bill.fillna(0), fear, groups, grid


def calendar(days: pd.DatetimeIndex, folder: Path) -> pd.DataFrame:
    """Every slot a session falls in. Knows the next month's sessions, as a trader does."""
    ahead = mcal.get_calendar("NYSE").valid_days(days[-1] + pd.Timedelta(days=1), "2027-02-15")
    whole = days.append(pd.DatetimeIndex(ahead).tz_localize(None))
    table = pd.DataFrame(index=whole)
    month = whole.to_period("M")
    order = pd.Series(1, index=whole).groupby(month)
    table["from_start"] = order.cumsum()
    table["from_end"] = order.transform("size") - table.from_start + 1
    table["weekday"], table["month"] = whole.weekday, whole.month
    table["week"] = whole.isocalendar().week.to_numpy().clip(max=52)
    weekdays = pd.bdate_range(whole[0], whole[-1])
    closed = weekdays.difference(whole)
    before = whole[whole.searchsorted(closed) - 1].unique().difference(UNPLANNED)
    table["holiday"] = offsets(whole, before)
    fridays = pd.date_range(whole[0], whole[-1], freq="WOM-3FRI")
    expiry = whole[np.clip(whole.searchsorted(fridays, side="right") - 1, 0, None)]
    table["expiry"] = offsets(whole, expiry)
    fed = fed_days(folder)
    table["fed"] = offsets(whole, whole.intersection(fed))
    marks = whole.searchsorted(fed[fed <= whole[-1]])
    last = np.full(len(whole), -999)
    for mark in marks:
        # Week 0 starts the session before the announcement.
        start = max(mark - 1, 0)
        last[start:] = np.arange(len(whole) - start)
    table["fed_week"] = np.where(last >= 0, last // 5, -1)
    return table.loc[days]


def offsets(whole: pd.DatetimeIndex, events: pd.DatetimeIndex, reach: int = 5) -> np.ndarray:
    """Sessions from the nearest event, -5 to 5, else 99. Nearer events win."""
    out = np.full(len(whole), 99)
    at = whole.get_indexer(events)
    for away in sorted(range(-reach, reach + 1), key=abs, reverse=True):
        where = at + away
        out[where[(where >= 0) & (where < len(whole))]] = away
    return out


def fed_days(folder: Path) -> pd.DatetimeIndex:
    """Last day of every scheduled meeting, from the Federal Reserve's own pages."""
    pages = json.loads((folder / "fomc_raw.json").read_text())
    found = []
    pattern = r"<h5[^>]*>\s*([^<]*?)\s+Meeting - (\d{4})"
    for year, page in pages.items():
        if year == "cur":
            continue
        for span, when in re.findall(pattern, page):
            # "January 31-February 1" and "January 30-31" both end on their last number.
            name = re.findall(r"[A-Z][a-z]+", span)[-1]
            found.append((when, name, re.findall(r"\d+", span)[-1], True))
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", pages["cur"]))
    blocks = re.split(r"(\d{4}) FOMC Meetings", text)
    months = "January|February|March|April|May|June|July|August|September|October|November|December"
    short = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
    each = (
        rf"((?:{months}|{short})(?:/(?:{months}|{short}))?) (\d+)(?:-(\d+))?\*?(?= )(?! ?,)(?!\d)"
    )
    for when, block in zip(blocks[1::2], blocks[2::2], strict=True):
        clean = re.sub(r"\(Released [^)]*\)", "", block)
        for name, _first, last in re.findall(each, clean):
            if last:
                found.append((when, name.split("/")[-1], last, True))
    out = []
    for when, name, day, _ in found:
        try:
            out.append(pd.Timestamp(f"{name[:3]} {day} {when}"))
        except ValueError:
            continue
    return pd.DatetimeIndex(sorted(set(out) - DROPPED))


def account(weights: pd.DataFrame, moves: pd.DataFrame, bill: pd.Series, costs: pd.Series):
    """Daily net return of a set of weights, with idle money in bills."""
    weights = weights.where(moves[weights.columns].notna(), 0.0)
    earned = (weights * moves[weights.columns].fillna(0)).sum(axis=1)
    long, short = weights.clip(lower=0).sum(axis=1), -weights.clip(upper=0).sum(axis=1)
    idle = (1 - long).clip(lower=0)
    turned = (weights.diff().abs().fillna(weights.abs()) * costs[weights.columns]).sum(axis=1)
    return earned + idle * (bill - 0.003 / YEAR).clip(lower=0) - short * BORROW / YEAR - turned


def figures(daily: pd.Series) -> dict:
    curve = (1 + daily).cumprod()
    years = len(daily) / YEAR
    peak = curve.cummax().clip(lower=1)
    return {
        "annual": round(float(curve.iloc[-1] ** (1 / years) - 1), 4),
        "worst": round(float((curve / peak - 1).min()), 3),
        "sharpe": round(float(daily.mean() / daily.std() * YEAR**0.5), 2),
    }


def shift_p(weights: pd.DataFrame, moves: pd.DataFrame, bill: pd.Series) -> float:
    """Share of circular shifts of the calendar whose excess return is at least the real one."""
    over = moves[weights.columns].sub(bill, axis=0).fillna(0).to_numpy()
    lined = np.conj(fft.rfft(weights.fillna(0).to_numpy(), axis=0)) * fft.rfft(over, axis=0)
    scores = fft.irfft(lined.sum(axis=1), n=len(over))
    return float((1 + (scores[5:-5] >= scores[0] - 1e-12).sum()) / (len(scores) - 9))


def textbook(days, moves, night, line, bill, fear, cal, folder):  # noqa: PLR0915, PLR0917
    """Every Part A effect: name, publication year, weights, returns table, what to hold."""

    def on(mask, *names, sign=1.0):
        flag = np.asarray(mask, dtype=float) * sign
        return pd.DataFrame({name: flag / len(names) for name in names}, index=days)

    month_end = pd.Series(cal.from_end == 1, index=days)
    out = []

    def add(name, year, weights, hold, table=None):
        out.append((name, year, weights, moves if table is None else table, hold))

    turn = (cal.from_end == 1) | (cal.from_start <= 3)
    add("Turn of month, SPY", 1988, on(turn, "SPY"), "SPY")
    add("Turn of month, S&P index", 1988, on(turn, "^GSPC"), "^GSPC")
    add("Before holidays, SPY", 1990, on(cal.holiday == 0, "SPY"), "SPY")
    santa = ((cal.month == 12) & (cal.from_end <= 5)) | ((cal.month == 1) & (cal.from_start <= 2))
    add("Santa rally, S&P index", 1972, on(santa, "^GSPC"), "^GSPC")
    winter = cal.month.isin([11, 12, 1, 2, 3, 4])
    add("Sell in May, SPY", 2002, on(winter, "SPY"), "SPY")
    add("Sell in May, ten countries", 2002, on(winter, *COUNTRIES), COUNTRIES)
    add("Fed day, SPY", 2011, on(cal.fed == 0, "SPY"), "SPY")
    add("Fed even weeks, SPY", 2014, on(cal.fed_week.isin([0, 2, 4, 6]), "SPY"), "SPY")
    week = cal.expiry.between(-4, 0) & (cal.weekday >= 0)
    add("Expiry week, SPY", 2013, on(week, "SPY"), "SPY")
    for name in ("SPY", "QQQ", "IWM"):
        add(f"Overnight only, {name}", 2008, on(np.ones(len(days)), name), name, night)
    add("Skip Mondays, SPY", 1980, on(cal.weekday != 0, "SPY"), "SPY")
    fell = moves.SPY.shift(1) < 0
    add("Turnaround Tuesday, SPY", 1993, on(fell & (cal.weekday == 1), "SPY"), "SPY")
    small = on(cal.month == 1, "IWM").join(on(cal.month == 1, "SPY", sign=-1))
    add("January small caps, IWM-SPY", 1983, small, "SPY")
    add("Month end Treasuries, TLT", 2019, on(cal.from_end <= 5, "TLT"), "TLT")
    sold = json.loads((folder / "bond_auctions.json").read_text())
    when = {
        row["auction_date"]
        for row in sold
        if "30" in (row["original_security_term"] or row["security_term"])
    }
    near = offsets(days, days.intersection(pd.to_datetime(sorted(when))))
    auction = on((near >= -4) & (near <= 0), "TLT", sign=-1) + on((near >= 1) & (near <= 5), "TLT")
    add("30 year auctions, TLT", 2013, auction, "TLT")
    add("Gold in Sep and Nov, GLD", 2013, on(cal.month.isin([9, 11]), "GLD"), "GLD")
    add("Gas Mar to Jun, UNG", 2007, on(cal.month.isin([3, 4, 5, 6]), "UNG"), "UNG")
    crops = cal.month.isin([12, 1, 2, 3, 4, 5])
    add("Grains Dec to May", 2010, on(crops, "CORN", "SOYB"), ["CORN", "SOYB"])
    calm = (fear["^VIX"] < fear["^VIX3M"]).shift(1, fill_value=False)
    add("Volatility roll, SVXY", 2014, on(calm, "SVXY"), "SVXY")
    add("Volatility roll, short VIXY", 2014, on(calm, "VIXY", sign=-1), "SVXY")
    add("Always long SVXY", 2014, on(np.ones(len(days)), "SVXY"), "SPY")
    ratio = np.log(line.GLD / line.SLV)
    score = ((ratio - ratio.rolling(60).mean()) / ratio.rolling(60).std()).to_numpy()
    stance, side = np.zeros(len(days)), 0
    for index, value in enumerate(score):
        if side and value * side >= 0:
            side = 0
        if abs(np.nan_to_num(value)) >= 2:
            side = -int(np.sign(value))
        stance[index] = side
    stance = pd.Series(stance, index=days).shift(1).fillna(0)
    add("GLD against SLV", 2006, pd.DataFrame({"GLD": stance / 2, "SLV": -stance / 2}), "GLD")

    past = line.shift(21) / line.shift(252) - 1
    place = past[SECTORS].rank(axis=1, ascending=False)
    monthly = ((place <= 3) / 3).where(month_end).ffill().shift(1).fillna(0)
    add("Sector momentum, top 3 of 9", 1999, monthly, SECTORS)
    year = line / line.shift(252) - 1
    ready = month_end & year[["SPY", "EFA"]].notna().all(axis=1)
    bills = bill.rolling(252).sum()
    best = year[["SPY", "EFA"]].max(axis=1)
    pick = pd.DataFrame(0.0, index=days, columns=["SPY", "EFA", "AGG"])
    pick["SPY"] = ((year.SPY >= year.EFA) & (best > bills)).astype(float)
    pick["EFA"] = ((year.SPY < year.EFA) & (best > bills)).astype(float)
    pick["AGG"] = (best <= bills).astype(float)
    dual = pick.where(ready).ffill().shift(1).fillna(0)
    add("Dual momentum, SPY/EFA/AGG", 2012, dual, "SPY")
    above = line[["SPY", "IEF"]] > line[["SPY", "IEF"]].rolling(210).mean()
    trend = (above * [0.6, 0.4]).where(month_end).ffill().shift(1).fillna(0)
    add("60/40 with trend", 2007, trend, ["SPY", "IEF"])
    return out


def part_a(days, moves, night, line, bill, fear, cal, costs, folder) -> list[dict]:  # noqa: PLR0917
    rows = []
    for name, year, weights, table, hold in textbook(
        days, moves, night, line, bill, fear, cal, folder
    ):
        known = moves[weights.columns].notna().all(axis=1)
        start = known.idxmax()
        after = (days >= start) & (days >= pd.Timestamp(f"{year + 1}-01-01"))
        before = (days >= start) & ~after
        overnight = table is night
        spent = costs * (2 if overnight else 1)
        if overnight:
            # In and out every session, which the change in weights does not show.
            daily = (
                weights.iloc[:, 0] * table[weights.columns[0]].fillna(0) - spent[weights.columns[0]]
            )
        else:
            daily = account(weights, table, bill, costs)
        holders = [hold] if isinstance(hold, str) else hold
        owned = moves[holders].mean(axis=1).fillna(0)
        row = {
            "effect": name,
            "published": year,
            "from": str(days[after][0].date()),
            "after": figures(daily[after]),
            "held": figures(owned[after]),
            "bills": figures(bill[after])["annual"],
            "invested": round(float((weights[after].abs().sum(axis=1) > 0).mean()), 2),
            "p": round(shift_p(weights[after], table[after], bill[after]), 4)
            if not overnight
            else None,
        }
        if overnight:
            # Against the same asset by day: do nights earn more than days?
            day = (1 + moves[hold]) / (1 + night[hold]) - 1
            gap = (night[hold] - day)[after].dropna()
            weekly = gap.groupby(gap.index.to_period("M")).mean()
            draw = np.random.default_rng(0).choice([-1, 1], size=(10000, len(weekly)))
            row["p"] = round(float(((draw * weekly.to_numpy()).mean(1) >= weekly.mean()).mean()), 4)
        if before.sum() > 2 * YEAR:
            row["before"] = figures(daily[before])
            if not overnight:
                row["p_before"] = round(shift_p(weights[before], table[before], bill[before]), 4)
        rows.append(row)
    for row, q in zip(rows, benjamini_hochberg([r["p"] for r in rows]), strict=True):
        row["q"] = round(q, 3)
        got, held = row["after"], row["held"]
        good = got["annual"] > row["bills"] and (
            got["annual"] > held["annual"]
            or got["annual"] / abs(got["worst"]) > held["annual"] / abs(held["worst"])
        )
        row["verdict"] = (
            "confirmed" if good and q < 0.10 else "lead" if good and row["p"] < 0.10 else "no edge"
        )
    return sorted(rows, key=lambda r: r["p"])


def stress(days, moves, night, line, bill, fear, cal, costs, folder) -> dict:  # noqa: PLR0917
    """The effects that passed, handled worse, and in three parts."""
    out = {}
    after_fall = pd.DataFrame({"SPY": (moves.SPY.shift(1) < 0).astype(float)}, index=days)
    names = {"Turnaround Tuesday, SPY", "Santa rally, S&P index", "Volatility roll, SVXY"}
    names |= {"Month end Treasuries, TLT", "Sell in May, ten countries", "Turn of month, SPY"}
    names |= {"Volatility roll, short VIXY"}
    rules = textbook(days, moves, night, line, bill, fear, cal, folder)
    rules.append(("Any day after a fall, SPY", 1993, after_fall, moves, "SPY"))
    near = (cal.holiday == -3).astype(float).rolling(10, min_periods=1).max()
    holidays = pd.DataFrame({"IWM": near}, index=days)
    rules.append(("Around holidays, IWM", 2014, holidays, moves, "IWM"))
    for name, year, weights, table, _ in rules:
        if name not in names and not name.startswith(("Any day", "Around")):
            continue
        live = days >= max(
            moves[weights.columns].notna().all(axis=1).idxmax(), pd.Timestamp(f"{year + 1}-01-01")
        )
        plain = account(weights, table, bill, costs)[live]
        thirds = np.array_split(np.arange(len(plain)), 3)
        out[name] = {
            "plain": figures(plain),
            "one_session_late": figures(
                account(weights.shift(1).fillna(0), table, bill, costs)[live]
            ),
            "triple_cost": figures(account(weights, table, bill, costs * 3)[live]),
            "over_bills_by_third": [
                round(float((plain - bill[live]).iloc[part].mean() * YEAR), 4) for part in thirds
            ],
            "p_by_third": [
                round(shift_p(weights[live].iloc[k], table[live].iloc[k], bill[live].iloc[k]), 3)
                for k in thirds
            ],
        }
    return out


def slots(cal: pd.DataFrame):
    """The first session of each slot. A hold starts at the close before it."""
    for side in ("from_start", "from_end"):
        for index in range(1, 11):
            yield f"{side.replace('_', ' ')} of month, session {index}", cal[side] == index
    for day, name in enumerate(("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")):
        yield f"every {name}", cal.weekday == day
    for index in range(1, 13):
        yield f"start of month {index}", (cal.month == index) & (cal.from_start == 1)
    fresh = cal.week != cal.week.shift(1)
    for index in range(1, 53):
        yield f"start of week {index}", (cal.week == index) & fresh
    for name in ("holiday", "expiry", "fed"):
        for index in range(-5, 6):
            yield f"{name} {index:+d}", cal[name] == index


def part_b(days, moves, bill, cal, costs) -> dict:  # noqa: PLR0915
    halves = {"early": np.array(days < SPLIT), "late": np.array(days >= SPLIT)}
    logs = np.log1p(moves.clip(lower=-0.99))
    named = list(slots(cal))
    kept, best = {}, None
    for half, flag in halves.items():
        # The first few sessions go, so that the length divides into small factors.
        flag[np.flatnonzero(flag)[: flag.sum() - fft.prev_fast_len(int(flag.sum()))]] = False
        part = logs[flag]
        count = len(part)
        total = part.fillna(0).cumsum().to_numpy()
        there = part.notna().to_numpy()
        masks = np.array([mask[flag].to_numpy(dtype=np.float32) for _, mask in named])
        turned = np.conj(fft.rfft(masks, axis=1))
        away = np.minimum(np.arange(count), count - np.arange(count))
        top, thick = np.zeros(count), np.zeros(count)
        for hold in HOLDS:
            ahead = np.full(total.shape, np.nan)
            padded = np.vstack([np.zeros((1, total.shape[1])), total])
            ahead[: count - hold + 1] = np.expm1(padded[hold:] - padded[:-hold])
            ok = there.copy()
            ok[count - hold + 1 :] = False
            ahead = np.where(ok, ahead, 0)
            lined, seen = fft.rfft(ahead, axis=0), fft.rfft(ok.astype(float), axis=0)
            for index, (name, _) in enumerate(named):
                sums = fft.irfft(turned[index][:, None] * lined, n=count, axis=0)
                number = np.rint(fft.irfft(turned[index][:, None] * seen, n=count, axis=0))
                enough = number >= np.maximum(0.6 * number[0], MIN_EPISODES * 0.6)
                enough &= (away > hold)[:, None]
                with np.errstate(invalid="ignore", divide="ignore"):
                    mean = np.where(enough, sums / number, np.nan)
                    real = sums[0] / number[0]
                usable = (number[0] >= MIN_EPISODES) & (enough.sum(axis=0) > 250)
                if not usable.any():
                    continue
                with np.errstate(invalid="ignore"):
                    middle = np.nanmean(mean[:, usable], axis=0)
                    spread = np.nanstd(mean[:, usable], axis=0)
                    each = np.abs(mean[:, usable] - middle) / spread
                    top = np.fmax(top, np.nanmax(np.nan_to_num(each), axis=1))
                    many = number[0, usable] >= WELL_SAMPLED
                    if many.any():
                        thick = np.fmax(thick, np.nanmax(np.nan_to_num(each[:, many]), axis=1))
                    rarer = (each >= np.abs(real[usable] - middle) / spread).sum(axis=0)
                    drawn = np.isfinite(each).sum(axis=0)
                for slot, asset in enumerate(np.flatnonzero(usable)):
                    kept.setdefault((name, hold, moves.columns[asset]), {})[half] = (
                        (real[asset] - middle[slot]) / spread[slot],
                        real[asset],
                        middle[slot],
                        (1 + rarer[slot]) / (1 + drawn[slot]),
                        int(number[0, asset]),
                    )
        if half == "early":
            best = float(np.percentile(top[away > max(HOLDS)], 95))
            sampled = float(np.percentile(thick[away > max(HOLDS)], 95))
    both = {key: value for key, value in kept.items() if len(value) == 2}
    frame = pd.DataFrame(
        [(*key, *value["early"], *value["late"]) for key, value in both.items()],
        columns=[
            "slot",
            "hold",
            "asset",
            "z_early",
            "mean_early",
            "null_early",
            "p_early",
            "n_early",
            "z_late",
            "mean_late",
            "null_late",
            "p_late",
            "n_late",
        ],
    )
    ranks = frame[["z_early", "z_late"]].rank()
    carry = float(ranks.corr().iloc[0, 1])
    sign = np.sign(frame.z_early)
    frame["direction"] = np.where(sign > 0, "long", "short")
    agree = frame.z_late * sign > 0
    frame["p_one"] = np.where(agree, frame.p_late / 2, 1 - frame.p_late / 2)
    frame["past_bar"] = frame.z_early.abs() > best
    frame["past_second"] = (frame.z_early.abs() > sampled) & (frame.n_early >= WELL_SAMPLED)
    order = frame.reindex(frame.z_early.abs().sort_values(ascending=False).index)
    leaders = order.head(max(int(frame.past_bar.sum()), 60)).copy()
    leaders["q"] = benjamini_hochberg(list(leaders.p_one))
    lookup = dict(named)
    rows = []
    for row in leaders.itertuples():
        start = lookup[row.slot].to_numpy()
        held = np.zeros(len(days))
        for step in range(row.hold):
            held[step:] = np.maximum(held[step:], start[: len(days) - step])
        weights = pd.DataFrame(
            {row.asset: held * (1 if row.direction == "long" else -1)}, index=days
        )
        late = halves["late"]
        daily = account(weights, moves, bill, costs)[late]
        live = moves[row.asset][late].notna()
        rows.append(
            {
                "asset": row.asset,
                "slot": row.slot,
                "hold": row.hold,
                "direction": row.direction,
                "z_early": round(row.z_early, 2),
                "z_late": round(row.z_late * (1 if row.direction == "long" else -1), 2),
                "episodes": [row.n_early, row.n_late],
                "past_bar": bool(row.past_bar),
                "past_second_bar": bool(row.past_second),
                "q_late": round(row.q, 3),
                "late": figures(daily[live]),
                "held": figures(moves[row.asset][late][live]),
                "invested": round(float(np.abs(held[late]).mean()), 2),
                "verdict": "confirmed"
                if row.past_bar and row.q < 0.05
                else "lead"
                if row.q < 0.05
                else "no edge",
            }
        )
    top_late = frame[agree & (frame.p_late < 0.01) & (frame.p_early < 0.01)]
    return {
        "cells": len(frame) * 2,
        "luck_bar": round(best, 2),
        "luck_bar_well_sampled": round(sampled, 2),
        "past_second_bar": int(frame.past_second.sum()),
        "best_early": round(float(frame.z_early.abs().max()), 2),
        "past_bar": int(frame.past_bar.sum()),
        "carry": round(carry, 3),
        "both_halves_p01": len(top_late),
        "expected_both_halves_p01": round(len(frame) * 0.01 * 0.005, 1),
        "both": [
            f"{r.asset} {r.direction} {r.slot} hold {r.hold} z {r.z_early:.1f}/{r.z_late:.1f}"
            for r in top_late.assign(least=np.minimum(abs(top_late.z_early), abs(top_late.z_late)))
            .sort_values("least", ascending=False)
            .head(25)
            .itertuples()
        ],
        "rows": rows,
    }


def roll_jumps(grid, moves, cal) -> dict:
    """What a continuous future gains near its roll that the fund holding it does not."""
    out = {}
    for future, fund in (("NG=F", "UNG"), ("CL=F", "USO"), ("ZC=F", "CORN")):
        line = grid["close"][future].reindex(moves.index)
        line = line.where(line > 0)
        gap = (line.pct_change(fill_method=None) - moves[fund]).dropna().clip(-0.3, 0.3)
        by = gap.groupby(cal.from_end.reindex(gap.index)).mean() * 1e4
        out[future] = {
            "mean_bp": round(float(gap.mean() * 1e4), 1),
            "worst_session_bp": round(float(by.head(20).abs().max()), 0),
            "sessions_from_month_end": int(by.head(20).abs().idxmax()),
        }
    return out


def main(folder: Path) -> None:
    days, moves, night, line, bill, fear, groups, grid = load(folder)
    cal = calendar(days, folder)
    costs = pd.Series({name: side_cost(name, groups[name]) for name in moves.columns})
    fed = (cal.fed == 0).groupby(days.year).sum()
    print("scheduled Fed days a year:", fed[fed > 0].to_dict())
    big = moves.abs().max().sort_values(ascending=False).head(8)
    print(
        "largest moves:",
        {k: (round(v, 2), str(moves[k].abs().idxmax().date())) for k, v in big.items()},
    )
    rows = part_a(days, moves, night, line, bill, fear, cal, costs, folder)
    for row in rows:
        print(json.dumps(row))
    tough = stress(days, moves, night, line, bill, fear, cal, costs, folder)
    for name, row in tough.items():
        print(name, json.dumps(row))
    recent = days >= pd.Timestamp("1990-01-01")
    sweep = part_b(days[recent], moves[recent], bill[recent], cal[recent], costs)
    print({k: v for k, v in sweep.items() if k not in ("rows", "both")})
    print(sweep["both"])
    for row in sweep["rows"][:25]:
        print(json.dumps(row))
    jumps = roll_jumps(grid, moves, cal)
    print(jumps)
    out = Path(__file__).parent / "results" / "cycle_study.json"
    out.write_text(
        json.dumps(
            {"textbook": rows, "stress": tough, "sweep": sweep, "futures_roll": jumps}, indent=1
        )
        + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
