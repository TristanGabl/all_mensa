#!/usr/bin/env python3
"""Fetch today's menus and write data/menu.json (run by GitHub Actions)."""
import json, re, datetime, urllib.request
from zoneinfo import ZoneInfo

TODAY = datetime.datetime.now(ZoneInfo("Europe/Zurich")).date()
UA = {"User-Agent": "Mozilla/5.0 (all_mensa)"}


def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return r.read().decode("utf-8")


# Same names as in stats.json. ETH: per 100 g, "energy-outdated" is kcal, no fiber. UZH: per serving.
ETH_NUTRIENTS = {"kcal": "energy-outdated", "protein": "protein", "fat": "fat", "carbs": "carbohydrates"}
UZH_NUTRIENTS = {"kcal": "energy", "protein": "protein", "fiber": "fibers", "fat": "fat", "carbs": "carbohydrates"}


def add_comparison(mensa):
    """Give each meal its line key in stats.json and drop nutrition that is missing, a placeholder or a typo."""
    from history import norm_kind, norm_time
    from stats import LIMITS, is_dish
    lim = LIMITS["100g" if mensa["name"].startswith("ETH") else "serving"]
    for m in mensa["meals"]:
        n = m.get("nutrition") or {}
        weight, (lo, hi) = m.pop("serving_g", None), lim.get("serving_g", (0, 0))
        ok = is_dish(m) and n.get("kcal") and (weight is None or lo <= weight <= hi)
        m["nutrition"] = {k: v for k, v in n.items() if lim[k][0] <= v <= lim[k][1]} if ok else {}
        m["cell"] = f"{norm_time(m['time'])}|{norm_kind(mensa['name'], m['line'])}|"


def eth(facility_id, name, link):
    url = ("https://idapps.ethz.ch/cookpit-pub-services/v1/weeklyrotas?client-id=ethz-wcms"
           f"&lang=en&rs-first=0&rs-size=50&valid-after={TODAY - datetime.timedelta(days=7)}")
    meals = []
    for rota in json.loads(get(url))["weekly-rota-array"]:
        if rota["facility-id"] != facility_id or not (rota["valid-from"] <= str(TODAY) <= rota["valid-to"]):
            continue
        for day in rota["day-of-week-array"]:
            if day["day-of-week-code"] != TODAY.isoweekday():
                continue
            for oh in day.get("opening-hour-array", []):
                for mt in oh.get("meal-time-array", []):
                    for line in mt.get("line-array", []):
                        m = line.get("meal")
                        if not m or m.get("name") == "novalue":
                            continue
                        prices = {p["customer-group-desc-short"]: p["price"] for p in m.get("meal-price-array", [])}
                        meals.append({
                            "time": mt["name"], "line": line["name"], "name": m["name"],
                            "description": m.get("description", "").replace(" | ", ", "),
                            "tags": [c["desc"] for c in m.get("meal-class-array", [])],
                            "price": prices.get("stud."),
                            "nutrition": {n: float(m[k]) for n, k in ETH_NUTRIENTS.items() if m.get(k) not in (None, "")},
                            "image": m["image-url"] + "?client-id=ethz-wcms" if m.get("image-url") else None,
                        })
    # Drop buffet/dessert/bowl lines; within each meal time list VEGAN, GARDEN, HOME first.
    meals = [m for m in meals if not m["line"].lower().startswith(("hot & cold", "dessert", "poly-bowl"))]
    top = ["VEGAN", "GARDEN", "HOME"]
    rank = lambda m: next((i for i, t in enumerate(top) if m["line"].upper().startswith(t)), len(top))
    times = list(dict.fromkeys(m["time"] for m in meals))
    meals.sort(key=lambda m: (times.index(m["time"]), rank(m)))
    return {"name": name, "link": link, "meals": meals}


def dish_details(detail_url):
    """The weekly page has no prices/images; read them from the dish's detail page."""
    if not detail_url:
        return None, None, {}, None
    try:
        s = get(detail_url).replace('\\"', '"')
    except Exception:
        return None, None, {}, None
    m = re.search(r'"amount":"([\d.]+)","currency":"CHF","priceCategory":\{[^}]*"name":"Studierende"', s)
    img = re.search(r'"imageUrl":"(https://[^"]+)"', s)
    price = float(m.group(1)) if m and float(m.group(1)) > 0 else None  # 0.00 = price not set
    nutrition = {}
    for n, k in UZH_NUTRIENTS.items():
        x = re.search(r'"%s":\{"__typename":"MeasurementWeightBased"[^}]*"amount":([\d.]+)\}' % k, s)
        if x:
            nutrition[n] = float(x.group(1))
    w = re.search(r'"servingWeight":\{"__typename":"Measurement","amount":([\d.]+)', s)
    return price, img.group(1) if img else None, nutrition, float(w.group(1)) if w else None


def food2050(path, name, link, rename=None):
    raw = get(f"https://app.food2050.ch/de/zfv/universitat-zurich,{path}/menu/weekly")
    s = raw.replace('\\"', '"')
    meals, seen = [], set()
    # Split payload into per-day chunks, keep only today's.
    for chunk in s.split('"__typename":"OutletMenuCategoryCalendarRangeDay"')[1:]:
        d = re.search(r'"dateLocal":"(\d{4}-\d{2}-\d{2})', chunk)
        if not d or d.group(1) != str(TODAY):
            continue
        for item in chunk.split('"__typename":"OutletMenuItemDish"')[1:]:
            cat = re.search(r'"OutletMenuCategory","id":"[^"]*","name":"([^"]*)"', item)
            nm = re.search(r'"name":"((?:[^"\\]|\\.)*)","description":"((?:[^"\\]|\\.)*)"', item)
            if not nm:
                continue
            url = re.search(r'"detailUrl":"[^"]*,([^",/]+)/\d{4}-\d{2}-\d{2}', item)
            line = cat.group(1) if cat else url.group(1).replace("-", " ") if url else ""
            key = (line, nm.group(1))
            if key in seen:
                continue
            seen.add(key)
            tags = ["Vegan"] if '"isVegan":true' in item else ["Vegetarian"] if '"isVegetarian":true' in item else []
            price, image, nutrition, weight = dish_details(url.group(0)[13:] if url else None)
            meals.append({
                "price": price, "image": image, "nutrition": nutrition, "serving_g": weight,
                "time": "Lunch", "line": (rename or {}).get(key[0].upper(), key[0].upper()), "name": json.loads(f'"{nm.group(1)}"').title(),
                "description": json.loads(f'"{nm.group(2)}"'), "tags": tags,
            })
    return {"name": name, "link": link, "meals": meals}


def safe(fn, *args):
    try:
        return fn(*args)
    except Exception as e:  # keep other mensas working if one source breaks
        return {"name": args[1], "link": args[2], "meals": [], "error": str(e)}


out = {
    "date": str(TODAY),
    "updated": datetime.datetime.now(ZoneInfo("Europe/Zurich")).isoformat(timespec="minutes"),
    "mensas": [
        safe(eth, 9, "ETH Polymensa",
             f"https://ethz.ch/en/campus/erleben/gastronomie-und-einkaufen/gastronomie/menueplaene/offerDay.html?date={TODAY}&id=9"),
        safe(food2050, "campus-zentrum/untere-mensa/mittagsverpflegung", "UZH Untere Mensa", "https://www.zfv.ch/de/essen-gehen/untere-mensa-uzh"),
        safe(food2050, "campus-zentrum/obere-mensa/lunch", "UZH Obere Mensa", "https://www.zfv.ch/de/essen-gehen/obere-mensa-uzh",
             {"MENU 1": "GARDEN", "MENU 2": "PASTA", "MENU 3": "BUTCHER", "MENU 4": "VOLL ANDERS"}),
        safe(food2050, "platte-14/platte-14/mittagsverpflegung", "UZH Platte 14", "https://www.zfv.ch/de/essen-gehen/platte-14"),
    ],
}
for mensa in out["mensas"]:
    try:
        add_comparison(mensa)
    except Exception as e:  # nutrition must never block the menu
        print("nutrition:", mensa["name"], e)
        for m in mensa["meals"]:
            m["nutrition"] = {}
with open("data/menu.json", "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=1)
for m in out["mensas"]:
    print(m["name"], len(m["meals"]), m.get("error", ""))
