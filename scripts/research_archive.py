"""Inventory the original Collector Crypt files in place. No network access or app exports.

Run on the source with 'inventory' or 'send'. Pipe send over SSH into 'receive' on a
different host. Receiver writes only approved, named files in a new private directory.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

CATALOG = "datasets/collector_crypt/sports_catalog.jsonl"
PHOTO = re.compile(r"build/(v6|v7)/cc_originals/([A-Za-z0-9_-]+)_(front|back)\.jpg")
BLOCK = 1024 * 1024


def check(condition, message):
    if not condition:
        raise ValueError(message)


def paths(root):
    yield CATALOG
    for version in ("v6", "v7"):
        folder = root / "build" / version / "cc_originals"
        check(folder.resolve() == folder and folder.is_dir(), "Expected original image directory")
        for path in sorted(folder.iterdir()):
            name = path.relative_to(root).as_posix()
            check(PHOTO.fullmatch(name), "Unexpected file in original image directory")
            yield name


def transfer(source, size, dest=None):
    digest = hashlib.sha256()
    while size:
        chunk = source.read(min(size, BLOCK))
        check(chunk, "Truncated input")
        digest.update(chunk)
        if dest is not None:
            dest.write(chunk)
        size -= len(chunk)
    return digest.hexdigest()


def inventory(root):
    root = root.resolve()
    records = {}
    schema = {}
    photos = Counter()
    files = {}
    for name in paths(root):
        p = root / name
        check(p.resolve() == p and p.is_file(), "Expected a regular original")
        stat = p.stat()
        check(stat.st_size > 0, "Empty original")
        with p.open("rb") as src:
            digest = transfer(src, stat.st_size)
            check(not src.read(1), "File changed during inventory")
        files[name] = {"sha256": digest, "bytes": stat.st_size}
        if name == CATALOG:
            with p.open() as src:
                for line in src:
                    row = json.loads(line)
                    check(isinstance(row, dict) and row.get("id") and row.get("type"), "Invalid catalog entry")
                    check(row["id"] not in records, "Repeated catalog ID")
                    records[row["id"]] = row["type"]
                    for k, v in row.items():
                        schema.setdefault(k, set()).add(type(v).__name__)
        else:
            m = PHOTO.fullmatch(name)
            check(records.get(m[2]) == "Card", "Image without corresponding card")
            photos[(m[2], m[3])] += 1
    check(photos and max(photos.values()) == 1, "Missing archive or repeated face")
    sides = Counter(k[0] for k in photos)
    return {
        "format": 1, "source": "collector_crypt", "acquired_at": None,
        "inventoried_at": datetime.now(timezone.utc).isoformat(),
        "catalog_mtime_ns": (root / CATALOG).stat().st_mtime_ns,
        "summary": {"types": dict(Counter(records.values())), "pairs": sum(n == 2 for n in sides.values()),
                    "singles": sum(n == 1 for n in sides.values()), "photos": len(photos),
                    "total_bytes": sum(f["bytes"] for f in files.values())},
        "schema": {k: sorted(v) for k, v in schema.items()}, "files": files,
    }


def private_dir(path):
    check(path.is_dir() and not path.is_symlink() and path.stat().st_uid == os.geteuid()
          and path.stat().st_mode & 0o077 == 0, "Use an owner-only directory (0700)")


def write_manifest(out, data):
    private_dir(out)
    for name, obj in [("manifest.json", data), ("schema.json", data["schema"])]:
        with (out / name).open("x") as f:
            json.dump(obj, f, indent=2, sort_keys=True)
            f.write("\n")
    with (out / "checksums.sha256").open("x") as f:
        for name, entry in sorted(data["files"].items()):
            f.write(f"{entry['sha256']}  {name}\n")
    with (out / "source_notes.md").open("x") as f:
        f.write("Private source inventory. Acquisition date unknown. File times describe local files. "
                "No authorization for training, publication or further collection is implied.\n")


def verify(root, manifest):
    check(manifest["format"] == 1 and manifest["source"] == "collector_crypt", "Unrecognized inventory")
    current = inventory(root)
    for key in ("files", "summary", "schema"):
        check(manifest[key] == current[key], f"Mismatch in {key}")
    return current["summary"]


def authorize(manifest, grant):
    check(grant.get("source") == "collector_crypt" and grant.get("action") == "restricted_backup"
          and grant.get("catalog_sha256") == manifest["files"][CATALOG]["sha256"]
          and grant.get("covers_original_photos") is True and grant.get("covers_full_catalog") is True
          and isinstance(grant.get("reference"), str) and grant["reference"].strip()
          and (not grant.get("expires") or date.fromisoformat(grant["expires"]) >= date.today()),
          "Need a documented, current grant covering this catalog and original images")


def send(root, manifest, grant, stream):
    authorize(manifest, grant)
    verify(root, manifest)
    stream.write(json.dumps({"manifest": manifest, "grant": grant}, sort_keys=True).encode() + b"\n")
    for name, entry in sorted(manifest["files"].items()):
        with (root / name).open("rb") as f:
            check(transfer(f, entry["bytes"], stream) == entry["sha256"] and not f.read(1), "Changed source")


def receive(out, stream):
    private_dir(out.parent)
    check(not out.exists() and not out.is_symlink(), "Choose a fresh snapshot name")
    header = stream.readline(32 * BLOCK)
    check(header.endswith(b"\n"), "Missing backup header")
    packet = json.loads(header)
    manifest = packet["manifest"]
    authorize(manifest, packet["grant"])
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        stage = Path(tmp) / "snapshot"
        stage.mkdir(mode=0o700)
        for name, entry in sorted(manifest["files"].items()):
            check(name == CATALOG or PHOTO.fullmatch(name), "Unexpected snapshot path")
            path = stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            size = entry["bytes"]
            check(isinstance(size, int) and size > 0, "Invalid file size")
            with path.open("xb") as dst:
                check(transfer(stream, size, dst) == entry["sha256"], "Damaged transmission")
        check(not stream.read(1), "Trailing data")
        write_manifest(stage, manifest)
        (stage / "permission.json").write_text(json.dumps(packet["grant"], indent=2))
        verify(stage, manifest)
        stage.rename(out)


def restore_test(root):
    private_dir(root)
    manifest = json.loads((root / "manifest.json").read_text())
    authorize(manifest, json.loads((root / "permission.json").read_text()))
    verify(root, manifest)
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        dest = Path(tmp)
        for name in manifest["files"]:
            (dest / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / name, dest / name)
        return verify(dest, manifest)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("inventory", "verify", "send", "receive", "restore-test"):
        p = commands.add_parser(action)
        p.add_argument("root", type=Path)
        if action in ("inventory", "verify", "send"):
            p.add_argument("inventory", type=Path)
        if action == "send":
            p.add_argument("grant", type=Path)
    args = parser.parse_args()
    if args.action == "inventory":
        data = inventory(args.root)
        args.inventory.mkdir(mode=0o700, parents=True)
        write_manifest(args.inventory, data)
        print(json.dumps(data["summary"]))
    elif args.action == "receive":
        receive(args.root, sys.stdin.buffer)
    elif args.action == "restore-test":
        print(json.dumps(restore_test(args.root)))
    else:
        manifest = json.loads((args.inventory / "manifest.json").read_text())
        if args.action == "verify":
            print(json.dumps(verify(args.root, manifest)))
        else:
            send(args.root, manifest, json.loads(args.grant.read_text()), sys.stdout.buffer)


if __name__ == "__main__":
    main()
