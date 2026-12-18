"""
flow_tracing.py — Methods A, B and C for ALL European bidding zones at once
===========================================================================

Shared by compare_b_vs_c.py (analysis), abc_day_cli.py (Command Prompt) and
pages/Method_B_vs_C.py (website).

For one full day it downloads generation for every zone and the physical
flows on every border from ENTSO-E, then calculates per 15 minutes:

  A  production intensity       (own emissions / own generation)
  B  one-step import adjustment (imports get the neighbour's PRODUCTION intensity)
  C  full flow tracing          (imports get the neighbour's CONSUMPTION intensity,
                                 solved for all zones at the same time)

Method C, in plain English: every zone is a "pool" that mixes its own
generation with its imports. Exports leave with the pool's mix. That gives one
equation per zone, and all equations are solved together every 15 minutes:

    C_z × (G_z + Σ imports into z) = E_z + Σ_j imports_j→z × C_j

Zones without ENTSO-E data (GB, TR, UA, ...) are treated as outside sources
with the fixed value from default_intensities.csv.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
import pandas as pd
from entsoe.exceptions import NoMatchingDataError

import emissions_core as core

TIME_ZONE = "Europe/Brussels"


def all_borders():
    """Every pair of neighbouring zones, once (e.g. ('DE_LU', 'FR'))."""
    return sorted({tuple(sorted((z, n)))
                   for z, ns in core.ZONE_NEIGHBOURS.items() for n in ns})


def all_zones():
    """Every zone that appears on a border (53 zones)."""
    return sorted({z for pair in all_borders() for z in pair})


def requests_per_day():
    """How many ENTSO-E requests one full-Europe day needs (for progress bars)."""
    return len(all_zones()) + 2 * len(all_borders())


# ── 1. DOWNLOAD ──────────────────────────────────────────────────────────────

def _with_retry(func, tries=2):
    """Run func(); try once more if it fails for a reason other than 'no data'.
    (ENTSO-E sometimes fails a request that works a moment later.)"""
    for attempt in range(tries):
        try:
            return func()
        except NoMatchingDataError:
            raise                       # no data: retrying won't help
        except Exception:
            if attempt == tries - 1:
                raise


def download_europe_day(api_key, day, progress=None):
    """Generation for every zone and flows on every border, for one day.

    day:      'YYYY-MM-DD' (a full day in CET/CEST)
    progress: optional function(done, total), called as requests finish.
    Returns a dict with the 15-minute index, generation tables and flows,
    plus 'failed': zones/borders that failed for another reason than 'no data'.
    """
    start = pd.Timestamp(day, tz=TIME_ZONE)
    end = start + pd.Timedelta(days=1)
    index = pd.date_range(start, end, freq="15min", inclusive="left")
    client = core.make_client(api_key)
    borders = all_borders()
    zones = all_zones()
    failed = []

    def generation(zone):
        try:
            return _with_retry(lambda: core.fetch_generation(client, zone, start, end, index)[0])
        except NoMatchingDataError:
            return None                 # zone publishes no data
        except Exception:
            failed.append(zone)
            return None

    def flow(a, b):
        try:
            raw = _with_retry(lambda: client.query_crossborder_flows(a, b, start=start, end=end))
            return core._to_quarter_hours(raw, index).fillna(0.0)
        except NoMatchingDataError:
            return pd.Series(0.0, index=index)
        except Exception:
            failed.append(f"{a}->{b}")
            return pd.Series(0.0, index=index)

    # Send all requests at the same time (8 at once) and count them as they finish
    with ThreadPoolExecutor(max_workers=8) as pool:
        gen_jobs = {z: pool.submit(generation, z) for z in zones}
        flow_jobs = {}
        for a, b in borders:
            flow_jobs[(a, b)] = pool.submit(flow, a, b)
            flow_jobs[(b, a)] = pool.submit(flow, b, a)
        all_jobs = list(gen_jobs.values()) + list(flow_jobs.values())
        for done, _ in enumerate(as_completed(all_jobs), start=1):
            if progress:
                progress(done, len(all_jobs))

    return {"day": day, "index": index,
            "generation": {z: job.result() for z, job in gen_jobs.items()},
            "flows": {pair: job.result() for pair, job in flow_jobs.items()},
            "failed": sorted(failed)}


# ── 2. CALCULATE A, B AND C ──────────────────────────────────────────────────

def calculate_abc(data, factors, defaults):
    """Return (table, outside_zones): one row per zone per 15 minutes with A, B, C
    in g CO2/kWh, and the zones that had no data (treated as outside sources)."""
    index = data["index"]
    borders = all_borders()

    # Own generation (MWh) and emissions (t) per zone; skip zones without data
    E, G, prod = {}, {}, {}
    for zone, gen in data["generation"].items():
        if gen is None or gen.empty:
            continue
        p, _ = core.production_emissions(gen, factors)
        E[zone], G[zone] = p["emissions_t"], p["generation_MWh"]
        prod[zone] = p["intensity_t_per_MWh"]
    internal = sorted(E)                                    # zones with data
    external = sorted(set(all_zones()) - set(internal))     # zones without data

    # Neighbours of every zone, taken from the border list
    neighbours = {}
    for a, b in borders:
        neighbours.setdefault(a, set()).add(b)
        neighbours.setdefault(b, set()).add(a)

    # Net import on each border, per direction: imports[(j, z)] = MWh j -> z
    imports = {}
    for a, b in borders:
        net_a_to_b = data["flows"][(a, b)] - data["flows"][(b, a)]
        imports[(a, b)] = net_a_to_b.clip(lower=0) * core.QUARTER_HOUR
        imports[(b, a)] = (-net_a_to_b).clip(lower=0) * core.QUARTER_HOUR

    def fixed_intensity(zone, t):
        """Intensity of a zone that is not solved for at time t."""
        if zone in external:
            return defaults.get(zone, core.DEFAULT_IMPORT_INTENSITY)
        value = prod[zone].get(t, np.nan)     # zone has data but a gap at t
        return value if pd.notna(value) else prod[zone].mean()

    rows = []
    for t in index:
        # Zones we can solve for at this moment (generation known)
        solve = [z for z in internal if pd.notna(G[z][t]) and pd.notna(E[z][t])]
        pos = {z: i for i, z in enumerate(solve)}
        n = len(solve)
        matrix = np.zeros((n, n))
        rhs = np.zeros(n)
        b_numerator, supply = {}, {}

        for z in solve:
            i = pos[z]
            total_in = 0.0
            b_num = E[z][t]
            rhs[i] = E[z][t]
            for j in neighbours.get(z, []):
                mwh = imports[(j, z)][t]
                if mwh <= 0:
                    continue
                total_in += mwh
                # Method B: the neighbour's PRODUCTION intensity
                if j in prod and pd.notna(prod[j].get(t, np.nan)):
                    b_num += mwh * prod[j][t]
                else:
                    b_num += mwh * fixed_intensity(j, t)
                # Method C: the neighbour's (still unknown) CONSUMPTION intensity
                if j in pos:
                    matrix[i, pos[j]] -= mwh
                else:
                    rhs[i] += mwh * fixed_intensity(j, t)
            supply[z] = G[z][t] + total_in
            b_numerator[z] = b_num
            matrix[i, i] += supply[z] if supply[z] > 0 else 1.0

        # Solve all zones at once (least squares as a safety net)
        try:
            c_values = np.linalg.solve(matrix, rhs)
        except np.linalg.LinAlgError:
            c_values = np.linalg.lstsq(matrix, rhs, rcond=None)[0]

        for z in solve:
            s = supply[z]
            rows.append({
                "time": t, "zone": z,
                "generation_MWh": G[z][t], "supply_MWh": s,
                "A": prod[z][t] * 1000 if pd.notna(prod[z][t]) else np.nan,
                "B": b_numerator[z] / s * 1000 if s > 0 else np.nan,
                "C": c_values[pos[z]] * 1000 if s > 0 else np.nan,
            })
    return pd.DataFrame(rows), external


# ── 3. SUMMARISE ─────────────────────────────────────────────────────────────

def daily_summary(per_15min):
    """Daily averages per zone (B and C weighted by supply, A by generation),
    plus the biggest 15-minute gap between C and B."""
    def one_zone(group):
        w = group["supply_MWh"]
        gen = group["generation_MWh"]
        diff = group["C"] - group["B"]
        return pd.Series({
            "A_gCO2_kWh": (group["A"] * gen).sum() / gen.sum(),
            "B_gCO2_kWh": (group["B"] * w).sum() / w.sum(),
            "C_gCO2_kWh": (group["C"] * w).sum() / w.sum(),
            "max_15min_abs_diff": diff.abs().max(),
            "import_share_pct": 100 * (w.sum() - gen.sum()) / w.sum(),
            "supply_MWh": w.sum(),
        })
    out = per_15min.groupby("zone").apply(one_zone, include_groups=False)
    out["C_minus_B"] = out["C_gCO2_kWh"] - out["B_gCO2_kWh"]
    out["C_minus_B_pct"] = 100 * out["C_minus_B"] / out["B_gCO2_kWh"]
    return out.round(1)


def import_sources(data, zone, per_15min, defaults=None):
    """For one zone and day: how much came from each neighbour, and that
    neighbour's own production (A) vs the mix it passed on (C). Explains gaps.
    Neighbours without data show their fixed default value in both columns."""
    avg = per_15min.groupby("zone")[["A", "C"]].mean()
    defaults = defaults or {}
    rows = []
    for a, b in all_borders():
        if zone not in (a, b):
            continue
        nb = b if a == zone else a
        net_in = (data["flows"][(nb, zone)] - data["flows"][(zone, nb)]).clip(lower=0)
        mwh = (net_in * core.QUARTER_HOUR).sum()
        if mwh > 0:
            fixed = 1000 * defaults.get(nb, core.DEFAULT_IMPORT_INTENSITY)   # g/kWh
            rows.append({"neighbour": nb if nb in avg.index else f"{nb} (fixed default)",
                         "net_import_MWh": round(mwh),
                         "neighbour_production_A": round(avg["A"].get(nb, fixed), 1),
                         "mix_it_passed_on_C": round(avg["C"].get(nb, fixed), 1)})
    return pd.DataFrame(rows).sort_values("net_import_MWh", ascending=False) if rows else pd.DataFrame()
