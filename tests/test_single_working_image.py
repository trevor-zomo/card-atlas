"""Single-face media must decode before a measurement or saved estimate can be used."""

import hashlib

import pytest
from PIL import Image

from card_grading import app, app_cards, evidence_checks, scan_backing
from test_clipped_centering import _plain_passes
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls


@pytest.mark.parametrize("direct", [True, False])
@pytest.mark.parametrize("damage", ["empty", "corrupt", "truncated", "incomplete", "multipage", "missing"])
def test_bad_single_working_image_is_a_repair_not_an_old_measurement(tmp_path, direct, damage):
    row = _plain_passes(tmp_path, clipped=False)[0]
    row.update(status="ok", back_file="")
    cid = row["card_id"]
    path = tmp_path / row["front_file"]
    raw = path.read_bytes()
    if direct:
        row.update(scan_pairing="direct", load_id="load-d1", direct_front_only=f"load-d1/{cid}")
        source = tmp_path / "originals" / row["batch"] / f"{cid}_source_1.jpg"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(raw)
        row.update(front_original=str(source.relative_to(tmp_path)), front_input_sha256=hashlib.sha256(raw).hexdigest())
    else:
        row.update(corners_seen="4", scan_grade="9", condition_grade="9", centering_worst="50",
                   centering_left_right="50/50", centering_top_bottom="50/50", corner_wear="0.00")
    app.write_catalogue(tmp_path, [], [row])
    _, rows = app.read_catalogue(tmp_path)
    assert not evidence_checks.holds(tmp_path, rows)
    if damage == "multipage":
        Image.new("RGB", (600, 840), "green").save(
            path, format="TIFF", save_all=True, append_images=[Image.new("RGB", (600, 840), "blue")])
    elif damage == "missing":
        path.unlink()
    else:
        assert raw.endswith(b"\xff\xd9")
        path.write_bytes({"empty": b"", "corrupt": b"no image", "truncated": raw[:len(raw) // 2],
                          "incomplete": raw[:-2]}[damage])
    assert app_cards.measured_row(tmp_path, rows[0]) == {scan_backing.COLUMN: "missing"}
    for grading in (False, True):
        assert evidence_checks.holds(tmp_path, rows, grading=grading) == {cid: "missing"}
    if direct:
        assert source.read_bytes() == raw
    path.write_bytes(raw)
    assert not evidence_checks.holds(tmp_path, rows)
