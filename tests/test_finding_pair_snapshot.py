"""A collector reviews a finding in the context of both faces and any linked passes."""

import hashlib
from contextlib import closing

import pytest

from card_grading import app, card_evidence, duplicates
from test_late_shared_ownership import _make_library
from test_repairs import card
from test_set_page_review import _open_app


@pytest.fixture
def session(tmp_path, monkeypatch):
    root, rows = _make_library(tmp_path, monkeypatch)
    app.write_catalogue(root, [], rows)
    with closing(_open_app(root)) as api:
        # Keep this particular paper location unchanged, even when the
        # comparison changes. The real defect calculation has separate tests.
        def inspect(cid, side, *, with_defects):
            assert with_defects
            _, items = app.read_catalogue(root)
            _, path = api._resolve_card_image(items, cid, side)
            return {"side": side, "image_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

        monkeypatch.setattr(api, "inspect_boundary", inspect)
        monkeypatch.setattr(card_evidence, "project", lambda data: data | {"findings": [{"id": "a" * 24}]})
        yield api, rows[0]["card_id"]


def _choice(report, decision="print"):
    return dict(side=report["side"], image_sha256=report["image_sha256"], revision=report["revision"],
                finding_id=report["findings"][0]["id"], decision=decision)


def _change(api, change):
    cols, rows = app.read_catalogue(api.library)
    first, second = rows[:2]
    if change in ("front", "back", "peer"):
        edited = second if change == "peer" else first
        card(737).save(api.library / edited[("back" if change == "peer" else change) + "_file"], quality=95)
        return
    if change == "new-link":
        second.update(duplicate=duplicates.RESCAN, same_as=first["card_id"])
    elif change == "new-target":
        second.update(second_look=duplicates.SECOND_LOOK_WAITING, rescan_target=first["card_id"])
    elif change == "unrelated":
        second["note"] = "Another physical card"
    else:
        first[change] = "Changed after reading"
    app.write_catalogue(api.library, cols, rows)


@pytest.mark.parametrize("side", ["front", "back"])
@pytest.mark.parametrize("change", ["opposite", "scanned_at", "image_revision", "note", "new-link", "peer"])
def test_new_finding_needs_the_faces_seen_at_inspection(session, change, side):
    api, cid = session
    if change == "peer":
        _change(api, "new-link")
    body = _choice(api.card_evidence(cid, side))
    _change(api, ("back" if side == "front" else "front") if change == "opposite" else change)
    with pytest.raises(app.ApiError) as exc:
        api.review_finding(cid, body)
    assert exc.value.status == 409
    assert not list((api.library / "finding-reviews").glob("*"))


@pytest.mark.parametrize("change", ["unrelated", "new-target"])
def test_other_cards_and_unconfirmed_targets_are_independent(session, change):
    api, cid = session
    report = api.card_evidence(cid, "front")
    body = _choice(report)
    _change(api, change)
    saved = api.review_finding(cid, body)
    assert saved["decisions"] == {body["finding_id"]: "print"}
    assert api.review_finding(cid, body) == saved
    # A catalogue edit invalidates the *open view* while keeping this
    # annotated location on the unchanged scan accessible after a refresh.
    _change(api, "note")
    with pytest.raises(app.ApiError) as exc:
        api.review_finding(cid, body | {"revision": saved["revision"], "decision": ""})
    assert exc.value.status == 409
    current = api.card_evidence(cid, "front")
    assert current["decisions"] == {current["findings"][0]["id"]: "print"}
    assert api.review_finding(cid, _choice(current, ""))["decisions"] == {}


def test_change_during_regeneration_cannot_become_the_new_baseline(session, monkeypatch):
    api, cid = session
    body = _choice(api.card_evidence(cid, "front"))
    calculate = api.card_evidence
    calls = []

    def changed(*args, **kwargs):
        report = calculate(*args, **kwargs)
        _change(api, "back")
        calls.append(1)
        return report

    monkeypatch.setattr(api, "card_evidence", changed)
    with pytest.raises(app.ApiError) as exc:
        api.review_finding(cid, body)
    assert exc.value.status == 409 and calls
    assert not list((api.library / "finding-reviews").glob("*"))
