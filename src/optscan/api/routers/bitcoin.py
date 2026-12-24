"""What the bitcoin page needs from the server: the seconds kept, and prices on its rounds."""

from __future__ import annotations

import time
from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from optscan.analytics.big_run import RULE, Run
from optscan.analytics.price_light import STAKE, grade
from optscan.api.deps import big_run_watcher, bitcoin_seconds, current_rounds, settings_dep
from optscan.api.schemas import (
    BetRecordOut,
    BigRunOut,
    BitcoinRoundOut,
    BitcoinRoundsOut,
    BitcoinSecondsOut,
    PaperBetOut,
    PriceLightOut,
    RunOut,
)
from optscan.config import Settings
from optscan.jobs import big_run as big_run_job
from optscan.providers.errors import ProviderError
from optscan.providers.polymarket import Round, Side
from optscan.storage import bets, db

#: Bets listed on the page. The record counts all of them.
RECENT = 12

router = APIRouter(prefix="/bitcoin", tags=["bitcoin"])


@router.get("/seconds", response_model=BitcoinSecondsOut)
def seconds() -> BitcoinSecondsOut:
    """Every second held, in one answer. Empty when the server is not recording."""
    rows, first, last = bitcoin_seconds()
    return BitcoinSecondsOut(rows=rows, first=first, last=last)


def _light(item: Round, side: Side) -> PriceLightOut:
    found = grade(item.length, side.asks, side.best_bid, item.fee_rate)
    return PriceLightOut(
        light=found.light, why=found.why, price=found.price, needs=found.needs, past=found.past
    )


@router.get("/rounds", response_model=BitcoinRoundsOut)
def rounds() -> BitcoinRoundsOut:
    """The five minute, fifteen minute and one hour rounds, with a light on each side."""
    try:
        read_at, playing = current_rounds()
    except ProviderError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return BitcoinRoundsOut(
        read_at=read_at,
        stake=STAKE,
        rounds=[
            BitcoinRoundOut(
                length=item.length,
                slug=item.slug,
                ends=item.ends,
                up=_light(item, item.up),
                down=_light(item, item.down),
            )
            for item in playing
        ],
    )


def _run(at: float, run: Run) -> RunOut:
    return RunOut(at=at, price=run.price, move=run.dollars, needed=run.needs, side=run.side)


@router.get("/big-run", response_model=BigRunOut)
def big_run(settings: Annotated[Settings, Depends(settings_dep)]) -> BigRunOut:
    """The big run rule: where it stands, whether it has triggered, and its paper bets."""
    watcher = big_run_watcher()
    reading = watcher.reading if watcher else None
    signal = watcher.signal if watcher else None
    with db.session(settings.sqlite_path) as conn:
        placed = bets.bets(conn, RULE)
    return BigRunOut(
        now=time.time(),
        watching=watcher is not None,
        stake=big_run_job.STAKE,
        reading=_run(reading.at, reading.run) if reading else None,
        signal=_run(signal.opens, signal.run) if signal else None,
        record=BetRecordOut(**asdict(bets.record(placed))),
        recent=[
            PaperBetOut(
                slug=bet.slug,
                opens=bet.opens,
                side=bet.side,
                move=bet.move,
                price=bet.price,
                won=bet.won,
                result=bet.result,
            )
            for bet in placed[:RECENT]
        ],
    )
