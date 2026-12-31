// CardAtlas scripts share one browser scope. Keep their evaluation order and global names.
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { Script } from "node:vm";
import { brotliCompressSync, brotliDecompressSync, constants } from "node:zlib";

export const root = fileURLToPath(new URL("..", import.meta.url));
export const source = join(root, "src/card_grading/app_static");
const sha = data => createHash("sha256").update(data).digest("hex");
const read = path => readFileSync(join(root, path));
const sorted = names => JSON.stringify([...names].sort());
const controlsPath = join(root, "frontend/controls.d.ts");
const projects = ["frontend/tsconfig.json", "frontend/tsconfig.js.json"];

// All static controls in this template have literal, double-quoted ids.
function pageControls(html) {
  const byTag = new Map(), ids = new Set();
  for (const [, tag, id] of html.matchAll(/<([a-z][a-z0-9-]*)\b[^>]*?\s+id="([\w-]+)"/g)) {
    if (ids.has(id)) throw Error("Duplicate control id " + id);
    ids.add(id);
    if (!byTag.has(tag)) byTag.set(tag, []);
    byTag.get(tag).push(id);
  }
  const svg = new Set(["svg", "circle", "g", "line", "path", "polygon", "rect", "stop", "symbol", "text"]);
  const groups = [...byTag.keys()].sort().map(tag => {
    const keys = byTag.get(tag).sort().map(id => JSON.stringify(id)).join(" | ");
    const map = svg.has(tag) ? "SVGElementTagNameMap" : "HTMLElementTagNameMap";
    return "Record<" + keys + ", " + map + "[" + JSON.stringify(tag) + "]>";
  });
  return "// Generated from index.html by bun run build.\ntype PageControls =\n  " + groups.join(" &\n  ") + ";\n";
}

// The strict project sees the public JS contracts. The mixed project sees their
// implementations, including lazily loaded scripts. Check new HTML in isolation
// so development, --check and failed builds never overwrite working declarations.
function typecheck(html, check) {
  const declaration = pageControls(html);
  const current = existsSync(controlsPath) && readFileSync(controlsPath, "utf8") === declaration;
  const dir = current ? null : mkdtempSync(join(tmpdir(), "cardatlas-types-"));
  try {
    for (const project of projects) {
      let config = join(root, project);
      if (dir) {
        writeFileSync(join(dir, "controls.d.ts"), declaration);
        const path = join(dir, "tsconfig.json");
        writeFileSync(path, JSON.stringify({extends:config, files:["controls.d.ts"]}));
        config = path;
      }
      execFileSync(process.execPath, ["check", "--no-script", "-p", config], { cwd:root, stdio:"inherit" });
    }
    if (!current && check) throw Error("Outdated frontend/controls.d.ts. Run bun run build.");
    return current ? null : declaration;
  } finally {
    if (dir) rmSync(dir, {recursive:true, force:true});
  }
}

function inputs() {
  const hash = createHash("sha256");
  function include(path) {
    const data = read(path);
    hash.update(path + "\0" + sha(data) + "\n");
    return data.toString("utf8");
  }
  include("frontend/build.mjs");
  const { scripts, styles, features, workers } = JSON.parse(include("frontend/entries.json"));
  for (const project of projects) include(project);
  include("frontend/browser.d.ts");
  include("frontend/selectors.d.ts");
  include("src/card_grading/app_static/index.html");
  const js = readdirSync(join(source, "js")).filter(name => /\.(?:js|ts)$/.test(name));
  const css = readdirSync(source).filter(name => name.endsWith(".css"));
  const main = [...scripts, ...Object.values(features).flat()];
  const standalone = Object.values(workers).flat().filter(name => !main.includes(name));
  if (!js.length || !css.length || sorted(js) !== sorted([...main, ...standalone]) || sorted(css) !== sorted(styles)) {
    throw Error("List every script and stylesheet exactly once in frontend/entries.json.");
  }
  const sources = new Map([...main, ...standalone].map(name => [name, include("src/card_grading/app_static/js/" + name)]));
  const joinScripts = names => names.map(name => sources.get(name)).join("\n;\n");
  const chunks = Object.entries({...features, ...workers}).map(([name, parts]) => {
    if (!/^[a-z][a-z-]*$/.test(name) || name === "app" || (name in workers && name in features))
      throw Error("Invalid or repeated feature name.");
    return { name, script:joinScripts(parts), worker:name in workers };
  });
  const style = styles.map(name => include("src/card_grading/app_static/" + name)).join("\n");
  return { script:joinScripts(scripts), chunks, style, digest: hash.digest("hex") };
}

// The Node harness in CI can reject a stale build without installing a second runtime.
export function checkSources() {
  const manifest = JSON.parse(readFileSync(join(source, "compiled/manifest.json"), "utf8"));
  if (read("frontend/controls.d.ts").toString("utf8") !== pageControls(template()))
    throw Error("Outdated frontend/controls.d.ts. Run bun run build.");
  if (inputs().digest !== manifest.source) throw Error("Outdated frontend. Run bun run build and commit the outputs.");
}

export function template() {
  const html = readFileSync(join(source, "index.html"), "utf8");
  for (const token of ["/static/app.js", "/static/app.css", "</body>"]) {
    if (html.split(token).length !== 2) throw Error("Expected exactly one " + token + " in index.html.");
  }
  return html;
}

function bun(args, cwd) {
  return execFileSync(process.execPath, args, { cwd, maxBuffer: 8 * 1024 * 1024, stdio: ["ignore", "pipe", "inherit"] });
}

function compile({ script, chunks, style }) {
  const dir = mkdtempSync(join(tmpdir(), "cardatlas-build-"));
  try {
    const outputs = {}, urls = {};
    function javascript(name, text, worker = false) {
      writeFileSync(join(dir, name + ".ts"), text);
      // Workers have no shared globals. Tree-shake them independently. Classic
      // script entries keep the shared browser names used by event handlers.
      const options = worker ? ["--tree-shaking=true"] : ["--no-bundle", "--tree-shaking=false"];
      const bytes = bun(["build", name + ".ts", "--target=browser", "--minify", ...options], dir);
      new Script(bytes.toString(), { filename:name + ".js" });
      outputs[name + ".js"] = bytes;
      return "/static/" + name + "." + sha(bytes).slice(0,16) + ".js";
    }
    for (const chunk of chunks) {
      const registration = chunk.worker ? "" : "\n;featureLoaded(" + JSON.stringify(chunk.name) + ");";
      urls[chunk.name] = javascript(chunk.name, chunk.script + registration, chunk.worker);
    }
    javascript("app", "const featureFiles = Object.freeze(" + JSON.stringify(urls) + ");\n" + script);
    writeFileSync(join(dir, "app.css"), style);
    outputs["app.css"] = bun(["build", "app.css", "--target=browser", "--minify", "--css-target=esnext"], dir);
    return outputs;
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

export function build(directory = source, check = false) {
  if (!Bun.version.startsWith("1.5.")) throw Error("Use Bun 1.5 to build the CardAtlas web app.");
  let html = template();
  const files = inputs();
  const controls = typecheck(html, check);
  const outputs = compile(files);
  const manifest = { source: files.digest, assets: {}, brotli: {} };
  const pending = new Map();
  function pack(name, bytes) {
    const compressed = brotliCompressSync(bytes, {params:{[constants.BROTLI_PARAM_QUALITY]: 11}});
    if (!brotliDecompressSync(compressed).equals(bytes)) throw Error("Invalid Brotli output for " + name);
    manifest.brotli[name] = sha(compressed);
    pending.set(name + ".br", compressed);
    return compressed.length;
  }
  for (const [name, bytes] of Object.entries(outputs)) {
    manifest.assets[name] = sha(bytes);
    const packed = Buffer.from(Bun.gzipSync(bytes, { level: 6, mtime: 0 }));
    pending.set(name + ".gz", packed);
    if (name.startsWith("app.")) {
      html = html.replace("/static/" + name, "/static/app." + sha(bytes).slice(0,16) + "." + name.split(".")[1]);
    }
    console.log(name, bytes.length, "bytes", packed.length, "gzip", pack(name, bytes), "br");
  }
  manifest.page = sha(html);
  console.log("index.html", pack("index.html", Buffer.from(html)), "br");
  // Publish the manifest last. A type or compiler error leaves the last usable build alone.
  pending.set("manifest.json", Buffer.from(JSON.stringify(manifest, null, 2) + "\n"));
  const output = join(directory, "compiled");
  if (!check) mkdirSync(output, { recursive: true });
  if (controls && directory === source && !check) writeFileSync(controlsPath, controls);
  for (const [name, bytes] of pending) {
    const dest = join(output, name);
    if (existsSync(dest) && bytes.equals(readFileSync(dest))) continue;
    if (check) throw Error(`Outdated ${name}. Run bun run build and commit the compiled assets.`);
    const temp = dest + "." + process.pid + ".tmp";
    writeFileSync(temp, bytes);
    renameSync(temp, dest);
  }
  return manifest.assets;
}

if (import.meta.main) {
  if (process.argv.includes("--types")) typecheck(template(), false);
  else build(source, process.argv.includes("--check"));
}
