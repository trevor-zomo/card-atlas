"""The single-card and full responses must agree before an automatic price can guide handling."""

from pathlib import Path

import pytest
from PIL import Image

from card_grading import app, dashboard, duplicates, evidence_checks, grader, identify_media, protection, scan_backing
from test_device_review import api as fixture_service
from test_device_review import request, rows

service = fixture_service


def _input(api, issue):
    root = api.library
    columns, cards = app.read_catalogue(root)
    owner = cards[1]
    assert owner["card_id"] == "B" and owner["price_ungraded"]
    owner.update(dpi="300", card_size="standard", centering_left_right="52/48", centering_top_bottom="51/49",
                 centering_worst="52", centring_grade="10", condition_grade="9", scan_grade="9",
                 measured_sites="|".join(f"{face} {spot} corner" for face in ("front", "back")
                                        for spot in ("top-left", "top-right", "bottom-left", "bottom-right")),
                 corners_seen="4", back_corners_seen="4", feed_edge_ceilings="[]", own_grade="9")
    for side, color in (("front", (40, 90, 150)), ("back", (150, 100, 40))):
        Image.new("RGB", (750, 1050), color).save(root / owner[side + "_file"], dpi=(300, 300))
    owner[scan_backing.MEASURE_MEDIA] = grader.measurement_key(root, owner)
    target = owner
    if issue in ("linked", "sizes"):
        target = dict(owner, card_id="R", batch="R", scanned_at="R", same_as="B", duplicate=duplicates.RESCAN,
                      front_file="images/R-front.jpg", back_file="images/R-back.jpg", card_size="")
        size = (675, 938) if issue == "sizes" else (750, 1050)
        for side, color in (("front", "maroon"), ("back", "teal")):
            Image.new("RGB", size, color).save(root / target[side + "_file"], dpi=(300, 300))
        cards.append(target)
    if issue != "sizes":
        original = Path("originals/b_real.jpg")
        (root / original.parent).mkdir(exist_ok=True)
        (root / original).write_bytes((root / target["front_file"]).read_bytes())
        alias = Path("originals/B-other.jpg")
        if issue == "same":
            alias = original
        elif issue == "clean":
            (root / alias).write_bytes((root / target["back_file"]).read_bytes())
        elif issue == "hardlink":
            (root / alias).hardlink_to(root / original)
        else:
            (root / alias).symlink_to(root / original)
        target.update(front_original=str(original), back_original=str(alias))
        if issue == "protected":
            target["protection"] = protection.MANUAL
    app.write_catalogue(root, columns, cards)


@pytest.mark.parametrize("issue", ["same", "hardlink", "symlink", "protected", "linked", "sizes", "clean"])
def test_identified_pair_hold_agrees_between_state_and_single_card(service, issue):
    api, root = service, service.library
    _input(api, issue)
    initial = rows(api)
    state = api.state()
    before = next(r for r in state["cards"] if r["card_id"] == "B")
    key = dashboard.source(root)["key"]
    status, edited = request(api, "/api/card/B", {"note": "checked", "_version": before["edit_version"]}, key=key)
    assert status == 200
    current = rows(api)
    assert current[1]["price_ungraded"] == initial[1]["price_ungraded"]
    single = api._card_result(current[1], current)
    for view in (before, edited, single):
        if issue == "clean":
            assert view["price_ungraded"] == "2.50" and view["scan_grade"] == "9"
            assert not view.get("price_unconfirmed")
            continue
        if issue != "sizes":
            assert "B" in identify_media.disputed_pages(root, current)
            assert view["page_dispute"]
        assert evidence_checks.holds(root, current, grading=True)["B"] == "pair"
        assert view["grade_review"]["action"] == "verify" and view["needs_look"]
        assert not view["scan_grade"] and not view["corners_seen"] and not view["back_corners_seen"]
        assert not view.get("submission_eligible")
        assert view["price_unconfirmed"] and not view["price_ungraded"] and not view["price_psa9"]
        assert view.get("feeder_hold") and view["feeder_hold"] == before.get("feeder_hold")
