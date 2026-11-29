// Usage: node ride.mjs <main.js> -- a rider presses the station button, rides to the end and is let go;
// a second rider leaves mid-ride and comes back.
import { pathToFileURL } from "node:url";
import { world, system, fake } from "@minecraft/server";

console.warn = () => {};
await import(pathToFileURL(process.argv[2]).href);
system.run = (fn) => fn();
const config = JSON.parse(process.env.MZ_CONFIG);
const ride = config.ride;

const dim = world.getDimension("overworld");
dim.id = "minecraft:overworld";
const player = (name) => ({
  name, typeId: "minecraft:player", tags: [], dimension: dim, location: { x: 0, y: 0, z: 0 },
  commands: [], cameras: [], cleared: 0, teleports: [],
  addTag(t) { this.tags.push(t); }, removeTag(t) { this.tags = this.tags.filter((x) => x !== t); }, hasTag(t) { return this.tags.includes(t); },
  getTags() { return this.tags; }, runCommand(c) { this.commands.push(c); },
  teleport(l, o) { this.location = l; this.teleports.push([l, o]); if (o?.rotation) this.rotation = { ...o.rotation }; },
  sendMessage() {}, onScreenDisplay: { setActionBar() {} },
  rotation: { x: 10, y: 0 }, getRotation() { return { ...this.rotation }; }, setRotation(r) { this.rotation = r; },
  getGameMode: () => "Survival", getComponent: () => undefined,
});
const make = player;
const seats = () => world.entities.filter((e) => e.typeId === "mz:coaster_seat");
const seatOf = (p) => seats().find((s) => s.riders.includes(p));
// A's seat by tick, from the first press on.
const path = [];
const tick = () => {
  fake.intervals.forEach((fn) => fn());
  const s = seatOf(a);
  path.push(s ? [s.location.x, s.location.y, s.location.z, s.rotation.y] : null);
  // Where the dragon is while it's A's alone (after B has gone).
  const dragons = world.entities.filter((e) => e.typeId === "minecraft:ender_dragon");
  if (s && dragons.length === 1 && world.players.length === 1) dragonView.push([path.length, dragons[0].location]);
};
const dragonView = [];
const press = (who, [x, y, z]) => fake.handlers.buttonPush({ source: who, block: { x, y, z } });

const a = make("A"), b = make("B");
world.players = [a, b];

// A presses some other button: nothing. Then the station's.
press(a, [0, 0, 0]);
const beforeStart = a.tags.length;
press(a, ride.button);
press(a, ride.button); // pressing again mid-ride doesn't restart it
const out = { beforeStart, startTags: [...a.tags], startCommands: [...a.commands], startYaw: a.rotation.y, seatsAtStart: seats().length };

// B starts a little later, then leaves while the dragon is chasing.
tick(); tick();
press(b, ride.button);
const totalTicks = (ride.frames.length - 1) * ride.key;
const dragonAt = ride.events.find((e) => e.dragon).t * ride.key;
let dragonsSeen = 0, bLeftAt = null, dragonsAfterBLeft = null;
for (let t = 3; t <= totalTicks + 2; t++) {
  tick();
  // A rider who somehow gets out of the seat mid-ride is put straight back in.
  if (path.length === 10) seatOf(a).riders = [];
  dragonsSeen = Math.max(dragonsSeen, world.entities.filter((e) => e.typeId === "minecraft:ender_dragon").length);
  if (bLeftAt === null && t === dragonAt + 4) {
    world.players = [a];
    bLeftAt = t;
    tick();
    dragonsAfterBLeft = world.entities.filter((e) => e.typeId === "minecraft:ender_dragon").length;
  }
}
out.dragonsSeen = dragonsSeen;
out.dragonsAfterBLeft = dragonsAfterBLeft;
out.dragonsAtEnd = world.entities.filter((e) => e.typeId === "minecraft:ender_dragon").length;
out.path = path;
out.dragonView = dragonView;
out.seatsAtEnd = seats().length;
out.cameras = a.cameras.length;
out.lastTeleport = a.teleports.at(-1)[0];
out.endTags = [...a.tags];
out.commands = a.commands;
out.ticksRidden = totalTicks;

// B comes back still tagged from the ride they left: they're let go at the exit.
world.players = [a, b];
tick();
out.bAfterReturn = { tags: [...b.tags], at: b.location, commands: b.commands };

// A can ride again.
press(a, ride.button);
out.rideAgain = a.tags.includes("mz_riding");
console.log(JSON.stringify(out));
