"""Today's daily bar: appended when history lacks it, refreshed when it is already there."""

from __future__ import annotations

from datetime import UTC, date, datetime, time

import pytest

from optscan.api import deps
from optscan.config import Settings
from optscan.market_calendar import SessionState
from optscan.models import LiveQuote, PriceBar

TODAY = date(2026, 12, 23)


def daily(day: date, close: float) -> PriceBar:
    moment = datetime.combine(day, time(), tzinfo=UTC)
    return PriceBar(
        symbol="TJX",
        ts=moment,
        open=138.0,
        high=139.0,
        low=137.5,
        close=close,
        volume=1000,
        fetched_at=moment,
        source="alpaca",
    )


@pytest.fixture
def last_bar(monkeypatch, tmp_path):
    def build(bars: list[PriceBar], state: SessionState) -> list[PriceBar]:
        quote = LiveQuote(
            symbol="TJX",
            last=138.6,
            day_open=138.3,
            day_high=138.8,
            day_low=137.3,
            volume=1500,
            as_of=datetime(2026, 12, 23, 20, 7, tzinfo=UTC),
            session_date=TODAY,
            fetched_at=datetime(2026, 12, 23, 20, 7, tzinfo=UTC),
            feed="iex",
            source="alpaca",
        )
        monkeypatch.setattr(deps, "live_quotes", lambda *_: ({"TJX": quote}, None))
        monkeypatch.setattr(deps, "session_state", lambda *_: state)
        settings = Settings(_env_file=None, data_dir=tmp_path)
        out, _note = deps._with_forming_bar((bars, None), "TJX", "1Day", settings)
        return out

    return build


def test_a_missing_session_is_added(last_bar):
    out = last_bar([daily(date(2026, 12, 22), 138.1)], SessionState.OPEN)
    assert [bar.close for bar in out] == [138.1, 138.6]


def test_a_bar_already_held_for_today_moves_with_the_quote(last_bar):
    (bar,) = last_bar([daily(TODAY, 138.405)], SessionState.OPEN)
    assert (bar.open, bar.high, bar.low, bar.close, bar.volume) == (
        138.0,
        139.0,
        137.3,
        138.6,
        1500,
    )
    assert bar.fetched_at == datetime(2026, 12, 23, 20, 7, tzinfo=UTC)


def test_a_finished_session_keeps_its_official_bar(last_bar):
    held = daily(TODAY, 138.405)
    assert last_bar([held], SessionState.POST) == [held]
