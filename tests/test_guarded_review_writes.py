"""A reopened pair dispute must block a new PSA decision or scan annotation, even at save time."""

import hashlib
from contextlib import closing
from pathlib import Path

import pytest

from card_grading import app, miscut, prices, protection
from test_disputed_manual_edits import suspended_dispute
from test_identify_ownership import _forbid_hardware
from test_late_shared_ownership import _inject_alias, _make_library, _patch_late_alias
from test_set_page_review import _by_id, _open_app
from test_suspended_prices import CLEAN, OWNER


@pytest.fixture
def review(tmp_path, monkeypatch):
    root, rows = _make_library(tmp_path, monkeypatch)
    app.write_catalogue(root, [], rows)
    with closing(_open_app(root)) as api:
        yield api, rows


def _write(api, cid, other, action):
    if action == "bulk":
        return api.set_triage({"card_ids": [other, cid], "triage": "submit"})
    return api.update_card(cid, {"queue": {"triage": "submit"}, "grade": {"own_grade": "9"}}[action])


@pytest.mark.parametrize("action", ["bulk", "queue", "grade"])
@pytest.mark.parametrize("when", ["before", "during"])
def test_pair_dispute_preserves_queue_and_owner_grade(tmp_path, monkeypatch, action, when):
    _forbid_hardware(monkeypatch)
    path, original = suspended_dispute(tmp_path, delayed=when == "during")
    before = app.read_catalogue(tmp_path)
    with closing(_open_app(tmp_path)) as api:
        if when == "during":
            from card_grading import activity

            event = activity._event

            def restore(*args, **kwargs):
                event(*args, **kwargs)
                path.write_bytes(original)

            monkeypatch.setattr(activity, "_event", restore)
        with pytest.raises(app.ApiError) as caught:
            _write(api, OWNER, CLEAN, action)
        assert caught.value.status == 409
        assert app.read_catalogue(tmp_path) == before
        if when == "during":
            assert path.read_bytes() == original


@pytest.mark.parametrize("action", ["bulk", "queue", "grade"])
@pytest.mark.parametrize("when", ["before", "during"])
def test_late_scan_alias_rolls_back_entire_grading_choice(review, monkeypatch, action, when):
    api, (first, second, clean, _) = review
    args = api.library, first["back_file"], second["front_file"]
    if when == "before":
        _inject_alias(*args, "hardlink")
    else:
        injected = _patch_late_alias(monkeypatch, *args)
    before = app.read_catalogue(api.library)
    with pytest.raises(app.ApiError) as caught:
        _write(api, first["card_id"], clean["card_id"], action)
    assert caught.value.status == 409
    assert app.read_catalogue(api.library) == before
    if when == "during":
        assert injected


def test_manual_quote_can_be_kept_and_held_card_can_leave_psa_queue(review):
    api, (first, second, clean, _) = review
    cid = first["card_id"]
    assert _write(api, cid, clean["card_id"], "bulk") == {"changed": 2}
    api.update_card(cid, {"own_grade": "7"})
    _inject_alias(api.library, first["back_file"], second["front_file"], "hardlink")
    assert api.set_triage({"card_ids": [cid], "triage": ""}) == {"changed": 1}
    api.update_card(cid, {"own_grade": "", "note": "Keep for comparison"})
    api.update_card(cid, {"price_ungraded": "1.23"})
    api.update_card(cid, {"miscut": miscut.MARKED})
    api.update_card(cid, {"protection": protection.MANUAL})
    saved = _by_id(api.library)[cid]
    assert saved["price_product"] == prices.BY_HAND and saved["price_ungraded"] == "1.23"
    assert not saved["own_grade"] and not saved["triage"] and saved["note"] == "Keep for comparison"
    assert saved["miscut"] == miscut.MARKED and saved["protection"] == protection.MANUAL


def _record(api, row, annotation, monkeypatch):
    cid = row["card_id"]
    digest = hashlib.sha256((api.library / row["front_file"]).read_bytes()).hexdigest()
    if annotation == "boundary":
        body = dict(side="front", image_sha256=digest, revision=None, labels={"tl": None})
        return api.save_boundary_review(cid, body)
    item = "f" * 24
    report = dict(side="front", image_sha256=digest, findings=[{"id": item}])
    monkeypatch.setattr(api, "card_evidence", lambda *_: report)
    return api.review_finding(cid, dict(side="front", image_sha256=digest, finding_id=item,
                                        revision="", decision="print"))


@pytest.mark.parametrize("annotation", ["boundary", "finding"])
@pytest.mark.parametrize("when", ["before", "during", "never"])
def test_review_on_a_clean_face_still_depends_on_its_partner(review, monkeypatch, annotation, when):
    api, (first, second, _, _) = review
    args = api.library, first["back_file"], second["front_file"], "hardlink"
    folder = api.library / (annotation + "-reviews")
    if when == "never":
        assert _record(api, first, annotation, monkeypatch)["revision"]
        assert len(list(folder.glob("*.json"))) == 1
        return
    if when == "before":
        _inject_alias(*args)
    else:
        write = Path.write_text
        injected = []

        def late(path, *pos, **kw):
            result = write(path, *pos, **kw)
            if path.parent == folder and path.suffix == ".tmp" and not injected:
                _inject_alias(*args)
                injected.append(True)
            return result

        monkeypatch.setattr(Path, "write_text", late)
    with pytest.raises(app.ApiError) as caught:
        _record(api, first, annotation, monkeypatch)
    assert caught.value.status == 409
    if when == "during":
        assert injected
    assert not list(folder.glob("*"))


@pytest.mark.parametrize("action", ["grade", "queue", "bulk"])
def test_lost_archive_at_grading_commit_preserves_decisions(tmp_path, monkeypatch, action):
    from card_grading import activity
    from test_review_archive_guards import _archive

    _forbid_hardware(monkeypatch)
    manifest, cid = _archive(tmp_path)
    with closing(_open_app(tmp_path)) as api:
        before = app.read_catalogue(tmp_path)
        event = activity._event

        def lose_receipt(*args, **kwargs):
            event(*args, **kwargs)
            manifest.unlink()

        monkeypatch.setattr(activity, "_event", lose_receipt)
        with pytest.raises(app.ApiError) as error:
            _write(api, cid, cid, action)
        assert error.value.status == 409 and not manifest.exists()
        assert app.read_catalogue(tmp_path) == before
