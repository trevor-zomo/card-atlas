"""An exact replay can supply an extra comparison, never a copy decision."""

from contextlib import closing
from copy import deepcopy

import pytest

pytest.importorskip("cv2")

from card_grading import app, app_cards, capture, duplicates, evidence_checks, rescan_center  # noqa: E402
from test_duplicates import picture_card  # noqa: E402


def _hint_rows():
    def scan(cid, front, back, target):
        return dict(card_id=cid, same_as=target, folder_originals="yes",
                    front_file=f"{cid}.jpg", back_file=f"{cid}_b.jpg",
                    front_original=f"{cid}.tif", back_original=f"{cid}_b.tif",
                    front_input_sha256=front * 64, back_input_sha256=back * 64,
                    front_crop_sha256="e" * 64, back_crop_sha256="f" * 64)
    return [scan("A", "a", "b", ""), scan("B", "c", "d", "A"), scan("C", "c", "d", "A")]


@pytest.mark.parametrize("route", ["folder", "direct"])
def test_comparison_follows_full_current_archive_without_changing_the_decision(tmp_path, route):
    library, source = tmp_path / "library", tmp_path / "pages"
    source.mkdir()
    pairs = []
    for n, shift in enumerate((0, 4, 4), 1):
        front, back = source / f"{n}.jpg", source / f"{n}_b.jpg"
        picture_card(1, shift).save(front, dpi=(300, 300))
        picture_card(2, shift).save(back, dpi=(300, 300))
        pairs.append(capture.CardScan(front, back))
    if route == "folder":
        rows = capture.import_folder(source, library, "box", preserve_sides=True)
    else:
        rows = capture.import_cards(pairs, library, "box", preserve_sides=True)

    def comparisons():
        holds = evidence_checks.holds(library, rows, grading=True)
        return duplicates.file_comparisons(rows, holds=holds)

    first, earlier, replay = [r["card_id"] for r in rows]
    assert [r.get("same_as") for r in rows[1:]] == [first, first]
    assert comparisons() == {replay: earlier}
    rows = capture.read_catalogue(library / "cards.csv")[1]
    with closing(app.CardApp(library, "", "")) as api:
        cards = {c["card_id"]: c for c in api.state()["cards"]}
        assert cards[replay]["same_files_as"] == earlier and cards[replay]["same_as"] == first
        assert "same_files_as" not in cards[first] and "same_files_as" not in cards[earlier]
        assert not any(r.get("duplicate") or "same_files_as" in r for r in app.read_catalogue(library)[1])
        assert api.update_card(replay, {"note": "Compare the two copies"})["same_files_as"] == earlier
        path = library / rows[1]["back_original"]
        data = path.read_bytes()
        path.write_bytes(data + b"changed")
        assert all("same_files_as" not in c for c in api.state()["cards"])
        assert "same_files_as" not in api.update_card(replay, {"note": "Review the changed original"})
        path.write_bytes(data)
        assert [c["same_files_as"] for c in api.state()["cards"] if "same_files_as" in c] == [earlier]
    unchanged = deepcopy(rows)
    assert comparisons() == {replay: earlier}
    for row, field in ((rows[1], "back_original"), (rows[2], "front_file")):
        path = library / row[field]
        content = path.read_bytes()
        path.write_bytes(content + b"changed")
        assert comparisons() == {}
        path.write_bytes(content)
        assert comparisons() == {replay: earlier}
    assert rows == unchanged and not app_cards.same_card(rows)
    # Changing the saved target would split two suggestions and bypass this review.
    trial = deepcopy(rows)
    assert not rescan_center.request_links(library, trial, [trial[2]])
    assert duplicates.pending(trial[2])
    for row in rows:
        row["card_code"] = "SAME-PRINT"
    assert not duplicates.mark_same_codes(rows)
    assert comparisons() == {replay: earlier}
    assert [r["same_as"] for r in rows[1:]] == [first, first]


def test_first_exact_pair_is_stable_and_a_new_scan_gets_no_file_hint():
    rows = _hint_rows()
    rows.extend([rows[0] | {"card_id": "D", "same_as": "A"}, rows[2] | {"card_id": "E"}])
    assert duplicates.file_comparisons(rows, holds={}) == {"C": "B", "D": "A", "E": "B"}
    assert duplicates.file_comparisons(rows, holds={"B": "missing"}) == {"D": "A"}
    assert not duplicates.file_comparisons(rows, holds={"A": "pair"})
    assert not duplicates.file_comparisons(rows + [rows[0]], holds={})


@pytest.mark.parametrize("changed", [
    {"same_as": ""}, {"same_as": "gone"}, {"duplicate": "copy"}, {"duplicate": "rescan"},
    {"second_look": "yes"}, {"second_look": "review"}, {"protection": "detected"},
    {"folder_originals": ""}, {"capture_source": "photo"}, {"recovery_position": "3"},
    {"front_file": ""}, {"back_original": ""}, {"front_input_sha256": ""},
    {"front_input_sha256": "c" * 63 + "0"}, {"back_input_sha256": "b" * 64},
    {"front_input_sha256": "d" * 64, "back_input_sha256": "c" * 64},
    {"back_crop_sha256": ""}, {"front_crop_sha256": "c" * 64}, {"card_code": "OTHER"},
])
def test_one_matching_side_an_edit_or_an_unavailable_peer_is_insufficient(changed):
    for index in (1, 2):
        rows = _hint_rows()
        rows[index].update(changed)
        assert not duplicates.file_comparisons(rows, holds={})


@pytest.mark.parametrize("decision", ["copy", "rescan", "pending"])
def test_incoming_decisions_are_never_used_as_alternate_ids(decision):
    rows = _hint_rows()
    other = {"card_id": "X", "same_as": "B", "duplicate": decision}
    if decision == "pending":
        other = {"card_id": "X", "rescan_target": "B", "second_look": "review"}
    rows.append(other)
    before = deepcopy(rows)
    assert not duplicates.file_comparisons(rows, holds={})
    assert rows == before


def test_equal_codes_and_crops_cannot_overrule_conflicts_or_partial_receipts():
    rows = _hint_rows()
    for r in rows:
        r.update(card_code="SAME", player="JOHN DOE")
    for changed in ({"back_input_sha256": "x" * 64}, {"back_input_sha256": "c" * 64},
                    {"back_input_sha256": "d" * 63}, {"back_crop_sha256": "e" * 64}):
        assert not duplicates.file_comparisons([rows[0], rows[1] | changed, rows[2] | changed], holds={})
    rows[1]["player"] = "OTHER PLAYER"
    assert not duplicates.file_comparisons(rows, holds={})


def test_reordered_cluster_or_stale_first_pair_cannot_promote_another_row():
    first, earlier, replay = _hint_rows()
    assert not duplicates.file_comparisons([earlier, first, replay], holds={})
    incomplete = earlier | {"back_crop_sha256": ""}
    rows = [first, incomplete, replay, replay | {"card_id": "D"}]
    assert not duplicates.file_comparisons(rows, holds={"B": "missing"})
