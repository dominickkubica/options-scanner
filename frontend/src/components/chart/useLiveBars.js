import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../../api.js";
import { latestTick, onLateTicks, onTicks } from "../../ticks.js";
import {
  INTERVAL_SECONDS,
  easternDay,
  foldTape,
  foldTicks,
  foldToday,
  keepIdentity,
  mergeLive,
  mergeToday,
  readVolume,
} from "./liveBars.js";
import { tradesBefore, useOlderBars } from "./useOlderBars.js";

/**
 * The server's bars with the newest trades laid over them.
 *
 * `session` is the day an intraday chart is showing, or null for daily candles. A chart
 * of any other day than the one being traded is returned untouched.
 */
export function useLiveBars(symbol, served, { session, interval }) {
  // A reload hands back new objects for bars that did not change.
  const heldBars = useRef(null);
  const bars = useMemo(() => {
    heldBars.current = keepIdentity(heldBars.current, served);
    return heldBars.current;
  }, [served]);
  // Kept with its key, so trades in the last symbol never land on the next one's candles
  // in the render between switching and clearing.
  const key = `${symbol}|${session || ""}|${interval}`;
  const [live, setLive] = useState({ key, candles: [], today: null });

  useEffect(() => {
    if (!symbol) return undefined;
    let candles = [];
    let today = null;
    let volume = null;
    const take = (arrived) => {
      const read = readVolume(volume, arrived);
      volume = read.last;
      const { batch } = read;
      const day = easternDay(batch[batch.length - 1].at);
      if (session) {
        const seconds = INTERVAL_SECONDS[interval];
        if (session !== day || !seconds) return;
        candles = foldTicks(candles, batch, seconds);
      } else {
        // The daily candle is the regular session's. An extended hours print is not in it.
        const regular = batch.filter((tick) => tick.session === "open");
        if (regular.length === 0) return;
        today = foldToday(today, regular, day);
      }
      setLive({ key, candles, today });
    };
    // The last trade already seen, so a quiet name does not open a trade behind.
    const last = latestTick(symbol);
    if (last) take([last]);
    return onTicks(symbol, take);
  }, [key, symbol, session, interval]);

  // The candle the server ended on is finished with trades each time, so it is a new object
  // on every one of them. Compared by value, or a trade would redraw the whole day.
  const drawn = useRef(null);
  return useMemo(() => {
    const lay = () => {
      if (!bars?.length || live.key !== key) return bars;
      const intraday = typeof bars[bars.length - 1].time === "number";
      if (session) return intraday ? mergeLive(bars, live.candles) : bars;
      return intraday ? bars : mergeToday(bars, live.today);
    };
    drawn.current = keepIdentity(drawn.current, lay());
    return drawn.current;
  }, [bars, live, key, session]);
}

//: Milliseconds between looks for trades the stream lost while the tab was hidden or the
//: connection was down.
const TAPE_RELOAD_MS = 60_000;

const NO_CANDLES = { candles: [], ready: false, note: null };

/**
 * Candles finer than a minute, built from the last hour of trades, every one since, and as
 * many from before as the chart has been scrolled back to.
 *
 * `seconds` null means the chart is not showing any. Changing the width refolds the tape
 * already in hand, so switching between them asks the server for nothing.
 */
export function useTapeBars(symbol, seconds) {
  const tape = useRef({ symbol: null, trades: [], volume: null });
  // `era` moves on when trades were missed, so nothing older is joined on across the hole.
  const [loaded, setLoaded] = useState({ symbol: null, count: 0, note: null, era: 0 });
  const fetchBefore = useCallback((time) => tradesBefore(symbol, time), [symbol]);
  const older = useOlderBars(`${symbol}|${loaded.era}`, loaded.first, fetchBefore);
  const past = older.rows;
  const [state, setState] = useState({ key: null, ...NO_CANDLES });
  const drawn = useRef({ key: null, candles: [] });
  const key = `${symbol}|${seconds}`;
  const wanted = Boolean(symbol && seconds);

  useEffect(() => {
    if (!wanted) return undefined;
    let gone = false;
    if (tape.current.symbol !== symbol) tape.current = { symbol, trades: [], volume: null };
    const load = async () => {
      if (document.hidden) return;
      let answer = null;
      try {
        answer = await api.tape(symbol);
      } catch {
        // The live trades still draw. The note says what is missing.
      }
      if (gone) return;
      const hour = (answer?.trades || []).map(([at, price]) => ({ at, price }));
      const held = tape.current.trades;
      const start = hour.length ? hour[0].at : Infinity;
      // Nothing held reaches the server's hour: the page slept through what is between.
      const hole = held.length > 0 && hour.length > 0 && held[held.length - 1].at < start;
      // What arrived here since the server answered is newer than all of it, and what has
      // aged out of its hour is still what the older pages join on to.
      const edge = hour.length ? hour[hour.length - 1].at : 0;
      const early = hole ? [] : held.filter((trade) => trade.at < start);
      const since = held.filter((trade) => trade.at >= start && (trade.at > edge || trade.traded));
      tape.current.trades = hour.length ? [...early, ...hour, ...since] : held;
      const note = answer ? answer.note : "Earlier trades could not be loaded.";
      setLoaded((last) => ({
        symbol,
        count: last.count + 1,
        note,
        era: last.era + (hole ? 1 : 0),
        first: tape.current.trades[0]?.at ?? Date.now() / 1000,
      }));
    };
    load();
    const timer = window.setInterval(load, TAPE_RELOAD_MS);
    const onVisible = () => !document.hidden && load();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      gone = true;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [symbol, wanted]);

  useEffect(() => {
    if (!wanted) return undefined;
    const ready = loaded.symbol === symbol;
    let candles = ready ? foldTape([], [...past, ...tape.current.trades], seconds) : [];
    // Compared by value against what is drawn, so a reload that found nothing redraws nothing.
    if (drawn.current.key === key) candles = keepIdentity(drawn.current.candles, candles);
    const show = () => {
      drawn.current = { key, candles };
      setState({ key, candles, ready, note: loaded.note });
    };
    if (ready) show();
    const take = (batch) => {
      const read = readVolume(tape.current.volume, batch);
      tape.current.volume = read.last;
      tape.current.trades.push(...read.batch);
      if (!ready) return;
      candles = foldTape(candles, read.batch, seconds);
      show();
    };
    const offs = [onTicks(symbol, take), onLateTicks(symbol, take)];
    return () => offs.forEach((off) => off());
  }, [symbol, seconds, wanted, loaded, key, past]);

  return { ...(wanted && state.key === key ? state : NO_CANDLES), older };
}
