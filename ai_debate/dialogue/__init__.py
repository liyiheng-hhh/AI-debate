from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from ..llms import ModelGateway, StreamEvent
from .prompts import build_model_messages


async def generate(
    *,
    gateway: ModelGateway,
    room: dict[str, Any],
    participant: dict[str, Any],
    memories: dict[str, Any],
    source_message: dict[str, Any] | None,
    moderator_direction: dict[str, Any] | None,
    conversation_mode: str,
    temporary_style: str,
) -> AsyncIterator[StreamEvent]:
    prompt = build_model_messages(
        room=room,
        participant=participant,
        messages=memories.get("recent") or [],
        source_message=source_message,
        context_summary=str(memories.get("summary") or ""),
        moderator_direction=moderator_direction,
        conversation_mode=conversation_mode,
        temporary_style=temporary_style,
        situation=str(memories.get("situation") or ""),
        attention=memories.get("attention") or (),
        decision_memories=memories.get("decision_memories") or (),
        this_round_reflections=memories.get("this_round_reflections") or (),
    )
    async for event in gateway.stream(participant, prompt):
        yield event
