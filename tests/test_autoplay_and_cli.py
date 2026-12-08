"""Comprehensive tests for AutoplayOrchestrator, intra-turn MatchStateTracker, overlay adapter, and CLI flags."""

from __future__ import annotations

import random
import time
from types import SimpleNamespace
from typing import Any

import pytest

import ai_hearthstone.autoplay as autoplay_mod
import ai_hearthstone.cli as cli_mod
import ai_hearthstone.human_input as hi
from ai_hearthstone.autoplay import (
    AutoplayOrchestrator,
    _OverlayPlanAdapter,
    _enrich_actions_for_overlay,
)
from ai_hearthstone.human_input import HumanController, SafetyAbort
from ai_hearthstone.overlay import (
    MY_DECK_COORDS,
    MY_HERO_COORDS,
    OPP_HERO_COORDS,
    TacticalOverlay,
    board_slot_coords,
    build_overlay_state_from_match,
    hand_slot_coords,
)
from ai_hearthstone.protocol import ActiveChoice, ChoiceCard, SceneState
from ai_hearthstone.strategy import PlannedAction, TurnDecisionPlan
from ai_hearthstone.watcher import MatchStateTracker


@pytest.fixture(autouse=True)
def _forbid_real_os_input(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hard safety barrier: tests must NEVER touch the real OS mouse cursor or Win32 SendInput."""

    def _never_move(*args: Any, **kwargs: Any) -> None:
        raise AssertionError(f"Real OS cursor move forbidden in pytest! args={args}")

    def _never_button(*args: Any, **kwargs: Any) -> None:
        raise AssertionError(f"Real OS mouse button SendInput forbidden in pytest! args={args}")

    monkeypatch.setattr(hi, "_win32_send_mouse_abs", _never_move)
    monkeypatch.setattr(hi, "_win32_send_mouse_button", _never_button)
    monkeypatch.setattr(hi, "find_hearthstone_hwnd", lambda: None)
    monkeypatch.setattr(autoplay_mod, "find_hearthstone_hwnd", lambda: None)


def _make_state(
    *,
    turn: int = 5,
    phase: str = "play",
    is_first_player: bool = False,
    mana: int = 7,
    opp_hp: int = 20,
    my_hand: list[dict[str, Any]] | None = None,
    my_board: list[dict[str, Any]] | None = None,
    opp_board: list[dict[str, Any]] | None = None,
    legal_options: dict[str, Any] | None = None,
    active_choice: Any = None,
) -> dict[str, Any]:
    hand = [
        {"atk": None, "hp": None, "text": "", **c}
        for c in (my_hand or [])
    ]
    return {
        "turn": turn,
        "phase": phase,
        "step": "BEGIN_MULLIGAN" if phase == "mulligan" else "MAIN_ACTION",
        "format_type": "FT_STANDARD",
        "my_outcome": "playing",
        "is_first_player": is_first_player,
        "is_my_turn": True,
        "my_player_id": 1,
        "my_player": "Me#1",
        "opp_player": "Opp#2",
        "my_hero": {
            "entity_id": 10,
            "name": "Mage",
            "hp": 26,
            "max_hp": 30,
            "armor": 0,
            "atk": 0,
            "mana": mana,
            "max_mana": max(mana, 1),
            "spell_power": 0,
            "hero_power": {
                "entity_id": 12,
                "card_id": "HERO_08bp",
                "name": "火焰冲击",
                "cost": 2,
                "exhausted": False,
                "text": "英雄技能 造成1点伤害。",
            },
            "weapon": None,
            "secrets": [],
            "secret_details": [],
            "auras": [],
            "hand_count": len(hand),
            "deck_count": 18,
        },
        "opp_hero": {
            "entity_id": 11,
            "name": "Warrior",
            "hp": opp_hp,
            "max_hp": 30,
            "armor": 0,
            "atk": 0,
            "mana": 0,
            "max_mana": max(turn // 2, 1),
            "spell_power": 0,
            "hero_power": None,
            "weapon": None,
            "secrets": [],
            "secret_details": [],
            "auras": [],
            "hand_count": 4,
            "deck_count": 18,
        },
        "my_hand": hand,
        "opp_hand": [],
        "my_board": my_board or [],
        "opp_board": opp_board or [],
        "my_played_cards": [],
        "opp_revealed_cards": [],
        "secret_analysis": [],
        "legal_options": legal_options,
        "active_choice": active_choice,
    }


# ---------------------------------------------------------------------------
# 1. Full Simulated Match Flow: Mulligan -> Intra-Turn Draw/Discover -> Lethal -> End Turn
# ---------------------------------------------------------------------------


def test_autoplay_orchestrator_complete_simulated_match_flow() -> None:
    ctrl = HumanController(simulate=True, speed_scale=2.0, think_delay_range=(0.05, 0.1), rng=random.Random(101))
    overlay = TacticalOverlay(headless=True)
    overlay.start()
    try:
        orch = AutoplayOrchestrator(
            mode="autoplay",
            controller=ctrl,
            overlay=overlay,
            heuristic_only=True,
            simulate_input=True,
            auto_queue_next=True,
        )
        assert orch.can_execute_input is True

        # --- Phase 1: Mulligan (going second with Coin, 2-drop keep, 8-cost toss, 1-drop keep) ---
        mull_state = _make_state(
            turn=1,
            phase="mulligan",
            is_first_player=False,
            mana=0,
            my_hand=[
                {
                    "entity_id": 101,
                    "card_id": "CORE_EX1_012",
                    "name": "战利品贮藏者",
                    "cost": 2,
                    "atk": 2,
                    "hp": 1,
                    "type": "Minion",
                    "text": "亡语：抽一张牌。",
                    "is_coin": False,
                },
                {
                    "entity_id": 102,
                    "card_id": "TTN_811",
                    "name": "首席管理官奥丁",
                    "cost": 8,
                    "atk": 8,
                    "hp": 8,
                    "type": "Minion",
                    "text": "战吼：获得护甲后获得攻击力。",
                    "is_coin": False,
                },
                {
                    "entity_id": 103,
                    "card_id": "CS2_189",
                    "name": "精灵弓箭手",
                    "cost": 1,
                    "atk": 1,
                    "hp": 1,
                    "type": "Minion",
                    "text": "战吼：造成1点伤害。",
                    "is_coin": False,
                },
                {
                    "entity_id": 104,
                    "card_id": "GAME_005",
                    "name": "幸运币",
                    "cost": 0,
                    "type": "Spell",
                    "text": "获得一个法力水晶。",
                    "is_coin": True,
                },
            ],
        )
        mull_plan, match_plan = orch.plan_and_act_mulligan(mull_state)
        assert orch.mulligan_acted is True
        assert match_plan != ""
        assert mull_plan.actions[0].kind == "MULLIGAN"
        # Kept low-curve 101 & 103, replaced high-cost 102, and NEVER clicked Coin (104)!
        toggles = [entry for entry in ctrl.action_log if entry.startswith("mulligan_toggle(")]
        assert len(toggles) == 1
        assert "entity_id=102" in toggles[0]
        assert all("entity_id=104" not in entry for entry in ctrl.action_log)
        assert any(entry.startswith("mulligan_confirm(") for entry in ctrl.action_log)

        # Duplicate mulligan call does NOT click again
        log_len_after_mull = len(ctrl.action_log)
        orch.plan_and_act_mulligan(mull_state)
        assert len(ctrl.action_log) == log_len_after_mull

        # --- Phase 2: Turn 7 Step A — Information-first Discover/Draw spell (requires_reobserve=True) ---
        ctrl.action_log.clear()
        opt10 = {
            "options_id": 10,
            "is_active": True,
            "can_end_turn": True,
            "end_turn_option_index": 0,
            "options": [
                {"option_index": 0, "action_type": "END_TURN", "entity_id": None, "targets": [], "sub_options": []},
                {
                    "option_index": 1,
                    "action_type": "PLAY_CARD",
                    "entity_id": 201,
                    "card_id": "CS2_023",
                    "name": "远古雕文",
                    "zone": "HAND",
                    "zone_pos": 1,
                    "cost": 2,
                    "targets": [],
                    "sub_options": [],
                },
                {
                    "option_index": 2,
                    "action_type": "PLAY_CARD",
                    "entity_id": 202,
                    "card_id": "CS2_182",
                    "name": "冰风雪人",
                    "zone": "HAND",
                    "zone_pos": 2,
                    "cost": 4,
                    "targets": [],
                    "sub_options": [],
                },
            ],
        }
        state_opt10 = _make_state(
            turn=7,
            mana=7,
            opp_hp=10,
            my_hand=[
                {
                    "entity_id": 201,
                    "card_id": "CS2_023",
                    "name": "远古雕文",
                    "cost": 2,
                    "type": "Spell",
                    "text": "发现一张法师法术牌，其法力值消耗减少（2）点。",
                },
                {
                    "entity_id": 202,
                    "card_id": "CS2_182",
                    "name": "冰风雪人",
                    "cost": 4,
                    "atk": 4,
                    "hp": 5,
                    "type": "Minion",
                    "text": "",
                },
            ],
            legal_options=opt10,
        )
        plan_opt10, _ = orch.plan_and_act_turn(state_opt10, match_plan=match_plan, is_reobserve=False)
        assert plan_opt10.actions[0].kind == "PLAY_CARD"
        assert plan_opt10.actions[0].entity_id == 201
        assert plan_opt10.actions[0].requires_reobserve is True
        assert all(a.kind != "END_TURN" for a in plan_opt10.actions)
        assert orch.last_acted_options_id == 10
        assert orch.actions_taken_this_turn == 1
        assert any("play_untargeted_card(hand=0/2" in a for a in ctrl.action_log)

        # Dedup guard: re-invoking with same options_id=10 does NOT duplicate click
        log_len_opt10 = len(ctrl.action_log)
        orch.plan_and_act_turn(state_opt10, match_plan=match_plan, is_reobserve=True)
        assert len(ctrl.action_log) == log_len_opt10

        # --- Phase 3: ActiveChoice modal (GENERAL) — wait when ui_ready=False, click when ui_ready=True ---
        choice_cards = [
            ChoiceCard(0, 301, "CS2_029", "火球术", 2, None, None, "Spell", "造成6点伤害。", False),
            ChoiceCard(1, 302, "CS2_022", "变形术", 2, None, None, "Spell", "使一个随从变形成为1/1的绵羊。", False),
            ChoiceCard(2, 303, "CS2_032", "烈焰风暴", 5, None, None, "Spell", "对所有敌方随从造成4点伤害。", False),
        ]
        choice_not_ready = ActiveChoice(
            choice_id=7,
            choice_type="GENERAL",
            player_id=1,
            count_min=1,
            count_max=1,
            source_entity_id=201,
            source_name="远古雕文",
            tasklist_id=50,
            ui_ready=False,
            cards=choice_cards,
        )
        state_choice_wait = _make_state(turn=7, mana=5, opp_hp=6, active_choice=choice_not_ready)
        ctrl.action_log.clear()
        orch.plan_and_act_choice(state_choice_wait, match_plan=match_plan)
        assert ctrl.action_log == []
        assert orch.last_acted_choice_id == -1

        choice_ready = ActiveChoice(
            choice_id=7,
            choice_type="GENERAL",
            player_id=1,
            count_min=1,
            count_max=1,
            source_entity_id=201,
            source_name="远古雕文",
            tasklist_id=50,
            ui_ready=True,
            cards=choice_cards,
        )
        state_choice_ready = _make_state(turn=7, mana=5, opp_hp=6, active_choice=choice_ready)
        choice_plan = orch.plan_and_act_choice(state_choice_ready, match_plan=match_plan)
        assert choice_plan is not None
        assert choice_plan.actions[0].kind == "CHOOSE_ENTITY"
        assert choice_plan.actions[0].entity_id == 301  # Picks Fireball for immediate 6-dmg lethal!
        assert choice_plan.actions[0].choice_index == 0
        assert orch.last_acted_choice_id == 7
        assert any("execute_choice(index=0/3" in a for a in ctrl.action_log)

        # Duplicate choice_id=7 returns None without re-clicking
        assert orch.plan_and_act_choice(state_choice_ready, match_plan=match_plan) is None

        # --- Phase 4: New options_id=11 with discovered Fireball -> Lethal Solver executes! ---
        ctrl.action_log.clear()
        opt11 = {
            "options_id": 11,
            "is_active": True,
            "can_end_turn": True,
            "end_turn_option_index": 0,
            "options": [
                {"option_index": 0, "action_type": "END_TURN", "entity_id": None, "targets": [], "sub_options": []},
                {
                    "option_index": 1,
                    "action_type": "PLAY_CARD",
                    "entity_id": 301,
                    "card_id": "CS2_029",
                    "name": "火球术",
                    "zone": "HAND",
                    "zone_pos": 1,
                    "cost": 2,
                    "targets": [{"entity_id": 11, "name": "Warrior", "zone": "PLAY", "controller": 2}],
                    "sub_options": [],
                },
            ],
        }
        state_opt11 = _make_state(
            turn=7,
            mana=5,
            opp_hp=6,
            my_hand=[
                {
                    "entity_id": 301,
                    "card_id": "CS2_029",
                    "name": "火球术",
                    "cost": 2,
                    "type": "Spell",
                    "text": "造成6点伤害。",
                }
            ],
            legal_options=opt11,
        )
        lethal_plan, tac = orch.plan_and_act_turn(state_opt11, match_plan=match_plan, is_reobserve=True)
        assert tac.has_lethal is True
        assert lethal_plan.source == "lethal_solver"
        assert lethal_plan.actions[0].kind == "PLAY_CARD"
        assert lethal_plan.actions[0].entity_id == 301
        assert lethal_plan.actions[0].target_id == 11
        assert orch.last_acted_options_id == 11
        assert any("play_targeted_card(mode=click_then_click" in a and "target=opp_hero" in a for a in ctrl.action_log)

        # --- Phase 5: Remaining options_id=12 (only END_TURN left) -> clicks End Turn ---
        ctrl.action_log.clear()
        opt12 = {
            "options_id": 12,
            "is_active": True,
            "can_end_turn": True,
            "end_turn_option_index": 0,
            "options": [
                {"option_index": 0, "action_type": "END_TURN", "entity_id": None, "targets": [], "sub_options": []},
            ],
        }
        state_opt12 = _make_state(turn=7, mana=0, opp_hp=20, my_hand=[], legal_options=opt12)
        end_plan, _ = orch.plan_and_act_turn(state_opt12, is_reobserve=True)
        assert [a.kind for a in end_plan.actions] == ["END_TURN"]
        assert orch.last_acted_options_id == 12
        assert any(a.startswith("end_turn(") for a in ctrl.action_log)

        # --- Phase 6: Post-game continue & Ranked auto-queue ---
        ctrl.action_log.clear()
        assert orch.handle_post_game_flow(SceneState("GAMEPLAY", "TOURNAMENT", False, True, True)) is True
        assert any(a.startswith("click_post_game(") for a in ctrl.action_log)

        assert orch.handle_post_game_flow(SceneState("TOURNAMENT", "GAMEPLAY", False, True, False)) is True
        assert any(a.startswith("click_ranked_play(") for a in ctrl.action_log)
    finally:
        overlay.stop()


# ---------------------------------------------------------------------------
# 2. SafetyAbort Handling (sets paused=True cleanly without crashing)
# ---------------------------------------------------------------------------


def test_autoplay_safety_abort_sets_paused_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    ctrl = HumanController(simulate=True, rng=random.Random(7))
    overlay = TacticalOverlay(headless=True)
    overlay.start()
    try:
        orch = AutoplayOrchestrator(
            mode="autoplay",
            controller=ctrl,
            overlay=overlay,
            heuristic_only=True,
            simulate_input=True,
        )

        def _raise_abort(*args: Any, **kwargs: Any) -> Any:
            raise SafetyAbort("F12 emergency kill-switch triggered")

        monkeypatch.setattr(ctrl, "execute_planned_action", _raise_abort)
        opt = {
            "options_id": 21,
            "is_active": True,
            "can_end_turn": True,
            "end_turn_option_index": 0,
            "options": [
                {"option_index": 0, "action_type": "END_TURN", "entity_id": None, "targets": [], "sub_options": []}
            ],
        }
        state = _make_state(turn=3, mana=0, my_hand=[], legal_options=opt)

        # Must NOT crash; must pause cleanly and update overlay status
        plan, _ = orch.plan_and_act_turn(state)
        assert plan.actions[0].kind == "END_TURN"
        assert orch.paused is True
        assert orch.can_execute_input is False
        assert overlay.get_state().mode == "PAUSED"

        # Verify SafetyAbort on Mulligan & Choice also pauses cleanly without crashing
        orch.toggle_pause()
        assert orch.paused is False
        monkeypatch.setattr(ctrl, "execute_mulligan", _raise_abort)
        mull_state = _make_state(
            turn=1,
            phase="mulligan",
            my_hand=[{"entity_id": 101, "name": "冰风雪人", "cost": 4, "type": "Minion", "is_coin": False}],
        )
        orch.plan_and_act_mulligan(mull_state)
        assert orch.paused is True

        orch.toggle_pause()
        monkeypatch.setattr(ctrl, "execute_choice", _raise_abort)
        choice_state = _make_state(
            turn=4,
            active_choice=ActiveChoice(
                choice_id=9,
                choice_type="GENERAL",
                player_id=1,
                count_min=1,
                count_max=1,
                source_entity_id=10,
                source_name="发现",
                tasklist_id=1,
                ui_ready=True,
                cards=[ChoiceCard(0, 401, "CS2_029", "火球术", 4, None, None, "Spell", "造成6点伤害。", False)],
            ),
        )
        orch.plan_and_act_choice(choice_state)
        assert orch.paused is True
    finally:
        overlay.stop()


# ---------------------------------------------------------------------------
# 3. Rope Emergency Fallback (60s elapsed -> bypasses slow LLM immediately!)
# ---------------------------------------------------------------------------


def test_autoplay_rope_emergency_bypasses_slow_llm() -> None:
    llm_calls = {"turn": 0, "choice": 0}

    class _SlowCoach:
        def ask_structured_turn(self, prompt: str, *, timeout: float | None = None) -> dict[str, Any]:
            llm_calls["turn"] += 1
            raise AssertionError("Slow LLM must be bypassed during rope emergency!")

        def ask_structured_choice(self, prompt: str, *, timeout: float | None = None) -> dict[str, Any]:
            llm_calls["choice"] += 1
            raise AssertionError("Slow LLM choice must be bypassed during rope emergency!")

    ctrl = HumanController(simulate=True, speed_scale=3.0, think_delay_range=(0.01, 0.02), rng=random.Random(5))
    orch = AutoplayOrchestrator(
        mode="autoplay",
        coach=_SlowCoach(),  # type: ignore[arg-type]
        controller=ctrl,
        heuristic_only=False,
        simulate_input=True,
        rope_fast_seconds=42.0,
        rope_emergency_seconds=58.0,
    )

    # Simulate Turn 6 started 60 seconds ago (> 58s rope emergency threshold)
    orch.current_turn_number = 6
    orch.turn_started_at = time.monotonic() - 60.0

    state = _make_state(
        turn=6,
        mana=4,
        opp_hp=25,
        my_hand=[
            {
                "entity_id": 501,
                "card_id": "CS2_182",
                "name": "冰风雪人",
                "cost": 4,
                "atk": 4,
                "hp": 5,
                "type": "Minion",
                "text": "",
            }
        ],
        legal_options={
            "options_id": 31,
            "is_active": True,
            "can_end_turn": True,
            "end_turn_option_index": 0,
            "options": [
                {"option_index": 0, "action_type": "END_TURN", "entity_id": None, "targets": [], "sub_options": []},
                {
                    "option_index": 1,
                    "action_type": "PLAY_CARD",
                    "entity_id": 501,
                    "card_id": "CS2_182",
                    "name": "冰风雪人",
                    "zone": "HAND",
                    "zone_pos": 1,
                    "cost": 4,
                    "targets": [],
                    "sub_options": [],
                },
            ],
        },
    )

    plan, _ = orch.plan_and_act_turn(state)
    assert llm_calls["turn"] == 0
    assert plan.source == "heuristic"
    assert plan.actions[0].kind == "PLAY_CARD"
    assert plan.actions[0].entity_id == 501
    assert any("play_minion_or_location(" in a for a in ctrl.action_log)

    # Rope emergency also bypasses LLM on active Discover choice modal
    choice_state = _make_state(
        turn=6,
        mana=4,
        active_choice=ActiveChoice(
            choice_id=14,
            choice_type="GENERAL",
            player_id=1,
            count_min=1,
            count_max=1,
            source_entity_id=10,
            source_name="发现",
            tasklist_id=1,
            ui_ready=True,
            cards=[
                ChoiceCard(0, 601, "CS2_029", "火球术", 4, None, None, "Spell", "造成6点伤害。", False),
                ChoiceCard(1, 602, "CS2_032", "烈焰风暴", 7, None, None, "Spell", "对所有敌方随从造成4点伤害。", False),
            ],
        ),
    )
    ch_plan = orch.plan_and_act_choice(choice_state)
    assert llm_calls["choice"] == 0
    assert ch_plan is not None
    assert ch_plan.source == "heuristic"


# ---------------------------------------------------------------------------
# 4. Overlay Adapter `_enrich_actions_for_overlay` + `build_overlay_state_from_match`
# ---------------------------------------------------------------------------


def test_overlay_adapter_enriches_slots_and_builds_valid_overlay_arrows() -> None:
    state = _make_state(
        turn=8,
        mana=8,
        my_hand=[
            {"entity_id": 201, "card_id": "CS2_029", "name": "火球术", "cost": 4, "type": "Spell"},
            {"entity_id": 202, "card_id": "CS2_182", "name": "冰风雪人", "cost": 4, "type": "Minion"},
            {"entity_id": 203, "card_id": "GDB_138", "name": "神性圣契", "cost": 1, "type": "Spell"},
            {"entity_id": 204, "card_id": "YOG_502", "name": "清理污染", "cost": 4, "type": "Spell"},
        ],
        my_board=[
            {"entity_id": 301, "kind": "minion", "name": "血沼迅猛龙", "atk": 3, "hp": 2},
            {"entity_id": 302, "kind": "location", "name": "童话林地", "atk": None, "hp": 2},
        ],
        opp_board=[
            {"entity_id": 401, "kind": "minion", "name": "森金持盾卫士", "atk": 3, "hp": 5},
            {"entity_id": 402, "kind": "minion", "name": "水元素", "atk": 3, "hp": 6},
        ],
    )
    actions = [
        PlannedAction(kind="FORGE", entity_id=204, card_name="清理污染"),
        PlannedAction(kind="PLAY_CARD", entity_id=202, position=2, card_name="冰风雪人"),
        PlannedAction(kind="PLAY_CARD", entity_id=203, target_id=301, card_name="神性圣契", target_name="血沼迅猛龙"),
        PlannedAction(kind="PLAY_CARD", entity_id=201, target_id=11, card_name="火球术", target_name="Warrior"),
        PlannedAction(kind="ATTACK", entity_id=301, target_id=402, card_name="血沼迅猛龙", target_name="水元素"),
        PlannedAction(kind="ATTACK", entity_id=10, target_id=11, card_name="Mage", target_name="Warrior"),
        PlannedAction(kind="END_TURN"),
    ]

    enriched = _enrich_actions_for_overlay(actions, state)
    assert enriched[0]["hand_slot"] == 4
    assert enriched[1]["hand_slot"] == 2 and enriched[1]["board_pos"] == 2
    assert enriched[2]["hand_slot"] == 3 and enriched[2]["target_type"] == "my_minion" and enriched[2]["target_slot"] == 1
    assert enriched[3]["hand_slot"] == 1 and enriched[3]["target_type"] == "opp_hero"
    assert enriched[4]["board_slot"] == 1 and enriched[4]["attacker_slot"] == 1
    assert enriched[4]["target_type"] == "opp_minion" and enriched[4]["target_slot"] == 2
    assert enriched[5]["attacker_type"] == "my_hero" and enriched[5]["is_hero"] is True
    assert enriched[5]["target_type"] == "opp_hero"

    plan = TurnDecisionPlan(
        coach_summary="测试覆盖层箭头映射",
        opponent_read="防战",
        actions=actions,
        source="heuristic",
    )
    adapter = _OverlayPlanAdapter(plan, state)
    ov_state = build_overlay_state_from_match(
        state,
        tactical_report=None,
        decision_plan=adapter,
        mode="AUTOPLAY",
        status_text="Turn 8",
    )

    # 6 arrows (END_TURN produces step text without arrow)
    assert len(ov_state.visual_arrows) == 6
    a_forge, a_minion, a_buff, a_fireball, a_trade, a_hero_atk = ov_state.visual_arrows
    assert (a_forge.src_bx, a_forge.src_by) == hand_slot_coords(4, 4)
    assert (a_forge.dst_bx, a_forge.dst_by) == MY_DECK_COORDS
    assert (a_minion.src_bx, a_minion.src_by) == hand_slot_coords(2, 4)
    assert (a_minion.dst_bx, a_minion.dst_by) == board_slot_coords(2, 3, is_opponent=False)
    assert (a_buff.dst_bx, a_buff.dst_by) == board_slot_coords(1, 2, is_opponent=False)
    assert (a_fireball.dst_bx, a_fireball.dst_by) == OPP_HERO_COORDS
    assert (a_trade.src_bx, a_trade.src_by) == board_slot_coords(1, 2, is_opponent=False)
    assert (a_trade.dst_bx, a_trade.dst_by) == board_slot_coords(2, 2, is_opponent=True)
    assert (a_hero_atk.src_bx, a_hero_atk.src_by) == MY_HERO_COORDS
    assert (a_hero_atk.dst_bx, a_hero_atk.dst_by) == OPP_HERO_COORDS


# ---------------------------------------------------------------------------
# 5. MatchStateTracker(enable_intra_turn=True) vs Default Backwards Compatibility
# ---------------------------------------------------------------------------


def test_match_state_tracker_intra_turn_vs_default_backwards_compat() -> None:
    setup_and_turn1 = """\
D 12:00:00.000 GameState.DebugPrintPower() - CREATE_GAME
D 12:00:00.000 GameState.DebugPrintPower() -     GameEntity EntityID=1
D 12:00:00.000 GameState.DebugPrintPower() -         tag=CARDTYPE value=GAME
D 12:00:00.000 GameState.DebugPrintPower() -         tag=ZONE value=PLAY
D 12:00:00.000 GameState.DebugPrintPower() -         tag=ENTITY_ID value=1
D 12:00:00.000 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]
D 12:00:00.000 GameState.DebugPrintPower() -         tag=CONTROLLER value=1
D 12:00:00.000 GameState.DebugPrintPower() -         tag=CARDTYPE value=PLAYER
D 12:00:00.000 GameState.DebugPrintPower() -         tag=PLAYER_ID value=1
D 12:00:00.000 GameState.DebugPrintPower() -         tag=HERO_ENTITY value=10
D 12:00:00.000 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1
D 12:00:00.000 GameState.DebugPrintPower() -         tag=FIRST_PLAYER value=1
D 12:00:00.000 GameState.DebugPrintPower() -         tag=RESOURCES value=3
D 12:00:00.000 GameState.DebugPrintPower() -         tag=ZONE value=PLAY
D 12:00:00.000 GameState.DebugPrintPower() -         tag=ENTITY_ID value=2
D 12:00:00.000 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=1 lo=2]
D 12:00:00.000 GameState.DebugPrintPower() -         tag=CONTROLLER value=2
D 12:00:00.000 GameState.DebugPrintPower() -         tag=CARDTYPE value=PLAYER
D 12:00:00.000 GameState.DebugPrintPower() -         tag=PLAYER_ID value=2
D 12:00:00.000 GameState.DebugPrintPower() -         tag=HERO_ENTITY value=11
D 12:00:00.000 GameState.DebugPrintPower() -         tag=ZONE value=PLAY
D 12:00:00.000 GameState.DebugPrintPower() -         tag=ENTITY_ID value=3
D 12:00:00.000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=10 CardID=HERO_08
D 12:00:00.000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:00.000 GameState.DebugPrintPower() -     tag=CARDTYPE value=HERO
D 12:00:00.000 GameState.DebugPrintPower() -     tag=HEALTH value=30
D 12:00:00.000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:00.000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=10
D 12:00:00.000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=11 CardID=HERO_01
D 12:00:00.000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:00.000 GameState.DebugPrintPower() -     tag=CARDTYPE value=HERO
D 12:00:00.000 GameState.DebugPrintPower() -     tag=HEALTH value=30
D 12:00:00.000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:00.000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=11
D 12:00:00.000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=20 CardID=CS2_023
D 12:00:00.000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:00.000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL
D 12:00:00.000 GameState.DebugPrintPower() -     tag=COST value=2
D 12:00:00.000 GameState.DebugPrintPower() -     tag=ZONE value=HAND
D 12:00:00.000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=1
D 12:00:00.000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=20
D 12:00:00.000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=21 CardID=CS2_029
D 12:00:00.000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:00.000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL
D 12:00:00.000 GameState.DebugPrintPower() -     tag=COST value=4
D 12:00:00.000 GameState.DebugPrintPower() -     tag=ZONE value=SETASIDE
D 12:00:00.000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=21
D 12:00:00.000 GameState.DebugPrintGame() - PlayerID=1, PlayerName=Local#1
D 12:00:00.000 GameState.DebugPrintGame() - PlayerID=2, PlayerName=Enemy#2
D 12:00:00.100 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=STATE value=RUNNING
D 12:00:00.100 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=TURN value=1
D 12:00:00.100 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=STEP value=MAIN_ACTION
D 12:00:00.200 GameState.DebugPrintOptions() - id=1
D 12:00:00.200 GameState.DebugPrintOptions() -   option 0 type=END_TURN mainEntity= error=INVALID errorParam=
D 12:00:00.200 GameState.DebugPrintOptions() -   option 1 type=POWER mainEntity=[entityName=远古雕文 id=20 zone=HAND zonePos=1 cardId=CS2_023 player=1] error=NONE errorParam=
"""
    discover_wait_chunk = """\
D 12:00:01.000 GameState.SendOption() - selectedOption=1 selectedSubOption=-1 selectedTarget=0 selectedPosition=0
D 12:00:01.100 GameState.DebugPrintEntityChoices() - id=3 Player=Local#1 TaskList=10 ChoiceType=GENERAL CountMin=1 CountMax=1
D 12:00:01.100 GameState.DebugPrintEntityChoices() -   Source=[entityName=远古雕文 id=20 zone=PLAY zonePos=0 cardId=CS2_023 player=1]
D 12:00:01.100 GameState.DebugPrintEntityChoices() -   Entities[0]=[entityName=火球术 id=21 zone=SETASIDE zonePos=0 cardId=CS2_029 player=1]
D 12:00:01.120 ChoiceCardMgr.WaitThenShowChoices() - id=3 WAIT for taskList 10
"""
    discover_begin_chunk = """\
D 12:00:01.500 ChoiceCardMgr.WaitThenShowChoices() - id=3 BEGIN
"""
    after_choice_options_chunk = """\
D 12:00:02.000 GameState.SendChoices() - id=3 ChoiceType=GENERAL
D 12:00:02.000 GameState.SendChoices() -   m_chosenEntities[0]=[entityName=火球术 id=21 zone=SETASIDE zonePos=0 cardId=CS2_029 player=1]
D 12:00:02.200 GameState.DebugPrintOptions() - id=2
D 12:00:02.200 GameState.DebugPrintOptions() -   option 0 type=END_TURN mainEntity= error=INVALID errorParam=
"""

    legacy_tracker = MatchStateTracker()
    intra_tracker = MatchStateTracker(enable_intra_turn=True)
    assert legacy_tracker.enable_intra_turn is False
    assert intra_tracker.enable_intra_turn is True

    # Initial Turn 1 MAIN_ACTION: BOTH trackers emit ("turn", 1)
    _, ev_leg = legacy_tracker.feed(setup_and_turn1)
    _, ev_int = intra_tracker.feed(setup_and_turn1)
    assert [(e.kind, e.turn) for e in ev_leg] == [("turn", 1)]
    assert [(e.kind, e.turn) for e in ev_int] == [("turn", 1)]

    # Discover modal still waiting (WAIT, ui_ready=False): NEITHER emits yet
    _, ev_leg = legacy_tracker.feed(discover_wait_chunk)
    _, ev_int = intra_tracker.feed(discover_wait_chunk)
    assert ev_leg == []
    assert ev_int == []

    # Discover modal becomes ui_ready (BEGIN): intra emits choice(id=3), default stays silent!
    _, ev_leg = legacy_tracker.feed(discover_begin_chunk)
    _, ev_int = intra_tracker.feed(discover_begin_chunk)
    assert ev_leg == []
    assert [(e.kind, e.choice_id) for e in ev_int] == [("choice", 3)]

    # Choice sent & new DebugPrintOptions(id=2) arrives: intra emits options(id=2), default stays silent!
    _, ev_leg = legacy_tracker.feed(after_choice_options_chunk)
    _, ev_int = intra_tracker.feed(after_choice_options_chunk)
    assert ev_leg == []
    assert [(e.kind, e.options_id) for e in ev_int] == [("options", 2)]


# ---------------------------------------------------------------------------
# 6. All New CLI Flags Parsing & Dispatch (`ai_hearthstone/cli.py`)
# ---------------------------------------------------------------------------


def test_cli_new_flags_parse_and_dispatch(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    parser = cli_mod.build_parser()

    # Verify default values
    defaults = parser.parse_args([])
    assert defaults.autoplay is False
    assert defaults.heuristic_only is False
    assert defaults.simulate_input is False
    assert defaults.overlay is False
    assert defaults.auto_queue is False
    assert defaults.speed is None
    assert defaults.benchmark is None
    assert defaults.benchmark_json is None
    assert defaults.sync_all_decks is False

    # Verify full autoplay + overlay + simulate + speed flag parsing
    parsed = parser.parse_args(
        [
            "--autoplay",
            "--heuristic-only",
            "--simulate-input",
            "--overlay",
            "--auto-queue",
            "--speed",
            "0.75",
        ]
    )
    assert parsed.autoplay is True
    assert parsed.heuristic_only is True
    assert parsed.simulate_input is True
    assert parsed.overlay is True
    assert parsed.auto_queue is True
    assert parsed.speed == 0.75

    # Verify --benchmark (no arg -> "__DEFAULT__" vs explicit path) and --sync-all-decks
    b_default = parser.parse_args(["--benchmark"])
    assert b_default.benchmark == "__DEFAULT__"
    b_path = parser.parse_args(["--benchmark", "samples/sample_power.log", "--benchmark-json", "out.json"])
    assert b_path.benchmark == "samples/sample_power.log"
    assert b_path.benchmark_json == "out.json"
    s_args = parser.parse_args(["--sync-all-decks", "--dry-run"])
    assert s_args.sync_all_decks is True
    assert s_args.dry_run is True

    # Verify cli.main() dispatches properly to tail_and_watch, benchmark, and sync_all_decks
    fake_cfg = {
        "decks_dir": str(tmp_path / "decks"),
        "card_locale": "zhCN",
        "mode": "coach",
        "overlay_enabled": False,
        "auto_queue_next": False,
        "autoplay_speed": 1.0,
        "include_card_text": True,
        "power_log_path": "",
        "_logs_dir": "",
    }
    monkeypatch.setattr(cli_mod, "load_config", lambda _p=None: dict(fake_cfg))
    monkeypatch.setattr(cli_mod, "init_card_db", lambda locale="zhCN": {})

    captured_watch: dict[str, Any] = {}

    def _fake_tail_and_watch(cfg: dict[str, Any], db: dict[str, Any], **kwargs: Any) -> None:
        captured_watch["cfg"] = cfg
        captured_watch["kwargs"] = kwargs

    monkeypatch.setattr(cli_mod, "tail_and_watch", _fake_tail_and_watch)

    rc = cli_mod.main(
        [
            "--autoplay",
            "--heuristic-only",
            "--simulate-input",
            "--overlay",
            "--auto-queue",
            "--speed",
            "0.10",  # Clamped to 0.25 minimum
        ]
    )
    assert rc == 0
    assert captured_watch["cfg"]["mode"] == "autoplay"
    assert captured_watch["cfg"]["autoplay_speed"] == 0.25
    assert captured_watch["cfg"]["overlay_enabled"] is True
    assert captured_watch["cfg"]["auto_queue_next"] is True
    assert captured_watch["kwargs"]["mode"] == "autoplay"
    assert captured_watch["kwargs"]["heuristic_only"] is True
    assert captured_watch["kwargs"]["simulate_input"] is True
    assert captured_watch["kwargs"]["overlay_enabled"] is True
    assert captured_watch["kwargs"]["auto_queue_next"] is True

    # Dispatch --benchmark
    bench_calls: list[tuple[str, str | None]] = []
    import ai_hearthstone.benchmark as bench_mod

    monkeypatch.setattr(
        bench_mod,
        "run_benchmark_cli",
        lambda target, cfg, db, json_out=None: (bench_calls.append((target, json_out)), 0)[1],
    )
    assert cli_mod.main(["--benchmark"]) == 0
    assert bench_calls[-1] == ("", None)
    assert cli_mod.main(["--benchmark", "samples/sample_power.log", "--benchmark-json", "report.json"]) == 0
    assert bench_calls[-1] == ("samples/sample_power.log", "report.json")

    # Dispatch --sync-all-decks
    sync_calls: list[tuple[bool, bool]] = []
    monkeypatch.setattr(
        cli_mod,
        "cmd_sync_all_decks",
        lambda cfg, db, store, dry_run=True, reanalyze=False: (sync_calls.append((dry_run, reanalyze)), 0)[1],
    )
    assert cli_mod.main(["--sync-all-decks"]) == 0
    assert sync_calls[-1] == (True, False)
    assert cli_mod.main(["--sync-all-decks", "--reanalyze"]) == 0
    assert sync_calls[-1] == (False, True)


def test_2026_choose_one_hero_power_and_suboption_minion_server_legality() -> None:
    """Regression test for real 2026 logs: Guff's Choose-One Hero Power (`AV_205p`) and Old God (`BE_009`) sub_options."""
    from ai_hearthstone.benchmark import _verify_action_against_options
    from ai_hearthstone.solver import analyze_tactics
    from ai_hearthstone.strategy import heuristic_turn_plan

    # 1. Wildheart Guff Hero Power (`AV_205p` 培育) MUST select a valid sub_option (0 or 1), NEVER -1!
    guff_opts = {
        "options_id": 44,
        "is_active": True,
        "can_end_turn": True,
        "end_turn_option_index": 0,
        "options": [
            {"option_index": 0, "action_type": "END_TURN", "entity_id": None, "targets": [], "sub_options": []},
            {
                "option_index": 1,
                "action_type": "HERO_POWER",
                "entity_id": 136,
                "card_id": "AV_205p",
                "name": "培育",
                "zone": "PLAY",
                "zone_pos": 0,
                "cost": 2,
                "targets": [],
                "sub_options": [
                    {"index": 0, "entity_id": 137, "card_id": "AV_205pb", "name": "山谷植根", "text": "抽一张牌。", "targets": []},
                    {"index": 1, "entity_id": 138, "card_id": "AV_205a", "name": "冰雪绽放", "text": "获得一个空的法力水晶。", "targets": []},
                ],
            },
        ],
    }
    guff_state = _make_state(turn=8, mana=2, opp_hp=25, my_hand=[], legal_options=guff_opts)
    guff_state["my_hero"]["max_mana"] = 8
    guff_state["my_hero"]["hero_power"] = {
        "entity_id": 136,
        "card_id": "AV_205p",
        "name": "培育",
        "cost": 2,
        "exhausted": False,
        "text": "抉择：抽一张牌；或者获得一个空的法力水晶。",
    }
    guff_plan = heuristic_turn_plan(guff_state)
    assert guff_plan.actions[0].kind == "HERO_POWER"
    assert guff_plan.actions[0].option_index == 1
    assert guff_plan.actions[0].sub_option in (0, 1)
    assert _verify_action_against_options(guff_plan.actions[0], guff_opts) is None

    # Execute Choose-One Hero Power in simulate=True mode -> clicks Hero Power AND modal sub-option!
    ctrl = HumanController(simulate=True, rng=random.Random(12))
    assert ctrl.execute_planned_action(guff_plan.actions[0], guff_state) is True
    assert any(a.startswith("execute_choice(") for a in ctrl.action_log)
    assert any(a.startswith("use_hero_power(") for a in ctrl.action_log)

    # 2. Old God / Mastermind minion (`BE_009`) whose server option is ACTIVATE with sub_options MUST NOT ATTACK!
    yogg_opts = {
        "options_id": 55,
        "is_active": True,
        "can_end_turn": True,
        "end_turn_option_index": 0,
        "options": [
            {"option_index": 0, "action_type": "END_TURN", "entity_id": None, "targets": [], "sub_options": []},
            {
                "option_index": 7,
                "action_type": "ACTIVATE",
                "entity_id": 30,
                "card_id": "BE_009",
                "name": "古神主谋尤格-萨隆",
                "zone": "PLAY",
                "zone_pos": 1,
                "cost": 9,
                "targets": [],
                "sub_options": [
                    {"index": 0, "entity_id": 236, "card_id": "BE_009t1", "name": "尤格-萨隆的头脑", "text": "", "targets": []},
                    {"index": 1, "entity_id": 238, "card_id": "BE_009t3", "name": "尤格-萨隆的崛起", "text": "", "targets": []},
                ],
            },
        ],
    }
    yogg_state = _make_state(
        turn=14,
        mana=0,
        opp_hp=5,
        my_hand=[],
        my_board=[
            {
                "entity_id": 30,
                "kind": "minion",
                "card_id": "BE_009",
                "name": "古神主谋尤格-萨隆",
                "atk": 7,
                "hp": 5,
                "tags": [],
                "attack_budget": 1,
                "can_attack_face": True,
            }
        ],
        legal_options=yogg_opts,
    )
    yogg_tac = analyze_tactics(yogg_state)
    assert yogg_tac.has_lethal is False
    yogg_plan = heuristic_turn_plan(yogg_state, tactical=yogg_tac)
    assert all(not (a.kind == "ATTACK" and a.entity_id == 30) for a in yogg_plan.actions)
    assert _verify_action_against_options(yogg_plan.actions[0], yogg_opts) is None

