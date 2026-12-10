import fcntl
import http.client
import json
import subprocess
import shutil
import os
import math
import socket
import struct
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _home  # noqa: E402,F401  (first, so the data dir is a temp folder)
from mcworld import activity as A  # noqa: E402
from mcworld import backup as B  # noqa: E402
from mcworld import changes as CH  # noqa: E402
from mcworld import config as C  # noqa: E402
from mcworld import lan  # noqa: E402
from mcworld import layout as L  # noqa: E402
from mcworld import pack as P  # noqa: E402
from mcworld import world as W  # noqa: E402
from mcworld import cli  # noqa: E402
from mcworld import dashboard as D  # noqa: E402
from mcworld import power  # noqa: E402
from mcworld.dashboard import Dashboard, Maze, request_ok  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_maze import best, full_site  # noqa: E402


def stamp(minute, second=0):
    return f"2026-11-16T15:{minute:02d}:{second:02d}.123456789Z"


JS = Path(__file__).resolve().parent / "js"


class ActivityLog(unittest.TestCase):
    def test_server_log_lines_become_events(self):
        lines = [
            "2026-11-16T15:12:48.390290928Z [2026-11-16 15:12:48:389 INFO] Player connected: PixelPilot, xuid: 2535400000000001",
            '2026-11-16T15:20:01.307000000Z [2026-11-16 15:20:01:307 WARN] [Scripting] MZ {"e":"finish","n":"Blue Fox 7","secs":1046,"best":1046}',
            "2026-11-16T15:30:00.000000000Z [2026-11-16 15:30:00:000 INFO] Server stop requested.",
            "2026-11-16T15:30:00.000000000Z [2026-11-16 15:30:00:000 INFO] Running AutoCompaction...",
            "2026-11-16T15:30:00.000000000Z [2026-11-16 15:30:00:000 WARN] [Scripting] MZ {broken",
        ]
        events = [A.parse_line(line) for line in lines]
        self.assertEqual(events[0], {"ts": "2026-11-16T15:12:48.390290928Z", "e": "join", "n": "PixelPilot"})
        self.assertEqual(events[1]["n"], "Blue Fox 7")
        self.assertEqual(events[1]["secs"], 1046)
        self.assertEqual(events[2]["e"], "server_stop")
        self.assertEqual(events[3:], [None, None])

    def test_a_server_stop_ends_everyone_s_session(self):
        events = [
            {"ts": stamp(0), "e": "join", "n": "a"},
            {"ts": stamp(1), "e": "join", "n": "b"},
            {"ts": stamp(2), "e": "leave", "n": "a"},
            {"ts": stamp(3), "e": "join", "n": "a"},
            {"ts": stamp(9), "e": "server_stop"},
            {"ts": stamp(12), "e": "join", "n": "b"},
        ]
        self.assertEqual(A.online(events), ["b"])
        self.assertEqual([end for _, _, end in A.sessions(events)], [stamp(2), stamp(9), stamp(9), None])

    def test_a_player_dropped_without_a_leave_line_is_only_online_once(self):
        # Kicked twice by restarts that logged no stop, then back: one of them, and earlier sessions
        # end when the server came back up or when they joined again.
        lines = [
            "2026-11-21T18:28:55.000000000Z [2026-11-21 18:28:55:000 INFO] Player connected: Blue Fox 7, xuid: 1",
            "2026-11-21T18:38:01.000000000Z [2026-11-21 18:38:01:000 INFO] Server started.",
            "2026-11-21T18:43:33.000000000Z [2026-11-21 18:43:33:000 INFO] Player connected: Blue Fox 7, xuid: 1",
            "2026-11-21T19:27:54.000000000Z [2026-11-21 19:27:54:000 INFO] Player connected: Blue Fox 7, xuid: 1",
        ]
        events = [A.parse_line(line) for line in lines]
        self.assertEqual(A.online(events), ["Blue Fox 7"])
        self.assertEqual([end for _, _, end in A.sessions(events)],
                         ["2026-11-21T18:38:01.000000000Z", "2026-11-21T19:27:54.000000000Z", None])

    def test_the_common_areas_switch_follows_what_the_world_last_reported(self):
        self.assertIsNone(A.common_build([{"e": "join", "n": "A", "ts": "t1"}]))  # no lots: nothing to switch
        events = [{"e": "plots", "n": 3, "ts": "t1"}]  # a script from before the switch reports no setting: closed
        self.assertIs(A.common_build(events), False)
        events.append({"e": "common_build", "on": True, "ts": "t2"})
        self.assertIs(A.common_build(events), True)
        events.append({"e": "plots", "n": 3, "common": True, "ts": "t3"})  # a restart reports it again
        self.assertIs(A.common_build(events), True)
        self.assertEqual([f["text"] for f in A.feed(events)], ["Everyone can build in the common areas"])

    def test_building_is_grouped_by_player_place_and_time(self):
        events = []
        # A tower of 60 gold blocks over a couple of minutes.
        for i in range(60):
            events.append({"ts": stamp(0, i * 2 % 60) if i < 30 else stamp(1, i * 2 % 60), "e": "place", "n": "a", "b": "gold_block", "x": 100, "y": 70 + i, "z": 5})
        # Someone else builds at the same time somewhere else.
        events += [{"ts": stamp(1, s), "e": "place", "n": "b", "b": "oak_planks", "x": -40, "y": 64, "z": 9} for s in range(10)]
        # The first player knocks a few blocks out later, then builds far away.
        events += [{"ts": stamp(3, s), "e": "break", "n": "a", "b": "gold_block", "x": 100, "y": 70 + s, "z": 5} for s in range(3)]
        events += [{"ts": stamp(4, s), "e": "place", "n": "a", "b": "glass", "x": 400, "y": 70, "z": 400} for s in range(5)]
        # And comes back to the tower after a long break: a new build.
        events += [{"ts": stamp(20, s), "e": "place", "n": "a", "b": "gold_block", "x": 100, "y": 131, "z": 5} for s in range(2)]
        groups = A.builds(events)
        summary = [(g["n"], g["placed"], g["broken"]) for g in groups]
        self.assertEqual(
            summary,
            [
                ("a", {"gold_block": 60}, {"gold_block": 3}),
                ("b", {"oak_planks": 10}, {}),
                ("a", {"glass": 5}, {}),
                ("a", {"gold_block": 2}, {}),
            ],
        )
        self.assertEqual((groups[0]["lo"], groups[0]["hi"]), ([100, 70, 5], [100, 129, 5]))

    def test_sync_only_appends_lines_newer_than_the_last_one(self):
        log = [
            "2026-11-16T15:00:00.000000001Z [x INFO] Player connected: a, xuid: 1",
            "2026-11-16T15:00:05.000000000Z [x INFO] Player disconnected: a, xuid: 1",
        ]
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(A, "ROOT", Path(d)), \
                    mock.patch.object(A.S, "running", return_value=True), mock.patch("subprocess.run") as run:
                run.return_value = mock.Mock(stdout="\n".join(log), stderr="")
                self.assertEqual(A.sync("house"), 2)
                self.assertIn("mc-house", run.call_args[0][0])
                # docker's --since is inclusive, so the last line comes back again with a new one.
                run.return_value = mock.Mock(stdout=log[1] + "\n2026-11-16T15:01:00.000000000Z [x INFO] Player connected: b, xuid: 2", stderr="")
                self.assertEqual(A.sync("house"), 1)
                self.assertIn("--since", run.call_args[0][0])
                self.assertEqual([e["n"] for e in A.load("house")], ["a", "a", "b"])
                # Each world keeps its own log.
                self.assertEqual(A.load("maze"), [])

    def test_sync_holds_the_world_s_lock_while_it_reads_the_log(self):
        def docker_logs(*args, **kwargs):
            # Dashboards, `status --json` and `down` all sync: a second one has to wait for this one.
            with open(A.folder("house") / ".sync.lock", "w") as other:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return mock.Mock(stdout="", stderr="")

        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(A, "ROOT", Path(d)), mock.patch.object(A.S, "running", return_value=True), \
                    mock.patch("subprocess.run", side_effect=docker_logs) as run:
                A.sync("house")
            run.assert_called_once()


def run_script(script, harness):
    """Run a pack's real main.js in Node against tests/js/fake_server.mjs; returns the harness's JSON."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        server = d / "node_modules" / "@minecraft" / "server"
        server.mkdir(parents=True)
        (server / "package.json").write_text('{"name": "@minecraft/server", "type": "module", "main": "index.mjs"}')
        (server / "index.mjs").write_text((JS / "fake_server.mjs").read_text())
        (d / "main.mjs").write_text(script)
        (d / harness).write_text((JS / harness).read_text())
        config_line = next(line for line in script.splitlines() if line.startswith("const CONFIG"))
        env = {**os.environ, "MZ_CONFIG": config_line.removeprefix("const CONFIG = ").rstrip(";")}
        out = subprocess.run(["node", harness, "main.mjs"], cwd=d, env=env, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


class Plots(unittest.TestCase):
    """Lots along the street go to newcomers in the order they arrive; then only the owner builds there,
    and only the admins build anywhere outside the lots."""

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_newcomers_claim_lots_and_only_owners_build_in_them(self):
        lots = [{"area": [x, 0, x + 9, 9], "label": color, "sign": [x + 4, 2, 11]} for x, color in ((0, "blue"), (10, "lime"), (20, "orange"))]
        files, _ = P.tracker_files("street", lots, ["Admin"])
        r = run_script(files["scripts/main.js"], "plots.mjs")
        self.assertIn("blue border is yours", r["welcome"][0])
        self.assertIn("lime border is yours", r["secondWelcome"][0])
        self.assertEqual(r["adminChat"], [])  # admins don't take a lot
        self.assertEqual(r["breakOwn"], "allowed")
        self.assertIn("First's lot", r["breakOthers"])
        # Placing is stopped at the right-click, on the clicked block or the one beside the clicked face.
        self.assertIn("First's lot", r["placeOthers"])
        self.assertIn("First's lot", r["placeAcrossTheLine"])
        self.assertIn("First's lot", r["sneakPlaceOnDoor"])
        self.assertIn("waiting for a new neighbor", r["placeEmptyLot"])
        for allowed in ("placeOwn", "adminBreaks", "adminPlacesOpenLand", "openDoorInOthers", "openDoorHoldingStone", "openGateOnOpenLand"):
            self.assertEqual(r[allowed], "allowed", allowed)
        # Outside the lots, only the admins build.
        for refused in ("placeOpenLand", "breakOpenLand", "placeOffTheirLot"):
            self.assertIn("only build on your own lot", r[refused], refused)
        self.assertIn("First's lot", r["pourIntoOthers"])
        self.assertIn("First's lot", r["entering"])
        self.assertIn("Leaving First's lot", r["leaving"])
        # A restart keeps the claims: no second welcome, and the last lot goes to the next newcomer.
        self.assertEqual(r["firstChatAfterRestart"], 1)
        self.assertIn("orange border is yours", r["thirdWelcome"][0])
        self.assertIn("First's lot", r["breakAfterRestart"])
        # Each mailbox shows its owner on both faces, catching up once its chunk loads, and is waxed.
        signs = r["signs"]
        self.assertIn("Waiting for", signs["beforeAnyone"])
        self.assertEqual(signs["first"], {"Front": "§lFirst", "Back": "§lFirst"})
        self.assertEqual(signs["second"]["Front"], "§lSecond")
        self.assertTrue(signs["waxed"])
        # The dashboard's switch opens the common areas to everyone, lots stay their owners', and it lasts a restart.
        c = r["common"]
        self.assertEqual(set(c["startedClosed"]), {False})
        self.assertEqual([c["placeOpenLand"], c["breakOpenLand"], c["afterRestart"]], ["allowed"] * 3)
        self.assertIn("First's lot", c["breakOthersLot"])
        self.assertTrue(c["reportedOpen"])
        self.assertIn("only build on your own lot", c["closed"])
        self.assertEqual(c["events"], [True, False])
        self.assertEqual(len(c["told"]), 2)

    def test_newcomers_past_the_last_lot_get_new_ones_west_along_the_street_up_to_the_cap(self):
        lots = [{"area": [x, 0, x + 9, 9], "label": color} for x, color in ((0, "blue"), (-10, "lime"))]
        grow = {"max": 4, "width": 10, "east": -101, "y": -61, "colors": ["cyan", "pink"],
                "rows": [{"z": [0, 9], "curb": 12, "sign": 8, "barrel": 2}, {"z": [50, 59], "curb": 47, "sign": 0, "barrel": 3}],
                "street": [[13, 15, "smooth_stone"], [20, 40, "gray_concrete"]]}
        files, _ = P.tracker_files("street", lots, [], grow)
        r = run_script(files["scripts/main.js"], "grow.mjs")
        # The first two take the blueprints' lots; the next two get new lots across the street from each
        # other, west of the last; the fifth is past the cap and gets none.
        w = r["welcomes"]
        self.assertIn("blue border", w[0])
        self.assertIn("lime border", w[1])
        self.assertIn("cyan border", w[2])
        self.assertIn("pink border", w[3])
        self.assertEqual(w[4], "")
        self.assertIn("C's lot", r["thirdsLotGuarded"])
        self.assertIn("D's lot", r["fourthsLotGuarded"])
        # Until the ground there loads, they're only kept loaded; then each is built once.
        self.assertEqual(r["commandsBeforeLoaded"], ["tickingarea add -110 0 0 -101 0 40 mz_lot_2 true",
                                                     "tickingarea add -110 0 13 -101 0 59 mz_lot_3 true"])
        built = r["commands"]
        for c in ("fill -110 -61 20 -101 -61 40 gray_concrete", "fill -110 -61 0 -101 -61 0 cyan_concrete",
                  "fill -110 -61 59 -101 -61 59 pink_concrete", 'setblock -109 -58 12 standing_sign ["ground_sign_direction"=8]',
                  'setblock -109 -59 47 barrel ["facing_direction"=3]', "setblock -98 -56 12 lantern",
                  "tickingarea remove mz_lot_2", "tickingarea remove mz_lot_3"):
            self.assertIn(c, built)
        self.assertEqual([built.count(f"tickingarea remove mz_lot_{i}") for i in (2, 3)], [1, 1])
        after = r["afterRestart"]
        self.assertIn("C's lot", after["guarded"])
        self.assertEqual(after["chats"], [1, 1, 1, 1, 0])
        self.assertEqual(after["commands"], [])


class Leaderboard(unittest.TestCase):
    def setUp(self):
        maze = best("f1", 12, 3)
        self.site = full_site(maze)
        self.pack = P.Pack(self.site, (100, 64, 100), P.Options(), "test")
        self.files = self.pack.render()

    def test_finishing_hands_the_time_to_the_script_which_keeps_it_under_the_player_s_name(self):
        finish = self.files["functions/maze/finish.mcfunction"]
        self.assertIn("scriptevent mz:finish", finish)
        # Scores kept on the player entity show as "Player Offline" once they leave.
        everything = "".join(self.files.values())
        self.assertNotRegex(everything, r"scoreboard players \S+ @s mz_best")
        setup = self.files["functions/maze/setup.mcfunction"]
        self.assertIn(f"scoreboard objectives setdisplay sidebar {P.BOARD} ascending", setup)
        script = self.files["scripts/main.js"]
        self.assertIn("obj.setScore(player.name, secs)", script)

    def run_script(self, harness):
        return run_script(self.files["scripts/main.js"], harness)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_board_goes_blank_while_anyone_is_in_the_maze(self):
        # Floating names show through walls, so a lit board would be readable from inside the maze.
        result = self.run_script("board.mjs")
        self.assertEqual(result["during"], "")
        self.assertIn("Old Hand", result["after"])

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_a_first_finish_lands_on_the_board(self):
        # The real script, in Node, against a scoreboard that throws for names it hasn't seen,
        # which is what the server does for anyone who has never finished this maze.
        result = self.run_script("finish.mjs")
        self.assertIsNone(result["error"])
        finish = [e for e in result["events"] if e["e"] == "finish"]
        self.assertEqual(finish, [{"e": "finish", "n": "Newcomer", "secs": 848, "best": 848}])
        self.assertEqual(result["board"], {"Old Hand": 700, "Newcomer": 848})

    def test_the_script_is_loaded_with_its_settings_and_the_board_stands_outside_the_maze(self):
        manifest = json.loads(self.files["manifest.json"])
        self.assertIn("script", [m["type"] for m in manifest["modules"]])
        self.assertIn({"module_name": "@minecraft/server", "version": P.SCRIPT_API}, manifest["dependencies"])
        # The board's floating text needs a resource pack, or consoles draw nothing for it.
        rp = self.pack.resource_files()
        self.assertIn(self.pack.resource_ref["pack_id"], [d.get("uuid") for d in manifest["dependencies"]])
        server_side = json.loads(self.files["entities/floating_text.json"])["minecraft:entity"]
        client_side = json.loads(rp["entity/floating_text.entity.json"])["minecraft:client_entity"]
        self.assertEqual(server_side["description"]["identifier"], client_side["description"]["identifier"])
        self.assertTrue(server_side["components"]["minecraft:nameable"]["always_show"])
        self.assertIn(f'"{P.FLOATING_TEXT_ID}"', self.files["scripts/main.js"])
        config_line = next(line for line in self.files["scripts/main.js"].splitlines() if line.startswith("const CONFIG"))
        config = json.loads(config_line.removeprefix("const CONFIG = ").rstrip(";"))
        b = config["board"]
        rel = (int(b["x"]) - 100, int(b["y"]) - 64, int(b["z"]) - 100)
        # Inside the zone it would flip people to Adventure; inside the maze it would block a corridor.
        self.assertNotIn(rel, self.site.zone)
        self.assertNotIn(rel, self.site.maze_box)


class MazeHints(unittest.TestCase):
    def setUp(self):
        self.maze = best("f1", 12, 3)
        self.site = full_site(self.maze)
        self.m = Maze("t", self.maze, self.site, (1000, 60, -500))

    def at(self, cell):
        s = self.site
        return (1000 + s.cell_x(cell[0]) + s.W / 2, 60 + s.H * cell[2] + 1, -500 + s.cell_x(cell[1]) + s.W / 2)

    def test_hints_turn_relative_to_where_the_player_faces(self):
        route = self.maze.solution
        i = next(i for i in range(len(route) - 1) if route[i][2] == route[i + 1][2])
        (ax, az, _), (bx, bz, _) = route[i], route[i + 1]
        # Bedrock yaw: 0 faces +z (south), 90 faces -x (west).
        toward = math.degrees(math.atan2(-(bx - ax), bz - az))
        here = self.at(route[i])
        self.assertEqual(self.m.hint(*here, toward), "Keep going straight")
        self.assertEqual(self.m.hint(*here, toward + 180), "Turn around")
        # Turning right puts the way ahead on your left.
        self.assertEqual(self.m.hint(*here, toward + 90), "Turn left")
        self.assertEqual(self.m.hint(*here, toward - 90), "Turn right")

    def test_off_the_route_the_hint_leads_back_and_the_trail_stays_in_the_corridors(self):
        route = set(self.maze.solution)
        stray = next(c for c in self.maze.adj if c not in route and c[2] == 0)
        self.assertTrue(self.m.hint(*self.at(stray), 0).startswith("This way leads nowhere."))
        path = self.m.way_ahead(*self.at(stray), steps=10_000)
        self.assertIn(path[-1], route)
        for a, b in zip(path, path[1:]):
            self.assertIn(b, self.maze.adj[a])
        points = self.m.trail(*self.at(self.maze.solution[0]))
        self.assertGreater(len(points), 12)
        for x, y, z in points:
            block = self.site.block((int(x) - 1000, int(y) - 60, math.floor(z) + 500))
            self.assertTrue(L.is_passable(block), (x, y, z, block))


class MazeProgress(unittest.TestCase):
    def test_progress_follows_the_route_and_wrong_branches_report_where_they_split_off(self):
        maze = best("belts", 12, 3)
        site = full_site(maze)
        m = Maze("t", maze, site, (1000, 60, -500))
        route = maze.solution

        def at(cell):
            x, y, z = site.feet(cell)
            return (x + 1000 + 0.5, y + 60, z - 500 + 0.5)

        self.assertEqual(m.progress(*at(route[0])), {"pct": 0, "floor": 1, "on_route": True})
        half = route[len(route) // 2]
        self.assertEqual(m.progress(*at(half))["pct"], round(100 * (len(route) // 2) / (len(route) - 1)))
        # A dead end hanging off the route reports the fork it leads away from.
        on_route = set(route)
        fork, branch = next((c, nb) for c in route[1:-1] for nb in maze.adj[c] if nb not in on_route)
        got = m.progress(*at(branch))
        self.assertEqual(got["pct"], round(100 * route.index(fork) / (len(route) - 1)))
        self.assertFalse(got["on_route"])
        # Outside the maze there's no progress, and the plaza is named.
        sx, sy, sz = site.spawn
        self.assertIsNone(m.progress(sx + 1000, sy + 60, sz - 500))
        self.assertEqual(m.describe(sx + 1000, sy + 60, sz - 500), "at the plaza")


class Snapshots(unittest.TestCase):
    def test_pruning_keeps_recent_daily_and_tagged_snapshots(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(B, "BACKUPS", Path(d)):
            start = datetime(2026, 11, 1, 0, 30)
            names = []
            # Five days of hourly snapshots, one tagged before a rebuild.
            for h in range(5 * 24):
                t = start + timedelta(hours=h)
                name = f"w-{t:%Y%m%d-%H%M%S}" + ("-prebuild" if h == 7 else "")
                (Path(d) / name).mkdir()
                names.append(name)
            (Path(d) / "other-20261101-003000").mkdir()  # another world's snapshot is left alone
            B.prune("w")
            left = sorted(p.name for p in Path(d).iterdir())
            kept = [n for n in left if n.startswith("w-")]
            self.assertIn(names[7], kept)
            self.assertEqual(kept[-B.KEEP_RECENT:], names[-B.KEEP_RECENT:])
            # The newest of each of the five days survives.
            for day in range(1, 6):
                self.assertIn(max(n for n in names if n.startswith(f"w-202611{day:02d}")), kept)
            self.assertEqual(len(kept), B.KEEP_RECENT + 1 + 3)  # recent, tagged, newest of days 1-3
            self.assertIn("other-20261101-003000", left)


class FakeWorld:
    """Just enough of world.World for the diff: sections of 4096 block names."""

    def __init__(self, sections):
        self.sections = sections

    def subchunk_keys(self):
        return list(self.sections)

    def raw_subchunk(self, key):
        s = self.sections.get(key)
        return None if s is None else "|".join(s).encode()

    def subchunk(self, cx, sy, cz):
        return self.sections[(cx, sy, cz)]


def section(fill="air", **blocks):
    out = [fill] * 4096
    for spec, name in blocks.items():
        x, y, z = (int(v) for v in spec.removeprefix("p").split("_"))
        out[(x * 16 + z) * 16 + y] = name
    return out


class Changes(unittest.TestCase):
    def test_player_changes_are_found_and_the_world_s_own_churn_is_not(self):
        before = FakeWorld({(0, 4, 0): section("stone"), (1, 4, 0): section(), (5, 4, 5): section("dirt")})
        tower = {f"p3_{y}_3": "gold_block" for y in range(10)}
        after_ground = section("stone", **tower, p0_0_0="air")
        after = FakeWorld({
            (0, 4, 0): after_ground,
            (1, 4, 0): section(p2_2_2="water", p3_3_3="flowing_water"),  # flowing water isn't a build
            (5, 4, 5): section("grass_block"),  # grass spreading over dirt isn't either
            (9, 4, 9): section("cobblestone"),  # newly explored land has nothing to compare with
        })
        found = CH.diff(before, after)
        self.assertEqual(len(found), 11)
        self.assertEqual(found[(3, 64 + 5, 3)], ("stone", "gold_block"))
        self.assertEqual(found[(0, 64, 0)], ("stone", "air"))
        clusters = CH.clusters(found)
        self.assertEqual(len(clusters), 1)
        self.assertEqual(clusters[0]["added"], {"gold_block": 10})
        self.assertEqual(clusters[0]["removed"], {"stone": 1})
        # Changes inside the maze can be left out.
        self.assertEqual(CH.diff(before, after, ignore=lambda x, y, z: x < 8), {})


class WorldReader(unittest.TestCase):
    def test_a_section_decodes_with_x_z_y_order_and_packed_palette_indexes(self):
        def nbt_string(s):
            b = s.encode()
            return struct.pack("<H", len(b)) + b

        def palette_entry(name):
            body = b"\x08" + nbt_string("name") + nbt_string(name) + b"\x03" + nbt_string("version") + struct.pack("<i", 1) + b"\x00"
            return b"\x0a" + nbt_string("") + body

        names = ["air", "stone", "gold_block"]
        want = ["air"] * 4096
        want[(1 * 16 + 2) * 16 + 3] = "gold_block"  # x=1, z=2, y=3
        want[(15 * 16 + 15) * 16 + 15] = "stone"
        bits, per_word = 2, 16
        words = [0] * (4096 // per_word)
        for i, n in enumerate(want):
            words[i // per_word] |= names.index(n) << ((i % per_word) * bits)
        raw = bytes([9, 1, 4, bits << 1]) + struct.pack(f"<{len(words)}I", *words)
        raw += struct.pack("<i", len(names)) + b"".join(palette_entry(n) for n in names)
        sub_y, blocks = W.decode_subchunk(raw)
        self.assertEqual(sub_y, 4)
        self.assertEqual(blocks, want)


class StaticFiles(unittest.TestCase):
    def test_only_the_page_assets_under_static_are_served(self):
        css, kind = D.static_file("ui.css")
        self.assertIn(b"--lapis", css)
        self.assertEqual(kind, "text/css; charset=utf-8")
        self.assertEqual(D.static_file("fonts/pixelify-sans.woff2")[1], "font/woff2")
        for path in ("../dashboard.py", "../../server.toml", "fonts/OFL-pixelify-sans.txt", "nope.css", "/etc/passwd"):
            self.assertIsNone(D.static_file(path), path)


class DashboardGuard(unittest.TestCase):
    """Changes start and stop servers and send things to players, so only the dashboard page itself may send them."""

    ok = {"Host": "localhost:8766", "X-Blockyard": "1", "Origin": "http://localhost:8766"}

    def test_the_page_itself_is_allowed(self):
        self.assertTrue(request_ok(self.ok))
        self.assertTrue(request_ok({"Host": "127.0.0.1:8766", "X-Blockyard": "1"}))  # same-origin fetch, no Origin

    def test_cross_site_and_rebound_requests_are_refused(self):
        for change in ({"X-Blockyard": None}, {"Origin": "http://evil.example:8766"}, {"Origin": "null"},
                       {"Host": "evil.example:8766"}, {"Host": None}):
            headers = {k: v for k, v in {**self.ok, **change}.items() if v is not None}
            self.assertFalse(request_ok(headers), change)

    def test_every_route_refuses_a_foreign_host_and_posts_need_the_header(self):
        from http.server import ThreadingHTTPServer

        dash = mock.Mock()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), D.make_handler(dash))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        def status(method, path, host, extra=None):
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
            try:
                conn.request(method, path, body=b"{}" if method == "POST" else None, headers={"Host": host, **(extra or {})})
                return conn.getresponse().status
            finally:
                conn.close()

        for path in ("/", "/api/worlds", "/api/state", "/static/ui.css"):
            self.assertEqual(status("GET", path, "evil.example:8766"), 403, path)
        for path in ("/api/action", "/api/snapshot", "/api/power", "/api/common_build"):
            self.assertEqual(status("POST", path, "localhost:8766"), 403, path)  # no X-Blockyard
            self.assertEqual(status("POST", path, "evil.example:8766", {"X-Blockyard": "1"}), 403, path)
        dash.assert_not_called()
        self.assertEqual(dash.mock_calls, [])
        self.assertEqual(status("GET", "/static/ui.css", "localhost:8766"), 200)  # the guard isn't refusing everything


def local_stamp(hour, minute):
    """Docker's UTC log stamp for a local time on Nov 16, 2026, to line up with snapshot names (local time)."""
    t = datetime(2026, 11, 16, hour, minute).astimezone().astimezone(timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


class WorldPower(unittest.TestCase):
    """The page switches each world on and off by running `blockyard up` and `blockyard down` in the background."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        for patch in (mock.patch.object(B, "BACKUPS", self.dir), mock.patch.object(power, "DIR", self.dir / "power"), mock.patch.object(power, "LOG", self.dir / "power.log"),
                      mock.patch("mcworld.server.running", return_value=True),
                      mock.patch("mcworld.server.cancel_flag", lambda pid: self.dir / f"cancel-stop-{pid}")):
            patch.start()
            self.addCleanup(patch.stop)
        (self.dir / "w-20261116-150000").mkdir()  # the newest snapshot, taken at 3 PM

    def down(self, events, warn=0, still_running=("x",)):
        """Run `blockyard down w` with `still_running` left up afterward. Returns the take, send, sleep and lan.uninstall mocks."""
        with mock.patch("mcworld.cli.A.sync"), mock.patch("mcworld.cli.A.load", return_value=events), \
                mock.patch("mcworld.cli.S.send") as send, mock.patch("mcworld.cli.S.stop") as stop, \
                mock.patch("mcworld.cli.B.take") as take, mock.patch("mcworld.cli.time.sleep") as sleep, \
                mock.patch("mcworld.cli.S.running_worlds", return_value=list(still_running)), \
                mock.patch("mcworld.lan.installed", return_value=True), mock.patch("mcworld.lan.uninstall") as relay_off, \
                mock.patch("mcworld.cli.S.CURRENT", "w"), mock.patch("builtins.print"):
            cli.cmd_down(mock.Mock(all=False, warn=warn, cancel=False))
        stop.assert_called_once_with("w")
        return take, send, sleep, relay_off

    def test_the_lan_relay_stops_with_the_last_world_and_not_before(self):
        self.down([], still_running=("x",))[3].assert_not_called()
        self.down([], still_running=())[3].assert_called_once_with()

    def test_stopping_snapshots_only_when_someone_played_since_the_newest_snapshot(self):
        before = [{"ts": local_stamp(14, 10), "e": "join", "n": "Fern"},
                  {"ts": local_stamp(14, 50), "e": "leave", "n": "Fern"}]
        take = self.down(before)[0]
        take.assert_not_called()
        after = before + [{"ts": local_stamp(15, 20), "e": "join", "n": "Ash"},
                          {"ts": local_stamp(15, 40), "e": "leave", "n": "Ash"}]
        take, send, sleep, _ = self.down(after, warn=30)
        take.assert_called_once_with("w")
        send.assert_not_called()  # nobody is on, so there's nobody to warn
        sleep.assert_not_called()

    def test_stopping_with_players_on_warns_them_and_waits_first(self):
        # Joined before the newest snapshot, but still on, so there's play the snapshot doesn't have.
        take, send, sleep, _ = self.down([{"ts": local_stamp(14, 30), "e": "join", "n": "Fern"}], warn=30)
        self.assertIn("say The server is stopping in 30 seconds.", send.call_args.args[0])
        self.assertEqual(sum(c.args[0] for c in sleep.call_args_list), 30)
        take.assert_called_once_with("w")

    def test_a_cancelled_countdown_tells_the_players_and_stops_nothing(self):
        cancelled_after = 10  # the page calls it off 5 seconds into the countdown
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) == cancelled_after:
                (self.dir / f"cancel-stop-{os.getpid()}").touch()

        with mock.patch("mcworld.cli.A.sync"), mock.patch("mcworld.cli.A.load", return_value=[{"ts": local_stamp(15, 30), "e": "join", "n": "Fern"}]), \
                mock.patch("mcworld.cli.S.send") as send, mock.patch("mcworld.cli.S.stop") as stop, \
                mock.patch("mcworld.cli.B.take") as take, mock.patch("mcworld.cli.time.sleep", side_effect=sleep), \
                mock.patch("mcworld.cli.S.CURRENT", "w"), mock.patch("builtins.print"):
            cli.cmd_down(mock.Mock(all=False, warn=30, cancel=False))
        stop.assert_not_called()
        take.assert_not_called()
        self.assertEqual(len(sleeps), cancelled_after)
        self.assertIn("say Never mind, the server is staying up.", send.call_args.args[0])
        self.assertFalse((self.dir / f"cancel-stop-{os.getpid()}").exists())

    def test_a_stop_can_be_called_off_only_during_its_countdown(self):
        with power.running(["w"], "stopping"):
            self.assertFalse(power.state("w")["cancellable"])
            with self.assertRaisesRegex(ValueError, "Too late"):
                power.cancel("w")  # the warning hasn't started
            power.warn(["w"], 30)
            self.assertTrue(power.state("w")["cancellable"])
            power.cancel("w")
            self.assertTrue((self.dir / f"cancel-stop-{os.getpid()}").exists())
            until = power._read("w")["warn_until"]
            with mock.patch("mcworld.power.time.time", return_value=until - 1):  # the server is shutting down
                self.assertFalse(power.state("w")["cancellable"])
                with self.assertRaisesRegex(ValueError, "Too late"):
                    power.cancel("w")
        self.assertIsNone(power.state("w")["busy"])

    def test_stopping_every_world_warns_each_one_with_players_and_waits_once(self):
        playing = {"w": [{"ts": local_stamp(15, 30), "e": "join", "n": "Fern"}], "x": [],
                   "y": [{"ts": local_stamp(15, 30), "e": "join", "n": "Ash"}]}
        with mock.patch("mcworld.cli.S.running_worlds", return_value=["w", "x", "y"]), mock.patch("mcworld.cli.A.sync"), \
                mock.patch("mcworld.lan.installed", return_value=False), \
                mock.patch("mcworld.cli.A.load", side_effect=lambda n: playing[n]), \
                mock.patch("mcworld.cli.S.send") as send, mock.patch("mcworld.cli.S.stop") as stop, \
                mock.patch("mcworld.cli.B.take"), mock.patch("mcworld.cli.time.sleep") as sleep, \
                mock.patch("builtins.print"):
            cli.cmd_down(mock.Mock(all=True, warn=30, cancel=False))
        self.assertEqual([c.kwargs["name"] for c in send.call_args_list], ["w", "y"])
        self.assertEqual(sum(c.args[0] for c in sleep.call_args_list), 30)  # one countdown for both worlds
        self.assertEqual([c.args[0] for c in stop.call_args_list], ["w", "x", "y"])

    def test_the_all_switch_stops_only_running_worlds_and_names_everyone_on_them(self):
        on = {"w": [{"ts": local_stamp(15, 30), "e": "join", "n": "Fern"}],
              "y": [{"ts": local_stamp(15, 30), "e": "join", "n": "Ash"}]}
        dash = Dashboard()
        listing = lambda: {"worlds": [{"name": n, "busy": None, "failed": None} for n in "wxy"], "log": ""}  # noqa: E731
        with mock.patch("mcworld.dashboard.PW.names", return_value=["w", "x", "y"]), mock.patch.object(Dashboard, "view"), \
                mock.patch("mcworld.server.running", side_effect=lambda n: n != "x"), \
                mock.patch("mcworld.power.report", side_effect=listing), \
                mock.patch("mcworld.dashboard.A.load", side_effect=lambda n: on[n]), \
                mock.patch("mcworld.dashboard.subprocess.Popen") as popen:
            with self.assertRaises(D.PlayersOnline) as refused:
                dash.set_power(None, on=False)
            self.assertEqual(str(refused.exception), "Ash and Fern are playing on w and y")
            out = dash.set_power(None, on=False, force=True)
        self.assertEqual(popen.call_args.args[0][2:], ["down", "--all", "--warn", "30"])
        self.assertEqual([w["busy"] for w in out], ["stopping", None, "stopping"])

    def test_the_page_is_refused_while_players_are_on_until_it_forces_the_stop(self):
        on = [{"ts": local_stamp(15, 30), "e": "join", "n": n} for n in ("Fern", "Ash")]
        dash = Dashboard()
        listing = lambda: {"worlds": [{"name": "w", "busy": None, "failed": None}], "log": ""}  # noqa: E731
        with mock.patch("mcworld.dashboard.PW.names", return_value=["w"]), mock.patch.object(Dashboard, "view"), \
                mock.patch("mcworld.power.report", side_effect=listing), \
                mock.patch("mcworld.dashboard.A.load", return_value=on), \
                mock.patch("mcworld.dashboard.subprocess.Popen") as popen:
            with self.assertRaises(D.PlayersOnline) as refused:
                dash.set_power("w", on=False)
            self.assertEqual(str(refused.exception), "Ash and Fern are playing on w")
            popen.assert_not_called()
            out = dash.set_power("w", on=False, force=True)
            self.assertEqual(popen.call_args.args[0][2:], ["down", "w", "--warn", "30"])
            self.assertEqual(out[0]["busy"], "stopping")
            # The launched `down` is now running: its file is what the next request sees.
            power._write("w", {"action": "stopping", "pid": os.getpid(), "started": 0, "warn_until": None})
            with self.assertRaisesRegex(ValueError, "already stopping"):
                dash.set_power("w", on=True)
        self.assertIn("blockyard down w --warn 30", (self.dir / "power.log").read_text())


class CodeWatch(unittest.TestCase):
    def test_the_dashboard_restarts_once_changed_code_compiles_and_not_before(self):
        import threading
        import time
        from mcworld import dashboard as D

        with tempfile.TemporaryDirectory() as d:
            code = Path(d) / "config.py"
            code.write_text("OK = 1\n")
            os.utime(code, (1000, 1000))
            restarted, stop = threading.Event(), threading.Event()
            t = threading.Thread(target=D.watch_code, args=(restarted.set,), kwargs={"folder": Path(d), "every": 0.02, "stop": stop})
            t.start()
            try:
                time.sleep(0.1)
                self.assertFalse(restarted.is_set())  # nothing changed
                code.write_text("def half_saved(:\n")  # mid-edit: doesn't compile
                os.utime(code, (2000, 2000))
                time.sleep(0.2)
                self.assertFalse(restarted.is_set())
                code.write_text("OK = 2\n")
                os.utime(code, (3000, 3000))
                self.assertTrue(restarted.wait(2))
            finally:
                stop.set()
                t.join(2)


    def test_the_dashboard_restarts_when_its_code_folder_disappears(self):
        import time
        from mcworld import dashboard as D

        with tempfile.TemporaryDirectory() as d:
            code = Path(d) / "mcworld"
            code.mkdir()
            (code / "config.py").write_text("OK = 1\n")
            restarted, stop = threading.Event(), threading.Event()
            t = threading.Thread(target=D.watch_code, args=(restarted.set,), kwargs={"folder": code, "every": 0.02, "stop": stop})
            t.start()
            try:
                time.sleep(0.1)  # let it take its first look at the folder
                shutil.rmtree(code)  # a Homebrew upgrade removes the old version's folder
                self.assertTrue(restarted.wait(2))
            finally:
                stop.set()
                t.join(2)


class SeveralWorlds(unittest.TestCase):
    def test_a_world_whose_settings_cant_be_read_still_lists_with_the_others(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "WORLDS", Path(d)), \
                mock.patch("mcworld.power.names", return_value=["good", "broken"]), \
                mock.patch("mcworld.power.S.running_worlds", return_value=["good", "broken"]), \
                mock.patch("mcworld.power.A.load", return_value=[]), \
                mock.patch("mcworld.power.traceback.print_exc"):
            (Path(d) / "good.toml").write_text('port = 19132\ntitle = "Good"\n')
            (Path(d) / "broken.toml").write_text("port = 19134\nsetting_from_newer_code = 1\n")
            listed = power.report()["worlds"]
        self.assertEqual([(w["name"], w["running"]) for w in listed], [("good", True), ("broken", True)])
        self.assertIn("setting_from_newer_code", listed[1]["error"])

    def test_with_no_world_asked_for_the_page_opens_the_left_most_running_world(self):
        dash = Dashboard()
        with mock.patch.object(Dashboard, "names", return_value=["a", "b", "c"]):
            with mock.patch("mcworld.dashboard.S.running_worlds", return_value=["c", "b"]):
                self.assertEqual(dash.view(None).world_name, "b")
            with mock.patch("mcworld.dashboard.S.running_worlds", return_value=[]):
                self.assertEqual(dash.view(None).world_name, "a")

    def test_new_worlds_get_free_ports_and_their_own_discovery_port(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "WORLDS", Path(d)):
            (Path(d) / "maze.toml").write_text("port = 19132\n")
            (Path(d) / "old.toml").write_text("port = 19136\n")
            self.assertEqual(C.assign_port("house"), 19134)
        self.assertEqual({lan.S.discovery_port(p) for p in (19132, 19134, 19136)}, {17551, 17552, 17553})

    def test_the_relay_copies_console_packets_to_every_world_and_returns_their_replies(self):
        def udp():
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind(("127.0.0.1", 0))
            s.settimeout(2)
            return s

        listen, console, world_a, world_b = udp(), udp(), udp(), udp()
        relay = lan.Relay(listen)
        targets = [world_a.getsockname(), world_b.getsockname()]
        try:
            console.sendto(b"discover", listen.getsockname())
            relay.step(targets, timeout=2)
            data_a, from_a = world_a.recvfrom(100)
            data_b, from_b = world_b.recvfrom(100)
            self.assertEqual((data_a, data_b), (b"discover", b"discover"))
            world_b.sendto(b"world b here", from_b)
            relay.step(targets, timeout=2)
            reply, sender = console.recvfrom(100)
            # The reply comes from the shared port, where the console expects it.
            self.assertEqual((reply, sender), (b"world b here", listen.getsockname()))
            # The console's next packet reuses its routes instead of opening new ones.
            console.sendto(b"connect", listen.getsockname())
            relay.step(targets, timeout=2)
            self.assertEqual(world_a.recvfrom(100)[0], b"connect")
            self.assertEqual(len(relay.routes), 2)
        finally:
            for s in (listen, console, world_a, world_b):
                s.close()
            for s in relay.routes.values():
                s.close()


if __name__ == "__main__":
    unittest.main()
