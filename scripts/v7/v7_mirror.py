"""Pull completed, immutable batches from the two image archives. Verify every image locally."""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import re
import subprocess
import time
from pathlib import Path

from v6_remeasure import compute
from v6_sources import read, save


def remote(host, cmd):
    return [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=9",
        "-o",
        "ServerAliveInterval=20",
        "-T",
        "-c",
        "aes128-gcm@openssh.com",
        host,
        "cd ~/card-grading/build/v7 && " + cmd,
    ]


def pull(work, host, section, count):
    base = work / "processed" / (host + "_" + section)
    base.mkdir(parents=True, exist_ok=True)
    while True:
        pending = {i for i in range((count + 95) // 96) if not (base / f"{i:04}.jsonl").exists()}
        if not pending:
            return
        available = (
            subprocess.check_output(remote(host, f"ls processed/{section}/ 2>/dev/null || true")).decode().splitlines()
        )
        ready = sorted(pending.intersection(int(s[:4]) for s in available if re.fullmatch(r"\d{4}\.jsonl", s)))[:6]
        if not ready:
            time.sleep(4)
            continue
        raw = subprocess.check_output(
            remote(host, "cat " + " ".join(f"processed/{section}/{i:04}.jsonl" for i in ready))
        )
        lines = raw.splitlines()
        sizes = [min(count - i * 96, 96) for i in ready]
        if section in ("stock", "lines", "contours", "catalog_retry"):
            raw_counts = subprocess.check_output(
                remote(host, "; ".join(f"wc -l <processed/{section}/{i:04}.jsonl" for i in ready))
            )
            sizes = [int(x) for x in raw_counts.splitlines()]
        if len(sizes) != len(ready) or len(lines) != sum(sizes):
            raise ValueError("short transfer")
        images = [
            "rendered/" + path
            for line in lines
            if not (r := json.loads(line))["reason"]
            for path in r["paths"].values()
        ]
        if not all(re.fullmatch(r"rendered/cards/[a-f0-9]{2}/[a-zA-Z0-9_.-]+/[a-z]+\.jpg", path) for path in images):
            raise ValueError("unsafe archive path")
        if images:
            destination = work
            source = "tar -cf - -T -"
            if section in ("adjusted", "tail"):
                destination = work / "rendered"
                destination.mkdir(parents=True, exist_ok=True)
                images = [p.removeprefix("rendered/") for p in images]
                source = "tar -C adjusted -cf - -T -"
            jobs = work / (host + "_" + section + ".txt")
            jobs.write_text("\n".join(images) + "\n")
            with (
                jobs.open("rb") as fh,
                subprocess.Popen(remote(host, source), stdin=fh, stdout=subprocess.PIPE) as proc,
            ):
                subprocess.run(["tar", "-C", str(destination), "-xf", "-"], stdin=proc.stdout, check=True)
                if proc.wait():
                    raise RuntimeError("transfer failed")
        for k, i in enumerate(ready):
            target = base / f"{i:04}.jsonl"
            tmp = target.with_suffix(".new")
            start = sum(sizes[:k])
            tmp.write_bytes(b"".join(line + b"\n" for line in lines[start : start + sizes[k]]))
            os.replace(tmp, target)
        print(base.name, ready, len(images), len(pending) - len(ready), "remain", flush=True)


def features(work, count, workers):
    with mp.Pool(workers) as pool:
        while True:
            files = sorted((work / "processed").glob("*/*.jsonl"))
            pending = [(f, work / "measured" / f.parent.name / f.name) for f in files]
            if len(pending) > count:
                raise ValueError("extra input")
            missing = [(src, dest) for src, dest in pending if not dest.is_file()]
            if not missing:
                if len(files) == count:
                    return
                time.sleep(2)
            for src, dest in missing:
                batch = [(work / "rendered", r) for r in read(src) if not r["reason"]]
                save(dest, pool.map(compute, batch, chunksize=2))
                print(src.parent.name, src.name, len(batch), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("work", type=Path)
    p.add_argument(
        "section",
        choices=[
            "new_catalog",
            "recovery",
            "supplement",
            "stock",
            "lines",
            "contours",
            "catalog_retry",
            "adjusted",
            "tail",
            "features",
        ],
    )
    p.add_argument("count", type=int)
    p.add_argument("--host", choices=["sparky1", "sparky2"])
    p.add_argument("--workers", type=int, default=10)
    args = p.parse_args()
    if args.section == "features":
        features(args.work, args.count, args.workers)
    elif not args.host:
        p.error("Specify the archive host")
    else:
        pull(args.work, args.host, args.section, args.count)
