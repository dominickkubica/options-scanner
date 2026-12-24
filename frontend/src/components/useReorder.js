import { useRef } from "react";

// Dragging the rows of a list into another order.
//
// Rows are found by `data-reorder` and moved with transforms while the drag lasts, so a
// price arriving in the middle of one redraws its row without disturbing it. React is told
// the new order once, when the row is let go.

//: Pixels a mouse moves before a press is a drag rather than a click.
const DRAG_PIXELS = 5;
//: How long a finger rests on a row first. Moving sooner scrolls the list.
const HOLD_MS = 280;
const SETTLE_MS = 160;
//: The distance from the list's edge at which it scrolls, and pixels a second at the edge.
const EDGE_PIXELS = 48;
const EDGE_SPEED = 420;

/** `symbols` arranged like `order`. Anything `order` does not have keeps its place after. */
export function inOrder(symbols, order) {
  if (!order) return symbols;
  const held = order.filter((name) => symbols.includes(name));
  return [...held, ...symbols.filter((name) => !order.includes(name))];
}

/** A copy of `items` with the one at `from` moved to `to`. */
export function moved(items, from, to) {
  const next = [...items];
  next.splice(to, 0, ...next.splice(from, 1));
  return next;
}

/** Where a row whose middle is at `middle` belongs among rows whose middles are `middles`. */
export function landing(middles, from, middle) {
  let to = from;
  while (to > 0 && middle < middles[to - 1]) to -= 1;
  while (to < middles.length - 1 && middle > middles[to + 1]) to += 1;
  return to;
}

function scroller(node) {
  for (let at = node; at; at = at.parentElement) {
    if (/auto|scroll/.test(getComputedStyle(at).overflowY)) return at;
  }
  return document.scrollingElement;
}

/** A ref for the list. `onOrder` gets the ids top to bottom after a row is moved. */
export function useReorder(ids, onOrder) {
  const latest = useRef({ ids, onOrder });
  latest.current = { ids, onOrder };
  const cleanup = useRef(null);

  // A callback ref, because the list can arrive after the first render. React calls it with
  // null when the list goes, which is what lets go of it.
  const attach = useRef((list) => {
    cleanup.current?.();
    cleanup.current = list ? listen(list, latest) : null;
  });
  return attach.current;
}

function listen(list, latest) {
  let press = null;
  let drag = null;

  const rowsNow = () => [...list.querySelectorAll("[data-reorder]")];

  const begin = () => {
    window.clearTimeout(press.hold);
    const rows = rowsNow();
    const from = rows.indexOf(press.row);
    if (from < 0 || rows.length < 2) return;
    const boxes = rows.map((row) => row.getBoundingClientRect());
    const box = scroller(list);
    drag = {
      rows,
      from,
      to: from,
      box,
      startScroll: box.scrollTop,
      middles: boxes.map((r) => r.top + r.height / 2),
      // What the others move by to open a gap: the row and the space under it.
      step: from + 1 < boxes.length ? boxes[from + 1].top - boxes[from].top : boxes[from].top - boxes[from - 1].top,
      tops: boxes.map((r) => r.top),
      heights: boxes.map((r) => r.height),
      frame: 0,
    };
    list.classList.add("reordering");
    press.row.classList.add("lifted");
    for (const row of rows) if (row !== press.row) row.style.transition = `transform ${SETTLE_MS}ms ease`;
    drag.frame = requestAnimationFrame(follow);
  };

  const follow = (now) => {
    if (!drag) return;
    const passed = Math.min(50, now - (drag.stepped ?? now)) / 1000;
    drag.stepped = now;
    const edge = drag.box.getBoundingClientRect();
    const above = edge.top + EDGE_PIXELS - press.y;
    const below = press.y - (edge.bottom - EDGE_PIXELS);
    const push = above > 0 ? -above : below > 0 ? below : 0;
    if (push) {
      // Held apart from `scrollTop`, which drops the fraction of a pixel a slow frame adds.
      drag.scroll = (drag.scroll ?? drag.box.scrollTop) + EDGE_SPEED * passed * Math.max(-1, Math.min(1, push / EDGE_PIXELS));
      drag.scroll = Math.max(0, Math.min(drag.box.scrollHeight - drag.box.clientHeight, drag.scroll));
      drag.box.scrollTop = drag.scroll;
    }

    const offset = press.y - press.startY + drag.box.scrollTop - drag.startScroll;
    press.row.style.transform = `translateY(${offset}px)`;
    drag.to = landing(drag.middles, drag.from, drag.middles[drag.from] + offset);
    drag.rows.forEach((row, at) => {
      if (at === drag.from) return;
      const up = at > drag.from && at <= drag.to;
      const down = at < drag.from && at >= drag.to;
      row.style.transform = up || down ? `translateY(${up ? -drag.step : drag.step}px)` : "";
    });
    drag.frame = requestAnimationFrame(follow);
  };

  const clear = (rows) => {
    for (const row of rows) {
      row.style.transition = "";
      row.style.transform = "";
      row.classList.remove("lifted");
    }
    list.classList.remove("reordering");
  };

  const finish = (keep) => {
    const { rows, from, to, tops, heights, frame } = drag;
    cancelAnimationFrame(frame);
    const row = rows[from];
    const target = keep ? to : from;
    const rest = target > from
      ? tops[target] + heights[target] - heights[from] - tops[from]
      : tops[target] - tops[from];
    row.style.transition = `transform ${SETTLE_MS}ms ease`;
    row.style.transform = `translateY(${rest}px)`;
    if (!keep) for (const other of rows) if (other !== row) other.style.transform = "";
    const names = rows.map((item) => item.dataset.reorder);
    drag = null;
    // Swallow the click that ends the drag, or letting go would also open the ticker.
    const swallow = (event) => {
      event.preventDefault();
      event.stopPropagation();
    };
    window.addEventListener("click", swallow, { capture: true, once: true });
    window.setTimeout(() => window.removeEventListener("click", swallow, { capture: true }), 0);
    window.setTimeout(() => {
      clear(rows);
      if (target !== from) latest.current.onOrder(moved(names, from, target));
    }, SETTLE_MS);
  };

  const onDown = (event) => {
    const row = event.target.closest("[data-reorder]");
    if (!row || event.button !== 0 || press || list.classList.contains("reordering")) return;
    press = { row, id: event.pointerId, startY: event.clientY, y: event.clientY, touch: event.pointerType === "touch" };
    if (press.touch) press.hold = window.setTimeout(begin, HOLD_MS);
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onCancel);
    window.addEventListener("keydown", onEscape);
  };
  const onMove = (event) => {
    if (event.pointerId !== press?.id) return;
    press.y = event.clientY;
    if (drag || Math.abs(press.y - press.startY) < DRAG_PIXELS) return;
    if (press.touch) release();
    else begin();
  };
  const release = () => {
    window.clearTimeout(press?.hold);
    press = null;
    window.removeEventListener("pointermove", onMove);
    window.removeEventListener("pointerup", onUp);
    window.removeEventListener("pointercancel", onCancel);
    window.removeEventListener("keydown", onEscape);
  };
  const end = (keep) => {
    if (drag) finish(keep);
    release();
  };
  const onUp = (event) => event.pointerId === press?.id && end(true);
  const onCancel = () => end(false);
  const onEscape = (event) => event.key === "Escape" && end(false);

  // Alt with an arrow moves the focused row, for anyone not using a pointer.
  const onKey = (event) => {
    if (!event.altKey || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
    const name = event.target.closest("[data-reorder]")?.dataset.reorder;
    const { ids, onOrder } = latest.current;
    const from = ids.indexOf(name);
    const to = from + (event.key === "ArrowUp" ? -1 : 1);
    if (from < 0 || to < 0 || to >= ids.length) return;
    event.preventDefault();
    onOrder(moved(ids, from, to));
  };
  // Held in place from the start, because a browser decides at the first touch whether a
  // list can stop it from scrolling.
  const onTouchMove = (event) => drag && event.preventDefault();
  const onMenu = (event) => press?.touch && event.preventDefault();

  list.addEventListener("pointerdown", onDown);
  list.addEventListener("keydown", onKey);
  list.addEventListener("touchmove", onTouchMove, { passive: false });
  list.addEventListener("contextmenu", onMenu);
  return () => {
    if (drag) {
      cancelAnimationFrame(drag.frame);
      clear(drag.rows);
      drag = null;
    }
    release();
    list.removeEventListener("pointerdown", onDown);
    list.removeEventListener("keydown", onKey);
    list.removeEventListener("touchmove", onTouchMove);
    list.removeEventListener("contextmenu", onMenu);
  };
}
