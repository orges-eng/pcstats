@echo off
REM Builds a standalone PCStats.exe that runs on any Windows PC (no Python needed).
REM Usage: build.bat   (run once on a machine with Python 3.10+ installed)
py -m pip install -r requirements.txt
py -m pip install pyinstaller
py -m PyInstaller --onefile --windowed --clean --name PCStats --icon pcstats.ico --add-data "themes;themes" --add-data "gauges;gauges" --add-data "pcstats.ico;." pcstats.py
echo.
echo Done. The executable is in dist\PCStats.exe - copy it to any Windows PC and run it.
pause
