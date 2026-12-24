"""The paper trading job: what it opens, what it pays, when it closes, and the verdict."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from optscan.analytics import mass
from optscan.analytics.greeks import bsm_price
from optscan.config import Settings
from optscan.jobs import leads, sweep
from optscan.models import PriceBar
from optscan.storage import db, paper
from optscan.storage.paper import PaperTrade

DAY = date(2026, 12, 28)
RATE = 0.04


def _chain(day: date = DAY, spot: float = 100.0, expiry: date | None = None) -> pd.DataFrame:
    """Calls and puts at every dollar, priced at 40% vol, quoted a nickel each side."""
    expiry = expiry or day + timedelta(days=15)
    years = (expiry - day).days / 365
    rows = []
    for strike in range(80, 121):
        for right in ("C", "P"):
            mid = bsm_price(right, spot, strike, years, RATE, 0.4)
            rows.append(
                {
                    "right": right,
                    "strike": float(strike),
                    "expiry": expiry,
                    "bid": max(mid - 0.05, 0.0),
                    "ask": mid + 0.05,
                    "underlying_price": spot,
                }
            )
    return pd.DataFrame(rows)


class TestOpening:
    def test_sells_at_the_bid_and_buys_at_the_ask(self) -> None:
        chain = _chain()
        spread = leads.spread_at(chain, DAY, leads.SPREADS["high-call-spread"], RATE)
        near, far = spread["legs"]
        calls = chain[chain["right"] == "C"].set_index("strike")
        assert (near["quantity"], far["quantity"]) == (-1, 1)
        assert near["strike"] == 100
        # One sigma over fifteen days at 40% is about 8.1%.
        assert far["strike"] in (108, 109)
        expected = calls.loc[far["strike"], "ask"] - calls.loc[100, "bid"]
        assert spread["paid"] == pytest.approx(expected)
        assert spread["risk"] == pytest.approx(far["strike"] - 100 + expected)

    def test_a_bought_spread_risks_what_it_cost(self) -> None:
        spread = leads.spread_at(_chain(), DAY, leads.SPREADS["oversold-call-spread"], RATE)
        assert spread["paid"] > 0
        assert spread["risk"] == spread["paid"]

    def test_refuses_a_chain_too_wide_or_too_short(self) -> None:
        rule = leads.SPREADS["high-call-spread"]
        wide = _chain()
        wide["ask"] += 2
        assert leads.spread_at(wide, DAY, rule, RATE) is None
        assert leads.spread_at(_chain(expiry=DAY + timedelta(days=4)), DAY, rule, RATE) is None


class TestClosing:
    def _sold(self) -> PaperTrade:
        spread = leads.spread_at(_chain(), DAY, leads.SPREADS["high-call-spread"], RATE)
        return PaperTrade(
            "high-call-spread", "X", DAY, spread["expiry"], spread["paid"], spread["risk"],
            spread["legs"],
        )  # fmt: skip

    def test_expiry_below_keeps_the_credit_and_far_above_loses_the_risk(self) -> None:
        trade = self._sold()
        assert leads.worth_at_expiry(trade, 95) == 0
        assert leads._returned(trade, 0) == pytest.approx(-trade.paid / trade.risk)
        assert leads._returned(trade, leads.worth_at_expiry(trade, 150)) == pytest.approx(-1)

    def test_closing_at_once_costs_the_spread_on_both_legs(self) -> None:
        trade = self._sold()
        lost = leads.worth_to_close(trade, _chain()) - trade.paid
        assert lost == pytest.approx(-0.20, abs=1e-6)

    def test_a_leg_with_no_bid_sells_for_nothing(self) -> None:
        spread = leads.spread_at(_chain(), DAY, leads.SPREADS["oversold-call-spread"], RATE)
        trade = PaperTrade("o", "X", DAY, DAY, spread["paid"], spread["risk"], spread["legs"])
        dead = _chain()
        dead["bid"] = np.nan
        dead["ask"] = 0.05
        assert leads.worth_to_close(trade, dead) == pytest.approx(-0.05)

    def test_a_split_is_noticed(self) -> None:
        trade = self._sold()
        assert leads._split_since(trade, 33.0)
        assert not leads._split_since(trade, 120.0)


class _Bitcoin:
    name = "fake"

    def __init__(self, closes: list[float], last: date) -> None:
        first = last - timedelta(days=len(closes) - 1)
        self.bars = [
            PriceBar(
                symbol="BTC-USD",
                ts=datetime.combine(first + timedelta(days=i), datetime.min.time(), UTC),
                open=c, high=c, low=c, close=c, volume=1, source="fake",
                fetched_at=datetime(2027, 1, 16, tzinfo=UTC),
            )
            for i, c in enumerate(closes)
        ]  # fmt: skip

    def get_history(self, symbol: str, days: int) -> list[PriceBar]:
        return self.bars


@pytest.fixture
def world(tmp_path, monkeypatch) -> Settings:
    """Thirty names over 60 sessions, ten of them falling hard on the last but nine."""
    settings = Settings(_env_file=None, data_dir=tmp_path)
    days = pd.bdate_range(end="2027-01-15", periods=60)
    days = days[[leads.session_bounds(d.date()) is not None for d in days]]
    close = np.full((len(days), 30), 100.0, dtype=np.float32)
    drop = len(days) - 9
    close[drop:, :3] = 80.0
    close[drop + 3 :, :3] = 90.0
    market = mass.Market(
        days.to_numpy(), tuple(f"S{i}" for i in range(30)),
        close.copy(), close, close, close, np.ones_like(close),
    )  # fmt: skip
    monkeypatch.setattr(sweep, "load_market", lambda *_: market)
    monkeypatch.setattr(sweep, "fear_line", lambda *_: np.full(len(days), 30.0))
    monkeypatch.setattr(sweep, "spread_costs", lambda *_: np.full(30, 0.01))
    settings.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    return settings


class TestRunning:
    def _trades(self, settings, lead):
        with db.session(settings.sqlite_path) as conn:
            return paper.trades(conn, lead)

    def test_the_fear_lead_opens_and_closes_against_the_average(self, world) -> None:
        market = sweep.load_market()
        drop = len(market.days) - 9
        started = pd.Timestamp(market.days[drop + 1]).date()
        for row in range(drop + 1, len(market.days)):
            today = pd.Timestamp(market.days[row]).date()
            leads.run_leads(world, None, started=started, today=today)
        first = [t for t in self._trades(world, "fear-bounce") if t.opened_on == started]
        assert [t.symbol for t in first] == ["S0", "S1", "S2"]
        assert first[0].result == pytest.approx(90 / 80 - 1 - 0.01, abs=1e-6)
        assert first[0].benchmark == pytest.approx(3 * 0.125 / 30, abs=1e-6)

    def test_running_twice_changes_nothing(self, world) -> None:
        market = sweep.load_market()
        started = pd.Timestamp(market.days[-8]).date()
        today = pd.Timestamp(market.days[-1]).date()
        leads.run_leads(world, None, started=started, today=today)
        before = self._trades(world, None)
        again = leads.run_leads(world, None, started=started, today=today)
        assert before
        assert (again.opened, self._trades(world, None)) == (0, before)

    def test_nothing_is_opened_before_the_start(self, world) -> None:
        market = sweep.load_market()
        today = pd.Timestamp(market.days[-1]).date()
        result = leads.run_leads(world, None, started=today + timedelta(days=1), today=today)
        assert result.opened == 0

    def test_a_week_caught_up_equals_a_week_run_daily(self, world, tmp_path) -> None:
        market = sweep.load_market()
        days = [pd.Timestamp(day).date() for day in market.days[-8:]]
        for today in days:
            leads.run_leads(world, None, started=days[0], today=today)
        other = Settings(_env_file=None, data_dir=tmp_path / "other")
        leads.run_leads(other, None, started=days[0], today=days[-1])
        key = [(t.symbol, t.opened_on, t.closed_on, t.result) for t in self._trades(world, None)]
        assert key == [
            (t.symbol, t.opened_on, t.closed_on, t.result) for t in self._trades(other, None)
        ]

    def test_bitcoin_is_bought_above_its_average_and_sold_below(self, world) -> None:
        market = sweep.load_market()
        started = pd.Timestamp(market.days[-8]).date()
        today = pd.Timestamp(market.days[-1]).date()
        falling = [100.0] * 380 + [110.0] * 17 + [90.0, 85.0, 85.0]
        leads.run_leads(world, _Bitcoin(falling, today), started=started, today=today)
        (trade,) = self._trades(world, "bitcoin-trend")
        assert trade.paid == 110
        assert trade.closed_on == today - timedelta(days=2)
        assert trade.result == pytest.approx(90 * 0.995 / 110 - 1)


class TestVerdict:
    def test_waits_for_enough_weeks_and_then_says_so(self) -> None:
        assert leads._verdict(11, 500, 9.0) == "too early"
        assert leads._verdict(12, 29, 9.0) == "too early"
        assert leads._verdict(12, 30, 2.1) == "passed"
        assert leads._verdict(12, 30, 1.0) == "not shown"
        assert leads._verdict(12, 30, -0.5) == "failed"

    def test_a_busy_week_counts_once(self, world) -> None:
        with db.session(world.sqlite_path) as conn:
            for i in range(40):
                trade = PaperTrade("fear-bounce", f"S{i}", DAY, DAY, 10, 10)
                paper.add(conn, trade)
            for trade in paper.trades(conn):
                paper.close(conn, trade, on=DAY, value=11, result=0.1, benchmark=0.02)
        record = next(r for r in leads.standings(world) if r.key == "fear-bounce")
        assert (record.closed, record.weeks, record.verdict) == (40, 1, "too early")
        assert record.over_benchmark == pytest.approx(0.08)
