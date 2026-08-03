"""The bridge HTTP server.

Speaks Voicetree's transcription contract on the way in (`POST /send-text` with
`{text, force_flush}`) so Voicetree's existing voice UI can be pointed straight
at it, and ctf-agent's operator contract on the way out (`POST /msg`).

Also runs the graph projector on a background loop when a Voicetree project
folder is configured.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from bridge.config import BridgeSettings
from bridge.coordinator import CoordinatorClient
from bridge.projector import GraphProjector
from bridge.router import Action, route

logger = logging.getLogger(__name__)


class TextRequest(BaseModel):
    """Matches Voicetree's useTranscriptionSender payload."""
    text: str
    force_flush: bool = False


class TranscriptEntry(BaseModel):
    at: str
    heard: str
    action: str
    reason: str
    forwarded: str | None = None


def create_app(settings: BridgeSettings) -> FastAPI:
    state: dict[str, Any] = {
        "transcript": deque(maxlen=200),
        "forwarded": 0,
        "dropped": 0,
        "projected_files": 0,
        "last_projection": None,
        "projector_error": None,
    }
    coordinator = CoordinatorClient(settings.coordinator_base)
    projector = (
        GraphProjector(settings.voicetree_project, settings.graph_subdir)
        if settings.voicetree_project
        else None
    )

    async def projection_loop() -> None:
        """Poll coordinator state and rewrite the Voicetree graph."""
        while True:
            try:
                snapshot = await coordinator.fetch_state()
                if snapshot and projector:
                    changed = projector.project(snapshot)
                    if changed:
                        state["projected_files"] += changed
                        logger.info("projected %d node(s) to the graph", changed)
                    state["last_projection"] = datetime.now(timezone.utc).isoformat()
                    state["projector_error"] = None
            except asyncio.CancelledError:
                raise
            except Exception as e:  # keep the loop alive across transient errors
                state["projector_error"] = str(e)
                logger.warning("projection failed: %s", e)
            await asyncio.sleep(settings.poll_interval_s)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task: asyncio.Task | None = None
        if projector:
            task = asyncio.create_task(projection_loop(), name="projection-loop")
            logger.info("projecting graph into %s", projector.root)
        else:
            logger.info("no BRIDGE_VOICETREE_PROJECT set — graph projection disabled")
        try:
            yield
        finally:
            if task:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
            await coordinator.close()

    app = FastAPI(title="CTF Voice Bridge", version="0.1.0", lifespan=lifespan)

    async def _match_challenge(spoken: str) -> str | None:
        """Map a spoken challenge name onto a real one.

        Speech-to-text renders "caesar-drift" as "caesar drift", and people say
        "the caesar one". Compare on letters and digits only so punctuation and
        spacing stop mattering, then fall back to a containment match.
        """
        snapshot = await coordinator.fetch_state()
        if not snapshot:
            return None
        names = list((snapshot.get("active_swarms") or {}).keys())
        if not names:
            return None

        def norm(s: str) -> str:
            return "".join(c for c in s.lower() if c.isalnum())

        target = norm(spoken)
        if not target:
            return None
        for name in names:
            if norm(name) == target:
                return name
        for name in names:
            n = norm(name)
            if target in n or n in target:
                return name
        return None

    async def handle_text(text: str) -> dict[str, Any]:
        decision = route(text, wake_word=settings.wake_word, min_chars=settings.min_chars)
        entry = TranscriptEntry(
            at=datetime.now(timezone.utc).isoformat(),
            heard=text,
            action=decision.action.value,
            reason=decision.reason,
        )

        if decision.action is Action.CONTROL:
            challenge = decision.challenge
            if challenge:
                resolved = await _match_challenge(challenge)
                if resolved:
                    challenge = resolved
            result = await coordinator.control(decision.control_action, challenge)
            if result is None:
                entry.action = "error"
                entry.reason = "coordinator has no /control endpoint (apply patches/ctf-agent.patch)"
            elif not result.get("ok"):
                entry.action = "error"
                entry.reason = str(result.get("error", "control failed"))
            else:
                entry.reason = f"{decision.control_action} {challenge or 'all'} — done"
                state["forwarded"] += 1
                logger.info("-> control: %s %s", decision.control_action, challenge or "(all)")
            state["transcript"].append(entry.model_dump())
            return entry.model_dump()

        if decision.action is Action.FORWARD:
            try:
                await coordinator.send_message(decision.text)
                entry.forwarded = decision.text
                state["forwarded"] += 1
                logger.info("-> coordinator: %s", decision.text[:160])
            except httpx.RequestError as e:
                entry.action = "error"
                entry.reason = f"coordinator unreachable: {e}"
                logger.error("coordinator unreachable: %s", e)
            except httpx.HTTPStatusError as e:
                entry.action = "error"
                entry.reason = f"coordinator rejected: {e.response.status_code}"
        elif decision.action is Action.LOCAL:
            entry.reason = "answered locally"
            state["dropped"] += 0
        else:
            state["dropped"] += 1

        state["transcript"].append(entry.model_dump())
        return entry.model_dump()

    @app.get("/", response_class=HTMLResponse)
    async def dashboard() -> Any:
        """The operator UI: microphone, live swarm state, transcript."""
        page = Path(__file__).parent / "static" / "index.html"
        if not page.exists():
            return HTMLResponse("<h1>UI missing</h1><p>bridge/static/index.html not found.</p>", 500)
        return FileResponse(page)

    @app.post("/send-text")
    async def send_text(req: TextRequest) -> dict[str, Any]:
        """Voicetree-compatible endpoint. Returns buffer_length as its UI expects."""
        result = await handle_text(req.text)
        return {"buffer_length": len(state["transcript"]), "decision": result}

    @app.post("/voice")
    async def voice(req: TextRequest) -> dict[str, Any]:
        """Clearer alias for non-Voicetree clients."""
        return await handle_text(req.text)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "ok": True,
            "coordinator": settings.coordinator_base,
            "coordinator_up": await coordinator.is_up(),
            "wake_word": settings.wake_word or "(disabled)",
            "projecting_to": str(projector.root) if projector else None,
            "forwarded": state["forwarded"],
            "dropped": state["dropped"],
            "projected_files": state["projected_files"],
            "last_projection": state["last_projection"],
            "projector_error": state["projector_error"],
        }

    @app.get("/transcript")
    async def transcript(limit: int = 50) -> dict[str, Any]:
        items = list(state["transcript"])[-limit:]
        return {"count": len(items), "entries": items}

    @app.get("/state")
    async def proxied_state() -> dict[str, Any]:
        """Pass through the coordinator's swarm state (handy for debugging)."""
        snapshot = await coordinator.fetch_state()
        return snapshot or {"error": "coordinator unreachable or /state not patched in"}

    return app
