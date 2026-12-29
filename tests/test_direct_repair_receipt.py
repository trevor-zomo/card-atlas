"""Only the newly supplied side can earn a direct repair's working-image receipt."""

import base64
import hashlib
from contextlib import closing

import pytest

from card_grading import activity, app, app_cards, backup, capture, grader, repairs, scanner_evidence
from test_page_identity import scans as scans
from test_repairs import card, encoded


def request(api, side):
    info = repairs.detail(api, "Box-0001")["card"]
    args = dict(card_id=info["card_id"], version=info["version"], photo=encoded(card(73)), side=side)
    return args | dict(verified=True, preview=repairs.preview(api, args)["preview"])


@pytest.mark.parametrize("kind", ["single", "bad-front", "bad-back", "legacy", "explicit-photo"])
def test_verified_addition_only_binds_the_installed_crop(tmp_path, scans, kind):
    library, destination = tmp_path / "library", tmp_path / "copies"
    destination.mkdir()
    front, back = scans[:2]
    side, other = ("front", "back") if kind == "bad-front" else ("back", "front")
    pair = capture.CardScan(front, back if kind.startswith("bad-") else None)
    if kind.startswith("bad-"):
        getattr(pair, side).write_bytes(b"unreadable input")
    capture.import_cards([pair], library, "Box", preserve_sides=True, photo=kind == "explicit-photo")
    columns, rows = app.read_catalogue(library)
    if kind == "legacy":
        rows[0][other + "_crop_sha256"] = ""
        app.write_catalogue(library, columns, rows)
    before, = app.read_catalogue(library)[1]
    assert not before.get(side + "_crop_sha256") and not before.get(side + "_file")
    with closing(app.CardApp(library, "", "")) as api:
        api.reader_state = lambda **kwargs: {"reachable": False}
        args = request(api, side)
        result = repairs.apply(api, args)
    backup.back_up(library, destination)
    for root in (library, destination / library.name):
        saved, = app.read_catalogue(root)[1]
        assert app_cards.intact_sources(root, saved)
        assert saved["capture_source"] == "photo" and not grader.batch_eligible(saved)
        assert not grader.archived_pair(saved) and not saved.get("source_digest")
        for field in ("file", "original", "crop_sha256", "input_sha256"):
            key = other + "_" + field
            assert (saved.get(key) or "") == (before.get(key) or "")
        if kind == "explicit-photo":
            assert not saved.get(side + "_crop_sha256") and not saved.get(side + "_original")
        else:
            original = base64.b64decode(args["photo"])
            assert (root / saved[side + "_original"]).read_bytes() == original
            assert saved[side + "_input_sha256"] == hashlib.sha256(original).hexdigest()
            path = root / saved[side + "_file"]
            assert scanner_evidence.matches(path, saved[side + "_crop_sha256"])
            good = path.read_bytes()
            path.write_bytes(good[:-6])
            assert not app_cards.intact_sources(root, saved)
            path.write_bytes(good)
        with closing(app.CardApp(root, "", "")) as api:
            activity.undo(api, {"id": result["activity_id"]})
        undone, = app.read_catalogue(root)[1]
        assert activity._sparse(undone) == activity._sparse(before)


@pytest.mark.parametrize("kind", ["crop", "original"])
@pytest.mark.parametrize("when", ["write", "commit"])
def test_mismatched_direct_addition_rolls_back_before_publication(tmp_path, scans, monkeypatch, kind, when):
    library = tmp_path / "library"
    capture.import_cards([capture.CardScan(scans[0], None)], library, "Box")
    with closing(app.CardApp(library, "", "")) as api:
        api.reader_state = lambda **kwargs: {"reachable": False}
        args = request(api, "back")
        before = app.read_catalogue(library)[1], activity.history(library)
        media = library / ("images" if kind == "crop" else "originals") / "Box"
        snapshot = {p: p.read_bytes() for p in media.iterdir()}
        write, event = activity.write_image, activity._event

        def alter(path, data):
            write(path, data[:-8] if path.parent == media else data)

        def changed(*args, **kwargs):
            event(*args, **kwargs)
            path, = set(media.iterdir()) - snapshot.keys()
            path.write_bytes(path.read_bytes()[:-8])

        if when == "write":
            monkeypatch.setattr(activity, "write_image", alter)
        else:
            monkeypatch.setattr(activity, "_event", changed)
        with pytest.raises(app.ApiError) as refusal:
            repairs.apply(api, args)
        assert refusal.value.status == 409
        assert (app.read_catalogue(library)[1], activity.history(library)) == before
        assert {p: p.read_bytes() for p in media.iterdir()} == snapshot
