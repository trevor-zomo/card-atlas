"""Set inference, media changes during a check and review history after an identity correction."""

from __future__ import annotations

import hashlib
import os
import threading
from contextlib import closing
from pathlib import Path
from unittest import mock

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    app_cards,
    capture,
    catalogue,
    confidence,
    evidence_checks,
    grader,
    identify,
    match_evidence,
    measurement_review,
    page_identity,
    pricedb,
    reader_images,
    sets,
)
from test_review_queue_freshness import _card_image, _make_card_row, _strip_new_queue_fields


def _open_app(library: Path) -> app.CardApp:
    api = app.CardApp(library, "", "")
    api._go_on = lambda: None
    api.reader_state = lambda **kw: {"reachable": False}
    api.grader_state = lambda **kw: {"reachable": False}
    api.guide_version = lambda: ""
    return api


def _wait_preview(api: app.CardApp, **kwargs) -> dict:
    measurement_review.preview(api, kwargs)
    job = api.jobs["work"]
    for _ in range(500):
        if job.state != "running":
            break
        threading.Event().wait(0.01)
    assert job.state == "done", job.log
    return measurement_review.history(api.library, job.run_id)


@pytest.fixture(autouse=True)
def _block_physical_and_network_calls(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected hardware, network, or external model call")

    for name in ("scan_pages", "list_scanners", "find_scanner", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(identify, "_ask", forbidden)
    monkeypatch.setattr(identify, "read_card", forbidden)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)


def _by_id(library: Path) -> dict[str, dict]:
    return {row["card_id"]: row for row in app.read_catalogue(library)[1]}


def _same_row(a: dict, b: dict) -> bool:
    return activity._sparse(a) == activity._sparse(b)


def _archived_card(root: Path, card_id: str, *, shade: int, batch: str, number: str, player: str,
                   year: str = "1971", brand: str = "TOPPS", load_id: str = "load-71",
                   scanned_at: str = "2026-12-20T10:00:00", **extra) -> dict:
    originals = root / "originals" / batch
    originals.mkdir(parents=True, exist_ok=True)
    code = extra.pop("card_code", identify.card_code(year, brand, number, player) if year else "")
    row = _make_card_row(
        root, card_id, shade=shade, batch=batch, scanned_at=scanned_at, load_id=load_id,
        year=year, brand=brand, card_number=number, player=player, card_code=code,
        folder_originals="yes", scan_pairing="named", capture_source="photo", dpi="",
    ) | extra
    for side, num in (("front", 1), ("back", 2)):
        src = originals / f"{card_id}_source_{num}.jpg"
        raw = (root / row[side + "_file"]).read_bytes()
        src.write_bytes(raw)
        row[side + "_original"] = str(src.relative_to(root))
        row[side + "_crop_sha256"] = row[side + "_input_sha256"] = hashlib.sha256(raw).hexdigest()
    return row


def _setup_disputed_load(root: Path, *, restore_midrun: bool, include_clean: bool = True):
    sets.add_set(root, "1971", "Topps", [
        *(f"Player {n} #{n}|1.00||" for n in range(1, 9)),
        "Cubs 1971 Rookie Stars #576|2.00||",
    ], "1971")
    sets.add_set(root, "1981", "Fleer", ["Tom Seaver #200|1.44|13.28|40.84"], "1981")
    assert pricedb.ensure_synced(root)

    stack = [
        _archived_card(root, f"Box71-{n:04d}", shade=n * 5, batch="Box71",
                       number=str(n), player=f"PLAYER {n}")
        for n in range(1, 6)
    ]
    out_orig = root / "originals/Box99"
    out_orig.mkdir(parents=True, exist_ok=True)
    outsider = _make_card_row(
        root, "Box99-0001", shade=99, batch="Box99",
        scanned_at="2026-12-21T10:00:00", load_id="load-99",
        year="1981", brand="FLEER", card_number="200",
        player="TOM SEAVR", card_code="1981-FLEER-200-SEAVR",
        folder_originals="yes", scan_pairing="named", capture_source="photo", dpi="",
    )
    rewrapped = (root / stack[-1]["front_original"]).read_bytes() + b"second-wrapper"
    out_f_src = out_orig / "Box99-0001_source_1.jpg"
    if not restore_midrun:
        out_f_src.write_bytes(rewrapped)
    out_b_src = out_orig / "Box99-0001_source_2.jpg"
    out_b_raw = (root / outsider["back_file"]).read_bytes()
    out_b_src.write_bytes(out_b_raw)
    outsider.update(
        front_original=str(out_f_src.relative_to(root)),
        front_input_sha256=hashlib.sha256(rewrapped).hexdigest(),
        front_crop_sha256=hashlib.sha256((root / outsider["front_file"]).read_bytes()).hexdigest(),
        back_original=str(out_b_src.relative_to(root)),
        back_input_sha256=hashlib.sha256(out_b_raw).hexdigest(),
        back_crop_sha256=hashlib.sha256(out_b_raw).hexdigest(),
    )
    unplaced = _make_card_row(
        root, "Box71-0013", shade=40, batch="Box71",
        scanned_at="2026-12-20T10:00:00", load_id="load-71",
        year="", brand="TCG", card_number="576",
        player="ADRIAN GARRETT", card_code="", identify_note="no year could be read",
    )
    rows = [*stack, outsider, unplaced]
    if include_clean:
        rows.append(_make_card_row(
            root, "Box71-0099", shade=70, batch="Box71",
            scanned_at="2026-12-22T10:00:00", load_id="load-clean",
            year="1981", brand="FLEER", card_number="200",
            player="TOM SEAVR", card_code="1981-FLEER-200-SEAVR",
        ))
    app.write_catalogue(root, [], rows)
    return out_f_src, rewrapped


def _make_1975_twin_library(root: Path, *, front_mini: bool = False, back_mini: bool = False) -> Path:
    sets.add_set(root, "1975", "Topps", ["Hank Aaron #1|5.00|40.00|200.00"], "std")
    sets.add_set(root, "1975", "Topps Mini", ["Hank Aaron #1|10.00|80.00|400.00"], "mini")
    assert pricedb.ensure_synced(root)

    f_rel, b_rel = "images/Box1/t75-1_front.jpg", "images/Box1/t75-1_back.jpg"
    (root / f_rel).parent.mkdir(parents=True, exist_ok=True)
    f_size = (1350, 1875) if front_mini else (1500, 2100)
    b_size = (1350, 1875) if back_mini else (1500, 2100)
    Image.new("RGB", f_size, (240, 235, 225)).save(root / f_rel, format="JPEG", quality=95, dpi=(600, 600))
    Image.new("RGB", b_size, (235, 230, 220)).save(root / b_rel, format="JPEG", quality=95, dpi=(600, 600))
    card = dict(
        card_id="t75-1", batch="Box1", scanned_at="2026-12-20T10:00:00", status="ok",
        front_file=f_rel, back_file=b_rel, dpi="600",
        year="1975", brand="TOPPS", card_number="1", player="HANK AARON",
        card_code="1975-TOPPS-1-AARON", read_by="Mac", read_source="device",
        read_front="HANK AARON", read_back="HANK AARON", read_number="1",
    )
    app.write_catalogue(root, [], [card])
    return root / b_rel


@pytest.mark.parametrize("via", ["app", "app_batch", "check_rows"])
def test_preexisting_disputed_rewrapped_originals_block_rewrites_and_load_sets(tmp_path, via):
    root = tmp_path / "lib"
    root.mkdir()
    _setup_disputed_load(root, restore_midrun=False)
    live = app.read_catalogue(root)[1]
    assert page_identity.disputed(root, live) == {"Box71-0005", "Box99-0001"}
    assert evidence_checks.holds(root, live) == {"Box71-0005": "pair", "Box99-0001": "pair"}
    assert activity.shared_images(root, live) == set()
    # Direct load_sets must also exclude archived page disputes.
    assert sets.load_sets(live, sets.load_checklist(root)) == {}

    before = _by_id(root)
    if via == "app":
        with closing(_open_app(root)) as api:
            changed = api._check_sets()
    elif via == "app_batch":
        with closing(_open_app(root)) as api:
            changed = api._check_sets(batch="Box71")
    else:
        columns, rows = app.read_catalogue(root)
        changed = sets.check_rows(rows, sets.load_checklist(root), library=root)
        if changed:
            app.write_catalogue(root, columns, rows)

    after = _by_id(root)
    assert changed == 1
    assert after["Box71-0099"]["player"] == "TOM SEAVER"
    assert after["Box71-0099"]["card_code"] == "1981-FLEER-200-SEAVER"
    assert _same_row(after["Box71-0013"], before["Box71-0013"])
    assert _same_row(after["Box99-0001"], before["Box99-0001"])

    # Positive control: adding a 5th independent clean card lets the clean stack place Box71-0013
    # while still refusing to touch disputed Box99-0001.
    if via == "app":
        columns, rows = app.read_catalogue(root)
        rows.append(_archived_card(root, "Box71-0006", shade=33, batch="Box71", number="6", player="PLAYER 6"))
        app.write_catalogue(root, columns, rows)
        assert sets.load_sets(rows, sets.load_checklist(root)) == {("Box71", "load-71"): ("1971", "TOPPS")}
        with closing(_open_app(root)) as api:
            assert api._check_sets() == 1
        updated = _by_id(root)
        assert updated["Box71-0013"]["card_code"] == "1971-TOPPS-576-STARS"
        assert updated["Box99-0001"]["player"] == "TOM SEAVR"


@pytest.mark.parametrize("when", ["as_listed", "before_commit", "direct_check_rows"])
def test_midrun_and_late_commit_disputed_original_restore_prevents_stale_load_set(tmp_path, monkeypatch, when):
    root = tmp_path / "lib"
    root.mkdir()
    out_f_src, rewrapped = _setup_disputed_load(root, restore_midrun=True)
    assert page_identity.disputed(root, app.read_catalogue(root)[1]) == set()
    before = _by_id(root)

    restored = {"done": False}
    if when in ("as_listed", "direct_check_rows"):
        real_as_listed = sets.as_listed

        def restore_mid_run(row, checklist, of_load=None):
            res = real_as_listed(row, checklist, of_load)
            if not restored["done"] and row["card_id"] == "Box71-0013":
                restored["done"] = True
                out_f_src.write_bytes(rewrapped)
            return res

        monkeypatch.setattr(sets, "as_listed", restore_mid_run)
    else:
        real_commit = catalogue.commit_review

        def restore_at_commit(library, review, cat=None, *, publishing=False, before_commit=None):
            def wrapped_before():
                if not restored["done"]:
                    restored["done"] = True
                    out_f_src.write_bytes(rewrapped)
                if before_commit is not None:
                    before_commit()

            return real_commit(library, review, cat, publishing=publishing, before_commit=wrapped_before)

        monkeypatch.setattr(catalogue, "commit_review", restore_at_commit)

    if when == "direct_check_rows":
        columns, rows = app.read_catalogue(root)
        changed = sets.check_rows(rows, sets.load_checklist(root), library=root)
        if changed:
            app.write_catalogue(root, columns, rows)
    else:
        with closing(_open_app(root)) as api:
            changed = api._check_sets()

    assert restored["done"]
    assert changed == 1
    live = app.read_catalogue(root)[1]
    assert page_identity.disputed(root, live) == {"Box71-0005", "Box99-0001"}
    after = _by_id(root)
    assert _same_row(after["Box71-0013"], before["Box71-0013"])
    assert _same_row(after["Box99-0001"], before["Box99-0001"])
    assert after["Box71-0099"]["player"] == "TOM SEAVER"


def test_disputed_page_holds_linked_rescan_copy_group_in_check_and_load_sets(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    _setup_disputed_load(root, restore_midrun=False, include_clean=False)
    columns, rows = app.read_catalogue(root)
    # Add a 5th independent card, EXCEPT it is a confirmed rescan of disputed Box71-0005.
    linked = _archived_card(
        root, "Box71-0006", shade=35, batch="Box71", number="5", player="PLAYR 5",
        card_code="1971-TOPPS-5-PLAYR", duplicate="rescan", same_as="Box71-0005",
    )
    rows.append(linked)
    app.write_catalogue(root, columns, rows)
    before = _by_id(root)

    assert sets.load_sets(rows, sets.load_checklist(root)) == {}
    with closing(_open_app(root)) as api:
        assert api._check_sets() == 0
    after = _by_id(root)
    assert _same_row(after["Box71-0006"], before["Box71-0006"])
    assert _same_row(after["Box71-0013"], before["Box71-0013"])


@pytest.mark.parametrize("kind", [
    "same_input_sha256",
    "same_crop_sha256",
    "same_original_path",
    "hardlinked_originals",
    "rewrapped_same_card",
])
def test_repeated_image_conflicts_skip_rewrites_and_load_sets(tmp_path, kind):
    root = tmp_path / "lib"
    root.mkdir()
    sets.add_set(root, "1971", "Topps", [
        *(f"Player {n} #{n}|1.00||" for n in range(1, 9)),
        "Cubs 1971 Rookie Stars #576|2.00||",
    ], "1971")
    sets.add_set(root, "1981", "Fleer", ["Tom Seaver #200|1.44|13.28|40.84"], "1981")
    assert pricedb.ensure_synced(root)

    stack = [
        _make_card_row(
            root, f"Box71-{n:04d}", shade=n * 5, batch="Box71",
            scanned_at="2026-12-20T10:00:00", load_id="load-71",
            year="1971", brand="TOPPS", card_number=str(n),
            player=f"PLAYER {n}", card_code=f"1971-TOPPS-{n}-PLAYER",
        )
        for n in range(1, 6)
    ]
    bad_donor = stack[-1]
    bad_rewrite = _make_card_row(
        root, "Box81-0001", shade=60, batch="Box81",
        scanned_at="2026-12-21T10:00:00", load_id="load-81",
        year="1981", brand="FLEER", card_number="200",
        player="TOM SEAVR", card_code="1981-FLEER-200-SEAVR",
    )
    for target in (bad_donor, bad_rewrite):
        if kind == "same_input_sha256":
            target["back_input_sha256"] = target["front_input_sha256"]
            assert confidence.repeated_image(target)
        elif kind == "same_crop_sha256":
            digest = hashlib.sha256((root / target["front_file"]).read_bytes()).hexdigest()
            target["front_crop_sha256"] = target["back_crop_sha256"] = digest
            assert confidence.repeated_image(target)
        elif kind == "same_original_path":
            orig = root / "originals" / target["batch"] / f"{target['card_id']}_orig.jpg"
            orig.parent.mkdir(parents=True, exist_ok=True)
            orig.write_bytes((root / target["front_file"]).read_bytes())
            rel = str(orig.relative_to(root))
            target["front_original"] = rel
            target["back_original"] = "./" + rel
            target["front_input_sha256"] = target["back_input_sha256"] = ""
        elif kind == "hardlinked_originals":
            orig_f = root / "originals" / target["batch"] / f"{target['card_id']}_f.jpg"
            orig_b = root / "originals" / target["batch"] / f"{target['card_id']}_b.jpg"
            orig_f.parent.mkdir(parents=True, exist_ok=True)
            orig_f.write_bytes((root / target["front_file"]).read_bytes())
            os.link(orig_f, orig_b)
            target["front_original"] = str(orig_f.relative_to(root))
            target["back_original"] = str(orig_b.relative_to(root))
            target["front_input_sha256"] = target["back_input_sha256"] = ""
        else:
            assert kind == "rewrapped_same_card"
            orig_f = root / "originals" / target["batch"] / f"{target['card_id']}_source_1.jpg"
            orig_b = root / "originals" / target["batch"] / f"{target['card_id']}_source_2.jpg"
            orig_f.parent.mkdir(parents=True, exist_ok=True)
            raw = (root / target["front_file"]).read_bytes()
            rewrapped = raw + b"same-pixels-wrapper"
            orig_f.write_bytes(raw)
            orig_b.write_bytes(rewrapped)
            target.update(
                folder_originals="yes", scan_pairing="named", capture_source="photo", dpi="",
                front_original=str(orig_f.relative_to(root)),
                back_original=str(orig_b.relative_to(root)),
                front_input_sha256=hashlib.sha256(raw).hexdigest(),
                back_input_sha256=hashlib.sha256(rewrapped).hexdigest(),
                front_crop_sha256=hashlib.sha256(raw).hexdigest(),
                back_crop_sha256=hashlib.sha256((root / target["back_file"]).read_bytes()).hexdigest(),
            )

    unplaced = _make_card_row(
        root, "Box71-0013", shade=40, batch="Box71",
        scanned_at="2026-12-20T10:00:00", load_id="load-71",
        year="", brand="TCG", card_number="576",
        player="ADRIAN GARRETT", card_code="", identify_note="no year could be read",
    )
    clean = _make_card_row(
        root, "Box81-0002", shade=75, batch="Box81",
        scanned_at="2026-12-21T10:00:00", load_id="load-81-clean",
        year="1981", brand="FLEER", card_number="200",
        player="TOM SEAVR", card_code="1981-FLEER-200-SEAVR",
    )
    app.write_catalogue(root, [], [*stack, bad_rewrite, unplaced, clean])
    before = _by_id(root)

    assert sets.load_sets(app.read_catalogue(root)[1], sets.load_checklist(root)) == {}
    with closing(_open_app(root)) as api:
        assert api._check_sets() == 1
    after = _by_id(root)
    assert after["Box81-0002"]["player"] == "TOM SEAVER"
    assert _same_row(after["Box81-0001"], before["Box81-0001"])
    assert _same_row(after["Box71-0013"], before["Box71-0013"])


def test_in_memory_load_sets_and_check_rows_block_repeated_image_and_pair_flagged():
    checklist = sets.Checklist([
        *(dict(year="1971", brand="TOPPS", card_number=str(n), player=f"PLAYER {n}") for n in range(1, 7)),
        dict(year="1971", brand="TOPPS", card_number="576", player="CUBS 1971 ROOKIE STARS"),
        dict(year="1981", brand="FLEER", card_number="200", player="TOM SEAVER"),
    ])

    def donor(n: int, **extra) -> dict:
        return dict(
            card_id=f"c-{n}", batch="Box71", scanned_at="2026-12-20T10:00:00",
            year="1971", brand="TOPPS", card_number=str(n), player=f"PLAYER {n}",
            card_code=f"1971-TOPPS-{n}-PLAYER", identify_note="",
            front_file=f"images/Box71/c-{n}_f.jpg", back_file=f"images/Box71/c-{n}_b.jpg",
            front_input_sha256=f"{n:064x}", back_input_sha256=f"{n + 100:064x}",
        ) | extra

    stack = [donor(n) for n in range(1, 5)]
    repeated_donor = donor(5, back_input_sha256=f"{5:064x}")
    flagged_donor = donor(6, capture_checks='[{"code": "pair", "side": ""}]')
    unplaced = dict(
        card_id="u-1", batch="Box71", scanned_at="2026-12-20T10:00:00",
        year="", brand="TCG", card_number="576", player="ADRIAN GARRETT",
        card_code="", identify_note="no year could be read",
        front_file="images/Box71/u-1_f.jpg", back_file="images/Box71/u-1_b.jpg",
    )
    repeated_edit = dict(
        card_id="r-1", batch="Box81", year="1981", brand="FLEER", card_number="200",
        player="TOM SEAVR", card_code="1981-FLEER-200-SEAVR", identify_note="",
        front_file="images/Box81/r-1_f.jpg", back_file="images/Box81/r-1_b.jpg",
        front_input_sha256="a" * 64, back_input_sha256="a" * 64,
    )
    linked_rescan = dict(
        card_id="r-2", batch="Box81", year="1981", brand="FLEER", card_number="200",
        player="TOM SEAVR", card_code="1981-FLEER-200-SEAVR", identify_note="",
        duplicate="rescan", same_as="r-1",
        front_file="images/Box81/r-2_f.jpg", back_file="images/Box81/r-2_b.jpg",
    )
    clean = dict(
        card_id="ok-1", batch="Box81", year="1981", brand="FLEER", card_number="200",
        player="TOM SEAVR", card_code="1981-FLEER-200-SEAVR", identify_note="",
        front_file="images/Box81/ok-1_f.jpg", back_file="images/Box81/ok-1_b.jpg",
    )
    rows = [*stack, repeated_donor, flagged_donor, unplaced, repeated_edit, linked_rescan, clean]
    assert sets.load_sets(rows, checklist) == {}

    before_u, before_r1, before_r2 = unplaced.copy(), repeated_edit.copy(), linked_rescan.copy()
    assert sets.check_rows(rows, checklist) == 1
    assert unplaced == before_u
    assert repeated_edit == before_r1
    assert linked_rescan == before_r2
    assert clean["player"] == "TOM SEAVER" and clean["card_code"] == "1981-FLEER-200-SEAVER"


@pytest.mark.parametrize("when", ["as_listed", "before_commit", "direct_check_rows"])
def test_midrun_face_size_change_on_synced_library_never_persists_stale_standard(tmp_path, monkeypatch, when):
    root = tmp_path / "lib"
    root.mkdir()
    back_path = _make_1975_twin_library(root, front_mini=False, back_mini=False)
    mini_img = Image.new("RGB", (1350, 1875), (230, 230, 220))

    tampered = {"count": 0}
    if when in ("as_listed", "direct_check_rows"):
        real_as_listed = sets.as_listed

        def tamper_back_mid_run(row, checklist, of_load=None):
            res = real_as_listed(row, checklist, of_load)
            tampered["count"] += 1
            if tampered["count"] == 1 and row["card_id"] == "t75-1":
                mini_img.save(back_path, format="JPEG", quality=95, dpi=(600, 600))
            return res

        monkeypatch.setattr(sets, "as_listed", tamper_back_mid_run)
    else:
        real_commit = catalogue.commit_review

        def tamper_at_commit(library, review, cat=None, *, publishing=False, before_commit=None):
            def wrapped_before():
                tampered["count"] += 1
                if tampered["count"] == 1:
                    mini_img.save(back_path, format="JPEG", quality=95, dpi=(600, 600))
                if before_commit is not None:
                    before_commit()

            return real_commit(library, review, cat, publishing=publishing, before_commit=wrapped_before)

        monkeypatch.setattr(catalogue, "commit_review", tamper_at_commit)

    if when == "direct_check_rows":
        columns, rows = app.read_catalogue(root)
        changed = sets.check_rows(rows, sets.load_checklist(root), library=root)
        if changed:
            app.write_catalogue(root, columns, rows)
    else:
        with closing(_open_app(root)) as api:
            changed = api._check_sets()

    after = app.read_catalogue(root)[1][0]
    assert tampered["count"] >= 2
    assert changed == 1
    assert after["read_size"] == ""
    assert after["card_code"] == ""
    assert after["read_warning"] == match_evidence.SIZE_WARNING
    assert after["identify_note"] == match_evidence.SIZE_WARNING
    assert match_evidence.scan_size(root, after) == "conflict"


@pytest.mark.parametrize("same_size_and_mtime", [False, True])
@pytest.mark.usefixtures("csv_mirror")
def test_continuous_midrun_photo_replacement_raises_and_persists_nothing(tmp_path, monkeypatch, same_size_and_mtime):
    root = tmp_path / "lib"
    root.mkdir()
    back_path = _make_1975_twin_library(root, front_mini=False, back_mini=False)
    before = app.read_catalogue(root)[1]
    before_csv = (root / capture.CATALOGUE_FILE).read_bytes()

    real_commit = catalogue.commit_review
    writes = {"n": 0}

    def tamper_every_commit(library, review, cat=None, *, publishing=False, before_commit=None):
        def wrapped_before():
            writes["n"] += 1
            if same_size_and_mtime:
                raw = back_path.read_bytes()
                st = back_path.stat()
                flipped = raw[:-1] + bytes([raw[-1] ^ 0x01])
                back_path.write_bytes(flipped)
                os.utime(back_path, ns=(st.st_atime_ns, st.st_mtime_ns))
            else:
                Image.new("RGB", (1350, 1875), (230, 230, (200 + writes["n"]) % 256)).save(
                    back_path, format="JPEG", quality=95, dpi=(600, 600)
                )
            if before_commit is not None:
                before_commit()

        return real_commit(library, review, cat, publishing=publishing, before_commit=wrapped_before)

    monkeypatch.setattr(catalogue, "commit_review", tamper_every_commit)

    with closing(_open_app(root)) as api, pytest.raises(catalogue.CatalogueChanged):
        api._check_sets()

    assert writes["n"] >= 3
    assert app.read_catalogue(root)[1] == before
    assert (root / capture.CATALOGUE_FILE).read_bytes() == before_csv


@pytest.mark.parametrize("receipt", ["crop_sha256", "read_media_sha256"])
def test_midrun_sealed_photo_tamper_blocks_rewrite_while_clean_card_updates(tmp_path, monkeypatch, receipt):
    root = tmp_path / "lib"
    root.mkdir()
    sets.add_set(root, "1981", "Fleer", ["Tom Seaver #200|1.44|13.28|40.84"], "1981")
    assert pricedb.ensure_synced(root)

    sealed = _archived_card(
        root, "Box1-0001", shade=10, batch="Box1", number="200", player="TOM SEAVR",
        year="1981", brand="FLEER", load_id="load-1", card_code="1981-FLEER-200-SEAVR",
    )
    if receipt == "read_media_sha256":
        sealed.update(folder_originals="", scan_pairing="", front_original="", back_original="",
                      front_crop_sha256="", back_crop_sha256="")
        reader_images.bind(root, sealed)
    clean = _make_card_row(
        root, "Box1-0002", shade=30, batch="Box1", load_id="load-2",
        year="1981", brand="FLEER", card_number="200",
        player="TOM SEAVR", card_code="1981-FLEER-200-SEAVR",
    )
    app.write_catalogue(root, [], [sealed, clean])
    before = _by_id(root)

    front_path = root / sealed["front_file"]
    real_as_listed = sets.as_listed
    tampered = {"done": False}

    def tamper_once(row, checklist, of_load=None):
        res = real_as_listed(row, checklist, of_load)
        if not tampered["done"] and row["card_id"] == "Box1-0001":
            tampered["done"] = True
            raw = front_path.read_bytes()
            st = front_path.stat()
            front_path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 0x01]))
            os.utime(front_path, ns=(st.st_atime_ns, st.st_mtime_ns))
        return res

    monkeypatch.setattr(sets, "as_listed", tamper_once)

    with closing(_open_app(root)) as api:
        assert api._check_sets() == 1

    assert tampered["done"]
    after = _by_id(root)
    assert _same_row(after["Box1-0001"], before["Box1-0001"])
    assert after["Box1-0002"]["player"] == "TOM SEAVER"
    assert after["Box1-0002"]["card_code"] == "1981-FLEER-200-SEAVER"


@pytest.mark.parametrize("mini", [False, True])
def test_positive_control_unchanged_twin_faces_confirm_size_without_warning(tmp_path, mini):
    root = tmp_path / "lib"
    root.mkdir()
    _make_1975_twin_library(root, front_mini=mini, back_mini=mini)

    with closing(_open_app(root)) as api:
        assert api._check_sets() == 1

    after = app.read_catalogue(root)[1][0]
    assert after["read_size"] == ("mini" if mini else "standard")
    assert after["brand"] == ("TOPPS MINI" if mini else "TOPPS")
    assert after["card_code"] == ("1975-TOPPSMINI-1-AARON" if mini else "1975-TOPPS-1-AARON")
    assert not after.get("read_warning")


def test_check_library_avoids_hashing_unrelated_photos_and_updates_by_hand_duplicate_hints(tmp_path, monkeypatch):
    root = tmp_path / "lib"
    root.mkdir()
    sets.add_set(root, "1981", "Fleer", [
        "Tom Seaver #200|1.44|13.28|40.84",
        *(f"Player {n} #{n}|1.00||" for n in range(1, 15)),
    ], "1981")
    assert pricedb.ensure_synced(root)

    # 12 unrelated settled cards whose photos must NEVER be hashed during check_library.
    unrelated = [
        _make_card_row(
            root, f"Box9-{n:04d}", shade=n * 3, batch="Box9", load_id="load-9",
            year="1981", brand="FLEER", card_number=str(n),
            player=f"PLAYER {n}", card_code=f"1981-FLEER-{n}-PLAYER",
        )
        for n in range(1, 13)
    ]
    changing = _make_card_row(
        root, "Box1-0001", shade=80, batch="Box1", load_id="load-1",
        year="1981", brand="FLEER", card_number="200",
        player="TOM SEAVR", card_code="1981-FLEER-200-SEAVR",
    )
    # BY_HAND card in another box whose same_as hint will be updated by duplicates.mark_same_codes.
    hand_copy = _make_card_row(
        root, "Box2-0002", shade=90, batch="Box2", load_id="load-2",
        year="1981", brand="FLEER", card_number="200",
        player="TOM SEAVER", card_code="1981-FLEER-200-SEAVER",
        read_by=identify.BY_HAND,
    )
    # BY_HAND card with a missing archived original must be held rather than aborting clean updates.
    broken_hand = _archived_card(
        root, "Box2-0003", shade=95, batch="Box2", number="200", player="TOM SEAVER",
        year="1981", brand="FLEER", load_id="load-3",
        card_code="1981-FLEER-200-SEAVER", read_by=identify.BY_HAND,
    )
    (root / broken_hand["front_original"]).unlink()
    app.write_catalogue(root, [], [*unrelated, changing, hand_copy, broken_hand])
    before_broken = _by_id(root)["Box2-0003"]

    hashed: list[str] = []
    real_file_state = reader_images.file_state

    def spy_file_state(lib_root: Path, rel: str):
        hashed.append(rel)
        return real_file_state(lib_root, rel)

    monkeypatch.setattr(reader_images, "file_state", spy_file_state)

    with closing(_open_app(root)) as api:
        assert api._check_sets() == 1

    after = _by_id(root)
    assert after["Box1-0001"]["player"] == "TOM SEAVER"
    assert after["Box1-0001"]["card_code"] == "1981-FLEER-200-SEAVER"
    assert after["Box2-0002"]["same_as"] == "Box1-0001"
    assert _same_row(after["Box2-0003"], before_broken)
    # Only changed/guarded cards (Box1-0001 and Box2-0002) were hashed; zero unrelated Box9 photos!
    assert hashed
    assert all("Box9-" not in rel for rel in hashed)
    assert any("Box1-0001" in rel for rel in hashed)


@pytest.mark.parametrize("unanchored", [False, True])
def test_card_code_update_retains_legacy_grading_hold_and_unrelated_queue_state(tmp_path, unanchored):
    root = tmp_path / "lib"
    root.mkdir()
    sets.add_set(root, "1981", "Fleer", [
        "Tom Seaver #200|1.44|13.28|40.84",
        "Dave Frost #275|0.99|7.46|42.11",
    ], "fixture")
    row1 = _make_card_row(
        root, "lh1", shade=10, year="1981", brand="FLEER", card_number="200",
        player="TOM SEAVR", card_code="1981-FLEER-200-SEAVR",
    )
    row2 = _make_card_row(
        root, "lh2", shade=30, year="1981", brand="FLEER", card_number="275",
        player="DAVE FROST", card_code="1981-FLEER-275-FROST",
    )
    app_cards.measure_centering(root, [row1])
    app_cards.measure_centering(root, [row2])
    app.write_catalogue(root, [], [row1, row2])

    with closing(_open_app(root)) as api:
        with mock.patch.object(app, "measured_row", return_value={
            "corners_seen": "2", "back_corners_seen": "4", "scan_grade": "6", "condition_grade": "6",
        }):
            assert _wait_preview(api, scope="card", card_id="lh1")["protected"] == 1
            assert _wait_preview(api, scope="card", card_id="lh2")["protected"] == 1
        legacy1 = _strip_new_queue_fields(root, "lh1")
        legacy1.update(pulled=True, personal="keep-me")
        if unanchored:
            legacy1.pop("hold_run", None)
        catalogue.commit_review(root, lambda db: measurement_review.save_record(db, "lh1", legacy1))
        _strip_new_queue_fields(root, "lh2")

        before_rows = app.read_catalogue(root)[1]
        assert evidence_checks.holds(root, before_rows, grading=True)["lh1"] == "measurement_hold"
        assert evidence_checks.holds(root, before_rows, grading=True)["lh2"] == "measurement_hold"
        assert api._check_sets() == 1

    # Reopen catalogue: both the updated card's legacy hold (with extra metadata) and the
    # unrelated card's legacy hold must remain active.
    with closing(_open_app(root)):
        rows = app.read_catalogue(root)[1]
        by_id = {r["card_id"]: r for r in rows}
        recs = measurement_review.queue_records(root)
        assert by_id["lh1"]["player"] == "TOM SEAVER"
        assert by_id["lh1"]["card_code"] == "1981-FLEER-200-SEAVER"
        assert measurement_review.active(by_id["lh1"], recs["lh1"])
        assert measurement_review.grading_hold(by_id["lh1"], recs["lh1"])
        assert recs["lh1"].get("pulled") is True and recs["lh1"].get("personal") == "keep-me"
        assert evidence_checks.holds(root, rows, grading=True).get("lh1") == "measurement_hold"
        assert "lh1" in measurement_review.requests(root, rows)

        assert measurement_review.active(by_id["lh2"], recs["lh2"])
        assert measurement_review.grading_hold(by_id["lh2"], recs["lh2"])
        assert evidence_checks.holds(root, rows, grading=True).get("lh2") == "measurement_hold"


def test_mini_brand_update_retains_modern_measurement_hold(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    _make_1975_twin_library(root, front_mini=True, back_mini=True)
    cols, rows = app.read_catalogue(root)
    for side in ("front", "back"):
        img = _card_image(side).resize((1350, 1875))
        img.save(root / rows[0][side + "_file"], format="JPEG", quality=95, dpi=(600, 600))
    app_cards.measure_centering(root, rows)
    assert rows[0].get("corners_seen") == "4" and rows[0].get("scan_grade")
    app.write_catalogue(root, cols, rows)

    with closing(_open_app(root)) as api:
        with mock.patch.object(app, "measured_row", return_value={
            "corners_seen": "2", "back_corners_seen": "4", "scan_grade": "6", "condition_grade": "6",
        }):
            assert _wait_preview(api, scope="card", card_id="t75-1")["protected"] == 1
        assert api._check_sets() == 1

    with closing(_open_app(root)):
        rows = app.read_catalogue(root)[1]
        rec = measurement_review.queue_records(root)["t75-1"]
        assert rows[0]["brand"] == "TOPPS MINI"
        assert rows[0]["read_size"] == "mini"
        assert rows[0]["card_code"] == "1975-TOPPSMINI-1-AARON"
        assert measurement_review.active(rows[0], rec)
        assert measurement_review.grading_hold(rows[0], rec)
        assert evidence_checks.holds(root, rows, grading=True).get("t75-1") == "measurement_hold"


def test_legacy_hold_migration_rolls_back_atomically_on_commit_abort(tmp_path, monkeypatch):
    root = tmp_path / "lib"
    root.mkdir()
    sets.add_set(root, "1981", "Fleer", ["Tom Seaver #200|1.44|13.28|40.84"], "fixture")
    row = _make_card_row(
        root, "lh1", year="1981", brand="FLEER", card_number="200",
        player="TOM SEAVR", card_code="1981-FLEER-200-SEAVR",
    )
    app_cards.measure_centering(root, [row])
    app.write_catalogue(root, [], [row])

    with closing(_open_app(root)) as api:
        with mock.patch.object(app, "measured_row", return_value={
            "corners_seen": "2", "back_corners_seen": "4", "scan_grade": "6", "condition_grade": "6",
        }):
            assert _wait_preview(api, scope="card", card_id="lh1")["protected"] == 1
        legacy_before = _strip_new_queue_fields(root, "lh1")
        assert "binding" not in legacy_before
        before_rows = app.read_catalogue(root)[1]
        front_path = root / before_rows[0]["front_file"]

        # Tamper photo right inside before_commit (AFTER prepare_commit updated rescan_queue)
        # on every attempt so SQLite must roll back BOTH cards and rescan_queue.
        real_commit = catalogue.commit_review

        def abort_at_commit(library, review, cat=None, *, publishing=False, before_commit=None):
            def wrapped_before():
                raw = front_path.read_bytes()
                front_path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 0x01]))
                if before_commit is not None:
                    before_commit()

            return real_commit(library, review, cat, publishing=publishing, before_commit=wrapped_before)

        monkeypatch.setattr(catalogue, "commit_review", abort_at_commit)
        with pytest.raises(catalogue.CatalogueChanged):
            api._check_sets()

    after_rows = app.read_catalogue(root)[1]
    after_rec = dict(measurement_review.queue_records(root)["lh1"])
    assert after_rows == before_rows
    assert after_rec == legacy_before
    assert "binding" not in after_rec


@pytest.mark.usefixtures("csv_mirror")
def test_concurrent_spreadsheet_edit_with_legacy_hold_preserves_both_edit_and_hold(tmp_path, monkeypatch):
    root = tmp_path / "lib"
    root.mkdir()
    sets.add_set(root, "1981", "Fleer", ["Tom Seaver #200|1.44|13.28|40.84"], "fixture")
    row = _make_card_row(
        root, "lh1", year="1981", brand="FLEER", card_number="200",
        player="TOM SEAVR", card_code="1981-FLEER-200-SEAVR", note="before-sheet-edit",
    )
    app_cards.measure_centering(root, [row])
    app.write_catalogue(root, [], [row])

    with closing(_open_app(root)) as api:
        with mock.patch.object(app, "measured_row", return_value={
            "corners_seen": "2", "back_corners_seen": "4", "scan_grade": "6", "condition_grade": "6",
        }):
            assert _wait_preview(api, scope="card", card_id="lh1")["protected"] == 1
        _strip_new_queue_fields(root, "lh1")

        mirror = root / capture.CATALOGUE_FILE
        real_commit = catalogue.commit_review
        edited = {"done": False}

        def edit_sheet_once(library, review, cat=None, *, publishing=False, before_commit=None):
            def wrapped_before():
                if not edited["done"]:
                    edited["done"] = True
                    data = mirror.read_bytes()
                    mirror.write_bytes(data.replace(b"before-sheet-edit", b"after-sheet-edit"))
                if before_commit is not None:
                    before_commit()

            return real_commit(library, review, cat, publishing=publishing, before_commit=wrapped_before)

        monkeypatch.setattr(catalogue, "commit_review", edit_sheet_once)
        assert api._check_sets() == 1

    assert edited["done"]
    rows = app.read_catalogue(root)[1]
    rec = measurement_review.queue_records(root)["lh1"]
    assert rows[0]["player"] == "TOM SEAVER"
    assert rows[0]["card_code"] == "1981-FLEER-200-SEAVER"
    assert rows[0]["note"] == "after-sheet-edit"
    assert measurement_review.active(rows[0], rec)
    assert measurement_review.grading_hold(rows[0], rec)
    assert evidence_checks.holds(root, rows, grading=True).get("lh1") == "measurement_hold"


@pytest.mark.parametrize("kind", ["bare", "manual", "independent", "legacy"])
def test_detaching_a_rescan_keeps_independent_requests_and_pull_state(tmp_path, monkeypatch, kind):
    root = tmp_path / "lib"
    root.mkdir()
    sets.add_set(root, "1981", "Fleer", ["Tom Seaver #200|1.44|13.28|40.84"], "fixture")
    orig = _make_card_row(
        root, "orig-1", shade=10, year="1981", brand="FLEER", card_number="200",
        player="TOM SEAVR", card_code="1981-FLEER-200-SEAVR", read_by=identify.BY_HAND,
    )
    rescan = _make_card_row(
        root, "rescan-2", shade=25, year="1981", brand="FLEER", card_number="200",
        player="TOM SEAVR", card_code="1981-FLEER-200-SEAVR",
        duplicate="rescan", same_as="orig-1", scanned_at="2026-02-02T10:00:00",
    )
    request = {
        "stamp": orig["scanned_at"],
        "reason": "Old bare request before group tracking",
        "locations": ["front top-left corner"],
        "priority": 1,
        "pulled": True,
    }
    if kind == "manual":
        request["manual"] = True
    if kind in ("independent", "legacy"):
        app_cards.measure_centering(root, [orig])
        app.write_catalogue(root, [], [orig])
        with closing(_open_app(root)) as api, mock.patch.object(app, "measured_row", return_value={
            "corners_seen": "2", "back_corners_seen": "4", "scan_grade": "6", "condition_grade": "6",
        }):
            assert _wait_preview(api, scope="card", card_id="orig-1")["protected"] == 1
        request = (_strip_new_queue_fields(root, "orig-1") if kind == "legacy"
                   else dict(measurement_review.queue_records(root)["orig-1"]))
        request["pulled"] = True
    app.write_catalogue(root, [], [orig, rescan])
    catalogue.commit_review(root, lambda db: measurement_review.save_record(db, "orig-1", request))
    if kind in ("independent", "legacy"):
        assert measurement_review.independent_review(root, _by_id(root)["orig-1"])
    monkeypatch.setattr(app, "measured_row", lambda lib, row: {"corners_seen": "4", "back_corners_seen": "4"})

    with closing(_open_app(root)) as api:
        assert api._check_sets() == 1

    after = _by_id(root)
    assert after["rescan-2"]["player"] == "TOM SEAVER"
    assert after["rescan-2"]["second_look"] == "review"
    rec = measurement_review.queue_records(root)["orig-1"]
    assert rec.get("pulled") is True
    if kind == "bare":
        # A request with unknown contributors cannot certify the detached group.
        assert "reason" not in rec
    else:
        if kind == "legacy":
            assert set(rec) - set(request) == {"binding", "signature", "group", "image"}
            assert rec["group"] == ["orig-1"]
            assert rec["binding"] and rec["signature"]
            assert {k: rec[k] for k in request} == request
        else:
            assert rec == request
        assert measurement_review.active(after["orig-1"], rec, library=root, group=[after["orig-1"]])
        if kind != "manual":
            assert measurement_review.grading_hold(after["orig-1"], rec)
            assert evidence_checks.holds(root, list(after.values()), grading=True)["orig-1"] == "measurement_hold"
