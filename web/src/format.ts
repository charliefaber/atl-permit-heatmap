const nf0 = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const nf1 = new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 });

export function num(v: number | null | undefined, digits = 0): string {
  if (v == null || !Number.isFinite(v)) return "–";
  return digits ? nf1.format(v) : nf0.format(v);
}

export function money(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return "–";
  const a = Math.abs(v);
  if (a >= 1e9) return `$${trim(v / 1e9)}B`;
  if (a >= 1e6) return `$${trim(v / 1e6)}M`;
  if (a >= 1e3) return `$${trim(v / 1e3)}K`;
  return `$${nf0.format(v)}`;
}

function trim(x: number): string {
  return x >= 100 ? nf0.format(x) : x >= 10 ? x.toFixed(0) : x.toFixed(1).replace(/\.0$/, "");
}

export function ratio(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return "–";
  return `${v >= 10 ? v.toFixed(0) : v.toFixed(2).replace(/0$/, "")}×`;
}

export function pct(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return "–";
  return `${Math.round(v * 100)}%`;
}

export const CATEGORY_LABEL: Record<string, string> = {
  NEW_CONSTRUCTION: "New construction",
  DEMOLITION: "Demolition",
  MAJOR_RENOVATION: "Major renovation",
  ADDITION: "Addition",
  TRADE: "Trade (electrical, plumbing, HVAC)",
  OTHER: "Other",
};

export const CATEGORY_SHORT: Record<string, string> = {
  NEW_CONSTRUCTION: "New",
  DEMOLITION: "Demolition",
  MAJOR_RENOVATION: "Renovation",
  ADDITION: "Addition",
  TRADE: "Trade",
  OTHER: "Other",
};

export function quarterLabel(q: string): string {
  return `${q.slice(0, 4)} Q${q.slice(5)}`;
}

const ESC: Record<string, string> = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

export function esc(s: string | null | undefined): string {
  return (s ?? "").replace(/[&<>"']/g, (c) => ESC[c]);
}
