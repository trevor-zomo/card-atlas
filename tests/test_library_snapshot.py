"""NAS publish tests use a disposable library, with no network or external services."""
import json
import sys
from pathlib import Path

import pytest

from card_grading import capture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import library_snapshot as snapshot  # noqa: E402


def test_snapshot_detects_modified_destination_and_broken_transfer(tmp_path):
    source = tmp_path / "box"
    out = tmp_path / "staging"
    out.mkdir()
    live = out / "live"
    live.mkdir()
    capture.write_catalogue(source / "cards.csv", ["card_id"], [{"card_id": "a"}])
    snapshot.prepare(source, out)
    stage = out / "box"
    (live / "independent.jpg").write_bytes(b"local")
    with pytest.raises(ValueError, match="independent edits"):
        snapshot.promote(stage, live, lambda: None, lambda: None)
    assert (live / "independent.jpg").read_bytes() == b"local"
    (stage / "cards.csv").write_bytes(b"")
    with pytest.raises(ValueError, match="checksums"):
        snapshot.verify(stage)


def test_cancelled_start_rolls_back_both_directories(tmp_path, monkeypatch):
    source = tmp_path / "box"
    out = tmp_path / "staging"
    out.mkdir()
    live = out / "live"
    live.mkdir()
    capture.write_catalogue(source / "cards.csv", ["card_id"], [{"card_id": "new"}])
    snapshot.prepare(source, out)
    stage = out / "box"
    (live / "old").write_bytes(b"previous")
    (live / snapshot.MANIFEST).write_text(json.dumps(snapshot.revision(live)))

    def swap(a, b):
        tmp = out / "temp"
        a.rename(tmp)
        b.rename(a)
        tmp.rename(b)

    def start():
        if (live / "cards.csv").exists():
            raise InterruptedError

    monkeypatch.setattr(snapshot, "exchange", swap)
    with pytest.raises(InterruptedError):
        snapshot.promote(stage, live, lambda: None, start)
    assert (live / "old").read_bytes() == b"previous"
    assert snapshot.verify(stage)
