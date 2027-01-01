"""The calibration sample is separate from the catalogue and has no labels until the in-hand pass."""

import copy
import json
import re

import pytest
from PIL import Image

from card_grading import grade_calibration as gc

MATCH = {"batch": "box01", "brand": "FLEER", "year": "1981", "dpi": "600"}


def card(i, **changes):
    return MATCH | {
        "card_id": f"id{i}", "position": str(i), "card_number": str(i), "player": f"Example {i}",
        "team": "Cubs", "front_file": f"images/f{i}.jpg", "back_file": f"images/b{i}.jpg", "status": "ok",
    } | changes


def test_eligibility_is_deterministic_and_excludes_ambiguous_and_exposed_cards():
    rows = [card(1), card(2), card(3, card_number="02"), card(4, dpi="300"), card(5, brand="OTHER"),
            card(6, duplicate="rescan"), card(7, same_as="id6"), card(8, own_grade="8"), card(9, ai_grade="6"),
            card(10, back_file=""), card(11, player="Checklist 15-57"), card(12), card(13), card(14, psa_grade="6"),
            card(15, miscut="review"), card(16, miscut="marked"), card(17, second_look="review")]
    result = gc.candidates(rows, MATCH, {"id12"}, "pilot")
    assert {r["card_id"] for r in result} == {"id1", "id13"}
    assert result == gc.candidates(rows[::-1], MATCH, {"id12"}, "pilot")
    with pytest.raises(ValueError, match="duplicate IDs"):
        gc.candidates([*rows, rows[0]], MATCH, set(), "pilot")


def answer(grade=7, **changes):
    return {"model": "example", "grade": grade, "has_back": True, "expected_grade": grade,
            "probs": {str(i): float(i == grade) for i in range(1, 11)}} | changes


@pytest.fixture
def sample(tmp_path, monkeypatch):
    (tmp_path / "images").mkdir()
    rows = [card(3), card(5), card(1), card(2, player="</script><script>oops</script>")]
    for n, r in enumerate(rows):
        for f, channel in (("front_file", 10), ("back_file", 180)):
            Image.new("RGB", (100, 130), (60 * n, channel, 5)).save(tmp_path / r[f])

    def measure(library, row):
        return {"centering_worst": "51", "condition_grade": "8",
                "feed_edge_ceilings": "[8]" if row["card_id"] == "id1" else "[]",
                "corners_seen": "4", "back_corners_seen": "4"}

    monkeypatch.setattr(gc.app_cards, "measured_row", measure)
    return rows


def freeze(tmp_path, rows, predict=None):
    return gc.freeze(tmp_path, rows, seed="test", per_level=1, limit=4, model="example",
                     predict=predict or (lambda f, b: answer(9 if f.stem == "f2" else 7)))


def test_freeze_rejects_a_review_hold_before_any_prediction(sample, tmp_path):
    sample[-1]["miscut"] = "review"
    with pytest.raises(ValueError, match="ineligible"):
        freeze(tmp_path, sample, predict=lambda *args: pytest.fail("submitted a held sample"))


def test_selection_uses_combined_confidence_and_only_first_in_group(sample, tmp_path):
    original = copy.deepcopy(sample)
    study = freeze(tmp_path, sample)
    assert sample == original
    assert study["evaluated"] == 4
    assert [(c["card_id"], c["review"]["level"]) for c in study["cards"]] == [
        ("id1", "moderate"), ("id2", "low"), ("id3", "high")]
    assert study["cards"][1]["review"]["conflict"]
    out = tmp_path / "pilot"
    gc.write_review(out, study, tmp_path, sample)
    html = (out / "review.html").read_text()
    assert "</script><script>oops" not in html
    prompts = json.loads(re.search(r'id="study">(.*?)</script>', html).group(1))
    assert prompts["study"] == gc.study_id(study)
    assert set(prompts["cards"][0]) == {*gc.IDENTITY, "front_sha256", "back_sha256", "photo"}
    assert set(gc._rows(out / "pull-list.csv")[0]) == set(gc.IDENTITY)
    with pytest.raises(FileExistsError):
        gc.write_review(out, study, tmp_path, sample)
    (tmp_path / sample[0]["back_file"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="Back scan changed"):
        gc.write_review(tmp_path / "new", study, tmp_path, sample)


@pytest.mark.parametrize("result", [answer(has_back=False), answer(model="other"), answer(probs={}), answer(True)])
def test_never_substitutes_a_ceiling_or_different_model(sample, tmp_path, result):
    with pytest.raises(ValueError, match="Invalid prediction"):
        freeze(tmp_path, sample, lambda f, b: result)


def test_quota_failure_and_repeated_scans_fail_closed(sample, tmp_path):
    with pytest.raises(ValueError, match="Insufficient coverage"):
        freeze(tmp_path, sample, lambda f, b: answer())
    sample[1]["back_file"] = sample[0]["back_file"]
    with pytest.raises(ValueError, match="Repeated scan"):
        freeze(tmp_path, sample)


@pytest.fixture
def pair(tmp_path, sample):
    study = freeze(tmp_path, sample)
    entries = [{k: c[k] for k in ("card_id", "front_sha256", "back_sha256")} |
               {"grade": grade, "in_hand": grade is not None, "decision": "graded" if grade else "unsure"}
               for c, grade in zip(study["cards"], [8, 6, None], strict=True)]
    return study, {"schema": gc.SCHEMA, "study": gc.study_id(study), "locked": True, "reviews": entries}


def test_score_skips_unavailable_references_and_separates_ceilings(pair):
    study, export = pair
    levels = gc.score(study, export)["levels"]
    assert levels["high"]["graded"] == 0 and levels["high"]["skipped"]["unsure"] == 1
    assert levels["high"]["within_one_rate"] is None and levels["high"]["mae"] is None
    assert levels["high"]["within_one_wilson95"] is None and levels["high"]["observed_minus_model"] is None
    assert levels["low"]["misses_over_one"] == 1 and levels["low"]["mean_ai_minus_owner"] == 3
    assert levels["low"]["observed_minus_model"] == -1
    assert levels["low"]["within_one_wilson95"] == pytest.approx([0, 0.79345], abs=0.00001)
    assert levels["moderate"]["within_one_rate"] == 1 and levels["moderate"]["exact"] == 0
    assert levels["moderate"]["within_one_wilson95"] == pytest.approx([0.20655, 1], abs=0.00001)
    assert levels["moderate"]["mean_ai_minus_owner"] == -1
    export["reviews"][0]["grade"] = 9
    assert gc.score(study, export)["levels"]["moderate"]["owner_above_ceiling"] == 1
    export["reviews"][1]["grade"] = 9
    low = gc.score(study, export)["levels"]["low"]
    assert low["exact"] == 1 and low["owner_above_ceiling"] == 1


@pytest.mark.parametrize("bad", [{"grade": True}, {"grade": 0}, {"grade": 11}, {"grade": 7.5}, {"in_hand": False},
                                 {"card_id": "unknown"}, {"card_id": "id2"}, {"back_sha256": "old"},
                                 {"front_sha256": "other"}, {"decision": "draft"}, {"decision": "missing"}])
def test_rejects_bad_or_unconfirmed_references(pair, bad):
    study, export = pair
    export["reviews"][0].update(bad)
    with pytest.raises(ValueError):
        gc.score(study, export)


def test_no_partial_unlocked_duplicate_or_relabelled_comparison(pair):
    study, export = pair
    for change in ({"locked": False}, {"study": "wrong"}, {"reviews": export["reviews"][:-1]},
                   {"reviews": export["reviews"][:2] + export["reviews"][:1]}):
        with pytest.raises(ValueError):
            gc.score(study, export | change)
    study["cards"][0]["review"]["prediction"] = 5
    with pytest.raises(ValueError, match="frozen sample"):
        gc.score(study, export)
