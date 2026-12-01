#!/usr/bin/env python3
"""Nutrition statistics over history/*.jsonl.

  stats.py --mensa polymensa --kind GARDEN            one line, lunch, one value per day and mensa
  stats.py --mensa untere --diet vegan --from 2025-01-01
  stats.py --check                                    kcal against 4P + 4C + 9F (+ 2 fiber)
  stats.py --json data/stats.json                     aggregate for stats.html

"At most one meal per day and mensa": if several dishes match on a day, the day counts once with their average.
Values per 100 g (ETH) and per serving (UZH) are never mixed. Closed/placeholder dishes are left out, and so are
soups, desserts, drinks and buffets unless asked for (--kind or --sides).
"""
import argparse, collections, json, re, statistics as st, sys
from pathlib import Path

HIST = Path(__file__).resolve().parent.parent / "history"
NUTRIENTS = ["kcal", "protein", "fiber", "fat", "satfat", "carbs", "sugar", "salt"]
SIDES = {"BUFFET", "DESSERT", "SOUP", "DRINK"}
PLACEHOLDER = re.compile(r"\bclosed\b|geschlossen|sold ?out|ausverkauft|daily (special|offer)|^holiday$|national holiday"
                         r"|happy holidays|^ferien$|^feiertag|geschlosss|oberen mensa|^heute no butcher|^frohe |ferien$|^ostermontag$"
                         r"|^karfreitag$|^orangen saft$", re.I)
# Chosen limits against typos in the source (one UZH dish has 723894 kcal). Values outside are left out of the
# statistics, counted and shown; --raw keeps them. A serving weight outside its range discards all its values.
LIMITS = {"serving": {"serving_g": (50, 2000), "kcal": (50, 3000), "protein": (0, 150), "fiber": (0, 60), "fat": (0, 200),
                      "satfat": (0, 100), "carbs": (0, 400), "sugar": (0, 150), "salt": (0, 30)},
          "100g": {"kcal": (5, 900), **{n: (0, 100) for n in NUTRIENTS[1:]}}}


def load():
    for p in sorted(HIST.glob("*.jsonl")):
        with p.open(encoding="utf-8") as f:
            for l in f:
                r = json.loads(l)
                r["basis_key"] = "serving" if r["source"] == "uzh" else "100g"
                if r.get("kcal") == 0 and not any(r.get(n) for n in NUTRIENTS):  # zeros stand for "not entered"
                    for n in NUTRIENTS:
                        r.pop(n, None)
                yield r


def is_dish(r):
    return not PLACEHOLDER.search(r["name"])


def drop_implausible(r):
    """Remove values outside LIMITS from r; r["implausible"] counts them."""
    lim = LIMITS[r["basis_key"]]
    bad = [n for n, (lo, hi) in lim.items() if r.get(n) is not None and not lo <= r[n] <= hi]
    if "serving_g" in bad:
        bad = [n for n in lim if r.get(n) is not None]
    for n in bad:
        del r[n]
    r["implausible"] = len(bad)


def by_day(rows):
    """One value per nutrient, day and mensa: the mean of that day's matching dishes."""
    days = collections.defaultdict(list)
    for r in rows:
        days[r["mensa"], r["date"]].append(r)
    return [{n: st.fmean(v) for n in NUTRIENTS + ["serving_g"] if (v := [r[n] for r in rs if r.get(n) is not None])}
            for rs in days.values()]


def diet_ok(r, diet):
    d = r.get("diet")
    return not diet or d == diet or diet == "veg" and d in ("vegan", "vegetarian") or \
        diet == "nonveg" and d in ("meat", "fish", "nonveg") or diet == "unknown" and d is None


def select(rows, a):
    for r in rows:
        if a.mensa and a.mensa.lower() not in r["mensa"].lower(): continue
        if a.line and a.line.lower() != r["line"].lower(): continue
        if a.kind and a.kind.lower() != r["kind"].lower(): continue
        if not (a.kind or a.line or a.sides) and r["kind"] in SIDES: continue
        if not diet_ok(r, a.diet): continue
        if a.time != "all" and r["time"].lower() != a.time.lower(): continue
        if a.start and r["date"] < a.start or a.end and r["date"] > a.end: continue
        yield r


def table(values, unit):
    print(f"{unit:10}{'n':>6}{'mean':>9}{'median':>9}{'sd':>9}{'p10':>9}{'p90':>9}")
    for n in ["serving_g"] + NUTRIENTS:
        v = [x[n] for x in values if x.get(n) is not None]
        if not v:
            print(f"{n:10}{0:6}{'-':>9}")
            continue
        q = st.quantiles(v, n=10, method="inclusive") if len(v) > 1 else [v[0]] * 9
        sd = st.stdev(v) if len(v) > 1 else 0
        print(f"{n:10}{len(v):6}" + "".join(f"{x:9.1f}" for x in (st.fmean(v), st.median(v), sd, q[0], q[8])))


def check(rows):
    groups = collections.defaultdict(list)
    for r in rows:
        if all(r.get(n) is not None for n in ("kcal", "protein", "carbs", "fat")):
            groups[r["mensa"]].append((r["kcal"], 4 * r["protein"] + 4 * r["carbs"] + 9 * r["fat"] + 2 * (r.get("fiber") or 0)))
    print("kcal differs from 4P + 4C + 9F + 2 fiber by more than 20% (and by more than 10 kcal)")
    for m, v in sorted(groups.items()):
        bad = sum(abs(k - e) > max(10, 0.2 * max(k, e)) for k, e in v)
        print(f"{m:28}{len(v):7} meals {bad:6} outliers {100 * bad / len(v):5.1f}%   median kcal/estimate "
              f"{st.median(k / e for k, e in v if e):.3f}")


def aggregate(rows):
    """{mensas: {name: {basis, from, to, cells: {"time|kind|diet": [days, implausible, [n, mean] or 0 per nutrient]}}}}"""
    mensas, weights = {}, []
    by_mensa = collections.defaultdict(list)
    for r in rows:
        by_mensa[r["mensa"]].append(r)
        if r["source"] == "uzh" and r.get("serving_g") and r["kind"] not in SIDES:
            weights.append(r["serving_g"])
    for mensa, rs in sorted(by_mensa.items(), key=lambda kv: ("Polymensa" not in kv[0], "UZH" not in kv[0], kv[0])):
        groups = collections.defaultdict(list)
        for r in rs:
            kinds = [r["kind"]] if r["kind"] in SIDES else ["", r["kind"]]
            diets = [d for d in ("", "vegan", "vegetarian", "veg", "nonveg", "unknown") if diet_ok(r, d)]
            for t in ("", r["time"]):
                for k in kinds:
                    for d in diets:
                        groups[f"{t}|{k}|{d}"].append(r)
        cells = {}
        for key, g in sorted(groups.items()):
            days = by_day(g)
            cell = [len(days), sum(r.get("implausible", 0) for r in g)]
            for n in NUTRIENTS:
                v = [x[n] for x in days if n in x]
                cell.append([len(v), round(st.fmean(v), 2)] if v else 0)
            cells[key] = cell
        mensas[mensa] = {"basis": rs[0]["basis_key"], "from": min(r["date"] for r in rs),
                         "to": max(r["date"] for r in rs), "cells": cells}
    return {"nutrients": NUTRIENTS, "median_serving_g": round(st.median(weights)) if weights else None, "mensas": mensas}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mensa", help="part of the mensa name")
    ap.add_argument("--line", help="line name as published")
    ap.add_argument("--kind", help="normalised line, e.g. GARDEN (also matches GARDEN ABEND)")
    ap.add_argument("--diet", choices=["vegan", "vegetarian", "veg", "meat", "fish", "nonveg", "unknown"])
    ap.add_argument("--time", default="lunch", help="lunch (default), dinner or all")
    ap.add_argument("--from", dest="start")
    ap.add_argument("--to", dest="end")
    ap.add_argument("--sides", action="store_true", help="include soups, desserts, drinks, buffets")
    ap.add_argument("--per-dish", action="store_true", help="count every dish, not one value per day and mensa")
    ap.add_argument("--raw", action="store_true", help="keep implausible values (see LIMITS)")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--json", metavar="FILE")
    a = ap.parse_args()
    rows = [r for r in load() if is_dish(r)]
    if a.check:
        return check(rows)
    if not a.raw:
        for r in rows:
            drop_implausible(r)
    if a.json:
        Path(a.json).write_text(json.dumps(aggregate(rows), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        return
    rows = list(select(rows, a))
    if not rows:
        sys.exit("no meals match")
    for basis, label in (("serving", "per serving"), ("100g", "per 100 g")):
        rs = [r for r in rows if r["basis_key"] == basis]
        if rs:
            days = by_day(rs)
            print(f"\n{', '.join(sorted({r['mensa'] for r in rs}))}\n{min(r['date'] for r in rs)} to "
                  f"{max(r['date'] for r in rs)}: {len(rs)} dishes, {len(days)} meals (one per day and mensa), "
                  f"{sum(r.get('implausible', 0) for r in rs)} implausible values left out")
            table(rs if a.per_dish else days, label)


if __name__ == "__main__":
    main()
