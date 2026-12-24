import { useEffect, useMemo, useRef } from "react";

//: Pixels a band needs before its label is drawn. Below this the text is wider than the
//: band and would spill into the neighbouring phase, which is worse than no label.
const MIN_LABEL_WIDTH = 26;

//: Market hours narrower than this are not shaded, nor is anything else: zoomed out over
//: months the days would be stripes behind the candles.
const MIN_DAY_WIDTH = 14;

/**
 * The shaded parts of the trading day behind the candles.
 *
 * Moved by hand rather than by state. They follow every frame of a scroll, and going
 * through React for that redrew the whole chart panel sixty times a second.
 */
export default function SessionBands({ chart, bars, runsOf }) {
  const nodes = useRef(new Map());
  // The bands change when a candle is added, not when the last one moves.
  const first = bars[0]?.time;
  const last = bars[bars.length - 1]?.time;
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const runs = useMemo(() => runsOf(bars), [first, last, bars.length, runsOf]);

  useEffect(() => {
    if (!chart || runs.length === 0) return undefined;
    const scale = chart.timeScale();
    let frame = null;
    const place = () => {
      frame = null;
      const width = scale.width();
      const days = runs.filter((run) => run.key === "MH");
      const day = days[days.length - 2] || days[days.length - 1];
      const wide = day ? scale.timeToCoordinate(day.to) - scale.timeToCoordinate(day.from) : Infinity;
      const striped = days.length > 1 && wide < MIN_DAY_WIDTH;
      for (const run of runs) {
        const node = nodes.current.get(`${run.key}-${run.from}`);
        if (!node) continue;
        // Null means the edge is scrolled out of view, so it is clamped to the visible edge:
        // a market hours block that starts off screen is still the band being looked at.
        const rawLeft = scale.timeToCoordinate(run.from);
        const rawRight = scale.timeToCoordinate(run.to);
        const left = Math.max(0, rawLeft ?? 0);
        const right = Math.min(width, rawRight ?? width);
        const hidden = striped || (rawLeft === null && rawRight === null) || right <= left;
        node.style.display = hidden ? "none" : "";
        if (hidden) continue;
        node.style.transform = `translateX(${left}px)`;
        node.style.width = `${right - left}px`;
        node.firstChild.style.display = right - left > MIN_LABEL_WIDTH ? "" : "none";
      }
    };
    const soon = () => {
      if (frame === null) frame = requestAnimationFrame(place);
    };
    place();
    scale.subscribeVisibleLogicalRangeChange(soon);
    scale.subscribeSizeChange(soon);
    return () => {
      if (frame !== null) cancelAnimationFrame(frame);
      scale.unsubscribeVisibleLogicalRangeChange(soon);
      scale.unsubscribeSizeChange(soon);
    };
  }, [chart, runs]);

  return (
    <div className="session-bands" aria-hidden="true">
      {runs.map((run) => {
        const key = `${run.key}-${run.from}`;
        return (
          <div
            key={key}
            ref={(node) => (node ? nodes.current.set(key, node) : nodes.current.delete(key))}
            className={`session-band phase-${run.key.toLowerCase()}`}
            title={run.title}
          >
            <span className="session-band-label">{run.label}</span>
          </div>
        );
      })}
    </div>
  );
}
