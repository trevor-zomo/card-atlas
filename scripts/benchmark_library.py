"""Measure the backend on a disposable library via pretend_server.py --benchmark."""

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
    if not version or version != state["guide_version"]:
        raise RuntimeError("The guide did not load consistently. Check the source files.")
    times = {"first_state": first_ms, "repeat_state": _median_ms(api.state, repeats)}
    # A pair conflict can already have loaded the index in the first state.
    index = checklist_search.index(payload)
    for query in ("#130", "Topps", "a"):
        times[f"search {query}"] = _median_ms(
            lambda term=query: checklist_search.candidates(index, {}, {}, {}, "", term), repeats)
    return {"cards": len(state["cards"]), "guide_version": version, "guide_bytes": len(payload),
            "checklist_rows": state["price_db"]["checklist_rows"], "price_rows": state["price_db"]["guide_rows"],
            "repeats": repeats, "milliseconds": times}
