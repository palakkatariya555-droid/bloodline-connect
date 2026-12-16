@echo off
setlocal
cd /d "%~dp0"

set "PY_CMD="
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 --version >nul 2>nul
  if %errorlevel%==0 set "PY_CMD=py -3"
)
if "%PY_CMD%"=="" (
  where python >nul 2>nul
  if %errorlevel%==0 set "PY_CMD=python"
)
if "%PY_CMD%"=="" (
  where python3 >nul 2>nul
  if %errorlevel%==0 set "PY_CMD=python3"
)

if not exist ".venv\Scripts\python.exe" (
  if "%PY_CMD%"=="" goto :error
  %PY_CMD% -m venv .venv
  if errorlevel 1 goto :error
)

.venv\Scripts\python.exe -c "import flask, flask_sqlalchemy, pymysql" >nul 2>nul
if errorlevel 1 (
  .venv\Scripts\python.exe -m pip install -r requirements.txt
  if errorlevel 1 goto :error
)

start "" cmd /c "timeout /t 3 /nobreak >nul & start http://127.0.0.1:5000/"
.venv\Scripts\python.exe backend.py
goto :eof

:error
echo Setup failed. Check that Python 3 is installed and available on PATH.
pause
