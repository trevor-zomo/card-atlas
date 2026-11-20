import csv

import numpy as np
from PIL import Image

from card_grading import assess


def make_card(path, left=40, right=40):
    path.parent.mkdir(parents=True, exist_ok=True)
    card = Image.new("RGB", (500, 700), (245, 245, 238))
    card.paste((180, 60, 50), (left, 50, 500 - right, 650))
    card.save(path)


def read_rows(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def test_centring_is_measured_without_a_model(tmp_path):
    make_card(tmp_path / "cards" / "page1_01.jpg", left=20, right=60)
    make_card(tmp_path / "cards" / "box2" / "page7_03.png")
    noise = np.random.default_rng(0).integers(0, 255, (700, 500, 3), dtype=np.uint8)
    Image.fromarray(noise).save(tmp_path / "cards" / "page1_02.jpg")
    (tmp_path / "cards" / "notes.txt").write_text("not an image")

    assess.main(["--images", str(tmp_path / "cards"), "--output", str(tmp_path / "out" / "assessment.csv")])

    rows = {row["file"]: row for row in read_rows(tmp_path / "out" / "assessment.csv")}
    assert sorted(rows) == ["box2/page7_03.png", "page1_01.jpg", "page1_02.jpg"]
    assert rows["page1_01.jpg"]["centering_left_right"] == "25/75"
    assert rows["page1_01.jpg"]["centering_worst"] == "75"
    assert rows["box2/page7_03.png"]["centering_left_right"] == "50/50"
    assert rows["page1_02.jpg"]["centering_left_right"] == ""   # no plain border to measure
    assert "grade" not in rows["page1_01.jpg"]
