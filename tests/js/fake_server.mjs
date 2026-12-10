// A stand-in for @minecraft/server, enough to load main.js and drive its script events in Node.
// Like the real one, a scoreboard objective throws when asked for a name it has never seen.
const handlers = {};
const intervals = [];
const sub = (name) => ({ subscribe: (fn) => { handlers[name] = fn; } });

class Objective {
  constructor() { this.scores = new Map(); }
  key(who) { return typeof who === "string" ? who : who.name; }
  getScore(who) {
    const k = this.key(who);
    if (!this.scores.has(k)) throw new Error(`Failed to resolve identity for '${k}'.`);
    return this.scores.get(k);
  }
  setScore(who, value) { this.scores.set(this.key(who), value); }
  getScores() { return [...this.scores].map(([name, score]) => ({ participant: { displayName: name }, score })); }
}

const objectives = {};
export const world = {
  scoreboard: { getObjective: (id) => objectives[id], objectives },
  afterEvents: { entityDie: sub("entityDie"), playerPlaceBlock: sub("place"), playerBreakBlock: sub("break"), buttonPush: sub("buttonPush") },
  beforeEvents: { playerBreakBlock: sub("beforeBreak"), playerInteractWithBlock: sub("beforeInteract") },  // 2.x has no playerPlaceBlock before-event
  players: [],
  entities: [],
  getAllPlayers: () => world.players,
  messages: [],
  sendMessage: (t) => world.messages.push(t),
  getPlayers: ({ tags = [] } = {}) => world.players.filter((p) => tags.every((t) => p.tags.includes(t))),
  blocks: new Map(), // "x,y,z" -> block; a missing key is a chunk that isn't loaded, unless `loaded` is set
  loaded: false,
  commands: [],
  getDimension: () => ({
    getBlock: ({ x, y, z }) => {
      const b = world.blocks.get(`${x},${y},${z}`);
      if (b) return b;
      if (world.loaded) return { typeId: "minecraft:grass_block", getComponent: () => undefined };
      throw new Error("LocationInUnloadedChunkError");
    },
    runCommand: (c) => { world.commands.push(c); return { successCount: 1 }; },
    getEntities: ({ type, tags = [] } = {}) => world.entities.filter((e) => e.typeId === type && tags.every((t) => e.tags.includes(t))),
    spawnEntity: (typeId, location) => {
      const e = {
        typeId, location, nameTag: "", tags: [], removed: false,
        addTag(t) { this.tags.push(t); }, remove() { this.removed = true; this.isValid = false; world.entities = world.entities.filter((x) => x !== this); },
        teleport(l, o) { this.location = l; if (o?.rotation) this.rotation = o.rotation; },
        setRotation(r) { this.rotation = r; }, getRotation() { return this.rotation ?? { x: 0, y: 0 }; },
        isValid: true, riders: [],
        getComponent(id) {
          if (id !== "minecraft:rideable") return undefined;
          return { getRiders: () => e.riders, addRider: (p) => { e.riders.push(p); return true; } };
        },
      };
      world.entities.push(e);
      return e;
    },
  }),
  properties: new Map(),
  getDynamicProperty: (k) => world.properties.get(k),
  setDynamicProperty: (k, v) => world.properties.set(k, v),
};
export const system = {
  afterEvents: { scriptEventReceive: sub("scriptEvent") },
  run: () => 0,
  runInterval: (fn) => { intervals.push(fn); return 0; },
  runTimeout: () => 0,
};
export const SignSide = { Front: "Front", Back: "Back" };
// A sign that, like the real one, refuses new text while it's waxed.
export function fakeSign() {
  const sign = {
    text: { Front: "", Back: "" }, waxed: false,
    getText(side) { return this.text[side]; },
    setText(t, side) { if (this.waxed) throw new Error("sign is waxed"); this.text[side] = t; },
    setWaxed(w) { this.waxed = w; },
  };
  return { typeId: "minecraft:standing_sign", sign, getComponent: (id) => (id === "minecraft:sign" ? sign : undefined) };
}
export const fake = { handlers, intervals, objectives, Objective };
