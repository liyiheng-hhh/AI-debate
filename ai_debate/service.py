from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any

from .config import AppConfig
from .database import Database
from .llms import GatewayError, ModelGateway
from .prompts import (
    build_model_messages,
    build_summary_messages,
    choose_dialogue_act,
    resolve_conversation_activity,
)


class NotFoundError(LookupError):
    pass


class ValidationError(ValueError):
    pass


class DiscussionService:
    CONVERSATION_MODES = {"centered", "uncentered"}

    @staticmethod
    def _public_participant(participant: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": participant["id"],
            "display_name": participant["display_name"],
            "avatar": participant["avatar"],
            "color": participant["color"],
        }
    def __init__(
        self,
        config: AppConfig,
        database: Database,
        gateway: ModelGateway,
    ):
        self.config = config
        self.database = database
        self.gateway = gateway
        # 角色生成、场景扩写和高层 Director 共用同一个本地模型，串行可避免显存争抢。
        self._local_model_lock = asyncio.Lock()
        self._director_cache: dict[str, dict[str, Any]] = {}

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

    @staticmethod
    def _json_object(content: str) -> dict[str, Any]:
        cleaned = content.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE)
        parsed = json.loads(cleaned)
        if not isinstance(parsed, dict):
            raise json.JSONDecodeError("expected object", cleaned, 0)
        return parsed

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
        return self.database.list_agent_templates()

    @staticmethod
    def _validate_agent_template(values: dict[str, Any]) -> None:
        if not str(values.get("name", "")).strip():
            raise ValidationError("角色名称不能为空。")
        traits = values.get("traits") or {}
        allowed = {"openness", "initiative", "cooperation", "conflict_sensitivity"}
        if set(traits) - allowed:
            raise ValidationError("角色倾向中包含未知字段。")
        if any(not isinstance(value, int) or not 0 <= value <= 100 for value in traits.values()):
            raise ValidationError("角色倾向必须是 0 到 100 的整数。")

    def create_agent_template(self, **values: Any) -> dict[str, Any]:
        self._validate_agent_template(values)
        if self.database.get_profile(values["default_profile_id"]) is None:
            raise ValidationError("默认模型配置不存在。")
        for key in (
            "name", "identity", "background", "expertise", "goals", "values_text",
            "limitations", "communication_style",
        ):
            values[key] = str(values.get(key, "")).strip()
        values["avatar"] = str(values.get("avatar", "角")).strip()[:3] or "角"
        return self.database.create_agent_template(**values)

    def update_agent_template(self, template_id: str, **values: Any) -> dict[str, Any]:
        self._validate_agent_template(values)
        if self.database.get_profile(values["default_profile_id"]) is None:
            raise ValidationError("默认模型配置不存在。")
        for key in (
            "name", "identity", "background", "expertise", "goals", "values_text",
            "limitations", "communication_style",
        ):
            values[key] = str(values.get(key, "")).strip()
        values["avatar"] = str(values.get("avatar", "角")).strip()[:3] or "角"
        template = self.database.update_agent_template(template_id, **values)
        if template is None:
            raise NotFoundError("角色不存在。")
        return template

    @staticmethod
    def _role_persona(template: dict[str, Any]) -> str:
        labels = (
            ("identity", "身份"),
            ("background", "经历"),
            ("expertise", "知识与经验"),
            ("goals", "长期目标"),
            ("values_text", "价值取向"),
            ("limitations", "局限与盲区"),
            ("communication_style", "表达习惯"),
        )
        lines = [f"{label}：{template[key]}" for key, label in labels if template.get(key)]
        traits = template.get("traits") or {}
        if traits:
            names = {
                "openness": "开放性", "initiative": "主动性",
                "cooperation": "合作倾向", "conflict_sensitivity": "冲突敏感度",
            }
            rendered = "；".join(f"{names.get(key, key)} {value}/100" for key, value in traits.items())
            lines.append(f"长期倾向（是软倾向，不是行为命令）：{rendered}")
        lines.append("保持角色有限知识与独立判断；不知道的事情可以不知道，不要把角色卡当作每轮必须展示的清单。")
        return "\n".join(lines)

    def create_social_room(
        self,
        *,
        name: str,
        topic: str,
        style: str,
        agent_template_ids: Sequence[str],
        user_mode: str = "moderator",
        activity_level: int = 3,
    ) -> dict[str, Any]:
        if not name.strip():
            raise ValidationError("场景名称不能为空。")
        if user_mode not in {"moderator", "participant"}:
            raise ValidationError("未知的用户参与方式。")
        if activity_level not in {1, 2, 3, 4, 5}:
            raise ValidationError("活跃度必须在 1 到 5 之间。")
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
            snapshot = {
                key: template.get(key)
                for key in (
                    "name", "identity", "background", "expertise", "goals",
                    "values_text", "limitations", "communication_style", "traits",
                    "avatar", "color", "default_profile_id",
                )
            }
            participants.append({
                "profile_id": template["default_profile_id"],
                "agent_template_id": template["id"],
                "model_alias": template["default_profile_id"],
                "display_name": template["name"],
                "avatar": template["avatar"],
                "color": template["color"],
                "persona": self._role_persona(template),
                "role_snapshot": snapshot,
                "dynamic_state": {
                    "belief": {}, "interest": 50, "mood": "neutral",
                    "energy": 70, "confidence": 50,
                },
            })
        return self.database.create_room(
            name=name.strip(),
            topic=topic.strip(),
            style=style.strip() or "自然的面对面交谈，允许停顿、误解、合作和分歧",
            disagreement_level=2,
            participants=participants,
            conversation_mode="uncentered",
            room_type="social",
            user_mode=user_mode,
            director_mode="hybrid",
            activity_level=activity_level,
        )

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
        existing = [
            {"name": agent.get("name", ""), "identity": agent.get("identity", "")}
            for agent in (existing_agents or self.database.list_agent_templates())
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
            "traits": {
                "openness": 50,
                "initiative": 50,
                "cooperation": 50,
                "conflict_sensitivity": 50,
            },
            "avatar": "一至三个字",
            "color": "#2b7fff",
        }
        messages = [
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
        try:
            content = await self._local_complete(
                display_name="本地角色生成器",
                messages=messages,
                temperature=0.8,
                max_output_tokens=650,
                json_output=True,
            )
            draft = self._json_object(content)
        except json.JSONDecodeError as exc:
            raise ValidationError("本地角色生成器返回了无法解析的内容，请重试。") from exc
        except GatewayError as exc:
            raise ValidationError(
                "本地角色生成器不可用。请确认 Ollama 已启动且 qwen3:4b-instruct 已下载。"
            ) from exc
        required_text = (
            "name", "identity", "background", "expertise", "goals", "values_text",
            "limitations", "communication_style",
        )
        normalized = {key: str(draft.get(key, "")).strip() for key in required_text}
        if not normalized["name"] or not normalized["identity"]:
            raise ValidationError("角色草稿缺少姓名或身份，请重试。")
        traits = draft.get("traits") if isinstance(draft.get("traits"), dict) else {}
        normalized["traits"] = {
            key: max(0, min(100, int(traits.get(key, 50))))
            for key in ("openness", "initiative", "cooperation", "conflict_sensitivity")
        }
        normalized["avatar"] = str(draft.get("avatar") or normalized["name"][:1])[:3]
        color = str(draft.get("color", "#2b7fff"))
        normalized["color"] = color if re.fullmatch(r"#[0-9a-fA-F]{6}", color) else "#2b7fff"
        return normalized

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
        messages = [
            {
                "role": "system",
                "content": """你是现实社会模拟的场景扩写器。把用户的粗略设想扩写为可直接开始面对面交谈的公共背景，输出300至600字中文纯文本。

应自然交代时间地点、参与者为何在场、此前发生了什么、可确认的事实、现实利益与约束、尚不确定的信息，以及眼下需要处理的问题。每个细节都应影响参与者的判断或行动；优先写期限、权限、费用、程序、已有承诺和信息缺口。不要使用斜阳、陈设、天气、神态等无功能的文学渲染，不要写成小说、剧本、主持稿或分点报告；不要生成角色台词、心理活动和结局。不要为了戏剧性擅自加入犯罪、阴谋或极端事故。若给出已选角色，只说明他们合理在场的缘由，不替他们预设立场。所有内容都是在场者可共同获知的公共背景；暂不制造私密信息或信息差。直接从可核实的场景事实写起，只输出场景正文。""",
            },
            {
                "role": "user",
                "content": f"粗略场景设想：\n{idea}\n\n用户希望的扩写取向：{generation_control.strip() or '没有额外要求，采用适中的现实细节'}\n\n已选角色：{json.dumps(roles, ensure_ascii=False) if roles else '尚未选择'}\n\n在不虚构私密信息、不替角色预设立场的前提下落实扩写取向；它可以控制发散或保守、常见或小众、篇幅和细节密度，但不能取消现实自洽与公共背景边界。",
            },
        ]
        try:
            expanded = await self._local_complete(
                display_name="本地场景扩写器",
                messages=messages,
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

    def update_activity_level(self, room_id: str, activity_level: int) -> dict[str, Any]:
        room = self.get_room_or_raise(room_id)
        if room.get("room_type") != "social":
            raise ValidationError("只有社会模拟场景支持活跃度。")
        if activity_level not in {1, 2, 3, 4, 5}:
            raise ValidationError("活跃度必须在 1 到 5 之间。")
        updated = self.database.update_room_activity(room_id, activity_level)
        assert updated is not None
        return updated

    async def select_social_speaker(self, room_id: str) -> dict[str, Any]:
        room = self.get_room_or_raise(room_id)
        if room.get("room_type") != "social":
            raise ValidationError("这个场景不是社会模拟。")
        if self.database.has_active_turn(room_id):
            raise ValidationError("当前已有角色正在发言。")
        participants = [item for item in room["participants"] if item.get("enabled")]
        if not participants:
            raise ValidationError("场景中没有可发言角色。")
        messages = self.database.list_messages(room_id, limit=12)
        recent_ids = [message.get("sender_id") for message in messages if message.get("sender_type") == "ai"]
        ai_count = len(recent_ids)
        latest_user_id = next(
            (message["id"] for message in reversed(messages) if message.get("sender_type") == "moderator"),
            None,
        )
        cached = self._director_cache.get(room_id)
        should_analyze = (
            cached is None
            or cached.get("latest_user_id") != latest_user_id
            or ai_count - int(cached.get("ai_count", 0)) >= 3
        )
        analysis_source = "cached_hybrid"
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
                {"speaker": item["sender_name"], "type": item["sender_type"], "content": item["content"]}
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
                    "content": f"现实场景：{room.get('topic', '')}\n现场气氛：{room.get('style', '')}\n角色：{json.dumps(role_context, ensure_ascii=False, separators=(',', ':'))}\n近期现场发言：{json.dumps(public_transcript, ensure_ascii=False, separators=(',', ':'))}",
                },
            ]
            try:
                content = await self._local_complete(
                    display_name="本地混合 Director",
                    messages=prompt,
                    temperature=0.25,
                    max_output_tokens=420,
                    json_output=True,
                )
                raw = self._json_object(content)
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
                    "attention": [str(item).strip()[:80] for item in raw.get("attention", [])[:3]]
                    if isinstance(raw.get("attention"), list) else [],
                    "tension": max(0.0, min(1.0, float(raw.get("tension", 0.5)))),
                    "speaker_scores": speaker_scores,
                    "reason": str(raw.get("reason", "")).strip()[:240],
                    "latest_user_id": latest_user_id,
                    "ai_count": ai_count,
                }
                self._director_cache[room_id] = analysis
                cached = analysis
                analysis_source = "hybrid"
            except (GatewayError, json.JSONDecodeError, TypeError, ValueError):
                analysis_source = "rules_fallback"
                if cached is None:
                    cached = {}
        model_scores = cached.get("speaker_scores", {}) if cached else {}
        consecutive = 0
        if recent_ids:
            for sender_id in reversed(recent_ids):
                if sender_id == recent_ids[-1]:
                    consecutive += 1
                else:
                    break
        scored: list[tuple[float, dict[str, Any], list[str]]] = []
        for participant in participants:
            snapshot = participant.get("role_snapshot") or {}
            traits = snapshot.get("traits") or {}
            state = participant.get("dynamic_state") or {}
            initiative = float(traits.get("initiative", 50))
            energy = float(state.get("energy", 70))
            score = 0.7 + initiative / 100 + energy / 180
            reasons = ["当前可参与"]
            if participant["id"] in model_scores:
                social_fit = float(model_scores[participant["id"]])
                score *= 0.65 + social_fit * 0.8
                if social_fit >= 0.7:
                    reasons.append("与当前情景关联较强")
            turns_ago = None
            for index, sender_id in enumerate(reversed(recent_ids), start=1):
                if sender_id == participant["id"]:
                    turns_ago = index
                    break
            if turns_ago is None:
                score += 1.1
                reasons.append("近期尚未发言")
            elif turns_ago == 1:
                score *= 0.18 if len(participants) > 1 else 1.0
                reasons.append("刚刚发言，机会降低")
                if consecutive >= 2:
                    score *= 0.1
            elif turns_ago >= len(participants):
                score += 0.65
                reasons.append("已经等待数轮")
            seed = f"{room_id}:{len(messages)}:{participant['id']}".encode("utf-8")
            jitter = int.from_bytes(hashlib.sha256(seed).digest()[:2], "big") / 65535
            score *= 0.85 + jitter * 0.3
            scored.append((score, participant, reasons))
        scored.sort(key=lambda item: item[0], reverse=True)
        _, participant, reasons = scored[0]
        return {
            "participant": self._public_participant(participant),
            "reason": "；".join(reasons),
            "activity_level": int(room.get("activity_level", 3)),
            "director_source": analysis_source,
            "situation": str((cached or {}).get("situation", "")),
            "attention": (cached or {}).get("attention", []),
            "tension": (cached or {}).get("tension"),
        }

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
        if room.get("room_type") == "social":
            sender_name = "我" if room.get("user_mode") == "participant" else "调节者"
        message = self.database.add_message(
            room_id=room_id,
            sender_type="moderator",
            sender_name=sender_name,
            content=content,
            reply_to_id=reply_to_id,
            metadata={"mention_ids": [participant["id"] for participant in mentions]},
        )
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
        self.get_room_or_raise(room_id)
        if not name.strip():
            raise ValidationError("群聊名称不能为空。")
        if disagreement_level not in {1, 2, 3, 4}:
            raise ValidationError("分歧强度必须在 1 到 4 之间。")
        if conversation_mode not in self.CONVERSATION_MODES:
            raise ValidationError("未知的对话模式。")
        if participants is not None:
            existing_ids = {
                participant["id"]
                for participant in self.get_room_or_raise(room_id)["participants"]
            }
            for participant in participants:
                if participant.get("id") not in existing_ids:
                    raise ValidationError("参与者不属于当前群聊。")
                if not str(participant.get("display_name", "")).strip():
                    raise ValidationError("参与者名称不能为空。")
            names = [
                str(participant["display_name"]).strip().casefold()
                for participant in participants
            ]
            if len(names) != len(set(names)):
                raise ValidationError("同一群聊中的参与者名称不能重复。")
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

    def _summary_cut_count(self, messages: Sequence[dict[str, Any]]) -> int:
        if len(messages) <= 4:
            return 0
        character_count = sum(len(str(message.get("content", ""))) for message in messages)
        over_message_limit = len(messages) > self.config.context_summary_trigger_messages
        over_character_limit = character_count > self.config.context_summary_trigger_chars
        if not over_message_limit and not over_character_limit:
            return 0

        cut_count = max(0, len(messages) - self.config.context_recent_messages)
        if over_character_limit:
            cut_count = max(cut_count, len(messages) // 2)
        return min(cut_count, len(messages) - 4)

    async def _prepare_context(
        self,
        *,
        room: dict[str, Any],
        participant: dict[str, Any],
        conversation_activity: str,
    ) -> tuple[str, list[dict[str, Any]], bool]:
        summary = self.database.get_context_summary(room["id"])
        covered_message_id = summary.get("covered_through_message_id") if summary else None
        messages = self.database.list_messages_after(room["id"], covered_message_id)
        cut_count = self._summary_cut_count(messages)
        summary_updated = False

        if cut_count:
            messages_to_compress = messages[:cut_count]
            summary_prompt = build_summary_messages(
                room=room,
                previous_summary=summary.get("content", "") if summary else "",
                messages=messages_to_compress,
                conversation_activity=conversation_activity,
            )
            chunks: list[str] = []
            usage: dict[str, int | None] = {}
            try:
                async for event in self.gateway.stream(
                    participant,
                    summary_prompt,
                    max_output_tokens=self.config.context_summary_max_tokens,
                ):
                    if event.text:
                        chunks.append(event.text)
                    if event.usage:
                        usage.update(event.usage)
                content = "".join(chunks).strip()
                if content:
                    summary = self.database.upsert_context_summary(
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

        if len(messages) > self.config.max_context_messages:
            messages = messages[-self.config.max_context_messages :]
        return (summary.get("content", "") if summary else "", messages, summary_updated)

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
        ai_count = sum(message["sender_type"] == "ai" for message in initial_messages)
        initial_direction = self.database.get_moderator_boundary_message(
            room_id, latest=True
        )
        first_direction = self.database.get_moderator_boundary_message(
            room_id, latest=False
        )
        mode_topic = str(room.get("topic", "")).strip()
        if not mode_topic and first_direction:
            mode_topic = first_direction["content"]
        conversation_mode = str(room.get("conversation_mode", "centered"))
        if conversation_mode not in self.CONVERSATION_MODES:
            conversation_mode = "centered"
        latest_message = initial_messages[-1] if initial_messages else None
        conversation_activity = resolve_conversation_activity(
            topic=mode_topic,
            style=str(room.get("style", "")),
            moderator_direction=(initial_direction or {}).get("content", ""),
            latest_message=(latest_message or {}).get("content", ""),
        )
        dialogue_act = (
            "自由参与"
            if conversation_mode == "uncentered"
            else choose_dialogue_act(
                room_id, participant_id, ai_count, conversation_activity
            )
        )
        turn = self.database.create_turn(
            room_id=room_id,
            target_participant_id=participant_id,
            source_message_id=source_message["id"] if source_message else None,
            temporary_style=temporary_style,
            dialogue_act=dialogue_act,
        )
        started = time.perf_counter()
        chunks: list[str] = []
        usage: dict[str, int | None] = {}
        actual_model: str | None = None
        yield {
            "type": "start",
            "turn_id": turn["id"],
            "participant": self._public_participant(participant),
            "dialogue_act": dialogue_act,
            "conversation_mode": conversation_mode,
            "conversation_activity": conversation_activity,
        }
        try:
            prompt_room = dict(room)
            first_moderator_message = self.database.get_moderator_boundary_message(
                room_id, latest=False
            )
            moderator_direction = self.database.get_moderator_boundary_message(
                room_id, latest=True
            )
            if not str(prompt_room.get("topic", "")).strip() and first_moderator_message:
                prompt_room["topic"] = first_moderator_message["content"]
            context_summary, messages, summary_updated = await self._prepare_context(
                room=prompt_room,
                participant=participant,
                conversation_activity=conversation_activity,
            )
            yield {
                "type": "context",
                "summary_updated": summary_updated,
                "has_summary": bool(context_summary),
                "recent_message_count": len(messages),
            }
            prompt = build_model_messages(
                room=prompt_room,
                participant=participant,
                messages=messages,
                source_message=source_message,
                context_summary=context_summary,
                moderator_direction=moderator_direction,
                conversation_mode=conversation_mode,
                conversation_activity=conversation_activity,
                latest_message=latest_message,
                dialogue_act=dialogue_act,
                temporary_style=temporary_style,
            )
            async for event in self.gateway.stream(participant, prompt):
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
                    "dialogue_act": dialogue_act,
                    "conversation_mode": conversation_mode,
                    "conversation_activity": conversation_activity,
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
