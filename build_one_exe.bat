@echo off
setlocal EnableExtensions
cd /d "%~dp0" || exit /b 1
title PROJECTZ GS1 DataMatrix 6.0.2 - Build EXE

echo ============================================================
echo BUILD ONE EXE
echo ============================================================
echo.

set "EXE_NAME=PROJECTZ GS1 DataMatrix 6.0.2.exe"
if not "%~1"=="" set "GS1_UPLOAD_DIR=%~1"
if not defined GS1_UPLOAD_DIR (
    set /p "GS1_UPLOAD_DIR=Full path to PROJECTZ\~Upload\GS1 DataMatrix: "
)
if not defined GS1_UPLOAD_DIR goto UPLOAD_ERROR
for %%I in ("%GS1_UPLOAD_DIR%") do (
    set "GS1_UPLOAD_DIR=%%~fI"
    set "UPLOAD_PARENT=%%~dpI"
)
if not exist "%UPLOAD_PARENT%." goto UPLOAD_ERROR
if not exist "%GS1_UPLOAD_DIR%\." mkdir "%GS1_UPLOAD_DIR%"
if not exist "%GS1_UPLOAD_DIR%\." goto UPLOAD_ERROR

if not exist ".build311fresh\Scripts\python.exe" (
    py -3.11 -m venv ".build311fresh"
    if errorlevel 1 goto ERROR
)

".build311fresh\Scripts\python.exe" -m pip install -r "requirements.txt"
if errorlevel 1 goto ERROR

if not defined PROJECTZ_RUST_LIBRARY (
    cargo build --release --locked --manifest-path rust/Cargo.toml --lib --features native-export
    if errorlevel 1 goto ERROR
)

".build311fresh\Scripts\python.exe" -m PyInstaller ^
  --noconfirm --clean "PROJECTZ GS1 DataMatrix 6.0.2.spec"

if errorlevel 1 goto ERROR

if not exist "dist\%EXE_NAME%" goto ERROR
".build311fresh\Scripts\python.exe" -c "import pathlib, subprocess, sys, tempfile; t=tempfile.TemporaryDirectory(); report=pathlib.Path(t.name)/'result.txt'; subprocess.run([str(pathlib.Path(sys.argv[1]).resolve()), '--self-test', str(report)], timeout=90, check=True); sys.exit('CORE=Rust 6.0.2' not in report.read_text(encoding='utf-8'))" "dist\%EXE_NAME%"
if errorlevel 1 goto ERROR
copy /Y "dist\%EXE_NAME%" "%GS1_UPLOAD_DIR%\%EXE_NAME%" >nul
if errorlevel 1 goto COPY_ERROR
".build311fresh\Scripts\python.exe" -c "import filecmp, sys; sys.exit(not filecmp.cmp(sys.argv[1], sys.argv[2], shallow=False))" "dist\%EXE_NAME%" "%GS1_UPLOAD_DIR%\%EXE_NAME%"
if errorlevel 1 goto COPY_ERROR
echo.
echo EXE created: "%CD%\dist\%EXE_NAME%"
echo EXE copied to: "%GS1_UPLOAD_DIR%\%EXE_NAME%"
pause
exit /b 0

:UPLOAD_ERROR
echo [ERROR] Set GS1_UPLOAD_DIR to the synced PROJECTZ\~Upload\GS1 DataMatrix folder.
pause
exit /b 1

:COPY_ERROR
echo [ERROR] EXE was built in dist, but the upload copy could not be verified.
pause
exit /b 1

:ERROR
echo.
echo [ERROR] EXE build failed.
pause
exit /b 1
