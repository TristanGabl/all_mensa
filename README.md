# All Mensa

Today's menus for ETH Polymensa, UZH Untere Mensa and UZH Obere Mensa on one page.

A GitHub Action (`.github/workflows/update.yml`) runs `scripts/fetch.py` a few times a day and deploys the page to GitHub Pages.

Local preview: `python3 scripts/fetch.py && python3 -m http.server`

Nutrition statistics: `python3 scripts/stats.py --mensa polymensa --kind garden` (see `--help`), or `stats.html`.
Meal history: `python3 scripts/history.py --update`.
