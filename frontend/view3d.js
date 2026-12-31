// 3D view: a read-only client of the same REST + WebSocket API the dashboard uses.
// view3d-models.js builds what stands in the house, view3d-scene.js handles camera, labels and letters;
// this file turns the hub's messages into what they show and into plain sentences.
import { Vector3 } from "./vendor/three.module.min.js";
import { api, AuthError, connect, el, ensureLogin, FAULT_TEXT, mountDemo, timeOf, toast } from "./common.js";
import { buildDevice, buildHouse, buildPerson, buildServer, DOOR_X } from "./view3d-models.js";
import { createStage } from "./view3d-scene.js";

const $ = (selector) => document.querySelector(selector);
const COLOR = { telemetry: 0x2f7fc4, command: 0xe0740a, ack: 0x25883f, bad: 0xc42b2b, highlight: 0xffffff,
                protected: 0x25883f, weak: 0xd98a00, open: 0xc42b2b, unknown: 0x8d969d };
const STATUS_TEXT = { protected: "Protected", weak: "Weak", open: "Open", unknown: "Not measured" };
const OUTCOME_TEXT = { blocked: "Blocked", open: "Went through", accepted: "Device obeyed", refused_by_device: "Device refused",
                       unreachable: "Could not test", skipped: "Skipped" };
const HOT_C = 29, COOL_C = 27;   // the same limits the hub's fan rule uses

// ---- the house --------------------------------------------------------------------------------------------
const stage = createStage($("#scene"), $("#labels"), select);
const house = buildHouse(stage.scene);
const server = buildServer(stage.scene);
const devices = new Map();   // id -> device as the hub describes it
const things = new Map();    // id -> { label, port, model? }

function place(id, title, { root, label, port, model = null }, options = {}) {
  things.set(id, { label: stage.addLabel(label, title, { id, ...options }), port, model });
  stage.addPickable(id, root);
}
place("hub", "Hub", server.hub);
place("broker", "Broker", server.broker);
const you = buildPerson(stage.scene, { shirt: 0x2f7fc4, holds: "phone" });
you.root.position.set(-6.7, -0.12, 4.0);
you.root.rotation.y = Math.PI - 0.3;
place("client", "You", { root: you.root, port: new Vector3(-6.65, 1.35, 3.65), label: new Vector3(-6.7, 1.75, 4.0) }, { className: "you", views: ["messages", "security"] });
const stranger = buildPerson(stage.scene, { shirt: 0x3d3f46, holds: "laptop", hood: true });
stranger.root.position.set(-2.3, -0.12, 4.0);
stranger.root.rotation.y = Math.PI + 0.7;
place("intruder", "Stranger on your Wi-Fi", { root: stranger.root, port: new Vector3(-2.5, 1.25, 3.7), label: new Vector3(-2.3, 1.75, 4.0) }, { className: "stranger" });
let strangerUntil = 0;

for (const [text, x] of [["STUDY", -4.8], ["LIVING ROOM", 0], ["KITCHEN", 4.5]]) stage.addLabel(new Vector3(x, 0, 2.35), text, { className: "room", views: ["home"] });

function connectThings(a, b, lift) { stage.connectPorts(a, things.get(a).port, b, things.get(b).port, lift); }
connectThings("client", "hub", 0.5);
connectThings("hub", "broker", 0.5);
stage.connectPorts("visitor", new Vector3(-1.5, 1.2, -1.0), "hub", things.get("hub").port, 0.9);   // where the person in a demo presses the fan's switch
connectThings("intruder", "hub", 1.1);
connectThings("intruder", "broker", 0.5);
const links = [{ a: "client", b: "hub", link: "client-hub" }, { a: "hub", b: "broker", link: "hub-broker" }];   // devices are added later

// ---- views: the same house, looked at with a different question ---------------------------------------------
let view = "home";
function showView(name) {
  view = ["home", "messages", "security"].includes(name) ? name : "home";
  document.body.dataset.view = view;
  for (const button of document.querySelectorAll("#views button")) {
    button.classList.toggle("active", button.dataset.view === view);
    button.setAttribute("aria-pressed", String(button.dataset.view === view));
  }
  history.replaceState(null, "", view === "home" ? location.pathname : `#${view}`);
  paintLinks();
  stage.show(view);
}
for (const button of document.querySelectorAll("#views button")) button.onclick = () => showView(button.dataset.view);
$("#reset").onclick = () => stage.reset();

// ---- someone coming and going -------------------------------------------------------------------------------
const HOME_COLOR = { away: 0xaeb6bd, arriving: 0xf0a020, home: 0x2fae5a };
// One route: from outside through the door to the middle of the room, and on around the table to the fan.
const ROUTE = [[DOOR_X, -5.4], [DOOR_X, -2.6], [1.55, 0.5], [-1.15, 0.6], [-1.3, -1.0]].map(([x, z]) => new Vector3(x, 0, z));
const REACHED = ROUTE.map((_, i) => ROUTE.slice(0, i).reduce((sum, point, j) => sum + point.distanceTo(ROUTE[j + 1]), 0));
const [, AT_DOOR, IN_ROOM, , AT_FAN] = REACHED;
const FAN_SIDE = Math.atan2(-0.75, -0.55);   // from there, the way to look at the fan
const PACE = 2.4;
const visitor = buildPerson(stage.scene, { shirt: 0xd9822b });
const visitorLabel = stage.addLabel(visitor.root.position, "Someone is here", { lift: 1.85 });
let walked = 0;   // how far along the route: 0 = away, IN_ROOM = in the room, AT_FAN = at the fan
const home = { roomSensorId: null, present: false, state: "away", since: null, dwellSeconds: 300, demo: { running: false } };

function walkVisitor(dt) {
  const goal = !home.present ? 0 : errand ? AT_FAN : IN_ROOM, gap = goal - walked;
  const moving = Math.abs(gap) > 0.01;
  walked += Math.sign(gap) * Math.min(Math.abs(gap), dt * PACE);
  const { root } = visitor;
  const leg = Math.max(1, REACHED.findIndex((length) => walked <= length));
  const from = ROUTE[leg - 1], to = ROUTE[leg];
  root.position.lerpVectors(from, to, (walked - REACHED[leg - 1]) / (REACHED[leg] - REACHED[leg - 1]));
  const atFan = errand && !moving;
  const facing = atFan ? FAN_SIDE : !moving ? 0 : Math.atan2(to.x - from.x, to.z - from.z) + (gap < 0 ? Math.PI : 0);
  const turn = Math.atan2(Math.sin(facing - root.rotation.y), Math.cos(facing - root.rotation.y));   // the short way round
  root.rotation.y += turn * Math.min(1, dt * 10);
  root.visible = walked > 0.02;
  visitorLabel.hidden = walked < AT_DOOR;
  visitorLabel.setTitle(!home.present ? "Leaving" : errand ? "Switching the fan off" : "Someone is here");
  visitor.walk(moving ? walked * 4.2 : null);
  if (!moving) visitor.reach(atFan);
  house.setDoor(Math.max(0, 1 - Math.abs(walked - AT_DOOR + 0.3) / 1.6) ** 0.5);
}

// In one demo the person switches the fan off themself. The hub says in advance when, so they can be at the fan by then.
let errand = false, errandTimer = null;
function planErrand({ running, elapsedSeconds, userOffAtSeconds }) {
  const inSeconds = userOffAtSeconds - elapsedSeconds;
  if (!running || userOffAtSeconds == null) { endErrand(0); return; }
  if (inSeconds > 0 && inSeconds <= (AT_FAN - IN_ROOM) / PACE + 0.5 && !errand) {
    errand = true;
    endErrand(inSeconds + 5);   // in case the command never comes, for example because the fan is offline
  }
}
function endErrand(afterSeconds) {
  clearTimeout(errandTimer);
  errandTimer = setTimeout(() => { errand = false; }, afterSeconds * 1000);
}

// ---- words: every state as a sentence -----------------------------------------------------------------------
const byKind = (kind) => [...devices.values()].find((device) => device.kind === kind);
const isLocked = (device) => device.online && device.state.mode === "fault_lockout";
const statusOf = (device) => (isLocked(device) ? "fault" : !device.online ? "lost" : device.online && (device.kind === "sensor" || device.state.on) ? "on" : "off");
function describe(device) {
  const s = device.state;
  if (!device.online) return "Not connected";
  if (isLocked(device)) return `Stopped for safety: ${FAULT_TEXT[s.fault] || "fault"}`;
  if (device.kind === "sensor") return `${s.temperatureC?.toFixed(1) ?? "–"} °C · ${s.level > 0 ? "sees someone" : "sees nobody"}`;
  if (!s.on) return "Off";
  return device.kind === "fan" ? `Speed ${s.level} · ${s.powerW.toFixed(1)} W` : `On · ${s.powerW.toFixed(1)} W`;
}
function waitingTime() {
  const dwell = (home.demo.running && home.demo.dwellSeconds) || home.dwellSeconds;
  const left = home.since ? Math.max(0, Math.ceil((Date.parse(home.since) + dwell * 1000 - Date.now()) / 1000)) : null;
  return left === null ? "a while" : left > 90 ? `${Math.ceil(left / 60)} minutes` : `${left} s`;
}
let overrides = {};   // device id -> "suspended" (switched off by hand) | "engaged" (switched on by hand)
function story() {
  const sensor = devices.get(home.roomSensorId), fan = byKind("fan"), t = sensor?.state.temperatureC;
  const fanOn = fan?.online && fan.state.on;
  if (!sensor?.online) return "The room sensor is not answering, so the hub cannot tell whether the fan is needed.";
  if (fan && !fan.online) return "The fan is not answering. The hub will notice as soon as it is back.";
  if (fan && isLocked(fan)) return `The fan stopped itself for safety (${FAULT_TEXT[fan.state.fault] || "fault"}).`;
  if (home.state === "away") return fanOn ? "Nobody is home, but the fan is still running." : "Nobody is home and the fan is off.";
  if (home.state === "arriving" && !home.present) return "Someone came in and left again. The hub waits a moment before it counts the home as empty.";
  if (home.state === "arriving") return `Someone arrived. If they are still here in ${waitingTime()}, the hub starts looking after the fan.`;
  if (fanOn) return t >= HOT_C ? `Someone is home and it is hot, so the fan runs at speed ${fan.state.level}.` : `Someone is home. The fan runs at speed ${fan.state.level}.`;
  if (overrides[fan?.id] === "suspended") return "The fan was switched off by hand, so the hub leaves it alone until everyone has left.";
  return t >= HOT_C ? "Someone is home and it is hot, but the fan is off." : "Someone is home and the fan is off.";
}
const setText = (node, text) => { if (node.textContent !== text) node.textContent = text; };   // a screen reader repeats every change
function paintHome() {
  house.setHome(HOME_COLOR[home.state]);
  const t = devices.get(home.roomSensorId)?.state.temperatureC;
  setText($("#now-temp"), t == null ? "– °C" : `${t.toFixed(1)} °C`);
  $("#now-temp").className = t == null ? "" : t >= HOT_C ? "hot" : t <= COOL_C ? "cool" : "";
  setText($("#now-home"), { away: "Nobody home", arriving: "Someone arrived", home: "Someone is home" }[home.state]);
  $("#now-home").className = `pill ${home.state}`;
  setText($("#now-story"), story());
}

// ---- devices ------------------------------------------------------------------------------------------------
function paintDevice(device) {
  const { label, model, row } = things.get(device.id);
  const text = describe(device), status = statusOf(device);
  model.update(device);
  label.set(text, status);
  setText(row.lastChild, text);
  row.className = `stat ${device.kind === "sensor" && status === "on" ? "" : status}`;
  if (device.id === home.roomSensorId) home.present = device.online && device.state.level > 0;
  if (selected === device.id) paintCard();
  paintHome();
}
function buildDevices(list) {
  const seen = {};
  for (const device of list) {
    const index = seen[device.kind] ?? 0;
    seen[device.kind] = index + 1;
    const model = buildDevice(stage.scene, device.kind, index);
    devices.set(device.id, device);
    place(device.id, device.name, { ...model, model });
    connectThings("broker", device.id, 0.8);
    links.push({ a: "broker", b: device.id, link: "broker-devices" });
    const row = el("button", { class: "stat", type: "button", onclick: () => select(device.id) }, el("b", { text: device.name }), el("span", {}));
    things.get(device.id).row = row;
    $("#readout").append(el("li", {}, row));
  }
  for (const device of list) paintDevice(device);
}

// ---- the card: what is this thing? ----------------------------------------------------------------------------
let selected = null;
let posture = null;
const ABOUT = {
  fan: `Cools the living room. When someone is home for a while and it reaches ${HOT_C} °C, the hub starts it; when nobody is home, the hub switches it off.`,
  light: "A desk light you switch yourself from the dashboard. No automation touches it.",
  smart_plug: "Switches whatever is plugged into it, here a coffee machine, and measures how much power it uses.",
  hub: "The brain of the home. It runs on your own computer, checks who you are, decides what the fan should do, and remembers what happened.",
  broker: "The post office. Every message between the hub and the devices goes through it, and it checks who may send what.",
  client: "This is you, using HomePulse in a browser or on a phone.",
  intruder: "Not a real person. It stands for anybody who is on your Wi-Fi but has not signed in. Run the attack drill on the Security tab to see how far they get.",
};
function about(device) {
  if (device.kind !== "sensor") return ABOUT[device.kind];
  return "Measures the temperature and notices whether someone is in the room. "
    + (device.id === home.roomSensorId ? "The hub is reading this one right now." : "It is the spare: the hub reads it when the main sensor stops answering.");
}
function paintCard() {
  const card = $("#card"), device = devices.get(selected);
  card.hidden = !selected;
  if (!selected) return;
  const title = device?.name ?? { hub: "Hub", broker: "Broker", client: "You", intruder: "Stranger on your Wi-Fi" }[selected];
  const state = !device ? null : device.kind === "sensor" && device.online && device.state.humidityPct != null
    ? `${describe(device)} · humidity ${Math.round(device.state.humidityPct)} %` : describe(device);
  card.replaceChildren(...[
    el("header", {}, el("h2", { text: title }), el("button", { class: "close", type: "button", "aria-label": "Close", text: "×", onclick: () => select(null) })),
    el("p", { text: device ? about(device) : ABOUT[selected] }),
    state && el("p", {}, el("b", { text: `Now: ${state}` })),
    device && device.kind !== "sensor" && el("a", { href: "./", text: "Control it on the dashboard" }),
  ].filter(Boolean));
}
function select(id) {
  if (things.has(selected)) things.get(selected).label.node.classList.remove("selected");
  selected = id;
  if (id) things.get(id).label.node.classList.add("selected");
  paintCard();
}

// ---- messages -------------------------------------------------------------------------------------------------
const feed = [];
function note(kind, text) {
  feed.unshift({ kind, text, at: new Date().toISOString() });
  feed.length = Math.min(feed.length, 8);
  renderFeed();
}
function renderFeed() {
  $("#messages").replaceChildren(...(feed.length
    ? feed.map((item) => el("li", {}, el("i", { class: `letter ${item.kind}` }), el("span", { text: item.text }), el("small", { text: timeOf(item.at) })))
    : [el("li", { class: "muted", text: "No commands yet. Switch something on from the dashboard, or start a demo on the Home tab." })]));
}
const wish = (command, level) => (command === "setLevel" ? `speed ${level}` : `switch ${command}`);
const nameOf = (id) => devices.get(id)?.name ?? id;
// The answer arrives within milliseconds, long before the letter with the command has been drawn on its way:
// it waits for that letter, otherwise the two would cross in mid-air and the order would be lost.
const underway = new Map();   // command id -> { trip, origin }
const DEMO_USER = / \(demo\)$/;   // how the hub marks what the person in a demo does

function onCommand(command) {
  const byUser = command.actor === "user", byVisitor = byUser && DEMO_USER.test(command.requested_by);
  if (byVisitor) endErrand(1.5);
  note("command", `${byVisitor ? "Person at home" : byUser ? command.requested_by || "Someone" : "Hub"} → ${nameOf(command.device_id)}: ${wish(command.command, command.level)}`);
  const origin = byVisitor ? ["visitor"] : byUser ? ["client"] : [];
  const trip = stage.send([...origin, "hub", "broker", command.device_id], COLOR.command);
  underway.set(command.id, { trip, origin });
  trip.then(() => setTimeout(() => underway.delete(command.id), 30_000));
}
async function onAnswer({ commandId, deviceId, status, actor, reason }) {
  const { trip, origin = actor === "user" ? ["client"] : [] } = underway.get(commandId) ?? {};
  await trip;
  underway.delete(commandId);
  const { port } = things.get(deviceId) ?? {};
  if (status === "acknowledged") {
    note("ack", `${nameOf(deviceId)}: done`);
    stage.flash(port, "Done", COLOR.ack, "good");
    stage.send([deviceId, "broker", "hub", ...origin], COLOR.ack);
  } else if (status === "rejected") {
    note("bad", `${nameOf(deviceId)} refused${reason ? `: ${reason}` : ""}`);
    stage.flash(port, "Refused", COLOR.bad, "bad");
    stage.send([deviceId, "broker", "hub", ...origin], COLOR.bad);
  } else {   // cancelled or expired: the hub gave up waiting, nothing came back from the device
    note("bad", `${nameOf(deviceId)} did not answer in time; the hub cancelled the command`);
    stage.flash(things.get("hub").port, "No answer", COLOR.bad, "bad");
  }
}

// ---- security: links --------------------------------------------------------------------------------------------
const LINK_TITLE = { "client-hub": "You ↔ Hub", "hub-broker": "Hub ↔ Broker", "broker-devices": "Broker ↔ Devices" };
let drawn = [];
function paintLinks() {
  for (const item of drawn) item.remove();
  drawn = [];
  if (!posture) return;
  const named = new Set();
  for (const { a, b, link: id } of links) {
    if (view === "home" && a === "client") continue;   // "you" only stand outside in the other two views
    const link = posture.links.find((candidate) => candidate.id === id);
    const line = stage.drawLink(a, b, view === "security" ? COLOR[link.status] : COLOR.unknown, link.encrypted, view === "home" ? 0.45 : 1);
    drawn.push(line);
    if (view !== "security" || named.has(id)) continue;
    named.add(id);
    drawn.push(stage.addLabel(line.middle, link.status === "open" ? "Open to strangers" : link.encrypted ? "Encrypted" : "Not encrypted", { className: link.status }));
  }
}
async function loadPosture() {
  posture = await api("/api/security/posture");
  $("#links").replaceChildren(...posture.links.map((link) => el("li", { onclick: () => highlight(link.id) },
    el("button", { class: "link-head", type: "button" }, el("span", { text: LINK_TITLE[link.id] }), el("span", { class: `badge ${link.status}`, text: STATUS_TEXT[link.status] })),
    el("span", { text: link.note }),
    el("small", { text: `${link.protocol} · ${link.encrypted ? "encrypted" : "not encrypted"}` }),
    el("small", { text: `Identity: ${link.identity}` }))));
  paintLinks();
}
function highlight(linkId) {
  for (const { a, b } of links.filter(({ link }) => link === linkId)) { stage.send([a, b], COLOR.highlight); stage.send([b, a], COLOR.highlight); }
}

const securityLog = [];
function renderSecurityLog() {
  const items = securityLog.slice(0, 8).map((event) => el("li", { class: event.severity }, el("span", { class: "dot" }),
    el("div", {}, el("span", { text: event.message }), el("small", { text: timeOf(event.created_at) }))));
  $("#sec-events").replaceChildren(...(items.length ? items : [el("li", { class: "muted", text: "No security events yet." })]));
}

// ---- security: attack drill ----------------------------------------------------------------------------------------
async function restProbe(path, body, goneIsBlocked = false) {
  try {
    await api(path, { method: "POST", body, anonymous: true });
    return { outcome: "open", detail: "the hub accepted a request that carried no identity" };
  } catch (error) {
    if (error.status === 401 || error.status === 403) return { outcome: "blocked", detail: `the hub answered ${error.status}: ${error.message}` };
    if (goneIsBlocked && (error.status === 404 || error.status === 405)) {
      return { outcome: "blocked", detail: `the hub answered ${error.status}: devices do not speak HTTP, so there is no such endpoint to forge on` };
    }
    if (error.status) return { outcome: "open", detail: `the request got past authentication (status ${error.status})` };
    return { outcome: "unreachable", detail: error.message };
  }
}
async function serverProbe(path) {
  try { return await api(path, { method: "POST" }); }
  catch (error) {
    if (error.status === 403) return { outcome: "skipped", detail: "Only an owner may run the drills that touch the broker." };
    return { outcome: "unreachable", detail: error.message };
  }
}
const DRILLS = [
  { title: "Send a command without signing in", path: () => ["intruder", "hub"],
    run: () => restProbe("/api/devices/drill-probe/commands", { command: "on" }) },
  { title: "Forge a device's confirmation over HTTP", path: () => ["intruder", "hub"],
    run: () => restProbe("/api/commands/cmd-drill-probe/acknowledge", { accepted: true, state: { on: true } }, true) },
  { title: "Put a command on the broker, skipping the hub", path: () => ["intruder", "broker"],
    run: () => serverProbe("/api/security/drills/mqtt-anonymous") },
  { title: "Ask the fan for an impossible speed, skipping the hub", path: () => ["intruder", "broker", byKind("fan")?.id],
    run: () => serverProbe("/api/security/drills/setpoint-tamper"),
    lesson: "This is how supermarket freezers were set to 50 °C: a value no operator would choose, sent to a controller that obeyed." },
];
const FIX = "Fix: give the broker TLS, one certificate per device and topic ACLs (guide step D).";
const slow = { speed: 2.6, size: 0.5 };

async function animateAttack(path, outcome) {
  const text = OUTCOME_TEXT[outcome] || outcome;
  if (["blocked", "skipped", "unreachable"].includes(outcome)) {
    // Stopped at the first door it knocks on: the letter halts just short of it.
    const at = await stage.send(path.slice(0, 2), COLOR.bad, { ...slow, stopAt: 0.88 });
    stage.flash(at, text, outcome === "blocked" ? COLOR.ack : COLOR.unknown, outcome === "blocked" ? "good" : "");
  } else {
    const refused = outcome === "refused_by_device";
    const at = await stage.send(path, COLOR.bad, { ...slow, stopAt: refused ? 0.95 : 1 });
    stage.flash(at, text, refused ? COLOR.weak : COLOR.bad, refused ? "" : "bad");
  }
}
async function runDrill() {
  const button = $("#drill"), list = $("#drill-results");
  button.disabled = true;
  strangerUntil = Infinity;
  list.replaceChildren();
  try {
    for (const drill of DRILLS) {
      const badge = el("span", { class: "badge", text: "Trying…" });
      const detail = el("small", {});
      const item = el("li", { class: "running" }, el("div", { class: "link-head" }, el("span", { text: drill.title }), badge), detail);
      list.append(item);
      const result = await drill.run();
      await animateAttack(drill.path(), result.outcome);
      badge.className = `badge ${result.outcome}`;
      badge.textContent = OUTCOME_TEXT[result.outcome] || result.outcome;
      detail.textContent = result.detail;
      if (["open", "accepted", "refused_by_device"].includes(result.outcome)) {
        if (drill.lesson) item.append(el("small", { text: drill.lesson }));
        if (result.outcome === "refused_by_device") item.append(el("small", { text: "The device's own range check held. It is the last line of defence, and here it was the only one." }));
        if (drill.path()[1] === "broker") item.append(el("span", { class: "fix", text: FIX }));
      }
      item.classList.remove("running");
    }
    await loadPosture().catch(() => {});
  } finally {
    strangerUntil = performance.now() + 4000;
    button.disabled = false;
  }
}

// ---- realtime -------------------------------------------------------------------------------------------------------
let updateDemo = () => {};
let playerTimer;
function paintPlayer({ running, title, note, elapsedSeconds, durationSeconds }) {
  document.body.classList.toggle("playing", running);
  clearTimeout(playerTimer);
  if (running) $("#player").hidden = false;
  else playerTimer = setTimeout(() => { $("#player").hidden = true; }, 5000);   // long enough to read how it ended
  setText($("#player-title"), `Demo: ${title}`);
  setText($("#player-note"), note);
  setText($("#player-left"), running ? `${Math.max(0, Math.ceil(durationSeconds - elapsedSeconds))} s left` : "Finished");
  $("#player-bar").style.width = `${running ? (100 * elapsedSeconds) / durationSeconds : 100}%`;
  $("#player-stop").hidden = !running;
}
function onMessage(message) {
  const device = message.deviceId && devices.get(message.deviceId);
  switch (message.type) {
    case "telemetry":
      if (!device) return;
      Object.assign(device, { state: message.state, online: true });
      paintDevice(device);
      // Not during an attack drill: there the one hostile letter must stand out.
      if ($("#reports").checked && !$("#drill").disabled) stage.send([device.id, "broker", "hub"], COLOR.telemetry, { size: 0.3 });
      break;
    case "device_state":
      if (device) { device.state = message.state; paintDevice(device); }
      break;
    case "device_status":
      if (device) { device.online = message.online; paintDevice(device); }
      break;
    case "home":
      Object.assign(home, { state: message.state, since: message.since });
      paintHome();
      break;
    case "demo":
      home.demo = message;
      updateDemo(message);
      paintPlayer(message);
      planErrand(message);
      paintHome();
      break;
    case "automation_override":
      overrides[message.deviceId] = message.mode;
      paintHome();
      break;
    case "command": onCommand(message.command); break;
    case "command_status": onAnswer(message); break;
    case "event": onEvent(message.event); break;
  }
}
function onEvent(event) {
  if (event.type === "device_offline" && devices.has(event.device_id)) {
    devices.get(event.device_id).online = false;
    paintDevice(devices.get(event.device_id));
  }
  if (event.type === "sensing_source_changed" && devices.get(event.details.to)?.kind === "sensor") {
    home.roomSensorId = event.details.to;
    paintDevice(devices.get(event.details.to));
  }
  if (!event.type.startsWith("security_")) return;
  securityLog.unshift(event);
  renderSecurityLog();
  if (event.type === "security_login_failed") {
    strangerUntil = Math.max(strangerUntil, performance.now() + 5000);
    stage.send(["intruder", "hub"], COLOR.bad, { ...slow, stopAt: 0.88 }).then((at) => stage.flash(at, "Wrong password", COLOR.ack, "good"));
  }
}

// ---- start ------------------------------------------------------------------------------------------------------------
function takeOverview(overview) {
  Object.assign(home, overview.home, { roomSensorId: overview.roomSensorId });
  overrides = overview.automationOverrides;
  if (!devices.size) {
    buildDevices(overview.devices);
    if (home.present) walked = IN_ROOM;   // already inside when the page opens
    return;
  }
  for (const fresh of overview.devices) {
    if (devices.has(fresh.id)) paintDevice(Object.assign(devices.get(fresh.id), fresh));
  }
}
async function start() {
  const me = await ensureLogin();
  const overview = await api("/api/overview");
  takeOverview(overview);
  things.get("client").label.set(`${me.username} · ${me.role}`);
  updateDemo = await mountDemo($("#demo"), me.permissions.includes("command.send"), me.permissions.includes("drill.run"));
  securityLog.push(...overview.events.filter((event) => event.type.startsWith("security_")));
  renderSecurityLog();
  renderFeed();
  await loadPosture();
  showView(location.hash.slice(1));
  $("#player-stop").disabled = !me.permissions.includes("command.send");
  $("#player-stop").onclick = () => api("/api/demo", { method: "DELETE" }).catch((error) => toast(error.message, "error"));
  $("#drill").onclick = () => runDrill().catch((error) => toast(error.message, "error"));
  let connectedBefore = false;
  connect(onMessage, (live) => {
    $("#live").textContent = live ? "Live" : "Reconnecting…";
    $("#live").className = `live ${live ? "on" : "off"}`;
    server.setLive(live);
    things.get("hub").label.set(live ? "" : "Not answering", live ? "" : "fault");
    // Messages may have been missed while the connection was down.
    if (live && connectedBefore) api("/api/overview").then(takeOverview).catch((error) => toast(error.message, "error"));
    connectedBefore ||= live;
  });
  setInterval(() => { if (home.state === "arriving") paintHome(); }, 1000);   // the countdown needs the clock, not a message
  stage.run((dt, time) => {
    walkVisitor(dt);
    server.animate(time);
    for (const { model } of things.values()) model?.animate(dt, time);
    you.root.visible = view !== "home";
    stranger.root.visible = view === "security" || performance.now() < strangerUntil;
    things.get("intruder").label.hidden = !stranger.root.visible;
  });
}

start().catch((error) => { if (error instanceof AuthError) location.reload(); else toast(error.message, "error"); });
