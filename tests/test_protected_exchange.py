"""Protection follows both original images when a repair brings two marked faces together."""

import hashlib
from contextlib import closing

import pytest
from PIL import Image

from card_grading import activity, app, backup, capture, evidence_checks, page_identity, protection, repairs, scans
from test_clipped_centering import paper
from test_set_page_review import _open_app


def photo(library, box, number, front, back=None, *, marked="", status=""):
    batch = f"Box{box}"
    cid = f"{batch}-{number:04d}"
    row = dict(card_id=cid, batch=batch, position=str(number), load_id=f"load-{box}",
               scanned_at="2026-12-29T10:00:00", sides=capture.SIDES_CHECKED, status=capture.STATUS_OK,
               dpi="600", card_size=scans.STANDARD, read_by="hand", protection=status)
    for side, image in (("front", front), ("back", back)):
        if image is None:
            continue
        file = library / "images" / batch / f"{cid}_{side}.jpg"
        file.parent.mkdir(parents=True, exist_ok=True)
        image.save(file, quality=95, dpi=(600, 600))
        digest = hashlib.sha256(file.read_bytes()).hexdigest()
        row[f"{side}_file"] = str(file.relative_to(library))
        row[f"{side}_input_sha256"] = digest
        with Image.open(file) as saved:
            row[f"{side}_page_pixels"] = digest + ":" + page_identity.raster(saved)
        if side == marked:
            row["protected_input_sha256"] = digest
    return row


def test_exchange_keeps_both_protected_sources_after_donor_correction_and_reopen(tmp_path):
    lib = tmp_path / "collection"
    # A's front and D's back were identified independently as protected.
    front, back = paper(110), paper(130, reverse=True)
    a = photo(lib, 1, 1, front, paper(95, reverse=True), marked="front", status=protection.DETECTED)
    donor = photo(lib, 1, 2, paper(80), back, marked="back", status=protection.DETECTED)
    reused = photo(lib, 2, 1, back, marked="front", status=protection.REUSED)
    app.save_settings(lib, {"auto": False, "notify": False})
    app.write_catalogue(lib, [], [a, donor, reused])
    with closing(_open_app(lib)) as api:
        with pytest.raises(app.ApiError):
            api.update_card(reused["card_id"], {"protection": ""})
        versions = [repairs.detail(api, row["card_id"])["card"]["version"] for row in (a, donor)]
        choice = dict(card_id=a["card_id"], other_id=donor["card_id"], side="back",
                      version=versions[0], other_version=versions[1])
        proposal = repairs.preview(api, choice)
        repairs.apply(api, choice | dict(preview=proposal["preview"], verified=True))
        # After the exchange the donor has two loose faces. Correcting its
        # status must not release the protected back now carried by A.
        api.update_card(donor["card_id"], {"protection": ""})
        with pytest.raises(app.ApiError):
            api.update_card(reused["card_id"], {"protection": ""})
        columns, rows = app.read_catalogue(lib)
        updated, loose, _ = rows
        assert updated["back_input_sha256"] == donor["back_input_sha256"]
        assert protection.held(updated) and not updated.get("protected_input_sha256")
        assert updated.get("protected_pair_sha256") == page_identity.protected_pair_key(updated)
        assert "protected_pair_sha256" not in api.state()["cards"][0]
        assert not protection.held(loose)
        copies = [photo(lib, 3, 1, front), photo(lib, 3, 2, back), photo(lib, 3, 3, paper(67)),
                  photo(lib, 3, 4, paper(95, reverse=True)), photo(lib, 3, 5, paper(80))]
        for key in ("", "corrupt", "a" * 64):
            legacy = updated | {"protected_pair_sha256": key}
            check = page_identity.protected_copies(lib, [legacy, *copies])
            assert all(c["card_id"] in check for c in copies[:2])
            assert copies[2]["card_id"] not in check
        assert protection.mark_repeats(lib, rows + copies, {r["card_id"] for r in copies}) == {
            copies[0]["card_id"], copies[1]["card_id"]}
        app.write_catalogue(lib, columns, rows + copies)
    destination = tmp_path / "backup"
    destination.mkdir()
    backup.back_up(lib, destination)
    with closing(_open_app(destination / lib.name)) as api:
        for row in (a, reused, *copies[:2]):
            with pytest.raises(app.ApiError, match="paused for protected cards"):
                api.measure_card(row["card_id"])
        current = {c["card_id"]: c for c in api.state()["cards"]}
        for row in (a, reused, *copies[:2]):
            card = current[row["card_id"]]
            assert card.get("protection") and not card.get("scan_grade") and not card.get("centering_worst")
        assert all(not current[r["card_id"]].get("protection") for r in (donor, *copies[2:]))


@pytest.mark.parametrize("incoming", [True, False])
def test_restricted_marker_depends_on_the_face_that_moves(incoming):
    row = dict(protection=protection.REUSED, protected_input_sha256="1" * 64,
               front_input_sha256="1" * 64, back_input_sha256="2" * 64)
    repairs._protect_replacement(row, "back", incoming, protection.DETECTED)
    if incoming:
        assert row["protection"] == protection.DETECTED
        assert not row.get("protected_input_sha256")
        assert row["protected_pair_sha256"] == page_identity.protected_pair_key(row)
    else:
        assert row["protection"] == protection.REUSED
        assert row["protected_input_sha256"] == "1" * 64
        assert not row.get("protected_pair_sha256")


def _exchange(api, first, second, side="back"):
    a, b = (repairs.detail(api, row["card_id"])["card"] for row in (first, second))
    request = dict(card_id=a["card_id"], other_id=b["card_id"], side=side,
                   version=a["version"], other_version=b["version"])
    shown = repairs.preview(api, request)
    return repairs.apply(api, request | dict(preview=shown["preview"], verified=True))


@pytest.mark.parametrize("retained_protected", [False, True])
def test_loose_faces_do_not_spread_protection_during_repeated_exchanges(tmp_path, retained_protected):
    lib = tmp_path / "collection"
    af, ab, bf, bb, cf, cb = (paper(n, reverse=i % 2 == 1)
                              for i, n in enumerate([110, 95, 80, 130, 55, 58]))
    a = photo(lib, 1, 1, af, ab, marked="front" if retained_protected else "",
              status=protection.DETECTED if retained_protected else "")
    b = photo(lib, 1, 2, bf, bb, marked="back", status=protection.DETECTED)
    c = photo(lib, 1, 3, cf, cb)
    originals = [a, b, c]
    protected = [af, bb] if retained_protected else [bb]
    loose = [ab, bf, cf, cb] + ([] if retained_protected else [af])
    other = [photo(lib, 2, i, face) for i, face in enumerate(loose, 1)]
    for row in other:
        row.update(centering_worst="50", condition_grade="9", scan_grade="9")
    app.save_settings(lib, {"auto": False, "notify": False})
    app.write_catalogue(lib, [], originals + other)
    copies = [photo(lib, 3, i, face) for i, face in enumerate(protected, 1)]

    def check():
        rows = app.read_catalogue(lib)[1]
        for row in rows[3:]:
            assert not protection.held(row)
            assert row["scan_grade"] == "9" and row["centering_worst"] == "50"
        assert set(page_identity.protected_copies(lib, rows + copies)) == {r["card_id"] for r in copies}
        return rows[:3]

    with closing(_open_app(lib)) as api:
        _exchange(api, a, b)
        first, donor, _ = check()
        # Losing a marked face does not opt the donor back in to grading.
        assert protection.held(first) and protection.held(donor)
        api.update_card(b["card_id"], {"protection": ""})
        _exchange(api, a, c)
        first, donor, third = check()
        assert not protection.held(donor)
        assert protection.held(first) and protection.held(third)
        assert third["protected_input_sha256"] == b["back_input_sha256"]
        if retained_protected:
            assert first["protected_input_sha256"] == a["front_input_sha256"]
    check()


@pytest.mark.parametrize("mark_first", [True, False])
def test_undone_exchange_never_attributes_a_returned_page_to_the_temporary_owner(tmp_path, mark_first):
    lib = tmp_path / "collection"
    a = photo(lib, 1, 1, paper(110), paper(95, reverse=True),
              status=protection.MANUAL if mark_first else "")
    b = photo(lib, 1, 2, paper(80), paper(130, reverse=True))
    b.update(condition_grade="9", scan_grade="9", centering_worst="50")
    app.save_settings(lib, {"auto": False, "notify": False})
    app.write_catalogue(lib, [], [a, b])
    with closing(_open_app(lib)) as api:
        change = _exchange(api, a, b)
        activity.undo(api, {"id": change["activity_id"]})
        if not mark_first:
            api.update_card(a["card_id"], {"protection": protection.MANUAL})
        rows = app.read_catalogue(lib)[1]
        assert not protection.shared(lib, rows)
        assert b["card_id"] not in evidence_checks.holds(lib, rows, grading=True)
        assert rows[1]["scan_grade"] == "9" and rows[1]["centering_worst"] == "50"
        deletion = api.delete_card(b["card_id"], version=activity.version(rows[1]))
        activity.undo(api, {"id": deletion["activity_id"]})
        assert not protection.shared(lib, app.read_catalogue(lib)[1])


def test_no_mark_remaining_requires_both_originals_and_an_intact_receipt():
    before = dict(protection=protection.DETECTED, front_input_sha256="1" * 64,
                  back_input_sha256="2" * 64, protected_input_sha256="1" * 64)
    after = before | {"front_input_sha256": "3" * 64}
    repairs._protect_replacement(after, "front", False, protection.DETECTED, previous=before, exchange=True)
    assert protection.held(after) and page_identity.protected_inputs(after) == set()
    assert not after["protected_input_sha256"]
    for delta in ({"front_input_sha256": "4" * 64}, {"back_input_sha256": ""},
                  {"protected_pair_sha256": "corrupt"}, {"protection": protection.MANUAL}):
        assert page_identity.protected_inputs(after | delta) is None
    assert page_identity.protected_inputs(before | {"protected_input_sha256": "5" * 64}) is None


def test_replaced_and_retired_detected_photo_still_carries_its_own_hold(tmp_path):
    lib = tmp_path / "collection"
    old, back, replacement = paper(110), paper(95, reverse=True), paper(80)
    before = photo(lib, 1, 1, old, back, marked="front", status=protection.DETECTED)
    from card_grading import page_history
    page_history.remember(lib, before, retiring=("front",))
    after = before | photo(lib, 1, 1, replacement, back, status=protection.DETECTED)
    repairs._protect_replacement(after, "front", False, protection.DETECTED, previous=before)
    old_copy = photo(lib, 2, 1, old)
    loose = photo(lib, 2, 2, back)
    assert page_identity.protected_inputs(after) == {before["front_input_sha256"]}
    assert set(page_identity.protected_copies(lib, [after, old_copy, loose])) == {old_copy["card_id"]}
