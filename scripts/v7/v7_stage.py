"""Copy only accepted card directories to an unsealed v7 staging tree.

Start with a separate copy or copy-on-write clone of the parent cards tree.
Never rename or modify files inside an installed dataset.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from v6_validate import check, rows

FOLDERS = {
    "adjusted": "bounds",
    "contours": "contours",
    "catalog_retry": "rerun",
    "lines": "lines",
    "stock": "stock",
    "supplement": "extra",
}


def stage(work, manifest, local=False, workers=8):
    dest = work / "staging"
    base = dest / "cards"
    check(
        base.is_dir() and not base.is_symlink() and not dest.is_symlink() and not (dest / "SHA256SUMS").exists(), dest
    )
    check(not json.loads((manifest.parent / "distribution.json").read_text())["partial"], "partial metadata")
    items = {}
    for r in rows(manifest):
        i = r["id"]
        check(re.fullmatch(r"[A-Za-z0-9_.-]+", i) and i.startswith(r["source"] + "_") and i not in items, i)
        shard = hashlib.sha256(i.encode()).hexdigest()[:2]
        check(r["paths"]["front"] == f"cards/{shard}/{i}/front.jpg", i)
        name = r["origin"]
        if name == "new_catalog" and r.get("recovery_reason"):
            name = "catalog_retry"
        if r.get("refit"):
            name = "adjusted"
        items[i] = (shard, name)
    check(len(items) > 55000, "unexpectedly small release")
    held = work / "outside_release"
    held.mkdir(mode=0o700, exist_ok=True)
    removed = 0
    for shard in base.iterdir():
        check(not shard.is_symlink() and re.fullmatch("[0-9a-f]{2}", shard.name), shard)
        for path in shard.iterdir():
            check(not path.is_symlink() and path.is_dir(), path)
            if path.name not in items:
                check(not (held / path.name).exists(), path)
                os.rename(path, held / path.name)
                removed += 1

    def copy(i):
        shard, name = items[i]
        rel = Path("cards") / shard / i
        target = dest / rel
        if target.is_dir():
            return 0
        check(name != "v6", f"missing parent {i}")
        if local:
            source = work / FOLDERS.get(name, "") / "rendered" / rel
        else:
            source = work / ("adjusted" if name == "adjusted" else "rendered") / rel
            if not source.is_dir():
                source = work / ("other_adjusted" if name == "adjusted" else "other") / rel
        check(source.is_dir() and not source.is_symlink(), source)
        temp = held / ("adding_" + i)
        shutil.copytree(source, temp, copy_function=shutil.copyfile)
        target.parent.mkdir(exist_ok=True)
        os.rename(temp, target)
        return 1

    with ThreadPoolExecutor(workers) as pool:
        count = sum(pool.map(copy, items))
    print(json.dumps(dict(records=len(items), moved_out=removed, added=count)))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("work", type=Path)
    p.add_argument("manifest", type=Path)
    p.add_argument("--local", action="store_true")
    p.add_argument("--workers", type=int, default=8)
    a = p.parse_args()
    stage(a.work, a.manifest, a.local, a.workers)
