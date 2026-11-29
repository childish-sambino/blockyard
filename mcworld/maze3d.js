// The dashboard's 3D maze map: every floor drawn as a see-through layer, spread apart so
// all of them show at once, with live player markers. Loaded by dashboard.html.
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { CSS2DObject, CSS2DRenderer } from "three/addons/renderers/CSS2DRenderer.js";

const GAP = 4; // vertical space between floors, in cells
const box = document.getElementById("maze3d");
const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
box.appendChild(renderer.domElement);
renderer.domElement.tabIndex = 0;
renderer.domElement.setAttribute("role", "img");
renderer.domElement.setAttribute("aria-label", "3D map of the maze with a marker for each player; the Players list says where each one is");
// Labels are HTML laid over the canvas, so they stay a readable size however far the camera pulls back.
const labels = new CSS2DRenderer();
Object.assign(labels.domElement.style, { position: "absolute", top: "0", left: "0", pointerEvents: "none" });
box.appendChild(labels.domElement);
const scene = new THREE.Scene();
scene.add(new THREE.AmbientLight(0xffffff, 0.75));
const sun = new THREE.DirectionalLight(0xffffff, 0.9);
sun.position.set(0.4, 1, 0.6);
scene.add(sun);
const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 1000);
const controls = new OrbitControls(camera, renderer.domElement);
controls.listenToKeyEvents(renderer.domElement);  // arrow keys pan once the map has focus
let home = null; // the camera's starting view, for Reset view

let layout = null; // the maze from /api/maze
let world = null;
let routeMeshes = [];
const players = new Map(); // name -> {group, trail}

const colorOf = (name) => window.playerColor(name);  // set by dashboard.html, so a player has one color everywhere
const material = (color, opacity = 1) =>
  new THREE.MeshLambertMaterial({ color, transparent: opacity < 1, opacity, depthWrite: opacity >= 1 });

function resize() {
  const w = box.clientWidth || 600;
  // 4:3, but short enough that the panel below still starts in the first screen.
  const h = Math.round(Math.min(w * 0.75, Math.max(320, innerHeight - 300)));
  renderer.setSize(w, h);
  labels.setSize(w, h);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
}
addEventListener("resize", resize);

function label(text, color) {
  const div = document.createElement("div");
  div.className = color ? "maplabel" : "maplabel marker";
  div.textContent = text;
  if (color) div.style.color = color;
  return new CSS2DObject(div);
}

function build(m) {
  // A label's element only leaves the page when the label itself is removed, not when its group is.
  for (const entry of players.values()) entry.label.removeFromParent();
  scene.clear();
  scene.add(new THREE.AmbientLight(0xffffff, 0.75), sun);
  players.clear();
  routeMeshes = [];
  const onRoute = new Set(m.route.map((c) => c.join()));
  const tile = new THREE.BoxGeometry(0.62, 0.08, 0.62);
  for (let f = 0; f < m.floors; f++) {
    const plate = new THREE.Mesh(new THREE.BoxGeometry(m.size, 0.02, m.size), material(0x2c3344, 0.35));
    plate.position.set((m.size - 1) / 2, f * GAP - 0.06, (m.size - 1) / 2);
    scene.add(plate);
  }
  const add = (geo, x, y, z, key) => {
    const mesh = new THREE.Mesh(geo, material(0x6c7fa8, 0.75));
    mesh.position.set(x, y, z);
    if (key && onRoute.has(key)) routeMeshes.push(mesh);
    scene.add(mesh);
  };
  for (const [x, z, f] of m.cells) add(tile, x, f * GAP, z, [x, z, f].join());
  for (const [[ax, az, af], [bx, bz]] of m.edges) {
    const geo = ax === bx ? new THREE.BoxGeometry(0.62, 0.08, 0.38) : new THREE.BoxGeometry(0.38, 0.08, 0.62);
    const both = onRoute.has([ax, az, af].join()) && onRoute.has([bx, bz, af].join());
    add(geo, (ax + bx) / 2, af * GAP, (az + bz) / 2, both ? [ax, az, af].join() : null);
  }
  for (const [x, z, f] of m.ladders) {
    const pole = new THREE.Mesh(new THREE.CylinderGeometry(0.07, 0.07, GAP, 8), material(0x9fd4ff));
    pole.position.set(x, f * GAP + GAP / 2, z);
    scene.add(pole);
  }
  const marker = (cell, color, text) => {
    const [x, z, f] = cell;
    const cone = new THREE.Mesh(new THREE.ConeGeometry(0.3, 0.7, 12), material(color));
    cone.position.set(x, f * GAP + 0.5, z);
    scene.add(cone);
    const l = label(text);
    l.position.set(x, f * GAP + 1.4, z);
    scene.add(l);
  };
  marker(m.entrance, 0x3fbf7f, "Start");
  marker(m.exit, 0xf2c14e, "Exit");
  const mid = new THREE.Vector3((m.size - 1) / 2, ((m.floors - 1) * GAP) / 2, (m.size - 1) / 2);
  controls.target.copy(mid);
  camera.position.set(mid.x + m.size * 0.9, mid.y + m.size * 1.0, mid.z + m.size * 1.3);
  controls.update();
  home = { position: camera.position.clone(), target: controls.target.clone() };
  showRoute(document.getElementById("showroute").checked);
}

function showRoute(on) {
  for (const mesh of routeMeshes) mesh.material = material(on ? 0xf2c14e : 0x6c7fa8, on ? 1 : 0.75);
}
document.getElementById("showroute").onchange = (e) => showRoute(e.target.checked);

// World position -> map position: cell centers sit on whole numbers, floors GAP apart.
function place(p) {
  const m = layout;
  return new THREE.Vector3(
    (p.x - m.origin[0] - 1 - m.W / 2) / m.P,
    ((p.y - m.origin[1] - 1) / m.H) * GAP + 0.45,
    (p.z - m.origin[2] - 1 - m.W / 2) / m.P,
  );
}

function update(state) {
  if (!layout) return;
  const seen = new Set();
  for (const p of state.players) {
    if (p.x === undefined) continue;
    seen.add(p.n);
    let entry = players.get(p.n);
    if (!entry) {
      const group = new THREE.Group();
      // Drawn last and over everything (the see-through floors are drawn in the same late pass),
      // so floors above never hide a player.
      const dot = new THREE.Mesh(new THREE.SphereGeometry(0.45, 16, 12), new THREE.MeshBasicMaterial({ color: new THREE.Color(colorOf(p.n)), depthTest: false, transparent: true }));
      dot.renderOrder = 10;
      group.add(dot);
      const l = label(p.n, colorOf(p.n));
      l.position.y = 1.1;
      group.add(l);
      scene.add(group);
      entry = { group, dot, label: l, trail: null, target: place(p) };
      group.position.copy(entry.target);
      players.set(p.n, entry);
    }
    entry.target = place(p);
    if (entry.trail) scene.remove(entry.trail);
    entry.trail = null;
    // Strayed: draw the way back to the route in red, so it's clear which branch they took.
    if (p.back && p.back.length > 1) {
      const pts = p.back.map(([x, z, f]) => new THREE.Vector3(x, f * GAP + 0.2, z));
      entry.trail = new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts), new THREE.LineBasicMaterial({ color: 0xff7f73 }));
      scene.add(entry.trail);
    }
  }
  for (const [name, entry] of players) {
    if (seen.has(name)) continue;
    entry.label.removeFromParent();
    scene.remove(entry.group);
    if (entry.trail) scene.remove(entry.trail);
    players.delete(name);
  }
}

async function load(w) {
  world = w;
  const r = await fetch(`/api/maze?w=${encodeURIComponent(w)}`).then((r) => r.json());
  layout = r.maze;
  box.parentElement.hidden = !layout;
  document.querySelector(".mapnote").hidden = !!layout;
  if (layout) {
    resize();
    build(layout);
  }
  return !!layout;
}

(function loop() {
  requestAnimationFrame(loop);
  for (const entry of players.values()) entry.group.position.lerp(entry.target, 0.08);
  renderer.render(scene, camera);
  labels.render(scene, camera);
})();

// Picks one player out (or none): a bigger dot and an outlined label.
function highlight(name) {
  for (const [n, entry] of players) {
    const on = n === name;
    entry.dot.scale.setScalar(on ? 1.7 : 1);
    entry.label.element.classList.toggle("hot", on);
  }
}

function resetView() {
  if (!home) return;
  camera.position.copy(home.position);
  controls.target.copy(home.target);
  controls.update();
}

// Not window.maze3d: that name is the map's own element (by its id) until this module has loaded.
window.mazeMap = { update, load, highlight, resetView, get world() { return world; } };
