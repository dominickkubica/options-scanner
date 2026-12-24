from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from optscan.analytics.big_run import MINUTE, NORMAL_MINUTES, RULE, RUN_MINUTES, measure
from optscan.api import deps
from optscan.api.app import create_app
from optscan.config import Settings
from optscan.jobs.big_run import BUY_AFTER, BUY_BEFORE, READ_EVERY, SETTLE_EVERY, BigRunWatcher
from optscan.providers.coinbase import BitcoinMinutes, Seconds, Trade
from optscan.providers.errors import ProviderError
from optscan.providers.polymarket import BitcoinRounds, Round, Side
from optscan.storage import bets, db

OPENS = 1_798_135_200


def prices(run: float, *, at: int = OPENS, step: float = 0.0002) -> dict[int, float]:
    """Four quiet hours that end in a move of `run` spread over the last fifteen minutes."""
    price, found = 50_000.0, {}
    for back in range(NORMAL_MINUTES + 1, 0, -1):
        found[at - back * MINUTE] = price
        wobble = step if back % 2 else -step
        price *= math.exp(wobble + (run / RUN_MINUTES if back <= RUN_MINUTES + 1 else 0))
    return found


def test_the_rule_bets_against_a_run_of_twice_normal_and_no_less() -> None:
    up, down = measure(prices(0.01), OPENS), measure(prices(-0.01), OPENS)
    quiet = measure(prices(0.0005), OPENS)
    assert up and down and quiet
    assert (up.side, down.side, quiet.side) == ("down", "up", None)
    assert up.dollars > up.needs > 0 > down.dollars


def test_a_minute_that_has_not_finished_changes_nothing() -> None:
    closes = prices(0.01)
    before = measure(closes, OPENS)
    closes[OPENS] = 1.0
    assert measure(closes, OPENS) == before


def test_there_is_no_answer_without_the_last_minute_or_enough_history() -> None:
    closes = prices(0.01)
    assert measure({at: price for at, price in closes.items() if at != OPENS - 60}, OPENS) is None
    assert measure({at: price for at, price in closes.items() if at > min(closes)}, OPENS) is None


def test_a_minute_without_a_trade_keeps_the_price_before_it() -> None:
    closes = prices(0.01)
    gap = OPENS - 30 * MINUTE
    filled = {**closes, gap: closes[gap - MINUTE]}
    del closes[gap]
    assert measure(closes, OPENS) == measure(filled, OPENS)


class Market:
    """Stands in for both exchanges and the clock."""

    def __init__(self, path: Path, run: float) -> None:
        self.at = OPENS + 1.0
        self.run = run
        self.ask = 0.52
        self.paid: str | None = None
        self.listed = True
        self.stopped: float | None = None
        self.asked = 0
        self.watcher = BigRunWatcher(path, self.closes, self, clock=lambda: self.at)
        self.path = path

    def closes(self) -> dict[int, float]:
        found = prices(self.run)
        # The feed is up to date unless a test stops it.
        newest = int(self.stopped or self.at) // MINUTE * MINUTE
        for at in range(OPENS, newest + 1, MINUTE):
            found[at] = found[at - MINUTE]
        return found

    def now(self) -> tuple[float, list[Round]]:
        if not self.listed:
            raise ProviderError("down")
        side, other = Side([(0.5, 900.0)], [(self.ask, 900.0)]), Side([], [])
        up, down = (side, other) if self.run < 0 else (other, side)
        slug = f"btc-updown-5m-{OPENS}"
        return self.at, [Round("5m", slug, OPENS + 300, 0.05, up, down)]

    def winner(self, slug: str) -> str | None:
        self.asked += 1
        return self.paid

    def step(self, into: float) -> None:
        self.at = OPENS + into
        self.watcher.step()

    def bets(self) -> list[bets.PaperBet]:
        with db.session(self.path) as conn:
            return bets.bets(conn, RULE)


@pytest.fixture
def path(tmp_settings: Settings) -> Path:
    return tmp_settings.sqlite_path


def test_a_trigger_is_shown_at_once_and_bet_when_the_study_bought(path: Path) -> None:
    market = Market(path, 0.01)
    market.step(1)
    assert market.watcher.signal and market.watcher.signal.side == "down"
    assert market.bets() == []
    market.step(BUY_AFTER)
    (bet,) = market.bets()
    assert (bet.side, bet.price, bet.won) == ("down", pytest.approx(0.52), None)
    for into in (6, 8, 12, 19):
        market.step(into)
    assert len(market.bets()) == 1


def test_a_small_run_bets_nothing(path: Path) -> None:
    market = Market(path, 0.0005)
    for into in (1, 5, 10, 25):
        market.step(into)
    assert market.watcher.signal is None
    assert market.bets() == []


def test_a_round_that_opened_before_the_watch_began_is_not_bet_late(path: Path) -> None:
    market = Market(path, 0.01)
    market.step(BUY_BEFORE + 1)
    market.step(BUY_BEFORE + 10)
    assert market.watcher.signal is None
    assert market.bets() == []


def test_a_trigger_with_no_price_in_time_is_counted_as_missed(path: Path) -> None:
    market = Market(path, 0.01)
    market.listed = False
    market.step(1)
    for into in (5, 10, 19):
        with pytest.raises(ProviderError):
            market.step(into)
    market.step(BUY_BEFORE + 1)
    found = bets.record(market.bets())
    assert (found.missed, found.open, found.settled) == (1, 0, 0)


def test_a_bet_settles_once_with_the_fee_taken(path: Path) -> None:
    market = Market(path, 0.01)
    market.step(1)
    market.step(BUY_AFTER)
    market.step(100 + SETTLE_EVERY)
    assert market.asked == 0, "a round still being played has no result to ask for"

    # Nothing is owed until the market says who won, however long that takes.
    for wait in range(4):
        market.step(301 + wait * SETTLE_EVERY * 2)
    assert market.bets()[-1].won is None
    market.paid = "down"
    for wait in range(4):
        market.step(501 + wait * SETTLE_EVERY)
    # The run carries into the next round, which is a bet of its own.
    bet = market.bets()[-1]
    assert bet.opens == OPENS
    cost = 0.52 + 0.05 * 0.52 * 0.48
    assert bet.won is True
    assert bet.result == pytest.approx(1 / cost - 1)
    found = bets.record([bet])
    assert (found.won, found.needed) == (1.0, pytest.approx(cost))
    assert found.profit == pytest.approx(10 * (1 / cost - 1))


def test_a_loss_is_the_whole_stake() -> None:
    lost = bets.PaperBet(RULE, "s", 0, 300, "up", 1, 1, 5, 10, 0.05, 0.4, won=False)
    assert bets.record([lost]).profit == -10


def test_the_reading_follows_the_price_between_rounds(path: Path) -> None:
    market = Market(path, 0.01)
    market.step(60)
    market.step(60 + READ_EVERY)
    market.step(60 + READ_EVERY + 1)
    assert market.watcher.reading and market.watcher.reading.run.side == "down"


def test_a_round_is_not_judged_on_a_minute_that_may_be_unfinished(path: Path) -> None:
    market = Market(path, 0.01)
    market.stopped = OPENS - 5
    market.step(1)
    assert market.watcher.signal is None
    market.stopped = None
    market.step(2)
    assert market.watcher.signal


def test_a_reading_is_only_as_new_as_its_prices(path: Path) -> None:
    market = Market(path, 0.01)
    market.stopped = OPENS
    for into in (1, 5, 30, 200, 206, 212):
        market.step(into)
    assert market.watcher.reading
    assert market.watcher.reading.at == OPENS + MINUTE


def answering(payload: object, status: int = 200) -> httpx.Client:
    return httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(status, json=payload))
    )


@pytest.mark.parametrize(
    ("closed", "prices_", "winner"),
    [
        (True, ["1", "0"], "down"),
        (True, ["0", "1"], "up"),
        (False, ["0.0005", "0.9995"], None),
        (False, ["0", "1"], None),
    ],
)
def test_a_winner_is_read_only_once_the_round_has_settled(
    closed: bool, prices_: list[str], winner: str | None
) -> None:
    market = {
        "outcomes": json.dumps(["Down", "Up"]),
        "outcomePrices": json.dumps(prices_),
        "closed": closed,
    }
    assert BitcoinRounds(answering([{"markets": [market]}])).winner("slug") == winner


def heard(*trades: tuple[float, float]) -> Seconds:
    seconds = Seconds()
    for number, (into, price) in enumerate(trades):
        when = datetime.fromtimestamp(OPENS + into, UTC).isoformat()
        seconds.lay([Trade({"trade_id": number, "price": price, "size": 1, "time": when})])
    return seconds


def test_the_last_minutes_come_from_trades_and_never_from_candles() -> None:
    # Candles can be minutes old, so their word on a minute that was heard is ignored.
    older = answering(
        [[OPENS + 60, 1, 1, 1, 7, 1], [OPENS, 1, 1, 1, 7, 1], [OPENS - 60, 1, 1, 1, 5, 1]]
    )
    seconds = heard((20, 8.0), (59, 9.0), (61, 10.0), (62, 11.0))
    assert BitcoinMinutes(seconds, older).closes() == {
        OPENS - 60: 5.0,
        OPENS: 9.0,
        OPENS + 60: 11.0,
    }


def test_minutes_are_empty_before_a_trade_and_an_outage_is_an_error() -> None:
    assert BitcoinMinutes(Seconds(), answering([])).closes() == {}
    with pytest.raises(ProviderError):
        BitcoinMinutes(heard((1, 8.0)), answering({}, 503)).closes()


def test_the_page_shows_the_alert_and_the_record(
    tmp_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(deps, "_BIG_RUN", {})
    client = TestClient(create_app(tmp_settings))
    idle = client.get("/api/bitcoin/big-run").json()
    assert (idle["watching"], idle["signal"], idle["recent"]) == (False, None, [])

    market = Market(tmp_settings.sqlite_path, -0.01)
    market.step(1)
    market.step(BUY_AFTER)
    deps._BIG_RUN["watcher"] = market.watcher
    found = client.get("/api/bitcoin/big-run").json()
    assert found["signal"]["side"] == "up"
    assert found["signal"]["at"] == OPENS
    assert found["record"]["open"] == 1
    assert found["recent"][0]["price"] == pytest.approx(0.52)
