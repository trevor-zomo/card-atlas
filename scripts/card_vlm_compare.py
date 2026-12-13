#!/usr/bin/env python3
"""Compare aligned PSA card pairs with a local OpenAI-compatible VLM and export LoRA datasets.

Reads ``cv_diffs.jsonl`` (aligned reference/target card pairs + CV diff metrics), calls Sparky's
local OpenAI-compatible VLM endpoint (default ``http://127.0.0.1:8001/v1/chat/completions``,
model ``card-reader`` = ``Qwen/Qwen2.5-VL-7B-Instruct``), and writes three resumable JSONL files:

1. ``vlm_comparisons.jsonl`` — structured defect analysis grounded in aligned images + CV metrics.
2. ``lora_defect_rationale.jsonl`` — single-card grading + defect breakdown dataset compatible with
   ``scripts/train_psa_grader_lora.py``.
3. ``lora_pairwise_compare.jsonl`` — pairwise comparative grading dataset (Card A vs Card B in
   deterministic 50/50 sha1-randomized order).

Pure Python 3.12 stdlib + ``requests`` + ``PIL`` only.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import math
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests
from PIL import Image

DEFAULT_VLM_URL = "http://127.0.0.1:8001/v1/chat/completions"
DEFAULT_MODEL = "card-reader"
DEFAULT_WORKERS = 2
DEFAULT_TIMEOUT = 90.0

SHEET_MAX_SIDE = 728
CORNERS_MAX_SIDE = 672
JPEG_QUALITY = 88

INITIAL_TEMPERATURE = 0.0
RETRY_TEMPERATURE = 0.1
MAX_JSON_RETRIES = 2
MAX_RESPONSE_TOKENS = 768

# Exact tier mapping from scripts/train_psa_grader_lora.py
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

SUBGRADE_KEYS = ("corners", "edges", "surface", "centering")
DEFECT_KEYS = ("area", "severity", "location", "description")

VLM_COMPARISONS_FILENAME = "vlm_comparisons.jsonl"
LORA_RATIONALE_FILENAME = "lora_defect_rationale.jsonl"
LORA_PAIRWISE_FILENAME = "lora_pairwise_compare.jsonl"

SYSTEM_PROMPT = (
    "You are an expert PSA sports trading card grader performing forensic condition comparison "
    "between a higher-grade reference copy and a target copy of the exact same card. "
    "Ground every defect strictly in visible physical wear in the images and the supplied CV metrics. "
    "Respond ONLY with a single valid JSON object and no surrounding commentary or markdown."
)

LORA_RATIONALE_PROMPT = (
    "You are a calibrated PSA sports card grader inspecting this raw card.\n"
    "Evaluate centering, corners, edges, and surface strictly by PSA 1-10 standards.\n"
    "Respond ONLY with a single JSON object containing keys: "
    '"psa_grade", "grade_label", "subgrades", "defects", and "summary".'
)

LORA_PAIRWISE_PROMPT = (
    "You are a calibrated PSA sports card grader comparing two copies of the same trading card: "
    "Card A (first image) and Card B (second image).\n"
    "Determine which card merits the higher PSA grade (1-10), estimate each card's grade and "
    "grade delta, and list the key physical condition differences.\n"
    "Respond ONLY with a single JSON object containing keys: "
    '"higher_card", "grade_a", "grade_b", "grade_delta", and "key_differences".'
)

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


def resize_to_multiple_of_28(im: Image.Image, max_side: int) -> Image.Image:
    """Resize ``im`` so both dimensions are multiples of 28px and <= ``max_side``."""
    if max_side < 28:
        raise ValueError(f"max_side must be >= 28, got {max_side}")
    w, h = im.size
    if w <= 0 or h <= 0:
        raise ValueError(f"Invalid image dimensions: {im.size}")
    max_mult = (max_side // 28) * 28
    scale = min(1.0, max_mult / float(max(w, h)))
    nw = max(28, min(max_mult, int(round((w * scale) / 28.0)) * 28))
    nh = max(28, min(max_mult, int(round((h * scale) / 28.0)) * 28))
    if (nw, nh) != (w, h):
        return im.resize((nw, nh), Image.Resampling.LANCZOS)
    return im


def encode_image_jpeg_b64(
    path: Path,
    max_side: int,
    quality: int = JPEG_QUALITY,
) -> tuple[str, tuple[int, int]]:
    """Load an image, resize to multiples of 28px, and encode as base64 JPEG."""
    with Image.open(path) as raw:
        rgb = raw.convert("RGB")
        resized = resize_to_multiple_of_28(rgb, max_side=max_side)
        dims = resized.size
        buf = io.BytesIO()
        resized.save(buf, format="JPEG", quality=quality)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return b64, dims


def encode_image_data_url(
    path: Path,
    max_side: int,
    quality: int = JPEG_QUALITY,
) -> str:
    """Return a ``data:image/jpeg;base64,...`` URI for ``path`` resized to multiples of 28px."""
    b64, _ = encode_image_jpeg_b64(path, max_side=max_side, quality=quality)
    return f"data:image/jpeg;base64,{b64}"


def resolve_artifact_path(path_str: str | None, diffs_dir: Path) -> Path:
    """Resolve an artifact path that may be absolute or relative to ``diffs_dir``."""
    if not path_str:
        raise ValueError("Missing artifact image path")
    p = Path(path_str)
    if p.is_absolute():
        return p
    candidate = diffs_dir / p
    if candidate.exists():
        return candidate
    return p


def _round_numbers(obj: Any, digits: int = 4) -> Any:
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, float):
        return round(obj, digits) if math.isfinite(obj) else str(obj)
    if isinstance(obj, dict):
        return {str(k): _round_numbers(v, digits) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_round_numbers(v, digits) for v in obj]
    return obj


def format_cv_metrics(cv_metrics: dict[str, Any]) -> str:
    """Format quantitative CV diff metrics concisely for the VLM prompt."""
    if not cv_metrics:
        return "(none)"
    preferred_order = (
        "alignment_corr",
        "shift_dx",
        "shift_dy",
        "corners",
        "edges",
        "surface",
        "centering",
    )
    lines: list[str] = []
    seen: set[str] = set()
    for key in preferred_order:
        if key in cv_metrics:
            val = _round_numbers(cv_metrics[key])
            rendered = json.dumps(val, separators=(",", ":")) if isinstance(val, (dict, list)) else str(val)
            lines.append(f"- {key}: {rendered}")
            seen.add(key)
    for key, raw_val in cv_metrics.items():
        if key not in seen:
            val = _round_numbers(raw_val)
            rendered = json.dumps(val, separators=(",", ":")) if isinstance(val, (dict, list)) else str(val)
            lines.append(f"- {key}: {rendered}")
    return "\n".join(lines)


def _grade_tier(grade: int) -> str:
    return PSA_TIER_LABELS.get(grade, f"PSA {grade}")


def build_comparison_prompt(record: dict[str, Any]) -> str:
    """Build a concise comparison prompt grounded in known grades and CV metrics."""
    ref = record.get("ref") or {}
    target = record.get("target") or {}
    ref_grade = int(ref["grade"])
    target_grade = int(target["grade"])
    grade_delta = int(record.get("grade_delta", abs(ref_grade - target_grade)))
    title = target.get("title") or ref.get("title") or record.get("card_key") or "Unknown trading card"
    metrics_block = format_cv_metrics(record.get("cv_metrics") or {})

    return (
        f"Card: {title}\n"
        f"Reference card grade: PSA {ref_grade} ({_grade_tier(ref_grade)})\n"
        f"Target card grade: PSA {target_grade} ({_grade_tier(target_grade)})\n"
        f"Grade delta: {grade_delta}\n"
        f"Quantitative CV diff metrics (target vs reference):\n{metrics_block}\n\n"
        "Image 1 is the aligned reference-vs-target comparison sheet. "
        "Image 2 shows magnified corner loupes.\n"
        "Analyze the concrete physical wear (corners, edges, surface, centering) that explains "
        "why the target card grades differently from the reference card.\n"
        "Return ONLY a single valid JSON object matching this exact schema:\n"
        "{\n"
        f'  "target_grade": {target_grade},\n'
        f'  "ref_grade": {ref_grade},\n'
        f'  "grade_delta": {grade_delta},\n'
        '  "subgrades_est": {"corners": <1.0-10.0>, "edges": <1.0-10.0>, '
        '"surface": <1.0-10.0>, "centering": <1.0-10.0>},\n'
        '  "defects_vs_ref": [\n'
        '    {"area": "corners|edges|surface|centering", "severity": "minor|moderate|severe", '
        '"location": "<region>", "description": "<specific visible wear>"}\n'
        "  ],\n"
        '  "comparative_rationale": "<2-3 concise sentences explaining the '
        'concrete physical wear separating the target card from the reference>",\n'
        '  "single_card_summary": "<1-2 sentences describing the target card\'s condition '
        'standalone without mentioning a reference card>"\n'
        "}"
    )


def build_vlm_payload(
    record: dict[str, Any],
    sheet_data_url: str,
    corners_data_url: str,
    *,
    model: str = DEFAULT_MODEL,
    temperature: float = INITIAL_TEMPERATURE,
    max_tokens: int = MAX_RESPONSE_TOKENS,
) -> dict[str, Any]:
    """Construct an OpenAI-compatible ``/v1/chat/completions`` payload with both images."""
    prompt_text = build_comparison_prompt(record)
    return {
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "[comparison_sheet]"},
                    {"type": "image_url", "image_url": {"url": sheet_data_url}},
                    {"type": "text", "text": "[corner_loupes]"},
                    {"type": "image_url", "image_url": {"url": corners_data_url}},
                    {"type": "text", "text": prompt_text},
                ],
            },
        ],
    }


def strip_markdown_fences(text: str) -> str:
    """Strip surrounding markdown code fences if present."""
    stripped = (text or "").strip()
    match = _CODE_FENCE_RE.search(stripped)
    if match:
        return match.group(1).strip()
    return stripped


def extract_json_objects(text: str) -> list[dict[str, Any]]:
    """Extract all valid JSON dict objects from raw or markdown-fenced text."""
    candidates_text: list[str] = []
    fenced = strip_markdown_fences(text)
    if fenced:
        candidates_text.append(fenced)
    raw = (text or "").strip()
    if raw and raw not in candidates_text:
        candidates_text.append(raw)

    decoder = json.JSONDecoder()
    results: list[dict[str, Any]] = []
    seen_spans: set[str] = set()

    for blob in candidates_text:
        # Fast path: whole blob is a JSON object
        try:
            parsed = json.loads(blob)
            if isinstance(parsed, dict):
                key = json.dumps(parsed, sort_keys=True)
                if key not in seen_spans:
                    seen_spans.add(key)
                    results.append(parsed)
                continue
        except json.JSONDecodeError:
            pass

        # Scan for embedded {...} objects using JSONDecoder.raw_decode
        idx = 0
        while idx < len(blob):
            brace = blob.find("{", idx)
            if brace == -1:
                break
            try:
                obj, end = decoder.raw_decode(blob, brace)
            except json.JSONDecodeError:
                idx = brace + 1
                continue
            if isinstance(obj, dict):
                key = json.dumps(obj, sort_keys=True)
                if key not in seen_spans:
                    seen_spans.add(key)
                    results.append(obj)
            idx = max(brace + 1, end)

    return results


def _as_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Field '{name}' must be a number, got {type(value).__name__}")
    fval = float(value)
    if not math.isfinite(fval):
        raise ValueError(f"Field '{name}' must be finite, got {value!r}")
    return fval


def _as_int_grade(value: Any, name: str) -> int:
    fval = _as_number(value, name)
    ival = int(round(fval))
    if abs(fval - ival) > 1e-6 or not (1 <= ival <= 10):
        raise ValueError(f"Field '{name}' must be an integer in 1..10, got {value!r}")
    return ival


def _as_nonempty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Field '{name}' must be a non-empty string")
    return value.strip()


def validate_vlm_response(data: dict[str, Any]) -> dict[str, Any]:
    """Validate required keys and types of the VLM comparison JSON response."""
    if not isinstance(data, dict):
        raise ValueError("VLM response must be a JSON object")

    required_top = (
        "target_grade",
        "ref_grade",
        "grade_delta",
        "subgrades_est",
        "defects_vs_ref",
        "comparative_rationale",
        "single_card_summary",
    )
    missing = [k for k in required_top if k not in data]
    if missing:
        raise ValueError(f"Missing required keys: {missing}")

    target_grade = _as_int_grade(data["target_grade"], "target_grade")
    ref_grade = _as_int_grade(data["ref_grade"], "ref_grade")

    delta_f = _as_number(data["grade_delta"], "grade_delta")
    delta_i = int(round(delta_f))
    if abs(delta_f - delta_i) > 1e-6 or not (0 <= delta_i <= 9):
        raise ValueError(f"Field 'grade_delta' must be an integer in 0..9, got {data['grade_delta']!r}")

    raw_subgrades = data["subgrades_est"]
    if not isinstance(raw_subgrades, dict):
        raise ValueError("Field 'subgrades_est' must be a JSON object")
    subgrades_est: dict[str, float] = {}
    for sk in SUBGRADE_KEYS:
        if sk not in raw_subgrades:
            raise ValueError(f"Missing subgrade key '{sk}' in subgrades_est")
        sval = _as_number(raw_subgrades[sk], f"subgrades_est.{sk}")
        if not (1.0 <= sval <= 10.0):
            raise ValueError(f"Subgrade '{sk}' must be in 1.0..10.0, got {sval}")
        subgrades_est[sk] = round(sval, 2)

    raw_defects = data["defects_vs_ref"]
    if not isinstance(raw_defects, list):
        raise ValueError("Field 'defects_vs_ref' must be a list")
    defects_vs_ref: list[dict[str, str]] = []
    for i, item in enumerate(raw_defects):
        if not isinstance(item, dict):
            raise ValueError(f"defects_vs_ref[{i}] must be a JSON object")
        cleaned: dict[str, str] = {}
        for dk in DEFECT_KEYS:
            if dk not in item:
                raise ValueError(f"defects_vs_ref[{i}] missing key '{dk}'")
            cleaned[dk] = _as_nonempty_str(item[dk], f"defects_vs_ref[{i}].{dk}")
        defects_vs_ref.append(cleaned)

    comparative_rationale = _as_nonempty_str(data["comparative_rationale"], "comparative_rationale")
    single_card_summary = _as_nonempty_str(data["single_card_summary"], "single_card_summary")

    return {
        "target_grade": target_grade,
        "ref_grade": ref_grade,
        "grade_delta": delta_i,
        "subgrades_est": subgrades_est,
        "defects_vs_ref": defects_vs_ref,
        "comparative_rationale": comparative_rationale,
        "single_card_summary": single_card_summary,
    }


def parse_vlm_json(text: str) -> dict[str, Any]:
    """Parse and validate a VLM completion string into the structured comparison dict."""
    objects = extract_json_objects(text)
    if not objects:
        raise ValueError("No valid JSON object found in VLM response")
    last_error: Exception | None = None
    for obj in objects:
        try:
            return validate_vlm_response(obj)
        except ValueError as exc:
            last_error = exc
    raise ValueError(f"Extracted JSON failed validation: {last_error}") from last_error


def _extract_assistant_content(response_json: dict[str, Any]) -> str:
    choices = response_json.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("VLM response missing 'choices'")
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        raise ValueError("VLM response missing 'choices[0].message'")
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
        return "\n".join(parts)
    raise ValueError(f"Unexpected VLM message content type: {type(content).__name__}")


def call_vlm_with_retries(
    session: requests.Session,
    record: dict[str, Any],
    sheet_data_url: str,
    corners_data_url: str,
    *,
    vlm_url: str = DEFAULT_VLM_URL,
    model: str = DEFAULT_MODEL,
    timeout: float = DEFAULT_TIMEOUT,
    max_retries: int = MAX_JSON_RETRIES,
    network_backoff_s: float = 0.0,
) -> tuple[dict[str, Any], int]:
    """Call the VLM endpoint and retry up to ``max_retries`` times at temperature 0.1 on bad JSON."""
    last_err: Exception | None = None
    total_attempts = 1 + max(0, max_retries)

    for attempt in range(total_attempts):
        temperature = INITIAL_TEMPERATURE if attempt == 0 else RETRY_TEMPERATURE
        payload = build_vlm_payload(
            record,
            sheet_data_url,
            corners_data_url,
            model=model,
            temperature=temperature,
        )
        try:
            resp = session.post(vlm_url, json=payload, timeout=timeout)
            resp.raise_for_status()
            body = resp.json()
            content = _extract_assistant_content(body)
            parsed = parse_vlm_json(content)
            return parsed, attempt + 1
        except requests.RequestException as exc:
            last_err = exc
            if attempt + 1 < total_attempts and network_backoff_s > 0:
                time.sleep(network_backoff_s * (attempt + 1))
        except (ValueError, KeyError, TypeError) as exc:
            last_err = exc

    raise RuntimeError(
        f"VLM failed after {total_attempts} attempt(s) for pair_id={record.get('pair_id')!r}: {last_err}"
    ) from last_err


def choose_ab_order(pair_id: str) -> bool:
    """Deterministically assign higher card to A (True) or B (False) using sha1(pair_id)."""
    digest = hashlib.sha1(pair_id.encode("utf-8")).digest()
    return (digest[0] & 1) == 0


def build_vlm_comparison_record(
    record: dict[str, Any],
    vlm_result: dict[str, Any],
    *,
    model: str,
    attempts: int,
) -> dict[str, Any]:
    """Assemble one output record for ``vlm_comparisons.jsonl``."""
    return {
        "pair_id": record["pair_id"],
        "card_key": record.get("card_key", ""),
        "split": record.get("split", "train"),
        "pair_type": record.get("pair_type", ""),
        "grade_delta": record.get("grade_delta", abs(int(record["ref"]["grade"]) - int(record["target"]["grade"]))),
        "alignment_ok": bool(record.get("alignment_ok", False)),
        "ref": record["ref"],
        "target": record["target"],
        "cv_metrics": record.get("cv_metrics") or {},
        "artifacts": record.get("artifacts") or {},
        "model": model,
        "attempts": attempts,
        "vlm": vlm_result,
    }


def build_lora_defect_rationale_record(
    record: dict[str, Any],
    vlm_result: dict[str, Any],
) -> dict[str, Any]:
    """Assemble one single-card grading + defect rationale record for ``lora_defect_rationale.jsonl``."""
    target = record.get("target") or {}
    artifacts = record.get("artifacts") or {}
    psa_grade = int(target["grade"])
    grade_label = PSA_TIER_LABELS[psa_grade]

    images: list[str] = []
    primary = artifacts.get("target_aligned") or target.get("front_path")
    if primary:
        images.append(str(primary))
    secondary = artifacts.get("corners_png") or target.get("back_path")
    if secondary and str(secondary) not in images:
        images.append(str(secondary))

    return {
        "pair_id": record["pair_id"],
        "card_key": record.get("card_key", ""),
        "split": record.get("split", "train"),
        "psa_grade": psa_grade,
        "grade_label": grade_label,
        "images": images,
        "prompt": LORA_RATIONALE_PROMPT,
        "response_json": {
            "psa_grade": psa_grade,
            "grade_label": grade_label,
            "subgrades": vlm_result["subgrades_est"],
            "defects": vlm_result["defects_vs_ref"],
            "summary": vlm_result["single_card_summary"],
        },
    }


def build_lora_pairwise_compare_record(
    record: dict[str, Any],
    vlm_result: dict[str, Any],
) -> dict[str, Any]:
    """Assemble one deterministic 50/50 A/B comparative record for ``lora_pairwise_compare.jsonl``."""
    pair_id = str(record["pair_id"])
    ref = record.get("ref") or {}
    target = record.get("target") or {}
    artifacts = record.get("artifacts") or {}

    ref_grade = int(ref["grade"])
    target_grade = int(target["grade"])
    ref_path = str(artifacts.get("ref_aligned") or ref.get("front_path") or "")
    target_path = str(artifacts.get("target_aligned") or target.get("front_path") or "")

    if ref_grade >= target_grade:
        higher_grade, higher_path = ref_grade, ref_path
        lower_grade, lower_path = target_grade, target_path
    else:
        higher_grade, higher_path = target_grade, target_path
        lower_grade, lower_path = ref_grade, ref_path

    higher_is_a = choose_ab_order(pair_id)
    if higher_is_a:
        higher_card = "A"
        lower_label = "B"
        grade_a, grade_b = higher_grade, lower_grade
        images = [higher_path, lower_path]
    else:
        higher_card = "B"
        lower_label = "A"
        grade_a, grade_b = lower_grade, higher_grade
        images = [lower_path, higher_path]

    grade_delta = abs(grade_a - grade_b)

    key_differences: list[str] = []
    for defect in vlm_result.get("defects_vs_ref") or []:
        area = defect.get("area", "condition")
        severity = defect.get("severity", "notable")
        location = defect.get("location", "card")
        desc = defect.get("description", "")
        key_differences.append(
            f"Card {lower_label} shows {severity} {area} wear ({location}): {desc}"
        )
    if not key_differences and vlm_result.get("comparative_rationale"):
        key_differences.append(str(vlm_result["comparative_rationale"]))

    return {
        "pair_id": pair_id,
        "card_key": record.get("card_key", ""),
        "split": record.get("split", "train"),
        "images": images,
        "prompt": LORA_PAIRWISE_PROMPT,
        "response_json": {
            "higher_card": higher_card,
            "grade_a": grade_a,
            "grade_b": grade_b,
            "grade_delta": grade_delta,
            "key_differences": key_differences,
        },
    }


def load_diffs(
    diffs_path: Path,
    *,
    include_unaligned: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    """Load eligible diff rows from ``cv_diffs.jsonl``."""
    eligible: list[dict[str, Any]] = []
    skipped_unaligned = 0
    with diffs_path.open("r", encoding="utf-8") as f:
        for line_no, raw in enumerate(f, 1):
            line = raw.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON at {diffs_path}:{line_no}: {exc}") from exc
            if not include_unaligned and not bool(rec.get("alignment_ok", False)):
                skipped_unaligned += 1
                continue
            eligible.append(rec)
    return eligible, skipped_unaligned


def load_existing_pair_ids(jsonl_path: Path) -> set[str]:
    """Read existing ``pair_id`` values from a JSONL file if it exists."""
    if not jsonl_path.exists():
        return set()
    seen: set[str] = set()
    with jsonl_path.open("r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            pid = obj.get("pair_id")
            if isinstance(pid, str) and pid:
                seen.add(pid)
    return seen


def load_existing_comparisons(jsonl_path: Path) -> dict[str, dict[str, Any]]:
    """Read existing comparison records keyed by ``pair_id`` for clean resume & backfill."""
    if not jsonl_path.exists():
        return {}
    existing: dict[str, dict[str, Any]] = {}
    with jsonl_path.open("r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            pid = obj.get("pair_id")
            if isinstance(pid, str) and pid:
                existing[pid] = obj
    return existing


def _append_jsonl_line(path: Path, record: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
        f.flush()


def _validate_record_images(record: dict[str, Any], diffs_dir: Path) -> tuple[Path, Path]:
    artifacts = record.get("artifacts") or {}
    sheet_path = resolve_artifact_path(artifacts.get("sheet_png"), diffs_dir)
    corners_path = resolve_artifact_path(artifacts.get("corners_png"), diffs_dir)
    if not sheet_path.exists():
        raise FileNotFoundError(f"Missing sheet_png for pair_id={record.get('pair_id')!r}: {sheet_path}")
    if not corners_path.exists():
        raise FileNotFoundError(f"Missing corners_png for pair_id={record.get('pair_id')!r}: {corners_path}")
    return sheet_path, corners_path


def run_pipeline(
    *,
    diffs_path: Path,
    out_dir: Path,
    vlm_url: str = DEFAULT_VLM_URL,
    model: str = DEFAULT_MODEL,
    workers: int = DEFAULT_WORKERS,
    max_pairs: int = 0,
    timeout: float = DEFAULT_TIMEOUT,
    include_unaligned: bool = False,
    dry_run: bool = False,
) -> dict[str, int]:
    """Run the VLM comparison and LoRA dataset export pipeline."""
    diffs_dir = diffs_path.resolve().parent
    eligible, skipped_unaligned = load_diffs(diffs_path, include_unaligned=include_unaligned)

    comparisons_path = out_dir / VLM_COMPARISONS_FILENAME
    rationale_path = out_dir / LORA_RATIONALE_FILENAME
    pairwise_path = out_dir / LORA_PAIRWISE_FILENAME

    existing_comparisons = load_existing_comparisons(comparisons_path)
    seen_comparisons = set(existing_comparisons.keys())
    seen_rationale = load_existing_pair_ids(rationale_path)
    seen_pairwise = load_existing_pair_ids(pairwise_path)

    # Backfill any LoRA records that were not flushed before an interrupted prior run
    backfilled = 0
    if not dry_run and existing_comparisons:
        out_dir.mkdir(parents=True, exist_ok=True)
        for pid, comp in existing_comparisons.items():
            vlm_res = comp.get("vlm")
            if not isinstance(vlm_res, dict):
                continue
            if pid not in seen_rationale:
                _append_jsonl_line(rationale_path, build_lora_defect_rationale_record(comp, vlm_res))
                seen_rationale.add(pid)
                backfilled += 1
            if pid not in seen_pairwise:
                _append_jsonl_line(pairwise_path, build_lora_pairwise_compare_record(comp, vlm_res))
                seen_pairwise.add(pid)
                backfilled += 1

    pending: list[dict[str, Any]] = []
    skipped_existing = 0
    seen_in_batch: set[str] = set()
    for rec in eligible:
        pid = str(rec.get("pair_id", ""))
        if not pid:
            continue
        if pid in seen_comparisons or pid in seen_in_batch:
            skipped_existing += 1
            continue
        seen_in_batch.add(pid)
        pending.append(rec)

    if max_pairs > 0:
        pending = pending[:max_pairs]

    stats: dict[str, int] = {
        "eligible": len(eligible),
        "skipped_unaligned": skipped_unaligned,
        "skipped_existing": skipped_existing,
        "pending": len(pending),
        "processed": 0,
        "validated": 0,
        "backfilled": backfilled,
        "failed": 0,
    }

    if dry_run:
        for rec in pending:
            try:
                sheet_path, corners_path = _validate_record_images(rec, diffs_dir)
                _ = encode_image_data_url(sheet_path, max_side=SHEET_MAX_SIDE)
                _ = encode_image_data_url(corners_path, max_side=CORNERS_MAX_SIDE)
                _ = build_comparison_prompt(rec)
                stats["validated"] += 1
            except Exception as exc:
                stats["failed"] += 1
                print(f"[dry-run][ERROR] pair_id={rec.get('pair_id')!r}: {exc}", file=sys.stderr, flush=True)
        return stats

    out_dir.mkdir(parents=True, exist_ok=True)
    if not pending:
        return stats

    write_lock = threading.Lock()
    thread_local = threading.local()
    created_sessions: list[requests.Session] = []
    sessions_lock = threading.Lock()

    def _get_session() -> requests.Session:
        sess = getattr(thread_local, "session", None)
        if sess is None:
            sess = requests.Session()
            thread_local.session = sess
            with sessions_lock:
                created_sessions.append(sess)
        return sess

    def _process_one(rec: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], int]:
        sheet_path, corners_path = _validate_record_images(rec, diffs_dir)
        sheet_url = encode_image_data_url(sheet_path, max_side=SHEET_MAX_SIDE)
        corners_url = encode_image_data_url(corners_path, max_side=CORNERS_MAX_SIDE)
        session = _get_session()
        vlm_result, attempts = call_vlm_with_retries(
            session,
            rec,
            sheet_url,
            corners_url,
            vlm_url=vlm_url,
            model=model,
            timeout=timeout,
        )
        return rec, vlm_result, attempts

    def _record_success(rec: dict[str, Any], vlm_result: dict[str, Any], attempts: int) -> None:
        pid = str(rec["pair_id"])
        comp_rec = build_vlm_comparison_record(rec, vlm_result, model=model, attempts=attempts)
        rationale_rec = build_lora_defect_rationale_record(rec, vlm_result)
        pairwise_rec = build_lora_pairwise_compare_record(rec, vlm_result)
        with write_lock:
            if pid not in seen_comparisons:
                _append_jsonl_line(comparisons_path, comp_rec)
                seen_comparisons.add(pid)
            if pid not in seen_rationale:
                _append_jsonl_line(rationale_path, rationale_rec)
                seen_rationale.add(pid)
            if pid not in seen_pairwise:
                _append_jsonl_line(pairwise_path, pairwise_rec)
                seen_pairwise.add(pid)
            stats["processed"] += 1

    try:
        effective_workers = max(1, int(workers))
        if effective_workers == 1:
            for rec in pending:
                try:
                    done_rec, vlm_res, attempts = _process_one(rec)
                    _record_success(done_rec, vlm_res, attempts)
                except Exception as exc:
                    stats["failed"] += 1
                    print(f"[ERROR] pair_id={rec.get('pair_id')!r}: {exc}", file=sys.stderr, flush=True)
        else:
            with ThreadPoolExecutor(max_workers=effective_workers) as pool:
                future_to_rec = {pool.submit(_process_one, rec): rec for rec in pending}
                for fut in as_completed(future_to_rec):
                    rec = future_to_rec[fut]
                    try:
                        done_rec, vlm_res, attempts = fut.result()
                        _record_success(done_rec, vlm_res, attempts)
                    except Exception as exc:
                        stats["failed"] += 1
                        print(f"[ERROR] pair_id={rec.get('pair_id')!r}: {exc}", file=sys.stderr, flush=True)
    finally:
        for sess in created_sessions:
            try:
                sess.close()
            except Exception:
                pass

    return stats


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run local VLM comparisons on cv_diffs.jsonl and export LoRA datasets."
    )
    parser.add_argument("--diffs", type=Path, required=True, help="Path to cv_diffs.jsonl")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for JSONL files")
    parser.add_argument("--vlm-url", default=DEFAULT_VLM_URL, help="OpenAI-compatible chat completions URL")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Served VLM model name")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="Concurrent VLM worker threads")
    parser.add_argument("--max-pairs", type=int, default=0, help="Maximum pending pairs to process (0 = all)")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="Per-request HTTP timeout in seconds")
    parser.add_argument(
        "--include-unaligned",
        action="store_true",
        help="Include pairs where alignment_ok is False",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate inputs, images, and prompts without calling the VLM",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    stats = run_pipeline(
        diffs_path=args.diffs,
        out_dir=args.out_dir,
        vlm_url=args.vlm_url,
        model=args.model,
        workers=args.workers,
        max_pairs=args.max_pairs,
        timeout=args.timeout,
        include_unaligned=args.include_unaligned,
        dry_run=args.dry_run,
    )
    print(json.dumps(stats, indent=2), flush=True)
    return 1 if stats["failed"] > 0 and stats["processed"] == 0 and not args.dry_run else 0


if __name__ == "__main__":
    raise SystemExit(main())
