/**
 * The time control: a citywide bar chart of the active metric by month, with the COVID,
 * migration and partial-coverage periods shaded, the selected window highlighted, and a range
 * slider on top. Scrubbing it never waits on the network (the cubes hold every month).
 */
import type { QuarterMeta } from "./types";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export const WINDOWS = [1, 3, 12] as const;

export function monthName(m: string): string {
  const [y, mo] = m.split("-");
  return `${MONTHS[Number(mo) - 1]} ${y}`;
}

/** "Nov 2026", "Sep–Nov 2026", "Dec 2025–Nov 2026" */
export function windowLabel(months: { m: string }[], t0: number, t1: number): string {
  const a = months[Math.max(0, t0)].m;
  const b = months[t1].m;
  if (a === b) return monthName(b);
  const [ya, ma] = a.split("-");
  const [yb, mb] = b.split("-");
  if (ya === yb) return `${MONTHS[Number(ma) - 1]}–${MONTHS[Number(mb) - 1]} ${yb}`;
  return `${monthName(a)}–${monthName(b)}`;
}

export interface TimelineOpts {
  months: { m: string; qi: number }[];
  quarters: QuarterMeta[];
  onInput: (t: number) => void;
  onWindow: (w: number) => void;
  onPlay: () => void;
}

export class Timeline {
  private barsIn: SVGPathElement;
  private barsOut: SVGPathElement;
  private win: SVGRectElement;
  private slider: HTMLInputElement;
  private label: HTMLElement;
  private series: Float64Array | null = null;
  private t = 0;
  private w = 12;
  private readonly M: number;

  constructor(private root: HTMLElement, o: TimelineOpts) {
    this.M = o.months.length;
    const M = this.M;
    const qs = o.months.map((x) => o.quarters[x.qi]);
    // bands, in month units (viewBox x = month index)
    const bands: string[] = [];
    const runs = (key: "covid" | "transition" | "partial_coverage", cls: string, title: string) => {
      let start = -1;
      qs.forEach((q, i) => {
        if (q[key] && start < 0) start = i;
        if ((!q[key] || i === M - 1) && start >= 0) {
          const end = q[key] ? i : i - 1;
          bands.push(`<rect class="${cls}" x="${start - 0.5}" y="0" width="${end - start + 1}" height="100"><title>${title}</title></rect>`);
          start = -1;
        }
      });
    };
    runs("partial_coverage", "b-partial", "Incomplete records (archive still filling in)");
    runs("covid", "b-covid", "COVID-19");
    runs("transition", "b-transition", "Permit system migration (Accela → OPAL)");
    const covid = qs.findIndex((q) => q.covid);
    const years = o.months
      .map((x, i) => (x.m.endsWith("-01") && Number(x.m.slice(0, 4)) % 2 === 0 ? `<span style="left:${(i / Math.max(1, M - 1)) * 100}%">${x.m.slice(0, 4)}</span>` : ""))
      .join("");
    root.innerHTML = `
      <button class="icon play" aria-label="Play through the months">▶</button>
      <div class="track">
        <svg class="tl-chart" viewBox="-0.5 0 ${M} 100" preserveAspectRatio="none" aria-hidden="true">
          <defs><pattern id="tl-hatch" width="2" height="8" patternUnits="userSpaceOnUse" patternTransform="skewX(-30)">
            <rect width="0.7" height="8" class="hatch-fill"/></pattern></defs>
          ${bands.join("")}
          <rect class="tl-window" y="0" height="100"/>
          <path class="tl-bars out"/><path class="tl-bars in"/>
        </svg>
        ${covid >= 0 ? `<span class="tl-covid-label" style="left:${(covid / Math.max(1, M - 1)) * 100}%">COVID-19</span>` : ""}
        <input class="slider" type="range" min="0" max="${M - 1}" step="1" aria-label="Month">
        <div class="years" aria-hidden="true">${years}</div>
      </div>
      <div class="tl-side">
        <div class="qlabel" aria-hidden="true"></div>
        <div class="seg win" role="radiogroup" aria-label="Time window">
          ${WINDOWS.map((w) => `<button role="radio" data-w="${w}" aria-checked="false" title="${w === 1 ? "One month" : `${w} months ending at the slider`}">${w === 12 ? "1 yr" : `${w} mo`}</button>`).join("")}
        </div>
      </div>`;
    this.barsIn = root.querySelector(".tl-bars.in")!;
    this.barsOut = root.querySelector(".tl-bars.out")!;
    this.win = root.querySelector(".tl-window")!;
    this.slider = root.querySelector(".slider")!;
    this.label = root.querySelector(".qlabel")!;
    this.slider.addEventListener("input", () => o.onInput(Number(this.slider.value)));
    root.querySelector(".play")!.addEventListener("click", () => o.onPlay());
    root.querySelector(".win")!.addEventListener("click", (e) => {
      const b = (e.target as HTMLElement).closest<HTMLButtonElement>("button");
      if (b) o.onWindow(Number(b.dataset.w));
    });
  }

  /** Citywide monthly totals of the metric on the map. */
  setSeries(values: Float64Array) {
    this.series = values;
    this.draw();
  }

  setPosition(t: number, w: number, label: string, windowEnabled = true) {
    this.t = t;
    this.w = w;
    this.slider.value = String(t);
    this.slider.setAttribute("aria-valuetext", label);
    this.label.textContent = label;
    this.root.querySelectorAll<HTMLButtonElement>(".win button").forEach((b) => {
      b.setAttribute("aria-checked", String(Number(b.dataset.w) === w));
      b.disabled = !windowEnabled;
    });
    const t0 = Math.max(0, t - w + 1);
    this.win.setAttribute("x", String(t0 - 0.5));
    this.win.setAttribute("width", String(t - t0 + 1));
    this.draw();
  }

  setPlaying(on: boolean) {
    const b = this.root.querySelector(".play")!;
    b.textContent = on ? "❚❚" : "▶";
    b.setAttribute("aria-label", on ? "Pause" : "Play through the months");
  }

  private draw() {
    const s = this.series;
    if (!s) return;
    let max = 0;
    for (let i = 0; i < s.length; i++) max = Math.max(max, s[i]);
    if (max <= 0) max = 1;
    const t0 = Math.max(0, this.t - this.w + 1);
    let din = "";
    let dout = "";
    for (let i = 0; i < s.length; i++) {
      if (!(s[i] > 0)) continue;
      const h = Math.max(1.5, (s[i] / max) * 96);
      const seg = `M${i - 0.38},100V${(100 - h).toFixed(1)}H${i + 0.38}V100Z`;
      if (i >= t0 && i <= this.t) din += seg;
      else dout += seg;
    }
    this.barsIn.setAttribute("d", din);
    this.barsOut.setAttribute("d", dout);
  }
}
