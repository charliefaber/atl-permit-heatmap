/**
 * <atl-permit-map>: the explorer as a self-contained web component (shadow DOM).
 *
 * Attributes: data-base-url, quarter, metric, height, theme (auto|light|dark),
 * controls (full|minimal), embed (boolean: iframe chrome), sync-url (boolean: mirror the view
 * state in location.hash), engine-base-url (DuckDB-WASM files; default ../duckdb/ from the data).
 */
import * as maplibregl from "maplibre-gl";
import maplibreCss from "maplibre-gl/dist/maplibre-gl.css?inline";
import maplibreWorkerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";
import { MapboxOverlay } from "@deck.gl/mapbox";
import { H3HexagonLayer } from "@deck.gl/geo-layers";
import { GeoJsonLayer } from "@deck.gl/layers";
import { FillStyleExtension, PathStyleExtension } from "@deck.gl/extensions";
import { cellToLatLng, cellToParent, getResolution } from "h3-js";
import css from "./styles.css?inline";
import { fetchJson } from "./data";
import { CATEGORY_COLORS, changeScale, hexToRgba, quantileBreaks, sequentialScale, type Scale, type Theme } from "./color";
import { CATEGORY_LABEL, CATEGORY_SHORT, esc, money, num, pct, quarterLabel, ratio } from "./format";
import { sparkline } from "./sparkline";
import {
  BUILDER_METRICS, DIMENSIONS, METRIC_LABEL, changeSeries, decodeBuilder, emptyBuilder, encodeBuilder, runBuilder,
  type BuilderState, type CustomLayer, type Dimension,
} from "./builder";
import type { Cell, HexDetail, HexFile, Manifest, Project, SeriesFile, ViewFile, ViewMeta } from "./types";

type Metric = "count" | "value" | "weighted" | "change";
type ChangeOf = "activity" | "value";
type Res = 7 | 8 | 9;
type Overlay = "" | "neighborhood" | "npu";

interface State {
  t: number; // month index into manifest.months (the time slider)
  q: number; // quarter index of that month (change scores, detail series)
  m: Metric;
  cv: ChangeOf;
  c: string[];
  v: string; // "" = all permits, a view id, or "custom"
  b: BuilderState | null;
  sel: string | null; // h3 index, or "n:Name" / "p:Name" for an area
  ov: Overlay;
  ly: string[]; // map overlays shown: "b" BeltLine, "t" MARTA rail + streetcar
  z: number;
  lat: number;
  lng: number;
}

interface AreaFeature {
  type: "Feature";
  geometry: { type: string; coordinates: unknown };
  properties: {
    name: string;
    slug: string;
    npu: string | null;
    acres: number;
    series: Record<string, (number | null)[]> | null;
  };
}
interface TransitFeature {
  type: "Feature";
  geometry: { type: string; coordinates: unknown };
  properties: { kind: "rail" | "streetcar" | "beltline" | "station"; name: string; line?: string; status?: string; built?: boolean; miles?: number };
}
const DEFAULT_LAYERS = ["b", "t"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

interface AreaCollection {
  type: "FeatureCollection";
  features: AreaFeature[];
}

const CENTER: [number, number] = [-84.41, 33.765];
const ZOOM = 11;
/** r7 (~5 km²) when zoomed far out, r8 (~0.7 km²) for the city, r9 (~0.1 km²) for neighborhoods. */
const resForZoom = (z: number): Res => (z < 10 ? 7 : z < 12 ? 8 : 9);
const HEX_SIZE: Record<Res, string> = { 7: "about 5 km²", 8: "about 0.7 km²", 9: "about 0.1 km²" };
const STYLE: Record<Theme, string> = {
  light: "https://tiles.openfreemap.org/styles/positron",
  dark: "https://tiles.openfreemap.org/styles/dark",
};
const METRICS: { id: Metric; label: string }[] = [
  { id: "count", label: "Permits" },
  { id: "value", label: "Permit value ($)" },
  { id: "weighted", label: "Weighted activity" },
  { id: "change", label: "Change vs. long-run avg" },
];
const LEVEL_FILE: Record<Exclude<Overlay, "">, string> = { neighborhood: "neighborhoods", npu: "npu" };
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

function hatchAtlas(): HTMLCanvasElement {
  const c = document.createElement("canvas");
  c.width = c.height = 32;
  const g = c.getContext("2d")!;
  g.strokeStyle = "#000";
  g.lineWidth = 2;
  for (const o of [-32, 0, 32]) {
    g.beginPath();
    g.moveTo(o, 32);
    g.lineTo(o + 32, 0);
    g.stroke();
  }
  return c;
}

export class AtlPermitMap extends HTMLElement {
  static observedAttributes = ["quarter", "month", "metric", "theme", "height", "controls", "embed"];

  private root: ShadowRoot;
  private manifest!: Manifest;
  private base!: URL;
  private map?: maplibregl.Map;
  private overlay?: MapboxOverlay;
  private state!: State;
  private theme: Theme = "light";
  private res: Res = 8;
  private cells: Cell[] = [];
  private scale: Scale | null = null;
  private scaleKey = "";
  private hexFile: HexFile | null = null;

  private custom: CustomLayer | null = null;
  private customKey = "";
  private hexNames: Record<string, Record<string, string>> = {};
  private areas: Partial<Record<Exclude<Overlay, "">, AreaCollection>> = {};
  private city: unknown = null;
  private transit: { type: "FeatureCollection"; features: TransitFeature[] } | null = null;
  private renderToken = 0;
  private playTimer: number | null = null;
  private reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
  private darkQuery = matchMedia("(prefers-color-scheme: dark)");
  private atlas = hatchAtlas();
  private started = false;
  private $ = <T extends Element = HTMLElement>(sel: string) => this.root.querySelector(sel) as T;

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

  attributeChangedCallback(name: string) {
    if (!this.started) return;
    if (name === "height") this.applyHeight();
    if (name === "theme") this.onThemeChange();
    if (name === "controls") this.root.querySelector(".app")?.classList.toggle("minimal", this.minimal);
    if (name === "embed") this.root.querySelector(".app")?.classList.toggle("embed", this.embed);
    if ((name === "quarter" || name === "month" || name === "metric") && this.manifest) {
      this.state = { ...this.state, ...this.stateFromAttributes() };
      this.syncControls();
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
    this.scaleKey = "";
    this.map?.setStyle(STYLE[t]);
    this.render();
  }

  private wasNarrow = false;
  private onResize() {
    const narrow = this.clientWidth < 640;
    this.$(".app").classList.toggle("narrow", narrow);
    if (narrow && !this.wasNarrow) {
      // start with the map visible on phones; the ☰ button opens the controls
      this.$(".controls").classList.add("collapsed");
      this.$(".toggle-controls").setAttribute("aria-expanded", "false");
    }
    this.wasNarrow = narrow;
    if (this.embed) this.postHeight();
  }

  private postHeight() {
    if (window.parent !== window)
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
      <fieldset class="show-layers" aria-label="Map overlays">
        <span class="muted">Show</span>
        <label><input type="checkbox" value="b"> <i class="sw-line beltline"></i>BeltLine</label>
        <label><input type="checkbox" value="t"> <i class="sw-line rail"></i>MARTA rail &amp; streetcar</label>
      </fieldset>
      <div class="row full-only">
        <label class="field">Outlines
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
      <details class="builder full-only">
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
  <div class="timeline panel">
    <button class="icon play" aria-label="Play through the months">▶</button>
    <div class="track">
      <div class="bands" aria-hidden="true"></div>
      <input class="slider" type="range" min="0" max="0" step="1" aria-label="Quarter">
      <div class="years" aria-hidden="true"></div>
    </div>
    <div class="qlabel" aria-hidden="true"></div>
  </div>
  <p class="period-note" role="status"></p>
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
      if (!this.manifest.months?.length) throw new Error("The map data is from an older version; reload the page.");
    } catch (e) {
      this.showStatus("error", String(e), () => this.boot());
      return;
    }
    try {
      this.state = this.initialState();
      this.buildControls();
      this.initMap();
    } catch (e) {
      // e.g. a cached manifest from an older build: fail visibly instead of loading forever
      this.showStatus("error", e instanceof Error ? e.message : String(e), () => location.reload());
      return;
    }
    fetchJson<Record<string, Record<string, string>>>(this.base, "hex_names.json")
      .then((x) => (this.hexNames = x))
      .catch(() => {});
    fetchJson<{ type: "FeatureCollection"; features: TransitFeature[] }>(this.base, "areas/transit.json")
      .then((x) => {
        this.transit = x;
        this.updateLayers();
        this.renderLegend();
      })
      .catch(() => {});
    fetchJson(this.base, "areas/city.json")
      .then((x) => {
        this.city = x;
        this.updateLayers();
      })
      .catch(() => {});
    if (this.state.ov) this.loadAreas(this.state.ov);
    if (this.hasAttribute("sync-url")) window.addEventListener("hashchange", () => this.onHashChange());
  }

  private stateFromAttributes(): Partial<State> {
    const out: Partial<State> = {};
    const t = this.periodIndex(this.getAttribute("month") ?? this.getAttribute("quarter"));
    if (t >= 0) Object.assign(out, { t, q: this.manifest.months[t].qi });
    const m = this.getAttribute("metric");
    if (m === "value_change") {
      out.m = "change";
      out.cv = "value";
    } else if (m && METRICS.some((x) => x.id === m)) out.m = m as Metric;
    return out;
  }

  private initialState(): State {
    const t = this.latestMonth();
    const s: State = {
      t,
      q: this.manifest.months[t].qi,
      m: "count",
      cv: "activity",
      c: [],
      v: "",
      b: null,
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
    if (t >= 0) Object.assign(out, { t, q: this.manifest.months[t].qi });
    const m = p.get("m");
    if (m && METRICS.some((x) => x.id === m)) out.m = m as Metric;
    if (p.get("cv") === "value") out.cv = "value";
    const c = p.get("c");
    if (c) out.c = c.split(",").map(this.catFromShort).filter((x): x is string => !!x);
    const v = p.get("v");
    if (v && (v === "custom" || this.manifest.views.some((x) => x.id === v))) out.v = v;
    const b = p.get("b");
    if (b) out.b = decodeBuilder(b);
    if (out.v === "custom" && !out.b) out.v = "";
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

  private setT(t: number) {
    this.state.t = t;
    this.state.q = this.manifest.months[t].qi;
  }

  private monthLabel(t = this.state.t): string {
    const [y, mo] = this.manifest.months[t].m.split("-");
    return `${MONTHS[Number(mo) - 1]} ${y}`;
  }

  private catShort(c: string) {
    return ({ NEW_CONSTRUCTION: "new", DEMOLITION: "demo", MAJOR_RENOVATION: "reno", ADDITION: "add", TRADE: "trade", OTHER: "other" } as Record<string, string>)[c];
  }
  private catFromShort = (s: string) =>
    ({ new: "NEW_CONSTRUCTION", demo: "DEMOLITION", reno: "MAJOR_RENOVATION", add: "ADDITION", trade: "TRADE", other: "OTHER" } as Record<string, string>)[s];

  private hashString(): string {
    const s = this.state;
    const p = new URLSearchParams();
    p.set("t", this.manifest.months[s.t].m);
    p.set("m", s.m);
    if (s.m === "change" && s.cv === "value") p.set("cv", "value");
    if (s.c.length) p.set("c", s.c.map((c) => this.catShort(c)).join(","));
    if (s.v) p.set("v", s.v);
    if (s.v === "custom" && s.b) p.set("b", encodeBuilder(s.b));
    if (s.ov) p.set("ov", s.ov);
    if ([...s.ly].sort().join(",") !== DEFAULT_LAYERS.join(",")) p.set("ly", s.ly.length ? s.ly.join(",") : "-");
    p.set("z", s.z.toFixed(2));
    p.set("lat", s.lat.toFixed(4));
    p.set("lng", s.lng.toFixed(4));
    if (s.sel) p.set("sel", s.sel);
    return p.toString();
  }

  private writeHash() {
    if (!this.hasAttribute("sync-url")) {
      const a = this.$<HTMLAnchorElement>(".open-full");
      const u = new URL(this.getAttribute("share-url") ?? location.href);
      u.hash = this.hashString();
      a.href = u.href;
      return;
    }
    const h = `#${this.hashString()}`;
    if (location.hash !== h) history.replaceState(null, "", h);
    const a = this.$<HTMLAnchorElement>(".open-full");
    const u = new URL(location.href);
    u.searchParams.delete("embed");
    u.hash = h;
    a.href = u.href;
  }

  private onHashChange() {
    if (location.hash === `#${this.hashString()}`) return;
    this.state = { ...this.state, ...this.parseHash(location.hash) };
    this.syncControls();
    this.map?.jumpTo({ center: [this.state.lng, this.state.lat], zoom: this.state.z });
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
      if (this.state.v && this.state.m !== "change") this.state.m = "count";
      this.syncControls();
      this.render();
    });

    this.$(".metric").addEventListener("click", (e) => {
      const b = (e.target as HTMLElement).closest("button");
      if (!b) return;
      this.state.m = b.dataset.m as Metric;
      this.syncControls();
      this.render();
    });
    const co = this.$(".change-of");
    co.innerHTML = `<span class="muted">of</span><button data-cv="activity" role="radio">Activity</button><button data-cv="value" role="radio">Value</button>`;
    co.addEventListener("click", (e) => {
      const b = (e.target as HTMLElement).closest("button");
      if (!b) return;
      this.state.cv = b.dataset.cv as ChangeOf;
      this.syncControls();
      this.render();
    });

    const chips = this.$(".chips");
    chips.innerHTML =
      m.categories
        .map(
          (c) =>
            `<button class="chip" data-c="${c}" aria-pressed="false" title="${esc(CATEGORY_LABEL[c])}"><i style="--sw:${CATEGORY_COLORS.light[c]}"></i>${esc(CATEGORY_SHORT[c])}</button>`,
        )
        .join("") +
      `<button class="chip public" data-public="1" aria-pressed="false" title="Projects owned by public bodies">Public / institutional</button>`;
    chips.addEventListener("click", (e) => {
      const b = (e.target as HTMLElement).closest<HTMLButtonElement>("button");
      if (!b) return;
      if (b.dataset.public) {
        this.state.v = this.state.v === "public_projects" ? "" : "public_projects";
      } else {
        const c = b.dataset.c!;
        this.state.c = this.state.c.includes(c) ? this.state.c.filter((x) => x !== c) : [...this.state.c, c];
        if (this.state.v === "public_projects") this.state.v = "";
      }
      this.syncControls();
      this.render();
    });

    this.$(".show-layers").addEventListener("change", (e) => {
      const cb = e.target as HTMLInputElement;
      this.state.ly = cb.checked ? [...new Set([...this.state.ly, cb.value])] : this.state.ly.filter((x) => x !== cb.value);
      this.updateLayers();
      this.renderLegend();
      this.writeHash();
    });
    const op = this.$<HTMLSelectElement>(".overlay-picker");
    op.addEventListener("change", () => {
      this.state.ov = op.value as Overlay;
      if (this.state.ov) this.loadAreas(this.state.ov);
      else this.updateLayers();
      this.writeHash();
    });

    const dl = this.$("#nbhd-list");
    dl.innerHTML = m.dimensions.neighborhood.map((n) => `<option value="${esc(n)}"></option>`).join("");
    const search = this.$<HTMLInputElement>(".search");
    search.addEventListener("change", () => this.flyToArea(search.value));
    search.addEventListener("keydown", (e) => {
      if (e.key === "Enter") this.flyToArea(search.value);
    });

    this.$(".toggle-controls").addEventListener("click", () => {
      const p = this.$(".controls");
      const open = !p.classList.toggle("collapsed");
      this.$(".toggle-controls").setAttribute("aria-expanded", String(open));
    });
    this.$(".copy-link").addEventListener("click", () => this.copyLink());
    this.$(".show-table").addEventListener("click", () => this.showTable());

    // timeline
    // the slider steps by month; flags (COVID, migration, partial) come from each month's quarter
    const qs = m.months.map((x) => ({ ...m.quarters[x.qi], m: x.m }));
    const slider = this.$<HTMLInputElement>(".slider");
    slider.max = String(qs.length - 1);
    slider.addEventListener("input", () => {
      this.stopIntro();
      this.setT(Number(slider.value));
      this.render();
    });
    const pctX = (i: number) => (i / Math.max(1, qs.length - 1)) * 100;
    const w = 100 / Math.max(1, qs.length - 1);
    const bands: string[] = [];
    const runs = (key: "covid" | "transition" | "partial_coverage") => {
      let start = -1;
      qs.forEach((x, i) => {
        if (x[key] && start < 0) start = i;
        if ((!x[key] || i === qs.length - 1) && start >= 0) {
          const end = x[key] ? i : i - 1;
          const title =
            key === "covid" ? "COVID-19"
            : key === "transition" ? "Permit system migration (Accela → OPAL)"
            : "Incomplete records (archive still filling in)";
          bands.push(
            `<div class="band ${key}" style="left:${pctX(start) - w / 2}%;width:${(end - start + 1) * w}%" title="${title}">${key === "covid" ? "<span>COVID-19</span>" : ""}</div>`,
          );
          start = -1;
        }
      });
    };
    runs("partial_coverage");
    runs("covid");
    runs("transition");
    this.$(".bands").innerHTML = bands.join("");
    this.$(".years").innerHTML = qs
      .map((x, i) => (x.m.endsWith("-01") && Number(x.m.slice(0, 4)) % 2 === 0 ? `<span style="left:${pctX(i)}%">${x.m.slice(0, 4)}</span>` : ""))
      .join("");
    this.$(".play").addEventListener("click", () => this.togglePlay());

    this.buildBuilderForm();
    this.syncControls();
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
      this.syncControls();
      this.render();
    });
    f.addEventListener("reset", () => {
      if (this.state.v === "custom") {
        this.state.v = "";
        this.state.b = null;
        setTimeout(() => {
          this.syncControls();
          this.render();
        });
      }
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

  /** Reflect state in every control. */
  private syncControls() {
    const s = this.state;
    const view = this.currentView();
    const layerMetric = this.layerMetric();
    const metricBtns =
      s.v === ""
        ? METRICS
        : [
            { id: "count" as Metric, label: METRIC_LABEL[layerMetric] ?? "Value" },
            { id: "change" as Metric, label: "Change vs. long-run avg" },
          ];
    if (s.v && s.m !== "change") s.m = "count";
    this.$(".metric").innerHTML = metricBtns
      .map((x) => `<button role="radio" data-m="${x.id}" aria-checked="${s.m === x.id}">${esc(x.label)}</button>`)
      .join("");
    const co = this.$(".change-of");
    co.hidden = !(s.m === "change" && s.v === "");
    co.querySelectorAll("button").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.cv === s.cv)));
    const vp = this.$<HTMLSelectElement>(".view-picker");
    vp.querySelector<HTMLOptionElement>('option[value="custom"]')!.disabled = s.v !== "custom";
    vp.value = s.v;
    this.$(".view-desc").textContent =
      s.v === "custom" ? "Your custom view (see “Build your own view”)." : (view?.description ?? "");
    this.$(".chips").querySelectorAll<HTMLButtonElement>("button").forEach((b) => {
      const on = b.dataset.public ? s.v === "public_projects" : s.c.includes(b.dataset.c!);
      b.setAttribute("aria-pressed", String(on));
      b.disabled = !b.dataset.public && s.v !== "";
    });
    this.$<HTMLSelectElement>(".overlay-picker").value = s.ov;
    this.$(".show-layers").querySelectorAll<HTMLInputElement>("input").forEach((cb) => (cb.checked = s.ly.includes(cb.value)));
    if (s.v === "custom" && s.b) {
      this.fillBuilderForm(s.b);
      this.$<HTMLDetailsElement>(".builder").open = true;
    }
    const slider = this.$<HTMLInputElement>(".slider");
    slider.value = String(s.t);
    const q = this.manifest.quarters[s.q];
    slider.setAttribute("aria-valuetext", this.monthLabel());
    this.$(".qlabel").textContent = this.monthLabel();
    let note = "";
    if (s.v === "" && s.c.length && (s.m === "weighted" || s.m === "change"))
      note = "Weighted activity and change use every category. Use “Build your own view” for one category's change.";
    this.$(".note").textContent = note;
    const notes: string[] = [];
    if (q.covid) notes.push("Activity in this period was affected by COVID-19.");
    if (q.transition) notes.push("The city switched permit systems (Accela → OPAL) around this quarter; dips may reflect the switch, not construction.");
    if (q.partial_coverage) notes.push("Records for this quarter are incomplete.");
    this.$(".period-note").textContent = notes.join(" ");
    this.$(".period-note").hidden = notes.length === 0;
  }

  private currentView(): ViewMeta | undefined {
    return this.manifest.views.find((v) => v.id === this.state.v);
  }

  /** The metric of the active view / custom layer ("count" etc.). */
  private layerMetric(): string {
    if (this.state.v === "custom") return this.state.b?.metric ?? "count";
    return this.currentView()?.metric ?? "count";
  }

  // ------------------------------------------------------------------ map

  private initMap() {
    const s = this.state;
    // The worker is a separate file in MapLibre 6; point at the copy the bundler emitted.
    maplibregl.setWorkerUrl(new URL(maplibreWorkerUrl, import.meta.url).href);
    const map = new maplibregl.Map({
      container: this.$(".map") as HTMLElement,
      style: STYLE[this.theme],
      center: [s.lng, s.lat],
      zoom: s.z,
      minZoom: 8,
      maxZoom: 16,
      attributionControl: { compact: true, customAttribution: "Data: City of Atlanta" },
      cooperativeGestures: this.embed,
    });
    this.map = map;
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    this.overlay = new MapboxOverlay({
      interleaved: false,
      layers: [],
      getTooltip: (info) => this.tooltip(info.object, info.layer?.id),
      onClick: (info) => {
        // a click on a transit line or station selects what is underneath it
        if (info.layer?.id.startsWith("tr-")) {
          const under = this.overlay?.pickObject({ x: info.x, y: info.y, radius: 2, layerIds: ["areas", "hex"] });
          this.onMapClick(under?.object, under?.layer?.id);
        } else this.onMapClick(info.object, info.layer?.id);
      },
    });
    map.addControl(this.overlay as unknown as maplibregl.IControl);
    map.on("error", (e: unknown) => {
      // basemap tile failures should not block the data layers
      console.warn("map error", (e as { error?: Error }).error?.message);
    });
    map.on("moveend", () => {
      const c = map.getCenter();
      this.state.z = map.getZoom();
      this.state.lat = c.lat;
      this.state.lng = c.lng;
      const res = resForZoom(this.state.z);
      if (res !== this.res) {
        this.res = res;
        this.render();
      } else this.writeHash();
    });
    this.res = resForZoom(s.z);
    if (this.shouldIntro()) this.runIntro();
    else this.render();
    if (s.sel) this.select(s.sel, false);
  }

  // ------------------------------------------------------------------ load-time animation

  private timeGiven = false;
  private introTimer: number | null = null;
  private introActive = false;

  private shouldIntro(): boolean {
    const s = this.state;
    return (
      !this.timeGiven &&
      this.getAttribute("intro") !== "off" &&
      !this.reducedMotion.matches &&
      s.v === "" && s.m === "count" && !s.c.length && !s.sel && this.res === 8
    );
  }

  /** Plays the permit counts month by month from the first year to the latest full month
   * (about 9 s), from one small file. Any click, drag, wheel or key press skips to the end. */
  private async runIntro() {
    this.introActive = true;
    const stop = () => this.stopIntro();
    for (const ev of ["pointerdown", "wheel", "keydown"]) this.addEventListener(ev, stop, { once: true, passive: true });
    let data: { months: string[]; h3: string[]; data: [number[], number[]][] };
    try {
      data = await fetchJson(this.base, "intro_r8.json");
    } catch {
      this.stopIntro();
      return;
    }
    if (!this.introActive) return;
    const end = this.latestMonth();
    let t = Math.max(0, data.data.findIndex((d) => d[0].length > 0));
    this.scale = sequentialScale(this.manifest.bins.monthly.r8.count, this.theme, "int");
    this.scaleKey = "";
    this.binNote = "color steps from all months";
    this.hideStatus();
    const note = this.$(".period-note");
    const stepMs = Math.max(30, Math.min(120, 9000 / Math.max(1, end - t)));
    const draw = () => {
      this.setT(t);
      const [idx, cnt] = data.data[t];
      this.cells = idx.map((k, j) => ({ h3: data.h3[k], value: cnt[j], label: 0, coverage: null, count: cnt[j], idx: -1 }));
      this.updateLayers();
      this.syncControls();
      note.hidden = false;
      note.textContent = `Permits by month since ${this.monthLabel(0).slice(-4)} · click anywhere to skip`;
      if (t === 0 || this.manifest.months[t].m.endsWith("-01")) this.renderLegend();
    };
    draw();
    this.introTimer = window.setInterval(() => {
      if (!this.introActive) return;
      if (t >= end) {
        this.stopIntro();
        return;
      }
      t++;
      draw();
    }, stepMs);
  }

  private stopIntro() {
    if (!this.introActive) return;
    this.introActive = false;
    if (this.introTimer != null) clearInterval(this.introTimer);
    this.introTimer = null;
    this.setT(this.latestMonth());
    this.render();
  }

  private hexLayerData() {
    return this.cells
      .map((c) => ({ ...c, color: this.scale?.colorOf(c.value, c.label) ?? null }))
      .filter((c) => c.color);
  }

  private updateLayers() {
    if (!this.overlay) return;
    const data = this.hexLayerData();
    const alpha = this.theme === "dark" ? 200 : 185;
    const layers: unknown[] = [];
    if (this.city)
      layers.push(
        new GeoJsonLayer({
          id: "city",
          data: this.city as never,
          stroked: true,
          filled: false,
          getLineColor: this.theme === "dark" ? [200, 200, 200, 160] : [60, 60, 60, 150],
          lineWidthMinPixels: 1.5,
        }),
      );
    layers.push(
      new H3HexagonLayer({
        id: "hex",
        data,
        getHexagon: (d: { h3: string }) => d.h3,
        getFillColor: (d: { color: string }) => hexToRgba(d.color, alpha),
        stroked: true,
        getLineColor: this.theme === "dark" ? [25, 25, 25, 160] : [255, 255, 255, 160],
        lineWidthMinPixels: 0.5,
        extruded: false,
        pickable: !this.state.ov,
        autoHighlight: !this.state.ov,
        highlightColor: [255, 255, 255, 70],
        updateTriggers: { getFillColor: [this.scaleKey, this.theme, this.state.t] },
      }),
    );
    if (this.isValueMetric()) {
      const low = data.filter((c) => c.coverage != null && c.coverage < this.manifest.low_value_coverage);
      if (low.length)
        layers.push(
          new H3HexagonLayer({
            id: "hatch",
            data: low,
            getHexagon: (d: { h3: string }) => d.h3,
            highPrecision: true,
            stroked: false,
            extruded: false,
            getFillColor: this.theme === "dark" ? [0, 0, 0, 170] : [255, 255, 255, 200],
            extensions: [new FillStyleExtension({ pattern: true })],
            fillPatternAtlas: this.atlas,
            fillPatternMapping: { hatch: { x: 0, y: 0, width: 32, height: 32, mask: true } },
            getFillPattern: () => "hatch",
            getFillPatternScale: 0.5,
            fillPatternMask: true,
          } as never),
        );
    }
    layers.push(...this.transitLayers());
    const sel = this.state.sel;
    if (sel && !sel.includes(":"))
      layers.push(
        new H3HexagonLayer({
          id: "selected",
          data: [{ h3: sel }],
          getHexagon: (d: { h3: string }) => d.h3,
          filled: false,
          stroked: true,
          highPrecision: true,
          getLineColor: this.theme === "dark" ? [255, 255, 255, 255] : [20, 20, 20, 255],
          lineWidthMinPixels: 2.5,
        }),
      );
    const ov = this.state.ov;
    const areas = ov ? this.areas[ov] : undefined;
    if (areas) {
      const selName = sel && sel.includes(":") ? sel.slice(2) : null;
      layers.push(
        new GeoJsonLayer({
          id: "areas",
          data: areas as never,
          stroked: true,
          filled: true,
          pickable: true,
          autoHighlight: true,
          highlightColor: [255, 255, 255, 50],
          getFillColor: [0, 0, 0, 1],
          getLineColor: (f: unknown) =>
            (f as AreaFeature).properties.name === selName ? (this.theme === "dark" ? [255, 255, 255, 255] : [20, 20, 20, 255]) : this.theme === "dark" ? [230, 230, 230, 150] : [40, 40, 40, 140],
          getLineWidth: (f: unknown) => ((f as AreaFeature).properties.name === selName ? 3 : 1),
          lineWidthUnits: "pixels",
          updateTriggers: { getLineColor: [selName, this.theme], getLineWidth: [selName] },
        }),
      );
    }
    this.overlay.setProps({ layers: layers as never });
  }

  /** BeltLine and MARTA overlays, drawn above the hexes with a casing so they read on any color. */
  private transitLayers(): unknown[] {
    if (!this.transit) return [];
    const dark = this.theme === "dark";
    const ink: [number, number, number, number] = dark ? [242, 242, 242, 255] : [26, 26, 26, 255];
    const casing: [number, number, number, number] = dark ? [10, 10, 10, 230] : [255, 255, 255, 235];
    const pink: [number, number, number, number] = dark ? [247, 104, 161, 255] : [214, 30, 125, 255];
    const of = (kinds: string[], pred: (f: TransitFeature) => boolean = () => true) =>
      this.transit!.features.filter((f) => kinds.includes(f.properties.kind) && pred(f));
    const showB = this.state.ly.includes("b");
    const showT = this.state.ly.includes("t");
    const out: unknown[] = [];
    const lines = (id: string, data: TransitFeature[], color: typeof ink, width: number, dash?: [number, number]) =>
      new GeoJsonLayer({
        id,
        data: data as never,
        stroked: true,
        filled: false,
        pickable: !id.endsWith("-casing"),
        getLineColor: color,
        getLineWidth: width,
        lineWidthUnits: "pixels",
        lineCapRounded: true,
        lineJointRounded: true,
        ...(dash ? { extensions: [new PathStyleExtension({ dash: true })], getDashArray: dash, dashJustified: true } : {}),
      } as never);
    if (showB) {
      const built = of(["beltline"], (f) => !!f.properties.built);
      const planned = of(["beltline"], (f) => !f.properties.built);
      out.push(lines("tr-beltline-planned-casing", planned, casing, 5));
      out.push(lines("tr-beltline-planned", planned, pink, 2.5, [3, 2]));
      out.push(lines("tr-beltline-casing", built, casing, 7));
      out.push(lines("tr-beltline", built, pink, 4));
    }
    if (showT) {
      const rail = of(["rail"]);
      const car = of(["streetcar"]);
      out.push(lines("tr-rail-casing", [...rail, ...car], casing, 6));
      out.push(lines("tr-rail", rail, ink, 3));
      out.push(lines("tr-streetcar", car, ink, 2.5, [2, 1.5]));
      out.push(
        new GeoJsonLayer({
          id: "tr-stations",
          data: of(["station"]) as never,
          pointType: "circle",
          filled: true,
          stroked: true,
          pickable: true,
          getFillColor: casing,
          getLineColor: ink,
          getPointRadius: 4.5,
          pointRadiusUnits: "pixels",
          getLineWidth: 2,
          lineWidthUnits: "pixels",
        } as never),
      );
    }
    return out;
  }

  private isValueMetric(): boolean {
    const s = this.state;
    if (s.m === "change") return false;
    if (s.v === "") return s.m === "value";
    const lm = this.layerMetric();
    return lm === "value_sum" || lm === "value_median";
  }

  // ------------------------------------------------------------------ data -> cells

  private async render() {
    if (!this.manifest || !this.map) return;
    const token = ++this.renderToken;
    const s = this.state;
    const q = this.manifest.quarters[s.q].q;
    const month = this.manifest.months[s.t].m;
    const monthly = s.m !== "change"; // change scores are trailing-12-month, published per quarter
    const res = this.res;
    this.syncControls();
    this.writeHash();
    const slow = window.setTimeout(() => token === this.renderToken && this.showStatus("loading"), 200);
    try {
      let cells: Cell[];
      if (s.v === "") {
        const f = await fetchJson<HexFile>(this.base, monthly ? `hex_m/r${res}/${month}.json` : `hex/r${res}/${q}.json`);
        if (token !== this.renderToken) return;
        this.hexFile = f;
        cells = this.mainCells(f);
        this.prefetch(monthly ? `hex_m/r${res}` : `hex/r${res}`, monthly);
      } else if (s.v === "custom") {
        if (!s.b) throw new Error("No custom view defined");
        await this.ensureCustom(s.b);
        if (token !== this.renderToken) return;
        cells = this.customCells(res, s.q, s.t);
        this.hexFile = null;
      } else {
        const f = await fetchJson<ViewFile>(this.base, monthly ? `views/${s.v}/m/r${res}/${month}.json` : `views/${s.v}/r${res}/${q}.json`);
        if (token !== this.renderToken) return;
        this.hexFile = null;
        cells = f.h3.map((h, i) => ({
          h3: h,
          value: monthly ? f.value[i] : f.change[i],
          label: monthly ? 0 : f.change_label[i],
          coverage: f.value_coverage[i],
          count: null,
          idx: i,
        }));
        this.prefetch(monthly ? `views/${s.v}/m/r${res}` : `views/${s.v}/r${res}`, monthly);
      }
      window.clearTimeout(slow);
      this.cells = cells;
      this.updateScale();
      this.updateLayers();
      this.renderLegend();
      const visible = cells.filter((c) => this.scale?.colorOf(c.value, c.label));
      if (!visible.length)
        this.showStatus("empty", cells.some((c) => (c.count ?? 0) > 0) ? "No permits with a listed value this month for this selection." : "");
      else this.hideStatus();
      this.summarize(visible);
      if (s.sel) this.renderDetail();
    } catch (e) {
      window.clearTimeout(slow);
      if (token !== this.renderToken) return;
      this.showStatus("error", e instanceof Error ? e.message : String(e), () => this.render());
    }
  }

  private prefetch(dir: string, monthly: boolean) {
    const next = monthly ? this.manifest.months[this.state.t + 1]?.m : this.manifest.quarters[this.state.q + 1]?.q;
    if (next) fetchJson(this.base, `${dir}/${next}.json`).catch(() => {});
  }

  private mainCells(f: HexFile): Cell[] {
    const s = this.state;
    const cats = s.c.length ? s.c : null;
    return f.h3.map((h, i) => {
      let value: number | null;
      let label = 0;
      if (s.m === "count") value = cats ? cats.reduce((a, c) => a + f.by_category[c].count[i], 0) : f.count[i];
      else if (s.m === "value") value = cats ? cats.reduce((a, c) => a + f.by_category[c].value_sum[i], 0) : f.value_sum[i];
      else if (s.m === "weighted") value = f.weighted[i];
      else if (s.cv === "value") {
        value = f.value_change[i];
        label = f.value_change_label[i];
      } else {
        value = f.change[i];
        label = f.change_label[i];
      }
      return { h3: h, value, label, coverage: f.value_coverage[i], count: f.count[i], idx: i };
    });
  }

  private async ensureCustom(b: BuilderState) {
    const key = encodeBuilder(b);
    if (this.custom && this.customKey === key) return;
    const st = this.$(".builder-status");
    st.textContent = "Loading the query engine and permit records…";
    const engineBase = new URL(this.getAttribute("engine-base-url") ?? "../duckdb/", this.base);
    const t0 = performance.now();
    try {
      this.custom = await runBuilder(b, this.manifest, engineBase, new URL("permits_public.parquet", this.base).href);
      this.customKey = key;
      st.textContent = `${num(this.custom.permits)} permits matched (${((performance.now() - t0) / 1000).toFixed(1)} s).`;
    } catch (e) {
      st.textContent = `Could not run this view: ${e instanceof Error ? e.message : e}`;
      throw e;
    }
  }

  /** Monthly values; change from the month's quarter. */
  private customCells(res: Res, qi: number, t: number): Cell[] {
    const c = this.custom!;
    const out: Cell[] = [];
    if (this.state.m === "change") {
      for (const [h, ch] of c.change[res]) {
        const v = ch.change[qi] ?? null;
        const label = ch.label[qi] ?? 3;
        if (v == null && label !== 1) continue;
        out.push({ h3: h, value: v, label, coverage: c.coverage[res].get(h)?.[qi] ?? null, count: null, idx: 0 });
      }
      return out;
    }
    for (const [h, s] of c.seriesM[res]) {
      const v = s[t];
      if (v == null || v === 0) continue;
      out.push({ h3: h, value: v, label: 0, coverage: c.coverageM[res].get(h)?.[t] ?? null, count: null, idx: 0 });
    }
    return out;
  }

  private valueKind(): "money" | "int" | "float" {
    const s = this.state;
    if (s.v === "") return s.m === "value" ? "money" : s.m === "weighted" ? "float" : "int";
    const lm = this.layerMetric();
    return lm === "value_sum" || lm === "value_median" ? "money" : lm === "weighted" ? "float" : "int";
  }

  /** Bins stay fixed while the time slider moves, so colors compare across quarters. */
  private updateScale() {
    const s = this.state;
    const key = [s.v, s.v === "custom" ? this.customKey : "", s.m, s.cv, s.c.join(","), this.res, this.theme].join("|");
    if (key === this.scaleKey && this.scale) return;
    this.scaleKey = key;
    if (s.m === "change") {
      this.scale = changeScale(this.theme);
      this.binNote = "";
      return;
    }
    const r = `r${this.res}`;
    let breaks: number[] | undefined;
    // monthly values: color steps pooled over every fully covered month
    if (s.v === "" && !s.c.length) {
      breaks = this.manifest.bins?.monthly?.[r]?.[s.m === "value" ? "value_sum" : s.m === "weighted" ? "weighted" : "count"];
    } else if (s.v === "custom" && this.custom) {
      const skipQ = new Set(this.manifest.builder.skip_quarters.map((q) => this.manifest.quarters.findIndex((x) => x.q === q)));
      const ms = this.manifest.months;
      const vals: number[] = [];
      for (const ser of this.custom.seriesM[this.res].values()) ser.forEach((v, i) => !skipQ.has(ms[i].qi) && v && vals.push(v));
      breaks = quantileBreaks(vals);
    } else if (s.v && s.v !== "custom") {
      breaks = this.manifest.bins?.views[s.v]?.[`m_${r}`];
    }
    if (breaks && breaks.length) {
      this.binNote = "color steps from all months";
    } else {
      // category subsets: bins from the month on screen (fixed while the slider moves)
      breaks = quantileBreaks(this.cells.map((c) => c.value ?? 0));
      this.binNote = `color steps from ${this.monthLabel()}`;
      // a quarter with nothing to bin must not fix empty bins for the next quarters
      if (!breaks.length) this.scaleKey = "";
    }
    this.scale = sequentialScale(breaks, this.theme, this.valueKind());
  }
  private binNote = "";

  private fmtValue(v: number | null, change = this.state.m === "change"): string {
    if (change) return ratio(v);
    const k = this.valueKind();
    return k === "money" ? money(v) : k === "float" ? num(v, 1) : num(v);
  }

  /** What the colors on screen cover: a month, or for change the 12 months to its quarter's end. */
  private periodLabel(): string {
    if (this.state.m !== "change") return this.monthLabel();
    return `12 months to ${this.monthLabel(this.lastMonthOf(this.state.q))}`;
  }

  private metricName(): string {
    const s = this.state;
    if (s.m === "change") {
      if (s.v === "") return s.cv === "value" ? "Change in permit value vs. long-run average" : "Change in weighted activity vs. long-run average";
      return `Change in ${(METRIC_LABEL[this.layerMetric()] ?? "value").toLowerCase()} vs. long-run average`;
    }
    if (s.v === "") return METRICS.find((x) => x.id === s.m)!.label;
    return METRIC_LABEL[this.layerMetric()] ?? "Value";
  }

  // ------------------------------------------------------------------ legend, status, summary

  private renderLegend() {
    const sc = this.scale;
    const el = this.$(".legend");
    if (!sc) {
      el.innerHTML = "";
      return;
    }
    if (sc.kind === "sequential" && !this.cells.some((c) => (c.value ?? 0) > 0)) {
      el.innerHTML = `<p class="legend-title">${esc(this.metricName())}</p><p class="muted">No values to show this quarter.</p>`;
      return;
    }
    const items = [...sc.legend];
    if (this.isValueMetric()) items.push({ color: "", label: `Fewer than ${pct(this.manifest.low_value_coverage)} of permits list a value`, hatch: true });
    const scope = this.state.v === "custom" ? "Custom view" : this.state.v ? this.currentView()?.label : this.state.c.length ? this.state.c.map((c) => CATEGORY_SHORT[c]).join(", ") : "All permits";
    el.innerHTML = `<p class="legend-title">${esc(this.metricName())}</p>
      <p class="muted legend-scope">${esc(scope ?? "")} · per hexagon (${HEX_SIZE[this.res]})${this.binNote ? ` · ${this.binNote}` : ""}</p>
      <ul>${items.map((i) => `<li><span class="sw${i.hatch ? " hatch" : ""}" style="${i.color ? `background:${i.color}` : ""}"></span>${esc(i.label)}</li>`).join("")}</ul>
      ${this.overlayLegend()}`;
    // keep the detail panel (top right) clear of the legend (bottom right)
    this.style.setProperty("--legend-h", `${el.offsetHeight}px`);
  }

  private overlayLegend(): string {
    if (!this.transit || !this.state.ly.length) return "";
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
    else if (kind === "empty") el.innerHTML = `<p>${esc(msg || "No issued permits this quarter for this selection.")}</p>`;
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

  private ranked(cells: Cell[]) {
    return cells
      .filter((c) => c.value != null && (this.state.m !== "change" || c.label === 0))
      .sort((a, b) => (b.value ?? 0) - (a.value ?? 0));
  }

  private summarize(visible: Cell[]) {
    const q = this.periodLabel();
    const top = this.ranked(visible)[0];
    const name = top ? this.hexNames[`r${this.res}`]?.[top.h3] : null;
    this.$(".summary").textContent =
      `${this.metricName()}, ${q}: ${visible.length} areas shown.` +
      (top ? ` Highest: ${this.fmtValue(top.value)}${name ? ` near ${name}` : ""}.` : "");
  }

  // ------------------------------------------------------------------ interaction

  private tooltip(obj: unknown, layerId?: string) {
    if (!obj) return null;
    if (layerId === "areas") {
      const f = obj as AreaFeature;
      const ser = f.properties.series;
      const i = this.state.q;
      return {
        html: `<strong>${esc(f.properties.name)}</strong>${f.properties.npu && this.state.ov === "neighborhood" ? ` · NPU ${esc(f.properties.npu)}` : ""}<br>
          ${num(ser?.count[i] ?? 0)} permits · ${money(ser?.value_sum[i] ?? 0)}<br>
          Change vs. avg: ${ratio(ser?.change[i])}`,
        className: "atl-tip",
      };
    }
    if (layerId?.startsWith("tr-")) {
      const p = (obj as TransitFeature).properties;
      const detail =
        p.kind === "beltline" ? `BeltLine trail · ${p.built ? "open" : (p.status ?? "planned").toLowerCase()}${p.miles ? ` · ${p.miles} mi` : ""}`
        : p.kind === "station" ? "MARTA rail station"
        : p.kind === "streetcar" ? "Atlanta Streetcar"
        : "MARTA heavy rail";
      return { html: `<strong>${esc(p.name)}</strong><br>${esc(detail)}`, className: "atl-tip" };
    }
    if (layerId !== "hex") return null;
    const c = obj as Cell;
    const name = this.hexNames[`r${this.res}`]?.[c.h3];
    let extra = "";
    if (this.hexFile && this.state.v === "") {
      const f = this.hexFile;
      extra = `<br>${num(f.count[c.idx])} permits · ${money(f.value_sum[c.idx])} (value listed on ${pct(f.value_coverage[c.idx])})`;
    } else if (c.coverage != null && this.isValueMetric()) extra = `<br>Value listed on ${pct(c.coverage)} of permits`;
    const label = c.label === 1 ? "New activity (little history)" : this.fmtValue(c.value);
    return {
      html: `<strong>${name ? `Near ${esc(name)}` : "Hexagon"}</strong><br>${esc(this.metricName())}: <strong>${label}</strong>${extra}`,
      className: "atl-tip",
    };
  }

  private onMapClick(obj: unknown, layerId?: string) {
    if (!obj) {
      this.select(null);
      return;
    }
    if (layerId === "areas") {
      const f = obj as AreaFeature;
      this.select(`${this.state.ov === "npu" ? "p" : "n"}:${f.properties.name}`);
    } else if (layerId === "hex") this.select((obj as Cell).h3);
  }

  private select(sel: string | null, write = true) {
    this.state.sel = sel;
    if (write) this.writeHash();
    this.updateLayers();
    this.renderDetail();
  }

  private async loadAreas(level: Exclude<Overlay, "">) {
    if (!this.areas[level]) {
      try {
        this.areas[level] = await fetchJson<AreaCollection>(this.base, `areas/${LEVEL_FILE[level]}.json`);
      } catch (e) {
        this.$(".note").textContent = `Couldn't load outlines: ${e}`;
        return;
      }
    }
    this.updateLayers();
  }

  private async flyToArea(name: string) {
    if (!name) return;
    const areas = this.areas.neighborhood ?? (await fetchJson<AreaCollection>(this.base, "areas/neighborhoods.json"));
    this.areas.neighborhood = areas;
    const f = areas.features.find((x) => x.properties.name.toLowerCase() === name.trim().toLowerCase());
    if (!f || !this.map) return;
    let [x0, y0, x1, y1] = [Infinity, Infinity, -Infinity, -Infinity];
    const walk = (c: unknown): void => {
      if (Array.isArray(c) && typeof c[0] === "number") {
        x0 = Math.min(x0, c[0]);
        x1 = Math.max(x1, c[0]);
        y0 = Math.min(y0, c[1] as number);
        y1 = Math.max(y1, c[1] as number);
      } else if (Array.isArray(c)) c.forEach(walk);
    };
    walk(f.geometry.coordinates);
    this.map.fitBounds([x0, y0, x1, y1], { padding: 60, maxZoom: 14, animate: !this.reducedMotion.matches });
    if (!this.state.ov) {
      this.state.ov = "neighborhood";
      this.syncControls();
    }
    this.select(`n:${f.properties.name}`);
  }

  private togglePlay() {
    const btn = this.$(".play");
    if (this.playTimer != null) {
      clearInterval(this.playTimer);
      this.playTimer = null;
      btn.textContent = "▶";
      btn.setAttribute("aria-label", "Play through the months");
      return;
    }
    this.stopIntro();
    if (this.state.t >= this.manifest.months.length - 1) this.setT(0);
    btn.textContent = "❚❚";
    btn.setAttribute("aria-label", "Pause");
    // ~0.8 s per quarter, one month at a time
    this.playTimer = window.setInterval(() => {
      if (this.state.t >= this.manifest.months.length - 1) {
        this.togglePlay();
        return;
      }
      this.setT(this.state.t + 1);
      this.render();
    }, 270);
    this.render();
  }

  private async copyLink() {
    let url: string;
    if (this.hasAttribute("sync-url")) {
      const u = new URL(location.href);
      u.searchParams.delete("embed");
      u.hash = this.hashString();
      url = u.href;
    } else {
      const u = new URL(this.getAttribute("share-url") ?? location.href);
      u.hash = this.hashString();
      url = u.href;
    }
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
    const d = this.$<HTMLDialogElement>(".table-dialog");
    const q = this.periodLabel();
    let rows: { key: string; name: string; value: string }[];
    const ov = this.state.ov;
    if (ov && this.areas[ov] && this.state.v === "") {
      const i = this.state.q;
      const field = this.state.m === "change" ? (this.state.cv === "value" ? null : "change") : this.state.m === "value" ? "value_sum" : this.state.m === "weighted" ? "weighted" : "count";
      rows = this.areas[ov]!.features
        .map((f) => ({ f, v: field ? (f.properties.series?.[field]?.[i] ?? null) : null }))
        .filter((x) => x.v != null)
        .sort((a, b) => (b.v ?? 0) - (a.v ?? 0))
        .slice(0, 25)
        .map((x) => ({ key: `${ov === "npu" ? "p" : "n"}:${x.f.properties.name}`, name: ov === "npu" ? `NPU ${x.f.properties.name}` : x.f.properties.name, value: this.fmtValue(x.v) }));
    } else {
      rows = this.ranked(this.cells.filter((c) => this.scale?.colorOf(c.value, c.label)))
        .slice(0, 25)
        .map((c) => ({ key: c.h3, name: `Near ${this.hexNames[`r${this.res}`]?.[c.h3] ?? c.h3}`, value: this.fmtValue(c.value) }));
    }
    d.innerHTML = `<form method="dialog" class="table-wrap">
      <header class="row"><h2>Top ${rows.length} · ${esc(this.metricName())} · ${q}</h2><button class="icon" aria-label="Close">✕</button></header>
      <table><thead><tr><th scope="col">#</th><th scope="col">Area</th><th scope="col" class="num">${esc(this.state.m === "change" ? "Change" : "Value")}</th></tr></thead>
      <tbody>${rows.map((r, i) => `<tr><td>${i + 1}</td><td><button type="button" class="link" data-key="${esc(r.key)}">${esc(r.name)}</button></td><td class="num">${esc(r.value)}</td></tr>`).join("")}</tbody></table>
      ${rows.length ? "" : "<p>No areas with data for this selection.</p>"}
    </form>`;
    d.querySelectorAll<HTMLButtonElement>("button.link").forEach((b) =>
      b.addEventListener("click", () => {
        d.close();
        const key = b.dataset.key!;
        if (!key.includes(":") && this.map) {
          // fly to the hex
          const [lat, lng] = cellToLatLng(key);
          this.map.easeTo({ center: [lng, lat], duration: this.reducedMotion.matches ? 0 : 600 });
        }
        this.select(key);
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
    const token = this.renderToken;
    try {
      if (sel.includes(":")) await this.renderAreaDetail(panel, sel);
      else await this.renderHexDetail(panel, sel);
    } catch (e) {
      if (token !== this.renderToken) return;
      panel.innerHTML = `${this.closeBtn()}<p>Couldn't load details.</p><p class="muted">${esc(String(e))}</p><button class="btn retry">Try again</button>`;
      panel.querySelector(".retry")?.addEventListener("click", () => this.renderDetail());
      this.wireClose(panel);
    }
  }

  private closeBtn() {
    return `<button class="icon close" aria-label="Close details">✕</button>`;
  }

  private wireClose(panel: HTMLElement) {
    panel.querySelector(".close")?.addEventListener("click", () => this.select(null));
  }

  /** Series shown in the sparkline for the active metric, and its long-run average. */
  private async seriesFor(h3: string, d: HexDetail | null): Promise<{ values: (number | null)[]; base: (number | null)[]; label: string; change: boolean }> {
    const s = this.state;
    const res = getResolution(h3) as Res;
    if (s.v === "" && d) {
      const key = s.m === "count" ? "count" : s.m === "value" ? "value_sum" : s.m === "weighted" ? "weighted" : s.cv === "value" ? "value_sum" : "weighted";
      const label = s.m === "change" ? (s.cv === "value" ? "Permit value ($)" : "Weighted activity") : this.metricName();
      return { values: d.series[key], base: d.baseline[key], label, change: false };
    }
    if (s.v === "custom" && this.custom) {
      const v = this.custom.series[res].get(h3) ?? [];
      return { values: v, base: this.custom.change[res].get(h3)?.base ?? [], label: METRIC_LABEL[this.custom.metric], change: false };
    }
    const f = await fetchJson<SeriesFile>(this.base, `views/${s.v}/series_r${res}.json`);
    return { values: f.series[h3] ?? [], base: f.baseline[h3] ?? [], label: METRIC_LABEL[f.metric] ?? "Value", change: false };
  }

  private async renderHexDetail(panel: HTMLElement, h3: string) {
    const res = getResolution(h3) as Res;
    const file = await fetchJson<Record<string, Record<string, HexDetail>>>(this.base, `detail/${cellToParent(h3, res === 9 ? 7 : 6)}.json`);
    const d = file[`r${res}`]?.[h3] ?? null;
    const i = this.state.q;
    const qm = this.manifest.quarters[i];
    const name = this.hexNames[`r${res}`]?.[h3];
    const ser = await this.seriesFor(h3, d);
    const kind = ser.label.includes("$") || /value/i.test(ser.label) ? "money" : ser.label.includes("Weighted") ? "float" : "int";
    const fmt = (v: number | null) => (kind === "money" ? money(v) : kind === "float" ? num(v, 1) : num(v));
    const cell = this.cells.find((c) => c.h3 === h3);
    const head = `${this.closeBtn()}
      <h2>${name ? `Near ${esc(name)}` : "Selected hexagon"}</h2>
      <p class="muted">Hexagon, ${HEX_SIZE[res]}</p>`;
    const stat = `<div class="stat"><span class="big">${cell?.label === 1 && this.state.m === "change" ? "New" : this.fmtValue(cell?.value ?? null)}</span>
      <span class="muted">${esc(this.metricName())} · ${esc(this.periodLabel())}</span></div>`;
    let facts = "";
    if (d) {
      const t4 = d.series.teardown.slice(Math.max(0, i - 3), i + 1).reduce<number>((a, b) => a + (b ?? 0), 0);
      facts = `<h3>${quarterLabel(qm.q)}</h3><dl class="facts">
        <div><dt>Permits</dt><dd>${num(d.series.count[i])}</dd></div>
        <div><dt>Permit value</dt><dd>${money(d.series.value_sum[i])}<small> (listed on ${pct(d.series.value_coverage[i])})</small></dd></div>
        <div><dt>Change vs. avg</dt><dd>${ratio(d.series.change[i])}</dd></div>
        <div><dt>Teardown → rebuild</dt><dd>${num(d.series.teardown[i])}<small> this quarter · ${num(t4)} past year</small></dd></div>
      </dl>`;
    }
    let mix = "";
    if (this.hexFile && this.state.v === "" && this.res === res) {
      const idx = this.hexFile.h3.indexOf(h3);
      if (idx >= 0) {
        const counts = this.manifest.categories.map((c) => ({ c, n: this.hexFile!.by_category[c].count[idx] }));
        const total = counts.reduce((a, b) => a + b.n, 0) || 1;
        mix = `<h3>Permit mix, ${this.state.m === "change" ? quarterLabel(qm.q) : this.monthLabel()}</h3><ul class="mix">${counts
          .map(
            ({ c, n }) =>
              `<li><span class="mix-label">${esc(CATEGORY_SHORT[c])}</span><span class="bar"><i style="width:${(n / total) * 100}%;background:${CATEGORY_COLORS[this.theme][c]}"></i></span><span class="num">${num(n)}</span></li>`,
          )
          .join("")}</ul>`;
      }
    }
    panel.innerHTML = `${head}${stat}<div class="spark-slot"></div>${facts}${mix}${this.projectsHtml(d?.projects ?? {}, qm.q)}${this.stampHtml()}`;
    const baseline = ser.base[i] ?? null;
    panel.querySelector(".spark-slot")!.replaceWith(
      sparkline({
        values: ser.values,
        quarters: this.manifest.quarters,
        selected: i,
        baseline,
        fmt,
        title: `${ser.label} by quarter`,
        onPick: (k) => {
          this.setT(this.lastMonthOf(k));
          this.render();
        },
      }),
    );
    this.sparkCaption(panel, ser.label);
    this.wireClose(panel);
  }

  private async renderAreaDetail(panel: HTMLElement, sel: string) {
    const level = sel.startsWith("p:") ? "npu" : "neighborhood";
    const name = sel.slice(2);
    const areas = this.areas[level] ?? (await fetchJson<AreaCollection>(this.base, `areas/${LEVEL_FILE[level]}.json`));
    this.areas[level] = areas;
    const f = areas.features.find((x) => x.properties.name === name);
    const slug = f?.properties.slug ?? name.toLowerCase().replace(/[^a-z0-9]+/g, "-");
    const det = await fetchJson<{ projects: Record<string, Project[]> }>(this.base, `area_detail/${level}/${slug}.json`).catch(() => ({ projects: {} }));
    const i = this.state.q;
    const qm = this.manifest.quarters[i];
    const ser = f?.properties.series;
    const key = this.state.m === "value" || (this.state.m === "change" && this.state.cv === "value") ? "value_sum" : this.state.m === "weighted" || this.state.m === "change" ? "weighted" : "count";
    const values = ser?.[key] ?? [];
    const skip = new Set(this.manifest.builder.skip_quarters.map((q) => this.manifest.quarters.findIndex((x) => x.q === q)));
    const base = changeSeries(values, skip, this.manifest.builder.trailing_quarters, 0).base;
    const fmt = key === "value_sum" ? money : key === "weighted" ? (v: number | null) => num(v, 1) : (v: number | null) => num(v);
    const label = key === "value_sum" ? "Permit value ($)" : key === "weighted" ? "Weighted activity" : "Permits";
    panel.innerHTML = `${this.closeBtn()}
      <h2>${level === "npu" ? `NPU ${esc(name)}` : esc(name)}</h2>
      <p class="muted">${level === "npu" ? "Neighborhood Planning Unit" : f?.properties.npu ? `Neighborhood · NPU ${esc(f.properties.npu)}` : "Neighborhood"} · ${num(f?.properties.acres)} acres · ${quarterLabel(qm.q)}</p>
      ${this.state.v ? `<p class="note">Area totals cover all permits, not the selected view.</p>` : ""}
      <dl class="facts">
        <div><dt>Permits</dt><dd>${num(ser?.count[i])}</dd></div>
        <div><dt>Permit value</dt><dd>${money(ser?.value_sum[i])}</dd></div>
        <div><dt>Value per acre</dt><dd>${money(ser?.value_per_acre[i])}</dd></div>
        <div><dt>Change vs. avg</dt><dd>${ratio(ser?.change[i])}</dd></div>
      </dl>
      <div class="spark-slot"></div>
      ${this.projectsHtml(det.projects, qm.q)}${this.stampHtml()}`;
    panel.querySelector(".spark-slot")!.replaceWith(
      sparkline({
        values,
        quarters: this.manifest.quarters,
        selected: i,
        baseline: base[i] ?? null,
        fmt,
        title: `${label} by quarter`,
        onPick: (k) => {
          this.setT(this.lastMonthOf(k));
          this.render();
        },
      }),
    );
    this.sparkCaption(panel, label);
    this.wireClose(panel);
  }

  private sparkCaption(panel: HTMLElement, label: string) {
    const fig = panel.querySelector(".spark");
    if (!fig) return;
    const cap = document.createElement("p");
    cap.className = "muted spark-key";
    cap.innerHTML = `${esc(label)} by quarter. <span class="k covid"></span>COVID-19 <span class="k transition"></span>System migration <span class="k partial"></span>Incomplete records <span class="k ref"></span>Long-run average`;
    fig.before(cap);
  }

  private projectsHtml(projects: Record<string, Project[]>, q: string): string {
    const year = q.slice(0, 4);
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
