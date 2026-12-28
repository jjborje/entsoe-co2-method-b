# Electricity CO2 per 15 minutes per bidding zone (Methods A and B)

**Live app:** https://entsoe-co2-method-b-ztfkhzr3l8xpfatuikqdbi.streamlit.app/

Calculates, for any European bidding zone and time window (max 31 days):

- **Method A, production-based**: emissions (tCO2) and intensity (gCO2/kWh) from generation per fuel type × direct-combustion emission factor.
- **Method B, one-step import adjustment**: net imports on each border get the neighbour's production intensity in the same 15 minutes.
- **Consumption emissions under A and B**: electricity used in the zone (generation + net imports − exports) × each method's intensity.

```
Method B intensity = (own emissions + Σ imports × neighbour intensity) / (own generation + Σ imports)
```

## Files

| File | What it is |
|---|---|
| `emissions_core.py` | The calculation and the ENTSO-E downloads (shared by the other two) |
| `emissions_cli.py` | Command Prompt version, saves CSV to `results\` |
| `emissions_app.py` | Website version (Streamlit) |
| `pages/Method_B_vs_C.py` | Second page of the website: how close Method B is to full flow tracing (Method C), with a day-and-zone picker that calculates A, B and C |
| `flow_tracing.py` | Methods A, B and C for all of Europe at once (shared by the files below and the page above) |
| `abc_day_cli.py` | Command Prompt version of the day-and-zone picker |
| `compare_b_vs_c.py` | The B vs C analysis on four sample days; writes `analysis_b_vs_c/daily_by_zone.csv` |
| `entsoe_year.py` | Stores a full year of ENTSO-E data, and Danish generation from Energinet, then calculates A, B and C for every zone and quarter-hour. The file's first lines explain the commands and how missing data is handled |
| `start_emissions_app.bat` | Double-click to open the website at http://localhost:8501 |
| `emission_factors.csv` | Emission factors (tCO2/MWh). Edit to change them |
| `default_intensities.csv` | Fixed intensity per zone for neighbours with **no** ENTSO-E generation data (DK1, DK2, GB, MT, TR, UA, RU, RU_KGD, BY) |
| `requirements.txt` | Python packages a server needs |
| `.env` | Your ENTSO-E token (never share or upload this file) |

## Run it on your own PC

```powershell
pip install -r requirements.txt
```

Then double-click `start_emissions_app.bat`, or run `python emissions_cli.py`.

### A full year

```powershell
python entsoe_year.py download 2026
python entsoe_year.py calculate 2026
```

The download needs your ENTSO-E token in `.env`. Data and results are saved in `data\2026\`, which is kept out of git.

`entsoe_year.py` uses other factors than `emission_factors.csv` for "Other" generation in Sweden (0.15), the Netherlands, Finland (both 0.33) and Lithuania (0), and corrects "Other" in the Netherlands and Lithuania. The website version and the other scripts don't, so their results differ for these zones and their neighbours.

## Put it online so anyone can use it (Streamlit Community Cloud, free)

1. Create a free GitHub account and a new repository (it can be **private**).
2. Upload these files: `emissions_core.py`, `emissions_app.py`, `emission_factors.csv`,
   `requirements.txt`, `.gitignore`. **Do not upload `.env`.** The `.gitignore` file stops that happening by accident.
3. Go to https://share.streamlit.io, sign in with GitHub, click **Create app**, and pick
   the repository with `emissions_app.py` as the main file.
4. Under **Advanced settings → Secrets**, paste:
   ```
   ENTSOE_API_KEY = "your-token-here"
   ```
5. Click **Deploy**. You get a public link like `https://your-app-name.streamlit.app`.

Things to know about a public site:
- All visitors use **your** ENTSO-E token. ENTSO-E allows about 400 requests per minute
  per token. One calculation uses 1 + 3 × (number of neighbours) requests (DE_LU: 34).
  Results are cached for an hour, so repeated questions cost nothing.
- Free Streamlit apps go to sleep after a few days without visitors. The first visitor
  then clicks "wake up" and waits about 30 seconds.
- Credit ENTSO-E as the data source (the page already does).

## Known data limitations

- Neighbours with ENTSO-E data get their **own calculated intensity every 15 minutes**.
  Only neighbours with no data use a fixed value from `default_intensities.csv`
  (you can also change these values in the website's Settings):
  - **DK1 and DK2**: no ENTSO-E generation data since sometime after June 2026. 0.12 tCO2/MWh,
    based on 2025 production-based figures of about 0.12–0.16, set slightly lower
    because this tool counts biomass as zero.
  - **GB**: not on ENTSO-E since Brexit. 0.13, based on 2025 generation-based figures of about 0.126–0.128.
  - **MT, TR, UA, RU, RU_KGD, BY**: rough estimates. Check them against Ember or IEA data
    before relying on them. Flows from RU, RU_KGD and BY should be about zero since the Baltic
    states left the Russian grid in February 2025.
  - Any other zone without data gets 0.40.
- Some zones (e.g. BE, CH) still report hourly. Each hour is split evenly into its four quarter-hours.
- "Fossil Gas" is one category in ENTSO-E (no separate CCGT and peakers), so one average factor is used.
- "Other" is an unknown mix. In Sweden it is mostly CHP. 0.30 tCO2/MWh is an assumption.

## License and data

- **Code:** MIT License (see `LICENSE`). You may use, copy and change it, as long as
  the copyright and license notice are kept. It comes with no warranty.
- **Data:** the tool downloads data from the
  [ENTSO-E Transparency Platform](https://transparency.entsoe.eu/). No data is stored
  in this repository. If you publish results, credit ENTSO-E as the data source.
- **Emission factors and default intensities** are approximate estimates for
  information only. Check them before using the results for reporting.
