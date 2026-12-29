@echo off
rem hauslib for Windows.
rem   run.bat                 first run asks a few questions, then starts and opens the browser
rem   run.bat --dev           Flask debug + auto-reload (localhost only)
rem   run.bat --reconfigure   answer the questions again
rem   run.bat admin <cmd>     admin tasks (status, set-password, ...); admin page: /admin
setlocal
cd /d "%~dp0"

where py >nul 2>nul && (set "PY=py -3") || (set "PY=python")
%PY% -c "import sys; sys.exit(sys.version_info < (3, 10))" 2>nul
if errorlevel 1 (
  echo Python 3.10+ is required: https://www.python.org/downloads/  ^(tick "Add python.exe to PATH"^)
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo ==^> Creating virtualenv in .venv
  %PY% -m venv .venv || exit /b 1
)
if not exist ".venv\.deps-installed" (
  echo ==^> Installing dependencies
  ".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
  ".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt || exit /b 1
  type nul > ".venv\.deps-installed"
)

if /i "%~1"=="admin" (
  ".venv\Scripts\python.exe" app.py %*
  exit /b
)

if not exist ".env" call :questions
if /i "%~1"=="--reconfigure" call :questions

set "PORT=8080"
set "BIND=127.0.0.1"
for /f "tokens=1,* delims==" %%a in ('findstr /b "PORT= HOST=" .env') do (
  if "%%a"=="PORT" set "PORT=%%b"
  if "%%a"=="HOST" set "BIND=%%b"
)

rem Daily backup (DB + covers) in backups\, newest 14 kept
".venv\Scripts\python.exe" app.py admin backup 2>nul || echo     Backup failed; starting anyway.

echo.
if /i "%~1"=="--dev" (
  echo ==^> Dev mode: http://127.0.0.1:%PORT%
  set "FLASK_DEBUG=1"
  ".venv\Scripts\python.exe" app.py
  exit /b
)
echo ==^> Library running at http://localhost:%PORT%
echo     Admin: http://localhost:%PORT%/admin    Ctrl+C to stop.
start "" "http://localhost:%PORT%"
".venv\Scripts\python.exe" -m waitress --host=%BIND% --port=%PORT% app:app
exit /b

:questions
echo.
set "NAME="
set "SHARE="
set "GKEY="
set /p "NAME=Library name [My Library]: "
set /p "SHARE=Let phones and other computers on your Wi-Fi open it? [y/N]: "
set /p "GKEY=Google Books API key (optional, Enter to skip): "
if not defined NAME set "NAME=My Library"
set "BIND=127.0.0.1"
if /i "%SHARE:~0,1%"=="y" set "BIND=0.0.0.0"
set "SECRET="
if exist ".env" for /f "tokens=1,* delims==" %%a in ('findstr /b "SECRET_KEY=" .env') do set "SECRET=%%b"
if not defined SECRET for /f %%s in ('".venv\Scripts\python.exe" -c "import secrets; print(secrets.token_hex(32))"') do set "SECRET=%%s"
> .env (
  echo LIBRARY_NAME=%NAME%
  echo GOOGLE_BOOKS_API_KEY=%GKEY%
  echo SECRET_KEY=%SECRET%
  echo PORT=8080
  echo HOST=%BIND%
)
".venv\Scripts\python.exe" app.py admin set-name "%NAME%" >nul 2>nul
echo ==^> Saved settings to .env ^(edit it any time^)
if "%BIND%"=="0.0.0.0" echo     Anyone on your Wi-Fi can edit unless you set a password: run.bat admin set-password
exit /b
