"""Ask Linux to release clean cached pages only for v7 training images. Run on an idle training host."""

import json
import os
from pathlib import Path

root = Path.home() / "card-grading/datasets/all_sports_psa_v7"
cards = (root / "cards").resolve(strict=True)


def free_gib():
    return int(Path("/proc/meminfo").read_text().split("MemFree:")[1].split()[0]) / 1048576


before = free_gib()
print(f"Before {before:.1f} GiB free")
with (root / "train.jsonl").open() as stream:
    for index, line in enumerate(stream):
        if index % 512 == 0 and free_gib() >= 43:
            break
        row = json.loads(line)
        if row["dataset_version"] != "v7" or row["split"] != "train":
            raise ValueError("Expected the v7 training manifest")
        for rel in row["paths"].values():
            file = (root / rel).resolve(strict=True)
            if not file.is_relative_to(cards) or file.suffix.lower() not in {".jpg", ".jpeg"}:
                raise ValueError("Unexpected path")
            with file.open("rb") as fh:
                os.posix_fadvise(fh.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
print(f"After {free_gib():.1f} GiB free")
