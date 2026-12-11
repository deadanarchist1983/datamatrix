@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title PROJECTZ GS1 DataMatrix 6.0.2 - Setup and Run

echo ============================================================
echo PROJECTZ GS1 DataMatrix 6.0.2
echo ============================================================
echo.

if not exist "app.py" (
    echo [ERROR] app.py was not found.
    pause
    exit /b 1
)

where py.exe >nul 2>nul
if not errorlevel 1 (
    set "PYTHON=py"
    goto PYTHON_FOUND
)

where python.exe >nul 2>nul
if not errorlevel 1 (
    set "PYTHON=python"
    goto PYTHON_FOUND
)

echo [ERROR] Python 3.11 or newer was not found.
echo Install Python and enable "Add Python to PATH".
pause
exit /b 1

:PYTHON_FOUND
if not exist "venv\Scripts\python.exe" (
    echo [1/3] Creating virtual environment...
    %PYTHON% -m venv venv
    if errorlevel 1 goto ERROR
)

echo [2/3] Installing/updating libraries...
"venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto ERROR
"venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto ERROR

if not defined PROJECTZ_ZINT_LIBRARY set "PROJECTZ_ZINT_LIBRARY=%CD%\native\projectz_zint.dll"
if not exist "%PROJECTZ_ZINT_LIBRARY%" (
    echo [ERROR] Native Zint library not found. See CONTRIBUTING.md.
    goto ERROR
)

if not defined PROJECTZ_ZXING_LIBRARY set "PROJECTZ_ZXING_LIBRARY=%CD%\native\projectz_zxing.dll"
if not exist "%PROJECTZ_ZXING_LIBRARY%" (
    echo [ERROR] Native ZXing library not found. See CONTRIBUTING.md.
    goto ERROR
)
if not defined PROJECTZ_RUST_LIBRARY (
    cargo build --release --locked --manifest-path rust/Cargo.toml --lib --features native-export
    if errorlevel 1 goto ERROR
    set "PROJECTZ_RUST_LIBRARY=%CD%\rust\target\release\projectz_gs1.dll"
)

echo [3/3] Starting application...
"venv\Scripts\python.exe" app.py
if errorlevel 1 goto ERROR
exit /b 0

:ERROR
echo.
echo [ERROR] Operation failed.
pause
exit /b 1
