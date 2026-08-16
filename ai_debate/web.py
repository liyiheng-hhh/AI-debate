from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from .config import AppConfig, PROJECT_ROOT, load_config
from .database import Database
from .llms import ModelGateway
from .service import DiscussionService, NotFoundError, ValidationError


class RoomCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    topic: str = Field(default="", max_length=10_000)
    style: str = Field(default="自然、坦率、像三个人真实交谈", max_length=2_000)
    conversation_mode: str = Field(default="centered", pattern=r"^(centered|uncentered)$")
    disagreement_level: int = Field(default=2, ge=1, le=4)
    profile_ids: list[str] | None = None


class SocialRoomCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    topic: str = Field(default="", max_length=10_000)
    style: str = Field(default="自然交流，允许沉默、误解、合作和分歧", max_length=2_000)
    user_mode: str = Field(default="moderator", pattern=r"^(moderator|participant)$")
    activity_level: int = Field(default=3, ge=1, le=5)
    agent_template_ids: list[str] = Field(min_length=1, max_length=24)


class AgentDraftCreate(BaseModel):
    idea: str = Field(min_length=1, max_length=4_000)
    generation_control: str = Field(default="", max_length=2_000)


class SceneExpandCreate(BaseModel):
    idea: str = Field(min_length=1, max_length=10_000)
    generation_control: str = Field(default="", max_length=2_000)
    agent_template_ids: list[str] = Field(default_factory=list, max_length=24)


class ActivityUpdate(BaseModel):
    activity_level: int = Field(ge=1, le=5)


class AgentTraits(BaseModel):
    openness: int = Field(default=50, ge=0, le=100)
    initiative: int = Field(default=50, ge=0, le=100)
    cooperation: int = Field(default=50, ge=0, le=100)
    conflict_sensitivity: int = Field(default=50, ge=0, le=100)


class AgentTemplateCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    default_profile_id: str
    identity: str = Field(default="", max_length=2_000)
    background: str = Field(default="", max_length=4_000)
    expertise: str = Field(default="", max_length=2_000)
    goals: str = Field(default="", max_length=2_000)
    values_text: str = Field(default="", max_length=2_000)
    limitations: str = Field(default="", max_length=2_000)
    communication_style: str = Field(default="", max_length=2_000)
    traits: AgentTraits = Field(default_factory=AgentTraits)
    avatar: str = Field(default="角", max_length=3)
    color: str = Field(default="#2b7fff", pattern=r"^#[0-9a-fA-F]{6}$")


class AIProfileCreate(BaseModel):
    display_name: str = Field(min_length=1, max_length=40)
    provider: str = Field(default="openai-compatible", max_length=40)
    model_name: str = Field(min_length=1, max_length=200)
    base_url: str = Field(min_length=8, max_length=1000)
    api_key: str = Field(default="", max_length=4000)
    avatar: str = Field(default="AI", max_length=3)
    color: str = Field(default="#2b7fff", pattern=r"^#[0-9a-fA-F]{6}$")
    persona: str = Field(default="保持独立判断，清楚表达观点。", max_length=4000)
    temperature: float | None = Field(default=0.7, ge=0, le=2)
    max_output_tokens: int = Field(default=700, ge=64, le=128_000)


class AIProfileUpdate(AIProfileCreate):
    api_key: str | None = Field(default=None, max_length=4000)


class ParticipantAttach(BaseModel):
    profile_id: str


class ParticipantUpdate(BaseModel):
    id: str
    display_name: str = Field(min_length=1, max_length=40)
    persona: str = Field(max_length=4_000)
    enabled: bool = True
    profile_id: str | None = None


class RoomUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    topic: str = Field(default="", max_length=10_000)
    style: str = Field(default="自然、坦率、像三个人真实交谈", max_length=2_000)
    conversation_mode: str = Field(default="centered", pattern=r"^(centered|uncentered)$")
    disagreement_level: int = Field(default=2, ge=1, le=4)
    participants: list[ParticipantUpdate] | None = None


class ModeratorMessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=20_000)
    reply_to_id: str | None = None


class TurnCreate(BaseModel):
    participant_id: str
    focus_message_id: str | None = None
    # 兼容旧前端，但不再把旧字段当作明确聚焦指令，避免缓存脚本自动引用最后一句。
    source_message_id: str | None = None
    temporary_style: str = Field(default="natural", max_length=500)


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ValidationError):
        return HTTPException(status_code=400, detail=str(exc))
    return HTTPException(status_code=500, detail="服务器内部错误。")


def create_app(
    config: AppConfig | None = None,
    *,
    database: Database | None = None,
    gateway: ModelGateway | None = None,
) -> FastAPI:
    settings = config or load_config()
    db = database or Database(settings.database_path)
    model_gateway = gateway or ModelGateway(settings)
    service = DiscussionService(settings, db, model_gateway)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db.initialize()
        db.bootstrap_profiles(settings)
        service.ensure_default_room()
        app.state.service = service
        yield
        await service.close()

    app = FastAPI(
        title="AI Group Chat",
        description="支持自定义模型与单步发言控制的多 AI 群聊平台",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.service = service

    @app.middleware("http")
    async def prevent_stale_frontend_assets(request: Request, call_next):
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store, max-age=0"
        return response

    static_dir = PROJECT_ROOT / "ai_debate" / "static"
    templates_dir = PROJECT_ROOT / "ai_debate" / "templates"
    app.mount("/static", StaticFiles(directory=static_dir), name="static")
    templates = Jinja2Templates(directory=templates_dir)

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={"app_name": "AI 群聊"},
        )

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/profiles")
    async def profiles() -> list[dict[str, Any]]:
        return service.list_profiles()

    @app.post("/api/profiles", status_code=201)
    async def create_profile(payload: AIProfileCreate) -> dict[str, Any]:
        try:
            return service.create_profile(**payload.model_dump())
        except ValidationError as exc:
            raise _http_error(exc) from exc

    @app.get("/api/agents")
    async def list_agents() -> list[dict[str, Any]]:
        return service.list_agent_templates()

    @app.post("/api/agents", status_code=201)
    async def create_agent(payload: AgentTemplateCreate) -> dict[str, Any]:
        try:
            values = payload.model_dump()
            values["traits"] = payload.traits.model_dump()
            return service.create_agent_template(**values)
        except (NotFoundError, ValidationError) as exc:
            raise _http_error(exc) from exc

    @app.post("/api/agents/generate")
    async def generate_agent_draft(payload: AgentDraftCreate) -> dict[str, Any]:
        try:
            return await service.generate_agent_draft(**payload.model_dump())
        except (NotFoundError, ValidationError) as exc:
            raise _http_error(exc) from exc

    @app.put("/api/agents/{agent_id}")
    async def update_agent(agent_id: str, payload: AgentTemplateCreate) -> dict[str, Any]:
        try:
            values = payload.model_dump()
            values["traits"] = payload.traits.model_dump()
            return service.update_agent_template(agent_id, **values)
        except (NotFoundError, ValidationError) as exc:
            raise _http_error(exc) from exc

    @app.put("/api/profiles/{profile_id}")
    async def update_profile(profile_id: str, payload: AIProfileUpdate) -> dict[str, Any]:
        try:
            return service.update_profile(profile_id, **payload.model_dump())
        except (NotFoundError, ValidationError) as exc:
            raise _http_error(exc) from exc

    @app.post("/api/rooms/{room_id}/participants", status_code=201)
    async def attach_participant(room_id: str, payload: ParticipantAttach) -> dict[str, Any]:
        try:
            return service.attach_profile(room_id, payload.profile_id)
        except (NotFoundError, ValidationError) as exc:
            raise _http_error(exc) from exc

    @app.get("/api/rooms")
    async def list_rooms() -> list[dict[str, Any]]:
        return db.list_rooms()

    @app.get("/api/test-scenes")
    async def list_test_scenes() -> list[dict[str, Any]]:
        from .scenes.runtime import list_catalog
        return list_catalog()

    @app.get("/api/test-runs")
    async def list_test_runs() -> list[dict[str, Any]]:
        from .scenes.runtime import list_runs
        return list_runs(service)

    @app.post("/api/test-scenes/{case_id}/runs", status_code=201)
    async def start_test_run(case_id: str) -> dict[str, Any]:
        from .scenes.runtime import start_run
        try:
            return await start_run(service, case_id)
        except (NotFoundError, ValidationError) as exc:
            raise _http_error(exc) from exc

    @app.post("/api/test-scenes/{case_id}/runs/stream")
    async def start_test_run_stream(case_id: str) -> StreamingResponse:
        from .scenes.runtime import stream_start_run

        async def events() -> AsyncIterator[str]:
            try:
                async for event in stream_start_run(service, case_id):
                    yield json.dumps(event, ensure_ascii=False) + "\n"
            except ValidationError as exc:
                yield json.dumps({"type": "error", "message": str(exc)}, ensure_ascii=False) + "\n"
            except Exception as exc:
                yield json.dumps(
                    {"type": "error", "message": f"创建测试场景失败：{str(exc)[:240]}"},
                    ensure_ascii=False,
                ) + "\n"

        return StreamingResponse(
            events(),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/test-runs/{room_id}/save")
    async def save_test_run(room_id: str) -> dict[str, Any]:
        from .scenes.runtime import save_run
        try:
            return save_run(service, room_id)
        except (NotFoundError, ValidationError) as exc:
            raise _http_error(exc) from exc

    @app.post("/api/rooms", status_code=201)
    async def create_room(payload: RoomCreate) -> dict[str, Any]:
        try:
            return service.create_room(**payload.model_dump())
        except (NotFoundError, ValidationError) as exc:
            raise _http_error(exc) from exc

    @app.post("/api/social-rooms", status_code=201)
    async def create_social_room(payload: SocialRoomCreate) -> dict[str, Any]:
        try:
            return await service.create_social_room(**payload.model_dump())
        except (NotFoundError, ValidationError) as exc:
            raise _http_error(exc) from exc

    @app.post("/api/social-rooms/stream")
    async def create_social_room_stream(payload: SocialRoomCreate) -> StreamingResponse:
        async def events() -> AsyncIterator[str]:
            try:
                async for event in service.stream_create_social_room(**payload.model_dump()):
                    yield json.dumps(event, ensure_ascii=False) + "\n"
            except ValidationError as exc:
                yield json.dumps({"type": "error", "message": str(exc)}, ensure_ascii=False) + "\n"
            except Exception as exc:
                yield json.dumps(
                    {"type": "error", "message": f"创建场景失败：{str(exc)[:240]}"},
                    ensure_ascii=False,
                ) + "\n"

        return StreamingResponse(
            events(),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/social-scenes/expand")
    async def expand_social_scene(payload: SceneExpandCreate) -> dict[str, str]:
        try:
            return await service.expand_social_scene(**payload.model_dump())
        except (NotFoundError, ValidationError) as exc:
            raise _http_error(exc) from exc

    @app.put("/api/social-rooms/{room_id}/activity")
    async def update_social_activity(room_id: str, payload: ActivityUpdate) -> dict[str, Any]:
        try:
            return service.update_activity_level(room_id, payload.activity_level)
        except (NotFoundError, ValidationError) as exc:
            raise _http_error(exc) from exc

    @app.post("/api/social-rooms/{room_id}/director/next")
    async def next_social_speaker(room_id: str) -> dict[str, Any]:
        try:
            return await service.select_social_speaker(room_id)
        except (NotFoundError, ValidationError) as exc:
            raise _http_error(exc) from exc

    @app.get("/api/rooms/{room_id}")
    async def get_room(room_id: str) -> dict[str, Any]:
        try:
            return service.room_payload(room_id)
        except (NotFoundError, ValidationError) as exc:
            raise _http_error(exc) from exc

    @app.delete("/api/rooms/{room_id}")
    async def delete_room(room_id: str) -> dict[str, Any]:
        try:
            return service.discard_room(room_id)
        except (NotFoundError, ValidationError) as exc:
            raise _http_error(exc) from exc

    @app.put("/api/rooms/{room_id}")
    async def update_room(room_id: str, payload: RoomUpdate) -> dict[str, Any]:
        try:
            values = payload.model_dump()
            values["participants"] = (
                [participant.model_dump() for participant in payload.participants]
                if payload.participants is not None
                else None
            )
            return service.update_room(room_id, **values)
        except (NotFoundError, ValidationError) as exc:
            raise _http_error(exc) from exc

    @app.post("/api/rooms/{room_id}/messages", status_code=201)
    async def add_message(
        room_id: str, payload: ModeratorMessageCreate
    ) -> dict[str, Any]:
        try:
            message, mentions = service.add_moderator_message(
                room_id,
                content=payload.content,
                reply_to_id=payload.reply_to_id,
            )
            room = service.get_room_or_raise(room_id)
            await service.remember_utterance(room, message)
            return {
                "message": message,
                "mentions": [
                    {
                        "id": participant["id"],
                        "display_name": participant["display_name"],
                    }
                    for participant in mentions
                ],
            }
        except (NotFoundError, ValidationError) as exc:
            raise _http_error(exc) from exc

    @app.post("/api/rooms/{room_id}/turns/stream")
    async def stream_turn(room_id: str, payload: TurnCreate) -> StreamingResponse:
        try:
            service.validate_turn_request(
                room_id, payload.participant_id, payload.focus_message_id
            )
        except (NotFoundError, ValidationError) as exc:
            raise _http_error(exc) from exc

        async def events() -> AsyncIterator[str]:
            async for event in service.stream_turn(
                room_id,
                participant_id=payload.participant_id,
                source_message_id=payload.focus_message_id,
                temporary_style=payload.temporary_style,
            ):
                yield json.dumps(event, ensure_ascii=False) + "\n"

        return StreamingResponse(
            events(),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/rooms/{room_id}/export.md")
    async def export_room(room_id: str) -> PlainTextResponse:
        markdown = db.export_room_markdown(room_id)
        if markdown is None:
            raise HTTPException(status_code=404, detail="群聊不存在。")
        return PlainTextResponse(
            markdown,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="ai-debate-{room_id}.md"'
            },
        )

    return app
