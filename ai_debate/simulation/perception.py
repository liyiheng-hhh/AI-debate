from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..llms import GatewayError, parse_json_object


CompleteFn = Callable[..., Awaitable[str]]


@dataclass(slots=True)
class SceneSituation:
    situation: str = ""
    attention: list[str] = field(default_factory=list)
    tension: float | None = None
    speaker_scores: dict[str, float] = field(default_factory=dict)
    reason: str = ""
    source: str = "rules_fallback"
    latest_user_id: str | None = None
    ai_count: int = 0


def _from_cache(cached: dict[str, Any], *, source: str) -> SceneSituation:
    return SceneSituation(
        situation=str(cached.get("situation", "")),
        attention=list(cached.get("attention") or []),
        tension=cached.get("tension"),
        speaker_scores=dict(cached.get("speaker_scores") or {}),
        reason=str(cached.get("reason", "")),
        source=source,
        latest_user_id=cached.get("latest_user_id"),
        ai_count=int(cached.get("ai_count") or 0),
    )


class Perception:
    def __init__(self) -> None:
        self._cache: dict[str, dict[str, Any]] = {}

    def cached(self, room_id: str) -> SceneSituation | None:
        cached = self._cache.get(room_id)
        if cached is None:
            return None
        return _from_cache(cached, source="cached_hybrid")

    async def observe(
        self,
        *,
        room: dict[str, Any],
        participants: Sequence[dict[str, Any]],
        messages: Sequence[dict[str, Any]],
        complete: CompleteFn,
    ) -> SceneSituation:
        room_id = room["id"]
        recent_ids = [
            message.get("sender_id")
            for message in messages
            if message.get("sender_type") == "ai"
        ]
        ai_count = len(recent_ids)
        latest_user_id = next(
            (
                message["id"]
                for message in reversed(messages)
                if message.get("sender_type") == "moderator"
            ),
            None,
        )
        cached = self._cache.get(room_id)
        should_analyze = (
            cached is None
            or cached.get("latest_user_id") != latest_user_id
            or ai_count - int(cached.get("ai_count", 0)) >= 3
        )
        source = "cached_hybrid"
        if should_analyze:
            role_context = []
            for item in participants:
                snapshot = item.get("role_snapshot") or {}
                role_context.append({
                    "id": item["id"],
                    "name": item["display_name"],
                    "identity": snapshot.get("identity", ""),
                    "goals": snapshot.get("goals", ""),
                    "limitations": snapshot.get("limitations", ""),
                    "traits": snapshot.get("traits", {}),
                    "state": item.get("dynamic_state") or {},
                })
            public_transcript = [
                {
                    "speaker": item["sender_name"],
                    "type": item["sender_type"],
                    "content": item["content"],
                }
                for item in messages[-10:]
            ]
            prompt = [
                {
                    "role": "system",
                    "content": """你是现实社会模拟的高层情景观察器，不是主持人、编剧或角色。只返回有效 JSON 对象。

判断当前面对面交谈的群体注意力、紧张程度，以及各角色此刻自然开口的相对倾向。考虑专业相关性、现实利益、是否受到质疑、兴趣和关系线索；允许沉默。不要决定角色说什么，不安排攻击、剧情或结局，不因“应该公平”而把分数强行拉平。

返回字段：situation（一句当前态势）、attention（最多3个短语数组）、tension（0到1）、speaker_scores（以给定角色id为键、0到1为值）、reason（一句判断依据）。不要返回其他字段。""",
                },
                {
                    "role": "user",
                    "content": (
                        f"现实场景：{room.get('topic', '')}\n"
                        f"现场气氛：{room.get('style', '')}\n"
                        f"角色：{json.dumps(role_context, ensure_ascii=False, separators=(',', ':'))}\n"
                        f"近期现场发言：{json.dumps(public_transcript, ensure_ascii=False, separators=(',', ':'))}"
                    ),
                },
            ]
            try:
                content = await complete(
                    display_name="本地混合 Director",
                    messages=prompt,
                    temperature=0.25,
                    max_output_tokens=420,
                    json_output=True,
                )
                raw = parse_json_object(content)
                raw_scores = raw.get("speaker_scores") if isinstance(raw.get("speaker_scores"), dict) else {}
                valid_ids = {item["id"] for item in participants}
                speaker_scores = {
                    key: max(0.0, min(1.0, float(value)))
                    for key, value in raw_scores.items()
                    if key in valid_ids and isinstance(value, (int, float))
                }
                if not speaker_scores:
                    raise ValueError("missing speaker scores")
                analysis = {
                    "situation": str(raw.get("situation", "")).strip()[:240],
                    "attention": [
                        str(item).strip()[:80] for item in raw.get("attention", [])[:3]
                    ] if isinstance(raw.get("attention"), list) else [],
                    "tension": max(0.0, min(1.0, float(raw.get("tension", 0.5)))),
                    "speaker_scores": speaker_scores,
                    "reason": str(raw.get("reason", "")).strip()[:240],
                    "latest_user_id": latest_user_id,
                    "ai_count": ai_count,
                }
                self._cache[room_id] = analysis
                cached = analysis
                source = "hybrid"
            except (GatewayError, json.JSONDecodeError, TypeError, ValueError):
                source = "rules_fallback"
                if cached is None:
                    cached = {}
        return _from_cache(cached or {}, source=source)
