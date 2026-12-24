// How values are written on the cards, and how a chart joins and marks its past.

import assert from "node:assert/strict";
import { test } from "node:test";
import { dayLabel, groupLabel, money, readableDays } from "../src/format.js";
import { groupHours, servedInterval } from "../src/components/chart/liveBars.js";

test("money has separators, and a loss that rounds to nothing has no sign", () => {
  assert.equal(money(66665), "$66,665");
  assert.equal(money(-1365.014, 2), "-$1,365.01");
  assert.equal(money(-0.4), "$0");
  assert.equal(money(null), "n/a");
});

test("a day is written out, alone and inside a sentence", () => {
  assert.equal(dayLabel("2026-12-04"), "Dec 4, 2026");
  assert.equal(dayLabel("2026-12-04", { year: false }), "Dec 4");
  assert.equal(readableDays("closed 2026-10-29, 56 days ago"), "closed Oct 29, 2026, 56 days ago");
  assert.equal(readableDays("no day here, 20261029"), "no day here, 20261029");
});

test("a group reads as a name", () => {
  assert.equal(groupLabel("sp500_large"), "S&P 500 large");
  assert.equal(groupLabel("rare_earth"), "Rare earth");
});

test("half hours join into the hour they are in", () => {
  const half = (time, close, volume) => ({
    time, open: close - 1, high: close + 1, low: close - 2, close, volume,
  });
  // 9:30 is alone in its hour, because the regular session starts halfway through one.
  const out = groupHours([half(5400, 10, 5), half(7200, 11, 6), half(9000, 9, 7)]);
  assert.deepEqual(out, [
    { time: 3600, open: 9, high: 11, low: 8, close: 10, volume: 5 },
    { time: 7200, open: 10, high: 12, low: 7, close: 9, volume: 13 },
  ]);
});

test("an unknown volume makes the hour's volume unknown", () => {
  const bar = { open: 1, high: 1, low: 1, close: 1 };
  const [hour] = groupHours([{ ...bar, time: 0, volume: 5 }, { ...bar, time: 1800, volume: null }]);
  assert.equal(hour.volume, null);
});

test("seconds are built from the tape over minute candles", () => {
  assert.equal(servedInterval("5Sec"), "1Min");
  assert.equal(servedInterval("1Hour"), "30Min");
  assert.equal(servedInterval("15Min"), "15Min");
});
