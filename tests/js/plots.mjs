// Usage: node plots.mjs <main.js> -- newcomers claiming lots, then who may build where.
import { pathToFileURL } from "node:url";
import { world, system, fake, fakeSign } from "@minecraft/server";

const emitted = [];
console.warn = (line) => { if (String(line).startsWith("MZ ")) emitted.push(JSON.parse(line.slice(3))); };
await import(pathToFileURL(process.argv[2]).href);
system.run = (fn) => fn();

const overworld = { id: "minecraft:overworld" };
const player = (name, x = 50, z = 50) => ({
  name, tags: [], dimension: overworld, location: { x, y: 0, z },
  chat: [], sendMessage(t) { this.chat.push(t); },
  onScreenDisplay: { bar: "", setActionBar(t) { this.bar = t; } },
  getGameMode: () => "Creative", getRotation: () => ({ y: 0 }), getComponent: () => undefined, getTags() { return this.tags; },
});
const block = (x, z, typeId = "minecraft:grass_block") => ({ x, y: 1, z, typeId, dimension: overworld });
const stone = { typeId: "minecraft:stone" };
const tick = () => fake.intervals.forEach((fn) => fn());
// Three lots from the test's config: x 0..9, 10..19 and 20..29, all z 0..9.
const admin = player("Admin"), first = player("First"), second = player("Second"), third = player("Third");

// The first lot's mailbox is loaded from the start; the second's isn't until later.
const box1 = fakeSign();
world.blocks.set("4,2,11", box1);
const signs = {};

// An admin and two players show up; the players get the first two lots in the order they arrive.
tick();
signs.beforeAnyone = box1.sign.getText("Front");
world.players = [admin, first];
tick();
world.players = [admin, first, second];
tick();
tick();

function attempt(kind, who, at, extra = {}) {
  const event = { player: who, block: at, cancel: false, ...extra };
  fake.handlers[kind](event);
  return event.cancel ? who.onScreenDisplay.bar : "allowed";
}

const result = {
  welcome: first.chat,
  secondWelcome: second.chat,
  adminChat: admin.chat,
  breakOwn: attempt("beforeBreak", first, block(5, 5)),
  breakOthers: attempt("beforeBreak", second, block(5, 5)),
  // Placing stone: on top of a block in the first lot, and against its edge from the second lot.
  placeOthers: attempt("beforeInteract", second, block(9, 9), { blockFace: "Up", itemStack: stone }),
  placeAcrossTheLine: attempt("beforeInteract", second, block(10, 5), { blockFace: "West", itemStack: stone }),
  placeOwn: attempt("beforeInteract", second, block(15, 5), { blockFace: "Up", itemStack: stone }),
  placeEmptyLot: attempt("beforeInteract", second, block(25, 5), { blockFace: "Up", itemStack: stone }),
  placeOpenLand: attempt("beforeInteract", second, block(50, 50), { blockFace: "Up", itemStack: stone }),
  breakOpenLand: attempt("beforeBreak", second, block(50, 50)),
  // Placing from the edge of their own lot out onto the street beside it.
  placeOffTheirLot: attempt("beforeInteract", second, block(15, 9), { blockFace: "South", itemStack: stone }),
  openGateOnOpenLand: attempt("beforeInteract", second, block(50, 50, "minecraft:spruce_fence_gate"), { blockFace: "North", itemStack: stone }),
  adminPlacesOpenLand: attempt("beforeInteract", admin, block(50, 50), { blockFace: "Up", itemStack: stone }),
  openDoorHoldingStone: attempt("beforeInteract", second, block(5, 5, "minecraft:wooden_door"), { blockFace: "North", itemStack: stone }),
  sneakPlaceOnDoor: attempt("beforeInteract", { ...second, isSneaking: true }, block(5, 5, "minecraft:wooden_door"), { blockFace: "North", itemStack: stone }),
  adminBreaks: attempt("beforeBreak", admin, block(5, 5)),
  // Pouring water from the second lot onto the first's edge: the target is the block beside the clicked face.
  pourIntoOthers: attempt("beforeInteract", second, block(10, 5), { blockFace: "West", itemStack: { typeId: "minecraft:water_bucket" } }),
  openDoorInOthers: attempt("beforeInteract", second, block(5, 5), { blockFace: "North", itemStack: undefined }),
};

// The second player walks into the first player's lot and back out.
second.location = { x: 3, y: 0, z: 3 };
tick();
result.entering = second.onScreenDisplay.bar;
second.location = { x: 50, y: 0, z: 50 };
tick();
result.leaving = second.onScreenDisplay.bar;

// Someone walks past the second lot, loading its mailbox, which catches up with its owner.
const box2 = fakeSign();
world.blocks.set("14,2,11", box2);
tick();
Object.assign(signs, { first: box1.sign.text, second: box2.sign.text, waxed: box1.sign.waxed });
result.signs = signs;

// The server restarts (a fresh copy of the script): the claims are still there, nobody is welcomed
// twice, and the third player gets the last lot.
fake.intervals.length = 0;
await import(pathToFileURL(process.argv[2]).href + "?restarted");
system.run = (fn) => fn();
world.players = [first, second, third];
tick();
result.firstChatAfterRestart = first.chat.length;
result.thirdWelcome = third.chat;
result.breakAfterRestart = attempt("beforeBreak", third, block(5, 5));

// The dashboard opens the common areas to everyone: outside the lots anyone builds, and the lots stay
// their owners'. The switch is saved in the world, so it survives a restart, and switching it back closes them.
const scriptEvent = (message) => fake.handlers.scriptEvent({ id: "mz:common_build", message });
const startedClosed = emitted.filter((e) => e.e === "plots").map((e) => e.common);
scriptEvent("on");
result.common = {
  startedClosed,
  placeOpenLand: attempt("beforeInteract", third, block(50, 50), { blockFace: "Up", itemStack: stone }),
  breakOpenLand: attempt("beforeBreak", third, block(50, 50)),
  breakOthersLot: attempt("beforeBreak", third, block(5, 5)),
};
fake.intervals.length = 0;
await import(pathToFileURL(process.argv[2]).href + "?restarted-open");
system.run = (fn) => fn();
tick();
result.common.afterRestart = attempt("beforeBreak", third, block(50, 50));
result.common.reportedOpen = emitted.filter((e) => e.e === "plots").at(-1).common;
scriptEvent("off");
result.common.closed = attempt("beforeBreak", third, block(50, 50));
result.common.events = emitted.filter((e) => e.e === "common_build").map((e) => e.on);
result.common.told = world.messages;
console.log(JSON.stringify(result));
