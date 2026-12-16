/**
 * Native MapLibre layers for the data, overlays and interaction (no deck.gl).
 *
 * Each geography is one GeoJSON source whose features carry the cube key index as their id.
 * Areas (neighborhoods, NPUs) are polygons filled by feature-state "bin". Grid cells (H3) are
 * points at the cell centers, drawn two ways: a heatmap gradient when zoomed out, fading into
 * bubbles (radius and color from feature-state) when zoomed in. A time step only updates the
 * cells that changed. Data layers sit under the basemap's labels so place names stay readable.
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
/** Gradient below this zoom, bubbles above (they cross-fade over one zoom level). */
export const BUBBLE_ZOOM = 12;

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
  private sizes = new Map<string, Float32Array>();
  private heatOn = true;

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
    this.sizes.clear();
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
      for (const l of [`fill-${id}`, `hatch-${id}`, `line-${id}`, `bub-${id}`]) if (this.map.getLayer(l)) this.map.setLayoutProperty(l, "visibility", vis);
      if (this.map.getLayer(`heat-${id}`)) this.map.setLayoutProperty(`heat-${id}`, "visibility", id === active && this.heatOn ? "visible" : "none");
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
      if (this.map.getLayer(`bub-${id}`)) {
        this.map.setPaintProperty(`bub-${id}`, "circle-color", this.fillColor());
        this.map.setPaintProperty(`bub-${id}`, "circle-stroke-color", this.strokeColor());
      }
      if (this.map.getLayer(`heat-${id}`)) this.map.setPaintProperty(`heat-${id}`, "heatmap-color", this.heatColor());
    }
  }

  /** Grid only: false draws bubbles at every zoom (diverging change scores don't blend). */
  setHeat(on: boolean) {
    if (on === this.heatOn) return;
    this.heatOn = on;
    if (!this.ready) return;
    for (const id of this.sources.keys())
      if (this.map.getLayer(`bub-${id}`)) {
        this.map.setPaintProperty(`bub-${id}`, "circle-opacity", this.bubbleOpacity(id));
        this.map.setPaintProperty(`bub-${id}`, "circle-stroke-opacity", this.strokeOpacity());
      }
    if (this.active) this.show(this.active, this.outline);
  }

  /** bins[k]: palette index, NEW_BIN, or -1 (not drawn); low[k] = 1 for thin value coverage;
   * sizes[k]: bubble size, 1 = the top of the color scale (grid only). */
  paint(id: string, bins: Int8Array, low: Uint8Array | null, sizes: Float32Array | null = null) {
    if (!this.ready || !this.sources.has(id)) return;
    const prev = this.painted.get(id);
    const prevLow = this.lowPainted.get(id);
    const prevSize = this.sizes.get(id);
    const source = `src-${id}`;
    for (let k = 0; k < bins.length; k++) {
      const b = bins[k];
      const l = low ? low[k] : 0;
      const sz = sizes ? sizes[k] : 0;
      if (prev && prev[k] === b && (prevLow ? prevLow[k] : 0) === l && (prevSize ? prevSize[k] : 0) === sz) continue;
      this.map.setFeatureState({ source, id: k }, sizes ? { bin: b, low: l === 1, s: sz } : { bin: b, low: l === 1 });
    }
    this.painted.set(id, bins.slice());
    this.lowPainted.set(id, low ? low.slice() : new Uint8Array(bins.length));
    if (sizes) this.sizes.set(id, sizes.slice());
    const heat = this.map.getSource(`heat-${id}`) as maplibregl.GeoJSONSource | undefined;
    if (heat && this.heatOn) heat.setData(this.heatData(id, bins) as never);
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
    const layer = this.map.getLayer(`fill-${this.active}`) ? `fill-${this.active}` : `bub-${this.active}`;
    if (!this.map.getLayer(layer)) return null;
    // grid: a few pixels of slack, and the cell under the gradient answers too (bubbles at
    // opacity 0 still render for picking); the nearest drawn center wins
    const pad = layer.startsWith("bub") ? 6 : 0;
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

  private strokeColor(): maplibregl.ExpressionSpecification {
    const dark = this.theme === "dark";
    const sel: maplibregl.ExpressionSpecification = ["boolean", ["feature-state", "sel"], false];
    const hov: maplibregl.ExpressionSpecification = ["boolean", ["feature-state", "hover"], false];
    // thin value coverage: a ring in the bubble's own color around a pale fill
    return ["case", sel, dark ? "#ffffff" : "#141414", hov, dark ? "#ffffff" : "#141414",
      ["boolean", ["feature-state", "low"], false], this.fillColor(), dark ? "rgba(0,0,0,0.55)" : "rgba(255,255,255,0.85)"] as maplibregl.ExpressionSpecification;
  }

  /** Density 0 is transparent; the palette spreads over the rest. */
  private heatColor(): maplibregl.ExpressionSpecification {
    const cs = this.colors.length ? this.colors : ["#cccccc"];
    const e: unknown[] = ["interpolate", ["linear"], ["heatmap-density"], 0, "rgba(0,0,0,0)", 0.05, cs[0] + "00"];
    // the faint end stays see-through so the busiest places, not the edges, catch the eye
    const alpha = (i: number) => Math.round(255 * Math.min(0.88, 0.3 + (0.7 * i) / Math.max(1, cs.length - 1))).toString(16).padStart(2, "0");
    cs.forEach((c, i) => e.push(0.12 + (0.88 * i) / Math.max(1, cs.length - 1), c + alpha(i)));
    return e as maplibregl.ExpressionSpecification;
  }

  /** Pixel size of `meters` at each zoom, as a zoom expression's stops. */
  private px(meters: number, scale: number | maplibregl.ExpressionSpecification): maplibregl.ExpressionSpecification {
    const at = (z: number) => (meters * 2 ** z) / MPP0;
    const mul = (z: number) => (typeof scale === "number" ? scale * at(z) : ["*", scale, at(z)]);
    return ["interpolate", ["exponential", 2], ["zoom"], 8, mul(8), 16, mul(16)] as maplibregl.ExpressionSpecification;
  }

  private bubbleOpacity(_id: string): maplibregl.ExpressionSpecification | number {
    const drawn: maplibregl.ExpressionSpecification = [">=", ["coalesce", ["feature-state", "bin"], -1], 0];
    const low: maplibregl.ExpressionSpecification = ["boolean", ["feature-state", "low"], false];
    const full: maplibregl.ExpressionSpecification = ["case", drawn, ["case", low, 0.25, 0.85], 0];
    if (!this.heatOn) return full;
    return ["interpolate", ["linear"], ["zoom"], BUBBLE_ZOOM - 0.75, 0, BUBBLE_ZOOM, full] as maplibregl.ExpressionSpecification;
  }

  /** Hovered and selected cells keep their ring over the gradient. */
  private strokeOpacity(): maplibregl.ExpressionSpecification {
    const on: maplibregl.ExpressionSpecification = ["any", ["boolean", ["feature-state", "sel"], false], ["boolean", ["feature-state", "hover"], false]];
    if (!this.heatOn) return ["literal", 1] as unknown as maplibregl.ExpressionSpecification;
    return ["interpolate", ["linear"], ["zoom"], BUBBLE_ZOOM - 0.75, ["case", on, 1, 0], BUBBLE_ZOOM, 1];
  }

  private heatData(id: string, bins: Int8Array): FC {
    const fc = this.sources.get(id)!;
    const n = Math.max(1, this.colors.length);
    const features: Feature[] = [];
    for (let k = 0; k < bins.length; k++) {
      const b = bins[k];
      if (b < 0 || b === NEW_BIN) continue;
      features.push({ type: "Feature", properties: { w: ((b + 1) / n) ** 2 }, geometry: fc.features[k].geometry });
    }
    return { type: "FeatureCollection", features };
  }

  private installGrid(id: string) {
    const map = this.map;
    const before = this.dataBeforeId();
    const space = SPACING[id] ?? 800;
    if (!map.getSource(`heat-${id}`)) map.addSource(`heat-${id}`, { type: "geojson", data: { type: "FeatureCollection", features: [] } });
    if (!map.getLayer(`heat-${id}`))
      map.addLayer(
        {
          id: `heat-${id}`,
          type: "heatmap",
          source: `heat-${id}`,
          layout: { visibility: "none" },
          paint: {
            "heatmap-weight": ["get", "w"],
            "heatmap-radius": this.px(space, 2.6),
            "heatmap-intensity": 1.3,
            "heatmap-color": this.heatColor(),
            "heatmap-opacity": ["interpolate", ["linear"], ["zoom"], BUBBLE_ZOOM - 0.75, 1, BUBBLE_ZOOM + 0.25, 0],
          },
        },
        before,
      );
    const fs: maplibregl.ExpressionSpecification = ["coalesce", ["feature-state", "s"], 0];
    const sel: maplibregl.ExpressionSpecification = ["boolean", ["feature-state", "sel"], false];
    const hov: maplibregl.ExpressionSpecification = ["boolean", ["feature-state", "hover"], false];
    const drawn: maplibregl.ExpressionSpecification = [">=", ["coalesce", ["feature-state", "bin"], -1], 0];
    if (!map.getLayer(`bub-${id}`))
      map.addLayer(
        {
          id: `bub-${id}`,
          type: "circle",
          source: `src-${id}`,
          layout: { visibility: "none" },
          paint: {
            // area ~ value: radius = sqrt(size) of half the cell spacing, at least 2 px
            "circle-radius": ["interpolate", ["exponential", 2], ["zoom"],
              8, ["case", drawn, ["max", 2, ["*", ["sqrt", fs], (0.5 * space * 2 ** 8) / MPP0]], 0],
              16, ["case", drawn, ["max", 2, ["*", ["sqrt", fs], (0.5 * space * 2 ** 16) / MPP0]], 0]],
            "circle-color": this.fillColor(),
            "circle-opacity": this.bubbleOpacity(id),
            "circle-stroke-color": this.strokeColor(),
            "circle-stroke-width": ["case", sel, 2.5, hov, 2, drawn, 1, 0],
            "circle-stroke-opacity": this.strokeOpacity(),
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
