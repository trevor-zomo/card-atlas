"""Do not use an accidentally matching transport length as the full leading width."""

from contextlib import closing

import pytest

from card_grading import app, app_cards, capture, evidence_checks, scan_backing, scans
from test_blank_feed_conflict import _jpeg_bytes
from test_clipped_centering import paper
from test_feed_conflict_inspections import _assert_no_inspection_limit, _marked, _open_app


@pytest.mark.parametrize("first,second,expected", [
    (((750, 1050), "right", 300), ((1200, 2100), "right", None), ""),
    (((750, 1050), "left", None), ((1050, 2100), "left", None), ""),
    (((675, 938), "left", 300), ((1050, 1875), "left", None), ""),
    (((750, 840), "top", None), ((840, 1500), "right", None), "scale"),
    (((750, 1050), "top", None), ((1260, 1500), "right", None), "scale"),
    (((750, 1050), "top", 300), ((1365, 1500), "right", None), "scale"),
    (((750, 1050), "top", 300), ((1260, 1500), "right", 600), ""),
    (((750, 1050), "top", 300), ((1200, 2100), "left", None), "alignment"),
    (((1000, 1050), "top", None), ((750, 1400), "left", None), "alignment"),
    (((1000, 1050), "top", 400), ((750, 1400), "left", 400), "alignment"),
])
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_transport_clipping_preserves_the_leading_axis(first, second, expected, turn):
    a, b = _marked(*first), scans.rotated_card(_marked(*second), turn)
    for primary, reverse in ((a, b), (b, a)):
        assert app_cards.pass_issue(primary, reverse) == expected
        assert app_cards.contradictory_pass(primary, reverse) == (expected == "alignment")


@pytest.mark.parametrize("edge,dimensions,expected", [
    ("right", (1200, 2100), ""),
    ("top", (1260, 1500), "scale"),
    ("top", (1365, 1500), "scale"),
])
def test_missing_tag_reaches_evidence_and_measurement_without_false_alignment(tmp_path, edge, dimensions, expected):
    (tmp_path / "images").mkdir()
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    row = dict(card_id="axis", batch="Box", front_file="images/f.jpg", back_file="images/b.jpg",
               dpi="", status=capture.STATUS_OK, sides=capture.SIDES_CHECKED)
    front = paper(100, 100).resize((750, 1050))
    back = paper(100, 100, reverse=True).resize(dimensions)
    (tmp_path / row["front_file"]).write_bytes(_jpeg_bytes(front, edge=edge, dpi=300))
    (tmp_path / row["back_file"]).write_bytes(_jpeg_bytes(back, edge="right", dpi=None))
    app.write_catalogue(tmp_path, [], [row])
    assert not evidence_checks.inconsistent_feed(tmp_path, row)
    result = app_cards.measured_row(tmp_path, row)
    if expected:
        assert result == {scan_backing.COLUMN: expected}
    else:
        assert result.get(scan_backing.COLUMN) not in scan_backing.HOLDS
    with closing(_open_app(tmp_path)) as api:
        for side in ("front", "back"):
            view = api.inspect_boundary("axis", side, with_defects=True)
            assert bool(view.get("scale_warning")) == bool(expected)
            if expected:
                assert not view.get("feed_review")
                _assert_no_inspection_limit(view)
                with pytest.raises(app.ApiError) as err:
                    api.card_evidence("axis", side)
                assert err.value.status == 409 and str(err.value) == scan_backing.SCALE_ADVICE
