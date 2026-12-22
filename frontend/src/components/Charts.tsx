// Hand-rolled SVG charts: Sparkline, LineChart (with axis), Gauge, Bar.
import { useId } from "react";

export const levelColor = (pct: number) => (pct >= 90 ? "var(--red)" : pct >= 70 ? "var(--amber)" : "var(--cyan)");

function path(values: number[], w: number, h: number, max: number, pad = 2): { line: string; area: string } {
  if (values.length === 0) return { line: "", area: "" };
  const n = Math.max(values.length - 1, 1);
  const pts = values.map((v, i) => [(i / n) * w, h - pad - (Math.min(v, max) / max) * (h - pad * 2)] as const);
  const line = pts.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  return { line, area: `${line} L${w},${h} L0,${h} Z` };
}

export function Sparkline({ values, color = "var(--cyan)", height = 36, max = 100, label }: { values: number[]; color?: string; height?: number; max?: number; label: string }) {
  const id = useId();
  const w = 200;
  const { line, area } = path(values, w, height, max);
  return (
    <svg className="sparkline" viewBox={`0 0 ${w} ${height}`} preserveAspectRatio="none" style={{ height }} role="img" aria-label={label}>
      <defs>
        <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor={color} stopOpacity="0.32" />
          <stop offset="1" stopColor={color} stopOpacity="0" />
        </linearGradient>
      </defs>
      {values.length > 1 && (
        <>
          <path d={area} fill={`url(#${id})`} />
          <path d={line} fill="none" stroke={color} strokeWidth="1.6" vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
        </>
      )}
    </svg>
  );
}

export function LineChart({ values, color = "var(--cyan)", height = 150, label, span }: { values: number[]; color?: string; height?: number; label: string; span?: string }) {
  const id = useId();
  const w = 600;
  const { line, area } = path(values, w, height, 100, 4);
  const last = values.length ? values[values.length - 1] : null;
  return (
    <div className="linechart" style={{ height }}>
      <div className="linechart-axis num" aria-hidden="true">
        <span>100</span>
        <span>50</span>
        <span>0</span>
      </div>
      <svg viewBox={`0 0 ${w} ${height}`} preserveAspectRatio="none" role="img" aria-label={`${label}${last !== null ? `, currently ${last.toFixed(1)} percent` : ""}`}>
        <defs>
          <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stopColor={color} stopOpacity="0.3" />
            <stop offset="1" stopColor={color} stopOpacity="0" />
          </linearGradient>
        </defs>
        {[0.25, 0.5, 0.75].map((f) => (
          <line key={f} x1="0" x2={w} y1={height * f} y2={height * f} stroke="var(--line)" strokeWidth="1" vectorEffect="non-scaling-stroke" />
        ))}
        {values.length > 1 && (
          <>
            <path d={area} fill={`url(#${id})`} />
            <path d={line} fill="none" stroke={color} strokeWidth="1.8" vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
          </>
        )}
      </svg>
      {span && <span className="linechart-span dim">{span}</span>}
    </div>
  );
}

export function Gauge({ value, label, sub }: { value: number | null; label: string; sub?: string }) {
  const v = value === null ? 0 : Math.max(0, Math.min(100, value));
  return (
    <div className="gauge">
      <div className="soft">{label}</div>
      <div className="gauge-value">{value === null ? "—" : `${v.toFixed(0)}%`}</div>
      <Bar value={v} />
      {sub && <div className="gauge-sub dim">{sub}</div>}
    </div>
  );
}

export function Bar({ value, color }: { value: number; color?: string }) {
  const v = Math.max(0, Math.min(100, value));
  return (
    <div className="bar" role="img" aria-label={`${v.toFixed(0)} percent`}>
      <span style={{ width: `${v}%`, background: color ?? levelColor(v) }} />
    </div>
  );
}
