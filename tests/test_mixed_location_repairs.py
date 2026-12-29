"""Exchanging faces in a loose upload must keep both complete pairs verifiable."""

from contextlib import closing
from dataclasses import replace

import pytest
from PIL import ExifTags, Image

from card_grading import (
    activity,
    app,
    app_cards,
    backup,
    capture,
    catalogue,
    grader,
    identity_drafts,
    page_identity,
    repairs,
    scan_backing,
    scanner_evidence,
)
from test_export_backing import page
from test_page_identity import scans as scans
from test_protection import page as protected_page

SIDES = ("front", "back")


@pytest.fixture
def library(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected scanner or grading call")

    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(app.CardApp, "reader_state", lambda *a, **kw: {"reachable": False})
    monkeypatch.setattr(grader, "grade_for_model", forbidden)
    root = tmp_path / "library"
    (root / "drop").mkdir(parents=True)
    return root


def _crossed(root, scans, mixed=False):
    front, back, other, alternate = scans
    paths = [front, alternate, other, back]
    for i in (0, 1, 3) if mixed else (0, 1):
        paths[i] = paths[i].rename(root / "drop" / paths[i].name)
    return [capture.CardScan(*paths[:2]), capture.CardScan(*paths[2:])]


def _request(api, side, first=0):
    rows = app.read_catalogue(api.library)[1]
    detail = repairs.detail(api, rows[first]["card_id"])
    card, (other,) = detail["card"], detail["neighbors"]
    return dict(card_id=card["card_id"], version=card["version"], side=side,
                other_id=other["card_id"], other_version=other["version"])


def _snapshot(root):
    rows = [activity._sparse(row) for row in app.read_catalogue(root)[1]]
    media = {p.relative_to(root): scanner_evidence.digest(p)
             for folder in ("images", "originals", "drop") for p in (root / folder).rglob("*") if p.is_file()}
    return rows, media, identity_drafts.records(root)


@pytest.mark.parametrize("side", SIDES)
def test_internal_page_receipts_follow_their_face_on_swap_exchange_and_undo(library, scans, side):
    pages = [p.rename(library / "drop" / p.name) for p in scans]
    capture.import_cards(capture.pair_scans(pages), library, "Box", preserve_sides=True)
    first, second = app.read_catalogue(library)[1]
    initial = {r[s + "_input_sha256"]: page_identity._recorded(r, s) for s in SIDES for r in (first, second)}
    assert len(initial) == 4 and all(initial.values())
    with closing(app.CardApp(library, "", "")) as api:
        def checked():
            rows = app.read_catalogue(library)[1]
            assert not page_identity.disputed(library, rows)
            for row in rows:
                for s in SIDES:
                    assert page_identity._recorded(row, s) == initial[row[s + "_input_sha256"]]
                    assert s + "_page_pixels" not in api._card_result(row, rows)
            return [r[side + "_input_sha256"] for r in rows]

        before = checked()
        request = _request(api, side)
        preview = repairs.preview(api, request)
        result = repairs.apply(api, request | dict(verified=True, preview=preview["preview"]))
        assert checked() == before[::-1]
        activity.undo(api, {"id": result["activity_id"]})
        assert checked() == before
        api.swap_card(first["card_id"])
        reverse = "front" if side == "back" else "back"
        assert checked() == [first[reverse + "_input_sha256"], before[1]]


@pytest.mark.parametrize("side", SIDES)
@pytest.mark.parametrize("mixed", [False, True])
def test_complete_mixed_load_keeps_originals_through_exchange_backup_and_undo(library, scans, side, mixed, tmp_path):
    pairs = _crossed(library, scans, mixed)
    inputs = [(scan.front, scan.back) for scan in pairs]
    expected = [[path.read_bytes() for path in pair] for pair in inputs]

    def review(loaded, *args):
        for i, pair in enumerate(loaded):
            for j, item in enumerate(pair):
                assert item.source != inputs[i][j] and item.source.read_bytes() == expected[i][j]
                inputs[i][j].write_bytes(b"caller changed the input during review")
        return {}

    capture.import_cards(pairs, library, "Box", preserve_sides=True, on_check=review)
    before = _snapshot(library)
    rows = before[0]
    assert len(list((library / "originals").rglob("*_source_*"))) == 4
    with closing(app.CardApp(library, "", "")) as api:
        previews = [[api.original_image(r["card_id"], face) for face in SIDES] for r in rows]
        request = _request(api, side, first=int(mixed))
        preview = repairs.preview(api, request)
        assert _snapshot(library) == before
        result = repairs.apply(api, request | dict(verified=True, preview=preview["preview"]))

    copies = tmp_path / "copies"
    copies.mkdir()
    backup.back_up(library, copies)
    for root in (library, copies / library.name):
        event = activity.detail(root, result["activity_id"])
        assert event["kind"] == "repair" and event["can_undo"] and event["count"] == 2
        with closing(app.CardApp(root, "", "")) as api:
            for i, row in enumerate(app.read_catalogue(root)[1]):
                assert row["scan_pairing"] == "direct" and app_cards.intact_sources(root, row)
                assert not (row.get("source_digest") or row.get("folder_originals") or grader.archived_pair(row))
                assert row["load_id"] == rows[i]["load_id"] and row["sides"] == capture.SIDES_BY_HAND
                for j, face in enumerate(SIDES):
                    source = 1 - i if face == side else i
                    for field in ("original", "input_sha256", "crop_sha256", "backing", "backing_sha256"):
                        key = face + "_" + field
                        assert (row.get(key) or "") == rows[source].get(key, "")
                    assert (root / row[face + "_original"]).read_bytes() == expected[source][j]
                    assert api.original_image(row["card_id"], face) == previews[source][j]
            activity.undo(api, {"id": result["activity_id"]})
        assert _snapshot(root) == before


@pytest.mark.parametrize("side", SIDES)
@pytest.mark.parametrize("reference", ["missing", "working", "wrong", "loose"])
def test_legacy_unarchived_donor_cannot_replace_a_direct_original(library, scans, side, reference):
    pairs = _crossed(library, scans)
    capture.import_cards(pairs, library, "Box", preserve_sides=True)
    fields, rows = app.read_catalogue(library)
    # Earlier fully local imports recorded hashes, with no trusted path to their input bytes.
    rows[0].update(scan_pairing="", front_original="", back_original="", front_crop_sha256="", back_crop_sha256="")
    if reference == "working":
        rows[0][side + "_original"] = rows[0][side + "_file"]
    elif reference == "wrong":
        rows[0][side + "_original"] = rows[1][side + "_original"]
    elif reference == "loose":
        # Even a byte-for-byte match outside the archive is not a previewable original.
        rows[0][side + "_original"] = getattr(pairs[0], side).relative_to(library).as_posix()
    app.write_catalogue(library, fields, rows)
    assert all(app_cards.intact_sources(library, row) for row in rows)
    with closing(app.CardApp(library, "", "")) as api:
        before, history = _snapshot(library), activity.history(library)
        request = _request(api, side, first=1)
        for action in (repairs.preview, repairs.apply):
            with pytest.raises(app.ApiError, match="original") as refused:
                action(api, request | dict(verified=True, preview="old preview"))
            assert refused.value.status == 409
        assert _snapshot(library) == before and activity.history(library) == history
        assert all(api.original_image(rows[1]["card_id"], face) for face in SIDES)


@pytest.mark.parametrize("kind", ["single", "fragment", "photo", "camera", "protected"])
def test_only_complete_loose_paper_pairs_join_the_direct_archive(library, scans, kind):
    local, external = _crossed(library, scans)
    if kind == "single":
        local = replace(local, back=None)
    elif kind == "fragment":
        local.back.write_bytes(b"partial page")
    elif kind == "photo":
        local = replace(local, replacement=True)
    elif kind == "camera":
        exif = Image.Exif()
        exif.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.ExposureTime] = 0.01
        with Image.open(local.front) as image:
            image.convert("RGB").save(local.front, exif=exif)
    else:
        protected_page().save(local.front, quality=95, dpi=(300, 300))
    special, ordinary = capture.import_cards([local, external], library, "Box", preserve_sides=True)
    assert ordinary["scan_pairing"] == "direct" and app_cards.intact_sources(library, ordinary)
    assert not special.get("scan_pairing") and not special.get("direct_front_only")
    if kind == "protected":
        assert special["protection"] and not grader.batch_eligible(special)
        assert (library / special["front_original"]).read_bytes() == local.front.read_bytes()
        assert (library / special["back_original"]).read_bytes() == local.back.read_bytes()
        with closing(app.CardApp(library, "", "")) as api:
            request = _request(api, "front")
            preview = repairs.preview(api, request)
            repairs.apply(api, request | dict(verified=True, preview=preview["preview"]))
            for row in app.read_catalogue(library)[1]:
                assert row["protection"] and not grader.batch_eligible(row)
                assert app_cards.intact_sources(library, row)
    else:
        assert not any(special.get(face + "_original") for face in SIDES)
        if kind == "fragment":
            assert capture.unreadable_side(special) and not app_cards.intact_sources(library, special)
            assert (library / special["back_fragment"]).read_bytes() == local.back.read_bytes()
        elif kind in ("photo", "camera"):
            assert special["capture_source"] == "photo"


@pytest.mark.parametrize("during", ["reading", "commit"])
def test_damaged_archived_input_cancels_the_whole_exchange(library, scans, during, monkeypatch):
    capture.import_cards(_crossed(library, scans), library, "Box", preserve_sides=True)
    with closing(app.CardApp(library, "", "")) as api:
        before, history = _snapshot(library), activity.history(library)
        path = library / before[0][1]["back_original"]
        original = path.read_bytes()
        request = _request(api, "back")
        preview = repairs.preview(api, request)
        module, name = (repairs, "_read") if during == "reading" else (activity, "_event")
        real = getattr(module, name)

        def change(*args, **kwargs):
            result = real(*args, **kwargs)
            path.write_bytes(original[:-10])
            return result

        monkeypatch.setattr(module, name, change)
        with pytest.raises(app.ApiError, match="original") as refused:
            repairs.apply(api, request | dict(verified=True, preview=preview["preview"]))
        assert refused.value.status == 409 and path.read_bytes() == original[:-10]
        path.write_bytes(original)
        assert _snapshot(library) == before and activity.history(library) == history
        assert not catalogue.review_data(library, "SELECT * FROM image_recovery")


def test_exchange_cannot_record_a_failed_crop_write_as_the_incoming_face(library, scans, monkeypatch):
    first, other = capture.import_cards(_crossed(library, scans), library, "Box", preserve_sides=True)
    with closing(app.CardApp(library, "", "")) as api:
        api.rotate_card(first["card_id"], "front", 180)
        before, history = _snapshot(library), activity.history(library)
        request = _request(api, "front")
        preview = repairs.preview(api, request)
        write = activity.write_image

        def lose_second_write(path, data):
            if path != library / other["front_file"]:
                write(path, data)

        monkeypatch.setattr(activity, "write_image", lose_second_write)
        with pytest.raises(app.ApiError) as refused:
            repairs.apply(api, request | dict(verified=True, preview=preview["preview"]))
        assert refused.value.status == 409
        assert _snapshot(library) == before and activity.history(library) == history


def test_unverified_backing_follows_the_exchanged_face(library, scans):
    page(33).save(scans[0], quality=98, dpi=(300, 300))
    first, second = capture.import_cards(_crossed(library, scans), library, "Box", preserve_sides=True)
    assert scan_backing.unverified(first) and not second.get("front_backing")
    with closing(app.CardApp(library, "", "")) as api:
        request = _request(api, "front")
        preview = repairs.preview(api, request)
        repairs.apply(api, request | dict(verified=True, preview=preview["preview"]))
        _, received = app.read_catalogue(library)[1]
        assert received["front_backing_sha256"] == first["front_backing_sha256"]
        assert app_cards.intact_sources(library, received) and scan_backing.unverified(received)
        assert not scan_backing.pair_supported(received) and not received.get("scan_grade")
        assert not grader.batch_eligible(received)
