/**
 * Change scores and "what stands out" rankings, computed in the browser from the cubes.
 * Change follows pipeline/score.py series_metrics: trailing-4-quarter mean ÷ the mean of every
 * earlier quarter (skipping partial-coverage quarters), "new activity" when the baseline is
 * under the configured minimum. An empty trailing year is "no activity", as in the published
 * tables (which drop those rows), rather than a 0× ratio.
 */

export const LABEL = { ratio: 0, new_activity: 1, no_activity: 2, insufficient: 3 } as const;

export interface ChangeAll {
  change: Float32Array; // K x Q, NaN where there is no ratio
  label: Uint8Array; // K x Q
  base: Float32Array; // K x Q, NaN where there is no baseline
}

export interface ChangeCfg {
  trailing: number;
  minPerYear: number;
  skip: Uint8Array; // per quarter: 1 = not in baselines
  baseYears: [number, number] | null; // BASELINE: YYYY-YYYY, null = all
  qYear: Uint16Array; // year of each quarter
}

/** Change for every key and quarter from a K x Q series (key-major). O(K * Q). */
export function changeAll(series: Float64Array, K: number, Q: number, cfg: ChangeCfg): ChangeAll {
  const t = cfg.trailing;
  const change = new Float32Array(K * Q).fill(NaN);
  const label = new Uint8Array(K * Q).fill(LABEL.insufficient);
  const base = new Float32Array(K * Q).fill(NaN);
  const eligible = new Uint8Array(Q);
  for (let j = 0; j < Q; j++) {
    const y = cfg.qYear[j];
    eligible[j] = !cfg.skip[j] && (!cfg.baseYears || (y >= cfg.baseYears[0] && y <= cfg.baseYears[1])) ? 1 : 0;
  }
  for (let k = 0; k < K; k++) {
    const row = k * Q;
    let bsum = 0;
    let bn = 0;
    for (let i = 0; i < Q; i++) {
      // summed afresh (not a running add/subtract), so an empty window is exactly 0, as in Python
      let trail = 0;
      for (let j = Math.max(0, i - t + 1); j <= i; j++) trail += series[row + j];
      // quarters before the trailing window join the baseline one at a time
      const jNew = i - t;
      if (jNew >= 0 && eligible[jNew]) {
        bsum += series[row + jNew];
        bn++;
      }
      if (i < t - 1 || bn < 4) continue;
      const tr = trail / t;
      const b = bsum / bn;
      base[row + i] = b;
      if (tr === 0) {
        // nothing in the trailing year: the published tables leave these out (not drawn)
        label[row + i] = LABEL.no_activity;
      } else if (b * 4 < cfg.minPerYear || b <= 0) {
        label[row + i] = tr > 0 ? LABEL.new_activity : LABEL.no_activity;
      } else {
        change[row + i] = tr / b;
        label[row + i] = LABEL.ratio;
      }
    }
  }
  return { change, label, base };
}

export interface Ranked {
  k: number;
  value: number;
  prev?: number;
}

/** Top n keys by value (descending), ignoring NaN and non-positive values. */
export function topN(values: ArrayLike<number>, n: number, pred: (k: number) => boolean = () => true): Ranked[] {
  const idx: number[] = [];
  for (let k = 0; k < values.length; k++) if (values[k] > 0 && Number.isFinite(values[k]) && pred(k)) idx.push(k);
  idx.sort((a, b) => values[b] - values[a]);
  return idx.slice(0, n).map((k) => ({ k, value: values[k] }));
}

/**
 * Biggest movers between two equal-length windows. Areas whose earlier total is under the
 * median of the earlier totals are left out, so tiny bases don't produce huge ratios.
 */
export function movers(cur: Float64Array, prev: Float64Array, n: number, dir: 1 | -1): Ranked[] {
  const pos: number[] = [];
  for (let k = 0; k < prev.length; k++) if (prev[k] > 0) pos.push(prev[k]);
  if (pos.length < 4) return [];
  pos.sort((a, b) => a - b);
  const floor = pos[Math.floor(pos.length / 2)];
  const out: Ranked[] = [];
  for (let k = 0; k < cur.length; k++) {
    if (prev[k] < floor || prev[k] <= 0) continue;
    const r = cur[k] / prev[k];
    if ((dir === 1 && r > 1) || (dir === -1 && r < 1)) out.push({ k, value: r, prev: prev[k] });
  }
  out.sort((a, b) => (dir === 1 ? b.value - a.value : a.value - b.value));
  return out.slice(0, n);
}

/** Breaks (n - 1 of them) spaced evenly on a log scale from the median to the 98th percentile of
 * positive samples. Plain quantiles spend most colors on the many quiet cells and lump every busy
 * place into the top step; log spacing keeps the busy end distinguishable. */
export function breaksFrom(samples: Float64Array, n = 7): number[] {
  if (!samples.length) return [];
  const s = samples.slice().sort();
  const q = (p: number) => {
    const i = (s.length - 1) * p;
    const lo = Math.floor(i);
    const hi = Math.min(s.length - 1, lo + 1);
    return s[lo] + (s[hi] - s[lo]) * (i - lo);
  };
  const a = Math.log(q(0.5));
  const b = Math.log(Math.max(q(0.98), q(0.5) * 1.01));
  return Array.from({ length: n - 1 }, (_, i) => Math.exp(a + ((b - a) * i) / (n - 2)));
}
