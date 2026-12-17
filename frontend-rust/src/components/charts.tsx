// Small SVG charts: grouped columns and lines, with hover tooltips and a table view.
// Specs (dataviz): ≤24px columns with a 4px rounded data end, 2px gap between adjacent bars,
// 2px lines, ≥8px hover markers with a surface ring, hairline grid, one y-axis, legend for ≥2
// series, text in text colours only.
import { useLayoutEffect, useRef, useState, type ReactNode } from "react";

import { MISSING } from "../lib/format";
import {
  columnPath,
  linePath,
  nearestIndex,
  niceRangeTicks,
  niceTicks,
  scaleLinear,
} from "../lib/chart";

export interface ChartSeries {
  id: string;
  label: string;
  /** CSS colour, normally a `var(--series-n)` token. */
  color: string;
  /** Colour for negative values (diverging charts); defaults to `color`. */
  negativeColor?: string;
  values: (number | null)[];
}

function useWidth<T extends HTMLElement>(): [React.RefObject<T | null>, number] {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    setWidth(el.clientWidth);
    const observer = new ResizeObserver((entries) => {
      setWidth(Math.floor(entries[0].contentRect.width));
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

function Legend({ series }: { series: ChartSeries[] }) {
  if (series.length < 2) return null;
  return (
    <ul className="legend">
      {series.map((s) => (
        <li key={s.id}>
          <span className="legend__swatch" style={{ background: s.color }} aria-hidden="true" />
          {s.label}
        </li>
      ))}
    </ul>
  );
}

/** Frame with title, legend, and a toggle to the table view (identity never by colour alone). */
export function ChartFrame({
  title,
  subtitle,
  series,
  labels,
  formatValue,
  children,
  actions,
}: {
  title: string;
  subtitle?: string;
  series: ChartSeries[];
  labels: string[];
  formatValue: (v: number) => string;
  children: ReactNode;
  actions?: ReactNode;
}) {
  const [table, setTable] = useState(false);
  return (
    <figure className="chart card">
      <figcaption className="chart__head">
        <div>
          <div className="chart__title">{title}</div>
          {subtitle && <div className="chart__subtitle">{subtitle}</div>}
        </div>
        <div className="chart__actions">
          {actions}
          <button type="button" className="button button--small" onClick={() => setTable(!table)}>
            {table ? "Biểu đồ" : "Bảng"}
          </button>
        </div>
      </figcaption>
      <Legend series={series} />
      {table ? (
        <div className="table-wrap">
          <table className="table table--compact">
            <thead>
              <tr>
                <th />
                {series.map((s) => (
                  <th key={s.id} className="num">
                    {s.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {labels.map((label, i) => (
                <tr key={label + i}>
                  <th scope="row">{label}</th>
                  {series.map((s) => {
                    const v = s.values[i];
                    return (
                      <td key={s.id} className={v == null ? "num missing" : "num"}>
                        {v == null ? MISSING : formatValue(v)}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        children
      )}
    </figure>
  );
}

const M = { top: 12, right: 12, bottom: 26, left: 64 };

function Tooltip({
  x,
  width,
  title,
  rows,
}: {
  x: number;
  width: number;
  title: string;
  rows: { label: string; color: string; value: string | null }[];
}) {
  const flip = x > width * 0.6;
  return (
    <div
      className="tooltip"
      style={flip ? { right: width - x + 12, top: 8 } : { left: x + 12, top: 8 }}
      role="status"
    >
      <div className="tooltip__title">{title}</div>
      {rows.map((row) => (
        <div key={row.label} className="tooltip__row">
          <span className="legend__swatch" style={{ background: row.color }} aria-hidden="true" />
          <span>{row.label}</span>
          <strong className={row.value === null ? "missing" : undefined}>{row.value ?? MISSING}</strong>
        </div>
      ))}
    </div>
  );
}

function YAxis({
  ticks,
  y,
  width,
  format,
}: {
  ticks: number[];
  y: (v: number) => number;
  width: number;
  format: (v: number) => string;
}) {
  return (
    <g>
      {ticks.map((t) => (
        <g key={t}>
          <line
            className={t === 0 ? "chart__baseline" : "chart__grid"}
            x1={M.left}
            x2={width - M.right}
            y1={y(t)}
            y2={y(t)}
          />
          <text className="chart__tick" x={M.left - 8} y={y(t)} dy="0.32em" textAnchor="end">
            {format(t)}
          </text>
        </g>
      ))}
    </g>
  );
}

function labelStride(count: number, innerWidth: number, minSpacing: number): number {
  return Math.max(1, Math.ceil((count * minSpacing) / Math.max(innerWidth, 1)));
}

/** Grouped columns per category (periods). Negative values grow downward from the baseline. */
export function ColumnChart({
  categories,
  series,
  formatValue,
  formatTick = formatValue,
  height = 220,
  ariaLabel,
  onSelect,
}: {
  categories: string[];
  series: ChartSeries[];
  formatValue: (v: number) => string;
  formatTick?: (v: number) => string;
  height?: number;
  ariaLabel: string;
  onSelect?: (seriesIndex: number, categoryIndex: number) => void;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const values = series.flatMap((s) => s.values.filter((v): v is number => v != null));
  const ticks = niceTicks(Math.min(0, ...values), Math.max(0, ...values));
  const y = scaleLinear([ticks[0], ticks[ticks.length - 1]], [height - M.bottom, M.top]);
  const innerWidth = Math.max(width - M.left - M.right, 0);
  const band = categories.length ? innerWidth / categories.length : 0;
  const k = Math.max(series.length, 1);
  const barWidth = Math.max(2, Math.min(24, (band * 0.7 - 2 * (k - 1)) / k));
  const groupWidth = barWidth * k + 2 * (k - 1);
  const stride = labelStride(categories.length, innerWidth, 56);

  return (
    <div className="chart__plot" ref={ref} onMouseLeave={() => setHover(null)}>
      {width > 0 && (
        <svg width={width} height={height} role="img" aria-label={ariaLabel}>
          <YAxis ticks={ticks} y={y} width={width} format={formatTick} />
          {categories.map((category, i) => {
            const groupX = M.left + band * i + (band - groupWidth) / 2;
            return (
              <g key={category + i}>
                {series.map((s, j) => {
                  const v = s.values[i];
                  if (v == null) return null;
                  const color = v < 0 && s.negativeColor ? s.negativeColor : s.color;
                  return (
                    <path
                      key={s.id}
                      d={columnPath(groupX + j * (barWidth + 2), barWidth, y(0), y(v))}
                      fill={color}
                      className={onSelect ? "chart__mark chart__mark--clickable" : "chart__mark"}
                      onClick={onSelect ? () => onSelect(j, i) : undefined}
                    />
                  );
                })}
                {i % stride === 0 && (
                  <text
                    className="chart__tick"
                    x={M.left + band * i + band / 2}
                    y={height - 8}
                    textAnchor="middle"
                  >
                    {category}
                  </text>
                )}
                <rect
                  className="chart__hit"
                  x={M.left + band * i}
                  y={M.top}
                  width={band}
                  height={height - M.top - M.bottom}
                  onMouseEnter={() => setHover(i)}
                  onClick={onSelect && series.length === 1 ? () => onSelect(0, i) : undefined}
                />
              </g>
            );
          })}
        </svg>
      )}
      {hover !== null && width > 0 && (
        <Tooltip
          x={M.left + band * hover + band / 2}
          width={width}
          title={categories[hover]}
          rows={series.map((s) => {
            const v = s.values[hover];
            return {
              label: s.label,
              color: v != null && v < 0 && s.negativeColor ? s.negativeColor : s.color,
              value: v == null ? null : formatValue(v),
            };
          })}
        />
      )}
    </div>
  );
}

/** Lines over evenly spaced labels (dates or periods) with a crosshair tooltip. */
export function LineChart({
  labels,
  series,
  formatValue,
  formatTick = formatValue,
  height = 220,
  ariaLabel,
  area = false,
  includeZero = true,
}: {
  labels: string[];
  series: ChartSeries[];
  formatValue: (v: number) => string;
  formatTick?: (v: number) => string;
  height?: number;
  ariaLabel: string;
  area?: boolean;
  includeZero?: boolean;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const values = series.flatMap((s) => s.values.filter((v): v is number => v != null));
  const lo = values.length ? Math.min(...values) : 0;
  const hi = values.length ? Math.max(...values) : 1;
  const ticks = includeZero ? niceTicks(lo, hi) : niceRangeTicks(lo, hi);
  const y = scaleLinear([ticks[0], ticks[ticks.length - 1]], [height - M.bottom, M.top]);
  const right = series.length <= 2 ? 72 : M.right; // room for end labels
  const innerWidth = Math.max(width - M.left - right, 0);
  const step = labels.length > 1 ? innerWidth / (labels.length - 1) : 0;
  const xAt = (i: number) => (labels.length > 1 ? M.left + step * i : M.left + innerWidth / 2);
  const stride = labelStride(labels.length, innerWidth, 84);
  const baseY = y(Math.max(ticks[0], Math.min(0, ticks[ticks.length - 1])));

  function onMove(e: React.MouseEvent<SVGRectElement>) {
    const box = e.currentTarget.getBoundingClientRect();
    setHover(nearestIndex(e.clientX - box.left + M.left, M.left, step || 1, labels.length));
  }

  return (
    <div className="chart__plot" ref={ref} onMouseLeave={() => setHover(null)}>
      {width > 0 && (
        <svg width={width} height={height} role="img" aria-label={ariaLabel}>
          <YAxis ticks={ticks} y={y} width={width - right + M.right} format={formatTick} />
          {labels.map((label, i) =>
            i % stride === 0 ? (
              <text key={label + i} className="chart__tick" x={xAt(i)} y={height - 8} textAnchor="middle">
                {label}
              </text>
            ) : null,
          )}
          {series.map((s) => {
            const points = s.values.map((v, i) => (v == null ? null : { x: xAt(i), y: y(v) }));
            const d = linePath(points);
            const defined = points.filter((p): p is { x: number; y: number } => p !== null);
            const last = [...s.values].reverse().find((v) => v != null);
            const lastPoint = defined[defined.length - 1];
            return (
              <g key={s.id}>
                {area && series.length === 1 && defined.length > 1 && (
                  <path
                    d={`${d}L${lastPoint.x},${baseY}L${defined[0].x},${baseY}Z`}
                    fill={s.color}
                    opacity={0.1}
                  />
                )}
                <path d={d} fill="none" stroke={s.color} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
                {/* a value with no neighbour has no segment: mark it so it stays visible */}
                {points.map((p, i) =>
                  p && !points[i - 1] && !points[i + 1] ? (
                    <circle key={i} cx={p.x} cy={p.y} r={4} fill={s.color} className="chart__marker" />
                  ) : null,
                )}
                {series.length <= 2 && lastPoint && last != null && (
                  <text className="chart__endlabel" x={lastPoint.x + 8} y={lastPoint.y} dy="0.32em">
                    {formatValue(last)}
                  </text>
                )}
              </g>
            );
          })}
          {hover !== null && (
            <g>
              <line className="chart__crosshair" x1={xAt(hover)} x2={xAt(hover)} y1={M.top} y2={height - M.bottom} />
              {series.map((s) => {
                const v = s.values[hover];
                return v == null ? null : (
                  <circle key={s.id} cx={xAt(hover)} cy={y(v)} r={4} fill={s.color} className="chart__marker" />
                );
              })}
            </g>
          )}
          <rect
            className="chart__hit"
            x={M.left}
            y={M.top}
            width={innerWidth}
            height={height - M.top - M.bottom}
            onMouseMove={onMove}
          />
        </svg>
      )}
      {hover !== null && width > 0 && (
        <Tooltip
          x={xAt(hover)}
          width={width}
          title={labels[hover]}
          rows={series.map((s) => {
            const v = s.values[hover];
            return { label: s.label, color: s.color, value: v == null ? null : formatValue(v) };
          })}
        />
      )}
    </div>
  );
}
