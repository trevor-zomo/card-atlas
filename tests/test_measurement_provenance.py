"""Additional checks for graded quotes and a first background measurement. No service is started."""

import csv
import hashlib
import io
from collections import defaultdict
from threading import Event, RLock
from types import SimpleNamespace

import pytest
from PIL import Image

from card_grading import app, app_cards, capture, evidence_checks, grader, match_evidence
from card_grading.app_card_ops import CardOpsMixin
from card_grading.app_settings import DEFAULT_SETTINGS, STEP_GRADE, STEP_MEASURE, read_catalogue, write_catalogue
from synthetic_surround import textured_backing


class OfflineReview(CardOpsMixin):
    def __init__(self, library):
        self.library, self.lock = library, RLock()
        self._gave_up = defaultdict(set)
        self._price_retry = library / "no_retry"

    def _require_idle_writer(self):
        pass

    def settings(self):
        return DEFAULT_SETTINGS

    waiting = app.CardApp.waiting


def _archive(library, *, mixed=False, matte=False):
    row = dict(card_id="A-0001", batch="A", scanned_at="2026-01-03", status="ok", dpi="600", card_size="standard",
               capture_source="folder", scan_pairing="named", folder_originals="yes", player="TEST PLAYER",
               year="1991", brand="TOPPS", card_number="1", card_code="1991-TOPPS-1-PLAYER", triage="submit",
               price_ungraded="4", price_psa6="1", price_psa8="150", price_psa9="100", price_psa10="200")
    (library / "images").mkdir()
    originals = library / capture.ORIGINALS_DIR / "A"
    originals.mkdir(parents=True)
    for n, (side, color) in enumerate((("front", "crimson"), ("back", "navy")), 1):
        size = 1556, 2156
        if matte:
            image = Image.new("RGB", size, (198, 207, 215))
        else:
            image = textured_backing(size, n)
        image.paste((245, 245, 238), (28, 28, 1528, 2128))
        image.paste(color, (108, 108, 1448, 2048))
        image.paste("lime", (390, 583, 904, 1320))
        if side == "back" and mixed:
            image = image.resize((1404, 1925))
        row[side + "_file"] = f"images/{side}.png"
        crop = library / row[side + "_file"]
        image.save(crop, dpi=(600, 600))
        original = originals / f"A-0001_source_{n}.png"
        original.write_bytes(crop.read_bytes())
        row[side + "_original"] = str(original.relative_to(library))
        row[side + "_input_sha256"] = row[side + "_crop_sha256"] = hashlib.sha256(crop.read_bytes()).hexdigest()
    if not matte:
        assert app_cards.intact_sources(library, row) and grader.archived_pair(row)
    return row


def test_old_flat_matte_without_saved_clearance_is_not_an_intact_pair(tmp_path):
    row = _archive(tmp_path, matte=True)
    assert grader.archived_pair(row)  # File hashes alone are insufficient.
    assert not app_cards.intact_sources(tmp_path, row)


def _projection(service):
    row, = rows = read_catalogue(service.library)[1]
    exported, = csv.DictReader(io.StringIO(service.submission_csv().decode()))
    return row, service._card_result(row, rows), exported


@pytest.mark.parametrize("background", [True, False])
def test_a_first_measurement_cannot_adopt_a_legacy_estimate(tmp_path, background):
    row = _archive(tmp_path)
    row.update(ai_grade="10", ai_probs=grader.format_probs({10: 1}), ai_expected="10.00", ai_model="fixture")
    write_catalogue(tmp_path, list(row), [row])
    service = OfflineReview(tmp_path)
    saved, view, exported = _projection(service)
    assert service.waiting([saved])[STEP_MEASURE] and not view["ai_grade"] and not exported["judged_price"]
    if background:
        job = SimpleNamespace(at=lambda *a: None, say=lambda *a: None, stop=Event())
        assert app.CardApp._measure_waiting(service, job) == 1
    else:
        service.measure_card(row["card_id"])
    saved, view, exported = _projection(service)
    assert saved["condition_grade"] == "10" and saved["ai_grade"] == "10"
    assert not grader.completed(saved) and service.waiting([saved])[STEP_GRADE]
    assert not (view["ai_grade"] or view["worth_grading"] or exported["judged_price"] or exported["est_net_gain"])


def test_low_support_estimates_cannot_promise_a_gain(tmp_path):
    row = _archive(tmp_path)
    app_cards.measure_centering(tmp_path, [row])
    distribution = {str(i): 0.5 if i in (6, 10) else 0.0 for i in range(1, 11)}
    result = grader._validated_prediction(dict(grade=8, expected_grade=8, probs=distribution), has_back=True)
    grader.apply_grade_to_row(row, result, media=grader.pair_digest(tmp_path, row))
    write_catalogue(tmp_path, list(row), [row])
    _, view, exported = _projection(OfflineReview(tmp_path))
    assert view["grade_review"]["level"] == "low" and view["grade_review"]["within_one"] == 0
    assert not (view["worth_grading"] or view["grading_gain"] or exported["judged_grade"] or exported["est_net_gain"])


def test_a_folder_archive_without_backing_still_binds_the_readings(tmp_path):
    row = _archive(tmp_path)
    app_cards.measure_centering(tmp_path, [row])
    assert row.get("measurement_media_sha256") and grader.archived_pair(row)
    assert not evidence_checks.holds(tmp_path, [row], grading=True)
    changed = row | {"corner_wear": "0.55"}
    assert evidence_checks.holds(tmp_path, [changed], grading=True).get(row["card_id"]) == "measurement_hold"
    assert not evidence_checks.holds(tmp_path, [row | {"own_grade": "5", "price_ungraded": "15"}], grading=True)


def test_a_known_code_cannot_clear_a_standard_and_mini_pair(tmp_path):
    row = _archive(tmp_path, mixed=True)
    assert match_evidence.scan_size(tmp_path, row) == "conflict"
    app_cards.measure_centering(tmp_path, [row])
    assert evidence_checks.holds(tmp_path, [row], grading=True).get("A-0001") in {"pair", "scale"}
    assert not row.get("condition_grade")
