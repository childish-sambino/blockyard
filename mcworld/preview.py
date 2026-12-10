"""`blockyard preview <blueprint>`: check a house blueprint without building it.

Writes to tmp/preview/<blueprint>/: a floor plan image per story, a 3D view from each
camera in the blueprint's "views", and, where a view names the listing photo it was
set up to match, a side-by-side sheet of the photo and the render.

    "views": {"front": {"eye": [x, y, z], "focus": [x, y, z], "fov": 55, "photo": "/path/to/01-front.jpg"}}
"""

import shutil
import subprocess
from pathlib import Path

from . import house as H
from . import render as R
from .paths import DATA

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
OUT = DATA / "tmp" / "preview"


class _Blocks:
    """The world reader's interface over a blueprint's blocks, with plain ground around them."""

    def __init__(self, blocks):
        self.blocks = blocks

    def block(self, x, y, z):
        b = self.blocks.get((x, y, z))
        if b is None:
            b = "grass_block" if y == 0 else ("dirt" if y < 0 else "air")
        return b.split(" [")[0]


def floor_png(plan, f, cell=20):
    """Top-down slice one block above a story's floor. Doorways are green, open-to-below is dark."""
    y = f * plan.story + 1
    walls = plan.walls[f] | set(plan.cladding[f])
    xs = [x for x, _ in walls] + [x for x, _ in plan.walls[0]]
    zs = [z for _, z in walls] + [z for _, z in plan.walls[0]]
    x1, x2, z1, z2 = min(xs) - 2, max(xs) + 2, min(zs) - 2, max(zs) + 2
    grid = bytes((150, 150, 150))
    rows = []
    for z in range(z1, z2 + 1):
        row = bytearray()
        for x in range(x1, x2 + 1):
            b = plan.blocks.get((x, y, z))
            if b in (None, "air"):
                if (x, z) in walls:
                    c = (60, 200, 90)
                elif (x, z) in plan.rooms[f]:
                    c = (245, 235, 215) if plan.blocks.get((x, f * plan.story, z)) not in (None, "air") else (40, 40, 60)
                else:
                    c = (200, 220, 200)
            elif "glass" in b:
                c = (80, 150, 255)
            elif "stairs" in b:
                c = (255, 140, 0)
            else:
                c = R._rgb(R.color(b.split(" [")[0]))
            row += bytes(c) * (cell - 1) + grid
        rows += [bytes(row)] * (cell - 1) + [grid * (len(row) // 3)]
    return R.png((x2 - x1 + 1) * cell, (z2 - z1 + 1) * cell, rows)


def run(name, views=None, holiday=False):
    bp = H.load_blueprint(name)
    bp["holiday_lights"] = holiday
    plan = H.Plan(bp)
    blocks = plan.build()
    for x, y, z in H.leaks(blocks):
        print(f"  water would run out at {x} {y} {z}")
    out = OUT / name
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for f in range(len(plan.rooms)):
        path = out / f"floor-{f + 1}.png"
        path.write_bytes(floor_png(plan, f))
        written.append(path)
    x1, z1, x2, z2 = bp["area"]
    top = max(y for _, y, _ in blocks) + 2
    box = ((x1, -3, z1), (x2, top, z2))
    world = _Blocks(blocks)
    pairs = []
    for view, v in bp.get("views", {}).items():
        if views and view not in views:
            continue
        html = out / f"{view}.html"
        html.write_text(R.viewer_html(world, box, view, focus=v["focus"], eye=v["eye"], fov=v.get("fov", 60)))
        png = out / f"{view}.png"
        subprocess.run(
            [CHROME, "--headless=new", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--window-size=1280,853",
             "--hide-scrollbars", "--virtual-time-budget=8000", f"--screenshot={png}", f"file://{html}"],
            capture_output=True,
        )
        written.append(png)
        if v.get("photo") and Path(v["photo"]).exists():
            pairs += [v["photo"], str(png)]
    if pairs and shutil.which("magick"):
        sheet = out / "compare.jpg"
        subprocess.run(["magick", "montage", *pairs, "-tile", f"2x{len(pairs) // 2}", "-geometry", "640x427+4+4", str(sheet)],
                       check=True)
        written.append(sheet)
    return written
