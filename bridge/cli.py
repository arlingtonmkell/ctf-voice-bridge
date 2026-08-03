"""CLI: run the bridge, or talk to it without a microphone."""

from __future__ import annotations

import json
import logging
import sys

import click
import httpx
import uvicorn
from rich.console import Console
from rich.table import Table

from bridge.config import BridgeSettings

console = Console()


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="[%(asctime)s] %(levelname)-7s %(message)s",
        datefmt="%X",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)


@click.group()
def main() -> None:
    """CTF Voice Bridge — speak to a swarm of CTF solvers."""


@main.command()
@click.option("--host", default=None, help="Bind host")
@click.option("--port", default=None, type=int, help="Bind port")
@click.option("--coordinator-port", default=None, type=int, help="ctf-agent operator port")
@click.option("--voicetree-project", default=None, help="Voicetree project folder for graph projection")
@click.option("--wake-word", default=None, help="Wake word ('' to disable gating)")
@click.option("-v", "--verbose", is_flag=True)
def serve(host, port, coordinator_port, voicetree_project, wake_word, verbose) -> None:
    """Run the bridge server."""
    _setup_logging(verbose)
    settings = BridgeSettings()
    if host:
        settings.host = host
    if port:
        settings.port = port
    if coordinator_port:
        settings.coordinator_port = coordinator_port
    if voicetree_project is not None:
        settings.voicetree_project = voicetree_project
    if wake_word is not None:
        settings.wake_word = wake_word

    from bridge.server import create_app

    console.print("[bold]CTF Voice Bridge[/bold]")
    console.print(f"  listening    http://{settings.host}:{settings.port}")
    console.print(f"  coordinator  {settings.coordinator_base}")
    console.print(f"  wake word    {settings.wake_word or '(disabled — forwarding everything)'}")
    console.print(f"  graph        {settings.voicetree_project or '(projection disabled)'}")
    console.print()

    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_level="debug" if verbose else "warning",
    )


@main.command()
@click.option("--host", default="127.0.0.1", help="Bind host")
@click.option("--port", default=11435, type=int, help="Bind port")
@click.option("--ollama", default="http://127.0.0.1:11434", help="Upstream Ollama base URL")
@click.option("--trust-native", is_flag=True,
              help="Try the model's native tool calling first (Ollama's capability flag is unreliable)")
@click.option("-v", "--verbose", is_flag=True)
def shim(host: str, port: int, ollama: str, trust_native: bool, verbose: bool) -> None:
    """Run the OpenAI-compatible tool-calling shim in front of Ollama.

    Gives models whose chat template lacks tool-calling wiring (glm4, among
    others) a working tool loop, so the model stays a one-line swap.
    """
    _setup_logging(verbose)
    from bridge.toolshim import create_shim

    console.print("[bold]Ollama tool-calling shim[/bold]")
    console.print(f"  listening  http://{host}:{port}/v1")
    console.print(f"  upstream   {ollama}")
    console.print("\n  point ctf-agent at it with:")
    console.print(f"    OLLAMA_BASE_URL=http://{host}:{port}/v1")
    console.print()

    uvicorn.run(create_shim(ollama, trust_native=trust_native), host=host, port=port,
                log_level="debug" if verbose else "warning")


@main.command()
@click.argument("text", nargs=-1, required=True)
@click.option("--port", default=None, type=int)
def say(text: tuple[str, ...], port: int | None) -> None:
    """Send TEXT to the bridge as if it had been spoken."""
    settings = BridgeSettings()
    target = f"http://{settings.host}:{port or settings.port}/voice"
    payload = " ".join(text)
    try:
        resp = httpx.post(target, json={"text": payload, "force_flush": True}, timeout=10)
        resp.raise_for_status()
    except httpx.RequestError as e:
        console.print(f"[red]Bridge unreachable at {target}[/red]  ({e})")
        console.print("Start it with: [bold]ctf-bridge serve[/bold]")
        sys.exit(1)
    data = resp.json()
    action = data.get("action", "?")
    colour = {"forward": "green", "drop": "yellow", "error": "red"}.get(action, "white")
    console.print(f"[{colour}]{action}[/{colour}] — {data.get('reason','')}")
    if data.get("forwarded"):
        console.print(f"  sent: {data['forwarded']}")


@main.command()
@click.option("--port", default=None, type=int)
def status(port: int | None) -> None:
    """Show bridge health and recent transcript."""
    settings = BridgeSettings()
    base = f"http://{settings.host}:{port or settings.port}"
    try:
        health = httpx.get(f"{base}/health", timeout=10).json()
    except httpx.RequestError as e:
        console.print(f"[red]Bridge unreachable at {base}[/red] ({e})")
        sys.exit(1)

    table = Table(show_header=False, box=None)
    for k, v in health.items():
        table.add_row(str(k), str(v))
    console.print(table)

    try:
        tr = httpx.get(f"{base}/transcript?limit=10", timeout=10).json()
    except httpx.RequestError:
        return
    if tr.get("entries"):
        console.print("\n[bold]Recent transcript[/bold]")
        for e in tr["entries"]:
            console.print(f"  [{e['action']}] {e['heard'][:80]}")


@main.command()
@click.option("--port", default=None, type=int)
def state(port: int | None) -> None:
    """Dump the coordinator's live swarm state."""
    settings = BridgeSettings()
    base = f"http://{settings.host}:{port or settings.port}"
    try:
        data = httpx.get(f"{base}/state", timeout=10).json()
    except httpx.RequestError as e:
        console.print(f"[red]Bridge unreachable[/red] ({e})")
        sys.exit(1)
    console.print_json(json.dumps(data))


if __name__ == "__main__":
    main()
