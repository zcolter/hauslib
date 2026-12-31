#!/usr/bin/env bash
# One-command Raspberry Pi setup. Re-run to update; books and settings are kept.
#   ./deploy/pi-setup.sh                 (on the Pi)
#   ./deploy/push-to-pi.sh pi@host.local (from your computer)
#   ./deploy/pi-setup.sh --reconfigure   (answer the questions again)
set -euo pipefail

SRC_DIR=$(cd "$(dirname "$0")/.." && pwd)
APP_DIR=/opt/hauslib
DATA_DIR=/var/lib/hauslib
CONF_DIR=/etc/hauslib
ENV_FILE=$CONF_DIR/hauslib.env
SETUP_CONF=$CONF_DIR/setup.conf
SERVICE=hauslib
PORT=80
DEFAULT_NAME="My Library"

[ "$(uname -s)" = Linux ] || { echo "Run this on the Raspberry Pi. From a Mac/PC use deploy/push-to-pi.sh."; exit 1; }
SUDO=""; [ "$(id -u)" -eq 0 ] || SUDO=sudo
say() { printf '\n\033[1;35m==> %s\033[0m\n' "$*"; }
ask() { local a; read -r -p "$1" a </dev/tty || true; echo "${a:-$2}"; }
ask_pw() {
  local p1 p2
  while true; do
    read -r -s -p "$1" p1 </dev/tty; echo >&2
    if [ -z "$p1" ] && [ "${2:-}" = optional ]; then echo ""; return; fi
    [ ${#p1} -ge 8 ] || { echo "  At least 8 characters." >&2; continue; }
    read -r -s -p "  Again: " p2 </dev/tty; echo >&2
    [ "$p1" = "$p2" ] && { echo "$p1"; return; }
    echo "  Didn't match." >&2
  done
}

# ---- Questions --------------------------------------------------------------
ASK=0
{ [ ! -f "$SETUP_CONF" ] || [ "${1:-}" = --reconfigure ]; } && ASK=1
if [ "$ASK" = 1 ]; then
  echo "Setting up your library. Press Enter to accept the [default]."
  NAME=$(ask "Library name [$DEFAULT_NAME]: " "$DEFAULT_NAME")
  HOST=$(ask "Network name, opens at http://<name>.local [hauslib]: " hauslib | tr 'A-Z' 'a-z' | tr -cd 'a-z0-9-')
  HOST=${HOST:-hauslib}
  cat <<'MENU'

Who should be able to open it?
  1) Home Wi-Fi only
  2) Home + your own devices anywhere, via Tailscale (private)
  3) Public website, free https://<name>.<tailnet>.ts.net address (Tailscale Funnel)
  4) Public website on your own domain (Cloudflare Tunnel, domain must be on Cloudflare)
MENU
  ACCESS=$(ask "Choose 1-4 [2]: " 2)
  case "$ACCESS" in 1|2|3|4) ;; *) ACCESS=2 ;; esac
  DOMAIN=""
  [ "$ACCESS" = 4 ] && DOMAIN=$(ask "Domain or subdomain (e.g. books.example.com): " "")
  [ "$ACCESS" = 4 ] && [ -z "$DOMAIN" ] && { echo "A domain is required for option 4."; exit 1; }

  echo
  echo "Admin password: opens the settings page (/admin) from other devices."
  if [ "$ACCESS" -ge 3 ]; then
    ADMIN_PW=$(ask_pw "  Admin password (8+ characters): ")
    echo "A public site needs a password for adding and editing books."
    APP_PW=$(ask_pw "  Library password (8+ characters): ")
    PV=$(ask "Let visitors browse your shelves without the password? [y/N]: " n)
  else
    ADMIN_PW=$(ask_pw "  Admin password (Enter to skip; /admin then only opens on the Pi): " optional)
    APP_PW=$(ask_pw "  Library password for editing (Enter to skip; anyone on your network can edit): " optional)
    PV=y
  fi
  case "$PV" in [Yy]*) PUBLIC_VIEW=yes ;; *) PUBLIC_VIEW=no ;; esac
  GKEY=$(ask "Google Books API key (optional, Enter to skip): " "")
else
  # shellcheck disable=SC1090
  . "$SETUP_CONF"
fi

# ---- Packages + app -----------------------------------------------------------
say "Installing system packages"
$SUDO apt-get update -qq
$SUDO DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3 python3-venv python3-pip sqlite3 avahi-daemon rsync curl >/dev/null

say "Installing app to $APP_DIR"
id hauslib >/dev/null 2>&1 || $SUDO useradd --system --home "$DATA_DIR" --shell /usr/sbin/nologin hauslib
$SUDO mkdir -p "$APP_DIR" "$DATA_DIR/uploads" "$DATA_DIR/backups" "$CONF_DIR"
$SUDO rsync -a --delete \
  --exclude .git --exclude .venv --exclude .env --exclude library.db \
  --exclude static/uploads --exclude __pycache__ \
  "$SRC_DIR"/ "$APP_DIR"/
$SUDO ln -sfn "$DATA_DIR/uploads" "$APP_DIR/static/uploads"

if [ ! -f "$DATA_DIR/library.db" ] && [ -f "$SRC_DIR/library.db" ]; then
  say "Copying your existing library ($(sqlite3 "$SRC_DIR/library.db" 'select count(*) from books') books)"
  $SUDO sqlite3 "$SRC_DIR/library.db" ".backup '$DATA_DIR/library.db'"
fi
if [ -d "$SRC_DIR/static/uploads" ] && [ ! -L "$SRC_DIR/static/uploads" ]; then
  $SUDO rsync -a --ignore-existing "$SRC_DIR/static/uploads"/ "$DATA_DIR/uploads"/
fi

say "Installing Python dependencies"
[ -x "$APP_DIR/.venv/bin/python" ] || $SUDO python3 -m venv "$APP_DIR/.venv"
$SUDO "$APP_DIR/.venv/bin/pip" install --quiet --upgrade pip
$SUDO "$APP_DIR/.venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"

$SUDO tee /usr/local/bin/hauslib-admin >/dev/null <<WRAP
#!/bin/sh
exec sudo -u hauslib env HAUSLIB_ENV_FILE=$ENV_FILE HAUSLIB_DB=$DATA_DIR/library.db $APP_DIR/.venv/bin/python $APP_DIR/app.py admin "\$@"
WRAP
$SUDO chmod 755 /usr/local/bin/hauslib-admin

# ---- Settings -------------------------------------------------------------------
if [ "$ASK" = 1 ]; then
  hash() { printf '%s\n' "$1" | hauslib-admin hash-password 2>/dev/null; }
  SECRET=$(grep -E '^SECRET_KEY=' "$ENV_FILE" 2>/dev/null | cut -d= -f2- || true)
  SECRET=${SECRET:-$(python3 -c 'import secrets; print(secrets.token_hex(32))')}
  {
    printf 'LIBRARY_NAME=%s\n' "$NAME"
    printf 'GOOGLE_BOOKS_API_KEY=%s\n' "$GKEY"
    printf 'SECRET_KEY=%s\n' "$SECRET"
  } | $SUDO tee "$ENV_FILE" >/dev/null
  printf 'ACCESS=%s\nDOMAIN=%s\nHOST=%s\n' "$ACCESS" "$DOMAIN" "$HOST" | $SUDO tee "$SETUP_CONF" >/dev/null
  $SUDO chown -R hauslib:hauslib "$DATA_DIR"
  $SUDO chown root:hauslib "$ENV_FILE" && $SUDO chmod 640 "$ENV_FILE"

  # Passwords + visitor setting live in the database so /admin can change them later
  [ -n "$NAME" ] && hauslib-admin set-name "$NAME" >/dev/null
  hauslib-admin public-view "$PUBLIC_VIEW" >/dev/null
  set_hash() { $SUDO -u hauslib sqlite3 "$DATA_DIR/library.db" "INSERT INTO settings(key,value) VALUES('$1','$2') ON CONFLICT(key) DO UPDATE SET value=excluded.value"; }
  [ -n "$ADMIN_PW" ] && set_hash admin_password_hash "$(hash "$ADMIN_PW")"
  [ -n "$APP_PW" ] && set_hash app_password_hash "$(hash "$APP_PW")"

  if [ "$(hostname)" != "$HOST" ]; then
    say "Setting network name to $HOST"
    OLD=$(hostname)
    $SUDO hostnamectl set-hostname "$HOST"
    $SUDO sed -i "s/\b$OLD\b/$HOST/g" /etc/hosts
    grep -q "127.0.1.1" /etc/hosts || echo "127.0.1.1 $HOST" | $SUDO tee -a /etc/hosts >/dev/null
    $SUDO systemctl restart avahi-daemon
  fi
fi
$SUDO chown -R hauslib:hauslib "$DATA_DIR"

# ---- Service --------------------------------------------------------------------
say "Installing the $SERVICE service"
$SUDO tee /etc/systemd/system/$SERVICE.service >/dev/null <<UNIT
[Unit]
Description=hauslib home library
After=network-online.target
Wants=network-online.target

[Service]
User=hauslib
Group=hauslib
WorkingDirectory=$APP_DIR
Environment=HAUSLIB_ENV_FILE=$ENV_FILE
Environment=HAUSLIB_DB=$DATA_DIR/library.db
ExecStart=$APP_DIR/.venv/bin/gunicorn --workers 2 --timeout 300 --bind 0.0.0.0:$PORT app:app
AmbientCapabilities=CAP_NET_BIND_SERVICE
Restart=always
RestartSec=3
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=$DATA_DIR
ProtectHome=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT

$SUDO tee /etc/cron.d/hauslib-backup >/dev/null <<CRON
15 3 * * * hauslib env HAUSLIB_ENV_FILE=$ENV_FILE HAUSLIB_DB=$DATA_DIR/library.db $APP_DIR/.venv/bin/python $APP_DIR/app.py admin backup --keep 30 >/dev/null 2>&1
CRON

$SUDO systemctl daemon-reload
$SUDO systemctl enable --quiet $SERVICE
$SUDO systemctl restart $SERVICE

# ---- Remote access ----------------------------------------------------------------
REMOTE_URL=""
if [ "$ACCESS" = 2 ] || [ "$ACCESS" = 3 ]; then
  if ! command -v tailscale >/dev/null; then
    say "Installing Tailscale"
    curl -fsSL https://tailscale.com/install.sh | $SUDO sh
  fi
  if ! $SUDO tailscale status >/dev/null 2>&1; then
    say "Log in to Tailscale: open the link below"
    $SUDO tailscale up --hostname="$(hostname)"
  fi
  TS_NAME=$($SUDO tailscale status --json | python3 -c 'import sys,json; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')
  if [ "$ACCESS" = 3 ]; then
    MODE=funnel; $SUDO tailscale serve reset >/dev/null 2>&1 || true
  else
    MODE=serve; $SUDO tailscale funnel reset >/dev/null 2>&1 || true
  fi
  if $SUDO tailscale "$MODE" --bg "http://127.0.0.1:$PORT"; then
    REMOTE_URL="https://$TS_NAME"
  else
    echo "Tailscale $MODE isn't enabled for your tailnet yet. Turn on MagicDNS + HTTPS"
    [ "$MODE" = funnel ] && echo "and Funnel"
    echo "at https://login.tailscale.com/admin, then re-run this script."
  fi
else
  command -v tailscale >/dev/null && { $SUDO tailscale funnel reset >/dev/null 2>&1 || true; $SUDO tailscale serve reset >/dev/null 2>&1 || true; }
fi

if [ "$ACCESS" = 4 ]; then
  if ! command -v cloudflared >/dev/null; then
    say "Installing cloudflared"
    $SUDO mkdir -p --mode=0755 /usr/share/keyrings
    curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg | $SUDO tee /usr/share/keyrings/cloudflare-main.gpg >/dev/null
    echo "deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main" | $SUDO tee /etc/apt/sources.list.d/cloudflared.list >/dev/null
    $SUDO apt-get update -qq && $SUDO apt-get install -y -qq cloudflared >/dev/null
  fi
  if [ ! -f /etc/cloudflared/config.yml ] || ! grep -q "hostname: $DOMAIN" /etc/cloudflared/config.yml; then
    TUNNEL=hauslib-$(hostname)
    if ! $SUDO test -f /root/.cloudflared/cert.pem; then
      say "Log in to Cloudflare: open the link below and pick the domain"
      $SUDO cloudflared tunnel login
    fi
    tunnel_id() { $SUDO cloudflared tunnel list -o json | python3 -c "import sys,json; print(next((t['id'] for t in json.load(sys.stdin) or [] if t['name']=='$TUNNEL'), ''))"; }
    [ -n "$(tunnel_id)" ] || $SUDO cloudflared tunnel create "$TUNNEL"
    TUNNEL_ID=$(tunnel_id)
    $SUDO mkdir -p /etc/cloudflared
    $SUDO cp "/root/.cloudflared/$TUNNEL_ID.json" /etc/cloudflared/
    $SUDO tee /etc/cloudflared/config.yml >/dev/null <<CFG
tunnel: $TUNNEL_ID
credentials-file: /etc/cloudflared/$TUNNEL_ID.json
ingress:
  - hostname: $DOMAIN
    service: http://127.0.0.1:$PORT
  - service: http_status:404
CFG
    $SUDO cloudflared tunnel route dns --overwrite-dns "$TUNNEL_ID" "$DOMAIN"
    [ -f /etc/systemd/system/cloudflared.service ] || $SUDO cloudflared service install
    $SUDO systemctl restart cloudflared
  fi
  REMOTE_URL="https://$DOMAIN"
elif systemctl is-active --quiet cloudflared 2>/dev/null; then
  $SUDO systemctl disable --now cloudflared
fi

# Let the app answer to its public/Tailscale name (it rejects unknown Host headers)
ALLOWED=$(echo "$REMOTE_URL" | sed -E 's#^https?://##; s#[:/].*$##')
$SUDO sed -i '/^ALLOWED_HOSTS=/d' "$ENV_FILE"
echo "ALLOWED_HOSTS=$ALLOWED" | $SUDO tee -a "$ENV_FILE" >/dev/null
$SUDO systemctl restart $SERVICE

# ---- Check --------------------------------------------------------------------------
for _ in $(seq 1 20); do curl -fs -o /dev/null "http://127.0.0.1:$PORT/login" && break; sleep 1; done
if curl -fs -o /dev/null "http://127.0.0.1:$PORT/login"; then
  say "Done! Open on any device on your Wi-Fi:"
  echo "    http://$(hostname).local"
  echo "    http://$(hostname -I | awk '{print $1}')"
  [ -n "$REMOTE_URL" ] && echo "  From anywhere:" && echo "    $REMOTE_URL"
  echo
  echo "  Admin page:  /admin   (always opens on the Pi itself: http://localhost/admin)"
  echo "  Admin CLI:   hauslib-admin status | set-admin-password | set-password | public-view yes|no"
  echo "  Change how it's reached:  ./deploy/pi-setup.sh --reconfigure"
  echo "  Logs:        journalctl -u $SERVICE -f      Backups: $DATA_DIR/backups"
else
  echo "The service didn't start. Last log lines:"; $SUDO journalctl -u $SERVICE -n 30 --no-pager; exit 1
fi
