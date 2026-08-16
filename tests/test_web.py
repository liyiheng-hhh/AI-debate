from __future__ import annotations

import json

from fastapi.testclient import TestClient

from ai_debate.database import Database
from ai_debate.llms import StreamEvent
from ai_debate.scenes.runtime import TEST_MODEL_NAME
from ai_debate.web import create_app


class FakeGateway:
    async def stream(self, participant, messages, *, max_output_tokens=None):
        yield StreamEvent(text="这是群聊式回应。", model="fake-model")

    async def close(self):
        return None

    async def complete(self, participant, messages, *, max_output_tokens=None, response_format=None):
        system = messages[0]["content"]
        if "场景扩写器" in system:
            return "工作日晚饭后，几位居民和社区工作人员在小区活动室面对面协商加装电梯。此前的初步意向调查显示高楼层住户支持较多，一楼住户则担心采光、噪声和房屋价值变化。目前只有概念方案，施工报价、维护费用和补偿办法都尚未确定；社区只能组织协商，无权替住户作出决定。今晚需要确认是否进入正式设计和报价阶段，并梳理下一次协商前必须补齐的信息。"
        if "重要性打分" in system:
            return '{"importance": 5}'
        if "高层情景观察器" in system:
            user_content = messages[1]["content"]
            participant_ids = []
            marker = "角色："
            if marker in user_content:
                roles_json = user_content.split(marker, 1)[1].split("\n近期现场发言：", 1)[0]
                participant_ids = [item["id"] for item in json.loads(roles_json)]
            return json.dumps({
                "situation": "参与者正在确认各自将承担的现实代价",
                "attention": ["费用分担", "程序公平"],
                "tension": 0.62,
                "speaker_scores": {
                    participant_id: 0.9 - index * 0.2
                    for index, participant_id in enumerate(participant_ids)
                },
                "reason": "角色利益与当前议题的关联程度不同",
            }, ensure_ascii=False)
        return json.dumps({
            "name": "赵琴",
            "identity": "经营街角早餐店的租户",
            "background": "店铺是家庭主要收入来源",
            "expertise": "熟悉清晨客流和附近居民消费习惯",
            "goals": "争取施工期间仍能维持现金流",
            "values_text": "可兑现的安排比宏观愿景重要",
            "limitations": "不了解城市规划审批",
            "communication_style": "用每日账目和具体损失说话",
            "traits": {"openness": 45, "initiative": 70, "cooperation": 55, "conflict_sensitivity": 60},
            "avatar": "赵",
            "color": "#556677",
        }, ensure_ascii=False)


def test_api_message_routes_exactly_one_mention(app_config):
    database = Database(app_config.database_path)
    app = create_app(app_config, database=database, gateway=FakeGateway())

    with TestClient(app) as client:
        assert client.get("/api/health").json() == {"status": "ok"}
        room = client.get("/api/rooms").json()[0]
        details = client.get(f"/api/rooms/{room['id']}").json()
        response = client.post(
            f"/api/rooms/{room['id']}/messages",
            json={"content": "@Grok 先说说你的看法。"},
        )
        assert response.status_code == 201
        payload = response.json()
        assert len(payload["mentions"]) == 1

        participant = next(
            item for item in details["participants"] if item["display_name"] == "Grok"
        )
        stream = client.post(
            f"/api/rooms/{room['id']}/turns/stream",
            json={
                "participant_id": participant["id"],
                "focus_message_id": payload["message"]["id"],
                "temporary_style": "natural",
            },
        )
        events = [json.loads(line) for line in stream.text.splitlines() if line]
        assert events[0]["type"] == "start"
        assert set(events[0]["participant"]) == {
            "id", "display_name", "avatar", "color"
        }
        assert "api_key" not in stream.text
        assert "TEST_XAI_API_KEY" not in stream.text
        assert events[-1]["type"] == "done"
        assert events[-1]["message"]["content"] == "这是群聊式回应。"
        assert events[-1]["message"]["reply_to_id"] == payload["message"]["id"]

        legacy_stream = client.post(
            f"/api/rooms/{room['id']}/turns/stream",
            json={
                "participant_id": participant["id"],
                "source_message_id": events[-1]["message"]["id"],
                "temporary_style": "natural",
            },
        )
        legacy_events = [
            json.loads(line) for line in legacy_stream.text.splitlines() if line
        ]
        assert legacy_events[-1]["message"]["reply_to_id"] is None


def test_custom_ai_profile_never_returns_api_key(app_config):
    database = Database(app_config.database_path)
    app = create_app(app_config, database=database, gateway=FakeGateway())

    with TestClient(app) as client:
        room = client.get("/api/rooms").json()[0]
        created = client.post(
            "/api/profiles",
            json={
                "display_name": "自定义 AI",
                "provider": "openai-compatible",
                "model_name": "my-model",
                "base_url": "https://example.com/v1",
                "api_key": "secret-test-key",
                "avatar": "自",
                "color": "#2b7fff",
                "persona": "独立判断。",
                "temperature": 0.7,
                "max_output_tokens": 700,
            },
        )
        assert created.status_code == 201
        profile = created.json()
        assert profile["api_key_configured"] is True
        assert "api_key" not in profile

        profiles = client.get("/api/profiles").json()
        custom = next(item for item in profiles if item["id"] == profile["id"])
        assert "api_key" not in custom

        attached = client.post(
            f"/api/rooms/{room['id']}/participants",
            json={"profile_id": profile["id"]},
        ).json()
        assert "api_key" not in attached
        internal = database.get_participant(attached["id"])
        assert internal["api_key"] == "secret-test-key"


def test_create_role_and_social_room_with_shared_model(app_config):
    database = Database(app_config.database_path)
    app = create_app(app_config, database=database, gateway=FakeGateway())

    with TestClient(app) as client:
        profile = client.get("/api/profiles").json()[0]
        base_role = {
            "default_profile_id": profile["id"],
            "identity": "社区代表",
            "background": "参与过两次改造协商",
            "expertise": "居民沟通",
            "goals": "减少被迫搬迁",
            "values_text": "程序公平",
            "limitations": "不熟悉开发财务",
            "communication_style": "直接但不抢话",
            "traits": {
                "openness": 55,
                "initiative": 60,
                "cooperation": 50,
                "conflict_sensitivity": 65,
            },
            "color": "#336699",
        }
        first = client.post("/api/agents", json={**base_role, "name": "林岚", "avatar": "林"})
        second = client.post("/api/agents", json={**base_role, "name": "周衡", "avatar": "周"})
        assert first.status_code == 201
        assert second.status_code == 201

        created = client.post(
            "/api/social-rooms",
            json={
                "name": "旧区改造协商",
                "topic": "开发计划刚刚公布。",
                "style": "自然交流",
                "user_mode": "participant",
                "agent_template_ids": [first.json()["id"], second.json()["id"]],
            },
        )
        assert created.status_code == 201
        room = client.get(f"/api/rooms/{created.json()['id']}").json()
        assert room["room_type"] == "social"
        assert room["director_mode"] == "hybrid"
        assert room["user_mode"] == "participant"
        assert len(room["participants"]) == 2
        assert room["participants"][0]["role_snapshot"]["identity"] == "社区代表"
        assert room["participants"][0]["dynamic_state"]["mood"] == "neutral"
        assert all("api_key" not in participant for participant in room["participants"])

        other = client.post(
            "/api/profiles",
            json={
                "display_name": "备用模型",
                "provider": "openai-compatible",
                "model_name": "backup-model",
                "base_url": "https://example.com/v1",
                "api_key": "backup-key",
                "avatar": "备",
                "color": "#445566",
                "persona": "备用。",
                "temperature": 0.6,
                "max_output_tokens": 500,
            },
        )
        assert other.status_code == 201
        switched = client.put(
            f"/api/rooms/{room['id']}",
            json={
                "name": room["name"],
                "topic": room["topic"],
                "style": room["style"],
                "conversation_mode": room["conversation_mode"],
                "disagreement_level": room["disagreement_level"],
                "participants": [
                    {
                        "id": item["id"],
                        "display_name": item["display_name"],
                        "persona": item["persona"],
                        "enabled": True,
                        "profile_id": other.json()["id"],
                    }
                    for item in room["participants"]
                ],
            },
        )
        assert switched.status_code == 200
        assert {item["model_name"] for item in switched.json()["participants"]} == {"backup-model"}
        assert switched.json()["participants"][0]["role_snapshot"]["identity"] == "社区代表"
        assert switched.json()["participants"][0]["profile_id"] == other.json()["id"]

        message = client.post(
            f"/api/rooms/{room['id']}/messages",
            json={"content": "我更关心居民将承担什么代价。"},
        ).json()["message"]
        assert message["sender_name"] == "我"

        exported = client.get(f"/api/rooms/{room['id']}/export.md")
        assert exported.status_code == 200
        text = exported.text
        assert "类型：社会模拟" in text
        assert "现实场景：开发计划刚刚公布。" in text
        assert "身份：社区代表" in text
        assert "### 林岚" in text
        assert "我更关心居民将承担什么代价。" in text
        assert "api_key" not in text

        activity = client.put(
            f"/api/social-rooms/{room['id']}/activity",
            json={"activity_level": 5},
        )
        assert activity.status_code == 200
        assert activity.json()["activity_level"] == 5

        first_choice = client.post(f"/api/social-rooms/{room['id']}/director/next")
        assert first_choice.status_code == 200
        assert first_choice.json()["director_source"] == "hybrid"
        assert first_choice.json()["situation"] == "参与者正在确认各自将承担的现实代价"
        chosen = first_choice.json()["participant"]
        database.add_message(
            room_id=room["id"],
            sender_type="ai",
            sender_id=chosen["id"],
            sender_name=chosen["display_name"],
            content="我先说明自己会承担的损失。",
        )
        second_choice = client.post(f"/api/social-rooms/{room['id']}/director/next").json()
        assert second_choice["participant"]["id"] != chosen["id"]


def test_social_room_stream_tracks_memory_scoring_progress(app_config):
    database = Database(app_config.database_path)
    app = create_app(app_config, database=database, gateway=FakeGateway())

    with TestClient(app) as client:
        profile_id = client.get("/api/profiles").json()[0]["id"]
        role = {
            "default_profile_id": profile_id,
            "identity": "社区代表",
            "background": "参与过协商",
            "expertise": "居民沟通",
            "goals": "减少被迫搬迁",
            "values_text": "程序公平",
            "limitations": "不熟悉开发财务",
            "communication_style": "直接但不抢话",
            "traits": {
                "openness": 55,
                "initiative": 60,
                "cooperation": 50,
                "conflict_sensitivity": 65,
            },
            "color": "#336699",
        }
        first = client.post("/api/agents", json={**role, "name": "林岚", "avatar": "林"})
        second = client.post("/api/agents", json={**role, "name": "周衡", "avatar": "周"})
        response = client.post(
            "/api/social-rooms/stream",
            json={
                "name": "进度可见的场景",
                "topic": "开发计划刚刚公布。",
                "style": "自然交流",
                "agent_template_ids": [first.json()["id"], second.json()["id"]],
            },
        )
        assert response.status_code == 200
        events = [json.loads(line) for line in response.text.splitlines() if line.strip()]
        assert events[0]["type"] == "start"
        assert events[0]["percent"] == 0
        assert events[0]["total"] >= 2
        assert events[-1]["type"] == "done"
        percents = [event["percent"] for event in events]
        assert percents == sorted(percents)
        assert percents[-1] == 100
        assert any(event.get("phase") == "memory" and "现场记忆" in event.get("label", "") for event in events)
        assert any("经历记忆" in event.get("label", "") for event in events)
        room = events[-1]["room"]
        assert room["name"] == "进度可见的场景"
        assert room["room_type"] == "social"
        stored = client.get(f"/api/rooms/{room['id']}").json()
        assert len(stored["participants"]) == 2
        discarded = client.delete(f"/api/rooms/{room['id']}")
        assert discarded.status_code == 200
        assert discarded.json()["ok"] is True
        assert client.get(f"/api/rooms/{room['id']}").status_code == 404

        missing = client.post(
            "/api/social-rooms/stream",
            json={
                "name": "无效场景",
                "topic": "不会被保存",
                "agent_template_ids": ["missing-template"],
            },
        )
        assert missing.status_code == 200
        error_events = [json.loads(line) for line in missing.text.splitlines() if line.strip()]
        assert error_events[-1]["type"] == "error"
        assert "不存在" in error_events[-1]["message"]


def test_local_scene_expander_returns_editable_preview(app_config):
    database = Database(app_config.database_path)
    app = create_app(app_config, database=database, gateway=FakeGateway())

    with TestClient(app) as client:
        before = client.get("/api/rooms").json()
        response = client.post(
            "/api/social-scenes/expand",
            json={
                "idea": "老旧小区讨论加装电梯",
                "generation_control": "保守写实，详尽一些",
                "agent_template_ids": [],
            },
        )
        assert response.status_code == 200
        assert "面对面协商" in response.json()["scene"]
        assert "尚未确定" in response.json()["scene"]
        assert client.get("/api/rooms").json() == before


def test_local_role_generator_returns_preview_without_saving(app_config):
    database = Database(app_config.database_path)
    app = create_app(app_config, database=database, gateway=FakeGateway())

    with TestClient(app) as client:
        before = client.get("/api/agents").json()
        response = client.post(
            "/api/agents/generate",
            json={
                "idea": "依赖街角小店维持家庭收入的租户",
                "generation_control": "小众一些，避免典型社区代表",
            },
        )
        assert response.status_code == 200
        assert response.json()["name"] == "赵琴"
        assert response.json()["traits"]["initiative"] == 70
        assert client.get("/api/agents").json() == before


def test_test_scene_mode_starts_empty_and_can_save_without_polluting_rooms(app_config):
    database = Database(app_config.database_path)
    app = create_app(app_config, database=database, gateway=FakeGateway())

    with TestClient(app) as client:
        catalog = client.get("/api/test-scenes").json()
        assert [item["case_id"] for item in catalog][0] == "01-casual-acquaintances"
        assert catalog[0]["title"] == "普通熟人闲聊"
        missing = client.post("/api/test-scenes/01-casual-acquaintances/runs")
        assert missing.status_code == 400
        created_profile = client.post(
            "/api/profiles",
            json={
                "display_name": "豆包角色",
                "provider": "openai-compatible",
                "model_name": "doubao-seed-character-260628",
                "base_url": "https://ark.cn-beijing.volces.com/api/v3",
                "api_key": "secret-doubao-key",
                "avatar": "豆",
                "color": "#2b7fff",
                "persona": "按角色卡自然交谈。",
                "temperature": 0.8,
                "max_output_tokens": 700,
            },
        )
        assert created_profile.status_code == 201
        before = client.get("/api/rooms").json()
        created = client.post("/api/test-scenes/01-casual-acquaintances/runs")
        assert created.status_code == 201
        room = created.json()
        assert room["room_type"] == "test"
        assert room["case_id"] == "01-casual-acquaintances"
        assert room["messages"] == []
        assert len(room["participants"]) == 3
        assert {item["model_name"] for item in room["participants"]} == {TEST_MODEL_NAME}
        assert room["test_case"]["goal"]
        assert client.get("/api/rooms").json() == before
        empty_save = client.post(f"/api/test-runs/{room['id']}/save")
        assert empty_save.status_code == 400
        client.post(f"/api/rooms/{room['id']}/messages", json={"content": "热水又没了。"})
        saved = client.post(f"/api/test-runs/{room['id']}/save")
        assert saved.status_code == 200
        assert saved.json()["saved"] is True
        runs = client.get("/api/test-runs").json()
        assert any(item["id"] == room["id"] and item["saved"] for item in runs)
        assert client.get("/api/rooms").json() == before
        exported = client.get(f"/api/rooms/{room['id']}/export.md").text
        assert "类型：测试场景" in exported
        assert "场景编号：01-casual-acquaintances" in exported
        assert "测自然性" in exported
        assert "身份：同班同学，比较健谈" in exported
        assert "### 陈朗" in exported
        assert "热水又没了。" in exported
        assert "是否有人自然短答" in exported
        assert "api_key" not in exported
        assert "secret-doubao-key" not in exported


def test_test_scene_stream_reports_progress(app_config):
    database = Database(app_config.database_path)
    app = create_app(app_config, database=database, gateway=FakeGateway())

    with TestClient(app) as client:
        created_profile = client.post(
            "/api/profiles",
            json={
                "display_name": "豆包角色",
                "provider": "openai-compatible",
                "model_name": "doubao-seed-character-260628",
                "base_url": "https://ark.cn-beijing.volces.com/api/v3",
                "api_key": "secret-doubao-key",
                "avatar": "豆",
                "color": "#2b7fff",
                "persona": "按角色卡自然交谈。",
                "temperature": 0.8,
                "max_output_tokens": 700,
            },
        )
        assert created_profile.status_code == 201
        response = client.post("/api/test-scenes/01-casual-acquaintances/runs/stream")
        assert response.status_code == 200
        events = [json.loads(line) for line in response.text.splitlines() if line.strip()]
        assert events[0]["type"] == "start"
        assert events[0]["phase"] == "prepare"
        assert events[-1]["type"] == "done"
        percents = [event["percent"] for event in events if "percent" in event]
        assert percents == sorted(percents)
        assert percents[-1] == 100
        assert any(event.get("phase") == "memory" for event in events)
        room = events[-1]["room"]
        assert room["room_type"] == "test"
        assert room["case_id"] == "01-casual-acquaintances"
        assert room["messages"] == []
        assert room["test_case"]["goal"]
        discarded = client.delete(f"/api/rooms/{room['id']}")
        assert discarded.status_code == 200
        assert client.get(f"/api/rooms/{room['id']}").status_code == 404


def test_test_scene_roles_are_isolated_and_model_defaults_can_change(app_config):
    database = Database(app_config.database_path)
    app = create_app(app_config, database=database, gateway=FakeGateway())

    with TestClient(app) as client:
        created_profile = client.post(
            "/api/profiles",
            json={
                "display_name": "豆包角色",
                "provider": "openai-compatible",
                "model_name": TEST_MODEL_NAME,
                "base_url": "https://ark.cn-beijing.volces.com/api/v3",
                "api_key": "secret-doubao-key",
                "avatar": "豆",
                "color": "#2b7fff",
                "persona": "按角色卡自然交谈。",
                "temperature": 0.8,
                "max_output_tokens": 700,
            },
        )
        assert created_profile.status_code == 201
        other = client.post(
            "/api/profiles",
            json={
                "display_name": "备用模型",
                "provider": "openai-compatible",
                "model_name": "backup-model",
                "base_url": "https://example.com/v1",
                "api_key": "backup-key",
                "avatar": "备",
                "color": "#445566",
                "persona": "备用。",
                "temperature": 0.6,
                "max_output_tokens": 500,
            },
        )
        assert other.status_code == 201

        room01 = client.post("/api/test-scenes/01-casual-acquaintances/runs")
        room06 = client.post("/api/test-scenes/06-long-term-consistency/runs")
        assert room01.status_code == 201
        assert room06.status_code == 201
        lin01 = next(item for item in room01.json()["participants"] if item["display_name"] == "林夏")
        lin06 = next(item for item in room06.json()["participants"] if item["display_name"] == "林夏")
        assert lin01["role_snapshot"]["identity"] == "同班同学，性格普通"
        assert lin06["role_snapshot"]["identity"] == "在场的第三个同学"
        assert lin01["agent_template_id"] != lin06["agent_template_id"]
        assert lin01["persona"] != lin06["persona"]
        assert {item["model_name"] for item in room01.json()["participants"]} == {TEST_MODEL_NAME}
        assert {item["model_name"] for item in room06.json()["participants"]} == {TEST_MODEL_NAME}

        agents = client.get("/api/agents").json()
        linxias = [item for item in agents if item["name"] == "林夏"]
        assert {item["source_case_id"] for item in linxias} == {
            "01-casual-acquaintances",
            "06-long-term-consistency",
        }
        by_case = {item["source_case_id"]: item for item in linxias}
        assert by_case["01-casual-acquaintances"]["identity"] == "同班同学，性格普通"
        assert by_case["06-long-term-consistency"]["identity"] == "在场的第三个同学"
        assert by_case["06-long-term-consistency"]["source_case_title"] == "长期一致性"

        switched = client.put(
            f"/api/rooms/{room06.json()['id']}",
            json={
                "name": room06.json()["name"],
                "topic": room06.json()["topic"],
                "style": room06.json()["style"],
                "conversation_mode": room06.json()["conversation_mode"],
                "disagreement_level": room06.json()["disagreement_level"],
                "participants": [
                    {
                        "id": item["id"],
                        "display_name": item["display_name"],
                        "persona": item["persona"],
                        "enabled": True,
                        "profile_id": (
                            other.json()["id"]
                            if item["display_name"] == "林夏"
                            else item["profile_id"]
                        ),
                    }
                    for item in room06.json()["participants"]
                ],
            },
        )
        assert switched.status_code == 200
        lin06_switched = next(
            item for item in switched.json()["participants"] if item["display_name"] == "林夏"
        )
        assert lin06_switched["model_name"] == "backup-model"
        assert lin06_switched["role_snapshot"]["identity"] == "在场的第三个同学"
        still_doubao = next(
            item for item in switched.json()["participants"] if item["display_name"] == "陈朗"
        )
        assert still_doubao["model_name"] == TEST_MODEL_NAME

        rerun06 = client.post("/api/test-scenes/06-long-term-consistency/runs")
        assert rerun06.status_code == 201
        lin06_rerun = next(
            item for item in rerun06.json()["participants"] if item["display_name"] == "林夏"
        )
        assert lin06_rerun["model_name"] == "backup-model"
        assert lin06_rerun["role_snapshot"]["identity"] == "在场的第三个同学"
        assert {
            item["model_name"]
            for item in rerun06.json()["participants"]
            if item["display_name"] != "林夏"
        } == {TEST_MODEL_NAME}

        rerun01 = client.post("/api/test-scenes/01-casual-acquaintances/runs")
        assert rerun01.status_code == 201
        lin01_rerun = next(
            item for item in rerun01.json()["participants"] if item["display_name"] == "林夏"
        )
        assert lin01_rerun["model_name"] == TEST_MODEL_NAME
        assert lin01_rerun["role_snapshot"]["identity"] == "同班同学，性格普通"
        assert lin01_rerun["agent_template_id"] != lin06_rerun["agent_template_id"]
