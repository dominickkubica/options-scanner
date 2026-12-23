"""The pushed trade feeds: parsing, which trade wins, and who holds a socket open.

Offline. A scripted socket stands in for each vendor, and the hub runs against sources
that never connect.
"""

from __future__ import annotations

import asyncio
import base64
import json
import threading
import time
from contextlib import aclosing

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from optscan.api.app import create_app
from optscan.api.deps import clear_caches
from optscan.api.routers.live import _tick_events
from optscan.config import Settings
from optscan.live.ticker import MAX_PENDING, TickHub, TickSubscription
from optscan.market_calendar import SessionState
from optscan.providers.tick_sources import (
    AlpacaIexTicks,
    Tick,
    TickSourceError,
    YahooTicks,
    tick_sources,
)


class Socket:
    """Replays messages, then behaves as a quiet connection."""

    def __init__(self, *messages: str) -> None:
        self.messages = list(messages)
        self.sent: list[dict] = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def send(self, text: str) -> None:
        self.sent.append(json.loads(text))

    def recv(self, timeout: float | None = None) -> str:
        if self.messages:
            return self.messages.pop(0)
        raise TimeoutError


def alpaca_settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=tmp_path,
        alpaca_key_id=SecretStr("test-id"),
        alpaca_secret_key=SecretStr("test-secret"),
    )


def yahoo_message(symbol: str, price: float, at_ms: int, volume: int) -> str:
    from yfinance.pricing_pb2 import PricingData

    data = PricingData(id=symbol, price=price, time=at_ms, day_volume=volume)
    return json.dumps(
        {"type": "pricing", "message": base64.b64encode(data.SerializeToString()).decode()}
    )


def hub_of(*sources, market=SessionState.OPEN, max_symbols=30) -> TickHub:
    return TickHub(lambda: list(sources), max_symbols=max_symbols, market=lambda: market)


def eventually(check, seconds: float = 3.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


def test_yahoo_prices_lose_their_float32_tail():
    (tick,) = YahooTicks().parse(yahoo_message("AAPL", 342.52, 1_798_055_530_000, 10_045_657))
    assert tick == Tick("AAPL", 342.52, 1_798_055_530.0, "yahoo", 10_045_657)


@pytest.mark.parametrize("raw", ["", "not json", "{}", '{"message": "!!"}', "[]", "null"])
def test_a_yahoo_frame_that_is_not_a_price_is_skipped(raw):
    assert list(YahooTicks().parse(raw)) == []


def test_iex_keeps_sub_second_time_and_ignores_everything_but_trades(tmp_path):
    raw = json.dumps(
        [
            {"T": "t", "S": "QQQ", "p": 674.62, "t": "2026-12-23T19:50:51.250000123Z"},
            {"T": "c", "S": "QQQ", "cp": 1.0},
        ]
    )
    (tick,) = AlpacaIexTicks(alpaca_settings(tmp_path)).parse(raw)
    assert (tick.symbol, tick.price, tick.day_volume) == ("QQQ", 674.62, None)
    assert tick.at == pytest.approx(1_798_055_451.25, abs=1e-3)


def test_iex_signs_in_before_it_subscribes(tmp_path):
    socket = Socket('[{"T":"success"}]', '[{"T":"success","msg":"authenticated"}]')
    stop = threading.Event()
    source = AlpacaIexTicks(alpaca_settings(tmp_path), connect=lambda *_a, **_k: socket)

    def wanted():
        if len(socket.sent) == 2:
            stop.set()
        return frozenset({"QQQ"})

    source.run(wanted, lambda _tick: None, stop)
    assert [row["action"] for row in socket.sent] == ["auth", "subscribe"]


def test_a_refused_sign_in_reports_the_code_and_never_the_keys(tmp_path):
    socket = Socket("[]", '[{"T":"error","code":406,"msg":"connection limit exceeded"}]')
    source = AlpacaIexTicks(alpaca_settings(tmp_path), connect=lambda *_a, **_k: socket)
    with pytest.raises(TickSourceError) as caught:
        source.run(lambda: frozenset({"QQQ"}), lambda _tick: None, threading.Event())
    assert "406" in str(caught.value)
    assert "test-secret" not in str(caught.value)


def test_iex_is_only_used_when_its_keys_are_set(tmp_path):
    bare = Settings(_env_file=None, data_dir=tmp_path)
    assert [source.name for source in tick_sources(bare)] == ["yahoo"]
    assert [s.name for s in tick_sources(alpaca_settings(tmp_path))] == ["yahoo", "iex"]


def test_an_older_trade_never_replaces_a_newer_one():
    hub = hub_of()
    sub = hub.subscribe(["QQQ"])
    hub.accept(Tick("QQQ", 101.0, at=10.5, source="iex"))
    hub.accept(Tick("QQQ", 100.0, at=9.0, source="yahoo"))
    hub.accept(Tick("QQQ", 102.0, at=11.0, source="yahoo"))
    assert [tick.price for tick in sub.take(0)] == [101.0, 102.0]


def test_a_browser_gets_only_its_own_symbols_and_the_last_known_price():
    hub = hub_of()
    first = hub.subscribe(["QQQ", "SPY"])
    hub.accept(Tick("SPY", 700.0, at=1.0, source="iex"))
    second = hub.subscribe(["spy"])
    hub.accept(Tick("QQQ", 600.0, at=2.0, source="iex"))
    assert [t.symbol for t in first.take(0)] == ["SPY", "QQQ"]
    assert [t.symbol for t in second.take(0)] == ["SPY"]


def test_the_ceiling_counts_symbols_across_browsers_once():
    hub = hub_of(max_symbols=2)
    hub.subscribe(["QQQ", "SPY"])
    hub.subscribe(["SPY"])
    with pytest.raises(ValueError, match="3 symbols"):
        hub.subscribe(["AAPL"])


def test_a_tab_that_stops_reading_keeps_the_newest_trades():
    sub = TickSubscription(frozenset({"QQQ"}))
    for index in range(MAX_PENDING + 5):
        sub.offer(Tick("QQQ", 1.0 + index, at=index, source="iex"))
    taken = sub.take(0)
    assert len(taken) == MAX_PENDING
    assert taken[-1].at == MAX_PENDING + 4


class Counting:
    """A source that records connections and can fail the first few."""

    name = "counting"

    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.runs = 0

    def run(self, wanted, emit, stop):
        self.runs += 1
        if self.runs <= self.failures:
            raise ConnectionError
        emit(Tick("QQQ", 5.0, at=time.time(), source=self.name))
        while not stop.is_set():
            time.sleep(0.01)


def test_nothing_connects_while_the_market_is_closed():
    source = Counting()
    hub = hub_of(source, market=SessionState.CLOSED)
    hub.subscribe(["QQQ"])
    time.sleep(0.1)
    hub.stop()
    assert source.runs == 0


def test_a_dropped_feed_is_reconnected(monkeypatch):
    monkeypatch.setattr("optscan.live.ticker.BACKOFF_SECONDS", (0.01, 0.02))
    source = Counting(failures=2)
    hub = hub_of(source)
    sub = hub.subscribe(["QQQ"])
    ticks = sub.take(3.0)
    hub.stop()
    assert source.runs == 3
    assert ticks[0].price == 5.0


def test_the_sockets_close_after_the_last_browser_leaves(monkeypatch):
    monkeypatch.setattr("optscan.live.ticker.LINGER_SECONDS", 0.05)
    source = Counting()
    done = threading.Event()
    inner = source.run

    def run(wanted, emit, stop):
        inner(wanted, emit, stop)
        done.set()

    source.run = run
    hub = hub_of(source)
    sub = hub.subscribe(["QQQ"])
    assert eventually(lambda: source.runs == 1)
    assert not done.is_set()
    hub.release(sub)
    assert done.wait(3.0)
    hub.stop()


class Request:
    def __init__(self, checks: int) -> None:
        self.checks = checks

    async def is_disconnected(self) -> bool:
        self.checks -= 1
        return self.checks < 0


def test_the_stream_sends_trades_and_lets_go_when_the_tab_closes():
    hub = hub_of()
    sub = hub.subscribe(["QQQ"])
    hub.accept(Tick("QQQ", 674.62, at=12.5, source="iex"))

    async def collect() -> list[str]:
        async with aclosing(_tick_events(Request(1), hub, sub)) as events:
            return [frame async for frame in events]

    hello, ticks = asyncio.run(collect())
    assert hello.startswith("event: hello")
    body = json.loads(ticks.split("data: ")[1])
    assert body == {"session": "open", "ticks": [["QQQ", 674.62, 12.5, None, "iex"]]}
    hub.accept(Tick("QQQ", 1.0, at=13.0, source="iex"))
    assert sub.take(0) == []


def test_the_route_says_why_it_will_not_open(tmp_path):
    clear_caches()
    off = Settings(_env_file=None, data_dir=tmp_path, tick_stream_enabled=False)
    assert TestClient(create_app(off)).get("/api/live/ticks?symbols=QQQ").status_code == 409
    small = Settings(_env_file=None, data_dir=tmp_path, tick_max_symbols=1)
    reply = TestClient(create_app(small)).get("/api/live/ticks?symbols=QQQ,SPY")
    assert reply.status_code == 429
    assert "2 symbols" in reply.json()["detail"]
    clear_caches()
