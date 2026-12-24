import assert from "node:assert/strict";
import { test } from "node:test";
import { CLOSING_SECONDS, FOLLOW_SECONDS, OLD_SECONDS, clock, lightOf, runState } from "../src/rounds.js";

const side = { light: "decent" };

test("the time left reads as minutes and seconds and never goes below zero", () => {
  assert.equal(clock(192.2), "3:13");
  assert.equal(clock(60), "1:00");
  assert.equal(clock(-3), "0:00");
});

test("a light is only as good as its price is fresh", () => {
  assert.equal(lightOf(side, { left: 100, age: 1 }), "decent");
  assert.equal(lightOf(side, { left: 100, age: OLD_SECONDS + 0.1 }), "old");
});

test("no light says buy when the round is about to close", () => {
  assert.equal(lightOf(side, { left: CLOSING_SECONDS - 0.1, age: 1 }), "closing");
});

const OPENS = 1_798_135_200;
const quiet = { at: OPENS - 100, side: null };
const big = { at: OPENS - 100, side: "down" };

test("the alert says bet only while there is time to follow it", () => {
  const signal = { at: OPENS, side: "down" };
  const says = (now) => runState({ watching: true, reading: big, signal }, now).state;
  assert.equal(says(OPENS + 1), "bet");
  assert.equal(says(OPENS + FOLLOW_SECONDS + 1), "late");
  assert.notEqual(says(OPENS + 301), "late");
});

test("a run on course says so in the last minute before a round", () => {
  const says = (reading, now) => runState({ watching: true, reading, signal: null }, now).state;
  assert.equal(says({ ...big, at: OPENS - 30 }, OPENS - 30), "ready");
  assert.equal(says(big, OPENS - 100), "over");
  assert.equal(says(quiet, OPENS - 100), "quiet");
});

test("a reading that stopped or never came is not shown as quiet", () => {
  assert.equal(runState({ watching: true, reading: big, signal: null }, OPENS - 60).state, "old");
  assert.equal(runState({ watching: true, reading: null, signal: null }, OPENS).state, "starting");
  assert.equal(runState({ watching: false, reading: null, signal: null }, OPENS).state, "off");
});
