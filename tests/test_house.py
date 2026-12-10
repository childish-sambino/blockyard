import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _home  # noqa: E402,F401  (first, so the data dir is a temp folder)
from mcworld import house as H  # noqa: E402


def blueprint(**extra):
    # Two rooms side by side with one block between them, a door between and a front window.
    return {
        "story": 5,
        "exterior": "brick_block",
        "interior": "smooth_quartz",
        "floors": [
            {
                "rooms": [
                    {"name": "West", "area": [[1, 1, 8, 6]]},
                    {"name": "East", "area": [[10, 1, 15, 6]], "vaulted": True},
                ],
                "doors": [{"box": [9, 3, 9, 3], "h": 3}],
                "windows": [{"box": [3, 7, 5, 7], "y": [1, 3]}],
            }
        ],
        "roofs": [{"box": [-1, -1, 17, 9], "base": 5}],
        **extra,
    }


class HousePlan(unittest.TestCase):
    def setUp(self):
        self.plan = H.Plan(blueprint())
        self.blocks = self.plan.build()

    def test_neighboring_rooms_share_one_wall_and_outside_walls_are_brick_outside_white_inside(self):
        b = self.blocks
        # The single block between the rooms is the shared wall, finished inside on both faces.
        self.assertEqual(b[(9, 2, 1)], "smooth_quartz")
        self.assertEqual(b[(8, 2, 1)], "air")
        self.assertEqual(b[(10, 2, 1)], "air")
        # Outside walls: the interior finish facing the room, brick facing out.
        self.assertEqual(b[(0, 2, 3)], "smooth_quartz")
        self.assertEqual(b[(-1, 2, 3)], "brick_block")
        self.assertEqual((b[(16, 2, 3)], b[(17, 2, 3)]), ("smooth_quartz", "brick_block"))

    def test_doors_and_windows_go_through_the_wall(self):
        b = self.blocks
        self.assertEqual([b[(9, y, 3)] for y in (1, 2, 3)], ["air"] * 3)
        # A window opens the inside layer and puts glass in the brick, with white trim around it.
        self.assertEqual(b[(4, 2, 7)], "air")
        self.assertEqual(b[(4, 2, 8)], "glass_pane")
        self.assertEqual(b[(2, 2, 8)], "white_concrete")
        self.assertEqual(b[(4, 4, 8)], "white_concrete")

    def test_a_vaulted_room_sees_a_lined_roof_and_a_flat_one_gets_a_ceiling(self):
        b = self.blocks
        self.assertEqual(b[(4, 5, 3)], "smooth_quartz")  # flat ceiling at the top of the walls
        column = [b.get((12, y, 3)) for y in range(5, 12)]
        self.assertNotIn("smooth_quartz", column[:1])  # no flat ceiling...
        roof_y = max(y for y in range(5, 12) if b.get((12, y, 3)) in ("deepslate_tiles", "deepslate_tile_slab"))
        self.assertEqual(b[(12, roof_y - 1, 3)], "smooth_quartz")  # ...but the roof is lined underneath

    def test_a_lot_with_no_house_builds_its_structure_and_yard(self):
        # A water tower or a park: features, paving and a fence, but no floors.
        lot = {"floors": [], "features": [{"box": [0, 1, 0, 0, 30, 0], "block": "white_concrete"}],
               "surfaces": [{"box": [-2, -2, 2, -2], "block": "smooth_stone"}], "fences": [{"from": [-3, 3], "to": [3, 3]}]}
        b = H.Plan(lot).build()
        self.assertEqual((b[(0, 30, 0)], b[(1, 0, -2)], b[(0, 1, 3)]), ("white_concrete", "smooth_stone", "spruce_fence"))

    def test_a_tub_with_an_open_side_is_reported_and_an_enclosed_one_is_not(self):
        # A one-wide tub counter with the water in the middle: the room side is open.
        open_tub = [{"box": [3, 1, 2, 3, 1, 4], "block": "smooth_quartz"}, {"box": [3, 1, 3, 3, 1, 3], "block": "water"}]
        # Two wide against the wall: rim on every side.
        closed_tub = [{"box": [1, 1, 1, 2, 1, 4], "block": "smooth_quartz"}, {"box": [1, 1, 2, 1, 1, 3], "block": "water"}]
        self.assertEqual(H.leaks(H.Plan(blueprint(features=open_tub)).build()), [(3, 1, 3)])
        self.assertEqual(H.leaks(H.Plan(blueprint(features=closed_tub)).build()), [])

    def test_holiday_lights_hang_under_the_overhang_and_holiday_pieces_need_them(self):
        tree = [{"box": [30, 1, 30, 30, 9, 30], "block": "spruce_leaves", "holiday": True}]
        off = H.Plan(blueprint(features=tree)).build()
        on = H.Plan(blueprint(features=tree, holiday_lights=True)).build()
        self.assertFalse([b for b in off.values() if b in H.HOLIDAY_LIGHTS])
        self.assertNotIn((30, 5, 30), off)
        self.assertEqual(on[(30, 5, 30)], "spruce_leaves")
        # The roof overhangs the brick only on the south (z 9): the lights run under that eave, against
        # the top of the wall, in alternating colors. Where the roof edge sits on the brick there's no room.
        lights = {p: b for p, b in on.items() if b in H.HOLIDAY_LIGHTS}
        self.assertEqual(sorted(lights), [(x, 4, 9) for x in range(-1, 18)])
        self.assertEqual(len({lights[(x, 4, 9)] for x in range(5)}), 5)
        self.assertEqual({p: b for p, b in on.items() if p not in lights}, {p: b for p, b in on.items() if p in off or p[0] == 30})


class Examples(unittest.TestCase):
    def test_the_example_cottage_loads_by_name_and_builds_without_leaks(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(H, "BLUEPRINTS", Path(d)):
            bp = H.load_blueprint("cottage")
            with self.assertRaisesRegex(FileNotFoundError, "no blueprint 'nope'"):
                H.load_blueprint("nope")
        blocks = H.Plan(bp).build()
        self.assertEqual(H.leaks(blocks), [])
        # The front door is open to the yard through both wall layers.
        for y in (1, 2, 3):
            self.assertEqual((blocks[(4, y, 7)], blocks[(4, y, 8)]), ("air", "air"))


class Rebuilding(unittest.TestCase):
    """A rebuild after the first places only what the blueprint changed, so players' builds elsewhere stay."""

    def run_build(self, data, full=False, names="test", holiday=False, overlay=None, **extra):
        bps = {
            "test": blueprint(origin=[100, 200], area=[-5, -5, 25, 15], spawn=[5, 1, 12], **extra),
            "next door": blueprint(origin=[100, 240], area=[-5, -5, 25, 15], spawn=[5, 1, 12]),
            "lamps": {"overlay": True, "origin": [100, 200], "area": [-5, -5, 25, 15], "spawn": [0, 1, 0], "floors": [],
                      "features": overlay or [{"box": [20, 1, 12, 20, 4, 12], "block": "dark_oak_fence"}]},
        }
        commands = []
        with (
            mock.patch.object(H, "load_blueprint", side_effect=bps.get),
            mock.patch.object(H, "install_tracker", return_value=False),
            mock.patch.object(H, "ground_height", return_value=-61),
            mock.patch.object(H.S, "data_dir", return_value=data),
            mock.patch.object(H.S, "run", side_effect=lambda cmds, **_: commands.extend([cmds] if isinstance(cmds, str) else cmds) or []),
            mock.patch.object(H.S, "wait_loaded"),
            mock.patch.object(H.B, "take") as take,
            mock.patch.object(H.S, "test_blocks", return_value={}),
            mock.patch("mcworld.cli.ensure_running"),
            mock.patch("mcworld.cli.world_dir", return_value=data / "nothing"),
        ):
            H.build(mock.Mock(blueprint=names, holiday_lights=holiday), None, full=full)
        self.spawns = [c for c in commands if c.startswith("setworldspawn")]
        self.snapshots = [c.args for c in take.call_args_list]
        return [c for c in commands if c.startswith(("fill", "setblock", "structure"))]

    def test_only_the_blocks_the_blueprint_changed_are_placed(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            plan = H.Plan(blueprint()).build()
            # The last build had a closet block in the west room and no door between the rooms.
            last = dict(plan)
            last[(4, 1, 3)] = "bookshelf"
            last.update({(9, y, 3): "smooth_quartz" for y in (1, 2, 3)})
            (data / "house-built-test.json").write_text(json.dumps({"gy": -61, "blocks": [[*p, b] for p, b in last.items()]}))
            cmds = self.run_build(data)
            # The bookshelf comes out, the door opens, and nothing else on the lot is touched.
            placed = " | ".join(cmds)
            self.assertIn("104 -60 203", placed)
            self.assertIn("109 -60 203", placed)
            self.assertLessEqual(len(cmds), 3, cmds)
            self.assertFalse(any(" -61 " in c and "grass_block" in c for c in cmds), cmds)
            # And the record now holds this build, so the next one starts from it.
            self.assertEqual(len(json.loads((data / "house-built-test.json").read_text())["blocks"]), len(plan))

    def test_the_first_build_clears_the_lot(self):
        with tempfile.TemporaryDirectory() as d:
            cmds = self.run_build(Path(d))
            self.assertIn("fill 95 -61 195 125 -61 215 grass_block", cmds)

    def test_a_second_house_clears_only_its_own_lot_and_the_first_keeps_the_spawn(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            plan = H.Plan(blueprint()).build()
            (data / "house-built-test.json").write_text(json.dumps({"gy": -61, "blocks": [[*p, b] for p, b in plan.items()]}))
            cmds = self.run_build(data, names="test, next door")
            # The built house is unchanged, so only the new lot (z 235 to 255) is cleared and built.
            self.assertIn("fill 95 -61 235 125 -61 255 grass_block", cmds)
            self.assertFalse([c for c in cmds if " 195 " in c or " 215 " in c], cmds)
            self.assertEqual(self.spawns, ["setworldspawn 105 -60 212"])
            # One snapshot of the finished build, for the dashboard's map.
            self.assertEqual([tag for _, tag in self.snapshots], ["built"])
            self.assertTrue((data / "house-built-next door.json").exists())

    def test_water_goes_in_after_the_walls_that_hold_it(self):
        # A tub whose water sorts ahead of its rim by position; placed in that order, it pours out first.
        tub = [{"box": [1, 1, 1, 2, 1, 4], "block": "smooth_quartz"}, {"box": [1, 1, 2, 1, 1, 3], "block": "water"}]
        with tempfile.TemporaryDirectory() as d:
            cmds = self.run_build(Path(d), features=tub)
        building = [c for c in cmds if c.split()[1::3][:2] != ["95", "125"]]  # past clearing the whole lot
        wet = [i for i, c in enumerate(building) if c.endswith(" water")]
        self.assertTrue(wet)
        self.assertGreater(min(wet), max(i for i, c in enumerate(building) if not c.endswith(" water")), building)

    def test_a_hanging_lantern_goes_in_after_its_chain_and_the_block_it_hangs_from(self):
        # The lantern sorts ahead of its ceiling by position; placed first, it would pop off and drop.
        hang = [{"box": [1, 2, 1, 1, 2, 1], "block": 'lantern ["hanging"=true]'}, {"box": [1, 3, 1, 1, 3, 1], "block": "iron_chain"},
                {"box": [0, 4, 0, 3, 4, 3], "block": "glowstone"}, {"box": [1, 1, 5, 1, 1, 5], "block": "red_carpet"}]
        with tempfile.TemporaryDirectory() as d:
            cmds = self.run_build(Path(d), features=hang)
        at = {name: next(i for i, c in enumerate(cmds) if c.endswith(name)) for name in ("glowstone", "iron_chain", '"hanging"=true]', "red_carpet")}
        self.assertLess(at["glowstone"], at["iron_chain"])
        self.assertLess(at["iron_chain"], at['"hanging"=true]'])
        self.assertGreater(at["red_carpet"], max(i for i, c in enumerate(cmds) if c.endswith("smooth_quartz")))

    def test_what_players_made_in_a_keep_is_saved_when_the_season_ends_and_comes_back_with_it(self):
        tree = [{"box": [20, 1, 12, 20, 4, 12], "block": "spruce_log", "holiday": True},
                {"box": [19, 5, 11, 21, 5, 13], "block": "glowstone", "holiday": True},
                {"box": [19, 1, 10, 19, 2, 10], "block": "dark_oak_fence"}]  # a lamp that stays all year
        keep = {"keeps": [{"name": "tree", "box": [18, 1, 10, 22, 6, 14]}], "features": tree}
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            self.run_build(data, holiday=True, **keep)  # the first build, with the tree up
            # The season ends: the keep is saved before anything in it changes, then cleared and the lamp put back.
            cmds = self.run_build(data, holiday=False, **keep)
            self.assertEqual(cmds[0], "structure save blockyard_test_tree 118 -60 210 122 -55 214 true disk true")
            self.assertIn("fill 118 -60 210 122 -60 214 air", cmds[1:7])
            lamp = cmds.index("fill 119 -60 210 119 -59 210 dark_oak_fence")
            self.assertGreater(lamp, 6)
            saved = json.loads((data / "house-kept-test.json").read_text())["tree"]
            self.assertEqual(saved["structure"], "blockyard_test_tree")
            # Built again with the season off, nothing is saved or cleared.
            self.assertFalse([c for c in self.run_build(data, holiday=False, **keep) if c.startswith("structure")])
            # The season starts: the tree goes up, then the saved copy is loaded over it at the box's low corner.
            loads = [c for c in self.run_build(data, holiday=True, **keep) if c.startswith("structure")]
            self.assertEqual(loads, ["structure load blockyard_test_tree 118 -60 210"])
            # A tree redesigned since then gets built as designed; the old copy stays saved.
            self.run_build(data, holiday=False, **keep)
            tree[1]["block"] = "sea_lantern"
            self.assertFalse([c for c in self.run_build(data, holiday=True, **keep) if c.startswith("structure")])

    def test_an_overlay_places_its_own_blocks_over_the_lot_and_takes_them_away_again(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            plan = H.Plan(blueprint()).build()
            (data / "house-built-test.json").write_text(json.dumps({"gy": -61, "blocks": [[*p, b] for p, b in plan.items()]}))
            cmds = self.run_build(data, names="test, lamps")
            # Nothing is cleared: just the lamp post, on the house's ground.
            self.assertEqual(cmds, ["fill 120 -60 212 120 -57 212 dark_oak_fence"])
            # With the lamp gone from the blueprint, its spot goes back to air.
            cmds = self.run_build(data, names="test, lamps", overlay=[{"box": [0, 1, 0, 0, 1, 0], "block": "lantern"}])
            self.assertEqual(sorted(cmds), sorted(["fill 120 -60 212 120 -57 212 air", "fill 100 -60 200 100 -60 200 lantern"]))

    def test_an_overlay_needs_the_ground_from_a_built_blueprint(self):
        with tempfile.TemporaryDirectory() as d, self.assertRaises(SystemExit):
            self.run_build(Path(d), names="lamps")

    def test_taking_the_holiday_lights_down_touches_only_the_lights(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            lit = H.Plan(blueprint(holiday_lights=True)).build()
            (data / "house-built-test.json").write_text(json.dumps({"gy": -61, "blocks": [[*p, b] for p, b in lit.items()]}))
            cmds = self.run_build(data)
            self.assertEqual(cmds, ["fill 99 -57 209 117 -57 209 air"])

    def test_moving_a_house_clears_it_from_where_it_stood(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            plan = H.Plan(blueprint()).build()
            # Last built 40 blocks further east (origin x 140); the blueprint now puts it at x 100.
            (data / "house-built-test.json").write_text(json.dumps({"gy": -61, "origin": [140, 200], "blocks": [[*p, b] for p, b in plan.items()]}))
            cmds = self.run_build(data)
            placed = " | ".join(cmds)
            # The old north wall row (x 139 to 157) goes back to grass; the new one goes up at x 99 to 117.
            self.assertIn("fill 139 -61 199 157 -61 199 grass_block", placed)
            self.assertIn("fill 99 -61 199 117 -57 199 brick_block", placed)
            self.assertEqual(json.loads((data / "house-built-test.json").read_text())["origin"], [100, 200])


if __name__ == "__main__":
    unittest.main()
