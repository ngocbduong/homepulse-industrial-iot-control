import { api, AuthError, connect, el, enableNotifications, ensureLogin, FAULT_TEXT, icon, logout, mountDemo,
         notificationsAvailable, notify, timeOf, toast } from "./common.js";

const $ = (selector) => document.querySelector(selector);
const SVG = "http://www.w3.org/2000/svg";
const NO_ANSWER_AFTER_MS = 12000;
const WINDOW_MS = 120000;
const HOT_C = 29, COOL_C = 27;

const state = {
  me: null,
  devices: new Map(),      // id -> device
  pending: new Map(),      // deviceId -> { id, command, level, since }
  notes: new Map(),        // deviceId -> last refusal text
  events: [],
  home: { state: "away", since: null, dwellSeconds: 300 },
  overrides: {},           // deviceId -> "suspended" | "engaged"
  demo: { running: false },
  roomSensorId: null,
  live: true,
  alerts24h: 0,
  filter: "all",
  room: [],                // sensor samples: { t, temperature, present }
  fan: [],                 // fan samples: { t, level }
};
let updateDemo = () => {};
const can = (permission) => state.me.permissions.includes(permission);
const byKind = (kind) => [...state.devices.values()].find((device) => device.kind === kind);
// The sensor the automation is reading (main, or the backup after a failover): the one the chart must show.
const roomSensor = () => state.devices.get(state.roomSensorId) || byKind("sensor");

// ---- devices ---------------------------------------------------------------------------------------------
function reading(device) {
  const s = device.state;
  const parts = [];
  if (device.kind === "sensor") {
    if (s.temperatureC != null) parts.push(`${s.temperatureC.toFixed(1)} °C`);
    if (s.humidityPct != null) parts.push(`${s.humidityPct.toFixed(0)} %`);
    parts.push(s.level > 0 ? "someone present" : "nobody present");
  } else {
    if (device.kind === "fan" && s.on) parts.push(`speed ${s.level} of 3`);
    parts.push(s.on ? `${s.powerW.toFixed(1)} W` : "no power drawn");
  }
  return `${device.room} · ${parts.join(" · ")}`;
}

function statusOf(device) {
  if (!device.online) return ["Offline", "offline"];
  if (device.state.mode === "fault_lockout") return ["Fault lockout", "fault"];
  if (state.pending.has(device.id)) return ["Waiting…", "pending"];
  if (device.kind === "sensor") return ["Online", "on"];
  return device.state.on ? ["On", "on"] : ["Off", "off"];
}

async function send(device, body) {
  if (state.pending.has(device.id)) return;
  try {
    const command = await api(`/api/devices/${encodeURIComponent(device.id)}/commands`, { method: "POST", body });
    state.notes.delete(device.id);
    state.pending.set(device.id, { id: command.id, command: command.command, level: command.level, since: Date.now() });
    renderDevices();
  } catch (error) { handleError(error); }
}

async function resumeAutomation(device) {
  try {
    await api(`/api/devices/${encodeURIComponent(device.id)}/automation-override`, { method: "DELETE" });
    delete state.overrides[device.id];
    renderDevices();
  } catch (error) { handleError(error); }
}

function controls(device) {
  if (device.kind === "sensor") return null;
  const waiting = state.pending.get(device.id);
  const locked = device.state.mode === "fault_lockout";
  const disabled = !device.online || !can("command.send");
  const busy = waiting ? "true" : null;   // aria-disabled, not disabled: a disabled button would lose the keyboard focus
  const box = el("div", { class: "controls" });

  if (locked) {
    const allowed = can("fault.reset");
    box.append(el("button", { class: "button danger", disabled: !device.online || !allowed, "aria-disabled": busy,
      onclick: () => send(device, { command: "off" }), text: "Clear fault (send Off)" }));
    if (!allowed) box.append(el("small", { class: "muted", text: "Only an owner can clear a fault." }));
    return box;
  }
  box.append(el("button", { class: `button ${device.state.on ? "" : "primary"}`, disabled, "aria-disabled": busy,
    onclick: () => send(device, { command: device.state.on ? "off" : "on" }),
    text: device.state.on ? "Turn off" : "Turn on" }));
  if (device.kind === "fan") {
    const speeds = el("div", { class: "segmented", role: "group", "aria-label": "Fan speed" });
    for (const level of [1, 2, 3]) {
      const active = device.state.on && device.state.level === level;
      speeds.append(el("button", { disabled, "aria-disabled": busy, class: active ? "active" : "", "aria-pressed": String(active),
        onclick: () => send(device, { command: "setLevel", level }), text: String(level) }));
    }
    box.append(speeds);
  }
  return box;
}

function noteFor(device) {
  const waiting = state.pending.get(device.id);
  if (device.state.mode === "fault_lockout") {
    return el("p", { class: "note fault", text:
      `Stopped itself after ${FAULT_TEXT[device.state.fault] || "a fault"}. It will not start until the fault is cleared.` });
  }
  if (!device.online) return device.last_seen ? el("p", { class: "note", text: `Last heard from at ${timeOf(device.last_seen)}.` }) : null;
  if (waiting) {
    const late = Date.now() - waiting.since > NO_ANSWER_AFTER_MS;
    return el("p", { class: `note ${late ? "warn" : ""}`, text: late ? "Still no answer. The command stays queued." : "Sent. Waiting for the device to confirm." });
  }
  if (state.notes.has(device.id)) return el("p", { class: "note warn", text: state.notes.get(device.id) });
  if (state.overrides[device.id] === "suspended") {
    return el("p", { class: "note" }, "Automation paused: switched off by hand. Resumes after everyone leaves. ",
      can("command.send") && el("button", { class: "link", onclick: () => resumeAutomation(device), text: "Resume now" }));
  }
  if (state.overrides[device.id] === "engaged") return el("p", { class: "note", text: "Switched on by hand. Automation adjusts the speed by temperature." });
  return null;
}

function card(device) {
  const [label, kind] = statusOf(device);
  return el("article", { class: `device ${kind}` },
    el("div", { class: "device-head" }, icon(device.kind),
      el("div", {}, el("h3", { text: device.name }), el("p", { class: "muted", text: reading(device) })),
      el("span", { class: `status ${kind}`, text: label })),
    noteFor(device), controls(device));
}

// Reports arrive all the time. Only the parts of a card that changed are replaced: a new button under the
// pointer would swallow the click, and the keyboard focus would be lost.
const cards = new Map();   // device id -> its card on the page
function refreshCard(device) {
  const next = card(device), shown = cards.get(device.id);
  if (!shown) { cards.set(device.id, next); return next; }
  shown.className = next.className;
  shown.querySelector(".device-head").replaceWith(next.querySelector(".device-head"));
  for (const part of [".note", ".controls"]) {
    const before = shown.querySelector(part), after = next.querySelector(part);
    if (before && after && before.isEqualNode(after)) continue;
    const focused = before ? [...before.querySelectorAll("button")].indexOf(document.activeElement) : -1;
    before?.remove();
    if (after && part === ".note") shown.querySelector(".device-head").after(after);
    else if (after) shown.append(after);
    if (focused >= 0) after?.querySelectorAll("button")[focused]?.focus();
  }
  return shown;
}

// Leaves the page alone when nothing changed, so a screen reader does not repeat it.
function replaceIfChanged(box, nodes) {
  if (box.children.length !== nodes.length || nodes.some((node, i) => !box.children[i].isEqualNode(node))) box.replaceChildren(...nodes);
}

function renderDevices() {
  const order = { sensor: 0, fan: 1, light: 2, smart_plug: 3 };
  const all = [...state.devices.values()].sort((a, b) => order[a.kind] - order[b.kind] || a.id.localeCompare(b.id));
  for (const id of cards.keys()) if (!state.devices.has(id)) cards.delete(id);
  const nodes = all.map(refreshCard), box = $("#devices");
  if (box.children.length !== nodes.length || nodes.some((node, i) => box.children[i] !== node)) box.replaceChildren(...nodes);

  const online = all.filter((d) => d.online);
  const power = online.reduce((sum, d) => sum + d.state.powerW, 0).toFixed(1);
  $("#summary").textContent = `${online.length} of ${all.length} online · ${power} W · ${state.alerts24h} alert${state.alerts24h === 1 ? "" : "s"} in 24 h`;

  const problems = [];
  if (!state.live) problems.push(["No connection to the hub. This is the last state it reported; controls may not work.", "fault"]);
  for (const d of all) {
    if (d.state.mode === "fault_lockout" && d.online) problems.push([`${d.name} is locked out after ${FAULT_TEXT[d.state.fault] || "a fault"}.`, "fault"]);
    else if (!d.online) problems.push([`${d.name} is offline.`, "warn"]);
  }
  replaceIfChanged($("#alerts"), problems.map(([text, kind]) => el("p", { class: `banner ${kind}`, text })));
}

function renderHome() {
  const { state: home, since } = state.home;
  const dwell = state.demo.running && state.demo.dwellSeconds ? state.demo.dwellSeconds : state.home.dwellSeconds;
  let text = { away: "Nobody home · saving energy", home: "Someone is home · temperature automation is active" }[home];
  if (home === "arriving") {
    const left = since ? Math.max(0, Math.ceil((Date.parse(since) + dwell * 1000 - Date.now()) / 1000)) : null;
    const when = left === null ? "soon" : left > 90 ? `in ${Math.ceil(left / 60)} min` : `in ${left} s`;
    text = `Someone arrived · automation starts ${when} if they stay`;
  }
  $("#home").textContent = text;
  $("#home").className = `home-status ${home}`;
}

// ---- activity --------------------------------------------------------------------------------------------
const isSecurity = (event) => event.type.startsWith("security_");
const isAlert = (event) => event.severity !== "info";

function renderEvents() {
  const shown = state.events.filter((event) =>
    state.filter === "all" || (state.filter === "alerts" && isAlert(event)) || (state.filter === "security" && isSecurity(event)));
  const items = shown.slice(0, 40).map((event) => {
    const device = event.device_id && state.devices.get(event.device_id);
    return el("li", { class: event.severity },
      el("span", { class: "dot" }),
      el("div", {}, el("span", { text: event.message }),
        el("small", { class: "muted", text: [new Date(event.created_at).toLocaleTimeString(), device ? device.name : event.device_id].filter(Boolean).join(" · ") })));
  });
  $("#events").replaceChildren(...(items.length ? items : [el("li", { class: "muted", text: "Nothing here yet." })]));
}

// ---- live chart: temperature with both thresholds, presence, fan speed -------------------------------------
function trim() {
  const cutoff = Date.now() - WINDOW_MS - 5000;
  for (const series of [state.room, state.fan]) while (series.length > 1 && series[1].t < cutoff) series.shift();
}

function renderChart() {
  trim();
  const svg = $("#chart");
  const make = (tag, attrs, text) => {
    const node = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    if (text !== undefined) node.textContent = text;
    return node;
  };
  // On a narrow screen the drawing uses fewer units, so the same 12-unit text stays readable instead of shrinking.
  const W = svg.clientWidth > 0 && svg.clientWidth < 500 ? 400 : 720;
  svg.setAttribute("viewBox", `0 0 ${W} 250`);
  const L = 40, R = 96, TOP = 14, BOTTOM = 150;
  const now = Date.now(), start = now - WINDOW_MS;
  const x = (t) => L + (Math.max(t, start) - start) / WINDOW_MS * (W - L - R);
  const temps = state.room.filter((p) => p.temperature != null);
  const lo = Math.min(25, ...temps.map((p) => p.temperature - 0.5)), hi = Math.max(31.5, ...temps.map((p) => p.temperature + 0.5));
  const y = (v) => BOTTOM - (v - lo) / (hi - lo) * (BOTTOM - TOP);
  const parts = [
    make("line", { x1: L, y1: BOTTOM, x2: W - R, y2: BOTTOM, class: "axis" }),
    make("text", { x: L - 6, y: y(hi) + 10, "text-anchor": "end", class: "tick" }, `${hi.toFixed(0)}°`),
    make("text", { x: L - 6, y: BOTTOM, "text-anchor": "end", class: "tick" }, `${lo.toFixed(0)}°`),
    make("line", { x1: L, y1: y(HOT_C), x2: W - R, y2: y(HOT_C), class: "threshold hot" }),
    make("text", { x: W - R + 6, y: y(HOT_C) + 4, class: "tick hot" }, `${HOT_C}° fan up`),
    make("line", { x1: L, y1: y(COOL_C), x2: W - R, y2: y(COOL_C), class: "threshold cool" }),
    make("text", { x: W - R + 6, y: y(COOL_C) + 4, class: "tick cool" }, `${COOL_C}° fan down`),
    make("text", { x: L, y: 246, class: "tick" }, "2 min ago"),
    make("text", { x: W - R, y: 246, "text-anchor": "end", class: "tick" }, "now"),
    make("text", { x: W - R + 6, y: 178, class: "tick" }, "Presence"),
    make("text", { x: W - R + 6, y: 214, class: "tick" }, "Fan speed"),
    make("line", { x1: L, y1: 228, x2: W - R, y2: 228, class: "axis" }),
  ];
  // Each sample holds until the next one arrives, so the strips are drawn as spans between samples.
  const spans = (series) => series.map((p, i) => [x(p.t), x(i + 1 < series.length ? series[i + 1].t : now), p]);
  for (const [x1, x2, p] of spans(state.room)) {
    if (p.present && x2 > x1) parts.push(make("rect", { x: x1, y: 166, width: x2 - x1 + 0.6, height: 14, class: "presence" }));
  }
  for (const [x1, x2, p] of spans(state.fan)) {
    const h = p.level / 3 * 34;
    if (h > 0 && x2 > x1) parts.push(make("rect", { x: x1, y: 228 - h, width: x2 - x1 + 0.6, height: h, class: "fan-bar" }));
  }
  if (temps.length > 1) {
    const last = temps[temps.length - 1];
    parts.push(make("polyline", { points: temps.map((p) => `${x(p.t).toFixed(1)},${y(p.temperature).toFixed(1)}`).join(" "), class: "series" }),
               make("circle", { cx: x(last.t), cy: y(last.temperature), r: 4.5, class: "series-end" }));
  } else {
    parts.push(make("text", { x: (L + W - R) / 2, y: 86, "text-anchor": "middle", class: "tick" }, "Waiting for sensor readings…"));
  }
  svg.replaceChildren(...parts);

  const sensor = roomSensor(), fan = byKind("fan");
  $("#chart-now").textContent = [
    sensor?.state.temperatureC != null ? `${sensor.state.temperatureC.toFixed(1)} °C` : null,
    sensor ? (sensor.state.level > 0 ? "someone present" : "nobody") : null,
    fan ? (fan.state.on ? `fan speed ${fan.state.level}` : "fan off") : null,
  ].filter(Boolean).join(" · ");
}

function sample(device, t) {
  const s = device.state;
  if (device.kind === "sensor" && device === roomSensor()) state.room.push({ t, temperature: s.temperatureC, present: s.level > 0 });
  if (device.kind === "fan") state.fan.push({ t, level: s.on ? s.level : 0 });
}

async function seedChart() {
  const load = async (device, map) => (device ? (await api(`/api/devices/${encodeURIComponent(device.id)}/telemetry`)).map(map) : []);
  const recent = (p) => p.t > Date.now() - WINDOW_MS;
  state.room = (await load(roomSensor(), (p) => ({ t: p.timestampMs, temperature: p.temperatureC, present: p.level > 0 }))).filter(recent);
  state.fan = (await load(byKind("fan"), (p) => ({ t: p.timestampMs, level: p.on ? p.level : 0 }))).filter(recent);
  renderChart();
}

// ---- realtime --------------------------------------------------------------------------------------------
function onMessage(message) {
  const device = message.deviceId && state.devices.get(message.deviceId);
  switch (message.type) {
    case "telemetry":
      if (!device) return;
      Object.assign(device, { state: message.state, online: true, last_seen: message.lastSeen });
      sample(device, Date.now());
      renderDevices();
      renderChart();
      break;
    case "device_state":
      if (device) { device.state = message.state; sample(device, Date.now()); renderDevices(); renderChart(); }
      break;
    case "command": {
      const c = message.command;
      if (!state.pending.has(c.device_id)) state.pending.set(c.device_id, { id: c.id, command: c.command, level: c.level, since: Date.now() });
      renderDevices();
      break;
    }
    case "command_status":
      if (state.pending.get(message.deviceId)?.id === message.commandId) state.pending.delete(message.deviceId);
      if (message.status === "rejected") state.notes.set(message.deviceId, `The device refused: ${message.reason || "no reason given"}.`);
      if (message.status === "timed_out") state.notes.set(message.deviceId, "No answer from the device, so the command was cancelled. Nothing changed.");
      renderDevices();
      break;
    case "home":
      Object.assign(state.home, { state: message.state, since: message.since });
      renderHome();
      break;
    case "device_status":
      if (device) { device.online = message.online; renderDevices(); }
      break;
    case "automation_override":
      if (message.mode) state.overrides[message.deviceId] = message.mode; else delete state.overrides[message.deviceId];
      renderDevices();
      break;
    case "demo":
      if (message.running && (!state.demo.running || message.elapsedSeconds < state.demo.elapsedSeconds)) { state.room = []; state.fan = []; }
      state.demo = message;
      updateDemo(message);
      renderHome();
      break;
    case "event": {
      const event = message.event;
      state.events.unshift(event);
      state.events.length = Math.min(state.events.length, 100);
      if (isAlert(event)) state.alerts24h += 1;
      notify(event);
      if (event.type === "device_offline" && state.devices.has(event.device_id)) state.devices.get(event.device_id).online = false;
      if (event.type === "sensing_source_changed" && state.devices.get(event.details.to)?.kind === "sensor") {
        state.roomSensorId = event.details.to;   // failover: follow the automation to the sensor it now uses
        renderChart();
      }
      renderEvents();
      renderDevices();
      break;
    }
  }
}

function handleError(error) {
  if (error instanceof AuthError) { location.reload(); return; }
  toast(error.message, "error");
}

async function load() {
  const overview = await api("/api/overview");
  state.me = overview.me;
  state.devices = new Map(overview.devices.map((device) => [device.id, device]));
  state.events = overview.events;
  state.alerts24h = overview.metrics.alerts24h;
  state.home = overview.home;
  state.overrides = overview.automationOverrides;
  state.roomSensorId = overview.roomSensorId;
  state.pending = new Map(overview.pendingCommands.map((c) => [c.device_id, { id: c.id, command: c.command, level: c.level, since: Date.parse(c.created_at) }]));
  renderHome();
  renderDevices();
  renderEvents();
}

async function start() {
  state.me = await ensureLogin();
  await load();
  await seedChart();
  updateDemo = await mountDemo($("#demo"), can("command.send"), can("drill.run"));
  $("#notify").hidden = !notificationsAvailable() || Notification.permission === "granted";
  $("#notify").onclick = async () => {
    const granted = await enableNotifications();
    toast(granted ? "Alerts will also appear as notifications while this page is open." : "Notifications were not allowed.");
    $("#notify").hidden = granted;
  };

  $("#who").textContent = `${state.me.username} · ${state.me.role}`;
  $("#account").textContent = `Signed in as ${state.me.username} (${state.me.role}).`;
  $("#logout").onclick = logout;
  $("#maintenance").hidden = !can("maintenance.run");
  $("#add-user").hidden = !can("user.manage");

  const automations = await api("/api/automations");
  $("#automations").replaceChildren(...automations.map((rule) =>
    el("li", {}, el("strong", { text: rule.id }), el("span", { text: ` ${rule.trigger} → ${rule.action}` }))));

  $("#evaluate").onclick = async () => {
    try { const r = await api("/api/automations/evaluate", { method: "POST" }); toast(r.commands.length ? "An automation sent a command." : "Nothing to do right now."); }
    catch (error) { handleError(error); }
  };
  $("#offline-scan").onclick = async () => {
    try { const r = await api("/api/maintenance/offline-scan", { method: "POST" }); toast(r.offlineDevices.length ? `${r.offlineDevices.length} device(s) went offline.` : "Every device is reporting."); }
    catch (error) { handleError(error); }
  };
  $("#add-user").onsubmit = async (event) => {
    event.preventDefault();
    const form = event.target;
    try {
      await api("/api/users", { method: "POST", body: Object.fromEntries(new FormData(form)) });
      toast(`Account ${form.username.value} created.`);
      form.reset();
    } catch (error) { handleError(error); }
  };

  for (const chip of document.querySelectorAll("#event-filter .chip")) {
    chip.onclick = () => {
      state.filter = chip.dataset.filter;
      document.querySelectorAll("#event-filter .chip").forEach((c) => {
        c.classList.toggle("active", c === chip);
        c.setAttribute("aria-pressed", String(c === chip));
      });
      renderEvents();
    };
  }
  for (const tab of document.querySelectorAll("nav.tabs button")) {
    tab.onclick = () => {
      document.body.dataset.tab = tab.dataset.tab;
      document.querySelectorAll("nav.tabs button").forEach((t) => {
        t.classList.toggle("active", t === tab);
        t.setAttribute("aria-current", String(t === tab));
      });
      if (tab.dataset.tab === "more") document.querySelector("details.tab-more").open = true;
      window.scrollTo(0, 0);
    };
  }

  connect(onMessage, (live) => {
    $("#live").textContent = live ? "Live" : "Reconnecting…";
    $("#live").className = `live ${live ? "on" : "off"}`;
    state.live = live;
    if (state.devices.size) renderDevices();
    if (live) load().catch(handleError);   // resync after every (re)connect: messages may have been missed
  });
  setInterval(() => {                       // countdowns and "no answer yet" need the clock, not a message
    if (state.home.state === "arriving") renderHome();
    if (state.pending.size) renderDevices();
  }, 1000);

  if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => {});
}

start().catch((error) => toast(error.message, "error"));
