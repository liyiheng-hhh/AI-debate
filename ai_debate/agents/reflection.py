"""Threshold-triggered reflections written back into the memory stream."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from ..llms import GatewayError, parse_json_object
from .importance import CompleteFn, DEFAULT_IMPORTANCE

REFLECTION_THRESHOLD = 30
MAX_INSIGHTS = 3
MAX_SOURCE_MEMORIES = 12


def pending_observations(records: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    last_reflection = -1
    for index, record in enumerate(records):
        if record.get("kind") == "reflection":
            last_reflection = index
    return [
        record
        for record in records[last_reflection + 1 :]
        if record.get("kind") == "observation"
    ]


def pending_importance(records: Sequence[dict[str, Any]]) -> int:
    total = 0
    for record in pending_observations(records):
        try:
            total += max(1, min(10, int(record.get("importance", DEFAULT_IMPORTANCE))))
        except (TypeError, ValueError):
            total += DEFAULT_IMPORTANCE
    return total


def should_reflect(
    records: Sequence[dict[str, Any]],
    *,
    threshold: int = REFLECTION_THRESHOLD,
) -> bool:
    return pending_importance(records) >= threshold


def this_round_reflections(
    records: Sequence[dict[str, Any]],
    *,
    since: str | None,
) -> list[dict[str, Any]]:
    if not since:
        return []
    return [
        record
        for record in records
        if record.get("kind") == "reflection"
        and str(record.get("created_at") or "") >= since
    ]


async def generate_insights(
    *,
    observations: Sequence[dict[str, Any]],
    participant: dict[str, Any],
    complete: CompleteFn,
) -> list[str]:
    lines = [str(item.get("content") or "").strip() for item in observations if item.get("content")]
    if not lines:
        return []
    snapshot = participant.get("role_snapshot") or {}
    identity = str(snapshot.get("identity") or participant.get("display_name") or "").strip()
    prompt = [
        {
            "role": "system",
            "content": (
                "你在帮助一个社会模拟角色整理记忆。只返回有效 JSON 对象。"
                "根据近期观察，写出 1 到 3 条高层次想法，每条一句话，"
                "是这个角色自己可能形成的判断、关系印象或未说出口的结论，"
                "不要复述原话，不要编造观察里没有依据的事实。"
                "返回字段：insights（字符串数组）。"
            ),
        },
        {
            "role": "user",
            "content": (
                f"角色：{participant.get('display_name') or ''}\n"
                f"身份：{identity or '（未写）'}\n"
                "近期观察：\n- " + "\n- ".join(lines[-MAX_SOURCE_MEMORIES:])
            ),
        },
    ]
    try:
        raw = await complete(
            display_name="本地记忆反思",
            messages=prompt,
            temperature=0.3,
            max_output_tokens=220,
            json_output=True,
        )
        parsed = parse_json_object(raw)
        items = parsed.get("insights")
        if not isinstance(items, list):
            return []
        insights: list[str] = []
        for item in items:
            text = str(item).strip()
            if text:
                insights.append(text[:240])
            if len(insights) >= MAX_INSIGHTS:
                break
        return insights
    except (GatewayError, json.JSONDecodeError, TypeError, ValueError):
        return []
