"""
abc_day_cli.py — Command Prompt version of the "Try a day and zone" page
========================================================================

Asks for one full day and a bidding zone, downloads ALL of Europe for that
day from ENTSO-E (about 260 requests, a few minutes) and shows for the zone:

  A  production intensity
  B  Method B (imports get the neighbour's production intensity)
  C  Method C (full flow tracing across all of Europe)

The 15-minute values are saved as a CSV in the 'results' folder.

Run it with:   python abc_day_cli.py
"""

import os

import pandas as pd

import emissions_core as core
import flow_tracing as ft


def ask(question, default):
    """Ask a question; pressing Enter keeps the default answer."""
    answer = input(f"{question} [{default}]: ").strip()
    return answer or default


def main():
    print("=" * 70)
    print(" A, B and C for one day and one bidding zone (ENTSO-E data)")
    print("=" * 70)

    api_key = core.get_api_key() or input("Paste your ENTSO-E API token: ").strip()

    # 1. Choose day and zone
    zones = core.list_zones()
    print("\nBidding zones:", ", ".join(zones))
    zone = ask("\nBidding zone", "HU").upper()
    if zone not in zones:
        print(f"'{zone}' is not in the list above.")
        return
    two_days_ago = (pd.Timestamp.now(tz=ft.TIME_ZONE) - pd.Timedelta(days=2)).strftime("%Y-%m-%d")
    day = ask("Day (YYYY-MM-DD, CET/CEST)", two_days_ago)

    # 2. Download all of Europe for that day, showing progress every 10%
    print(f"\nDownloading all of Europe for {day} (about {ft.requests_per_day()} requests)...")
    shown = set()

    def progress(done, total):
        step = int(10 * done / total)
        if step not in shown:
            shown.add(step)
            print(f"  {10 * step:>3}%")

    data = ft.download_europe_day(api_key, day, progress=progress)
    if data["failed"]:
        print(f"\n WARNING: these downloads failed, results may be incomplete: {', '.join(data['failed'])}")

    # 3. Calculate A, B and C for every zone, then pick ours
    print("Calculating...")
    per_15min, outside = ft.calculate_abc(data, core.load_emission_factors(),
                                          core.load_default_intensities())
    rows = per_15min[per_15min["zone"] == zone]
    if rows.empty:
        print(f"\nENTSO-E has no generation data for {zone} on {day}.")
        return
    summary = ft.daily_summary(per_15min).loc[zone]

    print("\n" + "-" * 70)
    print(f" {core.zone_label(zone)}, {day} (daily averages, g CO2/kWh)")
    print("-" * 70)
    print(f" A: production          {summary['A_gCO2_kWh']:>8.1f}")
    print(f" Method B               {summary['B_gCO2_kWh']:>8.1f}")
    print(f" Method C               {summary['C_gCO2_kWh']:>8.1f}")
    print(f" C - B                  {summary['C_minus_B']:>+8.1f}")
    print(f" Largest 15-min gap     {summary['max_15min_abs_diff']:>8.1f}")
    print(f" Imports, % of supply   {summary['import_share_pct']:>8.1f}")

    sources = ft.import_sources(data, zone, per_15min, core.load_default_intensities())
    if not sources.empty:
        print("\n Where the imports came from (A = neighbour's own production, C = mix it passed on):")
        print(sources.to_string(index=False))
    if outside:
        print(f"\n No ENTSO-E data (fixed default used): {', '.join(outside)}")

    # 4. Save the 15-minute values
    folder = os.path.join(core.HERE, "results")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"abc_{zone}_{day}.csv")
    if os.path.exists(path) and ask(f"\n{os.path.basename(path)} already exists. Overwrite? (y/n)", "n").lower() != "y":
        print("Not saved.")
        return
    numbers = rows.select_dtypes("number").columns          # round only the numbers
    rows.round({c: 2 for c in numbers}).to_csv(path, index=False)
    print(f"\nSaved 15-minute values to:\n {path}")


if __name__ == "__main__":
    main()
    input("\nPress Enter to close...")
