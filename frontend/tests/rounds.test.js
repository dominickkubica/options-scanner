import assert from "node:assert/strict";
import { test } from "node:test";
import { CLOSING_SECONDS, OLD_SECONDS, clock, lightOf } from "../src/rounds.js";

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
