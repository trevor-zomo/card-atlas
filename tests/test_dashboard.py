"""Priorities and product counters are shared by the web, Mac and iPhone clients."""

from card_grading import activity, dashboard


def test_home_recommends_one_action_and_counts_each_identity_once(tmp_path):
    rows = [dict(card_id=str(i), batch="one" if i < 4 else "two", scanned_at=str(i // 4)) for i in range(10)]
    rows[-2]["duplicate"] = "rescan"
    rows[-1]["second_look"] = "review"
    queue = {"items": [dict(card_id=str(i), status=status, check_pair=i in (3, 4))
                       for i, status in enumerate(["review", "suggested", "review", "review", "later", "waiting"])]}
    pulls = [dict(kind="capture", priority=n, card_id=str(i)) for i, n in enumerate([0, 4, 0])]
    repairs = [dict(card_id="3", kind="pair"), dict(card_id="4", kind="pair"), dict(card_id="7", kind="missing")]
    home = dashboard.summary(tmp_path, rows, queue, pulls, None, repairs)
    assert [(t["kind"], t["count"]) for t in home["tasks"]] == [
        ("suggested", 1), ("review", 2), ("pairs", 1), ("urgent", 2),
        ("waiting", 1), ("repair", 1), ("later", 1)]
    assert home["batch"] == "one"
    assert home["boxes"] == [dict(batch="one", total=4, identified=0), dict(batch="two", total=4, identified=2)]
    assert home["recent"] == list("765432")
    pulls.append(dict(kind="match", card_id="9"))
    home = dashboard.summary(tmp_path, rows, queue, pulls, None, repairs)
    assert home["tasks"][0]["kind"] == "matches"
    session = {"current": {"card_id": "6"}}
    home = dashboard.summary(tmp_path, rows, queue, pulls, session, repairs)
    assert home["tasks"][0] == dict(kind="session", count=1, card_id="6")
    assert home["batch"] == "two" and not any(t["kind"] == "urgent" for t in home["tasks"])


def test_empty_library_and_optional_pull_list(tmp_path):
    assert dashboard.summary(tmp_path, [], {"items": []}, [], None, [])["tasks"] == []
    card = dict(card_id="one", batch="box")
    pull = dict(kind="capture", priority=3, card_id="one")
    result = dashboard.summary(tmp_path, [card], {"items": []}, [pull], None, [])
    assert result["tasks"] == [dict(kind="pull", count=1, card_id="one")]
    assert result["boxes"] == [dict(batch="box", total=1, identified=1)]


def test_sources_and_since_last_visit_totals_are_private_to_a_library(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard.socket, "gethostname", lambda: "Cards.local")
    monkeypatch.setenv("CARD_LIBRARY_LABEL", "NAS")
    a = tmp_path / "a" / "cards"
    b = tmp_path / "b" / "cards"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    first = dashboard.source(a)
    assert first["name"] == "cards" and first["label"] == "NAS" and first["host"] == "Cards"
    assert first["key"] == dashboard.source(a)["key"] != dashboard.source(b)["key"]
    monkeypatch.setattr(dashboard.socket, "gethostname", lambda: "new-container")
    assert first["key"] == dashboard.source(a)["key"]
    a.rename(a.with_name("previous"))
    a.mkdir()
    assert first["key"] != dashboard.source(a)["key"]
    a.rmdir()
    a.with_name("previous").rename(a)
    monkeypatch.setenv("CARD_LIBRARY_LABEL", "Mac")
    assert dashboard.source(a)["key"] != first["key"]
    activity.added(a, [dict(card_id=str(i), batch="a") for i in range(3)])
    info = activity.recent(a)
    assert info["added"] == 3 and info["edits"] == 0 and info["cursor"] == 1
    assert activity.recent(b) == dict(added=0, edits=0, cursor=0, items=[])
