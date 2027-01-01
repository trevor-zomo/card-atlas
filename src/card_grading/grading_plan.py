"""Estimate one possible submission using local quotes, in integer cents."""

from __future__ import annotations

import json
import re
import uuid
from decimal import ROUND_HALF_UP, Decimal

from card_grading import confidence, prices, protection

GROUPS = ("ready", "inspect", "rescan", "price", "raw", "hold", "recorded")
CHECKS = ("corners", "edges", "surface", "scratches", "creases", "gloss")


def inspection_record(raw):
    """Decode an in-hand check without silently choosing between duplicate fields."""
    def unique(items):
        fields = dict(items)
        if len(items) != len(fields):
            raise ValueError("Duplicate inspection field")
        return fields

    try:
        record = json.loads(raw, object_pairs_hook=unique)
        checks = record["checks"]
        sid = record["specimen"]
        if (isinstance(sid, str) and str(uuid.UUID(sid)) == sid
                and re.fullmatch(r"[a-f0-9]{64}", record["signature"])
                and isinstance(record["note"], str) and isinstance(checks, dict)
                and all(k in CHECKS and v in ("ok", "issue") for k, v in checks.items())):
            return record
    except (TypeError, KeyError, ValueError, RecursionError):
        pass
    return None


def cents(value):
    return int((Decimal(str(value)) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def quote(card, field):
    amount = prices._price(card, field)
    return cents(amount) if amount > 0 else None


def _incomplete(review):
    return review["front_corners"] != 4 or review["back_corners"] != 4 or review["dpi"] is None


def _outlook(card, fee, raw):
    review = card["grade_review"]
    if (raw is None or protection.held(card) or review["action"] in ("verify", "measure", "rescan")
            or _incomplete(review) or review.get("ai_paused") or review["conflict"]
            or review["ceiling"] is None or review["level"] == "low" or card.get("needs_look")):
        return None
    if own := prices.own_grade(card):
        if own > review["ceiling"]:
            return None
        price = quote(card, prices.GRADED_FIELDS[own]) if own in prices.GRADED_FIELDS else None
    elif (not _incomplete(review) and review["level"] in ("high", "moderate") and review["prediction"]
          and card["ai_ev"] and not card["ai_ev"].get("above_limit") and card["ai_ev"].get("fully_quoted") is True):
        price = cents(card["ai_ev"]["expected_value"])
    else:
        return None
    return price - raw - fee if price is not None else None


def _group(card, issue, check, gain, target, copies):
    review = card["grade_review"]
    advice = card["review_summary"]
    recommendation, reason = advice["recommendation"], advice["reason"]
    if conflict := card.get("grading_conflict"):
        return "hold", conflict
    if status := card.get("grading_status"):
        return "recorded", "Already at PSA." if status == "submitted" else "PSA grade recorded. See returns."
    if protection.held(card):
        return "hold", protection.PAUSED
    if review["action"] == "verify":
        return "hold", review["advice"]
    if issue and issue["kind"] in ("rescan", "missing", "quality"):
        return "rescan", issue["reason"]
    if issue or not card.get("card_code") or not all(card.get(k) for k in ("year", "brand", "card_number", "player")):
        return "hold", issue["reason"] if issue else "Check this identity first."
    if card["triage"] == "pass":
        return "raw", "You marked this copy to keep raw."
    if review["action"] == "rescan" or not card.get("back_file"):
        return "rescan", review["advice"]
    if prices.own_grade(card) and (problem := confidence.owner_issue(card)):
        return "inspect", problem
    if review["action"] == "measure" or _incomplete(review):
        return "inspect", review["advice"]
    if card["needs_look"] or review["conflict"] or review["ceiling"] is None or review["level"] == "low":
        return "inspect", review["warnings"][0] if review["warnings"] else review["limiter"]
    if (own := prices.own_grade(card)) and own > review["ceiling"]:
        return "inspect", f"Your grade of {own} is above the measured limit of {review['ceiling']}."
    if prices.unconfirmed_price(card):
        return "price", prices.CHECK_QUOTE
    if not quote(card, "price_ungraded") or "price" in recommendation.lower():
        return "price", reason
    if recommendation in ("Keep raw", "Below your target"):
        return "raw", reason
    if recommendation != "Consider grading" or gain is None:
        return "inspect", reason
    if gain <= 0 or gain < target:
        return "raw", "The gain over the raw price does not meet your target."
    if copies and copies["leaders"] and card["card_id"] not in copies["leaders"]:
        return "inspect", "Compare the higher measured limit on another copy before paying for grading."
    if check["stale"]:
        return "inspect", "These scans or details changed. Check this physical copy again."
    if problems := [key for key in CHECKS if check["checks"].get(key) == "issue"]:
        return "inspect", "You flagged " + ", ".join(problems) + ". Review the wear before deciding."
    if left := len(CHECKS) - len(check["checks"]):
        return "inspect", f"{left} in-hand checks left. " + reason
    basis = f"At your grade of {own}" if own else "Across the AI estimates"
    return "ready", f"In-hand checks complete. {basis}, the gain over raw is ${gain / 100:,.2f} before postage."


def decision(card, issue, check, copies, fee, target, in_focus):
    raw = quote(card, "price_ungraded")
    gain = None if issue or card.get("grading_status") else _outlook(card, fee, raw)
    group, reason = _group(card, issue, check, gain, target, copies)
    return dict(card_id=card["card_id"], edit_version=card["edit_version"], group=group, reason=reason,
                in_focus=in_focus or group == "ready", raw=raw, gain=gain, inspection=check,
                queued=card["triage"] == "submit", copies=copies)


def scenario(card: dict, grade: int | None, raw: int | None, cost: int) -> dict:
    """Price one outcome in cents, without substituting a nearby grade or the scan limit."""
    limit = card["grade_review"]["ceiling"]
    price = quote(card, prices.GRADED_FIELDS[grade]) if grade in prices.GRADED_FIELDS else None
    net = price - cost if price is not None else None
    gain = net - raw if raw is not None and net is not None else None
    return dict(grade=grade, price=price, net=net, gain=gain,
                above_limit=limit is not None and grade is not None and grade > limit)


def scenarios(card, raw, cost, *, supported):
    """A guide quote may outlive the measurement which supported the grading decision."""
    ladder = [scenario(card, grade, raw, cost) for grade in prices.display_grades(card)]
    for row in ladder:
        if not supported or row["above_limit"]:
            row.update(net=None, gain=None)
    return ladder


def _first_grade(ladder, minimum):
    return next((s["grade"] for s in ladder if not s["above_limit"]
                 and s["gain"] is not None and s["gain"] >= minimum), None)


def _propose(items, cards, fee, target, budget, expenses):
    if budget is None or budget < expenses:
        return []
    # Every slot costs the same fee. Rank by gain, abstain on ties between physical copies.
    ranked = sorted((e for e in items.values() if e["group"] == "ready" and not e["queued"]),
                    key=lambda e: (-e["gain"], e["card_id"]))
    result, seen = [], set()
    for entry in ranked:
        cid, group = entry["card_id"], entry["copies"]
        code = cards[cid]["card_code"]
        if code in seen or (group and (group["leaders"] != [cid] or group["measured"] < len(group["card_ids"]))):
            continue
        if expenses + fee * (len(result) + 1) > budget:
            break
        result.append(cid)
        seen.add(code)
    while result:
        # Spare cents go to the strongest cards first. Lower ranked cards never subsidize a loss.
        share, spare = divmod(expenses, len(result))
        if all(items[c]["gain"] - share - (i < spare) >= max(target, 1) for i, c in enumerate(result)):
            break
        result.pop()
    return result


def estimate(plan, items, cards, fee, target):
    budget = plan["budget"]
    ids = list(plan["members"])
    fees = fee * len(ids)
    extra = plan["shipping"] + plan["insurance"]
    total = fees + (extra if ids else 0)
    changed = [cid for cid, token in plan["members"].items() if cid not in items or items[cid]["version"] != token]
    share, spare = divmod(extra, len(ids) or 1)
    shares = {cid: share + int(i < spare) for i, cid in enumerate(ids)}
    for cid, entry in items.items():
        cost = fee + shares.get(cid, 0)
        # A disappeared scan also removes its ceiling. Never turn a previously
        # excluded quote into proceeds or a new target through that omission.
        supported = (entry["gain"] is not None and entry["group"] in ("ready", "inspect", "raw")
                     and cards[cid].get("submission_eligible") is True)
        ladder = scenarios(cards[cid], entry["raw"], cost, supported=supported)
        entry.update(cost=cost, ladder=ladder, break_even=_first_grade(ladder, 0),
                     target_grade=_first_grade(ladder, target))
    blocked = []
    if ids and budget is None:
        blocked.append("Set a budget before adding cards to the PSA queue.")
    if ids and budget is not None and total > budget:
        blocked.append("Over budget. Remove a card or change the budget.")
    if changed:
        blocked.append("Review changed or missing copies before continuing.")
    known, gain = True, 0
    for cid in ids:
        item = items.get(cid)
        if not item or item["gain"] is None or item["group"] != "ready":
            known = False
        else:
            gain += item["gain"] - shares[cid]
        if not item or cid in changed:
            continue
        if item["queued"]:
            blocked.append(f"{cid} is already in the queue.")
        elif item["group"] != "ready":
            blocked.append(f"{cid} · {item['reason']}")
        elif item["gain"] - shares[cid] < max(1, target):
            blocked.append(f"{cid} misses your gain target after shipping and insurance.")
    return dict(ids=ids, budget=budget, shipping=plan["shipping"], insurance=plan["insurance"], fees=fees,
                total=total, remaining=budget - total if budget is not None else None,
                gain=gain if ids and known and not changed else None, changed=changed,
                blocked=blocked, can_queue=bool(ids) and not blocked,
                proposed=_propose(items, cards, fee, target, budget, extra))
