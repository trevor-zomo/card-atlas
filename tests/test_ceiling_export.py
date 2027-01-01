"""Submission CSV keeps visible limits separate from a quoted grade."""

import csv
import io
from types import SimpleNamespace

from PIL import Image

from card_grading import app_card_ops, app_cards, app_settings, grader, prices, scan_backing


def test_submission_csv_labels_visible_limits_and_withholds_stale_readings(tmp_path):
    root = tmp_path / "images"
    root.mkdir()
    row = dict(card_id="A-1", year="1975", batch="A", triage="submit", dpi="600", note="owner note",
               centering_worst="69", condition_grade="8", scan_grade="8", feed_edge_ceilings="[]",
               corners_seen="2", back_corners_seen="2", price_product=prices.BY_HAND,
               price_ungraded="0.92", price_psa8="500",
               backing_sites="front top-left|front top-right", backing_review="back bottom-left|back bottom-right")
    for side, color in (("front", "red"), ("back", "blue")):
        row[side + "_file"] = f"images/{side}.png"
        Image.new("RGB", (45, 63), color).save(tmp_path / row[side + "_file"])
    row[scan_backing.MEASURE_MEDIA] = grader.measurement_key(tmp_path, row)
    reader = SimpleNamespace(library=tmp_path, settings=lambda: app_settings.DEFAULT_SETTINGS)

    def export():
        app_settings.write_catalogue(tmp_path, list(row), [row])
        data = app_card_ops.CardOpsMixin.submission_csv(reader).decode()
        line, = csv.DictReader(io.StringIO(data))
        assert list(line) == app_cards.SUBMISSION_COLUMNS and line["note"] == "owner note"
        return line

    partial = export()
    assert not any(partial[k] for k in ("scan_grade", "judged_grade", "judged_price", "est_net_gain"))
    assert "At most 8" in partial["scan_limit"] and "2 of 8" in partial["scan_limit"]
    assert prices.judged_grade(partial | {"price_psa8": "500"}) is None
    row.update(corners_seen="4", back_corners_seen="4", backing_sites="", backing_review="")
    assert not export()["scan_grade"]  # Counts alone cannot turn the earlier partial result into a complete one.
    row[scan_backing.MEASURE_MEDIA] = grader.measurement_key(tmp_path, row)
    complete = export()
    assert complete["scan_grade"] == "8"
    assert not any(complete[k] for k in ("judged_grade", "judged_basis", "judged_price", "est_net_gain"))
    assert "limit alone" in complete["submission_note"]
    grader.apply_grade_to_row(row, dict(grade=8, expected_grade=8, probs={8: 1}),
                              media=grader.pair_digest(tmp_path, row))
    estimate = export()
    assert estimate["judged_basis"] == "AI estimate" and estimate["judged_grade"] == "8"
    assert estimate["judged_price"] == "500.00" and estimate["est_net_gain"] == "474.08"
    row["own_grade"] = "8"
    chosen = export()
    assert chosen["judged_basis"] == "Owner grade" and chosen["est_net_gain"] == "474.08"
    row.update(own_grade="", measurement_media_sha256="changed")
    stale = export()
    assert not any(stale[k] for k in ("scan_grade", "scan_limit", "judged_grade", "judged_basis", "est_net_gain"))
