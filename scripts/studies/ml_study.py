"""Machine learning, lead-lag, pairs and the overnight split, registered 2026-12-23.

Data: 294 symbols of adjusted daily bars, 2016-09 to 2026-12. A rule sees nothing after a
session's close and trades the next open. Costs are each symbol's own Corwin-Schultz
round trip (`analytics/costs.py`), half on the way in and half on the way out.

## Known biases, fixed or named before running

* The universe is names that were interesting in 2026, so every raw return is inflated.
  The comparison is always the same names held equal weight. That does not cure a model
  that learns "what a future winner looks like", so M is also scored on timing alone: each
  prediction less that symbol's own trailing 252 session average prediction.
* `price` is left out of the features. An adjusted price is low today because of splits
  that happen later, which is the future written into the past.
* Bad bars: SOXX alternates between split-adjusted and unadjusted from 2026-09-09 and is
  cut there. AA (2016), RTX (2020) and WOLF (2025) carry a spin-off or reorganisation as a
  price move, and the bars before each are rescaled so that session returns nothing.

## Hypotheses and gates

  M  LightGBM, one untuned setting, expanding window, retrained each January, tested 2019
     on. Target: rank within the day of the open to open return over h = 5 or 21 sessions.
     Training stops h + 5 sessions before the test year. Ridge is the baseline; a model
     trained on labels shuffled within each day is the control and must show no IC.
     PASS: IC t > 2 over 21 session blocks; top decile, net, beats the universe held with
     sign-flip p < 0.05 over 21 session blocks; ahead in at least 5 of 8 years; and the
     timing-only IC t > 2. LEAD: ahead net, with three of those four.
  L  Lead-lag. Market-relative return of i on day t against j from the open of t+1 to the
     open of t+2, every ordered pair. Found on data to 2021-12, checked from 2022-02.
     PASS: pairs at BH q < 0.05 keep their sign in the check more often than under shifted
     calendars, and an account trading them is positive net in the check.
     Also: each ETF, and each group's own average, against its members.
  P  Pairs. Every 126 sessions, the 20 closest pairs inside a group over the last 252, by
     squared distance of normalised prices. Open at two deviations, close at the mean or
     the end of the period. PASS: net positive in both halves, block p < 0.05 in the check.
  O  Overnight (close to open) against intraday for SPY, QQQ, IWM at 0, 1 and 2bp a day.
     PASS: overnight beats buy and hold net of 1bp in both halves.

Parts, because LightGBM lives in its own environment:
  project python  ml_study.py export <dir>     features, targets, costs
  ml python       ml_study.py fit <dir>        predictions
  project python  ml_study.py report <dir>     M
  project python  ml_study.py leadlag|pairs|overnight <dir>
"""

# ruff: noqa: PLC0415, PLR0915
from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

HORIZONS = (5, 21)
FIRST_TEST = 2019
TRAIN_STRIDE = {5: 2, 21: 5}
BLOCK = 21
RESULTS = Path(__file__).parent / "results" / "ml_study.json"
SPLIT, CHECK = np.datetime64("2022-01-01"), np.datetime64("2022-02-01")
ETFS = [
    "SPY",
    "QQQ",
    "IWM",
    "DIA",
    "SMH",
    "SOXX",
    "XLK",
    "XLF",
    "XLE",
    "XLV",
    "XLI",
    "XLY",
    "XLP",
    "XLU",
    "XLB",
    "XLC",
    "GLD",
    "SLV",
    "GDX",
    "TLT",
    "HYG",
    "URA",
    "XME",
    "COPX",
    "ARKK",
    "LIT",
    "REMX",
]


def save(part: str, rows) -> None:
    held = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}
    held[part] = rows
    RESULTS.write_text(json.dumps(held, indent=1) + "\n", encoding="utf-8")


def block_t(values, block: int = BLOCK) -> tuple[float, float, int]:
    """Mean, t over consecutive blocks, and how many blocks."""
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values)]
    count = len(values) // block
    means = values[: count * block].reshape(count, block).mean(axis=1)
    return float(values.mean()), float(means.mean() / means.std(ddof=1) * math.sqrt(count)), count


def flip_p(daily, block: int = BLOCK, draws: int = 20_000) -> float:
    """One sided p that a daily series averages above zero, flipping whole blocks."""
    daily = np.asarray(daily, dtype=float)
    count = len(daily) // block
    means = daily[: count * block].reshape(count, block).mean(axis=1)
    signs = np.random.default_rng(0).choice([-1.0, 1.0], size=(draws, count))
    return float((1 + ((signs @ means) / count >= means.mean()).sum()) / (draws + 1))


def money(daily) -> dict:
    daily = np.asarray(daily, dtype=float)
    curve = np.cumprod(1 + daily)
    peak = np.maximum.accumulate(np.maximum(curve, 1.0))
    return {
        "annual": round(float(curve[-1] ** (252 / len(daily)) - 1), 4),
        "sharpe": round(float(daily.mean() / daily.std() * math.sqrt(252)), 2),
        "drawdown": round(float((curve / peak - 1).min()), 3),
    }


def export(folder: Path) -> None:
    import sqlite3

    import pandas as pd

    from optscan.analytics import mass
    from optscan.analytics.costs import estimate_spread
    from optscan.config import get_settings
    from optscan.universe import load_universe

    path = Path(get_settings().sqlite_path).as_posix()
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    rows = pd.read_sql_query(
        "select symbol, session_date d, open, high, low, close, volume from vendor_daily "
        "where source = 'alpaca'",
        conn,
    )
    wide = rows.pivot(index="d", columns="symbol")
    names = list(wide["close"].columns)
    days = pd.to_datetime(wide.index).to_numpy()
    prices = {k: wide[k].to_numpy(np.float64).copy() for k in ("open", "high", "low", "close")}
    volume = wide["volume"].to_numpy(np.float64).copy()
    cut = np.searchsorted(days, np.datetime64("2026-09-09"))
    for table in (*prices.values(), volume):
        table[cut:, names.index("SOXX")] = np.nan
    for symbol, day in (("AA", "2016-11-01"), ("RTX", "2020-04-03"), ("WOLF", "2025-09-29")):
        at, col = np.searchsorted(days, np.datetime64(day)), names.index(symbol)
        scale = prices["open"][at, col] / prices["close"][at - 1, col]
        for table in prices.values():
            table[:at, col] *= scale
    market = mass.Market(
        days,
        tuple(names),
        *(prices[k].astype(np.float32) for k in ("open", "high", "low", "close")),
        volume=volume.astype(np.float32),
    )
    known = mass.features(market)
    known.pop("price")
    costs = []
    for col in range(len(names)):
        good = np.isfinite(prices["high"][:, col])
        bars = [
            SimpleNamespace(high=h, low=low)
            for h, low in zip(prices["high"][good, col], prices["low"][good, col], strict=True)
        ]
        found = estimate_spread(names[col], bars)
        costs.append(found.round_trip_cost if found else np.nan)
    costs = np.where(np.isfinite(costs), costs, np.nanmedian(costs))
    vix = pd.read_sql_query(
        "select session_date d, close from vol_index where index_symbol = '^VIX'", conn
    ).set_index("d")["close"]
    vix = vix.reindex(wide.index).ffill().to_numpy(np.float32)
    book = load_universe()
    groups = {k: [s for s in v if s in names] for k, v in book.groups.items()}
    stack = np.stack([mass.ranks(v) for v in known.values()], axis=2)
    np.savez(
        folder / "ml_data.npz",
        x=stack,
        days=days,
        symbols=np.array(names),
        features=np.array(list(known)),
        vix=vix,
        costs=costs,
        **{k: v.astype(np.float32) for k, v in prices.items()},
        **{f"fwd{h}": mass.forward(market, h) for h in HORIZONS},
    )
    (folder / "ml_groups.json").write_text(json.dumps(groups), encoding="utf-8")
    print(stack.shape, "median cost bp", round(float(np.median(costs)) * 1e4, 1))
    print({k: len(v) for k, v in groups.items()})


def day_ranks(table):
    """Rank within each day, -0.5 to 0.5, NaN kept."""
    order = np.argsort(np.argsort(table, axis=1), axis=1).astype(np.float32)
    count = np.isfinite(table).sum(axis=1, keepdims=True)
    return np.where(np.isfinite(table), (order + 0.5) / np.maximum(count, 1) - 0.5, np.nan)


def fit(folder: Path) -> None:
    import lightgbm as lgb
    from sklearn.linear_model import Ridge

    data = np.load(folder / "ml_data.npz")
    x, days, vix = data["x"], data["days"], data["vix"]
    names = [str(f) for f in data["features"]]
    close = data["close"]
    average = np.nanmean(close[21:] / close[:-21] - 1, axis=1)
    month = np.concatenate([np.full(21, np.nan), average])
    wide = np.broadcast_to(vix[:, None, None], (*x.shape[:2], 1))
    drift = np.broadcast_to(month[:, None, None], (*x.shape[:2], 1)).astype(np.float32)
    full = np.concatenate([x, wide, drift], axis=2).astype(np.float32)
    columns = [*names, "VIX", "market 21d"]
    years = days.astype("datetime64[Y]").astype(int) + 1970
    rng = np.random.default_rng(7)
    out, weight = {}, {}
    knobs = {
        "objective": "regression",
        "learning_rate": 0.03,
        "num_leaves": 31,
        "min_data_in_leaf": 500,
        "feature_fraction": 0.5,
        "bagging_fraction": 0.7,
        "bagging_freq": 1,
        "lambda_l2": 10.0,
        "num_threads": 3,
        "verbosity": -1,
        "seed": 1,
    }
    for horizon in HORIZONS:
        target = day_ranks(data[f"fwd{horizon}"])
        shuffled = target.copy()
        for row in shuffled:
            seen = np.flatnonzero(np.isfinite(row))
            row[seen] = row[rng.permutation(seen)]
        for kind in ("lgbm", "ridge", "shuffled"):
            out[f"{kind}{horizon}"] = np.full(target.shape, np.nan, dtype=np.float32)
        gain = np.zeros(len(columns))
        for year in range(FIRST_TEST, 2027):
            test = np.flatnonzero(years == year)
            # Training labels settle before the test year opens, with a week to spare.
            last = test[0] - horizon - 5
            train = np.arange(252, last, TRAIN_STRIDE[horizon])
            seen = np.isfinite(target[train]) & np.isfinite(x[train]).any(axis=2)
            block, truth = full[train][seen], target[train][seen]
            live = np.isfinite(x[test]).any(axis=2)
            ask = full[test][live]
            model = lgb.train(knobs, lgb.Dataset(block, truth), 300)
            gain += model.feature_importance("gain")
            fake = lgb.train(knobs, lgb.Dataset(block, shuffled[train][seen]), 300)
            size = len(names)
            line = Ridge(alpha=1000.0).fit(np.nan_to_num(block[:, :size] - 0.5), truth)
            for kind, guess in (
                ("lgbm", model.predict(ask, num_threads=3)),
                ("shuffled", fake.predict(ask, num_threads=3)),
                ("ridge", line.predict(np.nan_to_num(ask[:, :size] - 0.5))),
            ):
                part = np.full(live.shape, np.nan, dtype=np.float32)
                part[live] = guess
                out[f"{kind}{horizon}"][test] = part
            print(horizon, year, len(truth), flush=True)
        top = np.argsort(-gain)[:12]
        weight[horizon] = {columns[i]: round(float(gain[i] / gain.sum()), 3) for i in top}
    np.savez(folder / "ml_predictions.npz", **out)
    (folder / "ml_gain.json").write_text(json.dumps(weight), encoding="utf-8")


def spearman(guess, truth):
    both = np.isfinite(guess) & np.isfinite(truth)
    a = day_ranks(np.where(both, guess, np.nan))
    b = day_ranks(np.where(both, truth, np.nan))
    top = np.nansum(a * b, axis=1)
    size = np.sqrt(np.nansum(a * a, axis=1) * np.nansum(b * b, axis=1))
    return np.where(size > 0, top / np.maximum(size, 1e-9), np.nan)


def held_weights(pick, horizon: int):
    """Equal weight on every open tranche: a signal at close t is held from open t+1."""
    count = np.cumsum(pick, axis=0, dtype=np.int32)
    held = count.copy()
    held[horizon:] -= count[:-horizon]
    held = np.vstack([np.zeros((1, held.shape[1]), np.int32), held[:-1]])
    return held / np.maximum(held.sum(axis=1, keepdims=True), 1)


def daily_return(weight, move, costs):
    traded = np.abs(np.diff(weight, axis=0, prepend=np.zeros((1, weight.shape[1]))))
    return (weight * move).sum(axis=1) - (traded * costs / 2).sum(axis=1)


def open_moves(data):
    price = data["open"].astype(float)
    move = np.zeros_like(price)
    move[:-1] = price[1:] / price[:-1] - 1
    return np.where(np.isfinite(move), move, 0.0)


def report(folder: Path) -> None:
    data, guesses = np.load(folder / "ml_data.npz"), np.load(folder / "ml_predictions.npz")
    gain = json.loads((folder / "ml_gain.json").read_text(encoding="utf-8"))
    move, costs, days = open_moves(data), data["costs"], data["days"]
    years = days.astype("datetime64[Y]").astype(int) + 1970
    test = years >= FIRST_TEST
    alive = np.isfinite(data["close"])
    base = daily_return(held_weights(alive, 21), move, costs)[test]
    volume = data["x"][:, :, list(data["features"]).index("dollar volume")]
    big = volume >= 0.5
    rows = [{"label": "universe held equal weight", **money(base)}]
    print(rows[0])
    for horizon in HORIZONS:
        truth = data[f"fwd{horizon}"]
        for kind in ("lgbm", "ridge", "shuffled"):
            guess = guesses[f"{kind}{horizon}"]
            place = day_ranks(guess)
            seen = np.isfinite(guess)
            total = np.cumsum(np.nan_to_num(guess), axis=0)
            count = np.cumsum(seen, axis=0)
            total[252:] -= total[:-252].copy()
            count[252:] -= count[:-252].copy()
            timing = np.where(count > 60, guess - total / np.maximum(count, 1), np.nan)
            ic = block_t(spearman(guess, truth)[test])
            when = block_t(spearman(timing, truth)[test])
            liquid = block_t(spearman(np.where(big, guess, np.nan), truth)[test])
            top = daily_return(held_weights(place > 0.4, horizon), move, costs)[test]
            gross = daily_return(held_weights(place > 0.4, horizon), move, costs * 0)[test]
            low = daily_return(held_weights(place < -0.4, horizon), move, costs * 0)[test]
            short = -daily_return(held_weights(place < -0.4, horizon), move, -costs)[test]
            rank_big = day_ranks(np.where(big, guess, np.nan))
            large = daily_return(held_weights(rank_big > 0.4, horizon), move, costs)[test]
            large_base = daily_return(held_weights(big & alive, 21), move, costs)[test]
            late = daily_return(held_weights(day_ranks(timing) > 0.4, horizon), move, costs)[test]
            by_year = {
                int(y): [
                    round(float(np.prod(1 + top[years[test] == y]) - 1), 3),
                    round(float(np.prod(1 + base[years[test] == y]) - 1), 3),
                ]
                for y in np.unique(years[test])
            }
            row = {
                "label": f"{kind} {horizon}d",
                "ic": round(ic[0], 4),
                "ic_t": round(ic[1], 2),
                "timing_ic_t": round(when[1], 2),
                "liquid_ic_t": round(liquid[1], 2),
                "blocks": ic[2],
                "long": money(top),
                "gross": money(gross)["annual"],
                "bottom_decile_gross": money(low)["annual"],
                "excess_p": round(flip_p(top - base), 4),
                "years_ahead": sum(a > b for a, b in by_year.values()),
                "long_short": money(top + short),
                "liquid_half_long": money(large),
                "liquid_half_held": money(large_base),
                "liquid_excess_p": round(flip_p(large - large_base), 4),
                "timing_only_long": money(late),
                "timing_excess_p": round(flip_p(late - base), 4),
                "by_year": by_year,
            }
            # Added after the first run, so it decides nothing: at what cost would it pay?
            row["post_hoc_flat_cost"] = {}
            for points in (0, 5, 10, 20):
                flat = costs * 0 + points / 1e4
                mine = daily_return(held_weights(place > 0.4, horizon), move, flat)[test]
                them = daily_return(held_weights(alive, 21), move, flat)[test]
                row["post_hoc_flat_cost"][f"{points}bp"] = [
                    money(mine)["annual"],
                    money(them)["annual"],
                    round(flip_p(mine - them), 4),
                    round(flip_p((mine - them)[years[test] >= 2023]), 4),
                ]
            if kind == "lgbm":
                row["importance"] = gain[str(horizon)]
            rows.append(row)
            print(json.dumps(row))
    save("machine_learning", rows)


def leadlag(folder: Path) -> None:
    data = np.load(folder / "ml_data.npz")
    names = [str(s) for s in data["symbols"]]
    groups = json.loads((folder / "ml_groups.json").read_text(encoding="utf-8"))
    close, days, costs = data["close"].astype(float), data["days"], data["costs"]
    lead = np.full_like(close, np.nan)
    lead[1:] = close[1:] / close[:-1] - 1
    price = data["open"].astype(float)
    follow = np.full_like(close, np.nan)
    follow[:-2] = price[2:] / price[1:-1] - 1
    early, late = days < SPLIT, days >= CHECK
    full = np.isfinite(close[early]).mean(axis=0) > 0.95
    full &= np.isfinite(close[late]).mean(axis=0) > 0.95
    lead, follow = lead[:, full], follow[:, full]
    kept = [n for n, f in zip(names, full, strict=True) if f]
    cost = costs[full]

    def relative(table):
        table = table - np.nanmean(table, axis=1, keepdims=True)
        # A few crash days otherwise decide every correlation.
        size = np.nanstd(table, axis=0)
        return np.nan_to_num(np.clip(table / size, -4, 4))

    a, b = relative(lead), relative(follow)

    def correlate(left, right):
        left, right = left - left.mean(axis=0), right - right.mean(axis=0)
        size = np.outer(np.linalg.norm(left, axis=0), np.linalg.norm(right, axis=0))
        return left.T @ right / size

    from scipy.stats import norm

    from optscan.analytics.premium_stats import benjamini_hochberg

    n = int(early.sum())
    first, second = correlate(a[early], b[early]), correlate(a[late], b[late])
    own = np.eye(len(kept), dtype=bool)

    def chosen(table):
        p = 2 * norm.sf(np.abs(table) * math.sqrt(n))
        flat = p[~own]
        q = np.array(benjamini_hochberg(flat.tolist()))
        out = np.zeros_like(own)
        out[~own] = q < 0.05
        return out

    picked = chosen(first)
    agree = float((np.sign(first) == np.sign(second))[picked].mean()) if picked.any() else 0.0
    carry = float(np.corrcoef(first[~own], second[~own])[0, 1])
    rng = np.random.default_rng(0)
    null_count, null_carry, null_agree = [], [], []
    for shift in rng.integers(30, n - 30, 20):
        moved = correlate(np.roll(a[early], shift, axis=0), b[early])
        chance = chosen(moved)
        null_count.append(int(chance.sum()))
        null_carry.append(float(np.corrcoef(moved[~own], second[~own])[0, 1]))
        if chance.any():
            null_agree.append(float((np.sign(moved) == np.sign(second))[chance].mean()))

    # The account: each day hold the followers whose picked leaders point up hardest.
    weights = np.where(picked, first, 0.0)
    signal = a @ weights
    price = price[:, full]
    move = np.zeros_like(price)
    move[:-1] = price[1:] / price[:-1] - 1
    move = np.where(np.isfinite(move), move, 0.0)
    active = (weights != 0).any(axis=0)
    place = day_ranks(np.where(active, signal, np.nan))
    base = daily_return(held_weights(np.isfinite(price), 21), move, cost)
    rows = {
        "names": len(kept),
        "pairs": int((~own).sum()),
        "picked": int(picked.sum()),
        "picked_under_shift": [int(np.median(null_count)), max(null_count)],
        "sign_kept": round(agree, 3),
        "sign_kept_under_shift": round(float(np.mean(null_agree)), 3) if null_agree else None,
        "carry": round(carry, 3),
        "carry_under_shift_max": round(max(null_carry), 3),
        "mean_check_corr": round(float((np.sign(first) * second)[picked].mean()), 4)
        if picked.any()
        else None,
    }
    for label, window in (("found", early), ("check", late)):
        gross = daily_return(held_weights(place > 0.4, 1), move, cost * 0)[window]
        net = daily_return(held_weights(place > 0.4, 1), move, cost)[window]
        rows[label] = {
            "gross": money(gross),
            "net": money(net),
            "held": money(base[window]),
            "gross_excess_p": round(flip_p(gross - base[window]), 4),
        }
    self_first, self_second = np.diag(first), np.diag(second)
    rows["own_lag"] = {
        "mean_found": round(float(self_first.mean()), 4),
        "mean_check": round(float(self_second.mean()), 4),
    }
    # Leaders to members: an ETF, or the group's other names, in market-relative terms.
    table = []
    for group, members in groups.items():
        inside = [kept.index(m) for m in members if m in kept and m not in ETFS]
        if len(inside) < 5:
            continue
        cells = {}
        for label, window in (("found", early), ("check", late)):
            total = a[:, inside].sum(axis=1, keepdims=True)
            peers = (total - a[:, inside]) / (len(inside) - 1)
            daily = (peers * b[:, inside]).mean(axis=1)[window]
            cells[label] = round(block_t(daily)[1], 2)
        table.append({"leader": f"peers of {group}", "members": len(inside), **cells})
        for etf in ETFS:
            if etf in kept:
                col = kept.index(etf)
                cell = {
                    label: round(block_t((a[:, [col]] * b[:, inside]).mean(axis=1)[w])[1], 2)
                    for label, w in (("found", early), ("check", late))
                }
                table.append({"leader": f"{etf} to {group}", "members": len(inside), **cell})
    strong = [r for r in table if abs(r["found"]) > 3]
    rows["leaders_tested"] = len(table)
    rows["leaders_over_t3"] = strong
    rows["leaders_same_sign"] = sum(r["found"] * r["check"] > 0 for r in strong)
    rows["leaders_confirmed_t2"] = sum(
        r["found"] * r["check"] > 0 and abs(r["check"]) > 2 for r in strong
    )
    print(json.dumps(rows, indent=1))
    save("lead_lag", rows)


def pairs(folder: Path) -> None:
    data = np.load(folder / "ml_data.npz")
    names = [str(s) for s in data["symbols"]]
    groups = json.loads((folder / "ml_groups.json").read_text(encoding="utf-8"))
    close, price = data["close"].astype(float), data["open"].astype(float)
    costs, days, move = data["costs"], data["days"], open_moves(data)
    group_of = {}
    for members in groups.values():
        for m in members:
            group_of.setdefault(m, set()).add(id(members))
    size = len(names)
    same = np.array(
        [[bool(group_of.get(a, set()) & group_of.get(b, set())) for b in names] for a in names]
    )
    same &= np.triu(np.ones((size, size), dtype=bool), 1)
    gross, net = np.zeros(len(days)), np.zeros(len(days))
    trades = 0
    for start in range(252, len(days) - 5, 126):
        form = close[start - 252 : start]
        good = np.isfinite(form).all(axis=0)
        path = np.where(good, form / form[0], np.nan)
        scale = path - np.nanmean(path, axis=0)
        square = np.nansum(scale**2, axis=0)
        distance = (
            square[:, None] + square[None] - 2 * np.nan_to_num(scale).T @ np.nan_to_num(scale)
        )
        distance = np.where(same & good[:, None] & good[None], distance, np.inf)
        for flat in np.argsort(distance, axis=None)[:20]:
            i, j = divmod(int(flat), size)
            gap = np.log(form[:, i]) - np.log(form[:, j])
            middle, deviation = gap.mean(), gap.std()
            side = 0
            stop = min(start + 126, len(days) - 1)
            for day in range(start, stop):
                wanted = side
                now = (
                    (math.log(close[day, i] / close[day, j]) - middle) / deviation
                    if (np.isfinite(close[day, [i, j]]).all())
                    else 0.0
                )
                if side == 0 and abs(now) > 2 and day < stop - 1:
                    wanted = -int(np.sign(now))
                elif side and (now * side >= 0 or day == stop - 1):
                    wanted = 0
                if wanted != side:
                    trades += wanted != 0
                    net[day + 1] -= (costs[i] + costs[j]) / 2 / 40
                    side = wanted
                if side and np.isfinite(price[day + 1, [i, j]]).all():
                    # Held from the next open; twenty pairs, each a twentieth, split by leg.
                    earned = side * (move[day + 1, i] - move[day + 1, j]) / 40
                    gross[day + 1] += earned
                    net[day + 1] += earned
    rows = {"trades": trades}
    for label, window in (
        ("found", (days < SPLIT) & (np.arange(len(days)) >= 252)),
        ("check", days >= CHECK),
    ):
        rows[label] = {
            "gross": money(gross[window]),
            "net": money(net[window]),
            "gross_p": round(flip_p(gross[window]), 4),
            "net_p": round(flip_p(net[window]), 4),
        }
    print(json.dumps(rows, indent=1))
    save("pairs", rows)


def overnight(folder: Path) -> None:
    data = np.load(folder / "ml_data.npz")
    names, days = [str(s) for s in data["symbols"]], data["days"]
    rows = []
    for symbol in ("SPY", "QQQ", "IWM"):
        col = names.index(symbol)
        shut, opened = data["close"][:, col].astype(float), data["open"][:, col].astype(float)
        night = opened[1:] / shut[:-1] - 1
        day = shut[1:] / opened[1:] - 1
        held = shut[1:] / shut[:-1] - 1
        for label, window in (
            ("all", days[1:] > days[0]),
            ("found", days[1:] < SPLIT),
            ("check", days[1:] >= CHECK),
        ):
            row = {"symbol": symbol, "window": label, "held": money(held[window])}
            for cost in (0, 1, 2):
                row[f"overnight_{cost}bp"] = money(night[window] - cost / 1e4)
            row["intraday_0bp"] = money(day[window])
            row["night_minus_day_t"] = round(block_t((night - day)[window])[1], 2)
            rows.append(row)
            print(json.dumps(row))
    save("overnight", rows)


if __name__ == "__main__":
    {
        "export": export,
        "fit": fit,
        "report": report,
        "leadlag": leadlag,
        "pairs": pairs,
        "overnight": overnight,
    }[sys.argv[1]](Path(sys.argv[2]))
