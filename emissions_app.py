"""
emissions_app.py — Website version (Streamlit)
==============================================

A web page where anyone can pick a bidding zone and a date/time window and get
the CO2 emissions per 15 minutes:
  * Method A: production-based emissions and intensity (direct combustion only)
  * Method B: intensity including imports (imports get the neighbour's
    production intensity)
  * for both: the emissions belonging to the electricity used in the zone

Run it locally with:   streamlit run emissions_app.py
(or double-click start_emissions_app.bat). It opens at http://localhost:8501
"""

import datetime as dt
import hashlib
import importlib

import altair as alt
import pandas as pd
import streamlit as st

import emissions_core as core

# A running server keeps helper files in memory, even after new code is pushed.
# Reloading them here makes sure the newest version is always used.
importlib.reload(core)

# A fingerprint of the calculation code. When emissions_core.py changes, results
# the server stored with the old code are not reused (in the cache or a session).
with open(core.__file__, "rb") as _f:
    CORE_VERSION = hashlib.md5(_f.read()).hexdigest()

# ── PAGE SETUP ────────────────────────────────────────────────────────────────

st.set_page_config(page_title="Electricity CO2 per bidding zone", layout="wide")

# Chart colours (a colour-blind-checked palette, used in a fixed order)
COLOURS = ["#257de0", "#f47230", "#00b894", "#f2a600",
           "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]

# The ~20 ENTSO-E production types are grouped into 8 so the chart stays readable
FUEL_GROUPS = {
    "Hydro": ["Hydro Run-of-river and pondage", "Hydro Water Reservoir", "Hydro Pumped Storage"],
    "Gas": ["Fossil Gas"],
    "Wind": ["Wind Onshore", "Wind Offshore"],
    "Solar": ["Solar"],
    "Nuclear": ["Nuclear"],
    "Bioenergy & other renewable": ["Biomass", "Other renewable", "Geothermal", "Marine"],
    "Other fossil & waste": ["Fossil Oil", "Fossil Oil shale", "Fossil Peat",
                                    "Fossil Coal-derived gas", "Waste", "Other",
                                    "Energy storage"],
    "Coal & lignite": ["Fossil Hard coal", "Fossil Brown coal/Lignite"],
}


def get_api_key() -> str:
    """On a public server the token is stored as a Streamlit 'secret';
    on your own PC it comes from the .env file."""
    try:
        if "ENTSOE_API_KEY" in st.secrets:
            return st.secrets["ENTSOE_API_KEY"]
    except Exception:
        pass  # no secrets file - that's fine locally
    return core.get_api_key()


# Remember results for an hour, so the same question asked twice (by anyone)
# is answered instantly instead of downloading everything again.
@st.cache_data(ttl=3600, show_spinner=False)
def run_calculation(zone, start_iso, end_iso, factors_items, defaults_items, version):
    # 'version' is the fingerprint of emissions_core.py (see the top of this file)
    # (Settings arrive as tuples because the cache needs values it can compare)
    return core.calculate_method_b(
        get_api_key(), zone, pd.Timestamp(start_iso), pd.Timestamp(end_iso),
        dict(factors_items), default_intensities=dict(defaults_items))


# ── CHART HELPERS ─────────────────────────────────────────────────────────────

def intensity_chart(table: pd.DataFrame) -> alt.Chart:
    """Line chart: Method A (production) vs Method B (consumption) intensity."""
    data = table[["method_A_intensity_gCO2_per_kWh",
                  "method_B_intensity_gCO2_per_kWh"]].rename(columns={
        "method_A_intensity_gCO2_per_kWh": "Method A: production",
        "method_B_intensity_gCO2_per_kWh": "Method B: incl. imports"})
    data = data.reset_index().melt("time", var_name="Series", value_name="gCO2/kWh")

    colour = alt.Color("Series:N", scale=alt.Scale(
        domain=["Method A: production", "Method B: incl. imports"], range=COLOURS[:2]),
        legend=alt.Legend(orient="top", title=None))
    base = alt.Chart(data).encode(x=alt.X("time:T", title=None))
    lines = base.mark_line(strokeWidth=2).encode(
        y=alt.Y("gCO2/kWh:Q", title="gCO2 per kWh"), color=colour)

    # Hover: a vertical rule + tooltip with both values at the nearest time
    hover = alt.selection_point(fields=["time"], nearest=True, on="pointerover",
                                empty=False, clear="pointerout")
    wide = table.reset_index()
    rule = alt.Chart(wide).mark_rule(color="#999").encode(
        x="time:T",
        opacity=alt.condition(hover, alt.value(1), alt.value(0)),
        tooltip=[alt.Tooltip("time:T", title="Time", format="%Y-%m-%d %H:%M"),
                 alt.Tooltip("method_A_intensity_gCO2_per_kWh:Q",
                             title="Method A (g/kWh)", format=".1f"),
                 alt.Tooltip("method_B_intensity_gCO2_per_kWh:Q",
                             title="Method B (g/kWh)", format=".1f")],
    ).add_params(hover)
    points = lines.mark_point(size=60, filled=True).encode(
        opacity=alt.condition(hover, alt.value(1), alt.value(0))).transform_filter(hover)
    return (lines + rule + points).properties(height=320)


def stacked_area(data: pd.DataFrame, value_title: str, colours: list) -> alt.Chart:
    """Stacked area chart. colours[i] belongs to data column i."""
    order = list(data.columns)
    long = data.reset_index().melt("time", var_name="Group", value_name="MWh")
    long["order"] = long["Group"].map(order.index)
    return alt.Chart(long).mark_area(stroke="white", strokeWidth=0.5).encode(
        x=alt.X("time:T", title=None),
        y=alt.Y("MWh:Q", title=value_title, stack="zero"),
        color=alt.Color("Group:N", scale=alt.Scale(domain=order, range=colours),
                        legend=alt.Legend(orient="top", title=None, columns=2,
                                          labelLimit=250, columnPadding=20)),
        order="order:Q",
        tooltip=[alt.Tooltip("time:T", title="Time", format="%Y-%m-%d %H:%M"),
                 "Group:N", alt.Tooltip("MWh:Q", format=",.1f")],
    ).properties(height=320)


def group_mix(mix: pd.DataFrame) -> pd.DataFrame:
    """Add up the production types into the 8 fuel groups (MWh)."""
    mix = mix.rename(columns=lambda c: c.replace(" (MWh)", ""))
    grouped = pd.DataFrame(index=mix.index)
    for group, types in FUEL_GROUPS.items():
        present = [t for t in types if t in mix.columns]
        if present:
            grouped[group] = mix[present].sum(axis=1)
    # Any type we did not expect goes into the "other" group
    known = {t for types in FUEL_GROUPS.values() for t in types}
    extra = [c for c in mix.columns if c not in known]
    if extra:
        name = "Other fossil & waste"
        grouped[name] = grouped.get(name, 0) + mix[extra].sum(axis=1)
    return grouped.loc[:, grouped.sum() > 0]


def imports_by_neighbour(table: pd.DataFrame) -> pd.DataFrame:
    """Net imports per neighbour (MWh); the smallest are folded into 'Other'."""
    cols = [c for c in table.columns if c.startswith("import_from_")]
    data = table[cols].rename(columns=lambda c: c.replace("import_from_", "").replace("_MWh", ""))
    data = data.loc[:, data.sum() > 0]
    data = data[data.sum().sort_values(ascending=False).index]
    if data.shape[1] > 8:
        keep = list(data.columns[:7])
        data["Other"] = data.drop(columns=keep).sum(axis=1)
        data = data[keep + ["Other"]]
    return data


# ── INPUTS ────────────────────────────────────────────────────────────────────

st.title("Electricity CO2 emissions per 15 minutes, per bidding zone")
st.caption("Data: ENTSO-E Transparency Platform. Emissions = direct combustion at the "
           "power plant (no upstream or downstream). **Method A** = the zone's own production only. "
           "**Method B** = also counts net imports, at the exporting neighbour's production intensity.")
# Link to the second page, which compares Method B with full flow tracing (Method C)
try:
    st.page_link("pages/Method_B_vs_C.py", label="How close is Method B to full flow tracing (Method C)? →")
except Exception:
    pass  # page not (yet) known to the server: just leave the link out

zones = core.list_zones()
yesterday = dt.date.today() - dt.timedelta(days=1)

col1, col2, col3, col4, col5 = st.columns([2, 1.2, 1, 1.2, 1])
zone = col1.selectbox("Bidding zone", zones, index=zones.index("SE_3"),
                      format_func=core.zone_label)
start_date = col2.date_input("Start date", yesterday)
start_time = col3.time_input("Start time", dt.time(0, 0), step=900)
end_date = col4.date_input("End date", yesterday)
end_time = col5.time_input("End time (incl.)", dt.time(23, 45), step=900)

time_zone = st.radio("Times are in", ["Europe/Brussels", "UTC"], horizontal=True,
                     help="Europe/Brussels = CET/CEST, the time used by European power markets.")

with st.expander("Settings: emission factors and default import intensities"):
    st.write("**Emission factors**: direct combustion, tCO2 per MWh of electricity. "
             "You can change them here for your own calculation.")
    factors_table = pd.read_csv(core.FACTORS_FILE)
    factors_table = st.data_editor(factors_table, hide_index=True, width="stretch",
                                   disabled=["production_type", "note"])

    st.write("**Default intensities**: used only for neighbours with *no* generation "
             "data on ENTSO-E. All other neighbours get their own calculated intensity "
             f"for each 15 minutes. A zone not listed here gets "
             f"{core.DEFAULT_IMPORT_INTENSITY} tCO2/MWh.")
    defaults_table = pd.read_csv(core.DEFAULTS_FILE)
    defaults_table = st.data_editor(defaults_table, hide_index=True, width="stretch",
                                    disabled=["zone", "note"])

start = pd.Timestamp(dt.datetime.combine(start_date, start_time), tz=time_zone)
# The end time is inclusive: 23:45 means "up to 24:00"
end = pd.Timestamp(dt.datetime.combine(end_date, end_time), tz=time_zone) + pd.Timedelta(minutes=15)

if st.button("Calculate", type="primary"):
    if not get_api_key():
        st.error("No ENTSO-E API token found. Add ENTSOE_API_KEY to the .env file "
                 "(or to the Streamlit secrets on a server).")
    else:
        factors = tuple(zip(factors_table["production_type"],
                            factors_table["tCO2_per_MWh"].astype(float)))
        defaults = tuple(zip(defaults_table["zone"],
                             defaults_table["tCO2_per_MWh"].astype(float)))
        try:
            with st.spinner("Downloading from ENTSO-E... (usually 20-60 seconds)"):
                result = run_calculation(zone, start.isoformat(), end.isoformat(),
                                         factors, defaults, version=CORE_VERSION)
            st.session_state["result"] = (zone, start, end, time_zone, result)
            st.session_state["result_version"] = CORE_VERSION
        except Exception as error:
            st.error(f"Could not calculate: {error}")

# ── RESULTS ───────────────────────────────────────────────────────────────────
# Results are kept in session_state so they stay on screen when you click
# the download button (Streamlit re-runs the script on every click).

# Forget a result made by an older version of the calculation code
if st.session_state.get("result_version") != CORE_VERSION:
    st.session_state.pop("result", None)

if "result" in st.session_state:
    r_zone, r_start, r_end, r_tz, (table, mix, info) = st.session_state["result"]
    summary = core.summarise(table)

    st.subheader(f"{core.zone_label(r_zone)}: {r_start:%Y-%m-%d %H:%M} to "
                 f"{r_end:%Y-%m-%d %H:%M} ({r_tz})")

    # Two rows of key figures: intensities first, then tonnes of CO2
    a_int = summary["Method A intensity (gCO2/kWh)"]
    b_int = summary["Method B intensity (gCO2/kWh)"]
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Method A intensity", f"{a_int:,.1f} g/kWh",
              help="Own production only: own emissions / own generation")
    m2.metric("Method B intensity", f"{b_int:,.1f} g/kWh",
              help="Imports included at each neighbour's production intensity")
    m3.metric("Difference B − A", f"{b_int - a_int:+,.1f} g/kWh")
    m4.metric("Net imports", f"{summary['Net imports (MWh)'] / 1000:,.1f} GWh",
              help=f"Exports: {summary['Exports (MWh)'] / 1000:,.1f} GWh")
    n1, n2, n3, n4 = st.columns(4)
    n1.metric("Production emissions", f"{summary['Production emissions (tCO2)']:,.0f} t",
              help="CO2 from the power plants in the zone")
    n2.metric("Consumption emissions (A)", f"{summary['Method A consumption emissions (tCO2)']:,.0f} t",
              help="Electricity used in the zone × Method A intensity")
    n3.metric("Consumption emissions (B)", f"{summary['Method B consumption emissions (tCO2)']:,.0f} t",
              help="Electricity used in the zone × Method B intensity")
    n4.metric("Consumption", f"{summary['Consumption (MWh)'] / 1000:,.1f} GWh",
              help="Own generation + net imports − exports")

    # Data-quality notes
    if info["fallback_neighbours"]:
        used = ", ".join(f"**{nb}** ({value} tCO2/MWh)"
                         for nb, value in info["fallback_neighbours"].items())
        st.warning(f"No generation data on ENTSO-E for some neighbours in this window. "
                   f"Their imports use the default intensity from Settings: {used}.")
    hourly = [z for z, minutes in info["resolution_min"].items() if minutes == 60]
    if hourly:
        st.info(f"Hourly data split evenly into four quarter-hours for: {', '.join(hourly)}.")
    if info["missing_slots"]:
        st.warning(f"{info['missing_slots']} quarter-hours have no generation data for {r_zone}.")
    if info["unknown_types"]:
        st.warning(f"No emission factor for: {', '.join(info['unknown_types'])} (counted as 0).")

    # Charts use local clock time without the time-zone suffix, for readable axes
    chart_table = table.copy()
    chart_table.index = chart_table.index.tz_localize(None).rename("time")
    chart_mix = mix.copy()
    chart_mix.index = chart_mix.index.tz_localize(None).rename("time")

    st.markdown("#### Carbon intensity per 15 minutes")
    st.altair_chart(intensity_chart(chart_table), width="stretch")

    left, right = st.columns(2)
    with left:
        st.markdown(f"#### Generation mix in {r_zone} (MWh per 15 min)")
        grouped = group_mix(chart_mix)
        # Each fuel group always keeps its own colour, even if another is missing
        group_colours = [COLOURS[list(FUEL_GROUPS).index(g)] for g in grouped.columns]
        st.altair_chart(stacked_area(grouped, "MWh", group_colours), width="stretch")
    with right:
        st.markdown(f"#### Net imports into {r_zone} by neighbour (MWh per 15 min)")
        imports = imports_by_neighbour(chart_table)
        if imports.empty:
            st.write("No net imports in this window.")
        else:
            st.altair_chart(stacked_area(imports, "MWh", COLOURS[:imports.shape[1]]),
                            width="stretch")

    st.markdown("#### Summary")
    st.table(pd.Series(summary).map("{:,.1f}".format).rename("Value"))

    st.markdown("#### 15-minute results")
    full = table.join(mix).round(3)
    st.dataframe(full, width="stretch", height=300)
    st.download_button("Download CSV", full.to_csv().encode("utf-8"),
                       file_name=f"emissions_{r_zone}_{r_start:%Y%m%d_%H%M}.csv",
                       mime="text/csv")

with st.expander("How is this calculated?"):
    st.markdown(f"""
**1. Method A: production-based (per 15 minutes)**
`emissions = Σ generation per fuel type (MWh) × emission factor (tCO2/MWh)`
`Method A intensity = emissions / total generation` (imports and exports are ignored)

**2. Method B: one-step import adjustment**
For every border, net import = physical flow in − physical flow out (only if positive).
Each import gets the neighbour's *production* intensity in the same 15 minutes:

`consumption intensity = (own emissions + Σ imports × neighbour intensity) / (own generation + Σ imports)`

Exports leave with the zone's mixed electricity, so they don't change the intensity.

**3. Consumption emissions (for both methods)**
`consumption = own generation + net imports − exports`
`consumption emissions = consumption × intensity` (Method A or Method B), per 15 minutes.

**Limitations**
- Method B ignores that a neighbour's power may itself be imported from a third zone.
- Zones that report hourly get the same value in all four quarter-hours.
- Neighbours with no ENTSO-E generation data (e.g. DK1, DK2, GB, TR, UA) get a fixed default
  intensity per zone (see Settings). Zones not in that table get {core.DEFAULT_IMPORT_INTENSITY} tCO2/MWh.
- ENTSO-E data can be incomplete or revised later. Maximum window: {core.MAX_DAYS} days.
- Consumption does not subtract storage charging (e.g. pumped hydro) or grid losses.
- This is a location-based figure. It does not include guarantees of origin.
""")

# Footer: licence and data source
st.caption("Code: [MIT License](https://github.com/jjborje/entsoe-co2-method-b/blob/main/LICENSE) · "
           "[Source code on GitHub](https://github.com/jjborje/entsoe-co2-method-b) · "
           "Data: [ENTSO-E Transparency Platform](https://transparency.entsoe.eu/). "
           "Emission factors are approximate; results are for information only.")
