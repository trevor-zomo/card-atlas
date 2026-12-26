"""Cache original paired photos for existing Collector Crypt records, without changing the archive."""

from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

HOSTS = {
    "d1xpxki1g4htqu.cloudfront.net",
    "dilxwvfkfup17.cloudfront.net",
    "d1htnxwo4o0jhw.cloudfront.net",
    "arweave.net",
    "nft.collectorcrypt.com",
}
CACHE = Path("build/v6/cc_originals")


def download(task):
    cid, side, url = task
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.netloc not in HOSTS or not re.fullmatch(r"[A-Za-z0-9_-]+", cid):
        return [cid, side, "source_not_recognized"]
    path = CACHE / f"{cid}_{side}.jpg"
    if path.is_file():
        return [cid, side, "cached"]
    tmp = path.with_suffix(".part")
    for attempt in range(2):
        try:
            with urllib.request.urlopen(url, timeout=12) as response:
                if response.geturl().split(":")[0] != "https":
                    raise ValueError("insecure redirect")
                data = response.read(32000001)
                size = int(response.headers.get("Content-Length") or 0)
            if len(data) > 32000000:
                raise ValueError("too large")
            if len(data) < size:
                raise ValueError("connection closed early")
            tmp.write_bytes(data)
            with Image.open(tmp) as im:
                im.load()  # verify() does not notice that the end of a JPEG is missing
            tmp.replace(path)
            return [cid, side, "ok"]
        except (OSError, ValueError) as exc:
            tmp.unlink(missing_ok=True)
            if attempt:
                return [cid, side, str(exc)[:90]]
            time.sleep(1)


def main():
    CACHE.mkdir(parents=True, exist_ok=True)
    with open("datasets/collector_crypt/sports_catalog.jsonl") as f:
        catalog = {r["id"]: r for r in map(json.loads, f)}
    tasks = []
    with open("datasets/all_sports_psa/manifest.jsonl") as f:
        for row in map(json.loads, f):
            cid = row["id"]
            meta = catalog[cid]
            if str(meta["gradingID"]) != str(row["psa_cert"]):
                raise ValueError(cid)
            for side in ("front", "back"):
                tasks.append((cid, side, meta[side + "Image"]))
    with ThreadPoolExecutor(6) as pool:
        for result in pool.map(download, tasks):
            print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
