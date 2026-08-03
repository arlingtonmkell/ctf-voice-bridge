"""Projects live ctf-agent swarm state into a Voicetree project as markdown nodes.

Voicetree's graph *is* a folder of markdown files with YAML frontmatter and
wikilinks, and its daemon already watches that folder. So projection needs no
Voicetree API calls at all — writing files is the integration.

Node layout:

    <project>/<subdir>/CTF Session.md          root
    <project>/<subdir>/<challenge>.md          one per challenge
    <project>/<subdir>/<challenge> - <model>.md one per racing solver

Files are only rewritten when their content actually changes, so the watcher
isn't spammed on every poll.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)


def resolve_project_dir(configured: str) -> Path:
    """Find the folder Voicetree will actually index.

    Voicetree does not scan a vault wholesale — it indexes only its configured
    read paths, and on first open it creates a dated working folder (say
    `voicetree-3-8/`) and points both `readPaths` and `writeFolderPath` at it.
    Nodes written anywhere else are silently invisible: the files exist, the
    graph just never shows them.

    So when a daemon is running for this project, ask it where to write. Its
    port is published at `<project>/.voicetree/graphd.port`. Falls back to the
    configured path when nothing is running, which is also the right answer for
    a plain Obsidian vault.
    """
    base = Path(configured).expanduser()
    port_file = base / ".voicetree" / "graphd.port"
    if not port_file.exists():
        return base
    try:
        port = int(port_file.read_text(encoding="utf-8").strip())
        resp = httpx.get(f"http://127.0.0.1:{port}/project", timeout=3.0)
        write_path = (resp.json() or {}).get("writeFolderPath")
    except (ValueError, OSError, httpx.HTTPError) as e:
        logger.debug("could not ask vt-graphd where to write (%s); using %s", e, base)
        return base
    if write_path and Path(write_path).is_dir():
        logger.info("projecting into Voicetree's write folder: %s", write_path)
        return Path(write_path)
    return base

_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_name(name: str) -> str:
    """Make a string safe as a filename on both Windows and POSIX."""
    cleaned = _UNSAFE.sub("-", name).strip(" .")
    return (cleaned or "unnamed")[:120]


def _fm(props: dict[str, Any]) -> str:
    """Render a YAML frontmatter block."""
    lines = ["---"]
    for k, v in props.items():
        if isinstance(v, bool):
            lines.append(f"{k}: {str(v).lower()}")
        elif isinstance(v, (int, float)):
            lines.append(f"{k}: {v}")
        else:
            text = str(v).replace("\n", " ")
            lines.append(f'{k}: "{text}"')
    lines.append("---")
    return "\n".join(lines)


class GraphProjector:
    # How often to re-ask where Voicetree wants its nodes.
    RERESOLVE_EVERY_S = 30.0

    def __init__(self, project_dir: str, subdir: str = "ctf") -> None:
        self._configured = project_dir
        self._subdir = subdir
        self.root = resolve_project_dir(project_dir) / subdir
        self._resolved_at = time.monotonic()
        self._written: dict[Path, str] = {}

    def _refresh_root(self) -> None:
        """Follow Voicetree if it starts (or moves) after we did.

        The write folder is only discoverable while a daemon is running, so a
        bridge started first resolves to the fallback and would otherwise keep
        writing somewhere Voicetree never indexes — nodes present on disk,
        invisible in the graph.
        """
        if time.monotonic() - self._resolved_at < self.RERESOLVE_EVERY_S:
            return
        self._resolved_at = time.monotonic()
        new_root = resolve_project_dir(self._configured) / self._subdir
        if new_root == self.root:
            return

        logger.info("graph target moved: %s -> %s", self.root, new_root)
        # Remove the copies we left at the old location, otherwise the vault ends
        # up with two divergent sets of the same nodes. Only paths this projector
        # actually wrote are touched.
        for path in self._written:
            try:
                path.unlink(missing_ok=True)
            except OSError as e:
                logger.debug("could not remove stale node %s: %s", path, e)
        try:
            self.root.rmdir()  # only succeeds if now empty
        except OSError:
            pass

        self.root = new_root
        self._written.clear()  # force a full rewrite at the new location

    def _write(self, path: Path, content: str) -> bool:
        """Write only if changed. Returns True when the file was touched."""
        if self._written.get(path) == content:
            return False
        # Guard against an external edit we'd silently clobber-check against.
        if path.exists() and path.read_text(encoding="utf-8") == content:
            self._written[path] = content
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(content, encoding="utf-8")
        tmp.replace(path)
        self._written[path] = content
        return True

    def project(self, state: dict[str, Any]) -> int:
        """Write the whole graph for one state snapshot. Returns files changed."""
        self._refresh_root()
        solved: list[str] = sorted(state.get("solved") or [])
        swarms: dict[str, Any] = state.get("active_swarms") or {}
        cost = state.get("cost_usd", 0.0)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")

        changed = 0
        challenge_names = sorted(swarms.keys())

        # --- root node ------------------------------------------------------
        root_links = "\n".join(f"- [[{safe_name(n)}]]" for n in challenge_names) or "_No active swarms._"
        solved_list = "\n".join(f"- {n}" for n in solved) or "_None yet._"
        root = "\n".join([
            _fm({
                "type": "ctf-session",
                "active_swarms": len(challenge_names),
                "solved": len(solved),
                "cost_usd": round(float(cost or 0.0), 4),
                "updated": stamp,
            }),
            "",
            "# CTF Session",
            "",
            f"**{len(solved)} solved** · **{len(challenge_names)} swarms running** · **${float(cost or 0.0):.2f}** spent",
            "",
            "## Active challenges",
            root_links,
            "",
            "## Solved",
            solved_list,
            "",
        ])
        changed += int(self._write(self.root / "CTF Session.md", root))

        # --- per-challenge and per-solver nodes -----------------------------
        for name in challenge_names:
            swarm = swarms[name] or {}
            agents: dict[str, Any] = swarm.get("agents") or {}
            winner = swarm.get("winner")
            cancelled = bool(swarm.get("cancelled"))
            status = "solved" if winner else ("stopped" if cancelled else "running")

            agent_links = []
            for model_spec, info in sorted(agents.items()):
                node_name = safe_name(f"{name} - {model_spec}")
                agent_links.append(f"- [[{node_name}]] — `{(info or {}).get('status', '?')}`")

                findings = ((info or {}).get("findings") or "").strip() or "_No findings reported yet._"
                agent_doc = "\n".join([
                    _fm({
                        "type": "ctf-solver",
                        "challenge": name,
                        "model": model_spec,
                        "status": (info or {}).get("status", "unknown"),
                        "updated": stamp,
                    }),
                    "",
                    f"# {model_spec}",
                    "",
                    f"Racing on [[{safe_name(name)}]].",
                    "",
                    "## Findings",
                    "",
                    findings,
                    "",
                ])
                changed += int(self._write(self.root / f"{node_name}.md", agent_doc))

            challenge_doc = "\n".join([
                _fm({
                    "type": "ctf-challenge",
                    "challenge": name,
                    "status": status,
                    "solvers": len(agents),
                    "flag": winner or "",
                    "updated": stamp,
                }),
                "",
                f"# {name}",
                "",
                f"Part of [[CTF Session]]. Status: **{status}**",
                "",
                (f"**Flag:** `{winner}`" if winner else "_No flag yet._"),
                "",
                "## Racing solvers",
                "\n".join(agent_links) or "_None._",
                "",
            ])
            changed += int(self._write(self.root / f"{safe_name(name)}.md", challenge_doc))

        return changed
