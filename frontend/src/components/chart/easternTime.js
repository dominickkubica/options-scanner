// New York wall clock time for an epoch second, quickly.
//
// The runtime's time zone database is the only thing that knows when daylight saving
// starts, and asking it costs microseconds: nothing once, and most of a frame when a chart
// asks for every bar of a day on every trade. The offset can only change on the hour, so it
// is asked once an hour of data and remembered.

const FORMAT = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York",
  hour: "2-digit",
  hour12: false,
});

const HOUR = 3600;
const offsets = new Map();

function offsetHours(hour) {
  let offset = offsets.get(hour);
  if (offset === undefined) {
    // Midnight formats as 24 in some engines.
    const local = Number(FORMAT.format(new Date(hour * HOUR * 1000))) % 24;
    offset = (local - (hour % 24) + 24) % 24;
    offsets.set(hour, offset);
  }
  return offset;
}

/** Minutes since midnight in New York. */
export function easternMinutes(epochSeconds) {
  const hour = Math.floor(epochSeconds / HOUR);
  const local = (hour + offsetHours(hour)) % 24;
  return local * 60 + Math.floor((epochSeconds - hour * HOUR) / 60);
}

/** The New York calendar day, as whole days since 1970. */
export function easternDayNumber(epochSeconds) {
  const hour = Math.floor(epochSeconds / HOUR);
  const offset = offsetHours(hour);
  return Math.floor((hour + (offset > 12 ? offset - 24 : offset)) / 24);
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

/** That day in words: "Dec 22", or "Tue Dec 22" with the weekday. */
export function easternDayName(epochSeconds, weekday = false) {
  const day = new Date(easternDayNumber(epochSeconds) * 24 * HOUR * 1000);
  const name = `${MONTHS[day.getUTCMonth()]} ${day.getUTCDate()}`;
  return weekday ? `${WEEKDAYS[day.getUTCDay()]} ${name}` : name;
}
