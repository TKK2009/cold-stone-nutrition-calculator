"""
Cold Stone Nutrition Calculator -- Streamlit web interface ("I know what I want").

This is the PRESENTATION layer only. It does NO nutrition math of its own: it
collects the user's choices, calls calculate_creation() from the engine
(scripts/calculator.py), and renders the result. Every number shown comes from
the engine.

Run with:
    streamlit run app.py
"""

import os
import sys

import streamlit as st

# Make the engine importable (it lives in scripts/) without copying any logic.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts"))
from calculator import (  # noqa: E402  (import after sys.path tweak)
    CANONICAL_SIZES,
    CONTAINER_ITEMS,
    CUP_NAME,
    NUTRIENT_FIELDS,
    calculate_creation,
    get_data,
)
from suggestions import suggest_directions  # noqa: E402
import explore  # noqa: E402

# Display ordering (presentation choices, not data).
TYPE_ORDER = ["Ice Cream", "Sorbet", "Frozen Dessert"]
CATEGORY_ORDER = ["Candy", "Fruit", "Nuts", "Toppings", "Other Mix-ins", "Waffle Products"]

# Which nutrients to feature in the main grid, in the requested order.
# (column, label, unit) is looked up from the engine's NUTRIENT_FIELDS.)
FIELD_META = {col: (label, unit) for col, label, unit in NUTRIENT_FIELDS}
PRIMARY_NUTRIENTS = [
    "total_fat_g", "saturated_fat_g", "sugars_g", "added_sugars_g",
    "protein_g", "sodium_mg", "total_carbohydrate_g", "dietary_fiber_g",
]
SECONDARY_NUTRIENTS = ["trans_fat_g", "cholesterol_mg"]


def fmt(value) -> str:
    """Whole numbers without a decimal; otherwise one decimal place."""
    value = float(value)
    return str(int(value)) if value.is_integer() else f"{value:.1f}"


def value_with_unit(col, value) -> str:
    _, unit = FIELD_META[col]
    return f"{fmt(value)} {unit}"


@st.cache_data(show_spinner=False)
def load_options():
    """
    Build the dropdown option structures from the engine's data.

    Returns plain (picklable) Python objects so @st.cache_data can memoize them:
      flavors_by_type : {type_name: [flavor, ...]}
      mixin_items     : [item, ...] ordered by category then name (containers removed)
      item_to_cat     : {item: category}
    """
    data = get_data()

    bases = data.bases
    present_types = [t for t in TYPE_ORDER if t in set(bases["type"])]
    # include any unexpected type at the end, just in case
    present_types += [t for t in sorted(set(bases["type"])) if t not in present_types]
    flavors_by_type = {
        t: sorted(bases.loc[bases["type"] == t, "flavor"].unique())
        for t in present_types
    }

    # Mix-ins = everything EXCEPT the items we model as containers.
    mix = data.mixins[~data.mixins["item"].isin(CONTAINER_ITEMS)]
    item_to_cat = dict(zip(mix["item"], mix["category"]))
    present_cats = [c for c in CATEGORY_ORDER if c in set(mix["category"])]
    present_cats += [c for c in sorted(set(mix["category"])) if c not in present_cats]
    mixin_items = []
    for cat in present_cats:
        mixin_items.extend(sorted(mix.loc[mix["category"] == cat, "item"]))

    return flavors_by_type, mixin_items, item_to_cat


def build_sidebar(flavors_by_type, mixin_items, item_to_cat):
    """Render the builder controls and return the user's raw choices."""
    st.sidebar.header("Build your creation")

    types = list(flavors_by_type.keys())
    base_type = st.sidebar.selectbox("Base type", types, index=0)
    flavor = st.sidebar.selectbox("Flavor", flavors_by_type[base_type])

    size = st.sidebar.selectbox("Size", CANONICAL_SIZES, index=1)  # default "Like It"

    container = st.sidebar.selectbox(
        "Container", [CUP_NAME] + CONTAINER_ITEMS, index=0,
        help="Pick one cone/bowl, or the default Cup (no added nutrition).",
    )

    mixins = st.sidebar.multiselect(
        "Mix-ins",
        options=mixin_items,
        format_func=lambda item: f"{item_to_cat.get(item, '?')} · {item}",
        help="Add as many as you like. Each counts as one standard serving.",
    )
    return flavor, size, container, mixins


def render_result(result):
    """Render the engine's CreationResult cleanly. No math here -- display only."""
    if not result.ok:
        st.error(result.error)
        return

    base, container, mixins = result.base, result.container, result.mixins

    # Creation name
    title = f"{base.detail} {base.name} in a {container.name}"
    if mixins:
        title += " with " + ", ".join(m.name for m in mixins)
    st.subheader(title)

    # Calories -- prominent.
    calories = result.totals["calories"]
    st.markdown(
        f"<div style='font-size:3rem; font-weight:700; line-height:1.1'>"
        f"{fmt(calories)}"
        f"<span style='font-size:1.1rem; font-weight:400; color:gray'> calories</span>"
        f"</div>",
        unsafe_allow_html=True,
    )
    st.divider()

    # Primary nutrient grid (4 per row).
    st.markdown("**Nutrition breakdown**")
    cols = st.columns(4)
    for i, col_name in enumerate(PRIMARY_NUTRIENTS):
        label, _ = FIELD_META[col_name]
        cols[i % 4].metric(label, value_with_unit(col_name, result.totals[col_name]))

    # Secondary nutrients (kept, but lower-key).
    extra = " · ".join(
        f"{FIELD_META[c][0]}: {value_with_unit(c, result.totals[c])}"
        for c in SECONDARY_NUTRIENTS
    )
    st.caption(f"Also: {extra}")

    # Per-component contribution (transparency) -- still straight from the engine.
    with st.expander("Breakdown by component"):
        contributors = [base, container] + mixins
        for c in contributors:
            role = c.kind.capitalize()
            st.write(f"**{c.name}** ({role}) — {fmt(c.nutrients['calories'])} cal")

    # Engine warnings, shown honestly.
    for warning in result.warnings:
        st.info(warning)


def render_directions(flavor, size, container, mixins):
    """
    Render the 'healthier directions' returned by the suggestions module.

    Display only: every number here comes from a Direction object (computed by
    the engine + compared in scripts/suggestions.py). We do no math.
    """
    directions = suggest_directions(flavor, size, container=container, mixin_names=mixins)

    st.divider()
    st.subheader("🥗 Healthier directions")
    if not directions:
        st.caption("No healthier directions apply to this creation.")
        return
    st.caption("A few distinct options, each shown honestly with its own numbers. "
               "They are not ranked — pick whichever trade-off suits you.")

    for d in directions:
        with st.container(border=True):
            st.markdown(f"**{d.title}**")
            col_cal, col_sug = st.columns(2)
            col_cal.metric("Calories", fmt(d.new_calories),
                           delta=-round(d.calories_saved), delta_color="inverse")
            col_sug.metric("Sugar", f"{fmt(d.new_sugars)} g",
                           delta=-round(d.sugars_saved, 1), delta_color="inverse")

            parts = []
            if d.calories_saved > 0:
                parts.append(f"{fmt(d.calories_saved)} fewer cal")
            elif d.calories_saved < 0:
                parts.append(f"{fmt(-d.calories_saved)} more cal")
            if d.sugars_saved > 0:
                parts.append(f"{fmt(d.sugars_saved)} g less sugar")
            elif d.sugars_saved < 0:
                parts.append(f"{fmt(-d.sugars_saved)} g more sugar")
            if parts:
                st.caption("vs your creation: " + ", ".join(parts))


MODE_DOOR1 = "I know what I want"
MODE_EXPLORE = "Explore creations"


def _bridge_to_explore(flavor, size, mixins, container, calories, sugars):
    """
    Button callback: stash the Door 1 choices (incl. the already-computed numbers,
    for the explore "starting point" reference) and switch to explore mode.

    Runs BEFORE the next script execution, so setting "mode" here is safe -- no
    st.rerun() needed, which keeps the transition clean. The numbers are reused
    from Door 1's existing result; no new nutrition math happens here.
    """
    st.session_state["_prefill"] = {
        "flavors": [flavor], "mixins": list(mixins), "container": container,
        "size": size, "calories": calories, "sugars": sugars, "from_door1": True,
    }
    st.session_state["mode"] = MODE_EXPLORE


def render_door1(flavors_by_type, mixin_items, item_to_cat):
    """Door 1 -- 'I know what I want': build one creation, see its nutrition."""
    st.caption("Build a creation and see its nutrition. (Calculations by the engine.)")
    flavor, size, container, mixins = build_sidebar(flavors_by_type, mixin_items, item_to_cat)

    # All nutrition computation is delegated to the engine / suggestions module.
    result = calculate_creation(flavor, size, mixin_names=mixins, container=container)
    render_result(result)
    if result.ok:
        render_directions(flavor, size, container, mixins)

        # Bridge to Explore mode, pre-seeded with this creation's choices.
        st.divider()
        st.button("🥤 Build a healthier version",
                  help="Carry this flavor, mix-ins and container into Explore mode, "
                       "where you can set sugar / calorie / protein goals.",
                  on_click=_bridge_to_explore,
                  args=(flavor, size, list(mixins), container,
                        result.totals["calories"], result.totals["sugars_g"]))


# Level option lists for the explore controls (the leading "" = No preference).
_SUGAR_OPTS = ["No preference"] + list(explore.SUGAR_LEVELS)
_CAL_OPTS = ["No preference"] + list(explore.CALORIE_LEVELS)
_PROT_OPTS = ["No preference"] + list(explore.PROTEIN_LEVELS)


def render_explore(flavors_by_type, mixin_items, item_to_cat):
    """Door 2 -- 'Explore': find creations matching the user's goals."""
    st.caption("Tell me your goals (all optional) and I'll find matching creations.")

    all_flavors = sorted(f for flavors in flavors_by_type.values() for f in flavors)
    container_opts = ["Any", CUP_NAME] + CONTAINER_ITEMS

    # Seed values + epoch are set in main() each time the user ENTERS explore mode
    # (empty on direct entry, pre-filled when arriving via Door 1's button). The
    # epoch is part of every widget key, so a fresh entry yields fresh widgets
    # honoring these defaults, while edits persist across reruns within explore.
    epoch = st.session_state.get("ex_epoch", 0)
    seed = st.session_state.get("ex_seed", {"flavors": [], "mixins": [], "container": "Any"})
    seed_flavors = [f for f in seed.get("flavors", []) if f in all_flavors]
    seed_mixins = [m for m in seed.get("mixins", []) if m in mixin_items]
    seed_container = seed.get("container", "Any")
    cont_index = container_opts.index(seed_container) if seed_container in container_opts else 0

    # Starting-point reference -- only when arriving via Door 1's button (the seed
    # carries the original creation's numbers); never on direct entry.
    if seed.get("from_door1") and seed.get("flavors"):
        sp = f"{seed.get('size', '')} {seed['flavors'][0]} in a {seed.get('container', 'Cup')}".strip()
        st.info(
            f"**Your starting point:** {sp} — "
            f"**{fmt(seed.get('calories', 0))} calories**, **{fmt(seed.get('sugars', 0))} g sugar**.  \n"
            f"Pre-filled below — edit anything, then search for something lighter."
        )

    with st.sidebar.form("explore_form"):
        st.subheader("Your goals")
        sel_flavors = st.multiselect("Flavors of interest", all_flavors,
                                     default=seed_flavors, key=f"ex_flavors_{epoch}",
                                     help="Leave empty to consider all flavors.")
        sel_mixins = st.multiselect(
            "Mix-ins of interest", mixin_items, default=seed_mixins,
            format_func=lambda item: f"{item_to_cat.get(item, '?')} · {item}",
            key=f"ex_mixins_{epoch}",
            help="Leave empty for base-only creations (no mix-ins invented for you).",
        )
        container = st.selectbox("Container", container_opts, index=cont_index,
                                 key=f"ex_container_{epoch}")

        # Note: no `placeholder` on the number inputs -- the placeholder text used
        # to collide with the form's "Press Enter to submit" hint. "(optional)" in
        # the label conveys the same thing without overlapping.
        st.markdown("**Sugar**")
        sugar_level = st.selectbox("Sugar level", _SUGAR_OPTS, index=0,
                                   key=f"ex_sugar_{epoch}", label_visibility="collapsed")
        max_sugar = st.number_input("…or exact max sugar (g) — optional", min_value=0.0,
                                    value=None, step=1.0, key=f"ex_maxsugar_{epoch}")

        st.markdown("**Calories**")
        cal_level = st.selectbox("Calorie level", _CAL_OPTS, index=0,
                                 key=f"ex_cal_{epoch}", label_visibility="collapsed")
        max_cal = st.number_input("…or exact max calories — optional", min_value=0.0,
                                  value=None, step=10.0, key=f"ex_maxcal_{epoch}")

        st.markdown("**Protein**")
        prot_level = st.selectbox("Protein level", _PROT_OPTS, index=0,
                                  key=f"ex_prot_{epoch}", label_visibility="collapsed")
        min_prot = st.number_input("…or exact min protein (g) — optional", min_value=0.0,
                                   value=None, step=1.0, key=f"ex_minprot_{epoch}")

        submitted = st.form_submit_button("Find creations", type="primary")

    if not submitted:
        st.info("Set any goals in the sidebar, then click **Find creations**.")
        return

    none = lambda v: None if v == "No preference" else v
    with st.spinner("Searching creations…"):
        res = explore.search(
            flavors=sel_flavors or None,
            mixins=sel_mixins or None,
            container=container,
            sugar_level=none(sugar_level),
            calorie_level=none(cal_level),
            protein_level=none(prot_level),
            max_sugar=max_sugar,
            max_calories=max_cal,
            min_protein=min_prot,
            limit=10,
        )

    if not res.matches:
        st.warning(res.suggestion or "No creations matched your goals.")
        return

    note = f"Showing {len(res.matches)} of {res.total_matches} matching creation(s)."
    if res.sampled:
        note += (f" (Searched a sample of {res.evaluated:,} of {res.total_candidates:,} "
                 f"possible combinations to stay fast.)")
    st.success(note)

    for m in res.matches:
        with st.container(border=True):
            st.markdown(f"**{m.describe()}**")
            c1, c2, c3 = st.columns(3)
            c1.metric("Calories", fmt(m.calories))
            c2.metric("Sugar", f"{fmt(m.sugars)} g")
            c3.metric("Protein", f"{fmt(m.protein)} g")


def _enter_explore():
    """
    Prepare explore's seed + epoch at the moment of ENTERING explore mode.

    Bumping the epoch changes every explore widget key, so the widgets re-render
    fresh and honor the seed defaults below. If we arrived via Door 1's button a
    "_prefill" is waiting; otherwise (direct navigation) we seed empty defaults,
    so a direct visit never shows stale values from a previous Door 1 creation.
    """
    st.session_state["ex_epoch"] = st.session_state.get("ex_epoch", 0) + 1
    st.session_state["ex_seed"] = st.session_state.pop(
        "_prefill", {"flavors": [], "mixins": [], "container": "Any"}
    )


def _set_mode(target):
    """Mode-selector button callback (runs before the rerun, so this is safe)."""
    st.session_state["mode"] = target


def _render_mode_selector(active):
    """Prominent two-path selector at the top of the main panel."""
    st.markdown("#### How do you want to start?")
    left, right = st.columns(2)
    with left:
        st.button("🍦  I know what I want",
                  type="primary" if active == MODE_DOOR1 else "secondary",
                  use_container_width=True, key="mode_btn_door1",
                  on_click=_set_mode, args=(MODE_DOOR1,))
        st.caption("Build one creation")
    with right:
        st.button("🔍  Explore creations",
                  type="primary" if active == MODE_EXPLORE else "secondary",
                  use_container_width=True, key="mode_btn_explore",
                  on_click=_set_mode, args=(MODE_EXPLORE,))
        st.caption("Find creations by your goals")


def main():
    st.set_page_config(page_title="Cold Stone Nutrition Calculator", page_icon="🍦",
                       layout="centered")
    st.title("🍦 Cold Stone Nutrition Calculator")

    flavors_by_type, mixin_items, item_to_cat = load_options()

    # The mode is a plain session value, driven by the prominent selector below and
    # by Door 1's bridge button (both via on_click callbacks that run pre-rerun).
    if "mode" not in st.session_state:
        st.session_state["mode"] = MODE_DOOR1
    _render_mode_selector(st.session_state["mode"])
    mode = st.session_state["mode"]
    st.divider()

    # Seed explore exactly once per entry into the mode (button -> pre-fill,
    # direct -> empty), never on the reruns that happen while already in explore.
    if mode == MODE_EXPLORE and st.session_state.get("_prev_mode") != MODE_EXPLORE:
        _enter_explore()
    st.session_state["_prev_mode"] = mode

    if mode == MODE_DOOR1:
        render_door1(flavors_by_type, mixin_items, item_to_cat)
    else:
        render_explore(flavors_by_type, mixin_items, item_to_cat)


if __name__ == "__main__":
    main()
