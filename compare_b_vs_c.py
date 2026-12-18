"""
compare_b_vs_c.py — How different are Method B and Method C in practice?
========================================================================

For a few sample days this script downloads ALL European bidding zones and
ALL borders from ENTSO-E, then calculates for every zone, per 15 minutes:

  A  production intensity       (own emissions / own generation)
  B  one-step import adjustment (imports get the neighbour's PRODUCTION intensity)
  C  full flow tracing          (imports get the neighbour's CONSUMPTION intensity,
                                 solved for all zones at the same time)

Method C, in plain English: every zone is a "pool" that mixes its own
generation with its imports. Exports leave with the pool's mix. That gives one
equation per zone, and all equations are solved together every 15 minutes:

    C_z × (G_z + Σ imports into z) = E_z + Σ_j imports_j→z × C_j

Zones without ENTSO-E data (DK, GB, TR, UA, ...) are treated as outside
sources with the fixed value from default_intensities.csv.

The download and the maths are in flow_tracing.py. Downloaded data is saved in
analysis_b_vs_c/cache so re-running is instant.
Results are written to analysis_b_vs_c/ as CSV files.

Run with:   python compare_b_vs_c.py
"""

import os

import pandas as pd

import emissions_core as core
# The download and the A/B/C maths live in flow_tracing.py (shared with the website)
from flow_tracing import TIME_ZONE, all_borders, calculate_abc, daily_summary, download_europe_day

# Sample days: one per season (Wednesdays, so normal working days)
SAMPLE_DAYS = ["2026-01-21", "2026-04-15", "2026-06-10", "2026-09-16"]

OUT_DIR = os.path.join(core.HERE, "analysis_b_vs_c")
CACHE_DIR = os.path.join(OUT_DIR, "cache")


def download_day(api_key, day):
    """All-Europe data for one day, saved in the cache folder so re-runs are instant."""
    cache_file = os.path.join(CACHE_DIR, f"europe_{day}.pkl")
    if os.path.exists(cache_file):
        return pd.read_pickle(cache_file)
    print(f"  {day}: downloading all zones and borders...")
    data = download_europe_day(api_key, day)
    if data["failed"]:
        print(f"  {day}: WARNING, failed downloads: {', '.join(data['failed'])}")
    os.makedirs(CACHE_DIR, exist_ok=True)
    pd.to_pickle(data, cache_file)
    return data


# Old name kept so earlier notes still make sense
calculate_day = calculate_abc


EXAMPLE_ZONES = ["LV", "HU", "SI", "BA", "DE_LU", "SE_3"]


def export_json(daily, per_15min):
    """Write the results as JSON ({rows, meta}) for the shareable web page.
    meta carries this script's own code, so readers can check how it was made."""
    import json
    with open(os.path.abspath(__file__), encoding="utf-8") as f:
        code = f.read()
    meta = [{"label": "compare_b_vs_c.py", "value": code, "type": "code", "lang": "python"},
            {"label": "Input", "value": "ENTSO-E Transparency Platform: actual generation per "
             "production type (16.1.B&C) and physical cross-border flows (12.1.G), "
             f"days {', '.join(SAMPLE_DAYS)}"},
            {"label": "Emission factors", "value": "emission_factors.csv and "
             "default_intensities.csv in github.com/jjborje/entsoe-co2-method-b"}]

    def clean(df):
        # JSON has no NaN: turn missing values into null
        return json.loads(df.to_json(orient="records", date_format="iso"))

    examples = per_15min[per_15min["zone"].isin(EXAMPLE_ZONES)].copy()
    examples["time"] = examples["time"].astype(str).str.slice(11, 16)  # "HH:MM"
    examples = examples.round(2)
    for name, df in [("daily_by_zone.json", daily.round(2)), ("examples_15min.json", examples)]:
        with open(os.path.join(OUT_DIR, name), "w", encoding="utf-8") as f:
            json.dump({"rows": clean(df), "meta": meta}, f)


def main():
    api_key = core.get_api_key()
    factors = core.load_emission_factors()
    defaults = core.load_default_intensities()
    os.makedirs(OUT_DIR, exist_ok=True)

    all_15min, all_daily = [], []
    for day in SAMPLE_DAYS:
        data = download_day(api_key, day)
        per_15min, external = calculate_day(data, factors, defaults)
        print(f"  {day}: {per_15min['zone'].nunique()} zones solved; "
              f"fixed defaults used for: {', '.join(external)}")
        daily = daily_summary(per_15min)
        daily.insert(0, "day", day)
        per_15min.insert(0, "day", day)
        all_daily.append(daily)
        all_15min.append(per_15min)

    daily = pd.concat(all_daily).reset_index()
    per_15min = pd.concat(all_15min)
    daily.to_csv(os.path.join(OUT_DIR, "daily_by_zone.csv"), index=False)
    per_15min.to_csv(os.path.join(OUT_DIR, "per_15min_by_zone.csv"), index=False)
    export_json(daily, per_15min)

    print("\nZone-days:", len(daily))
    for limit in (5, 10, 20, 50):
        share = (daily["C_minus_B"].abs() < limit).mean() * 100
        print(f"  |C - B| below {limit:>2} g/kWh: {share:5.1f} %")
    print("\nLargest daily differences:")
    print(daily.reindex(daily["C_minus_B"].abs().sort_values(ascending=False).index)
          .head(15).to_string(index=False))


if __name__ == "__main__":
    main()
