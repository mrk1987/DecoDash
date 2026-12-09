// Client display labels - empty by default; DecoDash shows MACs.
// Populate this map (or wire a config source) for friendly names.
const clientLabels = {};
const view = Object.fromEntries(
  ["refresh", "live", "summary", "coverage", "overview-detail", "polled-at", "snapshot-age",
   "node-count", "status-message", "node-list", "history-detail",
   "history-range", "latency-chart", "range-start", "range-end",
   "history-legend", "status-nodes",
   "activity-list", "activity-empty", "topology-empty", "topology-tree",
   "node-filter", "live-badge", "live-empty", "device-nodes",
   "live-detail",
   "client-table", "client-rows", "client-empty", "clients-detail", "mask-clients",
   "mesh-links-table", "mesh-links-body", "mesh-links-empty",
   "radio-nodes", "network-nodes", "fleet-grid", "overview-backhaul",
   "survey-age", "survey-empty", "survey-error", "survey-ranked-table",
   "survey-ranked-body", "survey-nodes",
   "survey-history-table", "survey-history-body", "survey-history-stats",
   "survey-history-empty", "survey-history-error",
   "view-title", "view-detail", "airtime", "site-dot",
   "action-log", "action-log-empty", "client-action-result",
   "wg-server-node", "wg-server-panel",
   "wg-client-node", "wg-client-lan", "wg-client-generate",
   "wg-client-status", "wg-client-config", "wg-client-note",
   "dns-status", "dns-services", "dns-block-count",
   "dns-domain-input", "dns-domain-add", "dns-domain-list",
   "dns-recent", "dns-list-count", "dns-list-rows",
   "dns-list-url", "dns-list-add",
   "dns-upstream-current", "dns-upstream-mode", "dns-upstream-address",
   "dns-upstream-auth-label", "dns-upstream-auth",
   "dns-upstream-port-label", "dns-upstream-port",
   "dns-upstream-address2", "dns-upstream-auth2-label",
   "dns-upstream-auth2", "dns-upstream-port2-label",
   "dns-upstream-port2", "dns-upstream-apply",
   "log-status", "log-services", "log-feed-count", "log-feed-rows",
   "log-source-filter", "log-limit", "log-refresh",
   "log-ring-node", "log-ring-count", "log-ring-fetch",
   "log-ring-status", "log-ring-rows",
   "log-remote-current", "log-remote-node", "log-remote-ip",
   "log-remote-port", "log-remote-enable", "log-remote-disable",
   "traffic-node", "traffic-refresh", "traffic-status", "traffic-panel",
   "firewall-node", "firewall-status", "firewall-panel",
   "pf-node", "pf-status", "pf-panel",
   "qos-node", "qos-status", "qos-panel",
   "ovpn-server-node", "ovpn-server-status", "ovpn-server-panel",
   "ovpn-client-node", "ovpn-client-generate", "ovpn-client-status",
   "ovpn-client-config",
  ].map(id => [id, document.getElementById(id)])
);
const overview = document.querySelector(".overview");
const staleAfter = 90;
const privilegedAfter = 150;
const BANDS = ["2.4", "5", "6"];
const ROUTES = {
  "#overview": ["view-overview", "Overview", "Mesh health, backhaul and radios"],
  "#mesh/map": ["view-map", "Topology", "Live and recorded uplinks"],
  "#mesh/links": ["view-links", "Backhaul links", "Ethernet and Wi-Fi uplinks"],
  "#mesh/coverage": ["view-coverage", "Coverage", "Predicted Wi-Fi signal on your floor plans, and where to put nodes"],
  "#mesh/channels": ["view-channels", "Radios", "Channel plan, channel use and DFS state on every node"],
  "#mesh/survey": ["view-survey", "Site survey", "Observed neighbours and channel exposure"],
  "#devices/nodes": ["view-nodes", "Deco nodes", "Management reachability per node"],
  "#devices/clients": ["view-clients", "Clients", "Every associated client across the mesh"],
  "#devices/networks": ["view-networks", "Networks", "LAN, WAN, DNS and every SSID per node"],
  "#extras/firewall": ["view-extras-firewall", "Firewall", "Zone policies and rules on a node — the stock OpenWrt firewall engine"],
  "#extras/port-forward": ["view-extras-port-forward", "Port forwarding", "Expose an internal server on a node's WAN — stock firewall redirects"],
  "#extras/qos": ["view-extras-qos", "QoS", "Quality of service on a node — bandwidth, priorities and limits (read-only v1)"],
  "#devices/state": ["view-state", "Device state", "Firmware, system, backhaul and controls per node"],
  "#extras/wg-server": ["view-wg-server", "WireGuard Server", "Runtime VPN server on a Deco node — LAN-first, gone at reboot"],
  "#extras/openvpn-server": ["view-extras-openvpn-server", "OpenVPN Server", "Vendor OpenVPN server on a node — certificates, enable/disable, firewall rule"],
  "#extras/wg-client": ["view-wg-client", "WireGuard Client", "Client configs for connecting to a node's WireGuard server"],
  "#extras/openvpn-client": ["view-extras-openvpn-client", "OpenVPN Client", "Client config (.ovpn) for a node's OpenVPN server"],
  "#extras/dns": ["view-dns", "DNS Filter", "Ad-blocking resolver on this box — blocklists, encrypted upstream, redirect guide"],
  "#history/response": ["view-history", "Response time", "HTTP response and reachability over time"],
  "#history/outages": ["view-outages", "Events", "Observed outages, recoveries and polling gaps"],
  "#history/log": ["view-history-log", "Log", "Live syslog push from the nodes, the on-device ring, and the remote-syslog config"],
  "#history/traffic": ["view-history-traffic", "Traffic", "Per-client flow counters the nodes keep — monthly totals, daily bars and live entries"],
  "#maintenance": ["view-maintenance", "Maintenance", "Where the controls are and what to check first"],
};
let snapshot;
let pending = false;
let problem = "";
let renderedAt;
let surveyRenderedAt;
let previousAgeStale;
let previousBackhaulStale;
let live = true;
let maskClients = false;
try { maskClients = localStorage.getItem("deco-mask-clients") === "1"; } catch {}

function element(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text !== undefined) item.textContent = text;
  return item;
}

function statusText(node) {
  if (node.status) return `HTTP ${node.status}`;
  return {
    NoEchoReply: "No echo reply",
    ConnectionRefusedError: "Connection refused",
    FileNotFoundError: "Ping command unavailable",
    PingFailed: "Ping command failed",
    PingTimeout: "Ping timed out",
    TimeoutError: "HTTP response timed out",
    ValueError: "Invalid HTTP response",
  }[node.error] || (node.error ? "Probe failed" : "ICMP echo");
}

function label(name) {
  const roles = { main: "Main", guest: "Guest", iot: "IoT", lan: "LAN", wan: "WAN" };
  return roles[name] || String(name || "").replace(/[-_]+/g, " ").replace(/^./, first => first.toUpperCase());
}

function humanBytes(value) {
  if (!Number.isFinite(value)) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let amount = value;
  let index = 0;
  while (amount >= 1024 && index < units.length - 1) {
    amount /= 1024;
    index += 1;
  }
  return `${amount.toFixed(amount >= 10 || index === 0 ? 0 : 1)} ${units[index]}`;
}

function humanDuration(seconds) {
  if (!Number.isFinite(seconds)) return "—";
  seconds = Math.max(0, Math.floor(seconds));
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  if (days) return `${days}d ${hours}h`;
  if (hours) return `${hours}h ${minutes}m`;
  if (minutes) return `${minutes}m ${seconds % 60}s`;
  return `${seconds}s`;
}

function masked(value) {
  if (!maskClients || !value) return value || "—";
  const parts = value.split(":");
  if (parts.length === 6) return [parts[0], parts[1], "…", parts[4], parts[5]].join(":");
  const octets = value.split(".");
  if (octets.length === 4) return `${octets[0]}.${octets[1]}.….${octets[3]}`;
  return value;
}

function signalBars(rssi) {
  const level = rssi >= -50 ? 4 : rssi >= -60 ? 3 : rssi >= -70 ? 2 : 1;
  const wrap = element("span", "bars");
  for (let index = 0; index < 4; index += 1) {
    const bar = element("i");
    if (index < level) bar.className = "on";
    bar.style.height = `${4 + index * 3}px`;
    wrap.append(bar);
  }
  return wrap;
}

function bandChip(band) {
  const chip = element("span", "band", band ? `${band} GHz` : "—");
  if (band) chip.dataset.band = band;
  return chip;
}

function cell(tag, ...children) {
  const item = element(tag);
  item.append(...children.map(child => typeof child === "string" ? document.createTextNode(child) : child));
  return item;
}

function meterCell(percent, text, band) {
  const wrap = element("span", "meter-cell");
  const meter = element("span", "meter");
  const fill = element("span");
  fill.style.width = `${Number.isFinite(percent) ? Math.max(0, Math.min(100, percent)) : 0}%`;
  meter.append(fill);
  if (band) wrap.dataset.band = band;
  wrap.append(meter, element("span", "", text));
  return wrap;
}

function linkTraffic(link) {
  return (Number.isFinite(link?.rx_bps) ? link.rx_bps : 0) + (Number.isFinite(link?.tx_bps) ? link.tx_bps : 0);
}

/* ── sortable tables ───────────────────────────────────── */
// Click a column header to sort: numbers high↔low, text a↔z. The first
// click uses the direction that reads best (numbers descending, text
// ascending); clicking the same column again flips it. The 1 s render
// rebuilds every table, so the sort state lives in a Map keyed by a stable
// table key and wireSortable re-applies it after each rebuild.
const tableSorts = new Map();
const SORT_UNITS = { b: 1, kb: 1024, mb: 1024 ** 2, gb: 1024 ** 3, tb: 1024 ** 4 };
const SORT_TIME = { d: 86400, h: 3600, m: 60, s: 1 };

function cellSortKey(raw) {
  const text = String(raw ?? "").trim();
  if (!text || text === "—") return null;
  // IP addresses sort as text (lexicographic keeps 192.0.2.9 < .10 aside —
  // a leading-number parse would collapse the whole column to 192.168).
  if (/^\d{1,3}(?:\.\d{1,3}){3}(?!\d)/.test(text)) return { str: text };
  // Durations like "1d 16h", "3h 20m", "45s".
  if (/^(?:\d+\s*[dhms]\s*)+$/i.test(text)) {
    let seconds = 0;
    for (const match of text.matchAll(/(\d+)\s*([dhms])\b/gi)) {
      seconds += Number(match[1]) * SORT_TIME[match[2].toLowerCase()];
    }
    return { num: seconds };
  }
  const match = /^\s*[↑↓]?\s*(-?\d[\d,]*(?:\.\d+)?)\s*([A-Za-z%]*)/.exec(text);
  if (!match) return { str: text };
  const value = parseFloat(match[1].replace(/,/g, ""));
  const unit = match[2].toLowerCase();
  // Byte units carry their factor; everything else (Mbps, GHz, dBm, %, ms)
  // sorts by its leading number, which is consistent within a column.
  return { num: value * (SORT_UNITS[unit.slice(0, 2)] ?? 1) };
}

// A cell the sort column falls inside a colspan for belongs to no single
// column — treat it as missing (the fleet table's "no telemetry" note spans
// three columns; without this, sorting could read one column's text as
// another's).
function cellAt(row, col) {
  let index = 0;
  for (const td of row.cells) {
    const span = td.colSpan || 1;
    if (col < index + span) return span > 1 ? null : td;
    index += span;
  }
  return null;
}

function columnKind(table, col) {
  let num = 0;
  let str = 0;
  for (const row of table.querySelectorAll("tbody tr")) {
    const td = cellAt(row, col);
    const key = td ? cellSortKey(td.textContent) : null;
    if (!key) continue;
    if (key.num !== undefined) num += 1;
    else str += 1;
  }
  return num > str ? "num" : "str";
}

function applySort(table, col, dir) {
  const body = table.querySelector("tbody");
  if (!body) return;
  const kind = columnKind(table, col);
  const keyed = Array.from(body.rows).map(row => {
    const td = cellAt(row, col);
    return { row, key: td ? cellSortKey(td.textContent) : null };
  });
  // In a numeric column only numeric cells rank; everything else sorts last
  // in both directions. Array#sort is stable, so ties keep the render order.
  const ranked = item => {
    if (!item.key) return null;
    return kind === "num" && item.key.num === undefined ? null : item.key;
  };
  keyed.sort((a, b) => {
    const ka = ranked(a);
    const kb = ranked(b);
    if (ka && kb) {
      if (ka.num !== undefined && kb.num !== undefined) {
        return dir * (ka.num - kb.num);
      }
      return dir * String(ka.str ?? ka.num).localeCompare(String(kb.str ?? kb.num));
    }
    if (ka !== kb) return ka ? -1 : 1;
    return 0;
  });
  body.replaceChildren(...keyed.map(item => item.row));
  for (const th of table.querySelectorAll("thead th")) {
    if (Number(th.dataset.sortCol) === col) {
      th.setAttribute("aria-sort", dir === 1 ? "ascending" : "descending");
    } else {
      th.removeAttribute("aria-sort");
    }
  }
}

function wireSortable(table, key) {
  if (!table) return;
  table.dataset.sortKey = key;
  const headRow = table.querySelector("thead tr");
  if (!headRow) return;
  Array.from(headRow.children).forEach((th, index) => {
    th.dataset.sortCol = String(index);
    if (th.dataset.sortBound) return;
    th.dataset.sortBound = "1";
    th.tabIndex = 0;
    th.title = "Sort this column";
    const sortColumn = () => {
      const state = tableSorts.get(key);
      const kind = columnKind(table, index);
      const dir = state && state.col === index
        ? -state.dir
        : (kind === "num" ? -1 : 1);
      tableSorts.set(key, { col: index, dir });
      applySort(table, index, dir);
    };
    th.addEventListener("click", sortColumn);
    th.addEventListener("keydown", event => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        sortColumn();
      }
    });
  });
  const state = tableSorts.get(key);
  if (state) applySort(table, state.col, state.dir);
}

function chartFont(style, size = 12) {
  return `${size}px ${style.fontFamily || "system-ui"}`;
}

function timeLabel(timestamp) {
  return new Date(timestamp * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function fillNodePicker(picker, names, wanted) {
  if (!picker) return;
  if (!names.length) {
    picker.disabled = true;
    picker.replaceChildren();
    return;
  }
  picker.disabled = false;
  const previous = picker.value;
  picker.replaceChildren(...names.map(name => {
    const option = element("option", "", label(name));
    option.value = name;
    return option;
  }));
  picker.value = names.includes(wanted) ? wanted : names.includes(previous) ? previous : names[0];
}

function telemetryAge(privileged) {
  return Math.max(0, Math.floor(Date.now() / 1000 - privileged.collected_at));
}

function updateLiveBadge(privileged) {
  const badge = view["live-badge"];
  if (!badge) return;
  if (!privileged) {
    badge.hidden = true;
    return;
  }
  const age = telemetryAge(privileged);
  const stale = age > privilegedAfter;
  badge.hidden = false;
  badge.dataset.state = stale ? "warn" : "good";
  badge.textContent = `${stale ? "Stale" : "Live"} · ${age < 90 ? `${age} s` : `${Math.floor(age / 60)} min`}`;
}

/* ── nodes ─────────────────────────────────────────────── */
function nodeItem(node, stale) {
  const row = element("li", "node");
  const identity = element("div");
  identity.append(element("h3", "", label(node.name)), element("p", "address", node.address));
  const condition = element("div");
  const availability = element("p", "state", (stale ? "Last seen " : "") + (node.up ? "online" : "offline"));
  availability.dataset.state = stale ? "warn" : node.up ? "good" : "bad";
  condition.append(availability, element("p", "measure-label", statusText(node)));
  const delay = element("div");
  const ms = Number.isFinite(node.http_ms) ? `${node.http_ms.toFixed(1)} ms` : "—";
  delay.append(element("p", "measure", ms), element("p", "measure-label", "Time to HTTP headers"));
  const actions = element("div", "node-actions");
  const details = element("button", "link-button", "Details");
  details.type = "button";
  details.setAttribute("aria-label", `Open details for ${label(node.name)}`);
  details.addEventListener("click", () => openNodePanel(node.name));
  actions.append(details);
  const history = element("button", "link-button", "History");
  history.type = "button";
  history.setAttribute("aria-label", `History for ${label(node.name)}`);
  history.addEventListener("click", () => selectHistory(node.name));
  actions.append(history);
  if (node.check === "http" && /^(?:\d{1,3}\.){3}\d{1,3}$/.test(node.address)) {
    const link = element("a", "stock-link", "Open Deco ↗");
    link.href = `http://${node.address}/`;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.setAttribute("aria-label", `Open stock management for ${label(node.name)}`);
    actions.append(link);
  }
  row.append(identity, condition, delay, actions);
  return row;
}

function renderNodes(stale = previousAgeStale) {
  const nodes = snapshot?.nodes || [];
  const filter = view["node-filter"].value;
  const visible = filter === "all" ? nodes : nodes.filter(node => node.up === (filter === "up"));
  view["node-count"].textContent = filter === "all" ? `${nodes.length} nodes` : `${visible.length} of ${nodes.length}`;
  view["node-list"].replaceChildren(...visible.map(node => nodeItem(node, stale)));
  view["node-list"].hidden = !visible.length;
  view["status-message"].hidden = Boolean(visible.length);
  view["status-message"].textContent = nodes.length ? "No nodes match this filter." : "No nodes in this snapshot.";
}

function selectHistory() {
  location.hash = "#history/response";
}

/* ── overview ──────────────────────────────────────────── */
function uplinkFor(name) {
  const inventory = snapshot?.inventory || {};
  const recorded = Object.hasOwn(inventory, name) ? inventory[name] : {};
  const privileged = snapshot?.privileged;
  const live = privileged?.nodes?.[name];
  const backhaul = live?.error ? null : live?.backhaul;
  const links = Object.entries(backhaul?.links || {});
  if (links.length || backhaul?.parent) {
    const [band, link] = links.find(([band]) => band === backhaul.band)
      || links.sort((a, b) => (b[1].share_pct ?? 0) - (a[1].share_pct ?? 0))[0] || [];
    const stale = telemetryAge(privileged) > privilegedAfter;
    const recordedParent = !backhaul.parent && recorded.parent;
    return { parent: backhaul.parent || recordedParent, medium: "wifi", band, link,
      links: links.length ? links : null,
      source: recordedParent ? "Recorded parent" : stale ? "Last seen" : "Live" };
  }
  if (recorded.parent) {
    return { parent: recorded.parent, medium: recorded.medium, source: "Recorded" };
  }
  return { medium: recorded.parent === null ? "main" : null };
}

function uplinkMedium(uplink, band = uplink.band) {
  if (uplink.medium === "ethernet") return element("span", "band", "Ethernet");
  if (band) return bandChip(band);
  return element("span", "", { wifi: "Wi-Fi", main: "Main node" }[uplink.medium] || "Unknown");
}

function uplinkSummary(uplink) {
  const summary = element("span");
  if (uplink.parent) summary.append(`${label(uplink.parent)} · `);
  summary.append(uplinkMedium(uplink));
  if (uplink.source && uplink.source !== "Live") summary.append(` (${uplink.source.toLowerCase()})`);
  return summary;
}

function renderOverviewCards(nodes) {
  const grid = view["fleet-grid"];
  if (!grid) return;
  const stale = previousAgeStale;
  const table = element("table", "fleet-table");
  const head = element("thead");
  const headRow = element("tr");
  for (const title of ["Name", "IP address", "Uplink", "Channels", "Clients", "Uptime", "Response"]) {
    const th = element("th", "", title);
    th.scope = "col";
    headRow.append(th);
  }
  head.append(headRow);
  const body = element("tbody");
  for (const node of snapshot?.nodes || []) {
    const live = nodes[node.name];
    const row = element("tr");
    const button = element("button", "device-button");
    button.type = "button";
    const dot = element("span", "dot");
    dot.dataset.state = stale ? "warn" : node.up ? "good" : "bad";
    button.append(dot, element("span", "", label(node.name)));
    button.setAttribute("aria-label", `${label(node.name)}, ${node.up ? "online" : "offline"}. Open its panel`);
    button.addEventListener("click", event => { event.stopPropagation(); openNodePanel(node.name); });
    row.addEventListener("click", () => openNodePanel(node.name));
    row.append(cell("td", button));
    row.append(element("td", "", node.address || "—"));
    const uplink = uplinkFor(node.name);
    const uplinkCell = cell("td", uplinkSummary(uplink));
    if (uplink.link?.rate) uplinkCell.append(element("span", "cell-sub", uplink.link.rate));
    row.append(uplinkCell);
    if (live && !live.error) {
      const channels = element("span", "chan-set");
      for (const each of BANDS.filter(item => live.bands?.[item])) {
        const entry = live.bands[each];
        const chip = bandChip(each);
        chip.textContent = `${entry.channel ?? "—"}${entry.width ? `/${entry.width}` : ""}`;
        chip.title = `${each} GHz`;
        channels.append(chip);
      }
      row.append(cell("td", channels));
      row.append(element("td", "", String(live.clients?.length ?? 0)));
      row.append(element("td", "", humanDuration(live.uptime_s)));
    } else {
      const note = element("td", "muted", live?.error ? `Reading failed: ${live.error}` : "No device telemetry");
      note.colSpan = 3;
      row.append(note);
    }
    row.append(element("td", "", Number.isFinite(node.http_ms) ? `${node.http_ms.toFixed(1)} ms` : "—"));
    body.append(row);
  }
  table.append(head, body);
  wireSortable(table, "fleet");
  grid.replaceChildren(table);
}

function renderAirtime(nodes) {
  const container = view.airtime;
  if (!container) return;
  const names = Object.keys(nodes).filter(name => !nodes[name]?.error);
  if (!names.length) {
    container.replaceChildren(element("p", "value-line muted", "No radio telemetry is available."));
    return;
  }
  const head = element("div", "airtime-row head");
  head.append(element("span", "", "Device"), ...BANDS.map(band => bandChip(band)));
  const rows = names.map(name => {
    const row = element("div", "airtime-row");
    row.append(element("span", "airtime-name", label(name)));
    for (const band of BANDS) {
      const entry = nodes[name].bands?.[band];
      const util = Number.isFinite(entry?.util_pct) ? entry.util_pct : null;
      const meter = meterCell(util, entry
        ? `${util ?? "—"}% · ch ${entry.channel ?? "—"}` : "Off", band);
      meter.setAttribute("aria-label", `${label(name)} ${band} GHz channel use ${util ?? "unknown"} percent`);
      row.append(meter);
    }
    return row;
  });
  container.replaceChildren(head, ...rows);
}

/* ── topology diagram (SVG) ────────────────────────────── */
const SVG_NS = "http://www.w3.org/2000/svg";

function svg(tag, attributes = {}, text) {
  const item = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attributes)) item.setAttribute(key, value);
  if (text !== undefined) item.textContent = text;
  return item;
}

function renderMeshDiagrams() {
  for (const container of document.querySelectorAll("[data-diagram]")) {
    if (container.offsetParent === null) continue;
    drawMeshDiagram(container);
  }
}

function drawMeshDiagram(container) {
  const nodes = snapshot?.nodes || [];
  const live = snapshot?.privileged?.nodes || {};
  const names = new Set(nodes.map(node => node.name));
  if (!nodes.length) {
    container.replaceChildren(element("p", "value-line muted", "No nodes in this snapshot."));
    return;
  }
  const children = new Map();
  const uplinks = new Map(nodes.map(node => [node.name, uplinkFor(node.name)]));
  for (const node of nodes) {
    const parent = uplinks.get(node.name).parent;
    const key = parent && names.has(parent) && parent !== node.name ? parent : null;
    if (!children.has(key)) children.set(key, []);
    children.get(key).push(node);
  }
  const vertical = container.clientWidth < 620;
  const boxW = vertical ? 150 : 188;
  const boxH = 58;
  const along = vertical ? 150 : 368;
  const across = vertical ? 168 : 86;
  const placed = new Map();
  let leaf = 0;
  let depthMax = 0;
  const seen = new Set();
  const place = (node, depth) => {
    seen.add(node.name);
    depthMax = Math.max(depthMax, depth);
    const kids = (children.get(node.name) || []).filter(kid => !seen.has(kid.name));
    let slot;
    if (kids.length) {
      const slots = kids.map(kid => place(kid, depth + 1));
      slot = (slots[0] + slots[slots.length - 1]) / 2;
    } else {
      slot = leaf;
      leaf += 1;
    }
    placed.set(node.name, { node, depth, slot });
    return slot;
  };
  for (const root of children.get(null) || []) place(root, 0);
  for (const node of nodes) if (!seen.has(node.name)) place(node, 0);
  const pad = 8;
  const width = vertical ? pad * 2 + (leaf - 1) * across + boxW : pad * 2 + depthMax * along + boxW;
  const height = vertical ? pad * 2 + depthMax * along + boxH : pad * 2 + (leaf - 1) * across + boxH;
  const at = ({ depth, slot }) => vertical
    ? { x: pad + slot * across, y: pad + depth * along }
    : { x: pad + depth * along, y: pad + slot * across };
  const root = svg("svg", { viewBox: `0 0 ${width} ${height}`, role: "img",
    "aria-label": `Mesh topology with ${nodes.length} nodes` });
  root.style.maxWidth = `${Math.round(width * 1.15)}px`;
  const style = getComputedStyle(container);
  const linkLayer = svg("g");
  const nodeLayer = svg("g");
  const stale = previousAgeStale;
  for (const { node, depth, slot } of placed.values()) {
    const box = at({ depth, slot });
    const uplink = uplinks.get(node.name);
    const { band, link } = uplink;
    const parent = placed.get(uplink.parent);
    if (parent && parent.depth < depth) {
      const from = at(parent);
      const x1 = vertical ? from.x + boxW / 2 : from.x + boxW;
      const y1 = vertical ? from.y + boxH : from.y + boxH / 2;
      const x2 = vertical ? box.x + boxW / 2 : box.x;
      const y2 = vertical ? box.y : box.y + boxH / 2;
      const path = vertical
        ? `M${x1},${y1} C${x1},${(y1 + y2) / 2} ${x2},${(y1 + y2) / 2} ${x2},${y2}`
        : `M${x1},${y1} C${(x1 + x2) / 2},${y1} ${(x1 + x2) / 2},${y2} ${x2},${y2}`;
      const mbps = parseFloat(link?.rate);
      const weight = Number.isFinite(mbps) ? Math.max(1.5, Math.min(5, 1 + Math.log10(Math.max(mbps, 10)) * 1.2)) : 1.5;
      const color = !node.up ? style.getPropertyValue("--bad")
        : band ? style.getPropertyValue(`--b${band === "2.4" ? "24" : band}`) : style.getPropertyValue("--text-3");
      const line = svg("path", { d: path, class: "link", stroke: color.trim(), "stroke-width": weight.toFixed(1) });
      if (uplink.source !== "Live" || !node.up) line.setAttribute("stroke-dasharray", "5 5");
      linkLayer.append(line);
      const mx = (x1 + x2) / 2;
      const my = (y1 + y2) / 2;
      const first = link ? `${band} GHz${link.rate ? ` · ${link.rate}` : ""}`
        : uplink.medium === "ethernet" ? "Ethernet" : uplink.medium === "wifi" ? "Wi-Fi" : "Uplink";
      const second = uplink.source === "Recorded parent" ? uplink.source : link && Number.isFinite(link.rssi)
        ? `${link.rssi} dBm${Number.isFinite(link.share_pct) ? ` · ${link.share_pct}% of bytes` : ""}` : uplink.source;
      const textX = vertical ? mx + 8 : mx;
      const anchor = vertical ? "start" : "middle";
      const labelY = vertical ? my - 4 : Math.min(y1, y2) + Math.abs(y2 - y1) / 2 - 8;
      const rate = svg("text", { x: textX, y: labelY, "text-anchor": anchor, class: "link-label link-rate", fill: color.trim() }, first);
      linkLayer.append(rate);
      if (second && second !== "Live") linkLayer.append(svg("text", { x: textX, y: labelY + 15, "text-anchor": anchor, class: "link-label" }, second));
    }
    const info = live[node.name];
    const anchor = svg("a", { href: "#devices/state", "aria-label": `${label(node.name)}: ${node.up ? "online" : "offline"}` });
    anchor.addEventListener("click", event => { event.preventDefault(); openNodePanel(node.name); });
    anchor.append(svg("rect", { x: box.x, y: box.y, width: boxW, height: boxH, rx: 8, class: "node-card" }));
    // A Deco puck: a rounded cylinder seen from the front.
    anchor.append(svg("rect", { x: box.x + 12, y: box.y + 13, width: 22, height: 32, rx: 7, class: "node-icon" }));
    const dotColor = stale ? "--warn" : node.up ? "--good" : "--bad";
    anchor.append(svg("circle", { cx: box.x + 23, cy: box.y + 19.5, r: 2.6, fill: style.getPropertyValue(dotColor).trim() }));
    anchor.append(svg("text", { x: box.x + 44, y: box.y + 25, class: "node-name" }, label(node.name)));
    const sub = info && !info.error
      ? `${info.clients?.length ?? 0} clients${uplink.medium === "main" ? " · main" : ""}`
      : node.up ? node.address : "Offline";
    anchor.append(svg("text", { x: box.x + 44, y: box.y + 42, class: "node-sub" }, sub));
    nodeLayer.append(anchor);
  }
  root.append(linkLayer, nodeLayer);
  container.replaceChildren(root);
}

/* ── mesh map and links ────────────────────────────────── */
function renderTopology(nodes, stale) {
  const inventory = snapshot.inventory || {};
  const privileged = snapshot.privileged?.nodes || {};
  const byName = new Map(nodes.map(node => [node.name, node]));
  const known = nodes.filter(node => Object.hasOwn(inventory, node.name) || privileged[node.name]);
  const uplinks = new Map(known.map(node => [node.name, uplinkFor(node.name)]));
  const children = new Map();
  for (const node of known) {
    const parent = uplinks.get(node.name).parent;
    const key = parent && byName.has(parent)
      && (Object.hasOwn(inventory, parent) || privileged[parent]) ? parent : null;
    if (!children.has(key)) children.set(key, []);
    children.get(key).push(node);
  }
  const seen = new Set();
  function branch(node) {
    seen.add(node.name);
    const item = element("li", "mesh-node");
    const button = element("button", "mesh-card");
    button.type = "button";
    const status = element("span", "state", (stale ? "Last seen " : "") + (node.up ? "online" : "offline"));
    status.dataset.state = stale ? "warn" : node.up ? "good" : "bad";
    button.append(element("span", "", label(node.name)), status);
    const uplink = uplinks.get(node.name);
    button.append(uplinkMedium(uplink));
    if (uplink.link?.rate) button.append(element("span", "mesh-link", uplink.link.rate));
    if (uplink.source && uplink.source !== "Live") button.append(element("span", "mesh-link", uplink.source));
    button.addEventListener("click", () => openNodePanel(node.name));
    item.append(button);
    const sub = (children.get(node.name) || []).filter(child => !seen.has(child.name));
    if (sub.length) {
      const list = element("ul", "mesh-tree");
      list.append(...sub.map(branch));
      item.append(list);
    }
    return item;
  }
  const roots = (children.get(null) || []).map(branch);
  for (const node of known) if (!seen.has(node.name)) roots.push(branch(node));
  view["topology-tree"].replaceChildren(...roots);
  view["topology-tree"].hidden = !roots.length;
  view["topology-empty"].hidden = Boolean(roots.length);
  view["topology-empty"].textContent = snapshot.inventory_error || "No mesh inventory is configured.";
}

function renderMeshLinks() {
  const body = view["mesh-links-body"];
  if (!body) return;
  const rows = [];
  for (const { name } of snapshot?.nodes || []) {
    const uplink = uplinkFor(name);
    const links = uplink.links || (uplink.parent ? [[null, null]] : []);
    for (const [band, link] of links) {
      const traffic = linkTraffic(link);
      const row = element("tr");
      row.append(element("td", "", label(name)));
      row.append(element("td", "", uplink.parent ? label(uplink.parent) : "Unknown"));
      row.append(cell("td", uplinkMedium(uplink, band)));
      row.append(element("td", "", link?.rate || "—"));
      const signal = element("td");
      if (Number.isFinite(link?.rssi)) {
        const wrap = element("span", "signal");
        wrap.append(signalBars(link.rssi), `${link.rssi} dBm · SNR ${link.snr ?? "—"} dB`);
        signal.append(wrap);
      } else signal.textContent = "—";
      row.append(signal);
      const flow = element("td");
      if (traffic) {
        flow.append(element("span", "rate-down", `↓${((link.rx_bps || 0) / 1e6).toFixed(2)}`), " ",
          element("span", "rate-up", `↑${((link.tx_bps || 0) / 1e6).toFixed(2)}`), " Mbps");
      } else flow.textContent = "—";
      row.append(flow);
      const share = element("td");
      if (Number.isFinite(link?.share_pct)) {
        const wrap = element("span", "share");
        const bar = element("span", "share-bar");
        bar.dataset.band = band;
        const fill = element("span");
        fill.style.width = `${Math.max(0, Math.min(100, link.share_pct))}%`;
        bar.append(fill);
        wrap.append(bar, `${link.share_pct}%`);
        share.append(wrap);
      } else share.textContent = "—";
      row.append(share, element("td", "muted", uplink.source));
      rows.push(row);
    }
  }
  body.replaceChildren(...rows);
  wireSortable(view["mesh-links-table"], "links");
  if (view["mesh-links-table"]) view["mesh-links-table"].hidden = !rows.length;
  if (view["mesh-links-empty"]) {
    view["mesh-links-empty"].hidden = Boolean(rows.length);
    view["mesh-links-empty"].textContent = snapshot?.privileged_error
      ? `Privileged snapshot rejected: ${snapshot.privileged_error}`
      : "No backhaul links are available.";
  }
}

/* ── radios, all nodes at once ─────────────────────────── */
function radioTable(node) {
  const table = element("table", "radio-table");
  const head = element("thead");
  const headRow = element("tr");
  for (const title of ["Band", "Channel", "Channel use", "Noise", "Clients", "SSID", "Security", "TX power"]) {
    const th = element("th", "", title);
    th.scope = "col";
    headRow.append(th);
  }
  head.append(headRow);
  const body = element("tbody");
  for (const band of BANDS.filter(item => node.bands?.[item])) {
    const entry = node.bands[band];
    const row = element("tr");
    row.append(cell("td", bandChip(band)));
    const channel = element("td", "", entry.channel !== null && entry.channel !== undefined
      ? `${entry.channel}${entry.width ? ` / ${entry.width} MHz` : ""}` : "—");
    if (entry.dfs && band === "5") channel.append(element("span", "cell-sub", `DFS ${entry.dfs}`));
    row.append(channel);
    const util = Number.isFinite(entry.util_pct) ? entry.util_pct : null;
    const use = element("td", "util");
    use.append(meterCell(util, `${util ?? "—"}%`, band));
    row.append(use);
    row.append(element("td", "", Number.isFinite(entry.noise_dbm) ? `${entry.noise_dbm} dBm` : "—"));
    row.append(element("td", "", String(entry.clients ?? "—")));
    const ssid = element("td", "", entry.ssid || "—");
    if (entry.ssid && entry.ssid_enabled === false) ssid.append(element("span", "cell-sub", "Off"));
    row.append(ssid);
    row.append(element("td", "", securityLabel(entry)));
    row.append(element("td", "", Number.isFinite(entry.txpwr_dbm)
      ? `${entry.txpwr_dbm.toFixed(1)} dBm` : entry.power || "—"));
    body.append(row);
  }
  table.append(head, body);
  return table;
}

function spectrumDetails(node) {
  const details = element("details", "more");
  details.append(element("summary", "", "Spectrum details"));
  const grid = element("div", "spec-grid");
  for (const band of BANDS.filter(item => node.bands?.[item])) {
    const entry = node.bands[band];
    const column = element("div");
    column.append(cell("h4", bandChip(band)));
    const facts = element("dl", "device-detail");
    facts.style.gridTemplateColumns = "1fr 1fr";
    for (const [key, value] of [
      ["Chanspec", entry.chanspec || "—"], ["Mode", entry.htmode || "—"],
      ["Widths", entry.widths?.length ? entry.widths.join(" / ") : "—"],
      ["160 MHz blocks", entry.blocks160?.length ? entry.blocks160.join(", ") : "—"],
      ["Power level", entry.power || "—"], ["Country", entry.country || "—"],
    ]) {
      const group = element("div");
      group.append(element("dt", "", key), element("dd", "", String(value)));
      facts.append(group);
    }
    column.append(facts);
    const counters = Object.entries(entry.counters || {});
    if (counters.length) {
      const chips = element("div", "counters");
      for (const [name, value] of counters) chips.append(element("span", "counter", `${name} ${value}`));
      column.append(chips);
    }
    grid.append(column);
  }
  details.append(grid);
  return details;
}

const radioSections = new Map();

function renderAllRadios(nodes) {
  const container = view["radio-nodes"];
  if (!container) return;
  const sections = Object.entries(nodes).map(([name, node]) => {
    // Keep each section (and its open "Spectrum details") across polls.
    let section = radioSections.get(name);
    const wasOpen = section?.querySelector("details.more")?.open;
    section = element("section", "node-section");
    radioSections.set(name, section);
    const header = element("header");
    header.append(element("h3", "", label(name)),
      element("span", "node-meta", `${node.clients?.length ?? 0} clients · firmware ${node.firmware || "unknown"}`));
    section.append(header);
    if (node.error) {
      section.append(element("p", "value-line muted", `Reading failed: ${node.error}`));
      return section;
    }
    const radio = radioTable(node);
    wireSortable(radio, "radio:" + name);
    section.append(cell("div", radio));
    section.firstChild.nextSibling.className = "table-wrap";
    const canvas = element("canvas", "node-radio-chart");
    canvas.dataset.node = name;
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", `Channel use history for ${label(name)}`);
    section.append(canvas);
    const legend = element("div", "history-legend");
    for (const band of BANDS.filter(item => node.bands?.[item])) {
      const item = element("span", "", `${band} GHz channel use`);
      item.dataset.band = band;
      legend.append(item);
    }
    section.append(legend);
    const details = spectrumDetails(node);
    if (wasOpen) details.open = true;
    section.append(details);
    return section;
  });
  container.replaceChildren(...sections);
  if (!sections.length) {
    container.append(element("p", "value-line muted", snapshot?.privileged_error
      ? `Privileged snapshot rejected: ${snapshot.privileged_error}`
      : "No privileged telemetry is available."));
  }
}

/* ── controls ──────────────────────────────────────────── */
const ACTION_WORDS = {
  node_reboot: "Reboot",
  client_block: "Block client",
  client_unblock: "Clear client blocks",
  radio_trial: "Radio trial",
  radio_apply: "Radio apply",
  radio_country: "Country code",
  radio_knobs: "Radio knobs",
  ssid_toggle: "Wi-Fi toggle",
  led_set: "LED",
  wg_server: "WireGuard",
  dns_status: "DNS status",
  dns_add_domain: "DNS block",
  dns_remove_domain: "DNS unblock",
  dns_restart: "DNS restart",
  dns_add_list: "DNS list",
  dns_update_list: "DNS list update",
  dns_remove_list: "DNS list remove",
  dns_set_list_enabled: "DNS list toggle",
  dns_set_upstream: "DNS upstream",
  log_status: "Log status",
  log_ring: "Log ring pull",
  log_set_remote: "Remote syslog",
  log_feed: "Log feed",
  reboot_schedule: "Reboot schedule",
  wifi_schedule: "Wi-Fi schedule",
  traffic_stats: "Traffic read",
  upnp: "UPnP",
  ddns: "DDNS",
  port_forward: "Port forward",
  firewall: "Firewall",
  qos_status: "QoS read",
  qos_set: "QoS write",
  dhcp_reservations: "DHCP reservation",
  openvpn: "OpenVPN",
};
const nodeSections = new Map();

function experimentalBadge() {
  return element("span", "pill experimental", "Experimental");
}

function describeAction(entry) {
  if (!entry.ok) {
    return `${ACTION_WORDS[entry.action] || entry.action} failed: ${entry.detail || "unknown error"}`;
  }
  const detail = entry.detail || {};
  const node = label(entry.node);
  if (!entry.detail && (entry.action === "wg_server" || entry.action === "openvpn")) {
    return `${node}: ${ACTION_WORDS[entry.action]} action finished.`;
  }
  switch (entry.action) {
    case "node_reboot":
      return `${node}: reboot requested. It drops off for a few minutes.`;
    case "client_block":
      return `${node}: ${masked(detail.mac)} blocked on ${detail.band} GHz until the radio reloads or the node reboots.`;
    case "client_unblock":
      return `${node}: every MAC denial cleared.`;
    case "radio_trial":
      return `${node}: ${detail.band} GHz channel ${detail.channel}/${detail.width}, ${detail.hold_seconds} s hold; ` +
        (detail.restored ? "restored to the previous UCI values." : "RESTORE UNVERIFIED — check the node.");
    case "radio_apply":
      return `${node}: ${detail.band} GHz channel ${detail.channel}/${detail.width}, power ${detail.power}` +
        (detail.country ? `, country ${detail.country} (live readback: ${detail.country_live ?? "—"})` : "") +
        ` — applied and verified (${detail.applied_chanspec ?? "chanspec —"}); previous values reported for rollback.`;
    case "radio_country":
      return `${node}: ${detail.band} GHz country ${detail.country} (readback ${detail.live ?? "—"}); radios reloaded.`;
    case "ssid_toggle":
      return `${node}: ${label(detail.role)} ${detail.band} GHz now ${detail.enabled ? "on" : "off"} ` +
        `(readback ${detail.readback ?? "—"}, reload ${detail.reload ?? "—"}).`;
    case "radio_knobs": {
      const knobs = Object.entries(detail.knobs || {})
        .map(([key, value]) => `${key.replace(/_/g, " ")} ${value}`).join(", ");
      return `${node}: ${detail.band} GHz knobs applied (${knobs || "—"}), reload ${detail.reload ?? "—"} — kept until the vendor resyncs or reboots.`;
    }
    case "led_set":
      return `${node}: ${detail.led} LED ${Number(detail.brightness) > 0 ? "on" : "off"} (readback ${detail.readback ?? "—"}).`;
    case "wg_server": {
      if (detail.config) {
        return `${node}: WireGuard client config generated — copy it now; the private key is shown once and not stored.`;
      }
      if (detail.started) {
        return `${node}: WireGuard server started on port ${detail.port} (tunnel ${detail.tunnel_net}, LAN via ${detail.lan_if ?? "—"}) — runtime-only, gone at reboot.`;
      }
      if (detail.stopped) {
        return `${node}: WireGuard server stopped — interface, keys, peers and rules removed.`;
      }
      if (detail.peer_added) {
        return `${node}: WireGuard peer ${detail.peer_added}… added (${detail.allowed_ips ?? "—"}).`;
      }
      if (detail.peer_removed) {
        return `${node}: WireGuard peer ${detail.peer_removed}… removed.`;
      }
      if (Array.isArray(detail.peers)) {
        return detail.interface === "up"
          ? `${node}: WireGuard up on port ${detail.running_port ?? "—"}, ${detail.peers.length} peer(s).`
          : `${node}: WireGuard server not running${detail.ready ? "" : " (wireguard not ready on this node)"}.`;
      }
      return `${node}: WireGuard action finished.`;
    }
    case "dns_status":
      return detail.installed === false
        ? "DNS suite not installed on this box — run install.sh (see the README)."
        : `DNS suite: dnsmasq ${detail.dnsmasq?.active ?? "?"}, stubby ${detail.stubby?.active ?? "?"}, ${detail.blocklist_count ?? 0} domains on the blocklist.`;
    case "dns_add_domain":
      return `Box: ${detail.added} blocked — ${detail.count ?? "?"} domains on the list.`;
    case "dns_remove_domain":
      return `Box: ${detail.removed} unblocked — ${detail.count ?? "?"} domains on the list.`;
    case "dns_restart":
      return `Box: restarted ${(detail.restarted || []).join(" + ")}.`;
    case "dns_add_list":
      return `Box: list ${detail.added} activated — ${detail.entries ?? "?"} entries.`;
    case "dns_update_list":
      return `Box: list ${detail.updated} refetched — ${detail.entries ?? "?"} entries.`;
    case "dns_remove_list":
      return `Box: list ${detail.removed} removed.`;
    case "dns_set_list_enabled":
      return `Box: list ${detail.name} ${detail.enabled ? "enabled" : "disabled"}.`;
    case "dns_set_upstream": {
      const up = detail.upstream || {};
      const names = (up.servers || []).map(s => s.address).join(" + ");
      return `Box: upstream set to ${names}` +
        (up.mode === "dot" ? " (DoT via stubby)" : " (plain)") +
        " — resolver stack restarted.";
    }
    case "log_set_remote":
      return detail.enable
        ? `${node}: remote syslog enabled — streaming to ${detail.readback ?? "?"} over UDP; the node's RAM ring was cleared by the restart.`
        : `${node}: remote syslog removed — logging to the RAM ring only.`;
    case "log_ring":
      return `${node}: pulled ${detail.count ?? 0} ring lines.`;
    case "reboot_schedule":
      return `${node}: reboot schedule ${detail.enable ? "enabled" : "disabled"} (${(detail.timepoints || []).join(", ") || "—"}), reloaded — ${detail.enable ? "the node reboots at those times." : "no reboots will fire."}`;
    case "wifi_schedule": {
      const hm = (m) => String(Math.floor((m ?? 0) / 60) % 24).padStart(2, "0") + ":" + String((m ?? 0) % 60).padStart(2, "0");
      const bandsOn = Object.entries(detail.bands || {})
        .filter(([, v]) => v).map(([k]) => k).join("/");
      return `${node}: Wi-Fi schedule ${detail.enable ? "enabled" : "disabled"} — off window ${hm(detail.begin_time)}–${hm(detail.end_time)}${detail.enable && bandsOn ? `, bands ${bandsOn}` : ""}.`;
    }
    case "traffic_stats":
      return `${node}: traffic read — ${(detail.month?.clients || []).length} tracked clients, ${(detail.live || []).length} live entries.`;
    case "upnp": {
      const state = detail.enable !== undefined
        ? `${detail.enable ? "enabled" : "disabled"} (rc ${detail.rc ?? "—"})`
        : `${detail.enabled ? "enabled" : "disabled"}`;
      return `${node}: UPnP ${state} — daemon ${detail.running ? "running" : "off"}, node in ${detail.sysmode || "?"} mode.`;
    }
    case "ddns":
      return detail.services
        ? `${node}: DDNS read — provider ${detail.provider}, updater ${detail.running ? "running" : "idle"}.`
        : `${node}: DDNS set — provider ${detail.provider}, domain ${detail.domain}, updater restarted (rc ${detail.rc ?? "—"}).`;
    case "qos_status":
      return `${node}: QoS read — ${detail.sysmode || "?"} mode, ${detail.bandwidth?.up_kbps ?? "?"} kbps up, per-client ${detail.csl?.enable ?? "?"}, auto-control ${detail.bandwidth_control?.running ? "running" : "idle"}.`;
    case "qos_set":
      return `${node}: QoS bandwidth written — ${detail.bandwidth?.after?.up_kbps ?? "?"} kbps up, ${detail.bandwidth?.after?.down_kbps ?? "?"} kbps down (node ${detail.sysmode || "?"}/${detail.role || "?"}, reload rc ${detail.reload_rc ?? "—"}).`;
    case "dhcp_reservations":
      if (detail.reservations) {
        return `${node}: ${detail.reservations.length} DHCP reservation(s) listed.`;
      }
      if (detail.added) {
        return `${node}: reservation ${detail.mac} → ${detail.ip} added, DHCP conf updated.`;
      }
      return `${node}: reservation ${detail.removed} removed, DHCP conf updated.`;
    case "openvpn":
      if (detail.config !== undefined) {
        return `${node}: OpenVPN client config generated (${detail.size ?? "?"} bytes).`;
      }
      if (detail.regenerated) {
        return `${node}: OpenVPN certificates regenerated (client.conf ${detail.conf_size ?? "?"} bytes).`;
      }
      if (detail.rc !== undefined) {
        return `${node}: OpenVPN server ${detail.enabled ? "enabled" : "disabled"} — service ${detail.running ? "running" : "not running"} (node ${detail.sysmode || "?"}/${detail.role || "?"}).`;
      }
      return `${node}: OpenVPN status — certs ${detail.cert_ready ? "ready" : "missing"}, server ${detail.enabled ? "enabled" : "disabled"}.`;
    case "port_forward":
      if (detail.rules) {
        return `${node}: ${detail.rules.length} port forward(s) listed.`;
      }
      if (detail.added) {
        return `${node}: port forward ${detail.added} added (${detail.proto?.toUpperCase()} ${detail.src_port} → ${detail.target_ip}:${detail.target_port ?? detail.src_port}), rules reloaded.`;
      }
      return `${node}: port forward ${detail.removed} removed, rules reloaded.`;
    case "firewall":
      if (detail.zones) {
        return `${node}: firewall read — ${detail.zones.length} zone(s), ${(detail.rules || []).length} rule(s).`;
      }
      if (detail.added) {
        return `${node}: firewall rule ${detail.added} added (${detail.src} · ${detail.proto} · ${detail.target}), rules reloaded.`;
      }
      return `${node}: firewall rule ${detail.removed} removed, rules reloaded.`;
    default:
      return `${node}: ${entry.action} finished.`;
  }
}

async function sendAction(request, status) {
  status.dataset.state = "pending";
  status.textContent = request.action === "radio_trial"
    ? "Running the trial: applying, verifying, holding, then restoring."
    : request.action === "radio_apply" || request.action === "radio_country"
      || request.action === "radio_knobs"
      ? "Applying and verifying — every radio on the node reloads (~20 s outage)."
      : "Applying…";
  let reply = {};
  try {
    const response = await fetch("/api/action", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...request, confirm: true }),
    });
    reply = await response.json().catch(() => ({}));
    if (!reply.ok && !reply.error) reply.error = `HTTP ${response.status}`;
  } catch (error) {
    reply = { ok: false, error: `Request failed: ${error.message}` };
  }
  status.dataset.state = reply.ok ? "ok" : "error";
  status.textContent = describeAction({
    action: request.action, node: request.node, ok: Boolean(reply.ok),
    detail: reply.result || reply.error,
  });
  try {
    status.scrollIntoView({ block: "nearest", behavior:
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  } catch {}
  refreshActions();
  refresh();
  return Boolean(reply.ok);
}

function actionButton(text, request, status, options = {}) {
  const button = element("button", `control${options.kind ? ` ${options.kind}` : ""}`, text);
  button.type = "button";
  button.addEventListener("click", async () => {
    if (button.disabled) return;
    if (options.confirm && !window.confirm(options.confirm)) return;
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    await sendAction(request, status);
    button.disabled = false;
    button.removeAttribute("aria-busy");
  });
  return button;
}

async function refreshActions() {
  try {
    const response = await fetch("/api/actions", { cache: "no-store", signal: AbortSignal.timeout(4000) });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    renderActionLog((await response.json()).actions || []);
  } catch {
    const list = view["action-log"];
    if (list?.hidden && view["action-log-empty"]) {
      view["action-log-empty"].hidden = false;
      view["action-log-empty"].textContent = "Action history is unavailable.";
    }
  }
}

function renderActionLog(entries) {
  const list = view["action-log"];
  if (!list) return;
  const items = entries.map(entry => {
    const item = element("li");
    const left = element("div");
    const title = element("p", "state", describeAction(entry));
    title.dataset.state = entry.ok ? "good" : "bad";
    left.append(title, element("p", "measure-label",
      `${ACTION_WORDS[entry.action] || entry.action} · ${label(entry.node)}`));
    const at = Date.parse(entry.at) / 1000;
    const time = element("time", "", Number.isFinite(at) ? timeLabel(at) : "—");
    if (entry.at) time.dateTime = entry.at;
    item.append(left, time);
    return item;
  });
  list.replaceChildren(...items);
  list.hidden = !items.length;
  view["action-log-empty"].hidden = Boolean(items.length);
}

/* ── radio controls: one form for apply, trial and the knobs ── */
const KNOB_DEFS = [
  { key: "isolate", label: "Client isolation", kind: "bool", words: true,
    hint: "clients on this band cannot reach each other" },
  { key: "ofdma_on", label: "OFDMA", kind: "bool", hint: "Wi-Fi 6 OFDMA" },
  { key: "txbf_on", label: "TxBF", kind: "bool", hint: "transmit beamforming" },
  { key: "dbdc_enable", label: "DBDC", kind: "bool",
    hint: "dual-band concurrent mode — changes how the radio splits bands" },
  { key: "beacon_int", label: "Beacon interval", kind: "int", min: 20, max: 1000,
    hint: "beacons every N time units (100 typical)" },
  { key: "blockdfslist", label: "Blocked DFS flag", kind: "flag",
    bands: ["5"], hint: "device stores 0/1 — semantics unverified; read-only until proven" },
];

function liveKnobs(name, band) {
  return snapshot?.privileged?.nodes?.[name]?.bands?.[band]?.knobs || {};
}

// The knob rows share the form's band selector: one band context for
// everything. Rebuilt only when the band or the live values change, so
// unsaved edits survive the polls.
function rebuildKnobRows(wrap, name, band) {
  const knobs = liveKnobs(name, band);
  const signature = `${band}|${JSON.stringify(knobs)}`;
  if (wrap.dataset.signature === signature && wrap.childElementCount) return;
  wrap.dataset.signature = signature;
  const rows = [];
  for (const def of KNOB_DEFS) {
    if (def.bands && !def.bands.includes(band)) continue;
    const current = knobs[def.key];
    const opts = def.kind === "bool"
      ? (def.words ? [["on", "on"], ["off", "off"]]
         : [["1", "on"], ["0", "off"]])
      : null;
    const known = def.kind === "bool" ? opts.some(([value]) => value === current)
      : current !== undefined && current !== null && String(current) !== "";
    const row = element("div", "ssid-row");
    row.append(element("span", "ssid-name", def.label));
    if (def.kind === "flag") {
      // Read-only until the device semantics are proven: show the stored
      // value, never send one.
      const shown = current === undefined || current === null || String(current) === ""
        ? "unknown" : String(current);
      row.append(element("span", "counter", shown),
        element("span", "measure-label", def.hint));
      rows.push(row);
      continue;
    }
    let control;
    if (def.kind === "bool") {
      control = element("select");
      if (!known) {
        const keep = element("option", "", "keep");
        keep.value = "";
        control.append(keep);
      }
      for (const [value, text] of opts) {
        const option = element("option", "", text);
        option.value = value;
        control.append(option);
      }
      control.value = known ? current : "";
    } else {
      control = element("input");
      control.type = def.kind === "int" ? "number" : "text";
      if (def.kind === "int") {
        control.min = String(def.min);
        control.max = String(def.max);
      } else {
        control.maxLength = 64;
      }
      control.placeholder = known ? String(current) : "current unknown";
      control.value = known ? String(current) : "";
    }
    control.dataset.knob = def.key;
    row.append(control, element("span", "measure-label", def.hint));
    rows.push(row);
  }
  wrap.replaceChildren(...rows);
}

function radioForm(name, node, status) {
  const bands = ["2.4", "5", "6"].filter(band => node.bands?.[band]);
  if (!bands.length) return null;
  const form = element("form", "trial-form");
  form.addEventListener("submit", event => event.preventDefault());
  const field = (text, control, className) => {
    const wrapper = element("label", className || "");
    wrapper.append(element("span", "", text), control);
    return wrapper;
  };
  const bandSelect = element("select", "radio-band");
  for (const band of bands) {
    const option = element("option", "", `${band} GHz`);
    option.value = band;
    bandSelect.append(option);
  }
  bandSelect.value = bands.includes("5") ? "5" : bands[0];
  const width = element("select");
  const channelField = element("label");
  channelField.append(element("span", "", "Channel"));
  let channel = null;
  const entryFor = band => node.bands?.[band] || {};
  const supportFor = band => entryFor(band).supported || [];

  const setChannel = control => {
    if (channel) channel.replaceWith(control);
    else channelField.append(control);
    channel = control;
  };

  const numberInput = () => {
    const input = element("input");
    input.type = "number";
    input.min = "1";
    input.max = "233";
    input.required = true;
    input.placeholder = "e.g. 100";
    return input;
  };

  const populateChannels = () => {
    const entry = entryFor(bandSelect.value);
    const support = supportFor(bandSelect.value);
    if (!support.length) {
      if (!channel || channel.tagName !== "INPUT") setChannel(numberInput());
      return;
    }
    const widthValue = Number(width.value);
    const channels = [...new Set(support.filter(([, pairWidth]) => pairWidth === widthValue)
      .map(([pairChannel]) => pairChannel))].sort((a, b) => a - b);
    const select = element("select");
    for (const value of channels) {
      const option = element("option", "", value === entry.channel
        ? `${value} · current` : String(value));
      option.value = String(value);
      select.append(option);
    }
    select.required = true;
    if (channels.includes(entry.channel)) select.value = String(entry.channel);
    else if (channels.length) select.value = String(channels[0]);
    setChannel(select);
  };

  const populateWidths = () => {
    const entry = entryFor(bandSelect.value);
    const widths = [...new Set(supportFor(bandSelect.value).map(([, value]) => value))]
      .sort((a, b) => a - b);
    if (!widths.length) {
      width.replaceChildren(...[20, 40, 80, 160].map(value => {
        const option = element("option", "", `${value} MHz`);
        option.value = String(value);
        return option;
      }));
      width.value = "80";
      return;
    }
    const previous = Number(width.value);
    width.replaceChildren(...widths.map(value => {
      const option = element("option", "", `${value} MHz`);
      option.value = String(value);
      return option;
    }));
    width.value = String(widths.includes(entry.width) ? entry.width
      : widths.includes(previous) ? previous : widths[widths.length - 1]);
  };

  const power = element("select");
  for (const value of ["low", "middle", "high"]) {
    const option = element("option", "", value);
    option.value = value;
    power.append(option);
  }
  const numericPower = element("input");
  numericPower.type = "number";
  numericPower.min = "0";
  numericPower.max = "999";
  numericPower.placeholder = "or numeric";
  const country = element("input");
  country.type = "text";
  country.maxLength = 2;
  country.size = "4";
  country.placeholder = "2-letter";
  const hold = element("input");
  hold.type = "number";
  hold.min = "10";
  hold.max = "300";
  hold.value = "45";
  const knobWrap = element("div", "knob-controls");

  const syncCurrent = () => {
    const entry = entryFor(bandSelect.value);
    power.value = ["low", "middle", "high"].includes(entry.power) ? entry.power : "high";
    country.value = entry.country || "";
    rebuildKnobRows(knobWrap, name, bandSelect.value);
  };

  bandSelect.addEventListener("change", () => {
    populateWidths();
    populateChannels();
    syncCurrent();
  });
  width.addEventListener("change", populateChannels);
  populateWidths();
  populateChannels();
  syncCurrent();

  const collect = () => {
    const channelNumber = Number(channel.value);
    if (!Number.isInteger(channelNumber) || channelNumber < 1 || channelNumber > 233) {
      status.dataset.state = "error";
      status.textContent = "Choose a channel the device lists for that band and width.";
      return null;
    }
    const numeric = numericPower.value.trim();
    return {
      band: bandSelect.value,
      channel: channelNumber,
      width: Number(width.value),
      power: numeric !== "" && /^\d{1,3}$/.test(numeric) ? numeric : power.value,
      country: country.value.trim().toUpperCase(),
    };
  };

  const applyKeep = element("button", "control", "Apply & keep");
  applyKeep.type = "button";
  applyKeep.addEventListener("click", async () => {
    if (applyKeep.disabled) return;
    const values = collect();
    if (!values) return;
    const { band, channel: channelNumber, width: widthNumber,
            power: powerValue, country: countryCode } = values;
    if (!window.confirm(
      `Apply ${widthNumber} MHz channel ${channelNumber}, power ${powerValue}` +
      (countryCode ? `, country ${countryCode}` : "") +
      ` on ${band} GHz of ${label(name)} and KEEP it?\n\n` +
      "Every radio on that node reloads (~20 s outage). The vendor restores " +
      "its own config on reboot/resync and auto-channel may retune later — " +
      "re-check Device state. The result reports the previous values for rollback.")) {
      return;
    }
    applyKeep.disabled = true;
    await sendAction({
      action: "radio_apply", node: name, band,
      channel: channelNumber, width: widthNumber, power: powerValue,
      ...(countryCode ? { country: countryCode } : {}),
    }, status);
    applyKeep.disabled = false;
  });

  const runTrial = element("button", "control", "Run trial");
  runTrial.type = "button";
  runTrial.addEventListener("click", async () => {
    if (runTrial.disabled) return;
    const values = collect();
    if (!values) return;
    const { band, channel: channelNumber, width: widthNumber,
            power: powerValue } = values;
    const holdSeconds = Number(hold.value);
    if (!Number.isInteger(holdSeconds) || holdSeconds < 10 || holdSeconds > 300) {
      status.dataset.state = "error";
      status.textContent = "The trial hold must be 10–300 seconds.";
      return;
    }
    if (!["low", "middle", "high"].includes(powerValue)) {
      status.dataset.state = "error";
      status.textContent = "A trial needs low, middle or high power — clear the numeric power.";
      return;
    }
    if (!window.confirm(
      `Run a ${widthNumber} MHz trial on ${band} GHz channel ${channelNumber} for ${holdSeconds} s on ${label(name)}?\n\n` +
      "Every radio on that node reloads for the trial and again for the restore; its clients briefly disconnect. " +
      "The previous UCI values are restored even if the apply fails.")) {
      return;
    }
    runTrial.disabled = true;
    await sendAction({
      action: "radio_trial", node: name, band,
      channel: channelNumber, width: widthNumber,
      power: powerValue, hold: holdSeconds,
    }, status);
    runTrial.disabled = false;
  });

  const applyKnobs = element("button", "control", "Apply knobs");
  applyKnobs.type = "button";
  applyKnobs.addEventListener("click", async () => {
    if (applyKnobs.disabled) return;
    const band = bandSelect.value;
    const live = liveKnobs(name, band);
    const payload = {};
    const changes = [];
    for (const def of KNOB_DEFS) {
      const control = knobWrap.querySelector(`[data-knob="${def.key}"]`);
      if (!control) continue;
      const value = control.value.trim();
      if (value === "") continue;
      const current = live[def.key];
      const currentText = current === undefined || current === null
        ? "" : String(current);
      // Send only what the operator actually changed — never rewrite a
      // value the live snapshot already holds (Codex review 2026-12-08:
      // a one-change confirmation used to carry a full-band payload
      // built from the prefill).
      if (currentText === value) continue;
      payload[def.key] = value;
      changes.push(`${def.label}: ${currentText === "" ? "unknown" : currentText} → ${value}`);
    }
    if (!Object.keys(payload).length) {
      status.dataset.state = "error";
      status.textContent = "Nothing to apply — every knob is set to keep.";
      return;
    }
    if (!window.confirm(
      `Apply on ${band} GHz of ${label(name)}:\n\n` +
      (changes.length ? changes.map(change => `• ${change}`).join("\n")
        : "• no change against the live reading (values will be rewritten)") +
      "\n\nEvery radio on that node reloads (~20 s outage). The vendor " +
      "restores its own config on reboot/resync — re-check Device state. Experimental.")) {
      return;
    }
    applyKnobs.disabled = true;
    await sendAction({
      action: "radio_knobs", node: name, band, knobs: payload,
    }, status);
    applyKnobs.disabled = false;
  });

  const actions = element("div", "form-actions");
  actions.append(applyKeep, runTrial);
  const knobHeading = element("div", "knob-heading");
  knobHeading.append(element("h5", "", "Knobs beyond the app"),
    element("span", "measure-label",
      "UCI settings the Deco app never exposes — same reload, kept until the vendor resyncs"));
  const knobActions = element("div", "form-actions");
  knobActions.append(applyKnobs);

  form.append(
    field("Band", bandSelect), channelField, field("Width", width),
    field("Power", power), field("Numeric power", numericPower),
    field("Country", country),
    element("span", "measure-label form-note",
      "Country: blank = keep current · apply only — a trial restores everything"),
    field("Hold (s) · trial", hold),
    actions, knobHeading, knobWrap, knobActions,
  );
  return form;
}

function rebuildSsidRows(wrap, name, node, status) {
  const seen = new Set();
  const keys = [];
  const rows = [];
  for (const entry of node.networks || []) {
    if (!["main", "guest", "iot"].includes(entry.role) || !entry.band) continue;
    const key = `${entry.role}|${entry.band}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const enabled = Boolean(entry.enabled);
    keys.push(`${key}:${enabled ? 1 : 0}`);
    const row = element("div", "ssid-row");
    row.append(element("span", "ssid-name", entry.ssid || label(entry.role)),
      element("span", "measure-label", `${label(entry.role)} · ${entry.band} GHz · ${enabled ? "on" : "off"}`));
    row.append(actionButton(enabled ? "Turn off" : "Turn on", {
      action: "ssid_toggle", node: name, role: entry.role, band: entry.band, enabled: !enabled,
    }, status, {
      kind: enabled ? "danger" : "",
      confirm: `${enabled ? "Turn off" : "Turn on"} ${entry.ssid || label(entry.role)} ` +
        `(${label(entry.role)}, ${entry.band} GHz) on ${label(name)}?\n\n` +
        "This writes the vendor Wi-Fi config and reloads every radio on the node. " +
        "The apply path is experimental.",
    }));
    rows.push(row);
  }
  const signature = keys.join("|");
  if (wrap.dataset.signature !== signature || wrap.childElementCount !== rows.length) {
    wrap.replaceChildren(...rows);
    wrap.dataset.signature = signature;
  }
  wrap.hidden = !rows.length;
  if (wrap.parentElement) wrap.parentElement.hidden = !rows.length;
}

function rebuildLedRows(wrap, name, node, status) {
  const states = (node.leds || {}).states || {};
  const keys = [];
  const rows = [];
  for (const led of ["green", "red", "blue", "colorful"]) {
    const state = states[led] || {};
    const brightness = Number.isFinite(state.brightness) ? state.brightness : null;
    keys.push(`${led}:${brightness}`);
    const row = element("div", "ssid-row");
    row.append(element("span", "ssid-name", `${led} LED`),
      element("span", "measure-label",
        brightness === null ? "state unknown"
          : brightness > 0 ? `on (${brightness})` : "off"));
    row.append(actionButton("On", {
      action: "led_set", node: name, led: led, brightness: 255,
    }, status, {
      confirm: `Turn the ${led} LED on at full brightness on ${label(name)}?\n\n` +
        "A sysfs write; it stays until the next boot (the vendor leds " +
        "daemon / rc.local may re-drive it). Experimental.",
    }), actionButton("Off", {
      action: "led_set", node: name, led: led, brightness: 0,
    }, status, {
      kind: "danger",
      confirm: `Turn the ${led} LED off on ${label(name)}?`,
    }));
    rows.push(row);
  }
  const signature = keys.join("|");
  if (wrap.dataset.signature !== signature || wrap.childElementCount !== rows.length) {
    wrap.replaceChildren(...rows);
    wrap.dataset.signature = signature;
  }
  const hasStates = Object.keys(states).length > 0;
  wrap.hidden = !hasStates;
  if (wrap.parentElement) wrap.parentElement.hidden = !hasStates;
}

/* ── node panel: reboot schedule (vendor rsched -> tsched path) ──
 * Stock firmware: UCI reboot_schedule.settings (enable/mode/timepoint
 * day-H-M) -> the init's one-shot rsched programs the tsched entry
 * table -> tsched fires the reboot. The form writes the same UCI the
 * app writes and reloads the service.
 */
function rebuildSchedRows(wrap, name, status) {
  if (wrap.dataset.signature === name && wrap.childElementCount) return;
  wrap.dataset.signature = name;
  const current = element("p", "value-line muted", "Reading the schedule…");
  const enable = element("select");
  const off = element("option");
  off.value = "off";
  off.textContent = "Disabled";
  const on = element("option");
  on.value = "on";
  on.textContent = "Enabled";
  enable.append(off, on);
  const points = element("input");
  points.type = "text";
  points.placeholder = "times: mon-05:00, sun-04:30 (day-HH:MM, comma-separated)";
  const apply = element("button", "control", "Apply schedule");
  apply.type = "button";
  const enableRow = element("div", "control-row");
  const enableLabel = element("label");
  enableLabel.append(element("span", "sr-only", "Reboot schedule state"), enable);
  const pointsLabel = element("label");
  pointsLabel.append(element("span", "sr-only", "Reboot times"), points);
  enableRow.append(enableLabel, pointsLabel, apply);
  const note = element("p", "footnote",
    "When enabled, the node reboots at these times (vendor path: rsched " +
    "programs the tsched table — stock firmware, no flashing). Applying " +
    "reloads the schedule service. Experimental until proven by a real " +
    "scheduled reboot.");
  wrap.replaceChildren(current, enableRow, note);

  function parseTimes(text) {
    const out = [];
    for (const chunk of text.split(/[,\s]+/)) {
      if (!chunk) continue;
      const match = chunk.toLowerCase().match(/^([a-z]{3})-(\d{1,2}):(\d{1,2})$/);
      if (!match) return null;
      out.push(match[1] + "-" + parseInt(match[2], 10) + "-" + parseInt(match[3], 10));
    }
    return out;
  }

  apply.addEventListener("click", async () => {
    const timepoints = parseTimes(points.value.trim());
    if (!timepoints || !timepoints.length) {
      current.textContent = "Times must look like mon-05:00, sun-04:30 (day-HH:MM, comma-separated).";
      return;
    }
    if (!window.confirm("Apply this reboot schedule to " + label(name) + "? " +
      "When enabled, the node reboots at the scheduled times.")) return;
    apply.disabled = true;
    const reply = await queuedActionFetch({
      action: "reboot_schedule", node: name, command: "apply",
      enable: enable.value === "on", timepoints,
    }, status);
    apply.disabled = false;
    if (reply.ok) current.textContent = reply.result?.note || "Applied.";
  });

  (async () => {
    const reply = await queuedActionFetch(
      { action: "reboot_schedule", node: name }, status);
    if (!reply.ok) {
      current.textContent = "Could not read the schedule.";
      return;
    }
    const detail = reply.result || {};
    enable.value = detail.enable ? "on" : "off";
    points.value = (detail.timepoints || []).join(", ");
    current.textContent = detail.enable
      ? "Enabled — reboots at: " + (detail.timepoints || []).join(", ") + "."
      : "Disabled — no reboots will fire.";
  })();
}

// Device state > node panel: the vendor Wi-Fi schedule (bedtime-off).
// UCI wifi_schedule_sync.settings -> the wifi-schedule daemon: inside
// the window the flagged bands turn OFF (VAP toggle + repacd restart);
// outside it they come back ON. begin/end are minutes from midnight;
// an overnight window wraps (start after end).
function rebuildWifiSchedRows(wrap, name, status) {
  if (wrap.dataset.signature === name && wrap.childElementCount) return;
  wrap.dataset.signature = name;
  const current = element("p", "value-line muted", "Reading the schedule…");
  const enable = element("select");
  const off = element("option");
  off.value = "off";
  off.textContent = "Disabled";
  const on = element("option");
  on.value = "on";
  on.textContent = "Enabled";
  enable.append(off, on);
  const begin = element("input");
  begin.type = "text";
  begin.size = 6;
  begin.placeholder = "off window starts: 00:00";
  const end = element("input");
  end.type = "text";
  end.size = 6;
  end.placeholder = "ends: 07:00";
  const bandBoxes = {};
  const bandRow = element("div", "control-row");
  for (const [key, text] of [["2g", "2.4 GHz"], ["5g", "5 GHz"], ["6g", "6 GHz"]]) {
    const box = element("input");
    box.type = "checkbox";
    box.checked = true;
    const lab = element("label");
    lab.append(box, document.createTextNode(" " + text));
    bandBoxes[key] = box;
    bandRow.append(lab);
  }
  const apply = element("button", "control", "Apply schedule");
  apply.type = "button";
  const row1 = element("div", "control-row");
  const enableLabel = element("label");
  enableLabel.append(element("span", "sr-only", "Wi-Fi schedule state"), enable);
  const beginLabel = element("label");
  beginLabel.append(element("span", "sr-only", "Window start"), begin);
  const endLabel = element("label");
  endLabel.append(element("span", "sr-only", "Window end"), end);
  row1.append(enableLabel, beginLabel, endLabel, apply);
  const note = element("p", "footnote",
    "Inside the window the checked bands turn OFF and come back ON outside " +
    "it (an overnight window wraps: start after end). The vendor daemon " +
    "toggles the radios via a VAP flip + repacd restart — clients on those " +
    "bands drop briefly when the window fires. Experimental until proven " +
    "by a live window.");
  wrap.replaceChildren(current, row1, bandRow, note);

  function toMinutes(text) {
    const match = (text || "").trim().match(/^(\d{1,2}):(\d{2})$/);
    if (!match) return null;
    const hours = parseInt(match[1], 10);
    const minutes = parseInt(match[2], 10);
    if (hours > 23 || minutes > 59) return null;
    return hours * 60 + minutes;
  }
  function toHHMM(minutes) {
    if (!Number.isFinite(minutes)) return "";
    return String(Math.floor(minutes / 60) % 24).padStart(2, "0") + ":" +
      String(minutes % 60).padStart(2, "0");
  }

  apply.addEventListener("click", async () => {
    const beginMinutes = toMinutes(begin.value);
    const endMinutes = toMinutes(end.value);
    if (beginMinutes === null || endMinutes === null) {
      current.textContent = "Times must look like 00:00 and 07:00 (24-hour HH:MM).";
      return;
    }
    if (!window.confirm("Apply this Wi-Fi schedule to " + label(name) + "? " +
      "When enabled, the checked bands turn OFF inside the window.")) return;
    apply.disabled = true;
    const reply = await queuedActionFetch({
      action: "wifi_schedule", node: name, command: "apply",
      enable: enable.value === "on",
      begin_time: beginMinutes, end_time: endMinutes,
      bands: {
        "2g": bandBoxes["2g"].checked,
        "5g": bandBoxes["5g"].checked,
        "6g": bandBoxes["6g"].checked,
      },
    }, status);
    apply.disabled = false;
    if (reply.ok) current.textContent = reply.result?.note || "Applied.";
  });

  (async () => {
    const reply = await queuedActionFetch(
      { action: "wifi_schedule", node: name }, status);
    if (!reply.ok) {
      current.textContent = "Could not read the schedule.";
      return;
    }
    const detail = reply.result || {};
    enable.value = detail.enable ? "on" : "off";
    begin.value = toHHMM(detail.begin_time);
    end.value = toHHMM(detail.end_time);
    const bands = detail.bands || {};
    for (const key of ["2g", "5g", "6g"]) {
      if (bands[key] !== null && bands[key] !== undefined) {
        bandBoxes[key].checked = Boolean(bands[key]);
      }
    }
    const daemon = detail.daemon ? "daemon running" : "daemon NOT running";
    current.textContent = (detail.enable
      ? "Enabled — off window " + toHHMM(detail.begin_time) + "–" + toHHMM(detail.end_time) + "."
      : "Disabled — bands stay as they are.") + " " + daemon + ".";
  })();
}

// History > Traffic: the read-only flow readout (tfstats ubus +
// month_traffic UCI). Monthly flows are vendor units (likely KB);
// live entries are bytes. MACs map through the same label/masking
// helpers as the Clients view.
let trafficWired = false;
let trafficNode = "";

function renderTraffic() {
  const select = view["traffic-node"];
  const container = view["traffic-panel"];
  const status = view["traffic-status"];
  if (!select || !container || !status) return;
  fillWgNodeSelect(select);
  if (!trafficWired) {
    trafficWired = true;
    select.addEventListener("change", () => {
      trafficNode = "";
      renderTraffic();
    });
    view["traffic-refresh"].addEventListener("click", () => {
      trafficNode = "";
      renderTraffic();
    });
  }
  if (!select.value) {
    container.replaceChildren(element("p", "value-line muted",
      "No nodes in the inventory yet."));
    return;
  }
  if (select.value === trafficNode && container.childElementCount) return;
  trafficNode = select.value;
  container.replaceChildren(element("p", "value-line muted",
    "Reading counters…"));
  (async () => {
    const reply = await wgFetch({
      action: "traffic_stats", node: select.value,
    }, status);
    if (!reply.ok) {
      container.replaceChildren(element("p", "value-line muted",
        "Could not read the counters."));
      return;
    }
    const detail = reply.result || {};
    const month = detail.month || {};
    const clients = (month.clients || []).slice()
      .sort((a, b) => (b.flow || 0) - (a.flow || 0));
    let monthName = month.section || "this month";
    const match = monthName.match(/(\d{4})(\d{1,2})$/);
    if (match) {
      const names = ["January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December"];
      monthName = names[parseInt(match[2], 10) - 1] + " " + match[1];
    }
    const wrap = element("div", "traffic-wrap");
    wrap.append(element("p", "value-line",
      monthName + ": " + (month.total_flow || 0).toLocaleString() +
      " flow units" +
      (month.updated
        ? " · updated " + new Date(month.updated * 1000).toLocaleString()
        : "") +
      " · " + clients.length + " tracked clients"));
    const daily = (month.daily || []).filter(v => Number.isFinite(v));
    if (daily.length) {
      const maxDaily = Math.max(1, ...daily);
      const bars = element("div", "traffic-bars");
      daily.forEach((value, index) => {
        const bar = element("div", "traffic-bar");
        bar.style.height =
          Math.max(2, Math.round((value / maxDaily) * 48)) + "px";
        bar.title = "day " + (index + 1) + ": " + value;
        bars.append(bar);
      });
      wrap.append(bars, element("p", "measure-label",
        "daily flow (oldest → newest)"));
    }
    if (clients.length) {
      wrap.append(element("h4", "", "Top clients this month"));
      const list = element("div", "ssid-controls");
      for (const entry of clients.slice(0, 25)) {
        const row = element("div", "ssid-row");
        const friendly = !maskClients && clientLabels[entry.mac];
        row.append(
          element("span", "ssid-name", friendly || masked(entry.mac)),
          element("span", "measure-label",
            (entry.flow || 0).toLocaleString() + " flow"));
        list.append(row);
      }
      wrap.append(list);
    }
    const live = detail.live || [];
    const liveBytes = live.reduce(
      (sum, entry) => sum + (entry.total_byte || 0), 0);
    wrap.append(element("p", "measure-label",
      "live tracking: " + live.length + " entries, " +
      humanBytes(liveBytes) + " total this session"));
    container.replaceChildren(wrap);
  })();
}

// Device state > node panel: the vendor UPnP/IGD daemon (miniupnpd).
// Gateway-role: the init starts it only in Router mode; the config
// lives in upnpd + upnpd_sync (the init re-copies sync at every
// start, so the action writes both). Client mappings land in the
// node's lease file once the daemon has run.
function rebuildUpnpRows(wrap, name, status) {
  if (wrap.dataset.signature === name && wrap.childElementCount) return;
  wrap.dataset.signature = name;
  const current = element("p", "value-line muted", "Reading the UPnP state…");
  const enableBtn = actionButton("Enable UPnP", {
    action: "upnp", node: name, command: "enable",
  }, status, {
    confirm: "Enable UPnP/IGD on " + label(name) + "?\n\n" +
      "The vendor daemon (miniupnpd) only runs when the node is a gateway " +
      "(Router mode); elsewhere the config is saved but the daemon stays " +
      "off by design.",
  });
  const disableBtn = actionButton("Disable UPnP", {
    action: "upnp", node: name, command: "disable",
  }, status, {
    kind: "danger",
    confirm: "Disable UPnP/IGD on " + label(name) + "?\n\n" +
      "Mappings clients created at runtime stop being served.",
  });
  const row = element("div", "control-row");
  row.append(enableBtn, disableBtn);
  const note = element("p", "footnote",
    "UPnP/IGD is a gateway-role feature: the vendor init starts miniupnpd " +
    "only in Router mode. Mappings clients create at runtime land in the " +
    "node's lease file (/var/upnp.leases) once the daemon has run.");
  wrap.replaceChildren(current, row, note);
  (async () => {
    const reply = await queuedActionFetch(
      { action: "upnp", node: name }, status);
    if (!reply.ok) {
      current.textContent = "Could not read the UPnP state.";
      return;
    }
    const detail = reply.result || {};
    current.textContent =
      "Config: " + (detail.enabled ? "enabled" : "disabled") +
      (detail.natpmp ? " · NAT-PMP on" : "") +
      " · daemon " + (detail.running ? "running" : "not running") +
      " · node in " + (detail.sysmode || "?") + " mode" +
      (detail.leases != null ? " · " + detail.leases + " lease line(s)" : "") +
      ".";
  })();
}

// Device state > node panel: the vendor DDNS (noip/dyndns sections over
// OpenWrt ddns-scripts, driven by /usr/sbin/ddns). The tp-link provider
// is the app's own DDNS and is not managed here. Credentials land in
// the node's UCI (plaintext — standard for router DDNS); the password
// charset is restricted by the control action.
function rebuildDdnsRows(wrap, name, status) {
  if (wrap.dataset.signature === name && wrap.childElementCount) return;
  wrap.dataset.signature = name;
  const current = element("p", "value-line muted", "Reading the DDNS state…");
  const provider = element("select");
  for (const value of ["noip", "dyndns"]) {
    const option = element("option");
    option.value = value;
    option.textContent = value === "noip" ? "no-ip.com" : "dyndns.org";
    provider.append(option);
  }
  const domain = element("input");
  domain.type = "text";
  domain.placeholder = "domain: home.example.com";
  const username = element("input");
  username.type = "text";
  username.placeholder = "username";
  const password = element("input");
  password.type = "password";
  password.placeholder = "password";
  const save = element("button", "control", "Save & enable");
  save.type = "button";
  const formRow = element("div", "control-row");
  const providerLabel = element("label");
  providerLabel.append(element("span", "sr-only", "DDNS provider"), provider);
  const domainLabel = element("label");
  domainLabel.append(element("span", "sr-only", "DDNS domain"), domain);
  const userLabel = element("label");
  userLabel.append(element("span", "sr-only", "DDNS username"), username);
  const passLabel = element("label");
  passLabel.append(element("span", "sr-only", "DDNS password"), password);
  formRow.append(providerLabel, domainLabel, userLabel, passLabel, save);
  const note = element("p", "footnote",
    "The tp-link provider (the app's own DDNS) is not managed here. " +
    "Credentials are stored in the node's UCI (plaintext — standard for " +
    "router DDNS). Password: 1-64 characters from A-Z a-z 0-9 . _ @ % + = -");
  wrap.replaceChildren(current, formRow, note);

  save.addEventListener("click", async () => {
    if (!domain.value.trim() || !username.value.trim() || !password.value) {
      current.textContent = "Fill in the domain, username and password.";
      return;
    }
    if (!window.confirm("Save this DDNS configuration on " + label(name) +
      " and enable the updater?")) return;
    save.disabled = true;
    const reply = await queuedActionFetch({
      action: "ddns", node: name, command: "set",
      provider: provider.value,
      domain: domain.value.trim(),
      username: username.value.trim(),
      password: password.value,
    }, status);
    save.disabled = false;
    if (reply.ok) {
      current.textContent = reply.result?.note || "Saved.";
      password.value = "";
    }
  });

  (async () => {
    const reply = await queuedActionFetch(
      { action: "ddns", node: name }, status);
    if (!reply.ok) {
      current.textContent = "Could not read the DDNS state.";
      return;
    }
    const detail = reply.result || {};
    const services = detail.services || {};
    if (services[detail.provider]) provider.value = detail.provider;
    const active = services[provider.value] || {};
    if (active.domain && !domain.value) domain.value = active.domain;
    if (active.username && !username.value) username.value = active.username;
    const lines = [];
    for (const svc of ["noip", "dyndns"]) {
      const svcState = services[svc] || {};
      if (svcState.enabled || svc === provider.value) {
        lines.push(svc + ": " + (svcState.enabled ? "enabled" : "off") +
          (svcState.domain ? " (" + svcState.domain + ")" : "") +
          " · state " + (svcState.state ?? "?") +
          " · logined " + (svcState.logined ?? "?"));
      }
    }
    current.textContent = "Provider: " + (detail.provider || "?") +
      " · updater " + (detail.running ? "running" : "idle") +
      (lines.length ? " · " + lines.join(" · ") : "") + ".";
  })();
}

// Device state > node panel: DHCP reservations via the vendor's
// static-lease path (dhcp_reservation UCI -> smartip_add_reservation_list
// -> static_lease lines in /tmp/udhcpd_lan.conf + the smartip notify).
// Serving needs the gateway stack; elsewhere the config is stored.
function rebuildDhcpResRows(wrap, name, status) {
  if (wrap.dataset.signature === name && wrap.childElementCount) return;
  wrap.dataset.signature = name;
  const current = element("p", "value-line muted",
    "Reading the reservations…");
  const list = element("div", "ssid-controls");
  const macInput = element("input");
  macInput.type = "text";
  macInput.placeholder = "mac: aa:bb:cc:dd:ee:ff";
  const ipInput = element("input");
  ipInput.type = "text";
  ipInput.placeholder = "ip: 192.168.68.99";
  const add = element("button", "control", "Add reservation");
  add.type = "button";
  const formRow = element("div", "control-row");
  const macLabel = element("label");
  macLabel.append(element("span", "sr-only", "MAC address"), macInput);
  const ipLabel = element("label");
  ipLabel.append(element("span", "sr-only", "Reserved IP"), ipInput);
  formRow.append(macLabel, ipLabel, add);
  const note = element("p", "footnote",
    "The vendor static-lease path: dhcp_reservation UCI -> the node's " +
    "DHCP conf (static_lease lines) -> smartip notified. Serving needs " +
    "the gateway stack (Router mode with the DHCP server running); " +
    "elsewhere the config is stored but nothing serves leases.");
  wrap.replaceChildren(current, list, formRow, note);

  async function refresh() {
    const reply = await queuedActionFetch(
      { action: "dhcp_reservations", node: name }, status);
    if (!reply.ok) {
      current.textContent = "Could not read the reservations.";
      return;
    }
    const detail = reply.result || {};
    const reservations = detail.reservations || [];
    current.textContent = reservations.length + " reservation(s) · smartipd " +
      (detail.smartipd_running ? "running" : "idle") + " · udhcpd " +
      (detail.udhcpd_running ? "running" : "not running");
    const rows = reservations.map((res) => {
      const row = element("div", "ssid-row");
      row.append(
        element("span", "ssid-name", res.mac || "?"),
        element("span", "measure-label",
          (res.enable === "on" ? "enabled" : "off") + " → " +
          (res.ip || "?")));
      const remove = element("button", "control danger", "Remove");
      remove.type = "button";
      remove.addEventListener("click", async () => {
        if (!window.confirm("Remove the DHCP reservation " + res.mac +
          " from " + label(name) + "?")) return;
        remove.disabled = true;
        await queuedActionFetch({
          action: "dhcp_reservations", node: name, command: "remove",
          mac: res.mac,
        }, status);
        await refresh();
      });
      row.append(remove);
      return row;
    });
    list.replaceChildren(...rows);
  }

  add.addEventListener("click", async () => {
    if (!macInput.value.trim() || !ipInput.value.trim()) {
      current.textContent = "Fill in the MAC and the IP.";
      return;
    }
    if (!window.confirm("Add this DHCP reservation to " + label(name) +
      "?")) return;
    add.disabled = true;
    const reply = await queuedActionFetch({
      action: "dhcp_reservations", node: name, command: "add",
      mac: macInput.value.trim(), ip: ipInput.value.trim(),
    }, status);
    add.disabled = false;
    if (reply.ok) {
      macInput.value = "";
      ipInput.value = "";
      await refresh();
    }
  });

  refresh();
}

// Devices > Port forwarding view builder: forward list + add form,
// consumed by renderPortForwardView. The node's stock OpenWrt firewall
// redirects (uci redirect sections + commit + firewall restart; the
// /lib/firewall shell engine schema: src_dport = external port,
// dest_ip/dest_port = internal side). The rule carries traffic where
// the node has a WAN; the reload is a brief rule-set blip.
function rebuildPortFwdRows(wrap, name, status) {
  if (wrap.dataset.signature === name && wrap.childElementCount) return;
  wrap.dataset.signature = name;
  const current = element("p", "value-line muted",
    "Reading the port forwards…");
  const list = element("div", "ssid-controls");
  const nameInput = element("input");
  nameInput.type = "text";
  nameInput.placeholder = "name: web";
  const proto = element("select");
  for (const [value, text] of [["tcp", "TCP"], ["udp", "UDP"],
    ["both", "Both"]]) {
    const option = element("option");
    option.value = value;
    option.textContent = text;
    proto.append(option);
  }
  const srcPort = element("input");
  srcPort.type = "text";
  srcPort.placeholder = "external port: 18080 or 8000-8010";
  const targetIp = element("input");
  targetIp.type = "text";
  targetIp.placeholder = "internal IP: 192.0.2.50";
  const targetPort = element("input");
  targetPort.type = "text";
  targetPort.placeholder = "internal port (opt): 80";
  const add = element("button", "control", "Add forward");
  add.type = "button";
  const formRow = element("div", "control-row");
  const nameLabel = element("label");
  nameLabel.append(element("span", "sr-only", "Rule name"), nameInput);
  const protoLabel = element("label");
  protoLabel.append(element("span", "sr-only", "Protocol"), proto);
  const srcLabel = element("label");
  srcLabel.append(element("span", "sr-only", "External port"), srcPort);
  const ipLabel = element("label");
  ipLabel.append(element("span", "sr-only", "Internal IP"), targetIp);
  const portLabel = element("label");
  portLabel.append(element("span", "sr-only", "Internal port"), targetPort);
  formRow.append(nameLabel, protoLabel, srcLabel, ipLabel, portLabel, add);
  const note = element("p", "footnote",
    "Standard OpenWrt firewall redirects on the node (the /lib/firewall " +
    "shell engine): external port on WAN → internal IP:port. The rule " +
    "carries traffic where the node has a WAN (gateway mode). " +
    "Adding/removing reloads the rule set (a brief blip). Port ranges " +
    "use a dash: 8000-8010.");
  wrap.replaceChildren(current, list, formRow, note);

  async function refreshList() {
    const reply = await queuedActionFetch(
      { action: "port_forward", node: name }, status);
    if (!reply.ok) {
      current.textContent = "Could not read the port forwards.";
      return;
    }
    const rules = reply.result?.rules || [];
    current.textContent = rules.length
      ? rules.length + " forward(s):"
      : "No port forwards yet.";
    const rows = rules.map((rule) => {
      const row = element("div", "ssid-row");
      row.append(
        element("span", "ssid-name", rule.name || rule.section),
        element("span", "measure-label",
          (rule.proto || "?").toUpperCase() + " " + (rule.src_dport || "?") +
          " → " + (rule.dest_ip || "?") + ":" +
          (rule.dest_port || rule.src_dport || "?")));
      const remove = element("button", "control danger", "Remove");
      remove.type = "button";
      remove.addEventListener("click", async () => {
        if (!window.confirm("Remove the port forward " +
          (rule.name || rule.section) + " from " + label(name) +
          "?\n\nThe firewall rules reload (a brief WAN blip on a gateway).")) {
          return;
        }
        remove.disabled = true;
        await queuedActionFetch({
          action: "port_forward", node: name, command: "remove",
          name: rule.name,
        }, status);
        await refreshList();
      });
      row.append(remove);
      return row;
    });
    list.replaceChildren(...rows);
  }

  add.addEventListener("click", async () => {
    if (!nameInput.value.trim() || !srcPort.value.trim() ||
        !targetIp.value.trim()) {
      current.textContent =
        "Fill in the name, the external port and the internal IP.";
      return;
    }
    if (!window.confirm("Add this port forward to " + label(name) +
      "?\n\nThe firewall rules reload (a brief WAN blip on a gateway).")) {
      return;
    }
    add.disabled = true;
    const reply = await queuedActionFetch({
      action: "port_forward", node: name, command: "add",
      name: nameInput.value.trim(), proto: proto.value,
      src_port: srcPort.value.trim(),
      target_ip: targetIp.value.trim(),
      target_port: targetPort.value.trim(),
    }, status);
    add.disabled = false;
    if (reply.ok) {
      nameInput.value = "";
      srcPort.value = "";
      targetIp.value = "";
      targetPort.value = "";
      await refreshList();
    }
  });

  refreshList();
}

// Extras > Firewall (its own left-menu spot — not a
// node-panel section): the node's stock OpenWrt firewall (the
// /lib/firewall shell engine) — zone view (policies read-only by
// design: a WAN input mistake locks a stranger out) + rule CRUD (uci
// rule sections + commit + firewall restart). A src-zone rule lands in
// that zone's input chain.
let firewallViewWired = false;
let firewallViewNode = "";

function renderFirewallView() {
  const select = view["firewall-node"];
  const container = view["firewall-panel"];
  const status = view["firewall-status"];
  if (!select || !container || !status) return;
  fillWgNodeSelect(select);
  if (!firewallViewWired) {
    firewallViewWired = true;
    select.addEventListener("change", () => {
      firewallViewNode = "";
      renderFirewallView();
    });
  }
  if (!select.value) {
    container.replaceChildren(element("p", "value-line muted",
      "No nodes in the inventory yet."));
    return;
  }
  if (select.value === firewallViewNode && container.childElementCount) {
    return;
  }
  firewallViewNode = select.value;
  rebuildFirewallRows(container, select.value, status);
}

// Extras > Port forwarding (its own left-menu spot):
// the node's stock OpenWrt firewall redirects (uci redirect sections +
// commit + firewall restart; the /lib/firewall shell engine schema:
// src_dport = external port, dest_ip/dest_port = internal side).
// The rule carries traffic where the node has a WAN; the reload is a
// brief rule-set blip.
let pfViewWired = false;
let pfViewNode = "";

function renderPortForwardView() {
  const select = view["pf-node"];
  const container = view["pf-panel"];
  const status = view["pf-status"];
  if (!select || !container || !status) return;
  fillWgNodeSelect(select);
  if (!pfViewWired) {
    pfViewWired = true;
    select.addEventListener("change", () => {
      pfViewNode = "";
      renderPortForwardView();
    });
  }
  if (!select.value) {
    container.replaceChildren(element("p", "value-line muted",
      "No nodes in the inventory yet."));
    return;
  }
  if (select.value === pfViewNode && container.childElementCount) return;
  pfViewNode = select.value;
  rebuildPortFwdRows(container, select.value, status);
}

// Devices > Firewall view builder: zone chips (read-only policies) +
// rule list + add form. Consumed by renderFirewallView.
function rebuildFirewallRows(wrap, name, status) {
  if (wrap.dataset.signature === name && wrap.childElementCount) return;
  wrap.dataset.signature = name;
  const current = element("p", "value-line muted", "Reading the firewall…");
  const zoneChips = element("div", "counters");
  const list = element("div", "ssid-controls");
  const nameInput = element("input");
  nameInput.type = "text";
  nameInput.placeholder = "name: block-telnet";
  const srcSelect = element("select");
  const protoSelect = element("select");
  for (const [value, text] of [["tcp", "TCP"], ["udp", "UDP"],
    ["both", "Both"]]) {
    const option = element("option");
    option.value = value;
    option.textContent = text;
    protoSelect.append(option);
  }
  const srcPort = element("input");
  srcPort.type = "text";
  srcPort.placeholder = "src port (rare)";
  const destIp = element("input");
  destIp.type = "text";
  destIp.placeholder = "dest IP (opt): 192.0.2.50";
  const destPort = element("input");
  destPort.type = "text";
  destPort.placeholder = "dest port: 23 (the service)";
  const targetSelect = element("select");
  for (const [value, text] of [["ACCEPT", "Allow"], ["DROP", "Drop"],
    ["REJECT", "Reject"]]) {
    const option = element("option");
    option.value = value;
    option.textContent = text;
    targetSelect.append(option);
  }
  const add = element("button", "control", "Add rule");
  add.type = "button";
  const formRow = element("div", "control-row");
  const mkLabel = (srText, child) => {
    const label = element("label");
    label.append(element("span", "sr-only", srText), child);
    return label;
  };
  formRow.append(
    mkLabel("Rule name", nameInput),
    mkLabel("Source zone", srcSelect),
    mkLabel("Protocol", protoSelect),
    mkLabel("Source port", srcPort),
    mkLabel("Destination IP", destIp),
    mkLabel("Destination port", destPort),
    mkLabel("Target", targetSelect),
    add);
  const note = element("p", "footnote",
    "Stock OpenWrt firewall rules on the node (the /lib/firewall shell " +
    "engine): a src-zone rule lands in that zone's input chain — " +
    "src=WAN + Drop on dest port 23 blocks telnet from the internet " +
    "side. Zone policies are read-only here by design (editing the WAN " +
    "input policy is how you lock yourself out). Port ranges use a " +
    "dash: 8000-8010. Adding/removing reloads the rule set (a brief " +
    "blip).");
  wrap.replaceChildren(current, zoneChips, list, formRow, note);

  async function refresh() {
    const reply = await queuedActionFetch(
      { action: "firewall", node: name }, status);
    if (!reply.ok) {
      current.textContent = "Could not read the firewall.";
      return;
    }
    const detail = reply.result || {};
    const zones = detail.zones || [];
    const rules = detail.rules || [];
    current.textContent = zones.length + " zone(s) · " +
      rules.length + " rule(s)";
    zoneChips.replaceChildren(...zones.map((zone) => element("span",
      "counter",
      (zone.name || "?") + ": in " + (zone.input || "?") +
      " · fwd " + (zone.forward || "?") + " · out " + (zone.output || "?"))));
    const zoneNames = zones.map(zone => zone.name).filter(Boolean);
    const previous = srcSelect.value;
    srcSelect.replaceChildren(...zoneNames.map((zoneName) => {
      const option = element("option");
      option.value = zoneName;
      option.textContent = zoneName;
      return option;
    }));
    if (zoneNames.includes(previous)) srcSelect.value = previous;
    list.replaceChildren(...rules.map((rule) => {
      const row = element("div", "ssid-row");
      row.append(
        element("span", "ssid-name", rule.name || rule.section),
        element("span", "measure-label",
          (rule.src || "?") + " · " + (rule.proto || "?") + " · " +
          (rule.src_port || "*") + " → " + (rule.dest_ip || "*") + ":" +
          (rule.dest_port || "*") + " · " + (rule.target || "?")));
      const remove = element("button", "control danger", "Remove");
      remove.type = "button";
      remove.addEventListener("click", async () => {
        if (!window.confirm("Remove the firewall rule " +
          (rule.name || rule.section) + " from " + label(name) +
          "?\n\nThe firewall rules reload (a brief blip on a gateway).")) {
          return;
        }
        remove.disabled = true;
        await queuedActionFetch({
          action: "firewall", node: name, command: "remove",
          name: rule.name,
        }, status);
        await refresh();
      });
      row.append(remove);
      return row;
    }));
  }

  add.addEventListener("click", async () => {
    if (!nameInput.value.trim()) {
      current.textContent = "Give the rule a name.";
      return;
    }
    if (!window.confirm("Add this firewall rule to " + label(name) +
      "?\n\nThe firewall rules reload (a brief blip on a gateway).")) {
      return;
    }
    add.disabled = true;
    const reply = await queuedActionFetch({
      action: "firewall", node: name, command: "add",
      name: nameInput.value.trim(),
      src: srcSelect.value,
      proto: protoSelect.value,
      src_port: srcPort.value.trim(),
      dest_ip: destIp.value.trim(),
      dest_port: destPort.value.trim(),
      target: targetSelect.value,
    }, status);
    add.disabled = false;
    if (reply.ok) {
      nameInput.value = "";
      srcPort.value = "";
      destIp.value = "";
      destPort.value = "";
      await refresh();
    }
  });

  refresh();
}

// Extras > QoS (its own left-menu spot): the node's QoS
// stack, READ-ONLY v1 — the write paths (bandwidth, app categories,
// per-client limits) are managed by the app/cloud sync, so console
// write controls are a later version. Role gating first: QoS and the
// per-client limits only run in Router (gateway) mode.
let qosViewWired = false;
let qosViewNode = "";

function renderQosView() {
  const select = view["qos-node"];
  const container = view["qos-panel"];
  const status = view["qos-status"];
  if (!select || !container || !status) return;
  fillWgNodeSelect(select);
  if (!qosViewWired) {
    qosViewWired = true;
    select.addEventListener("change", () => {
      qosViewNode = "";
      renderQosView();
    });
  }
  if (!select.value) {
    container.replaceChildren(element("p", "value-line muted",
      "No nodes in the inventory yet."));
    return;
  }
  if (select.value === qosViewNode && container.childElementCount) return;
  qosViewNode = select.value;
  rebuildQosRows(container, select.value, status);
}

function rebuildQosRows(wrap, name, status) {
  if (wrap.dataset.signature === name && wrap.childElementCount) return;
  wrap.dataset.signature = name;
  const current = element("p", "value-line muted",
    "Reading the QoS state…");
  const chips = element("div", "counters");
  const upInput = element("input");
  upInput.type = "number";
  upInput.min = "1000";
  upInput.max = "10000000";
  upInput.placeholder = "up kbps";
  const downInput = element("input");
  downInput.type = "number";
  downInput.min = "1000";
  downInput.max = "10000000";
  downInput.placeholder = "down kbps";
  const write = element("button", "control", "Write bandwidth");
  write.type = "button";
  const formRow = element("div", "control-row");
  const upLabel = element("label");
  upLabel.append(element("span", "sr-only", "Upload line rate (kbps)"),
    upInput);
  const downLabel = element("label");
  downLabel.append(element("span", "sr-only", "Download line rate (kbps)"),
    downInput);
  formRow.append(upLabel, downLabel, write);
  const details = element("div", "ssid-controls");
  const note = element("p", "footnote",
    "Bandwidth (the line rate) is writable here — the tc engine reads it " +
    "directly. The app categories, mode and per-client limits are consumed " +
    "by a DPI/cloud component the engine does not read, so they stay " +
    "read-only. Shaping only runs when the node is the gateway (Router " +
    "mode); elsewhere the values are stored but inert. The vendor cloud may " +
    "overwrite the rate on resync, and /etc is RAM, so it resets at reboot.");
  wrap.replaceChildren(current, chips, formRow, details, note);

  async function refresh() {
    const reply = await queuedActionFetch(
      { action: "qos_status", node: name }, status);
    if (!reply.ok) {
      current.textContent = "Could not read the QoS state.";
      return;
    }
    const d = reply.result || {};
    const bw = d.bandwidth || {};
    const qos = d.qos || {};
    const csl = d.csl || {};
    const bc = d.bandwidth_control || {};
    const cats = qos.categories || {};
    const mbit = (kbps) => kbps == null ? "?" : Math.round(kbps / 1000) + " Mbit";
    current.textContent = (d.sysmode === "Router"
      ? "Gateway mode — the QoS stack is the live role here."
      : (d.sysmode || "?") + " mode — QoS and the per-client limits stay idle (gateway-only).")
      + " Mode: " + (qos.mode || "?") + ".";
    chips.replaceChildren(
      element("span", "counter", "bandwidth: " + mbit(bw.up_kbps) + " up · " +
        mbit(bw.down_kbps) + " down (profile)"),
      element("span", "counter", "by-app: " + (bw.by_app || "?")),
      element("span", "counter",
        "auto control: " + (bc.running ? "running" : "idle")));
    if (bw.up_kbps != null && !upInput.value) upInput.value = bw.up_kbps;
    if (bw.down_kbps != null && !downInput.value) downInput.value = bw.down_kbps;
    const rows = [];
    const addRow = (text, labelText) => {
      const row = element("div", "ssid-row");
      row.append(element("span", "ssid-name", text),
        element("span", "measure-label", labelText));
      rows.push(row);
    };
    addRow("App categories",
      Object.entries(cats).map(([key, value]) => key + " " + (value || "?"))
        .join(" · "));
    addRow("Per-client limits (CSL)",
      "enable " + (csl.enable ?? "?") + " · up " + (csl.up_band ?? "?") +
      " " + (csl.up_unit || "") + " · down " + (csl.down_band ?? "?") +
      " " + (csl.down_unit || "") + " · config lines " +
      (csl.config_lines ?? "?"));
    const th = bc.thresholds || {};
    addRow("Auto thresholds (bwctl)",
      Object.keys(th).length
        ? Object.entries(th).map(([key, value]) => key + " " + value).join(" · ")
        : "none readable");
    const shaping = (d.shaping?.qdisc || []).concat(d.shaping?.classes || []);
    addRow("Live shaping (br-lan)", shaping.length ? shaping.join(" · ")
      : "no qdisc/class output");
    addRow("qos_check cron", d.qos_cron ? "present" : "absent");
    details.replaceChildren(...rows);
  }

  write.addEventListener("click", async () => {
    const up = upInput.value.trim();
    const down = downInput.value.trim();
    if (!up && !down) {
      current.textContent = "Enter an up and/or down line rate (kbps).";
      return;
    }
    if (!window.confirm("Write the QoS line rate on " + label(name) +
      "?\n\nThe vendor cloud may overwrite it on resync, and it resets at " +
      "reboot (/etc is RAM). Shaping only applies on a gateway node.")) {
      return;
    }
    write.disabled = true;
    const fields = { action: "qos_set", node: name };
    if (up) fields.up_kbps = up;
    if (down) fields.down_kbps = down;
    const reply = await queuedActionFetch(fields, status);
    write.disabled = false;
    if (reply.ok) {
      current.textContent = reply.result?.note || "Bandwidth written.";
      await refresh();
    }
  });

  refresh();
}

// Extras > OpenVPN Server: the vendor OpenVPN path (docs/openvpn-re.md)
// — build-ovpn-crt/EasyRSA3 certs arranged into /etc/openvpn (ramfs; the
// /data/openvpn copy + v3.4 boot hook are the durable story), the stock
// init (Router+AP role gate — honest on satellites), and the
// deco-openvpn firewall accept rule on enable.
let ovpnServerWired = false;
let ovpnServerNode = "";

function renderOpenvpnServerView() {
  const select = view["ovpn-server-node"];
  const container = view["ovpn-server-panel"];
  const status = view["ovpn-server-status"];
  if (!select || !container || !status) return;
  fillWgNodeSelect(select);
  if (!ovpnServerWired) {
    ovpnServerWired = true;
    select.addEventListener("change", () => {
      ovpnServerNode = "";
      renderOpenvpnServerView();
    });
  }
  if (!select.value) {
    ovpnServerNode = "";
    delete container.dataset.signature;
    container.replaceChildren(element("p", "value-line muted",
      snapshot ? "No nodes in the inventory yet." : "Loading nodes…"));
    return;
  }
  if (select.value === ovpnServerNode && container.childElementCount) {
    return;
  }
  ovpnServerNode = select.value;
  rebuildOpenvpnServerPanel(container, select.value, status);
}

function rebuildOpenvpnServerPanel(wrap, name, status) {
  if (wrap.dataset.signature === name && wrap.childElementCount) return;
  wrap.dataset.signature = name;
  const current = element("p", "value-line muted",
    "Reading the OpenVPN state…");
  const buttons = element("div", "control-row");
  const regen = element("button", "control", "Regenerate certificates");
  regen.type = "button";
  const enable = element("button", "control", "Enable server");
  enable.type = "button";
  const disable = element("button", "control danger", "Disable server");
  disable.type = "button";
  buttons.append(regen, enable, disable);
  const note = element("p", "footnote",
    "The server runs on the main node in Router mode. Regenerating certificates takes about " +
    "10–30 seconds and invalidates existing client profiles.");
  wrap.replaceChildren(current, buttons, note);

  async function refresh() {
    const reply = await queuedActionFetch(
      { action: "openvpn", node: name }, status);
    if (!reply.ok) {
      current.textContent = "Could not read the OpenVPN state.";
      return;
    }
    const detail = reply.result || {};
    const certsReady = detail.cert_ready &&
      detail.etc_files && detail.etc_files["ca.crt"];
    current.textContent =
      "Server: " + (detail.enabled ? "enabled" : "disabled") +
      " · certs: " + (certsReady ? "arranged" : "missing") +
      " · service: " + (detail.running ? "running" : "not running") +
      " · node " + (detail.sysmode || "?") + "/" + (detail.role || "?") +
      (detail.port ? " · udp/" + detail.port : "");
  }

  regen.addEventListener("click", async () => {
    if (!window.confirm("Regenerate the OpenVPN certificates on " +
      label(name) + "?\n\nNew CA + server + client certs (EasyRSA3, on " +
      "the node). Existing client configs stop working — generate a new " +
      "one afterwards.")) return;
    regen.disabled = true;
    const reply = await queuedActionFetch({
      action: "openvpn", node: name, command: "regen",
    }, status);
    regen.disabled = false;
    if (reply.ok) await refresh();
  });
  enable.addEventListener("click", async () => {
    if (!window.confirm("Enable the OpenVPN server on " + label(name) +
      "?\n\nAdds the deco-openvpn firewall accept rule (inbound UDP) and " +
      "starts the service — the vendor init only runs it on a gateway " +
      "node; elsewhere the config stays saved. Certificates must be " +
      "arranged (regenerate first if missing).")) return;
    enable.disabled = true;
    const reply = await queuedActionFetch({
      action: "openvpn", node: name, command: "enable",
    }, status);
    enable.disabled = false;
    if (reply.ok) await refresh();
  });
  disable.addEventListener("click", async () => {
    if (!window.confirm("Disable the OpenVPN server on " + label(name) +
      "?\n\nStops the service and removes the deco-openvpn firewall " +
      "rule.")) return;
    disable.disabled = true;
    const reply = await queuedActionFetch({
      action: "openvpn", node: name, command: "disable",
    }, status);
    disable.disabled = false;
    if (reply.ok) await refresh();
  });

  refresh();
}

// Extras > OpenVPN Client: the vendor client.conf export (.ovpn).
let ovpnClientWired = false;

function renderOpenvpnClientView() {
  const select = view["ovpn-client-node"];
  if (!select) return;
  fillWgNodeSelect(select);
  if (ovpnClientWired) return;
  ovpnClientWired = true;
  const status = view["ovpn-client-status"];
  view["ovpn-client-generate"].addEventListener("click", async () => {
    if (!select.value) return;
    if (!window.confirm("Generate an OpenVPN client config for the server on " +
      label(select.value) + "?\n\nThe .ovpn embeds the shared client " +
      "certificate + key — treat it like a password.")) return;
    const button = view["ovpn-client-generate"];
    button.disabled = true;
    const reply = await queuedActionFetch({
      action: "openvpn", node: select.value, command: "client_config",
    }, status);
    button.disabled = false;
    if (reply.ok && reply.result?.config) {
      view["ovpn-client-config"].value = reply.result.config;
      view["ovpn-client-config"].hidden = false;
    }
  });
}

/* ── WireGuard server panel (runtime, experimental) ─────────
 * The control action manages a runtime WireGuard server on the
 * node (collector/deco_control.py, wg_server):
 * everything is RAM-only and gone at reboot, LAN-first — no
 * internet exposure is configured or implied.
 */
async function wgFetch(request, status) {
  let reply = {};
  try {
    const response = await fetch("/api/action", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...request, confirm: true }),
    });
    reply = await response.json().catch(() => ({}));
    if (!reply.ok && !reply.error) reply.error = `HTTP ${response.status}`;
  } catch (error) {
    reply = { ok: false, error: `Request failed: ${error.message}` };
  }
  if (status) {
    status.dataset.state = reply.ok ? "ok" : "error";
    status.textContent = describeAction({
      action: request.action, node: request.node, ok: Boolean(reply.ok),
      detail: reply.result || reply.error,
    });
    try {
      status.scrollIntoView({ block: "nearest", behavior:
        window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    } catch {}
  }
  refreshActions();
  return reply;
}

// The control service serialises actions (single-threaded accept loop,
// each action a multi-second device call). The node panel builds
// several sections at once, each firing a status fetch — six
// simultaneous requests once raced into a failed firewall read and a
// hung port-forward read (2026-12-09). Chaining the panel fetches
// keeps the socket queue shallow and gives every fetch its full turn.
let panelFetchQueue = Promise.resolve();

function queuedActionFetch(payload, status) {
  const run = panelFetchQueue.then(() => wgFetch(payload, status));
  panelFetchQueue = run.catch(() => {});
  return run;
}

function wgPanel(name, status) {
  const wrap = element("div", "wg-panel");
  const summary = element("p", "value-line", "Checking WireGuard status…");
  summary.setAttribute("role", "status");
  const blocked = element("p", "value-line muted", "Start the server to manage peers.");
  const pskOut = element("textarea", "wg-config");
  pskOut.rows = 2;
  pskOut.readOnly = true;
  pskOut.hidden = true;
  pskOut.setAttribute("aria-label", "Generated preshared key");

  function availability(ready, running) {
    startButton.disabled = !ready || running;
    stopButton.hidden = !running;
    peerRow.hidden = !running;
    clientRow.hidden = !running;
    blocked.hidden = running;
  }

  function field(caption, input) {
    const fieldLabel = element("label", "vpn-field");
    fieldLabel.append(element("span", "", caption), input);
    return fieldLabel;
  }

  function group(title, ...items) {
    const section = element("section", "control-group vpn-group");
    section.append(element("h3", "", title), ...items);
    return section;
  }
  const peers = element("div", "ssid-controls");
  peers.hidden = true;

  const portInput = element("input");
  portInput.type = "number"; portInput.value = "51820";
  portInput.min = "1024"; portInput.max = "65535";
  portInput.setAttribute("aria-label", "listen port");
  const netInput = element("input");
  netInput.type = "text"; netInput.value = "10.88.0.0/24";
  netInput.setAttribute("aria-label", "tunnel network (CIDR)");
  const keyInput = element("input");
  keyInput.type = "text";
  keyInput.placeholder = "44-character Base64 key";
  keyInput.spellcheck = false;
  keyInput.setAttribute("aria-label", "peer public key");
  const pskBox = element("input");
  pskBox.type = "checkbox";
  const pskLabel = element("label", "measure-label");
  pskLabel.append(pskBox, document.createTextNode(" Generate preshared key"));
  const lanBox = element("input");
  lanBox.type = "checkbox"; lanBox.checked = true;
  const lanLabel = element("label", "measure-label");
  lanLabel.append(lanBox, document.createTextNode(" Allow access to the LAN"));
  const configOut = element("textarea");
  configOut.className = "wg-config";
  configOut.readOnly = true;
  configOut.rows = 9;
  configOut.hidden = true;
  configOut.setAttribute("aria-label", "generated client config");
  const noteOut = element("p", "measure-label");
  noteOut.hidden = true;

  async function refreshStatus() {
    const reply = await wgFetch(
      { action: "wg_server", node: name, command: "status" }, null);
    if (!reply.ok) {
      summary.textContent = "Status failed: " + (reply.error || "unknown error");
      peers.replaceChildren();
      peers.hidden = true;
      availability(false, false);
      return;
    }
    const detail = reply.result || {};
    const peerList = detail.peers || [];
    const running = detail.interface === "up";
    availability(Boolean(detail.ready), running);
    if (!running) {
      summary.textContent = detail.ready
        ? "Stopped. This node can start WireGuard."
        : "Unavailable. This node is missing WireGuard support.";
    } else {
      const rules = detail.rules || {};
      summary.textContent =
        `Running on port ${detail.running_port ?? "?"} — tunnel ${detail.tunnel_net || "?"}, ` +
        `LAN via ${detail.lan_if || "?"}. Rules: input ${rules.input ? "OK" : "missing"}, ` +
        `forward ${rules.forward ? "OK" : "missing"}, nat ${rules.nat ? "OK" : "missing"}. `;
    }
    const rows = peerList.map((peer) => {
      const pub = String(peer.public_key || "");
      const row = element("div", "ssid-row");
      row.append(element("span", "ssid-name", pub ? `${pub.slice(0, 8)}…` : "?"),
        element("span", "measure-label",
          [peer.allowed_ips,
           peer.latest_handshake ? `handshake ${peer.latest_handshake}` : "no handshake yet",
           peer.transfer].filter(Boolean).join(" · ")));
      const remove = element("button", "control danger", "Remove");
      remove.type = "button";
      remove.addEventListener("click", async () => {
        if (!window.confirm(`Remove peer ${pub.slice(0, 8)}… from ${label(name)}?`)) return;
        remove.disabled = true;
        await wgFetch({ action: "wg_server", node: name,
                        command: "remove_peer", public_key: pub }, status);
        await refreshStatus();
        remove.disabled = false;
      });
      row.append(remove);
      return row;
    });
    peers.replaceChildren(...rows);
    peers.hidden = !running || !rows.length;
    blocked.hidden = running && rows.length > 0;
    blocked.textContent = running ? "No peers yet." : "Start the server to manage peers.";
  }

  const serverFields = element("div", "vpn-fields");
  serverFields.append(field("Listen port", portInput), field("Tunnel network (CIDR)", netInput));
  const serverRow = element("div", "control-row");
  const checkButton = element("button", "control", "Check status");
  checkButton.type = "button";
  checkButton.addEventListener("click", async () => {
    checkButton.disabled = true;
    await refreshStatus();
    checkButton.disabled = false;
  });
  const startButton = element("button", "control", "Start server");
  startButton.type = "button";
  startButton.addEventListener("click", async () => {
    const confirmText =
      `Start a runtime WireGuard server on ${label(name)}? ` +
      `Port ${portInput.value}, tunnel ${netInput.value || "10.88.0.0/24"}. ` +
      "LAN-first: the tunnel reaches the local network; nothing is exposed to the internet. " +
      "Runtime-only — interface, keys and firewall rules vanish at reboot. Experimental.";
    if (!window.confirm(confirmText)) return;
    startButton.disabled = true;
    const reply = await wgFetch({
      action: "wg_server", node: name, command: "start",
      port: Number(portInput.value) || 51820,
      tunnel_net: netInput.value || "10.88.0.0/24",
    }, status);
    if (reply.ok) await refreshStatus();
    else startButton.disabled = false;
  });
  const stopButton = element("button", "control danger", "Stop server");
  stopButton.type = "button";
  stopButton.addEventListener("click", async () => {
    if (!window.confirm(`Stop and remove the WireGuard server on ${label(name)}? ` +
      "Interface, keys, peer list and firewall rules are removed.")) return;
    stopButton.disabled = true;
    const reply = await wgFetch(
      { action: "wg_server", node: name, command: "stop" }, status);
    if (reply.ok) {
      configOut.hidden = noteOut.hidden = pskOut.hidden = true;
      configOut.value = pskOut.value = "";
      await refreshStatus();
    }
    stopButton.disabled = false;
  });
  serverRow.append(checkButton, startButton, stopButton);

  const peerRow = element("div", "vpn-editor");
  const peerActions = element("div", "control-row vpn-options");
  peerRow.append(field("Peer public key", keyInput), peerActions, pskOut);
  const addButton = element("button", "control", "Add peer");
  addButton.type = "button";
  addButton.addEventListener("click", async () => {
    const pub = keyInput.value.trim();
    if (!/^[A-Za-z0-9+/]{43}=$/.test(pub)) {
      status.dataset.state = "error";
      status.textContent = "Enter a 44-character Base64 public key.";
      keyInput.focus();
      return;
    }
    if (!window.confirm(`Add peer ${pub.slice(0, 8)}… to the WireGuard server on ${label(name)}?`)) return;
    addButton.disabled = true;
    pskOut.hidden = true;
    pskOut.value = "";
    const request = { action: "wg_server", node: name, command: "add_peer", public_key: pub };
    if (pskBox.checked) request.preshared = "generate";
    const reply = await wgFetch(request, status);
    if (reply.ok) {
      if (reply.result?.preshared_key) {
        pskOut.value = reply.result.preshared_key;
        pskOut.hidden = false;
        status.textContent = "Peer added. Copy the preshared key before leaving this node.";
      }
      await refreshStatus();
    }
    addButton.disabled = false;
  });
  peerActions.append(pskLabel, addButton);

  const clientRow = element("div", "vpn-editor");
  const clientActions = element("div", "control-row vpn-options");
  clientRow.append(clientActions, configOut, noteOut);
  const clientButton = element("button", "control", "Generate client config");
  clientButton.type = "button";
  clientButton.addEventListener("click", async () => {
    if (!window.confirm(`Generate a WireGuard client config on ${label(name)}? ` +
      "A fresh client keypair is created, added as a peer, and the config is shown once — " +
      "the private key is NOT stored on the device.")) return;
    clientButton.disabled = true;
    const reply = await wgFetch({
      action: "wg_server", node: name, command: "client_config",
      allowed_lan: lanBox.checked,
    }, status);
    if (reply.ok && reply.result?.config) {
      configOut.value = reply.result.config;
      configOut.hidden = false;
      noteOut.textContent = reply.result.client_note || "";
      noteOut.hidden = !reply.result.client_note;
      await refreshStatus();
    }
    clientButton.disabled = false;
  });
  clientActions.append(lanLabel, clientButton);

  wrap.append(
    group("Server", summary, serverFields, serverRow,
      element("p", "value-line muted", "This server uses the LAN and stops when the node reboots.")),
    group("Peers and client setup", blocked, peers, peerRow, clientRow),
  );
  availability(false, false);
  refreshStatus(); // populate on construction: one status voice, fresh on entry
  return wrap;
}

function wgNodeNames() {
  return (snapshot?.nodes || []).map(node => node.name);
}

function fillWgNodeSelect(select) {
  const names = wgNodeNames();
  if (names.length === select.options.length &&
      names.every((name, index) => select.options[index].value === name &&
        select.options[index].textContent === label(name))) return;
  const current = select.value;
  select.replaceChildren(...names.map(name => {
    const option = element("option");
    option.value = name;
    option.textContent = label(name);
    return option;
  }));
  if (names.includes(current)) select.value = current;
}

// Extras > WireGuard Server: a node picker over the accepted panel.
let wgServerWired = false;
let wgServerNode = "";
function renderWgServer() {
  const select = view["wg-server-node"];
  const container = view["wg-server-panel"];
  if (!select || !container) return;
  fillWgNodeSelect(select);
  if (!wgServerWired) {
    wgServerWired = true;
    select.addEventListener("change", () => {
      wgServerNode = "";
      renderWgServer();
    });
  }
  if (!select.value) {
    wgServerNode = "";
    container.replaceChildren(element("p", "value-line muted",
      snapshot ? "No nodes in the inventory yet." : "Loading nodes…"));
    return;
  }
  if (select.value === wgServerNode && container.childElementCount) return;
  wgServerNode = select.value;
  const status = element("p", "action-result");
  status.setAttribute("role", "status");
  status.dataset.state = "idle";
  container.replaceChildren(wgPanel(wgServerNode, status), status);
}

// Extras > WireGuard Client: a dedicated config generator.
let wgClientWired = false;
function renderWgClient() {
  const select = view["wg-client-node"];
  if (!select) return;
  fillWgNodeSelect(select);
  if (wgClientWired) return;
  wgClientWired = true;
  const status = view["wg-client-status"];
  view["wg-client-generate"].addEventListener("click", async () => {
    if (!select.value) return;
    if (!window.confirm(`Generate a WireGuard client config for the server on ${label(select.value)}? ` +
      "A fresh client keypair is created, added as a peer on the server, and the config is shown once — " +
      "the private key is NOT stored on the device.")) return;
    const button = view["wg-client-generate"];
    button.disabled = true;
    const reply = await wgFetch({
      action: "wg_server", node: select.value, command: "client_config",
      allowed_lan: view["wg-client-lan"].checked,
    }, status);
    if (reply.ok && reply.result?.config) {
      view["wg-client-config"].value = reply.result.config;
      view["wg-client-config"].hidden = false;
      view["wg-client-note"].textContent = reply.result.client_note || "";
      view["wg-client-note"].hidden = !reply.result.client_note;
    }
    button.disabled = false;
  });
}

// Extras > DNS Filter: the suite runs on THIS box (control service,
// host-local actions). Status, blocklist editing, recent blocks and
// the redirect guide live here.
let dnsWired = false;
function renderDns() {
  const status = view["dns-status"];
  if (!status) return;

  function toggleUpstreamFields() {
    const dot = view["dns-upstream-mode"].value !== "plain";
    view["dns-upstream-auth-label"].hidden = !dot;
    view["dns-upstream-port-label"].hidden = !dot;
    view["dns-upstream-auth2-label"].hidden = !dot;
    view["dns-upstream-port2-label"].hidden = !dot;
  }

  async function refresh() {
    const reply = await wgFetch({ action: "dns_status" }, status);
    if (!reply.ok) return;
    const detail = reply.result || {};
    const recent = view["dns-recent"];
    const domains = view["dns-domain-list"];
    const lists = view["dns-list-rows"];
    if (detail.installed === false) {
      view["dns-services"].replaceChildren();
      view["dns-block-count"].textContent = "";
      view["dns-list-count"].textContent = "";
      recent.textContent = "The DNS suite is not installed on this box — run install.sh (see the README).";
      domains.replaceChildren();
      lists.replaceChildren();
      return;
    }
    const up = detail.upstream || {};
    const upNames = (up.servers || []).map(s => s.address).filter(Boolean).join(", ");
    const chips = [
      `dnsmasq ${detail.dnsmasq?.active ?? "?"}`,
      `stubby (DoT upstream) ${detail.stubby?.active ?? "?"}`,
      up.mode === "plain"
        ? `upstream: ${upNames || "?"} (plain)`
        : `upstream: ${upNames || "?"} (DoT via stubby)`,
    ];
    view["dns-services"].replaceChildren(
      ...chips.map(text => element("span", "counter", text)));
    view["dns-block-count"].textContent =
      `${detail.blocklist_count ?? 0} domains`;

    // Upstream form: current state line + editable fields (not while typing).
    const servers = up.servers || [];
    const primary = servers[0] || {};
    const backup = servers[1] || {};
    view["dns-upstream-current"].textContent = up.mode === "plain"
      ? `Current: plain DNS to ${upNames || "?"}`
      : `Current: DoT to ${upNames || "?"} via stubby`;
    if (document.activeElement !== view["dns-upstream-address"]) {
      view["dns-upstream-address"].value = primary.address || "";
    }
    if (document.activeElement !== view["dns-upstream-auth"]) {
      view["dns-upstream-auth"].value = primary.tls_auth_name || "";
    }
    if (document.activeElement !== view["dns-upstream-port"]) {
      view["dns-upstream-port"].value = primary.tls_port ?? 853;
    }
    if (document.activeElement !== view["dns-upstream-address2"]) {
      view["dns-upstream-address2"].value = backup.address || "";
    }
    if (document.activeElement !== view["dns-upstream-auth2"]) {
      view["dns-upstream-auth2"].value = backup.tls_auth_name || "";
    }
    if (document.activeElement !== view["dns-upstream-port2"]) {
      view["dns-upstream-port2"].value = backup.tls_port ?? 853;
    }
    if (document.activeElement !== view["dns-upstream-mode"]) {
      view["dns-upstream-mode"].value = up.mode === "plain" ? "plain" : "dot";
    }
    toggleUpstreamFields();

    // Block lists (Pi-hole style: fetched, updatable, toggleable).
    const meta = detail.lists || [];
    view["dns-list-count"].textContent = meta.length
      ? `${meta.length} list(s), ${meta.reduce((n, l) => n + (l.entries || 0), 0)} entries`
      : "no lists yet";
    const listRows = meta.map((list) => {
      const row = element("div", "ssid-row");
      const toggle = element("input");
      toggle.type = "checkbox";
      toggle.checked = list.enabled !== false;
      toggle.setAttribute("aria-label", `Enable ${list.name}`);
      toggle.addEventListener("change", async () => {
        toggle.disabled = true;
        await wgFetch({ action: "dns_set_list_enabled", name: list.name,
                        enabled: toggle.checked }, status);
        await refresh();
      });
      row.append(toggle, element("span", "ssid-name", list.name),
        element("span", "measure-label",
          `${list.entries ?? 0} entries · ${list.enabled === false ? "disabled" : "enabled"} · ${list.url}`));
      const update = element("button", "control", "Update");
      update.type = "button";
      update.addEventListener("click", async () => {
        update.disabled = true;
        await wgFetch({ action: "dns_update_list", name: list.name }, status);
        await refresh();
        update.disabled = false;
      });
      const remove = element("button", "control danger", "Remove");
      remove.type = "button";
      remove.addEventListener("click", async () => {
        if (!window.confirm(`Remove the block list ${list.name}? dnsmasq restarts.`)) return;
        remove.disabled = true;
        await wgFetch({ action: "dns_remove_list", name: list.name }, status);
        await refresh();
      });
      row.append(update, remove);
      return row;
    });
    lists.replaceChildren(...listRows);

    const blocked = detail.recent_blocked || [];
    recent.textContent = blocked.length
      ? "Recently: " + blocked.join(", ")
      : "Nothing blocked yet.";

    const manual = detail.domains || [];
    const shown = manual.slice(0, 100);
    const rows = shown.map((domain) => {
      const row = element("div", "ssid-row");
      row.append(element("span", "ssid-name", domain));
      const remove = element("button", "control danger", "Unblock");
      remove.type = "button";
      remove.addEventListener("click", async () => {
        if (!window.confirm(`Unblock ${domain}? dnsmasq restarts (brief DNS blip).`)) return;
        remove.disabled = true;
        await wgFetch({ action: "dns_remove_domain", domain }, status);
        await refresh();
        remove.disabled = false;
      });
      row.append(remove);
      return row;
    });
    if (manual.length > shown.length) {
      rows.push(element("p", "footnote",
        `…and ${manual.length - shown.length} more — edit /etc/deco-dns/blocklist.conf on the box.`));
    }
    domains.replaceChildren(...rows);
  }

  if (!dnsWired) {
    dnsWired = true;
    view["dns-upstream-mode"].addEventListener("change", toggleUpstreamFields);
    view["dns-upstream-apply"].addEventListener("click", async () => {
      const mode = view["dns-upstream-mode"].value;
      const fields = [
        { address: view["dns-upstream-address"].value.trim(),
          auth: view["dns-upstream-auth"], port: view["dns-upstream-port"] },
        { address: view["dns-upstream-address2"].value.trim(),
          auth: view["dns-upstream-auth2"], port: view["dns-upstream-port2"] },
      ];
      const servers = [];
      for (const field of fields) {
        if (!field.address) continue;
        const server = { address: field.address };
        if (mode === "dot") {
          server.tls_auth_name = field.auth.value.trim();
          server.tls_port = Number(field.port.value) || 853;
        }
        servers.push(server);
      }
      if (!servers.length) return;
      const names = servers.map(s => s.address).join(" + ");
      if (!window.confirm(`Apply the new upstream (${mode}, ${names})? ` +
        "The resolver stack restarts (brief DNS blip).")) return;
      const button = view["dns-upstream-apply"];
      button.disabled = true;
      const reply = await wgFetch(
        { action: "dns_set_upstream", mode, servers }, status);
      if (reply.ok) await refresh();
      button.disabled = false;
    });
    view["dns-domain-add"].addEventListener("click", async () => {
      const input = view["dns-domain-input"];
      const domain = input.value.trim();
      if (!domain) return;
      if (!window.confirm(`Block ${domain}? dnsmasq restarts (brief DNS blip).`)) return;
      const button = view["dns-domain-add"];
      button.disabled = true;
      const reply = await wgFetch({ action: "dns_add_domain", domain }, status);
      if (reply.ok) input.value = "";
      await refresh();
      button.disabled = false;
    });
    view["dns-list-add"].addEventListener("click", async () => {
      const input = view["dns-list-url"];
      const url = input.value.trim();
      if (!url) return;
      if (!window.confirm(`Fetch and activate the block list from ${url}? ` +
        "dnsmasq restarts when it lands.")) return;
      const button = view["dns-list-add"];
      button.disabled = true;
      button.textContent = "Fetching…";
      const reply = await wgFetch({ action: "dns_add_list", url }, status);
      if (reply.ok) input.value = "";
      await refresh();
      button.disabled = false;
      button.textContent = "Fetch list";
    });
  }
  refresh();
}

function controlBlock(name, node) {
  const block = element("div", "controls");
  const status = element("p", "action-result");
  status.setAttribute("role", "status");
  status.dataset.state = "idle";

  const quick = element("div", "control-group");
  const quickHeading = element("div", "control-heading");
  quickHeading.append(element("h4", "", "Node"), experimentalBadge());
  const quickRow = element("div", "control-row");
  quickRow.append(
    actionButton("Reboot node", { action: "node_reboot", node: name }, status, {
      kind: "danger",
      confirm: `Reboot ${label(name)}? Its clients and any downstream nodes drop off for a few minutes.`,
    }),
    actionButton("Clear client blocks", { action: "client_unblock", node: name }, status, {
      confirm: `Clear every MAC denial on ${label(name)}? Any client you blocked there becomes allowed again.`,
    }),
  );
  quick.append(quickHeading, quickRow);

  const radio = radioForm(name, node, status);
  const radioGroup = element("div", "control-group");
  if (radio) {
    const radioHeading = element("div", "control-heading");
    radioHeading.append(element("h4", "", "Radio"), experimentalBadge());
    radioGroup.append(radioHeading, radio);
  }

  const ssidGroup = element("div", "control-group");
  const ssidHeading = element("div", "control-heading");
  ssidHeading.append(element("h4", "", "Wi-Fi networks"), experimentalBadge());
  const ssidRows = element("div", "ssid-controls");
  ssidGroup.append(ssidHeading, ssidRows);

  const ledGroup = element("div", "control-group");
  const ledHeading = element("div", "control-heading");
  ledHeading.append(element("h4", "", "LED"), experimentalBadge());
  const ledRows = element("div", "led-controls");
  ledGroup.append(ledHeading, ledRows);

  const schedGroup = element("div", "control-group");
  const schedHeading = element("div", "control-heading");
  schedHeading.append(element("h4", "", "Reboot schedule"), experimentalBadge());
  const schedRows = element("div", "ssid-controls");
  schedGroup.append(schedHeading, schedRows);

  const wifiSchedGroup = element("div", "control-group");
  const wifiSchedHeading = element("div", "control-heading");
  wifiSchedHeading.append(element("h4", "", "Wi-Fi schedule"), experimentalBadge());
  const wifiSchedRows = element("div", "ssid-controls");
  wifiSchedGroup.append(wifiSchedHeading, wifiSchedRows);

  const upnpGroup = element("div", "control-group");
  const upnpHeading = element("div", "control-heading");
  upnpHeading.append(element("h4", "", "UPnP / IGD"), experimentalBadge());
  const upnpRows = element("div", "ssid-controls");
  upnpGroup.append(upnpHeading, upnpRows);

  const ddnsGroup = element("div", "control-group");
  const ddnsHeading = element("div", "control-heading");
  ddnsHeading.append(element("h4", "", "DDNS"), experimentalBadge());
  const ddnsRows = element("div", "ssid-controls");
  ddnsGroup.append(ddnsHeading, ddnsRows);

  const resvGroup = element("div", "control-group");
  const resvHeading = element("div", "control-heading");
  resvHeading.append(element("h4", "", "DHCP reservations"),
    experimentalBadge());
  const resvRows = element("div", "ssid-controls");
  resvGroup.append(resvHeading, resvRows);

  block.append(quick);
  if (radio) block.append(radioGroup);
  block.append(ssidGroup, ledGroup, schedGroup, wifiSchedGroup, upnpGroup,
    ddnsGroup, resvGroup, status);
  rebuildSsidRows(ssidRows, name, node, status);
  rebuildLedRows(ledRows, name, node, status);
  rebuildSchedRows(schedRows, name, status);
  rebuildWifiSchedRows(wifiSchedRows, name, status);
  rebuildUpnpRows(upnpRows, name, status);
  rebuildDdnsRows(ddnsRows, name, status);
  rebuildDhcpResRows(resvRows, name, status);
  return block;
}

/* ── clients, all nodes at once ────────────────────────── */
function renderAllClients(nodes) {
  const rows = [];
  let total = 0;
  const status = view["client-action-result"];
  for (const [name, node] of Object.entries(nodes)) {
    if (!node || node.error) continue;
    const clients = [...(node.clients || [])].sort((a, b) =>
      (a.band || "").localeCompare(b.band || "") || (b.rssi ?? -999) - (a.rssi ?? -999));
    for (const client of clients) {
      total += 1;
      const row = element("tr");
      row.append(element("td", "", label(name)));
      row.append(cell("td", bandChip(client.band)));
      const identity = element("td");
      const friendly = clientLabels[String(client.mac).toLowerCase()];
      if (!maskClients && friendly) identity.append(element("div", "", friendly));
      identity.append(element("div", "", masked(client.mac)));
      if (client.ip) identity.append(element("div", "measure-label", masked(client.ip)));
      row.append(identity);
      const signal = element("td");
      const wrap = element("span", "signal");
      wrap.append(signalBars(client.rssi ?? -100),
        element("span", "", Number.isFinite(client.rssi) ? `${client.rssi} dBm` : "—"));
      signal.append(wrap);
      row.append(signal);
      row.append(element("td", "", Number.isFinite(client.phy_mbps) ? `${client.phy_mbps} Mbps` : "—"));
      row.append(element("td", "", client.online_s !== null && client.online_s !== undefined
        ? humanDuration(client.online_s) : "—"));
      row.append(cell("td", element("span", "rate-up", `↑ ${humanBytes(client.tx_bytes)}`)));
      row.append(cell("td", element("span", "rate-down", `↓ ${humanBytes(client.rx_bytes)}`)));
      const control = element("td");
      if (status) {
        control.append(actionButton("Block", {
          action: "client_block", node: name, mac: client.mac,
        }, status, {
          kind: "danger",
          confirm: `Block ${masked(client.mac)} from ${label(name)}?\n\n` +
            "This sets a runtime MAC denial on every radio of the node and disconnects the client. " +
            "It clears when the radios reload or the node reboots. Experimental.",
        }));
      }
      row.append(control);
      rows.push(row);
    }
  }
  view["client-rows"].replaceChildren(...rows);
  wireSortable(view["client-table"], "clients");
  view["client-table"].hidden = !rows.length;
  view["client-empty"].hidden = Boolean(rows.length);
  if (view["clients-detail"]) {
    view["clients-detail"].textContent = rows.length
      ? `${total} client${total === 1 ? "" : "s"} across ${Object.keys(nodes).length} nodes`
      : "All associated clients across the mesh";
  }
}

function securityLabel(entry) {
  const key = (entry.key_mgmt || "").toUpperCase();
  if (!key) return entry.wpa ? `WPA${entry.wpa}` : "open";
  if (key === "OWE") return "OWE";
  if (key.includes("SAE") && key.includes("PSK")) return "WPA2/WPA3";
  if (key.includes("SAE")) return "WPA3";
  if (key.includes("PSK")) return entry.wpa === "3" ? "WPA/WPA2" : "WPA2";
  return entry.key_mgmt;
}

function renderAllNetworks(nodes) {
  const container = view["network-nodes"];
  if (!container) return;
  const sections = Object.entries(nodes).map(([name, node]) => {
    const section = element("section", "node-section");
    const net = node.network || {};
    const header = element("header");
    header.append(element("h3", "", label(name)),
      element("span", "node-meta", node.address || ""));
    section.append(header);
    if (node.error) {
      section.append(element("p", "value-line muted", `Reading failed: ${node.error}`));
      return section;
    }
    const facts = element("dl", "device-detail");
    for (const [key, value] of [
      ["LAN", net.lan_ip ? `${net.lan_ip} / ${net.lan_mask || "?"}` : "—"],
      ["WAN", net.wan_proto ? `${net.wan_proto}${net.wan_ip ? ` · ${net.wan_ip}` : ""}` : "—"],
      ["DNS", net.dns || "—"],
      ["DHCP", net.dhcp_start ? `${net.dhcp_start} +${net.dhcp_limit || "?"}` : "—"],
      ["Leases", net.leases ?? "—"],
      ["Port forwards", net.portforwards ?? "—"],
      ["IPv6", net.ip6 || "—"],
    ]) {
      const group = element("div");
      group.append(element("dt", "", key), element("dd", "", String(value)));
      facts.append(group);
    }
    section.append(facts);
    const grouped = new Map();
    for (const entry of node.networks || []) {
      const key = entry.ssid || "(hidden)";
      const group = grouped.get(key) || { roles: new Set(), bands: new Set(), security: new Set(), enabled: new Set() };
      group.roles.add(label(entry.role || "—"));
      group.bands.add(entry.band);
      const security = securityLabel(entry);
      group.security.add(security);
      if (entry.enabled) group.enabled.add(entry.band);
      grouped.set(key, group);
    }
    const table = element("table", "data-table");
    const head = element("thead");
    const headRow = element("tr");
    for (const title of ["SSID", "Role", "Bands", "Security", "State"]) {
      headRow.append(element("th", "", title));
    }
    head.append(headRow);
    const body = element("tbody");
    for (const [ssid, group] of grouped) {
      const row = element("tr");
      const bands = BANDS.filter(band => group.bands.has(band));
      row.append(element("td", "", ssid));
      row.append(element("td", "", [...group.roles].join(", ")));
      const bandCell = element("td");
      const chips = element("span", "chan-set");
      chips.append(...bands.map(bandChip));
      bandCell.append(chips);
      row.append(bandCell);
      row.append(element("td", "", group.security.has("WPA2/WPA3")
        ? "WPA2/WPA3" : [...group.security].join(" · ")));
      const onBands = BANDS.filter(band => group.enabled.has(band));
      const stateText = group.enabled.size === 0 ? "Off"
        : group.enabled.size === group.bands.size ? "On"
        : `On ${onBands.join("/")} GHz`;
      const stateCell = element("td");
      const state = element("span", "state", stateText);
      state.dataset.state = group.enabled.size === 0 ? "" : "good";
      stateCell.append(state);
      row.append(stateCell);
      body.append(row);
    }
    table.append(head, body);
    wireSortable(table, "networks:" + name);
    section.append(cell("div", table));
    section.lastChild.className = "table-wrap";
    return section;
  });
  container.replaceChildren(...sections);
  if (!sections.length) {
    container.append(element("p", "value-line muted",
      "No privileged network telemetry is available."));
  }
}

/* ── device state, every node ──────────────────────────── */
function vpnSummary(vpn) {
  if (!vpn) return "not probed";
  const ready = vpn.module && vpn.tool && vpn.tun;
  if (vpn.show_rc) {
    // A failed probe is not an empty result — say so (Codex review).
    return ready
      ? `interfaces unknown — wg show failed (rc ${vpn.show_rc})`
      : "not available (module, wg or tun missing)";
  }
  const ifaces = String(vpn.show || "").trim();
  if (ifaces) return `ready · ${ifaces}`;
  return ready ? "ready — no interfaces configured"
    : "not available (module, wg or tun missing)";
}

function identityFacts(node) {
  const system = node.system || {};
  const memory = Number.isFinite(system.mem_total_kb) && Number.isFinite(system.mem_available_kb)
    ? `${Math.round((1 - system.mem_available_kb / system.mem_total_kb) * 100)}% of ${Math.round(system.mem_total_kb / 1024)} MB`
    : "—";
  const details = [
    ["Firmware", node.firmware || "Unavailable"],
    ["Model", node.model ? `${node.model}${node.hardware ? ` · hw ${node.hardware}` : ""}` : "Unavailable"],
    ["Board", node.board || "Unavailable"],
    ["Uptime", humanDuration(node.uptime_s)],
    ["Load", Number.isFinite(system.load1) ? system.load1.toFixed(2) : "—"],
    ["Memory", memory],
    ["Address", node.address || "—"],
    ["WireGuard", vpnSummary(node.vpn)],
    ["Pending config", node.pending_changes?.length ? node.pending_changes.join("; ") : "None"],
  ];
  const list = element("dl", "device-detail");
  list.append(...details.map(([key, value]) => {
    const group = element("div");
    group.append(element("dt", "", key), element("dd", "", value));
    return group;
  }));
  return list;
}

function backhaulBlock(name, node) {
  const block = element("div", "backhaul-block");
  block.append(element("h3", "", "Backhaul"));
  const uplink = uplinkFor(name);
  const links = uplink.links || [];
  const primary = uplink.link || {};
  const primaryTraffic = linkTraffic(primary);
  const items = [["Uplink", uplinkSummary(uplink)]];
  if (links.length) items.push(
    ["Rate", primary.rate || "—"],
    ["RSSI", Number.isFinite(primary.rssi) ? `${primary.rssi} dBm` : "—"],
    ["SNR", Number.isFinite(primary.snr) ? `${primary.snr} dB` : "—"],
    ["Noise", Number.isFinite(primary.noise) ? `${primary.noise} dBm` : "—"],
    ["Traffic", primaryTraffic ? `${(primaryTraffic / 1e6).toFixed(2)} Mbps` : "—"],
  );
  const detail = element("dl", "backhaul-detail");
  detail.append(...items.map(([key, value]) => {
    const group = element("div");
    group.append(element("dt", "", key), cell("dd", value));
    return group;
  }));
  block.append(detail);
  if (links.length) {
    const wrap = element("div", "backhaul-links");
    wrap.append(element("h3", "", "Links"));
    const table = element("table");
    const head = element("thead");
    const headRow = element("tr");
    for (const title of ["Band", "BSSID", "RSSI", "Rate", "Traffic", "Share"]) {
      headRow.append(element("th", "", title));
    }
    head.append(headRow);
    const body = element("tbody");
    for (const [band, link] of links) {
      const traffic = (Number.isFinite(link.rx_bps) ? link.rx_bps : 0)
        + (Number.isFinite(link.tx_bps) ? link.tx_bps : 0);
      const row = element("tr");
      row.append(cell("td", bandChip(band)));
      row.append(element("td", "", masked(link.bssid)));
      row.append(element("td", "", Number.isFinite(link.rssi) ? `${link.rssi} dBm` : "—"));
      row.append(element("td", "", link.rate || "—"));
      row.append(element("td", "", traffic ? `${(traffic / 1e6).toFixed(2)} Mbps` : "—"));
      row.append(element("td", "", Number.isFinite(link.share_pct) ? `${link.share_pct}%` : "—"));
      body.append(row);
    }
    table.append(head, body);
    wireSortable(table, "backhaul:" + name);
    wrap.append(table);
    block.append(wrap);
  }
  const chips = Object.entries(node?.backhaul_policy || {}).map(([key, value]) =>
    element("span", "counter", `${key.replace(/_/g, " ")} ${value}`));
  if (chips.length) {
    const policy = element("div", "counters");
    policy.append(...chips);
    block.append(policy);
  }
  return block;
}

function reachabilityOf(name) {
  return (snapshot?.nodes || []).find(node => node.name === name);
}

function summaryFacts(name, node) {
  const system = node.system || {};
  const facts = element("span", "summary-facts");
  facts.append(uplinkSummary(uplinkFor(name)),
    element("span", "", `Up ${humanDuration(node.uptime_s)}`),
    element("span", "", `Load ${Number.isFinite(system.load1) ? system.load1.toFixed(2) : "—"}`));
  return facts;
}

// Keeps controls (and anything typed into them) alive across polls.
function syncControls(holder, name, node) {
  const controls = holder.querySelector(".controls");
  if (controls) {
    const rows = controls.querySelector(".ssid-controls");
    const ledRows = controls.querySelector(".led-controls");
    const knobRows = controls.querySelector(".knob-controls");
    const bandSelect = controls.querySelector(".radio-band");
    const status = controls.querySelector(".action-result");
    if (rows && status) rebuildSsidRows(rows, name, node, status);
    if (ledRows && status) rebuildLedRows(ledRows, name, node, status);
    if (knobRows && bandSelect) rebuildKnobRows(knobRows, name, bandSelect.value);
  } else {
    holder.append(controlBlock(name, node));
  }
}

function renderAllDeviceStates(nodes) {
  const container = view["device-nodes"];
  if (!container) return;
  for (const [name, section] of nodeSections) {
    if (!nodes[name]) {
      section.remove();
      nodeSections.delete(name);
    }
  }
  const ordered = [];
  for (const [name, node] of Object.entries(nodes)) {
    let section = nodeSections.get(name);
    if (!section) {
      section = element("details", "node-panel");
      section.append(element("summary"), element("div", "node-facts"));
      const drawer = element("div", "control-holder");
      section.append(drawer);
      nodeSections.set(name, section);
    }
    const reach = reachabilityOf(name);
    const dot = element("span", "dot");
    dot.dataset.state = !reach ? "" : previousAgeStale ? "warn" : reach.up ? "good" : "bad";
    const summary = section.querySelector("summary");
    summary.replaceChildren(dot, element("h3", "", label(name)),
      element("span", "node-meta", node.firmware || "firmware unknown"));
    summary.append(node.error ? uplinkSummary(uplinkFor(name)) : summaryFacts(name, node));
    if (reach?.check === "http" && /^(?:\d{1,3}\.){3}\d{1,3}$/.test(reach.address)) {
      const link = element("a", "link-button", "Stock UI \u2197");
      link.href = `http://${reach.address}/`;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      summary.append(link);
    }
    const facts = section.querySelector(".node-facts");
    const holder = section.querySelector(".control-holder");
    if (node.error) {
      holder.replaceChildren();
      facts.replaceChildren(element("p", "value-line muted", `Reading failed: ${node.error}`), backhaulBlock(name), holder);
    } else {
      // Facts are rebuilt every poll; the control holder lives inside them.
      facts.replaceChildren(identityFacts(node), backhaulBlock(name, node), holder);
      syncControls(holder, name, node);
    }
    ordered.push(section);
  }
  container.replaceChildren(...ordered);
  if (!ordered.length) {
    container.append(element("p", "value-line muted",
      snapshot?.privileged_error
        ? `Privileged snapshot rejected: ${snapshot.privileged_error}`
        : "No privileged telemetry is available."));
  }
}

/* ── the single device surface ─────────────────────────── */
// Every "open this device" entry point lands on the node's panel under
// Device state — one surface for facts, telemetry and controls.
function openNodePanel(name) {
  if (location.hash !== "#devices/state") location.hash = "#devices/state";
  else route();
  requestAnimationFrame(() => {
    const section = nodeSections.get(name);
    if (!section) return;
    section.open = true;
    try { section.scrollIntoView({ block: "start" }); } catch {}
  });
}

/* ── radio history charts, one per node ────────────────── */
function drawNodeCharts() {
  for (const canvas of document.querySelectorAll(".node-radio-chart")) {
    drawRadioCanvas(canvas, snapshot?.radio_history?.[canvas.dataset.node] || {});
  }
}

function drawRadioCanvas(canvas, history) {
  const rect = canvas.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return;
  const bands = Object.entries(history)
    .filter(([, samples]) => Array.isArray(samples) && samples.length);
  const style = getComputedStyle(canvas);
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(rect.width * dpr);
  canvas.height = Math.round(rect.height * dpr);
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, rect.width, rect.height);
  if (!bands.length) {
    ctx.fillStyle = style.getPropertyValue("--muted");
    ctx.font = chartFont(style);
    ctx.fillText("No channel-use history yet", 4, 18);
    return;
  }
  const points = bands.flatMap(([, samples]) => samples);
  const start = Math.min(...points.map(point => point[0]));
  const end = Math.max(...points.map(point => point[0]));
  const left = 44;
  const width = rect.width - left - 8;
  const height = rect.height - 15;
  ctx.font = chartFont(style);
  ctx.fillStyle = style.getPropertyValue("--text-3");
  ctx.strokeStyle = style.getPropertyValue("--line");
  ctx.lineWidth = 1;
  for (const ratio of [0, .5, 1]) {
    const y = 7 + ratio * height;
    ctx.fillText(`${(100 * (1 - ratio)).toFixed(0)}%`, 0, y + 4);
    ctx.beginPath();
    ctx.moveTo(left, y);
    ctx.lineTo(left + width, y);
    ctx.stroke();
  }
  const colors = {
    "2.4": style.getPropertyValue("--b24").trim(),
    "5": style.getPropertyValue("--b5").trim(),
    "6": style.getPropertyValue("--b6").trim(),
  };
  ctx.lineWidth = 1.6;
  for (const [band, samples] of bands) {
    ctx.strokeStyle = colors[band] || colors["5"];
    ctx.fillStyle = ctx.strokeStyle;
    let previous;
    for (const [at, util] of samples) {
      if (!Number.isFinite(util) || end <= start) {
        previous = undefined;
        continue;
      }
      const x = left + (at - start) * width / (end - start);
      const y = 7 + (1 - Math.min(100, Math.max(0, util)) / 100) * height;
      ctx.beginPath();
      if (previous && at - previous.at <= 120) {
        ctx.moveTo(previous.x, previous.y);
        ctx.lineTo(x, y);
        ctx.stroke();
      } else {
        ctx.arc(x, y, 2, 0, Math.PI * 2);
        ctx.fill();
      }
      previous = { at, x, y };
    }
  }
}

/* ── combined live render ──────────────────────────────── */
function renderLive() {
  const privileged = snapshot?.privileged;
  const nodes = privileged?.nodes || {};
  const names = Object.keys(nodes);
  updateLiveBadge(privileged);
  const totalClients = Object.values(nodes)
    .reduce((sum, node) => sum + (node.clients?.length || 0), 0);
  const traffic = {};
  for (const node of Object.values(nodes)) {
    if (node.error) continue;
    for (const [band, link] of Object.entries(node.backhaul?.links || {})) {
      traffic[band] = (traffic[band] || 0) + linkTraffic(link);
    }
  }
  const trafficTotal = Object.values(traffic).reduce((sum, value) => sum + value, 0);
  const wired = (snapshot?.nodes || []).filter(node => uplinkFor(node.name).medium === "ethernet").length;
  if (view["overview-backhaul"]) {
    const target = view["overview-backhaul"];
    target.replaceChildren();
    if (wired) target.append(`${wired} recorded Ethernet ${wired === 1 ? "uplink" : "uplinks"}. `);
    if (names.length) target.append(`${totalClients} clients across ${names.length} nodes. `);
    const used = BANDS.filter(band => traffic[band] > 0);
    const lastSeen = privileged && telemetryAge(privileged) > privilegedAfter;
    target.append(used.length ? `${lastSeen ? "Last measured" : "Sampled"} Wi-Fi traffic: ` : "No Wi-Fi backhaul traffic samples.");
    used.forEach((band, index) => {
      if (index) target.append(", ");
      target.append(bandChip(band), ` ${Math.round(100 * traffic[band] / trafficTotal)}%`);
    });
    if (used.length) target.append(".");
  }
  renderOverviewCards(nodes);
  renderAirtime(nodes);
  renderMeshDiagrams();
  // Live data changes link RSSI (calibration) and node status on the plan.
  if (typeof renderCoverage === "function") renderCoverage();
  renderAllRadios(nodes);
  renderAllClients(nodes);
  renderAllNetworks(nodes);
  renderMeshLinks();
  renderAllDeviceStates(nodes);
  refreshActions();
  if (view["live-empty"]) {
    view["live-empty"].hidden = Boolean(names.length);
    view["live-empty"].textContent = snapshot?.privileged_error
      ? `Privileged snapshot rejected: ${snapshot.privileged_error}`
      : "Privileged telemetry is not configured. Reachability and the recorded inventory are still shown.";
  }
  if (view["live-detail"]) {
    view["live-detail"].textContent = names.length
      ? `${names.length} nodes · firmware, system and backhaul`
      : "Firmware, system and backhaul per node";
  }
  drawNodeCharts();
}

/* ── response history ──────────────────────────────────── */
// Node identity colours; kept apart from the band colours on purpose.
const HISTORY_COLORS = ["#4fd1dc", "#f28fb8", "#e3e4e6", "#d9c38f", "#8fb3d9", "#9fd49a"];

// History > Log: the syslog leg. The
// collector (deco-log-collector on this box) stores what nodes push;
// log_ring pulls a node's RAM ring over the root channel; the config
// form points nodes at this box with the stock UCI log_ip.
let logWired = false;

function logRow(record) {
  const row = element("div", "log-row");
  let ts = "";
  if (typeof record.ts === "number") {
    try { ts = new Date(record.ts * 1000).toLocaleTimeString(); }
    catch { ts = ""; }
  } else if (typeof record.ts === "string") {
    ts = record.ts;
  }
  const meta = [];
  if (ts) meta.push(ts);
  const who = record.host || record.src || "";
  if (who) meta.push(who);
  const level = record.level_name || record.level || "";
  if (level) meta.push(level);
  const msg = record.msg != null ? record.msg : (record.raw || "");
  if (meta.length) {
    row.append(element("span", "log-meta", meta.join(" · ") + " "));
  }
  row.append(element("span", "", msg));
  return row;
}

function renderLog() {
  const status = view["log-status"];
  if (!status) return;
  fillWgNodeSelect(view["log-ring-node"]);
  fillWgNodeSelect(view["log-remote-node"]);

  async function refreshFeed() {
    const reply = await wgFetch({
      action: "log_feed",
      limit: Number(view["log-limit"].value) || 100,
      source: view["log-source-filter"].value || undefined,
    }, status);
    if (!reply.ok) return;
    const detail = reply.result || {};
    if (detail.installed === false) {
      view["log-services"].replaceChildren();
      view["log-feed-count"].textContent = "";
      view["log-feed-rows"].replaceChildren(
        element("p", "value-line muted",
          "The log collector is not installed on this box — run install.sh (see the README)."));
      return;
    }
    const sources = detail.sources || [];
    const chips = [
      `collector ${detail.collector ?? "?"}`,
      `${sources.length} source(s)`,
      `${sources.reduce((n, s) => n + (s.lines || 0), 0)} stored lines`,
    ];
    view["log-services"].replaceChildren(
      ...chips.map(text => element("span", "counter", text)));
    const filter = view["log-source-filter"];
    const current = filter.value;
    filter.replaceChildren(element("option", "", "All sources"),
      ...sources.map(s => {
        const option = element("option");
        option.value = s.source;
        option.textContent = `${s.host || s.source} (${s.lines})`;
        return option;
      }));
    if ([...filter.options].some(o => o.value === current)) filter.value = current;
    const entries = detail.entries || [];
    view["log-feed-count"].textContent =
      entries.length ? `${entries.length} shown` : "";
    view["log-feed-rows"].replaceChildren(...(entries.length
      ? entries.map(entry => logRow(entry))
      : [element("p", "value-line muted",
          "Nothing received yet — enable remote syslog on a node below.")]));
  }

  if (!logWired) {
    logWired = true;
    view["log-refresh"].addEventListener("click", refreshFeed);
    view["log-source-filter"].addEventListener("change", refreshFeed);
    view["log-limit"].addEventListener("change", refreshFeed);
    view["log-ring-fetch"].addEventListener("click", async () => {
      const node = view["log-ring-node"].value;
      if (!node) return;
      const button = view["log-ring-fetch"];
      const ringStatus = view["log-ring-status"];
      button.disabled = true;
      ringStatus.textContent = "Pulling…";
      ringStatus.dataset.state = "busy";
      const reply = await wgFetch({
        action: "log_ring", node,
        count: Number(view["log-ring-count"].value) || 100,
      }, ringStatus);
      button.disabled = false;
      if (!reply.ok) return;
      const records = reply.result?.records || [];
      ringStatus.textContent = `${label(node)}: ${records.length} ring lines.`;
      ringStatus.dataset.state = "done";
      view["log-ring-rows"].replaceChildren(
        ...records.map(record => logRow(record)));
    });
    view["log-remote-enable"].addEventListener("click", async () => {
      const node = view["log-remote-node"].value;
      const ip = view["log-remote-ip"].value.trim();
      if (!node || !ip) return;
      const port = Number(view["log-remote-port"].value) || 514;
      if (!window.confirm(`Enable remote syslog on ${label(node)}, streaming to ${ip}:${port} over UDP? ` +
        "The node's logging restarts — its on-device RAM ring is cleared.")) return;
      const button = view["log-remote-enable"];
      button.disabled = true;
      const reply = await wgFetch({
        action: "log_set_remote", node, enable: true, ip, port,
      }, view["log-remote-current"]);
      button.disabled = false;
      if (reply.ok) {
        view["log-remote-current"].textContent = reply.result?.note || "";
        await refreshFeed();
      }
    });
    view["log-remote-disable"].addEventListener("click", async () => {
      const node = view["log-remote-node"].value;
      if (!node) return;
      if (!window.confirm(`Remove remote syslog from ${label(node)}? ` +
        "The node's logging restarts — its on-device RAM ring is cleared.")) return;
      const button = view["log-remote-disable"];
      button.disabled = true;
      const reply = await wgFetch({
        action: "log_set_remote", node, enable: false,
      }, view["log-remote-current"]);
      button.disabled = false;
      if (reply.ok) {
        view["log-remote-current"].textContent = reply.result?.note || "";
      }
    });
  }
  refreshFeed();
}

function renderHistory() {
  const end = snapshot?.collected_at;
  if (!end) return;
  const range = Number(view["history-range"].value);
  const start = end - range;
  const nodes = snapshot.nodes || [];
  const colorFor = name => HISTORY_COLORS[
    Math.max(0, nodes.findIndex(node => node.name === name)) % HISTORY_COLORS.length];
  const series = [];
  const perNode = [];
  for (const node of nodes) {
    const readings = (snapshot.history?.[node.name] || [])
      .filter(([at]) => at >= start && at <= end + 0.001);
    const points = readings.filter(([, up, ms]) => up && Number.isFinite(ms))
      .map(([at, , ms]) => [at, ms]);
    if (points.length) {
      series.push({ name: node.name, points, color: colorFor(node.name) });
    }
    perNode.push({ name: node.name, readings });
  }
  const latencies = series.flatMap(item => item.points.map(point => point[1]));
  const sorted = [...latencies].sort((a, b) => a - b);
  const p95 = sorted[Math.ceil(sorted.length * 0.95) - 1];
  const samples = perNode.reduce((sum, item) => sum + item.readings.length, 0);
  const healthyNodes = perNode.filter(item => item.readings.some(([, up]) => up)).length;
  view["history-detail"].textContent = samples
    ? `${healthyNodes}/${nodes.length} nodes with samples · ${samples} polls${p95 === undefined ? "" : ` · p95 ${p95.toFixed(1)} ms`}`
    : "No samples in this time range.";
  view["range-start"].textContent = timeLabel(start);
  view["range-end"].textContent = timeLabel(end);
  drawHistoryChart(series, start, end, Math.max(10, ...latencies));
  renderHistoryLegend(nodes);
  renderStatusRows(perNode, start, end, range);
}

function renderHistoryLegend(nodes) {
  const legend = view["history-legend"];
  if (!legend) return;
  const swatch = (text, color) => {
    const item = element("span", "", text);
    item.style.setProperty("--tone", color);
    return item;
  };
  legend.replaceChildren(
    ...nodes.map((node, index) => swatch(label(node.name),
      HISTORY_COLORS[index % HISTORY_COLORS.length])),
    swatch("Online", "var(--good)"),
    swatch("Offline", "var(--bad)"),
    swatch("No sample", "var(--field)"),
  );
}

function renderStatusRows(perNode, start, end, range) {
  const container = view["status-nodes"];
  if (!container) return;
  const slots = range === 900 ? 30 : range === 3600 ? 60 : 72;
  const rows = perNode.map(({ name, readings }) => {
    const buckets = new Array(slots).fill(null);
    for (const [at, reachable] of readings) {
      const index = Math.min(slots - 1, Math.floor((at - start) * slots / range));
      buckets[index] = buckets[index] === false ? false : reachable;
    }
    const row = element("div", "status-row");
    row.append(element("span", "status-label", label(name)));
    const strip = element("div", "status-history");
    strip.setAttribute("role", "img");
    strip.setAttribute("aria-label", `Reachability history for ${label(name)}`);
    strip.append(...buckets.map((state, index) => {
      const segment = element("span");
      segment.dataset.tone = state === null ? "empty" : state ? "good" : "bad";
      segment.title = `${timeLabel(start + index * range / slots)} · ${state === null ? "No sample" : state ? "Online" : "Offline"}`;
      return segment;
    }));
    row.append(strip);
    return row;
  });
  container.replaceChildren(...rows);
}

function drawHistoryChart(series, start, end, scale) {
  const canvas = view["latency-chart"];
  const rect = canvas.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return;
  const style = getComputedStyle(canvas);
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(rect.width * dpr);
  canvas.height = Math.round(rect.height * dpr);
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  const left = 44;
  const width = rect.width - left - 8;
  const height = rect.height - 15;
  const ceiling = Math.ceil(scale / 5) * 5;
  ctx.font = chartFont(style);
  ctx.fillStyle = style.getPropertyValue("--text-3");
  ctx.strokeStyle = style.getPropertyValue("--line");
  ctx.lineWidth = 1;
  for (const ratio of [0, .5, 1]) {
    const y = 7 + ratio * height;
    ctx.fillText(`${(ceiling * (1 - ratio)).toFixed(0)} ms`, 0, y + 4);
    ctx.beginPath();
    ctx.moveTo(left, y);
    ctx.lineTo(left + width, y);
    ctx.stroke();
  }
  ctx.lineWidth = 1.6;
  for (const item of series) {
    ctx.strokeStyle = ctx.fillStyle = item.color;
    let previous;
    for (const [at, delay] of item.points) {
      const x = left + (at - start) * width / (end - start);
      const y = 7 + (1 - delay / ceiling) * height;
      ctx.beginPath();
      if (previous && at - previous.at <= 70) {
        ctx.moveTo(previous.x, previous.y);
        ctx.lineTo(x, y);
        ctx.stroke();
      } else {
        ctx.arc(x, y, 2, 0, Math.PI * 2);
        ctx.fill();
      }
      previous = { at, x, y };
    }
  }
  canvas.setAttribute("aria-label", `HTTP response history for ${series.length} nodes`);
}

function renderActivity() {
  const history = snapshot.history || {};
  const outages = [];
  for (const [name, readings] of Object.entries(history)) {
    let started;
    let previous;
    for (const [at, up] of readings) {
      if (started !== undefined && previous !== undefined && at - previous > 75) {
        outages.push({ name, started, ended: previous, state: "Gap in polling" });
        started = undefined;
      }
      if (!up && started === undefined) started = at;
      if (up && started !== undefined) {
        outages.push({ name, started, ended: at, state: "Recovered" });
        started = undefined;
      }
      previous = at;
    }
    if (started !== undefined) outages.push({ name, started, ended: previous, state: "Last seen unreachable" });
  }
  outages.sort((a, b) => b.ended - a.ended);
  const rows = outages.slice(0, 8).map(({ name, started, ended, state }) => {
    const item = element("li");
    const left = element("div");
    const title = element("p", "state", `${label(name)} · ${state}`);
    title.dataset.state = state === "Recovered" ? "good" : state === "Gap in polling" ? "warn" : "bad";
    const seconds = Math.max(0, Math.round(ended - started));
    const duration = seconds ? `${Math.floor(seconds / 60)}m ${seconds % 60}s observed` : "One failed sample";
    left.append(title, element("p", "measure-label", duration));
    const time = element("time", "", timeLabel(started));
    time.dateTime = new Date(started * 1000).toISOString();
    item.append(left, time);
    return item;
  });
  view["activity-list"].replaceChildren(...rows);
  view["activity-list"].hidden = !rows.length;
  view["activity-empty"].hidden = Boolean(rows.length);
  view["activity-empty"].textContent = Object.values(history).some(readings => readings.length > 1)
    ? "No failed polls in the retained history."
    : "Outages will appear as the monitor collects samples.";
}

/* ── site survey ─────────────────────────────────────────── */
function formatExposure(value) {
  if (!Number.isFinite(value)) return "—";
  if (value >= 1e6) return `${(value / 1e6).toFixed(2)}M`;
  if (value >= 1e3) return `${(value / 1e3).toFixed(1)}k`;
  return value.toFixed(1);
}

function channelLabel(profile) {
  if (!profile || !Number.isFinite(profile.primary_mhz)) return "—";
  const primary = profile.primary_mhz;
  let channel = null;
  if (profile.band === "2.4") channel = primary === 2484 ? 14 : Math.round((primary - 2407) / 5);
  else if (profile.band === "5") channel = Math.round((primary - 5000) / 5);
  else if (profile.band === "6") channel = Math.round((primary - 5950) / 5);
  return channel === null ? `${primary} MHz` : `ch ${channel} · ${primary} MHz`;
}

function surveyNodeCard(name, node) {
  const card = element("div", "setting");
  card.append(element("h2", "setting-label", label(name)));
  const body = element("div", "setting-body");
  if (node.error) {
    body.append(element("p", "value-line muted", node.error));
    card.append(body);
    return card;
  }
  const total = Object.values(node.bss_count || {})
    .reduce((sum, count) => sum + (Number(count) || 0), 0);
  const live = BANDS.filter(band => node.live && node.live[band])
    .map(band => `${band} GHz: ${node.live[band]}`).join(" · ");
  const unparsed = node.unparsed ? ` · ${node.unparsed} unparsed` : "";
  body.append(element("p", "value-line muted",
    `${total} BSS observed${unparsed}${live ? ` · live ${live}` : ""}`));
  const records = (node.bss || []).slice()
    .sort((a, b) => (b.rssi_dbm ?? -999) - (a.rssi_dbm ?? -999));
  if (records.length) {
    const wrap = element("div", "table-wrap");
    const table = element("table", "data-table");
    const head = element("thead");
    const headRow = element("tr");
    for (const heading of ["Band", "SSID", "BSSID", "Signal", "Channel", "Security"]) {
      headRow.append(element("th", "", heading));
    }
    head.append(headRow);
    table.append(head);
    const rows = element("tbody");
    for (const rec of records) {
      const row = element("tr");
      row.append(cell("td", `${rec.band} GHz`),
        cell("td", rec.is_self ? `${rec.ssid || "(hidden)"} (this node)`
                               : (rec.ssid || "(hidden)")),
        cell("td", rec.bssid || "—"));
      const signal = element("td");
      if (Number.isFinite(rec.rssi_dbm)) {
        const wrapSignal = element("span", "signal");
        wrapSignal.append(signalBars(rec.rssi_dbm), `${rec.rssi_dbm} dBm`);
        signal.append(wrapSignal);
      } else {
        signal.textContent = "—";
      }
      row.append(signal, cell("td", rec.channel_raw || "—"),
        cell("td", rec.security || "—"));
      rows.append(row);
    }
    table.append(rows);
    wireSortable(table, "survey-bss:" + name);
    wrap.append(table);
    body.append(wrap);
  }
  card.append(body);
  return card;
}

function renderSurvey() {
  const data = snapshot?.survey;
  view["survey-nodes"].replaceChildren();
  view["survey-ranked-body"].replaceChildren();
  view["survey-history-body"].replaceChildren();
  const empty = view["survey-empty"];
  const errorLine = view["survey-error"];
  errorLine.hidden = true;
  errorLine.textContent = "";
  view["survey-history-stats"].textContent = "";
  view["survey-history-empty"].hidden = true;
  view["survey-history-error"].hidden = true;
  view["survey-history-error"].textContent = "";
  if (!data) {
    empty.hidden = false;
    empty.textContent = snapshot?.survey_error
      ? `The site survey could not be published: ${snapshot.survey_error}`
      : "The site survey has not been collected yet. The collector runs every five minutes.";
    view["survey-ranked-table"].hidden = true;
    view["survey-history-table"].hidden = true;
    view["survey-age"].textContent = "";
    return;
  }
  empty.hidden = true;
  const age = Math.max(0, Math.floor(Date.now() / 1000 - data.collected_at));
  view["survey-age"].textContent =
    age < 60 ? `${age} s old` : `${Math.floor(age / 60)} min old`;
  const ranked = data.ranked && data.ranked.ranked;
  if (Array.isArray(ranked) && ranked.length) {
    for (const row of ranked) {
      const tr = element("tr");
      tr.append(cell("td", `${row.band} GHz`),
        cell("td", channelLabel(row)),
        cell("td", `${row.width_mhz} MHz`),
        cell("td", formatExposure(row.median_exposure)),
        cell("td", formatExposure(row.worst_pass_exposure)));
      view["survey-ranked-body"].append(tr);
    }
    view["survey-ranked-table"].hidden = false;
    wireSortable(view["survey-ranked-table"], "survey-ranked");
  } else {
    view["survey-ranked-table"].hidden = true;
    if (data.ranked && data.ranked.error) {
      errorLine.hidden = false;
      errorLine.textContent = `Ranked report unavailable: ${data.ranked.error}`;
    }
  }
  const history = data.ranked_history;
  if (history && Array.isArray(history.ranked) && history.ranked.length) {
    const bits = [];
    if (Number.isFinite(history.records)) {
      bits.push(`${history.records} passes`);
    }
    if (Number.isFinite(history.span_hours)) {
      bits.push(`${history.span_hours} h span`);
    }
    if (Number.isFinite(history.window_hours)) {
      bits.push(`${history.window_hours} h window`);
    }
    if (history.node_coverage) {
      bits.push(`coverage ${history.node_coverage}`);
    }
    view["survey-history-stats"].textContent = bits.join(" · ");
    for (const row of history.ranked) {
      const tr = element("tr");
      tr.append(cell("td", `${row.band} GHz`),
        cell("td", channelLabel(row)),
        cell("td", `${row.width_mhz} MHz`),
        cell("td", formatExposure(row.median_exposure)),
        cell("td", formatExposure(row.worst_pass_exposure)));
      view["survey-history-body"].append(tr);
    }
    view["survey-history-table"].hidden = false;
    wireSortable(view["survey-history-table"], "survey-history");
  } else {
    view["survey-history-table"].hidden = true;
    if (history && history.error) {
      view["survey-history-error"].hidden = false;
      view["survey-history-error"].textContent =
        `History ranking unavailable: ${history.error}`;
    } else {
      view["survey-history-empty"].hidden = false;
    }
  }
  for (const [name, node] of Object.entries(data.nodes || {})) {
    view["survey-nodes"].append(surveyNodeCard(name, node));
  }
}

/* ── data and routing ──────────────────────────────────── */
function render() {
  if (!snapshot) {
    if (problem) {
      overview.dataset.state = "warn";
      view["site-dot"].dataset.state = "warn";
      view.summary.textContent = "Snapshot unavailable";
      view["status-message"].textContent = problem;
    }
    return;
  }
  const nodes = snapshot.nodes;
  const age = Math.max(0, Math.floor(Date.now() / 1000 - snapshot.collected_at));
  const stale = age > staleAfter || Boolean(problem);
  const reachable = nodes.filter(node => node.up).length;
  const title = problem ? "Refresh failed" : stale ? "Snapshot is stale" : reachable === nodes.length ? "All nodes online" : `${nodes.length - reachable} offline`;
  if (view.summary.textContent !== title) view.summary.textContent = title;
  overview.dataset.state = stale ? "warn" : reachable === nodes.length ? "good" : "bad";
  view["site-dot"].dataset.state = overview.dataset.state;
  view["snapshot-age"].textContent = age < 60 ? `${age} s` : `${Math.floor(age / 60)} min`;

  const backhaulStale = Boolean(snapshot.privileged && telemetryAge(snapshot.privileged) > privilegedAfter);
  if (renderedAt !== snapshot.collected_at || previousAgeStale !== stale || previousBackhaulStale !== backhaulStale) {
    previousAgeStale = stale;
    previousBackhaulStale = backhaulStale;
    view.coverage.replaceChildren(document.createTextNode(`${reachable}/${nodes.length} `),
      element("small", "", stale ? "last online" : "online"));
    view["polled-at"].textContent = new Date(snapshot.collected_at * 1000).toLocaleTimeString();
    renderNodes(stale);
    renderTopology(nodes, stale);
    renderLive();
    renderHistory();
    renderActivity();
    renderedAt = snapshot.collected_at;
  }
  updateLiveBadge(snapshot.privileged);

  const surveyAt = snapshot.survey?.collected_at;
  if (surveyAt !== surveyRenderedAt) {
    surveyRenderedAt = surveyAt;
    renderSurvey();
  }

  const note = problem || (stale ? "Showing the last completed poll." : "");
  view["overview-detail"].textContent = note || (live ? "Checks run every 30 seconds." : "Live display paused. The collector is still running.");
}

async function refresh() {
  if (pending) return;
  pending = true;
  view.refresh.disabled = true;
  try {
    const response = await fetch("/api/status", { cache: "no-store", signal: AbortSignal.timeout(4000) });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (data.version !== 1 || !Number.isFinite(data.collected_at) || !Array.isArray(data.nodes)) {
      throw new Error("Unrecognized snapshot");
    }
    snapshot = data;
    renderVpnRoute(location.hash);
    problem = "";
  } catch {
    problem = "Couldn’t read the latest collector snapshot.";
  } finally {
    pending = false;
    view.refresh.disabled = false;
    render();
  }
}

function renderVpnRoute(hash) {
  if (hash === "#extras/wg-server") renderWgServer();
  if (hash === "#extras/openvpn-server") renderOpenvpnServerView();
  if (hash === "#extras/wg-client") renderWgClient();
  if (hash === "#extras/openvpn-client") renderOpenvpnClientView();
}

function route() {
  const hash = Object.hasOwn(ROUTES, location.hash) ? location.hash : "#overview";
  const [id, title, detail] = ROUTES[hash];
  for (const section of document.querySelectorAll("[data-view]")) {
    section.hidden = section.id !== id;
  }
  view["view-title"].textContent = title;
  view["view-detail"].textContent = detail;
  for (const link of document.querySelectorAll(".sidebar a")) {
    if (link.getAttribute("href") === hash) {
      link.setAttribute("aria-current", "page");
      try { link.scrollIntoView({ block: "nearest", inline: "nearest" }); } catch {}
    } else link.removeAttribute("aria-current");
  }
  if (snapshot) renderMeshDiagrams();
  if (hash === "#history/response") renderHistory();
  if (hash === "#mesh/links") renderMeshLinks();
  if (hash === "#mesh/map" && snapshot) renderTopology(snapshot.nodes, previousAgeStale);
  if (hash === "#mesh/channels") drawNodeCharts();
  if (hash === "#mesh/survey" && snapshot) renderSurvey();
  if (hash === "#mesh/coverage" && typeof renderCoverage === "function") renderCoverage(true);
  if (hash === "#devices/state") refreshActions();
  renderVpnRoute(hash);
  if (hash === "#extras/dns") renderDns();
  if (hash === "#history/log") renderLog();
  if (hash === "#history/traffic") renderTraffic();
  if (hash === "#extras/firewall") renderFirewallView();
  if (hash === "#extras/port-forward") renderPortForwardView();
  if (hash === "#extras/qos") renderQosView();
}

view.refresh.addEventListener("click", refresh);
view.live.addEventListener("click", () => {
  live = !live;
  view.live.textContent = live ? "Live" : "Paused";
  view.live.setAttribute("aria-pressed", String(live));
  if (live) refresh();
  render();
});
view["mask-clients"].checked = maskClients;
view["mask-clients"].addEventListener("change", () => {
  maskClients = view["mask-clients"].checked;
  try { localStorage.setItem("deco-mask-clients", maskClients ? "1" : "0"); } catch {}
  renderLive();
});
view["history-range"].addEventListener("change", renderHistory);
view["node-filter"].addEventListener("change", () => renderNodes());
new ResizeObserver(renderHistory).observe(view["latency-chart"]);
new ResizeObserver(drawNodeCharts).observe(view["radio-nodes"]);
let diagramWidth = 0;
new ResizeObserver(entries => {
  // Redraw only when the width crosses into a different layout or changes notably.
  const width = Math.round(entries[0].contentRect.width);
  if (snapshot && Math.abs(width - diagramWidth) > 40) {
    diagramWidth = width;
    renderMeshDiagrams();
  }
}).observe(document.querySelector(".shell"));
window.addEventListener("hashchange", route);
route();
fetch("/session", { cache: "no-store" }).then(response => {
  if (response.ok) document.getElementById("sign-out").hidden = false;
}).catch(() => {});
refresh();
setInterval(() => { if (live) refresh(); }, 6000);
setInterval(render, 1000);
