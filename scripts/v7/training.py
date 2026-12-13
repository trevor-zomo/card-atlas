"""Checkpoint handling shared by the two v7 trainers."""

from pathlib import Path
from tempfile import NamedTemporaryFile


def save_checkpoint(state, path: Path) -> None:
    """Publish the checkpoint only after the entire archive was written successfully."""
    import torch

    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as tmp:
        pending = Path(tmp.name)
    try:
        torch.save(state, pending)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)
