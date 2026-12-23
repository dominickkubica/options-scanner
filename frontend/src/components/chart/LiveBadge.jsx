import { useEffect, useState } from "react";
import { QUIET_SECONDS, isConnected, latestTick } from "../../ticks.js";

//: Past this the market is shut or the feed is gone, and the panel's own timestamp says
//: how old the candles are.
const FORGET_SECONDS = 600;

/** Whether trades are moving this chart, and how long ago the last one was. */
export default function LiveBadge({ symbol }) {
  const [, redraw] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(() => redraw((count) => count + 1), 1000);
    return () => window.clearInterval(timer);
  }, []);

  const tick = latestTick(symbol);
  const seconds = tick ? Math.max(0, Math.round(Date.now() / 1000 - tick.at)) : null;
  if (seconds === null || seconds > FORGET_SECONDS) return null;
  // Two different silences. A stream that is up with nothing to report is the market being
  // quiet; one that is down is ours, and says so.
  const down = !isConnected();
  const quiet = seconds >= QUIET_SECONDS;
  return (
    <span
      className={`live-badge ${down ? "quiet" : ""}`}
      title={`Last trade ${seconds}s ago via ${tick.source}`}
    >
      {down ? "Reconnecting" : quiet ? `Live, last trade ${seconds}s ago` : "Live"}
    </span>
  );
}
