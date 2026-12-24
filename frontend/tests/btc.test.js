import assert from "node:assert/strict";
import { test } from "node:test";
import { bringUp, carryTo, joinBars, layTrade, readCandles, readSeconds, readTrade, widen } from "../src/btcCandles.js";

const lay = (trades, seconds = 1) => {
  const bars = [];
  for (const [at, price, size = 1] of trades) layTrade(bars, { at, price, size }, seconds);
  return bars;
};
const shape = (bars) => bars.map((b) => [b.time, b.open, b.high, b.low, b.close, b.volume]);

test("trades become one candle a second, each opening where the last closed", () => {
  assert.deepEqual(shape(lay([[10.1, 100], [10.9, 103, 2], [11.2, 99]])), [
    [10, 100, 103, 100, 103, 3],
    [11, 103, 103, 99, 99, 1],
  ]);
});

test("a second nothing traded in is drawn flat at the price before it", () => {
  assert.deepEqual(shape(lay([[10, 100], [13, 101]])).slice(1, 3), [
    [11, 100, 100, 100, 100, 0],
    [12, 100, 100, 100, 100, 0],
  ]);
});

test("a long silence is a hole and is not drawn as a flat price", () => {
  assert.equal(lay([[10, 100], [5000, 101]]).length, 2);
});

test("a trade that comes late widens its own candle and moves the quiet ones after it", () => {
  const bars = lay([[10.1, 100]]);
  carryTo(bars, 12, 1);
  layTrade(bars, { at: 10.8, price: 105, size: 1 }, 1);
  assert.deepEqual(shape(bars), [
    [10, 100, 105, 100, 105, 2],
    [11, 105, 105, 105, 105, 0],
  ]);
  layTrade(bars, { at: 10.2, price: 90, size: 1 }, 1);
  assert.equal(bars[0].close, 105);
  assert.equal(bars[0].low, 90);
  assert.equal(bars[1].close, 105);
});

test("a candle no trade touched is the same object, so only the changed one is redrawn", () => {
  const bars = lay([[10, 100], [11, 101]]);
  const first = bars[0];
  layTrade(bars, { at: 11.5, price: 102, size: 1 }, 1);
  assert.equal(bars[0], first);
});

test("two pages of trades that split a second join into the candles of one", () => {
  const trades = [[10.1, 100], [11.1, 104], [11.6, 98], [11.9, 101], [14, 102]];
  const joined = joinBars(lay(trades.slice(0, 2)), lay(trades.slice(2)));
  assert.deepEqual(shape(joined), shape(lay(trades)));
});

test("seconds widen into the candles the same trades would have made", () => {
  const trades = [[10.1, 100], [12, 104], [16, 98], [21, 101]];
  const wide = widen(lay(trades), 5);
  assert.deepEqual(wide.map((b) => b.time), [10, 15, 20]);
  assert.deepEqual(shape(wide)[0].slice(1), [100, 104, 100, 104, 2]);
  assert.equal(wide.reduce((sum, b) => sum + b.volume, 0), 4);
});

test("the exchange's forming candle is brought up to now without counting a trade twice", () => {
  const served = readCandles([[60, 95, 106, 100, 101, 8], [0, 90, 110, 100, 100, 20]]);
  const heard = lay([[70, 101, 3], [90, 107, 1], [121, 108, 1]]);
  const bars = bringUp(served, heard, 60);
  assert.deepEqual(shape(bars), [
    [0, 100, 110, 90, 100, 20],
    [60, 100, 107, 95, 107, 8],
    [120, 107, 108, 107, 108, 1],
  ]);
  assert.equal(bars[0], served[0]);
});

test("Coinbase's numbers arrive as text and are read as numbers", () => {
  assert.deepEqual(
    readTrade({ trade_id: 7, price: "49777.52000000", size: "0.0002", time: "2026-12-24T17:42:25.5Z" }),
    { id: 7, price: 49777.52, size: 0.0002, at: Date.parse("2026-12-24T17:42:25.5Z") / 1000 },
  );
});

test("the server's seconds draw the same candles as the trades they came from", () => {
  const trades = [[10.1, 100], [10.4, 103, 2], [11.2, 99], [14.5, 101]];
  const rows = [[10, 100, 103, 100, 103, 3], [11, 99, 99, 99, 99, 1], [14, 101, 101, 101, 101, 1]];
  assert.deepEqual(shape(readSeconds(rows)), shape(lay(trades)));
});
