"""Locked-in price gaps on public prediction-market order books. Read only, no account.

A gap counts only when the payout is guaranteed by the contract terms whatever happens:

  no basket     Outcomes that exclude each other. At most one resolves YES, so buying NO on
                all n pays at least n - 1. Needs exclusivity, not a complete list.
  yes basket    Buying YES on all n pays 1, only if the list is complete. Kept only where
                numeric strikes tile the whole line; a list of names is never assumed whole.
  ladder        "Above 100" cannot be less likely than "above 110". YES on the easier and
                NO on the harder pays at least 1.

Prices are what a taker pays at the top of the book, sizes the smallest leg there. Fees are
the venue's own taker formula, rounded up a cent a leg on Kalshi. The return is annualised
to the later of the listed close and expected expiry, and compared with T-bills. A quote
from the event list can be seconds old, so every hit is re-read leg by leg from its book.

Venues: Kalshi and Polymarket US are CFTC-regulated and open to US residents (California is
suing Kalshi over sports contracts, December 2026). Polymarket's global site is closed to
US residents, is scanned for comparison only, and nothing on it counts as usable.

Run:  python scripts/studies/gap_scan.py [rounds] [seconds between]
"""

from __future__ import annotations

import itertools
import json
import math
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
POLY_US = "https://gateway.polymarket.us/v1"
POLY = "https://gamma-api.polymarket.com"
KALSHI_RATE = 0.07
POLY_US_RATE = 0.0695
RESULT = Path(__file__).parent / "results" / "gap_scan.json"
PAUSE = 0.3
MAX_LEGS = 40
RECHECKED = 40
LEAGUES = {"KXNBAGAME": "nba", "KXNHLGAME": "nhl", "KXNFLGAME": "nfl", "KXNCAAFGAME": "cfb"}
ONE_WINNER = re.compile(r"winner|champion|mvp|nominee|of the year|who will win", re.IGNORECASE)
MANY_WINNERS = re.compile(r"nominees|finalist|qualif|top \d|winners", re.IGNORECASE)


def get(url: str):
    for attempt in range(4):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "research-script"})
            with urllib.request.urlopen(request, timeout=25) as reply:
                time.sleep(PAUSE)
                return json.loads(reply.read())
        except urllib.error.HTTPError as error:
            # Told to slow down: wait as long as asked, and never less than a while.
            asked = error.headers.get("Retry-After") or ""
            slow = max(int(asked) if asked.isdigit() else 0, 20 * (attempt + 1))
            time.sleep(slow if error.code == 429 else 1.5)
        except (OSError, ValueError):
            time.sleep(1.5 * (attempt + 1))
    return None


def number(value) -> float | None:
    if isinstance(value, dict):
        value = value.get("value")
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def days_until(*stamps: str | None) -> float:
    now = datetime.now(UTC)
    ends = [datetime.fromisoformat(s.replace("Z", "+00:00")) for s in stamps if s]
    return max(max((e - now).total_seconds() for e in ends) / 86400, 0.02) if ends else 365.0


def fee(price: float, size: float, venue: str, multiple: float = 1.0) -> float:
    """Taker fee in dollars for one leg."""
    if venue == "kalshi":
        return math.ceil(KALSHI_RATE * multiple * size * price * (1 - price) * 100 - 1e-9) / 100
    return POLY_US_RATE * size * price * (1 - price)


def basket(kind, venue, title, legs, pays, days, multiple=1.0) -> dict | None:  # noqa: PLR0917
    """`legs` are (name, price, size). None unless it clears a cent before fees."""
    if any(p is None or not 0 < p < 1 or not s for _, p, s in legs):
        return None
    size = min(s for _, _, s in legs)
    cost = sum(p for _, p, _ in legs)
    gross = pays - cost
    if gross < 0.0049:
        return None
    fees = sum(fee(p, size, venue, multiple) for _, p, _ in legs)
    net = gross * size - fees
    return {
        "kind": kind,
        "venue": venue,
        "event": title,
        "legs": [[n, p, s] for n, p, s in legs],
        "pays": pays,
        "size": size,
        "outlay": round(cost * size, 2),
        "gross": round(gross * size, 2),
        "fees": round(fees, 2),
        "net": round(net, 2),
        "days": round(days, 2),
        "annual": round(net / max(cost * size, 0.01) * 365 / max(days, 1), 4),
    }


def kalshi_legs(markets, side):
    out = []
    for m in markets:
        price = number(m[f"{side}_ask_dollars"])
        # A NO is bought from a resting YES bid, and is that deep.
        size = number(m["yes_ask_size_fp"] if side == "yes" else m["yes_bid_size_fp"])
        out.append((m["ticker"], price, size))
    return out


def tiles(markets) -> bool:
    """Whether numeric strikes cover the whole line with no hole."""
    spans = []
    for m in markets:
        low, high = m.get("floor_strike"), m.get("cap_strike")
        kind = m.get("strike_type")
        if kind in ("greater", "greater_or_equal") and low is not None:
            spans.append((low, math.inf))
        elif kind in ("less", "less_or_equal") and high is not None:
            spans.append((-math.inf, high))
        elif kind == "between" and low is not None and high is not None:
            spans.append((low, high))
        else:
            return False
    spans.sort()
    if not spans or spans[0][0] != -math.inf or spans[-1][1] != math.inf:
        return False
    steps = [b[0] - a[1] for a, b in itertools.pairwise(spans)]
    # Buckets meet, or step by one tick of whatever is counted (3.1-3.2, 3.3-3.4).
    widths = [b - a for a, b in spans if math.isfinite(a) and math.isfinite(b)]
    tick = max(min(widths, default=0), 1e-9)
    return all(-1e-9 <= s <= max(tick, 0.011) for s in steps)


def kalshi(multiples: dict[str, float]) -> tuple[list[dict], dict]:  # noqa: PLR0912
    hits, cursor = [], ""
    seen = {"events": 0, "markets": 0, "exclusive": 0, "complete": 0, "ladders": 0}
    while True:
        page = get(
            f"{KALSHI}/events?status=open&with_nested_markets=true&limit=200&cursor={cursor}"
        )
        if not page:
            seen["cut_short"] = True  # A failed page is not the end of the list.
            break
        for event in page["events"]:
            live = [m for m in event.get("markets") or [] if m["status"] == "active"]
            seen["events"] += 1
            seen["markets"] += len(live)
            multiple = multiples.get(event["series_ticker"], 1.0)
            title = f"{event['event_ticker']}: {event['title']}"
            if len(live) < 2:
                continue
            days = days_until(*(m.get("expected_expiration_time") for m in live))
            if event.get("mutually_exclusive"):
                seen["exclusive"] += 1
                # The cheapest set of NOs: any subset is still exclusive, so drop legs
                # that cost more than the dollar less they add.
                legs = [x for x in kalshi_legs(live, "no") if x[1] and x[1] < 0.995 and x[2]]
                if len(legs) >= 2:
                    hits.append(
                        basket("no basket", "kalshi", title, legs, len(legs) - 1, days, multiple)
                    )
                whole = event.get("markets") == live or len(live) == len(event["markets"])
                if whole and tiles(live):
                    seen["complete"] += 1
                    hits.append(
                        basket(
                            "yes basket",
                            "kalshi",
                            title,
                            kalshi_legs(live, "yes"),
                            1,
                            days,
                            multiple,
                        )
                    )
            groups: dict = {}
            for m in live:
                kind = m.get("strike_type")
                if kind in ("greater", "greater_or_equal") and m.get("floor_strike") is not None:
                    key = (
                        kind,
                        m["close_time"],
                        json.dumps(m.get("custom_strike"), sort_keys=True),
                    )
                    groups.setdefault(key, []).append((m["floor_strike"], m))
                elif kind in ("less", "less_or_equal") and m.get("cap_strike") is not None:
                    key = (
                        kind,
                        m["close_time"],
                        json.dumps(m.get("custom_strike"), sort_keys=True),
                    )
                    groups.setdefault(key, []).append((-m["cap_strike"], m))
            for rungs in groups.values():
                if len(rungs) < 2 or len({r[0] for r in rungs}) != len(rungs):
                    continue  # Two markets on one strike differ in something not read here.
                seen["ladders"] += 1
                rungs.sort(key=lambda r: r[0])
                for i, (_, easy) in enumerate(rungs):
                    for _, hard in rungs[i + 1 :]:
                        pair = kalshi_legs([easy], "yes") + kalshi_legs([hard], "no")
                        hits.append(basket("ladder", "kalshi", title, pair, 1, days, multiple))
        cursor = page.get("cursor") or ""
        if not cursor:
            break
    return [h for h in hits if h], seen


def recheck_kalshi(hit: dict, multiple: float) -> dict | None:
    """The same basket from each leg's own book, a moment later."""
    legs = []
    for index, (ticker, _, _) in enumerate(hit["legs"]):
        side = "no" if hit["kind"] == "no basket" or (hit["kind"] == "ladder" and index) else "yes"
        book = (get(f"{KALSHI}/markets/{ticker}/orderbook") or {}).get("orderbook_fp") or {}
        other = book.get("yes_dollars" if side == "no" else "no_dollars") or []
        if not other:
            return None
        best = max(other, key=lambda level: float(level[0]))
        legs.append((ticker, round(1 - float(best[0]), 4), float(best[1])))
    return basket(hit["kind"], "kalshi", hit["event"], legs, hit["pays"], hit["days"], multiple)


def poly_us() -> tuple[list[dict], dict, list[dict]]:
    hits, events, offset = [], [], 0
    while offset < 5000:
        page = get(f"{POLY_US}/events?limit=100&offset={offset}&active=true&closed=false")
        rows = (page or {}).get("events") or []
        known = {e["id"] for e in events}
        if not any(e["id"] not in known for e in rows):
            break
        events += rows
        offset += 100
    events = list({e["id"]: e for e in events}.values())
    seen = {"events": len(events), "markets": 0, "baskets": 0}
    for event in events:
        markets = [m for m in event.get("markets") or [] if m.get("ep3Status") == "OPEN"]
        seen["markets"] += len(markets)
        future = [m for m in markets if m.get("sportsMarketTypeV2") == "SPORTS_MARKET_TYPE_FUTURE"]
        if len(future) < 3 or len(future) != len(markets):
            continue
        seen["baskets"] += 1
        shorts = []
        for m in future:
            for side in m.get("marketSides") or []:
                if not side.get("long"):
                    shorts.append((m["slug"], number(side.get("quote")), 1.0))
        shorts = [s for s in shorts if s[1] and s[1] < 0.995]
        # A futures event is often a list of separate questions (who makes the playoffs), so
        # only one winner events count, and bids adding to 1.5 mean the title misled.
        title = event["title"]
        single = ONE_WINNER.search(title) and not MANY_WINNERS.search(title)
        if not single or sum(1 - s[1] for s in shorts) > 1.5:
            continue
        seen["one winner"] = seen.get("one winner", 0) + 1
        if len(shorts) >= 2:
            days = days_until(event.get("endDate"))
            hits.append(
                basket("no basket", "polymarket us", event["title"], shorts, len(shorts) - 1, days)
            )
    return [h for h in hits if h], seen, events


def same_games(events: list[dict]) -> list[dict]:
    """Both sides of one game bought on two venues US residents may use, best first.

    Read by eye on 2026-12-23: both venues settle a tie at 50 cents a side and both keep a game
    moved by under 48 hours, but a cancelled game settles at each venue's own fair price.
    """
    listed: dict = {}
    for event in events:
        for m in event.get("markets") or []:
            part = re.match(r"aec-(\w+)-(\w+)-(\w+)-(\d{4}-\d\d-\d\d)", m["slug"])
            if part and "MONEYLINE" in str(m.get("sportsMarketTypeV2")):
                price = {bool(x.get("long")): number(x.get("quote")) for x in m["marketSides"]}
                key = (part[1], part[4], frozenset((part[2], part[3])))
                listed[key] = (m["slug"], {part[2]: price.get(True), part[3]: price.get(False)})
    rows = []
    for series, league in LEAGUES.items():
        url = f"{KALSHI}/events?status=open&with_nested_markets=true&limit=200"
        for event in (get(f"{url}&series_ticker={series}") or {}).get("events") or []:
            stamp = re.search(r"-(\d\d[A-Z]{3}\d\d)", event["event_ticker"])
            teams = {m["ticker"].split("-")[-1].lower(): m for m in event["markets"]}
            if not stamp or len(teams) != 2:
                continue
            day = datetime.strptime(stamp[1], "%y%b%d").replace(tzinfo=UTC)
            for late in (0, 1):
                date = (day + timedelta(days=late)).strftime("%Y-%m-%d")
                found = listed.get((league, date, frozenset(teams)))
                if found:
                    break
            else:
                continue
            slug, prices = found
            for team, other in itertools.permutations(teams):
                ours = number(teams[team].get("yes_ask_dollars"))
                theirs = prices[other]
                if not ours or not theirs:
                    continue
                fees = 0.07 * ours * (1 - ours) + 0.0695 * theirs * (1 - theirs)
                rows.append(
                    {
                        "game": event["title"],
                        "kalshi": teams[team]["ticker"],
                        "polymarket_us": slug,
                        "asks": [ours, theirs],
                        "gross": round(1 - ours - theirs, 4),
                        "net": round(1 - ours - theirs - fees, 4),
                        "kalshi_size": number(teams[team].get("yes_ask_size_fp")),
                    }
                )
    return sorted(rows, key=lambda row: -row["net"])


def recheck_poly_us(hit: dict) -> dict | None:
    legs = []
    for slug, _, _ in hit["legs"]:
        book = (get(f"{POLY_US}/markets/{slug}/book") or {}).get("marketData") or {}
        bids = book.get("bids") or []
        if not bids:
            continue
        best = max(bids, key=lambda b: number(b["px"]))
        legs.append((slug, round(1 - number(best["px"]), 4), number(best["qty"])))
    if len(legs) < 2:
        return None
    return basket(hit["kind"], hit["venue"], hit["event"], legs, len(legs) - 1, hit["days"])


def poly_global() -> tuple[list[dict], dict]:
    """Exclusive (negative risk) events on the site US residents may not use."""
    hits, offset, count = [], 0, 0
    while offset < 1500:
        page = get(
            f"{POLY}/events?closed=false&active=true&limit=50&offset={offset}"
            "&order=volume&ascending=false"
        )
        if not page:
            break
        offset += 50
        for event in page:
            if not event.get("negRisk"):
                continue
            markets = [m for m in event["markets"] if m.get("active") and not m.get("closed")]
            legs = []
            for m in markets:
                bid = number(m.get("bestBid"))
                if bid and bid > 0.005:
                    legs.append((m.get("groupItemTitle"), round(1 - bid, 4), 1.0))
            if len(legs) < 2:
                continue
            count += 1
            hit = basket(
                "no basket",
                "polymarket global",
                event["title"],
                legs,
                len(legs) - 1,
                days_until(event.get("endDate")),
            )
            hits.append(hit)
    return [h for h in hits if h], {"exclusive events": count}


def main(rounds: int, wait: int) -> None:
    series = (get(f"{KALSHI}/series?limit=20000") or {}).get("series") or []
    multiples = {s["ticker"]: float(s.get("fee_multiplier", 1)) for s in series}
    report = {"rounds": []}
    if RESULT.exists():
        report = json.loads(RESULT.read_text(encoding="utf-8"))
    for index in range(rounds):
        started = time.time()
        found, seen = kalshi(multiples)
        clean = sorted((h for h in found if h["net"] > 0), key=lambda h: -h["net"])
        read = time.time()
        # One a kind and event: the rungs of one ladder are the same gap many times.
        first: dict = {}
        for hit in clean:
            first.setdefault((hit["kind"], hit["event"]), hit)
        chosen = [h for h in first.values() if len(h["legs"]) <= MAX_LEGS][:RECHECKED]
        with ThreadPoolExecutor(3) as pool:
            again = pool.map(
                lambda h: recheck_kalshi(h, multiples.get(h["event"].split("-")[0], 1.0)), chosen
            )
            confirmed = [h for h in again if h and h["net"] > 0]
        print(f"kalshi listed {read - started:.0f}s, {len(first)} distinct", flush=True)
        us, us_seen, us_events = poly_us()
        games = same_games(us_events)
        print(f"polymarket us read, {time.time() - started:.0f}s", flush=True)
        us_ok = [a for h in us if (a := recheck_poly_us(h)) and a["net"] > 0]
        row = {
            "at": datetime.now(UTC).isoformat(),
            "kalshi": seen,
            "kalshi_gross_gaps": len(found),
            "kalshi_after_fees": len(first),
            "kalshi_rechecked": len(chosen),
            "kalshi_listed": list(first.values())[:RECHECKED],
            "kalshi_confirmed": confirmed,
            "polymarket_us": us_seen,
            "polymarket_us_gross": len(us),
            "polymarket_us_confirmed": us_ok,
            "cross_venue_sides": len(games),
            "cross_venue_gross": sum(g["gross"] > 0 for g in games),
            "cross_venue_after_fees": sum(g["net"] > 0 for g in games),
            "cross_venue_best_listed": games[:10],
        }
        if index == 0:
            glob, glob_seen = poly_global()
            row["polymarket_global"] = glob_seen
            row["polymarket_global_gross_not_usable"] = len(glob)
        row["seconds"] = round(time.time() - started)
        report["rounds"].append(row)
        RESULT.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
        brief = {k: v for k, v in row.items() if not k.endswith(("confirmed", "listed"))}
        print(json.dumps(brief), flush=True)
        for h in confirmed + us_ok:
            print(
                f"  {h['kind']:10} net ${h['net']:.2f} on ${h['outlay']:.2f} fees {h['fees']} "
                f"{h['days']:.1f}d annual {h['annual']:.0%} legs {len(h['legs'])} {h['event'][:80]}",
                flush=True,
            )
        if index + 1 < rounds:
            time.sleep(wait)


if __name__ == "__main__":
    asked = [int(value) for value in sys.argv[1:]]
    main(*(asked + [3, 90][len(asked) :]))
