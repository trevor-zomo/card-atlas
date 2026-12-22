// CardAtlas scripts share one browser scope. Keep their evaluation order and global names.
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { Script } from "node:vm";

export const root = fileURLToPath(new URL("..", import.meta.url));
export const source = join(root, "src/card_grading/app_static");
const sha = data => createHash("sha256").update(data).digest("hex");
const read = path => readFileSync(join(root, path));
const sorted = names => JSON.stringify([...names].sort());

function inputs() {
  const hash = createHash("sha256");
  function include(path) {
    const data = read(path);
    hash.update(path + "\0" + sha(data) + "\n");
    return data.toString("utf8");
  }
  include("frontend/build.mjs");
  const { scripts, styles } = JSON.parse(include("frontend/entries.json"));
  include("frontend/tsconfig.json");
  const js = readdirSync(join(source, "js")).filter(name => /\.(?:js|ts)$/.test(name));
  const css = readdirSync(source).filter(name => name.endsWith(".css"));
  if (!js.length || !css.length || sorted(js) !== sorted(scripts) || sorted(css) !== sorted(styles)) {
    throw Error("List every script and stylesheet exactly once in frontend/entries.json.");
  }
  const script = scripts.map(name => include("src/card_grading/app_static/js/" + name)).join("\n;\n");
  const style = styles.map(name => include("src/card_grading/app_static/" + name)).join("\n");
  return { script, style, digest: hash.digest("hex") };
}

// The Node harness in CI can reject a stale build without installing a second runtime.
export function checkSources() {
  const manifest = JSON.parse(readFileSync(join(source, "compiled/manifest.json"), "utf8"));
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

function compile({ script, style }) {
  const dir = mkdtempSync(join(tmpdir(), "cardatlas-build-"));
  try {
    writeFileSync(join(dir, "app.ts"), script);
    writeFileSync(join(dir, "app.css"), style);
    // A module wrapper would hide functions used by the page's handlers and test harness.
    const js = bun(["build", "app.ts", "--target=browser", "--no-bundle", "--tree-shaking=false",
      "--minify-syntax", "--minify-whitespace"], dir);
    new Script(js.toString(), { filename: "app.js" });
    const css = bun(["build", "app.css", "--target=browser", "--minify", "--css-target=esnext"], dir);
    return { "app.js": js, "app.css": css };
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

export function build(directory = source, check = false) {
  if (!Bun.version.startsWith("1.5.")) throw Error("Use Bun 1.5 to build the CardAtlas web app.");
  template();
  const files = inputs();
  execFileSync(process.execPath, ["check", "--no-script", "-p", "frontend/tsconfig.json"], { cwd: root, stdio: "inherit" });
  const outputs = compile(files);
  const manifest = { source: files.digest, assets: {} };
  const pending = new Map();
  for (const [name, bytes] of Object.entries(outputs)) {
    manifest.assets[name] = sha(bytes);
    const packed = Buffer.from(Bun.gzipSync(bytes, { level: 6, mtime: 0 }));
    pending.set(name + ".gz", packed);
    console.log(`${name}  ${bytes.length} bytes  ${packed.length} gzip`);
  }
  // Publish the manifest last. A type or compiler error leaves the last usable build alone.
  pending.set("manifest.json", Buffer.from(JSON.stringify(manifest, null, 2) + "\n"));
  const output = join(directory, "compiled");
  if (!check) mkdirSync(output, { recursive: true });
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

if (import.meta.main) build(source, process.argv.includes("--check"));
