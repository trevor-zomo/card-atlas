"""V7 model selection, calibration and locked scoring in separate processes.

Only the fit command learns parameters. It receives validation and calibration inputs.
The score command receives a read-only decision, the frozen models' predictions and test inputs.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import eval_vision_and_vlm as evaluation
import extract_card_cv_features as features
import numpy as np
import train_ensemble_fusion as fusion
from PIL import Image

MODELS = ("convnext", "dino_control", "dino_pairs")
COUNTS = {"val": 5652, "calibration": 3768, "test": 5652}
# Camera and cropping measurements are diagnostic only.
DIAGNOSTICS = {"blur_laplacian_var", "exposure_clip_frac", "front_min_dim", "aspect_ratio_err"}
FEATURES = tuple(name for name in fusion.CV_DEFAULTS if name not in DIAGNOSTICS)


def manifest(data, split):
    with (data / f"{split}.jsonl").open() as stream:
        rows = [json.loads(line) for line in stream]
    if len(rows) != COUNTS[split] or any(r["split"] != split or r["dataset_version"] != "v7" for r in rows):
        raise ValueError(f"Unexpected {split} manifest")
    if len({r["id"] for r in rows}) != len(rows):
        raise ValueError(f"Duplicate {split} IDs")
    return {r["id"]: r for r in rows}


def measured_views(data, row):
    """Reproduce the serving inputs without using auction geometry, labels or source information."""
    views = {}
    for name in ("front", "back", *features.CORNER_NAMES):
        raw = (data / row["paths"][name]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != row["image_hashes"][name]:
            raise ValueError(f"Image checksum mismatch for {row['id']} {name}")
        with Image.open(io.BytesIO(raw)) as im:
            views[name] = im.convert("RGB")
    return features.v7_features(views.pop("front"), views.pop("back"), views)


def subset_features(data, output, splits, workers=1):
    """Compute only the requested splits. Fitting and scoring receive isolated feature tables."""
    groups = {split: manifest(data, split) for split in splits}
    if len(set().union(*groups.values())) != sum(map(len, groups.values())):
        raise ValueError("Overlapping split IDs")

    def project(row):
        values = fusion._feature_values(measured_views(data, row))
        return {k: values[k] for k in FEATURES}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for split, rows in groups.items():
            projected = dict(zip(rows, pool.map(project, rows.values()), strict=True))
            fusion._write_json(output / f"{split}_features.json", projected)


def load_split(data, output, split):
    rows = manifest(data, split)
    predictions = fusion._load_split([output / name / f"preds_{split}.npz" for name in MODELS])
    features = json.loads((output / f"{split}_features.json").read_text())
    if set(predictions.ids) != rows.keys() or features.keys() != rows.keys():
        raise ValueError(f"{split} IDs do not match")
    ordered = [rows[key] for key in predictions.ids]
    for field, actual in (
        ("grade", predictions.grades),
        ("source", predictions.sources),
        ("sport", predictions.sports),
    ):
        if not np.array_equal([row[field] for row in ordered], actual):
            raise ValueError(f"{split} {field} mismatch")
    cv = [features[key] for key in predictions.ids]
    if any(row.keys() != set(FEATURES) for row in cv):
        raise ValueError("Invalid feature columns")
    # The projected files encode invalid values as null. Restore explicit flags at the prediction boundary.
    projected = [{"features": r, "feature_validity": {k: v is not None for k, v in r.items()}} for r in cv]
    return predictions, ordered, projected


def mae(split, probs):
    return float(np.abs(fusion.expected_grades(probs) - split.grades).mean())


def calibrate(cal, cv, dino):
    """Fit only on calibration rows. Use out-of-fold errors to screen the optional residual."""
    models = {}
    for i, name in enumerate(MODELS):
        models[name] = {
            "schema_version": 1,
            "model_names": [name],
            "vision": fusion._fit_vision(cal.probs[i : i + 1], cal.grades),
            "use_cv_fusion": False,
            "residual": None,
            "cv_feature_names": [],
        }
    duo = cal.probs[[0, MODELS.index(dino)]]
    model, oof, _, _ = fusion._fit_with_oof(duo, fusion._cv_data(cv, FEATURES), cal.grades, FEATURES, 5, 42)
    model.update(schema_version=1, model_names=["convnext", dino])
    models["vision_only"] = {**model, "residual": None, "use_cv_fusion": False}
    if model["residual"] is not None:
        models["vision_plus_cv"] = {**model, "use_cv_fusion": True, "requires_feature_validity": True}
    return models, oof, model["use_cv_fusion"]


def predict(split, cv, models):
    by_name = dict(zip(MODELS, split.probs, strict=True))
    return {name: fusion.predict_fusion(model, by_name, cv)[1] for name, model in models.items()}


def report(split, rows, probs, tag):
    result = evaluation.compute_report(
        split.grades.tolist(), probs.tolist(), sources=split.sources.tolist(), sports=split.sports.tolist(), tag=tag
    )
    errors = np.abs(fusion.expected_grades(probs) - split.grades).tolist()
    result["per_era_mae"] = evaluation.group_mae([r["era"] for r in rows], errors)
    if tag == "test":
        result["by_design"] = evaluation.group_mae([r["test_cohort"] for r in rows], errors)
        result["no_known_prior_fit"] = evaluation.group_mae(
            ["" if r["prior_fit_overlap"] else "clean" for r in rows], errors
        ).get("clean")
    return result


def identity(key):
    return hashlib.sha256(key.encode()).hexdigest()


def fit(data: Path, output: Path):
    """Choose on validation, fit calibration separately, then freeze a complete decision."""
    if (output / "decision.json").exists():
        raise FileExistsError("A decision has already been frozen")
    val, rows, val_cv = load_split(data, output, "val")
    cal, _, cal_cv = load_split(data, output, "calibration")
    if set(val.ids).intersection(cal.ids):
        raise ValueError("Calibration and validation overlap")
    raw = {name: mae(val, p) for name, p in zip(MODELS, val.probs, strict=True)}
    dino = min(MODELS[1:], key=raw.get)
    models, oof, allow_cv = calibrate(cal, cal_cv, dino)
    preds = predict(val, val_cv, models)
    choices = ["convnext", dino, "vision_only"]
    if allow_cv:
        choices.append("vision_plus_cv")
    selected = min(choices, key=lambda name: mae(val, preds[name]))
    decision = {
        "selected": selected,
        "serving": {"tta": False, "member_temperature": 1.0, "views": "v7",
                    "feature_method": features.V7_FEATURE_METHOD},
        "validation_reference": {str(key): p.tolist() for key, p in zip(val.ids[:8], preds[selected][:8], strict=True)},
        "dino": dino,
        "models": models,
        "raw_validation_mae": raw,
        "calibration_oof": oof,
        "cv_eligible": allow_cv,
        "validation": {name: report(val, rows, values, "val") for name, values in preds.items()},
        "non_test_id_hashes": sorted(identity(key) for key in [*val.ids, *cal.ids]),
    }
    fusion._write_json(output / "selected_model.json", models[selected])
    fusion._write_json(output / "decision.json", decision)
    print(f"Frozen validation choice {selected}, DINO trial {dino}, CV eligible {allow_cv}", flush=True)


def score(data: Path, output: Path, decision_path: Path):
    """Score all predeclared comparisons once. No parameters or choices change here."""
    decision = json.loads(decision_path.read_text())
    if decision["serving"]["feature_method"] != features.V7_FEATURE_METHOD:
        raise ValueError("Scoring requires the frozen feature extractor")
    if (output / "test_report.json").exists():
        raise FileExistsError("Test scoring already complete")
    test, rows, cv = load_split(data, output, "test")
    if set(decision["non_test_id_hashes"]).intersection(map(identity, test.ids)):
        raise ValueError("Test overlaps calibration or validation")
    probs = predict(test, cv, decision["models"])
    selected = decision["selected"]
    results = {name: report(test, rows, values, "test") for name, values in probs.items()}
    path = output / "test_report.md"
    path.write_text(evaluation.report_to_markdown(results[selected]))
    np.savez_compressed(
        output / "selected_predictions.npz",
        ids=test.ids,
        grades=test.grades,
        probs=probs[selected],
        pred_cont=fusion.expected_grades(probs[selected]),
    )
    fusion._write_json(output / "test_report.json", {"selected": selected, "results": results})
    print(f"Final test MAE for frozen choice {selected} = {results[selected]['mae_cont']}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("prepare-fit", "fit", "prepare-test", "score"))
    parser.add_argument("--data", type=Path, default=Path("/release"))
    parser.add_argument("--output", type=Path, default=Path("/out"))
    parser.add_argument("--decision", type=Path, default=Path("/frozen/decision.json"))
    args = parser.parse_args()
    if args.phase == "fit":
        fit(args.data, args.output)
    elif args.phase == "score":
        score(args.data, args.output, args.decision)
    else:
        splits = ("val", "calibration") if args.phase == "prepare-fit" else ("test",)
        subset_features(args.data, args.output, splits, workers=4)


if __name__ == "__main__":
    main()
