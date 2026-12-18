"""
emissions_core.py — shared calculation code (used by the CLI and the website)
=============================================================================

What this file does, in plain English:

1. Downloads "actual generation per production type" for a bidding zone from
   the ENTSO-E Transparency Platform (MW per fuel type, every 15 minutes).
2. Multiplies each fuel type by a standard emission factor (direct combustion
   only, from emission_factors.csv) -> tonnes of CO2 produced in the zone.
   Method A (production-based): intensity = own emissions / own generation.
3. Method B (one-step import adjustment):
   - downloads the physical flows on every border of the zone,
   - works out how much was net IMPORTED from each neighbour,
   - gives those imports the neighbour's own PRODUCTION intensity,
   - and adds them to the zone's own production:

        consumption intensity = (own emissions + Σ imports × neighbour intensity)
                                / (own generation + Σ imports)

   Exports simply leave with the zone's mixed electricity, so they do not
   change the intensity.
4. For both methods: emissions that belong to the electricity USED in the zone
   = consumption (generation + imports - exports) × that method's intensity.

The CLI (emissions_cli.py) and the website (emissions_app.py) both call
calculate_method_b() below, so the maths is only written once.
"""

import os
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
from dotenv import load_dotenv
from entsoe import EntsoePandasClient
from entsoe.exceptions import NoMatchingDataError
from entsoe.mappings import NEIGHBOURS, Area

# Folder this file lives in (so we can find .env and emission_factors.csv)
HERE = os.path.dirname(os.path.abspath(__file__))
FACTORS_FILE = os.path.join(HERE, "emission_factors.csv")
DEFAULTS_FILE = os.path.join(HERE, "default_intensities.csv")

# A neighbour that has no generation data on ENTSO-E (e.g. GB after Brexit,
# Denmark since mid-2026, Turkey, Ukraine) gets the value from
# default_intensities.csv. A zone that is not in that table gets this value.
DEFAULT_IMPORT_INTENSITY = 0.40  # tCO2 per MWh

# Longest time window we allow in one request (keeps the website fast and
# stays well inside ENTSO-E's API limits).
MAX_DAYS = 31

QUARTER_HOUR = 0.25  # hours in one 15-minute slot (MW x 0.25 h = MWh)

# ── BIDDING ZONES ─────────────────────────────────────────────────────────────
# entsoe-py's neighbour list also contains old zones that no longer exist
# (e.g. the German-Austrian zone split in 2018) and areas that are not
# bidding zones. We clean those out here.

_OBSOLETE = {"DE_AT_LU", "IT_NORD_AT", "IT_NORD_FR", "IT_NORD_CH",
             "IT_BRNN", "IT_FOGN", "IT_ROSN", "IE", "NIE", "IT"}

# A few Italian / Greek links that point to old virtual zones are re-pointed
_FIXES = {
    "GR": ["AL", "BG", "IT_SUD", "MK", "TR"],
    "IT_SUD": ["IT_CSUD", "IT_CALA", "GR"],
    "IT_CALA": ["IT_SICI", "IT_SUD"],
    "IT_SICI": ["IT_CALA", "MT"],
}


def _build_neighbours() -> dict:
    """Return {zone: [neighbour zones]} for current bidding zones only."""
    result = {}
    for zone, neighbours in NEIGHBOURS.items():
        if zone in _OBSOLETE:
            continue
        cleaned = _FIXES.get(zone, [n for n in neighbours if n not in _OBSOLETE])
        result[zone] = sorted(set(cleaned))
    return result


ZONE_NEIGHBOURS = _build_neighbours()


def zone_label(zone: str) -> str:
    """Human-friendly label, e.g. 'SE_3 — SE3 BZ'."""
    meaning = Area[zone].meaning.split(" BZ")[0].split(",")[0]
    return f"{zone} - {meaning}"


def list_zones() -> list:
    """All bidding zones the tool supports, sorted alphabetically."""
    return sorted(ZONE_NEIGHBOURS)


# ── SETUP HELPERS ─────────────────────────────────────────────────────────────

def get_api_key() -> str:
    """Read the ENTSO-E token from the .env file next to this script
    (or from an environment variable called ENTSOE_API_KEY)."""
    load_dotenv(os.path.join(HERE, ".env"), override=False)
    return os.getenv("ENTSOE_API_KEY", "").strip()


def load_emission_factors(path: str = FACTORS_FILE) -> dict:
    """Read emission_factors.csv into {production type: tCO2 per MWh}."""
    table = pd.read_csv(path)
    return dict(zip(table["production_type"], table["tCO2_per_MWh"].astype(float)))


def load_default_intensities(path: str = DEFAULTS_FILE) -> dict:
    """Read default_intensities.csv into {zone: tCO2 per MWh}.
    These are used only for neighbours without ENTSO-E generation data."""
    table = pd.read_csv(path)
    return dict(zip(table["zone"], table["tCO2_per_MWh"].astype(float)))


def make_client(api_key: str) -> EntsoePandasClient:
    """Create the object that talks to the ENTSO-E API."""
    return EntsoePandasClient(api_key=api_key, retry_count=3, retry_delay=2)


# ── DATA DOWNLOAD ─────────────────────────────────────────────────────────────

def _to_quarter_hours(data, index: pd.DatetimeIndex):
    """Put any series/table onto a regular 15-minute timeline.

    Zones that report hourly get the same MW value in all four quarters
    of that hour (MW is an average power, so this is correct).
    Gaps longer than 45 minutes are left empty (NaN)."""
    data = data.resample("15min").mean()
    return data.reindex(index).ffill(limit=3)


def _resolution_minutes(raw_index: pd.DatetimeIndex) -> int:
    """Detect what resolution ENTSO-E delivered (15, 30 or 60 minutes)."""
    if len(raw_index) < 2:
        return 0
    return int(pd.Series(raw_index).diff().median().total_seconds() // 60)


def fetch_generation(client, zone, start, end, index):
    """Download generation per production type for one zone.

    Returns (table in MW with one column per production type, resolution).
    Raises NoMatchingDataError if the zone publishes no data. Any other
    problem (ENTSO-E down or too slow) is tried once more and then raised."""
    for attempt in range(2):
        try:
            raw = client.query_generation(zone, start=start, end=end)
            break
        except NoMatchingDataError:
            raise
        except Exception:
            if attempt == 1:
                raise

    # Some zones return two column levels: 'Actual Aggregated' (production)
    # and 'Actual Consumption' (e.g. pumping water up into storage).
    # We only want production.
    if isinstance(raw.columns, pd.MultiIndex):
        raw = raw.xs("Actual Aggregated", axis=1, level=1)

    raw = raw.T.groupby(level=0).sum(min_count=1).T  # merge duplicate columns
    raw = raw.clip(lower=0)                           # negative values = errors
    resolution = _resolution_minutes(raw.index)
    return _to_quarter_hours(raw, index), resolution


def fetch_flow(client, from_zone, to_zone, start, end, index):
    """Physical flow in MW from one zone to another.

    'No data' from ENTSO-E means no flow, so it counts as 0. Any other problem
    (e.g. ENTSO-E is down or too slow) is tried once more and then raised,
    because counting a failed download as 0 would give wrong results."""
    for attempt in range(2):
        try:
            flow = client.query_crossborder_flows(from_zone, to_zone, start=start, end=end)
            return _to_quarter_hours(flow, index).fillna(0.0)
        except NoMatchingDataError:
            return pd.Series(0.0, index=index)
        except Exception:
            if attempt == 1:
                raise


# ── CALCULATIONS ──────────────────────────────────────────────────────────────

def production_emissions(generation_mw: pd.DataFrame, factors: dict):
    """Turn a generation table (MW) into energy, emissions and intensity.

    Returns (DataFrame with generation_MWh / emissions_t / intensity_t_per_MWh,
             list of production types that had no emission factor)."""
    energy_mwh = generation_mw * QUARTER_HOUR
    unknown = [col for col in energy_mwh.columns if col not in factors]
    factor_row = pd.Series({col: factors.get(col, 0.0) for col in energy_mwh.columns})

    out = pd.DataFrame(index=generation_mw.index)
    out["generation_MWh"] = energy_mwh.sum(axis=1, min_count=1)
    out["emissions_t"] = (energy_mwh * factor_row).sum(axis=1, min_count=1)
    out["intensity_t_per_MWh"] = out["emissions_t"] / out["generation_MWh"].where(out["generation_MWh"] > 0)
    return out, unknown


def calculate_method_b(api_key, zone, start, end, factors,
                       default_intensities=None, default_intensity=DEFAULT_IMPORT_INTENSITY,
                       progress=None):
    """Run the full Method B calculation for one zone and one time window.

    start / end:          timezone-aware pandas Timestamps.
    default_intensities:  {zone: tCO2/MWh} for neighbours without ENTSO-E data
                          (from default_intensities.csv).
    default_intensity:    used for a zone that is not in that table.
    progress:             optional function(text) used to show what is happening.

    Returns (results table per 15 minutes, generation mix table, info dict).
    """
    def say(text):
        if progress:
            progress(text)

    if end <= start:
        raise ValueError("The end time must be after the start time.")
    if end - start > pd.Timedelta(days=MAX_DAYS):
        raise ValueError(f"Please choose a window of at most {MAX_DAYS} days.")

    client = make_client(api_key)
    index = pd.date_range(start, end, freq="15min", inclusive="left")
    neighbours = ZONE_NEIGHBOURS[zone]
    info = {"zone": zone, "neighbours": neighbours, "fallback_neighbours": {},
            "resolution_min": {}, "unknown_types": set()}

    # Step 1 — download everything at the same time (in parallel).
    # ENTSO-E answers each request slowly (often 5-15 seconds), so sending
    # them together instead of one by one makes the tool much faster.
    say(f"Downloading generation for {zone} and data for {len(neighbours)} "
        f"neighbours ({', '.join(neighbours)})...")
    with ThreadPoolExecutor(max_workers=10) as pool:
        own_job = pool.submit(fetch_generation, client, zone, start, end, index)
        gen_jobs = {nb: pool.submit(fetch_generation, client, nb, start, end, index)
                    for nb in neighbours}
        in_jobs = {nb: pool.submit(fetch_flow, client, nb, zone, start, end, index)
                   for nb in neighbours}
        out_jobs = {nb: pool.submit(fetch_flow, client, zone, nb, start, end, index)
                    for nb in neighbours}

        # Step 2 — the zone's own generation and emissions.
        # If this fails there is nothing to calculate, so the error is shown.
        try:
            own_mw, info["resolution_min"][zone] = own_job.result()
        except NoMatchingDataError as error:
            raise RuntimeError(f"ENTSO-E has no generation data for {zone} in this "
                               f"window.") from error
        except Exception as error:
            raise RuntimeError(f"Could not download the generation of {zone} from ENTSO-E "
                               f"({type(error).__name__}). ENTSO-E may be busy; please try "
                               f"again in a minute.") from error
        own, unknown = production_emissions(own_mw, factors)
        info["unknown_types"].update(unknown)

        # Step 3 — add up the imports and the emissions they bring with them
        say("Calculating...")
        table = pd.DataFrame(index=index)
        table["generation_MWh"] = own["generation_MWh"]
        table["production_emissions_tCO2"] = own["emissions_t"]
        # Method A: the zone's own production intensity (trade is ignored)
        table["method_A_intensity_gCO2_per_kWh"] = own["intensity_t_per_MWh"] * 1000

        total_import_mwh = pd.Series(0.0, index=index)
        total_import_t = pd.Series(0.0, index=index)
        total_export_mwh = pd.Series(0.0, index=index)

        defaults = default_intensities or {}
        for nb in neighbours:
            # This neighbour's default: its own row in the table, else the general value
            nb_default = defaults.get(nb, default_intensity)

            # The neighbour's production intensity (or its default if no data)
            try:
                nb_mw, info["resolution_min"][nb] = gen_jobs[nb].result()
                nb_prod, nb_unknown = production_emissions(nb_mw, factors)
                info["unknown_types"].update(nb_unknown)
                nb_intensity = nb_prod["intensity_t_per_MWh"]
            except NoMatchingDataError:
                info["fallback_neighbours"][nb] = nb_default  # remember value used
                nb_intensity = pd.Series(nb_default, index=index)
            except Exception as error:
                # The download failed (it is not that there is no data): stop,
                # rather than give this neighbour a rough default by mistake
                raise RuntimeError(
                    f"Could not download the generation of neighbour {nb} from ENTSO-E "
                    f"({type(error).__name__}). ENTSO-E may be busy; please try again "
                    f"in a minute.") from error

            # Net flow on this border: positive = import into our zone
            try:
                net_mw = in_jobs[nb].result() - out_jobs[nb].result()
            except Exception as error:
                raise RuntimeError(
                    f"Could not download the flows between {zone} and {nb} from ENTSO-E "
                    f"({type(error).__name__}). ENTSO-E may be busy; please try again "
                    f"in a minute.") from error
            import_mwh = net_mw.clip(lower=0) * QUARTER_HOUR
            export_mwh = (-net_mw).clip(lower=0) * QUARTER_HOUR

            # If the neighbour's intensity is missing for a slot, use the default
            nb_intensity = nb_intensity.fillna(nb_default)

            table[f"import_from_{nb}_MWh"] = import_mwh
            total_import_mwh += import_mwh
            total_import_t += import_mwh * nb_intensity
            total_export_mwh += export_mwh

    table["imports_MWh"] = total_import_mwh
    table["exports_MWh"] = total_export_mwh
    table["import_emissions_tCO2"] = total_import_t

    # Method B formula: imports bring the neighbour's production intensity with them
    supply = table["generation_MWh"] + total_import_mwh
    table["method_B_intensity_gCO2_per_kWh"] = (
        (table["production_emissions_tCO2"] + total_import_t) / supply.where(supply > 0) * 1000
    )

    # Electricity used in the zone = own generation + imports - exports.
    # The emissions that belong to it, under Method A and under Method B:
    table["consumption_MWh"] = table["generation_MWh"] + total_import_mwh - total_export_mwh
    for method in ("A", "B"):
        table[f"method_{method}_consumption_emissions_tCO2"] = (
            table["consumption_MWh"] * table[f"method_{method}_intensity_gCO2_per_kWh"] / 1000)

    # Name the time column (times stay in the time zone the user chose)
    table.index.name = "start_time"
    mix = (own_mw * QUARTER_HOUR).add_suffix(" (MWh)")
    mix.index.name = "start_time"
    info["unknown_types"] = sorted(info["unknown_types"])
    info["missing_slots"] = int(table["generation_MWh"].isna().sum())
    return table, mix, info


def summarise(table: pd.DataFrame) -> dict:
    """Totals and averages for the whole time window, for Method A and Method B."""
    gen = table["generation_MWh"].sum()
    imp = table["imports_MWh"].sum()
    prod_t = table["production_emissions_tCO2"].sum()
    imp_t = table["import_emissions_tCO2"].sum()
    nan = float("nan")
    return {
        "Generation (MWh)": gen,
        "Net imports (MWh)": imp,
        "Exports (MWh)": table["exports_MWh"].sum(),
        "Consumption (MWh)": table["consumption_MWh"].sum(),
        "Production emissions (tCO2)": prod_t,
        "Emissions in imports (tCO2)": imp_t,
        # Method A: own production only
        "Method A intensity (gCO2/kWh)": prod_t / gen * 1000 if gen else nan,
        "Method A consumption emissions (tCO2)": table["method_A_consumption_emissions_tCO2"].sum(),
        # Method B: imports get the neighbour's production intensity
        "Method B intensity (gCO2/kWh)": (prod_t + imp_t) / (gen + imp) * 1000 if (gen + imp) else nan,
        "Method B consumption emissions (tCO2)": table["method_B_consumption_emissions_tCO2"].sum(),
    }
