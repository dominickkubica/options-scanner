// Bridging CSS custom properties into a canvas.
//
// lightweight-charts draws to a canvas, so it cannot read `var(--chart-up)` the way
// the SVG charts do. Without this module the palette would have to be duplicated as
// hex literals in JS, and the two copies would drift the first time either is touched.
// Reading the computed values at mount keeps styles.css the single source of truth for
// every chart in the app, canvas or not.
//
// Resolution happens once per mount rather than per draw. The app has no theme switch,
// so a value that changed after mount would be a stylesheet edit during development,
// and a reload covers that.

// Must mirror the :root block in styles.css. It is only reached when a token resolves
// empty, which means a race against the stylesheet rather than a missing value, so a
// stale entry here would repaint the chart in last month's palette on exactly the
// frames nobody is watching for it.
const FALLBACK = {
  "--chart-up": "#1fd9a0",
  "--chart-down": "#ff3b69",
  "--chart-grid": "rgba(255,255,255,0.04)",
  "--chart-axis": "#7a8699",
  "--chart-crosshair": "#6a7386",
  "--chart-ma-fast": "#f0a63c",
  "--chart-ma-slow": "#a855f7",
  "--ind-amber": "#f5b14c",
  "--ind-violet": "#a78bfa",
  "--ind-blue": "#5b9dff",
  "--ind-pink": "#f472b6",
  "--ind-cyan": "#2dd4d4",
  "--ind-lime": "#c5e063",
  "--ind-slate": "#93a4c3",
  "--ind-orchid": "#d58be8",
  "--ind-sand": "#d8c7a0",
  "--accent": "#3b7ded",
  "--accent-light": "#7ab8ff",
  "--panel": "#141b2c",
  "--panel-2": "#212b42",
  "--text": "#e6ebf2",
  "--dim": "#6a7386",
};

// A token read before the stylesheet has applied comes back empty rather than throwing,
// which would paint the chart in the library's default blue and look like a bug in the
// chart rather than a race. The fallback table is the same palette, so a miss is
// invisible instead of wrong.
function token(styles, name) {
  const value = styles.getPropertyValue(name).trim();
  return value || FALLBACK[name] || "#000000";
}

/** Resolve every colour the chart needs, once. */
export function readChartTheme() {
  const styles = getComputedStyle(document.documentElement);
  const resolved = {};
  for (const name of Object.keys(FALLBACK)) {
    resolved[name] = token(styles, name);
  }

  return {
    tokens: resolved,
    up: resolved["--chart-up"],
    down: resolved["--chart-down"],
    grid: resolved["--chart-grid"],
    axis: resolved["--chart-axis"],
    crosshair: resolved["--chart-crosshair"],
    maFast: resolved["--chart-ma-fast"],
    maSlow: resolved["--chart-ma-slow"],
    accent: resolved["--accent"],
    accentLight: resolved["--accent-light"],
    panel: resolved["--panel"],
    panelRaised: resolved["--panel-2"],
    text: resolved["--text"],
    dim: resolved["--dim"],
  };
}

//: The face every canvas label is set in: the same one the page uses, so an axis price
//: and the header price above it look like one number.
const CANVAS_FONT = '"Inter Variable", Inter, "Segoe UI", sans-serif';

//: What a chart is created with. The canvas cannot swap a web font in when it arrives,
//: so it starts on a system face and `applyChartFont` moves it over once loaded.
export const FALLBACK_FONT = '"Segoe UI", sans-serif';

/** Switch a chart to the page's font once the browser has it. Returns a canceller. */
export function applyChartFont(chart) {
  let live = true;
  document.fonts
    ?.load('500 12px "Inter Variable"')
    .then(() => live && chart.applyOptions({ layout: { fontFamily: CANVAS_FONT } }))
    .catch(() => {
      // The system face is already on the chart, so a font that never loads costs nothing.
    });
  return () => {
    live = false;
  };
}

/** A token name to its resolved colour, for indicators that name their colour in CSS. */
export function themeColour(theme, tokenName) {
  return theme.tokens[tokenName] || theme.axis;
}

// Hex to rgba, so one palette entry can serve both a solid line and a translucent fill
// without a second token holding the same colour at a different opacity. Anything that
// is already a functional colour is passed through: the grid token is authored as rgba
// because a grid line has no meaningful solid form.
export function withAlpha(colour, alpha) {
  if (!colour.startsWith("#")) return colour;
  const hex = colour.slice(1);
  const full =
    hex.length === 3
      ? hex
          .split("")
          .map((char) => char + char)
          .join("")
      : hex;
  const int = Number.parseInt(full, 16);
  if (Number.isNaN(int)) return colour;
  const r = (int >> 16) & 255;
  const g = (int >> 8) & 255;
  const b = int & 255;
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}
