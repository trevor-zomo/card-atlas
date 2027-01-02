"""check_rows and _check_sets must protect shared-image owners, copy groups and concurrent changes."""

from __future__ import annotations

import csv
import json
import os
import threading
from contextlib import closing
from pathlib import Path

import pytest
from PIL import Image

from card_grading import (
    acquisition_positions,
    activity,
    app,
    app_cards,
    capture,
    catalogue,
    grader,
    identify,
    identity_drafts,
    prices,
    sets,
)

SET_LINES = [
    "Tom Seaver #200|1.44|13.28|40.84",
    "Reggie Jackson #650|1.86|31.00|166.71",
    "Dave Frost #275|0.99|7.46|42.11",
    "Checklist 268-315 #647|||",
]


def _make_image(path: Path, seed: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    color = ((seed * 37) % 256, (seed * 73 + 29) % 256, (seed * 113 + 61) % 256)
    img = Image.new("RGB", (180, 252), color)
    for y in range(20, 60):
        for x in range(20, 60):
            img.putpixel((x, y), ((color[0] + x + seed) % 256, (color[1] + y) % 256, color[2]))
    img.save(path, quality=95)


def _card(root: Path, card_id: str, seed: int, *, batch: str = "Box1", number: str = "200",
          player: str = "TOM SEAVR", year: str = "1981", brand: str = "FLEER", **extra) -> dict:
    front = f"images/{batch}/{card_id}_front.jpg"
    back = f"images/{batch}/{card_id}_back.jpg"
    _make_image(root / front, seed * 2)
    _make_image(root / back, seed * 2 + 1)
    code = extra.pop("card_code", identify.card_code(year, brand, number, player))
    return {
        "card_id": card_id,
        "batch": batch,
        "position": str(seed),
        "scanned_at": "2026-12-20T10:00:00",
        "status": "ok",
        "front_file": front,
        "back_file": back,
        "year": year,
        "brand": brand,
        "card_number": number,
        "player": player,
        "team": "Cincinnati Reds",
        "player_position": "P",
        "card_code": code,
        "identify_note": "",
        "condition_grade": "8",
        "scan_grade": "8",
        "own_grade": "8",
        "price_product": prices.BY_HAND,
        "price_ungraded": "12.50",
        "note": f"note-{card_id}",
    } | extra


@pytest.fixture
def env(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected hardware, network or external model call")

    for name in ("scan_pages", "list_scanners", "find_scanner", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(identify, "_ask", forbidden)
    monkeypatch.setattr(identify, "read_card", forbidden)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)

    library = tmp_path / "library"
    library.mkdir()
    sets.add_set(library, "1981", "Fleer", SET_LINES, "fixture")
    app.save_settings(library, {"auto": False, "notify": False})
    return library


def _by_id(library: Path) -> dict[str, dict]:
    return {row["card_id"]: row for row in app.read_catalogue(library)[1]}


def _csv_by_id(library: Path) -> dict[str, dict]:
    with (library / capture.CATALOGUE_FILE).open(newline="", encoding="utf-8") as handle:
        return {row["card_id"]: row for row in csv.DictReader(handle)}


@pytest.mark.parametrize("alias", [
    "same", "dot", "parent", "hardlink", "symlink", "absolute", "kept_original", "self_pair", "equal_bytes",
])
@pytest.mark.parametrize("via", ["app", "check_rows", "cli"])
def test_shared_image_aliases_block_rewrites_while_independent_and_equal_bytes_cards_update(env, alias, via):
    target = _card(env, "Box1-0001", 1, player="TOM SEAVR")
    peer = _card(env, "Box2-0002", 2, batch="Box2", number="650", player="REGGIE JACKSN")
    clean = _card(env, "Box1-0003", 3, player="TOM SEAVR")

    target_front = env / target["front_file"]
    peer_back = env / peer["back_file"]

    if alias == "same":
        peer["back_file"] = target["front_file"]
    elif alias == "dot":
        peer["back_file"] = "./" + target["front_file"]
    elif alias == "parent":
        peer["back_file"] = f"images/Box1/../Box1/{target_front.name}"
    elif alias == "hardlink":
        peer_back.unlink()
        os.link(target_front, peer_back)
    elif alias == "symlink":
        peer_back.unlink()
        os.symlink(target_front.resolve(), peer_back)
    elif alias == "absolute":
        peer["back_file"] = str(target_front.resolve())
    elif alias == "kept_original":
        # Target's working image reserves originals/Box1/Box1-0001_front.jpg as its implicit backup.
        kept = Path("originals") / Path(target["front_file"]).relative_to("images")
        (env / kept).parent.mkdir(parents=True, exist_ok=True)
        (env / kept).write_bytes(target_front.read_bytes())
        peer["back_original"] = str(kept)
    elif alias == "self_pair":
        target["back_file"] = target["front_file"]
    else:
        assert alias == "equal_bytes"
        # Independent file/inode with identical bytes is a negative control: must NOT be held.
        peer_back.write_bytes(target_front.read_bytes())

    app.write_catalogue(env, [], [target, peer, clean])
    before = _by_id(env)
    front_bytes = target_front.read_bytes()

    if via == "app":
        with closing(app.CardApp(env, "", "")) as api:
            changed = api._check_sets(batch="Box1")
        after = _by_id(env)
    elif via == "check_rows":
        columns, rows = app.read_catalogue(env)
        changed = sets.check_rows(rows, sets.load_checklist(env), identify.load_watchlist(env),
                                  library=env, batch="Box1")
        if changed:
            app.write_catalogue(env, columns, rows)
        after = _by_id(env)
    else:
        listing = env.parent / "fleer81.txt"
        listing.write_text("\n".join(SET_LINES) + "\n", encoding="utf-8")
        sets.main(["--library", str(env), "--add", "1981", "Fleer", "--list", str(listing), "--source", "cli"])
        after = _by_id(env)
        changed = sum(after[cid] != before[cid] for cid in before)

    # Positive control: clean card always receives the checklist correction.
    assert after["Box1-0003"]["player"] == "TOM SEAVER"
    assert after["Box1-0003"]["card_code"] == "1981-FLEER-200-SEAVER"
    assert after["Box1-0003"]["team"] == "Reds"
    assert after["Box1-0003"]["player_position"] == "Pitcher"
    assert target_front.read_bytes() == front_bytes

    if alias == "equal_bytes":
        # Negative control: separate files with equal bytes are NOT shared images.
        assert after["Box1-0001"]["player"] == "TOM SEAVER"
        assert after["Box1-0001"]["card_code"] == "1981-FLEER-200-SEAVER"
        if via == "cli":
            assert after["Box2-0002"]["player"] == "REGGIE JACKSON"
            assert changed == 3
        else:
            assert after["Box2-0002"] == before["Box2-0002"]
            assert changed == 2
    else:
        # Shared-image target (and peer, except self_pair where peer is independent) must not change.
        assert after["Box1-0001"] == before["Box1-0001"]
        assert after["Box1-0001"]["condition_grade"] == "8"
        assert after["Box1-0001"]["price_ungraded"] == "12.50"
        if alias == "self_pair" and via == "cli":
            assert after["Box2-0002"]["player"] == "REGGIE JACKSON"
            assert changed == 2
        else:
            assert after["Box2-0002"] == before["Box2-0002"]
            assert changed == 1

    # Recovery control: once the shared image is replaced with an independent file, checking works again.
    if alias != "equal_bytes" and via == "app":
        columns, rows = app.read_catalogue(env)
        for row in rows:
            if row["card_id"] == "Box1-0001":
                row["back_file"] = "images/Box1/Box1-0001_back.jpg"
                _make_image(env / row["back_file"], 91)
            if row["card_id"] == "Box2-0002":
                row["back_file"] = "images/Box2/Box2-0002_back.jpg"
                row["back_original"] = ""
                if (env / row["back_file"]).is_symlink() or (env / row["back_file"]).exists():
                    (env / row["back_file"]).unlink()
                _make_image(env / row["back_file"], 92)
        app.write_catalogue(env, columns, rows)
        with closing(app.CardApp(env, "", "")) as api:
            assert api._check_sets() == 2
        recovered = _by_id(env)
        assert recovered["Box1-0001"]["player"] == "TOM SEAVER"
        assert recovered["Box2-0002"]["player"] == "REGGIE JACKSON"


def test_in_memory_check_rows_without_library_blocks_lexical_shared_paths():
    checklist = sets.Checklist([
        {"year": "1981", "brand": "FLEER", "card_number": "200", "player": "TOM SEAVER"},
    ])
    shared_a = {
        "card_id": "A", "batch": "Box1", "year": "1981", "brand": "FLEER", "card_number": "200",
        "player": "TOM SEAVR", "card_code": "1981-FLEER-200-SEAVR", "identify_note": "",
        "front_file": "images/Box1/a.jpg", "back_file": "images/Box1/a_back.jpg",
    }
    shared_b = {
        "card_id": "B", "batch": "Box1", "year": "1981", "brand": "FLEER", "card_number": "200",
        "player": "TOM SEAVR", "card_code": "1981-FLEER-200-SEAVR", "identify_note": "",
        "front_file": "images/Box1/b.jpg", "back_file": "./images/Box1/a.jpg",
    }
    clean_c = {
        "card_id": "C", "batch": "Box1", "year": "1981", "brand": "FLEER", "card_number": "200",
        "player": "TOM SEAVR", "card_code": "1981-FLEER-200-SEAVR", "identify_note": "",
        "front_file": "images/Box1/c.jpg", "back_file": "images/Box1/c_back.jpg",
    }
    before_a, before_b = shared_a.copy(), shared_b.copy()
    assert sets.check_rows([shared_a, shared_b, clean_c], checklist) == 1
    assert shared_a == before_a
    assert shared_b == before_b
    assert clean_c["player"] == "TOM SEAVER" and clean_c["card_code"] == "1981-FLEER-200-SEAVER"


@pytest.mark.parametrize("topology", [
    "direct_rescan_shared",
    "direct_original_shared",
    "chain_leaf_shared",
    "chain_root_shared",
    "sibling_rescan_shared",
    "cycle_shared",
    "dangling_chain_shared",
    "suspended_transfer_shared",
    "cross_box_chain_shared",
])
def test_indirectly_linked_rescan_copy_groups_are_completely_held(env, monkeypatch, topology):
    monkeypatch.setattr(app_cards, "remeasure_groups", lambda *a, **kw: pytest.fail("Should not remeasure held group"))

    clean = _card(env, "Box1-0099", 99, player="TOM SEAVR")
    outsider = _card(env, "Box3-0050", 50, batch="Box3", number="650", player="REGGIE JACKSN")

    if topology == "direct_rescan_shared":
        orig = _card(env, "Box1-0001", 1, player="TOM SEAVR")
        r1 = _card(env, "Box1-0002", 2, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0001")
        outsider["back_file"] = r1["front_file"]
        group_rows = [orig, r1]
    elif topology == "direct_original_shared":
        orig = _card(env, "Box1-0001", 1, player="TOM SEAVR")
        r1 = _card(env, "Box1-0002", 2, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0001")
        outsider["back_file"] = orig["front_file"]
        group_rows = [orig, r1]
    elif topology == "chain_leaf_shared":
        # Two-hop chain: R2 -> R1 -> O. R2 shares an image with outsider; O and R1 have independent files.
        orig = _card(env, "Box1-0001", 1, player="TOM SEAVR")
        r1 = _card(env, "Box1-0002", 2, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0001")
        r2 = _card(env, "Box1-0003", 3, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0002")
        outsider["back_file"] = "./" + r2["front_file"]
        group_rows = [orig, r1, r2]
    elif topology == "chain_root_shared":
        orig = _card(env, "Box1-0001", 1, player="TOM SEAVR")
        r1 = _card(env, "Box1-0002", 2, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0001")
        r2 = _card(env, "Box1-0003", 3, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0002")
        outsider["back_file"] = orig["front_file"]
        group_rows = [orig, r1, r2]
    elif topology == "sibling_rescan_shared":
        # R1 and R2 both rescan O; R1 shares an image with outsider; R2 is indirectly linked via O.
        orig = _card(env, "Box1-0001", 1, player="TOM SEAVR")
        r1 = _card(env, "Box1-0002", 2, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0001")
        r2 = _card(env, "Box1-0003", 3, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0001")
        outsider["back_file"] = r1["front_file"]
        group_rows = [orig, r1, r2]
    elif topology == "cycle_shared":
        a = _card(env, "Box1-0001", 1, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0002")
        b = _card(env, "Box1-0002", 2, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0001")
        c = _card(env, "Box1-0003", 3, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0002")
        outsider["back_file"] = c["front_file"]
        group_rows = [a, b, c]
    elif topology == "dangling_chain_shared":
        r1 = _card(env, "Box1-0002", 2, player="TOM SEAVR", duplicate="rescan", same_as="Deleted-0001")
        r2 = _card(env, "Box1-0003", 3, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0002")
        outsider["back_file"] = r1["front_file"]
        group_rows = [r1, r2]
    elif topology == "suspended_transfer_shared":
        orig = _card(env, "Box1-0001", 1, player="TOM SEAVR")
        moved = json.dumps(["Box1-0001", [{"own_grade": "8"}]])
        r1 = _card(env, "Box1-0002", 2, player="TOM SEAVR", second_look="review",
                   rescan_target="Box1-0001", rescan_moved=moved)
        outsider["back_file"] = r1["front_file"]
        group_rows = [orig, r1]
    else:
        assert topology == "cross_box_chain_shared"
        orig = _card(env, "Box1-0001", 1, batch="Box1", player="TOM SEAVR")
        r1 = _card(env, "Box1-0002", 2, batch="Box1", player="TOM SEAVR", duplicate="rescan", same_as="Box1-0001")
        r2 = _card(env, "Box2-0003", 3, batch="Box2", player="TOM SEAVR", duplicate="rescan", same_as="Box1-0002")
        outsider["back_file"] = r2["front_file"]
        group_rows = [orig, r1, r2]

    app.write_catalogue(env, [], [*group_rows, outsider, clean])
    before = _by_id(env)

    batch = "Box1" if topology == "cross_box_chain_shared" else None
    with closing(app.CardApp(env, "", "")) as api:
        assert api._check_sets(batch=batch) == 1

    after = _by_id(env)
    for row in (*group_rows, outsider):
        assert after[row["card_id"]] == before[row["card_id"]]
    assert after["Box1-0099"]["player"] == "TOM SEAVER"
    assert after["Box1-0099"]["card_code"] == "1981-FLEER-200-SEAVER"


def test_unrelated_update_does_not_detach_or_mutate_mismatched_held_copy_group(env, monkeypatch):
    monkeypatch.setattr(app_cards, "remeasure_groups", lambda *a, **kw: pytest.fail("Held group must not remeasure"))
    # Pre-existing ambiguous group with mismatched codes and a shared image.
    orig = _card(env, "Box1-0001", 1, player="TOM SEAVER", card_code="1981-FLEER-200-SEAVER")
    rescan = _card(env, "Box1-0002", 2, player="DAVE FROST", number="275",
                   duplicate="rescan", same_as="Box1-0001",
                   rescan_moved=json.dumps(["Box1-0001", [{"own_grade": "8"}]]))
    outsider = _card(env, "Box1-0003", 3, number="650", player="REGGIE JACKSN")
    outsider["back_file"] = rescan["front_file"]
    clean = _card(env, "Box1-0004", 4, player="TOM SEAVR")

    app.write_catalogue(env, [], [clean, orig, rescan, outsider])
    before = _by_id(env)

    with closing(app.CardApp(env, "", "")) as api:
        assert api._check_sets() == 1

    after = _by_id(env)
    assert after["Box1-0004"]["player"] == "TOM SEAVER"
    assert after["Box1-0001"] == before["Box1-0001"]
    assert after["Box1-0002"] == before["Box1-0002"]
    assert after["Box1-0003"] == before["Box1-0003"]


def test_contradictory_feeder_position_copy_group_is_held_while_valid_rescan_works(env, monkeypatch):
    # Ambiguous copy group from positions 1 and 2 of the SAME feeder pass.
    conflict_a = _card(env, "Box1-0001", 1, player="TOM SEAVR")
    conflict_b = _card(env, "Box1-0002", 2, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0001")
    conflict_c = _card(env, "Box1-0003", 3, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0002")
    # Negative control: legitimate rescan across two DIFFERENT feeder passes.
    valid_a = _card(env, "Box1-0010", 10, player="TOM SEAVR", read_by=identify.BY_HAND, corners_seen="4")
    valid_b = _card(env, "Box1-0011", 11, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0010",
                    corners_seen="4")

    slots = {
        "Box1-0001": acquisition_positions.Position(frozenset({"feed-same"}), 1),
        "Box1-0002": acquisition_positions.Position(frozenset({"feed-same"}), 2),
        "Box1-0003": acquisition_positions.Position(frozenset({"feed-other"}), 1),
        "Box1-0010": acquisition_positions.Position(frozenset({"feed-pass-1"}), 1),
        "Box1-0011": acquisition_positions.Position(frozenset({"feed-pass-2"}), 1),
    }
    monkeypatch.setattr(
        acquisition_positions, "resolve",
        lambda library, rows: {r["card_id"]: slots.get(r["card_id"], acquisition_positions.Position()) for r in rows},
    )
    monkeypatch.setattr(app, "measured_row", lambda lib, row: {"corners_seen": row["position"]})

    app.write_catalogue(env, [], [conflict_a, conflict_b, conflict_c, valid_a, valid_b])
    before = _by_id(env)

    with closing(app.CardApp(env, "", "")) as api:
        assert api._check_sets() == 1

    after = _by_id(env)
    for cid in ("Box1-0001", "Box1-0002", "Box1-0003"):
        # Remeasuring the valid rescan may introduce blank schema columns across the CSV;
        # compare canonical non-empty fields via activity.version.
        assert activity.version(after[cid]) == activity.version(before[cid])
    # Valid rescan still corrects and detaches normally.
    assert after["Box1-0011"]["player"] == "TOM SEAVER"
    assert after["Box1-0011"]["second_look"] == "review"
    assert after["Box1-0011"]["rescan_target"] == "Box1-0010"


def test_shared_image_cards_cannot_poison_or_receive_feeder_load_set(env):
    sets.add_set(env, "1971", "Topps", [
        *(f"Player {n} #{n}|1.00||" for n in range(1, 9)),
        "Cubs 1971 Rookie Stars #576|2.00||",
    ], "1971")

    def of_71(n: int, cid: str, **extra) -> dict:
        return _card(env, cid, n, batch="Box71", year="1971", brand="TOPPS",
                     number=str(n), player=f"PLAYER {n}", team="Reds", player_position="Pitcher", **extra)

    # 5 cards of 1971 Topps, but card 5 shares an image with an outsider -> only 4 clean cards (< 5).
    stack = [of_71(n, f"Box71-{n:04d}") for n in range(1, 6)]
    outsider = _card(env, "Box99-0001", 60, batch="Box99", number="650", player="REGGIE JACKSON",
                     team="Yankees", player_position="Outfield")
    outsider["back_file"] = stack[-1]["front_file"]
    unplaced = _card(env, "Box71-0013", 13, batch="Box71", year="", brand="TCG", number="576",
                     player="ADRIAN GARRETT", team="Cubs", player_position="Outfield",
                     card_code="", identify_note="no year could be read")

    app.write_catalogue(env, [], [*stack, outsider, unplaced])
    before = _by_id(env)
    with closing(app.CardApp(env, "", "")) as api:
        assert api._check_sets() == 0
    assert _by_id(env)["Box71-0013"] == before["Box71-0013"]

    # Positive control: add a 5th independent clean card to the stack + a shared-image unplaced card.
    clean_fifth = of_71(6, "Box71-0006")
    shared_unplaced = _card(env, "Box71-0014", 14, batch="Box71", year="", brand="TCG", number="576",
                            player="ADRIAN GARRETT", team="Cubs", player_position="Outfield",
                            card_code="", identify_note="no year could be read")
    shared_unplaced["back_file"] = outsider["front_file"]
    app.write_catalogue(env, [], [*stack, clean_fifth, outsider, unplaced, shared_unplaced])
    before_shared = _by_id(env)["Box71-0014"]

    with closing(app.CardApp(env, "", "")) as api:
        assert api._check_sets() == 1
    after = _by_id(env)
    assert after["Box71-0013"]["card_code"] == "1971-TOPPS-576-STARS"
    assert after["Box71-0014"] == before_shared


def test_legitimate_duplicates_and_unconfirmed_lookalikes_are_preserved(env):
    # Case 1: Clean Copy 1 + shared Copy 2 (duplicate="copy") + outsider.
    copy1 = _card(env, "Box1-0001", 1, player="TOM SEAVR")
    copy2 = _card(env, "Box1-0002", 2, player="TOM SEAVR", duplicate="copy", same_as="Box1-0001")
    unconfirmed = _card(env, "Box1-0003", 3, player="TOM SEAVR", duplicate="", same_as="Box1-0001")
    outsider = _card(env, "Box1-0004", 4, number="650", player="REGGIE JACKSN")
    outsider["back_file"] = copy2["front_file"]

    # Case 2: Shared Copy A + clean legitimate duplicate Copy B (duplicate="copy", same_as="Box1-0010").
    shared_a = _card(env, "Box1-0010", 10, number="275", player="DAVE FROST")
    clean_b = _card(env, "Box1-0011", 11, number="275", player="DAVE FRST",
                    duplicate="copy", same_as="Box1-0010")
    outsider_2 = _card(env, "Box1-0012", 12, number="650", player="REGGIE JACKSN")
    outsider_2["back_file"] = shared_a["front_file"]

    app.write_catalogue(env, [], [copy1, copy2, unconfirmed, outsider, shared_a, clean_b, outsider_2])
    before = _by_id(env)

    with closing(app.CardApp(env, "", "")) as api:
        assert api._check_sets() == 3

    after = _by_id(env)
    assert after["Box1-0001"]["player"] == "TOM SEAVER"
    assert after["Box1-0003"]["player"] == "TOM SEAVER" and after["Box1-0003"]["same_as"] == "Box1-0001"
    assert after["Box1-0011"]["player"] == "DAVE FROST"
    assert after["Box1-0011"]["duplicate"] == "copy" and after["Box1-0011"]["same_as"] == "Box1-0010"
    for held_id in ("Box1-0002", "Box1-0004", "Box1-0010", "Box1-0012"):
        assert after[held_id] == before[held_id]


@pytest.mark.parametrize("indirect", [False, True])
@pytest.mark.usefixtures("csv_mirror")
def test_filesystem_alias_appearing_during_long_check_blocks_rewrite_in_check_rows_and_app(env, monkeypatch, indirect):
    orig = _card(env, "Box1-0001", 1, player="TOM SEAVR")
    r1 = _card(env, "Box1-0002", 2, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0001")
    r2 = _card(env, "Box1-0003", 3, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0002")
    outsider = _card(env, "Box1-0004", 4, number="650", player="REGGIE JACKSN")
    clean = _card(env, "Box1-0005", 5, player="TOM SEAVR")
    rows = [orig, r1, r2, outsider, clean] if indirect else [orig, outsider, clean]
    app.write_catalogue(env, [], rows)
    before = _by_id(env)

    alias_src = env / (r2["front_file"] if indirect else orig["front_file"])
    alias_dst = env / outsider["back_file"]

    real_as_listed = sets.as_listed
    injected = {"done": False}

    def slow_as_listed(row, checklist, of_load=None):
        result = real_as_listed(row, checklist, of_load)
        if not injected["done"] and row["card_id"] == "Box1-0001":
            injected["done"] = True
            alias_dst.unlink()
            os.link(alias_src, alias_dst)
        return result

    monkeypatch.setattr(sets, "as_listed", slow_as_listed)

    with closing(app.CardApp(env, "", "")) as api:
        assert api._check_sets() == 1

    after = _by_id(env)
    assert after["Box1-0005"]["player"] == "TOM SEAVER"
    assert after["Box1-0001"] == before["Box1-0001"]
    assert after["Box1-0004"] == before["Box1-0004"]
    if indirect:
        assert after["Box1-0002"] == before["Box1-0002"]
        assert after["Box1-0003"] == before["Box1-0003"]
    assert _csv_by_id(env)["Box1-0001"]["player"] == "TOM SEAVR"


@pytest.mark.parametrize("mutation", ["concurrent_alias_edit", "concurrent_hand_edit", "concurrent_draft", "csv_edit"])
@pytest.mark.usefixtures("csv_mirror")
def test_concurrent_changes_during_long_check_are_preserved_and_rechecked(env, monkeypatch, mutation):
    target = _card(env, "Box1-0001", 1, player="TOM SEAVR")
    peer = _card(env, "Box1-0002", 2, number="650", player="REGGIE JACKSN")
    clean = _card(env, "Box1-0003", 3, player="TOM SEAVR")
    if mutation == "concurrent_draft":
        target.update(card_code="", identify_note="no year could be read", year="", brand="TCG")
    app.write_catalogue(env, [], [target, peer, clean])
    before = _by_id(env)

    started = threading.Event()
    proceed = threading.Event()
    real_as_listed = sets.as_listed
    paused = {"done": False}

    def blocking_as_listed(row, checklist, of_load=None):
        if not paused["done"] and row["card_id"] == "Box1-0001":
            paused["done"] = True
            started.set()
            assert proceed.wait(timeout=5.0), "Concurrent writer deadlocked on _check_sets lock"
        return real_as_listed(row, checklist, of_load)

    monkeypatch.setattr(sets, "as_listed", blocking_as_listed)

    with closing(app.CardApp(env, "", "")) as api:
        outcome: dict[str, object] = {}

        def worker():
            try:
                outcome["changed"] = api._check_sets()
            except BaseException as exc:  # pragma: no cover - surfaced below
                outcome["error"] = exc

        thread = threading.Thread(target=worker)
        thread.start()
        assert started.wait(timeout=5.0)
        try:
            if mutation == "concurrent_alias_edit":
                # Another writer aliases peer's back_file to target's front_file and edits clean's note.
                with api.lock:
                    cols, current = app.read_catalogue(env)
                    current[1]["back_file"] = target["front_file"]
                    current[2]["note"] = "edited-during-check"
                    app.write_catalogue(env, cols, current)
            elif mutation == "concurrent_hand_edit":
                api.update_card("Box1-0001", {"player": "CUSTOM NAME", "note": "hand-saved"})
                api.update_card("Box1-0003", {"note": "kept-note"})
            elif mutation == "concurrent_draft":
                with api.lock:
                    _, current = app.read_catalogue(env)
                    sig = identity_drafts.signature(env, current[0])
                    catalogue.commit_review(
                        env,
                        lambda db: identity_drafts.store(db, "Box1-0001", {"signature": sig, "later": True}),
                    )
            else:
                assert mutation == "csv_edit"
                csv_path = env / capture.CATALOGUE_FILE
                with csv_path.open(newline="", encoding="utf-8") as handle:
                    reader = csv.DictReader(handle)
                    fields = reader.fieldnames or []
                    csv_rows = list(reader)
                csv_rows[1]["back_file"] = target["front_file"]
                csv_rows[2]["note"] = "spreadsheet-edit"
                with csv_path.open("w", newline="", encoding="utf-8") as handle:
                    writer = csv.DictWriter(handle, fieldnames=fields)
                    writer.writeheader()
                    writer.writerows(csv_rows)
        finally:
            proceed.set()
        thread.join(timeout=5.0)
        assert not thread.is_alive()

    assert "error" not in outcome, outcome.get("error")
    after = _by_id(env)
    assert after["Box1-0003"]["player"] == "TOM SEAVER"
    if mutation == "concurrent_alias_edit":
        assert after["Box1-0001"] == before["Box1-0001"]
        assert after["Box1-0002"]["back_file"] == target["front_file"]
        assert after["Box1-0002"]["player"] == "REGGIE JACKSN"
        assert after["Box1-0003"]["note"] == "edited-during-check"
    elif mutation == "concurrent_hand_edit":
        assert after["Box1-0001"]["player"] == "CUSTOM NAME"
        assert after["Box1-0001"]["read_by"] == identify.BY_HAND
        assert after["Box1-0001"]["note"] == "hand-saved"
        assert after["Box1-0003"]["note"] == "kept-note"
    elif mutation == "concurrent_draft":
        assert after["Box1-0001"] == before["Box1-0001"]
    else:
        assert after["Box1-0001"] == before["Box1-0001"]
        assert after["Box1-0002"]["back_file"] == target["front_file"]
        assert after["Box1-0003"]["note"] == "spreadsheet-edit"


@pytest.mark.usefixtures("csv_mirror")
def test_ownership_is_rechecked_at_write_time_and_rolls_back_on_late_alias(env, monkeypatch):
    target = _card(env, "Box1-0001", 1, player="TOM SEAVR")
    peer = _card(env, "Box1-0002", 2, number="650", player="REGGIE JACKSN")
    clean = _card(env, "Box1-0003", 3, player="TOM SEAVR")
    app.write_catalogue(env, [], [target, peer, clean])
    before = _by_id(env)

    # Alias appears AFTER check_rows finishes, right before SQLite commits!
    real_commit = catalogue.commit_review
    injected = {"done": False}

    def late_alias_commit(library, review, cat=None, *, publishing=False, before_commit=None):
        def wrapped_before():
            if not injected["done"]:
                injected["done"] = True
                (env / peer["back_file"]).unlink()
                os.link(env / target["front_file"], env / peer["back_file"])
            if before_commit is not None:
                before_commit()

        return real_commit(library, review, cat, publishing=publishing, before_commit=wrapped_before)

    monkeypatch.setattr(catalogue, "commit_review", late_alias_commit)

    with closing(app.CardApp(env, "", "")) as api:
        assert api._check_sets() == 1

    assert injected["done"]
    after = _by_id(env)
    assert after["Box1-0001"] == before["Box1-0001"]
    assert after["Box1-0002"] == before["Box1-0002"]
    assert after["Box1-0003"]["player"] == "TOM SEAVER"
    assert _csv_by_id(env)["Box1-0001"]["player"] == "TOM SEAVR"


@pytest.mark.usefixtures("csv_mirror")
def test_write_time_gate_refuses_stale_rewrite_even_if_check_rows_is_bypassed(env, monkeypatch):
    target = _card(env, "Box1-0001", 1, player="TOM SEAVR")
    peer = _card(env, "Box1-0002", 2, number="650", player="REGGIE JACKSN")
    peer["back_file"] = target["front_file"]
    app.write_catalogue(env, [], [target, peer])
    before = _by_id(env)
    before_csv = (env / capture.CATALOGUE_FILE).read_bytes()

    def rogue_check_rows(rows, checklist, rules=None, *, library=None, batch=None):
        rows[0]["player"] = "TOM SEAVER"
        rows[0]["card_code"] = "1981-FLEER-200-SEAVER"
        return 1

    monkeypatch.setattr(sets, "check_rows", rogue_check_rows)

    with closing(app.CardApp(env, "", "")) as api, pytest.raises(catalogue.CatalogueChanged):
        api._check_sets()

    assert _by_id(env) == before
    assert (env / capture.CATALOGUE_FILE).read_bytes() == before_csv


def test_direct_check_rows_recomputes_load_sets_when_stack_becomes_shared_mid_check(env, monkeypatch):
    sets.add_set(env, "1971", "Topps", [
        *(f"Player {n} #{n}|1.00||" for n in range(1, 9)),
        "Cubs 1971 Rookie Stars #576|2.00||",
    ], "1971")
    stack = [_card(env, f"Box71-{n:04d}", n, batch="Box71", year="1971", brand="TOPPS",
                   number=str(n), player=f"PLAYER {n}", team="Reds", player_position="Pitcher")
             for n in range(1, 6)]
    outsider = _card(env, "Box99-0001", 60, batch="Box99", number="650", player="REGGIE JACKSON",
                     team="Yankees", player_position="Outfield")
    unplaced = _card(env, "Box71-0013", 13, batch="Box71", year="", brand="TCG", number="576",
                     player="ADRIAN GARRETT", team="Cubs", player_position="Outfield",
                     card_code="", identify_note="no year could be read")
    rows = [*stack, outsider, unplaced]
    before_unplaced = unplaced.copy()

    real_as_listed = sets.as_listed
    injected = {"done": False}

    def taint_stack_mid_check(row, checklist, of_load=None):
        result = real_as_listed(row, checklist, of_load)
        if not injected["done"] and row["card_id"] == "Box71-0013":
            injected["done"] = True
            (env / outsider["back_file"]).unlink()
            os.link(env / stack[-1]["front_file"], env / outsider["back_file"])
        return result

    monkeypatch.setattr(sets, "as_listed", taint_stack_mid_check)
    assert sets.check_rows(rows, sets.load_checklist(env), library=env) == 0
    assert unplaced == before_unplaced


def test_check_rows_failure_mid_check_does_not_partially_mutate_rows(env, monkeypatch):
    first = _card(env, "Box1-0001", 1, player="TOM SEAVR")
    second = _card(env, "Box1-0002", 2, player="TOM SEAVR")
    rows = [first, second]
    before = [first.copy(), second.copy()]
    real_as_listed = sets.as_listed

    def boom_on_second(row, checklist, of_load=None):
        if row["card_id"] == "Box1-0002":
            raise RuntimeError("simulated checklist read failure")
        return real_as_listed(row, checklist, of_load)

    monkeypatch.setattr(sets, "as_listed", boom_on_second)
    with pytest.raises(RuntimeError, match="simulated checklist read failure"):
        sets.check_rows(rows, sets.load_checklist(env), library=env)
    assert rows == before


def test_duplicate_card_ids_and_draft_on_rescan_partner_are_held(env):
    # Duplicate card_id rows are ambiguous and must not be rewritten.
    dup_a = _card(env, "Box1-0001", 1, player="TOM SEAVR")
    dup_b = _card(env, "Box1-0001", 2, player="TOM SEAVR")
    clean = _card(env, "Box1-0003", 3, player="TOM SEAVR")
    before_a, before_b = dup_a.copy(), dup_b.copy()
    assert sets.check_rows([dup_a, dup_b, clean], sets.load_checklist(env), library=env) == 1
    assert dup_a == before_a and dup_b == before_b and clean["player"] == "TOM SEAVER"

    # Active draft on a confirmed rescan holds the linked original too so the group is not detached.
    orig = _card(env, "Box1-0010", 10, player="TOM SEAVR")
    rescan = _card(env, "Box1-0011", 11, player="TOM SEAVR", duplicate="rescan", same_as="Box1-0010",
                   card_code="", identify_note="no year could be read", year="", brand="TCG")
    other = _card(env, "Box1-0012", 12, player="TOM SEAVR")
    app.write_catalogue(env, [], [orig, rescan, other])
    _, current = app.read_catalogue(env)
    sig = identity_drafts.signature(env, current[1])
    catalogue.commit_review(
        env,
        lambda db: identity_drafts.store(db, "Box1-0011", {"signature": sig, "later": True}),
    )
    before = _by_id(env)
    with closing(app.CardApp(env, "", "")) as api:
        assert api._check_sets() == 1
    after = _by_id(env)
    assert after["Box1-0010"] == before["Box1-0010"]
    assert after["Box1-0011"] == before["Box1-0011"]
    assert after["Box1-0012"]["player"] == "TOM SEAVER"


@pytest.mark.parametrize("continuous", [False, True])
@pytest.mark.usefixtures("csv_mirror")
def test_spreadsheet_edit_at_commit_cannot_be_overwritten(env, monkeypatch, continuous):
    row = _card(env, "Box1-0001", 1, player="TOM SEAVR", note="owner-edit-0")
    app.write_catalogue(env, [], [row])
    mirror = env / capture.CATALOGUE_FILE
    original = catalogue.commit_review
    edits = 0

    def change(library, review, cat=None, *, publishing=False, before_commit=None):
        def save_sheet():
            nonlocal edits
            if continuous or not edits:
                data = mirror.read_bytes()
                stamp = mirror.stat()
                old = f"owner-edit-{edits}".encode()
                edits += 1
                assert data.count(old) == 1
                mirror.write_bytes(data.replace(old, f"owner-edit-{edits}".encode()))
                os.utime(mirror, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            before_commit()

        return original(library, review, cat, publishing=publishing, before_commit=save_sheet)

    monkeypatch.setattr(catalogue, "commit_review", change)
    with closing(app.CardApp(env, "", "")) as api:
        if continuous:
            with pytest.raises(catalogue.CatalogueChanged):
                api._check_sets()
        else:
            assert api._check_sets() == 1
    assert edits > 0
    saved = _csv_by_id(env)["Box1-0001"]
    assert saved["player"] == ("TOM SEAVR" if continuous else "TOM SEAVER")
    assert saved["note"] == f"owner-edit-{edits}"
    catalogue.refresh_mirror(env)
    assert _by_id(env)["Box1-0001"]["note"] == saved["note"]
