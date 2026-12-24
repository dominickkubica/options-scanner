"""One underlying: summary, chain grid, and candles.

All three read the same cached solved snapshot, which is the reason the cache exists.
Opening the underlying detail view fires the summary, the chain, and the history at
once, and without the cache that would solve the same five thousand contracts twice.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import AwareDatetime

from optscan.api.deps import (
    DAILY_INTERVAL,
    DEFAULT_HISTORY_DAYS,
    ProviderFactory,
    ProviderFactoryDep,
    ScreenConfigDep,
    SettingsDep,
    SolvedSymbol,
    older_bars,
    price_history,
    remembered,
    solved_symbol,
)
from optscan.api.schemas import (
    ChainOut,
    HistoryOut,
    NewsItemOut,
    NewsOut,
    SymbolSummaryOut,
)
from optscan.api.views import chain_view, history_view, symbol_summary_view
from optscan.config import Settings
from optscan.logging import get_logger
from optscan.models import NewsItem
from optscan.providers import MarketDataProvider, get_fund_news, get_news_provider
from optscan.providers.errors import NoDataAvailable, ProviderError
from optscan.screener.config import ScreenConfig
from optscan.screener.context import ExpiryAnalysis

log = get_logger("optscan.api.symbols")

router = APIRouter(prefix="/symbols", tags=["symbols"])

#: Bounds on the candle window. The lower bound is a chart, the upper is what a free
#: vendor will actually serve without complaint.
MIN_HISTORY_DAYS = 5
MAX_HISTORY_DAYS = 6000


def require_symbol(
    symbol: str,
    settings: Settings,
    config: ScreenConfig,
    provider_factory: ProviderFactory,
) -> SolvedSymbol:
    """Resolve a symbol to its solved snapshot, or 404 with something actionable.

    A symbol with no capture is not an error in the server, it is a fact about the
    data directory, and the message says what to do about it.
    """
    solved = solved_symbol(symbol, settings, config, provider_factory=provider_factory)
    if solved is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No stored snapshot for {symbol.strip().upper()}. "
                "Run `optscan snapshot` to capture one."
            ),
        )
    return solved


def _default_expiry(solved: SolvedSymbol, config: ScreenConfig) -> ExpiryAnalysis | None:
    """Which expiry to show when the caller did not name one.

    The nearest expiry at or beyond the screen's own minimum DTE, not the front one.
    The front of a liquid chain is usually a zero or one day expiry, which is the
    least useful grid to open on and the one whose vol is least representative.
    """
    if not solved.analysis.expiries:
        return None
    minimum = config.filters.dte.min_dte
    eligible = [item for item in solved.analysis.expiries if item.dte >= minimum]
    return eligible[0] if eligible else solved.analysis.expiries[0]


@router.get("/{symbol}", response_model=SymbolSummaryOut)
def symbol_summary(
    symbol: str,
    settings: SettingsDep,
    config: ScreenConfigDep,
    provider_factory: ProviderFactoryDep,
) -> SymbolSummaryOut:
    solved = require_symbol(symbol, settings, config, provider_factory)
    return symbol_summary_view(solved, solved.provenance())


@router.get("/{symbol}/chain", response_model=ChainOut)
def symbol_chain(
    symbol: str,
    settings: SettingsDep,
    config: ScreenConfigDep,
    provider_factory: ProviderFactoryDep,
    expiry: Annotated[
        date | None, Query(description="Omit for the first screenable expiry.")
    ] = None,
) -> ChainOut:
    solved = require_symbol(symbol, settings, config, provider_factory)

    analysis = solved.analysis.expiry(expiry) if expiry else _default_expiry(solved, config)
    if analysis is None:
        listed = ", ".join(item.expiry.isoformat() for item in solved.analysis.expiries)
        raise HTTPException(
            status_code=404,
            detail=(
                f"{solved.symbol} has no captured chain for {expiry}. "
                f"Captured expiries: {listed or 'none'}."
            ),
        )
    return chain_view(solved, analysis, solved.provenance())


@router.get("/{symbol}/history", response_model=HistoryOut)
def symbol_history(
    symbol: str,
    settings: SettingsDep,
    provider_factory: ProviderFactoryDep,
    *,
    days: Annotated[int, Query(ge=MIN_HISTORY_DAYS, le=MAX_HISTORY_DAYS)] = DEFAULT_HISTORY_DAYS,
    interval: Annotated[
        str,
        Query(
            description=(
                "1Day, or an intraday interval. Daily bars are read from storage and "
                "work for any synced symbol; intraday is fetched on demand and needs a "
                "vendor that serves it."
            )
        ),
    ] = DAILY_INTERVAL,
    session: Annotated[
        date | None,
        Query(
            description=(
                "One calendar day, for drilling into a single candle. Bounded to the "
                "date rather than to market hours, so pre and post market bars are "
                "included: on a quiet name those are often why somebody opened the day."
            )
        ),
    ] = None,
    before: Annotated[
        AwareDatetime | None,
        Query(
            description=(
                "Intraday only: the candles just before this instant, for a chart scrolled "
                "past the ones it holds."
            )
        ),
    ] = None,
) -> HistoryOut:
    """Candles for the underlying.

    Degrades to an empty series with a stated reason rather than a 500. A price chart
    is the least load bearing panel on the page: losing it should not take the chain
    and the candidates down with it.
    """
    normalized = symbol.strip().upper()
    if before is not None and interval != DAILY_INTERVAL:
        older, more, note = older_bars(settings, normalized, interval, before)
        page = history_view(normalized, older, note, intraday=True)
        return page.model_copy(update={"more": more})
    bars, note = price_history(
        normalized,
        days,
        interval=interval,
        session=session,
        settings=settings,
        provider_factory=provider_factory,
    )
    return history_view(normalized, bars, note, intraday=interval != DAILY_INTERVAL)


#: How long a set of stories is reused.
NEWS_SECONDS = 120.0


@router.get("/{symbol}/news", response_model=NewsOut)
def symbol_news(
    symbol: str,
    settings: SettingsDep,
    limit: int = Query(20, ge=1, le=50),
) -> NewsOut:
    """Recent stories for one symbol.

    Fetched live rather than stored. News ages out of relevance in hours, so a stored copy
    would look current and be a day old. Held for two minutes, so flipping between tabs
    does not ask again.

    A provider that cannot serve news returns an explanation rather than an error,
    because "this vendor has no news endpoint" is a fact about the configuration and
    not a failure of the request.
    """
    ticker = symbol.upper()
    return remembered(
        ("news", ticker, limit),
        None,
        lambda: _news(ticker, limit, settings),
        seconds=NEWS_SECONDS,
    )


#: Where `get_fund_news` gets its stories.
FUND_NEWS_SOURCE = "yfinance"

#: A ticker is a fund or it is not, so one answer lasts the day.
FUND_SECONDS = 86400.0


def _stories(provider: MarketDataProvider, ticker: str, limit: int) -> list[NewsItem]:
    """A company's stories from the wire that covers it, a fund's from Yahoo.

    Yahoo also answers when the ticker cannot be looked up, because its stories are about
    the right thing either way and the wire's might not be.
    """
    try:
        fund = remembered(
            ("fund", ticker), None, lambda: provider.is_fund(ticker), seconds=FUND_SECONDS
        )
    except ProviderError:
        fund = True
    if fund:
        return get_fund_news(ticker, limit)
    return provider.get_news(ticker, limit=limit)


def _news(ticker: str, limit: int, settings: Settings) -> NewsOut:
    provider = get_news_provider(settings)
    if provider is None:
        return NewsOut(
            symbol=ticker,
            note=(
                "No configured provider serves news. Alpaca does, on the free plan: "
                "set OPTSCAN_ALPACA_KEY_ID and OPTSCAN_ALPACA_SECRET_KEY."
            ),
        )
    try:
        items = _stories(provider, ticker, limit)
    except NoDataAvailable:
        return NewsOut(symbol=ticker, note=f"No recent stories tagged {ticker}.")
    except (ProviderError, OSError) as error:
        log.warning("news unavailable", symbol=ticker, error=str(error))
        return NewsOut(symbol=ticker, note=f"News unavailable: {error}")
    finally:
        # Not every provider owns a connection, so this cannot assume `close` exists.
        closer = getattr(provider, "close", None)
        if closer:
            closer()

    return NewsOut(
        symbol=ticker,
        items=[
            NewsItemOut(
                id=item.id,
                headline=item.headline,
                published_at=item.published_at.isoformat(),
                wire=item.wire,
                author=item.author,
                summary=item.summary,
                url=item.url,
                image=item.image,
                symbols=list(item.symbols),
                # Market coverage names the funds and the stocks that moved them. For a fund
                # that is what being about it looks like.
                primary=item.source == FUND_NEWS_SOURCE or item.primary_for(ticker),
            )
            for item in items
        ],
        note=None if items else f"No recent stories tagged {ticker}.",
    )
