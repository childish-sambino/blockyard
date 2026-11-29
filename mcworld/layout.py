"""Turn a maze into actual blocks and check that a player can walk it.

Coordinates here are relative: the maze's north-west corner on the ground is
(0, 0, 0). The ground surface is y=0, so players stand at y=1. North is -z.

Each cell is `width` blocks square with 1-block walls between cells, so cell
(cx, cz) spans x = pitch*cx+1 .. pitch*cx+width, where pitch = width + 1.
Wall lines sit at multiples of the pitch. Each floor is FLOOR_H blocks tall:
one slab plus headroom.
"""

import random
from collections import Counter, deque
from dataclasses import dataclass

from . import maze as mz

MARGIN = 3  # cleared ground around everything that gets built
ROOM_DEPTH = 7

GROUND = "polished_blackstone"
FOUNDATION = "stone"
ROOM_LAMP = "glowstone"  # the treasure room's ceiling
ROOM_WALL = "polished_blackstone_bricks"
# Corridor lights are invisible so nothing in the maze but a clue ever glows.
CORRIDOR_LIGHT = "light_block_15"
# An invisible light floats above every clue strip (decoys too) so it stands out.
CLUE_LIGHT = "light_block_10"
HOME_PAD = "emerald_block"
WINDOW = "glass"
# Bedrock ladders fall off anything see-through, so these can't sit behind one.
CANT_HOLD_LADDER = {WINDOW, "water", "lava", "azalea", "flowering_azalea"}

LIGHT_RATE = {"lit": 0.35, "dim": 0.1, "dark": 0.0}

CLUE_BLOCKS = {
    "belts": {b: f"{b}_wool" for b in mz.BELTS},
    "ores": {
        "wood": "oak_planks",
        "stone": "cobblestone",
        "iron": "iron_block",
        "gold": "gold_block",
        "diamond": "diamond_block",
        "netherite": "netherite_block",
    },
    "f1": {
        "ferrari": "red_concrete",
        "mclaren": "orange_concrete",
        "mercedes": "cyan_concrete",
        "red_bull": "blue_concrete",
        "aston_martin": "green_concrete",
    },
}
WORD_MARKER = "bookshelf"

# Floors only use blocks with an identical-looking infested twin. Off-route
# floors get the twin, which drives the hot/cold hints.
INFESTED = {
    "stone_bricks": "infested_stone_bricks",
    "mossy_stone_bricks": "infested_mossy_stone_bricks",
    "cracked_stone_bricks": "infested_cracked_stone_bricks",
    "cobblestone": "infested_cobblestone",
    "stone": "infested_stone",
    "deepslate": "infested_deepslate",
}


@dataclass(frozen=True)
class Palette:
    name: str
    floors: tuple  # (block, weight); the first is the most common
    walls: tuple


PALETTES = [
    Palette(
        "mossy keep",
        (("stone_bricks", 6), ("mossy_stone_bricks", 3), ("cracked_stone_bricks", 1)),
        (("mossy_stone_bricks", 6), ("stone_bricks", 3), ("cracked_stone_bricks", 1), ("mossy_cobblestone", 1)),
    ),
    Palette(
        "deep dark",
        (("deepslate", 1),),
        (("deepslate_bricks", 6), ("cracked_deepslate_bricks", 2), ("deepslate_tiles", 2), ("polished_deepslate", 1)),
    ),
    Palette(
        "tuff halls",
        (("cobblestone", 1),),
        (("tuff_bricks", 6), ("polished_tuff", 2), ("tuff", 2), ("andesite", 1)),
    ),
    Palette(
        "blackstone vault",
        (("stone", 1),),
        (
            ("polished_blackstone_bricks", 6),
            ("cracked_polished_blackstone_bricks", 2),
            ("blackstone", 2),
            ("gilded_blackstone", 1),
        ),
    ),
]
PLAIN = Palette("plain", (("deepslate", 1),), (("deepslate_bricks", 1),))

# Ladder facing_direction is the way the ladder faces, away from its wall.
LADDER_FACING = {mz.SOUTH: 2, mz.NORTH: 3, mz.EAST: 4, mz.WEST: 5}

FLUIDS = {"water", "lava"}
PASSABLE = {"air", CLUE_LIGHT, CORRIDOR_LIGHT, "water", "moss_carpet"}
# Blocks that give off light a player can see. Only clues and the atrium may use them.
VISIBLE_LIGHTS = {"glowstone", "sea_lantern", "shroomlight", "lantern", "redstone_lamp", "ochre_froglight", "lava"}

# F1 cars. Side view for corridors, 7 long and 2 tall, nose first: rows are
# (bottom, top), "B" body, "W" wheel, "w" wing, "H" helmet, "." empty.
CAR_SIDE = ("wWBBBWB", "..BHBBw")
CAR_PARTS = {"W": "black_concrete", "w": "black_concrete", "H": "yellow_concrete"}
# Full-size 3D car for chambers, 3 wide and 5 long (nose first), bottom then top layer.
CAR_3D = (
    ("www", "W.W", ".B.", "WBW", "BBB"),
    ("...", "...", "BHB", ".B.", "www"),
)
# Hall-sized F1 cars, drawn layer by layer from the floor up. Each layer is one row per block
# along the car (nose first) and one character per block across it: "B" body in team color,
# "W" tires, wings and other black parts, "w" white trim, "H" the driver's helmet, "." empty.
GIANT_CAR = (
    ("BBBBBBB", "ww.B.ww", "...B...", "WW.B.WW", "WW.B.WW", "WWBBBWW", ".BBBBB.", ".BBBBB.",
     ".BBBBB.", ".BBBBB.", "WWBBBWW", "WWBBBWW", "WW.W.WW", "B.....B", "B.....B"),
    ("w.....w", "w.....w", "...B...", "WW.w.WW", "WWWwWWW", "WW.B.WW", "..BBB..", ".WBBBW.",
     ".BBBBB.", ".BBBBB.", "WWBBBWW", "WWWBWWW", "WW.W.WW", "B..W..B", "B.....B"),
    (".......", ".......", ".......", ".......", ".......", ".......", "..BWB..", "..BHB..",
     "...B...", "...B...", "WW.B.WW", "WW...WW", "WW...WW", "B.....B", "B.....B"),
    (".......", ".......", ".......", ".......", ".......", ".......", ".......", "...W...",
     "...B...", ".......", ".......", ".......", ".......", "BWWWWWB", "BBBBBBB"),
)
BIG_CAR = (
    ("BBBBBBB", "..wBw..", "WW.B.WW", "WWBBBWW", ".BBBBB.", ".BBBBB.", ".BBBBB.", "WWBBBWW",
     "WWWWWWW", "B.....B", "B.....B"),
    ("w.....w", "...B...", "WWWwWWW", "WW.B.WW", "..BBB..", ".WBHBW.", "..BBB..", "WWWBWWW",
     "WW.W.WW", "B..W..B", "B.....B"),
    (".......", ".......", ".......", ".......", ".......", "...W...", "...B...", "WW...WW",
     "WW...WW", "BWWWWWB", "BBBBBBB"),
)
MODEL_PARTS = {"W": "black_concrete", "w": "white_concrete", "H": "yellow_concrete"}
CAR_COLORS = {
    "ferrari": "red_concrete",
    "mclaren": "orange_concrete",
    "mercedes": "cyan_concrete",
    "red_bull": "blue_concrete",
    "aston_martin": "green_concrete",
}

# Murals are neutral scenery, so they stay away from every clue color.
MURALS = {
    "checkered flag": lambda col, row: "black_concrete" if (col + row) % 2 else "white_concrete",
    "tire wall": lambda col, row: "white_concrete" if row % 2 else "black_concrete",
    "track lights": lambda col, row: "yellow_concrete" if row == 2 and col % 2 == 0 else "gray_concrete",
}


# Wall styles for the rooms layout: single full-cube blocks that no clue, mural or floor uses,
# so a styled room reads as a place of its own without ever looking like a marker.
ROOM_STYLES = [
    "brick_block", "smooth_sandstone", "quartz_bricks", "prismarine_bricks", "purpur_block", "nether_brick",
    "spruce_planks", "birch_planks", "dark_oak_planks", "cherry_planks", "bamboo_planks", "mud_bricks",
    "calcite", "end_bricks", "yellow_terracotta", "purple_terracotta", "brown_terracotta",
]
PROP_LIGHT_RATE = 0.25  # share of rooms without a core that get a small prop on one slot


def ladder(side):
    return f'ladder ["facing_direction"={LADDER_FACING[side]}]'


def is_passable(block):
    return block in PASSABLE or block.startswith("ladder") or block.endswith("_carpet") or block.startswith("wooden_door")


@dataclass
class Box:
    x1: int
    y1: int
    z1: int
    x2: int
    y2: int
    z2: int

    def __contains__(self, p):
        x, y, z = p
        return self.x1 <= x <= self.x2 and self.y1 <= y <= self.y2 and self.z1 <= z <= self.z2


@dataclass
class Sculpture:
    kind: str  # car color key
    cells: tuple  # the cells it sits in
    correct: bool  # True = marks the route (theme team color)


@dataclass
class Prop:
    """A piece of scenery in a room: what it is, which room, and exactly the blocks it placed."""

    kind: str
    room: int
    blocks: dict  # position -> block


class Site:
    """Every block the build places, plus the points the server pack needs."""

    def __init__(
        self,
        maze,
        lighting="dim",
        treasure=True,
        theme_room=True,
        checkpoint_count=4,
        width=1,
        palettes=False,
        sculptures=False,
        murals=False,
        scenery=False,
        doors=0,
    ):
        self.maze = maze
        spec = maze.spec
        self.size, self.floors = spec.size, spec.floors
        self.W = width
        self.P = width + 1
        self.H = 4 if width == 1 else 5  # wider corridors get more headroom
        self.n = self.P * self.size  # last wall line
        self.top = self.H * self.floors
        self.maze_box = Box(0, 0, 0, self.n, self.top, self.n)
        self.rng = random.Random(spec.seed)
        self.palettes = PALETTES if palettes else [PLAIN]

        ex = self.cell_x(maze.exit[0]) + width // 2
        self.exit_x = ex
        yf = self.H * (self.floors - 1)
        self.room_floor_y = yf
        self.room_box = Box(ex - 3, yf, -ROOM_DEPTH, ex + 3, yf + self.H, 0)
        self.room_inside = Box(ex - 2, yf + 1, -ROOM_DEPTH + 1, ex + 2, yf + self.H - 1, -1)

        self.entrance_x = self.cell_x(maze.entrance[0]) + width // 2
        self.spawn = (self.entrance_x, 1, self.n + 6)
        self.door = (self.entrance_x, 2, self.n)  # the entrance doorway, for facing it
        self.home_pad = (ex - 2, yf + 1, -ROOM_DEPTH + 1)
        self.chest = (ex + 2, yf + 1, -ROOM_DEPTH + 1)

        x1 = min(-2, ex - 3) - MARGIN
        x2 = max(self.n + 2, ex + 3) + MARGIN
        self.footprint = Box(x1, -6, -ROOM_DEPTH - MARGIN, x2, self.top + 8, self.n + 9 + MARGIN)
        # Players are switched to Adventure inside this box. It stops short of
        # the spawn point so the plaza stays in the world's normal game mode.
        self.zone = Box(min(-2, ex - 4), -2, -ROOM_DEPTH - 2, max(self.n + 2, ex + 4), self.top + 4, self.n + 2)

        self.atrium_box = None
        if maze.atrium:
            ax, az = min(c[0] for c in maze.atrium), min(c[1] for c in maze.atrium)
            self.atrium_box = Box(
                self.P * ax + 1, 1, self.P * az + 1, self.P * (ax + 2) - 1, self.top - 1, self.P * (az + 2) - 1
            )

        self.blocks = {}
        self.checkpoints = []  # (number, feet position), numbered from 1 along the route
        self.markers = []  # (clue, middle floor position of the clue strip)
        self.sculptures = []
        self.chamber_kinds = {}  # chamber index -> what's in it
        self.props = []  # scenery in rooms (rooms layout)
        self.doors = []  # (cell, neighbor) of every doorway that got a wooden door
        self.door_blocks = set()
        self.room_style = {}  # room index -> wall block
        self._room_cols = {}
        self._build(lighting, treasure, theme_room, checkpoint_count, sculptures, murals, scenery, doors)

    # --- Geometry ---------------------------------------------------------

    def cell_x(self, cx):
        return self.P * cx + 1

    def cell_blocks(self, cell):
        x0, z0 = self.cell_x(cell[0]), self.cell_x(cell[1])
        return [(x, z) for x in range(x0, x0 + self.W) for z in range(z0, z0 + self.W)]

    def feet(self, cell):
        """Where a player stands in the middle of a cell."""
        return (self.cell_x(cell[0]) + self.W // 2, self.H * cell[2] + 1, self.cell_x(cell[1]) + self.W // 2)

    def strip_box(self, clue):
        """The space a player's feet occupy standing on a clue strip."""
        strip = self.passage_blocks(clue.fork, clue.toward)
        y = self.H * clue.fork[2] + 1
        return Box(min(x for x, _ in strip), y, min(z for _, z in strip), max(x for x, _ in strip), y + 1, max(z for _, z in strip))

    def floor_pairs(self):
        """(on-route block, off-route twin) for every floor stone in use."""
        used = {blk for f in range(self.floors) for blk, _ in self.palette(f).floors}
        return sorted((blk, INFESTED[blk]) for blk in used)

    def cell_box(self, cell):
        """The space a player's feet occupy anywhere in a cell, for triggers."""
        x0, z0, y = self.cell_x(cell[0]), self.cell_x(cell[1]), self.H * cell[2] + 1
        return Box(x0, y, z0, x0 + self.W - 1, y + 1, z0 + self.W - 1)

    def passage_blocks(self, a, b):
        """(x, z) of the wall-line blocks between two side-by-side cells."""
        if a[0] != b[0]:
            x = self.P * max(a[0], b[0])
            z0 = self.cell_x(a[1])
            return [(x, z) for z in range(z0, z0 + self.W)]
        z = self.P * max(a[1], b[1])
        x0 = self.cell_x(a[0])
        return [(x, z) for x in range(x0, x0 + self.W)]

    def palette(self, floor):
        return self.palettes[floor % len(self.palettes)]

    def _pick(self, options):
        r = self.rng.random() * sum(w for _, w in options)
        for block, w in options:
            r -= w
            if r <= 0:
                return block
        return options[0][0]

    def base_block(self, p):
        """What the build's bulk fills put here, before any detail."""
        x, y, z = p
        if p in self.maze_box:
            f = min(y // self.H, self.floors - 1)
            pal = self.palette(f)
            # Most floor is off the route, so the infested twin is the cheaper base.
            return INFESTED[pal.floors[0][0]] if y % self.H == 0 else pal.walls[0][0]
        return FOUNDATION if y < 0 else GROUND if y == 0 else "air"

    # --- Building ---------------------------------------------------------

    def _build(self, lighting, treasure, theme_room, checkpoint_count, sculptures, murals, scenery, doors):
        maze, b, H = self.maze, self.blocks, self.H
        box = self.maze_box
        for x in range(box.x1, box.x2 + 1):
            for z in range(box.z1, box.z2 + 1):
                for y in range(0, self.top + 1):
                    pal = self.palette(min(y // H, self.floors - 1))
                    b[(x, y, z)] = self._pick(pal.floors) if y % H == 0 else self._pick(pal.walls)

        def carve(cols, f):
            for x, z in cols:
                for y in range(H * f + 1, H * f + H):
                    b[(x, y, z)] = "air"

        for cell, neighbors in maze.adj.items():
            carve(self.cell_blocks(cell), cell[2])
            for nb in neighbors:
                if nb[2] == cell[2]:
                    carve(self.passage_blocks(cell, nb), cell[2])
        if maze.rooms:
            self._open_rooms()
            self._floor_rooms()
            if self.palettes is PALETTES:
                self._style_rooms()
        else:
            for k, cells in enumerate(maze.chambers):
                carve(self.chamber_cols(k), next(iter(cells))[2])

            # Floors: off-route spots get the infested twin of whatever stone is there.
            route = set(maze.solution)
            on_route_chambers = {maze.chamber_of[c] for c in route if c in maze.chamber_of}
            for cell, neighbors in maze.adj.items():
                f = cell[2]
                k = maze.chamber_of.get(cell)
                cols = self.chamber_cols(k) if k is not None else self.cell_blocks(cell)
                on = cell in route or k in on_route_chambers
                self._floor(cols, f, on)
                for nb in neighbors:
                    if nb[2] == f and (k is None or maze.chamber_of.get(nb) != k):
                        self._floor(self.passage_blocks(cell, nb), f, cell in route and nb in route)

        # Ladders come after the floors so the shaft cuts through them.
        self.ladder_backs = {}  # ladder position -> the wall block it hangs on
        for (cx, cz, f), side in maze.ladder_side.items():
            x, z = self.ladder_column((cx, cz, f), side)
            for y in range(H * f + 1, H * (f + 1) + 3):
                b[(x, y, z)] = ladder(side)
                self.ladder_backs[(x, y, z)] = (x + side[0], y, z + side[1])

        ent, ex = maze.entrance, maze.exit
        carve([(x, self.n) for x in range(self.cell_x(ent[0]), self.cell_x(ent[0]) + self.W)], 0)
        carve([(x, 0) for x in range(self.cell_x(ex[0]), self.cell_x(ex[0]) + self.W)], self.floors - 1)

        rate = LIGHT_RATE[lighting]
        holes = {(x, z, f + 1) for x, z, f in maze.ladder_side}
        for cell in sorted(maze.adj):
            if cell in maze.ladder_side or cell in holes or self.rng.random() >= rate:
                continue
            x, _, z = self.feet(cell)
            b[(x, H * cell[2] + H - 1, z)] = CORRIDOR_LIGHT

        theme = maze.spec.theme
        for clue in maze.clues:
            strip = self.passage_blocks(clue.fork, clue.toward)
            y = H * clue.fork[2]
            for x, z in strip:
                b[(x, y, z)] = WORD_MARKER if theme == "word" else CLUE_BLOCKS[theme][clue.kind]
            mx, mz_ = strip[len(strip) // 2]
            b[(mx, y + 1, mz_)] = CLUE_LIGHT
            self.markers.append((clue, (mx, y, mz_)))

        if self.atrium_box:
            self._build_atrium()
        if maze.rooms:
            self._furnish_rooms(scenery, theme)
            self._hang_doors(doors)
        else:
            self._decorate_chambers(sculptures and theme == "f1")
        if sculptures and theme == "f1" and self.W >= 3:
            self._park_cars()
        if murals and theme == "f1" and self.W >= 3:
            self._paint_murals()

        self._place_checkpoints(checkpoint_count)
        self._build_room(treasure, theme_room)

    def _floor(self, cols, f, on_route):
        pal = self.palette(f)
        for x, z in cols:
            block = self._pick(pal.floors)
            self.blocks[(x, self.H * f, z)] = block if on_route else INFESTED[block]

    def chamber_cols(self, k):
        cells = self.maze.chambers[k]
        x0 = self.cell_x(min(c[0] for c in cells))
        z0 = self.cell_x(min(c[1] for c in cells))
        x1 = self.cell_x(max(c[0] for c in cells)) + self.W - 1
        z1 = self.cell_x(max(c[1] for c in cells)) + self.W - 1
        return [(x, z) for x in range(x0, x1 + 1) for z in range(z0, z1 + 1)]

    def ladder_column(self, cell, side):
        """The block next to the middle of the cell's wall on `side`."""
        x0, z0, m = self.cell_x(cell[0]), self.cell_x(cell[1]), self.W // 2
        return {
            mz.NORTH: (x0 + m, z0),
            mz.SOUTH: (x0 + m, z0 + self.W - 1),
            mz.WEST: (x0, z0 + m),
            mz.EAST: (x0 + self.W - 1, z0 + m),
        }[side]

    # --- Landmarks ----------------------------------------------------------

    def _build_atrium(self):
        """A sealed shaft through every floor: waterfall into a lit pool, seen through windows."""
        b, a, H = self.blocks, self.atrium_box, self.H
        for x in range(a.x1, a.x2 + 1):
            for z in range(a.z1, a.z2 + 1):
                for y in range(a.y1, a.y2 + 1):
                    b[(x, y, z)] = "water" if y == 1 else "air"
                if (x in (a.x1, a.x2)) and (z in (a.z1, a.z2)):
                    b[(x, 0, z)] = "sea_lantern"
                else:
                    b[(x, 0, z)] = "prismarine"
        # Waterfall from a source against the north wall, near the roof.
        b[((a.x1 + a.x2) // 2, a.y2, a.z1)] = "water"
        # Windows from every neighboring cell, on every floor.
        cols = {c for c in self.maze.atrium}
        for f in range(self.floors):
            for ax, az in cols:
                for d in mz.HORIZONTAL:
                    nb = (ax + d[0], az + d[1], f)
                    if nb[:2] in cols or nb not in self.maze.adj:
                        continue
                    backs = set(self.ladder_backs.values())
                    for x, z in self.passage_blocks((ax, az, f), nb):
                        for y in (H * f + 2, H * f + 3):
                            if (x, y, z) not in backs:
                                b[(x, y, z)] = WINDOW

    def _decorate_chambers(self, f1_cars):
        maze, route = self.maze, set(self.maze.solution)
        for k, cells in enumerate(maze.chambers):
            f = next(iter(cells))[2]
            on_route = any(c in route for c in cells)
            if f1_cars and on_route:
                # A full-size team car marks a chamber the route passes through.
                self._car_3d(k, mz.F1_TEAM)
                self.sculptures.append(Sculpture(mz.F1_TEAM, tuple(sorted(cells)), True))
                self.chamber_kinds[k] = "ferrari car"
                continue
            options = ["pool", "garden"] + (["lava"] if f == 0 else [])
            kind = self.rng.choice(options)
            self.chamber_kinds[k] = kind
            getattr(self, f"_chamber_{kind}")(k, f)

    def _chamber_extent(self, k):
        cols = self.chamber_cols(k)
        xs, zs = [c[0] for c in cols], [c[1] for c in cols]
        return min(xs), min(zs), max(xs), max(zs)

    def _chamber_pool(self, k, f):
        """A wading pool: one block deep on top of the floor, inside a one-block rim."""
        x0, z0, x1, z1 = self._chamber_extent(k)
        y = self.H * f + 1
        for x in range(x0 + 1, x1):
            for z in range(z0 + 1, z1):
                rim = x in (x0 + 1, x1 - 1) or z in (z0 + 1, z1 - 1)
                self.blocks[(x, y, z)] = "mossy_cobblestone" if rim else "water"

    def _chamber_garden(self, k, f):
        x0, z0, x1, z1 = self._chamber_extent(k)
        y = self.H * f + 1
        for x in range(x0, x1 + 1):
            for z in range(z0, z1 + 1):
                self.blocks[(x, y, z)] = "moss_carpet"
        for x, z in ((x0, z0), (x0, z1), (x1, z0), (x1, z1)):
            self.blocks[(x, y, z)] = self.rng.choice(["azalea", "flowering_azalea"])
        cx, cz = (x0 + x1) // 2, (z0 + z1) // 2
        self.blocks[(cx, y, cz)] = "flowering_azalea"

    def _chamber_lava(self, k, f):
        """Glass floor over a lava pit dug into the foundation (ground floor only)."""
        x0, z0, x1, z1 = self._chamber_extent(k)
        for x in range(x0 + 1, x1):
            for z in range(z0 + 1, z1):
                self.blocks[(x, 0, z)] = WINDOW
                self.blocks[(x, -1, z)] = "lava"

    def _car_3d(self, k, kind):
        x0, z0, x1, z1 = self._chamber_extent(k)
        y = self.H * next(iter(self.maze.chambers[k]))[2] + 1
        cx, cz = (x0 + x1) // 2, (z0 + z1) // 2
        color = CAR_COLORS[kind]
        for layer, rows in enumerate(CAR_3D):
            for i, row in enumerate(rows):
                for j, ch in enumerate(row):
                    if ch != ".":
                        part = color if ch == "B" else CAR_PARTS[ch]
                        self.blocks[(cx - 1 + j, y + layer, cz - 2 + i)] = part

    def _park_cars(self):
        """Side-view cars against a wall on straight two-cell stretches.

        Team-color cars go on stretches of the route right after a fork, so the
        right corridor shows one; rival cars go down wrong branches.
        """
        maze = self.maze
        route = maze.solution
        on = {c: i for i, c in enumerate(route)}
        busy = set()
        for clue in maze.clues:
            start = clue.toward
            nxt = (2 * start[0] - clue.fork[0], 2 * start[1] - clue.fork[1], start[2])
            if nxt not in maze.adj.get(start, ()):
                continue  # not a straight stretch
            correct = clue.correct
            if correct and not (start in on and nxt in on and on[nxt] == on[start] + 1):
                continue
            if not correct and (start in on or nxt in on):
                continue
            kind = mz.F1_TEAM if correct else self.rng.choice(mz.F1_RIVALS)
            if self._car_side(start, nxt, kind, busy):
                self.sculptures.append(Sculpture(kind, (start, nxt), correct))

    def _car_side(self, a, b, kind, busy):
        """Park a 7-long car along one side of cells a and b. Returns False if no side is free."""
        if a in self.maze.chamber_of or b in self.maze.chamber_of or {a, b} & busy:
            return False
        if any({c.fork, c.toward} == {a, b} for c in self.maze.clues):
            return False  # don't park on a clue strip
        d = (b[0] - a[0], b[1] - a[1])
        sides = [(d[1], d[0]), (-d[1], -d[0])]
        self.rng.shuffle(sides)
        holes = {(x, z, f + 1) for x, z, f in self.maze.ladder_side}
        for s in sides:
            # The lane must not cover a side opening or a ladder.
            blocked = any((c[0] + s[0], c[1] + s[1], c[2]) in self.maze.adj.get(c, ()) for c in (a, b))
            blocked |= any(c in self.maze.ladder_side or c in holes for c in (a, b))
            if blocked:
                continue
            lane = self._lane(a, b, s)
            y = self.H * a[2] + 1
            if any(self.blocks.get((x, y, z)) != "air" or self.blocks.get((x, y + 1, z)) != "air" for x, z in lane):
                continue
            color = CAR_COLORS[kind]
            for row, pattern in enumerate(CAR_SIDE):
                for (x, z), ch in zip(lane, pattern):
                    if ch != ".":
                        self.blocks[(x, y + row, z)] = color if ch == "B" else CAR_PARTS[ch]
            busy |= {a, b}
            return True
        return False

    def _lane(self, a, b, side):
        """The row of blocks along `side` of cells a and b and the doorway between, from a toward b."""
        cols = self.cell_blocks(a) + self.passage_blocks(a, b) + self.cell_blocks(b)
        axis = 0 if side[0] else 1
        edge = (min if side[axis] < 0 else max)(c[axis] for c in cols)
        lane = [c for c in cols if c[axis] == edge]
        d = (b[0] - a[0], b[1] - a[1])
        return sorted(lane, key=lambda c: c[0] * d[0] + c[1] * d[1])

    def _paint_murals(self):
        """Pixel-art panels on solid wall segments. Neutral scenery, both faces show."""
        maze, H = self.maze, self.H
        names = list(MURALS)
        for cell in sorted(maze.adj):
            for d in (mz.EAST, mz.SOUTH):
                nb = (cell[0] + d[0], cell[1] + d[1], cell[2])
                if nb not in maze.adj or maze.open_between(cell, nb) or self.rng.random() > 0.04:
                    continue
                art = MURALS[self.rng.choice(names)]
                y0 = H * cell[2] + 1
                for col, (x, z) in enumerate(self.passage_blocks(cell, nb)):
                    for row in range(H - 1):
                        self.blocks[(x, y0 + row, z)] = art(col, row)

    # --- Rooms layout -------------------------------------------------------------

    def ceiling(self, k):
        """The y of the slab over room k."""
        room = self.maze.rooms[k]
        return self.H * (room.floor + (2 if room.tall else 1))

    def room_cols(self, k):
        """(x, z) of every block a room opens up: its cells, scenery core, the strips between them and inner pillars."""
        if k not in self._room_cols:
            room = self.maze.rooms[k]
            inside = {c[:2] for c in room.cells | room.core}
            cols = set()
            for cx, cz in inside:
                cols.update(self.cell_blocks((cx, cz)))
                for d in (mz.EAST, mz.SOUTH):
                    n = (cx + d[0], cz + d[1])
                    if n in inside:
                        cols.update(self.passage_blocks((cx, cz), n))
                if all((cx + dx, cz + dz) in inside for dx in (0, 1) for dz in (0, 1)):
                    cols.add((self.P * (cx + 1), self.P * (cz + 1)))
            self._room_cols[k] = sorted(cols)
        return self._room_cols[k]

    def core_box(self, k):
        """The air a room's set piece fills, or None for a room without a core."""
        room = self.maze.rooms[k]
        if not room.core:
            return None
        cxs, czs = [c[0] for c in room.core], [c[1] for c in room.core]
        return Box(
            self.cell_x(min(cxs)),
            self.H * room.floor + 1,
            self.cell_x(min(czs)),
            self.cell_x(max(cxs)) + self.W - 1,
            self.ceiling(k) - 1,
            self.cell_x(max(czs)) + self.W - 1,
        )

    def prop_slots(self, k):
        """Pillar positions with four walkable cells of the room around them. A small prop fits in the 3x3 columns there."""
        room = self.maze.rooms[k]
        f = room.floor
        return sorted(
            (self.P * (cx + 1), self.P * (cz + 1))
            for cx, cz, _ in room.cells
            if all((cx + dx, cz + dz, f) in room.cells for dx in (0, 1) for dz in (0, 1))
        )

    def _open_rooms(self):
        """Air over every room's footprint, up to the ceiling (which removes the slab inside a tall hall)."""
        for k, room in enumerate(self.maze.rooms):
            for x, z in self.room_cols(k):
                for y in range(self.H * room.floor + 1, self.ceiling(k)):
                    self.blocks[(x, y, z)] = "air"

    def _floor_rooms(self):
        """Hot/cold floors: a whole room counts as on the route when the route crosses it."""
        maze = self.maze
        route = set(maze.solution)
        on_rooms = {maze.chamber_of[c] for c in route if c in maze.chamber_of}
        for k, room in enumerate(maze.rooms):
            self._floor(self.room_cols(k), room.floor, k in on_rooms)
        for cell in sorted(maze.adj):
            if cell not in maze.chamber_of:
                self._floor(self.cell_blocks(cell), cell[2], cell in route)
            for nb in sorted(maze.adj[cell]):
                if nb[2] == cell[2] and cell < nb and maze.chamber_of.get(cell, cell) != maze.chamber_of.get(nb, nb):
                    self._floor(self.passage_blocks(cell, nb), cell[2], cell in route and nb in route)

    def _style_rooms(self):
        """Give each room its own wall block, so rooms next to each other look different."""
        maze, b = self.maze, self.blocks
        styles = list(ROOM_STYLES)
        self.rng.shuffle(styles)
        beside = {k: set() for k in range(len(maze.rooms))}
        for cell, k in maze.chamber_of.items():
            for d in mz.HORIZONTAL:
                other = maze.chamber_of.get((cell[0] + d[0], cell[1] + d[1], cell[2]))
                if other is not None and other != k:
                    beside[k].add(other)
        for k in range(len(maze.rooms)):
            taken = {self.room_style[j] for j in beside[k] if j in self.room_style}
            options = [styles[(k + i) % len(styles)] for i in range(len(styles))]
            self.room_style[k] = next(s for s in options if s not in taken)
        # Smaller rooms first, so the larger room keeps a wall they share.
        for k in sorted(range(len(maze.rooms)), key=lambda k: (len(maze.rooms[k].cells), k)):
            room = maze.rooms[k]
            for cell in sorted(room.cells):
                for d in mz.HORIZONTAL:
                    nb = (cell[0] + d[0], cell[1] + d[1], cell[2])
                    if nb in room.cells or nb in room.core or nb in maze.adj[cell]:
                        continue
                    panel = self.passage_blocks(cell, nb)
                    if any(x in (0, self.n) or z in (0, self.n) for x, z in panel):
                        continue  # the outer shell stays as it is
                    for x, z in panel:
                        for y in range(self.H * room.floor + 1, self.ceiling(k)):
                            b[(x, y, z)] = self.room_style[k]

    # Set pieces. Each builder works in a local frame: u runs along the core's longer side,
    # v along its shorter, y up from the floor, and returns ((length, width), {(u, v, y): block}).

    def _piece_car(self, scale, team, **_):
        rows = len(CAR_3D[0])
        out = {}
        for layer, plane in enumerate(CAR_3D):
            for i, row in enumerate(plane):
                for j, ch in enumerate(row):
                    if ch == ".":
                        continue
                    block = CAR_COLORS[team] if ch == "B" else CAR_PARTS[ch]
                    for du in range(scale):
                        for dv in range(scale):
                            for dy in range(scale):
                                out[(i * scale + du, j * scale + dv, layer * scale + dy)] = block
        return (rows * scale, len(CAR_3D[0][0]) * scale), out

    def _piece_pit_lane(self, Lc, Sc, teams, **_):
        n = min(5, (Lc - 1) // 4)
        out = {}
        for g in range(n + 1):
            for v in range(4):
                for y in range(3):
                    out[(4 * g, v, y)] = "gray_concrete"
        for g in range(n):
            color = CAR_COLORS[teams[g % len(teams)]]
            for u in range(4 * g + 1, 4 * g + 4):
                for y in range(3):
                    out[(u, 0, y)] = color
                for v in range(4):
                    out[(u, v, 3)] = color
            for y in range(2):
                out[(4 * g + 2, 1, y)] = "black_concrete"
        for u in range(4 * n + 1):
            out[(u, Sc - 1, 0)] = "white_concrete"
        return (4 * n + 1, Sc), out

    def _piece_podium(self, Sc, head, **_):
        heights = (2, 3, 1) if head >= 6 else (1, 2, 1)
        out = {}
        for step, h in enumerate(heights):
            for u in range(3 * step, 3 * step + 3):
                for v in range(3):
                    for y in range(h):
                        out[(u, v, y)] = "white_concrete"
            out[(3 * step + 1, 1, h)] = "gold_block"
        if head >= 6:
            out[(4, 1, 4)] = "gold_block"
        rows = min(4, Sc - 5, head - 1)
        for r in range(rows):
            for u in range(9):
                for y in range(r + 1):
                    out[(u, Sc - rows + r, y)] = "polished_andesite"
        flag = MURALS["checkered flag"]
        for pole, panel in ((0, (0, 1)), (8, (7, 8))):
            for y in range(2):
                out[(pole, 3, y)] = "iron_bars"
            for col, u in enumerate(panel):
                for row in range(2):
                    out[(u, 3, 2 + row)] = flag(col, row)
        return (9, Sc), out

    def _piece_helmet(self, team, Lc, Sc, head, **_):
        if head >= 9 and Lc >= 13 and Sc >= 7:
            return self._piece_giant_helmet(team)
        out = {}
        for u in range(5):
            for v in range(5):
                out[(u, v, 0)] = "smooth_stone"
        for i in range(5):
            for j in range(5):
                for k in range(5):
                    if (i - 2) ** 2 + (j - 2) ** 2 + (k - 2) ** 2 <= 6:
                        visor = j == 0 and k in (2, 3) and i in (1, 2, 3)
                        out[(i, j, 1 + k)] = "black_concrete" if visor else CAR_COLORS[team]
        for u in range(7, 10):
            for v in range(1, 4):
                out[(u, v, 0)] = "smooth_stone"
        for u in (7, 9):
            for y in (1, 2):
                out[(u, 2, y)] = CAR_COLORS[team]
        for u in range(7, 10):
            for y in (3, 4):
                out[(u, 2, y)] = "white_concrete" if u == 8 else CAR_COLORS[team]
        out[(6, 2, 4)] = out[(10, 2, 4)] = CAR_COLORS[team]
        out[(8, 2, 5)] = "yellow_concrete"
        return (11, 5), out

    def _piece_model(self, model, team):
        out = {}
        for y, layer in enumerate(model):
            for u, row in enumerate(layer):
                for v, ch in enumerate(row):
                    if ch != ".":
                        out[(u, v, y)] = CAR_COLORS[team] if ch == "B" else MODEL_PARTS[ch]
        return (len(model[0]), len(model[0][0])), out

    def _piece_giant_helmet(self, team):
        """A 7-block helmet on a plinth beside a race suit on a stand, for two-story halls."""
        color = CAR_COLORS[team]
        out = {(u, v, 0): "smooth_stone" for u in range(7) for v in range(7)}
        shell = {(i, j, k) for i in range(7) for j in range(7) for k in range(7) if (i - 3) ** 2 + (j - 3) ** 2 + (k - 3) ** 2 <= 12}
        front = {(i, k): min(j for i2, j, k2 in shell if (i2, k2) == (i, k)) for i, _, k in shell}
        for i, j, k in shell:
            if j == front[(i, k)] and k in (3, 4) and 1 <= i <= 5:
                block = "black_concrete"  # visor
            elif i == 3 and k >= 4:
                block = "white_concrete"  # stripe over the top
            else:
                block = color
            out[(i, j, 1 + k)] = block
        u0, mid = 8, 3
        for u in range(u0, u0 + 5):
            for v in (mid - 1, mid, mid + 1):
                out[(u, v, 0)] = "smooth_stone"
        for y in range(1, 4):  # legs
            out[(u0 + 1, mid, y)] = out[(u0 + 3, mid, y)] = color
        for y in range(4, 7):  # body, with a white zip, and arms down the sides
            for u in range(u0, u0 + 5):
                out[(u, mid, y)] = "white_concrete" if u == u0 + 2 else color
        out[(u0 + 2, mid, 7)] = "yellow_concrete"  # collar
        return (u0 + 5, 7), out

    def _piece_giant_car(self, team, **_):
        return self._piece_model(GIANT_CAR, team)

    def _piece_big_car(self, team, **_):
        return self._piece_model(BIG_CAR, team)

    def _piece_standard_car(self, team, **_):
        return self._piece_car(1, team)

    def _piece_tire_stacks(self, **_):
        out = {}
        for (u, v), h in {(0, 0): 3, (1, 0): 2, (0, 1): 2, (1, 1): 1}.items():
            for y in range(h):
                out[(u, v, y)] = "black_concrete"
        return (3, 3), out

    def _piece_trophy(self, **_):
        out = {(u, v, 0): "quartz_block" for u in range(3) for v in range(3)}
        out[(1, 1, 1)] = "quartz_block"
        out[(1, 1, 2)] = "gold_block"
        return (3, 3), out

    def _piece_pool(self, Lc, Sc, **_):
        """A wading pool one block deep inside a one-block rim, like the corridor layout's chambers."""
        out = {}
        for u in range(1, Lc - 1):
            for v in range(1, Sc - 1):
                rim = u in (1, Lc - 2) or v in (1, Sc - 2)
                out[(u, v, 0)] = "mossy_cobblestone" if rim else "water"
        return (Lc, Sc), out

    def _piece_garden(self, Lc, Sc, rng, **_):
        out = {(u, v, 0): "moss_carpet" for u in range(Lc) for v in range(Sc)}
        for u, v in ((0, 0), (0, Sc - 1), (Lc - 1, 0), (Lc - 1, Sc - 1)):
            out[(u, v, 0)] = rng.choice(["azalea", "flowering_azalea"])
        out[(Lc // 2, Sc // 2, 0)] = "flowering_azalea"
        return (Lc, Sc), out

    def _piece_lava(self, Lc, Sc, **_):
        """Glass floor over a lava pit dug into the foundation (ground floor only)."""
        out = {}
        for u in range(1, Lc - 1):
            for v in range(1, Sc - 1):
                out[(u, v, -1)] = WINDOW
                out[(u, v, -2)] = "lava"
        return (Lc, Sc), out

    # name -> (fits(long side, short side, headroom, floor), builder). Sizes are in blocks.
    SET_PIECES = {
        "giant car": (lambda L, S, h, f: L >= 15 and S >= 7 and h >= 4, "_piece_giant_car"),
        "big car": (lambda L, S, h, f: L >= 11 and S >= 7 and h >= 3, "_piece_big_car"),
        "pit lane": (lambda L, S, h, f: L >= 9 and S >= 7, "_piece_pit_lane"),
        "podium": (lambda L, S, h, f: L >= 9 and S >= 7, "_piece_podium"),
        "helmet": (lambda L, S, h, f: L >= 11 and S >= 5 and h >= 7, "_piece_helmet"),
        "car": (lambda L, S, h, f: L >= 5 and S >= 3, "_piece_standard_car"),
        "tire stacks": (lambda L, S, h, f: True, "_piece_tire_stacks"),
        "trophy": (lambda L, S, h, f: True, "_piece_trophy"),
        "pool": (lambda L, S, h, f: L >= 5 and S >= 5, "_piece_pool"),
        "garden": (lambda L, S, h, f: True, "_piece_garden"),
        "lava": (lambda L, S, h, f: L >= 5 and S >= 5 and f == 0, "_piece_lava"),
    }
    HALL_PIECES = ("giant car", "big car", "pit lane", "podium", "helmet")
    MEDIUM_PIECES = ("car", "tire stacks", "trophy", "pool", "garden", "lava")
    PLAIN_PIECES = ("pool", "garden", "lava")

    def _furnish_rooms(self, scenery, theme):
        """Set pieces in the cores of halls and some rooms, and small props in a few others."""
        if not (scenery and self.W == 3):
            return
        maze = self.maze
        on_route = {maze.chamber_of[c] for c in maze.solution if c in maze.chamber_of}
        used = Counter()
        for k, room in enumerate(maze.rooms):
            # Ferrari red marks the way, so only rooms the route passes through may use it.
            teams = [t for t in CAR_COLORS if k in on_route or t != mz.F1_TEAM]
            if room.core:
                box = self.core_box(k)
                nx, nz = box.x2 - box.x1 + 1, box.z2 - box.z1 + 1
                along_x = nx >= nz
                Lc, Sc = (nx, nz) if along_x else (nz, nx)
                head = box.y2 - box.y1 + 1
                if theme == "f1":
                    names = self.HALL_PIECES if room.kind == "hall" else self.MEDIUM_PIECES
                else:
                    names = self.PLAIN_PIECES
                names = [n for n in names if self.SET_PIECES[n][0](Lc, Sc, head, room.floor)]
                if not names:
                    continue
                name = min(names, key=lambda n: (used[n], self.rng.random()))
                used[name] += 1
                team = self.rng.choice(teams)
                dims, local = getattr(self, self.SET_PIECES[name][1])(
                    Lc=Lc, Sc=Sc, head=head, team=team, teams=self._shuffled(teams), rng=self.rng
                )
                flip = self.rng.random() < 0.5
                ou, ov = (Lc - dims[0]) // 2, (Sc - dims[1]) // 2
                placed = {}
                for (u, v, y), block in local.items():
                    u2 = Lc - 1 - (u + ou) if flip else u + ou
                    a, c = (box.x1 + u2, box.z1 + v + ov) if along_x else (box.x1 + v + ov, box.z1 + u2)
                    placed[(a, box.y1 + y, c)] = block
                self._place_prop(name, k, placed, force=name == "lava")
                self.chamber_kinds[k] = name
                self._light_over(k, box)
            elif theme == "f1" and self.rng.random() < PROP_LIGHT_RATE:
                slots = self.prop_slots(k)
                if not slots:
                    continue
                px, pz = self.rng.choice(slots)
                name = self.rng.choice(["tire stacks", "trophy"])
                _, local = getattr(self, self.SET_PIECES[name][1])()
                y0 = self.H * room.floor + 1
                self._place_prop(name, k, {(px - 1 + u, y0 + y, pz - 1 + v): blk for (u, v, y), blk in local.items()})
                self.chamber_kinds[k] = name

    def _shuffled(self, teams):
        teams = list(teams)
        self.rng.shuffle(teams)
        return teams

    def _place_prop(self, kind, k, blocks, force=False):
        """Write a prop's blocks where there's air (or an invisible light); record what actually went in."""
        placed = {}
        for p, block in blocks.items():
            if force or self.blocks.get(p) == "air" or self.blocks.get(p) in (CORRIDOR_LIGHT, CLUE_LIGHT):
                self.blocks[p] = block
                placed[p] = block
        self.props.append(Prop(kind, k, placed))

    def _light_over(self, k, box):
        """One invisible light under the ceiling near the middle of a core, so the piece can be seen."""
        y = self.ceiling(k) - 1
        cx, cz = (box.x1 + box.x2) / 2, (box.z1 + box.z2) / 2
        spots = [(x, z) for x, z in self.room_cols(k) if self.blocks.get((x, y, z)) == "air"]
        if spots:
            x, z = min(spots, key=lambda p: ((p[0] - cx) ** 2 + (p[1] - cz) ** 2, p))
            self.blocks[(x, y, z)] = CORRIDOR_LIGHT

    def _prop_area(self, prop):
        """(columns, lowest y, highest y) a prop may use."""
        k = prop.room
        room = self.maze.rooms[k]
        lo, hi = self.H * room.floor + 1, self.ceiling(k) - 1
        if room.core:
            box = self.core_box(k)
            cols = {(x, z) for x in range(box.x1, box.x2 + 1) for z in range(box.z1, box.z2 + 1)}
            if prop.kind == "lava":
                lo -= 2
        else:
            cols = {(px + dx, pz + dz) for px, pz in self.prop_slots(k) for dx in (-1, 0, 1) for dz in (-1, 0, 1)}
        return cols, lo, hi

    def prop_problems(self):
        out = []
        in_the_way = set(self.ladder_backs) | set(self.ladder_backs.values()) | self.door_blocks
        for clue, (x, y, z) in self.markers:
            in_the_way |= {(sx, y, sz) for sx, sz in self.passage_blocks(clue.fork, clue.toward)}
            in_the_way |= {(x, y + 1, z), (x, y + 2, z)}
        for prop in self.props:
            cols, lo, hi = self._prop_area(prop)
            if any((x, z) not in cols or not lo <= y <= hi for (x, y, z) in prop.blocks):
                out.append(f"prop {prop.kind!r} in room {prop.room} sticks out of its scenery area")
            if any(p in in_the_way for p in prop.blocks):
                out.append(f"prop {prop.kind!r} in room {prop.room} is on a ladder, clue or doorway")
        return out

    def _hang_doors(self, count):
        """Wooden doors on some dead-end rooms and, a third as many, on doorways along the route."""
        if not count or self.W != 3:
            return
        maze = self.maze
        marked = {frozenset((c.fork, c.toward)) for c in maze.clues}
        route = maze.solution

        def plain(a, b):
            return a[2] == b[2] and frozenset((a, b)) not in marked

        along = []  # route doorways in order
        for a, b in zip(route, route[1:]):
            if maze.chamber_of.get(a, a) != maze.chamber_of.get(b, b) and plain(a, b):
                along.append((a, b))
        dead_ends = {}
        for k, room in enumerate(maze.rooms):
            if room.kind in ("small", "medium"):
                leaving = mz.place_exits(maze, k)
                if len(leaving) == 1 and plain(*leaving[0]):
                    dead_ends[k] = leaving[0]

        on_route = min(len(along), count // 3)
        picks = [along[int((j + 0.5) * len(along) / on_route)] for j in range(on_route)]
        rooms = self.rng.sample(sorted(dead_ends), min(count - on_route, len(dead_ends)))
        picks += [dead_ends[k] for k in rooms]
        for a, b in picks:
            self._door(a, b)

    def _door(self, a, b):
        """A wooden door in the middle of the doorway between a and b, with solid blocks either side."""
        b_ = self.blocks
        side = self.room_style.get(self.maze.chamber_of.get(a, self.maze.chamber_of.get(b)))
        along_x = a[0] != b[0]
        facing = 0 if along_x else 1
        strip = sorted(self.passage_blocks(a, b))
        y0 = self.H * a[2] + 1
        post = side or self._pick(self.palette(a[2]).walls)
        for i, (x, z) in enumerate(strip):
            for y in range(y0, self.H * a[2] + self.H):
                b_[(x, y, z)] = post
            self.door_blocks |= {(x, y, z) for y in range(y0, self.H * a[2] + self.H)}
        x, z = strip[len(strip) // 2]
        state = f'wooden_door ["direction"={facing},"door_hinge_bit"=false,"open_bit"=false,"upper_block_bit"='
        b_[(x, y0, z)] = state + "false]"
        b_[(x, y0 + 1, z)] = state + "true]"
        self.doors.append((a, b))

    # --- Checkpoints and the treasure room ------------------------------------

    def _place_checkpoints(self, count):
        """Evenly spaced along the route (20/40/60/80% for four), so they mark real progress.

        Each lands on the first route cell at or after its spot that has solid
        floor and no ladder, so respawning there is safe.
        """
        maze, route = self.maze, self.maze.solution
        holes = {(x, z, f + 1) for x, z, f in maze.ladder_side}
        taken = set()
        for k in range(1, count + 1):
            for cell in route[round(len(route) * k / (count + 1)) : -1]:
                if (
                    cell not in holes
                    and cell not in maze.ladder_side
                    and cell not in taken
                    and cell not in maze.chamber_of
                    and self.standable(self.feet(cell))
                ):
                    taken.add(cell)
                    self.checkpoints.append((k, self.feet(cell), cell))
                    break

    def _build_room(self, treasure, theme_room):
        b, r, inside = self.blocks, self.room_box, self.room_inside
        theme = self.maze.spec.theme if theme_room else "none"
        for x in range(r.x1, r.x2 + 1):
            for z in range(r.z1, r.z2 + 1):
                for y in range(r.y1, r.y2 + 1):
                    if (x, y, z) in self.maze_box:
                        continue  # the maze's own north wall closes the room
                    if (x, y, z) in inside:
                        b[(x, y, z)] = "air"
                    elif y == r.y2:
                        b[(x, y, z)] = ROOM_LAMP
                    elif y == r.y1:
                        b[(x, y, z)] = _room_floor(theme, x, z)
                    else:
                        b[(x, y, z)] = ROOM_WALL
        x, y, z = self.home_pad
        b[(x, y - 1, z)] = HOME_PAD
        if treasure:
            b[self.chest] = "chest"

    # --- Queries ------------------------------------------------------------

    def block(self, p):
        if p in self.blocks:
            return self.blocks[p]
        if p in self.footprint:
            return FOUNDATION if p[1] <= 0 else "air"
        return None  # untouched terrain

    def passable(self, p):
        blk = self.block(p)
        return blk is not None and is_passable(blk)

    def standable(self, p):
        """A player's feet can be here: two passable blocks, and not falling."""
        if not (self.passable(p) and self.passable((p[0], p[1] + 1, p[2]))):
            return False
        here, below = self.block(p), self.block((p[0], p[1] - 1, p[2]))
        return here.startswith("ladder") or (below is not None and not is_passable(below))

    def _settle(self, p, max_fall=3):
        """Where a player ends up after stepping to p, or None if it hurts or leaves the site."""
        x, y, z = p
        for drop in range(max_fall + 1):
            q = (x, y - drop, z)
            if not (self.passable(q) and self.passable((x, q[1] + 1, z))):
                return None
            if self.standable(q):
                return q
        return None

    def moves(self, p):
        x, y, z = p
        on_ladder = self.block(p).startswith("ladder")
        out = []
        for dx, dz in mz.HORIZONTAL:
            q = (x + dx, y, z + dz)
            if self.passable(q) and self.passable((q[0], y + 1, q[2])):
                landed = self._settle(q)
                if landed:
                    out.append(landed)
            elif self.block(q) and not is_passable(self.block(q)):
                # Jump up one block if there's headroom above both spots.
                up = (q[0], y + 1, q[2])
                if self.passable((x, y + 2, z)) and self.standable(up):
                    out.append(up)
        if on_ladder:
            above, below = (x, y + 1, z), (x, y - 1, z)
            if self.standable(above):
                out.append(above)
            if self.passable(below):
                landed = self._settle(below)
                if landed:
                    out.append(landed)
        return out

    def reachable(self, start):
        seen = {start}
        queue = deque([start])
        while queue:
            p = queue.popleft()
            for q in self.moves(p):
                if q not in seen:
                    seen.add(q)
                    queue.append(q)
        return seen

    def region(self, p):
        """Which maze cells a reachable block belongs to (two for doorways, both ends for ladder holes)."""
        x, y, z = p
        box = self.maze_box
        if not (box.x1 <= x <= box.x2 and box.z1 <= z <= box.z2) or y < 1 or y > self.top:
            return {"outside"}
        if self.atrium_box and p in self.atrium_box:
            return {"atrium"}
        if y % self.H == 0:
            floors = (y // self.H - 1, y // self.H)
        else:
            floors = ((y - 1) // self.H,)

        def lines(v):
            if v % self.P == 0:
                return (v // self.P - 1, v // self.P)
            return ((v - 1) // self.P,)

        out = {self.maze.hollow.get(c, c) for c in ((cx, cz, f) for cx in lines(x) for cz in lines(z) for f in floors)}
        return {c for c in out if c in self.maze.adj} or {"wall"}

    def linked(self, a, b):
        if a == b:
            return True
        if "outside" in (a, b):
            other = b if a == "outside" else a
            return other in (self.maze.entrance, self.maze.exit)
        if not (isinstance(a, tuple) and isinstance(b, tuple)):
            return False
        return self.maze.open_between(a, b) or (a[:2] == b[:2] and b in self.maze.adj[a])

    def shortcuts(self, seen):
        """Places a player can cross between cells the maze doesn't connect."""
        out = []
        for p in seen:
            rp = self.region(p)
            if "atrium" in rp or "wall" in rp:
                out.append(f"players can get into a solid area at {p}")
                continue
            # A doorway or ladder hole is only legal if every cell it touches is connected.
            cells = [c for c in rp if c != "outside"]
            if any(not self.linked(a, b) for a in cells for b in cells):
                out.append(f"opening between unconnected cells at {p}")
            for q in self.moves(p):
                rq = self.region(q)
                if not any(self.linked(a, b) for a in rp for b in rq):
                    out.append(f"move from {p} to {q} skips through a wall")
        return out

    def fluid_leaks(self):
        """Water or lava that could flow out of its pool. The atrium is checked as a sealed box."""
        out = []
        for p, blk in self.blocks.items():
            if blk not in FLUIDS or (self.atrium_box and p in self.atrium_box):
                continue
            x, y, z = p
            for q in ((x + 1, y, z), (x - 1, y, z), (x, y, z + 1), (x, y, z - 1), (x, y - 1, z)):
                nb = self.block(q)
                if nb is None or (is_passable(nb) and nb != blk):
                    out.append(f"{blk} at {p} can flow into {q}")
        if self.atrium_box:
            a = self.atrium_box
            for x in range(a.x1 - 1, a.x2 + 2):
                for z in range(a.z1 - 1, a.z2 + 2):
                    for y in range(a.y1 - 1, a.y2 + 2):
                        if (x, y, z) not in a and self.passable((x, y, z)):
                            out.append(f"the atrium is open at {(x, y, z)}")
        return out

    def sculpture_problems(self):
        route = self.maze.solution
        on = {c: i for i, c in enumerate(route)}
        out = []
        for s in self.sculptures:
            if s.correct and not all(c in on for c in s.cells) and not any(c in on for c in s.cells):
                out.append(f"team car at {s.cells} isn't on the route")
            if s.correct and len(s.cells) == 2 and on.get(s.cells[1], -9) != on.get(s.cells[0], -9) + 1:
                out.append(f"team car at {s.cells} isn't on the route going forward")
            if not s.correct and any(c in on for c in s.cells):
                out.append(f"rival car at {s.cells} is on the route")
        return out

    def problems(self):
        """Walk the built blocks like a player would and report anything broken."""
        out = []
        if not self.standable(self.spawn):
            return ["spawn point isn't a place a player can stand"]
        seen = self.reachable(self.spawn)
        if not any(p in self.room_inside for p in seen):
            out.append("no walkable route from spawn to the finish room")
        cells_seen = set()
        for p in seen:
            cells_seen |= self.region(p)
        missing = [c for c in self.maze.adj if c not in cells_seen]
        if missing:
            out.append(f"{len(missing)} maze cells can't be walked to, e.g. {missing[:3]}")
        for k, p, _ in self.checkpoints:
            if p not in seen:
                out.append(f"checkpoint {k} can't be reached")
        if self.home_pad not in seen:
            out.append("home pad can't be reached")
        for clue, (x, y, z) in self.markers:
            strip = self.passage_blocks(clue.fork, clue.toward)
            if self.maze.rooms and (x, y + 1, z) not in seen:
                out.append(f"clue at {clue.fork} can't be reached")
            if not is_passable(self.block((x, y + 1, z))):
                out.append(f"clue at {clue.fork} is buried")
            if y > 0 and any(is_passable(self.block((sx, y - 1, sz))) for sx, sz in strip):
                out.append(f"clue at {clue.fork} shows through the ceiling below")
        if self.spawn in self.zone:
            out.append("spawn point is inside the Adventure zone")
        box = self.maze_box
        if any(box.x1 <= p[0] <= box.x2 and box.z1 <= p[2] <= box.z2 and p[1] > self.top for p in seen):
            out.append("players can get onto the maze roof from the ground")
        for pos, back in self.ladder_backs.items():
            held = self.block(back)
            if self.block(pos).startswith("ladder") and (held is None or is_passable(held) or held in CANT_HOLD_LADDER):
                out.append(f"ladder at {pos} has nothing solid to hang on ({held})")
                break
        out += self.shortcuts(seen)[:5]
        out += self.fluid_leaks()[:5]
        out += self.sculpture_problems()
        out += self.prop_problems()
        return out


def _room_floor(theme, x, z):
    if theme == "f1":
        return "black_concrete" if (x + z) % 2 else "white_concrete"
    if theme == "belts":
        return "black_wool" if (x + z) % 2 else "red_wool"
    if theme == "ores":
        return "diamond_block"
    if theme == "word":
        return "bookshelf"
    return "gold_block"
