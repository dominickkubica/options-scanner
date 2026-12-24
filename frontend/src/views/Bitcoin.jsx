import { useState } from "react";
import { WIDTHS, useBtcCandles, useBtcPrice } from "../btc.js";
import BigRun from "../components/BigRun.jsx";
import PriceLights from "../components/PriceLights.jsx";
import PriceChart from "../components/chart/PriceChart.jsx";
import { Panel, Stat } from "../components/common.jsx";
import { compact, money, pct } from "../format.js";

//: Seconds without a trade before the badge says so. Bitcoin rarely goes two.
const QUIET_SECONDS = 10;

//: A second can trade a thousandth of a coin, which is not zero.
const coins = (value) => (value == null || value >= 1000 ? compact(value) : value.toFixed(value < 10 ? 3 : 1));

function Badge({ btc }) {
  if (!btc.price) return null;
  const quiet = Date.now() / 1000 - btc.at;
  return (
    <span
      className={`live-badge ${btc.connected ? "" : "quiet"}`}
      title="How long after a trade on Coinbase it reaches this page"
    >
      {!btc.connected
        ? "Reconnecting"
        : quiet > QUIET_SECONDS
          ? `Live, last trade ${Math.round(quiet)}s ago`
          : `Live, ${btc.behind} ms behind`}
    </span>
  );
}

/** Bitcoin by the second, from Coinbase. */
export default function Bitcoin() {
  const [width, setWidth] = useState("1s");
  const seconds = WIDTHS.find(([id]) => id === width)[1];
  const candles = useBtcCandles(seconds);
  const btc = useBtcPrice();
  const { day } = btc;
  const move = day?.open ? btc.price - day.open : null;

  return (
    <>
      <PriceLights />
      <BigRun />

      <Panel title="Bitcoin">
        <PriceChart
          symbol="BTC"
          interval={width}
          onIntervalChange={setWidth}
          settled={candles.ready}
          loading={!candles.ready}
          feed={{
            ...candles,
            seconds,
            widths: WIDTHS.map(([id]) => id),
            base: day?.open ?? null,
            volume: coins,
            badge: <Badge btc={btc} />,
          }}
        />
        <div className="chart-note">
          {candles.note ? `${candles.note} ` : ""}
          Every trade on Coinbase, sent straight to this page. Scroll left for older candles, zoom
          with the wheel, double click to reset.
          {seconds < 60
            ? " A candle opens where the last one closed."
            : seconds === 86400
              ? " Days turn over at midnight UTC."
              : ""}
        </div>
      </Panel>

      <Panel title="Last 24 hours">
        <div className="stats">
          <Stat
            label="change"
            value={move === null ? "-" : `${move >= 0 ? "+" : ""}${pct(move / day.open, 2)}`}
            hint={move === null ? null : `${move >= 0 ? "+" : ""}${money(move, 2)}`}
            tone={move === null ? "" : move >= 0 ? "pos" : "neg"}
          />
          <Stat label="high" value={money(day?.high, 2)} />
          <Stat label="low" value={money(day?.low, 2)} />
          <Stat label="volume" value={day ? `${compact(day.volume)} BTC` : "-"} />
          <Stat label="best bid" value={money(day?.bid, 2)} />
          <Stat label="best ask" value={money(day?.ask, 2)} />
        </div>
      </Panel>
    </>
  );
}

/** The price beside the page's name in the sidebar. */
export function BitcoinPrice() {
  const { price, connected } = useBtcPrice();
  if (price === null) return null;
  return <span className={`nav-price ${connected ? "" : "stale"}`}>{money(price, 2)}</span>;
}
