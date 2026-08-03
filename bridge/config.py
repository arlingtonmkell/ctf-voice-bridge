"""Bridge settings. All values overridable via BRIDGE_* env vars or .env."""

from __future__ import annotations

from pydantic_settings import BaseSettings


class BridgeSettings(BaseSettings):
    # --- where ctf-agent's coordinator is listening -------------------------
    # ctf-agent starts its operator endpoint on 127.0.0.1:<msg_port>. Launch it
    # with `--msg-port 9400` so this is deterministic (0 = auto-pick, which we
    # cannot guess from another process).
    coordinator_host: str = "127.0.0.1"
    coordinator_port: int = 9400

    # --- speech gating ------------------------------------------------------
    # A wake word stops ambient conversation from being fed to the coordinator.
    # Empty string disables gating (everything transcribed is forwarded).
    wake_word: str = "agent"
    # Utterances shorter than this are dropped as transcription noise.
    min_chars: int = 4

    # --- graph projection ---------------------------------------------------
    # Voicetree project folder. The projector writes markdown nodes under
    # <voicetree_project>/<graph_subdir>/. Leave blank to disable projection.
    voicetree_project: str = ""
    graph_subdir: str = "ctf"
    poll_interval_s: float = 3.0

    # --- this server --------------------------------------------------------
    host: str = "127.0.0.1"
    port: int = 9500

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "env_prefix": "BRIDGE_",
        "extra": "ignore",
    }

    @property
    def coordinator_base(self) -> str:
        return f"http://{self.coordinator_host}:{self.coordinator_port}"
