// Usage: node board.mjs <main.js> -- the plaza board's text with someone in the maze, then with nobody.
import { pathToFileURL } from "node:url";
import { world, fake } from "@minecraft/server";

console.warn = () => {};
const config = JSON.parse(process.env.MZ_CONFIG);
fake.objectives[config.objective] = new fake.Objective();
fake.objectives[config.objective].setScore("Old Hand", 700);
await import(pathToFileURL(process.argv[2]).href);

const at = { x: config.board.x, y: config.board.y, z: config.board.z };
const visitor = { name: "Visitor", tags: [], location: at, dimension: { id: "minecraft:overworld" } };
const racer = { name: "Racer", tags: ["mz_in", "mz_run"], location: at, dimension: { id: "minecraft:overworld" } };
const show = () => fake.handlers.scriptEvent({ id: "mz:show_board", sourceEntity: undefined, message: "" });
const text = () => world.entities.find((e) => e.typeId === "mz:floating_text")?.nameTag;

world.players = [visitor, racer];
show();
const during = text();
world.players = [visitor];
show();
console.log(JSON.stringify({ during, after: text() }));
