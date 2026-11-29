import copy
import functools
import math
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _home  # noqa: E402,F401  (first, so the data dir is a temp folder)
from mcworld import cli  # noqa: E402
from mcworld import config as C  # noqa: E402
from mcworld import layout as L  # noqa: E402
from mcworld import maze as mz  # noqa: E402
from mcworld import pack as P  # noqa: E402
from mcworld.dashboard import Maze as DashMaze  # noqa: E402
from test_maze import FILL, best, full_site  # noqa: E402


@functools.lru_cache(maxsize=None)
def rooms_best(theme="f1", size=18, floors=4, seed=3, **spec):
    maze, _, _ = mz.best_of(mz.MazeSpec(size, floors, seed, theme=theme, word="TURBO", atrium=True, layout="rooms", **spec), 30)
    assert maze is not None
    return maze


def rooms_site(maze, doors=6, **kw):
    """A fresh site with every landmark on, as a new rooms world gets it."""
    return L.Site(maze, "dim", True, width=3, palettes=True, sculptures=True, murals=True, scenery=True, doors=doors, **kw)


def branch_sizes(maze):
    """For each place along the route, the sizes (in places) of the wrong branches hanging off it."""
    graph = mz._place_graph(maze)
    places = mz._route_places(maze)
    on_route = set(places)
    out = []
    for p in places:
        sizes = []
        for q in graph[p]:
            if q in on_route:
                continue
            seen, queue = {p, q}, [q]
            while queue:
                for r in graph[queue.pop()]:
                    if r not in seen:
                        seen.add(r)
                        queue.append(r)
            sizes.append(len(seen) - 1)
        out.append(sizes)
    return out


def thirds(maze, items):
    """Split (route index, ...) items into the first and last third of the route."""
    n = len(maze.solution) - 1
    return [i for i in items if i[0] / n < 1 / 3], [i for i in items if i[0] / n > 2 / 3]


class GeneratedRoomsMazes(unittest.TestCase):
    def test_every_preset_with_f1_and_every_theme_passes_every_check(self):
        cases = [("f1", size, floors) for size, floors in C.SIZES.values()] + [(t, 18, 4) for t in mz.THEMES if t != "f1"]
        for theme, size, floors in cases:
            with self.subTest(theme=theme, size=size):
                maze = rooms_best(theme, size, floors, seed=11)
                self.assertEqual(mz.problems(maze), [])
                self.assertEqual(rooms_site(maze).problems(), [])

    def test_a_rooms_seed_regenerates_the_identical_maze_and_blocks(self):
        maze = rooms_best("f1", 18, 4, seed=5)
        again = mz.generate(maze.spec)
        self.assertEqual(again.adj, maze.adj)
        self.assertEqual(again.rooms, maze.rooms)
        self.assertEqual(again.hollow, maze.hollow)
        self.assertEqual([(c.fork, c.toward, c.kind) for c in again.clues], [(c.fork, c.toward, c.kind) for c in maze.clues])
        self.assertEqual(rooms_site(again).blocks, rooms_site(maze).blocks)

    def test_rooms_need_a_big_enough_maze(self):
        with self.assertRaises(mz.GenerationError):
            mz.generate(mz.MazeSpec(8, 3, 1, layout="rooms"))

    def test_rooms_are_open_inside_and_there_is_exactly_one_way_between_places(self):
        for seed in range(1, 5):
            maze = rooms_best("f1", 18, 4, seed=seed)
            site = rooms_site(maze)
            with self.subTest(seed=seed):
                for k, room in enumerate(maze.rooms):
                    for cell in room.cells:
                        for d in mz.HORIZONTAL:
                            n = (cell[0] + d[0], cell[1] + d[1], cell[2])
                            if n in room.cells:
                                self.assertIn(n, maze.adj[cell])
                places = {maze.chamber_of.get(c, c) for c in maze.adj}
                links = sum(1 for c, ns in maze.adj.items() for n in ns if maze.chamber_of.get(c, c) != maze.chamber_of.get(n, n))
                self.assertEqual(links // 2, len(places) - 1)
                # No pillar is left standing inside a room, except where a prop put a block.
                propped = {p for prop in site.props for p in prop.blocks}
                for k, room in enumerate(maze.rooms):
                    y = site.H * room.floor + 1
                    for x, z in site.room_cols(k):
                        for dy in (0, 1):
                            here = (x, y + dy, z)
                            if here not in propped and not site.blocks[here].startswith("ladder"):
                                self.assertEqual(site.blocks[here], "air", (k, here))

    def test_plugging_a_route_doorway_shuts_the_way_out(self):
        maze = rooms_best("f1", 18, 4)
        site = rooms_site(maze)
        route = maze.solution
        i = next(
            i
            for i in range(len(route) // 2, len(route) - 1)
            if route[i][2] == route[i + 1][2] and maze.chamber_of.get(route[i], route[i]) != maze.chamber_of.get(route[i + 1], route[i + 1])
        )
        for x, z in site.passage_blocks(route[i], route[i + 1]):
            for y in range(site.H * route[i][2] + 1, site.H * route[i][2] + site.H):
                site.blocks[(x, y, z)] = "stone"
        self.assertIn("no walkable route from spawn to the finish room", site.problems())

    def test_a_maze_with_two_ways_between_rooms_is_rejected(self):
        broken = copy.deepcopy(rooms_best("f1", 18, 4))
        a, b = next(
            (c, (c[0] + 1, c[1], c[2]))
            for c in sorted(broken.adj)
            if (c[0] + 1, c[1], c[2]) in broken.adj
            and (c[0] + 1, c[1], c[2]) not in broken.adj[c]
            and broken.chamber_of.get(c, c) != broken.chamber_of.get((c[0] + 1, c[1], c[2]), -1)
        )
        broken.adj[a].add(b)
        broken.adj[b].add(a)
        self.assertTrue(any("more than one way between rooms" in p for p in mz.problems(broken)))

    def test_a_wall_inside_a_room_is_rejected(self):
        broken = copy.deepcopy(rooms_best("f1", 18, 4))
        room = max(broken.rooms, key=lambda r: len(r.cells))
        a = min(room.cells)
        b = next((a[0] + d[0], a[1] + d[1], a[2]) for d in mz.HORIZONTAL if (a[0] + d[0], a[1] + d[1], a[2]) in room.cells)
        broken.adj[a].discard(b)
        broken.adj[b].discard(a)
        self.assertTrue(any("has a wall inside it" in p for p in mz.problems(broken)))


class RisingDifficulty(unittest.TestCase):
    def test_wrong_turns_build_toward_the_exit(self):
        for seed in range(1, 7):
            maze = rooms_best("f1", 18, 4, seed=seed)
            s = mz.stats(maze)
            sizes = branch_sizes(maze)
            third = len(sizes) // 3
            with self.subTest(seed=seed):
                self.assertGreaterEqual(s.ramp, 0.58)
                self.assertLessEqual(s.early_share, 0.22)
                self.assertLess(max(sum(sizes[:third], [])), max(sum(sizes[-third:], [])))

    def test_a_maze_run_backwards_is_rejected(self):
        broken = copy.deepcopy(rooms_best("f1", 18, 4))
        broken.entrance, broken.exit = broken.exit, broken.entrance
        broken.solution.reverse()
        self.assertTrue(any("wrong turns don't build toward the exit" in p for p in mz.problems(broken)))

    def test_clues_come_often_at_first_and_thin_out(self):
        early = [0, 0]  # clues, forks
        late = [0, 0]
        for seed in range(1, 7):
            maze = rooms_best("f1", 18, 4, seed=seed)
            forks = mz.route_forks(maze)
            clues = [(maze.solution.index(c.fork),) for c in maze.clues if c.correct]
            first_forks, last_forks = thirds(maze, forks)
            first_clues, last_clues = thirds(maze, clues)
            early[0] += len(first_clues)
            early[1] += len(first_forks)
            late[0] += len(last_clues)
            late[1] += len(last_forks)
            # Nobody walks past a long run of forks without a clue at the start...
            eligible = [f for f in first_forks if mz.marker_hidden(maze, f[1], f[2])]
            marked = {c[0] for c in first_clues}
            run = longest = 0
            for f in eligible:
                run = 0 if f[0] in marked else run + 1
                longest = max(longest, run)
            # ...and the clues that remain near the exit aren't packed closer than that.
            indexes = sorted(c[0] for c in last_clues)
            fork_at = {f[0]: n for n, f in enumerate(forks)}
            gaps = [fork_at[b] - fork_at[a] for a, b in zip(indexes, indexes[1:])]
            if gaps:
                with self.subTest(seed=seed):
                    self.assertLessEqual(longest, min(gaps) + 1)
        self.assertGreater(early[0] / early[1], late[0] / late[1])

    def test_without_a_taper_the_two_ends_are_clued_alike(self):
        early = [0, 0]
        late = [0, 0]
        for seed in range(1, 7):
            maze = rooms_best("f1", 18, 4, seed=seed, clue_taper=0.0)
            forks = mz.route_forks(maze)
            clues = [(maze.solution.index(c.fork),) for c in maze.clues if c.correct]
            first_forks, last_forks = thirds(maze, forks)
            first_clues, last_clues = thirds(maze, clues)
            early[0] += len(first_clues)
            early[1] += len(first_forks)
            late[0] += len(last_clues)
            late[1] += len(last_forks)
        a, b = early[0] / early[1], late[0] / late[1]
        self.assertLessEqual(abs(a - b) / max(a, b), 0.15)


class RoomBlocks(unittest.TestCase):
    def test_scenery_never_blocks_anything(self):
        kinds = set()
        for seed in (3, 4, 5):
            maze = rooms_best("f1", 18, 4, seed=seed)
            site = rooms_site(maze)
            seen = site.reachable(site.spawn)
            kinds |= {(p.kind, p.room) for p in site.props}
            with self.subTest(seed=seed):
                self.assertEqual(site.problems(), [])
                for prop in site.props:
                    cols, lo, hi = site._prop_area(prop)
                    for x, y, z in prop.blocks:
                        self.assertTrue((x, z) in cols and lo <= y <= hi, (prop.kind, (x, y, z)))
                for pos in site.ladder_backs:
                    self.assertIn(pos, seen)
                for clue, (x, y, z) in site.markers:
                    self.assertIn((x, y + 1, z), seen)
                for a, b in site.doors:
                    x, z = sorted(site.passage_blocks(a, b))[1]
                    self.assertIn((x, site.H * a[2] + 1, z), seen)
                for cell, neighbors in maze.adj.items():
                    for nb in neighbors:
                        if nb[2] == cell[2] and maze.chamber_of.get(cell, cell) != maze.chamber_of.get(nb, nb):
                            x, z = sorted(site.passage_blocks(cell, nb))[1]
                            self.assertIn((x, site.H * cell[2] + 1, z), seen, (cell, nb))
        names = {kind for kind, _ in kinds}
        self.assertTrue({"pit lane", "podium"} <= names, names)
        self.assertTrue({"giant car", "big car"} & names, names)

    def test_a_giant_car_is_at_least_ten_by_six(self):
        for seed in (3, 4, 5):
            site = rooms_site(rooms_best("f1", 18, 4, seed=seed))
            for prop in site.props:
                if prop.kind in ("giant car", "big car"):
                    xs, zs = [p[0] for p in prop.blocks], [p[2] for p in prop.blocks]
                    long, short = sorted((max(xs) - min(xs) + 1, max(zs) - min(zs) + 1), reverse=True)
                    self.assertGreaterEqual((long, short), (10, 6))

    def test_team_red_only_shows_in_rooms_the_route_passes_through(self):
        for seed in range(1, 7):
            maze = rooms_best("f1", 18, 4, seed=seed)
            site = rooms_site(maze)
            on_route = {maze.chamber_of[c] for c in maze.solution if c in maze.chamber_of}
            for prop in site.props:
                if prop.room not in on_route:
                    self.assertNotIn("red_concrete", set(prop.blocks.values()), (seed, prop.kind))

    def test_a_prop_across_a_doorway_or_on_a_ladder_is_reported(self):
        maze = rooms_best("f1", 18, 4)
        site = rooms_site(maze)
        a, b = next((c, n) for c in sorted(maze.adj) for n in maze.adj[c] if n[2] == c[2] and c in maze.chamber_of and n not in maze.chamber_of)
        x, z = sorted(site.passage_blocks(a, b))[1]
        site.props.append(L.Prop("trophy", maze.chamber_of[a], {(x, site.H * a[2] + 1, z): "gold_block"}))
        self.assertTrue(any("prop 'trophy'" in p for p in site.problems()))

        site = rooms_site(maze)
        room_cell = next(c for c in maze.ladder_side if c in maze.chamber_of)
        x, z = site.ladder_column(room_cell, maze.ladder_side[room_cell])
        site.props.append(L.Prop("trophy", maze.chamber_of[room_cell], {(x, site.H * room_cell[2] + 2, z): "gold_block"}))
        self.assertTrue(any("prop 'trophy'" in p and "ladder" in p for p in site.problems()))

    def test_ladders_start_and_end_in_rooms_without_facing_scenery(self):
        in_a_room = 0
        for seed in range(1, 9):
            maze = rooms_best("f1", 18, 4, seed=seed)
            site = rooms_site(maze)
            for lower, side in maze.ladder_side.items():
                upper = (lower[0], lower[1], lower[2] + 1)
                for cell in (lower, upper):
                    if cell in maze.chamber_of:
                        in_a_room += 1
                        room = maze.rooms[maze.chamber_of[cell]]
                        facing = (cell[0] + side[0], cell[1] + side[1], cell[2])
                        self.assertNotIn(facing, room.cells)
                        self.assertNotIn(facing, room.core)
            for back in site.ladder_backs.values():
                self.assertFalse(L.is_passable(site.block(back)) or site.block(back) in L.CANT_HOLD_LADDER, back)
        self.assertGreater(in_a_room, 0)

    def test_no_ladder_hangs_on_the_wall_the_entrance_or_exit_opens_through(self):
        for seed in range(1, 41):
            try:
                maze = mz.generate(mz.MazeSpec(18, 4, seed, atrium=True, layout="rooms"))
            except mz.GenerationError:
                continue
            for lower, side in maze.ladder_side.items():
                upper = (lower[0], lower[1], lower[2] + 1)
                self.assertFalse(maze.entrance in (lower, upper) and side == mz.SOUTH, (seed, lower))
                self.assertFalse(maze.exit in (lower, upper) and side == mz.NORTH, (seed, lower))

    def test_checkpoints_stay_out_of_rooms_and_spread_along_the_route(self):
        for seed in range(1, 5):
            maze = rooms_best("f1", 18, 4, seed=seed)
            site = rooms_site(maze, checkpoint_count=4)
            where = {c: i for i, c in enumerate(maze.solution)}
            with self.subTest(seed=seed):
                self.assertEqual([k for k, _, _ in site.checkpoints], [1, 2, 3, 4])
                for (_, _, cell), target in zip(site.checkpoints, (0.2, 0.4, 0.6, 0.8)):
                    self.assertNotIn(cell, maze.chamber_of)
                    self.assertAlmostEqual(where[cell] / len(maze.solution), target, delta=0.07)

    def test_floors_are_plain_on_the_route_and_lookalikes_off_it(self):
        maze = rooms_best("none", 18, 4)
        site = rooms_site(maze)
        route = set(maze.solution)
        on_rooms = {maze.chamber_of[c] for c in route if c in maze.chamber_of}
        twins = set(L.INFESTED.values())
        ladders = set(site.ladder_backs)
        checked = 0
        for k, room in enumerate(maze.rooms):
            for x, z in site.room_cols(k):
                p = (x, site.H * room.floor, z)
                blk = site.blocks[p]
                if p in ladders or not (blk in L.INFESTED or blk in twins):
                    continue
                checked += 1
                self.assertEqual(blk in twins, k not in on_rooms, (k, p, blk))
        self.assertGreater(checked, 300)

    def test_every_room_wall_is_a_single_full_block_that_nothing_else_uses(self):
        maze = rooms_best("f1", 18, 4)
        site = rooms_site(maze)
        taken = {b for table in L.CLUE_BLOCKS.values() for b in table.values()} | {L.WORD_MARKER} | set(L.INFESTED) | set(L.INFESTED.values())
        self.assertFalse(set(L.ROOM_STYLES) & taken)
        self.assertGreater(len(set(site.room_style.values())), 8)
        for cell, k in maze.chamber_of.items():
            for d in mz.HORIZONTAL:
                j = maze.chamber_of.get((cell[0] + d[0], cell[1] + d[1], cell[2]))
                if j is not None and j != k:
                    self.assertNotEqual(site.room_style[k], site.room_style[j])


class RoomDoors(unittest.TestCase):
    def test_doors_go_on_dead_end_rooms_and_a_third_that_many_along_the_route(self):
        for seed in (3, 4, 5):
            maze = rooms_best("f1", 18, 4, seed=seed)
            site = rooms_site(maze, doors=6)
            marked = {frozenset((c.fork, c.toward)) for c in maze.clues}
            route = set(zip(maze.solution, maze.solution[1:]))
            on_route = [(a, b) for a, b in site.doors if (a, b) in route or (b, a) in route]
            dead_end = [(a, b) for a, b in site.doors if (a, b) not in on_route]
            with self.subTest(seed=seed):
                self.assertEqual(len(on_route), 2)
                self.assertEqual(len(site.doors), 6)
                for a, b in site.doors:
                    self.assertNotIn(frozenset((a, b)), marked)
                for a, b in dead_end:
                    room = maze.rooms[maze.chamber_of[a] if a in maze.chamber_of else maze.chamber_of[b]]
                    self.assertIn(room.kind, ("small", "medium"))
                    self.assertEqual(len(mz.place_exits(maze, maze.chamber_of.get(a, maze.chamber_of.get(b)))), 1)
                # Along the route they're spread out, not side by side.
                spots = sorted(maze.solution.index(a) for a, _ in on_route)
                self.assertGreater(spots[1] - spots[0], len(maze.solution) // 6)
                self.assertEqual(site.problems(), [])

    def test_no_doors_means_no_door_blocks(self):
        site = rooms_site(rooms_best("f1", 18, 4), doors=0)
        self.assertEqual(site.doors, [])
        self.assertFalse(any(b.startswith("wooden_door") for b in site.blocks.values()))


class RoomCommands(unittest.TestCase):
    def test_replaying_the_build_commands_reproduces_the_planned_blocks(self):
        site = rooms_site(rooms_best("f1", 12, 3))
        self.assertGreater(len(site.doors), 0)
        origin = (100, 64, -200)
        pack = P.Pack(site, origin, P.Options(pet="wolf", pet_name="Pebble"), "test")
        commands = pack.build_commands()
        self.assertLess(len(commands), 30_000)
        world = {}
        written = []  # door blocks in the order the commands write them
        for cmd in commands:
            m = FILL.fullmatch(cmd)
            self.assertIsNotNone(m, cmd)
            x1, y1, z1, x2, y2, z2 = map(int, m.groups()[:6])
            volume = (x2 - x1 + 1) * (y2 - y1 + 1) * (z2 - z1 + 1)
            self.assertLessEqual(volume, P.FILL_LIMIT, cmd)
            for x in range(x1, x2 + 1):
                for y in range(y1, y2 + 1):
                    for z in range(z1, z2 + 1):
                        world[(x, y, z)] = m.group(7)
                        if m.group(7).startswith("wooden_door"):
                            written.append((x, y, z))
        ox, oy, oz = origin
        wrong = [p for p, b in site.blocks.items() if world.get((p[0] + ox, p[1] + oy, p[2] + oz)) != b]
        self.assertEqual(wrong, [])
        for index, (x, y, z) in enumerate(written):
            if site.blocks[(x - ox, y - oy, z - oz)].endswith("true]"):
                self.assertIn((x, y - 1, z), written[:index])


class RoomsOnTheDashboard(unittest.TestCase):
    def test_players_inside_halls_get_progress_hints_and_a_trail_through_open_air(self):
        maze = rooms_best("f1", 18, 4, seed=4)
        site = rooms_site(maze)
        m = DashMaze("t", maze, site, (1000, 60, -500))
        on_route = {maze.chamber_of[c] for c in maze.solution if c in maze.chamber_of}

        def world(x, y, z):
            return (x + 1000 + 0.5, y + 60, z - 500 + 0.5)

        hall = next(k for k in sorted(on_route) if maze.rooms[k].kind == "hall" and maze.rooms[k].core)
        room = maze.rooms[hall]
        y = site.H * room.floor + 1
        cell = min(room.cells)
        # On a wall line between two cells of the hall.
        wall_line = next(
            (site.P * max(a[0], b[0]), site.cell_x(a[1]) + 1)
            for a in sorted(room.cells)
            for b in sorted(room.cells)
            if b[0] == a[0] + 1 and b[1] == a[1]
        )
        spots = [(wall_line[0], y, wall_line[1])]
        # Under a set piece, in the middle of the core.
        box = site.core_box(hall)
        spots.append(((box.x1 + box.x2) // 2, y, (box.z1 + box.z2) // 2))
        for spot in spots:
            with self.subTest(spot=spot):
                got = m.progress(*world(*spot))
                self.assertIsNotNone(got)
                self.assertIn("on_route", got)
                self.assertTrue(m.hint(*world(*spot), 0))
        # In the upper half of a tall hall.
        talls = [k for k, r in enumerate(maze.rooms) if r.tall]
        self.assertTrue(talls)
        room = maze.rooms[talls[0]]
        upper = (site.cell_x(min(room.cells)[0]) + 1, site.H * (room.floor + 1) + 2, site.cell_x(min(room.cells)[1]) + 1)
        self.assertIsNotNone(m.progress(*world(*upper)))
        self.assertEqual(m.cell(*world(*upper))[2], room.floor)
        # The trail from the entrance only passes through passable blocks. It runs near the
        # ceiling, so where it crosses a door it clips the solid block above the door itself.
        door_columns = {(x, z) for x, _, z in site.door_blocks}
        for x, py, z in m.trail(*world(*site.feet(maze.entrance)), steps=60):
            rel = (int(x) - 1000, int(py) - 60, math.floor(z) + 500)
            if (rel[0], rel[2]) not in door_columns:
                self.assertTrue(L.is_passable(site.block(rel)), (x, py, z, site.block(rel)))


class WholeRoomsAreOnTheRoute(unittest.TestCase):
    def setUp(self):
        self.maze = rooms_best("f1", 18, 4, seed=4)
        self.site = rooms_site(self.maze)
        self.m = DashMaze("t", self.maze, self.site, (1000, 60, -500))

    def at(self, cell):
        x, y, z = self.site.feet(cell)
        return (x + 1000 + 0.5, y + 60, z - 500 + 0.5)

    def test_nobody_in_a_room_the_route_crosses_is_told_they_are_lost(self):
        maze, m = self.maze, self.m
        crossed = {maze.chamber_of[c] for c in maze.solution if c in maze.chamber_of}
        cells = [c for k in crossed for c in maze.rooms[k].cells]
        self.assertGreater(len([c for c in cells if c not in m.route]), 50)
        for cell in cells:
            hint = m.hint(*self.at(cell), 0)
            self.assertTrue(hint and "leads nowhere" not in hint, (cell, hint))
            self.assertTrue(m.progress(*self.at(cell))["on_route"], cell)
            self.assertIsNone(m.back_to_route(*self.at(cell)), cell)

    def test_inside_such_a_room_progress_sits_within_the_room_and_the_way_ahead_joins_the_route(self):
        maze, m = self.maze, self.m
        route = {c: i for i, c in enumerate(maze.solution)}
        for k in sorted({maze.chamber_of[c] for c in maze.solution if c in maze.chamber_of}):
            inside = [route[c] for c in maze.rooms[k].cells if c in route]
            for cell in sorted(maze.rooms[k].cells):
                path = m.way_ahead(*self.at(cell), steps=10_000)
                self.assertEqual(path[0], cell)
                for a, b in zip(path, path[1:]):
                    self.assertIn(b, maze.adj[a])
                if cell not in route:
                    leave = path.index(maze.solution[max(inside)])
                    self.assertEqual(path[leave:], maze.solution[max(inside) :][: len(path) - leave], (k, cell))
                    pct = m.progress(*self.at(cell))["pct"]
                    low, high = (round(100 * i / (len(route) - 1)) for i in (min(inside), max(inside)))
                    self.assertTrue(low <= pct <= high, (k, cell, pct))

    def test_wrong_branches_still_read_as_lost(self):
        maze, m = self.maze, self.m
        crossed = {maze.chamber_of[c] for c in maze.solution if c in maze.chamber_of}
        lost = [c for c in maze.adj if c not in m.route and maze.chamber_of.get(c) not in crossed]
        self.assertGreater(len(lost), 100)
        for cell in lost:
            self.assertFalse(m.progress(*self.at(cell))["on_route"], cell)
            self.assertTrue(m.hint(*self.at(cell), 0).startswith("This way leads nowhere."), cell)

    def test_in_the_corridors_layout_only_the_route_cells_themselves_are_on_it(self):
        maze = best("f1", 18, 4)
        site = full_site(maze)
        m = DashMaze("t", maze, site, (1000, 60, -500))
        route = set(maze.solution)
        for cell in maze.adj:
            x, y, z = site.feet(cell)
            self.assertEqual(m.progress(x + 1000.5, y + 60, z - 499.5)["on_route"], cell in route, cell)


class BlockNamesAreCheckedBeforeAnythingChanges(unittest.TestCase):
    def test_a_block_the_server_doesnt_know_stops_the_build_before_the_seed_is_saved_or_the_pack_installed(self):
        maze = rooms_best("f1", 18, 4, seed=4)
        world = C.WorldConfig(name="keep", port=19132)
        m = world.maze
        m.size, m.floors, m.theme, m.layout, m.seed, m.x, m.y = 18, 4, "f1", "rooms", maze.spec.seed, 10, 64

        def test_blocks(checks, missing_ok=False, **_):
            return {pos: None for pos, value in checks if value != "yellow_terracotta"}

        with (
            tempfile.TemporaryDirectory() as d,
            mock.patch.object(cli, "ensure_running"),
            mock.patch.object(cli, "world_dir", return_value=Path(d)),
            mock.patch.object(cli, "install_pack") as install,
            mock.patch.object(cli, "start_world") as start,
            mock.patch.object(C.WorldConfig, "save") as save,
            mock.patch.object(cli.S, "send"),
            mock.patch.object(cli.S, "wait_loaded"),
            mock.patch.object(cli.S, "test_blocks", side_effect=test_blocks),
        ):
            with self.assertRaisesRegex(SystemExit, "yellow_terracotta"):
                cli.build(world, C.ServerConfig(), quiet=True)
        save.assert_not_called()
        install.assert_not_called()
        start.assert_not_called()


class RoomsConfig(unittest.TestCase):
    def test_a_world_file_from_before_rooms_still_builds_the_corridors_maze(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "WORLDS", Path(d)):
            (Path(d) / "old.toml").write_text(
                'gamemode = "creative"\nport = 19132\n[maze]\nsize = 18\nfloors = 4\ntheme = "f1"\nseed = 1465403960\n'
            )
            world = C.load_world("old")
        self.assertEqual(world.maze.layout, "corridors")
        self.assertEqual(
            cli.maze_spec(world.maze),
            mz.MazeSpec(size=18, floors=4, seed=1465403960, theme="f1", clue_rate=0.5, chambers=1, atrium=True),
        )

    def test_the_rooms_settings_are_checked(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "WORLDS", Path(d)):
            for bad in ('size = 18\nlayout = "mansion"', 'size = 8\nlayout = "rooms"', "room_share = 0.9", "clue_taper = 2", "doors = 99"):
                (Path(d) / "x.toml").write_text(f"port = 19132\n[maze]\n{bad}\n")
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "x.toml: "):
                    C.load_world("x")


if __name__ == "__main__":
    unittest.main()
