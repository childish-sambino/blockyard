import math
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _home  # noqa: E402,F401  (first, so the data dir is a temp folder)
from mcworld import coaster as R  # noqa: E402
from mcworld import pack as P  # noqa: E402
from test_dashboard import run_script  # noqa: E402

# A small closed ride: out of the station, over a hump, a gentle climb, a lift, off the end of the
# track, a vertical drop, a loop, a helix down, and round the corners back into the station.
RIDE = {
    "start": [0, 0, 0, "N"],
    "pieces": [
        ["station", 12], ["straight", 4], ["turn", "right"], ["airtime", 4], ["climb", 6],
        ["lift", 30], ["straight", 4], ["gap", 16, 10], ["straight", 2], ["drop", 20], ["loop"],
        ["straight", 10], ["helix", "right", 1, -6, 8], ["turn", "right"], ["straight", 2],
    ],
    "names": {"lift": 5, "edge": 7, "drop": 9, "loop": 10},
    "events": [
        {"at": "lift", "shake": [1, 2], "sound": "ambient.weather.thunder"},
        {"at": "edge", "dark": 1, "lightning": [30, 10, -20]},
        {"at": "drop", "dragon": {"until": "loop", "ahead": 0.6, "swing": 6, "up": 4, "period": 3}},
    ],
}


def piece_samples(ride, i):
    return [s for s in R.samples(ride) if s["i"] == i]


class Pieces(unittest.TestCase):
    def test_pieces_end_on_whole_blocks_facing_a_compass_direction_so_four_turns_close_a_square(self):
        square = {"start": [5, 3, 7, "E"], "pieces": [["straight", 10], ["turn", "left", 8]] * 4}
        lay = R.layout(square)
        for kind, args, kw, pos, h, end, h2 in lay:
            self.assertTrue(all(abs(v - round(v - 0.5) - 0.5) < 1e-9 for v in (end[0], end[2])), (kind, end))
            self.assertIn(h2, "NESW")
        self.assertEqual(lay[-1][5], lay[0][3])
        self.assertEqual(lay[-1][6], "E")

    def test_a_straight_stays_on_its_grid_line_for_its_whole_length(self):
        ride = {"start": [0, 10, 0, "W"], "pieces": [["straight", 120]]}
        rails = {(x, y, z) for (x, y, z), b in R.track(ride).items() if y == 10}
        self.assertEqual({z for _, _, z in rails}, {-1, 0, 1})  # 3 wide, never drifting off the line
        self.assertEqual(len(rails), 3 * 121)  # from the middle of its first block to the middle of its last
        # A tie across the middle every other block, evenly.
        ties = sorted(x for (x, y, z), b in R.track(ride).items() if z == 0 and b == "black_concrete")
        self.assertEqual({b - a for a, b in zip(ties, ties[1:])}, {2})

    def test_every_slope_runs_at_its_grade_between_level_ends(self):
        for grade, rise in (("gentle", R.GENTLE), ("steep", R.STEEP)):
            ride = {"start": [0, 0, 0, "N"], "pieces": [["straight", 4], ["climb", 20, grade], ["straight", 4]]}
            ss = piece_samples(ride, 1)
            slopes = [(b["p"][1] - a["p"][1]) / math.dist((a["p"][0], a["p"][2]), (b["p"][0], b["p"][2])) for a, b in zip(ss, ss[1:])]
            self.assertAlmostEqual(max(slopes), rise, places=2)
            self.assertLess(slopes[0], 0.1)  # eased in from level
            self.assertLess(slopes[-1], 0.1)  # and back out to it
            self.assertAlmostEqual(R.layout(ride)[1][5][1], 20)

    def test_the_rider_sits_on_top_of_the_track_everywhere_but_over_the_top_of_the_loop(self):
        ss = R.samples(RIDE)
        loop = RIDE["names"]["loop"]
        self.assertTrue(all(s["up"][1] > -0.01 for s in ss if s["i"] != loop and s["track"]))
        upright = [s for s in ss if s["kind"] in ("turn", "helix", "straight", "station")]
        self.assertTrue(all(s["up"][1] > 0.99 for s in upright))
        top = max(piece_samples(RIDE, loop), key=lambda s: s["p"][1])
        self.assertLess(top["up"][1], -0.9)
        # Straight down the drop, facing down it.
        fall = [s for s in piece_samples(RIDE, RIDE["names"]["drop"]) if s["t"][1] < -0.99]
        self.assertGreater(len(fall), 20)

    def test_the_car_speeds_up_downhill_and_slows_uphill(self):
        ss = R.samples(RIDE)
        drop = piece_samples(RIDE, RIDE["names"]["drop"])
        self.assertGreater(drop[-1]["speed"], drop[0]["speed"] + 5)
        lift = piece_samples(RIDE, RIDE["names"]["lift"])
        self.assertAlmostEqual(lift[-1]["speed"], R.SPEEDS["lift"], delta=0.5)
        self.assertAlmostEqual(ss[-1]["speed"], ss[-2]["speed"], delta=1)


class Track(unittest.TestCase):
    def test_the_track_never_blocks_a_rider_and_stops_where_it_runs_out(self):
        blocks = R.track(RIDE)
        self.assertFalse(set(blocks) & R.clearance(RIDE))
        self.assertEqual(R.crossings(RIDE), {})
        gap = piece_samples(RIDE, RIDE["names"]["edge"])
        # Past the edge's own block, which is the last of the track before it.
        falling = {R.cell(s["p"]) for s in gap[8:] if not s["track"]}
        self.assertGreater(len(falling), 15)
        self.assertFalse(falling & set(blocks))
        # Track again where it catches the car.
        self.assertTrue(any(s["track"] for s in gap))
        # Supports reach the ground under upright stretches, never through a rider or other track.
        pillars = {(x, z) for (x, y, z), b in blocks.items() if y == 1 and b == "white_concrete"}
        self.assertGreaterEqual(len(pillars), 4)

    def test_a_layout_that_runs_into_itself_is_reported(self):
        # Three right turns and back across the first straight at the same height: a level crossing.
        loop_back = [["straight", 20], ["turn", "right"], ["turn", "right"], ["straight", 4], ["turn", "right"]]
        bad = {"start": [0, 0, 0, "N"], "pieces": loop_back + [["straight", 20]]}
        self.assertTrue(R.crossings(bad))
        # Climbing over it instead clears the riders below.
        ok = {"start": [0, 0, 0, "N"], "pieces": [["straight", 20], ["turn", "right"], ["climb", 6], ["turn", "right"],
                                                 ["straight", 4], ["turn", "right"], ["straight", 20]]}
        self.assertEqual(R.crossings(ok), {})

    def test_the_station_has_a_platform_and_a_button_on_a_post_and_sets_riders_down_on_it(self):
        blocks, marks = R.decor(RIDE)
        bx, by, bz = marks["button"]
        self.assertIn("stone_button", blocks[marks["button"]])
        self.assertNotIn(blocks.get((bx, by - 1, bz)), (None, "air"))
        ex, ey, ez = marks["exit"]
        self.assertEqual(blocks[(ex, ey - 1, ez)], "smooth_stone")  # standing on the platform
        self.assertEqual(ey, 1)  # level with the ground, so it's a walk on


class Effects(unittest.TestCase):
    def test_a_splash_throws_up_a_plume_that_rises_breaks_up_and_is_gone_without_touching_the_ride(self):
        ride = {"start": [0, 3, 0, "E"], "pieces": [["station", 12], ["splash", 14], ["straight", 10]]}
        frames = R.splash_frames(ride, 1)
        keep_off = R.clearance(ride) | set(R.track(ride))
        world = {}
        tops = []
        for t, frame in frames:
            for c, b in frame:
                self.assertNotIn(c, keep_off)
                world[c] = b
            solid = [c for c, b in world.items() if b != "air"]
            tops.append(max((y for _, y, _ in solid), default=None))
        self.assertLess(tops[0], tops[3])  # it climbs
        self.assertGreaterEqual(tops[3] - 3, 9)  # high over the pool
        # Some of it goes up over the track ahead of the car, in front of a rider looking forward.
        _, _, _, (sx, sy, sz), h, _, _ = R.layout(ride)[1]
        ahead = [c for _, frame in frames for c, b in frame if b != "air" and c[0] > sx + 6 and abs(c[2] - sz) <= 1]
        self.assertTrue(ahead)
        self.assertTrue(all(b == "air" for b in world.values()))  # and nothing's left
        # As commands for the world script, in world coordinates.
        w = R.world_ride(ride, 100, -61, 200)
        sets = [c for e in w["events"] for c in e.get("run", []) if c.startswith("setblock")]
        self.assertEqual(len(sets), sum(len(f) for _, f in frames))
        x, y, z = next(iter(frames[0][1]))[0]
        self.assertIn(f"setblock {x + 100} {y - 61} {z + 200} ", " ".join(sets))

    def test_the_car_rumbles_like_a_minecart_on_the_lift_hill_and_nowhere_else(self):
        rumble = R.rolling(RIDE)
        times = R.piece_times(RIDE)
        lift = (times[RIDE["names"]["lift"]], times[RIDE["names"]["lift"] + 1])
        self.assertGreater(len(rumble), 2)
        self.assertTrue(all(lift[0] - 0.01 <= t < lift[1] for t, _, _ in rumble))
        w = R.world_ride(RIDE, 0, 0, 0)
        self.assertTrue(any(c.startswith("playsound minecart.base @s") for e in w["events"] for c in e.get("run", [])))


class Ride(unittest.TestCase):
    def test_events_land_on_the_keyframe_their_piece_starts_in_world_coordinates(self):
        w = R.world_ride(RIDE, 100, -61, 200)
        times = R.piece_times(RIDE)
        shake = next(e for e in w["events"] if any("camerashake" in c for c in e.get("run", [])))
        self.assertEqual(shake["t"], round(times[RIDE["names"]["lift"]] * R.TICKS / R.KEY))
        self.assertIn("playsound ambient.weather.thunder @s ~ ~ ~ 1 1", shake["run"])
        dark = next(e for e in w["events"] if any("blindness" in c for c in e.get("run", [])))
        self.assertIn("summon lightning_bolt 130 -51 180", dark["run"])
        dragon = next(e for e in w["events"] if "dragon" in e)
        self.assertGreater(dragon["dragon"]["until"], dragon["t"])
        bx, by, bz = R.decor(RIDE)[1]["button"]
        self.assertEqual(w["button"], [bx + 100, by - 61, bz + 200])
        # The lift hill's chain clanks every second without being asked.
        clanks = [e for e in w["events"] if any("random.click" in c for c in e.get("run", []))]
        lift_secs = times[RIDE["names"]["lift"] + 1] - times[RIDE["names"]["lift"]]
        self.assertEqual(len(clanks), int(lift_secs) - 1)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_riders_are_carried_to_the_end_in_a_seat_with_the_dragon_in_view_and_nothing_outlives_them(self):
        w = R.world_ride(RIDE, 0, 0, 0)
        files, _ = P.tracker_files("park", ride=w)
        r = run_script(files["scripts/main.js"], "ride.mjs")
        self.assertEqual(r["beforeStart"], 0)  # another button does nothing
        self.assertIn("mz_riding", r["startTags"])
        for lock in ("movement", "dismount", "jump", "sneak"):
            self.assertIn(f"inputpermission set @s {lock} disabled", r["startCommands"])
        # The rider sits down facing down the track, in one seat that's carried through every keyframe
        # (with their eyes on it), turned round because a rider's look is held opposite the seat's yaw.
        # Their own camera is never taken over, so they can look around.
        self.assertEqual(r["cameras"], 0)
        self.assertEqual(r["startYaw"], w["frames"][0][3])
        self.assertEqual(r["seatsAtStart"], 1)
        path, key = r["path"], w["key"]
        for i, f in enumerate(w["frames"][1:-1], start=1):
            x, y, z, yaw = path[i * key - 1]
            self.assertAlmostEqual(x, f[0], places=3)
            self.assertAlmostEqual(y + w["seatEye"], f[1], places=3)
            self.assertAlmostEqual(yaw, f[3] + 180, places=3)
        # The dragon flies up the track ahead, in front of a rider looking down the track (and it isn't
        # sitting on them).
        self.assertGreater(len(r["dragonView"]), 20)
        for tick, d in r["dragonView"]:
            sx, sy, sz, _ = path[tick - 1]
            f = w["frames"][min(tick // key, len(w["frames"]) - 1)]
            fwd = (-math.sin(math.radians(f[3])), math.cos(math.radians(f[3])))
            to = (d["x"] - sx, d["z"] - sz)
            self.assertGreater(math.hypot(*to), 4)
            angle = math.degrees(math.acos(max(-1, min(1, (fwd[0] * to[0] + fwd[1] * to[1]) / math.hypot(*to)))))
            self.assertLess(angle, 90, (tick, d, f))
        # Events ran as the rider; both riders' dragons flew at once, the one whose rider left went with
        # them, and none is left at the end. Neither is any seat.
        self.assertTrue(any(c.startswith("camerashake add @s 1 2") for c in r["commands"]))
        self.assertTrue(any(c.startswith("summon lightning_bolt") for c in r["commands"]))
        self.assertEqual(r["dragonsSeen"], 2)
        self.assertEqual(r["dragonsAfterBLeft"], 1)
        self.assertEqual(r["dragonsAtEnd"], 0)
        self.assertEqual(r["seatsAtEnd"], 0)
        # At the end: free to move and get off again, set down at the exit, untagged.
        self.assertNotIn("mz_riding", r["endTags"])
        for lock in ("movement", "dismount", "jump", "sneak"):
            self.assertIn(f"inputpermission set @s {lock} enabled", r["commands"])
        ex, ey, ez = R.decor(RIDE)[1]["exit"]
        self.assertEqual(r["lastTeleport"], {"x": ex + 0.5, "y": ey, "z": ez + 0.5})
        # The rider who left mid-ride comes back still tagged and is let go at the exit.
        b = r["bAfterReturn"]
        self.assertEqual(b["tags"], [])
        self.assertIn("inputpermission set @s dismount enabled", b["commands"])
        self.assertEqual(b["at"], {"x": ex + 0.5, "y": ey, "z": ez + 0.5})
        self.assertTrue(r["rideAgain"])


if __name__ == "__main__":
    unittest.main()
