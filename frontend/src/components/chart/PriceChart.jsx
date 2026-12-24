import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CrosshairMode, LineStyle, createChartEx } from "lightweight-charts";
import { aggregate } from "./aggregate.js";
import { BandFill } from "./fills.js";
import { DEFAULT_ENABLED, INDICATORS_BY_ID } from "./indicators.js";
import IndicatorMenu from "./IndicatorMenu.jsx";
import IndicatorPane, { AXIS_MIN_WIDTH } from "./IndicatorPane.jsx";
import SessionBands from "./SessionBands.jsx";
import ColourPicker from "./ColourPicker.jsx";
import LiveBadge from "./LiveBadge.jsx";
import {
  HOUR_INTERVAL,
  TAPE_INTERVALS,
  easternDay,
  groupHours,
  keepIdentity,
  servedInterval,
  tailStart,
} from "./liveBars.js";
import { EasternScale } from "./easternScale.js";
import { LiveMotion } from "./liveMotion.js";
import { easternDayName, easternDayNumber, easternMinutes } from "./easternTime.js";
import { useLiveBars, useTapeBars } from "./useLiveBars.js";
import { barsBefore, useOlderBars } from "./useOlderBars.js";
import { api } from "../../api.js";
import { useEstimate } from "../../ticks.js";
import {
  loadColours,
  resolveCoreColour,
  resolvePlotColour,
  saveColours,
} from "./colours.js";
import {
  FALLBACK_FONT,
  applyChartFont,
  readChartTheme,
  withAlpha,
} from "./theme.js";
import { compact, dayLabel, money, num, pct } from "../../format.js";

// The price chart.
//
// Three ideas hold the design together, and each of them removes something rather than
// adding it.
//
//   1. **There is no floating tooltip.** Hovered values are written into a fixed header
//      above the canvas. A tooltip that follows the cursor covers the candles the
//      reader is pointing at, and it moves the numbers to a different place on every
//      frame. A fixed readout is easier to read and leaves the chart alone.
//   2. **There are no vertical gridlines and no axis borders.** A price chart already
//      has a strong horizontal structure. Every vertical rule competes with the candles
//      for the same lines.
//   3. **The price axis is locked to autoscale.** Dragging the axis to squash or
//      stretch the price range buys nothing on a daily chart and lets a stray gesture
//      flatten a thirty percent move into a straight line. Horizontal zoom stays.
//
// Intervals above a day are aggregated from the daily bars in `aggregate.js` rather
// than fetched, and indicators come from the registry in `indicators.js`. This file
// knows how to draw a series; it does not know what a moving average is.

//: Candles a chart opens showing, whatever their width. Wide enough that each has a readable
//: body. The rest is a scroll or a zoom away.
const OPENING_BARS = 130;

//: A day with fewer candles than this opens with the days before it beside it.
const FULL_DAY_BARS = 60;

//: Candles kept loaded off the left of the view, so scrolling back does not reach an edge.
const HEADROOM_BARS = 200;

//: Candles one chart will hold. Months of minutes, or everything there is of wider ones.
const MOST_BARS = 60_000;

//: Empty bars right of the newest candle on a chart that is still trading, so the one being
//: watched is not cut in half by the axis.
const LIVE_MARGIN_BARS = 5;

//: Where volume stops being ordinary, as a multiple of its own twenty bar average.
//: Two is a real surge and half is a session nobody turned up to; between them the
//: figure is just today's volume and colouring it would be decoration.
const HEAVY_VOLUME = 2;
const LIGHT_VOLUME = 0.5;

//: The four phases of a US equity trading day, as minutes from midnight Eastern.
//:
//: Distinguishing them matters more than it looks. On a quiet name the extended-hours
//: bars are most of the chart, and a print at 05:00 is often a single order against a
//: spread nobody could have traded size into. Read as though it were a 10am print, it
//: invents support and resistance that never existed.
//:
//: Shown as background bands rather than by fading the candles: the candles are the
//: data and dimming them makes the quiet part of the day harder to read at exactly the
//: moment somebody has zoomed in to look at it. The band says the same thing behind
//: them.
const PHASES = [
  { key: "ON", label: "ON", title: "Overnight", from: 20 * 60, to: 24 * 60 },
  { key: "ON2", label: "ON", title: "Overnight", from: 0, to: 4 * 60 },
  { key: "PM", label: "PM", title: "Pre-market", from: 4 * 60, to: 9 * 60 + 30 },
  { key: "MH", label: "MH", title: "Market hours", from: 9 * 60 + 30, to: 16 * 60 },
  { key: "AH", label: "AH", title: "After hours", from: 16 * 60, to: 20 * 60 },
];

const pad = (value) => String(value).padStart(2, "0");

/**
 * Intraday axis labels in Eastern market time, 24 hour.
 *
 * lightweight-charts renders epoch timestamps in UTC, so a session that ran 09:30 to
 * 16:00 was labelled 13:30 to 20:00 and every band looked misplaced against the clock.
 * The bars themselves are left alone: shifting the timestamps to fake a timezone is the
 * usual workaround and it corrupts every range and coordinate calculation downstream,
 * including the session bands, which read the same times.
 */
function easternClock(time, seconds = false) {
  const minutes = easternMinutes(time);
  const clock = `${pad(Math.floor(minutes / 60))}:${pad(minutes % 60)}`;
  return seconds ? `${clock}:${pad(Math.floor(time % 60))}` : clock;
}

//: The library's names for a mark that stands for a day or something longer.
const LONGEST_DAY_MARK = 2;

/** An axis label. Null leaves a daily chart to the library, which has its dates right. */
function axisLabel(time, mark) {
  if (typeof time !== "number") return null;
  return mark <= LONGEST_DAY_MARK ? easternDayName(time) : easternClock(time, time % 60 !== 0);
}

/** The label under the crosshair, which always says which day. */
function crosshairLabel(time) {
  if (typeof time !== "number") return dayLabel(timeKey(time));
  return `${easternDayName(time, true)}  ${easternClock(time, time % 60 !== 0)}`;
}

const dayNumber = (iso) => Date.parse(iso) / 86_400_000;

/**
 * What the regular session a bar is in opened at, or null when that open is not loaded.
 * A bar's own day, so a candle three days back is not measured from this morning.
 */
function openOf(rows, time) {
  const day = easternDayNumber(time);
  let index = rows.length - 1;
  while (index >= 0 && rows[index].time > time) index -= 1;
  let open = null;
  for (; index >= 0; index -= 1) {
    const row = rows[index];
    if (easternDayNumber(row.time) !== day) return open;
    const phase = sessionPhase(row.time).key;
    if (phase === "MH") open = row.open;
    else if (phase !== "AH") return open;
  }
  return null;
}

/** Which phase a bar falls in, or null for a daily bar whose time is a date string. */
export function sessionPhase(time) {
  if (typeof time !== "number") return null;
  const minutes = easternMinutes(time);
  const phase = PHASES.find((p) => minutes >= p.from && minutes < p.to);
  // "ON2" is the small hours half of overnight. It is a separate row because the phase
  // wraps midnight, and the reader should not see two different labels for one night.
  return phase ? { ...phase, key: phase.key === "ON2" ? "ON" : phase.key } : null;
}

/** Contiguous runs of one phase, as {phase, from, to} in bar time. */
export function sessionRuns(bars, into = 0) {
  const runs = [];
  for (const bar of bars) {
    const phase = sessionPhase(bar.time + into);
    if (!phase) continue;
    const last = runs[runs.length - 1];
    if (last && last.key === phase.key) {
      last.to = bar.time;
    } else {
      runs.push({ key: phase.key, label: phase.label, title: phase.title, from: bar.time, to: bar.time });
    }
  }
  return runs;
}

//: The hour the market opens in starts before it does. Read by its middle, it is market hours.
const hourRuns = (bars) => sessionRuns(bars, 1800);

const CHART_HEIGHT = 460;

//: How solid the volume bars are. They are context for the candles, not a second chart.
const VOLUME_ALPHA = 0.2;

//: How solid the fill between two bands is. Three can overlap and still show candles.
const BAND_ALPHA = 0.07;

const INTERVAL_IDS = ["1D", "1W", "1M"];

// The crosshair reports the time it is over. Daily times go in as ISO strings and come
// back as strings, but the library is documented to normalize some inputs to a business
// day object, so both shapes are handled rather than trusting one and rendering "n/a"
// across the whole header if the other ever arrives.
function timeKey(time) {
  // Intraday series carry epoch seconds rather than an ISO date, so a number is a
  // valid key and is returned as-is. Stringifying it here would stop it matching
  // `bar.time` and silently kill the crosshair readout on every intraday chart.
  if (typeof time === "number") return time;
  if (typeof time === "string") return time;
  if (time && typeof time === "object" && "year" in time) {
    const month = String(time.month).padStart(2, "0");
    const day = String(time.day).padStart(2, "0");
    return `${time.year}-${month}-${day}`;
  }
  return null;
}

function addPlotSeries(chart, plot, colour) {
  return chart.addLineSeries({
    color: colour,
    lineWidth: plot.lineWidth || 2,
    lineStyle: plot.dashed ? LineStyle.Dashed : LineStyle.Solid,
    priceLineVisible: false,
    lastValueVisible: false,
    crosshairMarkerVisible: false,
  });
}

/** Give a series its rows, touching only those from `since` on when that is known. */
function drawRows(series, rows, since) {
  if (since === undefined) {
    series.setData(rows);
    return;
  }
  let index = rows.length;
  while (index > 0 && rows[index - 1].time >= since) index -= 1;
  for (; index < rows.length; index += 1) series.update(rows[index]);
}

//: Widths under a day that a vendor serves.
const SESSION_INTERVALS = ["1Min", "2Min", "5Min", "15Min", "30Min", HOUR_INTERVAL];

//: More sessions than are stored for anything, so a daily chart can reach the first.
const EVERY_SESSION = 6000;

//: Finer than a minute, for the day being traded only: these are built from trades as they
//: arrive, and nothing keeps the ones from before the last hour.
const TAPE_IDS = Object.keys(TAPE_INTERVALS);

const shortName = (id) => id.replace("Min", "m").replace("Sec", "s").replace("Hour", "h");

//: Room the price pane leaves for its own volume histogram.
//:
//: There used to be a second pair of margins for when a lower indicator was on, which
//: squeezed the candles into the top half and gave the oscillator a fifth of the
//: canvas. Both were bad: the candles lost room they needed and the oscillator never
//: had enough to be read. Lower indicators now get their own charts underneath, so the
//: price pane keeps one shape whatever is switched on. See IndicatorPane.
const PRICE_MARGINS = { top: 0.08, bottom: 0.28 };

const candleRow = ({ time, open, high, low, close }) => ({ time, open, high, low, close });

const volumeRow = (bar, theme) => ({
  time: bar.time,
  value: bar.volume,
  color: withAlpha(bar.close >= bar.open ? theme.up : theme.down, VOLUME_ALPHA),
});

function ChartTypeToggle({ chartType, setChartType }) {
  return (
    <div className="seg" role="group" aria-label="chart type">
      {[
        ["candles", "Candles"],
        ["area", "Area"],
      ].map(([id, label]) => (
        <button
          key={id}
          type="button"
          className={`seg-btn ${chartType === id ? "active" : ""}`}
          onClick={() => setChartType(id)}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

/** The lines on the price, by name, with their value at the crosshair. */
function OverlayLegend({ overlays, at, colourOf, onRemove }) {
  if (overlays.length === 0) return null;
  return (
    <div className="chart-legend">
      {overlays.map(({ indicator, computed, reason }) => (
        <span key={indicator.id} className="legend-item">
          <span className="swatch" style={{ background: colourOf(indicator) }} />
          <span className="legend-name">{indicator.label}</span>
          {reason ? (
            <span className="legend-reason">{reason}</span>
          ) : (
            indicator.plots.map((plot) => {
              const rows = computed[plot.key] || [];
              const row = at
                ? rows.find((item) => item.time === at)
                : rows[rows.length - 1];
              return (
                <span key={plot.key} className="legend-value" title={plot.label}>
                  {row ? num(row.value) : "-"}
                </span>
              );
            })
          )}
          <button
            type="button"
            className="legend-remove"
            aria-label={`Remove ${indicator.name}`}
            onClick={() => onRemove(indicator.id)}
          >
            ×
          </button>
        </span>
      ))}
    </div>
  );
}

export default function PriceChart({
  symbol,
  bars: servedBars,
  loading,
  // False while the bars are the previous interval's, held up until the new ones land.
  settled = true,
  // The day an intraday chart opens on, or null for daily candles and wider. The days
  // before it are loaded here as the chart is scrolled back.
  interval: dataInterval = "1Day",
  onIntervalChange,
  session = null,
  onOpenSession,
  onBackToDaily,
  // Candles from somewhere other than the stock feeds, for a market with no sessions:
  // `{ bars, seconds, widths, older, base, badge }`, `base` being the price a day ago.
  feed = null,
}) {
  const price = feed ? (value) => money(value, 2) : num;
  // `chooseInterval` rather than `setInterval`, which would shadow the global timer
  // function for the whole component.
  const [interval, chooseInterval] = useState("1D");
  const [chartType, setChartType] = useState("candles");
  const [enabled, setEnabled] = useState(DEFAULT_ENABLED);
  const [hoveredKey, setHoveredKey] = useState(null);
  // Resolved once, during the first render, so the chip colours are right on the very
  // first paint rather than one state change later. The app has no theme switch, so
  // this never needs to change afterwards.
  const [theme] = useState(readChartTheme);
  // The chart instance in state as well as a ref, because the panes are children
  // that have to re-render once it exists in order to subscribe to it.
  const [chartReady, setChartReady] = useState(null);
  const [dragId, setDragId] = useState(null);
  // Per-line colour overrides. Empty by default, so the stylesheet stays the source
  // of the palette until somebody actually changes something.
  const [colours, setColours] = useState(loadColours);
  const [pickerOpen, setPickerOpen] = useState(false);

  const container = useRef(null);
  const chartRef = useRef(null);
  const seriesRef = useRef({ candle: null, area: null, volume: null });
  const indicatorSeries = useRef(new Map());
  // The crosshair handler is subscribed once and must see the current bars without
  // being torn down and resubscribed on every data change.
  const barsRef = useRef([]);
  const clickRef = useRef(null);
  const [pendingDay, setPendingDay] = useState(null);

  const isIntraday = Boolean(session);
  const width = servedInterval(dataInterval);
  const bars = useLiveBars(feed ? null : symbol, servedBars, { session, interval: width });
  const tapeSeconds = isIntraday ? TAPE_INTERVALS[dataInterval] ?? null : null;
  const tape = useTapeBars(symbol, tapeSeconds);
  const firstTime = settled ? bars?.[0]?.time : undefined;
  const older = useOlderBars(
    // Part of what the past is called is the candle it ends at. For a moment after a change
    // of width the bars are still the last width's, and a page fetched from where those
    // began does not meet the new ones: the list ran backwards and nothing could be drawn.
    `${symbol}|${session}|${width}|${firstTime}`,
    firstTime,
    async (time) => {
      if (isIntraday) return barsBefore(symbol, width, time);
      const all = await api.history(symbol, { days: EVERY_SESSION });
      return { rows: all.bars.filter((bar) => bar.time < time), more: false };
    },
  );
  const past = older.rows;
  // Everything held at the width the server sent it, oldest first.
  const rows = useMemo(
    () => (past.length && firstTime !== undefined ? [...past, ...bars] : bars || []),
    [past, bars, firstTime],
  );
  // Grouping builds its candles anew each time. Unchanged ones are swapped for those already
  // drawn, or a trade would redraw every week there is.
  const lastGrouped = useRef(null);
  const grouped = useMemo(() => {
    const hours = isIntraday && dataInterval === HOUR_INTERVAL;
    if (!hours && (isIntraday || interval === "1D")) return rows;
    const next = hours ? groupHours(rows) : aggregate(rows, interval);
    lastGrouped.current = keepIdentity(lastGrouped.current, next);
    return lastGrouped.current;
  }, [rows, isIntraday, dataInterval, interval]);
  const displayBars = feed ? feed.bars : tapeSeconds ? tape.candles : grouped;
  const history = feed ? feed.older : tapeSeconds ? tape.older : older;
  const motion = useRef(null);
  // What each series was last given, so a trade updates one candle and not all of them.
  const drawnBars = useRef(null);
  const drawnOverlays = useRef(null);
  const drawnView = useRef(null);
  const drawnNewest = useRef(null);
  const drawnKind = useRef(null);
  // Called by handlers that are attached once.
  const reachBack = useRef(null);
  const openView = useRef(null);

  barsRef.current = displayBars;

  reachBack.current = () => {
    const view = chartRef.current?.timeScale().getVisibleLogicalRange();
    if (!view || drawnView.current === null || displayBars.length >= MOST_BARS) return;
    if (view.from < HEADROOM_BARS) history.loadMore();
  };

  // Create the chart exactly once. Every later change is applyOptions or setData on the
  // series that already exist, because tearing the chart down and rebuilding it flashes
  // the panel on something as small as toggling a moving average.
  useEffect(() => {
    if (!container.current) return undefined;

    const chart = createChartEx(container.current, new EasternScale(), {
      height: CHART_HEIGHT,
      autoSize: true,
      layout: {
        background: { color: "transparent" },
        textColor: theme.axis,
        fontFamily: FALLBACK_FONT,
        fontSize: 11,
        attributionLogo: false,
      },
      grid: {
        // The single largest declutter on the whole panel.
        vertLines: { visible: false },
        horzLines: { color: theme.grid },
      },
      rightPriceScale: {
        borderVisible: false,
        autoScale: true,
        scaleMargins: PRICE_MARGINS,
        // Forced so the panes underneath share this chart's left edge. Without it a
        // pane whose values are two characters narrower sits a few pixels out and the
        // time axes visibly disagree.
        minimumWidth: AXIS_MIN_WIDTH,
      },
      timeScale: {
        borderVisible: false,
        rightOffset: 6,
        // Low enough that zooming out keeps going long after a candle is a pixel wide.
        minBarSpacing: 0.15,
        // Zooming holds the right edge, so zooming out reveals the past and not blank space.
        rightBarStaysOnScroll: true,
        tickMarkFormatter: axisLabel,
        // LiveMotion slides the chart when a candle is added. The library would jump it.
        shiftVisibleRangeOnNewBar: false,
        // Not pinned to the data's edges. Pinning is right for a chart that always shows
        // everything it loaded, and wrong here: both the intraday view and the daily
        // warmup deliberately open on a slice, and clamping the scroll to the loaded
        // range makes dragging past the opening view feel broken.
        fixLeftEdge: false,
        fixRightEdge: false,
      },
      localization: { dateFormat: "dd MMM 'yy", timeFormatter: crosshairLabel },
      crosshair: {
        mode: CrosshairMode.Magnet,
        vertLine: {
          color: withAlpha(theme.crosshair, 0.45),
          width: 1,
          style: LineStyle.Solid,
          labelBackgroundColor: theme.panelRaised,
        },
        horzLine: {
          color: withAlpha(theme.crosshair, 0.45),
          width: 1,
          style: LineStyle.Dashed,
          labelBackgroundColor: theme.panelRaised,
        },
      },
      // Horizontal navigation only. See the header comment on the locked price axis.
      //
      // The wheel used to be given back to the page, on the reasoning that a chart
      // capturing it is right when it owns the screen and wrong in a stacked panel.
      // That reasoning did not survive the indicator panes: they capture the wheel, so
      // the same gesture zoomed over an oscillator and scrolled the page two
      // centimetres higher over the candles. An inconsistency inside one component is
      // worse than either rule applied everywhere, and zoom is what somebody reaches
      // for on a chart. The cost is real and accepted: the page cannot be scrolled with
      // the pointer over a chart, so move it to the margin first.
      handleScale: {
        axisPressedMouseMove: { price: false, time: true },
        axisDoubleClickReset: { price: false, time: true },
        mouseWheel: true,
        pinch: true,
      },
      handleScroll: {
        mouseWheel: true,
        pressedMouseMove: true,
        horzTouchDrag: true,
        vertTouchDrag: false,
      },
    });

    // Read at creation and re-applied by the effect below whenever they change.
    const candle = chart.addCandlestickSeries({
      upColor: theme.up,
      downColor: theme.down,
      wickUpColor: theme.up,
      wickDownColor: theme.down,
      // Solid bodies. A border in a second colour at this bar width is noise.
      borderVisible: false,
      priceLineStyle: LineStyle.Dashed,
      priceLineWidth: 1,
    });

    const area = chart.addAreaSeries({
      lineColor: theme.accentLight,
      topColor: withAlpha(theme.accent, 0.28),
      bottomColor: withAlpha(theme.accent, 0),
      lineWidth: 2,
      priceLineStyle: LineStyle.Dashed,
      priceLineWidth: 1,
      visible: false,
      priceLineVisible: false,
    });

    const volume = chart.addHistogramSeries({
      priceFormat: { type: "volume" },
      priceScaleId: "volume",
      // Without both of these the volume prints its last value as a tag on the price
      // axis, so a share count lands among the dollar prices. It is the one piece of
      // the old chart that was actively wrong rather than merely plain.
      lastValueVisible: false,
      priceLineVisible: false,
    });
    chart.priceScale("volume").applyOptions({
      scaleMargins: { top: 0.82, bottom: 0 },
      borderVisible: false,
    });

    chartRef.current = chart;
    setChartReady(chart);
    const cancelFont = applyChartFont(chart);
    seriesRef.current = { candle, area, volume };
    motion.current = new LiveMotion(chart, candle, area);

    // The pointer reports far more often than the screen draws, and once per candle is all
    // the readout can use.
    chart.subscribeCrosshairMove((param) => {
      setHoveredKey(param?.time ? timeKey(param.time) : null);
    });

    // Clicking a candle offers to open that day. Handled through a ref rather than
    // closing over the prop: this subscription is set up once, and capturing the
    // first render's callback would leave it pointing at a stale session forever.
    chart.subscribeClick((param) => {
      if (!param?.time) return;
      clickRef.current?.(timeKey(param.time));
    });

    // Scrolling or zooming towards the oldest candle fetches the ones before it.
    chart.timeScale().subscribeVisibleLogicalRangeChange(() => reachBack.current?.());

    // Double click anywhere on the plot goes back to where the chart opened.
    const node = container.current;
    const reset = () => openView.current?.();
    node.addEventListener("dblclick", reset);

    return () => {
      node.removeEventListener("dblclick", reset);
      cancelFont();
      motion.current.destroy();
      motion.current = null;
      chart.remove();
      chartRef.current = null;
      seriesRef.current = { candle: null, area: null, volume: null };
      indicatorSeries.current = new Map();
      drawnBars.current = null;
      drawnOverlays.current = null;
      drawnView.current = null;
      drawnKind.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Price and volume data, plus which of the two price renderings is showing.
  useEffect(() => {
    const chart = chartRef.current;
    const { candle, area, volume } = seriesRef.current;
    if (!chart || !candle) return;

    // One trade changes one candle. Handing the whole series over for each is what makes
    // a live chart stutter, so it is done only when the bars really are different ones.
    const start = tailStart(drawnBars.current, displayBars);
    drawnBars.current = displayBars;
    const view = [symbol, session, dataInterval, interval].join("|");
    const opening = drawnView.current !== view;
    const newestTime = displayBars[displayBars.length - 1]?.time;
    // By time and not by count: a page of the past adds thousands, all on the left.
    const added = !opening && newestTime > drawnNewest.current;
    const following = added && motion.current.atEdge();
    drawnNewest.current = newestTime;
    if (start >= 0) {
      for (const bar of displayBars.slice(start)) {
        motion.current.move(bar);
        if (bar.volume != null) volume.update(volumeRow(bar, theme));
      }
    } else {
      // Set here rather than in an effect of its own. A separate effect has its own
      // lifecycle and can fire after the creation effect's cleanup has called
      // chart.remove(), which the library reports as "Value is null" and which blanks
      // the whole page. This effect already proved the chart is alive.
      //
      // The axis must show clock times on an intraday series: without it every label on
      // a one day chart is the same date and the axis says nothing.
      chart.applyOptions({
        timeScale: {
          timeVisible: isIntraday || Boolean(feed),
          secondsVisible: Boolean(tapeSeconds) || feed?.seconds < 60,
        },
      });
      // Days are dates and minutes are clock times, and the axis is one list of all of them.
      // Every series is emptied before the kind changes, or the first one filled would share
      // it with the old bars of the rest.
      const kind = typeof newestTime;
      if (displayBars.length && drawnKind.current !== kind) {
        const lines = [...indicatorSeries.current.values()].flatMap((item) => [...item.lines.values()]);
        for (const series of [...lines, candle, area, volume]) series.setData([]);
        drawnKind.current = kind;
      }
      candle.setData(displayBars.map(candleRow));
      area.setData(displayBars.map((bar) => ({ time: bar.time, value: bar.close })));
      // A bar with no volume is left out rather than plotted at zero. An unknown that
      // renders as a flat bar reads as a session that did not trade.
      volume.setData(
        displayBars.filter((bar) => bar.volume != null).map((bar) => volumeRow(bar, theme)),
      );
      const newest = displayBars[displayBars.length - 1];
      if (opening) motion.current.snap(newest);
      else motion.current.reset(newest);
    }
    if (following) motion.current.follow();

    // Both series always hold the data so switching between them is instant, but only
    // the visible one may draw a last price line. `visible: false` hides a series'
    // marks without suppressing its price line, so leaving both on put two labels on
    // the axis, one of them belonging to a series nobody can see.
    const showingCandles = chartType === "candles";
    candle.applyOptions({ visible: showingCandles, priceLineVisible: showingCandles });
    area.applyOptions({ visible: !showingCandles, priceLineVisible: !showingCandles });

    // The view is chosen when what is being looked at changes, and never again: a chart
    // that scrolled back to its opening position on every refresh could not be read.
    if (!(tapeSeconds || settled) || displayBars.length === 0 || !opening) return;
    drawnView.current = view;

    // Opens on the newest candles, with the rest off to the left. A finished day opens on
    // its **regular session** instead: its last bars are four hours of thin after-market
    // prints, and the part somebody came to look at would be off screen.
    let range = {
      // Below zero while the days before are still on their way. They fill in on the left.
      from: displayBars.length - OPENING_BARS,
      to: displayBars.length + LIVE_MARGIN_BARS,
    };
    if (isIntraday) {
      const day = dayNumber(session);
      let first = -1;
      let last = -1;
      for (let index = 0; index < displayBars.length; index += 1) {
        const { time } = displayBars[index];
        if (easternDayNumber(time) !== day || sessionPhase(time)?.key !== "MH") continue;
        if (first < 0) first = index;
        last = index;
      }
      // While the session is still trading, the candle being watched is the last one.
      const today = session === easternDay(Date.now() / 1000);
      const trading = tapeSeconds || (last >= 0 && last === displayBars.length - 1 && today);
      // After the bell the candles still forming are the after hours ones, so today's view
      // runs on to them. A past day ends where its session did.
      if (today && last >= 0) last = displayBars.length - 1;
      const whole = !trading && last - first > FULL_DAY_BARS;
      if (whole) range = { from: first - 4, to: last + 4 };
      else if (last > first) range = { from: last - OPENING_BARS, to: last + LIVE_MARGIN_BARS };
    }
    // Kept as distances from the newest candle, which stay true as the past is added.
    const count = displayBars.length;
    openView.current = () => {
      const moved = barsRef.current.length - count;
      chart
        .timeScale()
        .setVisibleLogicalRange({ from: range.from + moved, to: range.to + moved });
    };
    openView.current();
  }, [displayBars, chartType, theme, isIntraday, symbol, session, dataInterval, interval, settled, tapeSeconds, feed?.seconds]);

  // A page arriving may still leave the view short of candles, when zoomed far out.
  useEffect(() => {
    if (!history.loading) reachBack.current();
  }, [history.loading, displayBars.length]);

  // Computed once for both the lines and the legend that reads them.
  const overlays = useMemo(
    () =>
      enabled
        .map((id) => INDICATORS_BY_ID.get(id))
        .filter((indicator) => indicator?.group === "overlay")
        .map((indicator) => {
          const computed = indicator.compute(displayBars);
          const drawn = indicator.plots.some((plot) => computed[plot.key]?.length);
          return {
            indicator,
            computed,
            // Said rather than left as a line that never appears.
            reason: drawn ? null : indicator.unavailable(displayBars.length),
          };
        }),
    [enabled, displayBars],
  );

  // Indicator series, reconciled against the registry. Nothing here names an indicator.
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;

    const live = indicatorSeries.current;
    for (const [id, entry] of [...live.entries()]) {
      if (!enabled.includes(id)) {
        for (const series of entry.lines.values()) chart.removeSeries(series);
        live.delete(id);
      }
    }

    const start = tailStart(drawnOverlays.current, displayBars);
    drawnOverlays.current = displayBars;

    for (const { indicator, computed } of overlays) {
      let since = start >= 0 ? displayBars[start]?.time ?? Infinity : undefined;
      let entry = live.get(indicator.id);
      if (!entry) {
        entry = { lines: new Map(), fill: null };
        for (const plot of indicator.plots) {
          const colour = resolvePlotColour(theme, colours, indicator.id, plot);
          entry.lines.set(plot.key, addPlotSeries(chart, plot, colour));
        }
        if (indicator.fill) {
          entry.fill = new BandFill();
          entry.lines.get(indicator.fill[0]).attachPrimitive(entry.fill);
        }
        live.set(indicator.id, entry);
        since = undefined;
      }

      for (const plot of indicator.plots) {
        const series = entry.lines.get(plot.key);
        drawRows(series, computed[plot.key] || [], since);
        // Re-applied every pass rather than only at creation, so changing a colour
        // recolours the line in place instead of tearing the series down and back up.
        series.applyOptions({ color: resolvePlotColour(theme, colours, indicator.id, plot) });
      }
      if (entry.fill) {
        const [upper, lower] = indicator.fill.map((key) => computed[key] || []);
        const edge = indicator.plots.find((plot) => plot.key === indicator.fill[0]);
        entry.fill.set(
          upper.map((row, index) => ({
            time: row.time,
            upper: row.value,
            lower: lower[index].value,
          })),
          withAlpha(resolvePlotColour(theme, colours, indicator.id, edge), BAND_ALPHA),
        );
      }
    }
  }, [enabled, overlays, displayBars, theme, colours]);

  // Candle and volume colours, applied separately from creation so a colour change does
  // not rebuild the price series and lose the reader's scroll position.
  useEffect(() => {
    const { candle } = seriesRef.current;
    if (!candle) return;
    const up = resolveCoreColour(theme, colours, "candle.up");
    const down = resolveCoreColour(theme, colours, "candle.down");
    candle.applyOptions({
      upColor: up,
      downColor: down,
      borderUpColor: up,
      borderDownColor: down,
      wickUpColor: up,
      wickDownColor: down,
    });
  }, [theme, colours]);

  const colourOf = (indicator) => {
    // A histogram's own token is its fallback grey, so an indicator with lines is named
    // by the first of those.
    const plot =
      indicator.plots.find((item) => item.seriesType !== "histogram") || indicator.plots[0];
    return resolvePlotColour(theme, colours, indicator.id, plot);
  };

  const sessionOpen = useMemo(
    () =>
      isIntraday
        ? (bars || []).find((bar) => sessionPhase(bar.time)?.key === "MH")?.open ?? null
        : null,
    [bars, isIntraday],
  );
  const openFor = (time) => {
    if (easternDayNumber(time) !== dayNumber(session)) {
      return openOf(tapeSeconds ? displayBars : rows, time);
    }
    // Nothing has opened yet for a bar from before the bell.
    return easternMinutes(time) < 9 * 60 ? null : sessionOpen;
  };

  const readout = useMemo(() => {
    if (displayBars.length === 0) return null;
    const index = hoveredKey
      ? displayBars.findIndex((bar) => bar.time === hoveredKey)
      : displayBars.length - 1;
    const at = index >= 0 ? index : displayBars.length - 1;
    const bar = displayBars[at];
    const previous = at > 0 ? displayBars[at - 1] : null;
    // A minute against the minute before it is noise in a headline, so an intraday bar is
    // measured from the session's open, and says so.
    // A market that never closes has no open, so its newest price is measured from a day ago.
    const sinceDay = feed && at === displayBars.length - 1 && feed.base != null;
    const base = sinceDay ? feed.base : isIntraday ? openFor(bar.time) : previous?.close;
    const change = base ? bar.close - base : null;
    const changePct = base ? change / base : null;

    // Volume against the twenty bars before this one. None of the window may have an
    // unknown volume: treating a gap as zero drops the average and makes the ratio
    // spike exactly on the bars where the data is worst.
    let relVolume = null;
    const window = displayBars.slice(Math.max(0, at - 20), at);
    if (
      window.length === 20 &&
      bar.volume !== null &&
      bar.volume !== undefined &&
      window.every((row) => row.volume !== null && row.volume !== undefined)
    ) {
      const average = window.reduce((sum, row) => sum + row.volume, 0) / window.length;
      if (average > 0) relVolume = bar.volume / average;
    }

    const volumeTone =
      relVolume === null
        ? ""
        : relVolume >= HEAVY_VOLUME
          ? "vol-heavy"
          : relVolume <= LIGHT_VOLUME
            ? "vol-light"
            : "";

    return {
      bar,
      change,
      changePct,
      since: sinceDay ? " 24h" : isIntraday ? " since open" : "",
      relVolume,
      volumeTone,
      hovering: Boolean(hoveredKey),
    };
  }, [displayBars, hoveredKey, isIntraday, sessionOpen, feed?.base]);

  const newest = displayBars[displayBars.length - 1]?.time;
  const today = easternDay(Date.now() / 1000);
  // The day the newest daily candle covers, which on a trading day is today.
  const latest = useRef({ symbol: null, day: null });
  if (latest.current.symbol !== symbol) latest.current = { symbol, day: session };
  if (!feed && !isIntraday && typeof newest === "string" && settled) {
    latest.current.day = bars[bars.length - 1].time;
  }
  const latestDay = latest.current.day;
  const trading = !feed && (!isIntraday || session === today);
  const canTape = latestDay === today;
  const inThePast = isIntraday && latestDay && session < latestDay;

  // Kept current on every render so the click subscription, which is installed once,
  // always calls the latest one.
  clickRef.current = (day) => {
    if (session || !onOpenSession) return; // already inside a day, or drill-in is off
    setPendingDay(day);
  };

  function changeInterval(next) {
    chooseInterval(next);
  }

  function setColour(key, value) {
    setColours((current) => {
      const next = { ...current };
      // null means revert, which deletes the override rather than storing today's
      // default: freezing it would make the line ignore a future palette change.
      if (value === null) delete next[key];
      else next[key] = value;
      saveColours(next);
      return next;
    });
  }

  function resetColours() {
    saveColours({});
    setColours({});
  }

  // Handlers that never change, so a pane redraws for its data and not for every price.
  const latestDrop = useRef(null);
  latestDrop.current = dropOn;
  const closePane = useCallback(
    (id) => setEnabled((current) => current.filter((item) => item !== id)),
    [],
  );
  const dropPane = useCallback((id) => latestDrop.current(id), []);

  function toggleIndicator(id) {
    // Lower indicators used to replace each other, because they were sharing one
    // squeezed price scale and an RSI bounded 0 to 100 drawn against a MACD's axis is a
    // flat line in a corner. Each has its own chart now, so any number can be open.
    setEnabled((current) =>
      current.includes(id)
        ? current.filter((item) => item !== id)
        : [...current, id],
    );
  }

  const lowerIds = enabled.filter(
    (id) => INDICATORS_BY_ID.get(id)?.group === "lower",
  );

  // Reorder by dragging a pane onto another. Only the lower ids move; the overlay ids
  // keep their place in `enabled` because their order there does not mean anything.
  function dropOn(targetId) {
    setEnabled((current) => {
      if (!dragId || dragId === targetId) return current;
      const lower = current.filter((id) => INDICATORS_BY_ID.get(id)?.group === "lower");
      const rest = current.filter((id) => INDICATORS_BY_ID.get(id)?.group !== "lower");
      const from = lower.indexOf(dragId);
      const to = lower.indexOf(targetId);
      if (from < 0 || to < 0) return current;
      lower.splice(to, 0, ...lower.splice(from, 1));
      return [...rest, ...lower];
    });
    setDragId(null);
  }

  // Where the tracking contract puts the price while the stock itself is quiet. A dashed
  // line of its own, never a candle: nothing traded there.
  const estimate = useEstimate(trading ? symbol : null);
  useEffect(() => {
    const series = chartType === "candles" ? seriesRef.current.candle : seriesRef.current.area;
    if (!series || estimate === null) return undefined;
    const line = series.createPriceLine({
      price: estimate,
      color: theme.axis,
      lineWidth: 1,
      lineStyle: 2,
      axisLabelVisible: true,
      title: "est",
    });
    return () => {
      // The chart can already be gone when the page is closing.
      if (chartRef.current) series.removePriceLine(line);
    };
  }, [estimate, chartType, theme]);

  const direction = readout && readout.change !== null && readout.change < 0 ? "neg" : "pos";

  return (
    <div className="price-chart">
      <div className="chart-head">
        <div className="chart-head-main">
          <span className="chart-symbol">{symbol}</span>
          {readout ? (
            <>
              <span className="chart-last">{price(readout.bar.close)}</span>
              {readout.change !== null && (
                <span className={`chart-change ${direction}`}>
                  {readout.change >= 0 ? "+" : ""}
                  {price(readout.change)} ({readout.change >= 0 ? "+" : ""}
                  {pct(readout.changePct, feed ? 2 : 1)}){readout.since}
                </span>
              )}
            </>
          ) : (
            <span className="chart-last dim">no candles</span>
          )}
          {feed?.badge}
          {trading && <LiveBadge symbol={symbol} />}
          {estimate !== null && (
            <span
              className="estimate"
              title="No recent trade in the stock. This is its last trade, moved by as much as an index or contract that tracks it has moved since. An estimate, not a price anybody paid."
            >
              ≈ {num(estimate)} est.
            </span>
          )}
        </div>

        {readout && (
          <div className="chart-ohlc">
            <span>
              <em>O</em> {price(readout.bar.open)}
            </span>
            {/* The high and low carry the session's range, and tinting them towards up
                and down says which end of it you are reading without another label. */}
            <span className="ohlc-high">
              <em>H</em> {price(readout.bar.high)}
            </span>
            <span className="ohlc-low">
              <em>L</em> {price(readout.bar.low)}
            </span>
            {/* The close is coloured against the *previous* close, not the open, so it
                agrees with the change beside the price and with the candle's own
                colour. Colouring it against the open would make a gap-down day that
                rallied read as green while the header says the day was red. */}
            <span className={readout.change === null ? "" : direction === "neg" ? "neg" : "pos"}>
              <em>C</em> {price(readout.bar.close)}
            </span>
            <span className={readout.volumeTone}>
              <em>Vol</em> {feed ? feed.volume(readout.bar.volume) : compact(readout.bar.volume)}
              {/* Volume against its own twenty bar average. A raw figure means nothing
                  without knowing what is normal for the symbol, and this is the number
                  that turns it into information. */}
              {readout.relVolume !== null && (
                <span className="ohlc-rel"> {readout.relVolume.toFixed(1)}x</span>
              )}
            </span>
          </div>
        )}
      </div>

      {pendingDay && (
        <div className="day-prompt">
          <span>
            Open <strong>{dayLabel(pendingDay)}</strong> intraday?
          </span>
          <div className="seg" role="group" aria-label="intraday interval">
            {SESSION_INTERVALS.map((id) => (
              <button
                key={id}
                type="button"
                className="seg-btn"
                onClick={() => {
                  onOpenSession(pendingDay, id);
                  setPendingDay(null);
                }}
              >
                {shortName(id)}
              </button>
            ))}
          </div>
          <button type="button" className="btn" onClick={() => setPendingDay(null)}>
            Cancel
          </button>
        </div>
      )}

      {/* One row for every chart. Minutes sit beside days, weeks and months because they
          are the same choice to the person making it. */}
      <div className="chart-controls">
        {feed && (
          <div className="seg" role="group" aria-label="interval">
            {feed.widths.map((id) => (
              <button
                key={id}
                type="button"
                className={`seg-btn ${dataInterval === id ? "active" : ""}`}
                onClick={() => onIntervalChange(id)}
              >
                {id}
              </button>
            ))}
          </div>
        )}
        {!feed && (
        <div className="seg" role="group" aria-label="interval">
          {TAPE_IDS.map((id) => (
            <button
              key={id}
              type="button"
              className={`seg-btn ${isIntraday && dataInterval === id ? "active" : ""}`}
              title={
                canTape
                  ? "Built from trades as they print"
                  : "Only on a day that is trading"
              }
              disabled={!canTape}
              onClick={() =>
                session === today ? onIntervalChange?.(id) : onOpenSession?.(today, id)
              }
            >
              {shortName(id)}
            </button>
          ))}
          <span className="seg-rule" aria-hidden="true" />
          {SESSION_INTERVALS.map((id) => (
            <button
              key={id}
              type="button"
              className={`seg-btn ${isIntraday && dataInterval === id ? "active" : ""}`}
              disabled={!isIntraday && !latestDay}
              onClick={() =>
                isIntraday ? onIntervalChange?.(id) : onOpenSession?.(latestDay, id)
              }
            >
              {shortName(id)}
            </button>
          ))}
          <span className="seg-rule" aria-hidden="true" />
          {INTERVAL_IDS.map((id) => (
            <button
              key={id}
              type="button"
              className={`seg-btn ${!isIntraday && interval === id ? "active" : ""}`}
              onClick={() => {
                if (isIntraday) onBackToDaily?.();
                changeInterval(id);
              }}
            >
              {id}
            </button>
          ))}
        </div>
        )}

        {inThePast && (
          <button
            type="button"
            className="chart-tool"
            onClick={() => onOpenSession?.(latestDay, dataInterval)}
          >
            {dayLabel(session)} · back to latest
          </button>
        )}

        <div className="chart-tools">
          <ChartTypeToggle chartType={chartType} setChartType={setChartType} />
          <IndicatorMenu
            enabled={enabled}
            barCount={displayBars.length}
            colourOf={colourOf}
            onToggle={toggleIndicator}
          />
          <button
            type="button"
            className={`chart-tool ${pickerOpen ? "active" : ""}`}
            onClick={() => setPickerOpen((open) => !open)}
            title="Adjust the colour of any line on the chart"
          >
            Colours
          </button>
        </div>
      </div>

      {pickerOpen && (
        <ColourPicker
          theme={theme}
          colours={colours}
          onChange={setColour}
          onReset={resetColours}
          onClose={() => setPickerOpen(false)}
        />
      )}

      <OverlayLegend
        overlays={overlays}
        at={hoveredKey}
        colourOf={colourOf}
        onRemove={toggleIndicator}
      />

      <div className="chart-canvas" ref={container}>
        {(tapeSeconds ? !tape.ready : loading) && <div className="chart-skeleton" />}
        {history.loading && <span className="chart-loading-past">Loading earlier candles</span>}
        {isIntraday && (
          <SessionBands
            chart={chartReady}
            bars={displayBars}
            runsOf={dataInterval === HOUR_INTERVAL ? hourRuns : sessionRuns}
          />
        )}
      </div>

      {lowerIds.map((id) => {
        const indicator = INDICATORS_BY_ID.get(id);
        if (!indicator) return null;
        return (
          <IndicatorPane
            key={id}
            indicator={indicator}
            bars={displayBars}
            theme={theme}
            colours={colours}
            mainChart={chartReady}
            dragging={dragId === id}
            onClose={closePane}
            onDragStart={setDragId}
            onDrop={dropPane}
          />
        );
      })}

      {tapeSeconds && (
        <div className="chart-note">
          {tape.note ? `${tape.note} ` : ""}
          Built here from trades on two free feeds: IEX as it happens, and Yahoo about a second
          behind. The prices are real. Not every trade is here. A candle opens where the last one
          closed, and a stretch with no trades has no candle.
        </div>
      )}

      {isIntraday && !tapeSeconds && (
        <div className="chart-note">
          The shaded bands are market hours (MH). Outside them, pre-market (PM), after
          hours (AH) and overnight (ON) prints are thin and the spread is wide, so a bar
          there is often a single order rather than a price anyone could have traded size
          at.
        </div>
      )}

      {history.note && <div className="chart-note">{history.note}</div>}
    </div>
  );
}
