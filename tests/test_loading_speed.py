"""What is kept between requests, and what makes it be read again."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from optscan.api import deps
from optscan.models import PriceBar
from optscan.providers.errors import ProviderError
from optscan.storage import db

START = datetime(2026, 12, 23, 20, 0, tzinfo=UTC)


def bar(minute: int, close: float, volume: int | None = 100, source: str = "alpaca") -> PriceBar:
    return PriceBar(
        symbol="QQQ",
        ts=START + timedelta(minutes=minute),
        open=close,
        high=close + 1,
        low=close - 1,
        close=close,
        volume=volume,
        fetched_at=START,
        source=source,
    )


def yahoo(minute: int, close: float, volume: int | None = 90) -> PriceBar:
    return bar(minute, close, volume, "yfinance")


def test_the_withheld_minutes_come_from_the_second_vendor() -> None:
    held = [bar(0, 10), bar(1, 11), bar(9, 15, None)]
    out = deps.splice_tail(held, [yahoo(0, 10), yahoo(1, 11.5, 200), yahoo(2, 12), yahoo(9, 14)])
    assert [item.close for item in out] == [10, 11.5, 12, 14]
    # The edge bar can end part way through its minute, so the fuller count wins.
    assert out[1].volume == 200
    assert out[0] is held[0]


def test_a_newer_stopgap_bar_survives_and_an_empty_answer_changes_nothing() -> None:
    held = [bar(0, 10), bar(5, 15, None)]
    assert [b.close for b in deps.splice_tail(held, [yahoo(1, 11)])] == [10, 11, 15]
    assert deps.splice_tail(held, []) is held


class Vendor:
    def __init__(self, name: str, answer: object) -> None:
        self.name = name
        self.answer = answer
        self.calls = 0

    def get_intraday_bars(self, *args: object, **kwargs: object) -> list[PriceBar]:
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_losing_the_second_vendor_costs_only_the_tail() -> None:
    first, second = Vendor("alpaca", [bar(0, 10)]), Vendor("yfinance", ProviderError("down"))
    bars, errors = deps._intraday_with_tail([first, second], "QQQ", "1Min", 1, None)
    assert [item.close for item in bars] == [10]
    assert errors == []


def test_a_finished_day_asks_one_vendor() -> None:
    first, second = Vendor("alpaca", [bar(0, 10)]), Vendor("yfinance", [])
    deps._intraday_with_tail([first, second], "QQQ", "1Min", 1, date(2020, 1, 2))
    assert second.calls == 0


def test_the_database_stamp_moves_with_a_write(tmp_path) -> None:
    path = tmp_path / "x.sqlite"
    with db.session(path) as conn:
        db.add_symbol(conn, "QQQ")
    before = db.stamp(path)
    with db.session(path) as conn:
        db.list_watchlist(conn)
    assert db.stamp(path) == before
    with db.session(path) as conn:
        db.add_symbol(conn, "SPY")
        conn.commit()
        assert db.stamp(path) != before


@pytest.mark.parametrize("held", [None, 138.0])
def test_a_day_with_no_open_yet_draws_no_candle(held, monkeypatch, tmp_path) -> None:
    from optscan.config import Settings
    from optscan.models import LiveQuote

    quote = LiveQuote(
        symbol="TJX",
        last=138.6,
        day_open=held,
        day_high=139.0,
        day_low=137.5,
        session_date=date(2026, 12, 23),
        as_of=START,
        feed="iex",
        fetched_at=START,
        source="alpaca",
    )
    monkeypatch.setattr(deps, "live_quotes", lambda *_: ({"TJX": quote}, None))
    deps.clear_live_caches()
    forming = deps._forming_bar(Settings(data_dir=tmp_path), "TJX", date(2026, 12, 22))
    assert (forming is None) is (held is None)


def test_a_bar_stored_before_the_close_is_replaced_and_a_finished_one_is_not(tmp_path) -> None:
    from optscan.models.vendor import VendorDailyBar
    from optscan.storage.vendor import import_daily_bars

    def day(session: date, close: float) -> VendorDailyBar:
        return VendorDailyBar(
            source="alpaca",
            symbol="NVDA",
            session_date=session,
            open=130,
            high=150,
            low=100,
            close=close,
            volume=1,
        )

    early, late = date(2026, 12, 14), date(2026, 12, 15)
    with db.session(tmp_path / "x.sqlite") as conn:
        import_daily_bars(conn, [day(early, 126.05), day(late, 119.0)])
        conn.execute(
            "UPDATE vendor_daily SET imported_at = '2026-12-14T20:05:00+00:00' "
            "WHERE session_date = '2026-12-14'"
        )
        report = import_daily_bars(conn, [day(early, 123.62), day(late, 118.0)])
        closes = [r["close"] for r in conn.execute("SELECT close FROM vendor_daily ORDER BY id")]
    assert closes == [123.62, 119.0]
    assert (report.rows_corrected, report.rows_conflicting) == (1, 1)


def test_the_day_so_far_is_never_a_finished_session() -> None:
    from optscan.market_calendar import session_finished

    # Christmas Eve closes at 13:00 New York.
    assert not session_finished(date(2026, 12, 24), datetime(2026, 12, 24, 17, 59, tzinfo=UTC))
    assert session_finished(date(2026, 12, 24), datetime(2026, 12, 24, 18, 0, tzinfo=UTC))
    assert not session_finished(date(2026, 12, 23), datetime(2026, 12, 23, 20, 45, tzinfo=UTC))


def test_the_fast_gamma_sweep_matches_the_one_contract_at_a_time_answer() -> None:
    from optscan.analytics.gex import OiRow, _totals, total_gex_at
    from optscan.models import Right

    rows = [
        OiRow(strike=600 + 5 * n, right=side, open_interest=n * 37 % 400, iv=iv, years=years)
        for n, iv in enumerate([0.18, 0.22, None, 0.31, 0.12, 0.45, 0.2, 0.27])
        for side, years in ((Right.CALL, 0.02), (Right.PUT, 0.1), (Right.PUT, 0.0))
    ]
    prices = [560.0, 600.0, 612.5, 640.0]
    slow = [total_gex_at(rows, price, 0.043) for price in prices]
    assert _totals(rows, prices, 0.043, 100) == pytest.approx(slow, rel=1e-9)
    nobody = [OiRow(strike=600, right=Right.CALL, open_interest=0, iv=0.2, years=0.1)]
    assert _totals(nobody, prices, 0.043, 100) == [None] * 4


def test_an_answer_is_rebuilt_only_when_its_stamp_moves() -> None:
    deps.clear_caches()
    built = []

    def ask(stamp):
        return deps.remembered("test", stamp, lambda: built.append(stamp) or stamp)

    assert [ask(1), ask(1), ask(2), ask(2)] == [1, 1, 2, 2]
    assert built == [1, 2]
    deps.clear_live_caches()
    assert ask(2) == 2
    assert built == [1, 2, 2]


@pytest.mark.parametrize(("state", "solved"), [("open", []), ("post", ["QQQ"])])
def test_pins_are_never_solved_ahead_of_time_in_market_hours(
    monkeypatch, tmp_path, state, solved
) -> None:
    from optscan.config import Settings
    from optscan.market_calendar import SessionState

    settings = Settings(_env_file=None, data_dir=tmp_path)
    asked = []
    monkeypatch.setattr(deps, "session_state", lambda *_: SessionState(state))
    monkeypatch.setattr(deps, "CAPTURE_WINDOW", (deps.time(0), deps.time(0)))
    monkeypatch.setattr(deps.db, "list_watchlist", lambda _: ["QQQ"])
    monkeypatch.setattr(deps, "solved_symbol", lambda symbol, *_, **__: asked.append(symbol))
    deps.warm_pinned(settings)
    assert asked == solved
