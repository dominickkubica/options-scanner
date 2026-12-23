import {
  atr,
  bollinger,
  donchian,
  ema,
  keltner,
  macd,
  relativeVolume,
  rsi,
  stochastic,
  vwap,
} from "./compute.js";

// The indicator registry.
//
// Adding an indicator to the price chart should mean adding an entry to this file and
// nothing else. PriceChart iterates the registry, creates whatever series each entry
// declares, and knows nothing about what any of them mean. Three moving averages ship
// today; the contract is shaped for the ones that will follow.
//
// ## The contract
//
// ```
// {
//   id:        stable string, used as the toggle key and the series map key
//   label:     what the chip says
//   group:     "overlay" draws on the price pane. "lower" gets a pane of its own,
//              stacked underneath, with its own header and close button.
//   paramLabel: what goes in the brackets after the name, as "RSI(14)". Optional.
//   minBars:   bars required before anything can be drawn at all
//   plots:     one or more series this indicator owns. Multiple plots is what lets a
//              Bollinger band or a MACD arrive without touching the chart component.
//     { key, label, seriesType: "line" | "histogram" | "area",
//       colourToken, lineWidth }
//   compute(bars) -> { [plotKey]: [{ time, value }] }
//   unavailable(barCount) -> string explaining why it cannot draw
// }
// ```
//
// ## The rule every indicator has to keep
//
// **Emit a point only where the full window exists.** A twenty bar average computed
// over seven bars is a different statistic wearing the same label, and drawn on the
// same axis it is indistinguishable from the real thing. This is the chart's version
// of the rule the vol solver and the IV rank already follow: a number that cannot be
// computed honestly is not computed. `sma` below leads the series with nothing rather
// than with a ramp, and the chart reports the shortfall on the chip instead.
//
// ## Adding one
//
// An EMA is a second factory next to `movingAverage` with the same single plot shape.
// A Bollinger band is one entry whose `plots` are three lines and whose `compute`
// returns three keyed series from one pass. An RSI declares `group: "oscillator"`, at
// which point the chart needs a second price scale, which is the one extension this
// file cannot absorb on its own.

/**
 * Simple moving average over closes.
 *
 * Leads with nothing until the window is full. Rolling sum rather than a fresh slice
 * per point, which matters at 200 periods over 1300 bars.
 */
export function sma(bars, period) {
  if (!bars || bars.length < period || period < 1) return [];

  const out = [];
  let sum = 0;
  for (let index = 0; index < bars.length; index += 1) {
    sum += bars[index].close;
    if (index >= period) sum -= bars[index - period].close;
    if (index >= period - 1) {
      out.push({ time: bars[index].time, value: sum / period });
    }
  }
  return out;
}

function movingAverage(period, colourToken) {
  const label = `MA ${period}`;
  return {
    id: `ma${period}`,
    label,
    name: `Moving average ${period}`,
    hint: `average close, ${period} bars`,
    group: "overlay",
    minBars: period,
    plots: [
      {
        key: "value",
        label,
        seriesType: "line",
        colourToken,
        lineWidth: 2,
      },
    ],
    compute: (bars) => ({ value: sma(bars, period) }),
    unavailable: (barCount) => `needs ${period} bars, have ${barCount}`,
  };
}

function expo(period, colourToken) {
  const label = `EMA ${period}`;
  return {
    id: `ema${period}`,
    label,
    name: `Exponential average ${period}`,
    hint: "weighted to recent bars",
    group: "overlay",
    minBars: period,
    plots: [{ key: "value", label, seriesType: "line", colourToken, lineWidth: 2 }],
    compute: (bars) => ({ value: ema(bars, period) }),
    unavailable: (barCount) => `needs ${period} bars, have ${barCount}`,
  };
}

// Order here is the order of the chips. Overlays first, then the lower pane, which is
// the order they stack on the screen.
//
// `fill` names the two plots a soft band is drawn between. `zone` shades an oscillator's
// middle ground. `tone(value, previous)` colours a histogram bar by what it means.
export const INDICATORS = [
  movingAverage(20, "--ind-amber"),
  movingAverage(50, "--ind-violet"),
  movingAverage(200, "--ind-blue"),
  expo(9, "--ind-pink"),
  expo(21, "--ind-cyan"),

  {
    id: "vwap",
    label: "VWAP",
    name: "VWAP",
    hint: "average price by volume, 20 bars",
    group: "overlay",
    minBars: 20,
    plots: [
      { key: "value", label: "VWAP 20", seriesType: "line", colourToken: "--ind-lime", lineWidth: 2 },
    ],
    compute: (bars) => ({ value: vwap(bars, 20) }),
    unavailable: (barCount) =>
      barCount < 20 ? `needs 20 bars, have ${barCount}` : "no volume on these bars",
  },

  {
    id: "bb",
    label: "Bollinger",
    name: "Bollinger bands",
    hint: "20 bars, 2 deviations",
    group: "overlay",
    minBars: 20,
    fill: ["upper", "lower"],
    plots: [
      { key: "upper", label: "BB up", seriesType: "line", colourToken: "--ind-slate", lineWidth: 1 },
      { key: "middle", label: "BB mid", seriesType: "line", colourToken: "--ind-slate", lineWidth: 1, dashed: true },
      { key: "lower", label: "BB low", seriesType: "line", colourToken: "--ind-slate", lineWidth: 1 },
    ],
    compute: (bars) => bollinger(bars, 20, 2),
    unavailable: (barCount) => `needs 20 bars, have ${barCount}`,
  },

  {
    id: "keltner",
    label: "Keltner",
    name: "Keltner channel",
    hint: "20 bars, 1.5 ranges",
    group: "overlay",
    minBars: 21,
    fill: ["upper", "lower"],
    plots: [
      { key: "upper", label: "KC up", seriesType: "line", colourToken: "--ind-orchid", lineWidth: 1 },
      { key: "middle", label: "KC mid", seriesType: "line", colourToken: "--ind-orchid", lineWidth: 1, dashed: true },
      { key: "lower", label: "KC low", seriesType: "line", colourToken: "--ind-orchid", lineWidth: 1 },
    ],
    compute: (bars) => keltner(bars, 20, 1.5),
    unavailable: (barCount) => `needs 21 bars, have ${barCount}`,
  },

  {
    id: "donchian",
    label: "Donchian",
    name: "Donchian channel",
    hint: "20 bar high and low",
    group: "overlay",
    minBars: 20,
    fill: ["upper", "lower"],
    plots: [
      { key: "upper", label: "DC high", seriesType: "line", colourToken: "--ind-sand", lineWidth: 1 },
      { key: "lower", label: "DC low", seriesType: "line", colourToken: "--ind-sand", lineWidth: 1 },
    ],
    compute: (bars) => donchian(bars, 20),
    unavailable: (barCount) => `needs 20 bars, have ${barCount}`,
  },

  {
    id: "rsi",
    label: "RSI",
    name: "RSI",
    hint: "momentum, 0 to 100",
    paramLabel: "14",
    group: "lower",
    minBars: 15,
    bounds: { min: 0, max: 100, guides: [30, 70] },
    zone: [30, 70],
    plots: [
      { key: "value", label: "", seriesType: "line", colourToken: "--ind-violet", lineWidth: 2 },
    ],
    compute: (bars) => ({ value: rsi(bars, 14) }),
    unavailable: (barCount) => `needs 15 bars, have ${barCount}`,
  },

  {
    id: "macd",
    label: "MACD",
    name: "MACD",
    hint: "trend and its signal line",
    paramLabel: "12, 26, 9",
    group: "lower",
    minBars: 35,
    bounds: { guides: [0] },
    plots: [
      {
        key: "histogram",
        label: "hist",
        seriesType: "histogram",
        colourToken: "--chart-axis",
        // Which side of zero, and whether it is growing or fading.
        tone: (value, previous) => ({
          up: value >= 0,
          strong: previous === null || Math.abs(value) >= Math.abs(previous),
        }),
      },
      { key: "macd", label: "MACD", seriesType: "line", colourToken: "--ind-blue", lineWidth: 2 },
      { key: "signal", label: "signal", seriesType: "line", colourToken: "--ind-amber", lineWidth: 1 },
    ],
    compute: (bars) => macd(bars, 12, 26, 9),
    unavailable: (barCount) => `needs 35 bars, have ${barCount}`,
  },

  {
    id: "stoch",
    label: "Stochastic",
    name: "Stochastic",
    hint: "close within its range",
    paramLabel: "14, 3",
    group: "lower",
    minBars: 16,
    bounds: { min: 0, max: 100, guides: [20, 80] },
    zone: [20, 80],
    plots: [
      { key: "k", label: "%K", seriesType: "line", colourToken: "--ind-blue", lineWidth: 2 },
      { key: "d", label: "%D", seriesType: "line", colourToken: "--ind-amber", lineWidth: 1 },
    ],
    compute: (bars) => stochastic(bars, 14, 3),
    unavailable: (barCount) => `needs 16 bars, have ${barCount}`,
  },

  {
    id: "atr",
    label: "ATR",
    name: "ATR",
    hint: "average range of a bar",
    paramLabel: "14",
    group: "lower",
    minBars: 15,
    plots: [
      { key: "value", label: "", seriesType: "area", colourToken: "--ind-cyan", lineWidth: 2 },
    ],
    compute: (bars) => ({ value: atr(bars, 14) }),
    unavailable: (barCount) => `needs 15 bars, have ${barCount}`,
  },

  {
    id: "relvol",
    label: "Rel volume",
    name: "Relative volume",
    hint: "against its 20 bar average",
    paramLabel: "20",
    group: "lower",
    minBars: 21,
    // One is average. The guide is what makes the series readable at a glance, which
    // is the whole reason to plot a ratio rather than raw volume.
    bounds: { min: 0, guides: [1] },
    plots: [
      {
        key: "value",
        label: "",
        seriesType: "histogram",
        colourToken: "--ind-blue",
        tone: (value) => ({ strong: value >= 1 }),
      },
    ],
    compute: (bars) => ({ value: relativeVolume(bars, 20) }),
    unavailable: (barCount) =>
      barCount < 21 ? `needs 21 bars, have ${barCount}` : "no volume on these bars",
  },
];

export const INDICATORS_BY_ID = new Map(
  INDICATORS.map((indicator) => [indicator.id, indicator]),
);

// Default off, so the chart opens on price alone. Every indicator is one click away.
export const DEFAULT_ENABLED = [];

/** The colour of one histogram bar, by what its value means. */
export function toneColour(plot, value, previous, { base, override, theme, withAlpha }) {
  const { up, strong } = plot.tone(value, previous);
  const colour = override || (up === undefined ? base : up ? theme.up : theme.down);
  return withAlpha(colour, strong ? 0.75 : 0.35);
}
