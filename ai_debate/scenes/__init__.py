"""Test-scene catalog and live social-scene helpers."""

from __future__ import annotations

from typing import Any

LIVE_SCENE_TYPES = {"social", "test"}


def is_live_scene(room: dict[str, Any] | None) -> bool:
    return bool(room) and room.get("room_type") in LIVE_SCENE_TYPES
