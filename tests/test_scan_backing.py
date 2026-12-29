"""Full-frame clearance, retained crops and irreversible evidence loss. No physical devices."""

import json
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from card_grading import (
    app_card_ops,
    app_cards,
    app_settings,
    capture,
    condition,
    confidence,
    grader,
    measurement_review,
    prices,
    scan_backing,
    scanner_evidence,
    scans,
)

ALL = set(condition.CORNERS)


def measured(dpi=600, **values):
    return dict(dpi=dpi, paired=True, cut=False, raw=dict.fromkeys(scan_backing.EDGES, dpi // 50),
                saved=dict.fromkeys(scan_backing.EDGES, 2), overhang={"leading": 0, "trailing": 0},
                ends={}, extra=0) | values


def pair(marker):
    image = Image.new("RGB", (25, 35))
    if marker:
        scans.mark_edge(image, marker)
    return image, image.copy(), True, 600


def record(data):
    return {"dpi": "600", "front_backing": json.dumps(data), "back_backing": json.dumps(data)}


@pytest.mark.parametrize("dpi", [300, 600])
def test_backing_uses_the_input_and_exact_saved_crop(dpi):
    data = measured(dpi)
    assert scan_backing._supported(data, "top") == ALL
    data["raw"]["leading"] -= 1
    assert scan_backing._supported(data, "top") == {"bottom-left", "bottom-right"}
    data["saved"]["right"] = 1
    assert scan_backing._supported(data, "top") == {"bottom-left"}
    data["overhang"]["trailing"] = 1
    assert not scan_backing._supported(data, "top")
    for marker in ("", None, "unknown"):
        assert not scan_backing._supported(measured(dpi), marker)


@pytest.mark.parametrize("marker", scan_backing.AXES)
def test_only_the_opposite_corners_rotate_with_a_clipped_feed_edge(marker):
    data = measured(cut=True)
    opposite = {name for name, edges in condition.CORNERS.items() if marker not in edges}
    assert scan_backing._supported(data, marker) == opposite
    data["saved"]["left"] = 0
    data["ends"] = {"left": [0, 14]}
    assert scan_backing._supported(data, marker) == opposite
    data["ends"]["left"].reverse()
    assert len(scan_backing._supported(data, marker)) == 1


def test_complementary_passes_require_the_sighting_and_both_edges_from_one_face():
    sites = scan_backing.SITES
    row = record(measured(cut=True))
    a, b = pair("top"), pair("bottom")
    assert capture.is_cut_off(row | {"note": ""})
    assert scan_backing.advice(row)[0] == "measure"
    # The UI must withhold credit when only the other pass had a sighting.
    top = {s for s in sites if "top" in s}
    bottom = sites - top
    swapped = scan_backing.coverage([row, row], [a, b], (top, bottom))
    assert swapped["backing_sites"] == "none"
    same = scan_backing.coverage([row, row], [a, a], (sites, sites))
    assert set(same["backing_sites"].split("|")) == bottom
    assert scan_backing.advice(row | same)[0] == "rescan"
    opposite = scan_backing.coverage([row, row], [a, b], (bottom, top))
    assert set(opposite["backing_sites"].split("|")) == sites
    assert "linked scans" in scan_backing.advice(row | opposite)[1]
    assert not grader.batch_eligible(row | opposite | {"front_file": "a.jpg", "back_file": "b.jpg"})
    assert scan_backing.advice(record(measured()) | opposite) is None
    assert scan_backing.coverage([{}], [a], (sites,)) == {}
    assert scan_backing.coverage([row], [pair("")], (sites,))["backing_sites"] == "none"


def test_extra_jpeg_rows_remain_unverified_and_cannot_support_an_automatic_grade():
    data = measured(cut=True, extra=217)
    data["raw"]["trailing"] = 3
    row = record(measured(cut=True)) | {"back_backing": json.dumps(data)}
    seen = (scan_backing.SITES,) * 2
    merged = scan_backing.coverage([row, record(measured(cut=True))], [pair("top"), pair("bottom")], seen)
    assert set(merged["backing_review"].split("|")) == {"back bottom-left", "back bottom-right"}
    assert len(merged["backing_sites"].split("|")) == 6
    saved = row | merged | {"front_file": "f.jpg", "back_file": "b.jpg", "corners_seen": "4",
                            "back_corners_seen": "4", "ai_grade": "9", "ai_probs": '{"9":1}',
                            "centering_worst": "54", "condition_grade": "7", "price_psa9": "200"}
    view = app_cards.card_view(saved)
    assert view["grade_review"]["action"] == "inspect"
    assert "extra rows" in view["grade_review"]["advice"]
    assert view["scan_grade"] == "7"  # Visible wear still limits the grade.
    assert not view["ai_grade"] and not view["ai_prob_map"]
    assert not grader.batch_eligible(saved) and prices.judged_grade(saved) is None
    assert scan_backing.advice(saved | {"back_corners_seen": "3"})[0] == "rescan"


def test_standard_window_is_a_density_check_and_never_a_dpi_substitute():
    assert scan_backing.window((2592, 2362)) == 600
    assert scan_backing.window((2592, 2146)) == 600
    assert scan_backing.window((1296, 1181)) == 300
    assert scan_backing.window((1500, 2100)) is None
    for wrong in (300, 580, 1200, 72, None):
        assert scan_backing.incoming(None, 600, wrong, False) == {"issue": "dpi"}
    assert scan_backing.issue(record(measured(300))) == "dpi"
    assert scan_backing.issue({"front_backing": "["}) == "record"
    assert scan_backing.issue({"front_backing": "[]"}) == "record"


@pytest.mark.parametrize("variant", ["flat", "repeated", "copy", "low"])
def test_suspect_entry_does_not_count_fabricated_pixels(variant):
    scan = np.random.default_rng(12).integers(178, 196, (112, 235, 3), dtype=np.uint8)
    assert not scan_backing.suspect_entry(scan, 600)
    assert not scan_backing.suspect_entry(np.full_like(scan, 188), 600)
    if variant == "flat":
        scan[:12] = 190
    elif variant == "low":
        scan[:12] = 189 + scan[:12] % 3
    elif variant == "repeated":
        scan[:12] = scan[:1]
    elif variant == "copy":
        scan[:12] = scan[-12:]
    assert scan_backing.suspect_entry(scan, 600)


@pytest.mark.parametrize("fields", [
    {"backing_sites": "missing"}, {"backing_sites": "unverified"},
    record(measured(paired=False)), record(measured(issue="padding")), record(measured(issue="outline")),
    record(measured(300)), {"front_backing": "[]"},
])
def test_invalid_capture_blocks_stale_automatic_limits_and_models_but_keeps_owner_review(fields):
    row = dict(card_id="Test-0001", front_file="a.jpg", back_file="b.jpg", corners_seen="4",
               back_corners_seen="4", condition_grade="10", centering_worst="50", ai_grade="9",
               ai_probs='{"9":1}', own_grade="6", price_psa9="150", price_ungraded="2",
               capture_checks='[{"code":"blur","side":"front"}]') | fields
    view = app_cards.card_view(row)
    assert not any(view[k] for k in ("scan_grade", "condition_grade", "centring_grade", "ai_grade", "judged_grade"))
    assert view["own_grade"] == "6" and view["grade_review"]["level"] == "unrated"
    assert view["grade_review"]["action"] == "inspect"
    assert confidence.capture_issue(row).advice == scan_backing.advice(row)[1]
    assert not grader.batch_eligible(row)


def test_pre_backing_review_is_undoable_only_if_new_evidence_remains_absent(tmp_path):
    row = {"card_id": "Test-0001", "corners_seen": "2", "measurement_revision": "earlier"}
    before = measurement_review._snapshot(row)
    for name in ("backing_sites", "backing_review", "backing_conflicts"):
        del before[name]
    change = {"card_id": "Test-0001", "signature": measurement_review._signature(tmp_path, [row]),
              "before": {"Test-0001": before},
              "after": {k: v for k, v in before.items() if k != "measurement_revision"}}
    measurement_review._check(tmp_path, change, [row])
    measurement_review._check(tmp_path, change, [row], undo_id="earlier")
    with pytest.raises(app_settings.ApiError, match="changed"):
        measurement_review._check(tmp_path, change, [row | {"backing_sites": "unverified"}], undo_id="earlier")


@pytest.mark.parametrize("damaged", ["page_0001.jpg", "page_0002.tif", "sane.json", "manifest.json"])
def test_original_preview_and_measurement_refuse_a_changed_archive(tmp_path, damaged):
    key = "a" * 32
    archive = tmp_path / scanner_evidence.ARCHIVES / key
    archive.mkdir(parents=True)
    row = record(measured()) | {"card_id": "Test-0001", "load_id": key, "source_digest": "b" * 64}
    (tmp_path / "images").mkdir()
    for n, side in enumerate(("front", "back"), 1):
        path = archive / f"page_{n:04d}.jpg"
        Image.new("RGB", (100, 155), (20 * n, 255, 80)).save(path, quality=100)
        with Image.open(path) as im:
            im.crop((0, 0, 100, 137)).save(path.with_suffix(".tif"), dpi=(600, 600))
        source = path.with_suffix(".tif")
        crop = tmp_path / "images" / f"{side}.jpg"
        crop.write_bytes(path.read_bytes())
        row[side + "_file"] = str(crop.relative_to(tmp_path))
        row[side + "_crop_sha256"] = scanner_evidence.digest(crop)
        row[side + "_original"] = str(source.relative_to(tmp_path))
        row[side + "_input_sha256"] = scanner_evidence.digest(source)
    scanner_evidence.atomic_json(archive / "sane.json", {"pages": []})
    manifest = {"load_id": key, "source_digest": row["source_digest"],
                "files": {p.name: scanner_evidence.digest(p) for p in archive.iterdir()}}
    scanner_evidence.atomic_json(archive / "manifest.json", manifest)
    row["manifest_sha256"] = scanner_evidence.digest(archive / "manifest.json")
    app_settings.write_catalogue(tmp_path, list(row), [row])
    dummy = SimpleNamespace(library=tmp_path)
    assert app_cards.intact_sources(tmp_path, row)
    assert not app_cards.intact_sources(tmp_path, row | {"source_digest": ""})
    preview = app_card_ops.CardOpsMixin.original_image(dummy, row["card_id"], "front")
    assert preview == (archive / "page_0001.jpg").read_bytes()
    (archive / damaged).write_bytes(b"bad")
    assert not app_cards.intact_sources(tmp_path, row)
    assert app_cards.measured_row(tmp_path, row) == {"backing_sites": "missing"}
    with pytest.raises(app_settings.ApiError, match="original transfer changed"):
        app_card_ops.CardOpsMixin.original_image(dummy, row["card_id"], "front")


def test_backed_wear_survives_a_lighter_reading_in_scanner_shadow(monkeypatch):
    # Rounded to the nearest micrometre from two opposite 600 dpi Clabo passes.
    # The top-right sample in B is shadowed. B is also the better source for
    # the lower pair. Selecting a whole face would discard useful evidence.
    centre = condition.Centering(20, 20, 20, 20)
    clean = condition.Look(centre, "", dict.fromkeys(ALL, .02), {}, {})
    readings = [
        condition.Look(centre, "", {"top-left": .076, "top-right": .267, "bottom-left": .092, "bottom-right": 0},
                       {"top-right": .19}, {"top": .10}),
        condition.Look(centre, "", {"top-left": .065, "top-right": .224, "bottom-left": .071, "bottom-right": .023},
                       {"top-right": .01}, {"top": .01}),
    ]
    assert condition._together(readings).wear["top-right"] == pytest.approx(.2455)
    frames = [pair("bottom"), pair("top")]
    incoming = measured()
    incoming["overhang"]["leading"] = 6
    rows = [record(measured()) | {"back_backing": json.dumps(incoming)} for _ in frames]
    supported = scan_backing.support(rows, frames)
    merged = condition._together(readings, [s["back"] for s in supported])
    assert merged.wear == {"top-left": .076, "top-right": .267, "bottom-left": .071, "bottom-right": .023}
    assert merged.corner_marks["top-right"] == .19 and merged.edge_marks["top"] == .10
    by_image = {id(frame[0]): look for frame, look in zip(frames, readings, strict=True)}

    def look(scan, *_):
        return {"front": (centre, clean), "back": (centre, by_image[id(scan[0])])}

    monkeypatch.setattr(condition, "_look_pair", look)
    for order in (slice(None), slice(None, None, -1)):
        result = app_cards.measure_images(frames[order], 600, sources=rows[order])
        assert result["condition_grade"] == "7"
        assert result["corner_wear"] == "0.27"
        assert set(result["backing_sites"].split("|")) == scan_backing.SITES
        assert "back bottom-left" in result["backing_conflicts"]
        assert "disagree" in scan_backing.advice(rows[0] | result)[1]


def test_supported_border_overrides_a_shadowed_one_without_promoting_an_inferred_value():
    a = condition.Centering(19, 21, 31, 12)
    b = condition.Centering(23, 22, 17, 12)
    supported = [{"top"}, {"left", "right", "bottom"}]
    result = condition.combined([a, b], support=supported)
    assert result.top == a.top and result.left == b.left
    assert condition.combined([a, b]).top == (a.top + b.top) / 2


def test_recorded_crossing_needs_both_the_matching_historical_experiment_and_optical_check(monkeypatch):
    from card_grading import card_driver, epson_trial

    # No device interface is involved. A claim in the receipt cannot extend a normal pass.
    end = 2146
    page = {"initial_lines": end, "card_crosses_paper_end": True, "backing_checked_from": end + 30}
    monkeypatch.setattr(card_driver, "_backing_after_end", lambda *_: False)
    monkeypatch.setattr(epson_trial, "crosses_paper_end", lambda *_: True)
    assert not scanner_evidence._checked_tail(None, end, page, trial=False)
    assert not scanner_evidence._checked_tail(None, end, page | {"initial_lines": end - 1}, trial=True)
    assert not scanner_evidence._checked_tail(None, end, page | {"backing_checked_from": end + 31}, trial=True)
    assert scanner_evidence._checked_tail(None, end, page, trial=True)
    monkeypatch.setattr(epson_trial, "crosses_paper_end", lambda *_: False)
    assert not scanner_evidence._checked_tail(None, end, page, trial=True)
    assert not scanner_evidence._checked_tail(None, end, {}, trial=True)
