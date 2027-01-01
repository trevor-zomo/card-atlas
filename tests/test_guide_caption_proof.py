"""An extra caption on one exact current listing is not permission to normalize a different title."""

import csv

import pytest

from card_grading import app_cards, identify, pricedb, prices
from test_submission_evidence import sample, saved

BASE = dict(year="1972", brand="TEST", card_number="38", player="CASEY SKATER", as_of="2026",
            source="fixture (lot 8)")


def line(label, **changes):
    return BASE | dict(player=BASE["player"] + " " + label, price_ungraded="10.00", price_psa8="150.00") | changes


def quoted(folder, *lines, title=BASE["player"]):
    controls = [BASE | dict(player=f"MEMBER {i}", card_number=str(i), price_ungraded="10", price_psa9="50")
                for i in range(500, 500 + pricedb.GRADE9_MIN_LINES)]
    for file, fields, entries in ((pricedb.CHECKLIST_FILE, pricedb.CHECKLIST_COLUMNS, [BASE | {"player": title}]),
                                  (pricedb.GUIDE_FILE, pricedb.GUIDE_COLUMNS, [*lines, *controls])):
        with (folder / file).open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fields)
            writer.writeheader()
            writer.writerows(entries)
    row = sample("38", **BASE, card_code="1972-TEST-38-SKATER", read_by=identify.BY_HAND)
    row.update(price_ungraded="", price_psa8="", price_product="")
    with pricedb.SqliteGuide(folder) as guide, pricedb.SqliteChecklist(folder) as checklist:
        return row | prices._local_prices(row, guide, checklist)


def projection(folder, row):
    return app_cards.card_view(row, price_issues=prices.price_issues(folder, [row]))


@pytest.mark.parametrize("role,lines", [
    ("single_caption", [line("(BOYHOOD PHOTO)")]),
    ("single_caption", [line("(ALL STAR ROOKIE) (ROOKIE CARD)")]),
    ("single_outlier_omitted", [line("(ROOKIE CARD)", price_psa9="3200", price_psa10="4000")]),
    ("single_outlier_omitted", [line("(IN ACTION)", price_psa9="3200")]),
    ("unique_base", [line("(ROOKIE CARD)"), line("(BLUE)", price_ungraded="4")]),
    ("unique_base", [line("(ROOKIE CARD)"), line("(RED)", price_ungraded="20", price_psa8="160")]),
])
def test_title_decision_survives_current_detail_and_summary_without_persisting_to_the_row(tmp_path, role, lines):
    row = quoted(tmp_path, *lines)
    with saved(tmp_path, [row]) as api:
        before = prices.read_catalogue(tmp_path / prices.CATALOGUE_FILE)[1]
        receipt = api._card_result(before[0], before)
        record, = api.state()["cards"]
        assert not record["price_unconfirmed"] and not record["unread"]
        assert record["price_authority"] == receipt["price_authority"] == {
            "role": role, "fields": ["caption-v1", role, "38", row["price_binding"],
                                     *(row[k] for k in prices._BOUND_FIELDS)]}
        assert record["price_ungraded"] == "10.00" and record["price_psa8"] == "150.00"
        assert record["price_note"] == row["price_note"] and record["price_dearest"] == row["price_dearest"]
        if role == "single_outlier_omitted":
            assert "is left out" in record["price_note"] and not record["price_psa9"] and not record["price_psa10"]
        assert "price_authority" not in before[0]
        assert prices.read_catalogue(tmp_path / prices.CATALOGUE_FILE)[1] == before


@pytest.mark.usefixtures("csv_mirror")
def test_no_proof_from_saved_or_mutated_fields_or_from_a_plain_warning_map(tmp_path):
    row = quoted(tmp_path, line("(ALL TIME ALL STAR)"))
    issues = prices.price_issues(tmp_path, [row])
    assert not issues and not list(issues.items())  # unchanged warning-map contract, including Undo
    proof = app_cards.card_view(row, price_issues=issues)["price_authority"]
    proof["fields"][-1] = "99"
    assert app_cards.card_view(row, price_issues=issues)["price_authority"]["fields"][-1] == ""
    assert "price_authority" not in app_cards.card_view(row | {"price_authority": proof}, price_issues=dict(issues))
    for field in prices._AUTHORITY_FIELDS:
        edited = row.copy()
        del edited[field]
        if field != "card_id":
            assert "price_authority" not in projection(tmp_path, edited)
        assert issues.authority(edited | {"price_unconfirmed": False, "unread": False}) is None
    for change in ({"player": "SKATER"}, {"price_product": row["price_product"] + " #38"},
                   {"price_note": "Other"}, {"price_ungraded": "150.00", "price_psa8": "10.00"},
                   {"price_psa9": "17.00"}, {"price_dearest": "55.00"}, {"read_warning": "Check sides"}):
        edited = row | change
        edited["price_binding"] = prices._binding(edited)
        assert "price_authority" not in projection(tmp_path, edited)
        assert "price_authority" not in app_cards.card_view(edited, price_issues=issues)
    quoted(tmp_path, line("(ALL TIME ALL STAR)", price_psa8="25"))
    assert "price_authority" not in projection(tmp_path, row)


@pytest.mark.parametrize("entry", [
    line("(MVP)"), line("(WILLIE)"), line("(RED)"), line("(PHOTO OTHER PLAYER)"), line("(OTHER PLAYER PHOTO)"),
    line("(BOYHOOD PHOTO)", player="CASEY SKATER #38 (BOYHOOD PHOTO)"),
    line("(BOYHOOD PHOTO)", player="CASEY SKATER (BOYHOOD PHOTO) (ROOKIE CARD)"),
    line("(BOYHOOD PHOTO)", source="List #39"), line("(BOYHOOD PHOTO)", source="List (left open"),
    line("(BOYHOOD PHOTO)", source="List ((nested))"), line("(BOYHOOD PHOTO)", source=""),
])
def test_no_extra_role_for_credits_alternate_names_or_malformed_sources(tmp_path, entry):
    row = quoted(tmp_path, entry)
    assert "price_authority" not in projection(tmp_path, row)


def test_base_requires_one_checklist_spelling_and_a_single_matching_base(tmp_path):
    rookie = line("(ROOKIE CARD)")
    for parallel in (line("(RED)", player="OTHER SKATER (RED)"), line("(RC)"), line("(PHOTO OTHER PLAYER)")):
        row = quoted(tmp_path, rookie, parallel)
        assert "price_authority" not in projection(tmp_path, row)
    row = quoted(tmp_path, rookie, line("(BLUE)"), title="CASEY SKATER | C SKATER")
    assert "price_authority" not in projection(tmp_path, row)
