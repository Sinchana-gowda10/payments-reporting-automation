@echo off
REM run_weekly.bat - used by Windows Task Scheduler (see SCHEDULING.md).
REM Runs the weekly pack "as of" yesterday so a Monday-morning run covers the week to Sunday.
REM %~dp0 = the folder this .bat lives in, so it works from any working directory.

cd /d "%~dp0"
for /f %%d in ('powershell -NoProfile -Command "(Get-Date).AddDays(-1).ToString('yyyy-MM-dd')"') do set ASOF=%%d

".venv\Scripts\python.exe" run_report.py --period weekly --as-of %ASOF%
set RC=%ERRORLEVEL%

REM 0 = success, 2 = stopped by validation gate (check output\<run>\validation_report.xlsx), 1 = error
if %RC% NEQ 0 echo Weekly report finished with exit code %RC% - see output\run.log
exit /b %RC%
