"""Checkpoint handling shared by the two ordinal trainers."""

import hashlib
import json
import math
import os
import shutil
from pathlib import Path
from tempfile import NamedTemporaryFile


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _write(path, text):
    with NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
        tmp.write(text)
    Path(tmp.name).replace(path)


def _winner(events, epoch):
    epochs = [e for e in events if e["type"] == "epoch"]
    if [e["epoch"] for e in epochs] != list(range(1, epoch + 1)):
        raise ValueError("Missing or repeated validation epoch")
    if any(not math.isfinite(e["val"]["mae_cont"]) for e in epochs):
        raise ValueError("Non-finite validation MAE")
    best = min(epochs, key=lambda e: e["val"]["mae_cont"])
    return best["epoch"], best["val"]["mae_cont"]


def _stream(directory):
    return directory / "metrics_stream.jsonl"


def _record(path, state):
    """Bind the validation history and the exact winning bytes to the restart point."""
    events = list(map(json.loads, _stream(path.parent).read_text().splitlines()))
    epoch, mae = _winner(events, state["epoch"])
    if mae != state["best_val_mae"] or events[-1]["step"] != state["opt_step"]:
        raise ValueError("Checkpoint and validation stream disagree")
    best = path.with_name(path.name.replace("last_", "best_", 1))
    winner = dict(epoch=epoch, mae=mae, sha256=digest(best))
    if epoch < state["epoch"] and winner != json.loads((path.parent / "winner.json").read_text()):
        raise ValueError("Previous winning weights changed during training")
    return winner, events


def verify_winner(directory, name, events):
    """The queue can verify the winning file on the host without importing PyTorch."""
    identity = json.loads((directory / "winner.json").read_text())
    epoch, mae = _winner(events, max(e["epoch"] for e in events if e["type"] == "epoch"))
    best = directory / f"best_{name}_ordinal.pt"
    if identity != dict(epoch=epoch, mae=mae, sha256=digest(best)):
        raise ValueError("Best weights do not match the frozen validation winner")


def _copy_best(original: Path, destination: Path, checksum: str):
    if original.resolve() != destination.resolve():
        with NamedTemporaryFile(dir=destination.parent, delete=False) as tmp:
            pending = Path(tmp.name)
        try:
            shutil.copyfile(original, pending)
            if digest(pending) != checksum:
                raise ValueError("Restored checkpoint checksum failed")
            pending.replace(destination)
        finally:
            pending.unlink(missing_ok=True)


def restore_legacy_best(source: Path, state, output: Path, name: str):
    """A pre-v7 last checkpoint has no history. Never silently score it as the best epoch."""
    import torch

    if "winner" in state:
        raise ValueError("Use --v7_schedule to resume a v7 checkpoint")
    if "best_val_mae" not in state or state["best_val_mae"] == math.inf:
        return  # initialization without a prior validation score
    original = source.with_name(f"best_{name}_ordinal.pt")
    if not original.is_file():
        raise ValueError(f"Missing prior best weights at {original}")
    best = torch.load(original, map_location="cpu", weights_only=True)
    if (best.get("best_val_mae") != state["best_val_mae"] or best.get("backbone") != state.get("backbone")
            or not 1 <= best.get("epoch", 0) <= state.get("epoch", 0) or "state_dict" not in best):
        raise ValueError("Prior best weights disagree with the resume checkpoint")
    destination = output / original.name
    checksum = digest(original)
    if destination.exists() and destination.resolve() != original.resolve() and digest(destination) != checksum:
        raise ValueError(f"Different best weights already exist at {destination}")
    _copy_best(original, destination, checksum)


def restore_run(source: Path, state, output: Path, name: str, start_epoch: int):
    """Rebuild only committed events and restore the matching best file, even across directories."""
    import torch

    if start_epoch != state["epoch"] + 1:
        raise ValueError("A v7 restart must continue the checkpoint's next epoch")
    filename = f"best_{name}_ordinal.pt"
    best = source.parent / filename
    identity = state.get("winner")
    events = state.get("metric_events")
    if identity is None or events is None:
        raise ValueError("Resume v7 from a last checkpoint containing the best hash and metric history")
    epoch, mae = _winner(events, state["epoch"])
    if (identity["epoch"], identity["mae"]) != (epoch, mae) or mae != state["best_val_mae"]:
        raise ValueError("Best checkpoint and validation MAE disagree")
    if events[-1]["type"] != "epoch" or events[-1]["step"] != state["opt_step"]:
        raise ValueError("Checkpoint step and validation history disagree")
    candidates = [best, best.with_suffix(".previous"), output / filename]
    original = next((p for p in candidates if p.is_file() and digest(p) == identity["sha256"]), None)
    if original is None:
        raise ValueError(f"Missing or mismatched best checkpoint for {source}")
    weights = torch.load(original, map_location="cpu", weights_only=True)
    if weights["epoch"] != epoch or weights["best_val_mae"] != mae:
        raise ValueError("Saved weights do not belong to the best epoch")
    destination = output / filename
    _copy_best(original, destination, identity["sha256"])
    _write(_stream(output), "".join(json.dumps(e) + "\n" for e in events))
    _write(output / "winner.json", json.dumps(identity))


def save_checkpoint(state, path: Path) -> None:
    """Publish the checkpoint only after the entire archive was written successfully."""
    import torch

    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as tmp:
        pending = Path(tmp.name)
    try:
        is_last = path.name.startswith("last_") and path.name.endswith("_ordinal.pt")
        if is_last:
            winner, events = _record(path, state)
            state = {**state, "winner": winner, "metric_events": events}
        torch.save(state, pending)
        if path.name.startswith("best_") and path.exists():
            # Retain the previous winner until the last checkpoint commits too.
            previous = path.with_suffix(".previous")
            if not previous.exists():
                os.link(path, previous)
        pending.replace(path)
        if is_last:
            _write(path.parent / "winner.json", json.dumps(winner))
            path.with_name(path.name.replace("last_", "best_", 1)).with_suffix(".previous").unlink(missing_ok=True)
    finally:
        pending.unlink(missing_ok=True)
