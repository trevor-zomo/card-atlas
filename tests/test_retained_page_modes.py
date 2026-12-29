"""Retaining a submitted page should never expose it to other local users."""

import errno
import os
import stat
from contextlib import closing
from pathlib import Path

import pytest

from card_grading import activity, app, app_cards, backup, capture
from test_page_identity import scans as scans


@pytest.mark.parametrize("across", [False, True])
@pytest.mark.parametrize("folder,mask", [(False, 0o022), (True, 0o077)])
def test_private_original_modes_survive_import_backup_and_undo(tmp_path, scans, monkeypatch, across, folder, mask):
    library = tmp_path / "library"
    front, back = scans[:2]
    scans[2].unlink()
    scans[3].unlink()
    front.chmod(0o400)
    back.chmod(0o600 if not folder else 0o644)
    before = [(p.read_bytes(), p.stat().st_mode) for p in (front, back)]
    link = os.link
    copied = []

    def cross_volume(src, dst):
        if across and Path(dst).parent == library / "originals" / "Box" and Path(src).parent != Path(dst).parent:
            copied.append(src)
            raise OSError(errno.EXDEV, "Simulated cross-volume publication")
        return link(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", cross_volume)
        prior = os.umask(mask)
        try:
            if folder:
                row, = capture.import_folder(front.parent, library, "Box", preserve_sides=True)
            else:
                row, = capture.import_cards([capture.CardScan(front, back)], library, "Box", preserve_sides=True)
        finally:
            os.umask(prior)
    assert len(copied) == (2 if across else 0)
    assert [(p.read_bytes(), p.stat().st_mode) for p in (front, back)] == before
    cid = row["card_id"]
    with closing(app.CardApp(library, "", "")) as api:
        turn = api.rotate_card(cid, "front", 180)
    destination = tmp_path / "copies"
    destination.mkdir()
    backup.back_up(library, destination)
    for root in (library, destination / library.name):
        with closing(app.CardApp(root, "", "")) as api:
            activity.undo(api, {"id": turn["activity_id"]})
            restored, = app.read_catalogue(root)[1]
            assert app_cards.intact_sources(root, restored)
            for i, side in enumerate(("front", "back")):
                path = root / restored[side + "_original"]
                assert path.read_bytes() == before[i][0]
                assert stat.S_IMODE(path.stat().st_mode) == (0o400 if side == "front" else 0o600)
                assert api.original_image(cid, side)
