import { useMemo, useState } from "react";
import { GradientLine } from "./chart/draw.jsx";
import { useMeasuredWidth } from "./chart/plot.jsx";
import { num, pct, vol } from "../format.js";

// The one chart Phase 6 exists to produce: price, the levels it respected, the expected
// move cone projected forward, and the candidate strikes, on one set of axes.
//
// Hand rolled SVG for the same reason the other charts here are. This one draws in two
// time regions on a shared price axis, with history on the left and projection on the
// right of a "today" divider, and no charting library models that without a fight.
//
// Two rules the drawing has to keep, both of which are easy to break by accident:
//
//   - **A level with weak evidence must not look like a strong one.** Line weight and
//     opacity track the p-value, and the legend says what the kinds mean, because the
//     strengths are not comparable across kinds.
//   - **The cone is not a forecast.** It is drawn as a translucent band with no
//     centre line, because a centre line reads as an expected path and the model has
//     nothing to say about direction.

const PADDING = { top: 16, right: 168, bottom: 28, left: 8 };
const HEIGHT = 420;

//: Right gutter text. Was 9, which is below what most people can read comfortably at a
//: glance and was the smaller half of the problem.
const LABEL_SIZE = 12;

//: Minimum vertical gap between two gutter labels. Slightly more than the font size, so
//: adjacent rows have air rather than merely not overlapping.
const LABEL_GAP = 15;

//: How far a label may be pushed from its line before it earns a leader line. Below
//: this the eye pairs them without help; above it, an unconnected number beside the
//: wrong line is worse than no number.
const LEADER_THRESHOLD = 3;

// Fraction of the plot given to the projection. The cone is the point of the panel,
// so it gets real room rather than a sliver at the right edge.
const PROJECTION_SHARE = 0.32;

const KIND_STYLE = {
  swing_high: { colour: "var(--chart-down)", label: "swing high" },
  swing_low: { colour: "var(--chart-up)", label: "swing low" },
  point_of_control: { colour: "var(--warn)", label: "point of control" },
  value_area: { colour: "var(--chart-level)", label: "value area" },
  volume_node: { colour: "var(--muted)", label: "volume node" },
  round_number: { colour: "var(--dim)", label: "round number" },
};

// Spread a column of labels so none of them overlap.
//
// Every label in the right gutter used to be drawn at its own price, at 9px, by three
// separate pieces of code that did not know about each other: the levels, the candidate
// strikes, and spot. On a symbol with levels a few dollars apart -- which is most of
// them, since that is what makes a level worth drawing -- the result was a stack of
// numbers printed on top of one another and no way to tell which line any of them
// belonged to.
//
// This is the standard two pass spread: walk down pushing overlaps apart, walk back up
// undoing anything that ran off the bottom. Labels keep their price order, which is what
// makes the column readable at all, and each one remembers `anchor` so a leader line can
// be drawn back to the line it actually names.
function layoutLabels(labels, top, bottom) {
  const placed = labels
    .map((label) => ({ ...label, anchor: label.y }))
    .sort((a, b) => a.y - b.y);

  for (let i = 1; i < placed.length; i += 1) {
    const minimum = placed[i - 1].y + LABEL_GAP;
    if (placed[i].y < minimum) placed[i].y = minimum;
  }

  // The downward pass can run the last few off the bottom edge. Push back up from there.
  if (placed.length) {
    const last = placed[placed.length - 1];
    if (last.y > bottom) last.y = bottom;
    for (let i = placed.length - 2; i >= 0; i -= 1) {
      const maximum = placed[i + 1].y - LABEL_GAP;
      if (placed[i].y > maximum) placed[i].y = maximum;
    }
    if (placed[0].y < top) placed[0].y = top;
  }

  return placed;
}

// Probability of profit to a colour. Deliberately not a red-to-green ramp: a high POP
// is not "good", it is a high probability of a small credit, and colouring it as a
// verdict would be the chart making a recommendation it has no business making.
function popColour(pop) {
  if (pop === null || pop === undefined) return "var(--dim)";
  const clamped = Math.min(Math.max(pop, 0), 1);
  // Cold to warm through blue: darker is a lower probability of profit.
  const light = 30 + clamped * 40;
  return `hsl(205, 65%, ${light}%)`;
}

export default function LevelsChart({ data }) {
  // Measured rather than assumed. The old default of 900 was drawn into whatever
  // the panel really was, so on a narrow one the viewBox scaled and every label
  // grew with it. Same fix, and same reason, as the shared plot.
  const [ref, width] = useMeasuredWidth(900);
  const [hovered, setHovered] = useState(null);

  const geometry = useMemo(() => {
    if (!data || !data.bars || data.bars.length === 0) return null;

    const bars = data.bars;
    const plotWidth = width - PADDING.left - PADDING.right;
    const plotHeight = HEIGHT - PADDING.top - PADDING.bottom;
    const historyWidth = plotWidth * (1 - PROJECTION_SHARE);

    // The price axis has to hold the bars, every level, and the widest cone band, or
    // the cone gets clipped at exactly the moment it matters.
    const candidates = [
      ...bars.map((bar) => bar.high),
      ...bars.map((bar) => bar.low),
      ...data.levels.map((level) => level.price),
      ...data.cone.flatMap((point) => point.bands.flatMap((band) => [band.low, band.high])),
      ...data.candidates.map((item) => item.strike),
    ].filter((value) => Number.isFinite(value));

    if (candidates.length === 0) return null;
    const rawLow = Math.min(...candidates);
    const rawHigh = Math.max(...candidates);
    const pad = (rawHigh - rawLow) * 0.04 || 1;
    const low = rawLow - pad;
    const high = rawHigh + pad;

    const y = (price) => PADDING.top + ((high - price) / (high - low)) * plotHeight;
    const xHistory = (index) =>
      PADDING.left + (index / Math.max(bars.length - 1, 1)) * historyWidth;

    const maxDte = Math.max(...data.cone.map((point) => point.dte), 1);
    const xProjection = (dte) =>
      PADDING.left + historyWidth + (dte / maxDte) * (plotWidth - historyWidth);

    return { bars, low, high, y, xHistory, xProjection, plotWidth, plotHeight, historyWidth };
  }, [data, width]);

  if (!geometry) {
    return <div className="chart-note">No price history, so there is nothing to draw.</div>;
  }

  const { bars, y, xHistory, xProjection, plotHeight, historyWidth } = geometry;
  const spotY = y(data.spot);

  // Everything that wants a slot in the right gutter, gathered before anything is
  // drawn so the three families can be spaced against each other instead of over each
  // other. Spot is marked strong: on a price chart it is the one number you look for.
  const gutter = layoutLabels(
    [
      ...data.levels.map((level, index) => ({
        key: `level-${level.kind}-${index}`,
        y: y(level.price),
        text: num(level.price, 0),
        colour: (KIND_STYLE[level.kind] || { colour: "var(--dim)" }).colour,
      })),
      ...data.candidates.map((item, index) => ({
        key: `strike-${item.strike}-${item.right}-${index}`,
        y: y(item.strike),
        text: `${num(item.strike, 0)}${item.right} ${pct(item.probability_of_profit, 0)}`,
        colour: popColour(item.probability_of_profit),
      })),
      {
        key: "spot",
        y: spotY,
        text: `spot ${num(data.spot)}`,
        colour: "var(--accent)",
        strong: true,
      },
    ],
    PADDING.top + 6,
    PADDING.top + plotHeight - 2,
  );

  const closes = bars.map((bar, index) => ({ x: xHistory(index), y: y(bar.close) }));

  return (
    <div ref={ref}>
      <svg viewBox={`0 0 ${width} ${HEIGHT}`} width="100%" height={HEIGHT}>
        {/* The cone, drawn first so price and levels sit on top of it. Widest band
            first so the one sigma band reads as denser than the two sigma one. */}
        {[...data.cone[0]?.bands ?? []]
          .sort((a, b) => b.deviations - a.deviations)
          .map((band) => {
            const deviations = band.deviations;
            const upper = data.cone
              .map((point) => {
                const match = point.bands.find((item) => item.deviations === deviations);
                return match ? `${xProjection(point.dte)},${y(match.high)}` : null;
              })
              .filter(Boolean);
            const lower = data.cone
              .map((point) => {
                const match = point.bands.find((item) => item.deviations === deviations);
                return match ? `${xProjection(point.dte)},${y(match.low)}` : null;
              })
              .filter(Boolean)
              .reverse();
            if (upper.length === 0) return null;
            const start = `${PADDING.left + historyWidth},${spotY}`;
            return (
              <polygon
                key={deviations}
                points={`${start} ${upper.join(" ")} ${lower.join(" ")}`}
                fill="var(--accent)"
                opacity={deviations >= 2 ? 0.1 : 0.2}
                stroke="none"
                className="cone-band"
              />
            );
          })}

        {/* Levels, spanning the whole width because a level is a price and does not
            stop being one when the chart crosses into projection. */}
        {data.levels.map((level, index) => {
          const style = KIND_STYLE[level.kind] || { colour: "var(--dim)" };
          // Weak evidence must not look like strong evidence. Round numbers and
          // volume nodes have no p-value at all and are drawn faintest.
          const confidence = level.p_value === null ? 0.3 : 1 - level.p_value;
          return (
            <g key={`${level.kind}-${index}`}>
              <line
                x1={PADDING.left}
                x2={width - PADDING.right}
                y1={y(level.price)}
                y2={y(level.price)}
                stroke={style.colour}
                strokeWidth={level.kind.startsWith("swing") ? 1.4 : 1}
                strokeDasharray={level.p_value === null ? "3 4" : undefined}
                opacity={0.25 + 0.55 * confidence}
              />
            </g>
          );
        })}

        {/* Price. A close line rather than candles: this panel is about where price
            sat relative to levels over a year, and a year of candles at this width is
            a smear. The Underlying view has the candles. */}
        <GradientLine
          points={closes}
          scale={{
            left: PADDING.left,
            right: PADDING.left + historyWidth,
            top: PADDING.top,
            bottom: PADDING.top + plotHeight,
          }}
          light="var(--accent-light)"
          width={2}
          smooth={false}
        />

        {/* The divider between what happened and what is projected. */}
        <line
          x1={PADDING.left + historyWidth}
          x2={PADDING.left + historyWidth}
          y1={PADDING.top}
          y2={PADDING.top + plotHeight}
          stroke="var(--line-strong)"
          strokeDasharray="2 4"
        />
        <text x={PADDING.left + historyWidth + 6} y={HEIGHT - 8}>
          today
        </text>

        {/* Candidate strikes, on the projection side only, because a strike is a
            statement about the future and drawing it back across history would
            suggest it meant something then. */}
        {data.candidates.map((item, index) => (
          <g
            key={`${item.strike}-${item.right}-${index}`}
            onMouseEnter={() => setHovered(item)}
            onMouseLeave={() => setHovered(null)}
          >
            <line
              x1={PADDING.left + historyWidth}
              x2={width - PADDING.right}
              y1={y(item.strike)}
              y2={y(item.strike)}
              stroke={popColour(item.probability_of_profit)}
              strokeWidth={hovered === item ? 3 : 2}
              opacity={0.9}
            />
          </g>
        ))}

        {/* Spot last, so it is never hidden under a level. */}
        <line
          x1={PADDING.left}
          x2={width - PADDING.right}
          y1={spotY}
          y2={spotY}
          stroke="var(--accent)"
          strokeWidth="1"
        />

        {/* The right gutter, laid out as one column rather than by three independent
            pieces of code. See layoutLabels: this is the fix for the stack of
            overlapping numbers that made the panel unreadable. */}
        {gutter.map((label) => (
          <g key={label.key}>
            {Math.abs(label.y - label.anchor) > LEADER_THRESHOLD && (
              /* Displaced far enough that the pairing is no longer obvious, so say
                 which line it belongs to rather than leaving it to be guessed. */
              <polyline
                points={[
                  `${width - PADDING.right},${label.anchor}`,
                  `${width - PADDING.right + 7},${label.anchor}`,
                  `${width - PADDING.right + 13},${label.y - 4}`,
                  `${width - PADDING.right + 17},${label.y - 4}`,
                ].join(" ")}
                fill="none"
                stroke={label.colour}
                strokeWidth="1"
                opacity="0.5"
              />
            )}
            <text
              x={width - PADDING.right + 20}
              y={label.y}
              className="gutter-label"
              style={{
                fontSize: LABEL_SIZE,
                fill: label.strong ? "var(--accent-light)" : label.colour,
                fontWeight: label.strong ? 700 : 500,
              }}
            >
              {label.text}
            </text>
          </g>
        ))}
      </svg>

      {hovered && (
        <div className="chart-note">
          {hovered.strategy} {num(hovered.strike, 0)}
          {hovered.right} expiring {hovered.expiry} ({hovered.dte}d): credit{" "}
          {num(hovered.credit)}, probability of profit {pct(hovered.probability_of_profit)},
          short delta {num(hovered.short_delta, 2)}
        </div>
      )}

      <div className="legend">
        {Object.entries(KIND_STYLE)
          .filter(([kind]) => data.levels.some((level) => level.kind === kind))
          .map(([kind, style]) => (
            <span key={kind}>
              <span
                className="swatch"
                style={{ background: style.colour, opacity: 0.8 }}
              />
              {style.label}
            </span>
          ))}
        {data.candidates.length > 0 && (
          <span>
            <span className="swatch" style={{ background: popColour(0.8) }} />
            candidate strike, shaded by probability of profit
          </span>
        )}
      </div>

      {data.candidates.length > 0 && (
        <div className="chart-note">
          A strike&apos;s shade is the probability of profit of the position the screener
          built around it, not of the strike on its own. Two neighbouring strikes can
          therefore read quite differently when one is a spread and the other is a
          single leg, which is a fact about the positions rather than about the market.
          Hover a line to see which strategy it came from.
        </div>
      )}

      <div className="chart-note">
        The cone uses each expiry&apos;s own implied volatility, so its shape follows the
        term structure rather than one volatility stretched over a square root of time.
        It is drawn without a centre line on purpose: it says how wide, not which way.
        {data.realized_vol !== null && data.implied_vol !== null && (
          <>
            {" "}
            Implied {vol(data.implied_vol)} against realized {vol(data.realized_vol)} gives
            a variance risk premium of {vol(data.variance_risk_premium)} vol points.
          </>
        )}
      </div>
    </div>
  );
}
