"""Print a Markdown table from the results of bench.py."""

import json
import sys
from collections import defaultdict
from pathlib import Path

VARIANTS = ("typed", "raw", "raw+docs")

folder = Path(sys.argv[1] if len(sys.argv) > 1 else "bench/results")
runs = [json.loads(line) for f in sorted(folder.glob("*.jsonl")) for line in f.open()]
groups = defaultdict(list)
for r in runs:
    groups[r["task"], r["variant"]].append(r)
    groups["**All**", r["variant"]].append(r)


def cell(results: list[dict]) -> str:
    return f"{sum(r['passed'] for r in results)}/{len(results)}" if results else "-"


tasks = [t for t in dict.fromkeys(r["task"] for r in runs)] + ["**All**"]
print("| Task | " + " | ".join(VARIANTS) + " |")
print("|---|" + "---|" * len(VARIANTS))
for task in tasks:
    print(f"| {task} | " + " | ".join(cell(groups[task, v]) for v in VARIANTS) + " |")
for label, field in (("Calls per run", "calls"), ("Failed calls per run", "errors")):
    means = [
        sum(r[field] for r in groups["**All**", v]) / max(1, len(groups["**All**", v]))
        for v in VARIANTS
    ]
    print(f"| {label} | " + " | ".join(f"{m:.1f}" for m in means) + " |")
