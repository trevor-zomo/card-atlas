"""Repeatable layout checks against the local, hardware-free development server."""

import json
import platform
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TABS = ("home", "scan", "cards", "sets", "tools")

# Wait on the requested view rather than racing a fixed delay. Assertions run on the
# original viewport before page_shot expands it for a full-page image.
READY = """(async () => {
    const id = "view-" + location.hash.slice(1);
    for (let i = 0; i < 150; i++) {
        const active = document.querySelector(".view:not([hidden])");
        if (active?.id === id && document.getElementById("connection-notice")?.hidden) {
            await document.fonts.ready;
            if (active.scrollWidth > active.clientWidth + 1) throw Error(id + " overflows");
            const selected = document.querySelector('#tabs button[aria-selected="true"]');
            if (id !== "view-" + selected?.dataset.tab) throw Error("Unexpected selected tab");
            if (!active.getClientRects().length || !active.innerText.trim()) throw Error(id + " is empty");
            return id;
        }
        await new Promise(resolve => setTimeout(resolve, 100));
    }
    throw Error("Could not load " + id);
})()"""


def _web(port: int, output: Path, *, temporary_demo: Path | None) -> None:
    def capture(name, width, height, tab, *, desk=False):
        label = "desk" if desk else tab
        args = [sys.executable, ROOT / "scripts/page_shot.py", f"http://127.0.0.1:{port}/#{tab}",
                output / f"{name}-{label}.png", "--width", str(width), "--height", str(height),
                "--wait", "0.5", "--check", "--js", READY]
        if name == "phone" and not desk:
            args.append("--full")
        if name == "phone" or (desk and name == "desktop"):
            args.append("--light")
        # Only run interactions on the disposable sample. A --clone may contain real cards.
        if temporary_demo is not None and (desk or (name == "phone" and tab == "cards")):
            script = (ROOT / "tests" / ("browser_desk.js" if desk else "browser_changes.js")).read_text()
            library = json.dumps(str(temporary_demo.resolve()))
            if not desk:
                # Re-import the complete, original sample pair in a new batch.
                # A working crop submitted as a scanner page must stay on hold.
                with tempfile.TemporaryDirectory() as folder:
                    originals = temporary_demo / "originals" / "demo"
                    for page, suffix in ((1, ""), (2, "_b")):
                        source = originals / f"demo-0001_source_{page}.jpg"
                        (Path(folder) / f"repeat{suffix}.jpg").write_bytes(source.read_bytes())
                    args.extend(["--js", f"({script})({library}, {json.dumps(folder)})"])
                    subprocess.run(args, check=True, timeout=75)
                return
            args.extend(["--js", f"({script})({library})"])
        subprocess.run(args, check=True, timeout=75)

    sizes = (("phone", 390, 844), ("desktop", 1366, 900))
    if temporary_demo is not None:
        # Capture the desk at its actual viewport height before the edit tests change the sample.
        for size in (*sizes, ("laptop", 1024, 768), ("compact", 1232, 800), ("landscape", 568, 320)):
            capture(*size, "cards", desk=True)
    for name, width, height in sizes:
        for tab in TABS:
            capture(name, width, height, tab)


def _mac(port: int, output: Path) -> None:
    """Link a test-only entry point to the same kit and views as the Mac app."""
    apple = ROOT / "apple"
    build = ["swift", "build", "--package-path", str(apple), "--target", "CardGradingKit"]
    subprocess.run(build, check=True)
    products = Path(subprocess.check_output([*build, "--show-bin-path"], text=True).strip())
    # Swift Build emits one object. SwiftPM's native builder writes one per source.
    objects = [products / "CardGradingKit.o"]
    if not objects[0].exists():
        objects = sorted((products / "CardGradingKit.build").glob("*.swift.o"))
    if not objects:
        raise SystemExit(f"No CardGradingKit build products in {products}")
    views = apple / "Sources/CardGradingApp"
    with tempfile.TemporaryDirectory(prefix="mac-views-") as scratch:
        executable = Path(scratch) / "render-screens"
        subprocess.run(["swiftc", "-parse-as-library", "-j", "4", "-target", f"{platform.machine()}-apple-macosx14.0",
                        "-I", products, "-I", products / "Modules", *objects, *sorted(views.glob("Views/*.swift")),
                        *sorted(views.glob("macOS/*.swift")), apple / "scripts/render_screens.swift",
                        "-o", executable], check=True)
        subprocess.run([executable, str(port), output], check=True, timeout=120)


def check_screens(server, output: Path, *, mac: bool, temporary_demo: Path | None) -> None:
    """Serve on an OS-assigned loopback port and close even if a check fails."""
    with server:
        output.mkdir(mode=0o700, parents=True, exist_ok=False)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            _web(server.server_port, output, temporary_demo=temporary_demo)
            if mac:
                _mac(server.server_port, output)
        finally:
            server.shutdown()
            thread.join()
    print(f"Checked {len(TABS)} tabs. Screenshots saved in {output.resolve()}")
