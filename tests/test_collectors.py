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

    def run(trouble=lambda kind, number: None):
        asked = []

        def get(session, url, timeout):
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
        monkeypatch.setattr(sys, "argv", ["", "--source", "rea", "--out-dir", str(tmp_path), "--min-free-gb", "0"])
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
        return reply({1: 404, 2: 503, 3: 503}[number]) if kind == where and number <= 3 else None

    first = auction(trouble)
    assert "UNFINISHED" in first.said and "COMPLETE" not in first.said   # which the monitor looks for
    assert first.cards == (6 if where == "back" else 5)   # the one whose back is gone has a front to keep
    second = auction(trouble=lambda kind, number: pytest.fail("asked again") if number not in (2, 3) else None)
    assert second.cards == first.cards + 2
    assert second.asked.count("lot") == 2


@pytest.fixture
def sales(tmp_path, monkeypatch, capsys):
    """One run of the collector on a sales history with six cards."""
    class NoWait(threading.Event):
        def wait(self, timeout=None):
            return self.is_set()

    rows = [{"id": f"sale-{n}", "gradingService": "PSA", "grade": 1, "title": f"1952 Topps #{n} PSA 1",
             "serial": f"1234567{n}", "year": 1952, "mediumImage1": "https://images.test/m.jpg"} for n in range(1, 7)]

    def run(trouble=lambda kind, number: None):
        asked = []

        def urlopen(request, timeout):
            url = urllib.parse.urlsplit(request.full_url)
            if url.path.endswith("/sales"):
                query = urllib.parse.parse_qs(url.query)
                found = rows if query["yearMin"] == ["1950"] and query["page"] == ["0"] else []
                return io.BytesIO(json.dumps({"_embedded": {"SalesRecords": found},
                                              "page": {"totalElements": len(found)}}).encode())
            number = int(url.path[-1])
            kind = "item" if "/item/" in url.path else url.path.split("/")[1]
            asked.append((kind, number))
            answer = trouble(kind, number)
            if isinstance(answer, int):
                raise urllib.error.HTTPError(request.full_url, answer, "", Message(), None)
            if kind == "item":
                answer = json.dumps({"largeImage1": f"https://images.test/front/{number}",
                                     "largeImage2": f"https://images.test/back/{number}"}).encode()
            return io.BytesIO(answer or jpeg(1500, 2100))

        monkeypatch.setattr(fanatics, "STOP", NoWait())
        monkeypatch.setattr(fanatics.urllib.request, "urlopen", urlopen)
        fanatics.Collector(argparse.Namespace(
            out=str(tmp_path), cap=0, grades=["1"], interval=0, min_interval=0, workers=2, min_long_side=1500,
            keep_free_gb=0, limit=0)).run()
        cards = [json.loads(line) for line in (tmp_path / "manifest.jsonl").read_text().splitlines()]
        return SimpleNamespace(cards=len(cards), backs=sum(bool(card["back"]) for card in cards), asked=asked,
                               said=capsys.readouterr().out)
    return run


@pytest.mark.parametrize(("where", "answer"), [
    ("front", 503), ("back", 503), ("front", 403), ("back", 429), ("front", BOT_CHECK.encode()), ("item", 503),
])
def test_a_card_whose_images_were_not_answered_is_fetched_by_the_next_run(sales, where, answer):
    first = sales(lambda kind, number: answer if kind == where else None)
    assert first.cards == 0 and "run again to carry on" in first.said
    assert ("refused five cards in a row" in first.said) == (answer not in (503,))
    second = sales()
    assert (second.cards, second.backs) == (6, 6)
    assert "every query was walked to its end" in second.said


def test_only_what_is_final_is_never_asked_for_again(sales, tmp_path):
    whys = ["front HTTP 503", "item not answered", "front not a JPEG (b'<html><h', 900 bytes)",
            "front not a JPEG (b'GIF89a..', 900 bytes)", "front too small (400x560)"]   # as an earlier version noted
    (tmp_path / "failed.jsonl").write_text("".join(
        json.dumps({"id": f"sale-{n}", "key": f"1234567{n}", "why": why}) + "\n" for n, why in enumerate(whys, 1)))
    gone = {("front", 1): 404, ("back", 2): 404, ("item", 3): 404}
    first = sales(lambda kind, number: gone.get((kind, number)))
    assert (first.cards, first.backs) == (2, 1)   # 2 without a back, and 6
    assert "every query was walked to its end" in first.said
    assert not {4, 5} & {number for _, number in first.asked}
    assert sales(lambda *_: pytest.fail("asked again")).cards == 2
