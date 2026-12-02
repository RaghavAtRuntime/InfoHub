import Graph from "https://cdn.jsdelivr.net/npm/graphology@0.25/+esm";
import Sigma from "https://cdn.jsdelivr.net/npm/sigma@3/+esm";
import forceAtlas2 from "https://cdn.jsdelivr.net/npm/graphology-layout-forceatlas2@0.10/+esm";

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
const typeOf = (n) => DOMAINS[n.domain] || TYPES.find((t) => t.codes.includes(n.code)) || OTHER;

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const state = { days: new Set(), countries: new Set(), topics: new Set(), topN: 60, hideIsolated: false, query: "", selected: null, hovered: null };
let data, renderer, graph, byId;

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
  // rank within each day
  const perDay = {};
  for (const n of [...data.nodes].sort((a, b) => b.importance - a.importance)) {
    perDay[n.date] = (perDay[n.date] || 0) + 1;
    n.rank = perDay[n.date];
  }
  $("meta").textContent = `${data.nodes.length} events · ${data.edges.length} links · updated ${new Date(data.generated_at).toLocaleString()}`;

  const days = data.days;
  days.slice(-2).forEach((d) => state.days.add(d));
  Object.keys(data.countries).forEach((c) => state.countries.add(c));
  (data.topics || []).forEach((t) => state.topics.add(t));
  buildControls();
  rebuild();
  $("status").textContent = "";
}

function chip(label, on, onClick, title = "") {
  const b = document.createElement("button");
  b.className = "chip" + (on ? " on" : "");
  b.textContent = label;
  b.title = title;
  b.onclick = () => { onClick(); b.classList.toggle("on"); };
  return b;
}

function buildControls() {
  const fmt = (d) => new Date(d + "T00:00:00Z").toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
  for (const d of data.days) {
    $("days").append(chip(fmt(d), state.days.has(d), () => { toggle(state.days, d); rebuild(); }));
  }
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
  $("search").oninput = (e) => { state.query = e.target.value.trim().toLowerCase(); renderer?.refresh(); };
  $("close").onclick = () => select(null);
  $("legend").replaceChildren(...[...TYPES, OTHER, ...Object.values(DOMAINS)].map((t) => {
    const li = document.createElement("li");
    li.innerHTML = `<span class="dot" style="background:${t.color}"></span>${esc(t.name)}`;
    return li;
  }));
}

function toggle(set, v) { set.has(v) ? set.delete(v) : set.add(v); }

function visibleNodes() {
  return data.nodes.filter((n) =>
    state.days.has(n.date) && n.rank <= state.topN && state.topics.has(n.topic || "other") &&
    (n.countries.length === 0 || n.countries.some((c) => state.countries.has(c))));   // global events always show
}

function rebuild() {
  const nodes = visibleNodes();
  const ids = new Set(nodes.map((n) => n.id));
  graph = new Graph({ type: "undirected" });
  const maxImp = Math.max(...nodes.map((n) => n.importance), 1);
  const minImp = Math.min(...nodes.map((n) => n.importance), 0);
  for (const n of nodes) {
    const t = (n.importance - minImp) / Math.max(maxImp - minImp, 1e-6);
    graph.addNode(n.id, {
      label: n.title, search: (n.title + " " + (n.entities || []).join(" ") + " " + n.actors.join(" ")).toLowerCase(),
      x: Math.random() * 100, y: Math.random() * 100,
      size: 3 + 14 * t * t, color: typeOf(n).color,
    });
  }
  for (const e of data.edges) {
    if (ids.has(e.source) && ids.has(e.target) && !graph.hasEdge(e.source, e.target)) {
      const base = e.type === "continues" ? "#9d7cd8" : "#3a4452";
      graph.addEdge(e.source, e.target, { size: 0.5 + 2.5 * e.confidence, color: base, confidence: e.confidence });
    }
  }
  if (state.hideIsolated) graph.forEachNode((id) => { if (graph.degree(id) === 0) graph.dropNode(id); });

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
  if (state.selected && !graph.hasNode(state.selected)) select(null);
  $("status").textContent = graph.order ? "" : "No events match these filters.";
}

// Keep the canvas in step with its container (initial layout, side panel opening, window resizes).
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

function select(id) {
  state.selected = id;
  renderer?.refresh();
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
      <dt>GDELT actors</dt><dd>${esc(n.actors.join(", ") || "—")}</dd>
      ${sourceOf(n) === "gdelt" ? `<dt>Coverage</dt><dd>${n.sources} distinct ${n.sources === 1 ? "story" : "stories"}</dd>` : ""}
      <dt>Importance</dt><dd>${n.importance.toFixed(2)} (#${n.rank} that day)</dd>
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
      if (!graph.hasNode(target)) { state.days.add(other.date); rebuildDays(); rebuild(); }
      select(target);
    };
  });
  $("detail").hidden = false;
}

function rebuildDays() {
  $("days").querySelectorAll(".chip").forEach((b, i) => b.classList.toggle("on", state.days.has(data.days[i])));
}

main();
