// Trades into candles. Run with `npm test`.

import assert from "node:assert/strict";
import { test } from "node:test";
import {
  easternDay,
  foldTicks,
  foldToday,
  mergeLive,
  mergeToday,
  tailStart,
} from "../src/components/chart/liveBars.js";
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
