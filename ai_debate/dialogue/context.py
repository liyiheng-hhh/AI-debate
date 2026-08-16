from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..config import AppConfig
from ..database import Database
from ..llms import ModelGateway
from .prompts import build_summary_messages


def summary_cut_count(messages: Sequence[dict[str, Any]], config: AppConfig) -> int:
    if len(messages) <= 4:
        return 0
    character_count = sum(len(str(message.get("content", ""))) for message in messages)
    over_message_limit = len(messages) > config.context_summary_trigger_messages
    over_character_limit = character_count > config.context_summary_trigger_chars
    if not over_message_limit and not over_character_limit:
        return 0
    cut_count = max(0, len(messages) - config.context_recent_messages)
    if over_character_limit:
        cut_count = max(cut_count, len(messages) // 2)
    return min(cut_count, len(messages) - 4)


async def prepare(
    *,
    database: Database,
    gateway: ModelGateway,
    config: AppConfig,
    room: dict[str, Any],
    participant: dict[str, Any],
) -> tuple[str, list[dict[str, Any]], bool]:
    summary = database.get_context_summary(room["id"])
    covered_message_id = summary.get("covered_through_message_id") if summary else None
    messages = database.list_messages_after(room["id"], covered_message_id)
    cut_count = summary_cut_count(messages, config)
    summary_updated = False

    if cut_count:
        messages_to_compress = messages[:cut_count]
        summary_prompt = build_summary_messages(
            room=room,
            previous_summary=summary.get("content", "") if summary else "",
            messages=messages_to_compress,
        )
        chunks: list[str] = []
        usage: dict[str, int | None] = {}
        try:
            async for event in gateway.stream(
                participant,
                summary_prompt,
                max_output_tokens=config.context_summary_max_tokens,
            ):
                if event.text:
                    chunks.append(event.text)
                if event.usage:
                    usage.update(event.usage)
            content = "".join(chunks).strip()
            if content:
                summary = database.upsert_context_summary(
                    room_id=room["id"],
                    content=content,
                    covered_through_message_id=messages_to_compress[-1]["id"],
                    source_message_count=len(messages_to_compress),
                    usage=usage,
                )
                messages = messages[cut_count:]
                summary_updated = True
        except Exception:
            # 摘要是成本优化层；失败时仍保留正常讨论能力。
            pass

    if len(messages) > config.max_context_messages:
        messages = messages[-config.max_context_messages :]
    return (summary.get("content", "") if summary else "", messages, summary_updated)
