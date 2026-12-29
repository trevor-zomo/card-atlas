"""A catalogue code contains only a surname. A second scan must agree on more than that."""

import csv
import io
from threading import RLock

import pytest
from PIL import Image

from card_grading import (
    app_cards,
    duplicates,
    evidence_checks,
    identify,
    identity_drafts,
    identity_review,
    match_evidence,
    rescan_center,
    scan_backing,
)
from card_grading.app_card_ops import CardOpsMixin
from card_grading.app_settings import DEFAULT_SETTINGS, ApiError, read_catalogue, write_catalogue


class Offline(CardOpsMixin):
    def __init__(self, library):
        self.library, self.lock = library, RLock()

    def _require_idle_writer(self):
        pass

    def settings(self):
        return DEFAULT_SETTINGS


def _card(library, cid, *, player="NOLAN RYAN", mini=(), **extra):
    (library / "images").mkdir(exist_ok=True)
    fields = dict(year="1981", brand="FLEER", card_number="533", player=player)
    code = identify.card_code(*fields.values())
    row = fields | dict(
        card_id=cid, card_code=code, scanned_at=cid, batch="A", status="ok", capture_source="scanner", dpi="300",
        card_size="mini" if "front" in mini else "standard", triage="submit", scan_grade="10", condition_grade="10",
        centering_worst="51", corners_seen="4", back_corners_seen="4", price_ungraded="4", price_psa10="200")
    for side, color in (("front", "crimson"), ("back", "navy")):
        image = Image.new("RGB", (778, 1078), (198, 207, 215))
        image.paste((245, 245, 238), (14, 14, 764, 1064))
        image.paste(color, (54, 54, 724, 1024))
        image.paste("lime", (195, 292, 452, 660))
        if side in mini:
            image = image.resize((702, 963))
        row[side + "_file"] = f"images/{side}{cid}.png"
        image.save(library / row[side + "_file"], dpi=(300, 300))
    return row | extra


def _save(library, rows):
    write_catalogue(library, list(dict.fromkeys(k for row in rows for k in row)), rows)
    return read_catalogue(library)[1]


def _resolve(service, first, second):
    return rescan_center.resolve(service, dict(
        card_id=second["card_id"], target_id=first["card_id"], decision="link", stamp=second["scanned_at"],
        target_stamp=first["scanned_at"], code=second["card_code"]))


@pytest.mark.parametrize("other", [dict(mini=("front", "back")), dict(mini=("back",)), dict(player="MIKE RYAN"),
                                    dict(read_by="device", read_front="NOLAN RYAN", read_back="MIKE RYAN")])
def test_manual_confirmation_cannot_override_conflicting_identities(tmp_path, other):
    service = Offline(tmp_path)
    first, second = _save(tmp_path, [_card(tmp_path, "A"), _card(tmp_path, "B", second_look="review", **other)])
    assert first["card_code"] == second["card_code"]
    with pytest.raises(ApiError):
        _resolve(service, first, second)
    assert read_catalogue(tmp_path)[1] == [first, second]


@pytest.mark.parametrize("other", [dict(mini=("front", "back")), dict(mini=("back",)), dict(player="MIKE RYAN")])
def test_legacy_links_with_contradictory_scans_cannot_supply_measurements_or_prices(tmp_path, other):
    rows = [_card(tmp_path, "A"), _card(tmp_path, "B", duplicate="rescan", same_as="A", **other)]
    first, second = _save(tmp_path, rows)
    assert evidence_checks.holds(tmp_path, [first, second], grading=True)["A"] == "pair"
    assert app_cards.measured_row(tmp_path, first, (second,)) == {scan_backing.COLUMN: "pair"}
    exported, = csv.DictReader(io.StringIO(Offline(tmp_path).submission_csv().decode()))
    assert not any(exported[k] for k in ("scan_grade", "judged_grade", "judged_price", "est_net_gain"))


def test_editing_a_given_name_alone_breaks_the_link(tmp_path):
    _save(tmp_path, [_card(tmp_path, "A"), _card(tmp_path, "B", duplicate="rescan", same_as="A")])
    Offline(tmp_path).update_card("A", {"player": "MIKE RYAN"})
    first, second = read_catalogue(tmp_path)[1]
    assert first["card_code"] == second["card_code"]
    assert duplicates.pending(second) and not second["duplicate"]


@pytest.mark.parametrize(("player", "other", "conflict"), [
    ("NOLAN RYAN", "MIKE RYAN", True), ("KEN GRIFFEY SR", "KEN GRIFFEY JR.", True),
    ("ROD CAREW", "1980 LEADERS: DON BAYLOR / ROD CAREW", False), ("MUMPHREY", "JERRY MUMPHREY", False),
    ("PETE ROSE", "PETE E. ROSE", False), ("WILLY MONTANEZ", "WILLIE MONTAÑEZ", False),
    ("DOUG DE CINCES", "DOUG DECINCES", False), ("N. RYAN", "NOLAN RYAN", False)])
def test_names_are_evidence_only_when_they_contradict(player, other, conflict):
    a, b = dict(player=player), dict(player=other)
    assert match_evidence.player_conflict(a, b) is conflict
    assert match_evidence.player_conflict(b, a) is conflict


def test_a_photo_supplies_no_scale_but_does_not_hide_a_later_conflict(tmp_path):
    photo = _card(tmp_path, "A", capture_source="photo", mini=("back",))
    standard = _card(tmp_path, "B")
    mini = _card(tmp_path, "C", mini=("front", "back"))
    assert not match_evidence.copy_conflict(tmp_path, [photo, standard])
    assert match_evidence.copy_conflict(tmp_path, [photo, standard, mini])


def _review(service, row, action, **fields):
    records = identity_drafts.records(service.library)
    version = identity_drafts.version(service.library, row, records.get(row["card_id"], {}))
    return identity_review.decide(service, dict(card_id=row["card_id"], version=version, action=action, **fields))


@pytest.mark.parametrize("route", ["edit", "bulk", "protected", "target", "legacy"])
def test_a_draft_cannot_lose_its_pair_warning_by_becoming_a_rescan(tmp_path, route):
    service = Offline(tmp_path)
    rows = [_card(tmp_path, "A"), _card(tmp_path, "B", same_as="A")]
    for row in rows:
        row.update(dict.fromkeys((*app_cards.CODE_FIELDS, "card_code"), ""))
    if route == "protected":
        rows[1]["protection"] = "sleeve"
    first, second = _save(tmp_path, rows)
    disputed = first if route == "target" else second
    _review(service, disputed, "stage", reading=dict(evidence=dict(front="ALPHA AARON", back="BRAVO BROWN")))
    # Staging now retains unattributed prices privately. A rejected link must change nothing else.
    assert not disputed.get("price_binding")
    disputed["price_binding"] = "review"
    assert [first, second] == read_catalogue(tmp_path)[1]
    assert identity_review.needs_pair_check(tmp_path, disputed)
    if route == "legacy":
        second["duplicate"] = "rescan"
        assert evidence_checks.holds(tmp_path, [first, second], grading=True)["A"] == "pair"
        return
    with pytest.raises(ApiError, match="Check both scans"):
        if route == "bulk":
            service.decide_duplicates(dict(card_ids=["B"], duplicate="rescan"))
        else:
            service.update_card("B", dict(duplicate="rescan"))
    assert [first, second] == read_catalogue(tmp_path)[1]
    assert identity_review.needs_pair_check(tmp_path, disputed)


def test_raw_pair_dispute_needs_explicit_confirmation_even_after_restaging(tmp_path):
    service = Offline(tmp_path)
    row, = _save(tmp_path, [_card(tmp_path, "A", read_by="device", read_front="NOLAN RYAN", read_back="MIKE RYAN")])
    with pytest.raises(ApiError, match="Check both scans"):
        service.update_card("A", dict(year="1982"))
    fields = {k: row[k] for k in app_cards.CODE_FIELDS}
    reading = fields | dict(evidence=dict(front="NOLAN RYAN", back="NOLAN RYAN", number="533"))
    _review(service, row, "stage", reading=reading)
    assert identity_review.needs_pair_check(tmp_path, row)
    with pytest.raises(ApiError, match="Check that both scans"):
        _review(service, row, "confirm", fields=fields)
    _review(service, row, "confirm", fields=fields, checked_pair=True)
    assert not identity_review.needs_pair_check(tmp_path, read_catalogue(tmp_path)[1][0])


def test_same_code_cannot_combine_different_parallel_printings(tmp_path):
    def parallel(cid, color, **values):
        return _card(tmp_path, cid, player=f"NOLAN RYAN ({color} REFRACTOR)", read_by=identify.BY_HAND, **values)

    first, second = _save(tmp_path, [parallel("A", "RED"), parallel("B", "BLUE", second_look="review")])
    assert first["card_code"] == second["card_code"]
    with pytest.raises(ApiError, match="printings"):
        _resolve(Offline(tmp_path), first, second)
    assert read_catalogue(tmp_path)[1] == [first, second]
    second.update(second_look="", duplicate="rescan", same_as="A")
    assert evidence_checks.holds(tmp_path, [first, second], grading=True)["A"] == "pair"
    assert duplicates.mark_same_codes([first, second]) == {"A", "B"}
    assert duplicates.pending(second) and not second["same_as"]


@pytest.mark.parametrize("change", [dict(year="1980"), dict(brand="FLEER UPDATE"), dict(card_number="534")])
def test_old_link_cannot_supply_evidence_for_a_different_year_set_or_number(tmp_path, change):
    first = _card(tmp_path, "A")
    second = _card(tmp_path, "B", duplicate="rescan", same_as="A") | change
    second["card_code"] = identify.card_code(*(second[k] for k in identify.CODE_FIELDS))
    assert first["card_code"] != second["card_code"]
    rows = _save(tmp_path, [first, second])
    assert evidence_checks.holds(tmp_path, rows, grading=True)["A"] == "pair"
    assert app_cards.measured_row(tmp_path, first, (second,)) == {scan_backing.COLUMN: "pair"}


def test_consistent_printing_and_number_formatting_permit_a_copy_comparison(tmp_path):
    first = dict(year="1984", brand="FLEER UPDATE", card_number="U-1", player="TEST PLAYER [RED REFRACTOR]")
    second = first | dict(card_number="U1", player="TEST PLAYER (RED REFRACTOR) (ROOKIE CARD)")
    assert not match_evidence.copy_conflict(tmp_path, [first, second])
