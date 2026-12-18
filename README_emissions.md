# Electricity CO2 per 15 minutes per bidding zone (Method B)

Calculates, for any European bidding zone and time window (max 31 days):

- **Production-based emissions** (tCO2) and **intensity** (gCO2/kWh): generation per fuel type × direct-combustion emission factor.
- **Consumption intensity, Method B**: net imports on each border get the neighbour's production intensity in the same 15 minutes.

```
consumption intensity = (own emissions + Σ imports × neighbour intensity) / (own generation + Σ imports)
```

## Files

| File | What it is |
|---|---|
| `emissions_core.py` | The calculation and the ENTSO-E downloads (shared by the other two) |
| `emissions_cli.py` | Command Prompt version, saves CSV to `results\` |
| `emissions_app.py` | Website version (Streamlit) |
| `start_emissions_app.bat` | Double-click to open the website at http://localhost:8501 |
| `emission_factors.csv` | Emission factors (tCO2/MWh). Edit to change them |
| `requirements.txt` | Python packages a server needs |
| `.env` | Your ENTSO-E token (never share or upload this file) |

## Run it on your own PC

```powershell
pip install -r requirements.txt
```

Then double-click `start_emissions_app.bat`, or run `python emissions_cli.py`.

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

- **DK1 and DK2** have published no generation data on ENTSO-E since sometime after
  June 2026. Imports from Denmark therefore use the default intensity (0.40 tCO2/MWh,
  which you can change in the website's Settings).
- **GB** (since Brexit) and non-ENTSO-E neighbours (UA, TR, RU, BY, …) also use the default.
- Some zones (e.g. BE, CH) still report hourly. Each hour is split evenly into its four quarter-hours.
- "Fossil Gas" is one category in ENTSO-E (no separate CCGT and peakers), so one average factor is used.
- "Other" is an unknown mix. In Sweden it is mostly CHP. 0.30 tCO2/MWh is an assumption.
