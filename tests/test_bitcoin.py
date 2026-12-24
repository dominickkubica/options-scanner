"""The seconds of bitcoin the server keeps for the page to draw behind live trades."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from optscan.api import deps
from optscan.api.app import create_app
from optscan.config import Settings
from optscan.providers import coinbase
from optscan.providers.coinbase import BitcoinRecorder, Seconds, Trade


def trade(number: int, price: float = 100.0, size: float = 1.0) -> Trade:
    """Four trades a second, numbered from the start of the epoch."""
    return Trade(row(number, price, size))


def row(number: int, price: float = 100.0, size: float = 1.0) -> dict[str, Any]:
    second, quarter = divmod(number, 4)
    minute, second = divmod(second, 60)
    stamp = f"1970-01-01T{minute // 60:02}:{minute % 60:02}:{second:02}.{quarter * 250:03}000Z"
    return {"trade_id": number, "price": str(price), "size": str(size), "time": stamp}


class Exchange:
    """Answers for trades as Coinbase does: the newest thousand numbered under `after`."""

    def __init__(self) -> None:
        self.asked: list[int] = []
        self.down = False

    def get(self, url: str, params: dict[str, int]) -> httpx.Response:
        self.asked.append(params["after"])
        request = httpx.Request("GET", url)
        if self.down:
            return httpx.Response(429, request=request)
        top = params["after"]
        rows = [row(number) for number in range(top - 1, max(0, top - 1001), -1)]
        return httpx.Response(200, json=rows, request=request)


@pytest.fixture
def exchange(monkeypatch: pytest.MonkeyPatch) -> Exchange:
    monkeypatch.setattr(coinbase, "SPACING_SECONDS", 0.0)
    return Exchange()


def test_a_second_is_the_same_whatever_order_its_trades_come_in() -> None:
    trades = [trade(40, 100), trade(41, 104), trade(42, 97), trade(43, 101)]
    forward, back = Seconds(), Seconds()
    forward.lay(trades)
    back.lay(reversed(trades))
    assert forward.rows() == back.rows() == ([[10, 100, 104, 97, 101, 4]], 40, 43)


def test_trades_missed_in_a_break_are_filled_by_number(exchange: Exchange) -> None:
    recorder = BitcoinRecorder(get=exchange.get)
    recorder.take(trade(100))
    recorder.take(trade(2600))
    rows, first, last = recorder.seconds.rows()
    assert (first, last) == (100, 2600)
    assert sum(item[5] for item in rows) == 2501
    recorder.take(trade(2600))
    assert sum(item[5] for item in recorder.seconds.rows()[0]) == 2501


def test_a_break_that_cannot_be_filled_starts_again_and_leaves_no_hole(exchange: Exchange) -> None:
    exchange.down = True
    recorder = BitcoinRecorder(get=exchange.get)
    recorder.take(trade(100))
    recorder.take(trade(500))
    assert recorder.seconds.rows()[1:] == (500, 500)


def test_old_seconds_are_forgotten_and_the_first_trade_moves_up() -> None:
    seconds = Seconds()
    seconds.lay(trade(number) for number in range(400))
    seconds.trim(10)
    rows, first, last = seconds.rows()
    assert (rows[0][0], first, last) == (89, 356, 399)


def test_the_page_is_given_everything_held_and_nothing_when_not_recording(
    tmp_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(deps, "_BITCOIN", {})
    client = TestClient(create_app(tmp_settings))
    assert client.get("/api/bitcoin/seconds").json() == {"rows": [], "first": None, "last": None}

    recorder = BitcoinRecorder(get=lambda *_, **__: None)
    recorder.take(trade(8, 50.5, 0.25))
    deps._BITCOIN["recorder"] = recorder
    assert client.get("/api/bitcoin/seconds").json() == {
        "rows": [[2, 50.5, 50.5, 50.5, 50.5, 0.25]],
        "first": 8,
        "last": 8,
    }
