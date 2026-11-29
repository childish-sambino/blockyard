"""Run one Bedrock server container per world and talk to their consoles."""

import re
import subprocess
import time
from datetime import datetime, timezone

from .paths import DATA

INSTANCES = DATA / "server" / "instances"  # one server folder (the container's /data) per world
IMAGE = "itzg/minecraft-bedrock-server:latest"
GAME_PORT = 19132  # the first world's; each world gets its own (see config.assign_port)
DISCOVERY_PORT = 17551  # first world's LAN discovery port on localhost, for running `blockyard lan` by hand
NETWORK = "mcworld"  # Docker network shared by the worlds and the LAN relay container

# The world that commands act on when none is named; `blockyard` sets it from -w or server.toml.
CURRENT = None


def _name(name):
    name = name or CURRENT
    if not name:
        raise ServerError("no world selected")
    return name


def container(name=None):
    return f"mc-{_name(name)}"


def data_dir(name=None):
    return INSTANCES / _name(name)


def env_file(name=None):
    return INSTANCES / f"{_name(name)}.env"


def discovery_port(game_port):
    return DISCOVERY_PORT + (game_port - GAME_PORT) // 2


# Writes stdin lines into the bedrock_server process's console, the same way the
# image's send-command does, so a whole batch goes in one docker exec.
_CONSOLE = (
    'proc=$(find /proc -mindepth 2 -maxdepth 2 -name exe \\( -lname "/data/bedrock_server-*" '
    '-o -lname /usr/local/bin/box64 \\) -printf "%h" -quit); '
    '[ -n "$proc" ] || { echo "bedrock server is not running" >&2; exit 2; }; '
    'cat > "$proc/fd/0"'
)


def cancel_flag(pid):
    """The file `blockyard down --cancel` (or the dashboard) creates to call off the `down` run with this process id during its countdown."""
    return DATA / "server" / f"cancel-stop-{pid}"


class ServerError(Exception):
    pass


def running(name=None):
    out = subprocess.run(
        ["docker", "inspect", "-f", "{{.State.Running}}", container(name)], capture_output=True, text=True
    )
    return out.stdout.strip() == "true"


def running_worlds():
    out = subprocess.run(
        ["docker", "ps", "--filter", "label=mcworld.world", "--format", '{{.Label "mcworld.world"}}'],
        capture_output=True,
        text=True,
    )
    return sorted(out.stdout.split())


def env_text(env):
    return "".join(f"{k}={v}\n" for k, v in env.items())


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def logs(since, name=None):
    out = subprocess.run(["docker", "logs", "--since", since, container(name)], capture_output=True, text=True)
    return (out.stdout + out.stderr).splitlines()


def wait_for(pattern, since, timeout=600, quiet=False, name=None):
    """Wait until a log line matches. Returns the line."""
    deadline = time.time() + timeout
    seen = 0
    while time.time() < deadline:
        lines = logs(since, name)
        for line in lines[seen:]:
            if not quiet and ("ERROR" in line or "Downloading" in line):
                print("   ", line.strip())
            if re.search(pattern, line):
                return line
        seen = len(lines)
        if not running(name):
            raise ServerError("the server container stopped; see `blockyard logs`")
        time.sleep(1)
    raise ServerError(f"timed out waiting for {pattern!r}")


def send(commands, name=None):
    if isinstance(commands, str):
        commands = [commands]
    subprocess.run(
        ["docker", "exec", "-i", container(name), "sh", "-c", _CONSOLE],
        input="\n".join(commands) + "\n",
        text=True,
        check=True,
    )


def run(commands, timeout=120, name=None):
    """Send commands followed by a marker, wait for the marker, return the log lines in between."""
    since = now()
    tag = f"mcworld-{time.time_ns()}"
    send(list(commands) + [f"scoreboard players list {tag}"], name)
    wait_for(re.escape(tag), since, timeout, quiet=True, name=name)
    return logs(since, name)


def _seed_server_files(name):
    """Copy another world's server folder, minus its worlds (instant APFS clones), to skip a download.

    The image only unpacks the server when its version marker is missing, so the marker
    and everything unpacked with it (vanilla packs, definitions, ...) have to come together.
    """
    dest = data_dir(name)
    if any(dest.glob("bedrock_server-*")):
        return
    donors = [p.parent for p in INSTANCES.glob("*/bedrock_server-*") if p.parent != dest]
    if not donors:
        return
    donor = max(donors, key=lambda p: max(q.name for q in p.glob("bedrock_server-*")))
    dest.mkdir(parents=True, exist_ok=True)
    for item in donor.iterdir():
        if item.name not in ("worlds", "server.properties") and not (dest / item.name).exists():
            subprocess.run(["cp", "-c", "-R", str(item), str(dest / item.name)], check=True)


def ensure_network():
    exists = subprocess.run(["docker", "network", "inspect", NETWORK], capture_output=True).returncode == 0
    if not exists:
        subprocess.run(["docker", "network", "create", NETWORK], check=True, capture_output=True)


def start(name, env, port):
    """Start a world's container. `port` is its game port; LAN discovery goes through the `blockyard lan` relay."""
    ensure_network()
    data_dir(name).mkdir(parents=True, exist_ok=True)
    _seed_server_files(name)
    env_file(name).write_text(env_text(env))
    subprocess.run(["docker", "rm", "-f", container(name)], capture_output=True)
    since = now()
    subprocess.run(
        [
            "docker", "run", "-d", "--name", container(name), "--platform", "linux/amd64",
            "--label", f"mcworld.world={name}", "--network", NETWORK,
            "--env-file", str(env_file(name)),
            "-p", f"{port}:{port}/udp",
            "-p", f"127.0.0.1:{discovery_port(port)}:7551/udp",
            "-v", f"{data_dir(name)}:/data",
            "-it", "--restart", "unless-stopped", IMAGE,
        ],
        check=True,
        capture_output=True,
    )
    wait_for(r"Server started\.", since, name=name)


def stop(name):
    from . import activity

    # The container's log goes away with it, so collect the activity first.
    activity.sync(name)
    subprocess.run(["docker", "stop", "-t", "60", container(name)], capture_output=True)
    subprocess.run(["docker", "rm", container(name)], capture_output=True)


def restart(name, env, port):
    stop(name)
    start(name, env, port)


_FOUND = re.compile(r"Successfully found the block at (-?\d+),(-?\d+),(-?\d+)")
_WRONG = re.compile(r"The block at (-?\d+),(-?\d+),(-?\d+) is (.+?) \(expected")
_OUTSIDE = re.compile(r"outside of the world")


def test_blocks(checks, timeout=300, name=None, missing_ok=False):
    """Run testforblock for (abs_pos, block) pairs.

    Returns {pos: None} for matches and {pos: actual block name} for mismatches.
    Raises if any position isn't loaded yet, or gets no answer (unless missing_ok,
    which leaves those positions out, as happens for a block name the server doesn't know).
    """
    lines = run([f"testforblock {x} {y} {z} {b}" for (x, y, z), b in checks], timeout, name)
    results = {}
    for line in lines:
        if _OUTSIDE.search(line):
            raise ServerError("tried to read blocks in an unloaded area")
        if m := _FOUND.search(line):
            results[tuple(map(int, m.groups()))] = None
        elif m := _WRONG.search(line):
            results[tuple(map(int, m.groups()[:3]))] = m.group(4)
    missing = [p for p, _ in checks if p not in results]
    if missing and not missing_ok:
        raise ServerError(f"no answer for {len(missing)} block checks, e.g. {missing[:2]}")
    return results


def wait_loaded(pos, timeout=60, name=None):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            test_blocks([(pos, "air")], timeout=30, name=name)
            return
        except ServerError:
            time.sleep(2)
    raise ServerError("the build area never finished loading")
