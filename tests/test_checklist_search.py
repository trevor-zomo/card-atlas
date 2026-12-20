"""Search must rank the strongest evidence even when a query matches every set."""

import json
from concurrent.futures import ThreadPoolExecutor

from card_grading import checklist_search as search


def guide(*sets):
    return json.dumps({"sets": [
        {"year": year, "brand": brand,
         "cards": [{"number": number, "player": player, "ungraded": "3.25"} for number, player in cards]}
        for year, brand, cards in sets
    ]}).encode()


def find(index, query, **row):
    return search.candidates(index, row, {}, {}, "", query)


def test_number_search_uses_only_its_bucket_and_checks_the_other_terms():
    index = search.Index(guide(
        ("1976", "TOPPS FOOTBALL", [("130", "JOHN DUTTON"), ("130T", "TRAILING LETTER")]),
        ("1976", "TOPPS", [("130", "ANOTHER PLAYER"), ("30", "JOHN DUTTON")]),
        ("1991", "FLEER UPDATE", [("U-9", "ONE PLAYER | SECOND PLAYER")]),
    ))

    class NoFullScan(dict):
        def items(self):
            raise AssertionError("An exact number must not walk the full guide")

    index.by_key = NoFullScan(index.by_key)
    assert [card["brand"] for card in find(index, "1976 #130")] == ["TOPPS", "TOPPS FOOTBALL"]
    assert [card["player"] for card in find(index, "foot #130 dutt")] == ["JOHN DUTTON"]
    assert [card["player"] for card in find(index, "second #u-9")] == ["SECOND PLAYER"]
    assert find(index, "1975 #130") == find(index, "#1") == []


def test_broad_search_ranks_before_truncation_and_only_copies_the_winners(monkeypatch):
    cards = [(str(n), f"PLAYER {n}") for n in range(50, 100)]
    index = search.Index(guide(("1981", "TOPPS", cards)))
    made = []
    original = search._Listing.card

    def materialize(listing):
        made.append(listing.number)
        return original(listing)

    monkeypatch.setattr(search._Listing, "card", materialize)
    matches = find(index, "play", read_front="Player 99", read_number="99", miscut="review")
    assert made == ["99", *[str(n) for n in range(50, 65)]]
    assert matches[0]["reasons"] == ["Name on front", "Number on back"]
    assert matches[-1]["reasons"] == ["Checklist search"]
    assert all(not card["ungraded"] for card in matches)
    assert find(index, "#99")[0]["ungraded"] == "3.25"


def test_search_suggestions_cannot_grow_the_index_or_change_cached_prices():
    data = guide(("1981", "TOPPS BASKETBALL", [("E77", "EAST NAME"), ("W77", "WEST NAME")]))
    with ThreadPoolExecutor(max_workers=4) as pool:
        indices = list(pool.map(search.index, [data] * 8))
    index = indices[0]
    assert all(other is index for other in indices)

    def counts():
        return len(index.by_number), len(index.by_name), len(index.by_last)

    before = counts()
    for n in range(25):
        assert not find(index, "", read_front=f"UNLISTED PLAYER{n}", read_number=str(n))
    assert counts() == before
    assert find(index, "!!!") == []
    find(index, "#E77")[0]["ungraded"] = "99"
    assert find(index, "#E77")[0]["ungraded"] == "3.25"
    changed = search.index(data.replace(b"3.25", b"4.00"))
    assert find(changed, "#E77")[0]["ungraded"] == "4.00"
