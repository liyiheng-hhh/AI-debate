from __future__ import annotations

from ai_debate.prompts import build_model_messages, resolve_conversation_activity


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
        dialogue_act="给出反例",
        temporary_style="brief",
    )

    assert "持续交流，而不是完成一次性问答" in prompt[0]["content"]
    assert "不写标题、长清单" in prompt[0]["content"]
    assert "只谈服务业" in prompt[1]["content"]
    assert "120个汉字以内" in prompt[1]["content"]
    assert "最近一次主持人发言是持续的讨论中心" in prompt[0]["content"]
    assert "开放讨论，不要求每轮制造对立" in prompt[0]["content"]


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
        dialogue_act="比较前提",
        temporary_style="natural",
    )

    assert "此前的核心分歧是效率与公平" in prompt[1]["content"]
    assert "最近补充了成本数据" in prompt[1]["content"]
    assert "请判断哪个方案更可行" in prompt[1]["content"]
    assert "无指定重点" in prompt[1]["content"]


def test_activity_recognition_keeps_group_chat_flexible():
    assert resolve_conversation_activity(
        topic="", style="自然", moderator_direction="我们来玩故事接龙", latest_message=""
    ) == "story"
    assert resolve_conversation_activity(
        topic="这是一个故事接龙", style="悬疑", moderator_direction="继续", latest_message="继续"
    ) == "story"
    assert resolve_conversation_activity(
        topic="这是一个故事接龙", style="悬疑", moderator_direction="现在改为头脑风暴", latest_message=""
    ) == "brainstorm"
    assert resolve_conversation_activity(
        topic="", style="自然", moderator_direction="大家集思广益想几个方案", latest_message=""
    ) == "brainstorm"
    assert resolve_conversation_activity(
        topic="", style="自然", moderator_direction="你怎么看四天工作制", latest_message=""
    ) == "discussion"


def test_story_mode_does_not_force_debate_behavior():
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
        conversation_activity="story",
        dialogue_act="埋下线索",
        temporary_style="natural",
    )

    assert "直接进入叙事" in prompt[0]["content"]
    assert "不要跳出故事分析设定" in prompt[0]["content"]
    assert "分歧强度红队" not in prompt[0]["content"]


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
        latest_message=latest,
        conversation_mode="uncentered",
        conversation_activity="discussion",
        dialogue_act="自然接话",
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
        conversation_activity="discussion",
        dialogue_act="自由参与",
        temporary_style="natural",
    )

    assert "现实场景" in prompt[0]["content"]
    assert "面对面交谈" in prompt[0]["content"]
    assert "不是网络群聊或即时消息" in prompt[0]["content"]
    assert "正在参加一个多人群聊" not in prompt[0]["content"]
    assert "现场交谈记录" in prompt[1]["content"]
