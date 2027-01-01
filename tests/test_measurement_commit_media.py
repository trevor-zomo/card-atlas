"""Change the source files at the final database callback, after the proposed readings were checked."""

import shutil
from contextlib import closing

import pytest

from card_grading import activity, app, catalogue, duplicates, measurement_review
from test_clipped_centering import _plain_passes
from test_disputed_manual_edits import OWNER, _measurable_owner
from test_late_shared_ownership import _inject_alias, _patch_late_alias
from test_repairs import AARON, ROSE
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls
from test_set_page_review import _open_app


def snapshot(library):
    return (app.read_catalogue(library), catalogue._mirror_hash(library / "cards.csv"),
            measurement_review.history(library), activity.history(library))


@pytest.mark.parametrize("operation", ["measure", "preview", "apply", "undo"])
@pytest.mark.parametrize("change", ["dispute", "shared", "corrupt", "substitute"])
def test_commit_checks_current_faces_and_their_partners(tmp_path, monkeypatch, operation, change):
    path, data = _measurable_owner(tmp_path, delayed=True)
    with closing(_open_app(tmp_path)) as api:
        rows = app.read_catalogue(tmp_path)[1]
        owner = next(r for r in rows if r["card_id"] == OWNER)
        other = next(r for r in rows if r["card_id"] != OWNER and r.get("back_file"))
        request = dict(card_ids=[OWNER])
        if operation in ("apply", "undo"):
            _, run = measurement_review.measure(api, rows, {OWNER}, "One position", preview=True)
            request["run_id"] = run["id"]
            if operation == "undo":
                measurement_review.decide(api, request | {"action": "apply"})
        before = snapshot(tmp_path)
        altered = []
        # A preview has no activity entry. Its equivalent final step is the review metadata write.
        module, attr = (catalogue, "_mark_changed") if operation == "preview" else (activity, "_event")
        original = getattr(module, attr)

        def inject(*args, **kwargs):
            result = original(*args, **kwargs)
            if not altered:
                altered.append(True)
                target = tmp_path / owner["front_file"]
                if change == "dispute":
                    path.write_bytes(data)
                elif change == "shared":
                    _inject_alias(tmp_path, owner["front_file"], other["back_file"], "hardlink")
                elif change == "substitute":
                    shutil.copyfile(tmp_path / owner["back_file"], target)
                else:
                    target.write_bytes(b"incomplete")
            return result

        with monkeypatch.context() as patch:
            patch.setattr(module, attr, inject)
            with pytest.raises(app.ApiError) as error:
                if operation == "measure":
                    api.measure_card(OWNER)
                elif operation == "preview":
                    measurement_review.measure(api, rows, {OWNER}, "One position", preview=True)
                else:
                    measurement_review.decide(api, request | {"action": operation})
            assert error.value.status == 409
        assert altered == [True]
        assert snapshot(tmp_path) == before


def test_late_rescan_alias_rolls_back_link_and_measurement(tmp_path, monkeypatch):
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    first = _plain_passes(tmp_path, clipped=False)[0]
    first.update(ROSE, card_code="1975-TOPPS-320-ROSE", read_by="hand", status="ok")
    second = dict(first, card_id="c2", same_as=first["card_id"])
    other = dict(first, card_id="c3", **AARON, card_code="1975-TOPPS-1-AARON")
    for row in (second, other):
        for side in ("front", "back"):
            rel = f"images/{row['batch']}/{row['card_id']}_{side}.jpg"
            shutil.copyfile(tmp_path / first[side + "_file"], tmp_path / rel)
            row[side + "_file"] = rel
    app.write_catalogue(tmp_path, [], [first, second, other])
    with closing(_open_app(tmp_path)) as api:
        before = snapshot(tmp_path)
        with monkeypatch.context() as patch:
            late = _patch_late_alias(patch, tmp_path, first["front_file"], other["back_file"])
            with pytest.raises(app.ApiError) as err:
                api.decide_duplicates({"card_ids": ["c2"], "duplicate": duplicates.RESCAN})
            assert err.value.status == 409 and late
        assert snapshot(tmp_path) == before
