"""Four ideas on real option quotes, registered before any of them was run (2026-12-23).

Every earlier options study here priced entries from IV30 and a modelled spread, because
there were no historical quotes. There are now about sixty sessions of in-session bid and
ask on some 285 symbols, captured nightly since 2026-09-09. Small in time, wide in names.

## Registered before running

Universe: symbols whose at-the-money call and put quote no wider than 15% of mid. Entries
and exits use the capture taken that day in regular hours. Every trade is charged half the
quoted spread on each leg ("cross", the figure a gate is judged on); mid is shown beside it.
Settlement is the official close on expiry day. H1 returns are per dollar of debit, H2 per
dollar of premium taken in, H4 per dollar of capital. H3 trades stock and is charged 0.47%
a round trip on each side, the median measured in DECISIONS.md.

  H1  bounce spread. RSI(14) <= 30 at a close, call debit spread by the plan the ideas list
      prints (nearest-spot call, short 0.84 sigma above, listed expiry nearest 15 days in
      10..31), entered next captured session, sold about five sessions later. Control: the
      same spread the same day on every symbol that did not trigger. Signals after
      2026-10-21 postdate every earlier study, and are reported on their own.
  H2  rich vol. Sell the at-the-money straddle nearest 7 days (4..10), hold to expiry.
      Rank by ATM IV over 20 day realized vol; top fifth minus bottom fifth.
  H3  call against put vol. ATM call IV minus put IV at the same strike, 10..45 days. Top
      fifth minus bottom fifth, stock return over the next five sessions.
  H4  odds gap. In the logged plays, probability of profit minus breakeven win rate; top
      fifth minus bottom fifth of return on capital, demeaned within strategy.

One observation is one entry week (H4: one settlement week), since names move together.
The p value is one sided from a sign-flip over weeks. A gate passes at Benjamini-Hochberg
q < 0.10 across the four with the net figure above zero. With about 14 weeks only a large
effect can pass, so a miss is "not shown", never "shown to be absent".

## Changed after the first run, and why (2026-12-23)

The hypotheses, sorts and gate are as registered. Two inputs were wrong and are corrected:

  - Settlement read `vendor_daily`, whose closes are adjusted for dividends. A strike is
    not, so H2 and H3 now use unadjusted closes, passed in as a second file. H1 enters
    and leaves on captured quotes, but 196 of 4,545 spreads had no quote to leave on and
    were dropped; they now leave at intrinsic value. RSI and realized vol still read
    the adjusted series, which is right for a return. (Yahoo was missing 2026-12-22 for
    every symbol; that close is the adjusted one, rescaled.)
  - H4 passed the gate on the first run (top minus bottom +17%, p 0.0001). It was a bug in
    the log, not an edge: a condor breached on its call side was recorded as a full win,
    6,593 rows. The outcomes were corrected and H4 re-run. It was first scored at the
    logged mid, for want of quotes per leg; those now come from the same day's capture,
    so H4 is judged on the net figure like the others, on the rows a capture covers. The
    mid result over every row is kept beside it.

This is therefore a second look at H4 with the first answer known.

Run:  python scripts/studies/quote_study.py <panel.parquet> <unadjusted_closes.parquet>
"""

from __future__ import annotations

import json
import math
import sqlite3
import sys
from pathlib import Path
from typing import NamedTuple

import numpy as np
import pandas as pd

from optscan.analytics.bounce_spread import (
    HOLD_SESSIONS,
    MAX_DTE,
    MIN_DTE,
    TARGET_DTE,
    WIDTH_SIGMAS,
)
from optscan.analytics.premium_stats import benjamini_hochberg
from optscan.analytics.vector_bsm import implied_vol
from optscan.config import get_settings

RATE = 0.043
MAX_ATM_SPREAD = 0.15
STOCK_ROUND_TRIP = 0.0047
SEEN_UNTIL = pd.Timestamp("2026-10-21")
DRAWS = 20_000


def load_closes(conn: sqlite3.Connection) -> pd.DataFrame:
    """Date by symbol closes, from the source with every symbol."""
    rows = pd.read_sql_query(
        "select symbol, session_date, close from vendor_daily "
        "where source = 'alpaca' and session_date >= '2025-06-01'",
        conn,
    )
    rows["session_date"] = pd.to_datetime(rows.session_date)
    return rows.pivot(index="session_date", columns="symbol", values="close").sort_index()


def wilder_rsi(closes: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """RSI from an exponential mean, which has converged after a year of warmup."""
    change = closes.diff()
    gain = change.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    loss = (-change.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    return 100 - 100 / (1 + gain / loss)


def atm_table(panel: pd.DataFrame, low: int, high: int, target: int) -> pd.DataFrame:
    """One row per symbol, day: the at-the-money call and put on the expiry nearest target."""
    rows = panel[panel.dte.between(low, high)].copy()
    rows["gap"] = (rows.dte - target).abs()
    rows = rows[rows.gap == rows.groupby(["symbol", "day"]).gap.transform("min")]
    rows = rows[rows.expiry == rows.groupby(["symbol", "day"]).expiry.transform("min")]
    keys = ["symbol", "day", "expiry", "dte", "strike", "spot"]
    call = rows[rows.right == "C"].set_index(keys)[["bid", "ask"]]
    put = rows[rows.right == "P"].set_index(keys)[["bid", "ask"]]
    both = call.join(put, lsuffix="_c", rsuffix="_p", how="inner").reset_index()
    both["off"] = (both.strike / both.spot - 1).abs()
    both = both[both.off == both.groupby(["symbol", "day"]).off.transform("min")]
    both = both.drop_duplicates(["symbol", "day"])
    both["mid_c"] = (both.bid_c + both.ask_c) / 2
    both["mid_p"] = (both.bid_p + both.ask_p) / 2
    wide = np.maximum(
        (both.ask_c - both.bid_c) / both.mid_c, (both.ask_p - both.bid_p) / both.mid_p
    )
    both = both[(wide <= MAX_ATM_SPREAD) & (both.off < 0.03)].copy()
    years = both.dte.clip(lower=1) / 365
    for side, flag in (("c", True), ("p", False)):
        both[f"iv_{side}"] = implied_vol(
            flag, both[f"mid_{side}"], both.spot, both.strike, years, RATE
        )
    return both


def weekly(day: pd.Series) -> pd.Series:
    return day.dt.to_period("W").astype(str)


def sign_flip(weeks: np.ndarray, seed: int = 0) -> float:
    """One sided p that the weekly mean is above zero, by flipping weeks at random."""
    weeks = weeks[~np.isnan(weeks)]
    if len(weeks) < 4:
        return float("nan")
    signs = np.random.default_rng(seed).choice([-1, 1], size=(DRAWS, len(weeks)))
    drawn = (signs * weeks).mean(axis=1)
    return float((1 + (drawn >= weeks.mean() - 1e-12).sum()) / (DRAWS + 1))


def fifth_spread(rows: pd.DataFrame, key: str, value: str) -> pd.DataFrame:
    """Weekly mean of `value` in the top and bottom fifth by `key`, ranked inside the week."""
    rows = rows.dropna(subset=[key, value]).copy()
    rank = rows.groupby("week")[key].rank(pct=True)
    top = rows[rank > 0.8].groupby("week")[value].mean()
    bottom = rows[rank <= 0.2].groupby("week")[value].mean()
    return pd.DataFrame({"top": top, "bottom": bottom}).dropna()


def summary(label: str, difference: pd.Series, net: float, **extra) -> dict:
    return {
        "label": label,
        "weeks": int(difference.notna().sum()),
        "difference": float(difference.mean()),
        "net": float(net),
        "p": sign_flip(difference.to_numpy(dtype=float)),
        "weekly": [round(float(v), 4) for v in difference],
        **extra,
    }


class Quote(NamedTuple):
    bid: float
    ask: float
    mid: float


def bounce(panel, everything, closes, rsi) -> list[dict]:  # noqa: PLR0915
    days = pd.DatetimeIndex(sorted(panel.day.unique()))
    sessions = closes.index
    calls = panel[panel.right == "C"]
    calls = calls.assign(mid=(calls.bid + calls.ask) / 2)
    # Exits read every row, bids of zero included. Requiring a bid to get out would drop
    # exactly the spreads that died, and report the survivors.
    leaving = everything[everything.right == "C"].copy()
    leaving["bid"] = leaving.bid.fillna(0.0)
    leaving = leaving[leaving.ask > 0]
    leaving["mid"] = (leaving.bid + leaving.ask) / 2
    quotes = leaving.set_index(["symbol", "day", "expiry", "strike"])[["bid", "ask", "mid"]]
    quotes = quotes[~quotes.index.duplicated()].sort_index()
    atm = atm_table(panel, MIN_DTE, MAX_DTE, TARGET_DTE).set_index(["symbol", "day"])
    listed = calls[calls.dte.between(MIN_DTE, MAX_DTE)]
    trades, lost = [], 0
    spots = everything.groupby(["symbol", "day"]).spot.first().to_dict()
    for (symbol, day), chain in listed.groupby(["symbol", "day"], sort=True):
        if (symbol, day) not in atm.index or symbol not in rsi.columns:
            continue
        at = sessions.searchsorted(day)
        signal = sessions[at - 1]
        # The captured day nearest five sessions on, never nearer than four or past seven.
        later = [d for d in days if d > day]
        held = [(abs(sessions.searchsorted(d) - at - HOLD_SESSIONS), d) for d in later]
        held = [h for h in held if h[0] <= 1]
        if not held:
            continue
        exit_ = min(held)[1]
        row = atm.loc[(symbol, day)]
        if row.expiry <= exit_:
            continue
        legs = chain[chain.expiry == row.expiry]
        long = legs.iloc[(legs.strike - row.spot).abs().argmin()]
        goal = row.spot * (1 + WIDTH_SIGMAS * row.iv_c * math.sqrt(row.dte / 365))
        above = legs[legs.strike > long.strike]
        if above.empty or not np.isfinite(goal):
            continue
        short = above.iloc[(above.strike - goal).abs().argmin()]
        debit = long.mid - short.mid
        if not 0 < debit < short.strike - long.strike:
            continue
        try:
            out_long = quotes.loc[(symbol, exit_, row.expiry, long.strike)]
            out_short = quotes.loc[(symbol, exit_, row.expiry, short.strike)]
        except KeyError:
            # A strike nobody quotes any more is worth its intrinsic value, not nothing to
            # report. Dropping it would drop the spreads that ran furthest either way.
            lost += 1
            spot = spots.get((symbol, exit_))
            if spot is None:
                continue
            width = short.strike - long.strike
            value = min(max(spot - long.strike, 0.0), width)
            out_long, out_short = Quote(value, value, value), Quote(0.0, 0.0, 0.0)
        trades.append(
            {
                "symbol": symbol,
                "day": day,
                "signal": signal,
                "hit": rsi.at[signal, symbol] <= 30,
                "mid": (out_long.mid - out_short.mid) / debit - 1,
                "cross": max(out_long.bid - out_short.ask, 0.0) / (long.ask - short.bid) - 1,
            }
        )
    print(f"bounce: {len(trades)} spreads priced, {lost} of them at intrinsic for want of a quote")
    book = pd.DataFrame(trades)
    book["week"] = weekly(book.day)
    # One trade per symbol at a time: a trigger that stays on is one idea, not five.
    hits = []
    for _, mine in book[book.hit].groupby("symbol"):
        last = None
        for row in mine.sort_values("day").itertuples():
            if last is None or (row.day - last).days >= 7:
                hits.append(row.Index)
                last = row.day
    chosen = book.loc[hits]
    control = book[~book.hit].groupby("day")[["mid", "cross"]].mean()
    chosen = chosen.join(control, on="day", rsuffix="_control")
    out = []
    for label, part in (
        ("H1 bounce spread", chosen),
        ("H1 after 2026-10-21 only", chosen[chosen.signal > SEEN_UNTIL]),
    ):
        gap = (part.cross - part.cross_control).groupby(part.week).mean()
        out.append(
            summary(
                label,
                gap,
                part.cross.mean(),
                trades=len(part),
                mid=float(part.mid.mean()),
                control=float(part.cross_control.mean()),
                win=float((part.cross > 0).mean()),
            )
        )
    return out


def rich_vol(panel, closes, raw) -> dict:
    atm = atm_table(panel, 4, 10, 7)
    atm["week"] = weekly(atm.day)
    atm = atm.sort_values("day").drop_duplicates(["symbol", "week"])
    realized = np.log(closes).diff().rolling(20).std() * math.sqrt(252)
    before = closes.index[closes.index.searchsorted(atm.day) - 1]
    look = realized.stack().rename("rv")
    atm = atm.assign(before=before).join(look, on=["before", "symbol"])
    atm = atm.join(raw.stack().rename("settle"), on=["expiry", "symbol"]).dropna(
        subset=["settle", "rv"]
    )
    atm["ratio"] = (atm.iv_c + atm.iv_p) / 2 / atm.rv
    credit = atm.mid_c + atm.mid_p
    paid = (atm.settle - atm.strike).abs()
    atm["mid"] = (credit - paid) / credit
    atm["cross"] = (atm.bid_c + atm.bid_p - paid) / credit
    fifths = fifth_spread(atm, "ratio", "cross")
    return summary(
        "H2 rich vol straddle",
        fifths.top - fifths.bottom,
        fifths.top.mean(),
        trades=len(atm),
        mid=float(fifth_spread(atm, "ratio", "mid").top.mean()),
        control=float(atm.groupby("week").cross.mean().mean()),
    )


def call_put_gap(panel, closes) -> dict:
    atm = atm_table(panel, 10, 45, 30)
    atm["week"] = weekly(atm.day)
    atm = atm.sort_values("day").drop_duplicates(["symbol", "week"])
    where = closes.index.searchsorted(atm.day) + HOLD_SESSIONS
    keep = where < len(closes.index)
    atm = atm[keep].assign(out=closes.index[where[keep]])
    atm = atm.join(closes.stack().rename("later"), on=["out", "symbol"]).dropna(subset=["later"])
    atm["gap"] = atm.iv_c - atm.iv_p
    atm["move"] = atm.later / atm.spot - 1
    fifths = fifth_spread(atm, "gap", "move")
    difference = fifths.top - fifths.bottom
    return summary(
        "H3 call minus put vol",
        difference,
        difference.mean() - 2 * STOCK_ROUND_TRIP,
        trades=len(atm),
    )


def leg_quotes(rows: pd.DataFrame, panel: pd.DataFrame, raw: pd.DataFrame) -> pd.DataFrame:
    """Each logged play at that day's captured quotes: net credit taken and value at expiry."""
    legs = rows[["id", "symbol", "day", "expiry", "settled", "legs"]].copy()
    legs["legs"] = legs.legs.map(json.loads)
    legs = legs.explode("legs", ignore_index=True)
    legs = legs.join(pd.DataFrame(legs.pop("legs").tolist()))
    quotes = panel.loc[
        panel.symbol.isin(legs.symbol.unique()),
        ["symbol", "day", "expiry", "right", "strike", "bid", "ask"],
    ].drop_duplicates(["symbol", "day", "expiry", "right", "strike"])
    legs = legs.merge(quotes, on=["symbol", "day", "expiry", "right", "strike"], how="left")
    legs = legs.join(raw.stack().rename("settle"), on=["settled", "symbol"])
    way = np.where(legs.action == "sell", 1.0, -1.0) * legs.quantity
    worth = np.where(legs.right == "C", legs.settle - legs.strike, legs.strike - legs.settle)
    legs["taken"] = np.where(legs.action == "sell", legs.bid, -legs.ask) * legs.quantity
    legs["owed"] = way * np.maximum(worth, 0)
    legs["whole"] = legs.taken.notna() & legs.settle.notna()
    out = legs.groupby("id").agg(
        taken=("taken", "sum"), owed=("owed", "sum"), whole=("whole", "all")
    )
    return out[out.whole]


def odds_gap(conn, panel, raw) -> dict:
    rows = pd.read_sql_query(
        "select o.id, o.symbol, o.session_date, o.expiry, o.dte, o.strategy, o.legs, o.credit, "
        "o.probability_of_profit pop, o.max_profit, o.max_loss, o.capital, r.profit, "
        "r.settlement_date from opportunity_log o "
        "join opportunity_outcome r on r.opportunity_id = o.id "
        "where o.probability_of_profit is not null and o.capital > 0 and r.profit is not null",
        conn,
    )
    for name, source in (("day", "session_date"), ("settled", "settlement_date")):
        rows[name] = pd.to_datetime(rows[source])
    rows["expiry"] = pd.to_datetime(rows.expiry)
    rows["week"] = weekly(rows.settled)
    rows["gap"] = rows["pop"] - rows.max_loss / (rows.max_loss + rows.max_profit)
    rows["mid"] = rows.profit / rows.capital
    real = leg_quotes(rows[rows.dte >= 1], panel, raw)
    rows = rows.join(real, on="id")
    # The capital moves with the credit: a smaller credit is a larger sum at risk.
    at_risk = rows.capital + (rows.credit - rows.taken) * 100
    rows["cross"] = (rows.taken - rows.owed) * 100 / at_risk

    def sort(value: str) -> tuple[pd.Series, float, dict, int]:
        book = rows.dropna(subset=[value]).copy()
        cell = book.groupby(["week", "strategy"])
        book["level"] = book[value] - cell[value].transform("mean")
        place = cell.gap.rank(pct=True)
        top, bottom = book[place > 0.8], book[place <= 0.2]
        per = {
            name: [
                round(float(part[part.strategy == name].groupby("week")[value].mean().mean()), 4)
                for part in (top, bottom)
            ]
            for name in sorted(book.strategy.unique())
        }
        apart = top.groupby("week")["level"].mean() - bottom.groupby("week")["level"].mean()
        return apart, float(top.groupby("week")[value].mean().mean()), per, len(book)

    apart, net, per, count = sort("cross")
    middle, middle_net, middle_per, every = sort("mid")
    return summary(
        "H4 odds gap",
        apart.dropna(),
        net,
        trades=count,
        by_strategy_top_bottom=per,
        mid_all_rows={
            "rows": every,
            "difference": round(float(middle.mean()), 4),
            "top": round(middle_net, 4),
            "by_strategy_top_bottom": middle_per,
        },
    )


def main(path: str, closes_path: str) -> None:
    settings = get_settings()
    conn = sqlite3.connect(f"file:{Path(settings.sqlite_path).as_posix()}?mode=ro", uri=True)
    closes = load_closes(conn)
    raw = pd.read_parquet(closes_path)
    panel = pd.read_parquet(path)
    panel = panel[panel.day >= "2026-09-09"].rename(columns={"underlying_price": "spot"})
    # A capture whose spot is far from that day's close is a split or a bad quote.
    panel = panel.join(raw.stack().rename("close"), on=["day", "symbol"])
    panel = panel[(panel.spot / panel.close - 1).abs() < 0.10]
    everything = panel
    panel = panel[(panel.bid > 0) & (panel.ask > panel.bid)]
    print(f"{len(panel):,} quotes, {panel.symbol.nunique()} symbols, {panel.day.nunique()} days")
    first = bounce(panel, everything, closes, wilder_rsi(closes))
    rows = [
        first[0],
        rich_vol(panel, closes, raw),
        call_put_gap(panel, raw),
        odds_gap(conn, panel, raw),
    ]
    for row, q in zip(rows, benjamini_hochberg([r["p"] for r in rows]), strict=True):
        row["q"] = q
        row["passes"] = bool(q is not None and q < 0.10 and row["net"] > 0)
    rows.append(first[1])
    for row in rows:
        print(json.dumps(row))
    out = Path(__file__).parent / "results" / "quote_study.json"
    out.write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
