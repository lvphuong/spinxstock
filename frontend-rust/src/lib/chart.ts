// Pure helpers for the SVG charts (kept separate so they can be unit-tested).

/** "Nice" axis ticks covering [min, max], always including 0 when the range crosses it. */
export function niceTicks(min: number, max: number, target = 5): number[] {
  if (!Number.isFinite(min) || !Number.isFinite(max)) return [0];
  let lo = Math.min(min, 0);
  let hi = Math.max(max, 0);
  if (lo === hi) hi = lo + 1;
  const rawStep = (hi - lo) / Math.max(target - 1, 1);
  const magnitude = 10 ** Math.floor(Math.log10(rawStep));
  const residual = rawStep / magnitude;
  const step = (residual > 5 ? 10 : residual > 2 ? 5 : residual > 1 ? 2 : 1) * magnitude;
  lo = Math.floor(lo / step) * step;
  hi = Math.ceil(hi / step) * step;
  const ticks: number[] = [];
  for (let v = lo; v <= hi + step / 2; v += step) ticks.push(Math.abs(v) < step / 1e6 ? 0 : v);
  return ticks;
}

/** Ticks for a value range that need not include 0 (prices). */
export function niceRangeTicks(min: number, max: number, target = 5): number[] {
  if (!Number.isFinite(min) || !Number.isFinite(max)) return [0];
  if (min === max) return [min];
  const rawStep = (max - min) / Math.max(target - 1, 1);
  const magnitude = 10 ** Math.floor(Math.log10(rawStep));
  const residual = rawStep / magnitude;
  const step = (residual > 5 ? 10 : residual > 2 ? 5 : residual > 1 ? 2 : 1) * magnitude;
  const lo = Math.floor(min / step) * step;
  const hi = Math.ceil(max / step) * step;
  const ticks: number[] = [];
  for (let v = lo; v <= hi + step / 2; v += step) ticks.push(v);
  return ticks;
}

/** Linear scale. */
export function scaleLinear(domain: [number, number], range: [number, number]) {
  const [d0, d1] = domain;
  const [r0, r1] = range;
  const span = d1 - d0 || 1;
  return (v: number) => r0 + ((v - d0) / span) * (r1 - r0);
}

/** Path of a column with a 4px rounded data end and a square end at the baseline. */
export function columnPath(x: number, width: number, yBase: number, yValue: number, radius = 4): string {
  const height = Math.abs(yBase - yValue);
  const r = Math.min(radius, width / 2, height);
  if (height < 0.5) return "";
  if (yValue <= yBase) {
    // grows upward: rounded top
    return [
      `M${x},${yBase}`,
      `V${yValue + r}`,
      `Q${x},${yValue} ${x + r},${yValue}`,
      `H${x + width - r}`,
      `Q${x + width},${yValue} ${x + width},${yValue + r}`,
      `V${yBase}`,
      "Z",
    ].join("");
  }
  // grows downward (negative value): rounded bottom
  return [
    `M${x},${yBase}`,
    `V${yValue - r}`,
    `Q${x},${yValue} ${x + r},${yValue}`,
    `H${x + width - r}`,
    `Q${x + width},${yValue} ${x + width},${yValue - r}`,
    `V${yBase}`,
    "Z",
  ].join("");
}

/** Line path that breaks at missing values. */
export function linePath(points: ({ x: number; y: number } | null)[]): string {
  let d = "";
  let pen = false;
  for (const p of points) {
    if (!p) {
      pen = false;
      continue;
    }
    d += `${pen ? "L" : "M"}${p.x.toFixed(1)},${p.y.toFixed(1)}`;
    pen = true;
  }
  return d;
}

/** Index of the nearest category to pixel `x` for evenly spaced points. */
export function nearestIndex(x: number, left: number, step: number, count: number): number {
  if (count <= 0) return -1;
  const i = Math.round((x - left) / step);
  return Math.max(0, Math.min(count - 1, i));
}
