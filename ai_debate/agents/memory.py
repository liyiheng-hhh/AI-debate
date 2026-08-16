from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from .importance import DEFAULT_IMPORTANCE
from .models import MEMORY_ROLE_FIELDS
from .reflection import this_round_reflections

RETRIEVE_K = 5
RECENCY_DECAY = 0.995
SELF_KIND = "self"
SCENE_KIND = "scene"
CORE_KINDS = frozenset({SELF_KIND, SCENE_KIND})


def _parse_time(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def recency_score(last_accessed_at: Any, *, now: datetime | None = None) -> float:
    accessed = _parse_time(last_accessed_at)
    if accessed is None:
        return 1.0
    current = now or datetime.now(UTC)
    hours = max(0.0, (current - accessed).total_seconds() / 3600.0)
    return RECENCY_DECAY ** hours


def memory_score(record: dict[str, Any], *, now: datetime | None = None) -> float:
    importance = record.get("importance", DEFAULT_IMPORTANCE)
    try:
        poignancy = max(1, min(10, int(importance)))
    except (TypeError, ValueError):
        poignancy = DEFAULT_IMPORTANCE
    return recency_score(record.get("last_accessed_at"), now=now) + poignancy / 10.0


def rank_memories(
    records: Sequence[dict[str, Any]],
    *,
    latest_actor_id: str | None = None,
    now: datetime | None = None,
    k: int = RETRIEVE_K,
) -> list[dict[str, Any]]:
    if k <= 0 or not records:
        return []
    current = now or datetime.now(UTC)

    def sort_key(record: dict[str, Any]) -> tuple[float, str]:
        created = str(record.get("created_at") or "")
        return (memory_score(record, now=current), created)

    related: list[dict[str, Any]] = []
    others: list[dict[str, Any]] = []
    actor = str(latest_actor_id or "").strip()
    for record in records:
        sources = [str(item) for item in (record.get("source_participant_ids") or [])]
        if actor and actor in sources:
            related.append(record)
        else:
            others.append(record)
    related.sort(key=sort_key, reverse=True)
    others.sort(key=sort_key, reverse=True)
    picked = related[:k]
    if len(picked) < k:
        picked.extend(others[: k - len(picked)])
    return picked


def format_decision_memories(records: Sequence[dict[str, Any]]) -> str:
    lines: list[str] = []
    for index, record in enumerate(records, start=1):
        content = str(record.get("content") or "").strip()
        if not content:
            continue
        importance = record.get("importance", DEFAULT_IMPORTANCE)
        prefix = "反思：" if record.get("kind") == "reflection" else ""
        lines.append(f"{index}. {prefix}{content}（重要性 {importance}）")
    return "\n".join(lines)


def initial_memory_payloads(
    *,
    room: dict[str, Any],
    participant: dict[str, Any],
) -> list[dict[str, Any]]:
    snapshot = participant.get("role_snapshot") or {}
    owner_id = str(participant.get("id") or "").strip()
    room_id = str(room.get("id") or "").strip()
    if not owner_id or not room_id:
        return []
    records: list[dict[str, Any]] = []
    topic = str(room.get("topic") or "").strip()
    if topic:
        records.append(
            {
                "room_id": room_id,
                "owner_participant_id": owner_id,
                "event_id": None,
                "kind": SCENE_KIND,
                "content": f"我正处在这样的现场：{topic}",
                "source_participant_ids": [],
            }
        )
    for key, prefix in MEMORY_ROLE_FIELDS:
        text = str(snapshot.get(key) or "").strip()
        if not text:
            continue
        records.append(
            {
                "room_id": room_id,
                "owner_participant_id": owner_id,
                "event_id": None,
                "kind": SELF_KIND,
                "content": f"{prefix}{text}",
                "source_participant_ids": [],
            }
        )
    return records


def retrieve(
    *,
    participant: dict[str, Any],
    context_summary: str,
    messages: Sequence[dict[str, Any]],
    observation: Any = None,
    memory_records: Sequence[dict[str, Any]] | None = None,
    latest_actor_id: str | None = None,
    now: datetime | None = None,
    k: int = RETRIEVE_K,
    since: str | None = None,
) -> dict[str, Any]:
    snapshot = participant.get("role_snapshot") or {}
    state = participant.get("dynamic_state") or {}
    stored = list(memory_records or ())
    core = [item for item in stored if item.get("kind") in CORE_KINDS]
    rest = [item for item in stored if item.get("kind") not in CORE_KINDS]
    pinned = this_round_reflections(rest, since=since)
    pinned_ids = {item.get("id") for item in pinned}
    decision = list(core)
    decision.extend(
        item
        for item in rank_memories(
            rest,
            latest_actor_id=latest_actor_id,
            now=now,
            k=k,
        )
        if item.get("id") not in pinned_ids
    )
    return {
        "summary": context_summary,
        "recent": list(messages),
        "beliefs": state.get("belief") or {},
        "goals": snapshot.get("goals", ""),
        "limitations": snapshot.get("limitations", ""),
        "situation": "" if observation is None else observation.situation,
        "attention": [] if observation is None else list(observation.attention),
        "tension": None if observation is None else observation.tension,
        "decision_memories": decision,
        "this_round_reflections": pinned,
    }
