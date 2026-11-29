import copy
import hashlib
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _home  # noqa: E402,F401  (first, so the data dir is a temp folder)
from mcworld import config as C  # noqa: E402
from mcworld import layout as L  # noqa: E402
from mcworld import maze as mz  # noqa: E402
from mcworld import pack as P  # noqa: E402

FILL = re.compile(r"fill (-?\d+) (-?\d+) (-?\d+) (-?\d+) (-?\d+) (-?\d+) (.+)")


def screen_text(function_text, kind):
    """The text of every titleraw of this kind in a function file."""
    out = []
    for line in function_text.splitlines():
        m = re.search(rf"titleraw \S+ {kind} (\{{.*\}})$", line)
        if m:
            out.append("".join(p.get("text", "") for p in json.loads(m.group(1))["rawtext"]).replace("§6", "").replace("§b", ""))
    return out


def best(theme="belts", size=12, floors=3, seed=3, word="DOJO", features=True):
    spec = mz.MazeSpec(size, floors, seed, theme=theme, word=word, chambers=1 if features else 0, atrium=features)
    maze, _, _ = mz.best_of(spec, 30)
    assert maze is not None
    return maze


def full_site(maze, lighting="dim", **kw):
    """The site with every landmark turned on, as new worlds get it."""
    return L.Site(maze, lighting, width=3, palettes=True, sculptures=True, murals=True, **kw)


class GeneratedMazes(unittest.TestCase):
    def test_every_preset_and_theme_produces_a_maze_that_passes_every_check(self):
        for size, floors in C.SIZES.values():
            for theme in mz.THEMES:
                with self.subTest(size=size, theme=theme):
                    maze = best(theme, size, floors, seed=11, word="COMET")
                    self.assertEqual(mz.problems(maze), [])
                    self.assertEqual(full_site(maze).problems(), [])

    def test_the_plain_narrow_layout_still_passes(self):
        maze = best("belts", 25, 4, features=False)
        self.assertEqual(L.Site(maze, "dim").problems(), [])

    def test_a_saved_seed_rebuilds_the_identical_maze(self):
        maze = best("f1", 18, 4)
        again = mz.generate(maze.spec)
        self.assertEqual(again.adj, maze.adj)
        self.assertEqual(again.ladder_side, maze.ladder_side)
        self.assertEqual([(c.fork, c.toward, c.kind) for c in again.clues], [(c.fork, c.toward, c.kind) for c in maze.clues])
        self.assertEqual(full_site(again).blocks, full_site(maze).blocks)


class LegacyMazesStayPut(unittest.TestCase):
    def test_a_saved_corridors_seed_still_builds_the_same_maze(self):
        spec = mz.MazeSpec(size=18, floors=4, seed=1465403960, theme="f1", clue_rate=0.5, chambers=1, atrium=True)
        maze = mz.generate(spec)
        site = L.Site(maze, "dim", True, checkpoint_count=4, width=3, palettes=True, sculptures=True, murals=True)

        def digest(*parts):
            h = hashlib.sha256()
            for p in parts:
                h.update(repr(p).encode())
            return h.hexdigest()[:16]

        maze_digest = digest(
            sorted((c, sorted(n)) for c, n in maze.adj.items()),
            sorted(maze.ladder_side.items()),
            maze.solution,
            [(c.fork, c.toward, c.kind, c.correct, c.index) for c in maze.clues],
            sorted(map(sorted, maze.chambers)),
            sorted(maze.atrium),
        )
        site_digest = digest(
            sorted(site.blocks.items()),
            site.checkpoints,
            [(c.fork, p) for c, p in site.markers],
            site.chamber_kinds,
            [(s.kind, s.cells, s.correct) for s in site.sculptures],
        )
        self.assertEqual(maze_digest, "1d8ad6d9130e4deb")
        self.assertEqual(site_digest, "76808881b3937c0b")
        self.assertEqual(mz.problems(maze), [])
        self.assertEqual(site.problems(), [])


class ValidatorCatchesBrokenMazes(unittest.TestCase):
    def setUp(self):
        self.maze = best("f1", 18, 4)
        self.site = full_site(self.maze)

    def test_missing_ladder_rung_on_the_route(self):
        a, b = next((a, b) for a, b in zip(self.maze.solution, self.maze.solution[1:]) if a[2] != b[2])
        low = min(a, b, key=lambda c: c[2])
        x, z = self.site.ladder_column(low, self.maze.ladder_side[low])
        self.site.blocks[(x, self.site.H * low[2] + 2, z)] = "air"
        self.assertIn("no walkable route from spawn to the finish room", self.site.problems())

    def test_walled_off_exit(self):
        s = self.site
        for x in range(s.cell_x(self.maze.exit[0]), s.cell_x(self.maze.exit[0]) + s.W):
            for dy in range(1, s.H):
                s.blocks[(x, s.room_floor_y + dy, 0)] = "stone"
        self.assertIn("no walkable route from spawn to the finish room", s.problems())

    def test_a_single_block_in_a_doorway_can_be_jumped(self):
        s = self.site
        for x in range(s.cell_x(self.maze.exit[0]), s.cell_x(self.maze.exit[0]) + s.W):
            s.blocks[(x, s.room_floor_y + 1, 0)] = "stone"
        self.assertEqual(s.problems(), [])

    def test_hole_in_a_wall_between_unconnected_cells(self):
        m, s = self.maze, self.site
        a = next(
            c
            for c in sorted(m.adj)
            if (c[0] + 1, c[1], c[2]) in m.adj and not m.open_between(c, (c[0] + 1, c[1], c[2])) and c not in m.chamber_of
        )
        x, z = s.passage_blocks(a, (a[0] + 1, a[1], a[2]))[1]
        for dy in (1, 2):
            s.blocks[(x, s.H * a[2] + dy, z)] = "air"
        self.assertTrue(any("unconnected cells" in p for p in s.problems()))

    def test_ladder_hanging_on_glass(self):
        pos, back = next(iter(self.site.ladder_backs.items()))
        self.site.blocks[back] = L.WINDOW
        self.assertTrue(any("nothing solid to hang on" in p for p in self.site.problems()))

    def test_atrium_windows_never_sit_behind_a_ladder(self):
        for seed in range(8):
            maze = best("f1", 18, 4, seed=seed)
            site = full_site(maze)
            with self.subTest(seed=seed):
                self.assertFalse(any(site.blocks[b] == L.WINDOW for b in site.ladder_backs.values()))

    def test_broken_atrium_window(self):
        window = next(p for p, b in self.site.blocks.items() if b == L.WINDOW and p[1] > 1)
        self.site.blocks[window] = "air"
        self.assertTrue(any("atrium is open" in p for p in self.site.problems()))

    def test_water_that_can_spill_out(self):
        s = self.site
        water = next((p for p, b in s.blocks.items() if b == "water" and p not in s.atrium_box), None)
        if water is None:
            s._chamber_pool(0, next(iter(self.maze.chambers[0]))[2])
            water = next(p for p, b in s.blocks.items() if b == "water" and p not in s.atrium_box)
        x, y, z = water
        rim = next(q for q in ((x + 1, y, z), (x - 1, y, z), (x, y, z + 1), (x, y, z - 1)) if s.blocks.get(q) != "water")
        s.blocks[rim] = "air"
        self.assertTrue(any("can flow into" in p for p in s.problems()))

    def test_rival_car_on_the_route(self):
        route = self.maze.solution
        self.site.sculptures.append(L.Sculpture("mclaren", (route[10], route[11]), False))
        self.assertTrue(any("rival car" in p for p in self.site.sculpture_problems()))

    def test_decoy_placed_on_the_route(self):
        broken = copy.deepcopy(self.maze)
        decoy = next(c for c in broken.clues if not c.correct)
        decoy.correct = True
        self.assertTrue(any("wrong side of the route" in p for p in mz.clue_problems(broken)))

    def test_belt_clue_that_skips_a_rank(self):
        broken = copy.deepcopy(best("belts", 18, 4))
        clues = [c for c in broken.clues if c.correct]
        clues[1].kind = mz.BELTS[mz.BELTS.index(clues[0].kind) + 2]
        self.assertTrue(any("rank jumps" in p for p in mz.clue_problems(broken)))

    def test_clue_visible_through_the_ceiling_below(self):
        broken = copy.deepcopy(self.maze)
        clue = next(c for c in broken.clues if c.fork[2] > 0)
        below = clue.fork[:2] + (clue.fork[2] - 1,), clue.toward[:2] + (clue.toward[2] - 1,)
        broken.adj[below[0]].add(below[1])
        self.assertTrue(any("seen from the floor below" in p for p in mz.clue_problems(broken)))

    def test_maze_with_a_loop(self):
        broken = copy.deepcopy(self.maze)
        a = next(c for c in broken.adj if len(broken.adj[c]) == 1 and (c[0] + 1, c[1], c[2]) in broken.adj)
        b = (a[0] + 1, a[1], a[2])
        broken.adj[a].add(b)
        broken.adj[b].add(a)
        self.assertTrue(any("loops" in p for p in mz.problems(broken)))


class BuildCommands(unittest.TestCase):
    def test_replaying_the_build_commands_reproduces_the_planned_blocks(self):
        maze = best("f1", 12, 3)
        site = full_site(maze)
        origin = (100, 64, -200)
        pack = P.Pack(site, origin, P.Options(pet="wolf", pet_name="Pebble"), "test")
        world = {}
        for cmd in pack.build_commands():
            m = FILL.fullmatch(cmd)
            self.assertIsNotNone(m, cmd)
            x1, y1, z1, x2, y2, z2 = map(int, m.groups()[:6])
            volume = (x2 - x1 + 1) * (y2 - y1 + 1) * (z2 - z1 + 1)
            self.assertLessEqual(volume, P.FILL_LIMIT, cmd)
            for x in range(x1, x2 + 1):
                for y in range(y1, y2 + 1):
                    for z in range(z1, z2 + 1):
                        world[(x, y, z)] = m.group(7)
        ox, oy, oz = origin
        wrong = [p for p, b in site.blocks.items() if world.get((p[0] + ox, p[1] + oy, p[2] + oz)) != b]
        self.assertEqual(wrong, [])

    def test_off_route_floors_are_the_lookalike_twin_and_route_floors_are_not(self):
        maze = best("none", 18, 4)
        site = full_site(maze)
        route = set(maze.solution)
        on_route_rooms = {maze.chamber_of[c] for c in route if c in maze.chamber_of}
        twins = set(L.INFESTED.values())
        checked = 0
        for cell in maze.adj:
            room = maze.chamber_of.get(cell)
            on = cell in route or room in on_route_rooms
            for x, z in site.cell_blocks(cell):
                blk = site.blocks[(x, site.H * cell[2], z)]
                if blk in L.INFESTED or blk in twins:
                    checked += 1
                    self.assertEqual(blk in twins, not on, (cell, blk))
        self.assertGreater(checked, len(maze.adj) * 5)

    def test_every_clue_and_decoy_strip_is_lit_the_same_way(self):
        maze = best("f1", 18, 4)
        site = full_site(maze, "dark")
        self.assertTrue(any(not c.correct for c, _ in site.markers))
        for clue, (x, y, z) in site.markers:
            self.assertEqual(site.block((x, y + 1, z)), L.CLUE_LIGHT, clue)
        self.assertEqual(site.problems(), [])

    def test_nothing_in_the_corridors_glows_except_clues(self):
        maze = best("f1", 18, 4)
        site = full_site(maze, "lit")
        a = site.atrium_box
        scenery = {(x, z) for k in range(len(maze.chambers)) for x, z in site.chamber_cols(k)}
        scenery |= {(x, z) for x in range(a.x1, a.x2 + 1) for z in range(a.z1, a.z2 + 1)}
        glowing = [
            p
            for p, b in site.blocks.items()
            if p in site.maze_box
            and b in L.VISIBLE_LIGHTS
            and (p[0], p[2]) not in scenery
        ]
        self.assertEqual(glowing, [])
        self.assertTrue(any(b == L.CORRIDOR_LIGHT for b in site.blocks.values()))

    def test_team_cars_line_the_route_and_rival_cars_sit_off_it(self):
        maze = best("f1", 18, 4)
        site = full_site(maze)
        team = [s for s in site.sculptures if s.correct]
        rivals = [s for s in site.sculptures if not s.correct]
        self.assertTrue(team and rivals)
        self.assertEqual(site.sculpture_problems(), [])

    def test_checkpoints_are_spread_evenly_along_the_route(self):
        for size, floors in C.SIZES.values():
            maze = best("none", size, floors)
            site = full_site(maze, checkpoint_count=4)
            where = {c: i for i, c in enumerate(maze.solution)}
            shares = [where[cell] / len(maze.solution) for _, _, cell in site.checkpoints]
            with self.subTest(size=size):
                self.assertEqual([k for k, _, _ in site.checkpoints], [1, 2, 3, 4])
                for share, target in zip(shares, (0.2, 0.4, 0.6, 0.8)):
                    self.assertAlmostEqual(share, target, delta=0.05)
                self.assertEqual(site.problems(), [])

    def test_word_theme_reveals_the_letters_in_order(self):
        maze = best("word", 18, 4, word="COMET")
        files = P.Pack(full_site(maze), (0, 64, 0), P.Options(), "t").render()
        shown = [screen_text(files[f"functions/maze/letter_{i}.mcfunction"], "title")[0] for i in range(5)]
        self.assertEqual(shown, ["C _ _ _ _", "C O _ _ _", "C O M _ _", "C O M E _", "C O M E T"])

    def test_all_on_screen_text_fits_a_tv_and_nothing_goes_to_chat(self):
        for theme in mz.THEMES:
            maze = best(theme, 12, 3, word="TREASURE")
            opts = P.Options(pet="wolf", pet_name="Sir Barks-a-Lot", story=[] if theme != "none" else ["A very long custom title that rambles on | and an even longer subtitle that keeps going and going"])
            files = P.Pack(full_site(maze), (0, 64, 0), opts, "t").render()
            text = "\n".join(v for k, v in files.items() if k.endswith(".mcfunction"))
            self.assertNotRegex(text, r"\b(tellraw|say|msg|tell) ")
            for kind, width in (("title", P.TITLE_WIDTH), ("subtitle", P.SUBTITLE_WIDTH)):
                for shown in screen_text(text, kind):
                    for line in shown.split("\n"):
                        with self.subTest(theme=theme, line=line):
                            self.assertLessEqual(len(re.sub("§.", "", line)), width)


class Arrival(unittest.TestCase):
    def test_players_who_havent_seen_the_maze_are_brought_to_the_plaza_even_without_the_intro(self):
        maze = best("none", 12, 3)
        site = full_site(maze)
        for intro in (True, False):
            pack = P.Pack(site, (100, 64, -200), P.Options(intro=intro), "t")
            files = pack.render()
            self.assertIn(f"@a[tag=!{pack.seen_tag}] run function maze/arrive", files["functions/maze/tick.mcfunction"])
            self.assertIn(f"tp @s {pack.at(site.spawn)} facing", files["functions/maze/arrive.mcfunction"])
            self.assertEqual(intro, "function maze/intro_start" in files["functions/maze/arrive.mcfunction"])


class Config(unittest.TestCase):
    def test_world_settings_round_trip_through_the_file(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "WORLDS", Path(d)):
            w = C.WorldConfig(name="castle", gamemode="survival", pvp=False)
            w.maze.theme, w.maze.word, w.maze.seed = "word", 'SAY "HI"', 12345
            w.maze.story = ['The "big" one | it\'s here', "Second | beat"]
            w.maze.pet, w.maze.pet_name = "cat", "Mochi"
            w.save()
            loaded = C.load_world("castle")
            self.assertEqual(loaded, w)

    def test_typo_in_a_setting_is_reported(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "WORLDS", Path(d)):
            (Path(d) / "x.toml").write_text('gamemode = "creative"\n[maze]\nfloor = 3\n')
            with self.assertRaisesRegex(ValueError, "floor"):
                C.load_world("x")


if __name__ == "__main__":
    unittest.main()
