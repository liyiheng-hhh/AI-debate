from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, AsyncIterator

from openai import AsyncOpenAI

from .config import AppConfig


@dataclass(slots=True)
class StreamEvent:
    text: str = ""
    usage: dict[str, int | None] | None = None
    model: str | None = None


class GatewayError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.user_message = message


def parse_json_object(content: str) -> dict[str, Any]:
    cleaned = content.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE)
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise json.JSONDecodeError("expected object", cleaned, 0)
    return parsed


class ModelGateway:
    def __init__(self, config: AppConfig):
        self.config = config

    def _connection(self, participant: dict[str, Any]) -> dict[str, Any]:
        alias = participant.get("legacy_alias") or participant.get("model_alias")
        legacy = self.config.models.get(alias)
        base_url = participant.get("base_url") or (legacy.base_url if legacy else "")
        model_name = participant.get("model_name") or (legacy.model if legacy else "")
        api_key = str(participant.get("api_key") or (legacy.api_key if legacy else "")).strip()
        display_name = participant.get("display_name") or (legacy.display_name if legacy else "AI")
        if not base_url or not model_name:
            raise GatewayError("invalid_profile", f"{display_name} 的 API 地址或模型 ID 未配置。")
        is_local = any(host in base_url.lower() for host in ("localhost", "127.0.0.1", "0.0.0.0"))
        if not api_key and not is_local:
            env_hint = f"（也可设置 {legacy.api_key_env}）" if legacy else ""
            raise GatewayError(
                "missing_api_key",
                f"{display_name} 尚未填写 API Key{env_hint}。请在群聊设置的 AI 配置中填写。",
            )
        return {
            "display_name": display_name,
            "base_url": str(base_url).rstrip("/"),
            "model_name": model_name,
            "api_key": api_key or "local-no-key",
            "timeout_seconds": legacy.timeout_seconds if legacy else 600.0,
            "temperature": participant.get("temperature"),
            "max_output_tokens": participant.get("max_output_tokens") or (legacy.max_output_tokens if legacy else 700),
            "stream_usage": legacy.stream_usage if legacy else False,
        }

    async def stream(
        self,
        participant: dict[str, Any],
        messages: list[dict[str, str]],
        *,
        max_output_tokens: int | None = None,
    ) -> AsyncIterator[StreamEvent]:
        connection = self._connection(participant)
        request: dict[str, Any] = {
            "model": connection["model_name"],
            "messages": messages,
            "stream": True,
            "max_tokens": max_output_tokens or connection["max_output_tokens"],
        }
        if connection["temperature"] is not None:
            request["temperature"] = connection["temperature"]
        if connection["stream_usage"]:
            request["stream_options"] = {"include_usage": True}

        try:
            async with AsyncOpenAI(
                api_key=connection["api_key"],
                base_url=connection["base_url"],
                timeout=connection["timeout_seconds"],
                max_retries=2,
            ) as client:
                response = await client.chat.completions.create(**request)
                async for chunk in response:
                    usage = None
                    if chunk.usage is not None:
                        usage = {
                            "prompt_tokens": getattr(chunk.usage, "prompt_tokens", None),
                            "completion_tokens": getattr(chunk.usage, "completion_tokens", None),
                            "total_tokens": getattr(chunk.usage, "total_tokens", None),
                        }
                    text = ""
                    if chunk.choices:
                        text = chunk.choices[0].delta.content or ""
                    if text or usage:
                        yield StreamEvent(text=text, usage=usage, model=chunk.model)
        except GatewayError:
            raise
        except Exception as exc:
            status_code = getattr(exc, "status_code", None)
            if status_code == 401:
                message = f"{connection['display_name']} API 鉴权失败，请检查 API Key。"
                code = "authentication"
            elif status_code == 402:
                message = f"{connection['display_name']} API 余额不足。"
                code = "insufficient_balance"
            elif status_code == 429:
                message = f"{connection['display_name']} API 当前限流，请稍后重试。"
                code = "rate_limit"
            elif status_code and status_code >= 500:
                message = f"{connection['display_name']} 服务暂时不可用，请稍后重试。"
                code = "provider_error"
            else:
                message = f"调用 {connection['display_name']} 失败：{str(exc)[:240]}"
                code = "request_failed"
            raise GatewayError(code, message) from exc

    async def complete(
        self,
        participant: dict[str, Any],
        messages: list[dict[str, str]],
        *,
        max_output_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> str:
        connection = self._connection(participant)
        request: dict[str, Any] = {
            "model": connection["model_name"],
            "messages": messages,
            "stream": False,
            "max_tokens": max_output_tokens or connection["max_output_tokens"],
        }
        if connection["temperature"] is not None:
            request["temperature"] = connection["temperature"]
        if response_format is not None:
            request["response_format"] = response_format
        try:
            async with AsyncOpenAI(
                api_key=connection["api_key"],
                base_url=connection["base_url"],
                timeout=connection["timeout_seconds"],
                max_retries=1,
            ) as client:
                response = await client.chat.completions.create(**request)
                return (response.choices[0].message.content or "").strip()
        except Exception as exc:
            raise GatewayError(
                "request_failed",
                f"调用 {connection['display_name']} 失败：{str(exc)[:240]}",
            ) from exc

    async def close(self) -> None:
        return None
