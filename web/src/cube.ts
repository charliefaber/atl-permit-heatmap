/**
 * Sparse data cubes (see pipeline/cube.py for the file format): every month of every metric
 * for one geography. Window sums use per-cell running totals, so any window over any field
 * costs O(keys) after one binary search per key, and nothing touches the network.
 */

export interface Section {
  name: string;
  dtype: "u8" | "u16" | "u32" | "i32" | "f32" | "f64";
  shape: "cell" | "keyq" | "vert";
  offset: number;
  length: number;
  scale?: number;
  null?: number;
  delta?: boolean;
}

export interface CubeHeader {
  geo: string;
  keys: string[];
  months: number;
  quarters: number;
  nnz: number;
  sections: Section[];
  categories?: string[];
  label_names?: string[];
  labels?: number[];
  parent_names?: string[];
  parents?: number[];
  view?: string;
  metric?: string;
}

type Raw = Uint8Array | Uint16Array | Uint32Array | Int32Array | Float32Array | Float64Array;
const CTOR = { u8: Uint8Array, u16: Uint16Array, u32: Uint32Array, i32: Int32Array, f32: Float32Array, f64: Float64Array };

/** Fetches a cube file; gunzips it here unless the host already sent it decoded. */
export async function fetchCubeBuffer(url: string, signal?: AbortSignal): Promise<ArrayBuffer> {
  const r = await fetch(url, { signal });
  if (!r.ok) throw new Error(`${r.status} loading ${url.split("/").pop()}`);
  const buf = await r.arrayBuffer();
  const head = new Uint8Array(buf, 0, Math.min(2, buf.byteLength));
  if (head[0] === 0x1f && head[1] === 0x8b) {
    const stream = new Blob([buf]).stream().pipeThrough(new DecompressionStream("gzip"));
    return new Response(stream).arrayBuffer();
  }
  return buf;
}

export function parseCube(buf: ArrayBuffer): { header: CubeHeader; base: number; buf: ArrayBuffer } {
  const dv = new DataView(buf);
  const magic = String.fromCharCode(...new Uint8Array(buf, 0, 4));
  if (magic !== "APC1") throw new Error("Not a data cube (APC1)");
  const hl = dv.getUint32(4, true);
  const header = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 8, hl))) as CubeHeader;
  return { header, base: 8 + hl, buf };
}

function rawSection(buf: ArrayBuffer, base: number, s: Section): Raw {
  return new CTOR[s.dtype](buf, base + s.offset, s.length);
}

export class Cube {
  readonly keys: string[];
  readonly K: number;
  readonly M: number;
  readonly Q: number;
  readonly header: CubeHeader;
  readonly index = new Map<string, number>();
  /** month of each occupied cell, and where each key's cells start (CSR layout) */
  readonly cellMonth: Uint16Array;
  readonly keyStart: Uint32Array;
  private values = new Map<string, Float64Array>(); // name -> value per cell (scaled)
  private cums = new Map<string, Float64Array>(); // field list -> running totals over cells
  private ranges = new Map<string, [Uint32Array, Uint32Array]>();
  private keyq = new Map<string, Float32Array>();
  private codes = new Map<string, Uint8Array>();
  vertices: Int32Array | null = null;

  constructor(header: CubeHeader, pos: Uint32Array) {
    this.header = header;
    this.keys = header.keys;
    this.K = header.keys.length;
    this.M = header.months;
    this.Q = header.quarters;
    this.keys.forEach((k, i) => this.index.set(k, i));
    this.cellMonth = new Uint16Array(pos.length);
    this.keyStart = new Uint32Array(this.K + 1);
    let k = 0;
    for (let j = 0; j < pos.length; j++) {
      const key = Math.floor(pos[j] / this.M);
      while (k <= key) this.keyStart[k++] = j;
      this.cellMonth[j] = pos[j] - key * this.M;
    }
    while (k <= this.K) this.keyStart[k++] = pos.length;
  }

  static from(buf: ArrayBuffer): Cube {
    const { header, base } = parseCube(buf);
    const ps = header.sections.find((s) => s.name === "pos");
    if (!ps) throw new Error("cube has no cells");
    const d = rawSection(buf, base, ps);
    const pos = new Uint32Array(d.length);
    let acc = 0;
    for (let i = 0; i < d.length; i++) pos[i] = acc += d[i];
    const c = new Cube(header, pos);
    c.attach(buf);
    return c;
  }

  /** Builds a cube in memory (custom views): cells sorted by key * M + month. */
  static fromCells(header: Omit<CubeHeader, "sections" | "nnz">, pos: Uint32Array, fields: Record<string, Float64Array>): Cube {
    const c = new Cube({ ...header, nnz: pos.length, sections: [] }, pos);
    for (const [k, v] of Object.entries(fields)) c.values.set(k, v);
    return c;
  }

  /** Adds the sections of a file that shares this cube's cells (the -cat file) or this file's own. */
  attach(buf: ArrayBuffer) {
    const { header, base } = parseCube(buf);
    for (const s of header.sections) {
      if (s.name === "pos") continue;
      const raw = rawSection(buf, base, s);
      if (s.shape === "vert") {
        this.vertices = raw as Int32Array;
      } else if (s.shape === "keyq" && s.dtype === "u8") {
        this.codes.set(s.name, raw as Uint8Array);
      } else if (s.shape === "keyq") {
        const out = new Float32Array(raw.length);
        const sc = s.scale ?? 1;
        for (let i = 0; i < raw.length; i++) out[i] = raw[i] === s.null ? NaN : raw[i] / sc;
        this.keyq.set(s.name, out);
      } else {
        const out = new Float64Array(raw.length);
        const sc = s.scale ?? 1;
        for (let i = 0; i < raw.length; i++) out[i] = raw[i] / sc;
        this.values.set(s.name, out);
      }
    }
  }

  has(name: string) {
    return this.values.has(name);
  }

  /** Per-key official quarterly values (NaN = none) and codes. */
  quarterValue(name: string): Float32Array | undefined {
    return this.keyq.get(name);
  }
  quarterCode(name: string): Uint8Array | undefined {
    return this.codes.get(name);
  }

  private cum(fields: string[]): Float64Array {
    const id = fields.join("+");
    let c = this.cums.get(id);
    if (c) return c;
    const vs = fields.map((f) => {
      const v = this.values.get(f);
      if (!v) throw new Error(`cube ${this.header.geo} has no field ${f}`);
      return v;
    });
    const n = this.cellMonth.length;
    c = new Float64Array(n + 1);
    for (let j = 0; j < n; j++) {
      let s = 0;
      for (const v of vs) s += v[j];
      c[j + 1] = c[j] + s;
    }
    this.cums.set(id, c);
    return c;
  }

  /** For each key, the cells [j0, j1) whose month lies in [t0, t1]. */
  private range(t0: number, t1: number): [Uint32Array, Uint32Array] {
    const id = `${t0}:${t1}`;
    let r = this.ranges.get(id);
    if (r) return r;
    const j0 = new Uint32Array(this.K);
    const j1 = new Uint32Array(this.K);
    const cm = this.cellMonth;
    const lower = (lo: number, hi: number, t: number) => {
      while (lo < hi) {
        const mid = (lo + hi) >>> 1;
        if (cm[mid] < t) lo = mid + 1;
        else hi = mid;
      }
      return lo;
    };
    for (let k = 0; k < this.K; k++) {
      const a = this.keyStart[k];
      const b = this.keyStart[k + 1];
      j0[k] = lower(a, b, t0);
      j1[k] = lower(j0[k], b, t1 + 1);
    }
    if (this.ranges.size > 64) this.ranges.clear();
    r = [j0, j1];
    this.ranges.set(id, r);
    return r;
  }

  /** Sum of `fields` over months t0..t1 (inclusive) for every key. */
  sum(fields: string[], t0: number, t1: number, out = new Float64Array(this.K)): Float64Array {
    const c = this.cum(fields);
    const [j0, j1] = this.range(Math.max(0, t0), Math.min(this.M - 1, t1));
    for (let k = 0; k < this.K; k++) out[k] = c[j1[k]] - c[j0[k]];
    return out;
  }

  /** Monthly totals of `fields` over all keys (the citywide line). */
  total(fields: string[]): Float64Array {
    const c = this.cum(fields);
    const out = new Float64Array(this.M);
    for (let j = 0; j < this.cellMonth.length; j++) out[this.cellMonth[j]] += c[j + 1] - c[j];
    return out;
  }

  /** One key's monthly series. */
  monthly(fields: string[], k: number): Float64Array {
    const c = this.cum(fields);
    const out = new Float64Array(this.M);
    for (let j = this.keyStart[k]; j < this.keyStart[k + 1]; j++) out[this.cellMonth[j]] += c[j + 1] - c[j];
    return out;
  }

  /** Every key's quarterly series, key-major (K x Q), from a month -> quarter map. */
  quarterly(fields: string[], monthQ: Uint16Array): Float64Array {
    const c = this.cum(fields);
    const out = new Float64Array(this.K * this.Q);
    for (let k = 0; k < this.K; k++) {
      const row = k * this.Q;
      for (let j = this.keyStart[k]; j < this.keyStart[k + 1]; j++) out[row + monthQ[this.cellMonth[j]]] += c[j + 1] - c[j];
    }
    return out;
  }

  /**
   * Sums over every window of `w` months (ending at each month with a full window, skipping
   * windows that touch an excluded month), for pooled color bins. Positive values only.
   */
  windowSamples(fields: string[], w: number, excluded: Uint8Array, scale: Float64Array | null, limit = 250_000): Float64Array {
    const c = this.cum(fields);
    const M = this.M;
    // windows that touch an excluded month
    const bad = new Uint8Array(M);
    let run = 0;
    for (let t = 0; t < M; t++) {
      run = excluded[t] ? w : Math.max(0, run - 1);
      bad[t] = t < w - 1 || run > 0 ? 1 : 0;
    }
    const out: number[] = [];
    const monthVals = new Float64Array(M);
    for (let k = 0; k < this.K; k++) {
      monthVals.fill(0);
      const a = this.keyStart[k];
      const b = this.keyStart[k + 1];
      if (a === b) continue;
      for (let j = a; j < b; j++) monthVals[this.cellMonth[j]] += c[j + 1] - c[j];
      let s = 0;
      const sk = scale ? scale[k] : 1;
      for (let t = 0; t < M; t++) {
        s += monthVals[t];
        if (t >= w) s -= monthVals[t - w];
        if (!bad[t] && s > 1e-9) out.push(s * sk);
      }
    }
    if (out.length <= limit) return Float64Array.from(out);
    // deterministic thinning keeps the quantiles and the sort fast
    const step = out.length / limit;
    const thin = new Float64Array(limit);
    for (let i = 0; i < limit; i++) thin[i] = out[Math.floor(i * step)];
    return thin;
  }

  label(k: number): string | null {
    const h = this.header;
    const i = h.labels?.[k];
    return i != null && i >= 0 ? (h.label_names?.[i] ?? null) : null;
  }

  parent(k: number): string | null {
    const h = this.header;
    const i = h.parents?.[k];
    return i != null ? (h.parent_names?.[i] ?? null) : null;
  }

  /** Hexagon outline [lng, lat][] for key k (H3 cubes only). */
  ring(k: number): [number, number][] {
    const v = this.vertices!;
    const out: [number, number][] = [];
    for (let i = 0; i < 6; i++) out.push([v[k * 12 + i * 2] / 1e5, v[k * 12 + i * 2 + 1] / 1e5]);
    out.push(out[0]);
    return out;
  }
}

/** H3 resolution from an index string (the nibble after the mode digit). */
export function h3Res(h: string): number {
  return parseInt(h[1], 16);
}
