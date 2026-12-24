import { useEffect, useState } from "react";

const CHECK_MS = 60_000;

const scriptOf = (html) => html.match(/assets\/index-[\w-]+\.js/)?.[0];

/** Whether the server has a newer build of this page than the one that is open. */
export function useNewBuild() {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const mine = scriptOf(document.documentElement.innerHTML);
    if (!mine || ready) return undefined;
    const check = async () => {
      if (document.hidden) return;
      try {
        const now = scriptOf(await (await fetch("/", { cache: "no-store" })).text());
        if (now && now !== mine) setReady(true);
      } catch {
        // The server is restarting. The next look will find it.
      }
    };
    const timer = window.setInterval(check, CHECK_MS);
    document.addEventListener("visibilitychange", check);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", check);
    };
  }, [ready]);
  return ready;
}
