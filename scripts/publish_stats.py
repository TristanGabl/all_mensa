#!/usr/bin/env python3
"""Write stats.json, the averages the site publishes. Run locally: UZH history is not in the repo."""
import collections, json, math, subprocess, sys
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

# Histograms per line for the menu page: {mensa: {cell: {nutrient: [lo, step, [counts]]}}}. One value per day, as in
# the averages. Bins span the 1st to 99th percentile; values beyond are counted in the first or last bin.
sys.path.insert(0, str(ROOT / "scripts"))
from stats import by_day, drop_implausible, is_dish, load
MAIN = ["ETH Polymensa", "UZH Untere Mensa", "UZH Obere Mensa", "UZH Platte 14"]


def histogram(v):
    v = sorted(v)
    a, b = v[int(.01 * (len(v) - 1))], v[math.ceil(.99 * (len(v) - 1))]
    if b <= a:
        return None
    raw = (b - a) / 12
    p = 10 ** math.floor(math.log10(raw))
    step = next(k * p for k in (1, 2, 2.5, 5, 10) if k * p >= raw * .999)
    lo, n = math.floor(a / step) * step, 0
    n = max(1, math.ceil((b - lo) / step + 1e-9))
    c = [0] * n
    for x in v:
        c[min(n - 1, max(0, int((x - lo) // step)))] += 1
    return [round(lo, 6), round(step, 6), c]


groups = collections.defaultdict(list)
for r in load():
    if r["mensa"] in MAIN and is_dish(r):
        drop_implausible(r)
        groups[r["mensa"], f"{r['time']}|{r['kind']}|"].append(r)
d["dist"] = {}
for (mensa, cell), rs in sorted(groups.items()):
    days = by_day(rs)
    h = {}
    for n in ("kcal", "protein", "fiber", "fat", "carbs"):
        v = [x[n] for x in days if n in x]
        if len(v) >= MIN_MEALS and (hist := histogram(v)):
            h[n] = hist
            assert sum(hist[2]) == len(v)
    if h:
        d["dist"].setdefault(mensa, {})[cell] = h
(ROOT / "stats.json").write_text(json.dumps(d, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
print("stats.json:", ", ".join(out))
