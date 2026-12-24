import { useEffect, useState } from "react";
import { api } from "../api.js";
import { Sparkline } from "../components/chart/draw.jsx";
import { ErrorBox, ExtendedPrice, Note, Notes, Panel, useAsync } from "../components/common.jsx";
import SymbolSearch from "../components/SymbolSearch.jsx";
import { dayLabel, groupLabel, money, pct } from "../format.js";
import { LiveQuote, isSettled } from "../ticks.js";
import { prefetchOnHover } from "./Underlying.jsx";

// The landing page.
//
// It answers three questions in order, and the order is the point:
//
//   1. What is pinned, and what is each of those actually worth right now.
//   2. What else is held, and how to reach it.
//   3. What is wrong or waiting.
//
// The number it must not let anyone misread is coverage. There are a few hundred
// symbols with a decade of daily bars and a handful with captured option chains, and
// only the second can be screened. "293 symbols" on its own would be a lie of
// emphasis, so the tile says both and the smaller number is the one in the accent.

//: Sessions of closes behind each card's line: about three months of trading.
const TREND_SESSIONS = 63;

//: How long a fetched trend is reused. It is a three month shape, so a quarter of an hour
//: changes nothing, and coming back to Home should not spend a request per pinned symbol.
const TREND_TTL_MS = 15 * 60 * 1000;

const trendCache = new Map();

//: How many of those requests run at once.
const TREND_LANES = 3;

// Daily closes for the pinned symbols, a few requests at a time. They come out of the same
// request budget as everything else on the page and nothing on a card waits for them.
function useTrends(watchlist) {
  const [trends, setTrends] = useState({});
  const key = (watchlist || []).map((entry) => entry.symbol).join(",");

  useEffect(() => {
    let live = true;
    const queue = key.split(",").filter(Boolean);
    const run = async () => {
      while (live && queue.length > 0) {
        const symbol = queue.shift();
        let held = trendCache.get(symbol);
        if (!held || Date.now() - held.at > TREND_TTL_MS) {
          try {
            const history = await api.history(symbol, { days: TREND_SESSIONS });
            held = { at: Date.now(), values: history.bars.map((bar) => bar.close) };
            trendCache.set(symbol, held);
          } catch {
            // No line is the honest drawing of no history. The card still has its price.
            continue;
          }
        }
        const { values } = held;
        if (live) setTrends((prev) => ({ ...prev, [symbol]: values }));
      }
    };
    for (let lane = 0; lane < TREND_LANES; lane += 1) run();
    return () => {
      live = false;
    };
  }, [key]);

  return trends;
}

// The line is coloured by its own three months, not by today's move beside it.
function trendTone(values) {
  if (!values || values.length < 2) return "flat";
  return values[values.length - 1] >= values[0] ? "up" : "down";
}

/** What the line under it did, so a red line beside a green day explains itself. */
function TrendCaption({ values }) {
  const move = values?.length > 1 ? values[values.length - 1] / values[0] - 1 : null;
  return (
    <div className="trend-caption">
      <span>{Math.round(TREND_SESSIONS / 21)} months</span>
      {move !== null && (
        <span className={move >= 0 ? "up" : "down"}>
          {move >= 0 ? "+" : ""}
          {pct(move, 1)}
        </span>
      )}
    </div>
  );
}

export default function Home({ onSelect, onGoto, order = [], quotes = {} }) {
  const home = useAsync(() => api.home(), [], { cacheKey: "home" });
  const trends = useTrends(home.data?.watchlist);

  if (home.error) return <ErrorBox error={home.error} onRetry={home.reload} />;
  if (!home.data) return <div className="empty-state">loading</div>;

  const data = home.data;
  // The sidebar's order, so dragging a ticker there moves its card here at once.
  const place = (entry) => (order.includes(entry.symbol) ? order.indexOf(entry.symbol) : order.length);
  const pinned = [...(data.watchlist || [])].sort((a, b) => place(a) - place(b));

  return (
    <div className="home">
      <Panel
        title="Find a ticker"
        right={
          <span className="provenance">
            {data.total_symbols} known · {data.with_prices} with prices ·{" "}
            <strong className="accent">{data.screenable} screenable</strong>
          </span>
        }
      >
        <SymbolSearch
          groups={data.groups}
          autoFocus
          onSelect={(entry) => onSelect?.(entry.symbol)}
          onChanged={() => home.reload()}
        />
        <p className="provenance home-hint">
          Price history is not enough to screen a symbol: a chain has to have been
          captured. Pinning one with the star makes the next snapshot run start
          capturing it.
        </p>
      </Panel>

      <Panel
        title="Pinned"
        right={
          <span className="provenance">
            {pinned.length} on the watchlist · these are what the screener scans
          </span>
        }
      >
        {pinned.length === 0 ? (
          <div className="empty-state">
            Nothing is pinned, so the screener has nothing to scan. Search above and
            star a ticker.
          </div>
        ) : (
          <div className="pinned-grid">
            {pinned.map((entry) => {
              // The live quote when there is one, the stored close otherwise. These
              // cards read only from /home, which serves stored closes, so the same
              // symbol showed 315.34 here and 325.88 in the sidebar pill six inches to
              // the left. Two numbers for one price is worse than either being wrong.
              return (
                <LiveQuote key={entry.symbol} symbol={entry.symbol} quote={quotes[entry.symbol]}>
                  {(quote) => {
              const price = quote?.last ?? entry.last_close;
              const change = quote?.change_pct ?? entry.change_pct;
              return (
              <button
                type="button"
                className={`pinned-card ${entry.screenable ? "" : "waiting"}`}
                {...prefetchOnHover(entry.symbol)}
                onClick={() => onSelect?.(entry.symbol)}
              >
                <div className="pinned-head">
                  <span className="pinned-ticker">{entry.symbol}</span>
                  {change !== null && change !== undefined && (
                    <span className={`delta ${change >= 0 ? "up" : "down"}`}>
                      {change >= 0 ? "+" : ""}
                      {pct(change, 2)}
                    </span>
                  )}
                </div>
                <div className="pinned-price">
                  {money(price, 2)} <ExtendedPrice quote={quote} short />
                </div>
                <TrendCaption values={trends[entry.symbol]} />
                <Sparkline
                  values={trends[entry.symbol]}
                  tone={trendTone(trends[entry.symbol])}
                  title={`${entry.symbol} daily closes, last ${TREND_SESSIONS} sessions`}
                />
                <div className="pinned-foot">
                  {/* Labelled, always. A price with no provenance cannot be told apart
                      from a stale one, whichever source it came from. */}
                  {quote?.last != null
                    ? isSettled(quote)
                      ? "At the close"
                      : quote.realtime
                        ? <span className="live-dot" title={`via ${quote.feed}`}>Live</span>
                        : `${quote.delay_minutes ? `${quote.delay_minutes}m delayed` : "Quote"} via ${quote.feed}`
                    : `Close ${dayLabel(entry.price_last, { year: false })}`}
                  {entry.screenable ? (
                    <span title="The last day its option chain was captured">
                      Options {dayLabel(entry.last_capture, { year: false })}
                    </span>
                  ) : (
                    <span className="warn">No options yet</span>
                  )}
                </div>
              </button>
              );
                  }}
                </LiveQuote>
              );
            })}
          </div>
        )}
      </Panel>

      <Panel
        title="Groups"
        right={<span className="provenance">curated by hand, not index membership</span>}
      >
        <div className="group-grid">
          {Object.entries(data.groups)
            .sort(([a], [b]) => a.localeCompare(b))
            .map(([name, count]) => (
              <button
                key={name}
                type="button"
                className="group-tile"
                onClick={() => onGoto?.("browse", { group: name })}
              >
                <span className="group-name">{groupLabel(name)}</span>
                <span className="group-count">
                  {count} <small>symbols</small>
                </span>
              </button>
            ))}
        </div>
        {data.universe_note && <Note>{data.universe_note}</Note>}
      </Panel>

      {data.notes?.length > 0 && (
        <Panel title="Needs attention">
          <Notes items={data.notes} />
        </Panel>
      )}
    </div>
  );
}
