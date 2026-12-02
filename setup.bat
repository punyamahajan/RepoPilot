@echo off
setlocal
cd /d "%~dp0"
echo === CodeImpact AI setup ===

set "PY="
rem Prefer the Python launcher's 3.12; otherwise accept python 3.10-3.12 on PATH.
py -3.12 -c "import sys" >nul 2>nul && set "PY=py -3.12"
if defined PY goto have_python
python -c "import sys; sys.exit(0 if (3, 10) <= sys.version_info[:2] <= (3, 12) else 1)" >nul 2>nul && set "PY=python"
if defined PY goto have_python
echo ERROR: Python 3.12 was not found. Install it from https://www.python.org/downloads/
echo        and tick "Add python.exe to PATH", then run setup.bat again.
exit /b 1

:have_python
echo Using: %PY%
if not exist ".venv\Scripts\python.exe" goto create_venv
".venv\Scripts\python.exe" -c "import sys" >nul 2>nul
if not errorlevel 1 goto install
echo ERROR: The existing .venv folder does not work on this computer
echo        - it was probably copied from another machine.
echo        Rename or delete the .venv folder, then run setup.bat again.
exit /b 1

:create_venv
echo Creating virtual environment in .venv ...
%PY% -m venv .venv
if errorlevel 1 exit /b 1

:install
echo Installing dependencies - the first run can take several minutes ...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt -r codeimpact\requirements.txt
if errorlevel 1 (
  echo ERROR: Dependency installation failed. See the messages above.
  exit /b 1
)

".venv\Scripts\python.exe" -c "from codeimpact.api import STATE; from codeimpact.operations import OperationalStore; import sys; sys.exit(0 if OperationalStore(STATE / 'operations.sqlite3').user_count() else 1)"
if not errorlevel 1 goto done
echo.
echo Create the first administrator account. The password must be at least 12 characters
echo and is not shown while you type.
".venv\Scripts\python.exe" -m codeimpact.admin create-user admin
if errorlevel 1 exit /b 1

:done
echo.
echo Setup complete. Run start.bat to launch CodeImpact.
endlocal
