"""A mismatched PSA return must not be sent to the grader from the API or work queue."""

import pytest

from card_grading import app, catalogue, evidence_checks, prices, specimens
from test_returned_evidence import ledger, result, submit, view
from test_submission_evidence import sample, saved


@pytest.mark.parametrize("state", ["returned", "submitted"])
def test_disputed_return_pauses_the_queue_until_current_evidence_is_restored(tmp_path, state):
    with saved(tmp_path, [sample("1", own_grade="", price_product=prices.BY_HAND)]) as api:
        (result if state == "returned" else submit)(api, "1")
        assert view(api, "1")["grading_status"] == state
        frozen = ledger(api)
        api.update_card("1", {"player": "OTHER PLAYER"})
        _, rows = app.read_catalogue(tmp_path)
        assert view(api, "1")["grading_status"] == ("conflict" if state == "returned" else "submitted")
        assert view(api, "1")["grading_conflict"]
        assert not evidence_checks.holds(tmp_path, rows)
        assert evidence_checks.problem(tmp_path, rows, "1", grading=True)
        assert "PSA" in view(api, "1")["grade_review"]["advice"]
        assert "1" not in {r["card_id"] for r in api.waiting(rows)["grade"]}
        assert ledger(api) == frozen
        api.update_card("1", {"player": "TEST PLAYER"})
        _, restored = app.read_catalogue(tmp_path)
        assert not evidence_checks.holds(tmp_path, restored, grading=True)
        assert view(api, "1")["grading_status"] == state
        assert not view(api, "1")["grading_conflict"]
        assert ledger(api) == frozen


@pytest.mark.parametrize("batch", [False, True])
def test_dispatch_does_not_even_check_the_model_on_an_unresolved_return(tmp_path, monkeypatch, batch):
    with saved(tmp_path, [sample("1", own_grade="", price_product=prices.BY_HAND)]) as api:
        result(api, "1")
        api.update_card("1", {"player": "OTHER PLAYER"})
        monkeypatch.setattr(api, "grader_state", lambda **kwargs: pytest.fail("contacted offline grader"))
        if batch:
            api.start = lambda name, work, **kwargs: work(app.Job(name, False))
            assert "PSA" in api.ai_grade_batch({"card_ids": ["1"]})
        else:
            with pytest.raises(app.ApiError, match="PSA"):
                api.ai_grade_card("1")


def test_return_check_does_not_allocate_unrelated_or_newly_linked_capture_ids(tmp_path):
    with saved(tmp_path, [sample("1", own_grade="", price_product=prices.BY_HAND)]) as api:
        result(api, "1")
        query = "SELECT * FROM capture_identities ORDER BY rowid"
        original_ids = catalogue.review_data(tmp_path, query)
        _, rows = app.read_catalogue(tmp_path)
        rows += [sample("2"), sample("3")]
        assert set(specimens.projections(tmp_path, rows)) == {"1"}
        rows[0].update(duplicate="rescan", same_as="2")
        projections = specimens.projections(tmp_path, rows)
        assert set(projections) == {"1", "2"}
        assert projections["2"].conflict
        assert catalogue.review_data(tmp_path, query) == original_ids
