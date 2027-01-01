"""The cross-card preview must never alter a grade or borrow its own design."""

import csv
import hashlib
import json

import numpy as np
import pytest
from PIL import Image

from card_grading import defects, scanner_profile
from card_grading import scanner_bands as bands

PAPER = (246, 241, 217)
BACKING = (198, 207, 215)


def scan(*, dpi=600, short=False, stain=False, flat=False, margin=14):
    card = Image.new("RGB", (750, 1050), PAPER)
    card.paste((150, 40, 40), (40, 40, 710, 1010))
    for j, drop in enumerate((92, 68, 49, 36, 16) if dpi == 600 else (68, 44)):
        card.paste(tuple(v - (60 if flat else drop) for v in PAPER), (0, 1049 - j, 36 if short else 750, 1050 - j))
    if stain:
        card.paste((224, 181, 133), (1, 1032, 20, 1049))
    result = Image.new("RGB", (750 + 2 * margin, 1050 + 2 * margin), BACKING)
    result.paste(card, (margin, margin))
    return result


def model():
    band = bands.measure(scan(), 600, False)["edges"]["bottom"]
    return bands.template([(str(k // 8), band) for k in range(24)])


@pytest.mark.parametrize("dpi", [300, 600])
def test_measurement_is_local_to_the_edge_and_excludes_the_corners(dpi):
    image = scan(dpi=dpi)
    bottom = bands.measure(image, dpi, False)["edges"]["bottom"]
    assert bottom["width"] >= 2 and bottom["hits"] == bottom["sections"] == 5
    assert bottom["mm"] == pytest.approx(bottom["width"] * 25.4 / dpi, abs=.001)
    rotated = bands.measure(image.transpose(Image.Transpose.ROTATE_90), dpi, False)["edges"]
    assert bands.compatible(bottom, rotated["right"]) and rotated["left"]["width"] == 0
    for options in ({"short": True}, {"flat": True}):
        assert bands.measure(scan(dpi=dpi, **options), dpi, False)["edges"]["bottom"]["width"] == 0
    cropped = image.crop((0, 0, image.width, image.height - 14))
    cut = bands.measure(cropped, dpi, True)
    assert "bottom" in cut["excluded"] and "bottom" not in cut["edges"]
    assert not bands.measure(Image.new("RGB", image.size, "black"), dpi, False)["edges"]


def record(i, *, turn=0, load=None, number=None):
    return dict(card_id=f"id{i:03}", number=str(i if number is None else number), card_code=f"title{i}",
                batch="same", year="1981", brand="Fleer", card_size="standard", border="plain",
                load=load or str(i // 8), mode="native", dpi=600, turns=turn,
                edges={bands.EDGES[(2 - turn) % 4]: {"width": 2, "curve": [[84, 82, 81], [50, 45, 49]]}})


def test_cross_validation_excludes_whole_load_and_shared_designs_before_counting_edges():
    rows = [record(i, turn=i % 4) for i in range(24)]
    target = record(50, load="last", turn=1)
    duplicate = record(51, load="last", number=2)
    rows += [target, duplicate, record(52, number=3), record(53) | {"batch": "other"},
             record(54) | {"turns": None}, record(55) | {"mode": "half"}, record(56) | {"border": "colour"}]
    rows[3]["edges"] = {}  # Don't replace this representative with a more convenient copy.
    folds = scanner_profile.evaluate(rows)
    fold = next(f for f in folds if f["target"] == "last")
    assert fold["training_designs"] == 23 and set(fold["edges"]) == {"bottom"}
    assert target["models"]["right"]["designs"] == 22 and target["models"]["right"]["loads"] == 3
    assert all(not r["models"] for r in rows[-4:])
    target["edges"]["right"]["curve"][0][0] -= 30
    scanner_profile.evaluate(rows)
    assert target["tested"] and not target["models"]


def test_negative_controls_independent_loads_and_curve_tolerances():
    band = record(0)["edges"]["bottom"]
    assert bands.template([("one", band)] * 24) is None
    assert bands.template([(str(i % 3), band) for i in range(18)]) is None
    assert bands.template([(str(i % 3), band if i % 2 else {"width": 0}) for i in range(24)]) is None
    assert not bands.compatible(band, dict(band, width=4))
    assert not bands.compatible(band, dict(band, width=0))
    assert bands.subset(band, np.array([0, 1, 2, -1]), np.array([[84, 82, 81], [100, 0, 0],
                                                                 [50, 45, 49], [84, 82, 81]])).tolist() == [
        True, False, False, False]


def test_preview_only_discounts_matching_shadow_pixels_and_preserves_damage():
    profile = {"bottom": model()}
    back = scan()
    back.paste(PAPER, (14, 1058, 764, 1064))
    original = defects.inspect(scan(), 600, "front", other=back)["defects"]
    view = defects.inspect(scan(), 600, "front", profile=profile, other=back)
    d = view["defects"]
    assert d.pop("scanner_profile")["ceiling"] == 10
    for name in ("bl", "br"):
        tip = d["corners"][name]
        selected = tip.pop("profile")
        assert 0 < sum(n for _, _, n in selected) < tip["shadow_count"]
        x, y = view["corners"][name]["point"]
        assert all(max(abs(i - x), abs(j - y)) > 4 for a, j, n in selected for i in range(a, a + n))
    assert d == original and d["ceiling"] == 9
    stained = defects.inspect(scan(stain=True), 600, "front", profile=profile)["defects"]
    damaged = stained["corners"]["bl"]
    assert damaged["marks"] and damaged["shadow"] and damaged["profile_protected"] and not damaged["profile"]
    assert stained["ceiling"] == stained["scanner_profile"]["ceiling"]
    rejected = defects.inspect(scan(), 600, "front", profile={}, other=back)["defects"]
    assert rejected["scanner_profile"]["ceiling"] == 9 and rejected["without_shadows"] == 10
    for side, options in [("back", {}), ("front", {"missing_pair": True}), ("front", {"suspect_pair": True})]:
        assert "scanner_profile" not in defects.inspect(scan(), 600, side, profile=profile, **options)["defects"]


def test_lookup_requires_current_image_and_metadata_and_fails_closed(tmp_path):
    row = {"card_id": "xyz", "dpi": "600", "scanned_at": "group"}
    assert bands.lookup(tmp_path, row, "hash") is None
    entry = {"sha256": "hash", "identity": bands.identity(row), "models": {"bottom": model()}}
    index = {"version": bands.VERSION, "cards": {"xyz": entry}}
    scanner_profile._publish(tmp_path, index)
    assert bands.lookup(tmp_path, row, "hash") == entry["models"]
    assert bands.lookup(tmp_path, row, "changed") is None
    assert bands.lookup(tmp_path, row | {"scanned_at": "new"}, "hash") is None
    entry["models"]["bottom"]["curve"] = [[1, 2]]
    scanner_profile._publish(tmp_path, index)
    assert bands.lookup(tmp_path, row, "hash") is None
    (tmp_path / bands.INDEX).write_text("{")
    assert bands.lookup(tmp_path, row, "hash") is None


def test_frozen_sample_rejects_changed_or_reused_images(tmp_path):
    folder = tmp_path / "images"
    folder.mkdir()
    row = dict(card_id="one", year="1981", brand="Fleer", dpi="600", status="ok", sides="checked", note="",
               card_number="1", card_size="standard", batch="1", scanned_at="a", card_code="1-test")
    pair = dict(card_id="one", year="1981", brand="Fleer", dpi="600", number="1")
    for side in ("front", "back"):
        path = folder / (side + ".png")
        scan(stain=side == "back").save(path)
        row[side + "_file"] = str(path.relative_to(tmp_path))
        pair[side + "_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()

    def write(name, record):
        with (tmp_path / name).open("w") as stream:
            writer = csv.DictWriter(stream, fieldnames=record)
            writer.writeheader()
            writer.writerow(record)
        return tmp_path / name

    write("cards.csv", row)
    sample = write("pairs.csv", pair)
    item, = scanner_profile._sample(tmp_path, sample)
    native, half = scanner_profile._measure(tmp_path, item)
    assert (native["effective_dpi"], half["effective_dpi"]) == (600, 300)
    assert json.dumps(native, allow_nan=False)
    trial = scanner_profile._replay(tmp_path, (*item, {"bottom": model()}))
    assert 0 < trial["bl_profile_px"] < trial["bl_local_px"]
    assert trial["measured"] <= trial["profile_preview"] <= trial["local_preview"]
    (folder / "back.png").write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed"):
        scanner_profile._measure(tmp_path, item)
    write("pairs.csv", pair | {"back_sha256": pair["front_sha256"]})
    with pytest.raises(ValueError, match="unique"):
        scanner_profile._sample(tmp_path, sample)
