#!/usr/bin/env python3
"""Write stats.json, the averages the site publishes. Run locally: UZH history is not in the repo."""
import json, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIN_MEALS = 10  # fewer meals would nearly be single dishes, not averages
# kcal does not fit the macros in 55 % / 20 % of their meals (stats.py --check).
UNRELIABLE = {"ETH Mendokoro", "ETH Alumni quattro Lounge"}

if not list((ROOT / "history").glob("uzh-*.jsonl")):
    sys.exit("No UZH history here: stats.json would lose UZH.")
tmp = ROOT / ".cache" / "stats-full.json"
tmp.parent.mkdir(exist_ok=True)
subprocess.run([sys.executable, str(ROOT / "scripts/stats.py"), "--json", str(tmp)], check=True)
d = json.loads(tmp.read_text(encoding="utf-8"))
out = {}
for name, m in d["mensas"].items():
    if name in UNRELIABLE:
        continue
    # A nutrient known for fewer than MIN_MEALS meals is shown as missing.
    cells = {k: v[:2] + [x if x and x[0] >= MIN_MEALS else 0 for x in v[2:]] for k, v in m["cells"].items() if v[0] >= MIN_MEALS}
    if any(v[2] for v in cells.values()):
        out[name] = {**m, "cells": cells}
d["mensas"] = out
(ROOT / "stats.json").write_text(json.dumps(d, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
print("stats.json:", ", ".join(out))
