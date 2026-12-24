"""SQLite: watchlist, and a manifest of every snapshot run.

Migrations are a plain ordered list guarded by user_version, each applied in one
transaction. No migration framework, because the schema is small, local, and single
writer. Each migration must be additive: this database will be years old before the
tool is done. All but one are SQL. Migration 13 is a Python function, because it
re-keys stored rows with a hash SQLite cannot compute.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path

from optscan.logging import get_logger
from optscan.models.broker import txn_digest
from optscan.tickers import normalize_ticker

log = get_logger("optscan.storage.db")


def _rekey_broker_ledger(conn: sqlite3.Connection) -> None:
    """Migration 13: re-key the broker ledger with the six column digest (BUG-0003).

    The old digest hashed nine raw columns, three of them optional, so an export shaped
    differently gave a held fill a new identity and an overlapping import inserted it
    again. Every parsed column is in the table, so each row is re-keyed from them by
    the importer's own `txn_digest`. Occurrence indexes are reassigned in import order
    within each new digest, and fill times, which are keyed on the row's identity,
    follow their rows.
    """
    rows = conn.execute(
        "SELECT id, source, digest, dup_index, activity_date, description, trans_code, "
        "quantity, is_short, price, amount FROM broker_txn ORDER BY id"
    ).fetchall()
    seen: Counter[tuple[str, str]] = Counter()
    moved: dict[tuple[str, str, int], tuple[str, int]] = {}
    updates: list[tuple[str, int, int]] = []
    for row in rows:
        (ident, source, old_digest, old_index, activity, description, code) = row[:7]
        quantity, is_short, price, amount = row[7:]
        digest = txn_digest(
            source,
            activity_date=date.fromisoformat(activity),
            description=description,
            trans_code=code,
            quantity=quantity,
            is_short=bool(is_short),
            price=price,
            amount=amount,
        )
        index = seen[(source, digest)]
        seen[(source, digest)] += 1
        moved[(source, old_digest, old_index)] = (digest, index)
        updates.append((digest, index, ident))

    # Rebuilt rather than updated through: rows passing each other mid-update would trip
    # the unique index on a clash that does not exist once every row is written.
    conn.execute("DROP INDEX idx_broker_txn_identity")
    conn.executemany("UPDATE broker_txn SET digest = ?, dup_index = ? WHERE id = ?", updates)
    conn.execute(
        "CREATE UNIQUE INDEX idx_broker_txn_identity ON broker_txn (source, digest, dup_index)"
    )

    times = conn.execute(
        "SELECT source, digest, dup_index, executed_at, origin, recorded_at FROM fill_time"
    ).fetchall()
    conn.execute("DELETE FROM fill_time")
    conn.executemany(
        "INSERT INTO fill_time (source, digest, dup_index, executed_at, origin, recorded_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [
            (source, *moved.get((source, digest, index), (digest, index)), *rest)
            for source, digest, index, *rest in times
        ],
    )


MIGRATIONS: tuple[str | Callable[[sqlite3.Connection], None], ...] = (
    # 1
    """
    CREATE TABLE watchlist (
        symbol      TEXT PRIMARY KEY,
        added_at    TEXT NOT NULL,
        note        TEXT
    );
    CREATE TABLE snapshot_run (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        symbol          TEXT NOT NULL,
        session_date    TEXT NOT NULL,
        captured_at     TEXT NOT NULL,
        provider        TEXT NOT NULL,
        expiries        INTEGER NOT NULL,
        contracts       INTEGER NOT NULL,
        partial         INTEGER NOT NULL DEFAULT 0,
        path            TEXT,
        error           TEXT
    );
    CREATE INDEX idx_snapshot_run_symbol_date ON snapshot_run (symbol, session_date);
    """,
    # 2: positions, added in Phase 7.
    #
    # Legs are a child table rather than a JSON blob on the position. A blob would be
    # less code today and would make every later question awkward: "which positions
    # have a short strike inside this expiry" is the query a roll trigger wants, and
    # against JSON it is a full scan and a parse.
    #
    # fill_price is NOT NULL with no default on purpose. It is the one number the tool
    # cannot reconstruct, and a column that quietly accepted a null would let a
    # position exist whose profit and loss is fiction.
    """
    CREATE TABLE position (
        id                  INTEGER PRIMARY KEY AUTOINCREMENT,
        symbol              TEXT NOT NULL,
        strategy            TEXT,
        opened_at           TEXT NOT NULL,
        commission_open     REAL NOT NULL DEFAULT 0,
        commission_close    REAL NOT NULL DEFAULT 0,
        status              TEXT NOT NULL DEFAULT 'open',
        closed_at           TEXT,
        close_value         REAL,
        note                TEXT
    );
    CREATE TABLE position_leg (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        position_id     INTEGER NOT NULL REFERENCES position(id) ON DELETE CASCADE,
        action          TEXT NOT NULL,
        right           TEXT NOT NULL,
        strike          REAL NOT NULL,
        expiry          TEXT NOT NULL,
        quantity        INTEGER NOT NULL,
        fill_price      REAL NOT NULL,
        contract_size   INTEGER NOT NULL DEFAULT 100,
        contract_symbol TEXT
    );
    CREATE INDEX idx_position_symbol_status ON position (symbol, status);
    CREATE INDEX idx_position_leg_position ON position_leg (position_id);

    -- One row per alert that has already fired, so a triggered condition notifies once
    -- rather than on every poll. The uniqueness is the whole point of the table: an
    -- alerting tool that repeats itself every thirty seconds gets muted, and a muted
    -- alert is worse than none because it is believed to be working.
    CREATE TABLE alert_sent (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        position_id     INTEGER NOT NULL REFERENCES position(id) ON DELETE CASCADE,
        kind            TEXT NOT NULL,
        fired_at        TEXT NOT NULL,
        detail          TEXT
    );
    CREATE UNIQUE INDEX idx_alert_once ON alert_sent (position_id, kind);
    """,
    # 3: the validation log, added in Phase 8.
    #
    # Every scored candidate is written at scan time whether or not it is traded. That
    # is the whole design: a study that only records the trades somebody took measures
    # the trader, not the score, and it will confirm whatever they already believed.
    #
    # The score and its components are denormalized onto the row rather than joined
    # from config, because the weights will change and a resolved outcome has to stay
    # attached to the score it was actually given. Re-scoring history under new weights
    # is a different question and it must not silently overwrite this one.
    #
    # scan_id groups the rows written by one run. It is what makes the correlation
    # between candidates visible: forty rows from one scan of one chain are not forty
    # independent observations, and the calibration report needs to be able to say so.
    """
    CREATE TABLE scan_run (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        ran_at          TEXT NOT NULL,
        session_date    TEXT NOT NULL,
        symbols         TEXT NOT NULL,
        config_digest   TEXT,
        candidates      INTEGER NOT NULL DEFAULT 0,
        note            TEXT
    );
    CREATE TABLE opportunity_log (
        id                      INTEGER PRIMARY KEY AUTOINCREMENT,
        scan_id                 INTEGER NOT NULL REFERENCES scan_run(id) ON DELETE CASCADE,
        recorded_at             TEXT NOT NULL,
        session_date            TEXT NOT NULL,
        symbol                  TEXT NOT NULL,
        strategy                TEXT NOT NULL,
        expiry                  TEXT NOT NULL,
        dte                     INTEGER NOT NULL,
        underlying_price        REAL NOT NULL,
        legs                    TEXT NOT NULL,
        short_strike            REAL,
        short_right             TEXT,
        long_strike             REAL,
        width                   REAL,
        credit                  REAL NOT NULL,
        max_profit              REAL NOT NULL,
        max_loss                REAL,
        capital                 REAL,
        commission              REAL NOT NULL DEFAULT 0,
        probability_of_profit   REAL,
        probability_of_touch    REAL,
        short_delta             REAL,
        iv                      REAL,
        iv_rank                 REAL,
        iv_confidence           TEXT,
        liquidity_score         REAL,
        has_earnings            INTEGER NOT NULL DEFAULT 0,
        score                   REAL NOT NULL,
        component_premium       REAL,
        component_iv_rank       REAL,
        component_liquidity     REAL,
        component_probability   REAL,
        component_event_risk    REAL
    );
    CREATE INDEX idx_opportunity_expiry ON opportunity_log (expiry);
    CREATE INDEX idx_opportunity_symbol ON opportunity_log (symbol, expiry);
    CREATE INDEX idx_opportunity_scan ON opportunity_log (scan_id);

    -- Resolution is separate from the log so that re-resolving is possible without
    -- touching what was recorded. The scored row is the claim; this is the umpire.
    CREATE TABLE opportunity_outcome (
        opportunity_id      INTEGER PRIMARY KEY REFERENCES opportunity_log(id) ON DELETE CASCADE,
        resolved_at         TEXT NOT NULL,
        settlement_date     TEXT NOT NULL,
        settlement_price    REAL NOT NULL,
        settlement_source   TEXT NOT NULL,
        outcome             TEXT NOT NULL,
        finished_beyond     INTEGER NOT NULL,
        profit              REAL NOT NULL,
        profit_fraction     REAL,
        note                TEXT
    );
    CREATE INDEX idx_outcome_resolved ON opportunity_outcome (settlement_date);
    """,
    # 4: the job run log, added in Phase 9 hardening.
    #
    # Windows already knows whether it started a process and what the process returned.
    # It does not know whether the work happened, and those differ in the case that
    # matters: a job that runs, finds nothing to do, and exits 0. Task Scheduler calls
    # that a success. So this table records the work, and health reads both.
    #
    # A row is written when a job starts and closed when it finishes. That is the point
    # of two writes rather than one: a job killed by the execution time limit, or by the
    # machine going away, leaves a row with a start and no finish. One row written at the
    # end would leave nothing at all, which is indistinguishable from never having run.
    """
    CREATE TABLE job_run (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        job         TEXT NOT NULL,
        started_at  TEXT NOT NULL,
        finished_at TEXT,
        ok          INTEGER,
        detail      TEXT
    );
    CREATE INDEX idx_job_run_job ON job_run (job, started_at);
    """,
    # 5: when the run log started.
    #
    # Without this the health report blames every job for every day before the log
    # existed, which on the day it ships is every day. That is the exact failure the
    # report is supposed to prevent in the other direction: a monitor that opens by
    # crying wolf teaches its reader to ignore it before it has ever been right.
    #
    # A separate migration rather than folded into 4 because 4 has already been applied
    # to a database holding the validation study, and re-running a migration to add a
    # row is not a thing this scheme does. Additive only, always.
    """
    CREATE TABLE meta (
        key     TEXT PRIMARY KEY,
        value   TEXT NOT NULL
    );
    INSERT INTO meta (key, value)
    VALUES ('job_log_started_at', strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));
    """,
    # 6: the broker ledger, added when Robinhood imports arrived.
    #
    # Raw statement rows, one per line of the export, kept append only. Positions,
    # round trips, realized profit and the cash balance are all derived from these in
    # analytics/ledger.py rather than written here. That is the whole design and it
    # exists for the second import, not the first: the next export will overlap this
    # one by a month, and an importer that wrote positions directly would have to
    # decide per position whether it had already seen it. Against raw rows with a
    # stable identity, a re-import is a no-op.
    #
    # The unique index is (source, digest, dup_index), not (source, digest). Two
    # genuinely identical fills on one day are two trades and a content hash cannot
    # tell them apart, so the importer counts occurrences within a file and stores the
    # index. Collapsing them would quietly delete a real trade.
    #
    # Every parsed column sits beside the raw one it came from. The raw text is kept
    # so a surprising number can always be traced back to the line the broker wrote,
    # and so a parser fix can be re-run over history without another download.
    """
    CREATE TABLE broker_txn (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        source          TEXT NOT NULL,
        source_file     TEXT,
        imported_at     TEXT NOT NULL,

        activity_date   TEXT NOT NULL,
        process_date    TEXT,
        settle_date     TEXT,
        instrument      TEXT,
        description     TEXT NOT NULL,
        trans_code      TEXT NOT NULL,
        quantity        REAL,
        price           REAL,
        amount          REAL,

        kind            TEXT NOT NULL,
        symbol          TEXT,
        expiry          TEXT,
        right           TEXT,
        strike          REAL,
        action          TEXT,
        effect          TEXT,
        is_short        INTEGER NOT NULL DEFAULT 0,
        fee             REAL,

        digest          TEXT NOT NULL,
        dup_index       INTEGER NOT NULL DEFAULT 0
    );
    CREATE UNIQUE INDEX idx_broker_txn_identity
        ON broker_txn (source, digest, dup_index);
    CREATE INDEX idx_broker_txn_date ON broker_txn (activity_date);
    CREATE INDEX idx_broker_txn_symbol ON broker_txn (symbol, expiry);

    -- One row per file taken in, so "where did this number come from" has an answer
    -- and so a re-import reports how much of the file was already known.
    CREATE TABLE broker_import (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        source          TEXT NOT NULL,
        file_name       TEXT,
        imported_at     TEXT NOT NULL,
        rows_parsed     INTEGER NOT NULL,
        rows_inserted   INTEGER NOT NULL,
        rows_duplicate  INTEGER NOT NULL,
        first_activity  TEXT,
        last_activity   TEXT
    );
    """,
    # 7: a vendor's own daily history, added when Market Chameleon exports arrived.
    #
    # This table exists for one column, iv30. Every other vendor reachable through the
    # MarketDataProvider interface publishes current implied volatility and nothing
    # historical, which is why iv_rank has been null on all 10,020 recorded candidates
    # since the project started: a rank needs a year of daily observations and the only
    # way to get one was to wait a year. A downloaded file is twelve years of them.
    #
    # Identity is (source, symbol, session_date) with no digest, unlike broker_txn. A
    # day is a day. The broker table needs a content hash and a duplicate index because
    # two identical fills in one session are two real trades; two rows for one session
    # of one symbol from one vendor are a mistake, and the unique index says so.
    #
    # source is on the identity because an IV history is per vendor and pooling two is
    # corrupt in a way nothing downstream can detect. Market Chameleon's IV30 and the
    # ATM vols this project solves out of its own stored chains are two different
    # series that happen to measure the same idea, and the difference between them is
    # a level shift, which is exactly what a rank normalizes against.
    #
    # Prices are stored as the vendor published them, adjusted and unadjusted side by
    # side, because which one a calculation should use depends on the calculation. A
    # return series wants the adjusted close; a strike comparison wants the real one.
    """
    CREATE TABLE vendor_daily (
        id                  INTEGER PRIMARY KEY AUTOINCREMENT,
        source              TEXT NOT NULL,
        symbol              TEXT NOT NULL,
        session_date        TEXT NOT NULL,
        source_file         TEXT,
        imported_at         TEXT NOT NULL,

        open                REAL NOT NULL,
        high                REAL NOT NULL,
        low                 REAL NOT NULL,
        close               REAL NOT NULL,
        adj_close           REAL,
        volume              INTEGER,
        vwap                REAL,

        -- 30 day constant maturity implied vol, as a decimal. The reason for the table.
        iv30                REAL,

        call_volume         INTEGER,
        put_volume          INTEGER,
        call_open_interest  INTEGER,
        put_open_interest   INTEGER
    );
    CREATE UNIQUE INDEX idx_vendor_daily_identity
        ON vendor_daily (source, symbol, session_date);
    CREATE INDEX idx_vendor_daily_symbol ON vendor_daily (symbol, session_date);

    -- One row per file taken in, so any number traces back to the download that
    -- produced it. conflicts counts sessions already held whose values disagreed with
    -- the incoming file: those are never overwritten, only reported.
    CREATE TABLE vendor_import (
        id                  INTEGER PRIMARY KEY AUTOINCREMENT,
        source              TEXT NOT NULL,
        symbol              TEXT NOT NULL,
        file_name           TEXT,
        imported_at         TEXT NOT NULL,
        rows_parsed         INTEGER NOT NULL,
        rows_inserted       INTEGER NOT NULL,
        rows_duplicate      INTEGER NOT NULL,
        rows_conflicting    INTEGER NOT NULL DEFAULT 0,
        first_session       TEXT,
        last_session        TEXT
    );
    """,
    # 8: trade count on a daily bar, added when Alpaca arrived.
    #
    # `vendor_daily` was built for a Market Chameleon download and turns out to fit any
    # vendor's daily series, so Alpaca lands in the same table under its own source.
    # Its bars carry one field Market Chameleon does not: `n`, the number of trades.
    #
    # Volume and trade count are different questions and the difference is the useful
    # part. 30 million shares in 500,000 prints is an ordinary session; the same volume
    # in 5,000 prints is a handful of blocks. Average trade size is volume over count,
    # and nothing else stored here can reconstruct it.
    """
    ALTER TABLE vendor_daily ADD COLUMN trade_count INTEGER;
    """,
    # 9: market signals, which need their own suppression key.
    #
    # `alert_sent` is keyed on (position_id, kind) because a position trigger fires once
    # for the life of that position. A market signal has no position, and "once ever"
    # is the wrong rule for it: a level break in March and another in July are two
    # events, not a repeat. So the key carries the session, and the unit of suppression
    # is one symbol, one kind, one day.
    #
    # Reusing `alert_sent` with a sentinel position_id was the alternative and would
    # have meant a foreign key pointing at nothing and a column that means two things.
    """
    CREATE TABLE signal_sent (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        symbol          TEXT NOT NULL,
        kind            TEXT NOT NULL,
        session_date    TEXT NOT NULL,
        fired_at        TEXT NOT NULL,
        severity        INTEGER NOT NULL,
        price           REAL,
        detail          TEXT
    );

    CREATE UNIQUE INDEX idx_signal_once ON signal_sent (symbol, kind, session_date);

    -- The dashboard's question is "what fired lately", across symbols, newest first.
    CREATE INDEX idx_signal_recent ON signal_sent (session_date DESC, severity DESC);
    """,
    # 10: every time a held-out period was looked at.
    #
    # A holdout is held out once. A second search on the same period, run after reading
    # the first one's answer, chooses its grid knowing what the period rewards, and none
    # of its own statistics can see that. So each out-of-sample evaluation is recorded,
    # and a later one on overlapping data is told how many finalists came before it.
    # Symbols are stored as a JSON list because overlap is by data, not by label: a tech
    # search and a whole-universe search share ninety-eight symbols of holdout.
    """
    CREATE TABLE holdout_use (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        used_at         TEXT NOT NULL,
        kind            TEXT NOT NULL,
        test_start      TEXT NOT NULL,
        test_end        TEXT NOT NULL,
        symbols         TEXT NOT NULL,
        tried           INTEGER NOT NULL,
        finalists       TEXT NOT NULL
    );

    CREATE INDEX idx_holdout_window ON holdout_use (test_start, test_end);
    """,
    # 11: what the trader adds to the journal, kept apart from the broker's ledger.
    #
    # The ledger is append only and exactly what the broker wrote. Tags, notes,
    # screenshots and typed times are the trader's, so they live in their own tables
    # and are keyed on the position ("SYMBOL|EXPIRY|OPENED"), which is derived from
    # the ledger the same way on every import and so survives a new statement.
    #
    # Fill times are keyed on the ledger row's own identity, because they come from
    # Robinhood's order history per fill and a position is only a grouping of fills.
    # VIX is its own table rather than a vendor_daily symbol: everything that reads
    # vendor_daily treats its symbols as the tradeable universe, and ^VIX is not one.
    """
    CREATE TABLE journal_annotation (
        position_key    TEXT PRIMARY KEY,
        strategy        TEXT,
        notes           TEXT,
        tags            TEXT NOT NULL DEFAULT '[]',
        planned_exit    REAL,
        entry_time      TEXT,
        exit_time       TEXT,
        updated_at      TEXT NOT NULL
    );

    CREATE TABLE journal_screenshot (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        position_key    TEXT NOT NULL,
        file_name       TEXT,
        content_type    TEXT NOT NULL,
        path            TEXT NOT NULL,
        stored_at       TEXT NOT NULL
    );
    CREATE INDEX idx_journal_screenshot_key ON journal_screenshot (position_key);

    CREATE TABLE fill_time (
        source          TEXT NOT NULL,
        digest          TEXT NOT NULL,
        dup_index       INTEGER NOT NULL DEFAULT 0,
        executed_at     TEXT NOT NULL,
        origin          TEXT NOT NULL,
        recorded_at     TEXT NOT NULL,
        PRIMARY KEY (source, digest, dup_index)
    );

    CREATE TABLE market_regime (
        session_date    TEXT PRIMARY KEY,
        vix_close       REAL NOT NULL,
        fetched_at      TEXT NOT NULL
    );
    """,
    # 12: Cboe volatility indices, as a free and always current IV history for the ETFs
    # they are computed on (VIX for SPY, VXN for QQQ, RVX for IWM, GVZ for GLD).
    #
    # Their own table, keyed on the index, and deliberately NOT vendor_daily. Every
    # reader of vendor_daily treats a row as that symbol's price: a VIX close stored as
    # a "SPY" row would let `preferred_source` choose it and draw the S&P's volatility
    # as the S&P's price. Closes are stored in vol points, as published.
    """
    CREATE TABLE vol_index (
        index_symbol    TEXT NOT NULL,
        session_date    TEXT NOT NULL,
        close           REAL NOT NULL,
        fetched_at      TEXT NOT NULL,
        PRIMARY KEY (index_symbol, session_date)
    );
    """,
    # 13: re-key the broker ledger on the six columns every export carries. A function
    # rather than SQL; the reasoning is on it.
    _rekey_broker_ledger,
    # 14: one row per symbol per session holding every condition a future study might
    # want to filter on. This table exists because of a hard data limit rather than a
    # design preference: **there is no historical per-strike open interest anywhere**,
    # in the option tape or from any vendor this project can reach, so gamma exposure,
    # the zero-gamma level and the call and put walls cannot be backtested at all. They
    # can only be recorded forward from today and studied once enough sessions exist.
    # The price-derived columns ride along so that when that day comes, every candidate
    # condition is on one row measured at one moment, rather than reconstructed later
    # from sources that disagree about what the price was.
    """
    CREATE TABLE daily_condition (
        id                  INTEGER PRIMARY KEY AUTOINCREMENT,
        session_date        TEXT NOT NULL,
        symbol              TEXT NOT NULL,
        recorded_at         TEXT NOT NULL,
        spot                REAL NOT NULL,
        spot_source         TEXT,
        expiry              TEXT,
        dte                 INTEGER,

        -- Gamma and open interest. Null is normal: a thin chain, a vendor with no open
        -- interest for the expiry, or a flip outside the band are all real states.
        regime              TEXT,
        total_gex           REAL,
        zero_gamma          REAL,
        call_wall           REAL,
        call_wall_oi        INTEGER,
        put_wall            REAL,
        put_wall_oi         INTEGER,
        pin                 REAL,
        pin_oi              INTEGER,
        max_pain            REAL,
        priced_oi           INTEGER,
        total_oi            INTEGER,

        -- Price-derived conditions, from the same stored bars the levels panel uses.
        rsi14               REAL,
        ema20               REAL,
        ema50               REAL,
        ema200              REAL,
        atr14               REAL,
        realized_vol        REAL,
        nearest_level       REAL,
        nearest_level_kind  TEXT,
        iv_rank             REAL,
        iv_rank_confidence  TEXT,

        note                TEXT,
        UNIQUE (session_date, symbol)
    );
    CREATE INDEX idx_daily_condition_symbol ON daily_condition (symbol, session_date);
    """,
    # 15: a position can carry the plan it was opened from. `exit_on` is the session
    # whose close the plan says to exit at, so `manage` can say so on the day; `plan` is
    # the plan as the ideas list printed it (JSON), so a forward test can compare the
    # fill and the outcome against what was planned rather than against memory.
    """
    ALTER TABLE position ADD COLUMN exit_on TEXT;
    ALTER TABLE position ADD COLUMN plan TEXT;
    """,
    # 16: every lead traded on paper from the day its rules were fixed. The prices are the
    # ones quoted when the rule fired, which cannot be looked up later, so a row is
    # written at the time and completed once. `legs` is empty for shares.
    """
    CREATE TABLE paper_trade (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        lead        TEXT NOT NULL,
        symbol      TEXT NOT NULL,
        opened_on   TEXT NOT NULL,
        due_on      TEXT,
        paid        REAL NOT NULL,
        risk        REAL NOT NULL,
        legs        TEXT NOT NULL DEFAULT '[]',
        closed_on   TEXT,
        value       REAL,
        result      REAL,
        benchmark   REAL,
        UNIQUE (lead, symbol, opened_on)
    );
    """,
    # 17: the pinned list can be put in any order. Null until a symbol has been placed.
    """
    ALTER TABLE watchlist ADD COLUMN position INTEGER;
    """,
    # 18: paper bets on prediction market rounds. A null price is a trigger that found
    # nothing to buy, and a null `won` is a round that has not settled.
    """
    CREATE TABLE paper_bet (
        id          INTEGER PRIMARY KEY,
        rule        TEXT NOT NULL,
        slug        TEXT NOT NULL,
        opens       INTEGER NOT NULL,
        ends        INTEGER NOT NULL,
        side        TEXT NOT NULL,
        move        REAL NOT NULL,
        needed      REAL NOT NULL,
        placed_at   REAL NOT NULL,
        stake       REAL NOT NULL,
        fee_rate    REAL NOT NULL,
        price       REAL,
        won         INTEGER,
        UNIQUE (rule, slug)
    );
    """,
)


def connect(path: Path) -> sqlite3.Connection:
    """Open the database, creating the file and schema if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, detect_types=0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    migrate(conn)
    return conn


def stamp(path: Path) -> tuple[str, int, int]:
    """A value that changes when the database does, for caching what was read from it.

    The write ahead log counts too: a commit lands there first and the main file can stay
    untouched for a long time after.
    """
    wal = path.with_name(path.name + "-wal")
    return (
        str(path),
        path.stat().st_mtime_ns if path.exists() else 0,
        wal.stat().st_mtime_ns if wal.exists() and wal.stat().st_size else 0,
    )


@contextmanager
def session(path: Path) -> Iterator[sqlite3.Connection]:
    """Connection as a context manager, committing on clean exit."""
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def migrate(conn: sqlite3.Connection) -> int:
    """Apply outstanding migrations. Returns the resulting schema version."""
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for version, script in enumerate(MIGRATIONS, start=1):
        if version <= current:
            continue
        # One transaction per migration. For SQL it is carried in the script text:
        # `executescript` commits whatever is pending and then runs in autocommit, so a
        # BEGIN issued beforehand is discarded and a script that died halfway left its
        # first tables committed under the old user_version; every later open replayed
        # it and failed on "already exists". The rollback is not automatic either.
        try:
            if callable(script):
                conn.execute("BEGIN")
                script(conn)
                conn.execute(f"PRAGMA user_version = {version}")
                conn.commit()
            else:
                conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {version};\nCOMMIT;")
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
        log.debug("applied migration", version=version)
        current = version
    return current


def seed_watchlist(conn: sqlite3.Connection, symbols: Iterable[str]) -> int:
    """Insert the default symbols only if the watchlist has never been populated.

    Once the user has edited the list, config no longer touches it. A default that
    keeps reasserting itself is worse than no default.
    """
    count = conn.execute("SELECT COUNT(*) FROM watchlist").fetchone()[0]
    if count:
        return 0
    added = 0
    for symbol in symbols:
        added += add_symbol(conn, symbol, note="seeded from default_watchlist")
    conn.commit()
    return added


def add_symbol(conn: sqlite3.Connection, symbol: str, note: str | None = None) -> int:
    """Add a symbol. Returns 1 if added, 0 if it was already there."""
    normalized = symbol.strip().upper()
    if not normalized:
        raise ValueError("symbol must not be blank")
    # The one place every watchlist symbol is written, so the one place the ticker rule
    # is enforced. A stored symbol becomes a snapshot write path, and the check used to
    # live only in the dashboard route, so `optscan watchlist add` bypassed it.
    normalized = normalize_ticker(normalized)
    cursor = conn.execute(
        "INSERT OR IGNORE INTO watchlist (symbol, added_at, note) VALUES (?, ?, ?)",
        (normalized, datetime.now(UTC).isoformat(), note),
    )
    return cursor.rowcount


def remove_symbol(conn: sqlite3.Connection, symbol: str) -> int:
    """Remove a symbol. Returns 1 if removed, 0 if it was not present."""
    cursor = conn.execute("DELETE FROM watchlist WHERE symbol = ?", (symbol.strip().upper(),))
    return cursor.rowcount


def list_watchlist(conn: sqlite3.Connection) -> list[str]:
    """Watchlist symbols in the order they were put in, any never placed last, by name."""
    rows = conn.execute(
        "SELECT symbol FROM watchlist ORDER BY position IS NULL, position, symbol"
    ).fetchall()
    return [row["symbol"] for row in rows]


def order_watchlist(conn: sqlite3.Connection, symbols: Iterable[str]) -> None:
    """Put the watchlist in this order. It never adds or removes a symbol."""
    conn.execute("UPDATE watchlist SET position = NULL")
    conn.executemany(
        "UPDATE watchlist SET position = ? WHERE symbol = ?",
        [(place, symbol.strip().upper()) for place, symbol in enumerate(symbols)],
    )


def record_run(
    conn: sqlite3.Connection,
    *,
    symbol: str,
    session_date: date,
    captured_at: datetime,
    provider: str,
    expiries: int,
    contracts: int,
    partial: bool = False,
    path: Path | None = None,
    error: str | None = None,
) -> int:
    """Log one capture attempt, successful or not.

    Failures are rows too. A gap in the IV history needs to be explainable later,
    and "there is no row" cannot distinguish a crash from a holiday.
    """
    cursor = conn.execute(
        """
        INSERT INTO snapshot_run
            (symbol, session_date, captured_at, provider, expiries, contracts,
             partial, path, error)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            symbol.strip().upper(),
            session_date.isoformat(),
            captured_at.astimezone(UTC).isoformat(),
            provider,
            expiries,
            contracts,
            int(partial),
            str(path) if path else None,
            error,
        ),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def recent_runs(conn: sqlite3.Connection, limit: int = 20) -> list[sqlite3.Row]:
    """Most recent capture attempts, newest first."""
    return conn.execute(
        "SELECT * FROM snapshot_run ORDER BY captured_at DESC, id DESC LIMIT ?",
        (limit,),
    ).fetchall()


def has_run(conn: sqlite3.Connection, symbol: str, session_date: date) -> bool:
    """True if a successful capture already exists for this symbol and session."""
    row = conn.execute(
        """
        SELECT 1 FROM snapshot_run
        WHERE symbol = ? AND session_date = ? AND error IS NULL
        LIMIT 1
        """,
        (symbol.strip().upper(), session_date.isoformat()),
    ).fetchone()
    return row is not None
