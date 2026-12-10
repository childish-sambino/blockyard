"""blockyard: run Minecraft Bedrock servers in Docker (one per world) and build maze and house worlds."""

import argparse
import json
import os
import random
import re
import shutil
import statistics
import sys
import time
from pathlib import Path

from . import __version__
from . import activity as A
from . import backup as B
from . import config as C
from . import layout as L
from . import maze as mz
from . import pack as P
from . import power as PW
from . import server as S
from .paths import DATA, launcher

CLUE_AMOUNTS = {"some": 0.5, "every": 1.0, "rare": 0.25}
PACK_DIR = "mcworld_maze"
SEA_LEVEL = 62  # top block of the ocean

# Display names testforblock reports for things that sit on the ground rather than being it.
NOT_GROUND = re.compile(
    r"Leaves|Log|Wood|Short Grass|Tall Grass|Fern|Flower|Bush|Vine|Snow|Mushroom|Sapling|Dandelion|"
    r"Poppy|Tulip|Daisy|Orchid|Allium|Bluet|Lily|Cornflower|Sugar Cane|Kelp|Seagrass|Cactus|Pumpkin|"
    r"Melon|Berr|Petals|Dripleaf|Carpet|Azalea|Lantern|Torch"
)


# --- prompts -------------------------------------------------------------------


def ask(question, default, choices=None):
    hint = f" [{'/'.join(choices)}]" if choices else ""
    while True:
        answer = input(f"{question}{hint} ({default}): ").strip() or str(default)
        if not choices or answer in choices:
            return answer
        print(f"  pick one of: {', '.join(choices)}")


def ask_yes(question, default=True):
    answer = ask(question, "yes" if default else "no", ["yes", "no", "y", "n"])
    return answer.startswith("y")


def interview(name):
    print("\nWorld\n-----")
    name = ask("World name", name)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        sys.exit("Use letters, numbers, - and _ in the world name.")
    w = C.WorldConfig(name=name)
    w.title = ask("Name shown in the server list", C.random_title())
    w.gamemode = ask("Game mode outside the maze", "creative", list(C.GAMEMODES))
    w.difficulty = ask("Difficulty", "easy", list(C.DIFFICULTIES))
    w.pvp = ask_yes("Can players hurt each other (PvP)?")
    w.terrain = ask("Terrain", "default", ["default", "flat"])

    m = w.maze
    print("\nMaze\n----")
    m.enabled = ask_yes("Build a maze at spawn?")
    if not m.enabled:
        return w
    size = ask("Maze size", "hard", [*C.SIZES, "custom"])
    if size == "custom":
        m.size = int(ask("Cells per side", 25))
        m.floors = int(ask("Floors", 4))
    else:
        m.size, m.floors = C.SIZES[size]
    m.layout = ask("Maze layout", "rooms", list(C.LAYOUTS))
    m.lighting = ask("Lighting", "dim", list(C.LIGHTING))
    m.theme = ask("Clue theme", "none", list(mz.THEMES))
    if m.theme == "word":
        m.word = ask("Secret word (letters are revealed along the route)", "MAZE").upper()
    if m.theme != "none":
        m.clue_rate = CLUE_AMOUNTS[ask("How many clues", "some", list(CLUE_AMOUNTS))]
    m.mobs = ask_yes("Hostile mobs in the dark parts?")
    m.timer = ask_yes("Race timer and best-times leaderboard?")
    m.checkpoints = ask_yes("Checkpoints along the route (respawn there after dying)?")
    m.treasure = ask_yes("Treasure chest at the exit?")
    m.hot_cold = ask("Hot/cold sound hints", "subtle", list(C.HOT_COLD))
    m.lost_visuals = m.hot_cold != "off" and ask_yes("Fog and darkness when lost for a long time?")
    m.flair = ask_yes("Screen flashes, sparkles and thunder at checkpoints and the finish?")
    m.rescue_items = ask_yes("Compass to go back to a checkpoint and clock to start over?")
    m.breadcrumbs = ask_yes("Seeds that leave a breadcrumb trail?")
    m.intro = ask_yes("Camera flyover with a story intro the first time someone arrives?")
    pet = ask("Rescue pet waiting in the treasure room", "none", ["none", *C.PETS])
    if pet != "none":
        m.pet = pet
        m.pet_name = ask("Pet's name", "Pebble")
    if m.intro:
        print(P.story_preview(m.theme, m.pet, m.pet_name))
        if not ask_yes("Use this story?"):
            print('Write up to 5 beats as "Title | subtitle". Blank line to finish.')
            while len(m.story) < 5:
                line = input(f"  beat {len(m.story) + 1}: ").strip()
                if not line:
                    break
                m.story.append(line if "|" in line else f"{line} | ")
    return w


# --- maze building ---------------------------------------------------------------


def maze_spec(m, seed=None):
    return mz.MazeSpec(
        size=m.size,
        floors=m.floors,
        seed=m.seed if seed is None else seed,
        theme=m.theme,
        word=m.word,
        clue_rate=m.clue_rate,
        chambers=1 if m.chambers else 0,
        atrium=m.atrium,
        layout=m.layout,
        room_share=m.room_share,
        tall_halls=m.tall_halls,
        scenery=m.scenery and m.corridor_width == 3,
        ramp=m.ramp,
        clue_taper=m.clue_taper,
    )


def make_site(m, maze):
    return L.Site(
        maze,
        m.lighting,
        m.treasure,
        checkpoint_count=m.checkpoint_count if m.checkpoints else 0,
        width=m.corridor_width,
        palettes=m.palettes,
        sculptures=m.sculptures,
        murals=m.murals,
        scenery=m.scenery,
        doors=m.doors,
    )


def origin(world, site):
    """World position of the site's (0, 0, 0): the maze is centered on the world's x/z."""
    m = world.maze
    return (m.x - site.n // 2, m.y, m.z - site.n // 2)


def design(world, reroll, quiet=False):
    """Pick or regenerate the maze for a world. Saves the chosen seed."""
    m = world.maze
    if reroll or not m.seed:
        print(f"Generating {m.size}x{m.size} x {m.floors}-floor mazes and keeping the hardest that passes...")
        for _attempt in range(5):
            maze, stats, rejected = mz.best_of(maze_spec(m, random.randrange(1, 2**31)))
            if maze is None:
                reasons = sorted({r.split(" (")[0] for v in rejected.values() for r in v})
                sys.exit("No maze passed the checks. Most common problems: " + "; ".join(reasons[:4]))
            site = make_site(m, maze)
            issues = site.problems()
            if not issues:
                break
            print(f"  the best one failed the walk-through ({issues[0]}), trying another batch")
        else:
            sys.exit("No maze passed the walk-through check: " + "; ".join(issues))
        m.seed = maze.spec.seed
        print(f"  {len(rejected)} of the candidates failed the checks")
    else:
        maze = mz.generate(maze_spec(m))
        issues = mz.problems(maze)
        if issues:
            sys.exit("This maze seed no longer passes the checks: " + "; ".join(issues))
        site = make_site(m, maze)
        issues = site.problems()
        if issues:
            sys.exit("The built maze failed the walk-through check: " + "; ".join(issues))
    if quiet:
        return maze, site
    s = mz.stats(maze)
    print(
        f"  route {s.route_length} cells of {s.cells}, {s.route_forks} wrong turns along it, "
        f"{s.dead_ends} dead ends, {s.floor_changes} ladder climbs ({s.descents} going down)"
    )
    if s.rooms:
        print(
            f"  {s.rooms} rooms, {s.dead_end_rooms} of them dead ends; "
            f"{round(100 * s.early_share)}% of the wrong-turn load is in the first third of the route, "
            f"{round(100 * mz.late_share(maze))}% in the last"
        )
    if s.clues:
        print(f"  {s.clues} clues and {s.decoys} decoys ({m.theme})")
    print("  walk-through check passed: every cell, checkpoint and the finish room are reachable")
    return maze, site


def pack_options(world):
    m = world.maze
    return P.Options(
        outside_mode=world.gamemode,
        timer=m.timer,
        checkpoints=m.checkpoints,
        treasure=m.treasure,
        mobs=m.mobs,
        hot_cold=m.hot_cold,
        hint_delay=m.hint_delay,
        lost_visuals=m.lost_visuals,
        flair=m.flair,
        intro=m.intro,
        reading_pace=m.reading_pace,
        rescue_items=m.rescue_items,
        breadcrumbs=m.breadcrumbs,
        story=m.story,
        pet=m.pet,
        pet_name=m.pet_name,
    )


def world_dir(world):
    return S.data_dir(world.name) / "worlds" / world.name


def find_land(site):
    """A maze center with no ocean, river or lake under the footprint.

    Fresh worlds don't record a land spawn until someone joins, and the world
    center is often ocean, so check spots at sea level spiraling outward.
    """
    candidates = [(0, 0)] + [
        (round(r * dx), round(r * dz))
        for r in (160, 320, 480, 640)
        for dx, dz in ((1, 0), (0.7, 0.7), (0, 1), (-0.7, 0.7), (-1, 0), (-0.7, -0.7), (0, -1), (0.7, -0.7))
    ]
    fp = site.footprint
    for cx, cz in candidates:
        ox, oz = cx - site.n // 2, cz - site.n // 2
        S.send(f"tickingarea add {fp.x1 + ox} 0 {fp.z1 + oz} {fp.x2 + ox} 0 {fp.z2 + oz} mcworld_scout true")
        try:
            S.wait_loaded((fp.x2 + ox, 100, fp.z2 + oz))
            points = [
                ((x + ox, SEA_LEVEL, z + oz), "water")
                for x in (fp.x1, (fp.x1 + fp.x2) // 2, fp.x2)
                for z in (fp.z1, (fp.z1 + fp.z2) // 2, fp.z2)
            ]
            wet = [p for p, got in S.test_blocks(points).items() if got is None]
        finally:
            S.run(["tickingarea remove mcworld_scout"])
        if not wet:
            return cx, cz
        print(f"  ({cx}, {cz}) is in water, looking further out...")
    raise S.ServerError("couldn't find dry land near the world center; try a new world")


def tickingarea(site, origin, add=True):
    fp = site.footprint
    ox, _, oz = origin
    if add:
        return f"tickingarea add {fp.x1 + ox} 0 {fp.z1 + oz} {fp.x2 + ox} 0 {fp.z2 + oz} mcworld_maze true"
    return "tickingarea remove mcworld_maze"


def measure_ground(site, origin):
    """Median surface height across the build footprint."""
    ox, _, oz = origin
    fp = site.footprint
    xs = [fp.x1 + 2, (fp.x1 + fp.x2) // 2, fp.x2 - 2]
    zs = [fp.z1 + 2, (fp.z1 + fp.z2) // 2, fp.z2 - 2]
    heights = []
    for x in xs:
        for z in zs:
            col = [((x + ox, y, z + oz), "air") for y in range(160, -64, -1)]
            found = S.test_blocks(col)
            ground = [p[1] for p, name in found.items() if name and not NOT_GROUND.search(name)]
            if ground:
                heights.append(max(ground))
    if not heights:
        raise S.ServerError("couldn't find the ground")
    return int(statistics.median(heights))


def install_pack(world, pack):
    """Write the behavior and resource packs into the world. Returns True if the world's pack lists changed."""
    wd = world_dir(world)
    changed = False
    for kind, files, ref in (
        ("behavior", pack.render(), pack.pack_ref),
        ("resource", pack.resource_files(), pack.resource_ref),
    ):
        dest = wd / f"{kind}_packs" / PACK_DIR
        if dest.exists():
            shutil.rmtree(dest)
        for rel, text in files.items():
            f = dest / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
        refs_file = wd / f"world_{kind}_packs.json"
        refs = json.loads(refs_file.read_text()) if refs_file.exists() else []
        if ref not in refs:
            refs = [r for r in refs if r.get("pack_id") != ref["pack_id"]] + [ref]
            refs_file.write_text(json.dumps(refs, indent=2))
            changed = True
    return changed


def verify(site, origin, sample=400):
    """Read back ladders, clues, doorways and a random sample of blocks from the world."""
    ox, oy, oz = origin
    rng = random.Random(0)
    picks = [p for p, b in site.blocks.items() if b.startswith(("ladder", "wooden_door"))]
    picks += [p for _, p in site.markers]
    picks += [(site.entrance_x, 1, site.n), (site.exit_x, site.room_floor_y + 1, 0), site.chest]
    picks += rng.sample(sorted(site.blocks), min(sample, len(site.blocks)))
    # Water inside the sealed atrium flows wherever it likes, so skip that.
    picks = [p for p in picks if not (site.atrium_box and p in site.atrium_box)]
    checks = [((x + ox, y + oy, z + oz), site.block((x, y, z))) for x, y, z in dict.fromkeys(picks)]
    wrong = {p: got for p, got in S.test_blocks(checks).items() if got}
    return len(checks), wrong


def unknown_blocks(site, origin):
    """Block values in the plan that the server gives no answer for, found by comparing each with a spot in the loaded area."""
    ox, oy, oz = origin
    fp = site.footprint
    width = fp.x2 - fp.x1 + 1
    checks = [
        ((fp.x1 + ox + i % width, oy, fp.z1 + oz + i // width), value)
        for i, value in enumerate(sorted(set(site.blocks.values())))
    ]
    answered = S.test_blocks(checks, missing_ok=True)
    return [value for pos, value in checks if pos not in answered]


def build(world, server_cfg, reroll=False, quiet=False, full=False):
    S.CURRENT = world.name
    if world.blueprint:
        from . import house as H

        return H.build(world, server_cfg, full=full)
    m = world.maze
    if not m.enabled:
        print("This world has no maze or blueprint to build.")
        return
    maze, site = design(world, reroll, quiet)

    ensure_running(server_cfg, world)
    if (world_dir(world) / "db").exists():
        print(f"Saving a snapshot first: {B.take(world.name, 'prebuild').name}")
    if not (m.x or m.z or m.y):
        print("Looking for dry land...")
        m.x, m.z = find_land(site)
        print(f"  placing the maze at ({m.x}, {m.z})")
    ox, oz = m.x - site.n // 2, m.z - site.n // 2
    S.send(tickingarea(site, (ox, 0, oz)))
    S.wait_loaded((site.footprint.x2 + ox, 100, site.footprint.z2 + oz))
    if not m.y:
        print("Measuring the ground...")
        m.y = measure_ground(site, (ox, 0, oz))
        print(f"  ground is at y={m.y}")
    origin = (ox, m.y, oz)

    # Before the new seed is saved or the pack installed, so a bad block name leaves the world as it was.
    unknown = unknown_blocks(site, origin)
    if unknown:
        S.send(tickingarea(site, origin, add=False))
        sys.exit("The server doesn't know these blocks, so nothing was built: " + ", ".join(unknown))
    world.save()

    pack = P.Pack(site, origin, pack_options(world), world.name)
    install_pack(world, pack)
    # `reload` doesn't pick up new or changed function files, so restart.
    print("Restarting the server to load the maze pack...")
    start_world(server_cfg, world)
    S.send(tickingarea(site, origin))
    S.wait_loaded((site.footprint.x2 + ox, 100, site.footprint.z2 + oz))

    print(f"Building ({len(pack.build_parts)} parts)...")
    lines = S.run([f"function {p}" for p in pack.build_parts], timeout=300)
    errors = [l for l in lines if "ERROR" in l and "has no scores recorded" not in l]
    if errors:
        print("\n".join("   " + e for e in errors[:10]))
        sys.exit("The build reported errors.")
    checked, wrong = verify(site, origin)
    if wrong:
        for p, got in list(wrong.items())[:10]:
            print(f"   {p}: found {got}")
        sys.exit(f"{len(wrong)} of {checked} checked blocks didn't match the plan.")
    print(f"  read back {checked} blocks from the world; all match the plan")
    # The treasure room stays loaded so the rescue pet can be put back between runs.
    r = site.room_box
    room_area = f"tickingarea add {r.x1 + ox} 0 {r.z1 + oz} {r.x2 + ox} 0 {r.z2 + oz} mcworld_room"
    S.run(
        [
            "tickingarea remove mcworld_room",
            room_area,
            "function maze/setup",
            "function maze/new_maze",
            tickingarea(site, origin, add=False),
        ]
    )
    print(f"Maze built. Players spawn at the plaza at {pack.at(site.spawn)}.")


# --- server -----------------------------------------------------------------------


def start_world(server_cfg, world):
    """(Re)start a world's container with its current settings."""
    S.restart(world.name, C.server_env(server_cfg, world), world.port)
    apply_gamerules(world)
    ensure_lan_relay()


def ensure_running(server_cfg, world):
    env = C.server_env(server_cfg, world)
    f = S.env_file(world.name)
    if S.running(world.name) and f.exists() and f.read_text() == S.env_text(env):
        return
    print(f"Starting the {world.name!r} world (the very first start downloads the server, about a minute)...")
    start_world(server_cfg, world)


def apply_gamerules(world):
    S.run(C.gamerule_commands(world), name=world.name)


def connect_help(world):
    print(
        f"\nJoin {world.title or world.name!r} from the same Wi-Fi:\n"
        f"  Xbox:   Play > Friends tab > LAN Games\n"
        f"  iPhone: Play > Servers > Add Server, address {C.lan_ip()}, port {world.port}\n"
    )


# --- commands -----------------------------------------------------------------------


def cmd_new(args):
    server_cfg = C.load_server()
    name = args.name or C.random_name()
    world = C.WorldConfig(name=name, title=C.random_title()) if args.defaults else interview(name)
    if args.defaults:
        world.maze.layout = "rooms"
    if world.path.exists() and not args.force:
        sys.exit(f"{world.path.name} already exists. Pick another name or pass --force to replace it.")
    if world.maze.enabled:
        design(world, reroll=True)
        if args.map:
            print_maps(world, route=False)
        if not args.yes and not ask_yes("\nCreate this world and build the maze now?"):
            world.save()
            print(f"Saved {world.path.relative_to(DATA)}. Build it later with `blockyard use {world.name}` and `blockyard build`.")
            return
    if args.force and world_dir(world).exists():
        shutil.rmtree(world_dir(world))
    if args.blueprint:
        world.blueprint = args.blueprint
        world.maze.enabled = False
    world.save()
    server_cfg.world = world.name
    server_cfg.save()
    S.CURRENT = world.name
    ensure_running(server_cfg, world)
    if world.maze.enabled or world.blueprint:
        build(world, server_cfg, quiet=True)
    connect_help(world)


def cmd_build(args):
    server_cfg = C.load_server()
    world = C.load_world(S.CURRENT)
    build(world, server_cfg, reroll=args.reroll, full=args.full)


def cmd_up(args):
    server_cfg = C.load_server()
    # --all starts each world that has a server folder, one at a time, since they share the network and the LAN relay.
    names = PW.names() if args.all else [S.CURRENT]
    with PW.running(names, "starting"):
        for name in names:
            S.CURRENT = name  # building talks to the current world's console
            world = C.load_world(name)
            ensure_running(server_cfg, world)
            if world.maze.enabled and not (world_dir(world) / "behavior_packs" / PACK_DIR).exists():
                build(world, server_cfg)
            connect_help(world)


def cmd_restart(args):
    server_cfg = C.load_server()
    world = C.load_world(S.CURRENT)
    built = world.maze.enabled and (world_dir(world) / "behavior_packs" / PACK_DIR).exists()
    if built:
        # Gameplay switches (timer, hints, ...) live in the pack, so rewrite it
        # before the restart loads it.
        maze, site = design(world, reroll=False, quiet=True)
        m = world.maze
        origin = (m.x - site.n // 2, m.y, m.z - site.n // 2)
        install_pack(world, P.Pack(site, origin, pack_options(world), world.name))
    elif world.blueprint:
        from . import house as H

        H.install_tracker(world)
    print(f"Restarting the {world.name!r} world...")
    start_world(server_cfg, world)
    if built:
        S.run(["function maze/setup"])
    print("Server is up.")


def countdown_cancelled(seconds):
    """Wait out a stop warning, watching for the cancel flag. Returns whether the stop was called off."""
    flag = S.cancel_flag(os.getpid())
    try:
        for _ in range(seconds * 2):
            if flag.exists():
                return True
            time.sleep(0.5)
        return flag.exists()
    finally:
        flag.unlink(missing_ok=True)


def cmd_down(args):
    if args.cancel:
        if args.all:
            sys.exit("--cancel takes one world's name, not --all")
        PW.cancel(S.CURRENT)
        print(f"Called off the stop of {S.CURRENT!r}; the players are told it's staying up.")
        return
    names = S.running_worlds() if args.all else [S.CURRENT]
    with PW.running(names, "stopping"):
        running = [n for n in names if S.running(n)]
        for name in running:
            A.sync(name)
        if args.warn:  # every world with players on is warned at once, so they all wait out the same seconds
            playing = {n: A.online(A.load(n)) for n in running}
            for name, online in playing.items():
                if online:
                    print(f"Warning {', '.join(online)} on {name!r}...", flush=True)
                    S.send([f"say The server is stopping in {args.warn} seconds.", "title @a times 10 100 20",
                            f"title @a subtitle §eStopping in {args.warn} seconds", "title @a title §cServer stopping"],
                           name=name)
            if any(playing.values()):
                PW.warn(names, args.warn)
                print(f"Waiting {args.warn} seconds...", flush=True)
                if countdown_cancelled(args.warn):
                    for name, online in playing.items():
                        if online:
                            S.send(["say Never mind, the server is staying up.", "title @a times 10 60 20",
                                    "title @a subtitle §aThe server is staying up", "title @a title §aNever mind!"], name=name)
                    print("Cancelled; the server is staying up.", flush=True)
                    return
        for name in names:
            # The dashboard only snapshots while a world runs, so play since its last snapshot gets one now.
            if name in running and B.unsaved_play(name, A.load(name)):
                print(f"Saving a snapshot of {name!r} first: {B.take(name).name}", flush=True)
                B.prune(name)
            print(f"Stopping {name!r}...", flush=True)
            S.stop(name)
        from . import lan

        # The relay has nothing to pass on once every world is off; starting any world brings it back.
        if not S.running_worlds() and lan.installed():
            print("Stopping the LAN relay too.", flush=True)
            lan.uninstall()


def cmd_backup(args):
    world = S.CURRENT
    if args.list:
        snaps = B.snapshots(world)
        for p in snaps:
            print(f"  {p.name}")
        print(f"{len(snaps)} snapshots in {B.BACKUPS}")
        return
    if args.tag and not re.fullmatch(r"[a-z-]+", args.tag):
        sys.exit("Tags are lowercase letters and dashes, e.g. before-update.")
    p = B.take(world, args.tag)
    removed = B.prune(world)
    print(f"Saved {p}" + (f" (pruned {len(removed)} old ones)" if removed else ""))


def cmd_restore(args):
    server_cfg = C.load_server()
    world = C.load_world(S.CURRENT)
    src = B.BACKUPS / args.snapshot
    if not src.is_dir() or not args.snapshot.startswith(f"{world.name}-"):
        sys.exit(f"No snapshot {args.snapshot!r} for {world.name!r}; see `blockyard backup --list`.")
    if not args.yes and input(f"Replace the live {world.name!r} world with {args.snapshot}? Players get disconnected. [y/N] ").lower() != "y":
        return
    was_running = S.running(world.name)
    current = world_dir(world)
    if current.exists():
        print(f"Saving the current world first: {B.take(world.name, 'before-restore').name}")
    if was_running:
        S.stop(world.name)
    shutil.rmtree(current)
    shutil.copytree(src, current)
    print(f"Restored {args.snapshot}.")
    if was_running:
        start_world(server_cfg, world)
        if world.maze.enabled and (current / "behavior_packs" / PACK_DIR).exists():
            S.run(["function maze/setup"])
        print("Server is up.")


def cmd_dashboard(args):
    from . import dashboard as D

    if args.install or args.uninstall:
        launch_agent(DASHBOARD_AGENT, ["dashboard", "--no-open"], install=args.install)
        if args.install:
            print(f"Dashboard is running in the background at http://localhost:{D.PORT}/")
        return
    D.serve(open_browser=not args.no_open)


def cmd_preview(args):
    from . import preview

    for path in preview.run(args.blueprint, args.views, args.holiday):
        print(path.relative_to(DATA))


def cmd_lan(args):
    from . import lan

    if args.install:
        lan.install()
        print(f"LAN relay is running in the {lan.CONTAINER!r} container.")
    elif args.uninstall:
        lan.uninstall()
    else:
        lan.serve()


DASHBOARD_AGENT = "io.github.childish-sambino.blockyard.dashboard"


def ensure_lan_relay():
    """Every world's LAN discovery goes through the relay container, so make sure it's running."""
    from . import lan

    if not lan.installed():
        lan.install()


def launch_agent(label, mc_args, install):
    """Keep a `blockyard` command running in the background (restarted if it exits, started at login)."""
    import plistlib
    import subprocess

    plist = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{label}"], capture_output=True)
    for _ in range(60):  # bootout returns before the job has exited, and a bootstrap fails until it has
        if subprocess.run(["launchctl", "print", f"{domain}/{label}"], capture_output=True).returncode != 0:
            break
        time.sleep(0.5)
    if not install:
        plist.unlink(missing_ok=True)
        print(f"Removed {label}.")
        return
    log = DATA / "server" / "activity" / f"{mc_args[0]}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    plist.parent.mkdir(parents=True, exist_ok=True)
    plist.write_bytes(
        plistlib.dumps(
            {
                "Label": label,
                "ProgramArguments": [str(launcher()), *mc_args],
                "WorkingDirectory": str(DATA),
                "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin", "BLOCKYARD_HOME": str(DATA)},
                "RunAtLoad": True,
                "KeepAlive": True,
                "StandardOutPath": str(log),
                "StandardErrorPath": str(log),
            }
        )
    )
    subprocess.run(["launchctl", "enable", f"{domain}/{label}"], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", domain, str(plist)], check=True)
    print(f"Started {label} in the background (log: {log})")


def cmd_use(args):
    server_cfg = C.load_server()
    world = C.load_world(args.name)
    server_cfg.world = world.name
    server_cfg.save()
    print(f"Commands now act on {world.name!r} unless you pass -w. Start it with `blockyard up` if it isn't running.")


def cmd_list(args):
    current = C.load_server().world
    running = set(S.running_worlds())
    for name in C.worlds():
        w = C.load_world(name)
        if w.maze.enabled:
            kind = f"{w.maze.size}x{w.maze.size}x{w.maze.floors} maze, theme {w.maze.theme}"
        else:
            kind = f"house from {w.blueprint}" if w.blueprint else "no maze"
        state = "running" if name in running else "stopped"
        print(f"{'*' if name == current else ' '} {name:15} {state:8} port {w.port}  {w.gamemode}, {w.difficulty}, {kind}")


def cmd_status(args):
    if args.json:
        from . import dashboard as D

        out = PW.report(sync=True)
        out["dashboard"] = f"http://localhost:{D.PORT}/"
        print(json.dumps(out, indent=2))
        return
    running = S.running_worlds()
    if not running:
        print("No worlds are running. Start one with `blockyard up <world>`.")
    for name in running:
        connect_help(C.load_world(name))


def cmd_logs(args):
    import subprocess

    subprocess.run(["docker", "logs", "--tail", str(args.lines), *(["-f"] if args.follow else []), S.container()])


def cmd_cmd(args):
    lines = S.run([" ".join(args.command)])
    for line in lines[:-1]:
        print(line)


def cmd_builder(args):
    action = "remove" if args.remove else "add"
    S.run([f"tag {args.gamertag} {action} mz_builder"])
    print(f"{args.gamertag} {'is no longer' if args.remove else 'is now'} a builder (ignores the maze's Adventure mode).")


def cmd_intro(args):
    world = C.load_world(S.CURRENT)
    # Clearing the "seen this maze" tag brings everyone online back to the plaza for the intro.
    S.run([f"tag @a remove {P.seen_tag(world.maze.seed)}"])
    print("Replaying the intro for everyone online.")


def print_maps(world, route):
    maze = mz.generate(maze_spec(world.maze))
    legend = "Legend: E entrance, X exit, ^ ladder up, v ladder down, x both, o room, % scenery"
    print(legend + (", * route" if route else ""))
    for f in range(maze.spec.floors):
        print(f"\nFloor {f + 1}\n" + mz.floor_map(maze, f, show_route=route))


def cmd_map(args):
    world = C.load_world(S.CURRENT)
    if not world.maze.seed:
        sys.exit("This world's maze hasn't been generated yet.")
    print_maps(world, args.route)


def main(argv=None):
    p = argparse.ArgumentParser(prog="blockyard", description=__doc__)
    p.add_argument("--version", action="version", version=f"blockyard {__version__}")
    p.add_argument("-w", "--world", help="which world to act on (default: server.toml's, set with `blockyard use`)")
    sub = p.add_subparsers(dest="cmd", required=True)

    n = sub.add_parser("new", help="create a world (asks questions) and build its maze")
    n.add_argument("name", nargs="?")
    n.add_argument("--defaults", action="store_true", help="skip the questions")
    n.add_argument("--yes", action="store_true", help="don't ask before building")
    n.add_argument("--map", action="store_true", help="print floor maps before building")
    n.add_argument("--force", action="store_true", help="replace an existing world with this name")
    n.add_argument("--blueprint", help="build a house from blueprints/<name>.json instead of a maze")
    n.set_defaults(fn=cmd_new)

    b = sub.add_parser("build", help="(re)build the world's maze or house from its settings")
    b.add_argument("--reroll", action="store_true", help="generate a brand new maze")
    b.add_argument("--full", action="store_true",
                   help="house worlds: clear the whole lot and build everything, wiping what players built there")
    b.set_defaults(fn=cmd_build)

    for name, fn, text in (
        ("up", cmd_up, "start a world's server (others keep running)"),
        ("down", cmd_down, "stop a world's server"),
        ("restart", cmd_restart, "restart a world and apply edited settings"),
    ):
        sp = sub.add_parser(name, help=text)
        sp.add_argument("target", nargs="?", metavar="world", help="same as -w")
        if name == "up":
            sp.add_argument("--all", action="store_true", help="start every world that has a server folder")
        if name == "down":
            sp.add_argument("--all", action="store_true", help="stop every running world")
            sp.add_argument("--warn", type=int, default=0, metavar="SECONDS",
                            help="if anyone is playing, warn them in game and wait this long first")
            sp.add_argument("--cancel", action="store_true",
                            help="call off a stop that is still warning players in game")
        sp.set_defaults(fn=fn)
    st = sub.add_parser("status", help="show which worlds are running and how to join")
    st.add_argument("--json", action="store_true", help="every world with who's on and any run in progress, as JSON")
    st.set_defaults(fn=cmd_status)
    sub.add_parser("list", help="list worlds").set_defaults(fn=cmd_list)

    u = sub.add_parser("use", help="pick the world commands act on by default")
    u.add_argument("name")
    u.set_defaults(fn=cmd_use)

    m = sub.add_parser("map", help="print the maze floor by floor")
    m.add_argument("target", nargs="?", metavar="world", help="same as -w")
    m.add_argument("--route", action="store_true", help="show the solution (spoilers!)")
    m.set_defaults(fn=cmd_map)

    lg = sub.add_parser("logs", help="show server logs")
    lg.add_argument("-n", "--lines", type=int, default=50)
    lg.add_argument("-f", "--follow", action="store_true")
    lg.set_defaults(fn=cmd_logs)

    c = sub.add_parser("cmd", help="run a server console command, e.g. blockyard cmd time set day")
    c.add_argument("command", nargs=argparse.REMAINDER)
    c.set_defaults(fn=cmd_cmd)

    sub.add_parser("intro", help="replay the intro for everyone online").set_defaults(fn=cmd_intro)

    bk = sub.add_parser("backup", help="save a snapshot of the live world (safe while playing)")
    bk.add_argument("--list", action="store_true", help="list snapshots instead")
    bk.add_argument("--tag", help="label to keep this snapshot forever, e.g. before-update")
    bk.set_defaults(fn=cmd_backup)

    rs = sub.add_parser("restore", help="replace the live world with a snapshot (saves the current one first)")
    rs.add_argument("snapshot")
    rs.add_argument("--yes", action="store_true")
    rs.set_defaults(fn=cmd_restore)

    d = sub.add_parser("dashboard", help="open a page showing who's playing, where, and what they built")
    d.add_argument("--no-open", action="store_true", help="don't open the browser")
    d.add_argument("--install", action="store_true", help="keep it running in the background (also takes hourly snapshots)")
    d.add_argument("--uninstall", action="store_true", help="stop the background dashboard")
    d.set_defaults(fn=cmd_dashboard)

    pv = sub.add_parser("preview", help="render a house blueprint's floor plans and camera views without building it")
    pv.add_argument("blueprint")
    pv.add_argument("views", nargs="*", help="only these views (default: all)")
    pv.add_argument("--holiday", action="store_true", help="with the holiday lights and pieces up")
    pv.set_defaults(fn=cmd_preview)

    ln = sub.add_parser("lan", help="share LAN discovery between worlds so the Xbox lists them all (runs in the background)")
    ln.add_argument("--install", action="store_true")
    ln.add_argument("--uninstall", action="store_true")
    ln.set_defaults(fn=cmd_lan)

    bl = sub.add_parser("builder", help="let a player ignore the maze's Adventure mode, e.g. to edit it")
    bl.add_argument("gamertag")
    bl.add_argument("--remove", action="store_true")
    bl.set_defaults(fn=cmd_builder)

    args = p.parse_args(argv)
    S.CURRENT = getattr(args, "target", None) or args.world or C.load_server().world
    try:
        args.fn(args)
    except (S.ServerError, ValueError, FileNotFoundError) as e:
        sys.exit(f"error: {e}")
    except KeyboardInterrupt:
        sys.exit(130)
