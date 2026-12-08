"""Unit and integration tests for AI-Hearthstone."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

from hearthstone.enums import CardClass, CardType, GameTag, Race, SpellSchool, Zone

from ai_hearthstone.cli import build_parser
from ai_hearthstone.config import resolve_power_log
from ai_hearthstone.formatter import (
    build_match_reflection_summary,
    format_game_state,
    format_revealed_cards,
)
from ai_hearthstone.parser import (
    clean_card_text,
    detect_my_player_id,
    extract_game_state,
    parse_log_content,
    slice_latest_game,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_LOG = PROJECT_ROOT / "samples" / "sample_power.log"


def test_slice_latest_game_multi_match() -> None:
    log = (
        "D 12:00:00.000 GameState.DebugPrintPower() - CREATE_GAME\n"
        "D 12:00:01.000 old match line\n"
        "D 12:10:00.000 GameState.DebugPrintPower() - CREATE_GAME\n"
        "D 12:10:01.000 PowerTaskList.DebugPrintPower() -     CREATE_GAME\n"
        "D 12:10:02.000 new match line\n"
    )
    sliced = slice_latest_game(log)
    assert "old match line" not in sliced
    assert sliced.startswith("D 12:10:00.000 GameState.DebugPrintPower() - CREATE_GAME")
    assert "new match line" in sliced


def test_clean_card_text() -> None:
    raw = "[x]<b>Battlecry:</b> Deal $3 damage\nto a minion."
    assert clean_card_text(raw) == "Battlecry: Deal 3 damage to a minion."


def test_resolve_power_log_picks_newest_subdir(tmp_path: Path) -> None:
    older = tmp_path / "Hearthstone_2026_03_22_12_00_00"
    newer = tmp_path / "Hearthstone_2026_03_22_14_00_00"
    older.mkdir()
    newer.mkdir()

    old_log = older / "Power.log"
    new_log = newer / "Power.log"
    old_log.write_text("old", encoding="utf-8")
    new_log.write_text("new", encoding="utf-8")

    now = time.time()
    os.utime(old_log, (now - 100, now - 100))
    os.utime(new_log, (now, now))

    assert Path(resolve_power_log(str(tmp_path))) == new_log


def test_sample_power_log_parse_and_extract() -> None:
    content = SAMPLE_LOG.read_text(encoding="utf-8", errors="replace")
    game = parse_log_content(content)
    assert game is not None

    # Auto-detect should identify the player with revealed hand cards
    detected_pid = detect_my_player_id(game)
    assert detected_pid == 1

    state = extract_game_state(game, my_player_id=None, db={})
    assert state["turn"] == 17
    assert state["my_player_id"] == 1
    assert state["my_hero"]["hp"] == 28
    assert state["opp_hero"]["hp"] == 16
    assert state["opp_hero"]["armor"] == 5
    assert len(state["my_hand"]) == 9
    assert len(state["my_board"]) == 3
    assert len(state["opp_board"]) == 0

    snapshot = format_game_state(state)
    assert "[Game State Snapshot]" in snapshot
    assert "Turn: 17" in snapshot
    assert "My Hand:" in snapshot
    assert "My Board:" in snapshot


def test_clean_card_text_dynamic_placeholders_and_spell_power() -> None:
    # 3-part progress template (static / in-progress / ready)
    galvangar = (
        "<b>战吼：</b>在本局对战中，如果你获得的护甲值大于或等于15点，"
        "便获得+3/+3和<b>冲锋</b>。@<i>（还剩{0}点！）</i>@<i>（已经就绪！）</i>"
    )
    assert clean_card_text(galvangar) == (
        "战吼：在本局对战中，如果你获得的护甲值大于或等于15点，便获得+3/+3和冲锋。"
    )
    assert clean_card_text(galvangar, script_data_1=6).endswith("（还剩6点！）")
    assert clean_card_text(galvangar, script_data_1=0).endswith("（已经就绪！）")

    # 2-part count suffix
    glacia = "<b>战吼：</b>召唤元素。@<i>（召唤@个）</i>"
    assert clean_card_text(glacia) == "战吼：召唤元素。"
    assert clean_card_text(glacia, script_data_1=3) == "战吼：召唤元素。 （召唤3个）"

    # Inline `@` numeric placeholder
    kurtrus = "<b>战吼：</b>召唤两个@/4并具有<b>突袭</b>的恶魔。"
    assert clean_card_text(kurtrus) == "战吼：召唤两个X/4并具有突袭的恶魔。"
    assert clean_card_text(kurtrus, script_data_1=5) == "战吼：召唤两个5/4并具有突袭的恶魔。"

    # Spell damage calculation for spells vs non-spells
    spell_raw = "对所有其他随从造成$1点伤害。"
    assert clean_card_text(spell_raw) == "对所有其他随从造成1点伤害。"
    assert clean_card_text(spell_raw, spell_power=2, is_spell=True) == "对所有其他随从造成3(原1)点伤害。"
    assert clean_card_text(spell_raw, spell_power=2, is_spell=False) == "对所有其他随从造成1点伤害。"

    # CJK newline join & English plural
    assert clean_card_text("随机将所有\n敌方随从变形。") == "随机将所有敌方随从变形。"
    assert clean_card_text("Draw 1 |4(card,cards) and 2 |4(card,cards).") == "Draw 1 card and 2 cards."


def test_rich_card_descriptions_across_all_zones() -> None:
    class Player:
        def __init__(self, eid: int, pid: int, name: str, tags: dict) -> None:
            self.id = eid
            self.player_id = pid
            self.name = name
            self.tags = tags

    def ent(eid: int, cid: str | None, tags: dict) -> SimpleNamespace:
        return SimpleNamespace(id=eid, card_id=cid, tags=tags)

    db = {
        "HERO_02": SimpleNamespace(id="HERO_02", name="萨尔", card_class=CardClass.SHAMAN, description=""),
        "HERO_06": SimpleNamespace(id="HERO_06", name="玛法里奥", card_class=CardClass.DRUID, description=""),
        "AV_205p": SimpleNamespace(
            id="AV_205p",
            name="培育",
            description="<b>抉择：</b>抽一张牌；或者获得一个空的法力水晶。",
        ),
        "WEP_1": SimpleNamespace(
            id="WEP_1",
            name="毁灭之锤",
            description="<b>风怒，过载：</b>（2）",
        ),
        "SEC_1": SimpleNamespace(
            id="SEC_1",
            name="寒冰屏障",
            description="<b>奥秘：</b>当你的英雄将要承受致命伤害时，防止这些伤害，并使其在本回合中获得<b>免疫</b>。",
        ),
        "SP_MINION": SimpleNamespace(
            id="SP_MINION",
            name="碧蓝幼龙",
            races=[Race.DRAGON],
            description="<b>法术伤害+1</b>，<b>战吼：</b>抽一张牌。",
        ),
        "SILENCED_MINION": SimpleNamespace(
            id="SILENCED_MINION",
            name="奔雷骏马",
            races=[Race.ELEMENTAL, Race.BEAST],
            description="<b>嘲讽</b>。<b>亡语：</b>从你的牌库中召唤一个元素和一只野兽。",
        ),
        "LOC_1": SimpleNamespace(
            id="LOC_1",
            name="童话林地",
            description="抽一张<b>战吼</b>随从牌，其法力值消耗减少（1）点。",
        ),
        "SPELL_1": SimpleNamespace(
            id="SPELL_1",
            name="闪电风暴",
            spell_school=SpellSchool.NATURE,
            description="对所有敌方随从造成$3点伤害。<b>过载：</b>（2）",
        ),
        "AURA_1": SimpleNamespace(
            id="AURA_1",
            name="噬渊律法",
            description="在你的回合开始时额外抽一张牌。",
        ),
        "REV_018e": SimpleNamespace(
            id="REV_018e",
            name="雷纳索尔的活力",
            description="生命值变为40",
        ),
        "BUFF_1": SimpleNamespace(
            id="BUFF_1",
            name="大地母亲的恩惠",
            description="攻击力和生命值翻倍。",
        ),
        "OPP_CARD": SimpleNamespace(
            id="OPP_CARD",
            name="基尔加丹",
            description="<b>战吼：</b>将你的牌库替换成一座无尽的恶魔传送门。",
        ),
    }

    loc_type = getattr(CardType, "LOCATION", 39)
    p1 = Player(2, 1, "Me#1", {GameTag.CONTROLLER: 1, GameTag.RESOURCES: 6, GameTag.CURRENT_PLAYER: 1, GameTag.HERO_ENTITY: 10})
    p2 = Player(3, 2, "Opp#2", {GameTag.CONTROLLER: 2, GameTag.RESOURCES: 6, GameTag.HERO_ENTITY: 11})

    entities = [
        p1,
        p2,
        # Heroes
        ent(10, "HERO_02", {GameTag.CARDTYPE: CardType.HERO, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.CLASS: CardClass.SHAMAN, GameTag.HEALTH: 30}),
        ent(11, "HERO_06", {GameTag.CARDTYPE: CardType.HERO, GameTag.CONTROLLER: 2, GameTag.ZONE: Zone.PLAY, GameTag.CLASS: CardClass.DRUID, GameTag.HEALTH: 30}),
        # Hero power, weapon, secrets
        ent(12, "AV_205p", {GameTag.CARDTYPE: CardType.HERO_POWER, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.COST: 2}),
        ent(13, "WEP_1", {GameTag.CARDTYPE: CardType.WEAPON, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.ATK: 2, GameTag.DURABILITY: 8}),
        ent(14, "SEC_1", {GameTag.CARDTYPE: CardType.SPELL, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.SECRET}),
        ent(15, None, {GameTag.CARDTYPE: CardType.SPELL, GameTag.CONTROLLER: 2, GameTag.ZONE: Zone.SECRET}),
        # My board: Spell Damage minion + Location
        ent(20, "SP_MINION", {GameTag.CARDTYPE: CardType.MINION, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.ZONE_POSITION: 1, GameTag.ATK: 4, GameTag.HEALTH: 4, GameTag.SPELLPOWER: 2}),
        ent(21, "LOC_1", {GameTag.CARDTYPE: loc_type, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.ZONE_POSITION: 2, GameTag.HEALTH: 2}),
        # Opponent board: Silenced minion (must NOT display silenced native deathrattle text)
        ent(22, "SILENCED_MINION", {GameTag.CARDTYPE: CardType.MINION, GameTag.CONTROLLER: 2, GameTag.ZONE: Zone.PLAY, GameTag.ZONE_POSITION: 1, GameTag.ATK: 3, GameTag.HEALTH: 6, GameTag.SILENCED: 1}),
        # My hand: Nature spell boosted by Spell Damage +2
        ent(30, "SPELL_1", {GameTag.CARDTYPE: CardType.SPELL, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.HAND, GameTag.ZONE_POSITION: 1, GameTag.COST: 3}),
        # Enchantments: ongoing aura + ignored Renathal aura + stacked minion buff
        ent(40, "AURA_1", {GameTag.CARDTYPE: CardType.ENCHANTMENT, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.ATTACHED: 2}),
        ent(41, "REV_018e", {GameTag.CARDTYPE: CardType.ENCHANTMENT, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.ATTACHED: 10}),
        ent(42, "BUFF_1", {GameTag.CARDTYPE: CardType.ENCHANTMENT, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.ATTACHED: 20}),
        ent(43, "BUFF_1", {GameTag.CARDTYPE: CardType.ENCHANTMENT, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.ATTACHED: 20}),
        # Opponent revealed card in graveyard
        ent(50, "OPP_CARD", {GameTag.CARDTYPE: CardType.MINION, GameTag.CONTROLLER: 2, GameTag.ZONE: Zone.GRAVEYARD, GameTag.COST: 7}),
    ]

    game = SimpleNamespace(entities=entities, tags={GameTag.TURN: 11})
    state = extract_game_state(game, my_player_id=1, db=db)

    assert state["my_hero"]["spell_power"] == 2
    assert state["my_hand"][0]["spell_school"] == "自然"
    assert "5(原3)点伤害" in state["my_hand"][0]["text"]
    assert state["opp_board"][0]["text"] == ""  # Silenced native text suppressed

    rich = format_game_state(state, include_card_text=True)
    assert "Spell Damage +2" in rich
    assert "Hero Power: 培育 (2 Mana, Ready) — 抉择：抽一张牌；或者获得一个空的法力水晶。" in rich
    assert "Weapon: 毁灭之锤 (2/8) — 风怒，过载：（2）" in rich
    assert "寒冰屏障(奥秘：当你的英雄将要承受致命伤害时" in rich
    assert "Hidden Secret" in rich
    assert "Active Effects: 噬渊律法(在你的回合开始时额外抽一张牌。)" in rich
    assert "雷纳索尔的活力" not in rich
    assert "[Spell, 自然] — 对所有敌方随从造成5(原3)点伤害。" in rich
    assert "碧蓝幼龙 (4/4) [龙 | Spell Damage +2] — 法术伤害+1，战吼：抽一张牌。 {附魔: 大地母亲的恩惠x2(攻击力和生命值翻倍。)}" in rich
    assert "童话林地 (Durability 2) [Location] — 抽一张战吼随从牌" in rich
    opp_board_section = rich.split("- Opponent Board:")[1].split("- Opponent Revealed Cards:")[0]
    assert "奔雷骏马 (3/6) [元素/野兽 | Silenced]" in opp_board_section
    assert "从你的牌库中召唤一个元素和一只野兽" not in opp_board_section
    assert "- Opponent Revealed Cards:\n" in rich
    assert "* [7]基尔加丹 — 战吼：将你的牌库替换成一座无尽的恶魔传送门。" in rich

    compact = format_game_state(state, include_card_text=False)
    assert "抉择：抽一张牌" not in compact
    assert "无尽的恶魔传送门" not in compact
    assert "- Opponent Revealed Cards:" in compact
    assert "[7]基尔加丹" in compact

    reflection = build_match_reflection_summary(state, include_card_text=True)
    assert "- 对手本局暴露卡牌:\n" in reflection
    assert "* [7]基尔加丹 — 战吼：将你的牌库替换成一座无尽的恶魔传送门。" in reflection
    assert "[7]基尔加丹" in format_revealed_cards(state["opp_revealed_cards"], include_card_text=False)


def test_cli_card_text_flags() -> None:
    parser = build_parser()
    args_on = parser.parse_args(["--with-card-text"])
    assert args_on.with_card_text is True
    assert args_on.no_card_text is False

    args_off = parser.parse_args(["--no-card-text"])
    assert args_off.no_card_text is True
    assert args_off.with_card_text is False
