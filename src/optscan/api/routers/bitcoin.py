"""The seconds of bitcoin the server has kept, for the page to draw behind live trades."""

from __future__ import annotations

from fastapi import APIRouter

from optscan.api.deps import bitcoin_seconds
from optscan.api.schemas import BitcoinSecondsOut

router = APIRouter(prefix="/bitcoin", tags=["bitcoin"])


@router.get("/seconds", response_model=BitcoinSecondsOut)
def seconds() -> BitcoinSecondsOut:
    """Every second held, in one answer. Empty when the server is not recording."""
    rows, first, last = bitcoin_seconds()
    return BitcoinSecondsOut(rows=rows, first=first, last=last)
