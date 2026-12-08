"""Targeted regression tests locking in all P0 & P1 adversarial review fixes."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from hearthstone.enums import CardClass, CardType, GameTag, Zone

from ai_hearthstone.autoplay import AutoplayOrchestrator
from ai_hearthstone.formatter import build_mulligan_prompt, build_turn_prompt
from ai_hearthstone.geometry import BoardGeometry, ClientRect
from ai_hearthstone.human_input import HumanController
from ai_hearthstone.overlay import build_overlay_state_from_match
from ai_hearthstone.parser import extract_game_state
from ai_hearthstone.solver import analyze_tactics
from ai_hearthstone.strategy import PlannedAction, does_action_require_reobserve, heuristic_turn_plan


def test_p0_target_modal_click_target_and_friendly_battlecry_shift() -> None:
    ctrl = HumanController(simulate=True, rect=ClientRect(0, 0, 1920, 1080))
    geo = ctrl.get_geometry()
    pos = ctrl.click_target(geo.opp_board_slot(0, 2))
    assert pos[0] > 0 and any("click_target(" in entry for entry in ctrl.action_log)

    # Playing a friendly minion at slot 1 shifts existing friendly board slot 0 -> slot 1 on a 2-minion board
    state = {
        "my_hero": {"entity_id": 10},
        "opp_hero": {"entity_id": 11},
        "my_hand": [{"entity_id": 20, "name": "阿古斯防御者", "type": "Minion", "cost": 4}],
        "my_board": [{"entity_id": 30, "name": "雪人", "kind": "minion", "atk": 4, "hp": 5}],
        "opp_board": [],
    }
    act = PlannedAction(kind="PLAY_CARD", entity_id=20, position=1, target_id=30, card_name="阿古斯防御者")
    assert ctrl.execute_planned_action(act, state) is True
    expected_shifted = geo.my_board_slot(1, 2)
    click_events = [e for e in ctrl.event_trace if e.get("type") == "move" and "my_board[1/2]" in str(e.get("target_label", ""))]
    assert click_events and abs(click_events[-1]["end"][0] - expected_shifted.sx) <= expected_shifted.rx_safe + 4


def test_p0_parser_intrinsic_can_attack_face_and_hero_tags() -> None:
    class Player:
        def __init__(self, eid: int, pid: int, name: str, tags: dict) -> None:
            self.id = eid
            self.player_id = pid
            self.name = name
            self.tags = tags

    def ent(eid: int, cid: str, tags: dict) -> SimpleNamespace:
        return SimpleNamespace(id=eid, card_id=cid, tags=tags)

    p1 = Player(2, 1, "Me#1", {GameTag.CONTROLLER: 1, GameTag.RESOURCES: 6, GameTag.CURRENT_PLAYER: 1, GameTag.HERO_ENTITY: 10})
    p2 = Player(3, 2, "Opp#2", {GameTag.CONTROLLER: 2, GameTag.RESOURCES: 6, GameTag.HERO_ENTITY: 11})
    entities = [
        p1,
        p2,
        ent(10, "HERO_01", {GameTag.CARDTYPE: CardType.HERO, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.CLASS: CardClass.WARRIOR, GameTag.HEALTH: 30, GameTag.ATK: 5, GameTag.FROZEN: 1}),
        ent(11, "HERO_08", {GameTag.CARDTYPE: CardType.HERO, GameTag.CONTROLLER: 2, GameTag.ZONE: Zone.PLAY, GameTag.CLASS: CardClass.MAGE, GameTag.HEALTH: 6}),
        ent(20, "CS2_182", {GameTag.CARDTYPE: CardType.MINION, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.ZONE_POSITION: 1, GameTag.ATK: 6, GameTag.HEALTH: 6, GameTag.NUM_TURNS_IN_PLAY: 1}),
        ent(21, "CS2_008", {GameTag.CARDTYPE: CardType.SPELL, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.HAND, GameTag.ZONE_POSITION: 1, GameTag.COST: 0}),
        ent(22, "CS2_065", {GameTag.CARDTYPE: CardType.MINION, GameTag.CONTROLLER: 2, GameTag.ZONE: Zone.PLAY, GameTag.ZONE_POSITION: 1, GameTag.ATK: 1, GameTag.HEALTH: 1, GameTag.TAUNT: 1}),
    ]
    db = {
        "CS2_182": SimpleNamespace(id="CS2_182", name="冰风雪人", description=""),
        "CS2_008": SimpleNamespace(id="CS2_008", name="月火术", description="造成$1点伤害。"),
        "CS2_065": SimpleNamespace(id="CS2_065", name="虚空行者", description="嘲讽"),
    }
    game = SimpleNamespace(entities=entities, tags={GameTag.TURN: 7})
    state = extract_game_state(game, my_player_id=1, db=db)

    # Friendly hero Frozen tag is present, and friendly Yeti keeps intrinsic can_attack_face=True despite enemy Taunt!
    assert "Frozen" in state["my_hero"]["tags"]
    assert state["my_hero"]["face_blocked_by_taunt"] is True
    assert state["my_board"][0]["can_attack_face"] is True

    # Solver finds Moonfire (clears 1/1 Taunt) + 6/6 Yeti face = 6 lethal!
    report = analyze_tactics(state)
    assert report.has_lethal is True
    assert report.lethal_damage >= 6


def test_p0_structured_mulligan_prompt_includes_entity_ids_and_slot_guard() -> None:
    state = {
        "turn": 1,
        "phase": "mulligan",
        "is_first_player": True,
        "my_player": "Me#1",
        "opp_player": "Opp#2",
        "my_hero": {"entity_id": 10, "name": "Warrior", "hp": 30, "max_hp": 30, "armor": 0, "atk": 0, "mana": 0, "max_mana": 0, "hand_count": 3, "deck_count": 27},
        "opp_hero": {"entity_id": 11, "name": "Priest", "hp": 30, "max_hp": 30, "armor": 0, "atk": 0, "mana": 0, "max_mana": 0, "hand_count": 4, "deck_count": 26},
        "my_hand": [
            {"entity_id": 41, "card_id": "CS2_106", "name": "炽炎战斧", "cost": 2, "atk": 3, "hp": 2, "type": "Weapon", "is_coin": False},
            {"entity_id": 42, "card_id": "EX1_606", "name": "盾牌格挡", "cost": 2, "type": "Spell", "is_coin": False},
            {"entity_id": 43, "card_id": "TTN_811", "name": "首席管理官奥丁", "cost": 9, "atk": 8, "hp": 8, "type": "Minion", "is_coin": False},
        ],
        "my_board": [],
        "opp_board": [],
    }
    prompt = build_mulligan_prompt(state)
    assert "[entity_id=41]" in prompt
    assert "[entity_id=42]" in prompt
    assert "[entity_id=43]" in prompt

    class _SlotReturningCoach:
        def ask_structured_mulligan(self, _prompt: str) -> dict[str, Any]:
            # Simulates an LLM mistakenly returning 1-based slots [1, 2] instead of [41, 42]
            return {"match_plan": "控场", "keep_entity_ids": [1, 2], "coach_summary": "留1和2"}

    orch = AutoplayOrchestrator(mode="autoplay", coach=_SlotReturningCoach(), simulate_input=True)
    plan, _ = orch.plan_and_act_mulligan(state)
    assert plan.actions[0].keep_entity_ids == [41, 42]


def test_p0_overlay_reads_opp_hand_secrets_archetype_and_warnings() -> None:
    state = {
        "turn": 6,
        "phase": "play",
        "my_hero": {"entity_id": 10, "name": "Warrior", "hp": 14, "armor": 0, "mana": 6, "max_mana": 6},
        "opp_hero": {"entity_id": 11, "name": "Mage", "hp": 25, "armor": 0, "secrets": ["Hidden Secret"]},
        "opp_archetype": {"archetype": "星灵灌注法", "confidence": "high"},
        "opp_hand": [{"slot": 1, "turn_drawn": 1, "kept_in_mulligan": True}],
        "secret_analysis": [
            {
                "secret_class": "Mage",
                "candidates": [{"card_id": "EX1_287", "name": "法术反制"}],
                "probe_advice": "先用低费法术测法反",
            }
        ],
        "my_hand": [],
        "my_board": [],
        "opp_board": [],
    }
    tactical = SimpleNamespace(
        has_lethal=False,
        danger_level="LETHAL_IF_TAUNT_SILENCED",
        danger_summary="沉默嘲讽即叫杀",
    )
    ov = build_overlay_state_from_match(state, tactical_report=tactical)
    assert "星灵灌注法" in ov.opp_archetype
    assert len(ov.opp_hand_badges) == 1
    assert any("法术反制" in s for s in ov.secret_summary)
    assert ov.danger_level == "LETHAL_IF_TAUNT_SILENCED"


def test_p1_pending_queue_drains_without_extra_llm_calls_and_forge_reobserves() -> None:
    assert does_action_require_reobserve("FORGE", None, {"opp_hero": {}}) is True

    calls = 0

    class _CountingCoach:
        def ask_structured_turn(self, _prompt: str, timeout: float | None = None) -> dict[str, Any]:
            nonlocal calls
            calls += 1
            return {
                "opponent_read": "无奥秘",
                "coach_summary": "先打雪人再结束回合",
                "actions": [
                    {"kind": "PLAY_CARD", "entity_id": 50, "card_name": "冰风雪人", "position": 1},
                    {"kind": "END_TURN"},
                ],
            }

    state_opt1 = {
        "turn": 4,
        "phase": "play",
        "my_player": "Me",
        "opp_player": "Opp",
        "my_hero": {"entity_id": 10, "name": "Warrior", "hp": 30, "armor": 0, "mana": 4, "max_mana": 4, "hand_count": 1, "deck_count": 20},
        "opp_hero": {"entity_id": 11, "name": "Priest", "hp": 30, "armor": 0, "hand_count": 4, "deck_count": 20, "secrets": []},
        "my_hand": [{"entity_id": 50, "card_id": "CS2_182", "name": "冰风雪人", "cost": 4, "atk": 4, "hp": 5, "type": "Minion", "text": ""}],
        "my_board": [],
        "opp_board": [],
        "legal_options": {
            "options_id": 10,
            "is_active": True,
            "ui_ready": True,
            "can_end_turn": True,
            "end_turn_option_index": 0,
            "options": [
                {"option_index": 0, "action_type": "END_TURN", "entity_id": None, "name": "End Turn"},
                {"option_index": 1, "action_type": "PLAY_CARD", "entity_id": 50, "name": "冰风雪人", "cost": 4, "can_choose_position": True},
            ],
        },
    }
    orch = AutoplayOrchestrator(mode="autoplay", coach=_CountingCoach(), simulate_input=True)
    orch.plan_and_act_turn(state_opt1, is_reobserve=False)
    assert calls == 1
    assert len(orch.pending_actions) == 1 and orch.pending_actions[0].kind == "END_TURN"

    # Second settled options_id drains cached END_TURN with ZERO extra LLM calls!
    state_opt2 = {
        **state_opt1,
        "my_hero": {**state_opt1["my_hero"], "mana": 0, "hand_count": 0},
        "my_hand": [],
        "my_board": [{"entity_id": 50, "name": "冰风雪人", "kind": "minion", "atk": 4, "hp": 5, "tags": ["Exhausted"]}],
        "legal_options": {
            "options_id": 11,
            "is_active": True,
            "ui_ready": True,
            "can_end_turn": True,
            "end_turn_option_index": 0,
            "options": [
                {"option_index": 0, "action_type": "END_TURN", "entity_id": None, "name": "End Turn"},
            ],
        },
    }
    orch.plan_and_act_turn(state_opt2, is_reobserve=True)
    assert calls == 1  # Zero redundant LLM calls!
    assert orch.last_acted_options_id == 11


def test_p1_hero_taunt_recoil_and_secret_aware_lethal_guard() -> None:
    # Hero has 2 HP and 5 Atk against a 3/5 Taunt -> swinging kills friendly hero -> NOT lethal!
    state_recoil = {
        "turn": 8,
        "my_hero": {"entity_id": 10, "name": "Warrior", "hp": 2, "armor": 0, "atk": 5, "mana": 0, "weapon": {"atk": 5, "durability": 2}},
        "opp_hero": {"entity_id": 11, "name": "Priest", "hp": 4, "armor": 0, "secrets": []},
        "my_hand": [],
        "my_board": [{"entity_id": 20, "name": "雪人", "kind": "minion", "atk": 4, "hp": 5, "attack_budget": 1, "can_attack_face": True}],
        "opp_board": [{"entity_id": 30, "name": "嘲讽怪", "kind": "minion", "atk": 3, "hp": 5, "tags": ["Taunt"]}],
    }
    rep = analyze_tactics(state_recoil)
    assert rep.has_lethal is False

    # Enemy has Ice Barrier candidate -> heuristic_turn_plan must NOT blindly fire source="lethal_solver"
    state_secret = {
        "turn": 8,
        "my_hero": {"entity_id": 10, "name": "Warrior", "hp": 30, "armor": 0, "atk": 0, "mana": 0},
        "opp_hero": {"entity_id": 11, "name": "Mage", "hp": 5, "armor": 0, "secrets": ["Hidden Secret"]},
        "secret_analysis": [{"secret_class": "Mage", "candidates": [{"card_id": "EX1_289", "name": "寒冰护体"}]}],
        "my_hand": [],
        "my_board": [{"entity_id": 20, "name": "大怪", "kind": "minion", "atk": 5, "hp": 5, "attack_budget": 1, "can_attack_face": True}],
        "opp_board": [],
    }
    plan = heuristic_turn_plan(state_secret)
    assert plan.source != "lethal_solver"
