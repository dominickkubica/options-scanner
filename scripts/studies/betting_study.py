"""Betting and prediction markets, held to the same rule as everything else (2026-12-23).

## Registered before running

Every test names its side in advance, is chosen on the first period and confirmed on the
second, and is charged a cost. A gate passes when the first period's return is above zero,
the second period's net return is above zero, and its one sided p clears
Benjamini-Hochberg q < 0.10 across the whole family on the second period. Return is per
dollar staked, equal stakes. The error clusters bets that settle together, by event and by
week, and the wider of the two is used.

  Polymarket  resolved two-outcome markets above $20,000 volume, first period ending before
     2025-10-01. The price is the last one seen 1, 7 or 30 days before the SCHEDULED end.
     The real closing time decides nothing except how long money was tied up: using it to
     pick the entry would be reading the answer. Family: buy the first-listed side, or
     the other one, in each of ten price bands, at each lead (60 tests). A bet pays the
     price plus 1 cent, plus that market's own taker fee, rate * price * (1 - price).
     2 cents and a 5% fee rate everywhere are shown as a stress.
     Then, not gated: buy No under 20% by kind of market; bought at 95 to 99 cents,
     annualised.
  Soccer      13 leagues from football-data. Fair odds are Pinnacle's with the margin
     removed in proportion. Seasons to 2018/19 choose, later ones confirm. Family: back
     anything whose best price beats fair by 0, 2, 5 or 10%; the same against closing
     fair at closing best; every favourite, draw, longshot at best and at average price.
  NFL         1999 to 2014 choose, 2015 on confirm, at the recorded odds or -110 where
     none was recorded. Family: home dog, home dog in division, road dog, side with three
     more days of rest, side off a bye, under in 15 mph wind, under outdoors at or below
     25F, under in division games, under at 48+, every dog and every favourite on the
     moneyline, dogs of +300 or longer.

## Added after the first run, and why

Two Polymarket tests passed, and underdogs beat their price on BOTH sides of every market,
which no real mispricing does. The main sample is the 200 most traded markets a fortnight,
over $1,000,000 each by 2026, and upsets draw volume, so it was picked partly by its
answers. `random/` holds every market over $5,000 on 30 random days of the second period,
thinned to 7,000 at random. A pass counts only if the same test is also positive there
with its 95% interval clear of zero. This can take a pass away and never give one.

Run:  python scripts/studies/betting_study.py <folder holding the downloaded data>
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from optscan.analytics.premium_stats import benjamini_hochberg

DAY = 86_400
POLY_SPLIT = pd.Timestamp("2025-10-01", tz="UTC")
SOCCER_SPLIT = 19
NFL_SPLIT = 2015
BANDS = (0.01, 0.05, 0.10, 0.20, 0.35, 0.50, 0.65, 0.80, 0.90, 0.95, 0.99)
LEADS = (1, 7, 30)
MIN_BETS = 100
STANDARD_PAYOUT = 100 / 110


def _error(profit: pd.Series, groups: pd.Series) -> float:
    """Standard error of the mean when bets sharing a group move together."""
    summed = (profit - profit.mean()).groupby(groups.to_numpy()).sum()
    many = len(summed)
    if many < 5:
        return float("nan")
    return float(math.sqrt((summed**2).sum() * many / (many - 1)) / len(profit))


def measure(profit: pd.Series, *clusters: pd.Series) -> dict:
    if len(profit) < MIN_BETS:
        return {"bets": len(profit), "roi": None, "p": None}
    error = max(_error(profit, group) for group in clusters)
    z = profit.mean() / error if error > 0 else float("nan")
    return {
        "bets": len(profit),
        "units": int(min(group.nunique() for group in clusters)),
        "roi": round(float(profit.mean()), 4),
        "low": round(float(profit.mean() - 1.96 * error), 4),
        "high": round(float(profit.mean() + 1.96 * error), 4),
        "win": round(float((profit > 0).mean()), 3),
        "p": round(0.5 * math.erfc(z / math.sqrt(2)), 5),
    }


def judge(rows: list[dict]) -> list[dict]:
    for row, q in zip(rows, benjamini_hochberg([r["late"]["p"] for r in rows]), strict=True):
        row["q"] = None if q is None else round(q, 4)
        first, late = row["early"]["roi"], row["late"]["roi"]
        row["passes"] = bool(
            q is not None and q < 0.10 and late > 0 and first is not None and first > 0
        )
    return sorted(rows, key=lambda r: -(r["late"]["roi"] or -9))


# Polymarket ---------------------------------------------------------------------------


def kind(row) -> str:
    text = f" {row.q} {row.event or ''} ".lower()
    if "sport" in row.cat or row.first_side not in ("Yes", "Up") or " vs" in text:
        return "sports"
    groups = {
        "crypto": ("bitcoin", "ethereum", "solana", "btc", "eth ", "xrp", "crypto", "token"),
        "sports": ("nba", "nfl", " win the 20", "champion", "premier league", "f1 ", "world cup"),
        "politics": ("election", "president", "trump", "senate", "minister", "nominee", "fed "),
    }
    for name, words in groups.items():
        if any(word in text for word in words):
            return name
    return "other"


def polymarket(folder: Path) -> tuple[list[dict], dict]:
    markets = pd.read_parquet(folder / "poly_markets.parquet").rename(
        columns={"first": "first_side"}
    )
    markets["end"] = pd.to_datetime(markets.end, utc=True, format="ISO8601")
    markets["closed"] = pd.to_datetime(markets.closed, utc=True, format="ISO8601", errors="coerce")
    # Fees on with no schedule published: charged at the highest rate seen.
    markets["rate"] = [(json.loads(f) or {"rate": 0.05})["rate"] if f else 0.0 for f in markets.fee]
    markets["event"] = markets.event.fillna(markets.id)
    markets["kind"] = [kind(row) for row in markets.itertuples()]
    markets["week"] = markets.end.dt.strftime("%G-%V")
    markets = markets.drop_duplicates("token")
    prices = pd.read_parquet(folder / "poly_prices.parquet").sort_values("t")
    prices["t"] = prices.t.astype("int64")
    seen = []
    for lead in LEADS:
        asked = markets.copy()
        asked["t"] = asked.end.map(lambda e: int(e.timestamp())).astype("int64") - lead * DAY
        asked = asked[asked.closed.notna()]
        # Already settled by then: nothing left to buy, and it was knowable at the time.
        asked = asked[asked.closed.map(lambda c: int(c.timestamp())) > asked.t]
        found = pd.merge_asof(
            asked.sort_values("t"),
            prices.rename(columns={"t": "at"}).assign(t=lambda d: d["at"]),
            on="t",
            by="token",
            tolerance=DAY,
        ).dropna(subset=["price"])
        found["lead"] = lead
        found["days"] = (found.closed.map(lambda c: c.timestamp()) - found["at"]) / DAY
        seen.append(found)
    book = pd.concat(seen, ignore_index=True)

    sides = []
    for side in ("first", "other"):
        part = book.copy()
        part["side"] = side
        part["cost"] = part.price if side == "first" else 1 - part.price
        part["hit"] = part.won if side == "first" else ~part.won
        sides.append(part)
    bets = pd.concat(sides, ignore_index=True)
    bets = bets[bets.cost.between(BANDS[0], BANDS[-1])].copy()
    bets["band"] = pd.cut(bets.cost, BANDS, labels=False, include_lowest=True)
    shape = bets.cost * (1 - bets.cost)
    for name, spread, rate in (
        ("free", 0.0, 0.0),
        ("net", 0.01, bets.rate),
        ("stress", 0.02, np.maximum(bets.rate, 0.05)),
    ):
        paid = bets.cost + spread + rate * shape
        bets[name] = bets.hit / paid - 1
    late = bets.end >= POLY_SPLIT

    def cell(part: pd.DataFrame, label: str) -> dict:
        after = part[late.loc[part.index]]
        before = part[~late.loc[part.index]]
        days = float(after.days.clip(lower=0.5).mean()) if len(after) else float("nan")
        return {
            "label": label,
            "early": measure(before.net, before.event, before.week),
            "late": measure(after.net, after.event, after.week),
            "paid": round(float(part.cost.mean()), 3),
            "won": round(float(part.hit.mean()), 3),
            "free_roi": round(float(part.free.mean()), 4),
            "late_stress_roi": round(float(after.stress.mean()), 4) if len(after) else None,
            "days_held": round(days, 1),
        }

    rows = []
    for (lead, side, band), part in bets.groupby(["lead", "side", "band"]):
        low, high = BANDS[int(band)], BANDS[int(band) + 1]
        rows.append(cell(part, f"buy {side} side at {low:.0%}-{high:.0%}, {lead}d before end"))
    yes_no = bets[bets.first_side == "Yes"]
    extra = [
        cell(part, f"buy No, Yes at or under 20%, {name}, {lead}d")
        for (name, lead), part in yes_no[(yes_no.side == "other") & (yes_no.cost >= 0.80)].groupby(
            ["kind", "lead"]
        )
    ]
    extra += [
        cell(part, f"buy either side at 95-99c, {lead}d")
        for lead, part in bets[bets.cost >= 0.95].groupby("lead")
    ]
    extra += [
        cell(part, f"buy {'Yes' if side == 'first' else 'No'} on everything, {lead}d")
        for (side, lead), part in yes_no.groupby(["side", "lead"])
    ]
    facts = {
        "markets_priced": int(book.token.nunique()),
        "events": int(book.event.nunique()),
        "yes_resolved_share": round(float(markets[markets.first_side == "Yes"].won.mean()), 3),
        "ungated": extra,
    }
    return judge(rows), facts


# Soccer -------------------------------------------------------------------------------


def soccer(folder: Path) -> tuple[list[dict], dict]:
    frames = []
    for path in sorted((folder / "soccer").glob("*.csv")):
        year, league = path.stem.split("_")
        try:
            rows = pd.read_csv(path, encoding="latin-1", on_bad_lines="skip", low_memory=False)
        except (pd.errors.ParserError, pd.errors.EmptyDataError):
            continue
        rows.columns = [str(c).strip().replace("BbMx", "Max").replace("BbAv", "Avg") for c in rows]
        need = ["Date", "FTR", "PSH", "PSD", "PSA", "MaxH", "MaxD", "MaxA", "AvgH", "AvgD", "AvgA"]
        if not set(need) <= set(rows.columns):
            continue
        late = ["PSCH", "PSCD", "PSCA", "MaxCH", "MaxCD", "MaxCA"]
        frames.append(rows.reindex(columns=need + late).assign(season=int(year), league=league))
    games = pd.concat(frames, ignore_index=True)
    games = games[games.FTR.isin(["H", "D", "A"])]
    games["day"] = pd.to_datetime(games.Date, dayfirst=True, format="mixed", errors="coerce")
    games = games.dropna(subset=["day", "PSH", "PSD", "PSA", "MaxH", "AvgH"]).reset_index(drop=True)
    games["game"] = games.index
    parts = []
    for side in "HDA":
        for price, fair, best in (("open", "PS", "Max"), ("close", "PSC", "MaxC")):
            line = games[[f"{fair}{s}" for s in "HDA"]].apply(pd.to_numeric, errors="coerce")
            chance = (1 / line[f"{fair}{side}"]) / (1 / line).sum(axis=1, min_count=3)
            parts.append(
                pd.DataFrame(
                    {
                        "game": games.game,
                        "day": games.day,
                        "week": games.day.dt.strftime("%G-%V"),
                        "season": games.season,
                        "league": games.league,
                        "side": side,
                        "when": price,
                        "chance": chance,
                        "best": pd.to_numeric(games[f"{best}{side}"], errors="coerce"),
                        "average": pd.to_numeric(games[f"Avg{side}"], errors="coerce"),
                        "hit": side == games.FTR,
                    }
                )
            )
    bets = pd.concat(parts, ignore_index=True).dropna(subset=["chance", "best"])
    bets = bets[(bets.best > 1) & (bets.best < 200)]
    bets["value"] = bets.best * bets.chance - 1
    # A best price far above everybody else's is a typing error in the source.
    bets = bets[bets.value < 0.5]
    bets["at_best"] = bets.hit * bets.best - 1
    bets["at_average"] = bets.hit * bets.average - 1
    top = bets.groupby(["game", "when"]).chance.transform("max")
    opening, closing = bets.when == "open", bets.when == "close"
    rows = []

    def add(label: str, part: pd.DataFrame, column: str) -> None:
        early = part[part.season < SOCCER_SPLIT]
        late = part[part.season >= SOCCER_SPLIT]
        rows.append(
            {
                "label": label,
                "early": measure(early[column], early.game, early.week),
                "late": measure(late[column], late.game, late.week),
                "odds": round(float(part.best.mean()), 2),
            }
        )

    for edge in (0.0, 0.02, 0.05, 0.10):
        add(
            f"best price beats fair by {edge:.0%}, early odds",
            bets[opening & (bets.value > edge)],
            "at_best",
        )
        add(
            f"best price beats fair by {edge:.0%}, closing",
            bets[closing & (bets.value > edge)],
            "at_best",
        )
    for label, chosen in (
        ("every favourite", opening & (bets.chance == top)),
        ("strong favourite, 70%+", opening & (bets.chance >= 0.7)),
        ("every draw", opening & (bets.side == "D")),
        ("longshot, under 15%", opening & (bets.chance < 0.15)),
    ):
        add(f"{label} at best price", bets[chosen], "at_best")
        add(f"{label} at average price", bets[chosen], "at_average")
    strong = bets[opening & (bets.value > 0.05)]
    facts = {
        "games": len(games),
        "closing_games": int(bets[closing].game.nunique()),
        "value5_by_season": {
            int(k): [len(v), round(float(v.at_best.mean()), 3)] for k, v in strong.groupby("season")
        },
        "value5_by_league": {
            k: [len(v), round(float(v.at_best.mean()), 3)] for k, v in strong.groupby("league")
        },
        # The same bets at the ordinary price: how much of the return is one outlier book.
        "value5_at_average_price": round(float(strong.at_average.mean()), 4),
    }
    return judge(rows), facts


# NFL ----------------------------------------------------------------------------------


def payout(american: pd.Series) -> pd.Series:
    """Profit on one dollar from American odds, -110 where none was recorded."""
    odds = pd.to_numeric(american, errors="coerce")
    gain = np.where(odds > 0, odds / 100, 100 / odds.abs())
    return pd.Series(gain, index=american.index).fillna(STANDARD_PAYOUT)


def nfl(folder: Path) -> tuple[list[dict], dict]:
    games = pd.read_csv(folder / "nfl.csv").dropna(subset=["result", "spread_line", "total_line"])
    games = games.reset_index(drop=True)
    games["week_id"] = games.season.astype(str) + "-" + games.week.astype(str)
    line = games.result - games.spread_line
    home = pd.Series(np.where(line == 0, 0, np.where(line > 0, payout(games.home_spread_odds), -1)))
    away = pd.Series(np.where(line == 0, 0, np.where(line < 0, payout(games.away_spread_odds), -1)))
    points = games.total - games.total_line
    under = pd.Series(np.where(points == 0, 0, np.where(points < 0, payout(games.under_odds), -1)))
    has_money = games.home_moneyline.notna() & games.away_moneyline.notna()
    home_money = pd.Series(
        np.where(games.result > 0, payout(games.home_moneyline), np.where(games.result == 0, 0, -1))
    )
    away_money = pd.Series(
        np.where(games.result < 0, payout(games.away_moneyline), np.where(games.result == 0, 0, -1))
    )
    rest = games.home_rest - games.away_rest
    outdoors = games.roof.isin(["outdoors", "open"])
    home_dog, road_dog = games.spread_line < 0, games.spread_line > 0
    division = games.div_game == 1

    def either(home_when, away_when, home_value, away_value) -> pd.Series:
        return pd.concat([home_value[home_when], away_value[away_when]])

    tests = {
        "home underdog, spread": home[home_dog],
        "home underdog in division, spread": home[home_dog & division],
        "road underdog, spread": away[road_dog],
        "three more days of rest, spread": either(rest >= 3, rest <= -3, home, away),
        "off a bye against a team that is not, spread": either(
            (games.home_rest >= 13) & (games.away_rest < 13),
            (games.away_rest >= 13) & (games.home_rest < 13),
            home,
            away,
        ),
        "under in 15 mph wind": under[outdoors & (games.wind >= 15)],
        "under outdoors at 25F or colder": under[outdoors & (games.temp <= 25)],
        "under in division games": under[division],
        "under when the total is 48 or more": under[games.total_line >= 48],
        "every underdog, moneyline": either(
            home_dog & has_money, road_dog & has_money, home_money, away_money
        ),
        "every favourite, moneyline": either(
            road_dog & has_money, home_dog & has_money, home_money, away_money
        ),
        "underdog at +300 or longer, moneyline": either(
            games.home_moneyline >= 300, games.away_moneyline >= 300, home_money, away_money
        ),
    }
    rows = []
    for label, profit in tests.items():
        season, week = games.season.loc[profit.index], games.week_id.loc[profit.index]
        early, late = season < NFL_SPLIT, season >= NFL_SPLIT
        rows.append(
            {
                "label": label,
                "early": measure(profit[early], week[early]),
                "late": measure(profit[late], week[late]),
            }
        )
    return judge(rows), {"games": len(games), "last_season": int(games.season.max())}


def main(folder: str) -> None:
    out = {}
    for name, study in (("polymarket", polymarket), ("soccer", soccer), ("nfl", nfl)):
        rows, facts = study(Path(folder))
        if name == "polymarket":
            unranked, facts["unranked_sample"] = polymarket(Path(folder) / "random")
            again = {row["label"]: row["late"] for row in unranked}
            for row in rows:
                row["unranked"] = again.get(row["label"])
                low = (row["unranked"] or {}).get("low")
                row["passes"] = row["passes"] and low is not None and low > 0
        out[name] = {"tests": rows, "facts": facts}
        passed = sum(r["passes"] for r in rows)
        print(f"\n{name}: {len(rows)} tests, {passed} pass")
        for row in rows:
            early, late = row["early"], row["late"]
            extras = {k: v for k, v in row.items() if k not in ("label", "early", "late")}
            print(
                f"  {row['label'][:52]:52} early {early['roi']} n{early['bets']} | late "
                f"{late['roi']} [{late.get('low')},{late.get('high')}] n{late['bets']} "
                f"u{late.get('units')} {extras}"
            )
        for key, value in facts.items():
            if key != "ungated":
                print("  ", key, str(value)[:300])
                continue
            for row in value:
                print(
                    "   *",
                    row["label"],
                    row["early"]["roi"],
                    row["late"],
                    row["days_held"],
                    row["late_stress_roi"],
                )
    target = Path(__file__).parent / "results" / "betting_study.json"
    target.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1])
