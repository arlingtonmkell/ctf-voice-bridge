#!/usr/bin/env bash
# One-shot setup. Clones ctf-agent, applies our patches, installs deps, builds
# the solver sandbox, and starts a local CTFd with two seeded challenges.
#
#   ./scripts/bootstrap.sh
#
# Safe to re-run; every step is skipped if already done.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CTF_AGENT="${CTF_AGENT_DIR:-$HOME/ctfvoice/ctf-agent}"
export PATH="$HOME/.local/bin:$PATH"

say()  { printf '\n\033[1m==> %s\033[0m\n' "$1"; }
ok()   { printf '    \033[32m✓\033[0m %s\n' "$1"; }
die()  { printf '\n\033[31mERROR:\033[0m %s\n' "$1" >&2; exit 1; }

if [ ! -f "$HERE/model.conf" ]; then
  cp "$HERE/model.conf.example" "$HERE/model.conf"
  echo "created model.conf from the example"
fi

# ---------------------------------------------------------------- prerequisites
say "Checking prerequisites"
missing=()
for c in git docker curl; do command -v "$c" >/dev/null || missing+=("$c"); done
[ ${#missing[@]} -eq 0 ] || die "missing: ${missing[*]}"
ok "git, docker, curl"

if ! command -v uv >/dev/null; then
  echo "    installing uv..."
  curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null 2>&1
  export PATH="$HOME/.local/bin:$PATH"
fi
command -v uv >/dev/null || die "uv install failed — see https://docs.astral.sh/uv/"
ok "uv $(uv --version | awk '{print $2}')"

docker info >/dev/null 2>&1 || die "Docker is not running. Start Docker Desktop and retry."
ok "docker daemon reachable"

case "$(uname -s)" in
  Linux*) : ;;
  *) echo "    note: on Windows run this inside WSL2, not PowerShell." ;;
esac

# ------------------------------------------------------------------- ctf-agent
say "Setting up ctf-agent"
if [ -d "$CTF_AGENT/.git" ]; then
  ok "already cloned at $CTF_AGENT"
else
  mkdir -p "$(dirname "$CTF_AGENT")"
  git clone --depth 1 https://github.com/verialabs/ctf-agent.git "$CTF_AGENT" >/dev/null 2>&1
  ok "cloned to $CTF_AGENT"
fi

cd "$CTF_AGENT"
if git diff --quiet 2>/dev/null && [ ! -f backend/agents/ollama_coordinator.py ]; then
  git apply --3way "$HERE/patches/ctf-agent.patch" \
    || die "patch failed to apply — upstream may have moved. See patches/ctf-agent.patch"
  ok "applied patches (local model support, /control, upstream drift fixes)"
else
  ok "patches already applied"
fi

say "Installing ctf-agent dependencies (downloads Python 3.14 on first run)"
uv sync >/dev/null 2>&1 || die "uv sync failed in $CTF_AGENT"
ok "done"

# ---------------------------------------------------------------------- bridge
say "Installing the bridge"
cd "$HERE"
uv sync >/dev/null 2>&1 || die "uv sync failed in $HERE"
ok "done"

# --------------------------------------------------------------------- sandbox
say "Building the solver sandbox image (~8 min first time)"
if docker image inspect ctf-sandbox-slim >/dev/null 2>&1; then
  ok "ctf-sandbox-slim already built"
else
  docker build -f sandbox/Dockerfile.slim -t ctf-sandbox-slim . >/dev/null \
    || die "sandbox build failed"
  ok "ctf-sandbox-slim built"
fi

# ------------------------------------------------------------------------ CTFd
say "Starting a local CTFd to practise against"
if curl -sf -m 5 http://localhost:8000/ >/dev/null 2>&1; then
  ok "already running on :8000"
else
  (cd ctfd && docker compose up -d >/dev/null 2>&1) || die "could not start CTFd"
  for _ in $(seq 1 40); do
    curl -sf -m 3 http://localhost:8000/setup >/dev/null 2>&1 && break
    sleep 3
  done
  ok "running on :8000"
fi

say "Seeding challenges and writing credentials"
OUT="$(uv run --quiet --with requests python scripts/setup_ctfd.py)"
echo "$OUT" | sed 's/^/    /'
TOKEN="$(printf '%s\n' "$OUT" | grep -oE 'ctfd_[0-9a-f]+' | head -1)"

ENV_FILE="$CTF_AGENT/.env"
if [ -n "$TOKEN" ]; then
  if [ -f "$ENV_FILE" ] && grep -q '^CTFD_TOKEN=' "$ENV_FILE"; then
    sed -i "s|^CTFD_TOKEN=.*|CTFD_TOKEN=$TOKEN|" "$ENV_FILE"
  else
    cat >> "$ENV_FILE" <<EOF
CTFD_URL=http://localhost:8000
CTFD_TOKEN=$TOKEN
SANDBOX_IMAGE=ctf-sandbox-slim
CONTAINER_MEMORY_LIMIT=2g
MAX_CONCURRENT_CHALLENGES=2
OLLAMA_BASE_URL=http://127.0.0.1:11435/v1
EOF
  fi
  ok "wrote CTFd credentials to $ENV_FILE"
fi

# ------------------------------------------------------------------------ done
MODEL="$(grep -vE '^\s*#|^\s*$' "$HERE/model.conf" | head -1 | tr -d '[:space:]')"
cat <<EOF

$(printf '\033[1mSetup complete.\033[0m')

Next: connect a model. Currently model.conf says:  $MODEL

  Local (free):   ./scripts/make-ollama-model.sh <a model you have pulled>
                  then put the name it prints into model.conf

  Hosted:         put ANTHROPIC_API_KEY or OPENAI_API_KEY in $ENV_FILE
                  and set model.conf accordingly

Then:             ./scripts/start.sh
                  open http://127.0.0.1:9500 and press the microphone
EOF
