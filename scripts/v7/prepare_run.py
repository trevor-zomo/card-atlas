"""Build a fresh, local v7 queue snapshot. Never connect to the hosts or start training."""

from __future__ import annotations

import argparse
import hashlib
import shutil
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
TRAINING = (
    "queue_v7_training_pipeline.sh",
    "eval_vision_and_vlm.py",
    "train_convnext_ordinal_grader.py",
    "train_multiview_ordinal_grader.py",
    "v7/check_batches.py",
    "v7/release_train_cache.py",
    "v7/training.py",
    "v7/v7_batches.py",
    "v7/v7_sampler.py",
)
REPORT = ("extract_card_cv_features.py", "train_ensemble_fusion.py", "v7/finalize.py", "v7/finish_v7.sh")


def prepare(destination: Path) -> None:
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, sources in (("training", TRAINING), ("report", REPORT)):
        lines = []
        for source in sources:
            relative = Path("scripts") / source if name == "training" else Path("report") / Path(source).name
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SCRIPTS / source, target)
            lines.append(f"{hashlib.sha256(target.read_bytes()).hexdigest()}  {relative.as_posix()}\n")
        (destination / f"{name}.sha256").write_text("".join(lines))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    prepare(parser.parse_args().destination)
