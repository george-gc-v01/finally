import type { PricePoint } from "@/core/prices";

interface Props {
  points: PricePoint[] | undefined;
  width?: number;
  height?: number;
  /** Reference line (e.g. previous close) — drawn if within range. */
  baseline?: number | null;
}

/** Hand-rolled inline SVG sparkline (PLAN.md §10). */
export function Sparkline({ points, width = 84, height = 22, baseline }: Props) {
  const pts = (points ?? []).slice(-120);
  if (pts.length < 2) {
    return (
      <svg width={width} height={height} aria-hidden data-points={pts.length} className="block">
        <line x1={0} x2={width} y1={height / 2} y2={height / 2} stroke="#2a323d" strokeDasharray="2 3" />
      </svg>
    );
  }
  let min = Infinity;
  let max = -Infinity;
  for (const p of pts) {
    if (p.price < min) min = p.price;
    if (p.price > max) max = p.price;
  }
  const span = max - min || Math.abs(max) * 0.001 || 1;
  const pad = 2;
  const x = (i: number) => (i / (pts.length - 1)) * width;
  const y = (v: number) => pad + (1 - (v - min) / span) * (height - pad * 2);
  const d = pts.map((p, i) => `${i === 0 ? "M" : "L"}${x(i).toFixed(1)},${y(p.price).toFixed(1)}`).join("");
  const up = pts[pts.length - 1].price >= pts[0].price;
  const color = up ? "#2fbf71" : "#f0524f";
  const area = `${d}L${width},${height}L0,${height}Z`;
  const showBase = baseline !== null && baseline !== undefined && baseline >= min && baseline <= max;
  return (
    <svg width={width} height={height} aria-hidden data-points={pts.length} className="block overflow-visible">
      {showBase && (
        <line x1={0} x2={width} y1={y(baseline as number)} y2={y(baseline as number)} stroke="#3a434f" strokeDasharray="2 2" strokeWidth={1} />
      )}
      <path d={area} fill={color} opacity={0.08} />
      <path d={d} fill="none" stroke={color} strokeWidth={1.25} strokeLinejoin="round" strokeLinecap="round" />
    </svg>
  );
}
