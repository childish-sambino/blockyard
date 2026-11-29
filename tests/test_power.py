import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _home  # noqa: E402,F401  (first, so the data dir is a temp folder)
from mcworld import cli  # noqa: E402
from mcworld import power  # noqa: E402
from mcworld import server as S  # noqa: E402


class Runs(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        for patch in (mock.patch.object(power, "DIR", self.dir / "power"), mock.patch.object(power, "LOG", self.dir / "power.log"),
                      mock.patch("mcworld.server.cancel_flag", lambda pid: self.dir / f"cancel-stop-{pid}")):
            patch.start()
            self.addCleanup(patch.stop)

    def sleeper(self):
        """A live process whose pid can stand in for another `blockyard` run."""
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc

    def test_a_run_in_another_process_is_seen_until_that_process_dies(self):
        proc = self.sleeper()
        power._write("w", {"action": "starting", "pid": proc.pid, "started": 0, "warn_until": None})
        self.assertEqual(power.state("w")["busy"], "starting")
        with self.assertRaisesRegex(ValueError, "already starting"):
            with power.running(["w"], "starting"):
                self.fail("a second run took the world")
        proc.kill()
        proc.wait()
        self.assertIsNone(power.state("w")["busy"])
        self.assertFalse((self.dir / "power" / "w.json").exists())

    def test_a_failed_run_is_reported_until_the_next_one(self):
        with self.assertRaises(S.ServerError):
            with power.running(["w"], "starting"):
                raise S.ServerError("the server container stopped")
        self.assertEqual(power.state("w")["failed"], "Start failed: the server container stopped")
        self.assertIsNone(power.state("w")["busy"])
        with power.running(["w"], "stopping"):
            self.assertIsNone(power.state("w")["failed"])
        self.assertEqual(power.state("w"), {"busy": None, "cancellable": False, "failed": None, "pid": None})

    def test_status_json_lists_every_world_with_its_run_state(self):
        proc = self.sleeper()
        power._write("x", {"action": "starting", "pid": proc.pid, "started": 0, "warn_until": None})
        world = mock.Mock(port=19132, title="")
        out = io.StringIO()
        with mock.patch("mcworld.power.names", return_value=["w", "x"]), \
                mock.patch("mcworld.power.S.running_worlds", return_value=["w"]), \
                mock.patch("mcworld.power.A.sync") as sync, \
                mock.patch("mcworld.power.A.load", side_effect=lambda n: [{"ts": "2026-11-16T15:00:00.000000001Z", "e": "join", "n": "Ash"}] if n == "w" else []), \
                mock.patch("mcworld.power.C.load_world", return_value=world), \
                mock.patch("mcworld.cli.C.load_server", return_value=mock.Mock(world="w")), \
                contextlib.redirect_stdout(out):
            cli.main(["status", "--json"])
        report = json.loads(out.getvalue())
        self.assertEqual(set(report), {"worlds", "log", "dashboard"})
        by_name = {w["name"]: w for w in report["worlds"]}
        for w in by_name.values():
            self.assertLessEqual({"name", "title", "running", "port", "online", "busy", "cancellable", "failed"}, set(w))
        self.assertEqual(by_name["w"]["online"], ["Ash"])
        self.assertTrue(by_name["w"]["running"])
        self.assertEqual(by_name["x"]["busy"], "starting")
        sync.assert_called_once_with("w")
        self.assertEqual(report["dashboard"], "http://localhost:8766/")

    def test_down_cancel_calls_off_another_process_s_countdown(self):
        proc = self.sleeper()
        power._write("w", {"action": "stopping", "pid": proc.pid, "started": 0, "warn_until": time.time() + 30})
        with mock.patch("mcworld.cli.C.load_server", return_value=mock.Mock(world="w")), contextlib.redirect_stdout(io.StringIO()):
            cli.main(["down", "w", "--cancel"])
        self.assertTrue((self.dir / f"cancel-stop-{proc.pid}").exists())
        proc.kill()
        proc.wait()
        with mock.patch("mcworld.cli.C.load_server", return_value=mock.Mock(world="w")), self.assertRaises(SystemExit) as refused:
            cli.main(["down", "w", "--cancel"])
        self.assertIn("isn't stopping", refused.exception.code)

    def test_a_dead_runs_record_is_not_deleted_over_a_new_runs(self):
        live = self.sleeper()
        power._write("w", {"action": "starting", "pid": 2 ** 22 + 1, "started": 0, "warn_until": None})

        def new_run_starts(pid):
            # The new run writes its record just after the dead pid was read and found gone.
            power._write("w", {"action": "stopping", "pid": live.pid, "started": 0, "warn_until": None})
            return False

        with mock.patch.object(power, "_alive", side_effect=lambda pid: pid == live.pid or new_run_starts(pid)):
            seen = power.state("w")
        self.assertEqual(seen["busy"], "stopping")
        self.assertEqual(power._read("w")["pid"], live.pid)

    def test_down_shows_the_countdown_as_cancellable_while_it_runs(self):
        during = []

        def countdown(seconds):
            during.append(power.state("w"))
            return True

        args = mock.Mock(cancel=False, all=False, warn=30)
        with mock.patch.object(S, "CURRENT", "w"), mock.patch.object(S, "running", return_value=True), \
                mock.patch.object(cli.A, "sync"), mock.patch.object(cli.A, "load", return_value=[]), \
                mock.patch.object(cli.A, "online", return_value=["Ash"]), mock.patch.object(S, "send"), \
                mock.patch.object(cli, "countdown_cancelled", side_effect=countdown), contextlib.redirect_stdout(io.StringIO()):
            cli.cmd_down(args)
        self.assertEqual([(s["busy"], s["cancellable"]) for s in during], [("stopping", True)])
        self.assertIsNone(power.state("w")["busy"])

    def test_up_records_the_start_while_the_server_comes_up(self):
        during = []
        world = mock.Mock(maze=mock.Mock(enabled=False))
        args = mock.Mock(all=False)
        with mock.patch.object(S, "CURRENT", "w"), mock.patch.object(cli.C, "load_server"), \
                mock.patch.object(cli.C, "load_world", return_value=world), \
                mock.patch.object(cli, "ensure_running", side_effect=lambda *a: during.append(power.state("w")["busy"])), \
                mock.patch.object(cli, "connect_help"), contextlib.redirect_stdout(io.StringIO()):
            cli.cmd_up(args)
        self.assertEqual(during, ["starting"])
        self.assertIsNone(power.state("w")["busy"])


if __name__ == "__main__":
    unittest.main()
