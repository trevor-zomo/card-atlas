"""A common design can orient two different prints. No result identifies a paper copy."""

import json
from threading import RLock
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    app_cards,
    capture,
    defect_evidence,
    duplicates,
    evidence_checks,
    grader,
    identity_review,
    rescan_center,
    scan_backing,
    scanner_evidence,
)
from card_grading.app_card_ops import CardOpsMixin
from card_grading.app_settings import DEFAULT_SETTINGS, ApiError, read_catalogue, write_catalogue
from card_grading.rescan_print import conflicting_print, print_disagreement


def _stat_card(seed: int) -> Image.Image:
    """Identical frame and headings, different printed numbers."""
    rng = np.random.default_rng(seed)
    g = np.full((896, 640), 215, np.uint8)
    cv2.rectangle(g, (20, 25), (620, 870), 35, 15)
    cv2.rectangle(g, (75, 90), (565, 220), 45, -1)
    cv2.putText(g, "Player profile", (100, 171), cv2.FONT_HERSHEY_DUPLEX, 1.8, 215, 4)
    for row in range(11):
        txt = " ".join(str(n) for n in rng.integers(100, 999, 5))
        cv2.putText(g, txt, (90, 277 + 46 * row), cv2.FONT_HERSHEY_DUPLEX, 1.20, 35, 2)
    cv2.rectangle(g, (75, 770), (365, 825), 115, -1)
    return Image.fromarray(g)


def test_same_print_can_differ_in_scale_tilt_and_lighting():
    a = _stat_card(0)
    b = a.crop((10, 28, 610, 864)).rotate(2).point(lambda v: 20 + v * .72).resize((450, 630))
    assert not conflicting_print(a, b)
    assert not conflicting_print(a, a.copy())


def test_weak_detail_small_image_and_local_change_abstain():
    a, b = _stat_card(0), _stat_card(1000)
    assert not conflicting_print(Image.new("L", a.size, 200), a)
    assert not conflicting_print(a, b.resize((160, 224)))
    patch = a.copy()
    patch.paste(b.crop((95, 200, 180, 300)), (95, 200))
    assert not conflicting_print(a, patch)


@pytest.mark.parametrize("turn", [Image.Transpose.ROTATE_90, Image.Transpose.ROTATE_180])
def test_repeated_layout_requires_content_disagreement(turn):
    a, b = (_stat_card(seed).transpose(turn) for seed in (0, 1000))
    assert print_disagreement(a, b) is True
    assert print_disagreement(b, a) is True
    assert print_disagreement(a, a.copy()) is False


def test_blurred_or_small_repeat_is_inconclusive():
    a = _stat_card(0)
    for reference in (a, _stat_card(1000)):
        blurred = cv2.GaussianBlur(np.asarray(a.resize((420, 588))), (0, 0), 4)
        assert print_disagreement(reference, Image.fromarray(blurred)) is None
        assert print_disagreement(reference, a.resize((319, 447))) is None


def test_perspective_same_print_stays_out_of_review():
    a = _stat_card(0)
    source = np.float32([[0, 0], [639, 0], [639, 895], [0, 895]])
    target = np.float32([[0, 0], [639, 64], [639, 831], [0, 895]])
    warp = cv2.getPerspectiveTransform(source, target)
    b = Image.fromarray(cv2.warpPerspective(np.asarray(a), warp, a.size, borderValue=56))
    assert print_disagreement(a, b) is False


def test_no_trustworthy_registration_is_inconclusive(monkeypatch):
    def no_fit(*args, **kwargs):
        raise cv2.error("unavailable")

    monkeypatch.setattr(cv2, "goodFeaturesToTrack", no_fit)
    assert print_disagreement(_stat_card(0), _stat_card(1000)) is None


@pytest.mark.parametrize("wrong", [True, False])
def test_rescan_confirm_photo_still_checks_both_prints(tmp_path, monkeypatch, wrong):
    def blocked(*args, **kwargs):
        pytest.fail("Scanner access during photo review")

    for name in ("scanner_installed", "list_scanners", "find_scanner", "inspect_scanner", "scan_pages",
                 "scan_into_library"):
        monkeypatch.setattr(capture, name, blocked)

    (tmp_path / "images").mkdir()
    front = _stat_card(3)
    backs = [_stat_card(0), _stat_card(1000 if wrong else 0).transpose(Image.Transpose.ROTATE_90)]
    assert defect_evidence.artwork_turns(*backs) == 3
    rows = []
    for idx, back in enumerate(backs):
        row = dict(card_id=f"scan-{idx}", batch="test", position=str(idx + 1), card_code="1976-TOPPS-10-TEST",
                   player="TEST", front_file=f"images/f{idx}.png", back_file=f"images/b{idx}.png",
                   capture_source="photo", scanned_at="2026-01-01", second_look="review" if idx else "")
        front.save(tmp_path / row["front_file"])
        back.save(tmp_path / row["back_file"])
        rows.append(row)

    write_catalogue(tmp_path, list(rows[0]), rows)
    before = read_catalogue(tmp_path)[1]
    app = SimpleNamespace(library=tmp_path, lock=RLock(), _require_idle_writer=lambda: None)
    options = dict(card_id="scan-1", target_id="scan-0", decision="link", code=rows[0]["card_code"],
                   stamp=rows[1]["scanned_at"], target_stamp=rows[0]["scanned_at"])
    compared = rescan_center.alignment(app, "scan-1", "scan-0")
    assert compared.get("print_conflict", []) == (["back"] if wrong else [])
    if wrong:
        assert app_cards.borders_apart(tmp_path, rows[0], rows[1]) is None
        with pytest.raises(ApiError) as error:
            rescan_center.resolve(app, options)
        assert error.value.status == 409 and "Printed details disagree" in str(error.value)
        assert read_catalogue(tmp_path)[1] == before
    else:
        assert rescan_center.resolve(app, options)["linked"]
        reread = read_catalogue(tmp_path)[1][1]
        assert reread["duplicate"] == duplicates.RESCAN
        assert reread["same_as"] == "scan-0"


def test_low_detail_first_face_does_not_mask_later_print_conflict(tmp_path):
    (tmp_path / "images").mkdir()
    rows = []
    for idx, seed in enumerate((0, 0, 1000)):
        front, back = _stat_card(3), _stat_card(seed)
        if idx == 0:
            front, back = (im.resize((310, 434)) for im in (front, back))
        row = dict(card_id=f"scan-{idx}", front_file=f"images/f{idx}.png", back_file=f"images/b{idx}.png",
                   capture_source="photo")
        front.save(tmp_path / row["front_file"])
        back.save(tmp_path / row["back_file"])
        rows.append(row)

    for i, j, k in ((1, 0, 2), (0, 1, 2)):
        measured = app_cards.measured_row(tmp_path, rows[i], (rows[j], rows[k]))
        assert measured.get(scan_backing.COLUMN) == "print"
        assert not measured.get("corners_seen")


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("face", ["front", "back"])
def test_different_prints_block_inventory_link_even_when_other_face_is_empty(tmp_path, face, held):
    rows = []
    for i in range(2):
        filename = f"{i}.png"
        image = _stat_card(8) if i == 0 else _stat_card(14).transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        image.save(tmp_path / filename)
        rows.append(dict(card_id=f"old-{i}", batch="Legacy", scanned_at=str(i), card_code="identical",
                         capture_source="photo", front_file="", back_file="", second_look="review" if i else "",
                         protection="manual" if i and held else ""))
        rows[-1][face + "_file"] = filename
    write_catalogue(tmp_path, list(rows[0]), rows)
    service = SimpleNamespace(library=tmp_path, lock=RLock(), _require_idle_writer=lambda: None)
    before = read_catalogue(tmp_path)[1]
    panel = rescan_center.alignment(service, "old-1", "old-0")
    assert panel.get("unaligned") == [face]
    with pytest.raises(ApiError, match="align") as exc:
        rescan_center.resolve(service, dict(card_id="old-1", target_id="old-0", code="identical",
                                           stamp="1", target_stamp="0", decision="link"))
    assert exc.value.status == 409 and read_catalogue(tmp_path)[1] == before


def test_uniform_interior_gives_no_conflict_even_with_different_borders():
    first = Image.new("L", (600, 840), 125)
    first.paste(25, (42, 58, 565, 776))
    assert defect_evidence.artwork_registration(_stat_card(1), first) == (None, False)
    assert defect_evidence.artwork_registration(first, _stat_card(1)) == (None, False)


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
@pytest.mark.parametrize("seed", [8, 14])
def test_a_mirrored_layout_never_supplies_corner_orientation(turn, seed):
    a = _stat_card(8)
    b = _stat_card(seed).rotate(turn, expand=True)
    assert defect_evidence.artwork_registration(a, b) == ((4 - turn // 90) % 4, False)
    flipped = b.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    assert defect_evidence.artwork_registration(a, flipped) == (None, True)
    assert defect_evidence.artwork_turns(a, flipped) is None


def test_review_advice_retains_both_rows_and_masks_earlier_estimates():
    old = dict(backing_sites="print", scan_grade="10", ai_grade="10", condition_grade="10")
    view = app_cards.for_review(old)
    assert not view["ai_grade"] and not view["scan_grade"]
    assert scan_backing.advice(view) == ("verify", scan_backing.PRINT_ADVICE)
    assert old["ai_grade"] == old["condition_grade"] == old["scan_grade"] == "10"


@pytest.mark.parametrize("disagree", [False, True])
def test_keep_separate_does_not_verify_a_disputed_pair(tmp_path, disagree):
    rows = []
    previous = [{"code": "glare", "side": "front"}]
    for i in (0, 1):
        front, back = f"f{i}.png", f"b{i}.png"
        _stat_card(4).save(tmp_path / front)
        _stat_card(1000 if i and disagree else 0).save(tmp_path / back)
        rows.append(dict(card_id=f"copy-{i}", batch="Copies", scanned_at=str(i), front_file=front, back_file=back,
                         capture_source="photo", second_look="review" if i else "", card_code="1976-TOPPS-10-TEST",
                         capture_checks=json.dumps(previous) if i else ""))
    write_catalogue(tmp_path, list(rows[0]), rows)
    service = SimpleNamespace(library=tmp_path, lock=RLock(), _require_idle_writer=lambda: None)
    before = read_catalogue(tmp_path)[1]
    result = rescan_center.resolve(service, dict(card_id="copy-1", stamp="1", decision="separate"))
    first, copy = read_catalogue(tmp_path)[1]
    assert {k: v for k, v in first.items() if v} == {k: v for k, v in before[0].items() if v}
    assert copy["duplicate"] == duplicates.COPY and duplicates.original(copy)
    assert result.get("check_pair", False) is disagree
    assert capture.pair_flagged(copy) is identity_review.needs_pair_check(tmp_path, copy) is disagree
    if disagree:
        assert not grader.batch_eligible(copy)
        fields = dict(year="1976", brand="Topps", card_number="10", player="TEST")
        with pytest.raises(ApiError, match="both scans"):
            identity_review.apply_identity(service, copy, {}, fields)
        identity_review.apply_identity(service, copy, {}, fields, checked_pair=True)
        assert not capture.pair_flagged(copy)
    assert json.loads(copy["capture_checks"]) == previous
    activity.undo(service, {"id": result["activity_id"]})
    assert [{k: v for k, v in r.items() if v} for r in read_catalogue(tmp_path)[1]] == [
        {k: v for k, v in r.items() if v} for r in before]


@pytest.mark.parametrize("missing", [0, 1])
def test_transfer_print_veto_applies_to_back_only_rows(tmp_path, monkeypatch, missing):
    def forbidden(*a, **kw):
        pytest.fail("Unexpected scanner access")

    for method in (
        "scanner_installed",
        "find_scanner",
        "list_scanners",
        "inspect_scanner",
        "scan_pages",
        "scan_into_library",
    ):
        monkeypatch.setattr(capture, method, forbidden)
    source, lib = tmp_path / "pages", tmp_path / "lib"
    source.mkdir()
    for i, seed in enumerate((0, 1000)):
        front = Image.new("RGB", (750, 1050), "white")
        front.paste((42, 80, 155), (55, 50, 695, 1000))
        front.paste((117, 126, 46 + i), (170, 650, 590, 860))
        front.save(source / f"page_{2 * i + 1:04d}.tif", dpi=(300, 300))
        _stat_card(seed).convert("RGB").resize(front.size).save(source / f"page_{2 * i + 2:04d}.tif", dpi=(300, 300))
    files = {p.name: {"sha256": scanner_evidence.digest(p)} for p in source.glob("*.tif")}
    scanner_evidence.atomic_json(source / "transfer.json", {"files": files})
    capture.import_folder(source, lib, "Box", preserve_sides=True)
    cols, rows = read_catalogue(lib)
    first, new = rows
    for row in rows:
        row.update(card_code="same", player="TEST")
    new.update(second_look="review", same_as="")
    for field in rows[missing]:
        if field.startswith("front_"):
            rows[missing][field] = ""
    write_catalogue(lib, cols, rows)
    before = read_catalogue(lib)[1]
    assert all(r.get("source_digest") and app_cards.intact_sources(lib, r) for r in before)
    assert not evidence_checks.holds(lib, before)
    api = SimpleNamespace(library=lib, lock=RLock(), _require_idle_writer=lambda: None)
    assert rescan_center.alignment(api, new["card_id"], first["card_id"])["print_conflict"] == ["back"]
    with pytest.raises(ApiError, match="Printed details"):
        rescan_center.resolve(
            api,
            dict(
                card_id=new["card_id"],
                target_id=first["card_id"],
                decision="link",
                stamp=new["scanned_at"],
                target_stamp=first["scanned_at"],
                code="same",
            ),
        )
    assert read_catalogue(lib)[1] == before


class _OfflineReview(CardOpsMixin):
    mac_reader_only = False
    require_external_services = app.CardApp.require_external_services

    def __init__(self, root):
        self.library, self.lock = root, RLock()

    def settings(self):
        return DEFAULT_SETTINGS

    def _require_idle_writer(self):
        pass

    def grader_state(self):
        pytest.fail("Unresolved copies cannot dispatch a model request")


@pytest.mark.parametrize("route", ["edit", "bulk", "pending", "renumbered", "stale", "sharp_peer", "legacy"])
def test_every_copy_decision_retains_contradictory_faces(tmp_path, route):
    (tmp_path / "images").mkdir()
    rows = []
    for i, seed in enumerate((0, 0, 1000) if route == "sharp_peer" else (0, 1000)):
        linked = i == 1 and route in ("sharp_peer", "legacy")
        pending = i and not linked and route not in ("edit", "bulk")
        row = dict(card_id=f"copy{i}", batch="Old", scanned_at=str(i), status="ok", sides="checked",
                   front_file=f"images/f{i}.png", back_file=f"images/b{i}.png", capture_source="photo",
                   card_code="1976-TOPPS-10-TEST", player="TEST", year="1976", brand="TOPPS", card_number="10",
                   second_look="review" if pending else "", same_as="copy0" if i and not pending else "",
                   duplicate="rescan" if linked else "", rescan_target="copy0" if pending else "",
                   rescan_stamp="old" if route == "stale" else "0", scan_grade="9", ai_grade="9",
                   condition_grade="9", centering_worst="53", corners_seen="4", back_corners_seen="4")
        _stat_card(3).save(tmp_path / row["front_file"])
        back = _stat_card(seed)
        if not i and route == "sharp_peer":
            back = back.resize((300, 420))
        back.save(tmp_path / row["back_file"])
        rows.append(row)
    write_catalogue(tmp_path, list(rows[0]), rows)
    service = _OfflineReview(tmp_path)
    cid = rows[-1]["card_id"]
    media = {p: p.read_bytes() for p in (tmp_path / "images").iterdir()}
    if route == "legacy":
        assert set(evidence_checks.holds(tmp_path, rows, grading=True).values()) == {"print"}
        details = service.inspect_boundary("copy0", "back", with_defects=True)["defects"]
        assert not details["evidence"]["aligned"] and not details["ceiling"]
        return
    if route == "edit":
        service.update_card(cid, {"duplicate": "copy"})
    elif route == "bulk":
        service.decide_duplicates({"duplicate": "copy", "card_ids": [cid]})
    else:
        if route == "renumbered":
            service.update_card(cid, {"card_number": "11"})
        if route == "pending":
            with pytest.raises(ApiError):
                service.ai_grade_card(cid)
            assert not service.measure_card(cid)["scan_grade"]
        result = rescan_center.resolve(service, dict(card_id=cid, decision="separate", stamp=rows[-1]["scanned_at"]))
        assert result["check_pair"]
    originals = read_catalogue(tmp_path)[1]
    assert capture.pair_flagged(originals[-1]) and not grader.batch_eligible(originals[-1])
    assert not any(capture.pair_flagged(row) for row in originals[:-1])
    assert not list(service._printed_copies(originals, originals[0], ""))
    assert all(p.read_bytes() == data for p, data in media.items())
