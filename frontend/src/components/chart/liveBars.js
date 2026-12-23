// Turning pushed trades into the candle that is still forming. Pure, and tested.
//
// The server's bars stay the record. Trades only do two things to them: finish the last
// one, and add the ones the server has not published yet. Every reload replaces what was
// built here with the real bar as soon as there is one.

//: Candle widths that can be built from trades, in seconds.
export const INTERVAL_SECONDS = { "1Min": 60, "2Min": 120, "5Min": 300, "15Min": 900 };

//: Candles kept from trades. The server is about a minute behind, so this only has to
//: outlast a few missed reloads.
const KEEP = 30;

/**
 * Fold trades into candles. `ticks` are `{ price, at }`, oldest first, `at` in epoch
 * seconds. Returns a new array; candles no trade touched keep their identity.
 */
export function foldTicks(held, ticks, seconds) {
  const out = held.slice();
  for (const { price, at } of ticks) {
    const time = Math.floor(at / seconds) * seconds;
    const last = out[out.length - 1];
    if (!last || time > last.time) {
      // Volume is unknown rather than zero: a price feed does not say how much traded.
      out.push({ time, open: price, high: price, low: price, close: price, volume: null });
    } else if (time === last.time) {
      out[out.length - 1] = {
        ...last,
        high: Math.max(last.high, price),
        low: Math.min(last.low, price),
        close: price,
      };
    }
    // A trade older than the forming candle is dropped. That candle is the server's.
  }
  return out.slice(-KEEP);
}

/** Lay candles built from trades over the server's bars. */
export function mergeLive(bars, live) {
  if (!bars?.length || !live.length) return bars;
  const newest = bars[bars.length - 1];
  const out = bars.slice();
  for (const candle of live) {
    if (candle.time < newest.time) continue;
    if (candle.time === newest.time) {
      out[bars.length - 1] = {
        ...newest,
        high: Math.max(newest.high, candle.high),
        low: Math.min(newest.low, candle.low),
        close: candle.close,
      };
    } else {
      out.push(candle);
    }
  }
  return out.length === bars.length && out[bars.length - 1] === newest ? bars : out;
}

/**
 * Move today's daily candle. Only today's: when the server has not opened a bar for the
 * session yet there is no open to draw one from, so nothing is invented here.
 */
export function mergeToday(bars, today) {
  const last = bars?.[bars.length - 1];
  if (!today || !last || last.time !== today.day) return bars;
  return [
    ...bars.slice(0, -1),
    {
      ...last,
      high: Math.max(last.high, today.high),
      low: Math.min(last.low, today.low),
      close: today.close,
      volume: today.volume ? Math.max(today.volume, last.volume ?? 0) : last.volume,
    },
  ];
}

/** Fold trades into one running day. Starts again when the day changes. */
export function foldToday(held, ticks, day) {
  let out = held?.day === day ? held : null;
  for (const { price, volume } of ticks) {
    out = out
      ? {
          ...out,
          high: Math.max(out.high, price),
          low: Math.min(out.low, price),
          close: price,
          volume: volume ?? out.volume,
        }
      : { day, high: price, low: price, close: price, volume: volume ?? null };
  }
  return out;
}

/**
 * Where a chart can start updating instead of being handed everything again, or -1.
 *
 * Redrawing the whole series four times a second is what makes a live chart stutter, and
 * almost every change is to its last candle.
 */
export function tailStart(previous, next) {
  const count = previous?.length ?? 0;
  if (count === 0 || next.length < count || next.length - count > KEEP) return -1;
  if (previous[count - 1].time !== next[count - 1].time) return -1;
  for (let index = 0; index < count - 1; index += 1) {
    if (previous[index] !== next[index]) return -1;
  }
  return count - 1;
}

const EASTERN_DAY = new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York" });

/** The New York calendar day of an epoch second, as an ISO date. */
export function easternDay(seconds) {
  return EASTERN_DAY.format(new Date(seconds * 1000));
}
