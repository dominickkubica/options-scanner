// Trades into candles. Run with `npm test`.

import assert from "node:assert/strict";
import { test } from "node:test";
import {
  easternDay,
  foldTape,
  foldTicks,
  foldToday,
  keepIdentity,
  mergeLive,
  mergeToday,
  readVolume,
  tailStart,
} from "../src/components/chart/liveBars.js";
import { approach, glide } from "../src/components/chart/liveMotion.js";
import { easternMinutes } from "../src/components/chart/easternTime.js";
import { aggregate } from "../src/components/chart/aggregate.js";
import { freshness, pickEstimate, withTick } from "../src/ticks.js";

const bar = (time, close, volume = 100) => ({
  time, open: close, high: close + 1, low: close - 1, close, volume,
});
const trade = (at, price) => ({ at, price });

test("trades in one minute make one candle, and the next minute opens another", () => {
  const out = foldTicks([], [trade(60, 10), trade(70, 12), trade(119.9, 9), trade(120, 11)], 60);
  assert.deepEqual(out, [
    { time: 60, open: 10, high: 12, low: 9, close: 9, volume: null },
    { time: 120, open: 11, high: 11, low: 11, close: 11, volume: null },
  ]);
});

test("a trade older than the forming candle is dropped", () => {
  const held = foldTicks([], [trade(120, 11)], 60);
  assert.deepEqual(foldTicks(held, [trade(61, 99)], 60), held);
});

test("a five minute candle takes five minutes of trades", () => {
  const out = foldTicks([], [trade(300, 1), trade(599, 3), trade(600, 2)], 300);
  assert.deepEqual(out.map((row) => row.time), [300, 600]);
});

test("the server's bars are never rewritten, only finished and followed", () => {
  const served = [bar(60, 10), bar(120, 11)];
  const live = foldTicks([], [trade(65, 50), trade(130, 13), trade(185, 12)], 60);
  const out = mergeLive(served, live);
  assert.equal(out[0], served[0]);
  assert.deepEqual(out[1], { ...served[1], high: 13, low: 10, close: 13 });
  assert.equal(out[2].time, 180);
});

test("nothing to add hands back the same bars", () => {
  const served = [bar(60, 10)];
  assert.equal(mergeLive(served, []), served);
  assert.equal(mergeLive(served, foldTicks([], [trade(5, 1)], 60)), served);
});

test("only today's daily candle moves, and one is never invented", () => {
  const served = [bar("2026-12-22", 10), bar("2026-12-23", 11)];
  const today = foldToday(null, [{ price: 14, volume: 500 }, { price: 13 }], "2026-12-23");
  const out = mergeToday(served, today);
  assert.deepEqual(out[1], { ...served[1], high: 14, low: 10, close: 13, volume: 500 });
  assert.equal(out[0], served[0]);
  assert.equal(mergeToday(served.slice(0, 1), today).length, 1);
});

test("a new day starts its own range", () => {
  const first = foldToday(null, [{ price: 50 }], "2026-12-22");
  assert.equal(foldToday(first, [{ price: 10 }], "2026-12-23").high, 10);
});

test("one trade redraws one candle", () => {
  const served = [bar(60, 10), bar(120, 11), bar(180, 12)];
  const moved = mergeLive(served, foldTicks([], [trade(190, 15)], 60));
  assert.equal(tailStart(served, moved), 2);
  const grown = mergeLive(served, foldTicks([], [trade(245, 15)], 60));
  assert.equal(tailStart(served, grown), 2);
});

test("different bars are redrawn whole", () => {
  const served = [bar(60, 10), bar(120, 11)];
  assert.equal(tailStart(null, served), -1);
  assert.equal(tailStart(served, [bar(60, 10), bar(120, 11)]), -1);
  assert.equal(tailStart(served, served.slice(0, 1)), -1);
  assert.equal(tailStart([bar("2026-12-23", 1)], served), -1);
});

test("the trading day is New York's", () => {
  assert.equal(easternDay(Date.parse("2026-12-24T02:00:00Z") / 1000), "2026-12-23");
});

const quote = {
  last: 101, change: 1, change_pct: 0.01, volume: 5, as_of: "2026-12-23T19:00:00Z",
  feed: "sip", realtime: false, delay_minutes: 15,
};
const at = Date.parse("2026-12-23T19:15:00Z") / 1000;

test("a quote moves to its newest trade and the day's change follows", () => {
  const out = withTick(quote, { price: 103, at, session: "open", source: "yahoo", volume: null });
  assert.equal(out.last, 103);
  assert.equal(out.change, 3);
  assert.equal(out.change_pct, 0.03);
  assert.equal(out.volume, 5);
  assert.equal(out.delay_minutes, null);
});

test("a trade older than the quote changes nothing", () => {
  assert.equal(withTick(quote, { price: 103, at: at - 3600, session: "open" }), quote);
  assert.equal(withTick(undefined, { price: 103, at, session: "open" }), undefined);
});

test("an after hours trade sits beside the close, and moves from it", () => {
  const closed = { ...quote, session: "post" };
  const out = withTick(closed, { price: 103, at, session: "post", source: "yahoo" });
  assert.equal(out.last, 101);
  assert.equal(out.change, 1);
  assert.equal(out.extended, 103);
  assert.equal(out.extended_change, 2);
});

test("until the delayed quote reaches the bell, the session's last trade stands in", () => {
  const during = { ...quote, session: "open" };
  const after = { price: 103, at: at + 60, session: "post", source: "yahoo" };
  assert.equal(withTick(during, after), during);
  const out = withTick(during, after, { price: 102, at, session: "open", source: "yahoo" });
  assert.equal(out.last, 102);
  assert.equal(out.extended_change, 1);
});

test("in the opening minutes today's move starts from yesterday's close", () => {
  const stale = { ...quote, session: "pre", session_date: "2026-12-22" };
  const out = withTick(stale, { price: 103.02, at, session: "open", source: "yahoo", volume: null });
  assert.ok(Math.abs(out.change - 2.02) < 1e-9);
  assert.ok(Math.abs(out.change_pct - 0.02) < 1e-9);
  assert.equal(out.volume, null);
});

test("the pinned label reads the prices on screen", () => {
  const now = at * 1000 + 5000;
  const live = withTick(quote, { price: 103, at, session: "open", source: "yahoo" });
  const closed = { ...quote, session: "post" };
  const late = withTick(closed, { price: 103, at, session: "post", source: "yahoo" });
  assert.equal(freshness([live, live], now), "live");
  assert.equal(freshness([live, quote], now), "1 of 2 live");
  assert.equal(freshness([quote], now), "15m delayed");
  assert.equal(freshness([live, quote], now + 300_000), "15m delayed");
  assert.equal(freshness([late, closed], now), "after hours live");
  assert.equal(freshness([closed], now), "at the close");
  assert.equal(freshness([{ ...quote, feed: "stored" }, live], now), "stored close");
});

test("minute bars pass through weekly and monthly grouping untouched", () => {
  const minutes = [bar(60, 10), bar(120, 11)];
  assert.equal(aggregate(minutes, "1W"), minutes);
  assert.equal(aggregate(minutes, "1M"), minutes);
});

test("an estimate shows only while the stock itself is quiet", () => {
  const guess = { price: 678.7, at: 100, wait: 60 };
  assert.equal(pickEstimate(guess, { at: 90 }, 101), null);
  assert.equal(pickEstimate(guess, { at: 30 }, 101), 678.7);
  assert.equal(pickEstimate(guess, { at: 30 }, 500), null);
  assert.equal(pickEstimate({ ...guess, wait: 5 }, { at: 90 }, 101), 678.7);
  assert.equal(pickEstimate(guess, undefined, 101), null);
});

test("a tape candle takes trades in any order", () => {
  const out = foldTape([], [trade(10.2, 5), trade(11.4, 7), trade(10.8, 9), trade(10.1, 4)], 1);
  assert.deepEqual(out.map(({ time, open, high, low, close }) => [time, open, high, low, close]), [
    [10, 4, 9, 4, 9],
    [11, 5, 7, 5, 7],
  ]);
});

test("a second that turns up late goes between its neighbours", () => {
  const out = foldTape([], [trade(10, 5), trade(12, 7), trade(11, 6)], 1);
  assert.deepEqual(out.map((bar) => bar.time), [10, 11, 12]);
});

test("a tape candle opens from the last price unless that is long gone", () => {
  const out = foldTape([], [trade(10, 5), trade(11, 7), trade(200, 9)], 1);
  assert.deepEqual(out.map((bar) => bar.open), [5, 5, 9]);
});

test("volume is what the day's total grew by, and never a gap's worth", () => {
  const reading = (at, volume) => ({ at, price: 1, volume });
  const first = readVolume(null, [reading(1, 1000), reading(2, 1040), { at: 2.5, price: 1 }]);
  assert.deepEqual(first.batch.map((row) => row.traded), [undefined, 40, undefined]);
  // Ten minutes hidden, then a total that shrank, then an ordinary one.
  const later = readVolume(first.last, [reading(600, 90000), reading(601, 500), reading(602, 530)]);
  assert.deepEqual(later.batch.map((row) => row.traded), [undefined, undefined, 30]);
});

test("a reload that changed nothing redraws nothing", () => {
  const held = [bar(60, 10), bar(120, 11)];
  assert.equal(keepIdentity(held, [bar(60, 10), bar(120, 11)]), held);
  const grown = keepIdentity(held, [bar(60, 10), bar(120, 12), bar(180, 13)]);
  assert.equal(grown[0], held[0]);
  assert.equal(tailStart(held, grown), 1);
});

test("a gliding candle is always a valid one and ends exactly on the price", () => {
  const from = { time: 1, open: 10, high: 10, low: 10, close: 10 };
  const to = { time: 1, open: 10, high: 12, low: 9, close: 9.5 };
  for (const t of [0, 0.2, 0.5, 0.9]) {
    const at = glide(from, to, t);
    assert.ok(at.high >= Math.max(at.open, at.close) && at.low <= Math.min(at.open, at.close));
  }
  assert.equal(glide(from, to, 1), to);
});

test("the axis closes on its range and stops there", () => {
  const target = { minValue: 90, maxValue: 120 };
  let held = { minValue: 100, maxValue: 110 };
  let steps = 0;
  while (held.maxValue !== 120 && steps < 100) {
    held = approach(held, target, 16);
    steps += 1;
  }
  assert.deepEqual(held, target);
  assert.ok(steps > 5 && steps < 60);
});

test("New York minutes are right either side of daylight saving", () => {
  const at = (iso) => easternMinutes(Date.parse(iso) / 1000);
  assert.equal(at("2026-01-15T14:30:00Z"), 9 * 60 + 30);
  assert.equal(at("2026-09-15T13:30:00Z"), 9 * 60 + 30);
  assert.equal(at("2026-03-08T06:59:00Z"), 60 + 59);
  assert.equal(at("2026-03-08T07:00:00Z"), 3 * 60);
  assert.equal(at("2026-09-15T04:05:00Z"), 5);
});

test("a trade in the newest candle leaves the one the server ended on alone", () => {
  const served = [bar(60, 10), bar(120, 11)];
  const first = foldTicks([], [trade(130, 13), trade(185, 12)], 60);
  const before = mergeLive(served, first);
  const after = mergeLive(served, foldTicks(first, [trade(186, 14)], 60));
  assert.equal(tailStart(before, after), -1);
  assert.equal(tailStart(before, keepIdentity(before, after)), 2);
});
