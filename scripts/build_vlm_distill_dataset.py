#!/usr/bin/env python3
"""Build Qwen2.5-VL LoRA distillation train/val sets from ``card_vlm_compare.py`` outputs.

Inputs (all JSONL, all optional except at least one VLM source):

* ``vlm_comparisons.jsonl`` -- full VLM comparison records (ref, target, cv_metrics, artifacts, vlm).
* ``lora_defect_rationale.jsonl`` / ``lora_pairwise_compare.jsonl`` -- used only for pairs that are
  missing from ``vlm_comparisons.jsonl`` (``card_vlm_compare.py`` always writes the comparison first).
* ``cv_diffs.jsonl`` / ``cv_diff_summary.jsonl`` -- any JSONL keyed by ``pair_id`` with ``cv_metrics``;
  fills in or overrides the CV metrics a comparison record carries.
* Held-out grader split manifests (``val.jsonl``, ``test.jsonl``) -- every slab ``id``, ``psa_cert`` and
  ``issue_key``/``card_key`` they hold is barred from the distillation set.

Outputs in ``--out-dir``:

* ``distill_train.jsonl`` / ``distill_val.jsonl`` -- one example per line in the chat+images layout
  ``scripts/train_psa_grader_lora.py`` builds in ``build_user_messages``: the user turn alternates a
  ``[label]`` text part with an ``{"type": "image"}`` placeholder for every image, then the prompt; the
  assistant turn is a single JSON string. ``images`` lists the image paths in placeholder order.
* ``distill_stats.json`` -- counts by task, grade distribution, filtered reasons, split verification.

Two tasks:

1. ``defect_explanation`` -- one card -> ``{"psa_grade", "grade_label", "subgrades", "defects",
   "rationale"}``, where the rationale walks corners, edges, surface, centering, then the final grade.
2. ``pairwise_compare`` -- Card A vs Card B of the same card in sha1(pair_id) 50/50 order (the exact rule
   of ``card_vlm_compare.choose_ab_order``) -> which card grades higher, both grades, and the physical
   differences, each CV-grounded line citing the measured number.

The comparison sheets that ``card_cv_diff.py`` renders print both PSA grades in their header, so they are
never used as training images: a grader trained on them learns to read the label.

Pure Python 3.12 standard library.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

# --- Kept identical to scripts/train_psa_grader_lora.py (tests check this against its source) ---------
PSA_TIER_LABELS: dict[int, str] = {
    1: "PR 1",
    2: "GOOD 2",
    3: "VG 3",
    4: "VG-EX 4",
    5: "EX 5",
    6: "EX-MT 6",
    7: "NM 7",
    8: "NM-MT 8",
    9: "MINT 9",
    10: "GEM-MT 10",
}
IMAGE_KEYS = ("front", "back", "tl", "tr", "bl", "br")
IMAGE_LABELS = ("front", "back", "corner_tl", "corner_tr", "corner_bl", "corner_br")

# --- Kept identical to scripts/card_vlm_compare.py -----------------------------------------------------
SUBGRADE_KEYS = ("corners", "edges", "surface", "centering")
DEFECT_KEYS = ("area", "severity", "location", "description")
VLM_COMPARISONS_FILENAME = "vlm_comparisons.jsonl"
LORA_RATIONALE_FILENAME = "lora_defect_rationale.jsonl"
LORA_PAIRWISE_FILENAME = "lora_pairwise_compare.jsonl"

TASK_DEFECT = "defect_explanation"
TASK_PAIRWISE = "pairwise_compare"
PAIR_LABELS = ("card_a", "card_b")

TRAIN_FILENAME = "distill_train.jsonl"
VAL_FILENAME = "distill_val.jsonl"
STATS_FILENAME = "distill_stats.json"

# Images rendered by card_cv_diff.py with "REF PSA x vs TARGET PSA y" burned into the header.
GRADE_BURNED_IMAGE_NAMES = frozenset({"comparison_sheet.png", "corners_sheet.png"})
GRADE_BURNED_ARTIFACT_KEYS = ("sheet_png", "corners_png")

REFERENCE_WORDS_RE = re.compile(r"\b(reference|ref card|ref copy|the ref)\b", re.IGNORECASE)

CORNER_NAMES = {"tl": "top-left", "tr": "top-right", "bl": "bottom-left", "br": "bottom-right"}
EDGE_NAMES = ("top", "bottom", "left", "right")

DEFECT_PROMPT_TEMPLATE = (
    "You are a calibrated PSA sports card grader inspecting this raw card across all sports.\n"
    "Attached images in exact order: {order}.\n"
    "Evaluate centering, corners, edges, and surface strictly by PSA 1-10 standards.\n"
    "Respond ONLY with a single JSON object: "
    '{{"psa_grade": <integer 1-10>, "grade_label": "<PSA tier>", '
    '"subgrades": {{"corners": <1-10>, "edges": <1-10>, "surface": <1-10>, "centering": <1-10>}}, '
    '"defects": [{{"area": "...", "severity": "...", "location": "...", "description": "..."}}], '
    '"rationale": "<corners, edges, surface, centering, then the final grade>"}}'
)

PAIRWISE_PROMPT = (
    "You are a calibrated PSA sports card grader comparing two copies of the exact same sports card.\n"
    "Attached images in exact order: card_a, card_b.\n"
    "Decide which copy merits the higher PSA grade (1-10), estimate both grades, and cite the exact "
    "physical differences in corners, edges, surface, and centering that separate them.\n"
    "Respond ONLY with a single JSON object: "
    '{"higher_card": "A" | "B", "grade_a": <integer 1-10>, "grade_b": <integer 1-10>, '
    '"grade_delta": <integer>, "key_differences": ["..."]}'
)


# =========================================================================================================
# Small helpers
# =========================================================================================================


def iter_jsonl(path: Path) -> Iterator[tuple[int, dict[str, Any] | None]]:
    """Yield ``(line_no, obj)``; ``obj`` is None for a line that is not a JSON object."""
    with path.open("r", encoding="utf-8") as f:
        for line_no, raw in enumerate(f, 1):
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                yield line_no, None
                continue
            yield line_no, obj if isinstance(obj, dict) else None


def as_grade(value: Any) -> int | None:
    """Integer PSA grade 1..10, or None for anything else (bools, half grades, junk)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    if not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    ival = int(round(float(value)))
    if abs(float(value) - ival) > 1e-6 or not 1 <= ival <= 10:
        return None
    return ival


def normalize_cert(raw: Any) -> str:
    if raw is None:
        return ""
    text = re.sub(r"[^0-9A-Za-z]", "", str(raw)).lstrip("0")
    return "" if text.lower() in ("", "none", "null", "nan", "na") else text


def issue_key_of(rec: dict[str, Any]) -> str:
    """The card identity a record belongs to: explicit ``issue_key``, else the ladder ``card_key``."""
    for key in ("issue_key", "card_key"):
        val = rec.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def stable_unit(text: str) -> float:
    """Deterministic value in [0, 1) from sha1(text)."""
    return int(hashlib.sha1(text.encode("utf-8")).hexdigest()[:12], 16) / float(16**12)


def choose_ab_order(pair_id: str) -> bool:
    """Same 50/50 rule as ``card_vlm_compare.choose_ab_order``: True puts the higher card in slot A."""
    digest = hashlib.sha1(pair_id.encode("utf-8")).digest()
    return (digest[0] & 1) == 0


def is_grade_burned_image(path: str, artifacts: dict[str, Any] | None = None) -> bool:
    if Path(path).name.lower() in GRADE_BURNED_IMAGE_NAMES:
        return True
    for key in GRADE_BURNED_ARTIFACT_KEYS:
        val = (artifacts or {}).get(key)
        if val and str(val) == path:
            return True
    return False


def _fmt_score(x: Any) -> str:
    try:
        return f"{float(x):.2f}"
    except (TypeError, ValueError):
        return str(x)


def _fmt_sub(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:g}"


# =========================================================================================================
# Chat+images schema (mirrors train_psa_grader_lora.build_user_messages / target_json_str)
# =========================================================================================================


def build_user_content(labels: Iterable[str], prompt: str) -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = []
    for label in labels:
        content.append({"type": "text", "text": f"[{label}]"})
        content.append({"type": "image"})
    content.append({"type": "text", "text": prompt})
    return content


def build_messages(labels: list[str], prompt: str, response: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"role": "user", "content": build_user_content(labels, prompt)},
        {"role": "assistant", "content": json.dumps(response, ensure_ascii=False)},
    ]


def defect_prompt(labels: list[str]) -> str:
    return DEFECT_PROMPT_TEMPLATE.format(order=", ".join(labels))


def validate_example_schema(ex: dict[str, Any]) -> list[str]:
    """Return a list of schema problems (empty when the example matches the trainer's layout)."""
    problems: list[str] = []
    msgs = ex.get("messages")
    if not isinstance(msgs, list) or len(msgs) != 2:
        return ["messages must be [user, assistant]"]
    user, assistant = msgs
    if user.get("role") != "user" or assistant.get("role") != "assistant":
        problems.append("roles must be user then assistant")
    content = user.get("content")
    if not isinstance(content, list) or not content:
        return problems + ["user content must be a non-empty list"]
    n_img = sum(1 for part in content if part.get("type") == "image")
    if n_img != len(ex.get("images") or []):
        problems.append(f"{n_img} image placeholders but {len(ex.get('images') or [])} image paths")
    labels = ex.get("image_labels") or []
    expected = build_user_content(labels, content[-1].get("text", ""))
    if content != expected:
        problems.append("user content does not alternate [label] text and image placeholders")
    if not isinstance(assistant.get("content"), str):
        problems.append("assistant content must be a JSON string")
    else:
        try:
            body = json.loads(assistant["content"])
        except json.JSONDecodeError:
            problems.append("assistant content is not valid JSON")
        else:
            if ex.get("task") == TASK_DEFECT:
                g = as_grade(body.get("psa_grade"))
                if g is None or body.get("grade_label") != PSA_TIER_LABELS[g]:
                    problems.append("psa_grade/grade_label mismatch")
    return problems


# =========================================================================================================
# VLM response validation (stdlib copy of card_vlm_compare.validate_vlm_response's rules)
# =========================================================================================================


def validate_vlm_result(vlm: Any) -> tuple[dict[str, Any] | None, str]:
    """Return ``(clean_result, "")`` or ``(None, reason)``."""
    if not isinstance(vlm, dict):
        return None, "malformed_vlm_json"
    for key in ("target_grade", "ref_grade", "subgrades_est", "defects_vs_ref", "single_card_summary"):
        if key not in vlm:
            return None, "malformed_vlm_json"
    tg, rg = as_grade(vlm["target_grade"]), as_grade(vlm["ref_grade"])
    if tg is None or rg is None:
        return None, "malformed_vlm_json"
    subs_raw = vlm["subgrades_est"]
    if not isinstance(subs_raw, dict):
        return None, "malformed_vlm_json"
    subs: dict[str, float] = {}
    for key in SUBGRADE_KEYS:
        val = subs_raw.get(key)
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            return None, "malformed_vlm_json"
        if not 1.0 <= float(val) <= 10.0:
            return None, "malformed_vlm_json"
        subs[key] = round(float(val), 2)
    defects_raw = vlm["defects_vs_ref"]
    if not isinstance(defects_raw, list):
        return None, "malformed_vlm_json"
    defects: list[dict[str, str]] = []
    for item in defects_raw:
        if not isinstance(item, dict):
            return None, "malformed_vlm_json"
        clean: dict[str, str] = {}
        for key in DEFECT_KEYS:
            val = item.get(key)
            if not isinstance(val, str) or not val.strip():
                return None, "malformed_vlm_json"
            clean[key] = val.strip()
        defects.append(clean)
    summary = vlm["single_card_summary"]
    if not isinstance(summary, str) or not summary.strip():
        return None, "malformed_vlm_json"
    rationale = vlm.get("comparative_rationale")
    return {
        "target_grade": tg,
        "ref_grade": rg,
        "subgrades_est": subs,
        "defects_vs_ref": defects,
        "single_card_summary": summary.strip(),
        "comparative_rationale": rationale.strip() if isinstance(rationale, str) else "",
    }, ""


# =========================================================================================================
# Held-out keys
# =========================================================================================================


class HeldOut:
    """Slab ids, certs, and card identities of the grader's held-out val/test splits."""

    def __init__(self) -> None:
        self.ids: set[str] = set()
        self.certs: set[str] = set()
        self.issue_keys: set[str] = set()
        self.manifests: list[str] = []
        self.records = 0

    def add_record(self, rec: dict[str, Any]) -> None:
        self.records += 1
        rid = rec.get("id")
        if rid not in (None, ""):
            self.ids.add(str(rid))
        cert = normalize_cert(rec.get("psa_cert"))
        if cert:
            self.certs.add(cert)
        ik = issue_key_of(rec)
        if ik:
            self.issue_keys.add(ik)

    def load(self, path: Path) -> None:
        self.manifests.append(str(path))
        for _, obj in iter_jsonl(path):
            if obj is not None:
                self.add_record(obj)

    def hits(self, issue_key: str, slabs: Iterable[dict[str, Any]]) -> list[str]:
        """Return the held-out keys an example touches (empty when it is clean)."""
        found: list[str] = []
        if issue_key and issue_key in self.issue_keys:
            found.append(f"issue_key:{issue_key}")
        for slab in slabs:
            sid = slab.get("id")
            if sid not in (None, "") and str(sid) in self.ids:
                found.append(f"id:{sid}")
            cert = normalize_cert(slab.get("psa_cert"))
            if cert and cert in self.certs:
                found.append(f"psa_cert:{cert}")
        return found


# =========================================================================================================
# Example builders
# =========================================================================================================


def single_card_defects(defects: list[dict[str, str]]) -> tuple[list[dict[str, str]], int]:
    """Keep defects that read as a standalone card (drop ones phrased against the reference copy)."""
    kept = [d for d in defects if not REFERENCE_WORDS_RE.search(d.get("description", ""))]
    return kept, len(defects) - len(kept)


def build_rationale(
    grade: int,
    subgrades: dict[str, float],
    defects: list[dict[str, str]],
    summary: str,
    centering: dict[str, Any] | None = None,
) -> str:
    """Concise human-readable rationale: corners, edges, surface, centering, then the final grade."""
    by_area: dict[str, list[str]] = defaultdict(list)
    for d in defects:
        area = d.get("area", "").lower()
        by_area[area].append(f"{d['severity']} {d['description'].rstrip('.')} ({d['location']})")
    parts: list[str] = []
    for area in SUBGRADE_KEYS:
        head = f"{area.capitalize()} {_fmt_sub(subgrades[area])}/10"
        found = by_area.get(area)
        if area == "centering" and centering and centering.get("lr") and centering.get("tb"):
            ratio = f"{centering['lr']} L/R, {centering['tb']} T/B"
            parts.append(f"{head}: {ratio}" + (f"; {'; '.join(found)}" if found else "") + ".")
        elif found:
            parts.append(f"{head}: {'; '.join(found)}.")
        else:
            parts.append(f"{head}: no visible {area} flaws.")
    parts.append(f"Final grade PSA {grade} ({PSA_TIER_LABELS[grade]}): {summary.rstrip('.')}.")
    return " ".join(parts)


def _resolve_path(path_str: str, base_dirs: list[Path]) -> str:
    p = Path(path_str)
    if p.is_absolute():
        return str(p)
    for base in base_dirs:
        cand = base / p
        if cand.exists():
            return str(cand)
    return str(p)


def card_images(
    slab: dict[str, Any],
    aligned_path: str | None,
    dataset_index: dict[str, tuple[Path, dict[str, Any]]],
    base_dirs: list[Path],
) -> tuple[list[str], list[str]]:
    """Pick label-free images for one slab, in the trainer's view order.

    Prefers the grader dataset's six crops (front, back, 4 corner loupes) when the slab is in the
    ``--dataset-dir`` train manifest; otherwise the slab-stripped aligned front from card_cv_diff.py
    plus the raw back only if the source says it is already cropped (an uncropped back is a slab photo
    showing the PSA label).
    """
    sid = slab.get("id")
    if sid not in (None, "") and str(sid) in dataset_index:
        ds_dir, rec = dataset_index[str(sid)]
        paths = rec.get("paths") or {}
        if all(paths.get(k) for k in IMAGE_KEYS):
            return [str(ds_dir / paths[k]) for k in IMAGE_KEYS], list(IMAGE_LABELS)
    images: list[str] = []
    labels: list[str] = []
    front = aligned_path or (slab.get("front_path") if slab.get("already_cropped") else None)
    if front:
        images.append(_resolve_path(str(front), base_dirs))
        labels.append("front")
    back = slab.get("back_path")
    if back and slab.get("already_cropped"):
        images.append(_resolve_path(str(back), base_dirs))
        labels.append("back")
    return images, labels


def cv_evidence_lines(cv: dict[str, Any], lower: str, higher: str) -> list[str]:
    """CV-diff statements citing the measured numbers, attributed to the lower-graded card."""
    lines: list[str] = []
    corners = cv.get("corners") if isinstance(cv.get("corners"), dict) else {}
    corner_vals = {k: corners[k] for k in CORNER_NAMES if isinstance(corners.get(k), (int, float))}
    if corner_vals:
        worst = max(corner_vals, key=lambda k: corner_vals[k])
        lines.append(
            f"Corners: Card {lower} shows more wear, worst at the {CORNER_NAMES[worst]} corner "
            f"(CV wear {_fmt_score(corner_vals[worst])}, mean {_fmt_score(corners.get('mean_wear', 0.0))})."
        )
    edges = cv.get("edges") if isinstance(cv.get("edges"), dict) else {}
    edge_vals = {k: edges[k] for k in EDGE_NAMES if isinstance(edges.get(k), (int, float))}
    if edge_vals:
        worst = max(edge_vals, key=lambda k: edge_vals[k])
        lines.append(
            f"Edges: Card {lower} has more edge chipping/whitening, worst along the {worst} edge "
            f"(CV wear {_fmt_score(edge_vals[worst])}, mean {_fmt_score(edges.get('mean_wear', 0.0))})."
        )
    surface = cv.get("surface") if isinstance(cv.get("surface"), dict) else {}
    if surface:
        bits = []
        if "interior_ssim" in surface:
            bits.append(f"interior SSIM {_fmt_score(surface['interior_ssim'])}")
        if "crease_peak" in surface:
            bits.append(f"crease peak {_fmt_score(surface['crease_peak'])}")
        if "defect_area_pct" in surface:
            bits.append(f"{_fmt_score(surface['defect_area_pct'])}% defect area")
        quad = surface.get("worst_quadrant")
        where = f" concentrated in the {CORNER_NAMES.get(str(quad), str(quad))} quadrant" if quad else ""
        if bits:
            lines.append(f"Surface: Card {lower} differs from Card {higher}{where} ({', '.join(bits)}).")
    return lines


def centering_line(cv: dict[str, Any], ref_is_a: bool) -> str | None:
    cen = cv.get("centering") if isinstance(cv.get("centering"), dict) else {}
    if not all(cen.get(k) for k in ("ref_lr", "ref_tb", "target_lr", "target_tb")):
        return None
    ref_txt = f"{cen['ref_lr']} L/R, {cen['ref_tb']} T/B"
    tgt_txt = f"{cen['target_lr']} L/R, {cen['target_tb']} T/B"
    a_txt, b_txt = (ref_txt, tgt_txt) if ref_is_a else (tgt_txt, ref_txt)
    return f"Centering: Card A {a_txt} vs Card B {b_txt}."


def _example_id(task: str, key: str) -> str:
    return f"{task}:{key}"


def build_defect_example(
    *,
    pair: dict[str, Any],
    vlm: dict[str, Any],
    dataset_index: dict[str, tuple[Path, dict[str, Any]]],
    base_dirs: list[Path],
    stats: Counter[str],
) -> tuple[dict[str, Any] | None, str]:
    target = pair.get("target") or {}
    grade = as_grade(target.get("grade"))
    if grade is None:
        return None, "missing_ground_truth_grade"
    artifacts = pair.get("artifacts") or {}
    images, labels = card_images(target, artifacts.get("target_aligned"), dataset_index, base_dirs)
    if not images:
        return None, "missing_image_paths"
    defects, dropped = single_card_defects(vlm["defects_vs_ref"])
    stats["defects_phrased_against_reference_dropped"] += dropped
    cv = pair.get("cv_metrics") or {}
    cen = cv.get("centering") if isinstance(cv.get("centering"), dict) else {}
    centering = {"lr": cen.get("target_lr"), "tb": cen.get("target_tb")}
    response = {
        "psa_grade": grade,
        "grade_label": PSA_TIER_LABELS[grade],
        "subgrades": vlm["subgrades_est"],
        "defects": defects,
        "rationale": build_rationale(grade, vlm["subgrades_est"], defects, vlm["single_card_summary"], centering),
    }
    tid = target.get("id")
    key = f"{target.get('source', '')}:{tid}" if tid not in (None, "") else str(pair.get("pair_id"))
    return {
        "id": _example_id(TASK_DEFECT, key),
        "task": TASK_DEFECT,
        "pair_id": str(pair.get("pair_id", "")),
        "issue_key": issue_key_of(pair),
        "card_id": "" if tid is None else str(tid),
        "source": str(target.get("source") or ""),
        "sport": str(target.get("sport") or pair.get("sport") or ""),
        "grade": grade,
        "grade_label": PSA_TIER_LABELS[grade],
        "images": images,
        "image_labels": labels,
        "messages": build_messages(labels, defect_prompt(labels), response),
    }, ""


def build_pairwise_example(
    *,
    pair: dict[str, Any],
    vlm: dict[str, Any] | None,
    base_dirs: list[Path],
) -> tuple[dict[str, Any] | None, str]:
    pair_id = str(pair.get("pair_id", ""))
    ref = pair.get("ref") or {}
    target = pair.get("target") or {}
    rg, tg = as_grade(ref.get("grade")), as_grade(target.get("grade"))
    if rg is None or tg is None:
        return None, "missing_ground_truth_grade"
    if rg == tg:
        return None, "tied_grades"
    artifacts = pair.get("artifacts") or {}
    ref_path = artifacts.get("ref_aligned") or (ref.get("front_path") if ref.get("already_cropped") else None)
    tgt_path = artifacts.get("target_aligned") or (
        target.get("front_path") if target.get("already_cropped") else None
    )
    if not ref_path or not tgt_path:
        return None, "missing_image_paths"
    ref_path, tgt_path = _resolve_path(str(ref_path), base_dirs), _resolve_path(str(tgt_path), base_dirs)

    ref_higher = rg > tg
    higher_is_a = choose_ab_order(pair_id)
    ref_is_a = ref_higher == higher_is_a
    grade_a, grade_b = (rg, tg) if ref_is_a else (tg, rg)
    images = [ref_path, tgt_path] if ref_is_a else [tgt_path, ref_path]
    higher, lower = ("A", "B") if higher_is_a else ("B", "A")

    cv = pair.get("cv_metrics") or {}
    diffs = cv_evidence_lines(cv, lower, higher)
    cen_line = centering_line(cv, ref_is_a)
    if cen_line:
        diffs.append(cen_line)
    for d in (vlm or {}).get("defects_vs_ref") or []:
        diffs.append(
            f"Card {lower} shows {d['severity']} {d['area']} wear ({d['location']}): {d['description'].rstrip('.')}."
        )
    if not diffs:
        return None, "no_grounded_differences"
    response = {
        "higher_card": higher,
        "grade_a": grade_a,
        "grade_b": grade_b,
        "grade_delta": abs(grade_a - grade_b),
        "key_differences": diffs,
    }
    return {
        "id": _example_id(TASK_PAIRWISE, pair_id),
        "task": TASK_PAIRWISE,
        "pair_id": pair_id,
        "issue_key": issue_key_of(pair),
        "card_id": f"{ref.get('id', '')}|{target.get('id', '')}",
        "source": str(target.get("source") or ref.get("source") or ""),
        "sport": str(target.get("sport") or ref.get("sport") or pair.get("sport") or ""),
        "grade": max(rg, tg),
        "grade_a": grade_a,
        "grade_b": grade_b,
        "higher_card": higher,
        "images": images,
        "image_labels": list(PAIR_LABELS),
        "messages": build_messages(list(PAIR_LABELS), PAIRWISE_PROMPT, response),
    }, ""


# =========================================================================================================
# Fallback: records that exist only in the lora_*.jsonl files
# =========================================================================================================


def vlm_from_rationale_record(rec: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    body = rec.get("response_json")
    if not isinstance(body, dict):
        return None, "malformed_lora_json"
    claimed = as_grade(body.get("psa_grade"))
    if claimed is None:
        return None, "malformed_lora_json"
    return validate_vlm_result(
        {
            "target_grade": claimed,
            "ref_grade": claimed,
            "subgrades_est": body.get("subgrades"),
            "defects_vs_ref": body.get("defects"),
            "single_card_summary": body.get("summary"),
        }
    )


def pair_from_rationale_record(rec: dict[str, Any]) -> dict[str, Any]:
    """A minimal comparison-shaped record so the shared builders and filters can run on it."""
    images = [str(p) for p in rec.get("images") or [] if not is_grade_burned_image(str(p))]
    return {
        "pair_id": rec.get("pair_id"),
        "card_key": rec.get("card_key", ""),
        "issue_key": rec.get("issue_key", ""),
        "split": rec.get("split", "train"),
        "target": {"grade": rec.get("psa_grade"), "id": rec.get("card_id"), "sport": rec.get("sport", "")},
        "artifacts": {"target_aligned": images[0]} if images else {},
        "cv_metrics": {},
    }


# =========================================================================================================
# Pipeline
# =========================================================================================================


def assign_split(rec_split: Any, issue_key: str, fallback_key: str, val_frac: float) -> str | None:
    """Keep the ladder's card-grouped split; hash the card identity when a record has none."""
    split = str(rec_split or "").strip().lower()
    if split and split not in ("train", "val"):
        return None
    if split in ("train", "val"):
        return split
    return "val" if stable_unit(issue_key or fallback_key) < val_frac else "train"


def load_dataset_index(dataset_dir: Path | None) -> dict[str, tuple[Path, dict[str, Any]]]:
    """Index the grader's train manifest by slab id so a distill example can use all six crops."""
    index: dict[str, tuple[Path, dict[str, Any]]] = {}
    if dataset_dir is None:
        return index
    path = dataset_dir / "train.jsonl"
    if path.exists():
        for _, obj in iter_jsonl(path):
            if obj and obj.get("id") not in (None, ""):
                index[str(obj["id"])] = (dataset_dir, obj)
    return index


def load_cv_overrides(paths: list[Path]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for path in paths:
        for _, obj in iter_jsonl(path):
            if obj and obj.get("pair_id") and isinstance(obj.get("cv_metrics"), dict):
                out[str(obj["pair_id"])] = obj
    return out


def run(
    *,
    out_dir: Path,
    comparisons: Path | None = None,
    rationale: Path | None = None,
    pairwise: Path | None = None,
    cv_diffs: list[Path] | None = None,
    heldout: list[Path] | None = None,
    dataset_dir: Path | None = None,
    val_frac: float = 0.05,
    max_grade_diff: int = 1,
    check_images: bool = True,
    tasks: tuple[str, ...] = (TASK_DEFECT, TASK_PAIRWISE),
) -> dict[str, Any]:
    base_dirs = [p.resolve().parent for p in (comparisons, rationale, pairwise) if p is not None]
    if dataset_dir is not None:
        base_dirs.append(dataset_dir)

    held = HeldOut()
    held_paths = list(heldout or [])
    if dataset_dir is not None:
        for split_name in ("val", "calibration", "test"):
            manifest = dataset_dir / f"{split_name}.jsonl"
            if manifest.is_file():
                held_paths.append(manifest)
    for p in dict.fromkeys(held_paths):
        held.load(p)
    dataset_index = load_dataset_index(dataset_dir)
    four_way = dataset_dir is not None and ((dataset_dir / "calibration.jsonl").exists() or any(
        r.get("dataset_version") in {"v6", "v7"} for _, r in dataset_index.values()))
    if four_way and dataset_index and not all((dataset_dir / f"{k}.jsonl").is_file()
                                             for k in ("val", "calibration", "test")):
        raise ValueError("A four-way release requires all held-out manifests")
    cv_over = load_cv_overrides(list(cv_diffs or []))

    filtered: Counter[str] = Counter()
    notes: Counter[str] = Counter()
    inputs: Counter[str] = Counter()

    # pair_id -> (pair record, vlm result or None, origin)
    pairs: dict[str, tuple[dict[str, Any], dict[str, Any] | None, str]] = {}
    lora_pairwise_only: dict[str, dict[str, Any]] = {}

    def _check_vlm_grades(pair: dict[str, Any], vlm: dict[str, Any]) -> str:
        tg = as_grade((pair.get("target") or {}).get("grade"))
        rg = as_grade((pair.get("ref") or {}).get("grade"))
        if tg is not None and abs(vlm["target_grade"] - tg) > max_grade_diff:
            return "hallucinated_grade"
        if rg is not None and pair.get("ref") and abs(vlm["ref_grade"] - rg) > max_grade_diff:
            return "hallucinated_grade"
        return ""

    if comparisons is not None and comparisons.exists():
        for _, obj in iter_jsonl(comparisons):
            inputs["vlm_comparisons"] += 1
            if obj is None or not obj.get("pair_id"):
                filtered["malformed_json_line"] += 1
                continue
            pid = str(obj["pair_id"])
            if pid in pairs:
                filtered["duplicate_pair_id"] += 1
                continue
            vlm, why = validate_vlm_result(obj.get("vlm"))
            if vlm is None:
                filtered[why] += 1
                pairs[pid] = (obj, None, "rejected")
                continue
            why = _check_vlm_grades(obj, vlm)
            if why:
                filtered[why] += 1
                pairs[pid] = (obj, None, "rejected")
                continue
            pairs[pid] = (obj, vlm, "comparison")

    if rationale is not None and rationale.exists():
        for _, obj in iter_jsonl(rationale):
            inputs["lora_defect_rationale"] += 1
            if obj is None or not obj.get("pair_id"):
                filtered["malformed_json_line"] += 1
                continue
            pid = str(obj["pair_id"])
            if pid in pairs:
                continue  # the comparison record already covers it
            pair = pair_from_rationale_record(obj)
            vlm, why = vlm_from_rationale_record(obj)
            if vlm is None:
                filtered[why] += 1
                continue
            truth = as_grade(obj.get("psa_grade"))
            if truth is None or abs(vlm["target_grade"] - truth) > max_grade_diff:
                filtered["hallucinated_grade" if truth is not None else "missing_ground_truth_grade"] += 1
                continue
            pairs[pid] = (pair, vlm, "lora_rationale")

    if pairwise is not None and pairwise.exists():
        for _, obj in iter_jsonl(pairwise):
            inputs["lora_pairwise_compare"] += 1
            if obj is None or not obj.get("pair_id"):
                filtered["malformed_json_line"] += 1
                continue
            pid = str(obj["pair_id"])
            if pid not in pairs or pairs[pid][2] == "lora_rationale":
                lora_pairwise_only[pid] = obj

    examples: list[tuple[str, dict[str, Any]]] = []  # (split, example)
    seen_ids: set[str] = set()

    def _accept(ex: dict[str, Any], split_src: Any, slabs: list[dict[str, Any]]) -> None:
        if ex["id"] in seen_ids:
            filtered["duplicate_example"] += 1
            return
        hits = held.hits(ex["issue_key"], slabs)
        if hits:
            filtered["heldout_overlap"] += 1
            return
        if four_way:
            ids = {str(s.get("id") or "") for s in slabs} | set(ex["card_id"].split("|"))
            for key in ids:
                if key not in dataset_index or dataset_index[key][1].get("split") != "train":
                    filtered["unverified_training_membership"] += 1
                    return
            for slab in slabs:
                record = dataset_index[str(slab["id"])][1]
                if (normalize_cert(slab.get("psa_cert")) and
                        normalize_cert(slab["psa_cert"]) != normalize_cert(record.get("psa_cert"))):
                    filtered["certificate_mismatch"] += 1
                    return
        if check_images:
            missing = [p for p in ex["images"] if not Path(p).exists()]
            if missing:
                filtered["missing_image_file"] += 1
                return
        if any(is_grade_burned_image(p) for p in ex["images"]):
            filtered["grade_burned_image"] += 1
            return
        problems = validate_example_schema(ex)
        if problems:
            filtered["schema_mismatch"] += 1
            print(f"[schema] {ex['id']}: {problems}", file=sys.stderr)
            return
        split = assign_split(split_src, ex["issue_key"], ex["pair_id"] or ex["id"], val_frac)
        if split is None:
            filtered["test_split_pair"] += 1
            return
        ex["split"] = split
        seen_ids.add(ex["id"])
        examples.append((split, ex))

    for pid, (pair, vlm, origin) in pairs.items():
        if pid in cv_over:
            pair = {**pair, "cv_metrics": cv_over[pid]["cv_metrics"]}
            notes["cv_metrics_from_cv_diff_file"] += 1
        if vlm is None:
            continue
        slabs = [s for s in (pair.get("ref"), pair.get("target")) if isinstance(s, dict)]
        if TASK_DEFECT in tasks:
            ex, why = build_defect_example(
                pair=pair, vlm=vlm, dataset_index=dataset_index, base_dirs=base_dirs, stats=notes
            )
            if ex is None:
                filtered[f"{TASK_DEFECT}:{why}"] += 1
            else:
                _accept(ex, pair.get("split"), slabs)
        if TASK_PAIRWISE in tasks and origin == "comparison":
            ex, why = build_pairwise_example(pair=pair, vlm=vlm, base_dirs=base_dirs)
            if ex is None:
                filtered[f"{TASK_PAIRWISE}:{why}"] += 1
            else:
                _accept(ex, pair.get("split"), slabs)

    if TASK_PAIRWISE in tasks:
        for pid, rec in lora_pairwise_only.items():
            cv_row = cv_over.get(pid)
            ex, why = pairwise_from_lora_record(rec, base_dirs, cv_row, max_grade_diff)
            if ex is None:
                filtered[f"{TASK_PAIRWISE}:{why}"] += 1
                continue
            slabs = [s for s in ((cv_row or {}).get("ref"), (cv_row or {}).get("target")) if isinstance(s, dict)]
            if slabs:
                ex["card_id"] = "|".join(str(s.get("id", "")) for s in slabs)
            if not ex["issue_key"] and cv_row:
                ex["issue_key"] = issue_key_of(cv_row)
            _accept(ex, rec.get("split") or (cv_row or {}).get("split"), slabs)

    out_dir.mkdir(parents=True, exist_ok=True)
    by_split: dict[str, list[dict[str, Any]]] = {"train": [], "val": []}
    for split, ex in examples:
        by_split[split].append(ex)
    for split, name in (("train", TRAIN_FILENAME), ("val", VAL_FILENAME)):
        with (out_dir / name).open("w", encoding="utf-8") as f:
            for ex in sorted(by_split[split], key=lambda e: e["id"]):
                f.write(json.dumps(ex, ensure_ascii=False) + "\n")

    stats = summarize(by_split, filtered, notes, inputs, held)
    with (out_dir / STATS_FILENAME).open("w", encoding="utf-8") as f:
        json.dump(stats, f, indent=2, sort_keys=True)
    return stats


def pairwise_from_lora_record(
    rec: dict[str, Any],
    base_dirs: list[Path],
    cv_row: dict[str, Any] | None,
    max_grade_diff: int,
) -> tuple[dict[str, Any] | None, str]:
    """Rebuild a pairwise example from a lora_pairwise_compare.jsonl line (with a CV row when known)."""
    body = rec.get("response_json")
    images = [str(p) for p in rec.get("images") or []]
    if not isinstance(body, dict):
        return None, "malformed_lora_json"
    ga, gb = as_grade(body.get("grade_a")), as_grade(body.get("grade_b"))
    if ga is None or gb is None or body.get("higher_card") not in ("A", "B"):
        return None, "malformed_lora_json"
    if len(images) != 2 or not all(images):
        return None, "missing_image_paths"
    if ga == gb or (ga > gb) != (body["higher_card"] == "A"):
        return None, "inconsistent_pairwise_claim"
    if cv_row is not None:
        truth = (as_grade((cv_row.get("ref") or {}).get("grade")), as_grade((cv_row.get("target") or {}).get("grade")))
        if None not in truth:
            hi, lo = max(truth), min(truth)  # type: ignore[type-var]
            if hi == lo:
                return None, "tied_grades"
            if abs(hi - max(ga, gb)) > max_grade_diff or abs(lo - min(ga, gb)) > max_grade_diff:
                return None, "hallucinated_grade"
            ga, gb = (hi, lo) if body["higher_card"] == "A" else (lo, hi)
    higher = body["higher_card"]
    lower = "B" if higher == "A" else "A"
    diffs: list[str] = []
    if cv_row is not None:
        diffs += cv_evidence_lines(cv_row.get("cv_metrics") or {}, lower, higher)
    diffs += [str(d) for d in body.get("key_differences") or [] if isinstance(d, str) and d.strip()]
    if not diffs:
        return None, "no_grounded_differences"
    response = {
        "higher_card": higher,
        "grade_a": ga,
        "grade_b": gb,
        "grade_delta": abs(ga - gb),
        "key_differences": diffs,
    }
    pair_id = str(rec.get("pair_id"))
    images = [_resolve_path(p, base_dirs) for p in images]
    return {
        "id": _example_id(TASK_PAIRWISE, pair_id),
        "task": TASK_PAIRWISE,
        "pair_id": pair_id,
        "issue_key": issue_key_of(rec),
        "card_id": "",
        "source": "",
        "sport": str(rec.get("sport") or ""),
        "grade": max(ga, gb),
        "grade_a": ga,
        "grade_b": gb,
        "higher_card": higher,
        "images": images,
        "image_labels": list(PAIR_LABELS),
        "messages": build_messages(list(PAIR_LABELS), PAIRWISE_PROMPT, response),
    }, ""


def summarize(
    by_split: dict[str, list[dict[str, Any]]],
    filtered: Counter[str],
    notes: Counter[str],
    inputs: Counter[str],
    held: HeldOut,
) -> dict[str, Any]:
    counts: dict[str, dict[str, int]] = {}
    grades: dict[str, dict[str, dict[str, int]]] = {}
    pair_balance: dict[str, int] = Counter()
    for split, exs in by_split.items():
        counts[split] = dict(Counter(e["task"] for e in exs))
        per_task: dict[str, Counter[str]] = defaultdict(Counter)
        for e in exs:
            per_task[e["task"]][str(e["grade"])] += 1
            if e["task"] == TASK_PAIRWISE:
                pair_balance[f"higher_{e['higher_card']}"] += 1
        grades[split] = {t: dict(sorted(c.items(), key=lambda kv: int(kv[0]))) for t, c in per_task.items()}

    train_issues = {e["issue_key"] for e in by_split["train"] if e["issue_key"]}
    val_issues = {e["issue_key"] for e in by_split["val"] if e["issue_key"]}
    cross = sorted(train_issues & val_issues)
    leaked = [
        e["id"]
        for exs in by_split.values()
        for e in exs
        if held.hits(e["issue_key"], [{"id": cid} for cid in e["card_id"].split("|") if cid])
    ]
    return {
        "inputs": dict(inputs),
        "counts": counts,
        "total": {split: len(exs) for split, exs in by_split.items()},
        "grade_distribution": grades,
        "pairwise_ab_balance": dict(pair_balance),
        "filtered": dict(sorted(filtered.items())),
        "filtered_total": int(sum(filtered.values())),
        "notes": dict(notes),
        "split_verification": {
            "heldout_manifests": held.manifests,
            "heldout_records": held.records,
            "heldout_ids": len(held.ids),
            "heldout_certs": len(held.certs),
            "heldout_issue_keys": len(held.issue_keys),
            "train_val_issue_overlap": len(cross),
            "train_val_issue_overlap_examples": cross[:20],
            "heldout_leaks_in_output": len(leaked),
            "ok": not cross and not leaked,
        },
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--vlm-dir", type=Path, default=None, help="Directory holding card_vlm_compare.py outputs")
    parser.add_argument("--comparisons", type=Path, default=None, help=f"Path to {VLM_COMPARISONS_FILENAME}")
    parser.add_argument("--rationale", type=Path, default=None, help=f"Path to {LORA_RATIONALE_FILENAME}")
    parser.add_argument("--pairwise", type=Path, default=None, help=f"Path to {LORA_PAIRWISE_FILENAME}")
    parser.add_argument("--cv-diffs", type=Path, nargs="*", default=[], help="cv_diffs.jsonl / cv_diff_summary.jsonl")
    parser.add_argument(
        "--heldout", type=Path, nargs="*", default=[], help="Additional held-out manifests"
    )
    parser.add_argument(
        "--dataset-dir",
        type=Path,
        default=None,
        help="Grader dataset dir: its val/calibration/test.jsonl are held out, its train.jsonl supplies six-view crops",
    )
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--val-frac", type=float, default=0.05, help="Val share for records without a split")
    parser.add_argument("--max-grade-diff", type=int, default=1, help="Drop VLM grades this far off the truth")
    parser.add_argument("--no-check-images", action="store_true", help="Do not require image files to exist")
    parser.add_argument(
        "--tasks", nargs="+", choices=(TASK_DEFECT, TASK_PAIRWISE), default=[TASK_DEFECT, TASK_PAIRWISE]
    )
    args = parser.parse_args(argv)
    if args.vlm_dir is not None:
        args.comparisons = args.comparisons or args.vlm_dir / VLM_COMPARISONS_FILENAME
        args.rationale = args.rationale or args.vlm_dir / LORA_RATIONALE_FILENAME
        args.pairwise = args.pairwise or args.vlm_dir / LORA_PAIRWISE_FILENAME
    if not any(p is not None and p.exists() for p in (args.comparisons, args.rationale, args.pairwise)):
        parser.error("no VLM input found: pass --vlm-dir or --comparisons/--rationale/--pairwise")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    stats = run(
        out_dir=args.out_dir,
        comparisons=args.comparisons,
        rationale=args.rationale,
        pairwise=args.pairwise,
        cv_diffs=args.cv_diffs,
        heldout=args.heldout,
        dataset_dir=args.dataset_dir,
        val_frac=args.val_frac,
        max_grade_diff=args.max_grade_diff,
        check_images=not args.no_check_images,
        tasks=tuple(args.tasks),
    )
    print(json.dumps({k: stats[k] for k in ("total", "counts", "filtered", "split_verification")}, indent=2))
    return 0 if stats["split_verification"]["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
