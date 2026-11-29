import json
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _home  # noqa: E402,F401  (first, so the data dir is a temp folder)
from mcworld import cli  # noqa: E402
from mcworld import lan  # noqa: E402
from mcworld import paths  # noqa: E402


class DataDir(unittest.TestCase):
    def test_every_data_path_follows_blockyard_home(self):
        script = """
import json
from mcworld import activity, backup, config, house, power, preview, server
print(json.dumps([str(p) for p in (
    config.WORLDS, config.SERVER_FILE, server.INSTANCES, server.cancel_flag(1), activity.ROOT, backup.BACKUPS,
    house.BLUEPRINTS, preview.OUT, power.DIR, power.LOG)]))
"""
        with tempfile.TemporaryDirectory() as d:
            home = Path(d).resolve()
            out = subprocess.run([sys.executable, "-c", script], cwd=REPO, env={"BLOCKYARD_HOME": str(home), "PATH": "/usr/bin:/bin"},
                                 capture_output=True, text=True, check=True)
        found = [Path(p) for p in json.loads(out.stdout)]
        self.assertEqual(len(found), 10)
        for path in found:
            self.assertTrue(path.is_relative_to(home), path)
            self.assertFalse(path.is_relative_to(REPO), path)

    def test_the_background_dashboard_records_the_data_dir_and_a_stable_launcher(self):
        with tempfile.TemporaryDirectory() as d:
            home, data = Path(d) / "home", Path(d) / "data"
            run = mock.Mock(side_effect=lambda cmd, **kw: mock.Mock(returncode=1 if cmd[1] == "print" else 0))
            with mock.patch("mcworld.cli.Path.home", return_value=home), mock.patch("mcworld.cli.DATA", data), \
                    mock.patch("mcworld.cli.launcher", return_value=Path("/opt/homebrew/bin/blockyard")), \
                    mock.patch("subprocess.run", run), mock.patch("builtins.print"):
                cli.launch_agent(cli.DASHBOARD_AGENT, ["dashboard", "--no-open"], install=True)
            plist = plistlib.loads((home / "Library" / "LaunchAgents" / f"{cli.DASHBOARD_AGENT}.plist").read_bytes())
        self.assertEqual(plist["ProgramArguments"], ["/opt/homebrew/bin/blockyard", "dashboard", "--no-open"])
        self.assertEqual(plist["EnvironmentVariables"]["BLOCKYARD_HOME"], str(data))
        self.assertEqual(plist["WorkingDirectory"], str(data))
        self.assertEqual(plist["StandardOutPath"], str(data / "server" / "activity" / "dashboard.log"))

    def test_the_lan_relay_runs_a_copy_in_the_data_dir_not_the_code_dir(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            with mock.patch("mcworld.lan.DATA", data), mock.patch("mcworld.lan.S.ensure_network"), \
                    mock.patch("subprocess.run") as run:
                lan.install()
            self.assertTrue((data / "server" / "lan" / "mcworld" / "lan.py").exists())
            self.assertFalse((data / "server" / "lan" / "mcworld" / "__pycache__").exists())
            args = run.call_args_list[-1].args[0]
        self.assertEqual(args[:2], ["docker", "run"])
        self.assertIn(f"{data}:/data:ro", args)
        self.assertIn("BLOCKYARD_HOME=/data", args)
        self.assertFalse([a for a in args if str(paths.CODE) in a], args)


if __name__ == "__main__":
    unittest.main()
