"""Client for ctf-agent's coordinator process.

ctf-agent already exposes an operator inbox over HTTP (`POST /msg`), and its
coordinator is itself an LLM that reads those messages as natural language. That
is why this bridge does *not* run a model of its own: transcribed speech is
forwarded verbatim and the coordinator does the intent understanding.

`GET /state` is not in upstream ctf-agent — it is added by the small patch in
`patches/`. The client degrades gracefully when it is absent.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class CoordinatorClient:
    def __init__(self, base_url: str, timeout: float = 5.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(timeout=timeout)

    async def close(self) -> None:
        await self._client.aclose()

    async def send_message(self, message: str) -> dict[str, Any]:
        """Push an operator message into the coordinator's inbox."""
        resp = await self._client.post(f"{self.base_url}/msg", json={"message": message})
        resp.raise_for_status()
        return resp.json()

    async def fetch_state(self) -> dict[str, Any] | None:
        """Read live swarm state. Returns None if the coordinator is down or unpatched."""
        try:
            resp = await self._client.get(f"{self.base_url}/state")
        except httpx.RequestError as e:
            logger.debug("coordinator unreachable: %s", e)
            return None
        if resp.status_code == 404:
            logger.warning(
                "Coordinator has no /state endpoint — apply patches/ctf_agent_state_endpoint.py "
                "to enable graph projection."
            )
            return None
        if resp.status_code != 200:
            return None
        try:
            return resp.json()
        except ValueError:
            return None

    async def control(self, action: str, challenge: str = "") -> dict[str, Any] | None:
        """Run an operator action directly, bypassing the coordinator LLM.

        Needed because under a single local GPU the solvers can starve the
        coordinator for minutes, so a spoken "kill it" routed through the model
        may not land until long after it was wanted.
        """
        try:
            resp = await self._client.post(
                f"{self.base_url}/control",
                json={"action": action, "challenge": challenge},
            )
        except httpx.RequestError as e:
            logger.debug("control unreachable: %s", e)
            return None
        if resp.status_code == 404:
            logger.warning("Coordinator has no /control endpoint — apply patches/ctf-agent.patch")
            return None
        try:
            return resp.json()
        except ValueError:
            return None

    async def is_up(self) -> bool:
        try:
            await self._client.get(f"{self.base_url}/state")
            return True
        except httpx.RequestError:
            return False
