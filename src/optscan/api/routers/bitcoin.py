"""What the bitcoin page needs from the server: the seconds kept, and prices on its rounds."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from optscan.analytics.price_light import STAKE, grade
from optscan.api.deps import bitcoin_seconds, current_rounds
from optscan.api.schemas import (
    BitcoinRoundOut,
    BitcoinRoundsOut,
    BitcoinSecondsOut,
    PriceLightOut,
)
from optscan.providers.errors import ProviderError
from optscan.providers.polymarket import Round, Side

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
