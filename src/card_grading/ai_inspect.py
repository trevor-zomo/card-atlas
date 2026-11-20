"""AI Deep Inspect, Automated Variation Verifier, and Probabilistic Expected Value (EV) Engine.

Provides four composable capabilities for the trading card grading pipeline:

1. **Probabilistic Grade Distribution & EV Engine** (fully offline, works on every card):
   ``estimate_grade_distribution`` and ``compute_grading_ev`` produce calibrated PSA 6..10
   probabilities, conservative missing-grade price interpolation, expected net grading EV,
   profitability/downside risk metrics, and actionable next-step recommendations.

2. **Multi-Crop Pro-Grader Inspection Packet Builder**:
   ``build_corner_crops`` and ``build_inspection_images`` prepare full-card images plus four
   magnified corner loupe crops (and optional raking-light surface photos) for VLM review.

3. **Provider-Agnostic VLM Deep Inspector & Variation Verifier** (pure stdlib HTTP):
   ``deep_inspect_card`` queries OpenAI-compatible servers (vLLM, mlx_vlm, Ollama, LM Studio,
   OpenAI), Anthropic, or Google Gemini for structured defect/grade/variation analysis, with
   an automatic deterministic OpenCV surface pre-scan fallback (``quick_surface_prescan``).

4. **Persistent SQLite Inspection Store**:
   ``InspectionStore`` persists inspection reports in ``<library>/ai_inspections.sqlite``
   (WAL mode), keyed by ``card_id`` with image-fingerprint invalidation, and ``summary_fields``
   exposes compact EV/AI metadata ready for ``/api/state``.
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageOps

from card_grading import capture, condition, identify, pricedb, prices, rarity

DB_FILE = "ai_inspections.sqlite"

GRADE_INTS: tuple[int, ...] = (6, 7, 8, 9, 10)
GRADE_KEYS: tuple[str, ...] = ("6", "7", "8", "9", "10")

DEFECT_TYPES: tuple[str, ...] = (
    "crease",
    "surface_scratch",
    "wax_stain",
    "print_defect",
    "edge_chipping",
    "corner_wear",
    "toning",
    "off_center",
    "other",
)
DEFECT_SEVERITIES: tuple[str, ...] = ("minor", "moderate", "major")
VARIATION_STATUSES: tuple[str, ...] = (
    "confirmed_error",
    "corrected_standard",
    "inconclusive",
    "not_applicable",
)
RECOMMENDED_ACTIONS: tuple[str, ...] = (
    "submit_now",
    "ai_inspect_first",
    "rescan_600",
    "inspect_in_hand",
    "sell_raw",
    "hold_pc",
)
PROVIDERS: tuple[str, ...] = ("openai_compat", "anthropic", "gemini")

DEFAULT_MODELS: dict[str, str] = {
    "openai_compat": identify.DEFAULT_MODEL,
    "anthropic": "claude-sonnet-4-20250514",
    "gemini": "gemini-2.5-flash",
}
DEFAULT_REQUEST_TIMEOUT = 120

_DEFECT_TYPE_ALIASES: dict[str, str] = {
    "crease": "crease",
    "wrinkle": "crease",
    "fold": "crease",
    "bend": "crease",
    "surface_scratch": "surface_scratch",
    "scratch": "surface_scratch",
    "scratches": "surface_scratch",
    "scuff": "surface_scratch",
    "indent": "surface_scratch",
    "wax_stain": "wax_stain",
    "stain": "wax_stain",
    "wax": "wax_stain",
    "gum_stain": "wax_stain",
    "print_defect": "print_defect",
    "print": "print_defect",
    "print_line": "print_defect",
    "fisheye": "print_defect",
    "snow": "print_defect",
    "misregistration": "print_defect",
    "edge_chipping": "edge_chipping",
    "chipping": "edge_chipping",
    "edge_wear": "edge_chipping",
    "edge": "edge_chipping",
    "corner_wear": "corner_wear",
    "corner": "corner_wear",
    "corners": "corner_wear",
    "ding": "corner_wear",
    "toning": "toning",
    "discoloration": "toning",
    "discolouration": "toning",
    "yellowing": "toning",
    "off_center": "off_center",
    "centering": "off_center",
    "oc": "off_center",
    "other": "other",
}

_SEVERITY_ALIASES: dict[str, str] = {
    "minor": "minor",
    "light": "minor",
    "slight": "minor",
    "low": "minor",
    "faint": "minor",
    "moderate": "moderate",
    "medium": "moderate",
    "mod": "moderate",
    "noticeable": "moderate",
    "major": "major",
    "severe": "major",
    "heavy": "major",
    "high": "major",
    "significant": "major",
}

_INSPECTION_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS inspections (
    card_id TEXT PRIMARY KEY,
    image_fingerprint TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT '',
    inspected_at TEXT NOT NULL DEFAULT '',
    report_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_inspections_mode ON inspections (mode);
"""


class AiInspectError(Exception):
    """Raised when AI inspection cannot be completed or an invalid request is made."""


# ---- Safe parsing & probability utilities ----


def _parse_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(float(value)) else None
    text = str(value).strip().lstrip("$").replace(",", "")
    if not text:
        return None
    try:
        parsed = float(text)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def _parse_int(value: object) -> int | None:
    parsed = _parse_float(value)
    if parsed is None:
        return None
    return int(round(parsed))


def _parse_price(card: dict, column: str, *, allow_zero: bool = False) -> float | None:
    raw = card.get(column)
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).strip()
    if not text:
        return None
    amount = pricedb.parse_amount(text, allow_zero=allow_zero)
    if not amount:
        return None
    val = float(amount)
    if not allow_zero and val <= 0:
        return None
    return val


def _parse_year(card: dict) -> int | None:
    text = str(card.get("year") or "").strip()
    if text.isdigit() and len(text) == 4:
        return int(text)
    match = re.search(r"\b((?:18|19|20)\d\d)\b", text)
    return int(match.group(1)) if match else None


def _get_variation_hint(card: dict) -> str:
    """Return a card's variation/error inspection hint, if any."""
    direct = str(card.get("variation_hint") or "").strip()
    if direct:
        return direct
    enrich = getattr(rarity, "enrich_card", None)
    if callable(enrich):
        try:
            enriched = enrich(card)
            if isinstance(enriched, dict) and str(enriched.get("variation_hint") or "").strip():
                return str(enriched["variation_hint"]).strip()
        except Exception:
            pass
    try:
        return rarity.variation_hint(card)
    except Exception:
        return ""


def _normalize_probs(weights: dict[int, float] | dict[str, float]) -> dict[str, float]:
    """Normalize grade weights over ``6..10`` into 3-decimal floats summing cleanly to ``1.000``."""
    raw = []
    for g in GRADE_INTS:
        val = weights.get(g) if g in weights else weights.get(str(g), 0.0)
        num = _parse_float(val)
        raw.append(max(0.0, num if num is not None else 0.0))

    total = sum(raw)
    if total <= 0.0:
        raw = [0.22, 0.30, 0.30, 0.15, 0.03]
        total = sum(raw)

    scaled = [v / total * 1000.0 for v in raw]
    floors = [int(math.floor(x)) for x in scaled]
    remainder = 1000 - sum(floors)
    if remainder > 0:
        order = sorted(range(len(scaled)), key=lambda i: (scaled[i] - floors[i], -i), reverse=True)
        for idx in order[:remainder]:
            floors[idx] += 1
    elif remainder < 0:
        order = sorted(range(len(scaled)), key=lambda i: (scaled[i] - floors[i], i))
        for idx in order[: -remainder]:
            if floors[idx] > 0:
                floors[idx] -= 1

    return {str(g): round(ticks / 1000.0, 3) for g, ticks in zip(GRADE_INTS, floors, strict=True)}


def _expected_grade(probs: dict[int, float] | dict[str, float]) -> float:
    return sum(g * float(probs.get(g, probs.get(str(g), 0.0))) for g in GRADE_INTS)


def _shift_weights_down(weights: dict[int, float], steps: float) -> dict[int, float]:
    """Shift probability mass downward by ``steps`` grades (flooring mass into grade 6)."""
    if steps <= 0:
        return dict(weights)
    whole = int(math.floor(steps))
    frac = steps - whole
    shifted: dict[int, float] = dict.fromkeys(GRADE_INTS, 0.0)
    for g in GRADE_INTS:
        mass = max(0.0, float(weights.get(g, 0.0)))
        if mass <= 0:
            continue
        lo_target = max(6, g - whole)
        hi_target = max(6, g - whole - 1)
        shifted[lo_target] += mass * (1.0 - frac)
        shifted[hi_target] += mass * frac
    return shifted


def _cap_grade_prob(weights: dict[int, float], grade: int, max_prob: float) -> dict[int, float]:
    """Cap ``P(grade)`` at ``max_prob``, redistributing excess conservatively downward."""
    total = sum(max(0.0, v) for v in weights.values())
    if total <= 0:
        return dict(weights)
    probs = {g: max(0.0, weights.get(g, 0.0)) / total for g in GRADE_INTS}
    cur = probs[grade]
    if cur <= max_prob:
        return probs
    excess = cur - max_prob
    probs[grade] = max_prob
    if grade == 10:
        probs[9] += excess * 0.70
        probs[8] += excess * 0.30
    elif grade == 9:
        probs[8] += excess * 0.70
        probs[7] += excess * 0.30
    elif grade == 8:
        probs[7] += excess * 0.65
        probs[6] += excess * 0.35
    elif grade == 7:
        probs[6] += excess
    return probs


def _cap_above_grade(weights: dict[int, float], max_grade: int, *, split_lower: float = 0.0) -> dict[int, float]:
    """Zero out probability above ``max_grade``, folding excess mass into ``max_grade`` (and below)."""
    out = {g: max(0.0, float(weights.get(g, 0.0))) for g in GRADE_INTS}
    excess = 0.0
    for g in GRADE_INTS:
        if g > max_grade:
            excess += out[g]
            out[g] = 0.0
    if excess > 0:
        if split_lower > 0 and max_grade > 6:
            out[max_grade] += excess * (1.0 - split_lower)
            out[max_grade - 1] += excess * split_lower
        else:
            out[max_grade] += excess
    return out


# ---- 1. Probabilistic Grade Distribution & EV Engine ----


def _era_prior(year: int | None) -> dict[int, float]:
    if year is None:
        return {6: 0.18, 7: 0.27, 8: 0.32, 9: 0.19, 10: 0.04}
    if year < 1970:
        return {6: 0.45, 7: 0.35, 8: 0.16, 9: 0.035, 10: 0.005}
    if year < 1980:
        return {6: 0.28, 7: 0.35, 8: 0.26, 9: 0.098, 10: 0.012}
    if year < 1990:
        return {6: 0.15, 7: 0.27, 8: 0.35, 9: 0.19, 10: 0.04}
    if year < 2000:
        return {6: 0.10, 7: 0.20, 8: 0.34, 9: 0.27, 10: 0.09}
    return {6: 0.08, 7: 0.16, 8: 0.31, 9: 0.32, 10: 0.13}


def _centering_likelihood(cw: float) -> dict[int, float]:
    like: dict[int, float] = {}
    for g in GRADE_INTS:
        limit = float(prices.CENTRING_LIMITS[g])
        if g == 10:
            if cw <= 55.0:
                like[g] = 1.85
            elif cw <= 58.0:
                like[g] = 1.15
            elif cw <= 60.0:
                like[g] = 0.50
            elif cw <= 62.0:
                like[g] = 0.08
            else:
                like[g] = 0.002
        elif g == 6:
            if cw > 78.0:
                like[g] = 5.0
            elif cw > 74.0:
                like[g] = 2.4
            elif cw > 70.0:
                like[g] = 1.4
            else:
                like[g] = 0.9
        else:
            if cw <= limit - 2.0:
                like[g] = 1.25
            elif cw <= limit:
                like[g] = 0.80
            elif cw <= limit + 2.5:
                like[g] = 0.18
            else:
                like[g] = 0.01
    return like


def _condition_likelihood(cond_cap: int, wear: float | None, marks: float | None) -> dict[int, float]:
    like: dict[int, float] = {}
    if cond_cap <= 5:
        like = {6: 6.0, 7: 0.15, 8: 0.01, 9: 0.0, 10: 0.0}
    elif cond_cap == 6:
        like = {6: 3.4, 7: 0.45, 8: 0.04, 9: 0.0, 10: 0.0}
    else:
        for g in GRADE_INTS:
            delta = g - cond_cap
            if delta >= 2:
                like[g] = 0.008
            elif delta == 1:
                like[g] = 0.12
            elif delta == 0:
                like[g] = 2.2
            elif delta == -1:
                like[g] = 1.45
            elif delta == -2:
                like[g] = 0.45
            else:
                like[g] = 0.14

    if wear is not None:
        if wear <= 0.06:
            like[10] *= 1.45
            like[9] *= 1.15
        elif wear <= 0.10:
            like[10] *= 1.10
            like[9] *= 1.05
        elif wear > 0.30:
            like[6] *= 2.0
            like[8] *= 0.25
            like[9] *= 0.03
            like[10] = 0.0
        elif wear > 0.20:
            like[7] *= 1.35
            like[9] *= 0.25
            like[10] *= 0.02

    if marks is not None:
        if marks <= 0.02:
            like[10] *= 1.25
            like[9] *= 1.10
        elif marks >= 0.35:
            like[6] *= 2.0
            like[8] *= 0.30
            like[9] *= 0.05
            like[10] = 0.0
        elif marks >= 0.20:
            like[9] *= 0.25
            like[10] *= 0.02
    return like


def _infer_condition_cap(cond_g: int | None, wear: float | None, marks: float | None) -> int | None:
    if cond_g is not None:
        return cond_g
    caps: list[int] = []
    if wear is not None:
        wear_cap = next((g for g, lim in condition.CORNER_LIMITS.items() if wear <= lim), 4)
        caps.append(wear_cap)
    if marks is not None:
        mark_cap = next((g for g, lim in condition.CORNER_MARK_LIMITS.items() if marks <= lim), 6)
        caps.append(mark_cap)
    return min(caps) if caps else None


def _parse_grade_probs_dict(raw: object) -> dict[int, float] | None:
    if not isinstance(raw, dict):
        return None
    parsed: dict[int, float] = {}
    total = 0.0
    for g in GRADE_INTS:
        val = raw.get(str(g)) if str(g) in raw else raw.get(g)
        num = _parse_float(val)
        clamped = max(0.0, num) if num is not None else 0.0
        parsed[g] = clamped
        total += clamped
    if total <= 0.0:
        return None
    return {g: parsed[g] / total for g in GRADE_INTS}


def _subscore_distribution(ai_report: dict) -> dict[int, float] | None:
    scores = []
    for key in ("surface_score", "corners_score", "edges_score", "centering_eye_appeal"):
        val = _parse_float(ai_report.get(key))
        if val is not None:
            scores.append(max(1.0, min(10.0, val)))
    if not scores:
        return None
    # PSA grading is bottlenecked by the weakest sub-grade, tempered slightly by overall eye appeal
    weakest = min(scores)
    mean_score = sum(scores) / len(scores)
    center = 0.65 * weakest + 0.35 * mean_score
    weights: dict[int, float] = {}
    for g in GRADE_INTS:
        if center <= 6.0 and g == 6:
            weights[g] = 1.0
        else:
            weights[g] = math.exp(-0.5 * ((g - center) / 0.85) ** 2)
    if weakest <= 6.0:
        weights = _cap_above_grade(weights, 7, split_lower=0.75)
    total = sum(weights.values()) or 1.0
    return {g: weights[g] / total for g in GRADE_INTS}


def _apply_ai_defects(
    weights: dict[int, float],
    defects: list[dict],
    *,
    det_mean: float,
    already_shifted_by_probs: bool,
) -> dict[int, float]:
    """Apply physical PSA defect caps and severity shifts to grade probabilities."""
    if not defects:
        return weights

    out = dict(weights)
    shifts: list[float] = []
    hard_cap_above: int | None = None
    split_lower = 0.0
    p10_cap: float | None = None
    p9_cap: float | None = None

    for item in defects:
        if not isinstance(item, dict):
            continue
        dtype = _DEFECT_TYPE_ALIASES.get(str(item.get("type") or "").strip().lower(), "other")
        sev = _SEVERITY_ALIASES.get(str(item.get("severity") or "").strip().lower(), "minor")

        if dtype == "crease":
            if sev == "major":
                hard_cap_above = min(hard_cap_above, 6) if hard_cap_above is not None else 6
                shifts.append(3.0)
            elif sev == "moderate":
                hard_cap_above = min(hard_cap_above, 7) if hard_cap_above is not None else 7
                split_lower = max(split_lower, 0.72)
                shifts.append(2.2)
            else:
                hard_cap_above = min(hard_cap_above, 7) if hard_cap_above is not None else 7
                split_lower = max(split_lower, 0.45)
                shifts.append(1.5)
        elif dtype in ("surface_scratch", "wax_stain"):
            if sev == "major":
                shifts.append(2.1)
                p10_cap = 0.0
                p9_cap = min(p9_cap, 0.01) if p9_cap is not None else 0.01
            elif sev == "moderate":
                shifts.append(1.5)
                p10_cap = 0.0
            else:
                shifts.append(0.55)
                p10_cap = min(p10_cap, 0.05) if p10_cap is not None else 0.05
        elif dtype in ("corner_wear", "edge_chipping"):
            if sev == "major":
                shifts.append(1.8)
                p10_cap = 0.0
                p9_cap = min(p9_cap, 0.02) if p9_cap is not None else 0.02
            elif sev == "moderate":
                shifts.append(1.0)
                p10_cap = 0.0
            else:
                shifts.append(0.35)
                p10_cap = min(p10_cap, 0.08) if p10_cap is not None else 0.08
        else:  # print_defect, toning, off_center, other
            if sev == "major":
                shifts.append(1.5)
                p10_cap = 0.0
            elif sev == "moderate":
                shifts.append(0.8)
                p10_cap = min(p10_cap, 0.03) if p10_cap is not None else 0.03
            else:
                shifts.append(0.25)
                p10_cap = min(p10_cap, 0.12) if p10_cap is not None else 0.12

    if shifts:
        shifts.sort(reverse=True)
        total_shift = min(3.0, shifts[0] + 0.35 * sum(shifts[1:]))
        if already_shifted_by_probs:
            cur_mean = _expected_grade(out)
            target_mean = max(6.0, det_mean - total_shift)
            needed_shift = max(0.0, cur_mean - target_mean)
            if needed_shift > 0.05:
                out = _shift_weights_down(out, needed_shift)
        else:
            out = _shift_weights_down(out, total_shift)

    if hard_cap_above is not None:
        out = _cap_above_grade(out, hard_cap_above, split_lower=split_lower)
    if p9_cap is not None:
        out = _cap_grade_prob(out, 9, p9_cap)
    if p10_cap is not None:
        out = _cap_grade_prob(out, 10, p10_cap)
    return out


def estimate_grade_distribution(card: dict, ai_report: dict | None = None) -> dict[str, float]:
    """Estimate calibrated PSA 6..10 grade probabilities from scan metrics and optional AI report.

    Keys are ``"6"``, ``"7"``, ``"8"``, ``"9"``, ``"10"`` (with ``"6"`` capturing PSA 6 and below),
    returning floats rounded to 3 decimal places summing to ``1.000``.
    """
    row = card if isinstance(card, dict) else {}
    year = _parse_year(row)
    cw = _parse_float(row.get("centering_worst"))
    cond_g = prices.condition_grade(row)
    wear = _parse_float(row.get("corner_wear"))
    marks = _parse_float(row.get("border_marks"))
    dpi = _parse_float(row.get("dpi"))
    own_g = _parse_int(row.get("own_grade"))
    if own_g is not None and not (1 <= own_g <= 10):
        own_g = None
    cut_off = capture.is_cut_off(row)

    weights = _era_prior(year)

    if cw is not None:
        c_like = _centering_likelihood(cw)
        weights = {g: weights[g] * c_like[g] for g in GRADE_INTS}

    cond_cap = _infer_condition_cap(cond_g, wear, marks)
    if cond_cap is not None:
        cond_like = _condition_likelihood(cond_cap, wear, marks)
        weights = {g: weights[g] * cond_like[g] for g in GRADE_INTS}

    if own_g is not None:
        if own_g <= 5:
            own_like = {6: 100.0, 7: 0.15, 8: 0.0, 9: 0.0, 10: 0.0}
        elif own_g == 6:
            own_like = {6: 25.0, 7: 0.6, 8: 0.04, 9: 0.0, 10: 0.0}
        else:
            own_like = {g: math.exp(-0.5 * ((g - own_g) / 0.72) ** 2) for g in GRADE_INTS}
        weights = {g: weights[g] * own_like[g] for g in GRADE_INTS}

    total_det = sum(weights.values())
    if total_det <= 0:
        weights = _era_prior(year)
        total_det = sum(weights.values())
    det_probs = {g: weights[g] / total_det for g in GRADE_INTS}
    det_mean = _expected_grade(det_probs)

    # Blend with AI inspection report when available
    blended = dict(det_probs)
    if isinstance(ai_report, dict) and ai_report:
        mode = str(ai_report.get("mode") or "vlm").strip().lower()
        sub_probs = _subscore_distribution(ai_report)
        has_raw_vlm = ai_report.get("raw_vlm_grade_probs") is not None
        if has_raw_vlm:
            ai_probs = _parse_grade_probs_dict(ai_report.get("raw_vlm_grade_probs"))
        elif mode == "offline_cv" and (sub_probs is not None or ai_report.get("defects")):
            # Avoid re-blending an offline_cv report's already-calibrated grade_probs
            ai_probs = None
        else:
            ai_probs = _parse_grade_probs_dict(ai_report.get("grade_probs"))

        if ai_probs is not None:
            w_ai = 0.35 if mode == "offline_cv" else 0.65
            blended = {g: (1.0 - w_ai) * det_probs[g] + w_ai * ai_probs[g] for g in GRADE_INTS}
            if sub_probs is not None and mode != "offline_cv":
                blended = {g: 0.85 * blended[g] + 0.15 * sub_probs[g] for g in GRADE_INTS}
        elif sub_probs is not None:
            w_sub = 0.35 if mode == "offline_cv" else 0.55
            blended = {g: (1.0 - w_sub) * det_probs[g] + w_sub * sub_probs[g] for g in GRADE_INTS}

        # Preserve hard geometric centering limits even if VLM was overly optimistic
        if cw is not None:
            for g in (10, 9, 8):
                limit = float(prices.CENTRING_LIMITS[g])
                if cw > limit + 3.0:
                    blended = _cap_grade_prob(blended, g, 0.02)

        defects = ai_report.get("defects")
        if isinstance(defects, list) and defects:
            blended = _apply_ai_defects(
                blended,
                defects,
                det_mean=det_mean,
                already_shifted_by_probs=(ai_probs is not None or sub_probs is not None),
            )

    # Low-DPI (e.g., 300 dpi) conservative PSA 10 cap: micro-flaws are invisible below FINE_DPI
    if dpi is not None and dpi < condition.FINE_DPI and own_g != 10:
        max_p10 = 0.03 if (year is not None and year < prices.OLDER_BEFORE_YEAR) else 0.05
        blended = _cap_grade_prob(blended, 10, max_p10)
    elif cut_off and own_g != 10:
        blended = _cap_grade_prob(blended, 10, 0.05)

    # Pre-1980 cards at 600 dpi still face steep PSA 10 population friction
    if year is not None and year < prices.OLDER_BEFORE_YEAR and own_g != 10:
        has_vlm = isinstance(ai_report, dict) and str(ai_report.get("mode") or "") == "vlm"
        blended = _cap_grade_prob(blended, 10, 0.20 if has_vlm else 0.12)

    return _normalize_probs(blended)


def interpolate_grade_prices(card: dict) -> tuple[dict[str, float | None], list[str]]:
    """Resolve PSA 6..10 prices with safe, conservative log-convex interpolation for missing grades.

    Returns ``(grade_prices, interpolated_grades)`` where ``interpolated_grades`` lists the
    string grade keys (e.g. ``["6", "7", "8"]``) that were estimated rather than observed.
    If no graded price exists on the card, returns all ``None`` and an empty list.
    """
    row = card if isinstance(card, dict) else {}
    observed: dict[int, float] = {}
    for g in GRADE_INTS:
        val = _parse_price(row, prices.GRADED_FIELDS[g], allow_zero=False)
        if val is not None:
            observed[g] = val

    if not observed:
        return dict.fromkeys(GRADE_KEYS, None), []

    raw_val = _parse_price(row, "price_ungraded", allow_zero=True)
    if raw_val is None:
        raw_val = _parse_price(row, "value", allow_zero=True)
    raw_anchor = raw_val if (raw_val is not None and raw_val > 0) else 0.0

    year = _parse_year(row)
    is_vintage = year is not None and year < prices.OLDER_BEFORE_YEAR
    # Conservative downward step ratios between adjacent PSA grades
    down_step: dict[int, float] = {
        10: 0.22,
        9: 0.20 if is_vintage else 0.30,
        8: 0.45,
        7: 0.55,
    }
    # Conservative upward extrapolation ratios when higher grades lack comps
    up_step: dict[int, float] = {
        6: 1.35,
        7: 1.40,
        8: 1.50,
        9: 1.75,
    }

    resolved: dict[int, float] = dict(observed)
    interpolated: list[str] = []
    obs_grades = sorted(observed)

    for g in GRADE_INTS:
        if g in observed:
            continue
        interpolated.append(str(g))
        lower_obs = [k for k in obs_grades if k < g]
        higher_obs = [k for k in obs_grades if k > g]

        if lower_obs and higher_obs:
            lo = lower_obs[-1]
            hi = higher_obs[0]
            p_lo, p_hi = observed[lo], observed[hi]
            t = (g - lo) / (hi - lo)
            if p_hi > p_lo > 0:
                est = p_lo * ((p_hi / p_lo) ** (t ** 1.15))
            else:
                est = p_lo + (p_hi - p_lo) * t
        elif higher_obs:
            hi = higher_obs[0]
            p_hi = observed[hi]
            factor = 1.0
            for step_g in range(hi, g, -1):
                factor *= down_step[step_g]
            p_decay = p_hi * factor
            if raw_anchor > 0 and p_hi > raw_anchor:
                t = (g - 5.0) / (hi - 5.0)
                p_log = raw_anchor * ((p_hi / raw_anchor) ** (t ** 1.35))
                est = min(p_decay, p_log)
            else:
                est = p_decay
            # Floor conservatively near raw value (bounded above by the observed higher grade)
            if raw_anchor > 0:
                est = max(est, min(raw_anchor, p_hi))
        else:
            lo = lower_obs[-1]
            p_lo = observed[lo]
            factor = 1.0
            for step_g in range(lo, g):
                factor *= up_step[step_g]
            est = p_lo * factor

        resolved[g] = round(max(0.0, est), 2)

    # Keep interpolated values monotonic relative to lower neighbors without altering observed comps
    for g in GRADE_INTS[1:]:
        if str(g) in interpolated and resolved[g] < resolved[g - 1]:
            resolved[g] = resolved[g - 1]

    return {str(g): resolved[g] for g in GRADE_INTS}, interpolated


def _choose_action(
    card: dict,
    *,
    grade_probs: dict[str, float],
    most_likely_grade: int,
    expected_graded_value: float | None,
    raw_value: float | None,
    grading_fee: float,
    expected_net_ev: float | None,
    prob_profitable: float,
    downside_risk: float,
    interpolated_grades: list[str],
    ai_report: dict | None,
) -> tuple[str, str]:
    dpi = _parse_float(card.get("dpi"))
    own_g = _parse_int(card.get("own_grade"))
    scan_g = prices.scan_grade(card)
    cent_g = prices.centring_grade(card)
    psa9 = _parse_price(card, "price_psa9", allow_zero=False) or 0.0
    psa10 = _parse_price(card, "price_psa10", allow_zero=False) or 0.0
    dearest = _parse_price(card, "price_dearest", allow_zero=False) or 0.0

    var_hint = _get_variation_hint(card)
    tags = set(rarity.scarcity_tags(card)) if isinstance(card, dict) else set()
    pc_worthy = bool(tags & {rarity.TAG_HOF, rarity.TAG_ROOKIE, rarity.TAG_HIGH_SERIES_SP, rarity.TAG_ICON})

    has_vlm = isinstance(ai_report, dict) and str(ai_report.get("mode") or "") == "vlm"
    var_status = str(ai_report.get("variation_status") or "") if isinstance(ai_report, dict) else ""
    defects = ai_report.get("defects") if isinstance(ai_report, dict) else []
    has_major_defect = isinstance(defects, list) and any(
        isinstance(d, dict) and _SEVERITY_ALIASES.get(str(d.get("severity") or "").lower(), "") == "major"
        for d in defects
    )
    unresolved_variation = bool(var_hint) and var_status not in ("confirmed_error", "corrected_standard")

    # 1. No graded comps available
    if expected_net_ev is None or expected_graded_value is None:
        if unresolved_variation and not has_vlm:
            return "ai_inspect_first", "Known variation/error hint without graded comps; run AI inspect to verify."
        if raw_value is not None and raw_value >= 15.0:
            return (
                "inspect_in_hand",
                f"Valuable raw card (${raw_value:,.2f}) lacks graded comps; inspect in hand and check sold listings.",
            )
        if pc_worthy:
            return "hold_pc", "Collector card missing graded comps; hold in PC or research sold listings."
        if raw_value is not None and raw_value >= 5.0:
            return "sell_raw", f"No graded comps available; raw value (${raw_value:,.2f}) favors selling raw."
        return "hold_pc", "No graded price comps available; keep in PC or bulk until comps are added."

    # 2. Low-DPI high-upside candidate should be rescanned at 600 dpi first
    high_upside = psa9 >= 75.0 or psa10 >= 150.0 or expected_net_ev >= 15.0
    sharp_enough = (scan_g is None or scan_g >= 8) and (cent_g is None or cent_g >= 8)
    if (
        dpi is not None
        and dpi < condition.FINE_DPI
        and own_g is None
        and not has_major_defect
        and sharp_enough
        and high_upside
        and (expected_net_ev > -5.0 or psa9 >= 125.0)
    ):
        return (
            "rescan_600",
            f"Scanned at {dpi:.0f} dpi with strong upside (EV {expected_net_ev:+.2f}); rescan at 600 dpi to verify "
            "corners and surface before submitting.",
        )

    # 3. Unresolved variation/error with VLM not yet run
    if unresolved_variation and not has_vlm and (expected_net_ev >= -5.0 or dearest >= 10.0):
        return "ai_inspect_first", "Known variation/error candidate; run AI inspection to verify before deciding."

    # 4. Clearly negative EV
    if expected_net_ev < 0.0:
        # Sharp high-upside card that is barely negative before AI surface confirmation
        if (
            not has_vlm
            and not has_major_defect
            and expected_net_ev >= -10.0
            and sharp_enough
            and (psa9 >= 100.0 or psa10 >= 250.0)
            and prob_profitable >= 0.25
        ):
            return (
                "ai_inspect_first",
                f"Borderline EV ({expected_net_ev:+.2f}) with large high-grade upside; run AI inspect to check "
                "surface before passing.",
            )
        if has_vlm and expected_net_ev >= -5.0 and prob_profitable >= 0.35:
            return (
                "inspect_in_hand",
                f"Near break-even EV ({expected_net_ev:+.2f}, {prob_profitable:.0%} profitable); inspect in hand "
                "under raking light before deciding.",
            )
        if (raw_value is None or raw_value < 1.0) and pc_worthy:
            return (
                "hold_pc",
                f"Negative grading EV ({expected_net_ev:+.2f}) on a low-raw collector card; hold for PC.",
            )
        return (
            "sell_raw",
            f"Negative expected grading EV ({expected_net_ev:+.2f}, {prob_profitable:.0%} profitable at "
            f"${grading_fee:.0f} fee); sell raw instead of grading.",
        )

    # 5. Positive EV: decide among submit_now, ai_inspect_first, and inspect_in_hand
    if has_major_defect:
        return (
            "inspect_in_hand",
            f"Positive EV ({expected_net_ev:+.2f}) despite a major defect flag; verify defect severity in hand "
            "before submitting.",
        )

    if var_status == "inconclusive" and var_hint:
        return (
            "inspect_in_hand",
            f"Positive EV ({expected_net_ev:+.2f}) but variation check was inconclusive; confirm in hand.",
        )

    confirmed_note = " (confirmed error variation)" if var_status == "confirmed_error" else ""
    interp_note = (
        f" (interpolated PSA {'/'.join(interpolated_grades)})"
        if str(most_likely_grade) in interpolated_grades
        else ""
    )

    if (has_vlm or own_g is not None) and expected_net_ev >= 15.0 and prob_profitable >= 0.60:
        return (
            "submit_now",
            f"Strong positive EV (+${expected_net_ev:,.2f}, {prob_profitable:.0%} profitable, likely PSA "
            f"{most_likely_grade}){confirmed_note}{interp_note}.",
        )

    if not has_vlm and expected_net_ev >= 25.0 and prob_profitable >= 0.70:
        return (
            "submit_now",
            f"High-confidence positive EV (+${expected_net_ev:,.2f}, {prob_profitable:.0%} profitable, likely PSA "
            f"{most_likely_grade}){interp_note}.",
        )

    if not has_vlm:
        return (
            "ai_inspect_first",
            f"Moderate EV (+${expected_net_ev:,.2f}, {prob_profitable:.0%} profitable); run AI Deep Inspect to "
            "verify surface and corners before submitting.",
        )

    return (
        "inspect_in_hand",
        f"Marginal or high-variance EV (+${expected_net_ev:,.2f}, {downside_risk:.0%} downside risk); inspect in "
        "hand before paying grading fee.",
    )


def compute_grading_ev(
    card: dict,
    grading_fee: float = 20.0,
    ai_report: dict | None = None,
) -> dict[str, Any]:
    """Compute probabilistic expected grading value, net EV, risk metrics, and recommended action."""
    row = card if isinstance(card, dict) else {}
    fee = max(0.0, float(_parse_float(grading_fee) or 0.0))

    grade_probs = estimate_grade_distribution(row, ai_report=ai_report)
    most_likely_grade = max(GRADE_INTS, key=lambda g: (grade_probs[str(g)], -g))

    raw_value = _parse_price(row, "price_ungraded", allow_zero=True)
    if raw_value is None:
        raw_value = _parse_price(row, "value", allow_zero=True)
    if raw_value is not None:
        raw_value = round(raw_value, 2)

    grade_prices, interpolated_grades = interpolate_grade_prices(row)

    expected_graded_value: float | None
    expected_net_ev: float | None
    prob_profitable: float
    downside_risk: float

    if all(grade_prices[k] is None for k in GRADE_KEYS):
        expected_graded_value = None
        expected_net_ev = None
        prob_profitable = 0.0
        downside_risk = 0.0
    else:
        exp_val = sum(grade_probs[k] * float(grade_prices[k] or 0.0) for k in GRADE_KEYS)
        expected_graded_value = round(exp_val, 2)
        effective_raw = raw_value if raw_value is not None else 0.0
        expected_net_ev = round(expected_graded_value - fee - effective_raw, 2)

        prof = 0.0
        down = 0.0
        for k in GRADE_KEYS:
            net_g = float(grade_prices[k] or 0.0) - fee - effective_raw
            if net_g > 1e-9:
                prof += grade_probs[k]
            elif net_g < -1e-9:
                down += grade_probs[k]
        prob_profitable = round(min(1.0, max(0.0, prof)), 3)
        downside_risk = round(min(1.0, max(0.0, down)), 3)

    recommended_action, action_reason = _choose_action(
        row,
        grade_probs=grade_probs,
        most_likely_grade=most_likely_grade,
        expected_graded_value=expected_graded_value,
        raw_value=raw_value,
        grading_fee=fee,
        expected_net_ev=expected_net_ev,
        prob_profitable=prob_profitable,
        downside_risk=downside_risk,
        interpolated_grades=interpolated_grades,
        ai_report=ai_report,
    )

    return {
        "grade_probs": grade_probs,
        "most_likely_grade": most_likely_grade,
        "expected_graded_value": expected_graded_value,
        "raw_value": raw_value,
        "grading_fee": round(fee, 2),
        "expected_net_ev": expected_net_ev,
        "prob_profitable": prob_profitable,
        "downside_risk": downside_risk,
        "recommended_action": recommended_action,
        "action_reason": action_reason,
        "interpolated_grades": interpolated_grades,
        "grade_prices": grade_prices,
    }


# ---- 2. Multi-Crop Pro-Grader Inspection Packet Builder ----


def _encode_jpeg(image: Image.Image, *, quality: int = 90) -> bytes:
    buf = io.BytesIO()
    image.convert("RGB").save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def _resolve_card_path(library: Path, relative: str) -> Path | None:
    rel = (relative or "").strip()
    if not rel:
        return None
    candidate = Path(rel)
    path = candidate if candidate.is_absolute() else (library / candidate)
    return path if path.is_file() else None


def build_corner_crops(
    image_path: Path,
    crop_fraction: float = 0.22,
    out_size: int = 320,
) -> dict[str, bytes]:
    """Build magnified JPEG corner crops (``tl``, ``tr``, ``bl``, ``br``) from a card scan."""
    path = Path(image_path)
    if not path.is_file():
        raise FileNotFoundError(f"Card image not found: {path}")
    frac = max(0.05, min(0.5, float(crop_fraction)))
    target = max(32, int(out_size))

    with Image.open(path) as img:
        rgb = ImageOps.exif_transpose(img).convert("RGB")
        w, h = rgb.size
        size = max(1, min(w, h, round(min(w, h) * frac)))
        boxes = {
            "tl": (0, 0, size, size),
            "tr": (w - size, 0, w, size),
            "bl": (0, h - size, size, h),
            "br": (w - size, h - size, w, h),
        }
        crops: dict[str, bytes] = {}
        for corner, box in boxes.items():
            patch = rgb.crop(box)
            if patch.size != (target, target):
                patch = patch.resize((target, target), Image.Resampling.LANCZOS)
            crops[corner] = _encode_jpeg(patch, quality=92)
    return crops


def _load_resized_jpeg(image_path: Path, max_side: int) -> bytes:
    with Image.open(image_path) as img:
        rgb = ImageOps.exif_transpose(img).convert("RGB")
        w, h = rgb.size
        longest = max(w, h)
        if max_side > 0 and longest > max_side:
            scale = max_side / float(longest)
            rgb = rgb.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)
        return _encode_jpeg(rgb, quality=90)


def build_inspection_images(
    library: Path,
    card: dict,
    max_side: int = 1200,
    *,
    extra_surface_images: list[Path] | None = None,
) -> list[tuple[str, bytes]]:
    """Build labeled JPEG inspection packet: full front, optional back, 4 zoomed front corners, and extra surface."""
    lib = Path(library)
    row = card if isinstance(card, dict) else {}
    packet: list[tuple[str, bytes]] = []

    front_path = _resolve_card_path(lib, str(row.get("front_file") or ""))
    back_path = _resolve_card_path(lib, str(row.get("back_file") or ""))

    if front_path is not None:
        packet.append(("front", _load_resized_jpeg(front_path, max_side)))
    if back_path is not None:
        packet.append(("back", _load_resized_jpeg(back_path, max_side)))
    if front_path is not None:
        corners = build_corner_crops(front_path)
        for corner in ("tl", "tr", "bl", "br"):
            packet.append((f"front_{corner}", corners[corner]))

    for idx, extra in enumerate(extra_surface_images or (), start=1):
        extra_path = Path(extra)
        if not extra_path.is_absolute():
            extra_path = lib / extra_path
        if extra_path.is_file():
            packet.append((f"surface_{idx}", _load_resized_jpeg(extra_path, max_side)))

    return packet


# ---- 3. Offline Deterministic OpenCV Surface Pre-Scan ----


def _region_label(cx: float, cy: float) -> str:
    horiz = "left" if cx < 0.35 else ("right" if cx > 0.65 else "center")
    vert = "top" if cy < 0.35 else ("bottom" if cy > 0.65 else "middle")
    if vert == "middle" and horiz == "center":
        return "center surface"
    return f"{vert}-{horiz}"


def _detect_creases_cv(rgb: np.ndarray, side: str = "front") -> tuple[list[dict[str, Any]], float]:
    """Detect long, bilateral linear ridges/valleys (creases and scratches) inside a card image."""
    orig_h, orig_w = rgb.shape[:2]
    if min(orig_h, orig_w) < 80:
        return [], 0.0

    scale = min(1.0, 640.0 / float(max(orig_h, orig_w)))
    w = max(80, int(round(orig_w * scale)))
    h = max(80, int(round(orig_h * scale)))
    img = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA) if scale < 1.0 else rgb

    gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    tophat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, kernel)
    blackhat = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, kernel)
    ridge = np.maximum(tophat, blackhat)

    mx, my = max(4, int(w * 0.07)), max(4, int(h * 0.07))
    interior = ridge[my : h - my, mx : w - mx]
    if interior.size == 0:
        return [], 0.0

    p98 = float(np.percentile(interior, 98.0))
    thresh = max(36.0, min(90.0, p98 * 1.25))

    mask = np.zeros_like(ridge, dtype=np.uint8)
    mask[my : h - my, mx : w - mx] = np.where(interior >= thresh, 255, 0).astype(np.uint8)

    min_dim = float(min(h, w))
    lines = cv2.HoughLinesP(
        mask,
        rho=1,
        theta=np.pi / 180.0,
        threshold=max(32, int(min_dim * 0.12)),
        minLineLength=max(28, int(min_dim * 0.20)),
        maxLineGap=4,
    )
    if lines is None:
        return [], 0.0

    gray_f = gray.astype(np.float32)
    candidates: list[tuple[float, float, int, int, int, int]] = []
    for raw_line in lines.reshape(-1, 4):
        x1, y1, x2, y2 = (int(v) for v in raw_line)
        length = math.hypot(x2 - x1, y2 - y1)
        if length < min_dim * 0.20:
            continue
        angle = abs(math.degrees(math.atan2(y2 - y1, x2 - x1))) % 180.0
        is_horiz = angle <= 7.0 or angle >= 173.0
        is_vert = 83.0 <= angle <= 97.0

        # Skip axis-aligned frame borders and stat-table horizontal/vertical grid lines on card backs
        mid_x = 0.5 * (x1 + x2) / w
        mid_y = 0.5 * (y1 + y2) / h
        if side == "back" and (is_horiz or is_vert):
            continue
        if is_horiz and (mid_y < 0.22 or mid_y > 0.78):
            continue
        if is_vert and (mid_x < 0.22 or mid_x > 0.78):
            continue

        # Verify narrow bilateral ridge/valley (both flanks differ from the center in the same direction)
        nx = -(y2 - y1) / length
        ny = (x2 - x1) / length
        ts = np.linspace(0.05, 0.95, 28)
        xs = x1 + ts * (x2 - x1)
        ys = y1 + ts * (y2 - y1)

        prominences: list[float] = []
        valid_samples = 0
        for px, py in zip(xs, ys, strict=True):
            cx_i = int(round(px))
            cy_i = int(round(py))
            ax_i, ay_i = int(round(px + nx * 4.5)), int(round(py + ny * 4.5))
            bx_i, by_i = int(round(px - nx * 4.5)), int(round(py - ny * 4.5))
            if not (
                0 <= cx_i < w
                and 0 <= cy_i < h
                and 0 <= ax_i < w
                and 0 <= ay_i < h
                and 0 <= bx_i < w
                and 0 <= by_i < h
            ):
                continue
            valid_samples += 1
            c_val = float(gray_f[cy_i, cx_i])
            a_val = float(gray_f[ay_i, ax_i])
            b_val = float(gray_f[by_i, bx_i])
            d1 = c_val - a_val
            d2 = c_val - b_val
            if d1 * d2 > 0.0:
                min_d = min(abs(d1), abs(d2))
                max_d = max(abs(d1), abs(d2))
                flank_diff = abs(a_val - b_val)
                if min_d >= 26.0 and flank_diff <= max(30.0, 0.75 * max_d):
                    prominences.append(0.5 * (abs(d1) + abs(d2)))

        if valid_samples < 12:
            continue
        hit_ratio = len(prominences) / float(valid_samples)
        if hit_ratio < 0.70:
            continue
        mean_prom = float(np.mean(prominences))
        if mean_prom < 32.0:
            continue
        candidates.append((length / min_dim, mean_prom, x1, y1, x2, y2))

    if not candidates:
        return [], 0.0

    # Sort strongest/longest first and deduplicate nearby overlapping segments
    candidates.sort(key=lambda item: (item[0] * item[1]), reverse=True)
    kept: list[tuple[float, float, int, int, int, int]] = []
    for cand in candidates:
        _, _, x1, y1, x2, y2 = cand
        cx, cy = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
        if any(math.hypot(cx - 0.5 * (k[2] + k[4]), cy - 0.5 * (k[3] + k[5])) < min_dim * 0.10 for k in kept):
            continue
        kept.append(cand)
        if len(kept) >= 3:
            break

    defects: list[dict[str, Any]] = []
    max_score = 0.0
    for l_norm, mean_prom, x1, y1, x2, y2 in kept:
        score = min(1.0, (l_norm / 0.45) * (mean_prom / 65.0))
        max_score = max(max_score, score)
        bx0 = max(0.0, min(x1, x2) / w)
        by0 = max(0.0, min(y1, y2) / h)
        bw = max(0.03, abs(x2 - x1) / w)
        bh = max(0.03, abs(y2 - y1) / h)
        region = _region_label(bx0 + bw * 0.5, by0 + bh * 0.5)

        if l_norm >= 0.32 and mean_prom >= 36.0:
            dtype, sev = "crease", "major"
            summary = f"Prominent linear crease spanning ~{int(round(l_norm * 100))}% of card across {region}."
        elif l_norm >= 0.22 and mean_prom >= 30.0:
            dtype, sev = "crease", "moderate"
            summary = f"Visible crease line (~{int(round(l_norm * 100))}% span) detected in {region}."
        else:
            dtype = "surface_scratch"
            sev = "moderate" if mean_prom >= 45.0 else "minor"
            summary = f"Linear surface scratch or faint wrinkle detected in {region}."

        defects.append({
            "type": dtype,
            "side": side,
            "region": region,
            "severity": sev,
            "summary": summary,
            "bbox": [round(bx0, 4), round(by0, 4), round(min(1.0 - bx0, bw), 4), round(min(1.0 - by0, bh), 4)],
        })

    return defects, round(max_score, 3)


def _detect_stains_cv(rgb: np.ndarray, side: str = "front") -> tuple[list[dict[str, Any]], float]:
    """Detect localized smooth wax stains or border toning patches in CIE Lab space."""
    orig_h, orig_w = rgb.shape[:2]
    if min(orig_h, orig_w) < 80:
        return [], 0.0

    scale = min(1.0, 480.0 / float(max(orig_h, orig_w)))
    w = max(80, int(round(orig_w * scale)))
    h = max(80, int(round(orig_h * scale)))
    img = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA) if scale < 1.0 else rgb

    lab = cv2.cvtColor(img, cv2.COLOR_RGB2LAB).astype(np.float32)
    gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY).astype(np.float32)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    grad = cv2.magnitude(gx, gy)

    defects: list[dict[str, Any]] = []
    max_area_pct = 0.0
    total_area = float(h * w)

    # 1. Plain-border ring stain / toning check (front)
    if side == "front":
        in_x, in_y = max(2, int(w * 0.03)), max(2, int(h * 0.03))
        out_x, out_y = max(in_x + 3, int(w * 0.08)), max(in_y + 3, int(h * 0.08))
        ring_mask = np.zeros((h, w), dtype=bool)
        ring_mask[in_y : h - in_y, in_x : w - in_x] = True
        ring_mask[out_y : h - out_y, out_x : w - out_x] = False
        ring_lab = lab[ring_mask]
        if len(ring_lab) >= 100:
            med_lab = np.median(ring_lab, axis=0)
            de_ring = np.linalg.norm(ring_lab - med_lab, axis=1)
            # Only evaluate border stains on relatively uniform plain borders
            if float(np.percentile(de_ring, 75)) < 18.0:
                de_map = np.linalg.norm(lab - med_lab, axis=2)
                anomaly = ((de_map > 24.0) & ring_mask).astype(np.uint8)
                anomaly = cv2.morphologyEx(anomaly, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
                num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(anomaly, connectivity=8)
                for lbl in range(1, num_labels):
                    area = int(stats[lbl, cv2.CC_STAT_AREA])
                    if area < max(40, int(len(ring_lab) * 0.04)):
                        continue
                    comp_mask = labels == lbl
                    db = float(np.mean(lab[comp_mask, 2]) - med_lab[2])
                    area_pct = area / float(len(ring_lab))
                    max_area_pct = max(max_area_pct, area_pct)
                    x0 = int(stats[lbl, cv2.CC_STAT_LEFT])
                    y0 = int(stats[lbl, cv2.CC_STAT_TOP])
                    bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
                    bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
                    region = _region_label((x0 + bw * 0.5) / w, (y0 + bh * 0.5) / h)
                    dtype = "wax_stain" if db >= 10.0 else "toning"
                    sev = "major" if area_pct >= 0.18 else ("moderate" if area_pct >= 0.08 else "minor")
                    defects.append({
                        "type": dtype,
                        "side": side,
                        "region": f"{region} border",
                        "severity": sev,
                        "summary": f"Localized border {'wax/oil stain' if dtype == 'wax_stain' else 'toning'} "
                        f"in {region}.",
                        "bbox": [round(x0 / w, 4), round(y0 / h, 4), round(bw / w, 4), round(bh / h, 4)],
                    })
                    if len(defects) >= 2:
                        break

    # 2. Smooth localized interior wax stain check (verified by homogeneous surrounding ring)
    mx, my = max(4, int(w * 0.08)), max(4, int(h * 0.08))
    inner_lab = lab[my : h - my, mx : w - mx]
    if inner_lab.size > 0:
        med_inner = np.median(inner_lab.reshape(-1, 3), axis=0)
        de_inner = np.linalg.norm(lab - med_inner, axis=2)
        db_inner = lab[:, :, 2] - med_inner[2]
        dl_inner = lab[:, :, 0] - med_inner[0]
        # Warm yellow-brown or darkened stain signature
        cand_mask = np.zeros((h, w), dtype=np.uint8)
        stain_cond = (de_inner >= 22.0) & ((db_inner >= 12.0) | ((dl_inner <= -18.0) & (db_inner >= 5.0)))
        cand_mask[my : h - my, mx : w - mx] = np.where(stain_cond[my : h - my, mx : w - mx], 255, 0).astype(np.uint8)
        cand_mask = cv2.morphologyEx(cand_mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        cand_mask = cv2.morphologyEx(cand_mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))

        num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(cand_mask, connectivity=8)
        for lbl in range(1, num_labels):
            area = int(stats[lbl, cv2.CC_STAT_AREA])
            area_frac = area / total_area
            if not (0.015 <= area_frac <= 0.30):
                continue
            comp_mask = labels == lbl
            # Wax stains are relatively smooth (not high-frequency textured photos/text)
            if float(np.mean(grad[comp_mask])) > 26.0:
                continue
            # Check surrounding ring homogeneity to avoid flagging colorful photo elements
            dilated = cv2.dilate(comp_mask.astype(np.uint8), np.ones((21, 21), np.uint8)).astype(bool)
            ring = dilated & ~comp_mask
            ring[:my, :] = False
            ring[h - my :, :] = False
            ring[:, :mx] = False
            ring[:, w - mx :] = False
            if int(ring.sum()) < 40:
                continue
            ring_std = float(np.mean(np.std(lab[ring], axis=0)))
            if ring_std > 18.0:
                continue
            ring_med = np.median(lab[ring], axis=0)
            blob_med = np.median(lab[comp_mask], axis=0)
            local_de = float(np.linalg.norm(blob_med - ring_med))
            local_db = float(blob_med[2] - ring_med[2])
            if local_de < 22.0 or local_db < 8.0:
                continue

            max_area_pct = max(max_area_pct, area_frac)
            x0 = int(stats[lbl, cv2.CC_STAT_LEFT])
            y0 = int(stats[lbl, cv2.CC_STAT_TOP])
            bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
            bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
            region = _region_label((x0 + bw * 0.5) / w, (y0 + bh * 0.5) / h)
            sev = "major" if area_frac >= 0.06 else ("moderate" if area_frac >= 0.025 else "minor")
            defects.append({
                "type": "wax_stain",
                "side": side,
                "region": region,
                "severity": sev,
                "summary": f"Warm/yellow-brown wax stain patch (~{area_frac * 100:.1f}% of card) in {region}.",
                "bbox": [round(x0 / w, 4), round(y0 / h, 4), round(bw / w, 4), round(bh / h, 4)],
            })
            if len(defects) >= 3:
                break

    return defects, round(max_area_pct * 100.0, 2)


def _defects_from_scan_metrics(card: dict) -> list[dict[str, Any]]:
    defects: list[dict[str, Any]] = []
    wear = _parse_float(card.get("corner_wear"))
    if wear is not None and wear >= 0.17:
        sev = "major" if wear >= 0.35 else ("moderate" if wear >= 0.24 else "minor")
        defects.append({
            "type": "corner_wear",
            "side": "front",
            "region": "corners",
            "severity": sev,
            "summary": f"Measured corner wear of {wear:.2f} mm on scan.",
            "bbox": None,
        })

    marks = _parse_float(card.get("border_marks"))
    if marks is not None and marks >= 0.15:
        sev = "major" if marks >= 0.40 else ("moderate" if marks >= 0.25 else "minor")
        defects.append({
            "type": "edge_chipping",
            "side": "front",
            "region": "borders/edges",
            "severity": sev,
            "summary": f"Measured border discoloration/chipping ({marks:.0%} of sampled border).",
            "bbox": None,
        })

    cw = _parse_float(card.get("centering_worst"))
    if cw is not None and cw > 65.0:
        sev = "major" if cw > 75.0 else ("moderate" if cw > 70.0 else "minor")
        defects.append({
            "type": "off_center",
            "side": "front",
            "region": "front borders",
            "severity": sev,
            "summary": f"Front centering measured at {cw:.0f}/{100 - cw:.0f} worst axis.",
            "bbox": None,
        })
    return defects


def quick_surface_prescan(
    library: Path,
    card: dict,
    *,
    extra_surface_images: list[Path] | None = None,
) -> dict[str, Any]:
    """Run deterministic OpenCV/NumPy crease, wax stain, and edge pre-screening offline."""
    lib = Path(library)
    row = card if isinstance(card, dict) else {}
    defects: list[dict[str, Any]] = []
    crease_score = 0.0
    stain_area_pct = 0.0

    for side, col in (("front", "front_file"), ("back", "back_file")):
        img_path = _resolve_card_path(lib, str(row.get(col) or ""))
        if img_path is None:
            continue
        try:
            with Image.open(img_path) as img:
                rgb = np.asarray(ImageOps.exif_transpose(img).convert("RGB"))
        except OSError:
            continue
        c_defects, c_score = _detect_creases_cv(rgb, side=side)
        s_defects, s_pct = _detect_stains_cv(rgb, side=side)
        defects.extend(c_defects)
        defects.extend(s_defects)
        crease_score = max(crease_score, c_score)
        stain_area_pct = max(stain_area_pct, s_pct)

    for extra in extra_surface_images or ():
        extra_path = Path(extra)
        if not extra_path.is_absolute():
            extra_path = lib / extra_path
        if not extra_path.is_file():
            continue
        try:
            with Image.open(extra_path) as img:
                rgb = np.asarray(ImageOps.exif_transpose(img).convert("RGB"))
        except OSError:
            continue
        c_defects, c_score = _detect_creases_cv(rgb, side="front")
        defects.extend(c_defects)
        crease_score = max(crease_score, c_score)

    defects.extend(_defects_from_scan_metrics(row))

    # Derive sub-scores from CV findings + deterministic scan measurements
    cond_g = prices.condition_grade(row)
    cent_g = prices.centring_grade(row)
    wear = _parse_float(row.get("corner_wear"))
    marks = _parse_float(row.get("border_marks"))

    surface_score = 9.0
    for d in defects:
        dtype, sev = d["type"], d["severity"]
        if dtype == "crease":
            surface_score = min(surface_score, 5.0 if sev == "major" else (6.0 if sev == "moderate" else 7.0))
        elif dtype in ("wax_stain", "surface_scratch"):
            penalty = 3.0 if sev == "major" else (2.0 if sev == "moderate" else 1.0)
            surface_score = max(4.0, surface_score - penalty)
        elif dtype == "toning":
            surface_score = max(5.0, surface_score - (2.0 if sev == "major" else 1.0))

    if wear is not None:
        corners_score = float(next((g for g, lim in condition.CORNER_LIMITS.items() if wear <= lim), 5))
    elif cond_g is not None:
        corners_score = float(cond_g)
    else:
        corners_score = 8.0

    if marks is not None:
        edges_score = float(next((g for g, lim in condition.CORNER_MARK_LIMITS.items() if marks <= lim), 6))
    elif cond_g is not None:
        edges_score = float(cond_g)
    else:
        edges_score = 8.0

    centering_score = float(cent_g) if cent_g is not None else 8.0

    var_hint = _get_variation_hint(row)
    if var_hint:
        var_status = "inconclusive"
        var_label = var_hint[:120]
        var_evidence = "Offline CV pre-scan cannot verify text/photo variations; run VLM inspection or verify in hand."
    else:
        var_status = "not_applicable"
        var_label = ""
        var_evidence = ""

    prelim_report = {
        "mode": "offline_cv",
        "surface_score": round(surface_score, 1),
        "corners_score": round(corners_score, 1),
        "edges_score": round(edges_score, 1),
        "centering_eye_appeal": round(centering_score, 1),
        "defects": defects,
    }
    grade_probs = estimate_grade_distribution(row, ai_report=prelim_report)
    likely = max(GRADE_INTS, key=lambda g: (grade_probs[str(g)], -g))

    if any(d["type"] == "crease" and d["severity"] == "major" for d in defects):
        summary = (
            f"Offline CV pre-scan flagged a major crease (surface {surface_score:.0f}/10); "
            f"likely PSA {likely} or below."
        )
    elif defects:
        top = defects[0]["summary"]
        summary = f"Offline CV pre-scan noted {len(defects)} issue(s), led by: {top} Estimated likely PSA {likely}."
    else:
        summary = (
            f"Offline CV pre-scan found no obvious creases or stains (surface {surface_score:.0f}/10); "
            f"estimated likely PSA {likely}. Run VLM or in-hand check for micro-flaws."
        )

    return {
        "mode": "offline_cv",
        "surface_score": round(surface_score, 1),
        "corners_score": round(corners_score, 1),
        "edges_score": round(edges_score, 1),
        "centering_eye_appeal": round(centering_score, 1),
        "defects": defects,
        "grade_probs": grade_probs,
        "overall_summary": summary,
        "variation_status": var_status,
        "variation_label": var_label,
        "variation_confidence": 0.0,
        "variation_evidence": var_evidence,
        "cv_metrics": {
            "crease_score": crease_score,
            "stain_area_pct": stain_area_pct,
        },
    }


# ---- 4. Provider-Agnostic Vision-Language Client ----


def _extract_json_object(text: str) -> dict[str, Any]:
    """Extract a JSON object from raw model output, handling markdown fences and surrounding prose."""
    cleaned = (text or "").strip()
    if not cleaned:
        raise AiInspectError("Model returned an empty response")

    # Fast path: plain JSON
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # Markdown code fences (```json ... ``` or ``` ... ```)
    for match in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", cleaned, flags=re.IGNORECASE):
        candidate = match.group(1).strip()
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue

    # Balanced JSON object scan via raw_decode
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(cleaned):
        if ch != "{":
            continue
        try:
            parsed, _ = decoder.raw_decode(cleaned[idx:])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue

    raise AiInspectError(f"Could not parse JSON object from VLM response: {cleaned[:200]}")


def _inspection_json_schema(include_variation: bool) -> dict[str, Any]:
    props: dict[str, Any] = {
        "surface_score": {"type": "number", "minimum": 1, "maximum": 10},
        "corners_score": {"type": "number", "minimum": 1, "maximum": 10},
        "edges_score": {"type": "number", "minimum": 1, "maximum": 10},
        "centering_eye_appeal": {"type": "number", "minimum": 1, "maximum": 10},
        "defects": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": list(DEFECT_TYPES)},
                    "side": {"type": "string", "enum": ["front", "back"]},
                    "region": {"type": "string"},
                    "severity": {"type": "string", "enum": list(DEFECT_SEVERITIES)},
                    "summary": {"type": "string"},
                    "bbox": {
                        "anyOf": [
                            {
                                "type": "array",
                                "items": {"type": "number"},
                                "minItems": 4,
                                "maxItems": 4,
                            },
                            {"type": "null"},
                        ]
                    },
                },
                "required": ["type", "side", "region", "severity", "summary", "bbox"],
                "additionalProperties": False,
            },
        },
        "grade_probs": {
            "type": "object",
            "properties": {k: {"type": "number", "minimum": 0, "maximum": 1} for k in GRADE_KEYS},
            "required": list(GRADE_KEYS),
            "additionalProperties": False,
        },
        "overall_summary": {"type": "string"},
    }
    required = [
        "surface_score",
        "corners_score",
        "edges_score",
        "centering_eye_appeal",
        "defects",
        "grade_probs",
        "overall_summary",
    ]
    if include_variation:
        props.update({
            "variation_status": {"type": "string", "enum": list(VARIATION_STATUSES)},
            "variation_label": {"type": "string"},
            "variation_confidence": {"type": "number", "minimum": 0, "maximum": 1},
            "variation_evidence": {"type": "string"},
        })
        required.extend([
            "variation_status",
            "variation_label",
            "variation_confidence",
            "variation_evidence",
        ])
    return {
        "type": "object",
        "properties": props,
        "required": required,
        "additionalProperties": False,
    }


def _build_inspection_prompt(card: dict, image_labels: list[str], variation_hint: str) -> str:
    title_parts = [
        str(card.get("year") or "").strip(),
        str(card.get("brand") or "").strip(),
        f"#{card['card_number']}" if str(card.get("card_number") or "").strip() else "",
        str(card.get("player") or "").strip(),
    ]
    card_title = " ".join(part for part in title_parts if part) or str(card.get("card_id") or "Unknown card")
    meta_bits = []
    if card.get("dpi"):
        meta_bits.append(f"scan_dpi={card['dpi']}")
    if card.get("centering_left_right"):
        meta_bits.append(f"centering_lr={card['centering_left_right']}")
    if card.get("centering_top_bottom"):
        meta_bits.append(f"centering_tb={card['centering_top_bottom']}")
    if card.get("condition_grade"):
        meta_bits.append(f"scan_condition_grade={card['condition_grade']}")
    if card.get("corner_wear"):
        meta_bits.append(f"corner_wear_mm={card['corner_wear']}")
    if card.get("border_marks"):
        meta_bits.append(f"border_marks={card['border_marks']}")

    labels_text = ", ".join(image_labels) if image_labels else "none"
    has_surface = any(lbl.startswith("surface_") for lbl in image_labels)
    surface_note = (
        " Additional angled/raking-light surface photos are included — inspect them closely for hairline scratches, "
        "dimples, creases, and gloss breaks."
        if has_surface
        else ""
    )

    lines = [
        f"You are a strict, professional PSA sports card grader inspecting: {card_title}.",
        f"Measured scan telemetry: {', '.join(meta_bits) if meta_bits else 'none'}.",
        f"Attached images in exact order: {labels_text}.{surface_note}",
        "",
        "Inspect the full front, back (if provided), and all four magnified corner crops carefully:",
        "- Score surface_score, corners_score, edges_score, and centering_eye_appeal from 1 to 10 (PSA standards).",
        "- List every concrete visual flaw in defects: {type, side, region, severity, summary, bbox}.",
        f"  Allowed type values: {', '.join(DEFECT_TYPES)}.",
        f"  Allowed severity values: {', '.join(DEFECT_SEVERITIES)}.",
        "  bbox is optional normalized [x, y, w, h] in 0..1 coordinates on the full side image, or null.",
        "- Estimate realistic PSA grade probabilities in grade_probs across keys '6', '7', '8', '9', '10' summing "
        "to 1.0 (key '6' includes PSA 6 and below; be conservative on vintage PSA 10s, and cap above PSA 6 if any "
        "major crease is present).",
        "- Write a concise 1-2 sentence overall_summary verdict.",
    ]

    if variation_hint:
        lines.extend([
            "",
            f"AUTOMATED VARIATION / ERROR VERIFICATION: {variation_hint}",
            "Inspect the exact printed text, spelling, photo orientation, and visual markers on the front/back:",
            "- variation_status: 'confirmed_error' (matches the error/rare variation), 'corrected_standard' "
            "(matches the standard/corrected print), or 'inconclusive' (scan cannot resolve the marker).",
            "- variation_label: short label naming the variation checked.",
            "- variation_confidence: float 0.0..1.0.",
            "- variation_evidence: concise factual quote/description of what you visually saw on the card.",
        ])

    lines.extend([
        "",
        "Respond ONLY with a single valid JSON object matching the required keys (no extra commentary).",
    ])
    return "\n".join(lines)


def _openai_endpoint(url: str) -> str:
    cleaned = url.strip().rstrip("/")
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise AiInspectError(f"Model server URL must start with http:// or https://: {url}")
    if cleaned.endswith("/chat/completions"):
        return cleaned
    if cleaned.endswith("/v1"):
        return cleaned + "/chat/completions"
    return cleaned + "/v1/chat/completions"


def _post_json(endpoint: str, payload: dict[str, Any], headers: dict[str, str], timeout: int) -> dict[str, Any]:
    parsed = urllib.parse.urlsplit(endpoint)
    if parsed.scheme not in ("http", "https"):
        raise AiInspectError(f"Unsupported URL scheme: {parsed.scheme}")
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(endpoint, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _call_openai_compat(
    images: list[tuple[str, bytes]],
    prompt: str,
    schema: dict[str, Any],
    *,
    url: str,
    model: str,
    api_key: str,
    timeout: int,
) -> dict[str, Any]:
    endpoint = _openai_endpoint(url)
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    content_blocks: list[dict[str, Any]] = []
    for label, img_bytes in images:
        b64 = base64.b64encode(img_bytes).decode("ascii")
        content_blocks.append({"type": "text", "text": f"[{label}]"})
        content_blocks.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
    content_blocks.append({"type": "text", "text": prompt})

    base_body: dict[str, Any] = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": 1200,
        "messages": [{"role": "user", "content": content_blocks}],
    }
    schema_body = base_body | {
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "card_deep_inspection", "strict": True, "schema": schema},
        }
    }

    try:
        response = _post_json(endpoint, schema_body, headers, timeout)
    except urllib.error.HTTPError as err:
        err_body = err.read().decode("utf-8", errors="replace")[:300]
        if err.code in (400, 422):
            # Fallback for servers that reject json_schema / strict response_format
            try:
                response = _post_json(endpoint, base_body, headers, timeout)
            except urllib.error.HTTPError as err2:
                err2_body = err2.read().decode("utf-8", errors="replace")[:300]
                raise AiInspectError(f"OpenAI-compatible server error {err2.code}: {err2_body}") from err2
            except (OSError, ValueError) as err2:
                raise AiInspectError(f"OpenAI-compatible request failed: {err2}") from err2
        else:
            raise AiInspectError(f"OpenAI-compatible server error {err.code}: {err_body}") from err
    except (OSError, ValueError) as err:
        raise AiInspectError(f"OpenAI-compatible endpoint unreachable: {err}") from err

    try:
        raw_content = response["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as err:
        raise AiInspectError(f"Unexpected OpenAI-compatible response shape: {err}") from err

    if isinstance(raw_content, list):
        text = "\n".join(str(part.get("text") or "") for part in raw_content if isinstance(part, dict))
    else:
        text = str(raw_content or "")
    return _extract_json_object(text)


def _call_anthropic(
    images: list[tuple[str, bytes]],
    prompt: str,
    *,
    url: str,
    model: str,
    api_key: str,
    timeout: int,
) -> dict[str, Any]:
    endpoint = (url or "https://api.anthropic.com/v1/messages").strip()
    if not api_key:
        raise AiInspectError("Anthropic API key is required (pass api_key or set ANTHROPIC_API_KEY)")

    headers = {
        "Content-Type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }
    content_blocks: list[dict[str, Any]] = []
    for label, img_bytes in images:
        b64 = base64.b64encode(img_bytes).decode("ascii")
        content_blocks.append({"type": "text", "text": f"[{label}]"})
        content_blocks.append({
            "type": "image",
            "source": {"type": "base64", "media_type": "image/jpeg", "data": b64},
        })
    content_blocks.append({"type": "text", "text": prompt})

    payload = {
        "model": model,
        "max_tokens": 1200,
        "temperature": 0.0,
        "messages": [{"role": "user", "content": content_blocks}],
    }
    try:
        response = _post_json(endpoint, payload, headers, timeout)
    except urllib.error.HTTPError as err:
        err_body = err.read().decode("utf-8", errors="replace")[:300]
        raise AiInspectError(f"Anthropic API error {err.code}: {err_body}") from err
    except (OSError, ValueError) as err:
        raise AiInspectError(f"Anthropic API request failed: {err}") from err

    blocks = response.get("content")
    if not isinstance(blocks, list):
        raise AiInspectError("Unexpected Anthropic response shape: missing content list")
    text = "\n".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
    return _extract_json_object(text)


def _call_gemini(
    images: list[tuple[str, bytes]],
    prompt: str,
    *,
    url: str,
    model: str,
    api_key: str,
    timeout: int,
) -> dict[str, Any]:
    if not api_key:
        raise AiInspectError("Gemini API key is required (pass api_key or set GEMINI_API_KEY)")

    if url.strip():
        endpoint = url.strip()
    else:
        safe_model = urllib.parse.quote(model, safe="-_.")
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{safe_model}:generateContent"

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }
    parts: list[dict[str, Any]] = []
    for label, img_bytes in images:
        b64 = base64.b64encode(img_bytes).decode("ascii")
        parts.append({"text": f"[{label}]"})
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64}})
    parts.append({"text": prompt})

    payload: dict[str, Any] = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "temperature": 0.0,
            "responseMimeType": "application/json",
        },
    }
    try:
        response = _post_json(endpoint, payload, headers, timeout)
    except urllib.error.HTTPError as err:
        err_body = err.read().decode("utf-8", errors="replace")[:300]
        if err.code in (400, 422):
            fallback_payload = {"contents": [{"parts": parts}], "generationConfig": {"temperature": 0.0}}
            try:
                response = _post_json(endpoint, fallback_payload, headers, timeout)
            except urllib.error.HTTPError as err2:
                err2_body = err2.read().decode("utf-8", errors="replace")[:300]
                raise AiInspectError(f"Gemini API error {err2.code}: {err2_body}") from err2
            except (OSError, ValueError) as err2:
                raise AiInspectError(f"Gemini API request failed: {err2}") from err2
        else:
            raise AiInspectError(f"Gemini API error {err.code}: {err_body}") from err
    except (OSError, ValueError) as err:
        raise AiInspectError(f"Gemini API request failed: {err}") from err

    try:
        resp_parts = response["candidates"][0]["content"]["parts"]
        text = "\n".join(str(p.get("text") or "") for p in resp_parts if isinstance(p, dict))
    except (KeyError, IndexError, TypeError) as err:
        raise AiInspectError(f"Unexpected Gemini response shape: {err}") from err
    return _extract_json_object(text)


def _resolve_vlm_config(
    *,
    url: str,
    model: str,
    api_key: str,
    provider: str,
) -> tuple[str, str, str, str]:
    prov = (provider or "openai_compat").strip().lower()
    if prov not in PROVIDERS:
        raise AiInspectError(f"Unsupported provider '{provider}': expected one of {', '.join(PROVIDERS)}")

    resolved_key = (api_key or "").strip()
    resolved_url = (url or "").strip()
    resolved_model = (model or "").strip()

    if prov == "anthropic":
        resolved_key = resolved_key or os.environ.get("ANTHROPIC_API_KEY", "").strip()
        resolved_model = resolved_model or DEFAULT_MODELS["anthropic"]
    elif prov == "gemini":
        resolved_key = resolved_key or os.environ.get("GEMINI_API_KEY", "").strip()
        resolved_model = resolved_model or DEFAULT_MODELS["gemini"]
    else:
        if not resolved_url and resolved_key:
            resolved_url = "https://api.openai.com"
            resolved_model = resolved_model or "gpt-4o-mini"
        else:
            resolved_model = resolved_model or DEFAULT_MODELS["openai_compat"]

    return prov, resolved_url, resolved_model, resolved_key


def _vlm_is_configured(provider: str, url: str, api_key: str) -> bool:
    if provider == "openai_compat":
        return bool(url)
    return bool(api_key)


def _call_vlm(
    images: list[tuple[str, bytes]],
    prompt: str,
    schema: dict[str, Any],
    *,
    url: str = "",
    model: str = "",
    api_key: str = "",
    provider: str = "openai_compat",
    timeout: int = DEFAULT_REQUEST_TIMEOUT,
) -> dict[str, Any]:
    """Dispatch a multimodal JSON inspection call to OpenAI-compat, Anthropic, or Gemini."""
    prov, resolved_url, resolved_model, resolved_key = _resolve_vlm_config(
        url=url,
        model=model,
        api_key=api_key,
        provider=provider,
    )
    if prov == "anthropic":
        return _call_anthropic(
            images, prompt, url=resolved_url, model=resolved_model, api_key=resolved_key, timeout=timeout
        )
    if prov == "gemini":
        return _call_gemini(
            images, prompt, url=resolved_url, model=resolved_model, api_key=resolved_key, timeout=timeout
        )
    if not resolved_url:
        raise AiInspectError("No OpenAI-compatible server URL provided")
    return _call_openai_compat(
        images,
        prompt,
        schema,
        url=resolved_url,
        model=resolved_model,
        api_key=resolved_key,
        timeout=timeout,
    )


def _normalize_defect(raw: object) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    raw_type = str(raw.get("type") or "").strip().lower().replace(" ", "_").replace("-", "_")
    dtype = _DEFECT_TYPE_ALIASES.get(raw_type, "other")
    raw_sev = str(raw.get("severity") or "").strip().lower()
    severity = _SEVERITY_ALIASES.get(raw_sev, "minor")
    side = str(raw.get("side") or "front").strip().lower()
    if side not in ("front", "back"):
        side = "front"
    region = str(raw.get("region") or "").strip()[:80] or "unspecified"
    summary = str(raw.get("summary") or "").strip()[:240]

    bbox_raw = raw.get("bbox")
    bbox: list[float] | None = None
    if isinstance(bbox_raw, (list, tuple)) and len(bbox_raw) == 4:
        nums = [_parse_float(v) for v in bbox_raw]
        if all(n is not None for n in nums):
            bbox = [round(max(0.0, min(1.0, float(n))), 4) for n in nums]

    return {
        "type": dtype,
        "side": side,
        "region": region,
        "severity": severity,
        "summary": summary or f"{severity.capitalize()} {dtype.replace('_', ' ')} on {side} ({region}).",
        "bbox": bbox,
    }


def _normalize_vlm_result(raw: dict[str, Any], variation_hint: str) -> dict[str, Any]:
    def clamp_score(key: str, default: float = 8.0) -> float:
        val = _parse_float(raw.get(key))
        return round(max(1.0, min(10.0, val if val is not None else default)), 1)

    raw_defects = raw.get("defects")
    defects: list[dict[str, Any]] = []
    if isinstance(raw_defects, list):
        for item in raw_defects:
            norm = _normalize_defect(item)
            if norm is not None:
                defects.append(norm)

    raw_probs_parsed = _parse_grade_probs_dict(raw.get("grade_probs"))
    raw_vlm_probs = _normalize_probs(raw_probs_parsed) if raw_probs_parsed is not None else None

    if variation_hint:
        status = str(raw.get("variation_status") or "").strip().lower()
        if status not in VARIATION_STATUSES or status == "not_applicable":
            status = "inconclusive"
        label = str(raw.get("variation_label") or "").strip()[:120] or variation_hint[:120]
        conf_val = _parse_float(raw.get("variation_confidence"))
        confidence = round(max(0.0, min(1.0, conf_val if conf_val is not None else 0.5)), 3)
        evidence = str(raw.get("variation_evidence") or "").strip()[:400]
    else:
        status = "not_applicable"
        label = ""
        confidence = 0.0
        evidence = ""

    return {
        "mode": "vlm",
        "surface_score": clamp_score("surface_score"),
        "corners_score": clamp_score("corners_score"),
        "edges_score": clamp_score("edges_score"),
        "centering_eye_appeal": clamp_score("centering_eye_appeal"),
        "defects": defects,
        "raw_vlm_grade_probs": raw_vlm_probs,
        "overall_summary": str(raw.get("overall_summary") or "").strip()[:500],
        "variation_status": status,
        "variation_label": label,
        "variation_confidence": confidence,
        "variation_evidence": evidence,
    }


# ---- 5. Persistent SQLite Inspection Store ----


class InspectionStore:
    """SQLite WAL-mode persistence for AI deep inspection reports at ``<library>/ai_inspections.sqlite``."""

    def __init__(self, library: Path):
        self.library = Path(library)
        self.db_path = self.library / DB_FILE

    def _connect(self) -> sqlite3.Connection:
        self.library.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.executescript(_INSPECTION_SCHEMA_SQL)
        return conn

    def close(self) -> None:
        """No-op for interface compatibility (connections are scoped per operation)."""

    def __enter__(self) -> InspectionStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def get(self, card_id: str) -> dict[str, Any] | None:
        if not card_id or not self.db_path.is_file():
            return None
        with contextlib.closing(self._connect()) as conn:
            row = conn.execute("SELECT report_json FROM inspections WHERE card_id = ?", (card_id,)).fetchone()
        if row is None:
            return None
        try:
            parsed = json.loads(row["report_json"])
            return parsed if isinstance(parsed, dict) else None
        except ValueError:
            return None

    def get_all(self) -> dict[str, dict[str, Any]]:
        if not self.db_path.is_file():
            return {}
        with contextlib.closing(self._connect()) as conn:
            rows = conn.execute("SELECT card_id, report_json FROM inspections").fetchall()
        results: dict[str, dict[str, Any]] = {}
        for row in rows:
            try:
                parsed = json.loads(row["report_json"])
                if isinstance(parsed, dict):
                    results[str(row["card_id"])] = parsed
            except ValueError:
                continue
        return results

    def save(self, card_id: str, report: dict[str, Any]) -> None:
        if not card_id:
            raise ValueError("card_id must be non-empty")
        payload = json.dumps(report, separators=(",", ":"), sort_keys=True)
        fingerprint = str(report.get("image_fingerprint") or "")
        mode = str(report.get("mode") or "")
        inspected_at = str(report.get("inspected_at") or "")
        with contextlib.closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """INSERT OR REPLACE INTO inspections
                       (card_id, image_fingerprint, mode, inspected_at, report_json)
                       VALUES (?, ?, ?, ?, ?)""",
                    (card_id, fingerprint, mode, inspected_at, payload),
                )

    def delete(self, card_id: str) -> bool:
        if not card_id or not self.db_path.is_file():
            return False
        with contextlib.closing(self._connect()) as conn:
            with conn:
                cursor = conn.execute("DELETE FROM inspections WHERE card_id = ?", (card_id,))
                return cursor.rowcount > 0


# ---- 6. Deep Inspection Orchestration, Batch Runner & Compact Summary ----


def _image_fingerprint(
    library: Path,
    card: dict,
    extra_surface_images: list[Path] | None = None,
) -> str:
    """Stable fingerprint of the card's image files (relative path, mtime_ns, and byte size)."""
    lib = Path(library)
    hasher = hashlib.sha256()
    found = False
    for col in ("front_file", "back_file"):
        rel = str(card.get(col) or "").strip()
        path = _resolve_card_path(lib, rel)
        if path is not None:
            st = path.stat()
            hasher.update(f"{col}:{rel}:{st.st_mtime_ns}:{st.st_size}\n".encode())
            found = True
    for extra in extra_surface_images or ():
        extra_path = Path(extra)
        if not extra_path.is_absolute():
            extra_path = lib / extra_path
        if extra_path.is_file():
            st = extra_path.stat()
            hasher.update(f"extra:{extra_path.name}:{st.st_mtime_ns}:{st.st_size}\n".encode())
            found = True
    return hasher.hexdigest()[:24] if found else "no-images"


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def deep_inspect_card(
    library: Path,
    card: dict,
    *,
    url: str = "",
    model: str = "",
    api_key: str = "",
    provider: str = "openai_compat",
    grading_fee: float = 20.0,
    force: bool = False,
    extra_surface_images: list[Path] | None = None,
    offline_fallback: bool = True,
    save: bool = True,
) -> dict[str, Any]:
    """Run (or return cached) VLM Deep Inspection + Variation Verification + EV analysis on one card.

    Checks ``<library>/ai_inspections.sqlite`` keyed by ``card_id`` and image fingerprint unless
    ``force=True``. When no VLM endpoint/key is configured or the endpoint cannot be reached,
    falls back to deterministic ``quick_surface_prescan`` (``mode == "offline_cv"``) when
    ``offline_fallback=True``.
    """
    lib = Path(library)
    row = card if isinstance(card, dict) else {}
    card_id = str(row.get("card_id") or row.get("card_code") or "unknown").strip()
    fingerprint = _image_fingerprint(lib, row, extra_surface_images=extra_surface_images)

    prov, resolved_url, resolved_model, resolved_key = _resolve_vlm_config(
        url=url,
        model=model,
        api_key=api_key,
        provider=provider,
    )
    vlm_configured = _vlm_is_configured(prov, resolved_url, resolved_key)

    store = InspectionStore(lib)
    if not force:
        cached = store.get(card_id)
        if cached is not None and cached.get("image_fingerprint") == fingerprint:
            cached_mode = str(cached.get("mode") or "")
            # Upgrade an offline_cv cached record if a VLM is now configured
            if cached_mode == "vlm" or not vlm_configured:
                refreshed = dict(cached)
                refreshed["cached"] = True
                refreshed["ev"] = compute_grading_ev(row, grading_fee=grading_fee, ai_report=refreshed)
                refreshed["grade_probs"] = refreshed["ev"]["grade_probs"]
                return refreshed

    var_hint = _get_variation_hint(row)
    fallback_reason = ""
    result_body: dict[str, Any] | None = None

    if vlm_configured:
        packet = build_inspection_images(lib, row, extra_surface_images=extra_surface_images)
        if not packet:
            fallback_reason = "No readable front/back card images found for VLM inspection."
            if not offline_fallback:
                raise AiInspectError(fallback_reason)
        else:
            prompt = _build_inspection_prompt(row, [lbl for lbl, _ in packet], var_hint)
            schema = _inspection_json_schema(include_variation=bool(var_hint))
            try:
                raw_vlm = _call_vlm(
                    packet,
                    prompt,
                    schema,
                    url=resolved_url,
                    model=resolved_model,
                    api_key=resolved_key,
                    provider=prov,
                )
                result_body = _normalize_vlm_result(raw_vlm, var_hint)
            except AiInspectError as err:
                if not offline_fallback:
                    raise
                fallback_reason = str(err)
    else:
        fallback_reason = "No VLM endpoint or API key configured."
        if not offline_fallback:
            raise AiInspectError(fallback_reason)

    if result_body is None:
        result_body = quick_surface_prescan(lib, row, extra_surface_images=extra_surface_images)
        used_provider = "offline_cv"
        used_model = "deterministic-cv"
        raw_vlm_probs = None
    else:
        used_provider = prov
        used_model = resolved_model
        raw_vlm_probs = result_body.get("raw_vlm_grade_probs")

    # Compute final calibrated distribution and EV
    ai_signal = dict(result_body)
    if raw_vlm_probs is not None:
        ai_signal["grade_probs"] = raw_vlm_probs
    ev = compute_grading_ev(row, grading_fee=grading_fee, ai_report=ai_signal)

    report: dict[str, Any] = {
        "card_id": card_id,
        "mode": result_body["mode"],
        "provider": used_provider,
        "model": used_model,
        "inspected_at": _utc_now_iso(),
        "image_fingerprint": fingerprint,
        "cached": False,
        "surface_score": result_body["surface_score"],
        "corners_score": result_body["corners_score"],
        "edges_score": result_body["edges_score"],
        "centering_eye_appeal": result_body["centering_eye_appeal"],
        "defects": result_body["defects"],
        "grade_probs": ev["grade_probs"],
        "raw_vlm_grade_probs": raw_vlm_probs,
        "overall_summary": result_body["overall_summary"],
        "variation_status": result_body["variation_status"],
        "variation_label": result_body["variation_label"],
        "variation_confidence": result_body["variation_confidence"],
        "variation_evidence": result_body["variation_evidence"],
        "ev": ev,
        "fallback_reason": fallback_reason,
    }
    if "cv_metrics" in result_body:
        report["cv_metrics"] = result_body["cv_metrics"]

    if save and card_id:
        store.save(card_id, report)

    return report


def batch_inspect_opportunities(
    library: Path,
    rows: list[dict],
    *,
    limit: int = 25,
    min_score: int = 35,
    progress=None,
    stop=None,
    **kwargs: Any,
) -> list[dict[str, Any]]:
    """Inspect top un-inspected opportunity cards ranked by ``opportunity_score``."""
    lib = Path(library)
    store = InspectionStore(lib)
    existing = store.get_all()
    force = bool(kwargs.get("force", False))
    fee = float(_parse_float(kwargs.get("grading_fee")) or 20.0)

    prov, resolved_url, _, resolved_key = _resolve_vlm_config(
        url=str(kwargs.get("url") or ""),
        model=str(kwargs.get("model") or ""),
        api_key=str(kwargs.get("api_key") or ""),
        provider=str(kwargs.get("provider") or "openai_compat"),
    )
    vlm_configured = _vlm_is_configured(prov, resolved_url, resolved_key)

    ranked: list[tuple[float, dict]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if row.get("duplicate") == "rescan":
            continue
        card_id = str(row.get("card_id") or "").strip()
        if not card_id:
            continue

        score_val = _parse_float(row.get("opportunity_score"))
        if score_val is None:
            score_val = float(rarity.opportunity_profile(row, {"fee": fee})["opportunity_score"])
        if score_val < min_score:
            continue

        if not force and card_id in existing:
            prev = existing[card_id]
            fp = _image_fingerprint(lib, row)
            if prev.get("image_fingerprint") == fp and (prev.get("mode") == "vlm" or not vlm_configured):
                continue

        ranked.append((score_val, row))

    ranked.sort(key=lambda pair: (-pair[0], str(pair[1].get("card_id") or "")))
    selected = [row for _, row in ranked[: max(0, int(limit))]]
    total = len(selected)
    reports: list[dict[str, Any]] = []

    for done, row in enumerate(selected, start=1):
        if stop is not None and stop():
            break
        card_id = str(row.get("card_id") or "")
        report = deep_inspect_card(lib, row, **kwargs)
        reports.append(report)
        if progress is not None:
            progress(done, total, card_id)

    return reports


def summary_fields(
    report: dict | None,
    card: dict,
    grading_fee: float = 20.0,
) -> dict[str, Any]:
    """Return compact EV + AI inspection fields ready to attach to ``/api/state`` card dicts."""
    has_report = isinstance(report, dict) and bool(report)
    ev = compute_grading_ev(card, grading_fee=grading_fee, ai_report=report if has_report else None)
    defects = report.get("defects") if has_report else None
    defects_count = len(defects) if isinstance(defects, list) else 0

    return {
        "ev_net": ev["expected_net_ev"],
        "ev_expected_value": ev["expected_graded_value"],
        "ev_likely_grade": ev["most_likely_grade"],
        "ev_prob_profitable": ev["prob_profitable"],
        "ev_downside_risk": ev["downside_risk"],
        "ev_action": ev["recommended_action"],
        "ev_action_reason": ev["action_reason"],
        "ev_interpolated_grades": ev["interpolated_grades"],
        "grade_probs": ev["grade_probs"],
        "ai_inspected": has_report,
        "ai_mode": str(report.get("mode") or "") if has_report else "",
        "ai_defects_count": defects_count,
        "ai_summary": str(report.get("overall_summary") or "") if has_report else "",
        "ai_variation_status": str(report.get("variation_status") or "not_applicable") if has_report else "",
        "ai_variation_evidence": str(report.get("variation_evidence") or "") if has_report else "",
        "ai_inspected_at": str(report.get("inspected_at") or "") if has_report else "",
    }
