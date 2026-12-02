@echo off
rem run.bat - start SEO-Avtopilot on Windows by double click.
rem Browser: http://127.0.0.1:8000    Stop: close this window.
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo Python 3.10+ is required. Download it from https://python.org
  echo Install with the "Add python.exe to PATH" checkbox enabled.
  pause
  exit /b 1
)

if not exist .venv\Scripts\python.exe (
  echo First run: creating environment and installing dependencies.
  echo Please wait 1-2 minutes. Internet connection required.
  python -m venv .venv
  .venv\Scripts\pip install -q --upgrade pip
  .venv\Scripts\pip install -q -r requirements.txt
)

echo.
echo ======================================================
echo.
echo   SEO-Avtopilot  -  real data audit
echo.
echo   Open in browser:   http://127.0.0.1:8000
echo   Stop the server:   close this window
echo.
echo ======================================================
echo.
.venv\Scripts\uvicorn main:app --host 127.0.0.1 --port 8000
pause
