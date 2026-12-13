#!/usr/bin/env python3
"""Benchmark any trained ordinal PSA grader checkpoint and export standardized predictions.

Two modes:

1. Evaluate a checkpoint (needs torch + transformers)::

       python scripts/eval_vision_and_vlm.py --checkpoint runs/convnext_v3/best_convnext_ordinal.pt \\
           --dataset_dir ~/card-grading/datasets/v2 --split test --out_dir evals/convnext_v3 --tta

   Auto-detects a ``MultiViewPsaOrdinalGrader`` from ``train_convnext_ordinal_grader.py`` (``convnext_v1``,
   ``v2``, ``v3``) or a ``MultiViewOrdinalGrader`` from ``train_multiview_ordinal_grader.py`` (``dinov2_v4``
   and later), runs the six views (front, back, tl, tr, bl, br) through it, and writes:

   * ``preds_<split>.npz`` -- ``ids``, ``grades``, ``sources``, ``sports``, ``logits`` (raw, pre-temperature),
     ``probs`` (P(PSA 1..10) at the checkpoint temperature), ``pred_cont`` (expected grade), ``embeddings``
     (the fused vector the head sees; shape (N, 0) when the model exposes none), ``temperature`` -- the
     input ``scripts/train_ensemble_fusion.py`` reads.
   * ``eval_report.json`` + ``eval_report.md`` -- ``mae_cont``, ``mae_int``, ``rmse_cont``, ``exact_acc``,
     ``within1_acc``, ``ece`` (10 equal-width confidence bins), ``brier_psa6_10``, ``per_grade_mae``
     (PSA 1-10), ``psa_8_9_10_mae``, a 10x10 ``confusion_matrix`` (rows true, columns predicted),
     ``per_source_mae`` and ``per_sport_mae``.

   ``--tta`` averages the cumulative logits over the plain views, a horizontal flip (front and back flipped,
   corner loupes flipped and swapped tl<->tr, bl<->br), and two mild brightness shifts.

2. Compare reports (pure Python, no torch)::

       python scripts/eval_vision_and_vlm.py --compare_reports evals/v1/eval_report.json \\
           evals/v2/eval_report.json evals/dinov2_v4/eval_report.json --out evals/compare

   Accepts ``eval_report.json`` files and the trainers' ``metrics.json`` / ``training_summary.json``
   (their ``final_test`` block). Writes ``<out>.json`` and ``<out>.md`` with every metric side by side,
   the best model per row, and the change against the first report.
"""

from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import math
import sys
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
GRADES = tuple(range(1, 11))
ECE_BINS = 10
ARCH_CONVNEXT = "convnext_ordinal"
ARCH_MULTIVIEW = "multiview_ordinal"

# Metric name -> True when higher is better.
CORE_METRICS: dict[str, bool] = {
    "mae_cont": False,
    "mae_int": False,
    "rmse_cont": False,
    "exact_acc": True,
    "within1_acc": True,
    "ece": False,
    "brier_psa6_10": False,
    "psa_8_9_10_mae": False,
}
TTA_BRIGHTNESS = (0.95, 1.05)
# Horizontal flip maps corner slots (tl, tr, bl, br) -> (tr, tl, br, bl).
HFLIP_CORNER_ORDER = (1, 0, 3, 2)


# =========================================================================================================
# Pure-Python probability + metric math (mirrors train_convnext_ordinal_grader.py)
# =========================================================================================================


def _sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    e = math.exp(x)
    return e / (1.0 + e)


def cumulative_logits_to_probs(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """9 cumulative logits P(grade >= k), k=2..10 -> 10-class probs, exactly like ``logits_to_grade_probs``."""
    t = max(float(temperature), 1e-4)
    cum = [_sigmoid(float(v) / t) for v in logits]
    mono: list[float] = []
    running = math.inf
    for c in cum:
        running = min(running, c)
        mono.append(running)
    padded = [1.0, *mono, 0.0]
    probs = [max(0.0, padded[i] - padded[i + 1]) for i in range(len(padded) - 1)]
    total = max(sum(probs), 1e-8)
    return [p / total for p in probs]


def class_logits_to_probs(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    t = max(float(temperature), 1e-4)
    scaled = [float(v) / t for v in logits]
    m = max(scaled)
    exps = [math.exp(v - m) for v in scaled]
    total = sum(exps)
    return [e / total for e in exps]


def logits_to_probs(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """9 outputs are cumulative ordinal logits; 10 outputs are per-grade class logits."""
    if len(logits) == 9:
        return cumulative_logits_to_probs(logits, temperature)
    if len(logits) == 10:
        return class_logits_to_probs(logits, temperature)
    raise ValueError(f"expected 9 cumulative or 10 class logits, got {len(logits)}")


def expected_grade(probs: Sequence[float]) -> float:
    return float(sum(p * g for p, g in zip(probs, GRADES, strict=True)))


def round_grade(x: float) -> int:
    """Round-half-even and clamp to 1..10, matching ``expected.round().clamp(1, 10)`` in torch."""
    return int(min(10, max(1, round(x))))


def _mean(xs: Sequence[float]) -> float:
    return float(sum(xs) / len(xs)) if xs else float("nan")


def _mae_block(errs: Sequence[float]) -> dict[str, Any]:
    return {"n": len(errs), "mae": round(_mean(errs), 3) if errs else None}


def expected_calibration_error(
    probs: Sequence[Sequence[float]],
    grades: Sequence[int],
    n_bins: int = ECE_BINS,
) -> tuple[float, list[dict[str, Any]]]:
    """Top-label ECE over ``n_bins`` equal-width confidence bins (confidence = max class prob)."""
    bins: list[list[tuple[float, bool]]] = [[] for _ in range(n_bins)]
    for row, g in zip(probs, grades, strict=True):
        conf = max(row)
        pred = int(max(range(len(row)), key=lambda i: row[i])) + 1
        idx = min(n_bins - 1, int(conf * n_bins))
        bins[idx].append((conf, pred == int(g)))
    n = sum(len(b) for b in bins)
    ece = 0.0
    detail: list[dict[str, Any]] = []
    for i, b in enumerate(bins):
        lo, hi = i / n_bins, (i + 1) / n_bins
        if not b:
            detail.append({"bin": [round(lo, 2), round(hi, 2)], "n": 0, "confidence": None, "accuracy": None})
            continue
        conf_b = _mean([c for c, _ in b])
        acc_b = _mean([1.0 if ok else 0.0 for _, ok in b])
        ece += len(b) / max(n, 1) * abs(acc_b - conf_b)
        detail.append(
            {
                "bin": [round(lo, 2), round(hi, 2)],
                "n": len(b),
                "confidence": round(conf_b, 4),
                "accuracy": round(acc_b, 4),
            }
        )
    return float(ece), detail


def brier_psa6_10(probs: Sequence[Sequence[float]], grades: Sequence[int]) -> float:
    """Bucketed Brier score over {<=6, 7, 8, 9, 10}, the same buckets the ConvNeXt trainer reports."""
    total = 0.0
    for row, g in zip(probs, grades, strict=True):
        p = [sum(row[:6]), row[6], row[7], row[8], row[9]]
        y = max(int(g), 6) - 6
        total += sum((p[i] - (1.0 if i == y else 0.0)) ** 2 for i in range(5))
    return total / max(len(grades), 1)


def confusion_matrix(grades: Sequence[int], preds: Sequence[int]) -> list[list[int]]:
    """10x10 counts, ``m[true - 1][pred - 1]``."""
    m = [[0] * 10 for _ in GRADES]
    for t, p in zip(grades, preds, strict=True):
        m[int(t) - 1][int(p) - 1] += 1
    return m


def group_mae(keys: Sequence[str], errs: Sequence[float]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[float]] = defaultdict(list)
    for k, e in zip(keys, errs, strict=True):
        if k:
            groups[k].append(e)
    return {k: _mae_block(v) for k, v in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))}


def compute_report(
    grades: Sequence[int],
    probs: Sequence[Sequence[float]],
    *,
    pred_cont: Sequence[float] | None = None,
    sources: Sequence[str] | None = None,
    sports: Sequence[str] | None = None,
    tag: str = "eval",
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Every benchmark number for one model on one split."""
    n = len(grades)
    if n == 0:
        raise ValueError("no predictions to score")
    grades = [int(g) for g in grades]
    probs = [list(map(float, row)) for row in probs]
    cont = [float(x) for x in pred_cont] if pred_cont is not None else [expected_grade(p) for p in probs]
    pred_int = [round_grade(x) for x in cont]
    err_cont = [abs(c - g) for c, g in zip(cont, grades, strict=True)]
    err_int = [abs(p - g) for p, g in zip(pred_int, grades, strict=True)]
    ece, ece_bins = expected_calibration_error(probs, grades)

    by_grade: dict[int, list[float]] = defaultdict(list)
    for g, e in zip(grades, err_cont, strict=True):
        by_grade[g].append(e)
    top = [e for g, e in zip(grades, err_cont, strict=True) if g >= 8]

    report: dict[str, Any] = {
        "tag": tag,
        "n": n,
        "mae_cont": round(_mean(err_cont), 4),
        "mae_int": round(_mean(err_int), 4),
        "rmse_cont": round(math.sqrt(_mean([e * e for e in err_cont])), 4),
        "exact_acc": round(_mean([1.0 if e == 0 else 0.0 for e in err_int]), 4),
        "within1_acc": round(_mean([1.0 if e <= 1 else 0.0 for e in err_int]), 4),
        "ece": round(ece, 4),
        "brier_psa6_10": round(brier_psa6_10(probs, grades), 4),
        "psa_8_9_10_mae": round(_mean(top), 4) if top else None,
        "psa_8_9_10_n": len(top),
        "per_grade_mae": {str(g): _mae_block(by_grade.get(g, [])) for g in GRADES},
        "confusion_matrix": confusion_matrix(grades, pred_int),
        "per_source_mae": group_mae(list(sources or [""] * n), err_cont),
        "per_sport_mae": group_mae(list(sports or [""] * n), err_cont),
        "ece_bins": ece_bins,
    }
    if meta:
        report["meta"] = meta
    return report


def _fmt(v: Any, digits: int = 4) -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


def report_to_markdown(report: dict[str, Any]) -> str:
    name = (report.get("meta") or {}).get("name") or report.get("tag", "eval")
    lines = [f"# Eval report: {name}", "", "| metric | value |", "|---|---|"]
    for key in ("n", *CORE_METRICS):
        lines.append(f"| {key} | {_fmt(report.get(key))} |")
    lines += ["", "## Per-grade MAE", "", "| PSA | n | MAE |", "|---|---|---|"]
    for g, blk in (report.get("per_grade_mae") or {}).items():
        lines.append(f"| {g} | {blk.get('n', 0)} | {_fmt(blk.get('mae'), 3)} |")
    cm = report.get("confusion_matrix")
    if cm:
        lines += ["", "## Confusion matrix (rows true, columns predicted)", ""]
        lines.append("| true \\ pred | " + " | ".join(str(g) for g in GRADES) + " |")
        lines.append("|---" * 11 + "|")
        for g, row in zip(GRADES, cm, strict=True):
            lines.append(f"| {g} | " + " | ".join(str(c) for c in row) + " |")
    for section, title in (("per_source_mae", "Per-source MAE"), ("per_sport_mae", "Per-sport MAE")):
        blocks = report.get(section) or {}
        if blocks:
            lines += ["", f"## {title}", "", "| group | n | MAE |", "|---|---|---|"]
            for k, blk in blocks.items():
                lines.append(f"| {k} | {blk.get('n', 0)} | {_fmt(blk.get('mae'), 3)} |")
    return "\n".join(lines) + "\n"


# =========================================================================================================
# Report comparison (pure Python)
# =========================================================================================================


def load_report(path: Path) -> dict[str, Any]:
    """Read an eval_report.json, or a trainer metrics.json / training_summary.json (its final_test)."""
    data = json.loads(Path(path).read_text())
    if "mae_cont" not in data and isinstance(data.get("final_test"), dict):
        data = {**data["final_test"], "meta": {"from": "final_test"}}
    if "mae_cont" not in data and "mae" in data:  # VLM LoRA evaluate_split() reports integer MAE as "mae"
        data = {**data, "mae_int": data["mae"]}
    return data


def default_name(path: Path, report: dict[str, Any]) -> str:
    meta_name = (report.get("meta") or {}).get("name")
    if meta_name:
        return str(meta_name)
    p = Path(path)
    if p.stem in ("eval_report", "metrics", "training_summary"):
        return p.parent.name or p.stem
    return p.stem


def _metric_value(report: dict[str, Any], metric: str) -> float | None:
    if metric.startswith("per_grade_mae/"):
        blk = (report.get("per_grade_mae") or {}).get(metric.split("/", 1)[1]) or {}
        return blk.get("mae")
    for section in ("per_source_mae", "per_sport_mae"):
        if metric.startswith(section + "/"):
            blk = (report.get(section) or {}).get(metric.split("/", 1)[1]) or {}
            return blk.get("mae")
    v = report.get(metric)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def compare_reports(reports: Sequence[dict[str, Any]], names: Sequence[str]) -> dict[str, Any]:
    """Side-by-side table of every metric, the best model per row, and deltas against ``names[0]``."""
    if len(reports) != len(names):
        raise ValueError("one name per report")
    if len(set(names)) != len(names):
        raise ValueError(f"duplicate model names: {list(names)}")
    rows: dict[str, bool] = dict(CORE_METRICS)
    for g in GRADES:
        rows[f"per_grade_mae/{g}"] = False
    for section in ("per_source_mae", "per_sport_mae"):
        keys = sorted({k for r in reports for k in (r.get(section) or {})})
        for k in keys:
            rows[f"{section}/{k}"] = False

    table: dict[str, dict[str, float | None]] = {}
    best: dict[str, str | None] = {}
    delta: dict[str, dict[str, float | None]] = {}
    for metric, higher_better in rows.items():
        vals = {n: _metric_value(r, metric) for n, r in zip(names, reports, strict=True)}
        if all(v is None for v in vals.values()):
            continue
        table[metric] = vals
        present = {n: v for n, v in vals.items() if v is not None}
        best[metric] = (max if higher_better else min)(present, key=lambda n: present[n]) if present else None
        base = vals[names[0]]
        delta[metric] = {
            n: (round(v - base, 4) if v is not None and base is not None else None) for n, v in vals.items()
        }
    return {
        "models": list(names),
        "baseline": names[0],
        "n": {n: r.get("n") for n, r in zip(names, reports, strict=True)},
        "higher_is_better": {m: rows[m] for m in table},
        "metrics": table,
        "best": best,
        "delta_vs_baseline": delta,
    }


def comparison_to_markdown(cmp: dict[str, Any]) -> str:
    names = cmp["models"]
    lines = [
        "# Grader comparison",
        "",
        f"Baseline for deltas: **{cmp['baseline']}**. Best value per row in bold.",
        "",
        "| metric | " + " | ".join(names) + " |",
        "|---" * (len(names) + 1) + "|",
        "| n | " + " | ".join(_fmt(cmp["n"].get(n)) for n in names) + " |",
    ]
    for metric, vals in cmp["metrics"].items():
        cells = []
        for n in names:
            v = vals.get(n)
            txt = _fmt(v)
            if v is not None and n != cmp["baseline"]:
                d = cmp["delta_vs_baseline"][metric].get(n)
                if d is not None:
                    txt += f" ({d:+.4f})"
            if cmp["best"].get(metric) == n:
                txt = f"**{txt}**"
            cells.append(txt)
        lines.append(f"| {metric} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def run_compare(paths: Sequence[Path], names: Sequence[str] | None, out: Path) -> dict[str, Any]:
    reports = [load_report(p) for p in paths]
    labels = list(names) if names else [default_name(p, r) for p, r in zip(paths, reports, strict=True)]
    cmp = compare_reports(reports, labels)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix(".json").write_text(json.dumps(cmp, indent=2))
    out.with_suffix(".md").write_text(comparison_to_markdown(cmp))
    return cmp


# =========================================================================================================
# Checkpoint detection (pure Python on the loaded dict)
# =========================================================================================================


def _top_level_modules(state_dict_keys: Sequence[str]) -> set[str]:
    out: set[str] = set()
    for k in state_dict_keys:
        k = k[len("module.") :] if k.startswith("module.") else k
        out.add(k.split(".", 1)[0])
    return out


def detect_arch(ckpt: dict[str, Any]) -> str:
    """``convnext_ordinal`` for train_convnext_ordinal_grader.py checkpoints, else ``multiview_ordinal``.

    An explicit ``arch`` / ``model_type`` / ``model_class`` / ``architecture`` field wins. Otherwise a
    ConvNeXt backbone with exactly the ``backbone`` + ``corner_attn`` + ``head`` modules is the ConvNeXt
    trainer's ``MultiViewPsaOrdinalGrader``; anything else (DINOv2, extra fusion modules) is the
    multiview trainer's ``MultiViewOrdinalGrader``.
    """
    for field in ("arch", "model_type", "model_class", "architecture"):
        val = str(ckpt.get(field) or "").lower()
        if not val:
            continue
        if "multiview_ordinal" in val or "multiviewordinal" in val or "dinov2" in val:
            return ARCH_MULTIVIEW
        if "convnext" in val or "multiviewpsaordinal" in val:
            return ARCH_CONVNEXT
    keys = list((ckpt.get("state_dict") or {}).keys())
    modules = _top_level_modules(keys)
    backbone = str(ckpt.get("backbone") or "").lower()
    convnext_backbone = "convnext" in backbone or any(".encoder.stages." in k and "dwconv" in k for k in keys)
    if convnext_backbone and modules == {"backbone", "corner_attn", "head"}:
        return ARCH_CONVNEXT
    return ARCH_MULTIVIEW


def constructor_kwargs(fn: Any, ckpt: dict[str, Any]) -> dict[str, Any]:
    """Fill a model constructor's parameters from the checkpoint (and its args/config blocks)."""
    pools: list[dict[str, Any]] = []
    for key in ("model_kwargs", "model_config", "config", "args"):
        blk = ckpt.get(key)
        if isinstance(blk, dict):
            pools.append(blk)
    pools.append(ckpt)
    aliases = {
        "backbone_name": ("backbone_name", "backbone"),
        "backbone": ("backbone", "backbone_name"),
    }
    kwargs: dict[str, Any] = {}
    for name, param in inspect.signature(fn).parameters.items():
        if name == "self" or param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        for alias in aliases.get(name, (name,)):
            found = next((p[alias] for p in pools if alias in p and p[alias] is not None), None)
            if found is not None:
                kwargs[name] = found
                break
        else:
            if param.default is inspect.Parameter.empty:
                raise ValueError(f"checkpoint does not say how to build the model: missing '{name}'")
    return kwargs


# =========================================================================================================
# Torch inference
# =========================================================================================================


def load_script_module(name: str) -> Any:
    path = SCRIPTS_DIR / f"{name}.py"
    if not path.exists():
        raise FileNotFoundError(f"{path} not found")
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def build_model(ckpt: dict[str, Any], arch: str) -> tuple[Any, Any]:
    """Return ``(model, module)`` with the checkpoint weights loaded strictly."""
    convnext_mod = load_script_module("train_convnext_ordinal_grader")
    if arch == ARCH_CONVNEXT:
        mod = convnext_mod
        model = mod.MultiViewPsaOrdinalGrader(ckpt["backbone"])
    else:
        mod = load_script_module("train_multiview_ordinal_grader")
        if hasattr(mod, "build_model_from_checkpoint"):
            model = mod.build_model_from_checkpoint(ckpt)
        else:
            cls = mod.MultiViewOrdinalGrader
            model = cls(**constructor_kwargs(cls.__init__, ckpt))
    state = convnext_mod.strip_module_prefix(ckpt["state_dict"])
    model.load_state_dict(state, strict=True)
    return model, mod


def hflip_views(front: Any, back: Any, corners: Any) -> tuple[Any, Any, Any]:
    """Mirror the card: flip front/back/each corner on width and swap tl<->tr, bl<->br."""
    import torch

    order = torch.tensor(HFLIP_CORNER_ORDER, device=corners.device)
    return front.flip(-1), back.flip(-1), corners.index_select(1, order).flip(-1)


def brighten(x: Any, factor: float, mean: Sequence[float], std: Sequence[float]) -> Any:
    """PIL-style brightness on a normalized tensor (..., 3, H, W): scale pixel values, clamp to [0, 1]."""
    import torch

    shape = [1] * (x.dim() - 3) + [3, 1, 1]
    m = torch.tensor(mean, dtype=x.dtype, device=x.device).view(shape)
    s = torch.tensor(std, dtype=x.dtype, device=x.device).view(shape)
    return (((x * s + m) * factor).clamp(0.0, 1.0) - m) / s


def tta_views(front: Any, back: Any, corners: Any, mean: Sequence[float], std: Sequence[float]) -> list[tuple]:
    views = [(front, back, corners), hflip_views(front, back, corners)]
    for f in TTA_BRIGHTNESS:
        views.append((brighten(front, f, mean, std), brighten(back, f, mean, std), brighten(corners, f, mean, std)))
    return views


def split_output(out: Any) -> tuple[Any, Any | None]:
    """Accept a logits tensor, a (logits, embeddings, ...) tuple, or a dict with logits/embeddings."""
    if isinstance(out, dict):
        logits = out.get("logits", out.get("cum_logits"))
        emb = out.get("embeddings", out.get("embedding", out.get("fused")))
        if logits is None:
            raise ValueError(f"model output dict has no 'logits': {sorted(out)}")
        return logits, emb
    if isinstance(out, (tuple, list)):
        return out[0], (out[1] if len(out) > 1 else None)
    return out, None


def run_inference(
    model: Any,
    loader: Any,
    device: Any,
    *,
    tta: bool,
    mean: Sequence[float],
    std: Sequence[float],
) -> dict[str, Any]:
    import torch

    captured: dict[str, Any] = {}
    hook = None
    head = getattr(model, "head", None)
    if isinstance(head, torch.nn.Module):
        hook = head.register_forward_pre_hook(lambda _m, inp: captured.__setitem__("emb", inp[0].detach()))

    ids: list[str] = []
    grades: list[int] = []
    sources: list[str] = []
    sports: list[str] = []
    logits_all: list[Any] = []
    emb_all: list[Any] = []
    model.eval()
    params = list(inspect.signature(model.forward).parameters.keys())
    stacked_full = bool(params) and params[0] == "full"
    try:
        with torch.no_grad():
            for batch in loader:
                front = batch["front"].to(device, non_blocking=True)
                back = batch["back"].to(device, non_blocking=True)
                corners = batch["corners"].to(device, non_blocking=True)
                views = tta_views(front, back, corners, mean, std) if tta else [(front, back, corners)]
                view_logits = []
                batch_emb = None
                for i, (f, b, c) in enumerate(views):
                    captured.clear()
                    with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=device.type == "cuda"):
                        raw_out = model(torch.stack([f, b], dim=1), c) if stacked_full else model(f, b, c)
                        logits, emb = split_output(raw_out)
                    view_logits.append(logits.float())
                    if i == 0:
                        emb = emb if emb is not None else captured.get("emb")
                        batch_emb = None if emb is None else emb.float().cpu()
                logits_all.append(torch.stack(view_logits).mean(0).cpu())
                if batch_emb is not None:
                    emb_all.append(batch_emb)
                ids.extend(str(x) for x in batch["id"])
                grades.extend(int(g) for g in batch["grade"].tolist())
                sources.extend("" if s is None else str(s) for s in batch.get("source", [""] * len(batch["id"])))
                sports.extend(str(s) for s in batch["sport"])
    finally:
        if hook is not None:
            hook.remove()
    logits_t = torch.cat(logits_all, 0)
    emb_t = torch.cat(emb_all, 0) if emb_all and sum(e.shape[0] for e in emb_all) == len(ids) else None
    return {
        "ids": ids,
        "grades": grades,
        "sources": sources,
        "sports": sports,
        "logits": logits_t.tolist(),
        "embeddings": None if emb_t is None else emb_t.reshape(len(ids), -1).tolist(),
    }


def save_predictions(
    path: Path, preds: dict[str, Any], probs: list[list[float]], cont: list[float], temp: float
) -> None:
    import numpy as np

    n = len(preds["ids"])
    emb = preds.get("embeddings")
    np.savez_compressed(
        path,
        ids=np.asarray(preds["ids"], dtype=str),
        grades=np.asarray(preds["grades"], dtype=np.int64),
        sources=np.asarray(preds["sources"], dtype=str),
        sports=np.asarray(preds["sports"], dtype=str),
        logits=np.asarray(preds["logits"], dtype=np.float32),
        probs=np.asarray(probs, dtype=np.float32),
        pred_cont=np.asarray(cont, dtype=np.float32),
        embeddings=np.asarray(emb, dtype=np.float32) if emb else np.zeros((n, 0), dtype=np.float32),
        temperature=np.float32(temp),
    )


def run_eval(args: argparse.Namespace) -> dict[str, Any]:
    import torch
    from torch.utils.data import DataLoader

    device = torch.device(args.device or ("cuda" if torch.cuda.is_available() else "cpu"))
    ckpt = torch.load(args.checkpoint, map_location="cpu", weights_only=True)
    arch = args.arch or detect_arch(ckpt)
    model, mod = build_model(ckpt, arch)
    model.to(device)

    convnext_mod = sys.modules["train_convnext_ordinal_grader"]
    dataset_cls = getattr(mod, "SixViewPsaDataset", convnext_mod.SixViewPsaDataset)
    # Multiview checkpoints store the view dimensions together. Keep ConvNeXt's top-level keys.
    sizes = ckpt.get("sizes") or {}
    full_hw = tuple(ckpt.get("full_hw") or sizes.get("full") or (512, 384))
    corner_size = int(ckpt.get("corner_size") or (sizes.get("corner") or (256, 256))[0])
    mean = tuple(float(x) for x in ckpt.get("mean") or convnext_mod.IMAGENET_MEAN)
    std = tuple(float(x) for x in ckpt.get("std") or convnext_mod.IMAGENET_STD)
    manifest = args.manifest or args.dataset_dir / f"{args.split}.jsonl"
    ds = dataset_cls(
        args.dataset_dir, manifest, full_hw=full_hw, corner_size=corner_size, mean=mean, std=std, augment=False
    )
    if args.max_samples and args.max_samples < len(ds):
        ds.records = ds.records[: args.max_samples]
    loader = DataLoader(ds, batch_size=args.batch_size, shuffle=False, num_workers=args.workers)

    temp = float(args.temperature if args.temperature is not None else ckpt.get("temperature", 1.0))
    print(f"arch={arch} | n={len(ds)} | split={args.split} | tta={args.tta} | T={temp} | device={device}", flush=True)
    preds = run_inference(model, loader, device, tta=args.tta, mean=mean, std=std)
    probs = [logits_to_probs(row, temp) for row in preds["logits"]]
    cont = [expected_grade(p) for p in probs]

    name = args.name or Path(args.checkpoint).parent.name
    meta = {
        "name": name,
        "checkpoint": str(args.checkpoint),
        "arch": arch,
        "backbone": ckpt.get("backbone"),
        "split": args.split,
        "manifest": str(manifest),
        "tta": bool(args.tta),
        "temperature": temp,
        "ckpt_epoch": ckpt.get("epoch"),
        "ckpt_best_val_mae": ckpt.get("best_val_mae"),
    }
    report = compute_report(
        preds["grades"],
        probs,
        pred_cont=cont,
        sources=preds["sources"],
        sports=preds["sports"],
        tag=args.split,
        meta=meta,
    )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    save_predictions(args.out_dir / f"preds_{args.split}.npz", preds, probs, cont, temp)
    (args.out_dir / "eval_report.json").write_text(json.dumps(report, indent=2))
    (args.out_dir / "eval_report.md").write_text(report_to_markdown(report))
    print(json.dumps({k: report[k] for k in ("n", *CORE_METRICS)}, indent=2), flush=True)
    return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Benchmark ordinal PSA graders and compare their reports")
    p.add_argument("--compare_reports", type=Path, nargs="+", default=None, help="Reports to compare (no torch)")
    p.add_argument("--names", nargs="+", default=None, help="Model names for --compare_reports, in order")
    p.add_argument("--out", type=Path, default=Path("grader_comparison"), help="Comparison output stem")
    p.add_argument("--checkpoint", type=Path, default=None)
    p.add_argument("--dataset_dir", type=Path, default=None)
    p.add_argument("--split", default="test")
    p.add_argument("--manifest", type=Path, default=None, help="Override <dataset_dir>/<split>.jsonl")
    p.add_argument("--out_dir", type=Path, default=None)
    p.add_argument("--name", default=None, help="Model name in the report (default: checkpoint's folder)")
    p.add_argument("--arch", choices=(ARCH_CONVNEXT, ARCH_MULTIVIEW), default=None, help="Skip auto-detection")
    p.add_argument("--tta", action="store_true")
    p.add_argument("--temperature", type=float, default=None, help="Override the checkpoint temperature")
    p.add_argument("--batch_size", type=int, default=8)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--max_samples", type=int, default=0)
    p.add_argument("--device", default=None)
    args = p.parse_args(argv)
    if args.compare_reports is None:
        missing = [f for f in ("checkpoint", "dataset_dir", "out_dir") if getattr(args, f) is None]
        if missing:
            p.error(f"evaluation needs --{', --'.join(missing)} (or use --compare_reports)")
    elif args.names and len(args.names) != len(args.compare_reports):
        p.error("--names needs one name per report")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.compare_reports is not None:
        cmp = run_compare(args.compare_reports, args.names, args.out)
        print(comparison_to_markdown(cmp))
        return 0
    run_eval(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
