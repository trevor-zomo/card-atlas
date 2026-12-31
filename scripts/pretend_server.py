"""The card app on a clone of the library, with a pretend scanner, card reader and AI grader.

Nothing real is touched: no scanner is asked or driven, no model server is called, nothing pops up on
the Mac, and the library is a copy. It is for looking at the app's screens in every state of a scan
and of the cards that wait.

USAGE:
    python scripts/pretend_server.py --demo [--state-out state.json]
    python scripts/pretend_server.py --empty
    python scripts/pretend_server.py --demo --check-ui <new-output-folder> [--mac]
    python scripts/pretend_server.py --benchmark [--library ./my_cards]
    python scripts/pretend_server.py --clone /tmp/pretend_cards [--port 8770] [--fresh] [--auto off] [--lan]

The demo and empty library are temporary unless --clone names a folder to keep.
--state-out writes the app response and exits without opening a port. --auto also
applies when a test copy already exists. --fresh only clears a marked test folder.

``--clone`` is made from ``--library`` (./my_cards; on a Mac a clone that takes no space) when it does
not exist, or anew with ``--fresh``. ``--src`` runs the server of another checkout. How the pretend
servers behave is read from ``<clone>/pretend.json`` at every call, so it can be changed while the app runs:

    {"reader": true, "grader": true, "read_seconds": 1.0, "grade_seconds": 0.4,
     "scan_cards": 8, "scan_seconds_per_card": 1.0, "scanner": true}

"reader"/"grader" false: that server "does not answer". "scan_cards": how many cards a press of
Scan feeder feeds (copies of cards of the library), one every "scan_seconds_per_card".
For a deterministic second look, set "replay_card" to a known card ID in the clone. The
stub feeds just that scan at the requested page scale and returns its saved identity.
Resampling a test page cannot recover details that the original scan did not capture.
"""

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

parser = argparse.ArgumentParser()
REPO = Path(__file__).resolve().parent.parent
parser.add_argument("--src", default=str(REPO / "src"), help="the src folder of the checkout whose server is run")
source = parser.add_mutually_exclusive_group()
source.add_argument("--library", type=Path, help="source for a copy (default ./my_cards)")
source.add_argument("--demo", action="store_true", help="use fictional baseball cards")
source.add_argument("--empty", action="store_true", help="start with an empty library")
parser.add_argument("--clone", type=Path, help="where to keep the private test copy")
output = parser.add_mutually_exclusive_group()
output.add_argument("--state-out", type=Path, help="save the initial /api/state and exit")
output.add_argument("--benchmark", action="store_true", help="time state and search on a temporary copy, then exit")
parser.add_argument("--benchmark-edit", action="store_true",
                    help="with --benchmark, also save notes on one card in the disposable copy and verify each delta")
output.add_argument("--check-ui", type=Path, help="check all five tabs, save screenshots in a new folder and exit")
parser.add_argument("--mac", action="store_true", help="include native Mac views with --check-ui")
parser.add_argument("--port", type=int, default=8770)
parser.add_argument("--fresh", action="store_true", help="make the clone anew")
parser.add_argument("--auto", choices=("on", "off"))
parser.add_argument("--lan", action="store_true", help="listen on all interfaces (for a simulator or a phone)")
parser.add_argument("--web-dev", type=Path, help=argparse.SUPPRESS)
args = parser.parse_args()

if args.web_dev and (not args.demo or args.clone or args.lan or args.auto != "off"
                     or args.state_out or args.benchmark or args.check_ui):
    parser.error("Web development requires a temporary local --demo with --auto off.")

if args.benchmark_edit and not args.benchmark:
    parser.error("--benchmark-edit requires --benchmark and its temporary copy.")
if args.benchmark:
    if args.clone or args.fresh or args.lan or args.auto == "on":
        parser.error("The benchmark runs on a temporary copy with automatic jobs off. Use --library for its source.")
    args.auto = "off"
    if not args.library and not args.empty:
        args.demo = True

if not args.clone and not (args.demo or args.empty or args.benchmark):
    parser.error("Choose a --clone destination, --demo, or --empty.")

if args.mac and (not args.check_ui or sys.platform != "darwin"):
    parser.error("--mac requires --check-ui and macOS.")
if args.check_ui:
    if args.lan or args.auto == "on":
        parser.error("The UI check runs locally with automatic jobs off.")
    if args.check_ui.exists():
        parser.error("Choose a new output folder for --check-ui.")
    args.auto = "off"

sys.path.insert(0, args.src)
from PIL import Image  # noqa: E402
from pretend_library import ENDPOINT, prepare  # noqa: E402

from card_grading import app, capture, grader, identify  # noqa: E402

temporary = None if args.clone else tempfile.TemporaryDirectory(prefix="card-demo-")
if temporary:
    # Do not leave large guide files behind for paths that will never be opened again.
    os.environ["CARD_ATLAS_CACHE"] = str(Path(temporary.name) / "cache")
try:
    clone = prepare(args.clone or Path(temporary.name) / ("Sample cards" if args.demo else "First library"),
                    None if args.demo or args.empty else (args.library or REPO / "my_cards"),
                    demo=args.demo, fresh=args.fresh, auto=args.auto)
except ValueError as error:
    parser.error(str(error))
control = clone / "pretend.json"


def pretend() -> dict:
    try:
        return json.loads(control.read_text())
    except (OSError, ValueError):
        return {}


SCANNER = "epsonds:net:pretend"


def list_scanners(*_, **__):
    return ([{"device": SCANNER, "label": "Epson FF-680W (Wi-Fi, pretend)", "preferred": True}]
            if pretend().get("scanner", True) else [])


def scan_pages(folder, resolution=capture.DEFAULT_RESOLUTION, device=None, duplex=True, *_, on_process=None,
               stop_event=None, on_pages=None, **__):
    """Feed copies of cards of the library, one every so often, as the feeder would."""
    how = pretend()
    _, rows = capture.read_catalogue(clone / capture.CATALOGUE_FILE)
    rows = [row for row in rows if row.get("front_file") and row.get("back_file")]
    if how.get("replay_card"):
        rows = [r for r in rows if r["card_id"] == how["replay_card"] and r.get("card_code")]
        if not rows:
            raise capture.CaptureError("Choose an identified two-sided card in the test library.")
    if not how.get("scanner", True):
        raise capture.CaptureError("The pretend scanner is switched off.")
    if not rows:
        raise capture.CaptureError("Add a two-sided photo first, or start the test server with --demo.")
    start = int(time.time()) % max(1, len(rows) - 50)
    pages = []
    for index in range(1 if how.get("replay_card") else int(how.get("scan_cards", 8))):
        row = rows[(start + index * 7) % len(rows)]
        for side in ("front_file", "back_file") if duplex else ("front_file",):
            deadline = time.time() + float(how.get("scan_seconds_per_card", 1.0)) / 2
            while time.time() < deadline:
                if stop_event is not None and stop_event.is_set():
                    raise capture.CaptureError("Scan was stopped")
                time.sleep(0.05)
            with Image.open(clone / row[side]) as card:
                card = card.convert("RGB").rotate(90, expand=True)
                if how.get("replay_card") and row.get("dpi"):
                    ratio = resolution / float(row["dpi"])
                    card = card.resize(tuple(round(axis * ratio) for axis in card.size), Image.Resampling.LANCZOS)
                width, height = round(110 / 25.4 * resolution), round(100 / 25.4 * resolution)
                page = Image.new("RGB", (max(width, card.width + 80), max(height, card.height + 80)), (38, 38, 40))
                page.paste(card, (40, 40))
                path = Path(folder) / f"page_{len(pages) + 1:04d}.tif"
                page.save(path, dpi=(resolution, resolution))
                pages.append(path)
                if on_pages:
                    on_pages(len(pages))
    return pages


def check_reader(url, model=identify.DEFAULT_MODEL, timeout=0.0):
    return (True, f"{url} answers (pretend)") if pretend().get("reader", True) else (
        False, f"{url} does not answer (Connection refused)")


_known = None


def identify_row(row, library, url, model, back_rotation, turn_images=True, likely=None, verified=None, found=None):
    """Read a card as some card of the library that was read before (the same one for the same image)."""
    global _known
    how = pretend()
    time.sleep(float(how.get("read_seconds", 1.0)))
    if not how.get("reader", True):
        return None, False, f"{row['card_id']}: {url} does not answer"
    if not _known:
        _, rows = capture.read_catalogue(clone / capture.CATALOGUE_FILE)
        _known = [other for other in rows if other.get("card_code")]
    if not _known:
        return None, False, "Add an identified example or start the test server with --demo."
    pick = _known[int(hashlib.sha1(row["card_id"].encode()).hexdigest(), 16) % len(_known)]
    if how.get("replay_card") and row.get("rescan_step"):
        pick = next((r for r in _known if r["card_id"] == how["replay_card"]), pick)
    return {column: pick.get(column, "") for column in identify.IDENTITY_COLUMNS}, False, ""


def fetch_health(url=grader.DEFAULT_GRADER_URL, timeout=2.0):
    if not pretend().get("grader", True):
        raise grader.GraderError(f"{url}/health: Connection refused")
    return {"ok": True, "model": "convnext-v2-large-v2", "device": "cuda", "temperature": 2.35, "epoch": 12,
            "best_val_mae": 0.6296}


def grade_card_images(front_path, back_path=None, url=grader.DEFAULT_GRADER_URL, timeout=grader.DEFAULT_TIMEOUT):
    how = pretend()
    time.sleep(float(how.get("grade_seconds", 0.4)))
    if not how.get("grader", True):
        raise grader.GraderError(f"Could not reach AI grader at {url}: Connection refused")
    seed = int(hashlib.sha1(Path(front_path).name.encode()).hexdigest(), 16)
    centre = 4 + seed % 6
    weights = {g: max(0.01, 1.0 - abs(g - centre) * 0.32) ** 2 for g in range(1, 11)}
    total = sum(weights.values())
    probs = {str(g): round(weight / total, 4) for g, weight in weights.items()}
    expected = sum(int(g) * p for g, p in probs.items())
    return {"grade": centre, "expected_grade": round(expected, 3), "probs": probs, "model": "convnext-v2-large-v2"}


def inspect_scanner(*_, **__):
    raise capture.CaptureError("Hardware inspection is unavailable on the pretend server.")


if hasattr(capture, "scanner_guard"):
    # A simulated pass never consumes or invalidates a real scanner review.
    capture.scanner_guard.path = lambda: clone / ".pretend-scanner.lock"
capture.scanner_installed = lambda: pretend().get("scanner", True)
capture.inspect_scanner = inspect_scanner
capture.list_scanners = list_scanners
capture.find_scanner = lambda *_, **__: SCANNER if pretend().get("scanner", True) else None
capture.scan_pages = scan_pages
app.notify = lambda title, text: None
identify.check_reader = check_reader
identify.check_reader_answers = check_reader   # (the pretend reader that is there also answers a question)
identify._identify_row = identify_row
identify.DEFAULT_WORKERS = 1
grader.fetch_health = fetch_health
grader.grade_card_images = grade_card_images

if args.web_dev:
    from card_grading import app_http
    from card_grading.web_assets import web_assets

    def current_assets():
        generation = int((args.web_dev / "current").read_text())
        return web_assets(args.web_dev / str(generation))

    app_http.web_assets = current_assets

try:
    if args.state_out or args.benchmark:
        api = app.CardApp(clone, ENDPOINT, grader_url=ENDPOINT)
        try:
            if args.benchmark:
                from benchmark_library import measure_edit, measure_library, measure_reopen

                report = measure_library(api)
                if args.benchmark_edit:
                    report["edit"] = measure_edit(api)
                reopened = app.CardApp(clone, ENDPOINT, grader_url=ENDPOINT)
                try:
                    measure_reopen(reopened, report)
                finally:
                    reopened.close()
                print(json.dumps(report, indent=2))
            else:
                args.state_out.write_text(json.dumps(api.state(), ensure_ascii=False) + "\n")
        finally:
            api.close()
    elif args.check_ui:
        from app_screens import check_screens

        check_screens(app.make_server(clone, port=0, url=ENDPOINT, grader_url=ENDPOINT), args.check_ui,
                      mac=args.mac, temporary_demo=clone if temporary and args.demo else None)
    else:
        argv = ["--library", str(clone), "--port", str(args.port), "--no_browser", "--url", ENDPOINT,
                "--grader-url", ENDPOINT]
        if args.lan:
            argv.append("--lan")
        print(f"pretend server on port {args.port}, library {clone}, source {args.src}", flush=True)
        app.main(argv)
finally:
    if temporary:
        temporary.cleanup()
