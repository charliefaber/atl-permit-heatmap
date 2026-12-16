/**
 * "Build your own" views: SQL over permits_public.parquet in DuckDB-WASM, aggregated to H3
 * in the browser. The engine and the parquet load only when a reader runs a custom view.
 */
import type { AsyncDuckDB, AsyncDuckDBConnection } from "@duckdb/duckdb-wasm";
import type { Manifest } from "./types";

export const DIMENSIONS = ["category", "work_class", "occupancy_class", "use_type", "scope_tags", "neighborhood"] as const;
export type Dimension = (typeof DIMENSIONS)[number];
export const BUILDER_METRICS = ["count", "value_sum", "value_median", "units_added", "teardown"] as const;
export type BuilderMetric = (typeof BUILDER_METRICS)[number];

export interface BuilderState {
  inc: Partial<Record<Dimension, string[]>>; // include only these values
  exc: Partial<Record<Dimension, string[]>>; // exclude these values
  vmin?: number;
  vmax?: number;
  umin?: number;
  y0?: number;
  y1?: number;
  metric: BuilderMetric;
  vf: string; // default | valuation_declared | valuation_calculated | fees_total
}

export const METRIC_LABEL: Record<string, string> = {
  count: "Permits",
  value_sum: "Permit value",
  value_median: "Median project value",
  units_added: "Housing units added",
  teardown: "Teardown → rebuilds",
  weighted: "Weighted activity",
};

export function emptyBuilder(): BuilderState {
  return { inc: {}, exc: {}, metric: "count", vf: "default" };
}

export function encodeBuilder(b: BuilderState): string {
  const json = JSON.stringify(b);
  return btoa(unescape(encodeURIComponent(json))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function decodeBuilder(s: string): BuilderState | null {
  try {
    const b = JSON.parse(decodeURIComponent(escape(atob(s.replace(/-/g, "+").replace(/_/g, "/")))));
    if (!b || typeof b !== "object" || !BUILDER_METRICS.includes(b.metric)) return null;
    return { inc: b.inc ?? {}, exc: b.exc ?? {}, ...b };
  } catch {
    return null;
  }
}

const q = (s: string) => `'${String(s).replace(/'/g, "''")}'`;

export function valueColumn(m: Manifest, vf: string): string {
  const col = m.value_fields[vf] ?? "value_2026usd";
  if (!/^[a-z0-9_]+$/.test(col)) throw new Error("bad value field");
  return col;
}

/** WHERE clause for a builder state. Values are quoted; column names come from a fixed list. */
export function whereClause(b: BuilderState, valueCol: string): string {
  const parts: string[] = [];
  for (const d of DIMENSIONS) {
    const inc = b.inc[d] ?? [];
    const exc = b.exc[d] ?? [];
    if (d === "scope_tags") {
      if (inc.length) parts.push(`list_has_any(scope_tags, [${inc.map(q).join(",")}])`);
      if (exc.length) parts.push(`NOT list_has_any(coalesce(scope_tags, []), [${exc.map(q).join(",")}])`);
      continue;
    }
    if (inc.length) parts.push(`${d} IN (${inc.map(q).join(",")})`);
    if (exc.length) parts.push(`(${d} IS NULL OR ${d} NOT IN (${exc.map(q).join(",")}))`);
  }
  if (b.vmin != null) parts.push(`${valueCol} >= ${Number(b.vmin)}`);
  if (b.vmax != null) parts.push(`${valueCol} <= ${Number(b.vmax)}`);
  if (b.umin != null) parts.push(`coalesce(units_added, 0) >= ${Number(b.umin)}`);
  if (b.y0 != null) parts.push(`year >= ${Number(b.y0)}`);
  if (b.y1 != null) parts.push(`year <= ${Number(b.y1)}`);
  return parts.length ? parts.join(" AND ") : "TRUE";
}

export function builderSql(b: BuilderState, valueCol: string, res: 7 | 8 | 9, period: "quarter" | "month" = "quarter"): string {
  const p = period === "month" ? "strftime(event_date, '%Y-%m')" : "quarter";
  return `SELECT h3_r${res} AS h, ${p} AS quarter,
      count(*)::DOUBLE AS n,
      sum(CASE WHEN ${valueCol} > 0 THEN ${valueCol} END)::DOUBLE AS vs,
      median(CASE WHEN ${valueCol} > 0 THEN ${valueCol} END)::DOUBLE AS vm,
      count(CASE WHEN ${valueCol} > 0 THEN 1 END)::DOUBLE AS nv,
      sum(coalesce(units_added, 0))::DOUBLE AS u,
      sum(CASE WHEN teardown_rebuild THEN 1 ELSE 0 END)::DOUBLE AS td
    FROM permits WHERE ${whereClause(b, valueCol)} AND h3_r${res} IS NOT NULL
    GROUP BY ALL`;
}

export interface ChangeResult {
  change: (number | null)[];
  label: number[];
  base: (number | null)[];
}

/** Same rules as pipeline/score.py series_metrics: trailing-4 mean / long-run mean before the
 * trailing window, skipping partial-coverage quarters; "new activity" under the minimum. */
export function changeSeries(s: (number | null)[], skip: Set<number>, t: number, minPerYear: number): ChangeResult {
  const change: (number | null)[] = [];
  const label: number[] = [];
  const base: (number | null)[] = [];
  for (let i = 0; i < s.length; i++) {
    if (i < t - 1) {
      change.push(null);
      label.push(3);
      base.push(null);
      continue;
    }
    let tr = 0;
    for (let k = i - t + 1; k <= i; k++) tr += s[k] ?? 0;
    tr /= t;
    let sum = 0;
    let cnt = 0;
    for (let j = 0; j < i - (t - 1); j++) {
      if (skip.has(j)) continue;
      sum += s[j] ?? 0;
      cnt++;
    }
    if (cnt < 4) {
      change.push(null);
      label.push(3);
      base.push(null);
      continue;
    }
    const b = sum / cnt;
    base.push(b);
    if (b <= 0 || b * 4 < minPerYear) {
      change.push(null);
      label.push(tr > 0 ? 1 : 2);
    } else {
      change.push(tr / b);
      label.push(0);
    }
  }
  return { change, label, base };
}

export interface CustomLayer {
  metric: BuilderMetric;
  /** res -> h3 -> per-quarter metric values */
  series: Record<7 | 8 | 9, Map<string, (number | null)[]>>;
  coverage: Record<7 | 8 | 9, Map<string, (number | null)[]>>;
  change: Record<7 | 8 | 9, Map<string, ChangeResult>>;
  /** the same metric by month (the map's time steps) */
  seriesM: Record<7 | 8 | 9, Map<string, (number | null)[]>>;
  coverageM: Record<7 | 8 | 9, Map<string, (number | null)[]>>;
  permits: number;
}

let engine: Promise<{ db: AsyncDuckDB; conn: AsyncDuckDBConnection }> | null = null;

async function startEngine(engineBase: URL, parquetUrl: string) {
  const duckdb = await import("@duckdb/duckdb-wasm");
  const bundles = {
    mvp: {
      mainModule: new URL("duckdb-mvp.wasm", engineBase).href,
      mainWorker: new URL("duckdb-browser-mvp.worker.js", engineBase).href,
    },
    eh: {
      mainModule: new URL("duckdb-eh.wasm", engineBase).href,
      mainWorker: new URL("duckdb-browser-eh.worker.js", engineBase).href,
    },
  };
  const bundle = await duckdb.selectBundle(bundles);
  // A same-origin blob worker that imports the engine, so the component also works when its
  // script is served from another origin than the page.
  const workerUrl = URL.createObjectURL(
    new Blob([`importScripts(${JSON.stringify(bundle.mainWorker)});`], { type: "text/javascript" }),
  );
  const db = new duckdb.AsyncDuckDB(new duckdb.VoidLogger(), new Worker(workerUrl));
  await db.instantiate(bundle.mainModule, bundle.pthreadWorker);
  URL.revokeObjectURL(workerUrl);
  await db.registerFileURL("permits_public.parquet", parquetUrl, duckdb.DuckDBDataProtocol.HTTP, false);
  const conn = await db.connect();
  await conn.query(`CREATE VIEW permits AS SELECT * FROM read_parquet('permits_public.parquet')`);
  return { db, conn };
}

export async function runBuilder(
  b: BuilderState,
  m: Manifest,
  engineBase: URL,
  parquetUrl: string,
): Promise<CustomLayer> {
  if (!engine) {
    engine = startEngine(engineBase, parquetUrl);
    engine.catch(() => (engine = null));
  }
  const { conn } = await engine;
  const qs = m.quarters.map((x) => x.q);
  const qi = new Map(qs.map((x, i) => [x, i]));
  const skip = new Set(m.builder.skip_quarters.map((x) => qi.get(x)!));
  const col = valueColumn(m, b.vf);
  const out: CustomLayer = {
    metric: b.metric,
    series: { 7: new Map(), 8: new Map(), 9: new Map() },
    coverage: { 7: new Map(), 8: new Map(), 9: new Map() },
    change: { 7: new Map(), 8: new Map(), 9: new Map() },
    seriesM: { 7: new Map(), 8: new Map(), 9: new Map() },
    coverageM: { 7: new Map(), 8: new Map(), 9: new Map() },
    permits: 0,
  };
  const months = m.months.map((x) => x.m);
  const mi = new Map(months.map((x, i) => [x, i]));
  type Row = { h: string; quarter: string; n: number; vs: number | null; vm: number | null; nv: number; u: number; td: number };
  const pick = (row: Row) =>
    b.metric === "count" ? row.n
    : b.metric === "value_sum" ? (row.vs ?? 0)
    : b.metric === "value_median" ? row.vm
    : b.metric === "units_added" ? row.u
    : row.td;
  for (const res of [8, 7, 9] as const) {
    const t = await conn.query(builderSql(b, col, res, "month"));
    for (const row of t.toArray() as Row[]) {
      const i = mi.get(row.quarter);
      if (i == null) continue;
      if (!out.seriesM[res].has(row.h)) {
        out.seriesM[res].set(row.h, new Array(months.length).fill(b.metric === "value_median" ? null : 0));
        out.coverageM[res].set(row.h, new Array(months.length).fill(null));
      }
      out.seriesM[res].get(row.h)![i] = pick(row);
      out.coverageM[res].get(row.h)![i] = row.n ? row.nv / row.n : null;
    }
  }
  for (const res of [8, 7, 9] as const) {
    const t = await conn.query(builderSql(b, col, res));
    const n = new Map<string, number[]>();
    for (const row of t.toArray() as { h: string; quarter: string; n: number; vs: number | null; vm: number | null; nv: number; u: number; td: number }[]) {
      const i = qi.get(row.quarter);
      if (i == null) continue;
      if (!out.series[res].has(row.h)) {
        out.series[res].set(row.h, new Array(qs.length).fill(b.metric === "value_median" ? null : 0));
        out.coverage[res].set(row.h, new Array(qs.length).fill(null));
        n.set(row.h, new Array(qs.length).fill(0));
      }
      const v =
        b.metric === "count" ? row.n
        : b.metric === "value_sum" ? (row.vs ?? 0)
        : b.metric === "value_median" ? row.vm
        : b.metric === "units_added" ? row.u
        : row.td;
      out.series[res].get(row.h)![i] = v;
      out.coverage[res].get(row.h)![i] = row.n ? row.nv / row.n : null;
      if (res === 8) out.permits += row.n;
    }
    if (b.metric !== "value_median") {
      for (const [h, s] of out.series[res]) {
        const minBase = b.metric === "count" ? m.builder.min_baseline_per_year : 0;
        out.change[res].set(h, changeSeries(s, skip, m.builder.trailing_quarters, minBase));
      }
    }
  }
  return out;
}
