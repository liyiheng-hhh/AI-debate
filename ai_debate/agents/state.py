from __future__ import annotations

from typing import Any

from .models import initial_dynamic_state


def _clamp(value: float) -> int:
    return max(0, min(100, int(round(value))))


def _mood_from_tension(tension: float) -> str:
    if tension < 0.3:
        return "calm"
    if tension < 0.6:
        return "neutral"
    if tension < 0.8:
        return "tense"
    return "strained"


def update(
    current: dict[str, Any] | None,
    observation: Any,
    *,
    participant_id: str,
    just_spoke: bool = False,
) -> dict[str, Any]:
    state = {**initial_dynamic_state(), **(current or {})}
    belief = dict(state.get("belief") or {})
    if observation is not None:
        score = float(observation.speaker_scores.get(participant_id, 0.5))
        target_interest = 30 + score * 70
        state["interest"] = _clamp(float(state.get("interest", 50)) * 0.7 + target_interest * 0.3)
        tension = 0.5 if observation.tension is None else float(observation.tension)
        state["mood"] = _mood_from_tension(tension)
        for topic in observation.attention[:3]:
            previous = float(belief.get(topic, 0.5))
            belief[topic] = round(previous * 0.6 + tension * 0.4, 3)
        extra = [key for key in belief if key not in observation.attention]
        for key in extra[max(0, 6 - len(observation.attention)):]:
            belief.pop(key, None)
        state["belief"] = belief
    if just_spoke:
        state["energy"] = _clamp(float(state.get("energy", 70)) - 8)
        state["confidence"] = _clamp(float(state.get("confidence", 50)) + 3)
    elif observation is not None:
        state["energy"] = _clamp(float(state.get("energy", 70)) + 1)
    return state
