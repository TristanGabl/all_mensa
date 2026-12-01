#!/usr/bin/env python3
"""Meal history scraper: writes history/<mensa>-<year>.jsonl (missing key = value not published).

  history.py --backfill [eth|uzh]   everything the sources still have (resumable, raw cache in .cache/)
  history.py --update               the last two weeks, merged into history/ (no cache needed)

Never stores a menu dated after today. A value the source does not publish is left out, never 0.
"""
import argparse, concurrent.futures, datetime, gzip, hashlib, json, re, sys, time, urllib.error, urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
HIST, CACHE = ROOT / "history", ROOT / ".cache"
TODAY = datetime.datetime.now(ZoneInfo("Europe/Zurich")).date()
UA = {"User-Agent": "Mozilla/5.0"}
ETH_API = "https://idapps.ethz.ch/cookpit-pub-services/v1/weeklyrotas?client-id=ethz-wcms&lang=en"
ETH_FACILITIES = {3: "Clausiusbar", 5: "Dozentenfoyer", 7: "food&lab", 8: "Archimedes", 9: "Polymensa", 10: "Polysnack",
                  11: "Tannenbar", 14: "Alumni quattro Lounge", 16: "Mendokoro", 19: "food market", 20: "FUSION meal",
                  22: "Rice Up!", 23: "Octavo", 27: "Science Lounge", 28: "Flavour Kitchen"}
UZH_PATHS = {"UZH Untere Mensa": "campus-zentrum/untere-mensa/mittagsverpflegung",
             "UZH Obere Mensa": "campus-zentrum/obere-mensa/lunch",
             "UZH Platte 14": "platte-14/platte-14/mittagsverpflegung"}
UZH_BASE = "https://app.food2050.ch/de/zfv/universitat-zurich,"
UZH_START = datetime.date(2023, 7, 24)
FIELDS = ["source", "mensa", "date", "time", "line", "kind", "name", "description", "diet", "tags", "price", "image",
          "basis", "serving_g", "kcal", "protein", "fat", "satfat", "carbs", "sugar", "salt", "fiber", "detail"]
NUTRIENTS = FIELDS[14:22]
failures = []


# ---------- network ----------

def get(url, tries=5):
    """Polite GET: at most two run at once (see pool), a pause after each, backoff on errors. 404 is final."""
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=90) as r:
                body = r.read().decode("utf-8")
            time.sleep(0.25)
            return body
        except urllib.error.HTTPError as e:
            if e.code == 404 or attempt == tries - 1:
                raise
        except Exception:
            if attempt == tries - 1:
                raise
        time.sleep(2 * 2 ** attempt)


def cached(kind, key, fn, use):
    """JSON result of fn(), kept gzipped under .cache/. Failures are not cached, so the next run retries them."""
    p = CACHE / kind / (hashlib.sha1(key.encode()).hexdigest() + ".json.gz")
    if use and p.exists():
        return json.loads(gzip.decompress(p.read_bytes()))
    v = fn()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_bytes(gzip.compress(json.dumps(v, ensure_ascii=False).encode()))
    tmp.replace(p)
    return v


# ---------- normalisation ----------

def clean(s):
    return re.sub(r"\s+", " ", s or "").strip()


def norm_time(t):
    t = clean(t)
    if re.search(r"lunch|lucnh|mittag|pranzo", t, re.I):
        return "Lunch"
    return "Dinner" if re.search(r"dinner|abend|cena", t, re.I) else t


def norm_kind(mensa, line):
    """Line name without meal time and spelling variants. Says nothing about the diet."""
    k = clean(line).upper()
    k = re.sub(r"\s+(ABEND|DINNER|LUNCH|MITTAG)$", "", k)
    if mensa == "UZH Obere Mensa":
        k = {"MENU 1": "GARDEN", "MENU 2": "PASTA", "MENU 3": "BUTCHER", "MENU 4": "VOLL ANDERS"}.get(k, k)
    if mensa == "UZH Platte 14" and k == "YING":  # URL spelling of the category YIN
        k = "YIN"
    for pattern, kind in [(r"HOT ?& ?COLD|BUFF?ET|SELF.?SERVICE", "BUFFET"), (r"DESSERT|COOKIE", "DESSERT"),
                          (r"^SOUP\b|SUPPE|\bSOUP OF THE DAY|^5OUP|^5UPPE|^MINESTRA", "SOUP"), (r"SMOOTHIE|ICED TEA|MIL[CK]H?SHAKE", "DRINK")]:
        if re.search(pattern, k):
            return kind
    if mensa == "ETH Polymensa":
        if re.search(r"BOWL", k):
            return "POLY-BOWL"
        if re.search(r"SPECIAL", k):
            return "SPECIAL"
    return k


# ---------- ETH ----------

def eth_meal(fid, day, mt, line, m):
    num = lambda k: float(m[k]) if m.get(k) not in (None, "") else None
    mensa = "ETH " + ETH_FACILITIES.get(fid, f"facility {fid}")
    tags = [c["desc"] for c in m.get("meal-class-array", [])]
    veg = next((t for t in ("Vegan", "Vegetarian") if t in tags), None)
    animal = next((t for t in ("Fish", "Meat") if t in tags), None)
    prices = {p["customer-group-desc-short"]: p["price"] for p in m.get("meal-price-array", [])}
    r = {"source": "eth", "mensa": mensa, "date": str(day), "time": norm_time(mt), "line": clean(line),
         "kind": norm_kind(mensa, line), "name": clean(m["name"]),
         "description": clean((m.get("description") or "").replace(" | ", ", ")),
         "diet": None if veg and animal else (veg or animal or "").lower() or None, "tags": tags,
         "price": next((prices[g] for g in ("stud.", "int. & stud.", "all") if prices.get(g)), None),
         "image": m["image-url"] + "?client-id=ethz-wcms" if m.get("image-url") else None,
         "kcal": num("energy-outdated"), "protein": num("protein"), "fat": num("fat"),
         "satfat": num("saturated-fatty-acids"), "carbs": num("carbohydrates"), "sugar": num("sugar"), "salt": num("salt")}
    if any(r.get(n) is not None for n in NUTRIENTS):
        r["basis"] = "100g"
    return r


def eth(since, use_cache):
    rotas, first = {}, 0
    while True:
        url = f"{ETH_API}&rs-first={first}&rs-size=200&valid-after={since - datetime.timedelta(days=14)}"
        page = cached("eth", url, lambda: json.loads(get(url, 7)).get("weekly-rota-array") or [], use_cache)
        if not page:
            break
        rotas.update({r["weekly-rota-id"]: r for r in page})
        first += 200
    per_day = {}
    for r in rotas.values():
        lo, hi = (datetime.date.fromisoformat(r[k]) for k in ("valid-from", "valid-to"))
        days = {d["day-of-week-code"]: d for d in r["day-of-week-array"]}
        # A rota valid for several weeks repeats on each of them.
        day = max(lo, since)
        while day <= min(hi, TODAY):
            if day.isoweekday() in days:
                per_day.setdefault((r["facility-id"], day), []).append(((hi - lo).days, days[day.isoweekday()]))
            day += datetime.timedelta(days=1)
    out = []
    for (fid, day), options in per_day.items():
        span = min(s for s, _ in options)  # a specific week overrides a long-running rota
        for d in (d for s, d in options if s == span):
            for oh in d.get("opening-hour-array", []):
                for mt in oh.get("meal-time-array", []):
                    for line in mt.get("line-array", []):
                        m = line.get("meal")
                        if m and clean(m.get("name")) not in ("", "novalue"):
                            out.append(eth_meal(fid, day, mt["name"], line["name"], m))
    return out


# ---------- UZH (food2050) ----------

def rsc_rows(html):
    """Decode the React Server Components payload of a page into {row id: JSON}."""
    parts = re.findall(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', html)
    b = "".join(json.loads(f'"{p}"') for p in parts).encode()
    rows, i = {}, 0
    while (c := b.find(b":", i)) >= 0:
        key, j = b[i:c].decode(errors="replace").strip(), c + 1
        if b[j:j + 1] == b"T":  # text row: T<hex byte length>,<text>
            e = b.index(b",", j)
            i = e + 1 + int(b[j + 1:e], 16)
            continue
        e = b.find(b"\n", j)
        e = len(b) if e < 0 else e
        try:
            rows[key] = json.loads(b[j:e])
        except ValueError:
            pass
        i = e + 1
    return rows


def resolve(v, rows, depth=0):
    """Replace "$14:props:a:b" references (the payload stores repeated objects once)."""
    if depth > 40:
        raise ValueError("reference loop")
    if isinstance(v, str):
        m = re.fullmatch(r"\$([0-9a-f]+)((?::[^:]+)+)", v)
        if m and m[1] in rows:
            o = rows[m[1]]
            for k in m[2][1:].split(":"):
                o = resolve(o, rows, depth + 1) if isinstance(o, str) else o
                if isinstance(o, list):
                    o = o[3] if k == "props" and o[:1] == ["$"] else o[int(k)]
                else:
                    o = o[k]
            return resolve(o, rows, depth + 1)
        return v
    if isinstance(v, list):
        return [resolve(x, rows, depth + 1) for x in v]
    if isinstance(v, dict):
        return {k: resolve(x, rows, depth + 1) for k, x in v.items()}
    return v


def find(o, pred):
    if isinstance(o, dict):
        if pred(o):
            yield o
            return
        o = list(o.values())
    if isinstance(o, list):
        for x in o:
            yield from find(x, pred)


def uzh_week(path, year, week):
    rows = rsc_rows(get(f"{UZH_BASE}{path}/menu/weekly?week={week}&year={year}"))
    weeks = [d for row in rows.values() for d in find(row, lambda o: "daily" in o and
             o.get("__typename") == "OutletMenuCategoryCalendarRange")]
    if not weeks:
        raise ValueError("weekly page has no calendar")
    items = []
    for w in weeks:
        for day in resolve(w["daily"], rows):
            for it in day.get("menuItems") or []:
                if isinstance(it.get("dish"), dict) and it.get("detailUrl"):
                    d = it["dish"]
                    items.append({"date": day["from"]["dateLocal"][:10], "url": it["detailUrl"],
                                  "line": (it.get("category") or {}).get("name"), "name": d["name"],
                                  "description": d.get("description"), "vegan": d.get("isVegan"),
                                  "vegetarian": d.get("isVegetarian")})
    return items


def uzh_dish(url):
    rows = rsc_rows(get(url))
    for row in rows.values():
        for o in find(row, lambda o: isinstance(o.get("menuItem"), dict) and "dish" in o["menuItem"]):
            it = resolve(o["menuItem"], rows)
            return {"dish": it["dish"], "prices": it.get("prices") or []}
    raise ValueError("no dish on detail page")


def uzh_meal(mensa, it, detail, status):
    slug = re.search(r",([^,/]+)/[\d-]+$", it["url"])
    line = clean(it["line"] or (slug and slug[1].replace("-", " ")) or "").upper()
    r = {"source": "uzh", "mensa": mensa, "date": it["date"], "time": "Lunch", "line": line, "kind": norm_kind(mensa, line),
         "name": clean(it["name"]), "description": clean(it["description"]),
         "diet": "vegan" if it["vegan"] else "vegetarian" if it["vegetarian"] else
                 "nonveg" if it["vegetarian"] is False else None, "detail": status}
    r["tags"] = {"vegan": ["Vegan"], "vegetarian": ["Vegetarian"]}.get(r["diet"], [])
    if detail:
        st = detail["dish"].get("stats") or {}
        amount = lambda k: (st.get(k) or {}).get("amount")
        r["serving_g"] = amount("servingWeight")
        for ours, theirs in [("kcal", "energy"), ("protein", "protein"), ("fat", "fat"), ("satfat", "saturatedFat"),
                             ("carbs", "carbohydrates"), ("sugar", "sugar"), ("salt", "salt"), ("fiber", "fibers")]:
            r[ours] = amount(theirs)
        if any(r[n] is not None for n in NUTRIENTS):
            r["basis"] = "serving"
        price = next((float(p["amount"]) for p in detail["prices"]
                      if (p.get("priceCategory") or {}).get("name") == "Studierende" and p.get("amount")), 0)
        r["price"] = price or None  # 0.00 = price not set
        r["image"] = detail["dish"].get("imageUrl")
    return r


def uzh(since, use_cache, stored):
    pool = concurrent.futures.ThreadPoolExecutor(2)
    mondays, d = [], since - datetime.timedelta(days=since.weekday())
    while d <= TODAY:
        mondays.append(d)
        d += datetime.timedelta(days=7)

    def week(job):
        mensa, path, monday = job
        y, w, _ = monday.isocalendar()
        try:
            return cached("uzh-week", f"{path} {y}-{w}", lambda: uzh_week(path, y, w),
                          use_cache and monday + datetime.timedelta(days=7) <= TODAY)
        except Exception as e:
            failures.append(f"week {mensa} {y}-W{w:02}: {e!r}")
            return []

    todo = {}
    jobs = [(m, p, mon) for m, p in UZH_PATHS.items() for mon in mondays]
    for (mensa, _, _), items in zip(jobs, pool.map(week, jobs)):
        for it in items:
            if clean(it["name"]) and str(since) <= it["date"] <= str(TODAY):  # a few entries have no name
                slug = re.sub(r"/[\d-]+$", "", it["url"])
                k = (mensa, it["date"], slug, clean(it["name"]).lower())
                # Re-imported duplicates have an odd URL date (2025-03-4); prefer the regular one.
                if k not in todo or not todo[k]["url"].endswith(it["date"]) and it["url"].endswith(it["date"]):
                    todo[k] = it
    regular = {(k[0], k[1], k[2]) for k, it in todo.items() if it["url"].endswith(it["date"])}
    todo = {k: it for k, it in todo.items() if it["url"].endswith(it["date"]) or k[:3] not in regular}
    print(f"UZH: {len(jobs)} weeks, {len(todo)} dishes", flush=True)

    done = [0]

    def dish(kv):
        (mensa, *_), it = kv
        done[0] += 1
        if done[0] % 200 == 0:
            print(f"  dish {done[0]}/{len(todo)}, {len(failures)} failures", flush=True)
        plain = uzh_meal(mensa, it, None, "failed")
        old = stored.get(rec_key(plain))
        age = (TODAY - datetime.date.fromisoformat(it["date"])).days
        if old and not old.get("detail") and (age > 1 and old.get("kcal") is not None or age > 6):
            return old  # final: no need to load the page again
        try:
            return uzh_meal(mensa, it, cached("uzh-dish", it["url"], lambda: uzh_dish(it["url"]), use_cache and age > 1), None)
        except urllib.error.HTTPError as e:
            failures.append(f"dish {it['url']}: {e!r}")
            return uzh_meal(mensa, it, None, "missing") if e.code == 404 else plain
        except Exception as e:
            failures.append(f"dish {it['url']}: {e!r}")
            return plain

    return list(pool.map(dish, todo.items()))


# ---------- storage ----------

def rec_key(r):
    return r["mensa"], r["date"], r["time"], r["line"], r["name"]


def load():
    recs = {}
    for p in sorted(HIST.glob("*.jsonl")):
        with p.open(encoding="utf-8") as f:
            for l in f:
                r = json.loads(l)
                recs[rec_key(r)] = r
    return recs


def slim(r):
    num = lambda v: round(v, 2) if isinstance(v, float) and not v.is_integer() else int(v) if isinstance(v, float) else v
    return {k: num(r[k]) for k in FIELDS if r.get(k) not in (None, "", [])}


def merge(new):
    """Each (mensa, date) in `new` replaces the stored one; dates the source no longer lists are kept."""
    recs = load()
    days = {(r["mensa"], r["date"]) for r in new}
    kept = {k: r for k, r in recs.items() if k[:2] not in days}
    for r in map(slim, new):
        assert r["date"] <= str(TODAY)
        k, old = rec_key(r), recs.get(rec_key(r))
        if r.get("detail") and old and not old.get("detail"):
            r = old  # the page failed this time: keep what we have
        if k in kept and kept[k].get("kcal") is not None and r.get("kcal") is None:
            continue
        kept[k] = r
    files = {}
    for k in sorted(kept):
        r = kept[k]
        slug = re.sub(r"[^a-z0-9]+", "-", r["mensa"].lower()).strip("-")
        files.setdefault(f"{slug}-{r['date'][:4]}.jsonl", []).append(
            json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
    HIST.mkdir(exist_ok=True)
    for name, lines in files.items():
        p, text = HIST / name, "".join(lines)
        if not p.exists() or p.read_text(encoding="utf-8") != text:
            tmp = p.with_suffix(".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(p)
    print(f"{len(new)} fetched, {len(recs)} -> {len(kept)} stored")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--backfill", nargs="?", const="all", choices=["all", "eth", "uzh"])
    g.add_argument("--update", action="store_true")
    a = ap.parse_args()
    start = TODAY - datetime.timedelta(days=14)
    errors = 0
    if a.update or a.backfill in ("all", "eth"):
        try:
            merge(eth(start if a.update else datetime.date(2010, 1, 1), not a.update))
        except Exception as e:
            errors += 1
            print("ETH failed:", repr(e), file=sys.stderr)
    if a.update or a.backfill in ("all", "uzh"):
        try:
            merge(uzh(start if a.update else UZH_START, not a.update, load() if a.update else {}))
        except Exception as e:
            errors += 1
            print("UZH failed:", repr(e), file=sys.stderr)
    CACHE.mkdir(exist_ok=True)
    (CACHE / "failures.txt").write_text("\n".join(failures) + "\n")
    print(f"{len(failures)} failed items", *failures[:20], sep="\n  ")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
