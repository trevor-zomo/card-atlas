"""A page dispute blocks manual identity, pricing and grading across suspended copies."""

from contextlib import closing

import pytest

from card_grading import (
    activity,
    app,
    app_cards,
    capture,
    catalogue,
    dashboard,
    duplicates,
    evidence_checks,
    grader,
    identify_media,
    inbox,
    miscut,
    prices,
    protection,
)
from test_clipped_centering import _plain_passes
from test_identify_ownership import _forbid_hardware
from test_identity_page_review import READING, SUBJECT, make_unread
from test_set_page_review import _by_id, _open_app
from test_suspended_prices import CLEAN, OWNER, PEER, suspended


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    _forbid_hardware(monkeypatch)
    monkeypatch.setattr(app, "measured_row", app_cards.measured_row)


def suspended_dispute(lib, *, delayed=False):
    saved = suspended(lib, delayed=delayed)
    columns, rows = app.read_catalogue(lib)
    next(row for row in rows if row["card_id"] == PEER)["second_look"] = duplicates.SECOND_LOOK_REVIEW
    app.write_catalogue(lib, columns, rows)
    return saved


def _measurable_owner(root, delayed=False):
    path, payload = suspended_dispute(root, delayed=delayed)
    source = root / "control"
    source.mkdir()
    clean = _plain_passes(source, clipped=False)[0]
    columns, rows = app.read_catalogue(root)
    owner = next(r for r in rows if r["card_id"] == OWNER)
    for side in ("front", "back"):
        key = side + "_file"
        (root / owner[key]).write_bytes((source / clean[key]).read_bytes())
        for suffix in ("_original", "_crop_sha256", "_input_sha256"):
            owner[side + suffix] = ""
    owner.update(folder_originals="", scan_pairing="", capture_source="", dpi="600", status="ok")
    owner.update(dict.fromkeys(app_cards.MEASURE_COLUMNS, ""))
    app.write_catalogue(root, columns, rows)
    return path, payload


@pytest.mark.parametrize("unprotect", [False, True])
@pytest.mark.parametrize("delayed", [False, True])
def test_nonidentity_edit_may_not_store_measurements_from_a_disputed_owner(tmp_path, monkeypatch, unprotect, delayed):
    path, data = _measurable_owner(tmp_path, delayed=delayed)
    columns, rows = app.read_catalogue(tmp_path)
    owner = next(r for r in rows if r["card_id"] == OWNER)
    assert (OWNER in identify_media.disputed_pages(tmp_path, rows)) != delayed
    owner.update(note="", protection=protection.MANUAL if unprotect else "")
    app.write_catalogue(tmp_path, columns, rows)
    edit = {"protection": ""} if unprotect else {"note": capture.NOTE_CUT_OFF}
    with closing(_open_app(tmp_path)) as api:
        if unprotect and not delayed:
            # The operator can correct the label without certifying the pair.
            api.update_card(OWNER, edit)
            corrected = _by_id(tmp_path)[OWNER]
            assert not protection.held(corrected)
            assert not any(corrected.get(k) for k in (*app_cards.MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS))
            assert evidence_checks.holds(tmp_path, list(_by_id(tmp_path).values()), {OWNER})[OWNER] == "pair"
            api.update_card(OWNER, {"protection": protection.MANUAL})
            assert protection.held(_by_id(tmp_path)[OWNER])
            path.unlink()
            api.update_card(OWNER, edit)
            assert _by_id(tmp_path)[OWNER]["corners_seen"]
            return
        commit = activity.commit

        def inject_dispute(*args, **kwargs):
            path.write_bytes(data)
            return commit(*args, **kwargs)

        if delayed:
            monkeypatch.setattr(activity, "commit", inject_dispute)
        before = app.read_catalogue(tmp_path)
        history = activity.history(tmp_path)
        with pytest.raises(app.ApiError, match="original") as err:
            api.update_card(OWNER, edit)
        assert err.value.status == 409
        assert app.read_catalogue(tmp_path) == before
        assert activity.history(tmp_path) == history
        monkeypatch.setattr(activity, "commit", commit)
        assert path.read_bytes() == data
        path.unlink()
        api.update_card(OWNER, edit)
        assert _by_id(tmp_path)[OWNER]["corners_seen"]


@pytest.mark.parametrize("swap", [False, True])
@pytest.mark.parametrize("delayed", [False, True])
def test_turn_corrects_disputed_photos_without_certifying_them(tmp_path, monkeypatch, swap, delayed):
    path, data = _measurable_owner(tmp_path, delayed=delayed)
    columns, rows = app.read_catalogue(tmp_path)
    owner = next(r for r in rows if r["card_id"] == OWNER)
    owner.update(corners_seen="8", scan_grade="9")
    app.write_catalogue(tmp_path, columns, rows)
    with closing(_open_app(tmp_path)) as api:
        def change():
            return api.swap_card(OWNER) if swap else api.rotate_card(OWNER, "front", 180)

        if not delayed:
            assert change()["activity_id"]
            edited = _by_id(tmp_path)[OWNER]
            assert not any(edited.get(k) for k in (*app_cards.MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS))
            return
        commit = activity.commit

        def inject_dispute(*args, **kwargs):
            path.write_bytes(data)
            return commit(*args, **kwargs)

        before = app.read_catalogue(tmp_path)
        media = {p: p.read_bytes() for p in (tmp_path / owner[k] for k in ("front_file", "back_file"))}
        history = activity.history(tmp_path)
        monkeypatch.setattr(activity, "commit", inject_dispute)
        with pytest.raises(app.ApiError, match="original") as err:
            change()
        assert err.value.status == 409 and path.read_bytes() == data
        assert app.read_catalogue(tmp_path) == before
        assert activity.history(tmp_path) == history
        assert all(p.read_bytes() == payload for p, payload in media.items())


def test_ai_estimate_checks_original_partners_again_immediately_before_commit(tmp_path, monkeypatch):
    path, payload = _measurable_owner(tmp_path, delayed=True)
    columns, rows = app.read_catalogue(tmp_path)
    owner = next(r for r in rows if r["card_id"] == OWNER)
    app_cards.measure_centering(tmp_path, [owner], [owner])
    app.write_catalogue(tmp_path, columns, rows)
    assert OWNER not in identify_media.disputed_pages(tmp_path, rows)
    result = dict(grade=8, expected_grade=8.0, probs={8: .9, 9: .1}, model="stub-model")
    monkeypatch.setattr(grader, "grade_for_model", lambda *_: result)
    commit = activity.commit

    def restore_disputed_page(*args, **kwargs):
        path.write_bytes(payload)
        return commit(*args, **kwargs)

    with closing(_open_app(tmp_path)) as api:
        api.require_external_services = lambda: None
        api.grader_state = lambda **kw: dict(reachable=True, url=api.settings()["grader_url"], model="stub-model")
        before = app.read_catalogue(tmp_path)
        history = activity.history(tmp_path)
        monkeypatch.setattr(activity, "commit", restore_disputed_page)
        with pytest.raises(app.ApiError, match="original") as err:
            api.ai_grade_card(OWNER)
        assert err.value.status == 409 and path.read_bytes() == payload
        assert app.read_catalogue(tmp_path) == before
        assert activity.history(tmp_path) == history
        monkeypatch.setattr(activity, "commit", commit)
        path.unlink()
        api.ai_grade_card(OWNER)
        assert _by_id(tmp_path)[OWNER]["ai_grade"] == "8"


@pytest.mark.parametrize("linked", [False, True])
def test_manual_identity_cannot_retire_a_page_dispute(tmp_path, linked):
    cid = OWNER if linked else SUBJECT
    path, _ = (suspended_dispute if linked else make_unread)(tmp_path)
    changes = {"player": "EDITED PLAYER"} if linked else READING
    with closing(_open_app(tmp_path)) as api:
        before = app.read_catalogue(tmp_path)
        assert cid in identify_media.disputed_pages(tmp_path, before[1])
        with pytest.raises(app.ApiError, match="original") as error:
            api.update_card(cid, changes)
        assert error.value.status == 409
        assert app.read_catalogue(tmp_path) == before
        if not linked:
            entry = next(i for i in api.state()["identity_queue"]["items"] if i["card_id"] == cid)
            assert entry["page_dispute"] and not entry["can_read"]
        path.unlink()
        api.update_card(cid, changes)
        assert _by_id(tmp_path)[cid]["player"] == changes["player"]


@pytest.mark.parametrize("route", ["identity", "miscut"])
def test_new_page_dispute_rolls_back_local_guide_and_edit(tmp_path, monkeypatch, route):
    cid, seed = (OWNER, suspended_dispute) if route == "miscut" else (SUBJECT, make_unread)
    path, restored = seed(tmp_path, delayed=True)
    commit = activity.commit
    fired = []

    def change_pages(*args, **kwargs):
        path.write_bytes(restored)
        fired.append(True)
        return commit(*args, **kwargs)

    with closing(_open_app(tmp_path)) as api:
        if route == "miscut":
            api.update_card(cid, {"miscut": miscut.MARKED})
        before = app.read_catalogue(tmp_path)
        assert not _by_id(tmp_path)[cid]["price_ungraded"]
        monkeypatch.setattr(activity, "commit", change_pages)
        with pytest.raises(app.ApiError, match="original") as error:
            api.update_card(cid, {"miscut": ""} if route == "miscut" else READING)
        assert error.value.status == 409 and fired
        assert cid in identify_media.disputed_pages(tmp_path, before[1])
        assert app.read_catalogue(tmp_path) == before


@pytest.mark.parametrize("via", ["direct", "linked"])
def test_later_and_resume_do_not_confirm_disputed_identity(tmp_path, via):
    if via == "linked":
        suspended_dispute(tmp_path)
    else:
        make_unread(tmp_path)
    with closing(_open_app(tmp_path)) as api:
        before = app.read_catalogue(tmp_path)
        for action in ("later", "resume"):
            item = next(i for i in api.state()["home"]["inbox"]["items"] if i["card_id"] == SUBJECT)
            assert item["later"] == (action == "resume")
            inbox.update(api, dict(action=action, card_id=SUBJECT, version=item["version"],
                                   library_key=dashboard.source(tmp_path)["key"]))
            assert app.read_catalogue(tmp_path) == before
            assert evidence_checks.problem(tmp_path, before[1], SUBJECT, grading=True) == "pair"


def test_suspended_owner_never_exports_a_disputed_price_or_grade(tmp_path):
    path, data = suspended_dispute(tmp_path, delayed=True)
    prices.price_library(tmp_path, redo=True)
    assert _by_id(tmp_path)[OWNER]["price_ungraded"] == "1.00"
    path.write_bytes(data)
    rows = app.read_catalogue(tmp_path)[1]
    for grading in (False, True):
        holds = evidence_checks.holds(tmp_path, rows, grading=grading)
        assert holds[OWNER] == holds[PEER] == "pair" and CLEAN not in holds
        assert evidence_checks.problem(tmp_path, rows, OWNER, grading=grading) == "pair"
    with closing(_open_app(tmp_path)) as api:
        # A non-identity change remains available and returns the same holds as the full state.
        result = api.update_card(OWNER, {"kept_apart": "yes"})
        owner = next(c for c in api.state()["cards"] if c["card_id"] == OWNER)
        for card in (result, owner):
            assert card["price_unconfirmed"] and not card.get("price_ungraded") and not card.get("scan_grade")
        before = app.read_catalogue(tmp_path)
        with pytest.raises(app.ApiError):
            api.measure_card(OWNER)
        assert app.read_catalogue(tmp_path) == before
        assert _by_id(tmp_path)[OWNER]["price_ungraded"] == "1.00"
        path.unlink()
        restored = api.update_card(OWNER, {"kept_apart": ""})
        assert restored["price_ungraded"] == "1.00" and not restored.get("price_unconfirmed")
        assert api.measure_card(OWNER)["scan_grade"]


def test_deferring_only_hides_the_current_page_dispute(tmp_path):
    path, _ = make_unread(tmp_path)
    with closing(_open_app(tmp_path)) as api:
        def issue():
            return next(i for i in api.state()["identity_queue"]["items"] if i["card_id"] == SUBJECT)

        assert issue()["page_dispute"]
        inbox_item = next(i for i in api.state()["home"]["inbox"]["items"] if i["card_id"] == SUBJECT)
        inbox.update(api, dict(action="later", card_id=SUBJECT, version=inbox_item["version"],
                               library_key=dashboard.source(tmp_path)["key"]))
        assert issue()["status"] == "later" and not issue()["can_read"]
        path.unlink()
        assert not issue().get("page_dispute") and issue()["status"] != "later"


def _owner_issue(api):
    return next((item for item in api.state()["home"]["inbox"]["items"] if item["card_id"] == OWNER), None)


def test_identified_owner_later_belongs_to_the_exact_partner_evidence(tmp_path):
    path, data = suspended_dispute(tmp_path)
    with closing(_open_app(tmp_path)) as api:
        item = _owner_issue(api)
        assert item["kind"] == "pair" and not item["later"]
        req = dict(action="later", card_id=OWNER, version=item["version"],
                   library_key=dashboard.source(tmp_path)["key"])
        inbox.update(api, req)
        assert _owner_issue(api)["later"]
    with closing(_open_app(tmp_path)) as api:
        assert _owner_issue(api)["later"]
        path.unlink()
        assert _owner_issue(api) is None
        path.write_bytes(data)
        reopened = _owner_issue(api)
        assert reopened["kind"] == "pair" and not reopened["later"]
        assert reopened["version"] != item["version"]
        with pytest.raises(app.ApiError) as err:
            inbox.update(api, req)
        assert err.value.status == 409
        inbox.update(api, req | {"version": reopened["version"]})
        assert _owner_issue(api)["later"]


def test_restoring_a_disputed_page_during_deferral_never_hides_the_new_issue(tmp_path, monkeypatch):
    path, data = suspended_dispute(tmp_path)
    with closing(_open_app(tmp_path)) as api:
        item = _owner_issue(api)
        req = dict(action="later", card_id=OWNER, version=item["version"],
                   library_key=dashboard.source(tmp_path)["key"])
        commit = catalogue.commit_review
        changed = []

        def restore_page(*args, **kwargs):
            if kwargs.get("before_commit"):
                path.unlink()
                path.write_bytes(data)
                changed.append(True)
            return commit(*args, **kwargs)

        monkeypatch.setattr(catalogue, "commit_review", restore_page)
        with pytest.raises(app.ApiError) as err:
            inbox.update(api, req)
        assert err.value.status == 409 and changed
        assert not catalogue.review_data(tmp_path, "SELECT * FROM inbox_later")
        assert not _owner_issue(api)["later"]
