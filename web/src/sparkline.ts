import type { QuarterMeta } from "./types";
import { quarterLabel } from "./format";

const W = 300;
const H = 96;
const PAD = { l: 4, r: 4, t: 8, b: 16 };
let uid = 0;

export interface SparkOpts {
  values: (number | null)[];
  quarters: QuarterMeta[];
  selected: number;
  baseline: number | null;
  fmt: (v: number | null) => string;
  title: string;
  onPick?: (i: number) => void;
}

/** Line over all quarters with the COVID, migration and partial-coverage periods shaded,
 * the long-run average as a dashed reference line, and a crosshair readout on hover. */
export function sparkline(o: SparkOpts): HTMLElement {
  const n = o.values.length;
  const id = `hatch${++uid}`;
  const vals = o.values.map((v) => (v == null || !Number.isFinite(v) ? null : v));
  const max = Math.max(1e-9, ...vals.map((v) => v ?? 0), o.baseline ?? 0);
  const x = (i: number) => PAD.l + (i / Math.max(1, n - 1)) * (W - PAD.l - PAD.r);
  const y = (v: number) => PAD.t + (1 - v / max) * (H - PAD.t - PAD.b);
  const step = (W - PAD.l - PAD.r) / Math.max(1, n - 1);

  const bands: string[] = [];
  o.quarters.forEach((q, i) => {
    const bx = x(i) - step / 2;
    if (q.partial_coverage)
      bands.push(`<rect x="${bx}" y="${PAD.t}" width="${step}" height="${H - PAD.t - PAD.b}" class="b-partial"/>`);
    if (q.covid) bands.push(`<rect x="${bx}" y="${PAD.t}" width="${step}" height="${H - PAD.t - PAD.b}" class="b-covid"/>`);
    if (q.transition)
      bands.push(`<rect x="${bx}" y="${PAD.t}" width="${step}" height="${H - PAD.t - PAD.b}" fill="url(#${id})"/>`);
  });

  let d = "";
  let pen = false;
  vals.forEach((v, i) => {
    if (v == null) {
      pen = false;
      return;
    }
    d += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
    pen = true;
  });
  const sel = vals[o.selected];
  const years = o.quarters
    .map((q, i) => ({ q, i }))
    .filter(({ q }) => q.q.endsWith("Q1") && Number(q.q.slice(0, 4)) % 5 === 0)
    .map(({ q, i }) => `<text x="${x(i)}" y="${H - 3}" class="tick">${q.q.slice(0, 4)}</text>`);

  const wrap = document.createElement("figure");
  wrap.className = "spark";
  wrap.innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${o.title}">
      <defs><pattern id="${id}" width="4" height="4" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
        <line x1="0" y1="0" x2="0" y2="4" class="hatch-line"/></pattern></defs>
      ${bands.join("")}
      <line x1="${PAD.l}" x2="${W - PAD.r}" y1="${y(0)}" y2="${y(0)}" class="axis"/>
      ${o.baseline != null ? `<line x1="${PAD.l}" x2="${W - PAD.r}" y1="${y(o.baseline)}" y2="${y(o.baseline)}" class="ref"/>` : ""}
      <path d="${d}" class="line"/>
      ${sel != null ? `<circle cx="${x(o.selected)}" cy="${y(sel)}" r="4" class="dot"/>` : ""}
      <line class="cross" x1="0" x2="0" y1="${PAD.t}" y2="${H - PAD.b}" visibility="hidden"/>
      ${years.join("")}
      <rect x="0" y="0" width="${W}" height="${H}" fill="transparent" class="hit"/>
    </svg>
    <figcaption class="readout" aria-live="off"></figcaption>`;
  const svg = wrap.querySelector("svg")!;
  const cross = wrap.querySelector<SVGLineElement>(".cross")!;
  const readout = wrap.querySelector<HTMLElement>(".readout")!;
  const show = (i: number) => {
    readout.textContent = `${quarterLabel(o.quarters[i].q)}: ${o.fmt(vals[i])}${
      o.baseline != null ? ` · long-run avg ${o.fmt(o.baseline)}` : ""
    }`;
  };
  show(o.selected);
  const idxAt = (ev: PointerEvent) => {
    const r = svg.getBoundingClientRect();
    const px = ((ev.clientX - r.left) / r.width) * W;
    return Math.max(0, Math.min(n - 1, Math.round((px - PAD.l) / step)));
  };
  svg.addEventListener("pointermove", (ev) => {
    const i = idxAt(ev);
    cross.setAttribute("x1", String(x(i)));
    cross.setAttribute("x2", String(x(i)));
    cross.setAttribute("visibility", "visible");
    show(i);
  });
  svg.addEventListener("pointerleave", () => {
    cross.setAttribute("visibility", "hidden");
    show(o.selected);
  });
  if (o.onPick) svg.addEventListener("click", (ev) => o.onPick!(idxAt(ev as PointerEvent)));
  return wrap;
}
