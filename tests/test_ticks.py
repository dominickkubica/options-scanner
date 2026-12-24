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
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from optscan.api import deps
from optscan.api.app import create_app
from optscan.api.deps import clear_caches
from optscan.api.routers.live import _tick_events
from optscan.config import Settings
from optscan.live.ticker import LATE_SECONDS, MAX_PENDING, TickHub, TickSubscription
from optscan.market_calendar import SessionState
from optscan.models import LiveQuote
from optscan.providers import tick_sources as tick_sources_module
from optscan.providers.errors import ProviderUnavailable
from optscan.providers.tick_sources import (
    AlpacaIexTicks,
    IndexPrices,
    OkxMarks,
    PerpMids,
    QuotePoll,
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
    assert [source.name for source in tick_sources(bare)] == [
        "yahoo",
        "yahoo quote",
        "index",
        "hyperliquid",
        "okx",
    ]
    assert [s.name for s in tick_sources(alpaca_settings(tmp_path))] == [
        "yahoo",
        "iex",
        "yahoo quote",
        "index",
        "hyperliquid",
        "okx",
    ]


def test_an_older_trade_never_replaces_a_newer_one():
    hub = hub_of()
    sub = hub.subscribe(["QQQ"])
    hub.accept(Tick("QQQ", 101.0, at=10.5, source="iex"))
    hub.accept(Tick("QQQ", 100.0, at=9.0, source="yahoo"))
    hub.accept(Tick("QQQ", 102.0, at=11.0, source="yahoo"))
    # Sent for the candle it belongs to, and marked so that nothing takes it for the price.
    assert [(tick.price, tick.late) for tick in sub.take(0)] == [
        (101.0, False),
        (100.0, True),
        (102.0, False),
    ]
    hub.accept(Tick("QQQ", 100.0, at=10.0, source="yahoo"))
    assert hub.subscribe(["QQQ"]).take(0)[0].price == 102.0


def test_a_trade_too_late_for_any_candle_is_dropped():
    hub = hub_of()
    sub = hub.subscribe(["QQQ"])
    hub.accept(Tick("QQQ", 101.0, at=100.0, source="iex"))
    hub.accept(Tick("QQQ", 90.0, at=100.0 - LATE_SECONDS - 1, source="yahoo quote"))
    assert [tick.price for tick in sub.take(0)] == [101.0]


def test_the_tape_is_in_order_and_forgets_what_is_old():
    hub = hub_of()
    now = time.time()
    for at, price in ((now - 5000, 1.0), (now - 9, 3.0), (now - 10, 2.0), (now - 1, 4.0)):
        hub.accept(Tick("QQQ", price, at=at, source="iex"))
    assert [price for _, price in hub.tape("QQQ")] == [2.0, 3.0, 4.0]
    assert hub.tape("SPY") == []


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
    estimates = False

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


def test_a_socket_that_goes_silent_in_market_hours_is_replaced(monkeypatch):
    monkeypatch.setattr(tick_sources_module, "trading", lambda: True)
    feed = YahooTicks(lambda *_, **__: Socket())
    feed.silent_after = 0.0
    with pytest.raises(TickSourceError, match="nothing received"):
        feed.run(lambda: frozenset({"QQQ"}), lambda _: None, threading.Event())


def test_a_quiet_evening_is_not_a_dead_socket(monkeypatch):
    stop = threading.Event()
    asked = []
    monkeypatch.setattr(tick_sources_module, "trading", lambda: asked.append(stop.set()) or False)
    feed = YahooTicks(lambda *_, **__: Socket())
    feed.silent_after = 0.0
    feed.run(lambda: frozenset({"QQQ"}), lambda _: None, stop)
    assert asked


def test_only_symbols_no_feed_has_mentioned_are_quiet():
    hub = TickHub(lambda: [], max_symbols=5, market=lambda: SessionState.OPEN)
    hub.subscribe(["QQQ", "TJX"])
    hub.accept(Tick("QQQ", 1.0, 1.0, "iex"))
    assert hub.quiet(60) == {"TJX"}
    assert hub.quiet(0) == {"QQQ", "TJX"}
    hub.stop()


def test_the_backstop_reports_a_trade_once(monkeypatch):
    monkeypatch.setattr(tick_sources_module, "POLL_SECONDS", 0.0)
    now = datetime(2026, 12, 23, 22, 0, tzinfo=UTC)
    answers = [678.5, 678.5, 678.7]
    stop, out = threading.Event(), []

    def quotes(symbols):
        price = answers.pop(0)
        if not answers:
            stop.set()
        return {
            "QQQ": LiveQuote(
                symbol="QQQ",
                last=677.26,
                extended=price,
                extended_at=now,
                as_of=now,
                fetched_at=now,
                source="yfinance",
            )
        }

    QuotePoll(quotes).run(lambda: frozenset({"QQQ"}), out.append, stop)
    assert [tick.price for tick in out] == [678.5, 678.7]


def test_an_estimate_borrows_the_move_and_never_becomes_the_price():
    hub = TickHub(lambda: [], max_symbols=5, market=lambda: SessionState.POST)
    tab = hub.subscribe(["QQQ"])
    now = time.time()
    hub.estimate(Tick("QQQ", 27900.0, now, "hyperliquid"))
    assert tab.take(0) == []  # nothing real to anchor on yet
    hub.accept(Tick("QQQ", 678.0, now, "yahoo"))
    hub.estimate(Tick("QQQ", 27927.9, now, "hyperliquid"))
    trade, guess = tab.take(0)
    assert (trade.price, trade.source) == (678.0, "yahoo")
    assert (guess.price, guess.source) == (pytest.approx(678.678), "estimate hyperliquid")
    late = hub.subscribe(["QQQ"])
    assert [tick.price for tick in late.take(0)] == [678.0]
    hub.stop()


def test_a_contract_that_only_shares_the_ticker_is_not_followed():
    hub = TickHub(lambda: [], max_symbols=5, market=lambda: SessionState.POST)
    tab = hub.subscribe(["BB"])
    now = time.time()
    hub.estimate(Tick("BB", 9.0, now, "hyperliquid"))
    hub.accept(Tick("BB", 4.0, now, "yahoo"))
    hub.estimate(Tick("BB", 9.1, now, "hyperliquid"))
    assert [tick.source for tick in tab.take(0)] == ["yahoo"]
    hub.stop()


def test_contracts_are_matched_by_what_they_track():
    feed = PerpMids(lambda *_, **__: Socket(), lambda: frozenset({"XYZ100", "NVDA", "CL"}))
    feed.greet(None)
    assert feed.contract("QQQ") == "xyz:XYZ100"
    assert feed.contract("NVDA") == "xyz:NVDA"
    assert feed.contract("CL") is None  # crude oil there, Colgate here
    assert feed.contract("TJX") is None
    book = {"coin": "xyz:XYZ100", "time": 5000, "bbo": [{"px": "10"}, {"px": "12"}]}
    raw = json.dumps({"channel": "bbo", "data": book})
    assert list(feed.parse(raw)) == [Tick("QQQ", 11.0, 5.0, "hyperliquid")]


def test_a_trade_is_paired_with_the_price_that_was_true_when_it_happened():
    hub = TickHub(lambda: [], max_symbols=5, market=lambda: SessionState.OPEN)
    tab = hub.subscribe(["QQQ"])
    now = time.time()
    for back, level in ((3, 1000.0), (2, 1010.0), (1, 1020.0)):
        hub.estimate(Tick("QQQ", level, now - back, "index"))
    hub.accept(Tick("QQQ", 600.0, now - 2, "yahoo"))
    hub.estimate(Tick("QQQ", 1020.0, now, "index"))
    assert tab.take(0)[-1].price == pytest.approx(600 * 1020 / 1010, abs=1e-3)
    hub.stop()


def test_the_second_venue_speaks_only_when_the_first_is_silent(monkeypatch):
    hub = TickHub(lambda: [], max_symbols=5, market=lambda: SessionState.POST)
    tab = hub.subscribe(["NVDA"])
    now = time.time()
    for source in ("hyperliquid", "okx"):
        hub.estimate(Tick("NVDA", 141.0, now, source))
    hub.accept(Tick("NVDA", 141.0, now, "yahoo"))
    tab.take(0)
    hub.estimate(Tick("NVDA", 141.5, now, "okx"))
    assert tab.take(0) == []
    monkeypatch.setattr("optscan.live.ticker.TAKEOVER_SECONDS", 0.0)
    hub.estimate(Tick("NVDA", 141.5, now, "okx"))
    assert [tick.source for tick in tab.take(0)] == ["estimate okx"]
    hub.stop()


def test_a_late_index_price_is_dropped(monkeypatch):
    monkeypatch.setattr(tick_sources_module, "trading", lambda: True)
    now = int(time.time())
    bars = [
        {"timestamp": now - 6, "close": "1", "tickCount": 1},
        {"timestamp": now - 1, "close": "2", "tickCount": 1},
        {"timestamp": now, "close": "2", "tickCount": 0},
    ]
    stop, out = threading.Event(), []

    class Reply:
        def raise_for_status(self):
            stop.set()

        def json(self):
            return {"series": [{"asset": {"symbol": "usa100"}, "candles": bars}]}

    feed = IndexPrices(lambda *_, **__: Reply())
    feed.EVERY_SECONDS = 0.0
    feed.run(lambda: frozenset({"QQQ", "NVDA"}), out.append, stop)
    assert out == [Tick("QQQ", 2.0, now - 1, "index")]


def test_okx_follows_only_what_it_lists_once_a_second():
    feed = OkxMarks(lambda *_, **__: Socket(), lambda: frozenset({"IWM-USDT-SWAP"}))
    feed.greet(None)
    sent = []
    socket = type("S", (), {"send": lambda _, text: sent.append(json.loads(text))})()
    feed.follow(socket, ["IWM", "TJX"], [])
    assert [arg["instId"] for frame in sent for arg in frame["args"]] == ["IWM-USDT-SWAP"]

    def push(ts):
        row = {"instId": "IWM-USDT-SWAP", "markPx": "267.35", "ts": str(ts)}
        return list(feed.parse(json.dumps({"data": [row]})))

    assert push(5000) == [Tick("IWM", 267.35, 5.0, "okx")]
    assert push(5200) == []
    assert len(push(6000)) == 1


def test_an_older_trade_anchors_only_where_the_price_at_the_time_is_known():
    now = time.time()
    for first_mid, expected in ((now - 90, 1), (now - 20, 0)):
        hub = TickHub(lambda: [], max_symbols=5, market=lambda: SessionState.POST)
        tab = hub.subscribe(["IWM"])
        hub.estimate(Tick("IWM", 267.0, first_mid, "okx"))
        hub.accept(Tick("IWM", 267.1, now - 60, "yahoo quote"))
        tab.take(0)
        hub.estimate(Tick("IWM", 267.5, now, "okx"))
        assert len(tab.take(0)) == expected
        hub.stop()


def test_the_tape_route_lays_live_trades_over_the_exchange_record(tmp_path, monkeypatch):
    clear_caches()
    now = time.time()
    asked = []

    def record(settings, symbol, since):
        asked.append(symbol)
        return [(now - 30, 10.0), (now - 20, 11.0)]

    monkeypatch.setattr(deps, "get_recent_trades", record)
    settings = alpaca_settings(tmp_path)
    deps.tick_hub(settings).accept(Tick("QQQ", 12.0, at=now - 25, source="yahoo"))
    client = TestClient(create_app(settings))
    body = client.get("/api/live/tape?symbol=qqq").json()
    assert [price for _, price in body["trades"]] == [10.0, 12.0, 11.0]
    assert body["note"] is None
    client.get("/api/live/tape?symbol=QQQ")
    assert asked == ["QQQ"]
    clear_caches()


def test_the_tape_without_its_vendor_still_answers_and_says_so(tmp_path, monkeypatch):
    clear_caches()

    def refuse(settings, symbol, since):
        raise ProviderUnavailable("down")

    monkeypatch.setattr(deps, "get_recent_trades", refuse)
    client = TestClient(create_app(alpaca_settings(tmp_path)))
    body = client.get("/api/live/tape?symbol=QQQ").json()
    assert body["trades"] == []
    assert "could not be loaded" in body["note"]
    clear_caches()


def test_older_trades_come_from_the_record_alone_and_are_asked_for_once(tmp_path, monkeypatch):
    clear_caches()
    asked = []

    def record(settings, symbol, before):
        asked.append(symbol)
        return [(1000.0, 10.0)], True

    monkeypatch.setattr(deps, "get_trades_before", record)
    client = TestClient(create_app(alpaca_settings(tmp_path)))
    url = "/api/live/tape?symbol=QQQ&before=2026-09-04T14:00:00Z"
    body = client.get(url).json()
    assert body["trades"] == [[1000.0, 10.0]]
    assert body["more"] is True
    client.get(url)
    assert asked == ["QQQ"]
    clear_caches()


def test_older_candles_can_be_asked_for_again_after_a_failure(tmp_path, monkeypatch):
    clear_caches()
    asked = []

    def refuse(settings, symbol, interval, before):
        asked.append(interval)
        raise ProviderUnavailable("down")

    monkeypatch.setattr(deps, "get_bars_before", refuse)
    client = TestClient(create_app(alpaca_settings(tmp_path)))
    url = "/api/symbols/QQQ/history?interval=1Min&before=2026-09-04T14:00:00Z"
    for _ in range(2):
        body = client.get(url).json()
        assert body["more"] is True
        assert "could not be loaded" in body["note"]
    assert asked == ["1Min", "1Min"]
    clear_caches()
