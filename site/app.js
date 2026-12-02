import Graph from "https://cdn.jsdelivr.net/npm/graphology@0.25/+esm";
import Sigma from "https://cdn.jsdelivr.net/npm/sigma@3/+esm";
import forceAtlas2 from "https://cdn.jsdelivr.net/npm/graphology-layout-forceatlas2@0.10/+esm";
import { EventMap } from "./map.js";

// Event type groups by CAMEO root code -> colour
const TYPES = [
  { name: "Diplomacy & statements", codes: ["01", "02", "03", "04", "05"], color: "#7aa2f7" },
  { name: "Material cooperation & aid", codes: ["06", "07", "08"], color: "#4fd1c5" },
  { name: "Tension & protest", codes: ["09", "10", "11", "12", "13", "14"], color: "#e0af68" },
  { name: "Force posture & coercion", codes: ["15", "16", "17"], color: "#ff9e64" },
  { name: "Violence", codes: ["18", "19", "20"], color: "#f7768e" },
];
const OTHER = { name: "Other", color: "#8b949e" };
// Events from structured feeds are coloured by domain rather than CAMEO type.
const DOMAINS = {
  disaster: { name: "Natural disaster (USGS, GDACS)", color: "#bb9af7" },
  finance: { name: "Markets & central banks (FRED, RSS)", color: "#9ece6a" },
  tech: { name: "Tech (Hacker News)", color: "#2ac3de" },
};
const SOURCES = { usgs: "USGS earthquake feed", gdacs: "GDACS disaster alert", fred: "FRED market data",
                  cb: "Central bank press release", hn: "Hacker News" };
const sourceOf = (n) => n.id.startsWith("fd-") ? n.id.split("-")[2] : "gdelt";
const isFeed = (n) => n.id.startsWith("fd-");
const typeOf = (n) => DOMAINS[n.domain] || TYPES.find((t) => t.codes.includes(n.code)) || OTHER;

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtDay = (d) => new Date(d + "T00:00:00Z").toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });

const state = {
  view: "graph", end: 0, window: 2, playing: null,
  countries: new Set(), topics: new Set(), topN: 60, hideIsolated: false, query: "",
  selected: null, hovered: null,
};
let data, renderer, graph, byId, eventMap, impRange = [0, 1];

// ------------------------------------------------------------------ startup

async function main() {
  try {
    const res = await fetch("data/graph.json", { cache: "no-cache" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    data = await res.json();
  } catch (e) {
    $("status").textContent = `Could not load data/graph.json (${e.message}). Run "infohub export" first.`;
    return;
  }
  if (!data.nodes.length) { $("status").textContent = "No events yet."; return; }

  byId = new Map(data.nodes.map((n) => [n.id, n]));
  // Rank within each day, separately for news (GDELT) and feed events, so the top-N slider
  // only thins out news and never hides an earthquake or a market move.
  const perDay = {};
  for (const n of [...data.nodes].sort((a, b) => b.importance - a.importance)) {
    const key = n.date + (isFeed(n) ? ":feed" : ":news");
    perDay[key] = (perDay[key] || 0) + 1;
    n.rank = perDay[key];
    n._search = (n.title + " " + (n.entities || []).join(" ") + " " + n.actors.join(" ")).toLowerCase();
  }
  const imps = data.nodes.map((n) => n.importance);
  impRange = [Math.min(...imps), Math.max(...imps)];
  $("meta").textContent = `${data.nodes.length} events · ${data.edges.length} links · updated ${new Date(data.generated_at).toLocaleString()}`;

  state.end = data.days.length - 1;
  Object.keys(data.countries).forEach((c) => state.countries.add(c));
  (data.topics || []).forEach((t) => state.topics.add(t));
  eventMap = new EventMap($("map"), { onSelect: select, colorOf: (n) => typeOf(n).color, radiusOf: (n) => 3 + 13 * scale(n) });
  buildControls();
  rebuild();
}

const scale = (n) => { const t = (n.importance - impRange[0]) / Math.max(impRange[1] - impRange[0], 1e-6); return t * t; };
const activeDays = () => new Set(data.days.slice(Math.max(0, state.end - state.window + 1), state.end + 1));

// ------------------------------------------------------------------ controls

function chip(label, on, onClick, title = "") {
  const b = document.createElement("button");
  b.className = "chip" + (on ? " on" : "");
  b.textContent = label;
  b.title = title;
  b.onclick = () => { onClick(); b.classList.toggle("on"); };
  return b;
}

function buildControls() {
  const renderCountries = () => {
    $("countries").replaceChildren(...Object.entries(data.countries).map(([iso, name]) =>
      chip(iso, state.countries.has(iso), () => { toggle(state.countries, iso); rebuild(); }, name)));
  };
  renderCountries();
  const counts = {};
  data.nodes.forEach((n) => { counts[n.topic] = (counts[n.topic] || 0) + 1; });
  $("topics").replaceChildren(...(data.topics || []).filter((t) => counts[t]).map((t) =>
    chip(`${t} ${counts[t]}`, state.topics.has(t), () => { toggle(state.topics, t); rebuild(); })));
  $("all-countries").onclick = () => { Object.keys(data.countries).forEach((c) => state.countries.add(c)); renderCountries(); rebuild(); };
  $("no-countries").onclick = () => { state.countries.clear(); renderCountries(); rebuild(); };

  $("topn").value = state.topN;
  $("topn-out").textContent = state.topN;
  $("topn").oninput = (e) => { state.topN = +e.target.value; $("topn-out").textContent = state.topN; };
  $("topn").onchange = rebuild;
  $("hide-isolated").onchange = (e) => { state.hideIsolated = e.target.checked; rebuild(); };
  $("search").oninput = (e) => {
    state.query = e.target.value.trim().toLowerCase();
    if (state.view === "graph") renderer?.refresh(); else refreshMap();
  };
  $("close").onclick = () => select(null);
  $("legend").replaceChildren(...[...TYPES, OTHER, ...Object.values(DOMAINS)].map((t) => {
    const li = document.createElement("li");
    li.innerHTML = `<span class="dot" style="background:${t.color}"></span>${esc(t.name)}`;
    return li;
  }));

  // view switch
  document.querySelectorAll("[data-view]").forEach((b) => {
    b.onclick = () => setView(b.dataset.view);
  });

  // timeline
  const slider = $("tl-slider");
  slider.max = data.days.length - 1;
  slider.value = state.end;
  slider.oninput = () => { state.end = +slider.value; rebuild(); };
  $("tl-window").value = String(state.window);
  $("tl-window").onchange = (e) => { state.window = +e.target.value; rebuild(); };
  $("tl-play").onclick = togglePlay;
}

function toggle(set, v) { set.has(v) ? set.delete(v) : set.add(v); }

function togglePlay() {
  if (state.playing) {
    clearInterval(state.playing);
    state.playing = null;
    $("tl-play").textContent = "▶";
    return;
  }
  $("tl-play").textContent = "❚❚";
  if (state.end >= data.days.length - 1) state.end = Math.min(state.window - 1, data.days.length - 1);
  rebuild();
  state.playing = setInterval(() => {
    if (state.end >= data.days.length - 1) return togglePlay();
    state.end += 1;
    rebuild();
  }, 1800);
}

function renderTimeline(filteredAllDays) {
  const counts = data.days.map((d) => filteredAllDays.filter((n) => n.date === d).length);
  const max = Math.max(...counts, 1);
  const active = activeDays();
  $("tl-bars").replaceChildren(...data.days.map((d, i) => {
    const b = document.createElement("button");
    b.className = "bar" + (active.has(d) ? " on" : "");
    b.title = `${fmtDay(d)}: ${counts[i]} events`;
    const label = i === 0 || d.endsWith("-01") ? fmtDay(d) : String(+d.slice(8));   // month only where it changes
    b.innerHTML = `<span style="height:${Math.round(100 * counts[i] / max)}%"></span><em>${label}</em>`;
    b.onclick = () => { state.end = i; rebuild(); };
    return b;
  }));
  $("tl-slider").value = state.end;
  const days = [...active];
  $("tl-label").textContent = days.length > 1 ? `${fmtDay(days[0])} – ${fmtDay(days.at(-1))}` : fmtDay(days[0]);
}

// ------------------------------------------------------------------ filtering

function passesFilters(n) {
  return (isFeed(n) || n.rank <= state.topN) && state.topics.has(n.topic || "other") &&
    (n.countries.length === 0 || n.countries.some((c) => state.countries.has(c)));   // global events always show
}

function visibleNodes() {
  const days = activeDays();
  return data.nodes.filter((n) => days.has(n.date) && passesFilters(n));
}

function rebuild() {
  renderTimeline(data.nodes.filter(passesFilters));
  const nodes = visibleNodes();
  const ids = new Set(nodes.map((n) => n.id));
  graph = new Graph({ type: "undirected" });
  for (const n of nodes) {
    graph.addNode(n.id, {
      label: n.title, search: n._search,
      x: Math.random() * 100, y: Math.random() * 100,
      size: 3 + 14 * scale(n), color: typeOf(n).color,
    });
  }
  for (const e of data.edges) {
    if (ids.has(e.source) && ids.has(e.target) && !graph.hasEdge(e.source, e.target)) {
      const base = e.type === "continues" ? "#9d7cd8" : "#3a4452";
      graph.addEdge(e.source, e.target, { size: 0.5 + 2.5 * e.confidence, color: base, confidence: e.confidence });
    }
  }
  if (state.hideIsolated) graph.forEachNode((id) => { if (graph.degree(id) === 0) graph.dropNode(id); });
  if (state.selected && !graph.hasNode(state.selected)) select(null);

  if (state.view === "graph") renderGraph(); else refreshMap();
}

// ------------------------------------------------------------------ graph view

function renderGraph() {
  if (graph.order > 1) {
    const settings = forceAtlas2.inferSettings(graph);
    forceAtlas2.assign(graph, { iterations: 400, settings: { ...settings, gravity: 1.5, scalingRatio: 8, barnesHutOptimize: graph.order > 300 } });
  }
  if (renderer) renderer.kill();
  renderer = new Sigma(graph, $("graph"), {
    labelColor: { color: "#c9d1d9" }, labelSize: 12, labelRenderedSizeThreshold: 9,
    labelFont: "ui-sans-serif, system-ui, sans-serif", defaultEdgeColor: "#3a4452",
    nodeReducer, edgeReducer, zIndex: true,
    allowInvalidContainer: true,   // the container can be 0px wide while the page is still laying out
  });
  renderer.on("clickNode", ({ node }) => select(node));
  renderer.on("clickStage", () => select(null));
  renderer.on("enterNode", ({ node }) => { state.hovered = node; renderer.refresh(); });
  renderer.on("leaveNode", () => { state.hovered = null; renderer.refresh(); });
  $("status").textContent = graph.order ? "" : "No events match these filters.";
}

// Keep the canvas in step with its container (initial layout, view switches, window resizes).
new ResizeObserver(() => { renderer?.resize(); renderer?.refresh(); }).observe($("graph"));

function focusSet() {
  const f = state.hovered || state.selected;
  if (!f || !graph.hasNode(f)) return null;
  return new Set([f, ...graph.neighbors(f)]);
}

function nodeReducer(id, attrs) {
  const res = { ...attrs };
  const focus = focusSet();
  const q = state.query;
  if (q && !attrs.search.includes(q)) { res.color = "#2a3039"; res.label = ""; }
  else if (q) { res.highlighted = true; res.forceLabel = true; }
  if (focus) {
    if (focus.has(id)) { res.forceLabel = true; res.zIndex = 1; }
    else { res.color = "#2a3039"; res.label = ""; }
  }
  if (id === state.selected) res.highlighted = true;
  return res;
}

function edgeReducer(id, attrs) {
  const res = { ...attrs };
  const f = state.hovered || state.selected;
  if (f) {
    const [s, t] = graph.extremities(id);
    if (s === f || t === f) { res.color = "#7aa2f7"; res.zIndex = 1; } else res.hidden = true;
  }
  return res;
}

// ------------------------------------------------------------------ map view

async function refreshMap() {
  const nodes = graph.nodes().map((id) => byId.get(id));
  const links = state.selected
    ? data.edges.filter((e) => (e.source === state.selected || e.target === state.selected)
        && graph.hasNode(e.source) && graph.hasNode(e.target))
    : [];
  try {
    const { located, total } = await eventMap.update(nodes, { query: state.query, selected: state.selected, links });
    $("map-note").textContent = `${located} of ${total} events have a location` +
      (total > located ? " (markets and tech stories don't)" : "");
    $("status").textContent = total ? "" : "No events match these filters.";
  } catch (e) {
    $("status").textContent = `Map unavailable: ${e.message}`;
  }
}

function setView(view) {
  state.view = view;
  document.querySelectorAll("[data-view]").forEach((b) => b.classList.toggle("on", b.dataset.view === view));
  $("graph").hidden = view !== "graph";
  $("map-wrap").hidden = view !== "map";
  rebuild();
}

// ------------------------------------------------------------------ detail panel

function select(id) {
  state.selected = id;
  if (state.view === "graph") renderer?.refresh(); else refreshMap();
  if (!id) { $("detail").hidden = true; return; }
  const n = byId.get(id);
  const t = typeOf(n);
  const links = data.edges
    .filter((e) => e.source === id || e.target === id)
    .map((e) => ({ other: byId.get(e.source === id ? e.target : e.source), e }))
    .filter((x) => x.other)
    .sort((a, b) => b.e.confidence - a.e.confidence);
  const host = (u) => { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return u; } };

  $("detail-body").innerHTML = `
    <h3><a href="${esc(n.url)}" target="_blank" rel="noopener">${esc(n.title)}</a></h3>
    <div><span class="dot" style="display:inline-block;background:${t.color}"></span>
      <span class="muted small">${esc(sourceOf(n) === "gdelt" ? (data.cameo[n.code] || "Unclassified") + " · " + t.name : SOURCES[sourceOf(n)] || n.domain)} · topic: ${esc(n.topic)}</span></div>
    <dl class="facts">
      <dt>Date</dt><dd>${esc(n.date)}</dd>
      <dt>Countries</dt><dd>${n.countries.map((c) => esc(data.countries[c] || c)).join(", ") || "Global / outside scope"}</dd>
      <dt>Entities</dt><dd>${esc((n.entities || []).join(", ") || "—")}</dd>
      ${isFeed(n) ? "" : `<dt>GDELT actors</dt><dd>${esc(n.actors.join(", ") || "—")}</dd>
      <dt>Coverage</dt><dd>${n.sources} distinct ${n.sources === 1 ? "story" : "stories"}</dd>`}
      <dt>Importance</dt><dd>${n.importance.toFixed(2)} (#${n.rank} ${isFeed(n) ? "feed event" : "news event"} that day)</dd>
    </dl>
    <h4>Connected events (${links.length})</h4>
    <ol>${links.map(({ other, e }) => `
      <li><button class="link" data-id="${esc(other.id)}">${esc(other.title)}</button>
        <div class="why">${esc(other.date)} · ${e.type === "continues" ? "continues · " : ""}${Math.round(e.confidence * 100)}% · ${esc(e.reason || "")}
        ${graph.hasNode(other.id) ? "" : " · <em>hidden by filters</em>"}</div></li>`).join("") || '<li class="muted small">None yet</li>'}
    </ol>
    <h4>Sources</h4>
    <div class="sources">${n.urls.map((u) => `<a href="${esc(u)}" target="_blank" rel="noopener">${esc(host(u))}</a>`).join("")}</div>`;
  $("detail-body").querySelectorAll("button[data-id]").forEach((b) => {
    b.onclick = () => {
      const target = b.dataset.id;
      const other = byId.get(target);
      if (!activeDays().has(other.date)) {      // move the timeline so the linked event is in view
        const idx = data.days.indexOf(other.date);
        state.end = Math.max(idx, Math.min(data.days.length - 1, idx + state.window - 1));
        rebuild();
      }
      select(target);
      if (state.view === "map") eventMap.flyTo(target);
    };
  });
  $("detail").hidden = false;
}

main();
