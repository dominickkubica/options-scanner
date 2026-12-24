"""What the highest raw return actually costs: leverage and trend on indexes and bitcoin.

Registered before running (2026-12-23). No parameter is searched. The 200 day average is
the textbook rule, tried here at 1x, 2x and 3x, daily reset, over the longest history
Yahoo publishes, with the two halves reported apart.

- Signal at a close, position from the next open to the open after (close to close on the
  day after the signal, which is the same thing at index scale and needs only closes).
- Leverage pays the T-bill rate plus 0.5% on what is borrowed, and a 0.9% yearly fee above
  1x, which is what the listed 3x funds charge. Cash earns the T-bill rate less 0.3%.
- Each switch costs 0.05% on an index, 0.3% on bitcoin, times the leverage.

A trend rule passes only if it beats holding the same thing at the same leverage in both
halves by return, or halves the worst fall in both at no more than a fifth less return.
Leverage is not an edge whatever it returns: it is reported because it is where the
highest numbers come from.

Run:  python scripts/studies/leverage_study.py
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf  # noqa: TID251  a one-off study, not the app

ASSETS = {"QQQ": 0.0005, "SPY": 0.0005, "BTC-USD": 0.003}
LEVERAGE = (1, 2, 3)
WINDOW = 200


def money(daily: pd.Series) -> dict:
    curve = (1 + daily.clip(lower=-1)).cumprod()
    years = (daily.index[-1] - daily.index[0]).days / 365.25
    worst = (curve / curve.cummax().clip(lower=1) - 1).min()
    return {
        "annual": round(float(curve.iloc[-1] ** (1 / years) - 1), 4),
        "worst": round(float(worst), 4),
        "grew": round(float(curve.iloc[-1]), 2),
    }


def main() -> None:
    raw = yf.download(["^IRX", *ASSETS], period="max", auto_adjust=True, progress=False)["Close"]
    rows = []
    for asset, cost in ASSETS.items():
        close = raw[asset].dropna()
        bill = raw["^IRX"].reindex(close.index).ffill().fillna(0) / 100
        gap = pd.Series(close.index, index=close.index).diff().dt.days.fillna(1)
        move = close.pct_change().fillna(0)
        above = (close > close.rolling(WINDOW).mean()).shift(1, fill_value=False)
        for times in LEVERAGE:
            fee = 0.009 if times > 1 else 0.0
            carry = ((times - 1) * (bill + 0.005) + fee) * gap / 365
            on = times * move - carry
            cash = (bill - 0.003).clip(lower=0) * gap / 365
            switched = above.astype(int).diff().abs().fillna(0) * cost * times
            trend = pd.Series(np.where(above, on, cash), index=close.index) - switched
            on, trend = on.iloc[WINDOW:], trend.iloc[WINDOW:]
            middle = len(on) // 2
            for name, line in (("hold", on), ("trend 200d", trend)):
                rows.append(
                    {
                        "asset": asset,
                        "leverage": times,
                        "rule": name,
                        "from": str(line.index[0].date()),
                        "split": str(line.index[middle].date()),
                        "all": money(line),
                        "first": money(line.iloc[:middle]),
                        "second": money(line.iloc[middle:]),
                        "switches": int(above.iloc[WINDOW:].astype(int).diff().abs().sum()),
                    }
                )
    for held, trend in zip(rows[::2], rows[1::2], strict=True):
        halves = [(trend[h], held[h]) for h in ("first", "second")]
        richer = all(a["annual"] > b["annual"] for a, b in halves)
        safer = all(
            a["worst"] > b["worst"] / 2 and a["annual"] >= 0.8 * b["annual"] for a, b in halves
        )
        trend["passes"] = richer or safer
    for row in rows:
        print(json.dumps(row))
    out = Path(__file__).parent / "results" / "leverage_study.json"
    out.write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
