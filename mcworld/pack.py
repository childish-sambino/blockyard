"""Render a Site into a behavior pack: build functions plus the gameplay that runs every tick.

Everything here is Bedrock commands. Coordinates in the Site are relative; the
pack adds the world origin so the maze lands where the server measured the ground.
"""

import json
import textwrap
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import layout as L
from .config import PETS

FILL_LIMIT = 32768
BUILD_PART_SIZE = 1500  # commands per build function, to keep each tick short

THEME_WORDS = {
    "belts": ("Promoted!", "Earn your black belt"),
    "f1": ("Pit stop!", "Take the checkered flag"),
    "ores": ("Level up!", "Mine your way to netherite"),
    "word": ("Checkpoint!", "Spell the secret word"),
    "none": ("Checkpoint!", "Find the treasure room"),
}
SCRIPT_API = "2.0.0"  # @minecraft/server; this server accepts 2.0.0 through 2.8.0
BOARD = "mz_board"  # best times, kept under player names so they show while offline
BOARD_TITLE = "Fastest escapes"

# Floating text: an entity whose name always shows and whose model has nothing in it.
# Invisible vanilla entities hide their names, and visible ones only show a name when
# looked at directly.
FLOATING_TEXT_ID = "mz:floating_text"
FLOATING_TEXT = {
    "format_version": "1.21.0",
    "minecraft:entity": {
        "description": {"identifier": FLOATING_TEXT_ID, "is_spawnable": False, "is_summonable": True},
        "components": {
            "minecraft:nameable": {"always_show": True, "allow_name_tag_renaming": False},
            "minecraft:collision_box": {"width": 0.01, "height": 0.01},
            "minecraft:physics": {"has_gravity": False, "has_collision": False},
            "minecraft:pushable": {"is_pushable": False, "is_pushable_by_piston": False},
            "minecraft:damage_sensor": {"triggers": {"cause": "all", "deals_damage": "no"}},
            "minecraft:health": {"value": 1, "max": 1},
            "minecraft:type_family": {"family": ["inanimate", "mz_text"]},
        },
    },
}
COASTER_SEAT_ID = "mz:coaster_seat"


def coaster_seat():
    """The invisible seat a roller coaster carries its rider in. It doesn't limit where the rider looks:
    a seat's turning never reaches the rider's screen, so a limit would stay pointed wherever the seat
    first faced."""
    return {
        "format_version": "1.21.0",
        "minecraft:entity": {
            "description": {"identifier": COASTER_SEAT_ID, "is_spawnable": False, "is_summonable": True},
            "components": {
                "minecraft:rideable": {"seat_count": 1, "family_types": ["player"], "interact_text": "",
                                       "seats": [{"position": [0, 0, 0]}]},
                "minecraft:collision_box": {"width": 0.01, "height": 0.01},
                "minecraft:physics": {"has_gravity": False, "has_collision": False},
                "minecraft:pushable": {"is_pushable": False, "is_pushable_by_piston": False},
                "minecraft:damage_sensor": {"triggers": {"cause": "all", "deals_damage": "no"}},
                "minecraft:health": {"value": 1, "max": 1},
                "minecraft:type_family": {"family": ["inanimate", "mz_seat"]},
            },
        },
    }


FLOATING_TEXT_CLIENT = {
    "format_version": "1.10.0",
    "minecraft:client_entity": {
        "description": {
            "identifier": FLOATING_TEXT_ID,
            "materials": {"default": "entity_alphatest"},
            "textures": {"default": "textures/entity/steve"},
            "geometry": {"default": "geometry.mz_empty"},
            "render_controllers": ["controller.render.default"],
        }
    },
}
EMPTY_GEOMETRY = {
    "format_version": "1.12.0",
    "minecraft:geometry": [
        {
            "description": {
                "identifier": "geometry.mz_empty",
                "texture_width": 16,
                "texture_height": 16,
                "visible_bounds_width": 2,
                "visible_bounds_height": 2,
                "visible_bounds_offset": [0, 1, 0],
            },
            "bones": [{"name": "root", "pivot": [0, 0, 0]}],
        }
    ],
}
LOOT = [("diamond", 8), ("golden_apple", 3), ("cake", 1), ("totem_of_undying", 1), ("firework_rocket", 16)]

# The intro story for each theme, one (title, subtitle) per beat. Titles show
# big on screen, so they stay short.
STORIES = {
    "belts": [
        ("The Black Belt was stolen!", "The Shadow Sensei hid it at the top of this maze"),
        ("Climb the ranks", "Look for glowing belt colors on the floor, white to black"),
        ("Never skip a rank", "The wrong colors lead to dead ends"),
        ("Win it back!", "Step through the doorway to start the clock"),
    ],
    "f1": [
        ("The trophy is missing!", "It's locked in a garage at the top of the Labyrinth Circuit"),
        ("Follow Ferrari red", "Glowing red tiles on the floor mark the racing line"),
        ("Rival colors are traps", "Orange, teal, blue and green lead into the gravel"),
        ("Lights out and away we go!", "Step through the doorway to start the clock"),
    ],
    "ores": [
        ("The netherite is lost!", "A miner hid it at the top of this maze"),
        ("Follow the tool tiers", "Look down! Wood, stone, iron, gold, diamond, netherite"),
        ("Never skip a tier", "The wrong ores lead to dead ends"),
        ("Go get it!", "Step through the doorway to start the clock"),
    ],
    "word": [
        ("The vault is locked!", "Only a secret word can open it"),
        ("Find the bookshelves", "Glowing bookshelves in the floor give you letters"),
        ("Some letters lie", "If a letter doesn't fit, turn back"),
        ("Crack the code!", "Step through the doorway to start the clock"),
    ],
    "none": [
        ("Something is hidden...", "A treasure room waits at the top of this maze"),
        ("Find the way up", "Ladders lead between the floors"),
        ("Don't get lost", "Listen closely in the dark"),
        ("Good luck!", "Step through the doorway to start the clock"),
    ],
}
HOLD_TICKS = 40  # how long to hold the compass or clock before it works
# Locked in the inventory (can't be dropped) and kept on death.
LOCKED = '{"minecraft:item_lock":{"mode":"lock_in_inventory"},"minecraft:keep_on_death":{}}'
STUCK_BEAT = ("Stuck?", "Hold the compass to go back to your checkpoint, or the clock to start over")
CRUMB_BEAT = ("Leave a trail", "Hold the seeds and walk to drop breadcrumbs in your own color")
CRUMB_ITEM = "wheat_seeds"
# One trail color per player. None of these are used by any clue theme.
CRUMB_COLORS = ["pink", "magenta", "light_blue", "lime", "light_gray", "gray"]
CRUMB_TTL = 30 * 60  # seconds before a breadcrumb disappears on its own

BEAT_GAP = 10  # ticks of blank screen between story beats


def beat_ticks(title, subtitle, pace):
    """How long a story beat stays up: two seconds plus `pace` seconds per word."""
    words = len(f"{title} {subtitle}".split())
    return int(20 * (2 + pace * words))

# On-screen text is wrapped to these widths so it fits a TV. Titles use a much
# bigger font than subtitles.
TITLE_WIDTH = 16
SUBTITLE_WIDTH = 30


def show(kind, text, color="", target="@s", score_parts=None):
    """A titleraw command for a title, subtitle or actionbar, wrapped to fit the screen."""
    width = TITLE_WIDTH if kind == "title" else SUBTITLE_WIDTH
    lines = textwrap.wrap(text, width) or [""]
    parts = [{"text": color + "\n".join(lines)}] + (score_parts or [])
    return f"titleraw {target} {kind} " + json.dumps({"rawtext": parts}, ensure_ascii=False)


def time_parts():
    return [
        {"score": {"name": "@s", "objective": "mz_min"}},
        {"text": "m "},
        {"score": {"name": "@s", "objective": "mz_sec"}},
        {"text": "s"},
    ]


def seen_tag(seed):
    """Tag for players who've arrived at this maze. Keyed to the maze, so a new one replays the intro."""
    return f"mz_seen_{seed % 100000}"


def story_beats(theme, story=(), pet="", pet_name="", rescue_items=False, breadcrumbs=False):
    if story:
        return [tuple(part.strip() for part in line.split("|", 1)) for line in story]
    beats = list(STORIES[theme])
    if breadcrumbs:
        beats.insert(-1, CRUMB_BEAT)
    if rescue_items:
        beats.insert(-1, STUCK_BEAT)
    if pet:
        beats.insert(1, (f"{pet_name} is trapped inside!", f"Rescue the {PETS[pet][0]} from the treasure room"))
    return beats


def story_preview(theme, pet="", pet_name=""):
    return "\nIntro story:\n" + "\n".join(f"  {t} | {sub}" for t, sub in story_beats(theme, (), pet, pet_name))


@dataclass
class Options:
    """Gameplay switches, straight from the world config."""

    outside_mode: str = "creative"
    timer: bool = True
    checkpoints: bool = True
    treasure: bool = True
    mobs: bool = True
    hot_cold: str = "subtle"  # off | subtle | strong
    hint_delay: int = 15  # seconds off the route before subtle cues start
    lost_visuals: bool = True
    flair: bool = True
    intro: bool = True
    reading_pace: float = 0.5
    rescue_items: bool = True
    breadcrumbs: bool = True
    story: list = field(default_factory=list)
    pet: str = ""
    pet_name: str = ""


def fill_runs(blocks, at):
    """Merge single blocks into fill commands: runs along x, then stacked runs along y.

    `at` turns a position into the command's "x y z" text.
    """
    rows = {}
    for (x, y, z), b in blocks.items():
        rows.setdefault((y, z, b), []).append(x)
    runs = {}
    for (y, z, b), xs in rows.items():
        xs.sort()
        start = prev = xs[0]
        for x in xs[1:] + [None]:
            if x is not None and x == prev + 1:
                prev = x
                continue
            runs.setdefault((start, prev, z, b), []).append(y)
            if x is not None:
                start = prev = x
    out = []
    for (x1, x2, z, b), ys in sorted(runs.items(), key=lambda r: (r[0][2], r[0][0])):
        ys.sort()
        start = prev = ys[0]
        for y in ys[1:] + [None]:
            if y is not None and y == prev + 1:
                prev = y
                continue
            out.append(f"fill {at((x1, start, z))} {at((x2, prev, z))} {b}")
            if y is not None:
                start = prev = y
    return out


def tracker_files(name, plots=(), admins=(), grow=None, ride=None):
    """A pack with only the world script, for worlds without a maze: it reports activity to the dashboard
    keeps each plot's blocks for its owner (and the admins), and runs the world's roller coaster."""
    ns = uuid.uuid5(uuid.NAMESPACE_URL, f"mcworld/{name}/tracker")
    manifest = {
        "format_version": 2,
        "header": {"name": f"Activity: {name}", "description": "Generated by Blockyard", "uuid": str(ns),
                   "version": [1, 0, 0], "min_engine_version": [1, 21, 0]},
        "modules": [{"type": "script", "language": "javascript", "entry": "scripts/main.js",
                     "uuid": str(uuid.uuid5(ns, "script")), "version": [1, 0, 0]}],
        "dependencies": [{"module_name": "@minecraft/server", "version": SCRIPT_API}],
    }
    template = (Path(__file__).parent / "main.js").read_text()
    config = {"objective": None, "board": None, "plots": list(plots), "admins": list(admins), "grow": grow, "ride": ride}
    files = {"manifest.json": json.dumps(manifest, indent=2), "scripts/main.js": template.replace("__CONFIG__", json.dumps(config))}
    if ride:
        files["entities/coaster_seat.json"] = json.dumps(coaster_seat(), indent=2)
    return files, {"pack_id": str(ns), "version": [1, 0, 0]}


class Pack:
    def __init__(self, site, origin, opts, name):
        self.site, self.opts, self.name = site, opts, name
        self.ox, self.oy, self.oz = origin
        self.files = {}

    # --- coordinates ---------------------------------------------------------

    def at(self, p):
        x, y, z = p
        return f"{x + self.ox} {y + self.oy} {z + self.oz}"

    def vol(self, box):
        """Selector arguments covering a Box."""
        return (
            f"x={box.x1 + self.ox},y={box.y1 + self.oy},z={box.z1 + self.oz},"
            f"dx={box.x2 - box.x1},dy={box.y2 - box.y1},dz={box.z2 - box.z1}"
        )

    def spot(self, p):
        """Selector arguments for a player standing with their feet in block p."""
        x, y, z = p
        return f"x={x + self.ox},y={y + self.oy},z={z + self.oz},dx=0,dy=0,dz=0"

    # --- output ----------------------------------------------------------------

    def render(self):
        self.files["manifest.json"] = json.dumps(self._manifest(), indent=2)
        self.files["functions/tick.json"] = json.dumps({"values": ["maze/tick"]})
        self.files["scripts/main.js"] = self.script()
        self.files["entities/floating_text.json"] = json.dumps(FLOATING_TEXT, indent=2)
        self._build_functions()
        self._gameplay()
        return self.files

    def fn(self, name, lines):
        self.files[f"functions/maze/{name}.mcfunction"] = "\n".join(lines) + "\n"

    def _manifest(self):
        ns = uuid.uuid5(uuid.NAMESPACE_URL, f"mcworld/{self.name}")
        return {
            "format_version": 2,
            "header": {
                "name": f"Maze: {self.name}",
                "description": "Generated by Blockyard",
                "uuid": str(ns),
                "version": [1, 0, 0],
                "min_engine_version": [1, 21, 0],
            },
            "modules": [
                {"type": "data", "uuid": str(uuid.uuid5(ns, "data")), "version": [1, 0, 0]},
                {
                    "type": "script",
                    "language": "javascript",
                    "entry": "scripts/main.js",
                    "uuid": str(uuid.uuid5(ns, "script")),
                    "version": [1, 0, 0],
                },
            ],
            "dependencies": [
                {"module_name": "@minecraft/server", "version": SCRIPT_API},
                {"uuid": self._rp_manifest()["header"]["uuid"], "version": [1, 0, 0]},
            ],
        }

    def _rp_manifest(self):
        ns = uuid.uuid5(uuid.NAMESPACE_URL, f"mcworld/{self.name}/resources")
        return {
            "format_version": 2,
            "header": {
                "name": f"Maze: {self.name} (looks)",
                "description": "Generated by Blockyard",
                "uuid": str(ns),
                "version": [1, 0, 0],
                "min_engine_version": [1, 21, 0],
            },
            "modules": [{"type": "resources", "uuid": str(uuid.uuid5(ns, "resources")), "version": [1, 0, 0]}],
        }

    def resource_files(self):
        """The resource pack consoles download on join: it gives the floating text an empty body."""
        return {
            "manifest.json": json.dumps(self._rp_manifest(), indent=2),
            "entity/floating_text.entity.json": json.dumps(FLOATING_TEXT_CLIENT, indent=2),
            "models/entity/mz_empty.geo.json": json.dumps(EMPTY_GEOMETRY, indent=2),
        }

    @property
    def resource_ref(self):
        m = self._rp_manifest()["header"]
        return {"pack_id": m["uuid"], "version": m["version"]}

    @property
    def board_spot(self):
        """Where the floating best-times board stands: beside the path from the plaza to the door."""
        x, y, z = self.site.spawn
        ax, ay, az = x + 4, y, self.site.n + 4
        return {"x": ax + self.ox + 0.5, "y": ay + self.oy, "z": az + self.oz + 0.5}

    def script(self):
        config = {"objective": BOARD, "boardTitle": BOARD_TITLE, "boardSize": 8, "board": self.board_spot}
        if self.opts.breadcrumbs:
            config["crumbs"] = {"item": f"minecraft:{CRUMB_ITEM}", "colors": CRUMB_COLORS, "ttl": CRUMB_TTL}
        template = (Path(__file__).parent / "main.js").read_text()
        return template.replace("__CONFIG__", json.dumps(config))

    @property
    def pack_ref(self):
        m = self._manifest()["header"]
        return {"pack_id": m["uuid"], "version": m["version"]}

    # --- building --------------------------------------------------------------

    def build_commands(self):
        s = self.site
        fp, mb = s.footprint, s.maze_box
        cmds = []
        cmds += self._fill_box(fp.x1, 1, fp.z1, fp.x2, fp.y2, fp.z2, "air")
        cmds += self._fill_box(fp.x1, fp.y1, fp.z1, fp.x2, -1, fp.z2, L.FOUNDATION)
        cmds += self._fill_box(fp.x1, 0, fp.z1, fp.x2, 0, fp.z2, L.GROUND)
        for f in range(s.floors):
            y0 = s.H * f
            cmds += self._fill_box(mb.x1, y0, mb.z1, mb.x2, y0, mb.z2, s.base_block((mb.x1, y0, mb.z1)))
            y1 = min(y0 + s.H - 1, mb.y2 - 1)
            cmds += self._fill_box(mb.x1, y0 + 1, mb.z1, mb.x2, y1, mb.z2, s.base_block((mb.x1, y0 + 1, mb.z1)))
        cmds += self._fill_box(mb.x1, mb.y2, mb.z1, mb.x2, mb.y2, mb.z2, s.base_block((mb.x1, mb.y2, mb.z1)))
        base = s.base_block

        diffs = {p: b for p, b in s.blocks.items() if b != base(p)}
        # Ladders and the chest go last so the walls they attach to already exist.
        door = lambda b: b.startswith("wooden_door")
        late = lambda b: b.startswith("ladder") or b == "chest"
        cmds += self._runs({p: b for p, b in diffs.items() if not late(b) and not door(b)})
        cmds += self._runs({p: b for p, b in diffs.items() if late(b)})
        # A door's upper half only holds once its lower half is there.
        cmds += self._runs({p: b for p, b in diffs.items() if door(b) and '"upper_block_bit"=false' in b})
        cmds += self._runs({p: b for p, b in diffs.items() if door(b) and '"upper_block_bit"=true' in b})
        return cmds

    def _fill_box(self, x1, y1, z1, x2, y2, z2, block):
        """Fill commands for a box, split into layers that fit under the fill limit."""
        area = (x2 - x1 + 1) * (z2 - z1 + 1)
        if area > FILL_LIMIT:
            raise ValueError("footprint too big for one fill layer")
        step = max(1, FILL_LIMIT // area)
        out = []
        for y in range(y1, y2 + 1, step):
            top = min(y + step - 1, y2)
            out.append(f"fill {self.at((x1, y, z1))} {self.at((x2, top, z2))} {block}")
        return out

    def _runs(self, blocks):
        return fill_runs(blocks, self.at)

    def _build_functions(self):
        cmds = self.build_commands()
        parts = [cmds[i : i + BUILD_PART_SIZE] for i in range(0, len(cmds), BUILD_PART_SIZE)]
        for i, part in enumerate(parts, 1):
            self.fn(f"build/part_{i:02}", part)
        self.build_parts = [f"maze/build/part_{i:02}" for i in range(1, len(parts) + 1)]

    # --- gameplay ----------------------------------------------------------------

    def _gameplay(self):
        s, o = self.site, self.opts
        theme = s.maze.spec.theme
        cp_title, goal = THEME_WORDS[theme]
        letters = [c for c, _ in sorted(((c, p) for c, p in s.markers if c.correct), key=lambda m: m[0].index)]
        word_markers = [(c, p) for c, p in s.markers if theme == "word"]
        progress_tags = [f"mz_cp{f}" for f, _, _ in s.checkpoints] + [f"mz_l{i}" for i in range(len(letters))]
        decoy_tags = [f"mz_d{i}" for i, (c, _) in enumerate(word_markers) if not c.correct]
        builder = "tag=!mz_builder"

        def reset_run():
            out = [f"tag @s remove {t}" for t in progress_tags + decoy_tags + ["mz_off", "mz_fog", "mz_fog2"]]
            out += ["scoreboard players set @s mz_lost 0"]
            if o.lost_visuals:
                out += ["fog @s remove mz_lost", "effect @s clear"]
            return out

        tick = [
            "# Which players are inside the maze area",
            "tag @a remove mz_in",
            f"tag @a[{self.vol(s.zone)}] add mz_in",
            f"execute as @a[tag=mz_in,tag=!mz_was,{builder}] at @s run function maze/enter",
            f"gamemode adventure @a[tag=mz_in,{builder},m=!adventure]",
            "execute as @a[tag=!mz_in,tag=mz_was] at @s run function maze/leave",
            "tag @a[tag=mz_in] add mz_was",
            "# Start the run at the entrance, finish in the treasure room",
            f"execute as @a[tag=mz_in,tag=!mz_run,{self.vol(s.cell_box(s.maze.entrance))}] at @s run function maze/start",
            f"execute as @a[tag=mz_run,{self.vol(s.room_inside)}] at @s run function maze/finish",
            f"execute as @a[{self.spot(s.home_pad)}] run tp @s {self.at(s.spawn)}",
            "execute as @a[tag=!mz_run,{room}] run {hint}".format(
                room=self.vol(s.room_inside), hint=show("actionbar", "Stand on the emerald block to go home", "§a")
            ),
        ]
        if o.timer:
            tick += ["scoreboard players add @a[tag=mz_run] mz_ticks 1", "execute as @a[tag=mz_run] run function maze/clock"]
        if o.checkpoints:
            for f, _, cell in s.checkpoints:
                tick.append(f"execute as @a[tag=mz_run,tag=!mz_cp{f},{self.vol(s.cell_box(cell))}] at @s run function maze/checkpoint_{f}")
        if not o.mobs:
            tick.append(f"kill @e[family=monster,{self.vol(s.zone)}]")

        # Clue triggers for the word theme: stepping on a marker shows a letter.
        for i, (clue, _) in enumerate(word_markers):
            strip = self.vol(s.strip_box(clue))
            if clue.correct:
                tick.append(f"execute as @a[tag=mz_run,tag=!mz_l{clue.index},{strip}] at @s run function maze/letter_{clue.index}")
            else:
                tick.append(f"execute as @a[tag=mz_run,tag=!mz_d{i},{strip}] at @s run function maze/decoy_{i}")

        if o.hot_cold != "off":
            tick += self._hot_cold_tick()
        if o.rescue_items:
            tick += self._rescue_tick()
        if o.breadcrumbs:
            tick += self._crumb_tick()
        tick += self._arrival_tick()
        # A rebuild moves checkpoints and clues, so a run from an earlier build starts over.
        tick.append("execute as @a[tag=mz_run] unless score @s mz_build = build mz_const run function maze/stale_run")
        self.fn("tick", tick)

        self.fn("enter", ["clear @s", "give @s stone_sword", "give @s bread 8", "scriptevent mz:enter"])
        self.fn(
            "leave",
            [
                "tag @s remove mz_was",
                "tag @s remove mz_run",
                f"gamemode {o.outside_mode} @s[{builder}]",
                "clearspawnpoint @s",
                "clear @s compass",
                "clear @s clock",
                f"clear @s {CRUMB_ITEM}",
                "scriptevent mz:leave_maze",
            ]
            + reset_run(),
        )
        start = ["tag @s add mz_run", "scoreboard players operation @s mz_build = build mz_const", "scoreboard players set @s mz_ticks 0", f"spawnpoint @s {self.at(s.feet(s.maze.entrance))}"]
        start += reset_run()
        start += self.pet_commands()
        if o.breadcrumbs:
            start.append("scriptevent mz:clear_crumbs")
        start += ["title @s times 10 70 15", show("subtitle", goal), show("title", "Go!", "§6"), "playsound note.pling @s ~ ~ ~ 1 1.5"]
        start.append("scriptevent mz:start")
        self.fn("start", start)

        self.fn(
            "clock",
            [
                "scoreboard players operation @s mz_secs = @s mz_ticks",
                "scoreboard players operation @s mz_secs /= c20 mz_const",
                "scoreboard players operation @s mz_min = @s mz_secs",
                "scoreboard players operation @s mz_min /= c60 mz_const",
                "scoreboard players operation @s mz_sec = @s mz_secs",
                "scoreboard players operation @s mz_sec %= c60 mz_const",
                show("actionbar", "", "§e", score_parts=time_parts()),
            ],
        )

        for f, p, _ in s.checkpoints:
            lines = [f"tag @s add mz_cp{k}" for k, _, _ in s.checkpoints if k <= f]
            lines += [
                f"scriptevent mz:checkpoint {f}",
                f"spawnpoint @s {self.at(p)}",
                "title @s times 10 70 15",
                show("subtitle", f"Checkpoint {f} of {len(s.checkpoints)}"),
                show("title", cp_title, "§a"),
                "playsound random.levelup @s ~ ~ ~ 0.7 1.2",
            ]
            if o.flair:
                lines += [
                    "camera @s fade time 0.15 0.2 0.6 color 60 200 90",
                    "particle minecraft:totem_particle ~ ~1 ~",
                    "effect @s night_vision 10 0 true",
                ]
            self.fn(f"checkpoint_{f}", lines)

        word = "".join(c.kind for c in letters)
        for c in letters:
            shown = " ".join(ch if i <= c.index else "_" for i, ch in enumerate(word))
            lines = [f"tag @s add mz_l{i}" for i in range(c.index + 1)]
            lines += ["title @s times 10 70 15", show("subtitle", "The secret word", "§7"), show("title", shown, "§b"), "playsound note.chime @s ~ ~ ~ 0.8 1.3"]
            self.fn(f"letter_{c.index}", lines)
        for i, (clue, _) in enumerate(word_markers):
            if not clue.correct:
                self.fn(
                    f"decoy_{i}",
                    [f"tag @s add mz_d{i}", "title @s times 10 60 15", show("subtitle", "That letter doesn't fit...", "§7"), show("title", "?", "§c"), "playsound note.bass @s ~ ~ ~ 0.8 0.6"],
                )

        finish = ["tag @s remove mz_run", "title @s times 10 120 20"]
        if o.timer:
            finish += [
                "function maze/clock",
                show("subtitle", "Your time: ", "§e", score_parts=time_parts()),
            ]
        elif word:
            finish.append(show("subtitle", f"The secret word was {word}"))
        else:
            finish.append(show("subtitle", "You made it!"))
        finish += [
            show("title", "You escaped!", "§6"),
            "playsound random.totem @s ~ ~ ~ 1 1",
            "particle minecraft:totem_particle ~ ~1 ~",
            "summon fireworks_rocket ~ ~ ~",
            "clearspawnpoint @s",
        ]
        if o.flair:
            finish += [
                "playsound ambient.weather.thunder @s ~ ~ ~ 0.8 1",
                "camerashake add @s 0.3 1.5 positional",
                "camera @s fade time 0.3 0.5 1 color 255 200 40",
            ]
        if o.treasure:
            loot = list(LOOT)
            if o.pet:
                loot.append((PETS[o.pet][1], 16))
            finish += [f"replaceitem block {self.at(s.chest)} slot.container {i} {item} {n}" for i, (item, n) in enumerate(loot)]
        if o.breadcrumbs:
            finish.append("scriptevent mz:clear_crumbs")
        # The script records the best time under the player's name (it reads mz_secs).
        finish.append("scriptevent mz:finish")
        finish += reset_run()
        self.fn("finish", finish)

        if o.hot_cold != "off":
            self._hot_cold_functions()
        self._arrival_functions()
        self.fn(
            "stale_run",
            [
                "tag @s remove mz_run",
                f"tp @s {self.at(s.spawn)} facing {self.at(s.door)}",
                "clearspawnpoint @s",
                "title @s times 10 70 15",
                show("subtitle", "Walk through the doorway to start again", "§f"),
                show("title", "The maze has changed!", "§6"),
            ]
            + reset_run(),
        )
        if o.rescue_items:
            self._rescue_functions()
        if o.breadcrumbs:
            self._crumb_functions()
        if o.intro:
            self._intro_functions()

        setup = [
            "scoreboard objectives add mz_ticks dummy",
            "scoreboard objectives add mz_secs dummy",
            "scoreboard objectives add mz_min dummy",
            "scoreboard objectives add mz_sec dummy",
            "scoreboard objectives add mz_lost dummy",
            "scoreboard objectives add mz_intro dummy",
            "scoreboard objectives add mz_hold_cp dummy",
            "scoreboard objectives add mz_hold_rs dummy",
            "scoreboard objectives add mz_build dummy",
            "scoreboard players add build mz_const 0",
            "scoreboard players add crumb_next mz_const 0",
            "scoreboard objectives add mz_const dummy",
            "scoreboard players set c20 mz_const 20",
            "scoreboard players set c40 mz_const 40",
            "scoreboard players set c60 mz_const 60",
            "scoreboard players set c200 mz_const 200",
            # Older builds kept best times per player entity, which show as "Player Offline".
            "scoreboard objectives remove mz_best",
            f'scoreboard objectives add {BOARD} dummy "{BOARD_TITLE} (sec)"',
            f"setworldspawn {self.at(s.spawn)}",
            "gamerule spawnradius 0",
        ]
        if o.timer:
            setup.append(f"scoreboard objectives setdisplay sidebar {BOARD} ascending")
        setup += self.pet_commands()
        self.fn("setup", setup)
        # Only when a maze is (re)built: old best times belong to the old maze.
        new_maze = [
            # Runs started on an earlier build are reset (see the stale check in tick).
            "scoreboard players add build mz_const 1",
            f"scoreboard objectives remove {BOARD}",
            f'scoreboard objectives add {BOARD} dummy "{BOARD_TITLE} (sec)"',
        ]
        if o.timer:
            new_maze.append(f"scoreboard objectives setdisplay sidebar {BOARD} ascending")
        new_maze.append("scriptevent mz:new_maze")
        self.fn("new_maze", new_maze)

    # --- compass and clock -----------------------------------------------------------

    def _rescue_tick(self):
        hand = "location=slot.weapon.mainhand"
        # Anyone in the maze without them gets them, including players who were
        # already inside when this was turned on.
        out = [
            f"give @a[tag=mz_in,tag=!mz_builder,hasitem={{item={item},quantity=0}}] {item} 1 0 {LOCKED}"
            for item in ("compass", "clock")
        ]
        for item, score, fn, label in (
            ("compass", "mz_hold_cp", "back_to_checkpoint", "Keep holding to go back to your checkpoint"),
            ("clock", "mz_hold_rs", "restart", "Keep holding to start over"),
        ):
            holding = f"@a[tag=mz_in,hasitem={{item={item},{hand}}}]"
            out += [
                f"scoreboard players add {holding} {score} 1",
                f"scoreboard players set @a[hasitem={{item={item},{hand},quantity=0}}] {score} 0",
                f"execute as {holding[:-1]},scores={{{score}=1..{HOLD_TICKS - 1}}}] run " + show("actionbar", label + "...", "§b"),
                f"execute as {holding[:-1]},scores={{{score}={HOLD_TICKS}}}] at @s run function maze/{fn}",
            ]
        return out

    def _crumb_tick(self):
        no_color = ",".join(f"tag=!mz_c{i}" for i in range(len(CRUMB_COLORS)))
        return [
            f"give @a[tag=mz_in,tag=!mz_builder,hasitem={{item={CRUMB_ITEM},quantity=0}}] {CRUMB_ITEM} 1 0 {LOCKED}",
            f"execute as @a[tag=mz_in,{no_color}] run function maze/pick_crumb_color",
        ]

    def _crumb_functions(self):
        n = len(CRUMB_COLORS)
        pick = [
            "scoreboard players operation crumb_pick mz_const = crumb_next mz_const",
            f"scoreboard players set crumb_n mz_const {n}",
            "scoreboard players operation crumb_pick mz_const %= crumb_n mz_const",
            "scoreboard players add crumb_next mz_const 1",
        ]
        pick += [f"execute if score crumb_pick mz_const matches {i} run tag @s add mz_c{i}" for i in range(n)]
        self.fn("pick_crumb_color", pick)
        # The world script drops and clears the crumbs themselves (scripts/main.js): it can
        # time them out and come back for crumbs in parts of the maze that aren't loaded.

    def _slices(self, box):
        """Coordinates for fills covering a box, split along z to stay under the fill limit."""
        area = (box.x2 - box.x1 + 1) * (box.y2 - box.y1 + 1)
        step = max(1, FILL_LIMIT // area)
        out = []
        for z in range(box.z1, box.z2 + 1, step):
            z2 = min(z + step - 1, box.z2)
            out.append(f"{self.at((box.x1, box.y1, z))} {self.at((box.x2, box.y2, z2))}")
        return out

    def _rescue_functions(self):
        s = self.site
        back = [f"tp @s {self.at(s.feet(s.maze.entrance))}"]
        for f, p, _ in s.checkpoints:
            # Later lines win, so the player lands on the highest checkpoint they've reached.
            back.append(f"tp @s[tag=mz_cp{f}] {self.at(p)}")
        back += ["title @s times 5 40 10", show("subtitle", "Back to your checkpoint", "§b"), show("title", "Whoosh!", "§b")]
        back += ["playsound mob.endermen.portal @s ~ ~ ~ 0.6 1.2", "scoreboard players set @s mz_hold_cp 0", "scriptevent mz:back_to_checkpoint"]
        self.fn("back_to_checkpoint", back)
        self.fn(
            "restart",
            [
                f"tp @s {self.at(s.spawn)} facing {self.at(s.door)}",
                "title @s times 5 40 10",
                show("subtitle", "Walk through the doorway to try again", "§b"),
                show("title", "Starting over!", "§b"),
                "playsound mob.endermen.portal @s ~ ~ ~ 0.6 0.8",
                "scoreboard players set @s mz_hold_rs 0",
                "scriptevent mz:restart",
            ],
        )

    # --- hot/cold hints ------------------------------------------------------------

    def _thresholds(self):
        start = 0 if self.opts.hot_cold == "strong" else self.opts.hint_delay * 20
        return start, start + 400, start + 900  # cues, fog, darkness (in ticks)

    def _hot_cold_tick(self):
        t1, t2, t3 = self._thresholds()
        out = [
            "# Hot/cold: off-route floors are the infested twin of their stone, identical to the eye",
        ]
        for on, off in self.site.floor_pairs():
            out += [
                f"execute as @a[tag=mz_run,tag=!mz_off] at @s if block ~ ~-1 ~ {off} run tag @s add mz_off",
                f"execute as @a[tag=mz_run,tag=mz_off] at @s if block ~ ~-1 ~ {on} run function maze/found",
            ]
        out += [
            "scoreboard players add @a[tag=mz_run,tag=mz_off] mz_lost 1",
            "scoreboard players add clock mz_const 1",
            "scoreboard players operation beat mz_const = clock mz_const",
            "scoreboard players operation beat mz_const %= c40 mz_const",
            f"execute if score beat mz_const matches 0 as @a[tag=mz_off,scores={{mz_lost={t1}..{t2 - 1}}}] at @s run playsound mob.warden.heartbeat @s ~ ~ ~ 0.25 1",
            f"execute if score beat mz_const matches 0 as @a[tag=mz_off,scores={{mz_lost={t2}..{t3 - 1}}}] at @s run playsound mob.warden.heartbeat @s ~ ~ ~ 0.55 1",
            f"execute if score beat mz_const matches 0 as @a[tag=mz_off,scores={{mz_lost={t3}..}}] at @s run playsound mob.warden.heartbeat @s ~ ~ ~ 1 0.9",
        ]
        if self.opts.lost_visuals:
            out += [
                f"execute as @a[tag=mz_off,tag=!mz_fog,scores={{mz_lost={t2}..}}] run function maze/lost_fog",
                f"execute as @a[tag=mz_off,tag=!mz_fog2,scores={{mz_lost={t3}..}}] run function maze/lost_deep",
                "scoreboard players operation pulse mz_const = clock mz_const",
                "scoreboard players operation pulse mz_const %= c200 mz_const",
                f"execute if score pulse mz_const matches 0 run effect @a[tag=mz_off,scores={{mz_lost={t3}..}}] darkness 4 0 true",
            ]
        return out

    def _hot_cold_functions(self):
        t1, _, _ = self._thresholds()
        found = [f"execute if score @s mz_lost matches {t1}.. run playsound note.chime @s ~ ~ ~ 0.5 1.4", "tag @s remove mz_off"]
        found += ["tag @s remove mz_fog", "tag @s remove mz_fog2", "scoreboard players set @s mz_lost 0"]
        if self.opts.lost_visuals:
            found += ["fog @s remove mz_lost", "effect @s darkness 0"]
        self.fn("found", found)
        if self.opts.lost_visuals:
            self.fn("lost_fog", ["tag @s add mz_fog", "fog @s push minecraft:fog_pale_garden mz_lost"])
            self.fn(
                "lost_deep",
                ["tag @s add mz_fog2", "fog @s push minecraft:fog_basalt_deltas mz_lost", "camerashake add @s 0.15 1 rotational"],
            )

    # --- intro flyover ------------------------------------------------------------

    @property
    def seen_tag(self):
        return seen_tag(self.site.maze.spec.seed)

    def _arrival_tick(self):
        # The game doesn't reliably put first-time players at the world spawn,
        # so anyone who hasn't seen this maze yet is brought to the plaza.
        out = [f"execute as @a[tag=!{self.seen_tag}] run function maze/arrive"]
        if self.opts.intro:
            out += [
                "scoreboard players add @a[tag=mz_intro] mz_intro 1",
                "execute as @a[tag=mz_intro] run function maze/intro_step",
            ]
        return out

    def _arrival_functions(self):
        s = self.site
        door = s.door
        arrive = [f"tag @s add {self.seen_tag}", f"tp @s {self.at(s.spawn)} facing {self.at(door)}"]
        if self.opts.intro:
            arrive.append("function maze/intro_start")
        self.fn("arrive", arrive)

    def _intro_functions(self):
        s, o = self.site, self.opts
        beats = story_beats(s.maze.spec.theme, o.story, o.pet, o.pet_name, o.rescue_items, o.breadcrumbs)
        starts, t = [], 20
        for title, subtitle in beats:
            starts.append(t)
            t += beat_ticks(title, subtitle, o.reading_pace) + BEAT_GAP
        end = t + 10
        n, top, mid = s.n, s.top, s.n // 2
        center = (mid, top // 2, mid)
        room = (s.exit_x, s.room_floor_y + 2, -3)
        # Camera path: plaza view, high over the maze, over the treasure room, back to the doorway.
        legs = [((mid, top + 30, n + 10), center), ((mid, top + 25, -12), room), ((s.entrance_x, 6, n + 10), (s.entrance_x, 2, n))]
        leg_ticks = (end - 30) // len(legs)
        steps = [f"execute if score @s mz_intro matches 1 run camera @s set minecraft:free pos {self.at((s.entrance_x, 12, n + 22))} facing {self.at(center)}"]
        for k, (pos, look) in enumerate(legs):
            t = 2 + k * leg_ticks
            secs = round(leg_ticks / 20, 1)
            steps.append(f"execute if score @s mz_intro matches {t} run camera @s set minecraft:free ease {secs} in_out_sine pos {self.at(pos)} facing {self.at(look)}")
        steps.append("execute if score @s mz_intro matches 1 run titleraw @s clear")
        for k, ((title, subtitle), t) in enumerate(zip(beats, starts)):
            stay = beat_ticks(title, subtitle, o.reading_pace) - 20
            steps.append(f"execute if score @s mz_intro matches {t} run title @s times 10 {stay} 10")
            if subtitle:
                steps.append(f"execute if score @s mz_intro matches {t} run " + show("subtitle", subtitle, "§f"))
            steps.append(f"execute if score @s mz_intro matches {t} run " + show("title", title, "§6"))
            steps.append(f"execute if score @s mz_intro matches {t} run playsound note.bell @s ~ ~ ~ 0.6 {0.8 + 0.1 * k:.1f}")
        steps += [
            f"execute if score @s mz_intro matches {end}.. run camera @s clear",
            f"execute if score @s mz_intro matches {end}.. run inputpermission set @s movement enabled",
            f"execute if score @s mz_intro matches {end}.. run tag @s remove mz_intro",
        ]
        self.fn("intro_step", steps)

        self.fn(
            "intro_start",
            [
                "tag @s add mz_intro",
                "scoreboard players set @s mz_intro 0",
                "inputpermission set @s movement disabled",
                "camera @s fade time 0 1 1 color 0 0 0",
            ],
        )

    # --- rescue pet ----------------------------------------------------------------

    def pet_commands(self):
        """Put the pet in the treasure room unless it's already there."""
        o, s = self.opts, self.site
        if not o.pet:
            return []
        x, y, z = s.room_inside.x1 + 2, s.room_inside.y1, s.room_inside.z1 + 1
        here = f"@e[type={o.pet},name=\"{o.pet_name}\",{self.vol(s.room_inside)}]"
        return [f'execute unless entity {here} run summon {o.pet} {self.at((x, y, z))} 0 0 minecraft:entity_spawned "{o.pet_name}"']
