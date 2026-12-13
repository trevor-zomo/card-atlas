"""Private audit helpers tested against synthetic cards and damaged sidecars."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import audit_training_dataset as audit  # noqa: E402
from audit_card_images import VIEWS, inspect_card  # noqa: E402


def write(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def card(cid, grade, cert=""):
    return {
        "id": cid,
        "grade": grade,
        "psa_cert": cert,
        "source": cid.split("_")[0],
        "paths": {k: f"cards/psa{grade}/{cid}/{k}.jpg" for k in VIEWS},
        "sport": "Baseball",
        "item_name": "Test card",
    }


def test_read_only_image_check(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    row = card("cc_a", 5)
    for k, p in row["paths"].items():
        path = Path(p)
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (400, 600) if k in ("front", "back") else (320, 320), "red").save(path)
    record = json.loads(inspect_card((row, False)))
    assert not record["errors"] and record["br"]["mad"] == 0
    assert record["sha256"] == json.loads(inspect_card((row, True)))["sha256"]
    Path(row["paths"]["tr"]).write_bytes(b"broken jpeg")
    Path(row["paths"]["back"]).unlink()
    assert set(json.loads(inspect_card((row, False)))["errors"]) == {"tr", "back"}


def test_no_silent_omissions(tmp_path):
    path = tmp_path / "scan"
    write(path, [{"id": "a"}])
    with pytest.raises(ValueError, match="missing"):
        list(audit.checked(path, {"a", "b"}))
    write(path, [{"id": "a"}, {"id": "a"}])
    with pytest.raises(ValueError, match="duplicate"):
        list(audit.checked(path, {"a", "b"}))


def test_reconciliation_and_conflicts(tmp_path):
    a, b, c, e = card("fc_a", 4, "01234567"), card("cc_b", 7), card("hs_c", 6), card("rea_d", 5)
    rows = [a, b, c, e]
    write(tmp_path / "manifest.jsonl", rows)
    for split, data in zip(audit.SPLITS, ([a, b], [c], [e]), strict=True):
        write(tmp_path / f"{split}.jsonl", data)
    images = []
    for n, row in enumerate(rows):
        digest = {k: f"{n * 10 + j:064x}" for j, k in enumerate(VIEWS)}
        images.append({"id": row["id"], "sha256": digest, **{k: {"size": [320, 320]} for k in VIEWS}})
    images[-1]["sha256"] = images[0]["sha256"]
    images[0]["front"]["size"] = [800, 600]
    for name in ("images1", "images2"):
        write(tmp_path / f"{name}.jsonl", images)
    for side in ("front", "back"):
        write(
            tmp_path / f"barcodes_{side}.jsonl",
            [
                {"id": "fc_a", "codes": []},
                {"id": "hs_c", "codes": ["1234567" if side == "front" else "99887766"]},
                {"id": "rea_d", "codes": ["1234567"]},
            ],
        )
    write(
        tmp_path / "crops.jsonl",
        [{"id": r["id"], "codes": {"front": [["ITF", "01234567"]]} if r == a else {}} for r in rows],
    )
    landscape = tmp_path / "orientation.jsonl"
    write(landscape, [{"id": "fc_a", "front": {"side": 1, "new_codes": []}, "back": {"side": 1}}])
    features = tmp_path / "features.jsonl"
    write(features, [{**r, "features": dict.fromkeys(audit.FEATURE_NAMES, 0.0)} for r in rows])
    pairs = tmp_path / "same_card_pairs_train.jsonl"
    pair = {
        "low_id": "fc_a",
        "high_id": "cc_b",
        "grade_low": 4,
        "grade_high": 7,
        "grade_delta": 3,
        "source_low": "fc",
        "source_high": "cc",
    }
    write(pairs, [pair])
    report = audit.audit(tmp_path, tmp_path, features, landscape)
    assert report["verified_views"] == 24
    assert report["duplicates"]["cert"]["cross_split_groups"] == 1
    assert report["duplicates"]["both"]["conflicting_grades"] == 1
    assert report["landscape"]["same_end"] == report["landscape"]["proposed_views"] == 1
    with (tmp_path / "review.csv").open() as f:
        review = {r["id"]: r["flags"] for r in csv.DictReader(f)}
    assert "wrong_window_front" in review["fc_a"] and "code_in_front" in review["fc_a"]
    assert review["hs_c"] == "ambiguous_cert"
    assert review["cc_b"] == "missing_cert"
    assert "seen_in_train_cert" in review["rea_d"]
    with (tmp_path / "card_groups.csv").open() as f:
        groups = {r["id"]: r for r in csv.DictReader(f)}
    assert len(groups) == 4
    assert groups["fc_a"]["candidate_group"] == groups["rea_d"]["candidate_group"]
    assert groups["hs_c"]["cert_candidate"] == groups["cc_b"]["cert_candidate"] == ""
    assert report["candidate_groups"] == {"groups": 3, "multiple_rows": 1, "cross_split_groups": 1}
    write(pairs, [dict(pair, high_id="rea_d")])
    with pytest.raises(ValueError, match="non-training"):
        audit.audit(tmp_path, tmp_path, features)
    write(tmp_path / "test.jsonl", [a])
    with pytest.raises(ValueError, match="Duplicate"):
        audit.load_manifest(tmp_path)


def test_group_links_are_transitive(tmp_path):
    rows = {i: card(i, 1) for i in ("cc_c", "cc_a", "cc_d", "cc_b")}
    split = {i: "train" if i != "cc_c" else "test" for i in rows}
    links = {"cert": {"1": ["cc_b", "cc_c"]}, "front": {"hash": ["cc_a", "cc_b"]}, "back": {}}
    path = tmp_path / "groups.csv"
    audit.write_groups(path, rows, links, split, dict.fromkeys(rows, ()), {})
    with path.open() as f:
        groups = list(csv.DictReader(f))
    assert [r["candidate_group"] for r in groups] == ["cc_a", "cc_a", "cc_a", "cc_d"]
    assert [r["group_size"] for r in groups] == ["3", "3", "3", "1"]
    assert groups[0]["existing_splits"] == "test|train"


def test_barcode_and_landscape_recovery(tmp_path):
    zxing = pytest.importorskip("zxingcpp")
    import numpy as np
    from audit_slab_barcodes import check_orientation, read_crops, read_header

    barcode = zxing.create_barcode("12345678", zxing.ITF)
    code = Image.fromarray(np.asarray(zxing.write_barcode_to_image(barcode, scale=3)))
    # A portrait label on the right end of a landscape slab. Both orientations
    # should recover the same numeric ID and the clean face should have no code.
    image = Image.new("L", (1400, 800), 90)
    image.paste(180, (480, 200, 920, 600))
    image.paste(code.transpose(Image.Transpose.ROTATE_270), (1175, 190))
    original = tmp_path / "raw.png"
    bad, good = tmp_path / "bad.png", tmp_path / "good.png"
    image.save(original)
    image.crop((350, 76, 1309, 724)).save(bad)
    image.crop((91, 76, 1050, 724)).save(good)
    assert json.loads(read_header(("example", original)))["codes"] == ["12345678"]
    hits = json.loads(read_crops(("example", {"front": bad, "back": good})))["codes"]
    assert set(hits) == {"front"}
    assert check_orientation(original, bad, False)["new_codes"] == []
    assert "new_codes" not in check_orientation(original, good, False)
