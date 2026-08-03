"""A stand-in for ctf-agent's coordinator.

Implements the exact two endpoints the bridge talks to — `POST /msg` (upstream)
and `GET /state` (added by our patch) — so the whole voice -> graph pipeline can
be exercised without burning API credit or needing model credentials.

    python scripts/mock_coordinator.py --port 9400
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

# Mutable fake swarm state; operator messages mutate it so projection visibly reacts.
STATE: dict = {
    "solved": [],
    "active_swarms": {
        "warmup-base64": {
            "challenge": "warmup-base64",
            "cancelled": False,
            "winner": None,
            "agents": {
                "claude-sdk/claude-opus-4-6/medium": {
                    "findings": "Spotted a base64 blob in the description; decoding now.",
                    "status": "running",
                },
                "codex/gpt-5.4": {
                    "findings": "Confirmed padding is valid base64. Decoding.",
                    "status": "running",
                },
            },
        }
    },
    "cost_usd": 0.0,
    "results": {},
    "model_specs": ["claude-sdk/claude-opus-4-6/medium", "codex/gpt-5.4"],
}

MESSAGES: list[dict] = []
_lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/state"):
            with _lock:
                self._json(200, STATE)
        elif self.path.startswith("/messages"):
            with _lock:
                self._json(200, {"messages": MESSAGES})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if not self.path.startswith("/msg"):
            self._json(404, {"error": "not found"})
            return
        length = int(self.headers.get("content-length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            message = json.loads(raw).get("message", raw.decode())
        except (json.JSONDecodeError, UnicodeDecodeError):
            message = raw.decode("utf-8", errors="replace")

        with _lock:
            MESSAGES.append({"at": time.time(), "message": message})
            self._simulate(message)

        print(f"[mock-coordinator] OPERATOR MESSAGE: {message}")
        self._json(200, {"ok": True, "queued": message[:200]})

    def _simulate(self, message: str) -> None:
        """Crude keyword reactions so the graph visibly changes as you speak."""
        lowered = message.lower()
        if "spawn" in lowered and "caesar" in lowered:
            STATE["active_swarms"]["caesar-drift"] = {
                "challenge": "caesar-drift",
                "cancelled": False,
                "winner": None,
                "agents": {
                    spec: {"findings": "Just spawned; reading the challenge.", "status": "running"}
                    for spec in STATE["model_specs"]
                },
            }
        if "kill" in lowered and "caesar" in lowered:
            if "caesar-drift" in STATE["active_swarms"]:
                STATE["active_swarms"]["caesar-drift"]["cancelled"] = True
        if "solved" in lowered or "flag" in lowered:
            swarm = STATE["active_swarms"].get("warmup-base64")
            if swarm:
                swarm["winner"] = "ctf{base64_is_not_encryption}"
                STATE["solved"] = ["warmup-base64"]
                STATE["results"]["warmup-base64"] = {"flag": "ctf{base64_is_not_encryption}"}
                STATE["cost_usd"] = 0.42

    def log_message(self, *args) -> None:  # silence default noise
        pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9400)
    args = ap.parse_args()
    server = HTTPServer(("127.0.0.1", args.port), Handler)
    print(f"[mock-coordinator] listening on http://127.0.0.1:{args.port}")
    print("  POST /msg    — operator inbox")
    print("  GET  /state  — swarm state")
    server.serve_forever()


if __name__ == "__main__":
    main()
