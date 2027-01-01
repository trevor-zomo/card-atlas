"""The very same protected source cannot become loose evidence by changing its wrapper or label."""

import csv
import io
import os

import pytest

from card_grading import (
    app,
    app_cards,
    capture,
    evidence_checks,
    page_identity,
    protection,
    rescan_center,
    scanner_evidence,
)
from test_folder_integrity import local as local
from test_folder_integrity import photo
from test_paper_pair_identity import comment
from test_saved_partner_evidence import add, alternative


def assert_held(api, cid, *, covered=True):
    rows = app.read_catalogue(api.library)[1]
    row = next(r for r in rows if r["card_id"] == cid)
    current = api._card_result(row, rows)
    assert current["grade_review"]["ai_paused"] and not current["scan_grade"]
    if covered:
        assert current["protection"] and not current.get("corners_seen")
        assert api.inspect_card(cid)["measured"] is False
        with pytest.raises(app.ApiError, match="protected"):
            api.inspect_boundary(cid, "front")
    for post in (api.ai_grade_card, api.measure_card):
        with pytest.raises(app.ApiError):
            post(cid)
    with pytest.raises(app.ApiError):
        rescan_center.prepare(api.library, {"batch": "Box", "second_look": True, "rescan_target": cid})


@pytest.mark.parametrize("label", ["protected", "before", "after", "second"])
@pytest.mark.parametrize("wrapper", ["same", "comment", "turned", "reversed"])
def test_protection_follows_exact_input_without_linking_and_requires_an_explicit_release(local, label, wrapper):
    a, b = photo(1, "JPEG"), photo(2, "JPEG")
    first = add(local, (a, b), kind=label)["card_id"]
    if label == "before":
        local.update_card(first, {"protection": "manual"})
    raw = {"same": (a, b), "comment": (comment(a), comment(b)), "reversed": (b, a),
           "turned": (alternative(a, True), alternative(b, True))}[wrapper]
    second = add(local, raw, layout="alternating")["card_id"]
    if label in ("after", "second"):
        local.update_card(second if label == "second" else first, {"protection": "manual"})
    ids = [second, first] if label == "second" else [first, second]
    source, copy = ids
    rows = app.read_catalogue(local.library)[1]
    assert all(protection.held(row) and not row.get("duplicate") for row in rows)
    assert all(app_cards.intact_sources(local.library, row) for row in rows)
    for cid in ids:
        assert_held(local, cid)
    with pytest.raises(app.ApiError, match=source):
        local.update_card(copy, {"protection": ""})
    assert_held(local, copy)
    local.update_card(source, {"protection": ""})
    assert not local.update_card(copy, {"protection": ""})["protection"]
    assert not any(protection.held(r) for r in app.read_catalogue(local.library)[1])


def test_marking_a_copy_keeps_its_own_only_identical_sides_held_across_an_undo(local):
    from card_grading import activity

    a, b, c, d = [photo(i, "JPEG") for i in range(1, 5)]
    first = add(local, (a, b))["card_id"]
    second = add(local, (comment(a), b))["card_id"]
    third = add(local, (c, d))["card_id"]
    change = local.update_card(first, {"protection": "manual"})
    current = {r["card_id"]: r for r in app.read_catalogue(local.library)[1]}
    assert protection.held(current[second]) and not protection.held(current[third])
    activity.undo(local, {"id": change["activity_id"]})
    assert not any(protection.held(r) for r in app.read_catalogue(local.library)[1])


def test_reopened_previously_unmarked_pair_stays_out_of_inspection_and_exports(local):
    a, b = photo(1, "JPEG"), photo(2, "JPEG")
    donor = add(local, (a, b), kind="photo")
    old = add(local, (comment(a), comment(b)))["card_id"]
    columns, rows = app.read_catalogue(local.library)
    rows[0].update(protection="manual")
    rows[1].update(triage="submit", ai_grade="10", corners_seen="4", back_corners_seen="4")
    app.write_catalogue(local.library, columns, rows)
    assert not capture.pair_flagged(rows[1])
    assert evidence_checks.problem(local.library, rows, old, grading=True)
    assert_held(local, old)
    exported, = csv.DictReader(io.StringIO(local.submission_csv().decode()))
    assert not exported["scan_grade"] and not exported["judged_grade"]
    saved = app.read_catalogue(local.library)[1]
    assert saved[1]["ai_grade"] == "10" and not saved[1].get("protection")
    assert donor["card_id"] != old


@pytest.mark.parametrize("use_crop", [False, True])
def test_one_matching_protected_side_is_enough(local, use_crop):
    a, b, c = [photo(i, "JPEG") for i in range(1, 4)]
    donor = add(local, (a, b), kind="protected")
    reused = local.image(donor["back_file"], None)[0] if use_crop else b
    row = add(local, (c, comment(reused)))
    assert protection.held(row) and capture.pair_flagged(row)
    assert not row.get("duplicate")
    assert_held(local, row["card_id"])


def test_similar_artwork_does_not_transfer_an_image_declaration(local):
    a, b = photo(1, "JPEG"), photo(2, "JPEG")
    add(local, (a, b), kind="protected")
    # Same artwork, different full samples on both sides.
    row = add(local, (photo(1, "PNG"), photo(2, "PNG")))
    assert not protection.held(row) and not capture.pair_flagged(row)
    assert not page_identity.disputed(local.library, app.read_catalogue(local.library)[1])


def test_archive_recheck_reuses_only_unchanged_content(tmp_path, monkeypatch):
    path = tmp_path / "page_0001.tif"
    path.write_bytes(b"source")
    key = "a" * 32
    scanner_evidence.atomic_json(path.parent / "manifest.json",
                                 {"load_id": key, "files": {path.name: scanner_evidence.digest(path)}})
    before = path.stat()
    calls = []
    digest = scanner_evidence.digest
    monkeypatch.setattr(scanner_evidence, "digest", lambda path: calls.append(path) or digest(path))
    assert scanner_evidence.original_intact(path, key)
    assert scanner_evidence.original_intact(path, key)
    assert calls == [path]
    path.write_bytes(b"change")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert not scanner_evidence.original_intact(path, key)
    path.unlink()
    assert not scanner_evidence.original_intact(path, key)
    path.write_bytes(b"source")
    assert scanner_evidence.original_intact(path, key)
    scanner_evidence.atomic_json(path.parent / "manifest.json", {"load_id": key, "files": {}})
    assert not scanner_evidence.original_intact(path, key)


def test_a_shared_side_does_not_mark_its_unrelated_partner(local):
    a, b, c, d = [photo(i, "JPEG") for i in range(1, 5)]
    add(local, (a, b), kind="protected")
    first_copy = add(local, (comment(a), c))
    assert protection.held(first_copy) and capture.pair_flagged(first_copy)
    independent = add(local, (d, comment(c)))
    assert not protection.held(independent)
    assert capture.pair_flagged(independent)


def test_warning_survives_donor_removal_and_a_further_reimport(local):
    a, b = photo(1, "JPEG"), photo(2, "JPEG")
    add(local, (a, b), kind="protected")
    add(local, (comment(a), b))
    columns, (_, retained) = app.read_catalogue(local.library)
    app.write_catalogue(local.library, columns, [retained])
    later = add(local, (a, b))
    assert protection.held(later)
    assert_held(local, later["card_id"])
