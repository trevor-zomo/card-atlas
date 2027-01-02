"""Keep the original scanner receipt attached through every way of confirming a reading."""

import hashlib
import json
from contextlib import closing

import pytest

from card_grading import (
    activity,
    app,
    app_cards,
    catalogue,
    duplicates,
    identify,
    identity_review,
    protection,
    scan_backing,
    sets,
)
from test_independent_decisions import CODE, FIELDS, OWNER, PEER, row
from test_protection_activity_restore import _open_app
from test_quick_review import request
from test_review_archive_guards import _archive
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls
from test_set_page_review import _by_id


def _prepare(root, route, monkeypatch, clipped):
    manifest, _ = _archive(root)
    original = _by_id(root)[OWNER]
    original.update(year="", brand="", card_number="", player="", card_code="", read_by="",
                    corners_seen="4", back_corners_seen="4", condition_grade="9", scan_grade="9",
                    centering_left_right="50/50", centering_top_bottom="50/50", centering_worst="50",
                    feed_edge_ceilings="[]", measurement_media_sha256="", backing_assessment_sha256="")
    if not clipped:
        # The unmarked full page has no clearance. Never claim extra backing.
        for side in ("front", "back"):
            reading = json.loads(original[side + "_backing"])
            original[side + "_backing"] = json.dumps(reading | {"cut": False})
            original[side + "_backing_sha256"] = scan_backing.page_checksum(original, side)
    peer = row(root, PEER, blank=route != "identify", shade=10, same_as=OWNER, duplicate=duplicates.RESCAN,
               protection=protection.MANUAL, read_by="reader" if route == "identify" else "")
    peer.update(scanned_at="2026-12-28T13:00:00")
    if route == "identify":
        original.update(**FIELDS, card_code=CODE, read_by="hand")

        def read(record, library, *args, decoded, **kwargs):
            assert record["card_id"] == PEER
            for col in ("front_file", "back_file"):
                decoded.digests[col] = hashlib.sha256((library / record[col]).read_bytes()).hexdigest()
            return dict(year="1989", brand="TOPPS", card_number="2", player="PLAYER B", read_by="test",
                        card_code="1989 TOPPS #2 PLAYER B", read_source="reader", read_front="PLAYER B",
                        read_back="PLAYER B", read_number="2", identify_note="", read_warning=""), {}, ""

        monkeypatch.setattr(identify, "_identify_row", read)
    sets.add_set(root, "1989", "TOPPS", ["PLAYER A #1|2.00|80.00|200.00", "PLAYER B #2|3|90|220"], "fixture")
    app.write_catalogue(root, [], [original, peer])
    activity.added(root, [original])
    assert app_cards.intact_sources(root, original)
    return manifest


def _decision(api, route):
    if route == "identify":
        return lambda: identify.identify_library(api.library, redo=True, workers=1, turn_images=False)
    version = identity_review.detail(api, OWNER)["version"]
    proof = dict(front="PLAYER A", back="PLAYER A", number="1", warning="", sure=True, twin=False)
    identity_review.decide(api, dict(action="stage", card_id=OWNER, version=version, suggestions=[FIELDS],
                                     reading=FIELDS | dict(read_by="Mac", identify_note="", evidence=proof)))
    choices = {OWNER: "confirm"}
    group = request(api, "mark", request(api, "start", size=10), card_id=OWNER, choice="confirm")
    return lambda: request(api, "finish", group, choices=choices)


@pytest.mark.parametrize("route", ["quick", "identify"])
@pytest.mark.parametrize("change", ["manifest", "file", "none"])
@pytest.mark.parametrize("clipped", [False, True])
def test_original_survives_identity_detachment_until_commit(tmp_path, monkeypatch, route, change, clipped):
    manifest = _prepare(tmp_path, route, monkeypatch, clipped)
    with closing(_open_app(tmp_path)) as api:
        decide = _decision(api, route)
        initial = app.read_catalogue(tmp_path)
        csv = catalogue._mirror_hash(tmp_path / "cards.csv")
        owner = _by_id(tmp_path)[OWNER]
        affected = manifest if change == "manifest" else tmp_path / owner["back_file"]
        saved = affected.read_bytes()
        called = []
        target, method = (activity, "_event") if route == "quick" else (catalogue, "_mark_changed")
        real = getattr(target, method)

        def intervene(*args, **kwargs):
            value = real(*args, **kwargs)
            if not called:
                called.append(True)
                if change == "manifest":
                    affected.unlink()
                elif change == "file":
                    affected.write_bytes((tmp_path / owner["front_file"]).read_bytes())
            return value

        with monkeypatch.context() as m:
            m.setattr(target, method, intervene)
            if change != "none":
                with pytest.raises(app.ApiError) as err:
                    decide()
                assert err.value.status == 409
                assert called
                assert app.read_catalogue(tmp_path) == initial
                assert catalogue._mirror_hash(tmp_path / "cards.csv") == csv
                affected.write_bytes(saved)
            else:
                decide()
                assert called
        if change != "none":
            decide()  # The same reviewed choice remains available after restoring the evidence.
        after = _by_id(tmp_path)
        assert app_cards.intact_sources(tmp_path, after[OWNER])
        # A legacy assessment with no clearance cannot retain its old 9,
        # irrespective of the feed flag or whether the read was retried.
        assert after[OWNER]["scan_grade"] == ""
        assert after[OWNER]["card_code"]
        assert duplicates.pending(after[PEER]) and not after[PEER].get("same_as")
