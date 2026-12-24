import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../api.js";

//: How long to leave a vendor alone after a page of the past failed to load.
const RETRY_MS = 5_000;

const NOTHING = { rows: [], done: false, note: null };

/**
 * The past of a chart, a page at a time, as it is scrolled towards.
 *
 * `fetchBefore(oldest)` answers `{ rows, more, note }` for what came before `oldest`, the
 * time of the first row held. `loadMore` is safe to call on every frame of a scroll: one
 * page is in flight at a time and none are asked for once there is nothing further back.
 */
export function useOlderBars(key, first, fetchBefore) {
  const [held, setHeld] = useState({ key, ...NOTHING });
  const [loading, setLoading] = useState(false);
  const mine = held.key === key ? held : NOTHING;
  const now = useRef({});
  now.current = { key, first, fetchBefore, mine };
  const busy = useRef(null);
  const quietUntil = useRef(0);

  useEffect(() => {
    quietUntil.current = 0;
    setLoading(false);
  }, [key]);

  const loadMore = useCallback(async () => {
    const at = now.current;
    const oldest = at.mine.rows[0]?.time ?? at.mine.rows[0]?.at ?? at.first;
    if (oldest === undefined || at.mine.done || busy.current === at.key) return;
    if (performance.now() < quietUntil.current) return;
    busy.current = at.key;
    setLoading(true);
    let page;
    try {
      page = await at.fetchBefore(oldest);
    } catch {
      page = { rows: [], more: true, note: "Older candles could not be loaded." };
    }
    if (busy.current === at.key) busy.current = null;
    // Moved to another symbol or width while it was on its way.
    if (now.current.key !== at.key) return;
    if (page.rows.length === 0 && page.more) quietUntil.current = performance.now() + RETRY_MS;
    setLoading(false);
    setHeld((last) => {
      const rows = last.key === at.key ? last.rows : [];
      return {
        key: at.key,
        rows: page.rows.length ? [...page.rows, ...rows] : rows,
        done: !page.more,
        note: page.note || null,
      };
    });
  }, []);

  return { rows: mine.rows, done: mine.done, note: mine.note, loading, loadMore };
}

const before = (time) => new Date(time * 1000).toISOString();

/** Intraday candles before `time`, already in the shape the chart draws. */
export async function barsBefore(symbol, interval, time) {
  const page = await api.history(symbol, { interval, before: before(time) });
  return { rows: page.bars.filter((bar) => bar.time < time), more: page.more, note: page.note };
}

/** Trades before `time`. */
export async function tradesBefore(symbol, time) {
  const page = await api.tape(symbol, before(time));
  const rows = page.trades.map(([at, price]) => ({ at, price }));
  return { rows: rows.filter((trade) => trade.at < time), more: page.more, note: page.note };
}
