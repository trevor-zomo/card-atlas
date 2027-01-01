"""A missing assessment receipt and a missing source are different review decisions."""

from contextlib import closing

import pytest

from card_grading import app, evidence_checks, quick_review, scan_backing
from test_identity_archive_commit import OWNER, PEER, _decision, _prepare
from test_protection_activity_restore import _open_app
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls


@pytest.mark.parametrize("issue", ["none", "manifest", "page", "protected peer", "seal", "margin", "scale"])
def test_an_old_unsigned_estimate_only_allows_reading_intact_print(tmp_path, monkeypatch, issue):
    manifest = _prepare(tmp_path, "quick", monkeypatch, clipped=True)
    with closing(_open_app(tmp_path)) as api:
        complete = _decision(api, "quick")
        columns, rows = app.read_catalogue(tmp_path)
        by_id = {row["card_id"]: row for row in rows}
        row = by_id[OWNER]
        assert scan_backing.issue(row) == "record"
        assert scan_backing.issue(row, identity_only=True) == ""
        assert evidence_checks.holds(tmp_path, rows)[OWNER] == "missing"
        assert OWNER in evidence_checks.holds(tmp_path, rows, grading=True, identity_only=True)
        if issue == "none":
            assert complete()["confirmed"] == [OWNER]
            saved = {r["card_id"]: r for r in app.read_catalogue(tmp_path)[1]}
            assert not saved[OWNER]["scan_grade"] and not saved[OWNER]["condition_grade"]
            assert not saved[PEER].get("same_as")
            return
        if issue == "manifest":
            manifest.unlink()
        elif issue in ("page", "protected peer"):
            victim = by_id[PEER] if issue == "protected peer" else row
            (tmp_path / victim["back_file"]).write_bytes(b"lost")
        else:
            if issue == "seal":
                row[scan_backing.ASSESSMENT] = "b" * 64
            elif issue == "margin":
                row["back_backing_sha256"] = "f" * 64
            elif issue == "scale":
                row["dpi"] = "300"
            app.write_catalogue(tmp_path, columns, rows)
        before = app.read_catalogue(tmp_path), quick_review._load(tmp_path)
        with pytest.raises(app.ApiError) as error:
            complete()
        assert error.value.status == 409
        assert (app.read_catalogue(tmp_path), quick_review._load(tmp_path)) == before
        assert OWNER in quick_review._blocked(tmp_path, before[0][1], {OWNER})
