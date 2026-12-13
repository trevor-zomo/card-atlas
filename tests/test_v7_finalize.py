"""Offline v7 calibration and scoring checks with deliberately separate tiny partitions."""

import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import train_ensemble_fusion as fusion  # noqa: E402
from v7 import finalize  # noqa: E402


def feature_row(key, grade):
    values = dict(fusion.CV_DEFAULTS)
    values.update(front_lr_ratio=0.8, front_centering_conf=0.97, edge_wear_max=10.0 - grade)
    valid = dict.fromkeys(values, True)
    valid["front_lr_ratio"] = False
    valid["psa_centering_cap_front"] = False
    return dict(id=key, grade=grade, features=values, feature_validity=valid)


def make_split(root, output, split, n=30):
    output.mkdir(exist_ok=True)
    rows = []
    grades = 1 + np.arange(n) % 10
    with (root / "cv_features_v7.jsonl").open("a") as features:
        for i, grade in enumerate(grades.tolist()):
            key = f"{split}-{i}"
            rows.append(
                dict(
                    id=key,
                    dataset_version="v7",
                    split=split,
                    grade=grade,
                    era="2000s",
                    sport="Baseball",
                    source="auction",
                    prior_fit_overlap=i == 0,
                    test_cohort="familiar" if i % 2 else "unseen",
                )
            )
            print(json.dumps(feature_row(key, grade)), file=features)
    (root / f"{split}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    for i, name in enumerate(finalize.MODELS):
        dest = output / name
        dest.mkdir(exist_ok=True)
        # Ranking beats control for these validation cards. Test labels may not reverse the choice.
        offset = (1, 2, 0)[i]
        p = np.eye(10)[np.minimum(grades - 1 + offset, 9)] * 0.9 + 0.01
        ix = np.roll(np.arange(n), i)
        np.savez(
            dest / f"preds_{split}.npz",
            ids=np.array([r["id"] for r in rows])[ix],
            grades=grades[ix],
            sources=["auction"] * n,
            sports=["Baseball"] * n,
            logits=np.zeros((n, 9)),
            pred_cont=p[ix] @ fusion.GRADES,
            probs=p[ix],
        )


def test_v7_frozen_pipeline(tmp_path, monkeypatch):
    monkeypatch.setattr(finalize, "COUNTS", dict.fromkeys(["val", "calibration", "test"], 30))
    fit_dir = tmp_path / "fitting"
    for split in ("val", "calibration"):
        make_split(tmp_path, fit_dir, split)
    finalize.subset_features(tmp_path, fit_dir, ("val", "calibration"))
    cv = json.loads((fit_dir / "calibration_features.json").read_text())
    assert len(cv) == 30 and cv["calibration-0"]["front_lr_ratio"] is None
    assert not (
        {"grade", "source", "blur_laplacian_var", "exposure_clip_frac", "front_min_dim", "aspect_ratio_err"}
        & cv["calibration-0"].keys()
    )
    finalize.fit(tmp_path, fit_dir)
    decision = fit_dir / "decision.json"
    before = decision.read_bytes()
    frozen = json.loads(before)
    assert frozen["dino"] == "dino_pairs"
    assert frozen["calibration_oof"]["folds"] == 5
    assert "vision_only" in frozen["validation"] and "vision_plus_cv" in frozen["validation"]
    with pytest.raises(FileExistsError):
        finalize.fit(tmp_path, fit_dir)
    test_dir = tmp_path / "scoring"
    make_split(tmp_path, test_dir, "test")
    finalize.subset_features(tmp_path, test_dir, ("test",))

    def never_fit(*args, **kwargs):
        pytest.fail("Test data reached fitting")

    monkeypatch.setattr(fusion, "_fit_vision", never_fit)
    monkeypatch.setattr(fusion, "_fit_with_oof", never_fit)
    finalize.score(tmp_path, test_dir, decision)
    result = json.loads((test_dir / "test_report.json").read_text())
    assert decision.read_bytes() == before and result["selected"] == frozen["selected"]
    metrics = result["results"][result["selected"]]
    assert metrics["by_design"]["unseen"]["n"] == 15
    assert metrics["per_era_mae"]["2000s"]["n"] == 30
    assert metrics["no_known_prior_fit"]["n"] == 29
    with pytest.raises(FileExistsError):
        finalize.score(tmp_path, test_dir, decision)


def test_validity_masks_are_applied_during_fit_and_prediction(tmp_path):
    rows = [feature_row(str(i), i + 1) for i in range(10)]
    for i, row in enumerate(rows):
        if i < 5:
            row["feature_validity"]["front_lr_ratio"] = True
            row["features"]["front_lr_ratio"] = 0.5 + i / 10

    def fit_and_predict(index):
        path = tmp_path / "cv.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in index))
        cv = fusion._cv_data(list(fusion._load_features(path).values()), finalize.FEATURES)
        probs = np.full((10, 10), 0.1)
        resid = fusion._fit_residuals(probs, cv, np.arange(1.0, 11.0), finalize.FEATURES, (0.1,))[0.1]
        model = dict(
            model_names=["convnext"],
            vision=dict(temperature=1.0, weights=[1.0]),
            use_cv_fusion=True,
            cv_feature_names=list(finalize.FEATURES),
            residual=resid,
        )
        return model, fusion.predict_fusion(model, {"convnext": probs}, index)[0]

    model, preds = fit_and_predict(rows)
    assert model["residual"]["center"][finalize.FEATURES.index("front_lr_ratio")] == pytest.approx(0.2 * 0.97)
    for row in rows:
        row["features"]["psa_centering_cap_front"] = -500
        if not row["feature_validity"]["front_lr_ratio"]:
            row["features"]["front_lr_ratio"] = 700
    changed, after = fit_and_predict(rows)
    assert model == changed
    np.testing.assert_array_equal(preds, after)
    rows[0]["feature_validity"]["front_lr_ratio"] = "unknown"
    with pytest.raises(ValueError, match="boolean"):
        fit_and_predict(rows)


def test_overlap_stops_calibration(tmp_path, monkeypatch):
    monkeypatch.setattr(finalize, "COUNTS", {"val": 30, "calibration": 30})
    for split in ("val", "calibration"):
        make_split(tmp_path, tmp_path / "out", split)
    duplicate = (tmp_path / "val.jsonl").read_text().replace('"split": "val"', '"split": "calibration"')
    (tmp_path / "calibration.jsonl").write_text(duplicate)
    with pytest.raises(ValueError, match="Overlapping"):
        finalize.subset_features(tmp_path, tmp_path / "out", ("val", "calibration"))
