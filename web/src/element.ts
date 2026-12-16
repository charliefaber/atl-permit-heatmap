/**
 * <atl-permit-map>: the explorer as a self-contained web component (shadow DOM).
 *
 * Attributes: data-base-url, quarter, month, metric, window (1|3|12), geo (hex|neighborhood|npu),
 * height, theme (auto|light|dark), controls (full|minimal), embed (boolean: iframe chrome),
 * sync-url (boolean: mirror the view state in location.hash), intro ("off" to skip the
 * load-time animation), engine-base-url (DuckDB-WASM files; default ../duckdb/ from the data),
 * share-url, methodology-url.
 *
 * Data flow: prepare() loads whatever the view needs (cube files, geometry) once; draw() is
 * synchronous and computes everything on screen from cubes in memory, so scrubbing, playing,
 * changing the window or the categories never waits on the network.
 */
import maplibreCss from "maplibre-gl/dist/maplibre-gl.css?inline";
import maplibreWorkerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";
import { setWorkerUrl } from "maplibre-gl";
import css from "./styles.css?inline";
import { fetchJson } from "./data";
import { Cube, fetchCubeBuffer, h3Res } from "./cube";
import { LABEL, breaksFrom, changeAll, movers, topN, type ChangeAll, type ChangeCfg } from "./analysis";
import { MapView, NEW_BIN, areaFeatures, bounds, gridFeatures, type FC, type Feature } from "./mapview";
import { Timeline, WINDOWS, windowLabel, monthName } from "./timeline";
import { CATEGORY_COLORS, CHANGE_BREAKS, changeScale, sequentialScale, type Scale, type Theme } from "./color";
import { CATEGORY_LABEL, CATEGORY_SHORT, esc, money, num, pct, ratio } from "./format";
import { sparkline } from "./sparkline";
import {
  BUILDER_METRICS, DIMENSIONS, METRIC_LABEL, customCube, customMedian, decodeBuilder, emptyBuilder, encodeBuilder,
  type BuilderState, type Dimension,
} from "./builder";
import type { AreaProps, Geo, Manifest, Project, ViewMeta } from "./types";

/** Public build (`npm run build:public`): no custom-view builder, so no query engine and no
 * permit-level download ship with the site. */
const LEAN = import.meta.env.VITE_LEAN === "1";

type Metric = "count" | "value" | "weighted" | "teardown" | "units" | "change";
type ChangeOf = "activity" | "value";
type GeoMode = "hex" | "neighborhood" | "npu";
type Overlay = "" | "neighborhood" | "npu";
type Kind = "money" | "int" | "float";
type AreaLevel = "neighborhood" | "npu";

interface State {
  t: number; // month index into manifest.months: the end of the time window
  w: number; // window length in months
  m: Metric;
  cv: ChangeOf;
  c: string[]; // category filter
  v: string; // "" = all permits, a view id, or "custom"
  b: BuilderState | null;
  g: GeoMode;
  pa: boolean; // areas: per 100 acres
  sel: string | null; // h3 index, or "n:Name" / "p:Name"
  ov: Overlay;
  ly: string[]; // map overlays shown: "b" BeltLine, "t" MARTA rail + streetcar
  z: number;
  lat: number;
  lng: number;
}

/** What the map shows, independent of time and geography. */
interface Spec {
  id: string;
  source: "main" | "view" | "custom";
  fields: string[]; // summed over the window for the map
  changeFields: string[]; // the quarterly series change is computed on
  n: string[]; // permits, for value coverage
  nv: string[]; // permits with a value
  kind: Kind;
  name: string;
  official: "chg" | "vchg" | null; // the published Phase 2 change can be used as is
  needsCat: boolean;
  median: boolean;
  value: boolean;
}

interface Frame {
  geo: Geo;
  spec: Spec;
  cube: Cube;
  vals: Float64Array;
  labels: Uint8Array | null;
  cov: Float64Array | null;
  scale: Scale;
  t0: number;
  t1: number;
  q: number;
}

const DEFAULT_LAYERS = ["b", "t"];
const CENTER: [number, number] = [-84.41, 33.765];
const ZOOM = 11;
const resForZoom = (z: number) => (z < 10 ? 7 : z < 12 ? 8 : 9);
const UNIT: Record<Geo, string> = {
  r7: "per grid cell (about 5 km²)",
  r8: "per grid cell (about 0.7 km²)",
  r9: "per grid cell (about 0.1 km²)",
  neighborhood: "per neighborhood",
  npu: "per NPU",
};
const STYLE: Record<Theme, string> = {
  light: "https://tiles.openfreemap.org/styles/positron",
  dark: "https://tiles.openfreemap.org/styles/dark",
};
const METRICS: { id: Metric; label: string; title: string }[] = [
  { id: "count", label: "Permits", title: "Issued permits" },
  { id: "value", label: "Value ($)", title: "Total permit value, 2026 dollars" },
  { id: "weighted", label: "Weighted", title: "Weighted activity: big projects count for more (see methodology)" },
  { id: "teardown", label: "Teardown → rebuild", title: "New construction on a lot demolished in the previous 36 months" },
  { id: "units", label: "Housing units", title: "Dwelling units added by new residential construction" },
  { id: "change", label: "Change vs. long-run avg", title: "Last 12 months compared with each area's own long-run average" },
];
const METRIC_NAME: Record<Exclude<Metric, "change">, string> = {
  count: "Permits",
  value: "Permit value",
  weighted: "Weighted activity",
  teardown: "Teardown → rebuilds",
  units: "Housing units added",
};
const LEVEL_FILE: Record<AreaLevel, string> = { neighborhood: "neighborhoods", npu: "npu" };
const DIM_LABEL: Record<Dimension, string> = {
  category: "Category",
  work_class: "Work class",
  occupancy_class: "Occupancy",
  use_type: "Use type",
  scope_tags: "Scope (any of)",
  neighborhood: "Neighborhood",
};
const VF_LABEL: Record<string, string> = {
  default: "Best available (default)",
  valuation_declared: "Declared value",
  valuation_calculated: "Calculated value",
  fees_total: "Fees paid",
};
const CAT_SHORT_URL: Record<string, string> = { NEW_CONSTRUCTION: "new", DEMOLITION: "demo", MAJOR_RENOVATION: "reno", ADDITION: "add", TRADE: "trade", OTHER: "other" };
const CAT_FROM_URL = Object.fromEntries(Object.entries(CAT_SHORT_URL).map(([k, v]) => [v, k]));

function binIndex(v: number, breaks: number[]): number {
  let i = 0;
  while (i < breaks.length && v >= breaks[i]) i++;
  return i;
}

export class AtlPermitMap extends HTMLElement {
  static observedAttributes = ["quarter", "month", "metric", "window", "geo", "theme", "height", "controls", "embed"];

  private root: ShadowRoot;
  private manifest!: Manifest;
  private base!: URL;
  private view?: MapView;
  private timeline?: Timeline;
  private state!: State;
  private theme: Theme = "light";
  private started = false;
  private reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
  private darkQuery = matchMedia("(prefers-color-scheme: dark)");
  private $ = <T extends Element = HTMLElement>(sel: string) => this.root.querySelector(sel) as T;

  // data
  private files = new Map<string, Promise<Cube>>(); // url -> cube
  private cats = new Map<string, Promise<void>>(); // geo -> cat sections attached to its core cube
  private customs = new Map<string, Promise<{ cube: Cube; permits: number }>>();
  private medians = new Map<string, Float64Array | Promise<Float64Array>>();
  private areaGeo = new Map<AreaLevel, Promise<FC>>();
  private perAcre = new Map<AreaLevel, Float64Array>();
  private changes = new Map<string, ChangeAll>();
  private breaks = new Map<string, number[]>();
  private citywide = new Map<string, Float64Array>();
  private monthQ!: Uint16Array;
  private excludedMonths!: Uint8Array;
  private changeCfg!: ChangeCfg;

  // what is on screen
  private frame: Frame | null = null;
  private haveKey = "";
  private renderToken = 0;
  private playTimer: number | null = null;
  private introTimer: number | null = null;
  private timeGiven = false;
  private followUp: number | null = null;
  private wasNarrow = false;

  constructor() {
    super();
    this.root = this.attachShadow({ mode: "open" });
  }

  connectedCallback() {
    if (this.started) return;
    this.started = true;
    this.applyHeight();
    this.root.innerHTML = `<style>${maplibreCss}\n${css}</style>${this.template()}`;
    this.theme = this.resolveTheme();
    this.setAttribute("data-theme", this.theme);
    this.darkQuery.addEventListener("change", () => this.onThemeChange());
    new ResizeObserver(() => this.onResize()).observe(this);
    this.boot();
  }

  disconnectedCallback() {
    this.stopPlay();
    this.stopIntro(false);
  }

  attributeChangedCallback(name: string) {
    if (!this.started) return;
    if (name === "height") this.applyHeight();
    if (name === "theme") this.onThemeChange();
    if (name === "controls") this.$(".app")?.classList.toggle("minimal", this.minimal);
    if (name === "embed") this.$(".app")?.classList.toggle("embed", this.embed);
    if (["quarter", "month", "metric", "window", "geo"].includes(name) && this.manifest && this.state) {
      Object.assign(this.state, this.stateFromAttributes());
      this.render();
    }
  }

  private get minimal() {
    return this.getAttribute("controls") === "minimal";
  }
  private get embed() {
    return this.hasAttribute("embed");
  }

  private applyHeight() {
    const h = this.getAttribute("height");
    if (h) this.style.height = /^\d+$/.test(h) ? `${h}px` : h;
  }

  private resolveTheme(): Theme {
    const t = this.getAttribute("theme") ?? "auto";
    if (t === "light" || t === "dark") return t;
    return this.darkQuery.matches ? "dark" : "light";
  }

  private onThemeChange() {
    const t = this.resolveTheme();
    if (t === this.theme) return;
    this.theme = t;
    this.setAttribute("data-theme", t);
    this.view?.setTheme(t, STYLE[t]); // style.load -> onStyleReady -> draw
  }

  private onResize() {
    const narrow = this.clientWidth < 640;
    this.$(".app").classList.toggle("narrow", narrow);
    if (narrow && !this.wasNarrow) {
      // start with the map visible on phones; the ☰ button opens the controls
      this.$(".controls").classList.add("collapsed");
      this.$(".toggle-controls").setAttribute("aria-expanded", "false");
    }
    this.wasNarrow = narrow;
    if (this.embed && window.parent !== window)
      window.parent.postMessage({ type: "atl-permit-map:height", height: document.documentElement.scrollHeight }, "*");
  }

  // ------------------------------------------------------------------ template

  private template() {
    return `
<div class="app${this.minimal ? " minimal" : ""}${this.embed ? " embed" : ""}">
  <div class="map" role="region" aria-label="Map of building permit activity in Atlanta"></div>
  <section class="panel controls" aria-label="Map controls">
    <header class="head">
      <div>
        <h1>Atlanta development activity</h1>
        <p class="sub">Building permits by area, every month</p>
      </div>
      <button class="icon toggle-controls" aria-expanded="true" aria-label="Show or hide controls">☰</button>
    </header>
    <div class="body">
      <label class="field full-only">View
        <select class="view-picker" aria-label="Preset view"></select>
      </label>
      <p class="view-desc muted full-only"></p>
      <div class="seg metric" role="radiogroup" aria-label="Metric"></div>
      <div class="seg change-of" role="radiogroup" aria-label="Change of"></div>
      <div class="chips full-only" role="group" aria-label="Permit categories"></div>
      <div class="row full-only geo-row">
        <div class="seg geo" role="radiogroup" aria-label="Show by">
          <span class="muted">By</span>
          <button role="radio" data-g="hex">Grid</button>
          <button role="radio" data-g="neighborhood">Neighborhood</button>
          <button role="radio" data-g="npu">NPU</button>
        </div>
        <label class="inline per-acre"><input type="checkbox" class="pa"> per 100 acres</label>
      </div>
      <details class="insights full-only" open>
        <summary>What stands out</summary>
        <div class="insights-body" aria-live="polite"></div>
      </details>
      <details class="layers-box full-only">
        <summary>Map layers &amp; search</summary>
        <fieldset class="show-layers" aria-label="Map overlays">
          <label><input type="checkbox" value="b"> <i class="sw-line beltline"></i>BeltLine</label>
          <label><input type="checkbox" value="t"> <i class="sw-line rail"></i>MARTA rail &amp; streetcar</label>
        </fieldset>
        <div class="row">
          <label class="field outline-field">Outlines
            <select class="overlay-picker">
              <option value="">None</option>
              <option value="neighborhood">Neighborhoods</option>
              <option value="npu">NPUs</option>
            </select>
          </label>
          <label class="field grow">Find a neighborhood
            <input class="search" type="search" list="nbhd-list" placeholder="e.g. Kirkwood" autocomplete="off">
            <datalist id="nbhd-list"></datalist>
          </label>
        </div>
      </details>
      <details class="builder full-only"${LEAN ? " hidden" : ""}>
        <summary>Build your own view</summary>
        <form class="builder-form"></form>
      </details>
      <div class="row actions">
        <button class="btn copy-link">Copy link to this view</button>
        <button class="btn show-table">View as table</button>
        <a class="btn open-full" target="_blank" rel="noopener">Open full map ↗</a>
      </div>
      <p class="note" role="note"></p>
    </div>
  </section>
  <aside class="panel detail" aria-label="Details" hidden></aside>
  <div class="legend panel" aria-label="Legend"></div>
  <div class="timeline panel"></div>
  <p class="period-note" role="status" hidden></p>
  <div class="tip" role="tooltip" hidden></div>
  <div class="status" role="status" hidden></div>
  <p class="sr-only summary" aria-live="polite"></p>
  <dialog class="table-dialog" aria-label="Top areas"></dialog>
</div>`;
  }

  // ------------------------------------------------------------------ boot

  private async boot() {
    this.base = new URL(this.getAttribute("data-base-url") ?? "data/", document.baseURI);
    this.showStatus("loading");
    try {
      this.manifest = await fetchJson<Manifest>(this.base, "manifest.json");
      if (!this.manifest.cubes) throw new Error("The map data is from an older version; reload the page.");
      this.derive();
      this.$(".sub").textContent = `Building permits by area, every month since ${monthName(this.manifest.months[0].m)}`;
      this.state = this.initialState();
      this.buildControls();
      this.initMap();
    } catch (e) {
      this.showStatus("error", e instanceof Error ? e.message : String(e), () => location.reload());
      return;
    }
    fetchJson<FC>(this.base, "areas/transit.json")
      .then((x) => {
        this.view?.setTransit(x);
        this.renderLegend();
      })
      .catch(() => {});
    fetchJson<Feature>(this.base, "areas/city.json")
      .then((x) => this.view?.setCity(x))
      .catch(() => {});
    if (this.hasAttribute("sync-url")) window.addEventListener("hashchange", () => this.onHashChange());
  }

  /** Lookup tables derived once from the manifest. */
  private derive() {
    const m = this.manifest;
    this.monthQ = Uint16Array.from(m.months, (x) => x.qi);
    const skipQ = new Set(m.builder.skip_quarters);
    const skip = Uint8Array.from(m.quarters, (q) => (skipQ.has(q.q) ? 1 : 0));
    this.excludedMonths = Uint8Array.from(m.months, (x) => skip[x.qi]);
    const by = /^(\d{4})\s*[-–]\s*(\d{4})$/.exec(String(m.builder.baseline));
    this.changeCfg = {
      trailing: m.builder.trailing_quarters,
      minPerYear: m.builder.min_baseline_per_year,
      skip,
      baseYears: by ? [Number(by[1]), Number(by[2])] : null,
      qYear: Uint16Array.from(m.quarters, (q) => Number(q.q.slice(0, 4))),
    };
  }

  private stateFromAttributes(): Partial<State> {
    const out: Partial<State> = {};
    const t = this.periodIndex(this.getAttribute("month") ?? this.getAttribute("quarter"));
    if (t >= 0) out.t = t;
    const m = this.getAttribute("metric");
    if (m === "value_change") {
      out.m = "change";
      out.cv = "value";
    } else if (m === "value_sum") out.m = "value";
    else if (m && METRICS.some((x) => x.id === m)) out.m = m as Metric;
    const w = Number(this.getAttribute("window"));
    if ((WINDOWS as readonly number[]).includes(w)) out.w = w;
    const g = this.getAttribute("geo");
    if (g === "hex" || g === "neighborhood" || g === "npu") out.g = g;
    return out;
  }

  private initialState(): State {
    const s: State = {
      t: this.latestMonth(),
      w: 12,
      m: "count",
      cv: "activity",
      c: [],
      v: "",
      b: null,
      g: "hex",
      pa: true,
      sel: null,
      ov: "",
      ly: [...DEFAULT_LAYERS],
      z: ZOOM,
      lat: CENTER[1],
      lng: CENTER[0],
      ...this.stateFromAttributes(),
    };
    const fromHash = this.hasAttribute("sync-url") ? this.parseHash(location.hash) : {};
    Object.assign(s, fromHash);
    // a shared link or a `quarter`/`month` attribute names a date: show it, don't animate
    this.timeGiven = "t" in fromHash || this.hasAttribute("quarter") || this.hasAttribute("month");
    return s;
  }

  private parseHash(hash: string): Partial<State> {
    const p = new URLSearchParams(hash.replace(/^#/, ""));
    const out: Partial<State> = {};
    const t = this.periodIndex(p.get("t") ?? p.get("q"));
    if (t >= 0) out.t = t;
    const w = Number(p.get("w"));
    if ((WINDOWS as readonly number[]).includes(w)) out.w = w;
    else if (p.has("t") || p.has("q")) out.w = p.has("q") ? 3 : 1; // links from before windows existed
    const m = p.get("m");
    if (m && METRICS.some((x) => x.id === m)) out.m = m as Metric;
    if (p.get("cv") === "value") out.cv = "value";
    const c = p.get("c");
    if (c) out.c = c.split(",").map((x) => CAT_FROM_URL[x]).filter((x): x is string => !!x);
    const v = p.get("v");
    if (v && ((v === "custom" && !LEAN) || this.manifest.views.some((x) => x.id === v))) out.v = v;
    const b = p.get("b");
    if (b) out.b = decodeBuilder(b);
    if (out.v === "custom" && !out.b) out.v = "";
    const g = p.get("g");
    if (g === "neighborhood" || g === "npu") out.g = g;
    if (p.get("pa") === "0") out.pa = false;
    const ov = p.get("ov");
    if (ov === "neighborhood" || ov === "npu") out.ov = ov;
    if (p.has("ly")) out.ly = (p.get("ly") ?? "").split(",").filter((x) => x === "b" || x === "t");
    for (const k of ["z", "lat", "lng"] as const) {
      const n = Number(p.get(k));
      if (p.has(k) && Number.isFinite(n)) out[k] = n;
    }
    if (p.get("sel")) out.sel = p.get("sel");
    return out;
  }

  /** Month index for "2024-07", or the last month of "2024Q3"; -1 if unknown. */
  private periodIndex(v: string | null): number {
    if (!v) return -1;
    const ms = this.manifest.months;
    const i = ms.findIndex((x) => x.m === v);
    if (i >= 0) return i;
    const qi = this.manifest.quarters.findIndex((x) => x.q === v);
    return qi < 0 ? -1 : this.lastMonthOf(qi);
  }

  private lastMonthOf(qi: number): number {
    let r = -1;
    this.manifest.months.forEach((x, i) => x.qi === qi && (r = i));
    return r;
  }

  private latestMonth(): number {
    const i = this.manifest.months.findIndex((x) => x.m === this.manifest.as_of_month);
    return i >= 0 ? i : this.manifest.months.length - 1;
  }

  private hashString(): string {
    const s = this.state;
    const p = new URLSearchParams();
    p.set("t", this.manifest.months[s.t].m);
    if (s.w !== 12) p.set("w", String(s.w));
    p.set("m", s.m);
    if (s.m === "change" && s.cv === "value") p.set("cv", "value");
    if (s.c.length) p.set("c", s.c.map((c) => CAT_SHORT_URL[c]).join(","));
    if (s.v) p.set("v", s.v);
    if (s.v === "custom" && s.b) p.set("b", encodeBuilder(s.b));
    if (s.g !== "hex") p.set("g", s.g);
    if (s.g !== "hex" && !s.pa) p.set("pa", "0");
    if (s.ov) p.set("ov", s.ov);
    if ([...s.ly].sort().join(",") !== DEFAULT_LAYERS.join(",")) p.set("ly", s.ly.length ? s.ly.join(",") : "-");
    p.set("z", s.z.toFixed(2));
    p.set("lat", s.lat.toFixed(4));
    p.set("lng", s.lng.toFixed(4));
    if (s.sel) p.set("sel", s.sel);
    return p.toString();
  }

  private shareUrl(): string {
    const u = new URL(this.hasAttribute("sync-url") ? location.href : (this.getAttribute("share-url") ?? location.href));
    u.searchParams.delete("embed");
    u.hash = this.hashString();
    return u.href;
  }

  private writeHash() {
    if (this.hasAttribute("sync-url")) {
      const h = `#${this.hashString()}`;
      if (location.hash !== h) history.replaceState(null, "", h);
    }
    this.$<HTMLAnchorElement>(".open-full").href = this.shareUrl();
  }

  private onHashChange() {
    if (location.hash === `#${this.hashString()}`) return;
    Object.assign(this.state, this.parseHash(location.hash));
    this.view?.map.jumpTo({ center: [this.state.lng, this.state.lat], zoom: this.state.z });
    this.render();
  }

  // ------------------------------------------------------------------ controls

  private buildControls() {
    const m = this.manifest;
    const vp = this.$<HTMLSelectElement>(".view-picker");
    vp.innerHTML =
      `<option value="">All permits</option>` +
      m.views.map((v) => `<option value="${esc(v.id)}">${esc(v.label)}</option>`).join("") +
      `<option value="custom" disabled>Custom view</option>`;
    vp.addEventListener("change", () => {
      this.state.v = vp.value;
      this.render();
    });

    this.$(".metric").addEventListener("click", (e) => {
      const b = (e.target as HTMLElement).closest<HTMLButtonElement>("button");
      if (!b) return;
      this.state.m = b.dataset.m as Metric;
      this.render();
    });
    const co = this.$(".change-of");
    co.innerHTML = `<span class="muted">of</span><button data-cv="activity" role="radio">Activity</button><button data-cv="value" role="radio">Value</button>`;
    co.addEventListener("click", (e) => {
      const b = (e.target as HTMLElement).closest<HTMLButtonElement>("button");
      if (!b) return;
      this.state.cv = b.dataset.cv as ChangeOf;
      this.render();
    });

    this.$(".chips").innerHTML =
      m.categories
        .map(
          (c) =>
            `<button class="chip" data-c="${c}" aria-pressed="false" title="${esc(CATEGORY_LABEL[c])}"><i style="--sw:${CATEGORY_COLORS.light[c]}"></i>${esc(CATEGORY_SHORT[c])}</button>`,
        )
        .join("") +
      `<button class="chip public" data-public="1" aria-pressed="false" title="Projects owned by public bodies">Public / institutional</button>`;
    this.$(".chips").addEventListener("click", (e) => {
      const b = (e.target as HTMLElement).closest<HTMLButtonElement>("button");
      if (!b) return;
      if (b.dataset.public) {
        this.state.v = this.state.v === "public_projects" ? "" : "public_projects";
      } else {
        const c = b.dataset.c!;
        this.state.c = this.state.c.includes(c) ? this.state.c.filter((x) => x !== c) : [...this.state.c, c];
        if (this.state.v === "public_projects") this.state.v = "";
      }
      this.render();
    });

    this.$(".geo").addEventListener("click", (e) => {
      const b = (e.target as HTMLElement).closest<HTMLButtonElement>("button");
      if (!b) return;
      this.state.g = b.dataset.g as GeoMode;
      this.render();
    });
    this.$<HTMLInputElement>(".pa").addEventListener("change", (e) => {
      this.state.pa = (e.target as HTMLInputElement).checked;
      this.render();
    });

    this.$(".show-layers").addEventListener("change", (e) => {
      const cb = e.target as HTMLInputElement;
      this.state.ly = cb.checked ? [...new Set([...this.state.ly, cb.value])] : this.state.ly.filter((x) => x !== cb.value);
      this.view?.setOverlays(this.state.ly.includes("b"), this.state.ly.includes("t"));
      this.renderLegend();
      this.writeHash();
    });
    const op = this.$<HTMLSelectElement>(".overlay-picker");
    op.addEventListener("change", () => {
      this.state.ov = op.value as Overlay;
      this.render();
    });

    this.$("#nbhd-list").innerHTML = m.dimensions.neighborhood.map((n) => `<option value="${esc(n)}"></option>`).join("");
    const search = this.$<HTMLInputElement>(".search");
    search.addEventListener("change", () => this.flyToArea("neighborhood", search.value));
    search.addEventListener("keydown", (e) => {
      if (e.key === "Enter") this.flyToArea("neighborhood", search.value);
    });

    this.$(".toggle-controls").addEventListener("click", () => {
      const open = !this.$(".controls").classList.toggle("collapsed");
      this.$(".toggle-controls").setAttribute("aria-expanded", String(open));
    });
    this.$(".copy-link").addEventListener("click", () => this.copyLink());
    this.$(".show-table").addEventListener("click", () => this.showTable());
    this.$(".insights-body").addEventListener("click", (e) => {
      const b = (e.target as HTMLElement).closest<HTMLButtonElement>("button[data-sel]");
      if (b) this.selectAndFly(b.dataset.sel!);
    });

    this.timeline = new Timeline(this.$(".timeline"), {
      months: m.months,
      quarters: m.quarters,
      onInput: (t) => {
        this.stopIntro(false);
        this.state.t = t;
        this.render();
      },
      onWindow: (w) => {
        this.stopIntro(false);
        this.state.w = w;
        this.render();
      },
      onPlay: () => this.togglePlay(),
    });
    this.buildBuilderForm();
  }

  private buildBuilderForm() {
    const m = this.manifest;
    const f = this.$<HTMLFormElement>(".builder-form");
    const years = m.quarters.map((x) => Number(x.q.slice(0, 4)));
    const y0 = Math.min(...years);
    const y1 = Math.max(...years);
    const dimHtml = DIMENSIONS.map((d) => {
      const opts = (m.dimensions[d] ?? []).map((v) => `<option value="${esc(v)}">${esc(d === "category" ? CATEGORY_LABEL[v] ?? v : v)}</option>`).join("");
      return `<fieldset class="dim" data-dim="${d}">
        <legend>${DIM_LABEL[d]}</legend>
        <select multiple size="${Math.min(5, (m.dimensions[d] ?? []).length)}" aria-label="${DIM_LABEL[d]}">${opts}</select>
        <label class="inline"><input type="checkbox" class="exclude"> exclude selected</label>
      </fieldset>`;
    }).join("");
    f.innerHTML = `
      <p class="muted">Runs in your browser over every public permit record (about 9 MB, loaded once).</p>
      ${dimHtml}
      <fieldset><legend>Value (2026 $)</legend>
        <div class="row"><input name="vmin" type="number" min="0" step="1000" placeholder="min" aria-label="Minimum value">
        <input name="vmax" type="number" min="0" step="1000" placeholder="max" aria-label="Maximum value"></div>
        <label class="field">Value field <select name="vf">${Object.keys(m.value_fields).map((k) => `<option value="${k}">${VF_LABEL[k] ?? k}</option>`).join("")}</select></label>
      </fieldset>
      <fieldset><legend>Years</legend>
        <div class="row"><input name="y0" type="number" min="${y0}" max="${y1}" placeholder="${y0}" aria-label="From year">
        <input name="y1" type="number" min="${y0}" max="${y1}" placeholder="${y1}" aria-label="To year"></div>
      </fieldset>
      <label class="field">Min. units added <input name="umin" type="number" min="0" step="1" aria-label="Minimum units added"></label>
      <label class="field">Metric <select name="metric">${BUILDER_METRICS.map((k) => `<option value="${k}">${METRIC_LABEL[k]}</option>`).join("")}</select></label>
      <p class="muted">Pick “Change vs. long-run avg” above to compare with each area's own history.</p>
      <div class="row"><button class="btn primary" type="submit">Show on map</button><button class="btn" type="reset">Clear</button></div>
      <p class="builder-status muted" role="status"></p>`;
    f.addEventListener("submit", (e) => {
      e.preventDefault();
      this.state.b = this.readBuilderForm();
      this.state.v = "custom";
      this.render();
    });
    f.addEventListener("reset", () => {
      if (this.state.v !== "custom") return;
      this.state.v = "";
      this.state.b = null;
      setTimeout(() => this.render());
    });
  }

  private readBuilderForm(): BuilderState {
    const f = this.$<HTMLFormElement>(".builder-form");
    const b = emptyBuilder();
    f.querySelectorAll<HTMLFieldSetElement>("fieldset.dim").forEach((fs) => {
      const d = fs.dataset.dim as Dimension;
      const vals = [...fs.querySelector("select")!.selectedOptions].map((o) => o.value);
      if (!vals.length) return;
      if (fs.querySelector<HTMLInputElement>(".exclude")!.checked) b.exc[d] = vals;
      else b.inc[d] = vals;
    });
    const fd = new FormData(f);
    const n = (k: string) => {
      const v = fd.get(k);
      return v === null || v === "" ? undefined : Number(v);
    };
    b.vmin = n("vmin");
    b.vmax = n("vmax");
    b.umin = n("umin");
    b.y0 = n("y0");
    b.y1 = n("y1");
    b.metric = (fd.get("metric") as BuilderState["metric"]) ?? "count";
    b.vf = (fd.get("vf") as string) ?? "default";
    return b;
  }

  private fillBuilderForm(b: BuilderState) {
    const f = this.$<HTMLFormElement>(".builder-form");
    f.querySelectorAll<HTMLFieldSetElement>("fieldset.dim").forEach((fs) => {
      const d = fs.dataset.dim as Dimension;
      const exc = b.exc[d] ?? [];
      const vals = new Set([...(b.inc[d] ?? []), ...exc]);
      fs.querySelectorAll("option").forEach((o) => (o.selected = vals.has(o.value)));
      fs.querySelector<HTMLInputElement>(".exclude")!.checked = exc.length > 0;
    });
    const set = (k: string, v: unknown) => {
      const el = f.elements.namedItem(k) as HTMLInputElement | HTMLSelectElement | null;
      if (el) el.value = v == null ? "" : String(v);
    };
    set("vmin", b.vmin);
    set("vmax", b.vmax);
    set("umin", b.umin);
    set("y0", b.y0);
    set("y1", b.y1);
    set("metric", b.metric);
    set("vf", b.vf);
  }

  /** Normalizes state combinations and reflects state in every control. */
  private syncControls() {
    const s = this.state;
    const view = this.currentView();
    // presets and custom views map one metric: offer it and its change
    if (s.v && s.m !== "change") s.m = "count";
    if (s.v || s.m === "teardown" || s.m === "units") s.c = s.v ? s.c : [];
    const metricBtns =
      s.v === "" ? METRICS : [
        { id: "count" as Metric, label: this.layerMetricName(), title: "" },
        { id: "change" as Metric, label: "Change vs. long-run avg", title: METRICS[5].title },
      ];
    this.$(".metric").innerHTML = metricBtns
      .map((x) => `<button role="radio" data-m="${x.id}" aria-checked="${s.m === x.id}"${x.title ? ` title="${esc(x.title)}"` : ""}>${esc(x.label)}</button>`)
      .join("");
    const co = this.$(".change-of");
    co.hidden = !(s.m === "change" && s.v === "");
    co.querySelectorAll("button").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.cv === s.cv)));
    const vp = this.$<HTMLSelectElement>(".view-picker");
    vp.querySelector<HTMLOptionElement>('option[value="custom"]')!.disabled = s.v !== "custom";
    vp.value = s.v;
    this.$(".view-desc").textContent = s.v === "custom" ? "Your custom view (see “Build your own view”)." : (view?.description ?? "");
    const noCats = s.v !== "" || s.m === "teardown" || s.m === "units";
    this.$(".chips").querySelectorAll<HTMLButtonElement>("button").forEach((b) => {
      const on = b.dataset.public ? s.v === "public_projects" : s.c.includes(b.dataset.c!);
      b.setAttribute("aria-pressed", String(on));
      b.disabled = !b.dataset.public && noCats;
    });
    this.$(".geo").querySelectorAll<HTMLButtonElement>("button").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.g === s.g)));
    this.$(".per-acre").hidden = s.g === "hex" || s.m === "change";
    this.$<HTMLInputElement>(".pa").checked = s.pa;
    this.$(".outline-field").hidden = s.g !== "hex";
    this.$<HTMLSelectElement>(".overlay-picker").value = s.ov;
    this.$(".show-layers").querySelectorAll<HTMLInputElement>("input").forEach((cb) => (cb.checked = s.ly.includes(cb.value)));
    if (s.v === "custom" && s.b) {
      this.fillBuilderForm(s.b);
      this.$<HTMLDetailsElement>(".builder").open = true;
    }
    const [t0, t1] = this.window();
    const change = s.m === "change";
    this.timeline?.setPosition(s.t, change ? 12 : s.w, change ? `${monthName(this.manifest.months[s.t].m)}` : windowLabel(this.manifest.months, t0, t1), !change);
    // period flags for the months on screen
    const qs = new Set<number>();
    for (let t = t0; t <= t1; t++) qs.add(this.monthQ[t]);
    const flags = [...qs].map((q) => this.manifest.quarters[q]);
    const notes: string[] = [];
    if (flags.some((q) => q.covid)) notes.push("Activity in this period was affected by COVID-19.");
    if (flags.some((q) => q.transition)) notes.push("The city switched permit systems (Accela → OPAL) around now; dips may reflect the switch, not construction.");
    if (flags.some((q) => q.partial_coverage)) notes.push("Records for part of this period are incomplete.");
    const note = this.$(".period-note");
    if (this.introTimer == null) {
      note.textContent = notes.join(" ");
      note.hidden = !notes.length;
    }
  }

  private currentView(): ViewMeta | undefined {
    return this.manifest.views.find((v) => v.id === this.state.v);
  }

  private layerMetricName(): string {
    const s = this.state;
    if (s.v === "custom") return METRIC_LABEL[s.b?.metric ?? "count"] ?? "Value";
    return METRIC_LABEL[this.currentView()?.metric ?? "count"] ?? "Value";
  }

  // ------------------------------------------------------------------ spec, geography, time

  private spec(): Spec {
    const s = this.state;
    if (s.v === "") {
      const cats = s.m === "teardown" || s.m === "units" ? [] : s.c;
      const of = (f: string) => (cats.length ? cats.map((c) => `${f}.${c}`) : [f]);
      const base = s.m === "change" ? (s.cv === "value" ? "v" : "w") : ({ count: "n", value: "v", weighted: "w", teardown: "td", units: "u" } as const)[s.m];
      const fields = of(base);
      const name = s.m === "change"
        ? `Change in ${s.cv === "value" ? "permit value" : "weighted activity"} vs. long-run average`
        : METRIC_NAME[s.m];
      return {
        id: `main|${s.m}|${s.cv}|${cats.join(",")}`,
        source: "main",
        fields,
        changeFields: fields,
        n: of("n"),
        nv: of("nv"),
        kind: base === "v" ? "money" : base === "w" ? "float" : "int",
        name: cats.length && s.m !== "change" ? `${name}: ${cats.map((c) => CATEGORY_SHORT[c]).join(", ")}` : name,
        official: s.m === "change" && !cats.length ? (s.cv === "value" ? "vchg" : "chg") : null,
        needsCat: cats.length > 0,
        median: false,
        value: base === "v" && s.m !== "change",
      };
    }
    const metric = s.v === "custom" ? (s.b?.metric ?? "count") : (this.currentView()?.metric ?? "count");
    const money = metric === "value_sum" || metric === "value_median";
    const label = METRIC_LABEL[metric] ?? "Value";
    return {
      id: s.v === "custom" ? `custom|${encodeBuilder(s.b!)}` : `view|${s.v}`,
      source: s.v === "custom" ? "custom" : "view",
      fields: ["x"],
      changeFields: ["x"],
      n: ["n"],
      nv: ["nv"],
      kind: money ? "money" : metric === "weighted" ? "float" : "int",
      name: s.m === "change" ? `Change in ${label.toLowerCase()} vs. long-run average` : label,
      official: null,
      needsCat: false,
      median: metric === "value_median",
      value: money && s.m !== "change",
    };
  }

  private geo(): Geo {
    const s = this.state;
    return s.g === "hex" ? (`r${resForZoom(s.z)}` as Geo) : s.g;
  }

  /** [first, last] month of the window on screen (change: the 12 months to its quarter's end). */
  private window(): [number, number] {
    const s = this.state;
    if (s.m === "change") {
      const end = this.lastMonthOf(this.changeQuarter());
      return [Math.max(0, end - 11), end];
    }
    return [Math.max(0, s.t - s.w + 1), s.t];
  }

  /** Change scores are published for complete quarters only (up to as_of_quarter). */
  private changeQuarter(): number {
    const asOf = this.manifest.quarters.findIndex((q) => q.q === this.manifest.as_of_quarter);
    const q = this.monthQ[this.state.t];
    return asOf >= 0 ? Math.min(q, asOf) : q;
  }

  private periodLabel(): string {
    const [t0, t1] = this.window();
    if (this.state.m === "change") return `12 months to ${monthName(this.manifest.months[t1].m)}`;
    return windowLabel(this.manifest.months, t0, t1);
  }

  // ------------------------------------------------------------------ data loading

  private cubeFile(path: string): Promise<Cube> {
    const url = new URL(path, this.base).href;
    let p = this.files.get(url);
    if (!p) {
      p = fetchCubeBuffer(url).then((b) => Cube.from(b));
      p.catch(() => this.files.delete(url));
      this.files.set(url, p);
    }
    return p;
  }

  private core(geo: Geo): Promise<Cube> {
    return this.cubeFile(this.manifest.cubes[geo].core);
  }

  private async withCats(geo: Geo): Promise<Cube> {
    const core = await this.core(geo);
    let p = this.cats.get(geo);
    if (!p) {
      p = fetchCubeBuffer(new URL(this.manifest.cubes[geo].cat, this.base).href).then((b) => core.attach(b));
      p.catch(() => this.cats.delete(geo));
      this.cats.set(geo, p);
    }
    await p;
    return core;
  }

  private engineBase() {
    return new URL(this.getAttribute("engine-base-url") ?? "../duckdb/", this.base);
  }

  private async specCube(spec: Spec, geo: Geo): Promise<Cube> {
    if (spec.source === "main") return spec.needsCat ? this.withCats(geo) : this.core(geo);
    if (spec.source === "view") return this.cubeFile(this.manifest.view_cubes[this.state.v][geo]);
    const b = this.state.b!;
    const key = `${spec.id}|${geo}`;
    let p = this.customs.get(key);
    if (!p) {
      const st = this.$(".builder-status");
      st.textContent = "Loading the query engine and permit records…";
      const t0 = performance.now();
      const parquet = new URL("permits_public.parquet", this.base).href;
      p = this.core(geo).then((like) => customCube(b, this.manifest, geo, like, this.engineBase(), parquet));
      p.then(
        (r) => (st.textContent = `${num(r.permits)} permits matched (${((performance.now() - t0) / 1000).toFixed(1)} s).`),
        (e) => {
          st.textContent = `Could not run this view: ${e instanceof Error ? e.message : e}`;
          this.customs.delete(key);
        },
      );
      this.customs.set(key, p);
    }
    return (await p).cube;
  }

  private areaFC(level: AreaLevel): Promise<FC> {
    let p = this.areaGeo.get(level);
    if (!p) {
      p = fetchJson<FC>(this.base, `areas/${LEVEL_FILE[level]}.json`);
      p.catch(() => this.areaGeo.delete(level));
      this.areaGeo.set(level, p);
    }
    return p;
  }

  /** Geometry for a geography, keyed by its cube's indices, registered with the map. */
  private async ensureGeometry(geo: Geo) {
    if (this.view?.hasGeo(geo)) return;
    const core = await this.core(geo);
    if (geo === "neighborhood" || geo === "npu") {
      const fc = areaFeatures(await this.areaFC(geo), core.index);
      const acres = new Float64Array(core.K);
      for (const f of fc.features) {
        const k = f.id as number;
        const a = (f.properties as unknown as AreaProps).acres;
        if (k < core.K && a > 0) acres[k] = 100 / a;
      }
      this.perAcre.set(geo, acres);
      this.view?.addGeo(geo, fc);
    } else {
      this.view?.addGeo(geo, gridFeatures(core.K, (k) => core.ring(k)));
    }
  }

  private needKey(spec: Spec, geo: Geo) {
    return `${spec.id}|${geo}|${this.state.ov}`;
  }

  private async prepare(spec: Spec, geo: Geo) {
    const [cube, core] = await Promise.all([
      this.specCube(spec, geo),
      this.core(geo),
      this.ensureGeometry(geo),
      this.state.ov && this.state.g === "hex" ? this.ensureGeometry(this.state.ov) : null,
    ]);
    this.resolved.set(`${spec.id}|${geo}`, cube);
    this.resolved.set(`core|${geo}`, core);
  }

  // ------------------------------------------------------------------ map

  private initMap() {
    const s = this.state;
    // The worker is a separate file in MapLibre 6; point at the copy the bundler emitted. Workers
    // must be same-origin, so a component loaded from another host wraps it in a blob module.
    const workerUrl = new URL(maplibreWorkerUrl, import.meta.url);
    setWorkerUrl(
      workerUrl.origin === location.origin
        ? workerUrl.href
        : URL.createObjectURL(new Blob([`import ${JSON.stringify(workerUrl.href)};`], { type: "text/javascript" })),
    );
    this.view = new MapView({
      container: this.$(".map"),
      style: STYLE[this.theme],
      center: [s.lng, s.lat],
      zoom: s.z,
      cooperative: this.embed,
      onHover: (k, pt, tr) => this.tooltip(k, pt, tr),
      onClick: (k) => this.onMapClick(k),
      onStyleReady: () => {
        this.haveKey = "";
        this.render();
      },
    });
    this.view.setInitialTheme(this.theme);
    this.view.setOverlays(s.ly.includes("b"), s.ly.includes("t"));
    this.view.map.on("moveend", () => {
      const map = this.view!.map;
      const c = map.getCenter();
      this.state.z = map.getZoom();
      this.state.lat = c.lat;
      this.state.lng = c.lng;
      if (this.frame && this.geo() !== this.frame.geo) this.render();
      else this.writeHash();
    });
    // the default view's data loads while the basemap style does
    this.prepare(this.spec(), this.geo()).catch(() => {});
  }

  // ------------------------------------------------------------------ render

  private async render() {
    if (!this.manifest || !this.view) return;
    if (this.introTimer != null) {
      // any control change ends the intro at the latest month
      clearInterval(this.introTimer);
      this.introTimer = null;
      this.state.t = this.latestMonth();
    }
    const token = ++this.renderToken;
    this.syncControls();
    if (!this.view.isReady) return; // style.load calls render again
    const spec = this.spec();
    const geo = this.geo();
    const need = this.needKey(spec, geo);
    if (need !== this.haveKey) {
      const slow = window.setTimeout(() => token === this.renderToken && this.showStatus("loading"), 150);
      try {
        await this.prepare(spec, geo);
      } catch (e) {
        window.clearTimeout(slow);
        if (token === this.renderToken) this.showStatus("error", e instanceof Error ? e.message : String(e), () => this.render());
        return;
      }
      window.clearTimeout(slow);
      if (token !== this.renderToken) return;
      this.haveKey = need;
      this.hideStatus();
      if (this.shouldIntro()) {
        this.runIntro();
        return;
      }
    }
    this.draw();
  }

  /** Everything on screen, from cubes already in memory. */
  private draw() {
    const spec = this.spec();
    const geo = this.geo();
    const cubeP = this.loadedCube(spec, geo);
    if (!cubeP) return void this.render();
    const cube = cubeP;
    const s = this.state;
    const [t0, t1] = this.window();
    const q = this.monthQ[t1];
    const change = s.m === "change";
    const area = geo === "neighborhood" || geo === "npu";
    const perAcre = area && s.pa && !change ? (this.perAcre.get(geo) ?? null) : null;

    let vals: Float64Array;
    let labels: Uint8Array | null = null;
    if (change) {
      const ch = this.changeFor(spec, geo, cube);
      vals = new Float64Array(cube.K);
      labels = new Uint8Array(cube.K);
      for (let k = 0; k < cube.K; k++) {
        vals[k] = ch.change[k * cube.Q + q];
        labels[k] = ch.label[k * cube.Q + q];
      }
    } else if (spec.median) {
      const mv = this.medianFor(geo, cube, t0, t1);
      if (!mv) return; // draws again when the query returns
      vals = mv;
    } else {
      vals = cube.sum(spec.fields, t0, t1);
      if (perAcre) for (let k = 0; k < cube.K; k++) vals[k] *= perAcre[k];
    }
    const n = cube.sum(spec.n, t0, t1);
    const nv = cube.sum(spec.nv, t0, t1);
    const cov = new Float64Array(cube.K);
    for (let k = 0; k < cube.K; k++) cov[k] = n[k] > 0 ? nv[k] / n[k] : NaN;

    const scale = change ? changeScale(this.theme) : this.sequential(spec, geo, cube, vals, perAcre);
    const bins = new Int8Array(cube.K).fill(-1);
    const low = spec.value ? new Uint8Array(cube.K) : null;
    for (let k = 0; k < cube.K; k++) {
      const v = vals[k];
      if (change) {
        if (labels![k] === LABEL.new_activity) bins[k] = NEW_BIN;
        else if (labels![k] === LABEL.ratio && Number.isFinite(v)) bins[k] = binIndex(v, CHANGE_BREAKS);
      } else if (v > 0) {
        bins[k] = binIndex(v, scale.breaks);
        if (low && cov[k] < this.manifest.low_value_coverage) low[k] = 1;
      }
    }
    this.frame = { geo, spec, cube, vals, labels, cov, scale, t0, t1, q };
    const v = this.view!;
    const grid = s.g === "hex";
    v.setPalette(scale.colors, scale.newColor);
    v.setHeat(!change);
    v.show(geo, grid && s.ov ? s.ov : null);
    v.paint(geo, bins, low, grid ? bubbleSizes(change || spec.median ? n : vals, change || spec.median ? null : scale.breaks) : null);
    this.syncSelection();
    this.renderLegend();
    this.timeline?.setSeries(this.citywideSeries(spec, geo, cube));
    const shown = bins.reduce((a, b) => a + (b >= 0 ? 1 : 0), 0);
    if (!shown) this.showStatus("empty", change ? "No area has enough history for a change score in this period." : `No ${spec.name.toLowerCase()} in ${this.periodLabel()} for this selection.`);
    else this.hideStatus();
    this.summarize(shown);
    this.writeHash();
    this.scheduleFollowUp();
  }

  /** The spec's cube if it is already in memory (synchronous draws during playback). */
  private loadedCube(spec: Spec, geo: Geo): Cube | null {
    const want = this.needKey(spec, geo);
    if (want !== this.haveKey) return null;
    return this.resolved.get(`${spec.id}|${geo}`) ?? null;
  }
  private resolved = new Map<string, Cube>();

  private changeFor(spec: Spec, geo: Geo, cube: Cube): ChangeAll {
    const key = `${spec.id}|${geo}|${spec.changeFields.join("+")}`;
    let ch = this.changes.get(key);
    if (ch) return ch;
    ch = changeAll(cube.quarterly(spec.changeFields, this.monthQ), cube.K, cube.Q, this.changeCfg);
    if (spec.official) {
      // the published scores (transition quarters normalized by the citywide change)
      const off = cube.quarterValue(spec.official);
      const code = cube.quarterCode(spec.official === "chg" ? "chl" : "vchl");
      if (off && code) ch = { change: off, label: code, base: ch.base };
    }
    this.changes.set(key, ch);
    return ch;
  }

  private medianFor(geo: Geo, cube: Cube, t0: number, t1: number): Float64Array | null {
    const ms = this.manifest.months;
    const key = `${this.spec().id}|${geo}|${t0}|${t1}`;
    const hit = this.medians.get(key);
    if (hit instanceof Float64Array) return hit;
    if (!hit) {
      const p = customMedian(this.state.b!, this.manifest, geo, cube, ms[t0].m, ms[t1].m, this.engineBase(), new URL("permits_public.parquet", this.base).href);
      this.medians.set(key, p);
      p.then(
        (v) => {
          this.medians.set(key, v);
          this.draw();
        },
        () => this.medians.delete(key),
      );
    }
    return null;
  }

  /** Color steps pooled over every window of this length in fully covered months, so a color
   * means the same amount in every period. */
  private sequential(spec: Spec, geo: Geo, cube: Cube, vals: Float64Array, perAcre: Float64Array | null): Scale {
    const s = this.state;
    let br: number[] | undefined;
    if (spec.median) {
      br = breaksFrom(Float64Array.from([...vals].filter((v) => v > 0)));
    } else {
      const key = `${spec.id}|${geo}|${s.w}|${perAcre ? 1 : 0}`;
      br = this.breaks.get(key);
      if (!br) {
        br = breaksFrom(cube.windowSamples(spec.fields, s.w, this.excludedMonths, perAcre));
        this.breaks.set(key, br);
      }
    }
    return sequentialScale(br, this.theme, spec.kind);
  }

  private citywideSeries(spec: Spec, geo: Geo, cube: Cube): Float64Array {
    const key = `${spec.id}|${geo}`;
    let c = this.citywide.get(key);
    if (!c) {
      c = cube.total(spec.median ? spec.nv : spec.changeFields);
      this.citywide.set(key, c);
    }
    return c;
  }

  private syncSelection() {
    const sel = this.state.sel;
    if (!sel) return this.view?.select(null, null);
    const g = this.selGeo(sel);
    const cube = this.resolved.get(`core|${g}`);
    const k = cube?.index.get(this.selKey(sel));
    this.view?.select(g, k ?? null);
  }

  private selGeo(sel: string): Geo {
    if (sel.startsWith("n:")) return "neighborhood";
    if (sel.startsWith("p:")) return "npu";
    return `r${h3Res(sel)}` as Geo;
  }
  private selKey(sel: string) {
    return sel.includes(":") ? sel.slice(2) : sel;
  }
  private selFor(geo: Geo, key: string) {
    return geo === "neighborhood" ? `n:${key}` : geo === "npu" ? `p:${key}` : key;
  }

  /** Detail panel and insights update shortly after the map, never blocking a frame. */
  private scheduleFollowUp() {
    if (this.followUp != null) clearTimeout(this.followUp);
    this.followUp = window.setTimeout(() => {
      this.followUp = null;
      if (this.introTimer != null) return;
      if (this.state.sel) this.renderDetail();
      if (!this.minimal) this.renderInsights();
    }, this.playTimer != null ? 60 : 30);
  }

  // ------------------------------------------------------------------ load-time animation

  private shouldIntro(): boolean {
    const s = this.state;
    return (
      !this.timeGiven &&
      this.introTimer == null &&
      !this.introDone &&
      this.getAttribute("intro") !== "off" &&
      !this.reducedMotion.matches &&
      s.v === "" && s.m === "count" && !s.c.length && !s.sel
    );
  }
  private introDone = false;

  /** Plays the rolling 12-month permit counts from the first full year to the latest month
   * (about 8 s) from the cube already loaded. Any click, drag, wheel or key press skips it. */
  private runIntro() {
    this.introDone = true;
    const cube = this.resolved.get(`${this.spec().id}|${this.geo()}`);
    if (!cube) return this.draw();
    const series = cube.total(["n"]);
    const first = Math.max(0, series.findIndex((v) => v > 0));
    const end = this.latestMonth();
    let t = Math.min(end, first + this.state.w - 1);
    const stop = () => this.stopIntro(true);
    for (const ev of ["pointerdown", "wheel", "keydown"]) this.addEventListener(ev, stop, { once: true, passive: true });
    const stepMs = Math.max(25, Math.min(110, 8000 / Math.max(1, end - t)));
    const note = this.$(".period-note");
    note.hidden = false;
    note.textContent = `Permits issued in the 12 months to each date, since ${this.manifest.months[first].m.slice(0, 4)} · click anywhere to skip`;
    this.state.t = t;
    this.draw();
    this.introTimer = window.setInterval(() => {
      if (t >= end) return this.stopIntro(true);
      t++;
      this.state.t = t;
      this.syncControls();
      this.draw();
    }, stepMs);
  }

  private stopIntro(jumpToEnd: boolean) {
    if (this.introTimer == null) return;
    clearInterval(this.introTimer);
    this.introTimer = null;
    if (jumpToEnd) this.state.t = this.latestMonth();
    this.render();
  }

  // ------------------------------------------------------------------ legend, status, summary

  private renderLegend() {
    const f = this.frame;
    const el = this.$(".legend");
    if (!f) return;
    const sc = f.scale;
    const items = [...sc.legend];
    if (f.spec.value) items.push({ color: "", label: `Fewer than ${pct(this.manifest.low_value_coverage)} of permits list a value`, hatch: true });
    const grid = f.geo.startsWith("r");
    el.classList.toggle("grid", grid);
    const note = grid && usesGradient(this.state.m) ? `<p class="muted legend-note">Zoomed out: shading shows where activity concentrates. Zoom in for circles sized by the value.</p>` : "";
    const s = this.state;
    const scope = s.v === "custom" ? "Custom view" : s.v ? this.currentView()?.label : "All permits";
    const perAcre = (f.geo === "neighborhood" || f.geo === "npu") && s.pa && s.m !== "change";
    const unit = perAcre ? "per 100 acres" : UNIT[f.geo];
    const computed = s.m === "change" && !f.spec.official ? " · computed in your browser" : "";
    el.innerHTML = `<p class="legend-title">${esc(f.spec.name)}</p>
      <p class="muted legend-scope">${esc(scope ?? "")} · ${esc(this.periodLabel())} · ${unit}${computed}</p>
      ${sc.legend.length ? "" : `<p class="muted">No values to show.</p>`}
      <ul>${items.map((i) => `<li><span class="sw${i.hatch ? " hatch" : ""}" style="${i.color ? `background:${i.color}` : ""}"></span>${esc(i.label)}</li>`).join("")}</ul>
      ${note}
      ${this.overlayLegend()}`;
    this.style.setProperty("--legend-h", `${el.offsetHeight}px`);
  }

  private overlayLegend(): string {
    if (!this.state.ly.length) return "";
    const items: string[] = [];
    if (this.state.ly.includes("b"))
      items.push(`<li><i class="sw-line beltline"></i>BeltLine (open)</li><li><i class="sw-line beltline planned"></i>BeltLine (planned)</li>`);
    if (this.state.ly.includes("t"))
      items.push(`<li><i class="sw-line rail"></i>MARTA rail <i class="sw-dot"></i>station</li><li><i class="sw-line rail dashed"></i>Streetcar</li>`);
    return `<ul class="legend-overlays">${items.join("")}</ul>`;
  }

  private showStatus(kind: "loading" | "empty" | "error", msg = "", retry?: () => void) {
    const el = this.$(".status");
    if (!el) return;
    el.hidden = false;
    el.className = `status ${kind}`;
    if (kind === "loading") el.innerHTML = `<div class="skeleton" aria-hidden="true"></div><p>Loading permit data…</p>`;
    else if (kind === "empty") el.innerHTML = `<p>${esc(msg || "No issued permits in this period for this selection.")}</p>`;
    else {
      el.innerHTML = `<p>Couldn't load the map data.</p><p class="muted">${esc(msg)}</p><button class="btn primary retry">Try again</button>`;
      el.querySelector(".retry")!.addEventListener("click", () => {
        this.hideStatus();
        retry?.();
      });
    }
  }

  private hideStatus() {
    const el = this.$(".status");
    if (el) el.hidden = true;
  }

  private fmt(v: number | null | undefined, kind: Kind = this.frame?.spec.kind ?? "int"): string {
    if (this.state.m === "change") return ratio(v);
    return kind === "money" ? money(v) : kind === "float" ? num(v, 1) : num(v);
  }

  private keyName(geo: Geo, cube: Cube, k: number): string {
    if (geo === "neighborhood") return cube.keys[k];
    if (geo === "npu") return `NPU ${cube.keys[k]}`;
    const l = this.resolved.get(`core|${geo}`)?.label(k);
    return l ? `Near ${l}` : "Grid cell";
  }

  private ranked(): { k: number; v: number }[] {
    const f = this.frame;
    if (!f) return [];
    const out: { k: number; v: number }[] = [];
    for (let k = 0; k < f.cube.K; k++) {
      const v = f.vals[k];
      if (!Number.isFinite(v) || (f.labels ? f.labels[k] !== LABEL.ratio : !(v > 0))) continue;
      out.push({ k, v });
    }
    return out.sort((a, b) => b.v - a.v);
  }

  private summarize(shown: number) {
    const f = this.frame!;
    const top = this.ranked()[0];
    this.$(".summary").textContent =
      `${f.spec.name}, ${this.periodLabel()}: ${shown} areas shown.` +
      (top ? ` Highest: ${this.fmt(top.v)} (${this.keyName(f.geo, f.cube, top.k)}).` : "");
  }

  // ------------------------------------------------------------------ insights

  /** Neutral, ranked facts about the period on screen, at neighborhood level. */
  private async renderInsights() {
    const el = this.$(".insights-body");
    const s = this.state;
    const spec = this.spec();
    const token = this.renderToken;
    let cube: Cube;
    try {
      await this.ensureGeometry("neighborhood");
      cube = await this.specCube(spec, "neighborhood");
      this.resolved.set(`${spec.id}|neighborhood`, cube);
    } catch {
      el.innerHTML = `<p class="muted">Couldn't load neighborhood totals.</p>`;
      return;
    }
    if (token !== this.renderToken && this.playTimer == null) return;
    const [t0, t1] = this.window();
    const name = (k: number) => cube.keys[k];
    const item = (k: number, val: string, sub = "") =>
      `<li><button class="link" data-sel="${esc(`n:${cube.keys[k]}`)}">${esc(name(k))}</button><span class="num">${val}${sub ? `<small> ${sub}</small>` : ""}</span></li>`;
    const list = (title: string, rows: string[]) => (rows.length ? `<h4>${esc(title)}</h4><ol class="ins">${rows.join("")}</ol>` : "");
    const parts: string[] = [];
    const ch = this.changeFor(spec, "neighborhood", cube);
    const q = this.changeQuarter();
    const chg = new Float64Array(cube.K);
    for (let k = 0; k < cube.K; k++) chg[k] = ch.label[k * cube.Q + q] === LABEL.ratio ? ch.change[k * cube.Q + q] : NaN;
    if (s.m === "change") {
      const above = topN(chg, 5, (k) => chg[k] > 1);
      const belowVals = chg.map((v) => (Number.isFinite(v) && v < 1 ? 1 / v : NaN));
      const below = topN(belowVals, 5);
      parts.push(`<p class="ins-head">${esc(this.periodLabel())}, compared with each neighborhood's own long-run average.</p>`);
      parts.push(list("Furthest above their average", above.map((r) => item(r.k, ratio(r.value)))));
      parts.push(list("Furthest below their average", below.map((r) => item(r.k, ratio(chg[r.k])))));
    } else {
      const w = t1 - t0 + 1;
      const fields = spec.median ? spec.n : spec.fields;
      const kind: Kind = spec.median ? "int" : spec.kind;
      const label = spec.median ? "Permits with a value" : spec.name;
      const cur = cube.sum(fields, t0, t1);
      const hasPrev = t0 - w >= 0;
      const prev = hasPrev ? cube.sum(fields, t0 - w, t1 - w) : null;
      const total = cur.reduce((a, b) => a + b, 0);
      const prevTotal = prev ? prev.reduce((a, b) => a + b, 0) : 0;
      const f = (v: number) => (kind === "money" ? money(v) : kind === "float" ? num(v, 1) : num(v));
      const wName = w === 1 ? "month" : `${w} months`;
      const delta = prev && prevTotal > 0 && total > 0 ? ` (${total >= prevTotal ? "+" : "−"}${pct(Math.abs(total / prevTotal - 1))} vs. the previous ${wName})` : "";
      const partial = (a: number, b: number) => {
        for (let t = Math.max(0, a); t <= b; t++) if (this.excludedMonths[t]) return true;
        return false;
      };
      const caveat = partial(t0, t1) || (prev && partial(t0 - w, t1 - w)) ? `<p class="muted small">Part of this comparison falls in months with incomplete records.</p>` : "";
      if (spec.value && total === 0)
        parts.push(`<p class="muted small">No permits in this period list a value. Values are missing for most permits from about 2014 to 2022 (see methodology).</p>`);
      parts.push(`<p class="ins-head"><strong>${f(total)}</strong> ${esc(label.toLowerCase())} citywide, ${esc(this.periodLabel())}${delta}.</p>${caveat}`);
      parts.push(list(`Most ${label.toLowerCase()}`, topN(cur, 5).map((r) => item(r.k, f(r.value)))));
      if (prev) {
        const fmtMove = (r: { k: number; value: number; prev?: number }) =>
          item(r.k, r.value >= 2 ? ratio(r.value) : `${r.value >= 1 ? "+" : "−"}${pct(Math.abs(r.value - 1))}`, `${f(r.prev ?? 0)} → ${f(cur[r.k])}`);
        if (total > 0) {
          parts.push(list(`Biggest increase vs. previous ${wName}`, movers(cur, prev, 5, 1).map(fmtMove)));
          parts.push(list(`Biggest decrease vs. previous ${wName}`, movers(cur, prev, 5, -1).map(fmtMove)));
        }
      }
      if (!spec.median) {
        const above = topN(chg, 3, (k) => chg[k] > 1);
        parts.push(list(`${label} vs. their long-run average (12 months to ${monthName(this.manifest.months[this.lastMonthOf(q)].m)})`, above.map((r) => item(r.k, ratio(r.value)))));
      }
    }
    el.innerHTML = parts.join("") || `<p class="muted">Nothing to rank in this period.</p>`;
  }

  // ------------------------------------------------------------------ interaction

  private tooltip(k: number | null, pt: { x: number; y: number } | null, tr: { properties: Record<string, unknown> } | null) {
    const tip = this.$(".tip");
    const f = this.frame;
    if (!pt || (k == null && !tr) || !f) {
      tip.hidden = true;
      return;
    }
    let html = "";
    if (tr) {
      const p = tr.properties as { kind: string; name: string; built?: boolean; status?: string; miles?: number };
      const detail =
        p.kind === "beltline" ? `BeltLine trail · ${p.built ? "open" : (p.status ?? "planned").toLowerCase()}${p.miles ? ` · ${p.miles} mi` : ""}`
        : p.kind === "station" ? "MARTA rail station"
        : p.kind === "streetcar" ? "Atlanta Streetcar"
        : "MARTA heavy rail";
      html = `<strong>${esc(p.name)}</strong><br>${esc(detail)}`;
    }
    if (k != null && k < f.cube.K) {
      const v = f.vals[k];
      const lab = f.labels?.[k];
      const val =
        lab === LABEL.new_activity ? "New activity (little history)"
        : lab === LABEL.no_activity ? "No recent activity"
        : lab === LABEL.insufficient ? "Not enough history"
        : this.fmt(v);
      let extra = "";
      const core = this.resolved.get(`core|${f.geo}`);
      if (core) {
        const n = core.sum(["n"], f.t0, f.t1)[k];
        const vs = core.sum(["v"], f.t0, f.t1)[k];
        const nv = core.sum(["nv"], f.t0, f.t1)[k];
        extra = `<br><span class="muted">All permits: ${num(n)} · ${money(vs)}${n ? ` (value on ${pct(nv / n)})` : ""}</span>`;
      }
      html += `${html ? "<hr>" : ""}<strong>${esc(this.keyName(f.geo, f.cube, k))}</strong><br>${esc(f.spec.name)}: <strong>${esc(val)}</strong>${extra}`;
    }
    tip.innerHTML = html;
    tip.hidden = false;
    const W = this.clientWidth;
    const x = pt.x + 14 + 260 > W ? pt.x - 14 - Math.min(260, tip.offsetWidth) : pt.x + 14;
    tip.style.transform = `translate(${Math.max(4, x)}px, ${Math.max(4, pt.y + 14)}px)`;
  }

  private onMapClick(k: number | null) {
    const f = this.frame;
    if (k == null || !f || k >= f.cube.K) return this.select(null);
    this.select(this.selFor(f.geo, f.cube.keys[k]));
  }

  private select(sel: string | null) {
    this.state.sel = sel;
    this.writeHash();
    this.syncSelection();
    this.renderDetail();
  }

  private async selectAndFly(sel: string) {
    const geo = this.selGeo(sel);
    if (geo === "neighborhood" || geo === "npu") {
      if (this.state.g === "hex" && this.state.ov !== geo) {
        this.state.ov = geo;
        this.render();
      }
      await this.flyToArea(geo, this.selKey(sel), false);
    }
    this.select(sel);
  }

  private async flyToArea(level: AreaLevel, name: string, select = true) {
    if (!name) return;
    const fc = await this.areaFC(level);
    const f = fc.features.find((x: Feature) => (x.properties as unknown as AreaProps).name.toLowerCase() === name.trim().toLowerCase());
    if (!f) return;
    this.view?.fitBounds(bounds(f.geometry), !this.reducedMotion.matches);
    if (select) {
      if (this.state.g === "hex" && !this.state.ov) {
        this.state.ov = level;
        this.render();
      }
      this.select(this.selFor(level, (f.properties as unknown as AreaProps).name));
    }
  }

  private togglePlay() {
    if (this.playTimer != null) return this.stopPlay();
    this.stopIntro(false);
    const last = this.manifest.months.length - 1;
    if (this.state.t >= last) this.state.t = 0;
    this.timeline?.setPlaying(true);
    // about 0.8 s per quarter, one month at a time
    this.playTimer = window.setInterval(() => {
      if (this.state.t >= last) return this.stopPlay();
      this.state.t++;
      this.syncControls();
      this.draw();
    }, this.reducedMotion.matches ? 800 : 270);
  }

  private stopPlay() {
    if (this.playTimer == null) return;
    clearInterval(this.playTimer);
    this.playTimer = null;
    this.timeline?.setPlaying(false);
    this.scheduleFollowUp();
  }

  private async copyLink() {
    const url = this.shareUrl();
    const btn = this.$(".copy-link");
    try {
      await navigator.clipboard.writeText(url);
      btn.textContent = "Link copied";
    } catch {
      prompt("Copy this link:", url);
    }
    setTimeout(() => (btn.textContent = "Copy link to this view"), 2000);
  }

  private showTable() {
    const f = this.frame;
    if (!f) return;
    const d = this.$<HTMLDialogElement>(".table-dialog");
    const rows = this.ranked()
      .slice(0, 25)
      .map((r) => ({ key: this.selFor(f.geo, f.cube.keys[r.k]), name: this.keyName(f.geo, f.cube, r.k), value: this.fmt(r.v), cov: f.cov?.[r.k] }));
    d.innerHTML = `<form method="dialog" class="table-wrap">
      <header class="row"><h2>Top ${rows.length} · ${esc(f.spec.name)} · ${esc(this.periodLabel())}</h2><button class="icon" aria-label="Close">✕</button></header>
      <table><thead><tr><th scope="col">#</th><th scope="col">Area</th><th scope="col" class="num">${esc(this.state.m === "change" ? "Change" : "Value")}</th>${f.spec.value ? `<th scope="col" class="num">Value listed</th>` : ""}</tr></thead>
      <tbody>${rows.map((r, i) => `<tr><td>${i + 1}</td><td><button type="button" class="link" data-key="${esc(r.key)}">${esc(r.name)}</button></td><td class="num">${esc(r.value)}</td>${f.spec.value ? `<td class="num">${pct(r.cov)}</td>` : ""}</tr>`).join("")}</tbody></table>
      ${rows.length ? "" : "<p>No areas with data for this selection.</p>"}
    </form>`;
    d.querySelectorAll<HTMLButtonElement>("button.link").forEach((b) =>
      b.addEventListener("click", () => {
        d.close();
        const key = b.dataset.key!;
        if (!key.includes(":")) {
          const core = this.resolved.get(`core|${f.geo}`);
          const k = core?.index.get(key);
          if (core?.vertices && k != null) {
            const ring = core.ring(k);
            const c = ring.slice(0, 6).reduce((a, p) => [a[0] + p[0] / 6, a[1] + p[1] / 6], [0, 0]);
            this.view?.map.easeTo({ center: c as [number, number], duration: this.reducedMotion.matches ? 0 : 600 });
          }
          this.select(key);
        } else this.selectAndFly(key);
      }),
    );
    d.showModal();
  }

  // ------------------------------------------------------------------ detail panel

  private async renderDetail() {
    const panel = this.$(".detail");
    const sel = this.state.sel;
    if (!sel) {
      panel.hidden = true;
      panel.innerHTML = "";
      return;
    }
    panel.hidden = false;
    if (!panel.innerHTML) panel.innerHTML = `<div class="skeleton tall" aria-hidden="true"></div>`;
    const token = ++this.detailToken;
    try {
      const html = await this.detailHtml(sel);
      if (token !== this.detailToken) return;
      const keepScroll = panel.scrollTop;
      panel.innerHTML = html.html;
      panel.scrollTop = keepScroll;
      html.after(panel);
      panel.querySelector(".close")?.addEventListener("click", () => this.select(null));
    } catch (e) {
      if (token !== this.detailToken) return;
      panel.innerHTML = `<button class="icon close" aria-label="Close details">✕</button><p>Couldn't load details.</p><p class="muted">${esc(String(e))}</p><button class="btn retry">Try again</button>`;
      panel.querySelector(".retry")?.addEventListener("click", () => this.renderDetail());
      panel.querySelector(".close")?.addEventListener("click", () => this.select(null));
    }
  }
  private detailToken = 0;

  private async detailHtml(sel: string): Promise<{ html: string; after: (panel: HTMLElement) => void }> {
    const geo = this.selGeo(sel);
    const key = this.selKey(sel);
    const area = geo === "neighborhood" || geo === "npu";
    const spec = this.spec();
    const [core, cube] = await Promise.all([this.core(geo), this.specCube(spec, geo)]);
    this.resolved.set(`core|${geo}`, core);
    const k = core.index.get(key);
    const close = `<button class="icon close" aria-label="Close details">✕</button>`;
    const title = area ? (geo === "npu" ? `NPU ${key}` : key) : `Near ${(k != null && core.label(k)) || "this grid cell"}`;
    const sub = area ? (geo === "npu" ? "Neighborhood Planning Unit" : "Neighborhood") : `Grid cell, ${UNIT[geo].replace(/per grid cell \((.*)\)/, "$1")}`;
    if (k == null)
      return { html: `${close}<h2>${esc(title)}</h2><p class="muted">${sub}</p><p>No counted permits recorded here.</p>${this.stampHtml()}`, after: () => {} };
    const [t0, t1] = this.window();
    const q = this.monthQ[t1]; // the quarter on the sparkline
    const cq = this.changeQuarter(); // the latest complete quarter for change scores
    const s = this.state;
    const ch = this.changeFor(spec, geo, cube);
    // headline stat for the metric on the map
    let big: string;
    if (s.m === "change") {
      const lab = ch.label[k * cube.Q + cq];
      big = lab === LABEL.new_activity ? "New activity" : lab === LABEL.ratio ? ratio(ch.change[k * cube.Q + cq]) : "–";
    } else if (spec.median) {
      big = money(this.medianFor(geo, cube, t0, t1)?.[k]);
    } else big = this.fmt(cube.sum(spec.fields, t0, t1)[k]);
    const sum = (fl: string) => core.sum([fl], t0, t1)[k];
    const n = sum("n");
    const v = sum("v");
    const nv = sum("nv");
    const off = core.quarterValue("chg")?.[k * core.Q + cq];
    const offL = core.quarterCode("chl")?.[k * core.Q + cq];
    let acres = "";
    if (area) {
      const fc = await this.areaFC(geo);
      const a = (fc.features.find((x: Feature) => (x.properties as unknown as AreaProps).name === key)?.properties as unknown as AreaProps | undefined)?.acres;
      if (a) acres = `<div><dt>Value per acre</dt><dd>${money(v / a)}</dd></div>`;
    }
    const facts = `<h3>${esc(this.periodLabel())}</h3><dl class="facts">
      <div><dt>Permits</dt><dd>${num(n)}</dd></div>
      <div><dt>Permit value</dt><dd>${nv ? `${money(v)}<small> (listed on ${pct(nv / n)})</small>` : `–<small> (no values listed)</small>`}</dd></div>
      <div><dt>Teardown → rebuild</dt><dd>${num(sum("td"))}</dd></div>
      <div><dt>Housing units added</dt><dd>${num(sum("u"))}</dd></div>
      <div><dt>Change vs. long-run avg</dt><dd>${offL === LABEL.new_activity ? "New activity" : ratio(off)}<small> (12 mo to ${esc(monthName(this.manifest.months[this.lastMonthOf(cq)].m))})</small></dd></div>
      ${acres}
    </dl>`;
    // permit mix (category split loads on demand)
    let mix = "";
    try {
      const cc = await this.withCats(geo);
      const counts = this.manifest.categories.map((c) => ({ c, n: cc.sum([`n.${c}`], t0, t1)[k] }));
      const total = counts.reduce((a, b) => a + b.n, 0) || 1;
      mix = `<h3>Permit mix</h3><ul class="mix">${counts
        .map(({ c, n: cn }) => `<li><span class="mix-label">${esc(CATEGORY_SHORT[c])}</span><span class="bar"><i style="width:${(cn / total) * 100}%;background:${CATEGORY_COLORS[this.theme][c]}"></i></span><span class="num">${num(cn)}</span></li>`)
        .join("")}</ul>`;
    } catch {
      /* the mix is optional */
    }
    // top projects
    const year = this.manifest.months[t1].m.slice(0, 4);
    let projects: Record<string, Project[]> = {};
    try {
      if (area) projects = (await fetchJson<{ projects: Record<string, Project[]> }>(this.base, `area_detail/${geo}/${this.slug(key)}.json`)).projects;
      else {
        const parent = core.parent(k);
        const file = parent ? await fetchJson<Record<string, Record<string, { projects: Record<string, Project[]> }>>>(this.base, `detail/${parent}.json`) : {};
        projects = file[geo]?.[key]?.projects ?? {};
      }
    } catch {
      /* no projects file: nothing listed */
    }
    // sparkline: quarterly series of what the map shows, with its long-run average
    const sk = s.m === "change" ? (spec.source === "main" ? (s.cv === "value" ? "money" : "float") : spec.kind) : spec.kind;
    const series = spec.median ? null : cube.quarterly(s.m === "change" ? spec.changeFields : spec.fields, this.monthQ).subarray(k * cube.Q, (k + 1) * cube.Q);
    const label = s.m === "change" ? (spec.source === "main" ? (s.cv === "value" ? "Permit value" : "Weighted activity") : this.layerMetricName()) : spec.name;
    const html = `${close}
      <h2>${esc(title)}</h2>
      <p class="muted">${esc(sub)}</p>
      <div class="stat"><span class="big">${esc(big)}</span><span class="muted">${esc(spec.name)} · ${esc(this.periodLabel())}</span></div>
      <div class="spark-slot"></div>
      ${facts}${mix}${this.projectsHtml(projects, year)}${this.stampHtml()}`;
    const fmt = (x: number | null) => (sk === "money" ? money(x) : sk === "float" ? num(x, 1) : num(x));
    return {
      html,
      after: (panel) => {
        const slot = panel.querySelector(".spark-slot");
        if (!slot || !series) return slot?.remove();
        const base = ch.base[k * cube.Q + q];
        slot.replaceWith(
          sparkline({
            values: Array.from(series),
            quarters: this.manifest.quarters,
            selected: q,
            baseline: Number.isFinite(base) ? base : null,
            fmt,
            title: `${label} by quarter`,
            onPick: (i) => {
              this.state.t = this.lastMonthOf(i);
              this.render();
            },
          }),
        );
        const fig = panel.querySelector(".spark");
        if (fig) {
          const cap = document.createElement("p");
          cap.className = "muted spark-key";
          cap.innerHTML = `${esc(label)} by quarter. <span class="k covid"></span>COVID-19 <span class="k transition"></span>System migration <span class="k partial"></span>Incomplete records <span class="k ref"></span>Long-run average`;
          fig.before(cap);
        }
      },
    };
  }

  private slug(name: string) {
    return name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  }

  private projectsHtml(projects: Record<string, Project[]>, year: string): string {
    const list = projects[year] ?? [];
    if (!list.length) return `<h3>Top projects, ${year}</h3><p class="muted">No permits with a listed value this year.</p>`;
    return `<h3>Top projects by value, ${year}</h3><ol class="projects">${list
      .map(
        ([date, cat, value, desc, loc]) =>
          `<li><div class="p-head"><strong>${money(value)}</strong><span class="tag" style="--sw:${CATEGORY_COLORS[this.theme][cat]}">${esc(CATEGORY_SHORT[cat] ?? cat)}</span><span class="muted">${esc(date)}</span></div>
          ${desc ? `<p>${esc(desc)}</p>` : ""}${loc ? `<p class="muted">${esc(loc)}</p>` : ""}</li>`,
      )
      .join("")}</ol>`;
  }

  private stampHtml(): string {
    const href = this.getAttribute("methodology-url") ?? new URL("../methodology.html", this.base).href;
    return `<p class="stamp muted">Data through ${esc(this.manifest.data_through)} · <a href="${esc(href)}" target="_blank" rel="noopener">How this is calculated</a></p>`;
  }
}

if (!customElements.get("atl-permit-map")) customElements.define("atl-permit-map", AtlPermitMap);

/** Bubble area proportional to the value; full size (touching neighbors) at twice the top
 * color break, or without breaks at the 98th percentile of nonzero values. */
function bubbleSizes(vals: Float64Array, breaks: number[] | null): Float32Array {
  let ref = breaks && breaks.length ? 2 * breaks[breaks.length - 1] : 0;
  if (!(ref > 0)) {
    const nz = Array.from(vals).filter((v) => v > 0).sort((a, b) => a - b);
    ref = nz.length ? nz[Math.min(nz.length - 1, Math.floor(nz.length * 0.98))] : 1;
  }
  const out = new Float32Array(vals.length);
  for (let k = 0; k < vals.length; k++) {
    const v = vals[k];
    out[k] = v > 0 ? Math.round(Math.min(1, v / ref) * 1000) / 1000 : 0;
  }
  return out;
}

/** Metrics drawn as a gradient when zoomed out (everything but change scores). */
const usesGradient = (m: string) => m !== "change";
