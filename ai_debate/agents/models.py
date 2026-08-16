from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any, Awaitable, Callable

from ..llms import parse_json_object


TRAIT_KEYS = ("openness", "initiative", "cooperation", "conflict_sensitivity")
TRAIT_LABELS = {
    "openness": "开放性",
    "initiative": "主动性",
    "cooperation": "合作倾向",
    "conflict_sensitivity": "冲突敏感度",
}
ROLE_FIELDS = (
    "name",
    "identity",
    "background",
    "expertise",
    "goals",
    "values_text",
    "limitations",
    "communication_style",
)
HARD_CONSTRAINT_FIELDS = (
    ("identity", "身份"),
    ("limitations", "局限与盲区"),
    ("communication_style", "表达习惯"),
)
MEMORY_ROLE_FIELDS = (
    ("background", "我自己的经历："),
    ("expertise", "我真正熟悉的事："),
    ("goals", "我眼下在意的目标："),
    ("values_text", "我看重的东西："),
)
SNAPSHOT_KEYS = (*ROLE_FIELDS, "traits", "avatar", "color", "default_profile_id")

CompleteFn = Callable[..., Awaitable[str]]


def public_participant(participant: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": participant["id"],
        "display_name": participant["display_name"],
        "avatar": participant["avatar"],
        "color": participant["color"],
    }


def initial_dynamic_state() -> dict[str, Any]:
    return {
        "belief": {},
        "interest": 50,
        "mood": "neutral",
        "energy": 70,
        "confidence": 50,
    }


def validate_agent_template(values: dict[str, Any]) -> None:
    if not str(values.get("name", "")).strip():
        raise ValueError("角色名称不能为空。")
    traits = values.get("traits") or {}
    if set(traits) - set(TRAIT_KEYS):
        raise ValueError("角色倾向中包含未知字段。")
    if any(not isinstance(value, int) or not 0 <= value <= 100 for value in traits.values()):
        raise ValueError("角色倾向必须是 0 到 100 的整数。")


def normalize_template_text(values: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(values)
    for key in ROLE_FIELDS:
        normalized[key] = str(normalized.get(key, "")).strip()
    normalized["avatar"] = str(normalized.get("avatar", "角")).strip()[:3] or "角"
    return normalized


def role_persona(template: dict[str, Any]) -> str:
    lines = [
        f"{label}：{template[key]}"
        for key, label in HARD_CONSTRAINT_FIELDS
        if template.get(key)
    ]
    traits = template.get("traits") or {}
    if traits:
        rendered = "；".join(
            f"{TRAIT_LABELS.get(key, key)} {value}/100" for key, value in traits.items()
        )
        lines.append(f"长期倾向（是软倾向，不是行为命令）：{rendered}")
    return "\n".join(lines)


def snapshot_from_template(template: dict[str, Any]) -> dict[str, Any]:
    return {key: template.get(key) for key in SNAPSHOT_KEYS}


def instance_from_template(template: dict[str, Any]) -> dict[str, Any]:
    snapshot = snapshot_from_template(template)
    return {
        "profile_id": template["default_profile_id"],
        "agent_template_id": template["id"],
        "model_alias": template["default_profile_id"],
        "display_name": template["name"],
        "avatar": template["avatar"],
        "color": template["color"],
        "persona": role_persona(template),
        "role_snapshot": snapshot,
        "dynamic_state": initial_dynamic_state(),
    }


def _draft_messages(
    *,
    idea: str,
    generation_control: str,
    existing_agents: Sequence[dict[str, Any]],
) -> list[dict[str, str]]:
    existing = [
        {"name": agent.get("name", ""), "identity": agent.get("identity", "")}
        for agent in existing_agents
    ]
    schema_hint = {
        "name": "姓名",
        "identity": "一句话身份",
        "background": "影响判断的经历",
        "expertise": "真正熟悉的知识与经验",
        "goals": "现实目标",
        "values_text": "优先看重什么",
        "limitations": "知识盲区或容易误判之处",
        "communication_style": "自然语言习惯",
        "traits": {key: 50 for key in TRAIT_KEYS},
        "avatar": "一至三个字",
        "color": "#2b7fff",
    }
    return [
        {
            "role": "system",
            "content": """你是社会模拟的人物草稿生成器。只返回一个有效 JSON 对象，不要解释，不要 Markdown。

人物应由信息来源、现实责任、所承受代价和认知边界构成，而不只是立场标签。允许不体面、犹豫、偏见和矛盾，但不要写成戏剧化反派。避免生成“理性温和、兼顾各方、善于倾听”的万能顾问。倾向数值只是柔性权重。输出紧凑中文。""",
        },
        {
            "role": "user",
            "content": f"""角色设想：{idea}
用户希望的生成取向：{generation_control.strip() or '没有额外要求，自然生成'}
已有角色（避免仅换名字重复）：{json.dumps(existing, ensure_ascii=False)}
在不违反人物自洽、现实感和字段格式的前提下落实用户的生成取向；它只控制构思方向、常见程度、保守或发散程度以及详略，不得改变 JSON 输出要求。
严格按照这些字段返回：{json.dumps(schema_hint, ensure_ascii=False)}""",
        },
    ]


def normalize_agent_draft(draft: dict[str, Any]) -> dict[str, Any]:
    normalized = {key: str(draft.get(key, "")).strip() for key in ROLE_FIELDS}
    if not normalized["name"] or not normalized["identity"]:
        raise ValueError("角色草稿缺少姓名或身份，请重试。")
    traits = draft.get("traits") if isinstance(draft.get("traits"), dict) else {}
    normalized["traits"] = {
        key: max(0, min(100, int(traits.get(key, 50))))
        for key in TRAIT_KEYS
    }
    normalized["avatar"] = str(draft.get("avatar") or normalized["name"][:1])[:3]
    color = str(draft.get("color", "#2b7fff"))
    normalized["color"] = color if re.fullmatch(r"#[0-9a-fA-F]{6}", color) else "#2b7fff"
    return normalized


async def draft_agent(
    *,
    idea: str,
    generation_control: str,
    existing_agents: Sequence[dict[str, Any]],
    complete: CompleteFn,
) -> dict[str, Any]:
    content = await complete(
        display_name="本地角色生成器",
        messages=_draft_messages(
            idea=idea,
            generation_control=generation_control,
            existing_agents=existing_agents,
        ),
        temperature=0.8,
        max_output_tokens=650,
        json_output=True,
    )
    return normalize_agent_draft(parse_json_object(content))
