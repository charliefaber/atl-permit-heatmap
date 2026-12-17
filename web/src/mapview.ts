/**
 * Native MapLibre layers for the data, overlays and interaction (no deck.gl).
 *
 * Each geography is one GeoJSON source whose features carry the cube key index as their id.
 * Areas (neighborhoods, NPUs) are polygons filled by feature-state "bin". Grid cells (H3) are
 * points at the cell centers, drawn as a heatmap gradient at every zoom. Change scores get one
 * heatmap per direction (below average, above average, new activity), since a ratio can't be
 * summed into one density. An invisible circle per cell handles hover, click and the selection
 * ring. Data layers sit under the basemap's labels so place names stay readable.
 */
import * as maplibregl from "maplibre-gl";
import type { Theme } from "./color";

/** The GeoJSON shapes used here (no @types/geojson dependency). */
export interface Geometry {
  type: string;
  coordinates: unknown;
}
export interface Feature {
  type: "Feature";
  id?: number;
  properties: Record<string, unknown> | null;
  geometry: Geometry;
}
export interface FC {
  type: "FeatureCollection";
  features: Feature[];
}
export const NEW_BIN = 7;

/** Distance between neighboring H3 cell centers, meters (sqrt(3) x mean edge length). */
const SPACING: Record<string, number> = { r7: 2110, r8: 800, r9: 300 };
/** Meters per pixel at zoom 0 at Atlanta's latitude. */
const MPP0 = 156543 * Math.cos((33.75 * Math.PI) / 180);
/** Heatmap layers per grid geography: one for counts and values, three for change scores. */
type Channel = "seq" | "down" | "up" | "new";
const SEQ: Channel[] = ["seq"];
const DIVERGING: Channel[] = ["down", "up", "new"];
const CHANNELS: Channel[] = [...SEQ, ...DIVERGING];

export interface MapViewOpts {
  container: HTMLElement;
  style: string;
  center: [number, number];
  zoom: number;
  cooperative: boolean;
  onHover: (k: number | null, point: { x: number; y: number } | null, transit: maplibregl.MapGeoJSONFeature | null) => void;
  onClick: (k: number | null) => void;
  onStyleReady: () => void;
}

const TRANSIT_LAYERS = ["tr-beltline-planned", "tr-beltline", "tr-rail", "tr-streetcar", "tr-stations"];

export class MapView {
  readonly map: maplibregl.Map;
  private sources = new Map<string, FC>();
  private painted = new Map<string, Int8Array>();
  private lowPainted = new Map<string, Uint8Array>();
  private active: string | null = null;
  private outline: string | null = null;
  private hovered: number | null = null;
  private selected: { geo: string; k: number } | null = null;
  private colors: string[] = [];
  private newColor = "#6a4ce2";
  private theme: Theme = "light";
  private transit: FC | null = null;
  private city: Feature | null = null;
  private layersShown = { b: true, t: true };
  private ready = false;
  private diverging = false;

  constructor(private o: MapViewOpts) {
    this.map = new maplibregl.Map({
      container: o.container,
      style: o.style,
      center: o.center,
      zoom: o.zoom,
      minZoom: 8,
      maxZoom: 16,
      attributionControl: { compact: true, customAttribution: "Data: City of Atlanta" },
      cooperativeGestures: o.cooperative,
      fadeDuration: 0,
    });
    this.map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    this.map.on("style.load", () => {
      this.ready = true;
      this.installAll();
      o.onStyleReady();
    });
    this.map.on("error", (e: unknown) => console.warn("map error", (e as { error?: Error }).error?.message));
    this.map.on("mousemove", (e) => this.hover(e.point));
    this.map.getCanvas().addEventListener("mouseleave", () => this.hover(null));
    this.map.on("click", (e) => {
      const f = this.pick(e.point);
      o.onClick(f);
    });
  }

  get isReady() {
    return this.ready;
  }

  setTheme(theme: Theme, style: string) {
    if (theme === this.theme) return;
    this.theme = theme;
    this.ready = false;
    this.painted.clear();
    this.lowPainted.clear();
    this.map.setStyle(style, { diff: false });
  }

  setInitialTheme(theme: Theme) {
    this.theme = theme;
  }

  /** Registers a geography's features (ids = cube key indices). */
  addGeo(id: string, fc: FC) {
    if (this.sources.has(id)) return;
    this.sources.set(id, fc);
    if (this.ready) this.installGeo(id);
  }

  hasGeo(id: string) {
    return this.sources.has(id);
  }

  setCity(f: Feature) {
    this.city = f;
    if (this.ready) this.installCity();
  }

  setTransit(fc: FC) {
    this.transit = fc;
    if (this.ready) this.installTransit();
  }

  setOverlays(beltline: boolean, rail: boolean) {
    this.layersShown = { b: beltline, t: rail };
    if (this.ready) this.applyOverlayVisibility();
  }

  /** Shows one geography's data layers and (optionally) another's outlines on top. */
  show(active: string, outline: string | null) {
    this.active = active;
    this.outline = outline;
    if (!this.ready) return;
    for (const id of this.sources.keys()) {
      const vis = id === active ? "visible" : "none";
      for (const l of [`fill-${id}`, `hatch-${id}`, `line-${id}`, `hit-${id}`]) if (this.map.getLayer(l)) this.map.setLayoutProperty(l, "visibility", vis);
      const on = id === active ? this.channels() : [];
      for (const c of CHANNELS)
        if (this.map.getLayer(`heat-${c}-${id}`)) this.map.setLayoutProperty(`heat-${c}-${id}`, "visibility", on.includes(c) ? "visible" : "none");
      if (this.map.getLayer(`ovl-${id}`)) this.map.setLayoutProperty(`ovl-${id}`, "visibility", id === outline && id !== active ? "visible" : "none");
    }
  }

  setPalette(colors: string[], newColor: string) {
    if (colors.join() === this.colors.join() && newColor === this.newColor) return;
    this.colors = colors;
    this.newColor = newColor;
    if (!this.ready) return;
    for (const id of this.sources.keys()) {
      if (this.map.getLayer(`fill-${id}`)) this.map.setPaintProperty(`fill-${id}`, "fill-color", this.fillColor());
      for (const c of CHANNELS)
        if (this.map.getLayer(`heat-${c}-${id}`)) this.map.setPaintProperty(`heat-${c}-${id}`, "heatmap-color", this.heatColor(c));
    }
  }

  /** Grid only: true draws change scores (one heatmap per direction) instead of one gradient. */
  setDiverging(on: boolean) {
    if (on === this.diverging) return;
    this.diverging = on;
    if (this.ready && this.active) this.show(this.active, this.outline);
  }

  /** bins[k]: palette index, NEW_BIN, or -1 (not drawn); low[k] = 1 for thin value coverage. */
  paint(id: string, bins: Int8Array, low: Uint8Array | null) {
    if (!this.ready || !this.sources.has(id)) return;
    const prev = this.painted.get(id);
    const prevLow = this.lowPainted.get(id);
    const source = `src-${id}`;
    for (let k = 0; k < bins.length; k++) {
      const b = bins[k];
      const l = low ? low[k] : 0;
      if (prev && prev[k] === b && (prevLow ? prevLow[k] : 0) === l) continue;
      this.map.setFeatureState({ source, id: k }, { bin: b, low: l === 1 });
    }
    this.painted.set(id, bins.slice());
    this.lowPainted.set(id, low ? low.slice() : new Uint8Array(bins.length));
    for (const c of CHANNELS) {
      const heat = this.map.getSource(`heat-${c}-${id}`) as maplibregl.GeoJSONSource | undefined;
      if (heat) heat.setData(this.heatData(id, bins, this.channels().includes(c) ? c : null) as never);
    }
  }

  private channels(): Channel[] {
    return this.diverging ? DIVERGING : SEQ;
  }

  select(geo: string | null, k: number | null) {
    if (this.selected && this.ready && this.map.getSource(`src-${this.selected.geo}`))
      this.map.setFeatureState({ source: `src-${this.selected.geo}`, id: this.selected.k }, { sel: false });
    this.selected = geo != null && k != null ? { geo, k } : null;
    if (this.selected && this.ready && this.map.getSource(`src-${geo}`)) this.map.setFeatureState({ source: `src-${geo}`, id: k! }, { sel: true });
  }

  fitBounds(b: [number, number, number, number], animate: boolean) {
    this.map.fitBounds(b, { padding: 60, maxZoom: 14, animate });
  }

  // ------------------------------------------------------------------ internals

  private pick(point: maplibregl.Point): number | null {
    if (!this.active) return null;
    const layer = this.map.getLayer(`fill-${this.active}`) ? `fill-${this.active}` : `hit-${this.active}`;
    if (!this.map.getLayer(layer)) return null;
    // grid: the invisible cell circles answer, with a few pixels of slack, and the nearest
    // drawn center wins
    const pad = layer.startsWith("hit") ? 6 : 0;
    const box: [maplibregl.PointLike, maplibregl.PointLike] = [[point.x - pad, point.y - pad], [point.x + pad, point.y + pad]];
    const fs = this.map.queryRenderedFeatures(pad ? box : point, { layers: [layer] });
    let best: number | null = null;
    let bestD = Infinity;
    for (const f of fs) {
      if (typeof f.id !== "number") continue;
      if (!pad) return f.id;
      const st = this.map.getFeatureState({ source: `src-${this.active}`, id: f.id });
      if ((st.bin ?? -1) < 0) continue;
      const c = (f.geometry as unknown as Geometry).coordinates as [number, number];
      const p = this.map.project(c);
      const d = (p.x - point.x) ** 2 + (p.y - point.y) ** 2;
      if (d < bestD) [best, bestD] = [f.id, d];
    }
    return best;
  }

  private hover(point: maplibregl.Point | null) {
    const k = point ? this.pick(point) : null;
    if (k !== this.hovered && this.active && this.ready) {
      const source = `src-${this.active}`;
      if (this.hovered != null && this.map.getSource(source)) this.map.setFeatureState({ source, id: this.hovered }, { hover: false });
      if (k != null) this.map.setFeatureState({ source, id: k }, { hover: true });
      this.hovered = k;
    }
    let tr: maplibregl.MapGeoJSONFeature | null = null;
    if (point) {
      const layers = TRANSIT_LAYERS.filter((l) => this.map.getLayer(l));
      if (layers.length) tr = this.map.queryRenderedFeatures([[point.x - 3, point.y - 3], [point.x + 3, point.y + 3]], { layers })[0] ?? null;
    }
    this.map.getCanvas().style.cursor = k != null ? "pointer" : "";
    this.o.onHover(k, point ? { x: point.x, y: point.y } : null, tr);
  }

  /** The first label layer of the basemap: overlays go below it. */
  private beforeId(): string | undefined {
    return this.map.getStyle().layers?.find((l) => l.type === "symbol")?.id;
  }

  /** Data goes below the overlays (city line, transit) and the labels, whatever loaded first. */
  private dataBeforeId(): string | undefined {
    return this.map.getStyle().layers?.find((l) => l.type === "symbol" || l.id === "city-line" || l.id.startsWith("tr-") || l.id.startsWith("ovl-"))?.id;
  }

  private installAll() {
    this.addHatchImage();
    for (const id of this.sources.keys()) this.installGeo(id);
    this.installCity();
    this.installTransit();
    if (this.active) this.show(this.active, this.outline);
    this.hovered = null;
    if (this.selected) this.select(this.selected.geo, this.selected.k);
  }

  private addHatchImage() {
    if (this.map.hasImage("atl-hatch")) this.map.removeImage("atl-hatch");
    const n = 8;
    const data = new Uint8Array(n * n * 4);
    const [r, g, b, a] = this.theme === "dark" ? [0, 0, 0, 200] : [255, 255, 255, 230];
    for (let y = 0; y < n; y++)
      for (let x = 0; x < n; x++) {
        // 2px diagonal stripes
        if ((x + y) % n < 2) {
          const i = (y * n + x) * 4;
          data[i] = r;
          data[i + 1] = g;
          data[i + 2] = b;
          data[i + 3] = a;
        }
      }
    this.map.addImage("atl-hatch", { width: n, height: n, data }, { pixelRatio: 1 });
  }

  private fillColor(): maplibregl.ExpressionSpecification {
    const m: unknown[] = ["match", ["coalesce", ["feature-state", "bin"], -1]];
    this.colors.forEach((c, i) => m.push(i, c));
    m.push(NEW_BIN, this.newColor, "rgba(0,0,0,0)");
    return (this.colors.length ? m : ["literal", "rgba(0,0,0,0)"]) as maplibregl.ExpressionSpecification;
  }

  /** A channel's ramp, faint to strong. Change colors run from well below average (0) to well
   * above (4); the middle step (about average) is left clear. */
  private ramp(c: Channel): string[] {
    const cs = this.colors;
    if (c === "new") return [this.newColor];
    if (c === "down") return cs.length >= 5 ? [cs[1], cs[0]] : [];
    if (c === "up") return cs.length >= 5 ? [cs[3], cs[4]] : [];
    return cs;
  }

  /** Density 0 is transparent; the ramp spreads over the rest. */
  private heatColor(c: Channel): maplibregl.ExpressionSpecification {
    const r = this.ramp(c);
    const cs = r.length ? r : ["#cccccc"];
    const e: unknown[] = ["interpolate", ["linear"], ["heatmap-density"], 0, "rgba(0,0,0,0)", 0.05, cs[0] + "00"];
    // the faint end stays see-through so the busiest places, not the edges, catch the eye
    const alpha = (i: number) => Math.round(255 * Math.min(0.88, 0.45 + (0.55 * i) / Math.max(1, cs.length - 1))).toString(16).padStart(2, "0");
    cs.forEach((c, i) => e.push(0.1 + (0.6 * i) / Math.max(1, cs.length - 1), c + alpha(i)));
    return e as maplibregl.ExpressionSpecification;
  }

  /** Pixel size of `meters` at each zoom, as a zoom expression's stops. */
  private px(meters: number, scale: number | maplibregl.ExpressionSpecification): maplibregl.ExpressionSpecification {
    const at = (z: number) => (meters * 2 ** z) / MPP0;
    const mul = (z: number) => (typeof scale === "number" ? scale * at(z) : ["*", scale, at(z)]);
    return ["interpolate", ["exponential", 2], ["zoom"], 8, mul(8), 16, mul(16)] as maplibregl.ExpressionSpecification;
  }

  /** Heat points for one channel (null: none). Weights run from faint to strong in (0, 1]. */
  private heatData(id: string, bins: Int8Array, c: Channel | null): FC {
    const fc = this.sources.get(id)!;
    const n = Math.max(1, this.colors.length);
    const weight = (b: number): number => {
      if (b < 0) return 0;
      if (c === "seq") return b === NEW_BIN ? 0 : (b + 1) / n;
      if (c === "new") return b === NEW_BIN ? 1 : 0;
      if (c === "down") return b === 0 ? 1 : b === 1 ? 0.5 : 0;
      if (c === "up") return b === 4 ? 1 : b === 3 ? 0.5 : 0;
      return 0;
    };
    const features: Feature[] = [];
    for (let k = 0; k < bins.length; k++) {
      const w = weight(bins[k]);
      if (w > 0) features.push({ type: "Feature", properties: { w }, geometry: fc.features[k].geometry });
    }
    return { type: "FeatureCollection", features };
  }

  private installGrid(id: string) {
    const map = this.map;
    const before = this.dataBeforeId();
    const space = SPACING[id] ?? 800;
    for (const c of CHANNELS) {
      const hid = `heat-${c}-${id}`;
      if (!map.getSource(hid)) map.addSource(hid, { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      if (!map.getLayer(hid))
        map.addLayer(
          {
            id: hid,
            type: "heatmap",
            source: hid,
            layout: { visibility: "none" },
            paint: {
              "heatmap-weight": ["get", "w"],
              "heatmap-radius": this.px(space, 2.6),
              "heatmap-intensity": 1.3,
              "heatmap-color": this.heatColor(c),
            },
          },
          before,
        );
    }
    const sel: maplibregl.ExpressionSpecification = ["boolean", ["feature-state", "sel"], false];
    const hov: maplibregl.ExpressionSpecification = ["boolean", ["feature-state", "hover"], false];
    const drawn: maplibregl.ExpressionSpecification = [">=", ["coalesce", ["feature-state", "bin"], -1], 0];
    const ink = this.theme === "dark" ? "#ffffff" : "#141414";
    // invisible cells for picking (radius reaches the hexagon corners, so no gaps); hovered and
    // selected cells get a ring
    if (!map.getLayer(`hit-${id}`))
      map.addLayer(
        {
          id: `hit-${id}`,
          type: "circle",
          source: `src-${id}`,
          layout: { visibility: "none" },
          paint: {
            "circle-radius": ["interpolate", ["exponential", 2], ["zoom"],
              8, ["case", drawn, (0.58 * space * 2 ** 8) / MPP0, 0],
              16, ["case", drawn, (0.58 * space * 2 ** 16) / MPP0, 0]],
            "circle-opacity": 0,
            "circle-stroke-color": ink,
            "circle-stroke-width": ["case", sel, 2.5, hov, 2, 0],
            "circle-stroke-opacity": ["case", sel, 1, hov, 0.9, 0],
          },
        },
        before,
      );
  }

  private installGeo(id: string) {
    const map = this.map;
    const fc = this.sources.get(id)!;
    const isArea = !id.startsWith("r");
    if (!map.getSource(`src-${id}`)) map.addSource(`src-${id}`, { type: "geojson", data: fc as never, tolerance: isArea ? 0.375 : 0.05 });
    if (!isArea) return this.installGrid(id);
    const before = this.dataBeforeId();
    const dark = this.theme === "dark";
    const drawn: maplibregl.ExpressionSpecification = [">=", ["coalesce", ["feature-state", "bin"], -1], 0];
    const sel: maplibregl.ExpressionSpecification = ["boolean", ["feature-state", "sel"], false];
    const hov: maplibregl.ExpressionSpecification = ["boolean", ["feature-state", "hover"], false];
    if (!map.getLayer(`fill-${id}`))
      map.addLayer(
        {
          id: `fill-${id}`,
          type: "fill",
          source: `src-${id}`,
          layout: { visibility: "none" },
          paint: { "fill-color": this.fillColor(), "fill-opacity": dark ? 0.8 : 0.74, "fill-antialias": false },
        },
        before,
      );
    if (!map.getLayer(`hatch-${id}`))
      map.addLayer(
        {
          id: `hatch-${id}`,
          type: "fill",
          source: `src-${id}`,
          layout: { visibility: "none" },
          paint: { "fill-pattern": "atl-hatch", "fill-opacity": ["case", ["boolean", ["feature-state", "low"], false], 1, 0] },
        },
        before,
      );
    if (!map.getLayer(`line-${id}`))
      map.addLayer(
        {
          id: `line-${id}`,
          type: "line",
          source: `src-${id}`,
          layout: { visibility: "none", "line-join": "round" },
          paint: {
            "line-color": ["case", sel, dark ? "#ffffff" : "#141414", hov, dark ? "#ffffff" : "#141414", dark ? "#191919" : "#ffffff"],
            "line-width": ["case", sel, 2.75, hov, 1.5, isArea ? 0.8 : 0.4],
            "line-opacity": ["case", sel, 1, hov, 0.9, isArea ? 0.7 : ["case", drawn, 0.55, 0]],
          },
        },
        before,
      );
    if (isArea && !map.getLayer(`ovl-${id}`))
      map.addLayer(
        {
          id: `ovl-${id}`,
          type: "line",
          source: `src-${id}`,
          layout: { visibility: "none" },
          paint: {
            "line-color": dark ? "#e6e6e6" : "#282828",
            "line-width": ["case", sel, 3, 1],
            "line-opacity": ["case", sel, 1, 0.6],
          },
        },
        before,
      );
  }

  private installCity() {
    if (!this.city || this.map.getSource("src-city")) return;
    this.map.addSource("src-city", { type: "geojson", data: this.city as never });
    this.map.addLayer(
      {
        id: "city-line",
        type: "line",
        source: "src-city",
        paint: { "line-color": this.theme === "dark" ? "#c8c8c8" : "#3c3c3c", "line-width": 1.5, "line-opacity": 0.6 },
      },
      this.beforeId(),
    );
  }

  private installTransit() {
    if (!this.transit || this.map.getSource("src-transit")) return;
    const map = this.map;
    map.addSource("src-transit", { type: "geojson", data: this.transit as never });
    const dark = this.theme === "dark";
    const ink = dark ? "#f2f2f2" : "#1a1a1a";
    const casing = dark ? "#0a0a0a" : "#ffffff";
    const pink = dark ? "#f768a1" : "#d61e7d";
    const before = this.beforeId();
    const kind = (k: string): maplibregl.ExpressionSpecification => ["==", ["get", "kind"], k];
    const line = (id: string, filter: maplibregl.ExpressionSpecification, color: string, width: number, dash?: number[]) =>
      map.addLayer(
        {
          id,
          type: "line",
          source: "src-transit",
          filter,
          layout: { "line-cap": dash ? "butt" : "round", "line-join": "round" },
          paint: { "line-color": color, "line-width": width, ...(dash ? { "line-dasharray": dash } : {}) },
        },
        before,
      );
    const built: maplibregl.ExpressionSpecification = ["all", kind("beltline"), ["==", ["get", "built"], true]];
    const planned: maplibregl.ExpressionSpecification = ["all", kind("beltline"), ["!=", ["get", "built"], true]];
    line("tr-beltline-planned-casing", planned, casing, 5);
    line("tr-beltline-planned", planned, pink, 2.5, [1.5, 1]);
    line("tr-beltline-casing", built, casing, 7);
    line("tr-beltline", built, pink, 4);
    line("tr-rail-casing", ["any", kind("rail"), kind("streetcar")], casing, 6);
    line("tr-rail", kind("rail"), ink, 3);
    line("tr-streetcar", kind("streetcar"), ink, 2.5, [1.2, 0.8]);
    map.addLayer(
      {
        id: "tr-stations",
        type: "circle",
        source: "src-transit",
        filter: kind("station"),
        paint: { "circle-radius": 4.5, "circle-color": casing, "circle-stroke-color": ink, "circle-stroke-width": 2 },
      },
      before,
    );
    this.applyOverlayVisibility();
  }

  private applyOverlayVisibility() {
    const set = (ids: string[], on: boolean) =>
      ids.forEach((id) => this.map.getLayer(id) && this.map.setLayoutProperty(id, "visibility", on ? "visible" : "none"));
    set(["tr-beltline-planned-casing", "tr-beltline-planned", "tr-beltline-casing", "tr-beltline"], this.layersShown.b);
    set(["tr-rail-casing", "tr-rail", "tr-streetcar", "tr-stations"], this.layersShown.t);
  }
}

/** GeoJSON for a grid cube: one point per key at the cell center, id = key index. */
export function gridFeatures(K: number, ring: (k: number) => [number, number][]): FC {
  const features: Feature[] = [];
  for (let k = 0; k < K; k++) {
    const r = ring(k);
    const n = r.length > 1 && r[0][0] === r[r.length - 1][0] && r[0][1] === r[r.length - 1][1] ? r.length - 1 : r.length;
    let x = 0;
    let y = 0;
    for (let i = 0; i < n; i++) [x, y] = [x + r[i][0], y + r[i][1]];
    features.push({ type: "Feature", id: k, properties: {}, geometry: { type: "Point", coordinates: [x / n, y / n] } });
  }
  return { type: "FeatureCollection", features };
}

/** Area GeoJSON re-keyed to cube indices (areas without permits get ids past the cube). */
export function areaFeatures(fc: FC, index: Map<string, number>): FC {
  let extra = index.size;
  return {
    type: "FeatureCollection",
    features: fc.features.map((f: Feature) => {
      const name = (f.properties as { name: string }).name;
      return { ...f, id: index.get(name) ?? extra++ };
    }),
  };
}

export function bounds(geom: Geometry): [number, number, number, number] {
  let [x0, y0, x1, y1] = [Infinity, Infinity, -Infinity, -Infinity];
  const walk = (c: unknown): void => {
    if (Array.isArray(c) && typeof c[0] === "number") {
      x0 = Math.min(x0, c[0]);
      x1 = Math.max(x1, c[0]);
      y0 = Math.min(y0, c[1] as number);
      y1 = Math.max(y1, c[1] as number);
    } else if (Array.isArray(c)) c.forEach(walk);
  };
  walk(geom.coordinates);
  return [x0, y0, x1, y1];
}
