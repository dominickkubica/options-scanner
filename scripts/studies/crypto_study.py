"""Crypto: a wide sweep, the classic rules, and funding carry. Registered 2026-12-23.

Written before any result was seen; only coverage, gaps and listing dates had been read.

Data: Coinbase daily candles, 40 coins, and Hyperliquid hourly funding since July 2023.
Each coin's first day is dropped (opening auctions print nonsense) and so is the current,
unfinished day. The coins are ones worth listing in 2026 plus three that were renamed or
withdrawn, so every long result is flattered by survivorship and buy and hold is too.

DEV ends 2021-12-31, HOLDOUT starts 2022-02-01. A year is 365 days. A round trip costs
0.2% (a maker account) or 0.5% (a retail taker); gates use 0.5%.

  S  Sweep. `analytics.mass` over every entry it generates, at least 10 coins listed, so
     DEV really starts in August 2019. Finalists are the 20 best distinct entries by
     absolute DEV z. One passes if its DEV z clears the family bar, and its holdout score,
     same direction, has Benjamini-Hochberg q < 0.10 over the 20, and its holdout account
     at 0.5% beats both T-bills and the equal weight basket. (First run compared with zero;
     the one entry that let through earned 1% a year, so cash now means T-bills.)
  C  Classics, all named in advance. BTC and ETH, long or cash: close above the 50, 100 and
     200 day average, 28 day and 84 day return above zero. BTC on each weekday, and Saturday
     with Sunday. Weekly, the top fifth of coins by 7, 28 and 84 day return, against the
     basket. Timing p: the share of all calendar shifts of the position that do as well.
     Confirmed needs DEV q < 0.10, holdout p < 0.05 and a holdout net return above T-bills.
     Lead needs a holdout p < 0.10 and the same return, or a pass of only one gate half.
  F  Funding carry, no search: long spot, short the perpetual, equal notional, half as much
     again posted as margin, so a dollar of notional ties up 1.5. Always on, and a second
     version held only while the trailing week's funding exceeds 10% a year. 0.5% of
     notional for each full round trip. Compared with the average T-bill of the same year.
     The spot to perpetual gap at entry and exit is not modelled.

Run:  python scripts/studies/crypto_study.py <folder with crypto.parquet, funding.parquet>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from optscan.analytics import mass
from optscan.analytics.premium_stats import benjamini_hochberg

DEV_END = np.datetime64("2022-01-01")
HOLD_START = np.datetime64("2022-02-01")
YEAR = 365
COSTS = (0.002, 0.005)
MIN_COINS = 10
FINALISTS = 20
CAPITAL = 1.5
CARRY_COST = 0.005
CARRY_TRIGGER = 0.10
#: 13 week bill (^IRX), mean of each year.
BILL = {2022: 0.0200, 2023: 0.0505, 2024: 0.0495, 2025: 0.0405, 2026: 0.0377}
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def load(folder: Path) -> mass.Market:
    rows = pd.read_parquet(folder / "crypto.parquet").sort_values(["symbol", "day"])
    rows = rows[rows.day < rows.day.max()]
    rows = rows[rows.groupby("symbol").cumcount() > 0]
    wide = rows.pivot(index="day", columns="symbol")
    wide = wide.reindex(pd.date_range(wide.index[0], wide.index[-1]))
    return mass.Market(
        wide.index.values,
        tuple(wide["close"].columns),
        *(
            wide[name].to_numpy(np.float32, copy=True)
            for name in ("open", "high", "low", "close", "volume")
        ),
    )


def crypto_year(result: mass.Account) -> dict:
    """The account restated at 365 days a year; the engine assumes 252."""
    scale = YEAR / mass.SESSIONS_PER_YEAR
    return {
        "annual": round((1 + result.annual) ** scale - 1, 4),
        "sharpe": round(result.sharpe * scale**0.5, 2),
        "drawdown": round(result.drawdown, 3),
        "invested": round(result.invested, 2),
        "names": round(result.names, 1),
    }


def run_account(market, mask, horizon, *, short=False, cost=0.0) -> dict:
    costs = np.full(len(market.symbols), cost, dtype=np.float32)
    return crypto_year(mass.account(market, mask, horizon, short=short, costs=costs))


def sweep(market: mass.Market, spans: dict[str, slice], bills: float) -> dict:
    mass.MIN_NAMES = MIN_COINS
    known = mass.features(market)
    everything = list(mass.entries(known, mass.regimes(market, "BTC", None)))
    windows = {name: market.between(s.start, s.stop) for name, s in spans.items()}
    tables = {
        name: mass.score(
            (mass.Entry(e.label, e.mask[spans[name]]) for e in everything), mass.Scorer(window)
        )
        for name, window in windows.items()
    }
    dev, hold = tables["dev"], tables["hold"]
    bar = mass.family_bar(dev)
    order = np.argsort(-np.nan_to_num(np.abs(dev.z)))
    chosen, seen = [], set()
    for row in order:
        if dev.labels[row] not in seen and len(chosen) < FINALISTS:
            seen.add(dev.labels[row])
            chosen.append(int(row))
    masks = {e.label: e.mask for e in everything}
    basket = {
        name: run_account(w, np.isfinite(w.close), 1, cost=0.0) for name, w in windows.items()
    }
    agree = [np.sign(dev.z[r]) == np.sign(hold.z[r]) for r in chosen]
    one_sided = [
        None if np.isnan(hold.p[r]) else (hold.p[r] / 2 if same else 1 - hold.p[r] / 2)
        for r, same in zip(chosen, agree, strict=True)
    ]
    finalists = []
    for row, p, q in zip(chosen, one_sided, benjamini_hochberg(one_sided), strict=True):
        short = bool(dev.z[row] < 0)
        mask, horizon = masks[dev.labels[row]], dev.horizons[row]
        nets = {
            f"{name} net {cost:.1%}": run_account(
                windows[name], mask[spans[name]], horizon, short=short, cost=cost
            )
            for name in windows
            for cost in COSTS
        }
        later = nets["hold net 0.5%"]["annual"]
        finalists.append(
            {
                "entry": dev.labels[row],
                "side": "short" if short else "long",
                "days": horizon,
                "dev_z": round(float(dev.z[row]), 2),
                "hold_z": round(float(hold.z[row]), 2),
                "hold_p": p,
                "hold_q": q,
                "trades": [int(dev.trades[row]), int(hold.trades[row])],
                "hold_mean_over_null": round(float(hold.mean[row] - hold.null[row]), 4),
                "passes": bool(
                    abs(dev.z[row]) > bar
                    and q is not None
                    and q < 0.10
                    and later > max(bills, basket["hold"]["annual"])
                ),
                **nets,
            }
        )
    # Chosen on DEV net return alone, for a reader who only cares about the biggest number.
    richest = []
    for row in order[:400]:
        if np.isnan(dev.z[row]):
            continue
        short = bool(dev.z[row] < 0)
        mask = masks[dev.labels[row]]
        first, second = (
            run_account(windows[n], mask[spans[n]], dev.horizons[row], short=short, cost=0.005)
            for n in ("dev", "hold")
        )
        richest.append((first["annual"], second["annual"], dev.labels[row], dev.horizons[row]))
    richest.sort(reverse=True)
    later = np.array([r[1] for r in richest])
    return {
        "strategies": 2 * len(dev.z),
        "scored": int(np.isfinite(dev.z).sum()),
        "family_bar": round(bar, 2),
        "best_dev_z": round(float(np.nanmax(np.abs(dev.z))), 2),
        "above_bar": int((np.abs(dev.z) > bar).sum()),
        "carry": round(mass.rank_carry(dev.z, hold.z), 3),
        "carry_by_horizon": {
            h: round(
                mass.rank_carry(
                    np.where(np.array(dev.horizons) == h, dev.z, np.nan),
                    np.where(np.array(hold.horizons) == h, hold.z, np.nan),
                ),
                3,
            )
            for h in mass.HORIZONS
        },
        "basket": basket,
        "finalists": finalists,
        "richest_on_dev": richest[:10],
        "top400_holdout_annual": {
            "median": round(float(np.median(later)), 4),
            "share_above_zero": round(float((later > 0).mean()), 3),
        },
    }


def timed(position: np.ndarray, move: np.ndarray, cost: float) -> np.ndarray:
    """Daily return of a long or cash position known the day before."""
    held = np.concatenate([[0.0], position[:-1].astype(float)])
    return held * move - np.abs(np.diff(held, prepend=0.0)) * cost / 2


def shift_p(position: np.ndarray, move: np.ndarray) -> float:
    """Share of calendar shifts of the position whose mean daily return is as high."""
    held = np.concatenate([[0.0], position[:-1].astype(float)])
    lines = np.fft.irfft(np.conj(np.fft.rfft(held)) * np.fft.rfft(move), n=len(move))
    away = lines[7:-7]
    return float((1 + (away >= lines[0] - 1e-12).sum()) / (len(away) + 1))


def money(daily: np.ndarray) -> dict:
    return {
        k: round(float(getattr(mass.summarise(daily, per_year=YEAR), k)), 4)
        for k in ("annual", "sharpe", "drawdown")
    }


def verdict(dev_q, hold_p, net, bills) -> str:
    beats = net > bills
    if dev_q is not None and dev_q < 0.10 and hold_p < 0.05 and beats:
        return "confirmed"
    return "lead" if hold_p < 0.10 and beats else "no edge"


def judge(rows: list[dict], bills: float) -> list[dict]:
    for row, q in zip(rows, benjamini_hochberg([r["dev"]["p"] for r in rows]), strict=True):
        row["dev_q"] = q
        row["verdict"] = verdict(q, row["hold"]["p"], row["hold"]["net 0.5%"]["annual"], bills)
    return rows


def classics(market: mass.Market, spans: dict[str, slice], bills: float) -> dict:
    frame = pd.DataFrame(market.close, index=market.days, columns=market.symbols).astype(float)
    move = frame.pct_change(fill_method=None).fillna(0.0)
    rules: list[tuple[str, str, np.ndarray]] = []
    for coin in ("BTC", "ETH"):
        price = frame[coin]
        for days in (50, 100, 200):
            above = (price > price.rolling(days).mean()).to_numpy()
            rules.append((f"{coin} above {days}d average", coin, above))
        for days in (28, 84):
            rules.append((f"{coin} {days}d return above zero", coin, (price > price.shift(days))))
    # The position is set the day before the day it earns, hence the shift back by one.
    earns = pd.Series(market.days).dt.dayofweek.shift(-1).to_numpy()
    for index, name in enumerate(WEEKDAYS):
        rules.append((f"BTC {name} only", "BTC", earns == index))
    rules.append(("BTC weekend only", "BTC", earns >= 5))
    rows = []
    for name, coin, rule in rules:
        position = np.asarray(rule)
        row = {"rule": name}
        for window, span in spans.items():
            there = move[coin].to_numpy()[span]
            mine = position[span]
            row[window] = {
                "p": shift_p(mine, there),
                "invested": round(float(mine.mean()), 2),
                "switches": int(np.abs(np.diff(mine.astype(int))).sum()),
                **{f"net {c:.1%}": money(timed(mine, there, c)) for c in COSTS},
            }
        rows.append(row)
    # Weekly momentum, one close to the close seven days on, against the equal weight basket.
    weeks = np.arange(6, len(frame), 7)
    grid = frame.iloc[weeks]
    after = grid.shift(-1) / grid - 1
    for days in (7, 28, 84):
        past = (frame / frame.shift(days) - 1).iloc[weeks].where(after.notna())
        enough = past.notna().sum(axis=1) >= MIN_COINS
        top = past.rank(axis=1, pct=True) > 0.8
        weight = top.div(top.sum(axis=1), axis=0)[enough]
        base = after.where(past.notna()).mean(axis=1)[enough]
        gross = (weight * after.loc[weight.index]).sum(axis=1)
        turned = weight.fillna(0).diff().abs().sum(axis=1)
        row = {"rule": f"weekly top fifth by {days}d return"}
        for window, span in spans.items():
            lo, hi = market.days[span][0], market.days[span][-1]
            take = (gross.index >= lo) & (gross.index <= hi)
            extra = (gross - base)[take].to_numpy()
            signs = np.random.default_rng(0).choice([-1, 1], size=(10_000, len(extra)))
            row[window] = {
                "p": float((1 + ((signs * extra).mean(axis=1) >= extra.mean()).sum()) / 10_001),
                "weeks": int(take.sum()),
                "over_basket_per_week": round(float(extra.mean()), 4),
                **{
                    f"net {c:.1%}": {
                        k: round(float(getattr(result, k)), 4)
                        for k in ("annual", "sharpe", "drawdown")
                    }
                    for c in COSTS
                    for result in [
                        mass.summarise(
                            (gross - turned * c / 2)[take].fillna(0).to_numpy(), per_year=52
                        )
                    ]
                },
            }
        rows.append(row)
    hold = {
        coin: {w: money(move[coin].to_numpy()[s]) for w, s in spans.items()}
        for coin in ("BTC", "ETH")
    }
    return {"buy_and_hold": hold, "rules": judge(rows, bills)}


def carry(folder: Path) -> dict:
    rows = pd.read_parquet(folder / "funding.parquet")
    rows["day"] = pd.to_datetime(rows.t, unit="ms").dt.floor("D")
    daily = rows.groupby(["day", "coin"]).rate.sum().unstack()
    counts = rows.groupby("coin").size()
    daily = daily[[c for c in daily if counts[c] > 0.95 * counts["BTC"]]]
    daily["equal mix"] = daily.mean(axis=1, skipna=False)
    out = {}
    for coin in daily:
        mine = daily[coin].dropna()
        on = (mine.rolling(7).mean() * YEAR > CARRY_TRIGGER).shift(1, fill_value=False)
        flips = on.astype(int).diff().abs().fillna(0)
        versions = {
            "always": mine,
            "when rich": mine * on - flips * CARRY_COST / 2,
        }
        result = {}
        for name, series in versions.items():
            curve = series.cumsum()
            fall = curve - curve.cummax()
            years = {}
            for year, part in series.groupby(series.index.year):
                fee = CARRY_COST if name == "always" else 0.0
                full = part.sum() / len(part) * YEAR
                years[int(year)] = round(float((full - fee) / CAPITAL), 4)
            fee = 0.0 if name == "when rich" else CARRY_COST / (len(series) / YEAR)
            result[name] = {
                "annual_on_capital": round(float((series.mean() * YEAR - fee) / CAPITAL), 4),
                "by_year": years,
                "worst_fall": round(float(fall.min() / CAPITAL), 4),
                "worst_30d": round(float(series.rolling(30).sum().min() / CAPITAL), 4),
                "negative_days": round(float((mine < 0).mean()), 3),
                "invested": 1.0 if name == "always" else round(float(on.mean()), 2),
            }
        last = mine.tail(90)
        result["last_90d_annual_on_capital"] = round(float(last.mean() * YEAR / CAPITAL), 4)
        out[coin] = {"since": str(mine.index[0].date()), **result}
    return {"t_bill": BILL, "coins": out}


def main(folder: Path) -> None:
    market = load(folder)
    days = market.days
    listed = np.isfinite(market.close).sum(axis=1)
    broad = int(np.argmax(listed >= MIN_COINS))
    end, start = int(np.searchsorted(days, DEV_END)), int(np.searchsorted(days, HOLD_START))
    bills = float(np.mean(list(BILL.values())))
    result = {
        "days": [str(days[0])[:10], str(days[-1])[:10]],
        "sweep_dev_starts": str(days[broad])[:10],
        "sweep": sweep(market, {"dev": slice(broad, end), "hold": slice(start, len(days))}, bills),
        "classics": classics(
            market, {"dev": slice(0, end), "hold": slice(start, len(days))}, bills
        ),
        "carry": carry(folder),
    }
    out = Path(__file__).parent / "results" / "crypto_study.json"
    out.write_text(json.dumps(result, indent=1, default=float) + "\n", encoding="utf-8")
    print(f"wrote {out}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
