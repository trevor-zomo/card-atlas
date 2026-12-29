"""An owner can identify a card independently while a saved guide quote is still disputed."""

import hashlib
from contextlib import closing

import pytest

from card_grading import app, backup, capture, evidence_checks, identify, prices, sets
from test_api_product_conflicts import card
from test_folder_integrity import local as local
from test_folder_integrity import photo
from test_paper_pair_identity import comment
from test_saved_partner_evidence import add
from test_submission_evidence import exported


def saved_prices(api, reader):
    a, b, c, d = [photo(i, "JPEG") for i in range(1, 5)]
    add(api, (a, b))
    add(api, (c, d))
    sets.add_set(api.library, "1996", "Topps", ["Alex Smith #250|10|||150"], "base")
    columns, rows = app.read_catalogue(api.library)
    for row in rows:
        row.update(card(row["card_id"], read_by=reader), triage="submit", own_grade="8")
    app.write_catalogue(api.library, columns, rows)
    assert prices.price_library(api.library, redo=True) == (1, 1)  # one listing for two unlinked copies
    columns, rows = app.read_catalogue(api.library)
    assert all(r.get("price_ungraded") == "10.00" and not prices.unconfirmed_price(r) for r in rows)
    return columns, rows


@pytest.mark.parametrize("reader", ["", "Mac", identify.BY_HAND])
@pytest.mark.parametrize("cause", ["paired", "older", "older-photo", "protected"])
def test_guide_amounts_are_withheld_immediately_including_backup_and_csv(local, reader, cause, tmp_path):
    local.reader_state = local.grader_state = lambda **_: {"reachable": False}
    columns, rows = saved_prices(local, reader)
    a, b = rows
    if cause == "paired":
        b["capture_checks"] = '[{"code":"pair","side":""}]'
    else:
        # Recreate an older accepted pair using a different container of its peer's back.
        raw = comment((local.library / a["back_original"]).read_bytes())
        (local.library / b["back_original"]).write_bytes(raw)
        b["back_input_sha256"] = hashlib.sha256(raw).hexdigest()
        if cause == "protected":
            a["protection"] = "manual"
        if cause == "older-photo":
            b["capture_source"] = "photo"
    app.write_catalogue(local.library, columns, rows)
    before = app.read_catalogue(local.library)[1]
    affected = {b["card_id"]} if cause == "paired" else {r["card_id"] for r in rows}
    assert affected <= {cid for cid, reason in evidence_checks.holds(local.library, before).items() if reason == "pair"}
    assert affected <= prices.price_issues(local.library, before).keys()

    def check(api):
        current = api.state()
        assert current["totals"]["value"] == ("10.00" if cause == "paired" else "0.00")
        for view in current["cards"]:
            if view["card_id"] in affected:
                assert view["price_unconfirmed"] and not view["price_ungraded"]
                assert not view["price_psa8"] and not view["grading_gain"]
                assert not view["worth_grading"] and not view["submission_eligible"]
            else:
                assert view["price_ungraded"] == "10.00"
        for row in exported(api):
            if row["card_id"] in affected:
                assert not row["price_ungraded"] and not row["judged_price"] and not row["est_net_gain"]
        assert not api._card_result(b, before)["price_ungraded"]

    check(local)
    copy = tmp_path / "copy"
    copy.mkdir()
    backup.back_up(local.library, copy)
    with closing(app.CardApp(copy / local.library.name, "", "")) as restored:
        check(restored)
    assert app.read_catalogue(local.library)[1] == before
    assert all(not capture.pair_flagged(row) for row in before) == (cause != "paired")
    prices.price_library(local.library, redo=True)
    for row in app.read_catalogue(local.library)[1]:
        if row["card_id"] in affected:
            assert not row.get("price_ungraded") and row["card_code"]


def test_owner_amounts_survive_an_unreliable_pair_but_do_not_support_submission(local):
    columns, rows = saved_prices(local, identify.BY_HAND)
    rows[1].update(price_product=prices.BY_HAND, price_binding="", price_ungraded="3.00",
                   capture_checks='[{"code":"reuse","side":""}]')
    app.write_catalogue(local.library, columns, rows)
    for _ in range(2):
        current = app.read_catalogue(local.library)[1]
        view = local._card_result(current[1], current)
        assert view["price_ungraded"] == "3.00" and not view["submission_eligible"]
        assert not view["grading_gain"] and not view["worth_grading"]
        prices.price_library(local.library, redo=True)
