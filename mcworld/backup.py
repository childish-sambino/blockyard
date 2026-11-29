"""World snapshots under server/backups/ in the data dir, safe to take while the server is running."""

import re
import shutil
import time
from datetime import datetime
from pathlib import Path

from . import activity as A
from . import server as S
from .paths import DATA

BACKUPS = DATA / "server" / "backups"
KEEP_RECENT = 48  # plus the newest snapshot of every day, and every tagged one (e.g. before a rebuild)
_NAME = re.compile(r"^(?P<world>.+)-(?P<stamp>\d{8}-\d{6})(?:-(?P<tag>[a-z-]+))?$")
_FILE = re.compile(r"([^,:\s]+):(\d+)")


def snapshots(world):
    """Snapshots of a world, oldest first."""
    out = []
    for p in BACKUPS.glob(f"{world}-*"):
        m = _NAME.match(p.name)
        if p.is_dir() and m and m["world"] == world:
            out.append(p)
    return sorted(out, key=lambda p: _NAME.match(p.name)["stamp"])


def stamp_of(path):
    return datetime.strptime(_NAME.match(path.name)["stamp"], "%Y%m%d-%H%M%S")


def tag_of(path):
    return _NAME.match(path.name)["tag"]


def unsaved_play(world, events):
    """Whether anyone is on now, or joined or moved since the newest snapshot, so a snapshot would hold new play."""
    snaps = snapshots(world)
    last = stamp_of(snaps[-1]).astimezone() if snaps else None
    return bool(A.online(events)) or any(
        e["e"] in ("join", "pos") and (last is None or A.when(e["ts"]) > last) for e in events
    )


def take(world, tag=None):
    """Copy the world folder. While the server runs, saving is held so the copy is consistent."""
    src = S.data_dir(world) / "worlds" / world
    if not src.exists():
        raise S.ServerError(f"no world folder at {src}")
    BACKUPS.mkdir(parents=True, exist_ok=True)
    name = f"{world}-{datetime.now():%Y%m%d-%H%M%S}" + (f"-{tag}" if tag else "")
    dest = BACKUPS / name
    if not S.running(world):
        shutil.copytree(src, dest)
        return dest
    S.run(["save hold"], name=world)
    try:
        sizes = None
        for _ in range(30):
            lines = S.run(["save query"], name=world)
            ready = [i for i, line in enumerate(lines) if "Files are now ready to be copied" in line]
            if ready:
                sizes = dict((f, int(n)) for f, n in _FILE.findall(lines[ready[-1] + 1]))
                break
            time.sleep(1)
        if sizes is None:
            raise S.ServerError("the server never finished preparing the save")
        shutil.copytree(src, dest)
        # The server keeps appending while held; the query says how much of each file belongs to the snapshot.
        for rel, size in sizes.items():
            f = dest / Path(rel).relative_to(world)
            if f.exists() and f.stat().st_size > size:
                with open(f, "r+b") as fh:
                    fh.truncate(size)
    finally:
        S.run(["save resume"], name=world)
    return dest


def prune(world):
    """Keep the newest KEEP_RECENT snapshots, the newest of each day, and every tagged one."""
    snaps = snapshots(world)
    keep = set(snaps[-KEEP_RECENT:])
    keep |= {p for p in snaps if tag_of(p)}
    newest_of_day = {}
    for p in snaps:
        newest_of_day[stamp_of(p).date()] = p
    keep |= set(newest_of_day.values())
    removed = [p for p in snaps if p not in keep]
    for p in removed:
        shutil.rmtree(p)
    return removed
