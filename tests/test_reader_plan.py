"""Reader job planning must count only work with independent evidence."""

import pytest

from card_grading import activity, app, capture, duplicates, identify
from card_grading.app_settings import Job
from test_identify_ownership import _forbid_hardware, _make_legacy_library


@pytest.mark.parametrize("operation", ["manual", "auto", "retry-count"])
@pytest.mark.parametrize("redo", [True, False])
def test_only_disputed_owners_do_not_contact_the_reader(tmp_path, monkeypatch, operation, redo, request):
    _forbid_hardware(monkeypatch)
    root, rows = _make_legacy_library(tmp_path, count=4)
    owner, scan, unrelated, clean = rows
    scan.update(duplicate=duplicates.RESCAN, same_as=owner["card_id"])
    unrelated.update(batch="Other", back_file=scan["front_file"])
    clean.update(batch="Other")
    capture.write_catalogue(root / capture.CATALOGUE_FILE, list(rows[0]), rows)
    api = app.CardApp(root, url="", grader_url="")
    request.addfinalizer(api.close)
    job = Job("Identify", writes_catalogue=False)
    monkeypatch.setattr(api, "reader_state", lambda **kw: pytest.fail("No eligible card should trigger a reader check"))
    monkeypatch.setattr(identify, "_ask", lambda *args, **kw: pytest.fail("Disputed images reached the reader"))
    if operation == "manual":
        monkeypatch.setattr(api, "start", lambda name, work, **kw: work(job))
        monkeypatch.setattr(api, "_check_sets", lambda batch: None)
        api.identify({"batch": "Box1", "redo": redo})
    elif operation == "auto":
        assert api._read(job, "Box1", redo) == []
    else:
        assert api._unread({row["card_id"] for row in rows}) == 1
        return
    assert not job.problem
    assert any(activity.SHARED_SCAN in line for line in job.log)
