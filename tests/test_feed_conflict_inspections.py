"""Clipped duplex feed contradictions and unmeasured inspection limits (F65 #6)."""

from __future__ import annotations

import hashlib
from contextlib import closing
from pathlib import Path

import pytest
from PIL import Image

from card_grading import (
    app,
    app_cards,
    capture,
    evidence_checks,
    grader,
    identify,
    repairs,
    scan_backing,
    scans,
)
from test_blank_feed_conflict import _jpeg_bytes
from test_clipped_centering import paper


@pytest.fixture(autouse=True)
def _stub_external(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Unexpected external hardware/network/grader access during offline test")

    for name in (
        "scanner_installed",
        "list_scanners",
        "find_scanner",
        "inspect_scanner",
        "scan_pages",
        "scan_into_library",
    ):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(identify, "_ask", forbidden)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)


def _marked(size: tuple[int, int], edge: str, dpi: int | None = None) -> Image.Image:
    image = Image.new("RGB", size)
    if edge:
        scans.mark_edge(image, edge)
    if dpi is not None:
        image.info["dpi"] = (dpi, dpi)
    return image


def _open_app(library: Path) -> app.CardApp:
    return app.CardApp(library, "", "")


def _assert_no_inspection_limit(view: dict) -> None:
    report = view["defects"]
    assert report["ceiling"] is None
    assert report["without_shadows"] is None
    assert report["limiters"] == []
    assert report["duplex"] == {"status": "pair_warning"}
    for key in ("severity", "precision", "recovery", "lines", "texture", "scanner_profile"):
        assert key not in report
    for detail in report["corners"].values():
        for key, value in detail.items():
            if key.startswith("without_"):
                assert value is None
    for detail in report["edges"].values():
        assert detail.get("without_marks") is None
    assert "feed_review" not in view


@pytest.mark.parametrize(
    ("front_spec", "back_spec"),
    [
        # Calibrated perpendicular widths with similarly clipped transport spans (repro_6 case 3 + variants).
        (((750, 630), "top", 300), ((600, 1050), "left", 300)),
        (((750, 600), "top", 300), ((600, 1050), "left", 300)),
        (((750, 570), "top", 300), ((600, 1050), "left", 300)),
        (((750, 630), "top", 300), ((1200, 2100), "left", 600)),
        (((750, 540), "top", 300), ((645, 1050), "left", 300)),
        (((750, 840), "top", 300), ((1500, 2100), "left", None)),
        (((750, 840), "top", 300), ((600, 1050), "left", None)),
        (((750, 630), "top", 300), ((1200, 2100), "left", None)),
        (((675, 570), "top", 300), ((555, 938), "left", 300)),  # Mini 2.25"x1.9" vs 3.125"x1.85"
        # Existing calibrated opposing-span clipping criterion remains rejected.
        (((750, 840), "top", 300), ((600, 1050), "left", 300)),
        # Mixed/unscaled 8-15% transport clipping (repro_6 cases 1-2 + symmetric/same-scale variants).
        (((750, 1050), "top", 300), ((1275, 2100), "left", None)),
        (((750, 966), "top", None), ((1380, 2100), "left", None)),
        (((750, 892), "top", 300), ((1275, 2100), "left", None)),
        (((750, 892), "top", None), ((638, 1050), "left", None)),
        (((750, 892), "top", None), ((1500, 2100), "left", None)),
        # Existing reciprocal unscaled case remains rejected (not relaxed).
        (((750, 1050), "top", 300), ((536, 750), "left", None)),
    ],
)
def test_contradictory_feeds_catches_calibrated_and_clipped_perpendicular_pairs(front_spec, back_spec):
    front = _marked(*front_spec)
    back = _marked(*back_spec)
    assert app_cards.contradictory_pass(front, back)
    assert app_cards.contradictory_pass(back, front)


@pytest.mark.parametrize(
    ("front_spec", "back_spec"),
    [
        # Pure calibrated DPI/scale errors stay with scale checks rather than alignment.
        (((750, 1050), "top", 300), ((750, 1050), "top", 600)),
        (((750, 1050), "top", 300), ((750, 1050), "top", 150)),
        (((750, 1050), "top", 300), ((750, 525), "top", 150)),
        (((750, 630), "top", 300), ((750, 630), "top", 600)),
        # Genuine calibrated severely clipped transport (past square, turned upright).
        (((750, 1050), "top", 300), ((900, 1500), "right", 600)),
        (((750, 840), "top", 300), ((1200, 1500), "left", 600)),
        # Genuine same-scale uncalibrated severely clipped past square (leading pixels match).
        (((1500, 2100), "top", None), ((900, 1500), "right", None)),
        (((1500, 2100), "top", None), ((1260, 1500), "right", None)),
        # Genuine 2x uncalibrated pass clipped 35-40% past square.
        (((750, 1050), "top", None), ((1365, 1500), "right", None)),
        (((750, 1050), "top", None), ((1260, 1500), "right", None)),
        # Genuine shifted / clipped passes at 1x and 2x scales.
        (((750, 1050), "top", None), ((825, 950), "top", None)),
        (((750, 1050), "top", 300), ((1500, 1785), "top", None)),
        (((750, 1050), "right", 300), ((1275, 2100), "right", None)),
        # Unmarked photos never trigger feed contradiction.
        (((750, 1050), "", 300), ((1275, 2100), "", None)),
    ],
)
def test_contradictory_feeds_preserves_legitimate_and_pure_scale_error_pairs(front_spec, back_spec):
    front = _marked(*front_spec)
    back = _marked(*back_spec)
    assert not app_cards.contradictory_pass(front, back)
    assert not app_cards.contradictory_pass(back, front)


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
@pytest.mark.parametrize("base_edge", ["top", "right"])
@pytest.mark.parametrize("dpi_pair", [(300, 600), (300, None), (None, None)])
@pytest.mark.parametrize("clip", [1.0, 0.92, 0.85])
def test_legitimate_quarter_rotated_scaled_and_shifted_passes_allowed(turn, base_edge, dpi_pair, clip):
    front_dpi, back_dpi = dpi_pair
    front = _marked((750, 1050), base_edge, front_dpi)
    if base_edge == "top":
        back_raw = _marked((1500, round(2100 * clip)), "top", back_dpi)
    else:
        back_raw = _marked((round(1500 * clip), 2100), "right", back_dpi)
    back = scans.rotated_card(back_raw, turn)
    if back_dpi is not None:
        back.info["dpi"] = (back_dpi, back_dpi)
    assert not app_cards.contradictory_pass(front, back)
    assert not app_cards.contradictory_pass(back, front)


def test_contradictory_feeds_rejects_degenerate_zero_spans():
    assert not app_cards.contradictory_feeds((0, 1050, None), (2100, 0, None))
    assert not app_cards.contradictory_feeds((750, 0, 300.0), (1050, 600, 300.0))


@pytest.mark.parametrize(
    ("case_name", "front_size", "front_dpi", "back_size", "back_dpi", "row_dpi"),
    [
        ("same_scale_unmeasured", (750, 1050), 300, (750, 1050), 300, "300"),
        ("mixed_15pct_clip", (750, 1050), 300, (1275, 2100), None, ""),
        ("unscaled_8pct_both", (750, 966), None, (1380, 2100), None, ""),
        ("calibrated_similar_clip", (750, 630), 300, (600, 1050), 300, "300"),
        ("unequal_clip", (750, 540), 300, (645, 1050), 300, "300"),
        ("mixed_short", (750, 840), 300, (1500, 2100), None, ""),
        ("untagged_back", (750, 840), 300, (600, 1050), None, "300"),
        ("both_past_square", (750, 630), 300, (1200, 2100), None, ""),
    ],
)
def test_unmeasured_conflicting_pair_exposes_no_limit_while_keeping_intake_and_repair_open(
    tmp_path, case_name, front_size, front_dpi, back_size, back_dpi, row_dpi
):
    lib = tmp_path / case_name
    (lib / "images").mkdir(parents=True)
    app.save_settings(lib, {"auto": False, "notify": False})
    row = dict(
        card_id="s1",
        batch="Box",
        front_file="images/f.jpg",
        back_file="images/b.jpg",
        dpi=row_dpi,
        status=capture.STATUS_OK,
        sides=capture.SIDES_CHECKED,
    )
    front_img = paper(100, 100, reverse=False).resize(front_size)
    back_img = paper(100, 100, reverse=True).resize(back_size)
    (lib / row["front_file"]).write_bytes(_jpeg_bytes(front_img, edge="top", dpi=front_dpi))
    (lib / row["back_file"]).write_bytes(_jpeg_bytes(back_img, edge="left", dpi=back_dpi))
    app.write_catalogue(lib, [], [row])
    rows = app.read_catalogue(lib)[1]

    # Review/inspection helper detects the conflict (including via a symlinked root),
    # while intake and repair holds stay clear for an unmeasured card.
    assert evidence_checks.inconsistent_feed(lib, rows[0]) is True
    alias = tmp_path / f"link-{case_name}"
    alias.symlink_to(lib, target_is_directory=True)
    assert evidence_checks.inconsistent_feed(alias, rows[0]) is True
    assert evidence_checks.holds(lib, rows) == {}
    assert evidence_checks.holds(lib, rows, grading=True) == {}

    with closing(_open_app(lib)) as api:
        for side in ("front", "back"):
            view = api.inspect_boundary("s1", side, with_defects=True)
            _assert_no_inspection_limit(view)
            evidence = api.card_evidence("s1", side)
            assert evidence["ceiling"] is None
            assert evidence["other_limited"] is False
            assert evidence["centering_limited"] is False
            assert not any(finding["limited"] for finding in evidence["findings"])

        # Intake queue and Scan repair remain unblocked.
        waiting = api.waiting(rows)
        assert [r["card_id"] for r in waiting["measure"]] == ["s1"]
        assert [r["card_id"] for r in waiting["read"]] == ["s1"]
        repair_view = repairs.detail(api, "s1")
        assert repair_view["card"]["card_id"] == "s1"

        # Measuring protects the alignment conflict without exposing any scan grade.
        assert app_cards.measured_row(lib, rows[0]) == {scan_backing.COLUMN: "alignment"}
        measured = api.measure_card("s1")
        assert measured["measurement_run"]["protected"] == 1
        assert measured["measurement_run"]["saved"] == 0
        assert not measured.get("scan_grade")
        assert not app.read_catalogue(lib)[1][0].get("scan_grade")

    # Once a measurement/AI column exists on the row, grading holds surface alignment
    # while non-grading intake/repair holds remain clear.
    seeded = rows[0] | {"scan_grade": "8", "corners_seen": "4"}
    assert evidence_checks.holds(lib, [seeded]) == {}
    assert evidence_checks.holds(lib, [seeded], grading=True) == {"s1": "alignment"}


@pytest.mark.parametrize("back_dpi", [None, 600])
def test_scale_is_uncertain_when_a_severely_clipped_double_size_face_loses_its_tag(tmp_path, back_dpi):
    (tmp_path / "images").mkdir()
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    row = dict(card_id="s1", batch="Box", front_file="images/f.jpg", back_file="images/b.jpg", dpi="",
               status=capture.STATUS_OK, sides=capture.SIDES_CHECKED)
    front = paper(100, 100).resize((750, 1050))
    back = paper(100, 100, reverse=True).resize((900, 1500))
    (tmp_path / row["front_file"]).write_bytes(_jpeg_bytes(front, edge="top", dpi=300))
    (tmp_path / row["back_file"]).write_bytes(_jpeg_bytes(back, edge="right", dpi=back_dpi))
    app.write_catalogue(tmp_path, [], [row])
    assert not evidence_checks.inconsistent_feed(tmp_path, row)
    with closing(_open_app(tmp_path)) as api:
        for side in ("front", "back"):
            view = api.inspect_boundary("s1", side, with_defects=True)
            if back_dpi is None:
                assert view.get("scale_warning")
                assert not view.get("feed_review")
                _assert_no_inspection_limit(view)
                with pytest.raises(app.ApiError) as err:
                    api.card_evidence("s1", side)
                assert err.value.status == 409
                assert str(err.value) == scan_backing.SCALE_ADVICE
            else:
                assert not view.get("scale_warning")
                assert api.card_evidence("s1", side)["ceiling"] is not None
        result = api.measure_card("s1")
        if back_dpi is None:
            assert app_cards.measured_row(tmp_path, row) == {scan_backing.COLUMN: "scale"}
            assert result["measurement_run"]["protected"] == 1
            assert not app.read_catalogue(tmp_path)[1][0].get("scan_grade")
        else:
            assert result["measurement_run"]["saved"] == 1
            assert app.read_catalogue(tmp_path)[1][0]["scan_grade"]


def test_unmeasured_valid_pair_still_exposes_inspection_limit_and_review_controls(tmp_path):
    (tmp_path / "images").mkdir()
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    row = dict(
        card_id="ok1",
        batch="Box",
        front_file="images/f.jpg",
        back_file="images/b.jpg",
        dpi="300",
        status=capture.STATUS_OK,
        sides=capture.SIDES_CHECKED,
    )
    for side in ("front", "back"):
        image = paper(100, 100, reverse=side == "back").resize((750, 1050))
        (tmp_path / row[side + "_file"]).write_bytes(_jpeg_bytes(image, edge="top", dpi=300))
    app.write_catalogue(tmp_path, [], [row])
    rows = app.read_catalogue(tmp_path)[1]
    assert evidence_checks.inconsistent_feed(tmp_path, rows[0]) is False
    with closing(_open_app(tmp_path)) as api:
        view = api.inspect_boundary("ok1", "front", with_defects=True)
        assert view["defects"]["ceiling"] == 8
        assert view["defects"]["precision"]["baseline"] == 8
        assert view["defects"]["severity"]["baseline"] == 8
        assert api.card_evidence("ok1", "front")["ceiling"] == 8


def test_conflicting_pair_suppresses_feed_review_and_overrides_non_suspect_recheck(tmp_path, monkeypatch):
    (tmp_path / "images").mkdir()
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    row = dict(
        card_id="s2",
        batch="Box",
        front_file="images/f.jpg",
        back_file="images/b.jpg",
        dpi="300",
        status=capture.STATUS_OK,
        sides=capture.SIDES_CHECKED,
        note=capture.NOTE_CUT_OFF,
        ai_probs='{"9": 0.9, "8": 0.1}',
    )
    front_bytes = _jpeg_bytes(paper(100, 100, clip="top", amount=20, reverse=False).resize((750, 1050)),
                              edge="top", dpi=300)
    back_bytes = _jpeg_bytes(paper(100, 100, reverse=True).resize((750, 1050)), edge="left", dpi=300)
    (tmp_path / row["front_file"]).write_bytes(front_bytes)
    (tmp_path / row["back_file"]).write_bytes(back_bytes)
    app.write_catalogue(tmp_path, [], [row])
    rows = app.read_catalogue(tmp_path)[1]

    # Partial AI column alone triggers grading alignment hold, while non-grading holds stay clear.
    assert evidence_checks.holds(tmp_path, rows) == {}
    assert evidence_checks.holds(tmp_path, rows, grading=True) == {"s2": "alignment"}

    with closing(_open_app(tmp_path)) as api:
        detailed = api.inspect_boundary("s2", "front", with_defects=True)
        _assert_no_inspection_limit(detailed)

        # Even if evidence_checks.problem returns a non-suspect recheck hold first,
        # the direct feed contradiction still forces suspect_pair so severity/precision/duplex stay hidden.
        monkeypatch.setattr(evidence_checks, "problem", lambda *_a, **_kw: scan_backing.RECHECK)
        recheck_view = api.inspect_boundary("s2", "front", with_defects=True)
        _assert_no_inspection_limit(recheck_view)

        # Unmeasured conflicting pair suppresses feed_review on plain boundary overlays too.
        monkeypatch.setattr(evidence_checks, "problem", lambda *_a, **_kw: "")
        monkeypatch.setattr(scan_backing, "held_edge_note", lambda *_a, **_kw: "Synthetic feed review")
        row["ai_probs"] = ""
        row["front_crop_sha256"] = ""
        # Check digest match branch directly with an unmeasured conflicting pair.
        row_digest = hashlib.sha256(front_bytes).hexdigest()
        monkeypatch.setattr(app_cards, "intact_sources", lambda *_a, **_kw: True)
        monkeypatch.setattr("card_grading.app_card_ops.intact_sources", lambda *_a, **_kw: True)
        app.write_catalogue(tmp_path, [], [row | {"front_crop_sha256": row_digest}])
        plain = api.inspect_boundary("s2", "front", with_defects=False)
        assert "feed_review" not in plain
        # Control: once the back feed edge agrees, feed_review is restored.
        (tmp_path / row["back_file"]).write_bytes(
            _jpeg_bytes(paper(100, 100, reverse=True).resize((750, 1050)), edge="top", dpi=300)
        )
        plain_ok = api.inspect_boundary("s2", "front", with_defects=False)
        assert plain_ok["feed_review"] == "Synthetic feed review"
