#!/usr/bin/env python3
"""
"Healthier directions" feature logic for the Cold Stone calculator.

This module computes healthier ALTERNATIVES to a user's creation. It does NO
nutrition math of its own: it builds modified creations and calls
calculate_creation() (the engine), then COMPARES the engine's totals
(subtraction only) to report savings. The Streamlit layer renders the returned
Direction objects and never computes nutrition itself.

Public API:
    suggest_directions(flavor, size, container, mixin_names) -> list[Direction]

Each returned Direction is honest and self-contained (new totals + savings).
Directions are returned in a fixed order (NSA, mix-in swap, container, lighter);
they are NOT ranked by "healthiness" and carry no combined score -- the user
chooses based on their own priorities.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from calculator import (
    CONTAINER_ITEMS,
    CUP_NAME,
    calculate_creation,
    get_data,
    normalize,
)

# A direction must change at least one axis for the better. For the two mix-in
# directions we also require the change to be non-trivial, so we don't suggest
# "save 1 g of sugar". (The spec-mandated NSA and Cup directions are shown
# whenever they apply and improve anything.)
MIN_SUGAR_SAVING = 2.0   # grams
MIN_CAL_SAVING = 20.0    # kcal

# Words stripped when comparing flavor "cores" for the NSA match.
_FLAVOR_STOPWORDS = {
    "no", "sugar", "added", "free", "lite", "light",
    "ice", "cream", "sorbet", "frozen", "dessert",
}


@dataclass
class Direction:
    key: str                 # stable id (nsa | mixin_swap | container_cup | lighter)
    title: str               # the change, in plain words
    new_calories: float
    new_sugars: float
    calories_saved: float    # original - new (positive = saved)
    sugars_saved: float
    signature: tuple = field(default=(), repr=False)  # for dedupe


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _flavor_tokens(name: str) -> set:
    return {w for w in normalize(name).split() if w not in _FLAVOR_STOPWORDS}


def _signature(flavor, size, container, mixin_names) -> tuple:
    """Canonical fingerprint of a creation, for dedupe / equals-original check."""
    return (
        normalize(flavor),
        normalize(size),
        normalize(container),
        tuple(sorted(normalize(m) for m in mixin_names)),
    )


def _totals(result):
    return result.totals["calories"], result.totals["sugars_g"]


def _find_nsa_flavor(data, user_flavor: str):
    """
    Return the canonical name of a 'No Sugar Added' flavor whose core matches the
    user's flavor (its core tokens are a subset of the user's), or None.
    """
    user_tokens = _flavor_tokens(user_flavor)
    if not user_tokens:
        return None
    best, best_overlap = None, 0
    for cand in data.bases["flavor"].unique():
        if "no sugar added" not in normalize(cand):
            continue
        if normalize(cand) == normalize(user_flavor):
            continue  # already this flavor
        stem = _flavor_tokens(cand)
        if stem and stem <= user_tokens and len(stem) > best_overlap:
            best, best_overlap = cand, len(stem)
    return best


def _lowest_sugar_replacement(data, category, current_item, exclude):
    """
    Lowest-sugar mix-in in `category` that is strictly lower-sugar than
    `current_item`, isn't the current item, and isn't already chosen (`exclude`).
    Returns the item name, or None if no clearly lighter option exists.
    """
    mix = data.mixins[
        (data.mixins["category"] == category)
        & (~data.mixins["item"].isin(CONTAINER_ITEMS))
    ]
    cur = mix.loc[mix["item"] == current_item, "sugars_g"]
    if cur.empty:
        return None
    cur_sugar = float(cur.iloc[0])

    pool = mix[
        (mix["item"] != current_item)
        & (~mix["item"].isin(set(exclude)))
        & (mix["sugars_g"] < cur_sugar)
    ]
    if pool.empty:
        return None
    best = pool.sort_values(["sugars_g", "calories"]).iloc[0]
    return str(best["item"])


def _build(orig, key, title, flavor, size, container, mixin_names):
    """Run a modified creation through the engine and package the comparison."""
    alt = calculate_creation(flavor, size, mixin_names=mixin_names, container=container)
    if not alt.ok:
        return None
    new_cal, new_sug = _totals(alt)
    orig_cal, orig_sug = _totals(orig)
    return Direction(
        key=key,
        title=title,
        new_calories=new_cal,
        new_sugars=new_sug,
        calories_saved=orig_cal - new_cal,
        sugars_saved=orig_sug - new_sug,
        signature=_signature(flavor, size, container, mixin_names),
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def suggest_directions(flavor, size, container=None, mixin_names=None):
    """
    Return a list of applicable, sensible healthier Directions for this creation.
    Returns [] if the creation is invalid or nothing healthier applies.
    """
    mixin_names = list(mixin_names or [])
    container = container or CUP_NAME
    data = get_data()

    orig = calculate_creation(flavor, size, mixin_names=mixin_names, container=container)
    if not orig.ok:
        return []

    # Work in canonical names so modifications line up with the data.
    canon_flavor = orig.base.name
    canon_size = orig.base.detail
    canon_container = orig.container.name
    canon_mixins = [m.name for m in orig.mixins]

    orig_sig = _signature(canon_flavor, canon_size, canon_container, canon_mixins)
    directions, seen = [], {orig_sig}

    def consider(direction, *, require_meaningful):
        if direction is None:
            return
        if direction.signature in seen:
            return  # duplicate of original or an earlier direction
        improved = direction.calories_saved > 0 or direction.sugars_saved > 0
        meaningful = (direction.sugars_saved >= MIN_SUGAR_SAVING
                      or direction.calories_saved >= MIN_CAL_SAVING)
        if not improved:
            return
        if require_meaningful and not meaningful:
            return
        seen.add(direction.signature)
        directions.append(direction)

    # D1 -- No Sugar Added base swap (vanilla-family only, given the data).
    nsa = _find_nsa_flavor(data, canon_flavor)
    if nsa:
        consider(
            _build(orig, "nsa", f"Swap base to {nsa}",
                   nsa, canon_size, canon_container, canon_mixins),
            require_meaningful=False,
        )

    # D2 -- replace (or remove) the single highest-sugar mix-in. Only fire when
    # that mix-in actually carries meaningful sugar; otherwise there is nothing
    # sugar-related to target (removing a 0 g-sugar nut isn't a "sugar" move).
    if canon_mixins and max(c.nutrients["sugars_g"] for c in orig.mixins) >= MIN_SUGAR_SAVING:
        heaviest = max(orig.mixins, key=lambda c: c.nutrients["sugars_g"])
        category = heaviest.detail  # mix-in Component stores its category here
        replacement = _lowest_sugar_replacement(
            data, category, heaviest.name, exclude=canon_mixins
        )
        new_mixins = list(canon_mixins)
        if replacement:
            new_mixins[new_mixins.index(heaviest.name)] = replacement
            title = f"Swap {heaviest.name} → {replacement} (lower-sugar {category})"
        else:
            new_mixins.remove(heaviest.name)
            title = f"Remove {heaviest.name} (your highest-sugar mix-in)"
        consider(
            _build(orig, "mixin_swap", title,
                   canon_flavor, canon_size, canon_container, new_mixins),
            require_meaningful=True,
        )

    # D3 -- container swap to Cup (only if currently a cone/bowl).
    if normalize(canon_container) != normalize(CUP_NAME):
        consider(
            _build(orig, "container_cup",
                   f"Serve in a Cup instead of a {canon_container}",
                   canon_flavor, canon_size, CUP_NAME, canon_mixins),
            require_meaningful=False,
        )

    # D4 -- lighter similar creation: keep base/size/container, drop the
    # higher-sugar half of the mix-ins.
    if len(canon_mixins) >= 2:
        by_sugar = sorted(orig.mixins,
                          key=lambda c: (c.nutrients["sugars_g"], c.nutrients["calories"]))
        keep_n = len(by_sugar) // 2          # keep the lighter half
        kept = [c.name for c in by_sugar[:keep_n]]
        dropped = [c.name for c in by_sugar[keep_n:]]
        title = (f"Lighter mix-ins: keep {', '.join(kept)}; "
                 f"drop {', '.join(dropped)}")
        consider(
            _build(orig, "lighter", title,
                   canon_flavor, canon_size, canon_container, kept),
            require_meaningful=True,
        )

    return directions


# ---------------------------------------------------------------------------
# Quick CLI check
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    demo = dict(
        flavor="Sea Salt Vanilla Bean",
        size="Love It",
        container="Dipped Waffle Cone or Bowl",
        mixin_names=["Snickers®", "Strawberries", "Brownies"],
    )
    orig = calculate_creation(demo["flavor"], demo["size"],
                              mixin_names=demo["mixin_names"], container=demo["container"])
    oc, osug = orig.totals["calories"], orig.totals["sugars_g"]
    print(f"ORIGINAL: {orig.base.detail} {orig.base.name} in a {orig.container.name} "
          f"with {', '.join(m.name for m in orig.mixins)}")
    print(f"          {oc:.0f} cal, {osug:.0f} g sugar\n")
    print("HEALTHIER DIRECTIONS (not ranked):")
    for d in suggest_directions(**demo):
        print(f"  - {d.title}")
        print(f"      {d.new_calories:.0f} cal (saves {d.calories_saved:.0f}), "
              f"{d.new_sugars:.0f} g sugar (saves {d.sugars_saved:.0f})")
