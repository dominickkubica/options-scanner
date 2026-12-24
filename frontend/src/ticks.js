import { useEffect, useState } from "react";
import { easternDay } from "./components/chart/liveBars.js";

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

//: Seconds without a word from the server before the stream is replaced, and the first and
//: longest wait between attempts.
const SILENT_SECONDS = 7;
const REOPEN_SECONDS = [0.5, 10];

let connected = false;
let heardAt = 0;

/** Whether the stream is up, which is a different question from whether anything traded. */
export function isConnected() {
  return connected;
}

const listeners = new Map();
const lateListeners = new Map();
const latest = new Map();
//: Where a contract tracking the stock puts it. Held apart from the trades on purpose:
//: nothing that builds a candle or a quote reads this.
const estimates = new Map();
const estimateListeners = new Map();
//: The last trade of the regular session, kept after extended hours prints replace it.
const regular = new Map();

function deliver(message) {
  const { session, ticks } = JSON.parse(message.data);
  const bySymbol = new Map();
  const lateBySymbol = new Map();
  for (const [symbol, price, at, volume, source, late] of ticks) {
    const tick = { price, at, volume, source, session };
    // A trade that arrived after a newer one. It belongs to a candle already passed, and
    // nothing that shows a price may take it for the current one.
    if (late) {
      if (!lateBySymbol.has(symbol)) lateBySymbol.set(symbol, []);
      lateBySymbol.get(symbol).push(tick);
      continue;
    }
    if (!bySymbol.has(symbol)) bySymbol.set(symbol, []);
    bySymbol.get(symbol).push(tick);
    latest.set(symbol, tick);
    if (session === "open") regular.set(symbol, tick);
  }
  for (const [symbol, batch] of bySymbol) {
    for (const listener of listeners.get(symbol) || []) listener(batch);
  }
  for (const [symbol, late] of lateBySymbol) {
    for (const listener of lateListeners.get(symbol) || []) listener(late);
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
    let retry = null;
    let wait = REOPEN_SECONDS[0];
    const open = () => {
      window.clearTimeout(retry);
      heardAt = Date.now();
      source = new EventSource(`${STREAM}?symbols=${encodeURIComponent(key)}`);
      const heard = () => {
        heardAt = Date.now();
        connected = true;
        wait = REOPEN_SECONDS[0];
      };
      source.addEventListener("hello", heard);
      source.addEventListener("beat", heard);
      source.addEventListener("ticks", (message) => {
        heard();
        deliver(message);
      });
      source.addEventListener("estimates", (message) => {
        heard();
        for (const [symbol, [price, at, wait]] of Object.entries(JSON.parse(message.data))) {
          estimates.set(symbol, { price, at, wait });
          for (const listener of estimateListeners.get(symbol) || []) listener();
        }
      });
      // The browser retries a dropped stream by itself but gives up for good on a refused
      // one, which is what a restarting server looks like.
      source.addEventListener("error", () => reopen());
    };
    const close = () => {
      window.clearTimeout(retry);
      source?.close();
      source = null;
      connected = false;
    };
    const reopen = () => {
      close();
      retry = window.setTimeout(open, wait * 1000);
      wait = Math.min(wait * 2, REOPEN_SECONDS[1]);
    };
    // A stream can also stay open and deliver nothing, after a laptop wakes for one. The
    // server speaks every two seconds, so silence means it is gone.
    const watchdog = window.setInterval(() => {
      if (source && Date.now() - heardAt > SILENT_SECONDS * 1000) reopen();
    }, 1000);
    // A hidden tab holds nothing open, the same rule the polled quotes keep.
    const onVisibility = () => {
      if (document.hidden) close();
      else if (!source) open();
    };
    window.addEventListener("online", onVisibility);
    onVisibility();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("online", onVisibility);
      window.clearInterval(watchdog);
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

/** The same, for trades that arrived out of order. Only a chart of seconds wants them. */
export function onLateTicks(symbol, listener) {
  if (!lateListeners.has(symbol)) lateListeners.set(symbol, new Set());
  lateListeners.get(symbol).add(listener);
  return () => lateListeners.get(symbol)?.delete(listener);
}

/** The newest trade seen in a symbol, or undefined. */
export function latestTick(symbol) {
  return latest.get(symbol);
}

/**
 * A polled quote brought up to its newest trade.
 *
 * In the regular session the trade is the price. Outside it the trade is an extended
 * hours print, carried beside the official close rather than over it. `regular` is the
 * session's last trade: for a quarter hour after the bell the delayed quote has not
 * reached the close, and that trade is nearer to it.
 */
export function withTick(quote, tick, regular) {
  if (!quote || quote.last == null || !tick) return quote;
  if (tick.session === "open") return advance(quote, tick);
  const base = isSettled(quote) ? quote : advance(quote, regular);
  if (!["pre", "post"].includes(tick.session)) return base;
  if (!isSettled(quote) && base === quote) return quote;
  return {
    ...base,
    extended: tick.price,
    extended_change: tick.price - base.last,
    extended_at: new Date(tick.at * 1000).toISOString(),
    extended_session: tick.session,
    extended_feed: tick.source,
  };
}

/** Whether `last` is a finished session's close: the quote's own trade came after it. */
export function isSettled(quote) {
  return ["pre", "post", "closed"].includes(quote?.session);
}

function advance(quote, tick) {
  if (!tick || (quote.as_of && tick.at * 1000 <= Date.parse(quote.as_of))) return quote;
  // Early in the day a delayed quote is still yesterday's, and its price is the close
  // today's move is measured from.
  const rolled = quote.session_date && quote.session_date < easternDay(tick.at);
  const previous = rolled ? quote.last : quote.change == null ? null : quote.last - quote.change;
  const change = previous == null ? null : tick.price - previous;
  return {
    ...quote,
    last: tick.price,
    change,
    change_pct: previous ? change / previous : quote.change_pct,
    volume: tick.volume ?? (rolled ? null : quote.volume),
    session: "open",
    as_of: new Date(tick.at * 1000).toISOString(),
    realtime: true,
    feed: tick.source,
    delay_minutes: null,
  };
}

/**
 * What a list of prices is showing, in a few words.
 *
 * Read from the prices on screen, trades included. Outside the session a finished close
 * is not late, so it is never called delayed.
 */
export function freshness(quotes, now = Date.now()) {
  const shown = quotes.filter(Boolean);
  if (!shown.length) return "";
  if (shown.some((quote) => quote.feed === "stored")) return "stored close";
  const recent = (stamp) => stamp && now - Date.parse(stamp) < 60_000;
  const extended = shown.filter((quote) => recent(quote.extended_at));
  if (extended.length) {
    return extended[0].extended_session === "pre" ? "pre-market live" : "after hours live";
  }
  if (shown.every(isSettled)) return "at the close";
  // One quiet name says nothing about the feed. No trade in any name for a minute does.
  const live = shown.filter((quote) => quote.realtime).length;
  if (live && shown.some((quote) => quote.realtime && recent(quote.as_of))) {
    return live === shown.length ? "live" : `${live} of ${shown.length} live`;
  }
  const delays = shown.map((quote) => quote.delay_minutes).filter((value) => value != null);
  return delays.length ? `${Math.max(...delays)}m delayed` : "delay unknown";
}

/** `freshness` for the pinned list, kept current as trades arrive and as they stop. */
export function useFreshness(symbols, quotes) {
  const [, redraw] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => redraw((count) => count + 1), 2000);
    return () => clearInterval(timer);
  }, []);
  return freshness(symbols.map((name) => withTick(quotes[name], latest.get(name), regular.get(name))));
}

//: How old an estimate itself may be. How long the stock must have been quiet first comes
//: with each estimate, because it was measured per feed.
const ESTIMATE_FRESH_SECONDS = 60;

/** The estimate to show for a symbol, or null while real trades are arriving. */
export function pickEstimate(estimate, tick, now = Date.now() / 1000) {
  if (!estimate || !tick || now - estimate.at > ESTIMATE_FRESH_SECONDS) return null;
  return now - tick.at > estimate.wait ? estimate.price : null;
}

export function useEstimate(symbol) {
  const [, redraw] = useState(0);
  useEffect(() => {
    if (!symbol) return undefined;
    const listener = () => redraw((count) => count + 1);
    if (!estimateListeners.has(symbol)) estimateListeners.set(symbol, new Set());
    estimateListeners.get(symbol).add(listener);
    const timer = window.setInterval(listener, 1000);
    return () => {
      estimateListeners.get(symbol)?.delete(listener);
      window.clearInterval(timer);
    };
  }, [symbol]);
  return pickEstimate(estimates.get(symbol), latest.get(symbol));
}

/** One symbol's quote, redrawn as it trades. */
export function useLiveQuote(symbol, quote) {
  const [, redraw] = useState(0);
  useEffect(() => {
    if (!symbol) return undefined;
    return onTicks(symbol, () => redraw((count) => count + 1));
  }, [symbol]);
  return withTick(quote, latest.get(symbol), regular.get(symbol));
}

/** Render prop form, for a price inside a list. */
export function LiveQuote({ symbol, quote, children }) {
  return children(useLiveQuote(symbol, quote));
}
