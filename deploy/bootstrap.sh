#!/usr/bin/env bash
# Prepare a fresh Ubuntu 24.04 EC2 instance to run Rounds.
#
#   scp -r rounds/deploy ubuntu@<ip>:/tmp/ && ssh ubuntu@<ip> 'sudo bash /tmp/deploy/bootstrap.sh'
#
# Idempotent: safe to re-run. It installs packages, creates the service user
# and directories, and builds the grader image. It does NOT start the app —
# you seed the database and run the attack suite first. See deploy/README.md.
set -euo pipefail

REPO_DIR=/opt/rounds          # the course repo checkout (rounds/ lives inside)
DATA_DIR=/var/lib/rounds      # the database — deliberately not in the checkout

echo "==> packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq \
    docker.io python3 python3-venv python3-pip sqlite3 git curl \
    debian-keyring debian-archive-keyring apt-transport-https

echo "==> caddy"
if ! command -v caddy >/dev/null; then
    curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/gpg.key \
        | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt \
        | tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null
    apt-get update -qq && apt-get install -y -qq caddy
fi

echo "==> service user"
id -u rounds >/dev/null 2>&1 || useradd --system --create-home --shell /usr/sbin/nologin rounds
# Needed to start grading containers. This is root-equivalent on this host —
# it is inherent to how grading works, and the reason nothing else runs here.
usermod -aG docker rounds

echo "==> directories"
install -d -o rounds -g rounds -m 750 "$DATA_DIR"
install -d -o rounds -g rounds -m 755 "$REPO_DIR"
install -d -o caddy  -g caddy  -m 755 /var/log/caddy

systemctl enable --now docker

if [ -d "$REPO_DIR/rounds" ]; then
    echo "==> python environment"
    sudo -u rounds python3 -m venv "$REPO_DIR/rounds/.venv" 2>/dev/null || true
    sudo -u rounds "$REPO_DIR/rounds/.venv/bin/pip" install -q --upgrade pip
    sudo -u rounds "$REPO_DIR/rounds/.venv/bin/pip" install -q -r "$REPO_DIR/rounds/requirements.txt"

    echo "==> grader image"
    docker build -q -t rounds-grader:latest "$REPO_DIR/rounds/grader-image/"
else
    echo "!! $REPO_DIR/rounds not found — copy the repo there, then re-run this script."
fi

echo "==> units"
[ -f /tmp/deploy/rounds.service ] && install -m 644 /tmp/deploy/rounds.service /etc/systemd/system/
systemctl daemon-reload

cat <<'NEXT'

Bootstrap done. NOT started yet — on purpose. Next:

  1. /opt/rounds/rounds/.env        from .env.prod.example, with a real SECRET_KEY
  2. Attack the sandbox:            cd /opt/rounds/rounds && sudo -u rounds .venv/bin/python deploy/attack_sandbox.py
     Do not continue until it passes. The app will refuse to start anyway.
  3. Seed:                          sudo -u rounds .venv/bin/python seed.py --admin you@example.com
  4. Hostname into /etc/caddy/Caddyfile, then: systemctl reload caddy
  5. systemctl enable --now rounds

NEXT
