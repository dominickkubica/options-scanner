// Turning pushed trades into the candle that is still forming. Pure, and tested.
//
// The server's bars stay the record. Trades only do two things to them: finish the last
// one, and add the ones the server has not published yet. Every reload replaces what was
// built here with the real bar as soon as there is one.

//: Candle widths that can be built from trades, in seconds.
export const INTERVAL_SECONDS = {
  "1Min": 60,
  "2Min": 120,
  "5Min": 300,
  "15Min": 900,
  "30Min": 1800,
};

//: Grouped here from half hours. The two vendors start their hours thirty minutes apart, so
//: hours asked for from both would interleave.
const HOUR = 3600;
export const HOUR_INTERVAL = "1Hour";

//: Widths no vendor serves a bar for, built here from the tape of trades.
export const TAPE_INTERVALS = { "1Sec": 1, "5Sec": 5, "15Sec": 15, "30Sec": 30 };

//: The width asked of the server for a chart of `interval`.
export function servedInterval(interval) {
  if (TAPE_INTERVALS[interval]) return "1Min";
  return interval === HOUR_INTERVAL ? "30Min" : interval;
}

/** Half hours into hours. A group with any unknown volume has unknown volume. */
export function groupHours(bars) {
  const out = [];
  for (const bar of bars) {
    const time = Math.floor(bar.time / HOUR) * HOUR;
    const last = out[out.length - 1];
    if (last?.time !== time) {
      out.push({ ...bar, time });
      continue;
    }
    last.high = Math.max(last.high, bar.high);
    last.low = Math.min(last.low, bar.low);
    last.close = bar.close;
    last.volume = last.volume == null || bar.volume == null ? null : last.volume + bar.volume;
  }
  return out;
}

//: Candles a tape chart holds, which bounds how far back one can be scrolled.
export const TAPE_KEEP = 60_000;

//: How long a price stays the one a later candle opens from.
const CARRY_SECONDS = 60;

//: Seconds two readings of the day's volume may be apart and still say what one candle
//: traded. Past it the difference covers a gap, and would land on a single candle.
const VOLUME_GAP = 12;

/**
 * Lay trades into candles, in whatever order they came. Two feeds a second or two apart
 * both reach a one second candle, so a trade can belong to one already passed: it widens
 * that candle and moves its close only if nothing later in it has traded.
 *
 * A candle opens at the last price before it, which is what the stock stood at when the
 * second began. Opened at its own first trade, a second with one trade in it is a dash
 * floating beside the last one, and a minute of them cannot be read as a line.
 *
 * `trades` are `{ price, at, traded }`, `traded` being shares where known. Returns a new
 * array; candles nothing touched keep their identity.
 */
export function foldTape(held, trades, seconds) {
  const out = held.slice();
  for (const { price, at, traded } of trades) {
    const time = Math.floor(at / seconds) * seconds;
    let index = out.length - 1;
    while (index >= 0 && out[index].time > time) index -= 1;
    const bar = out[index];
    if (bar && bar.time === time) {
      out[index] = {
        ...bar,
        open: at < bar.first ? price : bar.open,
        high: Math.max(bar.high, price),
        low: Math.min(bar.low, price),
        close: at >= bar.last ? price : bar.close,
        volume: traded ? (bar.volume ?? 0) + traded : bar.volume,
        first: Math.min(bar.first, at),
        last: Math.max(bar.last, at),
      };
    } else {
      const carried = bar && time - bar.time <= CARRY_SECONDS;
      const open = carried ? bar.close : price;
      out.splice(index + 1, 0, {
        time,
        open,
        high: Math.max(open, price),
        low: Math.min(open, price),
        close: price,
        volume: traded || null,
        first: carried ? -Infinity : at,
        last: at,
      });
    }
  }
  return out.length > TAPE_KEEP ? out.slice(-TAPE_KEEP) : out;
}

/**
 * Shares traded between readings of the day's running volume. `held` is the last reading,
 * `{ at, volume }`. Returns the batch with `traded` where it is known, and the new reading.
 */
export function readVolume(held, batch) {
  let last = held;
  const out = batch.map((trade) => {
    if (trade.volume == null || (last && trade.at < last.at)) return trade;
    const grew = last ? trade.volume - last.volume : 0;
    const near = last && trade.at - last.at <= VOLUME_GAP;
    last = { at: trade.at, volume: trade.volume };
    return near && grew > 0 ? { ...trade, traded: grew } : trade;
  });
  return { batch: out, last };
}

//: Candles kept from trades. The server is about a minute behind, so this only has to
//: outlast a few missed reloads.
const KEEP = 30;

/**
 * Fold trades into candles. `ticks` are `{ price, at }`, oldest first, `at` in epoch
 * seconds. Returns a new array; candles no trade touched keep their identity.
 */
export function foldTicks(held, ticks, seconds) {
  const out = held.slice();
  for (const { price, at, traded } of ticks) {
    const time = Math.floor(at / seconds) * seconds;
    const last = out[out.length - 1];
    if (!last || time > last.time) {
      // Unknown rather than zero until a feed says how much traded.
      out.push({ time, open: price, high: price, low: price, close: price, volume: traded || null });
    } else if (time === last.time) {
      out[out.length - 1] = {
        ...last,
        high: Math.max(last.high, price),
        low: Math.min(last.low, price),
        close: price,
        volume: traded ? (last.volume ?? 0) + traded : last.volume,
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
        volume: candle.volume ? Math.max(candle.volume, newest.volume ?? 0) : newest.volume,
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
  if (previous === next) return count;
  if (previous[count - 1].time !== next[count - 1].time) return -1;
  for (let index = 0; index < count - 1; index += 1) {
    if (previous[index] !== next[index]) return -1;
  }
  return count - 1;
}

const SAME = ["time", "open", "high", "low", "close", "volume"];

/**
 * A reload's bars, with every bar that did not change swapped for the one already held.
 * The server answers with new objects each time, and a chart that compares by identity
 * would redraw a whole day to learn that one minute was added.
 */
export function keepIdentity(held, next) {
  if (!held?.length || !next?.length) return next;
  const known = new Map(held.map((bar) => [bar.time, bar]));
  let kept = 0;
  const out = next.map((bar) => {
    const old = known.get(bar.time);
    if (!old || SAME.some((field) => old[field] !== bar[field])) return bar;
    kept += 1;
    return old;
  });
  return kept === held.length && kept === next.length ? held : out;
}

const EASTERN_DAY = new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York" });

/** The New York calendar day of an epoch second, as an ISO date. */
export function easternDay(seconds) {
  return EASTERN_DAY.format(new Date(seconds * 1000));
}
