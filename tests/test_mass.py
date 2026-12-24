"""The sweep engine against loops written the slow, obvious way."""

from __future__ import annotations

import numpy as np
import pytest

from optscan.analytics import mass

SESSIONS, NAMES = 420, 25


def _market(seed: int = 1, drift: float = 0.0) -> mass.Market:
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(drift, 0.02, (SESSIONS, NAMES)), axis=0))
    open_ = close * (1 + rng.normal(0, 0.005, close.shape))
    high = np.maximum(open_, close) * 1.01
    low = np.minimum(open_, close) * 0.99
    volume = rng.uniform(1e5, 1e6, close.shape)
    # One name listed late, with a hole in its history.
    for table in (open_, high, low, close, volume):
        table[:90, 0] = np.nan
        table[200:204, 3] = np.nan
    days = np.datetime64("2020-01-01") + np.arange(SESSIONS)
    parts = [x.astype(np.float32) for x in (open_, high, low, close, volume)]
    return mass.Market(days, tuple(f"S{i}" for i in range(NAMES)), *parts)


def _mask(seed: int = 5, share: float = 0.05) -> np.ndarray:
    return np.random.default_rng(seed).random((SESSIONS, NAMES)) < share


class TestEveryShiftAtOnce:
    @pytest.mark.parametrize("horizon", [1, 5, 21])
    @pytest.mark.parametrize("shift", [0, 1, 37, 300])
    def test_the_transform_matches_moving_the_entries_by_hand(self, horizon, shift) -> None:
        market, mask = _market(), _mask()
        line, count = mass.Scorer(market, (horizon,)).shifts(mask)
        table = mass.forward(market, horizon)
        found = [
            table[(day + shift) % SESSIONS, name]
            for day, name in zip(*np.nonzero(mask), strict=True)
        ]
        found = [value for value in found if np.isfinite(value)]
        assert count[0, shift] == len(found)
        assert line[0, shift] == pytest.approx(np.mean(found), abs=1e-6)

    def test_a_trade_opens_the_session_after_its_signal(self) -> None:
        market = _market()
        table = mass.forward(market, 3)
        expected = market.open[14, 5] / market.open[11, 5] - 1
        assert table[10, 5] == pytest.approx(expected)
        assert np.isnan(table[-3:]).all()


class TestJudging:
    def _score(self, market, mask):
        window = mass.Window.over(market, 0, SESSIONS, (5,))
        return mass.score(iter([mass.Entry("it", mask)]), [window])[0]

    def test_a_real_edge_stands_out_and_noise_does_not(self) -> None:
        market = _market()
        ahead = mass.forward(market, 5)
        knows = np.nan_to_num(ahead, nan=-1) > np.nanpercentile(ahead, 90)
        assert self._score(market, knows).z[0] > 8
        assert abs(self._score(market, _mask()).z[0]) < 4

    def test_a_rising_market_is_not_an_edge(self) -> None:
        """Everything goes up here, so any rule makes money and none has timing."""
        table = self._score(_market(drift=0.003), _mask())
        assert table.mean[0] > 0.01
        assert table.null[0] == pytest.approx(table.mean[0], abs=0.01)

    def test_one_long_episode_is_not_a_sample(self) -> None:
        """Hundreds of trades, all inside one stretch: two crashes topped the first sweep."""
        mask = np.zeros((SESSIONS, NAMES), dtype=bool)
        mask[200:230] = True
        assert np.isnan(self._score(_market(), mask).z[0])

    def test_the_best_of_many_needs_more_than_one_would(self) -> None:
        market = _market()
        window = mass.Window.over(market, 0, SESSIONS, (5,))
        many = (mass.Entry(str(i), _mask(i)) for i in range(120))
        table = mass.score(many, [window])[0]
        assert mass.family_bar(table) > 2.2
        assert (np.abs(table.z) > mass.family_bar(table)).mean() < 0.05


class TestAccounts:
    def test_matches_a_day_by_day_loop(self) -> None:
        market, mask, hold = _market(), _mask(share=0.02), 4
        costs = np.full(NAMES, 0.002, dtype=np.float32)
        result = mass.account(market, mask, hold, costs=costs)
        worth = 1.0
        for day in range(SESSIONS):
            open_now = np.zeros(NAMES)
            for age in range(1, hold + 1):
                if day - age >= 0:
                    open_now += mask[day - age]
            if day + 1 < SESSIONS:
                move = market.open[day + 1] / market.open[day] - 1
            else:
                move = np.zeros(NAMES)
            open_now = open_now * np.isfinite(move)
            weight = open_now / max(open_now.sum(), 1)
            worth *= 1 + (weight * np.nan_to_num(move)).sum()
        free = mass.account(market, mask, hold)
        assert free.annual == pytest.approx(worth ** (252 / SESSIONS) - 1, abs=1e-4)
        assert result.annual < free.annual

    def test_short_is_the_mirror(self) -> None:
        market, mask = _market(drift=0.002), _mask()
        assert mass.account(market, mask, 5).annual > 0
        assert mass.account(market, mask, 5, short=True).annual < 0


class TestFeatures:
    def test_nothing_sees_the_future(self) -> None:
        """Every feature on a truncated history equals the same row of the full one."""
        market = _market()
        whole = mass.features(market)
        early = mass.features(market.between(0, 330))
        for name, values in early.items():
            np.testing.assert_allclose(values[329], whole[name][329], rtol=2e-3, err_msg=name)

    def test_the_adjusted_price_is_not_a_feature(self) -> None:
        """A later ten for one split makes a name look cheap all along."""
        assert "price" not in mass.features(_market())

    def test_rolling_extremes_end_today(self) -> None:
        close = _market().close
        got = mass.rolling_extreme(close, 20, highest=True)
        assert got[100, 7] == pytest.approx(close[81:101, 7].max())

    def test_a_reorganisation_is_cut_out(self) -> None:
        market = _market()
        for table in (market.open, market.high, market.low, market.close):
            table[300:, 9] *= 18
        cleaned = mass.unbroken(market)
        assert np.isnan(cleaned.close[300:, 9]).all()
        assert np.isfinite(cleaned.close[:300, 9]).all()


def test_carry_is_one_for_the_same_order_and_ignores_the_unscored() -> None:
    first = np.array([1.0, 2.0, 3.0, np.nan])
    assert mass.rank_carry(first, first * 9) == pytest.approx(1.0)
    assert mass.rank_carry(first, -first) == pytest.approx(-1.0)
