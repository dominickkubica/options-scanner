import { useEffect, useState } from "react";
import { api } from "./api.js";

const POLL_MS = 1000;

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

/** Polymarket's bitcoin rounds, read every second while the page is on screen. */
export function useRounds() {
  const [answer, setAnswer] = useState(null);
  const [failed, setFailed] = useState(false);
  const [now, setNow] = useState(() => Date.now() / 1000);

  useEffect(() => {
    let live = true;
    let asking = false;
    const ask = async () => {
      setNow(Date.now() / 1000);
      if (asking || document.hidden) return;
      asking = true;
      try {
        const found = await api.bitcoinRounds();
        const at = Date.now() / 1000;
        // The server's clock, not this device's, decides when a round closes.
        if (!live) return;
        setAnswer({ ...found, at, ahead: found.read_at - at });
        setFailed(false);
      } catch {
        if (live) setFailed(true);
        // The last answer stays and ages, which turns its lights off.
      } finally {
        asking = false;
        if (live) setNow(Date.now() / 1000);
      }
    };
    ask();
    const timer = window.setInterval(ask, POLL_MS);
    document.addEventListener("visibilitychange", ask);
    return () => {
      live = false;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", ask);
    };
  }, []);

  return { answer, failed, now };
}
