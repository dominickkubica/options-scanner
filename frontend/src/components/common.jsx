import { Component, useCallback, useEffect, useState } from "react";
import { api } from "../api.js";
import { age, dayLabel, duration, momentLabel, num, readableDays } from "../format.js";
import Icon from "./Icon.jsx";
import { CONNECTION, LIVE_STATES, cycleAge, cycleOverdue } from "../live.js";
import { isSettled } from "../ticks.js";

// One place for loading, error, and "the server said why". Every panel uses it, so
// every panel fails the same way: with the API's own sentence, not a spinner that
// never stops.
//: The last answer per cache key, so going back to a symbol draws at once and refreshes
//: behind itself. Bounded, because a day's browsing would otherwise hold every chart.
const answers = new Map();
const MAX_ANSWERS = 200;
//: Requests started ahead of a click. The panel that opens takes the one in flight.
const pending = new Map();

function remember(key, data) {
  answers.delete(key);
  answers.set(key, data);
  if (answers.size > MAX_ANSWERS) answers.delete(answers.keys().next().value);
}

/** Start a request for a panel that is probably about to open. */
export function prefetch(key, loader) {
  if (answers.has(key) || pending.has(key)) return;
  const request = loader();
  pending.set(key, request);
  request
    .then((data) => remember(key, data))
    // The panel asks again for itself and shows whatever goes wrong then.
    .catch(() => {})
    .finally(() => pending.delete(key));
}

/**
 * Load on mount and whenever `deps` change.
 *
 * With a `cacheKey`, a key seen before draws its last answer straight away and a new one
 * starts empty: another symbol's numbers never stand in for this one's.
 */
export function useAsync(
  loader,
  deps,
  { enabled = true, keepOnError = false, cacheKey = null } = {},
) {
  const [held, setState] = useState({ data: null, error: null, loading: enabled, key: cacheKey });
  // Read during render, so the first frame after a switch is already the right symbol.
  const state =
    cacheKey === null || held.key === cacheKey
      ? held
      : { data: answers.get(cacheKey) ?? null, error: null, loading: enabled, key: cacheKey };
  const [nonce, setNonce] = useState(0);

  const reload = useCallback(() => setNonce((value) => value + 1), []);

  useEffect(() => {
    if (!enabled) {
      setState({ data: null, error: null, loading: false, key: cacheKey });
      return undefined;
    }
    let live = true;
    const starting = (prev) =>
      cacheKey === null || prev.key === cacheKey ? prev.data : answers.get(cacheKey) ?? null;
    setState((prev) => ({ data: starting(prev), error: null, loading: true, key: cacheKey }));
    (pending.get(cacheKey) || loader())
      .then((data) => {
        if (cacheKey !== null) remember(cacheKey, data);
        if (live) setState({ data, error: null, loading: false, key: cacheKey });
      })
      .catch(
        (error) =>
          live &&
          // `keepOnError` matters for anything that reloads on a timer. Clearing the
          // data is right for a panel you navigated to and wrong for one that refetches
          // every fifteen seconds: a single transient failure would blank a chart that
          // was drawing correctly a moment ago, and the next tick would redraw it. The
          // error still surfaces; the last good picture stays until it is replaced.
          setState((prev) => ({
            data: keepOnError ? prev.data : null,
            error: error.message,
            loading: false,
            key: cacheKey,
          })),
      );
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, nonce, enabled]);

  return { ...state, reload };
}

export function Provenance({ provenance, label = "captured" }) {
  if (!provenance) return null;
  const when = new Date(provenance.fetched_at);
  return (
    <span className="provenance">
      <span className={`badge ${provenance.stale ? "stale" : "fresh"}`}>
        {provenance.stale ? "stale" : "fresh"}
      </span>{" "}
      {label} {momentLabel(when)} ({age(provenance.age_seconds)}) via {provenance.source}
    </span>
  );
}

// How old a *price* is, as distinct from how old a capture is.
//
// The header carries two numbers with two different ages: a live quote and the stored
// option chain. Sharing one badge between them is what made a quote from thirty seconds
// ago sit under a label reading "stale, captured 24h ago", so each gets its own.
export function QuoteAge({ quote }) {
  if (!quote?.as_of) return null;
  // Outside the session the price is a finished close, which has no delay to report. The
  // age that matters is the extended hours print's.
  if (isSettled(quote) || quote.extended_at) {
    const since = quote.extended_at
      ? Math.max(0, (Date.now() - Date.parse(quote.extended_at)) / 1000)
      : null;
    return (
      <span className="provenance">
        <span className="badge fresh">{since !== null && since < 60 ? "live" : "at the close"}</span>
        {since !== null && ` last trade ${age(since)} via ${quote.extended_feed}`}
      </span>
    );
  }
  const seconds = Math.max(0, (Date.now() - new Date(quote.as_of).getTime()) / 1000);
  // A delayed feed is not stale, it is late by a published amount, and the two deserve
  // different words. Stale means nobody is updating this; delayed means somebody is,
  // fifteen minutes behind.
  const late = quote.delay_minutes ? `${quote.delay_minutes}m delayed` : null;
  const dead = seconds > 15 * 60 && !quote.realtime && !late;
  return (
    <span className="provenance">
      <span className={`badge ${dead ? "stale" : "fresh"}`}>
        {quote.realtime ? "live" : late || "quote"}
      </span>{" "}
      {age(seconds)} via {quote.feed}
    </span>
  );
}

// The price outside market hours, beside the close and never in place of it. The move is
// measured from that close.
export function ExtendedPrice({ quote, short = false }) {
  if (quote?.extended == null || !quote.last || quote.feed === "stored") return null;
  const move = (quote.extended - quote.last) / quote.last;
  const pre = (quote.extended_session || quote.session) === "pre";
  return (
    <span className={`extended-price ${move >= 0 ? "up" : "down"}`}>
      <span className="extended-label">
        {short ? (pre ? "PM" : "AH") : pre ? "Pre-market" : "After hours"}
      </span>
      {num(quote.extended)}
      {!short && ` ${move >= 0 ? "+" : ""}${(move * 100).toFixed(2)}%`}
    </span>
  );
}

// Where a live panel's numbers came from and how old they are.
//
// Deliberately a different component from Provenance rather than a flag on it. A
// stored panel is captured once and ages in hours; a live panel is refreshed on a
// cycle and ages in seconds, and the two want different words. Sharing one component
// would mean one of them reading wrongly.
export function LiveProvenance({ cycle, connection, status }) {
  const [now, setNow] = useState(Date.now());

  // The age is the point. A feed that has stopped delivering looks identical to a
  // quiet market unless the number next to it keeps climbing.
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);

  if (!cycle) return null;

  const seconds = cycleAge(cycle, now);
  // Overdue is checked first and on its own. A socket is not a reliable witness to its
  // own death, so the label is driven by how long it has actually been since anything
  // arrived rather than by what the connection claims about itself.
  const overdue = cycleOverdue(cycle, status, now);
  const reconnecting = connection === CONNECTION.CONNECTING;
  const stalled = overdue || reconnecting;
  const delayed = !cycle.realtime;

  return (
    <span className="provenance">
      <span className={`badge ${stalled ? "stale" : "fresh"}`}>
        {overdue ? "not updating" : reconnecting ? "reconnecting" : "live"}
      </span>{" "}
      updated {age(seconds)} (v{cycle.version}) via {cycle.source}
      {delayed && (
        <>
          {" "}
          &middot;{" "}
          {cycle.delayMinutes
            ? `${cycle.delayMinutes} minutes delayed`
            : "delayed by an unstated amount"}
        </>
      )}
      {overdue && <> &middot; nothing has arrived for {duration(seconds)}</>}
      {status?.detail && reconnecting && <> &middot; {status.detail}</>}
    </span>
  );
}

// The one line in the chrome that says whether anything is arriving at all.
export function ConnectionBadge({ status, connection, cycle }) {
  const [now, setNow] = useState(Date.now());

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);

  if (!status) return null;

  const state = LIVE_STATES[status.state] || { label: status.state, tone: "idle" };
  // Two ways to disagree with the server's own optimism, and both have to win.
  //
  // The first is the socket: a server that says "live" is no help if this tab cannot
  // reach it, and the tab is what the reader is looking at. The second is time: a
  // stream can stay open and silent, which no error event will ever report, so a cycle
  // that is overdue against the server's stated interval overrides the label too.
  const unreachable = connection === CONNECTION.CONNECTING && status.state !== "disabled";
  const stalled = cycleOverdue(cycle, status, now);
  const tone = unreachable || stalled ? "bad" : state.tone;
  const label = stalled ? "not updating" : unreachable ? "reconnecting" : state.label;

  return (
    <div className={`connection ${tone} market-${status.session}`} title={status.detail || undefined}>
      <span className="dot" />
      {/* Off is about option chains alone. Beside prices that move it read as a fault. */}
      {status.state !== "disabled" && <span className="label">{label}</span>}
      <span className="session">Market {status.session}</span>
    </div>
  );
}

export function Note({ children }) {
  if (!children) return null;
  return (
    <div className="note">
      {typeof children === "string" ? readableDays(children) : children}
    </div>
  );
}

export function Notes({ items }) {
  if (!items || items.length === 0) return null;
  if (items.length === 1) return <Note>{items[0]}</Note>;
  // One card with a list in it. A card each stacked five of them above the numbers.
  return (
    <div className="note">
      <ul>
        {items.map((text, index) => (
          <li key={index}>{readableDays(text)}</li>
        ))}
      </ul>
    </div>
  );
}

export function ErrorBox({ error, onRetry }) {
  if (!error) return null;
  return (
    <div className="error">
      <span>{error}</span>
      {onRetry && (
        <button type="button" className="retry" onClick={onRetry}>
          Try again
        </button>
      )}
    </div>
  );
}

// The API being unreachable is a different failure from a panel's request failing, and
// it used to be the only one with nowhere to appear: the sidebar read "connecting"
// forever and every panel showed its own error, none of which said the server was down.
export function ApiDown({ error, onRetry }) {
  if (!error) return null;
  return (
    <div className="error banner">
      <strong>The API is not answering.</strong>{" "}
      <span>
        Start it with <code>optscan serve</code>, or check the terminal it is running in.
      </span>{" "}
      <span className="detail">{error}</span>
      {onRetry && (
        <button type="button" className="retry" onClick={onRetry}>
          Try again
        </button>
      )}
    </div>
  );
}

// A render that throws takes the whole tree with it and leaves a white page, which is
// the worst possible way for this particular tool to fail: a blank screen is
// indistinguishable from a market with nothing in it. Errors in the tree stop here and
// say so, and the rest of the shell keeps working.
//
// Two things about this are load bearing and were both learned by watching it fail.
//
// The caller must not key this on anything that changes while the app is loading. A key
// change remounts the boundary with no error, which renders the crashing child again; a
// deterministic crash then loops, and React escalates a boundary that keeps failing to
// its parent, which is a blank page by another route. Key it on navigation only.
//
// And there is no "try again" here, unlike the fetch errors. A failed request can
// succeed on a retry. A component that throws on this data will throw on it again, so
// offering a retry is offering the crash back. Reloading is the thing that actually
// changes the outcome, so that is what the button does.
export class ErrorBoundary extends Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    // Kept: the stack is the only thing that makes one of these fixable, and the
    // browser console is where somebody would look for it.
    console.error("optscan render error", error, info);
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="error banner">
        <strong>This panel stopped rendering.</strong>{" "}
        <span>
          Nothing has been lost: the numbers behind it are stored, and reloading the page
          brings the view back. The details are in the browser console.
        </span>{" "}
        <span className="detail">{String(this.state.error?.message || this.state.error)}</span>
        <button type="button" className="retry" onClick={() => window.location.reload()}>
          Reload the page
        </button>
      </div>
    );
  }
}

export function Panel({ title, right, children }) {
  return (
    <section className="panel">
      {/* A class rather than inline styles: the mobile breakpoint has to stack this,
          and an inline style cannot be reached by a media query. */}
      {(title || right) && (
        <div className="panel-head">
          {title && <h2>{title}</h2>}
          {right}
        </div>
      )}
      {children}
    </section>
  );
}

const ISO_DAY = /^\d{4}-\d\d-\d\d$/;

export function Stat({ label, value, hint, tone = "" }) {
  const text = typeof value === "string" ? value : null;
  // A figure is what the eye should land on, so words are set smaller and a gap quieter.
  const kind = text === "n/a" || text === "-" ? "none" : text && !/\d/.test(text) ? "words" : "";
  return (
    <div className="stat">
      <div className="label">{label}</div>
      <div className={`value ${kind} ${tone}`}>
        {text && ISO_DAY.test(text) ? dayLabel(text) : value}
      </div>
      {hint && <div className="provenance">{hint}</div>}
    </div>
  );
}

// A number cell that renders "n/a" in a dimmed style rather than a plausible zero.
export function Cell({ value, formatted, className = "" }) {
  const missing = value === null || value === undefined;
  return <td className={`${className} ${missing ? "missing" : ""}`.trim()}>{formatted}</td>;
}

// Refresh now.
//
// Three states, because a button that does something invisible gets pressed again and
// again: idle, in flight, and a brief confirmation. The confirmation is the point --
// the work happens in the panels afterwards, so without it the click appears to have
// done nothing at all.
export function RefreshButton({ onDone }) {
  const [state, setState] = useState("idle");

  const click = () => {
    if (state === "working") return;
    setState("working");
    api
      .refresh()
      .then(() => {
        onDone?.();
        setState("done");
        window.setTimeout(() => setState("idle"), 1500);
      })
      .catch(() => setState("failed"));
  };

  return (
    <button
      type="button"
      className={`refresh-btn ${state}`}
      onClick={click}
      disabled={state === "working"}
      title="Drop cached quotes, chains and candles, then refetch what is on screen"
    >
      <Icon name="refresh" size={14} />
      {state === "working"
        ? "Refreshing"
        : state === "done"
          ? "Updated"
          : state === "failed"
            ? "Failed"
            : "Refresh"}
    </button>
  );
}
