// Chart geometry, checked against values worked out by hand.
import assert from "node:assert/strict";
import { test } from "node:test";
import { areaPath, linePath, niceTicks, smoothPath } from "../src/components/chart/paths.js";

const numbers = (path) => path.match(/-?\d+(\.\d+)?/g).map(Number);

test("ticks are round values inside the range", () => {
  assert.deepEqual(niceTicks(663, 698, 4), [670, 680, 690]);
  assert.deepEqual(niceTicks(-241, 276, 5), [-200, -100, 0, 100, 200]);
});

test("a range that cannot be ticked gives no ticks rather than NaN", () => {
  assert.deepEqual(niceTicks(NaN, 5), []);
  assert.ok(niceTicks(4, 4).every(Number.isFinite));
});

test("a line passes through its points in order", () => {
  assert.deepEqual(numbers(linePath([{ x: 0, y: 1 }, { x: 2, y: 3 }])), [0, 1, 2, 3]);
});

test("a smoothed line ends on the last point and never overshoots the data", () => {
  // Flat, then a jump, then flat: the case where an ordinary spline dips below 0 and
  // rises above 100, drawing a profit nobody made.
  const points = [0, 0, 100, 100].map((y, x) => ({ x: x * 10, y }));
  const values = numbers(smoothPath(points));
  assert.deepEqual(values.slice(-2), [30, 100]);
  const ys = values.filter((_, index) => index % 2 === 1);
  assert.ok(Math.min(...ys) >= 0 && Math.max(...ys) <= 100, String(ys));
});

test("points that do not run left to right fall back to straight lines", () => {
  const points = [{ x: 0, y: 0 }, { x: 5, y: 5 }, { x: 5, y: 9 }];
  assert.equal(smoothPath(points), linePath(points));
});

test("an area closes down to its baseline", () => {
  const points = [{ x: 0, y: 1 }, { x: 4, y: 2 }];
  assert.ok(areaPath(linePath(points), points, 20).endsWith("Z"));
  assert.ok(numbers(areaPath(linePath(points), points, 20)).includes(20));
});
