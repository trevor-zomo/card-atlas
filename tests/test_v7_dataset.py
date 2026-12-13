"""Public synthetic tests for the private v7 training release and sampler."""

from __future__ import annotations

import base64
import hashlib
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path[:0] = [str(SCRIPTS / "v7"), str(SCRIPTS / "v6"), str(SCRIPTS)]

import train_multiview_ordinal_grader as multiview  # noqa: E402
import v7_match as match  # noqa: E402
import v7_sampler as sampler  # noqa: E402
from v7.prepare_run import prepare  # noqa: E402
from v7.v7_batches import TrainingBatches  # noqa: E402
from v7_guard import rail  # noqa: E402
from v7_inventory import assign, outside_scope  # noqa: E402
from v7_review import blind_cases  # noqa: E402
from v7_validate import validate_pair  # noqa: E402


def record(i, grade=8, source="fc", version=""):
    r = dict(
        id=f"{source}_{i}",
        grade=grade,
        year=2020,
        era="2010+",
        sport="Football",
        subject="jalen hurts",
        set_name="prizm",
        item_name=f"2020 Panini Prizm #343 Jalen Hurts {version} PSA {grade}",
        card_number="343",
        design_family="2020 prizm #343",
        design_corroborated=True,
        source=source,
        split="train",
        sample_weight=1.0,
        dataset_version="v7",
        prior_fit_overlap=False,
    )
    return match.identify(r, "2020 PANINI PRIZM #343\nJALEN HURTS\n" + version)


def signature(color=125):
    gray = base64.b64encode(np.arange(1024, dtype=np.uint8)).decode()
    lab = base64.b64encode(np.full(2 * 18 * 26, color, dtype=np.uint8)).decode()
    return dict(thumbs={"front": gray, "back": gray}, chroma={"front": lab, "back": lab})


def test_number_does_not_override_parallel_or_color():
    a = record(1, 9, version="Gold Vinyl")
    b = record(2, 10, version="Red Wave")
    assert not match.qualifies(a, b)
    assert record(3, version="First Edition")["card_design_id"] == record(4, version="1st Edition")["card_design_id"]
    assert "red" not in match.tokens("Red Sox")
    c = record(3, 10, version="Gold Vinyl")
    s = {a["id"]: signature(), c["id"]: signature(167)}
    assert not list(match.candidates([a, c], s, set()))
    s[c["id"]] = signature()
    options = list(match.candidates([c, a], s, set()))
    assert len(options) == 1
    assert not list(match.candidates([a, c], s, {(a["id"], c["id"])}))
    validate_pair(options[0], {a["id"]: a, c["id"]: c})
    c["split"] = "calibration"
    with pytest.raises(ValueError):
        validate_pair(options[0], {a["id"]: a, c["id"]: c})


def test_t206_requires_recognized_advertisement_matching_pose_and_series():
    def tobacco(i, ad, pose="portrait", subject="ty cobb"):
        r = dict(
            record(i, i),
            year=1909,
            set_name="t206",
            sport="Baseball",
            subject=subject,
            design_family=None,
            design_corroborated=False,
            card_number=None,
            item_name=f"1909 T206 Ty Cobb {pose}",
        )
        return match.identify(r, f"T206 {ad}\nTY COBB\n{pose}")

    a = tobacco(1, "PIEDMONT 350")
    assert match.qualifies(a, tobacco(2, "PIEDMONT 350"))
    assert not match.qualifies(a, tobacco(2, "PIEDMONT 150"))
    assert not match.qualifies(a, tobacco(2, "PIEDMONT 350", "batting"))
    assert not tobacco(1, "PIEDMONT 350", subject="cobb")["card_design_id"]
    assert not tobacco(1, "UNKNOWN")["card_design_id"]


def test_pair_caps_source_symmetry_and_explicit_edges_only():
    records = [record(i, 8 + i % 2, ["fc", "rea"][i // 8]) for i in range(16)]
    options = list(match.candidates(records, {r["id"]: signature() for r in records}, set()))
    chosen = match.select(options, cap=2, per_design=13)
    assert 0 < len(chosen) <= 13
    assert max(Counter(p[k] for p in chosen for k in ("low_id", "high_id")).values()) <= 2
    dirs = Counter((p["source_low"], p["source_high"]) for p in chosen)
    assert dirs["fc", "rea"] == dirs["rea", "fc"] > 0
    assert multiview.find_batch_pairs([1, 4, 9], [7, 8, 9], {1: 0, 4: 0, 9: 0}, {(1, 4), (4, 9)}) == [(0, 1), (1, 2)]


def test_preserve_frozen_holdout_and_previously_fitted_exposure():
    rows = [dict(record(i), design_family=f"fam{i}", card_design_id=f"id{i}") for i in range(200)]
    rows[0]["split"] = "test"
    rows[1]["split"] = "val"
    rows[2]["split"] = "calibration"
    rows[3]["design_family"] = "fam0"
    rows[4]["prior_fit_overlap"] = True
    out = assign(rows[:3], rows[3:], {"fam0"}, {rows[5]["id"]})
    assert [r["split"] for r in out[:6]] == ["test", "val", "calibration", "test", "train", "train"]
    assert out[0]["test_cohort"] == "unseen"
    assert Counter(r["split"] for r in out) == dict(train=160, val=15, test=15, calibration=10)
    with pytest.raises(ValueError, match="previously fitted"):
        assign(rows[:3], [dict(rows[3], prior_fit_overlap=True)], {"fam0"}, set())


def test_eight_epochs_cover_every_card_and_match_rank_shards():
    train = [
        dict(record(i, i % 10 + 1), subject=str(i), card_design_id=str(i), set_name=str(i // 3)) for i in range(240)
    ]
    for i, r in enumerate(train):
        r["sample_weight"] = 0.125001 if i % 2 == 0 else 1.874999
    covered = set()
    for j in range(8):
        expected = sampler.draw(train, j)
        covered.update(expected)
        ranks = [
            TrainingBatches(train, 7, 3, rank, pairs=[(0, 1), (3, 4), (5, 6)], pair_ratio=0.5) for rank in range(3)
        ]
        for rank in ranks:
            rank.set_epoch(j + 1)
        assert len({len(x) for x in ranks}) == 1
        assert Counter(i for rank in ranks for batch in rank for i in batch) == Counter(expected)
    assert len(covered) == len(train)
    with pytest.raises(ValueError):
        TrainingBatches([dict(train[0], split="test")], 8)
    with pytest.raises(ValueError):
        sampler.draw(train + [train[-1]], 0)


def test_weighting_uses_train_only_and_blind_cases_are_balanced():
    train = [
        dict(record(i, i % 10 + 1), subject=str(i), card_design_id=str(i), set_name=str(i // 4)) for i in range(400)
    ]
    weights = sampler.weights(train)
    assert sum(weights) == pytest.approx(len(train))
    assert min(weights) >= 0.125 and max(weights) <= 6
    cases = blind_cases(train, per_grade=7)
    assert Counter(r["grade"] for r in cases) == {g: 7 for g in range(1, 11)}
    assert len({r["id"] for r in cases}) == 70
    with pytest.raises(ValueError):
        sampler.weights(train + [dict(train[0], split="val")])


def test_scope_does_not_reject_mixed_set_athletes():
    assert outside_scope("1888 N76 Duke &quot;Great Americans&quot; Patrick Henry")
    assert outside_scope("1947 Brooklyn Dodgers Season Pass")
    assert not outside_scope("1996 Michael Jordan & Bugs Bunny")
    assert not outside_scope("1969 Brooke Bond Famous People Sir Stanley Matthews")
    assert outside_scope("1967 Leaf Star Trek")
    assert outside_scope("1952 Topps Look 'N See Amelia Earhart")
    assert not outside_scope("1952 Topps Look 'N See Babe Ruth")
    assert not outside_scope("1930 Los Andes Footballers & Movie Stars Jose Andrade")
    assert not outside_scope("Donruss Net Marvels Anthony Edwards")


def test_reflective_rail_is_distinct_from_printed_interior_rule():
    image = np.full((600, 400), 215, dtype=np.uint8)
    image[:11] = 20
    image[:10, 30:-30] = 221
    assert rail(image)[0] > 0.015
    image[:30] = 210
    image[20:24] = 15
    image[20:24, 30:-30] = 222
    assert rail(image)[0] == 0


def test_packed_comparisons_balance_each_source_and_grade_direction():
    rows = [record(i, 9 + i % 2, ("fc", "cc", "cc", "fc")[i % 4]) for i in range(32)]
    pairs = [(i, i + 1) for i in range(0, 30, 2)]
    control = TrainingBatches(rows, 4, 2, 0, pairs=pairs, pair_ratio=1.0)
    ranking = TrainingBatches(rows, 4, 2, 0, pairs=pairs, pair_ratio=1.0)
    for epoch in range(1, 9):
        control.set_epoch(epoch)
        ranking.set_epoch(epoch)
        batches = control.global_batches()
        assert batches == ranking.global_batches() and all(len(b) == len(set(b)) for b in batches)
        counts = Counter((rows[a]["source"], rows[b]["source"]) for batch in batches
                         for a, b in pairs if a in batch and b in batch)
        assert counts["fc", "cc"] == counts["cc", "fc"] > 0


def test_run_snapshot_is_complete_and_never_overwrites_existing_run(tmp_path):
    run = tmp_path / "staged"
    prepare(run)
    files = set()
    for name in ("training", "report"):
        for line in (run / f"{name}.sha256").read_text().splitlines():
            digest, path = line.split("  ")
            assert digest == hashlib.sha256((run / path).read_bytes()).hexdigest()
            files.add(path)
    assert {"scripts/v7/check_batches.py", "scripts/v7/training.py", "scripts/queue_v7_training_pipeline.sh",
            "scripts/train_multiview_ordinal_grader.py", "scripts/train_convnext_ordinal_grader.py",
            "scripts/eval_vision_and_vlm.py", "report/finish_v7.sh", "report/train_ensemble_fusion.py",
            "report/finalize.py", "report/extract_card_cv_features.py"} <= files
    assert files == {p.relative_to(run).as_posix() for p in run.rglob("*") if p.is_file() and p.suffix != ".sha256"}
    with pytest.raises(FileExistsError):
        prepare(run)
