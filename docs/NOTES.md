# Engineering notes

Why the pieces exist, and the traps that cost real time. Read this when
something misbehaves.

## The design

Neither upstream needed much modification, because both already had the socket
the other wanted.

ctf-agent accepts free-text operator messages over HTTP, and its coordinator is
an LLM that reads them as natural language — so transcribed speech is forwarded
verbatim and the coordinator does the intent understanding. There is no second
model interpreting your voice.

Voicetree's graph *is* a watched folder of markdown, so projecting swarm state
onto it is a matter of writing files, not calling an API.

```
  microphone
     │  browser SpeechRecognition
     ▼
  POST /send-text                    ← Voicetree's own transcription contract
     │
  [ bridge ]  wake-word gating, direct-execution stop commands
     │  POST /msg      (conversational, model-mediated)
     │  POST /control  (deterministic: kill / kill_all / spawn)
     ▼
  ctf-agent coordinator ──spawns──▶ solver swarms in Docker sandboxes
     │                                    │
     │  GET /state                        │  OpenAI-compatible calls
     ▼                                    ▼
  [ graph projector ]              [ tool-calling shim ] ──▶ Ollama
     │  writes markdown
     ▼
  <project>/ctf/*.md               ← watched, drawn as a live graph
```

## Making a local model drive the solvers

ctf-agent's solvers are pure tool-calling agents: they run bash in a sandbox and
submit flags. A model that cannot emit tool calls does not solve slowly — it does
not solve at all, and it fails *silently*, narrating what it would do while the
agent waits for a call that never arrives.

Some Ollama models are like this. The template has no tool-calling wiring, so the
`tools` field is simply ignored.

**Do not trust `/api/show`.** It reported `capabilities: ["tools"]` for a model
that never emitted one. Branching on that flag produces two code paths where the
wrong one fails quietly.

`bridge/toolshim.py` sidesteps both problems: it presents an OpenAI-compatible
endpoint, renders the tool contract into the prompt, asks for a JSON object, and
translates the reply back into real `tool_calls`. Prior turns are flattened
first, since a conversation full of `role: "tool"` messages means nothing to a
model that has never seen that format.

Measured on a 9B, decoding a base64 flag through a `run_bash` tool:

| Path | Result | Time |
|---|---|---|
| Native `tools` field | prose, no tool call | 84–127s |
| Through the shim | correct call, correct flag | ~10s |

Faster too, because JSON-mode replies are short where prose rambles. The shim
defaults to prompted mode for everything; `--trust-native` opts a known-good
model onto the native path and demotes it automatically if it fails to deliver.

## Context exhaustion truncates tool arguments, silently

The failure mode worth internalising. An agent loop grows its transcript without
bound. Once a small model's window fills, it keeps emitting *syntactically valid*
tool calls with **truncated arguments**.

Observed: `submit_flag` called with `{"flag": "c"}` thirty times in a row, while
the correct flag sat in the model's own findings a few lines above. Nothing
errors. The loop just never converges.

Ollama silently drops the front of an oversized prompt — including the tool
contract — so the model loses its instructions and starts improvising.

The shim trims history to the system prompt plus recent turns, leaving a note in
place of the elided middle so the model doesn't redo work.

**Both a message count and a size budget are required.** A count cap alone was
not enough: a single `bash` result can be tens of kilobytes, and 14 of those
still sent 25.3k tokens into a 16k window. Oversized individual messages are cut
from the middle, keeping head and tail where tool output carries its meaning.

Effect on a trivial challenge: minutes-or-never → **30 seconds**, and
single-character flag submissions went from 30 to 0.

## One GPU is a bottleneck the swarm design does not expect

ctf-agent is built around *racing* several models per challenge. A single Ollama
instance serves one request at a time, so the coordinator and every solver queue
behind each other and the race collapses into a slow round-robin.

Consequences worth knowing:

- The first call after idle is slow — Ollama unloads after ~5 minutes and
  reloading several GB is not instant. It looks like a hang.
- Solvers can starve the coordinator for minutes. This is why stop commands
  bypass the model entirely (`POST /control`).
- Use `--max-challenges 1` while iterating.
- Racing only pays off with hosted models or multiple GPUs.

## Upstream fixes

All in `patches/ctf-agent.patch`, applied by `bootstrap.sh`.

**`GET /state`** — the operator endpoint was write-only, so nothing outside the
process could read swarm state. Serves what `get_status()` already builds.

**`POST /control`** — deterministic `kill`, `kill_all`, `spawn` that do not route
through the LLM.

**Three dependency-drift fixes.** ctf-agent ships no lockfile, so a fresh install
gets whatever pydantic-ai is current:

- `OpenAIModel` → `OpenAIChatModel`. Aliased at import; without it nothing runs.
- **`result.usage()` became a property.** Calling it raises `'RunUsage' object is
  not callable` and kills the solver on its *first completed turn* — the tool
  loop works, the flag may even be found, then it dies while recording cost.
  This was the single biggest cause of runs that looked busy and solved nothing.
- `--image` had a CLI default that silently overrode `SANDBOX_IMAGE` from `.env`.

**`retries=5` on the solver agent** — pydantic-ai defaults to one retry on
structured output while tools get four, so a single malformed `final_result`
ended runs whose tool loop was working fine.

**An `ollama` provider and coordinator backend.** Upstream ships Claude and Codex
coordinators only, both assuming a frontier model with a large context. The local
one exposes five tools instead of nine, keeps its prompt short, and caps history
— a small model given nine tools and an unbounded transcript picks badly.
`read_solver_trace` is omitted because its output alone can exceed the window.

Without this backend a run with no credentials still *appears* to work, because
ctf-agent auto-spawns swarms regardless of what the coordinator does. Spoken
commands reach a coordinator that silently no-ops.

**Local providers cost nothing, silently** — `calc_cost` short-circuits for
`ollama` instead of logging `Could not calculate cost` every turn.

**Auto-submit an unverified flag.** The solver prompt says to verify with
`submit_flag` before reporting, and weaker models simply do not — they return a
`FlagFound` structured output having never submitted anything. Upstream then
treats the run as `GAVE_UP` *while holding the correct answer*. Observed with a
local 9B that ran 43 bash calls, decoded the flag, and never submitted it once.
The solver now submits a reported-but-unverified flag itself, through the
swarm's existing dedup and cooldown path.

**`bump_agent` argument shape.** Upstream takes a `model_spec` naming one solver;
a 9B reliably put the technique in that field and the rationale in the other,
producing a bump against a nonexistent solver that silently did nothing. The
local coordinator drops the argument and bumps every solver on the challenge.

## Windows / WSL / Docker traps

Each of these cost real time.

**Voicetree is WSL2-only on Windows** — it requires tmux. Cloning it on the
Windows side also trips `MAX_PATH`; `git config core.longpaths true` is needed.

**`df` inside WSL lies about free space.** It reports the *virtual* size of the
sparse VHDX — 944 GB free while the host drive had under 10 GB. Check the Windows
side before any large build. A full sandbox build filled C: to zero and took
Docker down with a SIGBUS.

**Docker Desktop leaves orphaned sockets.** After an unclean exit it leaves
AF_UNIX reparse points in `%LOCALAPPDATA%\Docker\run` and
`%LOCALAPPDATA%\docker-secrets-engine`. On the next launch it tries to remove
them, fails with *"The file cannot be accessed by the system"*, and dies at
startup. The files cannot be deleted, but the containing directory can be
renamed — `scripts/docker-clean-start.ps1` does this. Do **not** click "Reset to
factory defaults"; it wipes every image and volume and is not what the error
calls for.

**Docker's build DNS is unreliable under WSL.** Long `apt-get` stages fail
partway with `Could not resolve 'archive.ubuntu.com'`. Pin
`"dns": ["8.8.8.8", "1.1.1.1"]` in `~/.docker/daemon.json`.

**Windows PowerShell 5.1 writes a UTF-8 BOM.** `Set-Content -Encoding utf8` emits
`EF BB BF`, and Docker's Go JSON parser rejects it (`invalid character 'ï'`),
bricking Docker Desktop at startup. Use
`[System.IO.File]::WriteAllText($p, $json, (New-Object System.Text.UTF8Encoding($false)))`.

**Reaching Windows services from WSL needs mirrored networking.** WSL2's default
NAT cannot reach a Windows process on `127.0.0.1`, and the WSL adapter sits
behind the *Hyper-V* firewall, which is separate from Windows Firewall and needs
admin to change. Setting `networkingMode=mirrored` in `%USERPROFILE%\.wslconfig`
avoids all of it and needs no elevation. This is what lets WSL reach Ollama on
the host.

**Moving Docker's data disk off C:** `scripts/move-docker-disk-to-d.ps1`. The
`dataFolder` setting exists in the backend binary but is ignored by the WSL2
backend. A junction works, with one crucial caveat: Docker will **not create** a
disk through it (the engine 500s on every API call and never initialises) but it
**opens an existing one** fine. So move the vhdx through first, then junction.

**Freeing space inside a VHDX never returns it to Windows.** Sparse disks do not
shrink without compaction, which needs admin.

## Graph projection

Voicetree does not scan a vault wholesale — it indexes only its configured read
paths, and on first open it creates a dated working folder and points both
`readPaths` and `writeFolderPath` at it. Nodes written anywhere else exist on
disk and never appear in the graph.

The projector asks the running daemon where to write (its port is published at
`<project>/.voicetree/graphd.port`), re-checks every 30s so it follows Voicetree
if that starts after the bridge, and cleans up its own copies at the old
location. Verified: `vt-graphd` indexes the projected nodes and picks up new ones
live.

Writes are atomic (temp file + rename) and skipped when content is unchanged, so
the watcher isn't spammed on every poll.
