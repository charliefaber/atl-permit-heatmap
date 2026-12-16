/**
 * Color scales. Sequential = viridis (yellow -> purple on a light map, purple -> yellow on a dark
 * map), so "near zero" always recedes toward the basemap. Diverging = orange (below the
 * long-run average) <-> gray (about average) <-> blue (above), centered on 1.0x. No red.
 */
import { money, num } from "./format";

export type Theme = "light" | "dark";
export type RGBA = [number, number, number, number];

// 7 viridis steps (multi-hue, perceptually ordered, colorblind-safe, no red). Hue and lightness
// both change from step to step. Low values take the end closest to the basemap: yellow on the
// light map, deep purple on the dark one.
const VIRIDIS = ["#fde725", "#90d743", "#35b779", "#21918c", "#31688e", "#443983", "#440154"];
const SEQ: Record<Theme, string[]> = {
  light: VIRIDIS,
  dark: [...VIRIDIS].reverse(),
};
const DIV: Record<Theme, string[]> = {
  light: ["#c4501a", "#f7a77d", "#d4d4d4", "#84b9f3", "#1b64be"],
  dark: ["#f7a77d", "#b8521f", "#4d4d4d", "#1b64be", "#84b9f3"],
};
const NEW_ACTIVITY: Record<Theme, string> = { light: "#6a4ce2", dark: "#9887ef" };
export const CHANGE_BREAKS = [0.5, 0.8, 1.25, 2];

/** Categorical slots in fixed order (validated default palette). */
export const CATEGORY_COLORS: Record<Theme, Record<string, string>> = {
  light: {
    NEW_CONSTRUCTION: "#257de0", DEMOLITION: "#f47230", MAJOR_RENOVATION: "#00b894",
    ADDITION: "#f2a600", TRADE: "#ee7fac", OTHER: "#008a17",
  },
  dark: {
    NEW_CONSTRUCTION: "#338ced", DEMOLITION: "#e76624", MAJOR_RENOVATION: "#00a888",
    ADDITION: "#d28e05", TRADE: "#e24d8b", OTHER: "#0aac23",
  },
};

export function hexToRgba(hex: string, a = 255): RGBA {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255, a];
}

export interface LegendItem {
  color: string;
  label: string;
  hatch?: boolean;
}

export interface Scale {
  kind: "sequential" | "diverging";
  breaks: number[]; // ascending thresholds; bin i = values < breaks[i]
  colors: string[];
  legend: LegendItem[];
  newColor: string;
  colorOf(value: number | null, label: number): string | null;
}

function binIndex(v: number, breaks: number[]): number {
  let i = 0;
  while (i < breaks.length && v >= breaks[i]) i++;
  return i;
}

export function changeScale(theme: Theme): Scale {
  const colors = DIV[theme];
  const legend: LegendItem[] = [
    { color: colors[0], label: "Under 0.5× (well below average)" },
    { color: colors[1], label: "0.5–0.8×" },
    { color: colors[2], label: "0.8–1.25× (about average)" },
    { color: colors[3], label: "1.25–2×" },
    { color: colors[4], label: "Over 2× (well above average)" },
    { color: NEW_ACTIVITY[theme], label: "New activity (little history)" },
  ];
  return {
    kind: "diverging",
    breaks: CHANGE_BREAKS,
    colors,
    legend,
    newColor: NEW_ACTIVITY[theme],
    colorOf(v, label) {
      if (label === 1) return NEW_ACTIVITY[theme];
      if (label !== 0 || v == null) return null;
      return colors[binIndex(v, CHANGE_BREAKS)];
    },
  };
}

function quantile(sorted: number[], p: number): number {
  const i = (sorted.length - 1) * p;
  const lo = Math.floor(i);
  const hi = Math.ceil(i);
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (i - lo);
}

const NICE = [1, 1.5, 2, 3, 5, 7.5];

/** Nearest "nice" number on a log scale: 1, 1.5, 2, 3, 5, 7.5 x 10^k. */
export function niceLog(v: number): number {
  if (v <= 0) return 0;
  const k = Math.floor(Math.log10(v));
  let best = 0;
  let bestD = Infinity;
  for (const e of [k - 1, k, k + 1]) {
    for (const m of NICE) {
      const c = m * 10 ** e;
      const d = Math.abs(Math.log10(c) - Math.log10(v));
      if (d < bestD) {
        bestD = d;
        best = c;
      }
    }
  }
  return best;
}

/** Quantile breaks (one fewer than the number of colors) over the positive values. */
export function quantileBreaks(values: number[], n = SEQ.light.length): number[] {
  const pos = values.filter((v) => v > 0).sort((a, b) => a - b);
  if (!pos.length) return [];
  return Array.from({ length: n - 1 }, (_, k) => quantile(pos, (k + 1) / n));
}

/**
 * Sequential bins from raw quantile breaks (pooled over all quarters by the export, or computed
 * here). Money snaps to log-scale "nice" values ($1M–$2.5M); counts to whole numbers.
 */
export function sequentialScale(rawBreaks: number[], theme: Theme, kind: "money" | "int" | "float", minValue = 1): Scale {
  const colors = SEQ[theme];
  let breaks: number[] = [];
  {
    for (const raw of rawBreaks) {
      let b = raw;
      if (kind === "money") b = niceLog(b);
      else if (kind === "int") b = Math.ceil(b) + (Number.isInteger(b) ? 1 : 0);
      else b = Number(b.toPrecision(2));
      if (b > 0 && (!breaks.length || b > breaks[breaks.length - 1])) breaks.push(b);
    }
  }
  const used = colors.slice(colors.length - (breaks.length + 1));
  const fmt = (v: number) => (kind === "money" ? money(v) : kind === "int" ? num(v) : num(v, 1));
  const legend: LegendItem[] = used.map((color, i) => {
    const lo = i === 0 ? null : breaks[i - 1];
    const hi = i < breaks.length ? breaks[i] : null;
    let label: string;
    if (kind === "int") {
      const a = lo ?? minValue;
      const b = hi != null ? hi - 1 : null;
      label = b == null ? `${fmt(a)}+` : a === b ? fmt(a) : `${fmt(a)}–${fmt(b)}`;
    } else {
      label = lo == null ? `Under ${fmt(hi ?? 0)}` : hi == null ? `${fmt(lo)}+` : `${fmt(lo)}–${fmt(hi)}`;
    }
    return { color, label };
  });
  return {
    kind: "sequential",
    breaks,
    colors: used,
    legend,
    newColor: NEW_ACTIVITY[theme],
    colorOf(v) {
      if (v == null || !(v > 0)) return null;
      return used[binIndex(v, breaks)];
    },
  };
}
