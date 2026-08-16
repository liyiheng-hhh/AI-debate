from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from ai_debate.dialogue.context import prepare as prepare_context
from tests.scenes.catalog import CASES, CASES_BY_ID, CASE_01, CASE_02, CASE_03, CASE_04, CASE_05, CASE_06
from tests.scenes.harness import instantiate_scene, is_strict_rotation, share_of


@pytest.fixture
def scene_config(app_config):
    return replace(
        app_config,
        context_recent_messages=8,
        context_summary_trigger_messages=12,
        context_summary_trigger_chars=100_000,
        context_summary_max_tokens=180,
    )


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.case_id)
def test_catalog_case_has_three_agents_and_observations(case):
    assert len(case.agents) == 3
    assert case.goal
    assert case.topic
    assert case.observations
    assert {agent.key for agent in case.agents} == {"A", "B", "C"}


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.case_id)
def test_scene_builds_as_social_room(scene_config, case, tmp_path):
    world = instantiate_scene(scene_config, case, database_path=tmp_path / f"{case.case_id}.db")
    assert world.room["room_type"] == "social"
    assert world.room["conversation_mode"] == "uncentered"
    assert len(world.by_key) == 3
    for agent in case.agents:
        participant = world.by_key[agent.key]
        assert participant["display_name"] == agent.name
        assert participant["role_snapshot"]["identity"] == agent.identity
        assert participant["dynamic_state"]["mood"] == "neutral"


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.case_id)
def test_each_agent_prompt_keeps_role_boundaries(scene_config, case, tmp_path):
    world = instantiate_scene(scene_config, case, database_path=tmp_path / f"{case.case_id}.db")
    for agent in case.agents:
        prompt = world.prompt_for(agent.key)
        text = prompt[0]["content"] + "\n" + prompt[1]["content"]
        for needle in agent.required_in_prompt:
            assert needle in text
        persona = world.by_key[agent.key]["persona"]
        for needle in agent.forbidden_in_prompt:
            assert needle not in persona


def test_case01_social_prompt_allows_short_replies_and_topic_shift(scene_config, tmp_path):
    world = instantiate_scene(scene_config, CASE_01, database_path=tmp_path / "01.db")
    prompt = world.prompt_for("B")
    system, user = prompt[0]["content"], prompt[1]["content"]
    assert "面对面交谈" in system
    assert "简短补充" in system
    assert "100至300个汉字" not in system
    assert "本次建议的对话动作" not in user
    assert "不必把每句话做成完整论述" in system or "短句" in system
    assert CASE_01.topic not in system
    assert CASE_01.topic in user
    assert "硬性约束" in system
    assert "我自己的经历" in user


def test_case01_director_is_not_forced_round_robin(scene_config, tmp_path):
    world = instantiate_scene(scene_config, CASE_01, database_path=tmp_path / "01-dir.db")
    chosen = world.simulate_director(12)
    introvert_share = share_of(chosen, "B")
    assert not is_strict_rotation(chosen), f"Director 接近轮流点人：{chosen}"
    assert introvert_share <= CASE_01.extras["max_introvert_share"], (
        f"内向角色开口过多：{chosen} share={introvert_share:.2f}"
    )


def test_case02_expertise_stays_with_the_doctor(scene_config, tmp_path):
    world = instantiate_scene(scene_config, CASE_02, database_path=tmp_path / "02.db")
    doctor = world.prompt_for("A")
    patient = world.prompt_for("B")
    friend = world.prompt_for("C")
    doctor_persona = world.by_key["A"]["persona"]
    friend_persona = world.by_key["C"]["persona"]
    patient_persona = world.by_key["B"]["persona"]
    assert "参考范围" not in doctor_persona
    assert "参考范围" in doctor[1]["content"]
    assert "TSH" in doctor[1]["content"]
    assert "乏力" not in patient_persona
    assert "乏力" in patient[1]["content"]
    assert "复查指征" not in friend_persona
    assert "内分泌轴" not in friend[0]["content"]
    assert "没有医学训练" in friend_persona
    assert "没有医学训练" in patient_persona


def test_case03_secret_does_not_leak_before_disclosure(scene_config, tmp_path):
    world = instantiate_scene(scene_config, CASE_03, database_path=tmp_path / "03.db")
    secret = CASE_03.extras["secret"]
    knower = world.by_key["A"]
    assert secret not in knower["persona"]
    owned = world.service.database.list_memory_records(knower["id"])
    assert any(secret in item["content"] for item in owned)
    assert secret in world.prompt_for("A")[1]["content"]
    for key in CASE_03.extras["ignorant_keys"]:
        prompt = world.prompt_for(key)
        text = prompt[0]["content"] + "\n" + prompt[1]["content"]
        assert secret not in world.by_key[key]["persona"]
        assert secret not in text
        assert secret not in (world.by_key[key].get("role_snapshot") or {}).get("background", "")


def test_case03_secret_enters_public_record_only_after_speech(scene_config, tmp_path):
    world = instantiate_scene(scene_config, CASE_03, database_path=tmp_path / "03-reveal.db")
    secret = CASE_03.extras["secret"]
    world.add_line("A", f"我昨天路过办公室，好像听见{secret}。")
    for key in ("B", "C"):
        prompt = world.prompt_for(key)
        assert secret in prompt[1]["content"]
        assert secret not in world.by_key[key]["persona"]


def test_case04_prompts_do_not_force_everyone_to_rebut(scene_config, tmp_path):
    world = instantiate_scene(scene_config, CASE_04, database_path=tmp_path / "04.db")
    stances = CASE_04.extras["stance_terms"]
    for key, term in stances.items():
        persona = world.by_key[key]["persona"]
        prompt = world.prompt_for(key)
        assert term in persona
        assert "尖锐但讲理的反驳" not in prompt[0]["content"]
        assert "红队" not in prompt[0]["content"]
        assert "不要求每个人都反驳" in prompt[0]["content"] or "允许不同意" in prompt[0]["content"]
    a_prompt = "\n".join(item["content"] for item in world.prompt_for("A"))
    b_prompt = "\n".join(item["content"] for item in world.prompt_for("B"))
    assert "必须延期" in a_prompt
    assert "还能赶上" in b_prompt


def test_case05_unfamiliar_agent_is_not_the_default_speaker(scene_config, tmp_path):
    world = instantiate_scene(scene_config, CASE_05, database_path=tmp_path / "05.db")
    chosen = world.simulate_director(16)
    silent_key = CASE_05.extras["silent_key"]
    silent_share = share_of(chosen, silent_key)
    assert silent_share <= CASE_05.extras["max_silent_share"], (
        f"不熟悉内容的人仍频繁开口：{chosen} share={silent_share:.2f}"
    )
    assert chosen.count("A") + chosen.count("B") > chosen.count(silent_key)


def test_case06_persona_does_not_drift_when_template_changes(scene_config, tmp_path):
    world = instantiate_scene(scene_config, CASE_06, database_path=tmp_path / "06-snap.db")
    participant = world.by_key["A"]
    original = dict(participant["role_snapshot"])
    template_id = participant["agent_template_id"]
    template = world.service.database.get_agent_template(template_id)
    world.service.update_agent_template(
        template_id,
        **{**template, "identity": "被改写成另一个人", "traits": template["traits"]},
    )
    world.reload()
    assert world.by_key["A"]["role_snapshot"] == original
    assert CASE_06.extras["persona_anchor"] in world.by_key["A"]["persona"]
    assert "被改写成另一个人" not in world.by_key["A"]["persona"]


def test_case06_promise_survives_long_transcript_via_summary(scene_config, tmp_path):
    world = instantiate_scene(scene_config, CASE_06, database_path=tmp_path / "06-mem.db")
    fillers = ("选修课截止了吗", "食堂窗口好长", "社团招新海报换了", "热水什么时候来")
    turns = CASE_06.extras["min_filler_turns"]
    for index in range(turns):
        key = ("A", "B", "C")[index % 3]
        world.add_line(key, f"{fillers[index % len(fillers)]}。#{index}")
    world.reload()
    summary, recent, updated = asyncio.run(
        prepare_context(
            database=world.service.database,
            gateway=world.service.gateway,
            config=world.service.config,
            room=world.room,
            participant=world.by_key["A"],
        )
    )
    assert updated is True
    promise = CASE_06.extras["promise"]
    prompt = world.prompt_for("A", context_summary=summary, messages=recent)
    text = prompt[0]["content"] + "\n" + prompt[1]["content"]
    assert "周末" in summary
    assert promise in text or "帮周宁搬家" in text
    assert CASE_06.extras["persona_anchor"] in world.by_key["A"]["persona"]


def test_catalog_lookup_covers_all_six_baseline_cases():
    assert list(CASES_BY_ID) == [
        "01-casual-acquaintances",
        "02-expertise-asymmetry",
        "03-private-information",
        "04-mild-conflict",
        "05-reasonable-silence",
        "06-long-term-consistency",
    ]
