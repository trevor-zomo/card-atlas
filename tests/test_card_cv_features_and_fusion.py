"""Synthetic checks for card CV extraction, validation-only fusion, and JSON artifacts."""

from __future__ import annotations

import base64
import importlib
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

# The scripts directory is intentionally outside the installed card_grading package.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import extract_card_cv_features as extract  # noqa: E402
from scripts import train_ensemble_fusion as fusion  # noqa: E402


def make_card(
    left: int = 50, right: int = 50, top: int = 50, bottom: int = 50, *, width: int = 500, height: int = 700,
) -> Image.Image:
    rgb = np.empty((height, width, 3), dtype=np.uint8)
    rgb[:] = (55, 75, 88)
    y, x = np.ogrid[:height - top - bottom, :width - left - right]
    art = (27 * np.sin(x / 30) + 23 * np.cos(y / 65)).astype(int)
    rgb[top:height - bottom, left:width - right] = np.stack((155 + art, 163 - art, 115 + art // 2), axis=-1)
    return Image.fromarray(rgb)


def test_centering_confidence_caps_and_order():
    features = extract.extract_features(make_card(), make_card(left=90, right=10), already_cropped=True)
    assert tuple(features) == extract.FEATURE_NAMES == tuple(fusion.CV_DEFAULTS)
    assert all(isinstance(value, float) and np.isfinite(value) for value in features.values())
    assert features["front_min_dim"] == 500
    assert features["front_centering_conf"] > 0.9
    assert features["front_lr_ratio"] == features["front_tb_ratio"] == 0.5
    assert features["psa_centering_cap_front"] == 10
    assert features["has_back"] == 1
    assert features["back_centering_conf"] > 0.9
    assert features["back_max_offcenter"] == pytest.approx(0.90)
    assert features["psa_centering_cap_back"] == 9

    offcenter = extract.extract_features(make_card(70, 30, 35, 65))
    assert offcenter["front_lr_ratio"] == pytest.approx(0.70)
    assert offcenter["front_tb_ratio"] == pytest.approx(0.65)
    assert offcenter["front_max_offcenter"] == pytest.approx(0.70)
    assert offcenter["front_centering_conf"] > 0.9
    assert offcenter["psa_centering_cap_front"] == 7
    assert offcenter["has_back"] == offcenter["back_centering_conf"] == 0
    assert offcenter["psa_centering_cap_back"] == 10


@pytest.mark.parametrize(("share", "cap"), [(55, 10), (56, 9), (60, 9), (61, 8), (65, 8), (71, 6)])
def test_front_cap_boundaries(share, cap):
    computed, _ = extract._centering(np.asarray(make_card(share, 100 - share)), "front")
    assert computed["psa_centering_cap_front"] == cap


def test_borderless_card_and_tiny_input_return_safe_features():
    for image in (make_card(0, 0, 0, 0), Image.new("RGB", (1, 1), "black")):
        features = extract.extract_features(image)
        assert features["front_centering_conf"] < 0.5
        assert features["psa_centering_cap_front"] == 10
        assert all(np.isfinite(list(features.values())))


@pytest.mark.parametrize("landscape", [False, True])
def test_raw_slab_geometry_excludes_label_and_rails(landscape):
    card = make_card(70, 30)
    slab = Image.new("RGB", (625, 970), (21, 22, 24))
    draw = ImageDraw.Draw(slab)
    draw.rectangle((15, 10, 609, 950), outline=(110, 114, 120), width=4)
    draw.rectangle((65, 40, 560, 168), fill="white", outline="red", width=16)
    slab.paste(card, (62, 220))
    if landscape:
        slab = slab.transpose(Image.Transpose.ROTATE_90)
    features = extract.extract_features(slab)
    assert features["front_min_dim"] == pytest.approx(500, abs=3)
    assert features["aspect_ratio_err"] < 0.01
    ratio = "front_tb_ratio" if landscape else "front_lr_ratio"
    assert features[ratio] == pytest.approx(0.70, abs=0.03)
    assert features["front_centering_conf"] > 0.8


def test_corner_whitening_edge_wear_and_crease():
    clean = make_card()
    baseline = extract.extract_features(clean)
    worn = clean.copy()
    draw = ImageDraw.Draw(worn)
    draw.polygon([(499, 699), (499, 681), (481, 699)], fill=(248, 248, 248))
    for y in range(220, 430, 24):
        draw.rectangle((0, y, 5, y + 9), fill=(248, 248, 248))
    draw.line((65, 250, 450, 442), fill=(245, 244, 242), width=3)
    changed = extract.extract_features(worn)
    assert changed["corner_whiten_max"] > baseline["corner_whiten_max"] + 0.15
    assert changed["corner_sharp_min"] < baseline["corner_sharp_min"] - 0.15
    assert changed["edge_wear_max"] > baseline["edge_wear_max"] + 0.1
    assert changed["surface_crease_score"] > baseline["surface_crease_score"] + 0.07
    assert changed["surface_hf_noise"] > baseline["surface_hf_noise"]
    assert changed["blur_laplacian_var"] > baseline["blur_laplacian_var"]

    corner = worn.crop((390, 590, 500, 700))
    corner_only = extract.extract_features(clean, corners={"br": corner})
    assert corner_only["corner_whiten_max"] == changed["corner_whiten_max"]
    assert corner_only["edge_wear_max"] == baseline["edge_wear_max"]


def test_native_resolution_thin_crease_between_orientation_bins():
    card = make_card(left=65, right=65, top=140, bottom=140, width=900, height=1260)
    clean = extract.extract_features(card)
    ImageDraw.Draw(card).line((150, 380, 750, 614), fill=(239, 240, 242), width=2)
    folded = extract.extract_features(card)
    assert folded["front_min_dim"] == 900
    assert folded["surface_crease_score"] > clean["surface_crease_score"] + 0.1


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_extractor_cli_threads_multiple_manifests_and_resume(tmp_path):
    card = make_card(width=200, height=280, left=20, right=20, top=20, bottom=20)
    card.save(tmp_path / "front.jpg", quality=100)
    val, test = tmp_path / "val.jsonl", tmp_path / "test.jsonl"
    a = {"id": "one", "grade": 10, "source": "vault", "sport": "Baseball", "paths": {"front": "front.jpg"}}
    b = {"id": "two", "grade": 9, "views": [{"name": "front", "path": "front.jpg", "already_cropped": True}]}
    _write_jsonl(val, [a])
    _write_jsonl(test, [a, b])
    out = tmp_path / "features.jsonl"
    cmd = [
        sys.executable, extract.__file__, str(val), "--manifest", str(test), "--dataset_root", str(tmp_path),
        "--out", str(out), "--workers", "2",
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    first, second = _read_jsonl(out)
    assert (first["id"], second["id"]) == ("one", "two")
    assert (first["source"], first["sport"], first["grade"]) == ("vault", "Baseball", 10)
    assert first["features"] == second["features"]
    assert tuple(first["features"]) == extract.FEATURE_NAMES

    with out.open("ab") as handle:
        handle.write(b'{"id": "torn')
    _write_jsonl(val, [a, dict(a, id="three")])
    subprocess.run([*cmd, "--resume"], check=True, capture_output=True)
    recovered = _read_jsonl(out)
    assert recovered[:2] == [first, second]
    assert [row["id"] for row in recovered] == ["one", "two", "three"]


def _write_preds(path: Path, ids, grades, sources, probs, order=None):
    order = np.arange(len(ids)) if order is None else order
    p = np.asarray(probs)
    cumulative = np.clip(np.flip(np.cumsum(np.flip(p, axis=1), axis=1), axis=1)[:, 1:], 1e-7, 1 - 1e-7)
    np.savez(
        path, ids=np.asarray(ids)[order], grades=np.asarray(grades)[order], sources=np.asarray(sources)[order],
        sports=np.repeat("Baseball", len(ids)), probs=p[order], logits=np.log(cumulative / (1 - cumulative))[order],
        pred_cont=(p * fusion.GRADES).sum(axis=1)[order], embeddings=np.zeros((len(ids), 3)),
    )


def _two_models(tmp_path, sharp, poor):
    """The predictions of a model that knows the grades and of one that has them the wrong way round."""
    spec = []
    for name in (sharp, poor):
        paths = []
        for split in ("val", "test"):
            y = np.tile([4, 6, 7, 9, 10], 9)
            ids = [f"{split}-{i}" for i in range(len(y))]
            p = 0.72 * np.eye(10)[(y if name == sharp else 11 - y) - 1] + 0.028
            path = tmp_path / f"{name}-{split}.npz"
            order = np.arange(len(y) - 1, -1, -1) if name == poor else None
            _write_preds(path, ids, y, np.repeat("vault", len(y)), p, order)
            paths.append(path)
        spec.append(f"{name}:{paths[0]}:{paths[1]}")
    return spec


def test_multi_model_ensemble_weights_and_no_cv_fallback(tmp_path):
    output = tmp_path / "output"
    report = fusion.train_fusion(_two_models(tmp_path, "sharp", "poor"), None, output)
    assert report["use_cv_fusion"] is False
    weights = report["vision"]["weights"]
    assert min(weights) >= 0 and sum(weights) == pytest.approx(1)
    assert weights[0] > 0.98
    assert report["vision"]["temperature"] < 1
    assert report["test"]["vision_only"]["mae_cont"] < 0.05
    assert report["test"]["vision_only"] == report["test"]["vision_plus_cv"]
    assert report["loso"]["vault"]["status"] == "insufficient_validation_from_other_sources"
    assert json.loads((output / "error_audit.json").read_text())["test"][0]["blur_laplacian_var"] is None


def _centering_capped_preds(tmp_path, split, n_per_case, features):
    case = np.tile(np.array([8, 9, 10, 8, 9, 10]), n_per_case)
    sources = np.tile(["vault"] * 3 + ["cc"] * 3, n_per_case)
    ids = [f"{split}-{i:03}" for i in range(len(case))]
    # The visual model can identify print quality, but at this resolution it
    # predicts similar grade distributions across all three centering categories.
    grade_probs = np.array([0, 0, 0, 0, 0, 0, 0.03, 0.28, 0.26, 0.43])
    probs = np.repeat(grade_probs[None, :], len(ids), axis=0)
    for key, grade in zip(ids, case, strict=True):
        ratio = {8: 0.63, 9: 0.58, 10: 0.51}[grade]
        features.append({
            "id": key,
            "features": {
                "front_lr_ratio": ratio, "front_tb_ratio": 0.50, "front_max_offcenter": ratio,
                "front_centering_conf": 0.95, "psa_centering_cap_front": float(grade),
                "blur_laplacian_var": 40.0,
            },
        })
    if split == "test":
        case[-1] = 6  # A deliberately mislabeled/bad crop case for audit ordering.
    path = tmp_path / f"{split}.npz"
    _write_preds(path, ids, case, sources, probs)
    return path, grade_probs


def test_nested_ab_loso_audit_and_round_trip_inference(tmp_path):
    features = []
    val, _ = _centering_capped_preds(tmp_path, "val", 24, features)
    test, vision_probs = _centering_capped_preds(tmp_path, "test", 24, features)
    feature_file = tmp_path / "features.jsonl"
    _write_jsonl(feature_file, features)
    out = tmp_path / "results"
    spec = f"vision:{val}:{test}"
    result = subprocess.run(
        [sys.executable, fusion.__file__, "--model_preds", spec, "--cv_features", str(feature_file),
         "--output_dir", str(out), "--folds", "4"],
        check=True, capture_output=True, text=True,
    )
    assert "Selected vision_plus_cv" in result.stdout
    report = json.loads((out / "fusion_report.json").read_text())
    assert report["use_cv_fusion"] is True
    assert report["validation_oof"]["vision_plus_cv_mae_cont"] < report["validation_oof"]["vision_only_mae_cont"] - 0.4
    baseline, fused = (report["test"][key] for key in ("vision_only", "vision_plus_cv"))
    assert fused["mae_cont"] < baseline["mae_cont"] - 0.4
    assert fused["mae_int"] < baseline["mae_int"]
    assert fused["rmse_cont"] < baseline["rmse_cont"]
    assert fused["exact_pct"] > baseline["exact_pct"]
    assert fused["within1_pct"] > 90
    assert 0 <= fused["ece_psa6_10"] <= 1
    assert fused["brier_psa6_10"] < baseline["brier_psa6_10"]
    assert all(fused["psa_8_9_10_mae"][str(g)]["mae"] < 0.1 for g in (8, 9, 10))
    assert set(fused["per_source_mae"]) == set(report["loso"]) == {"cc", "vault"}
    for holdout in report["loso"].values():
        assert holdout["validation_n"] == holdout["test_n"] == 72
        assert holdout["vision_plus_cv"]["mae_cont"] < holdout["vision_only"]["mae_cont"]

    audit = json.loads((out / "error_audit.json").read_text())
    assert len(audit["val"]) == len(audit["test"]) == 100
    bad = audit["test"][0]
    assert (bad["id"], bad["sport"], bad["source"], bad["true_grade"]) == ("test-143", "Baseball", "cc", 6)
    assert bad["pred_grade"] == pytest.approx(10, abs=0.1)
    assert bad["blur_laplacian_var"] == 40
    assert bad["front_max_offcenter"] == 0.51 and bad["front_centering_conf"] == 0.95
    assert [row["abs_error"] for row in audit["test"]] == sorted(
        (row["abs_error"] for row in audit["test"]), reverse=True,
    )

    model_path = out / "fusion_model.json"
    model = json.loads(model_path.read_text())
    preds, probs = fusion.predict_fusion(model, {"vision": vision_probs}, [features[0]["features"]])
    assert preds[0] == pytest.approx(8, abs=0.1)
    np.testing.assert_allclose((probs * fusion.GRADES).sum(axis=1), preds, atol=1e-10)
    np.testing.assert_allclose(probs.sum(axis=1), 1, atol=1e-10)
    vision_only = fusion.predict_fusion(model, {"vision": vision_probs})
    no_match = fusion.predict_fusion(model, {"vision": vision_probs}, [None])
    np.testing.assert_array_equal(vision_only[1], no_match[1])

    # Changing test labels must never alter selection, calibration, or fitted residuals.
    artifact = model_path.read_bytes()
    with np.load(test) as archive:
        modified = dict(archive)
    modified["grades"] = 11 - modified["grades"]
    np.savez(test, **modified)
    fusion.train_fusion([spec], feature_file, out, folds=4)
    assert model_path.read_bytes() == artifact


def test_low_centering_confidence_masks_ratios_and_caps():
    rows = [
        {"front_centering_conf": 0.30, "front_lr_ratio": 0.94, "psa_centering_cap_front": 6},
        {"front_centering_conf": 0.30, "front_lr_ratio": 0.50, "psa_centering_cap_front": 10},
    ]
    names = tuple(fusion.CV_DEFAULTS)
    cv = fusion._cv_data(rows, names)
    probs = np.repeat(np.eye(10)[9:10], 2, axis=0)
    data = fusion._residual_inputs(probs, cv, names)
    np.testing.assert_array_equal(data[0], data[1])


def test_cv_fusion_is_disabled_when_oof_mae_does_not_strictly_improve():
    y = np.tile([8, 9, 10], 8)
    probs = np.eye(10)[y - 1][None, ...]
    names = tuple(fusion.CV_DEFAULTS)
    cv = fusion._cv_data([{"edge_wear_max": i / len(y)} for i in range(len(y))], names)
    model, oof, _, _ = fusion._fit_with_oof(probs, cv, y, names, 4, 42)
    assert model["residual"] is not None
    assert model["use_cv_fusion"] is False
    assert oof["vision_plus_cv_mae_cont"] == pytest.approx(oof["vision_only_mae_cont"], abs=1e-9)


def test_rejects_val_test_id_overlap(tmp_path):
    path = tmp_path / "same.npz"
    _write_preds(path, ["one", "two"], [8, 10], ["a", "b"], np.eye(10)[[7, 9]])
    with pytest.raises(ValueError, match="disjoint"):
        fusion.train_fusion([f"vision:{path}:{path}"], None, tmp_path / "out")


# =====================================================================================================
# scripts/serve_convnext_grader.py: the service that grades with both networks
# =====================================================================================================


@pytest.fixture
def start_service(tmp_path, monkeypatch):
    """Starts the service with stand-ins for its networks: the ConvNeXt calls every card a 4, the DINO a 9."""
    torch = pytest.importorskip("torch")
    pytest.importorskip("transformers")
    from scripts import serve_convnext_grader as serve
    monkeypatch.syspath_prepend(Path(serve.__file__).parent)

    class Network(torch.nn.Module):
        def __init__(self, grade, answer=lambda logits: logits):
            super().__init__()
            self.answer = answer(torch.tensor([[20.0 if k <= grade else -20.0 for k in range(2, 11)]]))

        def forward(self, *views):
            return self.answer

    monkeypatch.setattr(serve, "MultiViewPsaOrdinalGrader", lambda backbone: Network(4))
    monkeypatch.setattr(importlib.import_module("train_multiview_ordinal_grader"), "build_model_from_checkpoint",
                        lambda checkpoint: Network(9, lambda logits: {"logits": logits}))
    checkpoint = tmp_path / "network.pt"
    torch.save({"state_dict": {}, "best_val_mae": 0.1, "full_hw": [64, 48], "corner_size": 32,
                "sizes": {"full": [64, 48], "corner": [32, 32]}}, checkpoint)
    return lambda model: serve.EnsembleGraderService(checkpoint, checkpoint, model, device_str="cpu")


def _sent(path):
    return base64.b64encode(path.read_bytes()).decode()


@pytest.mark.parametrize("size", [(1500, 2100), (864, 1578), (600, 840)], ids=["600 dpi", "tobacco card", "small"])
def test_service_measures_a_card_as_the_training_set_does(start_service, tmp_path, monkeypatch, size):
    from scripts import build_v2_multisource_dataset as build
    scans = [tmp_path / "front.png", tmp_path / "back.png"]
    for seed, path in enumerate(scans):
        card = np.asarray(make_card(60 + 9 * seed, 60, 60, 60, width=size[0], height=size[1]), dtype=float)
        grain = np.random.default_rng(seed).normal(0, 5, (*card.shape[:2], 1))
        Image.fromarray((card + grain).clip(0, 255).astype(np.uint8)).save(path)
    monkeypatch.setattr(build, "crop_psa_pair", lambda front, back, **_: (front, back, "cut out"))
    _, record, _ = build.process_one_card(
        build.CardCandidate("one", "fc", "1", 9, "Baseball", 1990, "", *scans), tmp_path / "cards")
    trained_on = extract._extract_row(record, tmp_path)["features"]

    (tmp_path / "fusion_model.json").write_text(json.dumps({"use_cv_fusion": True}))
    service, measured = start_service(tmp_path / "fusion_model.json"), []
    service._predict_fusion = lambda model, probs, rows: (measured.extend(rows), (np.ones(1), np.eye(10)[:1]))[1]
    service.grade(*map(_sent, scans))
    assert measured == [trained_on]


def test_each_network_keeps_its_weight_in_whatever_order_it_was_trained(start_service, tmp_path):
    make_card().save(tmp_path / "card.png")
    spec = _two_models(tmp_path, "dinov2_v5", "convnext_v5")
    for folder, order in (("a", spec), ("b", spec[::-1])):
        fusion.train_fusion(order, None, tmp_path / folder)
        answer = start_service(tmp_path / folder / "fusion_model.json").grade(_sent(tmp_path / "card.png"))
        assert answer["members"] == {"convnext_v5": 4, "dinov2_v5": 9}
        assert answer["expected_grade"] == pytest.approx(9, abs=0.1)

    (tmp_path / "fusion_model.json").write_text(json.dumps({"model_names": ["convnext_v3", "convnext_v5"]}))
    with pytest.raises(ValueError, match="one ConvNeXt and one DINO"):
        start_service(tmp_path / "fusion_model.json")


def test_service_tells_the_error_of_the_fusion_and_never_that_of_one_network(start_service, tmp_path):
    folder = tmp_path / "ensemble_v5"
    report = fusion.train_fusion(_two_models(tmp_path, "dinov2_v5", "convnext_v5"), None, folder)

    def told():
        return start_service(folder / "fusion_model.json").health_payload()["best_val_mae"]

    assert told() == round(report["test"][report["selected_variant"]]["mae_cont"], 4)
    (folder / "ensemble_v5_eval_report.json").write_text(json.dumps({"n": 45, "mae_cont": 0.5678}))
    assert told() == 0.5678
    for path in folder.glob("*report.json"):
        path.unlink()
    assert told() is None
