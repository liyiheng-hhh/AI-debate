from __future__ import annotations

from ai_debate.prompts import build_model_messages


def test_prompt_is_dialogue_not_one_shot():
    room = {
        "id": "room",
        "name": "朝议",
        "topic": "是否取消调休",
        "style": "自然、坦率",
        "disagreement_level": 3,
    }
    participant = {
        "id": "grok",
        "display_name": "Grok",
        "persona": "寻找漏洞",
    }
    message = {
        "id": "m1",
        "sender_name": "主持人",
        "sender_type": "moderator",
        "content": "只谈服务业。",
        "reply_to_id": None,
    }
    prompt = build_model_messages(
        room=room,
        participant=participant,
        messages=[message],
        source_message=message,
        temporary_style="brief",
    )

    assert "持续交流" in prompt[0]["content"]
    assert "当前讨论中心" in prompt[0]["content"]
    assert "只谈服务业" in prompt[1]["content"]
    assert "120个汉字以内" in prompt[1]["content"]
    assert "100至300个汉字" not in prompt[0]["content"]
    assert "本次建议的对话动作" not in prompt[1]["content"]
    assert "开放讨论，不要求每轮制造对立" not in prompt[0]["content"]


def test_prompt_combines_summary_and_recent_messages():
    room = {
        "id": "room",
        "name": "讨论",
        "topic": "是否调整方案",
        "style": "直接",
        "disagreement_level": 2,
    }
    participant = {"id": "ai", "display_name": "AI", "persona": "综合判断"}
    prompt = build_model_messages(
        room=room,
        participant=participant,
        messages=[{
            "id": "recent",
            "sender_name": "主持人",
            "sender_type": "moderator",
            "content": "最近补充了成本数据。",
            "reply_to_id": None,
        }],
        source_message=None,
        context_summary="此前的核心分歧是效率与公平。",
        moderator_direction={"content": "请判断哪个方案更可行。"},
        temporary_style="natural",
    )

    assert "此前的核心分歧是效率与公平" in prompt[1]["content"]
    assert "最近补充了成本数据" in prompt[1]["content"]
    assert "请判断哪个方案更可行" in prompt[1]["content"]
    assert "本轮额外表达要求" not in prompt[1]["content"]
    assert "<focus_message>" not in prompt[1]["content"]
    assert "<latest_message>" not in prompt[1]["content"]


def test_centered_prompt_does_not_lock_activity_or_opening_line():
    prompt = build_model_messages(
        room={
            "id": "story-room",
            "name": "故事汇",
            "topic": "小李登上一艘神秘巨轮",
            "style": "悬疑",
            "disagreement_level": 4,
        },
        participant={"id": "ai", "display_name": "AI", "persona": "想象力丰富"},
        messages=[],
        source_message=None,
        moderator_direction={"content": "继续故事"},
        conversation_mode="centered",
        temporary_style="natural",
    )

    assert "直接进入叙事" not in prompt[0]["content"]
    assert "第一句直接切入" not in prompt[0]["content"]
    assert "分歧强度红队" not in prompt[0]["content"]
    assert "当前交流活动" not in prompt[0]["content"]
    assert "继续故事" in prompt[1]["content"]


def test_uncentered_mode_gives_previous_speaker_the_handoff_without_host_privilege():
    latest = {
        "id": "last-ai",
        "sender_name": "Qwen",
        "sender_type": "ai",
        "content": "也许可以换一个角度继续。",
        "reply_to_id": None,
    }
    prompt = build_model_messages(
        room={
            "id": "room",
            "name": "自由群聊",
            "topic": "随意讨论",
            "style": "自然",
            "disagreement_level": 2,
        },
        participant={"id": "ai", "display_name": "AI", "persona": "自然交流"},
        messages=[latest],
        source_message=None,
        moderator_direction={"content": "最初的话题"},
        conversation_mode="uncentered",
        temporary_style="natural",
    )

    assert "所有人的话身份平等" in prompt[0]["content"]
    assert "最近一条通常是接话处" in prompt[0]["content"]
    assert "不必每轮提出新概念" in prompt[0]["content"]
    assert "也许可以换一个角度继续" in prompt[1]["content"]
    assert "主持人的当前问题或方向" not in prompt[1]["content"]
    assert "本次建议的对话动作" not in prompt[1]["content"]


def test_social_scene_is_prompted_as_face_to_face_not_online_chat():
    prompt = build_model_messages(
        room={
            "id": "social-scene",
            "name": "社区会议室",
            "topic": "居民和施工方在会议室讨论夜间施工。",
            "style": "现场气氛有些紧张",
            "disagreement_level": 2,
            "room_type": "social",
        },
        participant={"id": "resident", "display_name": "林阿姨", "persona": "住在工地旁边"},
        messages=[],
        source_message=None,
        conversation_mode="uncentered",
        temporary_style="natural",
    )

    assert "现实场景" in prompt[0]["content"]
    assert "面对面交谈" in prompt[0]["content"]
    assert "不是网络群聊或即时消息" in prompt[0]["content"]
    assert "正在参加一个多人群聊" not in prompt[0]["content"]
    assert "现场交谈记录" in prompt[1]["content"]
    assert "社会模拟中的智能体" in prompt[0]["content"]
    assert "现实场景：居民和施工方在会议室讨论夜间施工。" not in prompt[0]["content"]
    assert "你的思考倾向" not in prompt[0]["content"]
