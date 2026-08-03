"""Turns raw transcribed speech into a decision.

The coordinator LLM handles intent, so this layer stays deliberately thin. Its
only jobs are (a) keeping ambient conversation out of the coordinator's context
and (b) answering a couple of questions locally that don't need a model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum


class Action(str, Enum):
    FORWARD = "forward"   # send to the coordinator's operator inbox
    CONTROL = "control"   # execute directly, bypassing the coordinator LLM
    LOCAL = "local"       # answered by the bridge itself
    DROP = "drop"         # noise / not addressed to us


@dataclass
class Decision:
    action: Action
    text: str          # cleaned payload (for FORWARD) or reply (for LOCAL)
    reason: str = ""
    control_action: str = ""   # for CONTROL: kill | kill_all | spawn
    challenge: str = ""        # for CONTROL: which challenge


# Stop commands are the one case where waiting on the model is unacceptable —
# the operator wants it stopped *now*, and under a single local GPU a coordinator
# turn can be minutes away. These are matched here and executed directly.
_STOP_ALL = re.compile(r"\b(kill|stop|cancel|abort)\b.*\b(everything|all|all of them|the swarms)\b", re.I)
_STOP_ONE = re.compile(
    r"\b(kill|stop|cancel|abort)\b(?:\s+(?:the|that|this))?\s*(?:swarm|solver|agent|run)?s?"
    r"(?:\s+(?:on|for|called|named))?\s+(?P<name>[\w][\w .\-]*?)"
    r"\s*(?:[,.!]|$|\s+(?:it|because|since|its|it's)\b)",
    re.I,
)


# Utterances the bridge answers without bothering the coordinator.
_LOCAL_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(bridge|are you) (there|up|alive|listening)\b", re.I), "status"),
    (re.compile(r"\bbridge status\b", re.I), "status"),
]

# Filler-only transcriptions Soniox/Whisper emit during silence.
_NOISE = re.compile(r"^[\s.,!?\-]*(uh|um+|hmm+|ah|er|mm+|you know|thanks?( for watching)?)?[\s.,!?\-]*$", re.I)


def _strip_wake_word(text: str, wake_word: str) -> str | None:
    """Return the text after the wake word, or None if the wake word is absent.

    Matches on a word boundary so 'agent' does not fire inside 'agents' mid-sentence
    ...but does still fire for a natural 'hey agent, spawn a swarm'.
    """
    if not wake_word:
        return text
    m = re.search(rf"\b{re.escape(wake_word)}\b[\s,:]*", text, re.I)
    if not m:
        return None
    return text[m.end():].strip()


def route(text: str, *, wake_word: str = "", min_chars: int = 4) -> Decision:
    cleaned = (text or "").strip()

    if not cleaned or _NOISE.match(cleaned):
        return Decision(Action.DROP, "", "noise or empty")

    for pattern, kind in _LOCAL_PATTERNS:
        if pattern.search(cleaned):
            return Decision(Action.LOCAL, kind, "local command")

    payload = _strip_wake_word(cleaned, wake_word)
    if payload is None:
        return Decision(Action.DROP, "", f"no wake word {wake_word!r}")

    if len(payload) < min_chars:
        return Decision(Action.DROP, "", f"shorter than {min_chars} chars")

    if _STOP_ALL.search(payload):
        return Decision(Action.CONTROL, payload, "stop-all executed directly",
                        control_action="kill_all")

    m = _STOP_ONE.search(payload)
    if m:
        # Speech-to-text renders "caesar-drift" as "caesar drift"; challenge
        # names are matched loosely downstream, but normalise the obvious case.
        name = m.group("name").strip().rstrip(".!,")
        return Decision(Action.CONTROL, payload, f"stop '{name}' executed directly",
                        control_action="kill", challenge=name)

    return Decision(Action.FORWARD, payload, "forwarded to coordinator")
