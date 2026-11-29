"""3D maze generation, clue placement and difficulty scoring.

A maze is a grid of cells, `size` x `size` on each of `floors` floors. Cells are
(x, z, floor) with z=0 on the north side. Passages connect neighboring cells on a
floor; ladders connect the same cell on adjacent floors. The passages form a
spanning tree (a "perfect" maze): every cell is reachable and there is exactly
one route between any two cells, so the maze is always solvable. The rooms layout
keeps that guarantee between places: a room is open inside, so it counts as one place.
"""

import random
from collections import deque
from dataclasses import dataclass, field

# Horizontal directions as (dx, dz). North is -z in Minecraft.
NORTH, SOUTH, WEST, EAST = (0, -1), (0, 1), (-1, 0), (1, 0)
HORIZONTAL = (NORTH, SOUTH, WEST, EAST)

THEMES = ("none", "belts", "f1", "ores", "word")

# Clue sequences. The true route follows these in order, staying on the same
# rank or moving up one; decoys show a rank that breaks that rule.
BELTS = ["white", "yellow", "orange", "green", "blue", "purple", "brown", "red", "black"]
ORES = ["wood", "stone", "iron", "gold", "diamond", "netherite"]
F1_TEAM = "ferrari"
F1_RIVALS = ["mclaren", "mercedes", "red_bull", "aston_martin"]


@dataclass(frozen=True)
class MazeSpec:
    size: int = 25
    floors: int = 4
    seed: int = 0
    theme: str = "none"
    word: str = ""
    clue_rate: float = 0.5  # share of forks on the true route that get a clue
    ladder_weight: float = 0.12  # how often the carver goes up/down vs sideways
    # 0 = one long winding corridor (route covers most of the maze, tiring rather
    # than hard); 1 = many short dead ends that are easy to spot. 0.1 gives a
    # route of ~8% of the cells with a wrong turn every ~6 cells.
    branchiness: float = 0.1
    chambers: int = 0  # open 2x2-cell rooms per floor
    atrium: bool = False  # a sealed 2x2 shaft through every floor (scenery, not walkable)
    layout: str = "corridors"  # "rooms" adds open rooms and halls joined by doors and short corridors
    room_share: float = 0.45  # rooms layout: share of each floor taken up by rooms
    tall_halls: bool = True  # rooms layout: one hall per floor can be two floors high
    scenery: bool = True  # rooms layout: halls and some rooms get a set piece in the middle
    ramp: float = 2.0  # rooms layout: how sharply wrong turns grow toward the exit; 0 = even
    clue_taper: float = 0.6  # rooms layout: clues thin out toward the exit; 0 = the same all the way


@dataclass
class Clue:
    """A marker on the wall at the start of a passage leaving a fork."""

    fork: tuple
    toward: tuple  # the neighboring cell the marked passage leads to
    kind: str  # belt color, team, ore tier, or a letter
    correct: bool
    index: int = 0  # position along the route, for correct clues


@dataclass(frozen=True)
class Room:
    """An open group of cells. Every passage inside it is open, so the maze treats it as one place."""

    kind: str  # "hall", "medium" or "small"
    floor: int
    cells: frozenset  # walkable cells
    rect: tuple  # (x0, z0, x1, z1) inclusive: a full rectangle of cells inside the room
    core: frozenset = frozenset()  # cells under a set piece: open air, not in the maze's cell graph
    tall: bool = False  # two floors high, the upper floor's cells above it being hollow


@dataclass
class Maze:
    spec: MazeSpec
    adj: dict  # cell -> set of connected cells
    ladder_side: dict  # (x, z, lower_floor) -> wall direction the ladder hangs on
    entrance: tuple
    exit: tuple
    solution: list = field(default_factory=list)
    clues: list = field(default_factory=list)
    chambers: list = field(default_factory=list)  # each a frozenset of the cells it merges
    chamber_of: dict = field(default_factory=dict)  # cell -> chamber index
    atrium: frozenset = frozenset()  # (x, z) columns removed from every floor
    rooms: list = field(default_factory=list)  # Room objects (rooms layout only); chambers holds their cells
    # Cells that are open air but not walkable (a room's core, or the floor above a tall hall),
    # each mapped to the walkable cell that stands in for it.
    hollow: dict = field(default_factory=dict)

    @property
    def cells(self):
        return self.adj.keys()

    def open_between(self, a, b):
        """Whether players can walk straight from cell a to neighboring cell b."""
        if b in self.adj.get(a, ()):
            return True
        ca, cb = self.chamber_of.get(a), self.chamber_of.get(b)
        return ca is not None and ca == cb

    def degree(self, cell):
        # The entrance and exit each have an extra opening to the outside.
        return len(self.adj[cell]) + (cell in (self.entrance, self.exit))


class GenerationError(Exception):
    pass


# --- Rooms layout constants -------------------------------------------------
ROOM_CATALOG = {
    "hall": [(5, 6), (5, 5), (4, 6), (4, 5)],
    "medium": [(3, 3), (3, 4), (2, 4), (3, 5), (4, 4)],
    "small": [(2, 2), (2, 3), (1, 2), (2, 2)],
}  # cells; either orientation
ROOM_TRIES = {"hall": 60, "medium": 150, "small": 250}
ROOM_DOORS = {"small": [1, 1, 2], "medium": [1, 2, 2, 3], "hall": [2, 3, 4]}  # total doors a room may get
NOTCH_RATE, TALL_RATE, CORE_RATE = 0.3, 0.6, 0.35
MIN_ROOMS_SIZE = 12
TRUNK_BRANCHINESS = 0.03  # the trunk-finding pass is nearly depth-first
ROUTE_TARGET = 0.17  # route length aimed for, as a share of all cells
TRAP_CAP = 25  # places; past this a wrong branch costs no more (the hot/cold hints kick in)


def generate(spec: MazeSpec) -> Maze:
    """Carve a maze with a growing-tree algorithm, then pick the exit and clues."""
    if spec.theme not in THEMES:
        raise GenerationError(f"unknown theme {spec.theme!r}")
    if spec.layout == "rooms":
        return _generate_rooms(spec)
    if spec.layout != "corridors":
        raise GenerationError(f"unknown layout {spec.layout!r}")
    rng = random.Random(spec.seed)
    size, floors = spec.size, spec.floors
    entrance = (size // 2, size - 1, 0)

    atrium = frozenset()
    if spec.atrium:
        if size < 8:
            raise GenerationError("the atrium needs a maze at least 8 cells wide")
        ax, az = rng.randrange(2, size - 3), rng.randrange(2, size - 3)
        atrium = frozenset((ax + dx, az + dz) for dx in (0, 1) for dz in (0, 1))
    adj = {
        (x, z, f): set() for x in range(size) for z in range(size) for f in range(floors) if (x, z) not in atrium
    }
    chambers, chamber_of = _place_chambers(spec, rng, adj, entrance)
    # Directions that must stay walls because a ladder hangs on them.
    reserved = {cell: set() for cell in adj}
    opened = {cell: set() for cell in adj}
    ladder_side = {}

    def ladder_options(lower, upper):
        sides = [d for d in HORIZONTAL if d not in opened[lower] and d not in opened[upper]]
        # A shaft running through several floors keeps one ladder wall.
        below = (lower[0], lower[1], lower[2] - 1)
        fixed = {ladder_side[k] for k in (below, upper) if k in ladder_side}
        if len(fixed) > 1:
            return []
        if fixed:
            sides = [d for d in sides if d in fixed]
        return sides

    def visit(n):
        # Entering a chamber claims all of its cells at once, joined into a small tree.
        members = sorted(chambers[chamber_of[n]]) if n in chamber_of else [n]
        for m in members:
            visited.add(m)
            active.append(m)
        for a, b in zip(members, members[1:]):
            if b not in adj[a] and abs(a[0] - b[0]) + abs(a[1] - b[1]) == 1:
                adj[a].add(b)
                adj[b].add(a)
        if len(members) == 4:  # 2x2: (0,0)-(0,1), (0,0)-(1,0), (1,0)-(1,1)
            a, b = members[1], members[3]
            adj[a].add(b)
            adj[b].add(a)

    visited, active = set(), []
    visit(entrance)
    while active:
        i = rng.randrange(len(active)) if rng.random() < spec.branchiness else len(active) - 1
        cell = active[i]
        x, z, f = cell
        options = []
        for d in HORIZONTAL:
            n = (x + d[0], z + d[1], f)
            if n in adj and n not in visited and d not in reserved[cell]:
                options.append((1.0, n, d, None))
        for df in (-1, 1):
            n = (x, z, f + df)
            if n in adj and n not in visited and cell not in chamber_of and n not in chamber_of:
                lower, upper = (cell, n) if df == 1 else (n, cell)
                sides = ladder_options(lower, upper)
                if sides:
                    options.append((spec.ladder_weight, n, None, rng.choice(sides)))
        if not options:
            active.pop(i)
            continue
        weight, n, d, side = _weighted_choice(rng, options)
        adj[cell].add(n)
        adj[n].add(cell)
        visit(n)
        if d is not None:
            opened[cell].add(d)
            opened[n].add((-d[0], -d[1]))
        else:
            lower, upper = (cell, n) if n[2] > f else (n, cell)
            ladder_side[lower] = side
            reserved[lower].add(side)
            reserved[upper].add(side)

    if len(visited) != len(adj):
        raise GenerationError(f"carver left {len(adj) - len(visited)} cells sealed off")

    dist = _distances(adj, entrance)
    top = floors - 1
    exit_cell = max(((x, 0, top) for x in range(size) if (x, 0, top) not in chamber_of), key=lambda c: dist[c])
    maze = Maze(spec, adj, ladder_side, entrance, exit_cell, chambers=chambers, chamber_of=chamber_of, atrium=atrium)
    maze.solution = _path(adj, entrance, exit_cell)
    maze.clues = place_clues(maze, rng)
    return maze


def _place_chambers(spec, rng, adj, entrance):
    """Pick non-overlapping 2x2 blocks of cells to open up into rooms."""
    chambers, chamber_of = [], {}
    size, top = spec.size, spec.floors - 1
    for f in range(spec.floors):
        for _ in range(spec.chambers):
            for _attempt in range(50):
                x, z = rng.randrange(size - 1), rng.randrange(size - 1)
                cells = frozenset((x + dx, z + dz, f) for dx in (0, 1) for dz in (0, 1))
                # Keep clear of the entrance, the north row (where the exit goes on the
                # top floor), the atrium, and other chambers including their neighbors.
                near = {(cx + dx, cz + dz, f) for cx, cz, _ in cells for dx in (-1, 0, 1) for dz in (-1, 0, 1)}
                if (
                    all(c in adj for c in cells)
                    and entrance not in cells
                    and not (f == top and z == 0)
                    and not near & chamber_of.keys()
                ):
                    for c in cells:
                        chamber_of[c] = len(chambers)
                    chambers.append(cells)
                    break
    return chambers, chamber_of


def _place_rooms(spec, rng, atrium, entrance):
    """Pick rooms floor by floor, bottom up.

    Returns (rooms, room_of, owner): room_of maps a walkable cell to its room's index,
    owner maps every hollow cell (a core, or the floor above a tall hall) to its room's index.
    """
    size, top = spec.size, spec.floors - 1
    rooms, room_of, owner = [], {}, {}
    for f in range(spec.floors):

        def free(x, z, f=f):
            return (
                0 <= x < size
                and 0 <= z < size
                and (x, z) not in atrium
                and (x, z, f) not in room_of
                and (x, z, f) not in owner
                and (x, z, f) != entrance
                and not (f == top and z == 0)
            )

        avail = size * size - len(atrium) - sum(1 for c in owner if c[2] == f)
        used = 0
        for kind, limit in (("hall", max(1, round(size * size / 160))), ("medium", 99), ("small", 99)):
            placed = 0
            for _ in range(ROOM_TRIES[kind]):
                if placed >= limit or used >= spec.room_share * avail:
                    break
                w, h = rng.choice(ROOM_CATALOG[kind])
                if rng.random() < 0.5:
                    w, h = h, w
                if w > size or h > size:
                    continue
                x, z = rng.randrange(size - w + 1), rng.randrange(size - h + 1)
                rect = (x, z, x + w - 1, z + h - 1)
                cells = {(cx, cz) for cx in range(x, x + w) for cz in range(z, z + h)}
                if kind == "medium" and min(w, h) >= 3 and rng.random() < NOTCH_RATE:
                    cw, ch = max(1, w // 2), max(1, h // 2)
                    west, north = rng.random() < 0.5, rng.random() < 0.5
                    nx = range(x, x + cw) if west else range(x + w - cw, x + w)
                    nz = range(z, z + ch) if north else range(z + h - ch, z + h)
                    cells -= {(cx, cz) for cx in nx for cz in nz}
                    beside_x = (x + cw, z, x + w - 1, z + h - 1) if west else (x, z, x + w - 1 - cw, z + h - 1)
                    beside_z = (x, z + ch, x + w - 1, z + h - 1) if north else (x, z, x + w - 1, z + h - 1 - ch)
                    area = lambda r: (r[2] - r[0] + 1) * (r[3] - r[1] + 1)
                    rect = beside_x if area(beside_x) >= area(beside_z) else beside_z
                if not all(free(cx, cz) for cx, cz in cells):
                    continue
                tall = (
                    kind == "hall"
                    and spec.tall_halls
                    and f < top
                    and placed == 0
                    and rng.random() < TALL_RATE
                    and all(free(cx, cz, f + 1) for cx, cz in cells)
                )
                core = set()
                rw, rh = rect[2] - rect[0] + 1, rect[3] - rect[1] + 1
                if spec.scenery and rw >= 3 and rh >= 3 and (kind == "hall" or rng.random() < CORE_RATE):
                    core = {(cx, cz) for cx in range(rect[0] + 1, rect[2]) for cz in range(rect[1] + 1, rect[3])}
                index = len(rooms)
                walk = frozenset((cx, cz, f) for cx, cz in cells - core)
                hole = frozenset((cx, cz, f) for cx, cz in core)
                rooms.append(Room(kind, f, walk, rect, hole, tall))
                for c in walk:
                    room_of[c] = index
                for c in hole:
                    owner[c] = index
                if tall:
                    for cx, cz in cells:
                        owner[(cx, cz, f + 1)] = index
                used += len(cells)
                placed += 1
    return rooms, room_of, owner


class _Carver:
    """Cell graph under construction for the rooms layout: option building and linking as in `generate`."""

    def __init__(self, spec, rng, cells, rooms):
        self.spec, self.rng = spec, rng
        self.adj = {c: set() for c in cells}
        # Directions that must stay walls because a ladder hangs on them.
        self.reserved = {c: set() for c in cells}
        self.opened = {c: set() for c in cells}
        self.ladder_side = {}
        for room in rooms:
            for c in sorted(room.cells):
                for d in HORIZONTAL:
                    n = (c[0] + d[0], c[1] + d[1], c[2])
                    if n in room.cells:
                        self.adj[c].add(n)
                        self.opened[c].add(d)
                    elif n in room.core:
                        self.opened[c].add(d)  # keeps a ladder from facing a set piece

    def _ladder_options(self, lower, upper):
        sides = [d for d in HORIZONTAL if d not in self.opened[lower] and d not in self.opened[upper]]
        # A shaft running through several floors keeps one ladder wall.
        below = (lower[0], lower[1], lower[2] - 1)
        fixed = {self.ladder_side[k] for k in (below, upper) if k in self.ladder_side}
        if len(fixed) > 1:
            return []
        if fixed:
            sides = [d for d in sides if d in fixed]
        return sides

    def options(self, cell, visited):
        x, z, f = cell
        out = []
        for d in HORIZONTAL:
            n = (x + d[0], z + d[1], f)
            if n in self.adj and n not in visited and d not in self.reserved[cell]:
                out.append((1.0, n, d, None))
        for df in (-1, 1):
            n = (x, z, f + df)
            if n in self.adj and n not in visited:
                lower, upper = (cell, n) if df == 1 else (n, cell)
                sides = self._ladder_options(lower, upper)
                if sides:
                    out.append((self.spec.ladder_weight, n, None, self.rng.choice(sides)))
        return out

    def link(self, cell, n, d, side):
        self.adj[cell].add(n)
        self.adj[n].add(cell)
        if d is not None:
            self.opened[cell].add(d)
            self.opened[n].add((-d[0], -d[1]))
        else:
            lower, upper = (cell, n) if n[2] > cell[2] else (n, cell)
            self.ladder_side[lower] = side
            self.reserved[lower].add(side)
            self.reserved[upper].add(side)


def _generate_rooms(spec):
    """Rooms and halls joined by doors and short corridors, with wrong turns that grow toward the exit.

    Rooms are placed first. Each room is one place and so is each corridor cell, and the
    carver builds a tree over places, so there is exactly one route between any two places
    while rooms stay open inside. A near depth-first pass finds the route (the trunk);
    everything else is regrown as branches off it, bigger and busier the further along it hangs.
    """
    size, floors = spec.size, spec.floors
    if size < MIN_ROOMS_SIZE:
        raise GenerationError(f"the rooms layout needs a maze at least {MIN_ROOMS_SIZE} cells wide")
    rng = random.Random(spec.seed)
    top = floors - 1
    entrance = (size // 2, size - 1, 0)
    atrium = frozenset()
    if spec.atrium:
        ax, az = rng.randrange(2, size - 3), rng.randrange(2, size - 3)
        atrium = frozenset((ax + dx, az + dz) for dx in (0, 1) for dz in (0, 1))
    rooms, room_of, owner = _place_rooms(spec, rng, atrium, entrance)
    if not rooms:
        raise GenerationError("no rooms fit")
    cells = [
        (x, z, f)
        for x in range(size)
        for z in range(size)
        for f in range(floors)
        if (x, z) not in atrium and (x, z, f) not in owner
    ]
    room_cells = [sorted(r.cells) for r in rooms]
    place = lambda c: room_of.get(c, c)  # a room index, or the corridor cell itself
    members = lambda c: room_cells[room_of[c]] if c in room_of else [c]

    # 1. A throwaway tree, grown almost depth-first, to find a long winding trunk.
    def new_carver():
        carver = _Carver(spec, rng, cells, rooms)
        # The entrance and the exit open through a wall, so no ladder may hang there.
        carver.opened[entrance].add(SOUTH)
        for x in range(size):
            if (x, 0, top) in carver.opened:
                carver.opened[(x, 0, top)].add(NORTH)
        return carver

    trial = new_carver()
    visited, active = set(members(entrance)), list(members(entrance))
    while active:
        i = rng.randrange(len(active)) if rng.random() < TRUNK_BRANCHINESS else len(active) - 1
        cell = active[i]
        opts = trial.options(cell, visited)
        if not opts:
            active.pop(i)
            continue
        _, n, d, side = _weighted_choice(rng, opts)
        trial.link(cell, n, d, side)
        for m in members(n):
            visited.add(m)
            active.append(m)
    if len(visited) != len(cells):
        raise GenerationError(f"carver left {len(cells) - len(visited)} cells sealed off")
    dist = _distances(trial.adj, entrance)
    want = ROUTE_TARGET * len(cells)
    exit_cell = min(((x, 0, top) for x in range(size)), key=lambda c: (abs(dist[c] + 1 - want), c))
    trunk = _path(trial.adj, entrance, exit_cell)

    # 2. Keep only the trunk's doors and ladders; regrow the rest as branches off it.
    carve = new_carver()
    for a, b in zip(trunk, trunk[1:]):
        if place(a) == place(b):
            continue  # crossing a room
        if a[2] == b[2]:
            carve.link(a, b, (b[0] - a[0], b[1] - a[1]), None)
        else:
            carve.link(a, b, None, trial.ladder_side[min(a, b, key=lambda c: c[2])])
    places = []  # the trunk as places, in order
    for c in trunk:
        if not places or places[-1] != place(c):
            places.append(place(c))
    L = len(places)
    if L < 4:
        raise GenerationError("the route is too short")
    visited = {m for c in trunk for m in members(c)}

    def onward(p, on_trunk):  # doors (or ladders) this place may still open
        if not isinstance(p, int):  # a corridor cell
            return (1 if rng.random() < 0.8 else 2) if on_trunk else 3
        k = rng.choice(ROOM_DOORS[rooms[p].kind]) - 1  # one door is the way in
        return max(1, k) if on_trunk else k

    budget = {p: onward(p, True) for p in places}

    def branch(i, scale=1.0):
        t = i / (L - 1) if spec.ramp else 0.5
        home = list(room_cells[places[i]]) if isinstance(places[i], int) else [places[i]]
        return {
            "cells": home,
            "active": [],
            "size": 0,
            "cap": round(2 + 60 * t * t),
            "weight": scale * (0.08 + t) ** spec.ramp,
            "branchiness": spec.branchiness * (0.3 + 1.4 * t),
        }

    branches, seeded = [], set()
    i = rng.randint(1, 3)
    while i < L - 1:  # forks are sparser early on
        branches.append(branch(i))
        seeded.add(i)
        i += rng.randint(2, 5) + (round(3 * (1 - i / (L - 1))) if spec.ramp else 1)

    def step(b, door_budgets):
        act = b["active"]
        j = rng.randrange(len(act)) if rng.random() < b["branchiness"] else len(act) - 1
        cell = act[j]
        src = place(cell)
        opts = [] if door_budgets and budget[src] <= 0 else carve.options(cell, visited)
        if not opts:
            act.pop(j)
            return
        _, n, d, side = _weighted_choice(rng, opts)
        carve.link(cell, n, d, side)
        budget[src] -= 1
        budget[place(n)] = onward(place(n), False)
        for m in members(n):
            visited.add(m)
            act.append(m)
            b["cells"].append(m)
        b["size"] += 1  # one more place

    def grow(size_caps, door_budgets):
        for b in branches:
            b["active"] = list(b["cells"])
        while True:
            live = [b for b in branches if b["active"] and not (size_caps and b["size"] >= b["cap"])]
            if not live:
                return
            r = rng.random() * sum(b["weight"] for b in live)
            for b in live:
                r -= b["weight"]
                if r <= 0:
                    break
            step(b, door_budgets)

    grow(True, True)  # small branches early, big ones late
    grow(False, True)  # branches run on; rooms still keep few doors
    branches += [branch(i, 0.05) for i in range(1, L - 1) if i not in seeded]
    grow(False, False)  # whatever is left joins wherever it can
    if len(visited) != len(cells):
        raise GenerationError(f"carver left {len(cells) - len(visited)} cells sealed off")

    hollow = {}
    for room in rooms:
        for c in sorted(room.core):
            hollow[c] = min(room.cells, key=lambda m: (abs(m[0] - c[0]) + abs(m[1] - c[1]), m))
        if room.tall:
            for c in sorted(room.cells | room.core):
                above = (c[0], c[1], c[2] + 1)
                hollow[above] = hollow.get(c, c)
    maze = Maze(
        spec,
        carve.adj,
        carve.ladder_side,
        entrance,
        exit_cell,
        chambers=[r.cells for r in rooms],
        chamber_of=room_of,
        atrium=atrium,
        rooms=rooms,
        hollow=hollow,
    )
    maze.solution = _path(carve.adj, entrance, exit_cell)
    maze.clues = place_clues(maze, rng)
    return maze


def _weighted_choice(rng, options):
    total = sum(o[0] for o in options)
    r = rng.random() * total
    for o in options:
        r -= o[0]
        if r <= 0:
            return o
    return options[-1]


def _distances(adj, start):
    dist = {start: 0}
    queue = deque([start])
    while queue:
        c = queue.popleft()
        for n in adj[c]:
            if n not in dist:
                dist[n] = dist[c] + 1
                queue.append(n)
    return dist


def _path(adj, start, goal):
    prev = {start: None}
    queue = deque([start])
    while queue:
        c = queue.popleft()
        if c == goal:
            break
        for n in adj[c]:
            if n not in prev:
                prev[n] = c
                queue.append(n)
    path, c = [], goal
    while c is not None:
        path.append(c)
        c = prev[c]
    return path[::-1]


def route_forks(maze):
    """Forks on the true route whose correct way out is a sideways passage.

    Returns (index on route, cell, correct next cell, wrong neighbors). Forks where
    the right move is a ladder are skipped, since a ladder is already a landmark.
    """
    if maze.rooms:
        return _room_forks(maze)
    forks = []
    path = maze.solution
    for i, cell in enumerate(path[:-1]):
        if maze.degree(cell) < 3:
            continue
        nxt = path[i + 1]
        room = maze.chamber_of.get(cell)
        # Moving within a chamber or up a ladder needs no clue: the way on is in plain view.
        if nxt[2] != cell[2] or (room is not None and maze.chamber_of.get(nxt) == room):
            continue
        prev = path[i - 1] if i else None
        wrong = [
            n
            for n in maze.adj[cell]
            if n not in (prev, nxt) and n[2] == cell[2] and (room is None or maze.chamber_of.get(n) != room)
        ]
        forks.append((i, cell, nxt, wrong))
    return forks


def marker_hidden(maze, a, b):
    """Whether the floor of the passage a->b is unseen from the floor below.

    Clue markers replace that floor block, so they only go where the same spot
    one floor down is a solid wall (or the ground).
    """
    if a[2] == 0:
        return True
    below_a, below_b = a[:2] + (a[2] - 1,), b[:2] + (b[2] - 1,)
    if below_a not in maze.adj or below_b not in maze.adj:
        return False  # the atrium is underneath
    return not maze.open_between(below_a, below_b)


def _tier_count(theme):
    return {"belts": len(BELTS), "ores": len(ORES)}.get(theme, 0)


def place_clues(maze, rng):
    spec = maze.spec
    if spec.theme == "none":
        return []
    if maze.rooms:
        return _place_clues_paced(maze, rng)
    forks = route_forks(maze)
    eligible = [f for f in forks if marker_hidden(maze, f[1], f[2])]
    if spec.theme == "word":
        letters = [c for c in spec.word.upper() if c.isalpha()]
        if not letters:
            raise GenerationError("the word theme needs a word")
        if len(eligible) < len(letters):
            raise GenerationError(f"only {len(eligible)} forks for a {len(letters)}-letter word")
        # Spread the letters evenly along the route.
        step = len(eligible) / len(letters)
        picks = [eligible[int(k * step)] for k in range(len(letters))]
    else:
        count = max(1, round(len(forks) * spec.clue_rate))
        picks = sorted(rng.sample(eligible, min(count, len(eligible))), key=lambda f: f[0])

    clues = []
    tiers = _tier_count(spec.theme)
    for k, (i, cell, nxt, _) in enumerate(picks):
        if spec.theme == "word":
            kind = letters[k]
        elif spec.theme == "f1":
            kind = F1_TEAM
        else:
            # Rank climbs across the route one step at a time, reaching the top
            # tier only when there are enough clues to get there.
            rank = k * tiers // len(picks) if len(picks) >= tiers else k
            kind = (BELTS if spec.theme == "belts" else ORES)[rank]
        clues.append(Clue(cell, nxt, kind, True, k))

    # Decoys go down a wrong branch at about as many forks as get real clues.
    last_rank = -1
    clue_at = {c.fork: c for c in clues}
    for i, cell, nxt, wrong in forks:
        if cell in clue_at and spec.theme in ("belts", "ores"):
            last_rank = _rank(spec.theme, clue_at[cell].kind)
        wrong = [n for n in wrong if marker_hidden(maze, cell, n)]
        if not wrong or rng.random() > spec.clue_rate:
            continue
        toward = rng.choice(wrong)
        if spec.theme == "word":
            kind = "?"
        elif spec.theme == "f1":
            kind = rng.choice(F1_RIVALS)
        else:
            allowed = {last_rank, last_rank + 1} if last_rank >= 0 else {0}
            bad = [r for r in range(tiers) if r not in allowed]
            kind = (BELTS if spec.theme == "belts" else ORES)[rng.choice(bad)]
        clues.append(Clue(cell, toward, kind, False))
    return clues


def _rank(theme, kind):
    return (BELTS if theme == "belts" else ORES).index(kind)


# --- Validation and scoring -------------------------------------------------


@dataclass
class Stats:
    cells: int
    route_length: int
    route_share: float
    dead_ends: int
    route_forks: int
    floor_changes: int
    descents: int
    clues: int
    decoys: int
    rooms: int = 0
    dead_end_rooms: int = 0
    ramp: float = 0.0  # centroid of the wrong-turn load along the route; 0.5 is even
    early_share: float = 0.0  # share of that load in the first third of the route

    @property
    def score(self):
        # Wrong turns available along the route matter most, then raw length.
        score = self.route_forks * 3 + self.route_length + self.dead_ends * 0.5 + self.descents * 10
        if self.rooms:
            score += 300 * (self.ramp - 0.5) + 2 * self.dead_end_rooms
        return score


# Bounds a maze has to land in. Scale-free so they hold for every size.
DIFFICULTY = {
    "min_detour": 3.0,  # route length vs the straight-line distance entrance to exit
    "max_route_share": 0.20,  # past this share of all cells the route is a slog, not a puzzle
    "max_cells_per_fork": 8,  # at least one wrong turn available every this many route cells
    "min_dead_end_share": 0.08,
}


def stats(maze) -> Stats:
    if maze.rooms:
        return _room_stats(maze)
    path = maze.solution
    floors = [c[2] for c in path]
    changes = sum(1 for a, b in zip(floors, floors[1:]) if a != b)
    descents = sum(1 for a, b in zip(floors, floors[1:]) if b < a)
    n = len(maze.adj)
    return Stats(
        cells=n,
        route_length=len(path),
        route_share=len(path) / n,
        dead_ends=sum(1 for c in maze.adj if maze.degree(c) == 1),
        route_forks=sum(1 for c in path[:-1] if maze.degree(c) >= 3),
        floor_changes=changes,
        descents=descents,
        clues=sum(1 for c in maze.clues if c.correct),
        decoys=sum(1 for c in maze.clues if not c.correct),
    )


def problems(maze) -> list:
    """Everything that makes this maze unfit. An empty list means it passes."""
    if maze.rooms:
        return _room_problems(maze)
    out = []
    spec = maze.spec
    s = stats(maze)
    if s.cells != (spec.size * spec.size - len(maze.atrium)) * spec.floors:
        out.append("cell count doesn't match the size")
    if len(_distances(maze.adj, maze.entrance)) != s.cells:
        out.append("some cells can't be reached from the entrance")
    edges = sum(len(v) for v in maze.adj.values()) // 2
    if edges != s.cells - 1:
        out.append(f"maze has loops ({edges} passages for {s.cells} cells)")
    if maze.solution[0] != maze.entrance or maze.solution[-1] != maze.exit:
        out.append("route doesn't run entrance to exit")
    if maze.exit[2] != spec.floors - 1:
        out.append("exit isn't on the top floor")
    if spec.floors > 1 and s.descents == 0:
        out.append("route never has to go down a floor")
    straight = sum(abs(a - b) for a, b in zip(maze.entrance, maze.exit)) + 1
    if s.route_length < DIFFICULTY["min_detour"] * straight:
        out.append(f"route too direct ({s.route_length} cells for a {straight}-cell straight line)")
    if s.route_share > DIFFICULTY["max_route_share"]:
        out.append(f"route too long ({s.route_length} of {s.cells} cells)")
    if s.route_forks * DIFFICULTY["max_cells_per_fork"] < s.route_length:
        out.append(f"too few wrong turns on the route ({s.route_forks} in {s.route_length} cells)")
    if s.dead_ends < DIFFICULTY["min_dead_end_share"] * s.cells:
        out.append(f"too few dead ends ({s.dead_ends})")
    out += clue_problems(maze)
    return out


def clue_problems(maze) -> list:
    out = []
    spec = maze.spec
    on_route = set(zip(maze.solution, maze.solution[1:]))
    correct = [c for c in maze.clues if c.correct]
    for c in maze.clues:
        if c.toward not in maze.adj[c.fork]:
            out.append(f"clue at {c.fork} points at a wall")
        elif not marker_hidden(maze, c.fork, c.toward):
            out.append(f"clue at {c.fork} can be seen from the floor below")
        if c.correct != ((c.fork, c.toward) in on_route):
            out.append(f"{'clue' if c.correct else 'decoy'} at {c.fork} is on the wrong side of the route")
    if spec.theme == "word":
        spelled = "".join(c.kind for c in sorted(correct, key=lambda c: c.index))
        if spelled != "".join(ch for ch in spec.word.upper() if ch.isalpha()):
            out.append("clues don't spell the word")
    if spec.theme in ("belts", "ores"):
        # Walking the route, each clue is the same rank as the last or one higher,
        # and no decoy at a fork shows a rank the rule would allow.
        order = _route_order(maze)
        last = -1
        events = sorted(maze.clues, key=lambda c: (order[c.fork], not c.correct))
        for c in events:
            r = _rank(spec.theme, c.kind)
            allowed = {last, last + 1} if last >= 0 else {0}
            if c.correct:
                if r not in allowed:
                    out.append(f"clue rank jumps at {c.fork}")
                last = r
            elif r in allowed:
                out.append(f"decoy at {c.fork} looks like a valid next rank")
    if spec.theme == "f1":
        for c in maze.clues:
            if (c.kind == F1_TEAM) != c.correct:
                out.append(f"team color mixed up at {c.fork}")
    return out


def place_of(maze, cell):
    """A room's index, or the corridor cell itself: the maze's unit of "place"."""
    return maze.chamber_of.get(cell, cell)


def place_exits(maze, p):
    """(from_cell, to_cell) for every door or ladder leading out of place p."""
    cells = sorted(maze.chambers[p]) if isinstance(p, int) else [p]
    return [(c, n) for c in cells for n in sorted(maze.adj[c]) if place_of(maze, n) != p]


def _room_forks(maze):
    """Like route_forks for the rooms layout: one fork per place the route leaves, however big it is."""
    forks = []
    path = maze.solution
    came = None  # (from_cell, to_cell) of the way the route entered the current place
    for i, a in enumerate(path[:-1]):
        b = path[i + 1]
        p = place_of(maze, a)
        if p == place_of(maze, b):
            continue
        others = [e for e in place_exits(maze, p) if e not in (came, (a, b))]
        came = (b, a)
        if not others or b[2] != a[2]:
            continue  # a ladder is its own landmark
        forks.append((i, a, b, sorted(e for e in others if e[0][2] == e[1][2])))
    return forks


def _clue_kind(theme, k, picks):
    """The kind of the k-th correct clue: rank climbs one step at a time, as in the corridors layout."""
    if theme == "f1":
        return F1_TEAM
    tiers = _tier_count(theme)
    rank = k * tiers // picks if picks >= tiers else k
    return (BELTS if theme == "belts" else ORES)[rank]


def _place_clues_paced(maze, rng):
    """Clues for the rooms layout: an even rhythm that thins out toward the exit."""
    spec = maze.spec
    forks = route_forks(maze)
    last = max(1, len(maze.solution) - 1)
    density = lambda i: min(1.0, spec.clue_rate * (1 + spec.clue_taper * (1 - 2 * i / last)))
    if spec.theme == "word":
        eligible = [f for f in forks if marker_hidden(maze, f[1], f[2])]
        letters = [c for c in spec.word.upper() if c.isalpha()]
        if not letters:
            raise GenerationError("the word theme needs a word")
        if len(eligible) < len(letters):
            raise GenerationError(f"only {len(eligible)} forks for a {len(letters)}-letter word")
        step = len(eligible) / len(letters)
        picks = [eligible[int(k * step)] for k in range(len(letters))]
    else:
        picks, credit = [], 0.5
        for fork in forks:
            credit = min(2.0, credit + density(fork[0]))
            if credit >= 1 and marker_hidden(maze, fork[1], fork[2]):
                picks.append(fork)
                credit -= 1

    clues = []
    for k, (i, cell, nxt, _) in enumerate(picks):
        kind = letters[k] if spec.theme == "word" else _clue_kind(spec.theme, k, len(picks))
        clues.append(Clue(cell, nxt, kind, True, k))

    # Decoys keep the same rhythm, down wrong doors that can carry a marker.
    tiers = _tier_count(spec.theme)
    last_rank, credit = -1, 0.0
    clue_at = {c.fork: c for c in clues}
    for i, cell, nxt, wrong in forks:
        if cell in clue_at and spec.theme in ("belts", "ores"):
            last_rank = _rank(spec.theme, clue_at[cell].kind)
        credit = min(2.0, credit + density(i))
        doors = [w for w in wrong if marker_hidden(maze, *w)]
        if not doors or credit < 1:
            continue
        credit -= 1
        a, b = rng.choice(doors)
        if spec.theme == "word":
            kind = "?"
        elif spec.theme == "f1":
            kind = rng.choice(F1_RIVALS)
        else:
            allowed = {last_rank, last_rank + 1} if last_rank >= 0 else {0}
            bad = [r for r in range(tiers) if r not in allowed]
            kind = (BELTS if spec.theme == "belts" else ORES)[rng.choice(bad)]
        clues.append(Clue(a, b, kind, False))
    return clues


def _route_order(maze):
    """{cell: position along the route}. In the rooms layout every other cell of a room the
    route crosses maps to where the route leaves that room, since decoy forks sit on them."""
    order = {cell: i for i, cell in enumerate(maze.solution)}
    if maze.rooms:
        leaves = {}
        for i, cell in enumerate(maze.solution):
            if cell in maze.chamber_of:
                leaves[maze.chamber_of[cell]] = i
        for cell, k in maze.chamber_of.items():
            if k in leaves:
                order.setdefault(cell, leaves[k])
    return order


def _place_graph(maze):
    """place -> the places it connects to by a door or ladder."""
    graph = {}
    for c, neighbors in maze.adj.items():
        p = place_of(maze, c)
        out = graph.setdefault(p, set())
        for n in neighbors:
            q = place_of(maze, n)
            if q != p:
                out.add(q)
    return graph


def _route_places(maze):
    places = []
    for c in maze.solution:
        p = place_of(maze, c)
        if not places or places[-1] != p:
            places.append(p)
    return places


def _branch_loads(maze, graph):
    """For each place along the route, the cost of the wrong turns leaving it.

    A wrong branch costs its size in places, capped at TRAP_CAP: past that the hot/cold
    hints take over, so more size adds nothing.
    """
    places = _route_places(maze)
    on_route = set(places)
    loads = []
    for p in places:
        load, count = 0, 0
        for q in graph[p]:
            if q in on_route:
                continue
            count += 1
            seen, queue = {p, q}, deque([q])
            while queue:
                for r in graph[queue.popleft()]:
                    if r not in seen:
                        seen.add(r)
                        queue.append(r)
            load += min(len(seen) - 1, TRAP_CAP)
        loads.append((load, count))
    return places, loads


def ramp_profile(maze):
    """(centroid, early_share) of the wrong-turn load along the route, as shares of its length.

    0.5 is an even spread; the rooms layout wants wrong turns to build toward the exit.
    """
    places, loads = _branch_loads(maze, _place_graph(maze))
    total = sum(load for load, _ in loads)
    if not total:
        return 0.0, 0.0
    last = max(1, len(places) - 1)
    centroid = sum(i / last * load for i, (load, _) in enumerate(loads)) / total
    early = sum(load for i, (load, _) in enumerate(loads) if i / last < 1 / 3) / total
    return centroid, early


def late_share(maze):
    """Share of the wrong-turn load in the last third of the route (see ramp_profile)."""
    places, loads = _branch_loads(maze, _place_graph(maze))
    total = sum(load for load, _ in loads)
    last = max(1, len(places) - 1)
    return sum(load for i, (load, _) in enumerate(loads) if i / last > 2 / 3) / total if total else 0.0


def _room_stats(maze):
    graph = _place_graph(maze)
    places, loads = _branch_loads(maze, graph)
    path = maze.solution
    floors = [c[2] for c in path]
    centroid, early = ramp_profile(maze)
    exits = lambda p: len(graph[p]) + (p in (maze.entrance, maze.exit))
    return Stats(
        cells=len(maze.adj),
        route_length=len(path),
        route_share=len(path) / len(maze.adj),
        dead_ends=sum(1 for p in graph if exits(p) == 1),
        route_forks=sum(1 for _, count in loads[:-1] if count),
        floor_changes=sum(1 for a, b in zip(floors, floors[1:]) if a != b),
        descents=sum(1 for a, b in zip(floors, floors[1:]) if b < a),
        clues=sum(1 for c in maze.clues if c.correct),
        decoys=sum(1 for c in maze.clues if not c.correct),
        rooms=len(maze.rooms),
        dead_end_rooms=sum(1 for k in range(len(maze.rooms)) if exits(k) == 1),
        ramp=centroid,
        early_share=early,
    )


# Bounds for the rooms layout. Route lengths are in cells, but forks count places, since
# crossing a room is one decision however many cells it takes.
ROOMS_DIFFICULTY = {
    "min_detour": 2.5,
    "min_route_share": 0.10,
    "max_route_share": 0.22,
    "max_places_per_fork": 8,
    "min_dead_end_rooms": 0.10,
    "min_ramp": 0.58,
    "max_early_share": 0.22,
}


def _room_problems(maze):
    out = []
    spec = maze.spec
    s = stats(maze)
    graph = _place_graph(maze)
    places = _route_places(maze)
    if s.cells != (spec.size * spec.size - len(maze.atrium)) * spec.floors - len(maze.hollow):
        out.append("cell count doesn't match the size")
    if len(_distances(maze.adj, maze.entrance)) != s.cells:
        out.append("some cells can't be reached from the entrance")
    for k, room in enumerate(maze.rooms):
        if any(
            (c[0] + d[0], c[1] + d[1], c[2]) in room.cells and (c[0] + d[0], c[1] + d[1], c[2]) not in maze.adj[c]
            for c in room.cells
            for d in HORIZONTAL
        ):
            out.append(f"room {k} has a wall inside it")
    links = sum(1 for c, ns in maze.adj.items() for n in ns if place_of(maze, c) != place_of(maze, n)) // 2
    if links != len(graph) - 1:
        out.append(f"more than one way between rooms ({links} doors and ladders for {len(graph)} places)")
    if maze.entrance in maze.chamber_of or maze.exit in maze.chamber_of:
        out.append("the entrance or exit is inside a room")
    if maze.solution[0] != maze.entrance or maze.solution[-1] != maze.exit:
        out.append("route doesn't run entrance to exit")
    if maze.exit[2] != spec.floors - 1:
        out.append("exit isn't on the top floor")
    if spec.floors > 1 and s.descents == 0:
        out.append("route never has to go down a floor")
    d = ROOMS_DIFFICULTY
    straight = sum(abs(a - b) for a, b in zip(maze.entrance, maze.exit)) + 1
    if s.route_length < d["min_detour"] * straight:
        out.append(f"route too direct ({s.route_length} cells for a {straight}-cell straight line)")
    if s.route_share > d["max_route_share"]:
        out.append(f"route too long ({s.route_length} of {s.cells} cells)")
    if s.route_share < d["min_route_share"]:
        out.append(f"route too short ({s.route_length} of {s.cells} cells)")
    if s.route_forks * d["max_places_per_fork"] < len(places):
        out.append(f"too few wrong turns on the route ({s.route_forks} in {len(places)} places)")
    if s.dead_end_rooms < d["min_dead_end_rooms"] * len(maze.rooms):
        out.append(f"too few dead-end rooms ({s.dead_end_rooms} of {len(maze.rooms)})")
    if spec.ramp > 0 and (s.ramp < d["min_ramp"] or s.early_share > d["max_early_share"]):
        out.append(f"wrong turns don't build toward the exit (centroid {s.ramp:.2f}, early share {s.early_share:.2f})")
    out += clue_problems(maze)
    return out


def best_of(spec: MazeSpec, candidates: int = 30):
    """Try several seeds derived from spec.seed and keep the hardest that passes.

    Returns (maze, stats, rejected) where rejected maps seed -> reasons.
    """
    rng = random.Random(spec.seed)
    best, best_stats, rejected = None, None, {}
    for _ in range(candidates):
        seed = rng.randrange(1, 2**31)
        trial = MazeSpec(**{**spec.__dict__, "seed": seed})
        try:
            maze = generate(trial)
        except GenerationError as e:
            rejected[seed] = [str(e)]
            continue
        issues = problems(maze)
        if issues:
            rejected[seed] = issues
            continue
        s = stats(maze)
        if best is None or s.score > best_stats.score:
            best, best_stats = maze, s
    return best, best_stats, rejected


def floor_map(maze, floor, show_route=False) -> str:
    """ASCII map of one floor. ^ ladder up, v ladder down, x both, o room, % scenery, ~ atrium, * route."""
    size = maze.spec.size
    route = set(maze.solution) if show_route else set()
    rows = []
    for bz in range(2 * size + 1):
        row = []
        for bx in range(2 * size + 1):
            if bx % 2 and bz % 2 and ((bx - 1) // 2, (bz - 1) // 2) in maze.atrium:
                row.append("~")
            elif bx % 2 and bz % 2 and ((bx - 1) // 2, (bz - 1) // 2, floor) in maze.hollow:
                row.append("%")
            elif bx % 2 and bz % 2:
                c = ((bx - 1) // 2, (bz - 1) // 2, floor)
                up = (c[0], c[1], floor + 1) in maze.adj[c]
                down = (c[0], c[1], floor - 1) in maze.adj[c]
                ch = "x" if up and down else "^" if up else "v" if down else "o" if c in maze.chamber_of else " "
                if c == maze.entrance:
                    ch = "E"
                elif c == maze.exit:
                    ch = "X"
                elif c in route and ch == " ":
                    ch = "*"
                row.append(ch)
            elif bx % 2 or bz % 2:
                a, b = _wall_neighbors(bx, bz, floor)
                open_ = maze.open_between(a, b) or _same_room(maze, a, b)
                outside = _is_outside_opening(maze, bx, bz, floor)
                if open_ or outside:
                    row.append("*" if a in route and b in route else " ")
                else:
                    row.append("#")
            else:
                around = {((bx - 1 + dx) // 2, (bz - 1 + dz) // 2, floor) for dx in (0, 2) for dz in (0, 2)}
                rooms = {maze.chamber_of.get(maze.hollow.get(c, c)) for c in around}
                row.append(" " if len(rooms) == 1 and None not in rooms else "#")
        rows.append("".join(row))
    return "\n".join(rows)


def _same_room(maze, a, b):
    """Whether two cells, scenery included, belong to the same room."""
    ra = maze.chamber_of.get(maze.hollow.get(a, a))
    return ra is not None and ra == maze.chamber_of.get(maze.hollow.get(b, b))


def _wall_neighbors(bx, bz, floor):
    if bx % 2:  # wall between cells stacked north-south
        return ((bx - 1) // 2, bz // 2 - 1, floor), ((bx - 1) // 2, bz // 2, floor)
    return (bx // 2 - 1, (bz - 1) // 2, floor), (bx // 2, (bz - 1) // 2, floor)


def _is_outside_opening(maze, bx, bz, floor):
    size = maze.spec.size
    for cell, edge_z in ((maze.entrance, 2 * size), (maze.exit, 0)):
        if cell[2] == floor and bx == 2 * cell[0] + 1 and bz == edge_z:
            return True
    return False
