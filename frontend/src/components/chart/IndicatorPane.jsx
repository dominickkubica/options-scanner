import { memo, useCallback, useEffect, useRef, useState } from "react";
import { CrosshairMode, LineStyle, createChart } from "lightweight-charts";
import { FALLBACK_FONT, applyChartFont, withAlpha } from "./theme.js";
import { plotKey, resolvePlotColour } from "./colours.js";
import { ZoneFill } from "./fills.js";
import { toneColour } from "./indicators.js";
import { tailStart } from "./liveBars.js";
import { num } from "../../format.js";

// One indicator, in its own chart below the price.
//
// ## Why these are separate charts and not a squeezed price scale
//
// They used to be drawn on the price chart against a second scale pushed into the
// bottom fifth of the canvas. That is how most of the problems arose: an RSI given
// fourteen percent of the height is a flat wiggle whatever its values are, only one
// oscillator could exist at a time because they were sharing one pane, and there was
// nowhere to put a readout so the number under the cursor was simply unavailable.
//
// A separate chart per indicator fixes all of that at once. Each gets a real height, as
// many as you like can be open, each has a header with room for its parameters and its
// value at the crosshair, and each can be closed on its own.
//
// ## What has to be kept in step by hand
//
// The cost of separate charts is that nothing is shared automatically. Three things are
// synchronised explicitly:
//
//   - **The visible range.** Both directions, guarded by a module-level flag, because
//     applying a range fires the same event that applied it and two charts pointing at
//     each other will recurse until the stack gives out.
//   - **The crosshair.** Driven from the price chart, so moving the cursor over the
//     candles moves the line here too and the header reads the same instant.
//   - **The price axis width.** A `minimumWidth` on every scale, because a pane whose
//     axis is two characters narrower than the price chart's is a pane whose time axis
//     does not line up, and the eye catches that immediately.

//: Height of one pane. Tall enough that a bounded oscillator has a readable shape,
//: short enough that three of them still leave the price chart the main event.
const PANE_HEIGHT = 116;

//: How solid an oscillator's middle ground is.
const ZONE_ALPHA = 0.06;

//: Forced width for every price axis so the panes and the price chart share a left
//: edge. Chosen to fit "100.00" plus the label padding.
export const AXIS_MIN_WIDTH = 64;

/** True while a range is being applied, so the echo does not bounce back. */
let syncing = false;

function seriesFor(chart, plot) {
  const shared = { priceLineVisible: false, lastValueVisible: false };
  if (plot.seriesType === "histogram") return chart.addHistogramSeries(shared);
  const line = {
    ...shared,
    lineWidth: plot.lineWidth || 2,
    crosshairMarkerRadius: 3,
    crosshairMarkerBorderWidth: 0,
  };
  return plot.seriesType === "area" ? chart.addAreaSeries(line) : chart.addLineSeries(line);
}

/** What `applyOptions` needs to paint a series of this kind in one colour. */
function paint(plot, colour) {
  return plot.seriesType === "area"
    ? { lineColor: colour, topColor: withAlpha(colour, 0.2), bottomColor: withAlpha(colour, 0) }
    : { color: colour };
}

//: How long after a gesture on a pane its moves are still that gesture's. A flick coasts.
const GESTURE_MS = 1000;

function IndicatorPane({
  indicator,
  bars,
  theme,
  colours,
  mainChart,
  onClose,
  onDragStart,
  onDrop,
  dragging,
}) {
  const container = useRef(null);
  const chartRef = useRef(null);
  const seriesRef = useRef(new Map());
  const drawn = useRef({ bars: null, colours: null });
  // Computed values indexed by bar time, so reading the crosshair is a map lookup.
  // The first version recomputed the whole indicator inside the crosshair handler,
  // which ran an RSI over every bar on every mouse move.
  const byTime = useRef(new Map());
  const [values, setValues] = useState(null);
  // A trade must not replace the value under the cursor, and leaving must restore the last.
  const hovering = useRef(false);
  const lastValues = useRef(null);

  // Create once. Rebuilding on every data change flashes the pane.
  useEffect(() => {
    if (!container.current) return undefined;

    const chart = createChart(container.current, {
      height: PANE_HEIGHT,
      autoSize: true,
      layout: {
        background: { color: "transparent" },
        textColor: theme.axis,
        fontFamily: FALLBACK_FONT,
        fontSize: 11,
        attributionLogo: false,
      },
      grid: {
        vertLines: { visible: false },
        // An oscillator is read against its own levels, so it gets those and no grid.
        horzLines: { visible: !indicator.zone, color: theme.grid },
      },
      rightPriceScale: {
        borderVisible: false,
        minimumWidth: AXIS_MIN_WIDTH,
        scaleMargins: { top: 0.12, bottom: 0.12 },
      },
      // The time axis lives on the price chart alone. Repeating it under every pane is
      // three copies of the same row taking height from the data.
      timeScale: {
        visible: false,
        borderVisible: false,
        rightOffset: 6,
        // The price chart moves this one. Both shifting for a new bar would move it twice.
        shiftVisibleRangeOnNewBar: false,
      },
      crosshair: {
        mode: CrosshairMode.Magnet,
        vertLine: { color: withAlpha(theme.crosshair, 0.45), width: 1, style: LineStyle.Solid, labelVisible: false },
        // The value under the cursor is in the header.
        horzLine: { visible: false, labelVisible: false },
      },
      handleScroll: true,
      handleScale: true,
    });

    chartRef.current = chart;
    const cancelFont = applyChartFont(chart);
    const map = new Map();
    for (const plot of indicator.plots) {
      map.set(plot.key, seriesFor(chart, plot));
    }
    seriesRef.current = map;

    // Reference levels, straight from the registry. An oscillator without its levels is
    // a shape with no scale to read it against.
    const first = map.get(indicator.plots[0].key);
    const bounds = indicator.bounds;
    if (bounds && first) {
      for (const level of bounds.guides || []) {
        first.createPriceLine({
          price: level,
          color: withAlpha(theme.axis, 0.35),
          lineWidth: 1,
          lineStyle: LineStyle.Dotted,
          // Only a zone's levels are written on the axis, in place of its own ticks and in
          // the same plain text. Elsewhere the ticks already say where the level is.
          axisLabelVisible: Boolean(indicator.zone),
          axisLabelColor: theme.panel,
          axisLabelTextColor: theme.axis,
          title: "",
        });
      }
      if (bounds.min !== undefined && bounds.max !== undefined) {
        first.applyOptions({
          autoscaleInfoProvider: () => ({
            priceRange: { minValue: bounds.min, maxValue: bounds.max },
          }),
        });
      }
      if (indicator.zone) {
        const [low, high] = indicator.zone;
        const colour = resolvePlotColour(theme, colours, indicator.id, indicator.plots[0]);
        first.attachPrimitive(new ZoneFill(low, high, withAlpha(colour, ZONE_ALPHA)));
        const isLevel = (value) => bounds.guides.some((level) => Math.abs(level - value) < 1e-6);
        first.applyOptions({
          priceFormat: {
            type: "custom",
            minMove: 0.01,
            formatter: (value) => (isLevel(value) ? String(Math.round(value)) : ""),
          },
        });
      }
    }

    return () => {
      drawn.current = { bars: null, colours: null };
      cancelFont();
      chart.remove();
      chartRef.current = null;
      seriesRef.current = new Map();
    };
  }, [indicator, theme]);

  // Data and colours, and the time index the header reads from.
  useEffect(() => {
    const map = seriesRef.current;
    if (map.size === 0) return;
    const computed = indicator.compute(bars);
    const recoloured = drawn.current.colours !== colours;
    const start = recoloured ? -1 : tailStart(drawn.current.bars, bars);
    drawn.current = { bars, colours };

    const index = new Map();
    const last = {};
    for (const plot of indicator.plots) {
      const rows = computed[plot.key] || [];
      const series = map.get(plot.key);
      const base = resolvePlotColour(theme, colours, indicator.id, plot);
      const override = colours[plotKey(indicator.id, plot.key)];
      if (recoloured) series.applyOptions(paint(plot, base));

      // One slot per price bar, blank where the indicator has no value yet. The two
      // charts are kept in step by bar number, so a pane that began at its own first
      // value drew an RSI 14 sessions to the left of the prices it was measuring.
      const valued = new Map();
      rows.forEach((row, at) => {
        const previous = at > 0 ? rows[at - 1].value : null;
        valued.set(
          row.time,
          plot.tone
            ? { ...row, color: toneColour(plot, row.value, previous, { base, override, theme, withAlpha }) }
            : row,
        );
        const slot = index.get(row.time) || {};
        slot[plot.key] = row.value;
        index.set(row.time, slot);
      });
      const slotFor = (bar) => valued.get(bar.time) ?? { time: bar.time };
      if (start >= 0) for (const bar of bars.slice(start)) series.update(slotFor(bar));
      else series.setData(bars.map(slotFor));
      last[plot.key] = rows.length ? rows[rows.length - 1].value : null;
    }
    byTime.current = index;

    // The header shows the last value until the cursor says otherwise, so a pane that
    // has never been hovered is still reading something.
    if (!hovering.current) setValues(last);
    lastValues.current = last;
  }, [indicator, bars, theme, colours]);

  // Two-way range sync with the price chart, plus crosshair in one direction.
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart || !mainChart) return undefined;

    const mine = chart.timeScale();
    const theirs = mainChart.timeScale();

    // The library reports a move a frame after it was made, when `syncing` is long false.
    // So a range this pane was just given comes back as if the reader had chosen it, and
    // sent on it would put the price chart back where it was a frame ago.
    // Only a move the reader is making with this pane goes the other way.
    const node = container.current;
    let handled = -Infinity;
    const onHandled = () => {
      handled = performance.now();
    };
    const gestures = ["wheel", "pointerdown", "pointermove", "touchmove"];
    const onGesture = (event) => {
      if (event.type !== "pointermove" || event.buttons) onHandled();
    };
    for (const name of gestures) node.addEventListener(name, onGesture, { passive: true, capture: true });

    const push = (range) => {
      if (syncing || !range || performance.now() - handled > GESTURE_MS) return;
      syncing = true;
      try {
        theirs.setVisibleLogicalRange(range);
      } finally {
        syncing = false;
      }
    };
    const pull = (range) => {
      if (syncing || !range) return;
      syncing = true;
      try {
        mine.setVisibleLogicalRange(range);
      } finally {
        syncing = false;
      }
    };

    // One handler for both jobs: move this pane's crosshair to match, and read the
    // value there into the header. Splitting them meant two subscriptions doing the
    // same lookup on every frame.
    const onMainCrosshair = (param) => {
      hovering.current = Boolean(param.time);
      if (!param.time) {
        chart.clearCrosshairPosition();
        setValues(lastValues.current);
        return;
      }
      const first = seriesRef.current.get(indicator.plots[0].key);
      // The price chart takes its new candles first when the size or symbol changes, and
      // the library throws on a time this pane does not have yet.
      if (first && chart.timeScale().timeToCoordinate(param.time) !== null) {
        chart.setCrosshairPosition(0, param.time, first);
      }

      const hit = byTime.current.get(param.time);
      if (hit) setValues((current) => ({ ...current, ...hit }));
    };

    // Hovering the pane itself reads the same index, so both routes to the header
    // agree by construction rather than by two implementations happening to match.
    const onOwnCrosshair = (param) => {
      hovering.current = Boolean(param.time);
      if (!param.time) {
        setValues(lastValues.current);
        return;
      }
      const hit = byTime.current.get(param.time);
      if (hit) setValues((current) => ({ ...current, ...hit }));
    };

    mine.subscribeVisibleLogicalRangeChange(push);
    theirs.subscribeVisibleLogicalRangeChange(pull);
    mainChart.subscribeCrosshairMove(onMainCrosshair);
    chart.subscribeCrosshairMove(onOwnCrosshair);

    pull(theirs.getVisibleLogicalRange());

    return () => {
      for (const name of gestures) node.removeEventListener(name, onGesture, { capture: true });
      mine.unsubscribeVisibleLogicalRangeChange(push);
      theirs.unsubscribeVisibleLogicalRangeChange(pull);
      mainChart.unsubscribeCrosshairMove(onMainCrosshair);
      chart.unsubscribeCrosshairMove(onOwnCrosshair);
    };
  }, [mainChart, indicator]);

  const stop = useCallback((event) => event.stopPropagation(), []);

  return (
    <div
      className={`indicator-pane ${dragging ? "dragging" : ""}`}
      draggable
      onDragStart={() => onDragStart(indicator.id)}
      onDragOver={(event) => event.preventDefault()}
      onDrop={() => onDrop(indicator.id)}
    >
      <div className="indicator-pane-head">
        <span className="pane-grip" aria-hidden="true">
          ⠿
        </span>
        <span className="pane-name">
          {indicator.label}
          {indicator.paramLabel && <em>{indicator.paramLabel}</em>}
        </span>
        {/* Every plot's value at the crosshair, coloured to match its line, so a MACD
            header reads the same order as the lines under it. */}
        {indicator.plots.map((plot) => (
          <span
            key={plot.key}
            className="pane-value"
            style={{ color: resolvePlotColour(theme, colours, indicator.id, plot) }}
          >
            {plot.label && <em>{plot.label}</em>}
            {values?.[plot.key] == null ? "-" : num(values[plot.key])}
          </span>
        ))}
        <button
          type="button"
          className="pane-close"
          aria-label={`Close ${indicator.label}`}
          title="Close"
          onClick={(event) => {
            stop(event);
            onClose(indicator.id);
          }}
        >
          ×
        </button>
      </div>
      <div className="indicator-pane-canvas" ref={container} />
    </div>
  );
}

// Redrawn when its bars or colours change, and not each time the cursor moves over the price.
export default memo(IndicatorPane);
