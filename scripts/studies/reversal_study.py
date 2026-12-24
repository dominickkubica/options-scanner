"""Do beaten-down stocks bounce when fear is high? Checked on data with the dead kept in.

The sweep's only surviving pattern (2026-12-23): the worst names of the last few days beat
the average name over the next five sessions when VIX is above 25. The sweep's names were
picked in 2026, so every one of them survived, which flatters exactly this trade. Kenneth
French's short term reversal portfolios are built from every US stock, delisted ones too.

Registered before running. Signal: VIX closed above 25 the day before. Outcome: that day's
return of the past-loser tenth less the average of all ten, value weighted, before costs.
The portfolios are formed on the prior month, so this tests the same idea and not the same
rule. It passes when the high fear days beat the rest with p below 0.05 (block bootstrap,
one block a month) both before 2016, which the sweep never saw, and from 2016 on.

Run:  python scripts/studies/reversal_study.py
"""

from __future__ import annotations

import io
import json
import urllib.request
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

FRENCH = (
    "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
    "10_Portfolios_Prior_1_0_Daily_CSV.zip"
)
VIX = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
FEAR = 25
DRAWS = 5000
SPLIT = "2016-01-01"


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "research-script"})
    with urllib.request.urlopen(request, timeout=60) as reply:
        return reply.read()


def portfolios() -> pd.DataFrame:
    with zipfile.ZipFile(io.BytesIO(fetch(FRENCH))) as packed:
        text = packed.read(packed.namelist()[0]).decode("latin-1")
    rows = []
    for line in text.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) == 11 and len(parts[0]) == 8 and parts[0].isdigit():
            rows.append([pd.Timestamp(parts[0]), *map(float, parts[1:])])
        elif rows:
            break  # the equal weighted table follows the value weighted one
    frame = pd.DataFrame(rows).set_index(0)
    return frame.where(frame > -99) / 100


def main() -> None:
    tenths = portfolios()
    vix = pd.read_csv(io.BytesIO(fetch(VIX)))
    fear = pd.Series(vix["CLOSE"].to_numpy(), index=pd.to_datetime(vix["DATE"]))
    known = fear.reindex(tenths.index).shift(1)
    lead = (tenths[1] - tenths.mean(axis=1))[known.notna()].dropna()
    high = known.reindex(lead.index) > FEAR
    rng = np.random.default_rng(7)
    report = {"days to": str(lead.index[-1].date())}
    for name, chosen in (("before 2016", lead.index < SPLIT), ("2016 on", lead.index >= SPLIT)):
        part, hot = lead[chosen], high[chosen]
        month = part.index.to_period("M")
        table = pd.DataFrame({"hs": part * hot, "hn": hot, "cs": part * ~hot, "cn": ~hot})
        table = table.groupby(month).sum().to_numpy(dtype=float)
        picks = rng.integers(0, len(table), (DRAWS, len(table)))
        total = table[picks].sum(axis=1)
        gaps = total[:, 0] / total[:, 1] - total[:, 2] / total[:, 3]
        report[name] = {
            "days": len(part),
            "fear days": int(hot.sum()),
            "bp a day, fear": round(part[hot].mean() * 1e4, 2),
            "bp a day, calm": round(part[~hot].mean() * 1e4, 2),
            "loser tenth itself, bp a day in fear": round(
                tenths[1].reindex(part.index)[hot].mean() * 1e4, 2
            ),
            "p": round(float((gaps <= 0).mean()), 4),
        }
    print(json.dumps(report, indent=1))
    out = Path(__file__).parent / "results" / "reversal_study.json"
    out.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
