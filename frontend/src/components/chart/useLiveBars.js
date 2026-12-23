import { useEffect, useMemo, useState } from "react";
import { latestTick, onTicks } from "../../ticks.js";
import {
  INTERVAL_SECONDS,
  easternDay,
  foldTicks,
  foldToday,
  mergeLive,
  mergeToday,
} from "./liveBars.js";

/**
 * The server's bars with the newest trades laid over them.
 *
 * `session` is the day an intraday chart is showing, or null for daily candles. A chart
 * of any other day than the one being traded is returned untouched.
 */
export function useLiveBars(symbol, bars, { session, interval }) {
  // Kept with its key, so trades in the last symbol never land on the next one's candles
  // in the render between switching and clearing.
  const key = `${symbol}|${session || ""}|${interval}`;
  const [live, setLive] = useState({ key, candles: [], today: null });

  useEffect(() => {
    if (!symbol) return undefined;
    let candles = [];
    let today = null;
    const take = (batch) => {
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

  return useMemo(() => {
    if (!bars?.length || live.key !== key) return bars;
    const intraday = typeof bars[bars.length - 1].time === "number";
    if (session) return intraday ? mergeLive(bars, live.candles) : bars;
    return intraday ? bars : mergeToday(bars, live.today);
  }, [bars, live, key, session]);
}
