// Map view: events with a location, drawn with MapLibre GL on a free CARTO basemap.
// MapLibre is loaded lazily the first time the map is opened.

const MAPLIBRE = "https://cdn.jsdelivr.net/npm/maplibre-gl@4";
const STYLE = "https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json";
const FALLBACK_STYLE = "https://demotiles.maplibre.org/style.json";

function loadMapLibre() {
  if (window.maplibregl) return Promise.resolve(window.maplibregl);
  const css = document.createElement("link");
  css.rel = "stylesheet";
  css.href = `${MAPLIBRE}/dist/maplibre-gl.css`;
  document.head.append(css);
  return new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = `${MAPLIBRE}/dist/maplibre-gl.js`;
    s.onload = () => resolve(window.maplibregl);
    s.onerror = () => reject(new Error("could not load MapLibre"));
    document.head.append(s);
  });
}

// Many GDELT events share a country or city centroid; fan duplicates out in a small spiral.
function spread(nodes) {
  const seen = new Map();
  return nodes.map((n) => {
    const key = `${n.lat.toFixed(2)},${n.lon.toFixed(2)}`;
    const k = seen.get(key) || 0;
    seen.set(key, k + 1);
    if (k === 0) return [n.lon, n.lat];
    const angle = k * 2.4, r = 0.35 * Math.sqrt(k);
    return [n.lon + r * Math.cos(angle), n.lat + r * Math.sin(angle)];
  });
}

export class EventMap {
  constructor(container, { onSelect, colorOf, radiusOf }) {
    this.container = container;
    this.onSelect = onSelect;
    this.colorOf = colorOf;
    this.radiusOf = radiusOf;
    this.ready = null;
    this.coords = new Map();
  }

  ensure() {
    if (this.ready) return this.ready;
    this.ready = loadMapLibre().then((maplibregl) => new Promise((resolve) => {
      this.map = new maplibregl.Map({
        container: this.container, style: STYLE, center: [40, 35], zoom: 1.4,
        attributionControl: { compact: true },
      });
      this.map.on("error", (e) => {     // basemap unavailable -> simpler public style
        if (!this.fellBack && String(e?.error?.message || "").match(/style|fetch|404|Failed/i)) {
          this.fellBack = true;
          this.map.setStyle(FALLBACK_STYLE);
        }
      });
      this.map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
      this.popup = new maplibregl.Popup({ closeButton: false, closeOnClick: false, offset: 8 });
      this.map.on("load", () => {
        this.map.addSource("links", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
        this.map.addSource("events", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
        this.map.addLayer({ id: "links", type: "line", source: "links",
          paint: { "line-color": "#7aa2f7", "line-width": ["get", "w"], "line-opacity": 0.8 } });
        this.map.addLayer({ id: "events", type: "circle", source: "events",
          paint: {
            "circle-color": ["get", "color"], "circle-radius": ["get", "r"],
            "circle-opacity": ["case", ["get", "dim"], 0.15, 0.85],
            "circle-stroke-color": ["case", ["get", "sel"], "#ffffff", "#0f1216"],
            "circle-stroke-width": ["case", ["get", "sel"], 2.5, 0.8],
          } });
        this.map.on("click", "events", (e) => this.onSelect(e.features[0].properties.id));
        this.map.on("mouseenter", "events", (e) => {
          this.map.getCanvas().style.cursor = "pointer";
          const f = e.features[0];
          this.popup.setLngLat(f.geometry.coordinates).setText(f.properties.title).addTo(this.map);
        });
        this.map.on("mouseleave", "events", () => { this.map.getCanvas().style.cursor = ""; this.popup.remove(); });
        resolve(this.map);
      });
    }));
    return this.ready;
  }

  async update(nodes, { query = "", selected = null, links = [] } = {}) {
    await this.ensure();
    const located = nodes.filter((n) => Number.isFinite(n.lat) && Number.isFinite(n.lon));
    const pts = spread(located);
    this.coords = new Map(located.map((n, i) => [n.id, pts[i]]));
    const features = located.map((n, i) => ({
      type: "Feature", geometry: { type: "Point", coordinates: pts[i] },
      properties: {
        id: n.id, title: n.title, color: this.colorOf(n), r: this.radiusOf(n),
        dim: !!query && !n._search.includes(query), sel: n.id === selected,
      },
    }));
    // draw the most important on top
    features.sort((a, b) => a.properties.r - b.properties.r);
    this.map.getSource("events").setData({ type: "FeatureCollection", features });
    const lines = links
      .filter((l) => this.coords.has(l.source) && this.coords.has(l.target))
      .map((l) => ({ type: "Feature", properties: { w: 1 + 3 * l.confidence },
        geometry: { type: "LineString", coordinates: [this.coords.get(l.source), this.coords.get(l.target)] } }));
    this.map.getSource("links").setData({ type: "FeatureCollection", features: lines });
    this.map.resize();
    if (!this.fitted && pts.length) {        // first time: frame everything that's shown
      this.fitted = true;
      const lons = pts.map((p) => p[0]), lats = pts.map((p) => p[1]);
      this.map.fitBounds([[Math.min(...lons), Math.min(...lats)], [Math.max(...lons), Math.max(...lats)]],
        { padding: 40, maxZoom: 4, duration: 0 });
    }
    return { located: located.length, total: nodes.length };
  }

  flyTo(id) {
    const c = this.coords.get(id);
    if (c && this.map) this.map.easeTo({ center: c, zoom: Math.max(this.map.getZoom(), 3) });
  }

  resize() { this.map?.resize(); }
}
