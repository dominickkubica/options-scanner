// Two soft fills the chart library does not draw itself: the space between a pair of
// bands, and a level zone across a pane. Both sit under every line and candle.

class Fill {
  constructor() {
    this.colour = "transparent";
    const view = {
      zOrder: () => "bottom",
      renderer: () => ({
        draw: (target) =>
          target.useBitmapCoordinateSpace((scope) => {
            if (!this.chart) return;
            scope.context.save();
            scope.context.scale(scope.horizontalPixelRatio, scope.verticalPixelRatio);
            scope.context.fillStyle = this.colour;
            this.paint(scope.context, scope.mediaSize);
            scope.context.restore();
          }),
      }),
    };
    this.views = [view];
  }

  attached({ chart, series, requestUpdate }) {
    this.chart = chart;
    this.series = series;
    this.requestUpdate = requestUpdate;
  }

  detached() {
    this.chart = null;
    this.series = null;
    this.requestUpdate = null;
  }

  updateAllViews() {}

  paneViews() {
    return this.views;
  }
}

/** Fills between two lines. `rows` are `{ time, upper, lower }`. */
export class BandFill extends Fill {
  rows = [];

  set(rows, colour) {
    this.rows = rows;
    this.colour = colour;
    this.requestUpdate?.();
  }

  paint(context, { width }) {
    const scale = this.chart.timeScale();
    const points = [];
    for (const row of this.rows) {
      const x = scale.timeToCoordinate(row.time);
      // One screen of slack either side keeps the edges joined without walking years of
      // bars that are nowhere near the view.
      if (x === null || x < -width || x > 2 * width) continue;
      const upper = this.series.priceToCoordinate(row.upper);
      const lower = this.series.priceToCoordinate(row.lower);
      if (upper !== null && lower !== null) points.push({ x, upper, lower });
    }
    if (points.length < 2) return;
    context.beginPath();
    context.moveTo(points[0].x, points[0].upper);
    for (const point of points) context.lineTo(point.x, point.upper);
    for (const point of points.reverse()) context.lineTo(point.x, point.lower);
    context.closePath();
    context.fill();
  }
}

/** Fills the whole width between two values: an oscillator's middle ground. */
export class ZoneFill extends Fill {
  constructor(low, high, colour) {
    super();
    this.low = low;
    this.high = high;
    this.colour = colour;
  }

  paint(context, { width }) {
    const top = this.series.priceToCoordinate(this.high);
    const bottom = this.series.priceToCoordinate(this.low);
    if (top !== null && bottom !== null) context.fillRect(0, top, width, bottom - top);
  }
}
