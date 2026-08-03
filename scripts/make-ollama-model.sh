#!/usr/bin/env bash
# Build an Ollama model variant with a context window big enough for agent work.
#
#   ./scripts/make-ollama-model.sh qwen2.5-coder:7b
#   ./scripts/make-ollama-model.sh llama3.1:8b 32768
#
# Why this exists: Ollama defaults every model to num_ctx 4096 regardless of what
# the model supports, and it SILENTLY TRUNCATES past that. For a chatbot you get
# a bit of forgetfulness. For an agent loop you get a model that quietly forgets
# its own tool history, repeats work, and emits truncated arguments that are
# still valid JSON — failures that look like the model being stupid rather than
# the runtime dropping half the prompt.
set -euo pipefail

BASE="${1:-}"
CTX="${2:-16384}"

if [ -z "$BASE" ]; then
  echo "usage: $0 <ollama-model> [context-size]"
  echo
  echo "available locally:"
  ollama list 2>/dev/null | tail -n +2 | awk '{print "  " $1}' || echo "  (ollama not reachable)"
  exit 1
fi

command -v ollama >/dev/null || { echo "ollama not on PATH"; exit 1; }

if ! ollama list 2>/dev/null | awk '{print $1}' | grep -qx "$BASE"; then
  echo "Model '$BASE' is not pulled. Fetching it..."
  ollama pull "$BASE"
fi

NAME="$(printf '%s' "$BASE" | cut -d: -f1 | tr '/' '-')-ctf"
TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT

cat > "$TMP" <<EOF
FROM $BASE

# Keep in sync with CONTEXT_WINDOWS in ctf-agent/backend/models.py if you add an
# entry there; the shim also trims history independently, so this is a ceiling
# rather than something the agent relies on.
PARAMETER num_ctx $CTX
PARAMETER temperature 0.4
PARAMETER top_p 0.9
# Solvers iterate; stopping early on a stray token wastes a whole turn.
PARAMETER repeat_penalty 1.05
EOF

echo "Creating '$NAME' from '$BASE' with num_ctx=$CTX ..."
ollama create "$NAME" -f "$TMP"

echo
echo "Done. Put this in model.conf:"
echo
echo "    ollama/$NAME"
echo
echo "If the model does not fit in VRAM at this context size it will spill into"
echo "system RAM and crawl. Check with:  ollama ps"
