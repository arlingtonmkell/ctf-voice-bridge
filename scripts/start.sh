#!/usr/bin/env bash
# Bring the whole stack up in a tmux session:
#
#   0: shim         OpenAI-compatible tool-calling proxy in front of Ollama
#   1: coordinator  ctf-agent, spawning solver swarms
#   2: bridge       voice in, graph out
#
#   ./scripts/start.sh            attach to the session
#   ./scripts/start.sh --detach   start and return
#
# The model comes from model.conf — one line, see that file.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CTF_AGENT="${CTF_AGENT_DIR:-$HOME/ctfvoice/ctf-agent}"
VAULT="${BRIDGE_VOICETREE_PROJECT:-$HOME/ctfvoice/vault}"
SESSION="ctfvoice"
export PATH="$HOME/.local/bin:$PATH"

if [ ! -f "$HERE/model.conf" ]; then
  if [ -f "$HERE/model.conf.example" ]; then
    cp "$HERE/model.conf.example" "$HERE/model.conf"
    echo "created model.conf from the example - edit it to pick your model"
  else
    echo "no model.conf; run ./scripts/bootstrap.sh first"; exit 1
  fi
fi

MODEL="$(grep -vE '^\s*#|^\s*$' "$HERE/model.conf" | head -1 | tr -d '[:space:]')"
[ -n "$MODEL" ] || { echo "model.conf has no model line"; exit 1; }

command -v tmux >/dev/null || { echo "tmux is required (sudo apt install tmux)"; exit 1; }
[ -d "$CTF_AGENT" ] || { echo "ctf-agent not found at $CTF_AGENT (set CTF_AGENT_DIR)"; exit 1; }

mkdir -p "$VAULT"

# --- preflight ------------------------------------------------------------
echo "model:      $MODEL"
echo "ctf-agent:  $CTF_AGENT"
echo "vault:      $VAULT"

docker info >/dev/null 2>&1 || { echo "Docker unreachable. On Windows run scripts/docker-clean-start.ps1"; exit 1; }
curl -sf -m 5 http://localhost:8000/ >/dev/null || echo "  warning: CTFd not answering on :8000 (cd ctfd && docker compose up -d)"

USES_OLLAMA=0
case "$MODEL" in ollama/*) USES_OLLAMA=1 ;; esac
if [ "$USES_OLLAMA" = 1 ]; then
  curl -sf -m 5 http://127.0.0.1:11434/api/tags >/dev/null \
    || { echo "Ollama unreachable at 127.0.0.1:11434."; echo "  On Windows this needs networkingMode=mirrored in %USERPROFILE%\\.wslconfig"; exit 1; }
fi

# The coordinator backend has to match the provider.
case "$MODEL" in
  ollama/*)     COORD_BACKEND=ollama ;;
  codex/*)      COORD_BACKEND=codex ;;
  *)            COORD_BACKEND=claude ;;
esac

tmux kill-session -t "$SESSION" 2>/dev/null || true

# --- 0: shim --------------------------------------------------------------
if [ "$USES_OLLAMA" = 1 ]; then
  tmux new-session -d -s "$SESSION" -n shim \
    "cd '$HERE' && uv run ctf-bridge shim -v; read -p 'shim exited — enter to close'"
  # ctf-agent must talk to the shim, not Ollama directly.
  if grep -q '^OLLAMA_BASE_URL=' "$CTF_AGENT/.env" 2>/dev/null; then
    sed -i 's|^OLLAMA_BASE_URL=.*|OLLAMA_BASE_URL=http://127.0.0.1:11435/v1|' "$CTF_AGENT/.env"
  else
    echo 'OLLAMA_BASE_URL=http://127.0.0.1:11435/v1' >> "$CTF_AGENT/.env"
  fi
  for _ in $(seq 1 30); do curl -sf -m 2 http://127.0.0.1:11435/health >/dev/null && break; sleep 1; done
else
  tmux new-session -d -s "$SESSION" -n shim "echo 'shim not needed for $MODEL'; sleep infinity"
fi

# --- 1: coordinator -------------------------------------------------------
tmux new-window -t "$SESSION" -n coordinator \
  "cd '$CTF_AGENT' && MODELS='$MODEL' uv run ctf-solve \
      --coordinator $COORD_BACKEND --msg-port 9400 --max-challenges 2 -v; \
   read -p 'coordinator exited — enter to close'"

# --- 2: bridge ------------------------------------------------------------
tmux new-window -t "$SESSION" -n bridge \
  "cd '$HERE' && BRIDGE_VOICETREE_PROJECT='$VAULT' uv run ctf-bridge serve -v; \
   read -p 'bridge exited — enter to close'"

echo
echo "started (tmux session '$SESSION')"
echo "  say something:  uv run ctf-bridge say \"hey agent, spawn a swarm on caesar drift\""
echo "  watch state:    uv run ctf-bridge status"
echo "  graph nodes:    $VAULT/ctf/"
echo "  stop:           tmux kill-session -t $SESSION"

[ "${1:-}" = "--detach" ] || tmux attach -t "$SESSION"
