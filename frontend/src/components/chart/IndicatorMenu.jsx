import { useEffect, useRef, useState } from "react";
import { INDICATORS } from "./indicators.js";

// Every indicator behind one button.
//
// They used to be a row of thirteen chips above the chart, most of them off. What is on
// is named on the chart itself instead, so the controls stay one quiet line.

const GROUPS = [
  ["overlay", "On the price"],
  ["lower", "In their own pane"],
];

export default function IndicatorMenu({ enabled, barCount, colourOf, onToggle }) {
  const [open, setOpen] = useState(false);
  const root = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    const onPointer = (event) => {
      if (!root.current?.contains(event.target)) setOpen(false);
    };
    const onKey = (event) => event.key === "Escape" && setOpen(false);
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div className="indicator-menu" ref={root}>
      <button
        type="button"
        className={`chart-tool ${open ? "active" : ""}`}
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        Indicators
        {enabled.length > 0 && <span className="tool-count">{enabled.length}</span>}
      </button>
      {open && (
        <div className="indicator-list">
          {GROUPS.map(([group, title]) => (
            <div key={group}>
              <div className="indicator-group">{title}</div>
              {INDICATORS.filter((item) => item.group === group).map((item) => {
                const on = enabled.includes(item.id);
                // Too little history is explained rather than hidden: an indicator that
                // vanishes from the list reads as a bug.
                const short = barCount < item.minBars;
                return (
                  <button
                    key={item.id}
                    type="button"
                    className={`indicator-row ${on ? "on" : ""}`}
                    aria-pressed={on}
                    disabled={short && !on}
                    onClick={() => onToggle(item.id)}
                  >
                    <span className="swatch" style={{ background: colourOf(item) }} />
                    <span className="indicator-name">
                      {item.name}
                      <em>{short ? item.unavailable(barCount) : item.hint}</em>
                    </span>
                    <span className="check" aria-hidden="true">
                      {on ? "✓" : ""}
                    </span>
                  </button>
                );
              })}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
