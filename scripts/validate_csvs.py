#!/usr/bin/env python3
"""
Validation checks for the cleaned nutrition CSVs.

Bases (data/bases_clean.csv):
  B1. every flavor has exactly 4 sizes
  B2. calories strictly increase Kids -> Like It -> Love It -> Gotta Have It
  B3. sugars never exceed total carbohydrate

Mix-ins (data/mixins_clean.csv):
  M1. every row has a non-empty category and item name
  M2. no row where ALL nutrient values are zero or missing

Prints a clear PASS/FAIL per check and lists every failing row.
"""

import os
import sys

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASES_CSV = os.path.join(ROOT, "data", "bases_clean.csv")
MIXINS_CSV = os.path.join(ROOT, "data", "mixins_clean.csv")

SIZE_ORDER = ["Kids", "Like It", "Love It", "Gotta Have It"]

# Nutrient columns used by check M2 (everything except identity/serving fields).
MIXIN_NUTRIENTS = [
    "calories", "calories_from_fat", "total_fat_g", "saturated_fat_g",
    "trans_fat_g", "cholesterol_mg", "sodium_mg", "total_carbohydrate_g",
    "dietary_fiber_g", "sugars_g", "protein_g",
]

results = []  # (check_id, title, passed, [failure lines])


def record(check_id, title, failures):
    results.append((check_id, title, len(failures) == 0, failures))


# ---------------------------------------------------------------------------
# Bases checks
# ---------------------------------------------------------------------------

def check_bases(df):
    # B1: exactly 4 sizes per flavor (distinct, and all four expected ones)
    fails = []
    for flavor, g in df.groupby("flavor", sort=True):
        sizes = list(g["size"])
        distinct = set(sizes)
        if len(sizes) != 4 or distinct != set(SIZE_ORDER):
            fails.append(f"{flavor}: has {len(sizes)} row(s), sizes={sorted(distinct)}")
    record("B1", "Every flavor has exactly 4 sizes", fails)

    # B2: calories strictly increase across the size order
    fails = []
    for flavor, g in df.groupby("flavor", sort=True):
        g = g.set_index("size")
        if set(g.index) != set(SIZE_ORDER):
            continue  # B1 already flags incomplete flavors
        cals = [g.loc[s, "calories"] for s in SIZE_ORDER]
        increasing = all(cals[i] < cals[i + 1] for i in range(len(cals) - 1))
        if not increasing:
            seq = " -> ".join(f"{s}:{c}" for s, c in zip(SIZE_ORDER, cals))
            fails.append(f"{flavor}: {seq}")
    record("B2", "Calories increase Kids -> Gotta Have It for every flavor", fails)

    # B3: sugars <= total carbohydrate in every row
    fails = []
    bad = df[df["sugars_g"] > df["total_carbohydrate_g"]]
    for _, r in bad.iterrows():
        fails.append(f"{r['flavor']} / {r['size']}: sugars={r['sugars_g']} > "
                     f"total_carb={r['total_carbohydrate_g']}")
    record("B3", "Sugars never exceed total carbohydrate", fails)


# ---------------------------------------------------------------------------
# Mix-ins checks
# ---------------------------------------------------------------------------

def is_blank(v):
    return pd.isna(v) or (isinstance(v, str) and v.strip() == "")


def check_mixins(df):
    # M1: non-empty category and item
    fails = []
    for i, r in df.iterrows():
        missing = [c for c in ("category", "item") if is_blank(r[c])]
        if missing:
            fails.append(f"row {i}: missing {missing}  "
                         f"(category={r['category']!r}, item={r['item']!r})")
    record("M1", "Every row has a category and an item name", fails)

    # M2: not every nutrient zero/missing
    fails = []
    present = [c for c in MIXIN_NUTRIENTS if c in df.columns]
    for i, r in df.iterrows():
        vals = r[present]
        all_zero_or_missing = all(pd.isna(v) or float(v) == 0 for v in vals)
        if all_zero_or_missing:
            fails.append(f"row {i}: {r['category']} / {r['item']} -> all nutrients zero/missing")
    record("M2", "No row where all nutrient values are zero or missing", fails)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    bases = pd.read_csv(BASES_CSV)
    mixins = pd.read_csv(MIXINS_CSV)

    print("=" * 72)
    print(f"VALIDATION  (bases: {len(bases)} rows, mixins: {len(mixins)} rows)")
    print("=" * 72)

    check_bases(bases)
    check_mixins(mixins)

    for cid, title, passed, fails in results:
        status = "PASS" if passed else "FAIL"
        print(f"\n[{status}] {cid}: {title}")
        if fails:
            print(f"       {len(fails)} failing row(s):")
            for f in fails:
                print(f"         - {f}")

    n_fail = sum(1 for _, _, p, _ in results if not p)
    print("\n" + "=" * 72)
    print(f"OVERALL: {len(results) - n_fail}/{len(results)} checks passed"
          + ("" if n_fail == 0 else f"  ({n_fail} FAILED)"))
    print("=" * 72)
    sys.exit(1 if n_fail else 0)


if __name__ == "__main__":
    main()
