"""把场景目录实例化成可跑的房间，并提供 Director / 提示词检查。"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

from ai_debate.agents.memory import retrieve
from ai_debate.config import AppConfig
from ai_debate.database import Database
from ai_debate.dialogue.prompts import build_model_messages
from ai_debate.llms import StreamEvent
from ai_debate.service import DiscussionService
from ai_debate.simulation.director import select as select_speaker
from ai_debate.simulation.perception import SceneSituation

from .catalog import SceneCase, SeedMessage


class SceneGateway:
    async def stream(self, participant, messages, *, max_output_tokens=None):
        joined = "\n".join(item.get("content", "") for item in messages)
        if max_output_tokens is not None:
            if "这周末我帮你搬家" in joined or "周末我帮你" in joined:
                yield StreamEvent(text="陈朗早先答应这周末帮周宁搬家。后来大家继续聊课程和食堂。")
            else:
                yield StreamEvent(text="现场继续交谈，早期提到的具体承诺仍需保留。")
            return
        yield StreamEvent(text="接一句。", model="scene-fake")

    async def complete(self, participant, messages, *, max_output_tokens=None, response_format=None):
        return "{}"

    async def close(self):
        return None


class SceneWorld:
    def __init__(
        self,
        *,
        case: SceneCase,
        service: DiscussionService,
        room: dict[str, Any],
        by_key: dict[str, dict[str, Any]],
    ):
        self.case = case
        self.service = service
        self.room = room
        self.by_key = by_key
        self.key_by_id = {item["id"]: key for key, item in by_key.items()}

    def reload(self) -> None:
        self.room = self.service.get_room_or_raise(self.room["id"])
        renamed = {item["display_name"]: item for item in self.room["participants"]}
        self.by_key = {
            key: renamed[spec.name]
            for key, spec in ((agent.key, agent) for agent in self.case.agents)
        }
        self.key_by_id = {item["id"]: key for key, item in self.by_key.items()}

    def messages(self, limit: int = 500) -> list[dict[str, Any]]:
        return self.service.database.list_messages(self.room["id"], limit=limit)

    def add_user(self, content: str) -> dict[str, Any]:
        message, _mentions = self.service.add_moderator_message(self.room["id"], content=content)
        return message

    def add_line(self, key: str, content: str) -> dict[str, Any]:
        participant = self.by_key[key]
        message = self.service.database.add_message(
            room_id=self.room["id"],
            sender_type="ai",
            sender_id=participant["id"],
            sender_name=participant["display_name"],
            content=content,
        )
        self.service.ingest_utterance(self.room, message)
        return message

    def prompt_for(self, key: str, **overrides: Any) -> list[dict[str, str]]:
        self.reload()
        participant = self.by_key[key]
        messages = self.messages()
        stored = self.service.database.list_memory_records(participant["id"])
        memories = retrieve(
            participant=participant,
            context_summary=str(overrides.get("context_summary") or ""),
            messages=overrides.get("messages") or messages,
            memory_records=stored,
            latest_actor_id=(messages[-1].get("sender_id") if messages else None),
        )
        params = {
            "room": self.room,
            "participant": participant,
            "messages": messages,
            "source_message": None,
            "conversation_mode": self.room.get("conversation_mode", "uncentered"),
            "temporary_style": "natural",
            "decision_memories": memories["decision_memories"],
            "this_round_reflections": memories["this_round_reflections"],
        }
        params.update(overrides)
        return build_model_messages(**params)

    def observation(self) -> SceneSituation:
        scores = {
            self.by_key[key]["id"]: value
            for key, value in self.case.director_scores.items()
            if key in self.by_key
        }
        return SceneSituation(
            situation=self.case.goal,
            attention=[self.case.title],
            tension=0.4,
            speaker_scores=scores,
            reason="场景测试集给定的开口倾向",
            source="hybrid",
        )

    def simulate_director(self, turns: int) -> list[str]:
        chosen: list[str] = []
        for index in range(turns):
            self.reload()
            enabled = [item for item in self.room["participants"] if item.get("enabled")]
            decision = select_speaker(
                room=self.room,
                participants=enabled,
                messages=self.messages(limit=12),
                observation=self.observation(),
            )
            key = self.key_by_id[decision["participant"]["id"]]
            chosen.append(key)
            self.add_line(key, f"（第{index + 1}轮开口）")
        return chosen


def instantiate_scene(
    app_config: AppConfig,
    case: SceneCase,
    *,
    database_path: Path | None = None,
) -> SceneWorld:
    config = app_config if database_path is None else replace(app_config, database_path=database_path)
    database = Database(config.database_path)
    database.initialize()
    service = DiscussionService(config, database, SceneGateway())
    database.bootstrap_profiles(config)
    profile = service.list_profiles()[0]
    template_ids: list[str] = []
    for agent in case.agents:
        template = service.create_agent_template(
            name=agent.name,
            default_profile_id=profile["id"],
            identity=agent.identity,
            background=agent.background,
            expertise=agent.expertise,
            goals=agent.goals,
            values_text=agent.values_text,
            limitations=agent.limitations,
            communication_style=agent.communication_style,
            traits=dict(agent.traits),
            avatar=agent.avatar or agent.name[:1],
            color=agent.color,
        )
        template_ids.append(template["id"])
    room = asyncio.run(service.create_social_room(
        name=case.title,
        topic=case.topic,
        style=case.style,
        agent_template_ids=template_ids,
        user_mode="participant",
    ))
    world = SceneWorld(case=case, service=service, room=room, by_key={})
    world.reload()
    for seed in case.seed_messages:
        _apply_seed(world, seed)
    world.reload()
    return world


def _apply_seed(world: SceneWorld, seed: SeedMessage) -> None:
    if seed.speaker in {"user", "moderator"}:
        world.add_user(seed.content)
        return
    world.add_line(seed.speaker, seed.content)


def is_strict_rotation(keys: list[str]) -> bool:
    period = len(set(keys))
    if period < 2 or len(keys) < period * 2:
        return False
    return all(len(set(keys[index:index + period])) == period for index in range(len(keys) - period + 1))


def share_of(keys: list[str], target: str) -> float:
    if not keys:
        return 0.0
    return keys.count(target) / len(keys)
