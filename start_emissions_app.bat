@echo off
:: Go to the folder where this .bat file lives
cd /d "%~dp0"

:: Start the website - it opens in your browser at http://localhost:8501
:: (close this window to stop the website)
python -m streamlit run emissions_app.py

pause
