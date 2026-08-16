from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from ..service import DiscussionService, ValidationError
from .catalog import CASES, CASES_BY_ID

TEST_MODEL_NAME = "doubao-seed-character-260628"


def list_catalog() -> list[dict[str, Any]]:
    return [case.to_summary() for case in CASES]


def _resolve_test_profile(service: DiscussionService) -> dict[str, Any]:
    target = TEST_MODEL_NAME.casefold()
    for profile in service.list_profiles():
        model_name = str(profile.get("model_name") or "").strip().casefold()
        alias = str(profile.get("legacy_alias") or "").strip().casefold()
        if model_name == target or alias == target:
            return profile
    raise ValidationError(
        f"测试场景需要模型 {TEST_MODEL_NAME}。请先在设置中创建该 AI 配置，并填写 API Key。"
    )


def _agent_template_values(
    agent,
    *,
    default_profile_id: str,
    source_case_id: str,
    source_agent_key: str,
) -> dict[str, Any]:
    return {
        "name": agent.name,
        "default_profile_id": default_profile_id,
        "identity": agent.identity,
        "background": agent.background,
        "expertise": agent.expertise,
        "goals": agent.goals,
        "values_text": agent.values_text,
        "limitations": agent.limitations,
        "communication_style": agent.communication_style,
        "traits": dict(agent.traits),
        "avatar": agent.avatar or agent.name[:1],
        "color": agent.color,
        "source_case_id": source_case_id,
        "source_agent_key": source_agent_key,
    }


def _ensure_case_templates(service: DiscussionService, case) -> list[str]:
    templates = service.list_agent_templates()
    by_source = {
        (str(item.get("source_case_id") or ""), str(item.get("source_agent_key") or "")): item
        for item in templates
        if str(item.get("source_case_id") or "").strip()
        and str(item.get("source_agent_key") or "").strip()
    }
    leftover = {
        (item["name"], item.get("identity", "")): item
        for item in templates
        if not str(item.get("source_case_id") or "").strip()
    }
    template_ids: list[str] = []
    default_profile_id = None
    for agent in case.agents:
        found = by_source.get((case.case_id, agent.key))
        if found is None:
            found = leftover.pop((agent.name, agent.identity), None)
        if found is None:
            if default_profile_id is None:
                default_profile_id = _resolve_test_profile(service)["id"]
            found = service.create_agent_template(
                **_agent_template_values(
                    agent,
                    default_profile_id=default_profile_id,
                    source_case_id=case.case_id,
                    source_agent_key=agent.key,
                )
            )
        else:
            found = service.update_agent_template(
                found["id"],
                **_agent_template_values(
                    agent,
                    default_profile_id=found["default_profile_id"],
                    source_case_id=case.case_id,
                    source_agent_key=agent.key,
                ),
            )
        by_source[(case.case_id, agent.key)] = found
        template_ids.append(found["id"])
    return template_ids


async def start_run(service: DiscussionService, case_id: str) -> dict[str, Any]:
    room = None
    async for event in stream_start_run(service, case_id):
        if event.get("type") == "done":
            room = event.get("room")
    if room is None:
        raise ValidationError("创建测试场景失败。")
    return room


async def stream_start_run(
    service: DiscussionService,
    case_id: str,
) -> AsyncIterator[dict[str, Any]]:
    case = CASES_BY_ID.get(case_id)
    if case is None:
        raise ValidationError("未知的测试场景。")
    yield {
        "type": "start",
        "phase": "prepare",
        "current": 0,
        "total": 0,
        "percent": 0,
        "label": "正在准备测试角色…",
    }
    template_ids = _ensure_case_templates(service, case)
    async for event in service.stream_create_social_room(
        name=f"测试 · {case.title}",
        topic=case.topic,
        style=case.style,
        agent_template_ids=template_ids,
        user_mode="participant",
        activity_level=3,
        room_type="test",
        case_id=case.case_id,
    ):
        if event.get("type") == "done" and event.get("room"):
            payload = service.room_payload(event["room"]["id"])
            yield {**event, "room": payload}
            continue
        yield event


def save_run(service: DiscussionService, room_id: str) -> dict[str, Any]:
    room = service.get_room_or_raise(room_id)
    if room.get("room_type") != "test":
        raise ValidationError("只有测试场景可以保存为测试记录。")
    if not service.database.list_messages(room_id, limit=1):
        raise ValidationError("还没有聊天记录，先跑一轮再保存。")
    updated = service.database.mark_room_saved(room_id)
    assert updated is not None
    return service.room_payload(room_id)


def list_runs(service: DiscussionService, *, saved_only: bool = False) -> list[dict[str, Any]]:
    return service.database.list_rooms(
        room_types=("test",),
        saved=True if saved_only else None,
    )
