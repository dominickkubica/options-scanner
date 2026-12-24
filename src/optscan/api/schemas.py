"""Wire formats.

Separate from the domain models on purpose. The domain models are strict, frozen, and
carry things the browser has no use for; these are shaped for a table or a chart and
are allowed to flatten and rename. Keeping them apart means a UI change never pulls on
the models the analytics depend on.

Two rules that carry over from the domain side and matter more here, not less:

- Every payload that contains a number derived from market data also carries when that
  data was fetched. A dashboard is exactly where a stale number gets believed.
- None stays None. A missing greek serializes as null, never as zero, because a chart
  that draws zero for "unknown" is lying in a way nobody can see.
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

from optscan.analytics.price_light import Light


class ApiModel(BaseModel):
    """Base for everything on the wire."""

    model_config = ConfigDict(from_attributes=True)


class Provenance(ApiModel):
    """Where a payload's numbers came from and how old they are."""

    source: str
    fetched_at: datetime
    age_seconds: float
    stale: bool = Field(description="True once the data is older than the staleness limit.")


class HealthOut(ApiModel):
    status: str
    version: str
    provider: str
    realtime: bool = Field(description="Whether the configured provider quotes in real time.")
    delay_minutes: int | None = Field(
        default=None,
        description=(
            "Documented delay on this provider's quotes, in minutes. Null means the "
            "delay is unknown rather than zero: a vendor that does not publish one is "
            "not thereby real time."
        ),
    )
    live_enabled: bool = Field(
        default=False,
        description="Whether the live feed is configured to run at all.",
    )


class TapeOut(ApiModel):
    """Recent trades in one symbol as (epoch seconds, price), oldest first."""

    symbol: str
    trades: list[tuple[float, float]]
    #: Why the past is missing, when it is.
    note: str | None = None
    #: With `before`: whether older trades exist behind these ones.
    more: bool = False
    fetched_at: datetime


class LiveStatusOut(ApiModel):
    """The live feed's own condition.

    Reported whether or not data is flowing, because the case the UI most needs to get
    right is the one where nothing is arriving and the panels are quietly ageing.
    """

    state: str = Field(description="disabled, starting, live, idle, degraded, or stopped.")
    session: str = Field(description="Market session right now: pre, open, post, or closed.")
    source: str | None = None
    realtime: bool = False
    delay_minutes: int | None = None
    symbols: list[str] = Field(default_factory=list)
    last_cycle_at: datetime | None = None
    consecutive_failures: int = 0
    detail: str | None = Field(
        default=None,
        description="A sentence explaining the state, shown verbatim in the UI.",
    )
    poll_seconds: float | None = Field(
        default=None,
        description=(
            "Seconds to expect between cycles, or null when nothing is being polled. "
            "The UI marks a panel overdue against this rather than against a threshold "
            "of its own, so that a feed which died without closing its socket cannot "
            "keep looking live."
        ),
    )


class CatalogueEntryOut(ApiModel):
    """One symbol in the search results.

    `screenable` is the field that matters and it is not the same as `has_prices`.
    After a bulk price sync there are hundreds of symbols with a decade of bars and a
    handful with option chains, and only the second can produce a candidate.
    """

    symbol: str
    groups: list[str] = Field(default_factory=list)
    on_watchlist: bool = False
    has_prices: bool = False
    price_sessions: int = 0
    price_first: date | None = None
    price_last: date | None = None
    price_sources: list[str] = Field(default_factory=list)
    has_iv_history: bool = Field(
        default=False,
        description=(
            "Whether any vendor published an implied vol series for this symbol. Only "
            "imported downloads carry one, and it is what makes an IV rank possible."
        ),
    )
    last_capture: date | None = None
    screenable: bool = False
    status: str = ""
    #: Last stored close and the move into it, from daily bars rather than a quote.
    #: Dated on purpose: this is history, not a live price.
    last_close: float | None = None
    change_pct: float | None = None


class CatalogueOut(ApiModel):
    """Search results, plus the groups and totals the browser needs to render tabs."""

    entries: list[CatalogueEntryOut] = Field(default_factory=list)
    groups: dict[str, int] = Field(default_factory=dict)
    total_symbols: int = 0
    matched: int = 0
    universe_checked: date | None = None
    universe_note: str | None = Field(
        default=None,
        description=(
            "Set when the curated universe is old enough to have missed index changes. "
            "These groups are hand typed and notice nothing on their own."
        ),
    )


class HomeOut(ApiModel):
    """The landing page payload."""

    watchlist: list[CatalogueEntryOut] = Field(default_factory=list)
    groups: dict[str, int] = Field(default_factory=dict)
    total_symbols: int = 0
    with_prices: int = 0
    screenable: int = 0
    universe_note: str | None = None
    notes: list[str] = Field(default_factory=list)


class SignalOut(ApiModel):
    """One market condition, live or as recorded."""

    symbol: str
    kind: str
    session: str
    severity: int = 1
    message: str = ""
    value: float | None = None
    threshold: float | None = None
    price: float | None = None
    #: Set only on rows read back from the record, so the UI can tell a condition that
    #: holds right now from one that fired and was delivered at some point earlier.
    fired_at: str | None = None


class SignalsOut(ApiModel):
    """The signal panel payload."""

    signals: list[SignalOut] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)
    scanned: int = 0
    #: What could not be evaluated and why, rather than a short list with no explanation.
    notes: list[str] = Field(default_factory=list)


class SweepRowOut(ApiModel):
    """One strategy from the sweep. "before" and "after" are either side of the split."""

    strategy: str
    direction: str
    hold: int
    trades: int
    edge_before: float
    edge_after: float
    z_before: float
    z_after: float
    q_after: float | None
    annual_before: float
    annual_after: float
    sharpe_after: float
    drawdown_after: float
    invested: float
    verdict: str


class SweepAccountOut(ApiModel):
    annual: float
    volatility: float
    sharpe: float
    drawdown: float
    invested: float
    names: float


class SweepOut(ApiModel):
    """The last strategy sweep, best evidence first."""

    generated_at: datetime
    strategies: int
    symbols: int
    split: date
    first_day: date
    last_day: date
    #: The score the best of this many strategies reaches by luck, one time in twenty.
    luck_bar: float
    past_luck_bar: int
    #: Rank correlation between the two halves, over every strategy.
    carry: float
    relative: bool = False
    followed: int = 0
    beat_owning: int = 0
    #: Owning every name in equal parts, in each half.
    held: dict[str, SweepAccountOut]
    rows: list[SweepRowOut]
    seconds: float
    notes: list[str] = Field(default_factory=list)


class LeadOut(ApiModel):
    """One lead's paper record since its rules were fixed."""

    key: str
    title: str
    rule: str
    found: str
    since: date
    open: int
    closed: int
    weeks: int
    win_rate: float | None
    average: float | None
    over_benchmark: float | None
    t: float | None
    verdict: str
    holding: list[str] = Field(default_factory=list)


class LeadsOut(ApiModel):
    leads: list[LeadOut]
    min_weeks: int
    min_trades: int


class BacktestRuleOut(ApiModel):
    """One entry rule the UI may offer."""

    name: str
    label: str = ""
    about: str = ""
    params: dict = Field(default_factory=dict)


class BacktestStatsOut(ApiModel):
    trades: int = 0
    #: Independent calendar blocks, pooled across symbols. The real sample size, and
    #: usually far smaller than the trade count.
    effective_sample: int = 0
    mean_return: float = 0.0
    median_return: float = 0.0
    win_rate: float = 0.0
    total_return: float = 0.0
    best: float = 0.0
    worst: float = 0.0
    stdev: float = 0.0
    mean_bars_held: float = 0.0
    enough_to_claim: bool = False
    #: 95 percent block bootstrap interval on the mean, resampling calendar blocks.
    ci_low: float | None = None
    ci_high: float | None = None


class BacktestEdgeOut(ApiModel):
    strategy_mean: float = 0.0
    null_mean: float = 0.0
    edge: float = 0.0
    p_value: float = 1.0
    null_low: float = 0.0
    null_high: float = 0.0
    draws: int = 0
    null_spread: float = 0.0
    #: Blocks an edge this size needs to be found four times in five. None when the edge
    #: is not positive.
    blocks_needed: int | None = None


class BacktestYearOut(ApiModel):
    year: int
    trades: int = 0
    mean_return: float = 0.0
    win_rate: float = 0.0
    total_return: float = 0.0


class BacktestPointOut(ApiModel):
    date: str
    value: float


class BacktestOut(ApiModel):
    """A finished run. Deliberately without the trade rows: a decade across three
    hundred symbols is tens of thousands, and the UI charts the curve rather than the
    ledger."""

    stats: BacktestStatsOut | None = None
    edge: BacktestEdgeOut | None = None
    by_year: list[BacktestYearOut] = Field(default_factory=list)
    equity: list[BacktestPointOut] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    skipped: dict[str, str] = Field(default_factory=dict)
    strategy: dict = Field(default_factory=dict)
    seconds: float = 0.0


class EvidenceOut(ApiModel):
    """What was measured for a strategy. Travels with every idea, never on request."""

    edge: float = 0.0
    p_value: float = 1.0
    blocks: int = 0
    trades: int = 0
    net_return: float = 0.0
    tested_on: str = ""
    tested_at: str = ""
    cost_basis: str = ""
    caveats: list[str] = Field(default_factory=list)


class StrategyOut(ApiModel):
    key: str
    label: str = ""
    rationale: str = ""
    status: str = "provisional"
    strategy: dict = Field(default_factory=dict)
    evidence: EvidenceOut | None = None
    retest: EvidenceOut | None = Field(
        default=None, description="A later test of the same rule on data it had not seen."
    )


class SpreadPlanOut(ApiModel):
    """The call debit spread to buy for an oversold bounce trigger.

    A lead under forward test, not a validated trade, and `status` says so on every
    plan. Prices are per share; `max_loss` and `max_gain` are dollars per spread.
    """

    status: str
    symbol: str
    signal_session: str
    entry_session: str
    exit_session: str
    expiry: str
    dte: int
    spot: float
    iv: float
    long_strike: float
    long_contract: str | None = None
    short_strike: float
    short_contract: str | None = None
    width: float
    #: Mid of the spread from quotes when both legs have a two sided market, else a
    #: model estimate, and `quoted` says which.
    debit: float
    quoted: bool
    #: Long ask less short bid. Null without quotes.
    natural: float | None = None
    #: Mid + 5%, the study's base fill. Above `walk_away`, mid + 10%, the study's mean
    #: trade was about flat.
    limit: float
    walk_away: float
    max_loss: float
    max_gain: float
    market_too_wide: bool
    notes: list[str] = Field(default_factory=list)


class IdeaOut(ApiModel):
    """One symbol currently triggering one validated strategy."""

    symbol: str
    strategy: str
    label: str = ""
    session: str = ""
    price: float = 0.0
    #: Sessions since the trigger. These rules act on the next open, so an old one is a
    #: trade that has already been and gone.
    age: int = 0
    #: This symbol's own estimated round trip cost, which decides what the edge is worth
    #: on this particular name.
    cost_bp: float = 0.0
    horizon: int = 0
    direction: str = "long"
    #: Oversold bounce triggers only: what to buy, or why there is nothing to buy.
    spread_plan: SpreadPlanOut | None = None
    spread_plan_note: str | None = None


class IdeasOut(ApiModel):
    generated_at: str = ""
    ideas: list[IdeaOut] = Field(default_factory=list)
    #: Every strategy, including retired ones. A failure kept visible is what stops the
    #: next search being as credulous as the last.
    strategies: list[StrategyOut] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class NewsItemOut(ApiModel):
    """One story. Vendor text, carried through rather than interpreted."""

    id: int
    headline: str
    published_at: str
    wire: str = ""
    author: str = ""
    summary: str = ""
    url: str | None = None
    image: str | None = None
    symbols: list[str] = Field(default_factory=list)
    #: Whether the story looks like it is *about* this symbol rather than a list it
    #: appears in. A market wrap tagged with thirty tickers is not news about any of
    #: them, and the UI dims those rather than hiding them.
    primary: bool = True


class NewsOut(ApiModel):
    symbol: str
    items: list[NewsItemOut] = Field(default_factory=list)
    note: str | None = None


class BitcoinSecondsOut(ApiModel):
    """One second candles, oldest first. A second nothing traded in is left out."""

    rows: list[list[float]] = Field(description="[second, open, high, low, close, volume]")
    first: int | None = Field(description="The number of the first trade in them.")
    last: int | None = Field(description="And of the last, which live trades follow on from.")


class PriceLightOut(ApiModel):
    """Whether one side of a round is being sold at a decent price. Not which side wins."""

    light: Light
    why: str
    price: float | None = Field(description="Average paid a share for the stake, before the fee.")
    needs: float | None = Field(description="How often it must win to come out even.")
    past: float | None = Field(description="Average return of past buys at this price.")


class BitcoinRoundOut(ApiModel):
    length: str
    slug: str
    ends: int = Field(description="When the round closes, in epoch seconds.")
    up: PriceLightOut
    down: PriceLightOut


class BitcoinRoundsOut(ApiModel):
    read_at: float = Field(description="When the prices were read, in epoch seconds.")
    stake: float
    rounds: list[BitcoinRoundOut]


class RunOut(ApiModel):
    """Bitcoin's last fifteen minutes against the move the rule needs, in dollars."""

    at: float = Field(description="When it was read, or when the round opened.")
    price: float
    move: float
    needed: float
    side: str | None = Field(description="The side the rule bets, or null when it does not.")


class PaperBetOut(ApiModel):
    slug: str
    opens: int
    side: str
    move: float
    price: float | None = Field(description="Null when there was nothing to buy.")
    won: bool | None
    result: float | None = Field(description="Return on the stake after the fee.")


class BetRecordOut(ApiModel):
    settled: int
    open: int
    missed: int = Field(description="Triggers with no price to bet at.")
    won: float | None
    needed: float | None = Field(description="Share that had to win to come out even.")
    average: float | None
    profit: float


class BigRunOut(ApiModel):
    now: float
    watching: bool
    stake: float
    reading: RunOut | None = Field(description="The run as it stands.")
    signal: RunOut | None = Field(description="Set while a round it triggered on is played.")
    record: BetRecordOut
    recent: list[PaperBetOut]


class WatchlistOrderIn(ApiModel):
    """The pinned list, top to bottom."""

    symbols: list[str] = Field(max_length=500)


class WatchlistChangeOut(ApiModel):
    """What adding or removing a symbol actually did."""

    symbol: str
    on_watchlist: bool
    changed: bool
    note: str | None = Field(
        default=None,
        description=(
            "What the user needs to know next. Adding a symbol does not capture a "
            "chain: the earliest it can be screened is after the next snapshot run."
        ),
    )


class QuoteOut(ApiModel):
    """One symbol's headline price and the move into it.

    `last` is the regular session price -- live while the market is open, the official
    close after it. The extended hours print is a separate pair of fields rather than
    being folded in, because they are two different facts measured from two different
    baselines: the day move is against yesterday's close and the night move is against
    today's.
    """

    last: float
    change: float | None = None
    change_pct: float | None = None
    extended: float | None = Field(
        default=None,
        description="Last print outside 09:30-16:00, when there is one. Never merged into `last`.",
    )
    extended_change: float | None = Field(
        default=None,
        description="Extended hours move, measured from today's close rather than yesterday's.",
    )
    session_date: date | None = Field(
        default=None,
        description=(
            "The session `last` belongs to. For the first quarter hour of a day a delayed "
            "quote is still yesterday's, so today's move starts from `last` itself."
        ),
    )
    volume: int | None = None
    as_of: datetime | None = Field(
        default=None,
        description=(
            "When the venue stamped the freshest observation behind this price. Not "
            "when it was fetched. A price with no timestamp cannot be told apart from "
            "a stale one, which is the failure this field exists to prevent."
        ),
    )
    session: str | None = Field(
        default=None,
        description="Market session the timestamp falls in: pre, open, post or closed.",
    )
    realtime: bool = False
    feed: str | None = Field(
        default=None,
        description="Which feed produced this: a vendor feed name, or 'stored' for a fallback.",
    )
    delay_minutes: int | None = Field(
        default=None,
        description=(
            "This quote's own delay in minutes. On the quote rather than only on the "
            "envelope, because quotes travel: /watchlist carries them for the first "
            "paint, and a delayed price that arrives without its delay gets rendered "
            "as live. Null is unknown, never zero."
        ),
    )


class QuotesOut(ApiModel):
    """Live quotes for a set of symbols, and what to say if they are not live."""

    quotes: dict[str, QuoteOut] = Field(default_factory=dict)
    note: str | None = Field(
        default=None,
        description=(
            "Present when these are not live: no vendor configured, a vendor failure, "
            "or too many symbols to quote. Null means the numbers are as fresh as the "
            "entitlement allows."
        ),
    )
    delay_minutes: int | None = Field(
        default=None,
        description=(
            "The feed's documented delay. Null means unknown rather than zero: a "
            "vendor that publishes no delay is not thereby real time."
        ),
    )
    poll_seconds: float | None = Field(
        default=None,
        description="How often the client should re-ask, given the current session.",
    )


class WatchlistOut(ApiModel):
    symbols: list[str]
    captured: dict[str, date | None] = Field(
        default_factory=dict,
        description="Most recent stored session per symbol, or null if never captured.",
    )
    quotes: dict[str, QuoteOut] = Field(
        default_factory=dict,
        description=(
            "Last close and daily move per symbol, from stored bars. Absent for a "
            "symbol with no price history."
        ),
    )


class TermPointOut(ApiModel):
    expiry: date
    dte: int
    iv: float


class SkewPointOut(ApiModel):
    strike: float
    iv: float
    delta: float


class ExpirySummaryOut(ApiModel):
    expiry: date
    dte: int
    atm_iv: float | None
    contracts: int
    solved: int
    solve_rate: float
    expected_move: float | None = Field(
        default=None, description="One sigma move in price terms, market implied where possible."
    )
    straddle: float | None = None


class IvRankOut(ApiModel):
    """IV rank with the qualification attached, never on its own."""

    iv: float
    rank: float | None
    percentile: float | None
    confidence: str
    observations: int
    span_days: int
    caveat: str | None = None
    source_note: str | None = Field(
        default=None,
        description=(
            "Set when stored sessions from another vendor were excluded from the "
            "history. Two vendors' implied vols are not one series, so they are never "
            "pooled, and the exclusion is stated because it lowers the confidence."
        ),
    )


class SymbolSummaryOut(ApiModel):
    #: Why there is no iv_rank, when the reason is the capture rather than the history.
    #: Set only when iv_rank is null; the gauge renders this sentence in its place.
    iv_rank_note: str | None = None
    symbol: str
    spot: float
    session_date: date
    provenance: Provenance
    iv_rank: IvRankOut | None = None
    term_structure: list[TermPointOut] = Field(default_factory=list)
    backwardated: bool = False
    term_slope: float | None = None
    expiries: list[ExpirySummaryOut] = Field(default_factory=list)
    earnings_date: date | None = None
    ex_dividend_date: date | None = None
    events_checked: bool = Field(
        default=False,
        description=(
            "Whether the corporate calendar was reachable. False means the absence of "
            "an earnings date below says nothing, and the UI must not read it as clear."
        ),
    )
    events_note: str | None = None
    partial: bool = Field(
        default=False,
        description="True when at least one expiry failed to capture in this snapshot.",
    )


class ContractOut(ApiModel):
    """One row of the chain grid."""

    strike: float
    right: str
    contract_symbol: str | None = None
    bid: float | None = None
    ask: float | None = None
    mid: float | None = None
    last: float | None = None
    volume: int | None = None
    open_interest: int | None = None
    iv: float | None = None
    vendor_iv: float | None = None
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None
    liquidity: float | None = None
    in_the_money: bool | None = None
    reject_reason: str | None = Field(
        default=None,
        description="Why this contract has no implied vol. Null when it solved.",
    )


class ChainOut(ApiModel):
    symbol: str
    expiry: date
    dte: int
    spot: float
    atm_iv: float | None
    provenance: Provenance
    calls: list[ContractOut] = Field(default_factory=list)
    puts: list[ContractOut] = Field(default_factory=list)
    put_skew: list[SkewPointOut] = Field(default_factory=list)
    call_skew: list[SkewPointOut] = Field(default_factory=list)


class BarOut(ApiModel):
    """One candle, in the shape lightweight-charts wants."""

    time: str | int = Field(
        description=(
            "An ISO date for a daily bar, or epoch seconds for an intraday one. Both "
            "are shapes lightweight-charts accepts, and the distinction is not "
            "cosmetic: a date string identifies a session, so every intraday bar in "
            "one day would carry the same value and the library would collapse 78 "
            "five minute candles onto a single point. A series is one or the other "
            "throughout and never mixes them."
        )
    )
    open: float
    high: float
    low: float
    close: float
    volume: int | None = None


class HistoryOut(ApiModel):
    symbol: str
    bars: list[BarOut] = Field(default_factory=list)
    provenance: Provenance | None = None
    note: str | None = Field(
        default=None,
        description=(
            "Why there are no candles. An empty series without a stated reason would "
            "render as a blank panel that looks like a styling bug."
        ),
    )
    more: bool = Field(
        default=False,
        description="With `before`: whether older candles exist behind these ones.",
    )


class PositionLegOut(ApiModel):
    action: str
    right: str
    strike: float
    expiry: date
    quantity: int
    fill_price: float
    mark: float | None = None
    iv: float | None = None
    delta: float | None = None
    theta: float | None = None
    vega: float | None = None


class TriggerOut(ApiModel):
    """A condition that has become true. Never a recommendation.

    Phase 8 has not run, so nothing here has been validated against outcomes. The
    message says what changed and why it might matter, and stops.
    """

    kind: str
    message: str
    severity: int
    value: float | None = None
    threshold: float | None = None


class PositionOut(ApiModel):
    id: int
    symbol: str
    strategy: str | None = None
    expiry: date
    dte: int
    opened_at: datetime
    legs: list[PositionLegOut] = Field(default_factory=list)
    entry_credit: float
    net_credit: float
    exit_on: date | None = Field(
        default=None, description="The session whose close the position's plan exits at."
    )
    unrealized: float | None = Field(
        default=None,
        description="Null when any leg could not be marked. A partial mark is not a P/L.",
    )
    profit_fraction: float | None = Field(
        default=None, description="Share of maximum profit. Null for a debit position."
    )
    delta: float | None = None
    theta: float | None = None
    vega: float | None = None
    beta_weighted_delta: float | None = None
    tested: bool = False
    marks_complete: bool = True
    triggers: list[TriggerOut] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class PortfolioOut(ApiModel):
    """Every open position and what they add up to.

    The greeks are null unless every position could be marked, while the profit total
    is a sum over whatever priced. That asymmetry is deliberate: an incomplete profit
    is still the profit of the positions in it, but a delta that silently omits a
    position gets used to size a hedge.
    """

    positions: list[PositionOut] = Field(default_factory=list)
    asof: date
    reference: str = "SPY"
    unrealized: float = 0.0
    unmarked: int = 0
    delta: float | None = None
    theta: float | None = Field(
        default=None, description="Dollars of decay per calendar day if nothing moves."
    )
    vega: float | None = None
    beta_weighted_delta: float | None = Field(
        default=None,
        description=(
            "Dollars of reference symbol exposure. Null when any position lacks a "
            "usable beta, which needs enough overlapping history to estimate a slope."
        ),
    )
    notes: list[str] = Field(default_factory=list)
    disclaimer: str = (
        "Triggers say a condition became true. They are not advice, and none of them "
        "has been validated against outcomes."
    )


class LevelOut(ApiModel):
    """One horizontal line on the price chart.

    `strength` is deliberately only comparable against other levels of the same kind.
    A swing level's strength restates a p-value, a volume node's is a share of the
    busiest bin, and a round number's is a constant standing in for the fact that
    nothing was measured. The UI groups by kind rather than sorting them together.
    """

    price: float
    kind: str
    strength: float
    touches: int = 0
    first_touch: date | None = None
    last_touch: date | None = None
    p_value: float | None = Field(
        default=None,
        description=(
            "Probability of seeing at least this many touches by chance, given how "
            "much time price actually spent in this band. Null for kinds where there "
            "is no count to test."
        ),
    )
    expected_touches: float | None = Field(
        default=None,
        description=(
            "Touches chance alone would have produced here. Sent so the UI can show "
            "5 against 1.6 expected rather than a bare 5, which reads as far more "
            "evidence than it is."
        ),
    )
    distance: float | None = Field(
        default=None, description="Signed distance from spot as a fraction. Positive is above."
    )


class BollingerOut(ApiModel):
    middle: float
    upper: float
    lower: float
    width: float


class ConeBandOut(ApiModel):
    deviations: float
    low: float
    high: float


class ConePointOut(ApiModel):
    """One expiry's projected band, from that expiry's own implied volatility."""

    expiry: date
    dte: int
    sigma: float
    bands: list[ConeBandOut] = Field(default_factory=list)


class HistogramBinOut(ApiModel):
    low: float
    high: float
    probability: float


class DistributionOut(ApiModel):
    """Simulated terminal prices for one expiry."""

    expiry: date
    dte: int
    sigma: float
    paths: int
    median: float
    mode: float | None = None
    quantiles: dict[str, float] = Field(default_factory=dict)
    bins: list[HistogramBinOut] = Field(default_factory=list)


class CandidateStrikeOut(ApiModel):
    """A short strike the screener surfaced, for drawing against the levels."""

    strike: float
    right: str
    strategy: str
    expiry: date
    dte: int
    probability_of_profit: float | None = None
    short_delta: float | None = Field(
        default=None,
        description=(
            "Absolute delta of the short leg nearest to being tested. On a two sided "
            "structure this is NOT the net position delta, which nets to near zero and "
            "says nothing about assignment risk."
        ),
    )
    net_delta: float | None = Field(
        default=None,
        description="Which way the whole position leans. Null for single sided structures.",
    )
    credit: float | None = None
    score: float | None = None


class LevelsOut(ApiModel):
    """Everything the one chart needs: price, levels, cone, and candidate strikes.

    Two provenances on purpose, because this payload mixes two ages and the phase's own
    rule is that a screen must never do that silently. The bars are fetched at request
    time; the implied volatilities behind the cone and the strikes come from the last
    stored capture, which may be hours or days old.
    """

    symbol: str
    spot: float
    session_date: date
    bars_provenance: Provenance | None = None
    chain_provenance: Provenance
    bars: list[BarOut] = Field(default_factory=list)
    levels: list[LevelOut] = Field(default_factory=list)
    moving_averages: dict[str, float] = Field(default_factory=dict)
    bollinger: BollingerOut | None = None
    atr: float | None = None
    realized_vol: float | None = Field(
        default=None,
        description="Annualized close to close realized volatility over the recent window.",
    )
    implied_vol: float | None = Field(
        default=None,
        description="At the money implied vol nearest the realized vol window, for comparison.",
    )
    variance_risk_premium: float | None = Field(
        default=None,
        description=(
            "Implied minus realized, in volatility points. What a premium seller is "
            "being paid for. Null when either side could not be computed."
        ),
    )
    sessions: int = 0
    swing_candidates: int = Field(
        default=0,
        description=(
            "Swing levels clustered and tested. Reported alongside how many survived, "
            "because no levels and no candidates are different facts."
        ),
    )
    cone: list[ConePointOut] = Field(default_factory=list)
    distribution: DistributionOut | None = None
    candidates: list[CandidateStrikeOut] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class LegOut(ApiModel):
    action: str
    right: str
    strike: float
    expiry: date
    quantity: int
    #: Both sides, so a card can be checked against what would actually fill. Every
    #: credit here is quoted at mid, which is fair value by definition rather than a
    #: price anyone gets, and without these there is no way to see how much of it the
    #: spread would eat.
    bid: float | None = None
    ask: float | None = None
    mid: float | None = None
    iv: float | None = None
    delta: float | None = None


class ScoreComponentsOut(ApiModel):
    premium: float
    value: float | None = None
    iv_rank: float | None
    liquidity: float
    probability: float
    event_risk: float


class OpportunityOut(ApiModel):
    """A ranked candidate, flattened for a table."""

    id: str = Field(description="Stable within one scan, for expanding a row.")
    symbol: str
    strategy: str
    expiry: date
    dte: int
    legs: list[LegOut]
    underlying_price: float

    credit: float
    max_profit: float
    max_loss: float | None
    capital: float | None
    commission: float
    return_on_capital: float | None
    annualized_return: float | None

    probability_of_profit: float | None
    probability_of_touch: float | None
    #: Average dollars a contract at expiry on the option market's own odds, after paying
    #: the spread. Compare plays with it; it is not a forecast.
    expected_value: float | None = None
    expected_return: float | None = None
    #: Share of the time a capped position must win to break even. None when uncapped.
    breakeven_win_rate: float | None = None
    #: Absolute delta of the short leg nearest to being tested. Deliberately NOT the net
    #: position delta: on a condor the two shorts cancel to near zero, which describes
    #: the lean and says nothing about assignment risk.
    short_delta: float | None
    net_delta: float | None = None
    #: Strike distance on a defined risk structure. Max loss is width minus credit, so
    #: without it the stated max loss cannot be checked.
    width: float | None = None

    iv: float | None
    iv_rank: float | None
    iv_confidence: str | None
    liquidity_score: float | None

    has_earnings: bool
    early_assignment_risk: bool
    warnings: list[str] = Field(default_factory=list)

    score: float
    components: ScoreComponentsOut


class NearMissOut(ApiModel):
    """A candidate one check group away from passing the screen.

    `blocker` is the single gate standing in the way. `enters_screen_in_days` is only
    populated when that gate is the DTE ceiling, because that is the one blocker that
    clears on its own: a 74 day contract under a 60 day ceiling is tradeable in 14
    days and nothing has to change for it to be. Every other blocker needs the market
    to move, so a countdown there would be a promise the screen cannot make.
    """

    opportunity: OpportunityOut
    blocker: str
    enters_screen_in_days: int | None = None


class RejectionOut(ApiModel):
    reason: str
    count: int


class ScanOut(ApiModel):
    opportunities: list[OpportunityOut] = Field(default_factory=list)
    considered: int = 0
    passed: int = 0
    rejections: list[RejectionOut] = Field(default_factory=list)
    symbols_scanned: list[str] = Field(default_factory=list)
    symbols_failed: dict[str, str] = Field(default_factory=dict)
    stale: dict[str, float] = Field(
        default_factory=dict, description="Quote age in seconds, per symbol."
    )
    events_checked: bool = Field(
        default=False,
        description=(
            "Whether the earnings exclusion actually ran. When false the screen is "
            "weaker than the same config run from the CLI, and saying so is the only "
            "way that difference is visible."
        ),
    )
    max_dte: int | None = Field(
        default=None,
        description=(
            "The screen's DTE ceiling, echoed so the UI can name it instead of "
            "hardcoding it. It was hardcoded as 60 in the near miss heading and went "
            "stale the day the band moved to 0-45, which is the whole argument for "
            "sending it."
        ),
    )
    near_misses: list[NearMissOut] = Field(
        default_factory=list,
        description=(
            "Candidates blocked by exactly one gate. Empty unless near_miss=true was "
            "requested, which is not the same as there being none."
        ),
    )
    #: The weight on each score component, so a card can show what its score is made of.
    weights: dict[str, float] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    disclaimer: str = (
        "Scores sort a list for review. Settled past plays have about broken even, high "
        "scores included, so a high score is not a reason to expect a profit."
    )


class GapOut(ApiModel):
    kind: str
    symbol: str
    expiry: date
    strike: float | None
    right: str | None
    description: str
    magnitude: float
    executability: str
    actionable: bool
    caveats: list[str] = Field(default_factory=list)


class GapsOut(ApiModel):
    gaps: list[GapOut] = Field(default_factory=list)
    symbols_scanned: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    disclaimer: str = (
        "Candidates for human review, not edge. Every flag here is more likely to be a "
        "stale quote, an uncrossable spread, or a dividend than a mispricing."
    )


class PayoffLegIn(ApiModel):
    """One leg of a position the browser wants a payoff diagram for.

    Deliberately carries no prices. The strike, right, expiry, and direction are the
    user's choice; the mid and the implied vol are looked up server side from the same
    solved snapshot everything else on the page came from. A browser that could post
    its own prices could post a payoff for a position nobody could enter.
    """

    action: str = Field(description="buy or sell")
    right: str = Field(description="C or P")
    strike: float = Field(gt=0.0)
    quantity: int = Field(default=1, gt=0)


class PayoffRequest(ApiModel):
    symbol: str
    expiry: date
    legs: list[PayoffLegIn] = Field(min_length=1)
    price_range: float | None = Field(
        default=None, gt=0.0, le=1.0, description="Fraction of spot to draw either side."
    )


class PayoffPointOut(ApiModel):
    price: float
    at_expiry: float
    at_now: float | None = None


class PayoffOut(ApiModel):
    points: list[PayoffPointOut]
    breakevens: list[float]
    max_profit: float | None
    max_loss: float | None
    spot: float
    net_credit: float
    legs: list[LegOut] = Field(
        default_factory=list,
        description="The legs as priced, so the diagram can be checked against its inputs.",
    )
    dte: int = 0
    provenance: Provenance | None = None
    note: str | None = Field(
        default=None,
        description="Set when the T+0 curve could not be drawn, with the reason.",
    )


class IntervalOut(ApiModel):
    """A proportion and its interval, carrying both sample sizes.

    `observations` and `clusters` are both present on purpose. The proportion is
    computed per row and the interval is widened to the cluster count, so a reader
    given only one of the two numbers cannot tell which one the interval belongs to.
    """

    value: float
    low: float
    high: float
    observations: int
    clusters: int


class EstimateOut(ApiModel):
    """A mean in dollars, with an interval built from the spread between clusters."""

    value: float
    low: float | None
    high: float | None
    observations: int
    clusters: int
    indistinguishable_from_zero: bool = Field(
        description=(
            "Whether zero sits inside the interval. When true, a positive mean has not "
            "been shown to be positive and must not be presented as an edge."
        )
    )


class DayPointOut(ApiModel):
    day: date
    profit: float
    trades: int
    clusters: int
    cumulative: float


class BreakdownOut(ApiModel):
    key: str
    trades: int
    clusters: int
    win_rate: IntervalOut | None = None
    total_profit: float
    mean_profit: float
    reportable: bool = Field(
        description="False when the group has too few independent clusters to mean anything."
    )


class ImportResultOut(ApiModel):
    """What one statement upload did.

    `duplicate` is as important as `inserted` and is shown rather than hidden: brokers
    export date ranges, so every download after the first overlaps the last, and "457
    rows, 25 new" is the only way to tell a working import from one that did nothing.
    """

    parsed: int
    inserted: int
    duplicate: int
    first_date: str | None = None
    last_date: str | None = None
    detail: str


class JournalLegOut(ApiModel):
    right: str | None = None
    strike: float | None = None
    side: str
    size: float
    open_price: float | None = None
    close_price: float | None = None
    cash: float
    expired: bool = False


class JournalPositionOut(ApiModel):
    """One position as it was placed: legs grouped. See `analytics/positions.py`.

    Not `PositionOut`, which is the tracked position on the Positions page: that one is
    entered by hand and monitored live, this one is derived from broker fills."""

    key: str
    symbol: str
    expiry: date | None = None
    opened_at: date
    closed_at: date | None = None
    is_open: bool
    strategy: str
    strategy_guess: str
    guess_confident: bool
    dte_at_entry: int | None = None
    dte_class: str
    held_days: int | None = None
    weekday: str
    units: float
    #: Net per unit, positive for a credit received.
    entry_price: float | None = None
    #: Net per unit to close, positive for a debit paid.
    exit_price: float | None = None
    opening_cash: float
    closing_cash: float
    fees: float
    realized: float | None = None
    max_loss: float | None = None
    r_multiple: float | None = None
    close_multiple: float | None = None
    planned_exit: float | None = None
    exit_slippage: float | None = None
    #: "HH:MM" on the trader's clock (Pacific), or None. Never estimated.
    entry_time: str | None = None
    exit_time: str | None = None
    time_source: str | None = None
    notes: str | None = None
    tags: list[str] = Field(default_factory=list)
    #: Raised by the journal itself, as opposed to tags the trader chose.
    flags: list[str] = Field(default_factory=list)
    screenshots: list[int] = Field(default_factory=list)
    vix: float | None = None
    trend: str | None = None
    account: float | None = None
    legs: list[JournalLegOut] = Field(default_factory=list)


class WeekdayOut(BreakdownOut):
    avg_credit: float | None = None


class StreaksOut(ApiModel):
    #: Positive for a run of wins, negative for a run of losses.
    current: int = 0
    longest_win: int = 0
    longest_loss: int = 0


class StopReportOut(ApiModel):
    planned_multiple: float
    stopped: int = 0
    mean_multiple: float | None = None
    worst_multiple: float | None = None
    beyond_stop: int = 0
    planned_exits: int = 0
    mean_slippage: float | None = None


class SizingPointOut(ApiModel):
    key: str
    day: date
    risk: float
    account: float | None = None
    share: float | None = None


class SizingOut(ApiModel):
    points: list[SizingPointOut] = Field(default_factory=list)
    #: "share" of the account once a starting balance is set, "dollars" until then.
    basis: str = "dollars"
    median_risk: float | None = None
    after_win_risk: float | None = None
    after_win_n: int = 0
    after_loss_risk: float | None = None
    after_loss_n: int = 0
    starting_balance: float | None = None
    net_deposits: float = 0.0


class BookOut(ApiModel):
    """Everything reported over positions rather than symbol-days."""

    positions: list[JournalPositionOut] = Field(default_factory=list)
    by_strategy: list[BreakdownOut] = Field(default_factory=list)
    by_dte_class: list[BreakdownOut] = Field(default_factory=list)
    by_weekday: list[WeekdayOut] = Field(default_factory=list)
    by_tag: list[BreakdownOut] = Field(default_factory=list)
    by_vix: list[BreakdownOut] = Field(default_factory=list)
    by_trend: list[BreakdownOut] = Field(default_factory=list)
    by_entry_time: list[BreakdownOut] = Field(default_factory=list)
    by_exit_time: list[BreakdownOut] = Field(default_factory=list)
    r_expectancy: EstimateOut | None = None
    day_streaks: StreaksOut = Field(default_factory=StreaksOut)
    position_streaks: StreaksOut = Field(default_factory=StreaksOut)
    stops: StopReportOut
    sizing: SizingOut = Field(default_factory=SizingOut)
    timed: int = 0
    stop_multiple: float
    mistake_tags: list[str] = Field(default_factory=list)
    #: Choices for the filter controls, from the whole account rather than the filtered
    #: set, so choosing one filter does not empty the others.
    filters: dict[str, list[str]] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    #: Plain-English findings, keyed by the panel they sit under. See analytics/insights.
    insights: dict[str, list[str]] = Field(default_factory=dict)


class AnnotationIn(ApiModel):
    key: str
    strategy: str | None = None
    notes: str | None = None
    tags: list[str] = Field(default_factory=list)
    planned_exit: float | None = None
    entry_time: str | None = None
    exit_time: str | None = None


class BalanceIn(ApiModel):
    starting_balance: float | None = None


class ScreenshotOut(ApiModel):
    id: int
    key: str


class RegimeOut(ApiModel):
    stored: int
    first: date | None = None
    last: date | None = None
    detail: str


class ViewOut(ApiModel):
    """The journal's capped view: no trade counted above the median 1R. Never saved."""

    capped: bool = False
    #: The median 1R, in dollars: the most any trade is counted as having risked.
    cap_risk: float | None = None
    #: How many closed trades risked more than that and were scaled down.
    capped_trades: int = 0
    #: The real total for the same filters, before any of this.
    actual_total: float = 0.0


class JournalOut(ApiModel):
    """Journal style reporting over settled candidates.

    Not a record of trades taken. See `analytics/journal.py`: every row here is a
    candidate the screen surfaced and `optscan resolve` settled at expiry, with no
    fill, no slippage and no early management.
    """

    trades: int
    clusters: int
    settlement_dates: int
    wins: int
    losses: int
    scratches: int
    win_rate: IntervalOut | None = None
    expectancy: EstimateOut | None = None
    avg_win: float | None = None
    avg_loss: float | None = None
    profit_factor: float | None = Field(
        default=None,
        description="None when nothing lost, which is undefined rather than infinite.",
    )
    total_profit: float
    max_drawdown: float
    best_day: DayPointOut | None = None
    worst_day: DayPointOut | None = None
    days: list[DayPointOut] = Field(default_factory=list)
    by_strategy: list[BreakdownOut] = Field(default_factory=list)
    by_symbol: list[BreakdownOut] = Field(default_factory=list)
    by_dte: list[BreakdownOut] = Field(default_factory=list)
    by_score: list[BreakdownOut] = Field(default_factory=list)
    book: BookOut | None = None
    view: ViewOut | None = None
    reportable: bool = Field(
        description="False when the whole sample is under the cluster minimum for a claim."
    )
    notes: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------------
# Open interest and gamma levels
# --------------------------------------------------------------------------------


class GexLevelOut(ApiModel):
    """One named price level, with how far spot is from it.

    The distances are computed here rather than in the browser so that every level on
    the card is measured against the same spot. The panel shows five levels and a
    reader compares them to each other; two of them measured against a price that
    changed between renders would be a comparison of two different moments.
    """

    price: float
    #: Signed dollars from spot. Negative is below.
    distance: float
    distance_pct: float
    #: Contracts held at the level, where the level is a strike. None for max pain and
    #: the zero-gamma level, which are derived prices rather than places people hold.
    open_interest: int | None = None


class GexStrikeOut(ApiModel):
    """One strike's open interest either side, and its gamma exposure."""

    strike: float
    call_oi: int
    put_oi: int
    call_gex: float | None = None
    put_gex: float | None = None
    net_gex: float | None = Field(
        default=None,
        description="Null when no side of this strike could be priced. Never 0.0 for unknown.",
    )


class ExpiryChoiceOut(ApiModel):
    """An expiry the selector may offer, with the DTE it would be traded at."""

    expiry: date
    dte: int


class GexOut(ApiModel):
    """Open interest structure and dealer gamma for one expiry selection.

    Two ages again, and they are further apart here than anywhere else in the app.
    Spot is seconds old. **Open interest is a settlement figure published overnight**,
    so every level built from it describes where contracts stood at the prior close,
    however fresh the chain fetch around it looks. `open_interest_as_of` is the session
    the counts belong to and the panel says so in words.
    """

    symbol: str
    #: What the chain vendor was asked for. Differs for an index: SPX is listed as ^SPX.
    vendor_symbol: str
    spot: float
    spot_source: str = Field(
        description="Which price this is: the delayed quote feed, or the chain's own underlying."
    )
    expiry: date
    dte: int
    #: Every expiry the vendor lists, for the selector.
    expiries: list[ExpiryChoiceOut] = Field(default_factory=list)
    #: Set when the request aggregated a window rather than a single expiry.
    within_days: int | None = None
    #: The expiries actually folded in, which is what the levels describe.
    expiries_used: list[date] = Field(default_factory=list)

    strikes: list[GexStrikeOut] = Field(default_factory=list)
    total_gex: float | None = Field(
        default=None,
        description="Net dealer gamma in dollars per 1% move. Null when nothing could be priced.",
    )
    call_wall: GexLevelOut | None = None
    put_wall: GexLevelOut | None = None
    pin: GexLevelOut | None = None
    max_pain: GexLevelOut | None = None
    zero_gamma: GexLevelOut | None = None
    regime: str = Field(description="dampened, volatile, or unknown.")

    priced_oi: int = 0
    total_oi: int = 0

    chain_provenance: Provenance
    #: The session the open interest counts belong to, which is the prior close.
    open_interest_as_of: date | None = None
    quote_as_of: datetime | None = None
    market_state: str = Field(description="The session state when this was built.")
    notes: list[str] = Field(default_factory=list)
