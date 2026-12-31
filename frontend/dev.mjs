// Build in a private directory so a development session never changes release artifacts.
import { createHash } from "node:crypto";
import { existsSync, mkdtempSync, readFileSync, renameSync, rmSync, watch, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { build, root, source, template } from "./build.mjs";

const args = process.argv.slice(2);
const port = args.length ? Number(args[1]) : 8770;
if (args.length && (args.length !== 2 || args[0] !== "--port" || !Number.isInteger(port) || port < 1024 || port > 65535)) {
  throw Error("Usage: bun run dev [--port 8770]");
}
const local = join(root, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
const python = process.env.PYTHON || (existsSync(local) ? local : "python3");
const work = mkdtempSync(join(tmpdir(), "cardatlas-dev-"));
let generation = 0;

function publish() {
  const dir = join(work, String(generation + 1));
  const html = template();
  const icon = readFileSync(join(source, "cards.svg"));
  const reload = readFileSync(join(import.meta.dir, "reload.js"), "utf8");
  const assets = build(dir);
  const revision = createHash("sha256").update(html).update(icon).update(reload).update(assets["app.js"]).digest("hex");
  const script = '<script data-revision="' + revision + '">' + reload + '</script>';
  writeFileSync(join(dir, "index.html"), html.replace("</body>", () => script + "\n</body>"));
  writeFileSync(join(dir, "cards.svg"), icon);
  // A request can only see a complete build. Keep the previous one for requests in flight.
  writeFileSync(join(work, "next"), String(generation + 1));
  renameSync(join(work, "next"), join(work, "current"));
  generation++;
  if (generation > 2) rmSync(join(work, String(generation - 2)), { recursive: true, force: true });
  console.log("Ready at http://127.0.0.1:" + port + " (demo cards)");
}

let timer;
function changed(filename, pattern) {
  if (filename && !pattern.test(filename)) return;
  clearTimeout(timer);
  timer = setTimeout(() => {
    try {
      publish();
    } catch (error) {
      console.error("Keeping the previous build.", error.message);
    }
  }, 100);
}

const watchers = [];
try {
  watchers.push(watch(source, (_, name) => changed(name, /^(index\.html|cards\.svg|.*\.css)$/)));
  watchers.push(watch(join(source, "js"), (_, name) => changed(name, /\.(js|ts)$/)));
  watchers.push(watch(import.meta.dir, (_, name) => changed(name, /^(entries\.json|tsconfig(\.js)?\.json|.*\.d\.ts|reload\.js)$/)));
  publish();
  const child = Bun.spawn([python, "scripts/pretend_server.py", "--demo", "--auto", "off",
    "--port", String(port), "--web-dev", work], { cwd: root, stdout: "inherit", stderr: "inherit" });
  const stop = () => child.kill("SIGINT");
  process.once("SIGTERM", stop);
  process.once("SIGINT", stop);
  process.exitCode = await child.exited;
} finally {
  clearTimeout(timer);
  for (const watcher of watchers) watcher.close();
  rmSync(work, { recursive: true, force: true });
}
