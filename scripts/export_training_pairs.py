#!/usr/bin/env python3
"""Audit cross-split leakage and export leak-free same-card multi-grade training pairs.

Consumes:
  1. A ``card_ladder_index.py`` output (``ladder_index.json``, ``ladders.jsonl``,
     ``index.jsonl``, or a directory containing one of them).
  2. A training dataset directory containing ``train.jsonl``, ``val.jsonl``, and
     ``test.jsonl`` (e.g. ``all_sports_psa_v3/``).

Produces:
  1. ``leakage_report.json`` — exact cross-split overlap audit across ``train``,
     ``val``, and ``test`` for card ``id``, normalized ``psa_cert``, exact parsed
     ``issue_key`` (year + brand/subset + card_number + subject cluster), and
     ladder-level split overlap.
  2. ``same_card_pairs_train.jsonl`` — leak-free same-card multi-grade training
     pairs ``(low_id, high_id, grade_low, grade_high, grade_delta, issue_key,
     source_low, source_high)`` drawn exclusively from ``train.jsonl`` cards whose
     ``issue_key`` does not appear in ``val.jsonl`` or ``test.jsonl`` (unless
     ``--allow-same-issue-val`` is explicitly set, which still strictly excludes
     any ``test.jsonl`` issue and any ``val``/``test`` card ID or cert).

Pure Python 3.12 standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Allow sibling import of pure-stdlib card_ladder_index.py
_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import card_ladder_index as cli  # noqa: E402

SPLITS: tuple[str, ...] = ("train", "val", "test")
WATERMARKED_SOURCES: frozenset[str] = frozenset({"hs"})
SOURCE_ALIASES: dict[str, str] = {
    "cleansweep": "cs",
    "clean_sweep": "cs",
    "huggins_and_scott": "hs",
    "fanatics": "fc",
    "fanatics_collect": "fc",
    "collector_crypt": "cc",
    "all_sports_psa": "cc",
}


# ---------------------------------------------------------------------------
# Normalization & ID helpers
# ---------------------------------------------------------------------------


def normalize_source(raw: Any) -> str:
    """Normalize source codes across manifests and dataset splits."""
    s = str(raw or "").strip().lower()
    if not s:
        return ""
    return SOURCE_ALIASES.get(s, s)


def make_cid(source: str, raw_id: str) -> str:
    """Mirror ``build_v2_multisource_dataset.make_cid`` for exact ID alignment."""
    src = normalize_source(source)
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(raw_id or "").strip()).strip("._")
    if not safe:
        safe = "card"
    if not src:
        return safe
    prefix = f"{src}_"
    return safe if safe.startswith(prefix) else f"{prefix}{safe}"


def strip_source_prefix(source: str, cid: str) -> str:
    """Return raw ID with leading ``<source>_`` removed when present."""
    src = normalize_source(source)
    val = str(cid or "").strip()
    if src and val.lower().startswith(f"{src}_"):
        return val[len(src) + 1 :]
    return val


def extract_path_keys(front_path: Any) -> set[str]:
    """Extract stable normalized path identifiers (parent card dir and filename stem)."""
    if not front_path or not isinstance(front_path, str):
        return set()
    s = front_path.strip().replace("\\", "/")
    if not s:
        return set()
    p = Path(s)
    keys: set[str] = set()
    name = p.name.lower()
    stem = p.stem.lower()
    parent = p.parent.name.lower() if p.parent.name else ""
    if parent and parent not in {".", "/", "cards", "raw", "images"} and not re.fullmatch(
        r"psa\d+(?:[._]5)?", parent
    ):
        keys.add(f"dir:{parent}")
    if stem and stem not in {"front", "back", "tl", "tr", "bl", "br"}:
        keys.add(f"stem:{stem}")
    if parent and name:
        keys.add(f"rel:{parent}/{name}")
    return keys


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DatasetCard:
    """One card record from ``train.jsonl``, ``val.jsonl``, or ``test.jsonl``."""

    id: str
    source: str
    raw_id: str
    grade: int | float
    psa_cert: str
    cert_key: str
    title: str
    sport: str | None
    front_path: str
    split: str


@dataclass(frozen=True)
class LadderEntry:
    """Normalized ladder loaded from ``card_ladder_index.py`` output."""

    issue_key: str
    year: str
    brand_subset: str
    card_num: str
    subject_tokens: frozenset[str]
    cards: tuple[dict[str, Any], ...]


# ---------------------------------------------------------------------------
# Loading dataset splits & ladder files
# ---------------------------------------------------------------------------


def _extract_front_path_from_row(row: dict[str, Any]) -> str:
    paths = row.get("paths")
    if isinstance(paths, dict) and paths.get("front"):
        return str(paths["front"]).strip()
    front = row.get("front")
    if isinstance(front, dict) and front.get("path"):
        return str(front["path"]).strip()
    if row.get("front_path"):
        return str(row["front_path"]).strip()
    return ""


def load_split_records(
    dataset_dir: Path,
    *,
    include_half: bool = False,
) -> dict[str, list[DatasetCard]]:
    """Load ``train.jsonl``, ``val.jsonl``, and ``test.jsonl`` from ``dataset_dir``."""
    root = dataset_dir.expanduser().resolve()
    train_path = root / "train.jsonl"
    if not train_path.is_file():
        raise FileNotFoundError(f"Missing required train split: {train_path}")

    splits: dict[str, list[DatasetCard]] = {s: [] for s in SPLITS}
    for split in SPLITS:
        path = root / f"{split}.jsonl"
        if not path.is_file():
            continue
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                if not isinstance(row, dict):
                    continue
                cid = str(row.get("id") or row.get("key") or "").strip()
                if not cid:
                    continue
                grade = cli.normalize_grade(row.get("grade"), include_half=include_half)
                if grade is None:
                    continue
                source = normalize_source(row.get("source"))
                if not source:
                    # Infer prefix from id (e.g. cc_..., rea_..., hs_..., fc_..., cs_...)
                    m = re.match(r"^(cc|fc|rea|hs|cs)_", cid, re.I)
                    if m:
                        source = m.group(1).lower()
                raw_id = strip_source_prefix(source, cid)
                cert = cli.normalize_cert(row.get("psa_cert") or row.get("cert_number"))
                cert_key = cli.cert_dedup_key(cert)
                title = cli.clean_title(row.get("item_name") or row.get("title") or "")
                sport = cli.extract_sport_hint(
                    title, explicit_sport=row.get("sport") or row.get("category")
                )
                front_path = _extract_front_path_from_row(row)
                splits[split].append(
                    DatasetCard(
                        id=cid,
                        source=source,
                        raw_id=raw_id,
                        grade=grade,
                        psa_cert=cert,
                        cert_key=cert_key,
                        title=title,
                        sport=sport,
                        front_path=front_path,
                        split=split,
                    )
                )
    return splits


def resolve_ladders_file(ladders_path: Path) -> Path:
    """Resolve a file or directory path to a concrete ladder index file."""
    p = ladders_path.expanduser().resolve()
    if p.is_file():
        return p
    if p.is_dir():
        for name in ("ladder_index.json", "ladders.jsonl", "index.jsonl"):
            cand = p / name
            if cand.is_file():
                return cand
        raise FileNotFoundError(
            f"No ladder_index.json, ladders.jsonl, or index.jsonl found in directory: {p}"
        )
    raise FileNotFoundError(f"Ladders path does not exist: {p}")


def _extract_cards_from_ladder_obj(obj: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract normalized card dicts from a ladder object (`by_grade` or `cards`)."""
    cards: list[dict[str, Any]] = []
    by_grade = obj.get("by_grade")
    if isinstance(by_grade, dict):
        for g_str, items in by_grade.items():
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict):
                    copy = dict(item)
                    if copy.get("grade") is None:
                        copy["grade"] = g_str
                    cards.append(copy)
    elif isinstance(obj.get("cards"), list):
        for item in obj["cards"]:
            if isinstance(item, dict):
                cards.append(dict(item))
    elif isinstance(obj.get("items"), list):
        for item in obj["items"]:
            if isinstance(item, dict):
                cards.append(dict(item))
    return cards


def _build_ladder_entry(obj: dict[str, Any], cards: list[dict[str, Any]]) -> LadderEntry | None:
    issue_key = str(obj.get("card_key") or obj.get("issue_key") or "").strip()
    if not issue_key or not cards:
        return None
    year = str(obj.get("year") or "").strip()
    brand_subset = str(obj.get("brand_subset") or "").strip()
    card_num = str(obj.get("card_num") or "").strip()
    raw_tokens = obj.get("subject_tokens")
    tokens: set[str] = set()
    if isinstance(raw_tokens, list):
        tokens = {str(t).strip().lower() for t in raw_tokens if str(t).strip()}

    # Backfill parsed fields if absent (e.g. from simplified ladders.jsonl / index.jsonl)
    if not year or not brand_subset or not tokens:
        for c in cards:
            title = cli.clean_title(c.get("title") or c.get("item_name") or "")
            parsed = cli.parse_card_identity(title, explicit_sport=c.get("sport"))
            if parsed is not None:
                p_yr, p_brand, p_num, p_toks, _ = parsed
                year = year or p_yr
                brand_subset = brand_subset or p_brand
                if not card_num:
                    card_num = p_num
                tokens.update(p_toks)

    return LadderEntry(
        issue_key=issue_key,
        year=year,
        brand_subset=brand_subset,
        card_num=card_num,
        subject_tokens=frozenset(tokens),
        cards=tuple(cards),
    )


def load_ladders(ladders_path: Path) -> tuple[list[LadderEntry], Path]:
    """Load ladders from ``ladder_index.json``, ``ladders.jsonl``, or ``index.jsonl``."""
    resolved = resolve_ladders_file(ladders_path)
    entries: list[LadderEntry] = []

    if resolved.suffix.lower() == ".json":
        payload = json.loads(resolved.read_text(encoding="utf-8"))
        raw_ladders = payload.get("ladders") if isinstance(payload, dict) else payload
        if not isinstance(raw_ladders, list):
            raise ValueError(f"Unsupported JSON ladder format in {resolved}")
        grouped_flat: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for obj in raw_ladders:
            if not isinstance(obj, dict):
                continue
            cards = _extract_cards_from_ladder_obj(obj)
            if cards:
                entry = _build_ladder_entry(obj, cards)
                if entry is not None:
                    entries.append(entry)
            else:
                k = str(obj.get("card_key") or obj.get("issue_key") or "").strip()
                if k:
                    grouped_flat[k].append(obj)
        for k in sorted(grouped_flat):
            entry = _build_ladder_entry({"card_key": k}, grouped_flat[k])
            if entry is not None:
                entries.append(entry)
        return entries, resolved

    # JSONL format: either one ladder object per line or flat card records grouped by issue_key/card_key
    grouped_flat = defaultdict(list)
    with resolved.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if not isinstance(obj, dict):
                continue
            cards = _extract_cards_from_ladder_obj(obj)
            if cards:
                entry = _build_ladder_entry(obj, cards)
                if entry is not None:
                    entries.append(entry)
            else:
                k = str(obj.get("card_key") or obj.get("issue_key") or "").strip()
                if k:
                    grouped_flat[k].append(obj)

    for k in sorted(grouped_flat):
        entry = _build_ladder_entry({"card_key": k}, grouped_flat[k])
        if entry is not None:
            entries.append(entry)

    return entries, resolved


# ---------------------------------------------------------------------------
# Split indexing & exact card matching
# ---------------------------------------------------------------------------


class SplitIndex:
    """Fast multi-tier lookup from ladder card dicts to dataset split ``DatasetCard``s."""

    def __init__(self, split_records: dict[str, list[DatasetCard]]) -> None:
        self.by_id: dict[str, list[DatasetCard]] = defaultdict(list)
        self.by_norm_cid: dict[str, list[DatasetCard]] = defaultdict(list)
        self.by_source_raw_id: dict[tuple[str, str], list[DatasetCard]] = defaultdict(list)
        self.by_cert_grade: dict[tuple[str, float], list[DatasetCard]] = defaultdict(list)
        self.by_path_key_grade: dict[tuple[str, float], list[DatasetCard]] = defaultdict(list)
        self.by_title_grade: dict[tuple[str, float], list[DatasetCard]] = defaultdict(list)

        for split in SPLITS:
            for card in split_records.get(split, []):
                self.by_id[card.id].append(card)
                if card.source:
                    self.by_norm_cid[make_cid(card.source, card.raw_id)].append(card)
                    self.by_source_raw_id[(card.source, card.raw_id)].append(card)
                g = float(card.grade)
                if card.cert_key:
                    self.by_cert_grade[(card.cert_key, g)].append(card)
                for pkey in extract_path_keys(card.front_path):
                    self.by_path_key_grade[(pkey, g)].append(card)
                if card.title:
                    self.by_title_grade[(card.title.lower(), g)].append(card)

    def match_card(
        self,
        ladder_card: dict[str, Any],
        *,
        include_half: bool = False,
    ) -> tuple[list[DatasetCard], str]:
        """Match one ladder card dict to split ``DatasetCard``(s), returning ``(matches, tier)``."""
        raw_id = str(ladder_card.get("id") or ladder_card.get("key") or "").strip()
        source = normalize_source(ladder_card.get("source"))
        grade = cli.normalize_grade(ladder_card.get("grade"), include_half=include_half)

        # Tier 1: Exact ID match
        if raw_id and raw_id in self.by_id:
            return self.by_id[raw_id], "exact_id"

        # Tier 2: Normalized (source, raw_id) / make_cid(source, raw_id) match
        if raw_id and source:
            cid = make_cid(source, raw_id)
            if cid in self.by_id:
                return self.by_id[cid], "norm_source_id"
            if cid in self.by_norm_cid:
                return self.by_norm_cid[cid], "norm_source_id"
            stripped = strip_source_prefix(source, raw_id)
            if (source, stripped) in self.by_source_raw_id:
                return self.by_source_raw_id[(source, stripped)], "norm_source_id"

        # Tier 3: Exact PSA cert + grade match
        cert_key = cli.cert_dedup_key(
            str(ladder_card.get("psa_cert") or ladder_card.get("cert_number") or "")
        )
        if cert_key and grade is not None:
            hits = self.by_cert_grade.get((cert_key, float(grade)))
            if hits:
                return hits, "psa_cert"

        # Tier 4: Image path directory/stem + grade match
        front_path = _extract_front_path_from_row(ladder_card)
        if front_path and grade is not None:
            for pkey in sorted(extract_path_keys(front_path)):
                hits = self.by_path_key_grade.get((pkey, float(grade)))
                if hits:
                    return hits, "image_path"

        # Tier 5: Unique normalized (title, grade) fallback.
        # Guard against falsely equating two distinct auction lots from the same source
        # (e.g., rea_2025_january_1931 vs rea_2022_october_2793) or across different sources
        # that merely share an identical title and grade.
        title = cli.clean_title(ladder_card.get("title") or ladder_card.get("item_name") or "")
        if title and grade is not None:
            hits = self.by_title_grade.get((title.lower(), float(grade)))
            if hits:
                if source:
                    hits = [h for h in hits if not h.source or h.source == source]
                if len(hits) == 1:
                    hit = hits[0]
                    same_structured_prefix = bool(
                        source
                        and raw_id
                        and raw_id.lower().startswith(f"{source}_")
                        and hit.id.lower().startswith(f"{source}_")
                        and raw_id != hit.id
                    )
                    if not same_structured_prefix:
                        return hits, "title_grade"

        return [], "unmatched"


# ---------------------------------------------------------------------------
# Issue-key assignment across splits & leakage auditing
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ParsedIssueCluster:
    issue_key: str
    year: str
    brand_subset: str
    card_num: str
    tokens: frozenset[str]
    sport: str | None
    cards_by_split: dict[str, list[DatasetCard]]


def assign_split_issue_keys(
    split_records: dict[str, list[DatasetCard]],
) -> tuple[dict[tuple[str, str], str], dict[str, ParsedIssueCluster], dict[str, Any]]:
    """Parse and cluster every record across ``train``/``val``/``test`` into canonical ``issue_key``s."""
    buckets: dict[tuple[str, str, str], list[tuple[cli.CardRecord, set[str]]]] = defaultdict(list)
    rec_to_dcard: dict[tuple[str, str], DatasetCard] = {}
    parsed_counts: Counter[str] = Counter()
    unparsed_counts: Counter[str] = Counter()

    for split in SPLITS:
        for idx, card in enumerate(split_records.get(split, [])):
            parsed = cli.parse_card_identity(card.title, explicit_sport=card.sport)
            if parsed is None:
                unparsed_counts[split] += 1
                continue
            parsed_counts[split] += 1
            year, brand_subset, card_num, tokens, sport_hint = parsed
            # Use split-scoped synthetic source so duplicate IDs across splits never collide here
            synth_source = f"{split}::{card.source or 'unk'}"
            synth_id = f"{card.id}#{idx}"
            crec = cli.CardRecord(
                id=synth_id,
                source=synth_source,
                grade=card.grade,
                title=card.title,
                psa_cert=card.psa_cert,
                front_path=card.front_path,
                back_path=None,
                already_cropped=True,
                front_pixels=0,
                sport_hint=sport_hint,
            )
            rec_to_dcard[(synth_source, synth_id)] = card
            buckets[(year, brand_subset, card_num)].append((crec, tokens))

    card_issue_keys: dict[tuple[str, str], str] = {}
    clusters_by_key: dict[str, ParsedIssueCluster] = {}
    used_keys: set[str] = set()

    for (year, brand_subset, card_num), entries in sorted(buckets.items()):
        unnumbered = card_num == ""
        clusters = cli.cluster_bucket(entries, unnumbered=unnumbered)
        for idx, cl_items in enumerate(clusters):
            if card_num:
                base_key = f"{year} {brand_subset} #{card_num}"
                if len(clusters) == 1 and base_key not in used_keys:
                    issue_key = base_key
                else:
                    others = [c for j, c in enumerate(clusters) if j != idx]
                    tag = cli._choose_subject_tag(cl_items, others)
                    issue_key = f"{base_key} ({tag})"
            else:
                others = [c for j, c in enumerate(clusters) if j != idx]
                tag = cli._choose_subject_tag(cl_items, others)
                issue_key = f"{year} {brand_subset} {tag}"

            if issue_key in used_keys:
                n = 2
                while f"{issue_key} ({n})" in used_keys:
                    n += 1
                issue_key = f"{issue_key} ({n})"
            used_keys.add(issue_key)

            by_split: dict[str, list[DatasetCard]] = defaultdict(list)
            all_tokens: set[str] = set()
            sport: str | None = None
            for crec, toks in cl_items:
                dcard = rec_to_dcard[crec.uid]
                by_split[dcard.split].append(dcard)
                card_issue_keys[(dcard.split, dcard.id)] = issue_key
                all_tokens.update(toks)
                if sport is None and crec.sport_hint is not None:
                    sport = crec.sport_hint

            clusters_by_key[issue_key] = ParsedIssueCluster(
                issue_key=issue_key,
                year=year,
                brand_subset=brand_subset,
                card_num=card_num,
                tokens=frozenset(all_tokens),
                sport=sport,
                cards_by_split=dict(by_split),
            )

    coverage = {
        split: {
            "total": len(split_records.get(split, [])),
            "parsed_issue_key": parsed_counts[split],
            "unparsed_title": unparsed_counts[split],
            "non_empty_cert": sum(1 for c in split_records.get(split, []) if c.cert_key),
            "unique_issue_keys": len(
                {
                    ik
                    for (sp, _), ik in card_issue_keys.items()
                    if sp == split
                }
            ),
        }
        for split in SPLITS
    }
    return card_issue_keys, clusters_by_key, coverage


def _ladder_overlaps_cluster(ladder: LadderEntry, cluster: ParsedIssueCluster) -> bool:
    """Return True if ``ladder`` refers to the same physical card issue as ``cluster``."""
    if ladder.issue_key == cluster.issue_key:
        return True
    if not (ladder.year and ladder.brand_subset):
        return False
    if (
        ladder.year != cluster.year
        or ladder.brand_subset != cluster.brand_subset
        or ladder.card_num != cluster.card_num
    ):
        return False
    if not ladder.subject_tokens or not cluster.tokens:
        return bool(ladder.card_num)
    overlap = len(ladder.subject_tokens & cluster.tokens)
    unnumbered = ladder.card_num == ""
    min_req = min(2, len(ladder.subject_tokens), len(cluster.tokens)) if unnumbered else 1
    return overlap >= min_req


@dataclass
class LeakageAuditResult:
    report: dict[str, Any]
    val_issue_keys: set[str]
    test_issue_keys: set[str]
    val_ids: set[str]
    test_ids: set[str]
    val_certs: set[str]
    test_certs: set[str]
    val_clusters_by_bucket: dict[tuple[str, str, str], list[ParsedIssueCluster]]
    test_clusters_by_bucket: dict[tuple[str, str, str], list[ParsedIssueCluster]]


def audit_cross_split_leakage(
    split_records: dict[str, list[DatasetCard]],
    card_issue_keys: dict[tuple[str, str], str],
    clusters_by_key: dict[str, ParsedIssueCluster],
    coverage: dict[str, Any],
    *,
    max_samples: int = 25,
) -> LeakageAuditResult:
    """Audit exact ``id``, ``psa_cert``, and ``issue_key`` leakage across train/val/test."""
    # 1. ID leakage (exact id + normalized (source, raw_id))
    id_splits: dict[str, set[str]] = defaultdict(set)
    norm_id_splits: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for split in SPLITS:
        for card in split_records.get(split, []):
            id_splits[card.id].add(split)
            ncid = make_cid(card.source, card.raw_id) if card.source else card.id
            norm_id_splits[ncid][split].append(card.id)

    leaked_ids = sorted(cid for cid, sps in id_splits.items() if len(sps) > 1)
    leaked_norm_ids = sorted(ncid for ncid, smap in norm_id_splits.items() if len(smap) > 1)

    def _pair_count(items: dict[str, set[str]], a: str, b: str) -> int:
        return sum(1 for sps in items.values() if a in sps and b in sps)

    id_leakage = {
        "train_val_count": _pair_count(id_splits, "train", "val"),
        "train_test_count": _pair_count(id_splits, "train", "test"),
        "val_test_count": _pair_count(id_splits, "val", "test"),
        "total_leaked_ids": len(leaked_ids),
        "total_leaked_normalized_ids": len(leaked_norm_ids),
        "sample_leaked_ids": [
            {"id": cid, "splits": sorted(id_splits[cid])} for cid in leaked_ids[:max_samples]
        ],
        "sample_leaked_normalized_ids": [
            {
                "normalized_id": ncid,
                "splits": {sp: sorted(set(ids)) for sp, ids in sorted(norm_id_splits[ncid].items())},
            }
            for ncid in leaked_norm_ids[:max_samples]
        ],
    }

    # 2. Cert leakage
    cert_splits: dict[str, set[str]] = defaultdict(set)
    cert_records: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for split in SPLITS:
        for card in split_records.get(split, []):
            if not card.cert_key:
                continue
            cert_splits[card.cert_key].add(split)
            cert_records[card.cert_key][split].append(card.id)

    leaked_certs = sorted(ck for ck, sps in cert_splits.items() if len(sps) > 1)
    cert_leakage = {
        "train_val_count": _pair_count(cert_splits, "train", "val"),
        "train_test_count": _pair_count(cert_splits, "train", "test"),
        "val_test_count": _pair_count(cert_splits, "val", "test"),
        "total_leaked_certs": len(leaked_certs),
        "sample_leaked_certs": [
            {
                "psa_cert": ck,
                "splits": sorted(cert_splits[ck]),
                "record_ids": {
                    sp: sorted(set(ids))[:5] for sp, ids in sorted(cert_records[ck].items())
                },
            }
            for ck in leaked_certs[:max_samples]
        ],
    }

    # 3. Exact issue_key leakage
    issue_splits: dict[str, set[str]] = {}
    val_issue_keys: set[str] = set()
    test_issue_keys: set[str] = set()
    val_clusters_by_bucket: dict[tuple[str, str, str], list[ParsedIssueCluster]] = defaultdict(list)
    test_clusters_by_bucket: dict[tuple[str, str, str], list[ParsedIssueCluster]] = defaultdict(list)

    for ik, cluster in clusters_by_key.items():
        sps = set(cluster.cards_by_split.keys())
        issue_splits[ik] = sps
        bucket = (cluster.year, cluster.brand_subset, cluster.card_num)
        if "val" in sps:
            val_issue_keys.add(ik)
            val_clusters_by_bucket[bucket].append(cluster)
        if "test" in sps:
            test_issue_keys.add(ik)
            test_clusters_by_bucket[bucket].append(cluster)

    leaked_issues = sorted(
        (ik for ik, sps in issue_splits.items() if len(sps) > 1),
        key=lambda ik: (
            -sum(len(v) for v in clusters_by_key[ik].cards_by_split.values()),
            ik,
        ),
    )

    affected_counts: Counter[str] = Counter()
    for ik in leaked_issues:
        for sp, cards in clusters_by_key[ik].cards_by_split.items():
            affected_counts[sp] += len(cards)

    issue_leakage = {
        "train_val_count": _pair_count(issue_splits, "train", "val"),
        "train_test_count": _pair_count(issue_splits, "train", "test"),
        "val_test_count": _pair_count(issue_splits, "val", "test"),
        "train_val_test_all3_count": sum(
            1 for sps in issue_splits.values() if {"train", "val", "test"}.issubset(sps)
        ),
        "total_leaked_issue_keys": len(leaked_issues),
        "affected_records_by_split": {sp: affected_counts[sp] for sp in SPLITS},
        "sample_leaked_issues": [
            {
                "issue_key": ik,
                "split_counts": {
                    sp: len(cards)
                    for sp, cards in sorted(clusters_by_key[ik].cards_by_split.items())
                },
                "sample_ids": {
                    sp: [c.id for c in cards[:3]]
                    for sp, cards in sorted(clusters_by_key[ik].cards_by_split.items())
                },
            }
            for ik in leaked_issues[:max_samples]
        ],
    }

    val_ids = {c.id for c in split_records.get("val", [])}
    test_ids = {c.id for c in split_records.get("test", [])}
    val_certs = {c.cert_key for c in split_records.get("val", []) if c.cert_key}
    test_certs = {c.cert_key for c in split_records.get("test", []) if c.cert_key}

    report = {
        "split_counts": {
            **{sp: len(split_records.get(sp, [])) for sp in SPLITS},
            "total": sum(len(split_records.get(sp, [])) for sp in SPLITS),
        },
        "parsed_issue_coverage": coverage,
        "id_leakage": id_leakage,
        "cert_leakage": cert_leakage,
        "issue_key_leakage": issue_leakage,
    }
    return LeakageAuditResult(
        report=report,
        val_issue_keys=val_issue_keys,
        test_issue_keys=test_issue_keys,
        val_ids=val_ids,
        test_ids=test_ids,
        val_certs=val_certs,
        test_certs=test_certs,
        val_clusters_by_bucket=dict(val_clusters_by_bucket),
        test_clusters_by_bucket=dict(test_clusters_by_bucket),
    )


# ---------------------------------------------------------------------------
# Leak-free same-card multi-grade pair selection
# ---------------------------------------------------------------------------


def grade_pair_priority_key(grade_low: int | float, grade_high: int | float) -> tuple[Any, ...]:
    """Ascending sort key (smaller = higher priority) for grade-pair buckets.

    Prioritizes:
      1. Fine-grained deltas (``1 <= delta <= 4``) over wider gaps.
      2. High-grade pairs: both in PSA 7-10 first, then high >= 7, then lower grades.
      3. Smaller fine-grained deltas first (1, 2, 3, 4) so subtle PSA 8/9/10 boundaries dominate.
      4. Higher grades first (e.g. 9 vs 10 ahead of 8 vs 9 ahead of 7 vs 8).
    """
    lo = float(grade_low)
    hi = float(grade_high)
    delta = hi - lo
    delta_tier = 0 if (1.0 - 1e-9 <= delta <= 4.0 + 1e-9) else 1
    if lo >= 7.0 - 1e-9 and hi >= 7.0 - 1e-9:
        high_grade_tier = 0
    elif hi >= 7.0 - 1e-9:
        high_grade_tier = 1
    else:
        high_grade_tier = 2
    return (delta_tier, high_grade_tier, delta, -hi, -lo)


def _card_preference_key(card: DatasetCard) -> tuple[Any, ...]:
    """Deterministic ordering favoring clean unwatermarked sources."""
    return (
        1 if card.source in WATERMARKED_SOURCES else 0,
        cli.ANCHOR_SOURCE_PRIORITY.get(card.source, 99),
        card.id,
    )


def select_pairs_for_issue(
    cards: list[DatasetCard],
    issue_key: str,
    *,
    max_pairs_per_issue: int = 20,
    min_grade_delta: float = 1.0,
    max_grade_delta: float = 9.0,
) -> list[dict[str, Any]]:
    """Build prioritized, capped same-card multi-grade pairs for one clean train issue."""
    if max_pairs_per_issue <= 0 or len(cards) < 2:
        return []

    # Deduplicate by exact ID and non-empty cert_key within this issue
    deduped_by_id: dict[str, DatasetCard] = {}
    for c in sorted(cards, key=_card_preference_key):
        if c.id not in deduped_by_id:
            deduped_by_id[c.id] = c

    by_grade: dict[int | float, list[DatasetCard]] = defaultdict(list)
    seen_certs: set[str] = set()
    for c in sorted(deduped_by_id.values(), key=_card_preference_key):
        if c.cert_key:
            if c.cert_key in seen_certs:
                continue
            seen_certs.add(c.cert_key)
        by_grade[c.grade].append(c)

    grades = sorted(by_grade.keys(), key=float)
    if len(grades) < 2:
        return []

    # Build ordered list of eligible (grade_low, grade_high) buckets
    grade_pairs: list[tuple[int | float, int | float]] = []
    for i, g_lo in enumerate(grades):
        for g_hi in grades[i + 1 :]:
            delta = float(g_hi) - float(g_lo)
            if float(min_grade_delta) - 1e-9 <= delta <= float(max_grade_delta) + 1e-9:
                grade_pairs.append((g_lo, g_hi))
    if not grade_pairs:
        return []

    grade_pairs.sort(key=lambda gp: grade_pair_priority_key(gp[0], gp[1]))

    # Group grade-pair buckets by priority tier (delta_tier, high_grade_tier) so we
    # round-robin across distinct grade pairs inside the highest-priority tier first
    # (e.g., exhausting fine-grained PSA 7-10 pairs before spilling into lower tiers).
    tier_queues: dict[tuple[int, int], list[list[tuple[DatasetCard, DatasetCard]]]] = defaultdict(list)
    for g_lo, g_hi in grade_pairs:
        lo_cards = by_grade[g_lo]
        hi_cards = by_grade[g_hi]
        n_lo = len(lo_cards)
        n_hi = len(hi_cards)
        cands: list[tuple[DatasetCard, DatasetCard]] = []
        seen_idx_pairs: set[tuple[int, int]] = set()
        # Diagonal traversal maximizes unique-card coverage on early picks
        max_n = max(n_lo, n_hi)
        for shift in range(max_n):
            for k in range(max_n):
                i_lo = k % n_lo
                i_hi = (k + shift) % n_hi
                if (i_lo, i_hi) in seen_idx_pairs:
                    continue
                seen_idx_pairs.add((i_lo, i_hi))
                c_lo = lo_cards[i_lo]
                c_hi = hi_cards[i_hi]
                if c_lo.id == c_hi.id:
                    continue
                cands.append((c_lo, c_hi))
        if cands:
            prio = grade_pair_priority_key(g_lo, g_hi)
            tier_queues[(prio[0], prio[1])].append(cands)

    # Round-robin within each priority tier in ascending tier order up to max_pairs_per_issue
    selected: list[dict[str, Any]] = []
    emitted_id_pairs: set[tuple[str, str]] = set()

    for tier_key in sorted(tier_queues.keys()):
        if len(selected) >= max_pairs_per_issue:
            break
        bucket_queues = tier_queues[tier_key]
        cursors = [0] * len(bucket_queues)
        while len(selected) < max_pairs_per_issue:
            progressed = False
            for b_idx, queue in enumerate(bucket_queues):
                if len(selected) >= max_pairs_per_issue:
                    break
                while cursors[b_idx] < len(queue):
                    c_lo, c_hi = queue[cursors[b_idx]]
                    cursors[b_idx] += 1
                    id_pair = (c_lo.id, c_hi.id)
                    if id_pair in emitted_id_pairs:
                        continue
                    emitted_id_pairs.add(id_pair)
                    delta = cli.format_grade_number(float(c_hi.grade) - float(c_lo.grade))
                    selected.append(
                        {
                            "low_id": c_lo.id,
                            "high_id": c_hi.id,
                            "grade_low": cli.format_grade_number(c_lo.grade),
                            "grade_high": cli.format_grade_number(c_hi.grade),
                            "grade_delta": delta,
                            "issue_key": issue_key,
                            "source_low": c_lo.source,
                            "source_high": c_hi.source,
                        }
                    )
                    progressed = True
                    break
            if not progressed:
                break

    return selected


# ---------------------------------------------------------------------------
# End-to-end pipeline
# ---------------------------------------------------------------------------


def _write_atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def run_export(
    *,
    ladders_path: Path,
    dataset_dir: Path,
    out_pairs: Path | None = None,
    out_leakage: Path | None = None,
    max_pairs_per_issue: int = 20,
    min_grade_delta: float = 1.0,
    max_grade_delta: float = 9.0,
    allow_same_issue_val: bool = False,
    include_half: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Run full cross-split leakage audit and export leak-free training pairs."""
    dataset_root = dataset_dir.expanduser().resolve()
    pairs_out_path = (
        out_pairs.expanduser().resolve()
        if out_pairs is not None
        else (dataset_root / "same_card_pairs_train.jsonl")
    )
    leakage_out_path = (
        out_leakage.expanduser().resolve()
        if out_leakage is not None
        else (dataset_root / "leakage_report.json")
    )

    split_records = load_split_records(dataset_root, include_half=include_half)
    ladders, resolved_ladders = load_ladders(ladders_path)
    split_index = SplitIndex(split_records)
    card_issue_keys, clusters_by_key, coverage = assign_split_issue_keys(split_records)
    audit = audit_cross_split_leakage(split_records, card_issue_keys, clusters_by_key, coverage)

    match_tiers: Counter[str] = Counter()
    ladders_with_train = 0
    ladders_with_2plus_train_grades = 0
    ladders_blocked_val = 0
    ladders_blocked_test = 0
    ladders_clean_exported = 0
    sample_leaked_ladders: list[dict[str, Any]] = []

    exported_pairs: list[dict[str, Any]] = []
    global_seen_pairs: set[tuple[str, str]] = set()
    delta_hist: Counter[str] = Counter()
    both_7_10_count = 0
    any_7_10_count = 0

    for ladder in ladders:
        matched_by_split: dict[str, list[DatasetCard]] = defaultdict(list)
        matched_train_issue_keys: set[str] = set()

        for lcard in ladder.cards:
            hits, tier = split_index.match_card(lcard, include_half=include_half)
            match_tiers[tier] += 1
            for dcard in hits:
                matched_by_split[dcard.split].append(dcard)
                if dcard.split == "train":
                    ik = card_issue_keys.get(("train", dcard.id))
                    if ik:
                        matched_train_issue_keys.add(ik)

        train_cards = matched_by_split.get("train", [])
        if not train_cards:
            continue
        ladders_with_train += 1

        # Determine whether this ladder's issue appears in val or test via:
        #   (a) direct matched ladder cards in val/test,
        #   (b) split-clustered issue_key of any matched train card appearing in val/test,
        #   (c) parsed (year, brand_subset, card_num, subject_tokens) match against val/test clusters.
        leaks_test = bool(matched_by_split.get("test")) or bool(
            matched_train_issue_keys & audit.test_issue_keys
        )
        leaks_val = bool(matched_by_split.get("val")) or bool(
            matched_train_issue_keys & audit.val_issue_keys
        )

        bucket = (ladder.year, ladder.brand_subset, ladder.card_num)
        if not leaks_test:
            for cl in audit.test_clusters_by_bucket.get(bucket, []):
                if _ladder_overlaps_cluster(ladder, cl):
                    leaks_test = True
                    break
        if not leaks_val:
            for cl in audit.val_clusters_by_bucket.get(bucket, []):
                if _ladder_overlaps_cluster(ladder, cl):
                    leaks_val = True
                    break

        if leaks_test or (leaks_val and not allow_same_issue_val):
            if leaks_test:
                ladders_blocked_test += 1
            if leaks_val:
                ladders_blocked_val += 1
            if len(sample_leaked_ladders) < 25:
                sample_leaked_ladders.append(
                    {
                        "issue_key": ladder.issue_key,
                        "leaks_val": leaks_val,
                        "leaks_test": leaks_test,
                        "train_matches": len({c.id for c in train_cards}),
                        "val_matches": len({c.id for c in matched_by_split.get("val", [])}),
                        "test_matches": len({c.id for c in matched_by_split.get("test", [])}),
                    }
                )
            continue

        # Strictly guard against any card ID or cert_key that also appears in val or test
        safe_train_cards = [
            c
            for c in train_cards
            if c.id not in audit.val_ids
            and c.id not in audit.test_ids
            and (not c.cert_key or (c.cert_key not in audit.val_certs and c.cert_key not in audit.test_certs))
        ]
        if len({c.grade for c in safe_train_cards}) < 2:
            continue
        ladders_with_2plus_train_grades += 1

        issue_pairs = select_pairs_for_issue(
            safe_train_cards,
            ladder.issue_key,
            max_pairs_per_issue=max_pairs_per_issue,
            min_grade_delta=min_grade_delta,
            max_grade_delta=max_grade_delta,
        )
        added_here = 0
        for p in issue_pairs:
            key = (p["low_id"], p["high_id"])
            if key in global_seen_pairs:
                continue
            global_seen_pairs.add(key)
            exported_pairs.append(p)
            added_here += 1
            delta_hist[str(p["grade_delta"])] += 1
            if float(p["grade_low"]) >= 7.0 and float(p["grade_high"]) >= 7.0:
                both_7_10_count += 1
            if float(p["grade_high"]) >= 7.0:
                any_7_10_count += 1

        if added_here > 0:
            ladders_clean_exported += 1

    # Deterministic output order: prioritized pairs across issues (issue_key sorted)
    # Wait: keep pairs grouped by issue_key in deterministic order for readability & reproducibility
    exported_pairs.sort(
        key=lambda p: (
            grade_pair_priority_key(p["grade_low"], p["grade_high"]),
            p["issue_key"],
            p["low_id"],
            p["high_id"],
        )
    )

    report: dict[str, Any] = {
        "dataset_dir": str(dataset_root),
        "ladders_path": str(resolved_ladders),
        "allow_same_issue_val": allow_same_issue_val,
        "max_pairs_per_issue": max_pairs_per_issue,
        **audit.report,
        "ladder_audit": {
            "total_ladders_loaded": len(ladders),
            "ladders_with_train_cards": ladders_with_train,
            "ladders_blocked_for_val_leakage": ladders_blocked_val,
            "ladders_blocked_for_test_leakage": ladders_blocked_test,
            "ladders_clean_with_2plus_train_grades": ladders_with_2plus_train_grades,
            "ladders_exported": ladders_clean_exported,
            "card_match_tiers": dict(sorted(match_tiers.items())),
            "sample_leaked_ladders": sample_leaked_ladders,
        },
        "pair_export_summary": {
            "out_pairs_path": str(pairs_out_path),
            "total_pairs_exported": len(exported_pairs),
            "unique_issues_exported": len({p["issue_key"] for p in exported_pairs}),
            "unique_train_cards_used": len(
                {p["low_id"] for p in exported_pairs} | {p["high_id"] for p in exported_pairs}
            ),
            "pairs_delta_1_to_4": sum(
                1 for p in exported_pairs if 1.0 - 1e-9 <= float(p["grade_delta"]) <= 4.0 + 1e-9
            ),
            "pairs_both_psa_7_to_10": both_7_10_count,
            "pairs_high_psa_7_to_10": any_7_10_count,
            "grade_delta_histogram": dict(
                sorted(delta_hist.items(), key=lambda kv: float(kv[0]))
            ),
        },
    }

    _write_atomic_text(
        leakage_out_path,
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
    )
    pairs_text = "\n".join(json.dumps(p, ensure_ascii=False) for p in exported_pairs)
    if pairs_text:
        pairs_text += "\n"
    _write_atomic_text(pairs_out_path, pairs_text)

    return report, exported_pairs


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Audit cross-split leakage (id, psa_cert, issue_key) and export leak-free "
            "same-card multi-grade training pairs from a card_ladder_index.py output."
        )
    )
    parser.add_argument(
        "--ladders",
        "--ladders_path",
        "--ladder-index",
        dest="ladders",
        type=Path,
        required=True,
        help="Path to ladder_index.json, ladders.jsonl, index.jsonl, or directory containing one.",
    )
    parser.add_argument(
        "--dataset-dir",
        "--dataset_dir",
        dest="dataset_dir",
        type=Path,
        required=True,
        help="Dataset directory containing train.jsonl, val.jsonl, and test.jsonl.",
    )
    parser.add_argument(
        "--out-pairs",
        "--out_pairs",
        dest="out_pairs",
        type=Path,
        default=None,
        help="Output JSONL path for leak-free training pairs (default: <dataset-dir>/same_card_pairs_train.jsonl).",
    )
    parser.add_argument(
        "--out-leakage",
        "--out_leakage",
        dest="out_leakage",
        type=Path,
        default=None,
        help="Output JSON path for leakage audit report (default: <dataset-dir>/leakage_report.json).",
    )
    parser.add_argument(
        "--max-pairs-per-issue",
        "--max_pairs_per_issue",
        dest="max_pairs_per_issue",
        type=int,
        default=20,
        help="Maximum pairs emitted per issue_key (default: 20).",
    )
    parser.add_argument(
        "--min-grade-delta",
        "--min_grade_delta",
        dest="min_grade_delta",
        type=float,
        default=1.0,
        help="Minimum grade_high - grade_low delta (default: 1).",
    )
    parser.add_argument(
        "--max-grade-delta",
        "--max_grade_delta",
        dest="max_grade_delta",
        type=float,
        default=9.0,
        help="Maximum grade_high - grade_low delta (default: 9).",
    )
    parser.add_argument(
        "--allow-same-issue-val",
        "--allow_same_issue_val",
        dest="allow_same_issue_val",
        action="store_true",
        default=False,
        help=(
            "Allow training pairs whose issue_key also appears in val.jsonl "
            "(off by default; test.jsonl is always excluded)."
        ),
    )
    parser.add_argument(
        "--include-half",
        "--include_half",
        dest="include_half",
        action="store_true",
        default=False,
        help="Include PSA half-grades (e.g., 1.5..8.5) instead of whole grades 1..10 only.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    report, pairs = run_export(
        ladders_path=args.ladders,
        dataset_dir=args.dataset_dir,
        out_pairs=args.out_pairs,
        out_leakage=args.out_leakage,
        max_pairs_per_issue=args.max_pairs_per_issue,
        min_grade_delta=args.min_grade_delta,
        max_grade_delta=args.max_grade_delta,
        allow_same_issue_val=args.allow_same_issue_val,
        include_half=args.include_half,
    )
    id_l = report["id_leakage"]
    cert_l = report["cert_leakage"]
    iss_l = report["issue_key_leakage"]
    exp = report["pair_export_summary"]
    print(
        f"[export_training_pairs] splits={report['split_counts']} | "
        f"leaks(id={id_l['total_leaked_ids']}, cert={cert_l['total_leaked_certs']}, "
        f"issue_key={iss_l['total_leaked_issue_keys']} "
        f"[tr-val={iss_l['train_val_count']}, tr-te={iss_l['train_test_count']}, "
        f"val-te={iss_l['val_test_count']}]) | "
        f"exported={len(pairs)} pairs across {exp['unique_issues_exported']} clean issues "
        f"(delta1-4={exp['pairs_delta_1_to_4']}, both_7_10={exp['pairs_both_psa_7_to_10']})",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
