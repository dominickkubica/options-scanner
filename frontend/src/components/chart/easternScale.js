import { defaultHorzScaleBehavior } from "lightweight-charts";
import { easternDayNumber, easternMinutes } from "./easternTime.js";

// The library marks the days on a time axis at midnight UTC, which is seven in the evening
// in New York: a chart of several days put each date in the middle of the after hours of the
// day before. This marks them where the New York day begins, and the hours by its clock.

//: How much a mark matters, on the library's own scale. The heaviest that fit are drawn.
const DAY = 50;
const TWELVE_HOURS = 33;
const SIX_HOURS = 32;
const THREE_HOURS = 31;
const HOUR = 30;
const HALF_HOUR = 22;
const FIVE_MINUTES = 21;
const MINUTE = 20;
const SECOND = 10;

const WITHIN_A_DAY = [
  [720, TWELVE_HOURS],
  [360, SIX_HOURS],
  [180, THREE_HOURS],
  [60, HOUR],
  [30, HALF_HOUR],
  [5, FIVE_MINUTES],
  [1, MINUTE],
];

/** The weight of a bar at `time` given the one before it. Epoch seconds. */
export function weightAfter(previous, time) {
  if (easternDayNumber(previous) !== easternDayNumber(time)) return DAY;
  const before = easternMinutes(previous);
  const now = easternMinutes(time);
  const step = WITHIN_A_DAY.find(
    ([minutes]) => Math.floor(before / minutes) !== Math.floor(now / minutes),
  );
  return step ? step[1] : SECOND;
}

export class EasternScale extends defaultHorzScaleBehavior() {
  fillWeightsForPoints(points, startIndex) {
    super.fillWeightsForPoints(points, startIndex);
    for (let index = Math.max(1, startIndex); index < points.length; index += 1) {
      const time = points[index].originalTime;
      // Daily bars carry a date, which has no clock in it to correct.
      const previous = points[index - 1].originalTime;
      if (typeof time !== "number" || typeof previous !== "number") continue;
      points[index].timeWeight = weightAfter(previous, time);
    }
  }
}
