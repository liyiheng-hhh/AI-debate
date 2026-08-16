from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import Any

from ..agents.models import public_participant
from .perception import SceneSituation


def select(
    *,
    room: dict[str, Any],
    participants: Sequence[dict[str, Any]],
    messages: Sequence[dict[str, Any]],
    observation: SceneSituation,
) -> dict[str, Any]:
    recent_ids = [
        message.get("sender_id")
        for message in messages
        if message.get("sender_type") == "ai"
    ]
    consecutive = 0
    if recent_ids:
        for sender_id in reversed(recent_ids):
            if sender_id == recent_ids[-1]:
                consecutive += 1
            else:
                break
    model_scores = observation.speaker_scores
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
        seed = f"{room['id']}:{len(messages)}:{participant['id']}".encode("utf-8")
        jitter = int.from_bytes(hashlib.sha256(seed).digest()[:2], "big") / 65535
        score *= 0.85 + jitter * 0.3
        scored.append((score, participant, reasons))
    scored.sort(key=lambda item: item[0], reverse=True)
    _, participant, reasons = scored[0]
    return {
        "participant": public_participant(participant),
        "reason": "；".join(reasons),
        "activity_level": int(room.get("activity_level", 3)),
        "director_source": observation.source,
        "situation": observation.situation,
        "attention": observation.attention,
        "tension": observation.tension,
    }
