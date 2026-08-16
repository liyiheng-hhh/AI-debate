from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any

from .agents import memory
from .agents import state as agent_state
from .agents.events import observation_text, utterance_payload
from .agents.importance import DEFAULT_IMPORTANCE, score_importance, score_payloads
from .agents.reflection import (
    REFLECTION_THRESHOLD,
    generate_insights,
    pending_observations,
    should_reflect,
)
from .agents.models import (
    draft_agent,
    instance_from_template,
    normalize_template_text,
    public_participant,
    role_persona,
    validate_agent_template,
)
from .config import AppConfig
from .database import Database
from .scenes.catalog import CASES_BY_ID
from .dialogue import generate as generate_dialogue
from .dialogue.context import prepare as prepare_context
from .dialogue.prompts import build_scene_expand_messages
from .llms import GatewayError, ModelGateway
from .scenes import is_live_scene
from .simulation.director import select as select_speaker
from .simulation.perception import Perception


class NotFoundError(LookupError):
    pass


class ValidationError(ValueError):
    pass


class DiscussionService:
    CONVERSATION_MODES = {"centered", "uncentered"}

    def __init__(
        self,
        config: AppConfig,
        database: Database,
        gateway: ModelGateway,
    ):
        self.config = config
        self.database = database
        self.gateway = gateway
        self.perception = Perception()
        # 角色生成、场景扩写和高层 Director 共用同一个本地模型，串行可避免显存争抢。
        self._local_model_lock = asyncio.Lock()

    @staticmethod
    def _local_qwen(display_name: str, *, temperature: float, max_output_tokens: int) -> dict[str, Any]:
        return {
            "display_name": display_name,
            "base_url": "http://127.0.0.1:11434/v1",
            "model_name": "qwen3:4b-instruct",
            "api_key": "local-no-key",
            "temperature": temperature,
            "max_output_tokens": max_output_tokens,
        }

    async def _local_complete(
        self,
        *,
        display_name: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_output_tokens: int,
        json_output: bool = False,
    ) -> str:
        async with self._local_model_lock:
            return await self.gateway.complete(
                self._local_qwen(
                    display_name,
                    temperature=temperature,
                    max_output_tokens=max_output_tokens,
                ),
                messages,
                max_output_tokens=max_output_tokens,
                response_format={"type": "json_object"} if json_output else None,
            )

    def ensure_default_room(self) -> dict[str, Any]:
        self.database.bootstrap_profiles(self.config)
        rooms = self.database.list_rooms()
        if rooms:
            room = self.database.get_room(rooms[0]["id"])
            assert room is not None
            return room
        return self.create_room(
            name=self.config.default_room_name,
            topic=self.config.default_room_topic,
            style="自然、坦率、像三个人真实交谈",
            disagreement_level=2,
            conversation_mode="centered",
        )

    def create_room(
        self,
        *,
        name: str,
        topic: str,
        style: str,
        disagreement_level: int,
        conversation_mode: str = "centered",
        profile_ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        name = name.strip()
        if not name:
            raise ValidationError("群聊名称不能为空。")
        if disagreement_level not in {1, 2, 3, 4}:
            raise ValidationError("分歧强度必须在 1 到 4 之间。")
        if conversation_mode not in self.CONVERSATION_MODES:
            raise ValidationError("未知的对话模式。")
        profiles = self.database.list_profiles()
        requested = set(profile_ids or [profile["id"] for profile in profiles])
        configured = [
            {
                "profile_id": profile["id"],
                "model_alias": profile.get("legacy_alias") or profile["id"],
                "display_name": profile["display_name"],
                "avatar": profile["avatar"],
                "color": profile["color"],
                "persona": profile["persona"],
            }
            for profile in profiles
            if profile["id"] in requested
        ]
        unknown = requested - {profile["id"] for profile in profiles}
        if unknown:
            raise ValidationError("选择了不存在的 AI 配置。")
        if not configured:
            raise ValidationError("群聊至少需要一位 AI 参与者。")
        return self.database.create_room(
            name=name,
            topic=topic.strip(),
            style=style.strip() or "自然、坦率、像三个人真实交谈",
            disagreement_level=disagreement_level,
            participants=configured,
            conversation_mode=conversation_mode,
        )

    def _decorate_profile(self, profile: dict[str, Any]) -> dict[str, Any]:
        profile = dict(profile)
        alias = profile.get("legacy_alias")
        if alias and alias in self.config.models:
            profile["api_key_configured"] = bool(
                profile.get("api_key_configured") or self.config.models[alias].api_key
            )
            profile["api_key_env"] = self.config.models[alias].api_key_env
        return profile

    def list_profiles(self) -> list[dict[str, Any]]:
        return [self._decorate_profile(profile) for profile in self.database.list_profiles()]

    def list_agent_templates(self) -> list[dict[str, Any]]:
        return [self._decorate_agent_template(item) for item in self.database.list_agent_templates()]

    def create_agent_template(self, **values: Any) -> dict[str, Any]:
        try:
            validate_agent_template(values)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        if self.database.get_profile(values["default_profile_id"]) is None:
            raise ValidationError("默认模型配置不存在。")
        return self._decorate_agent_template(
            self.database.create_agent_template(**normalize_template_text(values))
        )

    def update_agent_template(self, template_id: str, **values: Any) -> dict[str, Any]:
        try:
            validate_agent_template(values)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        if self.database.get_profile(values["default_profile_id"]) is None:
            raise ValidationError("默认模型配置不存在。")
        template = self.database.update_agent_template(
            template_id, **normalize_template_text(values)
        )
        if template is None:
            raise NotFoundError("角色不存在。")
        return self._decorate_agent_template(template)

    def _decorate_agent_template(self, template: dict[str, Any] | None) -> dict[str, Any] | None:
        if template is None:
            return None
        case_id = str(template.get("source_case_id") or "").strip()
        title = ""
        if case_id:
            case = CASES_BY_ID.get(case_id)
            title = case.title if case else case_id
        template["source_case_title"] = title
        return template

    def _template_write_payload(self, template: dict[str, Any], **overrides: Any) -> dict[str, Any]:
        payload = {
            "name": template["name"],
            "default_profile_id": template["default_profile_id"],
            "identity": template.get("identity", ""),
            "background": template.get("background", ""),
            "expertise": template.get("expertise", ""),
            "goals": template.get("goals", ""),
            "values_text": template.get("values_text", ""),
            "limitations": template.get("limitations", ""),
            "communication_style": template.get("communication_style", ""),
            "traits": template.get("traits") or {},
            "avatar": template.get("avatar", "角"),
            "color": template.get("color", "#2b7fff"),
            "source_case_id": template.get("source_case_id") or "",
            "source_agent_key": template.get("source_agent_key") or "",
        }
        payload.update(overrides)
        return payload

    def _sync_test_template_models(
        self,
        existing: dict[str, dict[str, Any]],
        participants: Sequence[dict[str, Any]],
    ) -> None:
        for participant in participants:
            profile_id = str(participant.get("profile_id") or "").strip()
            if not profile_id:
                continue
            current = existing.get(str(participant.get("id") or ""))
            template_id = str((current or {}).get("agent_template_id") or "").strip()
            if not template_id:
                continue
            template = self.database.get_agent_template(template_id)
            if template is None or not str(template.get("source_case_id") or "").strip():
                continue
            if template.get("default_profile_id") == profile_id:
                continue
            self.update_agent_template(
                template_id,
                **self._template_write_payload(template, default_profile_id=profile_id),
            )

    async def create_social_room(
        self,
        *,
        name: str,
        topic: str,
        style: str,
        agent_template_ids: Sequence[str],
        user_mode: str = "moderator",
        activity_level: int = 3,
        room_type: str = "social",
        case_id: str = "",
    ) -> dict[str, Any]:
        room = None
        async for event in self.stream_create_social_room(
            name=name,
            topic=topic,
            style=style,
            agent_template_ids=agent_template_ids,
            user_mode=user_mode,
            activity_level=activity_level,
            room_type=room_type,
            case_id=case_id,
        ):
            if event.get("type") == "done":
                room = event.get("room")
        if room is None:
            raise ValidationError("创建场景失败。")
        return room

    async def stream_create_social_room(
        self,
        *,
        name: str,
        topic: str,
        style: str,
        agent_template_ids: Sequence[str],
        user_mode: str = "moderator",
        activity_level: int = 3,
        room_type: str = "social",
        case_id: str = "",
    ) -> AsyncIterator[dict[str, Any]]:
        participants = self._prepare_social_participants(
            agent_template_ids,
            user_mode=user_mode,
            activity_level=activity_level,
            room_type=room_type,
            name=name,
        )
        room = None
        finished = False
        try:
            estimated = _estimate_memory_steps(topic, participants)
            total = 2 + estimated
            yield {
                "type": "start",
                "phase": "room",
                "current": 0,
                "total": total,
                "percent": 0,
                "label": "正在创建场景…",
            }
            room = self.database.create_room(
                name=name.strip(),
                topic=topic.strip(),
                style=style.strip() or "自然的面对面交谈，允许停顿、误解、合作和分歧",
                disagreement_level=2,
                participants=participants,
                conversation_mode="uncentered",
                room_type=room_type,
                user_mode=user_mode,
                director_mode="hybrid",
                activity_level=activity_level,
                case_id=case_id,
            )
            payloads = _initial_memory_payloads(room)
            names = {
                str(item.get("id") or ""): str(item.get("display_name") or "角色")
                for item in room.get("participants") or []
            }
            total = 2 + len(payloads)
            room_id = room["id"]
            yield _init_progress(
                current=1,
                total=total,
                phase="room",
                label="场景已建立，正在写入角色记忆…",
                room_id=room_id,
            )
            if payloads:
                scored: list[dict[str, Any]] = []
                for index, payload in enumerate(payloads):
                    owner = names.get(str(payload.get("owner_participant_id") or ""), "角色")
                    yield _init_progress(
                        current=2 + index,
                        total=total,
                        phase="memory",
                        label=_memory_progress_label(payload, owner),
                        room_id=room_id,
                    )
                    item = dict(payload)
                    item["importance"] = await score_importance(
                        content=str(item.get("content") or ""),
                        complete=self._local_complete,
                    )
                    scored.append(item)
                self.database.create_memory_records(scored)
            yield _init_progress(
                current=total,
                total=total,
                phase="complete",
                label="初始化完成",
                room_id=room_id,
            )
            finished = True
            yield {
                "type": "done",
                "room": room,
                "percent": 100,
                "current": total,
                "total": total,
                "label": "初始化完成",
                "room_id": room_id,
            }
        finally:
            if room is not None and not finished:
                self.database.delete_room(room["id"])

    async def generate_agent_draft(
        self,
        *,
        idea: str,
        generation_control: str = "",
        existing_agents: Sequence[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        idea = idea.strip()
        if not idea:
            raise ValidationError("请先写一句角色设想。")
        existing = list(existing_agents or self.database.list_agent_templates())
        try:
            return await draft_agent(
                idea=idea,
                generation_control=generation_control,
                existing_agents=existing,
                complete=self._local_complete,
            )
        except json.JSONDecodeError as exc:
            raise ValidationError("本地角色生成器返回了无法解析的内容，请重试。") from exc
        except GatewayError as exc:
            raise ValidationError(
                "本地角色生成器不可用。请确认 Ollama 已启动且 qwen3:4b-instruct 已下载。"
            ) from exc
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    async def expand_social_scene(
        self,
        *,
        idea: str,
        generation_control: str = "",
        agent_template_ids: Sequence[str] | None = None,
    ) -> dict[str, str]:
        idea = idea.strip()
        if not idea:
            raise ValidationError("请先写一句大致的场景设想。")
        if len(idea) > 10_000:
            raise ValidationError("场景设想不能超过 10,000 个字符。")
        roles: list[dict[str, str]] = []
        for template_id in agent_template_ids or []:
            template = self.database.get_agent_template(template_id)
            if template is None:
                raise ValidationError("选择了不存在的角色。")
            roles.append({
                "name": str(template.get("name", "")),
                "identity": str(template.get("identity", "")),
                "goals": str(template.get("goals", "")),
            })
        try:
            expanded = await self._local_complete(
                display_name="本地场景扩写器",
                messages=build_scene_expand_messages(
                    idea=idea,
                    generation_control=generation_control,
                    roles=roles,
                ),
                temperature=0.75,
                max_output_tokens=900,
            )
        except GatewayError as exc:
            raise ValidationError(
                "本地场景扩写器不可用。请确认 Ollama 已启动且 qwen3:4b-instruct 已下载。"
            ) from exc
        expanded = expanded.strip()
        if not expanded:
            raise ValidationError("本地场景扩写器没有返回内容，请重试。")
        return {"scene": expanded}

    def _prepare_social_participants(
        self,
        agent_template_ids: Sequence[str],
        *,
        user_mode: str,
        activity_level: int,
        room_type: str,
        name: str,
    ) -> list[dict[str, Any]]:
        if not name.strip():
            raise ValidationError("场景名称不能为空。")
        if user_mode not in {"moderator", "participant"}:
            raise ValidationError("未知的用户参与方式。")
        if activity_level not in {1, 2, 3, 4, 5}:
            raise ValidationError("活跃度必须在 1 到 5 之间。")
        if room_type not in {"social", "test"}:
            raise ValidationError("未知的场景类型。")
        if not agent_template_ids:
            raise ValidationError("社会模拟场景至少需要一位角色。")
        if len(agent_template_ids) != len(set(agent_template_ids)):
            raise ValidationError("同一个角色不能被重复邀请。")
        participants: list[dict[str, Any]] = []
        names: set[str] = set()
        for template_id in agent_template_ids:
            template = self.database.get_agent_template(template_id)
            if template is None:
                raise ValidationError("选择了不存在的角色。")
            folded_name = template["name"].casefold()
            if folded_name in names:
                raise ValidationError("同一场景中的角色名称不能重复。")
            names.add(folded_name)
            participants.append(instance_from_template(template))
        return participants

    async def _ensure_initial_memories(self, room: dict[str, Any], participant: dict[str, Any]) -> None:
        stored = self.database.list_memory_records(participant["id"])
        if any(item.get("kind") in memory.CORE_KINDS for item in stored):
            return
        payloads = memory.initial_memory_payloads(room=room, participant=participant)
        if payloads:
            scored = await score_payloads(payloads, complete=self._local_complete)
            self.database.create_memory_records(scored)
        snapshot = participant.get("role_snapshot") or {}
        if snapshot:
            slim = role_persona(snapshot)
            if slim != (participant.get("persona") or ""):
                self.database.update_participant_persona(participant["id"], slim)
                participant["persona"] = slim

    def update_activity_level(self, room_id: str, activity_level: int) -> dict[str, Any]:
        room = self.get_room_or_raise(room_id)
        if not is_live_scene(room):
            raise ValidationError("只有社会模拟场景支持活跃度。")
        if activity_level not in {1, 2, 3, 4, 5}:
            raise ValidationError("活跃度必须在 1 到 5 之间。")
        updated = self.database.update_room_activity(room_id, activity_level)
        assert updated is not None
        return updated

    def _sync_states(
        self,
        participants: Sequence[dict[str, Any]],
        observation,
        *,
        speaker_id: str | None = None,
    ) -> None:
        for participant in participants:
            updated = agent_state.update(
                participant.get("dynamic_state") or {},
                observation,
                participant_id=participant["id"],
                just_spoke=participant["id"] == speaker_id,
            )
            self.database.update_dynamic_state(participant["id"], updated)
            participant["dynamic_state"] = updated

    def ingest_utterance(
        self, room: dict[str, Any], message: dict[str, Any]
    ) -> dict[str, Any] | None:
        if not is_live_scene(room) or message.get("sender_type") == "system":
            return None
        existing = self.database.get_world_event_by_message_id(message["id"])
        if existing is not None:
            return existing
        actor_id = message.get("sender_id")
        event = self.database.create_world_event(
            room_id=room["id"],
            kind="utterance",
            visibility="public",
            actor_id=actor_id,
            message_id=message["id"],
            payload=utterance_payload(message),
            created_at=message.get("created_at"),
        )
        text = observation_text(
            speaker_name=str(message.get("sender_name") or ""),
            content=str(message.get("content") or ""),
        )
        source_ids = [actor_id] if actor_id else []
        owners = [item for item in room.get("participants") or [] if item.get("enabled", True)]
        self.database.create_memory_records(
            [
                {
                    "room_id": room["id"],
                    "owner_participant_id": item["id"],
                    "event_id": event["id"],
                    "kind": "observation",
                    "content": text,
                    "importance": DEFAULT_IMPORTANCE,
                    "source_participant_ids": source_ids,
                    "created_at": event["created_at"],
                }
                for item in owners
            ]
        )
        return event

    async def remember_utterance(
        self,
        room: dict[str, Any],
        message: dict[str, Any],
        *,
        threshold: int = REFLECTION_THRESHOLD,
    ) -> dict[str, Any] | None:
        event = self.ingest_utterance(room, message)
        if event is None:
            return None
        payload = event.get("payload") or {}
        if not payload.get("importance_scored"):
            text = observation_text(
                speaker_name=str(message.get("sender_name") or ""),
                content=str(message.get("content") or ""),
            )
            importance = await score_importance(content=text, complete=self._local_complete)
            self.database.set_event_importance(event["id"], importance)
        await self._reflect_if_needed(room, threshold=threshold)
        return self.database.get_world_event(event["id"])

    async def _reflect_if_needed(
        self,
        room: dict[str, Any],
        *,
        threshold: int = REFLECTION_THRESHOLD,
    ) -> dict[str, list[dict[str, Any]]]:
        created: dict[str, list[dict[str, Any]]] = {}
        if not is_live_scene(room):
            return created
        for participant in room.get("participants") or []:
            if not participant.get("enabled", True):
                continue
            records = self.database.list_memory_records(participant["id"])
            if not should_reflect(records, threshold=threshold):
                continue
            pending = pending_observations(records)
            insights = await generate_insights(
                observations=pending,
                participant=participant,
                complete=self._local_complete,
            )
            if not insights:
                continue
            sources: list[str] = []
            for item in pending:
                sources.extend(str(value) for value in (item.get("source_participant_ids") or []) if value)
            created[participant["id"]] = self.database.create_memory_records(
                await score_payloads(
                    [
                        {
                            "room_id": room["id"],
                            "owner_participant_id": participant["id"],
                            "event_id": None,
                            "kind": "reflection",
                            "content": insight,
                            "source_participant_ids": list(dict.fromkeys(sources)),
                        }
                        for insight in insights
                    ],
                    complete=self._local_complete,
                )
            )
        return created

    async def select_social_speaker(self, room_id: str) -> dict[str, Any]:
        room = self.get_room_or_raise(room_id)
        if not is_live_scene(room):
            raise ValidationError("这个场景不是社会模拟。")
        if self.database.has_active_turn(room_id):
            raise ValidationError("当前已有角色正在发言。")
        participants = [item for item in room["participants"] if item.get("enabled")]
        if not participants:
            raise ValidationError("场景中没有可发言角色。")
        messages = self.database.list_messages(room_id, limit=12)
        observation = await self.perception.observe(
            room=room,
            participants=participants,
            messages=messages,
            complete=self._local_complete,
        )
        speaker = select_speaker(
            room=room,
            participants=participants,
            messages=messages,
            observation=observation,
        )
        self._sync_states(participants, observation)
        return speaker

    @staticmethod
    def _validate_profile_values(
        *,
        display_name: str,
        model_name: str,
        base_url: str,
        max_output_tokens: int,
    ) -> None:
        if not display_name.strip():
            raise ValidationError("AI 名称不能为空。")
        if not model_name.strip():
            raise ValidationError("模型 ID 不能为空。")
        if not base_url.strip().lower().startswith(("http://", "https://")):
            raise ValidationError("API Base URL 必须以 http:// 或 https:// 开头。")
        if max_output_tokens < 64 or max_output_tokens > 128_000:
            raise ValidationError("最大输出 token 应在 64 到 128000 之间。")

    def create_profile(self, **values: Any) -> dict[str, Any]:
        self._validate_profile_values(
            display_name=values["display_name"],
            model_name=values["model_name"],
            base_url=values["base_url"],
            max_output_tokens=values["max_output_tokens"],
        )
        values["display_name"] = values["display_name"].strip()
        values["model_name"] = values["model_name"].strip()
        values["base_url"] = values["base_url"].strip().rstrip("/")
        values["provider"] = values["provider"].strip() or "openai-compatible"
        values["avatar"] = values["avatar"].strip()[:3] or "AI"
        values["persona"] = values["persona"].strip() or "保持独立判断，清楚表达观点。"
        return self._decorate_profile(self.database.create_profile(**values))

    def update_profile(self, profile_id: str, **values: Any) -> dict[str, Any]:
        self._validate_profile_values(
            display_name=values["display_name"],
            model_name=values["model_name"],
            base_url=values["base_url"],
            max_output_tokens=values["max_output_tokens"],
        )
        values["display_name"] = values["display_name"].strip()
        values["model_name"] = values["model_name"].strip()
        values["base_url"] = values["base_url"].strip().rstrip("/")
        values["provider"] = values["provider"].strip() or "openai-compatible"
        values["avatar"] = values["avatar"].strip()[:3] or "AI"
        values["persona"] = values["persona"].strip() or "保持独立判断，清楚表达观点。"
        profile = self.database.update_profile(profile_id, **values)
        if profile is None:
            raise NotFoundError("AI 配置不存在。")
        return self._decorate_profile(profile)

    def attach_profile(self, room_id: str, profile_id: str) -> dict[str, Any]:
        self.get_room_or_raise(room_id)
        try:
            participant = dict(self.database.attach_profile(room_id, profile_id))
            participant.pop("api_key", None)
            return participant
        except KeyError as exc:
            raise NotFoundError("AI 配置不存在。") from exc

    def get_room_or_raise(self, room_id: str) -> dict[str, Any]:
        room = self.database.get_room(room_id)
        if room is None:
            raise NotFoundError("群聊不存在。")
        return room

    def discard_room(self, room_id: str) -> dict[str, Any]:
        self.get_room_or_raise(room_id)
        if self.database.list_messages(room_id, limit=1):
            raise ValidationError("场景已经有对话，不能丢弃。")
        self.database.delete_room(room_id)
        return {"ok": True, "id": room_id}

    @staticmethod
    def _mentions(
        content: str, participants: Sequence[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        matches: list[tuple[int, dict[str, Any]]] = []
        for participant in participants:
            name = participant["display_name"]
            pattern = re.compile(
                rf"@{re.escape(name)}(?=$|[\s,，。.!！?？、:：;；])", re.IGNORECASE
            )
            match = pattern.search(content)
            if match:
                matches.append((match.start(), participant))
        matches.sort(key=lambda item: item[0])
        seen: set[str] = set()
        ordered: list[dict[str, Any]] = []
        for _, participant in matches:
            if participant["id"] not in seen:
                seen.add(participant["id"])
                ordered.append(participant)
        return ordered

    def add_moderator_message(
        self,
        room_id: str,
        *,
        content: str,
        reply_to_id: str | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        room = self.get_room_or_raise(room_id)
        content = content.strip()
        if not content:
            raise ValidationError("消息不能为空。")
        if len(content) > 20_000:
            raise ValidationError("单条消息不能超过 20,000 个字符。")
        if reply_to_id:
            reply = self.database.get_message(reply_to_id)
            if reply is None or reply["room_id"] != room_id:
                raise ValidationError("引用的消息不属于当前群聊。")
        mentions = self._mentions(content, room["participants"])
        sender_name = "主持人"
        if is_live_scene(room):
            sender_name = "我" if room.get("user_mode") == "participant" else "调节者"
        message = self.database.add_message(
            room_id=room_id,
            sender_type="moderator",
            sender_name=sender_name,
            content=content,
            reply_to_id=reply_to_id,
            metadata={"mention_ids": [participant["id"] for participant in mentions]},
        )
        self.ingest_utterance(room, message)
        return message, mentions

    def update_room(
        self,
        room_id: str,
        *,
        name: str,
        topic: str,
        style: str,
        disagreement_level: int,
        conversation_mode: str,
        participants: Sequence[dict[str, Any]] | None,
    ) -> dict[str, Any]:
        room = self.get_room_or_raise(room_id)
        if not name.strip():
            raise ValidationError("群聊名称不能为空。")
        if disagreement_level not in {1, 2, 3, 4}:
            raise ValidationError("分歧强度必须在 1 到 4 之间。")
        if conversation_mode not in self.CONVERSATION_MODES:
            raise ValidationError("未知的对话模式。")
        existing: dict[str, dict[str, Any]] = {}
        if participants is not None:
            existing = {
                participant["id"]: participant
                for participant in room["participants"]
            }
            live = is_live_scene(room)
            assigned: list[str] = []
            for participant in participants:
                if participant.get("id") not in existing:
                    raise ValidationError("参与者不属于当前群聊。")
                if not str(participant.get("display_name", "")).strip():
                    raise ValidationError("参与者名称不能为空。")
                profile_id = str(participant.get("profile_id") or "").strip()
                if profile_id:
                    profile = self.database.get_profile(profile_id)
                    if profile is None:
                        raise ValidationError("选择了不存在的模型配置。")
                    participant["profile_id"] = profile_id
                    participant["model_alias"] = profile.get("legacy_alias") or profile_id
                    assigned.append(profile_id)
                else:
                    participant.pop("profile_id", None)
                    current = existing[participant["id"]].get("profile_id")
                    if current:
                        assigned.append(str(current))
            names = [
                str(participant["display_name"]).strip().casefold()
                for participant in participants
            ]
            if len(names) != len(set(names)):
                raise ValidationError("同一群聊中的参与者名称不能重复。")
            if not live and len(assigned) != len(set(assigned)):
                raise ValidationError("同一群聊中每个模型配置只能加入一次。")
        updated = self.database.update_room(
            room_id,
            name=name.strip(),
            topic=topic.strip(),
            style=style.strip() or "自然、坦率、像三个人真实交谈",
            disagreement_level=disagreement_level,
            conversation_mode=conversation_mode,
            participants=participants,
        )
        assert updated is not None
        if participants is not None and room.get("room_type") == "test":
            self._sync_test_template_models(existing, participants)
        return updated

    def room_payload(self, room_id: str) -> dict[str, Any]:
        room = self.get_room_or_raise(room_id)
        for participant in room["participants"]:
            alias = participant.get("model_alias")
            if alias in self.config.models:
                participant["api_key_configured"] = bool(
                    participant.get("api_key_configured")
                    or self.config.models[alias].api_key
                )
        room["messages"] = self.database.list_messages(room_id)
        if room.get("room_type") == "test" and room.get("case_id"):
            from .scenes.catalog import CASES_BY_ID
            case = CASES_BY_ID.get(str(room["case_id"]))
            if case is not None:
                room["test_case"] = case.to_summary()
        return room

    def _resolve_turn(
        self,
        room_id: str,
        participant_id: str,
        source_message_id: str | None,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None, list[dict[str, Any]]]:
        room = self.get_room_or_raise(room_id)
        if self.database.has_active_turn(room_id):
            raise ValidationError("当前群聊已有一位参与者正在发言，请先等待或停止生成。")
        participant = self.database.get_participant(participant_id)
        if participant is None or participant["room_id"] != room_id:
            raise ValidationError("发言人不属于当前群聊。")
        if not participant["enabled"]:
            raise ValidationError("该参与者当前已停用。")

        messages = self.database.list_messages(
            room_id, limit=self.config.max_context_messages
        )
        source_message = None
        if source_message_id:
            source_message = self.database.get_message(source_message_id)
            if source_message is None or source_message["room_id"] != room_id:
                raise ValidationError("重点回应的消息不属于当前群聊。")
        return room, participant, source_message, messages

    def validate_turn_request(
        self,
        room_id: str,
        participant_id: str,
        source_message_id: str | None,
    ) -> None:
        self._resolve_turn(room_id, participant_id, source_message_id)

    async def stream_turn(
        self,
        room_id: str,
        *,
        participant_id: str,
        source_message_id: str | None,
        temporary_style: str,
    ) -> AsyncIterator[dict[str, Any]]:
        room, participant, source_message, initial_messages = self._resolve_turn(
            room_id, participant_id, source_message_id
        )
        first_direction = self.database.get_moderator_boundary_message(
            room_id, latest=False
        )
        conversation_mode = str(room.get("conversation_mode", "centered"))
        if conversation_mode not in self.CONVERSATION_MODES:
            conversation_mode = "centered"
        latest_message = initial_messages[-1] if initial_messages else None
        turn = self.database.create_turn(
            room_id=room_id,
            target_participant_id=participant_id,
            source_message_id=source_message["id"] if source_message else None,
            temporary_style=temporary_style,
            dialogue_act="",
        )
        started = time.perf_counter()
        chunks: list[str] = []
        usage: dict[str, int | None] = {}
        actual_model: str | None = None
        yield {
            "type": "start",
            "turn_id": turn["id"],
            "participant": public_participant(participant),
            "conversation_mode": conversation_mode,
        }
        try:
            prompt_room = dict(room)
            moderator_direction = self.database.get_moderator_boundary_message(
                room_id, latest=True
            )
            if not str(prompt_room.get("topic", "")).strip() and first_direction:
                prompt_room["topic"] = first_direction["content"]
            observation = (
                self.perception.cached(room_id)
                if is_live_scene(prompt_room)
                else None
            )
            context_summary, recent_messages, summary_updated = await prepare_context(
                database=self.database,
                gateway=self.gateway,
                config=self.config,
                room=prompt_room,
                participant=participant,
            )
            yield {
                "type": "context",
                "summary_updated": summary_updated,
                "has_summary": bool(context_summary),
                "recent_message_count": len(recent_messages),
            }
            latest_actor_id = (latest_message or {}).get("sender_id")
            stored: list[dict[str, Any]] = []
            if is_live_scene(prompt_room):
                await self._ensure_initial_memories(prompt_room, participant)
                stored = self.database.list_memory_records(participant["id"])
            since = None
            if is_live_scene(prompt_room) and latest_message:
                latest_event = self.database.get_world_event_by_message_id(latest_message["id"])
                if latest_event is not None:
                    since = latest_event.get("created_at")
            memories = memory.retrieve(
                participant=participant,
                context_summary=context_summary,
                messages=recent_messages,
                observation=observation,
                memory_records=stored,
                latest_actor_id=latest_actor_id,
                since=since,
            )
            accessed = [
                item["id"]
                for item in (memories.get("decision_memories") or [])
                + (memories.get("this_round_reflections") or [])
                if item.get("id")
            ]
            if accessed:
                self.database.touch_memory_accessed(accessed)
            async for event in generate_dialogue(
                gateway=self.gateway,
                room=prompt_room,
                participant=participant,
                memories=memories,
                source_message=source_message,
                moderator_direction=moderator_direction,
                conversation_mode=conversation_mode,
                temporary_style=temporary_style,
            ):
                if event.text:
                    chunks.append(event.text)
                    yield {"type": "delta", "text": event.text}
                if event.usage:
                    usage.update(event.usage)
                if event.model:
                    actual_model = event.model
            content = "".join(chunks).strip()
            if not content:
                raise GatewayError("empty_response", "模型没有返回可显示的内容。")
            latency_ms = int((time.perf_counter() - started) * 1000)
            message = self.database.add_message(
                room_id=room_id,
                sender_type="ai",
                sender_id=participant["id"],
                sender_name=participant["display_name"],
                content=content,
                reply_to_id=source_message["id"] if source_message else None,
                metadata={
                    "turn_id": turn["id"],
                    "profile_id": participant.get("profile_id"),
                    "model_name": participant.get("model_name") or participant.get("model_alias"),
                    "actual_model": actual_model,
                    "conversation_mode": conversation_mode,
                    "temporary_style": temporary_style,
                    "usage": usage,
                    "latency_ms": latency_ms,
                },
            )
            self.database.finish_turn(
                turn["id"],
                status="complete",
                usage=usage,
                latency_ms=latency_ms,
            )
            if is_live_scene(prompt_room):
                self._sync_states(
                    [participant],
                    observation,
                    speaker_id=participant["id"],
                )
                await self.remember_utterance(prompt_room, message)
            yield {"type": "done", "message": message, "usage": usage}
        except asyncio.CancelledError:
            self.database.finish_turn(
                turn["id"],
                status="cancelled",
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
            raise
        except GatewayError as exc:
            self.database.finish_turn(
                turn["id"],
                status="failed",
                error=exc.user_message,
                usage=usage,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
            yield {"type": "error", "code": exc.code, "message": exc.user_message}
        except Exception as exc:
            message = f"生成失败：{str(exc)[:240]}"
            self.database.finish_turn(
                turn["id"],
                status="failed",
                error=message,
                usage=usage,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
            yield {"type": "error", "code": "internal_error", "message": message}

    async def close(self) -> None:
        await self.gateway.close()


def _initial_memory_payloads(room: dict[str, Any]) -> list[dict[str, Any]]:
    payloads: list[dict[str, Any]] = []
    for participant in room.get("participants") or []:
        payloads.extend(memory.initial_memory_payloads(room=room, participant=participant))
    return payloads


def _estimate_memory_steps(topic: str, participants: Sequence[dict[str, Any]]) -> int:
    dummy_room = {"id": "_", "topic": topic}
    total = 0
    for index, item in enumerate(participants):
        dummy = dict(item)
        dummy["id"] = dummy.get("id") or f"p{index}"
        total += len(memory.initial_memory_payloads(room=dummy_room, participant=dummy))
    return total


def _init_progress(
    *,
    current: int,
    total: int,
    phase: str,
    label: str,
    room_id: str | None = None,
) -> dict[str, Any]:
    percent = 0 if total <= 0 else min(100, round(100 * current / total))
    event = {
        "type": "progress",
        "phase": phase,
        "current": current,
        "total": total,
        "percent": percent,
        "label": label,
    }
    if room_id:
        event["room_id"] = room_id
    return event


def _memory_progress_label(payload: dict[str, Any], name: str) -> str:
    if payload.get("kind") == memory.SCENE_KIND:
        return f"正在为{name}写入现场记忆"
    content = str(payload.get("content") or "")
    for prefix, title in (
        ("我自己的经历：", "经历"),
        ("我真正熟悉的事：", "专长"),
        ("我眼下在意的目标：", "目标"),
        ("我看重的东西：", "价值"),
    ):
        if content.startswith(prefix):
            return f"正在为{name}写入{title}记忆"
    return f"正在为{name}写入自我记忆"
