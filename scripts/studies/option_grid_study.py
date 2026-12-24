"""Every ordinary option structure, by tenor, distance, hold and condition, on real quotes.

`quote_study` asked four questions. This asks the whole grid at once, so it is a search,
and it is judged as one.

## Registered before running (2026-12-23)

Data: in-session captures from 2026-09-09, about 55 sessions, 285 symbols. A chain is used
when its at-the-money call and put are both quoted no wider than 15% of mid, and a leg only
when it is quoted on both sides.

  Structures  long call, long put, long and short straddle and strangle, put and call credit
              spreads, call and put debit spreads, iron condor, cash secured put, covered call.
              Strikes sit at 0, 0.5, 1, 1.5 or 2 sigmas from spot, sigma being the chain's own
              at-the-money vol over its life: roughly 50, 31, 16, 7 and 2 delta.
  Tenors      the expiry nearest 2 days (0..3), 7 (4..10), 15 (11..20) and 30 (21..45)
  Holds       the next capture, the capture nearest five sessions on, or expiry
  Conditions  any; RSI(14) <= 30; RSI >= 70; top and bottom fifth by 63 day return; top and
              bottom fifth by implied over 20 day realized vol; yesterday moved more than two
              daily sigmas down, or up; yesterday's volume at least twice its 20 day mean;
              within 2% of the one year high. All known at the previous close, except the
              vol ratio, which uses the quote being traded.

Fills: "cross" buys at the ask and sells at the bid on every leg in and out, and is what
everything is judged on. "mid" is beside it. Expiry settles at the unadjusted close. A leg
with no bid is sold for nothing. A leg with no quote at all leaves at intrinsic value. Nothing
is dropped for having gone badly. A defined risk position cannot lose more than its risk.

Return is per dollar at risk: the debit; width less credit; strike less credit; spot less
credit for a covered call, whose stock is charged 0.10% a round trip; and for naked shorts
20% of spot, about what a margin account asks.

One observation is one entry week: the mean over every trade entered in it. The first nine
weeks choose, by t statistic among cells with at least six weeks and thirty trades. The rest
confirm. The bar for the best of the whole grid comes from flipping the sign of whole weeks
at random for every cell together, which keeps the cells' resemblance to each other. The rank
correlation between the two halves, over all cells, says whether choosing worked at all.

Verdicts: `confirmed` clears the family bar and is positive in both halves. `lead` is
positive net in both halves and beats the same structure under no condition (or, for the
`any` cells, is positive net at all). Anything else is `no edge`.

## What this cannot show

Fifteen weeks, one market, one direction. A long call that made money in a rising autumn has
shown that the autumn rose. Trades held to a 30 day expiry overlap across weeks, so their
weeks are fewer than they look, and the last weeks of entries have not expired. The most
this can do is discard structures and name leads.

## Changed after the first run, and why

The first run marked one cell `confirmed`: a call credit spread, 1/2 sigmas, 11..20 days,
held to expiry on names near their one year high, which won 98% of 123 trades for +4.9%.
Flipping signs assumes a win and a loss are the same size. That trade wins 6 cents or loses
a dollar, so a handful of weeks without a loss looks like certainty and is only the absence
of the loss. `confirmed` now also needs `fair_p` below 0.05 over the number of cells: the
chance of so few losses had every trade been priced fairly at its own average win. The bar
only got harder, and no cell gained by it.

`long_history` was added at the same time: does the stock behaviour behind the leading
group hold over the ten years before these captures? It uses no option prices.

The captures ran through a falling market (SPY -4%, IWM -8%), not the rising one assumed
above when this was registered, so it is puts and call selling that the period flatters.

Run:  python scripts/studies/option_grid_study.py <panel.parquet> <unadjusted_closes.parquet>
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from quote_study import MAX_ATM_SPREAD, RATE, wilder_rsi
from scipy import stats

from optscan.analytics.vector_bsm import implied_vol
from optscan.config import get_settings

TENORS = {"0-3d": (0, 3, 2), "4-10d": (4, 10, 7), "11-20d": (11, 20, 15), "21-45d": (21, 45, 30)}
OFFSETS = (0.0, 0.5, 1.0, 1.5, 2.0)
HOLDS = ("next", "5 sessions", "expiry")
CHOOSING_WEEKS = 9
MIN_WEEKS, MIN_TRADES = 6, 30
FLIPS = 4000
STOCK_COST = 0.001
NAKED_MARGIN = 0.20

#: name, legs as (quantity, right, sigmas), how risk is measured.
Structure = tuple[str, tuple[tuple[int, str, float], ...], str]


def structures() -> list[Structure]:
    out: list[Structure] = []
    for near in (0.0, 0.5, 1.0):
        out.append((f"long call {near:g}s", ((1, "C", near),), "debit"))
        out.append((f"long put {near:g}s", ((1, "P", near),), "debit"))
        out.append((f"cash secured put {near:g}s", ((-1, "P", near),), "strike"))
        out.append((f"covered call {near:g}s", ((-1, "C", near),), "stock"))
        name = "straddle" if near == 0 else f"strangle {near:g}s"
        out.append((f"long {name}", ((1, "C", near), (1, "P", near)), "debit"))
        out.append((f"short {name}", ((-1, "C", near), (-1, "P", near)), "naked"))
    for near, far in ((0.0, 0.5), (0.0, 1.0), (0.5, 1.0), (0.5, 1.5), (1.0, 1.5), (1.0, 2.0)):
        for right, word in (("C", "call"), ("P", "put")):
            sold = ((-1, right, near), (1, right, far))
            out.append((f"{word} credit spread {near:g}/{far:g}s", sold, "width"))
            if near < 1:
                bought = ((1, right, near), (-1, right, far))
                out.append((f"{word} debit spread {near:g}/{far:g}s", bought, "debit"))
        if near > 0:
            four = tuple((q, r, s) for r in "CP" for q, s in ((-1, near), (1, far)))
            out.append((f"iron condor {near:g}/{far:g}s", four, "width"))
    return out


def daily(conn: sqlite3.Connection) -> dict[str, pd.DataFrame]:
    rows = pd.read_sql_query(
        "select symbol, session_date, high, close, volume from vendor_daily "
        "where source = 'alpaca' and session_date >= '2025-06-01'",
        conn,
    )
    rows["session_date"] = pd.to_datetime(rows.session_date)
    wide = rows.pivot(index="session_date", columns="symbol").sort_index()
    return {name: wide[name] for name in ("high", "close", "volume")}


def conditions(bars: dict[str, pd.DataFrame], symbols, days) -> pd.DataFrame:
    """One row per symbol, day: what was known at the close before it."""
    close = bars["close"]
    change = np.log(close).diff()
    sigma = change.rolling(20).std()
    quarter = close.pct_change(63, fill_method=None).rank(axis=1, pct=True)
    known = {
        "RSI <= 30": wilder_rsi(close) <= 30,
        "RSI >= 70": wilder_rsi(close) >= 70,
        "strong 3 months": quarter > 0.8,
        "weak 3 months": quarter <= 0.2,
        "big down day": change < -2 * sigma.shift(1),
        "big up day": change > 2 * sigma.shift(1),
        "double volume": bars["volume"] >= 2 * bars["volume"].rolling(20).mean(),
        "near 1y high": close >= 0.98 * bars["high"].rolling(252, min_periods=200).max(),
    }
    row = close.index.searchsorted(days) - 1
    column = close.columns.get_indexer(symbols)
    there = column >= 0
    out = {
        name: there & table.to_numpy(dtype=bool)[row, np.maximum(column, 0)]
        for name, table in known.items()
    }
    out["rv"] = np.where(there, sigma.to_numpy()[row, np.maximum(column, 0)], np.nan) * 252**0.5
    return pd.DataFrame(out)


def choose_chains(panel: pd.DataFrame) -> pd.DataFrame:
    """One expiry per symbol, day and tenor, with its spot and at-the-money vol."""
    listed = panel[["symbol", "day", "expiry", "dte", "spot"]].drop_duplicates(
        ["symbol", "day", "expiry"]
    )
    parts = []
    for tenor, (low, high, target) in TENORS.items():
        mine = listed[listed.dte.between(low, high)].copy()
        mine["off"] = (mine.dte - target).abs()
        mine = mine.sort_values(["off", "dte"]).drop_duplicates(["symbol", "day"])
        parts.append(mine.assign(tenor=tenor))
    return pd.concat(parts, ignore_index=True).drop(columns="off")


def pick_legs(panel: pd.DataFrame, chains: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Every strike the grid can need, one row per chain, right and distance."""
    keys = ["symbol", "day", "expiry"]
    rows = panel.merge(
        chains.assign(chain=np.arange(len(chains)))[[*keys, "chain"]], on=keys, how="inner"
    )
    rows["mid"] = (rows.bid + rows.ask) / 2
    rows["far"] = (rows.strike / rows.spot - 1).abs()
    atm = rows.sort_values("far").drop_duplicates(["chain", "right"])
    atm = atm[(atm.far < 0.03) & ((atm.ask - atm.bid) / atm.mid <= MAX_ATM_SPREAD)].copy()
    years = np.maximum(atm.dte, 0.5) / 365
    atm["iv"] = implied_vol(atm.right == "C", atm.mid, atm.spot, atm.strike, years, RATE)
    vols = atm.groupby("chain").iv.agg(["mean", "count"])
    chains = chains.assign(iv=vols["mean"].where(vols["count"] == 2).reindex(range(len(chains))))
    rows["sigma"] = chains.iv.to_numpy()[rows.chain] * np.sqrt(np.maximum(rows.dte, 0.5) / 365)
    rows = rows[rows.sigma > 0]
    picked = []
    for right, way in (("C", 1), ("P", -1)):
        side = rows[rows.right == right]
        distance = np.log(side.strike / side.spot) / side.sigma * way
        for offset in OFFSETS:
            gap = (distance - offset).abs()
            near = side.assign(gap=gap)[gap < 0.3].sort_values("gap").drop_duplicates("chain")
            picked.append(near.assign(offset=offset))
    legs = pd.concat(picked, ignore_index=True)
    return chains, legs[["chain", "right", "offset", "strike", "bid", "ask"]]


def exit_days(chains: pd.DataFrame, days: pd.DatetimeIndex, sessions: pd.DatetimeIndex):
    """The day each hold ends, NaT when it cannot be observed. Never past expiry."""
    at = {day: sessions.searchsorted(day) for day in days}
    after, week = {}, {}
    for index, day in enumerate(days):
        later = [(at[d] - at[day], d) for d in days[index + 1 :]]
        after[day] = next((d for n, d in later if n <= 2), pd.NaT)
        close = [(abs(n - 5), d) for n, d in later if abs(n - 5) <= 1]
        week[day] = min(close)[1] if close else pd.NaT
    last = sessions[-1]
    settles = chains.expiry.where(chains.expiry <= last)
    out = {"expiry": settles}
    for name, table in (("next", after), ("5 sessions", week)):
        planned = chains.day.map(table)
        # An option that expires before the exit was held to expiry.
        out[name] = planned.where(planned < chains.expiry, settles).where(
            planned.notna() | (chains.dte <= 5)
        )
    return out


def leave(legs, chains, when, everything, raw, spots):  # noqa: PLR0917
    """Bid, ask and mid of every leg on its exit day, or its intrinsic value."""
    row = chains.iloc[legs.chain.to_numpy()].reset_index(drop=True)
    look = legs[["right", "strike"]].reset_index(drop=True)
    look["symbol"], look["expiry"] = row.symbol, row.expiry
    look["day"] = when.to_numpy()[legs.chain.to_numpy()]
    found = look.merge(everything, on=["symbol", "day", "expiry", "right", "strike"], how="left")
    settled = (found.day == found.expiry).to_numpy()
    index = pd.MultiIndex.from_arrays([found.day, found.symbol])
    close = raw.reindex(index).to_numpy()
    spot = np.where(settled, close, spots.reindex(index).to_numpy())
    spot = np.where(np.isfinite(spot), spot, close)
    strike = found.strike.to_numpy()
    worth = np.maximum(np.where(found.right == "C", spot - strike, strike - spot), 0)
    quoted = found.ask.notna().to_numpy() & ~settled
    bid = np.where(quoted, found.bid.fillna(0.0), worth)
    ask = np.where(quoted, found.ask, worth)
    return bid, ask, spot


def trade(structure, cube, chains, out_spot):
    """Return per dollar at risk at cross and at mid, one per chain, NaN if not buildable."""
    _, legs, risk_kind = structure
    enter = {"cross": 0.0, "mid": 0.0}
    leave_ = {"cross": 0.0, "mid": 0.0}
    strikes: dict[str, list] = {"C": [], "P": []}
    for quantity, right, offset in legs:
        leg = cube[(right, offset)]
        strikes[right].append(leg["strike"])
        buy_in, sell_in = leg["ask"], leg["bid"]
        buy_out, sell_out = leg["out_ask"], leg["out_bid"]
        enter["cross"] = enter["cross"] + (buy_in if quantity > 0 else -sell_in)
        leave_["cross"] = leave_["cross"] + (sell_out if quantity > 0 else -buy_out)
        enter["mid"] = enter["mid"] + quantity * (buy_in + sell_in) / 2
        leave_["mid"] = leave_["mid"] + quantity * (buy_out + sell_out) / 2
    spot = chains.spot.to_numpy()
    width = np.zeros(len(chains))
    apart = np.ones(len(chains), dtype=bool)
    for side in strikes.values():
        if len(side) == 2:
            gap = np.abs(side[0] - side[1])
            width, apart = np.fmax(width, gap), apart & (gap > 0)
    result = {}
    for fill in ("cross", "mid"):
        paid, back = enter[fill], leave_[fill]
        gain = back - paid
        risk = {
            "debit": paid,
            "width": width + paid,
            "strike": (strikes["P"][0] if strikes["P"] else np.nan) + paid,
            "stock": spot + paid,
            "naked": NAKED_MARGIN * spot,
        }[risk_kind]
        if risk_kind == "stock":
            gain = gain + out_spot - spot - (STOCK_COST * spot if fill == "cross" else 0)
        # A spread quoted at more than its width, or a credit of nothing, is not a trade.
        sane = np.isfinite(gain) & apart & (risk > 0.02)
        if risk_kind in ("width", "naked", "strike"):
            sane &= paid < 0
        if risk_kind == "debit" and width.any():
            sane &= paid < width
        value = np.where(sane, gain / np.where(sane, risk, 1.0), np.nan)
        result[fill] = value if risk_kind == "naked" else np.maximum(value, -1.0)
    return result


def weekly_means(value, flag, week, count):
    """Mean trade per entry week under one condition, with the number of trades."""
    use = flag & np.isfinite(value)
    trades = np.bincount(week[use], minlength=count)
    total = np.bincount(week[use], weights=value[use], minlength=count)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(trades > 0, total / trades, np.nan), trades


def strength(table: np.ndarray) -> np.ndarray:
    """Sum over root sum of squares: a t statistic's order, and cheap to flip."""
    filled = np.nan_to_num(table)
    return filled.sum(axis=1) / np.sqrt(np.maximum((filled**2).sum(axis=1), 1e-12))


def family(table: np.ndarray, seed: int = 0) -> np.ndarray:
    """The best strength in the grid under random week signs, one per flip."""
    filled = np.nan_to_num(table)
    root = np.sqrt(np.maximum((filled**2).sum(axis=1, keepdims=True), 1e-12))
    signs = np.random.default_rng(seed).choice([-1.0, 1.0], size=(table.shape[1], FLIPS))
    return ((filled / root) @ signs).max(axis=0)


def fair_loss_p(value: np.ndarray) -> float:
    """Chance of this few losses if the trade were fairly priced at its average win.

    A loss counts as the whole risk. Using the losses actually seen would let a run that
    has only met small ones vouch for itself.
    """
    won, lost = value[value > 0], value[value <= 0]
    if not len(won):
        return 1.0
    rate = won.mean() / (won.mean() + 1.0)
    return float(stats.binom.cdf(len(lost), len(value), rate))


def long_history(conn: sqlite3.Connection) -> dict:
    """Over ten years, does a stock near its high rise a sigma in 11 sessions less often?

    Yearly, because the grid saw fifteen weeks. Sigma is 20 day realized vol, there being
    no implied vol that far back, so it speaks to direction and not to price.
    """
    rows = pd.read_sql_query(
        "select symbol, session_date, high, close from vendor_daily where source = 'alpaca'", conn
    )
    rows["session_date"] = pd.to_datetime(rows.session_date)
    wide = rows.pivot(index="session_date", columns="symbol").sort_index()
    close = wide["close"]
    near = close >= 0.98 * wide["high"].rolling(252, min_periods=200).max()
    sigma = np.log(close).diff().rolling(20).std() * 11**0.5
    ahead = np.log(close.shift(-12) / close.shift(-1))
    known = ahead.notna() & sigma.notna() & close.rolling(252, min_periods=200).max().notna()
    out = {}
    for year, index in close.groupby(close.index.year).groups.items():
        flag, use = near.loc[index].to_numpy(), known.loc[index].to_numpy()
        move, unit = ahead.loc[index].to_numpy(), sigma.loc[index].to_numpy()
        if use.sum() < 5000:
            continue
        hit, rest = use & flag, use & ~flag
        out[int(year)] = [
            round(float(np.mean(part)), 4)
            for part in (
                move[hit] > unit[hit],
                move[rest] > unit[rest],
                np.expm1(move[hit]),
                np.expm1(move[rest]),
            )
        ]
    return out


def main(panel_path: str, closes_path: str) -> None:  # noqa: PLR0915
    began = time.time()
    settings = get_settings()
    conn = sqlite3.connect(f"file:{Path(settings.sqlite_path).as_posix()}?mode=ro", uri=True)
    raw_wide = pd.read_parquet(closes_path)
    raw = raw_wide.stack()
    columns = ["symbol", "day", "expiry", "dte", "right", "strike", "bid", "ask"]
    panel = pd.read_parquet(panel_path, columns=[*columns, "underlying_price"])
    panel = panel[panel.day >= "2026-09-09"].rename(columns={"underlying_price": "spot"})
    spots = panel.drop_duplicates(["symbol", "day"]).set_index(["day", "symbol"]).spot
    good = (spots / raw.reindex(spots.index) - 1).abs() < 0.10
    panel = panel[good.reindex(pd.MultiIndex.from_frame(panel[["day", "symbol"]])).to_numpy()]
    everything = panel.loc[
        panel.ask > 0, ["symbol", "day", "expiry", "right", "strike", "bid", "ask"]
    ].drop_duplicates(["symbol", "day", "expiry", "right", "strike"])
    chains = choose_chains(panel)
    chains, legs = pick_legs(panel[(panel.bid > 0) & (panel.ask > panel.bid)], chains)
    legs = legs[np.isfinite(chains.iv.to_numpy()[legs.chain])].reset_index(drop=True)
    print(f"{chains.iv.notna().sum():,} chains, {len(legs):,} legs, {time.time() - began:.0f}s")

    known = conditions(daily(conn), chains.symbol.to_numpy(), chains.day)
    ratio = (chains.iv / known.pop("rv")).groupby([chains.day, chains.tenor]).rank(pct=True)
    known.insert(0, "any", True)
    known["rich vol"], known["cheap vol"] = ratio > 0.8, ratio <= 0.2
    weeks = chains.day.dt.to_period("W")
    names = sorted(weeks.unique())
    week = weeks.map({name: i for i, name in enumerate(names)}).to_numpy()
    tenor = chains.tenor.to_numpy()

    days = pd.DatetimeIndex(sorted(chains.day.unique()))
    exits = exit_days(chains, days, raw_wide.index)
    grid = structures()
    cells, cross, mid, counts, wins, fair = [], [], [], [], [], []
    for hold in HOLDS:
        when = exits[hold]
        bid, ask, _ = leave(legs, chains, when, everything, raw, spots)
        cube = {}
        for (right, offset), part in legs.groupby(["right", "offset"]):
            leg = {}
            for name, values in (
                ("strike", part.strike),
                ("bid", part.bid),
                ("ask", part.ask),
                ("out_bid", bid[part.index]),
                ("out_ask", ask[part.index]),
            ):
                leg[name] = np.full(len(chains), np.nan)
                leg[name][part.chain.to_numpy()] = np.asarray(values)
            cube[(right, offset)] = leg
        index = pd.MultiIndex.from_arrays([when, chains.symbol])
        out_spot = np.where(
            when == chains.expiry, raw.reindex(index).to_numpy(), spots.reindex(index).to_numpy()
        )
        length = (when - chains.day).dt.days.to_numpy()
        for structure in grid:
            result = trade(structure, cube, chains, out_spot)
            for span in TENORS:
                if span == "0-3d" and hold == "5 sessions":
                    continue
                for name in known:
                    flag = known[name].to_numpy(dtype=bool) & (tenor == span)
                    line, trades = weekly_means(result["cross"], flag, week, len(names))
                    if trades.sum() < MIN_TRADES:
                        continue
                    use = flag & np.isfinite(result["cross"])
                    cells.append((structure[0], span, hold, name, float(np.mean(length[use]))))
                    cross.append(line)
                    counts.append(trades.sum())
                    wins.append(float((result["cross"][use] > 0).mean()))
                    fair.append(fair_loss_p(result["cross"][use]))
                    mid.append(weekly_means(result["mid"], flag, week, len(names))[0])
        print(f"{hold}: {len(cells):,} cells, {time.time() - began:.0f}s", flush=True)

    book = pd.DataFrame(cells, columns=["structure", "tenor", "hold", "condition", "days"])
    cross, mid = np.array(cross), np.array(mid)
    book["trades"], book["win"], book["fair_p"] = counts, wins, fair
    book["weeks"] = np.isfinite(cross).sum(axis=1)
    with np.errstate(invalid="ignore"):
        first, second = cross[:, :CHOOSING_WEEKS], cross[:, CHOOSING_WEEKS:]
        for name, table in (("net", cross), ("mid", mid), ("first", first), ("second", second)):
            seen = np.isfinite(table)
            book[name] = np.where(seen.any(axis=1), np.nansum(table, axis=1), np.nan) / np.maximum(
                seen.sum(axis=1), 1
            )
        book["second_weeks"] = np.isfinite(second).sum(axis=1)
        book["second_up"] = (second > 0).sum(axis=1)
    book["net_per_week"] = book.net / (book.days.clip(lower=1) / 7)
    book["t"], book["t_first"], book["t_second"] = map(strength, (cross, first, second))
    key = ["structure", "tenor", "hold"]
    plain = book[book.condition == "any"].set_index(key)
    for half in ("net", "first", "second"):
        book[f"{half}_plain"] = plain[half].reindex(pd.MultiIndex.from_frame(book[key])).to_numpy()
    enough = (book.weeks >= MIN_WEEKS).to_numpy()
    bars = family(cross[enough])
    bar = float(np.percentile(bars, 95))
    book["family_p"] = [(1 + (bars >= t).sum()) / (FLIPS + 1) for t in book.t]
    both = (book["first"] > 0) & (book.second > 0) & enough & (book.second_weeks >= 3)
    alone = book.condition == "any"
    beats = alone | ((book["first"] > book.first_plain) & (book.second > book.second_plain))
    book["verdict"] = np.select(
        [both & (book.t > bar) & (book.fair_p < 0.05 / len(book)), both & beats],
        ["confirmed", "lead"],
        "no edge",
    )
    halves = enough & (book.second_weeks >= 3).to_numpy()
    carry = book.loc[halves, ["t_first", "t_second"]].corr("spearman").iloc[0, 1]
    net_carry = book.loc[halves, ["first", "second"]].corr("spearman").iloc[0, 1]

    first_ok = np.isfinite(first).sum(axis=1) >= MIN_WEEKS
    chosen = book[first_ok & halves].nlargest(20, "t_first")
    market = raw_wide[["SPY", "QQQ", "IWM"]]
    drift = (market.iloc[-1] / market.loc["2026-09-09"] - 1).round(4).to_dict()
    head = {
        "cells": len(book),
        "judged": int(enough.sum()),
        "weeks": [str(name) for name in names],
        "market": drift,
        "best_t": round(float(book.t[enough].max()), 3),
        "family_bar_95": round(bar, 3),
        "best_family_p": round(float(book.family_p[enough].min()), 4),
        "rank_carry_t": round(float(carry), 3),
        "rank_carry_net": round(float(net_carry), 3),
        "net_positive_share": round(float((book.net[enough] > 0).mean()), 3),
        "mid_positive_share": round(float((book.mid[enough] > 0).mean()), 3),
        "both_halves_positive": round(float(both[halves].mean()), 3),
        "chosen_20_first_net": round(float(chosen["first"].mean()), 4),
        "chosen_20_second_net": round(float(chosen.second.mean()), 4),
        "chosen_20_still_positive": int((chosen.second > 0).sum()),
        "verdicts": book.verdict.value_counts().to_dict(),
    }
    head["near_high_by_year"] = long_history(conn)
    print(json.dumps(head))
    shown = [*key, "condition", "trades", "weeks", "win", "net", "mid", "net_plain", "days"]
    shown += [
        "net_per_week",
        "first",
        "second",
        "second_up",
        "second_weeks",
        "t",
        "family_p",
        "fair_p",
    ]
    shown += ["verdict"]
    leads = book[(book.verdict != "no edge") & (book.trades >= 100)]
    families = book[enough & alone].copy()
    families["kind"] = families.structure.str.replace(r" [\d./]+s$", "", regex=True)
    kinds = families.groupby("kind")[["net", "mid", "first", "second", "win"]].mean()
    tables = {
        "chosen on the first nine weeks": chosen[shown],
        "strongest over all weeks": book[enough].nlargest(15, "t")[shown],
        "leads by net return per week": leads.nlargest(25, "net_per_week")[shown],
        "worst": book[enough & (book.trades >= 300)].nsmallest(12, "t")[shown],
    }
    pd.set_option("display.width", 260)
    for title, table in tables.items():
        print(f"\n{title}\n{table.round(3).to_string(index=False)}")
    print(f"\nby kind, no condition\n{kinds.round(3).to_string()}")
    out = {"summary": head, "by_kind": kinds.round(4).reset_index().to_dict("records")}
    out |= {title: table.round(4).to_dict("records") for title, table in tables.items()}
    path = Path(__file__).parent / "results" / "option_grid_study.json"
    path.write_text(json.dumps(out, indent=1, default=str) + "\n", encoding="utf-8")
    print(f"\n{time.time() - began:.0f}s")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
