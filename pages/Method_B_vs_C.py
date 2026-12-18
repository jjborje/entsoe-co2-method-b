"""
pages/Method_B_vs_C.py — second page of the website: Method B vs Method C
=========================================================================

Streamlit shows every file in the 'pages' folder as an extra page of the
same app (in the menu on the left). This page has three tabs:

  1. Findings      - the comparison of B and C on four sample days, with charts
                     and the arguments (data: analysis_b_vs_c/daily_by_zone.csv,
                     made by compare_b_vs_c.py)
  2. Try a day     - the visitor picks one full day and a bidding zone, and the
                     page calculates A, B and C live for every 15 minutes
  3. Method        - how it is calculated, and the limits
"""

import datetime as dt
import importlib
import os

import altair as alt
import pandas as pd
import streamlit as st

import emissions_core as core
import flow_tracing as ft

# A running server keeps helper files in memory, even after new code is pushed.
# Reloading them here makes sure the newest version is always used.
importlib.reload(core)
importlib.reload(ft)

st.set_page_config(page_title="Method B vs C", layout="wide")

# Chart colours (colour-blind-checked palette): A grey, B blue, C orange
GREY, BLUE, ORANGE = "#9a9a9a", "#257de0", "#f47230"
SMALL_GAP = 10          # g CO2/kWh: what we call a "small" difference between B and C
FINDINGS_FILE = os.path.join(core.HERE, "analysis_b_vs_c", "daily_by_zone.csv")
FIRST_DAY = dt.date(2018, 10, 1)   # the DE-LU bidding zone exists from this day
MAX_DAYS_KEPT = 20                 # how many calculated days the server remembers


def get_api_key() -> str:
    """Token from Streamlit secrets on the server, or the .env file locally."""
    try:
        if "ENTSOE_API_KEY" in st.secrets:
            return st.secrets["ENTSOE_API_KEY"]
    except Exception:
        pass
    return core.get_api_key()


def legend(*items):
    """A small legend line: items are (symbol, colour, label)."""
    parts = [f'<span style="color:{c};font-size:1.2em">{s}</span>&nbsp;{label}' for s, c, label in items]
    st.markdown("&emsp;".join(parts), unsafe_allow_html=True)


# ── CHARTS ───────────────────────────────────────────────────────────────────

def dumbbell_chart(avg: pd.DataFrame) -> alt.Chart:
    """One row per zone: B as a solid blue dot, C as an orange ring, joined by a line.
    Zone labels include the gap C − B. Sorted by the size of the gap."""
    data = avg.copy()
    data["label"] = data.apply(lambda r: f"{r['zone']}  ({r['C_minus_B']:+.1f})", axis=1)
    data["low"] = data[["B", "C"]].min(axis=1)
    data["high"] = data[["B", "C"]].max(axis=1)
    order = list(data.sort_values("abs_gap", ascending=False)["label"])
    tooltip = [alt.Tooltip("zone:N", title="Zone"),
               alt.Tooltip("B:Q", title="Method B (g/kWh)", format=".1f"),
               alt.Tooltip("C:Q", title="Method C (g/kWh)", format=".1f"),
               alt.Tooltip("C_minus_B:Q", title="C − B (g/kWh)", format="+.1f"),
               alt.Tooltip("import_share_pct:Q", title="Imports, % of supply", format=".1f")]
    y = alt.Y("label:N", sort=order, title=None,
              axis=alt.Axis(labelLimit=200, labelOverlap=False, labelFontSize=11))
    base = alt.Chart(data).encode(y=y, tooltip=tooltip)
    line = base.mark_rule(color="#bbbbbb", strokeWidth=2).encode(x="low:Q", x2="high:Q")
    b_dot = base.mark_circle(size=45, color=BLUE, opacity=1).encode(x=alt.X("B:Q", title="g CO2/kWh"))
    c_ring = base.mark_point(size=130, filled=False, strokeWidth=2, color=ORANGE, opacity=1).encode(x="C:Q")
    return (line + b_dot + c_ring).properties(height=max(300, 22 * len(data)))


def abc_line_chart(zone_rows: pd.DataFrame) -> alt.Chart:
    """A, B and C every 15 minutes for one zone, with a hover line showing all three."""
    wide = zone_rows[["time", "A", "B", "C"]].copy()
    names = {"A": "A: production", "B": "Method B", "C": "Method C"}
    long = wide.melt("time", var_name="key", value_name="g CO2/kWh")
    long["Method"] = long["key"].map(names)
    colour = alt.Color("Method:N", scale=alt.Scale(domain=list(names.values()), range=[GREY, BLUE, ORANGE]),
                       legend=alt.Legend(orient="top", title=None))
    lines = alt.Chart(long).mark_line(strokeWidth=2).encode(
        x=alt.X("time:T", title=None, axis=alt.Axis(format="%H:%M")),
        y=alt.Y("g CO2/kWh:Q", title="g CO2 per kWh"), color=colour)

    hover = alt.selection_point(fields=["time"], nearest=True, on="pointerover",
                                empty=False, clear="pointerout")
    rule = alt.Chart(wide).mark_rule(color="#888").encode(
        x="time:T",
        opacity=alt.condition(hover, alt.value(1), alt.value(0)),
        tooltip=[alt.Tooltip("time:T", title="Time", format="%H:%M"),
                 alt.Tooltip("A:Q", title="A: production", format=".1f"),
                 alt.Tooltip("B:Q", title="Method B", format=".1f"),
                 alt.Tooltip("C:Q", title="Method C", format=".1f")],
    ).add_params(hover)
    points = lines.mark_point(size=50, filled=True).encode(
        opacity=alt.condition(hover, alt.value(1), alt.value(0))).transform_filter(hover)
    return (lines + rule + points).properties(height=340)


def gap_chart(zone_rows: pd.DataFrame) -> alt.Chart:
    """C − B every 15 minutes, as bars around zero."""
    data = zone_rows[["time", "B", "C"]].copy()
    data["C − B"] = data["C"] - data["B"]
    bars = alt.Chart(data).mark_bar(color=ORANGE).encode(
        x=alt.X("time:T", title=None, axis=alt.Axis(format="%H:%M")),
        y=alt.Y("C − B:Q", title="C − B, g CO2/kWh"),
        tooltip=[alt.Tooltip("time:T", title="Time", format="%H:%M"),
                 alt.Tooltip("C − B:Q", format="+.1f")])
    zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(color="#888").encode(y="y:Q")
    return (bars + zero).properties(height=200)


# ── PAGE ─────────────────────────────────────────────────────────────────────

st.title("Method B vs Method C: does full flow tracing change the answer?")
st.caption("**Method B** gives imports the neighbour's *production* intensity. **Method C** (full flow "
           "tracing) solves all of Europe at once, so imports carry the neighbour's *consumption* "
           "intensity, including what that neighbour imported itself. **A** is the zone's own "
           "production only. Same ENTSO-E data and direct-combustion emission factors for all three.")

tab_findings, tab_try, tab_method = st.tabs(["Findings", "Try a day and zone", "Method and limits"])

# ── TAB 1: FINDINGS ──────────────────────────────────────────────────────────
with tab_findings:
    daily = pd.read_csv(FINDINGS_FILE)
    days = sorted(daily["day"].unique())

    # Headline figures, worked out from the file
    total_supply = daily["supply_MWh"].sum()
    small = daily[daily["C_minus_B"].abs() < SMALL_GAP]
    share_supply = 100 * small["supply_MWh"].sum() / total_supply
    share_zone_days = 100 * len(small) / len(daily)
    worst = daily.loc[daily["C_minus_B"].abs().idxmax()]

    # Four-day average per zone (weighted by electricity supply)
    def zone_average(g):
        w = g["supply_MWh"]
        return pd.Series({"B": (g["B_gCO2_kWh"] * w).sum() / w.sum(),
                          "C": (g["C_gCO2_kWh"] * w).sum() / w.sum(),
                          "import_share_pct": g["import_share_pct"].mean(),
                          "supply_MWh": w.sum()})
    avg = daily.groupby("zone").apply(zone_average, include_groups=False).reset_index()
    avg["C_minus_B"] = avg["C"] - avg["B"]
    avg["abs_gap"] = avg["C_minus_B"].abs()
    big10 = avg.nlargest(10, "supply_MWh")
    transit = avg[avg["abs_gap"] >= 20].sort_values("abs_gap", ascending=False)
    transit_text = ", ".join(f"{r.zone} ({r.C_minus_B:+.0f} g)" for r in transit.itertuples())
    day_text = ", ".join(f"{pd.to_datetime(d).day} {pd.to_datetime(d):%b}" for d in days)

    st.markdown(
        f"Across **{avg['zone'].nunique()} bidding zones** on four sample days in "
        f"{pd.to_datetime(days[0]).year} ({day_text}), Method B and Method C are within "
        f"**{SMALL_GAP} g CO2/kWh** of each other for zones that together use "
        f"**{share_supply:.0f}%** of the electricity. Among the 10 largest zones, the four-day "
        f"average gap is at most **{big10['abs_gap'].max():.1f} g/kWh**.\n\n"
        f"The exceptions are **transit zones**, where much of what a neighbour exports was itself "
        f"imported: {transit_text}.")

    m1, m2, m3, m4 = st.columns(4)
    m1.metric(f"Supply within {SMALL_GAP} g", f"{share_supply:.1f}%",
              help="Share of electricity supply in zone-days where |C − B| is below the limit")
    m2.metric(f"Zone-days within {SMALL_GAP} g", f"{share_zone_days:.1f}%",
              help=f"Each of the {len(daily)} zone-days counted equally, small or large zone")
    m3.metric("Largest gap, 10 biggest zones", f"{big10['abs_gap'].max():.1f} g/kWh",
              help="Four-day average, among the 10 zones with the most electricity supply: "
                   + ", ".join(big10["zone"]))
    m4.metric("Largest daily gap", f"{abs(worst['C_minus_B']):.1f} g/kWh",
              help=f"{worst['zone']} on {worst['day']}")

    st.subheader("Methods B and C per bidding zone, average of the four days")
    st.caption("Sorted by the size of the gap; the number after each zone is C − B in g CO2/kWh. "
               "A blue dot inside an orange ring means B and C are almost equal.")
    legend(("●", BLUE, "Method B"), ("○", ORANGE, "Method C"))
    st.altair_chart(dumbbell_chart(avg), width="stretch")

    st.subheader("Why the transit zones differ")
    left, right = st.columns(2)
    left.markdown(
        "**Where C is lower than B (e.g. Latvia, Bosnia).** The zone imports from a neighbour whose "
        "own power plants are fossil-heavy, but that neighbour is at the same time passing on cleaner "
        "imports from further away. Estonia, for example, burns oil shale but also imports Nordic "
        "power through Finland. Method B charges Latvia for Estonian oil shale; Method C charges it "
        "for the mix that actually leaves Estonia.")
    right.markdown(
        "**Where C is higher than B (e.g. Hungary, Slovenia).** The zone imports from a neighbour "
        "that looks clean on its own generation, such as Slovakia (nuclear), or Austria and Croatia "
        "(hydro), while that neighbour passes on coal- and gas-based power from elsewhere. "
        "Method B misses this; Method C follows it.")
    st.info("**Conclusion.** Method B is a good stand-in for full flow tracing in the large zones that "
            "make up most of Europe's consumption. For zones on a through-route (e.g. the Baltics, "
            "Hungary, Slovenia, the Western Balkans) the difference is too large to ignore, and "
            "Method C should be used there. You can check any day and zone yourself in the "
            "**Try a day and zone** tab.")

    st.subheader("Largest differences")
    biggest = daily.reindex(daily["C_minus_B"].abs().sort_values(ascending=False).index)
    columns = {"zone": "Zone", "day": "Day", "A_gCO2_kWh": "A", "B_gCO2_kWh": "B", "C_gCO2_kWh": "C",
               "C_minus_B": "C − B", "C_minus_B_pct": "C − B %", "max_15min_abs_diff": "Max 15-min gap",
               "import_share_pct": "Imports % of supply"}
    st.dataframe(biggest[list(columns)].rename(columns=columns).head(15), hide_index=True, width="stretch")
    with st.expander(f"All {len(daily)} zone-days"):
        st.dataframe(biggest[list(columns)].rename(columns=columns), hide_index=True, width="stretch")
        st.download_button("Download CSV", daily.to_csv(index=False).encode("utf-8"),
                           file_name="b_vs_c_daily_by_zone.csv", mime="text/csv")

# ── TAB 2: TRY A DAY AND ZONE ────────────────────────────────────────────────
with tab_try:
    st.markdown("Pick one full day and a bidding zone. The page downloads **all of Europe** for that "
                "day (about 260 ENTSO-E requests, typically **3–6 minutes**) and calculates A, B and "
                "C for every 15 minutes. A day that someone already calculated is instant.")

    @st.cache_resource
    def day_store():
        """Calculated days, shared by all visitors: {day: (data, per_15min, outside_zones)}."""
        return {}

    def calculate_day(day: str):
        store = day_store()
        if day in store:
            return store[day]
        bar = st.progress(0.0, text="Starting download...")
        data = ft.download_europe_day(
            get_api_key(), day,
            progress=lambda done, total: bar.progress(done / total, text=f"Downloaded {done} of {total} parts..."))
        bar.progress(1.0, text="Calculating...")
        per_15min, outside = ft.calculate_abc(data, core.load_emission_factors(),
                                              core.load_default_intensities())
        bar.empty()
        if len(store) >= MAX_DAYS_KEPT:            # forget the oldest day
            store.pop(next(iter(store)))
        if not data["failed"]:                     # only keep complete downloads
            store[day] = (data, per_15min, outside)
        return data, per_15min, outside

    yesterday = dt.date.today() - dt.timedelta(days=1)
    zones = core.list_zones()
    c1, c2, c3 = st.columns([1, 1.5, 1])
    day = c1.date_input("Day (CET/CEST)", yesterday - dt.timedelta(days=1),
                        min_value=FIRST_DAY, max_value=yesterday)
    zone = c2.selectbox("Bidding zone", zones, index=zones.index("HU"), format_func=core.zone_label)
    c3.write("")
    c3.write("")
    go = c3.button("Calculate", type="primary")

    if go:
        if not get_api_key():
            st.error("No ENTSO-E API token found.")
        else:
            try:
                st.session_state["abc"] = (day.isoformat(), zone, calculate_day(day.isoformat()))
            except Exception as error:
                st.error(f"Could not calculate: {error}")

    if "abc" in st.session_state:
        r_day, r_zone, (data, per_15min, outside) = st.session_state["abc"]
        rows = per_15min[per_15min["zone"] == r_zone].copy()
        st.subheader(f"{core.zone_label(r_zone)}, {r_day}")

        if data["failed"]:
            st.warning("Some downloads failed (ENTSO-E may be busy), so this day is not stored and the "
                       f"result may be incomplete: {', '.join(data['failed'])}. Try again in a minute.")
        if rows.empty:
            st.error(f"ENTSO-E has no generation data for {r_zone} on {r_day}, so A, B and C can't be "
                     "calculated for it.")
        else:
            summary = ft.daily_summary(per_15min).loc[r_zone]
            k1, k2, k3, k4 = st.columns(4)
            k1.metric("A: production", f"{summary['A_gCO2_kWh']:.1f} g/kWh")
            k2.metric("Method B", f"{summary['B_gCO2_kWh']:.1f} g/kWh")
            k3.metric("Method C", f"{summary['C_gCO2_kWh']:.1f} g/kWh")
            k4.metric("C − B (daily)", f"{summary['C_minus_B']:+.1f} g/kWh",
                      help=f"Largest 15-minute gap: {summary['max_15min_abs_diff']:.1f} g/kWh. "
                           f"Imports: {summary['import_share_pct']:.1f}% of supply.")

            rows["time"] = rows["time"].dt.tz_localize(None)   # local clock time for the axis
            st.markdown("#### A, B and C every 15 minutes")
            st.altair_chart(abc_line_chart(rows), width="stretch")
            st.markdown("#### Gap between C and B every 15 minutes")
            st.altair_chart(gap_chart(rows), width="stretch")

            st.markdown("#### Where the imports came from")
            st.caption("If a neighbour's own production (A) and the mix it passed on (C) differ a lot, "
                       "Methods B and C will differ for this zone. Daily averages, g CO2/kWh.")
            sources = ft.import_sources(data, r_zone, per_15min, core.load_default_intensities())
            if sources.empty:
                st.write("No net imports on this day, so A, B and C are the same.")
            else:
                st.dataframe(sources.rename(columns={
                    "neighbour": "Neighbour", "net_import_MWh": "Net import (MWh)",
                    "neighbour_production_A": "Neighbour's own production (A)",
                    "mix_it_passed_on_C": "Mix it passed on (C)"}), hide_index=True, width="stretch")
            if outside:
                st.caption("No ENTSO-E generation data that day (fixed default intensity used, same in "
                           f"B and C): {', '.join(outside)}.")
            st.download_button("Download 15-minute values (CSV)", rows.to_csv(index=False).encode("utf-8"),
                               file_name=f"abc_{r_zone}_{r_day}.csv", mime="text/csv")

# ── TAB 3: METHOD ────────────────────────────────────────────────────────────
with tab_method:
    st.markdown(f"""
**Data.** ENTSO-E Transparency Platform: actual generation per production type and physical
cross-border flows for every bidding zone and border, in 15-minute steps. Zones that report hourly
have each hour split into four quarter-hours.

**Emissions.** Direct combustion at the power plant only (no upstream or downstream), using the
factors in `emission_factors.csv`. Biomass counts as zero.

**Net imports.** Per border: flow in minus flow out, when positive. The same for B and C.

**A — production:** own emissions / own generation.

**B — one-step import adjustment:**
`(own emissions + Σ imports × neighbour's production intensity) / (own generation + Σ imports)`

**C — full flow tracing:** for every 15 minutes one equation per zone,
`C_zone × (own generation + imports) = own emissions + Σ imports × C_neighbour`,
solved for all zones together. Exports leave with the zone's mixed electricity. A check confirmed
that it allocates exactly the emissions that were produced.

**Zones without ENTSO-E data** (e.g. GB, TR, UA, MT, RU, BY, and since mid-2026 DK1/DK2) count as
outside sources with the fixed values in `default_intensities.csv`, in both B and C. Their through-flows
can't be traced, so B and C are identical at those borders.

**Limits.** The findings are based on four sample days, not a full year; gaps change with weather and
prices. ENTSO-E data can be incomplete or revised later.

**Code.** `flow_tracing.py` and `compare_b_vs_c.py` in
[github.com/jjborje/entsoe-co2-method-b](https://github.com/jjborje/entsoe-co2-method-b) (MIT License).
Data: [ENTSO-E Transparency Platform](https://transparency.entsoe.eu/).
""")
