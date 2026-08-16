"""Poignancy scoring for memory records via the local Qwen helper."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, Awaitable, Callable

from ..llms import GatewayError, parse_json_object

DEFAULT_IMPORTANCE = 3
CompleteFn = Callable[..., Awaitable[str]]


async def score_importance(*, content: str, complete: CompleteFn) -> int:
    prompt = [
        {
            "role": "system",
            "content": (
                "你在为一条记忆的重要性打分。只返回有效 JSON 对象。"
                "分数是 1 到 10 的整数：1 是转眼就忘的日常琐事，"
                "10 是承诺、冲突、秘密或会长期影响关系的事。"
                "不要解释。返回字段：importance。"
            ),
        },
        {
            "role": "user",
            "content": f"记忆：{content.strip()}",
        },
    ]
    try:
        raw = await complete(
            display_name="本地记忆重要性",
            messages=prompt,
            temperature=0.1,
            max_output_tokens=40,
            json_output=True,
        )
        parsed = parse_json_object(raw)
        value = int(parsed.get("importance"))
        if 1 <= value <= 10:
            return value
    except (GatewayError, json.JSONDecodeError, TypeError, ValueError, KeyError):
        pass
    return DEFAULT_IMPORTANCE


async def score_payloads(
    payloads: Sequence[dict[str, Any]],
    *,
    complete: CompleteFn,
) -> list[dict[str, Any]]:
    scored: list[dict[str, Any]] = []
    for payload in payloads:
        item = dict(payload)
        item["importance"] = await score_importance(
            content=str(item.get("content") or ""),
            complete=complete,
        )
        scored.append(item)
    return scored
