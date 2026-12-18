"""One priority order and one count for each work list across web and Apple clients."""

from __future__ import annotations

import hashlib
import os
import socket
import sys
from collections import Counter
from pathlib import Path

from card_grading import duplicates


def source(library: Path) -> dict:
    path = library.resolve()
    host = socket.gethostname().removesuffix(".local")
    label = os.getenv("CARD_LIBRARY_LABEL", "").strip() or ("Mac" if sys.platform == "darwin" else "Server")
    # Browser storage and the Apple app already separate origins. A NAS container can get a
    # new hostname on every update, while the mounted library stays in the same place.
    try:
        folder = path.stat().st_ino
    except OSError:
        folder = 0
    return {"key": hashlib.sha256(f"{label}/{path}/{folder}".encode()).hexdigest()[:24],
            "name": path.name, "host": host, "label": label}


def summary(library, rows, identities, rescans, session, repairs) -> dict:
    cards = {r["card_id"]: r for r in rows if duplicates.original(r)}
    pending = {i["card_id"]: i for i in identities["items"]}
    tasks = []

    def task(kind, ids):
        if ids := list(ids):
            tasks.append({"kind": kind, "count": len(ids), "card_id": ids[0]})

    current = (session or {}).get("current")
    if current:
        task("session", [current["card_id"]])
    task("matches", (r["card_id"] for r in rescans if r["kind"] == "match"))
    for status in ("suggested", "review"):
        task(status, (cid for cid, i in pending.items() if i["status"] == status and not i["check_pair"]))
    task("pairs", (i["card_id"] for i in repairs if i["kind"] == "pair" and
                   pending.get(i["card_id"], {}).get("status") != "later"))
    if not current:
        task("urgent", (r["card_id"] for r in rescans if r["kind"] == "capture" and r["priority"] == 0))
    task("waiting", (cid for cid, i in pending.items() if i["status"] == "waiting" and not i["check_pair"]))
    task("repair", (r["card_id"] for r in repairs if r["kind"] != "pair"))
    task("later", (cid for cid, i in pending.items() if i["status"] == "later"))
    if not tasks:
        task("pull", (r["card_id"] for r in rescans if r["kind"] == "capture"))
    totals = Counter(r.get("batch") for r in cards.values() if r.get("batch"))
    missing = Counter(cards[cid].get("batch") for cid in pending if cid in cards)
    recent = sorted(reversed(list(cards)), key=lambda cid: cards[cid].get("scanned_at") or "", reverse=True)
    # A pending match may be outside inventory. Prefer the original's box for a guided session.
    batch = next((cards[t["card_id"]].get("batch") for t in tasks if t["card_id"] in cards),
                 cards[recent[0]].get("batch") if recent else "")
    return {"source": source(library), "tasks": tasks, "recent": recent[:6], "batch": batch or "",
            "boxes": [{"batch": name, "total": total, "identified": total - missing[name]}
                      for name, total in totals.items()]}
