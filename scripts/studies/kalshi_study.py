"""Kalshi settled markets against public forecasts, registered before any test ran (2026-12-23).

Polymarket prices could not be beaten by taking them (betting_study.py). Kalshi was never
tested there. This asks whether its quoted prices were wrong by more than the fee, using
only what was public before each trade.

## Registered before running

Data. Kalshi's keyless market, event and candlestick endpoints, live and historical. Events
are drawn at random with a fixed seed and are never ranked or filtered by volume: ranking by
volume is what faked an edge on Polymarket. Multi-leg combos are left out. The archive
serves one market a call at about five calls a second, so samples are thinned at random:
two cities a day (four from July, all while live), one bitcoin hour a day on the six strikes
nearest the price 31 minutes out, one event and three markets per sampled series.

Prices. Buy YES at the quoted ask, or NO at one minus the quoted bid, taken from the close of
the last candle that ended at or before the entry time. A side is only bought between $0.01
and $0.99. A position is never dropped for having no bid later: all are held to settlement.

Fees. Taker 0.07 * p * (1 - p) per contract times the series multiplier. Maker nothing,
except on series whose fee type carries maker fees, where it is a quarter of the taker fee.
Today's schedule is charged on every date, because it is the one a trade now would pay.

Periods. Earlier is before 2026-07-01, later is from then to 2026-12-20. Thresholds are
chosen on the earlier period only. Every forecast error is calibrated on days already
settled at the time of the trade. One observation is one event day: everything settling on
one date is added together, whatever the city, coin or contest.

Threshold. Where a model gives a probability, buy a side when it exceeds price plus fee by
m. m is one of 0.03, 0.08, 0.15, picked on the earlier period by net return per dollar.

  W1  daily high temperature, 22:00 local standard time the evening before, against the
      National Blend of Models station forecast (IEM archive, by run time) from a run at
      least 90 minutes old. Error distribution per city from past settled days, at least 60.
  W2  the same at 08:00 on the day.
  W3  17:00 and 19:00 on the day, against the highest airport report at least 10 minutes
      old. The distribution is of settled high minus highest report so far, same rule.
  C1  hourly bitcoin and ether strikes, 30 and 10 minutes before the close. Lognormal, from
      the last completed Coinbase minute, volatility from the previous 300 minutes.
  C2  fifteen minute bitcoin up or down, 10 and 5 minutes before the close, same model.
  C3  hourly S&P 500 strikes, 30 and 10 minutes before the close, same model on SPY minutes
      scaled to the index.
  L   by category, 24 hours before the scheduled expiration: buy every side offered at $0.10
      or less, and separately every side offered at $0.90 or more.
      Also over all categories together. Amended before any L or M result was seen: the first
      1,430 series gave only 375 events open 24 hours before, so 300 series a category are
      drawn instead of 130, and events not open then are counted but not priced.
  M   by category, same time: rest a buy at the bid on each side priced $0.02 to $0.98, filled
      only when a later trade prints strictly through it. Also weather and hourly bitcoin.
  E   CPI against the Cleveland Fed nowcast published the day before the release. Jobless
      claims have no public point-in-time nowcast archive, so they are not tested.

Gate. Net return above zero in both periods, and Benjamini-Hochberg q < 0.10 on the later
period p value, one sided from sign flips over event days, across every test run. A pass is
then attacked: entry one candle later, both sides at once, one city or coin at a time, and
volume traded at the price as a limit on size.

## Added after the first full run, and why (2026-12-23)

None of the registered tests passed. Three looks were taken afterwards, all exploratory:

  - Taking a favourite is only meaningful where a two-sided market exists. The registered
    L favourite figures include empty books, where both YES and NO are offered above $0.90,
    so the same rows are also shown with a spread of $0.05 or less.
  - A logistic fit on the earlier period gave the weather forecasts no weight beside the
    market price, and weight above one to the price itself: favourites are a little cheap.
  - The one place that held faintly in both periods was hourly bitcoin ten minutes out.
    So it gets a clean test on hours never downloaded before: two more random hours a day,
    rule frozen as buy any side at $0.85 to $0.99 on the six nearest strikes. It passes if
    the net return is above zero in both periods and the pooled p value is below 0.05, on
    time and again one minute late.

Run:  python scripts/studies/kalshi_study.py fetch <weather|crypto|quarter|index|category|cpi|confirm> <dir>
      python scripts/studies/kalshi_study.py test <dir>
"""

from __future__ import annotations

import gzip
import json
import random
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from optscan.analytics.premium_stats import benjamini_hochberg

OUT = Path(__file__).parent / "results" / "kalshi_study.json"
API = "https://api.elections.kalshi.com/trade-api/v2"
SEED = 20261223
LAST_DAY = date(2026, 12, 20)
SPLIT = "2026-07-01"
# series -> (airport, hours from UTC in local standard time)
CITIES = {
    "KXHIGHNY": ("NYC", -5), "KXHIGHCHI": ("MDW", -6), "KXHIGHMIA": ("MIA", -5),
    "KXHIGHAUS": ("AUS", -6), "KXHIGHLAX": ("LAX", -8), "KXHIGHDEN": ("DEN", -7),
    "KXHIGHPHIL": ("PHL", -5), "KXHIGHTSFO": ("SFO", -8), "KXHIGHTSEA": ("SEA", -8),
    "KXHIGHTLV": ("LAS", -8), "KXHIGHTDC": ("DCA", -5), "KXHIGHTATL": ("ATL", -5),
    "KXHIGHTMIN": ("MSP", -6), "KXHIGHTPHX": ("PHX", -7), "KXHIGHTDAL": ("DFW", -6),
    "KXHIGHTHOU": ("HOU", -6), "KXHIGHTBOS": ("BOS", -5), "KXHIGHTNOLA": ("MSY", -6),
    "KXHIGHTSATX": ("SAT", -6), "KXHIGHTOKC": ("OKC", -6),
}  # fmt: skip
CATEGORIES = (
    "Sports", "Politics", "Elections", "Entertainment", "Financials", "Economics",
    "Climate and Weather", "Mentions", "Science and Technology", "Crypto", "Companies",
)  # fmt: skip
KEEP = (
    "ticker", "event_ticker", "floor_strike", "cap_strike", "strike_type", "result", "status",
    "open_time", "close_time", "expected_expiration_time", "expiration_value", "volume_fp",
)  # fmt: skip


class Client:
    """One shared request pace for every thread, slower for a while after each refusal."""

    def __init__(self, per_second: float = 4.0) -> None:
        self.gap = 1.0 / per_second
        self.next = 0.0
        self.lock = threading.Lock()
        self.refused = 0

    def get(self, path: str) -> dict | None:
        for attempt in range(7):
            with self.lock:
                wait = max(0.0, self.next - time.monotonic())
                self.next = max(self.next, time.monotonic()) + self.gap
            time.sleep(wait)
            request = urllib.request.Request(API + path, headers={"User-Agent": "research-script"})
            try:
                with urllib.request.urlopen(request, timeout=60) as reply:
                    return json.load(reply)
            except urllib.error.HTTPError as error:
                if error.code in {400, 403, 404, 451}:
                    return None
                with self.lock:
                    self.refused += 1
                    self.next = max(self.next, time.monotonic() + 3.0 * (attempt + 1))
            except (OSError, ValueError):
                time.sleep(2.0 * (attempt + 1))
        return None


def epoch(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())


def slim(market: dict, live: bool) -> dict:
    kept = {k: market.get(k) for k in KEEP} | {"live": live}
    for key in ("open_time", "close_time", "expected_expiration_time"):
        kept[key] = epoch(kept[key]) if kept[key] else None
    return kept


def markets(api: Client, query: str, since: int = 0) -> list[dict]:
    """Settled markets from the archive and the live tier, newest first."""
    found: dict[str, dict] = {}
    for path in ("/historical/markets?", "/markets?status=settled&"):
        cursor = ""
        while True:
            page = api.get(f"{path}{query}&limit=1000&cursor={cursor}")
            batch = [slim(m, path[1] == "m") for m in (page or {}).get("markets", [])]
            found |= {m["ticker"]: m for m in batch}
            cursor = (page or {}).get("cursor")
            if not cursor or not batch or batch[-1]["close_time"] < since:
                break
    return [m for m in found.values() if m["close_time"] >= since]


def amount(price: dict, key: str) -> float | None:
    """A dollar figure under either tier's name for it."""
    value = price.get(f"{key}_dollars") or price.get(key)
    return float(value) if value is not None else None


def tidy(rows: list[dict]) -> list[list]:
    """[end, bid, ask, trade low, trade high, volume] per candle, in dollars."""
    return [
        [
            c["end_period_ts"],
            amount(c["yes_bid"], "close"),
            amount(c["yes_ask"], "close"),
            amount(c["price"], "low"),
            amount(c["price"], "high"),
            float(c.get("volume_fp") or c.get("volume") or 0),
        ]
        for c in rows
    ]


def candles(api: Client, group: list[dict], window: tuple[int, int], minutes: int) -> dict:
    """market -> candles. The archive serves one market a call, the live tier a hundred."""
    span = f"start_ts={window[0]}&end_ts={window[1]}&period_interval={minutes}"
    out: dict[str, list] = {}
    recent = [m["ticker"] for m in group if m["live"]]
    for i in range(0, len(recent), 50):
        page = api.get(
            f"/markets/candlesticks?market_tickers={','.join(recent[i : i + 50])}&{span}"
        )
        for m in (page or {}).get("markets", []):
            out[m["market_ticker"]] = tidy(m["candlesticks"])
    for m in group:
        if not m["live"]:
            page = api.get(f"/historical/markets/{m['ticker']}/candlesticks?{span}")
            out[m["ticker"]] = tidy((page or {}).get("candlesticks", []))
    return out


def save(path: Path, jobs: list, work) -> None:
    """Run every job at the shared pace and write one line each, resuming a partial file."""
    done = set()
    if path.exists():
        with gzip.open(path, "rt") as old:
            done = {json.loads(line)["event"] for line in old}
    todo = [j for j in jobs if j[1] not in done]
    print(path.name, len(jobs), "jobs,", len(todo), "to do", flush=True)
    began = time.time()
    with gzip.open(path, "at") as out, ThreadPoolExecutor(3) as pool:
        for n, row in enumerate(pool.map(work, todo), 1):
            if row:
                out.write(json.dumps(row) + "\n")
            if n % 250 == 0:
                print(path.name, n, round(time.time() - began), "s", flush=True)


def one_event(api: Client, event: str) -> list[dict]:
    return markets(api, f"event_ticker={event}")


def by_event(rows: list[dict]) -> dict[str, list[dict]]:
    events: dict[str, list[dict]] = {}
    for m in rows:
        events.setdefault(m["event_ticker"], []).append(m)
    return events


def fetch_weather(api: Client, where: Path) -> None:
    """Two random cities a day in the earlier period, four in the later, all while live."""
    pick = random.Random(SEED)
    days: dict[date, list] = {}
    for series, (_, offset) in CITIES.items():
        events = by_event(markets(api, f"series_ticker={series}", epoch("2025-01-01T00:00:00Z")))
        for event, group in sorted(events.items()):
            day = datetime.strptime(event.rsplit("-", 1)[1], "%y%b%d").replace(tzinfo=UTC)
            midnight = int(day.timestamp()) - offset * 3600
            days.setdefault(day.date(), []).append((series, event, group, midnight))
        print(series, len(events), flush=True)
    jobs = []
    for day, cities in sorted(days.items()):
        if day <= LAST_DAY:
            count = 2 if day.isoformat() < SPLIT else 4
            live = all(m["live"] for c in cities for m in c[2])
            jobs += cities if live else pick.sample(cities, min(count, len(cities)))

    def work(job: tuple) -> dict:
        series, event, group, midnight = job
        quotes = candles(api, group, (midnight - 6 * 3600, midnight + 26 * 3600), 60)
        return {
            "series": series,
            "event": event,
            "midnight": midnight,
            "markets": group,
            "quotes": quotes,
        }

    save(where / "weather.jsonl.gz", jobs, work)


def nearest(rows: list[dict], level: float, count: int = 6) -> list[dict]:
    """The strikes closest to a price already known before the window opens."""
    return sorted(rows, key=lambda m: abs((m["floor_strike"] or 0) - level))[:count]


def hourly(api: Client, path: Path, jobs: list, level) -> None:
    """Minute quotes for the last 31 minutes of an hourly event, on the six nearest strikes."""

    def work(job: tuple) -> dict | None:
        series, event = job
        rows = [m for m in one_event(api, event) if m["floor_strike"]]
        close = rows[0]["close_time"] if rows else 0
        spot = level(series, close - 1860) if rows else None
        if spot is None:
            return None
        rows = nearest(rows, spot)
        quotes = candles(api, rows, (close - 1860, close), 1)
        return {"series": series, "event": event, "markets": rows, "quotes": quotes}

    save(path, jobs, work)


def minute_closes(path: Path):
    """The close of the last minute bar that had finished by a time, or None if stale."""
    table = pd.read_parquet(path)
    starts, closes = table["t"].to_numpy(), table["close"].to_numpy()

    def at(moment: int) -> float | None:
        i = int(np.searchsorted(starts, moment - 60, side="right")) - 1
        return float(closes[i]) if i >= 0 and moment - starts[i] <= 360 else None

    return at


def fetch_crypto(api: Client, where: Path) -> None:
    """One random hour of bitcoin a day and one of ether every third day."""
    pick = random.Random(SEED)
    jobs = []
    for n in range((LAST_DAY - date(2025, 7, 1)).days + 1):
        day = date(2025, 7, 1) + timedelta(days=n)
        for series in ("KXBTCD", "KXETHD")[: 2 if n % 3 == 0 else 1]:
            jobs.append((series, f"{series}-{day:%y%b%d}{pick.randrange(24):02d}".upper()))
    spot = {
        "KXBTCD": minute_closes(where / "BTC.parquet"),
        "KXETHD": minute_closes(where / "ETH.parquet"),
    }
    hourly(api, where / "crypto.jsonl.gz", jobs, lambda series, t: spot[series](t))


def fetch_confirm(api: Client, where: Path) -> None:
    """Two more random bitcoin hours a day, none of them in the first sample."""
    used = {e["event"] for e in load(where / "crypto.jsonl.gz")}
    pick = random.Random(SEED + 1)
    jobs = []
    for n in range((LAST_DAY - date(2025, 7, 1)).days + 1):
        day = date(2025, 7, 1) + timedelta(days=n)
        names = [f"KXBTCD-{day:%y%b%d}{hour:02d}".upper() for hour in range(24)]
        jobs += [("KXBTCD", e) for e in pick.sample([e for e in names if e not in used], 2)]
    pick.shuffle(jobs)
    spot = minute_closes(where / "BTC.parquet")
    hourly(api, where / "confirm.jsonl.gz", jobs, lambda _, t: spot(t))


def fetch_quarter(api: Client, where: Path) -> None:
    """Three random fifteen minute bitcoin markets a day."""
    pick = random.Random(SEED)
    days: dict[str, list[dict]] = {}
    for m in markets(api, "series_ticker=KXBTC15M"):
        day = datetime.fromtimestamp(m["close_time"], UTC).date()
        if day <= LAST_DAY:
            days.setdefault(day.isoformat(), []).append(m)
    jobs = [
        ("KXBTC15M", m["event_ticker"], m)
        for _, group in sorted(days.items())
        for m in pick.sample(sorted(group, key=lambda m: m["ticker"]), min(3, len(group)))
    ]

    def work(job: tuple) -> dict:
        series, event, m = job
        quotes = candles(api, [m], (m["close_time"] - 900, m["close_time"]), 1)
        return {"series": series, "event": event, "markets": [m], "quotes": quotes}

    save(where / "quarter.jsonl.gz", jobs, work)


def fetch_index(api: Client, where: Path) -> None:
    """One random hour of the S&P 500 every other session."""
    pick = random.Random(SEED)
    spy = minute_closes(where / "SPY.parquet")
    jobs = []
    for n in range(0, (LAST_DAY - date(2025, 1, 2)).days + 1, 2):
        day = date(2025, 1, 2) + timedelta(days=n)
        if day.weekday() < 5:
            jobs.append(("KXINXU", f"KXINXU-{day:%y%b%d}H{pick.randrange(10, 17)}00".upper()))

    def level(_: str, moment: int) -> float | None:
        price = spy(moment)
        return price * 10.03 if price else None  # only picks which strikes to fetch

    hourly(api, where / "index.jsonl.gz", jobs, level)


def fetch_category(api: Client, where: Path) -> None:
    """Random series within each category, one random settled event, three random markets."""
    pick = random.Random(SEED)
    everything = json.loads((where / "series.json").read_text())
    jobs = []
    for category in CATEGORIES:
        names = sorted(
            s["ticker"]
            for s in everything
            if s["category"] == category and "MVE" not in s["ticker"]
        )
        pick.shuffle(names)
        jobs += [(category, name) for name in names[:300]]
    pick.shuffle(jobs)

    def work(job: tuple) -> dict:
        category, series = job
        blank = {"event": series, "category": category, "markets": [], "quotes": {}}
        page = api.get(f"/events?series_ticker={series}&status=settled&limit=200") or {}
        names = sorted(e["event_ticker"] for e in page.get("events", []))
        if not names:
            return blank
        chooser = random.Random(f"{SEED}{series}")
        event = chooser.choice(names)
        rows = [
            m for m in one_event(api, event) if m["result"] in {"yes", "no"} and m["close_time"]
        ]
        rows = chooser.sample(rows, min(3, len(rows)))
        if not rows:
            return blank
        due = min(m["expected_expiration_time"] or m["close_time"] for m in rows)
        end = max(m["close_time"] for m in rows)
        if not any(m["open_time"] <= due - 86400 < m["close_time"] for m in rows):
            return blank | {"name": event, "due": due, "markets": rows}
        start = min(due, end) - 60 * 3600
        quotes = candles(api, rows, (start, min(end, start + 14 * 86400)), 60)
        return blank | {"name": event, "due": due, "markets": rows, "quotes": quotes}

    save(where / "category.jsonl.gz", jobs, work)


def fetch_cpi(api: Client, where: Path) -> None:
    jobs = []
    for series in ("KXCPI", "KXCPIYOY"):
        since = epoch("2023-01-01T00:00:00Z")
        for event, group in sorted(
            by_event(markets(api, f"series_ticker={series}", since)).items()
        ):
            jobs.append((series, event, group))

    def work(job: tuple) -> dict:
        series, event, group = job
        close = min(m["close_time"] for m in group)
        quotes = candles(api, group, (close - 3 * 86400, close), 60)
        return {"series": series, "event": event, "markets": group, "quotes": quotes}

    save(where / "cpi.jsonl.gz", jobs, work)


FETCH = {
    "weather": fetch_weather, "crypto": fetch_crypto, "quarter": fetch_quarter,
    "index": fetch_index, "category": fetch_category, "cpi": fetch_cpi,
    "confirm": fetch_confirm,
}  # fmt: skip


# --------------------------------------------------------------------------- the tests

MARGINS = (0.03, 0.08, 0.15)
DRAWS = 4000


def load(path: Path) -> list[dict]:
    with gzip.open(path, "rt") as lines:
        return [json.loads(line) for line in lines]


def fee(price: float, rate: float = 0.07) -> float:
    return rate * price * (1 - price)


def quote(rows: list[list], moment: int) -> tuple[float, float] | None:
    """Bid and ask at the close of the last candle finished by then."""
    seen = [r for r in rows if r[0] <= moment and r[1] is not None and r[2] is not None]
    return (seen[-1][1], seen[-1][2]) if seen else None


def day_of(moment: int) -> str:
    return datetime.fromtimestamp(moment, UTC).date().isoformat()


def holds(market: dict, value: float) -> bool:
    """Whether a settled value makes this market YES, by its own strike."""
    low, high = market["floor_strike"], market["cap_strike"]
    if market["strike_type"] == "between":
        return low <= value <= high
    if market["strike_type"] == "less":
        return value < high
    return value >= low if market["strike_type"] == "greater_or_equal" else value > low


def sides(market: dict, rows: list[list], moment: int, late: int = 0) -> list[dict]:
    """Both ways to take this market at a moment, if it is open and offered."""
    if not market["open_time"] <= moment < market["close_time"]:
        return []
    seen = quote(rows, moment + late)
    if seen is None or market["result"] not in {"yes", "no"}:
        return []
    bid, ask = seen
    traded = sum(r[5] for r in rows if moment < r[0] <= moment + 3600)
    base = {"market": market["ticker"], "event": market["event_ticker"], "traded": traded,
            "group": market["ticker"].split("-")[0], "bid": bid, "ask": ask}  # fmt: skip
    return [
        base | {"side": side, "price": round(price, 4), "win": market["result"] == side}
        for side, price in (("yes", ask), ("no", 1 - bid))
        if 0.01 <= price <= 0.99
    ]


def smooth(errors: np.ndarray, width: float = 0.7) -> tuple[np.ndarray, np.ndarray]:
    """Whole-degree errors spread a little, so a miss never seen is not called impossible."""
    grid = np.arange(-25, 26)
    weight = np.exp(-0.5 * ((grid[:, None] - errors[None, :]) / width) ** 2).sum(axis=1)
    return grid, weight / weight.sum()


def weather_trades(where: Path, late: int = 0) -> pd.DataFrame:
    highs = pd.read_parquet(where / "cli.parquet").set_index(["station", "day"])["high"]
    highs = highs[~highs.index.duplicated()]
    nbs = pd.read_parquet(where / "nbs.parquet").drop_duplicates()
    nbs["run"] = pd.to_datetime(nbs["runtime"], utc=True).map(lambda t: int(t.timestamp()))
    nbs["for"] = pd.to_datetime(nbs["ftime"], utc=True)
    nbs = nbs[nbs["for"].dt.hour == 0]
    nbs["day"] = (nbs["for"] - pd.Timedelta(days=1)).dt.strftime("%Y-%m-%d")
    nbs["station"] = nbs["station"].str[1:]
    air = pd.read_parquet(where / "metar.parquet")
    air["tmpf"] = pd.to_numeric(air["tmpf"], errors="coerce")
    air = air.dropna(subset=["tmpf"]).drop_duplicates(["station", "valid"]).reset_index(drop=True)
    air["at"] = pd.to_datetime(air["valid"], utc=True).map(lambda t: int(t.timestamp()))
    offsets = dict(CITIES.values())
    guesses: dict[tuple, dict[str, float]] = {}
    for name, hour in (("W1", -2), ("W2", 8)):
        for (station, day), runs in nbs.groupby(["station", "day"]):
            midnight = epoch(f"{day}T00:00:00Z") - offsets[station] * 3600
            known = runs[runs["run"] <= midnight + hour * 3600 - 5400]
            if len(known):
                guesses.setdefault((name, station), {})[day] = known.sort_values("run")["txn"].iloc[
                    -1
                ]
    for station, reports in air.groupby("station"):
        local = reports["at"] + offsets[station] * 3600
        days = pd.to_datetime(local, unit="s").dt.strftime("%Y-%m-%d")
        second = local % 86400
        for name, hour in (("W3 17h", 17), ("W3 19h", 19)):
            seen = reports[second <= hour * 3600 - 600]
            top = seen.groupby(days[seen.index])["tmpf"].agg(["max", "size"])
            guesses[(name, station)] = np.floor(top.loc[top["size"] >= 12, "max"] + 0.5).to_dict()
    history = {}
    for key, table in guesses.items():
        both = [(d, highs.get((key[1], d), np.nan) - g) for d, g in sorted(table.items())]
        history[key] = [(d, e) for d, e in both if np.isfinite(e)]
    rows = []
    hours = {"W1": -2, "W2": 8, "W3 17h": 17, "W3 19h": 19}
    for event in load(where / "weather.jsonl.gz"):
        station, offset = CITIES[event["series"]]
        day = day_of(event["midnight"] + offset * 3600)
        before = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
        for name, hour in hours.items():
            guess = guesses.get((name, station), {}).get(day)
            past = np.array([e for d, e in history.get((name, station), []) if d < before])
            if guess is None or len(past) < 60:
                continue
            grid, weight = smooth(past)
            moment = event["midnight"] + hour * 3600
            for market in event["markets"]:
                chance = float(
                    sum(w for g, w in zip(grid, weight, strict=True) if holds(market, guess + g))
                )
                for side in sides(market, event["quotes"].get(market["ticker"], []), moment, late):
                    model = chance if side["side"] == "yes" else 1 - chance
                    rows.append(side | {"test": name, "day": day, "model": model})
    return pd.DataFrame(rows)


def lognormal_trades(where: Path, late: int = 0) -> pd.DataFrame:
    """C1, C2 and C3: a driftless lognormal from the last finished minute."""
    from scipy.stats import norm  # noqa: PLC0415

    plan = [("crypto", "KXBTCD", "BTC", "C1 bitcoin", (30, 10)), ("crypto", "KXETHD", "ETH", "C1 ether", (30, 10)),
            ("quarter", "KXBTC15M", "BTC", "C2 quarter", (10, 5)), ("index", "KXINXU", "SPY", "C3 index", (30, 10))]  # fmt: skip
    rows = []
    for file, series, coin, label, leads in plan:
        table = pd.read_parquet(where / f"{coin}.parquet")
        starts, closes = table["t"].to_numpy(), table["close"].to_numpy(float)
        events = sorted((e for e in load(where / f"{file}.jsonl.gz") if e["series"] == series),
                        key=lambda e: e["markets"][0]["close_time"])  # fmt: skip
        scale, scaled_on = (None, None) if coin == "SPY" else (1.0, None)
        for event in events:
            close = event["markets"][0]["close_time"]
            for lead in leads:
                moment = close - lead * 60
                i = int(np.searchsorted(starts, moment - 60, side="right"))
                window = closes[max(0, i - 301) : i]
                if len(window) < 200 or moment - starts[i - 1] > 180 or scale is None:
                    continue
                if coin == "SPY" and ex_dividend_between(scaled_on, day_of(close)):
                    continue
                spread = float(np.std(np.diff(np.log(window)))) * np.sqrt(lead)
                for market in event["markets"]:
                    if not market["floor_strike"]:
                        continue
                    chance = float(
                        norm.cdf(np.log(window[-1] * scale / market["floor_strike"]) / spread)
                    )
                    for side in sides(
                        market, event["quotes"].get(market["ticker"], []), moment, late
                    ):
                        model = chance if side["side"] == "yes" else 1 - chance
                        rows.append(
                            side
                            | {"test": f"{label} {lead}m", "day": day_of(close), "model": model}
                        )
            if coin == "SPY":
                i = int(np.searchsorted(starts, close - 60, side="right"))
                level = number(event["markets"][0]["expiration_value"])
                if level and i and close - starts[i - 1] <= 180:
                    scale, scaled_on = level / closes[i - 1], day_of(close)
    return pd.DataFrame(rows)


def number(text: str | None) -> float | None:
    try:
        return float(str(text).replace(",", "").replace("%", "").replace("$", ""))
    except ValueError:
        return None


def ex_dividend_between(first: str, last: str) -> bool:
    """SPY goes ex-dividend on the third Friday of each quarter's last month."""
    day = date.fromisoformat(first)
    while day.isoformat() < last:
        day += timedelta(days=1)
        if day.month % 3 == 0 and day.weekday() == 4 and 15 <= day.day <= 21:
            return True
    return False


def category_trades(where: Path, hours: int = 24) -> pd.DataFrame:
    """Every side on offer a fixed time before the scheduled expiration, by category."""
    rows = []
    for event in load(where / "category.jsonl.gz"):
        for market in event["markets"]:
            quotes = event["quotes"].get(market["ticker"], [])
            moment = event["due"] - hours * 3600
            for side in sides(market, quotes, moment):
                rows.append(side | {"category": event["category"], "day": day_of(event["due"])}
                            | resting(side, quotes, moment))  # fmt: skip
    return pd.DataFrame(rows)


def resting(side: dict, quotes: list[list], moment: int) -> dict:
    """A bid left on this side, filled only by a later trade strictly through it."""
    after = [r for r in quotes if r[0] > moment + 60]
    if side["side"] == "yes":
        price = side["bid"]
        filled = any(r[3] is not None and r[3] < price - 1e-9 for r in after)
    else:
        price = 1 - side["ask"]
        filled = any(r[4] is not None and r[4] > side["ask"] + 1e-9 for r in after)
    return {"rest": round(price, 4), "filled": filled}


def cpi_trades(where: Path) -> pd.DataFrame:
    rows = []
    for series, file in (("KXCPI", "nowcast_month"), ("KXCPIYOY", "nowcast_year")):
        charts = {
            c["chart"]["subcaption"]: c for c in json.loads((where / f"{file}.json").read_text())
        }
        past: list[tuple[str, float]] = []
        events = [e for e in load(where / "cpi.jsonl.gz") if e["series"] == series]
        for event in sorted(events, key=lambda e: min(m["close_time"] for m in e["markets"])):
            close = min(m["close_time"] for m in event["markets"])
            target = datetime.strptime(event["event"].split("-")[1][:5], "%y%b")
            chart = charts.get(f"{target.year}-{target.month}")
            actual = number(event["markets"][0]["expiration_value"])
            if chart is None:
                continue
            line = next(s for s in chart["dataset"] if s["seriesname"] == "CPI Inflation")
            guess = last_before(line["data"], day_of(close))
            if guess is None:
                continue
            errors = np.array([e for _, e in past])
            if len(errors) >= 8:
                spread = max(float(np.sqrt(np.mean(errors**2))), 0.03)
                steps = np.round(np.arange(-10, 11) * 0.1 + round(guess, 1), 1)
                weight = np.exp(-0.5 * ((steps - guess) / spread) ** 2)
                weight /= weight.sum()
                for market in event["markets"]:
                    if market["floor_strike"] is None:
                        continue
                    chance = float(
                        sum(w for v, w in zip(steps, weight, strict=True) if holds(market, v))
                    )
                    for side in sides(
                        market, event["quotes"].get(market["ticker"], []), close - 12 * 3600
                    ):
                        model = chance if side["side"] == "yes" else 1 - chance
                        rows.append(side | {"test": "E cpi", "day": day_of(close), "model": model})
            if actual is not None:
                past.append((day_of(close), actual - guess))
    return pd.DataFrame(rows)


def last_before(points: list[dict], release: str) -> float | None:
    """The newest nowcast labelled at least a day before the release."""
    found = None
    for point in points:
        parts = point.get("tooltext", "").split("{br}")
        if len(parts) < 3 or not point.get("value"):
            continue
        month, day = (int(x) for x in parts[1].split("/"))
        year = int(release[:4]) - (1 if month > int(release[5:7]) else 0)
        if f"{year}-{month:02d}-{day:02d}" < release:
            found = float(point["value"])
    return found


def summary(trades: pd.DataFrame, price: str = "price", rate: float | np.ndarray = 0.07) -> dict:
    """Net return per dollar staked, one contract a trade, judged on event days."""
    if trades.empty:
        return {"trades": 0, "days": 0, "net": None, "p": None}
    cost = trades[price] + rate * trades[price] * (1 - trades[price])
    profit = trades["win"].astype(float) - cost
    days = profit.groupby(trades["day"]).sum().to_numpy()
    signs = np.random.default_rng(SEED).choice([-1.0, 1.0], size=(DRAWS, len(days)))
    drawn = (signs * days).mean(axis=1)
    return {
        "trades": len(trades), "days": len(days), "net": round(float(profit.sum() / cost.sum()), 4),
        "win_rate": round(float(trades["win"].mean()), 4), "price": round(float(trades[price].mean()), 4),
        "p": round(float((1 + (drawn >= days.mean()).sum()) / (DRAWS + 1)), 4),
        "traded": round(float(trades["traded"].median()), 1),
    }  # fmt: skip


def split(trades: pd.DataFrame, **how) -> dict:
    if trades.empty:
        return {"earlier": summary(trades), "later": summary(trades)}
    early = trades["day"] < SPLIT
    return {"earlier": summary(trades[early], **how), "later": summary(trades[~early], **how)}


def wanted(trades: pd.DataFrame, margin: float) -> pd.DataFrame:
    return trades[trades["model"] - trades["price"] - fee(trades["price"]) > margin]


def model_test(trades: pd.DataFrame) -> dict:
    """The margin that did best early, then the later period at that margin."""
    tried = {m: split(wanted(trades, m)) for m in MARGINS}
    chosen = max(
        MARGINS,
        key=lambda m: tried[m]["earlier"]["net"] if tried[m]["earlier"]["net"] is not None else -9,
    )
    yes = trades[trades["side"] == "yes"]
    middle = (yes["bid"] + yes["ask"]) / 2
    return tried[chosen] | {
        "margin": chosen,
        "all_margins_later": {str(m): tried[m]["later"]["net"] for m in MARGINS},
        "squared_error": {"model": round(float(((yes["model"] - yes["win"]) ** 2).mean()), 4),
                          "market": round(float(((middle - yes["win"]) ** 2).mean()), 4)},
        "every_side": summary(trades)["net"],
    }  # fmt: skip


def run_tests(where: Path) -> dict:
    results: dict[str, dict] = {}
    weather = weather_trades(where)
    minutes = lognormal_trades(where)
    for table in (weather, minutes, cpi_trades(where)):
        for name, trades in table.groupby("test") if len(table) else []:
            results[name] = model_test(trades)
    board = category_trades(where)
    maker_series = {s["ticker"] for s in json.loads((where / "series.json").read_text())
                    if "maker" in (s["fee_type"] or "")}  # fmt: skip
    for category, trades in [("all", board), *board.groupby("category")]:
        results[f"L longshot {category}"] = split(trades[trades["price"] <= 0.10])
        results[f"L favourite {category}"] = split(trades[trades["price"] >= 0.90])
        results[f"M {category}"] = maker(trades, maker_series)
    for label, file, before in (("weather", "weather", None), ("bitcoin", "crypto", 1800)):
        results[f"M {label}"] = maker(
            resting_file(where / f"{file}.jsonl.gz", before), maker_series
        )
    qs = benjamini_hochberg([r["later"]["p"] for r in results.values()])
    for row, q in zip(results.values(), qs, strict=True):
        row["q"] = None if q is None else round(q, 4)
        early, late = row["earlier"]["net"], row["later"]["net"]
        row["passed"] = bool(q is not None and q < 0.10 and (early or 0) > 0 and (late or 0) > 0)
    return results


def maker(trades: pd.DataFrame, charged: set[str]) -> dict:
    posted = trades[(trades["rest"] >= 0.02) & (trades["rest"] <= 0.98)]
    filled = posted[posted["filled"].astype(bool)]
    rate = np.where(filled["group"].isin(charged), 0.0175, 0.0)
    out = split_rate(filled, rate)
    return out | {
        "fill_rate": round(len(filled) / max(1, len(posted)), 3),
        "taking": split(posted)["later"]["net"],
    }


def split_rate(trades: pd.DataFrame, rate: np.ndarray) -> dict:
    early = (trades["day"] < SPLIT).to_numpy()
    return {
        "earlier": summary(trades[early], "rest", rate[early]),
        "later": summary(trades[~early], "rest", rate[~early]),
    }


def resting_file(path: Path, before: int | None) -> pd.DataFrame:
    """Bids left the evening before a weather day, or half an hour before an hourly close."""
    rows = []
    for event in load(path):
        if before and event["series"] != "KXBTCD":
            continue
        moment = event["markets"][0]["close_time"] - before if before else event["midnight"] - 7200
        day = day_of(event["markets"][0]["close_time"] if before else event["midnight"])
        for market in event["markets"]:
            quotes = event["quotes"].get(market["ticker"], [])
            rows += [
                s | {"day": day} | resting(s, quotes, moment) for s in sides(market, quotes, moment)
            ]
    return pd.DataFrame(rows)


def favourites(where: Path) -> dict:
    """The frozen bitcoin rule on hours the first sample never held."""
    out = {}
    for name, late in (("on time", 0), ("one minute late", 60)):
        rows = []
        for event in load(where / "confirm.jsonl.gz"):
            close = event["markets"][0]["close_time"]
            for market in event["markets"]:
                quotes = event["quotes"].get(market["ticker"], [])
                rows += [
                    s | {"day": day_of(close)} for s in sides(market, quotes, close - 600, late)
                ]
        trades = pd.DataFrame(rows)
        trades = trades[trades["price"].between(0.85, 0.99)]
        out[name] = split(trades) | {"pooled": summary(trades)}
    return out


def tight_favourites(where: Path) -> dict:
    board = category_trades(where)
    return split(board[(board["price"] >= 0.90) & (board["ask"] - board["bid"] <= 0.0501)])


def show(results: dict) -> None:
    print(f"{'test':38}{'early':>8}{'days':>5}{'late':>8}{'days':>5}{'n':>6}{'p':>7}{'q':>7}")
    for name, r in sorted(results.items(), key=lambda kv: -(kv[1]["later"]["net"] or -9)):
        a, b = r["earlier"], r["later"]
        print(f"{name:38}{a['net'] or 0:8.3f}{a['days']:5}{b['net'] or 0:8.3f}{b['days']:5}{b['trades']:6}"
              f"{b['p'] or 1:7.3f}{r['q'] if r['q'] is not None else 1:7.3f}{'  PASS' if r['passed'] else ''}")  # fmt: skip


def main() -> None:
    mode, *rest = sys.argv[1:]
    where = Path(rest[-1])
    where.mkdir(parents=True, exist_ok=True)
    if mode == "fetch":
        api = Client()
        for name in rest[:-1]:
            FETCH[name](api, where)
        print("refused", api.refused)
        return
    results = run_tests(where)
    show(results)
    after = {"favourites, spread of 5 cents or less": tight_favourites(where)}
    if (where / "confirm.jsonl.gz").exists():
        after["bitcoin favourites, fresh hours"] = favourites(where)
    print(json.dumps(after, indent=1))
    body = {"registered": results, "exploratory": after}
    OUT.write_text(json.dumps(body, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
