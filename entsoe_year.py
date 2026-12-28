"""
entsoe_year.py — Store a full year of ENTSO-E data, then run Method A/B/C on it
===============================================================================

Put this file in the same folder as flow_tracing.py and emissions_core.py.

  python entsoe_year.py download 2026              all finished months of 2026
  python entsoe_year.py download 2026 --prices     also day-ahead prices and load
  python entsoe_year.py status 2026                what is stored, and what is missing
  python entsoe_year.py denmark 2026               Danish generation: ENTSO-E against Energinet
  python entsoe_year.py calculate 2026             A, B and C for every zone and quarter-hour
  python entsoe_year.py calculate 2026 --denmark gaps          ENTSO-E for Denmark where it has data

Safe to stop and start again: a finished month is never downloaded twice.
A month is fetched again only if something failed, or if it was fetched less
than SETTLE_DAYS after the month ended (late data keeps coming in for a while).

Files are written to  data/<year>/  next to this script, or to the folder in the
environment variable ENTSOE_DATA_DIR. One small Parquet file per month and data
type, in MW (prices in the zone's currency per MWh), 15-minute steps, UTC.

The maths is not repeated here: calculate uses calculate_abc() in flow_tracing.py.

Where ENTSO-E's generation is missing or doubtful, calculate does this:
  1. Denmark: hourly figures from Energinet all year. ENTSO-E stopped publishing DK_1 and
     DK_2 on 4 November 2026. In January-August 2026 its emissions for DK_2 were about twice
     Energinet's, mostly because it has twice as much generation from waste.
  2. Another zone without data for a day counts as a neighbour with a fixed intensity:
     its own average that month if at least half the month has data, else its own
     average for the year. The zone itself gets no result for that day.
  3. A zone with no data all year: the value in default_intensities.csv.

Emission factors come from emission_factors.csv, except those in ZONE_FACTORS below.
"Other" in the Netherlands and Lithuania is also corrected, see split_dutch_other()
and remove_double_storage(). The stored files are never changed, only the calculation.
"""

import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed

import pandas as pd
import requests
from entsoe.exceptions import NoMatchingDataError

import emissions_core as core
import flow_tracing as ft

SETTLE_DAYS = 7          # refetch a month that was downloaded sooner than this after it ended
WORKERS = 8              # requests at the same time
MIN_GAP_SECONDS = 0.2    # at most 300 requests a minute (ENTSO-E's limit is 400)
MONTH_AVERAGE_FROM = 0.5 # share of a month that must have data before its average is used

# Emission factors (t CO2/MWh) that differ from emission_factors.csv in some zones.
# Sweden:      nearly all fuel-based generation. 0.15 = the factors in emission_factors.csv
#              applied to the fuels Sweden burns (Eurostat nrg_bal_peh: 0.15-0.16 for 2022-2025).
# Netherlands: only the fuel part, see split_dutch_other(). Mostly gas, some biomass, waste and
#              refinery gas (Dutch statistics, CBS 84575NED, less what ENTSO-E lists by fuel).
# Finland:     makes total emissions match Eurostat's monthly fuel statistics for 2026.
# Lithuania:   the fuels listed separately already cover the emissions in Eurostat's statistics.
ZONE_FACTORS = {"SE_1": {"Other": 0.15}, "SE_2": {"Other": 0.15}, "SE_3": {"Other": 0.15},
                "SE_4": {"Other": 0.15}, "NL": {"Other": 0.33}, "FI": {"Other": 0.33},
                "LT": {"Other": 0.0}}
DUTCH_WIND_IN_OTHER = 1.34   # MW onshore wind in "Other" per MW reported as onshore wind (CBS, Jan-Sep 2026)

# Energinet (Energi Data Service): hourly generation by fuel for the two Danish zones
ENERGINET_URL = "https://api.energidataservice.dk/dataset/GenerationProdTypeExchange"
ENERGINET_ZONES = {"DK1": "DK_1", "DK2": "DK_2"}
ENERGINET_FUELS = {      # ENTSO-E counts biogas as biomass
    "OffshoreWindPower": "Wind Offshore", "OnshoreWindPower": "Wind Onshore",
    "HydroPower": "Hydro Run-of-river and pondage", "SolarPower": "Solar",
    "Biomass": "Biomass", "Biogas": "Biomass", "Waste": "Waste",
    "FossilGas": "Fossil Gas", "FossilOil": "Fossil Oil", "FossilHardCoal": "Fossil Hard coal",
}                        # SolarPowerSelfCon is left out: it never reaches the grid


# ── WHERE THINGS ARE ─────────────────────────────────────────────────────────

def folder(year):
    base = os.getenv("ENTSOE_DATA_DIR") or os.path.join(core.HERE, "data")
    return os.path.join(base, str(year))


def file_for(year, kind, month):
    return os.path.join(folder(year), f"{kind}_{year}-{month:02d}.parquet")


def month_span(year, month):
    """Start and end of a calendar month in Brussels time."""
    start = pd.Timestamp(year=year, month=month, day=1, tz=ft.TIME_ZONE)
    return start, start + pd.offsets.MonthBegin(1)


def read_log(year):
    path = os.path.join(folder(year), "log.json")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_log(year, log):
    path = os.path.join(folder(year), "log.json")
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(log, f, indent=1)
    os.replace(path + ".tmp", path)


# ── DOWNLOAD ─────────────────────────────────────────────────────────────────

_gate, _last = threading.Lock(), [0.0]


def _wait_turn():
    """Space out the requests so we stay under ENTSO-E's limit."""
    with _gate:
        pause = _last[0] + MIN_GAP_SECONDS - time.monotonic()
        if pause > 0:
            time.sleep(pause)
        _last[0] = time.monotonic()


def _fetch(func, tries=3):
    """Run one request; wait and try again if it fails for a reason other than 'no data'."""
    for attempt in range(tries):
        _wait_turn()
        try:
            return func()
        except NoMatchingDataError:
            raise
        except Exception:
            if attempt == tries - 1:
                raise
            time.sleep(10 * (attempt + 1))


def _jobs(client, kind, start, end, index):
    """{name: function} for every request one month of one data type needs."""
    def one_column(series, name):
        if isinstance(series, pd.DataFrame):
            series = series.iloc[:, 0]
        return core._to_quarter_hours(series.tz_convert("UTC"), index).to_frame(name)

    def generation(zone):
        # Two requests of about half a month each. entsoe-py splits some months in two
        # by itself, and mixes up generation and pumping if a zone reported pumping in
        # only one of the parts (seen with entsoe-py 1.0.0).
        middle = start + pd.DateOffset(days=15)
        parts = []
        for a, b in ((start, middle), (middle, end)):
            try:
                parts.append(core.fetch_generation(
                    client, zone, a, b, index[(index >= a) & (index < b)])[0])
            except NoMatchingDataError:
                pass
        if not parts:
            raise NoMatchingDataError
        table = pd.concat(parts).reindex(index)
        return table.rename(columns=lambda fuel: f"{zone}|{fuel}")

    if kind == "generation":
        return {z: lambda z=z: generation(z) for z in ft.all_zones()}
    if kind == "flows":
        pairs = [p for a, b in ft.all_borders() for p in ((a, b), (b, a))]
        return {f"{a}>{b}": lambda a=a, b=b: one_column(
            client.query_crossborder_flows(a, b, start=start, end=end), f"{a}>{b}") for a, b in pairs}
    if kind == "prices":
        return {z: lambda z=z: one_column(
            client.query_day_ahead_prices(z, start=start, end=end), z) for z in ft.all_zones()}
    if kind == "load":
        return {z: lambda z=z: one_column(
            client.query_load(z, start=start, end=end), z) for z in ft.all_zones()}
    raise ValueError(kind)


def _mixed_up(table):
    """Zones stored with the library's mixed-up column names, e.g. "NO_2|('Solar', ...)"."""
    return sorted({c.split("|")[0] for c in table.columns if "|(" in c})


def find_mixed_up(year, month):
    path = file_for(year, "generation", month)
    return _mixed_up(pd.read_parquet(path)) if os.path.exists(path) else []


def download_month(client, year, month, kind, entry):
    """Fetch one month of one data type. Keeps what earlier runs already got
    when only some requests failed. Returns the log entry for the month."""
    start, end = month_span(year, month)
    index = pd.date_range(start, end, freq="15min", inclusive="left").tz_convert("UTC")
    path = file_for(year, kind, month)
    jobs = _jobs(client, kind, start, end, index)

    tables, no_data, failed = [], [], []
    only_failed = bool(entry and entry["failed"] and entry["settled"] and os.path.exists(path))
    if only_failed:
        old = pd.read_parquet(path)
        tables = [old[[c for c in old.columns if c.split("|")[0] not in entry["failed"]]]]
        no_data = list(entry["no_data"])
        jobs = {name: job for name, job in jobs.items() if name in entry["failed"]}

    fetched_at = pd.Timestamp.now(tz="UTC")
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        running = {pool.submit(_fetch, job): name for name, job in jobs.items()}
        for done, future in enumerate(as_completed(running), start=1):
            name = running[future]
            try:
                tables.append(future.result())
            except NoMatchingDataError:
                no_data.append(name)
            except Exception as error:
                failed.append(name)
                print(f"\n    {name}: {type(error).__name__}: {str(error)[:100]}")
            print(f"\r  {year}-{month:02d} {kind:<10} {done}/{len(jobs)}", end="", flush=True)
    print()

    if tables:
        table = pd.concat(tables, axis=1).sort_index(axis=1).astype("float32")
        table.index.name = "time"
        table.to_parquet(path + ".tmp", compression="zstd")
        os.replace(path + ".tmp", path)
    return {"fetched": fetched_at.isoformat(timespec="seconds"),
            "settled": bool(fetched_at >= end + pd.Timedelta(days=SETTLE_DAYS)),
            "no_data": sorted(no_data), "failed": sorted(failed)}


def _ask_energinet(start, end, tries=4):
    """Danish generation from start to end, all in one request: Energinet accepts
    only about one every two minutes."""
    params = {"start": start.strftime("%Y-%m-%dT%H:%M"), "end": end.strftime("%Y-%m-%dT%H:%M"),
              "sort": "TimeUTC", "limit": 0}
    for attempt in range(tries):
        problem = None
        try:
            answer = requests.get(ENERGINET_URL, params=params, timeout=120)
            if answer.status_code == 429:
                problem = "Energinet asks us to wait"
            else:
                answer.raise_for_status()
                return pd.DataFrame(answer.json()["records"])
        except (requests.ConnectionError, requests.Timeout) as error:
            problem = type(error).__name__
        if attempt < tries - 1:
            print(f"  {problem}, trying again in 130 seconds")
            time.sleep(130)
    raise RuntimeError(problem)


def _energinet_month(records, year, month):
    """One month in the same form as the ENTSO-E generation table, and a log entry."""
    start, end = month_span(year, month)
    index = pd.date_range(start, end, freq="15min", inclusive="left").tz_convert("UTC")
    hours = pd.date_range(start, end, freq="h", inclusive="left").tz_convert("UTC")
    records = records.assign(TimeUTC=pd.to_datetime(records["TimeUTC"], utc=True))
    tables, settled = [], True
    for area, zone in ENERGINET_ZONES.items():
        part = records[(records["PriceArea"] == area) & records["TimeUTC"].isin(hours)]
        part = part.drop_duplicates("TimeUTC").set_index("TimeUTC").sort_index()
        # "Initial" figures are live measurements, replaced by settled ones after 8-10 days
        settled &= len(part) == len(hours) and not (part["Version"] == "Initial").any()
        fuels = part[list(ENERGINET_FUELS)].apply(pd.to_numeric).clip(lower=0)
        fuels = fuels.rename(columns=ENERGINET_FUELS).T.groupby(level=0).sum(min_count=1).T
        # MWh in an hour = average MW, so each quarter-hour gets the same value
        tables.append(core._to_quarter_hours(fuels, index).rename(columns=lambda f: f"{zone}|{f}"))
    table = pd.concat(tables, axis=1).astype("float32")
    table.index.name = "time"
    return table, bool(settled)


def download_energinet(year, log):
    """Fetch Danish generation from the first month that is missing or not settled yet."""
    now = pd.Timestamp.now(tz="UTC")
    finished = [m for m in range(1, 13) if month_span(year, m)[1] <= now]
    todo = [m for m in finished if not log.get(f"energinet_{m:02d}", {}).get("settled")]
    if not todo:
        return
    months = range(todo[0], finished[-1] + 1)
    try:
        records = _ask_energinet(month_span(year, months[0])[0], month_span(year, months[-1])[1])
        for month in months:
            table, settled = _energinet_month(records, year, month)
            path = file_for(year, "energinet", month)
            table.to_parquet(path + ".tmp", compression="zstd")
            os.replace(path + ".tmp", path)
            log[f"energinet_{month:02d}"] = {"fetched": now.isoformat(timespec="seconds"), "settled": settled}
    except Exception as error:
        print(f"  Energinet failed, run download again: {type(error).__name__}: {str(error)[:100]}")
        return
    finally:
        write_log(year, log)
    print(f"  Energinet, Denmark {year}-{months[0]:02d} to {year}-{months[-1]:02d}: done")


def download(year, kinds):
    api_key = core.get_api_key()
    if not api_key:
        sys.exit("No ENTSO-E token found. Put ENTSOE_API_KEY=... in the .env file next to this script.")
    client = core.make_client(api_key)
    os.makedirs(folder(year), exist_ok=True)
    # Keep the raw data out of git: not all of it may be republished
    with open(os.path.join(os.path.dirname(folder(year)), ".gitignore"), "w") as f:
        f.write("*\n")
    log, now = read_log(year), pd.Timestamp.now(tz="UTC")
    for month in range(1, 13):
        if month_span(year, month)[1] > now:
            print(f"  {year}-{month:02d} is not finished yet: run this again later")
            break
        for kind in kinds:
            key = f"{kind}_{month:02d}"
            entry = log.get(key)
            if entry and kind == "generation":
                damaged = find_mixed_up(year, month)
                if damaged:
                    print(f"  {year}-{month:02d} generation mixed with pumping, fetching again: {', '.join(damaged)}")
                    entry = {**entry, "failed": sorted(set(entry["failed"]) | set(damaged))}
            if entry and entry["settled"] and not entry["failed"]:
                continue
            log[key] = download_month(client, year, month, kind, entry)
            write_log(year, log)
    download_energinet(year, log)
    status(year)


# ── WHAT IS STORED ───────────────────────────────────────────────────────────

def status(year):
    log = read_log(year)
    if not log:
        print(f"Nothing stored for {year} in {folder(year)}")
        return
    size = sum(os.path.getsize(os.path.join(folder(year), f)) for f in os.listdir(folder(year)))
    print(f"\n{folder(year)}: {size / 1e6:.0f} MB")
    for kind in ("generation", "flows", "prices", "load"):
        months = [m for m in range(1, 13) if f"{kind}_{m:02d}" in log]
        if not months:
            continue
        print(f"\n{kind}: months stored {', '.join(str(m) for m in months)}")
        for m in months:
            entry = log[f"{kind}_{m:02d}"]
            if entry["failed"]:
                print(f"  {m:02d}: FAILED, run download again: {', '.join(entry['failed'])}")
            if not entry["settled"]:
                print(f"  {m:02d}: fetched soon after the month ended, will be refreshed next time")
        if kind in ("generation", "load"):
            # Zones without any data: say so once if it is the same all year
            empty = {m: set(log[f"{kind}_{m:02d}"]["no_data"]) for m in months}
            always = set.intersection(*empty.values())
            if always:
                print(f"  no data in any month: {', '.join(sorted(always))}")
            for m in months:
                if empty[m] - always:
                    print(f"  {m:02d}: no data at all: {', '.join(sorted(empty[m] - always))}")
                table = pd.read_parquet(file_for(year, kind, m))
                if _mixed_up(table):
                    print(f"  {m:02d}: generation mixed with pumping, run download again: {', '.join(_mixed_up(table))}")
                gaps = _gaps(table)
                if gaps:
                    print(f"  {m:02d}: missing quarter-hours: " + ", ".join(f"{z} {p:.0f} %" for z, p in gaps))
    months = [m for m in range(1, 13) if f"energinet_{m:02d}" in log]
    print(f"\nDenmark from Energinet: months stored {', '.join(str(m) for m in months) or 'none, run download again'}")
    early = [m for m in months if not log[f"energinet_{m:02d}"]["settled"]]
    if early:
        print(f"  first figures only, will be refreshed next time: {', '.join(str(m) for m in early)}")


def _gaps(table, above=1.0):
    """Zones that lack more than `above` percent of the quarter-hours in a month."""
    out = []
    for zone in sorted({c.split("|")[0] for c in table.columns}):
        part = table[[c for c in table.columns if c.split("|")[0] == zone]]
        missing = 100 * part.isna().all(axis=1).mean()
        if missing > above:
            out.append((zone, missing))
    return out


# ── FILL THE GAPS ────────────────────────────────────────────────────────────

def _zone_part(table, zone):
    """One zone's columns, named by production type only."""
    part = table[[c for c in table.columns if c.startswith(zone + "|")]]
    return part.rename(columns=lambda c: c.split("|", 1)[1])


def split_dutch_other(table):
    """Most Dutch solar power and over half the onshore wind are reported as "Other".
    Move them to their own types, so that only the part from fuels stays in "Other".

    Wind follows the reported onshore wind. In the dark, the rest is fuel. In daylight the
    fuel part is drawn as a straight line from sunrise to sunset, and what lies above is solar."""
    if not {"NL|Other", "NL|Wind Onshore", "NL|Solar"} <= set(table.columns):
        return table
    other = table["NL|Other"]
    wind = DUTCH_WIND_IN_OTHER * table["NL|Wind Onshore"].fillna(0)
    dark = table["NL|Solar"].fillna(0) <= 1
    fuel = (other - wind).clip(lower=0).where(dark).interpolate("time", limit_direction="both")
    fuel = fuel.clip(upper=other)
    wind = wind.clip(upper=other - fuel)
    return table.assign(**{"NL|Other": fuel,
                           "NL|Wind Onshore": table["NL|Wind Onshore"].add(wind, fill_value=0),
                           "NL|Solar": table["NL|Solar"].add(other - fuel - wind, fill_value=0)})


def remove_double_storage(table):
    """Lithuania's "Other" includes the battery discharge that is also listed as "Energy storage"."""
    if not {"LT|Other", "LT|Energy storage"} <= set(table.columns):
        return table
    other = table["LT|Other"] - table["LT|Energy storage"].fillna(0)
    return table.assign(**{"LT|Other": other.clip(lower=0)})


def load_factors():
    """emission_factors.csv plus the zone factors, under names like "Other (SE_4)"."""
    own = {f"{fuel} ({zone})": value for zone, fuels in ZONE_FACTORS.items() for fuel, value in fuels.items()}
    return {**core.load_emission_factors(), **own}


def _name_zone_factors(column):
    """"SE_4|Other" becomes "SE_4|Other (SE_4)", so that it gets the zone's own factor."""
    zone, fuel = column.split("|", 1)
    return f"{column} ({zone})" if fuel in ZONE_FACTORS.get(zone, {}) else column


def load_generation(year, month, denmark="energinet"):
    """Stored generation with Denmark from Energinet, and the number of quarter-hours
    taken from there per Danish zone. denmark="gaps": only where ENTSO-E has nothing.
    Use it with load_factors(): some columns are renamed to get a zone's own factor."""
    table = pd.read_parquet(file_for(year, "generation", month)).astype("float64")
    table = remove_double_storage(split_dutch_other(table)).rename(columns=_name_zone_factors)
    path, filled = file_for(year, "energinet", month), {}
    if not os.path.exists(path):
        return table, filled
    energinet = pd.read_parquet(path).astype("float64").reindex(table.index)
    for zone in ENERGINET_ZONES.values():
        own, other = _zone_part(table, zone), _zone_part(energinet, zone)
        use = other.notna().any(axis=1)
        if denmark == "gaps":
            use &= own.isna().all(axis=1)
        if not use.any():
            continue
        fuels = own.columns.union(other.columns)
        merged = own.reindex(columns=fuels).where(~use, other.reindex(columns=fuels))
        table = pd.concat([table.drop(columns=[f"{zone}|{c}" for c in own.columns]),
                           merged.rename(columns=lambda f: f"{zone}|{f}")], axis=1)
        filled[zone] = int(use.sum())
    return table, filled


def own_averages(year, months, denmark):
    """{month: {zone: (t CO2/MWh, basis)}} for the days a zone has no data."""
    factors = load_factors()
    emissions, energy, share = {}, {}, {}
    for month in months:
        table, _ = load_generation(year, month, denmark)
        for zone in ft.all_zones():
            part = _zone_part(table, zone)
            if part.empty:
                continue
            p, _ = core.production_emissions(part, factors)
            emissions[zone, month], energy[zone, month] = p["emissions_t"].sum(), p["generation_MWh"].sum()
            share[zone, month] = part.notna().any(axis=1).mean()
    out = {month: {} for month in months}
    for zone in {z for z, _ in energy}:
        total = sum(v for (z, _), v in energy.items() if z == zone)
        if total <= 0:
            continue
        year_average = sum(v for (z, _), v in emissions.items() if z == zone) / total
        for month in months:
            if share.get((zone, month), 0) >= MONTH_AVERAGE_FROM and energy[zone, month] > 0:
                out[month][zone] = (emissions[zone, month] / energy[zone, month], "own average, month")
            else:
                out[month][zone] = (year_average, "own average, year")
    return out


def other_share(year, months, denmark):
    """How much of each zone's own emissions comes from the unspecified type "Other"."""
    factors, total, other, energy = load_factors(), {}, {}, {}
    for month in months:
        table, _ = load_generation(year, month, denmark)
        for column, mw in table.sum().items():
            zone, fuel = column.split("|", 1)
            kt = mw * core.QUARTER_HOUR * factors.get(fuel, 0.0) / 1000
            total[zone] = total.get(zone, 0) + kt
            if fuel.split(" (")[0] == "Other":
                other[zone] = other.get(zone, 0) + kt
                energy[zone] = energy.get(zone, 0) + mw * core.QUARTER_HOUR / 1000
    rows = [{"zone": z, "Other GWh": energy[z], "t_per_MWh": kt / energy[z],
             "Other kt": kt, "all kt": total[z], "share_pct": 100 * kt / total[z]}
            for z, kt in other.items() if energy[z] > 0 and total[z] > 0]
    columns = ["zone", "Other GWh", "t_per_MWh", "Other kt", "all kt", "share_pct"]
    return pd.DataFrame(rows, columns=columns).sort_values("share_pct", ascending=False)


def compare_denmark(year):
    """Danish generation from both sources, for the quarter-hours both have."""
    log, factors = read_log(year), core.load_emission_factors()
    months = [m for m in range(1, 13) if f"generation_{m:02d}" in log and f"energinet_{m:02d}" in log]
    if not months:
        sys.exit(f"No Energinet data stored for {year}. Run: python entsoe_year.py download {year}")
    rows, last = [], None
    for month in months:
        entsoe = pd.read_parquet(file_for(year, "generation", month)).astype("float64")
        energinet = pd.read_parquet(file_for(year, "energinet", month)).astype("float64").reindex(entsoe.index)
        fuels = {}
        for zone in ENERGINET_ZONES.values():
            a, b = _zone_part(entsoe, zone), _zone_part(energinet, zone)
            both = a.notna().any(axis=1) & b.notna().any(axis=1)
            if not both.any():
                continue
            pa, _ = core.production_emissions(a[both], factors)
            pb, _ = core.production_emissions(b[both], factors)
            ga, gb = pa["generation_MWh"].sum(), pb["generation_MWh"].sum()
            rows.append({"month": month, "zone": zone, "hours": int(both.sum() / 4),
                         "ENTSO-E GWh": ga / 1000, "Energinet GWh": gb / 1000, "diff %": 100 * (gb / ga - 1),
                         "ENTSO-E g/kWh": 1000 * pa["emissions_t"].sum() / ga,
                         "Energinet g/kWh": 1000 * pb["emissions_t"].sum() / gb,
                         **{f"{name} {fuel.lower()}": part.loc[both, fuel].sum() / 4000 if fuel in part else 0.0
                            for fuel in ("Waste", "Biomass") for name, part in (("ENTSO-E", a), ("Energinet", b))}})
            fuels[zone] = pd.DataFrame({"ENTSO-E": a[both].sum(), "Energinet": b[both].sum()}) / 4000
            if both.mean() < 0.9:
                fuels.pop(zone)
        if fuels:
            last = (month, pd.concat(fuels, axis=1).fillna(0))
    print(f"\nDanish generation {year}, hours that both sources have (waste and biomass in GWh):")
    print(pd.DataFrame(rows).round(1).to_string(index=False, line_width=10_000))
    if last:
        print(f"\nBy production type in month {last[0]}, GWh:")
        print(last[1].round(1).to_string())


# ── CALCULATE ────────────────────────────────────────────────────────────────


def day_data(generation, flows, day):
    """One stored day in exactly the form flow_tracing.download_europe_day() returns."""
    start = pd.Timestamp(day, tz=ft.TIME_ZONE)
    index = pd.date_range(start, start + pd.DateOffset(days=1), freq="15min", inclusive="left")
    gen = generation.reindex(index.tz_convert("UTC")).set_axis(index)
    flow = flows.reindex(index.tz_convert("UTC")).set_axis(index).fillna(0.0)
    zones = {}
    for zone in ft.all_zones():
        part = gen[[c for c in gen.columns if c.startswith(zone + "|")]]
        part = part.dropna(axis=1, how="all").rename(columns=lambda c: c.split("|", 1)[1])
        # None = no data that day. Up to 3 filled-in quarters from the day before don't count.
        zones[zone] = None if part.empty or part.notna().any(axis=1).sum() <= 3 else part
    zero = pd.Series(0.0, index=index)
    pairs = {}
    for a, b in ft.all_borders():
        for x, y in ((a, b), (b, a)):
            pairs[(x, y)] = flow.get(f"{x}>{y}", zero)
    return {"day": day, "index": index, "generation": zones, "flows": pairs, "failed": []}


def _month_abc(year, month, averages, denmark):
    factors = load_factors()
    defaults = {**core.load_default_intensities(), **{z: value for z, (value, _) in averages.items()}}
    generation, filled = load_generation(year, month, denmark)
    flows = pd.read_parquet(file_for(year, "flows", month)).astype("float64")
    start, end = month_span(year, month)
    out, outside = [], {}
    for day in pd.date_range(start, end, freq="D", inclusive="left"):
        name = day.strftime("%Y-%m-%d")
        table, external = ft.calculate_abc(day_data(generation, flows, name), factors, defaults)
        out.append(table)
        for zone in external:
            outside[zone] = outside.get(zone, 0) + 1
    return month, pd.concat(out), outside, filled


def calculate(year, denmark="energinet"):
    log = read_log(year)
    months = [m for m in range(1, 13) if f"generation_{m:02d}" in log and f"flows_{m:02d}" in log]
    failed = [f"{m:02d}: {n}" for m in months for k in ("generation", "flows") for n in log[f"{k}_{m:02d}"]["failed"]]
    failed += [f"{m:02d}: {z} (generation mixed with pumping)" for m in months for z in find_mixed_up(year, m)]
    if failed:
        sys.exit("Some downloads failed, and a missing flow would count as zero. Run download again first:\n  "
                 + "\n  ".join(failed))
    if not months:
        sys.exit(f"Nothing stored for {year}. Run: python entsoe_year.py download {year}")
    lacking = [f"{m:02d}" for m in months if f"energinet_{m:02d}" not in log]
    if lacking:
        sys.exit(f"Danish data from Energinet is missing for month {', '.join(lacking)}. Run download again first.")
    averages = own_averages(year, months, denmark)
    parts, gaps, filled = {}, [], {}
    with ProcessPoolExecutor() as pool:
        jobs = [pool.submit(_month_abc, year, m, averages[m], denmark) for m in months]
        for future in as_completed(jobs):
            month, table, outside, from_energinet = future.result()
            parts[month] = table
            for zone, days in outside.items():
                value, basis = averages[month].get(zone) or (
                    core.load_default_intensities().get(zone, core.DEFAULT_IMPORT_INTENSITY), "fixed value")
                gaps.append({"zone": zone, "month": month, "days": days, "t_per_MWh": round(value, 3), "basis": basis})
            for zone, quarters in from_energinet.items():
                filled[zone] = filled.get(zone, 0) + quarters
            print(f"  {year}-{month:02d} calculated")
    everything = pd.concat([parts[m] for m in sorted(parts)], ignore_index=True)
    everything.to_parquet(os.path.join(folder(year), f"abc_{year}.parquet"), compression="zstd")
    everything["month"] = everything["time"].dt.month
    by_month = pd.concat({m: ft.daily_summary(g) for m, g in everything.groupby("month")}, names=["month"])
    by_month.to_csv(os.path.join(folder(year), f"abc_{year}_by_month.csv"))
    whole = ft.daily_summary(everything).sort_values("supply_MWh", ascending=False)
    whole["days"] = everything.groupby("zone")["time"].agg(lambda t: t.dt.date.nunique())
    whole.to_csv(os.path.join(folder(year), f"abc_{year}_by_zone.csv"))
    print(f"\n{year}, months {months[0]} to {months[-1]}, averages in g CO2/kWh:")
    print(whole[["A_gCO2_kWh", "B_gCO2_kWh", "C_gCO2_kWh", "C_minus_B", "import_share_pct", "days"]].to_string())
    print("\nHours from Energinet:", ", ".join(f"{z} {q / 4:.0f}" for z, q in sorted(filled.items())) or "none")
    gaps = pd.DataFrame(gaps, columns=["zone", "month", "days", "t_per_MWh", "basis"]).sort_values(["zone", "month"])
    gaps.to_csv(os.path.join(folder(year), f"abc_{year}_gaps.csv"), index=False)
    fixed = gaps[gaps["basis"] == "fixed value"].groupby("zone")["days"].sum()
    print("Fixed value, no data all year:", ", ".join(fixed.index) or "none")
    own = gaps[gaps["basis"] != "fixed value"]
    print("\nDays without data, and the value used for them:")
    print(own.to_string(index=False) if len(own) else "  none")
    other = other_share(year, months, denmark)
    other.round(3).to_csv(os.path.join(folder(year), f"abc_{year}_other.csv"), index=False)
    print('\nZones where "Other" gives at least 10 % of their own emissions:')
    other = other[other["share_pct"] >= 10].round({"Other GWh": 0, "Other kt": 0, "all kt": 0, "share_pct": 0, "t_per_MWh": 2})
    print(other.to_string(index=False) if len(other) else "  none")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Store a year of ENTSO-E data and run Method A/B/C on it")
    parser.add_argument("command", choices=["download", "status", "denmark", "calculate"])
    parser.add_argument("year", type=int)
    parser.add_argument("--prices", action="store_true", help="also store day-ahead prices and load")
    parser.add_argument("--denmark", choices=["energinet", "gaps"], default="energinet",
                        help="calculate: Energinet for Denmark all year (default), or only where ENTSO-E has no data (gaps)")
    args = parser.parse_args()
    if args.command == "download":
        download(args.year, ["generation", "flows"] + (["prices", "load"] if args.prices else []))
    elif args.command == "status":
        status(args.year)
    elif args.command == "denmark":
        compare_denmark(args.year)
    else:
        calculate(args.year, args.denmark)
