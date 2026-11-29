"""Server and world settings, kept in small TOML files people can edit by hand."""

import json
import random
import socket
import tomllib
from dataclasses import dataclass, field, fields

from .paths import DATA

SERVER_FILE = DATA / "server.toml"
WORLDS = DATA / "worlds"

GAMEMODES = ("survival", "creative", "adventure")
DIFFICULTIES = ("peaceful", "easy", "normal", "hard")
LIGHTING = ("lit", "dim", "dark")
HOT_COLD = ("off", "subtle", "strong")
LAYOUTS = ("corridors", "rooms")

# `blockyard new` suggests a random world name and server list title from these.
SPOOKY_NAMES = [
    "no-escape", "the-forsaken-depths", "shadow-labyrinth", "the-crypt", "the-dread-maze",
    "gloomhollow", "the-hollow-dark", "the-last-corridor", "the-endless-dark", "nightmare-halls",
    "the-sunken-vault", "bonechill-keep", "the-whispering-walls", "doom-tunnels",
]
SPOOKY_TITLES = [
    "The Super Confusing Maze... MWAHAHAHAHA!",
    "You Will Never Escape This Maze. Mwahahahaha!",
    "The Maze of DOOM. Mwahahahahaha!",
    "Enter If You Dare... MWAHAHAHA!",
    "The Labyrinth of No Return. Mwahahaha!",
    "Nobody Gets Out of This Maze. MWAHAHAHAHA!",
    "Abandon All Hope! Mwahahahahaha!",
    "The Maze of Endless Despair. MWAHAHA!",
    "Lost Forever in the Maze. Mwahahahaha!",
    "This Maze Was Built To Trap You. MWAHAHAHAHA!",
]


def random_name():
    taken = set(worlds())
    free = [n for n in SPOOKY_NAMES if n not in taken]
    return random.choice(free or SPOOKY_NAMES)


def random_title():
    return random.choice(SPOOKY_TITLES)


# Rescue pets: what they're called in the story and what tames them.
PETS = {"wolf": ("puppy", "bone"), "cat": ("kitten", "cod"), "parrot": ("parrot", "wheat_seeds")}

# Maze size presets offered in `blockyard new`: (cells per side, floors).
SIZES = {"medium": (12, 3), "hard": (18, 4), "brutal": (24, 5)}


@dataclass
class ServerConfig:
    world: str = "maze"
    server_name: str = "Blockyard"
    max_players: int = 10
    allow_list: list = field(default_factory=list)  # gamertags; empty = anyone on the network
    view_distance: int = 64  # chunks the server sends round each player; a player sees as far as this or their own setting allows

    def save(self):
        allow = ", ".join(f'"{n}"' for n in self.allow_list)
        SERVER_FILE.write_text(
            f"""# Server-wide settings. After editing, run: blockyard restart

world = "{self.world}"  # the world `blockyard` commands act on when none is named (switch with `blockyard use <name>`)
server_name = "{self.server_name}"
max_players = {self.max_players}
allow_list = [{allow}]  # gamertags allowed to join; empty lets anyone on the home network in
view_distance = {self.view_distance}  # chunks sent round each player; each player's own render distance caps it too
"""
        )


@dataclass
class MazeConfig:
    enabled: bool = True
    size: int = 18
    floors: int = 4
    corridor_width: int = 3
    palettes: bool = True  # a different stone on each floor
    atrium: bool = True  # sealed waterfall shaft through every floor, seen through windows
    chambers: bool = True  # an open room on each floor (pool, garden, lava under glass, or a car)
    layout: str = "corridors"  # corridors | rooms (halls and rooms joined by doors and short corridors)
    room_share: float = 0.45  # rooms layout: share of each floor taken up by rooms (0.3 to 0.75)
    tall_halls: bool = True  # rooms layout: one hall per floor can be two floors high
    scenery: bool = True  # rooms layout: set pieces in halls and props in some rooms (they mean nothing)
    doors: int = 6  # rooms layout: wooden doors on this many doorways, a third along the route
    ramp: float = 2.0  # rooms layout: how sharply wrong turns grow toward the exit; 0 = even
    clue_taper: float = 0.6  # rooms layout: clues thin out toward the exit; 0 = the same all the way
    sculptures: bool = True  # F1: team-color cars on the route, rival cars down wrong branches
    murals: bool = True  # F1: checkered flags and other wall art (scenery only)
    lighting: str = "dim"
    theme: str = "none"
    word: str = ""
    clue_rate: float = 0.5
    mobs: bool = True
    timer: bool = True
    checkpoints: bool = True
    checkpoint_count: int = 4
    treasure: bool = True
    hot_cold: str = "subtle"
    hint_delay: int = 15
    lost_visuals: bool = True
    flair: bool = True
    intro: bool = True
    reading_pace: float = 0.5  # seconds of screen time per word in the intro story
    rescue_items: bool = True  # compass back to checkpoint, clock to start over (hold 2 seconds)
    breadcrumbs: bool = True  # hold the seeds to leave a trail of carpet in your own color
    story: list = field(default_factory=list)  # "Title | subtitle" beats; empty = the theme's story
    pet: str = ""  # wolf | cat | parrot, waiting in the treasure room; blank = none
    pet_name: str = ""
    seed: int = 0
    y: int = 0  # ground height the maze sits on; measured when the world is created
    x: int = 0  # world position of the maze's center
    z: int = 0


@dataclass
class WorldConfig:
    name: str
    title: str = ""  # shown in the LAN Games / server list; blank = server_name from server.toml
    gamemode: str = "creative"
    difficulty: str = "easy"
    pvp: bool = True
    allow_cheats: bool = False
    terrain: str = "default"
    terrain_seed: str = ""
    port: int = 0  # game port; set when the world is created so several worlds can run at once
    blueprint: str = ""  # a house blueprint in blueprints/ that `blockyard build` builds instead of a maze
    admins: list = field(default_factory=list)  # gamertags that can build anywhere; everyone else only on their own lot
    holiday_lights: bool = False  # lights under the eaves and the holiday pieces in the blueprints; needs `blockyard build`
    gamerules: dict = field(
        default_factory=lambda: {
            "keepinventory": False,
            "mobgriefing": False,
            "dodaylightcycle": True,
            "doweathercycle": True,  # false: always clear skies
            "showcoordinates": False,
            "showdeathmessages": False,  # keeps chat quiet
            "sendcommandfeedback": False,
        }
    )
    maze: MazeConfig = field(default_factory=MazeConfig)

    @property
    def path(self):
        return WORLDS / f"{self.name}.toml"

    def save(self):
        WORLDS.mkdir(exist_ok=True)
        if not self.port:
            self.port = assign_port(self.name)
        m = self.maze
        rules = "\n".join(f"{k} = {_toml(v)}" for k, v in self.gamerules.items())
        self.path.write_text(
            f"""# Settings for the "{self.name}" world.
# After editing, run `blockyard restart`. Settings under [maze] need `blockyard build`.

title = {_toml(self.title)}  # name shown in LAN Games and the server list; blank uses server.toml's
gamemode = {_toml(self.gamemode)}  # survival | creative | adventure (outside the maze)
difficulty = {_toml(self.difficulty)}  # peaceful | easy | normal | hard
pvp = {_toml(self.pvp)}  # players can hurt each other (Creative players can't take damage anyway)
allow_cheats = {_toml(self.allow_cheats)}  # lets operators type commands in game
terrain = {_toml(self.terrain)}  # default | flat; only used when the world is first created
terrain_seed = {_toml(self.terrain_seed)}  # blank = random
port = {self.port}  # game port for iPhones (Add Server); every world running at once needs its own
blueprint = {_toml(self.blueprint)}  # house blueprint in blueprints/ for `blockyard build`; blank = none
admins = {json.dumps(self.admins)}  # gamertags that can build anywhere; everyone else only on their own lot (lots come from the blueprints)
holiday_lights = {_toml(self.holiday_lights)}  # lights under the eaves and a holiday tree; run `blockyard build` after changing

[gamerules]
{rules}

[maze]
enabled = {_toml(m.enabled)}
size = {m.size}  # cells per side on each floor
floors = {m.floors}
corridor_width = {m.corridor_width}  # 1 to 3 blocks; cars and murals need 3
palettes = {_toml(m.palettes)}  # a different stone on each floor
atrium = {_toml(m.atrium)}  # sealed waterfall shaft through every floor, seen through windows
chambers = {_toml(m.chambers)}  # an open room on each floor (pool, garden, lava under glass, or a car)
layout = {_toml(m.layout)}  # corridors | rooms (halls and rooms joined by doors and short corridors)
room_share = {m.room_share}  # rooms layout: share of each floor taken up by rooms (0.3 to 0.75)
tall_halls = {_toml(m.tall_halls)}  # rooms layout: one hall per floor can be two floors high
scenery = {_toml(m.scenery)}  # rooms layout: set pieces in halls and props in some rooms (they mean nothing)
doors = {m.doors}  # rooms layout: wooden doors on this many doorways, a third along the route
ramp = {m.ramp}  # rooms layout: how sharply wrong turns grow toward the exit; 0 = even
clue_taper = {m.clue_taper}  # rooms layout: clues thin out toward the exit; 0 = the same all the way
sculptures = {_toml(m.sculptures)}  # F1: team-color cars on the route, rival cars down wrong branches
murals = {_toml(m.murals)}  # F1: checkered flags and other wall art (scenery only)
lighting = {_toml(m.lighting)}  # lit | dim | dark
theme = {_toml(m.theme)}  # none | belts | f1 | ores | word
word = {_toml(m.word)}  # the secret word, for the word theme
clue_rate = {m.clue_rate}  # share of forks on the route that get a clue (decoys follow it too)
mobs = {_toml(m.mobs)}  # hostile mobs can spawn in the dark parts
timer = {_toml(m.timer)}  # race clock and best-times leaderboard
checkpoints = {_toml(m.checkpoints)}  # dying (or holding the compass) takes you back to your last checkpoint
checkpoint_count = {m.checkpoint_count}  # spread evenly along the route; needs `blockyard build`
treasure = {_toml(m.treasure)}  # loot chest in the finish room
hot_cold = {_toml(m.hot_cold)}  # off | subtle | strong: heartbeat when lost, chime when back on track
hint_delay = {m.hint_delay}  # seconds off the route before subtle hints start
lost_visuals = {_toml(m.lost_visuals)}  # fog and darkness pulses when lost a long time
flair = {_toml(m.flair)}  # screen flashes, sparkles and thunder at checkpoints and the finish
intro = {_toml(m.intro)}  # camera flyover and story the first time someone arrives
rescue_items = {_toml(m.rescue_items)}  # hold the compass to go back to your checkpoint, the clock to start over
breadcrumbs = {_toml(m.breadcrumbs)}  # hold the seeds and walk to leave a trail in your own color
reading_pace = {m.reading_pace}  # seconds per word each story beat stays up (plus 2 seconds); raise for slower readers
# Intro story, one "Title | subtitle" per beat. Leave empty for the theme's built-in story.
story = [{", ".join(_toml(line) for line in m.story)}]
pet = {_toml(m.pet)}  # wolf | cat | parrot to rescue from the treasure room; blank = none
pet_name = {_toml(m.pet_name)}
seed = {m.seed}  # which maze; `blockyard build --reroll` picks a new one
y = {m.y}  # ground height under the maze (set automatically)
x = {m.x}  # maze center
z = {m.z}
"""
        )


def _toml(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return str(v)


def _pick(cls, data):
    names = {f.name for f in fields(cls)}
    unknown = set(data) - names
    if unknown:
        raise ValueError(f"unknown setting(s) {', '.join(sorted(unknown))}")
    return {k: v for k, v in data.items() if k in names}


def load_server():
    if not SERVER_FILE.exists():
        return ServerConfig()
    return ServerConfig(**_pick(ServerConfig, tomllib.loads(SERVER_FILE.read_text())))


def load_world(name):
    path = WORLDS / f"{name}.toml"
    if not path.exists():
        raise FileNotFoundError(f"no world named {name!r} (looked for {path.relative_to(DATA)})")
    data = tomllib.loads(path.read_text())
    maze = MazeConfig(**_pick(MazeConfig, data.pop("maze", {})))
    world = WorldConfig(name=name, maze=maze, **_pick(WorldConfig, data))
    validate(world)
    if not world.port:
        world.save()  # picks a free port and records it
    return world


def validate(world):
    m = world.maze
    checks = [
        (world.gamemode in GAMEMODES, f"gamemode must be one of {GAMEMODES}"),
        (world.difficulty in DIFFICULTIES, f"difficulty must be one of {DIFFICULTIES}"),
        (world.terrain in ("default", "flat"), "terrain must be default or flat"),
        (m.lighting in LIGHTING, f"lighting must be one of {LIGHTING}"),
        (m.hot_cold in HOT_COLD, f"hot_cold must be one of {HOT_COLD}"),
        (5 <= m.size <= 40, "maze size must be 5 to 40"),
        (1 <= m.corridor_width <= 3, "corridor_width must be 1 to 3"),
        (not m.atrium or m.size >= 8, "the atrium needs a maze size of at least 8"),
        (1 <= m.floors <= 12, "maze floors must be 1 to 12"),
        (m.layout in LAYOUTS, f"layout must be one of {LAYOUTS}"),
        (m.layout != "rooms" or m.size >= 12, "the rooms layout needs a maze size of at least 12"),
        (0.3 <= m.room_share <= 0.75, "room_share must be 0.3 to 0.75"),
        (0 <= m.clue_taper <= 1, "clue_taper must be 0 to 1"),
        (0 <= m.ramp <= 4, "ramp must be 0 to 4"),
        (0 <= m.doors <= 40, "doors must be 0 to 40"),
        (m.theme != "word" or any(c.isalpha() for c in m.word), "the word theme needs a word"),
        (m.pet in PETS or m.pet == "", f"pet must be one of {tuple(PETS)} or blank"),
        (all("|" in line for line in m.story), 'story lines look like "Title | subtitle"'),
        (not (m.enabled and world.blueprint), "a world has a maze or a blueprint, not both"),
    ]
    for ok, msg in checks:
        if not ok:
            raise ValueError(f"{world.path.name}: {msg}")


def worlds():
    return sorted(p.stem for p in WORLDS.glob("*.toml"))


def assign_port(name):
    """The lowest free game port. Ports go up by 2 because each server also takes the next one for IPv6."""
    taken = set()
    for other in worlds():
        if other != name:
            taken.add(tomllib.loads((WORLDS / f"{other}.toml").read_text()).get("port", 0))
    port = 19132
    while port in taken:
        port += 2
    return port


def server_env(server, world):
    """Environment for the itzg/minecraft-bedrock-server container."""
    return {
        "EULA": "TRUE",
        "VERSION": "LATEST",
        "SERVER_NAME": world.title or server.server_name,
        "LEVEL_NAME": world.name,
        "LEVEL_TYPE": "FLAT" if world.terrain == "flat" else "DEFAULT",
        "LEVEL_SEED": world.terrain_seed,
        "GAMEMODE": world.gamemode,
        "FORCE_GAMEMODE": "true",
        "DIFFICULTY": world.difficulty,
        "ALLOW_CHEATS": str(world.allow_cheats).lower(),
        "MAX_PLAYERS": server.max_players,
        "VIEW_DISTANCE": server.view_distance,
        "ALLOW_LIST": str(bool(server.allow_list)).lower(),
        "ALLOW_LIST_USERS": ",".join(server.allow_list),
        "DEFAULT_PLAYER_PERMISSION_LEVEL": "member",
        # NetherNet is the only transport current servers accept. Players connect
        # to the address the server advertises, so advertise this computer's Wi-Fi
        # address instead of the container's internal one. LAN discovery (UDP 7551)
        # puts it under Friends > LAN Games on the Xbox.
        "TRANSPORT": "nethernet",
        "SERVER_PORT": world.port,
        "SERVER_PORT_V6": world.port + 1,
        "SERVER_UDP_PORTS": f"{lan_ip()}:{world.port}:{world.port}",
        "ENABLE_LAN_VISIBILITY": "true",
        "CONTENT_LOG_CONSOLE_OUTPUT_ENABLED": "true",
        "CONTENT_LOG_LEVEL": "warning",
    }


def lan_ip():
    """This computer's address on the home network."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("10.255.255.255", 1))  # no packet is sent; this just picks the outgoing interface
        return s.getsockname()[0]


def gamerule_commands(world):
    rules = {**world.gamerules, "pvp": world.pvp}
    cmds = [f"gamerule {k} {_toml(v)}" for k, v in rules.items()]
    # With the cycle off the weather stays as it is, so clear it: off means always clear skies.
    if rules.get("doweathercycle") is False:
        cmds.append("weather clear")
    return cmds
