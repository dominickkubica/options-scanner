import { useId } from "react";
import { areaPath, linePath, smoothPath } from "./paths.js";

// Drawn marks shared by the SVG charts: a line that draws itself in over a soft fill.
//
// The motion lives in styles.css (`.draw-line`, `.fade-in`), which also switches it off
// for a reader who has asked for less of it. Gradients are in plot coordinates rather
// than relative to the shape, because a perfectly flat line has a zero height box and a
// relative gradient on one paints nothing at all.

const useSafeId = () => useId().replace(/[^a-zA-Z0-9]/g, "");

/** One series in one colour: light at the start of the line, full strength at the end. */
export function GradientLine({
  points,
  scale,
  colour = "var(--accent)",
  light = colour,
  width = 2.5,
  smooth = true,
  fill = true,
}) {
  const id = useSafeId();
  if (points.length === 0) return null;
  const line = smooth ? smoothPath(points) : linePath(points);
  return (
    <>
      <defs>
        <linearGradient
          id={`line-${id}`}
          gradientUnits="userSpaceOnUse"
          x1={scale.left}
          x2={scale.right}
          y1="0"
          y2="0"
        >
          <stop offset="0" stopColor={colour} />
          <stop offset="1" stopColor={light} />
        </linearGradient>
        <linearGradient
          id={`fill-${id}`}
          gradientUnits="userSpaceOnUse"
          x1="0"
          x2="0"
          y1={scale.top}
          y2={scale.bottom}
        >
          <stop offset="0" stopColor={colour} stopOpacity="0.3" />
          <stop offset="1" stopColor={colour} stopOpacity="0" />
        </linearGradient>
      </defs>
      {fill && (
        <path
          d={areaPath(line, points, scale.bottom)}
          fill={`url(#fill-${id})`}
          className="fade-in"
        />
      )}
      <path
        d={line}
        fill="none"
        stroke={`url(#line-${id})`}
        strokeWidth={width}
        strokeLinecap="round"
        strokeLinejoin="round"
        pathLength="1"
        className="draw-line"
      />
    </>
  );
}

/**
 * A signed series, coloured by which side of the baseline it is on.
 *
 * The colour changes exactly at the baseline, never as a blend across it, so a point
 * just below zero cannot read as nearly a profit.
 */
export function SignedLine({ points, scale, baseline, width = 2.5, smooth = false }) {
  const id = useSafeId();
  if (points.length === 0) return null;
  const line = smooth ? smoothPath(points) : linePath(points);
  const at = Math.min(
    1,
    Math.max(0, (baseline - scale.top) / Math.max(scale.bottom - scale.top, 1)),
  );
  const vertical = {
    gradientUnits: "userSpaceOnUse",
    x1: 0,
    x2: 0,
    y1: scale.top,
    y2: scale.bottom,
  };
  return (
    <>
      <defs>
        <linearGradient id={`line-${id}`} {...vertical}>
          <stop offset={at} stopColor="var(--chart-up)" />
          <stop offset={at} stopColor="var(--chart-down)" />
        </linearGradient>
        <linearGradient id={`fill-${id}`} {...vertical}>
          <stop offset="0" stopColor="var(--chart-up)" stopOpacity="0.32" />
          <stop offset={at} stopColor="var(--chart-up)" stopOpacity="0.03" />
          <stop offset={at} stopColor="var(--chart-down)" stopOpacity="0.03" />
          <stop offset="1" stopColor="var(--chart-down)" stopOpacity="0.32" />
        </linearGradient>
      </defs>
      <path
        d={areaPath(line, points, baseline)}
        fill={`url(#fill-${id})`}
        className="fade-in"
      />
      <path
        d={line}
        fill="none"
        stroke={`url(#line-${id})`}
        strokeWidth={width}
        strokeLinecap="round"
        strokeLinejoin="round"
        pathLength="1"
        className="draw-line"
      />
    </>
  );
}

/** The point under the cursor: hollow, so the line stays visible through it. */
export function Marker({ x, y, colour = "var(--accent)" }) {
  return <circle cx={x} cy={y} r="5" fill="var(--panel)" stroke={colour} strokeWidth="2.5" />;
}

/** A name for a vertical or horizontal reference line, on a pill so nothing cuts it. */
export function LineTag({ x, y, text, colour, anchor = "start" }) {
  // Estimated rather than measured: tabular Inter at 11px averages a little over 6px.
  const width = text.length * 6.2 + 12;
  const left = anchor === "end" ? x - width : anchor === "middle" ? x - width / 2 : x;
  return (
    <g>
      <rect x={left} y={y - 9} width={width} height="18" rx="9" fill="var(--panel-2)" />
      <text x={left + width / 2} y={y + 4} textAnchor="middle" fill={colour} className="line-tag">
        {text}
      </text>
    </g>
  );
}

/** A small price line for a card. No axis, so it carries a title saying what it covers. */
export function Sparkline({ values, tone = "flat", title, width = 140, height = 36 }) {
  const id = useSafeId();
  if (!values || values.length < 2) return <div className="sparkline" style={{ height }} />;
  const low = Math.min(...values);
  const span = Math.max(...values) - low || 1;
  const points = values.map((value, index) => ({
    x: (index / (values.length - 1)) * width,
    y: 3 + (1 - (value - low) / span) * (height - 6),
  }));
  const line = linePath(points);
  const colour =
    tone === "up" ? "var(--chart-up)" : tone === "down" ? "var(--chart-down)" : "var(--muted)";
  return (
    <svg
      className="sparkline"
      viewBox={`0 0 ${width} ${height}`}
      preserveAspectRatio="none"
      style={{ height }}
      role="img"
    >
      <title>{title}</title>
      <defs>
        <linearGradient
          id={`spark-${id}`}
          gradientUnits="userSpaceOnUse"
          x1="0"
          x2="0"
          y1="0"
          y2={height}
        >
          <stop offset="0" stopColor={colour} stopOpacity="0.28" />
          <stop offset="1" stopColor={colour} stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={areaPath(line, points, height)} fill={`url(#spark-${id})`} className="fade-in" />
      <path
        d={line}
        fill="none"
        stroke={colour}
        strokeWidth="1.75"
        strokeLinejoin="round"
        vectorEffect="non-scaling-stroke"
        className="fade-in"
      />
    </svg>
  );
}

/**
 * A ring that sweeps to a share between 0 and 1.
 *
 * One hue whatever the value. A red to green ramp would say some threshold is good, and
 * none of the numbers drawn in these has earned that.
 */
export function Ring({ value, size = 72, stroke = 7, muted = false, children }) {
  const id = useSafeId();
  const radius = (size - stroke) / 2;
  const share = Math.max(0, Math.min(1, Number(value) || 0));
  const common = {
    cx: size / 2,
    cy: size / 2,
    r: radius,
    fill: "none",
    strokeWidth: stroke,
    strokeLinecap: "round",
  };
  return (
    <div className={`ring ${muted ? "muted" : ""}`} style={{ width: size, height: size }}>
      <svg viewBox={`0 0 ${size} ${size}`} width={size} height={size} aria-hidden="true">
        <defs>
          <linearGradient id={`ring-${id}`} x1="0" y1="0" x2="1" y2="1">
            <stop offset="0" stopColor={muted ? "var(--muted)" : "var(--accent-light)"} />
            <stop offset="1" stopColor={muted ? "var(--dim)" : "var(--accent)"} />
          </linearGradient>
        </defs>
        <circle {...common} className="ring-track" />
        {share > 0 && (
          <circle
            {...common}
            stroke={`url(#ring-${id})`}
            pathLength="1"
            strokeDasharray={`${share} 1`}
            className="ring-value"
          />
        )}
      </svg>
      <div className="ring-label">{children}</div>
    </div>
  );
}
