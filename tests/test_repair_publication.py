"""A repair keeps the exact photo and publishes only the crop the collector reviewed."""

import base64
import hashlib
import io
import json
from contextlib import closing

import pytest

from card_grading import activity, app, app_cards, backup, capture, catalogue, evidence_checks, grader, repairs
from test_page_identity import scans as scans
from test_repairs import card


def _load(tmp_path, scans, mode):
    library = tmp_path / "library"
    if mode.startswith("internal"):
        drop = library / "drop"
        drop.mkdir(parents=True)
        scans = [path.rename(drop / path.name) for path in scans]
    pairs = [capture.CardScan(scans[0], None if mode == "internal-single" else scans[1])]
    if mode == "internal-pair":
        pairs.append(capture.CardScan(*scans[2:]))
    capture.import_cards(pairs, library, "Box", preserve_sides=True, photo=mode == "photo")
    return library


def _preview(api, side):
    api.reader_state = lambda **kw: {"reachable": False}
    info = repairs.detail(api, "Box-0001")["card"]
    source = io.BytesIO()
    card(247).save(source, "PNG")
    data = source.getvalue()
    options = dict(card_id=info["card_id"], side=side, version=info["version"], photo=base64.b64encode(data).decode())
    shown = repairs.preview(api, options)
    return options | dict(preview=shown["preview"], verified=True), data


def _files(root):
    return {p.relative_to(root): p.read_bytes() for folder in ("images", "originals")
            for p in (root / folder).rglob("*") if p.is_file()}


@pytest.mark.parametrize("mode,side", [("internal", "front"), ("internal-single", "back"),
                                       ("direct", "back"), ("photo", "front")])
def test_retake_keeps_exact_photo_through_backup_and_undo(tmp_path, scans, mode, side):
    library = _load(tmp_path, scans, mode)
    before, = app.read_catalogue(library)[1]
    files = _files(library)
    with closing(app.CardApp(library, "", "")) as api:
        options, raw = _preview(api, side)
        reviewed = repairs._prepare(api, options).pictures[before["card_id"]][side]
        event = repairs.apply(api, options)["activity_id"]

    destination = tmp_path / "copies"
    destination.mkdir()
    backup.back_up(library, destination)
    for root in (library, destination / library.name):
        current, = app.read_catalogue(root)[1]
        assert current["capture_source"] == "photo" and app_cards.intact_sources(root, current)
        assert not grader.batch_eligible(current)
        assert (root / current[side + "_file"]).read_bytes() == reviewed != raw
        digest = hashlib.sha256(raw).hexdigest()
        assert current[side + "_input_sha256"] == digest
        (payload,), = catalogue.review_data(root, "SELECT payload FROM activity WHERE id=?", (event,))
        source, = [path for path, value in json.loads(payload)["images"].items() if value == digest]
        assert source.endswith(".png") and (root / source).read_bytes() == raw
        if mode == "photo":
            assert not current.get(side + "_original") and not current.get(side + "_crop_sha256")
        else:
            assert current[side + "_original"] == source
            assert current[side + "_crop_sha256"] == hashlib.sha256(reviewed).hexdigest()
            for key in (side + "_file", side + "_original"):
                path = root / current[key]
                saved = path.read_bytes()
                path.write_bytes(saved[:-8])
                assert not app_cards.intact_sources(root, current)
                assert evidence_checks.problem(root, [current], current["card_id"]) == "missing"
                path.write_bytes(saved)
        with closing(app.CardApp(root, "", "")) as api:
            activity.undo(api, {"id": event})
        restored, = app.read_catalogue(root)[1]
        assert activity._sparse(restored) == activity._sparse(before) and _files(root) == files


def test_internal_retake_receipt_moves_with_the_face(tmp_path, scans):
    library = _load(tmp_path, scans, "internal-pair")
    with closing(app.CardApp(library, "", "")) as api:
        request, raw = _preview(api, "front")
        repairs.apply(api, request)
        cid = request["card_id"]
        api.rotate_card(cid, "front", 90)
        api.swap_card(cid)
        before, _ = app.read_catalogue(library)[1]
        assert (library / before["back_original"]).read_bytes() == raw
        first, other = (repairs.detail(api, "Box-000" + n)["card"] for n in ("1", "2"))
        exchange = dict(card_id=cid, version=first["version"], side="back", other_id=other["card_id"],
                        other_version=other["version"])
        key = repairs.preview(api, exchange)["preview"]
        event = repairs.apply(api, exchange | {"preview": key, "verified": True})["activity_id"]
        left, right = app.read_catalogue(library)[1]
        assert app_cards.intact_sources(library, left) and app_cards.intact_sources(library, right)
        assert not left.get("back_original") and not left.get("back_crop_sha256")
        for field in ("back_input_sha256", "back_original", "back_crop_sha256"):
            assert right[field] == before[field]
        activity.undo(api, {"id": event})
        assert app_cards.intact_sources(library, app.read_catalogue(library)[1][0])


@pytest.mark.parametrize("when", ["write", "commit"])
@pytest.mark.parametrize("target", ["crop", "original", "kept"])
@pytest.mark.parametrize("fault", ["short", "wrong", "interrupt"])
def test_existing_face_write_failure_keeps_row_media_and_history(tmp_path, scans, monkeypatch, when, target, fault):
    root = _load(tmp_path, scans, "direct")
    with closing(app.CardApp(root, "", "")) as api:
        request, raw = _preview(api, "back")
        before = app.read_catalogue(root), activity.history(root), _files(root)
        files = {"crop": root / before[0][1][0]["back_file"], "kept": root / "originals/Box/Box-0001_back.jpg"}
        write, keep, event = activity.write_image, capture.keep_original, activity._event
        injected = False

        def damage(path, stage):
            nonlocal injected
            if not injected and when == stage and files[target] == path:
                injected = True
                if fault == "interrupt":
                    raise OSError("interrupted repair")
                path.write_bytes(path.read_bytes()[:-8] if fault == "short" else scans[3].read_bytes())

        def install(path, data):
            if data == raw:
                files["original"] = path
            write(path, data)
            damage(path, "write")

        def preserve(*args):
            keep(*args)
            damage(files["kept"], "write")

        def late(*args):
            event(*args)
            damage(files[target], "commit")

        monkeypatch.setattr(activity, "write_image", install)
        monkeypatch.setattr(capture, "keep_original", preserve)
        monkeypatch.setattr(activity, "_event", late)
        with pytest.raises(OSError if fault == "interrupt" else app.ApiError) as error:
            repairs.apply(api, request)
        assert injected
        if fault != "interrupt":
            assert error.value.status == 409
        assert (app.read_catalogue(root), activity.history(root), _files(root)) == before
        assert not catalogue.review_data(root, "SELECT * FROM image_recovery")


def test_retake_cannot_publish_a_changed_other_face(tmp_path, scans, monkeypatch):
    changed = scans[3].read_bytes()
    root = _load(tmp_path, scans, "internal")
    with closing(app.CardApp(root, "", "")) as api:
        request, _ = _preview(api, "front")
        prior = app.read_catalogue(root), activity.history(root), _files(root)
        other = root / prior[0][1][0]["back_file"]
        late = activity._event

        def change(*args):
            late(*args)
            other.write_bytes(changed)

        monkeypatch.setattr(activity, "_event", change)
        with pytest.raises(app.ApiError) as refusal:
            repairs.apply(api, request)
        assert refusal.value.status == 409
        # The concurrent change is external to this repair. Only roll back our writes.
        assert other.read_bytes() == changed
        other.write_bytes(prior[2][other.relative_to(root)])
        assert (app.read_catalogue(root), activity.history(root), _files(root)) == prior
        assert not catalogue.review_data(root, "SELECT * FROM image_recovery")
