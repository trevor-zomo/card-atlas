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


def test_broad_search_keeps_late_evidence_and_matches_exhaustive_ranking(monkeypatch):
    cards = [(str(n), f"PLAYER {n}") for n in reversed(range(1, 121))]
    cards += [("999", "PLAYER"), ("998", "FIRST PLAYER | OTHER PLAYER"), ("9A", "NINE PLAYER")]
    index = search.Index(guide(("1980", "TOPPS", cards), ("1981", "TOPPS", cards),
                               ("1981", "TOPPS MINI", cards)))
    hint = {"year": "1981", "brand": "TOPPS"}
    row = {"read_front": "PLAYER 88", "read_back": "OTHER PLAYER", "read_number": "87",
           "player": "PLAYER 86", "card_number": "85"}
    record = {"suggestions": [hint | {"card_number": "84", "player": "PLAYER 84"}]}
    queries = ["player", "9", "1981 player", "topps", "player 9", "0"]

    def results():
        return [search.candidates(index, row, record, hint, size, term)
                for term in queries for size in ("", "mini", "standard")]

    ranked = results()
    assert ranked[0][0]["card_number"] == "999"  # exact name
    assert ranked[3][0]["card_number"] == "9"    # exact number
    assert "84" in {card["card_number"] for card in ranked[0]}
    # Disable pruning without changing scoring, including the set and size bonuses.
    unbounded = index.search
    monkeypatch.setattr(index, "search", lambda query, normalized, **kw: unbounded(query, normalized))
    assert ranked == results()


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


def test_matching_faces_restrict_automatic_suggestions_but_leave_manual_search_open():
    index = search.Index(guide(
        ("1976", "TOPPS FOOTBALL", [("130", "JOHN DUTTON"), ("83", "JOHN DUTTON")]),
        ("1976", "TOPPS", [("130", "ANOTHER DUTTON")]),
    ))
    row = dict(read_front="John Dutton", read_back="JOHN DUTTON", player="John Dutton",
               read_number="#130", card_number="130")
    matches = find(index, "", **row)
    assert [(card["brand"], card["card_number"]) for card in matches] == [("TOPPS FOOTBALL", "130")]
    assert matches[0]["reasons"] == ["Name on front", "Name on back", "Number on back"]
    assert [card["player"] for card in find(index, "#130", **row)] == ["JOHN DUTTON", "ANOTHER DUTTON"]
    assert find(index, "#83", **row)[0]["card_number"] == "83"


def test_matching_faces_are_offered_the_players_own_card_when_a_digit_of_its_number_was_misread():
    name = "TED SIMMONS"
    index = search.Index(guide(
        ("1971", "TOPPS", [("117", name), ("177", "HAL MCRAE"), ("600", name)]),
        ("1971", "TOPPS FOOTBALL", [("178", name)]), ("1972", "TOPPS", [("154", name), ("179", name)]),
        ("1975", "TOPPS", [("75", name)]), ("1975", "TOPPS MINI", [("75", name)]),
    ))

    def offered(year, maker, number, size=""):
        row = {"year": year, "brand": maker, "card_number": number, "player": name,
               "read_front": name, "read_back": name, "read_number": number}
        return search.candidates(index, row, {}, {}, size, "")

    for maker in ("TOPPS", "T.C.G. PRTD. IN U.S.A."):
        (card,) = offered("1971", maker, "177")
        assert (card["year"], card["brand"], card["card_number"]) == ("1971", "TOPPS", "117")
        assert card["reasons"][:3] == ["Name on front", "Name on back", "Year matches"]
    # a mini prints what the standard card does: its size tells which of the two comes first
    assert [card["brand"] for card in offered("1975", "TOPPS", "15", "mini")] == ["TOPPS MINI", "TOPPS"]


def test_checklist_series_ignores_stale_suggestions_and_the_saved_athlete():
    index = search.Index(guide(("1971", "TOPPS", [("1", "FIRST ATHLETE"), ("2", "CHECKLIST SERIES TWO"),
                                                ("3", "CHECKLIST SERIES THREE")])))
    listed = {"year": "1971", "brand": "TOPPS", "card_number": "2", "player": "CHECKLIST SERIES TWO"}
    record = {"reading": {"player": "CHECKLIST", "read_number": "3"},
              "suggestions": [listed | {"year": "1970"}, listed]}
    matches = search.candidates(index, {"player": "FIRST ATHLETE"}, record, {}, "", "")
    assert [card["player"] for card in matches] == ["CHECKLIST SERIES TWO"]
    assert matches[0]["reasons"] == ["Checklist series"]


def test_a_shared_offline_amount_cannot_be_assigned_to_an_individual_alias():
    index = search.Index(guide(("1981", "TOPPS", [("20", "ALEX SMITH | LEE PARKER"), ("21", "JIM FINCH")])))
    assert [(r["player"], r["ungraded"]) for r in find(index, "#20")] == [("ALEX SMITH", ""), ("LEE PARKER", "")]
    assert find(index, "#21")[0]["ungraded"] == "3.25"
