import { useEffect, useState } from "react";

// Last trades, pushed by the server.
//
// One connection for the whole page, shared by everything that shows a price. Components
// subscribe to the one symbol they draw, so a trade in NVDA redraws NVDA's pill and
// nothing else. If the stream is refused or drops, prices fall back to the polled quotes
// that were already there: this only ever makes a number newer.

const STREAM = "/api/live/ticks";

//: Seconds without a trade before a price stops being called live.
export const QUIET_SECONDS = 20;

//: Symbols one page follows. Under the server's ceiling of thirty, so a second tab on a
//: different symbol still fits.
const MAX_FOLLOWED = 25;

const listeners = new Map();
const latest = new Map();

function deliver(message) {
  const { session, ticks } = JSON.parse(message.data);
  const bySymbol = new Map();
  for (const [symbol, price, at, volume, source] of ticks) {
    const tick = { price, at, volume, source, session };
    if (!bySymbol.has(symbol)) bySymbol.set(symbol, []);
    bySymbol.get(symbol).push(tick);
    latest.set(symbol, tick);
  }
  for (const [symbol, batch] of bySymbol) {
    for (const listener of listeners.get(symbol) || []) listener(batch);
  }
}

/**
 * Hold the page's one connection open for these symbols. Called once, by the app, with
 * the symbol being looked at first: past the limit the rest keep their polled prices.
 */
export function useTickFeed(symbols) {
  const key = symbols.slice(0, MAX_FOLLOWED).sort().join(",");
  useEffect(() => {
    if (!key) return undefined;
    let source = null;
    const open = () => {
      source = new EventSource(`${STREAM}?symbols=${encodeURIComponent(key)}`);
      source.addEventListener("ticks", deliver);
    };
    const close = () => {
      source?.close();
      source = null;
    };
    // A hidden tab holds nothing open, the same rule the polled quotes keep.
    const onVisibility = () => {
      if (document.hidden) close();
      else if (!source) open();
    };
    onVisibility();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      close();
    };
  }, [key]);
}

/** Call `listener` with each batch of trades in one symbol. Returns an unsubscribe. */
export function onTicks(symbol, listener) {
  if (!listeners.has(symbol)) listeners.set(symbol, new Set());
  listeners.get(symbol).add(listener);
  return () => listeners.get(symbol)?.delete(listener);
}

/** The newest trade seen in a symbol, or undefined. */
export function latestTick(symbol) {
  return latest.get(symbol);
}

/**
 * A polled quote brought up to its newest trade.
 *
 * Only in the regular session. Outside it a trade is an extended hours print, which the
 * quote carries beside the official close rather than over it.
 */
export function withTick(quote, tick) {
  if (!quote || quote.last == null || !tick || tick.session !== "open") return quote;
  if (quote.as_of && tick.at * 1000 <= Date.parse(quote.as_of)) return quote;
  const previous = quote.change == null ? null : quote.last - quote.change;
  const change = previous == null ? null : tick.price - previous;
  return {
    ...quote,
    last: tick.price,
    change,
    change_pct: previous ? change / previous : quote.change_pct,
    volume: tick.volume ?? quote.volume,
    as_of: new Date(tick.at * 1000).toISOString(),
    realtime: true,
    feed: tick.source,
    delay_minutes: null,
  };
}

/** One symbol's quote, redrawn as it trades. */
export function useLiveQuote(symbol, quote) {
  const [, redraw] = useState(0);
  useEffect(() => {
    if (!symbol) return undefined;
    return onTicks(symbol, () => redraw((count) => count + 1));
  }, [symbol]);
  return withTick(quote, latest.get(symbol));
}

/** Render prop form, for a price inside a list. */
export function LiveQuote({ symbol, quote, children }) {
  return children(useLiveQuote(symbol, quote));
}
