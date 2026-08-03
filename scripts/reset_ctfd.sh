#!/usr/bin/env bash
# Genuinely reset the dev CTFd — new database, challenges re-seeded, new token.
#
# `docker restart ctfd-dev` does NOT do this: solves live in a named volume and
# survive a container restart, so a "reset" that only restarts leaves previous
# solves in place and quietly flatters the next run.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH="$HOME/.local/bin:$PATH"

cd "$HERE/ctfd"
echo "removing containers and volumes..."
docker compose down -v
docker compose up -d

echo "waiting for CTFd..."
for _ in $(seq 1 40); do
  code=$(curl -s -o /dev/null -w '%{http_code}' http://localhost:8000/setup 2>/dev/null || echo 000)
  [ "$code" = "200" ] || [ "$code" = "302" ] && break
  sleep 3
done

cd "$HERE"
OUT="$(uv run --quiet --with requests python scripts/setup_ctfd.py)"
echo "$OUT"

# The volume wipe invalidates the old token, so roll it into ctf-agent's .env
# rather than leaving a stale one behind to fail confusingly later.
TOKEN="$(printf '%s\n' "$OUT" | grep -oE 'ctfd_[0-9a-f]+' | head -1)"
ENV_FILE="${CTF_AGENT_DIR:-$HOME/ctfvoice/ctf-agent}/.env"
if [ -n "$TOKEN" ] && [ -f "$ENV_FILE" ]; then
  sed -i "s|^CTFD_TOKEN=.*|CTFD_TOKEN=$TOKEN|" "$ENV_FILE"
  echo "updated CTFD_TOKEN in $ENV_FILE"
else
  echo "could not update $ENV_FILE — set CTFD_TOKEN there by hand"
fi
