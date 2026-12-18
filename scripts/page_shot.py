"""Look at a page in headless Chrome at any viewport width: screenshots, and JavaScript run in the page.

It needs Google Chrome and the ``websockets`` package.

USAGE:
    python scripts/page_shot.py URL OUT.png [--width 390] [--height 844] [--full] [--wait 2.5] [--scale 2] [--light]
                   [--js "expression"]...

Every ``--js`` is evaluated in the page after it has loaded (awaited when it is a promise), its value is
printed, and the page is given ``--wait`` seconds again before the screenshot. ``--full`` captures the
whole page, not only the viewport.
"""

import argparse
import base64
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from websockets.sync.client import connect

CHROME = (os.getenv("CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
          or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")

parser = argparse.ArgumentParser()
parser.add_argument("url")
parser.add_argument("out")
parser.add_argument("--width", type=int, default=1300)
parser.add_argument("--height", type=int, default=900)
parser.add_argument("--scale", type=float, default=1)
parser.add_argument("--full", action="store_true")
parser.add_argument("--wait", type=float, default=2.5)
parser.add_argument("--light", action="store_true")
parser.add_argument("--js", action="append", default=[])
parser.add_argument("--port", type=int, default=0, help="Chrome debugging port (default: choose a free port)")
args = parser.parse_args()

if not shutil.which(CHROME):
    parser.error("Install Chrome or Chromium, or set CHROME to its executable.")
profile = tempfile.TemporaryDirectory(prefix="shot-chrome-", ignore_cleanup_errors=True)
chrome = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
                           f"--remote-debugging-port={args.port}", f"--user-data-dir={profile.name}", "about:blank"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    port = args.port
    for _ in range(50):
        try:
            if not port:
                port = int((Path(profile.name) / "DevToolsActivePort").read_text().splitlines()[0])
            targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=1))
            page = next(target for target in targets if target["type"] == "page")
            break
        except Exception:
            time.sleep(0.2)
    else:
        raise SystemExit("Chrome did not start")
    with connect(page["webSocketDebuggerUrl"], max_size=None) as socket:
        ids = iter(range(1, 10_000))

        def send(method, **params):
            number = next(ids)
            socket.send(json.dumps({"id": number, "method": method, "params": params}))
            while True:
                answer = json.loads(socket.recv())
                if answer.get("id") == number:
                    if "error" in answer:
                        raise SystemExit(f"{method}: {answer['error']}")
                    return answer.get("result", {})

        send("Emulation.setDeviceMetricsOverride", width=args.width, height=args.height,
             deviceScaleFactor=args.scale, mobile=args.width < 600)
        send("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme",
                                                       "value": "light" if args.light else "dark"}])
        send("Page.enable")
        send("Page.navigate", url=args.url)
        time.sleep(args.wait)
        errors = []
        for expression in args.js:
            result = send("Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True)
            value = result.get("result", {})
            print("js:", value.get("value", value.get("description", value)))
            if "exceptionDetails" in result:
                info = result["exceptionDetails"]
                errors.append(info.get("exception", {}).get("description") or info["text"])
                break
            time.sleep(args.wait)
        overflow = send("Runtime.evaluate", returnByValue=True, expression=(
            "JSON.stringify({scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth,"
            " height: document.documentElement.scrollHeight})"))["result"]["value"]
        print("page:", overflow)
        params = {"format": "png"}
        if args.full:
            height = min(json.loads(overflow)["height"], 6000)
            params["clip"] = {"x": 0, "y": 0, "width": args.width, "height": height, "scale": 1}
            params["captureBeyondViewport"] = True
        data = send("Page.captureScreenshot", **params)["data"]
        with open(args.out, "wb") as out:
            out.write(base64.b64decode(data))
        print("saved", args.out)
        if errors:
            raise SystemExit(f"JavaScript failed: {errors[0]}")
finally:
    chrome.terminate()
    try:
        chrome.wait(timeout=5)
    except subprocess.TimeoutExpired:
        chrome.kill()
        chrome.wait()
    profile.cleanup()
