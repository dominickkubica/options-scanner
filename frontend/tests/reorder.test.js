import assert from "node:assert/strict";
import { test } from "node:test";
import { inOrder, landing, moved } from "../src/components/useReorder.js";

test("a row moves up or down and the rest keep their order", () => {
  assert.deepEqual(moved(["a", "b", "c", "d"], 0, 2), ["b", "c", "a", "d"]);
  assert.deepEqual(moved(["a", "b", "c", "d"], 3, 1), ["a", "d", "b", "c"]);
});

test("a row lands past each neighbour whose middle it crosses", () => {
  const middles = [20, 60, 100, 140];
  assert.equal(landing(middles, 1, 60), 1);
  assert.equal(landing(middles, 1, 99), 1);
  assert.equal(landing(middles, 1, 101), 2);
  assert.equal(landing(middles, 1, 900), 3);
  assert.equal(landing(middles, 1, -50), 0);
});

test("a symbol pinned or removed since the drag neither vanishes nor comes back", () => {
  assert.deepEqual(inOrder(["AAPL", "QQQ", "TSLA"], ["QQQ", "GONE", "AAPL"]), ["QQQ", "AAPL", "TSLA"]);
  assert.deepEqual(inOrder(["AAPL"], null), ["AAPL"]);
});
