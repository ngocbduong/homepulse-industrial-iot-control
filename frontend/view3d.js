// 3D security view: a read-only client of the same REST + WebSocket API the dashboard uses.
// It draws the three trust zones, the links between them, and every message as a moving dot.
import * as THREE from "./vendor/three.module.min.js";
import { OrbitControls } from "./vendor/OrbitControls.js";
import { api, AuthError, connect, el, ensureLogin, FAULT_TEXT, mountDemo, timeOf, toast } from "./common.js";

const $ = (selector) => document.querySelector(selector);
const COLOR = { telemetry: 0x4aa8ff, command: 0xf5a524, ack: 0x2dd4a0, bad: 0xff5c5c, highlight: 0xffffff,
                protected: 0x2dd4a0, weak: 0xf5a524, open: 0xff5c5c, unknown: 0x7d8b99 };
const STATUS_TEXT = { protected: "Protected", weak: "Weak", open: "Open", unknown: "Not measured" };
const OUTCOME_TEXT = { blocked: "Blocked", open: "Went through", accepted: "Device obeyed", refused_by_device: "Device refused",
                       unreachable: "Could not test", skipped: "Skipped" };
const MAX_DOTS = 160;

// ---- scene -----------------------------------------------------------------------------------------------
const canvas = $("#scene");
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
const scene = new THREE.Scene();
scene.background = new THREE.Color(0x0b0f14);
const camera = new THREE.PerspectiveCamera(42, 1, 0.1, 200);
camera.position.set(10, 13, 19);
const controls = new OrbitControls(camera, canvas);
controls.target.set(0.8, 0, 0.4);
controls.enableDamping = true;
controls.maxPolarAngle = Math.PI / 2.15;
controls.minDistance = 8;
controls.maxDistance = 42;

scene.add(new THREE.AmbientLight(0xffffff, 1.1));
const sun = new THREE.DirectionalLight(0xffffff, 1.6);
sun.position.set(6, 12, 8);
scene.add(sun);
scene.add(new THREE.GridHelper(26, 26, 0x263340, 0x161e27));

const labels = $("#labels");
const tracked = [];   // { position: Vector3, lift, node: HTMLElement }
function addLabel(position, lift, className, title) {
  const sub = el("small", {});
  const node = el("div", { class: `label ${className}` }, el("span", { text: title }), el("br"), sub);
  labels.append(node);
  tracked.push({ position, lift, node });
  return { node, sub };
}

function addZone(zMin, zMax, color, title) {
  const depth = zMax - zMin;
  const slab = new THREE.Mesh(new THREE.BoxGeometry(16, 0.05, depth),
    new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.12, depthWrite: false }));
  slab.position.set(0, 0.03, (zMin + zMax) / 2);
  const outline = new THREE.LineSegments(new THREE.EdgesGeometry(slab.geometry),
    new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.55 }));
  outline.position.copy(slab.position);
  scene.add(slab, outline);
  return { slab, outline, ...addLabel(new THREE.Vector3(-7.7, 0.1, zMax - 0.5), 0, "zone", title) };
}
addZone(5.2, 8.6, 0x4aa8ff, "People · signed in");
addZone(-2.6, 4.6, 0x2dd4a0, "Hub · your server");
const room = addZone(-7.4, -3.2, 0x7d8b99, "Living room · devices");

// ---- occupancy: a person who walks in and out, and the room's state ------------------------------------------
const ROOM_COLOR = { away: 0x7d8b99, arriving: 0xf5a524, home: 0x2dd4a0 };
const INSIDE = new THREE.Vector3(6.6, 0, -5.3), OUTSIDE = new THREE.Vector3(11.5, 0, -5.3);
const person = new THREE.Group();
const skin = new THREE.MeshStandardMaterial({ color: 0xf2f5f7, roughness: 0.6 });
const body = new THREE.Mesh(new THREE.CapsuleGeometry(0.28, 0.8, 6, 14), skin);
body.position.y = 0.72;
const head = new THREE.Mesh(new THREE.SphereGeometry(0.24, 18, 14), skin);
head.position.y = 1.62;
person.add(body, head);
person.position.copy(OUTSIDE);
person.visible = false;
scene.add(person);
const personLabel = addLabel(person.position, 2.05, "person", "Person");
addLabel(new THREE.Vector3(8.0, 0.1, -5.3), 0, "zone", "Door");
const occupancy = { roomSensorId: null, present: false, home: { state: "away", since: null, dwellSeconds: 300 }, demo: { running: false }, temperature: null };

function homeText() {
  const { state, since } = occupancy.home;
  if (state === "away") return "Nobody home";
  if (state === "home") return "Occupied · automation active";
  const dwell = occupancy.demo.running && occupancy.demo.dwellSeconds ? occupancy.demo.dwellSeconds : occupancy.home.dwellSeconds;
  const left = since ? Math.max(0, Math.ceil((Date.parse(since) + dwell * 1000 - Date.now()) / 1000)) : null;
  return `Someone arrived · waiting ${left === null ? "" : left > 90 ? `${Math.ceil(left / 60)} min` : `${left} s`} to see if they stay`;
}
function paintOccupancy() {
  const state = occupancy.home.state;
  room.slab.material.color.setHex(ROOM_COLOR[state]);
  room.outline.material.color.setHex(ROOM_COLOR[state]);
  room.sub.textContent = homeText();
  const t = occupancy.temperature;
  $("#hud-temp").textContent = t == null ? "– °C" : `${t.toFixed(1)} °C`;
  $("#hud-temp").className = t == null ? "" : t >= 29 ? "hot" : t <= 27 ? "cool" : "";
  const fan = [...devices.values()].find((device) => device.kind === "fan");
  $("#hud-fan").textContent = !fan ? "" : !fan.online ? "Fan offline" : fan.state.on ? `Fan speed ${fan.state.level}` : "Fan off";
  $("#hud-home").textContent = homeText();
  $("#hud-home").className = state;
}

const nodes = new Map();   // id -> { mesh, position, sub, material }
function addNode(id, geometry, color, position, title, lift = 1.0, className = "") {
  const material = new THREE.MeshStandardMaterial({ color, roughness: 0.45, metalness: 0.15 });
  const mesh = new THREE.Mesh(geometry, material);
  mesh.position.copy(position);
  scene.add(mesh);
  const { node, sub } = addLabel(position, lift, className, title);
  nodes.set(id, { mesh, position, sub, material, labelNode: node });
  return nodes.get(id);
}
addNode("client", new THREE.BoxGeometry(0.85, 1.5, 0.12), 0x4aa8ff, new THREE.Vector3(0, 0.95, 6.9), "You", 1.15);
addNode("hub", new THREE.BoxGeometry(1.9, 1.0, 1.4), 0xdfe6ec, new THREE.Vector3(0, 0.7, 2.6), "Hub", 0.95);
addNode("broker", new THREE.CylinderGeometry(0.95, 0.95, 0.6, 40), 0xdfe6ec, new THREE.Vector3(0, 0.5, -0.9), "Message broker", 0.8);
const intruder = addNode("intruder", new THREE.OctahedronGeometry(0.6), COLOR.bad, new THREE.Vector3(6.2, 1.0, 2.4), "Intruder on your network", 1.0, "intruder");
let intruderUntil = 0;

const edges = [];   // { link, line }
function addEdge(a, b, link) {
  const geometry = new THREE.BufferGeometry().setFromPoints([nodes.get(a).position, nodes.get(b).position]);
  const line = new THREE.Line(geometry, new THREE.LineDashedMaterial({ color: COLOR.unknown, dashSize: 0.32, gapSize: 0.2 }));
  line.computeLineDistances();
  scene.add(line);
  edges.push({ link, line, a, b });
}

// ---- moving dots -----------------------------------------------------------------------------------------
const dots = [];
const pulses = [];
const dotGeometry = new THREE.SphereGeometry(0.15, 14, 14);
const ringGeometry = new THREE.RingGeometry(0.34, 0.42, 40);

function pulse(position, color) {
  const mesh = new THREE.Mesh(ringGeometry, new THREE.MeshBasicMaterial({ color, transparent: true, side: THREE.DoubleSide, depthTest: false }));
  mesh.position.copy(position);
  scene.add(mesh);
  pulses.push({ mesh, age: 0 });
}

// Sends a dot along `path` (node ids). `stopAt` (0..1 of the whole path) makes it stop early with a ring.
function travel(path, color, { stopAt = 1, ring = null, speed = 7, onDone = null } = {}) {
  const points = path.map((id) => nodes.get(id)?.position).filter(Boolean);
  if (points.length < 2 || dots.length >= MAX_DOTS) { onDone?.(); return; }
  const lengths = points.slice(1).map((p, i) => p.distanceTo(points[i]));
  const total = lengths.reduce((a, b) => a + b, 0);
  const mesh = new THREE.Mesh(dotGeometry, new THREE.MeshBasicMaterial({ color }));
  scene.add(mesh);
  dots.push({ mesh, points, lengths, total, travelled: 0, limit: total * stopAt, speed, ring, onDone });
}

function placeDot(dot) {
  let remaining = dot.travelled;
  for (let i = 0; i < dot.lengths.length; i++) {
    if (remaining <= dot.lengths[i] || i === dot.lengths.length - 1) {
      const t = Math.min(remaining / dot.lengths[i], 1);
      dot.mesh.position.lerpVectors(dot.points[i], dot.points[i + 1], t);
      dot.mesh.position.y += Math.sin(Math.PI * t) * 0.45;   // a small arc reads better than a straight slide
      return;
    }
    remaining -= dot.lengths[i];
  }
}

// ---- devices ---------------------------------------------------------------------------------------------
const devices = new Map();
function describe(device) {
  const s = device.state;
  if (!device.online) return "Offline";
  if (s.mode === "fault_lockout") return `Fault lockout · ${FAULT_TEXT[s.fault] || "fault"}`;
  if (device.kind === "sensor") return `${s.temperatureC?.toFixed(1) ?? "–"} °C · ${s.level > 0 ? "someone present" : "nobody"}`;
  if (!s.on) return "Off";
  return device.kind === "fan" ? `Speed ${s.level} · ${s.powerW.toFixed(1)} W` : `On · ${s.powerW.toFixed(1)} W`;
}
function paintDevice(device) {
  const node = nodes.get(device.id);
  if (!node) return;
  const s = device.state;
  const color = !device.online ? 0x3a4654 : s.mode === "fault_lockout" ? COLOR.bad
    : device.kind === "sensor" || s.on ? 0x2dd4a0 : 0x6b7c8d;
  node.material.color.setHex(color);
  node.material.emissive.setHex(s.mode === "fault_lockout" && device.online ? 0x661111 : 0x000000);
  node.sub.textContent = describe(device);
  if (device.id === occupancy.roomSensorId) {
    occupancy.present = device.online && s.level > 0;
    occupancy.temperature = s.temperatureC ?? null;
  }
  paintOccupancy();
}
function buildDevices(list) {
  const shapes = { fan: () => new THREE.TorusGeometry(0.5, 0.17, 14, 5), light: () => new THREE.SphereGeometry(0.55, 24, 18),
                   sensor: () => new THREE.ConeGeometry(0.5, 1.0, 5), smart_plug: () => new THREE.BoxGeometry(0.9, 0.9, 0.9) };
  list.forEach((device, index) => {
    devices.set(device.id, device);
    const x = (index - (list.length - 1) / 2) * 2.7;
    addNode(device.id, shapes[device.kind](), 0x6b7c8d, new THREE.Vector3(x, 0.8, -5.3), device.name, 0.95);
    if (device.kind === "fan") nodes.get(device.id).mesh.rotation.x = Math.PI / 2;
    addEdge("broker", device.id, "broker-devices");
    paintDevice(device);
  });
}

// ---- side panel ------------------------------------------------------------------------------------------
let me = null;
let updateDemo = () => {};
const LINK_TITLE = { "client-hub": "You ↔ Hub", "hub-broker": "Hub ↔ Broker", "broker-devices": "Broker ↔ Devices" };

function renderLinks(posture) {
  $("#links").replaceChildren(...posture.links.map((link) => el("li", { onclick: () => highlight(link.id) },
    el("div", { class: "link-head" }, el("span", { text: LINK_TITLE[link.id] }),
      el("span", { class: `badge ${link.status}`, text: STATUS_TEXT[link.status] })),
    el("small", { text: `${link.protocol} · ${link.encrypted ? "encrypted" : "not encrypted"}` }),
    el("small", { text: `Identity: ${link.identity}` }),
    el("span", { text: link.note }))));
  for (const edge of edges) {
    const link = posture.links.find((candidate) => candidate.id === edge.link);
    edge.line.material.color.setHex(COLOR[link.status]);
    edge.line.material.gapSize = link.encrypted ? 0 : 0.2;   // solid line = encrypted, dashed = readable on the wire
  }
}
async function loadPosture() { renderLinks(await api("/api/security/posture")); }

function highlight(linkId) {
  for (const edge of edges.filter((candidate) => candidate.link === linkId)) {
    travel([edge.a, edge.b], COLOR.highlight, { speed: 9 });
    travel([edge.b, edge.a], COLOR.highlight, { speed: 9 });
  }
}

const securityLog = [];
function renderSecurityLog() {
  const items = securityLog.slice(0, 8).map((event) => el("li", { class: event.severity }, el("span", { class: "dot" }),
    el("div", {}, el("span", { text: event.message }), el("small", { text: timeOf(event.created_at) }))));
  $("#sec-events").replaceChildren(...(items.length ? items : [el("li", { class: "muted", text: "No security events yet." })]));
}

// ---- attack drill ----------------------------------------------------------------------------------------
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
const fanId = () => [...devices.values()].find((device) => device.kind === "fan")?.id;
const DRILLS = [
  { title: "Send a command without signing in", path: () => ["intruder", "hub"],
    run: () => restProbe("/api/devices/drill-probe/commands", { command: "on" }) },
  { title: "Forge a device's confirmation over HTTP", path: () => ["intruder", "hub"],
    run: () => restProbe("/api/commands/cmd-drill-probe/acknowledge", { accepted: true, state: { on: true } }, true) },
  { title: "Put a command on the broker, skipping the hub", path: () => ["intruder", "broker"],
    run: () => serverProbe("/api/security/drills/mqtt-anonymous") },
  { title: "Ask the fan for an impossible speed, skipping the hub", path: () => ["intruder", "broker", fanId()],
    run: () => serverProbe("/api/security/drills/setpoint-tamper"),
    lesson: "This is how supermarket freezers were set to 50 °C: a value no operator would choose, sent to a controller that obeyed." },
];
const FIX = "Fix: give the broker TLS, one certificate per device and topic ACLs (guide step D).";

function animateAttack(path, outcome) {
  return new Promise((resolve) => {
    const stops = path.length - 1;
    if (outcome === "blocked" || outcome === "skipped" || outcome === "unreachable") {
      // Stopped at the first node it reaches: the dot halts just short of it and a green ring marks the refusal.
      travel(path.slice(0, 2), COLOR.bad, { stopAt: 0.86, ring: outcome === "blocked" ? COLOR.ack : COLOR.unknown, speed: 5, onDone: resolve });
    } else if (outcome === "refused_by_device") {
      travel(path, COLOR.bad, { stopAt: 1 - 0.1 / stops, ring: COLOR.weak, speed: 5, onDone: resolve });
    } else {
      travel(path, COLOR.bad, { ring: COLOR.bad, speed: 5, onDone: resolve });
    }
  });
}

async function runDrill() {
  const button = $("#drill");
  button.disabled = true;
  intruderUntil = Infinity;
  const list = $("#drill-results");
  list.replaceChildren();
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
  intruderUntil = performance.now() + 4000;
  button.disabled = false;
}

// ---- realtime --------------------------------------------------------------------------------------------
function onMessage(message) {
  const device = message.deviceId && devices.get(message.deviceId);
  switch (message.type) {
    case "telemetry":
      if (!device) return;
      Object.assign(device, { state: message.state, online: true });
      paintDevice(device);
      travel([device.id, "broker", "hub"], COLOR.telemetry);
      break;
    case "device_state":
      if (device) { device.state = message.state; paintDevice(device); }
      break;
    case "device_status":
      if (device) { device.online = message.online; paintDevice(device); }
      break;
    case "home":
      Object.assign(occupancy.home, { state: message.state, since: message.since });
      paintOccupancy();
      break;
    case "demo":
      occupancy.demo = message;
      updateDemo(message);
      paintOccupancy();
      break;
    case "command": {
      const c = message.command;
      travel(c.actor === "user" ? ["client", "hub", "broker", c.device_id] : ["hub", "broker", c.device_id], COLOR.command);
      break;
    }
    case "command_status": {
      const accepted = message.status === "acknowledged";
      const back = [message.deviceId, "broker", "hub"];
      travel(message.actor === "user" ? [...back, "client"] : back, accepted ? COLOR.ack : COLOR.bad,
             { ring: accepted ? null : COLOR.bad });
      break;
    }
    case "event": {
      const event = message.event;
      if (event.type === "device_offline" && devices.has(event.device_id)) {
        devices.get(event.device_id).online = false;
        paintDevice(devices.get(event.device_id));
      }
      if (event.type === "sensing_source_changed" && devices.get(event.details.to)?.kind === "sensor") {
        occupancy.roomSensorId = event.details.to;
        paintDevice(devices.get(event.details.to));
      }
      if (!event.type.startsWith("security_")) return;
      securityLog.unshift(event);
      renderSecurityLog();
      if (event.type === "security_login_failed") {
        intruderUntil = Math.max(intruderUntil, performance.now() + 4000);
        travel(["intruder", "hub"], COLOR.bad, { stopAt: 0.86, ring: COLOR.ack, speed: 5 });
      }
      break;
    }
  }
}

// ---- frame loop ------------------------------------------------------------------------------------------
const clock = new THREE.Clock();
const projected = new THREE.Vector3();

function resize() {
  const { clientWidth: width, clientHeight: height } = canvas.parentElement;
  if (canvas.width !== Math.floor(width * renderer.getPixelRatio()) || canvas.height !== Math.floor(height * renderer.getPixelRatio())) {
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
  }
  return { width, height };
}

function frame() {
  const dt = Math.min(clock.getDelta(), 0.1);
  const { width, height } = resize();
  controls.update();

  for (const device of devices.values()) {
    const node = nodes.get(device.id);
    if (device.kind === "fan" && device.online && device.state.on) node.mesh.rotation.z += dt * (1.5 + device.state.level * 2);
  }
  // The person walks towards wherever the sensor says they are: inside when present, out through the door when not.
  const goal = occupancy.present ? INSIDE : OUTSIDE;
  const gap = goal.x - person.position.x;
  if (Math.abs(gap) > 0.02) person.position.x += Math.sign(gap) * Math.min(Math.abs(gap), dt * 6);
  person.visible = occupancy.present || Math.abs(gap) > 0.05;
  personLabel.node.hidden = !person.visible;
  if (occupancy.home.state === "arriving") paintOccupancy();   // keeps the countdown moving

  intruder.mesh.visible = performance.now() < intruderUntil;
  intruder.labelNode.hidden = !intruder.mesh.visible;
  intruder.mesh.rotation.y += dt;

  for (let i = dots.length - 1; i >= 0; i--) {
    const dot = dots[i];
    dot.travelled += dot.speed * dt;
    if (dot.travelled >= dot.limit) {
      dot.travelled = dot.limit;
      placeDot(dot);
      if (dot.ring !== null) pulse(dot.mesh.position, dot.ring);
      scene.remove(dot.mesh);
      dot.mesh.material.dispose();
      dots.splice(i, 1);
      dot.onDone?.();
    } else placeDot(dot);
  }
  for (let i = pulses.length - 1; i >= 0; i--) {
    const p = pulses[i];
    p.age += dt;
    p.mesh.quaternion.copy(camera.quaternion);
    p.mesh.scale.setScalar(1 + p.age * 5);
    p.mesh.material.opacity = Math.max(0, 1 - p.age / 0.9);
    if (p.age > 0.9) { scene.remove(p.mesh); p.mesh.material.dispose(); pulses.splice(i, 1); }
  }

  renderer.render(scene, camera);

  for (const item of tracked) {
    projected.copy(item.position);
    projected.y += item.lift;
    projected.project(camera);
    const visible = projected.z < 1;
    item.node.style.opacity = visible ? "1" : "0";
    if (visible) {
      const x = (projected.x * 0.5 + 0.5) * width, y = (-projected.y * 0.5 + 0.5) * height;
      const centred = item.node.classList.contains("zone") ? "" : " translate(-50%, -100%)";
      item.node.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)${centred}`;
    }
  }
  requestAnimationFrame(frame);
}

// ---- start -----------------------------------------------------------------------------------------------
async function start() {
  me = await ensureLogin();
  const overview = await api("/api/overview");
  addEdge("client", "hub", "client-hub");
  addEdge("hub", "broker", "hub-broker");
  occupancy.home = overview.home;
  occupancy.roomSensorId = overview.roomSensorId;
  buildDevices(overview.devices);
  updateDemo = await mountDemo($("#demo"), me.permissions.includes("command.send"), me.permissions.includes("drill.run"));
  nodes.get("client").sub.textContent = `${me.username} · ${me.role}`;
  securityLog.push(...overview.events.filter((event) => event.type.startsWith("security_")));
  renderSecurityLog();
  await loadPosture();
  $("#drill").onclick = () => runDrill().catch((error) => { toast(error.message, "error"); $("#drill").disabled = false; });
  connect(onMessage, (live) => {
    $("#live").textContent = live ? "Live" : "Reconnecting…";
    $("#live").className = `live ${live ? "on" : "off"}`;
  });
  requestAnimationFrame(frame);
}

start().catch((error) => { if (error instanceof AuthError) location.reload(); else toast(error.message, "error"); });
