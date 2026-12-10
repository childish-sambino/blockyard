// Runs inside the Bedrock server (Script API). Generated into each world's pack by `blockyard`.
// Keeps the best-times board under player names, shows it at the plaza, and writes
// activity events to the server log as `MZ {json}` lines for the `blockyard dashboard`.
import { world, system, SignSide } from "@minecraft/server";

const CONFIG = __CONFIG__;
const BOARD_TAG = "mz_board";

// console.warn is the only level the server logs at its "warning" content log level.
const emit = (e, data = {}) => console.warn("MZ " + JSON.stringify({ e, ...data }));
const short = (id) => (id || "").replace("minecraft:", "");
const r1 = (v) => Math.round(v * 10) / 10;

function where(entity) {
  try {
    const l = entity.location;
    return { x: r1(l.x), y: r1(l.y), z: r1(l.z), d: short(entity.dimension.id) };
  } catch {
    return {};
  }
}

// --- best times ----------------------------------------------------------------

function objective() {
  return world.scoreboard.getObjective(CONFIG.objective);
}

function boardRows() {
  const obj = objective();
  if (!obj) return [];
  return obj
    .getScores()
    .map((s) => [s.participant.displayName, s.score])
    .filter(([, secs]) => secs > 0)
    .sort((a, b) => a[1] - b[1]);
}

const clock = (secs) => `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;

function boardText() {
  const rows = boardRows().slice(0, CONFIG.boardSize);
  const lines = rows.map(([name, secs], i) => `§e${i + 1}. §f${name}  §a${clock(secs)}`);
  return [`§6§l${CONFIG.boardTitle}§r`, ...(lines.length ? lines : ["§7No one has escaped yet..."])].join("\n");
}

// An objective throws, rather than returning undefined, for a name it has never seen:
// anyone finishing this maze for the first time.
function scoreOf(obj, who) {
  try {
    return obj.getScore(who);
  } catch {
    return undefined;
  }
}

function recordFinish(player) {
  const obj = objective();
  const secsObj = world.scoreboard.getObjective("mz_secs");
  if (!obj || !secsObj) return;
  const secs = scoreOf(secsObj, player);
  if (!secs) return;
  const best = scoreOf(obj, player.name);
  const isBest = best === undefined || best <= 0 || secs < best;
  if (isBest) obj.setScore(player.name, secs);
  emit("finish", { n: player.name, secs, best: isBest ? secs : best });
  emit("board", { rows: boardRows() });
  showBoard();
}

// --- the floating board at the plaza ---------------------------------------------

function playerNearBoard() {
  const b = CONFIG.board;
  return world.getAllPlayers().some((p) => {
    if (p.dimension.id !== "minecraft:overworld") return false;
    const l = p.location;
    return Math.abs(l.x - b.x) < 64 && Math.abs(l.z - b.z) < 64;
  });
}

// Floating names show through walls, so the board goes blank while anyone is in the maze.
const anyoneInMaze = () => world.getPlayers({ tags: ["mz_in"] }).length > 0;

function showBoard(force = false) {
  if (!CONFIG.board) return; // worlds without a maze only report activity
  // Only touch the board while someone is nearby, so its chunk is loaded
  // (or when `blockyard` asks and the chunk happens to be loaded).
  if (!force && !playerNearBoard()) return;
  const dim = world.getDimension("overworld");
  const b = CONFIG.board;
  const spot = { x: b.x, y: b.y + 1, z: b.z };
  try {
    // Armor stands were the first try at a board; their names only show when looked at.
    dim.getEntities({ type: "minecraft:armor_stand", tags: [BOARD_TAG] }).forEach((e) => e.remove());
    let boards = dim.getEntities({ type: "mz:floating_text", tags: [BOARD_TAG] });
    boards.slice(1).forEach((e) => e.remove());
    let board = boards[0];
    if (!board) {
      board = dim.spawnEntity("mz:floating_text", spot);
      board.addTag(BOARD_TAG);
    }
    const l = board.location;
    if (Math.abs(l.x - spot.x) + Math.abs(l.y - spot.y) + Math.abs(l.z - spot.z) > 0.3) board.teleport(spot);
    const text = anyoneInMaze() ? "" : boardText();
    if (board.nameTag !== text) board.nameTag = text;
  } catch (err) {
    // The chunk can still be loading right after someone arrives; the next pass retries.
  }
}

// --- breadcrumbs ---------------------------------------------------------------------

// Players holding the seeds leave carpet in their own color. Each crumb is remembered
// with when it was dropped, and removed after CONFIG.crumbs.ttl seconds or when its
// owner finishes or starts over. Parts of the maze nobody is near aren't loaded and
// can't be changed, so crumbs there wait until the next pass that finds them loaded.
const CRUMB_KEY = "mz_crumbs";
let crumbs = []; // [x, y, z, color index, dropped at (unix seconds), owner]
let crumbsDirty = false;
const now = () => Math.floor(Date.now() / 1000);

function loadCrumbs() {
  let text = "";
  for (let i = 0; ; i++) {
    const part = world.getDynamicProperty(`${CRUMB_KEY}_${i}`);
    if (typeof part !== "string") break;
    text += part;
  }
  try {
    crumbs = text ? JSON.parse(text) : [];
  } catch {
    crumbs = [];
  }
}

function saveCrumbs() {
  if (!crumbsDirty) return;
  crumbsDirty = false;
  const text = JSON.stringify(crumbs);
  let i = 0;
  for (; i * 30000 < text.length; i++) world.setDynamicProperty(`${CRUMB_KEY}_${i}`, text.slice(i * 30000, (i + 1) * 30000));
  // Clear leftover parts from a longer list.
  for (; world.getDynamicProperty(`${CRUMB_KEY}_${i}`) !== undefined; i++) world.setDynamicProperty(`${CRUMB_KEY}_${i}`, undefined);
}

function crumbColor(player) {
  const tag = player.getTags().find((t) => /^mz_c\d+$/.test(t));
  return tag ? Number(tag.slice(4)) : -1;
}

function holdingSeeds(player) {
  const inv = player.getComponent("minecraft:inventory")?.container;
  return inv?.getItem(player.selectedSlotIndex)?.typeId === CONFIG.crumbs.item;
}

function dropCrumbs() {
  const dim = world.getDimension("overworld");
  for (const player of world.getPlayers({ tags: ["mz_run"] })) {
    const color = crumbColor(player);
    if (color < 0 || !holdingSeeds(player)) continue;
    const l = player.location;
    const at = { x: Math.floor(l.x), y: Math.floor(l.y), z: Math.floor(l.z) };
    try {
      const here = dim.getBlock(at);
      const below = dim.getBlock({ x: at.x, y: at.y - 1, z: at.z });
      // Only on bare floor: not mid-jump, not on another crumb, ladder or water, not over a clue's light.
      if (!here?.isAir || !below || below.isAir || below.isLiquid) continue;
      if (below.typeId.endsWith("_carpet") || below.typeId.includes("ladder")) continue;
      here.setType(`minecraft:${CONFIG.crumbs.colors[color]}_carpet`);
      crumbs.push([at.x, at.y, at.z, color, now(), player.name]);
      crumbsDirty = true;
    } catch {
      // The block was in a chunk that just unloaded; skip this step.
    }
  }
}

function sweepCrumbs(shouldGo) {
  const dim = world.getDimension("overworld");
  const kept = [];
  for (const c of crumbs) {
    if (!shouldGo(c)) {
      kept.push(c);
      continue;
    }
    try {
      const block = dim.getBlock({ x: c[0], y: c[1], z: c[2] });
      if (!block) {
        kept.push(c); // not loaded: try again later
        continue;
      }
      if (block.typeId === `minecraft:${CONFIG.crumbs.colors[c[3]]}_carpet`) block.setType("minecraft:air");
    } catch {
      kept.push(c);
    }
  }
  if (kept.length !== crumbs.length) {
    crumbs = kept;
    crumbsDirty = true;
  }
}

if (CONFIG.crumbs) {
  // Expired or abandoned (owner gone more than the time limit) crumbs go; owners can't be
  // checked while offline, so age alone decides.
  const expired = (c) => c[5] === "*" || now() - c[4] > CONFIG.crumbs.ttl;
  system.run(loadCrumbs);
  system.runInterval(dropCrumbs, 2);
  system.runInterval(() => sweepCrumbs(expired), 200);
  system.runInterval(saveCrumbs, 600);
}

function clearCrumbsOf(name) {
  for (const c of crumbs) if (c[5] === name) c[5] = "*"; // marked: the next sweeps remove them
  sweepCrumbs((c) => c[5] === "*");
}

// --- plots -------------------------------------------------------------------------

// Lots along the street. The first time a player shows up, they get the next free lot; after that its
// blocks are theirs: anyone can walk through, but only the owner and the admins can break or place
// there. Free lots wait for the next newcomer. Everywhere outside the lots (the streets, the parks, the
// houses) belongs to the admins: others can walk, open doors and use things there, but not build,
// unless the dashboard has opened the common areas to everyone (saved in the world, off at first).
const plots = [...(CONFIG.plots || [])];
const admins = new Set(CONFIG.admins || []);
const OWNERS_KEY = "mz_plot_owners";
const GROWN_KEY = "mz_grown_plots";
const COMMON_KEY = "mz_common_build";
let owners = null; // lot index -> owner, saved in the world; read on the first tick
let commonBuild = false;

// When every lot is taken, a newcomer gets a new one, up to grow.max lots in all. They go on past the
// last ones along the street, alternating sides (grow.rows), and are saved in the world after the
// blueprints' lots, so their numbers never change. Each is protected at once and built as soon as its
// ground is loaded: the street continued across it, its border, a mailbox and two streetlights.
const grow = CONFIG.grow;
const fixed = plots.length;

function loadOwners() {
  commonBuild = world.getDynamicProperty(COMMON_KEY) === true;
  try {
    owners = JSON.parse(world.getDynamicProperty(OWNERS_KEY) || "{}");
  } catch {
    owners = {};
  }
  try {
    plots.push(...JSON.parse(world.getDynamicProperty(GROWN_KEY) || "[]"));
  } catch {}
}

const saveGrown = () => world.setDynamicProperty(GROWN_KEY, JSON.stringify(plots.slice(fixed).map(({ loading, ...p }) => p)));

function addLot() {
  if (!grow || plots.length >= grow.max) return -1;
  const k = plots.length - fixed;
  const row = grow.rows[k % grow.rows.length];
  const x2 = grow.east - grow.width * Math.floor(k / grow.rows.length);
  const x1 = x2 - grow.width + 1;
  const label = grow.colors[k % grow.colors.length];
  const mx = x2 - 8;
  plots.push({ area: [x1, row.z[0], x2, row.z[1]], label, sign: [mx, grow.y + 3, row.curb], row: k % grow.rows.length, built: false });
  saveGrown();
  return plots.length - 1;
}

// Every chunk a new lot's build touches: the lot, its curb and the street strips across its width.
function lotChunks(plot) {
  const [x1, z1, x2, z2] = plot.area;
  const zs = [z1, z2, ...grow.street.flatMap(([a, b]) => [a, b])];
  const lo = Math.min(...zs), hi = Math.max(...zs);
  const out = [];
  for (let x = x1; x <= x2 + 15; x += 16) for (let z = lo; z <= hi + 15; z += 16) out.push({ x: Math.min(x, x2), y: grow.y, z: Math.min(z, hi) });
  return { out, lo, hi };
}

function lotCommands(plot) {
  const [x1, z1, x2, z2] = plot.area;
  const y = grow.y;
  const row = grow.rows[plot.row];
  const [mx, , curb] = plot.sign;
  const border = `${plot.label}_concrete`;
  const lamp = (x) => [`fill ${x} ${y + 1} ${curb} ${x} ${y + 4} ${curb} dark_oak_fence`, `setblock ${x} ${y + 5} ${curb} lantern`];
  return [
    ...grow.street.map(([a, b, block]) => `fill ${x1} ${y} ${a} ${x2} ${y} ${b} ${block}`),
    `fill ${x1} ${y} ${z1} ${x2} ${y} ${z1} ${border}`,
    `fill ${x1} ${y} ${z2} ${x2} ${y} ${z2} ${border}`,
    `fill ${x1} ${y} ${z1} ${x1} ${y} ${z2} ${border}`,
    `fill ${x2} ${y} ${z1} ${x2} ${y} ${z2} ${border}`,
    `setblock ${mx} ${y + 1} ${curb} dark_oak_fence`,
    `setblock ${mx} ${y + 2} ${curb} barrel ["facing_direction"=${row.barrel}]`,
    `setblock ${mx} ${y + 3} ${curb} standing_sign ["ground_sign_direction"=${row.sign}]`,
    ...lamp(x1 + 12),
    ...lamp(x1 + 36),
  ];
}

// Builds any new lot whose ground is loaded, keeping it loaded meanwhile with a ticking area.
function tickGrown() {
  const overworld = world.getDimension("overworld");
  // A failed command throws; one that fails here (a ticking area that's already there) is harmless.
  const run = (c) => {
    try {
      overworld.runCommand(c);
    } catch {}
  };
  plots.forEach((plot, i) => {
    if (i < fixed || plot.built) return;
    const { out, lo, hi } = lotChunks(plot);
    const [x1, , x2] = plot.area;
    const area = `mz_lot_${i}`;
    if (!plot.loading) {
      run(`tickingarea add ${x1} 0 ${lo} ${x2} 0 ${hi} ${area} true`);
      plot.loading = true;
    }
    try {
      if (!out.every((p) => overworld.getBlock(p))) return;
    } catch {
      return; // not loaded yet
    }
    lotCommands(plot).forEach(run);
    run(`tickingarea remove ${area}`);
    plot.built = true;
    delete plot.loading;
    saveGrown();
    emit("lot_built", { m: plot.label, area: plot.area });
  });
}

// The dashboard switches building in the common areas with `scriptevent mz:common_build on|off`.
function setCommonBuild(on) {
  if (!owners) loadOwners();
  commonBuild = on;
  world.setDynamicProperty(COMMON_KEY, on);
  emit("common_build", { on });
  world.sendMessage(on ? "§aEveryone can build in the common areas now." : "§eOnly the admins can build in the common areas now.");
}

const ownerOf = (i) => plots[i].owner || owners?.[i];

function plotAt(x, z) {
  const i = plots.findIndex(({ area: [x1, z1, x2, z2] }) => x >= x1 && x <= x2 && z >= z1 && z <= z2);
  return i < 0 ? undefined : { i, owner: ownerOf(i), label: plots[i].label };
}

function claim(player) {
  if (admins.has(player.name) || plots.some((_, i) => ownerOf(i) === player.name)) return;
  let i = plots.findIndex((_, i) => !ownerOf(i));
  if (i < 0) i = addLot();
  if (i < 0) return; // every lot is taken and there's no room for more
  owners[i] = player.name;
  world.setDynamicProperty(OWNERS_KEY, JSON.stringify(owners));
  emit("plot", { n: player.name, m: plots[i].label });
  player.sendMessage(`§aWelcome to the neighborhood, ${player.name}! The lot with the ${plots[i].label} border is yours. Only you can build there.`);
}

// Blocks a right-click uses in place, like opening a door, rather than placing something against.
// Sneaking with an item in hand places instead, as it does anywhere.
const USED_IN_PLACE = /door|gate|button|lever|chest|barrel|bed|crafting_table|furnace|smoker|anvil|bell|note_block|jukebox/;
const FACE = { Up: [0, 1, 0], Down: [0, -1, 0], North: [0, 0, -1], South: [0, 0, 1], East: [1, 0, 0], West: [-1, 0, 0] };

// Before-events run where the world can't be changed, so the message waits for the next tick.
function refuse(event, player, text) {
  event.cancel = true;
  system.run(() => player.onScreenDisplay.setActionBar(text));
}

function guard(event, player, ...spots) {
  if (admins.has(player.name)) return;
  for (const { x, z, dimension } of spots) {
    if (dimension && dimension.id !== "minecraft:overworld") continue;
    const plot = plotAt(x, z);
    if (plot?.owner === player.name || (!plot && commonBuild)) continue;
    if (!plot) return refuse(event, player, "§cYou can only build on your own lot.");
    return refuse(event, player, plot.owner ? `§cThis is ${plot.owner}'s lot. Only ${plot.owner} can build here.` : "§cThis lot is waiting for a new neighbor.");
  }
}

const here = new Map(); // player name -> the lot they're standing in

// Each lot's mailbox sign shows who lives there. A sign is only rewritten once its chunk is loaded,
// so this checks every pass and catches up when someone walks by. Waxed so nobody can edit it.
function tickSigns() {
  const overworld = world.getDimension("overworld");
  plots.forEach((plot, i) => {
    if (!plot.sign) return;
    const [x, y, z] = plot.sign;
    let sign;
    try {
      sign = overworld.getBlock({ x, y, z })?.getComponent("minecraft:sign");
    } catch {
      return; // not loaded
    }
    if (!sign) return;
    const owner = ownerOf(i);
    const text = owner ? `§l${owner}` : "§7Waiting for a\nnew neighbor";
    if (sign.getText(SignSide.Front) === text) return;
    sign.setWaxed(false);
    sign.setText(text, SignSide.Front);
    sign.setText(text, SignSide.Back);
    sign.setWaxed(true);
  });
}

function tickPlots() {
  if (!owners) loadOwners();
  for (const p of world.getAllPlayers()) {
    claim(p);
    if (p.dimension.id !== "minecraft:overworld") continue;
    const plot = plotAt(Math.floor(p.location.x), Math.floor(p.location.z));
    const left = here.get(p.name);
    if (plot?.i === left?.i) continue;
    here.set(p.name, plot);
    let text;
    if (plot) {
      if (plot.owner === p.name) text = "§aYour lot: build away!";
      else if (plot.owner) text = `§e${plot.owner}'s lot: look around, but only ${plot.owner} can build`;
      else text = "§7An empty lot, waiting for a new neighbor";
    } else if (left) text = `§7Leaving ${left.owner === p.name ? "your lot" : left.owner ? `${left.owner}'s lot` : "the empty lot"}`;
    if (text) p.onScreenDisplay.setActionBar(text);
  }
  if (grow) tickGrown();
  tickSigns();
}

if (plots.length || grow) {
  world.beforeEvents.playerBreakBlock.subscribe((e) => guard(e, e.player, e.block));
  // Script API 2.x has no before-event for placing, so placing is stopped at the right-click: with
  // anything in hand (a block, a bucket, flint and steel), the clicked block and the one beside the
  // clicked face both have to be somewhere the player may build. Empty hands and doors are fine.
  world.beforeEvents.playerInteractWithBlock.subscribe((e) => {
    if (!e.itemStack || (USED_IN_PLACE.test(e.block.typeId) && !e.player.isSneaking)) return;
    const [dx, , dz] = FACE[e.blockFace] || [0, 0, 0];
    guard(e, e.player, e.block, { x: e.block.x + dx, z: e.block.z + dz, dimension: e.block.dimension });
  });
  system.runInterval(tickPlots, 10);
  system.run(() => {
    if (!owners) loadOwners();
    emit("plots", { n: plots.length, common: commonBuild });
  });
}

// --- roller coaster ---------------------------------------------------------------

// Pressing the station's button sits the rider in an invisible seat that the script carries along the
// track every tick. They start facing down the track and can look anywhere; the seat's turning never
// reaches their screen, so on the curves they turn their head themselves. Moving, jumping, sneaking and
// getting off are switched off until the end. Events along the way run commands as the rider, or send
// a dragon out ahead of them. A rider tagged mid-ride who isn't on the ride any more (the script
// reloaded, or they left and came back) is let go and set down at the exit.
const ride = CONFIG.ride;
const RIDE_TAG = "mz_riding";
const DRAGON_TAG = "mz_ride_dragon";
const SEAT_ID = "mz:coaster_seat";
const SEAT_TAG = "mz_ride_seat";
const LOCKS = ["movement", "dismount", "jump", "sneak"];
const riders = new Map(); // name -> { tick, seat, dragon, dragonFrom, dragonEv }

function frameAt(k) {
  const f = ride.frames;
  const i = Math.min(Math.floor(k), f.length - 1);
  const j = Math.min(i + 1, f.length - 1);
  const u = Math.min(Math.max(k - i, 0), 1);
  return f[i].map((v, n) => v + (f[j][n] - v) * u);
}

const asRider = (player, cmd) => {
  try {
    player.runCommand(cmd);
  } catch {}
};

// Where the seat goes for a keyframe: the rider's eyes are `ride.seatEye` above it. A seated rider's
// look is held around the opposite way from the seat's own yaw, so the seat faces backwards.
const seatAt = (f) => ({ x: f[0], y: f[1] - ride.seatEye, z: f[2] });
const seatFacing = (f) => ({ x: 0, y: f[3] + 180 });

// Put the rider in their seat, making one if it's gone.
function seat(player, r) {
  if (r.seat && !r.seat.isValid) r.seat = undefined;
  if (!r.seat) {
    const f = frameAt(r.tick / ride.key);
    r.seat = player.dimension.spawnEntity(SEAT_ID, seatAt(f));
    r.seat.setRotation(seatFacing(f));
    r.seat.addTag(SEAT_TAG);
  }
  const rideable = r.seat.getComponent("minecraft:rideable");
  if (rideable && !rideable.getRiders().some((e) => e.name === player.name)) rideable.addRider(player);
}

function startRide(player) {
  if (riders.has(player.name)) return;
  const r = { tick: 0 };
  riders.set(player.name, r);
  player.addTag(RIDE_TAG);
  // Facing down the track as they sit down: the seat only limits where they look from there.
  const f = ride.frames[0];
  player.teleport({ x: f[0], y: f[1] - 1.62, z: f[2] }, { keepVelocity: false, rotation: { x: 0, y: f[3] } });
  seat(player, r);
  for (const lock of LOCKS) asRider(player, `inputpermission set @s ${lock} disabled`);
  asRider(player, `effect @s resistance ${Math.ceil((ride.frames.length * ride.key) / 20) + 5} 255 true`);
  emit("ride", { n: player.name });
}

function dropSeat(r) {
  try {
    r.seat?.remove();
  } catch {}
  r.seat = undefined;
}

function dropDragon(r) {
  try {
    r.dragon?.remove();
  } catch {}
  r.dragon = undefined;
}

function letGo(player) {
  for (const lock of LOCKS) asRider(player, `inputpermission set @s ${lock} enabled`);
  asRider(player, "camerashake stop @s");
  asRider(player, "effect @s clear");
  const [x, y, z] = ride.exit;
  player.teleport({ x: x + 0.5, y, z: z + 0.5 }, { keepVelocity: false });
  player.removeTag(RIDE_TAG);
}

function endRide(player) {
  const r = riders.get(player.name);
  if (r) {
    dropDragon(r);
    dropSeat(r);
  }
  riders.delete(player.name);
  letGo(player);
  emit("ride_end", { n: player.name });
}

function tickRide() {
  const players = world.getAllPlayers();
  for (const player of players) {
    const r = riders.get(player.name);
    if (!r) {
      if (player.hasTag(RIDE_TAG)) letGo(player);
      continue;
    }
    r.tick += 1;
    const k = r.tick / ride.key;
    if (k >= ride.frames.length - 1) {
      endRide(player);
      continue;
    }
    const f = frameAt(k);
    try {
      seat(player, r);
      r.seat.teleport(seatAt(f), { keepVelocity: false, rotation: seatFacing(f) });
    } catch {
      r.seat = undefined;
    }
    if (r.tick % ride.key === 0) {
      for (const ev of ride.events) {
        if (ev.t !== k) continue;
        for (const cmd of ev.run || []) asRider(player, cmd);
        if (ev.dragon) {
          dropDragon(r);
          r.dragon = player.dimension.spawnEntity("minecraft:ender_dragon", { x: f[0], y: f[1] + 4, z: f[2] });
          r.dragon.addTag(DRAGON_TAG);
          Object.assign(r, { dragonFrom: r.tick, dragonEv: ev.dragon });
        }
      }
    }
    if (r.dragon) {
      if (k >= r.dragonEv.until) dropDragon(r);
      else {
        // Up the track ahead of the rider and `lead` blocks further on, where they can see it, weaving
        // from side to side.
        const { ahead, lead, swing, up, period } = r.dragonEv;
        const d = frameAt((r.tick + ahead) / ride.key);
        const yaw = (f[3] * Math.PI) / 180;
        const right = swing * Math.sin((2 * Math.PI * (r.tick - r.dragonFrom)) / period);
        const at = {
          x: d[0] - Math.sin(yaw) * lead - Math.cos(yaw) * right,
          y: d[1] + up,
          z: d[2] + Math.cos(yaw) * lead - Math.sin(yaw) * right,
        };
        try {
          r.dragon.teleport(at, { facingLocation: { x: f[0], y: f[1], z: f[2] } });
        } catch {
          r.dragon = undefined;
        }
      }
    }
  }
  // Anyone who left mid-ride: their seat and dragon go too.
  for (const [name, r] of riders) {
    if (players.some((p) => p.name === name)) continue;
    dropDragon(r);
    dropSeat(r);
    riders.delete(name);
  }
}

if (ride) {
  world.afterEvents.buttonPush.subscribe(({ source, block }) => {
    const [x, y, z] = ride.button;
    if (source?.typeId === "minecraft:player" && block.x === x && block.y === y && block.z === z) startRide(source);
  });
  system.runInterval(tickRide, 1);
  // Seats and dragons left over from before a reload.
  system.run(() => {
    const dim = world.getDimension("overworld");
    for (const d of dim.getEntities({ type: "minecraft:ender_dragon", tags: [DRAGON_TAG] })) d.remove();
    for (const d of dim.getEntities({ type: SEAT_ID, tags: [SEAT_TAG] })) d.remove();
  });
}

// --- activity events -------------------------------------------------------------

// Joins and leaves come from the server's own "Player connected" log lines.

world.afterEvents.entityDie.subscribe(
  ({ deadEntity, damageSource }) => {
    emit("death", {
      n: deadEntity.name,
      cause: damageSource.cause,
      by: short(damageSource.damagingEntity?.typeId),
      ...where(deadEntity),
    });
  },
  { entityTypes: ["minecraft:player"] },
);

world.afterEvents.playerPlaceBlock.subscribe(({ player, block }) => {
  emit("place", { n: player.name, b: short(block.typeId), x: block.x, y: block.y, z: block.z });
});

world.afterEvents.playerBreakBlock.subscribe(({ player, block, brokenBlockPermutation }) => {
  emit("break", { n: player.name, b: short(brokenBlockPermutation.type.id), x: block.x, y: block.y, z: block.z });
});

// The maze's functions call `scriptevent mz:<name>` as the player at key moments.
system.afterEvents.scriptEventReceive.subscribe(
  ({ id, sourceEntity, message }) => {
    const name = id.slice(3);
    const player = sourceEntity?.typeId === "minecraft:player" ? sourceEntity : undefined;
    if (name === "finish" && player) return recordFinish(player);
    if (name === "new_maze") {
      emit("new_maze");
      emit("board", { rows: boardRows() });
      return showBoard(true);
    }
    if (name === "clear_crumbs") {
      if (player && CONFIG.crumbs) clearCrumbsOf(player.name);
      return;
    }
    if (name === "common_build") {
      if (plots.length || grow) setCommonBuild(message.trim() === "on");
      return;
    }
    if (name === "show_board") {
      emit("board", { rows: boardRows() });
      return showBoard(true);
    }
    emit(name, { n: player?.name, m: message || undefined, ...(player ? where(player) : {}) });
  },
  { namespaces: ["mz"] },
);

// Where everyone is, every two seconds.
system.runInterval(() => {
  const players = world.getAllPlayers();
  if (!players.length) return;
  emit("pos", {
    p: players.map((p) => ({
      n: p.name,
      ...where(p),
      m: p.getGameMode(),
      r: Math.round(p.getRotation().y),
      h: Math.round(p.getComponent("minecraft:health")?.currentValue ?? 0),
      t: p.getTags().filter((t) => t.startsWith("mz_")),
    })),
  });
}, 40);

system.runInterval(() => showBoard(), 20);
if (CONFIG.objective) system.run(() => emit("board", { rows: boardRows() }));
