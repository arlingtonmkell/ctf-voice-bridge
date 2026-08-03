"""An OpenAI-compatible proxy that gives any Ollama model tool calling.

Ollama advertises per-model `capabilities`. Models whose chat template has no
tool-calling wiring (glm4's `chatglm` template, for one) simply ignore the
`tools` field and answer in prose — which silently breaks any agent loop built
on native tool calls, because the agent waits forever for a call that never comes.

This shim sits between the agent and Ollama:

    ctf-agent  ->  /v1/chat/completions (this shim)  ->  Ollama

* Model *does* support tools natively  -> pass straight through.
* Model *doesn't*                      -> render the tool contract into the
  prompt, demand a JSON object back, and translate the reply into a real
  OpenAI `tool_calls` response.

Prior turns matter as much as the request: a conversation already containing
assistant `tool_calls` and `role: "tool"` results is meaningless to a model that
has never seen that format, so history is flattened into plain narration first.

The point is that the model stays swappable. Nothing here is glm4-specific.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

# Models advertising any of these Ollama capabilities can be trusted with the
# native `tools` field.
_NATIVE_TOOL_CAPS = {"tools", "function_calling"}

# Upper bound on the prompted path's reply. One JSON object needs very little;
# anything approaching this is the model rambling, and on a local model every
# extra token is wall-clock time the whole swarm waits on.
_PROMPTED_MAX_TOKENS = 800

# How many recent messages to keep, on top of the system prompt.
#
# An agent loop grows its transcript without bound. A frontier model absorbs
# that; a local 9B does not — once the window fills it starts emitting truncated
# garbage while still looking syntactically valid. The failure seen here was
# submit_flag called with {"flag": "c"} on repeat, thirty times, while the
# correct flag sat in the model's own findings. Trimming is the fix that does
# not require more VRAM.
_KEEP_RECENT_MESSAGES = 14

# Message count alone is not enough: a single `bash` result can be tens of
# kilobytes, and 14 of those still overflow. Observed 25.3k tokens sent against a
# 16k window, at which point Ollama silently drops the front of the prompt —
# including the tool contract — and the model starts improvising.
#
# Budget in characters, roughly 4 per token, leaving headroom for the system
# prompt, the tool schemas and the reply.
_MAX_HISTORY_CHARS = 24_000
_MAX_MESSAGE_CHARS = 4_000

class _UpstreamError(Exception):
    """Non-200 from Ollama, carried out to the caller unchanged."""

    def __init__(self, status: int, payload: Any) -> None:
        super().__init__(f"upstream returned {status}")
        self.status = status
        self.payload = payload


# --------------------------------------------------------------------------
# Prompt construction
# --------------------------------------------------------------------------

def _render_tool(tool: dict[str, Any]) -> str:
    """One compact line per tool. Verbose schemas eat a small model's context."""
    fn = tool.get("function", tool)
    name = fn.get("name", "?")
    desc = (fn.get("description") or "").strip().split("\n")[0][:160]
    params = fn.get("parameters") or {}
    props = params.get("properties") or {}
    required = set(params.get("required") or [])
    args = ", ".join(
        f"{k}:{(v or {}).get('type', 'any')}{'' if k in required else '?'}"
        for k, v in props.items()
    )
    return f"- {name}({args}) — {desc}"


def _tool_contract(tools: list[dict[str, Any]], force: bool) -> str:
    lines = [
        "You have access to these tools:",
        "",
        *[_render_tool(t) for t in tools],
        "",
        "Reply with a single JSON object and NOTHING else. No prose, no markdown fences.",
        "",
        'To call a tool:  {"tool_calls": [{"name": "<tool>", "arguments": {<args>}}]}',
    ]
    if force:
        lines += [
            "",
            "You MUST call a tool. Do not explain what you would do — do it.",
            "Do not write code that describes the action; emit the tool call.",
        ]
    else:
        lines += ['To answer directly:  {"content": "<your answer>"}']
    return "\n".join(lines)


def _clamp(text: str, limit: int = _MAX_MESSAGE_CHARS) -> str:
    """Cut an over-long single message from the middle, keeping both ends.

    Tool output usually carries its meaning at the start (what ran) and the end
    (the result); the middle of a hexdump or a directory listing is filler.
    """
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n...[{len(text) - limit} chars omitted]...\n{text[-half:]}"


def _trim_history(
    messages: list[dict[str, Any]],
    keep: int = _KEEP_RECENT_MESSAGES,
    budget: int = _MAX_HISTORY_CHARS,
) -> list[dict[str, Any]]:
    """Keep the system prompt and as much recent history as fits.

    Two limits, because either alone is insufficient: a count cap still lets a
    handful of huge tool results overflow the window, and a size cap alone can
    keep an unhelpfully long tail of one-line messages.

    The elided middle is replaced by a short note so the model knows work
    happened rather than assuming it is starting fresh — otherwise it re-runs
    steps it has already done.
    """
    head: list[dict[str, Any]] = []
    rest = messages
    if messages and messages[0].get("role") == "system":
        head, rest = [messages[0]], messages[1:]

    # Clamp individual monsters first so one result cannot eat the whole budget.
    rest = [
        {**m, "content": _clamp(str(m.get("content") or ""))} if m.get("content") else m
        for m in rest
    ]

    kept: list[dict[str, Any]] = []
    used = 0
    for msg in reversed(rest[-keep:]):
        size = len(str(msg.get("content") or "")) + 32  # rough per-message overhead
        if kept and used + size > budget:
            break
        kept.append(msg)
        used += size
    kept.reverse()

    dropped = len(rest) - len(kept)
    if dropped <= 0:
        return head + kept

    note = {
        "role": "user",
        "content": f"[{dropped} earlier steps omitted to save context. "
                   "Do not repeat work you have already done; continue from the steps below.]",
    }
    return head + [note] + kept


def _flatten_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Turn OpenAI tool-call plumbing into text a tool-naive model can follow."""
    out: list[dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role")

        if role == "tool":
            name = msg.get("name") or "tool"
            content = msg.get("content") or ""
            out.append({"role": "user", "content": f"Result of {name}:\n{content}"})
            continue

        if role == "assistant" and msg.get("tool_calls"):
            described = []
            for call in msg["tool_calls"]:
                fn = call.get("function", {})
                described.append(f"{fn.get('name')}({fn.get('arguments')})")
            text = (msg.get("content") or "").strip()
            narration = "I called: " + "; ".join(described)
            out.append({"role": "assistant", "content": f"{text}\n{narration}".strip()})
            continue

        out.append({k: v for k, v in msg.items() if k in ("role", "content")})
    return out


# --------------------------------------------------------------------------
# Response parsing
# --------------------------------------------------------------------------

def _iter_json_objects(text: str):
    """Yield every top-level JSON object in `text`, in order.

    Small models routinely emit more than one object back to back, e.g.
        {"tool_calls": [...]}
        {"content": "..."}
    and just as often wrap them in prose or fences. A greedy regex spans both
    objects and parses as neither, so scan with a real decoder instead.
    """
    decoder = json.JSONDecoder()
    i = 0
    while True:
        start = text.find("{", i)
        if start == -1:
            return
        try:
            obj, end = decoder.raw_decode(text, start)
        except ValueError:
            i = start + 1
            continue
        if isinstance(obj, dict):
            yield obj
        i = max(end, start + 1)


def _extract_json(text: str) -> dict[str, Any] | None:
    """Pick the most useful JSON object out of a model reply.

    A tool call always wins over a direct answer: when the model emits both, the
    prose half tends to be an invented result for a command it never ran.
    """
    if not text:
        return None
    objects = list(_iter_json_objects(text))
    if not objects:
        return None
    for obj in objects:
        if obj.get("tool_calls") or ("name" in obj and "arguments" in obj):
            return obj
    return objects[0]


def _to_tool_calls(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalise the several shapes small models emit into OpenAI tool_calls."""
    raw = parsed.get("tool_calls")
    # Tolerate a bare single call: {"name": ..., "arguments": {...}}
    if raw is None and "name" in parsed:
        raw = [parsed]
    if not isinstance(raw, list):
        return []

    calls: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        fn = item.get("function") if isinstance(item.get("function"), dict) else item
        name = fn.get("name")
        if not name:
            continue
        # Arguments must reach the caller as a JSON *string* that parses cleanly —
        # pydantic-ai validates it against the tool schema and a malformed blob
        # burns a retry. Models emit dicts, JSON strings, and near-JSON strings
        # interchangeably, so normalise through a dict every time.
        args = fn.get("arguments", fn.get("parameters", {}))
        if isinstance(args, str):
            decoded = _extract_json(args)
            if decoded is None:
                try:
                    decoded = json.loads(args)
                except ValueError:
                    # Unsalvageable: pass it as a single positional-ish value
                    # rather than dropping what the model meant to say.
                    decoded = {"input": args}
            args = decoded if isinstance(decoded, dict) else {"input": decoded}
        args = json.dumps(args or {})
        calls.append({
            "id": f"call_{uuid.uuid4().hex[:20]}",
            "type": "function",
            "function": {"name": name, "arguments": args},
        })
    return calls


def _completion(model: str, *, content: str | None, tool_calls: list | None, usage: dict) -> dict:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
        message["content"] = None
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:20]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "message": message,
            "finish_reason": "tool_calls" if tool_calls else "stop",
        }],
        "usage": usage or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


# --------------------------------------------------------------------------
# App
# --------------------------------------------------------------------------

def create_shim(
    ollama_base: str = "http://127.0.0.1:11434",
    timeout: float = 900.0,
    trust_native: bool = False,
) -> FastAPI:
    app = FastAPI(title="Ollama tool-calling shim", version="0.1.0")
    client = httpx.AsyncClient(timeout=timeout)
    caps_cache: dict[str, set[str]] = {}
    # Models proven, at runtime, not to honour native tool calls.
    prompted_only: set[str] = set()

    async def native_tool_support(model: str) -> bool:
        if model not in caps_cache:
            try:
                r = await client.post(f"{ollama_base}/api/show", json={"model": model})
                caps_cache[model] = set(r.json().get("capabilities") or []) if r.status_code == 200 else set()
            except httpx.RequestError:
                return False
        return bool(caps_cache[model] & _NATIVE_TOOL_CAPS)

    @app.get("/health")
    async def health() -> dict:
        try:
            r = await client.get(f"{ollama_base}/api/tags", timeout=10)
            models = [m["name"] for m in r.json().get("models", [])]
        except httpx.RequestError as e:
            return {"ok": False, "error": str(e), "upstream": ollama_base}
        return {
            "ok": True,
            "upstream": ollama_base,
            "models": models,
            "capabilities": {k: sorted(v) for k, v in caps_cache.items()},
            "prompted_fallback": sorted(prompted_only),
        }

    @app.get("/v1/models")
    async def list_models() -> dict:
        r = await client.get(f"{ollama_base}/api/tags", timeout=10)
        return {
            "object": "list",
            "data": [{"id": m["name"], "object": "model", "owned_by": "ollama"}
                     for m in r.json().get("models", [])],
        }

    @app.post("/v1/chat/completions")
    async def chat_completions(body: dict[str, Any]) -> Any:
        model = body.get("model", "")
        tools = body.get("tools") or []

        # No tools at all: straight proxy.
        if not tools:
            r = await client.post(f"{ollama_base}/v1/chat/completions", json=body)
            return JSONResponse(status_code=r.status_code, content=r.json())

        tool_choice = body.get("tool_choice")
        force = tool_choice == "required" or isinstance(tool_choice, dict)

        # Ollama's advertised `capabilities` are not reliable — glm4-ctf reports
        # "tools" via /api/show and still never emits one. Sniffing the flag and
        # branching on it just produces two code paths where the bad one fails
        # silently, so the prompted path is the default for everything. It also
        # happens to be several times faster here, because JSON-mode replies are
        # short where prose replies ramble.
        #
        # --trust-native opts a known-good model back onto the native path.
        if trust_native and model not in prompted_only and await native_tool_support(model):
            r = await client.post(f"{ollama_base}/v1/chat/completions", json=body)
            if r.status_code != 200:
                return JSONResponse(status_code=r.status_code, content=r.json())
            data = r.json()
            msg = (data.get("choices") or [{}])[0].get("message", {})
            if msg.get("tool_calls"):
                return JSONResponse(status_code=200, content=data)
            # Claimed support, produced nothing. Demote permanently — re-probing
            # costs minutes per call.
            prompted_only.add(model)
            logger.warning(
                "shim: %s advertises native tools but returned none — "
                "using prompted tool calling from now on", model
            )

        messages = _trim_history(_flatten_history(body.get("messages") or []))
        contract = _tool_contract(tools, force)
        # Append to the existing system prompt rather than adding a second one;
        # some templates only honour the first system message.
        if messages and messages[0].get("role") == "system":
            messages[0] = {"role": "system",
                           "content": f"{messages[0].get('content','')}\n\n{contract}"}
        else:
            messages.insert(0, {"role": "system", "content": contract})

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "response_format": {"type": "json_object"},
        }
        for k in ("temperature", "top_p", "seed"):
            if k in body:
                payload[k] = body[k]

        # Ollama's OpenAI endpoint honours `max_tokens` only — it ignores the
        # newer `max_completion_tokens` that clients like pydantic-ai send. Left
        # untranslated, generation runs unbounded toward num_ctx, and a single
        # call can sit there for many minutes on a local 9B.
        #
        # The reply here is one JSON object, so it is capped tightly regardless
        # of what the caller asked for: a tool call that needs 1500 tokens is a
        # runaway, not a long answer.
        requested = body.get("max_tokens") or body.get("max_completion_tokens") or _PROMPTED_MAX_TOKENS
        payload["max_tokens"] = min(int(requested), _PROMPTED_MAX_TOKENS)

        async def ask(msgs: list[dict[str, Any]]) -> tuple[str, dict]:
            attempt = dict(payload, messages=msgs)
            resp = await client.post(f"{ollama_base}/v1/chat/completions", json=attempt)
            if resp.status_code != 200:
                raise _UpstreamError(resp.status_code, resp.json())
            body_ = resp.json()
            return (
                (body_.get("choices") or [{}])[0].get("message", {}).get("content") or "",
                body_.get("usage") or {},
            )

        try:
            raw, usage = await ask(messages)
            parsed = _extract_json(raw)
            calls = _to_tool_calls(parsed) if parsed else []

            # A mandatory call answered with prose will fail schema validation
            # downstream and burn one of the caller's retries. Cheaper to correct
            # it here, where we can name the tools we actually want.
            if force and not calls:
                names = ", ".join(t.get("function", t).get("name", "?") for t in tools)
                retry_msgs = messages + [
                    {"role": "assistant", "content": raw[:500]},
                    {"role": "user", "content": (
                        "That was not a tool call. Reply with ONLY this JSON object, nothing else:\n"
                        '{"tool_calls": [{"name": "<one of: ' + names + '>", "arguments": {...}}]}'
                    )},
                ]
                logger.info("shim: %s gave prose where a call was required — retrying", model)
                raw, usage = await ask(retry_msgs)
                parsed = _extract_json(raw)
                calls = _to_tool_calls(parsed) if parsed else []
        except _UpstreamError as e:
            return JSONResponse(status_code=e.status, content=e.payload)
        except httpx.RequestError as e:
            return JSONResponse(status_code=502, content={"error": {"message": f"ollama unreachable: {e}"}})

        if calls:
            logger.info("shim: %s -> %s", model, ", ".join(c["function"]["name"] for c in calls))
            return _completion(model, content=None, tool_calls=calls, usage=usage)

        if parsed is None:
            logger.warning("shim: no JSON in reply (%d chars); passing through as content", len(raw))
            return _completion(model, content=raw, tool_calls=None, usage=usage)

        content = parsed.get("content")
        if content is None:
            content = raw
        logger.info("shim: %s -> direct answer (%d chars)", model, len(str(content)))
        return _completion(model, content=str(content), tool_calls=None, usage=usage)

    return app
