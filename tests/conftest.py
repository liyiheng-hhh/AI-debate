from __future__ import annotations

from pathlib import Path

import pytest

from ai_debate.config import AppConfig, ModelConfig


@pytest.fixture
def app_config(tmp_path: Path) -> AppConfig:
    models = {
        "grok": ModelConfig(
            alias="grok",
            display_name="Grok",
            provider="xai",
            model="grok-test",
            base_url="https://example.invalid/v1",
            api_key_env="TEST_XAI_API_KEY",
            avatar="G",
            color="#7755ee",
            persona="大胆但讲理。",
        ),
        "deepseek": ModelConfig(
            alias="deepseek",
            display_name="DeepSeek",
            provider="deepseek",
            model="deepseek-test",
            base_url="https://example.invalid",
            api_key_env="TEST_DEEPSEEK_API_KEY",
            avatar="D",
            color="#119977",
            persona="重视证据。",
        ),
    }
    return AppConfig(
        host="127.0.0.1",
        port=8765,
        database_path=tmp_path / "test.db",
        max_context_messages=48,
        default_room_name="测试朝堂",
        default_room_topic="测试议题",
        models=models,
    )

