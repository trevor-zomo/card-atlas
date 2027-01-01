"""Look at a page in headless Chrome at any viewport width: screenshots, and JavaScript run in the page.

It needs Google Chrome and the ``websockets`` package.

USAGE:
    python scripts/page_shot.py URL OUT.png [--width 390] [--height 844] [--full] [--wait 2.5] [--scale 2] [--light]
                   [--js "expression"]...

Every ``--js`` is evaluated in the page after it has loaded (awaited when it is a promise), its value is
printed, and the page is given ``--wait`` seconds again before the screenshot. ``--full`` captures the
whole page up to 16,000 output pixels high. Use ``--check`` to fail on JavaScript errors or horizontal overflow.
"""

import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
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
parser.add_argument("--check", action="store_true", help="fail on page errors or horizontal overflow")
parser.add_argument("--wait", type=float, default=2.5)
parser.add_argument("--light", action="store_true")
parser.add_argument("--js", action="append", default=[])
parser.add_argument("--port", type=int, default=0, help="Chrome debugging port (default: choose a free port)")
args = parser.parse_args()

if args.width <= 0 or args.height <= 0 or args.scale <= 0:
    parser.error("Width, height and scale must be positive.")
if not shutil.which(CHROME):
    parser.error("Install Chrome or Chromium, or set CHROME to its executable.")
profile = tempfile.TemporaryDirectory(prefix="shot-chrome-", ignore_cleanup_errors=True)
# This disposable test profile never needs the operator's login keychain.
# On a locked Mac even loopback navigation can otherwise wait for a prompt.
platform_args = ["--use-mock-keychain"] if sys.platform == "darwin" else []
chrome = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
                           *platform_args,
                           f"--remote-debugging-port={args.port}", f"--user-data-dir={profile.name}", "about:blank"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    port = args.port
    # A first launch on macOS can take tens of seconds. Stop immediately if Chrome exits.
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if chrome.poll() is not None:
            raise SystemExit(f"Chrome exited during startup (status {chrome.returncode})")
        try:
            if not port:
                port = int((Path(profile.name) / "DevToolsActivePort").read_text().splitlines()[0])
            targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=1))
            page = next(target for target in targets if target["type"] == "page")
            break
        except Exception:
            time.sleep(0.2)
    else:
        raise SystemExit("Chrome did not start within 60 seconds")
    with connect(page["webSocketDebuggerUrl"], max_size=None) as socket:
        ids = iter(range(1, 10_000))
        errors = []

        def send(method, **params):
            number = next(ids)
            socket.send(json.dumps({"id": number, "method": method, "params": params}))
            # Background events can keep arriving after a request stalls.
            limit = 40 if method == "Page.navigate" else 120
            until = time.monotonic() + limit
            while True:
                remaining = until - time.monotonic()
                try:
                    if remaining <= 0:
                        raise TimeoutError
                    answer = json.loads(socket.recv(timeout=remaining))
                except TimeoutError as error:
                    raise SystemExit(f"Chrome did not finish {method} within {limit} seconds") from error
                if args.check and answer.get("method") == "Runtime.exceptionThrown":
                    info = answer["params"]["exceptionDetails"]
                    errors.append(info.get("exception", {}).get("description") or info.get("text", "Page error"))
                if answer.get("id") == number:
                    if "error" in answer:
                        raise SystemExit(f"{method}: {answer['error']}")
                    return answer.get("result", {})

        def viewport(height):
            send("Emulation.setDeviceMetricsOverride", width=args.width, height=height,
                 deviceScaleFactor=args.scale, mobile=args.width < 600)

        viewport(args.height)
        if args.check:
            send("Runtime.enable")
            # A background headless page can change activeElement without dispatching focus or blur.
            send("Emulation.setFocusEmulationEnabled", enabled=True)
        send("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme",
                                                       "value": "light" if args.light else "dark"}])
        send("Page.enable")
        problem = send("Page.navigate", url=args.url).get("errorText")
        if problem:
            raise SystemExit(f"{args.url} did not load: {problem}")
        time.sleep(args.wait)
        status = send("Runtime.evaluate", returnByValue=True, expression=(
            "performance.getEntriesByType('navigation')[0]?.responseStatus"))["result"].get("value") or 0
        if status >= 400:
            raise SystemExit(f"{args.url} answered with HTTP {status}")
        for expression in args.js:
            result = send("Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True)
            value = result.get("result", {})
            print("js:", value.get("value", value.get("description", value)))
            if "exceptionDetails" in result:
                info = result["exceptionDetails"]
                errors.append(info.get("exception", {}).get("description") or info["text"])
                break
            time.sleep(args.wait)
        metrics = send("Runtime.evaluate", returnByValue=True, expression=(
            "({scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth,"
            " height: document.documentElement.scrollHeight})"))["result"]["value"]
        print("page:", json.dumps(metrics))
        if args.check and metrics["scrollWidth"] > metrics["innerWidth"] + 1:
            errors.append(f'Page is {metrics["scrollWidth"]}px wide in a {metrics["innerWidth"]}px viewport')
        params = {"format": "png"}
        if args.full:
            height = min(metrics["height"], int(16_000 / args.scale))
            if height < metrics["height"]:
                print(f'Clipping a {metrics["height"]}px page to {height}px at scale {args.scale}.')
            # A taller viewport moves the fixed tab bar to the bottom of the captured page
            # and lets Chrome load lazy images that were below the original fold.
            viewport(height)
            send("Runtime.evaluate", awaitPromise=True, expression="""(async () => {
                await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                const images = [...document.images].filter(image => image.getClientRects().length);
                await Promise.race([Promise.allSettled(images.map(image => image.decode())),
                                    new Promise(resolve => setTimeout(resolve, 3000))]);
            })()""")
        data = send("Page.captureScreenshot", **params)["data"]
        with open(args.out, "wb") as out:
            out.write(base64.b64decode(data))
        print("saved", args.out)
        if errors:
            raise SystemExit(f"Page check failed: {errors[0]}")
finally:
    chrome.terminate()
    try:
        chrome.wait(timeout=5)
    except subprocess.TimeoutExpired:
        chrome.kill()
        chrome.wait()
    profile.cleanup()
