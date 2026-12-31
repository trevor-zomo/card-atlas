// Optional Bun 1.5 CLI experiment. No bundled runtime goes into the browser or wheel.
import { deepStrictEqual } from "node:assert";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const [, , input, repeats = "9"] = process.argv;
const count = Number(repeats);
if (!input || !Number.isSafeInteger(count) || count < 1) {
  throw Error("Usage: bun frontend/benchmark-guide.mjs guide.json [repeats]");
}

// Appended to the same classic script as the guide worker. Exercise both a new
// search and subsequent pages of the previous result.
async function run() {
  const start = performance.now();
  const engine = await GuideSearch.parse(Bun.file(process.argv[2]));
  const loaded = performance.now();
  const queries = ["", "topps", "ryan #500", "#130", "1976 football", "john roche", "a", "a", "a", "nobody"];
  const rows = queries.map((query, i) => engine.page({query, selected:null, offset:i === 7 ? 80 : i === 8 ? 160 : 0}));
  const done = performance.now();
  console.log(JSON.stringify({parse:loaded-start, search:done-loaded, rows}));
}

function median(numbers) {
  numbers.sort((a, b) => a-b);
  const middle = Math.floor(numbers.length/2);
  return numbers.length % 2 ? numbers[middle] : (numbers[middle-1] + numbers[middle])/2;
}

const dir = mkdtempSync(join(tmpdir(), "cardatlas-bun-"));
try {
  const source = await Bun.file(join(import.meta.dir, "../src/card_grading/app_static/js/guide-search.ts")).text();
  const script = join(dir, "lookup.ts");
  writeFileSync(script, source + "\n;(" + run.toString() + ")();\n");
  const modes = [["source", script], ["bytecode", join(dir, "bytecode")], ["aot", join(dir, "aot")]];
  const results = {};
  for (const [name, file] of modes) {
    if (name !== "source") {
      execFileSync(process.execPath, ["build", "--compile", "--" + name, "--outfile", file, script], {cwd:dir});
    }
    results[name] = {bytes:statSync(file).size, parse:[], search:[], wall:[]};
  }
  let reference;
  for (let i = 0; i <= count; ++i) {
    for (const [name, file] of modes) {
      const command = name === "source" ? [process.execPath, file] : [file];
      const start = performance.now();
      const raw = execFileSync(command[0], [...command.slice(1), resolve(input)], {cwd:dir, maxBuffer:8*1024*1024});
      const elapsed = performance.now() - start;
      const {rows, parse, search} = JSON.parse(raw.toString());
      if (reference === undefined) reference = rows;
      else deepStrictEqual(rows, reference, "Guide results differed between runs");
      if (!i) continue; // one untimed warm-up per mode
      results[name].parse.push(parse);
      results[name].search.push(search);
      results[name].wall.push(elapsed);
    }
    modes.push(modes.shift());
  }
  for (const entry of Object.values(results)) {
    for (const key of ["parse", "search", "wall"]) entry[key] = Number(median(entry[key]).toFixed(3));
  }
  console.log(JSON.stringify({bun:Bun.version, repeats:count, cards:reference[0].total, median_ms:results}, null, 2));
} finally {
  rmSync(dir, {recursive:true, force:true});
}
