// Hand rolled SVG charts.
//
// No charting library for these three. They are line plots over a hundred points with
// one or two reference lines, and the shapes are exactly the ones a library makes
// awkward: a payoff diagram needs the zero line to be a real axis rather than the
// bottom of the plot, and a skew curve is plotted against strike with spot marked on
// it. Candles are the exception and use lightweight-charts, which is what it is for.
//
// Everything here draws only what it was given. A null point is a gap in the line,
// not a zero, which is why the path builder breaks the line rather than bridging it.

import { Ring } from "./chart/draw.jsx";
import { count, pct, readableDays, vol } from "../format.js";

export function IvRankGauge({ ivRank, note }) {
  if (!ivRank) {
    // Two different absences, and they need different sentences. A tenor mismatch is
    // about this capture and no amount of waiting fixes it; a missing history is
    // about this symbol and one download fixes it. Saying "needs months of captures"
    // for both was true until vendor exports could be imported, and is now advice
    // that would leave someone waiting for something they can have in a minute.
    return (
      <div className="empty-state">
        {note || (
          <>
            No volatility history for this symbol yet. Import a vendor daily export with{" "}
            <code>optscan import-history</code>, or wait for enough daily captures to
            accumulate.
          </>
        )}
      </div>
    );
  }

  const usable = ivRank.rank !== null && ivRank.rank !== undefined;

  return (
    <div>
      <div className="gauge">
        <Ring value={usable ? ivRank.rank : 0} size={132} stroke={12} muted={!usable}>
          <span className="gauge-value">{usable ? pct(ivRank.rank, 0) : "n/a"}</span>
          <span className="gauge-label">{usable ? "IV rank" : "no rank"}</span>
        </Ring>
        <div className="gauge-facts">
          <div className="metric">
            <span className="metric-value">{vol(ivRank.iv)}</span>
            <span className="metric-label">IV, vol points</span>
          </div>
          {usable && (
            <div className="metric">
              <span className="metric-value">{pct(ivRank.percentile, 0)}</span>
              <span className="metric-label">percentile</span>
            </div>
          )}
          <div className="metric">
            <span className="metric-value">{ivRank.confidence}</span>
            <span className="metric-label">confidence</span>
          </div>
          <div className="metric">
            <span className="metric-value">{count(ivRank.observations)}</span>
            <span className="metric-label">observations</span>
          </div>
        </div>
      </div>
      {ivRank.caveat && <div className="chart-note">{readableDays(ivRank.caveat)}</div>}
      {/* Which series the rank is measured against: a Cboe index, a vendor export or
          this project's own captures. The API has always sent it and the gauge never
          showed it, so a rank drawn from VIX looked exactly like one from nothing. */}
      {ivRank.source_note && <div className="chart-note">{readableDays(ivRank.source_note)}</div>}
    </div>
  );
}


// Re-exported so no view had to change its imports when these moved onto the shared
// plot. PayoffChart and the two volatility charts now live in their own files because
// each grew a readout and a hover model of its own, and three of those in one module
// was the file becoming a junk drawer.
export { default as PayoffChart } from "./PayoffChart.jsx";
export { SkewCurve, TermStructure } from "./VolCharts.jsx";
