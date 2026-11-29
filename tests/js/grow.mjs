// Usage: node grow.mjs <main.js> -- newcomers past the last lot get new ones, built once their ground loads.
import { pathToFileURL } from "node:url";
import { world, system, fake } from "@minecraft/server";

console.warn = () => {};
await import(pathToFileURL(process.argv[2]).href);
system.run = (fn) => fn();

const overworld = { id: "minecraft:overworld" };
const player = (name) => ({
  name, tags: [], dimension: overworld, location: { x: 500, y: 0, z: 500 },
  chat: [], sendMessage(t) { this.chat.push(t); },
  onScreenDisplay: { bar: "", setActionBar(t) { this.bar = t; } },
  getGameMode: () => "Creative", getRotation: () => ({ y: 0 }), getComponent: () => undefined, getTags() { return this.tags; },
});
const tick = () => fake.intervals.forEach((fn) => fn());
const attempt = (who, x, z) => {
  const event = { player: who, block: { x, y: 1, z, typeId: "minecraft:grass_block", dimension: overworld }, cancel: false };
  fake.handlers.beforeBreak(event);
  return event.cancel ? who.onScreenDisplay.bar : "allowed";
};
const newcomers = ["A", "B", "C", "D", "E"].map(player);

// Two lots from the blueprints; then up to four in all. Everyone arrives at once, far from the new lots.
world.players = newcomers;
tick();
const result = { welcomes: newcomers.map((k) => k.chat[0] || "") };
result.commandsBeforeLoaded = [...world.commands];
result.thirdsLotGuarded = attempt(newcomers[3], -110, 5);
result.fourthsLotGuarded = attempt(newcomers[2], -110, 55);

// Someone walks out there: the ground loads and both new lots are built, once.
world.loaded = true;
tick();
tick();
result.commands = [...world.commands];

// After a restart the new lots are still theirs, and nobody gets another.
fake.intervals.length = 0;
world.commands.length = 0;
await import(pathToFileURL(process.argv[2]).href + "?restarted");
system.run = (fn) => fn();
tick();
result.afterRestart = { guarded: attempt(newcomers[3], -110, 5), chats: newcomers.map((k) => k.chat.length), commands: [...world.commands] };
console.log(JSON.stringify(result));
