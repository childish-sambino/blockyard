"""Pictures of a world snapshot: a top-down map PNG and standalone 3D viewer pages."""

import hashlib
import json
import struct
import zlib

COLORS = {
    "smooth_quartz": "#ece7e1", "quartz_bricks": "#e8e2da", "quartz_slab": "#ece7e1", "white_concrete": "#d9dde0",
    "light_blue_terracotta": "#7f8fa3", "light_gray_wool": "#b8b8b4", "brick_block": "#a4573f",
    "gold_block": "#f5d33b",
    "lava": "#ff6a00",
    "flowing_lava": "#ff6a00",
    "water": "#3f76e4",
    "flowing_water": "#3f76e4",
    "bubble_column": "#5f8ff0",
    "grass_block": "#6aa84f",
    "dirt": "#8b5a2b",
    "coarse_dirt": "#77553a",
    "dirt_with_roots": "#8b5a2b",
    "podzol": "#6a4b2b",
    "mud": "#3c3837",
    "farmland": "#5b3b1f",
    "sand": "#dbcf8e",
    "red_sand": "#be6621",
    "gravel": "#8a8079",
    "clay": "#a0a6b3",
    "snow": "#f5fafa",
    "snow_layer": "#f5fafa",
    "ice": "#91b7fd",
    "packed_ice": "#8db4fa",
    "birch_log": "#e3dfd2",
    "oak_log": "#6b5132",
    "spruce_log": "#3b2a17",
    "dark_oak_log": "#3c2e1a",
    "coal_ore": "#3a3a3a",
    "copper_ore": "#b4684d",
    "iron_ore": "#c7a58a",
    "diamond_block": "#5ee8e0",
    "emerald_block": "#2fd166",
    "iron_block": "#dcdcdc",
    "redstone_block": "#b01b0b",
    "lapis_block": "#1f4aa8",
    "netherite_block": "#433e3f",
    "glass": "#cfe8ef",
    "glowstone": "#f9d49c",
    "sea_lantern": "#c9e1dc",
    "prismarine": "#63a49b",
    "obsidian": "#14121d",
    "bedrock": "#353535",
    "tnt": "#d6432f",
    "bookshelf": "#7a5b34",
    "chest": "#a2732e",
    "crafting_table": "#8a5a32",
    "furnace": "#6d6d6d",
    "torch": "#ffd54a",
    "lantern": "#e8a74d",
    "iron_chain": "#3e4453",
    "chain": "#3e4453",
    "lectern": "#a2834f",
    "mangrove_log": "#54432b",
}
# Terracotta is muted, not the dye color: lime terracotta is olive.
TERRACOTTA = {
    "white": "#d1b2a1", "orange": "#a15325", "magenta": "#95576c", "light_blue": "#706c8a", "yellow": "#ba8523",
    "lime": "#677534", "pink": "#a14e4e", "gray": "#392a23", "light_gray": "#876b62", "cyan": "#575b5b",
    "purple": "#764656", "blue": "#4a3b5b", "brown": "#4d3323", "green": "#4c532a", "red": "#8f3d2e", "black": "#251610",
}
GLAZED = {
    "white": "#bcd4ca", "orange": "#d58a3e", "magenta": "#d064bf", "light_blue": "#5fa5d1", "yellow": "#eac058",
    "lime": "#a2c537", "pink": "#eb9ab5", "gray": "#535a5d", "light_gray": "#90a6a7", "cyan": "#34767d",
    "purple": "#6d309c", "blue": "#2f408b", "brown": "#77604a", "green": "#75923b", "red": "#b53b35", "black": "#431e20",
}
WOODS = {
    "dark_oak": "#42291a", "oak": "#a2834f", "spruce": "#735531", "birch": "#c0af79", "jungle": "#a07351",
    "acacia": "#a85a32", "mangrove": "#763631", "cherry": "#e2b2ab", "bamboo": "#c2ad50", "crimson": "#653147",
    "warped": "#2b6963", "pale_oak": "#e4d9d6",
}
DYES = [
    ("light_blue", "#3aafd9"), ("light_gray", "#8e8e86"), ("white", "#e9ecec"), ("orange", "#f07613"),
    ("magenta", "#bd44b3"), ("yellow", "#f8c627"), ("lime", "#70b919"), ("pink", "#ed8dac"), ("gray", "#3e4447"),
    ("cyan", "#158991"), ("purple", "#792aac"), ("blue", "#35399d"), ("brown", "#724728"), ("green", "#546d1b"),
    ("red", "#a12722"), ("black", "#141519"),
]
SEE_THROUGH = {"water", "flowing_water", "bubble_column", "glass"}
FLORA = {
    "short_grass", "tall_grass", "fern", "large_fern", "bush", "poppy", "dandelion", "leaf_litter", "wildflowers",
    "azure_bluet", "oxeye_daisy", "cornflower", "lily_of_the_valley", "lilac", "rose_bush", "peony", "sunflower",
    "seagrass", "tall_seagrass", "kelp", "kelp_plant", "deadbush", "vine", "glow_lichen", "firefly_bush",
    "short_dry_grass", "tall_dry_grass", "pink_petals", "sweet_berry_bush", "brown_mushroom", "red_mushroom",
}
SKIP = {"air", "light_block_10", "light_block_15", "structure_void", "barrier"} | FLORA


def skipped(name):
    return name in SKIP or name.startswith("light_block") or name.endswith("_tulip")


def color(name):
    if name in COLORS:
        return COLORS[name]
    if "leaves" in name:
        return "#d9a3c4" if "cherry" in name else "#5a8f3a"
    if name.endswith(("_log", "_wood", "_stem")):
        return "#6b5132"
    if "planks" in name or name.endswith(("_stairs", "_slab", "_fence", "_door", "_trapdoor", "_fence_gate")):
        wood = next((w for w in WOODS if name.startswith(w)), None)  # dark_oak before oak
        if wood:
            return WOODS[wood]
    if "terracotta" in name:
        table = GLAZED if "glazed" in name else TERRACOTTA
        return next((hexc for c, hexc in sorted(table.items(), key=lambda kv: -len(kv[0])) if name.startswith(c)), "#985e43")
    if any(k in name for k in ("wool", "concrete", "carpet", "stained_glass", "candle", "shulker", "bed")):
        for c, hexc in DYES:
            if name.startswith(c):
                return hexc
    if "deepslate" in name or "blackstone" in name or "basalt" in name:
        return "#45454d"
    if "tuff" in name:
        return "#6d6e66"
    if "brick" in name and "stone" not in name and "mud" not in name:
        return "#975a4a"
    if any(k in name for k in ("stone", "cobble", "andesite", "diorite", "granite", "calcite", "ore", "slate")):
        return "#7f7f7f"
    if "sandstone" in name:
        return "#d8cb94"
    h = hashlib.md5(name.encode()).hexdigest()
    return f"#{h[:6]}"


def _rgb(hexc):
    return tuple(int(hexc[i : i + 2], 16) for i in (1, 3, 5))


# --- top-down map --------------------------------------------------------------


def top_down(world, x1, z1, x2, z2, y_max=200):
    """[(x, z) -> (block, y)] for every column with something solid, looking straight down."""
    out = {}
    for cx in range(x1 >> 4, (x2 >> 4) + 1):
        for cz in range(z1 >> 4, (z2 >> 4) + 1):
            subs = world.subchunks_of(cx, cz)
            todo = {(x, z) for x in range(cx * 16, cx * 16 + 16) for z in range(cz * 16, cz * 16 + 16) if x1 <= x <= x2 and z1 <= z <= z2}
            for sy in subs:
                if not todo or sy * 16 > y_max:
                    continue
                blocks = world.subchunk(cx, sy, cz)
                for x, z in list(todo):
                    base = ((x & 15) * 16 + (z & 15)) * 16
                    for ly in range(15, -1, -1):
                        b = blocks[base + ly]
                        if not skipped(b):
                            out[(x, z)] = (b, sy * 16 + ly)
                            todo.discard((x, z))
                            break
    return out


def png(width, height, rows):
    """rows: list of bytes objects of RGB triples."""
    raw = b"".join(b"\x00" + r for r in rows)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )


def map_png(world, x1, z1, x2, z2):
    cols = top_down(world, x1, z1, x2, z2)
    rows = []
    for z in range(z1, z2 + 1):
        row = bytearray()
        for x in range(x1, x2 + 1):
            if (x, z) not in cols:
                row += bytes((22, 26, 34))
                continue
            b, y = cols[(x, z)]
            r, g, bl = _rgb(color(b))
            shade = max(0.55, min(1.25, 0.85 + (y - 64) / 60))
            # A darker edge where the ground steps down to the north makes height readable.
            north = cols.get((x, z - 1))
            if north and north[1] > y:
                shade *= 0.8
            row += bytes(min(255, int(c * shade)) for c in (r, g, bl))
        rows.append(bytes(row))
    return png(x2 - x1 + 1, z2 - z1 + 1, rows)


# --- 3D viewer -----------------------------------------------------------------

_SIDES = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))


def visible_blocks(world, box, changed=None):
    """Blocks in box with at least one open side: [(x, y, z, name, changed?)] relative to the box corner."""
    (x1, y1, z1), (x2, y2, z2) = box
    out = []
    for x in range(x1, x2 + 1):
        for y in range(y1, y2 + 1):
            for z in range(z1, z2 + 1):
                b = world.block(x, y, z)
                if skipped(b):
                    continue
                exposed = b in SEE_THROUGH or any(
                    skipped(a) or a in SEE_THROUGH for a in (world.block(x + dx, y + dy, z + dz) for dx, dy, dz in _SIDES)
                )
                is_new = changed is not None and (x, y, z) in changed
                if exposed or is_new:
                    out.append((x - x1, y - y1, z - z1, b, int(is_new)))
    return out


PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>__TITLE__</title>
<style>body{margin:0;background:#1d2330;color:#eee;font:14px system-ui}#info{position:absolute;top:10px;left:12px;max-width:40vw}
#legend{position:absolute;top:10px;right:12px;background:#0008;padding:8px 10px;border-radius:6px;max-height:90vh;overflow:auto}
.sw{display:inline-block;width:12px;height:12px;margin-right:6px;vertical-align:middle;border-radius:2px}
label{display:block;margin-top:6px}</style>
<script type="importmap">{"imports":{"three":"https://unpkg.com/three@0.170.0/build/three.module.js","three/addons/":"https://unpkg.com/three@0.170.0/examples/jsm/"}}</script>
</head><body><div id="info"><b>__TITLE__</b><br>__SUBTITLE__<br><span style="opacity:.7">drag to orbit, scroll to zoom, right-drag to pan</span>
<label id="fade" hidden><input type="checkbox" checked> fade unchanged blocks</label></div><div id="legend"></div>
<script type="module">
import * as THREE from 'three';
import {OrbitControls} from 'three/addons/controls/OrbitControls.js';
const data = __DATA__;
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(50, innerWidth/innerHeight, 0.1, 2000);
const renderer = new THREE.WebGLRenderer({antialias:true});
renderer.setSize(innerWidth, innerHeight); renderer.setPixelRatio(devicePixelRatio);
document.body.appendChild(renderer.domElement);
scene.add(new THREE.HemisphereLight(0xffffff, 0x445566, 1.6));
const sun = new THREE.DirectionalLight(0xffffff, 1.4); sun.position.set(30, 60, 20); scene.add(sun);
const hasChanges = data.blocks.some(b => b[4]);
const groups = {};
for (const [x,y,z,b,c] of data.blocks) (groups[b + '|' + c] ??= []).push([x,y,z]);
const geo = new THREE.BoxGeometry(1,1,1);
const m4 = new THREE.Matrix4();
const faded = [];
const legend = {};
for (const [key, cells] of Object.entries(groups)) {
  const [name, changed] = key.split('|');
  const c = data.colors[name];
  const see = data.seeThrough.includes(name);
  const glow = name.includes('lava');
  const fade = hasChanges && changed === '0';
  const mat = new THREE.MeshLambertMaterial({color:c, transparent: see || fade, opacity: fade ? 0.12 : see ? 0.55 : 1,
    depthWrite: !(see || fade), emissive: glow ? c : 0x000000, emissiveIntensity: glow ? 0.8 : 0});
  if (fade) faded.push(mat);
  const mesh = new THREE.InstancedMesh(geo, mat, cells.length);
  cells.forEach(([x,y,z], i) => { m4.makeTranslation(x, y, z); mesh.setMatrixAt(i, m4); });
  scene.add(mesh);
  legend[name] = (legend[name] || 0) + (hasChanges && changed === '0' ? 0 : cells.length);
}
document.getElementById('legend').innerHTML = Object.entries(legend).filter(([,n]) => n).sort((a,b)=>b[1]-a[1])
  .map(([n, k]) => `<div><span class="sw" style="background:${data.colors[n]}"></span>${n.replaceAll('_',' ')} (${k})</div>`).join('');
if (hasChanges) {
  const box = document.querySelector('#fade'); box.hidden = false;
  box.querySelector('input').onchange = e => faded.forEach(m => { m.opacity = e.target.checked ? 0.12 : 1; m.transparent = e.target.checked; m.depthWrite = !e.target.checked; m.needsUpdate = true; });
}
const [cx, cy, cz] = data.focus;
const controls = new OrbitControls(camera, renderer.domElement);
controls.target.set(cx, cy, cz);
if (data.eye) { camera.position.set(...data.eye); camera.fov = data.fov; camera.updateProjectionMatrix(); }
else camera.position.set(cx + data.dist * 0.7, cy + data.dist * 0.45, cz + data.dist * 0.9);
controls.update();
addEventListener('resize', () => { camera.aspect = innerWidth/innerHeight; camera.updateProjectionMatrix(); renderer.setSize(innerWidth, innerHeight); });
(function loop(){ requestAnimationFrame(loop); renderer.render(scene, camera); })();
</script></body></html>
"""


def viewer_html(world, box, title, subtitle="", focus=None, changed=None, eye=None, fov=50):
    """A 3D page of the blocks in `box`. `eye` (world x, y, z) puts the camera there, looking at `focus`."""
    blocks = visible_blocks(world, box, changed)
    (x1, y1, z1), (x2, y2, z2) = box
    if focus is None:
        focus = ((x1 + x2) // 2, (y1 + y2) // 2, (z1 + z2) // 2)
    data = {
        "blocks": blocks,
        "colors": {b[3]: color(b[3]) for b in blocks},
        "seeThrough": sorted(SEE_THROUGH),
        "focus": [focus[0] - x1, focus[1] - y1, focus[2] - z1],
        "dist": max(x2 - x1, y2 - y1, z2 - z1) * 1.3,
        "eye": [eye[0] - x1, eye[1] - y1, eye[2] - z1] if eye else None,
        "fov": fov,
    }
    esc = lambda t: t.replace("&", "&amp;").replace("<", "&lt;")  # noqa: E731
    return PAGE.replace("__TITLE__", esc(title)).replace("__SUBTITLE__", esc(subtitle)).replace("__DATA__", json.dumps(data))
