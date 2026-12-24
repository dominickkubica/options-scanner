"""Corporate events: places where a price and a known value may differ.

Registered before running (2026-12-23). Entries use only what was public at the time.

  E1  earnings drift. Reported surprise in the top fifth minus the bottom fifth, fifths cut
      on the previous 365 days of surprises. In at the first open at least one full session
      after the report, held 5, 20 and 60 sessions.
  E2  reaction drift. As E1, ranked on the move from the close before to the close after.
  E3  run-up. Bought at the close five sessions before the report, sold at the last close
      before it. Yahoo gives the date that happened, not the date once scheduled.
  E4  straddles on real quotes (2026-09-09 on, one window, so never better than a lead):
      nearest expiry after the report, sold at the last capture before it and bought back at
      the first after; and bought about five captures before, sold at the last before.
  I1  insider clusters. Three or more people at one company filing open-market purchases of
      $25k or more inside 30 days. In at the open after the third FILING, held 21, 63, 126.
      Purchases under $2 a share are left out: they cannot be traded at 1%.
  I2  a chief executive or finance chief buying $250k or more, same holds.
  D1  dividend capture. Bought at the close before the ex-date, sold at the ex-date close,
      dividend kept, before tax. D2: bought five sessions earlier, sold the close before.
  S1  spin-offs. In ten sessions after the first trade, held 126 and 252.
  X1  S&P 500 additions, three sessions before the effective date to the close before it.
      X2: additions shorted for 20 sessions after. X3: removals bought, held 63.
  C1  closed-end funds. Each month, the fifth whose discount to net asset value is furthest
      below its own past year, held a month, against all the funds.

Measured against: E1 to E3, D1, D2 the average of the same names; I1, I2, S1 IWM; X1 to X3
SPY; C1 the average fund. Round trip cost: 0.2% for the 294 names and index changes, 1.0% for
insider names and spin-offs, 0.4% for funds, twice that for a pair of legs.

Chosen on events before 2022, confirmed on events from February 2022. One observation is one
calendar week of entries (a month for C1). One sided p by sign flips. A pass needs a net
figure above zero and p < 0.10 before 2022, then Benjamini-Hochberg q < 0.10 across every
cell after it, net above zero again. Anything that passes is then attacked.

Companies missing from Yahoo because they were delisted are missing here. That flatters every
long result, I1, I2, S1 and X3 most; the share missing is printed.

Changed after registration: long only versions of E1 and E2 were added before the first run
and are counted as tests. The $2 floor for insider names was added before the insider run,
using the price on the form. Prices for most insider names were never fetched, because Yahoo
began refusing requests, so I1 and I2 cover part of the events and not only for delisting.
The window after February 2022 had been looked at by earlier studies on the 294 names.

Run:  python scripts/studies/event_study.py <data folder> [part ...]
"""

from __future__ import annotations

import itertools
import json
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from optscan.analytics.premium_stats import benjamini_hochberg

EARLY_END = pd.Timestamp("2021-12-31")
LATE_START = pd.Timestamp("2022-02-01")
OUT = Path(__file__).parent / "results" / "event_study.json"
RNG = np.random.default_rng(7)


class Prices:
    """Raw prices with dividends kept apart, and a total return index for holds."""

    def __init__(self, *paths: Path) -> None:
        frame = pd.concat([pd.read_parquet(p) for p in paths if p.exists()])
        frame["Date"] = pd.to_datetime(frame["Date"]).dt.tz_localize(None).dt.normalize()
        frame = frame.drop_duplicates(["Date", "Ticker"])
        wide = {c: frame.pivot(index="Date", columns="Ticker", values=c) for c in ("Open", "Close")}
        self.open, self.close = wide["Open"], wide["Close"]
        div = frame.pivot(index="Date", columns="Ticker", values="Dividends").fillna(0.0)
        self.div = div
        self.days = self.close.index
        self.total = (1 + (self.close + div) / self.close.shift(1) - 1).fillna(1.0).cumprod()
        # The total return index at the open of the same session.
        self.total_open = self.total * self.open / (self.close + div)
        self.where = {name: i for i, name in enumerate(self.close.columns)}
        self.np_total, self.np_open = self.total.to_numpy(), self.total_open.to_numpy()
        self.has = self.close.notna().to_numpy()
        self.memo: dict[tuple[int, int, bool], np.ndarray] = {}

    def at(self, date: pd.Timestamp) -> int:
        """Position of the first session on or after a date."""
        return int(self.days.searchsorted(date))

    def hold(self, symbol: str, start: int, end: int, *, at_open: bool) -> float:
        """Total return from one session to a later close."""
        column = self.where.get(symbol)
        if column is None or start < 0 or end >= len(self.days):
            return np.nan
        return float(self._returns(start, end, at_open=at_open)[column])

    def average(self, names: list[str], start: int, end: int, *, at_open: bool) -> float:
        """The mean of the same hold over a list of names."""
        if start < 0 or end >= len(self.days):
            return np.nan
        got = self._returns(start, end, at_open=at_open)[[self.where[n] for n in names]]
        return float(np.nanmean(got)) if np.isfinite(got).any() else np.nan

    def _returns(self, start: int, end: int, *, at_open: bool) -> np.ndarray:
        """Every name's return over one hold, kept because events share dates."""
        key = (start, end, at_open)
        if key not in self.memo:
            first = (self.np_open if at_open else self.np_total)[start]
            with np.errstate(all="ignore"):
                got = self.np_total[end] / first - 1
            real = self.has[start] & self.has[end] & (got > -1) & (got < 5)
            self.memo[key] = np.where(real, got, np.nan)
        return self.memo[key]


def sign_flip(values: np.ndarray, draws: int = 4000) -> float:
    """One sided p for a mean above zero, flipping the sign of whole clusters."""
    if len(values) < 8:
        return 1.0
    flips = RNG.choice([-1.0, 1.0], size=(draws, len(values)))
    return float((1 + ((flips * values).mean(1) >= values.mean()).sum()) / (draws + 1))


def cell(name: str, dates: list, net: list, hold: int, *, freq: str = "W") -> dict:
    """Early and late figures for one rule; one observation is one cluster."""
    frame = pd.DataFrame({"date": pd.to_datetime(dates), "net": net}).dropna()
    out: dict = {"name": name, "hold_sessions": hold}
    for part, rows in (
        ("early", frame[frame.date <= EARLY_END]),
        ("late", frame[frame.date >= LATE_START]),
    ):
        groups = rows.groupby(rows.date.dt.to_period(freq)).net.mean().to_numpy()
        out[part] = {
            "trades": len(rows),
            "clusters": len(groups),
            "net": float(rows.net.mean()) if len(rows) else None,
            "net_cluster": float(groups.mean()) if len(groups) else None,
            "median": float(rows.net.median()) if len(rows) else None,
            "per_year": float(rows.net.mean() * 252 / hold) if len(rows) else None,
            "p": sign_flip(groups),
        }
    return out


def reports(folder: Path, px: Prices) -> pd.DataFrame:
    """Earnings reports with the first session that could react to each."""
    rows = pd.read_parquet(folder / "earnings.parquet").dropna(subset=["act"])
    rows["symbol"] = rows["symbol"].str.replace(".", "-", regex=False)
    when = rows["at"].str[:19].pipe(pd.to_datetime)
    rows["late"] = when.dt.hour >= 12
    rows["day"] = when.dt.normalize()
    rows = rows[(rows.day >= "2015-07-01") & rows.symbol.isin(px.close.columns)]
    rows["react"] = [
        px.at(d + pd.Timedelta(days=1)) if late else px.at(d)
        for d, late in zip(rows.day, rows.late, strict=True)
    ]
    rows = rows.drop_duplicates(["symbol", "react"])
    rows["move"] = [
        px.hold(s, r - 1, r, at_open=False) for s, r in zip(rows.symbol, rows.react, strict=True)
    ]
    return rows.sort_values("day").reset_index(drop=True)


def past_rank(days: pd.Series, values: pd.Series) -> np.ndarray:
    """Share of the previous 365 days of values below each one."""
    d, v = days.to_numpy(), values.to_numpy(float)
    out = np.full(len(v), np.nan)
    for i in range(len(v)):
        lo, hi = np.searchsorted(d, d[i] - np.timedelta64(365, "D")), np.searchsorted(d, d[i])
        past = v[lo:hi]
        past = past[~np.isnan(past)]
        if len(past) >= 200 and not np.isnan(v[i]):
            out[i] = (past < v[i]).mean()
    return out


def earnings(folder: Path) -> list[dict]:
    """E1, E2 and E3."""
    px = Prices(folder / "px.parquet")
    names = [c for c in px.close.columns if c not in {"SPY", "IWM", "RSP"}]
    rows, cells = reports(folder, px), []
    print(f"earnings: {len(rows)} reports, {rows.symbol.nunique()} names")
    for label, column in (("E1 surprise drift", "sur"), ("E2 reaction drift", "move")):
        rank = past_rank(rows.day, rows[column])
        side = np.where(rank >= 0.8, 1, np.where(rank < 0.2, -1, 0))
        for hold in (5, 20, 60):
            for tag, keep in (("long and short", side != 0), ("long only", side > 0)):
                dates, net = [], []
                for s, r, d in zip(rows.symbol[keep], rows.react[keep], side[keep], strict=True):
                    got = px.hold(s, r + 1, r + hold, at_open=True)
                    base = px.average(names, r + 1, r + hold, at_open=True)
                    if np.isfinite(got - base):
                        dates.append(px.days[r + 1])
                        net.append(d * (got - base) - 0.002)
                cells.append(cell(f"{label} {hold}, {tag}", dates, net, hold))
    dates, net = [], []
    for s, r in zip(rows.symbol, rows.react, strict=True):
        got = px.hold(s, r - 6, r - 1, at_open=False)
        base = px.average(names, r - 6, r - 1, at_open=False)
        if np.isfinite(got - base):
            dates.append(px.days[r - 6])
            net.append(got - base - 0.002)
    return [*cells, cell("E3 run-up before the report", dates, net, 5)]


def dividends(folder: Path) -> list[dict]:
    """D1 and D2."""
    px = Prices(folder / "px.parquet")
    names = [c for c in px.close.columns if c not in {"SPY", "IWM", "RSP"}]
    one, two = ([], []), ([], [])
    for s in names:
        for day in px.div.index[px.div[s] > 0]:
            i = px.at(day)
            for store, a, b in ((one, i - 1, i), (two, i - 6, i - 1)):
                got = px.hold(s, a, b, at_open=False)
                base = px.average(names, a, b, at_open=False)
                if np.isfinite(got - base):
                    store[0].append(day)
                    store[1].append(got - base - 0.002)
    return [cell("D1 dividend capture", *one, 1), cell("D2 week before ex-date", *two, 5)]


def straddles(folder: Path) -> list[dict]:
    """E4, on real bids and asks, one window only."""
    px = Prices(folder / "px.parquet")
    rows = reports(folder, px)
    rows = rows[rows.day >= "2026-09-09"]
    cols = ["symbol", "day", "expiry", "right", "strike", "bid", "ask", "underlying_price"]
    panel = pd.read_parquet(folder.parents[1] / "panel.parquet", columns=cols)
    panel = panel[panel.symbol.isin(rows.symbol) & (panel.day >= "2026-08-25")]
    panel["expiry"] = pd.to_datetime(panel["expiry"])
    by = dict(tuple(panel.groupby("symbol", observed=True)))
    short, long = ([], []), ([], [])

    def pair(chain: pd.DataFrame, day: pd.Timestamp, expiry: pd.Timestamp, strike: float | None):
        now = chain[(chain.day == day) & (chain.expiry == expiry)]
        if now.empty:
            return None
        spot = float(now.underlying_price.iloc[0])
        if strike is None:
            both = now.groupby("strike").right.nunique()
            both = both[both == 2].index.to_numpy(float)
            if not len(both):
                return None
            strike = float(both[np.abs(both - spot).argmin()])
        legs = now[now.strike == strike]
        if legs.right.nunique() < 2:
            return None
        return strike, float(legs.bid.sum()), float(legs.ask.sum()), spot

    for s, r, late in zip(rows.symbol, rows.react, rows.late, strict=True):
        if s not in by or r >= len(px.days):
            continue
        chain, react = by[s], px.days[r]
        days = np.sort(chain.day.unique())
        before, after = days[days < react], days[days >= react]
        del late
        if len(before) < 6 or not len(after):
            continue
        last, first, early = (pd.Timestamp(x) for x in (before[-1], after[0], before[-6]))
        if (react - last).days > 4 or (first - react).days > 3:
            continue
        expiries = chain[(chain.day == last) & (chain.expiry > first)].expiry
        if expiries.empty:
            continue
        expiry = expiries.min()
        sold = pair(chain, last, expiry, None)
        back = pair(chain, first, expiry, sold[0]) if sold else None
        if sold and back and sold[1] > 0 and back[2] > 0:
            short[0].append(last)
            short[1].append((sold[1] - back[2]) / sold[3])
        bought = pair(chain, early, expiry, None)
        out = pair(chain, last, expiry, bought[0]) if bought else None
        if bought and out and bought[2] > 0:
            long[0].append(early)
            long[1].append((out[1] - bought[2]) / bought[3])
    return [
        cell("E4 straddle sold over the report, share of stock price", *short, 1),
        cell("E4 straddle bought a week before, share of stock price", *long, 5),
    ]


def insiders(folder: Path) -> list[dict]:
    """I1 and I2, dated by filing time."""
    rows = pd.read_parquet(folder / "insider.parquet")
    rows = rows[rows["Trade Type"].str.startswith("P")]
    rows["filed"] = pd.to_datetime(rows["Filing Date"], errors="coerce")
    rows["value"] = pd.to_numeric(rows["Value"].str.replace(r"[^0-9.]", "", regex=True))
    # The price on the form: Yahoo's is changed by later splits, which nobody knew then.
    rows["paid"] = pd.to_numeric(rows["Price"].str.replace(r"[^0-9.]", "", regex=True))
    rows = rows[rows.paid >= 2].dropna(subset=["filed"]).sort_values("filed")
    clusters, chiefs = [], []
    for s, own in rows.groupby("Ticker"):
        last = pd.Timestamp("2000-01-01")
        for when in own.filed.unique():
            window = own[(own.filed <= when) & (own.filed > when - pd.Timedelta(days=30))]
            if window["Insider Name"].nunique() >= 3 and (when - last).days > 90:
                clusters.append((s, pd.Timestamp(when)))
                last = pd.Timestamp(when)
        big = own[
            own["Title"].str.contains(r"\bCEO\b|\bCFO\b", regex=True) & (own.value >= 250_000)
        ]
        last = pd.Timestamp("2000-01-01")
        for when in big.filed.unique():
            if (when - last).days > 90:
                chiefs.append((s, pd.Timestamp(when)))
                last = pd.Timestamp(when)
    pd.Series(sorted({s for s, _ in clusters + chiefs})).to_csv(
        folder / "want_insider.txt", index=False, header=False
    )
    if not (folder / "px_insider.parquet").exists():
        print("names written, prices still to fetch")
        return []
    px = Prices(folder / "px_insider.parquet", folder / "px.parquet")
    cells = []
    for label, events in (("I1 insider cluster", clusters), ("I2 chief buying", chiefs)):
        found = sum(s in px.close.columns for s, _ in events)
        print(f"{label}: {len(events)} events, {1 - found / len(events):.0%} without prices")
        for hold in (21, 63, 126):
            dates, net = [], []
            for s, when in events:
                i = px.at(when.normalize() + pd.Timedelta(days=1))
                got = px.hold(s, i, i + hold - 1, at_open=True)
                base = px.hold("IWM", i, i + hold - 1, at_open=True)
                if np.isfinite(got - base):
                    dates.append(px.days[i])
                    net.append(got - base - 0.01)
            cells.append(cell(f"{label} {hold}", dates, net, hold))
    return cells


def index_and_spins(folder: Path) -> list[dict]:
    """S1 and X1 to X3."""
    changes = pd.read_parquet(folder / "spx.parquet")
    changes = changes.set_axis(["date", "add", "a", "drop", "r", "why", "refs"], axis=1)
    changes["date"] = pd.to_datetime(changes["date"], errors="coerce")
    changes = changes[changes.date >= "2016-01-01"]
    spin = pd.read_parquet(folder / "spin.parquet")
    spin["ticker"] = spin.name.str.extract(r"\(([A-Z]{1,5})[,)]")
    want = {*changes["add"], *changes["drop"], *spin.ticker.dropna()}
    want = sorted(w.replace(".", "-") for w in want if re.fullmatch(r"[A-Z.]{1,6}", str(w)))
    pd.Series(want).to_csv(folder / "want_index.txt", index=False, header=False)
    if not (folder / "px_index.parquet").exists():
        print("names written, prices still to fetch")
        return []
    px = Prices(folder / "px_index.parquet", folder / "px.parquet")
    cells = []
    for label, column, a, b, side in (
        ("X1 additions before the date", "add", -4, -1, 1),
        ("X2 additions shorted after", "add", 0, 20, -1),
        ("X3 removals bought", "drop", 0, 63, 1),
    ):
        dates, net, missing = [], [], 0
        for s, day in zip(changes[column], changes.date, strict=True):
            i = px.at(day)
            got = px.hold(str(s).replace(".", "-"), i + a, i + b, at_open=False)
            base = px.hold("SPY", i + a, i + b, at_open=False)
            missing += not np.isfinite(got)
            if np.isfinite(got - base):
                dates.append(day)
                net.append(side * (got - base) - 0.002)
        print(f"{label}: {missing} of {len(changes)} without prices")
        cells.append(cell(label, dates, net, b - a))
    firsts = []
    for s, filed in zip(spin.ticker, pd.to_datetime(spin.filed), strict=True):
        if s in px.close.columns:
            first = px.close[s].first_valid_index()
            # Older listings under the same ticker are not the spun-off company.
            if first is not None and 0 <= (first - filed).days < 540:
                firsts.append((s, px.at(first)))
    print(f"S1: {len(firsts)} spin-offs traceable of {len(spin)} registrations")
    for hold in (126, 252):
        dates, net = [], []
        for s, i in firsts:
            got = px.hold(s, i + 10, i + 10 + hold, at_open=False)
            base = px.hold("IWM", i + 10, i + 10 + hold, at_open=False)
            if np.isfinite(got - base):
                dates.append(px.days[i + 10])
                net.append(got - base - 0.01)
        cells.append(cell(f"S1 spin-offs {hold}", dates, net, hold))
    return cells


def funds(folder: Path) -> list[dict]:
    """C1, and today's widest gaps."""
    px = Prices(folder / "cef.parquet")
    pairs = [c for c in px.close.columns if f"X{c}X" in px.close.columns]
    nav = px.close[[f"X{c}X" for c in pairs]].set_axis(pairs, axis=1)
    price = px.close[pairs]
    # A value repeated for weeks is a dead feed, not a steady fund.
    fresh = nav.diff().ne(0).rolling(21).sum() >= 5
    gap = (price / nav - 1).where(fresh & nav.gt(0))
    gap = gap.where(gap.abs() < 0.5)
    away = gap - gap.rolling(252, min_periods=200).mean().shift(1)
    ends = pd.Series(range(len(px.days)), index=px.days).groupby(px.days.to_period("M")).last()
    dates, net, best = [], [], []
    for a, b in itertools.pairwise(ends):
        row = away.iloc[a].dropna()
        if len(row) < 40 or b + 1 >= len(px.days):
            continue
        pick = list(row.nsmallest(len(row) // 5).index)
        got = px.average(pick, a + 1, b + 1, at_open=False)
        base = px.average(list(row.index), a + 1, b + 1, at_open=False)
        dates.append(px.days[a + 1])
        net.append(got - base - 0.004)
        best.append(got - 0.004)
    now = pd.DataFrame({"gap": gap.iloc[-2], "from_own_year": away.iloc[-2]}).dropna()
    print(f"C1: {len(pairs)} funds with a daily net asset value, {len(dates)} months")
    print(now.nsmallest(8, "from_own_year").round(3).to_string())
    one = cell("C1 funds, widest fifth, against the average fund", dates, net, 21, freq="M")
    two = cell("C1 the same, plain return", dates, best, 21, freq="M")
    one["now"] = now.nsmallest(8, "from_own_year").round(4).to_dict("index")
    return [one, {**two, "context": True}]


PARTS = {
    "earnings": earnings,
    "dividends": dividends,
    "straddles": straddles,
    "insiders": insiders,
    "index": index_and_spins,
    "funds": funds,
}


def main() -> None:
    """Run the parts named, keep the others from the last run, and correct across all."""
    folder = Path(sys.argv[1])
    known = json.loads(OUT.read_text()) if OUT.exists() else {"parts": {}}
    for part in sys.argv[2:] or PARTS:
        known["parts"][part] = PARTS[part](folder)
    cells = [c for part in known["parts"].values() for c in part if not c.get("context")]
    chosen = [c for c in cells if (c["early"]["net"] or -1) > 0 and c["early"]["p"] < 0.10]
    for c, q in zip(cells, benjamini_hochberg([c["late"]["p"] for c in cells]), strict=True):
        c["q_late"] = float(q)
        c["passed"] = bool(c in chosen and q < 0.10 and (c["late"]["net"] or -1) > 0)
    known["tested"] = len(cells)
    OUT.write_text(json.dumps(known, indent=1), encoding="utf-8")
    for c in sorted(cells, key=lambda c: -(c["late"]["net"] or -9)):
        e, k = c["early"], c["late"]
        print(
            f"{c['name'][:52]:52} early {e['net'] or 0:+.2%} n{e['trades']:<5} p{e['p']:.3f}"
            f" late {k['net'] or 0:+.2%} med {k['median'] or 0:+.2%} n{k['trades']:<5}"
            f" p{k['p']:.3f} q{c['q_late']:.2f} {'PASS' if c['passed'] else ''}"
        )


if __name__ == "__main__":
    main()
