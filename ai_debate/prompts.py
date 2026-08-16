"""Compatibility re-export; prompts live in `ai_debate.dialogue.prompts`."""

from .dialogue.prompts import *  # noqa: F403
from .dialogue.prompts import (  # noqa: F401
    TEMPORARY_STYLES,
    build_model_messages,
    build_scene_expand_messages,
    build_summary_messages,
)
