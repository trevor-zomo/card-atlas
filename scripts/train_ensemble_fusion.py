#!/usr/bin/env python3
"""Fit PSA ordinal probability blending and optional full-resolution CV residual fusion.

The NPZ models share card IDs and use class probabilities for PSA grades 1 through 10.
Validation is used for calibration and nested cross-validation. Test labels are used
for reporting. The JSON model can be loaded with json.load and passed to predict_fusion.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np

GRADES = np.arange(1.0, 11.0)
ALPHAS = (0.001, 0.01, 0.1, 1.0, 10.0)
CV_DEFAULTS = {
    "front_lr_ratio": 0.5, "front_tb_ratio": 0.5, "front_max_offcenter": 0.5,
    "front_centering_conf": 0.0, "psa_centering_cap_front": 10.0, "has_back": 0.0,
    "back_lr_ratio": 0.5, "back_tb_ratio": 0.5, "back_max_offcenter": 0.5,
    "back_centering_conf": 0.0, "psa_centering_cap_back": 10.0,
    "corner_whiten_max": 0.0, "corner_whiten_mean": 0.0, "corner_sharp_min": 0.0, "corner_sharp_mean": 0.0,
    "edge_wear_max": 0.0, "edge_wear_mean": 0.0, "surface_crease_score": 0.0, "surface_hf_noise": 0.0,
    "blur_laplacian_var": 0.0, "exposure_clip_frac": 0.0, "front_min_dim": 0.0, "aspect_ratio_err": 0.0,
}


@dataclass(frozen=True)
class Predictions:
    ids: np.ndarray
    grades: np.ndarray
    sources: np.ndarray
    sports: np.ndarray
    probs: np.ndarray


@dataclass(frozen=True)
class CVData:
    values: np.ndarray
    present: np.ndarray


def _load_npz(path: Path) -> Predictions:
    with np.load(path, allow_pickle=False) as archive:
        ids, sources, sports = (archive[name].astype(str) for name in ("ids", "sources", "sports"))
        grades = archive["grades"].astype(np.float64)
        probs = archive["probs"].astype(np.float64)
        logits, pred_cont = (archive[name] for name in ("logits", "pred_cont"))
    n = len(ids)
    if n == 0 or any(array.shape != (n,) for array in (ids, sources, sports, grades, pred_cont)):
        raise ValueError(f"{path}: expected nonempty matching vector fields")
    if (ids == "").any() or len(set(ids)) != n:
        raise ValueError(f"{path}: empty or duplicate IDs")
    if not np.isin(grades, GRADES).all():
        raise ValueError(f"{path}: PSA grades must be whole numbers from 1 to 10")
    if logits.shape != (n, 9) or not np.isfinite(logits).all() or not np.isfinite(pred_cont).all():
        raise ValueError(f"{path}: expected finite N x 9 logits and N continuous predictions")
    return Predictions(ids, grades, sources, sports, _normalize_probs(probs, n))


def expected_grades(probs: np.ndarray) -> np.ndarray:
    """Contract over ten grades directly, including on small Apple Accelerate batches."""
    return np.einsum("...g,g->...", probs, GRADES)


def _normalize_probs(probs: np.ndarray, n: int) -> np.ndarray:
    probs = np.asarray(probs, dtype=np.float64)
    if probs.shape != (n, 10) or not np.isfinite(probs).all() or (probs < 0).any():
        raise ValueError("expected finite nonnegative N x 10 grade probabilities")
    totals = probs.sum(axis=1, keepdims=True)
    if not np.isfinite(totals).all() or (totals <= 0).any():
        raise ValueError("each row of grade probabilities must have positive finite mass")
    return probs / totals


def _load_split(paths: list[Path]) -> Predictions:
    reference, *others = [_load_npz(path) for path in paths]
    probs = [reference.probs]
    for path, model in zip(paths[1:], others, strict=True):
        locations = {key: i for i, key in enumerate(model.ids)}
        if set(reference.ids) != locations.keys():
            raise ValueError(f"{path}: IDs must match the other models in this split")
        order = [locations[key] for key in reference.ids]
        for field in ("grades", "sources", "sports"):
            if not np.array_equal(getattr(model, field)[order], getattr(reference, field)):
                raise ValueError(f"{path}: {field} must agree by card ID across models")
        probs.append(model.probs[order])
    return Predictions(reference.ids, reference.grades, reference.sources, reference.sports, np.stack(probs))


def _feature_values(row: dict[str, Any]) -> dict[str, float | None]:
    """Keep explicit missing measurements distinct from genuine neutral values."""
    features = row.get("features", row)
    if not isinstance(features, dict):
        raise ValueError("expected a features mapping")
    if "feature_validity" not in row:
        return features
    validity = row["feature_validity"]
    if not isinstance(validity, dict) or validity.keys() != features.keys():
        raise ValueError("feature_validity must match the features mapping")
    if any(type(value) is not bool for value in validity.values()):
        raise ValueError("feature validity flags must be booleans")
    return {key: value if validity[key] else None for key, value in features.items()}


def _load_features(path: Path | None) -> dict[str, dict]:
    rows = {}
    if path is None:
        return rows
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                key = str(row["id"])
                if key in rows:
                    raise ValueError(f"duplicate card ID {key}")
                rows[key] = _feature_values(row)
            except (ValueError, TypeError, KeyError) as exc:
                raise ValueError(f"{path}:{number}: {exc}") from exc
    return rows


def _cv_data(rows: list[dict[str, Any] | None], names: tuple[str, ...]) -> CVData:
    defaults = np.array([CV_DEFAULTS[name] for name in names])
    values = np.broadcast_to(defaults, (len(rows), len(names))).copy()
    present = np.zeros(len(rows), dtype=bool)
    for i, row in enumerate(rows):
        if not row:
            continue
        features = _feature_values(row)
        for j, name in enumerate(names):
            if name not in features:
                continue  # legacy partial records retain their original defaults
            if features[name] is None:
                values[i, j] = np.nan
                continue
            values[i, j] = float(features[name])
            if not np.isfinite(values[i, j]):
                raise ValueError("CV feature values must be finite")
            present[i] = True
    return CVData(values, present)


def _temperature(log_probs: np.ndarray, temperature: float) -> np.ndarray:
    scaled = log_probs / temperature
    exp = np.exp(scaled - scaled.max(axis=-1, keepdims=True))
    return exp / exp.sum(axis=-1, keepdims=True)


def _project_simplex(vector: np.ndarray) -> np.ndarray:
    ordered = np.sort(vector)[::-1]
    shifts = (np.cumsum(ordered) - 1) / np.arange(1, len(vector) + 1)
    threshold = shifts[ordered > shifts][-1]
    projected = np.maximum(vector - threshold, 0)
    return projected / projected.sum()


def _simplex_weights(gram: np.ndarray, linear: np.ndarray) -> np.ndarray:
    n = len(linear)
    weights = np.full(n, 1.0 / n)
    if n == 1:
        return weights
    # Projected gradient for the convex ranked probability score at a fixed temperature.
    # The shared mean CDF cancels on the simplex; gram is built from centered model CDFs.
    lipschitz = float(np.linalg.eigvalsh(gram)[-1])
    if lipschitz < 1e-12:
        return weights
    point = weights
    for iteration in range(1, 361):
        new = _project_simplex(point + (linear - gram @ point) / lipschitz)
        if np.max(np.abs(new - weights)) < 1e-9:
            return new
        point = new + (iteration - 1) / (iteration + 2) * (new - weights)
        weights = new
    return weights


def _fit_vision(probs: np.ndarray, y: np.ndarray) -> dict[str, Any]:
    log_probs = np.log(np.maximum(probs, 1e-12))
    target = (y[:, None] <= GRADES[:-1]).ravel().astype(np.float64)
    best_loss, best_log_temp, best_weights = np.inf, 0.0, None

    def evaluate(log_temp: float) -> None:
        nonlocal best_loss, best_log_temp, best_weights
        calibrated = _temperature(log_probs, np.exp(log_temp))
        cdf = calibrated.cumsum(axis=-1)[..., :-1].reshape(len(probs), -1)
        common = cdf.mean(axis=0)
        design = cdf - common
        deviation = target - common
        gram = np.einsum("ik,jk->ij", design, design) / len(target)
        linear = np.einsum("ij,j->i", design, deviation) / len(target)
        weights = _simplex_weights(gram, linear)
        difference = weights @ design - deviation
        loss = float(np.mean(difference ** 2))
        if loss < best_loss - 1e-13 or (abs(loss - best_loss) <= 1e-13 and abs(log_temp) < abs(best_log_temp)):
            best_loss, best_log_temp, best_weights = loss, log_temp, weights

    grid = np.linspace(-np.log(4), np.log(4), 9)
    for point in grid:
        evaluate(float(point))
    step = grid[1] - grid[0]
    for point in np.linspace(max(grid[0], best_log_temp - step), min(grid[-1], best_log_temp + step), 9):
        evaluate(float(point))
    return {"weights": best_weights.tolist(), "temperature": float(np.exp(best_log_temp))}


def _blend(probs: np.ndarray, vision: dict[str, Any]) -> np.ndarray:
    calibrated = _temperature(np.log(np.maximum(probs, 1e-12)), vision["temperature"])
    return np.einsum("m,mnk->nk", vision["weights"], calibrated)


def _residual_inputs(probs: np.ndarray, cv: CVData, names: tuple[str, ...]) -> np.ndarray:
    values = cv.values.copy()
    index = {name: i for i, name in enumerate(names)}
    expected = expected_grades(probs)
    extras = [expected, probs.max(axis=1), np.sqrt(np.sum(probs * (GRADES - expected[:, None]) ** 2, axis=1))]
    for side in ("front", "back"):
        conf = np.clip(values[:, index[f"{side}_centering_conf"]], 0, 1)
        # Convert certainty below the extraction threshold into zero influence on centering.
        gated = np.where(conf >= 0.5, conf, 0)
        if side == "back":
            gated *= np.clip(values[:, index["has_back"]], 0, 1)
        for metric in ("lr_ratio", "tb_ratio", "max_offcenter"):
            pos = index[f"{side}_{metric}"]
            values[:, pos] = np.clip(values[:, pos] - 0.5, 0, 0.5) * gated
        pos = index[f"psa_centering_cap_{side}"]
        cap = np.clip(values[:, pos], 6, 10)
        values[:, pos] = (10 - cap) * gated
        extras.extend((
            np.maximum(expected - cap, 0) * gated,
            (probs * np.maximum(GRADES - cap[:, None], 0)).sum(axis=1) * gated,
        ))
    extra_names = ("front_min_dim", "blur_laplacian_var")
    for name in extra_names:
        if name not in index:
            continue
        pos = index[name]
        values[:, pos] = np.log1p(np.maximum(values[:, pos], 0))
    return np.column_stack((values, probs, *extras))


def _fit_residuals(
    probs: np.ndarray, cv: CVData, y: np.ndarray, names: tuple[str, ...],
    alphas: tuple[float, ...],
) -> dict[float, dict[str, Any] | None]:
    if cv.present.sum() < 2:
        return dict.fromkeys(alphas)
    mask = cv.present
    data = _residual_inputs(probs, cv, names)[mask]
    target = (y - expected_grades(probs))[mask]
    # Fit imputation on this training fold only, including interactions derived from missing caps.
    observed = np.isfinite(data)
    counts = np.maximum(1, observed.sum(axis=0))
    center = np.where(observed, data, 0).sum(axis=0) / counts
    centered = np.where(observed, data - center, 0)
    scale = np.sqrt((centered ** 2).sum(axis=0) / counts)
    scale[scale < 1e-9] = 1.0
    design = np.column_stack((np.ones(len(data)), np.clip(centered / scale, -8, 8)))
    models = {}
    penalty = np.eye(design.shape[1])
    penalty[0, 0] = 0
    for alpha in alphas:
        # Closed-form ridge initialization, then iteratively reweighted ridge for Huber loss.
        weights = np.ones(len(target))
        coeff = np.zeros(design.shape[1])
        for _ in range(12):
            weighted = (design.T * weights) / len(target)
            gram = np.einsum("ik,kj->ij", weighted, design)
            new = np.linalg.solve(gram + alpha * penalty, np.einsum("ij,j->i", weighted, target))
            if not np.isfinite(new).all():
                raise ValueError("Non-finite residual coefficients")
            if np.max(np.abs(new - coeff)) <= 1e-7:
                coeff = new
                break
            coeff = new
            weights = 1.0 / np.maximum(1.0, np.abs(target - np.einsum("ij,j->i", design, coeff)))
        models[alpha] = {
            "alpha": alpha, "center": center.tolist(), "scale": scale.tolist(),
            "intercept": float(coeff[0]), "coefficients": coeff[1:].tolist(),
        }
    return models


def _residual_prediction(
    probs: np.ndarray, cv: CVData, names: tuple[str, ...], model: dict[str, Any] | None,
) -> np.ndarray:
    predicted = expected_grades(probs)
    mask = cv.present
    if model and mask.any():
        data = _residual_inputs(probs, cv, names)[mask]
        centered = np.where(np.isfinite(data), data - model["center"], 0)
        scaled = np.clip(centered / model["scale"], -8, 8)
        predicted[mask] += model["intercept"] + np.einsum("ij,j->i", scaled, model["coefficients"])
    return np.clip(predicted, 1, 10)


def _shift_distribution(probs: np.ndarray, expected: np.ndarray) -> np.ndarray:
    """Translate probability mass along the ordinal grade scale to match the corrected mean."""
    result = probs.copy()
    adjusted = np.abs(expected - expected_grades(probs)) > 1e-12
    if not adjusted.any():
        return result
    selected = probs[adjusted]
    target = expected[adjusted]
    # Interpolate between neighboring integer shifts. Clipping at grades 1 and 10
    # preserves total mass, including for predictions close to either endpoint.
    low, high = np.full(len(target), -9), np.full(len(target), 9)
    row = np.arange(len(target))[:, None]
    while (high - low > 1).any():
        mid = (low + high) // 2
        mean = (selected * np.clip(GRADES + mid[:, None], 1, 10)).sum(axis=1)
        low, high = np.where(mean <= target, mid, low), np.where(mean > target, mid, high)
    a = np.clip(GRADES.astype(int) + low[:, None], 1, 10)
    b = np.clip(GRADES.astype(int) + high[:, None], 1, 10)
    ea, eb = (selected * a).sum(axis=1), (selected * b).sum(axis=1)
    share = np.clip(np.divide(target - ea, eb - ea, out=np.zeros_like(ea), where=eb > ea), 0, 1)[:, None]
    moved = np.zeros_like(selected)
    np.add.at(moved, (row, a - 1), selected * (1 - share))
    np.add.at(moved, (row, b - 1), selected * share)
    result[adjusted] = moved
    return result


def predict_fusion(
    model: dict[str, Any],
    model_probs: dict[str, np.ndarray],
    cv_features: list[dict[str, Any] | None] | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Return continuous grades and N x 10 probabilities using a loaded fusion_model.json.

    Supply each model's class probabilities at the same calibration as its NPZ export.
    The CV list is aligned with the probability rows. Pass complete v7 records including
    feature_validity, or legacy flat mappings. Use None for an unavailable record.
    """
    names = model["model_names"]
    n = len(np.atleast_2d(model_probs[names[0]]))
    stacked = np.stack([_normalize_probs(np.atleast_2d(model_probs[name]), n) for name in names])
    probs = _blend(stacked, model["vision"])
    if model.get("requires_feature_validity") and model["use_cv_fusion"]:
        if cv_features is None or any(row is None or "feature_validity" not in row for row in cv_features):
            raise ValueError("This model requires a feature validity mask")
        for row in cv_features:
            if not set(model["cv_feature_names"]).issubset(_feature_values(row)):
                raise ValueError("Missing required CV feature")
    if not model["use_cv_fusion"] or cv_features is None:
        return expected_grades(probs), probs
    if len(cv_features) != n:
        raise ValueError("CV features must be aligned with the model probability rows")
    feature_names = tuple(model["cv_feature_names"])
    cv = _cv_data(cv_features, feature_names)
    pred = _residual_prediction(probs, cv, feature_names, model["residual"])
    return pred, _shift_distribution(probs, pred)


def _fold_indices(n: int, folds: int, seed: int) -> list[tuple[np.ndarray, np.ndarray]]:
    order = np.random.default_rng(seed).permutation(n)
    return [
        (np.setdiff1d(order, holdout, assume_unique=True), holdout)
        for holdout in np.array_split(order, min(n, folds))
    ]


def _choose_alpha(predictions: np.ndarray, y: np.ndarray) -> float:
    errors = np.abs(predictions - y).mean(axis=1)
    # Prefer the stronger penalty in a statistical tie.
    index = np.flatnonzero(errors <= errors.min() + 1e-9)[-1]
    return ALPHAS[index]


def _inner_oof(
    probs: np.ndarray, cv: CVData, y: np.ndarray, names: tuple[str, ...], folds: int, seed: int,
) -> tuple[np.ndarray, float]:
    """Generate meta-training probabilities and choose a penalty from held-out training predictions."""
    oof = np.empty((len(y), 10))
    candidates = np.empty((len(ALPHAS), len(y)))
    for train, holdout in _fold_indices(len(y), folds, seed):
        vision = _fit_vision(probs[:, train], y[train])
        oof[holdout] = _blend(probs[:, holdout], vision)
        fit_cv = CVData(cv.values[train], cv.present[train])
        score_cv = CVData(cv.values[holdout], cv.present[holdout])
        residuals = _fit_residuals(_blend(probs[:, train], vision), fit_cv, y[train], names, ALPHAS)
        for i, alpha in enumerate(ALPHAS):
            candidates[i, holdout] = _residual_prediction(oof[holdout], score_cv, names, residuals[alpha])
    return oof, _choose_alpha(candidates, y)


def _fit_with_oof(
    probs: np.ndarray, cv: CVData, y: np.ndarray, names: tuple[str, ...], folds: int, seed: int,
) -> tuple[dict, dict, np.ndarray, np.ndarray]:
    if len(y) < 2:
        raise ValueError("at least two validation cards are required for out-of-fold evaluation")
    oof = np.empty((len(y), 10))
    fused = np.empty(len(y))
    candidate_preds = np.empty((len(ALPHAS), len(y)))
    fold_alphas = []
    for k, (train, holdout) in enumerate(_fold_indices(len(y), folds, seed)):
        vision = _fit_vision(probs[:, train], y[train])
        base = oof[holdout] = _blend(probs[:, holdout], vision)
        fit_cv = CVData(cv.values[train], cv.present[train])
        score_cv = CVData(cv.values[holdout], cv.present[holdout])
        if len(train) < 3 or fit_cv.present.sum() < 2:
            fused[holdout] = candidate_preds[:, holdout] = expected_grades(base)
            fold_alphas.append(None)
            continue
        meta_probs, alpha = _inner_oof(probs[:, train], fit_cv, y[train], names, folds, seed + k + 1)
        residuals = _fit_residuals(meta_probs, fit_cv, y[train], names, ALPHAS)
        for i, candidate in enumerate(ALPHAS):
            candidate_preds[i, holdout] = _residual_prediction(base, score_cv, names, residuals[candidate])
        fused[holdout] = candidate_preds[ALPHAS.index(alpha), holdout]
        fold_alphas.append(alpha)

    alpha = _choose_alpha(candidate_preds, y)
    baseline_mae = float(np.abs(expected_grades(oof) - y).mean())
    fused_mae = float(np.abs(fused - y).mean())
    residual = _fit_residuals(oof, cv, y, names, (alpha,))[alpha] if any(a is not None for a in fold_alphas) else None
    model = {
        "vision": _fit_vision(probs, y), "residual": residual, "cv_feature_names": list(names),
        "use_cv_fusion": residual is not None and fused_mae < baseline_mae - 1e-9,
    }
    comparison = {
        "folds": min(len(y), folds), "fold_alphas": fold_alphas, "selected_alpha": alpha if residual else None,
        "vision_only_mae_cont": baseline_mae, "vision_plus_cv_mae_cont": fused_mae,
    }
    return model, comparison, oof, fused


def _mae_slices(absolute: np.ndarray, labels: np.ndarray, keys: list) -> dict:
    return {
        str(key): {"n": int((mask := labels == key).sum()), "mae": float(absolute[mask].mean()) if mask.any() else None}
        for key in keys
    }


def _metrics(y: np.ndarray, sources: np.ndarray, predicted: np.ndarray, probs: np.ndarray) -> dict[str, Any]:
    error = predicted - y
    absolute = np.abs(error)
    integer_error = np.abs(np.rint(predicted) - y)
    buckets = np.column_stack((probs[:, :6].sum(axis=1), probs[:, 6:]))
    labels = np.maximum(y, 6).astype(int) - 6
    target = np.eye(5)[labels]
    conf, correct = buckets.max(axis=1), buckets.argmax(axis=1) == labels
    bin_ids = np.minimum((conf * 10).astype(int), 9)
    ece = sum(
        float(mask.mean() * abs(conf[mask].mean() - correct[mask].mean()))
        for i in range(10) if (mask := bin_ids == i).any()
    )
    exact = float((integer_error == 0).mean())
    within1 = float((integer_error <= 1).mean())
    return {
        "n": len(y), "mae_cont": float(absolute.mean()), "mae_int": float(integer_error.mean()),
        "rmse_cont": float(np.sqrt((error ** 2).mean())),
        "exact_pct": 100 * exact, "within1_pct": 100 * within1,
        "ece_psa6_10": ece, "brier_psa6_10": float(((buckets - target) ** 2).sum(axis=1).mean()),
        "psa_8_9_10_mae": _mae_slices(absolute, y.astype(int), [8, 9, 10]),
        "per_source_mae": _mae_slices(absolute, sources, np.unique(sources).tolist()),
    }


def _compare(
    y: np.ndarray, sources: np.ndarray, baseline: np.ndarray, fused: np.ndarray,
) -> dict[str, Any]:
    return {
        "vision_only": _metrics(y, sources, expected_grades(baseline), baseline),
        "vision_plus_cv": _metrics(y, sources, fused, _shift_distribution(baseline, fused)),
    }


def _loso(
    val: Predictions, test: Predictions, val_cv: CVData, test_cv: CVData, names: tuple[str, ...],
    folds: int, seed: int,
) -> dict[str, Any]:
    results = {}
    for source in np.unique(test.sources):
        train, holdout = val.sources != source, test.sources == source
        if train.sum() < 2:
            results[str(source)] = {
                "validation_n": int(train.sum()), "test_n": int(holdout.sum()),
                "status": "insufficient_validation_from_other_sources",
            }
            continue
        fit_cv = CVData(val_cv.values[train], val_cv.present[train])
        model, _, _, _ = _fit_with_oof(val.probs[:, train], fit_cv, val.grades[train], names, folds, seed)
        baseline = _blend(test.probs[:, holdout], model["vision"])
        score_cv = CVData(test_cv.values[holdout], test_cv.present[holdout])
        fused = _residual_prediction(baseline, score_cv, names, model["residual"])
        results[str(source)] = {
            "validation_n": int(train.sum()), "test_n": int(holdout.sum()), "use_cv_fusion": model["use_cv_fusion"],
            **_compare(test.grades[holdout], test.sources[holdout], baseline, fused),
        }
    return results


def _audit(
    split: Predictions, predicted: np.ndarray, features: dict[str, dict],
) -> list[dict[str, Any]]:
    errors = np.abs(predicted - split.grades)
    order = np.lexsort((split.ids, -errors))[:100]
    results = []
    for i in order:
        card_features = features.get(split.ids[i], {})
        results.append({
            "id": str(split.ids[i]), "source": str(split.sources[i]), "sport": str(split.sports[i]),
            "true_grade": int(split.grades[i]), "pred_grade": float(predicted[i]), "abs_error": float(errors[i]),
            **{
                name: float(card_features[name]) if card_features.get(name) is not None else None
                for name in ("blur_laplacian_var", "front_max_offcenter", "front_centering_conf")
            },
        })
    return results


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    """Publish only complete JSON artifacts so an interrupted run can be retried."""
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, allow_nan=False)
            handle.write("\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def train_fusion(
    specs: list[str], cv_features: Path | None, output_dir: Path, *, folds: int = 5, seed: int = 42,
) -> dict[str, Any]:
    if not specs or folds < 2:
        raise ValueError("provide one or more models and at least two folds")
    models, val_paths, test_paths = [], [], []
    for spec in specs:
        parts = spec.split(":", 2)
        if len(parts) != 3 or not all(parts) or parts[0] in models:
            raise ValueError(f"expected a unique name:val_npz:test_npz specification, got {spec!r}")
        name, val_path, test_path = parts
        models.append(name)
        val_paths.append(Path(val_path))
        test_paths.append(Path(test_path))
    val, test = _load_split(val_paths), _load_split(test_paths)
    overlap = set(val.ids).intersection(test.ids)
    if overlap:
        raise ValueError(f"Validation and test must be disjoint. Shared ID: {min(overlap)}")
    features = _load_features(cv_features)
    names = tuple(CV_DEFAULTS)
    val_cv = _cv_data([features.get(key) for key in val.ids], names)
    test_cv = _cv_data([features.get(key) for key in test.ids], names)
    model, oof, val_base, val_fused = _fit_with_oof(val.probs, val_cv, val.grades, names, folds, seed)
    model.update(schema_version=1, model_names=models, probability_method="temperature_scaled_class_probability_pool")

    test_base = _blend(test.probs, model["vision"])
    test_fused = _residual_prediction(test_base, test_cv, names, model["residual"])
    test_metrics = _compare(test.grades, test.sources, test_base, test_fused)
    selected = "vision_plus_cv" if model["use_cv_fusion"] else "vision_only"
    report = {
        "model_names": models, "vision": model["vision"], "use_cv_fusion": model["use_cv_fusion"],
        "selected_variant": selected, "cv_features_provided": cv_features is not None,
        "cv_coverage": {"val": int(val_cv.present.sum()), "test": int(test_cv.present.sum())},
        "validation_oof": {**oof, **_compare(val.grades, val.sources, val_base, val_fused)},
        "test": test_metrics, "loso": _loso(val, test, val_cv, test_cv, names, folds, seed),
    }
    audit = {
        "selected_variant": selected,
        "val": _audit(val, val_fused if model["use_cv_fusion"] else expected_grades(val_base), features),
        "test": _audit(test, test_fused if model["use_cv_fusion"] else expected_grades(test_base), features),
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    for filename, payload in (
        ("fusion_model.json", model), ("fusion_report.json", report), ("error_audit.json", audit),
    ):
        _write_json(output_dir / filename, payload)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model_preds", required=True, action="extend", nargs="+", metavar="NAME:VAL_NPZ:TEST_NPZ")
    parser.add_argument("--cv_features", type=Path)
    parser.add_argument("--output_dir", required=True, type=Path)
    parser.add_argument("--folds", type=int, default=5)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    report = train_fusion(args.model_preds, args.cv_features, args.output_dir, folds=args.folds, seed=args.seed)
    for variant, metrics in report["test"].items():
        print(f"{variant} test MAE: {metrics['mae_cont']:.4f}")
    print(f"Selected {report['selected_variant']}. Reports saved to {args.output_dir}")


if __name__ == "__main__":
    main()
