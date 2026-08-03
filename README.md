# CTF Voice Bridge

Talk into a microphone. A swarm of AI agents attacks CTF challenges in Docker
sandboxes. Watch them work.

Bring your own model — local via Ollama, or hosted. It's one line of config.

```
  🎙  "agent, spawn a swarm on caesar drift"
       │
       ▼
  [ bridge ] ──▶ [ ctf-agent coordinator ] ──▶ solver swarms in Docker
       │                                            │
       └──────── live dashboard ◀───────────────────┘
```

This wires together [verialabs/ctf-agent](https://github.com/verialabs/ctf-agent)
(the solver swarms) and the speech/graph ideas from
[voicetree](https://github.com/voicetreelab/voicetree), plus a shim that makes
models without native tool-calling work anyway.

---

## Quickstart

**Requirements:** Docker, git, curl. On Windows, run everything inside **WSL2**.

### 1. Clone and bootstrap — ~5 min

```bash
git clone https://github.com/arlingtonmkell/ctf-voice-bridge.git
cd ctf-voice-bridge
./scripts/bootstrap.sh
```

That clones ctf-agent, applies the patches, installs dependencies, builds the
solver sandbox, and starts a local CTFd with two practice challenges.

### 2. Connect your model — ~1 min

**Local (free, no API key).** Ollama defaults every model to a 4096-token context
and silently truncates past it, which breaks agent loops — so build a variant
with a real window first:

```bash
./scripts/make-ollama-model.sh qwen2.5-coder:7b
```

It prints a name. Put it in `model.conf` (bootstrap created it from
[`model.conf.example`](model.conf.example)):

```
ollama/qwen2.5-coder-ctf
```

**Hosted (better solve rates, costs money).** Put a key in `~/ctfvoice/ctf-agent/.env`:

```
ANTHROPIC_API_KEY=sk-ant-...
```

and set `model.conf` to `claude-sdk/claude-opus-4-6/max`.

> Comma-separate models to race them against each challenge — that's ctf-agent's
> whole design. Worth it with hosted models; with one local GPU it's just a queue.

### 3. Run it

```bash
./scripts/start.sh
```

Open **http://127.0.0.1:9500**, click 🎙, and say:

> "agent, spawn a swarm on caesar drift"

Speech uses the browser's own recogniser — no API key, no STT service. Chrome or Edge.

### 4. Point it at a real CTF

Edit `~/ctfvoice/ctf-agent/.env`:

```
CTFD_URL=https://ctf.example.com
CTFD_TOKEN=ctfd_your_api_token
```

Restart with `./scripts/start.sh`. Any CTFd-based competition works.

> Only point this at a CTF you're authorised to play. Develop against the bundled
> local instance, not a live scoreboard.

---

## Talking to it

Say the wake word (`agent` by default), then a command:

| Say | What happens |
|---|---|
| "agent, spawn a swarm on caesar drift" | Coordinator launches solvers |
| "agent, tell the solvers to try rot13" | Broadcast a hint |
| "agent, what's the status" | Coordinator reports |
| "agent, kill the swarm on caesar drift" | Stopped **immediately** |
| "so anyway, about lunch" | Ignored — no wake word |

Stop commands bypass the model deliberately. Everything else is forwarded as
natural language for the coordinator to interpret, but under load the coordinator
can be minutes behind — exactly when you want it to stop. So `kill`/`stop`/
`cancel` execute directly.

No microphone? Everything works headless:

```bash
uv run ctf-bridge say "agent, spawn a swarm on caesar drift"
uv run ctf-bridge status
```

---

## Configuration

| Var | Default | Meaning |
|---|---|---|
| `BRIDGE_WAKE_WORD` | `agent` | Keeps ambient conversation out. Empty = forward everything |
| `BRIDGE_COORDINATOR_PORT` | `9400` | Must match ctf-agent's `--msg-port` |
| `BRIDGE_VOICETREE_PROJECT` | *(unset)* | Folder to write the live graph into |
| `BRIDGE_PORT` | `9500` | Dashboard |

The bridge also writes swarm state as markdown with wikilinks, so it can be
opened as a live graph in Voicetree or Obsidian. Set `BRIDGE_VOICETREE_PROJECT`
to enable.

---

## What's in here

| Path | |
|---|---|
| `bridge/toolshim.py` | Gives any Ollama model working tool-calling |
| `bridge/server.py` | Dashboard, voice endpoint, graph projection |
| `bridge/router.py` | Wake-word gating, direct-execution stop commands |
| `patches/ctf-agent.patch` | All upstream changes, one applyable diff |
| `scripts/bootstrap.sh` | The 5-minute setup |
| `scripts/start.sh` | Brings the stack up in tmux |
| `sandbox/Dockerfile.slim` | Solver sandbox (1.3GB) — upstream's full image is 10GB |

[`docs/NOTES.md`](docs/NOTES.md) has the engineering detail: why the shim exists,
the upstream bugs fixed, and the Windows/WSL/Docker traps — worth reading if
something misbehaves.

## Licence

MIT. Bundles patches to [ctf-agent](https://github.com/verialabs/ctf-agent) (MIT).
