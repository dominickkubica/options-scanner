"""Trade ideas over HTTP: what is triggering, and the evidence for why it is listed.

One route rather than two. The evidence could be a separate endpoint the UI fetches when
somebody asks, and that is exactly the design that produces a screen of tickers with no
numbers on it whenever the second request is slow, fails, or is never wired up. The
strategies and their records come back in the same payload as the symbols.

Retired strategies are included. A rule that failed its holdout is the most instructive
thing in the registry, and hiding it would leave the panel looking like a list of things
that work.
"""

from __future__ import annotations

import threading
from datetime import date
from typing import Any

from fastapi import APIRouter, Query

from optscan.api.deps import ProviderFactoryDep, SettingsDep
from optscan.api.schemas import IdeasOut, LeadsOut
from optscan.config import Settings
from optscan.jobs import leads
from optscan.jobs.ideas import DEFAULT_FRESHNESS_DAYS, as_report, find_ideas, spread_plans
from optscan.storage import db

router = APIRouter(tags=["ideas"])

#: Sessions a trigger may be old and still be listed. Bounded because a page that let a
#: caller ask for a year of triggers would return a backlog of trades already gone.
MAX_FRESHNESS_DAYS = 30


@router.get("/ideas", response_model=IdeasOut)
def trade_ideas(
    settings: SettingsDep,
    provider_factory: ProviderFactoryDep,
    freshness: int = Query(DEFAULT_FRESHNESS_DAYS, ge=0, le=MAX_FRESHNESS_DAYS),
    provisional: bool = Query(False),
    plans: bool = Query(True),
) -> IdeasOut:
    """Symbols triggering a validated strategy, with that strategy's record attached.

    Oversold bounce triggers also carry a call debit spread plan, from chains fetched
    through the cached loaders. `plans=false` skips the fetch for a caller that only
    wants the list.
    """
    ideas, notes = _found(settings, freshness, provisional)
    attached = spread_plans(settings, ideas, provider_factory=provider_factory) if plans else None
    return IdeasOut(**as_report(ideas, notes, plans=attached))


@router.get("/leads", response_model=LeadsOut)
def lead_records(settings: SettingsDep) -> LeadsOut:
    """How every lead has done on paper. The daily job trades them; this only reads."""
    return LeadsOut(
        leads=leads.standings(settings),
        min_weeks=leads.MIN_WEEKS,
        min_trades=leads.MIN_TRADES,
    )


def warm_ideas(settings: Settings) -> None:
    """Have the default list ready before the page is opened."""
    _found(settings, DEFAULT_FRESHNESS_DAYS, False)


def _found(settings: Settings, freshness: int, provisional: bool):
    """The triggers, worked out again only when a price is stored or the day turns.

    Three seconds over the whole universe, and stored daily bars change once a day.
    """
    key = (db.stamp(settings.sqlite_path), date.today(), freshness, provisional)
    with _LOCK:
        if _FOUND.get("key") != key:
            _FOUND["found"] = find_ideas(
                settings, freshness=freshness, include_provisional=provisional
            )
            _FOUND["key"] = key
        ideas, notes = _FOUND["found"]
    return list(ideas), list(notes)


_FOUND: dict[str, Any] = {}
_LOCK = threading.Lock()
