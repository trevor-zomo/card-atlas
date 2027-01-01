"""A server-side dispute must stop a pending copy match, even when the name matches exactly."""

import copy

import pytest
from PIL import Image

from card_grading import activity, app, duplicates, identify_media, identity_drafts, match_evidence
from test_device_review import payload, post, rows, snapshot
from test_local_reader import PAIR, answer, wait
from test_local_rescan_reader import body, details, send
from test_local_rescan_reader import prepared as rescan_service
from test_local_rescan_reader import service as device_service

prepared = rescan_service
service = device_service

DISPUTES = (match_evidence.PAIR_DISPUTED, match_evidence.SPORT_CONFLICT, match_evidence.WRONG_NUMBER)


@pytest.mark.parametrize("warning", DISPUTES)
def test_server_retains_local_disagreement_without_adopting_identity(prepared, monkeypatch, warning):
    api = prepared
    reply = copy.deepcopy(PAIR)
    if warning == match_evidence.SPORT_CONFLICT:
        reply["reading"]["player_position"] = "Goaltender"
    if warning == match_evidence.WRONG_NUMBER:
        reply["verified_number"] = "321"
    answer(monkeypatch, "dispute" if warning == match_evidence.PAIR_DISPUTED else "identify", reply)
    before = snapshot(api)
    request = body(api)
    assert send(api, request)[0] == 200
    job = wait(api)
    first, target, scan = rows(api)
    assert job.card_ids == ["C"] and "review" in job.message.lower(), (job.message, job.log)
    assert scan["second_look"] == duplicates.SECOND_LOOK_REVIEW and scan["read_warning"] == warning
    assert scan["identify_note"] == warning and scan["read_number"] == "320"
    assert not any(scan.get(field) for field in ("card_code", "price_ungraded", "duplicate", "same_as"))
    assert scan["rescan_target"] == "B" and not details(api).get("local_read_version")
    assert {activity.version(first), activity.version(target)} == {activity.version(r) for r in before[0][:2]}
    assert snapshot(api)[3] == before[3]
    assert identity_drafts.records(api.library)["C"]["reading"]["read_warning"] == warning
    assert send(api, request)[0] == 409


@pytest.mark.parametrize("warning", DISPUTES)
def test_explicit_conflicting_label_from_the_local_reader_holds_only_the_rescan(prepared, warning, monkeypatch):
    api = prepared
    reply = copy.deepcopy(PAIR)
    reply["reading"]["evidence"].update(warning=warning, sure=False)
    reply["reading"]["identify_note"] = warning
    answer(monkeypatch, "review", reply)
    before = [activity.version(r) for r in rows(api)[:2]]
    assert send(api, body(api))[0] == 200
    assert wait(api).card_ids == ["C"]
    first, target, scan = rows(api)
    assert before == [activity.version(first), activity.version(target)]
    assert scan["second_look"] == duplicates.SECOND_LOOK_REVIEW and scan["read_warning"] == warning
    assert not scan["card_code"] and not scan["price_ungraded"] and not scan["same_as"]


@pytest.mark.parametrize("warning", DISPUTES)
def test_a_device_cannot_create_a_pair_dispute_from_a_warning_alone(prepared, warning):
    api = prepared
    proposed = payload(api, "C") | copy.deepcopy(PAIR)
    proposed["reading"]["evidence"].update(warning=warning, sure=False)
    before = snapshot(api)
    assert post(api, proposed, "C")[0] == 400
    assert snapshot(api) == before


@pytest.mark.parametrize("problem", ["linked owner", "changed repeat", "disputed page", "redirect"])
@pytest.mark.parametrize("decision", ["identify", "dispute"])
def test_local_read_requires_intact_comparison_group_at_commit(prepared, monkeypatch, problem, decision):
    api = prepared
    columns, cards = app.read_catalogue(api.library)
    first, target, _ = cards
    peer = dict(target, card_id="R", scanned_at="R", duplicate=duplicates.RESCAN, same_as="B")
    for side, color in (("front", "blue"), ("back", "green")):
        name = f"images/R-{side}.jpg"
        Image.new("RGB", (180, 280), color).save(api.library / name)
        peer[f"{side}_file"] = name
    app.write_catalogue(api.library, columns, [*cards, peer])
    proposed = body(api)
    before = snapshot(api)[:3]
    original = identify_media.disputed_pages
    event = activity._event
    fired = []

    def late_change(*args, **kwargs):
        event(*args, **kwargs)
        if problem == "redirect":
            path = api.library / target["front_file"]
            other = api.library / "copy.jpg"
            other.write_bytes(path.read_bytes())
            path.unlink()
            path.symlink_to(other)
        elif problem == "linked owner":
            path = api.library / peer["back_file"]
            path.unlink()
            path.hardlink_to(api.library / first["back_file"])
        elif problem == "changed repeat":
            (api.library / peer["back_file"]).write_bytes(b"replaced repeat")
        else:
            monkeypatch.setattr(identify_media, "disputed_pages", lambda *a, **kw: original(*a, **kw) | {"B"})
        fired.append(True)

    answer(monkeypatch, decision)
    monkeypatch.setattr(activity, "_event", late_change)
    assert send(api, proposed)[0] == 200
    job = wait(api)
    assert fired and not job.card_ids, (job.message, job.log)
    assert snapshot(api)[:3] == before
