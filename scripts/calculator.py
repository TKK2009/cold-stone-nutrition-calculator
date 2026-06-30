#!/usr/bin/env python3
"""
Cold Stone creation nutrition calculator -- core engine (no web UI).

Loads the cleaned data (data/bases_clean.csv, data/mixins_clean.csv) and combines
a chosen base flavor + size with a list of mix-ins into one summed nutrition
breakdown.

Public API:
    calculate_creation(flavor, size, mixin_names) -> CreationResult
        Never raises on bad input -- on a missing flavor/size/mix-in it returns a
        CreationResult with ok=False and a clear .error message (plus suggestions).

CLI:
    python scripts/calculator.py
        Runs a built-in sample creation and prints the breakdown.
    python scripts/calculator.py --flavor "Sweet Cream" --size "Love It" \
        --mixin Strawberries --mixin "Graham Cracker Pie Crust"
        Builds and prints any creation you specify.

------------------------------------------------------------------------------
SERVING-SIZE ASSUMPTION (design decision -- read me):
    Every nutrient value in the CSVs is already stated PER the serving weight
    listed in that row (e.g. Strawberries = one 28 g serving). Therefore "one
    serving of a mix-in" is simply that row's values added as-is; we do NOT
    re-scale by grams. Each name in the mix-in list counts as exactly ONE
    standard serving. Listing the same mix-in twice counts it twice (two
    servings). If a future requirement needs fractional or multiple servings,
    add a quantity/multiplier here -- it's the single place that assumption lives.
------------------------------------------------------------------------------
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Optional

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASES_CSV = os.path.join(ROOT, "data", "bases_clean.csv")
MIXINS_CSV = os.path.join(ROOT, "data", "mixins_clean.csv")

# The nutrient fields we sum, in display order: (csv_column, label, unit).
# These are exactly the 11 fields requested. Note `calories_from_fat` (mix-ins
# only) is intentionally NOT summed -- it's a derived value, not an intake total.
NUTRIENT_FIELDS = [
    ("calories", "Calories", "kcal"),
    ("total_fat_g", "Total Fat", "g"),
    ("saturated_fat_g", "Saturated Fat", "g"),
    ("trans_fat_g", "Trans Fat", "g"),
    ("cholesterol_mg", "Cholesterol", "mg"),
    ("sodium_mg", "Sodium", "mg"),
    ("total_carbohydrate_g", "Total Carbohydrate", "g"),
    ("dietary_fiber_g", "Dietary Fiber", "g"),
    ("sugars_g", "Sugars", "g"),
    ("added_sugars_g", "Added Sugars", "g"),
    ("protein_g", "Protein", "g"),
]
NUTRIENT_COLS = [c for c, _, _ in NUTRIENT_FIELDS]

CANONICAL_SIZES = ["Kids", "Like It", "Love It", "Gotta Have It"]
TYPE_SUFFIXES = ["ice cream", "sorbet", "frozen dessert"]

# ---------------------------------------------------------------------------
# CONTAINER MODEL (app-layer business rule -- intentionally NOT in the CSV)
# ---------------------------------------------------------------------------
# A creation is: base (flavor + size) + exactly ONE container + many mix-ins.
# The source PDF lumps cones/bowls under the "Waffle Products" category alongside
# Waffle Chips, but conceptually a container is single-select and mutually
# exclusive (you pick one cone OR a cup), whereas mix-ins are multi-select.
#
# We encode that distinction HERE, in code, rather than by editing the data file
# -- so mixins_clean.csv stays a faithful, re-derivable copy of the source.
#
#   * CONTAINER_ITEMS : the five cone/bowl items. Their nutrition is looked up
#                       from the mix-ins CSV by these exact names.
#   * CUP_NAME        : a VIRTUAL default container with zero nutrition. It is
#                       not in the data; it represents "served in a cup".
#   * The three "Waffle Chips" products are deliberately LEFT as regular mix-ins
#     (they're a topping you add by the handful, not a container).
CUP_NAME = "Cup"
CONTAINER_ITEMS = [
    "Cake Cone",
    "Sugar Cone",
    "Waffle Cone or Bowl",
    "Dipped Waffle Cone or Bowl",
    "Dipped Sprinkled Waffle Cone or Bowl",
]


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------

@dataclass
class Component:
    """One contributor to a creation (the base, or one mix-in serving)."""
    name: str
    kind: str               # "base" or "mixin"
    detail: str             # base: size label; mixin: category
    serving_weight_g: float
    nutrients: dict         # column -> numeric value (missing treated as 0.0)


@dataclass
class CreationResult:
    ok: bool
    error: Optional[str] = None
    base: Optional[Component] = None
    container: Optional[Component] = None           # exactly one (Cup by default)
    mixins: list = field(default_factory=list)
    totals: dict = field(default_factory=dict)      # column -> summed value
    warnings: list = field(default_factory=list)


# ---------------------------------------------------------------------------
# Normalization & lookup helpers
# ---------------------------------------------------------------------------

def normalize(text) -> str:
    """Lowercase, drop ®/™, strip punctuation noise, collapse whitespace."""
    if text is None:
        return ""
    s = str(text).lower().replace("®", "").replace("™", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _safe_num(value) -> float:
    """Return a numeric value, treating NaN / missing / blank as 0.0."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


class NutritionData:
    """Loads the CSVs once and builds normalized lookup indexes."""

    def __init__(self, bases_csv=BASES_CSV, mixins_csv=MIXINS_CSV):
        self.bases = pd.read_csv(bases_csv)
        self.mixins = pd.read_csv(mixins_csv)

        # flavor index: normalized flavor name -> canonical flavor name
        self._flavors = {}
        for name in self.bases["flavor"].unique():
            self._flavors[normalize(name)] = name

        # mix-in index: normalized item -> canonical item name
        self._mixin_names = {}
        for name in self.mixins["item"].unique():
            self._mixin_names[normalize(name)] = name

        # container index: normalized name -> canonical name. Includes the
        # virtual Cup plus the five cone/bowl items (validated against the data
        # so a typo in CONTAINER_ITEMS fails loudly at load time).
        self._containers = {normalize(CUP_NAME): CUP_NAME}
        for name in CONTAINER_ITEMS:
            if normalize(name) not in self._mixin_names:
                raise ValueError(
                    f"CONTAINER_ITEMS entry '{name}' not found in mixins data."
                )
            self._containers[normalize(name)] = name

        # Row indexes for O(1) lookups. Building these once turns each
        # calculate_creation() into dict reads + a small sum instead of repeated
        # DataFrame mask-filtering -- essential for explore mode's bulk sweeps.
        # (Nutrition math still happens only in the engine; this just indexes.)
        self._base_index = {}
        for r in self.bases.itertuples(index=False):
            d = r._asdict()
            self._base_index[(d["flavor"], d["size"])] = {
                "serving_weight_g": _safe_num(d.get("serving_weight_g")),
                **{c: _safe_num(d.get(c)) for c in NUTRIENT_COLS},
            }
        self._mixin_index = {}
        for r in self.mixins.itertuples(index=False):
            d = r._asdict()
            self._mixin_index[d["item"]] = {
                "category": d.get("category", ""),
                "serving_weight_g": _safe_num(d.get("serving_weight_g")),
                **{c: _safe_num(d.get(c)) for c in NUTRIENT_COLS},
            }

    # -- flavor resolution ------------------------------------------------
    def resolve_flavor(self, query: str) -> str:
        """
        Map a user flavor query to a canonical flavor name.

        Resolution order (each step must be UNambiguous or we raise):
          1. exact normalized match
          2. query + type suffix ("sweet cream" -> "sweet cream ice cream")
          3. unique substring match
        Raises LookupError (with suggestions) if not found or ambiguous.
        """
        q = normalize(query)
        if not q:
            raise LookupError("No flavor given.")

        # 1. exact
        if q in self._flavors:
            return self._flavors[q]

        # 2. append a type suffix
        for suffix in TYPE_SUFFIXES:
            candidate = f"{q} {suffix}"
            if candidate in self._flavors:
                return self._flavors[candidate]

        # 3. unique substring match
        hits = [canon for norm, canon in self._flavors.items() if q in norm]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            shown = ", ".join(sorted(hits)[:6])
            raise LookupError(f"Flavor '{query}' is ambiguous. Did you mean: {shown}?")

        # nothing -- suggest by shared words
        suggestions = self._suggest(q, self._flavors.values())
        hint = f" Closest: {', '.join(suggestions)}." if suggestions else ""
        raise LookupError(f"Flavor '{query}' not found.{hint}")

    def resolve_size(self, query: str) -> str:
        q = normalize(query)
        for s in CANONICAL_SIZES:
            if normalize(s) == q:
                return s
        raise LookupError(
            f"Size '{query}' not found. Valid sizes: {', '.join(CANONICAL_SIZES)}."
        )

    def resolve_mixin(self, query: str) -> str:
        q = normalize(query)
        if not q:
            raise LookupError("Empty mix-in name.")
        # Guard: a container chosen in the mix-in slot is a category error.
        if q in self._containers and q != normalize(CUP_NAME):
            raise LookupError(
                f"'{self._containers[q]}' is a container, not a mix-in. "
                f"Choose it as the single container instead."
            )
        if q in self._mixin_names:
            return self._mixin_names[q]
        hits = [canon for norm, canon in self._mixin_names.items() if q in norm]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            shown = ", ".join(sorted(hits)[:6])
            raise LookupError(f"Mix-in '{query}' is ambiguous. Did you mean: {shown}?")
        suggestions = self._suggest(q, self._mixin_names.values())
        hint = f" Closest: {', '.join(suggestions)}." if suggestions else ""
        raise LookupError(f"Mix-in '{query}' not found.{hint}")

    def resolve_container(self, query: str) -> str:
        """Map a query to a canonical container name (the virtual Cup or a cone)."""
        q = normalize(query)
        if not q:
            return CUP_NAME
        if q in self._containers:
            return self._containers[q]
        hits = [canon for norm, canon in self._containers.items() if q in norm]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            shown = ", ".join(sorted(hits)[:6])
            raise LookupError(f"Container '{query}' is ambiguous. Did you mean: {shown}?")
        # Helpful redirect if they named a real mix-in as the container.
        if q in self._mixin_names:
            raise LookupError(
                f"'{self._mixin_names[q]}' is a mix-in, not a container. "
                f"Valid containers: {', '.join([CUP_NAME] + CONTAINER_ITEMS)}."
            )
        raise LookupError(
            f"Container '{query}' not found. "
            f"Valid containers: {', '.join([CUP_NAME] + CONTAINER_ITEMS)}."
        )

    @staticmethod
    def _suggest(query: str, names, limit: int = 3):
        """Cheap suggestion: names sharing the most words with the query."""
        qwords = set(query.split())
        scored = []
        for name in names:
            overlap = len(qwords & set(normalize(name).split()))
            if overlap:
                scored.append((overlap, name))
        scored.sort(key=lambda t: (-t[0], t[1]))
        return [n for _, n in scored[:limit]]

    # -- row -> Component -------------------------------------------------
    def base_component(self, flavor: str, size: str) -> Component:
        rec = self._base_index.get((flavor, size))
        if rec is None:
            have = sorted(s for (f, s) in self._base_index if f == flavor)
            raise LookupError(
                f"'{flavor}' has no '{size}' size. Available sizes: {', '.join(have)}."
            )
        return Component(
            name=flavor, kind="base", detail=size,
            serving_weight_g=rec["serving_weight_g"],
            nutrients={c: rec[c] for c in NUTRIENT_COLS},
        )

    def mixin_component(self, item: str) -> Component:
        # NOTE: mix-ins have no `added_sugars_g` column in the source data, so it
        # resolves to 0.0 in the index. Surfaced as a warning at the API level.
        rec = self._mixin_index[item]
        return Component(
            name=item, kind="mixin", detail=str(rec.get("category", "")),
            serving_weight_g=rec["serving_weight_g"],
            nutrients={c: rec[c] for c in NUTRIENT_COLS},
        )

    def container_component(self, container: str) -> Component:
        """Build the container Component. Cup is virtual (zero nutrition)."""
        if container == CUP_NAME:
            return Component(
                name=CUP_NAME, kind="container", detail="Container",
                serving_weight_g=0.0,
                nutrients={c: 0.0 for c in NUTRIENT_COLS},
            )
        # A real cone/bowl -- reuse the mix-in row, but tag it as a container.
        comp = self.mixin_component(container)
        comp.kind = "container"
        comp.detail = "Container"
        return comp


# ---------------------------------------------------------------------------
# Cached loader so repeated calls don't re-read the CSVs
# ---------------------------------------------------------------------------

_DATA: Optional[NutritionData] = None


def get_data() -> NutritionData:
    global _DATA
    if _DATA is None:
        _DATA = NutritionData()
    return _DATA


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def calculate_creation(flavor: str, size: str, mixin_names=None,
                       container=None) -> CreationResult:
    """
    Combine a base (flavor + size) + exactly ONE container + many mix-ins into one
    summed nutrition profile.

    `container` is a single choice and defaults to the virtual zero-nutrition Cup.
    Pass a cone/bowl name to add its nutrition. Passing more than one container
    (e.g. a list of two) is rejected -- a creation has exactly one container.

    Each mix-in name counts as one standard serving (see SERVING-SIZE ASSUMPTION
    at the top of this file). Returns a CreationResult; on any unknown
    flavor/size/mix-in/container it returns ok=False with a clear .error message
    instead of raising.
    """
    mixin_names = list(mixin_names or [])
    data = get_data()

    # Enforce "exactly one container". Accept None, a single string, or a 1-item
    # list; reject anything that names two or more containers.
    if container is None:
        container_choice = CUP_NAME
    elif isinstance(container, (list, tuple)):
        chosen = [c for c in container if str(c).strip()]
        if len(chosen) > 1:
            return CreationResult(
                ok=False,
                error=(f"A creation has exactly one container, but {len(chosen)} were "
                       f"given: {chosen}. Pick a single cone/bowl or the default Cup."),
            )
        container_choice = chosen[0] if chosen else CUP_NAME
    else:
        container_choice = container

    try:
        canon_flavor = data.resolve_flavor(flavor)
        canon_size = data.resolve_size(size)
        base = data.base_component(canon_flavor, canon_size)

        container_comp = data.container_component(data.resolve_container(container_choice))

        mixins = []
        for name in mixin_names:
            canon = data.resolve_mixin(name)
            mixins.append(data.mixin_component(canon))
    except LookupError as exc:
        return CreationResult(ok=False, error=str(exc))

    # Sum every nutrient across base + container + all mix-in servings.
    contributors = [base, container_comp] + mixins
    totals = {col: sum(c.nutrients[col] for c in contributors) for col in NUTRIENT_COLS}

    # Data-limitation warning: mix-ins and cones don't report added sugars.
    warnings = []
    if mixins or container_comp.name != CUP_NAME:
        warnings.append(
            "Mix-ins and cones do not list 'Added Sugars' in the source data; they "
            "contribute 0 to that total, which may understate the true value."
        )

    return CreationResult(ok=True, base=base, container=container_comp,
                          mixins=mixins, totals=totals, warnings=warnings)


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------

def _fmt(v: float) -> str:
    """Whole numbers without a decimal point; otherwise one decimal place."""
    if v == int(v):
        return str(int(v))
    return f"{v:.1f}"


def format_breakdown(result: CreationResult) -> str:
    if not result.ok:
        return f"ERROR: {result.error}"

    base = result.base
    container = result.container
    mixins = result.mixins
    components = [base, container] + mixins

    # Header
    title = f"{base.detail} {base.name} in a {container.name}"
    if mixins:
        title += " with " + ", ".join(m.name for m in mixins)
    lines = ["=" * 78, f"CREATION: {title}", "=" * 78, ""]
    lines.append(f"Base     : {base.name} ({base.detail}, {_fmt(base.serving_weight_g)} g serving)")
    cont_note = "no added nutrition" if container.name == CUP_NAME else f"{_fmt(container.serving_weight_g)} g serving"
    lines.append(f"Container: {container.name} ({cont_note})")
    for m in mixins:
        lines.append(f"Mix-in   : {m.name} ({m.detail}, {_fmt(m.serving_weight_g)} g serving)")
    lines.append("")

    # Table: nutrients as rows; one column per component, then TOTAL.
    headers = ["Nutrient"] + [_short(c.name) for c in components] + ["TOTAL"]
    table = [headers]
    for col, label, unit in NUTRIENT_FIELDS:
        label_unit = f"{label} ({unit})" if unit != "kcal" else label
        row = [label_unit]
        row += [_fmt(c.nutrients[col]) for c in components]
        row += [_fmt(result.totals[col])]
        table.append(row)

    # Column widths
    widths = [max(len(r[i]) for r in table) for i in range(len(headers))]
    for ri, row in enumerate(table):
        cells = [row[0].ljust(widths[0])] + [
            row[i].rjust(widths[i]) for i in range(1, len(row))
        ]
        lines.append("  ".join(cells))
        if ri == 0:
            lines.append("  ".join("-" * w for w in widths))

    if result.warnings:
        lines.append("")
        for w in result.warnings:
            lines.append(f"note: {w}")
    lines.append("=" * 78)
    return "\n".join(lines)


def _short(name: str, limit: int = 16) -> str:
    return name if len(name) <= limit else name[: limit - 1] + "…"


# ---------------------------------------------------------------------------
# Command-line entry point
# ---------------------------------------------------------------------------

def _run_sample():
    print("No arguments given -- running built-in sample creations.\n")

    print(">>> Sample 1: Love It Sweet Cream in a Cup (default container, no added nutrition)")
    r1 = calculate_creation("Sweet Cream", "Love It")  # container defaults to Cup
    print(format_breakdown(r1))

    print("\n>>> Sample 2: Love It Sweet Cream in a Dipped Waffle Cone or Bowl")
    r2 = calculate_creation("Sweet Cream", "Love It", container="Dipped Waffle Cone or Bowl")
    print(format_breakdown(r2))

    print("\n>>> Guard: trying to choose TWO containers is rejected")
    bad = calculate_creation("Sweet Cream", "Love It",
                             container=["Waffle Cone or Bowl", "Sugar Cone"])
    print(format_breakdown(bad))

    print("\n>>> Guard: choosing a cone in the mix-in slot is redirected")
    bad2 = calculate_creation("Sweet Cream", "Love It", mixin_names=["Sugar Cone"])
    print(format_breakdown(bad2))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Cold Stone creation nutrition calculator.")
    parser.add_argument("--flavor", help="Base flavor name (e.g. 'Sweet Cream').")
    parser.add_argument("--size", help=f"Size: {', '.join(CANONICAL_SIZES)}.")
    parser.add_argument("--container", action="append", default=[],
                        help=f"Container (default Cup). One of: {', '.join([CUP_NAME] + CONTAINER_ITEMS)}. "
                             f"Passing it twice is rejected.")
    parser.add_argument("--mixin", action="append", default=[],
                        help="A mix-in name; repeat for multiple (e.g. --mixin Strawberries).")
    args = parser.parse_args(argv)

    if not args.flavor and not args.size and not args.mixin and not args.container:
        _run_sample()
        return 0

    if not args.flavor or not args.size:
        parser.error("--flavor and --size are both required when specifying a creation.")

    result = calculate_creation(args.flavor, args.size, args.mixin, container=args.container)
    print(format_breakdown(result))
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
