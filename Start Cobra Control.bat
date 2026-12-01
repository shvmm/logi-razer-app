@echo off
rem Starts the Cobra Control web app and opens it in your browser.
rem Pinned to Python 3.14: hidapi does not install on Python 3.15.
cd /d "%~dp0"
set "PY=py -3.14-64"
%PY% -c "import sys" >nul 2>&1 || set "PY=py -3.14"
%PY% -c "import sys" >nul 2>&1 || goto nopython
%PY% -c "import hid" >nul 2>&1 || %PY% -m pip install --upgrade hidapi
%PY% cobra_web.py %*
pause
exit /b

:nopython
echo Python 3.14 was not found. Install Python 3.14 (64-bit) from python.org,
echo then run this file again. Python 3.15 will not work: hidapi does not install on it.
pause
exit /b 1
