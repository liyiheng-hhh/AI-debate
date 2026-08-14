from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True, slots=True)
class ModelConfig:
    alias: str
    display_name: str
    provider: str
    model: str
    base_url: str
    api_key_env: str
    timeout_seconds: float = 300.0
    max_output_tokens: int = 700
    temperature: float | None = None
    stream_usage: bool = False
    avatar: str = "AI"
    color: str = "#687386"
    persona: str = "保持独立判断，清楚表达观点。"

    @property
    def api_key(self) -> str:
        return os.getenv(self.api_key_env, "").strip()


@dataclass(frozen=True, slots=True)
class AppConfig:
    host: str
    port: int
    database_path: Path
    max_context_messages: int
    default_room_name: str
    default_room_topic: str
    models: dict[str, ModelConfig]
    context_recent_messages: int = 10
    context_summary_trigger_messages: int = 20
    context_summary_trigger_chars: int = 8_000
    context_summary_max_tokens: int = 600


def _resolve_path(value: str, root: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else root / path


def _model_config(alias: str, raw: dict[str, Any]) -> ModelConfig:
    temperature = raw.get("temperature")
    return ModelConfig(
        alias=alias,
        display_name=str(raw.get("display_name", alias)),
        provider=str(raw.get("provider", alias)),
        model=str(raw["model"]),
        base_url=str(raw["base_url"]).rstrip("/"),
        api_key_env=str(raw["api_key_env"]),
        timeout_seconds=float(raw.get("timeout_seconds", 300)),
        max_output_tokens=int(raw.get("max_output_tokens", 700)),
        temperature=float(temperature) if temperature is not None else None,
        stream_usage=bool(raw.get("stream_usage", False)),
        avatar=str(raw.get("avatar", alias[:2].upper())),
        color=str(raw.get("color", "#687386")),
        persona=str(raw.get("persona", "保持独立判断，清楚表达观点。")),
    )


def load_config(config_path: Path | str | None = None) -> AppConfig:
    root = PROJECT_ROOT
    load_dotenv(root / ".env")
    path = Path(config_path) if config_path else root / "config.toml"
    if not path.is_absolute():
        path = root / path
    with path.open("rb") as handle:
        raw = tomllib.load(handle)

    app = raw.get("app", {})
    models = {
        alias: _model_config(alias, model_raw)
        for alias, model_raw in raw.get("models", {}).items()
    }
    if not models:
        raise ValueError("config.toml 至少需要配置一个模型。")

    return AppConfig(
        host=str(app.get("host", "127.0.0.1")),
        port=int(app.get("port", 8765)),
        database_path=_resolve_path(
            str(app.get("database_path", "data/debate.db")), root
        ),
        max_context_messages=int(app.get("max_context_messages", 48)),
        default_room_name=str(app.get("default_room_name", "新群聊")),
        default_room_topic=str(
            app.get("default_room_topic", "提出一个议题，点名任意 AI 开始讨论。")
        ),
        models=models,
        context_recent_messages=int(app.get("context_recent_messages", 10)),
        context_summary_trigger_messages=int(
            app.get("context_summary_trigger_messages", 20)
        ),
        context_summary_trigger_chars=int(
            app.get("context_summary_trigger_chars", 8_000)
        ),
        context_summary_max_tokens=int(app.get("context_summary_max_tokens", 600)),
    )
