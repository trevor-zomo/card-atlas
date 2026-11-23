#!/usr/bin/env bash
# Read-only status summary across all graded-card datasets on the DGX Spark.
set -uo pipefail

ROOT="$HOME/card-grading/datasets"

echo "=== Disk Usage ==="
df -h "$HOME"

echo
echo "=== Active tmux Sessions ==="
tmux ls 2>&1 || true

echo
echo "=== Dataset Summary ==="
python3 - "$ROOT" <<'PY'
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

root = Path(sys.argv[1])
targets = [root / "all_sports_psa"]
ext = root / "external"
if ext.is_dir():
    targets.extend(sorted(p for p in ext.iterdir() if p.is_dir()))

for ds in targets:
    if not ds.is_dir():
        continue
    du = subprocess.check_output(["du", "-sh", str(ds)], text=True).split()[0]
    manifest = ds / "manifest.jsonl"
    status_file = ds / "status.json"
    print(f"\n[{ds.name}] ({du}) -> {ds}")
    if manifest.is_file():
        counts = Counter()
        total = 0
        with_back = 0
        with manifest.open() as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                total += 1
                g = rec.get("grade")
                if g is not None:
                    counts[int(g)] += 1
                if rec.get("has_back") or (rec.get("paths") or {}).get("back"):
                    with_back += 1
        ordered = {g: counts[g] for g in sorted(counts)}
        print(f"  manifest: {total} cards (with_back={with_back}) | grades={ordered}")
    elif (ds / "psa1").is_dir():
        counts = {g: sum(1 for _ in (ds / f"psa{g}").iterdir()) for g in range(1, 11) if (ds / f"psa{g}").is_dir()}
        print(f"  folders:  {sum(counts.values())} images | grades={counts}")
    else:
        print("  (no manifest.jsonl yet)")

    if status_file.is_file():
        try:
            st = json.loads(status_file.read_text())
            print(
                f"  status:   pages={st.get('pages_scanned')} inspected={st.get('lots_inspected')} "
                f"saved={st.get('total_saved')} last={st.get('last_page')} updated={st.get('updated_at')}"
            )
            if st.get("skips"):
                print(f"  skips:    {st.get('skips')}")
        except Exception as err:
            print(f"  status read error: {err}")
PY
