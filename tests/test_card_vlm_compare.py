"""Unit tests for scripts/card_vlm_compare.py."""

from __future__ import annotations

import ast
import base64
import importlib.util
import io
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "card_vlm_compare.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("card_vlm_compare", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


cvc = _load_module()


def _make_sample_vlm_json(target_grade: int = 2, ref_grade: int = 10) -> dict[str, Any]:
    return {
        "target_grade": target_grade,
        "ref_grade": ref_grade,
        "grade_delta": abs(ref_grade - target_grade),
        "subgrades_est": {
            "corners": 2.0,
            "edges": 2.5,
            "surface": 1.5,
            "centering": 6.0,
        },
        "defects_vs_ref": [
            {
                "area": "surface",
                "severity": "severe",
                "location": "center-left",
                "description": "Heavy diagonal crease breaking gloss across the portrait.",
            },
            {
                "area": "corners",
                "severity": "moderate",
                "location": "bottom-right",
                "description": "Noticeable corner rounding and paper fraying.",
            },
        ],
        "comparative_rationale": (
            "The target card exhibits a deep diagonal crease across the center-left surface "
            "and significant rounding at the bottom-right corner compared to the crisp reference."
        ),
        "single_card_summary": (
            "This card shows heavy surface creasing across the center-left portrait along with "
            "moderate bottom-right corner rounding consistent with PSA GOOD 2 condition."
        ),
    }


def _make_image(path: Path, size: tuple[int, int], mode: str = "RGB", color: Any = (120, 140, 160)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new(mode, size, color)
    im.save(path, format="PNG")
    return path


def _make_diff_record(
    tmp_path: Path,
    pair_id: str,
    *,
    card_key: str = "1986-fleer-57-jordan",
    split: str = "train",
    ref_grade: int = 10,
    target_grade: int = 2,
    alignment_ok: bool = True,
    sheet_size: tuple[int, int] = (1400, 900),
    corners_size: tuple[int, int] = (1000, 1000),
) -> dict[str, Any]:
    img_dir = tmp_path / "artifacts" / pair_id
    sheet_png = _make_image(img_dir / "sheet.png", sheet_size, mode="RGBA", color=(80, 90, 100, 255))
    corners_png = _make_image(img_dir / "corners.png", corners_size, mode="RGB", color=(200, 180, 160))
    ref_aligned = _make_image(img_dir / "ref_aligned.png", (600, 840))
    target_aligned = _make_image(img_dir / "target_aligned.png", (600, 840))
    return {
        "pair_id": pair_id,
        "card_key": card_key,
        "split": split,
        "pair_type": "gem_vs_low",
        "grade_delta": abs(ref_grade - target_grade),
        "alignment_ok": alignment_ok,
        "ref": {
            "id": f"{pair_id}_ref",
            "source": "psa_scans",
            "grade": ref_grade,
            "title": "1986 Fleer #57 Michael Jordan RC",
            "psa_cert": "11111111",
            "front_path": str(ref_aligned),
            "back_path": str(img_dir / "ref_back.png"),
            "already_cropped": True,
        },
        "target": {
            "id": f"{pair_id}_target",
            "source": "psa_scans",
            "grade": target_grade,
            "title": "1986 Fleer #57 Michael Jordan RC",
            "psa_cert": "22222222",
            "front_path": str(target_aligned),
            "back_path": str(img_dir / "target_back.png"),
            "already_cropped": True,
        },
        "cv_metrics": {
            "alignment_corr": 0.9412345,
            "shift_dx": -1.5,
            "shift_dy": 2.25,
            "corners": {"tl": 0.0812, "tr": 0.0641, "bl": 0.1123, "br": 0.2945},
            "edges": {"top": 0.04, "bottom": 0.12, "left": 0.05, "right": 0.09},
            "surface": {"ssim": 0.78123, "l1_diff": 0.14567},
            "centering": {"ref_lr": 0.51, "target_lr": 0.58},
        },
        "artifacts": {
            "ref_aligned": str(ref_aligned),
            "target_aligned": str(target_aligned),
            "sheet_png": str(sheet_png),
            "corners_png": str(corners_png),
        },
    }


def _mock_http_response(content: str, status_code: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    if status_code >= 400:
        resp.raise_for_status.side_effect = requests.HTTPError(f"HTTP {status_code}")
    else:
        resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "id": "chatcmpl-test",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": content,
                },
            }
        ],
    }
    return resp


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec) + "\n")


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# 1. Dependency & tier-label constraints
# ---------------------------------------------------------------------------


def test_only_stdlib_requests_and_pil_imported() -> None:
    tree = ast.parse(SCRIPT_PATH.read_text(encoding="utf-8"))
    forbidden = {"torch", "cv2", "scipy", "numpy", "transformers", "peft", "skimage"}
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module.split(".")[0])
    assert imported_roots.isdisjoint(forbidden), f"Forbidden imports found: {imported_roots & forbidden}"
    assert "requests" in imported_roots
    assert "PIL" in imported_roots


def test_psa_tier_labels_match_trainer_conventions() -> None:
    expected = {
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
    assert cvc.PSA_TIER_LABELS == expected


# ---------------------------------------------------------------------------
# 2. Image resizing to multiples of 28px & base64 JPEG encoding
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("orig_size", "max_side"),
    [
        ((1500, 900), cvc.SHEET_MAX_SIDE),
        ((900, 1500), cvc.SHEET_MAX_SIDE),
        ((1024, 1024), cvc.CORNERS_MAX_SIDE),
        ((500, 300), cvc.SHEET_MAX_SIDE),
        ((720, 405), cvc.SHEET_MAX_SIDE),
        ((12, 19), cvc.CORNERS_MAX_SIDE),
        ((728, 364), cvc.SHEET_MAX_SIDE),
        ((800, 600), 500),
    ],
)
def test_resize_to_multiple_of_28(orig_size: tuple[int, int], max_side: int) -> None:
    im = Image.new("RGB", orig_size, (50, 100, 150))
    resized = cvc.resize_to_multiple_of_28(im, max_side=max_side)
    w, h = resized.size
    assert w % 28 == 0 and h % 28 == 0
    assert w >= 28 and h >= 28
    assert max(w, h) <= max_side


def test_encode_image_data_url_jpeg_and_dimensions(tmp_path: Path) -> None:
    sheet_path = _make_image(tmp_path / "sheet.png", (1450, 950), mode="RGBA", color=(10, 20, 30, 128))
    corners_path = _make_image(tmp_path / "corners.png", (1100, 880), mode="RGB", color=(220, 210, 200))

    sheet_uri = cvc.encode_image_data_url(sheet_path, max_side=cvc.SHEET_MAX_SIDE)
    corners_uri = cvc.encode_image_data_url(corners_path, max_side=cvc.CORNERS_MAX_SIDE)

    assert sheet_uri.startswith("data:image/jpeg;base64,")
    assert corners_uri.startswith("data:image/jpeg;base64,")

    for uri, limit in ((sheet_uri, cvc.SHEET_MAX_SIDE), (corners_uri, cvc.CORNERS_MAX_SIDE)):
        raw_bytes = base64.b64decode(uri.split(",", 1)[1])
        with Image.open(io.BytesIO(raw_bytes)) as decoded:
            assert decoded.format == "JPEG"
            w, h = decoded.size
            assert w % 28 == 0 and h % 28 == 0
            assert max(w, h) <= limit


# ---------------------------------------------------------------------------
# 3. Prompt formatting & payload construction
# ---------------------------------------------------------------------------


def test_prompt_formatting_includes_grades_title_and_cv_metrics(tmp_path: Path) -> None:
    rec = _make_diff_record(tmp_path, "pair_001", ref_grade=10, target_grade=2)
    prompt = cvc.build_comparison_prompt(rec)

    assert "1986 Fleer #57 Michael Jordan RC" in prompt
    assert "PSA 10 (GEM-MT 10)" in prompt
    assert "PSA 2 (GOOD 2)" in prompt
    assert "Grade delta: 8" in prompt
    assert "alignment_corr: 0.9412" in prompt
    assert "shift_dx: -1.5" in prompt
    assert "shift_dy: 2.25" in prompt
    assert "corners:" in prompt
    assert "edges:" in prompt
    assert "surface:" in prompt
    assert "centering:" in prompt
    for key in (
        "target_grade",
        "ref_grade",
        "grade_delta",
        "subgrades_est",
        "defects_vs_ref",
        "comparative_rationale",
        "single_card_summary",
    ):
        assert f'"{key}"' in prompt


def test_build_vlm_payload_structure(tmp_path: Path) -> None:
    rec = _make_diff_record(tmp_path, "pair_payload")
    payload = cvc.build_vlm_payload(
        rec,
        "data:image/jpeg;base64,SHEET",
        "data:image/jpeg;base64,CORNERS",
        model="card-reader",
        temperature=0.0,
    )
    assert payload["model"] == "card-reader"
    assert payload["temperature"] == 0.0
    assert len(payload["messages"]) == 2
    user_content = payload["messages"][1]["content"]
    img_urls = [item["image_url"]["url"] for item in user_content if item["type"] == "image_url"]
    assert img_urls == ["data:image/jpeg;base64,SHEET", "data:image/jpeg;base64,CORNERS"]


# ---------------------------------------------------------------------------
# 4. Raw & fenced JSON parsing + validation + retry behavior
# ---------------------------------------------------------------------------


def test_parse_vlm_json_raw_fenced_and_prose_wrapped() -> None:
    sample = _make_sample_vlm_json(target_grade=1, ref_grade=10)
    raw = json.dumps(sample)
    fenced_json = f"```json\n{raw}\n```"
    fenced_plain = f"```\n{raw}\n```"
    prose_wrapped = (
        "Here is the {card} analysis you requested:\n"
        f"```json\n{raw}\n```\n"
        "Let me know if you need anything else."
    )
    braces_in_desc = dict(sample)
    braces_in_desc["defects_vs_ref"] = [
        {
            "area": "surface",
            "severity": "severe",
            "location": "center",
            "description": "Scuff near {emblem} border.",
        }
    ]
    inline_prose = f"Analysis: {json.dumps(braces_in_desc)} Done."

    for text in (raw, fenced_json, fenced_plain, prose_wrapped):
        parsed = cvc.parse_vlm_json(text)
        assert parsed["target_grade"] == 1
        assert parsed["ref_grade"] == 10
        assert parsed["grade_delta"] == 9
        assert parsed["subgrades_est"]["surface"] == 1.5
        assert len(parsed["defects_vs_ref"]) == 2

    parsed_braces = cvc.parse_vlm_json(inline_prose)
    assert "{emblem}" in parsed_braces["defects_vs_ref"][0]["description"]


@pytest.mark.parametrize(
    "mutator",
    [
        lambda d: d.pop("single_card_summary"),
        lambda d: d.update({"target_grade": 11}),
        lambda d: d.update({"ref_grade": True}),
        lambda d: d["subgrades_est"].pop("corners"),
        lambda d: d["subgrades_est"].update({"surface": 0.5}),
        lambda d: d.update({"defects_vs_ref": [{"area": "surface", "severity": "severe"}]}),
        lambda d: d.update({"comparative_rationale": "   "}),
    ],
)
def test_parse_vlm_json_rejects_invalid_schema(mutator) -> None:
    bad = _make_sample_vlm_json()
    mutator(bad)
    with pytest.raises(ValueError):
        cvc.parse_vlm_json(json.dumps(bad))


def test_call_vlm_retries_on_malformed_json_with_temp_0_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = _make_diff_record(tmp_path, "pair_retry_ok")
    valid = _make_sample_vlm_json(target_grade=2, ref_grade=10)

    seen_payloads: list[dict[str, Any]] = []
    responses = [
        _mock_http_response("not valid json at all"),
        _mock_http_response('{"target_grade": 2}'),  # missing required keys
        _mock_http_response(f"```json\n{json.dumps(valid)}\n```"),
    ]

    def fake_post(self, url, *, json=None, timeout=None, **kwargs):
        seen_payloads.append(json)
        return responses[len(seen_payloads) - 1]

    monkeypatch.setattr(requests.Session, "post", fake_post)

    with requests.Session() as sess:
        parsed, attempts = cvc.call_vlm_with_retries(
            sess,
            rec,
            "data:image/jpeg;base64,AAA",
            "data:image/jpeg;base64,BBB",
            vlm_url="http://127.0.0.1:8001/v1/chat/completions",
            model="card-reader",
            timeout=30.0,
        )

    assert attempts == 3
    assert parsed["target_grade"] == 2
    assert [p["temperature"] for p in seen_payloads] == [0.0, 0.1, 0.1]


def test_call_vlm_fails_after_two_retries_exhausted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = _make_diff_record(tmp_path, "pair_retry_fail")
    calls: list[float] = []

    def fake_post(self, url, *, json=None, timeout=None, **kwargs):
        calls.append(json["temperature"])
        return _mock_http_response("still broken {{{")

    monkeypatch.setattr(requests.Session, "post", fake_post)

    with requests.Session() as sess:
        with pytest.raises(RuntimeError, match="after 3 attempt"):
            cvc.call_vlm_with_retries(
                sess,
                rec,
                "data:image/jpeg;base64,AAA",
                "data:image/jpeg;base64,BBB",
            )

    assert calls == [0.0, 0.1, 0.1]


# ---------------------------------------------------------------------------
# 5. Deterministic 50/50 A/B randomization & LoRA export schemas
# ---------------------------------------------------------------------------


def test_deterministic_50_50_ab_randomization(tmp_path: Path) -> None:
    vlm = _make_sample_vlm_json(target_grade=3, ref_grade=10)
    a_count = 0
    b_count = 0

    for i in range(400):
        pid = f"card_pair_{i:04d}"
        first = cvc.choose_ab_order(pid)
        second = cvc.choose_ab_order(pid)
        assert first == second

        rec = {
            "pair_id": pid,
            "card_key": "1989-upperdeck-1-griffey",
            "split": "train",
            "ref": {"grade": 10, "front_path": "/ref_front.png"},
            "target": {"grade": 3, "front_path": "/target_front.png"},
            "artifacts": {
                "ref_aligned": f"/aligned/{pid}_ref.png",
                "target_aligned": f"/aligned/{pid}_target.png",
            },
        }
        pw = cvc.build_lora_pairwise_compare_record(rec, vlm)
        resp = pw["response_json"]
        assert resp["higher_card"] in ("A", "B")
        assert resp["grade_delta"] == 7
        assert len(pw["images"]) == 2
        assert len(resp["key_differences"]) == 2

        if resp["higher_card"] == "A":
            a_count += 1
            assert resp["grade_a"] == 10 and resp["grade_b"] == 3
            assert pw["images"] == [f"/aligned/{pid}_ref.png", f"/aligned/{pid}_target.png"]
            assert all("Card B" in diff for diff in resp["key_differences"])
        else:
            b_count += 1
            assert resp["grade_a"] == 3 and resp["grade_b"] == 10
            assert pw["images"] == [f"/aligned/{pid}_target.png", f"/aligned/{pid}_ref.png"]
            assert all("Card A" in diff for diff in resp["key_differences"])

    ratio_a = a_count / (a_count + b_count)
    assert 0.42 <= ratio_a <= 0.58, f"Expected ~50/50 split, got A={a_count}, B={b_count}"


def test_lora_defect_rationale_export_schema(tmp_path: Path) -> None:
    rec = _make_diff_record(tmp_path, "pair_rationale", ref_grade=10, target_grade=4)
    vlm = _make_sample_vlm_json(target_grade=4, ref_grade=10)
    out = cvc.build_lora_defect_rationale_record(rec, vlm)

    assert out["pair_id"] == "pair_rationale"
    assert out["card_key"] == "1986-fleer-57-jordan"
    assert out["split"] == "train"
    assert out["psa_grade"] == 4
    assert out["grade_label"] == "VG-EX 4"
    assert out["images"] == [rec["artifacts"]["target_aligned"], rec["artifacts"]["corners_png"]]
    assert isinstance(out["prompt"], str) and len(out["prompt"]) > 20

    rj = out["response_json"]
    assert rj["psa_grade"] == 4
    assert rj["grade_label"] == "VG-EX 4"
    assert rj["subgrades"] == vlm["subgrades_est"]
    assert rj["defects"] == vlm["defects_vs_ref"]
    assert rj["summary"] == vlm["single_card_summary"]


# ---------------------------------------------------------------------------
# 6. Pipeline end-to-end: alignment filter, resumability, backfill, dry-run
# ---------------------------------------------------------------------------


def test_pipeline_resumability_no_duplicates_and_alignment_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diffs_path = tmp_path / "cv_diffs.jsonl"
    out_dir = tmp_path / "out"

    records = [
        _make_diff_record(tmp_path, "pair_1", target_grade=1, alignment_ok=True),
        _make_diff_record(tmp_path, "pair_unaligned", target_grade=3, alignment_ok=False),
        _make_diff_record(tmp_path, "pair_2", target_grade=5, alignment_ok=True),
        _make_diff_record(tmp_path, "pair_3", target_grade=7, alignment_ok=True),
    ]
    _write_jsonl(diffs_path, records)

    post_calls: list[str] = []

    def fake_post(self, url, *, json=None, timeout=None, **kwargs):
        post_calls.append(url)
        # Extract target grade from prompt so mock response stays consistent
        prompt_text = json["messages"][1]["content"][-1]["text"]
        target_g = 1
        for g in range(1, 11):
            if f"Target card grade: PSA {g} (" in prompt_text:
                target_g = g
                break
        return _mock_http_response(json_module.dumps(_make_sample_vlm_json(target_grade=target_g, ref_grade=10)))

    json_module = json
    monkeypatch.setattr(requests.Session, "post", fake_post)

    # Pass 1: process max 2 pairs (unaligned row should be skipped)
    stats1 = cvc.run_pipeline(diffs_path=diffs_path, out_dir=out_dir, workers=1, max_pairs=2)
    assert stats1["eligible"] == 3
    assert stats1["skipped_unaligned"] == 1
    assert stats1["processed"] == 2
    assert len(post_calls) == 2

    comp1 = _read_jsonl(out_dir / cvc.VLM_COMPARISONS_FILENAME)
    rat1 = _read_jsonl(out_dir / cvc.LORA_RATIONALE_FILENAME)
    pw1 = _read_jsonl(out_dir / cvc.LORA_PAIRWISE_FILENAME)
    assert [r["pair_id"] for r in comp1] == ["pair_1", "pair_2"]
    assert [r["pair_id"] for r in rat1] == ["pair_1", "pair_2"]
    assert [r["pair_id"] for r in pw1] == ["pair_1", "pair_2"]

    # Pass 2: resume with max_pairs=0 -> only pair_3 should call VLM, no duplicates
    stats2 = cvc.run_pipeline(diffs_path=diffs_path, out_dir=out_dir, workers=2, max_pairs=0)
    assert stats2["skipped_existing"] == 2
    assert stats2["processed"] == 1
    assert len(post_calls) == 3

    for filename in (
        cvc.VLM_COMPARISONS_FILENAME,
        cvc.LORA_RATIONALE_FILENAME,
        cvc.LORA_PAIRWISE_FILENAME,
    ):
        rows = _read_jsonl(out_dir / filename)
        ids = [r["pair_id"] for r in rows]
        assert len(ids) == 3
        assert set(ids) == {"pair_1", "pair_2", "pair_3"}

    # Pass 3: full re-run is a complete no-op
    stats3 = cvc.run_pipeline(diffs_path=diffs_path, out_dir=out_dir, workers=2, max_pairs=0)
    assert stats3["processed"] == 0
    assert stats3["skipped_existing"] == 3
    assert len(post_calls) == 3

    # Pass 4: --include-unaligned processes only the previously skipped unaligned pair
    stats4 = cvc.run_pipeline(
        diffs_path=diffs_path, out_dir=out_dir, workers=1, include_unaligned=True
    )
    assert stats4["eligible"] == 4
    assert stats4["skipped_unaligned"] == 0
    assert stats4["skipped_existing"] == 3
    assert stats4["processed"] == 1
    assert len(post_calls) == 4


def test_resume_backfills_missing_lora_entry_without_vlm_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diffs_path = tmp_path / "cv_diffs.jsonl"
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True)

    rec = _make_diff_record(tmp_path, "pair_crash", target_grade=6)
    _write_jsonl(diffs_path, [rec])

    vlm = _make_sample_vlm_json(target_grade=6, ref_grade=10)
    comp_rec = cvc.build_vlm_comparison_record(rec, vlm, model="card-reader", attempts=1)
    rat_rec = cvc.build_lora_defect_rationale_record(rec, vlm)
    _write_jsonl(out_dir / cvc.VLM_COMPARISONS_FILENAME, [comp_rec])
    _write_jsonl(out_dir / cvc.LORA_RATIONALE_FILENAME, [rat_rec])
    # Pairwise file intentionally missing to simulate mid-write crash

    def fail_if_called(*args, **kwargs):
        raise AssertionError("VLM should not be called when resuming an already-completed pair_id")

    monkeypatch.setattr(requests.Session, "post", fail_if_called)

    stats = cvc.run_pipeline(diffs_path=diffs_path, out_dir=out_dir, workers=1)
    assert stats["processed"] == 0
    assert stats["backfilled"] == 1
    assert len(_read_jsonl(out_dir / cvc.LORA_RATIONALE_FILENAME)) == 1
    pw_rows = _read_jsonl(out_dir / cvc.LORA_PAIRWISE_FILENAME)
    assert [r["pair_id"] for r in pw_rows] == ["pair_crash"]


def test_dry_run_validates_without_calling_vlm_or_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diffs_path = tmp_path / "cv_diffs.jsonl"
    out_dir = tmp_path / "dry_out"
    records = [
        _make_diff_record(tmp_path, "pair_dry_1", target_grade=2),
        _make_diff_record(tmp_path, "pair_dry_2", target_grade=8),
    ]
    _write_jsonl(diffs_path, records)

    def fail_if_called(*args, **kwargs):
        raise AssertionError("requests.Session.post must not be called in --dry-run mode")

    monkeypatch.setattr(requests.Session, "post", fail_if_called)

    rc = cvc.main(["--diffs", str(diffs_path), "--out-dir", str(out_dir), "--dry-run"])
    assert rc == 0
    assert not (out_dir / cvc.VLM_COMPARISONS_FILENAME).exists()
    assert not (out_dir / cvc.LORA_RATIONALE_FILENAME).exists()
    assert not (out_dir / cvc.LORA_PAIRWISE_FILENAME).exists()


def test_cli_main_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    diffs_path = tmp_path / "cv_diffs.jsonl"
    out_dir = tmp_path / "cli_out"
    _write_jsonl(
        diffs_path,
        [
            _make_diff_record(tmp_path, "cli_pair_a", target_grade=3),
            _make_diff_record(tmp_path, "cli_pair_b", target_grade=9),
        ],
    )

    def fake_post(self, url, *, json=None, timeout=None, **kwargs):
        assert url == "http://127.0.0.1:8001/v1/chat/completions"
        assert json["model"] == "card-reader"
        assert timeout == 45.0
        return _mock_http_response(json_mod.dumps(_make_sample_vlm_json(target_grade=3, ref_grade=10)))

    json_mod = json
    monkeypatch.setattr(requests.Session, "post", fake_post)

    rc = cvc.main(
        [
            "--diffs",
            str(diffs_path),
            "--out-dir",
            str(out_dir),
            "--workers",
            "2",
            "--timeout",
            "45",
        ]
    )
    assert rc == 0
    assert len(_read_jsonl(out_dir / cvc.VLM_COMPARISONS_FILENAME)) == 2
    assert len(_read_jsonl(out_dir / cvc.LORA_RATIONALE_FILENAME)) == 2
    assert len(_read_jsonl(out_dir / cvc.LORA_PAIRWISE_FILENAME)) == 2
