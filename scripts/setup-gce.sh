#!/usr/bin/env bash
# BizToGmail - GCE e2-micro setup (always-on worker + web UI over Tailscale, SQLite)
# Run as root on a fresh Debian 12 instance. Safe to re-run.
#   sudo BIZTOGMAIL_BRANCH=realtime-relay bash setup-gce.sh   # until the branch is merged to main
set -euo pipefail

APP_DIR="/opt/biztogmail"
APP_USER="biztogmail"
REPO="https://github.com/ShigeruWakida/BizToGmail.git"
BRANCH="${BIZTOGMAIL_BRANCH:-main}"
BACKUP_DIR="/var/backups/biztogmail"

echo "=== 1. Install system packages ==="
apt-get update -qq
apt-get install -y -qq python3 python3-venv git sqlite3 curl unattended-upgrades

echo "=== 2. Enable unattended-upgrades ==="
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'APTEOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APTEOF

echo "=== 3. Swap (e2-micro has 1 GB RAM) ==="
if [ ! -f /swapfile ]; then
    fallocate -l 1G /swapfile
    chmod 600 /swapfile
    mkswap /swapfile >/dev/null
    swapon /swapfile
    echo "/swapfile none swap sw 0 0" >> /etc/fstab
fi

echo "=== 4. Create app user ==="
if ! id "$APP_USER" &>/dev/null; then
    useradd --system --shell /usr/sbin/nologin --home-dir "$APP_DIR" "$APP_USER"
fi

echo "=== 5. Deploy app ($BRANCH) ==="
if [ -d "$APP_DIR/.git" ]; then
    git -c safe.directory="$APP_DIR" -C "$APP_DIR" fetch origin "$BRANCH"
    git -c safe.directory="$APP_DIR" -C "$APP_DIR" checkout "$BRANCH"
    git -c safe.directory="$APP_DIR" -C "$APP_DIR" pull --ff-only origin "$BRANCH"
else
    git clone --branch "$BRANCH" "$REPO" "$APP_DIR"
fi
cd "$APP_DIR"

echo "=== 6. Python venv ==="
python3 -m venv .venv
.venv/bin/pip install --upgrade pip -q
.venv/bin/pip install -r requirements.txt -q

echo "=== 7. Create .env (only if missing) ==="
if [ ! -f "$APP_DIR/.env" ]; then
    SESSION_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
    ( umask 077
    cat > "$APP_DIR/.env" <<ENVEOF
# Google OAuth (web login). Redirect URI = https://<this-host>.<tailnet>.ts.net/auth/callback
GOOGLE_OIDC_CLIENT_ID=your-google-client-id
GOOGLE_OIDC_CLIENT_SECRET=your-google-client-secret
GOOGLE_OIDC_REDIRECT_URI=https://CHANGE-ME.ts.net/auth/callback

BIZTOGMAIL_SESSION_SECRET=$SESSION_SECRET

# Logs go to journald (journalctl -u biztogmail-worker)
BIZTOGMAIL_LOG_STDOUT=1
# Disable Secret Manager; passwords live in the DB
BIZTOGMAIL_GCP_PROJECT=
# Optional: dead-man's-switch URL pinged by the worker sweep
#BIZTOGMAIL_HEARTBEAT_URL=

# No DATABASE_URL on purpose: SQLite at $APP_DIR/state.db
ENVEOF
    )
    echo ">>> .env created at $APP_DIR/.env - fill in the OAuth values"
fi

echo "=== 8. Permissions and backup directory ==="
mkdir -p "$BACKUP_DIR"
chown -R "$APP_USER:$APP_USER" "$APP_DIR" "$BACKUP_DIR"
chmod 750 "$APP_DIR"
chmod 600 "$APP_DIR/.env"
chmod 750 "$BACKUP_DIR"

echo "=== 9. Install Tailscale ==="
if ! command -v tailscale >/dev/null; then
    curl -fsSL https://tailscale.com/install.sh | sh
fi

echo "=== 10. Install systemd units ==="
for unit in biztogmail.service biztogmail-worker.service biztogmail-backup.service biztogmail-backup.timer; do
    cp "$APP_DIR/scripts/$unit" /etc/systemd/system/
done
# The old per-minute scheduler timer is gone; remove it if an earlier setup installed it.
systemctl disable --now biztogmail-scheduler.timer 2>/dev/null || true
rm -f /etc/systemd/system/biztogmail-scheduler.service /etc/systemd/system/biztogmail-scheduler.timer
systemctl daemon-reload
systemctl enable --now biztogmail-backup.timer

cat <<'MSG'

=== Setup complete ===
Nothing is listening publicly: uvicorn binds 127.0.0.1:8080 and no firewall ports are opened.

Next steps:
  1. Join the tailnet and publish the web UI over HTTPS (tailnet only):
       sudo tailscale up
       sudo tailscale serve --bg 8080
       tailscale serve status        # shows https://<host>.<tailnet>.ts.net
     (HTTPS must be enabled for the tailnet in the Tailscale admin console.)
  2. Edit /opt/biztogmail/.env: OAuth client id/secret and
     GOOGLE_OIDC_REDIRECT_URI=https://<host>.<tailnet>.ts.net/auth/callback
  3. Migrate the DB BEFORE starting the worker (see OPERATIONS.md cutover runbook):
       sudo -u biztogmail /opt/biztogmail/.venv/bin/python /opt/biztogmail/scripts/migrate_to_sqlite.py \
            --source "$NEON_URL" --target /opt/biztogmail/state.db
  4. Start the services:
       sudo systemctl enable --now biztogmail.service biztogmail-worker.service
  5. Follow logs:
       journalctl -u biztogmail-worker -f
MSG
