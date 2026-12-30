"""Paired differences for the scan and model consistency benchmark."""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean

GRADES = ("ceiling", "prediction")


def _delta(a, b):
    return None if a is None or b is None else round(b - a, 5)


def _axis(value: str | None) -> int | None:
    return int(value.split("/")[0]) if value else None


def difference(card: dict, a: dict, b: dict) -> dict:
    """Movement is signed. A change in availability is a separate outcome, never a zero grade."""
    row = {"card_id": card["card_id"], "group": f"{card['year']} {card['brand']} · {card['dpi']} dpi",
           "reference": a["case"], "case": b["case"], "ai": "prediction" in a}
    for name in (*GRADES, "expected", "wear_mm", "marks", "centering", "condition"):
        row[f"base_{name}"], row[name] = a.get(name), b.get(name)
        row[f"delta_{name}"] = _delta(a.get(name), b.get(name))
    for name in ("left_right", "top_bottom"):
        row[f"delta_{name}"] = _delta(_axis(a[name]), _axis(b[name]))
    for name in ("front_feed", "back_feed", "front_corners", "back_corners", "level", "edge_status"):
        row[f"{name}_changed"] = a[name] != b[name]
    for name in ("front_feed", "back_feed"):
        if a[name] is None and b[name] is None:
            row[f"{name}_changed"] = a.get(name + "_candidates") != b.get(name + "_candidates")
    row["fixed_feed_ceiling"] = b.get("fixed_feed_ceiling")
    row["scan_repeat_error"] = b["case"] == "repeat" and any(
        a[k] != b[k] for k in a if k not in ("case", "prediction", "expected", "probs"))
    row["ai_repeat_error"] = b["case"] == "repeat" and any(
        a.get(k) != b.get(k) for k in ("prediction", "expected", "probs"))
    return row


def pairs(cards: list[dict], cases: dict, readings: dict) -> list[dict]:
    rows = []
    for card in cards:
        for case in cases:
            if case == "original":
                continue
            # The expanded-canvas control helps separate adding backing from rotating the pixels.
            refs = ("original", "padding") if case in ("rotate_left", "rotate_right") else ("original",)
            for ref in refs:
                rows.append(difference(card, readings[card["card_id"], ref], readings[card["card_id"], case]))
    return rows


def _mean_abs(values: list) -> float | None:
    return round(mean(map(abs, values)), 5) if values else None


def _stats(rows: list[dict], name: str) -> dict:
    deltas = [r[f"delta_{name}"] for r in rows if r[f"delta_{name}"] is not None]
    return {"n": len(rows), "paired": len(deltas), "changed": sum(v != 0 for v in deltas),
            "up": sum(v > 0 for v in deltas), "down": sum(v < 0 for v in deltas),
            "large": sum(abs(v) >= 2 for v in deltas), "max_abs": max(map(abs, deltas), default=None),
            "mean_abs": _mean_abs(deltas),
            "lost": sum(r[f"base_{name}"] is not None and r[name] is None for r in rows),
            "gained": sum(r[f"base_{name}"] is None and r[name] is not None for r in rows),
            "neither": sum(r[f"base_{name}"] is None and r[name] is None for r in rows)}


def movement(rows: list[dict], name: str, old: dict) -> dict:
    """Compare each version to its own reference and restrict drift checks to common numeric pairs."""
    result = {"worse": 0, "better": 0, "lost_pairs": 0, "new_pairs": 0, "abs_change": 0, "large_change": 0,
              "lost_values": 0, "recovered_values": 0}
    for r in rows:
        previous = old[r["card_id"], r["reference"], r["case"]]
        before, now = previous[f"delta_{name}"], r[f"delta_{name}"]
        for field in (name, f"base_{name}"):
            result["lost_values"] += previous[field] is not None and r[field] is None
            result["recovered_values"] += previous[field] is None and r[field] is not None
        if before is None or now is None:
            result["lost_pairs"] += before is not None
            result["new_pairs"] += now is not None
            continue
        change = abs(now) - abs(before)
        result["worse"] += change > 0
        result["better"] += change < 0
        result["abs_change"] += change
        result["large_change"] += (abs(now) >= 2) - (abs(before) >= 2)
    result["regression"] = (result["abs_change"] > 0 or result["large_change"] > 0
                            or result["lost_pairs"] > result["new_pairs"]
                            or result["lost_values"] > result["recovered_values"])
    return result


def summarize(rows: list[dict], previous: list[dict] | None = None) -> list[dict]:
    by_case = defaultdict(list)
    old = {(r["card_id"], r["reference"], r["case"]): r for r in previous or []}
    for row in rows:
        for group in ("All", row["group"]):
            by_case[group, row["reference"], row["case"]].append(row)
    summary = []
    for (group, ref, case), batch in by_case.items():
        ai = [r for r in batch if r["ai"]]
        item = {"group": group, "reference": ref, "case": case,
                "ceiling": _stats(batch, "ceiling"), "prediction": _stats(ai, "prediction"),
                "expected_mean_abs": _mean_abs([r["delta_expected"] for r in ai])}
        for name in ("wear_mm", "marks", "left_right", "top_bottom"):
            values = [r[f"delta_{name}"] for r in batch if r[f"delta_{name}"] is not None]
            item[name] = {"paired": len(values), "mean_abs": _mean_abs(values)}
        for key in batch[0]:
            if key.endswith(("_changed", "_error")):
                item[key] = sum(r[key] for r in batch)
        changes = [r for r in batch if r["delta_ceiling"]]
        item["condition_only"] = sum(r["delta_centering"] == 0 and r["delta_condition"] != 0 for r in changes)
        item["centering_only"] = sum(r["delta_condition"] == 0 and r["delta_centering"] != 0 for r in changes)
        if case == "padding":
            common = [r for r in batch if r["delta_ceiling"] is not None and r["fixed_feed_ceiling"] is not None]
            item["feed_control"] = {
                "common": len(common),
                "auto_changes": sum(r["delta_ceiling"] != 0 for r in common),
                "fixed_changes": sum(r["base_ceiling"] != r["fixed_feed_ceiling"] for r in common),
                "fixed_available": sum(r["fixed_feed_ceiling"] is not None for r in batch),
                "auto_available": sum(r["ceiling"] is not None for r in batch),
            }
        if old:
            item["ceiling"]["baseline"] = movement(batch, "ceiling", old)
            if ai:
                item["prediction"]["baseline"] = movement(ai, "prediction", old)
        summary.append(item)
    return summary


def failures(summary: list[dict]) -> list[str]:
    issues = []
    for row in summary:
        if row["group"] != "All":
            continue
        for key in ("scan_repeat_error", "ai_repeat_error"):
            if row[key]:
                issues.append(f"{key} on {row[key]} cards")
        for name in GRADES:
            if row[name].get("baseline", {}).get("regression"):
                issues.append(f"{name} regression for {row['case']} vs {row['reference']}")
    return issues


def write(out: Path, manifest: dict, rows: list[dict], summary: list[dict]) -> None:
    with (out / "comparisons.csv").open("x", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (out / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False), encoding="utf-8")
    # Embed only the fields used by the offline report. Full measurements stay in the JSONL files.
    details = [{k: r[k] for k in ("card_id", "group", "reference", "case", "base_ceiling", "ceiling",
                                  "base_prediction", "prediction", "delta_expected", "delta_wear_mm",
                                  "delta_left_right", "delta_top_bottom", "front_feed_changed", "back_feed_changed",
                                  "front_corners_changed", "back_corners_changed", "level_changed",
                                  "base_condition", "condition", "base_centering", "centering",
                                  "fixed_feed_ceiling", "scan_repeat_error", "ai_repeat_error")} for r in rows]
    names = {c["card_id"]: f"#{c['card_number']} {c['player']}" for c in manifest["cards"]}
    data = {"cases": manifest["cases"], "summary": summary, "names": names, "model": manifest["model"],
            "rows": details, "issues": failures(summary)}
    template = Path(__file__).with_name("consistency_report.html").read_text(encoding="utf-8")
    payload = json.dumps(data, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
    (out / "report.html").write_text(template.replace("__DATA__", payload), encoding="utf-8")
