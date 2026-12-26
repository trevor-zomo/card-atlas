"""Tests for scripts/build_vlm_distill_dataset.py and scripts/eval_vision_and_vlm.py.

The pure-Python parts run in the plain .venv; anything that needs torch is skipped without it.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import math
import random
import re
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


bd = _load("build_vlm_distill_dataset")
ev = _load("eval_vision_and_vlm")


# =========================================================================================================
# The LoRA trainer's own definitions, read from its source (it imports torch/peft, so it is not imported)
# =========================================================================================================


def _trainer_namespace() -> dict[str, Any]:
    tree = ast.parse((SCRIPTS / "train_psa_grader_lora.py").read_text())
    wanted_assign = {"PSA_TIER_LABELS", "GRADING_PROMPT", "IMAGE_KEYS", "IMAGE_LABELS", "GRADE_JSON_RE"}
    wanted_funcs = {"build_user_messages", "target_json_str", "parse_predicted_grade", "evaluate_split"}
    body: list[ast.stmt] = []
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id in wanted_assign for t in targets):
                body.append(node)
        elif isinstance(node, ast.FunctionDef) and node.name in wanted_funcs:
            node.decorator_list = []  # @torch.no_grad()
            body.append(node)
    module = ast.Module(body=body, type_ignores=[])
    ns: dict[str, Any] = {"json": json, "math": math, "random": random, "re": re, "time": time,
                          "defaultdict": defaultdict, "Any": Any}
    exec(compile(module, "train_psa_grader_lora.py", "exec"), ns)  # noqa: S102 - trusted repo source
    return ns


TRAINER = _trainer_namespace()


def test_constants_match_lora_trainer():
    assert bd.PSA_TIER_LABELS == TRAINER["PSA_TIER_LABELS"]
    assert bd.IMAGE_KEYS == TRAINER["IMAGE_KEYS"]
    assert bd.IMAGE_LABELS == TRAINER["IMAGE_LABELS"]


def test_user_content_matches_trainer_build_user_messages():
    trainer_msgs = TRAINER["build_user_messages"]()
    ours = [{"role": "user", "content": bd.build_user_content(bd.IMAGE_LABELS, TRAINER["GRADING_PROMPT"])}]
    assert ours == trainer_msgs


def test_defect_prompt_keeps_trainer_prompt_header_for_six_views():
    prompt = bd.defect_prompt(list(bd.IMAGE_LABELS))
    trainer_lines = TRAINER["GRADING_PROMPT"].split("\n")
    assert prompt.split("\n")[:3] == trainer_lines[:3]


def _score_of_lora(answers: list[str]) -> dict[str, Any]:
    """What the trainer makes of a model that gives these answers to cards of grade 1, 2, 3 and so on."""
    processor, model = MagicMock(), MagicMock()
    processor.return_value.to.return_value = {"input_ids": np.zeros((1, 2))}
    model.generate.return_value = np.zeros((1, 3))
    processor.decode.side_effect = answers
    cards = [{"grade": g, "images": [], "record": {"sport": "Baseball"}} for g in range(1, len(answers) + 1)]
    return TRAINER["evaluate_split"](model, processor, cards, "cpu")


def test_a_lora_that_answers_nothing_readable_scores_worse_than_one_that_is_wrong():
    wrong = _score_of_lora([json.dumps({"psa_grade": max(1, g - 2)}) for g in range(1, 11)])
    mute = _score_of_lora(["!!!!!!!!"] * 10)
    assert (wrong["mae"], wrong["n"], wrong["evaluated"]) == (1.7, 10, 10)
    assert (mute["mae"], mute["n"], mute["evaluated"], mute["parse_fail"]) == (7, 10, 0, 10)
    assert mute["exact_acc"] == mute["within1_acc"] == 0


def test_assistant_target_serialization_matches_trainer():
    msgs = bd.build_messages(["front"], "p", {"psa_grade": 9, "grade_label": "MINT 9"})
    assert msgs[1]["content"] == TRAINER["target_json_str"](9)


def test_ab_order_matches_card_vlm_compare():
    pytest.importorskip("requests")
    pytest.importorskip("PIL")
    cvc = _load("card_vlm_compare")
    for i in range(200):
        pid = f"pair-{i}"
        assert bd.choose_ab_order(pid) == cvc.choose_ab_order(pid)


def test_ab_order_is_roughly_balanced():
    a = sum(bd.choose_ab_order(f"card::{i}") for i in range(2000))
    assert 900 < a < 1100


# =========================================================================================================
# Fixtures: a small card_vlm_compare.py output tree
# =========================================================================================================


def _touch(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xd8\xff")
    return str(path)


CV = {
    "alignment_corr": 0.82,
    "corners": {"tl": 0.05, "tr": 0.31, "bl": 0.02, "br": 0.11, "mean_wear": 0.1225},
    "edges": {"top": 0.04, "bottom": 0.22, "left": 0.01, "right": 0.03, "mean_wear": 0.075},
    "surface": {"interior_ssim": 0.913, "crease_peak": 0.18, "defect_area_pct": 1.7, "worst_quadrant": "br"},
    "centering": {"target_lr": "62/38", "target_tb": "55/45", "ref_lr": "51/49", "ref_tb": "50/50"},
}


def _vlm(target_grade: int, ref_grade: int, **over: Any) -> dict[str, Any]:
    v = {
        "target_grade": target_grade,
        "ref_grade": ref_grade,
        "grade_delta": abs(ref_grade - target_grade),
        "subgrades_est": {"corners": 7.5, "edges": 8.0, "surface": 8.5, "centering": 7.0},
        "defects_vs_ref": [
            {"area": "corners", "severity": "minor", "location": "top-right", "description": "light whitening"},
            {"area": "edges", "severity": "minor", "location": "bottom", "description": "a small chip"},
        ],
        "comparative_rationale": "The target shows corner whitening the reference lacks.",
        "single_card_summary": "Sharp card with light corner whitening and a small bottom-edge chip.",
    }
    v.update(over)
    return v


def _pair(tmp: Path, pid: str, *, ref_grade: int = 10, tgt_grade: int = 8, split: str = "train", **over: Any):
    pdir = tmp / "cv" / "pairs" / pid
    rec = {
        "pair_id": pid,
        "card_key": over.pop("card_key", f"2018 Prizm {pid}"),
        "split": split,
        "pair_type": "vs_anchor",
        "grade_delta": ref_grade - tgt_grade,
        "alignment_ok": True,
        "ref": {"id": f"{pid}-ref", "source": "cc", "grade": ref_grade, "psa_cert": f"9{len(pid)}{pid[-1:]}11",
                "front_path": "ref.jpg", "back_path": "refb.jpg", "already_cropped": False},
        "target": {"id": f"{pid}-tgt", "source": "rea", "grade": tgt_grade, "psa_cert": f"8{len(pid)}{pid[-1:]}22",
                   "front_path": "tgt.jpg", "back_path": "tgtb.jpg", "already_cropped": False, "sport": "basketball"},
        "cv_metrics": CV,
        "artifacts": {
            "ref_aligned": _touch(pdir / "ref_aligned.jpg"),
            "target_aligned": _touch(pdir / "target_aligned.jpg"),
            "sheet_png": _touch(pdir / "comparison_sheet.png"),
            "corners_png": _touch(pdir / "corners_sheet.png"),
        },
        "model": "card-reader",
        "attempts": 1,
        "vlm": _vlm(tgt_grade, ref_grade),
    }
    rec.update(over)
    return rec


def _write_jsonl(path: Path, rows: list[Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        for r in rows:
            f.write((r if isinstance(r, str) else json.dumps(r)) + "\n")
    return path


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


@pytest.fixture()
def tree(tmp_path: Path) -> dict[str, Any]:
    good = _pair(tmp_path, "good1")
    good_val = _pair(tmp_path, "goodv", ref_grade=9, tgt_grade=8, split="val")
    halluc = _pair(tmp_path, "halluc")
    halluc["vlm"] = _vlm(5, 10)  # truth is PSA 8
    malformed = _pair(tmp_path, "malf")
    malformed["vlm"] = {"target_grade": 8}
    missing_img = _pair(tmp_path, "noimg")
    missing_img["artifacts"]["target_aligned"] = str(tmp_path / "nowhere" / "target_aligned.jpg")
    missing_img["artifacts"]["ref_aligned"] = str(tmp_path / "nowhere" / "ref_aligned.jpg")
    leak_id = _pair(tmp_path, "leakid")
    leak_cert = _pair(tmp_path, "leakcert")
    leak_issue = _pair(tmp_path, "leakissue", card_key="1986 Fleer Jordan 57")
    test_split = _pair(tmp_path, "testsplit", split="test")
    rows = [good, good_val, halluc, malformed, missing_img, leak_id, leak_cert, leak_issue, test_split]
    comparisons = _write_jsonl(tmp_path / "vlm" / "vlm_comparisons.jsonl", [*rows, "{not json"])
    heldout = _write_jsonl(
        tmp_path / "ds" / "val.jsonl",
        [
            {"id": "leakid-tgt", "grade": 8, "sport": "basketball", "paths": {}},
            {"id": "zzz", "psa_cert": leak_cert["ref"]["psa_cert"], "grade": 10},
            {"id": "yyy", "issue_key": "1986 Fleer Jordan 57", "grade": 9},
        ],
    )
    return {"tmp": tmp_path, "comparisons": comparisons, "heldout": heldout, "rows": rows}


def _run(tree: dict[str, Any], **kw: Any) -> tuple[dict[str, Any], list[dict], list[dict]]:
    out = tree["tmp"] / "out"
    stats = bd.run(out_dir=out, comparisons=tree["comparisons"], heldout=[tree["heldout"]], **kw)
    return stats, _read_jsonl(out / bd.TRAIN_FILENAME), _read_jsonl(out / bd.VAL_FILENAME)


# =========================================================================================================
# Build: quality filtering, leakage, schema
# =========================================================================================================


def test_only_clean_pairs_survive(tree):
    stats, train, val = _run(tree)
    pair_ids = {e["pair_id"] for e in train + val}
    assert pair_ids == {"good1", "goodv"}
    f = stats["filtered"]
    assert f["malformed_json_line"] == 1
    assert f["malformed_vlm_json"] == 1
    assert f["hallucinated_grade"] == 1
    assert f["missing_image_file"] == 2  # defect + pairwise example of the missing-image pair
    assert f["heldout_overlap"] == 6  # 3 leaking pairs x 2 tasks
    assert f["test_split_pair"] == 2


def test_heldout_filter_catches_id_cert_and_issue_key(tree):
    _, train, val = _run(tree)
    out = train + val
    assert not any(e["pair_id"].startswith("leak") for e in out)
    held = bd.HeldOut()
    held.load(tree["heldout"])
    for e in out:
        assert not held.hits(e["issue_key"], [{"id": c} for c in e["card_id"].split("|")])


def test_split_verification_reports_clean(tree):
    stats, train, val = _run(tree)
    sv = stats["split_verification"]
    assert sv["ok"] is True
    assert sv["heldout_records"] == 3
    assert sv["train_val_issue_overlap"] == 0
    assert sv["heldout_leaks_in_output"] == 0
    assert {e["issue_key"] for e in train}.isdisjoint({e["issue_key"] for e in val})
    assert {e["split"] for e in train} == {"train"} and {e["split"] for e in val} == {"val"}


def test_every_example_matches_trainer_chat_schema(tree):
    _, train, val = _run(tree)
    assert train and val
    for ex in train + val:
        assert bd.validate_example_schema(ex) == []
        user, assistant = ex["messages"]
        placeholders = [p for p in user["content"] if p["type"] == "image"]
        assert len(placeholders) == len(ex["images"]) == len(ex["image_labels"])
        assert user["content"][0] == {"type": "text", "text": f"[{ex['image_labels'][0]}]"}
        json.loads(assistant["content"])


def test_grade_labelled_sheets_never_used_as_images(tree):
    _, train, val = _run(tree)
    for ex in train + val:
        for p in ex["images"]:
            assert Path(p).name not in ("comparison_sheet.png", "corners_sheet.png")


def test_defect_example_content(tree):
    _, train, _ = _run(tree)
    ex = next(e for e in train if e["task"] == bd.TASK_DEFECT and e["pair_id"] == "good1")
    body = json.loads(ex["messages"][1]["content"])
    assert body["psa_grade"] == 8 and body["grade_label"] == "NM-MT 8"
    assert ex["grade"] == 8 and ex["sport"] == "basketball"
    assert set(body["subgrades"]) == {"corners", "edges", "surface", "centering"}
    r = body["rationale"]
    order = [r.index(w) for w in ("Corners", "Edges", "Surface", "Centering", "Final grade PSA 8")]
    assert order == sorted(order)
    assert "62/38 L/R" in r
    assert ex["image_labels"] == ["front"]  # uncropped back is a slab photo with the label: left out
    assert ex["images"][0].endswith("target_aligned.jpg")


def test_pairwise_example_is_grounded_and_correct(tree):
    _, train, _ = _run(tree)
    ex = next(e for e in train if e["task"] == bd.TASK_PAIRWISE and e["pair_id"] == "good1")
    body = json.loads(ex["messages"][1]["content"])
    higher_is_a = bd.choose_ab_order("good1")
    assert body["higher_card"] == ("A" if higher_is_a else "B")
    assert (body["grade_a"], body["grade_b"]) == ((10, 8) if higher_is_a else (8, 10))
    assert body["grade_delta"] == 2
    tgt_slot = 1 if higher_is_a else 0
    assert ex["images"][tgt_slot].endswith("target_aligned.jpg")
    lower = "B" if higher_is_a else "A"
    text = " ".join(body["key_differences"])
    assert f"Card {lower} shows more wear, worst at the top-right corner (CV wear 0.31" in text
    assert "bottom edge (CV wear 0.22" in text
    assert "interior SSIM 0.91" in text and "1.70% defect area" in text
    a_cen, b_cen = ("51/49", "62/38") if higher_is_a else ("62/38", "51/49")
    assert f"Card A {a_cen} L/R" in text and f"Card B {b_cen} L/R" in text


def test_tied_pairs_are_dropped(tmp_path):
    tie = _pair(tmp_path, "tie", ref_grade=9, tgt_grade=9)
    comps = _write_jsonl(tmp_path / "vlm_comparisons.jsonl", [tie])
    stats = bd.run(out_dir=tmp_path / "o", comparisons=comps, tasks=(bd.TASK_PAIRWISE,))
    assert stats["filtered"]["pairwise_compare:tied_grades"] == 1


def test_hallucinated_grade_threshold_is_inclusive_of_one(tmp_path):
    near = _pair(tmp_path, "near")
    near["vlm"] = _vlm(9, 10)  # truth 8: off by exactly one -> kept
    far = _pair(tmp_path, "far")
    far["vlm"] = _vlm(8, 8)  # ref truth 10: off by two -> dropped
    comps = _write_jsonl(tmp_path / "vlm_comparisons.jsonl", [near, far])
    stats = bd.run(out_dir=tmp_path / "o", comparisons=comps)
    assert stats["filtered"]["hallucinated_grade"] == 1
    assert stats["total"]["train"] + stats["total"]["val"] == 2


def test_defects_phrased_against_reference_are_dropped(tmp_path):
    rec = _pair(tmp_path, "refword")
    rec["vlm"]["defects_vs_ref"].append(
        {"area": "surface", "severity": "minor", "location": "center", "description": "duller than the reference"}
    )
    comps = _write_jsonl(tmp_path / "vlm_comparisons.jsonl", [rec])
    stats = bd.run(out_dir=tmp_path / "o", comparisons=comps, tasks=(bd.TASK_DEFECT,))
    ex = _read_jsonl(tmp_path / "o" / bd.TRAIN_FILENAME)[0]
    body = json.loads(ex["messages"][1]["content"])
    assert all("reference" not in d["description"] for d in body["defects"])
    assert stats["notes"]["defects_phrased_against_reference_dropped"] == 1


def test_six_view_crops_used_when_slab_is_in_dataset(tmp_path):
    ds = tmp_path / "ds"
    paths = {k: f"cards/psa8/x/{k}.jpg" for k in bd.IMAGE_KEYS}
    for rel in paths.values():
        _touch(ds / rel)
    _write_jsonl(ds / "train.jsonl", [{"id": "six-tgt", "grade": 8, "sport": "baseball", "paths": paths}])
    _write_jsonl(ds / "val.jsonl", [{"id": "other", "grade": 9}])
    _write_jsonl(ds / "test.jsonl", [{"id": "six-ref", "grade": 10}])  # the pair's ref is held out
    keep = _pair(tmp_path, "six")
    keep["ref"]["id"] = "free-ref"
    keep["target"]["id"] = "six-tgt"
    leak = _pair(tmp_path, "sixleak")
    leak["ref"]["id"] = "six-ref"
    comps = _write_jsonl(tmp_path / "vlm_comparisons.jsonl", [keep, leak])
    stats = bd.run(out_dir=tmp_path / "o", comparisons=comps, dataset_dir=ds, tasks=(bd.TASK_DEFECT,))
    exs = _read_jsonl(tmp_path / "o" / bd.TRAIN_FILENAME)
    assert [e["pair_id"] for e in exs] == ["six"]
    assert exs[0]["image_labels"] == list(bd.IMAGE_LABELS)
    assert exs[0]["messages"][0]["content"][-1]["text"].split("\n")[1] == TRAINER["GRADING_PROMPT"].split("\n")[1]
    assert stats["filtered"]["heldout_overlap"] == 1
    assert stats["split_verification"]["heldout_records"] == 2


def test_rationale_only_records_fall_back_and_strip_burned_sheets(tmp_path):
    img = _touch(tmp_path / "pairs" / "r1" / "target_aligned.jpg")
    sheet = _touch(tmp_path / "pairs" / "r1" / "corners_sheet.png")
    body = {
        "psa_grade": 7,
        "grade_label": "NM 7",
        "subgrades": {"corners": 7, "edges": 7.5, "surface": 8, "centering": 7},
        "defects": [{"area": "corners", "severity": "moderate", "location": "tl", "description": "rounding"}],
        "summary": "Rounded top-left corner.",
    }
    rows = [
        {"pair_id": "r1", "card_key": "k1", "split": "train", "psa_grade": 7, "images": [img, sheet],
         "response_json": body},
        {"pair_id": "r2", "card_key": "k2", "split": "train", "psa_grade": 7, "images": [sheet],
         "response_json": body},
        {"pair_id": "r3", "card_key": "k3", "split": "train", "psa_grade": 3, "images": [img],
         "response_json": body},
    ]
    rat = _write_jsonl(tmp_path / "lora_defect_rationale.jsonl", rows)
    stats = bd.run(out_dir=tmp_path / "o", rationale=rat)
    exs = _read_jsonl(tmp_path / "o" / bd.TRAIN_FILENAME)
    assert [e["pair_id"] for e in exs] == ["r1"]
    assert exs[0]["images"] == [img]
    assert stats["filtered"]["defect_explanation:missing_image_paths"] == 1
    assert stats["filtered"]["hallucinated_grade"] == 1


def test_pairwise_only_records_use_cv_rows_for_truth_and_leakage(tmp_path):
    a = _touch(tmp_path / "a.jpg")
    b = _touch(tmp_path / "b.jpg")
    pw = {"pair_id": "p1", "card_key": "k", "split": "train", "images": [a, b],
          "response_json": {"higher_card": "A", "grade_a": 9, "grade_b": 7, "grade_delta": 2,
                            "key_differences": ["Card B shows minor corners wear (tl): fray."]}}
    bad = {**pw, "pair_id": "p2", "response_json": {**pw["response_json"], "higher_card": "B"}}
    pairwise = _write_jsonl(tmp_path / "lora_pairwise_compare.jsonl", [pw, bad])
    cv_rows = _write_jsonl(
        tmp_path / "cv_diff_summary.jsonl",
        [{"pair_id": "p1", "ref": {"id": "r", "grade": 9}, "target": {"id": "t", "grade": 8}, "cv_metrics": CV}],
    )
    stats = bd.run(out_dir=tmp_path / "o", pairwise=pairwise, cv_diffs=[cv_rows])
    exs = _read_jsonl(tmp_path / "o" / bd.TRAIN_FILENAME)
    assert [e["pair_id"] for e in exs] == ["p1"]
    body = json.loads(exs[0]["messages"][1]["content"])
    assert (body["grade_a"], body["grade_b"]) == (9, 8)  # corrected to the ground truth
    assert any("CV wear 0.31" in d for d in body["key_differences"])
    assert stats["filtered"]["pairwise_compare:inconsistent_pairwise_claim"] == 1

    held = _write_jsonl(tmp_path / "test.jsonl", [{"id": "t", "grade": 8}])
    stats = bd.run(out_dir=tmp_path / "o2", pairwise=pairwise, cv_diffs=[cv_rows], heldout=[held])
    assert stats["total"] == {"train": 0, "val": 0}
    assert stats["filtered"]["heldout_overlap"] == 1


def test_records_without_split_hash_by_issue_key(tmp_path):
    rows = []
    for i in range(60):
        r = _pair(tmp_path, f"h{i}", split="")
        r["card_key"] = f"card {i // 3}"  # three pairs per card
        rows.append(r)
    comps = _write_jsonl(tmp_path / "vlm_comparisons.jsonl", rows)
    stats = bd.run(out_dir=tmp_path / "o", comparisons=comps, val_frac=0.3)
    assert stats["total"]["val"] > 0 and stats["total"]["train"] > 0
    assert stats["split_verification"]["train_val_issue_overlap"] == 0


def test_stats_file_contents(tree):
    stats, train, val = _run(tree)
    on_disk = json.loads((tree["tmp"] / "out" / bd.STATS_FILENAME).read_text())
    assert on_disk == json.loads(json.dumps(stats, sort_keys=True))
    assert stats["counts"]["train"] == {"defect_explanation": 1, "pairwise_compare": 1}
    assert stats["grade_distribution"]["train"]["defect_explanation"] == {"8": 1}
    assert stats["grade_distribution"]["val"]["pairwise_compare"] == {"9": 1}
    assert stats["filtered_total"] == sum(stats["filtered"].values())


def test_cli_requires_an_input(tmp_path):
    with pytest.raises(SystemExit):
        bd.parse_args(["--out-dir", str(tmp_path)])


def test_cli_end_to_end(tree):
    vlm_dir = tree["comparisons"].parent
    rc = bd.main(["--vlm-dir", str(vlm_dir), "--heldout", str(tree["heldout"]), "--out-dir", str(tree["tmp"] / "c")])
    assert rc == 0
    assert (tree["tmp"] / "c" / bd.TRAIN_FILENAME).exists()


def test_validate_vlm_result_rejects_bad_shapes():
    assert bd.validate_vlm_result(_vlm(8, 10))[0] is not None
    assert bd.validate_vlm_result(_vlm(11, 10))[1] == "malformed_vlm_json"
    assert bd.validate_vlm_result(_vlm(8, 10, subgrades_est={"corners": 8}))[0] is None
    assert bd.validate_vlm_result(_vlm(8, 10, defects_vs_ref=[{"area": "x"}]))[0] is None
    assert bd.validate_vlm_result(_vlm(8, 10, single_card_summary="  "))[0] is None
    assert bd.validate_vlm_result("not a dict")[0] is None
    assert bd.as_grade(True) is None and bd.as_grade(8.5) is None and bd.as_grade("9") == 9


# =========================================================================================================
# Eval: probability + metric math
# =========================================================================================================


def test_cumulative_probs_sum_to_one_and_enforce_monotonicity():
    probs = ev.cumulative_logits_to_probs([3, 2, 1, 0, -1, 2.5, -2, -3, -4])  # non-monotone at k=7
    assert math.isclose(sum(probs), 1.0, abs_tol=1e-9)
    assert all(p >= 0 for p in probs)
    assert probs[5] == 0.0  # P(>=7) is clipped down to P(>=6) by cummin, so P(PSA 6) is exactly 0


def test_cumulative_probs_extremes():
    assert ev.round_grade(ev.expected_grade(ev.cumulative_logits_to_probs([50] * 9))) == 10
    assert ev.round_grade(ev.expected_grade(ev.cumulative_logits_to_probs([-50] * 9))) == 1
    # All thresholds at 0 -> P(>=k) = 0.5 for every k -> 0.5 on PSA 1 and 0.5 on PSA 10.
    p = ev.cumulative_logits_to_probs([0] * 9)
    assert math.isclose(p[0], 0.5) and math.isclose(p[9], 0.5)
    hot = ev.cumulative_logits_to_probs([1.0] * 9, temperature=0.5)
    assert math.isclose(hot[9], 1 / (1 + math.exp(-2.0)))


def test_class_logits_path():
    p = ev.logits_to_probs([0.0] * 10)
    assert all(math.isclose(x, 0.1) for x in p)
    with pytest.raises(ValueError):
        ev.logits_to_probs([0.0] * 5)


def _onehot(g: int, conf: float = 1.0) -> list[float]:
    rest = (1 - conf) / 9
    return [conf if i == g - 1 else rest for i in range(10)]


def test_ece_zero_for_confident_correct_and_known_value():
    ece, bins = ev.expected_calibration_error([_onehot(8), _onehot(9)], [8, 9])
    assert ece == 0.0 and bins[-1]["n"] == 2
    # Two predictions at 0.75 confidence, one right one wrong -> |0.5 - 0.75| = 0.25.
    ece, bins = ev.expected_calibration_error([_onehot(8, 0.75), _onehot(9, 0.75)], [8, 3])
    assert math.isclose(ece, 0.25)
    assert bins[7]["n"] == 2 and len(bins) == 10


def test_brier_psa6_10_buckets():
    assert ev.brier_psa6_10([_onehot(10)], [10]) == 0.0
    # Everything on PSA 3 counts as the "<=6" bucket, so a true PSA 5 scores 0.
    assert ev.brier_psa6_10([_onehot(3)], [5]) == 0.0
    assert math.isclose(ev.brier_psa6_10([_onehot(9)], [10]), 2.0)


def test_confusion_matrix_layout():
    cm = ev.confusion_matrix([8, 8, 10, 1], [8, 9, 10, 2])
    assert len(cm) == 10 and all(len(r) == 10 for r in cm)
    assert cm[7][7] == 1 and cm[7][8] == 1 and cm[9][9] == 1 and cm[0][1] == 1
    assert sum(map(sum, cm)) == 4


def test_compute_report_numbers():
    grades = [8, 9, 10, 6]
    probs = [_onehot(8), _onehot(10), _onehot(10), _onehot(7)]
    cont = [8.0, 9.6, 10.0, 6.4]
    rep = ev.compute_report(
        grades, probs, pred_cont=cont, sources=["cc", "cc", "rea", ""], sports=["mlb", "nba", "nba", "nfl"]
    )
    assert rep["n"] == 4
    assert math.isclose(rep["mae_cont"], round((0 + 0.6 + 0 + 0.4) / 4, 4))
    assert rep["mae_int"] == 0.25  # 9.6 rounds to 10
    assert rep["exact_acc"] == 0.75 and rep["within1_acc"] == 1.0
    assert math.isclose(rep["rmse_cont"], round(math.sqrt((0.36 + 0.16) / 4), 4))
    assert rep["psa_8_9_10_n"] == 3 and math.isclose(rep["psa_8_9_10_mae"], 0.2)
    assert set(rep["per_grade_mae"]) == {str(g) for g in range(1, 11)}
    assert rep["per_grade_mae"]["9"] == {"n": 1, "mae": 0.6}
    assert rep["per_grade_mae"]["1"] == {"n": 0, "mae": None}
    assert rep["per_source_mae"] == {"cc": {"n": 2, "mae": 0.3}, "rea": {"n": 1, "mae": 0.0}}
    assert rep["per_sport_mae"]["nba"] == {"n": 2, "mae": 0.3}
    assert rep["confusion_matrix"][8][9] == 1
    assert rep["ece"] == 0.5  # all at confidence 1.0; argmax right for the 8 and the 10 only
    md = ev.report_to_markdown(rep)
    assert "| mae_cont |" in md and "Confusion matrix" in md and "| cc | 2 | 0.300 |" in md


def test_compute_report_uses_expected_grade_by_default():
    rep = ev.compute_report([10], [ev.cumulative_logits_to_probs([50] * 9)])
    assert rep["mae_cont"] < 1e-6


def test_round_grade_matches_torch_half_even():
    assert ev.round_grade(8.5) == 8 and ev.round_grade(9.5) == 10 and ev.round_grade(11.2) == 10


# =========================================================================================================
# Eval: checkpoint detection
# =========================================================================================================


def test_detect_arch_convnext_checkpoint():
    sd = {
        "backbone.encoder.stages.0.layers.0.dwconv.weight": 0,
        "corner_attn.0.weight": 0,
        "head.0.weight": 0,
    }
    assert ev.detect_arch({"backbone": "facebook/convnextv2-large-22k-384", "state_dict": sd}) == ev.ARCH_CONVNEXT
    ddp = {f"module.{k}": v for k, v in sd.items()}
    assert ev.detect_arch({"backbone": "x", "state_dict": ddp}) == ev.ARCH_CONVNEXT


def test_detect_arch_multiview_checkpoint():
    sd = {"backbone.encoder.layer.0.attention.attention.query.weight": 0, "view_fusion.0.weight": 0, "head.0.w": 0}
    assert ev.detect_arch({"backbone": "facebook/dinov2-large", "state_dict": sd}) == ev.ARCH_MULTIVIEW
    extra = {"backbone.encoder.stages.0.layers.0.dwconv.weight": 0, "corner_attn.x": 0, "head.x": 0, "fuse.x": 0}
    assert ev.detect_arch({"backbone": "convnextv2", "state_dict": extra}) == ev.ARCH_MULTIVIEW


def test_detect_arch_explicit_field_wins():
    assert ev.detect_arch({"arch": "MultiViewOrdinalGrader", "state_dict": {}}) == ev.ARCH_MULTIVIEW
    assert ev.detect_arch({"model_type": "convnext_ordinal", "state_dict": {"view_fusion.x": 0}}) == ev.ARCH_CONVNEXT


def test_constructor_kwargs_fill_from_checkpoint():
    class Model:
        def __init__(self, backbone_name: str, num_views: int = 6, dropout: float = 0.3) -> None: ...

    kw = ev.constructor_kwargs(Model.__init__, {"backbone": "facebook/dinov2-large", "args": {"dropout": 0.1}})
    assert kw == {"backbone_name": "facebook/dinov2-large", "dropout": 0.1}
    with pytest.raises(ValueError):
        ev.constructor_kwargs(Model.__init__, {})


# =========================================================================================================
# Eval: report comparison (pure Python)
# =========================================================================================================


def _rep(name: str, mae: float, exact: float, **extra: Any) -> dict[str, Any]:
    return {
        "n": 100,
        "mae_cont": mae,
        "mae_int": mae + 0.1,
        "rmse_cont": mae + 0.3,
        "exact_acc": exact,
        "within1_acc": 0.9,
        "ece": 0.05,
        "brier_psa6_10": 0.5,
        "psa_8_9_10_mae": mae - 0.05,
        "per_grade_mae": {"9": {"n": 30, "mae": mae}, "10": {"n": 20, "mae": mae + 0.2}},
        "per_source_mae": {"cc": {"n": 60, "mae": mae}},
        "meta": {"name": name},
        **extra,
    }


def test_compare_reports_best_and_delta():
    reps = [_rep("v1", 0.9, 0.40), _rep("v2", 0.7, 0.48), _rep("dinov2_v4", 0.75, 0.50)]
    cmp = ev.compare_reports(reps, ["v1", "v2", "dinov2_v4"])
    assert cmp["best"]["mae_cont"] == "v2"
    assert cmp["best"]["exact_acc"] == "dinov2_v4"  # higher is better
    assert cmp["delta_vs_baseline"]["mae_cont"]["v2"] == -0.2
    assert cmp["delta_vs_baseline"]["mae_cont"]["v1"] == 0.0
    assert cmp["metrics"]["per_grade_mae/10"]["v2"] == pytest.approx(0.9)
    assert "per_grade_mae/1" not in cmp["metrics"]  # no model has it
    assert "per_source_mae/cc" in cmp["metrics"]
    md = ev.comparison_to_markdown(cmp)
    assert "| metric | v1 | v2 | dinov2_v4 |" in md
    assert "**0.7000 (-0.2000)**" in md


def test_compare_reports_handles_missing_metrics_and_duplicate_names():
    a = _rep("a", 0.8, 0.4)
    b = {"n": 50, "mae_cont": 0.7}
    cmp = ev.compare_reports([a, b], ["a", "fusion"])
    assert cmp["metrics"]["ece"]["fusion"] is None
    assert cmp["best"]["ece"] == "a"
    assert cmp["delta_vs_baseline"]["ece"]["fusion"] is None
    with pytest.raises(ValueError):
        ev.compare_reports([a, b], ["x", "x"])


def test_run_compare_reads_trainer_metrics_and_writes_files(tmp_path):
    p1 = tmp_path / "convnext_v2" / "metrics.json"
    p1.parent.mkdir()
    p1.write_text(json.dumps({"best_epoch": 9, "final_test": _rep("ignored", 0.8, 0.45) | {"meta": {}}}))
    p2 = tmp_path / "convnext_v3" / "eval_report.json"
    p2.parent.mkdir()
    p2.write_text(json.dumps(_rep("convnext_v3", 0.72, 0.47)))
    out = tmp_path / "cmp" / "grader_comparison"
    cmp = ev.run_compare([p1, p2], None, out)
    assert cmp["models"] == ["convnext_v2", "convnext_v3"]
    assert json.loads(out.with_suffix(".json").read_text())["best"]["mae_cont"] == "convnext_v3"
    assert out.with_suffix(".md").read_text().startswith("# Grader comparison")


def test_compare_cli_runs_without_torch(tmp_path):
    paths = []
    for name, mae in (("v1", 0.9), ("ensemble_fusion", 0.6)):
        p = tmp_path / f"{name}.json"
        p.write_text(json.dumps(_rep(name, mae, 0.5)))
        paths.append(str(p))
    out = tmp_path / "c"
    assert ev.main(["--compare_reports", *paths, "--out", str(out)]) == 0
    assert json.loads(out.with_suffix(".json").read_text())["best"]["mae_cont"] == "ensemble_fusion"
    with pytest.raises(SystemExit):
        ev.parse_args(["--compare_reports", *paths, "--names", "only_one"])
    with pytest.raises(SystemExit):
        ev.parse_args(["--checkpoint", "x.pt"])


def test_vlm_lora_summary_mae_is_read_as_integer_mae(tmp_path):
    p = tmp_path / "qwen_lora" / "training_summary.json"
    p.parent.mkdir()
    p.write_text(json.dumps({"final_test": {"evaluated": 10, "mae": 0.9, "exact_acc": 0.4, "within1_acc": 0.8}}))
    rep = ev.load_report(p)
    assert rep["mae_int"] == 0.9 and ev.default_name(p, rep) == "qwen_lora"


def test_eval_module_imports_without_torch():
    src = (SCRIPTS / "eval_vision_and_vlm.py").read_text()
    top_level = [n for n in ast.parse(src).body if isinstance(n, (ast.Import, ast.ImportFrom))]
    names = {a.name.split(".")[0] for n in top_level for a in n.names} | {
        (n.module or "").split(".")[0] for n in top_level if isinstance(n, ast.ImportFrom)
    }
    assert not names & {"torch", "numpy", "transformers", "PIL"}


def test_build_module_is_stdlib_only():
    src = (SCRIPTS / "build_vlm_distill_dataset.py").read_text()
    mods = set()
    for n in ast.walk(ast.parse(src)):
        if isinstance(n, ast.Import):
            mods |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module:
            mods.add(n.module.split(".")[0])
    assert mods <= set(sys.stdlib_module_names) | {"__future__"}


# =========================================================================================================
# Torch-only: TTA transforms and parity with the ConvNeXt trainer's probability conversion
# =========================================================================================================


def test_hflip_swaps_corners_and_mirrors():
    torch = pytest.importorskip("torch")
    front = torch.arange(2 * 3 * 4 * 5, dtype=torch.float32).view(2, 3, 4, 5)
    corners = torch.stack([torch.full((3, 4, 4), float(i)) for i in range(4)]).unsqueeze(0)
    corners[0, 0, :, :, 0] = 100.0  # tl has a marked left column
    f2, b2, c2 = ev.hflip_views(front, front.clone(), corners)
    assert torch.equal(f2, front.flip(-1))
    assert [float(c2[0, i, 1, 1, 1]) for i in range(4)] == [1.0, 0.0, 3.0, 2.0]
    assert float(c2[0, 1, 0, 0, -1]) == 100.0  # old tl -> tr slot, its left column now on the right
    f3, _, c3 = ev.hflip_views(f2, b2, c2)
    assert torch.equal(f3, front) and torch.equal(c3, corners)


def test_brighten_identity_and_clamp():
    torch = pytest.importorskip("torch")
    mean, std = (0.485, 0.456, 0.406), (0.229, 0.224, 0.225)
    x = torch.randn(2, 3, 8, 8)
    pix = x * torch.tensor(std).view(1, 3, 1, 1) + torch.tensor(mean).view(1, 3, 1, 1)
    x = (pix.clamp(0, 1) - torch.tensor(mean).view(1, 3, 1, 1)) / torch.tensor(std).view(1, 3, 1, 1)
    assert torch.allclose(ev.brighten(x, 1.0, mean, std), x, atol=1e-5)
    hi = ev.brighten(x, 5.0, mean, std)
    hi_pix = hi * torch.tensor(std).view(1, 3, 1, 1) + torch.tensor(mean).view(1, 3, 1, 1)
    assert float(hi_pix.max()) <= 1.0 + 1e-5
    corners = torch.zeros(2, 4, 3, 8, 8)
    assert ev.brighten(corners, 1.05, mean, std).shape == corners.shape
    assert len(ev.tta_views(x, x, corners, mean, std)) == 4


def test_probs_match_convnext_trainer():
    torch = pytest.importorskip("torch")
    pytest.importorskip("transformers")
    conv = _load("train_convnext_ordinal_grader")
    logits = torch.randn(16, 9) * 3
    probs_t, exp_t = conv.logits_to_grade_probs(logits, temperature=1.3)
    for row, p_ref, e_ref in zip(logits.tolist(), probs_t.tolist(), exp_t.tolist(), strict=True):
        p = ev.cumulative_logits_to_probs(row, 1.3)
        assert p == pytest.approx(p_ref, abs=1e-5)
        assert ev.expected_grade(p) == pytest.approx(e_ref, abs=1e-4)


def test_calibration_and_unknown_splits_stay_out_of_training(tmp_path):
    pair = _pair(tmp_path, "test1", split="calibration")
    dataset = tmp_path / "release"
    src = _write_jsonl(tmp_path / "inputs.jsonl", [pair])
    _write_jsonl(dataset / "calibration.jsonl", [pair["target"] | {"split": "calibration"}])
    stats = bd.run(out_dir=tmp_path / "out", dataset_dir=dataset, comparisons=src)
    assert stats["total"] == {"train": 0, "val": 0}
    assert stats["filtered"]["heldout_overlap"] == 2
    for split in ("calibration", "test", "unexpected"):
        assert bd.assign_split(split, "issue", "fallback", 0.05) is None


def test_distillation_requires_train_ids_and_excludes_other_certs(tmp_path):
    pair = _pair(tmp_path, "clean9")
    dataset = tmp_path / "release"
    src = _write_jsonl(tmp_path / "src.jsonl", [pair])
    train = [pair[k] | {"split": "train", "dataset_version": "v7"} for k in ("ref", "target")]
    _write_jsonl(dataset / "train.jsonl", train)
    for name in ("calibration", "test", "val"):
        _write_jsonl(dataset / f"{name}.jsonl", [])
    assert bd.run(out_dir=tmp_path / "initial", dataset_dir=dataset, comparisons=src)["total"]["train"] == 2
    for split in ("calibration", "test", "val"):
        path = dataset / f"{split}.jsonl"
        _write_jsonl(path, [{"id": "other", "psa_cert": train[1]["psa_cert"]}])
        stats = bd.run(out_dir=tmp_path / split, dataset_dir=dataset, comparisons=src)
        assert stats["total"]["train"] == 0
        _write_jsonl(path, [])
    _write_jsonl(dataset / "train.jsonl", train[1:])
    stats = bd.run(out_dir=tmp_path / "incomplete", dataset_dir=dataset, comparisons=src)
    assert stats["total"]["train"] == 0
