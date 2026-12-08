/* Coverage planner: floor plans, node placement and a predicted RSSI heatmap.
   Loaded after dashboard.js and uses its globals (snapshot, element, label,
   bandChip, BANDS). The model is a prediction, calibrated per band against the
   backhaul signal the nodes measure between each other. */

const MODEL = {
  freqMHz: { "2.4": 2437, "5": 5500, "6": 6115 },
  // Multi-wall model (as COST-231): every wall, object and floor is charged
  // explicitly, so distance loss stays near free space. A higher exponent
  // would count the walls twice.
  exponent: { "2.4": 2.0, "5": 2.0, "6": 2.0 },
  // Loss per wall crossing in dB, indexed 2.4 / 5 / 6 GHz.
  wall: {
    none: [0, 0, 0], drywall: [2.5, 3, 3.5], wood: [2.5, 3, 4], glass: [2, 3, 4], brick: [8, 10, 12],
    concrete: [12, 15, 18], metal: [20, 24, 26], wood_frame_exterior: [5, 7, 9], exterior: [10, 13, 15],
  },
  // Loss for passing through a solid object's body (two edge crossings).
  obstacle: {
    none: [0, 0, 0], wood: [4, 6, 7], glass: [3, 4, 5], brick: [10, 13, 16], masonry: [14, 18, 22],
    chimney: [18, 24, 28], concrete: [16, 21, 25], metal: [24, 30, 32], water: [12, 18, 22],
  },
  // Loss through the floor/ceiling between two storeys, 2.4 / 5 / 6 GHz.
  slab: {
    none: [0, 0, 0], wood: [6, 9, 11], wood_pugging: [16, 22, 28],
    concrete: [18, 24, 28], reinforced_concrete: [24, 30, 35],
  },
  txDbm: { "2.4": 20, "5": 23, "6": 23 },
  cellMetres: 0.25,
};
const BAND_INDEX = { "2.4": 0, "5": 1, "6": 2 };
// Survey-tool colours (as in Ekahau-style site surveys): red is strongest,
// through orange, yellow and green to blue for weak. -67 dBm is voice-ready.
const QUALITY = [
  { at: -30, rgb: [226, 32, 32], text: "Excellent" },
  { at: -40, rgb: [244, 110, 28], text: "" },
  { at: -50, rgb: [250, 214, 38], text: "Good" },
  { at: -67, rgb: [70, 200, 60], text: "Voice ready" },
  { at: -75, rgb: [40, 172, 236], text: "Fair" },
  { at: -90, rgb: [28, 64, 200], text: "Poor" },
];

// Backhaul: 802.11ax 2x2 PHY rates at 160 MHz, 0.8 µs GI (MCS 0-11), the
// minimum SNR usually needed for each MCS, and the XE75 width scaling.
// Checked against live links: SNR 12 -> 576 Mbps, SNR 19 -> 1152/1297 Mbps.
const HE_RATE_160 = [144, 288, 432, 576, 864, 1152, 1297, 1441, 1729, 1921, 2161, 2402];
const MCS_MIN_SNR = [2, 5, 9, 11, 15, 18, 20, 25, 29, 31, 34, 37];
const WIDTH_FACTOR = { 20: 0.119, 40: 0.239, 80: 0.5, 160: 1 };
const DEFAULT_WIDTH = { "2.4": 40, "5": 160, "6": 160 };
// The same spectrum over estimated backhaul PHY rate (2x2, 160 MHz).
const RATE_STOPS = [
  { at: 1729, rgb: [226, 32, 32], text: "Excellent" },
  { at: 1152, rgb: [244, 110, 28], text: "" },
  { at: 864, rgb: [250, 214, 38], text: "Good" },
  { at: 576, rgb: [70, 200, 60], text: "Usable" },
  { at: 288, rgb: [40, 172, 236], text: "Fair" },
  { at: 144, rgb: [28, 64, 200], text: "Poor" },
];

const coverage = {
  mode: "clients", focus: null, selected: null, wallTool: null, doorTool: null, wallsVersion: 0,
  plan: null, error: "", saved: null, draft: null, band: "5", editing: false,
  loading: false, loaded: false, dirty: false, message: "", messageState: "idle",
  scaleTool: null, placing: null, drag: null, root: null, frame: 0,
  roomTool: null, savingLayout: false,
};

const clone = value => JSON.parse(JSON.stringify(value));
const SVGNS = "http://www.w3.org/2000/svg";

function svgEl(tag, attributes = {}, text) {
  const item = document.createElementNS(SVGNS, tag);
  for (const [key, value] of Object.entries(attributes)) item.setAttribute(key, value);
  if (text !== undefined) item.textContent = text;
  return item;
}

/* ── geometry ──────────────────────────────────────────── */
function parsePath(d) {
  const tokens = String(d || "").match(/[MmLlHhVvZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?/g) || [];
  const lines = [];
  let line = null;
  let x = 0;
  let y = 0;
  let start = [0, 0];
  let command = "M";
  let index = 0;
  const next = () => Number(tokens[index++]);
  while (index < tokens.length) {
    if (/[A-Za-z]/.test(tokens[index])) command = tokens[index++];
    const relative = command === command.toLowerCase();
    switch (command.toUpperCase()) {
      case "M":
        x = (relative ? x : 0) + next();
        y = (relative ? y : 0) + next();
        line = [[x, y]];
        lines.push(line);
        start = [x, y];
        command = relative ? "l" : "L";
        break;
      case "L":
        x = (relative ? x : 0) + next();
        y = (relative ? y : 0) + next();
        line?.push([x, y]);
        break;
      case "H":
        x = (relative ? x : 0) + next();
        line?.push([x, y]);
        break;
      case "V":
        y = (relative ? y : 0) + next();
        line?.push([x, y]);
        break;
      case "Z":
        line?.push([...start]);
        [x, y] = start;
        break;
      default:
        index += 1;
    }
  }
  return lines.filter(points => points.every(([a, b]) => Number.isFinite(a) && Number.isFinite(b)));
}

function segmentsOf(layout) {
  if (layout._segments) return layout._segments;
  const segments = [];
  const add = (d, material, index) => {
    for (const points of parsePath(d)) {
      for (let i = 1; i < points.length; i += 1) {
        segments.push({ x1: points[i - 1][0], y1: points[i - 1][1], x2: points[i][0], y2: points[i][1], material, index });
      }
    }
  };
  (layout.walls || []).forEach((wall, index) => add(wall.path, wall.material, index));
  if (layout.outline) add(layout.outline, layout.outline_material || "exterior", -1);
  const walls = segments.length;
  (layout.obstacles || []).forEach((item, index) => add(item.path, item.material, index));
  for (let i = walls; i < segments.length; i += 1) segments[i].kind = "obstacle";
  Object.defineProperty(layout, "_segments", { value: segments, enumerable: false });
  return segments;
}

// Layout walls plus any walls drawn in the console. Rebuilt when the drawn
// walls change (coverage.wallsVersion), cached otherwise: this runs per cell.
const segmentCache = new Map();
function segmentsFor(floor) {
  const key = `${floor.id}:${coverage.wallsVersion}`;
  if (segmentCache.has(key)) return segmentCache.get(key);
  const segments = [...segmentsOf(layoutOf(floor))];
  (coverage.draft?.added_walls?.[floor.id] || []).forEach((wall, index) => {
    for (const points of parsePath(wall.path)) {
      for (let i = 1; i < points.length; i += 1) {
        segments.push({ x1: points[i - 1][0], y1: points[i - 1][1], x2: points[i][0], y2: points[i][1],
          material: wall.material, index, kind: "added" });
      }
    }
  });
  segmentCache.set(key, segments);
  return segments;
}

function wallsChanged() {
  coverage.wallsVersion += 1;
  segmentCache.clear();
}

// Doors: their own segments. A closed door costs its material when the path
// crosses it, and a wall crossed where a door sits is skipped (the door
// replaces that bit of wall). Open doors cost nothing.
const DOOR_LOSS = {
  interior: [2, 3, 4], solid_wood: [4, 6, 7], glass: [2, 3, 4], fire: [6, 9, 11], metal: [10, 13, 15],
};

function doorsFor(floor) {
  const key = `doors:${floor.id}:${coverage.wallsVersion}`;
  if (segmentCache.has(key)) return segmentCache.get(key);
  const list = [];
  const add = (door, index, source) => {
    for (const points of parsePath(door.path)) {
      for (let i = 1; i < points.length; i += 1) {
        list.push({ x1: points[i - 1][0], y1: points[i - 1][1], x2: points[i][0], y2: points[i][1], door, index, source });
      }
    }
  };
  (layoutOf(floor).doors || []).forEach((door, index) => add(door, index, "layout"));
  (coverage.draft?.doors?.[floor.id] || []).forEach((door, index) => add(door, index, "drawn"));
  segmentCache.set(key, list);
  return list;
}

function intersection(ax, ay, bx, by, s) {
  const dx = bx - ax;
  const dy = by - ay;
  const ex = s.x2 - s.x1;
  const ey = s.y2 - s.y1;
  const d = dx * ey - dy * ex;
  if (!d) return null;
  const t = ((s.x1 - ax) * ey - (s.y1 - ay) * ex) / d;
  return [ax + t * dx, ay + t * dy];
}

function nearSegment([px, py], s, tolerance) {
  const ex = s.x2 - s.x1;
  const ey = s.y2 - s.y1;
  const length = ex * ex + ey * ey || 1;
  const t = Math.max(0, Math.min(1, ((px - s.x1) * ex + (py - s.y1) * ey) / length));
  return Math.hypot(px - (s.x1 + t * ex), py - (s.y1 + t * ey)) <= tolerance;
}

function crosses(ax, ay, bx, by, s) {
  const o = (px, py, qx, qy, rx, ry) => (qy - py) * (rx - qx) - (qx - px) * (ry - qy);
  return o(ax, ay, bx, by, s.x1, s.y1) * o(ax, ay, bx, by, s.x2, s.y2) < 0
    && o(s.x1, s.y1, s.x2, s.y2, ax, ay) * o(s.x1, s.y1, s.x2, s.y2, bx, by) < 0;
}

function bounds(layout) {
  const points = parsePath(layout.outline || "").flat();
  if (!points.length) return { x: 0, y: 0, w: layout.size[0], h: layout.size[1] };
  const xs = points.map(p => p[0]);
  const ys = points.map(p => p[1]);
  return { x: Math.min(...xs), y: Math.min(...ys), w: Math.max(...xs) - Math.min(...xs), h: Math.max(...ys) - Math.min(...ys) };
}

function roomLabel(room) {
  if (room.label) return room.label;
  const points = parsePath(room.path).flat();
  const xs = points.map(p => p[0]);
  const ys = points.map(p => p[1]);
  return [(Math.min(...xs) + Math.max(...xs)) / 2, (Math.min(...ys) + Math.max(...ys)) / 2];
}

/* ── model ─────────────────────────────────────────────── */
function floorById(id) {
  return coverage.plan?.floors.find(floor => floor.id === id);
}

function layoutOf(floor) {
  return coverage.plan.layouts[floor.layout];
}

function unitsPerMetre(floor) {
  return coverage.draft?.scales?.[floor.layout] || null;
}

// Client mode: every placed radio serves clients, test nodes included.
// Backhaul mode: only real nodes act as uplinks, minus the node in focus, so
// the map answers "where could this node sit and still reach the others?".
function transmitters(band) {
  const live = snapshot?.privileged?.nodes || {};
  const backhaul = coverage.mode === "backhaul";
  const list = [];
  for (const [name, spot] of Object.entries(coverage.draft?.nodes || {})) {
    const floor = floorById(spot.floor);
    const radio = live[name]?.bands?.[band];
    if (!floor || !radio || (backhaul && name === coverage.focus)) continue;
    list.push({ name, label: label(name), floor, x: spot.x, y: spot.y, virtual: false });
  }
  if (!backhaul) {
    for (const spot of coverage.draft?.virtual || []) {
      const floor = floorById(spot.floor);
      if (floor) list.push({ name: spot.id, label: spot.label, floor, x: spot.x, y: spot.y, virtual: true });
    }
  }
  return list;
}

function median(values, fallback) {
  const list = values.filter(Number.isFinite).sort((a, b) => a - b);
  return list.length ? list[Math.floor(list.length / 2)] : fallback;
}

function bandWidth(band) {
  const live = Object.values(snapshot?.privileged?.nodes || {});
  return median(live.map(node => node?.bands?.[band]?.width), DEFAULT_WIDTH[band]);
}

function noiseFor(band, name) {
  const own = snapshot?.privileged?.nodes?.[name]?.bands?.[band]?.noise_dbm;
  if (Number.isFinite(own)) return own;
  return median(Object.values(snapshot?.privileged?.nodes || {}).map(node => node?.bands?.[band]?.noise_dbm), -85);
}

function estimateRate(rssi, band, noise = noiseFor(band)) {
  const snr = rssi - noise;
  let rate = 0;
  for (let i = 0; i < MCS_MIN_SNR.length; i += 1) if (snr >= MCS_MIN_SNR[i]) rate = HE_RATE_160[i];
  return Math.round(rate * (WIDTH_FACTOR[bandWidth(band)] || 1));
}

// Scaled to the band's width, so 2.4 GHz at 40 MHz isn't always "red".
function rateStops(band) {
  const factor = WIDTH_FACTOR[bandWidth(band)] || 1;
  return RATE_STOPS.map(stop => ({ ...stop, at: Math.max(1, Math.round(stop.at * factor)) }));
}

function wallMaterial(floor, segment) {
  if (segment.index < 0) return segment.material;
  if (segment.kind === "added") return coverage.draft?.added_walls?.[floor.id]?.[segment.index]?.material || "drywall";
  const key = segment.kind === "obstacle" ? "obstacles" : "walls";
  return coverage.draft?.[key]?.[floor.id]?.[String(segment.index)] || segment.material;
}

// Each edge crossing of a solid costs half its body loss, so passing through costs the full loss.
function segmentLoss(floor, segment, index) {
  const material = wallMaterial(floor, segment);
  if (segment.kind === "obstacle") return (MODEL.obstacle[material] || MODEL.obstacle.masonry)[index] / 2;
  return (MODEL.wall[material] || MODEL.wall.drywall)[index];
}

function slabOf(floor) {
  return coverage.draft?.slabs?.[floor.id] || floor.slab || "concrete";
}

// Slabs between two storeys: each floor above the lower one brings its own.
function slabsBetween(a, b) {
  const low = Math.min(a.level, b.level);
  const high = Math.max(a.level, b.level);
  return (coverage.plan?.floors || []).filter(floor => floor.level > low && floor.level <= high);
}

// Received signal in dBm before the per-band calibration offset. The slab
// correction fitted from measured vertical links applies unless `fitting`.
function rawSignal(tx, floor, x, y, band, fitting = false) {
  const scale = unitsPerMetre(floor);
  if (!scale) return null;
  const dz = Math.abs(floor.level - tx.floor.level) * floor.height_m;
  const dx = (x - tx.x) / scale;
  const dy = (y - tx.y) / scale;
  const distance = Math.max(0.5, Math.hypot(dx, dy, dz));
  const fspl1m = 20 * Math.log10(MODEL.freqMHz[band]) - 27.55;
  let loss = fspl1m + 10 * MODEL.exponent[band] * Math.log10(distance);
  const index = BAND_INDEX[band];
  const doors = doorsFor(floor);
  const tolerance = Math.max(3, layoutOf(floor).size[0] / 200);
  for (const segment of segmentsFor(floor)) {
    if (!crosses(tx.x, tx.y, x, y, segment)) continue;
    if (doors.length && segment.kind !== "obstacle") {
      const hit = intersection(tx.x, tx.y, x, y, segment);
      if (hit && doors.some(door => nearSegment(hit, door, tolerance))) continue;
    }
    loss += segmentLoss(floor, segment, index);
  }
  for (const door of doors) {
    if (!door.door.open && crosses(tx.x, tx.y, x, y, door)) {
      loss += (DOOR_LOSS[door.door.material] || DOOR_LOSS.interior)[index];
    }
  }
  const slabs = slabsBetween(floor, tx.floor);
  for (const slab of slabs) loss += (MODEL.slab[slabOf(slab)] || MODEL.slab.concrete)[index];
  if (!fitting) loss -= slabs.length * (coverage.slabFit?.[band] || 0);
  return MODEL.txDbm[band] - loss;
}

// Pairs of placed nodes where one measured the other's backhaul radio.
// Same-floor pairs set the general offset; pairs through a slab then show how
// far the slab's real loss is from its material's book value.
function calibration(band) {
  const live = snapshot?.privileged?.nodes || {};
  const placed = coverage.draft?.nodes || {};
  const byBssid = new Map();
  for (const [name, node] of Object.entries(live)) {
    const bssid = node?.backhaul?.aps?.[band];
    if (bssid) byBssid.set(bssid.toUpperCase(), name);
  }
  const pairs = [];
  for (const [name, node] of Object.entries(live)) {
    const link = node?.backhaul?.links?.[band];
    if (!link || !Number.isFinite(link.rssi) || !link.bssid) continue;
    const from = byBssid.get(link.bssid.toUpperCase());
    if (!from || !placed[from] || !placed[name]) continue;
    const txFloor = floorById(placed[from].floor);
    const rxFloor = floorById(placed[name].floor);
    if (!txFloor || !rxFloor) continue;
    const model = rawSignal({ x: placed[from].x, y: placed[from].y, floor: txFloor }, rxFloor,
      placed[name].x, placed[name].y, band, true);
    if (model === null) continue;
    pairs.push({ from, to: name, measured: link.rssi, model, slabs: slabsBetween(txFloor, rxFloor).length });
  }
  coverage.slabFit = coverage.slabFit || {};
  coverage.slabFit[band] = 0;
  if (!pairs.length) return { pairs, offset: 0, rms: null, slabFit: null };
  const flat = pairs.filter(pair => pair.slabs === 0);
  const vertical = pairs.filter(pair => pair.slabs > 0);
  const mean = list => list.reduce((sum, value) => sum + value, 0) / list.length;
  let offset;
  let slabFit = null;
  // The offset stands in for transmit power and antenna gain, which can't be
  // more than about 10 dB off. A larger fit means the plan disagrees with
  // reality on some path; those links are flagged instead of skewing the map.
  const limit = value => Math.max(-10, Math.min(10, value));
  if (flat.length && vertical.length) {
    offset = limit(mean(flat.map(pair => pair.measured - pair.model)));
    // Positive: the slab lets more through than the book value says.
    slabFit = Math.max(-15, Math.min(15, mean(vertical.map(pair => (pair.measured - pair.model - offset) / pair.slabs))));
    coverage.slabFit[band] = slabFit;
  } else {
    offset = limit(mean(pairs.map(pair => pair.measured - pair.model)));
  }
  const basis = (flat.length ? flat : pairs).map(pair => pair.measured - pair.model);
  const unclamped = mean(basis);
  // Links that disagree with each other by more than 12 dB can't both be
  // right about the plan, so no correction is better than a wrong one.
  const spread = Math.max(...basis) - Math.min(...basis);
  const unreliable = basis.length > 1 && spread > 12;
  if (unreliable) {
    offset = 0;
    slabFit = null;
    coverage.slabFit[band] = 0;
  }
  for (const pair of pairs) pair.model += pair.slabs * (slabFit || 0);
  const rms = Math.sqrt(mean(pairs.map(pair => (pair.measured - pair.model - offset) ** 2)));
  return { pairs, offset, rms, slabFit, limited: !unreliable && Math.abs(unclamped) > 10, unreliable, spread };
}

function predict(floor, x, y, band, txs, offset) {
  let best = null;
  for (const tx of txs) {
    const value = rawSignal(tx, floor, x, y, band);
    if (value !== null && (!best || value > best.raw)) best = { raw: value, tx };
  }
  // The offset is the same for every node on a band, so it is added once, after choosing.
  return best && { dbm: best.raw + offset, tx: best.tx };
}

function qualityColour(value, stops = QUALITY) {
  if (value >= stops[0].at) return [...stops[0].rgb, 165];
  for (let i = 1; i < stops.length; i += 1) {
    if (value >= stops[i].at) {
      const a = stops[i - 1];
      const b = stops[i];
      const t = (value - b.at) / (a.at - b.at);
      return [0, 1, 2].map(k => Math.round(b.rgb[k] + (a.rgb[k] - b.rgb[k]) * t)).concat(165);
    }
  }
  // Below the last stop: grey "no usable link" for backhaul, nothing for clients.
  return stops === QUALITY ? [0, 0, 0, 0] : [110, 112, 120, 120];
}

function ssidOffEverywhere(band) {
  const radios = Object.values(snapshot?.privileged?.nodes || {}).map(node => node?.bands?.[band]).filter(Boolean);
  return radios.length > 0 && radios.every(radio => radio.ssid_enabled === false);
}

// Each placed node's live uplink on this band: measured from the device,
// predicted from the plan, both as RSSI and PHY rate.
function uplinks(band, offset) {
  const live = snapshot?.privileged?.nodes || {};
  const placed = coverage.draft?.nodes || {};
  const byBssid = new Map();
  for (const [name, node] of Object.entries(live)) {
    const bssid = node?.backhaul?.aps?.[band];
    if (bssid) byBssid.set(bssid.toUpperCase(), name);
  }
  const rows = [];
  for (const [name, node] of Object.entries(live)) {
    const link = node?.backhaul?.links?.[band];
    if (!link?.bssid || !placed[name]) continue;
    const from = byBssid.get(link.bssid.toUpperCase());
    if (!from || !placed[from]) continue;
    const txFloor = floorById(placed[from].floor);
    const rxFloor = floorById(placed[name].floor);
    if (!txFloor || !rxFloor) continue;
    const raw = rawSignal({ x: placed[from].x, y: placed[from].y, floor: txFloor }, rxFloor, placed[name].x, placed[name].y, band);
    const predicted = raw === null ? null : raw + offset;
    rows.push({
      from, to: name, carrying: node.backhaul?.band === band, share: link.share_pct,
      measured: Number.isFinite(link.rssi) ? link.rssi : null, measuredRate: parseFloat(link.rate) || null,
      predicted, predictedRate: predicted === null ? null : estimateRate(predicted, band, noiseFor(band, name)),
      a: { ...placed[from], floor: txFloor }, b: { ...placed[name], floor: rxFloor },
    });
  }
  return rows;
}

function testNodeUplinks(band, offset) {
  const rows = [];
  const saved = coverage.mode;
  coverage.mode = "backhaul";
  const sources = transmitters(band);
  coverage.mode = saved;
  for (const spot of coverage.draft?.virtual || []) {
    const floor = floorById(spot.floor);
    const best = floor && predict(floor, spot.x, spot.y, band, sources, offset);
    if (best) rows.push({ label: spot.label, from: best.tx.name, predicted: best.dbm, predictedRate: estimateRate(best.dbm, band) });
  }
  return rows;
}

/* ── data ──────────────────────────────────────────────── */
async function loadPlan() {
  coverage.loading = true;
  try {
    const response = await fetch("/api/plan", { cache: "no-store", signal: AbortSignal.timeout(5000) });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    coverage.plan = data.plan;
    coverage.error = data.error || "";
    coverage.saved = data.placement || { version: 1, scales: {}, nodes: {}, virtual: [] };
    coverage.draft = clone(coverage.saved);
    coverage.dirty = false;
    wallsChanged();
  } catch (error) {
    coverage.error = `Couldn't load the floor plans: ${error.message}`;
  } finally {
    coverage.loading = false;
    coverage.loaded = true;
    renderCoverage(true);
  }
}

async function savePlacement() {
  coverage.message = "Saving…";
  coverage.messageState = "pending";
  renderCoverage(true);
  try {
    const response = await fetch("/api/plan/placement", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(coverage.draft),
    });
    const reply = await response.json().catch(() => ({}));
    if (!response.ok || !reply.ok) throw new Error(reply.error || `HTTP ${response.status}`);
    coverage.saved = reply.placement;
    coverage.draft = clone(reply.placement);
    coverage.dirty = false;
    coverage.editing = false;
    coverage.selected = null;
    coverage.wallTool = null;
    coverage.doorTool = null;
    wallsChanged();
    coverage.message = "Placement saved.";
    coverage.messageState = "ok";
  } catch (error) {
    coverage.message = `Placement not saved: ${error.message}`;
    coverage.messageState = "error";
  }
  renderCoverage(true);
}

function changed() {
  coverage.dirty = true;
  coverage.message = "";
}

function plannerButton(label, action) {
  const button = element("button", "ghost", label);
  button.type = "button";
  button.disabled = coverage.savingLayout;
  button.addEventListener("click", action);
  return button;
}

async function saveLayout(path, type, body, success) {
  if (coverage.savingLayout) return false;
  coverage.savingLayout = true;
  coverage.message = "Saving floor plan…";
  coverage.messageState = "pending";
  renderCoverage(true);
  try {
    const response = await fetch(path, {
      method: "POST", headers: { "Content-Type": type }, body,
      signal: AbortSignal.timeout(15000),
    });
    const reply = await response.json().catch(() => ({}));
    if (!response.ok || !reply.ok) throw new Error(reply.error || `HTTP ${response.status}`);
    coverage.plan = reply.plan;
    coverage.message = success;
    coverage.messageState = "ok";
    wallsChanged();
    return true;
  } catch (error) {
    coverage.message = error.message;
    coverage.messageState = "error";
    return false;
  } finally {
    coverage.savingLayout = false;
    renderCoverage(true);
  }
}

function editLayout(edit, success) {
  return saveLayout("/api/plan/layout", "application/json", JSON.stringify(edit), success);
}

function addFloorDialog(trigger) {
  const dialog = element("dialog", "floor-dialog");
  dialog.setAttribute("aria-labelledby", "add-floor-title");
  const title = element("h2", "", "Add floor");
  title.id = "add-floor-title";
  const form = element("form", "floor-form");
  const floors = coverage.plan?.floors || [];
  const levels = new Set(floors.map(floor => floor.level));
  let nextLevel = 0;
  while (levels.has(nextLevel)) nextLevel++;
  const fields = [
    ["name", "Floor name", "text", "", {}],
    ["level", "Level (ground = 0)", "number", nextLevel, { min: -5, max: 20, step: 1 }],
    ["width", "Canvas width (px)", "number", 1000, { min: 50, max: 8192, step: 1 }],
    ["height", "Canvas height (px)", "number", 700, { min: 50, max: 8192, step: 1 }],
    ["height_m", "Floor-to-floor height (m)", "number", 2.8, { min: 2, max: 10, step: 0.1 }],
  ];
  const inputs = {};
  for (const [key, label, type, value, limits] of fields) {
    const field = element("label", "", label);
    const input = element("input", "");
    Object.assign(input, { type, value, required: true }, limits);
    if (type === "text") input.maxLength = 64;
    inputs[key] = input;
    field.append(input);
    form.append(field);
  }
  const status = element("p", "floor-form-status");
  status.setAttribute("role", "status");
  const actions = element("div", "coverage-actions");
  const cancel = plannerButton("Cancel", () => dialog.close());
  const submit = element("button", "", "Create floor");
  submit.type = "submit";
  actions.append(cancel, submit);
  form.append(status, actions);
  dialog.append(title, form);
  dialog.addEventListener("close", () => {
    dialog.remove();
    (trigger.isConnected ? trigger : coverage.root.querySelector(".add-floor"))?.focus();
  });
  dialog.addEventListener("cancel", event => {
    if (coverage.savingLayout) event.preventDefault();
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (coverage.savingLayout) return;
    submit.disabled = cancel.disabled = true;
    status.textContent = "Saving floor…";
    const edit = { action: "add_floor" };
    for (const [key, input] of Object.entries(inputs)) {
      edit[key] = input.type === "number" ? input.valueAsNumber : input.value.trim();
    }
    if (await editLayout(edit, "Floor added.")) dialog.close();
    else {
      status.textContent = coverage.message;
      submit.disabled = cancel.disabled = false;
    }
  });
  document.body.append(dialog);
  dialog.showModal();
  inputs.name.focus();
}

function addFloorButton() {
  const button = plannerButton("Add floor", () => addFloorDialog(button));
  button.classList.add("add-floor");
  button.disabled ||= Boolean(coverage.roomTool) || (coverage.plan?.floors.length || 0) >= 8;
  return button;
}

function layoutMessage() {
  const status = element("p", "action-result", coverage.message);
  status.dataset.state = coverage.messageState;
  status.setAttribute("role", "status");
  return status;
}

/* ── rendering ─────────────────────────────────────────── */
function renderCoverage(force = false) {
  const root = document.getElementById("coverage-root");
  if (!root || root.offsetParent === null) return;
  coverage.root = root;
  if (!coverage.loaded) {
    if (!coverage.loading) loadPlan();
    root.replaceChildren(element("p", "value-line muted", "Loading floor plans…"));
    return;
  }
  if ((coverage.drag || coverage.editing || coverage.roomTool || coverage.savingLayout) && !force) {
    // Mid-edit: keep the DOM (and anything typed), just repaint with fresh data.
    if (coverage.plan) scheduleRepaint();
    return;
  }
  if (!coverage.plan) {
    const box = element("div", "setting");
    box.append(element("h2", "setting-label", "No floor plans"));
    const body = element("div", "setting-body");
    body.append(element("p", "value-line", coverage.error ||
      "Create a blank floor to draw rooms or use a plan image as a background."));
    if (!coverage.error) body.append(addFloorButton());
    if (coverage.message) body.append(layoutMessage());
    box.append(body);
    root.replaceChildren(box);
    return;
  }
  const band = coverage.band;
  const txs = transmitters(band);
  const cal = calibration(band);
  root.replaceChildren(toolbar(), ...notices(band, txs), floorsGrid(band, txs, cal.offset),
    legend(), ...(coverage.plan.floors.length > 1 ? [slabRows()] : []),
    ...(coverage.editing ? [placementTable()] : []), ...calibrationRows(cal));
  requestAnimationFrame(() => paintAll(band, txs, cal.offset));
}

function toolbar() {
  const bar = element("div", "toolbar coverage-toolbar");
  const modes = element("div", "segmented");
  modes.setAttribute("role", "group");
  modes.setAttribute("aria-label", "What to simulate");
  for (const [mode, text] of [["backhaul", "Between nodes"], ["clients", "To clients"]]) {
    const button = element("button", "", text);
    button.type = "button";
    button.setAttribute("aria-pressed", String(coverage.mode === mode));
    button.addEventListener("click", () => { coverage.mode = mode; renderCoverage(true); });
    modes.append(button);
  }
  const group = element("div", "segmented");
  group.setAttribute("role", "group");
  group.setAttribute("aria-label", "Band");
  for (const band of BANDS) {
    const button = element("button", "", `${band} GHz`);
    button.type = "button";
    button.dataset.band = band;
    button.setAttribute("aria-pressed", String(coverage.band === band));
    button.addEventListener("click", () => {
      coverage.band = band;
      // A band whose SSID is off everywhere only carries backhaul.
      if (ssidOffEverywhere(band)) coverage.mode = "backhaul";
      renderCoverage(true);
    });
    group.append(button);
  }
  bar.append(modes, group);
  const actions = element("div", "coverage-actions");
  if (coverage.editing) {
    const scale = element("button", "ghost", coverage.scaleTool ? "Cancel scale" : "Set scale");
    scale.type = "button";
    scale.addEventListener("click", () => {
      coverage.scaleTool = coverage.scaleTool ? null : { floor: null, points: [] };
      coverage.placing = null;
      coverage.wallTool = null;
      renderCoverage(true);
    });
    const door = element("button", "ghost", coverage.doorTool ? "Stop adding doors" : "Add door");
    door.type = "button";
    door.setAttribute("aria-pressed", String(Boolean(coverage.doorTool)));
    door.addEventListener("click", () => {
      coverage.doorTool = coverage.doorTool ? null : { floor: null, start: null, line: null };
      coverage.wallTool = null;
      coverage.scaleTool = null;
      coverage.placing = null;
      coverage.selected = null;
      renderCoverage(true);
    });
    const draw = element("button", "ghost", coverage.wallTool ? "Stop drawing" : "Draw wall");
    draw.type = "button";
    draw.setAttribute("aria-pressed", String(Boolean(coverage.wallTool)));
    draw.addEventListener("click", () => {
      coverage.wallTool = coverage.wallTool ? null : { floor: null, start: null };
      coverage.doorTool = null;
      coverage.scaleTool = null;
      coverage.placing = null;
      coverage.selected = null;
      renderCoverage(true);
    });
    const add = element("button", "ghost", "Add test node");
    add.type = "button";
    add.disabled = (coverage.draft.virtual || []).length >= 8;
    add.addEventListener("click", () => {
      const id = `test-${Date.now().toString(36)}`;
      coverage.placing = { virtual: id, label: `Test node ${(coverage.draft.virtual || []).length + 1}` };
      coverage.scaleTool = null;
      coverage.message = "Click on a floor to drop the test node.";
      coverage.messageState = "pending";
      renderCoverage(true);
    });
    const discard = element("button", "ghost", "Discard");
    discard.type = "button";
    discard.addEventListener("click", () => {
      coverage.draft = clone(coverage.saved);
      coverage.dirty = false;
      coverage.editing = false;
      coverage.scaleTool = null;
      coverage.placing = null;
      coverage.wallTool = null;
      coverage.doorTool = null;
      coverage.selected = null;
      wallsChanged();
      coverage.message = "";
      renderCoverage(true);
    });
    const save = element("button", "", "Save placement");
    save.type = "button";
    save.disabled = !coverage.dirty;
    save.addEventListener("click", savePlacement);
    actions.append(scale, draw, door, add, discard, save);
  } else {
    const edit = element("button", "ghost", "Edit placement");
    edit.type = "button";
    edit.addEventListener("click", () => { coverage.editing = true; coverage.message = ""; renderCoverage(true); });
    edit.disabled = Boolean(coverage.roomTool) || coverage.savingLayout;
    actions.append(addFloorButton(), edit);
  }
  bar.append(actions);
  return bar;
}

function notices(band, txs) {
  const list = [];
  const live = snapshot?.privileged?.nodes || {};
  const firstLayout = coverage.plan.floors[0];
  if (!unitsPerMetre(firstLayout)) {
    list.push(element("p", "banner", coverage.editing
      ? "Set the scale: choose Set scale, click two points on a plan whose real distance you know, then enter it."
      : "The plan has no scale yet. Choose Edit placement, then Set scale."));
  }
  if (coverage.scaleTool) {
    const tool = coverage.scaleTool;
    if (tool.points.length < 2) {
      list.push(element("p", "banner info", tool.points.length
        ? "Click the second point." : "Click the first point, for example one end of an outer wall."));
    } else {
      const form = element("form", "scale-form");
      const field = element("label", "", "Real distance between the points ");
      const input = element("input");
      input.type = "number";
      input.min = "0.2";
      input.max = "500";
      input.step = "0.01";
      input.required = true;
      input.placeholder = "metres";
      field.append(input, " m");
      const apply = element("button", "", "Apply scale");
      apply.type = "submit";
      form.append(field, apply);
      form.addEventListener("submit", event => {
        event.preventDefault();
        const metres = Number(input.value);
        const floor = floorById(tool.floor);
        const [a, b] = tool.points;
        const units = Math.hypot(b[0] - a[0], b[1] - a[1]);
        if (!floor || !(metres > 0) || units < 5) return;
        coverage.draft.scales[floor.layout] = Math.round(units / metres * 1000) / 1000;
        coverage.scaleTool = null;
        changed();
        renderCoverage(true);
      });
      list.push(form);
      requestAnimationFrame(() => input.focus());
    }
  }
  if (coverage.placing) {
    list.push(element("p", "banner info", `Click on a floor to place ${coverage.placing.label}.`));
  }
  if (coverage.wallTool) {
    list.push(element("p", "banner info", coverage.wallTool.start
      ? "Click where the wall ends. Each wall starts where the last one ended; choose Stop drawing when done."
      : "Click where the new wall starts."));
  }
  if (coverage.doorTool) {
    list.push(element("p", "banner info", coverage.doorTool.start
      ? "Click the other side of the door. It stays on the same wall line, so it can span a doorway."
      : "Click one side of the door, on or next to its wall."));
  }
  if (coverage.editing && coverage.selected) list.push(materialPicker());
  else if (coverage.editing && !coverage.placing && !coverage.scaleTool && !coverage.wallTool && !coverage.doorTool) {
    list.push(element("p", "value-line muted mode-help",
      "Drag nodes to move them. Click a wall, door, the chimney or another object to change it. " +
      "Draw wall and Add door fill in what the plan is missing."));
  }
  if (ssidOffEverywhere(band)) {
    list.push(element("p", "banner info", coverage.mode === "backhaul"
      ? `The ${band} GHz Wi-Fi network is off for clients, so this band carries only backhaul between the nodes.`
      : `Clients can't join on ${band} GHz: its Wi-Fi network is off on every node. Choose Between nodes to plan the backhaul.`));
  }
  if (coverage.mode === "backhaul") {
    list.push(element("p", "value-line muted mode-help", coverage.focus
      ? `Where ${label(coverage.focus)} could sit: the colour is the link it would get from the best other node. Select it again to show every node.`
      : "The colour is the link a node placed there would get from the best placed node. Select or drag a node to see where it could move."));
  }
  if (!txs.length && unitsPerMetre(firstLayout)) {
    list.push(element("p", "banner info", "Place nodes on the plan to see predicted coverage."));
  }
  if (coverage.message) list.push(layoutMessage());
  return list;
}

const MATERIAL_NAMES = {
  drywall: "Gypsum / drywall on studs", wood: "Wood panel or log", glass: "Glass", brick: "Brick",
  concrete: "Concrete", metal: "Metal", wood_frame_exterior: "Outer wall, timber frame",
  exterior: "Outer wall, masonry or concrete", masonry: "Masonry (stone, fireplace)", chimney: "Chimney",
  water: "Water (aquarium, boiler)", none: "Ignore (drawing only)",
  wood_pugging: "Wood joists with pugging or a concrete layer", reinforced_concrete: "Reinforced concrete",
};

const DOOR_NAMES = {
  interior: "Interior door (hollow core)", solid_wood: "Solid wood or outer door",
  glass: "Glass door", fire: "Fire door (EI30, solid core)", metal: "Steel door",
};

function doorPicker() {
  const { floor: floorId, index } = coverage.selected;
  const door = coverage.draft.doors?.[floorId]?.[index];
  if (!door) {
    coverage.selected = null;
    return element("span");
  }
  const row = element("div", "scale-form material-picker");
  const field = element("label", "", `Door ${index + 1} is `);
  const select = element("select");
  for (const [value, text] of Object.entries(DOOR_NAMES)) {
    const option = element("option", "", text);
    option.value = value;
    select.append(option);
  }
  select.value = door.material;
  select.addEventListener("change", () => { door.material = select.value; changed(); renderCoverage(true); });
  field.append(select);
  const openField = element("label", "mask-toggle");
  const open = element("input");
  open.type = "checkbox";
  open.checked = Boolean(door.open);
  open.addEventListener("change", () => { door.open = open.checked; changed(); renderCoverage(true); });
  openField.append(open, " Usually open");
  const i = BAND_INDEX[coverage.band];
  const note = element("span", "muted", door.open ? "0 dB while open"
    : `${DOOR_LOSS[door.material][i]} dB closed at ${coverage.band} GHz`);
  const remove = element("button", "ghost danger-text", "Delete door");
  remove.type = "button";
  remove.addEventListener("click", () => {
    coverage.draft.doors[floorId].splice(index, 1);
    coverage.selected = null;
    wallsChanged();
    changed();
    renderCoverage(true);
  });
  const done = element("button", "ghost", "Done");
  done.type = "button";
  done.addEventListener("click", () => { coverage.selected = null; renderCoverage(true); });
  row.append(field, openField, note, remove, done);
  requestAnimationFrame(() => select.focus());
  return row;
}

function materialPicker() {
  if (coverage.selected?.kind === "door") return doorPicker();
  const { kind, floor: floorId, layout: layoutId, index } = coverage.selected;
  const layout = coverage.plan.layouts[layoutId];
  const added = kind === "added" ? coverage.draft.added_walls?.[floorId]?.[index] : null;
  if (kind === "added" && !added) {
    coverage.selected = null;
    return element("span");
  }
  const base = added || (kind === "walls" ? layout.walls[index] : layout.obstacles[index]);
  const name = added ? `Drawn wall ${index + 1}` : kind === "walls" ? `Wall ${index + 1}` : base.name;
  const options = kind === "obstacles" ? Object.keys(MODEL.obstacle) : Object.keys(MODEL.wall);
  const current = added ? added.material : coverage.draft[kind]?.[floorId]?.[String(index)] || base.material;
  const row = element("div", "scale-form material-picker");
  const field = element("label", "", `${name} is made of `);
  const select = element("select");
  for (const material of options) {
    const option = element("option", "", MATERIAL_NAMES[material] || material);
    option.value = material;
    select.append(option);
  }
  select.value = current;
  select.addEventListener("change", () => {
    if (added) {
      added.material = select.value;
    } else {
      coverage.draft[kind] = coverage.draft[kind] || {};
      coverage.draft[kind][floorId] = coverage.draft[kind][floorId] || {};
      if (select.value === base.material) delete coverage.draft[kind][floorId][String(index)];
      else coverage.draft[kind][floorId][String(index)] = select.value;
    }
    changed();
    renderCoverage(true);
  });
  field.append(select);
  const i = BAND_INDEX[coverage.band];
  const table = kind === "obstacles" ? MODEL.obstacle : MODEL.wall;
  const note = element("span", "muted", `${table[current][i]} dB at ${coverage.band} GHz` +
    (kind === "obstacles" ? " to pass through it" : " per crossing"));
  const done = element("button", "ghost", "Done");
  done.type = "button";
  done.addEventListener("click", () => { coverage.selected = null; renderCoverage(true); });
  row.append(field, note);
  if (added) {
    const remove = element("button", "ghost danger-text", "Delete wall");
    remove.type = "button";
    remove.addEventListener("click", () => {
      coverage.draft.added_walls[floorId].splice(index, 1);
      coverage.selected = null;
      wallsChanged();
      changed();
      renderCoverage(true);
    });
    row.append(remove);
  }
  row.append(done);
  requestAnimationFrame(() => select.focus());
  return row;
}

const SLAB_NAMES = {
  none: "Nothing (open, mezzanine)", wood: "Wooden joists",
  wood_pugging: "Wood joists with pugging or a concrete layer", concrete: "Concrete slab",
  reinforced_concrete: "Reinforced concrete slab",
};

function slabRows() {
  const box = element("div", "setting");
  box.append(element("h2", "setting-label", "Floor separation"));
  const body = element("div", "setting-body slab-list");
  const floors = [...coverage.plan.floors].sort((a, b) => a.level - b.level);
  for (const floor of floors.slice(1)) {
    const below = floors.filter(other => other.level < floor.level).pop();
    const row = element("label", "slab-row", `Between ${below ? below.name : "the floor below"} and ${floor.name} `);
    const select = element("select");
    for (const slab of Object.keys(MODEL.slab)) {
      const option = element("option", "", SLAB_NAMES[slab] || slab.replace("_", " "));
      option.value = slab;
      select.append(option);
    }
    select.value = slabOf(floor);
    select.addEventListener("change", () => {
      coverage.draft.slabs = coverage.draft.slabs || {};
      if (select.value === (floor.slab || "concrete")) delete coverage.draft.slabs[floor.id];
      else coverage.draft.slabs[floor.id] = select.value;
      // A change here starts an edit, so Save and Discard are on screen.
      coverage.editing = true;
      changed();
      renderCoverage(true);
    });
    row.append(select);
    body.append(row);
  }
  box.append(body);
  return box;
}

function floorsGrid(band, txs, offset) {
  const grid = element("div", "floor-grid");
  for (const floor of coverage.plan.floors) grid.append(floorCard(floor, band, txs, offset));
  return grid;
}

function startRoom(floor) {
  coverage.roomTool = { floor: floor.id, points: [], name: "", cursor: null };
  coverage.message = "";
  renderCoverage(true);
  coverage.root.querySelector(".room-form input")?.focus();
}

function roomForm(tool) {
  const form = element("form", "room-form");
  const label = element("label", "", "Room name");
  const name = element("input", "");
  Object.assign(name, { type: "text", value: tool.name, maxLength: 64, required: true });
  name.addEventListener("input", () => { tool.name = name.value; });
  label.append(name);
  const save = element("button", "", "Save room");
  save.type = "submit";
  save.disabled = coverage.savingLayout || tool.points.length < 3;
  const undo = plannerButton("Undo corner", () => {
    tool.points.pop();
    renderCoverage(true);
    focusRoomMap(tool.floor);
  });
  undo.disabled ||= !tool.points.length;
  const cancel = plannerButton("Cancel room", () => {
    coverage.roomTool = null;
    coverage.message = "";
    renderCoverage(true);
    coverage.root.querySelector(`.floor-card[data-floor="${tool.floor}"] .add-room`)?.focus();
  });
  const help = element("p", "muted", "Select the room corners in order. Use the arrow keys and Enter to place corners with the keyboard.");
  help.id = "room-map-help";
  const corners = element("span", "muted", `${tool.points.length} of 32 corners`);
  corners.setAttribute("role", "status");
  form.append(help, label, corners, undo, cancel, save);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (await editLayout({ action: "add_room", floor: tool.floor, name: tool.name,
      points: tool.points }, "Room added.")) {
      coverage.roomTool = null;
      renderCoverage(true);
      coverage.root.querySelector(`.floor-card[data-floor="${tool.floor}"] .add-room`)?.focus();
    }
  });
  return form;
}

function floorEditor(floor) {
  const actions = element("div", "floor-editor coverage-actions");
  const room = plannerButton("Draw room", () => startRoom(floor));
  room.classList.add("add-room");
  actions.append(room);
  const file = element("input", "");
  file.type = "file";
  file.accept = "image/png,image/jpeg";
  file.hidden = true;
  const upload = plannerButton(floor.background || layoutOf(floor).image ? "Replace image" : "Upload image",
    () => file.click());
  file.addEventListener("change", async () => {
    const image = file.files[0];
    file.value = "";
    if (!image || coverage.roomTool || coverage.editing || coverage.savingLayout) return;
    if (!["image/png", "image/jpeg"].includes(image.type) || image.size > 4 * 1024 * 1024) {
      coverage.message = "Choose a PNG or JPEG image up to 4 MiB.";
      coverage.messageState = "error";
      renderCoverage(true);
      return;
    }
    try {
      const bitmap = await createImageBitmap(image);
      bitmap.close();
    } catch {
      coverage.message = "The selected image could not be opened.";
      coverage.messageState = "error";
      renderCoverage(true);
      return;
    }
    if (!coverage.roomTool && !coverage.editing) {
      await saveLayout(`/api/plan/background/${encodeURIComponent(floor.id)}`, image.type, image, "Plan image saved.");
    }
  });
  actions.append(file, upload);
  if (floor.added_rooms?.length) {
    const details = element("details", "floor-rooms");
    details.append(element("summary", "", "Manage rooms"));
    const list = element("ul", "");
    for (const room of floor.added_rooms) {
      const item = element("li", "");
      const remove = plannerButton("Remove", () => editLayout({
        action: "remove_room", floor: floor.id, room: room.id,
      }, "Room removed."));
      remove.setAttribute("aria-label", `Remove ${room.name}`);
      item.append(element("span", "", room.name), remove);
      list.append(item);
    }
    details.append(list);
    actions.append(details);
  }
  return actions;
}

function focusRoomMap(floorId) {
  coverage.root.querySelector(`.floor-card[data-floor="${floorId}"] .floor-stage`)?.focus();
}

function addRoomCorner(tool, point) {
  if (coverage.savingLayout || tool.points.length >= 32) return;
  if (tool.points.some(([x, y]) => Math.hypot(x - point[0], y - point[1]) < 1)) return;
  tool.points.push(point);
  tool.cursor = point;
  renderCoverage(true);
  focusRoomMap(tool.floor);
}

function floorCard(floor, band, txs, offset) {
  const layout = layoutOf(floor);
  const rooms = [...(layout.rooms || []), ...(floor.added_rooms || [])];
  const roomTool = coverage.roomTool?.floor === floor.id ? coverage.roomTool : null;
  const [w, h] = layout.size;
  const card = element("section", "floor-card");
  card.dataset.floor = floor.id;
  const head = element("header", "floor-head");
  head.append(element("h3", "", floor.name));
  const stat = element("span", "floor-stat");
  stat.dataset.role = "stat";
  head.append(stat);
  card.append(head);
  const stage = element("div", "floor-stage");
  stage.style.aspectRatio = `${w} / ${h}`;
  if (coverage.editing || roomTool) stage.classList.add("editing");
  const base = svgEl("svg", { viewBox: `0 0 ${w} ${h}`, class: "plan-base", "aria-hidden": "true" });
  if (floor.background || layout.image) {
    const href = floor.background ? `/api/plan/background/${encodeURIComponent(floor.id)}`
      : `/api/plan/image/${encodeURIComponent(layout.image)}`;
    base.append(svgEl("image", { href, width: w, height: h, preserveAspectRatio: "xMidYMid meet" }));
  }
  if (layout.outline && !floor.background && !layout.image) {
    base.append(svgEl("path", { d: layout.outline, class: "plan-floor" }));
  }
  for (const room of rooms) base.append(svgEl("path", { d: room.path,
    class: floor.background || layout.image ? "plan-room over-image" : "plan-room" }));
  const canvas = element("canvas", "heat");
  canvas.dataset.floor = floor.id;
  const top = svgEl("svg", { viewBox: `0 0 ${w} ${h}`, class: "plan-top", role: "img",
    "aria-label": `${floor.name} floor plan with node positions` });
  const pick = (kind, index, shape) => {
    const selected = coverage.selected;
    if (selected && selected.kind === kind && selected.floor === floor.id && selected.index === index) {
      shape.classList.add("selected");
    }
    if (!coverage.editing) return;
    const name = kind === "walls" ? `wall ${index + 1}` : kind === "added" ? `drawn wall ${index + 1}`
      : kind === "door" ? `door ${index + 1}` : layout.obstacles[index].name;
    shape.setAttribute("tabindex", "0");
    shape.setAttribute("role", "button");
    shape.setAttribute("aria-label", `Set the material of ${name}`);
    const choose = event => {
      // While placing a node, measuring the scale or drawing, clicks belong to the plan.
      if (coverage.placing || coverage.scaleTool || coverage.wallTool || coverage.doorTool) return;
      event.stopPropagation();
      coverage.selected = { kind, floor: floor.id, layout: floor.layout, index };
      renderCoverage(true);
    };
    shape.addEventListener("click", choose);
    shape.addEventListener("keydown", event => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); choose(event); }
    });
  };
  (layout.obstacles || []).forEach((item, index) => {
    const material = coverage.draft?.obstacles?.[floor.id]?.[String(index)] || item.material;
    const shape = svgEl("path", { d: item.path, class: `plan-obstacle obstacle-${material}` });
    shape.append(svgEl("title", {}, `${item.name}: ${material.replace("_", " ")}`));
    pick("obstacles", index, shape);
    top.append(shape);
  });
  (layout.walls || []).forEach((wall, index) => {
    const material = coverage.draft?.walls?.[floor.id]?.[String(index)] || wall.material;
    top.append(svgEl("path", { d: wall.path, class: `plan-wall material-${material}` }));
    if (coverage.editing || coverage.selected?.kind === "walls") {
      // A wide invisible stroke makes thin walls easy to click.
      const hit = svgEl("path", { d: wall.path, class: "wall-hit" });
      hit.append(svgEl("title", {}, `Wall ${index + 1}: ${material}`));
      pick("walls", index, hit);
      top.append(hit);
    }
  });
  (coverage.draft?.added_walls?.[floor.id] || []).forEach((wall, index) => {
    top.append(svgEl("path", { d: wall.path, class: `plan-wall added material-${wall.material}` }));
    const hit = svgEl("path", { d: wall.path, class: "wall-hit" });
    hit.append(svgEl("title", {}, `Drawn wall ${index + 1}: ${wall.material}`));
    pick("added", index, hit);
    top.append(hit);
  });
  if (layout.outline) top.append(svgEl("path", { d: layout.outline, class: "plan-outline" }));
  // Doors on top of walls: a gap in the wall colour, then the door leaf.
  const drawDoor = (door, editable, index) => {
    top.append(svgEl("path", { d: door.path, class: "door-gap" }));
    top.append(svgEl("path", { d: door.path, class: `door ${door.open ? "open" : "closed"} door-${door.material}` }));
    if (!editable) return;
    const hit = svgEl("path", { d: door.path, class: "wall-hit door-hit" });
    hit.append(svgEl("title", {}, `Door ${index + 1}: ${door.open ? "open" : "closed"}, ${door.material.replace("_", " ")}`));
    pick("door", index, hit);
    top.append(hit);
  };
  (layout.doors || []).forEach(door => drawDoor(door, false));
  (coverage.draft?.doors?.[floor.id] || []).forEach((door, index) => drawDoor(door, true, index));
  const doorTool = coverage.doorTool;
  if (doorTool?.floor === floor.id && doorTool.start) {
    top.append(svgEl("circle", { cx: doorTool.start[0], cy: doorTool.start[1], r: w / 140, class: "scale-point" }));
  }
  const wallTool = coverage.wallTool;
  if (wallTool?.floor === floor.id && wallTool.start) {
    top.append(svgEl("circle", { cx: wallTool.start[0], cy: wallTool.start[1], r: w / 140, class: "scale-point" }));
  }
  const fontSize = Math.max(10, w / 52);
  for (const room of rooms) {
    const [x, y] = roomLabel(room);
    top.append(svgEl("text", { x, y, class: "plan-label", "font-size": fontSize, "text-anchor": "middle" }, room.name));
  }
  const tool = coverage.scaleTool;
  if (tool && tool.floor === floor.id && tool.points.length) {
    const [a, b] = tool.points;
    if (b) top.append(svgEl("line", { x1: a[0], y1: a[1], x2: b[0], y2: b[1], class: "scale-line" }));
    for (const p of tool.points) top.append(svgEl("circle", { cx: p[0], cy: p[1], r: w / 160, class: "scale-point" }));
  }
  if (coverage.mode === "backhaul") top.append(linkLayer(floor, band, offset, w));
  const markerLayer = svgEl("g", { class: "markers" });
  for (const marker of markersFor(floor, band)) markerLayer.append(markerElement(marker, floor, w));
  top.append(markerLayer);
  if (roomTool) {
    stage.tabIndex = 0;
    stage.setAttribute("aria-label", `Draw a room on ${floor.name}`);
    stage.setAttribute("aria-describedby", "room-map-help");
    const points = roomTool.points.map(point => point.join(",")).join(" ");
    top.append(svgEl(roomTool.points.length > 2 ? "polygon" : "polyline", { points, class: "room-preview" }));
    for (const [cx, cy] of roomTool.points) {
      top.append(svgEl("circle", { cx, cy, r: w / 160, class: "scale-point" }));
    }
    const [cx, cy] = roomTool.cursor || [w / 2, h / 2];
    top.append(svgEl("circle", { cx, cy, r: w / 85, class: "room-cursor" }));
    stage.addEventListener("keydown", event => {
      const [x, y] = roomTool.cursor || [w / 2, h / 2];
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        addRoomCorner(roomTool, [x, y]);
        return;
      }
      const step = event.shiftKey ? 1 : Math.max(2, Math.round(w / 50));
      const moves = { ArrowLeft: [-step, 0], ArrowRight: [step, 0],
        ArrowUp: [0, -step], ArrowDown: [0, step] };
      const delta = moves[event.key];
      if (!delta) return;
      event.preventDefault();
      roomTool.cursor = clampPoint(floor, [x + delta[0], y + delta[1]]);
      const cursor = top.querySelector(".room-cursor");
      cursor.setAttribute("cx", roomTool.cursor[0]);
      cursor.setAttribute("cy", roomTool.cursor[1]);
    });
  }
  stage.append(base, canvas, top);
  const probe = element("p", "probe muted", " ");
  probe.setAttribute("aria-live", "off");
  stage.addEventListener("pointermove", event => probeAt(event, floor, top, probe));
  stage.addEventListener("pointerleave", () => { probe.textContent = " "; });
  stage.addEventListener("click", event => stageClick(event, floor, top));
  if (roomTool) card.append(roomForm(roomTool));
  if (!coverage.editing && !coverage.roomTool) card.append(floorEditor(floor));
  card.append(stage, probe);
  return card;
}

function linkText(row) {
  const predicted = row.predictedRate === null ? "—" : `~${row.predictedRate} Mbps`;
  return row.measuredRate ? `${predicted} · now ${row.measuredRate}` : predicted;
}

function linkLayer(floor, band, offset, width) {
  const layer = svgEl("g", { class: "links" });
  const font = Math.max(10, width / 64);
  const tone = `var(--b${band === "2.4" ? "24" : band})`;
  for (const row of uplinks(band, offset)) {
    const sameFloor = row.a.floor.id === floor.id && row.b.floor.id === floor.id;
    const cls = `uplink${row.carrying ? " carrying" : ""}`;
    if (sameFloor) {
      layer.append(svgEl("line", { x1: row.a.x, y1: row.a.y, x2: row.b.x, y2: row.b.y, class: cls, stroke: tone }));
      layer.append(svgEl("text", { x: (row.a.x + row.b.x) / 2, y: (row.a.y + row.b.y) / 2 - font * 0.6,
        "text-anchor": "middle", class: "uplink-label", "font-size": font }, linkText(row)));
    } else if (row.b.floor.id === floor.id) {
      // Parent on another floor: tag the child with the vertical link.
      const tag = `↕ ${label(row.from)} (${row.a.floor.name}) ${linkText(row)}`;
      // Keep the tag inside the plan near its left or right edge.
      const anchor = row.b.x < width * 0.3 ? "start" : row.b.x > width * 0.7 ? "end" : "middle";
      const x = anchor === "start" ? Math.max(row.b.x - font, font * 0.5) : anchor === "end" ? row.b.x + font : row.b.x;
      layer.append(svgEl("text", { x, y: row.b.y - font * 2.6, "text-anchor": anchor,
        class: `uplink-label${row.carrying ? " carrying" : ""}`, "font-size": font, fill: tone }, tag));
    }
  }
  return layer;
}

function markersFor(floor, band) {
  const live = snapshot?.privileged?.nodes || {};
  const markers = [];
  for (const [name, spot] of Object.entries(coverage.draft?.nodes || {})) {
    if (spot.floor !== floor.id) continue;
    const reach = (snapshot?.nodes || []).find(node => node.name === name);
    markers.push({ key: name, name, text: label(name), x: spot.x, y: spot.y, virtual: false,
      up: reach ? reach.up : null, hasBand: Boolean(live[name]?.bands?.[band]) });
  }
  for (const spot of coverage.draft?.virtual || []) {
    if (spot.floor === floor.id) markers.push({ key: spot.id, name: spot.id, text: spot.label, x: spot.x, y: spot.y, virtual: true, up: null, hasBand: true });
  }
  return markers;
}

function markerElement(marker, floor, width) {
  const r = Math.max(9, width / 62);
  const group = svgEl("g", { class: `marker${marker.virtual ? " virtual" : ""}${marker.hasBand ? "" : " no-band"}`,
    transform: `translate(${marker.x} ${marker.y})` });
  group.dataset.key = marker.key;
  group.append(svgEl("circle", { r: r * 1.9, class: "marker-halo" }));
  group.append(svgEl("circle", { r, class: "marker-body" }));
  group.append(svgEl("circle", { r: r * 0.28, cy: -r * 0.35, class: `marker-led${marker.up === false ? " down" : ""}` }));
  group.append(svgEl("text", { y: r * 2.3, "text-anchor": "middle", class: "marker-label", "font-size": Math.max(10, width / 60) }, marker.text));
  if (coverage.editing) {
    group.setAttribute("tabindex", "0");
    group.setAttribute("role", "button");
    group.setAttribute("aria-label", `Move ${marker.text}. Drag, or use the arrow keys.`);
    group.addEventListener("pointerdown", event => startDrag(event, marker, floor, group));
    group.addEventListener("keydown", event => nudge(event, marker, floor));
  } else if (!coverage.roomTool && coverage.mode === "backhaul" && !marker.virtual) {
    const selected = coverage.focus === marker.key;
    if (selected) group.classList.add("focused");
    group.setAttribute("tabindex", "0");
    group.setAttribute("role", "button");
    group.setAttribute("aria-pressed", String(selected));
    group.setAttribute("aria-label", `${marker.text}: show where it could sit`);
    const toggle = () => {
      coverage.focus = selected ? null : marker.key;
      renderCoverage(true);
      requestAnimationFrame(() => coverage.root?.querySelector(`.marker[data-key="${CSS.escape(marker.key)}"]`)?.focus());
    };
    group.addEventListener("click", event => { event.stopPropagation(); toggle(); });
    group.addEventListener("keydown", event => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); toggle(); }
    });
  } else {
    group.append(svgEl("title", {}, marker.virtual ? `${marker.text} (planned)` : marker.text));
  }
  return group;
}

function legend() {
  const wrap = element("div", "heat-legend");
  const backhaul = coverage.mode === "backhaul";
  const stops = backhaul ? rateStops(coverage.band) : QUALITY;
  wrap.append(element("span", "heat-title", backhaul ? "Estimated link rate (Mbps)" : "Signal strength (RSSI)"));
  // One continuous bar, strong on the left, ticks evenly spaced at each stop.
  const bar = element("div", "heat-bar");
  const last = stops.length - 1;
  bar.style.background = `linear-gradient(90deg, ${stops.map((stop, i) =>
    `rgb(${stop.rgb.join(",")}) ${Math.round(100 * i / last)}%`).join(", ")})`;
  bar.setAttribute("role", "img");
  bar.setAttribute("aria-label", stops.map(stop => `${stop.at}${backhaul ? " Mbps" : " dBm"}${stop.text ? ` ${stop.text}` : ""}`).join(", "));
  const ticks = element("div", "heat-ticks");
  ticks.setAttribute("aria-hidden", "true");
  stops.forEach((stop, i) => {
    const tick = element("span");
    tick.style.left = `${100 * i / last}%`;
    tick.append(element("b", "", backhaul ? `${stop.at}` : `${stop.at} dBm`));
    if (stop.text) tick.append(element("small", "", stop.text));
    ticks.append(tick);
  });
  wrap.append(bar, ticks);
  if (backhaul) {
    wrap.append(element("span", "legend-note",
      `Estimated PHY rate, 2×2 at ${bandWidth(coverage.band)} MHz; grey means no usable link. ` +
      "Lines show Wi-Fi uplinks with predicted and measured rates."));
  }
  return wrap;
}

function placementTable() {
  const box = element("div", "setting");
  box.append(element("h2", "setting-label", "Placement"));
  const body = element("div", "setting-body");
  const table = element("table", "data-table placement-table");
  const head = element("tr");
  for (const title of ["Node", "Floor", "Position", ""]) head.append(element("th", "", title));
  const thead = element("thead");
  thead.append(head);
  const tbody = element("tbody");
  const rows = [
    ...(snapshot?.nodes || []).map(node => ({ key: node.name, text: label(node.name), virtual: false, spot: coverage.draft.nodes[node.name] })),
    ...(coverage.draft.virtual || []).map(spot => ({ key: spot.id, text: spot.label, virtual: true, spot })),
  ];
  for (const row of rows) {
    const tr = element("tr");
    tr.append(element("td", "", row.virtual ? `${row.text} (test)` : row.text));
    const select = element("select");
    select.setAttribute("aria-label", `Floor for ${row.text}`);
    for (const floor of coverage.plan.floors) {
      const option = element("option", "", floor.name);
      option.value = floor.id;
      select.append(option);
    }
    select.value = row.spot?.floor || coverage.plan.floors[0].id;
    select.addEventListener("change", () => {
      if (row.spot) {
        row.spot.floor = select.value;
        changed();
        renderCoverage(true);
      }
    });
    tr.append(cell("td", select));
    tr.append(element("td", "muted", row.spot ? "Placed" : "Not placed"));
    const actions = element("td", "row-actions");
    const place = element("button", "link-button", row.spot ? "Move" : "Place on plan");
    place.type = "button";
    place.addEventListener("click", () => {
      coverage.placing = { node: row.virtual ? null : row.key, virtual: row.virtual ? row.key : null, label: row.text, floor: select.value };
      coverage.scaleTool = null;
      renderCoverage(true);
    });
    actions.append(place);
    if (row.spot || row.virtual) {
      const remove = element("button", "link-button danger-link", "Remove");
      remove.type = "button";
      remove.addEventListener("click", () => {
        if (row.virtual) coverage.draft.virtual = coverage.draft.virtual.filter(item => item.id !== row.key);
        else delete coverage.draft.nodes[row.key];
        changed();
        renderCoverage(true);
      });
      actions.append(remove);
    }
    tr.append(actions);
    tbody.append(tr);
  }
  table.append(thead, tbody);
  body.append(cell("div", table));
  body.firstChild.className = "table-wrap";
  box.append(body);
  return box;
}

function calibrationRows(cal) {
  const band = coverage.band;
  const rows = [];
  const box = element("div", "setting");
  box.append(element("h2", "setting-label", "Calibration"));
  const body = element("div", "setting-body");
  const i = BAND_INDEX[band];
  if (!cal.pairs.length) {
    body.append(element("p", "value-line muted", `No measured ${band} GHz links between placed nodes yet. ` +
      "Place the nodes on the plan and set the scale; each backhaul link then tunes the model."));
  } else {
    let text = cal.unreliable
      ? `The ${cal.pairs.length} measured ${band} GHz links disagree with each other by ${Math.round(cal.spread)} dB ` +
        "against this plan, so no correction is applied. Fix the flagged path below (walls, materials or the node's position) and the map calibrates itself."
      : `${cal.pairs.length} measured ${band} GHz link${cal.pairs.length === 1 ? "" : "s"} shift the model by ` +
        `${cal.offset >= 0 ? "+" : ""}${cal.offset.toFixed(1)} dB.`;
    if (cal.slabFit !== null) {
      const slabFloor = (coverage.plan.floors.find(floor => floor.level > Math.min(...coverage.plan.floors.map(f => f.level))));
      const material = slabFloor ? slabOf(slabFloor) : "concrete";
      const book = MODEL.slab[material][i];
      text += ` Through the floor, the measured links fit ${Math.round(book - cal.slabFit)} dB of slab loss ` +
        `(${SLAB_NAMES[material] || material} is ${book} dB in the model).`;
    }
    text += ` After that, prediction and measurement differ by ±${cal.rms.toFixed(1)} dB on average.`;
    if (cal.limited) {
      text += " The shift is capped at 10 dB: a bigger one means the plan doesn't match the building on a " +
        "flagged path below, so fix that path instead.";
    }
    body.append(element("p", "value-line", text));
    const backhaul = coverage.mode === "backhaul";
    const rowsData = backhaul ? uplinks(band, cal.offset) : cal.pairs;
    const table = element("table", "data-table");
    const head = element("tr");
    const titles = backhaul
      ? ["Uplink", "Node", "Through", "Measured", "Predicted", "Check"]
      : ["Transmitter", "Receiver", "Through", "Measured", "Predicted", "Check"];
    // Measured minus predicted, in dB; beyond 8 dB the plan is probably wrong on that path.
    const check = (measured, predicted) => {
      if (!Number.isFinite(measured) || !Number.isFinite(predicted)) return element("td", "", "");
      const gap = Math.round(measured - predicted);
      if (Math.abs(gap) <= 8) return element("td", "good-text", "Matches");
      return element("td", "warn-text", gap < 0
        ? `${-gap} dB weaker than planned: a heavier wall or object on this path, or the node is boxed in`
        : `${gap} dB stronger than planned: fewer or lighter walls than drawn, or the node sits elsewhere`);
    };
    for (const title of titles) head.append(element("th", "", title));
    const thead = element("thead");
    thead.append(head);
    const tbody = element("tbody");
    for (const row of rowsData) {
      const tr = element("tr");
      const through = backhaul ? slabsBetween(row.a.floor, row.b.floor).length : row.slabs;
      tr.append(element("td", "", label(row.from)), element("td", "", label(row.to)),
        element("td", "", through ? `${through} floor` : "Same floor"));
      if (backhaul) {
        tr.append(element("td", "", row.measured === null ? "—" : `${row.measured} dBm · ${row.measuredRate ?? "—"} Mbps`),
          element("td", "", row.predicted === null ? "—" : `${Math.round(row.predicted)} dBm · ~${row.predictedRate} Mbps`),
          check(row.measured, row.predicted));
        if (row.carrying) tr.classList.add("carrying-row");
      } else {
        tr.append(element("td", "", `${row.measured} dBm`), element("td", "", `${Math.round(row.model + cal.offset)} dBm`),
          check(row.measured, row.model + cal.offset));
      }
      tbody.append(tr);
    }
    if (backhaul) {
      for (const row of testNodeUplinks(band, cal.offset)) {
        const tr = element("tr");
        tr.append(element("td", "", label(row.from)), element("td", "", `${row.label} (test)`), element("td", "", "—"),
          element("td", "", "—"), element("td", "", `${Math.round(row.predicted)} dBm · ~${row.predictedRate} Mbps`),
          element("td", "", ""));
        tbody.append(tr);
      }
    }
    table.append(thead, tbody);
    body.append(cell("div", table));
    body.lastChild.className = "table-wrap";
  }
  box.append(body);
  rows.push(box);
  const model = element("div", "setting");
  model.append(element("h2", "setting-label", "Model"));
  const text = element("div", "setting-body");
  text.append(element("p", "value-line",
    `Predicted, not measured. A multi-wall model: free-space loss over the distance, plus every wall, object and ` +
    `floor on the straight path, each by its material at ${band} GHz. For example gypsum on studs ${MODEL.wall.drywall[i]} dB, ` +
    `a timber-frame outer wall ${MODEL.wall.wood_frame_exterior[i]} dB, brick ${MODEL.wall.brick[i]} dB, the chimney ` +
    `${MODEL.obstacle.chimney[i]} dB, an interior door ${DOOR_LOSS.interior[i]} dB when closed, and your floor separation ` +
    `(${(SLAB_NAMES[slabOf(coverage.plan.floors.find(floor => floor.level > Math.min(...coverage.plan.floors.map(f => f.level)))
      || coverage.plan.floors[0])] || "").toLowerCase()}) ${MODEL.slab[slabOf(coverage.plan.floors.find(floor =>
      floor.level > Math.min(...coverage.plan.floors.map(f => f.level))) || coverage.plan.floors[0])][i]} dB. ` +
    `Transmit power is assumed at ${MODEL.txDbm[band]} dBm; measured links correct the rest. Furniture and people are not modelled.`));
  model.append(text);
  rows.push(model);
  return rows;
}

/* ── painting ──────────────────────────────────────────── */
function paintAll(band, txs, offset) {
  for (const canvas of coverage.root?.querySelectorAll("canvas.heat") || []) {
    paintFloor(canvas, floorById(canvas.dataset.floor), band, txs, offset);
  }
}

function paintFloor(canvas, floor, band, txs, offset) {
  if (!floor) return;
  const layout = layoutOf(floor);
  const [w, h] = layout.size;
  const rect = canvas.getBoundingClientRect();
  if (rect.width <= 0) return;
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(rect.width * dpr);
  canvas.height = Math.round(rect.height * dpr);
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  const stat = canvas.closest(".floor-card")?.querySelector("[data-role=stat]");
  const scale = unitsPerMetre(floor);
  if (!scale || !txs.length) {
    if (stat) stat.textContent = scale ? "" : "No scale";
    return;
  }
  const step = MODEL.cellMetres * scale;
  const cols = Math.max(1, Math.ceil(w / step));
  const rows = Math.max(1, Math.ceil(h / step));
  const small = document.createElement("canvas");
  small.width = cols;
  small.height = rows;
  const smallCtx = small.getContext("2d");
  const image = smallCtx.createImageData(cols, rows);
  const outline = layout.outline ? new Path2D(layout.outline) : null;
  const probe = outline ? document.createElement("canvas").getContext("2d") : null;
  const backhaul = coverage.mode === "backhaul";
  const stops = backhaul ? rateStops(band) : QUALITY;
  // "Good": -67 dBm for clients; half the band's top rate for a backhaul link.
  const goodRate = Math.round(stops[1].at);
  const noise = noiseFor(band);
  let inside = 0;
  let good = 0;
  for (let row = 0; row < rows; row += 1) {
    for (let col = 0; col < cols; col += 1) {
      const x = (col + 0.5) * step;
      const y = (row + 0.5) * step;
      if (probe && !probe.isPointInPath(outline, x, y)) continue;
      const best = predict(floor, x, y, band, txs, offset);
      if (!best) continue;
      inside += 1;
      const value = backhaul ? estimateRate(best.dbm, band, noise) : best.dbm;
      if (backhaul ? value >= goodRate : value >= -67) good += 1;
      image.data.set(qualityColour(value, stops), (row * cols + col) * 4);
    }
  }
  smallCtx.putImageData(image, 0, 0);
  const factor = canvas.width / w;
  ctx.save();
  ctx.scale(factor, factor);
  if (outline) ctx.clip(outline);
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(small, 0, 0, cols * step, rows * step);
  ctx.restore();
  if (stat) {
    const share = inside ? Math.round(100 * good / inside) : 0;
    stat.textContent = backhaul
      ? `${share}% where a node would get ${goodRate} Mbps or more`
      : `${share}% at −67 dBm or better`;
  }
}

/* ── interaction ───────────────────────────────────────── */
function planPoint(event, svgRoot) {
  const matrix = svgRoot.getScreenCTM();
  if (!matrix) return null;
  const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
  return [point.x, point.y];
}

function clampPoint(floor, [x, y]) {
  const [w, h] = layoutOf(floor).size;
  return [Math.round(Math.min(w, Math.max(0, x)) * 100) / 100, Math.round(Math.min(h, Math.max(0, y)) * 100) / 100];
}

function stageClick(event, floor, svgRoot) {
  if ((!coverage.editing && coverage.roomTool?.floor !== floor.id) || coverage.drag) return;
  const point = planPoint(event, svgRoot);
  if (!point) return;
  const [x, y] = clampPoint(floor, point);
  if (coverage.roomTool) {
    addRoomCorner(coverage.roomTool, [x, y]);
    return;
  }
  if (coverage.doorTool) {
    const tool = coverage.doorTool;
    if (!tool.start || tool.floor !== floor.id) {
      const snap = snapToWall(floor, [x, y]);
      tool.floor = floor.id;
      tool.line = snap ? snap.segment : null;
      tool.start = snapDoorEnd(floor, snap ? snap.point : [x, y], tool.line);
    } else {
      // The far end lies on the same wall line, so a door can span a doorway gap.
      const end = snapDoorEnd(floor, tool.line ? projectOnLine([x, y], tool.line) : [x, y], tool.line);
      const [sx, sy] = tool.start;
      if (Math.hypot(end[0] - sx, end[1] - sy) >= 4) {
        coverage.draft.doors = coverage.draft.doors || {};
        const list = (coverage.draft.doors[floor.id] = coverage.draft.doors[floor.id] || []);
        list.push({ path: `M${sx.toFixed(1)} ${sy.toFixed(1)}L${end[0].toFixed(1)} ${end[1].toFixed(1)}`, material: "interior", open: false });
        coverage.selected = { kind: "door", floor: floor.id, layout: floor.layout, index: list.length - 1 };
        wallsChanged();
        changed();
      }
      tool.start = null;
      tool.line = null;
    }
    renderCoverage(true);
    return;
  }
  if (coverage.wallTool) {
    const tool = coverage.wallTool;
    if (!tool.start || tool.floor !== floor.id) {
      tool.floor = floor.id;
      tool.start = [x, y];
    } else {
      // Snap near-horizontal or near-vertical walls straight; most walls are.
      let [sx, sy] = tool.start;
      let [ex, ey] = [x, y];
      if (Math.abs(ey - sy) < Math.abs(ex - sx) * 0.08) ey = sy;
      else if (Math.abs(ex - sx) < Math.abs(ey - sy) * 0.08) ex = sx;
      if (Math.hypot(ex - sx, ey - sy) >= 4) {
        coverage.draft.added_walls = coverage.draft.added_walls || {};
        const list = (coverage.draft.added_walls[floor.id] = coverage.draft.added_walls[floor.id] || []);
        list.push({ path: `M${sx.toFixed(1)} ${sy.toFixed(1)}L${ex.toFixed(1)} ${ey.toFixed(1)}`, material: "drywall" });
        coverage.selected = { kind: "added", floor: floor.id, layout: floor.layout, index: list.length - 1 };
        wallsChanged();
        changed();
      }
      // Next wall starts where this one ended, so rooms can be traced quickly.
      tool.start = [ex, ey];
    }
    renderCoverage(true);
    return;
  }
  if (coverage.scaleTool) {
    const tool = coverage.scaleTool;
    if (tool.floor !== floor.id || tool.points.length >= 2) {
      tool.floor = floor.id;
      tool.points = [];
    }
    tool.points.push([x, y]);
    renderCoverage(true);
    return;
  }
  const placing = coverage.placing;
  if (!placing) return;
  if (placing.virtual) {
    const existing = coverage.draft.virtual.find(item => item.id === placing.virtual);
    if (existing) Object.assign(existing, { floor: floor.id, x, y });
    else coverage.draft.virtual.push({ id: placing.virtual, label: placing.label, floor: floor.id, x, y });
  } else if (placing.node) {
    coverage.draft.nodes[placing.node] = { floor: floor.id, x, y };
  }
  coverage.placing = null;
  changed();
  renderCoverage(true);
}

function projectOnLine([px, py], s) {
  const ex = s.x2 - s.x1;
  const ey = s.y2 - s.y1;
  const t = ((px - s.x1) * ex + (py - s.y1) * ey) / (ex * ex + ey * ey || 1);
  return [s.x1 + t * ex, s.y1 + t * ey];
}

// A door end close to a wall end on the same line jumps to it, so the door
// fills its doorway exactly instead of leaving a thin open sliver.
function snapDoorEnd(floor, point, line) {
  const reach = Math.max(6, layoutOf(floor).size[0] / 80);
  let best = null;
  for (const segment of segmentsFor(floor)) {
    if (segment.kind === "obstacle") continue;
    for (const end of [[segment.x1, segment.y1], [segment.x2, segment.y2]]) {
      if (line && Math.hypot(...[0, 1].map(k => projectOnLine(end, line)[k] - end[k])) > 1.5) continue;
      const distance = Math.hypot(point[0] - end[0], point[1] - end[1]);
      if (distance <= reach && (!best || distance < best.distance)) best = { point: end, distance };
    }
  }
  return best ? best.point : point;
}

// Nearest wall (not objects) within reach; the point is moved onto it.
function snapToWall(floor, point) {
  const reach = Math.max(12, layoutOf(floor).size[0] / 40);
  let best = null;
  for (const segment of segmentsFor(floor)) {
    if (segment.kind === "obstacle") continue;
    const ex = segment.x2 - segment.x1;
    const ey = segment.y2 - segment.y1;
    const t = Math.max(0, Math.min(1, ((point[0] - segment.x1) * ex + (point[1] - segment.y1) * ey) / (ex * ex + ey * ey || 1)));
    const at = [segment.x1 + t * ex, segment.y1 + t * ey];
    const distance = Math.hypot(point[0] - at[0], point[1] - at[1]);
    if (distance <= reach && (!best || distance < best.distance)) best = { point: at, segment, distance };
  }
  return best;
}

function spotFor(marker) {
  return marker.virtual
    ? coverage.draft.virtual.find(item => item.id === marker.key)
    : coverage.draft.nodes[marker.key];
}

function startDrag(event, marker, floor, group) {
  if (coverage.scaleTool || coverage.placing) return;
  event.preventDefault();
  event.stopPropagation();
  const svgRoot = group.ownerSVGElement;
  group.setPointerCapture(event.pointerId);
  coverage.drag = { marker, floor };
  group.classList.add("dragging");
  // Moving a node in backhaul mode: show where it could go, from the others.
  if (coverage.mode === "backhaul" && !marker.virtual && coverage.focus !== marker.key) {
    coverage.focus = marker.key;
    scheduleRepaint();
  }
  const move = moveEvent => {
    const point = planPoint(moveEvent, svgRoot);
    const spot = spotFor(marker);
    if (!point || !spot) return;
    [spot.x, spot.y] = clampPoint(floor, point);
    group.setAttribute("transform", `translate(${spot.x} ${spot.y})`);
    scheduleRepaint();
  };
  const end = () => {
    group.removeEventListener("pointermove", move);
    group.removeEventListener("pointerup", end);
    group.removeEventListener("pointercancel", end);
    // Let the click that follows pointerup see the drag, then clear it.
    setTimeout(() => {
      coverage.drag = null;
      changed();
      renderCoverage(true);
    }, 0);
  };
  group.addEventListener("pointermove", move);
  group.addEventListener("pointerup", end);
  group.addEventListener("pointercancel", end);
}

function nudge(event, marker, floor) {
  const steps = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
  const step = steps[event.key];
  if (!step) return;
  event.preventDefault();
  const spot = spotFor(marker);
  if (!spot) return;
  const distance = (event.shiftKey ? 5 : 1) * Math.max(1, layoutOf(floor).size[0] / 170);
  [spot.x, spot.y] = clampPoint(floor, [spot.x + step[0] * distance, spot.y + step[1] * distance]);
  changed();
  renderCoverage(true);
  requestAnimationFrame(() => coverage.root?.querySelector(`.marker[data-key="${CSS.escape(marker.key)}"]`)?.focus());
}

function scheduleRepaint() {
  if (coverage.frame) return;
  coverage.frame = requestAnimationFrame(() => {
    coverage.frame = 0;
    const band = coverage.band;
    const offset = calibration(band).offset;
    paintAll(band, transmitters(band), offset);
    if (coverage.mode !== "backhaul") return;
    for (const card of coverage.root?.querySelectorAll(".floor-card") || []) {
      const floor = floorById(card.dataset.floor);
      const old = card.querySelector("g.links");
      if (floor && old) old.replaceWith(linkLayer(floor, band, offset, layoutOf(floor).size[0]));
    }
  });
}

function probeAt(event, floor, svgRoot, output) {
  if (coverage.drag) return;
  const point = planPoint(event, svgRoot);
  if (!point || !unitsPerMetre(floor)) return;
  const band = coverage.band;
  const best = predict(floor, point[0], point[1], band, transmitters(band), calibration(band).offset);
  if (!best) {
    output.textContent = " ";
  } else if (coverage.mode === "backhaul") {
    output.textContent = `A node here: ${Math.round(best.dbm)} dBm from ${best.tx.label}, ` +
      `about ${estimateRate(best.dbm, band)} Mbps on ${band} GHz`;
  } else {
    output.textContent = `${Math.round(best.dbm)} dBm here from ${best.tx.label} (${band} GHz)`;
  }
}

window.addEventListener("resize", () => {
  if (coverage.root && coverage.root.offsetParent !== null) scheduleRepaint();
});
if (location.hash === "#mesh/coverage") renderCoverage(true);
