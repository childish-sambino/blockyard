"""What players changed between two world snapshots."""

from collections import Counter, deque

from .render import FLORA

# Swaps the world makes on its own: grass spreading, water and lava flowing, leaves decaying, fire.
_CHURN = [
    {"dirt", "grass_block", "farmland", "grass_path", "dirt_path"},
    {"air", "water", "flowing_water", "bubble_column"},
    {"air", "lava", "flowing_lava", "fire"},
]


def natural(old, new):
    if any(old in g and new in g for g in _CHURN):
        return True
    quiet = lambda b: b == "air" or b in FLORA or "leaves" in b or b in ("fire", "snow_layer")  # noqa: E731
    return quiet(old) and quiet(new)


def diff(before, after, ignore=None):
    """{(x, y, z): (old, new)} for blocks that differ in sections both snapshots have.

    Sections only one snapshot has are newly explored terrain, not changes.
    `ignore(x, y, z)` drops positions (the maze, which rebuilds rewrite wholesale).
    """
    out = {}
    for key in after.subchunk_keys():
        old_raw, new_raw = before.raw_subchunk(key), after.raw_subchunk(key)
        if old_raw is None or old_raw == new_raw:
            continue
        cx, sy, cz = key
        old, new = before.subchunk(cx, sy, cz), after.subchunk(cx, sy, cz)
        for i, (a, b) in enumerate(zip(old, new)):
            if a == b or natural(a, b):
                continue
            pos = (cx * 16 + i // 256, sy * 16 + i % 16, cz * 16 + (i // 16) % 16)
            if ignore and ignore(*pos):
                continue
            out[pos] = (a, b)
    return out


def clusters(changes, cell=8, min_size=6):
    """Group nearby changes. Returns [{count, lo, hi, added, removed}] biggest first."""
    buckets = {}
    for pos in changes:
        buckets.setdefault(tuple(v // cell for v in pos), []).append(pos)
    seen, out = set(), []
    for start in buckets:
        if start in seen:
            continue
        seen.add(start)
        queue, members = deque([start]), []
        while queue:
            b = queue.popleft()
            members += buckets[b]
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for dz in (-1, 0, 1):
                        nb = (b[0] + dx, b[1] + dy, b[2] + dz)
                        if nb in buckets and nb not in seen:
                            seen.add(nb)
                            queue.append(nb)
        if len(members) < min_size:
            continue
        added = Counter(changes[p][1] for p in members if changes[p][1] != "air")
        removed = Counter(changes[p][0] for p in members if changes[p][1] == "air")
        out.append({
            "count": len(members),
            "lo": [min(p[i] for p in members) for i in range(3)],
            "hi": [max(p[i] for p in members) for i in range(3)],
            "added": dict(added),
            "removed": dict(removed),
            "positions": members,
        })
    return sorted(out, key=lambda c: -c["count"])
