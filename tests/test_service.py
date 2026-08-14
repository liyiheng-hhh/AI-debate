from __future__ import annotations

from ai_debate.database import Database
from ai_debate.llms import StreamEvent
from ai_debate.service import DiscussionService


class FakeGateway:
    async def stream(self, participant, messages, *, max_output_tokens=None):
        assert participant["model_alias"] in {"grok", "deepseek"}
        assert messages[0]["role"] == "system"
        yield StreamEvent(text="我不同意。")
        yield StreamEvent(
            text="这个结论忽略了执行成本。",
            usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            model="fake-model",
        )

    async def close(self):
        return None


async def collect(stream):
    return [event async for event in stream]


def test_mentions_and_single_turn_are_persisted(app_config):
    import asyncio

    database = Database(app_config.database_path)
    database.initialize()
    service = DiscussionService(app_config, database, FakeGateway())
    room = service.ensure_default_room()

    message, mentions = service.add_moderator_message(
        room["id"], content="@DeepSeek 请反驳这个观点。"
    )
    assert [item["display_name"] for item in mentions] == ["DeepSeek"]

    events = asyncio.run(
        collect(
            service.stream_turn(
                room["id"],
                participant_id=mentions[0]["id"],
                source_message_id=message["id"],
                temporary_style="sharp",
            )
        )
    )
    assert events[0]["type"] == "start"
    assert events[-1]["type"] == "done"
    saved = database.list_messages(room["id"])
    assert saved[-1]["sender_name"] == "DeepSeek"
    assert saved[-1]["reply_to_id"] == message["id"]
    assert "执行成本" in saved[-1]["content"]


class SummaryGateway:
    def __init__(self):
        self.calls = []

    async def stream(self, participant, messages, *, max_output_tokens=None):
        self.calls.append((messages, max_output_tokens))
        if max_output_tokens is not None:
            yield StreamEvent(text="各方围绕成本与收益形成了两种立场。")
        else:
            assert "各方围绕成本与收益形成了两种立场" in messages[1]["content"]
            assert "最近一次主持人发言是持续的讨论中心" in messages[0]["content"]
            yield StreamEvent(text="综合来看，关键仍是长期净收益。")

    async def close(self):
        return None


def test_long_discussion_is_summarized_before_turn(app_config):
    import asyncio
    from dataclasses import replace

    app_config = replace(
        app_config,
        context_recent_messages=4,
        context_summary_trigger_messages=6,
        context_summary_trigger_chars=100_000,
        context_summary_max_tokens=120,
    )
    database = Database(app_config.database_path)
    database.initialize()
    gateway = SummaryGateway()
    service = DiscussionService(app_config, database, gateway)
    room = service.ensure_default_room()
    participant = room["participants"][0]
    for index in range(7):
        database.add_message(
            room_id=room["id"],
            sender_type="moderator",
            sender_name="主持人",
            content=f"第{index + 1}条讨论记录",
        )

    events = asyncio.run(collect(service.stream_turn(
        room["id"],
        participant_id=participant["id"],
        source_message_id=None,
        temporary_style="natural",
    )))

    assert len(gateway.calls) == 2
    assert gateway.calls[0][1] == 120
    assert events[1]["type"] == "context"
    assert events[1]["summary_updated"] is True
    assert database.get_context_summary(room["id"])["source_message_count"] == 3
    assert database.list_messages(room["id"])[-1]["reply_to_id"] is None
