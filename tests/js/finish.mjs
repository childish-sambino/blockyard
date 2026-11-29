// Usage: node finish.mjs <main.js> -- loads the maze script, finishes a run, prints what happened as JSON.
import { pathToFileURL } from "node:url";
import { fake } from "@minecraft/server";

const lines = [];
console.warn = (line) => lines.push(line);
const { Objective, objectives, handlers } = fake;
const config = JSON.parse(process.env.MZ_CONFIG);
objectives[config.objective] = new Objective();
objectives.mz_secs = new Objective();
// A returning player already on the board, and a first-time finisher who isn't.
objectives[config.objective].setScore("Old Hand", 700);
objectives.mz_secs.setScore("Newcomer", 848);

await import(pathToFileURL(process.argv[2]).href);
const player = { typeId: "minecraft:player", name: "Newcomer", location: { x: 0, y: 0, z: 0 }, dimension: { id: "minecraft:overworld" } };
let error = null;
try {
  handlers.scriptEvent({ id: "mz:finish", sourceEntity: player, message: "" });
} catch (e) {
  error = String(e);
}
const events = lines.filter((l) => l.startsWith("MZ ")).map((l) => JSON.parse(l.slice(3)));
console.log(JSON.stringify({ error, events, board: Object.fromEntries(objectives[config.objective].scores) }));
