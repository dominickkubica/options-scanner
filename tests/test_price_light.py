from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from optscan.analytics.price_light import PAST, Light, average_price, grade
from optscan.api import deps
from optscan.api.app import create_app
from optscan.config import Settings
from optscan.providers.errors import ProviderError
from optscan.providers.polymarket import AHEAD_SECONDS, LENGTHS, BitcoinRounds

START = 1_798_135_200
DEEP = 10_000.0


def light(length: str, ask: float, bid: float, size: float = DEEP) -> Light:
    return grade(length, [(ask, size)], bid, 0.05).light


def test_a_tight_price_near_even_is_decent_and_a_long_shot_never_is() -> None:
    assert light("5m", 0.52, 0.51) is Light.DECENT
    assert light("5m", 0.42, 0.41) is Light.SO_SO
    assert light("1h", 0.42, 0.41) is Light.DECENT
    for length in LENGTHS:
        assert light(length, 0.08, 0.07) is Light.BAD
        assert light(length, 0.18, 0.17) is Light.BAD


def test_a_wide_gap_spoils_a_good_price() -> None:
    assert light("5m", 0.54, 0.51) is Light.SO_SO
    assert light("5m", 0.58, 0.51) is Light.BAD


def test_a_win_worth_a_cent_is_not_called_decent() -> None:
    assert light("5m", 0.99, 0.98) is Light.SO_SO


def test_a_thin_best_offer_is_priced_with_what_stands_behind_it() -> None:
    asks = [(0.60, 1000.0), (0.50, 10.0)]
    assert average_price(asks) == pytest.approx(25 / (10 + 20 / 0.60))
    assert grade("5m", asks, 0.49, 0.05).light is Light.BAD


def test_no_light_without_enough_on_offer_or_a_buyer() -> None:
    assert light("5m", 0.50, 0.49, size=10) is Light.NONE
    assert grade("5m", [], 0.49, 0.05).light is Light.NONE
    assert grade("5m", [(0.5, DEEP)], None, 0.05).light is Light.NONE


def test_what_it_must_win_includes_the_fee() -> None:
    assert grade("5m", [(0.50, DEEP)], 0.49, 0.05).needs == pytest.approx(0.5125)


def test_every_length_has_a_history_for_every_price() -> None:
    assert PAST.keys() == LENGTHS.keys()
    for bands in PAST.values():
        tops = [top for top, _ in bands]
        assert tops == sorted(tops)
        assert tops[-1] == 1


class Exchange:
    def __init__(self) -> None:
        self.now = START + 10.0
        self.missing: set[str] = set()
        self.asked: list[str] = []
        self.books = 0
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            return httpx.Response(502)
        if request.method == "GET":
            slug = request.url.params["slug"]
            self.asked.append(slug)
            if slug in self.missing:
                return httpx.Response(200, json=[])
            # Down first: the order of the outcomes is the market's own.
            market: dict[str, Any] = {
                "outcomes": json.dumps(["Down", "Up"]),
                "clobTokenIds": json.dumps([f"{slug}/down", f"{slug}/up"]),
                "feeSchedule": {"rate": 0.01 if "-1h-" in slug else 0.05},
            }
            return httpx.Response(200, json=[{"markets": [market]}])
        self.books += 1
        prices = {"up": ("0.61", "0.62"), "down": ("0.38", "0.39")}
        rows = []
        for item in json.loads(request.content):
            bid, ask = prices[item["token_id"].split("/")[1]]
            rows.append(
                {
                    "asset_id": item["token_id"],
                    "bids": [{"price": "0.01", "size": "5"}, {"price": bid, "size": "900"}],
                    "asks": [{"price": "0.99", "size": "5"}, {"price": ask, "size": "900"}],
                }
            )
        return httpx.Response(200, json=rows)

    def reader(self) -> BitcoinRounds:
        client = httpx.Client(transport=httpx.MockTransport(self))
        return BitcoinRounds(client, clock=lambda: self.now)


def test_each_side_gets_its_own_book_whatever_order_the_outcomes_come_in() -> None:
    exchange = Exchange()
    _, rounds = exchange.reader().now()
    assert [item.length for item in rounds] == ["5m", "15m", "1h"]
    assert [item.ends for item in rounds] == [START + 300, START + 900, START + 3600]
    assert [item.fee_rate for item in rounds] == [0.05, 0.05, 0.01]
    assert all((item.up.best_bid, item.down.best_bid) == (0.61, 0.38) for item in rounds)


def test_pages_asking_together_share_one_look_and_markets_are_looked_up_once() -> None:
    exchange = Exchange()
    reader = exchange.reader()
    reader.now()
    reader.now()
    assert exchange.books == 1
    exchange.now += 1
    reader.now()
    assert exchange.books == 2
    assert len(exchange.asked) == 3


def test_the_next_round_is_ready_when_this_one_ends() -> None:
    exchange = Exchange()
    exchange.now = START + 300 - AHEAD_SECONDS + 1
    reader = exchange.reader()
    reader.now()
    following = f"btc-updown-5m-{START + 300}"
    assert following in exchange.asked
    looked_up = len(exchange.asked)
    exchange.now = START + 300
    assert reader.now()[1][0].slug == following
    assert len(exchange.asked) == looked_up


def test_a_round_not_listed_yet_is_left_out_and_not_hammered() -> None:
    exchange = Exchange()
    exchange.missing = {f"btc-updown-5m-{START}"}
    reader = exchange.reader()
    assert [item.length for item in reader.now()[1]] == ["15m", "1h"]
    exchange.now += 1
    reader.now()
    assert exchange.asked.count(f"btc-updown-5m-{START}") == 1


def test_an_outage_is_an_error_and_not_an_old_price() -> None:
    exchange = Exchange()
    reader = exchange.reader()
    reader.now()
    exchange.now += 1
    exchange.down = True
    with pytest.raises(ProviderError):
        reader.now()


def test_the_page_gets_a_light_on_each_side(
    tmp_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    exchange = Exchange()
    monkeypatch.setattr(deps, "_ROUNDS", {"reader": exchange.reader()})
    client = TestClient(create_app(tmp_settings))
    found = client.get("/api/bitcoin/rounds").json()
    first = found["rounds"][0]
    assert (first["up"]["light"], first["down"]["light"]) == ("decent", "so-so")
    assert first["up"]["price"] == pytest.approx(0.62)

    exchange.now += 1
    exchange.down = True
    assert client.get("/api/bitcoin/rounds").status_code == 503
