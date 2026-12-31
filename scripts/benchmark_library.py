"""Measure the backend on a disposable library via pretend_server.py --benchmark."""

import json
from statistics import median
from time import perf_counter

from card_grading import checklist_search


def _median_ms(operation, repeats: int) -> float:
    durations = []
    for _ in range(repeats):
        start = perf_counter()
        operation()
        durations.append(perf_counter() - start)
    return round(1000 * median(durations), 3)


def measure_library(api, repeats: int = 7) -> dict:
    """Keep model calls, cloning, HTTP transport and UI rendering outside the measurements."""
    start = perf_counter()
    state = api.state()
    first_ms = round(1000 * (perf_counter() - start), 3)
    payload, version = api.guide()
    guide_ms = round(1000 * (perf_counter() - start), 3)
    initial_guide_ready = bool(state["guide_version"])
    if not initial_guide_ready:
        # A large guide may finish in the background after the first state.
        state = api.state()
    if not version or version != state["guide_version"]:
        raise RuntimeError("The guide did not load consistently. Check the source files.")
    times = {"first_state": first_ms, "guide_ready": guide_ms, "repeat_state": _median_ms(api.state, repeats),
             "repeat_jobs": _median_ms(api.job_progress, repeats)}
    # A pair conflict can already have loaded the index in the first state.
    start = perf_counter()
    index = checklist_search.index(payload)
    times["index"] = round(1000 * (perf_counter() - start), 3)
    for query in ("#130", "Topps", "a"):
        times[f"search {query}"] = _median_ms(
            lambda term=query: checklist_search.candidates(index, {}, {}, {}, "", term), repeats)
    return {"cards": len(state["cards"]), "guide_version": version, "guide_bytes": len(payload),
            "checklist_rows": state["price_db"]["checklist_rows"], "price_rows": state["price_db"]["guide_rows"],
            "initial_guide_ready": initial_guide_ready, "repeats": repeats, "milliseconds": times}


def measure_reopen(api, report: dict) -> None:
    """Time a new app's first guide lookup against the same on-disk library."""
    start = perf_counter()
    payload, version = api.guide()
    elapsed = round(1000 * (perf_counter() - start), 3)
    if version != report["guide_version"] or len(payload) != report["guide_bytes"]:
        raise RuntimeError("The guide changed between app instances.")
    report["milliseconds"]["reopened_guide"] = elapsed


def measure_edit(api, repeats: int = 7) -> dict:
    """Exercise the real save path and verify each delta against a separate full response."""
    from pretend_library import MARKER

    from card_grading import library_state

    marker = api.library / MARKER
    if marker.is_symlink() or marker.read_text().strip() != str(api.library.resolve()):
        raise RuntimeError("The edit benchmark needs a disposable library.")
    changes = library_state.CardChanges()
    initial = api.state(changes=changes, base="v1")
    card = next((row for row in initial["cards"] if row.get("card_id") and row.get("edit_version")
                 and not any(row.get(field) for field in ("note", "duplicate", "same_as", "grading_status",
                                                          "position_conflict", "protection"))), None)
    if not card:
        raise RuntimeError("Use a copy with an unannotated card or try --demo.")
    cid = card["card_id"]
    # The initial edit can add columns across the entire catalogue. Measure steady-state edits separately.
    api.update_card(cid, {"_version": card["edit_version"], "note": "Benchmark warmup"})
    full = api.state(changes=changes, base="v1")
    baseline = {c["card_id"]: c for c in full["cards"]}
    if len(baseline) != len(full["cards"]):
        raise RuntimeError("A unique ID is required for each card.")
    token = full["cards_token"]
    saves, refreshes, sizes = [], [], []
    for i in range(repeats):
        note = f"Benchmark shelf {i}"
        start = perf_counter()
        api.update_card(cid, {"_version": baseline[cid]["edit_version"], "note": note})
        saved = perf_counter()
        updated = api.state(changes=changes, base=token)
        finished = perf_counter()
        delta = updated.get("cards_delta")
        if not delta or delta["base"] != token or [c["card_id"] for c in delta["changed"]] != [cid]:
            raise RuntimeError("Expected exactly one changed card in a multi-card library.")
        baseline[cid] = delta["changed"][0]
        if baseline[cid]["note"] != note or [baseline[key] for key in delta["order"]] != api.state()["cards"]:
            raise RuntimeError("The incremental and complete library do not agree.")
        token = updated["cards_token"]
        saves.append(1000 * (saved - start))
        refreshes.append(1000 * (finished - saved))
        sizes.append(len(json.dumps(updated, separators=(",", ":")).encode()))
    return {"save_ms": round(median(saves), 3), "refresh_ms": round(median(refreshes), 3),
            "full_bytes": len(json.dumps(full, separators=(",", ":")).encode()),
            "delta_bytes": median(sizes), "repeats": repeats}
