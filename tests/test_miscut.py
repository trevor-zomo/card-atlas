"""A split sheet design needs inspection. A tight feed edge alone never does."""

import pytest
from PIL import Image

from synthetic_surround import textured_backing

pytest.importorskip("cv2")

from card_grading import (  # noqa: E402
    app,
    app_cards,
    capture,
    capture_quality,
    grader,
    miscut,
    prices,
    rescan_center,
    scans,
)
from card_grading.app_settings import ApiError, Job  # noqa: E402


def printed(*, stock=False, stripe=True, scale=1, backing=True, bleed=False):
    ink = (36, 68, 190) if stock else (215, 84, 60)
    card = Image.new("RGB", (750, 1050), (158, 140, 123) if stock else (243, 240, 238))
    card.paste(ink, (18, 0, 720, 1050 if bleed else 970))
    if stripe:
        card.paste(ink, (28, 1038, 720, 1050))
    if backing:
        card.paste((180, 186, 194), (0, 1045, 750, 1050))
    card = card.resize((750 * scale, 1050 * scale))
    scans.mark_edge(card, "top")
    return card


@pytest.mark.parametrize("scale", [1, 2])
@pytest.mark.parametrize("turn", [0, 90])
def test_adjacent_print_requires_two_backed_edges_and_a_paper_gap(scale, turn):
    def signal(**kwargs):
        return miscut.edge_band(scans.rotated_card(printed(scale=scale, **kwargs), turn), 300 * scale)

    front, back = signal(), signal(stock=True)
    assert (front, back) == ("white", "stock")
    assert miscut.possible(front, back) and miscut.possible(back, front)
    assert not miscut.possible(back, back)
    for ordinary in (signal(stripe=False), signal(backing=False), signal(bleed=True)):
        assert not ordinary
        assert not miscut.possible(front, ordinary)
    untracked = printed()
    untracked.info.clear()
    assert not miscut.edge_band(untracked, 300)
    assert not miscut.edge_band(printed(), None)


def measured_pair(tmp_path, batch):
    scans = tmp_path / "batch"
    scans.mkdir()
    for filename, color in (("card.png", (130, 40, 60)), ("card_b.png", (40, 80, 130))):
        image = textured_backing((778, 1078), filename)
        image.paste((245, 245, 238), (14, 14, 764, 1064))
        image.paste(color, (54, 54, 724, 1024))
        image.save(scans / filename, dpi=(300, 300))
    capture.import_folder(scans, tmp_path, batch)
    row, = app.read_catalogue(tmp_path)[1]
    app_cards.measure_centering(tmp_path, [row])
    return row


def test_feed_review_preserves_art_and_does_not_block_identification(tmp_path, monkeypatch):
    control = measured_pair(tmp_path, "clean")
    faces = [printed(), printed(stock=True), printed(), printed(stock=True, stripe=False)]
    # A missing first row is common to both pairs. Only one has adjacent ink on both sides.
    monkeypatch.setattr(capture, "CROP_WORKERS", 1)
    isolated = iter(faces)
    monkeypatch.setattr(capture.PageAnalysis, "isolate", lambda *args, **kwargs: (next(isolated), capture.NOTE_CUT_OFF))
    # An identical source on both sides correctly triggers the independent duplex hold.
    pages = [tmp_path / f"page_{i:04d}.tif" for i in range(1, 5)]
    for number, (face, path) in enumerate(zip(faces, pages, strict=True)):
        for y in range(110, 850, 15 + number):
            face.paste((232, 205, 88), (80, y, 640, y + 6))
        face.save(path, dpi=(300, 300))
    rows = capture.import_cards(capture.pair_scans(pages), tmp_path, "box", dpi=300)
    assert [r.get("miscut") for r in rows] == ["review", None]
    assert all(capture.is_cut_off(r) and r["status"] == "ok" for r in rows)
    with Image.open(tmp_path / rows[0]["front_file"]) as image:
        assert image.size == (750, 1050) and scans.feed_edge(image) == "top"
    service = app.CardApp(tmp_path)
    waiting = service.waiting([*rows, control])
    assert all(row in waiting[app.STEP_READ] for row in rows)
    # Both cut pairs can be identified. Only the complete, measured pair can be graded.
    assert waiting[app.STEP_GRADE] == [control]
    with pytest.raises(ApiError, match="paused"):
        service.ai_grade_card(rows[0]["card_id"])


def test_pre_add_review_keeps_a_cut_flag_separate_from_a_pairing_problem(tmp_path, monkeypatch):
    service = app.CardApp(tmp_path)
    job = Job("test", True, kind="scan")
    job.keep_load.set()
    review = capture_quality.load_review(service, job, {"check_before_add": True})
    page = tmp_path / "test.tif"
    printed().save(page)
    pair = [capture.CroppedPage(page, "", 300, 0, "standard", "top", band) for band in ("white", "stock")]
    monkeypatch.setattr(capture_quality, "inspect_pair", lambda *args, **kwargs: [])
    flag, = review([pair], [False], None)[1]
    assert flag["code"] == "miscut" and "both faces" in flag["advice"]
    assert [i["code"] for i in review([pair], [False], 0)[1]] == ["pair"]
    assert not review([[pair[0], None]], [False], None)


def sample(index=1):
    return dict(card_id=f"box-{index:04d}", batch="box", position=str(index), player="FRAN TARKENTON",
                card_code="1976-TOPPS-500-TARKENTON", year="1976", brand="TOPPS", card_number="500",
                status="ok", centering_worst="52", condition_grade="9", scan_grade="9", ai_grade="8",
                price_ungraded="17.00", price_psa8="230.00", category="Personal favorites",
                front_file=f"front{index}.jpg")


def test_review_and_clear_are_reversible_without_losing_manual_fields(tmp_path):
    (tmp_path / prices.GUIDE_FILE).write_text(
        "year,brand,card_number,player,price_ungraded,price_psa8,source,as_of\n"
        "1976,Topps,500,FRAN TARKENTON,17,230,example,2026-11-12\n")
    # Start with an archived duplex capture whose estimate can be verified again after review.
    row = measured_pair(tmp_path, "box")
    row.update({k: v for k, v in sample().items() if k not in row or not row[k]})
    assert prices.ai_grade(row) is None  # A grade alone cannot authenticate the old estimate.
    row.update(ai_probs=grader.format_probs({8: 1}), ai_expected="8.00")
    assert prices.ai_grade(row) == 8 and prices.scan_grade(row) == 9
    capture.write_catalogue(tmp_path / "cards.csv", list(row), [row, sample(2)])
    service = app.CardApp(tmp_path)
    cid = row["card_id"]
    with pytest.raises(ApiError, match="standard cut"):
        service.update_card(cid, {"miscut": "authenticated"})
    view = service.update_card(cid, {"miscut": "review"})
    assert view["needs_look"] and "miscut" in view["set_aside"]
    assert view["grade_review"]["action"] == "inspect"
    factors = view["grade_review"]["explanation"]["factors"]
    assert [f["area"] for f in factors] == ["centering", "edges"]
    assert all(f["limit"] is None and not f["binding"] and f["detail"] for f in factors)
    assert view["review_summary"]["grade"] is None
    assert not any(view[col] for col in ("price_ungraded", "ai_grade", "scan_grade", "condition_grade",
                                         "centering_worst", "long_grade", "judged_grade", "grading_gain"))
    assert not view["ai_prob_map"] and not view["ai_ev"]
    assert not any(prices.guide_prices(row | {"miscut": "review"}, [row])[field] for field in prices.PRICE_FIELDS)
    marked = service.update_card(cid, {"miscut": "marked", "_version": view["edit_version"]})
    assert "Marked as a miscut" in marked["review_summary"]["recommendation"]
    assert not marked["needs_look"] and marked["category"] == "Personal favorites"
    assert prices.price_library(tmp_path, redo=True) == (1, 1)
    held, other = capture.read_catalogue(tmp_path / "cards.csv")[1]
    assert held["price_note"] == miscut.PRICE_NOTE and not held["price_ungraded"]
    assert held["ai_grade"] == "8" and other["price_ungraded"] == "17.00" and not other.get("miscut")
    reset = service.update_card(cid, {"miscut": ""})
    assert (reset["ai_grade"], reset["scan_grade"], reset["price_ungraded"]) == ("8", "9", "17.00")
    service.update_card(cid, {"miscut": "marked", "value": "23", "own_grade": "4", "price_ungraded": "32"})
    prices.price_library(tmp_path, redo=True)
    manual = capture.read_catalogue(tmp_path / "cards.csv")[1][0]
    assert (manual["price_ungraded"], manual["own_grade"], manual["value"]) == ("32.00", "4", "23.00")
    assert not prices.grading_gain(manual, 25)
    assert app_cards.card_view(manual)["review_summary"]["grade"] == 4

    other_id = other["card_id"]
    service.update_card(other_id, {"miscut": "review"})
    unheld = service.update_card(other_id, {"miscut": "", "price_ungraded": "31"})
    assert unheld["price_product"] == prices.BY_HAND and unheld["price_ungraded"] == "31.00"
    assert not unheld["price_psa8"]


def _saved_copy(root, index):
    """Supply readable duplex evidence for a link, including distinct captures of each side."""
    row = sample(index)
    row.update(dpi="300", front_file=f"images/front{index}.jpg", back_file=f"images/back{index}.jpg")
    (root / "images").mkdir(exist_ok=True)
    for side, color in (("front", (130, 40, 60)), ("back", (40, 80, 130))):
        face = Image.new("RGB", (750, 1050), (245, 245, 238))
        face.paste(color, (40, 40, 710, 1010))
        face.paste((39, 148, 80), (144 + index, 220, 350, 375))
        face.save(root / row[side + "_file"], quality=95, dpi=(300, 300))
    return row


def test_absent_images_cannot_transfer_a_miscut_or_modify_the_original(tmp_path):
    original, repeat = sample(1), sample(2)
    repeat.update(miscut="review", duplicate="rescan", same_as=original["card_id"])
    capture.write_catalogue(tmp_path / "cards.csv", list(original), [original, repeat])
    before = app.read_catalogue(tmp_path)
    service = app.CardApp(tmp_path)
    try:
        with pytest.raises(ApiError, match="original files"):
            rescan_center.commit_links(service, list(original), [original, repeat], {repeat["card_id"]})
        assert app.read_catalogue(tmp_path) == before
    finally:
        service.close()


def test_only_a_linked_opposite_edge_scan_prompts_review_of_the_original(tmp_path):
    original, repeat, separate = (_saved_copy(tmp_path, i) for i in (1, 2, 3))
    repeat.update(miscut="review", duplicate="rescan", same_as=original["card_id"])
    rows = [original, repeat, separate]
    capture.write_catalogue(tmp_path / "cards.csv", list(original), rows)
    service = app.CardApp(tmp_path)
    rescan_center.commit_links(service, list(original), rows, {repeat["card_id"]})
    first, second, other = capture.read_catalogue(tmp_path / "cards.csv")[1]
    assert first["miscut"] == second["miscut"] == "review"
    assert not other.get("miscut") and other["price_ungraded"] == "17.00"
    service.update_card(first["card_id"], {"miscut": ""})
    assert not any(miscut.held(r) for r in capture.read_catalogue(tmp_path / "cards.csv")[1])

    # A later pass with no band cannot remove the collector's decision.
    service.update_card(first["card_id"], {"miscut": "marked"})
    columns, rows = capture.read_catalogue(tmp_path / "cards.csv")
    new = _saved_copy(tmp_path, 4) | {"duplicate": "rescan", "same_as": first["card_id"]}
    rows.append(new)
    capture.write_catalogue(tmp_path / "cards.csv", columns, rows)
    rescan_center.commit_links(service, columns, rows, {new["card_id"]})
    rows = capture.read_catalogue(tmp_path / "cards.csv")[1]
    assert [r.get("miscut", "") for r in rows] == ["marked", "marked", "", "marked"]
    assert not rows[-1]["price_ungraded"]
    service.update_card(new["card_id"], {"duplicate": "copy", "miscut": ""})
    rows = capture.read_catalogue(tmp_path / "cards.csv")[1]
    assert [r.get("miscut", "") for r in rows] == ["marked", "marked", "", ""]
