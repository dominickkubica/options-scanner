// Line geometry shared by every SVG chart. Pure: numbers in, path strings and ticks out.

const f = (value) => Math.round(value * 100) / 100;

/** Straight segments. For anything with real kinks, such as a payoff at expiry. */
export function linePath(points) {
  return points
    .map((point, index) => `${index === 0 ? "M" : "L"}${f(point.x)},${f(point.y)}`)
    .join(" ");
}

/**
 * A smooth line that passes through every point and never overshoots one.
 *
 * Monotone cubic (Fritsch and Carlson). An ordinary spline bulges past a peak, which on
 * a volatility curve draws a vol no strike ever quoted. This one stays between its
 * neighbours, so the curve is a nicer line and not a different claim. Points that do not
 * run left to right fall back to straight segments.
 */
export function smoothPath(points) {
  const n = points.length;
  if (n < 3) return linePath(points);

  const slopes = [];
  for (let i = 0; i < n - 1; i += 1) {
    const dx = points[i + 1].x - points[i].x;
    if (!(dx > 0)) return linePath(points);
    slopes.push((points[i + 1].y - points[i].y) / dx);
  }

  const tangents = [slopes[0]];
  for (let i = 1; i < n - 1; i += 1) {
    tangents.push(slopes[i - 1] * slopes[i] <= 0 ? 0 : (slopes[i - 1] + slopes[i]) / 2);
  }
  tangents.push(slopes[n - 2]);

  for (let i = 0; i < n - 1; i += 1) {
    if (slopes[i] === 0) {
      tangents[i] = 0;
      tangents[i + 1] = 0;
      continue;
    }
    const a = tangents[i] / slopes[i];
    const b = tangents[i + 1] / slopes[i];
    const size = Math.hypot(a, b);
    if (size > 3) {
      tangents[i] = (3 * a * slopes[i]) / size;
      tangents[i + 1] = (3 * b * slopes[i]) / size;
    }
  }

  let path = `M${f(points[0].x)},${f(points[0].y)}`;
  for (let i = 0; i < n - 1; i += 1) {
    const from = points[i];
    const to = points[i + 1];
    const third = (to.x - from.x) / 3;
    path +=
      ` C${f(from.x + third)},${f(from.y + tangents[i] * third)}` +
      ` ${f(to.x - third)},${f(to.y - tangents[i + 1] * third)}` +
      ` ${f(to.x)},${f(to.y)}`;
  }
  return path;
}

/** Close a line down (or up) to a baseline, for the fill underneath it. */
export function areaPath(line, points, baseline) {
  if (points.length < 2) return "";
  const last = points[points.length - 1];
  return `${line} L${f(last.x)},${f(baseline)} L${f(points[0].x)},${f(baseline)} Z`;
}

/**
 * Round values inside a range, in steps of 1, 2, 2.5 or 5 times a power of ten.
 * `count` is a target: the step nearest to it wins, so the result can be a tick either way.
 */
export function niceTicks(min, max, count = 4) {
  if (!Number.isFinite(min) || !Number.isFinite(max) || !(max > min)) return [];
  const raw = (max - min) / count;
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const away = (step) => Math.abs(Math.log(step / raw));
  const step = [1, 2, 2.5, 5, 10]
    .map((m) => m * magnitude)
    .reduce((best, next) => (away(next) < away(best) ? next : best));
  const out = [];
  // Counted in whole steps rather than accumulated, so 0.1 + 0.2 never reaches a label.
  for (let i = Math.ceil(min / step - 1e-9); i * step <= max + step * 1e-9; i += 1) {
    out.push(Number((i * step).toPrecision(12)));
  }
  return out;
}
