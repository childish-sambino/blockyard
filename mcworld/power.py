"""In-progress `up` and `down` runs, shared between processes through server/power/<world>.json in the data dir.

A live run's record is {"action", "pid", "started", "warn_until"}: the action is "starting" or "stopping", and
warn_until is when a stop's in-game countdown ends (None until it begins). A failed run leaves {"action", "exit",
"error", "ended"} until the world's next run. `blockyard down --cancel` touches server/cancel-stop-<pid> during the
countdown. Every page and command that shows or starts a run reads these same files.
"""

import fcntl
import json
import os
import time
import traceback
from contextlib import contextmanager

from . import activity as A
from . import config as C
from . import server as S
from .paths import DATA

DIR = DATA / "server" / "power"
LOG = DATA / "server" / "power.log"  # where pages that start runs in the background append their output
CANCEL_MARGIN = 2  # seconds before the countdown ends after which a stop can no longer be called off


def and_list(items):
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + f" and {items[-1]}"


def strip_codes(text):
    """Minecraft's § formatting codes (a § and the character after it) taken out."""
    out, skip = [], False
    for ch in text or "":
        if skip:
            skip = False
        elif ch == "§":
            skip = True
        else:
            out.append(ch)
    return "".join(out)


def title_of(name):
    """A world's title as players see it, or its folder name when its settings can't be read."""
    try:
        return strip_codes(C.load_world(name).title) or name
    except (ValueError, OSError):
        return name


def names():
    """Every world that has a server folder."""
    return [n for n in C.worlds() if S.data_dir(n).exists()]


def _write(world, record):
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = DIR / f".{world}.json.tmp"
    tmp.write_text(json.dumps(record))
    os.replace(tmp, DIR / f"{world}.json")


def _read(world):
    try:
        return json.loads((DIR / f"{world}.json").read_text())
    except (OSError, ValueError):
        return None


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@contextmanager
def _locked():
    DIR.mkdir(parents=True, exist_ok=True)
    with open(DIR / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def state(world, locked=False):
    """{busy, cancellable, failed, pid} for a world: the run in progress, the last run's failure, or neither.
    A dead run's record is deleted along the way, under the lock unless the caller (`locked`) already holds it."""
    out = {"busy": None, "cancellable": False, "failed": None, "pid": None}
    rec = _read(world)
    if not rec:
        return out
    if "pid" not in rec:
        verb = "Start" if rec.get("action") == "starting" else "Stop"
        error = rec.get("error")
        out["failed"] = f"{verb} failed: {error}" if error else f"{verb} failed (exit {rec.get('exit')})"
        return out
    if not _alive(rec["pid"]):
        if locked:
            (DIR / f"{world}.json").unlink(missing_ok=True)
            return out
        with _locked():
            # A new run may have replaced the record since it was read, so delete only the one seen to be dead.
            now = _read(world)
            if now and now.get("pid") == rec["pid"]:
                (DIR / f"{world}.json").unlink(missing_ok=True)
                return out
        return state(world)
    out["busy"], out["pid"] = rec["action"], rec["pid"]
    warn_until = rec.get("warn_until")
    out["cancellable"] = bool(rec["action"] == "stopping" and warn_until and time.time() < warn_until - CANCEL_MARGIN)
    return out


@contextmanager
def running(worlds, action):
    """Record this process as running `action` on each world until the block ends. Refuses, before writing anything,
    when another run already holds one of them. A failure leaves its error where the pages can show it."""
    with _locked():
        held = {w: state(w, locked=True)["busy"] for w in worlds}
        busy = {w: a for w, a in held.items() if a}
        if busy:
            current = next(iter(busy.values()))
            titles = [title_of(w) for w, a in busy.items() if a == current]
            raise ValueError(f"{and_list(titles)} {'is' if len(titles) == 1 else 'are'} already {current}")
        for w in worlds:
            _write(w, {"action": action, "pid": os.getpid(), "started": time.time(), "warn_until": None})
    try:
        yield
    except SystemExit as e:
        if e.code in (0, None):
            _clear(worlds)
        else:
            _fail(worlds, action, e)
        raise
    except BaseException as e:
        _fail(worlds, action, e)
        raise
    else:
        _clear(worlds)


def _clear(worlds):
    for w in worlds:
        (DIR / f"{w}.json").unlink(missing_ok=True)


def _fail(worlds, action, e):
    if isinstance(e, SystemExit):
        code = e.code if isinstance(e.code, int) else 1
        text = e.code if isinstance(e.code, str) else ""
    else:
        code, text = 1, str(e)
    error = text.removeprefix("error: ").strip()
    for w in worlds:
        _write(w, {"action": action, "exit": code, "error": error, "ended": time.time()})


def warn(worlds, seconds):
    """Note that this process's stop of each world is now counting down in game, so the pages offer Cancel."""
    for w in worlds:
        rec = _read(w)
        if rec and rec.get("pid") == os.getpid():
            rec["warn_until"] = time.time() + seconds
            _write(w, rec)


def cancel(world):
    """Call off the stop of a world that is still in its in-game countdown."""
    s = state(world)
    if s["busy"] != "stopping":
        raise ValueError(f"{title_of(world)} isn't stopping")
    if not s["cancellable"]:
        raise ValueError(f"Too late to cancel: {title_of(world)} is already shutting down")
    flag = S.cancel_flag(s["pid"])
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.touch()


def report(sync=False):
    """Every world with whether it runs, who's on, and the run in progress (or last failure), plus the run log's path."""
    running_now = set(S.running_worlds())
    out = []
    for n in names():
        if sync and n in running_now:
            A.sync(n)
        try:
            w = C.load_world(n)
            row = {"name": n, "title": w.title or n, "running": n in running_now, "port": w.port,
                   "online": A.online(A.load(n))}
        except (ValueError, OSError) as e:
            # A world whose settings can't be read still shows, so it doesn't hide the others.
            traceback.print_exc()
            row = {"name": n, "title": n, "running": n in running_now, "port": None, "online": [], "error": str(e)}
        s = state(n)
        row.update(busy=s["busy"], cancellable=s["cancellable"], failed=s["failed"])
        out.append(row)
    return {"worlds": out, "log": str(LOG)}
