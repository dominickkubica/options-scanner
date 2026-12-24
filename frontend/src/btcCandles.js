// Turning bitcoin trades into candles. Pure, and tested.
//
// A bar here is `{ time, open, high, low, close, volume, last }`, `time` in epoch seconds
// and `last` the newest trade in it. Functions that change a list change it in place, but
// put a new object where a bar changed, so a chart can tell which one to redraw.

//: Quiet seconds drawn in one go. Longer than this is a hole in what was heard, not quiet.
const MOST_QUIET = 300;

const flat = (time, price) => ({
  time, open: price, high: price, low: price, close: price, volume: 0, last: time,
});

/** Carry the last price through candles nothing traded in, up to but not including `time`. */
export function carryTo(bars, time, seconds) {
  const last = bars[bars.length - 1];
  if (!last || (time - last.time) / seconds > MOST_QUIET) return;
  for (let at = last.time + seconds; at < time; at += seconds) bars.push(flat(at, last.close));
}

/** Lay one trade, `{ price, at, size }`, into the candles. It may be a little late. */
export function layTrade(bars, { price, at, size }, seconds) {
  const time = Math.floor(at / seconds) * seconds;
  carryTo(bars, time, seconds);
  let index = bars.length - 1;
  while (index >= 0 && bars[index].time > time) index -= 1;
  const bar = bars[index];
  if (bar?.time !== time) {
    // Older than everything held. It belongs to a page of the past.
    if (index < 0 && bars.length) return;
    // Opens at the price before it, which is what bitcoin stood at when the candle began.
    const near = bar && time - bar.time <= seconds * MOST_QUIET;
    const open = near ? bar.close : price;
    bars.splice(index + 1, 0, {
      time, open, high: Math.max(open, price), low: Math.min(open, price), close: price, volume: size, last: at,
    });
    return;
  }
  const newest = at >= bar.last;
  bars[index] = {
    ...bar,
    high: Math.max(bar.high, price),
    low: Math.min(bar.low, price),
    close: newest ? price : bar.close,
    volume: bar.volume + size,
    last: newest ? at : bar.last,
  };
  // Quiet candles after it were carrying the price before this one.
  for (let next = index + 1; newest && next < bars.length && bars[next].volume === 0; next += 1) {
    bars[next] = flat(bars[next].time, price);
  }
}

const join = (a, b) => ({
  time: a.time,
  open: a.open,
  high: Math.max(a.high, b.high),
  low: Math.min(a.low, b.low),
  close: b.close,
  volume: a.volume + b.volume,
  last: b.last,
});

/** Candles from two stretches of trades that meet and do not overlap. */
export function joinBars(older, newer, seconds = 1) {
  if (!older.length) return newer;
  if (!newer.length) return older;
  const out = older.slice();
  const [first, ...rest] = newer;
  if (out[out.length - 1].time === first.time) {
    out.push(join(out.pop(), first));
  } else {
    carryTo(out, first.time, seconds);
    out.push(first);
  }
  // Not a spread into `push`, which overflows the stack on a long list.
  return out.concat(rest);
}

/** The server's seconds, `[time, open, high, low, close, volume]`, which leave out quiet ones. */
export function readSeconds(rows) {
  const bars = [];
  for (const [time, first, high, low, close, volume] of rows) {
    carryTo(bars, time, 1);
    const last = bars[bars.length - 1];
    const open = last?.time === time - 1 ? last.close : first;
    bars.push({
      time, open, high: Math.max(open, high), low: Math.min(open, low), close, volume, last: time + 0.999,
    });
  }
  return bars;
}

/** Seconds into wider candles. */
export function widen(bars, seconds) {
  if (seconds === 1) return bars.slice();
  const out = [];
  for (const bar of bars) {
    const time = Math.floor(bar.time / seconds) * seconds;
    const held = out[out.length - 1];
    if (held?.time === time) out[out.length - 1] = join(held, bar);
    else out.push({ ...bar, time });
  }
  return out;
}

/**
 * The exchange's own candles brought up to now with the seconds heard since.
 *
 * Its newest one already holds some of the same trades, so the volume is whichever of the
 * two saw more. The rest cannot be counted twice.
 */
export function bringUp(served, heard, seconds) {
  const out = served.slice();
  const newest = served[served.length - 1];
  for (const bar of widen(heard, seconds)) {
    if (newest && bar.time < newest.time) continue;
    if (bar.time !== newest?.time) {
      out.push(bar);
      continue;
    }
    out[served.length - 1] = {
      ...newest,
      high: Math.max(newest.high, bar.high),
      low: Math.min(newest.low, bar.low),
      close: bar.close,
      volume: Math.max(newest.volume, bar.volume),
      last: bar.last,
    };
  }
  return out;
}

/** Coinbase's rows, newest first as `[time, low, high, open, close, volume]`, as bars. */
export function readCandles(rows) {
  return rows
    .map(([time, low, high, open, close, volume]) => ({
      time, open, high, low, close, volume, last: time,
    }))
    .sort((a, b) => a.time - b.time);
}

/** One trade as Coinbase writes it, over either of its feeds. */
export function readTrade(row) {
  return { id: row.trade_id, price: +row.price, size: +row.size, at: Date.parse(row.time) / 1000 };
}
