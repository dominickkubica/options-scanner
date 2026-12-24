import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api.js";
import { bringUp, carryTo, joinBars, layTrade, readCandles, readSeconds, readTrade, widen } from "./btcCandles.js";

// Bitcoin's price, straight from Coinbase to this page.
//
// The server is not in between: a trade is on screen as soon as Coinbase has sent it.
// Coinbase was the busiest of the free feeds measured side by side on 2026-12-24, about 32
// trades a second against Kraken's 3 and Bitstamp's 1, and reached here in about 70 ms.

const PRODUCT = "BTC-USD";
const SOCKET = "wss://ws-feed.exchange.coinbase.com";
const REST = "https://api.exchange.coinbase.com";

//: The feed's heartbeat comes every second, so this much silence means it is gone.
const SILENT_MS = 4_000;
const REOPEN_MS = [300, 8_000];

//: Trades in one page, and the pages asked for together. The limit is ten requests a second.
const PAGE = 1000;
const PAGES = 6;
//: A longer absence than this starts the seconds over instead of fetching all it missed.
const MOST_MISSED = PAGE * 20;

//: One second candles held, about sixteen hours.
const KEEP_SECONDS = 60_000;

//: Milliseconds between redraws of a chart. Each one carries everything since the last.
const DRAW_MS = 50;

//: How far into a second before one with no trade yet is drawn as quiet.
const QUIET_AFTER = 0.45;

export const WIDTHS = [
  ["1s", 1], ["5s", 5], ["15s", 15], ["30s", 30],
  ["1m", 60], ["5m", 300], ["15m", 900], ["1h", 3600], ["1D", 86400],
];
const DAY = 86400;

const feed = {
  socket: null,
  users: 0,
  heardAt: 0,
  wait: REOPEN_MS[0],
  retry: null,
  watch: null,
  connected: false,
  //: What to add to this computer's clock to get Coinbase's, in milliseconds.
  offset: 0,
  delays: [],
  trade: null,
  day: null,
  seconds: [],
  //: The first and last trade the seconds are made of.
  first: null,
  last: null,
  //: Trades that came while missed ones were being fetched, to be laid after them.
  waiting: null,
};
const listeners = new Set();
const tell = (kind, detail) => {
  for (const listener of listeners) listener(kind, detail);
};

const exchangeNow = () => (Date.now() + feed.offset) / 1000;

async function ask(path) {
  const response = await fetch(`${REST}${path}`);
  if (!response.ok) throw new Error(`Coinbase answered ${response.status}`);
  return response.json();
}

async function setClock() {
  let best = Infinity;
  for (let turn = 0; turn < 3; turn += 1) {
    const sent = Date.now();
    try {
      const { epoch } = await ask("/time");
      const took = Date.now() - sent;
      if (took >= best) continue;
      best = took;
      feed.offset = epoch * 1000 - (sent + took / 2);
    } catch {
      return;
    }
  }
}

/** Trades numbered from `from` up to but not including `to`, oldest first. */
async function tradesBetween(from, to) {
  const ends = [];
  for (let end = to; end > from; end -= PAGE) ends.push(end);
  const pages = await Promise.all(
    ends.map(async (end) => {
      const rows = await ask(`/products/${PRODUCT}/trades?limit=${PAGE}&after=${end}`);
      return rows.map(readTrade).filter(({ id }) => id >= Math.max(from, end - PAGE) && id < end);
    }),
  );
  return pages.flat().sort((a, b) => a.id - b.id);
}

function layAll(trades) {
  const bars = [];
  for (const trade of trades) layTrade(bars, trade, 1);
  return bars;
}

function lay(trade) {
  layTrade(feed.seconds, trade, 1);
  if (feed.seconds.length > KEEP_SECONDS + 1000) feed.seconds = feed.seconds.slice(-KEEP_SECONDS);
  if (feed.first === null) feed.first = trade.id;
  feed.last = Math.max(feed.last ?? 0, trade.id);
}

/** The hours of seconds the server keeps, in place of whatever is held. */
async function askServer() {
  try {
    const { rows, first, last } = await api.bitcoinSeconds();
    if (!rows.length || last <= (feed.last ?? 0)) return;
    feed.seconds = readSeconds(rows);
    feed.first = first;
    feed.last = last;
  } catch {
    // Coinbase has them too, a page at a time.
  }
}

/** Fetch what came between the last trade held and `next`, then lay what has come since. */
async function catchUp(next) {
  feed.waiting = [next];
  if (feed.last === null || next.id - feed.last > PAGE) await askServer();
  let missed = [];
  if (feed.last !== null) {
    try {
      if (next.id - feed.last > MOST_MISSED) throw new Error("away too long");
      for (let at = feed.last + 1; at < next.id; at += PAGE * PAGES) {
        missed = missed.concat(await tradesBetween(at, Math.min(next.id, at + PAGE * PAGES)));
      }
    } catch {
      missed = [];
      feed.seconds = [];
      feed.first = null;
      feed.last = null;
    }
  }
  const since = feed.waiting;
  feed.waiting = null;
  for (const trade of missed.concat(since)) {
    if (feed.last === null || trade.id > feed.last) lay(trade);
  }
  tell("reload");
  preload();
}

function take(trade) {
  if (feed.trade && trade.id <= feed.trade.id) return;
  feed.trade = trade;
  feed.delays.push(Date.now() + feed.offset - trade.at * 1000);
  if (feed.delays.length > 60) feed.delays.shift();
  if (feed.waiting) feed.waiting.push(trade);
  else if (feed.last === null || trade.id > feed.last + 1) catchUp(trade);
  else if (trade.id === feed.last + 1) lay(trade);
  tell("trade", trade);
}

function open() {
  window.clearTimeout(feed.retry);
  if (feed.socket || !feed.users || document.hidden) return;
  feed.heardAt = Date.now();
  const socket = new WebSocket(SOCKET);
  feed.socket = socket;
  socket.onopen = () => {
    socket.send(JSON.stringify({
      type: "subscribe", product_ids: [PRODUCT], channels: ["matches", "ticker", "heartbeat"],
    }));
    setClock();
  };
  socket.onmessage = ({ data }) => {
    if (feed.socket !== socket) return;
    feed.heardAt = Date.now();
    const message = JSON.parse(data);
    if (message.type === "match") {
      if (!feed.connected) {
        feed.connected = true;
        feed.wait = REOPEN_MS[0];
      }
      take(readTrade(message));
    } else if (message.type === "ticker") {
      feed.day = {
        open: +message.open_24h,
        high: +message.high_24h,
        low: +message.low_24h,
        volume: +message.volume_24h,
        bid: +message.best_bid,
        ask: +message.best_ask,
      };
    }
  };
  socket.onclose = () => feed.socket === socket && reopen();
}

function close() {
  window.clearTimeout(feed.retry);
  const { socket } = feed;
  feed.socket = null;
  feed.connected = false;
  socket?.close();
}

function reopen() {
  close();
  feed.retry = window.setTimeout(open, feed.wait);
  feed.wait = Math.min(feed.wait * 2, REOPEN_MS[1]);
}

const onVisibility = () => (document.hidden ? close() : open());

/** Hear every trade. The connection is held while anything listens and the tab is visible. */
function listen(listener) {
  listeners.add(listener);
  feed.users += 1;
  if (feed.users === 1) {
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("online", open);
    // A connection can also stay open and deliver nothing, after a laptop wakes for one.
    feed.watch = window.setInterval(() => {
      if (feed.socket && Date.now() - feed.heardAt > SILENT_MS) reopen();
    }, 1000);
    open();
  }
  return () => {
    listeners.delete(listener);
    feed.users -= 1;
    if (feed.users) return;
    document.removeEventListener("visibilitychange", onVisibility);
    window.removeEventListener("online", open);
    window.clearInterval(feed.watch);
    close();
  };
}

/** Run `draw` at once, then no more than once each `DRAW_MS`, never missing the last. */
function paced(draw) {
  let drawnAt = 0;
  let timer = null;
  const now = () => {
    timer = null;
    drawnAt = performance.now();
    draw();
  };
  const pace = () => {
    if (timer !== null) return;
    const wait = DRAW_MS - (performance.now() - drawnAt);
    if (wait <= 0) now();
    else timer = window.setTimeout(now, wait);
  };
  pace.stop = () => window.clearTimeout(timer);
  return pace;
}

const median = (values) => [...values].sort((a, b) => a - b)[Math.floor(values.length / 2)];

/** The newest price, the last day's figures, and how far behind the exchange this is. */
export function useBtcPrice() {
  const read = () => ({
    price: feed.trade?.price ?? null,
    at: feed.trade?.at ?? null,
    connected: feed.connected,
    behind: feed.delays.length ? Math.max(0, Math.round(median(feed.delays))) : null,
    day: feed.day,
  });
  const [state, setState] = useState(read);
  useEffect(() => {
    const draw = paced(() => setState(read()));
    const off = listen(draw);
    // Also on a clock, so a feed that has stopped is seen to have.
    const timer = window.setInterval(draw, 1000);
    return () => {
      off();
      draw.stop();
      window.clearInterval(timer);
    };
  }, []);
  return state;
}

//: Most candles Coinbase answers with at once.
const SERVED = 300;

async function servedCandles(seconds, end, count = SERVED) {
  const iso = (at) => new Date(at * 1000).toISOString();
  const start = end - (count - 1) * seconds;
  return readCandles(
    await ask(`/products/${PRODUCT}/candles?granularity=${seconds}&start=${iso(start)}&end=${iso(end)}`),
  ).filter((bar) => bar.time <= end);
}

//: Pages of the past fetched together when a chart is scrolled towards its oldest candle.
const BACK_PAGES = 4;

const olderCandles = async (seconds, end, pages) =>
  (await Promise.all(
    Array.from({ length: pages }, (_, turn) =>
      servedCandles(seconds, end - (pages - 1 - turn) * SERVED * seconds)),
  )).flat();

//: What each width last held, so opening one again draws at once. The seconds heard since
//: bring it up to now, so it is never drawn out of date.
const kept = new Map();
let preloading = false;

/** Have every wide chart ready before it is asked for. */
async function preload() {
  if (preloading) return;
  preloading = true;
  for (const [, seconds] of WIDTHS) {
    if (seconds < 60 || kept.has(seconds)) continue;
    const end = Math.floor(exchangeNow() / seconds) * seconds;
    try {
      const bars = await olderCandles(seconds, end, 2);
      if (!kept.has(seconds)) kept.set(seconds, { bars, done: false });
    } catch {
      break;
    }
  }
  preloading = false;
}

//: A day is drawn by its date, which is the UTC one: that is when Coinbase's days turn over.
const dated = (bar) => ({ ...bar, time: new Date(bar.time * 1000).toISOString().slice(0, 10) });

const NOTHING = { bars: [], ready: false, note: null };

/** Candles `seconds` wide, moving with every trade, and as far back as they are scrolled. */
export function useBtcCandles(seconds) {
  const [state, setState] = useState({ seconds, ...NOTHING });
  const [loading, setLoading] = useState(false);
  const fine = seconds < 60;
  const store = useRef(null);

  useEffect(() => {
    const held = { bars: [], ready: false, note: null, done: false, busy: false, gone: false, quietUntil: 0 };
    store.current = held;
    setLoading(false);
    let shown = new Map();

    const show = () => {
      if (held.gone) return;
      let bars = held.bars.slice();
      if (seconds === DAY) {
        // Only what changed gets a new object, or every trade would redraw every day.
        const next = new Map();
        bars = bars.map((bar) => {
          const day = shown.get(bar) || dated(bar);
          next.set(bar, day);
          return day;
        });
        shown = next;
      }
      setState({ seconds, bars, ready: held.ready, note: held.note });
    };
    const draw = paced(show);

    const load = async () => {
      if (fine) {
        held.bars = widen(feed.seconds, seconds);
        held.ready = held.bars.length > 0;
        show();
        return;
      }
      const end = Math.floor(exchangeNow() / seconds) * seconds;
      try {
        // Drawn from what was kept first, where the seconds reach back to meet it.
        const old = kept.get(seconds);
        const newest = old?.bars[old.bars.length - 1]?.time;
        const heard = feed.seconds[0]?.time;
        const joins = newest !== undefined && heard !== undefined && heard <= newest;
        if (joins && !held.bars.length) {
          held.bars = bringUp(old.bars, feed.seconds, seconds);
          held.done = old.done;
          held.ready = true;
          show();
        }
        const page = await olderCandles(seconds, end, joins ? 1 : 2);
        if (held.gone) return;
        const first = page[0]?.time ?? Infinity;
        const past = held.bars.filter((bar) => bar.time < first);
        const meets = past.length && first - past[past.length - 1].time <= seconds;
        if (!meets) held.done = false;
        held.bars = bringUp(meets ? past.concat(page) : page, feed.seconds, seconds);
        held.note = null;
      } catch {
        if (held.gone) return;
        held.note = "Earlier candles could not be loaded.";
        if (!held.bars.length) held.bars = widen(feed.seconds, seconds);
      }
      held.ready = held.bars.length > 0;
      show();
    };

    // The exchange's own candle, once it has closed, replaces the one built here.
    const settle = async () => {
      if (document.hidden || !held.ready) return;
      const forming = Math.floor(exchangeNow() / seconds) * seconds;
      try {
        const closed = new Map(
          (await servedCandles(seconds, forming, 6)).filter((bar) => bar.time < forming).map((bar) => [bar.time, bar]),
        );
        if (held.gone) return;
        let changed = false;
        held.bars.forEach((bar, index) => {
          const real = index >= held.bars.length - 8 && closed.get(bar.time);
          if (!real || ["open", "high", "low", "close", "volume"].every((key) => real[key] === bar[key])) return;
          held.bars[index] = real;
          changed = true;
        });
        if (changed) draw();
      } catch {
        // The one built here stands until the next look.
      }
    };

    // Seconds from before the page opened, once there is a trade to count back from.
    const reachBack = async () => {
      if (held.busy || held.done || held.gone || performance.now() < held.quietUntil) return;
      if (fine && feed.first === null) return;
      held.busy = true;
      setLoading(true);
      try {
        if (fine) {
          const { first } = feed;
          const older = layAll(await tradesBetween(first - PAGE * PAGES, first));
          if (feed.first === first) {
            feed.seconds = joinBars(older, feed.seconds);
            feed.first = first - PAGE * PAGES;
          }
          if (!held.gone) {
            held.bars = widen(feed.seconds, seconds);
            held.ready = held.bars.length > 0;
            held.done = feed.seconds.length >= KEEP_SECONDS;
          }
        } else if (held.bars.length) {
          const older = await olderCandles(seconds, held.bars[0].time - seconds, BACK_PAGES);
          held.done = older.length < SERVED;
          held.bars = older.concat(held.bars);
        }
        held.note = null;
      } catch {
        held.quietUntil = performance.now() + 5_000;
        held.note = "Earlier candles could not be loaded.";
      }
      held.busy = false;
      if (held.gone) return;
      setLoading(false);
      show();
    };
    held.reachBack = reachBack;

    load();
    // The server had none to give, so they are counted back from the trade just heard.
    const short = () => fine && feed.first !== null && !feed.waiting && feed.seconds.length < 300;
    if (short()) reachBack();
    const off = listen((kind, trade) => {
      if (kind === "reload") {
        load();
        if (short()) reachBack();
        return;
      }
      if (feed.waiting) return;
      if (!held.ready) return;
      layTrade(held.bars, trade, seconds);
      draw();
    });
    const settling = fine ? null : window.setInterval(settle, 15_000);
    // Seconds pass whether or not anything trades in them.
    const clock = fine && window.setInterval(() => {
      if (!held.ready || !feed.connected || feed.waiting || document.hidden) return;
      const until = Math.floor((exchangeNow() - QUIET_AFTER) / seconds) * seconds + seconds;
      const count = held.bars.length;
      carryTo(feed.seconds, Math.floor(exchangeNow() - QUIET_AFTER) + 1, 1);
      carryTo(held.bars, until, seconds);
      if (held.bars.length !== count) draw();
    }, 250);
    return () => {
      held.gone = true;
      if (!fine && held.ready) kept.set(seconds, { bars: held.bars, done: held.done });
      off();
      draw.stop();
      window.clearInterval(settling);
      window.clearInterval(clock);
    };
  }, [seconds, fine]);

  const loadMore = useCallback(() => store.current?.reachBack?.(), []);
  return { ...(state.seconds === seconds ? state : NOTHING), older: { loading, loadMore } };
}
