"""Collect what happens in each world into server/activity/<world>/events.jsonl.

Sources are the server's own connect/disconnect lines and the world script's
`MZ {json}` lines. A container's log is lost when it's recreated, so `sync`
runs before every stop and on a schedule (the dashboard's background loop).
"""

import fcntl
import json
import re
import subprocess
from collections import defaultdict
from datetime import datetime, timezone

from . import server as S
from .paths import DATA

ROOT = DATA / "server" / "activity"


def folder(world):
    return ROOT / world

_CONNECT = re.compile(r"Player (connected|disconnected): ([^,]+), xuid")
_MZ = re.compile(r"\[Scripting\] MZ (\{.*\})\s*$")

# Placing and breaking with less than this many seconds between actions counts as one build.
BUILD_GAP = 180
BUILD_REACH = 24  # blocks from the build so far


def parse_line(line):
    """One `docker logs --timestamps` line -> event dict, or None."""
    stamp, _, rest = line.partition(" ")
    if not stamp[:4].isdigit():
        return None
    if m := _CONNECT.search(rest):
        return {"ts": stamp, "e": "join" if m[1] == "connected" else "leave", "n": m[2].strip()}
    # A restart that kills the server logs no stop, but nobody is still on a server that just started.
    if "Server stop requested." in rest or rest.rstrip().endswith("Server started."):
        return {"ts": stamp, "e": "server_stop"}
    if m := _MZ.search(rest):
        try:
            event = json.loads(m[1])
        except json.JSONDecodeError:
            return None
        return {"ts": stamp, **event}
    return None


def sync(world):
    """Append new events from the world's container log. Returns how many were added."""
    if not S.running(world):
        return 0
    folder(world).mkdir(parents=True, exist_ok=True)
    # Dashboards, `status --json` and `down` all sync, and without the lock two of them could append the same lines.
    with open(folder(world) / ".sync.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        events_file, state_file = folder(world) / "events.jsonl", folder(world) / "state.json"
        state = json.loads(state_file.read_text()) if state_file.exists() else {}
        last = state.get("last_ts", "")
        cmd = ["docker", "logs", "--timestamps", S.container(world)]
        if last:
            cmd[3:3] = ["--since", last]
        out = subprocess.run(cmd, capture_output=True, text=True)
        added = []
        for line in (out.stdout + out.stderr).splitlines():
            ev = parse_line(line)
            # --since is inclusive and the two output streams interleave, so compare stamps.
            if ev and ev["ts"] > last:
                added.append(ev)
        if added:
            added.sort(key=lambda e: e["ts"])
            with events_file.open("a") as fh:
                fh.writelines(json.dumps(e) + "\n" for e in added)
            state["last_ts"] = added[-1]["ts"]
            state_file.write_text(json.dumps(state))
        return len(added)


def load(world):
    events_file = folder(world) / "events.jsonl"
    if not events_file.exists():
        return []
    return [json.loads(line) for line in events_file.read_text().splitlines() if line.strip()]


def when(ts):
    """Docker's UTC stamp (nanoseconds) -> aware datetime."""
    return datetime.fromisoformat(ts[:26].rstrip("Z") + "+00:00") if "." in ts else datetime.fromisoformat(ts.replace("Z", "+00:00"))


def seconds_between(a, b):
    return (when(b) - when(a)).total_seconds()


# --- summaries ------------------------------------------------------------------


def sessions(events):
    """[(name, start_ts, end_ts or None)] in start order."""
    open_, out = {}, []
    for e in events:
        if e["e"] == "join":
            if e["n"] in open_:  # joined again without a leave line: the last session ended unseen
                out[open_[e["n"]]][2] = e["ts"]
            open_[e["n"]] = len(out)
            out.append([e["n"], e["ts"], None])
        elif e["e"] == "leave" and e["n"] in open_:
            out[open_.pop(e["n"])][2] = e["ts"]
        elif e["e"] == "server_stop":
            for i in open_.values():
                out[i][2] = e["ts"]
            open_.clear()
    return [tuple(s) for s in out]


def online(events):
    """Names connected right now, by the join/leave lines."""
    return sorted(n for n, _, end in sessions(events) if end is None)


def latest_positions(events):
    """name -> the newest position record (with its ts)."""
    out = {}
    for e in events:
        if e["e"] == "pos":
            for p in e["p"]:
                out[p["n"]] = {**p, "ts": e["ts"]}
    return out


def builds(events):
    """Group each player's placing and breaking into builds: nearby actions close together in time."""
    groups, current = [], {}
    for e in events:
        if e["e"] not in ("place", "break"):
            continue
        g = current.get(e["n"])
        near = g and all(lo - BUILD_REACH <= v <= hi + BUILD_REACH for v, lo, hi in zip((e["x"], e["y"], e["z"]), g["lo"], g["hi"]))
        if not g or not near or seconds_between(g["end"], e["ts"]) > BUILD_GAP:
            g = {"n": e["n"], "start": e["ts"], "end": e["ts"], "placed": defaultdict(int), "broken": defaultdict(int),
                 "lo": [e["x"], e["y"], e["z"]], "hi": [e["x"], e["y"], e["z"]]}
            groups.append(g)
            current[e["n"]] = g
        g["end"] = e["ts"]
        (g["placed"] if e["e"] == "place" else g["broken"])[e["b"]] += 1
        g["lo"] = [min(a, b) for a, b in zip(g["lo"], (e["x"], e["y"], e["z"]))]
        g["hi"] = [max(a, b) for a, b in zip(g["hi"], (e["x"], e["y"], e["z"]))]
    for g in groups:
        g["placed"], g["broken"] = dict(g["placed"]), dict(g["broken"])
    return groups


def board(events):
    rows = []
    for e in events:
        if e["e"] == "board":
            rows = e["rows"]
        elif e["e"] == "new_maze":
            rows = []
    return rows


def clock(secs):
    return f"{secs // 60}:{secs % 60:02d}"


def counts(d, limit=4):
    parts = [f"{b.replace('_', ' ')} ×{n}" for b, n in sorted(d.items(), key=lambda kv: -kv[1])]
    more = len(parts) - limit
    return ", ".join(parts[:limit]) + (f" and {more} more kinds" if more > 0 else "")


DEATHS = {
    "fall": "fell to their death",
    "lava": "fell in lava",
    "fire": "burned",
    "fireTick": "burned",
    "drowning": "drowned",
    "suffocation": "suffocated",
    "starve": "starved",
    "void": "fell out of the world",
    "projectile": "was shot",
    "blockExplosion": "blew up",
    "entityExplosion": "blew up",
    "magic": "was killed by magic",
}


def death_text(e):
    by = (e.get("by") or "").replace("_", " ")
    if e.get("cause") in ("entityAttack", "projectile", "entityExplosion") and by:
        verb = {"projectile": "was shot by", "entityExplosion": "was blown up by"}.get(e["cause"], "was killed by")
        return f"{verb} {'a ' if by != 'player' else ''}{by}"
    return DEATHS.get(e.get("cause"), "died")


def common_build(events):
    """Whether everyone may build outside the lots, as the world script last reported; None for a world with no lots."""
    on = None
    for e in events:
        if e["e"] == "plots":
            on = bool(e.get("common"))
        elif e["e"] == "common_build":
            on = bool(e.get("on"))
    return on


def feed(events, describe=lambda x, y, z: ""):
    """Readable activity, newest first: [{ts, n, text, kind, (box)}]."""
    out = []
    for e in events:
        kind, n = e["e"], e.get("n")
        if kind == "join":
            out.append({"ts": e["ts"], "n": n, "kind": "join", "text": "joined"})
        elif kind == "leave":
            out.append({"ts": e["ts"], "n": n, "kind": "leave", "text": "left"})
        elif kind == "start":
            out.append({"ts": e["ts"], "n": n, "kind": "maze", "text": "started the maze"})
        elif kind == "checkpoint":
            out.append({"ts": e["ts"], "n": n, "kind": "maze", "text": f"reached checkpoint {int(e.get('m', 0)) + 1}"})
        elif kind == "finish":
            best = " (a new best!)" if e["best"] == e["secs"] else f" (best {clock(e['best'])})"
            out.append({"ts": e["ts"], "n": n, "kind": "win", "text": f"escaped the maze in {clock(e['secs'])}{best}"})
        elif kind == "restart":
            out.append({"ts": e["ts"], "n": n, "kind": "maze", "text": "used the clock to start over"})
        elif kind == "back_to_checkpoint":
            out.append({"ts": e["ts"], "n": n, "kind": "maze", "text": "used the compass to go back to a checkpoint"})
        elif kind == "leave_maze":
            out.append({"ts": e["ts"], "n": n, "kind": "maze", "text": "walked out of the maze"})
        elif kind == "plot":
            out.append({"ts": e["ts"], "n": n, "kind": "join", "text": f"moved into the lot with the {e.get('m', '')} border"})
        elif kind == "death":
            out.append({"ts": e["ts"], "n": n, "kind": "death", "text": f"{death_text(e)} {describe(e.get('x'), e.get('y'), e.get('z'))}".strip()})
        elif kind == "common_build":
            out.append({"ts": e["ts"], "n": None, "kind": "setting",
                        "text": "Everyone can build in the common areas" if e.get("on") else "Only the admins can build in the common areas"})
        elif kind == "new_maze":
            out.append({"ts": e["ts"], "n": None, "kind": "maze", "text": "A new maze was built"})
    for g in builds(events):
        parts = []
        if g["placed"]:
            parts.append(f"placed {counts(g['placed'])}")
        if g["broken"]:
            parts.append(f"broke {counts(g['broken'])}")
        mid = [(a + b) // 2 for a, b in zip(g["lo"], g["hi"])]
        out.append({"ts": g["end"], "n": g["n"], "kind": "build", "text": "; ".join(parts) + f" {describe(*mid)}".rstrip(),
                    "box": [g["lo"], g["hi"]]})
    out.sort(key=lambda f: f["ts"], reverse=True)
    return out


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
