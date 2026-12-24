"""Alpaca adapter.

Everything in this file was measured against the live API on 2026-09-07 with a paper
account on the free Basic plan. Nothing is taken from the documentation, because the
documentation disagrees with the API in three places that matter and the disagreements
all fail silently.

## The three things the docs get wrong or leave out

**Market data is not on the host people paste.** `paper-api.alpaca.markets` is the
trading API. Every quote, bar and chain lives on `data.alpaca.markets`, and a data
request sent to the trading host returns a 404 whose body says "Not Found", which reads
like a delisted symbol rather than a wrong base URL.

**`feed=iex` is a trap and it returns 200.** Measured on QQQ for 2026-08-25: IEX
reported 433,063 shares against SIP's 24,035,386, so IEX is about 1.8 percent of
consolidated volume, and its close was 710.66 against 710.72. Every number is
plausible, none is right, and nothing in the response says which exchange it covers.
The free plan does serve SIP for anything older than fifteen minutes, so SIP is the
default here and IEX is never chosen automatically.

**Greeks and implied volatility ARE served on the free indicative feed.** The docs
imply otherwise and a first probe agreed, because a `limit=2` chain request returns the
two deepest contracts, which have never traded and therefore carry a quote and nothing
else. Filtered to a real expiry, snapshots carry `greeks`, `impliedVolatility`,
`dailyBar`, `latestTrade` and `latestQuote`.

## What this vendor cannot do, which shapes what is built on it

**There is no historical option quote endpoint.** `/v1beta1/options/quotes` is a 404 at
every parameter combination tried; only `/quotes/latest` exists. Historical option
trades are shallow too: a 2024 window returns an empty object while a two day old one
returns trades. Historical option **bars** do go back to at least 2024-01-18, earlier
than the documented "February 2024".

So a historical option chain can be reconstructed at **trade** prices and never at the
mid. That is a weaker mark than this project's live path, which prices at the mid and
refuses a crossed or absent quote, and it matters most exactly where it is used least
safely: a thin contract's last trade can be hours stale and on the wrong side.

**OPRA is refused with `403 OPRA agreement is not signed`**, which is a different
problem from a bad key and is reported as such: the fix is a form on Alpaca's site, not
a new credential.

## Open interest comes from the other host

The screen filters on open interest and the data snapshots do not carry it. It lives on
the trading host at `/v2/options/contracts`, where 99 of 100 sampled QQQ contracts had
one. So a chain is assembled from two hosts, and a contract whose open interest could
not be found gets None rather than zero, because zero is a real and meaningful value
for a listed contract and the liquidity filter treats the two very differently.
"""

from __future__ import annotations

import re
import ssl
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from typing import Any, ClassVar

import httpx

from optscan.config import ALPACA_OPTIONS_START, Settings
from optscan.logging import get_logger
from optscan.market_calendar import SessionState, market_local_date, session_state
from optscan.models import (
    LiveQuote,
    NewsItem,
    OptionChain,
    OptionContract,
    PriceBar,
    Quote,
    Right,
    SymbolEvents,
)
from optscan.providers.base import MarketDataProvider
from optscan.providers.errors import (
    AuthenticationError,
    MalformedResponse,
    NoDataAvailable,
    ProviderError,
    ProviderUnavailable,
    RateLimited,
    SymbolNotFound,
)
from optscan.providers.parsing import non_negative, positive, whole
from optscan.providers.ratelimit import RateLimiter

log = get_logger("optscan.providers.alpaca")

#: Market data. Not the trading host; see the module docstring.
STOCK_BARS_PATH = "/v2/stocks/bars"
STOCK_TRADES_PATH = "/v2/stocks/trades"
STOCK_SNAPSHOT_PATH = "/v2/stocks/snapshots"
OPTION_CHAIN_PATH = "/v1beta1/options/snapshots/{underlying}"
OPTION_BARS_PATH = "/v1beta1/options/bars"
CORPORATE_ACTIONS_PATH = "/v1/corporate-actions"

#: Trading host. Contract metadata, and the only place open interest is published.
TRADING_URL = "https://paper-api.alpaca.markets"
OPTION_CONTRACTS_PATH = "/v2/options/contracts"
ASSETS_PATH = "/v2/assets"

#: Words a fund has in its name and an operating company does not.
FUND_NAME = re.compile(r"\b(ETFs?|ETNs?|SPDR|iShares|Fund|QQQ Trust)\b", re.IGNORECASE)

#: News. Measured working on the free Basic plan, 2026-09-08: 200, with real Benzinga
#: stories carrying a headline, a summary, symbol tags and image URLs. Worth recording
#: because most of this vendor's interesting endpoints are gated and this one is not.
NEWS_PATH = "/v1beta1/news"

#: Stories per request. The endpoint pages, and nobody reads past the first screen of a
#: news panel.
NEWS_LIMIT = 25

#: Hard ceiling the vendor enforces on `limit`.
NEWS_MAX = 50

#: The feed name differs per endpoint, and each is rejected where the other works.
#: Measured 2026-09-07 on QQQ:
#:
#:     endpoint    iex              sip                    delayed_sip
#:     bars        200, 376k vol    200, 23.6m vol         400 invalid feed
#:     snapshot    200, 553k vol    403 recent SIP         200, 33.2m vol
#:
#: So historical bars take `sip` and snapshots take `delayed_sip`, and neither is a
#: preference: the other value is an error or a wrong number. IEX is available on both
#: and is right on neither, being roughly two percent of consolidated volume while
#: returning 200 and a plausible price.
STOCK_BARS_FEED = "sip"

#: Consolidated and fifteen minutes behind, which is what the free plan permits for a
#: recent quote. Strictly better here than the real time IEX book: this project reads
#: the last stored capture rather than deciding a fill, and it already reports quote
#: age on every screen, so being late is visible while being 2 percent of the market
#: is not.
STOCK_SNAPSHOT_FEED = "delayed_sip"

#: Symbols per snapshot request. The endpoint takes a comma separated list and the
#: whole watchlist fits in one call, which is the point: a live pill for seven symbols
#: costs one request, not seven, so polling every few seconds stays far inside the
#: 200/minute budget.
SNAPSHOT_BATCH = 100

#: Real time consolidated quotes need an entitlement this account does not have.
#: Measured 2026-09-08, both `/v2/stocks/snapshots` and `/v2/stocks/trades/latest`:
#:
#:     feed=sip          403 "subscription does not permit querying recent SIP data"
#:     feed=iex          200, real time, but IEX only: 634k of QQQ's 28.7m shares,
#:                       and after hours quotes of 122.13/136.73 on a stock that
#:                       consolidated shows as 129.00/129.80
#:     feed=delayed_sip  200, whole tape, fifteen minutes behind
#:
#: So there is no free path to a second by second *correct* price, and the two ways of
#: pretending otherwise are both worse than being late: IEX's price is right only on
#: the most liquid names and its size and volume are wrong everywhere. Fifteen minutes
#: late and consolidated is the honest ceiling, and the delay is reported rather than
#: hidden so nobody trades off it thinking it is now.
SNAPSHOT_DELAY_MINUTES = 15

#: The free real time feed. IEX is a single exchange rather than the consolidated tape,
#: so it carries roughly two percent of the volume -- but its trades are *real*, printed
#: with no delay, and on a liquid name mid session it prints constantly.
#:
#: Measured 2026-09-08 at 21:26 ET, last print per feed:
#:
#:     feed          TJX        QQQ        AAPL
#:     delayed_sip   19:57:10   19:59:20   19:59:39
#:     iex           15:59:56   16:28:41   16:00:34
#:
#: which looks damning and is not a delay at all: IEX barely trades after 16:00, so
#: those are the last prints of its regular session. During the session the ordering
#: reverses, and that is exactly why the two are raced on timestamp below rather than
#: one being preferred outright. Whichever feed saw a trade more recently wins, per
#: symbol, every cycle -- which picks IEX on a liquid name at midday and the delayed
#: tape on a thin one at any hour, with no list of "liquid names" to maintain.
STOCK_TRADE_PATH = "/v2/stocks/trades/latest"
REALTIME_FEED = "iex"

#: Alpaca's rate limit headers. Lowercase because httpx normalizes them.
HEADER_LIMIT = "x-ratelimit-limit"
HEADER_REMAINING = "x-ratelimit-remaining"
HEADER_RESET = "x-ratelimit-reset"

#: `/v2/options/contracts` pages at this many rows. A full chain for a liquid
#: underlying runs to several thousand contracts across all expiries.
CONTRACTS_PAGE_LIMIT = 10_000

#: The chain snapshot endpoint's own maximum page size.
SNAPSHOT_PAGE_LIMIT = 1_000

#: Shortest possible OCC symbol: a one character root plus six date digits, a side
#: letter and an eight digit strike.
MIN_OCC_LENGTH = 16

#: Everything after the root: YYMMDD + C/P + 8 strike digits.
OCC_TAIL_LENGTH = 15

#: The free plan refuses SIP for anything inside this window, with
#: `403 subscription does not permit querying recent SIP data`. It is a refusal
#: rather than a silent downgrade, which is the good outcome, but it means every
#: historical request has to stop short of now rather than ending at it. One extra
#: minute of margin because the boundary is enforced against Alpaca's clock.
SIP_RECENCY_MINUTES = 16

#: How far out to ask for expiries when the caller did not name one.
#:
#: **Never omit the expiry bounds on /v2/options/contracts.** Measured 2026-09-07
#: on QQQ: with no bounds the endpoint returns 1,606 contracts across exactly 4
#: expiries, 200 OK, no next_page_token, and paging at limit=100 walks 17 pages to
#: the same 1,606. It is an undocumented default window, not pagination, and the
#: result looks complete. With bounds: 90 days gives 20 expiries, two years gives
#: 33. A screener reading the unbounded answer would believe QQQ lists options for
#: the next four days only.
EXPIRY_LOOKAHEAD_DAYS = 730

#: How far ahead to look for a dividend. Longer than any expiry this screen will
#: trade, so the nearest ex date inside a position's life is always found.
EVENT_LOOKAHEAD_DAYS = 400

#: Earliest session with minute bars. Measured, not documented: 2015-01-02 comes
#: back empty and every year from 2016 has data, so this is the vendor's boundary
#: rather than any one symbol's listing date.
ALPACA_INTRADAY_START = date(2016, 1, 4)

#: Refuse to walk more pages than this for one call. A runaway page_token loop against
#: a rate limited endpoint is the failure that costs a capture window.
MAX_PAGES = 40

#: Rows asked for when a chart is scrolled back past what it holds, and the most requests
#: one such scroll may take. About six sessions of minutes, or a day of IEX trades.
OLDER_BARS = 5_000
OLDER_TRADES = 5_000
OLDER_PAGES = 4


def occ_symbol(symbol: str, expiry: date, right: Right, strike: float) -> str:
    """Build an OCC contract symbol, the identifier Alpaca uses everywhere.

    `QQQ260918C00400000` is QQQ, 2026-09-18, call, strike 400. The strike is in
    thousandths of a dollar, zero padded to eight digits, which is why a half dollar
    strike is 00400500 and not 00400050.
    """
    letter = "C" if Right.parse(right) is Right.CALL else "P"
    thousandths = round(strike * 1000)
    return f"{symbol.upper()}{expiry:%y%m%d}{letter}{thousandths:08d}"


def parse_occ_symbol(contract: str) -> tuple[str, date, Right, float]:
    """Split an OCC symbol back into its parts.

    The underlying is whatever precedes the six digit date, so it is found by position
    from the right rather than by length: root symbols are one to six characters and a
    fixed offset silently mangles the short ones.
    """
    body = contract.strip().upper()
    if len(body) < MIN_OCC_LENGTH:
        raise MalformedResponse(f"not an OCC option symbol: {contract!r}")
    tail = body[-OCC_TAIL_LENGTH:]
    underlying = body[: -len(tail)]
    try:
        expiry = datetime.strptime(tail[:6], "%y%m%d").date()
        right = Right.parse("C" if tail[6] == "C" else "P")
        strike = int(tail[7:]) / 1000.0
    except (ValueError, IndexError) as error:
        raise MalformedResponse(f"not an OCC option symbol: {contract!r}") from error
    if tail[6] not in ("C", "P") or not underlying:
        raise MalformedResponse(f"not an OCC option symbol: {contract!r}")
    return underlying, expiry, right, strike


@lru_cache(maxsize=1)
def _tls() -> ssl.SSLContext:
    """One TLS context for every client.

    A provider is built per request, and loading the certificate store took longer than
    the request it was for.
    """
    return httpx.create_ssl_context()


class AlpacaProvider(MarketDataProvider):
    """Alpaca market data, free Basic plan by default.

    `realtime` is decided by config rather than by anything in a response, exactly as
    with Tradier: the indicative feed is documented as fifteen minutes delayed and a
    delayed quote is indistinguishable from a live one once it is parsed.
    """

    name: ClassVar[str] = "alpaca"
    realtime: ClassVar[bool] = False

    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        if not settings.alpaca_credentials_set:
            raise AuthenticationError(
                "Alpaca needs both OPTSCAN_ALPACA_KEY_ID and OPTSCAN_ALPACA_SECRET_KEY. "
                "One without the other cannot authenticate."
            )
        self.settings = settings
        self.feed = settings.alpaca_feed
        self.realtime = settings.alpaca_is_realtime
        self._limiter = RateLimiter(settings.alpaca_requests_per_minute)
        self._client = client or httpx.Client(
            timeout=30.0,
            verify=_tls(),
            headers={
                "APCA-API-KEY-ID": settings.alpaca_key_id.get_secret_value(),
                "APCA-API-SECRET-KEY": settings.alpaca_secret_key.get_secret_value(),
                "accept": "application/json",
            },
        )

    def close(self) -> None:
        self._client.close()

    # ----------------------------------------------------------------- transport

    def _get(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        """One request, with the vendor's failure modes turned into ours.

        The status codes are separated because their remedies are completely
        different, and a single "request failed" would send someone to regenerate a
        key that is working fine.
        """
        self._limiter.acquire()
        try:
            response = self._client.get(url, params=params)
        except httpx.HTTPError as error:
            raise ProviderUnavailable(f"alpaca request failed: {error}") from error

        self._note_rate_limit(response)

        if response.status_code == httpx.codes.UNAUTHORIZED:
            raise AuthenticationError(
                "Alpaca rejected the key pair. Check OPTSCAN_ALPACA_KEY_ID and "
                "OPTSCAN_ALPACA_SECRET_KEY, and that they belong to the same account."
            )
        if response.status_code == httpx.codes.FORBIDDEN:
            message = self._message(response)
            if "opra" in message.lower():
                raise AuthenticationError(
                    f"Alpaca refused the OPRA feed: {message}. This is an unsigned "
                    "market data agreement rather than a bad key, and it is fixed on "
                    "Alpaca's site, not by regenerating credentials. Set "
                    "OPTSCAN_ALPACA_FEED=indicative to use the free delayed feed."
                )
            raise AuthenticationError(f"Alpaca refused the request: {message}")
        if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
            raise RateLimited(
                f"Alpaca rate limit reached ({self.settings.alpaca_requests_per_minute}/min)"
            )
        if response.status_code >= httpx.codes.INTERNAL_SERVER_ERROR:
            raise ProviderUnavailable(f"alpaca returned {response.status_code}")
        if response.status_code != httpx.codes.OK:
            raise MalformedResponse(
                f"alpaca returned {response.status_code} for {url}: {self._message(response)}"
            )

        try:
            body = response.json()
        except ValueError as error:
            raise MalformedResponse("alpaca returned a body that is not JSON") from error
        if not isinstance(body, dict):
            raise MalformedResponse(f"expected a JSON object, got {type(body).__name__}")
        return body

    @staticmethod
    def _message(response: httpx.Response) -> str:
        try:
            body = response.json()
        except ValueError:
            return response.text[:200]
        return str(body.get("message", body))[:300] if isinstance(body, dict) else str(body)[:200]

    def _note_rate_limit(self, response: httpx.Response) -> None:
        remaining = response.headers.get(HEADER_REMAINING)
        if remaining is None:
            return
        try:
            left = int(remaining)
        except ValueError:
            return
        # Logged only when it is nearly gone. A line per request would bury everything
        # else in a run that touches hundreds of symbols.
        if left <= max(self.settings.alpaca_requests_per_minute // 20, 5):
            log.warning(
                "alpaca rate limit nearly spent",
                remaining=left,
                limit=response.headers.get(HEADER_LIMIT),
                reset=response.headers.get(HEADER_RESET),
            )

    @staticmethod
    def _merge_page(merged: dict[str, Any], chunk: dict[str, Any]) -> dict[str, Any]:
        """Fold one page of a keyed response into the pages before it.

        Keys can repeat across pages. The bars endpoint answers `{"bars": {"AAPL": [...]}}`
        on every page, each with a different slice of rows under the same symbol, so a
        plain dict merge kept only the last page: replayed 2026-09-12, pages of 1000 and
        258 rows came back as 258, with no error. Lists under a repeated key are
        extended; anything else, like a chain snapshot keyed by unique contract, is
        taken from the newer page exactly as before.
        """
        out = dict(merged)
        for key, value in chunk.items():
            previous = out.get(key)
            out[key] = (
                previous + value
                if isinstance(previous, list) and isinstance(value, list)
                else value
            )
        return out

    def _paged(
        self, url: str, params: dict[str, Any], collect: str
    ) -> list[dict[str, Any]] | dict[str, Any]:
        """Follow `next_page_token` until it runs out, up to MAX_PAGES."""
        merged: Any = None
        token: str | None = None
        for page in range(MAX_PAGES):
            body = self._get(url, {**params, **({"page_token": token} if token else {})})
            chunk = body.get(collect)
            if isinstance(chunk, dict):
                merged = self._merge_page(merged or {}, chunk)
            elif isinstance(chunk, list):
                merged = (merged or []) + chunk
            token = body.get("next_page_token")
            if not token:
                return merged if merged is not None else {}
            if page == MAX_PAGES - 1:
                log.warning("alpaca paging stopped at the cap", url=url, pages=MAX_PAGES)
        return merged if merged is not None else {}

    # ------------------------------------------------------------------ the API

    def get_quote(self, symbol: str) -> Quote:
        """Underlying quote, from the snapshot endpoint.

        The snapshot is used rather than `/quotes/latest` because one request carries
        the quote, the day's bar and the previous close, and the previous close is
        what every percent change in the UI is measured against.
        """
        ticker = symbol.strip().upper()
        body = self._get(
            f"{self.settings.alpaca_data_url}{STOCK_SNAPSHOT_PATH}",
            {"symbols": ticker, "feed": STOCK_SNAPSHOT_FEED},
        )
        snapshot = body.get(ticker)
        if not isinstance(snapshot, dict) or not snapshot:
            raise SymbolNotFound(f"alpaca has no snapshot for {ticker}")

        quote = snapshot.get("latestQuote") or {}
        trade = snapshot.get("latestTrade") or {}
        daily = snapshot.get("dailyBar") or {}
        previous = snapshot.get("prevDailyBar") or {}

        return Quote(
            symbol=ticker,
            last=positive(trade.get("p")) or positive(daily.get("c")),
            bid=non_negative(quote.get("bp")),
            ask=non_negative(quote.get("ap")),
            bid_size=whole(quote.get("bs")),
            ask_size=whole(quote.get("as")),
            previous_close=positive(previous.get("c")),
            volume=whole(daily.get("v")),
            fetched_at=self.now(),
            source=self.name,
        )

    def get_live_quotes(self, symbols: Sequence[str]) -> dict[str, LiveQuote]:
        """Headline prices for many symbols in as few requests as possible.

        Batched because this is polled: the watchlist is one request per cycle rather
        than one per symbol, which is the difference between 6 requests a minute and 42.

        A symbol the vendor does not know is simply absent from the result. It is not an
        error here -- the watchlist may hold a ticker that has since been delisted, and
        one bad name must not blank the other six.
        """
        wanted = [s.strip().upper() for s in symbols if s and s.strip()]
        if not wanted:
            return {}

        out: dict[str, LiveQuote] = {}
        for start in range(0, len(wanted), SNAPSHOT_BATCH):
            batch = wanted[start : start + SNAPSHOT_BATCH]
            body = self._get(
                f"{self.settings.alpaca_data_url}{STOCK_SNAPSHOT_PATH}",
                {"symbols": ",".join(batch), "feed": STOCK_SNAPSHOT_FEED},
            )
            fetched = self.now()
            realtime = self._latest_trades(batch)
            for ticker in batch:
                snapshot = body.get(ticker)
                if isinstance(snapshot, dict) and snapshot:
                    quote = self._live_quote(ticker, snapshot, fetched)
                    out[ticker] = self._prefer_newer(quote, realtime.get(ticker))
        return out

    def _latest_trades(self, symbols: Sequence[str]) -> dict[str, tuple[float, datetime]]:
        """Real time last trades from the free feed, as {symbol: (price, when)}.

        Best effort on purpose. This is an *improvement* on a price that is already
        correct, so a failure here must leave the delayed quote standing rather than
        taking the whole batch down. Anything that goes wrong is logged and dropped.
        """
        try:
            body = self._get(
                f"{self.settings.alpaca_data_url}{STOCK_TRADE_PATH}",
                {"symbols": ",".join(symbols), "feed": REALTIME_FEED},
            )
        except (ProviderError, OSError) as error:
            log.warning("realtime trades unavailable", error=str(error))
            return {}

        out: dict[str, tuple[float, datetime]] = {}
        for ticker, trade in (body.get("trades") or {}).items():
            price = positive((trade or {}).get("p"))
            when = _timestamp((trade or {}).get("t"))
            if price is not None and when is not None:
                out[ticker] = (price, when)
        return out

    @staticmethod
    def _prefer_newer(quote: LiveQuote, realtime: tuple[float, datetime] | None) -> LiveQuote:
        """Take the real time price only when it is genuinely more recent.

        The comparison is the whole point. IEX is never *delayed*, but it is often
        *older*, because a stock that has not traded on one exchange for ten minutes
        has an IEX print from ten minutes ago while the consolidated tape has one from
        fifteen minutes ago plus everything in between. Preferring IEX unconditionally
        would make thin symbols worse and after hours much worse.

        Only the price and its stamp move. The previous close, the day's volume and the
        official close stay on the consolidated snapshot, because IEX's own volume is
        two percent of the real number and would be a wrong answer rather than a late
        one.
        """
        if realtime is None:
            return quote
        price, when = realtime
        if quote.as_of is not None and when <= quote.as_of:
            return quote
        # Outside the regular session the real time print is an extended hours trade,
        # and merging it into the session close would overwrite the official close with
        # a thin after hours tick. It belongs beside it, exactly as the tape's does.
        if session_state(when) in (SessionState.PRE, SessionState.POST):
            return quote.model_copy(update={"extended": price, "extended_at": when})
        # For the first quarter hour the delayed bar is still yesterday's, so its close is
        # what today's move is measured from and its range and volume belong to yesterday.
        day = market_local_date(when)
        if quote.last is not None and quote.session_date and quote.session_date < day:
            quote = quote.model_copy(
                update={
                    "previous_close": quote.last,
                    "session_date": day,
                    "day_open": None,
                    "day_high": None,
                    "day_low": None,
                    "volume": None,
                }
            )
        # The real time print can be outside the delayed bar's range, because that bar
        # is fifteen minutes behind it. Extending the high and low keeps the forming
        # candle consistent with its own close instead of drawing a close outside its
        # own wick.
        return quote.model_copy(
            update={
                "last": price,
                "day_high": max(price, quote.day_high) if quote.day_high else price,
                "day_low": min(price, quote.day_low) if quote.day_low else price,
                "as_of": when,
                "realtime": True,
                "feed": REALTIME_FEED,
                "delay_minutes": None,
            }
        )

    def _live_quote(self, ticker: str, snapshot: dict, fetched: datetime) -> LiveQuote:
        daily = snapshot.get("dailyBar") or {}
        previous = snapshot.get("prevDailyBar") or {}
        trade = snapshot.get("latestTrade") or {}
        minute = snapshot.get("minuteBar") or {}

        session_last = positive(daily.get("c"))
        traded_at = _timestamp(trade.get("t"))

        # The extended print is only shown when it is genuinely a different fact from
        # the session close. During the session the two are the same trade, and
        # printing it twice would invent an "after hours move" of zero all day.
        state = session_state(traded_at) if traded_at else None
        outside = state in (SessionState.PRE, SessionState.POST)
        extended = positive(trade.get("p")) if outside else None

        # The freshest thing the venue stamped. `dailyBar.t` is midnight ET -- a label
        # for which session the bar belongs to, not a time anything happened -- so it
        # can never be used for this.
        as_of = max(filter(None, (traded_at, _timestamp(minute.get("t")))), default=None)

        return LiveQuote(
            symbol=ticker,
            last=session_last,
            previous_close=positive(previous.get("c")),
            extended=extended,
            extended_at=traded_at if extended is not None else None,
            volume=whole(daily.get("v")),
            day_open=positive(daily.get("o")),
            day_high=positive(daily.get("h")),
            day_low=positive(daily.get("l")),
            # `dailyBar.t` is midnight ET: useless as a freshness stamp, which is why
            # `as_of` never uses it, but exactly right as the label for which session
            # this bar belongs to.
            session_date=(stamp.date() if (stamp := _timestamp(daily.get("t"))) else None),
            as_of=as_of,
            session=str(state) if state else None,
            realtime=False,
            feed=STOCK_SNAPSHOT_FEED,
            delay_minutes=SNAPSHOT_DELAY_MINUTES,
            fetched_at=fetched,
            source=self.name,
        )

    def get_expirations(self, symbol: str) -> list[date]:
        """Listed expiries, ascending, from the contract metadata on the trading host.

        An underlying with no listed options returns an empty list. That is a fact
        about the symbol, not a failure, and the base class documents it as such.
        """
        contracts = self._contract_metadata(symbol)
        return sorted({row["expiry"] for row in contracts.values()})

    def _contract_metadata(self, symbol: str, expiry: date | None = None) -> dict[str, dict]:
        """Contract rows keyed by OCC symbol, from the trading host.

        This exists for one field. The data host's chain snapshots carry quotes,
        greeks and a vendor implied vol but no open interest, and the screen filters
        on open interest, so the two hosts are joined per contract.
        """
        params: dict[str, Any] = {
            "underlying_symbols": symbol.strip().upper(),
            "status": "active",
            "limit": CONTRACTS_PAGE_LIMIT,
        }
        if expiry is not None:
            params["expiration_date"] = expiry.isoformat()
        else:
            # Bounds are mandatory, not an optimization. See EXPIRY_LOOKAHEAD_DAYS:
            # without them this endpoint quietly answers for four expiries.
            today = self.now().date()
            params["expiration_date_gte"] = today.isoformat()
            params["expiration_date_lte"] = (
                today + timedelta(days=EXPIRY_LOOKAHEAD_DAYS)
            ).isoformat()

        rows = self._paged(
            f"{TRADING_URL}{OPTION_CONTRACTS_PATH}", params, collect="option_contracts"
        )
        return self._parse_contract_rows(rows or [])

    @staticmethod
    def _parse_contract_rows(rows: list[dict]) -> dict[str, dict]:
        """Contract metadata rows into a dict keyed by OCC symbol.

        Shared by the single expiry and the range fetch so the two cannot drift into
        parsing open interest differently, which is the field the whole join exists for.
        """
        out: dict[str, dict] = {}
        for row in rows:
            contract_symbol = row.get("symbol")
            raw_expiry = row.get("expiration_date")
            if not contract_symbol or not raw_expiry:
                continue
            try:
                out[contract_symbol] = {
                    "expiry": date.fromisoformat(raw_expiry),
                    "strike": float(row["strike_price"]),
                    "right": Right.parse("C" if row.get("type") == "call" else "P"),
                    "open_interest": whole(row.get("open_interest")),
                    "close_price": positive(row.get("close_price")),
                    "size": int(float(row.get("size") or 100)),
                }
            except (KeyError, TypeError, ValueError):
                # One unparseable contract row must not lose the other 8,000.
                log.debug("skipping unparseable contract row", symbol=contract_symbol)
        return out

    def _contract(
        self,
        symbol: str,
        contract_symbol: str,
        meta: dict,
        snapshots: dict,
        fetched: datetime,
    ) -> OptionContract:
        """One contract, joining trading-host metadata to data-host quotes."""
        snapshot = snapshots.get(contract_symbol) or {}
        quote = snapshot.get("latestQuote") or {}
        trade = snapshot.get("latestTrade") or {}
        daily = snapshot.get("dailyBar") or {}
        return OptionContract(
            symbol=symbol,
            contract_symbol=contract_symbol,
            expiry=meta["expiry"],
            strike=meta["strike"],
            right=meta["right"],
            bid=non_negative(quote.get("bp")),
            ask=non_negative(quote.get("ap")),
            # The metadata's close_price is the previous session's settle and is
            # present far more often than a latest trade, which only exists for
            # contracts that traded today.
            last=positive(trade.get("p")) or meta["close_price"],
            last_trade_at=_timestamp(trade.get("t")),
            volume=whole(daily.get("v")),
            open_interest=meta["open_interest"],
            # Recorded, never used. This project solves its own vol from the mid; a
            # vendor's number is kept only so the two can be compared.
            vendor_iv=positive(snapshot.get("impliedVolatility")),
            contract_size=meta["size"],
            fetched_at=fetched,
            source=self.name,
        )

    def get_chain(self, symbol: str, expiry: date) -> OptionChain:
        """Every contract at one expiry, quotes joined to open interest."""
        ticker = symbol.strip().upper()
        metadata = self._contract_metadata(ticker, expiry)
        if not metadata:
            raise NoDataAvailable(f"alpaca lists no {ticker} contracts expiring {expiry}")

        snapshots = self._paged(
            f"{self.settings.alpaca_data_url}" + OPTION_CHAIN_PATH.format(underlying=ticker),
            {
                "feed": self.feed,
                "limit": SNAPSHOT_PAGE_LIMIT,
                "expiration_date": expiry.isoformat(),
            },
            collect="snapshots",
        )
        if not isinstance(snapshots, dict):
            snapshots = {}

        fetched = self.now()
        contracts = [
            self._contract(ticker, contract_symbol, meta, snapshots, fetched)
            for contract_symbol, meta in sorted(metadata.items())
        ]

        underlying = None
        try:
            underlying = self.get_quote(ticker).price
        except (SymbolNotFound, ProviderUnavailable):
            # A chain without a spot is still a chain. The caller decides whether it
            # can do anything with one, and analytics already refuse without a spot.
            log.warning("chain fetched without an underlying price", symbol=ticker)

        return OptionChain(
            symbol=ticker,
            expiry=expiry,
            underlying_price=underlying,
            contracts=tuple(contracts),
            fetched_at=self.now(),
            source=self.name,
        )

    def get_chains(self, symbol: str, expiries: Sequence[date]) -> dict[date, OptionChain]:
        """Every requested expiry in a handful of requests instead of fifty.

        The naive shape, which is what the base class does, costs three requests per
        expiry plus one: contract metadata, snapshots, and an underlying quote that
        `get_chain` fetches every time it is called. At sixteen expiries that is fifty
        requests for one symbol, and capturing a few hundred symbols that way is
        fourteen thousand requests, which is over an hour against a 200 per minute
        limit and most of a day's budget.

        Both option endpoints take an expiry **range**, so the whole set is fetched
        once and split up here. The quote is fetched once. Measured: about eight
        requests for a symbol with sixteen expiries.
        """
        ticker = symbol.strip().upper()
        wanted = sorted(set(expiries))
        if not wanted:
            return {}

        low, high = wanted[0], wanted[-1]
        metadata = self._contract_metadata_range(ticker, low, high)
        snapshots = self._chain_snapshots_range(ticker, low, high)

        underlying = None
        try:
            underlying = self.get_quote(ticker).price
        except (SymbolNotFound, ProviderUnavailable):
            log.warning("chains fetched without an underlying price", symbol=ticker)

        fetched = self.now()
        by_expiry: dict[date, list[OptionContract]] = {expiry: [] for expiry in wanted}
        for contract_symbol, meta in sorted(metadata.items()):
            expiry = meta["expiry"]
            if expiry not in by_expiry:
                # The range covers the span, which can include expiries the caller did
                # not ask for. Those are dropped rather than returned unrequested.
                continue
            by_expiry[expiry].append(
                self._contract(ticker, contract_symbol, meta, snapshots, fetched)
            )

        return {
            expiry: OptionChain(
                symbol=ticker,
                expiry=expiry,
                underlying_price=underlying,
                contracts=tuple(contracts),
                fetched_at=fetched,
                source=self.name,
            )
            for expiry, contracts in by_expiry.items()
            if contracts
        }

    def _contract_metadata_range(self, symbol: str, low: date, high: date) -> dict[str, dict]:
        """Contract rows across an expiry span, keyed by OCC symbol."""
        rows = self._paged(
            f"{TRADING_URL}{OPTION_CONTRACTS_PATH}",
            {
                "underlying_symbols": symbol,
                "status": "active",
                "limit": CONTRACTS_PAGE_LIMIT,
                "expiration_date_gte": low.isoformat(),
                "expiration_date_lte": high.isoformat(),
            },
            collect="option_contracts",
        )
        return self._parse_contract_rows(rows or [])

    def _chain_snapshots_range(self, symbol: str, low: date, high: date) -> dict:
        snapshots = self._paged(
            f"{self.settings.alpaca_data_url}" + OPTION_CHAIN_PATH.format(underlying=symbol),
            {
                "feed": self.feed,
                "limit": SNAPSHOT_PAGE_LIMIT,
                "expiration_date_gte": low.isoformat(),
                "expiration_date_lte": high.isoformat(),
            },
            collect="snapshots",
        )
        return snapshots if isinstance(snapshots, dict) else {}

    def get_history(self, symbol: str, days: int) -> list[PriceBar]:
        """Daily bars over roughly the last `days` calendar days, ascending.

        SIP, never IEX. See the module docstring: IEX returns 200 with about two
        percent of the volume and no indication that is what it did.
        """
        ticker = symbol.strip().upper()
        # Stops short of now rather than ending at it: SIP inside the last quarter of
        # an hour is refused outright on this plan. Today's session still comes back,
        # it is simply cut off fifteen minutes ago, which for a daily bar matters only
        # while the market is open and is exactly what `fetched_at` is for.
        end = self.now() - timedelta(minutes=SIP_RECENCY_MINUTES)
        start = end.date() - timedelta(days=max(days, 1))
        bars = self._paged(
            f"{self.settings.alpaca_data_url}{STOCK_BARS_PATH}",
            {
                "symbols": ticker,
                "timeframe": "1Day",
                "start": start.isoformat(),
                "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "feed": STOCK_BARS_FEED,
                "limit": SNAPSHOT_PAGE_LIMIT,
                "adjustment": "all",
                "sort": "asc",
            },
            collect="bars",
        )
        rows = (bars or {}).get(ticker) if isinstance(bars, dict) else None
        if not rows:
            raise NoDataAvailable(f"alpaca returned no daily bars for {ticker}")
        return [_bar(ticker, row, self.name) for row in rows]

    def is_fund(self, symbol: str) -> bool:
        """Whether a ticker is a fund, read from its registered name.

        Nothing in the record says so outright. It matters for news: the wire here follows
        companies, some of them listed abroad, so what it tags QQQ is about a miner in
        Canada that trades under the same three letters.
        """
        body = self._get(f"{TRADING_URL}{ASSETS_PATH}/{symbol.strip().upper()}", {})
        return bool(FUND_NAME.search(str(body.get("name") or "")))

    def get_news(self, symbol: str, limit: int = NEWS_LIMIT) -> list[NewsItem]:
        """Recent stories tagged with this symbol, newest first.

        Re-sorted here even though the vendor is asked for descending order: relying on
        a vendor's ordering is how a list quietly stops being newest-first months later,
        and the cost of sorting twenty-five rows is nothing.
        """
        body = self._get(
            f"{self.settings.alpaca_data_url}{NEWS_PATH}",
            {
                "symbols": symbol.upper(),
                "limit": min(limit, NEWS_MAX),
                "sort": "desc",
            },
        )

        items: list[NewsItem] = []
        for row in body.get("news") or []:
            published = row.get("created_at")
            headline = (row.get("headline") or "").strip()
            # A story with no timestamp cannot be placed and a story with no headline
            # cannot be read. Either one is a broken row rather than a quiet default.
            if not published or not headline:
                continue
            images = row.get("images") or []
            items.append(
                NewsItem(
                    id=row.get("id", 0),
                    headline=headline,
                    # `source` on a Record is the provider this came through. The wire
                    # that wrote the story is a different fact and gets its own field,
                    # or Benzinga and Alpaca end up recorded as the same thing.
                    source=self.name,
                    wire=row.get("source") or "",
                    author=row.get("author") or "",
                    summary=(row.get("summary") or "").strip(),
                    url=row.get("url"),
                    # Several sizes come back, largest first. A list wants the smallest.
                    image=(images[-1] or {}).get("url") if images else None,
                    symbols=tuple(row.get("symbols") or ()),
                    published_at=datetime.fromisoformat(published.replace("Z", "+00:00")),
                    fetched_at=datetime.now(UTC),
                )
            )
        return sorted(items, key=lambda item: item.published_at, reverse=True)

    def get_events(self, symbol: str) -> SymbolEvents:
        """Ex dividend dates, and an honest refusal to guess at earnings.

        ## Half a calendar, said out loud

        Alpaca publishes corporate actions and does not publish an earnings calendar.
        Those are two different needs in this screen and only one is met:

        - **Ex dividend** drives `exclude_early_assignment_risk`. A short call that is
          in the money over an ex date is the classic assignment, and this is a real
          answer to it: measured on AAPL, `cash_dividends` carries `ex_date`, `rate`,
          `record_date` and `payable_date`, and flags specials separately.
        - **Earnings** drives `exclude_earnings`, which is the heavier of the two
          filters, and nothing here can serve it. `earnings_date` therefore stays
          None, which the screen already handles by widening and saying it could not
          check. It is not set to a guess, because a screen that believes it checked
          earnings and did not is worse than one that knows it could not.

        Only forthcoming ex dates matter to a position being opened now, so the window
        starts today. A dividend that already went is not a risk to anything.
        """
        ticker = symbol.strip().upper()
        today = self.now().date()
        body = self._get(
            f"{self.settings.alpaca_data_url}{CORPORATE_ACTIONS_PATH}",
            {
                "symbols": ticker,
                "start": today.isoformat(),
                "end": (today + timedelta(days=EVENT_LOOKAHEAD_DAYS)).isoformat(),
                "limit": 100,
            },
        )
        actions = body.get("corporate_actions") or {}
        dividends = actions.get("cash_dividends") or []

        upcoming = sorted(
            (row for row in dividends if _event_date(row.get("ex_date")) is not None),
            key=lambda row: _event_date(row["ex_date"]),
        )
        # The next one only. A screen asks "is there an ex date inside this expiry",
        # and the nearest one answers it; a list of four would invite the caller to
        # pick, which is a decision analytics should not be making here.
        nearest = next((row for row in upcoming if _event_date(row["ex_date"]) >= today), None)

        return SymbolEvents(
            symbol=ticker,
            earnings_date=None,
            earnings_estimated=False,
            ex_dividend_date=_event_date(nearest.get("ex_date")) if nearest else None,
            dividend_amount=positive(nearest.get("rate")) if nearest else None,
            fetched_at=self.now(),
            source=self.name,
        )

    def get_daily_bars_bulk(
        self,
        symbols: Sequence[str],
        start: date,
        end: datetime,
        *,
        limit: int = 10_000,
        max_pages: int = 200,
    ) -> dict[str, list[dict[str, Any]]]:
        """Daily bars for many symbols in one request. Raw vendor rows, keyed by symbol.

        Outside `MarketDataProvider` on purpose. That interface is one symbol at a
        time, which is right for a screener reading one chain and wrong for a bulk
        backfill: measured 2026-09-07, 58 symbols came back in one request in 0.7
        seconds, against roughly 35 seconds and 58 requests the naive way.

        Raw rows rather than `PriceBar` because the caller stores three volume fields
        this project's bar model does not carry: `n` the trade count and `vw` the
        volume weighted price, alongside `v`. Volume alone cannot tell 30 million
        shares in 500,000 prints from the same 30 million in 5,000.

        **Symbols the vendor does not know are omitted with no error.** A 58 symbol
        request returned 57. The caller compares what it asked for against what came
        back; nothing here can distinguish a delisting from a typo.
        """
        tickers = [s.strip().upper() for s in symbols if s and s.strip()]
        if not tickers:
            return {}

        merged: dict[str, list[dict[str, Any]]] = {}
        token: str | None = None
        for page in range(max_pages):
            params: dict[str, Any] = {
                "symbols": ",".join(tickers),
                "timeframe": "1Day",
                "start": start.isoformat(),
                "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "feed": STOCK_BARS_FEED,
                "limit": limit,
                "adjustment": "all",
                "sort": "asc",
            }
            if token:
                params["page_token"] = token
            body = self._get(f"{self.settings.alpaca_data_url}{STOCK_BARS_PATH}", params)
            for symbol, rows in (body.get("bars") or {}).items():
                merged.setdefault(symbol, []).extend(rows or [])
            token = body.get("next_page_token")
            if not token:
                break
            if page == max_pages - 1:
                log.warning(
                    "bulk bar paging stopped at the cap",
                    symbols=len(tickers),
                    pages=max_pages,
                )
        return merged

    def get_intraday_bars(
        self,
        symbol: str,
        interval: str,
        days: int = 1,
        *,
        session: date | None = None,
    ) -> list[PriceBar]:
        """Intraday candles. Outside `MarketDataProvider`, like the bulk daily fetch.

        The interface is daily bars only, which was right while the only consumer was
        a screener reading settled closes. A chart is a different consumer.

        **Minute bars reach back to 2016-01-04.** Measured: 2015-01-02 returns an empty
        series and every year from 2016 returns data, so the boundary is the vendor's
        rather than the symbol's. A QQQ session is about 879 minute bars, which includes
        extended hours: the first bar of a day is 08:00Z, four in the morning in New
        York, not the 09:30 open.

        That last point matters for a chart. Roughly half of those bars are pre and post
        market, where the spread is wide and a handful of prints set the price, so a
        minute chart of a quiet name is mostly a flat line with two spikes at the edges.
        The bars are returned as the vendor sends them and the caller decides; nothing
        is filtered here, because silently dropping half a session is worse than showing
        it.
        """
        ticker = symbol.strip().upper()
        if session is not None:
            # One named day. Bounded to the calendar date rather than to market hours,
            # because the extended session runs 08:00 to 24:00 UTC and clipping to
            # 13:30-20:00 would silently drop the pre and post market bars that are
            # often the whole reason somebody opened a specific day.
            start = datetime.combine(session, time(), tzinfo=UTC)
            end = start + timedelta(days=1)
            # Still cannot ask for the most recent quarter hour, even on a past day:
            # the plan refuses the window, not the date.
            end = min(end, self.now() - timedelta(minutes=SIP_RECENCY_MINUTES))
            if end <= start:
                raise NoDataAvailable(
                    f"{session} is not far enough in the past for consolidated data yet."
                )
        else:
            end = self.now() - timedelta(minutes=SIP_RECENCY_MINUTES)
            start = end - timedelta(days=max(days, 1))
        if start.date() < ALPACA_INTRADAY_START:
            log.warning(
                "intraday history starts before alpaca has any",
                requested=str(start.date()),
                available_from=str(ALPACA_INTRADAY_START),
            )

        bars = self._paged(
            f"{self.settings.alpaca_data_url}{STOCK_BARS_PATH}",
            {
                "symbols": ticker,
                "timeframe": interval,
                "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "feed": STOCK_BARS_FEED,
                "limit": 10_000,
                "adjustment": "all",
                "sort": "asc",
            },
            collect="bars",
        )
        rows = (bars or {}).get(ticker) if isinstance(bars, dict) else None
        if not rows:
            raise NoDataAvailable(f"alpaca returned no {interval} bars for {ticker}")
        consolidated = [_bar(ticker, row, self.name) for row in rows]
        if session is not None and session != market_local_date(self.now()):
            return consolidated
        return self._with_recent(ticker, interval, consolidated)

    def _with_recent(
        self, ticker: str, interval: str, consolidated: list[PriceBar]
    ) -> list[PriceBar]:
        """Fill the quarter hour the free plan withholds, from IEX's own bars.

        Without this an intraday chart ends sixteen minutes ago. IEX is current to the
        minute and its prices are real trades, but its volume is about two percent of
        the market's, so these bars carry none: a histogram that dropped to a fiftieth
        at the right hand edge would read as the market going quiet. The consolidated
        bar replaces each one as it comes of age.

        A failure here costs the newest candles, never the chart.
        """
        last = consolidated[-1]
        try:
            body = self._get(
                f"{self.settings.alpaca_data_url}{STOCK_BARS_PATH}",
                {
                    "symbols": ticker,
                    "timeframe": interval,
                    "start": last.ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "feed": REALTIME_FEED,
                    "limit": 1_000,
                    "adjustment": "all",
                    "sort": "asc",
                },
            )
            rows = (body.get("bars") or {}).get(ticker) or []
            recent = [_bar(ticker, row, REALTIME_FEED) for row in rows]
        except (ProviderError, OSError) as error:
            log.warning("recent bars unavailable", symbol=ticker, error=str(error))
            return consolidated

        out = list(consolidated)
        for bar in recent:
            if bar.ts < last.ts:
                continue
            if bar.ts == last.ts:
                # The consolidated bar can end part way through its own interval, at the
                # edge of what the plan serves. IEX saw the rest of it.
                out[-1] = last.model_copy(
                    update={
                        "high": max(last.high, bar.high),
                        "low": min(last.low, bar.low),
                        "close": bar.close,
                    }
                )
                continue
            out.append(bar.model_copy(update={"volume": None}))
        return out

    def get_option_bars(
        self,
        contract_symbol: str,
        start: date,
        end: date,
        *,
        timeframe: str = "1Day",
    ) -> list[PriceBar]:
        """Historical bars for one option contract. Not part of the provider interface.

        The only historical option data this vendor has. There is no historical quote
        endpoint at all, so these are **trade** prices: a bar exists on a day the
        contract traded and is missing on a day it did not, and its close is the last
        print rather than a mid. A thin contract's close can be hours old and on
        whichever side of the spread happened to lift.

        That distinction has to survive into anything built on this. Everything else
        in this project prices at the mid and refuses when a quote is crossed or
        absent, which is a materially stronger guarantee than "somebody traded here".
        """
        if start < ALPACA_OPTIONS_START:
            # Asking earlier returns an empty series rather than an error, which is
            # indistinguishable from a contract that simply did not trade.
            log.warning(
                "option history starts before alpaca has any",
                requested=str(start),
                available_from=str(ALPACA_OPTIONS_START),
            )
        underlying, _, _, _ = parse_occ_symbol(contract_symbol)
        bars = self._paged(
            f"{self.settings.alpaca_data_url}{OPTION_BARS_PATH}",
            {
                "symbols": contract_symbol,
                "timeframe": timeframe,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "limit": SNAPSHOT_PAGE_LIMIT,
                "sort": "asc",
            },
            collect="bars",
        )
        rows = (bars or {}).get(contract_symbol) if isinstance(bars, dict) else None
        return [_bar(underlying, row, self.name) for row in rows or []]

    def get_recent_trades(self, symbol: str, since: datetime) -> list[tuple[float, float]]:
        """IEX's own trades since an instant, as (epoch seconds, price), oldest first.

        The one exchange the free plan serves without a delay, about two percent of volume.
        Real prices for a chart finer than a minute, and nothing else: no size is returned,
        because a fiftieth of the volume would be read as the volume.
        """
        ticker = symbol.strip().upper()
        found = self._paged(
            f"{self.settings.alpaca_data_url}{STOCK_TRADES_PATH}",
            {
                "symbols": ticker,
                "start": since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "feed": REALTIME_FEED,
                "limit": 10_000,
                "sort": "asc",
            },
            collect="trades",
        )
        rows = (found or {}).get(ticker) if isinstance(found, dict) else None
        return _trades(rows or [])

    def get_bars_before(
        self, symbol: str, interval: str, before: datetime
    ) -> tuple[list[PriceBar], bool]:
        """The intraday candles just before an instant, oldest first, and whether more exist.

        Asked for newest first, so a holiday or a name that trades twice a day costs nothing
        extra: the vendor walks back over the gap instead of the caller guessing at dates.
        One page is a fixed number of minutes underneath, so a wide interval takes a few.
        """
        params = {
            "timeframe": interval,
            "feed": STOCK_BARS_FEED,
            "adjustment": "all",
            # The plan refuses the most recent quarter hour outright.
            "end": min(before, self.now() - timedelta(minutes=SIP_RECENCY_MINUTES)),
        }
        rows, more = self._newest_first(STOCK_BARS_PATH, "bars", symbol, params, OLDER_BARS)
        bars = [_bar(symbol.strip().upper(), row, self.name) for row in reversed(rows)]
        return [bar for bar in bars if bar.ts < before], more

    def get_trades_before(
        self, symbol: str, before: datetime
    ) -> tuple[list[tuple[float, float]], bool]:
        """IEX's trades just before an instant, oldest first, and whether more exist."""
        params = {"feed": REALTIME_FEED, "end": before}
        rows, more = self._newest_first(STOCK_TRADES_PATH, "trades", symbol, params, OLDER_TRADES)
        cutoff = before.timestamp()
        return [trade for trade in _trades(reversed(rows)) if trade[0] < cutoff], more

    def _newest_first(
        self, path: str, collect: str, symbol: str, params: dict[str, Any], wanted: int
    ) -> tuple[list[dict[str, Any]], bool]:
        """Rows backwards from `end` until `wanted` are held or the vendor has no more."""
        ticker = symbol.strip().upper()
        asked = {
            **params,
            "symbols": ticker,
            "start": f"{ALPACA_INTRADAY_START.isoformat()}T00:00:00Z",
            "end": params["end"].astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "limit": wanted,
            "sort": "desc",
        }
        rows: list[dict[str, Any]] = []
        token: str | None = None
        for _ in range(OLDER_PAGES):
            body = self._get(
                f"{self.settings.alpaca_data_url}{path}",
                {**asked, **({"page_token": token} if token else {})},
            )
            rows.extend((body.get(collect) or {}).get(ticker) or [])
            token = body.get("next_page_token")
            if not token or len(rows) >= wanted // 2:
                break
        return rows, bool(token)

    def get_session_minutes(self, symbol: str, start: datetime, end: datetime) -> list[PriceBar]:
        """Minute bars between two instants, at the prices that actually printed.

        `get_intraday_bars` asks for `adjustment=all`, which is right for a chart and
        wrong beside an option. Dividends move old prices away from what traded, so a
        2024 minute sits under the tape and every strike is misplaced against it.
        Measured 2026-09-13 at 10:00 on 2024-03-13: QQQ 434.29 adjusted, 440.12 raw.
        An option study priced off the adjusted series centres every strike ladder
        about six dollars too low and finds the near strikes "barely traded".

        The caller passes the session's own bounds, from the market calendar, so an
        early close is not padded with minutes that never existed.
        """
        ticker = symbol.strip().upper()
        bars = self._paged(
            f"{self.settings.alpaca_data_url}{STOCK_BARS_PATH}",
            {
                "symbols": ticker,
                "timeframe": "1Min",
                "start": start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end": end.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "feed": STOCK_BARS_FEED,
                "limit": 10_000,
                "adjustment": "raw",
                "sort": "asc",
            },
            collect="bars",
        )
        rows = (bars or {}).get(ticker) if isinstance(bars, dict) else None
        if not rows:
            raise NoDataAvailable(f"alpaca returned no raw minute bars for {ticker}")
        return [_bar(ticker, row, self.name) for row in rows]

    def get_option_tape(
        self,
        contracts: Sequence[str],
        start: datetime,
        end: datetime,
        *,
        batch: int = 100,
    ) -> dict[str, list[dict[str, Any]]]:
        """One minute trade bars for many contracts at once, keyed by contract.

        Batched because the endpoint takes a comma separated list. Measured 2026-09-13:
        one request carried 114 contracts, and a whole 0DTE session of a strike ladder
        came back in two or three pages in under a second, where one request per
        contract would be a hundred. `batch` stays at 100 to keep a URL well short of
        any length limit.

        **Trade prices, not quotes.** See `get_option_bars`: a minute with no trade has
        no row, and a row's close is the last print, on whichever side lifted. Each row
        keeps the vendor's VWAP and trade count so a caller can weight a thin print
        accordingly rather than trusting one lot as much as a thousand.
        """
        out: dict[str, list[dict[str, Any]]] = {}
        names = list(dict.fromkeys(contracts))
        for index in range(0, len(names), batch):
            chunk = names[index : index + batch]
            bars = self._paged(
                f"{self.settings.alpaca_data_url}{OPTION_BARS_PATH}",
                {
                    "symbols": ",".join(chunk),
                    "timeframe": "1Min",
                    "start": start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "end": end.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "limit": 10_000,
                    "sort": "asc",
                },
                collect="bars",
            )
            if not isinstance(bars, dict):
                continue
            for contract, rows in bars.items():
                try:
                    _, expiry, right, strike = parse_occ_symbol(contract)
                except ValueError:
                    log.warning("option tape skipped an unparseable contract", contract=contract)
                    continue
                parsed = out.setdefault(contract, [])
                for row in rows or []:
                    moment = _timestamp(row.get("t"))
                    close = positive(row.get("c"))
                    if moment is None or close is None:
                        continue
                    parsed.append(
                        {
                            "expiry": expiry,
                            "right": str(right),
                            "strike": strike,
                            "ts": moment,
                            "close": close,
                            "vwap": positive(row.get("vw")),
                            "volume": whole(row.get("v")) or 0,
                            "trades": whole(row.get("n")) or 0,
                        }
                    )
        return out

    def get_option_ladder_tape(
        self,
        underlying: str,
        expiries: Sequence[date],
        strikes: Sequence[float],
        start: datetime,
        end: datetime,
    ) -> tuple[int, dict[str, list[dict[str, Any]]]]:
        """`get_option_tape` for every put and call at these strikes and expiries.

        Returns how many contracts were asked for beside what came back, because the
        vendor omits a contract that did not trade rather than saying so, and "three
        hundred asked, forty traded" is information a caller should keep.
        """
        ticker = underlying.strip().upper()
        contracts = [
            occ_symbol(ticker, expiry, right, strike)
            for expiry in expiries
            for strike in strikes
            for right in (Right.PUT, Right.CALL)
        ]
        return len(contracts), self.get_option_tape(contracts, start, end)


# ---------------------------------------------------------------------- parsing


def _trades(rows: Iterable[dict[str, Any]]) -> list[tuple[float, float]]:
    """Trades as (epoch seconds, price), without any that carry no usable price."""
    out = []
    for row in rows:
        stamp = _timestamp(row.get("t"))
        price = row.get("p")
        if stamp is not None and price and price > 0:
            out.append((stamp.timestamp(), float(price)))
    return out


def _timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def _event_date(value: Any) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def _bar(symbol: str, row: dict[str, Any], source: str) -> PriceBar:
    try:
        return PriceBar(
            symbol=symbol,
            ts=_timestamp(row["t"]),
            open=float(row["o"]),
            high=float(row["h"]),
            low=float(row["l"]),
            close=float(row["c"]),
            volume=whole(row.get("v")),
            fetched_at=datetime.now(UTC),
            source=source,
        )
    except (KeyError, TypeError, ValueError) as error:
        raise MalformedResponse(f"alpaca bar is missing a field: {row}") from error
