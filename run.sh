#!/usr/bin/env bash
# hauslib: one command to set up and run on macOS or Linux.
#   ./run.sh                 first run asks a few questions, then starts and opens the browser
#   ./run.sh --dev           Flask debug + auto-reload (localhost only)
#   ./run.sh --reconfigure   answer the questions again
#   ./run.sh admin <cmd>     admin tasks (status, set-password, ...); admin page: /admin
set -euo pipefail
cd "$(dirname "$0")"

PY=${PYTHON:-python3}
command -v "$PY" >/dev/null || { echo "Python 3 is required: https://www.python.org/downloads/"; exit 1; }
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { echo "Python 3.10+ is required (found $("$PY" --version))."; exit 1; }

# 1. Virtualenv + dependencies (re-installs only when requirements.txt changes)
if [ ! -x .venv/bin/python ]; then
  echo "==> Creating virtualenv in .venv"
  "$PY" -m venv .venv
fi
if [ ! -f .venv/.deps-installed ] || [ requirements.txt -nt .venv/.deps-installed ]; then
  echo "==> Installing dependencies"
  .venv/bin/pip install --quiet --upgrade pip
  .venv/bin/pip install --quiet -r requirements.txt
  touch .venv/.deps-installed
fi

if [ "${1:-}" = admin ]; then
  shift
  exec .venv/bin/python app.py admin "$@"
fi

# 2. First-run questions -> .env
DEFAULT_NAME="My Library"
if [ ! -f .env ] || [ "${1:-}" = --reconfigure ]; then
  echo
  read -r -p "Library name [$DEFAULT_NAME]: " NAME || true
  read -r -p "Let phones and other computers on your Wi-Fi open it? [y/N]: " SHARE || true
  read -r -p "Google Books API key (optional, Enter to skip): " GKEY || true
  case "${SHARE:-n}" in [Yy]*) BIND=0.0.0.0 ;; *) BIND=127.0.0.1 ;; esac
  SECRET=$(grep -E '^SECRET_KEY=' .env 2>/dev/null | cut -d= -f2- || true)
  SECRET=${SECRET:-$(.venv/bin/python -c 'import secrets; print(secrets.token_hex(32))')}
  {
    echo "LIBRARY_NAME=${NAME:-$DEFAULT_NAME}"
    echo "GOOGLE_BOOKS_API_KEY=${GKEY:-}"
    echo "SECRET_KEY=$SECRET"
    echo "PORT=8080"
    echo "HOST=$BIND"
  } > .env
  echo "==> Saved settings to .env (edit it any time)"
  if [ "$BIND" = 0.0.0.0 ]; then
    echo "    Anyone on your Wi-Fi can edit unless you set a password: ./run.sh admin set-password"
  fi
  if [ -n "$NAME" ]; then .venv/bin/python app.py admin set-name "$NAME" >/dev/null 2>&1; fi
fi
PORT=$(grep -E '^PORT=' .env | cut -d= -f2); PORT=${PORT:-8080}
BIND=$(grep -E '^HOST=' .env | cut -d= -f2); BIND=${BIND:-127.0.0.1}

# Daily backup (DB + covers) in backups/, newest 14 kept
.venv/bin/python app.py admin backup 2>/dev/null || echo "    Backup failed; starting anyway."

# 3. Run
if .venv/bin/python -c "import socket,sys; s=socket.socket(); sys.exit(s.connect_ex(('127.0.0.1', $PORT)) != 0)"; then
  echo "Port $PORT is already in use (is the library already running?). Change PORT in .env to use another."
  exit 1
fi
IP=$( (ipconfig getifaddr en0 || hostname -I | awk '{print $1}') 2>/dev/null || true)
echo
if [ "${1:-}" = "--dev" ]; then
  echo "==> Dev mode: http://127.0.0.1:$PORT"
  FLASK_DEBUG=1 PORT=$PORT exec .venv/bin/python app.py
fi
[ "$BIND" = 0.0.0.0 ] || IP=""
echo "==> Library running at http://localhost:$PORT${IP:+  (other devices: http://$IP:$PORT)}"
echo "    Admin: http://localhost:$PORT/admin    Ctrl+C to stop."
( sleep 2; (open "http://localhost:$PORT" || xdg-open "http://localhost:$PORT") >/dev/null 2>&1 ) &
exec .venv/bin/gunicorn --workers 2 --timeout 300 --bind "$BIND:$PORT" app:app
