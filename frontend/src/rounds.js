
//: A price older than this is not one to buy on, so its light goes out.
export const OLD_SECONDS = 4;

//: Too late to be sure an order arrives before the round closes.
export const CLOSING_SECONDS = 5;

export const LIGHTS = {
  decent: "Decent",
  "so-so": "So-so",
  bad: "Bad price",
  none: "No price",
  old: "Price is old",
  closing: "Closing",
};

/** Seconds left as m:ss. */
export function clock(seconds) {
  const left = Math.max(0, Math.ceil(seconds));
  return `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
}

/** The light to show, which is the server's only while its price is fresh and buyable. */
export function lightOf(side, { left, age }) {
  if (age > OLD_SECONDS) return "old";
  if (left < CLOSING_SECONDS) return "closing";
  return side.light;
}

//: The study bought within this long of the round opening. Later did worse.
export const FOLLOW_SECONDS = 20;

//: How long before a round opens the page says a run is on course to trigger.
export const READY_SECONDS = 60;

const ROUND_SECONDS = 300;

/**
 * What the big run panel should say at `now`, which is the server's clock.
 *
 * `bet`: it triggered on the round just opened and there is still time to follow.
 * `late`: it triggered on this round, too long ago. `ready`: it would trigger if the next
 * round opened now, and that is under a minute away. `over`: the same with longer to go.
 * `old`: the reading has stopped. `quiet`: the run is too small.
 */
export function runState({ watching, reading, signal }, now) {
  const opensIn = ROUND_SECONDS - (now % ROUND_SECONDS);
  if (!watching) return { state: "off", opensIn };
  if (signal) {
    const since = now - signal.at;
    if (since < ROUND_SECONDS) {
      return { state: since <= FOLLOW_SECONDS ? "bet" : "late", since, opensIn, run: signal };
    }
  }
  if (!reading) return { state: "starting", opensIn };
  if (now - reading.at > 30) return { state: "old", opensIn, run: reading };
  if (!reading.side) return { state: "quiet", opensIn, run: reading };
  return { state: opensIn <= READY_SECONDS ? "ready" : "over", opensIn, run: reading };
}
