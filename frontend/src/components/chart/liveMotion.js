// Motion between one price and the next. Drawing only: nothing here is ever read back.
//
// A feed delivers prices in steps. Drawn as they land the candle twitches, so the newest
// one glides to each new price over a few frames, the price axis eases to a new range
// instead of jumping, and the chart slides when a candle is added. The header always says
// the real price at once.

//: How long the newest candle takes to reach a new price, in milliseconds. Shorter than the
//: gap between most trades, so it has arrived before the next one lands.
export const GLIDE_MS = 160;

//: How fast the axis closes on a new range: the time to cover about two thirds of the way.
const RANGE_MS = 70;

//: Share of the range an axis may be out before it is called arrived.
const RANGE_CLOSE = 0.002;

//: How long the chart takes to slide over for a new candle. The library's own slide takes a
//: second, so on one second candles each would still be going when the next began.
const SLIDE_MS = 260;

//: Bars the chart may sit from where it was last put before it was the reader who moved it.
const MOVED = 0.02;

const ease = (t) => 1 - (1 - t) ** 3;
const between = (from, to, t) => from + (to - from) * t;

/** The candle part way from what is drawn to what it should be. Always a valid candle. */
export function glide(from, to, t) {
  if (t >= 1) return to;
  const part = ease(Math.max(0, t));
  const close = between(from.close, to.close, part);
  return {
    ...to,
    close,
    high: Math.max(between(from.high, to.high, part), close, to.open),
    low: Math.min(between(from.low, to.low, part), close, to.open),
  };
}

/** One step of the axis towards the range it should have. */
export function approach(held, target, elapsed) {
  const size = target.maxValue - target.minValue;
  const part = 1 - Math.exp(-elapsed / RANGE_MS);
  const next = {
    minValue: between(held.minValue, target.minValue, part),
    maxValue: between(held.maxValue, target.maxValue, part),
  };
  const off = Math.max(
    Math.abs(next.minValue - target.minValue),
    Math.abs(next.maxValue - target.maxValue),
  );
  return off <= size * RANGE_CLOSE ? { ...target } : next;
}

const same = (a, b) => a.minValue === b.minValue && a.maxValue === b.maxValue;

const still = () =>
  typeof window === "undefined" ||
  window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

/** Owns the newest candle and the price axis of one chart. */
export class LiveMotion {
  constructor(chart, candle, area) {
    this.chart = chart;
    this.candle = candle;
    this.area = area;
    this.shown = null;
    this.from = null;
    this.to = null;
    this.began = 0;
    this.frame = null;
    this.held = null;
    this.target = null;
    this.stepped = 0;
    this.slide = null;
    this.rest = null;
    this.still = still();
    this.tick = this.tick.bind(this);
    const provider = (original) => this.scale(original());
    candle.applyOptions({ autoscaleInfoProvider: provider });
    area.applyOptions({ autoscaleInfoProvider: provider });
  }

  /** The whole series was just replaced: nothing to move from. */
  snap(last) {
    this.reset(last);
    this.held = null;
    this.slide = null;
    this.stop();
  }

  /** The series was replaced to fit in a candle that came late. The view is the same one. */
  reset(last) {
    this.shown = last || null;
    this.from = null;
    this.to = null;
  }

  /** The newest candle changed, or a new one opened. */
  move(bar) {
    if (this.still || document.hidden || !this.shown) {
      this.draw(bar);
      this.from = null;
      this.to = null;
      return;
    }
    if (bar.time !== this.shown.time) {
      // The finished candle first, exactly as it ended: it can never be drawn again.
      if (this.to && this.to.time === this.shown.time) this.draw(this.to);
      this.draw({ ...bar, high: bar.open, low: bar.open, close: bar.open });
    }
    this.from = this.shown;
    this.to = bar;
    this.began = performance.now();
    this.start();
  }

  /**
   * Whether the reader is at the live edge, asked before a candle is added. Remembers the
   * gap they left on the right, which part way through a slide is where it was headed.
   */
  atEdge() {
    const position = this.chart.timeScale().scrollPosition();
    if (!this.slide || Math.abs(position - this.slide.at) > MOVED) {
      this.slide = null;
      this.rest = position;
    }
    return this.rest >= 0;
  }

  /** Slide along by what was added, back to that gap. */
  follow() {
    const from = this.chart.timeScale().scrollPosition();
    if (this.still || document.hidden) {
      this.slide = null;
      this.chart.timeScale().scrollToPosition(this.rest, false);
      return;
    }
    this.slide = { from, at: from, began: performance.now() };
    this.start();
  }

  slideOn(now) {
    const scale = this.chart.timeScale();
    // Dragged or zoomed part way: the reader has it now.
    if (Math.abs(scale.scrollPosition() - this.slide.at) > MOVED) {
      this.slide = null;
      return;
    }
    const t = Math.min(1, (now - this.slide.began) / SLIDE_MS);
    this.slide.at = between(this.slide.from, this.rest, ease(t));
    scale.scrollToPosition(this.slide.at, false);
    if (t === 1) this.slide = null;
  }

  scale(info) {
    if (!info?.priceRange || this.still) return info;
    this.target = info.priceRange;
    if (!this.held) this.held = { ...info.priceRange };
    if (same(this.held, this.target)) return info;
    this.start();
    return { ...info, priceRange: { ...this.held } };
  }

  start() {
    if (this.frame === null) {
      this.stepped = performance.now();
      this.frame = requestAnimationFrame(this.tick);
    }
  }

  stop() {
    if (this.frame !== null) cancelAnimationFrame(this.frame);
    this.frame = null;
  }

  tick() {
    this.frame = null;
    const now = performance.now();
    const elapsed = now - this.stepped;
    this.stepped = now;
    if (this.slide) this.slideOn(now);
    if (this.held && this.target && !same(this.held, this.target)) {
      this.held = approach(this.held, this.target, elapsed);
    }
    if (this.to) {
      const t = (now - this.began) / GLIDE_MS;
      this.draw(glide(this.from, this.to, t));
      if (t >= 1) {
        this.from = null;
        this.to = null;
      }
    } else if (this.shown) {
      // Drawing the same candle again is what makes the library ask for its range.
      this.draw(this.shown);
    }
    if (this.to || this.slide || (this.held && this.target && !same(this.held, this.target))) this.start();
  }

  draw(bar) {
    this.shown = bar;
    const { time, open, high, low, close } = bar;
    this.candle.update({ time, open, high, low, close });
    this.area.update({ time, value: close });
  }

  destroy() {
    this.stop();
    this.chart = null;
  }
}
