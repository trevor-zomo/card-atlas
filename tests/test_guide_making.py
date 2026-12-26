"""The library opens without waiting for its complete set lists and prices, and tells of them when they are there."""

import subprocess
import threading

import pytest

pytest.importorskip("cv2")

from card_grading import app, offline, sets  # noqa: E402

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

    def wait(folder):
        made.append(folder)
        assert go_on.wait(30)
        return export(folder)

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


def test_lists_that_cannot_be_made_do_not_keep_the_apps_asking(library, monkeypatch):
    api, asked = library, []

    def broken(folder):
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
    # no other process can be started, or it fails
    for program in ("/nowhere/python", "/usr/bin/false"):
        monkeypatch.setattr(offline.sys, "executable", program)
        assert offline.guide_export(folder)["version"] == expected["version"]
    # small lists are not worth one
    monkeypatch.setattr(offline, "APART_BYTES", 10**9)
    monkeypatch.setattr(offline.subprocess, "run", lambda *a, **kw: pytest.fail("a process for two cards"))
    assert offline.guide_export(folder)["version"] == expected["version"]
