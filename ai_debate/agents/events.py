"""Public world events and rule-based observations."""

from __future__ import annotations

from typing import Any


def observation_text(*, speaker_name: str, content: str, max_quote: int = 240) -> str:
    quote = " ".join(str(content or "").split())
    if len(quote) > max_quote:
        quote = quote[: max_quote - 1] + "…"
    name = str(speaker_name or "有人").strip() or "有人"
    return f"{name}说「{quote}」"


def utterance_payload(message: dict[str, Any]) -> dict[str, Any]:
    return {
        "speaker": message.get("sender_name") or "",
        "content": message.get("content") or "",
        "sender_type": message.get("sender_type") or "",
    }
