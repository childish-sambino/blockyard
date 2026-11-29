# Blockyard

Blockyard runs Minecraft Bedrock worlds on a Mac in Docker, one container per world, and builds mazes and houses in them.

## What it does

- Runs a Bedrock server per world ([itzg/minecraft-bedrock-server](https://github.com/itzg/docker-minecraft-bedrock-server), an x86-64 image that runs under Rosetta on Apple silicon), each on its own port.
- Generates a 3D maze at the world's spawn, with clues, a race timer, and a story intro.
- Builds houses from JSON blueprints: rooms, doors, windows, roofs, yards, pools, plots for players, and roller coasters.
- Serves a dashboard that shows who is playing, where, and what they built, and switches worlds on and off.
- Takes snapshots of a world while people play and keeps the recent ones.
- Runs a LAN relay so every world shows up under LAN Games on consoles.

## Requirements

- macOS.
- OrbStack or Docker Desktop. On Apple silicon you also need Rosetta (`softwareupdate --install-rosetta --agree-to-license`), and Docker Desktop needs its Rosetta setting turned on. OrbStack uses Rosetta on its own.
- Python 3.11 or later when you run from a clone. The Homebrew formula brings its own.
- Google Chrome for `preview` camera views and ImageMagick for compare sheets. Both are optional.
- Node, only to run the tests.

Blockyard starts each server with `EULA=TRUE`, so running it accepts the [Minecraft End User License Agreement](https://www.minecraft.net/eula).

## Install with Homebrew

```sh
brew tap childish-sambino/tap
brew trust --formula childish-sambino/tap/blockyard
brew install childish-sambino/tap/blockyard
```

`brew trust` is needed because Homebrew only installs formulae from a third-party tap once you have said you trust them.

Update with `brew upgrade childish-sambino/tap/blockyard && blockyard dashboard --install`. The second command restarts a background dashboard on the new version. Uninstall with `blockyard dashboard --uninstall && brew uninstall blockyard`.

## Run from a clone

```sh
git clone https://github.com/childish-sambino/blockyard.git && cd blockyard && ./blockyard --help
```

## Where your worlds live

Everything Blockyard writes goes in one data folder, `BLOCKYARD_HOME`, which defaults to `~/.local/share/blockyard`. It never sits in the code folder, so a clone, an upgrade, or a Homebrew reinstall leaves your worlds alone.

```
server.toml            server-wide settings
worlds/                one TOML file per world
blueprints/            your house blueprints
server/instances/      each world's server folder and saves
server/backups/        snapshots
server/activity/       who joined, left, and built, per world
server/power/          the up and down runs in progress (see below)
server/lan/            the LAN relay's copy of the code
server/power.log       output of runs started from a page
tmp/preview/           blueprint previews
```

`blockyard dashboard --install` records the data folder in the background agent it writes, so the agent keeps using the folder you installed it from.

## Everyday use

```sh
blockyard up         # start the server (--all starts every world)
blockyard down       # stop it (snapshots first if anyone played since the last snapshot; --warn 30 warns players and waits; the last world down takes the LAN relay with it)
blockyard status     # what's running and how to join
blockyard list       # worlds, * marks the live one
blockyard use NAME   # switch the live world
```

Join from the same Wi-Fi:

- **Xbox:** Play > Friends tab > LAN Games.
- **iPhone/iPad:** Play > Servers > Add Server, using the address `blockyard status` prints and port 19132.

The Mac has to stay awake while people play. Closing the lid or letting it sleep takes the server down. `caffeinate -i` in a terminal tab keeps it awake until you press Ctrl-C.

## Making a world

```sh
blockyard new
```

This asks for the game mode, difficulty, PvP, maze size, lighting, clue theme, effects, an optional rescue pet, and the intro story. It then generates mazes and keeps the hardest one that passes every check, creates the world, builds the maze, and reads blocks back from the world to confirm the build matches the plan. Pass `--map` to print each floor before building, and `--defaults` to skip the questions.

## Changing settings

Each world's settings live in `worlds/NAME.toml`, and server-wide ones in `server.toml`. Every setting has a comment explaining it.

- Game mode, difficulty, PvP, game rules, and the maze's gameplay switches (timer, hints, effects, intro, pet): edit the file, then run `blockyard restart`.
- Maze shape (size, floors, layout, lighting, theme, clue amount): edit the file, then run `blockyard build`. `blockyard build --reroll` makes a brand new maze with the same settings. `layout = "rooms"` swaps the plain corridors for rooms and halls (size 12 or more); `room_share`, `tall_halls`, `scenery`, `doors`, `ramp`, and `clue_taper` tune it.

## Dashboard

```sh
blockyard dashboard              # open http://localhost:8766/: who's playing, where, and what they've built
blockyard dashboard --install    # keep it running in the background (a launchd agent); --uninstall stops it
```

It restarts itself when the code in `mcworld/` changes. It has a switch for each world that runs `blockyard up` or `blockyard down` in the background and logs to `server/power.log`. A world with players on asks before stopping, then warns them in game for 30 seconds, and Cancel stop calls it off during that countdown. While people are playing it takes a snapshot every hour. The page answers only to localhost and only takes changes from itself.

## Driving it from other tools

`blockyard status --json` prints every world and where its run stands. The top level has `worlds`, `log` (the run log's path), and `dashboard` (the dashboard's URL). Each world has `name`, `title`, `running`, `port`, `online` (the players on), `busy` (`"starting"`, `"stopping"`, or null), `cancellable`, and `failed` (the last run's error, or null). A world whose settings can't be read also has `error`.

- `blockyard up NAME` or `blockyard up --all` starts worlds.
- `blockyard down NAME` or `blockyard down --all [--warn N]` stops them. With `--warn`, players on the world are warned in game and the stop waits N seconds.
- `blockyard down NAME --cancel` calls off a stop that is still in its warning countdown.

Failures print `error: ...` and exit 1, including "already stopping" when another run holds the world and "Too late to cancel" once the countdown is over. Runs are shared across processes through `server/power/`, so a page, a script, and a terminal all see the same state.

## Houses from blueprints

A blueprint describes a house and its lot as rooms on a block grid. The schema is in the docstring of `mcworld/house.py`. Blockyard ships a small one:

```sh
blockyard preview cottage                  # floor plans in $BLOCKYARD_HOME/tmp/preview/cottage/
blockyard new mytown --blueprint cottage   # a world with the cottage built in it
```

Put your own blueprints in `blueprints/` in the data folder; one with the same name as an example wins. `skills/minecraft-house/SKILL.md` is a guide for recreating a real house from a floor plan and listing photos. A blueprint script (`<name>.py` next to its JSON) can import Blockyard's modules with `sys.path.insert(0, str(Path(shutil.which("blockyard")).resolve().parent))`, or a clone's path.

## How the maze works

- **Always solvable.** The maze is a spanning tree, so there is exactly one route through it and no sealed-off areas. Before building, a pathfinder walks the actual blocks the way a player can move (two blocks of headroom, one-block jumps, ladders, safe drops) and confirms that every cell, every checkpoint, and the treasure room can be reached from spawn.
- **Hard enough.** A maze is rejected if its route isn't at least three times the straight-line distance, has fewer than one wrong turn per 8 cells, has too few dead ends, never makes you go down a floor, or takes up more than a fifth of the maze.
- **Rooms and halls.** With `layout = "rooms"` about half of each floor is open rooms and halls (some L-shaped, one hall per floor two floors high), joined by doors and short corridors. Rooms are open inside, but between any two rooms there is still exactly one way. Wrong turns start small near the entrance and grow toward the exit, many rooms are dead ends, and clues come often early and thin out near the finish. Halls and some rooms hold scenery (giant cars, a pit lane, a podium, pools, and gardens) that means nothing, and the team color that marks the route only shows in rooms the route passes through. A few doors are real wooden doors. The walk-through check treats them as open.
- **Clues.** Themed blocks in the floor at the start of the right passage at some forks. Decoys sit down wrong branches. Belts and ores climb one rank at a time, F1 follows Ferrari red, and the word theme reveals letters. Clue blocks only go where they can't be seen through the ceiling below.
- **Adventure inside.** Players switch to Adventure mode inside the maze area (no breaking walls, no flying) and back to the world's mode when they leave. Their inventory is swapped for a stone sword and bread on the way in. `blockyard builder GAMERTAG` exempts someone so they can edit the maze.
- **Hot/cold hints.** Floors off the route are infested deepslate, which looks identical to normal deepslate. After a while off the route (15 seconds by default), a heartbeat starts and builds, then fog, then darkness pulses. Getting back on the route plays a chime.
- **Checkpoints.** Each floor's first spot on the route sets your respawn point, so dying puts you back on the last floor you reached.

Run `blockyard map --route` to see the solution (spoilers).

## Files

- `blockyard`: the command.
- `mcworld/`: the Python package. The name stays `mcworld` because the packs, ticking areas, and Docker names that worlds already carry are derived from it.
  - `maze.py`, `layout.py`, `pack.py`: maze generation, blocks and pathfinding, and the server pack.
  - `house.py`, `coaster.py`, `render.py`, `preview.py`: house blueprints, roller coasters, and previews.
  - `config.py`, `paths.py`: settings and where the code and data live.
  - `server.py`, `power.py`, `activity.py`, `backup.py`, `lan.py`, `world.py`, `changes.py`: Docker and console access, shared run state, activity logs, snapshots, the LAN relay, and reading saved worlds.
  - `cli.py`, `dashboard.py`, `dashboard.html`, `main.js`, `maze3d.js`, `static/`: the commands and the dashboard.
- `examples/blueprints/`: the example cottage.
- `skills/minecraft-house/`: a Claude Code skill for recreating a real house.
- `tests/`: the tests.

## Development

```sh
python3 -m unittest discover -s tests
```

The Node tests skip when `node` isn't installed.

## Releasing

1. Set `__version__` in `mcworld/__init__.py`, commit, and push.
2. Tag the commit and push the tag: `git tag -a vX.Y.Z -m vX.Y.Z && git push origin vX.Y.Z`. Never move a pushed tag.
3. Create the release: `gh release create vX.Y.Z --title vX.Y.Z --notes "..."`.
4. Update the formula as the [tap's README](https://github.com/childish-sambino/homebrew-tap#updating-a-formula) says, checks included.

## License

MIT.
