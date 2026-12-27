"""The collectors of graded scans for training: a site that refuses is left alone, and costs no card for good.

The answers of the sites are made up here, and nothing waits: the collectors do not reach the network."""

import argparse
import io
import json
import sys
import threading
import urllib.error
import urllib.parse
from email.message import Message
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

requests = pytest.importorskip("requests")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collect_auction_archives as auctions  # noqa: E402
import collect_fanatics_psa_scans as fanatics  # noqa: E402


def jpeg(width, height):
    file = io.BytesIO()
    Image.new("RGB", (width, height), "#446688").save(file, "JPEG")
    return file.getvalue()


def reply(status, body="", kind="text/html", **headers):
    answer = requests.Response()
    answer.status_code, answer.encoding = status, "utf-8"
    answer.raw = io.BytesIO(body.encode() if isinstance(body, str) else body)
    answer.headers.update({"Content-Type": kind, **headers})
    return answer


BOT_CHECK = "<html><head><title>Just a moment...</title></head></html>"
LOTS = [f"/archives/2026/Spring/{n}/1952-topps-{n}-player-{n}-psa-poor-1" for n in range(1, 9)]


@pytest.fixture
def auction(tmp_path, monkeypatch, capsys):
    """One run of the collector on an auction house with eight lots. ``trouble`` answers what it wants to instead."""
    waits = []
    monkeypatch.setattr(auctions, "time", SimpleNamespace(sleep=waits.append, monotonic=lambda: 0, time=lambda: 0))

    def run(trouble=lambda kind, number: None, workers=4):
        asked = []

        def get(session, url, **_):
            path = urllib.parse.urlsplit(url).path
            if path == "/archives":
                first = "soldYear=2026" in url and "POOR" in url and "page=1" in url
                return reply(200, "".join(f'<a href="{lot}">lot</a>' for lot in LOTS) if first else "no lots")
            number = path.split("/")[-1].split("_")[0] if path.endswith(".jpg") else path.split("/")[4]
            kind = "lot" if path in LOTS else "front" if path.endswith("_a.jpg") else "back"
            asked.append(kind)
            answer = trouble(kind, int(number))
            if answer is not None:   # (an answer that is an error counts as false)
                return answer
            if kind != "lot":
                return reply(200, jpeg(600, 840), "image/jpeg")
            page = "https://rea-image-archive.nyc3.cdn.digitaloceanspaces.com"
            return reply(200, f"<title>1952 Topps #{number} Player PSA POOR 1 | REA Archive</title>"
                              f'<img src="{page}/{number}_a.jpg"><img src="{page}/{number}_b.jpg">')

        monkeypatch.setattr(auctions.requests.Session, "get", get)
        monkeypatch.setattr(sys, "argv", ["", "--source", "rea", "--out-dir", str(tmp_path), "--min-free-gb", "0",
                                          "--img-workers", str(workers)])
        stopped = False
        try:
            auctions.AuctionCollector(auctions.parse_args()).run()
        except RuntimeError as error:
            stopped = "refused 5 requests in a row" in str(error)
        manifest = tmp_path / "manifest.jsonl"
        cards = [json.loads(line) for line in manifest.read_text().splitlines()] if manifest.exists() else []
        return SimpleNamespace(cards=len({card["id"] for card in cards}), backs=sum(card["has_back"] for card in cards),
                               asked=asked, stopped=stopped, waits=waits, said=capsys.readouterr().out)
    return run


@pytest.mark.parametrize(("where", "answer"), [
    ("front", reply(403)),
    ("front", reply(429, **{"Retry-After": "600"})),
    ("front", reply(200, BOT_CHECK)),
    ("lot", reply(200, BOT_CHECK)),
    ("lot", reply(403)),
], ids=["images 403", "images 429", "images bot check", "lots bot check", "lots 403"])
def test_a_site_that_refuses_ends_the_run_and_the_next_one_has_every_lot(auction, where, answer):
    first = auction(lambda kind, number: answer if kind == where else None)
    assert first.stopped and first.cards == 0
    assert first.asked.count(where) <= 8   # the fifth, and what the other three had asked for by then
    assert (600 in first.waits) == ("Retry-After" in answer.headers)
    second = auction()
    assert (second.cards, second.backs, second.stopped) == (8, 8, False)
    assert "] COMPLETE" in second.said


@pytest.mark.parametrize("where", ["lot", "front", "back"])
def test_a_lot_without_an_answer_is_asked_for_again_and_one_that_is_gone_is_not(auction, where):
    def trouble(kind, number):
        return reply({6: 404, 7: 503, 8: 503}[number]) if kind == where and number >= 6 else None

    first = auction(trouble, workers=1)
    assert first.asked.count(where) == 6 + 2 * (4 if where == "lot" else 3)   # attempts
    assert "UNFINISHED" in first.said and "COMPLETE" not in first.said   # which the monitor looks for
    assert first.cards == (6 if where == "back" else 5)   # the one whose back is gone has a front to keep
    second = auction(trouble=lambda kind, number: pytest.fail("asked again") if number not in (7, 8) else None)
    assert second.cards == first.cards + 2
    assert second.asked.count("lot") == 2


def test_images_that_are_gone_do_not_stop_the_collector_when_their_store_says_403(auction):
    def gone(kind, number):   # six of the eight fronts in a row, and a back
        return reply(403) if (kind, number) == ("back", 8) or kind == "front" and 2 <= number <= 7 else None

    first = auction(gone, workers=1)
    assert (first.cards, first.backs, first.stopped) == (2, 1, False)
    assert "] COMPLETE" in first.said
    assert len(first.asked) == 8 + 3 + 7 * 3   # an image that is gone: asked twice, and once one that was had
    assert auction(lambda *_: pytest.fail("asked again")).cards == 2


def test_images_that_are_gone_are_told_from_a_block_also_when_they_are_asked_for_at_once(auction):
    auction(lambda kind, number: reply(503) if kind == "front" and number > 1 else None)
    all_seven, asked_before = threading.Barrier(7, timeout=20), set()

    def gone(kind, number):
        if kind == "front" and number > 1:
            if number not in asked_before:
                asked_before.add(number)
                all_seven.wait()
            return reply(403)

    second = auction(gone, workers=8)
    assert (second.cards, second.stopped) == (1, False) and "] COMPLETE" in second.said


def test_what_was_had_before_a_site_refused_is_kept(auction):
    refuses = []

    def trouble(kind, number):   # from the fourth front on, also for those that it gave before
        if kind == "front" and number == 4:
            refuses.append(True)
        return reply(403) if refuses and kind != "lot" else None

    first = auction(trouble, workers=1)
    assert (first.cards, first.backs, first.stopped) == (3, 3, True)
    assert first.asked.count("front") + first.asked.count("back") <= 6 + 6
    second = auction(lambda kind, number: pytest.fail("asked again") if number < 4 and kind == "lot" else None)
    assert (second.cards, second.backs, second.stopped) == (8, 8, False)


@pytest.fixture
def sales(tmp_path, monkeypatch, capsys):
    """One run of the collector on a sales history with six cards of 1952. ``trouble`` is asked for each page too: it
    can say how many sales there are, or give another status."""
    waits = []

    class NoWait(threading.Event):
        def wait(self, timeout=None):
            waits.append(timeout)
            return self.is_set()

    def sale(n):
        return {"id": f"sale-{n}", "gradingService": "PSA", "grade": 1, "title": f"1952 Topps #{n} PSA 1",
                "serial": f"{12345670 + n}", "year": 1952, "mediumImage1": "https://images.test/m.jpg"}

    def run(trouble=lambda kind, number: None, cards=6, workers=2):
        asked = []

        def urlopen(request, timeout):
            url, told = urllib.parse.urlsplit(request.full_url), Message()
            told["Retry-After"] = "600"
            if url.path.endswith("/sales"):
                query = urllib.parse.parse_qs(url.query)
                years, page = (int(query["yearMin"][0]), int(query["yearMax"][0])), int(query["page"][0])
                asked.append((years, page))
                total = trouble(years, page)
                if total in (400, 403, 404, 429, 503):
                    raise urllib.error.HTTPError(request.full_url, total, "", told, None)
                found = [sale(n) for n in range(1, cards + 1)] if years[0] <= 1952 <= years[1] else []
                return io.BytesIO(json.dumps({"_embedded": {"SalesRecords": found[50 * page:50 * page + 50]},
                                              "page": {"totalElements": total or len(found)}}).encode())
            number = int(url.path.split("/")[-1].removeprefix("sale-"))
            kind = "item" if "/item/" in url.path else url.path.split("/")[1]
            asked.append((kind, number))
            answer = trouble(kind, number)
            if isinstance(answer, int):
                raise urllib.error.HTTPError(request.full_url, answer, "", told, None)
            if kind == "item":
                answer = json.dumps({"largeImage1": f"https://images.test/front/{number}",
                                     "largeImage2": f"https://images.test/back/{number}"}).encode()
            return io.BytesIO(answer or jpeg(1500, 2100))

        monkeypatch.setattr(fanatics, "STOP", NoWait())
        monkeypatch.setattr(fanatics.urllib.request, "urlopen", urlopen)
        fanatics.Collector(argparse.Namespace(
            out=str(tmp_path), cap=0, grades=["1"], interval=0, min_interval=0, workers=workers, min_long_side=1500,
            keep_free_gb=0, limit=0)).run()
        cards_had = [json.loads(line) for line in (tmp_path / "manifest.jsonl").read_text().splitlines()]
        return SimpleNamespace(cards=len(cards_had), backs=sum(bool(card["back"]) for card in cards_had), asked=asked,
                               waits=waits, said=capsys.readouterr().out)
    return run


@pytest.mark.parametrize(("where", "answer"), [
    ("front", 503), ("back", 503), ("front", 403), ("back", 429), ("front", BOT_CHECK.encode()), ("item", 503),
])
def test_a_card_whose_images_were_not_answered_is_fetched_by_the_next_run(sales, where, answer):
    first = sales(lambda kind, number: answer if kind == where else None)
    assert first.cards == 0 and "run again to carry on" in first.said
    assert ("refused five cards in a row" in first.said) == (answer not in (503,))
    assert (600 in first.waits) == (where != "item" and answer in (429, 503))   # (as the host had asked)
    second = sales()
    assert (second.cards, second.backs) == (6, 6)
    assert "every query was walked to its end" in second.said


def test_cards_that_are_refused_now_and_then_do_not_end_the_run(sales):
    first = sales(lambda kind, number: 429 if kind == "front" and number % 4 else None, cards=12, workers=1)
    assert first.cards == 3 and "refused five cards in a row" not in first.said
    assert sales(cards=12).cards == 12


def test_only_what_is_final_is_never_asked_for_again(sales, tmp_path):
    whys = ["front HTTP 503", "item not answered", "front not a JPEG (b'<html><h', 900 bytes)",
            "front not a JPEG (b'GIF89a..', 900 bytes)", "front too small (400x560)"]   # as an earlier version noted
    (tmp_path / "failed.jsonl").write_text("".join(
        json.dumps({"id": f"sale-{n}", "key": f"1234567{n}", "why": why}) + "\n" for n, why in enumerate(whys, 1)))
    gone = {("front", 1): 404, ("back", 2): 404, ("item", 3): 404}
    first = sales(lambda kind, number: gone.get((kind, number)))
    assert (first.cards, first.backs) == (2, 1)   # 2 without a back, and 6
    assert "every query was walked to its end" in first.said
    assert not {4, 5} & {number for kind, number in first.asked if kind in ("item", "front", "back")}
    assert sales(lambda *_: pytest.fail("asked again")).cards == 2


def test_images_that_are_gone_do_not_stop_the_sales_either(sales, tmp_path):
    def gone(kind, number):
        return 403 if (kind, number) == ("back", 1) or kind == "front" and number >= 2 else None

    first = sales(gone, workers=1)
    assert (first.cards, first.backs) == (1, 0)
    assert "every query was walked to its end" in first.said
    assert len((tmp_path / "failed.jsonl").read_text().splitlines()) == 5
    assert sales(lambda *_: pytest.fail("asked again")).cards == 1


@pytest.mark.parametrize("known", [403, BOT_CHECK.encode()])
def test_a_block_says_nothing_about_an_image(sales, known):
    sales(lambda kind, number: 503 if kind == "front" and number > 1 else None, workers=1)
    blocked = sales(lambda kind, number: None if kind == "item" else known if number == 1 else 403, workers=1)
    assert blocked.cards == 1 and "refused five cards in a row" in blocked.said
    assert [kind for kind, _ in blocked.asked].count("front") == 6   # the five, and once the one that was had
    assert sales().cards == 6


@pytest.mark.parametrize(("status", "page", "had"), [(503, 1, 50), (400, 0, 0)])
def test_a_page_of_sales_that_is_not_answered_is_asked_for_again(sales, status, page, had):
    first = sales(lambda kind, number: status if (kind, number) == ((1950, 1959), page) else None, cards=120)
    assert first.cards == had and "run again to carry on" in first.said
    assert sales(cards=120).cards == 120


def test_there_need_not_be_a_page_after_the_last_one(sales):
    first = sales(lambda kind, page: {0: 7, 1: 404}[page] if kind == (1950, 1959) else None)   # 7 sales, 6 given
    assert first.cards == 6 and "every query was walked to its end" in first.said


def test_a_page_that_an_earlier_version_took_for_the_last_one_is_asked_for_again(sales, tmp_path):
    sales(cards=120)
    state = json.loads((tmp_path / "state.json").read_text())
    del state["whole"]
    for name in ("records.jsonl", "manifest.jsonl"):
        lines = (tmp_path / name).read_text().splitlines(keepends=True)
        (tmp_path / name).write_text("".join(lines[:50]))
    (tmp_path / "state.json").write_text(json.dumps(state))
    repaired = sales(cards=120)
    assert repaired.cards == 120 and "every query was walked to its end" in repaired.said
    assert {kind for kind, page in repaired.asked if isinstance(kind, tuple)} == {(1950, 1959)}
    assert sales(lambda *_: pytest.fail("asked again"), cards=120).cards == 120


def test_a_query_that_was_cut_is_done_when_all_of_its_parts_are(sales):
    def trouble(kind, page, unanswered=((1952, 1952),)):
        return 503 if kind in unanswered else 1001 if kind == (1950, 1959) else None

    first = sales(trouble)
    assert first.cards == 0 and "run again to carry on" in first.said
    second = sales(lambda kind, page: trouble(kind, page, ()))
    assert second.cards == 6 and "every query was walked to its end" in second.said
    assert ((1953, 1953), 0) in first.asked and ((1953, 1953), 0) not in second.asked


def test_a_stretch_with_too_many_sales_is_cut_until_every_year_was_asked_for(sales):
    def trouble(kind, page):
        return 1001 if isinstance(kind, tuple) and kind[0] != kind[1] >= 1860 else None

    first = sales(trouble)
    years = {kind[0] for kind, _ in first.asked if isinstance(kind, tuple) and kind[0] == kind[1]}
    assert years == {*range(1860, 2031)}
    assert first.cards == 6 and "every query was walked to its end" in first.said
    assert sales(lambda *_: pytest.fail("asked again")).cards == 6


@pytest.mark.parametrize("status", [403, 429])
def test_the_sales_history_is_left_alone_when_it_refuses(sales, status):
    first = sales(lambda kind, number: status)
    assert len(first.asked) == 5 and first.waits.count(600) == 4
    assert "refused five requests in a row" in first.said and "run again to carry on" in first.said
    assert sales().cards == 6


def test_a_refusal_now_and_then_does_not_end_the_run(sales):
    refused = []

    def trouble(kind, page):
        if isinstance(kind, tuple) and kind not in refused:
            refused.append(kind)
            return 429

    first = sales(trouble)
    assert len(refused) > 5 and first.cards == 6 and "every query was walked to its end" in first.said
