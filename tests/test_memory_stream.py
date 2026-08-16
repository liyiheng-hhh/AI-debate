from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

from ai_debate.agents.events import observation_text
from ai_debate.agents.importance import DEFAULT_IMPORTANCE
from ai_debate.agents.memory import CORE_KINDS, rank_memories, retrieve
from ai_debate.agents.models import role_persona
from ai_debate.agents.reflection import (
    pending_importance,
    pending_observations,
    should_reflect,
)
from ai_debate.database import Database
from ai_debate.dialogue.prompts import build_model_messages
from ai_debate.llms import GatewayError
from ai_debate.service import DiscussionService


def _make_social_room(database: Database, app_config, *, names: tuple[str, ...] = ("林岚", "周衡")):
    database.bootstrap_profiles(app_config)
    profile = database.list_profiles()[0]
    participants = []
    for name in names:
        template = database.create_agent_template(
            name=name,
            default_profile_id=profile["id"],
            identity="社区代表",
            background="参与过协商",
            expertise="居民沟通",
            goals="减少被迫搬迁",
            values_text="程序公平",
            limitations="不熟悉开发财务",
            communication_style="直接但不抢话",
            traits={
                "openness": 55,
                "initiative": 60,
                "cooperation": 50,
                "conflict_sensitivity": 65,
            },
            avatar=name[:1],
            color="#336699",
        )
        participants.append({
            "profile_id": profile["id"],
            "agent_template_id": template["id"],
            "display_name": template["name"],
            "avatar": template["avatar"],
            "color": template["color"],
            "persona": "角色快照提示词",
            "role_snapshot": {"name": template["name"], "identity": template["identity"]},
            "dynamic_state": {"energy": 70},
        })
    return database.create_room(
        name="社区会议",
        topic="旧区更新",
        style="自然交流",
        disagreement_level=2,
        conversation_mode="uncentered",
        room_type="social",
        participants=participants,
    )


def test_observation_text_is_rule_based():
    assert observation_text(speaker_name="陈朗", content="热水又没了。") == "陈朗说「热水又没了。」"


def test_rank_memories_prefers_related_then_importance():
    now = datetime(2026, 8, 15, 12, tzinfo=UTC)
    records = [
        {
            "id": "high",
            "content": "林岚说「费用还没谈。」",
            "importance": 9,
            "created_at": now.isoformat(),
            "last_accessed_at": now.isoformat(),
            "source_participant_ids": ["p-lin"],
        },
        {
            "id": "related",
            "content": "周衡说「我住一楼。」",
            "importance": 3,
            "created_at": now.isoformat(),
            "last_accessed_at": now.isoformat(),
            "source_participant_ids": ["p-zhou"],
        },
        {
            "id": "old",
            "content": "林岚说「昨天已经谈过。」",
            "importance": 9,
            "created_at": (now - timedelta(hours=20)).isoformat(),
            "last_accessed_at": (now - timedelta(hours=20)).isoformat(),
            "source_participant_ids": ["p-lin"],
        },
    ]
    related = rank_memories(records, latest_actor_id="p-zhou", now=now, k=1)
    assert related[0]["id"] == "related"
    ranked = rank_memories(records, latest_actor_id=None, now=now, k=2)
    assert [item["id"] for item in ranked] == ["high", "old"]


def test_role_persona_keeps_only_hard_constraints():
    persona = role_persona({
        "identity": "社区代表",
        "background": "十年前参与过一次失败的协商",
        "expertise": "居民沟通",
        "goals": "减少被迫搬迁",
        "values_text": "程序公平",
        "limitations": "不熟悉开发财务",
        "communication_style": "直接但不抢话",
        "traits": {"openness": 55, "initiative": 60, "cooperation": 50, "conflict_sensitivity": 65},
    })
    assert "身份：社区代表" in persona
    assert "局限与盲区：不熟悉开发财务" in persona
    assert "表达习惯：直接但不抢话" in persona
    assert "长期倾向" in persona
    assert "十年前参与过一次失败的协商" not in persona
    assert "居民沟通" not in persona
    assert "减少被迫搬迁" not in persona
    assert "程序公平" not in persona


def test_social_room_seeds_scene_and_self_memories(app_config):
    database = Database(app_config.database_path)
    database.initialize()
    gateway = _ImportanceGateway(7)
    service = DiscussionService(app_config, database, gateway)
    database.bootstrap_profiles(app_config)
    profile = database.list_profiles()[0]
    template = database.create_agent_template(
        name="林岚",
        default_profile_id=profile["id"],
        identity="社区代表",
        background="参与过协商",
        expertise="居民沟通",
        goals="减少被迫搬迁",
        values_text="程序公平",
        limitations="不熟悉开发财务",
        communication_style="直接但不抢话",
        traits={
            "openness": 55,
            "initiative": 60,
            "cooperation": 50,
            "conflict_sensitivity": 65,
        },
        avatar="林",
        color="#336699",
    )
    room = asyncio.run(service.create_social_room(
        name="社区会议",
        topic="旧区更新协商会",
        style="自然交流",
        agent_template_ids=[template["id"]],
    ))
    speaker = room["participants"][0]
    owned = database.list_memory_records(speaker["id"])
    kinds = {item["kind"] for item in owned}
    contents = "\n".join(item["content"] for item in owned)
    assert kinds == CORE_KINDS
    assert "旧区更新协商会" in contents
    assert "参与过协商" in contents
    assert "居民沟通" in contents
    assert "减少被迫搬迁" in contents
    assert "程序公平" in contents
    assert all(item["importance"] == 7 for item in owned)
    assert gateway.calls == len(owned)
    assert "社区代表" in speaker["persona"]
    assert "参与过协商" not in speaker["persona"]
    prompt = build_model_messages(
        room=room,
        participant=speaker,
        messages=[],
        source_message=None,
        conversation_mode="uncentered",
        decision_memories=owned,
    )
    assert "旧区更新协商会" not in prompt[0]["content"]
    assert "旧区更新协商会" in prompt[1]["content"]
    assert "参与过协商" in prompt[1]["content"]
    assert "硬性约束" in prompt[0]["content"]


def test_cancelled_scene_init_discards_unfinished_room(app_config):
    database = Database(app_config.database_path)
    database.initialize()

    class CancelGateway:
        async def stream(self, participant, messages, *, max_output_tokens=None):
            if False:
                yield None

        async def close(self):
            return None

        async def complete(self, participant, messages, *, max_output_tokens=None, response_format=None):
            raise asyncio.CancelledError()

    service = DiscussionService(app_config, database, CancelGateway())
    database.bootstrap_profiles(app_config)
    profile = database.list_profiles()[0]
    template = database.create_agent_template(
        name="林岚",
        default_profile_id=profile["id"],
        identity="社区代表",
        background="参与过协商",
        expertise="居民沟通",
        goals="减少被迫搬迁",
        values_text="程序公平",
        limitations="不熟悉开发财务",
        communication_style="直接但不抢话",
        traits={
            "openness": 55,
            "initiative": 60,
            "cooperation": 50,
            "conflict_sensitivity": 65,
        },
        avatar="林",
        color="#336699",
    )
    before = {item["id"] for item in database.list_rooms()}

    async def run():
        try:
            async for _event in service.stream_create_social_room(
                name="会被取消",
                topic="开发计划刚刚公布。",
                style="自然交流",
                agent_template_ids=[template["id"]],
            ):
                pass
        except asyncio.CancelledError:
            pass

    asyncio.run(run())
    after = {item["id"] for item in database.list_rooms()}
    assert after == before


def test_ensure_initial_memories_migrates_legacy_persona(app_config):
    database = Database(app_config.database_path)
    database.initialize()
    gateway = _ImportanceGateway(6)
    service = DiscussionService(app_config, database, gateway)
    database.bootstrap_profiles(app_config)
    profile = database.list_profiles()[0]
    template = database.create_agent_template(
        name="林岚",
        default_profile_id=profile["id"],
        identity="社区代表",
        background="参与过协商",
        expertise="居民沟通",
        goals="减少被迫搬迁",
        values_text="程序公平",
        limitations="不熟悉开发财务",
        communication_style="直接但不抢话",
        traits={
            "openness": 55,
            "initiative": 60,
            "cooperation": 50,
            "conflict_sensitivity": 65,
        },
        avatar="林",
        color="#336699",
    )
    room = database.create_room(
        name="社区会议",
        topic="旧区更新协商会",
        style="自然交流",
        disagreement_level=2,
        conversation_mode="uncentered",
        room_type="social",
        participants=[{
            "profile_id": profile["id"],
            "agent_template_id": template["id"],
            "display_name": template["name"],
            "avatar": template["avatar"],
            "color": template["color"],
            "persona": "身份：社区代表\n经历：参与过协商\n知识与经验：居民沟通",
            "role_snapshot": {
                "name": template["name"],
                "identity": template["identity"],
                "background": template["background"],
                "expertise": template["expertise"],
                "goals": template["goals"],
                "values_text": template["values_text"],
                "limitations": template["limitations"],
                "communication_style": template["communication_style"],
                "traits": template["traits"],
            },
            "dynamic_state": {"energy": 70},
        }],
    )
    speaker = room["participants"][0]
    assert "参与过协商" in speaker["persona"]
    asyncio.run(service._ensure_initial_memories(room, speaker))
    assert "参与过协商" not in speaker["persona"]
    assert "身份：社区代表" in speaker["persona"]
    reloaded = database.get_room(room["id"])["participants"][0]
    assert "参与过协商" not in reloaded["persona"]
    owned = database.list_memory_records(speaker["id"])
    contents = "\n".join(item["content"] for item in owned)
    assert "旧区更新协商会" in contents
    assert "参与过协商" in contents
    assert all(item["importance"] == 6 for item in owned)
    assert gateway.calls == len(owned)


def test_retrieve_always_keeps_core_memories():
    core = [
        {"id": "scene", "kind": "scene", "content": "现场在操场", "importance": 8},
        {"id": "self", "kind": "self", "content": "我自己的经历：住在附近", "importance": 8},
    ]
    chatter = [
        {
            "id": f"obs-{index}",
            "kind": "observation",
            "content": f"有人说了第{index}句。",
            "importance": 9,
            "source_participant_ids": ["p-other"],
        }
        for index in range(8)
    ]
    memories = retrieve(
        participant={"id": "p1", "role_snapshot": {}, "dynamic_state": {}},
        context_summary="",
        messages=[],
        memory_records=core + chatter,
        latest_actor_id="p-other",
        k=3,
    )
    decision_ids = [item["id"] for item in memories["decision_memories"]]
    assert decision_ids[:2] == ["scene", "self"]
    assert "scene" in decision_ids
    assert "self" in decision_ids
    assert len([item for item in memories["decision_memories"] if item["kind"] == "observation"]) == 3


def test_discussion_room_does_not_write_memory(app_config):
    database = Database(app_config.database_path)
    database.initialize()
    service = DiscussionService(app_config, database, _SilentGateway())
    room = service.ensure_default_room()
    message, _ = service.add_moderator_message(room["id"], content="先讨论生产率。")
    assert database.list_world_events(room["id"]) == []
    assert database.get_world_event_by_message_id(message["id"]) is None


def test_social_utterance_writes_shared_observations(app_config):
    database = Database(app_config.database_path)
    database.initialize()
    service = DiscussionService(app_config, database, _SilentGateway())
    room = _make_social_room(database, app_config)
    message, _ = service.add_moderator_message(room["id"], content="热水又没了。")
    events = database.list_world_events(room["id"])
    assert len(events) == 1
    assert events[0]["kind"] == "utterance"
    assert events[0]["visibility"] == "public"
    assert events[0]["message_id"] == message["id"]
    records = []
    for participant in room["participants"]:
        owned = database.list_memory_records(participant["id"])
        assert len(owned) == 1
        assert owned[0]["content"] == "调节者说「热水又没了。」"
        assert owned[0]["kind"] == "observation"
        assert owned[0]["importance"] == DEFAULT_IMPORTANCE
        assert owned[0]["embedding"] is None
        assert owned[0]["source_participant_ids"] == []
        records.append(owned[0])
    assert {item["event_id"] for item in records} == {events[0]["id"]}
    service.ingest_utterance(room, message)
    assert len(database.list_world_events(room["id"])) == 1


def test_importance_scores_once_and_falls_back(app_config):
    database = Database(app_config.database_path)
    database.initialize()
    gateway = _ImportanceGateway(8)
    service = DiscussionService(app_config, database, gateway)
    room = _make_social_room(database, app_config)
    message, _ = service.add_moderator_message(room["id"], content="这周末我帮你搬家。")
    scored = asyncio.run(service.remember_utterance(room, message))
    assert scored["payload"]["importance"] == 8
    assert scored["payload"]["importance_scored"] is True
    for participant in room["participants"]:
        assert database.list_memory_records(participant["id"])[0]["importance"] == 8
    again = asyncio.run(service.remember_utterance(room, message))
    assert again["payload"]["importance"] == 8
    assert gateway.calls == 1

    failing = DiscussionService(app_config, database, _FailingGateway())
    second, _ = failing.add_moderator_message(room["id"], content="明天再看报告。")
    fallback = asyncio.run(failing.remember_utterance(room, second))
    assert fallback["payload"]["importance"] == DEFAULT_IMPORTANCE


def test_retrieve_updates_last_accessed_and_enters_prompt(app_config):
    database = Database(app_config.database_path)
    database.initialize()
    service = DiscussionService(app_config, database, _SilentGateway())
    room = _make_social_room(database, app_config)
    service.add_moderator_message(room["id"], content="费用还没谈清楚。")
    speaker = room["participants"][0]
    stored = database.list_memory_records(speaker["id"])
    memories = retrieve(
        participant=speaker,
        context_summary="",
        messages=[],
        memory_records=stored,
        latest_actor_id=None,
    )
    assert memories["recent"] == []
    assert memories["decision_memories"][0]["content"] == "调节者说「费用还没谈清楚。」"
    database.touch_memory_accessed([memories["decision_memories"][0]["id"]])
    updated = database.get_memory_record(memories["decision_memories"][0]["id"])
    assert updated["last_accessed_at"] >= stored[0]["last_accessed_at"]

    prompt = build_model_messages(
        room=room,
        participant=speaker,
        messages=[{
            "id": "m1",
            "sender_name": "我",
            "sender_type": "moderator",
            "content": "费用还没谈清楚。",
            "reply_to_id": None,
        }],
        source_message=None,
        conversation_mode="uncentered",
        temporary_style="natural",
        decision_memories=memories["decision_memories"],
    )
    assert "费用还没谈清楚" in prompt[1]["content"]
    assert "<decision_memories>" in prompt[1]["content"]
    assert "现场交谈记录" in prompt[1]["content"]
    assert "api_key" not in prompt[0]["content"]
    assert "api_key" not in prompt[1]["content"]


def test_pending_observations_ignore_memories_before_last_reflection():
    records = [
        {"kind": "observation", "importance": 8, "content": "a"},
        {"kind": "reflection", "importance": 5, "content": "old"},
        {"kind": "observation", "importance": 4, "content": "b"},
        {"kind": "observation", "importance": 3, "content": "c"},
    ]
    pending = pending_observations(records)
    assert [item["content"] for item in pending] == ["b", "c"]
    assert pending_importance(records) == 7
    assert should_reflect(records, threshold=8) is False
    assert should_reflect(records, threshold=7) is True


def test_reflection_waits_for_threshold_then_writes_once(app_config):
    database = Database(app_config.database_path)
    database.initialize()
    gateway = _ReflectGateway(importance=8, insight="费用问题会长期影响信任")
    service = DiscussionService(app_config, database, gateway)
    room = _make_social_room(database, app_config)
    first, _ = service.add_moderator_message(room["id"], content="费用还没谈。")
    asyncio.run(service.remember_utterance(room, first, threshold=10))
    speaker = room["participants"][0]
    assert all(item["kind"] == "observation" for item in database.list_memory_records(speaker["id"]))

    second, _ = service.add_moderator_message(room["id"], content="这关系到以后还能不能住。")
    asyncio.run(service.remember_utterance(room, second, threshold=10))
    owned = database.list_memory_records(speaker["id"])
    reflections = [item for item in owned if item["kind"] == "reflection"]
    assert len(reflections) == 1
    assert reflections[0]["content"] == "费用问题会长期影响信任"
    assert reflections[0]["importance"] == 8
    assert reflections[0]["event_id"] is None

    asyncio.run(service.remember_utterance(room, second, threshold=10))
    assert len([item for item in database.list_memory_records(speaker["id"]) if item["kind"] == "reflection"]) == 1

    latest_event = database.get_world_event_by_message_id(second["id"])
    memories = retrieve(
        participant=speaker,
        context_summary="",
        messages=[],
        memory_records=database.list_memory_records(speaker["id"]),
        since=latest_event["created_at"],
    )
    assert memories["this_round_reflections"][0]["content"] == "费用问题会长期影响信任"
    prompt = build_model_messages(
        room=room,
        participant=speaker,
        messages=[{
            "id": second["id"],
            "sender_name": "调节者",
            "sender_type": "moderator",
            "content": "这关系到以后还能不能住。",
            "reply_to_id": None,
        }],
        source_message=None,
        conversation_mode="uncentered",
        temporary_style="natural",
        decision_memories=memories["decision_memories"],
        this_round_reflections=memories["this_round_reflections"],
    )
    assert "<this_round_reflection>" in prompt[1]["content"]
    assert "费用问题会长期影响信任" in prompt[1]["content"]


def test_failed_reflection_does_not_consume_the_threshold(app_config):
    database = Database(app_config.database_path)
    database.initialize()
    failing = DiscussionService(app_config, database, _ScoreThenFailReflect())
    room = _make_social_room(database, app_config)
    message, _ = failing.add_moderator_message(room["id"], content="这周末我帮你搬家。")
    asyncio.run(failing.remember_utterance(room, message, threshold=8))
    speaker = room["participants"][0]
    assert [item["kind"] for item in database.list_memory_records(speaker["id"])] == ["observation"]

    recovering = DiscussionService(app_config, database, _ReflectGateway(importance=8, insight="他答应了这周末帮忙搬家"))
    asyncio.run(recovering.remember_utterance(room, message, threshold=8))
    reflections = [
        item for item in database.list_memory_records(speaker["id"]) if item["kind"] == "reflection"
    ]
    assert [item["content"] for item in reflections] == ["他答应了这周末帮忙搬家"]


class _SilentGateway:
    async def stream(self, participant, messages, *, max_output_tokens=None):
        yield None
        return

    async def complete(self, participant, messages, *, max_output_tokens=None, response_format=None):
        return "{}"

    async def close(self):
        return None


class _ImportanceGateway:
    def __init__(self, value: int):
        self.value = value
        self.calls = 0

    async def stream(self, participant, messages, *, max_output_tokens=None):
        yield None
        return

    async def complete(self, participant, messages, *, max_output_tokens=None, response_format=None):
        self.calls += 1
        return f'{{"importance": {self.value}}}'

    async def close(self):
        return None


class _FailingGateway:
    async def stream(self, participant, messages, *, max_output_tokens=None):
        yield None
        return

    async def complete(self, participant, messages, *, max_output_tokens=None, response_format=None):
        raise GatewayError("local_unavailable", "本地模型不可用")

    async def close(self):
        return None


class _ReflectGateway:
    def __init__(self, *, importance: int, insight: str):
        self.importance = importance
        self.insight = insight

    async def stream(self, participant, messages, *, max_output_tokens=None):
        yield None
        return

    async def complete(self, participant, messages, *, max_output_tokens=None, response_format=None):
        system = messages[0]["content"]
        if "整理记忆" in system or "insights" in system:
            return json.dumps({"insights": [self.insight]}, ensure_ascii=False)
        return json.dumps({"importance": self.importance})

    async def close(self):
        return None


class _ScoreThenFailReflect:
    async def stream(self, participant, messages, *, max_output_tokens=None):
        yield None
        return

    async def complete(self, participant, messages, *, max_output_tokens=None, response_format=None):
        system = messages[0]["content"]
        if "整理记忆" in system:
            raise GatewayError("local_unavailable", "本地模型不可用")
        return '{"importance": 8}'

    async def close(self):
        return None
