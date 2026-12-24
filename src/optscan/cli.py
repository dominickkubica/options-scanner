"""Command line entry point.

Thin by design: every command resolves settings, boots logging, and calls into a
module that is testable without a terminal.
"""

from __future__ import annotations

import argparse
import json
import threading
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path

from optscan import __version__
from optscan.config import REPO_ROOT, Settings, get_settings
from optscan.logging import configure_logging, get_logger
from optscan.screener.config import ScreenConfig

#: Commands whose runs are logged, so `optscan health` can say whether the work has
#: happened. Exactly the scheduled jobs: logging `status` or `config` would bury the
#: rows that matter under rows nobody asked about.
TRACKED_JOBS = frozenset(
    {
        "snapshot",
        "capture",
        "prices",
        "record",
        "resolve",
        "backup",
        "manage",
        "signals",
        "conditions",
        "leads",
    }
)


def job_key(args: argparse.Namespace) -> str | None:
    """The scheduled job a command line belongs to, or None when it is not one.

    Not always the verb. The universe capture runs `snapshot --universe`, and logging
    it under the verb filed its success as the watchlist capture's: a missed 15:45
    watchlist run, the one loss this project cannot buy back, read as OK because the
    15:50 universe run had written a row. `prices` runs `prices sync` and was never
    logged at all, so health called a working job missing every day.
    `tests/test_job_keys.py` parses every scheduled job's own command line and checks
    it lands on that job's key, so the two cannot drift apart again.
    """
    if args.command == "snapshot":
        return "capture" if getattr(args, "universe", None) is not None else "snapshot"
    if args.command == "prices":
        return "prices" if getattr(args, "prices_command", None) == "sync" else None
    return args.command if args.command in TRACKED_JOBS else None


#: Where the signal listing changes colour. Presentation only: the severities
#: themselves live in `analytics.signals`, and these mirror them rather than deciding
#: anything.
SIGNAL_URGENT = 4
SIGNAL_NOTABLE = 3

#: Imported at module scope only for the argument parser's `choices`. Everything else
#: the backtest needs is imported inside the handler, so `optscan status` does not pay
#: for the analytics stack.
from optscan.analytics.backtest import DEFAULT_COST  # noqa: E402
from optscan.jobs.backtest import MODES, SIGNIFICANT  # noqa: E402
from optscan.jobs.ideas import DEFAULT_FRESHNESS_DAYS  # noqa: E402
from optscan.jobs.search import (  # noqa: E402
    DEFAULT_FINALISTS,
    DEFAULT_TRAIN_SHARE,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="optscan",
        description="Options selling scanner. Ranks and displays, never places orders.",
    )
    parser.add_argument("--version", action="version", version=f"optscan {__version__}")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Print resolved configuration and exit without creating directories.",
    )

    sub = parser.add_subparsers(dest="command")

    snapshot = sub.add_parser(
        "snapshot",
        help="Capture option chains for the watchlist. Safe to run more than once a day.",
    )
    snapshot.add_argument(
        "--symbol",
        action="append",
        dest="symbols",
        metavar="TICKER",
        help="Capture this symbol instead of the watchlist. Repeatable.",
    )
    snapshot.add_argument(
        "--universe",
        nargs="*",
        default=None,
        metavar="GROUP",
        help=(
            "Capture the universe groups from universe.yaml instead of the watchlist. "
            "No names means every group. This is what builds option chain history for "
            "symbols the screener does not scan: a chain not captured today cannot be "
            "captured later, and the watchlist is deliberately smaller than the set "
            "worth keeping history for."
        ),
    )
    snapshot.add_argument(
        "--provider",
        default=None,
        help=(
            "Override the configured provider for this run. A few hundred symbols "
            "needs one with a published rate limit; yfinance throttles silently and "
            "would take the capture down with it."
        ),
    )
    snapshot.add_argument(
        "--force",
        action="store_true",
        help="Capture even when the market is closed. The mark will be stale.",
    )
    snapshot.add_argument(
        "--recapture",
        action="store_true",
        help="Capture again even if this session was already captured.",
    )

    watchlist = sub.add_parser("watchlist", help="Inspect and edit the watchlist.")
    watchlist_sub = watchlist.add_subparsers(dest="watchlist_command", required=True)
    watchlist_sub.add_parser("list", help="Print the watchlist.")
    wl_add = watchlist_sub.add_parser("add", help="Add symbols.")
    wl_add.add_argument("symbols", nargs="+", metavar="TICKER")
    wl_remove = watchlist_sub.add_parser("remove", help="Remove symbols.")
    wl_remove.add_argument("symbols", nargs="+", metavar="TICKER")

    scan = sub.add_parser("scan", help="Rank premium selling candidates.")
    scan.add_argument(
        "--symbol",
        action="append",
        dest="symbols",
        metavar="TICKER",
        help="Scan this symbol instead of the watchlist. Repeatable.",
    )
    scan.add_argument(
        "--watchlist",
        default="default",
        help="Named watchlist to scan. Only 'default' exists so far.",
    )
    scan.add_argument(
        "--live",
        action="store_true",
        help="Fetch fresh chains instead of using the most recent stored snapshot.",
    )
    scan.add_argument("--limit", type=int, default=20, help="Rows to print.")
    scan.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Screen config YAML. Defaults to screen.yaml beside the repo root.",
    )
    scan.add_argument("--gaps", action="store_true", help="Also print flagged mispricings.")
    scan.add_argument(
        "--explain",
        action="store_true",
        help="Show the score breakdown and warnings for each row.",
    )
    scan.add_argument(
        "--no-events",
        action="store_true",
        help="Skip the corporate calendar fetch. Faster, and blind to earnings.",
    )

    config_cmd = sub.add_parser("config", help="Print the effective screen configuration.")
    config_cmd.add_argument("--config", type=Path, default=None, help="Config YAML to load.")

    serve = sub.add_parser("serve", help="Run the dashboard API, and the built UI if present.")
    serve.add_argument("--host", default=None, help="Defaults to api_host in config.")
    serve.add_argument("--port", type=int, default=None, help="Defaults to api_port in config.")
    serve.add_argument(
        "--lan",
        action="store_true",
        help=(
            "Listen on every interface so a phone on the same wifi can reach it, and "
            "print the address to open. This app has no login: everyone on the network "
            "can read your positions and journal. Off by default for that reason."
        ),
    )
    serve.add_argument(
        "--reload",
        action="store_true",
        help="Restart on source changes. Development only.",
    )

    status = sub.add_parser("status", help="Market state, watchlist size, recent captures.")
    status.add_argument("--runs", type=int, default=10, help="How many recent runs to show.")

    health = sub.add_parser(
        "health",
        help="Are the recurring jobs actually running? Every day one is missed is permanent.",
    )
    health.add_argument(
        "--quiet",
        action="store_true",
        help="Print only what needs attention, and exit 1 if anything does.",
    )

    # Positions. Entry is manual and the fill price is required, because it is the one
    # number the tool cannot reconstruct and the one every P/L is measured against.
    signals = sub.add_parser(
        "signals",
        help="Scan every symbol for market conditions worth knowing about.",
    )
    signals.add_argument(
        "symbols",
        nargs="*",
        help="Symbols to scan. Defaults to every symbol with stored price history.",
    )
    signals.add_argument(
        "--group",
        help="Scan one universe group instead, by name.",
    )
    signals.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Evaluate and print without delivering or recording. A preview that "
            "consumed the suppression would leave the real run silent."
        ),
    )
    signals.add_argument(
        "--min-severity",
        type=int,
        default=None,
        help=(
            "Deliver at or above this severity. Default 3: level breaks and the two "
            "composites. Below that a signal waits in the dashboard rather than "
            "chasing anyone."
        ),
    )
    signals.add_argument(
        "--all",
        action="store_true",
        help="Print every signal found, not just the ones that would be delivered.",
    )
    signals.add_argument(
        "--recent",
        type=int,
        metavar="DAYS",
        help="Instead of scanning, print what has already fired in the last DAYS.",
    )

    backtest = sub.add_parser(
        "backtest",
        help="Run a strategy against stored history and report what the answer is worth.",
    )
    backtest.add_argument(
        "--list-rules",
        action="store_true",
        help="Print the entry rules and their parameters, then exit.",
    )
    backtest.add_argument("--name", default="unnamed", help="Label for the run.")
    backtest.add_argument("--entry", default="every_bar", help="Entry rule name.")
    backtest.add_argument(
        "--param",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Entry rule parameter. Repeatable.",
    )
    backtest.add_argument("--symbols", nargs="*", default=[], help="Symbols to test.")
    backtest.add_argument("--group", help="A universe group instead of symbols.")
    backtest.add_argument(
        "--mode",
        default="underlying",
        choices=MODES,
        help=(
            "underlying trades the stock. The option modes model the entry credit from "
            "stored vendor implied vol and settle exactly against the real close, and "
            "they refuse any symbol with no stored IV history."
        ),
    )
    backtest.add_argument("--direction", default="long", choices=("long", "short"))
    backtest.add_argument("--horizon", type=int, default=21, help="Bars held.")
    backtest.add_argument("--target", type=float, help="Take profit, as a fraction.")
    backtest.add_argument("--stop", type=float, help="Stop loss, as a fraction.")
    backtest.add_argument("--cost", type=float, default=DEFAULT_COST, help="Round trip cost.")
    backtest.add_argument("--dte", type=int, default=30, help="Option mode: days to expiry.")
    backtest.add_argument(
        "--offset", type=float, default=0.05, help="Option mode: how far out of the money."
    )
    backtest.add_argument(
        "--width",
        type=float,
        default=0.05,
        help=(
            "Spread modes: distance between the strikes, as a fraction of spot. In the "
            "spread modes --horizon caps the sessions held, --target closes once that "
            "share of the stake is captured and --stop once that share is lost, both "
            "filled the session after the trigger rather than on it."
        ),
    )
    backtest.add_argument(
        "--slippage",
        type=float,
        default=0.05,
        help="Option mode: fraction of the credit given up to the spread.",
    )
    backtest.add_argument("--draws", type=int, default=500, help="Null draws.")
    backtest.add_argument("--seed", type=int, default=0)
    backtest.add_argument(
        "--sweep",
        metavar="KEY=V1,V2,V3",
        help=(
            "Try several values of one entry parameter. Reports the winner alongside "
            "what the best of that many cells is worth by chance, which is the only "
            "reading of a sweep that survives contact with statistics."
        ),
    )
    backtest.add_argument(
        "--spec", help="Read the whole strategy from a JSON file instead of flags."
    )
    backtest.add_argument("--save", help="Write the full result to a JSON file.")
    backtest.add_argument(
        "--json",
        action="store_true",
        help="Print the result as JSON rather than a table.",
    )
    backtest.add_argument("--trades", action="store_true", help="Also print every trade.")

    search = sub.add_parser(
        "search",
        help=(
            "Search a grid of strategies on part of history and test the winners on the "
            "rest. The out-of-sample column is the only one that is evidence."
        ),
    )
    search.add_argument("--symbols", nargs="*", default=[], help="Symbols to search.")
    search.add_argument("--group", help="A universe group instead of symbols.")
    search.add_argument(
        "--train-share",
        type=float,
        default=DEFAULT_TRAIN_SHARE,
        help="Share of history to search on. The rest is held out.",
    )
    search.add_argument(
        "--finalists",
        type=int,
        default=DEFAULT_FINALISTS,
        help=(
            "Candidates carried to the holdout. Each one is another chance at a fluke, "
            "so more is not better."
        ),
    )
    search.add_argument("--horizons", nargs="*", type=int, default=[5, 21, 63])
    search.add_argument("--draws", type=int, default=500, help="Null draws for the finalists.")
    search.add_argument("--cost", type=float, default=DEFAULT_COST)
    search.add_argument(
        "--folds",
        type=int,
        default=0,
        help=(
            "Walk forward over this many test windows instead of one holdout. Each "
            "window's winner is chosen only from the data before it."
        ),
    )
    search.add_argument("--top", type=int, default=12, help="Candidates to print.")
    search.add_argument("--json", action="store_true")

    sweep = sub.add_parser(
        "sweep",
        help=(
            "Score tens of thousands of strategies at once, rank them on the early years "
            "and check them on the later ones. About a minute."
        ),
    )
    sweep.add_argument("--split", type=date.fromisoformat, help="First day of the later years.")
    sweep.add_argument(
        "--relative",
        action="store_true",
        help="Score stock picking alone: each trade against the average name that day.",
    )
    sweep.add_argument("--top", type=int, default=15, help="Strategies to print.")
    sweep.add_argument(
        "--no-save", action="store_true", help="Leave the dashboard's copy as it is."
    )
    sweep.add_argument("--json", action="store_true")

    leads = sub.add_parser(
        "leads",
        help="Trade every lead on paper with today's quotes and print the record so far.",
        description=(
            "Applies each lead's fixed rules to every new session, opens and closes at the "
            "bad side of the stored quotes, and keeps the score. Places no orders. Safe to "
            "run any number of times, and catches up on missed days."
        ),
    )
    leads.add_argument("--report", action="store_true", help="Print the record, change nothing.")
    leads.add_argument(
        "--weekly-sweep",
        action="store_true",
        help="Also rerun the strategy sweep when the saved one is a week old.",
    )

    ideas = sub.add_parser(
        "ideas",
        help=(
            "Symbols triggering a strategy that survived validation, with the evidence "
            "for that strategy attached."
        ),
    )
    ideas.add_argument("--symbols", nargs="*", default=[], help="Limit to these symbols.")
    ideas.add_argument(
        "--freshness",
        type=int,
        default=DEFAULT_FRESHNESS_DAYS,
        help=(
            "Sessions a trigger may be old and still listed. These rules act on the "
            "next open, so an older one has already been and gone."
        ),
    )
    ideas.add_argument(
        "--provisional",
        action="store_true",
        help="Also list strategies whose evidence is mixed or not confirmed.",
    )
    ideas.add_argument(
        "--evidence",
        action="store_true",
        help="Print the full record for every strategy, including the retired ones.",
    )
    ideas.add_argument("--json", action="store_true")
    ideas.add_argument(
        "--no-plans",
        action="store_true",
        help="Skip the call debit spread plans, and the chain fetches they need.",
    )

    position = sub.add_parser("position", help="Track positions you actually hold.")
    position_sub = position.add_subparsers(dest="position_command", required=True)

    position_sub.add_parser("list", help="Open positions with their profit and greeks.")

    pos_add = position_sub.add_parser(
        "add",
        help="Record a position you opened.",
        description=(
            "Legs are given as ACTION:RIGHT:STRIKE:FILL, for example sell:P:700:5.20. "
            "Repeat --leg for a spread. Every leg needs the price you actually got, "
            "not the mid it was showing."
        ),
    )
    pos_add.add_argument("symbol", help="Underlying symbol.")
    pos_add.add_argument("--expiry", required=True, help="Expiry, YYYY-MM-DD.")
    pos_add.add_argument(
        "--leg",
        action="append",
        required=True,
        metavar="ACTION:RIGHT:STRIKE:FILL",
        help="Repeatable. sell:P:700:5.20",
    )
    pos_add.add_argument("--quantity", type=int, default=1, help="Contracts per leg.")
    pos_add.add_argument("--commission", type=float, default=0.0, help="Paid to open.")
    pos_add.add_argument("--strategy", default=None, help="Optional label, e.g. cash_secured_put.")
    pos_add.add_argument("--note", default=None)
    pos_add.add_argument(
        "--exit-on", default=None, help="Session whose close the plan exits at, YYYY-MM-DD."
    )
    pos_add.add_argument(
        "--from-idea",
        action="store_true",
        help=(
            "Attach today's spread plan for this symbol from the ideas list: labels it "
            "call_debit_spread, sets the planned exit, and keeps the plan for the "
            "forward test. Refuses when the symbol has no current plan."
        ),
    )

    sub.add_parser(
        "forward-test",
        help="The spread plans you actually took: fills and outcomes against the plan.",
    )

    pos_plan = position_sub.add_parser(
        "plan", help="Attach a strategy, a planned exit or a plan to a stored position."
    )
    pos_plan.add_argument("id", type=int)
    pos_plan.add_argument("--strategy", default=None)
    pos_plan.add_argument("--exit-on", default=None, help="YYYY-MM-DD.")
    pos_plan.add_argument(
        "--plan-json", type=Path, default=None, help="A JSON file holding the plan as printed."
    )

    pos_close = position_sub.add_parser("close", help="Mark a position closed.")
    pos_close.add_argument("id", type=int)
    pos_close.add_argument(
        "--value",
        type=float,
        required=True,
        help="Net cash to close, credit positive. Paying 2.00 to buy back is -200.",
    )
    pos_close.add_argument("--commission", type=float, default=0.0)

    pos_delete = position_sub.add_parser(
        "delete",
        help="Remove a position entered by mistake. Not the same as closing one.",
    )
    pos_delete.add_argument("id", type=int)

    # Validation. Recording has to start on day one for the same reason the IV history
    # did: a candidate never logged when it was scored cannot be settled later.
    record = sub.add_parser(
        "record",
        help="Score the watchlist and log every candidate for later validation.",
    )
    record.add_argument("--config", type=Path, default=None, help="Config YAML to load.")
    record.add_argument("--symbols", nargs="*", default=None, help="Defaults to the watchlist.")
    record.add_argument(
        "--limit",
        type=int,
        default=None,
        help=(
            "Log only the top N. Off by default and biases the study when used: "
            "recording only what the score already likes cannot test the score."
        ),
    )

    resolve = sub.add_parser(
        "resolve",
        help="Settle logged candidates whose expiry has passed, from the underlying close.",
    )
    resolve.add_argument(
        "--offline",
        action="store_true",
        help="Skip the provider. Nothing can be settled without price history.",
    )
    resolve.add_argument(
        "--recheck",
        action="store_true",
        help="Redo the arithmetic on settled candidates at their recorded prices.",
    )

    conditions_cmd = sub.add_parser(
        "conditions",
        help="Record today's gamma, levels and indicators, one row per symbol.",
        description=(
            "Writes every condition a later study might filter on. This exists because "
            "no historical per-strike open interest is available anywhere, so gamma, "
            "the zero-gamma level and the walls cannot be backtested and can only be "
            "recorded forward. Run it daily; ask it questions in a few months."
        ),
    )
    conditions_cmd.add_argument(
        "--symbol",
        action="append",
        dest="symbols",
        metavar="TICKER",
        help="Defaults to the watchlist. Repeatable.",
    )
    conditions_cmd.add_argument(
        "--coverage",
        action="store_true",
        help="Print what is held per symbol instead of recording anything.",
    )

    validate_cmd = sub.add_parser(
        "validate",
        help="Report whether the score actually separates outcomes.",
    )
    validate_cmd.add_argument(
        "--buckets",
        type=int,
        default=4,
        help="Score buckets. Quartiles by default: deciles need far more data than exists.",
    )

    manage = sub.add_parser(
        "manage",
        help="Mark every open position, evaluate triggers, and send new alerts.",
    )
    manage.add_argument("--config", type=Path, default=None, help="Config YAML to load.")
    manage.add_argument(
        "--quiet",
        action="store_true",
        help="Evaluate and print without delivering alerts. Does not consume the once-only send.",
    )
    manage.add_argument(
        "--offline",
        action="store_true",
        help=(
            "Skip the provider. Positions still mark from stored snapshots; beta "
            "weighting and the event triggers are reported as unchecked."
        ),
    )

    sub.add_parser(
        "backup",
        help="Copy the database and mirror the captures to the backup directory.",
    )

    shortcut = sub.add_parser(
        "shortcut",
        help="Put a Desktop shortcut that opens the dashboard, no terminal needed.",
    )
    shortcut.add_argument(
        "--remove",
        action="store_true",
        help="Take the shortcut off the Desktop again.",
    )

    schedule = sub.add_parser(
        "schedule",
        help="Print or install the Windows Task Scheduler entries for the recurring jobs.",
    )
    schedule.add_argument(
        "--install",
        action="store_true",
        help="Actually register the scheduled tasks. Without this they are only printed.",
    )
    schedule.add_argument(
        "jobs",
        nargs="*",
        default=None,
        help=(
            "Which jobs to install. Defaults to the ones that protect history it is "
            "impossible to rebuild: snapshot, record, resolve."
        ),
    )

    import_cmd = sub.add_parser(
        "import",
        help="Import a broker activity export into the ledger.",
        description=(
            "Reads a broker statement and appends its rows to the ledger. Safe to run "
            "on overlapping exports: rows already held are counted and skipped, so "
            "importing this month's download after last month's adds only what is new."
        ),
    )
    import_cmd.add_argument("path", help="Path to the exported CSV.")
    import_cmd.add_argument(
        "--broker",
        default="robinhood",
        choices=["robinhood"],
        help="Which broker's export format this is. Default: robinhood.",
    )
    import_cmd.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse and report, without writing anything to the ledger.",
    )

    import_history = sub.add_parser(
        "import-history",
        help="Import a Market Chameleon daily export, including its IV30 history.",
        description=(
            "Reads a downloaded daily history file and stores it as that vendor's own "
            "series. The reason this exists is the IV30 column: no provider this tool "
            "can reach publishes historical implied volatility, so IV rank has been "
            "unavailable since the project started. One file is twelve years of it.\n\n"
            "The format has no symbol column. The ticker comes from the filename and "
            "is printed before anything is written; pass --symbol to override it. "
            "Safe to re-run: sessions already held are counted and skipped, and any "
            "that disagree are reported rather than overwritten."
        ),
    )
    import_history.add_argument(
        "path",
        help="A downloaded CSV, or a directory of them to import in one go.",
    )
    import_history.add_argument(
        "--symbol",
        default=None,
        help=(
            "Which ticker this file is. Defaults to the one in the filename. Required "
            "when the filename does not carry one, because the file itself does not."
        ),
    )
    import_history.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse and report, without writing anything.",
    )

    prices = sub.add_parser(
        "prices",
        help="Bulk daily price history for named symbol universes.",
        description=(
            "Fetches daily bars for many symbols at once and stores them per vendor. "
            "Keeps three volume fields, not one: shares, trade count and VWAP, because "
            "30 million shares in 500,000 prints and the same volume in 5,000 are very "
            "different sessions and volume alone cannot tell them apart.\n\n"
            "Safe to re-run: sessions already held are counted and skipped."
        ),
    )
    prices_sub = prices.add_subparsers(dest="prices_command", required=True)

    prices_sync = prices_sub.add_parser("sync", help="Fetch and store history.")
    prices_sync.add_argument(
        "groups",
        nargs="*",
        default=None,
        metavar="GROUP",
        help="Universe groups from universe.yaml. Defaults to all of them.",
    )
    prices_sync.add_argument(
        "--symbol",
        action="append",
        dest="symbols",
        metavar="TICKER",
        help="Sync this symbol instead of a group. Repeatable.",
    )
    prices_sync.add_argument(
        "--provider",
        default=None,
        help=(
            "Override the configured provider for this run. Bulk history needs one "
            "that takes many symbols per request; the default cannot, and says so."
        ),
    )
    prices_sync.add_argument(
        "--days",
        type=int,
        default=None,
        help="Calendar days of history. Defaults to ten years.",
    )

    prices_sub.add_parser("groups", help="List the universe groups and their sizes.")

    map_cmd = sub.add_parser(
        "map",
        help="Regenerate or check the wiring map (MAP.md, map/).",
        description=(
            "The facts half of the map is generated from the code into map/generated/; "
            "the notes in map/notes.md are pinned to a hash of each item's facts. "
            "tests/test_map.py runs the same checks as `map check`."
        ),
    )
    map_sub = map_cmd.add_subparsers(dest="map_command", required=True)
    map_sub.add_parser("generate", help="Rewrite map/generated/ from the code.")
    map_sub.add_parser("check", help="Report stale, missing or dead map entries.")
    map_stamp = map_sub.add_parser(
        "stamp",
        help="Mark notes as re-read: rewrite their fact hash to the current one.",
    )
    map_stamp.add_argument("keys", nargs="*", help="Note keys, e.g. table:daily_condition.")
    map_stamp.add_argument(
        "--all",
        action="store_true",
        help="Stamp every stale note. Only after reading every one of them.",
    )

    premium = sub.add_parser(
        "premium",
        help="The short premium study: credit spreads and condors on intraday option trades.",
        description=(
            "Replays put credit spreads, call credit spreads and iron condors on QQQ and "
            "SPY from Alpaca's one minute option trades, February 2024 onward. Trade "
            "prices, never quotes: the vendor has no historical quotes, so every fill "
            "is a modelled spread around a mark, and every result says so."
        ),
    )
    premium_sub = premium.add_subparsers(dest="premium_command", required=True)
    premium_sync = premium_sub.add_parser(
        "sync",
        help="Fetch and cache intraday option trades. Resumable; held sessions are skipped.",
    )
    premium_sync.add_argument(
        "--symbol",
        action="append",
        dest="symbols",
        metavar="TICKER",
        help="Defaults to QQQ and SPY, which list an expiry every session. Repeatable.",
    )
    premium_sync.add_argument("--start", help="First session, YYYY-MM-DD. Default 2024-02-01.")
    premium_sync.add_argument("--end", help="Last session, YYYY-MM-DD. Default the last one.")
    premium_sync.add_argument(
        "--width",
        type=float,
        default=0.03,
        help="How far past the day's range the strike ladder reaches, as a fraction.",
    )
    premium_sync.add_argument(
        "--horizon",
        type=int,
        default=1,
        help="Expiries beyond the session's own to fetch. 1 covers 0 and 1 DTE.",
    )
    premium_study = premium_sub.add_parser(
        "study",
        help=(
            "Run the grid: stop policy and profit target by DTE, put and call side by "
            "trend, every result at every fill assumption."
        ),
    )
    premium_study.add_argument(
        "--symbol", action="append", dest="symbols", metavar="TICKER", help="Default QQQ, SPY."
    )
    premium_study.add_argument("--start", help="First session, YYYY-MM-DD.")
    premium_study.add_argument("--end", help="Last session, YYYY-MM-DD.")
    premium_study.add_argument(
        "--dte", type=int, nargs="+", default=[0, 1], help="Days to expiry at entry, 0 and 1."
    )
    premium_study.add_argument(
        "--delta", type=float, default=0.20, help="Short strike |delta| at entry."
    )
    premium_study.add_argument("--width", type=float, default=2.0, help="Wing width, dollars.")
    premium_study.add_argument(
        "--minute", type=int, default=30, help="Entry, in minutes after the open. 30 is 10:00."
    )
    premium_study.add_argument(
        "--k",
        type=float,
        nargs="+",
        default=[0.0, 0.25, 0.5, 1.0],
        help="Share of the modelled half spread paid per leg, each way. Reported at each.",
    )
    premium_study.add_argument(
        "--fit-spreads",
        action="store_true",
        help="Refit the spread model from the stored captures before running.",
    )
    premium_study.add_argument("--json", action="store_true", help="Print every cell as JSON.")
    premium_study.add_argument("--save", help="Also write every cell as JSON to this file.")
    premium_sub.add_parser(
        "reconcile",
        help=(
            "Replay your own QQQ and SPY 0DTE fills against the study's marks, to see "
            "which fill assumption your real fills actually match."
        ),
    )

    sub.add_parser(
        "history",
        help="What downloaded vendor history is held, per symbol.",
        description=(
            "Coverage of the imported daily histories: how many sessions, how many "
            "carry an implied vol, and whether that is enough for a rank."
        ),
    )

    fill_times = sub.add_parser(
        "import-fill-times",
        help="Put times on imported fills from Robinhood's order history. You log in.",
        description=(
            "The Robinhood CSV has dates only. This logs in to Robinhood in this terminal "
            "(you type the username, password and verification), reads the order "
            "history, and matches each execution to its ledger row. Only the times are "
            "kept; no session or credential is stored."
        ),
    )
    fill_times.add_argument(
        "--dry-run", action="store_true", help="Match and report without saving anything."
    )

    trades = sub.add_parser(
        "trades",
        help="Realized results from the imported broker ledger.",
        description=(
            "What the account actually did, derived from imported statements. This is "
            "real fills, unlike `validate`, which measures the screen held to expiry."
        ),
    )
    trades.add_argument("--symbol", default=None, help="Only this underlying.")
    trades.add_argument("--limit", type=int, default=20, help="Round trips to list. Default 20.")

    return parser


def startup(settings: Settings, *, create_dirs: bool = True) -> None:
    """Boot sequence shared by every command and, later, the API server."""
    configure_logging(settings)
    log = get_logger("optscan.startup")

    if create_dirs:
        settings.ensure_dirs()

    log.info("optscan starting", version=__version__, **settings.safe_summary())


def _cmd_snapshot(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.jobs.snapshot import run_snapshot
    from optscan.providers import get_provider
    from optscan.universe import UniverseError, load_universe

    symbols = args.symbols
    if args.universe is not None:
        try:
            symbols = load_universe().symbols(*args.universe)
        except UniverseError as error:
            print(str(error))
            return 1
        label = ", ".join(args.universe) if args.universe else "every group"
        print(f"Capturing {len(symbols)} symbols ({label}).")

    provider = None
    if args.provider:
        # Built here rather than inside the job so a bad name fails before the market
        # calendar check, the directory creation and the first request.
        provider = get_provider(settings.model_copy(update={"provider": args.provider}))

    report = run_snapshot(
        settings,
        symbols=symbols,
        force=args.force,
        skip_existing=not args.recapture,
        provider=provider,
    )

    if report.skipped_reason:
        print(f"Skipped: {report.skipped_reason}")
        return 0

    print(f"Session {report.session_date}")
    for result in report.results:
        if result.ok:
            flag = " (partial)" if result.partial else ""
            print(
                f"  ok    {result.symbol:<6} {result.expiries:>3} expiries "
                f"{result.contracts:>5} contracts{flag}"
            )
        elif result.no_options:
            # Not a failure, and the exit code does not count it: see SnapshotReport.
            print(f"  none  {result.symbol:<6} no listed options in range, skipped")
        else:
            print(f"  FAIL  {result.symbol:<6} {result.error}")

    if not report.results:
        print("  nothing to do: every symbol was already captured for this session")
    return 1 if report.failed else 0


def _cmd_watchlist(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.storage import db

    with db.session(settings.sqlite_path) as conn:
        db.seed_watchlist(conn, settings.default_watchlist)

        if args.watchlist_command == "add":
            for symbol in args.symbols:
                try:
                    added = db.add_symbol(conn, symbol)
                except ValueError as error:
                    # Refused rather than stored: a stored symbol becomes a snapshot
                    # write path, and the capture job would write wherever it pointed.
                    print(f"refused: {error}")
                    return 1
                print(f"{'added' if added else 'already present'}: {symbol.upper()}")
        elif args.watchlist_command == "remove":
            for symbol in args.symbols:
                removed = db.remove_symbol(conn, symbol)
                print(f"{'removed' if removed else 'not present'}: {symbol.upper()}")

        symbols = db.list_watchlist(conn)

    print(f"watchlist ({len(symbols)}): {', '.join(symbols) if symbols else 'empty'}")
    return 0


def _screen_config(settings: Settings, path: Path | None) -> ScreenConfig:
    """Load the screen config from an explicit path, or the repo default if present."""
    from optscan.config import REPO_ROOT
    from optscan.screener.config import DEFAULT_CONFIG_FILENAME

    return ScreenConfig.load(path or (REPO_ROOT / DEFAULT_CONFIG_FILENAME))


def _cmd_scan(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.jobs.scan import STALE_AFTER_HOURS, run_scan

    if args.watchlist != "default":
        print(f"Unknown watchlist {args.watchlist!r}. Only 'default' exists so far.")
        return 1

    config = _screen_config(settings, args.config)
    result, inputs = run_scan(
        settings,
        config,
        symbols=args.symbols,
        live=args.live,
        with_events=not args.no_events,
    )

    if inputs.missing:
        print(
            f"No data for: {', '.join(inputs.missing)}. "
            "Run `optscan snapshot` first, or pass --live."
        )
    for symbol, message in result.symbols_failed.items():
        print(f"Failed: {symbol}: {message}")

    for symbol, age_seconds in sorted(result.stale_symbols.items()):
        hours = age_seconds / 3600.0
        if hours > STALE_AFTER_HOURS:
            print(f"Stale: {symbol} quotes are {hours:.1f} hours old.")

    # Rescored across the symbols actually being compared, for the same reason the
    # dashboard does it: a component only some symbols can compute makes the ones
    # without it look better, because the missing weight is renormalized into the
    # average of their other components. Display only; the record job does not.
    result.rank(config=config)

    rows = result.top(args.limit)
    if not rows:
        print("No candidates passed the screen.")
        print(f"  {result.tally.summary()}")
        return 0

    print()
    print(
        f"{'symbol':<7}{'expiry':<12}{'strategy':<20}{'legs':<18}"
        f"{'credit':>7}{'profit':>8}{'capital':>9}{'ann':>7}{'POP':>6}"
        f"{'delta':>7}{'liq':>5}{'score':>7}"
    )
    print("-" * 113)
    for opportunity in rows:
        legs = "/".join(f"{leg.strike:g}{leg.right}" for leg in opportunity.legs)
        annualized = (
            f"{opportunity.annualized_return:.0%}"
            if opportunity.annualized_return is not None
            else "n/a"
        )
        pop = (
            f"{opportunity.probability_of_profit:.0%}"
            if opportunity.probability_of_profit is not None
            else "n/a"
        )
        delta = f"{opportunity.short_delta:.2f}" if opportunity.short_delta is not None else "n/a"
        liquidity = (
            f"{opportunity.liquidity_score:.2f}"
            if opportunity.liquidity_score is not None
            else "n/a"
        )
        capital = (
            f"{opportunity.capital:>9,.0f}" if opportunity.capital is not None else f"{'n/a':>9}"
        )
        print(
            f"{opportunity.symbol:<7}{opportunity.expiry!s:<12}"
            f"{opportunity.strategy.value:<20}{legs:<18}"
            f"{opportunity.credit:>7.2f}{opportunity.max_profit:>8.0f}{capital}"
            f"{annualized:>7}{pop:>6}{delta:>7}{liquidity:>5}{opportunity.score:>7.3f}"
        )
        if args.explain:
            parts = ", ".join(
                f"{name}={value:.2f}" if value is not None else f"{name}=n/a"
                for name, value in opportunity.components.as_dict().items()
            )
            print(f"         {parts}")
            for warning in opportunity.warnings:
                print(f"         ! {warning}")

    print()
    print(f"  {result.tally.summary()}")
    if result.opportunities and len(result.opportunities) > len(rows):
        print(f"  showing {len(rows)} of {len(result.opportunities)}")

    if args.gaps:
        _print_gaps(result)

    print()
    print("  Profit and capital are dollars per contract, net of modelled commissions.")
    print("  Scores sort a list for review. Settled past plays have about broken even.")
    return 0


def _print_gaps(result) -> None:
    if not result.gaps:
        print("\n  No gaps flagged.")
        return

    print(f"\n  Gaps flagged: {len(result.gaps)}")
    for gap in result.gaps[:10]:
        marker = "*" if gap.actionable else " "
        print(f"  {marker} [{gap.kind.value}] {gap.symbol} {gap.expiry}: {gap.description}")
        if not gap.actionable:
            print(f"      not actionable: {gap.executability.value}")
        for caveat in gap.caveats[:2]:
            print(f"      caveat: {caveat}")


def _cmd_config(settings: Settings, args: argparse.Namespace) -> int:
    print(_screen_config(settings, args.config).to_yaml())
    return 0


def _cmd_serve(settings: Settings, args: argparse.Namespace) -> int:
    """Start uvicorn against the app factory.

    The import is deferred like every other command's, so `optscan status` does not
    pay for FastAPI. Nothing here reads the network beyond binding a local port.
    """
    import uvicorn

    from optscan.api.deps import frontend_dist, keep_warm, record_bitcoin, watch_big_runs
    from optscan.api.routers.ideas import warm_ideas
    from optscan.console import Console
    from optscan.jobs.launcher import (
        ALL_INTERFACES,
        firewall_command,
        lan_address,
        port_is_taken,
        stale_server_warning,
    )

    console = Console.for_stream(settings.color_mode)
    port = args.port or settings.api_port
    host = args.host or (ALL_INTERFACES if args.lan else settings.api_host)

    # Checked before anything is printed, because the consequence is that half of
    # what follows will be about a process this one is not.
    if port_is_taken(port):
        print(console.bad(stale_server_warning(port)))
        print()

    print(f"API on http://{host}:{port}/api/health")
    if frontend_dist() is None:
        print("No built frontend. Run `npm run dev` in frontend/ and open http://localhost:5173")
    else:
        print(f"Dashboard on http://{host}:{port}/")

    if host == ALL_INTERFACES:
        address = lan_address()
        print()
        if address:
            print(f"  On your phone, same wifi:  http://{address}:{port}/")
        else:
            print("  Could not work out this machine's network address. `ipconfig` will.")
        # Loud, once, every time. The exposure is the whole point of the flag and it is
        # not obvious from a URL that anything changed.
        print(
            console.bad(
                "  No login exists on this app. Anyone on this network can open your "
                "positions,\n  journal and imported broker P/L."
            )
        )
        print()
        print("  If the phone cannot connect, Windows Firewall is blocking the port.")
        print("  Run this once, in an ADMIN PowerShell:")
        print(f"    {firewall_command(port)}")
        print()

    if not args.reload:
        record_bitcoin()
        watch_big_runs(settings)
        # Daemon, so stopping the server never waits for it.
        threading.Thread(
            target=keep_warm, args=(settings, [lambda: warm_ideas(settings)]), daemon=True
        ).start()

    uvicorn.run(
        "optscan.api.app:app",
        host=host,
        port=port,
        reload=args.reload,
        log_config=None,
        # An open tab holds a live stream that never ends by itself. Without a limit,
        # stopping the server waits for every browser to be closed first.
        timeout_graceful_shutdown=3,
    )
    return 0


def _cmd_status(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.console import Console, pad
    from optscan.jobs.health import check, needs_attention
    from optscan.jobs.snapshot import describe_state
    from optscan.market_calendar import session_date_for
    from optscan.storage import db

    console = Console.for_stream(settings.color_mode)
    now = datetime.now(UTC)
    print(f"provider     {settings.provider}")
    print(f"market       {describe_state(settings, now)}")
    session = session_date_for(now, settings.market_calendar, settings.market_timezone)
    print(f"session      {session or 'none right now'}")
    print(f"capture at   {settings.snapshot_time_local} {settings.market_timezone}")
    print(f"data         {settings.data_path}")

    with db.session(settings.sqlite_path) as conn:
        db.seed_watchlist(conn, settings.default_watchlist)
        symbols = db.list_watchlist(conn)
        runs = db.recent_runs(conn, args.runs)

    # The headline, because a status page that reports the watchlist and not whether
    # the jobs ran is reassuring about the wrong thing.
    urgent = needs_attention(check(settings, now=now))
    if urgent:
        summary = console.bad(f"{len(urgent)} needing attention")
        names = ", ".join(item.key for item in urgent)
        print(f"jobs         {summary}: {names}. Run optscan health.")
    else:
        print(f"jobs         {console.good('all running')}")

    print(f"watchlist    {len(symbols)}: {', '.join(symbols) if symbols else 'empty'}")
    print(f"recent runs  {len(runs)}")
    for row in runs:
        if row["error"]:
            status = console.bad("FAIL")
        elif row["partial"]:
            status = console.warn("partial")
        else:
            status = console.good("ok")
        detail = row["error"] or f"{row['expiries']} expiries, {row['contracts']} contracts"
        print(f"  {row['session_date']}  {row['symbol']:<6} {pad(status, 7)} {detail}")
    return 0


def _cmd_backup(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.jobs.backup import run_backup

    del args
    result = run_backup(settings)

    if not result.ok:
        for note in result.notes:
            print(f"  {note}")
        return 1

    print(f"database   {result.database}  ({result.database_bytes / 1024:.0f} KB, verified)")
    print(
        f"snapshots  {result.files_copied} copied "
        f"({result.bytes_copied / 1024:.0f} KB), {result.files_present} already there"
    )
    if result.rotated:
        print(
            f"rotated    {len(result.rotated)} old copies removed, keeping {settings.backup_keep}"
        )
    for note in result.notes:
        print(f"  note: {note}")
    return 0


def _parse_params(pairs: list[str]) -> dict:
    """KEY=VALUE strings into typed parameters.

    Numbers are parsed as numbers, because a threshold that arrived as the string "30"
    would compare as a string against a float and silently never fire.
    """
    out: dict = {}
    for pair in pairs:
        if "=" not in pair:
            raise ValueError(f"--param needs KEY=VALUE, got {pair!r}")
        key, _, raw = pair.partition("=")
        try:
            out[key] = int(raw) if raw.lstrip("-").isdigit() else float(raw)
        except ValueError:
            out[key] = raw
    return out


def _strategy_from(args: argparse.Namespace):
    from optscan.jobs.backtest import Strategy

    if args.spec:
        import json as json_module

        payload = json_module.loads(Path(args.spec).read_text(encoding="utf-8"))
        return Strategy.from_dict(payload)

    return Strategy(
        name=args.name,
        symbols=[s.upper() for s in args.symbols],
        group=args.group,
        entry=args.entry,
        entry_params=_parse_params(args.param),
        direction=args.direction,
        horizon=args.horizon,
        target=args.target,
        stop=args.stop,
        cost=args.cost,
        mode=args.mode,
        dte=args.dte,
        offset=args.offset,
        width=args.width,
        slippage=args.slippage,
        draws=args.draws,
        seed=args.seed,
    )


def _cmd_ideas(settings: Settings, args: argparse.Namespace) -> int:
    import json as json_module

    from optscan.console import Console
    from optscan.jobs.ideas import REGISTRY, Status, as_report, find_ideas, spread_plans

    console = Console.for_stream(settings.color_mode)
    ideas, notes = find_ideas(
        settings,
        [s.upper() for s in args.symbols] or None,
        freshness=args.freshness,
        include_provisional=args.provisional,
    )

    plans = None if args.no_plans else spread_plans(settings, ideas)

    if args.json:
        print(json_module.dumps(as_report(ideas, notes, plans=plans), indent=2))
        return 0

    if args.evidence:
        for item in REGISTRY:
            tone = console.good if item.status is Status.SUPPORTED else console.warn
            print(f"  {tone(item.status.value.upper()):<12} {item.label}")
            print(f"    {item.rationale}")
            evidence = item.evidence
            print(
                f"    edge {evidence.edge:+.2%}  p={evidence.p_value:.3f}  "
                f"{evidence.blocks} blocks  net {evidence.net_return:+.2%} per trade"
            )
            print(f"    tested on {evidence.tested_on}")
            print(f"    costs: {evidence.cost_basis}")
            for caveat in evidence.caveats:
                print(f"    - {caveat}")
            if item.retest:
                again = item.retest
                print(
                    f"    tested again {again.tested_at}: edge {again.edge:+.2%}  "
                    f"p={again.p_value:.3f}  {again.blocks} blocks  net {again.net_return:+.2%}"
                )
                print(f"    on {again.tested_on}")
                for caveat in again.caveats:
                    print(f"    - {caveat}")
            print()
        return 0

    if ideas:
        print(
            f"  {'symbol':<7} {'triggered':<12} {'age':>6} {'price':>9} "
            f"{'cost':>8} {'hold':>5}  strategy"
        )
        for idea in ideas:
            age = "today" if idea.age == 0 else f"{idea.age}d ago"
            print(
                f"  {idea.symbol:<7} {idea.session.isoformat():<12} {age:>6} "
                f"{idea.price:>9.2f} {idea.cost * 10_000:>6.0f}bp "
                f"{idea.horizon:>4}d  {idea.strategy_key}"
            )
            _print_spread_plan((plans or {}).get(idea.symbol), console)
        print()
        if plans:
            print(
                console.dim(
                    "  Spread plans are a lead under forward test, not a validated trade: "
                    "the bounce is provisional on the stock, and this expression missed its "
                    "pre-registered gate. Max loss is the whole debit."
                )
            )

    for note in notes:
        print(console.warn(note))

    # The evidence never travels separately from the list. A screen of tickers with no
    # numbers attached is the artefact this whole command exists to avoid producing.
    for item in REGISTRY:
        if item.status is not Status.SUPPORTED:
            continue
        evidence = item.evidence
        print(
            console.dim(
                f"  {item.label}: edge {evidence.edge:+.2%} at p={evidence.p_value:.3f} "
                f"on {evidence.blocks} independent blocks, netting "
                f"{evidence.net_return:+.2%} a trade after costs. Tested on "
                f"{evidence.tested_on}. Run with --evidence for the caveats."
            )
        )
    return 0


def _print_spread_plan(plan: dict | None, console) -> None:
    """One trigger's call debit spread, as the order you would place.

    The fill guidance is printed as prominently as the strikes because the overnight
    study found the fill, not the signal, decides whether this trade makes money.
    """
    if plan is None:
        return
    if "refused" in plan:
        print(console.dim(f"           no spread plan: {plan['refused']}"))
        return
    source = "mid" if plan["quoted"] else "model est."
    print(
        f"           BUY {plan['long_strike']:g}C / SELL {plan['short_strike']:g}C "
        f"exp {plan['expiry']} ({plan['dte']}d)  at the {plan['entry_session']} open"
    )
    print(
        f"           debit {plan['debit']:.2f} ({source})  limit {plan['limit']:.2f}  "
        f"walk away above {plan['walk_away']:.2f}  max loss ${plan['max_loss']:,.0f}"
    )
    print(f"           close at the {plan['exit_session']} close, win or lose")
    if plan["market_too_wide"]:
        print(console.warn(f"           quoted market too wide: natural {plan['natural']:.2f}"))
    for note in plan["notes"]:
        print(console.dim(f"           - {note}"))


def _walk_forward(settings: Settings, args: argparse.Namespace, template, console) -> int:
    """`optscan search --folds N`: each window's winner chosen only from what came before."""
    import json as json_module

    from optscan.analytics.backtest import Direction
    from optscan.jobs.search import run_walk_forward

    try:
        walk = run_walk_forward(
            settings,
            template,
            horizons=tuple(args.horizons),
            directions=(Direction.LONG, Direction.SHORT),
            folds=args.folds,
            draws=args.draws,
        )
    except (ValueError, OSError) as error:
        print(console.bad(str(error)))
        return 1
    if args.json:
        print(json_module.dumps(walk.as_dict(), indent=2))
        return 0

    print(
        f"  walk-forward: {len(walk.folds)} folds, {walk.tried} combinations each, {walk.seconds}s"
    )
    print(
        f"  {'tested':<24} {'winner, chosen before the window':<38} "
        f"{'in z':>6} {'out':>8} {'edge':>8} {'blocks':>7} {'p':>6}"
    )
    for fold in walk.folds:
        window = f"{fold.train_end}..{fold.test_end or 'end'}"
        winner = fold.winner
        if winner is None:
            print(f"  {window:<24} nothing cleared the block floor in training")
            continue
        out = f"{winner.out_sample_mean:+.2%}" if winner.out_sample_mean is not None else "none"
        edge = f"{winner.out_sample_edge:+.2%}" if winner.out_sample_edge is not None else "-"
        probability = f"{winner.out_sample_p:.3f}" if winner.out_sample_p is not None else "-"
        print(
            f"  {window:<24} {winner.candidate.label:<38} "
            f"{winner.candidate.z_score:>6.2f} {out:>8} {edge:>8} "
            f"{winner.out_sample_blocks:>7} {probability:>6}"
        )
    print()
    for note in walk.notes:
        print(console.warn(note))
    return 0


def _cmd_sweep(settings: Settings, args: argparse.Namespace) -> int:
    import json as json_module

    from optscan.jobs import sweep

    try:
        report = sweep.run_sweep(
            settings, split=args.split or sweep.DEFAULT_SPLIT, relative=args.relative
        )
    except ValueError as error:
        print(str(error))
        return 1
    if not args.no_save:
        sweep.save(settings, report)
    if args.json:
        print(json_module.dumps(report, indent=2))
        return 0

    for note in report["notes"]:
        print(f"  {note}")
    owned = report["held"]["after"]
    print(f"\n  Owning everything: {owned['annual']:+.1%} a year, worst {owned['drawdown']:.0%}")
    print(f"\n  {'verdict':<8} {'a year':>8} {'before':>8} {'worst':>6}  strategy")
    for row in report["rows"][: args.top]:
        print(
            f"  {row['verdict']:<8} {row['annual_after']:>+8.1%} {row['annual_before']:>+8.1%} "
            f"{row['drawdown_after']:>6.0%}  {row['direction']} {row['strategy']}, "
            f"hold {row['hold']}d"
        )
    return 0


def _cmd_leads(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.jobs import leads, sweep
    from optscan.market_calendar import market_local_date
    from optscan.providers import get_provider

    if not args.report:
        today = market_local_date(datetime.now(UTC), settings.market_timezone)
        result = leads.run_leads(settings, get_provider(settings), today=today)
        print(f"Opened {result.opened}, closed {result.closed}.")
        for note in result.notes[:10]:
            print(f"  note: {note}")
        if args.weekly_sweep and sweep.is_stale(settings):
            sweep.save(settings, sweep.run_sweep(settings))
            print("Reran the strategy sweep.")

    print(f"\n  {'lead':<44} {'open':>5} {'closed':>7} {'won':>5} {'average':>8}  verdict")
    for row in leads.standings(settings):
        won = "-" if row.win_rate is None else f"{row.win_rate:.0%}"
        average = "-" if row.average is None else f"{row.average:+.1%}"
        print(
            f"  {row.title:<44} {row.open:>5} {row.closed:>7} {won:>5} {average:>8}  {row.verdict}"
        )
    print(f"\n  A verdict needs {leads.MIN_WEEKS} weeks and {leads.MIN_TRADES} closed trades.")
    return 0


def _cmd_search(settings: Settings, args: argparse.Namespace) -> int:
    import json as json_module

    from optscan.analytics.backtest import Direction
    from optscan.console import Console
    from optscan.jobs.backtest import Strategy
    from optscan.jobs.search import MIN_FOLDS, run_search

    console = Console.for_stream(settings.color_mode)
    template = Strategy(symbols=[s.upper() for s in args.symbols], group=args.group, cost=args.cost)

    if args.folds >= MIN_FOLDS:
        return _walk_forward(settings, args, template, console)

    try:
        result = run_search(
            settings,
            template,
            horizons=tuple(args.horizons),
            directions=(Direction.LONG, Direction.SHORT),
            train_share=args.train_share,
            finalists=args.finalists,
            draws=args.draws,
        )
    except (ValueError, OSError) as error:
        print(console.bad(str(error)))
        return 1

    if args.json:
        print(json_module.dumps(result.as_dict(), indent=2))
        return 0

    print(f"  {result.tried} combinations, trained to {result.train_end}, {result.seconds}s")
    if result.expected_best_under_null is not None:
        print(f"  best-of-{result.tried} z under the null: {result.expected_best_under_null:.2f}")
    print()

    header = f"  {'candidate':<38} {'mean':>8} {'edge':>8} {'z':>6} {'blocks':>7}"
    print(header)
    for candidate in result.candidates[: args.top]:
        if candidate.stats is None:
            continue
        print(
            f"  {candidate.label:<38} {candidate.mean_return:>+8.2%} "
            f"{candidate.edge:>+8.2%} {candidate.z_score:>6.2f} "
            f"{candidate.stats.effective_sample:>7}"
        )

    if result.finalists:
        print()
        print(f"  held out, {result.train_end} onward")
        print(f"  {'candidate':<38} {'in':>8} {'out':>8} {'blocks':>7} {'p':>6}")
        for finalist in result.finalists:
            out = (
                f"{finalist.out_sample_mean:+.2%}"
                if finalist.out_sample_mean is not None
                else "none"
            )
            probability = (
                f"{finalist.out_sample_p:.3f}" if finalist.out_sample_p is not None else "-"
            )
            print(
                f"  {finalist.candidate.label:<38} {finalist.in_sample_mean:>+8.2%} "
                f"{out:>8} {finalist.out_sample_blocks:>7} {probability:>6}"
            )

    print()
    for note in result.notes:
        print(console.warn(note))
    return 0


def _cmd_backtest(settings: Settings, args: argparse.Namespace) -> int:
    import json as json_module

    from optscan.analytics import rules as rule_registry
    from optscan.console import Console
    from optscan.jobs.backtest import run, run_sweep

    console = Console.for_stream(settings.color_mode)

    if args.list_rules:
        for row in rule_registry.describe():
            params = ", ".join(f"{k}={v}" for k, v in row["params"].items()) or "none"
            print(f"  {row['name']:<16} {row['label']}")
            print(f"  {'':<16} {row['about']}")
            print(f"  {'':<16} parameters: {params}\n")
        return 0

    try:
        strategy = _strategy_from(args)
        strategy.validate()
    except (ValueError, OSError) as error:
        print(console.bad(str(error)))
        return 1

    if args.sweep:
        key, _, values = args.sweep.partition("=")
        if not values:
            print(console.bad("--sweep needs KEY=V1,V2,V3"))
            return 1
        try:
            result = run_sweep(settings, strategy, key, [v.strip() for v in values.split(",")])
        except ValueError as error:
            print(console.bad(str(error)))
            return 1
        if args.json:
            print(json_module.dumps(result.as_dict(), indent=2))
            return 0
        print(f"  {'cell':<24} {'mean':>9} {'trades':>7} {'independent':>12}")
        for cell in result.cells:
            trades = cell.stats.trades if cell.stats else 0
            effective = cell.stats.effective_sample if cell.stats else 0
            # A cell that never fired has no mean. Printing the sentinel as "-inf%" is
            # noise where "no trades" is the actual answer.
            mean = f"{cell.mean_return:+.3%}" if trades else "no trades"
            print(f"  {cell.label:<24} {mean:>9} {trades:>7} {effective:>12}")
        print()
        print(console.warn(result.note))
        return 0

    try:
        result = run(settings, strategy)
    except (ValueError, OSError) as error:
        print(console.bad(str(error)))
        return 1

    payload = result.as_dict()
    payload["strategy"] = strategy.to_dict()

    if args.save:
        Path(args.save).write_text(json_module.dumps(payload, indent=2), encoding="utf-8")

    if args.json:
        # Trades are dropped from the printed JSON unless asked for: a decade across
        # three hundred symbols is tens of thousands of rows and nobody reads them in a
        # terminal. --save keeps them.
        if not args.trades:
            payload.pop("trades", None)
        print(json_module.dumps(payload, indent=2))
        return 0

    _print_backtest(console, strategy, result, show_trades=args.trades)
    return 0


def _print_backtest(console, strategy, result, *, show_trades: bool) -> None:
    from optscan.analytics.backtest import MIN_BLOCKS_FOR_A_CLAIM

    stats = result.stats
    if stats is None:
        for note in result.notes:
            print(console.warn(note))
        return

    print(f"  {strategy.name}: {strategy.entry} {strategy.entry_params or ''}")
    print(
        f"  mode {strategy.mode}, horizon {strategy.horizon}, "
        f"{len(result.skipped)} symbols skipped\n"
    )

    print(f"  trades              {stats.trades}")
    label = "independent blocks"
    tone = console.good if stats.effective_sample >= MIN_BLOCKS_FOR_A_CLAIM else console.warn
    print(f"  {label:<19} {tone(str(stats.effective_sample))}")
    print(f"  mean per trade      {stats.mean_return:+.3%}")
    print(f"  median              {stats.median_return:+.3%}")
    print(f"  win rate            {stats.win_rate:.0%}")
    print(f"  best / worst        {stats.best:+.1%} / {stats.worst:+.1%}")

    edge = result.edge
    if edge is not None:
        print()
        print(
            f"  random-entry null   {edge.null_mean:+.3%} "
            f"(5-95%: {edge.null_low:+.2%} to {edge.null_high:+.2%})"
        )
        verdict = console.good if edge.p_value <= SIGNIFICANT else console.warn
        print(f"  edge over null      {edge.edge:+.3%}   p={verdict(f'{edge.p_value:.3f}')}")

    if result.by_year:
        print(f"\n  {'year':<6} {'trades':>7} {'mean':>9} {'win':>6} {'total':>10}")
        for row in result.by_year:
            print(
                f"  {row.year:<6} {row.trades:>7} {row.mean_return:>+9.3%} "
                f"{row.win_rate:>6.0%} {row.total_return:>+10.1%}"
            )

    if show_trades:
        print(f"\n  {'symbol':<8} {'entry':<12} {'exit':<12} {'return':>9} reason")
        for trade in result.trades:
            print(
                f"  {trade.symbol:<8} {trade.entry_date.isoformat():<12} "
                f"{trade.exit_date.isoformat():<12} {trade.net_return:>+9.2%} "
                f"{trade.reason.value}"
            )

    print()
    for note in result.notes:
        print(console.warn(note))


def _cmd_map(settings: Settings, args: argparse.Namespace) -> int:
    from optscan import repomap

    repo_map = repomap.generate()
    if args.map_command == "generate":
        changed = repomap.write(repo_map)
        print(f"map/generated: {', '.join(changed) if changed else 'already current'}")
        return 0
    if args.map_command == "stamp":
        if not args.keys and not args.all:
            print("Name the notes you re-read, or pass --all.")
            return 2
        stamped = repomap.stamp(args.keys, repo_map, every=args.all)
        print(f"Stamped: {', '.join(stamped) if stamped else 'nothing was stale'}")
        return 0
    stale_files = [
        name
        for name, text in repo_map.files.items()
        if not (repomap.GENERATED / name).exists()
        or (repomap.GENERATED / name).read_text(encoding="utf-8") != text
    ]
    found = {"generated files out of date": stale_files} | repomap.problems(
        repo_map, repomap.load_notes()
    )
    bad = {check: keys for check, keys in found.items() if keys}
    for check, keys in bad.items():
        print(f"{check}: {', '.join(keys)}")
    if not bad:
        print("Map is current.")
    return 1 if bad else 0


def _cmd_premium(settings: Settings, args: argparse.Namespace) -> int:
    from datetime import date

    from optscan.console import Console
    from optscan.jobs.option_tape import DEFAULT_SYMBOLS, sync_tape
    from optscan.providers import ProviderError

    console = Console.for_stream(settings.color_mode)
    if args.premium_command == "study":
        return _premium_study(settings, args, console)
    if args.premium_command == "reconcile":
        return _premium_reconcile(settings)
    try:
        start = date.fromisoformat(args.start) if args.start else None
        end = date.fromisoformat(args.end) if args.end else None
    except ValueError as error:
        print(console.bad(f"Not a date: {error}"))
        return 2

    def progress(done: int, total: int, label: str) -> None:
        if done % 20 == 0 or done == total:
            print(f"  {done}/{total}  {label}", flush=True)

    try:
        report = sync_tape(
            settings,
            args.symbols or DEFAULT_SYMBOLS,
            start=start,
            end=end,
            width=args.width,
            horizon=args.horizon,
            progress=progress,
        )
    except ProviderError as error:
        print(console.bad(str(error)))
        return 1
    print(report.summary())
    warning = report.warning()
    if warning:
        print(console.warn(warning))
    return 1 if report.failed else 0


def _premium_study(settings: Settings, args: argparse.Namespace, console) -> int:
    import json as json_module
    from dataclasses import replace
    from datetime import date
    from pathlib import Path

    from optscan.analytics.premium import EntryRule
    from optscan.jobs.premium import (
        DEFAULT_SYMBOLS,
        StudySpec,
        cell_rows,
        fit_spread_model,
        report_lines,
        row_payload,
        run_study,
    )

    try:
        spec = StudySpec(
            symbols=tuple(symbol.upper() for symbol in (args.symbols or DEFAULT_SYMBOLS)),
            start=date.fromisoformat(args.start) if args.start else None,
            end=date.fromisoformat(args.end) if args.end else None,
            dtes=tuple(args.dte),
            entry=EntryRule(minute=args.minute, short_delta=args.delta, width=args.width),
            ks=tuple(args.k),
        )
    except ValueError as error:
        print(console.bad(str(error)))
        return 2
    notes: list[str] = []
    if args.fit_spreads:
        fit = fit_spread_model(settings, spec.symbols)
        spec = replace(spec, spreads=fit.model)
        notes.append(
            f"Spread model refit from {fit.sessions} captured sessions "
            f"(quotes per bucket, same day {fit.samples_same_day}, later {fit.samples_later})."
        )

    def progress(done: int, total: int, label: str) -> None:
        if done % 100 == 0 or done == total:
            print(f"  {done}/{total}  {label}", flush=True)

    try:
        result = run_study(settings, spec, progress=progress)
    except ValueError as error:
        print(console.bad(str(error)))
        return 2
    rows = cell_rows(result)
    if args.save or args.json:
        payload = json_module.dumps([row_payload(row) for row in rows], indent=2, default=str)
        if args.save:
            Path(args.save).write_text(payload, encoding="utf-8")
        if args.json:
            print(payload)
            return 0
    for line in report_lines(result, rows, notes=notes):
        print(line)
    return 0


def _premium_reconcile(settings: Settings) -> int:
    from optscan.jobs.premium import reconcile, reconcile_lines

    for line in reconcile_lines(reconcile(settings)):
        print(line)
    return 0


def _print_recent_signals(settings: Settings, days: int) -> int:
    from datetime import UTC, datetime, timedelta

    from optscan.storage import db
    from optscan.storage import signals as store

    since = (datetime.now(UTC) - timedelta(days=days)).date()
    with db.session(settings.sqlite_path) as conn:
        rows = store.recent_signals(conn, since=since)
    if not rows:
        print(f"Nothing has fired since {since}.")
        return 0
    for row in rows:
        print(
            f"  {row['session']}  [{row['severity']}] {row['symbol']:<6} "
            f"{row['kind']:<26} {row['message']}"
        )
    print()
    print(f"{len(rows)} signals since {since}.")
    return 0


def _cmd_signals(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.console import Console
    from optscan.jobs.signals import DEFAULT_MIN_SEVERITY, run_scan

    console = Console.for_stream(settings.color_mode)
    threshold = args.min_severity if args.min_severity is not None else DEFAULT_MIN_SEVERITY

    # --recent reads the record instead of evaluating. Kept on the same command rather
    # than a separate one because the question "what fired" and the question "what is
    # firing" are the same question a day apart.
    if args.recent is not None:
        return _print_recent_signals(settings, args.recent)

    from optscan.universe import UniverseError

    try:
        symbols = _signal_symbols(settings, args)
    except UniverseError as error:
        # An unknown group names the ones that exist, rather than a traceback.
        print(console.bad(str(error)))
        return 1
    if not symbols:
        print(
            console.warn(
                "No symbols to scan. Sync some price history first: `optscan prices sync`."
            )
        )
        return 1

    report = run_scan(
        settings,
        symbols,
        min_severity=threshold,
        send_alerts=not args.dry_run,
    )

    shown = [signal for signal in report.found if args.all or signal.severity >= threshold]
    for signal in sorted(shown, key=lambda s: (-s.severity, s.symbol)):
        if signal.severity >= SIGNAL_URGENT:
            tone = "bad"
        elif signal.severity >= SIGNAL_NOTABLE:
            tone = "warn"
        else:
            tone = "dim"
        label = console.paint(f"[{signal.severity}]", tone)
        print(f"  {label} {signal.symbol:<6} {signal.kind.value:<26} {signal.message}")

    if shown:
        print()
    print(report.summary())

    if args.dry_run:
        print(
            console.dim(
                "Dry run: nothing was delivered or recorded, so the real run will still fire these."
            )
        )
    elif not args.all and len(report.found) > len(shown):
        print(
            console.dim(
                f"{len(report.found) - len(shown)} more below severity {threshold} "
                "are in the dashboard. Use --all to see them."
            )
        )

    warning = report.warning()
    if warning:
        print()
        print(console.warn(warning))
    return 0


def _signal_symbols(settings: Settings, args: argparse.Namespace) -> list[str]:
    """What to scan: the arguments, a named group, or everything with stored bars."""
    if args.symbols:
        return [symbol.upper() for symbol in args.symbols]

    if args.group:
        from optscan.universe import load_universe

        # `load_universe` takes a path and returns a Universe whose groups are read
        # through `.symbols`. The earlier `load_universe(settings).get(...)` raised
        # AttributeError on every run with --group, so the flag never worked once.
        return load_universe().symbols(args.group)

    from optscan.storage import db

    with db.session(settings.sqlite_path) as conn:
        return [
            row[0]
            for row in conn.execute("SELECT DISTINCT symbol FROM vendor_daily ORDER BY symbol")
        ]


def _cmd_health(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.console import Console, pad
    from optscan.jobs.health import check, needs_attention

    console = Console.for_stream(settings.color_mode)
    results = check(settings)
    urgent = needs_attention(results)

    if args.quiet:
        for item in urgent:
            print(f"{item.verdict.upper():<9} {item.key:<9} {item.detail}")
        if not urgent:
            print(console.good("Every job is running."))
        return 1 if urgent else 0

    width = max((len(item.key) for item in results), default=8)
    for item in results:
        label = console.paint(item.verdict.value, item.verdict.tone)
        print(f"  {item.key:<{width}}  {pad(label, 9)}  {item.detail}")

    from optscan.jobs.health import Verdict

    print()
    if urgent:
        print(
            console.warn(
                f"{len(urgent)} of {len(results)} jobs need attention. "
                "A day the capture or the recording does not run cannot be filled in later."
            )
        )
    elif any(item.verdict is Verdict.OK for item in results):
        print(console.good("Every job is registered and running on time."))
    else:
        # Nothing is wrong and nothing has been confirmed right either. Saying the
        # first without the second is how a monitor earns trust it has not done
        # anything to deserve.
        print(
            console.dim(
                "Nothing is overdue, and nothing has been observed running yet either. "
                "Each job reports here after its first scheduled run."
            )
        )
    return 1 if urgent else 0


def _cmd_shortcut(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.jobs.launcher import dashboard_url, install_shortcut, remove_shortcut

    if args.remove:
        result = remove_shortcut()
        print(result.message)
        return 0 if result.ok else 1

    result = install_shortcut(settings)
    print(result.message)
    if result.ok:
        print(f"It opens {dashboard_url(settings)} and starts the server if nothing is serving.")
        print("The window it opens is the server. Close it to stop the dashboard.")
        if result.launcher:
            print(f"Launcher: {result.launcher}")
    return 0 if result.ok else 1


def _cmd_schedule(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.console import Console
    from optscan.jobs.schedule import default_keys, describe, install_all

    console = Console.for_stream(settings.color_mode)
    selected = args.jobs or None

    if not args.install:
        print("Recurring jobs, their schedule in market time, and whether Windows has them:\n")
        for line in describe(settings, console):
            print(line)
        print(f"\nInstall with: optscan schedule --install [{' '.join(default_keys(settings))}]")
        return 0

    results = install_all(settings, selected)
    for result in results:
        print(result.message)
    return 0 if all(result.ok for result in results) else 1


def _parse_leg(spec: str, expiry: date, quantity: int):
    """ACTION:RIGHT:STRIKE:FILL into a PositionLeg.

    Four required fields with no defaults. A leg spec that omitted the fill and took
    the mid instead would produce a position whose profit and loss is fiction, so the
    parser refuses rather than helping.
    """
    from optscan.models.position import PositionLeg

    parts = spec.split(":")
    expected = 4
    if len(parts) != expected:
        raise ValueError(
            f"leg {spec!r} must be ACTION:RIGHT:STRIKE:FILL, for example sell:P:700:5.20"
        )
    action, right, strike, fill = parts
    return PositionLeg(
        action=action.strip().lower(),
        right=right,
        strike=float(strike),
        expiry=expiry,
        quantity=quantity,
        fill_price=float(fill),
    )


def _cmd_forward_test(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.jobs.forward_test import forward_trades, report_lines

    for line in report_lines(forward_trades(settings)):
        print(line)
    return 0


def _idea_plan(settings: Settings, symbol: str) -> dict | None:
    """Today's spread plan for one symbol from the ideas list, or None with the reason."""
    from optscan.jobs.ideas import find_ideas, spread_plans

    ideas, _ = find_ideas(settings, [symbol.upper()], include_provisional=True)
    if not ideas:
        print(f"{symbol.upper()} is not on the ideas list now, so there is no plan to attach.")
        return None
    plan = spread_plans(settings, ideas).get(symbol.upper())
    if not plan or "refused" in plan:
        reason = plan["refused"] if plan else "no plan was built"
        print(f"No spread plan for {symbol.upper()}: {reason}")
        return None
    return {**plan, "attached_at": datetime.now(UTC).isoformat()}


def _cmd_position(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.models.position import Position
    from optscan.storage import db
    from optscan.storage import positions as store

    with db.session(settings.sqlite_path) as conn:
        if args.position_command == "list":
            held = store.list_positions(conn)
            if not held:
                print("No open positions. Add one with `optscan position add`.")
                return 0
            print(
                f"{'id':>4}  {'symbol':<6} {'expiry':<10} {'opened for':>14}  "
                f"{'exit at close':<13}  legs"
            )
            for item in held:
                legs = ", ".join(f"{leg.action}:{leg.right}:{leg.strike:g}" for leg in item.legs)
                kind = "credit" if item.entry_credit > 0 else "debit"
                opened = f"{abs(item.entry_credit):.2f} {kind}"
                exit_on = str(item.exit_on) if item.exit_on else "-"
                print(
                    f"{item.id:>4}  {item.symbol:<6} {item.expiry}  {opened:>14}  "
                    f"{exit_on:<13}  {legs}"
                )
            return 0

        if args.position_command == "add":
            expiry = date.fromisoformat(args.expiry)
            legs = tuple(_parse_leg(spec, expiry, args.quantity) for spec in args.leg)
            strategy, exit_on, plan = args.strategy, args.exit_on, None
            if args.from_idea:
                plan = _idea_plan(settings, args.symbol)
                if plan is None:
                    return 1
                strategy = strategy or "call_debit_spread"
                exit_on = exit_on or str(plan["exit_session"])
            stored = store.add_position(
                conn,
                Position(
                    symbol=args.symbol,
                    legs=legs,
                    opened_at=datetime.now(UTC),
                    strategy=strategy,
                    commission_open=args.commission,
                    note=args.note,
                    exit_on=date.fromisoformat(exit_on) if exit_on else None,
                    plan=plan,
                ),
            )
            kind = "credit" if stored.entry_credit > 0 else "debit"
            print(f"Recorded position {stored.id}: {stored.symbol} {stored.expiry}")
            print(
                f"  opened for a {kind} of {abs(stored.entry_credit):.2f}, "
                f"{abs(stored.net_credit):.2f} after commission"
            )
            if stored.exit_on:
                print(f"  planned exit: the {stored.exit_on} close")
            return 0

        if args.position_command == "plan":
            plan = (
                json.loads(args.plan_json.read_text(encoding="utf-8")) if args.plan_json else None
            )
            updated = store.set_plan(
                conn,
                args.id,
                strategy=args.strategy,
                exit_on=date.fromisoformat(args.exit_on) if args.exit_on else None,
                plan=plan,
            )
            if updated is None:
                print(f"No position {args.id}.")
                return 1
            print(
                f"Position {args.id}: strategy {updated.strategy or '-'}, "
                f"exit at the {updated.exit_on or '-'} close, "
                f"plan {'kept' if updated.plan else '-'}"
            )
            return 0

        if args.position_command == "close":
            closed = store.close_position(conn, args.id, args.value, commission=args.commission)
            if closed is None:
                print(f"No position {args.id}.")
                return 1
            print(f"Closed {args.id}. Realized {closed.realized:+.2f}")
            return 0

        if args.position_command == "delete":
            removed = store.delete_position(conn, args.id)
            print(f"Deleted {args.id}." if removed else f"No position {args.id}.")
            return 0 if removed else 1

    return 1


def _cmd_manage(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.jobs.manage import run_manage, summarize
    from optscan.providers import get_provider
    from optscan.screener.config import DEFAULT_CONFIG_FILENAME, ScreenConfig

    config = ScreenConfig.load(args.config or (REPO_ROOT / DEFAULT_CONFIG_FILENAME))

    provider = None
    if not args.offline:
        try:
            provider = get_provider(settings)
        except Exception as error:
            print(f"Provider unavailable, continuing without it: {error}")

    result = run_manage(settings, config, provider=provider, send_alerts=not args.quiet)

    if not result.portfolio.positions:
        print("No open positions.")
        for note in result.notes:
            print(f"  note: {note}")
        return 0

    print(f"{'id':>4}  {'symbol':<6} {'expiry':<10} {'dte':>5} {'profit':>11}")
    for line in summarize(result):
        print(line)

    book = result.portfolio
    print()
    print(f"  unrealized   {book.unrealized:+.2f}")
    for label, value, unit in (
        ("delta", book.delta, "shares"),
        ("theta", book.theta, "per day"),
        ("vega", book.vega, "per vol point"),
    ):
        print(f"  {label:<12} {value:+.2f} {unit}" if value is not None else f"  {label:<12} n/a")
    weighted = book.beta_weighted_delta
    print(
        f"  beta delta   {weighted:+.0f} dollars of {book.reference}"
        if weighted is not None
        else "  beta delta   n/a"
    )

    if result.alerts:
        print()
        print(f"  {len(result.alerts)} new alerts delivered")
    for note in result.notes:
        print(f"  note: {note}")
    return 0


def _cmd_record(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.jobs.validate import run_record
    from optscan.screener.config import DEFAULT_CONFIG_FILENAME, ScreenConfig

    config = ScreenConfig.load(args.config or (REPO_ROOT / DEFAULT_CONFIG_FILENAME))
    result = run_record(settings, config, symbols=args.symbols, limit=args.limit)

    if result.scan_id is None:
        print("Nothing logged.")
    else:
        print(
            f"Logged {result.recorded} candidates as scan {result.scan_id} "
            f"across {len(result.symbols)} symbols."
        )
    for note in result.notes:
        print(f"  note: {note}")
    return 0


def _cmd_resolve(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.jobs.validate import recheck_outcomes, run_resolve
    from optscan.providers import get_provider

    if args.recheck:
        checked, changed = recheck_outcomes(settings)
        print(f"Rechecked {checked}. {changed} corrected.")
        return 0

    provider = None
    if not args.offline:
        try:
            provider = get_provider(settings)
        except Exception as error:
            print(f"Provider unavailable: {error}")

    result = run_resolve(settings, provider=provider)
    print(f"Settled {result.resolved}. {result.pending} still waiting.")
    for note in result.notes:
        print(f"  note: {note}")
    return 0


def _cmd_conditions(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.jobs.conditions import run_record_conditions
    from optscan.storage import conditions as store
    from optscan.storage import db

    if args.coverage:
        with db.session(settings.sqlite_path) as conn:
            rows = store.coverage(conn)
        if not rows:
            print("Nothing recorded yet. Run `optscan conditions` daily to start the series.")
            return 0
        print(f"  {'symbol':<8} {'sessions':>9} {'first':>12} {'last':>12} {'with a flip':>12}")
        for row in rows:
            print(
                f"  {row['symbol']:<8} {row['sessions']:>9} {row['first_session']:>12} "
                f"{row['last_session']:>12} {row['with_flip']:>12}"
            )
        print()
        print("  Gamma cannot be backtested: no vendor publishes historical per-strike")
        print("  open interest. This series is the only way it will ever be testable.")
        return 0

    result = run_record_conditions(settings, symbols=args.symbols)
    print(
        f"Recorded {result.recorded} symbols, {result.already_held} already held for this session."
    )
    for note in result.notes[:10]:
        print(f"  note: {note}")
    return 0


def _cmd_validate(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.analytics.calibration import validate
    from optscan.jobs.validate import next_settlement, status_counts
    from optscan.storage import db
    from optscan.storage import validation as store

    counts = status_counts(settings)
    print(
        f"{counts['logged']} logged over {counts['scans']} scans, "
        f"{counts['resolved']} settled, {counts['pending']} pending."
    )

    with db.session(settings.sqlite_path) as conn:
        report = validate(store.resolved(conn), buckets=args.buckets)

    if report.resolved == 0:
        upcoming = next_settlement(settings)
        print()
        for note in report.notes:
            print(f"  {note}")
        if upcoming:
            print(f"  The earliest logged expiry is {upcoming}, so nothing can settle before then.")
        return 0

    print()
    print(f"  overall win rate  {report.overall_win_rate}")
    print(f"  mean profit       {report.mean_profit:+.2f} per contract")
    if report.return_on_capital is not None:
        print(f"  per dollar risked {report.return_on_capital}  <- the comparable figure")
    print(f"  total profit      {report.total_profit:+.2f}")
    if report.brier is not None:
        print(f"  brier score       {report.brier:.4f}  (0.25 is a coin flip, lower is better)")

    _print_buckets(report)
    _print_strategy_splits(report)

    if report.calibration:
        print()
        print(f"  {'predicted':<12} {'actual':<10} {'n':>4} {'error':>8}")
        for point in report.calibration:
            print(
                f"  {point.predicted:<12.1%} {point.actual:<10.1%} {point.count:>4} "
                f"{point.error:>+8.1%}"
            )
        print("  Positive error means the model was optimistic, which is the expected")
        print("  direction: lognormal tails are thinner than real ones.")

    print()
    if report.scores_separate is None:
        print("  VERDICT: not enough independent data to say whether the score works.")
    elif report.scores_separate:
        print("  VERDICT: the score separates outcomes on this sample.")
    else:
        print("  VERDICT: this sample does not show the score separating outcomes.")

    for note in report.notes:
        print(f"  note: {note}")
    return 0


def _print_buckets(report) -> None:
    """Score bands, with the capital each one risked beside the dollars it made."""
    if not report.buckets:
        return
    print()
    print(
        f"  {'bucket':<8} {'score':<14} {'n':>4} {'clust':>6} {'win rate':<22} "
        f"{'mean P/L':>10} {'capital':>11} {'per $ risked':>22}"
    )
    for bucket in report.buckets:
        span = f"{bucket.low:.3f}-{bucket.high:.3f}"
        rate = str(bucket.win_rate) if bucket.win_rate else "n/a"
        capital = f"{bucket.mean_capital:>11,.0f}" if bucket.mean_capital else f"{'n/a':>11}"
        roc = str(bucket.return_on_capital) if bucket.return_on_capital else "n/a"
        print(
            f"  {bucket.label:<8} {span:<14} {bucket.count:>4} {bucket.clusters:>6} "
            f"{rate:<22} {bucket.mean_profit:>+10.2f} {capital} {roc:>22}"
        )


def _print_strategy_splits(report) -> None:
    """The same question inside one strategy, which is where it can be asked cleanly."""
    if not report.by_strategy:
        return
    print()
    print("  Within one strategy, where capital and shape are alike:")
    print(
        f"  {'strategy':<20} {'clust':>6} {'bottom half by score':<24} "
        f"{'top half':<24} {'separates':<10}"
    )
    for split in report.by_strategy:
        bottom = str(split.bottom) if split.bottom else "n/a"
        top = str(split.top) if split.top else "n/a"
        verdict = {True: "yes", False: "no", None: "too thin"}[split.separates]
        print(f"  {split.strategy:<20} {split.clusters:>6} {bottom:<24} {top:<24} {verdict:<10}")


def _money(value: float, console=None) -> str:
    """A signed dollar figure.

    The sign is written out as well as coloured, because about one man in twelve
    cannot tell the red from the green and a terminal pasted into a chat window
    arrives as plain text.
    """
    text = f"{'+' if value >= 0 else '-'}${abs(value):,.2f}"
    if console is None:
        return text
    return console.good(text) if value >= 0 else console.bad(text)


def _cmd_import(settings: Settings, args: argparse.Namespace) -> int:
    from pathlib import Path

    from optscan.imports import RobinhoodParseError, parse_file
    from optscan.storage import db
    from optscan.storage.ledger import import_transactions

    path = Path(args.path).expanduser()
    if not path.is_file():
        print(f"No such file: {path}")
        return 1

    try:
        txns = parse_file(path)
    except RobinhoodParseError as error:
        # A parse failure names the row and the reason. It is deliberately fatal: a
        # partially imported statement is worse than none, because the profit it
        # produces looks complete.
        print(f"Could not read {path.name}: {error}")
        return 1

    kinds = Counter(str(t.kind) for t in txns)
    print(f"{path.name}: {len(txns)} transaction rows")
    for kind, count in sorted(kinds.items()):
        print(f"  {kind:20s} {count:5d}")

    fees = [t.fee for t in txns if t.fee is not None]
    if fees:
        print(f"  fees measured on {len(fees)} rows, total ${sum(fees):,.2f}")

    if args.dry_run:
        print("\nDry run: nothing was written.")
        return 0

    conn = db.connect(settings.sqlite_path)
    try:
        report = import_transactions(conn, txns)
    finally:
        conn.close()

    print(f"\n{report.summary()}")
    if report.already_known:
        print("Every row was already held. The ledger is unchanged.")
    return 0


def _import_one_history(conn, file: Path, symbol: str | None, *, dry_run: bool) -> bool:
    """Import one export. True when it landed cleanly, False when it needs a human."""
    from optscan.imports.marketchameleon import (
        MarketChameleonParseError,
        parse_file,
        symbol_from_filename,
    )
    from optscan.storage.vendor import import_daily_bars

    symbol = symbol or symbol_from_filename(file)
    if not symbol:
        print(
            f"{file.name}: cannot tell which ticker this is. The Market Chameleon "
            "format has no symbol column, so pass --symbol."
        )
        return False

    try:
        bars = parse_file(file, symbol.upper())
    except MarketChameleonParseError as error:
        # Fatal per file, not per run: one unreadable download should not stop the
        # others in the folder from landing.
        print(f"{file.name}: {error}")
        return False

    with_iv = sum(1 for bar in bars if bar.iv30 is not None)
    print(f"\n{file.name} -> {symbol.upper()}")
    print(
        f"  {len(bars)} sessions, {bars[0].session_date} to {bars[-1].session_date}, "
        f"{with_iv} with an implied vol"
    )
    if dry_run:
        return True

    report = import_daily_bars(conn, bars, file_name=file.name)
    print(f"  {report.summary()}")
    warning = report.warning()
    if warning:
        print(f"  ! {warning}")
        for example in report.conflict_examples:
            print(f"      {example}")
        return False
    if report.already_known:
        print("  Every session was already held. Nothing changed.")
    return True


def _cmd_import_history(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.imports.marketchameleon import SOURCE
    from optscan.storage import db

    path = Path(args.path).expanduser()
    if path.is_dir():
        files = sorted(path.glob("*.csv"))
        if not files:
            print(f"No CSV files in {path}")
            return 1
    elif path.is_file():
        files = [path]
    else:
        print(f"No such file or directory: {path}")
        return 1

    if args.symbol and len(files) > 1:
        # One --symbol cannot describe several files, and applying it to all of them
        # would file every ticker under one name.
        print("--symbol takes a single file, not a directory.")
        return 1

    conn = db.connect(settings.sqlite_path)
    try:
        results = [
            _import_one_history(conn, file, args.symbol, dry_run=args.dry_run) for file in files
        ]
    finally:
        conn.close()

    if args.dry_run:
        print("\nDry run: nothing was written.")
        return 0

    print(f"\nStored as source '{SOURCE}'. Run `optscan history` to see coverage.")
    return 0 if all(results) else 1


def _cmd_prices(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.console import Console, pad
    from optscan.jobs.prices import DEFAULT_DAYS, sync_daily_history
    from optscan.universe import UniverseError, load_universe

    console = Console.for_stream(settings.color_mode)
    try:
        universe = load_universe()
    except UniverseError as error:
        print(f"Could not read the universe: {error}")
        return 1

    if args.prices_command == "groups":
        print(f"{len(universe.groups)} groups, {len(universe.symbols('all'))} unique symbols")
        for name in universe.names:
            print(f"  {pad(name, 16)} {len(universe.groups[name]):4d}")
        stale = universe.staleness_note()
        if stale:
            print(f"\n{console.bad(stale)}")
        elif universe.date_checked:
            print(f"\nLast checked by hand {universe.date_checked}.")
        print(
            "\nThese are curated lists, not index membership. Nothing this tool can "
            "reach publishes sector or index data, so they are only as current as the file."
        )
        return 0

    if args.symbols:
        symbols = [s.strip().upper() for s in args.symbols]
        label = f"{len(symbols)} symbol(s)"
    else:
        try:
            symbols = universe.symbols(*(args.groups or []))
        except UniverseError as error:
            print(str(error))
            return 1
        label = ", ".join(args.groups) if args.groups else "every group"

    days = args.days or DEFAULT_DAYS
    print(f"Syncing {len(symbols)} symbols ({label}), {days} days of history.")
    stale = universe.staleness_note()
    if stale:
        print(console.bad(stale))

    provider = None
    if args.provider:
        from optscan.providers import get_provider

        provider = get_provider(settings.model_copy(update={"provider": args.provider}))

    report = sync_daily_history(settings, symbols, days=days, provider=provider)
    print(f"\n{report.summary()}")
    warning = report.warning()
    if warning:
        print(f"\n! {warning}")

    # The Cboe volatility indices ride along with the daily price sync, which is what
    # keeps the IV rank for SPY, QQQ, IWM and GLD current. Their failures are reported
    # and never fail this job: the price history above is what it exists for.
    from optscan.jobs.vol_indices import sync_vol_indices

    print(sync_vol_indices(settings).summary())
    print("\nRun `optscan history` to see coverage.")
    return 1 if report.failed else 0


def _cmd_history(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.analytics.ivrank import MIN_OBSERVATIONS
    from optscan.console import Console, pad
    from optscan.storage import db
    from optscan.storage.vendor import coverage

    console = Console.for_stream(settings.color_mode)

    with db.session(settings.sqlite_path) as conn:
        rows = coverage(conn)

    if not rows:
        print("No downloaded vendor history has been imported.")
        print("Get a daily export and run: optscan import-history <file.csv>")
        return 0

    header = ("symbol", "source", "sessions", "with iv", "first", "last", "rank")
    widths = (8, 16, 10, 9, 12, 12, 0)
    print("  ".join(pad(name, width) for name, width in zip(header, widths, strict=True)))

    for row in rows:
        held = row["with_iv30"] or 0
        # Three states, not two. A price-only vendor has no implied vol to rank and
        # never will, which is a different fact from a vol series that is merely too
        # short, and "needs 20" against a source that publishes none reads as a job
        # that has not run yet.
        if held == 0:
            verdict = console.dim("no vol series")
        elif held >= MIN_OBSERVATIONS:
            verdict = console.good("yes")
        else:
            verdict = console.bad(f"needs {MIN_OBSERVATIONS}")
        cells = (
            pad(row["symbol"], 8),
            pad(row["source"], 16),
            pad(str(row["sessions"]), 10),
            pad(str(row["with_iv30"] or 0), 9),
            pad(row["first_session"], 12),
            pad(row["last_session"], 12),
            verdict,
        )
        print("  ".join(cells))

    return 0


def _cmd_import_fill_times(settings: Settings, args: argparse.Namespace) -> int:
    """Match Robinhood's order history to the ledger. Interactive: the trader logs in."""
    from optscan.console import Console
    from optscan.imports.fill_times import ORIGIN, match_fills
    from optscan.providers.robinhood_orders import RobinhoodUnavailable, fetch_fills
    from optscan.storage import db, journal_book
    from optscan.storage.ledger import all_transactions

    console = Console.for_stream(settings.color_mode)
    with db.session(settings.sqlite_path) as conn:
        txns = all_transactions(conn)
    if not txns:
        print("The broker ledger is empty. Import a statement first, then its fills can be timed.")
        return 1

    print("Robinhood will ask for your username, password and a verification step here.")
    print("Only order history is read, and nothing but the fill times is kept.\n")
    try:
        fills = fetch_fills()
    except RobinhoodUnavailable as error:
        print(console.bad(str(error)))
        return 1
    except Exception as error:  # the unofficial client raises bare exceptions on failure
        print(console.bad(f"Robinhood login or fetch failed ({type(error).__name__}): {error}"))
        return 1

    report = match_fills(fills, txns)
    if not args.dry_run:
        with db.session(settings.sqlite_path) as conn:
            journal_book.save_fill_times(
                conn,
                [
                    (t.source, t.digest, t.dup_index, f.executed_at, ORIGIN)
                    for t, f in report.matched
                ],
            )

    saved = "dry run, nothing saved" if args.dry_run else "times saved"
    print(f"\n  {len(fills)} fills in the order history")
    print(f"  {len(report.matched)} matched to ledger rows ({saved})")
    print(
        f"  {len(report.unmatched_fills)} matched no row, usually trades outside the "
        "imported statements"
    )
    print(f"  {len(report.untimed_rows)} ledger trade rows still without a time")
    for txn in report.untimed_rows[:10]:
        print(f"    {txn.activity_date} {txn.trans_code} {txn.description} @ {txn.price}")
    return 0


def _cmd_trades(settings: Settings, args: argparse.Namespace) -> int:
    from optscan.analytics.ledger import build_trades, summarize
    from optscan.console import Console, pad
    from optscan.storage import db
    from optscan.storage.ledger import all_transactions

    console = Console.for_stream(settings.color_mode)

    with db.session(settings.sqlite_path) as conn:
        txns = all_transactions(conn)

    if not txns:
        print("The broker ledger is empty. Import a statement with `optscan import`.")
        return 0

    trades = build_trades(txns)
    summary = summarize(txns, trades)

    if args.symbol:
        wanted = args.symbol.strip().upper()
        trades = [t for t in trades if t.key.symbol == wanted]

    print(f"Ledger: {len(txns)} rows from imported statements\n")
    print(
        f"  options   {summary.option_trades:4d} closed   "
        f"{_money(summary.option_realized, console)}   fees ${summary.option_fees:,.2f}"
    )
    print(
        f"  equities  {summary.equity_trades:4d} closed   "
        f"{_money(summary.equity_realized, console)}"
    )
    # Open positions are excluded rather than counted at whatever cash they have taken
    # in so far, which is how an unclosed loser reads as a winner.
    print(f"  open      {summary.open_trades:4d}          excluded from the figures above")
    if summary.cash_flows:
        flows = ", ".join(f"{k} ${v:,.2f}" for k, v in summary.cash_flows.items())
        print(f"  cash movements, not results: {flows}")

    closed = [t for t in trades if not t.open_at_end]
    closed.sort(key=lambda t: t.closed_at or t.opened_at, reverse=True)
    if closed:
        print(f"\n  {'closed':<12}{'contract':<32}{'held':>5}  result")
        for trade in closed[: args.limit]:
            held = "" if trade.held_days is None else f"{trade.held_days}d"
            # pad, not an f-string width: padding counts the escape sequence and
            # silently misaligns every coloured column.
            print(
                f"  {trade.closed_at!s:<12}{trade.key!s:<32}{held:>5}  "
                + pad(_money(trade.cash, console), 12)
            )
        if len(closed) > args.limit:
            print(f"  ... {len(closed) - args.limit} more")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    # A windowless run (pythonw, as the scheduled tasks use) has already been given a
    # log file by then: logging configures itself on the first import, long before
    # this line. See `optscan.logging.attach_log_when_windowless`.
    args = build_parser().parse_args(argv)
    settings = get_settings()
    startup(settings, create_dirs=not args.check)

    if args.check or args.command is None:
        return 0

    handlers = {
        "scan": _cmd_scan,
        "config": _cmd_config,
        "snapshot": _cmd_snapshot,
        "watchlist": _cmd_watchlist,
        "status": _cmd_status,
        "schedule": _cmd_schedule,
        "serve": _cmd_serve,
        "position": _cmd_position,
        "manage": _cmd_manage,
        "record": _cmd_record,
        "resolve": _cmd_resolve,
        "conditions": _cmd_conditions,
        "validate": _cmd_validate,
        "backup": _cmd_backup,
        "shortcut": _cmd_shortcut,
        "health": _cmd_health,
        "signals": _cmd_signals,
        "backtest": _cmd_backtest,
        "search": _cmd_search,
        "sweep": _cmd_sweep,
        "leads": _cmd_leads,
        "ideas": _cmd_ideas,
        "import": _cmd_import,
        "import-history": _cmd_import_history,
        "prices": _cmd_prices,
        "premium": _cmd_premium,
        "map": _cmd_map,
        "forward-test": _cmd_forward_test,
        "history": _cmd_history,
        "trades": _cmd_trades,
        "import-fill-times": _cmd_import_fill_times,
    }
    handler = handlers[args.command]

    key = job_key(args)
    if key is None:
        return handler(settings, args)

    # Logged whoever started it. A hole filled by hand is filled, so the health report
    # asks whether the work happened rather than who asked for it.
    from optscan.storage import jobs as job_log

    with job_log.track(settings.sqlite_path, key) as run:
        code = handler(settings, args)
        if code != 0:
            # A non-zero return is a failure the job reported about itself, and it has
            # to reach the log the same way an exception does. Otherwise the most likely
            # way a job goes wrong is the one way health cannot see.
            run.failed(f"the command exited {code}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
