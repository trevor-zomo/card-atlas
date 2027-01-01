"""NAS publish tests use a disposable library, with no network or external services."""
import contextlib
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

from card_grading import app, capture, catalogue, pricedb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import library_snapshot as snapshot  # noqa: E402


def test_snapshot_checks_blank_extension_fields_without_rewriting_older_cards(tmp_path):
    source, out = tmp_path / "box", tmp_path / "staging"
    out.mkdir()
    capture.write_catalogue(source / "cards.csv", ["card_id"], [{"card_id": "a"}, {"card_id": "b"}])
    catalogue.upsert_card(source, {"card_id": "b", "note": "new column"})
    snapshot.prepare(source, out)
    stage = out / source.name
    assert not (source / "cards.csv").exists()
    snapshot.verify(stage)
    # A changed cell still fails even if the file inventory itself checks out.
    sheet = stage / "cards.csv"
    sheet.write_text(sheet.read_text().replace("a,\n", "a,unexpected\n"))
    (stage / snapshot.MANIFEST).write_text(json.dumps(snapshot.revision(stage)))
    with pytest.raises(ValueError, match="Catalogue backup and CSV disagree"):
        snapshot.verify(stage)


def test_snapshot_detects_modified_destination_and_broken_transfer(tmp_path):
    source = tmp_path / "box"
    out = tmp_path / "staging"
    out.mkdir()
    live = out / "live"
    live.mkdir()
    capture.write_catalogue(source / "cards.csv", ["card_id"], [{"card_id": "a"}])
    snapshot.prepare(source, out)
    stage = out / "box"
    (live / "independent.jpg").write_bytes(b"local")
    with pytest.raises(ValueError, match="independent edits"):
        snapshot.promote(stage, live, lambda: None, lambda: None)
    assert (live / "independent.jpg").read_bytes() == b"local"
    (stage / "cards.csv").write_bytes(b"")
    with pytest.raises(ValueError, match="checksums"):
        snapshot.verify(stage)


@pytest.mark.parametrize(("unreadable", "other"), [
    (pricedb.GUIDE_FILE, pricedb.CHECKLIST_FILE), (pricedb.CHECKLIST_FILE, pricedb.GUIDE_FILE)])
def test_a_price_list_that_cannot_be_read_goes_along_as_it_is(tmp_path, capsys, unreadable, other):
    source, out = tmp_path / "box", tmp_path / "staging"
    out.mkdir()
    capture.write_catalogue(source / "cards.csv", ["card_id"], [{"card_id": "a"}])
    lines = "year,brand,card_number,player\n1975,TOPPS,1,JOS\u00c9\n"
    (source / unreadable).write_bytes(lines.encode("latin-1"))
    (source / other).write_text(lines, encoding="utf-8")
    snapshot.prepare(source, out)
    assert f"{source / unreadable} cannot be read" in capsys.readouterr().out
    assert (out / "box" / unreadable).read_bytes() == lines.encode("latin-1")
    # and the app that opens the copy, which takes in the other list, changes nothing of it
    app.CardApp(out / "box", "", "").state()
    snapshot.settle(out / "box")
    assert snapshot.revision(out / "box") == json.loads((out / "box" / snapshot.MANIFEST).read_text())


def test_cancelled_start_rolls_back_both_directories(tmp_path, monkeypatch):
    source = tmp_path / "box"
    out = tmp_path / "staging"
    out.mkdir()
    live = out / "live"
    live.mkdir()
    capture.write_catalogue(source / "cards.csv", ["card_id"], [{"card_id": "new"}])
    snapshot.prepare(source, out)
    stage = out / "box"
    (live / "old").write_bytes(b"previous")
    (live / snapshot.MANIFEST).write_text(json.dumps(snapshot.revision(live)))

    def swap(a, b):
        tmp = out / "temp"
        a.rename(tmp)
        b.rename(a)
        tmp.rename(b)

    def start():
        if (live / "cards.csv").exists():
            raise InterruptedError

    monkeypatch.setattr(snapshot, "exchange", swap)
    with pytest.raises(InterruptedError):
        snapshot.promote(stage, live, lambda: None, start)
    assert (live / "old").read_bytes() == b"previous"
    assert snapshot.verify(stage)


def test_a_library_can_be_synced_again_when_the_app_has_only_opened_it(tmp_path, monkeypatch):
    source, live = tmp_path / "box", tmp_path / "nas" / "my_cards"
    live.parent.mkdir()
    card = {"card_id": "a", "front_file": "a.jpg", "year": "1989", "brand": "Topps", "card_number": "10", "player": ""}
    capture.write_catalogue(source / "cards.csv", list(card), [card])
    (source / "a.jpg").write_bytes(b"scan")
    (source / pricedb.GUIDE_FILE).write_text("year,brand,card_number,player,price_ungraded\n1989,TOPPS,10,A,1.50\n")

    def swap(a, b):
        a.rename(tmp_path / "temp")
        b.rename(a)
        (tmp_path / "temp").rename(b)

    def sync(name):
        """As scripts/deploy_nas.sh does it: rsync may leave a file's time in whole seconds only."""
        snapshot.prepare(source, tmp_path / name)
        for path in (tmp_path / name / "box").iterdir():
            os.utime(path, (int(path.stat().st_mtime),) * 2)
        stage = live.parent / f".library.{name}"
        (tmp_path / name / "box").rename(stage)
        snapshot.promote(stage, live, lambda: None, lambda: None)

    monkeypatch.setattr(snapshot, "exchange", swap)
    for name in ("first", "second", "third"):
        (tmp_path / name).mkdir()
    sync("first")
    nas = app.CardApp(live, "", "")
    assert [shown["card_id"] for shown in nas.state()["cards"]] == ["a"]
    assert pricedb.revision(live)
    with contextlib.closing(sqlite3.connect(live / "cards.db")) as conn:
        conn.execute("CREATE TABLE made_by_a_newer_app (note TEXT)")
    sync("second")

    nas.update_card("a", {"player": "Player B"})
    with pytest.raises(ValueError, match="independent edits"):
        sync("third")
    assert app.read_catalogue(live)[1][0]["player"] == "PLAYER B"   # and the edit is still there
