"""A record declaring two faces must never silently turn into a front-only inspection."""

from contextlib import closing

import pytest
from PIL import Image

from card_grading import app, app_cards, evidence_checks, grader, scan_backing
from test_clipped_centering import _plain_passes
from test_set_page_review import _open_app


@pytest.mark.parametrize("face", ["front", "back"])
@pytest.mark.parametrize("damage", ["missing", "alias", "parent_alias", "empty", "corrupt", "truncated", "multipage"])
def test_unavailable_declared_face_blocks_measurement_and_recovers_on_restore(tmp_path, face, damage):
    row = _plain_passes(tmp_path, clipped=False)[0]
    row["status"] = "ok"
    cid = row["card_id"]
    path = tmp_path / row[face + "_file"]
    original = path.read_bytes()
    if damage == "parent_alias":
        alias = path.parent / "alias"
        alias.symlink_to(path.parent, target_is_directory=True)
        row[face + "_file"] = str((alias / path.name).relative_to(tmp_path))
    else:
        path.unlink()
        if damage == "alias":
            target = path.with_suffix(".spare")
            target.write_bytes(original)
            path.symlink_to(target)
        if damage == "empty":
            path.touch()
        if damage == "corrupt":
            path.write_bytes(b"corrupt jpeg data")
        if damage == "truncated":
            path.write_bytes(original[:len(original) // 2])
            with Image.open(path) as header:
                assert header.width > 1000  # Header-only checks cannot identify this failure.
        if damage == "multipage":
            first = Image.new("RGB", (600, 840), "green")
            first.save(path, format="TIFF", save_all=True, append_images=[Image.new("RGB", first.size, "blue")])

    app.write_catalogue(tmp_path, [], [row])
    rows = app.read_catalogue(tmp_path)[1]
    for grading in (False, True):
        assert evidence_checks.holds(tmp_path, rows, grading=grading) == {cid: "missing"}
    assert app_cards.measured_row(tmp_path, rows[0]) == {scan_backing.COLUMN: "missing"}
    with closing(_open_app(tmp_path)) as api:
        result = api.measure_card(cid)
        assert not result.get("scan_grade")
        assert result["measurement_run"]["protected"] == 1
        assert any(r["card_id"] == cid for r in api.state()["scan_repairs"])
        fresh = app.read_catalogue(tmp_path)[1][0]
        assert not any(fresh.get(k) for k in ("scan_grade", "condition_grade", "centering_worst",
                                             "corners_seen", scan_backing.MEASURE_MEDIA))
    if damage == "parent_alias":
        alias.unlink()
        alias.mkdir()
        (alias / path.name).write_bytes(original)
    else:
        path.unlink(missing_ok=True)
        path.write_bytes(original)
    with closing(_open_app(tmp_path)) as api:
        api.measure_card(cid)
        after = app.read_catalogue(tmp_path)[1][0]
        assert after.get("corners_seen") == after.get("back_corners_seen") == "4"
        assert not grader.measurement_binding(tmp_path, after)[1]
        assert not evidence_checks.holds(tmp_path, [after], grading=True)


def test_missing_saved_back_cannot_replace_a_prior_measurement(tmp_path):
    row = _plain_passes(tmp_path, clipped=False)[0]
    row["status"] = "ok"
    cid = row["card_id"]
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path)) as api:
        api.measure_card(cid)
        before = app.read_catalogue(tmp_path)[1]
        assert before[0]["scan_grade"]
        (tmp_path / row["back_file"]).unlink()
        assert api.measure_card(cid)["measurement_run"]["protected"] == 1
        assert app.read_catalogue(tmp_path)[1] == before
        assert not api.state()["cards"][0]["scan_grade"]
