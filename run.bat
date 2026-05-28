@echo off
REM ----- Deep-Sleep / OTA Summary Generator launcher (Windows) -----
REM Place this file alongside app.py and double-click to run.

setlocal
cd /d "%~dp0"

where py >nul 2>nul
if errorlevel 1 (
    set PY=python
) else (
    set PY=py -3
)

echo Checking dependencies...
%PY% -m pip show flask >nul 2>nul
if errorlevel 1 (
    echo Installing Flask...
    %PY% -m pip install -r requirements.txt
)

echo.
echo Starting Deep-Sleep / OTA Summary Generator
echo Open  http://127.0.0.1:5000  in your browser.
echo Press Ctrl+C in this window to stop.
echo.
%PY% app.py
pause
