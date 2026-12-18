"""
emissions_cli.py — Command Prompt version
=========================================

Asks you for a bidding zone and a time window, then calculates per 15 minutes:
  * Method A: production-based emissions and intensity (direct combustion only)
  * Method B: intensity including imports (imports get the neighbour's
    production intensity)
  * for both: the emissions belonging to the electricity used in the zone

The results are saved as a CSV file in the 'results' folder next to this script.

Run it with:   python emissions_cli.py
"""

import os

import pandas as pd

import emissions_core as core

TIME_ZONE = "Europe/Brussels"  # CET/CEST, the time zone ENTSO-E markets use


def ask(question, default):
    """Ask a question; pressing Enter keeps the default answer."""
    answer = input(f"{question} [{default}]: ").strip()
    return answer or default


def main():
    print("=" * 70)
    print(" Electricity CO2 per 15 minutes per bidding zone (ENTSO-E data)")
    print("=" * 70)

    # 1. Find the API key (from the .env file, or ask for it)
    api_key = core.get_api_key()
    if not api_key:
        api_key = input("Paste your ENTSO-E API token: ").strip()

    # 2. Choose the bidding zone
    zones = core.list_zones()
    print("\nAvailable bidding zones:")
    print(", ".join(zones))
    zone = ask("\nBidding zone", "SE_3").upper()
    if zone not in zones:
        print(f"'{zone}' is not in the list above.")
        return

    # 3. Choose the time window (yesterday by default)
    yesterday = (pd.Timestamp.now(tz=TIME_ZONE) - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    print(f"\nTimes are in {TIME_ZONE} (CET/CEST). Format: YYYY-MM-DD HH:MM")
    start = pd.Timestamp(ask("Start", f"{yesterday} 00:00"), tz=TIME_ZONE)
    end = pd.Timestamp(ask("End  ", f"{yesterday} 23:45"), tz=TIME_ZONE)
    # Treat the end time as inclusive: 23:45 means "up to and including 23:45-24:00"
    end = end + pd.Timedelta(minutes=15)

    # 4. Run the calculation
    factors = core.load_emission_factors()
    defaults = core.load_default_intensities()  # for neighbours without ENTSO-E data
    print()
    try:
        table, mix, info = core.calculate_method_b(api_key, zone, start, end, factors,
                                                   default_intensities=defaults,
                                                   progress=print)
    except Exception as error:
        print(f"\nSomething went wrong: {error}")
        return

    # 5. Show the summary
    print("\n" + "-" * 70)
    print(f" Results for {core.zone_label(zone)}")
    print(f" {start:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M} ({TIME_ZONE})")
    print("-" * 70)
    for name, value in core.summarise(table).items():
        print(f" {name:<45} {value:>14,.1f}")

    # Warnings about data quality
    if info["fallback_neighbours"]:
        used = ", ".join(f"{nb} ({value} tCO2/MWh)"
                         for nb, value in info["fallback_neighbours"].items())
        print(f"\n NOTE: no ENTSO-E generation data for some neighbours. Their imports use "
              f"the default from default_intensities.csv: {used}")
    hourly = [z for z, minutes in info["resolution_min"].items() if minutes == 60]
    if hourly:
        print(f" NOTE: hourly data split evenly into quarters for: {', '.join(hourly)}")
    if info["missing_slots"]:
        print(f" NOTE: {info['missing_slots']} quarter-hours have no generation data.")
    if info["unknown_types"]:
        print(f" NOTE: no emission factor for {', '.join(info['unknown_types'])} (counted as 0).")

    # 6. Save the 15-minute results
    folder = os.path.join(core.HERE, "results")
    os.makedirs(folder, exist_ok=True)
    filename = f"emissions_{zone}_{start:%Y%m%d_%H%M}_{end:%Y%m%d_%H%M}.csv"
    path = os.path.join(folder, filename)
    if os.path.exists(path) and ask(f"\n{filename} already exists. Overwrite? (y/n)", "n").lower() != "y":
        print("Not saved.")
        return
    table.join(mix).round(3).to_csv(path)
    print(f"\nSaved 15-minute results to:\n {path}")


if __name__ == "__main__":
    main()
    input("\nPress Enter to close...")
