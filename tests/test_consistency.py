"""Regression checks on small, local duplex scans with no grader network access."""

import csv
import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from card_grading import catalogue
from card_grading import consistency as bench
from card_grading import consistency_report as report


@pytest.fixture
def library(tmp_path):
    (tmp_path / "images").mkdir()
    rows = []
    for i in range(5):
        row = {"card_id": f"id{i}", "position": str(i), "year": "1975", "brand": "TOPPS MINI",
               "card_number": str(i), "status": "ok", "player": f"Player {i} </script>", "dpi": "300",
               "own_grade": "6" if i == 4 else ""}
        for side, shade in (("front", 80), ("back", 140)):
            img = Image.new("RGB", (184, 246), (196, 209, 218))
            ImageDraw.Draw(img).rectangle((4, 5, 178, 240), fill=(shade, 100, i * 20), outline="white", width=8)
            row[f"{side}_file"] = f"images/{side}{i}.png"
            img.save(tmp_path / row[f"{side}_file"])
        rows.append(row)
    with (tmp_path / "cards.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    (tmp_path / "skip.csv").write_text("card_id\nid1\nid3\n")
    return tmp_path


@pytest.mark.parametrize("sqlite_only", [False, True])
def test_selection_excludes_reserved_and_graded_and_verifies_bytes(library, sqlite_only):
    if sqlite_only:
        catalogue.read_catalogue(library / "cards.csv")
        (library / "cards.csv").unlink()
    a = bench.select(library, [library / "skip.csv"], ai_per_set=1)
    assert a == bench.select(library, [library / "skip.csv"], ai_per_set=1)
    assert {card["card_id"] for card in a} == {"id0", "id2"}
    assert [card["ai"] for card in a] == [True, False]
    assert bench.select(library, [library / "skip.csv"], per_set=1, ai_per_set=1) == a[:1]
    with pytest.raises(ValueError, match="No eligible"):
        bench.select(library, [], sets=("1981 FLEER",))
    (library / a[0]["back_file"]).write_bytes(b"swapped")
    with pytest.raises(ValueError, match="Scan changed"):
        list(bench.trials(library, a[0]))


def test_trials_are_independent_duplex_and_preserve_physical_scale(library):
    card = bench.select(library, [])[0]
    v = {case: (a, b, dpi) for case, a, b, dpi in bench.trials(library, card)}
    assert list(v) == list(bench.SCENARIOS)
    for i in range(2):
        original = v["original"][i]
        with Image.open(library / card[("front_file", "back_file")[i]]) as stored:
            assert original.tobytes() == stored.tobytes() == v["repeat"][i].tobytes()
        assert v["padding"][i].size == v["rotate_left"][i].size == v["rotate_right"][i].size
        assert v["rotate_left"][i].tobytes() != v["rotate_right"][i].tobytes()
        assert v["brighter"][i].getpixel((40, 40))[1] == pytest.approx(105, abs=1)
        assert v["darker"][i].getpixel((40, 40))[1] == pytest.approx(95, abs=1)
        assert v["trim"][i].tobytes() == original.crop((2, 2, 182, 244)).tobytes()
        assert v["half"][i].size == (92, 123)
    assert all(dpi == (150 if case == "half" else 300) for case, (_, _, dpi) in v.items())


def test_production_parity_and_replay_without_accessing_ai(library, monkeypatch):
    monkeypatch.setattr(bench, "model_state", lambda *_: pytest.fail("Scan-only benchmark contacted grader"))
    out = library / "first"
    args = ["--library", str(library), "--check"]
    assert bench.main([*args, "--per-set", "2", "--out", str(out)]) == 0
    manifest, pairs = bench.baseline(out, False)
    originals = [json.loads(line) for line in (out / "scans.jsonl").read_text().splitlines()]
    for card, reading in zip(manifest["cards"], originals[::len(bench.SCENARIOS)], strict=True):
        raw = bench.app_cards.measured_row(library, card)
        assert reading["ceiling"] == bench.prices.scan_grade(raw)
        assert reading["front_corners"] == int(raw["corners_seen"])
        assert reading["condition"] == bench.prices.condition_grade(raw)
    assert sum(p["reference"] == "padding" for p in pairs) == 4
    assert not (out / "ai.jsonl").exists()
    assert " </script>" not in (out / "report.html").read_text()
    (library / "cards.csv").unlink()
    new = library / "replay"
    assert bench.main([*args, "--baseline", str(out), "--out", str(new)]) == 0
    assert (new / "scans.jsonl").read_bytes() == (out / "scans.jsonl").read_bytes()
    assert all(not s["ceiling"]["baseline"]["regression"] for s in json.loads((new / "summary.json").read_text()))
    with pytest.raises(SystemExit):
        bench.main([*args, "--baseline", str(out), "--out", str(new)])
    with pytest.raises(ValueError, match="no AI"):
        bench.baseline(out, True)
    with (out / "scans.jsonl").open("a") as f:
        f.write("\n")
    with pytest.raises(ValueError, match="Changed baseline"):
        bench.baseline(out, False)


def test_missing_or_duplicate_observations_are_not_averaged(library):
    cards = bench.select(library, [], per_set=1)
    file = library / "scans.jsonl"
    row = json.dumps({"card_id": cards[0]["card_id"], "case": "original"}) + "\n"
    file.write_text(row)
    with pytest.raises(ValueError, match="Missing"):
        bench._readings(library, cards)
    file.write_text(row * 2)
    with pytest.raises(ValueError, match="repeated"):
        bench._readings(library, cards)


def _pair(i, a, b, case="trim"):
    identity = {"card_id": str(i), "brand": "F", "year": "1981", "dpi": 600}
    read = {"front_corners": 2, "back_corners": 2, "front_feed": "left", "back_feed": "right",
            "edge_status": "clear", "level": "moderate", "left_right": "46/54", "top_bottom": None}
    return report.difference(identity, read | {"case": "original", "ceiling": a},
                             read | {"case": case, "ceiling": b, "left_right": "51/49"})


def test_missing_never_counts_as_zero_or_agreement_and_regression_is_paired():
    pairs = [_pair(0, 5, None), _pair(1, None, 6), _pair(2, None, None), _pair(3, 7, 5), _pair(4, 6, 6)]
    old = pairs[:3] + [_pair(3, 8, 7), _pair(4, 8, 8)]
    summary = report.summarize(pairs, old)
    result = summary[0]
    stats = result["ceiling"]
    assert [stats[k] for k in ("n", "paired", "lost", "gained", "neither", "large", "changed")] == [5, 2, 1, 1, 1, 1, 1]
    assert stats["mean_abs"] == 1 and stats["baseline"]["worse"] == 1
    assert result["prediction"]["paired"] == 0 and result["prediction"]["mean_abs"] is None
    assert result["left_right"]["mean_abs"] == 5 and result["top_bottom"]["mean_abs"] is None
    assert report.failures(summary) == ["ceiling regression for trim vs original"]
    assert not report.failures(report.summarize(old, pairs))
    assert report.failures(report.summarize([_pair(0, 5, None)], [_pair(0, 5, 6)]))
    assert report.failures(report.summarize([_pair(0, 5, 5, case="repeat")]))  # direction changed, grade did not


def test_serial_ai_uses_both_faces_and_checks_model(library, monkeypatch):
    state = {"model": "test", "tta": False}
    cards = bench.select(library, [], per_set=2, ai_per_set=1)
    calls = []

    def predict(front: Path, back: Path, current: dict):
        assert current is state and front.exists() and back.exists()
        calls.append((front.read_bytes(), back.read_bytes()))
        return {"model": "test", "grade": 6, "expected_grade": 6.0, "has_back": True,
                "probs": {str(i): float(i == 6) for i in range(1, 11)}}

    monkeypatch.setattr(bench.grader, "grade_for_model", predict)
    monkeypatch.setattr(bench, "model_state", lambda library: state)
    bench.infer(library, cards, state, library / "ai.jsonl")
    assert len(calls) == len(bench.SCENARIOS) and calls[0] == calls[-1]
    assert calls[0][0] != calls[0][1]
    monkeypatch.setattr(bench, "model_state", lambda library: state | {"tta": True})
    with pytest.raises(ValueError, match="settings changed"):
        bench.infer(library, cards, state, library / "mixed.jsonl")
    monkeypatch.setattr(bench.grader, "grade_for_model", lambda *args: predict(*args) | {"has_back": False})
    with pytest.raises(ValueError, match="Invalid duplex"):
        bench.infer(library, cards, state, library / "bad.jsonl")


def test_ai_sample_is_opt_in_on_replay_and_repeat_distribution_changes_fail_check(library, monkeypatch):
    state = {"model": "example"}
    count = 0

    def answer(*_):
        nonlocal count
        count += 1
        # Same integer grade, different probability distribution only on the second run's repeat.
        p = 0.1 if count == 2 * len(bench.SCENARIOS) else 0.0
        return {"model": "example", "grade": 7, "expected_grade": 7 + p, "has_back": True,
                "probs": {str(i): (1 - p if i == 7 else p if i == 8 else 0) for i in range(1, 11)}}

    monkeypatch.setattr(bench, "model_state", lambda library: state)
    monkeypatch.setattr(bench.grader, "grade_for_model", answer)
    source = library / "with_ai"
    args = ["--library", str(library), "--check"]
    assert bench.main([*args, "--per-set", "1", "--ai-per-set", "1", "--out", str(source)]) == 0
    args.extend(["--baseline", str(source)])
    assert bench.main([*args, "--out", str(library / "offline")]) == 0
    assert count == len(bench.SCENARIOS)
    again = library / "with_drift"
    assert bench.main([*args, "--out", str(again), "--replay-ai"]) == 1
    summary = json.loads((again / "summary.json").read_text())
    assert report.failures(summary) == ["ai_repeat_error on 1 cards"]
    assert all(r["prediction"]["changed"] == 0 for r in summary)


def test_feed_control_compares_only_common_numeric_ceilings():
    pairs = [_pair(i, 6, grade, "padding") | {"fixed_feed_ceiling": fixed}
             for i, (grade, fixed) in enumerate([(5, 6), (6, 6), (None, 8), (3, None)])]
    control = report.summarize(pairs)[0]["feed_control"]
    assert control == {"common": 2, "auto_changes": 1, "fixed_changes": 0, "auto_available": 3, "fixed_available": 3}
