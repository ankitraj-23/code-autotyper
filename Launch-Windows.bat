@echo off
REM Double-click on Windows to launch Code Autotyper. No pip install needed.
cd /d "%~dp0"

if not exist app.py (
    echo app.py was not found next to this launcher.
    echo Right-click the zip, choose Extract All, then run this file from the extracted folder.
    pause
    exit /b 1
)

set "PY="
py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>nul && set "PY=python"
if not defined PY (
    echo Python 3 was not found. Install it from https://www.python.org/downloads/
    echo Tick "Add Python to PATH" if the installer shows it, then run this file again.
    pause
    exit /b 1
)

echo Starting with: %PY%
%PY% -u app.py

echo.
echo The app has stopped. If there is an error above, take a screenshot of it.
pause
