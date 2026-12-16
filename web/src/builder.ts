/**
 * "Build your own" views: SQL over permits_public.parquet in DuckDB-WASM, aggregated to H3
 * in the browser. The engine and the parquet load only when a reader runs a custom view.
 */
import type { AsyncDuckDB, AsyncDuckDBConnection } from "@duckdb/duckdb-wasm";
import type { Manifest } from "./types";
import { Cube } from "./cube";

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

export type BuilderGeo = "r7" | "r8" | "r9" | "neighborhood" | "npu";

const KEY_COL: Record<BuilderGeo, string> = { r7: "h3_r7", r8: "h3_r8", r9: "h3_r9", neighborhood: "neighborhood", npu: "npu" };

/** Per (key, month): x = the metric (not for medians), n = permits, nv = permits with a value. */
export function builderSql(b: BuilderState, valueCol: string, geo: BuilderGeo): string {
  const key = KEY_COL[geo];
  const x =
    b.metric === "count" ? "count(*)"
    : b.metric === "value_sum" ? `sum(CASE WHEN ${valueCol} > 0 THEN ${valueCol} ELSE 0 END)`
    : b.metric === "units_added" ? "sum(coalesce(units_added, 0))"
    : b.metric === "teardown" ? "sum(CASE WHEN teardown_rebuild THEN 1 ELSE 0 END)"
    : "0";
  return `SELECT ${key} AS h, strftime(event_date, '%Y-%m') AS month,
      (${x})::DOUBLE AS x, count(*)::DOUBLE AS n,
      count(CASE WHEN ${valueCol} > 0 THEN 1 END)::DOUBLE AS nv
    FROM permits WHERE ${whereClause(b, valueCol)} AND ${key} IS NOT NULL
    GROUP BY ALL`;
}

const monthLit = (m: string) => `'${m.replace(/[^0-9-]/g, "")}'`;

/** Median value per key over a window of months (medians can't be summed from months). */
export function medianSql(b: BuilderState, valueCol: string, geo: BuilderGeo, m0: string, m1: string): string {
  const key = KEY_COL[geo];
  return `SELECT ${key} AS h, median(${valueCol})::DOUBLE AS x
    FROM permits WHERE ${whereClause(b, valueCol)} AND ${key} IS NOT NULL AND ${valueCol} > 0
      AND strftime(event_date, '%Y-%m') BETWEEN ${monthLit(m0)} AND ${monthLit(m1)}
    GROUP BY ALL`;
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

async function query<T>(engineBase: URL, parquetUrl: string, sql: string): Promise<T[]> {
  if (!engine) {
    engine = startEngine(engineBase, parquetUrl);
    engine.catch(() => (engine = null));
  }
  const { conn } = await engine;
  return (await conn.query(sql)).toArray().map((r) => r.toJSON() as T);
}

/**
 * A custom view as a cube aligned with a static cube's keys (for geometry and names):
 * fields x, n, nv per occupied (key, month). Everything else (windows, bins, change,
 * insights) then works exactly as for the precomputed views.
 */
export async function customCube(
  b: BuilderState,
  m: Manifest,
  geo: BuilderGeo,
  like: Cube,
  engineBase: URL,
  parquetUrl: string,
): Promise<{ cube: Cube; permits: number }> {
  const col = valueColumn(m, b.vf);
  const rows = await query<{ h: string; month: string; x: number; n: number; nv: number }>(engineBase, parquetUrl, builderSql(b, col, geo));
  const mi = new Map(m.months.map((x, i) => [x.m, i]));
  const M = m.months.length;
  const cells: [number, number, number, number][] = [];
  let permits = 0;
  for (const r of rows) {
    const k = like.index.get(r.h);
    const t = mi.get(r.month);
    if (k == null || t == null) continue;
    cells.push([k * M + t, r.x, r.n, r.nv]);
    permits += r.n;
  }
  cells.sort((a, c) => a[0] - c[0]);
  const pos = Uint32Array.from(cells, (c) => c[0]);
  const f = (i: number) => Float64Array.from(cells, (c) => c[i]);
  const cube = Cube.fromCells({ geo, keys: like.keys, months: M, quarters: m.quarters.length }, pos, { x: f(1), n: f(2), nv: f(3) });
  return { cube, permits };
}

export async function customMedian(
  b: BuilderState,
  m: Manifest,
  geo: BuilderGeo,
  like: Cube,
  m0: string,
  m1: string,
  engineBase: URL,
  parquetUrl: string,
): Promise<Float64Array> {
  const rows = await query<{ h: string; x: number }>(engineBase, parquetUrl, medianSql(b, valueColumn(m, b.vf), geo, m0, m1));
  const out = new Float64Array(like.K);
  for (const r of rows) {
    const k = like.index.get(r.h);
    if (k != null) out[k] = r.x;
  }
  return out;
}
