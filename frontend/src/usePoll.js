import { useEffect, useRef, useState } from "react";

const POLL_MS = 1000;

/** Ask again every second while the page is on screen. The last answer stays and ages. */
export function usePoll(loader) {
  const [answer, setAnswer] = useState(null);
  const [failed, setFailed] = useState(false);
  const [now, setNow] = useState(() => Date.now() / 1000);
  const load = useRef(loader);
  load.current = loader;

  useEffect(() => {
    let live = true;
    let asking = false;
    const ask = async () => {
      setNow(Date.now() / 1000);
      if (asking || document.hidden) return;
      asking = true;
      try {
        const found = await load.current();
        if (!live) return;
        setAnswer({ ...found, at: Date.now() / 1000 });
        setFailed(false);
      } catch {
        if (live) setFailed(true);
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
