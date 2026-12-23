#!/usr/bin/env bash
# Copy the course repo to the server, then restart the app.
#
#   deploy/push.sh ubuntu@<ip-or-hostname>
#
# Uses rsync over ssh. Run it from the repo root or from rounds/ — either works.
# Safe to run repeatedly; it is also how you deploy a change.
set -euo pipefail

TARGET="${1:?usage: deploy/push.sh user@host}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

echo "==> sending $REPO_ROOT  ->  $TARGET:/opt/rounds"

# What is deliberately NOT sent, and why:
#   .venv     built on the server; a Mac virtualenv cannot run on Linux
#   data/     the server's database is the real one — never overwrite it
#   .env      holds the session signing key; the server has its own
#   .git      not needed to run; keep the deploy artefact small
rsync -az --delete \
    --exclude '.venv/' \
    --exclude 'data/' \
    --exclude '.env' \
    --exclude '.git/' \
    --exclude '__pycache__/' \
    --exclude '*.pyc' \
    --exclude 'design/snapshots/' \
    "$REPO_ROOT"/ "$TARGET":/opt/rounds/

echo "==> installing dependencies"
ssh "$TARGET" 'sudo -u rounds /opt/rounds/rounds/.venv/bin/pip install -q -r /opt/rounds/rounds/requirements.txt'

# Migrations run at startup (init_db -> alembic upgrade head), so a restart is
# all that is needed. Nothing here touches the database directly.
echo "==> restarting"
ssh "$TARGET" 'sudo systemctl restart rounds && sleep 2 && systemctl is-active rounds'

echo "==> done"
