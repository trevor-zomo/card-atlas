"""The optional local audit can review a saved label, never accept or replace one."""

import hashlib
import io
import json
from contextlib import contextmanager
from dataclasses import replace

import pytest
from PIL import Image

from card_grading import app_cards, match_evidence, reader_audit, reader_images, reader_pipe
from card_grading.app_settings import ApiError, Job

ROSE = dict(year="1981", brand="TOPPS", card_number="320", player="PETE ROSE")
OTHER = dict(year="1976", brand="TOPPS FOOTBALL", card_number="53", player="MIKE BARNES")
NUMBER = "Different card numbers appear on this card. Check both faces."
PUBLISHER = "Different publishers appear on this card. Check both faces and the set."


def guide(*titles, made_at="today"):
    sets = [dict(year=t["year"], brand=t["brand"], cards=[dict(number=t["card_number"], player=t["player"])])
            for t in titles]
    return json.dumps(dict(sets=sets, made_at=made_at)).encode()


def reply(title=ROSE, decision="identify", warning="", position="", sure=True, **extras):
    proof = dict(front=title["player"], back=title["player"], number=title["card_number"], sure=sure,
                 warning=warning, twin=False)
    reading = dict(title, read_by="Mac", evidence=proof, identify_note=warning, player_position=position)
    return decision, dict(reading=reading, suggestions=[], front_rotation=0, back_rotation=0, **extras)


def jpeg(color):
    buf = io.BytesIO()
    Image.new("RGB", (80, 110), color).save(buf, "JPEG")
    return buf.getvalue()


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def card(tmp_path, monkeypatch):
    root = tmp_path / "library"
    helper = tmp_path / "CardAtlasReader"
    helper.write_bytes(b"reader 1")
    helper.chmod(0o700)
    row = dict(ROSE, card_id="test", scanned_at="yesterday", read_source="device", read_by="Mac",
               card_code="1981-TOPPS-320-ROSE", read_front=ROSE["player"], read_back=ROSE["player"],
               read_number="320", price_ungraded="10.00", batch="box", same_as="other-copy")
    for side, color in (("front", "red"), ("back", "blue")):
        row[side + "_file"] = f"images/box/{side}.jpg"
        path = root / row[side + "_file"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(jpeg(color))
    log = []
    responses = []

    @contextmanager
    def session(executable, job, data):
        assert executable == helper and not job.stop.is_set()
        log.append("open")

        class Reader:
            @staticmethod
            def read(front, back):
                log.append((sha(front), sha(back)))
                result = responses.pop(0) if responses else reply()
                return result() if callable(result) else result

        yield Reader()

    monkeypatch.setattr(reader_pipe, "session", session)
    return root, row, helper, log, responses


def review(helper, *titles):
    return reader_audit.session(helper, guide(*(titles or [ROSE])), Job("Audit", False))


def test_exclusions_before_media(card, monkeypatch):
    root, row, helper, log, _ = card
    monkeypatch.setattr(app_cards, "intact_sources", lambda *_: pytest.fail("must not inspect this card"))
    with review(helper) as audit:
        for changes in [dict(card_code=""), dict(read_source="reader"), dict(read_by="hand"), dict(read_by="iPhone"),
                        dict(price_product="entered by hand"), dict(duplicate="rescan"), dict(second_look="review"),
                        dict(protection="manual"), dict(protection="detected"),
                        dict(capture_checks='[{"code":"pair"}]'),
                        dict(read_warning=match_evidence.REPEATED_FACE), dict(read_number="321")]:
            assert audit.review(root, row | changes) is None
    assert not log


def test_current_is_lazy_and_bound_to_the_whole_observation(card, monkeypatch):
    root, row, helper, log, _ = card
    row_before = row.copy()
    with review(helper) as audit:
        result = audit.review(root, row)
        assert result.status == "supported" and result.binding
        another = audit.review(root, row | {"card_id": "other"})
        assert another.binding != result.binding
    assert row == row_before and log == ["open", (sha(jpeg("red")), sha(jpeg("blue")))]
    log.clear()
    with reader_audit.session(helper, guide(ROSE, made_at="later"), Job("Review", False)) as audit:
        assert audit.current(root, row, result)
        assert not audit.current(root, row, replace(result, status="disputed"))
        assert not audit.current(root, row, replace(result, reason="new"))
        for field in ("card_id", "scanned_at", "card_code", "year", "brand", "card_number", "player", "read_front",
                      "read_back", "read_number", "read_source", "read_by", "price_ungraded", "front_input_sha256"):
            assert not audit.current(root, row | {field: "other"}, result)
        assert not audit.current(root, row, result, prior=(sha(jpeg("red")), sha(jpeg("blue"))))
    with review(helper, ROSE, OTHER) as audit:
        assert not audit.current(root, row, result)
    with monkeypatch.context() as change:
        change.setattr(reader_audit, "POLICY", "changed")
        with review(helper) as audit:
            assert not audit.current(root, row, result)
    helper.write_bytes(b"reader 2")
    with review(helper) as audit:
        assert not audit.current(root, row, result)
    assert not log


def test_witnessed_preturn_beats_uncertain_current_but_not_an_independent_conflict(card):
    root, row, helper, log, responses = card
    kept = root / "originals/box/back.jpg"
    kept.parent.mkdir(parents=True)
    kept.write_bytes(jpeg("yellow"))
    prior = (sha(jpeg("red")), sha(jpeg("yellow")))
    # A review-only shortened number and generic TOPPS label cannot establish a sport conflict.
    weak = reply(dict(OTHER, brand="TOPPS", card_number="5"), "review", "Not in set lists", "Defensive Tackle")
    responses.extend([weak, reply()])
    with review(helper) as audit:
        assert audit.review(root, row).status == "unresolved"
        result = audit.review(root, row, prior=prior)
        assert result.status == "supported" and result.reason == "exact_prior"
        assert audit.current(root, row, result, prior=prior) and not audit.current(root, row, result)
        stale = audit.review(root, row, prior=prior[::-1])
        assert stale.status == "unresolved" and not stale.binding
    assert log == ["open", (prior[0], sha(jpeg("blue"))), prior]
    responses.extend([reply(decision="review", warning=NUMBER), reply(decision="review", warning=PUBLISHER)])
    with review(helper) as audit:
        result = audit.review(root, row, prior=prior)
        assert result.status == "disputed" and result.reason == "number_conflict+publisher_conflict"
        kept.write_bytes(jpeg("white"))
        assert not audit.current(root, row, result, prior=prior)


def test_no_autocorrection_or_ocr_only_promotion(card):
    root, row, helper, _, responses = card
    for reading, expected in [
        (reply(OTHER), "unresolved"), (reply(sure=False), "unresolved"), (reply(decision="review"), "unresolved"),
        (("unreadable", None), "unresolved"), (reply(position="Kicker"), "disputed"),
        (reply(verified_number="321"), "disputed"), (reply(decision="review", warning=NUMBER), "disputed"),
    ]:
        responses.append(reading)
        with review(helper, ROSE, OTHER) as audit:
            result = audit.review(root, row)
            assert result.status == expected and audit.current(root, row, result)
    with review(helper, ROSE, dict(ROSE, brand="TOPPS CHROME")) as audit:
        assert audit.review(root, row).status == "unresolved"
    assert row["player"] == ROSE["player"] and row["price_ungraded"] == "10.00"


def test_old_apostrophe_in_title_only(card):
    root, row, helper, _, responses = card
    title = dict(ROSE, player="1963 MVP'S")
    record = row | title | dict(read_front=title["player"], read_back=title["player"])
    responses.append(reply(title))
    with review(helper, title) as audit:
        for suffix in ("MVPS", "MVP'S"):
            assert audit.review(root, record | dict(card_code="1981-TOPPS-320-" + suffix)).status == "supported"
        for code in ("1981-TOPPS-32'0-MVPS", "1981-TOPPS-320-ROSE"):
            assert audit.review(root, record | dict(card_code=code)).status == "unresolved"


def test_sources_prove_a_witnessed_jpeg_but_never_grant_a_free_pass(card):
    root, row, helper, log, responses = card
    row.update(folder_originals="yes", scan_pairing="named", capture_source="photo")
    prior = []
    for n, (side, color) in enumerate((("front", "yellow"), ("back", "black")), 1):
        name = f"originals/box/box-0001_source_{n}.jpg"
        original = root / name
        original.parent.mkdir(parents=True, exist_ok=True)
        original.write_bytes(jpeg(color))
        prior.append(sha(jpeg(color)))
        row[side + "_original"] = name
        row[side + "_input_sha256"] = prior[-1]
        row[side + "_crop_sha256"] = sha((root / row[side + "_file"]).read_bytes())
    prior = tuple(prior)
    responses.extend([("unreadable", None), reply()])
    with review(helper) as audit:
        result = audit.review(root, row, prior=prior)
        assert result.status == "supported" and result.reason == "exact_prior"
        assert audit.review(root, row).status == "unresolved"
        original.write_bytes(jpeg("purple"))
        assert not audit.current(root, row, result, prior=prior)
        assert not audit.review(root, row, prior=prior).binding
    assert log[-1] == prior and len(log) == 3


def test_repeated_or_broken_media_never_reaches_the_helper(card):
    root, row, helper, log, _ = card
    front, back = (root / row[s + "_file"] for s in ("front", "back"))
    with review(helper) as audit:
        for change in [dict(read_media_sha256="old"), dict(front_crop_sha256="stale"), dict(back_file=""),
                       dict(front_file="../private.jpg"), dict(back_file=row["front_file"])]:
            result = audit.review(root, row | change)
            assert result.status == "unresolved" and not result.binding
        back.write_bytes(front.read_bytes())
        repeated = audit.review(root, row)
        assert repeated.status == "disputed" and repeated.reason == "repeated_pair"
        back.write_bytes(b"bad jpeg")
        assert not audit.review(root, row).binding
        back.unlink()
        back.symlink_to(front)
        assert not audit.review(root, row).binding
    assert not log


@pytest.mark.parametrize("change", ["history", "current", "record"])
def test_mid_read_change_can_never_issue_a_current_finding(card, change):
    root, row, helper, _, responses = card
    journal = root / "originals/box/front.jpg"
    journal.parent.mkdir(parents=True)
    journal.write_bytes(jpeg("green"))
    reader_images.bind(root, row)

    def changed():
        if change == "record":
            row["player"] = "SOMEONE ELSE"
        else:
            path = journal if change == "history" else root / row["front_file"]
            path.write_bytes(jpeg("white"))
        return reply()

    responses.append(changed)
    with review(helper) as audit:
        finding = audit.review(root, row)
        assert finding.status == "unresolved" and not finding.binding
        assert not audit.current(root, row, finding)


def test_invalid_pipe_and_cancellation_do_not_edit_the_record(card):
    root, row, helper, _, responses = card
    before = row.copy()
    for error in [("error", None), ("identify", {}), ("review", None)]:
        responses.append(error)
        with review(helper) as audit, pytest.raises(ApiError):
            audit.review(root, row)
    job = Job("Review", False)
    with reader_audit.session(helper, guide(ROSE), job) as audit:
        job.stop.set()
        with pytest.raises(reader_pipe.Stopped):
            audit.review(root, row)
    assert row == before


def test_recheck_rejects_an_earlier_file_changed_while_checking_the_other_face(card, monkeypatch):
    root, row, helper, _, _ = card
    first = root / row["front_file"]
    second = root / row["back_file"]
    with review(helper) as audit:
        result = audit.review(root, row)
        original = reader_audit.scanner_evidence._digest_at

        def changed(path, stamp):
            if path == second:
                first.write_bytes(jpeg("orange"))
            return original(path, stamp)

        monkeypatch.setattr(reader_audit.scanner_evidence, "_digest_at", changed)
        assert not audit.current(root, row, result)


def test_an_apostrophe_must_actually_belong_to_the_title(card):
    root, row, helper, _, _ = card
    with review(helper) as audit:
        assert audit.review(root, row | dict(card_code="1981-TOPPS-320-R'OSE")).status == "unresolved"


def test_inconclusive_or_conflicting_witness_does_not_release_a_positive_current_read(card):
    root, row, helper, _, responses = card
    journal = root / "originals/box/front.jpg"
    journal.parent.mkdir(parents=True)
    journal.write_bytes(jpeg("green"))
    prior = (sha(jpeg("green")), sha(jpeg("blue")))
    for historical in [("unreadable", None), reply(OTHER)]:
        responses.extend([reply(), historical])
        with review(helper, ROSE, OTHER) as audit:
            assert audit.review(root, row, prior=prior).status == "unresolved"


def test_changed_reader_aborts_the_job(card):
    root, row, helper, _, responses = card

    def replace_reader():
        helper.write_bytes(b"different reader")
        return reply()

    responses.append(replace_reader)
    with review(helper) as audit, pytest.raises(ApiError, match="reader changed"):
        audit.review(root, row)
