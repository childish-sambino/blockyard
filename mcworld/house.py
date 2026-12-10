"""Houses built from a blueprint in blueprints/<name>.json, laid out on one block grid.

Coordinates are blocks: x runs east, z runs south, y is height above the ground (y=0
is the ground layer, which the ground floor's floor replaces). Rooms are given by the
floor area inside their walls; the walls fill in around them, one block thick, so
neighboring rooms share a wall wherever exactly one block separates them. Outside
walls get a second layer: brick (or siding) outside, the interior finish inside.

    {
      "title": "...", "origin": [x, z],          # world position of blueprint (0, 0)
      "area": [x1, z1, x2, z2],                  # everything that gets cleared and built
      "spawn": [x, y, z],
      "story": 5,                                # blocks from one floor to the next
      "exterior": "brick_block", "interior": "smooth_quartz", "ceiling": "smooth_quartz",
      "floors": [                                # ground floor first
        {"rooms": [{"name": "Living room", "area": [[x1, z1, x2, z2]], "floor": "oak_planks",
                    "vaulted": true, "exterior": "..."}],
         "doors": [{"box": [x1, z1, x2, z2], "h": 3}],
         "windows": [{"box": [x1, z1, x2, z2], "y": [lo, hi]}],  # absolute heights; white trim around
         "void": [[x1, z1, x2, z2]]}              # open to the floor below: no floor here
      ],
      "stairs": [{"box": [x1, z1, x2, z2], "y": 1, "dir": "north", "block": "..."}],  # no dir = landing
      "roofs": [{"box": [x1, z1, x2, z2], "base": 5}],  # hip roofs; overlapping ones join
      "roof": {"block": "...", "slab": "..."},
      "features": [{"box": [x1, y1, z1, x2, y2, z2], "block": "...",
                    "holiday": true}],             # built-ins, placed last; holiday ones only with the world's holiday_lights
      "surfaces": [{"box": [x1, z1, x2, z2], "block": "..."}],
      "pools": [{"circles": [[x, z, r]], "depth": 3, "coping": "brick_block", "raised": false}],
      "fences": [{"from": [x, z], "to": [x, z], "block": "spruce_fence", "height": 2}],
      "gazebos": [{"box": [x1, z1, x2, z2], "height": 3, "post": "...", "roof": "..."}],
      "trees": [{"at": [x, z], "height": 7, "radius": 4}],
      "keeps": [{"name": "tree", "box": [x1, y1, z1, x2, y2, z2]}],  # holiday spots whose player changes come back
                                                 # next season (y1 >= 1, at most 64 across)
      "plots": [{"area": [x1, z1, x2, z2], "border": "blue_concrete",  # lots newcomers claim; only the owner builds there
                 "sign": [x, y, z]}],          # a sign the world script keeps showing the owner's name
      "overlay": true,                           # adds to what's there: the first build doesn't clear the area
      "ride": {...},                             # a roller coaster the world script runs; see mcworld/coaster.py
      "grow": {"max": 12, "width": 62, "east": x,  # more lots for newcomers once these are taken, going west from x,
               "rows": [{"z": [z1, z2], "curb": z, "sign": 8, "barrel": 2}],  # alternating rows (sign and barrel facing)
               "street": [[z1, z2, "gray_concrete"]], "colors": ["cyan"]}  # ground strips continued across each new lot
    }

With the world's `holiday_lights` on, a band of colored lights runs under every eave.

A `keep` is a holiday piece players can change, like a tree with rooms inside. When a build takes the holiday
pieces down, it first saves everything in the keep's box as a structure in the world, then clears the box
(players' additions too) and puts back the blueprint's other blocks there. When they go back up, the saved
copy is loaded over the new build, so what players made comes back, as long as the blueprint's holiday blocks
in that box haven't changed; when they have, the copy stays saved and the build says so.
Blockyard ships `examples/blueprints/cottage.json`.
"""

import hashlib
import json
import random
import re
import time

from . import backup as B
from . import coaster as R
from . import pack as P
from . import server as S
from .paths import CODE, DATA

BLUEPRINTS = DATA / "blueprints"
EXAMPLES = CODE / "examples" / "blueprints"  # shipped with Blockyard; a data-dir blueprint of the same name wins
TRACKER_DIR = "mcworld_tracker"
STAIR_DIRECTION = {"east": 0, "west": 1, "south": 2, "north": 3}  # Bedrock weirdo_direction: the way you walk up
LEAVES = 'oak_leaves ["persistent_bit"=true]'
HOLIDAY_LIGHTS = ["shroomlight", "verdant_froglight", "ochre_froglight", "pearlescent_froglight", "sea_lantern"]
NEAR = [(dx, dz) for dx in (-1, 0, 1) for dz in (-1, 0, 1) if dx or dz]


def load_blueprint(name):
    for folder in (BLUEPRINTS, EXAMPLES):
        path = folder / f"{name}.json"
        if path.exists():
            return json.loads(path.read_text())
    raise FileNotFoundError(f"no blueprint {name!r} in {BLUEPRINTS}")


def cells(box):
    x1, z1, x2, z2 = box
    for x in range(min(x1, x2), max(x1, x2) + 1):
        for z in range(min(z1, z2), max(z1, z2) + 1):
            yield x, z


def line(a, b):
    """Cells from a to b along a straight (or diagonal-ish) line."""
    (x1, z1), (x2, z2) = a, b
    n = max(abs(x2 - x1), abs(z2 - z1), 1)
    return list(dict.fromkeys((round(x1 + (x2 - x1) * i / n), round(z1 + (z2 - z1) * i / n)) for i in range(n + 1)))


class Plan:
    """Every block of a blueprint, keyed by blueprint position."""

    def __init__(self, bp):
        self.bp = bp
        self.story = bp.get("story", 5)
        self.blocks = {}
        self.rooms = []  # per floor: {(x, z): room} for the cells inside walls
        self.walls = []  # per floor: {(x, z)}, inner walls and the inside layer of outside walls
        self.cladding = []  # per floor: {(x, z): (dx, dz)}, the outside layer and which way it faces
        self.eaves = []  # (x, y, z) of each roof's outermost edge

    def put(self, x, y, z, block):
        self.blocks[(x, y, z)] = block

    def build(self):
        bp = self.bp
        self._yard()
        for f, floor in enumerate(bp["floors"]):
            self._floor(f, floor)
        self._ceilings()
        self._roofs()
        for f, floor in enumerate(bp["floors"]):
            self._openings(f, floor)
        self._stairs()
        for feature in bp.get("features", []):
            if feature.get("holiday") and not bp.get("holiday_lights"):
                continue
            x1, y1, z1, x2, y2, z2 = feature["box"]
            for x in range(min(x1, x2), max(x1, x2) + 1):
                for y in range(min(y1, y2), max(y1, y2) + 1):
                    for z in range(min(z1, z2), max(z1, z2) + 1):
                        self.put(x, y, z, feature["block"])
        if bp.get("holiday_lights"):
            self._holiday_lights()
        return self.blocks

    def _holiday_lights(self):
        """A light under each eave block, against the top of the wall, cycling through the colors.
        Only where nothing else is, so an upper roof's eave over a lower roof gets none."""
        for x, y, z in sorted(self.eaves):
            if (x, y - 1, z) not in self.blocks:
                self.put(x, y - 1, z, HOLIDAY_LIGHTS[(x + z) % len(HOLIDAY_LIGHTS)])

    # --- house ---------------------------------------------------------------------

    def _floor(self, f, floor):
        bp = self.bp
        base, top = f * self.story, (f + 1) * self.story
        inside = {}
        for room in floor["rooms"]:
            for box in room["area"]:
                for xz in cells(box):
                    inside[xz] = room
        walls = {(x + dx, z + dz) for x, z in inside for dx, dz in NEAR} - set(inside)
        self.rooms.append(inside)
        self.walls.append(walls)
        void = {xz for box in floor.get("void", []) for xz in cells(box)}
        cladding = {}
        for x, z in walls:
            for y in range(base, top + 1):
                self.put(x, y, z, bp.get("interior", "smooth_quartz"))
            for dx, dz in NEAR:
                n = (x + dx, z + dz)
                if n not in inside and n not in walls:
                    rooms = [inside[(x - ax, z - az)] for ax, az in NEAR if (x - ax, z - az) in inside]
                    block = next((r["exterior"] for r in rooms if "exterior" in r), floor.get("exterior", bp.get("exterior", "brick_block")))
                    # An upper wall standing over a vaulted room below faces into the house.
                    if f and self.rooms[f - 1].get(n, {}).get("vaulted"):
                        block = bp.get("interior", "smooth_quartz")
                    # Remember which way the face points so windows and doors can go through it.
                    if n not in cladding or (dx and dz) == 0:
                        cladding[n] = ((dx, dz), block)
        self.cladding.append({xz: d for xz, (d, _) in cladding.items()})
        for (x, z), (_, block) in cladding.items():
            for y in range(base, top + 1):
                self.put(x, y, z, block)
        for (x, z), room in inside.items():
            for y in range(base + 1, top):
                self.put(x, y, z, "air")
            self.put(x, base, z, "air" if (x, z) in void else room.get("floor", "oak_planks"))

    def _footprint(self, f):
        return set(self.rooms[f]) | self.walls[f] | set(self.cladding[f]) if f < len(self.rooms) else set()

    def _ceilings(self):
        upper = set().union(*(self._footprint(f) for f in range(1, len(self.rooms))))
        for (x, z), room in (self.rooms[0] if self.rooms else {}).items():  # a lot can hold only features
            if not room.get("vaulted") and (x, z) not in upper:
                self.put(x, self.story, z, self.bp.get("ceiling", "smooth_quartz"))

    def _roofs(self):
        """Hip roofs rising half a block per block from each box's edge; where boxes overlap, the higher wins."""
        roof = self.bp.get("roof", {})
        full, slab = roof.get("block", "deepslate_tiles"), roof.get("slab", "deepslate_tile_slab")
        by_base = {}
        for r in self.bp.get("roofs", []):
            levels = by_base.setdefault(r["base"], {})
            x1, z1, x2, z2 = r["box"]
            for x, z in cells(r["box"]):
                d = min(x - x1, x2 - x, z - z1, z2 - z)
                levels[(x, z)] = max(levels.get((x, z), -1), d)
        for base, levels in sorted(by_base.items()):
            # A roof covers the floor it sits on (plus a block of overhang) and stops at
            # the walls of any floor that rises through it.
            below = self._footprint(base // self.story - 1)
            covers = below | {(x + dx, z + dz) for x, z in below for dx, dz in NEAR}
            above = set().union(*(self._footprint(f) for f in range(len(self.rooms)) if f * self.story >= base))
            for (x, z), d in levels.items():
                if (x, z) in above or (x, z) not in covers:
                    continue
                if d % 2 == 1:
                    y, block = base + d // 2, full
                else:
                    y, block = base + d // 2, slab
                self.put(x, y, z, block)
                if d == 0:
                    self.eaves.append((x, y, z))
                if block == slab and d >= 2 and self.blocks.get((x, y - 1, z), "air") == "air":
                    self.put(x, y - 1, z, full)
                # Vaulted rooms see the underside of the roof: line it with the ceiling finish.
                room = self.rooms[0].get((x, z)) if base == self.story else None
                if room and room.get("vaulted"):
                    self.put(x, y - 1, z, self.bp.get("ceiling", "smooth_quartz"))

    def _through(self, f, x, z):
        """A wall cell plus the outside layer in front of it, if it's an outside wall."""
        out = [(x, z)]
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            if (x + dx, z + dz) in self.cladding[f] and (x - dx, z - dz) in self.rooms[f]:
                out.append((x + dx, z + dz))
        return out

    def _openings(self, f, floor):
        base = f * self.story
        walls = self.walls[f]
        trim = self.bp.get("trim", "white_concrete")
        for door in floor.get("doors", []):
            box = door["box"] if isinstance(door, dict) else door
            h = door.get("h", 3) if isinstance(door, dict) else 3
            lo = door.get("from", base + 1) if isinstance(door, dict) else base + 1
            for x, z in cells(box):
                if (x, z) in walls:
                    for cx, cz in self._through(f, x, z):
                        for y in range(lo, lo + h):
                            self.put(cx, y, cz, "air")
        for w in floor.get("windows", []):
            lo, hi = w.get("y", [base + 1, base + 3])
            glass = set()
            for x, z in cells(w["box"]):
                if (x, z) in walls:
                    for y in range(lo, hi + 1):
                        self.put(x, y, z, "air")
                        for cx, cz in self._through(f, x, z)[1:]:
                            glass.add((cx, y, cz))
                    if len(self._through(f, x, z)) == 1:
                        glass |= {(x, y, z) for y in range(lo, hi + 1)}
            for x, y, z in glass:
                self.put(x, y, z, w.get("block", "glass_pane"))
            if w.get("trim", True):
                ring = {(x + dx, y + dy, z + dz) for x, y, z in glass for dx, dy, dz in
                        ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))} - glass
                for x, y, z in ring:
                    if (x, z) in self.cladding[f] and self.blocks.get((x, y, z)) not in (None, "air", "glass_pane"):
                        self.put(x, y, z, trim)

    def _stairs(self):
        for s in self.bp.get("stairs", []):
            y = s["y"]
            if "dir" in s:
                block = f'{s.get("block", "oak_stairs")} ["weirdo_direction"={STAIR_DIRECTION[s["dir"]]},"upside_down_bit"=false]'
            else:
                block = s.get("block", "oak_planks")
            for x, z in cells(s["box"]):
                self.put(x, y, z, block)
                # Headroom: clear anything above the step that isn't a wall.
                for h in range(y + 1, y + 4):
                    f = min(h // self.story, len(self.walls) - 1)
                    if (x, z) not in self.walls[f] and (x, z) not in self.cladding[f] and self.blocks.get((x, h, z)) not in (None, "air"):
                        self.put(x, h, z, "air")

    # --- yard ------------------------------------------------------------------------

    def _yard(self):
        bp = self.bp
        for s in bp.get("surfaces", []):
            for x, z in cells(s["box"]):
                self.put(x, 0, z, s["block"])
        for plot in bp.get("plots", []):  # a line in the ground around each plot, so players can see it
            x1, z1, x2, z2 = plot["area"]
            for x, z in cells(plot["area"]):
                if x in (x1, x2) or z in (z1, z2):
                    self.put(x, 0, z, plot.get("border", "white_concrete"))
        for pool in bp.get("pools", []):
            self._pool(pool)
        for fence in bp.get("fences", []):
            for x, z in line(fence["from"], fence["to"]):
                for y in range(1, fence.get("height", 2) + 1):
                    self.put(x, y, z, fence.get("block", "spruce_fence"))
        for g in bp.get("gazebos", []):
            x1, z1, x2, z2 = g["box"]
            h = g.get("height", 3)
            for x, z in ((x1, z1), (x1, z2), (x2, z1), (x2, z2)):
                for y in range(1, h + 1):
                    self.put(x, y, z, g.get("post", "dark_oak_fence"))
            for x, z in cells(g["box"]):
                self.put(x, h + 1, z, g.get("roof", "dark_oak_slab"))
            for x, z in cells((x1 + 1, z1 + 1, x2 - 1, z2 - 1)):
                self.put(x, h + 2, z, g.get("roof", "dark_oak_slab"))
        rng = random.Random(7)
        for t in bp.get("trees", []):
            self._tree(t, rng)

    def _pool(self, pool):
        depth = pool.get("depth", 3)
        water = set()
        for cx, cz, r in pool["circles"]:
            for x in range(int(cx - r) - 1, int(cx + r) + 2):
                for z in range(int(cz - r) - 1, int(cz + r) + 2):
                    if (x - cx) ** 2 + (z - cz) ** 2 <= r * r:
                        water.add((x, z))
        rim = {(x + dx, z + dz) for x, z in water for dx in (-1, 0, 1) for dz in (-1, 0, 1)} - water
        top = 1 if pool.get("raised") else 0
        for x, z in rim:
            for y in range(-depth, top + 1):
                self.put(x, y, z, pool.get("liner", "white_concrete") if y < top else pool.get("coping", "brick_block"))
        for x, z in water:
            self.put(x, -depth, z, pool.get("liner", "white_concrete"))
            for y in range(-depth + 1, top + 1):
                self.put(x, y, z, "water")

    def _tree(self, t, rng):
        x0, z0 = t["at"]
        h, r = t.get("height", 7), t.get("radius", 4)
        for y in range(1, h + 1):
            self.put(x0, y, z0, "oak_log")
        cy = h
        for x in range(x0 - r, x0 + r + 1):
            for z in range(z0 - r, z0 + r + 1):
                for y in range(cy - 2, cy + 3):
                    dx, dy, dz = x - x0, (y - cy) * 1.6, z - z0
                    if dx * dx + dy * dy + dz * dz <= r * r - rng.random() * 3 and (x, y, z) not in self.blocks:
                        self.put(x, y, z, LEAVES)


# --- building into the world ---------------------------------------------------------------


def leaks(blocks):
    """Water that would run out: a water block with air beside or under it. Unset blocks above
    the ground are air; below it they're dirt."""
    out = []
    for (x, y, z), b in sorted(blocks.items()):
        if b != "water":
            continue
        for n in ((x + 1, y, z), (x - 1, y, z), (x, y, z + 1), (x, y, z - 1), (x, y - 1, z)):
            nb = blocks.get(n)
            if nb == "air" or (nb is None and n[1] > 0):
                out.append((x, y, z))
                break
    return out


def world_plots(world):
    """Every plot in the world's blueprints, in world coordinates."""
    out = []
    for name in names(world):
        bp = load_blueprint(name)
        ox, oz = bp.get("origin", [0, 0])
        for plot in bp.get("plots", []):
            x1, z1, x2, z2 = plot["area"]
            border = plot.get("border", "white_concrete")
            lot = {"area": [x1 + ox, z1 + oz, x2 + ox, z2 + oz], "label": border.removesuffix("_concrete").replace("_", " ")}
            if plot.get("owner"):
                lot["owner"] = plot["owner"]
            f = record(world.name, name)
            if plot.get("sign") and f.exists():  # heights are above the ground, which the first build measures
                sx, sy, sz = plot["sign"]
                lot["sign"] = [sx + ox, sy + json.loads(f.read_text())["gy"], sz + oz]
            out.append(lot)
    return out


def world_grow(world):
    """The rule for adding lots past the blueprints' ones, in world coordinates, from the first blueprint
    that has one. None until that blueprint's first build has measured the ground."""
    for name in names(world):
        bp = load_blueprint(name)
        g, f = bp.get("grow"), record(world.name, name)
        if not g or not f.exists():
            continue
        ox, oz = bp.get("origin", [0, 0])
        return {**g, "east": g["east"] + ox, "y": json.loads(f.read_text())["gy"],
                "rows": [{**r, "z": [r["z"][0] + oz, r["z"][1] + oz], "curb": r["curb"] + oz} for r in g["rows"]],
                "street": [[a + oz, b + oz, block] for a, b, block in g["street"]]}
    return None


def world_ride(world):
    """The first blueprint's roller coaster ride (see mcworld/coaster.py), in world coordinates, once that
    blueprint's first build has measured the ground. None when there's no ride."""
    for name in names(world):
        bp = load_blueprint(name)
        f = record(world.name, name)
        if bp.get("ride") and f.exists():
            ox, oz = bp.get("origin", [0, 0])
            return R.world_ride(bp["ride"], ox, json.loads(f.read_text())["gy"], oz)
    return None


def install_tracker(world):
    """Put the activity script into a house world so the dashboard sees players and builds, and plots
    stay their owners'. Returns "new" when the server must restart to load the pack, "changed" when a
    `reload` picks up a new script, and None when nothing changed. A new or changed entity needs the restart too."""
    import shutil

    wd = S.data_dir(world.name) / "worlds" / world.name
    files, ref = P.tracker_files(world.name, world_plots(world), world.admins, world_grow(world), world_ride(world))
    dest = wd / "behavior_packs" / TRACKER_DIR
    script = dest / "scripts" / "main.js"
    changed = not script.exists() or script.read_text() != files["scripts/main.js"]
    # A `reload` picks up a script, but a new or changed entity only loads when the server starts.
    new_entity = any(
        not (dest / rel).exists() or (dest / rel).read_text() != text for rel, text in files.items() if rel.startswith("entities/")
    )
    if dest.exists():
        shutil.rmtree(dest)
    for rel, text in files.items():
        f = dest / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    refs_file = wd / "world_behavior_packs.json"
    refs = json.loads(refs_file.read_text()) if refs_file.exists() else []
    if ref in refs and not new_entity:
        return "changed" if changed else None
    refs_file.write_text(json.dumps([r for r in refs if r.get("pack_id") != ref["pack_id"]] + [ref], indent=2))
    return "new"


def ground_height(x, z):
    """Top solid block at a column (the world must be loaded there)."""
    found = S.test_blocks([((x, y, z), "air") for y in range(120, -65, -1)])
    solid = [p[1] for p, got in found.items() if got]
    if not solid:
        raise S.ServerError("couldn't find the ground")
    return max(solid)


def names(world):
    """The blueprints a world builds: its `blueprint` setting, comma-separated. The first one sets the spawn."""
    return [n.strip() for n in world.blueprint.split(",") if n.strip()]


def record(world_name, name):
    """Where the last build of a blueprint is kept: the blocks it placed, and the ground height."""
    return S.data_dir(world_name) / f"house-built-{name}.json"


def ground(p):
    """What the lot holds where the blueprint sets nothing: grass at ground level, dirt under it, air above."""
    return "grass_block" if p[1] == 0 else ("dirt" if p[1] < 0 else "air")


def changes(old, new):
    """The blocks to place to turn the last build into the new one. Everything else is left as players made it."""
    return {p: new.get(p, ground(p)) for p in old.keys() | new.keys() if old.get(p, ground(p)) != new.get(p, ground(p))}


def build(world, server_cfg, full=False):
    """Build each of the world's blueprints. After a blueprint's first build only the blocks that differ
    from its last build are placed, so whatever players built elsewhere stays. `full` clears each lot
    and builds it all."""
    from . import cli

    plans = {}
    for name in names(world):
        bp = load_blueprint(name)
        bp["holiday_lights"] = world.holiday_lights
        check_keeps(name, bp)
        plans[name] = (bp, Plan(bp).build())
        leaking = leaks(plans[name][1])
        if leaking:
            raise SystemExit(f"Water would run out of {name} at {leaking[:5]}; enclose it before building.")
    cli.ensure_running(server_cfg, world)
    if (cli.world_dir(world) / "db").exists():
        print(f"Saving a snapshot first: {B.take(world.name, 'prebuild').name}")
    tracker = install_tracker(world)
    if tracker == "new":
        print("Restarting to load the activity script...")
        cli.start_world(server_cfg, world)
    elif tracker == "changed":
        S.run(["reload"])  # picks up the new script without disconnecting anyone
    for i, (name, (bp, plan)) in enumerate(plans.items()):
        _build_one(world, name, bp, plan, full, spawn=i == 0)
    # A first build measures the ground, which places the plots' signs; reload so the script has them.
    if install_tracker(world) == "changed":
        S.run(["reload"])
    # The dashboard draws its map from the newest snapshot, so take one of the finished build.
    print(f"Saved a snapshot of the result for the dashboard: {B.take(world.name, 'built').name}")


# Blocks that need the one above or below them: placed before it, a lantern pops off and drops as an item.
ATTACHED = re.compile(r"^(\w+_)?(lantern|chain|carpet|torch)\b")


def placing(blocks, at):
    """Fill commands for blocks. Fills go in by position, so blocks that hang from or stand on another go in
    after every solid block, top down so a lantern's chain is there first. Water goes last: placed before the
    walls around it, it runs out, floods whatever is below and waterlogs blocks it reaches, which then leak for good."""
    wet = {p: b for p, b in blocks.items() if b == "water"}
    attached = {p: b for p, b in blocks.items() if ATTACHED.match(b)}
    dry = {p: b for p, b in blocks.items() if p not in wet and p not in attached}
    out = P.fill_runs(dry, at)
    for y in sorted({p[1] for p in attached}, reverse=True):
        out += P.fill_runs({p: b for p, b in attached.items() if p[1] == y}, at)
    return out + P.fill_runs(wet, at)


def kept(world_name, name):
    """The keeps a blueprint saved when its holiday pieces last came down: keep name -> structure and design."""
    return S.data_dir(world_name) / f"house-kept-{name}.json"


def structure_name(name, keep):
    return "blockyard_" + re.sub(r"[^a-z0-9_]", "_", f"{name}_{keep['name']}".lower())


def inside(p, box):
    x1, y1, z1, x2, y2, z2 = box
    return min(x1, x2) <= p[0] <= max(x1, x2) and min(y1, y2) <= p[1] <= max(y1, y2) and min(z1, z2) <= p[2] <= max(z1, z2)


def design(bp, keep):
    """A fingerprint of the holiday blocks the blueprint puts in a keep's box."""
    lit = Plan({**bp, "holiday_lights": True}).build()
    unlit = Plan({**bp, "holiday_lights": False}).build()
    blocks = sorted((p, b) for p, b in lit.items() if inside(p, keep["box"]) and unlit.get(p) != b)
    return hashlib.sha256(json.dumps(blocks).encode()).hexdigest()[:16]


def check_keeps(name, bp):
    for keep in bp.get("keeps", []):
        x1, y1, z1, x2, y2, z2 = keep["box"]
        if min(y1, y2) < 1 or abs(x2 - x1) >= 64 or abs(z2 - z1) >= 64:
            raise SystemExit(f"{name}'s keep {keep['name']!r} has to start above the ground and be at most 64 blocks across.")


def _build_one(world, name, bp, plan, full, spawn):
    ox, oz = bp.get("origin", [0, 0])
    x1, z1, x2, z2 = bp["area"]
    record_file = record(world.name, name)
    last = None if full or not record_file.exists() else json.loads(record_file.read_text())
    if last:
        # Put the last build in this build's frame, so moving a house clears it from where it stood.
        lx, lz = last.get("origin", [ox, oz])
        old = {(b[0] + lx - ox, b[1], b[2] + lz - oz): b[3] for b in last["blocks"]}
        x1, z1 = min([x1] + [p[0] for p in old]), min([z1] + [p[2] for p in old])
        x2, z2 = max([x2] + [p[0] for p in old]), max([z2] + [p[2] for p in old])
    # Fills skip chunks that aren't loaded, so load everything this build touches.
    S.run(["tickingarea remove mcworld_house", f"tickingarea add {x1 + ox} 0 {z1 + oz} {x2 + ox} 0 {z2 + oz} mcworld_house true"])
    S.wait_loaded((x1 + ox, 100, z1 + oz))
    S.wait_loaded((x2 + ox, 100, z2 + oz))
    keeps, season = bp.get("keeps", []) if last else [], None
    if keeps and last.get("holiday", bp["holiday_lights"]) != bp["holiday_lights"]:
        season = "starting" if bp["holiday_lights"] else "ending"
    if last:
        gy = last["gy"]
        todo = changes(old, plan)
        at = lambda p: f"{p[0] + ox} {p[1] + gy} {p[2] + oz}"
        cmds = []
        if season == "ending":
            # Save what's in each keep as it stands, then clear it and put back the blueprint's other blocks there.
            saved = {}
            for keep in keeps:
                kx1, ky1, kz1, kx2, ky2, kz2 = keep["box"]
                sid = structure_name(name, keep)
                cmds.append(f"structure save {sid} {at((kx1, ky1, kz1))} {at((kx2, ky2, kz2))} true disk true")
                cmds += [f"fill {at((kx1, y, kz1))} {at((kx2, y, kz2))} air" for y in range(min(ky1, ky2), max(ky1, ky2) + 1)]
                todo.update({p: b for p, b in plan.items() if inside(p, keep["box"])})
                saved[keep["name"]] = {"structure": sid, "design": design(bp, keep), "saved": time.strftime("%Y-%m-%d %H:%M")}
            print(f"{name}: saving what players made in {', '.join(k['name'] for k in keeps)} for next season.")
        print(f"{name}: changing {len(todo)} blocks from the last build; everything else stays as it is.")
        cmds += placing(todo, at)
    elif bp.get("overlay"):
        # Added to what's already there: take the ground from the other blueprints and place only its own blocks.
        built = [record(world.name, n) for n in names(world) if n != name]
        built = [f for f in built if f.exists()]
        if not built:
            raise SystemExit(f"{name} is an overlay; build the world's other blueprints first.")
        gy = json.loads(built[0].read_text())["gy"]
        todo = changes({}, plan)
        print(f"{name}: placing {len(todo)} blocks over what's there.")
        at = lambda p: f"{p[0] + ox} {p[1] + gy} {p[2] + oz}"
        cmds = placing(todo, at)
    else:
        gy = ground_height(x1 + ox, z1 + oz)
        todo = plan
        print(f"{name}: ground is at y={gy}. Clearing the lot and building {len(plan)} blocks...")
        at = lambda p: f"{p[0] + ox} {p[1] + gy} {p[2] + oz}"
        clear = []
        heights = [y for _, y, _ in plan]
        top = max(heights + [20])
        area_fill = lambda y1, y2, block: [f"fill {x1 + ox} {y} {z1 + oz} {x2 + ox} {y} {z2 + oz} {block}" for y in range(y1, y2 + 1)]
        clear += area_fill(gy + 1, gy + top + 2, "air")
        clear += area_fill(gy, gy, "grass_block")
        clear += area_fill(max(gy - 4, -63), gy - 1, "dirt")  # bedrock is at -64
        cmds = clear + placing(plan, at)
    for i in range(0, len(cmds), 400):
        lines = S.run(cmds[i : i + 400], timeout=300)
        # Filling a layer that's already all air reports "0 blocks filled"; that's not a failure.
        errors = [l for l in lines if "ERROR" in l and "has no scores recorded" not in l and "0 blocks filled" not in l]
        if errors:
            print("\n".join("   " + e for e in errors[:10]))
            raise S.ServerError("the build reported errors")
    sample = random.Random(0).sample(sorted(todo), min(400, len(todo)))
    checks = [((x + ox, y + gy, z + oz), todo[(x, y, z)]) for x, y, z in sample if todo[(x, y, z)] != "water"]
    wrong = {p: got for p, got in S.test_blocks(checks).items() if got}
    if wrong:
        for p, got in list(wrong.items())[:10]:
            print(f"   {p}: found {got}")
        raise S.ServerError(f"{len(wrong)} of {len(checks)} checked blocks didn't match the blueprint")
    if season == "ending":
        kept(world.name, name).write_text(json.dumps(saved, indent=2))
    if season == "starting" and kept(world.name, name).exists():
        saved = json.loads(kept(world.name, name).read_text())
        for keep in keeps:
            was = saved.get(keep["name"])
            if not was:
                continue
            if was["design"] != design(bp, keep):
                print(f"{name}: {keep['name']} changed since players' changes were saved on {was['saved']}, so they "
                      f"stay saved instead of going back (`structure load {was['structure']}` puts them back by hand).")
                continue
            kx1, ky1, kz1, kx2, ky2, kz2 = keep["box"]
            S.run([f"structure load {was['structure']} {min(kx1, kx2) + ox} {min(ky1, ky2) + gy} {min(kz1, kz2) + oz}"])
            print(f"{name}: put back what players made in {keep['name']} last season (saved {was['saved']}).")
    record_file.write_text(json.dumps({"gy": gy, "origin": [ox, oz], "holiday": bool(bp.get("holiday_lights")),
                                       "blocks": [[*p, b] for p, b in sorted(plan.items())]}))
    S.run(["tickingarea remove mcworld_house"])
    print(f"{name}: built. Read back {len(checks)} blocks; all match.")
    if spawn:
        sx, sy, sz = bp["spawn"]
        S.run([f"setworldspawn {sx + ox} {sy + gy} {sz + oz}"])
        print(f"Players spawn at {sx + ox} {sy + gy} {sz + oz}.")
