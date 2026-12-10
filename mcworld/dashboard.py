"""`blockyard dashboard`: a page on this computer showing every world: who's playing, where, and what they've built.

The same process keeps each world's activity log synced and takes hourly snapshots
while people are playing, so it's meant to stay running (`blockyard dashboard --install`). It
restarts itself when the code in mcworld/ changes, so it never runs stale code.
"""

import json
import math
import os
import py_compile
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import activity as A
from . import backup as B
from . import changes as CH
from . import config as C
from . import power as PW
from . import render as R
from . import server as S
from .paths import CODE
from .power import and_list, title_of
from .world import World

PORT = 8766
HOSTS = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}
ORIGINS = {f"http://{h}" for h in HOSTS}
MAP_MARGIN = 128
SNAPSHOT_EVERY = timedelta(hours=1)
TEND_EVERY = 60  # seconds between background syncs
SAVE_LAG = timedelta(seconds=45)
STOP_WARNING = 30  # seconds players get, in game, when a world is stopped while they're on it


class Maze:
    """Where things are relative to a world's maze."""

    def __init__(self, title, maze=None, site=None, origin=(0, 0, 0), area=None):
        self.title = title
        self.area = area  # (x1, z1, x2, z2) to map for worlds without a maze
        self.enabled = maze is not None
        if not self.enabled:
            return
        self.maze, self.site = maze, site
        self.ox, self.oy, self.oz = origin
        self.route = {cell: i for i, cell in enumerate(maze.solution)}
        # Rooms layout: the route only touches a line of cells through a room, but the whole room
        # counts as on the route (as the hot/cold floor does).
        self.route_rooms = {maze.chamber_of[c] for c in maze.solution if c in maze.chamber_of} if maze.rooms else set()
        self.spawn = (site.spawn[0] + self.ox, site.spawn[1] + self.oy, site.spawn[2] + self.oz)

    @classmethod
    def load(cls, world_cfg):
        from . import cli  # cli imports heavy pieces; only load them here

        title = world_cfg.title or world_cfg.name
        if world_cfg.blueprint:
            from . import house

            boxes = []
            for name in house.names(world_cfg):
                bp = house.load_blueprint(name)
                (ox, oz), (x1, z1, x2, z2) = bp.get("origin", [0, 0]), bp["area"]
                boxes.append((x1 + ox, z1 + oz, x2 + ox, z2 + oz))
            x1, z1 = min(b[0] for b in boxes), min(b[1] for b in boxes)
            x2, z2 = max(b[2] for b in boxes), max(b[3] for b in boxes)
            return cls(title, area=(x1 - 8, z1 - 8, x2 + 8, z2 + 8))
        if not (world_cfg.maze.enabled and world_cfg.maze.seed):
            return cls(title)
        maze, site = cli.design(world_cfg, False, quiet=True)
        return cls(title, maze, site, cli.origin(world_cfg, site))

    def rel(self, x, y, z):
        return (int(x) - self.ox, int(y) - self.oy, int(z) - self.oz)

    def box(self, b):
        return {"x1": b.x1 + self.ox, "z1": b.z1 + self.oz, "x2": b.x2 + self.ox, "z2": b.z2 + self.oz}

    def in_zone(self, x, y, z):
        return self.enabled and self.rel(x, y, z) in self.site.zone

    def cell(self, x, y, z):
        s = self.site
        rx, ry, rz = self.rel(x, y, z)
        cx, cz = max(0, min(s.size - 1, (rx - 1) // s.P)), max(0, min(s.size - 1, (rz - 1) // s.P))
        f = max(0, min(s.floors - 1, (ry - 1) // s.H))
        c = (cx, cz, f)
        return self.maze.hollow.get(c, c)

    def on_route(self, cell):
        """Whether a cell counts as on the route: a route cell, or any cell of a room the route crosses."""
        return cell in self.route or self.maze.chamber_of.get(cell) in self.route_rooms

    def progress(self, x, y, z):
        """{pct, floor, on_route} for a player inside the maze, else None."""
        if not self.in_zone(x, y, z):
            return None
        s = self.site
        if self.rel(x, y, z) in s.room_box:
            return {"pct": 100, "floor": s.floors, "on_route": True, "room": True}
        start = self.cell(x, y, z)
        if start not in self.maze.adj:
            return None
        # Walk the maze from here to the nearest route cell: that's how far along they are.
        seen, queue = {start}, deque([start])
        while queue:
            c = queue.popleft()
            if c in self.route:
                pct = round(100 * self.route[c] / max(1, len(self.route) - 1))
                return {"pct": pct, "floor": start[2] + 1, "on_route": self.on_route(start)}
            for nb in self.maze.adj[c]:
                if nb not in seen:
                    seen.add(nb)
                    queue.append(nb)
        return None

    def way_ahead(self, x, y, z, steps=12):
        """Cells from where a player stands, back to the route if they've strayed, then along it toward the exit."""
        if not self.in_zone(x, y, z) or self.rel(x, y, z) in self.site.room_box:
            return []
        start = self.cell(x, y, z)
        if start not in self.maze.adj:
            return []
        came, queue = {start: None}, deque([start])
        while queue:
            c = queue.popleft()
            if c in self.route:
                back = [c]
                while came[back[-1]] is not None:
                    back.append(came[back[-1]])
                path = list(reversed(back))
                i = self.route[c]
                return (path + self.maze.solution[i + 1 :])[: steps + 1]
            for nb in self.maze.adj[c]:
                if nb not in came:
                    came[nb] = c
                    queue.append(nb)
        return []

    def hint(self, x, y, z, yaw):
        """What to tell a player about their next move, relative to where they're facing."""
        path = self.way_ahead(x, y, z, steps=1)
        if len(path) < 2:
            return "The way out is very close..." if path else None
        (ax, az, af), (bx, bz, bf) = path[0], path[1]
        strayed = not self.on_route(path[0])
        if bf > af:
            move = "Find the ladder and climb up"
        elif bf < af:
            move = "Find the ladder and climb down"
        elif yaw is None:
            # Worlds whose script predates facing in the position updates.
            move = "Head " + {(1, 0): "east", (-1, 0): "west", (0, 1): "south", (0, -1): "north"}[(bx - ax, bz - az)]
        else:
            # Bedrock yaw: 0 faces south (+z), 90 west, 180 north, -90 east.
            fx, fz = -math.sin(math.radians(yaw)), math.cos(math.radians(yaw))
            dx, dz = bx - ax, bz - az
            ahead, left = dx * fx + dz * fz, dx * fz - dz * fx
            if ahead > 0.7:
                move = "Keep going straight"
            elif ahead < -0.7:
                move = "Turn around"
            else:
                move = "Turn left" if left > 0 else "Turn right"
        return ("This way leads nowhere. " if strayed else "") + move

    def trail(self, x, y, z, steps=12):
        """World points along the way ahead, one per block, for particles."""
        s = self.site
        cells = self.way_ahead(x, y, z, steps)
        def center(c):
            # Up near the ceiling, above the cars and other props in the corridors.
            return (self.ox + s.cell_x(c[0]) + s.W / 2, self.oy + s.H * c[2] + 3.5, self.oz + s.cell_x(c[1]) + s.W / 2)
        points = []
        for a, b in zip(cells, cells[1:]):
            pa, pb = center(a), center(b)
            if a[2] != b[2]:
                lower = a if a[2] < b[2] else b
                lx, lz = s.ladder_column(lower, self.maze.ladder_side[lower])
                top = max(pa[1], pb[1])
                points += [(self.ox + lx + 0.5, h, self.oz + lz + 0.5) for h in frange(min(pa[1], pb[1]), top, 1)]
                continue
            n = max(1, round(max(abs(pb[0] - pa[0]), abs(pb[2] - pa[2]))))
            points += [(pa[0] + (pb[0] - pa[0]) * i / n, pa[1], pa[2] + (pb[2] - pa[2]) * i / n) for i in range(n)]
        return points

    def back_to_route(self, x, y, z):
        """For a player off the route: the cells from them to where they left it, else None."""
        path = self.way_ahead(x, y, z, steps=10_000)
        if not path or self.on_route(path[0]):
            return None
        return next(path[: i + 1] for i, c in enumerate(path) if c in self.route)

    def schematic(self):
        """The maze as cells and passages, for the dashboard's 3D map."""
        m, s = self.maze, self.site
        edges = [[a, b] for a in m.adj for b in m.adj[a] if a < b and a[2] == b[2]]
        return {
            "size": s.size, "floors": s.floors, "P": s.P, "W": s.W, "H": s.H, "origin": [self.ox, self.oy, self.oz],
            "cells": sorted(m.adj), "edges": edges, "ladders": sorted(m.ladder_side), "route": m.solution,
            "entrance": m.entrance, "exit": m.exit,
        }

    def describe(self, x, y, z):
        if x is None:
            return ""
        if not self.enabled:
            return f"at {int(x)}, {int(y)}, {int(z)}"
        if self.in_zone(x, y, z):
            if self.rel(x, y, z) in self.site.room_box:
                return "in the treasure room"
            return f"in the maze (floor {self.cell(x, y, z)[2] + 1})"
        sx, _, sz = self.spawn
        dx, dz = x - sx, z - sz
        dist = int((dx * dx + dz * dz) ** 0.5)
        if dist <= 16:
            return "at the plaza"
        ns = "south" if dz > 0 else "north"
        ew = "east" if dx > 0 else "west"
        way = ns + ew if min(abs(dx), abs(dz)) > dist * 0.38 else (ns if abs(dz) > abs(dx) else ew)
        return f"{dist} blocks {way} of the plaza"

    def map_box(self):
        if self.enabled:
            fp = self.box(self.site.footprint)
            return fp["x1"] - MAP_MARGIN, fp["z1"] - MAP_MARGIN, fp["x2"] + MAP_MARGIN, fp["z2"] + MAP_MARGIN
        return self.area or (-160, -160, 160, 160)


def frange(a, b, step):
    out = []
    while a <= b:
        out.append(a)
        a += step
    return out


# Dungeon-master effects for one player; {p} is their selector.
SPOOKS = {
    "thunder": ["execute as {p} at @s run playsound ambient.weather.thunder @s ~ ~ ~ 1 1",
                "camera {p} fade time 0.05 0.1 0.5 color 255 255 255"],
    "darkness": ["effect {p} darkness 8 0 true"],
    "sound": ["execute as {p} at @s run playsound ambient.cave @s ~ ~ ~ 1 0.7"],
    "bats": ["execute as {p} at @s run summon bat ~ ~1 ~"] * 4,
}
SPOOK_NAMES = {"thunder": "thunder", "darkness": "darkness", "sound": "a creepy sound", "bats": "bats"}  # as the buttons say
WHISPER = "§5§lThe maze whispers..."
SHOW_THE_WAY_SECONDS = 20


def clean(text, limit=80):
    """Free text that's safe inside a quoted command argument."""
    return "".join(ch for ch in text if ch.isprintable() and ch not in '"\\§')[:limit].strip()


class WorldView:
    """Dashboard data for one world."""

    def __init__(self, name):
        self.lock = threading.RLock()
        self.last_sync = 0
        self.world_name = name
        self.maze = None
        self.config_mtime = None
        # [{"title", "lo": [x, y, z], "hi": [x, y, z]}] builds to always list
        self.pins = A.folder(name) / "pins.json"
        self.snap_cache = {}  # snapshot path -> World
        self.map_cache = {}  # snapshot path -> png bytes
        self.diff_cache = {}  # (before, after) -> clusters

    # --- shared state ---------------------------------------------------------

    def context(self):
        with self.lock:
            world = C.load_world(self.world_name)
            mtime = world.path.stat().st_mtime
            if mtime != self.config_mtime:
                self.maze, self.config_mtime = Maze.load(world), mtime
            return self.maze

    def sync(self, max_age=2):
        with self.lock:
            if time.time() - self.last_sync >= max_age:
                A.sync(self.world_name)
                self.last_sync = time.time()

    def snapshot_world(self, path):
        with self.lock:
            if path not in self.snap_cache:
                if len(self.snap_cache) > 6:
                    self.snap_cache.clear()
                self.snap_cache[path] = World(path)
            return self.snap_cache[path]

    def latest_snapshot(self, fresh_after=None):
        """Newest snapshot; takes a new one first if it predates `fresh_after` (a UTC stamp) and the server runs."""
        with self.lock:
            snaps = B.snapshots(self.world_name)
            if snaps and fresh_after:
                # The game writes edits to disk a little after they happen.
                taken = B.stamp_of(snaps[-1]).astimezone()
                if A.when(fresh_after) + SAVE_LAG > taken and S.running(self.world_name):
                    snaps.append(B.take(self.world_name))
            if not snaps and S.running(self.world_name):
                snaps.append(B.take(self.world_name))
            return snaps[-1] if snaps else None

    # --- background tending -----------------------------------------------------

    def tend(self):
        """Sync the log; snapshot hourly while anyone has played since the last snapshot."""
        self.context()
        self.sync(max_age=0)
        snaps = B.snapshots(self.world_name)
        if snaps and datetime.now().astimezone() - B.stamp_of(snaps[-1]).astimezone() < SNAPSHOT_EVERY:
            return
        if B.unsaved_play(self.world_name, A.load(self.world_name)) and S.running(self.world_name):
            B.take(self.world_name)
            B.prune(self.world_name)

    # --- API --------------------------------------------------------------------

    def state(self):
        maze = self.context()
        self.sync()
        events = A.load(self.world_name)
        on = A.online(events)
        pos = A.latest_positions(events)
        now = datetime.now().astimezone()
        players = []
        for n in on:
            p = pos.get(n)
            entry = {"n": n}
            if p:
                age = (now - A.when(p["ts"])).total_seconds()
                entry.update(
                    x=p["x"], y=p["y"], z=p["z"], mode=p.get("m"), health=p.get("h"), age=round(age),
                    where=maze.describe(p["x"], p["y"], p["z"]) if p.get("d") == "overworld" else p.get("d", "").replace("_", " "),
                    progress=maze.progress(p["x"], p["y"], p["z"]) if maze.enabled and "mz_run" in p.get("t", []) else None,
                    running="mz_run" in p.get("t", []),
                    back=maze.back_to_route(p["x"], p["y"], p["z"]) if maze.enabled and "mz_run" in p.get("t", []) else None,
                )
            players.append(entry)
        sessions = []
        for n, start, end in reversed(A.sessions(events)[-30:]):
            stop = A.when(end) if end else now
            sessions.append({"n": n, "start": local(start), "end": local(end) if end else None,
                             "mins": round((stop - A.when(start)).total_seconds() / 60)})
        feed = A.feed(events, maze.describe)[:150]
        for f in feed:
            f["time"] = local(f["ts"])
        snaps = B.snapshots(self.world_name)
        x1, z1, x2, z2 = maze.map_box()
        return {
            "world": self.world_name,
            "title": maze.title,
            "running": S.running(self.world_name),
            "players": players,
            "sessions": sessions,
            "feed": feed,
            "board": A.board(events),
            "common_build": A.common_build(events),
            "floors": maze.site.floors if maze.enabled else None,
            "pins": json.loads(self.pins.read_text()) if self.pins.exists() else [],
            "map": {"x1": x1, "z1": z1, "x2": x2, "z2": z2, "maze": maze.box(maze.site.maze_box) if maze.enabled else None,
                    "snapshot": snaps[-1].name if snaps else None},
            "snapshots": [{"name": p.name, "time": stamp(B.stamp_of(p)), "tag": B.tag_of(p)} for p in reversed(snaps)],
        }

    def act(self, player, action, text=""):
        """Run a dashboard control on one online player. Returns what happened, for the page."""
        events = A.load(self.world_name)
        if player not in A.online(events):
            raise ValueError(f"{player} isn't online anymore")
        sel = '@a[name="' + clean(player, 40) + '"]'
        maze = self.context()
        pos = A.latest_positions(events).get(player)
        if action in ("nudge", "show_way"):
            if not (maze.enabled and pos and pos.get("d") == "overworld" and maze.in_zone(pos["x"], pos["y"], pos["z"])):
                raise ValueError(f"{player} isn't in the maze, so there's no way to point")
        if action == "nudge":
            said = maze.hint(pos["x"], pos["y"], pos["z"], pos.get("r"))
            if not said:
                raise ValueError("No hint from here; try Show the way")
            self._whisper(sel, said)
            return f"Told {player}: {said}"
        if action == "show_way":
            points = maze.trail(pos["x"], pos["y"], pos["z"])
            if not points:
                raise ValueError("No way to show from here; try Nudge")
            S.send([f"execute as {sel} at @s run playsound mob.allay.idle @s ~ ~ ~ 1 1"], name=self.world_name)
            threading.Thread(target=self._sparkle, args=(points,), daemon=True).start()
            return f"Lit the next {len(points)} blocks of the way for {player}"
        if action == "message":
            said = clean(text)
            if not said:
                raise ValueError("Type something to whisper first")
            self._whisper(sel, said)
            return f"Told {player}: {said}"
        if action in SPOOKS:
            S.send([c.format(p=sel) for c in SPOOKS[action]], name=self.world_name)
            return f"Sent {SPOOK_NAMES[action]} to {player}"
        raise ValueError(f"unknown action {action!r}")

    def set_common_build(self, on):
        """Let everyone build outside the lots, or only the admins. The world script saves it and reports back."""
        if A.common_build(A.load(self.world_name)) is None:
            raise ValueError("This world has no lots, so everywhere is open already")
        if not S.running(self.world_name):
            raise ValueError("Start the world first; the switch lives in the world itself")
        S.send([f"scriptevent mz:common_build {'on' if on else 'off'}"], name=self.world_name)
        return "Everyone can build in the common areas" if on else "Only the admins can build in the common areas"

    def _whisper(self, sel, said):
        S.send([f"title {sel} times 10 70 20", f"title {sel} subtitle §d{said}", f"title {sel} title {WHISPER}",
                f"execute as {sel} at @s run playsound ambient.cave @s ~ ~ ~ 0.6 1.4"], name=self.world_name)

    def _sparkle(self, points):
        end = time.time() + SHOW_THE_WAY_SECONDS
        cmds = [f"particle minecraft:endrod {x:.1f} {y:.1f} {z:.1f}" for x, y, z in points]
        while time.time() < end:
            try:
                S.send(cmds, name=self.world_name)
            except Exception:
                return
            time.sleep(0.5)

    def map_png(self):
        maze = self.context()
        snap = self.latest_snapshot()
        if snap is None:
            return None
        with self.lock:
            if snap not in self.map_cache:
                self.map_cache = {snap: R.map_png(self.snapshot_world(snap), *maze.map_box())}
            return self.map_cache[snap]

    def changes(self, since):
        """Clusters of changes from snapshot `since` to the newest one."""
        maze = self.context()
        snaps = B.snapshots(self.world_name)
        if len(snaps) < 2:
            return None, None, []
        names = [p.name for p in snaps]
        before = snaps[names.index(since)] if since in names else snaps[-2]
        after = snaps[-1]
        key = (before, after)
        with self.lock:
            if key not in self.diff_cache:
                ignore = maze.in_zone if maze.enabled else None
                found = CH.diff(self.snapshot_world(before), self.snapshot_world(after), ignore)
                self.diff_cache = {key: CH.clusters(found)}
            return before, after, self.diff_cache[key]

    def changes_api(self, since):
        maze = self.context()
        before, after, found = self.changes(since)
        out = []
        for i, c in enumerate(found[:40]):
            mid = [(a + b) // 2 for a, b in zip(c["lo"], c["hi"])]
            parts = []
            if c["added"]:
                parts.append("added " + A.counts(c["added"]))
            if c["removed"]:
                parts.append("removed " + A.counts(c["removed"]))
            out.append({"i": i, "count": c["count"], "text": "; ".join(parts), "where": maze.describe(*mid)})
        return {"before": before.name if before else None, "after": after.name if after else None, "clusters": out}

    def view(self, lo, hi, title, fresh_after=None):
        snap = self.latest_snapshot(fresh_after)
        if snap is None:
            return "<p>No snapshots yet.</p>"
        box = ((lo[0] - 4, max(lo[1] - 3, -64), lo[2] - 4), (hi[0] + 4, hi[1] + 4, hi[2] + 4))
        sub = f"as of {stamp(B.stamp_of(snap))}"
        return R.viewer_html(self.snapshot_world(snap), box, title, sub)

    def change_view(self, since, i):
        before, after, found = self.changes(since)
        c = found[i]
        lo, hi = c["lo"], c["hi"]
        box = ((lo[0] - 4, max(lo[1] - 3, -64), lo[2] - 4), (hi[0] + 4, hi[1] + 4, hi[2] + 4))
        sub = f"changes between {stamp(B.stamp_of(before))} and {stamp(B.stamp_of(after))}"
        return R.viewer_html(self.snapshot_world(after), box, "What changed", sub, changed=set(c["positions"]))


class PlayersOnline(ValueError):
    def __init__(self, worlds, names):
        self.names = names
        super().__init__(f"{and_list(names)} {'is' if len(names) == 1 else 'are'} playing on {and_list(worlds)}")


class Dashboard:
    """Every world that has a server folder, by name."""

    def __init__(self):
        self.lock = threading.Lock()
        self.views = {}
        self.power_lock = threading.RLock()  # separate from self.lock, which view() takes

    def names(self):
        return PW.names()

    def view(self, name=None):
        names = self.names()
        if name not in names:  # the left-most running world on the page's tabs, else the left-most world
            running = set(S.running_worlds())
            name = next((n for n in names if n in running), names[0] if names else C.load_server().world)
        with self.lock:
            if name not in self.views:
                self.views[name] = WorldView(name)
            return self.views[name]

    # --- switching worlds on and off from a page ---------------------------------

    def set_power(self, name, on, force=False):
        """Start or stop a world (or every world, when name is None) with `blockyard up` or `blockyard down` in the
        background; the page follows along through the run files in power.py. Stopping with players on raises
        PlayersOnline unless forced, which warns them in game first."""
        every = self.names()
        if name is not None and name not in every:
            raise ValueError(f"no world named {name!r}")
        with self.power_lock:
            busy = {}
            for n in every if name is None else [name]:
                if action := PW.state(n)["busy"]:
                    busy.setdefault(action, []).append(title_of(n))
            if busy:
                action, names = next(iter(busy.items()))
                raise ValueError(f"{and_list(names)} {'is' if len(names) == 1 else 'are'} already {action}")
            targets = [n for n in (every if name is None else [name]) if S.running(n) != on]
            if not targets:
                return PW.report()["worlds"]
            which = ["--all"] if name is None else [name]
            online = []
            if on:
                action, args = "starting", ["up", *which]
            else:
                for n in targets:
                    self.view(n).sync(max_age=0)
                playing = {n: A.online(A.load(n)) for n in targets}
                online = sorted({p for names in playing.values() for p in names})
                if online and not force:
                    raise PlayersOnline([title_of(n) for n in targets if playing[n]], online)
                action, args = "stopping", ["down", *which, *(["--warn", str(STOP_WARNING)] if online else [])]
            PW.LOG.parent.mkdir(parents=True, exist_ok=True)
            with PW.LOG.open("a") as log:
                log.write(f"== {datetime.now():%a %-I:%M %p}: blockyard {' '.join(args)} ==\n")
                log.flush()
                # Its own session, so a dashboard restart (on a code change) doesn't cut a stop off halfway.
                subprocess.Popen([sys.executable, str(CODE / "blockyard"), *args], stdin=subprocess.DEVNULL,
                                 stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        # The run's own file appears a moment after it starts, so show the launched worlds busy until it does.
        worlds = PW.report()["worlds"]
        for w in worlds:
            if w["name"] in targets and not w["busy"]:
                w["busy"], w["failed"] = action, None
        return worlds

    def tend_forever(self):
        while True:
            for name in self.names():
                try:
                    self.view(name).tend()
                except Exception:
                    traceback.print_exc()
            time.sleep(TEND_EVERY)


def request_ok(headers):
    """Changes start and stop servers and send things to players, so they only come from this page: the custom
    header can't be sent cross-site without a CORS preflight, which this server never answers."""
    origin = headers.get("Origin")
    return host_ok(headers) and headers.get("X-Blockyard") == "1" and (origin is None or origin in ORIGINS)


def host_ok(headers):
    """The page shows gamertags and where players are, so it answers only to this computer's own names: a page on
    another site that rebinds its domain to 127.0.0.1 still sends its own Host."""
    return headers.get("Host") in HOSTS


STATIC = Path(__file__).parent / "static"
STATIC_TYPES = {".css": "text/css; charset=utf-8", ".woff2": "font/woff2"}


def static_file(rel):
    """(bytes, content type) for a file under static/, or None. Only the types the pages use, and nothing outside."""
    path = (STATIC / rel).resolve()
    if path.suffix not in STATIC_TYPES or not path.is_relative_to(STATIC.resolve()) or not path.is_file():
        return None
    return path.read_bytes(), STATIC_TYPES[path.suffix]


def local(ts):
    return stamp(A.when(ts))


def stamp(dt, now=None):
    """Local time with its date: "Thu Dec 10, 2:05 PM", or "Dec 31, 2026, 9:02 PM" from another year, which
    trades the weekday for the year so it fits the feed's time column on one line."""
    dt = dt.astimezone()
    now = now or datetime.now().astimezone()
    return dt.strftime("%a %b %-d, %-I:%M %p" if dt.year == now.year else "%b %-d, %Y, %-I:%M %p")


def make_handler(dashboard):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, body, kind="text/html; charset=utf-8", code=200):
            if isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not host_ok(self.headers):
                self.send("refused", "text/plain", 403)
                return
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                if url.path.startswith("/static/"):
                    found = static_file(url.path[len("/static/"):])
                    self.send(found[0], found[1]) if found else self.send("not found", code=404)
                    return
                dash = dashboard.view(q.get("w"))
                if url.path == "/":
                    self.send(PAGE)
                elif url.path == "/maze3d.js":
                    self.send(MAZE3D, "text/javascript; charset=utf-8")
                elif url.path == "/api/maze":
                    maze = dash.context()
                    self.send(json.dumps({"maze": maze.schematic() if maze.enabled else None}), "application/json")
                elif url.path == "/api/worlds":
                    self.send(json.dumps(PW.report()["worlds"]), "application/json")
                elif url.path == "/api/state":
                    self.send(json.dumps(dash.state()), "application/json")
                elif url.path == "/api/changes":
                    self.send(json.dumps(dash.changes_api(q.get("since"))), "application/json")
                elif url.path == "/map.png":
                    png = dash.map_png()
                    self.send(png, "image/png") if png else self.send("no snapshot yet", code=404)
                elif url.path == "/view":
                    lo = [int(v) for v in q["lo"].split(",")]
                    hi = [int(v) for v in q["hi"].split(",")]
                    self.send(dash.view(lo, hi, q.get("title", "Build"), q.get("after")))
                elif url.path == "/change":
                    self.send(dash.change_view(q.get("since"), int(q["i"])))
                else:
                    self.send("not found", code=404)
            except Exception as e:
                traceback.print_exc()
                self.send(f"error: {e}", "text/plain", 500)

        def do_POST(self):
            if not request_ok(self.headers):
                self.send(json.dumps({"ok": False, "error": "refused"}), "application/json", 403)
                return
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                if url.path == "/api/action":
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                    dash = dashboard.view(q.get("w"))
                    try:
                        said = dash.act(body.get("player", ""), body.get("action", ""), body.get("text", ""))
                        self.send(json.dumps({"ok": True, "said": said}), "application/json")
                    except ValueError as e:
                        self.send(json.dumps({"ok": False, "said": str(e)}), "application/json")
                elif url.path == "/api/snapshot":
                    dash = dashboard.view(q.get("w"))
                    p = B.take(dash.world_name)
                    B.prune(dash.world_name)
                    self.send(json.dumps({"name": p.name}), "application/json")
                elif url.path == "/api/power":
                    self.power_post()
                elif url.path == "/api/common_build":
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                    try:
                        said = dashboard.view(q.get("w")).set_common_build(bool(body.get("on")))
                        self.send(json.dumps({"ok": True, "said": said}), "application/json")
                    except ValueError as e:
                        self.send(json.dumps({"ok": False, "said": str(e)}), "application/json")
                else:
                    self.send("not found", code=404)
            except Exception as e:
                traceback.print_exc()
                self.send(f"error: {e}", "text/plain", 500)

        def power_post(self):
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                name = None if body.get("all") else body.get("name", "")
                if body.get("cancel"):
                    if name is None:
                        raise ValueError("Cancel one world at a time")
                    PW.cancel(name)
                    out = PW.report()["worlds"]
                else:
                    out = dashboard.set_power(name, bool(body.get("on")), bool(body.get("force")))
                self.send(json.dumps({"ok": True, "worlds": out}), "application/json")
            except PlayersOnline as e:
                self.send(json.dumps({"ok": False, "error": str(e), "online": e.names}), "application/json")
            except (S.ServerError, ValueError, OSError) as e:
                self.send(json.dumps({"ok": False, "error": str(e)}), "application/json")
            except Exception as e:
                traceback.print_exc()
                self.send(json.dumps({"ok": False, "error": f"error: {e}"}), "application/json", 500)

    return Handler


PACKAGE = Path(__file__).parent


def code_stamps(folder=PACKAGE):
    """When each code file in the folder last changed. A folder that's gone (a Homebrew upgrade removes the old
    version's) has none, which reads as every file changed. A folder removed while it is read counts as gone."""
    try:
        return {p: p.stat().st_mtime for p in folder.iterdir() if p.suffix in (".py", ".js", ".html")}
    except OSError:
        return {}


def watch_code(restart, folder=PACKAGE, every=3.0, stop=None):
    """Call `restart` once the code in the folder changes. Changed Python must compile first, so a
    file saved half-edited doesn't take the dashboard down: it waits until the file is whole."""
    seen = code_stamps(folder)
    while not (stop and stop.is_set()):
        time.sleep(every)
        now = code_stamps(folder)
        changed = [p for p, t in now.items() if seen.get(p) != t] + [p for p in seen if p not in now]
        if not changed:
            continue
        try:
            for p in changed:
                if p.suffix == ".py" and p.exists():
                    py_compile.compile(str(p), doraise=True)
        except py_compile.PyCompileError:
            continue
        restart()
        return


def _restart():
    print("mcworld/ code changed; restarting the dashboard", flush=True)
    args = sys.argv if "--no-open" in sys.argv else [*sys.argv, "--no-open"]
    os.execv(sys.executable, [sys.executable, *args])


def serve(open_browser=True):
    dash = Dashboard()
    threading.Thread(target=dash.tend_forever, daemon=True).start()
    threading.Thread(target=watch_code, args=(_restart,), daemon=True).start()
    httpd = ThreadingHTTPServer(("127.0.0.1", PORT), make_handler(dash))
    url = f"http://localhost:{PORT}/"
    print(f"Dashboard at {url} (Ctrl-C to stop)", flush=True)
    if open_browser:
        import webbrowser

        webbrowser.open(url)
    httpd.serve_forever()


PAGE = (Path(__file__).parent / "dashboard.html").read_text()
MAZE3D = (Path(__file__).parent / "maze3d.js").read_text()
