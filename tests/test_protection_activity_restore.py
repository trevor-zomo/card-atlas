"""Focused regression tests for F62 #2: activity undo and restore protection invariants."""

from __future__ import annotations

import base64
import hashlib
import io
from contextlib import closing
from http import HTTPStatus
from pathlib import Path
from unittest import mock

import numpy as np
import pytest
from PIL import Image, ImageDraw

from card_grading import (
    activity,
    app,
    app_cards,
    backup,
    capture,
    catalogue,
    duplicates,
    evidence_checks,
    grader,
    identify,
    measurement_review,
    page_identity,
    prices,
    protection,
    repairs,
    scans,
)
from test_protection import page as plastic_page
from test_repairs import card as repair_card

PAPER = (245, 245, 238)
BACKING = (198, 207, 215)


@pytest.fixture(autouse=True)
def _block_physical_and_network(monkeypatch):
    monkeypatch.setattr(capture, "scan_pages", mock.Mock(side_effect=AssertionError("scanner")))
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(identify, "_ask", mock.Mock(side_effect=AssertionError("network")))
    monkeypatch.setattr(grader, "grade_for_model", mock.Mock(side_effect=AssertionError("grader")))


def _open_app(library: Path) -> app.CardApp:
    api = app.CardApp(library, "", "")
    api._go_on = lambda: None
    api.reader_state = lambda **kw: {"reachable": False}
    api.grader_state = lambda **kw: {"reachable": False}
    api.guide_version = lambda: ""
    return api


def _make_face(seed: int) -> Image.Image:
    width, height, margin = 1500, 2100, 24
    image = Image.new("RGB", (width + 2 * margin, height + 2 * margin), BACKING)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((margin, margin, margin + width - 1, margin + height - 1), radius=10, fill=PAPER)
    border = 110
    color = ((36 + seed * 17) % 200, (72 + seed * 29) % 200, (138 + seed * 13) % 200)
    draw.rectangle(
        (margin + border, margin + border, margin + width - border - 1, margin + height - border - 1),
        fill=color,
    )
    # High-contrast seed-specific artwork keeps distinct cards' perceptual fingerprints separate.
    rng = np.random.default_rng(seed + 1000)
    tiles = rng.integers(25, 225, size=(12, 8, 3), dtype=np.uint8)
    art = Image.fromarray(tiles).resize(
        (width - 2 * (border + 60), height - 2 * (border + 60)),
        Image.Resampling.NEAREST,
    )
    image.paste(art, (margin + border + 60, margin + border + 60))
    return image


def _slight_variant(image: Image.Image, px: tuple[int, int, int]) -> Image.Image:
    copy = image.copy()
    copy.putpixel((750, 1050), px)
    return copy


def _save_jpeg(path: Path, image: Image.Image, *, comment: bytes = b"") -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    kwargs = {"comment": comment} if comment else {}
    image.save(buf, format="JPEG", quality=95, dpi=(600, 600), **kwargs)
    data = buf.getvalue()
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _jpeg_bytes(image: Image.Image, *, comment: bytes = b"", dpi: tuple[int, int] = (600, 600)) -> bytes:
    buf = io.BytesIO()
    kwargs = {"comment": comment} if comment else {}
    image.save(buf, format="JPEG", quality=95, dpi=dpi, **kwargs)
    return buf.getvalue()


def _ai_result(grade: int = 9) -> dict:
    probs = {str(g): (0.91 if g == grade else 0.01) for g in range(1, 11)}
    return {
        "grade": grade,
        "expected_grade": sum(int(g) * p for g, p in probs.items()),
        "probs": probs,
        "model": "test-v1",
    }


def _catalogue_columns() -> list[str]:
    return list(dict.fromkeys([
        *capture.CATALOGUE_COLUMNS,
        *app_cards.MEASURE_COLUMNS,
        *grader.AI_GRADE_COLUMNS,
        "measurement_revision",
        "protection",
        "protected_input_sha256",
        "front_page_pixels",
        "back_page_pixels",
        "same_as",
        "duplicate",
        "load_id",
        "sides",
        "card_size",
        "read_by",
        "own_grade",
        "value",
        "note",
        "price_ungraded",
        "price_product",
        "priced_at",
    ]))


def _make_row(
    library: Path,
    cid: str,
    f_img: Image.Image,
    b_img: Image.Image,
    *,
    batch: str = "Box1",
    load_id: str = "load-1",
    pos: str = "1",
    protection_val: str = "",
    same_as: str = "",
    duplicate: str = "",
    player: str = "PLAYER A",
    card_number: str = "1",
    own_grade: str = "",
    value: str = "",
    note: str = "",
) -> dict:
    f_rel = f"images/{batch}/{cid}_front.jpg"
    b_rel = f"images/{batch}/{cid}_back.jpg"
    f_sha = _save_jpeg(library / f_rel, f_img)
    b_sha = _save_jpeg(library / b_rel, b_img)
    return {
        "card_id": cid,
        "position": pos,
        "batch": batch,
        "scanned_at": f"2026-12-29T10:00:0{pos[-1] if pos[-1].isdigit() else '0'}",
        "load_id": load_id,
        "front_file": f_rel,
        "back_file": b_rel,
        "front_input_sha256": f_sha,
        "back_input_sha256": b_sha,
        "front_page_pixels": f"{f_sha}:{page_identity.pixels(library / f_rel)}",
        "back_page_pixels": f"{b_sha}:{page_identity.pixels(library / b_rel)}",
        "dpi": "600",
        "card_size": scans.STANDARD,
        "sides": capture.SIDES_CHECKED,
        "status": capture.STATUS_OK,
        "year": "1989",
        "brand": "TOPPS",
        "card_number": card_number,
        "player": player,
        "card_code": f"1989-TOPPS-{card_number}-{player.replace(' ', '')}",
        "read_by": "hand",
        "protection": protection_val,
        "same_as": same_as,
        "duplicate": duplicate,
        "own_grade": own_grade,
        "value": value,
        "note": note,
        "price_ungraded": "12.00" if value else "",
        "price_product": prices.BY_HAND if value else "",
        "priced_at": "2026-12-29" if value else "",
    }


def _snapshot_library(library: Path) -> dict:
    cols, rows = app.read_catalogue(library)
    media = {}
    for root_name in ("images", "originals"):
        folder = library / root_name
        if folder.is_dir():
            for path in sorted(folder.rglob("*")):
                if path.is_file():
                    media[str(path.relative_to(library))] = path.read_bytes()
    return {
        "columns": cols,
        "rows": rows,
        "csv": (library / capture.CATALOGUE_FILE).read_bytes() if (library / capture.CATALOGUE_FILE).is_file() else b"",
        "history": activity.history(library, limit=100),
        "queue": dict(measurement_review.queue_records(library)),
        "recovery": catalogue.review_data(library, "SELECT * FROM image_recovery"),
        "media": media,
    }


def _assert_withdrawn(row: dict) -> None:
    assert not any(row.get(k) for k in (*app_cards.MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS, "measurement_revision"))


@pytest.mark.parametrize("protected", [False, True])
def test_detached_scan_cannot_supply_a_previous_joint_grade_on_undo(tmp_path, protected):
    front, back = _make_face(33), _make_face(34)
    first = _make_row(tmp_path, "Box1-0001", front, back)
    peer = _make_row(tmp_path, "Box1-0002", _slight_variant(front, (180, 90, 40)),
                     _slight_variant(back, (100, 80, 50)), load_id="load-2", pos="2",
                     same_as=first["card_id"], duplicate=duplicates.RESCAN)
    rows = [first, peer]
    app_cards.measure_centering(tmp_path, rows, rows)
    for row in rows:
        grader.apply_grade_to_row(row, _ai_result(9), media=grader.pair_digest(tmp_path, row))
    assert first["ai_grade"] == "9" and "|" in first["measurement_media_sha256"]
    capture.write_catalogue(tmp_path / capture.CATALOGUE_FILE, _catalogue_columns(), rows)
    with closing(_open_app(tmp_path)) as api:
        cols, current = app.read_catalogue(tmp_path)
        protection.withdraw_measurements(current, {first["card_id"]})
        app_cards.measure_centering(tmp_path, [current[0]], [])
        single = activity.commit(tmp_path, "Remeasured alone", (cols, current), focus=first["card_id"])
        if protected:
            api.update_card(peer["card_id"], {"protection": protection.MANUAL})
        api.update_card(peer["card_id"], {"duplicate": duplicates.COPY})
        snapshot = _snapshot_library(tmp_path)
        assert not app_cards.same_card(snapshot["rows"])
        with pytest.raises(app.ApiError, match="linked|separated") as error:
            activity.undo(api, {"id": single})
        assert error.value.status == 409
        assert _snapshot_library(tmp_path) == snapshot


def test_measurement_undo_may_not_restore_a_grade_after_a_protected_owner_appears(tmp_path):
    front, back = _make_face(41), _make_face(42)
    first = _make_row(tmp_path, "Box1-0001", front, back)
    app_cards.measure_centering(tmp_path, [first], [first])
    first.update(centering_worst="55", scan_grade="9")
    capture.write_catalogue(tmp_path / capture.CATALOGUE_FILE, _catalogue_columns(), [first])
    with closing(_open_app(tmp_path)) as api:
        _, rows = app.read_catalogue(tmp_path)
        _, run = measurement_review.measure(api, rows, {first["card_id"]}, "Check", preview=True)
        action = dict(run_id=run["id"], card_ids=[first["card_id"]])
        measurement_review.decide(api, action | {"action": "apply"})
        owner = _make_row(tmp_path, "Box2-0001", front, back, batch="Box2", load_id="load-2", pos="2",
                          protection_val=protection.MANUAL)
        cols, rows = app.read_catalogue(tmp_path)
        capture.write_catalogue(tmp_path / capture.CATALOGUE_FILE, cols, [*rows, owner])
        before = _snapshot_library(tmp_path)
        assert evidence_checks.holds(tmp_path, before["rows"]) == {first["card_id"]: "protected"}
        with pytest.raises(app.ApiError, match="evidence|protected") as error:
            measurement_review.decide(api, action | {"action": "undo"})
        assert error.value.status == 409
        assert _snapshot_library(tmp_path) == before
        api.update_card(owner["card_id"], {"protection": ""})
        measurement_review.decide(api, action | {"action": "undo"})
        restored = app.read_catalogue(tmp_path)[1][0]
        assert restored["scan_grade"] == "9" and restored["centering_worst"] == "55"


def _card_view(api: app.CardApp, cid: str) -> dict:
    return next(c for c in api.state()["cards"] if c["card_id"] == cid)


# ---- Probe A: Undo mark-protected after independent protected owner arrives


@pytest.mark.parametrize("arrival", ["exact_pair", "exact_back", "rewrapped", "rotated", "deleted_owner"])
def test_undo_mark_protected_blocked_after_later_protected_owner_and_retry_succeeds(tmp_path, arrival):
    lib = tmp_path / "lib"
    lib.mkdir()
    img_bf, img_bb = _make_face(1), _make_face(2)
    img_af = _slight_variant(img_bf, (200, 100, 50))
    img_ab = _slight_variant(img_bb, (120, 90, 60))
    img_uf, img_ub = _make_face(30), _make_face(31)
    img_pf_other = _make_face(32)

    row_a = _make_row(lib, "Box1-0001", img_af, img_ab, pos="1", own_grade="8", value="25.00", note="Collector note")
    row_b = _make_row(
        lib, "Box1-0002", img_bf, img_bb, load_id="load-2", pos="2",
        same_as="Box1-0001", duplicate=duplicates.RESCAN,
    )
    row_u = _make_row(
        lib, "Box1-0003", img_uf, img_ub, load_id="load-3", pos="3",
        player="PLAYER U", card_number="99", own_grade="7", value="10.00", note="Keep intact",
    )
    app_cards.measure_centering(lib, [row_a, row_b], [row_a, row_b])
    app_cards.measure_centering(lib, [row_u], [row_u])
    for row, grade in ((row_a, 9), (row_b, 9), (row_u, 8)):
        grader.apply_grade_to_row(row, _ai_result(grade), media=grader.pair_digest(lib, row))
    duplicates.mark_look_alikes(lib, [row_a, row_b, row_u])
    capture.write_catalogue(lib / capture.CATALOGUE_FILE, _catalogue_columns(), [row_a, row_b, row_u])

    with closing(_open_app(lib)) as api:
        ev_id = api.update_card("Box1-0002", {"protection": protection.MANUAL})["activity_id"]
        after_mark = {r["card_id"]: r for r in app.read_catalogue(lib)[1]}
        assert after_mark["Box1-0002"]["protection"] == protection.MANUAL
        _assert_withdrawn(after_mark["Box1-0002"])
        assert not after_mark["Box1-0001"].get("ai_grade")
        assert after_mark["Box1-0003"]["ai_grade"] == "8"

        # Independent protected owner P arrives later without modifying A or B's undo guard.
        incoming = tmp_path / "incoming"
        incoming.mkdir()
        if arrival == "exact_pair":
            row_p = _make_row(
                lib, "Box2-0001", img_bf, img_bb, batch="Box2", load_id="load-4", pos="4",
                protection_val=protection.MANUAL,
            )
            cur_cols, rows = app.read_catalogue(lib)
            rows.append(row_p)
            protection.mark_repeats(lib, rows, {"Box2-0001"})
            capture.write_catalogue(lib / capture.CATALOGUE_FILE, cur_cols, rows)
            owner_id = "Box2-0001"
        elif arrival == "exact_back":
            (incoming / "001.jpg").write_bytes(_jpeg_bytes(img_pf_other))
            (incoming / "001_b.jpg").write_bytes((lib / row_b["back_file"]).read_bytes())
            added = capture.import_folder(incoming, lib, batch="Box2", protected=True)
            owner_id = added[0]["card_id"]
        elif arrival == "rewrapped":
            api.start = lambda title, fn, **kw: fn(app.Job(title, False))
            front_raw = _jpeg_bytes(img_pf_other)
            back_raw = _jpeg_bytes(img_bb, comment=b"rewrapped-back")
            api.upload_cards({
                "batch": "Box2",
                "upload_id": "prot-rewrap-1",
                "protected": True,
                "preserve_sides": True,
                "cards": [{
                    "front": base64.b64encode(front_raw).decode("ascii"),
                    "back": base64.b64encode(back_raw).decode("ascii"),
                }],
            })
            owner_id = next(r["card_id"] for r in app.read_catalogue(lib)[1] if r["batch"] == "Box2")
        elif arrival == "rotated":
            (incoming / "001.jpg").write_bytes(_jpeg_bytes(img_pf_other))
            with Image.open(lib / row_b["back_file"]) as decoded_back:
                decoded_back.transpose(Image.Transpose.ROTATE_90).save(incoming / "001_b.png", "PNG", dpi=(600, 600))
            added = capture.import_folder(incoming, lib, batch="Box2", protected=True)
            owner_id = added[0]["card_id"]
        else:
            (incoming / "001.jpg").write_bytes(_jpeg_bytes(img_pf_other))
            (incoming / "001_b.jpg").write_bytes((lib / row_b["back_file"]).read_bytes())
            added = capture.import_folder(incoming, lib, batch="Box2", protected=True)
            owner_id = added[0]["card_id"]
            owner_row = next(r for r in app.read_catalogue(lib)[1] if r["card_id"] == owner_id)
            del_owner_ev = api.delete_card(owner_id, version=activity.version(owner_row))["activity_id"]

        before_undo = _snapshot_library(lib)
        with pytest.raises(app.ApiError) as exc:
            activity.undo(api, {"id": ev_id})
        assert exc.value.status == HTTPStatus.CONFLICT
        assert owner_id in str(exc.value) and "Box1-0002" in str(exc.value)
        assert _snapshot_library(lib) == before_undo

        # Persisted backup reflects the clean pre-undo state and also blocks unsafe undo.
        bak_dir = tmp_path / "bak"
        bak_dir.mkdir()
        backup.back_up(lib, bak_dir)
        reopened_dir = bak_dir / lib.name
        with closing(_open_app(reopened_dir)) as reopened:
            by_id_bak = {r["card_id"]: r for r in app.read_catalogue(reopened_dir)[1]}
            assert by_id_bak["Box1-0002"]["protection"] == protection.MANUAL
            assert not by_id_bak["Box1-0002"].get("ai_grade") and not by_id_bak["Box1-0001"].get("ai_grade")
            assert by_id_bak["Box1-0003"]["ai_grade"] == "8"
            assert _card_view(reopened, "Box1-0001")["protection"] == ""
            with pytest.raises(app.ApiError) as bak_exc:
                activity.undo(reopened, {"id": ev_id})
            assert bak_exc.value.status == HTTPStatus.CONFLICT

        # Resolving the protected owner unblocks retry cleanly.
        if arrival == "deleted_owner":
            activity.undo(api, {"id": del_owner_ev})
        api.update_card(owner_id, {"protection": ""})
        res = activity.undo(api, {"id": ev_id})
        assert res["card_id"] == "Box1-0002"

    with closing(_open_app(lib)) as reopened_live:
        after_retry = {r["card_id"]: r for r in app.read_catalogue(lib)[1]}
        assert after_retry["Box1-0002"]["protection"] == ""
        assert after_retry["Box1-0002"]["ai_grade"] == "9"
        assert after_retry["Box1-0001"]["ai_grade"] == "9"
        assert after_retry["Box1-0001"]["own_grade"] == "8" and after_retry["Box1-0001"]["value"] == "25.00"
        assert after_retry["Box1-0003"]["ai_grade"] == "8"
        holds = evidence_checks.holds(lib, list(after_retry.values()), grading=True)
        if arrival == "rewrapped":
            # Clearing a protection label cannot assign a rewrapped photo
            # to two different fronts. Keep the history and withhold its grades.
            assert holds == {cid: "pair" for cid in ("Box1-0001", "Box1-0002", owner_id)}
            for cid in holds:
                view = _card_view(reopened_live, cid)
                assert not view.get("ai_grade") and not view.get("scan_grade")
        else:
            assert not ({"Box1-0001", "Box1-0002", "Box1-0003"} & holds.keys())
            assert _card_view(reopened_live, "Box1-0001")["ai_grade"] == "9"


def test_undo_mark_protected_blocked_for_detected_matching_face_and_allowed_for_unprotected_face(tmp_path):
    pytest.importorskip("cv2")
    lib = tmp_path / "lib"
    lib.mkdir()
    holder_path = tmp_path / "holder_front.png"
    clean_back_path = tmp_path / "clean_back.png"
    plastic_page().save(holder_path, dpi=(300, 300))
    repair_card(44).save(clean_back_path, dpi=(300, 300))
    holder_sha = capture.scanner_evidence.digest(holder_path)
    clean_back_sha = capture.scanner_evidence.digest(clean_back_path)

    img_f1, img_b1 = _make_face(4), _make_face(5)
    img_f2, img_b2 = _make_face(6), _make_face(7)
    row_match = _make_row(lib, "Box1-0001", img_f1, img_b1, pos="1")
    row_other = _make_row(lib, "Box1-0002", img_f2, img_b2, load_id="load-2", pos="2")
    orig_dir = lib / capture.ORIGINALS_DIR / "Box1"
    orig_dir.mkdir(parents=True, exist_ok=True)
    (orig_dir / "m_front.png").write_bytes(holder_path.read_bytes())
    (orig_dir / "o_back.png").write_bytes(clean_back_path.read_bytes())
    row_match.update(
        front_original="originals/Box1/m_front.png",
        front_input_sha256=holder_sha,
        front_page_pixels="",
    )
    row_other.update(
        back_original="originals/Box1/o_back.png",
        back_input_sha256=clean_back_sha,
        back_page_pixels="",
    )
    duplicates.mark_look_alikes(lib, [row_match, row_other])
    capture.write_catalogue(lib / capture.CATALOGUE_FILE, _catalogue_columns(), [row_match, row_other])

    with closing(_open_app(lib)) as api:
        ev_match = api.update_card("Box1-0001", {"protection": protection.MANUAL})["activity_id"]
        ev_other = api.update_card("Box1-0002", {"protection": protection.MANUAL})["activity_id"]

        added = capture.import_cards(
            [capture.CardScan(holder_path, clean_back_path)], lib, "Box2", preserve_sides=True,
        )
        assert added[0]["protection"] == protection.DETECTED
        assert added[0]["protected_input_sha256"] == holder_sha

        # Card sharing the detected-plastic face cannot be unprotected by Undo.
        before = _snapshot_library(lib)
        with pytest.raises(app.ApiError) as exc:
            activity.undo(api, {"id": ev_match})
        assert exc.value.status == HTTPStatus.CONFLICT
        assert added[0]["card_id"] in str(exc.value)
        assert _snapshot_library(lib) == before

        # Card sharing only the clean non-plastic back face can still be undone safely.
        activity.undo(api, {"id": ev_other})
        after = {r["card_id"]: r for r in app.read_catalogue(lib)[1]}
        assert after["Box1-0002"]["protection"] == ""
        assert after["Box1-0001"]["protection"] == protection.MANUAL


# ---- Probe B: Undo unprotect after copy was unmarked / jointly graded


@pytest.mark.parametrize("mode", ["jointly_graded_peer", "ungraded_loose_copy"])
def test_undo_unprotect_blocked_when_shared_copy_is_loose_and_retry_succeeds(tmp_path, mode):
    lib = tmp_path / "lib"
    lib.mkdir()
    img_bf, img_bb = _make_face(10), _make_face(11)
    img_af = _slight_variant(img_bf, (200, 100, 50))
    img_ab = _slight_variant(img_bb, (120, 90, 60))
    img_uf, img_ub = _make_face(40), _make_face(41)

    row_p = _make_row(
        lib, "Box0-0001", img_bf, img_bb, batch="Box0", load_id="load-0", pos="1",
        protection_val=protection.MANUAL,
    )
    row_a = _make_row(lib, "Box1-0001", img_af, img_ab, load_id="load-1", pos="2", own_grade="8", value="30.00")
    row_b = _make_row(
        lib, "Box1-0002", img_bf, img_bb, load_id="load-2", pos="3",
        same_as="Box1-0001", duplicate=duplicates.RESCAN, protection_val=protection.REUSED,
    )
    row_u = _make_row(
        lib, "Box1-0003", img_uf, img_ub, load_id="load-3", pos="4",
        player="UNRELATED", card_number="77",
    )
    app_cards.measure_centering(lib, [row_u], [row_u])
    grader.apply_grade_to_row(row_u, _ai_result(8), media=grader.pair_digest(lib, row_u))
    capture.write_catalogue(lib / capture.CATALOGUE_FILE, _catalogue_columns(), [row_p, row_a, row_b, row_u])

    with closing(_open_app(lib)) as api:
        ev_p = api.update_card("Box0-0001", {"protection": ""})["activity_id"]
        if mode == "jointly_graded_peer":
            ev_b = api.update_card("Box1-0002", {"protection": ""})["activity_id"]
            _, rows = app.read_catalogue(lib)
            _, run = measurement_review.measure(api, rows, {"Box1-0001"}, "Joint", preview=False)
            if run["pending"]:
                measurement_review.decide(api, {"run_id": run["id"], "action": "apply", "card_ids": ["Box1-0001"]})
            cur_cols, rows = app.read_catalogue(lib)
            for row in rows:
                if row["card_id"] in ("Box1-0001", "Box1-0002"):
                    grader.apply_grade_to_row(row, _ai_result(9), media=grader.pair_digest(lib, row))
            capture.write_catalogue(lib / capture.CATALOGUE_FILE, cur_cols, rows)
        else:
            with mock.patch.object(app, "measured_row", return_value={}):
                ev_b = api.update_card("Box1-0002", {"protection": ""})["activity_id"]

        before_undo = _snapshot_library(lib)
        with pytest.raises(app.ApiError) as exc:
            activity.undo(api, {"id": ev_p})
        assert exc.value.status == HTTPStatus.CONFLICT
        assert "Box1-0002" in str(exc.value) and "Box0-0001" in str(exc.value)
        assert _snapshot_library(lib) == before_undo

        # Persisted backup before resolution also blocks unsafe undo, and allows direct re-protection.
        bak_dir = tmp_path / "bak"
        bak_dir.mkdir()
        backup.back_up(lib, bak_dir)
        with closing(_open_app(bak_dir / lib.name)) as reopened_bak:
            with pytest.raises(app.ApiError) as bak_exc:
                activity.undo(reopened_bak, {"id": ev_p})
            assert bak_exc.value.status == HTTPStatus.CONFLICT
            reopened_bak.update_card("Box0-0001", {"protection": protection.MANUAL})
            bak_after = {r["card_id"]: r for r in app.read_catalogue(bak_dir / lib.name)[1]}
            assert bak_after["Box0-0001"]["protection"] == protection.MANUAL
            assert bak_after["Box1-0002"]["protection"] == protection.REUSED
            _assert_withdrawn(bak_after["Box1-0002"])
            assert not bak_after["Box1-0001"].get("ai_grade")

        # Resolve conflict by reversing newer steps on B first, then retry undoing ev_p.
        if mode == "jointly_graded_peer":
            measurement_review.decide(api, {"run_id": run["id"], "action": "undo", "card_ids": ["Box1-0001"]})
            cur_cols, rows = app.read_catalogue(lib)
            for row in rows:
                if row["card_id"] in ("Box1-0001", "Box1-0002"):
                    grader.clear_grade_from_row(row)
            capture.write_catalogue(lib / capture.CATALOGUE_FILE, cur_cols, rows)
        activity.undo(api, {"id": ev_b})
        activity.undo(api, {"id": ev_p})

    with closing(_open_app(lib)) as reopened:
        after = {r["card_id"]: r for r in app.read_catalogue(lib)[1]}
        assert after["Box0-0001"]["protection"] == protection.MANUAL
        assert protection.held(after["Box1-0002"])
        _assert_withdrawn(after["Box0-0001"])
        _assert_withdrawn(after["Box1-0002"])
        assert not after["Box1-0001"].get("ai_grade")
        assert after["Box1-0001"]["own_grade"] == "8" and after["Box1-0001"]["value"] == "30.00"
        assert after["Box1-0003"]["ai_grade"] == "8"
        assert _card_view(reopened, "Box1-0001")["protection"] == ""
        assert repairs.describe(
            reopened, after["Box1-0002"], {}, app_cards.load_places(list(after.values()), lib),
        )["protected"] is True


def test_undo_unprotect_not_shadowed_by_preexisting_protected_owner(tmp_path):
    """If P0 already protects B's front and P1 protects B's back, undoing P1's unprotect must not be shadowed."""
    lib = tmp_path / "lib"
    lib.mkdir()
    img_f, img_b = _make_face(50), _make_face(51)
    img_o1, img_o2 = _make_face(52), _make_face(53)
    row_p0 = _make_row(lib, "Box0-0001", img_f, img_o1, batch="Box0", load_id="load-0", pos="1",
                       protection_val=protection.MANUAL)
    row_p1 = _make_row(lib, "Box0-0002", img_o2, img_b, batch="Box0", load_id="load-1", pos="2",
                       protection_val=protection.MANUAL)
    row_b = _make_row(lib, "Box1-0001", img_f, img_b, batch="Box1", load_id="load-2", pos="3")
    capture.write_catalogue(lib / capture.CATALOGUE_FILE, _catalogue_columns(), [row_p0, row_p1, row_b])

    with closing(_open_app(lib)) as api:
        ev_p1 = api.update_card("Box0-0002", {"protection": ""})["activity_id"]
        before = _snapshot_library(lib)
        with pytest.raises(app.ApiError) as exc:
            activity.undo(api, {"id": ev_p1})
        assert exc.value.status == HTTPStatus.CONFLICT
        assert "Box1-0001" in str(exc.value) and "Box0-0002" in str(exc.value)
        assert _snapshot_library(lib) == before


# ---- Probe C: Restore deleted graded card after protected owner arrives (single, bulk, linked, backup)


@pytest.mark.parametrize("scenario", ["single_delete", "bulk_delete_with_unrelated", "deleted_linked_rescan"])
def test_restore_deleted_graded_card_blocked_after_protected_owner_and_retry_succeeds(tmp_path, scenario):
    lib = tmp_path / "lib"
    lib.mkdir()
    img_f, img_b = _make_face(20), _make_face(21)
    img_af = _slight_variant(img_f, (190, 95, 55))
    img_ab = _slight_variant(img_b, (115, 85, 65))
    img_cf, img_cb = _make_face(22), _make_face(23)

    if scenario == "deleted_linked_rescan":
        row_a = _make_row(lib, "Box1-0001", img_af, img_ab, pos="1", own_grade="8", value="20.00")
        row_target = _make_row(
            lib, "Box1-0002", img_f, img_b, load_id="load-2", pos="2",
            same_as="Box1-0001", duplicate=duplicates.RESCAN,
        )
        app_cards.measure_centering(lib, [row_a, row_target], [row_a, row_target])
        grader.apply_grade_to_row(row_a, _ai_result(9), media=grader.pair_digest(lib, row_a))
        grader.apply_grade_to_row(row_target, _ai_result(9), media=grader.pair_digest(lib, row_target))
        rows_init = [row_a, row_target]
        target_id = "Box1-0002"
    else:
        row_target = _make_row(lib, "Box1-0001", img_f, img_b, pos="1", own_grade="8", value="20.00")
        row_other = _make_row(
            lib, "Box1-0002", img_cf, img_cb, load_id="load-2", pos="2", player="PLAYER C", card_number="2",
        )
        app_cards.measure_centering(lib, [row_target, row_other], [row_target, row_other])
        grader.apply_grade_to_row(row_target, _ai_result(9), media=grader.pair_digest(lib, row_target))
        grader.apply_grade_to_row(row_other, _ai_result(8), media=grader.pair_digest(lib, row_other))
        rows_init = [row_target, row_other]
        target_id = "Box1-0001"
    duplicates.mark_look_alikes(lib, rows_init)
    capture.write_catalogue(lib / capture.CATALOGUE_FILE, _catalogue_columns(), rows_init)

    with closing(_open_app(lib)) as api:
        if scenario == "bulk_delete_with_unrelated":
            state = api.state()
            versions = {c["card_id"]: c["edit_version"] for c in state["cards"]}
            ev_del = api.delete_cards({
                "card_ids": ["Box1-0001", "Box1-0002"],
                "library_key": state["home"]["source"]["key"],
                "_versions": versions,
            })["activity_id"]
        else:
            cur = next(r for r in app.read_catalogue(lib)[1] if r["card_id"] == target_id)
            ev_del = api.delete_card(target_id, version=activity.version(cur))["activity_id"]

        # Protected copy P arrives sharing the deleted card's image(s) without modifying surviving cards.
        incoming = tmp_path / "incoming"
        incoming.mkdir()
        if scenario == "deleted_linked_rescan":
            (incoming / "001.jpg").write_bytes(_jpeg_bytes(_make_face(29)))
            (incoming / "001_b.jpg").write_bytes(_jpeg_bytes(img_b))
        else:
            (incoming / "001.jpg").write_bytes(_jpeg_bytes(img_f))
            (incoming / "001_b.jpg").write_bytes(_jpeg_bytes(img_b))
        added = capture.import_folder(incoming, lib, batch="Box2", protected=True)
        owner_id = added[0]["card_id"]

        before_restore = _snapshot_library(lib)
        with pytest.raises(app.ApiError) as exc:
            activity.undo(api, {"id": ev_del})
        assert exc.value.status == HTTPStatus.CONFLICT
        assert owner_id in str(exc.value) and target_id in str(exc.value)

        # Atomic failure: no card restored, no image files left on disk, no pending recovery.
        assert _snapshot_library(lib) == before_restore
        assert not (lib / row_target["front_file"]).exists()
        assert not (lib / row_target["back_file"]).exists()
        assert activity.history(lib, deleted=True)["items"][0]["id"] == ev_del

        # Persisted backup stays clean, also blocks restore, and allows retry after resolving P on the backup itself.
        bak_dir = tmp_path / "bak"
        bak_dir.mkdir()
        backup.back_up(lib, bak_dir)
        bak_lib = bak_dir / lib.name
        with closing(_open_app(bak_lib)) as reopened_bak:
            bak_by_id = {r["card_id"]: r for r in app.read_catalogue(bak_lib)[1]}
            assert target_id not in bak_by_id
            with pytest.raises(app.ApiError) as bak_exc:
                activity.undo(reopened_bak, {"id": ev_del})
            assert bak_exc.value.status == HTTPStatus.CONFLICT
            assert not (bak_lib / row_target["front_file"]).exists()

            # Resolving P on the reopened backup lets the legitimate restore succeed.
            reopened_bak.update_card(owner_id, {"protection": ""})
            restored_bak = activity.undo(reopened_bak, {"id": ev_del})
            assert restored_bak["restored"] is True
            bak_after = {r["card_id"]: r for r in app.read_catalogue(bak_lib)[1]}
            assert bak_after[target_id]["ai_grade"] == "9"
            assert (bak_lib / row_target["front_file"]).is_file()
            if scenario == "bulk_delete_with_unrelated":
                assert "Box1-0002" in bak_after and bak_after["Box1-0002"]["ai_grade"] == "8"
            elif scenario == "deleted_linked_rescan":
                assert bak_after["Box1-0001"]["ai_grade"] == "9"
                assert bak_after[target_id]["same_as"] == "Box1-0001"

        # Resolving P on the live library also lets retry succeed cleanly.
        api.update_card(owner_id, {"protection": ""})
        assert activity.undo(api, {"id": ev_del})["restored"] is True
        live_after = {r["card_id"]: r for r in app.read_catalogue(lib)[1]}
        assert live_after[target_id]["ai_grade"] == "9"
        assert (lib / row_target["front_file"]).is_file()


# ---- Direct protected-card grade restoration, derived linked peer undo, and background AI cleanup


def test_undo_cannot_reintroduce_grades_on_protected_card_or_derived_linked_peer(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    img_af, img_ab = _make_face(60), _make_face(61)
    img_bf = _slight_variant(img_af, (180, 90, 40))
    img_bb = _slight_variant(img_ab, (100, 80, 50))
    img_pf, img_pb = _make_face(62), _make_face(63)

    row_a = _make_row(lib, "Box1-0001", img_af, img_ab, pos="1")
    row_b = _make_row(
        lib, "Box1-0002", img_bf, img_bb, load_id="load-2", pos="2",
        same_as="Box1-0001", duplicate=duplicates.RESCAN,
    )
    # Legacy corrupted protected card carrying stale grades before cleanup.
    row_p = _make_row(
        lib, "Box1-0003", img_pf, img_pb, load_id="load-3", pos="3",
        player="PROTECTED", card_number="3",
    )
    app_cards.measure_centering(lib, [row_a, row_b], [row_a, row_b])
    app_cards.measure_centering(lib, [row_p], [row_p])
    for row in (row_a, row_b, row_p):
        grader.apply_grade_to_row(row, _ai_result(9), media=grader.pair_digest(lib, row))
    row_p["protection"] = protection.MANUAL
    capture.write_catalogue(lib / capture.CATALOGUE_FILE, _catalogue_columns(), [row_a, row_b, row_p])

    with closing(_open_app(lib)) as api:
        # Subcase A1: deleting a legacy protected card carrying stale grades cannot restore those grades via Undo.
        cols, rows = app.read_catalogue(lib)
        p_row = next(r for r in rows if r["card_id"] == "Box1-0003")
        ev_del_p = api.delete_card("Box1-0003", version=activity.version(p_row))["activity_id"]

        before_del_p = _snapshot_library(lib)
        with pytest.raises(app.ApiError) as exc_del_p:
            activity.undo(api, {"id": ev_del_p})
        assert exc_del_p.value.status == HTTPStatus.CONFLICT
        assert "Box1-0003" in str(exc_del_p.value)
        assert _snapshot_library(lib) == before_del_p
        assert not (lib / row_p["front_file"]).exists()

        # Subcase A2: unprotecting a legacy protected card with stale grades cannot be undone into protected+graded.
        row_p2 = _make_row(
            lib, "Box1-0004", _make_face(64), _make_face(65), load_id="load-4", pos="4",
            player="PROTECTED TWO", card_number="4",
        )
        app_cards.measure_centering(lib, [row_p2], [row_p2])
        grader.apply_grade_to_row(row_p2, _ai_result(9), media=grader.pair_digest(lib, row_p2))
        row_p2["protection"] = protection.MANUAL
        cols, rows = app.read_catalogue(lib)
        capture.write_catalogue(lib / capture.CATALOGUE_FILE, cols, [*rows, row_p2])
        with mock.patch.object(app, "measured_row", return_value={}):
            ev_unprot_p2 = api.update_card("Box1-0004", {"protection": ""})["activity_id"]

        before_p2 = _snapshot_library(lib)
        with pytest.raises(app.ApiError) as exc_p2:
            activity.undo(api, {"id": ev_unprot_p2})
        assert exc_p2.value.status == HTTPStatus.CONFLICT
        assert "Box1-0004" in str(exc_p2.value)
        assert _snapshot_library(lib) == before_p2

        # Subcase B: clearing A alone, then marking linked rescan B protected (which doesn't touch A);
        # undoing A's clear would reintroduce joint measurements/AI derived from now-protected B!
        cols, rows = app.read_catalogue(lib)
        protection.withdraw_measurements(rows, {"Box1-0001"})
        ev_clear_a = activity.commit(lib, "Cleared original grades", (cols, rows), focus="Box1-0001")
        api.update_card("Box1-0002", {"protection": protection.MANUAL})

        before_a = _snapshot_library(lib)
        with pytest.raises(app.ApiError) as exc_a:
            activity.undo(api, {"id": ev_clear_a})
        assert exc_a.value.status == HTTPStatus.CONFLICT
        assert "Box1-0001" in str(exc_a.value) and "Box1-0002" in str(exc_a.value)
        assert _snapshot_library(lib) == before_a


def test_undo_unprotect_clears_background_ai_grade_that_arrived_while_temporarily_loose(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    img_f, img_b = _make_face(70), _make_face(71)
    row_p = _make_row(lib, "Box1-0001", img_f, img_b, pos="1", protection_val=protection.MANUAL)
    capture.write_catalogue(lib / capture.CATALOGUE_FILE, _catalogue_columns(), [row_p])

    with closing(_open_app(lib)) as api:
        ev_unprot = api.update_card("Box1-0001", {"protection": ""})["activity_id"]
        # Simulate silent background AI grading (no Activity event).
        cols, rows = app.read_catalogue(lib)
        grader.apply_grade_to_row(rows[0], _ai_result(9), media=grader.pair_digest(lib, rows[0]))
        capture.write_catalogue(lib / capture.CATALOGUE_FILE, cols, rows)

        # Undoing unprotect succeeds and clears the silent AI grade so no grade persists on a protected card.
        activity.undo(api, {"id": ev_unprot})
        after = app.read_catalogue(lib)[1][0]
        assert after["protection"] == protection.MANUAL
        _assert_withdrawn(after)


# ---- Repair undo rollback when restored face is now owned by a protected card


def test_undo_repair_blocked_when_restoring_face_now_owned_by_protected_card_and_rolls_back_disk(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    img_old_f, img_old_b = _make_face(80), _make_face(81)
    img_new_f = _make_face(82)
    row_a = _make_row(lib, "Box1-0001", img_old_f, img_old_b, pos="1")
    app_cards.measure_centering(lib, [row_a], [row_a])
    grader.apply_grade_to_row(row_a, _ai_result(9), media=grader.pair_digest(lib, row_a))
    duplicates.mark_look_alikes(lib, [row_a])
    capture.write_catalogue(lib / capture.CATALOGUE_FILE, _catalogue_columns(), [row_a])

    with closing(_open_app(lib)) as api:
        detail = repairs.detail(api, "Box1-0001")
        req = {
            "card_id": "Box1-0001",
            "side": "front",
            "version": detail["card"]["version"],
            "photo": base64.b64encode(_jpeg_bytes(img_new_f)).decode("ascii"),
        }
        shown = repairs.preview(api, req)
        ev_rep = repairs.apply(api, req | {"preview": shown["preview"], "verified": True})["activity_id"]
        repaired_front_bytes = (lib / row_a["front_file"]).read_bytes()

        # Independent protected owner P arrives with the retired front face.
        incoming = tmp_path / "incoming"
        incoming.mkdir()
        (incoming / "001.jpg").write_bytes(_jpeg_bytes(img_old_f))
        (incoming / "001_b.jpg").write_bytes(_jpeg_bytes(_make_face(83)))
        owner_id = capture.import_folder(incoming, lib, batch="Box2", protected=True)[0]["card_id"]

        before_undo = _snapshot_library(lib)
        with pytest.raises(app.ApiError) as exc:
            activity.undo(api, {"id": ev_rep})
        assert exc.value.status == HTTPStatus.CONFLICT
        assert owner_id in str(exc.value) and "Box1-0001" in str(exc.value)
        assert _snapshot_library(lib) == before_undo
        assert (lib / row_a["front_file"]).read_bytes() == repaired_front_bytes

        # Unprotecting P allows retrying repair undo cleanly and restores original bytes & grade.
        api.update_card(owner_id, {"protection": ""})
        activity.undo(api, {"id": ev_rep})
        restored = next(r for r in app.read_catalogue(lib)[1] if r["card_id"] == "Box1-0001")
        assert restored["front_input_sha256"] == row_a["front_input_sha256"]
        assert restored["ai_grade"] == "9"


# ---- Safe routine undos and legitimate restores remain unblocked


def test_safe_routine_undos_and_legitimate_restores_succeed(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    img_af, img_ab = _make_face(90), _make_face(91)
    img_bf, img_bb = _make_face(92), _make_face(93)
    img_pf, img_pb = _make_face(94), _make_face(95)

    # 1. Loose A + independent single-pass measurement, linked to already-protected rescan B.
    row_a = _make_row(lib, "Box1-0001", img_af, img_ab, pos="1", own_grade="8", value="15.00")
    row_b = _make_row(
        lib, "Box1-0002", img_bf, img_bb, load_id="load-2", pos="2",
        same_as="Box1-0001", duplicate=duplicates.RESCAN, protection_val=protection.MANUAL,
    )
    # 2. Standalone protected P + reused copy R (stays reused while P is temporarily unmarked).
    row_p = _make_row(
        lib, "Box1-0003", img_pf, img_pb, load_id="load-3", pos="3",
        player="PLAYER P", card_number="3", protection_val=protection.MANUAL,
    )
    row_r = _make_row(
        lib, "Box1-0004", img_pf, img_pb, load_id="load-4", pos="4",
        player="PLAYER R", card_number="4", protection_val=protection.REUSED,
    )
    app_cards.measure_centering(lib, [row_a], [row_a])
    grader.apply_grade_to_row(row_a, _ai_result(8), media=grader.pair_digest(lib, row_a))
    independent = _make_row(
        lib, "Box1-0005", _make_face(97), _make_face(98), load_id="load-5", pos="5",
        player="PLAYER S", card_number="5", protection_val=protection.MANUAL,
    )
    capture.write_catalogue(lib / capture.CATALOGUE_FILE, _catalogue_columns(),
                            [row_a, row_b, row_p, row_r, independent])

    with closing(_open_app(lib)) as api:
        # Routine metadata edits on loose A (with linked protected B) and on protected P undo cleanly.
        ev_note_a = api.update_card("Box1-0001", {"note": "check edge"})["activity_id"]
        activity.undo(api, {"id": ev_note_a})
        assert next(r for r in app.read_catalogue(lib)[1] if r["card_id"] == "Box1-0001")["note"] == ""

        ev_note_p = api.update_card("Box1-0003", {"note": "top loader"})["activity_id"]
        activity.undo(api, {"id": ev_note_p})
        assert next(r for r in app.read_catalogue(lib)[1] if r["card_id"] == "Box1-0003")["note"] == ""

        # Routine undo of unprotecting P while R is still marked reused (not unmarked) succeeds.
        ev_unprot_p = api.update_card("Box1-0003", {"protection": ""})["activity_id"]
        activity.undo(api, {"id": ev_unprot_p})
        by_id = {r["card_id"]: r for r in app.read_catalogue(lib)[1]}
        assert by_id["Box1-0003"]["protection"] == protection.MANUAL
        assert by_id["Box1-0004"]["protection"] == protection.REUSED

        # Routine undo of rotate/swap on a protected card succeeds when no unprotected copy exists.
        ev_rot = api.rotate_card("Box1-0003", "front", 180)["activity_id"]
        activity.undo(api, {"id": ev_rot})
        assert next(r for r in app.read_catalogue(lib)[1] if r["card_id"] == "Box1-0003")["protection"] == (
            protection.MANUAL
        )

        # Routine undo of separating linked protected B from independently-measured loose A succeeds.
        ev_sep = api.update_card("Box1-0002", {"duplicate": duplicates.COPY})["activity_id"]
        activity.undo(api, {"id": ev_sep})
        by_id = {r["card_id"]: r for r in app.read_catalogue(lib)[1]}
        assert by_id["Box1-0002"]["duplicate"] == duplicates.RESCAN
        assert by_id["Box1-0001"]["ai_grade"] == "8"

        # The shared pair cannot receive a conflicting replacement partner.
        # A separate protected pair can be repaired, deleted and restored with
        # a bare measurement_revision token and no measurements or grades.
        detail_p = repairs.detail(api, "Box1-0003")
        rep_req = {
            "card_id": "Box1-0003",
            "side": "back",
            "version": detail_p["card"]["version"],
            "photo": base64.b64encode(_jpeg_bytes(_make_face(96))).decode("ascii"),
        }
        with pytest.raises(app.ApiError, match="independent image"):
            repairs.preview(api, rep_req)
        rep_req.update(card_id="Box1-0005", version=repairs.detail(api, "Box1-0005")["card"]["version"])
        shown_p = repairs.preview(api, rep_req)
        repairs.apply(api, rep_req | {"preview": shown_p["preview"], "verified": True})
        by_id = {r["card_id"]: r for r in app.read_catalogue(lib)[1]}
        assert by_id["Box1-0005"]["measurement_revision"]
        ev_del_p = api.delete_card("Box1-0005", version=activity.version(by_id["Box1-0005"]))["activity_id"]
        # Legitimate delete + backup + reopen + restore of loose graded A (no protected owner) succeeds.
        by_id = {r["card_id"]: r for r in app.read_catalogue(lib)[1]}
        ev_del_a = api.delete_card("Box1-0001", version=activity.version(by_id["Box1-0001"]))["activity_id"]

        bak_dir = tmp_path / "bak"
        bak_dir.mkdir()
        backup.back_up(lib, bak_dir)
        bak_lib = bak_dir / lib.name
        with closing(_open_app(bak_lib)) as reopened_bak:
            assert activity.undo(reopened_bak, {"id": ev_del_a})["restored"] is True
            assert activity.undo(reopened_bak, {"id": ev_del_p})["restored"] is True
            restored = {r["card_id"]: r for r in app.read_catalogue(bak_lib)[1]}
            assert restored["Box1-0001"]["ai_grade"] == "8" and restored["Box1-0001"]["protection"] == ""
            assert restored["Box1-0005"]["protection"] == protection.MANUAL
            assert not any(restored["Box1-0005"].get(k) for k in (*app_cards.MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS))
