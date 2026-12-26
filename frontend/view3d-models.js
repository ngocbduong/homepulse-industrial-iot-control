// What stands in the 3D house: rooms, furniture, devices and people, built from simple shapes.
// Every device builder returns { root, update(device), animate(dt, time) }, so the page never touches a mesh itself.
import * as THREE from "./vendor/three.module.min.js";

const PAINT = {
  wall: 0xf8f5ef, wallEdge: 0x6c7682, living: 0xe3c9a4, study: 0xd9cbb8, kitchen: 0xdde4e4, ground: 0xdfe7d8, path: 0xcfd3cc,
  wood: 0xb98a5a, darkWood: 0x8a6440, steel: 0x6c7682, ink: 0x2b3440, white: 0xfbfcfc, sofa: 0x6f8fa6, cushion: 0xe9b872,
  rug: 0xf2ebe0, leaf: 0x5f9a6a, pot: 0xc98a66, teal: 0x1f8a80, door: 0x3f7f8c, skin: 0xe8b996, hair: 0x4a382c,
};
const LED = { on: 0x2fae5a, off: 0xaeb6bd, fault: 0xe03b2f };

const paint = (color, extra = {}) => new THREE.MeshLambertMaterial({ color, ...extra });
const glow = (color) => new THREE.MeshBasicMaterial({ color });

function add(parent, geometry, material, x = 0, y = 0, z = 0) {
  const mesh = new THREE.Mesh(geometry, material);
  mesh.position.set(x, y, z);
  mesh.castShadow = mesh.receiveShadow = !material.transparent;
  parent.add(mesh);
  return mesh;
}
// A box with softened edges, standing on `y`. Sharp cubes are what made the old scene look like a diagram.
function block(parent, width, height, depth, color, x, y, z, radius = 0.04) {
  const r = Math.min(radius, width / 2.2, height / 2.2, depth / 2.2);
  const w = width / 2 - r, h = height / 2 - r;
  const face = new THREE.Shape().moveTo(-w, -h).lineTo(w, -h).lineTo(w, h).lineTo(-w, h).closePath();
  const geometry = new THREE.ExtrudeGeometry(face, { depth: depth - 2 * r, bevelSize: r, bevelThickness: r, bevelSegments: 3 });
  geometry.translate(0, height / 2, -(depth / 2 - r));
  return add(parent, geometry, color.isMaterial ? color : paint(color), x, y, z);
}
const cylinder = (parent, top, bottom, height, color, x, y, z) =>
  add(parent, new THREE.CylinderGeometry(top, bottom, height, 28), color.isMaterial ? color : paint(color), x, y + height / 2, z);
const ball = (parent, radius, color, x, y, z) =>
  add(parent, new THREE.SphereGeometry(radius, 24, 18), color.isMaterial ? color : paint(color), x, y, z);
function group(parent, x = 0, y = 0, z = 0) {
  const node = new THREE.Group();
  node.position.set(x, y, z);
  parent.add(node);
  return node;
}

// ---- the house --------------------------------------------------------------------------------------------
export const DOOR_X = 2.05;
const BACK = -3, FRONT = 2.5, WALL = 2.6;

export function buildHouse(scene) {
  const ground = add(scene, new THREE.CircleGeometry(40, 64), paint(PAINT.ground), 0, -0.12, 0);
  ground.rotation.x = -Math.PI / 2;
  const floor = (x0, x1, color) => block(scene, x1 - x0, 0.1, FRONT - BACK, color, (x0 + x1) / 2, -0.1, (FRONT + BACK) / 2, 0.01);
  floor(-6.8, -2.8, PAINT.study);
  floor(-2.8, 2.8, PAINT.living);
  floor(2.8, 6.2, PAINT.kitchen);

  const wall = (x0, x1, z0, z1, y0 = 0, y1 = WALL) => {
    block(scene, x1 - x0, y1 - y0, z1 - z0, PAINT.wall, (x0 + x1) / 2, y0, (z0 + z1) / 2, 0.01);
    if (y1 === WALL) block(scene, x1 - x0 + 0.02, 0.06, z1 - z0 + 0.02, PAINT.wallEdge, (x0 + x1) / 2, WALL, (z0 + z1) / 2, 0.01);
  };
  const doorLeft = DOOR_X - 0.5, doorRight = DOOR_X + 0.5, doorTop = 2.1;
  wall(-6.94, doorLeft, BACK - 0.14, BACK);
  wall(doorRight, 6.34, BACK - 0.14, BACK);
  wall(doorLeft, doorRight, BACK - 0.14, BACK, doorTop);
  wall(-6.94, -6.8, BACK, -0.4);   // side walls stop halfway, so the rooms stay open to the viewer
  wall(6.2, 6.34, BACK, -0.4);
  wall(-2.86, -2.74, BACK, -1.5);
  wall(2.74, 2.86, BACK, -1.5);

  // The strip along the front of the living room shows the state of the home: grey, amber or green.
  const strip = add(scene, new THREE.BoxGeometry(5.5, 0.03, 0.1), glow(LED.off), 0, 0.01, FRONT - 0.12);
  strip.castShadow = false;

  block(scene, 1.3, 0.04, 2.0, PAINT.path, DOOR_X, -0.12, BACK - 1.3, 0.01);
  const hinge = group(scene, doorLeft + 0.03, 0, BACK - 0.07);
  block(hinge, 0.94, 2.06, 0.07, PAINT.door, 0.47, 0.01, 0);
  ball(hinge, 0.05, PAINT.cushion, 0.82, 1.0, 0.07);

  // Living room
  const sofa = group(scene, -0.5, 0, -2.3);
  block(sofa, 2.1, 0.4, 0.85, PAINT.sofa, 0, 0.08, 0, 0.09);
  block(sofa, 2.1, 0.85, 0.26, PAINT.sofa, 0, 0.08, -0.36, 0.09);
  block(sofa, 0.26, 0.62, 0.85, PAINT.sofa, -1.0, 0.08, 0, 0.09);
  block(sofa, 0.26, 0.62, 0.85, PAINT.sofa, 1.0, 0.08, 0, 0.09);
  block(sofa, 0.42, 0.36, 0.14, PAINT.cushion, -0.6, 0.48, -0.12, 0.06).rotation.x = -0.25;
  const rug = cylinder(scene, 1.35, 1.35, 0.025, PAINT.rug, -0.4, 0, -0.35);
  rug.scale.z = 0.72;
  block(scene, 1.0, 0.07, 0.55, PAINT.wood, -0.4, 0.38, -0.4);
  for (const [x, z] of [[-0.8, -0.6], [0, -0.6], [-0.8, -0.2], [0, -0.2]]) cylinder(scene, 0.03, 0.03, 0.38, PAINT.darkWood, x, 0, z);
  plant(scene, 1.15, -2.6);

  // Study: a desk for the lamp, a chair, books
  table(scene, -5.4, -2.45, 1.9, 0.75, 0.74);
  block(scene, 0.62, 0.42, 0.04, PAINT.ink, -5.15, 0.92, -2.62);
  block(scene, 0.12, 0.12, 0.12, PAINT.ink, -5.15, 0.8, -2.62, 0.01);
  block(scene, 0.5, 0.08, 0.5, PAINT.teal, -5.2, 0.45, -1.6);
  block(scene, 0.5, 0.55, 0.08, PAINT.teal, -5.2, 0.5, -1.36);
  cylinder(scene, 0.04, 0.2, 0.45, PAINT.steel, -5.2, 0, -1.6);
  block(scene, 1.0, 1.9, 0.34, PAINT.wood, -3.5, 0, -2.8);
  const books = [0x2f6f8f, 0xc9703f, 0x5f9a6a, 0xe9b872, 0x8a5a7a, 0x3b4654];
  for (let shelf = 0; shelf < 3; shelf++) {
    for (let i = 0; i < 7; i++) {
      block(scene, 0.09, 0.3 + ((i * 7 + shelf * 5) % 4) * 0.03, 0.16, books[(i + shelf * 2) % books.length], -3.86 + i * 0.115, 0.3 + shelf * 0.55, -2.6, 0.01);
    }
  }

  // Kitchen: counter, fridge
  block(scene, 2.3, 0.86, 0.66, PAINT.white, 4.15, 0, -2.65);
  block(scene, 2.36, 0.07, 0.72, PAINT.darkWood, 4.15, 0.86, -2.65);
  for (const x of [3.4, 4.15, 4.9]) block(scene, 0.3, 0.03, 0.03, PAINT.steel, x, 0.66, -2.31, 0.01);
  block(scene, 0.78, 1.95, 0.72, PAINT.white, 5.75, 0, -2.6, 0.06);
  block(scene, 0.04, 0.5, 0.05, PAINT.steel, 5.46, 1.15, -2.22, 0.01);
  block(scene, 0.04, 0.4, 0.05, PAINT.steel, 5.46, 0.55, -2.22, 0.01);

  return {
    setHome: (color) => strip.material.color.setHex(color),
    // 0 = closed, 1 = wide open (it opens outwards)
    setDoor: (open) => { hinge.rotation.y = open * 1.75; },
  };
}
function table(parent, x, z, width, depth, height) {
  block(parent, width, 0.07, depth, PAINT.wood, x, height, z);
  for (const side of [-1, 1]) block(parent, 0.07, height, depth - 0.1, PAINT.darkWood, x + side * (width / 2 - 0.08), 0, z);
}
function plant(parent, x, z) {
  cylinder(parent, 0.17, 0.12, 0.3, PAINT.pot, x, 0, z);
  for (const [dx, y, dz, r] of [[0, 0.62, 0, 0.24], [-0.14, 0.48, 0.06, 0.17], [0.15, 0.5, 0.03, 0.18], [0.03, 0.86, -0.02, 0.17]]) {
    ball(parent, r, PAINT.leaf, x + dx, y, z + dz);
  }
}

// ---- devices ----------------------------------------------------------------------------------------------
const stateLed = (device) => (device.online && device.state.mode === "fault_lockout" ? LED.fault : device.online && device.state.on ? LED.on : LED.off);

function buildFan(root) {
  cylinder(root, 0.3, 0.34, 0.07, PAINT.ink, 0, 0, 0);
  cylinder(root, 0.035, 0.035, 1.2, PAINT.steel, 0, 0.07, 0);
  const led = ball(root, 0.035, glow(LED.off), 0, 0.11, 0.26);
  const head = group(root, 0, 1.45, 0);
  const motor = add(head, new THREE.CapsuleGeometry(0.13, 0.2, 6, 18), paint(PAINT.ink), 0, 0, -0.16);
  motor.rotation.x = Math.PI / 2;
  const cage = paint(PAINT.steel);
  for (const [radius, z] of [[0.52, 0.02], [0.52, 0.16], [0.36, 0.21], [0.19, 0.23]]) add(head, new THREE.TorusGeometry(radius, 0.013, 8, 48), cage, 0, 0, z);
  for (let i = 0; i < 12; i++) {
    const wire = add(head, new THREE.CylinderGeometry(0.007, 0.007, 0.5, 6), cage, 0, 0, 0.21);
    const angle = (i / 12) * Math.PI * 2;
    wire.position.set(Math.cos(angle) * 0.27, Math.sin(angle) * 0.27, 0.2);
    wire.rotation.z = angle + Math.PI / 2;
  }
  const rotor = group(head, 0, 0, 0.09);
  ball(rotor, 0.09, PAINT.white, 0, 0, 0.03);
  const leaf = new THREE.Shape().moveTo(0.05, -0.04).bezierCurveTo(0.2, -0.2, 0.42, -0.17, 0.47, 0).bezierCurveTo(0.42, 0.12, 0.2, 0.1, 0.05, 0.04);
  for (let i = 0; i < 4; i++) {
    const arm = group(rotor);
    arm.rotation.z = (i * Math.PI) / 2;
    add(arm, new THREE.ShapeGeometry(leaf), paint(PAINT.teal, { side: THREE.DoubleSide })).rotation.x = 0.35;
  }
  // Streaks of air: a still picture of a spinning fan looks switched off, these do not.
  const air = Array.from({ length: 9 }, (_, i) => {
    const angle = i * 2.4, radius = 0.12 + (i % 3) * 0.14;
    const streak = add(head, new THREE.CylinderGeometry(0.012, 0.012, 0.34, 6), new THREE.MeshBasicMaterial({ color: 0x4f9fb5, transparent: true, opacity: 0 }),
      Math.cos(angle) * radius, Math.sin(angle) * radius, 0);
    streak.rotation.x = Math.PI / 2;
    return streak;
  });
  root.rotation.y = 0.35;
  root.scale.setScalar(1.15);
  let level = 0, speed = 0;
  return {
    update(device) {
      level = device.online && device.state.on ? device.state.level : 0;
      led.material.color.setHex(stateLed(device));
    },
    animate(dt, time) {
      speed += ((level ? 2 + level * 3 : 0) - speed) * Math.min(1, dt * 2);   // spins up and runs down like a real one
      rotor.rotation.z -= dt * speed;
      air.forEach((streak, i) => {
        const t = (time * (0.35 + level * 0.2) + i / air.length) % 1;
        streak.position.z = 0.3 + t * 1.3;
        streak.material.opacity = level ? Math.sin(Math.PI * t) * 0.6 : 0;
      });
    },
  };
}

function buildLight(root) {
  cylinder(root, 0.15, 0.17, 0.05, PAINT.ink, 0, 0, 0);
  const lower = cylinder(root, 0.02, 0.02, 0.5, PAINT.steel, -0.08, 0.03, 0);
  lower.rotation.z = 0.32;
  const upper = cylinder(root, 0.02, 0.02, 0.46, PAINT.steel, 0.02, 0.47, 0);
  upper.rotation.z = -0.95;
  const shade = group(root, 0.24, 0.8, 0.02);
  shade.rotation.z = 0.3;
  add(shade, new THREE.CylinderGeometry(0.07, 0.21, 0.24, 28, 1, true), paint(0xe2703a, { side: THREE.DoubleSide }));
  const bulb = ball(shade, 0.075, glow(0xd9dcdf), 0, -0.07, 0);
  const beam = add(shade, new THREE.ConeGeometry(0.42, 0.62, 28, 1, true),
    new THREE.MeshBasicMaterial({ color: 0xffd257, transparent: true, opacity: 0.32, side: THREE.DoubleSide, depthWrite: false }), 0, -0.36, 0);
  const lamp = new THREE.PointLight(0xffc64d, 0, 3.4, 1.6);
  lamp.position.set(0, -0.2, 0.25);
  shade.add(lamp);
  root.scale.setScalar(1.25);
  return {
    update(device) {
      const lit = device.online && device.state.on;
      lamp.intensity = lit ? 6 : 0;
      beam.visible = lit;
      bulb.material.color.setHex(lit ? 0xfff0b8 : stateLed(device) === LED.fault ? LED.fault : 0xd9dcdf);
    },
  };
}

// The sensor's own little display shows the reading, so the number sits where it is measured.
function buildSensor(root) {
  block(root, 0.62, 0.42, 0.09, PAINT.white, 0, -0.21, 0.05, 0.04);
  const canvas = document.createElement("canvas");
  canvas.width = 256; canvas.height = 144;
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  const screen = add(root, new THREE.PlaneGeometry(0.48, 0.27), new THREE.MeshBasicMaterial({ map: texture }), 0, 0.02, 0.102);
  screen.castShadow = false;
  const led = ball(root, 0.022, glow(LED.off), 0.23, -0.16, 0.1);
  let shown = null;
  return {
    update(device) {
      const { temperatureC } = device.state;
      led.material.color.setHex(device.online && device.state.level > 0 ? LED.on : LED.off);
      const text = !device.online ? "no signal" : temperatureC == null ? "–" : `${temperatureC.toFixed(1)}°`;
      if (text === shown) return;
      shown = text;
      const pen = canvas.getContext("2d");
      pen.fillStyle = device.online ? "#16323a" : "#8d969d";
      pen.fillRect(0, 0, 256, 144);
      pen.fillStyle = "#ffffff";
      pen.font = `700 ${device.online ? 84 : 46}px system-ui, "Segoe UI", sans-serif`;
      pen.textAlign = "center";
      pen.textBaseline = "middle";
      pen.fillText(text, 128, 78);
      texture.needsUpdate = true;
    },
  };
}

function buildPlug(root) {
  // On the wall: the smart plug. On the counter: the coffee machine it feeds, joined by a cable.
  block(root, 0.34, 0.34, 0.05, PAINT.white, 0, -0.17, 0.03);
  const plug = block(root, 0.24, 0.24, 0.16, PAINT.white, 0, -0.12, 0.13, 0.06);
  const ring = add(root, new THREE.TorusGeometry(0.09, 0.02, 10, 32), glow(LED.off), 0, 0, 0.225);
  const cable = new THREE.CatmullRomCurve3([[0, -0.1, 0.18], [0.04, -0.34, 0.26], [0.3, -0.4, 0.3], [0.62, -0.3, 0.22]].map((p) => new THREE.Vector3(...p)));
  add(root, new THREE.TubeGeometry(cable, 30, 0.018, 8), paint(PAINT.ink));
  const machine = group(root, 0.9, -0.42, 0.34);
  block(machine, 0.5, 0.12, 0.44, PAINT.ink, 0, 0, 0);
  block(machine, 0.5, 0.66, 0.18, PAINT.ink, 0, 0, -0.13);
  block(machine, 0.5, 0.18, 0.44, 0xb5483a, 0, 0.5, 0);
  cylinder(machine, 0.075, 0.06, 0.13, PAINT.white, 0, 0.12, 0.08);
  const lamp = ball(machine, 0.03, glow(LED.off), 0.15, 0.59, 0.225);
  const steam = Array.from({ length: 4 }, () => add(machine, new THREE.SphereGeometry(0.045, 12, 10),
    new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0 }), 0, 0.3, 0.08));
  plug.receiveShadow = false;
  let on = false;
  return {
    update(device) {
      on = device.online && device.state.on;
      ring.material.color.setHex(stateLed(device));
      lamp.material.color.setHex(stateLed(device));
    },
    animate(dt, time) {
      steam.forEach((puff, i) => {
        const t = (time * 0.4 + i / steam.length) % 1;
        puff.position.set(0.3 + Math.sin(time + i * 2) * 0.03, 0.5 + t * 0.6, 0.1);
        puff.scale.setScalar(0.6 + t * 1.6);
        puff.material.opacity = on ? Math.sin(Math.PI * t) * 0.75 : 0;
      });
    },
  };
}

const BUILDERS = { fan: buildFan, light: buildLight, sensor: buildSensor, smart_plug: buildPlug };
// Where each kind stands; `port` is where messages arrive. A second device of the same kind takes the next place.
const PLACES = {
  fan: [{ at: [-2.05, 0, -1.55], port: [-1.95, 1.75, -1.4], label: [-2.05, 2.3, -1.55] }],
  light: [{ at: [-6.05, 0.81, -2.4], port: [-5.75, 1.75, -2.35], label: [-5.8, 2.05, -2.4] }],
  sensor: [{ at: [-0.65, 1.75, -3], port: [-0.65, 1.75, -2.85], label: [-0.65, 2.05, -2.9] },
           { at: [0.8, 1.75, -3], port: [0.8, 1.75, -2.85], label: [0.8, 2.05, -2.9] }],
  smart_plug: [{ at: [3.75, 1.35, -3], port: [3.75, 1.35, -2.7], label: [4.1, 1.9, -2.8] }],
};
export function buildDevice(scene, kind, index) {
  const places = PLACES[kind];
  const place = places[index % places.length];
  const shift = Math.floor(index / places.length) * 0.7;   // more devices than places: stand beside the first one
  const point = ([x, y, z]) => new THREE.Vector3(x + shift, y, z);
  const root = group(scene);
  root.position.copy(point(place.at));
  const model = BUILDERS[kind](root);
  const materials = [];
  root.traverse((node) => { if (node.material?.isMeshLambertMaterial) materials.push({ material: node.material, color: node.material.color.clone() }); });
  const grey = new THREE.Color(0xc3c9ce);
  return {
    root, port: point(place.port), label: point(place.label),
    update(device) {
      for (const { material, color } of materials) material.color.copy(color).lerp(grey, device.online ? 0 : 0.8);
      model.update(device);
    },
    animate: model.animate ?? (() => {}),
  };
}

// ---- hub and broker ---------------------------------------------------------------------------------------
export function buildServer(scene) {
  const cabinet = group(scene, -4.95, 0, 1.25);
  block(cabinet, 3.0, 0.62, 0.75, PAINT.wood, 0, 0.06, 0);
  for (const x of [-0.74, 0.74]) block(cabinet, 1.4, 0.5, 0.03, PAINT.darkWood, x, 0.12, 0.38, 0.01);

  const hub = group(scene, -5.85, 0.68, 1.25);
  block(hub, 0.95, 0.34, 0.6, PAINT.white, 0, 0.03, 0, 0.08);
  block(hub, 0.8, 0.05, 0.02, PAINT.ink, 0, 0.12, 0.31, 0.01);
  const lights = [-0.24, -0.12, 0, 0.12, 0.24].map((x) => ball(hub, 0.022, glow(LED.on), x, 0.145, 0.325));
  // A little house on top says "this one is your home's brain" without words.
  const roof = new THREE.Shape().moveTo(-0.24, 0).lineTo(0, 0.2).lineTo(0.24, 0).closePath();
  block(hub, 0.34, 0.2, 0.2, PAINT.teal, 0, 0.37, 0, 0.01);
  add(hub, new THREE.ExtrudeGeometry(roof, { depth: 0.26, bevelEnabled: false }), paint(0xb5483a), 0, 0.56, -0.13);

  // The broker is a post office: pigeon-holes with letters in them.
  const broker = group(scene, -4.05, 0.68, 1.25);
  block(broker, 1.05, 0.08, 0.5, PAINT.door, 0, 0, 0, 0.01);
  block(broker, 1.05, 0.72, 0.06, PAINT.door, 0, 0, -0.22, 0.01);
  for (const y of [0.32, 0.66]) block(broker, 1.05, 0.06, 0.5, PAINT.door, 0, y, 0, 0.01);
  for (const x of [-0.5, -0.17, 0.17, 0.5]) block(broker, 0.05, 0.7, 0.5, PAINT.door, x, 0, 0, 0.01);
  [[-0.33, 0.09], [0, 0.09], [0, 0.39], [0.33, 0.39]].forEach(([x, y], i) => {
    block(broker, 0.2, 0.14, 0.02, PAINT.white, x, y, 0.2, 0.005).rotation.set(-0.15, 0, i % 2 ? 0.08 : -0.06);
  });
  return {
    hub: { root: hub, port: new THREE.Vector3(-5.85, 1.45, 1.25), label: new THREE.Vector3(-5.85, 1.6, 1.25) },
    broker: { root: broker, port: new THREE.Vector3(-4.05, 1.42, 1.25), label: new THREE.Vector3(-4.05, 1.55, 1.25) },
    setLive: (live) => lights.forEach((light) => light.material.color.setHex(live ? LED.on : LED.fault)),
    animate(time) { lights.forEach((light, i) => light.scale.setScalar(Math.sin(time * 3 + i * 1.7) > 0 ? 1.15 : 0.7)); },
  };
}

// ---- people -----------------------------------------------------------------------------------------------
export function buildPerson(scene, { shirt, trousers = PAINT.ink, holds = null, hood = false }) {
  const root = group(scene);
  const limb = (x, y, length, radius, color) => {
    const pivot = group(root, x, y, 0);
    add(pivot, new THREE.CapsuleGeometry(radius, length, 6, 14), paint(color), 0, -length / 2, 0);
    return pivot;
  };
  const legs = [limb(-0.1, 0.72, 0.56, 0.085, trousers), limb(0.1, 0.72, 0.56, 0.085, trousers)];
  const arms = [limb(-0.27, 1.24, 0.42, 0.06, shirt), limb(0.27, 1.24, 0.42, 0.06, shirt)];
  add(root, new THREE.CapsuleGeometry(0.2, 0.36, 8, 20), paint(shirt), 0, 1.0, 0).scale.z = 0.75;
  ball(root, 0.17, PAINT.skin, 0, 1.55, 0);
  const hair = ball(root, hood ? 0.215 : 0.182, hood ? shirt : PAINT.hair, 0, hood ? 1.56 : 1.59, hood ? -0.055 : -0.03);
  hair.scale.y = hood ? 1.05 : 0.95;
  if (holds) {
    for (const arm of arms) arm.rotation.x = -1.15;
    const thing = group(root, 0, 1.1, 0.42);
    if (holds === "phone") {
      block(thing, 0.2, 0.36, 0.03, PAINT.ink, 0, -0.05, 0, 0.015).rotation.x = -0.5;
      const face = add(thing, new THREE.PlaneGeometry(0.17, 0.31), glow(0x7fd0ff), 0, 0.11, -0.03);
      face.rotation.set(-0.5, Math.PI, 0);
    } else {
      block(thing, 0.5, 0.03, 0.32, PAINT.ink, 0, -0.06, 0, 0.01);
      block(thing, 0.5, 0.34, 0.03, PAINT.ink, 0, -0.04, 0.17, 0.01).rotation.x = 0.25;
    }
  }
  return {
    root,
    reach(out) { arms[1].rotation.x = out ? -1.45 : 0; },
    walk(phase) {   // null = standing still
      const swing = phase === null ? 0 : Math.sin(phase) * 0.6;
      legs[0].rotation.x = swing; legs[1].rotation.x = -swing;
      if (!holds) { arms[0].rotation.x = -swing * 0.8; arms[1].rotation.x = swing * 0.8; }
    },
  };
}
