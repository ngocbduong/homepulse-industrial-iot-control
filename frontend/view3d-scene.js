// The stage of the 3D view: light, camera, labels that never cover each other, and letters that travel between things.
import * as THREE from "./vendor/three.module.min.js";
import { OrbitControls } from "./vendor/OrbitControls.js";
import { el } from "./common.js";

const MAX_LETTERS = 120;
// Each view names the points that must fit on the screen and the side it is seen from, so it works on a phone as well.
const HOUSE = [[-6.9, 2.7, -3], [6.3, 2.7, -3], [-6.8, 0, 2.5], [6.2, 0, 2.5]];
const PEOPLE_OUTSIDE = [[-7.2, 0, 4.3], [-7.2, 2, 4.3], [-1.8, 0, 4.3]];
const VIEWS = {
  home: { points: HOUSE, target: [-0.3, 0.9, -0.4], azimuth: -0.1, elevation: 0.5 },
  messages: { points: [...HOUSE, ...PEOPLE_OUTSIDE], target: [-0.6, 0.6, 0.4], azimuth: -0.14, elevation: 0.62 },
};
VIEWS.security = VIEWS.messages;
const calm = matchMedia("(prefers-reduced-motion: reduce)");

export function createStage(canvas, labelLayer, onPick) {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0xe9eff0);
  scene.fog = new THREE.Fog(0xe9eff0, 26, 52);
  const camera = new THREE.PerspectiveCamera(32, 1, 0.1, 120);
  const controls = new OrbitControls(camera, canvas);
  controls.enableDamping = true;
  controls.maxPolarAngle = Math.PI / 2.1;
  controls.minDistance = 5;

  scene.add(new THREE.HemisphereLight(0xffffff, 0xd8cdbb, 2.1));
  const sun = new THREE.DirectionalLight(0xfff4e2, 2.0);
  sun.position.set(-5, 11, 9);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  Object.assign(sun.shadow.camera, { left: -11, right: 11, top: 9, bottom: -9, far: 32 });
  sun.shadow.normalBias = 0.03;
  scene.add(sun);

  // ---- camera ----
  let view = "home", moved = false, flight = null;
  controls.addEventListener("start", () => { moved = true; flight = null; });
  function shot(name) {
    const { points, azimuth, elevation } = VIEWS[name];
    const target = new THREE.Vector3(...VIEWS[name].target);
    const direction = new THREE.Vector3(Math.sin(azimuth) * Math.cos(elevation), Math.sin(elevation), Math.cos(azimuth) * Math.cos(elevation));
    const probe = camera.clone();
    const corner = new THREE.Vector3();
    const fits = (distance) => {
      probe.position.copy(target).addScaledVector(direction, distance);
      probe.lookAt(target);
      probe.updateMatrixWorld();
      return points.every((point) => {
        corner.set(...point).project(probe);
        return Math.abs(corner.x) < 0.96 && corner.y > -0.88 && corner.y < 0.76;   // room for labels at the top
      });
    };
    let distance = 6;
    while (distance < 60 && !fits(distance)) distance += 0.25;
    controls.maxDistance = distance * 1.6;
    return { target, position: new THREE.Vector3().copy(target).addScaledVector(direction, distance) };
  }
  function show(name) {
    view = name;
    moved = false;
    const to = shot(name);
    if (calm.matches) { camera.position.copy(to.position); controls.target.copy(to.target); return; }
    flight = { from: { position: camera.position.clone(), target: controls.target.clone() }, to, t: 0 };
  }
  function resize() {
    const { clientWidth: width, clientHeight: height } = canvas.parentElement;
    const ratio = renderer.getPixelRatio();
    if (canvas.width !== Math.floor(width * ratio) || canvas.height !== Math.floor(height * ratio)) {
      renderer.setSize(width, height, false);
      camera.aspect = width / height;
      camera.updateProjectionMatrix();
      labelLayer.classList.toggle("compact", width < 620);
      if (!moved) {
        const { position, target } = shot(view);
        camera.position.copy(position);
        controls.target.copy(target);
        flight = null;
      }
    }
    return { width, height };
  }

  // ---- picking: a click, not the end of a drag ----
  const pickable = [];
  let pressed = null;
  const hit = (event) => {
    const box = canvas.getBoundingClientRect();
    const ray = new THREE.Raycaster();
    ray.setFromCamera(new THREE.Vector2(((event.clientX - box.left) / box.width) * 2 - 1, 1 - ((event.clientY - box.top) / box.height) * 2), camera);
    const found = ray.intersectObjects(pickable.filter(({ root }) => root.visible).map(({ root }) => root), true)[0];
    if (!found) return null;
    for (let node = found.object; node; node = node.parent) {
      const item = pickable.find(({ root }) => root === node);
      if (item) return item.id;
    }
    return null;
  };
  canvas.addEventListener("pointerdown", (event) => { pressed = { x: event.clientX, y: event.clientY }; });
  canvas.addEventListener("pointerup", (event) => {
    if (pressed && Math.hypot(event.clientX - pressed.x, event.clientY - pressed.y) < 6) onPick(hit(event));
    pressed = null;
  });
  canvas.addEventListener("pointermove", (event) => {
    if (event.buttons === 0 && event.pointerType === "mouse") canvas.style.cursor = hit(event) ? "pointer" : "grab";
  });

  // ---- labels ----
  const labels = new Set();
  // `position` is followed live. `views` limits a label to some views.
  function addLabel(position, title, { id = null, className = "", views = null, lift = 0 } = {}) {
    const name = el("b", { text: title }), sub = el("small", {});
    const attrs = { class: `tag ${className}` };
    const node = id ? el("button", { ...attrs, type: "button", onclick: () => onPick(id) }, name, sub) : el("div", attrs, name, sub);
    labelLayer.append(node);
    const label = {
      node, position, lift, views, hidden: false,
      set(text, status = "") { if (sub.textContent !== text) sub.textContent = text; node.dataset.status = status; },
      setTitle(text) { if (name.textContent !== text) name.textContent = text; },
      remove() { node.remove(); labels.delete(label); },
    };
    labels.add(label);
    return label;
  }
  const projected = new THREE.Vector3();
  function placeLabels(width, height) {
    const items = [];
    for (const label of labels) {
      const shown = !label.hidden && (!label.views || label.views.includes(view));
      if (label.node.hidden === shown) label.node.hidden = !shown;
      if (!shown) continue;
      projected.copy(label.position);
      projected.y += label.lift;
      projected.project(camera);
      items.push({ label, x: (projected.x * 0.5 + 0.5) * width, y: (0.5 - projected.y * 0.5) * height, behind: projected.z > 1 });
    }
    for (const item of items) { item.w = item.label.node.offsetWidth; item.h = item.label.node.offsetHeight; }   // read once, then write
    // The label nearest the viewer keeps its place; one that would cover it moves up and gets a longer stalk.
    items.sort((a, b) => b.y - a.y);
    const placed = [];
    for (const item of items) {
      const left = Math.max(4, Math.min(width - item.w - 4, item.x - item.w / 2));
      let bottom = item.y - 12;
      for (let blocked = true; blocked;) {
        const other = placed.find((p) => left < p.right + 4 && left + item.w + 4 > p.left && bottom > p.top - 4 && bottom - item.h < p.bottom + 4);
        blocked = !!other;
        if (other) bottom = other.top - 5;
      }
      bottom = Math.max(bottom, item.h + 4);
      placed.push({ left, right: left + item.w, top: bottom - item.h, bottom });
      const { style } = item.label.node;
      style.zIndex = items.length - placed.length;   // a stalk passes behind the labels below it
      style.opacity = item.behind ? "0" : "1";
      style.transform = `translate(${left.toFixed(1)}px, ${(bottom - item.h).toFixed(1)}px)`;
      style.setProperty("--stalk", `${Math.max(0, item.y - bottom).toFixed(1)}px`);
      style.setProperty("--stalk-x", `${Math.max(8, Math.min(item.w - 8, item.x - left)).toFixed(1)}px`);
    }
  }

  // ---- links and letters ----
  const curves = new Map();   // "a>b" -> curve; the way back is the same line, run backwards
  const arc = (a, b, lift) => new THREE.QuadraticBezierCurve3(a, new THREE.Vector3().addVectors(a, b).multiplyScalar(0.5).setY(Math.max(a.y, b.y) + lift), b);
  function connectPorts(a, from, b, to, lift = 0.7) { curves.set(`${a}>${b}`, arc(from, to, lift)); }
  // A solid line cannot be read by others on the network, a dashed one can.
  function drawLink(a, b, color, solid, opacity = 1) {
    const curve = curves.get(`${a}>${b}`);
    const root = new THREE.Group();
    const material = new THREE.MeshBasicMaterial({ color, opacity, transparent: opacity < 1 });
    if (solid) root.add(new THREE.Mesh(new THREE.TubeGeometry(curve, 48, 0.02, 6), material));
    else {
      const count = Math.max(4, Math.round(curve.getLength() / 0.3));
      const dash = new THREE.CylinderGeometry(0.02, 0.02, 1, 6).rotateX(Math.PI / 2);
      for (let i = 0; i < count; i++) {
        const mesh = new THREE.Mesh(dash, material);
        const from = curve.getPointAt((i + 0.2) / count), to = curve.getPointAt((i + 0.8) / count);
        mesh.position.lerpVectors(from, to, 0.5);
        mesh.lookAt(to);
        mesh.scale.z = from.distanceTo(to);
        root.add(mesh);
      }
    }
    scene.add(root);
    return {
      root, middle: curve.getPointAt(0.5), paint: (value) => material.color.setHex(value),
      remove() { scene.remove(root); material.dispose(); root.children.forEach((mesh) => mesh.geometry.dispose()); },
    };
  }

  const letterTexture = (() => {
    const paper = document.createElement("canvas");
    paper.width = 128; paper.height = 96;
    const pen = paper.getContext("2d");
    pen.fillStyle = "#fff";
    pen.beginPath(); pen.roundRect(6, 10, 116, 76, 10); pen.fill();
    pen.strokeStyle = "rgba(20,28,36,.55)"; pen.lineWidth = 7; pen.lineJoin = "round";
    pen.stroke();
    pen.beginPath(); pen.moveTo(12, 18); pen.lineTo(64, 56); pen.lineTo(116, 18); pen.stroke();
    const texture = new THREE.CanvasTexture(paper);
    texture.colorSpace = THREE.SRGBColorSpace;
    return texture;
  })();
  const letters = [], rings = [];
  // Sends a letter along `path` (port ids) and resolves when it has arrived. `stopAt` (0..1) halts it early.
  function send(path, color, { stopAt = 1, speed = 4.2, size = 0.42 } = {}) {
    const legs = path.slice(1).map((to, i) => {
      const forward = curves.get(`${path[i]}>${to}`), curve = forward ?? curves.get(`${to}>${path[i]}`);
      return curve && { curve, back: !forward, length: curve.getLength() };
    });
    // A hidden tab draws nothing, so letters would only pile up until it is opened again.
    if (!legs.length || legs.includes(undefined) || document.hidden || letters.length >= MAX_LETTERS) return Promise.resolve(null);
    const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: letterTexture, color, depthTest: false }));
    sprite.renderOrder = 5;
    sprite.scale.set(size, size * 0.75, 1);
    scene.add(sprite);
    const total = legs.reduce((sum, leg) => sum + leg.length, 0);
    return new Promise((resolve) => letters.push({ sprite, legs, travelled: 0, limit: total * stopAt, speed, resolve }));
  }
  function moveLetters(dt) {
    for (let i = letters.length - 1; i >= 0; i--) {
      const letter = letters[i];
      letter.travelled = Math.min(letter.travelled + letter.speed * dt, letter.limit);
      let rest = letter.travelled, leg = 0;
      while (leg < letter.legs.length - 1 && rest > letter.legs[leg].length) rest -= letter.legs[leg++].length;
      const { curve, back, length } = letter.legs[leg];
      const t = Math.min(rest / length, 1);
      curve.getPointAt(back ? 1 - t : t, letter.sprite.position);
      if (letter.travelled < letter.limit) continue;
      scene.remove(letter.sprite);
      letter.sprite.material.dispose();
      letters.splice(i, 1);
      letter.resolve(letter.sprite.position);
    }
    for (let i = rings.length - 1; i >= 0; i--) {
      const ring = rings[i];
      ring.age += dt;
      ring.mesh.quaternion.copy(camera.quaternion);
      ring.mesh.scale.setScalar(1 + ring.age * 2.5);
      ring.mesh.material.opacity = Math.max(0, 1 - ring.age / 0.9);
      if (ring.age > 0.9) { scene.remove(ring.mesh); ring.mesh.material.dispose(); rings.splice(i, 1); }
    }
  }
  const ringGeometry = new THREE.RingGeometry(0.26, 0.33, 40);
  // Says in one word what just happened at a point: a ring plus a short label.
  function flash(position, text, color, status) {
    if (!position) return;
    const mesh = new THREE.Mesh(ringGeometry, new THREE.MeshBasicMaterial({ color, transparent: true, depthTest: false }));
    mesh.position.copy(position);
    mesh.renderOrder = 6;
    scene.add(mesh);
    rings.push({ mesh, age: 0 });
    const label = addLabel(position.clone(), text, { className: `flash ${status}`, lift: 0.25 });
    setTimeout(label.remove, 2200);
  }

  // ---- loop ----
  function run(step) {
    const clock = new THREE.Clock();
    let time = 0;
    const frame = () => {
      const dt = Math.min(clock.getDelta(), 1);   // real time even on a slow machine, or letters would queue up
      time += dt;
      const { width, height } = resize();
      if (flight) {
        flight.t = Math.min(flight.t + dt / 0.9, 1);
        const ease = flight.t * flight.t * (3 - 2 * flight.t);
        camera.position.lerpVectors(flight.from.position, flight.to.position, ease);
        controls.target.lerpVectors(flight.from.target, flight.to.target, ease);
        if (flight.t === 1) flight = null;
      }
      controls.update();
      step(dt, time);
      moveLetters(dt);
      renderer.render(scene, camera);
      placeLabels(width, height);
      requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
  }

  return { scene, addLabel, addPickable: (id, root) => pickable.push({ id, root }), connectPorts, drawLink, send, flash, show, reset: () => show(view), run };
}
