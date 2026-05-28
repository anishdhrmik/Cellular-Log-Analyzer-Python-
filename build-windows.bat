@echo off
REM ============================================================
REM  Build  DeepSleepSummary.exe  using PyInstaller (Windows)
REM ============================================================
REM  Run this on a Windows machine (PyInstaller does NOT cross-
REM  compile from Mac/Linux).  Result lands in:  dist\DeepSleepSummary.exe
REM ============================================================

setlocal
cd /d "%~dp0"

where py >nul 2>nul
if errorlevel 1 ( set PY=python ) else ( set PY=py -3 )

echo === Installing / refreshing build dependencies ===
%PY% -m pip install --upgrade pip
%PY% -m pip install --upgrade -r requirements-build.txt
if errorlevel 1 (
    echo.
    echo Failed to install dependencies.  Aborting.
    pause
    exit /b 1
)

echo.
echo === Cleaning previous build artefacts ===
if exist build  rmdir /s /q build
if exist dist   rmdir /s /q dist
if exist DeepSleepSummary.spec del /q DeepSleepSummary.spec

echo.
echo === Running PyInstaller ===
%PY% -m PyInstaller ^
    --onefile ^
    --noconsole ^
    --name "DeepSleepSummary" ^
    --collect-all webview ^
    --collect-all flask ^
    --hidden-import "webview.platforms.edgechromium" ^
    --hidden-import "webview.platforms.winforms" ^
    --hidden-import "clr_loader" ^
    --hidden-import "pythonnet" ^
    app.py

if errorlevel 1 (
    echo.
    echo PyInstaller build FAILED.
    pause
    exit /b 1
)

echo.
echo ============================================================
echo  Build complete.
echo  Your executable is at:  dist\DeepSleepSummary.exe
echo  Double-click it to launch the app.
echo ============================================================
echo.
pause
