"""Repeated or malformed assessment stamps cannot substitute for another physical pass."""

import json
from contextlib import closing

import pytest
from PIL import Image

from card_grading import (
    app,
    app_cards,
    dashboard,
    edge_review,
    evidence_checks,
    grader,
    grading_center,
    grading_plan,
    prices,
    scan_backing,
    scanner_evidence,
)
from prior_seal import prior_seal
from test_clipped_centering import paper
from test_rim_holds import _archived_group
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls
from test_wide_scan_surround import page


def lost_outline(root):
    row = _archived_group(root, "", "front", False)[0]
    backing = dict(dpi=600, cut=False, paired=True, raw=dict.fromkeys(scan_backing.EDGES, 12),
                   saved=dict.fromkeys(scan_backing.EDGES, 10), overhang={"leading": 0, "trailing": 0})
    row["dpi"] = "600"
    for side, color in (("front", (162, 42, 25)), ("back", (36, 55, 160))):
        image = Image.new("RGB", (1500, 2100), (245, 244, 242))
        image.paste(color, (90, 80, 1420, 1980))
        path = root / row[side + "_file"]
        image.save(path, dpi=(600, 600), quality=95)
        row[side + "_crop_sha256"] = scanner_evidence.digest(path)
        row[side + "_backing"] = json.dumps(backing)
        row[side + "_backing_sha256"] = scan_backing.page_checksum(row, side)
    row.update(card_code="1976-TOPPS-303-HIMES", player="DICK HIMES", year="1976", brand="TOPPS", card_number="303",
               price_product=prices.BY_HAND, price_ungraded="4.00", price_psa9="200.00", triage="submit",
               corners_seen="4", back_corners_seen="4", condition_grade="9", centering_worst="54",
               scan_grade="9", feed_edge_ceilings="[]", ai_grade="9", ai_probs=grader.format_probs({9: 1.0}),
               ai_model="stub", backing_sites="|".join(sorted(scan_backing.SITES)))
    row[scan_backing.MEASURE_MEDIA] = ""
    row[scan_backing.ASSESSMENT] = scan_backing.assessment_key(row, row)
    row[grader.AI_MEDIA] = grader.pair_digest(root, row)
    row[grader.AI_EVIDENCE] = grader._evidence(row, result=True)
    return row


def test_duplicate_backing_stamps_cannot_release_a_single_obsolete_grade_or_profit(tmp_path):
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    row = lost_outline(tmp_path)
    cid = row["card_id"]
    assert evidence_checks.holds(tmp_path, [row], grading=True) == {cid: scan_backing.RECHECK}
    key = row[scan_backing.ASSESSMENT]
    row[scan_backing.ASSESSMENT] = key + "|" + key
    row[grader.AI_EVIDENCE] = grader._evidence(row, result=True)
    app.write_catalogue(tmp_path, [], [row])
    rows = app.read_catalogue(tmp_path)[1]
    assert scan_backing.issue(rows[0]) == "record"
    assert scan_backing.RECHECK in edge_review.legacy_findings(tmp_path, rows[0])
    assert evidence_checks.holds(tmp_path, rows, grading=True) == {cid: "missing"}
    with closing(app.CardApp(tmp_path, "", "")) as api:
        state = api.state()
        assert not state["cards"][0]["scan_grade"] and not state["cards"][0]["ai_grade"]
        assert state["submission"]["net"] == "-25.00"
        assert app.read_catalogue(tmp_path)[1] == rows
        app.write_catalogue(tmp_path, [], [rows[0] | {"triage": ""}])
        lk = dashboard.source(tmp_path)["key"]
        plan = grading_center.update(api, {"action": "open", "library_key": lk})
        plan = grading_center.update(api, dict(action="inspect", library_key=lk, version=plan["version"], card_id=cid,
                                               checks=dict.fromkeys(grading_plan.CHECKS, "ok"), note="ok"))
        plan = grading_center.update(api, dict(action="costs", library_key=lk, version=plan["version"],
                                               budget=5000, shipping=0, insurance=0))
        assert cid not in plan["plan"]["proposed"]
    assert not app.read_catalogue(tmp_path)[1][0]["triage"]


def test_backing_receipt_requires_canonical_distinct_stamps():
    a, b = "1" * 64, "b" * 64
    assert scan_backing.receipt_parts(a + "|" + b) == (a, b)
    for value in (b + "|" + a, a + "|" + a, a + "|", a + "|broken", [a], "", None):
        assert not scan_backing.receipt_parts(value)


@pytest.mark.parametrize("malformed", ["list", "number", "duplicate", "trailing"])
def test_bad_media_stamp_cannot_keep_false_centering_visible(tmp_path, malformed):
    (tmp_path / "images").mkdir()
    page(50, "flat").save(tmp_path / "images/f.jpg", dpi=(300, 300), quality=95)
    paper(100, 100, reverse=True).resize((750, 1050)).save(tmp_path / "images/b.jpg", dpi=(300, 300), quality=95)
    row = dict(card_id="ws1", batch="Box", front_file="images/f.jpg", back_file="images/b.jpg", dpi="300",
               status="ok", centering_left_right="50/50", centering_top_bottom="50/50", centering_worst="50",
               corners_seen="4", back_corners_seen="4", condition_grade="9", scan_grade="9", feed_edge_ceilings="[]")
    token = prior_seal(grader.measurement_source(tmp_path, row), row, row, "stock-frame-v9")
    row[scan_backing.MEASURE_MEDIA] = {"list": [token], "number": 12, "duplicate": token + "|" + token,
                                       "trailing": token + "|"}[malformed]
    holds = evidence_checks.holds(tmp_path, [row], grading=True)
    assert holds == {"ws1": "front_frame_source_recheck"}
    assert scan_backing.FRAME_RECHECKS[holds["ws1"]] == {"front"}
    shown = app_cards.card_view(row, hold=holds["ws1"])
    assert not shown["corners_seen"] and not shown["back_corners_seen"]
    assert shown["grade_review"]["ai_paused"] and not shown["scan_grade"]
    assert not shown["centering_worst"] and not shown["centering_left_right"]
