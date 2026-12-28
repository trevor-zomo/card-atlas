"""Safety gates for the six-view, copy-grouped dataset, with no access to private images."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path[:0] = [str(SCRIPTS / "v6"), str(SCRIPTS)]

import v6_groups as groups  # noqa: E402
from v6_measure import corrected  # noqa: E402
from v6_release import confirm, screen  # noqa: E402
from v6_render import NAMES, corners, native  # noqa: E402
from v6_scanner import selection  # noqa: E402
from v6_sources import cert  # noqa: E402
from v6_validate import validate_pair, verify_files  # noqa: E402
from v6_verify import identity  # noqa: E402


def specimen(i, grade=5, serial=None):
    key = f"fc_example{i}"
    s = serial or str(i + 12345678)
    h = hashlib.sha256(key.encode()).hexdigest()
    return dict(
        id=key,
        source="fc",
        year=1971,
        sport="Baseball",
        item_name=f"1971 Topps Hank Aaron #400 PSA {grade}",
        printed_title="1971 TOPPS #400\nHANK AARON EX",
        grade=grade,
        psa_cert=s,
        reason=None,
        label_read={"grade": grade, "serial": s},
        scans={
            side: dict(support=0.9, native_size=[500, 700], codes=[s], sha256=groups.key(key + side))
            for side in ("front", "back")
        },
        paths={k: f"cards/{h[:2]}/{key}/{k}.jpg" for k in NAMES},
        image_hashes={k: groups.key("view" + key + k) for k in NAMES},
        perceptual_hashes={"front": h[:16], "back": h[16:32]},
        thumbs={k: base64.b64encode(np.arange(1024, dtype=np.uint8)).decode() for k in ("front", "back")},
    )


def test_grade_read_is_independent_and_certificates_must_agree():
    assert cert("00001234567") == "1234567"
    r = specimen(1)
    confirm(r)
    r["label_read"]["grade"] = 7
    with pytest.raises(ValueError, match="invalid label"):
        confirm(r)
    r["label_read"]["grade"] = 5
    r["scans"]["back"]["codes"] = ["11223344"]
    with pytest.raises(ValueError, match="cert mismatch"):
        confirm(r)
    assert identity(r, "1971 TOPPS #500\nHANK AARON EX") == "card_number_disagrees"
    assert identity(r, "1971 TOPPS #400\nHANK AARON EX 5 (OC)") == "possible_qualifier"
    assert screen(dict(r, item_name="2000 Pokémon Gym Challenge #400 PSA 5"), {}) == "nonstandard_product"


def test_cert_conflict_and_raw_photo_reuse_never_enter_split():
    a, b, c, d = specimen(1), specimen(2), specimen(3), specimen(4)
    b["scans"]["back"]["sha256"] = a["scans"]["back"]["sha256"]
    c["psa_cert"] = d["psa_cert"]
    c["grade"] = 7
    rows, rejected, _ = groups.reconcile([a, b, c, d], ({}, {}, set(), set()))
    assert not rows
    assert Counter(rejected.values()) == {"same_cert_different_grade": 2, "different_cert_same_photo": 2}


def test_repeat_keeps_history_and_better_geometry():
    a = specimen(1)
    b = specimen(2, serial=a["psa_cert"])
    a["scans"]["back"]["support"] = 0.7
    prior = ({a["id"]: {"v5_train"}}, {}, {b["id"]}, {b["id"]})
    rows, rejected, _ = groups.reconcile([a, b], prior)
    assert rows == [b] and rejected[a["id"]] == "repeat_certificate"
    assert b["repeat_ids"] == [a["id"]] and not b["historical_eligible"]
    assert b["subject"] == "hank aaron" and b["design_corroborated"]


def test_very_close_images_both_go_to_review():
    a, b = specimen(3), specimen(4)
    b["perceptual_hashes"] = a["perceptual_hashes"].copy()
    b["perceptual_hashes"]["front"] = f"{int(a['perceptual_hashes']['front'], 16) ^ 7:016x}"
    rows, blocked, near = groups.reconcile([a, b], ({}, {}, set(), set()))
    assert not rows and len(blocked) == 2 and near[0][2] == 3


@pytest.mark.parametrize("turns", range(4))
def test_raw_coordinate_transform_and_corner_order(turns):
    photo = np.zeros((1100, 660, 3), np.uint8)
    for index, (x, y) in enumerate([(70, 285), (590, 285), (70, 1020), (590, 1020)], 1):
        photo[y - 36 : y + 36, x - 36 : x + 36] = index * 50
    raw = np.ascontiguousarray(np.rot90(photo, -turns))
    info = {"frame": [0, 0, 1, 1], "turns": turns, "quad": [[70, 285], [590, 285], [590, 1020], [70, 1020]]}
    face = native(raw, info)
    assert face.shape[1::-1] == tuple(info["native_size"])
    if turns % 2:
        face = np.rot90(face)
    tips = {name: int(v[10 if name[0] == "t" else -10, 10 if name[1] == "l" else -10, 0]) for name, v in corners(face)}
    assert tips == {"tl": 50, "tr": 100, "bl": 150, "br": 200}


def test_no_unknown_centering_becomes_a_measurement():
    item = {"features": {}, "feature_validity": {}}
    invalid = dict(worst_ratio=None, lr=None, tb=None, valid=False, confidence=0.0)
    out = corrected(item, dict(front=invalid, back=invalid))
    assert out["centering"]["front"]["worst_ratio"] is None
    assert out["features"]["front_max_offcenter"] == 0.5
    assert not out["feature_validity"]["front_max_offcenter"]
    assert not out["feature_validity"]["psa_centering_cap_back"]


def test_splits_are_reproducible_and_calibration_is_separate():
    rows = []
    for i in range(400):
        rows.append(
            dict(
                id=str(i),
                source="fc",
                grade=i % 10 + 1,
                era="1970-89",
                paired_eligible=i < 5,
                historical_eligible=i < 5,
                design_family=str(i // 3),
                card_design_id=str(i // 3),
                design_corroborated=True,
                subject="hank aaron",
            )
        )
    other = json.loads(json.dumps(rows))[::-1]
    assert groups.partition(rows) == {"train": 320, "val": 30, "test": 30, "calibration": 20}
    groups.partition(other)
    assert [r["split"] for r in rows] == [r["split"] for r in other[::-1]]
    assert all(r["split"] == "test" for r in rows[:5])
    used = {r["design_family"] for r in rows if r["split"] != "test"}
    assert all(r["design_family"] not in used for r in rows if r["test_cohort"] == "unseen")
    for r in rows[:100]:
        r["card_design_id"] = "popular"
    w = groups.weights(rows)
    assert set(w) == {r["id"] for r in rows if r["split"] == "train"}
    assert sum(w.values()) == pytest.approx(320)
    assert sum(w.get(r["id"], 0) for r in rows[:100]) <= 32.00001
    assert 0 < min(w.values()) <= max(w.values()) <= 12


def test_ranking_cannot_use_test_or_equal_grades():
    a, b, c = [groups.describe(specimen(i, g)) for i, g in enumerate((4, 5, 5))]
    for r in (a, b, c):
        r["split"] = "train"
    c["split"] = "test"
    pairs = groups.ranking([a, b, c])
    assert len(pairs) == 1 and pairs[0]["grade_delta"] == 1
    validate_pair(pairs[0], {r["id"]: r for r in (a, b, c)})
    a["split"] = "calibration"
    with pytest.raises(ValueError, match="non-training"):
        validate_pair(pairs[0], {r["id"]: r for r in (a, b, c)})
    assert not groups.ranking([a, b, c])


def test_corrupted_release_cannot_pass(tmp_path):
    source = tmp_path / "source"
    out = tmp_path / "result"
    hashes = {}
    for k in NAMES:
        name = "cards/11/item/" + k + ".jpg"
        path = source / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(k.encode())
        hashes[name] = hashlib.sha256(k.encode()).hexdigest()
    verify_files(out, hashes, source, seal=True)
    verify_files(out, hashes)
    (out / name).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="wrong image"):
        verify_files(out, hashes)


def test_scanner_never_pads_missing_sets():
    with pytest.raises(ValueError, match="Not enough distinct scans"):
        selection([], 50)


def test_weighted_epochs_are_deterministic_and_training_only():
    from v6_sample import epoch

    rows = [dict(id=str(i), card_design_id=str(i // 3), sample_weight=0.5 + i % 2, split="train") for i in range(120)]
    order = list(epoch(rows, 0))
    assert len(order) == 120
    assert order == list(epoch(rows, 0)) and order != list(epoch(rows, 1))
    assert all(rows[r["train_index"]]["id"] == r["id"] for r in order)
    rows[-1]["split"] = "val"
    with pytest.raises(ValueError, match="training rows"):
        list(epoch(rows, 0))


def test_refinement_requires_matching_stock_behind_both_clip_ends():
    from v6_perimeter import edges
    from v6_refine import refine

    paper = np.full((960, 640, 3), 225, dtype=np.uint8)
    paper[:18] = 20
    paper[2:14, 96:-96] = 197
    scores = edges(paper)
    assert scores[0] >= 70
    trimmed, offsets = refine(paper, scores)
    assert offsets == [17, 0, 0, 0]
    assert trimmed.shape == (943, 640, 3)
    assert not np.any(trimmed[1:] != 225)
    assert max(edges(trimmed)) < 70
    paper[:18, :90] = 225
    assert refine(paper, edges(paper))[1] == [0, 0, 0, 0]


def test_a_photo_that_was_cut_off_on_the_way_is_not_kept(tmp_path, monkeypatch):
    import fetch_cc
    from PIL import Image

    photo = io.BytesIO()
    Image.effect_noise((300, 400), 90).save(photo, "JPEG")
    whole = photo.getvalue()

    class Answer(io.BytesIO):
        def geturl(self):
            return "https://arweave.net/a"

    def download(data):
        monkeypatch.setattr(fetch_cc.urllib.request, "urlopen", lambda url, timeout: Answer(data))
        return fetch_cc.download(("a", "front", "https://arweave.net/a"))[2]

    monkeypatch.setattr(fetch_cc, "CACHE", tmp_path)
    monkeypatch.setattr(fetch_cc.time, "sleep", lambda seconds: None)
    drawing = io.BytesIO()
    Image.effect_noise((400, 600), 90).save(drawing, "PNG")
    parts = drawing.getvalue().split(b"IDAT")
    broken = b"IDAT".join(parts[:2]) + bytes(4) + b"IDAT".join(parts[2:])
    for damaged in (whole[:len(whole) // 2], whole[:-100], broken):
        assert download(damaged) != "ok"
        assert not list(tmp_path.iterdir())   # so that the next run asks for it again
    assert download(whole) == "ok"
    assert [path.read_bytes() for path in tmp_path.iterdir()] == [whole]
