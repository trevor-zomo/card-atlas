"""The library opens without waiting for its complete set lists and prices, and tells of them when they are there."""

import json
import subprocess
import threading

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import app, cleanup, identity_review, inbox, offline, pricedb, sets  # noqa: E402

ROSE = dict(year="1975", brand="TOPPS", card_number="320", player="PETE ROSE")
CONFLICT = dict(ROSE, status="review", identify_note="The names differ", read_front="HANK AARON", read_back="PETE ROSE",
                read_number="320")


@pytest.fixture
def library(tmp_path):
    sets.add_set(tmp_path, "1975", "Topps", ["Pete Rose #320|2.50|4|5", "Hank Aaron #1|5.00|7|8"], "test")
    app.write_catalogue(tmp_path, [], [CONFLICT | dict(card_id="box-0001", front_file="a.jpg", back_file="b.jpg")])
    app.CardApp(tmp_path).state()   # the first use of a library notes what it finds, which is a change of its own
    return app.CardApp(tmp_path)


@pytest.fixture
def slow(monkeypatch):
    """Holds the making of the lists up until the test lets it go on, and counts how often they are made."""
    go_on, export, made = threading.Event(), offline.guide_export, []

    def wait(folder, **how):
        made.append(folder)
        assert go_on.wait(30)
        return export(folder, **how)

    monkeypatch.setattr(offline, "guide_export", wait)
    monkeypatch.setattr(app, "GUIDE_WAIT_SECONDS", 0.05)
    yield go_on, made
    go_on.set()


def finish(api, go_on):
    go_on.set()
    api._guide_maker.join(30)
    assert not api._guide_maker.is_alive()


def test_a_library_opens_before_its_price_lists_are_ready_and_then_tells_of_them(library, slow):
    api, (go_on, made) = library, slow
    first = api.state()
    assert first["guide_version"] == "" and len(first["cards"]) == 1
    # nothing is new for whoever asks meanwhile, and the lists are made once
    again = api.state()
    assert again["guide_version"] == "" and len(made) == 1
    assert api.jobs_view()["revision"] == again["jobs"]["revision"] == first["jobs"]["revision"]
    finish(api, go_on)
    revision = api.jobs_view()["revision"]
    assert revision != first["jobs"]["revision"]
    ready = api.state()
    assert ready["guide_version"] == api.guide()[1] != ""
    # that is told once: a page that asks for the library whenever the revision changes comes to rest
    assert api.jobs_view()["revision"] == ready["jobs"]["revision"] == revision and len(made) == 1


def test_new_prices_leave_the_last_lists_in_use_until_theirs_are_ready(library, slow):
    api, (go_on, _) = library, slow
    go_on.set()
    api.state()
    api._guide_maker.join(30)
    before = api.state()
    assert before["guide_version"]
    go_on.clear()
    sets.add_set(api.library, "1976", "Topps", ["Hank Aaron #1|9.00|12|13"], "test")
    meanwhile = api.state()
    assert meanwhile["guide_version"] == before["guide_version"]
    assert meanwhile["jobs"]["revision"] != before["jobs"]["revision"]
    finish(api, go_on)
    after = api.state()
    assert after["guide_version"] not in ("", before["guide_version"])
    assert after["jobs"]["revision"] == api.jobs_view()["revision"] != meanwhile["jobs"]["revision"]


def test_what_the_lists_say_of_a_card_follows_when_they_are_ready(library, slow):
    api, (go_on, _) = library, slow

    def reasons():
        return [item["reason"] for item in api.state()["scan_repairs"] if item["kind"] == "pair"]

    first, = reasons()
    finish(api, go_on)
    ready, = reasons()
    assert "Front name matches #1" in ready and "Front name matches" not in first


def test_a_card_that_waits_for_a_decision_does_not_make_the_library_wait(library, slow):
    api, (go_on, _) = library, slow
    cards = [dict(card_id=f"box-000{n}", batch="box", scanned_at="2026-12-01T10:00:00",
                  front_file=f"front-{n}.jpg", back_file=f"back-{n}.jpg") for n in range(1, 9)]
    for card in cards[:-1]:
        card.update(ROSE, card_code="1975-TOPPS-320-ROSE")
    # The draft is tied to the exact pair on disk even while the set lists are loading.
    for side, color in (("front", "blue"), ("back", "orange")):
        Image.new("RGB", (450, 630), color).save(api.library / cards[-1][side + "_file"])
    app.write_catalogue(api.library, [], cards)
    printed = dict(front="PETE ROSE", back="TOTAL BASES", number="320")
    assert api.state()["home"]["cleanup"]["current"] is None
    identity_review.decide(api, dict(action="stage", card_id="box-0008", suggestions=[ROSE],
                                     version=api.state()["identity_queue"]["items"][0]["version"],
                                     reading=ROSE | {"evidence": printed}))
    shown = api.state()["home"]["cleanup"]["current"]
    assert shown["card_id"] == "box-0008" and "clue" not in shown
    finish(api, go_on)
    assert api.state()["home"]["cleanup"]["current"]["clue"] == ROSE


def test_lists_that_come_in_are_not_a_change_on_another_screen(library, slow, monkeypatch):
    api, (go_on, _) = library, slow
    app.write_catalogue(api.library, [], [
        CONFLICT | dict(card_id="box-0001", front_file="a.jpg", back_file="b.jpg", read_front="CINCINNATI REDS"),
        CONFLICT | dict(card_id="box-0002", front_file="c.jpg", back_file="d.jpg")])
    first = api.state()["home"]
    finish(api, go_on)
    ready = api.state()["home"]
    # the lists know both names of the second card, which comes first from then on
    assert (first["cleanup"]["current"]["card_id"], ready["cleanup"]["current"]["card_id"]) == ("box-0001", "box-0002")
    # what was on the page before that can still be answered
    assert cleanup.update(api, dict(action="start", version=first["cleanup"]["version"]))["cleanup"]["active"]
    shown = next(item for item in first["inbox"]["items"] if item["card_id"] == "box-0002")
    inbox.update(api, dict(action="later", card_id="box-0002", version=shown["version"],
                           library_key=first["source"]["key"]))
    # and what was put off stays put off while the lists are made again
    go_on.clear()
    api = app.CardApp(api.library)
    after = api.state()
    assert after["guide_version"] == ""
    assert [item["later"] for item in after["home"]["inbox"]["items"]] == [False, True]
    # nor does a step that is taken meanwhile wait for them
    monkeypatch.setattr(api, "guide", lambda: pytest.fail("waits for the lists"))
    assert cleanup.update(api, dict(action="skip", version=after["home"]["cleanup"]["version"]))["cleanup"]["skipped"]
    put_off = after["home"]["inbox"]["items"][1]
    inbox.update(api, dict(action="resume", card_id=put_off["card_id"], version=put_off["version"],
                           library_key=first["source"]["key"]))


@pytest.mark.parametrize("apart_from", [1, 10**9])
def test_the_lists_are_made_without_the_lock_of_the_library(library, monkeypatch, apart_from):
    """Whoever holds that lock may wait for the lists. Both would wait for each other, and the whole app with them."""
    api, export = library, offline.guide_export
    making, held = threading.Event(), threading.Event()

    def edited_meanwhile(folder, **how):
        making.set()
        assert held.wait(20)
        with open(folder / pricedb.GUIDE_FILE, "a") as f:
            f.write("1975,TOPPS,2,JOHNNY BENCH,3.00\n")
        return export(folder, **how)

    def hold():
        assert making.wait(20)
        with api.lock:
            held.set()
            answers.append(api.guide()[1])

    monkeypatch.setattr(offline, "APART_BYTES", apart_from)
    monkeypatch.setattr(offline, "guide_export", edited_meanwhile)
    answers = []
    threads = [threading.Thread(target=job, daemon=True) for job in (hold, api.guide)]
    for thread in threads:
        thread.start()
    threads[0].join(20)
    assert len(answers) == 1
    assert answers[0] == api.guide()[1]


def test_lists_that_cannot_be_made_do_not_keep_the_apps_asking(library, monkeypatch):
    api, asked = library, []

    def broken(folder, **how):
        asked.append(folder)
        raise app.pricedb.PriceDbError("prices.db is damaged")

    monkeypatch.setattr(offline, "guide_export", broken)
    first, second = api.state(), api.state()
    assert first["guide_version"] == second["guide_version"] == "" and len(asked) == 2
    assert first["jobs"]["revision"] == second["jobs"]["revision"] == api.jobs_view()["revision"]


def test_large_lists_are_made_by_a_process_of_their_own_and_without_it_here(library, monkeypatch):
    folder, export, run = library.library, offline._export, subprocess.run
    expected = export(folder)
    results = []

    def noted(*args, **kwargs):
        results.append(run(*args, **kwargs))
        return results[-1]

    monkeypatch.setattr(offline, "APART_BYTES", 1)
    monkeypatch.setattr(offline.subprocess, "run", noted)
    with monkeypatch.context() as patch:
        patch.setattr(offline, "_export", lambda _: pytest.fail("made in the app's own process"))
        apart = offline.guide_export(folder)
    assert len(results) == 1 and apart | {"made_at": ""} == expected | {"made_at": ""}
    with monkeypatch.context() as patch:
        # The HTTP response can reuse the worker's compact JSON. A truncated
        # transfer must fall back to a local export before the cache sees it.
        patch.setattr(offline, "_export", lambda _: pytest.fail("decoded in the app's own process"))
        data, version = offline.guide_export(folder, encoded=True)
        assert version == expected["version"]
        decoded = json.loads(data)
        assert decoded | {"made_at": ""} == expected | {"made_at": ""}
        assert data == json.dumps(decoded, separators=(",", ":")).encode()
    with monkeypatch.context() as patch:
        cut = subprocess.CompletedProcess([], 0, stdout=results[-1].stdout[:-1])
        patch.setattr(offline.subprocess, "run", lambda *a, **kw: cut)
        data, version = offline.guide_export(folder, encoded=True)
        assert version == expected["version"] and json.loads(data)["sets"] == expected["sets"]
    # no other process can be started, or it fails
    for program in ("/nowhere/python", "/usr/bin/false"):
        monkeypatch.setattr(offline.sys, "executable", program)
        assert offline.guide_export(folder)["version"] == expected["version"]
    # small lists are not worth one
    monkeypatch.setattr(offline, "APART_BYTES", 10**9)
    monkeypatch.setattr(offline.subprocess, "run", lambda *a, **kw: pytest.fail("a process for two cards"))
    assert offline.guide_export(folder)["version"] == expected["version"]


def test_repeated_printing_labels_keep_the_full_qualification_and_do_not_share_mutable_names():
    entry = {"player": "José Pérez #88 [Blue /25]", "card_number": "88"}
    words, qualification = pricedb.guide_label(entry)
    assert (words, qualification) == (["JOSE", "PEREZ"], "(BLUE /25)")
    words.clear()
    assert pricedb.guide_label(entry) == (["JOSE", "PEREZ"], "(BLUE /25)")
    assert pricedb.printing_label("José Pérez [Blue /50]") == (["JOSE", "PEREZ"], "(BLUE /50)")


def test_large_guide_cache_survives_restart_but_never_masks_source_edits(library, monkeypatch, tmp_path):
    from card_grading import checklist_search, guide_cache

    root = tmp_path / "cache"
    monkeypatch.setenv("CARD_ATLAS_CACHE", str(root))
    monkeypatch.setattr(guide_cache, "MIN_BYTES", 1)
    folder = library.library
    data, version = library.guide()
    assert isinstance(data, guide_cache.Guide)
    index = checklist_search.Index(data)
    expected = checklist_search.candidates(index, {}, {}, {}, "", "#320")
    assert expected[0]["ungraded"] == "2.50"
    with monkeypatch.context() as patch:
        patch.setattr(offline, "guide_export", lambda *a, **kw: pytest.fail("re-exported a current guide"))
        patch.setattr(checklist_search, "_normalize", lambda *a: pytest.fail("renormalized a current index"))
        restored, same = app.CardApp(folder).guide()
        assert (restored, same) == (data, version)
        rebuilt = checklist_search.Index(restored)
        assert rebuilt.by_key == index.by_key and rebuilt.by_name == index.by_name
        assert checklist_search.candidates(rebuilt, {}, {}, {}, "", "#320") == expected
    # A truncated index and damaged guide are both disposable.
    data.index_path.write_bytes(b"broken")
    assert checklist_search.Index(data).by_key == index.by_key
    path = data.index_path.with_suffix(".guide")
    path.write_bytes(path.read_bytes()[:-1] + b"!")
    recovered, same = app.CardApp(folder).guide()
    assert same == version and recovered.endswith(b"}")
    sets.add_set(folder, "1976", "Topps", ["Hank Aaron #1|9.00|12|13"], "test")
    changed, new_version = app.CardApp(folder).guide()
    assert new_version != version
    choices = checklist_search.candidates(checklist_search.Index(changed), {}, {}, {}, "", "1976 #1")
    assert choices[0]["ungraded"] == "9.00"
    # A file in place of the cache directory must not make the app unusable.
    blocked = root / "not-a-directory"
    blocked.write_text("keep")
    monkeypatch.setenv("CARD_ATLAS_CACHE", str(blocked))
    uncached, same = app.CardApp(folder).guide()
    assert same == new_version and checklist_search.Index(uncached).by_key == checklist_search.Index(changed).by_key
    assert blocked.read_text() == "keep"
