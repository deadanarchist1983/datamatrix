@echo off
setlocal
set "RUNNER=%~dp0PROJECTZ Monitor.exe"
if not exist "%RUNNER%" set "RUNNER=%~dp0dist\PROJECTZ Monitor.exe"
if not exist "%RUNNER%" (
    echo Place PROJECTZ Monitor.exe beside this BAT.
    pause
    exit /b 2
)
if "%~1"=="" goto PROMPT
"%RUNNER%" %*
exit /b %ERRORLEVEL%

:PROMPT
pushd "%~dp0" || exit /b 2
"%RUNNER%"
set "MONITOR_RESULT=%ERRORLEVEL%"
popd
pause
exit /b %MONITOR_RESULT%
