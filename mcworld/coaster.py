"""Roller coasters built from a catalog of track pieces that snap together on the block grid, and the
ride along them that the world script carries each rider through in an invisible seat.

A ride is a blueprint key (heights are above the ground, like everything else in a blueprint):

    "ride": {
      "start": [x, y, z, "N"],                 # where the first piece begins, and which way it heads
      "pieces": [["station", 14], ["turn", "right"], ["climb", 12], ["drop", 30], ...],
      "names": {"lift": 5},                    # optional: piece numbers by name, for events
      "events": [{"at": "lift", "sound": "ambient.weather.thunder"}]   # see EVENTS
    }

Every piece starts and ends level, on a whole block, heading north, east, south or west, so straights
run exactly along the grid and pieces join without kinks. PIECES lists the catalog. Slopes come in
three grades: gentle (1 up per 2 along), steep (45 degrees) and vertical, each easing in and out. The
track is 3 blocks wide (a rail each side of a center spine, with a tie across every other block), and
the rider sits on the middle, on top of the track everywhere but the loop, where they hang upright under
it at the top (Bedrock can't roll a view or tip it past straight up). Speeds follow the hills: a piece
can set its own ("speed"), and otherwise the car speeds up going down and slows going up.

The rider starts facing down the track and can look anywhere. The seat doesn't turn their view on the
curves (a seat's turning never reaches the rider's screen), so they turn their head themselves, as on
a minecart.
"""

import math

EYE = 1.62  # a player's eyes above their feet
SEAT_EYE = 0.7  # the seat's height under the rider's eyes: a seated rider sits 0.4 under the seat, and this keeps their feet half a block clear of the track, or the game plays footsteps as they move
KEY = 2  # ticks between keyframes; the script carries the seat in a straight line from one to the next
TICKS = 20
STEP = 0.25  # blocks between samples along the path

GENTLE, STEEP = 0.5, 1.0  # rise per block along
GRAVITY = 5.0  # blocks/s^2 the car gains per block of height lost (gentler than real, so drops last)
DRAG = 0.04  # speed^2 lost per block travelled
SLOWEST, FASTEST = 5.0, 30.0  # gravity never lets the car stall or run away
HEADINGS = {"N": (0, 0, -1), "E": (1, 0, 0), "S": (0, 0, 1), "W": (-1, 0, 0)}
ORDER = "NESW"


def add(a, b):
    return tuple(x + y for x, y in zip(a, b))


def sub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def mul(a, k):
    return tuple(x * k for x in a)


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def norm(a):
    n = math.sqrt(dot(a, a)) or 1.0
    return mul(a, 1 / n)


def cell(p):
    """The block a point is in. A hair of slack, so a path at a whole height that rounding puts just
    under it (5.9999...) stays in the block it's meant to be in."""
    return tuple(math.floor(v + 1e-6) for v in p)


# --- the catalog ------------------------------------------------------------------------------
# Each piece is drawn in its own frame: f forward, r to the right, u up, starting at (0, 0, 0) heading
# forward. It gives samples (f, r, u, up) about STEP apart, not counting its end (the next piece's
# start), and its end: (f, r, u, quarter turns to the right). `up` is the track's up, in (f, r, u).


def _plane(points):
    """Samples for a path in the vertical plane, [(f, u)], with the track's up turned a quarter from the
    direction of travel: up on the level, backwards climbing a wall, upside down over a loop's top."""
    out = []
    for k, (f, u) in enumerate(points[:-1]):
        f2, u2 = points[k + 1]
        tf, tu = norm((f2 - f, u2 - u))
        out.append((f, 0.0, u, (-tu, 0.0, tf)))
    return out


def _flat(points):
    """Samples for a path [(f, r, u)] whose track stays upright (turns and helixes)."""
    out = []
    for k, (f, r, u) in enumerate(points[:-1]):
        t = norm(sub(points[k + 1], (f, r, u)))
        up = norm(sub((0, 0, 1), mul(t, t[2])))
        out.append((f, r, u, up))
    return out


def _n(length):
    return max(2, math.ceil(length / STEP))


def straight(n):
    """n blocks dead straight and level."""
    k = _n(n)
    return _plane([(n * i / k, 0) for i in range(k + 1)]), (n, 0, 0, 0)


def turn(side, radius=6, quarters=1):
    """A level turn of `quarters` right angles to the right or left, on a circle of `radius` blocks."""
    s = 1 if side == "right" else -1
    a_end = quarters * math.pi / 2
    k = _n(radius * a_end)
    pts = [(radius * math.sin(a_end * i / k), s * radius * (1 - math.cos(a_end * i / k)), 0) for i in range(k + 1)]
    ef, er, _ = pts[-1]
    return _flat(pts), (round(ef), round(er), 0, s * quarters % 4)


def sbend(side, shift=4, length=14):
    """Side-step `shift` blocks right or left over `length` blocks, ending on a parallel line."""
    s = 1 if side == "right" else -1
    k = _n(length)
    pts = [(length * i / k, s * shift * (1 - math.cos(math.pi * i / k)) / 2, 0) for i in range(k + 1)]
    return _flat(pts), (length, s * shift, 0, 0)


def _slope_profile(height, grade, ease):
    """(f, u) up a slope of `grade` rising `height`, easing in from level and back out to it over `ease`
    blocks at each end. Returns the points and the length."""
    h = abs(height)
    ease = min(ease, h / grade)
    run = h / grade - ease  # the straight part, between the two easings
    length = run + 2 * ease
    sign = 1 if height > 0 else -1

    def u(f):
        if f < ease:
            y = grade * f * f / (2 * ease) if ease else 0
        elif f < ease + run:
            y = grade * ease / 2 + grade * (f - ease)
        else:
            g = length - f
            y = h - (grade * g * g / (2 * ease) if ease else 0)
        return sign * y

    k = _n(length * 1.4)
    return [(length * i / k, u(length * i / k)) for i in range(k + 1)], length


def climb(height, grade="gentle"):
    """Up (or down, for a negative height) `height` blocks at a gentle or steep grade."""
    g = GENTLE if grade == "gentle" else STEEP
    pts, length = _slope_profile(height, g, 6 if g == GENTLE else 5)
    return _plane(pts), (round(length), 0, height, 0)


def lift(height):
    """The lift hill: a steep climb of `height` blocks, slowly, on the chain."""
    return climb(height, "steep")


def drop(height, over=4, out=6):
    """Over the edge and straight down `height` blocks, then pulling out level: a quarter circle of
    `over` blocks over the crest, the vertical drop, and a quarter circle of `out` blocks at the bottom."""
    fall = height - over - out
    if fall < 0:
        raise ValueError(f"a drop of {height} needs at least {over + out} blocks")
    pts = []
    for i in range(_n(over * math.pi / 2)):
        a = math.pi / 2 * i / _n(over * math.pi / 2)
        pts.append((over * math.sin(a), -over * (1 - math.cos(a))))
    for i in range(_n(fall)):
        pts.append((over, -over - fall * i / _n(fall)))
    k = _n(out * math.pi / 2)
    for i in range(k + 1):
        a = math.pi / 2 * i / k
        pts.append((over + out - out * math.cos(a), -over - fall - out * math.sin(a)))
    return _plane(pts), (over + out, 0, -height, 0)


def airtime(height, length=None):
    """A camelback: up `height` blocks and straight back down, a hump that lifts riders out of their seat."""
    length = length or math.ceil(math.pi * height / STEEP)
    k = _n(length * 1.4)
    pts = [(length * i / k, height * (1 - math.cos(2 * math.pi * i / k)) / 2) for i in range(k + 1)]
    return _plane(pts), (length, 0, 0, 0)


def helix(side, turns=2, rise=-12, radius=12):
    """`turns` circles (in quarters) to the right or left, climbing (or for a negative rise, dropping)
    `rise` blocks a turn. The circle's center is `radius` blocks to that side of where it starts."""
    s = 1 if side == "right" else -1
    a_end = 2 * math.pi * turns
    k = _n(math.hypot(radius * a_end, rise * turns))
    pts = [(radius * math.sin(a_end * i / k), s * radius * (1 - math.cos(a_end * i / k)), rise * turns * i / k)
           for i in range(k + 1)]
    ef, er, eu = pts[-1]
    return _flat(pts), (round(ef), round(er), round(eu), round(s * turns * 4) % 4)


def loop(radius=7, shift=4):
    """A vertical loop, drifting `shift` blocks right on the way round so it comes out beside where it
    went in and carries on parallel. The track turns over at the top; the rider hangs upright under it."""
    k = _n(2 * math.pi * radius)
    lead = radius  # straight in and out so the loop stands clear of the track either side
    pts = []
    for i in range(k + 1):
        a = 2 * math.pi * i / k
        pts.append((lead + radius * math.sin(a), shift * (1 - math.cos(a / 2)) / 2, radius * (1 - math.cos(a))))
    plane = _plane([(f, u) for f, _, u in pts])
    body = [(f, r, u, up) for (f, _, u, up), (_, r, _) in zip(plane, pts)]
    head = straight(lead)[0]
    tail = [(f + lead, r + shift, u, up) for f, r, u, up in straight(lead)[0]]
    return head + body + tail, (2 * lead, shift, 0, 0)


def gap(length, height, catch=0.3):
    """The track runs out: off the end, a fall of `height` blocks over `length`, and caught by track for
    the last `catch` of it, levelling out."""
    k = _n(math.hypot(length, height) * 1.4)
    pts = [(length * i / k, -height * (3 * (i / k) ** 2 - 2 * (i / k) ** 3)) for i in range(k + 1)]
    out = _plane(pts)
    return [(f, r, u, up, f >= length * (1 - catch)) for f, r, u, up in out], (length, 0, -height, 0)


PIECES = {
    "straight": straight,  # n
    "turn": turn,  # side, radius=6, quarters=1
    "uturn": lambda side, radius=5: turn(side, radius, 2),
    "sbend": sbend,  # side, shift=4, length=14
    "climb": climb,  # height (negative goes down), grade="gentle" or "steep"
    "lift": lift,  # height
    "drop": drop,  # height
    "airtime": airtime,  # height, length
    "helix": helix,  # side, turns=2, rise=-12, radius=12
    "loop": loop,  # radius=7, shift=4
    "gap": gap,  # length, height, catch=0.3
    "launch": straight,  # n; its speed jumps
    "tunnel": straight,  # n; walled and roofed
    "splash": straight,  # n; through a pool
    "brakes": straight,  # n; slows to a crawl
    "station": straight,  # n; platform, roof and start button on the right
}
# Pieces with a speed of their own: the car's speed eases to it over the piece.
SPEEDS = {"lift": 5, "brakes": 3, "station": 3, "launch": 26}


def _piece(spec):
    kind, *args = spec if isinstance(spec, list) else [spec]
    kw = args.pop() if args and isinstance(args[-1], dict) else {}
    return kind, args, kw


# --- laying the pieces out --------------------------------------------------------------------


def _frame(heading):
    d = HEADINGS[heading]
    r = HEADINGS[ORDER[(ORDER.index(heading) + 1) % 4]]
    return d, r


def _to_world(pos, heading, f, r, u):
    d, rt = _frame(heading)
    return add(pos, add(add(mul(d, f), mul(rt, r)), (0, u, 0)))


def layout(ride):
    """Where each piece goes: [(kind, args, kw, start, heading, end, end heading)], in blueprint
    coordinates. A start is the middle of the track bed's block: x and z on the block's center."""
    x, y, z, h = ride["start"]
    pos = (x + 0.5, float(y), z + 0.5)
    out = []
    for spec in ride["pieces"]:
        kind, args, kw = _piece(spec)
        _, (ef, er, eu, q) = PIECES[kind](*args, **kw)
        end = _to_world(pos, h, ef, er, eu)
        h2 = ORDER[(ORDER.index(h) + q) % 4]
        out.append((kind, args, kw, pos, h, end, h2))
        pos, h = end, h2
    return out


def samples(ride):
    """Points every STEP blocks or so along the ride, each with its position "p" (the middle of the track
    bed), the track's tangent "t", "up" and "side", its speed, whether there's track and supports, and
    which piece "i" it's on."""
    out = []
    pieces = layout(ride)
    for i, (kind, args, kw, pos, h, end, h2) in enumerate(pieces):
        path, _ = PIECES[kind](*args, **kw)
        d, rt = _frame(h)
        for s in path:
            f, r, u, up = s[:4]
            has_track = s[4] if len(s) > 4 else True
            wup = add(add(mul(d, up[0]), mul(rt, up[1])), (0, up[2], 0))
            out.append({"p": _to_world(pos, h, f, r, u), "up": norm(wup), "i": i, "kind": kind, "track": has_track,
                        "supports": kind not in ("gap", "loop")})
    last = pieces[-1]
    out.append({"p": last[5], "up": (0, 1, 0), "i": len(pieces) - 1, "kind": "end", "track": False, "supports": False})
    n = len(out)
    for k, s in enumerate(out):
        a, b = out[max(k - 1, 0)]["p"], out[min(k + 1, n - 1)]["p"]
        s["t"] = norm(sub(b, a))
        # Square the up against the tangent, so the frame stays true where the numbers drift.
        s["up"] = norm(sub(s["up"], mul(s["t"], dot(s["up"], s["t"]))))
        s["side"] = norm(cross(s["t"], s["up"]))
    _speeds(out, pieces)
    return out


def _speeds(ss, pieces):
    """The car's speed at every sample: easing to a piece's own speed where it has one, and otherwise
    gaining speed downhill and losing it uphill and to drag."""
    v = SPEEDS.get(pieces[0][0], 8)
    first, count = {}, {}
    for k, s in enumerate(ss):
        first.setdefault(s["i"], k)
        count[s["i"]] = count.get(s["i"], 0) + 1
    for k, s in enumerate(ss):
        kind, kw = pieces[s["i"]][0], pieces[s["i"]][2]
        own = kw.get("speed", SPEEDS.get(kind))
        if k:
            ds = math.dist(s["p"], ss[k - 1]["p"])
            if own is not None:
                k0 = first[s["i"]]
                frac = (k - k0) / count[s["i"]]
                v_in = ss[k0 - 1]["speed"] if k0 else own
                v = v_in + (own - v_in) * min(1.0, frac * (4 if kind == "launch" else 1.5))
            else:
                v2 = v * v + 2 * GRAVITY * (ss[k - 1]["p"][1] - s["p"][1]) - DRAG * v * ds
                v = max(SLOWEST, min(FASTEST, math.sqrt(max(0.0, v2))))
        s["speed"] = v


def feet(s):
    """Where a rider's feet are: on top of the track bed, on the track's up side."""
    return add(s["p"], s["up"])


def eye(s):
    return add(feet(s), mul(s["up"], EYE))


def look(t):
    """Bedrock yaw and pitch facing along t: yaw 0 is south (+z), 90 west; pitch -90 is straight up."""
    yaw = math.degrees(math.atan2(-t[0], t[2]))
    pitch = -math.degrees(math.asin(max(-1.0, min(1.0, t[1]))))
    return yaw, pitch


def timeline(ride):
    """(seconds, sample) for every sample: the time each one is reached at its speed."""
    ss = samples(ride)
    t, out = 0.0, []
    for k, s in enumerate(ss):
        if k:
            v = max(0.5, (s["speed"] + ss[k - 1]["speed"]) / 2)
            t += math.dist(s["p"], ss[k - 1]["p"]) / v
        out.append((t, s))
    return out


def keyframes(ride):
    """Keyframes every KEY ticks: [x, y, z, yaw, pitch] at the rider's eyes, in blueprint coordinates.
    Yaw is unwrapped so it never jumps by more than half a turn between frames."""
    tl = timeline(ride)
    dt = KEY / TICKS
    out, j, prev_yaw = [], 0, None
    n = int(tl[-1][0] / dt) + 1
    for f in range(n + 1):
        t = min(f * dt, tl[-1][0])
        while j + 1 < len(tl) - 1 and tl[j + 1][0] < t:
            j += 1
        (ta, a), (tb, b) = tl[j], tl[min(j + 1, len(tl) - 1)]
        u = 0.0 if tb <= ta else max(0.0, min(1.0, (t - ta) / (tb - ta)))
        e = add(mul(eye(a), 1 - u), mul(eye(b), u))
        yaw, pitch = look(norm(add(mul(a["t"], 1 - u), mul(b["t"], u))))
        if prev_yaw is not None:
            yaw = prev_yaw + (yaw - prev_yaw + 180) % 360 - 180
        prev_yaw = yaw
        out.append([round(e[0], 2), round(e[1], 2), round(e[2], 2), round(yaw, 1), round(pitch, 1)])
    return out


def piece_times(ride):
    """Seconds into the ride at which each piece starts."""
    times = {}
    for t, s in timeline(ride):
        times.setdefault(s["i"], t)
    return [times.get(i, 0.0) for i in range(len(ride["pieces"]))]


def duration(ride):
    return timeline(ride)[-1][0]


def clearance(ride):
    """Cells a rider's body and head pass through, plus the cell above the head. Nothing may be built here."""
    out = set()
    for s in samples(ride):
        f = feet(s)
        for h in (0.5, 1.5, 2.5):
            out.add(cell(add(f, mul(s["up"], h))))
    return out


def crossings(ride):
    """Where the ride runs into itself: {(piece, other piece): cells} for track of one piece in the
    space a rider of another needs, or crossing another's track, for pieces that aren't neighbors.
    Empty for a good layout."""
    track_at, body_at = {}, {}
    for s in samples(ride):
        if s["track"]:
            mid = add(s["p"], mul(s["up"], 0.5))
            for w in (-1, 0, 1):
                track_at.setdefault(cell(add(mid, mul(s["side"], w))), set()).add(s["i"])
        f = feet(s)
        for h in (0.5, 1.5, 2.5):
            body_at.setdefault(cell(add(f, mul(s["up"], h))), set()).add(s["i"])
    lay = layout(ride)
    n = len(lay)
    closed = math.dist(lay[-1][5], lay[0][3]) < 1e-6  # a circuit: the last piece runs into the first
    near = lambda i, j: abs(i - j) <= 1 or closed and {i, j} == {0, n - 1}
    out = {}
    for c, mine in track_at.items():
        for i in mine:
            for j in body_at.get(c, set()) | mine:
                if not near(i, j):
                    out.setdefault((min(i, j), max(i, j)), set()).add(c)
    return out


def bore(ride, width=2, height=4):
    """Cells around the track and its riders that scenery must leave empty: `width` blocks either side
    of the middle, from under the track to `height` above it."""
    out = set()
    for s in samples(ride):
        for w in range(-width, width + 1):
            for h in range(-1, height + 1):
                out.add(cell(add(add(s["p"], mul(s["side"], w)), mul(s["up"], h + 0.5))))
    return out


# --- building it --------------------------------------------------------------------------------


def _connect(cells):
    """Fill the corner between two blocks that only touch at an edge, so a line of blocks reads as one
    solid line on curves and slopes. `cells` is a path of (cell, block) in order."""
    out = {}
    prev = None
    for c, b in cells:
        if prev and prev != c:
            dx, dy, dz = sub(c, prev)
            if dx and dz:
                out.setdefault((prev[0], c[1], c[2]), b)
            if dy and (dx or dz):
                out.setdefault((c[0], prev[1], c[2]) if dy > 0 else (prev[0], c[1], prev[2]), b)
        out.setdefault(c, b)
        prev = c
    return out


def track(ride, rail="red_concrete", spine="red_concrete", tie="black_concrete", support="white_concrete",
          support_every=8, brake="iron_block"):
    """The track's blocks, {(x, y, z): block}: 3 wide, a rail either side of a spine down the middle,
    the spine a tie every other block. Supports stand under upright stretches every `support_every`
    blocks, wherever they reach the ground without passing through track or a rider. Nothing is placed
    where a rider passes."""
    ss = samples(ride)
    clear = clearance(ride)
    lines = {-1: [], 0: [], 1: []}
    run, ties = 0.0, {}
    for k, s in enumerate(ss):
        if k:
            run += math.dist(s["p"], ss[k - 1]["p"])
        if not s["track"]:
            for w in lines:
                lines[w].append((None, None))
            continue
        mid = add(s["p"], mul(s["up"], 0.5))
        for w in lines:
            c = cell(add(mid, mul(s["side"], w)))
            if w:
                lines[w].append((c, rail))
            else:
                ties.setdefault(c, int(run + 0.5) % 2 == 0)  # blocks change half a block either side of a start
                lines[w].append((c, brake if s["kind"] == "brakes" else tie if ties[c] else spine))
    blocks = {}
    for w, path in lines.items():
        run_cells = []
        for c, b in path + [(None, None)]:
            if c is None:
                for cc, bb in _connect(run_cells).items():
                    blocks.setdefault(cc, bb)
                run_cells = []
            else:
                run_cells.append((c, b))
    for c in clear:
        blocks.pop(c, None)
    # Supports: a pillar down to the ground from under the spine.
    run, last = 0.0, -support_every
    for k, s in enumerate(ss):
        if k:
            run += math.dist(s["p"], ss[k - 1]["p"])
        if not (s["track"] and s["supports"] and s["up"][1] > 0.95 and run - last >= support_every):
            continue
        x, y, z = cell(sub(add(s["p"], mul(s["up"], 0.5)), s["up"]))
        column = [(x, yy, z) for yy in range(1, y + 1)]
        if y < 1 or any(c in clear or c in blocks for c in column):
            continue
        last = run
        for c in column:
            blocks[c] = support
    return blocks


def decor(ride, roof="red_concrete", post="black_concrete", platform="smooth_stone", pool="prismarine",
          tunnel="black_concrete"):
    """What some pieces bring besides track, {(x, y, z): block}: the station's platform, roof and
    button, a splash piece's pool, a tunnel's walls and roof, and the broken stubs where a gap begins.
    Also the station's "button" and "exit" (where riders are set down), as cells."""
    blocks, marks = {}, {}
    for kind, args, kw, pos, h, end, h2 in layout(ride):
        n = round(math.dist((pos[0], pos[2]), (end[0], end[2])))
        at = lambda f, r, u: cell(_to_world(pos, h, f, r, u + 0.5))
        if kind == "station":
            for f in range(n):
                for r in (2, 3, 4):
                    blocks[at(f, r, 0)] = platform
                for r in range(-2, 5):
                    blocks[at(f, r, 6)] = roof if f % 4 else post
            for f in (0, n // 2, n - 1):
                for r in (-2, 4):
                    for u in range(1, 6):
                        blocks[at(f, r, u)] = post
            marks["button"] = at(n - 4, 3, 2)
            blocks[at(n - 4, 3, 1)] = "red_concrete"
            blocks[marks["button"]] = 'stone_button ["facing_direction"=1]'
            marks["exit"] = at(n - 7, 3, 1)
        elif kind == "splash":
            for f in range(-1, n + 1):
                for r in range(-5, 6):
                    edge = f in (-1, n) or abs(r) == 5
                    blocks[at(f, r, -1)] = pool
                    if abs(r) >= 2:
                        blocks[at(f, r, 0)] = pool if edge else "water"
        elif kind == "tunnel":
            for f in range(n):
                for u in range(0, 5):
                    blocks[at(f, -2, u)] = tunnel
                    blocks[at(f, 2, u)] = tunnel
                for r in range(-2, 3):
                    blocks[at(f, r, 4)] = tunnel
        elif kind == "gap":
            for f, r, u, b in ((1, -1, -1, "red_concrete"), (1, 1, -2, "red_concrete"), (2, 0, -1, "black_concrete"),
                               (2, 1, -3, "chain")):
                blocks[at(f, r, u)] = b
    clear = clearance(ride)
    return {c: b for c, b in blocks.items() if c not in clear}, marks


EVENTS = """Events, at a piece ("at": its number or name, plus "after": seconds into it) or a time ("s": seconds):
  "shake": [intensity, seconds]       camera shake
  "sound": "name" or [name, volume, pitch]
  "lightning": [x, y, z]              a bolt at that spot (blueprint coordinates, above the ground)
  "dark": seconds                     everything goes black and silent
  "title": "text"
  "run": [command, ...]               anything else, as the rider (@s)
  "blocks": [[x, y, z, block], ...]   set these blocks (blueprint coordinates), e.g. a splash's plume
  "dragon": {"until": piece, "ahead": seconds, "lead": blocks, "swing": blocks, "up": blocks, "period": seconds}
      an Ender Dragon flying out front: where the track will be `ahead` seconds on, `lead` blocks further
      along the way the track heads, weaving `swing` blocks either side every `period` seconds, so it
      stays where a rider looking ahead can see it."""


def splash_frames(ride, i, length=10):
    """The plume a splash piece throws up as the car hits the pool: [(seconds into the piece, [(cell,
    block)])]. Walls of water rise either side of the car and an arch of spray goes up over the track
    ahead, where a rider looking forward sees it; they peak, break into spray and are gone. Each frame
    clears what the last one placed and it doesn't need. Never where a rider or the track is."""
    kind, args, kw, pos, h, end, h2 = layout(ride)[i]
    keep_off = clearance(ride) | set(track(ride))
    at = lambda f, r, u: cell(_to_world(pos, h, f, r, u + 0.5))
    water = ["light_blue_stained_glass", "blue_stained_glass", "light_blue_stained_glass", "cyan_stained_glass"]

    def wall(height):
        cells = {}
        for f in range(length):
            top = max(1, height - abs(f - 3) // 2)  # tallest just after the car hits, tapering either way
            for side in (-1, 1):
                for u in range(1, top + 1):
                    r = side * (2 + int(u * 0.5))  # flaring outward as it rises
                    foam = u >= top - 1
                    for rr in (r, r + side, r + 2 * side):
                        cells[at(f, rr, u)] = "white_stained_glass" if foam else water[(f + u + rr) % 4]
        return cells

    def arch(height, start, depth=8):
        """Spray thrown forward: an arch over the track from `start` blocks on, peaking `height` up."""
        cells = {}
        for f in range(start, start + depth):
            for r in range(-7, 8):
                u = round(4 + (height - 4) * (1 - (r / 7) ** 2))
                for uu in (u, u + 1):
                    cells[at(f, r, uu)] = "white_stained_glass" if (f + r) % 3 == 0 else water[(f + r + uu) % 4]
        return cells

    def spray(seed):
        cells = {}
        for f in range(-1, length + 8):
            for r in list(range(-9, -1)) + list(range(2, 10)):
                for u in range(2, 12):
                    if (f * 7 + r * 13 + u * 5 + seed) % 8 == 0:
                        cells[at(f, r, u)] = "white_stained_glass" if u > 6 else "light_blue_stained_glass"
            for r in range(-1, 2):  # and a little falling back over the track ahead
                for u in range(5, 10):
                    if f > 4 and (f * 5 + r * 3 + u + seed) % 6 == 0:
                        cells[at(f, r, u)] = "white_stained_glass"
        return cells

    shapes = [(0.05, wall(3)), (0.2, {**wall(6), **arch(7, 6)}), (0.35, {**wall(9), **arch(10, 9)}),
              (0.55, {**wall(10), **arch(11, 12)}), (0.8, spray(1)), (1.05, spray(4)), (1.4, {})]
    out, placed = [], {}
    for t, cells in shapes:
        cells = {c: b for c, b in cells.items() if c not in keep_off}
        frame = [(c, "air") for c in placed if c not in cells] + list(cells.items())
        placed = cells
        out.append((t, frame))
    return out


def rolling(ride, every=1.5):
    """The minecart rumble on the lift hill, under the chain's clanks: (seconds, volume, pitch) every
    `every` seconds while the car is on a lift."""
    out, next_t = [], 0.0
    for t, s in timeline(ride):
        if s["kind"] != "lift" or t < next_t:
            continue
        next_t = t + every
        out.append((round(t, 2), 0.8, 0.7))
    return out


def events(ride):
    """The ride's events as the world script runs them: {"t": keyframe, "run": [commands as the rider]},
    or a dragon. See EVENTS. Without being asked, the lift hill's chain clanks every second, a launch
    roars, a splash throws up a plume of water, and the car rumbles like a minecart on the chain.
    Lightning and blocks are placed by world_ride, which knows the ground height; here they're left as
    "lightning" and "blocks"."""
    times = piece_times(ride)
    names = ride.get("names", {})
    index = lambda a: names[a] if isinstance(a, str) else a
    when = lambda e: e["s"] if "s" in e else times[index(e["at"])] + e.get("after", 0)
    frame = lambda s: round(s * TICKS / KEY)
    evs = list(ride.get("events", []))
    for i, spec in enumerate(ride["pieces"]):
        kind = _piece(spec)[0]
        if kind == "lift":
            end = times[i + 1] if i + 1 < len(times) else duration(ride)
            evs += [{"s": times[i] + k, "sound": ["random.click", 1, 0.5]} for k in range(1, int(end - times[i]))]
        if kind == "launch":
            evs.append({"at": i, "sound": ["firework.launch", 1, 0.6], "shake": [0.8, 0.6]})
        if kind == "splash":
            evs.append({"at": i, "after": 0.05, "sound": ["random.splash", 1, 0.6], "shake": [1.2, 0.8]})
            for t, plume in splash_frames(ride, i):
                evs.append({"at": i, "after": t, "blocks": [[*c, b] for c, b in plume]})
            for k, t in enumerate((0.05, 0.25, 0.45, 0.7)):
                evs.append({"at": i, "after": t, "run": [f"particle minecraft:water_splash_particle ~{dx} ~{dy} ~{dz}"
                                                        for dx, dy, dz in ((2, k, 0), (-2, k, 0), (0, k, 2), (0, k, -2), (1, k + 1, 1), (-1, k + 1, -1))]})
    evs += [{"s": t, "sound": ["minecart.base", vol, pitch]} for t, vol, pitch in rolling(ride)]
    out = []
    for e in evs:
        run = []
        if "shake" in e:
            run.append("camerashake add @s {} {} rotational".format(*e["shake"]))
        if "sound" in e:
            name, vol, pitch = (e["sound"], 1, 1) if isinstance(e["sound"], str) else e["sound"]
            run.append(f"playsound {name} @s ~ ~ ~ {vol} {pitch}")
        if "dark" in e:
            run += ["stopsound @s", f"effect @s blindness {math.ceil(e['dark'])} 0 true"]
        if "title" in e:
            run.append(f"title @s title {e['title']}")
        run += e.get("run", [])
        ev = {"t": frame(when(e))}
        if run:
            ev["run"] = run
        if "lightning" in e:
            ev["lightning"] = e["lightning"]
        if "blocks" in e:
            ev["blocks"] = e["blocks"]
        if "dragon" in e:
            d = e["dragon"]
            ev["dragon"] = {"until": frame(times[index(d["until"])]), "ahead": round(d.get("ahead", 0.6) * TICKS),
                            "lead": d.get("lead", 6), "swing": d.get("swing", 7), "up": d.get("up", 4),
                            "period": round(d.get("period", 4) * TICKS)}
        out.append(ev)
    return sorted(out, key=lambda ev: ev["t"])


def world_ride(ride, ox, gy, oz):
    """The ride as the world script needs it, in world coordinates."""
    w = lambda p: [p[0] + ox, p[1] + gy, p[2] + oz]
    marks = decor(ride)[1]
    frames = [[x + ox, y + gy, z + oz, yaw, pitch] for x, y, z, yaw, pitch in keyframes(ride)]
    evs = []
    for ev in events(ride):
        if "lightning" in ev:
            at = ev.pop("lightning")
            ev["run"] = ev.get("run", []) + ["summon lightning_bolt {} {} {}".format(*w(at))]
        if "blocks" in ev:
            ev["run"] = ev.get("run", []) + ["setblock {} {} {} {}".format(*w(c[:3]), c[3]) for c in ev.pop("blocks")]
        evs.append(ev)
    return {"button": w(marks["button"]), "exit": w(marks["exit"]), "frames": frames, "key": KEY, "seatEye": SEAT_EYE,
            "events": evs}
