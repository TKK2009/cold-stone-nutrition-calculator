#!/usr/bin/env python3
"""
Parse Cold Stone Creamery nutrition PDFs into clean CSVs.

Inputs  (data/):
    bases.pdf   - ice cream / sorbet / frozen dessert flavors, 4 size rows each
    mixins.pdf  - mix-ins grouped by category (Candy, Fruit, Nuts, ...)

Outputs (data/):
    bases_clean.csv   - one row per flavor x size
    mixins_clean.csv  - one row per mix-in, with its category

PDF library: pdfplumber.
    Why: these are text-based (not scanned) nutrition tables whose columns are
    perfectly aligned on stable x-coordinates. pdfplumber exposes every word's
    (x0, x1, top) box, which lets us assign each number to a column by GEOMETRY
    instead of by fragile whitespace splitting. That geometry is exactly what
    defuses the "merged number" failure mode (e.g. an extractor emitting "9081"
    where "90" and "81" belong to two different columns) and also separates a
    multi-line flavor name that happens to share a text line with a data row.
    pdfplumber is also pure-Python (no Java like tabula, no Ghostscript/OpenCV
    like camelot), so it drops cleanly into the existing venv.
"""

from __future__ import annotations

import os
import re
import sys
from collections import defaultdict

import pandas as pd
import pdfplumber

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DATA = os.path.join(ROOT, "data")

BASES_PDF = os.path.join(DATA, "bases.pdf")
MIXINS_PDF = os.path.join(DATA, "mixins.pdf")
BASES_CSV = os.path.join(DATA, "bases_clean.csv")
MIXINS_CSV = os.path.join(DATA, "mixins_clean.csv")

# ---------------------------------------------------------------------------
# Column geometry (x0 of each value column), measured from the PDFs themselves.
# Columns are ~25px apart and value tokens are left-aligned, so "nearest center"
# on a token's x0 assigns it unambiguously -- and reveals merges/gaps.
# ---------------------------------------------------------------------------

# bases: everything to the LEFT of this x is the flavor-name column.
BASES_NAME_MAX_X = 212
BASES_WEIGHT_X = 219
BASES_NUM_COLS = {  # 11 nutrient columns that follow the size label
    "calories": 302,
    "total_fat_g": 331,
    "saturated_fat_g": 356,
    "trans_fat_g": 381,
    "cholesterol_mg": 407,
    "sodium_mg": 431,
    "total_carbohydrate_g": 457,
    "dietary_fiber_g": 483,
    "sugars_g": 508,
    "added_sugars_g": 533,
    "protein_g": 561,
}

MIXINS_NAME_MAX_X = 215
MIXINS_WEIGHT_X = 240
MIXINS_NUM_COLS = {  # 11 nutrient columns
    "calories": 300,
    "calories_from_fat": 326,
    "total_fat_g": 352,
    "saturated_fat_g": 377,
    "trans_fat_g": 402,
    "cholesterol_mg": 429,
    "sodium_mg": 451,
    "total_carbohydrate_g": 477,
    "dietary_fiber_g": 505,
    "sugars_g": 529,
    "protein_g": 555,
}

SIZE_CANON = {
    "kids": "Kids",
    "like it": "Like It",
    "love it": "Love It",
    "gotta have it": "Gotta Have It",
}
SIZE_ORDER = ["Kids", "Like It", "Love It", "Gotta Have It"]
SIZE_WEIGHT = {"Kids": 85, "Like It": 142, "Love It": 227, "Gotta Have It": 340}

BASE_TYPES = {"Ice Cream", "Sorbet", "Frozen Dessert"}
MIX_CATEGORIES = ["Candy", "Other Mix-ins", "Fruit", "Nuts", "Toppings", "Waffle Products"]

NUM_RE = re.compile(r"^\d+(?:\.\d+)?$")


# ---------------------------------------------------------------------------
# Manual corrections registry (AUDIT TRAIL)
# ---------------------------------------------------------------------------
# Every entry here is a deliberate, human-approved override of a value that was
# faithfully extracted from the source PDF but is wrong IN THE SOURCE. Nothing is
# changed silently: each correction is applied by apply_corrections(), which
# verifies the cell still holds the documented `original` before overwriting it
# (so if the upstream PDF is ever fixed/changed, the override is skipped and
# reported instead of clobbering new data), and every applied change is printed
# in the run summary. To revert a correction, delete its entry here.
#
# Schema per entry:
#   dataset  : "bases" | "mixins"
#   match    : dict of column->value uniquely identifying the target row
#   column   : the column whose value is being corrected
#   original : the exact value currently extracted from the PDF (guard)
#   corrected: the value to write instead
#   reason   : why this is a high-confidence correction
CORRECTIONS = [
    {
        "dataset": "bases",
        "match": {"flavor": "Boo Batter Ice Cream", "size": "Gotta Have It"},
        "column": "total_carbohydrate_g",
        "original": 15,
        "corrected": 105,
        "reason": (
            "Source PDF typo. total_carbohydrate scales 26 -> 44 -> 70 across "
            "Kids/Like It/Love It; Gotta Have It (340g) printed as 15, which is "
            "impossible (sugars=83 > carb=15). 105 continues the same proportion "
            "(~1.5x Love It's 70, matching the 227g->340g size step) and restores "
            "sugars (83) <= total_carb (105)."
        ),
    },
]


def apply_corrections(df, dataset):
    """
    Apply CORRECTIONS for `dataset` to DataFrame `df` in place.

    Returns a list of human-readable log strings: one per correction that was
    applied, skipped (guard mismatch), or unmatched (row not found). The caller
    prints these so corrections are always visible and auditable.
    """
    log = []
    for c in CORRECTIONS:
        if c["dataset"] != dataset:
            continue
        mask = pd.Series(True, index=df.index)
        for col, val in c["match"].items():
            mask &= (df[col].astype(str) == str(val))
        idx = df.index[mask]
        ident = ", ".join(f"{k}={v}" for k, v in c["match"].items())
        if len(idx) == 0:
            log.append(f"UNMATCHED ({ident}): no row found -- correction NOT applied")
            continue
        if len(idx) > 1:
            log.append(f"AMBIGUOUS ({ident}): {len(idx)} rows matched -- correction NOT applied")
            continue
        i = idx[0]
        cur = df.at[i, c["column"]]
        if pd.isna(cur) or float(cur) != float(c["original"]):
            log.append(
                f"SKIPPED ({ident}) {c['column']}: expected original {c['original']} "
                f"but found {cur} -- source may have changed; correction NOT applied"
            )
            continue
        df.at[i, c["column"]] = c["corrected"]
        log.append(
            f"APPLIED ({ident}) {c['column']}: {c['original']} -> {c['corrected']}  "
            f"[{c['reason']}]"
        )
    return log


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------

def cluster_rows(words, tol=4):
    """Group words into visual rows by their 'top', merging tops within `tol`px."""
    by_top = defaultdict(list)
    for w in words:
        by_top[round(w["top"])].append(w)
    tops = sorted(by_top)
    rows, group = [], []
    for t in tops:
        if group and t - group[-1] > tol:
            rows.append([w for tt in group for w in by_top[tt]])
            group = []
        group.append(t)
    if group:
        rows.append([w for tt in group for w in by_top[tt]])
    return [sorted(r, key=lambda w: w["x0"]) for r in rows]


def split_merged(text, x0, x1, centers):
    """
    Recover a token in which two (or more) adjacent column values were fused with
    no separating space (e.g. "9081" -> ["90", "81"]).

    We linearly interpolate each character's x-position across the token's box and
    assign every digit to the nearest target column center, then read the digits
    back out per column. Pure digits only -- a decimal token is never a merge.

    Returns {center_x: "value"} for whichever centers received digits.
    """
    if "." in text or not text.isdigit() or len(text) < 2:
        return None
    n = len(text)
    step = (x1 - x0) / n
    buckets = defaultdict(list)
    for i, ch in enumerate(text):
        cx = x0 + step * (i + 0.5)
        nearest = min(centers, key=lambda c: abs(c - cx))
        buckets[nearest].append(ch)
    if len(buckets) < 2:
        return None  # didn't actually straddle two columns
    return {c: "".join(ds) for c, ds in buckets.items()}


def to_number(tok):
    return int(tok) if NUM_RE.match(tok) and "." not in tok else float(tok)


def assign_to_columns(value_words, col_centers, flags, label):
    """
    Assign value tokens to named columns by nearest x0 center, repairing merged
    tokens via split_merged(). Returns {col_name: number_or_None}.
    Any anomaly (merge repair, gap, collision) is appended to `flags`.
    """
    names = list(col_centers.keys())
    centers = [col_centers[n] for n in names]
    slot = {n: None for n in names}

    for w in value_words:
        txt = w["text"]
        # nearest column for this token
        ci = min(range(len(centers)), key=lambda i: abs(centers[i] - w["x0"]))
        if slot[names[ci]] is None:
            slot[names[ci]] = txt
            continue
        # collision -> this token may be a fused pair spanning two columns
        rep = split_merged(txt, w["x0"], w["x1"], centers)
        if rep:
            flags.append(f"{label}: repaired merged token '{txt}' -> {rep}")
            for c, v in rep.items():
                cn = names[centers.index(c)]
                if slot[cn] is None:
                    slot[cn] = v
        else:
            flags.append(f"{label}: extra token '{txt}' near column '{names[ci]}'")

    # Second pass: any single token that landed in one column while a neighbor is
    # empty AND the token is too wide for one cell -> attempt a geometric split.
    for w in value_words:
        rep = split_merged(w["text"], w["x0"], w["x1"], centers)
        if not rep:
            continue
        touched = [names[centers.index(c)] for c in rep]
        if len(touched) >= 2 and any(slot[t] is None for t in touched):
            # only fill holes; don't clobber good values
            for c, v in rep.items():
                cn = names[centers.index(c)]
                if slot[cn] is None:
                    slot[cn] = v
                    flags.append(f"{label}: split wide token '{w['text']}' into column '{cn}'={v}")

    missing = [n for n in names if slot[n] is None]
    if missing:
        flags.append(f"{label}: missing value(s) for column(s) {missing}")

    return {n: (to_number(v) if v is not None else None) for n, v in slot.items()}


# ---------------------------------------------------------------------------
# Bases
# ---------------------------------------------------------------------------

def parse_bases():
    records = []
    flags = []
    current_type = None

    with pdfplumber.open(BASES_PDF) as pdf:
        for page in pdf.pages:
            rows = cluster_rows(page.extract_words())

            data_rows = []   # (top, size, name_words_on_this_line, value_words, weight_word)
            name_frags = []  # (top, text)

            for row in rows:
                name_words = [w for w in row if w["x0"] < BASES_NAME_MAX_X]
                data_words = [w for w in row if w["x0"] >= BASES_NAME_MAX_X]

                # Is there a data row hiding in the table zone?
                nums = [w for w in data_words if NUM_RE.match(w["text"])]
                size_words = [w for w in data_words if not NUM_RE.match(w["text"])]
                size_txt = " ".join(w["text"].replace("®", "") for w in size_words).strip().lower()

                top = min(w["top"] for w in row)

                if nums and size_txt in SIZE_CANON:
                    weight_word = min(nums, key=lambda w: w["x0"])      # serving weight col
                    value_words = [w for w in nums if w is not weight_word]
                    data_rows.append((top, SIZE_CANON[size_txt], value_words, weight_word))

                # Name-zone text (may co-exist with a data row on the same line)
                if name_words:
                    txt = " ".join(w["text"] for w in name_words).strip()
                    name_frags.append((top, txt))

            # Section type headers ("Ice Cream" / "Sorbet" / "Frozen Dessert")
            kept_frags = []
            for top, txt in name_frags:
                if txt in BASE_TYPES:
                    current_type = txt
                else:
                    kept_frags.append((top, txt))

            # Group this page's data rows into flavors (new flavor at each "Kids").
            groups = []
            cur = []
            for dr in sorted(data_rows, key=lambda d: d[0]):
                if dr[1] == "Kids" and cur:
                    groups.append(cur)
                    cur = []
                cur.append(dr)
            if cur:
                groups.append(cur)

            # Attach a flavor name to each group by y-containment; emit one record
            # per size row.
            for g in groups:
                top_lo = min(d[0] for d in g)
                top_hi = max(d[0] for d in g)
                frag = [t for (ftop, t) in sorted(kept_frags) if top_lo - 6 <= ftop <= top_hi + 2]
                flavor = " ".join(frag).strip() or "(UNKNOWN)"
                gtype = current_type

                for (top, size, value_words, weight_word) in g:
                    label = f"[base] {flavor} / {size}"
                    vals = assign_to_columns(value_words, BASES_NUM_COLS, flags, label)
                    rec = {
                        "type": gtype,
                        "flavor": flavor,
                        "size": size,
                        "serving_weight_g": to_number(weight_word["text"]),
                    }
                    rec.update(vals)
                    records.append(rec)

    cols = ["type", "flavor", "size", "serving_weight_g"] + list(BASES_NUM_COLS)
    df = pd.DataFrame(records, columns=cols)
    df["size"] = pd.Categorical(df["size"], categories=SIZE_ORDER, ordered=True)
    df = df.sort_values(["flavor", "size"]).reset_index(drop=True)
    return df, flags


# ---------------------------------------------------------------------------
# Mix-ins
# ---------------------------------------------------------------------------

def parse_mixins():
    records = []
    flags = []
    category = None

    with pdfplumber.open(MIXINS_PDF) as pdf:
        for page in pdf.pages:
            rows = cluster_rows(page.extract_words())
            for row in rows:
                joined = " ".join(w["text"] for w in row).strip()
                if joined in MIX_CATEGORIES:
                    category = joined
                    continue

                name_words = [w for w in row if w["x0"] < MIXINS_NAME_MAX_X
                              and not NUM_RE.match(w["text"])]
                data_words = [w for w in row if w["x0"] >= MIXINS_NAME_MAX_X
                              or NUM_RE.match(w["text"])]

                nums = [w for w in data_words if NUM_RE.match(w["text"])]
                if len(nums) < 5:
                    continue  # not an item row (e.g. stray header fragment)

                item = " ".join(w["text"] for w in name_words).strip()

                # serving note like "(2 cookies)" / "(1/2 cookie)"
                note_words = [w for w in data_words
                              if "(" in w["text"] or ")" in w["text"] or "/" in w["text"]]
                serving_note = ""
                if note_words:
                    serving_note = " ".join(w["text"] for w in sorted(note_words, key=lambda w: w["x0"]))
                    serving_note = serving_note.strip("() ")

                weight_word = min(nums, key=lambda w: w["x0"])
                value_words = [w for w in nums if w is not weight_word]

                label = f"[mixin] {category} / {item}"
                vals = assign_to_columns(value_words, MIXINS_NUM_COLS, flags, label)
                rec = {
                    "category": category,
                    "item": item,
                    "serving_weight_g": to_number(weight_word["text"]),
                    "serving_note": serving_note,
                }
                rec.update(vals)
                records.append(rec)

    cols = ["category", "item", "serving_weight_g", "serving_note"] + list(MIXINS_NUM_COLS)
    df = pd.DataFrame(records, columns=cols)
    df = df.sort_values(["category", "item"]).reset_index(drop=True)
    return df, flags


# ---------------------------------------------------------------------------
# Validation -- sanity checks that would expose a bad/merged value
# ---------------------------------------------------------------------------

def sanity_check_base_row(r):
    issues = []
    g = lambda k: r[k] if pd.notna(r[k]) else None
    if g("saturated_fat_g") is not None and g("total_fat_g") is not None and r["saturated_fat_g"] > r["total_fat_g"] + 0.5:
        issues.append("sat_fat > total_fat")
    if g("added_sugars_g") is not None and g("sugars_g") is not None and r["added_sugars_g"] > r["sugars_g"] + 0.5:
        issues.append("added_sugars > sugars")
    if g("dietary_fiber_g") is not None and g("total_carbohydrate_g") is not None and r["dietary_fiber_g"] > r["total_carbohydrate_g"]:
        issues.append("fiber > total_carb")
    if g("sugars_g") is not None and g("total_carbohydrate_g") is not None and r["sugars_g"] > r["total_carbohydrate_g"] + 0.5:
        issues.append("sugars > total_carb")
    if g("trans_fat_g") is not None and r["trans_fat_g"] > 5:
        issues.append("trans_fat implausibly high")
    if g("calories") is not None and not (40 <= r["calories"] <= 1500):
        issues.append("calories out of range")
    if g("serving_weight_g") is not None and r["serving_weight_g"] != SIZE_WEIGHT.get(r["size"]):
        issues.append(f"serving_weight {r['serving_weight_g']} != expected {SIZE_WEIGHT.get(r['size'])} for {r['size']}")
    return issues


def sanity_check_mixin_row(r):
    issues = []
    g = lambda k: r[k] if pd.notna(r[k]) else None
    if g("saturated_fat_g") is not None and g("total_fat_g") is not None and r["saturated_fat_g"] > r["total_fat_g"] + 0.5:
        issues.append("sat_fat > total_fat")
    if g("dietary_fiber_g") is not None and g("total_carbohydrate_g") is not None and r["dietary_fiber_g"] > r["total_carbohydrate_g"]:
        issues.append("fiber > total_carb")
    if g("sugars_g") is not None and g("total_carbohydrate_g") is not None and r["sugars_g"] > r["total_carbohydrate_g"] + 0.5:
        issues.append("sugars > total_carb")
    if g("calories_from_fat") is not None and g("calories") is not None and r["calories_from_fat"] > r["calories"] + 0.5:
        issues.append("calories_from_fat > calories")
    if g("trans_fat_g") is not None and r["trans_fat_g"] > 5:
        issues.append("trans_fat implausibly high")
    if g("calories") is not None and not (0 <= r["calories"] <= 600):
        issues.append("calories out of range")
    for c in MIXINS_NUM_COLS:
        if g(c) is None:
            issues.append(f"missing {c}")
    return issues


# ---------------------------------------------------------------------------
# Self-test for the merge repair (demonstrates the "9081" requirement)
# ---------------------------------------------------------------------------

def selftest_merge():
    # Two columns whose value tokens normally sit at x0=431 (sodium) and x0=457
    # (total_carb). Simulate the extractor fusing "90" and "81" into "9081" as a
    # single word that spans both column positions.
    centers = [431, 457]
    rep = split_merged("9081", x0=431, x1=465, centers=centers)
    ok1 = rep == {431: "90", 457: "81"}
    rep2 = split_merged("5031", x0=406, x1=440, centers=[407, 431])
    ok2 = rep2 == {407: "50", 431: "31"}
    return ok1 and ok2, rep, rep2


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    for pth in (BASES_PDF, MIXINS_PDF):
        with open(pth, "rb") as fh:
            if fh.read(5) != b"%PDF-":
                sys.exit(f"ERROR: {pth} is not a real PDF (bad magic bytes).")

    bases_df, base_flags = parse_bases()
    mix_df, mix_flags = parse_mixins()

    # Apply documented manual corrections (see CORRECTIONS registry) BEFORE
    # writing the CSVs, so the on-disk data is corrected but the change stays
    # fully auditable via the registry + the summary log below.
    correction_log = apply_corrections(bases_df, "bases") + apply_corrections(mix_df, "mixins")

    bases_df.to_csv(BASES_CSV, index=False)
    mix_df.to_csv(MIXINS_CSV, index=False)

    # ---- Summary ---------------------------------------------------------
    line = "=" * 72
    print(line)
    print("SUMMARY")
    print(line)

    print(f"\nWrote {os.path.relpath(BASES_CSV, ROOT)}  ({len(bases_df)} rows)")
    print(f"Wrote {os.path.relpath(MIXINS_CSV, ROOT)}  ({len(mix_df)} rows)")

    # Manual corrections (auditable overrides of source-data errors)
    print(f"\nMANUAL CORRECTIONS: {len(correction_log)}")
    for entry in correction_log:
        print(f"   - {entry}")

    # Bases: flavors & sizes
    flavors = bases_df.groupby("flavor")
    print(f"\nBASES: {bases_df['flavor'].nunique()} flavors, {len(bases_df)} flavor-size rows")
    by_type = bases_df.drop_duplicates("flavor")["type"].value_counts()
    for t, n in by_type.items():
        print(f"   {t}: {n} flavors")
    sizes_each = flavors["size"].nunique()
    full = (sizes_each == 4).sum()
    print(f"   {full}/{bases_df['flavor'].nunique()} flavors have all 4 sizes")
    bad_sizes = sizes_each[sizes_each != 4]
    for fl, n in bad_sizes.items():
        have = sorted(bases_df.loc[bases_df.flavor == fl, "size"].astype(str))
        print(f"   !! {fl}: {n} size(s) -> {have}")

    # Mixins per category
    print(f"\nMIX-INS: {len(mix_df)} items across {mix_df['category'].nunique()} categories")
    for cat in MIX_CATEGORIES:
        print(f"   {cat}: {(mix_df['category'] == cat).sum()}")
    if mix_df["category"].isna().any():
        print(f"   !! {mix_df['category'].isna().sum()} items with NO category")

    # Extraction-level flags (merge repairs, gaps)
    all_flags = base_flags + mix_flags
    print(f"\nEXTRACTION NOTES: {len(all_flags)}")
    for f in all_flags:
        print(f"   - {f}")

    # Row-level sanity review
    print("\nSUSPICIOUS ROWS (please review):")
    n_sus = 0
    for _, r in bases_df.iterrows():
        iss = sanity_check_base_row(r)
        if iss:
            n_sus += 1
            print(f"   [base] {r['flavor']} / {r['size']}: {'; '.join(iss)}")
    for _, r in mix_df.iterrows():
        iss = sanity_check_mixin_row(r)
        if iss:
            n_sus += 1
            print(f"   [mixin] {r['category']} / {r['item']}: {'; '.join(iss)}")
    if n_sus == 0:
        print("   none -- all rows passed sanity checks.")

    # Merge-repair self-test
    ok, rep, rep2 = selftest_merge()
    print(f"\nMERGE-REPAIR SELF-TEST: {'PASS' if ok else 'FAIL'}  "
          f"('9081'->{rep}, '5031'->{rep2})")
    print(line)


if __name__ == "__main__":
    main()
