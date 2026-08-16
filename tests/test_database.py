from __future__ import annotations

from ai_debate.database import Database, default_participants


def test_room_and_message_round_trip(app_config):
    database = Database(app_config.database_path)
    database.initialize()
    room = database.create_room(
        name="议事厅",
        topic="是否推行四天工作制",
        style="自然讨论",
        disagreement_level=2,
        participants=default_participants(app_config),
    )

    message = database.add_message(
        room_id=room["id"],
        sender_type="moderator",
        sender_name="主持人",
        content="先讨论生产率。",
    )

    loaded = database.get_room(room["id"])
    assert loaded is not None
    assert len(loaded["participants"]) == 2
    assert database.list_messages(room["id"])[0]["id"] == message["id"]
    exported = database.export_room_markdown(room["id"])
    assert "先讨论生产率" in exported
    assert "## 场景配置" in exported
    assert "类型：群聊" in exported
    assert "议题：是否推行四天工作制" in exported
    assert "## 人物初始配置" in exported
    assert "思考倾向：大胆但讲理。" in exported
    assert "Grok" in exported
    assert "## 聊天记录" in exported
    assert "api_key" not in exported


def test_rolling_summary_tracks_covered_messages(app_config):
    database = Database(app_config.database_path)
    database.initialize()
    room = database.create_room(
        name="上下文测试",
        topic="测试摘要",
        style="自然讨论",
        disagreement_level=2,
        participants=[],
    )
    first = database.add_message(
        room_id=room["id"], sender_type="moderator", sender_name="主持人", content="第一条"
    )
    second = database.add_message(
        room_id=room["id"], sender_type="moderator", sender_name="主持人", content="第二条"
    )
    summary = database.upsert_context_summary(
        room_id=room["id"],
        content="已经讨论第一条。",
        covered_through_message_id=first["id"],
        source_message_count=1,
    )

    assert summary["revision"] == 1
    assert [message["id"] for message in database.list_messages_after(room["id"], first["id"])] == [second["id"]]


def test_social_room_keeps_role_snapshot_when_template_changes(app_config):
    database = Database(app_config.database_path)
    database.initialize()
    database.bootstrap_profiles(app_config)
    profile = database.list_profiles()[0]
    template = database.create_agent_template(
        name="林岚",
        default_profile_id=profile["id"],
        identity="社区规划师",
        background="长期参与旧区更新。",
        expertise="城市规划与居民协商",
        goals="避免弱势居民被迫搬迁",
        values_text="程序公平",
        limitations="不熟悉工程财务",
        communication_style="克制，先听具体经历",
        traits={"openness": 70, "initiative": 45, "cooperation": 65, "conflict_sensitivity": 40},
        avatar="林",
        color="#336699",
    )
    snapshot = {"name": template["name"], "identity": template["identity"]}
    room = database.create_room(
        name="社区会议",
        topic="旧区更新",
        style="自然交流",
        disagreement_level=2,
        conversation_mode="uncentered",
        room_type="social",
        participants=[{
            "profile_id": profile["id"],
            "agent_template_id": template["id"],
            "display_name": template["name"],
            "avatar": template["avatar"],
            "color": template["color"],
            "persona": "角色快照提示词",
            "role_snapshot": snapshot,
            "dynamic_state": {"energy": 70},
        }],
    )
    database.update_agent_template(template["id"], **{
        **template,
        "name": "修改后的林岚",
        "traits": template["traits"],
    })

    loaded = database.get_room(room["id"])
    assert loaded["room_type"] == "social"
    assert loaded["participants"][0]["display_name"] == "林岚"
    assert loaded["participants"][0]["role_snapshot"] == snapshot
    assert loaded["participants"][0]["dynamic_state"]["energy"] == 70

    exported = database.export_room_markdown(room["id"])
    assert "类型：社会模拟" in exported
    assert "现实场景：旧区更新" in exported
    assert "身份：社区规划师" in exported
    assert "### 林岚" in exported
    assert "修改后的林岚" not in exported
    assert "## 聊天记录" in exported
    assert "（尚无发言）" in exported
