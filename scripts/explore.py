#!/usr/bin/env python3
"""
Explore / discovery mode for the Cold Stone calculator.

Given a user's (all-optional) goals -- flavors, mix-ins, container, and
sugar/calorie/protein levels or exact limits -- this finds creations that match.

It does NO nutrition math: it builds candidate creations, computes each via
calculate_creation() (the engine), and COMPARES the engine's totals to the
thresholds. The Streamlit layer renders the returned Match objects.

Public API:
    search(...) -> ExploreResult
"""

from __future__ import annotations

import itertools
from collections import defaultdict, deque
from dataclasses import dataclass, field

from calculator import (
    CONTAINER_ITEMS,
    CUP_NAME,
    calculate_creation,
    get_data,
)

# --- Level cutoffs -----------------------------------------------------------
# SUGAR uses ABSOLUTE health-standard cutoffs (fixed, not data-derived):
#   Low  -> value < 30      Medium -> 30 <= value <= 60      High -> value > 60
# Range form (low, high): low None -> v < high; high None -> v > low;
# both set -> low <= v <= high  (inclusive middle).  [see _range_pred]
SUGAR_LEVELS = {"Low": (None, 30), "Medium": (30, 60), "High": (60, None)}

# CALORIES and PROTEIN use RELATIVE, percentile-based cutoffs. These numbers were
# computed ONCE (2026-06-29) from the realistic creation menu -- ice cream +
# sorbet, sizes Like It + Love It, in a Cup, with 0-3 typical mix-ins (n=8066) --
# and then FROZEN as fixed thresholds. They are NOT recomputed against the user's
# filtered set; they describe where a creation sits on the whole menu.
#   Calories: p25 = 500, p75 = 750     Protein: p25 = 5 g, p75 = 9 g
# Tail bands are INCLUSIVE of the percentile boundary ("top 25% = at or above the
# 75th percentile"); the middle band is strict.  [see _pct_range_pred]
#   Light/Lower    -> value <= p25
#   Indulgent/Higher -> value >= p75
#   Moderate       -> p25 < value < p75
CALORIE_P25, CALORIE_P75 = 500, 750
PROTEIN_P25, PROTEIN_P75 = 5, 9
CALORIE_LEVELS = {"Light": (None, CALORIE_P25), "Moderate": (CALORIE_P25, CALORIE_P75),
                  "Indulgent": (CALORIE_P75, None)}
PROTEIN_LEVELS = {"Lower": (None, PROTEIN_P25), "Moderate": (PROTEIN_P25, PROTEIN_P75),
                  "Higher": (PROTEIN_P75, None)}

# Search-space controls (keep the sweep tractable).
DEFAULT_SIZES = ["Like It", "Love It"]   # no size input in explore mode
MAX_MIXINS = 3                            # combine at most this many at once
COMBO_CAP = 8                             # per mix-in count, sample at most this many combos
CANDIDATE_CAP = 2500                      # hard cap on engine evaluations per search


@dataclass
class Match:
    flavor: str
    size: str
    container: str
    mixins: list
    calories: float
    sugars: float
    protein: float

    def describe(self) -> str:
        text = f"{self.size} {self.flavor} in a {self.container}"
        if self.mixins:
            text += " with " + ", ".join(self.mixins)
        return text


@dataclass
class ExploreResult:
    matches: list = field(default_factory=list)
    total_candidates: int = 0     # size of the full grid
    evaluated: int = 0            # how many we actually computed (<= cap)
    sampled: bool = False         # True if we down-sampled the grid
    total_matches: int = 0        # matches found before trimming to `limit`
    suggestion: str = None        # set when there are no matches


# ---------------------------------------------------------------------------
# Filter predicates
# ---------------------------------------------------------------------------

def _range_pred(low, high, key):
    """Absolute-cutoff predicate (used for SUGAR): tails strict, middle inclusive."""
    if low is None:
        return lambda t: t[key] < high
    if high is None:
        return lambda t: t[key] > low
    return lambda t: low <= t[key] <= high


def _pct_range_pred(low, high, key):
    """Percentile-cutoff predicate (CALORIES/PROTEIN): tails inclusive, middle strict."""
    if low is None:
        return lambda t: t[key] <= high      # bottom band: at or below p25
    if high is None:
        return lambda t: t[key] >= low       # top band: at or above p75
    return lambda t: low < t[key] < high     # middle band, strict


def _build_filters(sugar_level, calorie_level, protein_level,
                   max_sugar, max_calories, min_protein):
    """
    Return a list of (label, predicate). An exact override REPLACES the level for
    that nutrient (max for sugar/calories, min for protein).
    """
    filters = []

    if max_sugar is not None:
        filters.append((f"sugar ≤ {max_sugar:g} g", lambda t: t["sugars_g"] <= max_sugar))
    elif sugar_level:
        filters.append((f"{sugar_level} sugar",
                        _range_pred(*SUGAR_LEVELS[sugar_level], "sugars_g")))

    if max_calories is not None:
        filters.append((f"calories ≤ {max_calories:g}", lambda t: t["calories"] <= max_calories))
    elif calorie_level:
        filters.append((f"{calorie_level} calories",
                        _pct_range_pred(*CALORIE_LEVELS[calorie_level], "calories")))

    if min_protein is not None:
        filters.append((f"protein ≥ {min_protein:g} g", lambda t: t["protein_g"] >= min_protein))
    elif protein_level:
        filters.append((f"{protein_level} protein",
                        _pct_range_pred(*PROTEIN_LEVELS[protein_level], "protein_g")))

    return filters


# ---------------------------------------------------------------------------
# Candidate construction
# ---------------------------------------------------------------------------

def _sample_combos(pool):
    """0..MAX_MIXINS mix-in combinations, sampled (even stride) to COMBO_CAP per count."""
    combos = [()]
    if not pool:
        return combos          # base-only when the user named no mix-ins
    for k in range(1, MAX_MIXINS + 1):
        ck = list(itertools.combinations(pool, k))
        if len(ck) > COMBO_CAP:
            step = len(ck) / COMBO_CAP
            ck = [ck[int(i * step)] for i in range(COMBO_CAP)]
        combos.extend(ck)
    return combos


def _diverse_pick(matches, limit):
    """Pick up to `limit` matches, round-robin across distinct flavors."""
    by_flavor, order = defaultdict(list), []
    for m in matches:
        if m.flavor not in by_flavor:
            order.append(m.flavor)
        by_flavor[m.flavor].append(m)
    queues = [deque(by_flavor[f]) for f in order]
    picked = []
    while len(picked) < limit and any(queues):
        for q in queues:
            if q:
                picked.append(q.popleft())
                if len(picked) >= limit:
                    break
    return picked


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def search(flavors=None, mixins=None, container="Any",
           sugar_level=None, calorie_level=None, protein_level=None,
           max_sugar=None, max_calories=None, min_protein=None,
           limit=10):
    """
    Find up to `limit` creations matching the active goals. All args optional.
    Levels are strings (e.g. "Low") or None; exact overrides are numbers or None.
    """
    data = get_data()

    flavors = list(flavors) if flavors else list(data.bases["flavor"].unique())
    sizes = DEFAULT_SIZES
    containers = [container] if container and container != "Any" else [CUP_NAME] + CONTAINER_ITEMS
    combos = _sample_combos(list(mixins) if mixins else [])

    filters = _build_filters(sugar_level, calorie_level, protein_level,
                             max_sugar, max_calories, min_protein)

    total = len(flavors) * len(sizes) * len(containers) * len(combos)
    grid = itertools.product(flavors, sizes, containers, combos)

    # Down-sample the grid to the evaluation cap with an even stride.
    sampled = total > CANDIDATE_CAP
    stride = (total / CANDIDATE_CAP) if sampled else 1.0

    matches = []
    pass_counts = {label: 0 for label, _ in filters}
    evaluated = 0
    next_idx = 0.0  # for strided sampling

    for i, (flavor, size, cont, combo) in enumerate(grid):
        if sampled:
            if i < next_idx:
                continue
            next_idx += stride
        result = calculate_creation(flavor, size, mixin_names=list(combo), container=cont)
        if not result.ok:
            continue
        evaluated += 1
        totals = result.totals

        all_pass = True
        for label, pred in filters:
            if pred(totals):
                pass_counts[label] += 1
            else:
                all_pass = False
        if all_pass:
            matches.append(Match(
                flavor=result.base.name, size=result.base.detail,
                container=result.container.name,
                mixins=[m.name for m in result.mixins],
                calories=totals["calories"], sugars=totals["sugars_g"],
                protein=totals["protein_g"],
            ))

    res = ExploreResult(total_candidates=total, evaluated=evaluated,
                        sampled=sampled, total_matches=len(matches))

    if matches:
        picked = _diverse_pick(matches, limit)
        picked.sort(key=lambda m: m.calories)
        res.matches = picked
    else:
        res.suggestion = _suggest_loosening(filters, pass_counts, evaluated)

    return res


def _suggest_loosening(filters, pass_counts, evaluated):
    """Name the tightest active constraint so the user knows what to loosen."""
    if not filters:
        return ("No creations were found. Try selecting different flavors or "
                "mix-ins.")
    tightest = min(filters, key=lambda f: pass_counts[f[0]])
    label = tightest[0]
    n = pass_counts[label]
    return (f"No creation matched all your filters. The tightest was "
            f"“{label}” — only {n} of {evaluated} candidates met it. "
            f"Try loosening that one.")


# ---------------------------------------------------------------------------
# Quick CLI check
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    def run(title, **kw):
        print(f"\n=== {title} ===")
        r = search(**kw)
        note = f"(evaluated {r.evaluated} of {r.total_candidates}" + (", sampled)" if r.sampled else ")")
        print(f"{r.total_matches} match(es) {note}")
        if not r.matches:
            print("  " + r.suggestion)
        for m in r.matches:
            print(f"  - {m.describe()}")
            print(f"      {m.calories:.0f} cal | {m.sugars:.0f} g sugar | {m.protein:.0f} g protein")

    run("Light + low sugar, any flavor, cup", calorie_level="Light", sugar_level="Low",
        container="Cup")
    run("Higher protein, with nuts I like", protein_level="Higher",
        mixins=["Roasted Almonds, salted", "Peanuts", "Walnuts"], container="Cup")
    run("Indulgent, candy lovers", calorie_level="Indulgent",
        mixins=["Snickers®", "Brownies", "Cookie Dough - RTE"])
    run("Contradictory: Light calories AND Higher protein (likely none)",
        calorie_level="Light", protein_level="Higher",
        mixins=["Snickers®", "Brownies"])
    run("Exact limits: <= 400 cal and <= 25 g sugar", max_calories=400, max_sugar=25)
