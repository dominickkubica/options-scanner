import { useCallback, useMemo, useState } from "react";
import { GradientLine, LineTag, Marker } from "./chart/draw.jsx";
import { Plot, PlotReadout } from "./chart/plot.jsx";
import { num, vol } from "../format.js";

// The two volatility surface charts: vol across expiries, and vol across strikes.
//
// Both were fixed 460 pixel viewBoxes with no hover, which on a wide panel meant
// scaled-up axis text and a curve you could read the shape of but never a value from.
// Reading a value is most of the point: "what is the 30 day vol" and "what is the 25
// delta put trading at" are the questions these panels exist to answer.

//: Moneyness band the smile is drawn over.
//:
//: Not cosmetic. A far out of the money strike quoted 0.00 by 0.05 solves to a real
//: implied volatility of 195 percent, and plotting it against a 14 percent at the
//: money vol compresses the entire meaningful part of the curve into the bottom two
//: pixels. The same band, and the same reason, as the smile fit in the gaps module.
const SKEW_BAND = 0.2;

export function TermStructure({ points, backwardated, slope }) {
  const [hover, setHover] = useState(null);
  // An expiry that settles today solves to several times any other, and one point there
  // flattens the rest of the curve into a line. It is left off, and the note says so.
  const usable = useMemo(() => (points || []).filter((point) => point.dte > 0), [points]);
  const expiring = (points || []).find((point) => point.dte === 0);

  const xs = useMemo(() => usable.map((point) => point.dte), [usable]);
  const ys = useMemo(() => usable.map((point) => point.iv), [usable]);

  const onHoverX = useCallback(
    (dte) => {
      if (dte === null || usable.length === 0) return setHover(null);
      let best = usable[0];
      for (const point of usable) {
        if (Math.abs(point.dte - dte) < Math.abs(best.dte - dte)) best = point;
      }
      return setHover(best);
    },
    [usable],
  );

  return (
    <div>
      <PlotReadout
        items={[
          { label: "DTE", value: hover ? `${hover.dte}d` : "hover" },
          { label: "ATM IV", value: hover ? vol(hover.iv) : "-" },
          { label: "expiry", value: hover ? hover.expiry : "-" },
        ]}
      />
      <Plot
        height={240}
        xs={xs}
        ys={ys}
        formatY={(value) => vol(value)}
        formatX={(value) => (Number.isInteger(value) ? `${value}d` : "")}
        onHoverX={onHoverX}
        empty="No expiry has a solvable at the money volatility."
      >
        {({ scale }) => (
          <>
            <GradientLine
              points={usable.map((point) => ({
                x: scale.toX(point.dte),
                y: scale.toY(point.iv),
              }))}
              scale={scale}
              light="var(--accent-light)"
            />
            {/* The dots are the measurements; the line between them is only a guide. */}
            {usable.map((point) => (
              <circle
                key={point.expiry}
                cx={scale.toX(point.dte)}
                cy={scale.toY(point.iv)}
                r="3"
                className="curve-dot fade-in"
              />
            ))}
            {hover && <Marker x={scale.toX(hover.dte)} y={scale.toY(hover.iv)} />}
          </>
        )}
      </Plot>
      <div className="chart-note">
        {slope === null || slope === undefined
          ? "Not enough expiries past the front week to measure a slope."
          : `Slope past 7 DTE: ${(slope * 100).toFixed(1)} vol points. ${
              backwardated
                ? "Backwardated, so something is expected soon. Look for the event before selling the front."
                : slope < 0
                  ? "Close to flat."
                  : "Normal upward term structure."
            }`}
        {expiring && ` Today's expiry is at ${vol(expiring.iv)} and is not drawn.`}
      </div>
    </div>
  );
}

export function SkewCurve({ putSkew, callSkew, spot, atmIv }) {
  const [hover, setHover] = useState(null);

  const inBand = useCallback(
    (points) =>
      (points || []).filter((point) => Math.abs(point.strike / spot - 1) <= SKEW_BAND),
    [spot],
  );

  // Puts below spot, calls above it. A strike's in the money side is nearly all intrinsic
  // value, so a cent of its quote is many points of volatility, and drawing both sides
  // buries the smile under those. A thin chain with nothing else is drawn whole.
  const { puts, calls, whole } = useMemo(() => {
    const allPuts = inBand(putSkew);
    const allCalls = inBand(callSkew);
    const outer = {
      puts: allPuts.filter((point) => point.strike <= spot),
      calls: allCalls.filter((point) => point.strike >= spot),
    };
    return outer.puts.length > 1 || outer.calls.length > 1
      ? { ...outer, whole: false }
      : { puts: allPuts, calls: allCalls, whole: true };
  }, [inBand, putSkew, callSkew, spot]);

  const xs = useMemo(
    () => [...puts, ...calls].map((point) => point.strike),
    [puts, calls],
  );
  const ys = useMemo(() => [...puts, ...calls].map((point) => point.iv), [puts, calls]);

  const onHoverX = useCallback(
    (strike) => {
      if (strike === null) return setHover(null);
      const all = [
        ...puts.map((p) => ({ ...p, side: "put" })),
        ...calls.map((p) => ({ ...p, side: "call" })),
      ];
      if (all.length === 0) return setHover(null);
      let best = all[0];
      for (const point of all) {
        if (Math.abs(point.strike - strike) < Math.abs(best.strike - strike)) best = point;
      }
      return setHover(best);
    },
    [puts, calls],
  );

  return (
    <div>
      <PlotReadout
        items={[
          { label: "strike", value: hover ? num(hover.strike) : "hover" },
          { label: "IV", value: hover ? vol(hover.iv) : "-" },
          { label: "side", value: hover ? hover.side : "-" },
          { label: "ATM", value: atmIv ? vol(atmIv) : "-" },
        ]}
      />
      <Plot
        height={240}
        xs={xs}
        ys={ys}
        formatY={(value) => vol(value)}
        formatX={(value) => num(value, 0)}
        onHoverX={onHoverX}
        empty={`No strike within ${Math.round(SKEW_BAND * 100)}% of spot solved for a volatility.`}
      >
        {({ scale }) => (
          <>
            {spot && (
              <line
                x1={scale.toX(spot)}
                x2={scale.toX(spot)}
                y1={scale.top}
                y2={scale.bottom}
                stroke="var(--accent)"
                strokeDasharray="3 3"
              />
            )}
            <GradientLine
              points={puts.map((point) => ({
                x: scale.toX(point.strike),
                y: scale.toY(point.iv),
              }))}
              scale={scale}
              colour="var(--chart-down)"
              smooth={false}
              fill={false}
            />
            <GradientLine
              points={calls.map((point) => ({
                x: scale.toX(point.strike),
                y: scale.toY(point.iv),
              }))}
              scale={scale}
              colour="var(--chart-up)"
              smooth={false}
              fill={false}
            />
            {spot && (
              <LineTag
                x={scale.toX(spot)}
                y={scale.top + 8}
                text={`spot ${num(spot)}`}
                colour="var(--accent-light)"
                anchor="middle"
              />
            )}
            {hover && (
              <Marker
                x={scale.toX(hover.strike)}
                y={scale.toY(hover.iv)}
                colour={hover.side === "put" ? "var(--chart-down)" : "var(--chart-up)"}
              />
            )}
          </>
        )}
      </Plot>
      <div className="chart-note">
        {whole
          ? "Red: puts. Green: calls. Too few strikes out of the money are quoted tightly enough, so both sides of every strike are drawn. "
          : "Red: puts below spot. Green: calls above it. "}
        Each point is that strike&apos;s own solved volatility, within{" "}
        {Math.round(SKEW_BAND * 100)}% of spot.
      </div>
    </div>
  );
}
