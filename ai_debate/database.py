from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator, Sequence

from .config import AppConfig


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def new_id() -> str:
    return str(uuid.uuid4())


class Database:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        schema = """
        PRAGMA journal_mode = WAL;

        CREATE TABLE IF NOT EXISTS rooms (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            topic TEXT NOT NULL DEFAULT '',
            room_type TEXT NOT NULL DEFAULT 'discussion',
            user_mode TEXT NOT NULL DEFAULT 'moderator',
            director_mode TEXT NOT NULL DEFAULT 'rules',
            activity_level INTEGER NOT NULL DEFAULT 3 CHECK(activity_level BETWEEN 1 AND 5),
            conversation_mode TEXT NOT NULL DEFAULT 'centered',
            style TEXT NOT NULL DEFAULT '自然、坦率、像几个人在真实交谈',
            disagreement_level INTEGER NOT NULL DEFAULT 2 CHECK(disagreement_level BETWEEN 1 AND 4),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS ai_profiles (
            id TEXT PRIMARY KEY,
            legacy_alias TEXT UNIQUE,
            display_name TEXT NOT NULL,
            provider TEXT NOT NULL DEFAULT 'openai-compatible',
            model_name TEXT NOT NULL,
            base_url TEXT NOT NULL,
            avatar TEXT NOT NULL DEFAULT 'AI',
            color TEXT NOT NULL DEFAULT '#2b7fff',
            persona TEXT NOT NULL DEFAULT '保持独立判断，清楚表达观点。',
            temperature REAL,
            max_output_tokens INTEGER NOT NULL DEFAULT 700,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS ai_profile_secrets (
            profile_id TEXT PRIMARY KEY REFERENCES ai_profiles(id) ON DELETE CASCADE,
            api_key TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS agent_templates (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            default_profile_id TEXT NOT NULL REFERENCES ai_profiles(id) ON DELETE RESTRICT,
            identity TEXT NOT NULL DEFAULT '',
            background TEXT NOT NULL DEFAULT '',
            expertise TEXT NOT NULL DEFAULT '',
            goals TEXT NOT NULL DEFAULT '',
            values_text TEXT NOT NULL DEFAULT '',
            limitations TEXT NOT NULL DEFAULT '',
            communication_style TEXT NOT NULL DEFAULT '',
            traits_json TEXT NOT NULL DEFAULT '{}',
            avatar TEXT NOT NULL DEFAULT '角',
            color TEXT NOT NULL DEFAULT '#2b7fff',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS participants (
            id TEXT PRIMARY KEY,
            room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
            profile_id TEXT REFERENCES ai_profiles(id) ON DELETE RESTRICT,
            agent_template_id TEXT REFERENCES agent_templates(id) ON DELETE SET NULL,
            model_alias TEXT NOT NULL,
            display_name TEXT NOT NULL,
            avatar TEXT NOT NULL,
            color TEXT NOT NULL,
            persona TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0,
            enabled INTEGER NOT NULL DEFAULT 1,
            UNIQUE(room_id, display_name COLLATE NOCASE)
        );

        CREATE TABLE IF NOT EXISTS agent_instances (
            participant_id TEXT PRIMARY KEY REFERENCES participants(id) ON DELETE CASCADE,
            room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
            template_id TEXT REFERENCES agent_templates(id) ON DELETE SET NULL,
            role_snapshot_json TEXT NOT NULL DEFAULT '{}',
            dynamic_state_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS messages (
            id TEXT PRIMARY KEY,
            room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
            sender_type TEXT NOT NULL CHECK(sender_type IN ('moderator', 'ai', 'system')),
            sender_id TEXT REFERENCES participants(id) ON DELETE SET NULL,
            sender_name TEXT NOT NULL,
            content TEXT NOT NULL,
            reply_to_id TEXT REFERENCES messages(id) ON DELETE SET NULL,
            status TEXT NOT NULL DEFAULT 'complete',
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_messages_room_created
        ON messages(room_id, created_at);

        CREATE TABLE IF NOT EXISTS conversation_summaries (
            room_id TEXT PRIMARY KEY REFERENCES rooms(id) ON DELETE CASCADE,
            content TEXT NOT NULL,
            covered_through_message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
            revision INTEGER NOT NULL DEFAULT 1,
            source_message_count INTEGER NOT NULL DEFAULT 0,
            prompt_tokens INTEGER,
            completion_tokens INTEGER,
            total_tokens INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS turns (
            id TEXT PRIMARY KEY,
            room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
            target_participant_id TEXT NOT NULL REFERENCES participants(id) ON DELETE CASCADE,
            source_message_id TEXT REFERENCES messages(id) ON DELETE SET NULL,
            temporary_style TEXT NOT NULL DEFAULT '',
            dialogue_act TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            error TEXT NOT NULL DEFAULT '',
            prompt_tokens INTEGER,
            completion_tokens INTEGER,
            total_tokens INTEGER,
            latency_ms INTEGER,
            created_at TEXT NOT NULL,
            completed_at TEXT
        );
        """
        with self.connect() as connection:
            connection.executescript(schema)
            participant_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(participants)").fetchall()
            }
            if "profile_id" not in participant_columns:
                connection.execute("ALTER TABLE participants ADD COLUMN profile_id TEXT")
            if "agent_template_id" not in participant_columns:
                connection.execute("ALTER TABLE participants ADD COLUMN agent_template_id TEXT")
            room_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(rooms)").fetchall()
            }
            if "conversation_mode" not in room_columns:
                connection.execute(
                    "ALTER TABLE rooms ADD COLUMN conversation_mode TEXT NOT NULL DEFAULT 'centered'"
                )
            if "room_type" not in room_columns:
                connection.execute(
                    "ALTER TABLE rooms ADD COLUMN room_type TEXT NOT NULL DEFAULT 'discussion'"
                )
            if "user_mode" not in room_columns:
                connection.execute(
                    "ALTER TABLE rooms ADD COLUMN user_mode TEXT NOT NULL DEFAULT 'moderator'"
                )
            if "director_mode" not in room_columns:
                connection.execute(
                    "ALTER TABLE rooms ADD COLUMN director_mode TEXT NOT NULL DEFAULT 'rules'"
                )
            if "activity_level" not in room_columns:
                connection.execute(
                    "ALTER TABLE rooms ADD COLUMN activity_level INTEGER NOT NULL DEFAULT 3"
                )
            connection.execute(
                "UPDATE rooms SET activity_level = 3 WHERE activity_level NOT BETWEEN 1 AND 5"
            )
            connection.execute(
                "UPDATE rooms SET room_type = 'discussion' WHERE room_type NOT IN ('discussion', 'social')"
            )
            connection.execute(
                "UPDATE rooms SET director_mode = 'hybrid' WHERE room_type = 'social'"
            )
            connection.execute(
                """
                UPDATE rooms SET conversation_mode = 'centered'
                WHERE conversation_mode NOT IN ('centered', 'uncentered')
                """
            )
            connection.execute(
                """
                UPDATE turns
                SET status = 'cancelled', error = '服务重启时中断', completed_at = ?
                WHERE status = 'generating'
                """,
                (utc_now(),),
            )
            connection.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_one_generating_turn_per_room
                ON turns(room_id) WHERE status = 'generating'
                """
            )
            connection.execute(
                """
                DROP INDEX IF EXISTS idx_room_profile
                """
            )
            connection.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_room_profile
                ON participants(room_id, profile_id)
                WHERE profile_id IS NOT NULL AND agent_template_id IS NULL
                """
            )
            connection.execute(
                "UPDATE rooms SET name = '新群聊' WHERE name = '朝堂议事'"
            )
            connection.execute(
                """
                UPDATE rooms
                SET topic = '提出一个议题，点名任意 AI 开始讨论。'
                WHERE topic = '在这里提出议题，点名一位军师开始讨论。'
                """
            )

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        result = dict(row)
        result.pop("_row_order", None)
        if "metadata_json" in result:
            try:
                result["metadata"] = json.loads(result.pop("metadata_json"))
            except json.JSONDecodeError:
                result["metadata"] = {}
        for source, target in (
            ("traits_json", "traits"),
            ("role_snapshot_json", "role_snapshot"),
            ("dynamic_state_json", "dynamic_state"),
        ):
            if source in result:
                try:
                    result[target] = json.loads(result.pop(source))
                except (json.JSONDecodeError, TypeError):
                    result[target] = {}
        if "enabled" in result:
            result["enabled"] = bool(result["enabled"])
        if "api_key_configured" in result:
            result["api_key_configured"] = bool(result["api_key_configured"])
        return result

    def bootstrap_profiles(self, config: AppConfig) -> None:
        now = utc_now()
        with self.connect() as connection:
            for model in config.models.values():
                existing = connection.execute(
                    "SELECT id FROM ai_profiles WHERE legacy_alias = ?", (model.alias,)
                ).fetchone()
                if existing is None:
                    profile_id = new_id()
                    connection.execute(
                        """
                        INSERT INTO ai_profiles(
                            id, legacy_alias, display_name, provider, model_name, base_url,
                            avatar, color, persona, temperature, max_output_tokens,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            profile_id,
                            model.alias,
                            model.display_name,
                            model.provider,
                            model.model,
                            model.base_url,
                            model.avatar,
                            model.color,
                            model.persona,
                            model.temperature,
                            model.max_output_tokens,
                            now,
                            now,
                        ),
                    )
            connection.execute(
                """
                UPDATE participants
                SET profile_id = (
                    SELECT ap.id FROM ai_profiles ap
                    WHERE ap.legacy_alias = participants.model_alias
                )
                WHERE profile_id IS NULL
                  AND EXISTS (
                    SELECT 1 FROM ai_profiles ap
                    WHERE ap.legacy_alias = participants.model_alias
                  )
                """
            )

    def list_profiles(self) -> list[dict[str, Any]]:
        query = """
        SELECT ap.*,
               EXISTS(
                   SELECT 1 FROM ai_profile_secrets s
                   WHERE s.profile_id = ap.id AND length(trim(s.api_key)) > 0
               ) AS api_key_configured
        FROM ai_profiles ap
        ORDER BY ap.created_at, ap.rowid
        """
        with self.connect() as connection:
            return [self._row(row) for row in connection.execute(query).fetchall()]  # type: ignore[misc]

    def get_profile(self, profile_id: str, *, include_secret: bool = False) -> dict[str, Any] | None:
        secret_column = ", COALESCE(s.api_key, '') AS api_key" if include_secret else ""
        secret_join = "LEFT JOIN ai_profile_secrets s ON s.profile_id = ap.id" if include_secret else ""
        query = f"""
        SELECT ap.*,
               EXISTS(
                   SELECT 1 FROM ai_profile_secrets sx
                   WHERE sx.profile_id = ap.id AND length(trim(sx.api_key)) > 0
               ) AS api_key_configured
               {secret_column}
        FROM ai_profiles ap
        {secret_join}
        WHERE ap.id = ?
        """
        with self.connect() as connection:
            return self._row(connection.execute(query, (profile_id,)).fetchone())

    def list_agent_templates(self) -> list[dict[str, Any]]:
        query = """
        SELECT a.*, p.display_name AS model_profile_name, p.model_name
        FROM agent_templates a
        JOIN ai_profiles p ON p.id = a.default_profile_id
        ORDER BY a.updated_at DESC, a.rowid DESC
        """
        with self.connect() as connection:
            return [self._row(row) for row in connection.execute(query).fetchall()]  # type: ignore[misc]

    def get_agent_template(self, template_id: str) -> dict[str, Any] | None:
        query = """
        SELECT a.*, p.display_name AS model_profile_name, p.model_name
        FROM agent_templates a
        JOIN ai_profiles p ON p.id = a.default_profile_id
        WHERE a.id = ?
        """
        with self.connect() as connection:
            return self._row(connection.execute(query, (template_id,)).fetchone())

    def create_agent_template(self, **values: Any) -> dict[str, Any]:
        template_id = new_id()
        now = utc_now()
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO agent_templates(
                    id, name, default_profile_id, identity, background, expertise,
                    goals, values_text, limitations, communication_style, traits_json,
                    avatar, color, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    template_id,
                    values["name"],
                    values["default_profile_id"],
                    values.get("identity", ""),
                    values.get("background", ""),
                    values.get("expertise", ""),
                    values.get("goals", ""),
                    values.get("values_text", ""),
                    values.get("limitations", ""),
                    values.get("communication_style", ""),
                    json.dumps(values.get("traits", {}), ensure_ascii=False),
                    values.get("avatar", "角"),
                    values.get("color", "#2b7fff"),
                    now,
                    now,
                ),
            )
        template = self.get_agent_template(template_id)
        assert template is not None
        return template

    def update_agent_template(self, template_id: str, **values: Any) -> dict[str, Any] | None:
        with self.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE agent_templates SET
                    name = ?, default_profile_id = ?, identity = ?, background = ?,
                    expertise = ?, goals = ?, values_text = ?, limitations = ?,
                    communication_style = ?, traits_json = ?, avatar = ?, color = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    values["name"],
                    values["default_profile_id"],
                    values.get("identity", ""),
                    values.get("background", ""),
                    values.get("expertise", ""),
                    values.get("goals", ""),
                    values.get("values_text", ""),
                    values.get("limitations", ""),
                    values.get("communication_style", ""),
                    json.dumps(values.get("traits", {}), ensure_ascii=False),
                    values.get("avatar", "角"),
                    values.get("color", "#2b7fff"),
                    utc_now(),
                    template_id,
                ),
            )
            if cursor.rowcount == 0:
                return None
        return self.get_agent_template(template_id)

    def create_profile(
        self,
        *,
        display_name: str,
        provider: str,
        model_name: str,
        base_url: str,
        api_key: str,
        avatar: str,
        color: str,
        persona: str,
        temperature: float | None,
        max_output_tokens: int,
    ) -> dict[str, Any]:
        profile_id = new_id()
        now = utc_now()
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO ai_profiles(
                    id, legacy_alias, display_name, provider, model_name, base_url,
                    avatar, color, persona, temperature, max_output_tokens,
                    created_at, updated_at
                ) VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    profile_id,
                    display_name,
                    provider,
                    model_name,
                    base_url,
                    avatar,
                    color,
                    persona,
                    temperature,
                    max_output_tokens,
                    now,
                    now,
                ),
            )
            if api_key:
                connection.execute(
                    "INSERT INTO ai_profile_secrets(profile_id, api_key) VALUES (?, ?)",
                    (profile_id, api_key),
                )
        profile = self.get_profile(profile_id)
        assert profile is not None
        return profile

    def update_profile(
        self,
        profile_id: str,
        *,
        display_name: str,
        provider: str,
        model_name: str,
        base_url: str,
        api_key: str | None,
        avatar: str,
        color: str,
        persona: str,
        temperature: float | None,
        max_output_tokens: int,
    ) -> dict[str, Any] | None:
        with self.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE ai_profiles
                SET display_name = ?, provider = ?, model_name = ?, base_url = ?,
                    avatar = ?, color = ?, persona = ?, temperature = ?,
                    max_output_tokens = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    display_name,
                    provider,
                    model_name,
                    base_url,
                    avatar,
                    color,
                    persona,
                    temperature,
                    max_output_tokens,
                    utc_now(),
                    profile_id,
                ),
            )
            if cursor.rowcount == 0:
                return None
            if api_key is not None:
                connection.execute(
                    """
                    INSERT INTO ai_profile_secrets(profile_id, api_key) VALUES (?, ?)
                    ON CONFLICT(profile_id) DO UPDATE SET api_key = excluded.api_key
                    """,
                    (profile_id, api_key),
                )
        return self.get_profile(profile_id)

    def attach_profile(self, room_id: str, profile_id: str) -> dict[str, Any]:
        profile = self.get_profile(profile_id)
        if profile is None:
            raise KeyError(profile_id)
        participant_id = new_id()
        with self.connect() as connection:
            existing = connection.execute(
                "SELECT id FROM participants WHERE room_id = ? AND profile_id = ?",
                (room_id, profile_id),
            ).fetchone()
            if existing is not None:
                participant = self.get_participant(existing["id"])
                assert participant is not None
                return participant
            order = connection.execute(
                "SELECT COALESCE(MAX(sort_order), -1) + 1 FROM participants WHERE room_id = ?",
                (room_id,),
            ).fetchone()[0]
            connection.execute(
                """
                INSERT INTO participants(
                    id, room_id, profile_id, model_alias, display_name, avatar,
                    color, persona, sort_order, enabled
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (
                    participant_id,
                    room_id,
                    profile_id,
                    profile.get("legacy_alias") or profile_id,
                    profile["display_name"],
                    profile["avatar"],
                    profile["color"],
                    profile["persona"],
                    order,
                ),
            )
        participant = self.get_participant(participant_id)
        assert participant is not None
        return participant

    def list_rooms(self) -> list[dict[str, Any]]:
        query = """
        SELECT r.*,
               (SELECT COUNT(*) FROM messages m WHERE m.room_id = r.id) AS message_count,
               (SELECT content FROM messages m WHERE m.room_id = r.id
                ORDER BY m.created_at DESC, m.rowid DESC LIMIT 1) AS last_message
        FROM rooms r
        ORDER BY r.updated_at DESC
        """
        with self.connect() as connection:
            return [self._row(row) for row in connection.execute(query).fetchall()]  # type: ignore[misc]

    def get_room(self, room_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            room = self._row(
                connection.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone()
            )
            if room is None:
                return None
            participants = connection.execute(
                """
                SELECT p.*, ap.provider, ap.model_name, ap.base_url,
                       ap.temperature, ap.max_output_tokens,
                       ai.role_snapshot_json, ai.dynamic_state_json,
                       EXISTS(
                           SELECT 1 FROM ai_profile_secrets s
                           WHERE s.profile_id = p.profile_id AND length(trim(s.api_key)) > 0
                       ) AS api_key_configured
                FROM participants p
                LEFT JOIN ai_profiles ap ON ap.id = p.profile_id
                LEFT JOIN agent_instances ai ON ai.participant_id = p.id
                WHERE p.room_id = ?
                ORDER BY p.sort_order, p.rowid
                """,
                (room_id,),
            ).fetchall()
            room["participants"] = [self._row(row) for row in participants]
            return room

    def create_room(
        self,
        *,
        name: str,
        topic: str,
        style: str,
        disagreement_level: int,
        participants: Sequence[dict[str, Any]],
        conversation_mode: str = "centered",
        room_type: str = "discussion",
        user_mode: str = "moderator",
        director_mode: str = "rules",
        activity_level: int = 3,
    ) -> dict[str, Any]:
        room_id = new_id()
        now = utc_now()
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO rooms(
                    id, name, topic, room_type, user_mode, director_mode,
                    activity_level, conversation_mode, style, disagreement_level,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    room_id, name, topic, room_type, user_mode, director_mode,
                    activity_level, conversation_mode, style, disagreement_level, now, now,
                ),
            )
            for index, participant in enumerate(participants):
                participant_id = new_id()
                connection.execute(
                    """
                    INSERT INTO participants(
                        id, room_id, profile_id, agent_template_id, model_alias,
                        display_name, avatar, color, persona, sort_order, enabled
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (
                        participant_id,
                        room_id,
                        participant.get("profile_id"),
                        participant.get("agent_template_id"),
                        participant.get("model_alias") or participant.get("profile_id") or "custom",
                        participant["display_name"],
                        participant["avatar"],
                        participant["color"],
                        participant["persona"],
                        index,
                    ),
                )
                if participant.get("agent_template_id"):
                    connection.execute(
                        """
                        INSERT INTO agent_instances(
                            participant_id, room_id, template_id, role_snapshot_json,
                            dynamic_state_json, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            participant_id,
                            room_id,
                            participant["agent_template_id"],
                            json.dumps(participant.get("role_snapshot", {}), ensure_ascii=False),
                            json.dumps(participant.get("dynamic_state", {}), ensure_ascii=False),
                            now,
                            now,
                        ),
                    )
        room = self.get_room(room_id)
        assert room is not None
        return room

    def update_room(
        self,
        room_id: str,
        *,
        name: str,
        topic: str,
        style: str,
        disagreement_level: int,
        conversation_mode: str = "centered",
        participants: Sequence[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        with self.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE rooms SET name = ?, topic = ?, conversation_mode = ?,
                    style = ?, disagreement_level = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    name, topic, conversation_mode, style,
                    disagreement_level, utc_now(), room_id,
                ),
            )
            if cursor.rowcount == 0:
                return None
            if participants is not None:
                for participant in participants:
                    connection.execute(
                        """
                        UPDATE participants
                        SET display_name = ?, persona = ?, enabled = ?
                        WHERE id = ? AND room_id = ?
                        """,
                        (
                            participant["display_name"],
                            participant["persona"],
                            int(bool(participant.get("enabled", True))),
                            participant["id"],
                            room_id,
                        ),
                    )
        return self.get_room(room_id)

    def update_room_activity(self, room_id: str, activity_level: int) -> dict[str, Any] | None:
        with self.connect() as connection:
            cursor = connection.execute(
                "UPDATE rooms SET activity_level = ?, updated_at = ? WHERE id = ?",
                (activity_level, utc_now(), room_id),
            )
            if cursor.rowcount == 0:
                return None
        return self.get_room(room_id)

    def list_messages(self, room_id: str, limit: int = 500) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM (
                    SELECT *, rowid AS _row_order FROM messages WHERE room_id = ?
                    ORDER BY created_at DESC, rowid DESC LIMIT ?
                ) ORDER BY created_at, _row_order
                """,
                (room_id, limit),
            ).fetchall()
            return [self._row(row) for row in rows]  # type: ignore[misc]

    def list_messages_after(
        self, room_id: str, after_message_id: str | None
    ) -> list[dict[str, Any]]:
        with self.connect() as connection:
            anchor = 0
            if after_message_id:
                row = connection.execute(
                    "SELECT rowid FROM messages WHERE id = ? AND room_id = ?",
                    (after_message_id, room_id),
                ).fetchone()
                if row is not None:
                    anchor = int(row["rowid"])
            rows = connection.execute(
                """
                SELECT *, rowid AS _row_order FROM messages
                WHERE room_id = ? AND rowid > ?
                ORDER BY created_at, rowid
                """,
                (room_id, anchor),
            ).fetchall()
            return [self._row(row) for row in rows]  # type: ignore[misc]

    def get_context_summary(self, room_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self._row(
                connection.execute(
                    "SELECT * FROM conversation_summaries WHERE room_id = ?",
                    (room_id,),
                ).fetchone()
            )

    def upsert_context_summary(
        self,
        *,
        room_id: str,
        content: str,
        covered_through_message_id: str,
        source_message_count: int,
        usage: dict[str, int | None] | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        usage = usage or {}
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO conversation_summaries(
                    room_id, content, covered_through_message_id, revision,
                    source_message_count, prompt_tokens, completion_tokens,
                    total_tokens, created_at, updated_at
                ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(room_id) DO UPDATE SET
                    content = excluded.content,
                    covered_through_message_id = excluded.covered_through_message_id,
                    revision = conversation_summaries.revision + 1,
                    source_message_count = conversation_summaries.source_message_count + excluded.source_message_count,
                    prompt_tokens = excluded.prompt_tokens,
                    completion_tokens = excluded.completion_tokens,
                    total_tokens = excluded.total_tokens,
                    updated_at = excluded.updated_at
                """,
                (
                    room_id,
                    content,
                    covered_through_message_id,
                    source_message_count,
                    usage.get("prompt_tokens"),
                    usage.get("completion_tokens"),
                    usage.get("total_tokens"),
                    now,
                    now,
                ),
            )
        summary = self.get_context_summary(room_id)
        assert summary is not None
        return summary

    def get_message(self, message_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self._row(
                connection.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
            )

    def get_moderator_boundary_message(
        self, room_id: str, *, latest: bool
    ) -> dict[str, Any] | None:
        direction = "DESC" if latest else "ASC"
        with self.connect() as connection:
            return self._row(
                connection.execute(
                    f"""
                    SELECT * FROM messages
                    WHERE room_id = ? AND sender_type = 'moderator'
                    ORDER BY created_at {direction}, rowid {direction}
                    LIMIT 1
                    """,
                    (room_id,),
                ).fetchone()
            )

    def add_message(
        self,
        *,
        room_id: str,
        sender_type: str,
        sender_name: str,
        content: str,
        sender_id: str | None = None,
        reply_to_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        message_id = new_id()
        now = utc_now()
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO messages(
                    id, room_id, sender_type, sender_id, sender_name, content,
                    reply_to_id, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message_id,
                    room_id,
                    sender_type,
                    sender_id,
                    sender_name,
                    content,
                    reply_to_id,
                    json.dumps(metadata or {}, ensure_ascii=False),
                    now,
                ),
            )
            connection.execute(
                "UPDATE rooms SET updated_at = ? WHERE id = ?", (now, room_id)
            )
        message = self.get_message(message_id)
        assert message is not None
        return message

    def get_participant(self, participant_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self._row(
                connection.execute(
                    """
                    SELECT p.*, ap.provider, ap.model_name, ap.base_url,
                           ap.temperature, ap.max_output_tokens, ap.legacy_alias,
                           COALESCE(s.api_key, '') AS api_key,
                           (length(trim(COALESCE(s.api_key, ''))) > 0) AS api_key_configured
                    FROM participants p
                    LEFT JOIN ai_profiles ap ON ap.id = p.profile_id
                    LEFT JOIN ai_profile_secrets s ON s.profile_id = p.profile_id
                    WHERE p.id = ?
                    """,
                    (participant_id,),
                ).fetchone()
            )

    def create_turn(
        self,
        *,
        room_id: str,
        target_participant_id: str,
        source_message_id: str | None,
        temporary_style: str,
        dialogue_act: str,
    ) -> dict[str, Any]:
        turn_id = new_id()
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO turns(
                    id, room_id, target_participant_id, source_message_id,
                    temporary_style, dialogue_act, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'generating', ?)
                """,
                (
                    turn_id,
                    room_id,
                    target_participant_id,
                    source_message_id,
                    temporary_style,
                    dialogue_act,
                    utc_now(),
                ),
            )
        return self.get_turn(turn_id)  # type: ignore[return-value]

    def has_active_turn(self, room_id: str) -> bool:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM turns WHERE room_id = ? AND status = 'generating' LIMIT 1",
                (room_id,),
            ).fetchone()
            return row is not None

    def get_turn(self, turn_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self._row(
                connection.execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()
            )

    def finish_turn(
        self,
        turn_id: str,
        *,
        status: str,
        error: str = "",
        usage: dict[str, int | None] | None = None,
        latency_ms: int | None = None,
    ) -> None:
        usage = usage or {}
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE turns SET status = ?, error = ?, prompt_tokens = ?,
                    completion_tokens = ?, total_tokens = ?, latency_ms = ?, completed_at = ?
                WHERE id = ?
                """,
                (
                    status,
                    error,
                    usage.get("prompt_tokens"),
                    usage.get("completion_tokens"),
                    usage.get("total_tokens"),
                    latency_ms,
                    utc_now(),
                    turn_id,
                ),
            )

    def export_room_markdown(self, room_id: str) -> str | None:
        room = self.get_room(room_id)
        if room is None:
            return None
        messages = self.list_messages(room_id)
        lines = [f"# {room['name']}", "", f"> 议题：{room['topic']}", ""]
        for message in messages:
            lines.extend(
                [
                    f"## {message['sender_name']}",
                    "",
                    message["content"],
                    "",
                ]
            )
        return "\n".join(lines).rstrip() + "\n"


def default_participants(config: AppConfig) -> list[dict[str, Any]]:
    return [
        {
            "model_alias": model.alias,
            "display_name": model.display_name,
            "avatar": model.avatar,
            "color": model.color,
            "persona": model.persona,
        }
        for model in config.models.values()
    ]
