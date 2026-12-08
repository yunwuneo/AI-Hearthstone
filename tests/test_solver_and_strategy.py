"""Comprehensive unit and integration tests for `ai_hearthstone.solver` and `ai_hearthstone.strategy`."""

from __future__ import annotations

from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any

from ai_hearthstone.parser import extract_game_state, parse_log_content
from ai_hearthstone.solver import TacticalReport, analyze_tactics
from ai_hearthstone.strategy import (
    PlannedAction,
    TurnDecisionPlan,
    build_llm_verified_plan,
    choose_smart_board_position,
    does_action_require_reobserve,
    heuristic_choice,
    heuristic_mulligan,
    heuristic_turn_plan,
    validate_and_ground_actions,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_LOG = PROJECT_ROOT / "samples" / "sample_power.log"


def _base_state(
    *,
    my_hp: int = 30,
    my_armor: int = 0,
    my_atk: int = 0,
    mana: int = 10,
    opp_hp: int = 30,
    opp_armor: int = 0,
    my_class: str = "Warrior",
    opp_class: str = "Mage",
    my_hand: list[dict[str, Any]] | None = None,
    my_board: list[dict[str, Any]] | None = None,
    opp_board: list[dict[str, Any]] | None = None,
    my_weapon: dict[str, Any] | None = None,
    opp_weapon: dict[str, Any] | None = None,
    my_hp_power: dict[str, Any] | None = None,
    opp_hp_power: dict[str, Any] | None = None,
    my_auras: list[dict[str, Any]] | None = None,
    opp_secrets: list[str] | None = None,
    spell_power: int = 0,
) -> dict[str, Any]:
    hand_list = my_hand or []
    return {
        "turn": 10,
        "phase": "play",
        "step": "MAIN_ACTION",
        "is_first_player": True,
        "is_my_turn": True,
        "my_player_id": 1,
        "my_player": "Me#1",
        "opp_player": "Opp#2",
        "my_hero": {
            "entity_id": 10,
            "name": my_class,
            "hp": my_hp,
            "max_hp": 30,
            "armor": my_armor,
            "atk": my_atk,
            "mana": mana,
            "max_mana": max(mana, 1),
            "spell_power": spell_power,
            "hero_power": my_hp_power,
            "weapon": my_weapon,
            "secrets": [],
            "secret_details": [],
            "auras": my_auras or [],
            "hand_count": len(hand_list),
            "deck_count": 15,
        },
        "opp_hero": {
            "entity_id": 11,
            "name": opp_class,
            "hp": opp_hp,
            "max_hp": 30,
            "armor": opp_armor,
            "atk": 0,
            "mana": 0,
            "max_mana": 8,
            "spell_power": 0,
            "hero_power": opp_hp_power,
            "weapon": opp_weapon,
            "secrets": opp_secrets or [],
            "secret_details": [{"card_id": "", "name": s, "text": ""} for s in (opp_secrets or [])],
            "auras": [],
            "hand_count": 4,
            "deck_count": 15,
        },
        "my_hand": hand_list,
        "my_board": my_board or [],
        "opp_board": opp_board or [],
        "my_played_cards": [],
        "opp_revealed_cards": [],
    }


# ===========================================================================
# 1. Exact Combat Mechanics: Taunt, Divine Shield, Reborn, Poisonous, Rush, Elusive
# ===========================================================================


def test_taunt_divine_shield_reborn_poisonous_and_rush_rules() -> None:
    # Enemy has a 2/2 [Taunt, Divine Shield, Reborn] ("吵吵模组/奇利亚斯式").
    # Clearing it requires 4 hits:
    #   Hit 1: pops Divine Shield (blocks Poisonous!)
    #   Hit 2: kills 2 HP -> Reborn resurrects at 1 HP WITH base Taunt + base Divine Shield!
    #   Hit 3: pops Reborn's restored Divine Shield
    #   Hit 4: kills the 1 HP Reborn body!
    # Rush minion CANNOT hit face even after Taunt dies!
    state = _base_state(
        opp_hp=6,
        my_board=[
            # Poisonous minion: blocked on 1st hit by Divine Shield!
            {"entity_id": 21, "name": "剧毒蜘蛛", "atk": 1, "hp": 2, "tags": ["Poisonous"], "attack_budget": 1, "can_attack_face": True},
            # Rush Windfury minion (2 swings): can clear Taunt, NEVER face!
            {"entity_id": 22, "name": "突袭风怒狼", "atk": 3, "hp": 6, "tags": ["Rush", "Windfury"], "attack_budget": 2, "can_attack_face": False, "rush_restricted": True},
            # Token to finish 4th hit on Reborn
            {"entity_id": 23, "name": "新兵", "atk": 1, "hp": 1, "tags": [], "attack_budget": 1, "can_attack_face": True},
            # 6/6 attacker to kill enemy hero once Taunt is completely gone
            {"entity_id": 24, "name": "石拳食人魔", "atk": 6, "hp": 7, "tags": [], "attack_budget": 1, "can_attack_face": True},
        ],
        opp_board=[
            {
                "entity_id": 50,
                "name": "复生圣盾嘲讽",
                "atk": 1,
                "hp": 2,
                "tags": ["Taunt", "Divine Shield", "Reborn"],
                "text": "嘲讽，圣盾，复生",
            }
        ],
    )

    rep = analyze_tactics(state)
    assert rep.has_lethal is True
    assert rep.lethal_damage == 6
    # Verify Rush minion (id=22) NEVER attacked enemy hero (id=11)
    for step in rep.lethal_steps:
        if step["entity_id"] == 22:
            assert step["target_id"] == 50

    # If enemy HP is 7 instead of 6, Rush minion STILL cannot hit face even if it had swings left!
    state_no_lethal = _base_state(
        opp_hp=7,
        my_board=[
            {"entity_id": 22, "name": "突袭巨兽", "atk": 10, "hp": 10, "tags": ["Rush", "Windfury"], "attack_budget": 2, "can_attack_face": False},
            {"entity_id": 24, "name": "石拳食人魔", "atk": 6, "hp": 7, "tags": [], "attack_budget": 1, "can_attack_face": True},
        ],
        opp_board=[],
    )
    rep_no = analyze_tactics(state_no_lethal)
    assert rep_no.has_lethal is False
    assert rep_no.max_face_damage == 6
    assert rep_no.ready_board_damage == 6


def test_stealth_and_immune_suppress_taunt_and_elusive_blocks_spells_only() -> None:
    # Enemy "Taunt" minion also has "Stealth" -> Taunt is SUPPRESSED in Hearthstone!
    state_stealth_taunt = _base_state(
        opp_hp=5,
        my_board=[
            {"entity_id": 21, "name": "库卡隆", "atk": 5, "hp": 4, "tags": ["Charge"], "attack_budget": 1, "can_attack_face": True}
        ],
        opp_board=[
            {"entity_id": 51, "name": "潜行嘲讽怪", "atk": 4, "hp": 8, "tags": ["Taunt", "Stealth"], "text": "嘲讽"}
        ],
    )
    rep_bypass = analyze_tactics(state_stealth_taunt)
    assert rep_bypass.has_lethal is True
    assert rep_bypass.lethal_steps[0]["target_id"] == 11

    # Enemy has an Elusive 4/5 active Taunt, enemy hero at 5 HP.
    # Fireball (Spell) CANNOT target the Elusive Taunt, Wait — Fireball CAN bypass Taunt and hit enemy hero directly if Fireball >= 5!
    # Test with minion-only spell ("对一个随从造成6点伤害") vs Elusive Taunt -> CANNOT clear Elusive Taunt -> NO lethal!
    state_elusive_taunt = _base_state(
        opp_hp=5,
        mana=6,
        my_board=[
            {"entity_id": 21, "name": "食人魔", "atk": 5, "hp": 6, "tags": [], "attack_budget": 1, "can_attack_face": True}
        ],
        opp_board=[
            {"entity_id": 52, "name": "扰魔墙", "atk": 3, "hp": 5, "tags": ["Taunt", "Elusive"], "text": "嘲讽，扰魔"}
        ],
        my_hand=[
            {"entity_id": 31, "card_id": "MINION_BURN", "name": "火焰轰击", "cost": 3, "type": "Spell", "text": "对一个随从造成6点伤害。"}
        ],
    )
    rep_blocked = analyze_tactics(state_elusive_taunt)
    assert rep_blocked.has_lethal is False

    # Replace Spell with a Battlecry minion ("战吼：消灭一个敌方随从") -> Battlecries IGNORE Elusive -> LETHAL!
    state_bc_clears_elusive = _base_state(
        opp_hp=5,
        mana=6,
        my_board=[
            {"entity_id": 21, "name": "食人魔", "atk": 5, "hp": 6, "tags": [], "attack_budget": 1, "can_attack_face": True}
        ],
        opp_board=[
            {"entity_id": 52, "name": "扰魔墙", "atk": 3, "hp": 5, "tags": ["Taunt", "Elusive"], "text": "嘲讽，扰魔"}
        ],
        my_hand=[
            {"entity_id": 32, "card_id": "SC_752", "name": "黑暗圣堂武士", "cost": 6, "atk": 5, "hp": 3, "type": "Minion", "text": "潜行。战吼：消灭一个敌方随从。"}
        ],
    )
    rep_bc = analyze_tactics(state_bc_clears_elusive)
    assert rep_bc.has_lethal is True
    assert rep_bc.lethal_steps[0]["card_name"] == "黑暗圣堂武士"
    assert rep_bc.lethal_steps[0]["target_id"] == 52


# ===========================================================================
# 2. Special Archetype Burst: Odyn + Rockstar + Safety Goggles + Forged Sanitize + Lynessa
# ===========================================================================


def test_odyn_rockstar_safety_goggles_and_forged_sanitize_taunt_wipe_lethal() -> None:
    # Warrior at 0 Armor, 6 Mana, Odyn active (TTN_811e count=1), Razorfen Rockstar (ETC_355) on board.
    # Enemy at 17 HP + 3 Armor = 20 effective HP, behind a 10/12 Taunt!
    # Exact GM lethal sequence:
    #   1. Play 安全护目镜 (TOY_907) FIRST at 0 Armor for 0 Mana! -> +6 + 2(Rockstar) = 8 Armor (+8 Atk)
    #   2. Play 已锻造 清理污染 (YOG_502t, 4 Mana) -> +3 + 2(Rockstar) = 5 Armor -> total 13 Armor (+5 Atk -> 13 Atk),
    #      AND deals 13 AOE to all minions -> WIPES the 10/12 Taunt (and kills Rockstar)!
    #   3. Hero Power 全副武装！ (2 Mana) -> +2 Armor (Rockstar died to Sanitize!) -> +2 Atk -> total 15?
    #      Wait: if Hero Power (2M) is used BEFORE Sanitize (4M) (after Goggles!):
    #      Goggles (0M): +8 Armor (+8 Atk)
    #      Hero Power (2M) WHILE Rockstar is still alive: +2 + 2(Rockstar) = +4 Armor (+4 Atk -> 12 Atk, 12 Armor)!
    #      Forged Sanitize (4M) WHILE Rockstar is still alive: +3 + 2(Rockstar) = +5 Armor (+5 Atk -> 17 Atk, 17 Armor),
    #      deals 17 AOE wiping the 10/12 Taunt!
    #      Garrosh swings with equipped 3/1 weapon -> 17 + 3 = 20 face damage = EXACT LETHAL!!
    # Look how insane this sequencing test is: Goggles MUST precede HP/Sanitize, AND HP MUST precede Sanitize (before Sanitize kills our own Rockstar)!!
    state = _base_state(
        my_class="Warrior",
        my_armor=0,
        my_atk=3,
        mana=6,
        opp_hp=17,
        opp_armor=3,  # 20 effective HP!
        my_weapon={"card_id": "CS2_106", "name": "炽炎战斧", "atk": 3, "durability": 1, "text": ""},
        my_hp_power={"entity_id": 12, "card_id": "HERO_01bp", "name": "全副武装！", "cost": 2, "exhausted": False, "text": "英雄技能 获得d2点护甲值。"},
        my_auras=[{"card_id": "TTN_811e", "name": "牢不可破", "text": "", "count": 1}],
        my_board=[
            {"entity_id": 21, "card_id": "ETC_355", "name": "剃刀沼泽摇滚明星", "atk": 2, "hp": 3, "tags": ["Exhausted"], "text": "在你获得护甲值后，再获得2点。"}
        ],
        opp_board=[
            {"entity_id": 50, "card_id": "BIG_TAUNT", "name": "深渊魔物", "atk": 10, "hp": 12, "tags": ["Taunt"], "text": "嘲讽"}
        ],
        my_hand=[
            {"entity_id": 31, "card_id": "YOG_502t", "name": "清理污染", "cost": 4, "type": "Spell", "text": "已锻造 获得3点护甲值，然后对所有随从造成等同于你的护甲值的伤害。"},
            {"entity_id": 32, "card_id": "TOY_907", "name": "安全护目镜", "cost": 0, "type": "Spell", "text": "获得6点护甲值。如果你没有护甲值，本牌的法力值消耗为（0）点。"},
        ],
    )

    t0 = time.perf_counter()
    rep = analyze_tactics(state)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert elapsed_ms < 5.0
    assert rep.has_lethal is True
    assert rep.opp_effective_hp == 20
    assert rep.lethal_damage >= 20
    # Safety Goggles MUST be step 0 (at 0 armor), Hero Power BEFORE Sanitize, Sanitize BEFORE Hero Attack!
    step_names = [s["card_name"] for s in rep.lethal_steps]
    assert step_names[0] == "安全护目镜"
    assert step_names.index("全副武装！") < step_names.index("清理污染")
    assert step_names.index("清理污染") < len(step_names) - 1
    assert rep.lethal_steps[-1]["step_type"] == "ATTACK"
    assert rep.lethal_steps[-1]["target_id"] == 11

    prompt_block = rep.to_prompt_block()
    assert "发现确定性斩杀" in prompt_block
    assert "安全护目镜" in prompt_block


def test_lynessa_libram_doubling_colossus_and_formatted_spell_power_with_ice_block_note() -> None:
    # 1. Sunsapper Lynessa (VAC_507) on board doubles <=2M spells -> 1-mana 神性圣契 (GDB_138) gives +6/+6!
    state_lynessa = _base_state(
        my_class="Paladin",
        opp_hp=10,
        mana=2,
        my_board=[
            {"entity_id": 21, "card_id": "VAC_507", "name": "阳光汲取者莱妮莎", "atk": 2, "hp": 6, "tags": ["Exhausted"], "text": "潜行者游客 你的法力值消耗小于或等于（2）点的法术会施放两次。"},
            {"entity_id": 22, "card_id": "TOKEN", "name": "白银之手新兵", "atk": 4, "hp": 1, "tags": [], "attack_budget": 1, "can_attack_face": True, "text": ""},
        ],
        my_hand=[
            {"entity_id": 31, "card_id": "GDB_138", "name": "神性圣契", "cost": 1, "type": "Spell", "text": "使一个随从获得+3/+3。如果本牌的法力值消耗为（0）点，在你的回合结束时将本牌移回你的手牌。"}
        ],
    )
    rep_lyn = analyze_tactics(state_lynessa)
    assert rep_lyn.has_lethal is True
    assert rep_lyn.lethal_damage == 10

    # 2. Protoss Colossus (SC_758) hits all enemies TWICE -> pops Divine Shield on 5-HP Taunt on wave 1 and kills it on wave 2 + deals 12 to face!
    # Plus formatted spell damage "5(原3)点伤害" is NOT double-counted with spell_power=2, and Ice Block candidate emits exact warning!
    state_colossus = _base_state(
        my_class="Mage",
        opp_class="Mage",
        opp_hp=17,
        mana=10,
        spell_power=2,
        opp_secrets=["Hidden Secret"],
        my_board=[],
        opp_board=[
            {"entity_id": 50, "name": "圣盾墙", "atk": 3, "hp": 5, "tags": ["Taunt", "Divine Shield"], "text": "嘲讽，圣盾"}
        ],
        my_hand=[
            {"entity_id": 31, "card_id": "SC_758", "name": "巨像", "cost": 8, "atk": 4, "hp": 8, "type": "Minion", "text": "战吼：对所有敌人造成6点伤害，触发两次。"},
            {"entity_id": 32, "card_id": "CS2_024", "name": "寒冰箭", "cost": 2, "type": "Spell", "text": "对一个角色造成5(原3)点伤害，并使其冻结。"},
        ],
    )
    state_colossus["secret_analysis"] = {"candidates": ["寒冰屏障", "法术反制"]}
    rep_col = analyze_tactics(state_colossus)
    assert rep_col.has_lethal is True
    assert rep_col.lethal_damage == 17  # 6*2 (Colossus) + 5 (Frostbolt, NOT 5+2=7!)
    ice_msg = "注意：敌方可能挂有寒冰屏障，请先破冰并留足生存！"
    assert ice_msg in rep_col.lethal_steps[-1]["note"]
    assert any("寒冰屏障" in w for w in rep_col.sequencing_warnings)


# ===========================================================================
# 3. Windfury 1-Durability Weapon Trap & Bulwark of Azzinoth Ping Ordering
# ===========================================================================


def test_windfury_one_durability_weapon_trap_and_bulwark_ping_ordering() -> None:
    # Shaman has 2/1 Doomhammer (Windfury, 1 durability!) + Rockbiter Weapon (+3 Atk) in hand, NO innate Windfury on hero.
    # Total damage MUST be 5 (1 swing breaks the weapon, losing Windfury!), NOT 10 and NOT 8!
    state_trap = _base_state(
        my_class="Shaman",
        opp_hp=8,
        mana=2,
        my_atk=2,
        my_weapon={"card_id": "EX1_567", "name": "毁灭之锤", "atk": 2, "durability": 1, "text": "风怒，过载：（2）"},
        my_hand=[
            {"entity_id": 31, "card_id": "CS2_045", "name": "石化武器", "cost": 2, "type": "Spell", "text": "在本回合中，使一个友方角色获得+3攻击力。"}
        ],
    )
    rep_trap = analyze_tactics(state_trap)
    assert rep_trap.has_lethal is False
    assert rep_trap.max_face_damage == 5

    # Now opponent equips Bulwark of Azzinoth (1/2, absorbs 2 hits!).
    # We have two 1/1 tokens and one 8/8 giant vs Opponent at 8 HP.
    # Must ping with the two 1/1 tokens FIRST to strip Bulwark's 2 durability, THEN hit for 8 with the giant!
    state_bulwark = _base_state(
        opp_hp=8,
        opp_weapon={"card_id": "CORE_BT_781", "name": "埃辛诺斯壁垒", "atk": 1, "durability": 2, "text": "每当你的英雄即将受到伤害，改为埃辛诺斯壁垒失去1点耐久度。"},
        my_board=[
            {"entity_id": 21, "name": "山岭巨人", "atk": 8, "hp": 8, "tags": [], "attack_budget": 1, "can_attack_face": True},
            {"entity_id": 22, "name": "小精灵A", "atk": 1, "hp": 1, "tags": [], "attack_budget": 1, "can_attack_face": True},
            {"entity_id": 23, "name": "小精灵B", "atk": 1, "hp": 1, "tags": [], "attack_budget": 1, "can_attack_face": True},
        ],
    )
    rep_bulwark = analyze_tactics(state_bulwark)
    assert rep_bulwark.has_lethal is True
    assert rep_bulwark.lethal_damage == 8
    attacker_order = [s["entity_id"] for s in rep_bulwark.lethal_steps]
    assert attacker_order[:2] in ([22, 23], [23, 22])
    assert attacker_order[2] == 21


# ===========================================================================
# 4. Incoming Enemy Lethal / Danger Estimator & Sequencing Warnings
# ===========================================================================


def test_danger_estimator_dead_on_board_taunt_silenced_frozen_and_dormant() -> None:
    # 1. DEAD_ON_BOARD: enemy has 10atk on board vs our 8 HP, no Taunt
    s_dob = _base_state(
        my_hp=8,
        opp_board=[{"entity_id": 50, "name": "死亡之翼", "atk": 10, "hp": 10, "tags": []}],
    )
    r_dob = analyze_tactics(s_dob)
    assert r_dob.danger_level == "DEAD_ON_BOARD"
    assert r_dob.enemy_post_taunt_damage == 10

    # 2. LETHAL_IF_TAUNT_SILENCED: our 3/6 Taunt blocks the 10/10, saving our 8 HP unless silenced!
    s_taunt_save = _base_state(
        my_hp=8,
        my_board=[{"entity_id": 21, "name": "塔斯订购", "atk": 3, "hp": 6, "tags": ["Taunt"]}],
        opp_board=[{"entity_id": 50, "name": "死亡之翼", "atk": 10, "hp": 10, "tags": []}],
    )
    r_ts = analyze_tactics(s_taunt_save)
    assert r_ts.danger_level == "LETHAL_IF_TAUNT_SILENCED"
    assert r_ts.enemy_board_damage == 10
    assert r_ts.enemy_post_taunt_damage == 0

    # 3. Frozen and non-Charge Dormant enemy minions MUST be excluded from next-turn visible board damage!
    s_frozen_dormant = _base_state(
        my_hp=20,
        opp_board=[
            {"entity_id": 51, "name": "被冰冻的巨人", "atk": 12, "hp": 12, "tags": ["Frozen"]},
            {"entity_id": 52, "name": "休眠恶魔", "atk": 10, "hp": 10, "tags": ["Dormant"]},
            {"entity_id": 53, "name": "正常随从", "atk": 2, "hp": 2, "tags": []},
        ],
    )
    r_fd = analyze_tactics(s_frozen_dormant)
    assert r_fd.enemy_board_damage == 2
    assert r_fd.enemy_post_taunt_damage == 2
    assert r_fd.danger_level == "SAFE"


def test_sequencing_warnings_and_smart_board_positioning() -> None:
    state = _base_state(
        my_armor=0,
        mana=6,
        my_hand=[
            {"entity_id": 31, "card_id": "TOY_907", "name": "安全护目镜", "cost": 0, "type": "Spell", "text": "获得6点护甲值。"},
            {"entity_id": 32, "card_id": "SW_094", "name": "厚重板甲", "cost": 3, "type": "Spell", "text": "可交易 获得8点护甲值。"},
            {"entity_id": 33, "card_id": "GDB_474", "name": "折跃驱动器", "cost": 3, "type": "Spell", "text": "抽两张牌。如果你正在构筑星舰，这些牌的法力值消耗减少（2）点。"},
            {"entity_id": 34, "card_id": "TTN_922", "name": "换挡漂移", "cost": 1, "type": "Spell", "text": "将你最左边的两张手牌洗入你的牌库。抽三张牌。"},
            {"entity_id": 35, "card_id": "REV_011", "name": "嫉妒收割者", "cost": 3, "type": "Minion", "atk": 4, "hp": 3, "text": "在你使用一张对手的卡牌的复制后，偷取本体。"},
            {"entity_id": 36, "card_id": "TEMP_1", "name": "暗影幻象", "cost": 1, "type": "Spell", "text": "临时 造成2点伤害。"},
            {"entity_id": 37, "card_id": "FILL_1", "name": "填充1", "cost": 5, "type": "Minion", "atk": 5, "hp": 5, "text": ""},
            {"entity_id": 38, "card_id": "FILL_2", "name": "填充2", "cost": 5, "type": "Minion", "atk": 5, "hp": 5, "text": ""},
            {"entity_id": 39, "card_id": "FILL_3", "name": "填充3", "cost": 5, "type": "Minion", "atk": 5, "hp": 5, "text": ""},
        ],
        my_board=[
            {"entity_id": 21, "name": "星舰组件", "atk": 2, "hp": 2, "tags": ["Deathrattle"], "text": "星舰组件"},
            {"entity_id": 22, "name": "随从2", "atk": 4, "hp": 4, "tags": []},
            {"entity_id": 23, "name": "随从3", "atk": 4, "hp": 4, "tags": []},
            {"entity_id": 24, "name": "随从4", "atk": 1, "hp": 1, "tags": []},
            {"entity_id": 25, "name": "随从5", "atk": 1, "hp": 1, "tags": []},
            {"entity_id": 26, "name": "随从6", "atk": 1, "hp": 1, "tags": []},
        ],
    )
    state["my_played_cards"] = [{"card_id": "SCH_617", "name": "博学者普克尔特", "cost": 4, "count": 1}]

    rep = analyze_tactics(state)
    assert rep.overdraw_risk is True
    joined = "\n".join(rep.sequencing_warnings)
    assert "安全护目镜" in joined
    assert "折跃驱动器" in joined
    assert "换挡漂移" in joined
    assert "可交易" in joined
    assert "嫉妒收割者" in joined
    assert "临时" in joined
    assert "6/7" in joined

    # Smart Board Positioning checks
    board4 = [
        {"name": "巨人A", "atk": 8, "hp": 8, "kind": "minion", "tags": []},
        {"name": "巨人B", "atk": 8, "hp": 8, "kind": "minion", "tags": []},
        {"name": "小兵C", "atk": 1, "hp": 1, "kind": "minion", "tags": ["Exhausted"]},
        {"name": "地标D", "hp": 2, "kind": "location", "tags": ["Location"]},
    ]
    # Location / Stealth / Divine Shield -> center (M // 2) + 1 == 3
    assert choose_smart_board_position({"type": "Location", "name": "童话林地"}, board4) == 3
    assert choose_smart_board_position({"type": "Minion", "tags": ["Divine Shield"]}, board4) == 3
    # Deathrattle token spawner -> rightmost M + 1 == 5
    assert choose_smart_board_position({"type": "Minion", "text": "亡语：召唤两只小蜘蛛。"}, board4) == 5
    # Adjacent buffer ("使相邻的随从获得+2攻击力") -> slot 2 strictly between 巨人A (idx 0) and 巨人B (idx 1)!
    assert choose_smart_board_position({"type": "Minion", "text": "使相邻的随从获得+2攻击力。"}, board4) == 2
    # Rogue Tourist ("潜行者游客") must NOT be misclassified as Stealth!
    assert choose_smart_board_position({"type": "Minion", "atk": 2, "hp": 6, "text": "潜行者游客"}, board4) == 5


# ===========================================================================
# 5. Server-Truth Grounding (`validate_and_ground_actions`) & `requires_reobserve`
# ===========================================================================


def test_requires_reobserve_and_validate_and_ground_actions() -> None:
    clean_state = _base_state(mana=5)
    secret_state = _base_state(mana=5, opp_secrets=["Hidden Secret"])

    # Draw / Discover / Trade / Titan / Secret -> requires_reobserve = True
    assert does_action_require_reobserve("PLAY_CARD", {"name": "奥术智慧", "type": "Spell", "text": "抽两张牌。"}, clean_state) is True
    assert does_action_require_reobserve("PLAY_CARD", {"name": "暗影步", "type": "Spell", "text": "将一个友方随从移回你的手牌。"}, clean_state) is True
    assert does_action_require_reobserve("TRADE", {"name": "厚重板甲", "type": "Spell", "text": "可交易"}, clean_state) is True
    assert does_action_require_reobserve("PLAY_CARD", {"name": "淡水鳄", "type": "Minion", "text": ""}, secret_state) is True

    # Libram of Divinity end-of-turn return & vanilla Loot Hoarder play on clean board -> False!
    assert does_action_require_reobserve(
        "PLAY_CARD",
        {"card_id": "GDB_138", "name": "神性圣契", "type": "Spell", "text": "使一个随从获得+3/+3。如果本牌的法力值消耗为（0）点，在你的回合结束时将本牌移回你的手牌。"},
        clean_state,
    ) is False
    assert does_action_require_reobserve(
        "PLAY_CARD",
        {"name": "战利品贮藏者", "type": "Minion", "text": "亡语：抽一张牌。"},
        clean_state,
    ) is False

    # Test `validate_and_ground_actions` with an `OptionsSnapshot` object:
    # - Rejects Fireball targeting Elusive enemy minion
    # - Rejects second 4-mana card due to insufficient remaining mana (5 mana total)
    # - Rejects attacking Enemy Hero while active Taunt is alive
    # - Grounds valid 4-mana minion play + valid attack into Taunt + appends END_TURN
    state = _base_state(
        mana=5,
        my_hand=[
            {"entity_id": 31, "card_id": "CS2_029", "name": "火球术", "cost": 4, "type": "Spell", "text": "造成6点伤害。"},
            {"entity_id": 32, "card_id": "CS2_182", "name": "冰风雪人", "cost": 4, "atk": 4, "hp": 5, "type": "Minion", "text": ""},
        ],
        my_board=[
            {"entity_id": 21, "name": "血沼迅猛龙", "atk": 3, "hp": 2, "tags": [], "attack_budget": 1, "can_attack_face": True},
        ],
        opp_board=[
            {"entity_id": 51, "name": "扰魔精灵龙", "atk": 3, "hp": 2, "tags": ["Elusive"]},
            {"entity_id": 52, "name": "森金持盾卫士", "atk": 3, "hp": 5, "tags": ["Taunt"]},
        ],
    )
    state["legal_options"] = SimpleNamespace(
        options=[
            SimpleNamespace(option_index=0, option_type="END_TURN", error="INVALID"),
            SimpleNamespace(option_index=1, option_type="POWER", entity_id=31, error="NONE", targets=[10, 11, 21, 52]),
            SimpleNamespace(option_index=2, option_type="POWER", entity_id=32, error="NONE", targets=[]),
            SimpleNamespace(option_index=3, option_type="POWER", entity_id=21, error="NONE", targets=[52]),
        ]
    )

    hallucinated_llm_actions = [
        {"kind": "PLAY_CARD", "entity_id": 31, "target_id": 51},  # Illegal: Elusive target!
        {"kind": "ATTACK", "entity_id": 21, "target_id": 11},     # Illegal: ignores active Taunt 52!
        {"kind": "PLAY_CARD", "entity_id": 32},                   # Legal: costs 4 mana (1 left)
        {"kind": "PLAY_CARD", "entity_id": 31, "target_id": 52},  # Illegal: only 1 mana left (< 4)!
        {"kind": "ATTACK", "entity_id": 21},                      # Missing target -> auto-repairs to lone Taunt 52!
    ]
    grounded = validate_and_ground_actions(hallucinated_llm_actions, state)
    assert [a.kind for a in grounded] == ["PLAY_CARD", "ATTACK", "END_TURN"]
    assert grounded[0].entity_id == 32
    assert grounded[0].option_index == 2
    assert grounded[0].position in (1, 2)
    assert grounded[1].entity_id == 21
    assert grounded[1].target_id == 52
    assert grounded[1].option_index == 3
    assert grounded[2].option_index == 0

    # When a draw play has requires_reobserve=True, truncate subsequent actions and DO NOT append END_TURN!
    draw_state = _base_state(
        mana=6,
        my_hand=[
            {"entity_id": 41, "name": "奥术智慧", "cost": 3, "type": "Spell", "text": "抽两张牌。"},
            {"entity_id": 42, "name": "寒冰箭", "cost": 2, "type": "Spell", "text": "对一个角色造成3点伤害。"},
        ],
    )
    draw_grounded = validate_and_ground_actions(
        [
            {"kind": "PLAY_CARD", "entity_id": 41},
            {"kind": "PLAY_CARD", "entity_id": 42, "target_id": 11},
            {"kind": "END_TURN"},
        ],
        draw_state,
    )
    assert len(draw_grounded) == 1
    assert draw_grounded[0].entity_id == 41
    assert draw_grounded[0].requires_reobserve is True


# ===========================================================================
# 6. End-to-End Autonomous Heuristic Engine (Mulligan, Choice, Turn Plan, Legacy Log)
# ===========================================================================


def test_heuristic_mulligan_choice_starship_and_turn_plan_end_to_end() -> None:
    # 1. heuristic_mulligan: keeps 1/2-drop + Coin, tosses 8-cost Odyn!
    mull_state = _base_state(
        opp_class="Hunter",
        my_hand=[
            {"entity_id": 101, "card_id": "CS2_106", "name": "炽炎战斧", "cost": 2, "atk": 3, "hp": 2, "type": "Weapon", "text": "", "is_coin": False},
            {"entity_id": 102, "card_id": "TTN_811", "name": "首席管理官奥丁", "cost": 8, "atk": 8, "hp": 8, "type": "Minion", "text": "战吼：获得护甲后获得等量攻击力。", "is_coin": False},
            {"entity_id": 103, "card_id": "GAME_005", "name": "幸运币", "cost": 0, "type": "Spell", "text": "在本回合中，获得一个法力水晶。", "is_coin": True},
        ],
    )
    mull_state["phase"] = "mulligan"
    mull_state["is_first_player"] = False
    mull_plan = heuristic_mulligan(mull_state)
    assert isinstance(mull_plan, TurnDecisionPlan)
    assert len(mull_plan.actions) == 1
    kept = mull_plan.actions[0].keep_entity_ids or []
    assert 101 in kept
    assert 103 in kept  # NEVER tosses Coin!
    assert 102 not in kept

    # 2. heuristic_choice: Starship Launch (GDB_905) vs Abort (GDB_906) when Warp Drive is playable in hand -> Aborts!
    choice_state_abort = _base_state(
        mana=8,
        my_hand=[{"entity_id": 31, "card_id": "GDB_474", "name": "折跃驱动器", "cost": 3, "type": "Spell", "text": "抽两张牌。"}],
    )
    choice_state_abort["active_choice"] = {
        "choice_type": "GENERAL",
        "entities": [
            {"entity_id": 201, "card_id": "GDB_905", "name": "发射星舰", "cost": 5, "text": "发射你的星舰。"},
            {"entity_id": 202, "card_id": "GDB_906", "name": "终止发射", "cost": 0, "text": "终止发射。"},
        ],
    }
    abort_plan = heuristic_choice(choice_state_abort)
    assert abort_plan.actions[0].entity_id == 202  # Aborts so Warp Drive can be played first!

    # Without Warp Drive and with >= 5 mana -> Launches Starship (GDB_905)!
    choice_state_launch = _base_state(mana=6, my_hand=[])
    choice_state_launch["active_choice"] = choice_state_abort["active_choice"]
    launch_plan = heuristic_choice(choice_state_launch)
    assert launch_plan.actions[0].entity_id == 201

    # 3. heuristic_turn_plan: immediately grounds lethal_solver when lethal exists!
    lethal_state = _base_state(
        opp_hp=6,
        mana=4,
        my_hand=[{"entity_id": 31, "card_id": "CS2_029", "name": "火球术", "cost": 4, "type": "Spell", "text": "造成6点伤害。"}],
    )
    lethal_plan = heuristic_turn_plan(lethal_state)
    assert lethal_plan.source == "lethal_solver"
    assert lethal_plan.actions[0].kind == "PLAY_CARD"
    assert lethal_plan.actions[0].target_id == 11

    # 4. heuristic_turn_plan: preserves 0-mana Safety Goggles BEFORE Shield Block information-first draw!
    goggles_draw_state = _base_state(
        my_armor=0,
        mana=4,
        opp_hp=30,
        my_hand=[
            {"entity_id": 31, "card_id": "EX1_606", "name": "盾牌格挡", "cost": 2, "type": "Spell", "text": "获得5点护甲值。抽一张牌。"},
            {"entity_id": 32, "card_id": "TOY_907", "name": "安全护目镜", "cost": 0, "type": "Spell", "text": "获得6点护甲值。如果你没有护甲值，本牌的法力值消耗为（0）点。"},
        ],
    )
    gd_plan = heuristic_turn_plan(goggles_draw_state)
    assert [a.entity_id for a in gd_plan.actions] == [32, 31]  # Safety Goggles FIRST, then Shield Block (reobserve, NO END_TURN!)
    assert gd_plan.actions[-1].requires_reobserve is True

    # 5. Legacy `sample_power.log` extracted state works gracefully in both `analyze_tactics` and `heuristic_turn_plan`!
    log_content = SAMPLE_LOG.read_text(encoding="utf-8", errors="replace")
    game = parse_log_content(log_content)
    assert game is not None
    legacy_state = extract_game_state(game, my_player_id=1, db={})
    legacy_rep = analyze_tactics(legacy_state)
    assert isinstance(legacy_rep, TacticalReport)
    legacy_plan = build_llm_verified_plan({"actions": []}, legacy_state, tactical=legacy_rep)
    assert isinstance(legacy_plan, TurnDecisionPlan)
    assert len(legacy_plan.actions) >= 1


def test_weapon_reequip_windfury_unlock_innate_windfury_and_titan_lock() -> None:
    # 1. Swing 3/1 weapon -> equip 2/8 Windfury Doomhammer -> unlocks 2nd swing (3 + 2 = 5 lethal!)
    state_reequip = _base_state(
        my_class="Shaman",
        opp_hp=5,
        mana=5,
        my_atk=3,
        my_weapon={"card_id": "CS2_106", "name": "炽炎战斧", "atk": 3, "durability": 1, "text": ""},
        my_hand=[
            {"entity_id": 31, "card_id": "EX1_567", "name": "毁灭之锤", "cost": 5, "atk": 2, "hp": 8, "type": "Weapon", "text": "风怒，过载：（2）"}
        ],
    )
    rep_re = analyze_tactics(state_reequip)
    assert rep_re.has_lethal is True
    assert rep_re.lethal_damage == 5
    assert [s["step_type"] for s in rep_re.lethal_steps] == ["ATTACK", "PLAY_CARD", "ATTACK"]

    # 2. Hero has innate Windfury + 2/1 normal weapon + Rockbiter (+3):
    #    1st swing = 5 (breaks 2/1 weapon), 2nd swing = 3 (no weapon atk!) -> total 8!
    state_innate_wf = _base_state(
        my_class="Shaman",
        opp_hp=8,
        mana=2,
        my_atk=2,
        my_weapon={"card_id": "WEP_2_1", "name": "残破战斧", "atk": 2, "durability": 1, "text": ""},
        my_hand=[
            {"entity_id": 31, "card_id": "CS2_045", "name": "石化武器", "cost": 2, "type": "Spell", "text": "在本回合中，使一个友方角色获得+3攻击力。"}
        ],
    )
    state_innate_wf["my_hero"]["tags"] = ["Windfury"]
    rep_iwf = analyze_tactics(state_innate_wf)
    assert rep_iwf.has_lethal is True
    assert rep_iwf.lethal_damage == 8

    # 3. Titan with < 3 abilities used CANNOT normal-attack; Mega-Windfury swings 4x!
    state_titan_mwf = _base_state(
        opp_hp=12,
        my_board=[
            {"entity_id": 21, "name": "灭世泰坦萨格拉斯", "atk": 6, "hp": 12, "tags": ["Titan"], "titan_abilities_used": 1},
            {"entity_id": 22, "name": "米米尔隆的头部体", "atk": 3, "hp": 5, "tags": ["Mega-Windfury"], "attack_budget": 4, "can_attack_face": True},
        ],
    )
    rep_tm = analyze_tactics(state_titan_mwf)
    assert rep_tm.has_lethal is True
    assert rep_tm.lethal_damage == 12
    assert all(s["entity_id"] == 22 for s in rep_tm.lethal_steps)
    assert len(rep_tm.lethal_steps) == 4


def test_artanis_chrono_boost_savage_roar_bloodlust_charge_and_armor_burst() -> None:
    # 1. Artanis (SC_754, 7M: two 3/4 Charge Zealots + Twin Blades HP 2M: +1 minion & +1 hero = 8 dmg!)
    state_artanis = _base_state(
        my_class="Paladin",
        opp_hp=8,
        mana=9,
        my_hand=[
            {"entity_id": 31, "card_id": "SC_754", "name": "阿塔尼斯", "cost": 7, "type": "Hero", "text": "战吼：召唤两个3/4并具有冲锋的狂热者。"}
        ],
    )
    rep_art = analyze_tactics(state_artanis)
    assert rep_art.has_lethal is True
    assert rep_art.lethal_damage == 8

    # 2. Chrono Boost (SC_750, 4M -> 3/4 Charge) + Savage Roar (CS2_011, 3M -> +2 to Zealot & +2 to Hero = 3+2+2 = 7!)
    state_roar = _base_state(
        my_class="Druid",
        opp_hp=7,
        mana=7,
        my_hand=[
            {"entity_id": 31, "card_id": "SC_750", "name": "时空提速", "cost": 4, "type": "Spell", "text": "抽两张星灵牌。召唤一个3/4并具有冲锋的狂热者。"},
            {"entity_id": 32, "card_id": "CS2_011", "name": "野蛮咆哮", "cost": 3, "type": "Spell", "text": "在本回合中，使你的所有角色获得+2攻击力。"},
        ],
    )
    rep_roar = analyze_tactics(state_roar)
    assert rep_roar.has_lethal is True
    assert rep_roar.lethal_damage == 7

    # 3. Charge (CS2_103, 3M -> +2 Atk & grants Charge to Rush-restricted 8/8 giant -> 10 face damage!)
    state_charge = _base_state(
        my_class="Warrior",
        opp_hp=10,
        mana=3,
        my_board=[
            {"entity_id": 21, "name": "突袭巨人", "atk": 8, "hp": 8, "tags": ["Rush"], "attack_budget": 1, "can_attack_face": False, "rush_restricted": True}
        ],
        my_hand=[
            {"entity_id": 31, "card_id": "CS2_103", "name": "冲锋", "cost": 3, "type": "Spell", "text": "使一个友方随从获得+2攻击力和冲锋。"}
        ],
    )
    rep_chg = analyze_tactics(state_charge)
    assert rep_chg.has_lethal is True
    assert rep_chg.lethal_damage == 10

    # 4. Odyn + Unleash the Crocolisks (TIME_873, 2M -> +10) + Heavy Plate (SW_094, 3M -> +8) = 18 lethal!
    state_croc = _base_state(
        my_class="Warrior",
        opp_hp=18,
        mana=5,
        my_auras=[{"card_id": "TTN_811e", "name": "牢不可破", "text": "", "count": 1}],
        my_hand=[
            {"entity_id": 31, "card_id": "TIME_873", "name": "放出鳄鱼", "cost": 2, "type": "Spell", "text": "获得10点护甲值。为你的对手召唤两只2/3的鳄鱼。"},
            {"entity_id": 32, "card_id": "SW_094", "name": "厚重板甲", "cost": 3, "type": "Spell", "text": "可交易 获得8点护甲值。"},
        ],
    )
    rep_croc = analyze_tactics(state_croc)
    assert rep_croc.has_lethal is True
    assert rep_croc.lethal_damage == 18


def test_secret_probe_anti_lethal_survival_serialization_and_speed_budget() -> None:
    # 1. Secret probing: uses 1/1 token BEFORE 8/8 giant when enemy has active Secret, with requires_reobserve=True and NO END_TURN!
    sec_state = _base_state(
        opp_hp=30,
        opp_secrets=["Hidden Secret"],
        my_board=[
            {"entity_id": 21, "name": "暴风城勇士", "atk": 8, "hp": 8, "tags": [], "attack_budget": 1, "can_attack_face": True},
            {"entity_id": 22, "name": "报告兵", "atk": 1, "hp": 1, "tags": [], "attack_budget": 1, "can_attack_face": True},
        ],
    )
    sec_plan = heuristic_turn_plan(sec_state)
    assert len(sec_plan.actions) == 1
    assert sec_plan.actions[0].kind == "ATTACK"
    assert sec_plan.actions[0].entity_id == 22
    assert sec_plan.actions[0].requires_reobserve is True

    # 2. DEAD_ON_BOARD survival: plays AOE clear to survive lethal board!
    dob_state = _base_state(
        my_hp=6,
        opp_hp=30,
        mana=5,
        my_hand=[
            {"entity_id": 31, "name": "乱斗清场", "cost": 4, "type": "Spell", "text": "对所有敌方随从造成5点伤害。"},
            {"entity_id": 32, "name": "白板随从", "cost": 4, "atk": 4, "hp": 5, "type": "Minion", "text": ""},
        ],
        opp_board=[
            {"entity_id": 51, "name": "海盗A", "atk": 4, "hp": 3, "tags": []},
            {"entity_id": 52, "name": "海盗B", "atk": 4, "hp": 3, "tags": []},
        ],
    )
    dob_plan = heuristic_turn_plan(dob_state)
    assert dob_plan.actions[0].entity_id == 31
    assert dob_plan.actions[-1].kind == "END_TURN"

    # Serialization & Chinese description smoke checks + < 5ms heavy board benchmark
    d_act = dob_plan.actions[0].to_dict()
    assert d_act["kind"] == "PLAY_CARD"
    assert "打出" in dob_plan.actions[0].describe_zh()
    assert "【执行步骤】" in dob_plan.format_advice_zh()

    heavy_state = _base_state(
        mana=10,
        opp_hp=40,
        my_hand=[
            {"entity_id": 30 + i, "name": f"手牌{i}", "cost": (i % 4) + 1, "atk": 3, "hp": 3, "type": "Minion" if i % 2 else "Spell", "text": "造成2点伤害。"}
            for i in range(10)
        ],
        my_board=[
            {"entity_id": 20 + i, "name": f"我方{i}", "atk": 2 + (i % 3), "hp": 3, "tags": ["Divine Shield"] if i == 0 else [], "attack_budget": 1, "can_attack_face": True}
            for i in range(7)
        ],
        opp_board=[
            {"entity_id": 50 + i, "name": f"敌方墙{i}", "atk": 3, "hp": 4, "tags": ["Taunt", "Divine Shield"] if i < 2 else [], "text": "嘲讽"}
            for i in range(7)
        ],
    )
    # Warm-up + timing check
    analyze_tactics(heavy_state)
    t_start = time.perf_counter()
    heavy_rep = analyze_tactics(heavy_state)
    elapsed_ms = (time.perf_counter() - t_start) * 1000.0
    assert elapsed_ms < 5.0
    assert isinstance(heavy_rep.to_dict(), dict)

