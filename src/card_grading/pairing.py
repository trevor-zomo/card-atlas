"""Explain mismatched backs using independent readings in the same original scan order."""

from __future__ import annotations

from collections import Counter

from card_grading import capture, checklist_search, identify, identity_drafts, identity_review, prices
from card_grading.app_settings import ApiError

# Bound the amount of image data held by a reversible repair. Never truncate a longer chain.
MAX_GROUP = 12


def _faces(app, row, records, index):
    record = identity_drafts.current(app.library, row, records)
    reading = identity_review._reading(row, record)
    front, back = (checklist_search.name_key(reading.get("read_" + side) or "") for side in ("front", "back"))
    year, brand, _ = prices._key(reading)
    number = str(reading.get("read_number") or "").strip().lstrip("#").lower()
    keys = [key for key in index.by_name.get(front, ()) if key[:2] == (year, brand)]
    expected = keys[0] if len(keys) == 1 and keys[0][2] else None
    # A collector-confirmed identity or a plausible existing pair is never a donor.
    names_agree = front and front == back
    number_agrees = expected and number == expected[2]
    fits = (names_agree and (not expected or not number or number_agrees)) or (number_agrees and not back)
    locked = (not front or not expected or not row.get("front_file") or fits
              or row.get("read_by") == identify.BY_HAND or row.get("price_product") == prices.BY_HAND
              or record.get("confirmed"))
    return {"front": front, "back": back, "number": number, "expected": expected,
            "listed": index.get(expected), "set": (year, brand), "locked": bool(locked)}


def _match(front, source):
    if not front["expected"] or front["set"] != source["set"]:
        return False
    # The printed number and the checklist must both agree. A different name vetoes the match.
    return (source["number"] == front["expected"][2]
            and (not source["back"] or source["back"] == front["front"]))


def _advice(title, reason):
    return {"title": title, "reason": reason, "moves": [], "missing_id": "", "displaced_id": "", "key": ""}


def suggest(app, load, cid, records, places, protected_ids):
    """Find a unique cycle or contiguous one-page offset. A one-sided match never warrants a swap."""
    if not load:
        return None
    try:
        index = checklist_search.index(app.guide()[0])
    except (ApiError, OSError):
        return _advice("Compare the physical card", "A local checklist is needed to suggest a repair.")
    rows = {r["card_id"]: r for r in load}
    faces = {key: _faces(app, row, records, index) for key, row in rows.items()}
    for key in protected_ids:
        faces[key]["locked"] = True
    focus = faces[cid]
    if focus["locked"]:
        if focus["front"] and focus["front"] == focus["back"]:
            return _advice("Check the printed number", "Both names agree. Verify the number before moving a scan.")
        return _advice("Compare the physical card", "The saved text does not establish a unique exchange. "
                       "Check the title or team and the number, or retake the unclear side.")
    expected = focus["expected"][2].upper()
    eligible = {key: f for key, f in faces.items() if not f["locked"]}
    edges, claims = {}, Counter()
    for key, front in eligible.items():
        choices = [peer for peer, source in eligible.items() if peer != key and rows[peer].get("back_file")
                   and _match(front, source)]
        claims.update(choices)
        if len(choices) == 1:
            edges[key] = choices[0]
    # Two fronts claiming the same back cannot be disambiguated by scan order alone.
    edges = {k: v for k, v in edges.items() if claims[v] == 1}
    reverse = {v: k for k, v in edges.items()}
    chain = [cid]
    while chain[-1] in edges and edges[chain[-1]] not in chain:
        chain.append(edges[chain[-1]])
    cycle = edges.get(chain[-1]) == cid
    while chain[0] in reverse and reverse[chain[0]] not in chain:
        chain.insert(0, reverse[chain[0]])
    offsets = {places[b][0] - places[a][0] for a, b in zip(chain, chain[1:], strict=False)}
    gap = (not cycle and len(chain) >= 3 and offsets in ({1}, {-1})
           and (not rows[chain[0]].get("back_file") or any(
               capture.MISSING_PAGE in (rows[k].get("note") or "") for k in chain)))
    if len(chain) > MAX_GROUP:
        return _advice("Check the feeder order", "Several backs may be shifted. Review this load in small groups "
                       "or rescan the affected section before making changes.")
    if not cycle and not gap:
        if len(chain) >= 3 and offsets in ({1}, {-1}):
            return _advice("Possible missing page", f"{len(chain) - 1} consecutive backs fit the next position. "
                           "The unmatched back may belong to another card. Check the two ends before exchanging scans.")
        protected = [k for k, f in faces.items() if k != cid and f["front"] == focus["back"]
                     and f["number"] == focus["number"] and f["locked"]]
        reason = f"The checklist points to #{expected}. "
        if protected:
            reason += f"The same back reading is already paired at {protected[0]}. "
        return _advice("Check the back in hand", reason + "No complete exchange is supported. "
                       "If the image is wrong, replace the back from this physical card.")
    title = "Exchange two backs" if len(chain) == 2 else f"Realign {len(chain)} backs"
    reason = ("A page may be missing. Retake the unmatched back. Preview the entire shift and check each card."
              if gap else "Each proposed back fits the printed front name and checklist number. "
              "Compare all the physical cards before changing these scans.")
    moves = []
    for target in chain:
        source = edges.get(target, "")
        listed = faces[target]["listed"]
        number = listed["card_number"]
        clue = ("Name and number match" if source and faces[source]["back"] else
                "Printed number matches" if source else "Retake this back")
        moves.append({"target_id": target, "source_id": source, "reason": clue + f" · #{number}",
                      "player": listed["player"], "year": listed["year"], "brand": listed["brand"],
                      "number": number, "ungraded": listed.get("ungraded") or ""})
    return {"title": title, "reason": reason, "moves": moves, "missing_id": chain[-1] if gap else "",
            "displaced_id": chain[0] if gap and rows[chain[0]].get("back_file") else ""}
