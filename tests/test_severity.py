import copy
import json

import pytest

from card_grading import condition, grade_calibration, severity
from card_grading import severity_review as review
from card_grading.centering import Centering

CENTER = Centering(50, 50, 50, 50)


def face(*wear, center=CENTER, marks=None, edges=None):
    return condition.Look(center, "", dict(zip(condition.CORNERS, wear, strict=False)), marks or {}, edges or {})


def trial(front, back=None, *, dpi=600, cut=False, pair=None):
    looks = {"front": front, "back": back}
    before = copy.deepcopy(looks)
    center = front.centring if front else CENTER
    baseline = severity.scan_ceiling(looks, center, dpi, cut)
    result = severity.explain(looks, center, dpi, cut, pair or {}, baseline)
    assert looks == before
    return result


def test_alternative_tied_tips_recalculate_the_allowance():
    t = trial(face(.18, .21, .02, .02), face(0, 0, 0, 0))
    assert t["scores"] == [7, 8, 8, 10]
    assert t["without_allowance"] == 7
    assert t["minimum"] == [1, 2]
    assert len(t["sensitive"]) == 2


def test_interactions_group_both_measurements_but_keep_independent_edges_and_centering():
    t = trial(face(.30, 0, 0, 0, center=Centering(75, 25, 50, 50), marks={"top-left": .40}, edges={"right": .20}),
              face(0, 0, 0, 0))
    assert len(t["groups"]) == 3
    assert t["minimum"] == [7]
    assert t["scores"] == [7] * 7 + [10]
    tip = next(g for g in t["groups"] if g["key"] == "tl")
    assert [(m["raw"], m["cap"]) for m in tip["measures"]] == [(6, 7), (7, 7)]


def test_cross_face_group_needs_reflection_multiple_tips_and_compatible_shapes():
    corners = {"tl": {"point": [1, 1]}, "tr": {"point": [800, 1]}}
    spec = dict(corners=corners, matrix=[1, 0, 0, 0, 1, 0])
    matches = {"tl": dict(back="tr", shape="similar_wear"), "tr": dict(back="tl", shape="little_setback")}
    pair = dict(status="edges", suggested="lr", faces=dict(front=spec, back=spec),
                options={"lr": dict(matrix=[-1, 0, 0, 1], pairs=matches)})
    front, back = face(.2, 0, 0, 0), face(0, .21, 0, 0)
    t = trial(front, back, pair=pair)
    assert t["scores"] == [8, 10]
    assert t["without_allowance"] == 7
    assert len(t["groups"][0]["measures"]) == 2
    for status in ("load", "ambiguous", "conflict"):
        assert trial(front, back, pair=pair | {"status": status})["scores"] == [8, 8, 8, 10]
    matches["tl"]["shape"] = "uncertain"
    assert trial(front, back, pair=pair)["minimum"] == [3]
    matches["tl"]["shape"] = "similar_wear"
    del matches["tr"]
    assert trial(front, back, pair=pair)["minimum"] == [3]


def test_missing_data_stays_missing_and_a_last_firm_limit_can_disappear():
    assert trial(face(.2, .2, center=None))["scores"] == [None]
    assert trial(face(.2, .2, center=None))["without_allowance"] is None
    assert trial(None, face(.18, 0))["scores"] == [8, None]
    assert trial(face(.2, .02))["scores"] == [8, 9]
    assert trial(face(.2, 0, 0, 0), dpi=300)["scores"] == [8, 9]
    assert trial(face(.2, 0, 0, 0), face(0), cut=True)["scores"] == [8, 9]
    assert not trial(face(.09, 0, 0, 0), dpi=300)["minimum"]
    # Front print ratios are rounded before the comparison, even with a measurable back.
    assert trial(face(0, 0, 0, 0, center=Centering(604, 396, 50, 50)), face(0, 0, 0, 0))["scores"] == [10]
    assert trial(face(0, 0, 0, 0), face(0, 0, center=Centering(97, 3, 50, 50)))["scores"] == [8, 9]
    assert trial(face(0, 0, 0, 0), face(0, 0, 0, 0, center=Centering(97, 3, 50, 50)))["scores"] == [8, 10]


def test_pixel_perturbation_changes_only_one_tip_at_a_time_and_never_invents_a_grade():
    t = trial(face(.18, 0, 0, 0), dpi=300)
    assert t["sensitive"] == [dict(side="front", place="top-left", less=9, more=7)]
    assert t["baseline"] == 8
    assert trial(None, face(.18, 0), dpi=300)["sensitive"][0]["less"] is None
    assert not trial(face(.2, 0, center=None))["sensitive"]


def test_same_trace_and_flecks_are_one_review_site_and_print_controls_stay_separate():
    trace = dict(path=[[11, 22], [32, 22]], assessment="fold_check", comparison="different")
    spot = dict(focus=[17, 21], radius_mm=.7, assessment="uncertain", comparison="single")
    detail = dict(lines=[dict(elevated=True)], spots=[
        spot, spot | dict(assessment="repeated", comparison="repeated"), spot | dict(focus=[120, 81]),
        spot | dict(assessment="print_check", comparison="different")])
    sites = severity.review_sites({"findings": [trace]}, detail, 300)
    assert len(sites) == 4
    assert sites[0]["spots"] == [0] and sites[0]["flecks"] and sites[0]["different"]
    assert [s["priority"] for s in sites] == ["check", "uncertain", "print", "print"]
    assert all("cap" not in s for s in sites)


def study_data():
    rows = [dict(card_id=str(i), front_sha256="f" + str(i), back_sha256="b" + str(i), ceiling=8,
                 review=1, sample_group="surface", without_allowance=7) for i in range(3)]
    study = dict(schema=review.SCHEMA, cards=rows)
    answers = [{k: row[k] for k in ("card_id", "front_sha256", "back_sha256")} for row in rows]
    answers[0].update(decision="graded", in_hand=True, level="minor", kind="corner", grade=7)
    answers[1].update(decision="graded", in_hand=True, level="none", kind="none", grade=9)
    answers[2].update(decision="seen", in_hand=False, level=None, kind=None, grade=None)
    return study, dict(schema=review.SCHEMA, study=grade_calibration.study_id(study), locked=True, reviews=answers)


def test_severity_score_counts_only_new_upper_bound_conflicts_once_per_card():
    study, export = study_data()
    result = review.score(study, export)
    assert result["overall"] == dict(graded=2, above_ceiling=1, below_ceiling=1, at_ceiling=0)
    assert result["skipped"] == {"seen": 1}
    assert result["without_corner_allowance"] == dict(lowered=2, new_conflicts=0, already_exceeded=1)
    export["reviews"][0]["grade"] = 8
    assert review.score(study, export)["without_corner_allowance"]["new_conflicts"] == 1
    assert result["by_severity"]["minor"]["graded"] == 1
    assert result["hypothetical_surface_caps"][5] == dict(cap=6, lowered=2, new_conflicts=1)
    assert result["hypothetical_surface_caps"][6]["new_conflicts"] == 0
    assert result["hypothetical_surface_caps"][7]["lowered"] == 0


@pytest.mark.parametrize("alter", [
    lambda d: d.update(locked=False), lambda d: d.update(study="stale"),
    lambda d: d["reviews"].pop(), lambda d: d["reviews"].__setitem__(1, d["reviews"][0]),
    lambda d: d["reviews"][1].update(front_sha256="wrong"), lambda d: d["reviews"][2].update(grade=9),
    lambda d: d["reviews"][0].update(in_hand=False), lambda d: d["reviews"][0].update(level="none"),
    lambda d: d["reviews"][0].update(grade=True), lambda d: d["reviews"][0].update(grade=11),
    lambda d: d["reviews"][0].update(kind=""), lambda d: d["reviews"][0].update(decision="draft"),
])
def test_severity_score_rejects_contaminated_reports(alter):
    study, export = study_data()
    alter(export)
    with pytest.raises(ValueError):
        review.score(study, export)


def test_export_is_blind_safe_and_skips_previously_graded_and_duplicate_designs(tmp_path):
    cards, rows = [], []
    for i, number in enumerate(("01", "2", "3", "03", "4")):
        r = dict(card_id=str(i), year="1980", brand="Brand", card_number=number, player="</script>Example",
                 batch="A", position=str(i), own_grade="7" if i == 1 else "")
        rows.append(r)
        t = trial(face(.35, 0, 0, 0, center=Centering(75, 25, 50, 50)))
        cards.append(dict(r, number=number, front_sha256="f" + str(i), back_sha256="b" + str(i), dpi=600,
                          limits=[], effects=t | {"sites": []}, front="image"))
    summary = review._write(tmp_path, rows, cards, {"4"})
    assert summary["physical_sample"] == 1
    page = (tmp_path / "in-hand.html").read_text()
    assert "</script>Example" not in page
    data = json.loads(page.split('id="payload">')[1].split("</script>")[0])
    assert len(data["cards"]) == 1 and data["cards"][0]["card_id"] == "0"
    assert {"ceiling", "limits", "effects", "sample_group", "own_grade"}.isdisjoint(data["cards"][0])
    assert data["study"] == grade_calibration.study_id(json.loads((tmp_path / "frozen.json").read_text()))
