# 🍦 Cold Stone Nutrition Calculator

A Streamlit web app for building custom Cold Stone Creamery ice cream creations and
seeing their full nutrition — or working the other way around and **discovering**
creations that match your goals (less sugar, fewer calories, more protein).

The nutrition numbers come from Cold Stone's **official published nutrition PDFs**,
parsed and cleaned into structured data the app reads at runtime.

---

## What it does

You build a creation from four parts:

- a **base** flavor (ice cream, sorbet, or frozen dessert),
- a **size** (Kids · Like It · Love It · Gotta Have It),
- one **container** (a cup, or one of the cones/bowls), and
- any number of **mix-ins** (candy, fruit, nuts, toppings, …).

The app sums the full nutrition of the whole creation — calories, total/saturated/
trans fat, cholesterol, sodium, carbohydrate, fiber, sugars, added sugars, and
protein.

## Two modes

### 1. "I know what I want" — build and see
Pick a flavor, size, container, and mix-ins, and instantly see the creation's
nutrition. Underneath, the app also offers a few **healthier directions** tailored to
*your* creation — e.g. swapping in a No-Sugar-Added base, replacing your highest-sugar
mix-in with a lighter one from the same category, or switching a cone for a cup —
each shown honestly with the calories and sugar it saves (no rankings, no single
"health score"). A **"Build a healthier version"** button carries your creation
straight into Explore mode as a starting point.

### 2. "Explore creations" — find by goals
Set any combination of optional goals — flavors or mix-ins you're interested in, a
container preference, and **Sugar / Calorie / Protein levels** (or exact numeric
limits) — and the app searches realistic creations and returns ones that match. If
nothing matches, it tells you which filter was the tightest so you know what to relax.

## Where the data comes from

All nutrition values are extracted from Cold Stone's **official published nutrition
information PDFs** (the ice cream / sorbet / frozen dessert sheet and the mix-ins /
waffle products sheet). `scripts/parse_nutrition.py` reads those PDFs with
`pdfplumber`, repairs extraction quirks, validates the result, and writes the clean
`data/bases_clean.csv` and `data/mixins_clean.csv` that the app loads. That parsing is
an **offline build step** — the deployed app only reads the finished CSVs.

## A few design decisions worth knowing

- **Sugar levels use absolute health standards, not menu-relative ones.**
  Low = under 30 g, Medium = 30–60 g, High = over 60 g. "Low sugar" should mean low
  by a real-world health yardstick — not merely "less sugar than the average sundae."
  Ice cream is sugary across the board, so a relative cutoff would have labeled
  genuinely high-sugar creations as "low."

- **Calorie and protein levels are menu-relative percentiles.** Unlike sugar, "light"
  calories or "higher" protein only mean something *relative to what Cold Stone
  actually offers*. These cutoffs were computed once from the realistic creation
  distribution and then frozen as fixed numbers: Calories — Light ≤ 500, Moderate
  500–750, Indulgent ≥ 750; Protein — Lower ≤ 5 g, Moderate 5–9 g, Higher ≥ 9 g.

- **A cone is a container, not a mix-in.** You pick exactly one container (a cup adds
  zero nutrition), separate from the many mix-ins you can pile on. The source PDF
  lumps cones and waffle chips together, but conceptually a cone is single-select and
  mutually exclusive — so that distinction lives in the app, while the CSV stays a
  faithful copy of the source.

- **All nutrition math lives in the engine.** `scripts/calculator.py` is the single
  source of truth for computing a creation's nutrition; the web layer only collects
  choices and displays results. Each mix-in counts as one standard serving (the
  serving weight listed in the data).

- **Source errors are corrected transparently.** One value in the official PDF is a
  clear typo (Boo Batter's total carbohydrate). It's fixed via an auditable
  corrections registry that records the original value, the new value, and the
  reason — never silently.

---

## Project structure

```
coldstone-nutrition/
├── app.py                 # Streamlit entry point
├── requirements.txt
├── data/
│   ├── bases_clean.csv    # cleaned base-flavor nutrition (read at runtime)
│   ├── mixins_clean.csv   # cleaned mix-in nutrition (read at runtime)
│   ├── bases.pdf          # source PDF
│   └── mixins.pdf         # source PDF
└── scripts/
    ├── calculator.py      # nutrition engine (all the math)
    ├── suggestions.py     # "healthier directions" logic
    ├── explore.py         # goal-based search
    ├── parse_nutrition.py # offline: PDFs → clean CSVs
    └── validate_csvs.py   # offline: sanity-checks the CSVs
```

## Run it locally

```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
streamlit run app.py
```

Then open the URL Streamlit prints (default http://localhost:8501).

## Deploy (Streamlit Community Cloud)

Push this project to a GitHub repo (with `app.py` at the repo root), then point
Streamlit Community Cloud at it with **Main file path = `app.py`**. The CSVs are
committed, so no extra setup or secrets are required.

---

## Disclaimer

This is an unofficial tool and is **not affiliated with or endorsed by Cold Stone
Creamery**. Nutrition values are derived from Cold Stone's published nutrition PDFs
and may differ from in-store figures or change over time. Don't rely on it for medical
or strict dietary needs — verify against official sources.
