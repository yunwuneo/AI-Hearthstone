"""Tests for deckstring decoding, Decks.log parsing, local Markdown playbooks, and match lifecycle."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from hearthstone.enums import CardClass, CardType

from ai_hearthstone.deck import (
    DeckInfo,
    decode_deckstring,
    extract_deckstring_and_name,
    parse_decks_log,
    resolve_decks_log,
)
from ai_hearthstone.formatter import (
    build_match_reflection_summary,
    build_mulligan_prompt,
    build_turn_prompt,
    format_remaining_deck,
)
from ai_hearthstone.llm import extract_match_plan, parse_json_response
from ai_hearthstone.parser import extract_game_state, parse_log_content
from ai_hearthstone.playbook import DeckPlaybook, PlaybookStore, parse_playbook_markdown
from ai_hearthstone.watcher import MatchCoachSession, MatchStateTracker

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_LOG = PROJECT_ROOT / "samples" / "sample_power.log"

# Real Wild 40-card Warrior deck with E.T.C. & Zilliax sideboards
WARRIOR_RENATHAL_CODE = (
    "AAEBAYwWKNgCj84D9tYDqIoE+YwE5bAEx7IEjLcE784EjtQEl+8E76IFtsQF/cQFqOAF5uQFxvMFpfYFofsFhpQGi5QGqZUG"
    "95cGn54Gx6QGr6gG7KkG0LAGusEGquoGqfUGw4MHx4cH7o8H25cH6qcH9KoHucMHstgHhOkHAAABBu/OBP3EBdGeBv3EBfWz"
    "BsekBvezBsekBu7eBsekBuntBv3EBQAA"
)

SIMPLE_WHIZBANG_CODE = "AAEBAZICAa2KAwAAAA=="


def _make_mock_db() -> dict[str, Any]:
    """Minimal mock card DB covering hero & a few cards for fast offline tests."""
    cards = [
        SimpleNamespace(
            id="HERO_01",
            dbf_id=7,
            name="加尔鲁什·地狱咆哮",
            cost=0,
            card_class=CardClass.WARRIOR,
            type=CardType.HERO,
            description="",
        ),
        SimpleNamespace(
            id="HERO_01a",
            dbf_id=2828,
            name="麦格尼·铜须",
            cost=0,
            card_class=CardClass.WARRIOR,
            type=CardType.HERO,
            description="",
        ),
        SimpleNamespace(
            id="HERO_06",
            dbf_id=274,
            name="玛法里奥·怒风",
            cost=0,
            card_class=CardClass.DRUID,
            type=CardType.HERO,
            description="",
        ),
        SimpleNamespace(
            id="BOT_914",
            dbf_id=50477,
            name="神奇的威兹班",
            cost=4,
            card_class=CardClass.NEUTRAL,
            type=CardType.MINION,
            description="使用一套威兹班的套牌进行对战！",
        ),
        SimpleNamespace(
            id="CS2_103",
            dbf_id=344,
            name="冲锋",
            cost=3,
            card_class=CardClass.WARRIOR,
            type=CardType.SPELL,
            description="使一个友方随从获得冲锋。",
        ),
        SimpleNamespace(
            id="ETC_080",
            dbf_id=90749,
            name="乐队经理精英牛头人酋长",
            cost=4,
            card_class=CardClass.NEUTRAL,
            type=CardType.MINION,
            description="<b>战吼：</b>从你的乐队中发现一张牌。",
        ),
    ]
    return {c.id: c for c in cards}


def test_extract_deckstring_from_clipboard_block() -> None:
    clipboard = (
        "### 我的防战\n"
        "# 职业：战士\n"
        "# 模式：狂野模式\n"
        "#\n"
        f"{WARRIOR_RENATHAL_CODE}\n"
        "# 想要使用这副套牌，请先复制到剪贴板\n"
    )
    code, name = extract_deckstring_and_name(clipboard)
    assert code == WARRIOR_RENATHAL_CODE
    assert name == "我的防战"


def test_decode_deckstring_with_sideboards() -> None:
    db = _make_mock_db()
    deck = decode_deckstring(WARRIOR_RENATHAL_CODE, db=db, name="自定义 战士3", deck_id="9540518031")
    assert deck.name == "自定义 战士3"
    assert deck.deck_id == "9540518031"
    assert deck.hero_class == "Warrior"
    assert deck.format_name == "Wild"
    assert deck.total_cards == 40
    assert len(deck.sideboards) == 2
    assert len(deck.deck_hash) == 10
    card_list = deck.format_card_list()
    assert "### 备牌 / 模块" in card_list
    assert "乐队经理精英牛头人酋长" in card_list


def test_parse_decks_log_finding_game_and_edited() -> None:
    sample_decks_log = (
        "I 20:13:09.3432960 Deck Contents Received:\n"
        "I 20:13:09.3432960 ### 神奇的威兹班\n"
        "I 20:13:09.3432960 # Deck ID: 7001735276\n"
        f"I 20:13:09.3432960 {SIMPLE_WHIZBANG_CODE}\n"
        "I 20:13:09.3432960 ### 自定义 战士3\n"
        "I 20:13:09.3432960 # Deck ID: 9540518031\n"
        f"I 20:13:09.3432960 {WARRIOR_RENATHAL_CODE}\n"
        "I 20:14:00.3936495 Finding Game With Deck:\n"
        "I 20:14:00.3936495 ### 自定义 战士3\n"
        "I 20:14:00.3936495 # Deck ID: 9540518031\n"
        f"I 20:14:00.3936495 {WARRIOR_RENATHAL_CODE}\n"
    )
    latest, known = parse_decks_log(sample_decks_log)
    assert latest is not None
    assert latest.event_type == "finding_game"
    assert latest.name == "自定义 战士3"
    assert latest.deck_id == "9540518031"
    assert latest.deck_code == WARRIOR_RENATHAL_CODE
    assert set(known.keys()) == {"7001735276", "9540518031"}


def test_resolve_decks_log_sibling(tmp_path: Path) -> None:
    session_dir = tmp_path / "Hearthstone_2026_12_03"
    session_dir.mkdir()
    power = session_dir / "Power.log"
    decks = session_dir / "Decks.log"
    power.write_text("", encoding="utf-8")
    decks.write_text("", encoding="utf-8")
    assert Path(resolve_decks_log(str(power))) == decks


def test_compute_remaining_deck() -> None:
    db = _make_mock_db()
    deck = decode_deckstring(SIMPLE_WHIZBANG_CODE, db=db, name="威兹班")
    assert len(deck.compute_remaining({})) == 1
    assert len(deck.compute_remaining({"BOT_914": 1})) == 0
    assert "神奇的威兹班" in format_remaining_deck(deck, {})
    assert "empty" in format_remaining_deck(deck, {"BOT_914": 1})


def test_playbook_markdown_roundtrip_and_reflection(tmp_path: Path) -> None:
    db = _make_mock_db()
    deck = decode_deckstring(WARRIOR_RENATHAL_CODE, db=db, name="宇宙战", deck_id="9540518031")
    store = PlaybookStore(tmp_path / "decks")

    pb = store.create_skeleton(deck)
    pb.apply_analysis(
        {
            "archetype": "宇宙防战",
            "core_strategy": "- 控场叠甲拖后期\n- 铜须配合奥丁/炸弹终结",
            "mulligan_guide": "- 必留低费跳费/过牌\n- 打快攻留解牌",
            "matchups": {"Priest": "- 防暗牧抢血，留小型AOE"},
        }
    )
    saved_path = store.save(pb)
    assert saved_path.is_file()

    # Reload from disk and verify exact preservation
    reloaded = store.find(deck)
    assert reloaded is not None
    assert reloaded.archetype == "宇宙防战"
    assert "控场叠甲拖后期" in reloaded.core_strategy
    assert "必留低费" in reloaded.mulligan_guide
    assert "防暗牧抢血" in reloaded.get_matchup_tip("Priest")

    # Apply post-match reflection and record win
    reloaded.record_result("won")
    reloaded.apply_reflection(
        opp_class="Priest",
        outcome="won",
        data={
            "summary": "前期稳住场面后叠甲劝退。",
            "lesson": "打星灵牧时牛头人优先拿脏鼠破坏巨像组件。",
            "matchup_tips": "- 留低费解牌\n- 后期用脏鼠拉星灵巨像",
            "strategy_update": "对慢速卡组可提早开牛找干扰牌。",
        },
    )
    store.save(reloaded)

    final_pb = parse_playbook_markdown(saved_path.read_text(encoding="utf-8"), file_path=saved_path)
    assert final_pb.games_played == 1
    assert final_pb.wins == 1
    assert final_pb.losses == 0
    assert any("星灵牧" in lesson for lesson in final_pb.lessons)
    assert "脏鼠拉星灵巨像" in final_pb.get_matchup_tip("Priest")
    assert "提早开牛找干扰牌" in final_pb.core_strategy


def test_extract_match_plan_and_json_parser() -> None:
    advice = (
        "【本局核心思路】\n"
        "本局对阵牧师优先按防守反击节奏打，前期稳住血线，中后期用脏鼠破坏对手核心组件。\n"
        "【起手换牌建议】\n"
        "1. 炽炎战斧：保留，稳抓前期节奏。\n"
        "2. 斩杀：替换，前期卡手。"
    )
    plan = extract_match_plan(advice)
    assert "防守反击" in plan
    assert "炽炎战斧" not in plan

    wrapped = '说明如下：\n```json\n{"archetype": "星灵牧", "lesson": "前期保随从"}\n```'
    parsed = parse_json_response(wrapped)
    assert parsed["archetype"] == "星灵牧"
    assert parsed["lesson"] == "前期保随从"


class _FakeCoach:
    """Deterministic fake AICoach to test the full Mulligan -> Turn -> Gameover reflection loop."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def analyze_deck(
        self,
        deck: DeckInfo,
        existing: DeckPlaybook | None = None,
        card_diff: str = "",
    ) -> dict[str, Any]:
        self.calls.append(("analyze_deck", deck.name))
        return {
            "archetype": "测试宇宙战",
            "core_strategy": "- 前期解场叠甲，后期资源碾压",
            "mulligan_guide": "- 留低费武器与过牌",
            "matchups": {"Priest": "- 防快攻暗牧，留小斧子"},
        }

    def ask_mulligan_and_plan(
        self,
        prompt_text: str,
        system_prompt: str | None = None,
    ) -> tuple[str, str]:
        self.calls.append(("mulligan", prompt_text))
        advice = (
            "【本局核心思路】\n"
            "本局后手打牧师，重点控住前3费场面，留解牌护脸并过渡到中后期。\n"
            "【起手换牌建议】\n"
            "1. 炽炎战斧：保留。"
        )
        return advice, extract_match_plan(advice)

    def ask(self, prompt_text: str, system_prompt: str | None = None) -> str:
        self.calls.append(("turn", prompt_text))
        return "1. 提刀解场\n2. 叠甲结束回合"

    def reflect_match(
        self,
        playbook: DeckPlaybook,
        opp_class: str,
        match_summary: str,
    ) -> dict[str, Any]:
        self.calls.append(("reflect", match_summary))
        return {
            "summary": "成功控住前期节奏并赢下对局。",
            "lesson": "起手有小斧子打牧师胜率明显更高，后期留好硬解。",
            "matchup_tips": "- 必留低费武器\n- 后期防对手爆发",
            "strategy_update": "",
            "mulligan_update": "",
        }


def test_full_match_session_deck_plan_and_reflection(tmp_path: Path) -> None:
    db = _make_mock_db()
    decks_log = tmp_path / "Decks.log"
    decks_log.write_text(
        "I 20:14:00.000 Finding Game With Deck:\n"
        "I 20:14:00.000 ### 自定义 战士3\n"
        "I 20:14:00.000 # Deck ID: 9540518031\n"
        f"I 20:14:00.000 {WARRIOR_RENATHAL_CODE}\n",
        encoding="utf-8",
    )

    store = PlaybookStore(tmp_path / "decks")
    fake_coach = _FakeCoach()
    session = MatchCoachSession(store=store, db=db, coach=fake_coach, auto_reflect=True)

    # 1. Pre-warm deck from Decks.log (first encounter -> analyzes & saves playbook)
    session.sync_from_decks_log(str(decks_log))
    assert session.active_deck is not None
    assert session.active_playbook is not None
    assert session.active_playbook.archetype == "测试宇宙战"
    assert session.active_playbook.file_path is not None
    assert session.active_playbook.file_path.is_file()

    # 2. Mulligan phase -> establishes match_plan using playbook
    mulligan_state = {
        "turn": 1,
        "phase": "mulligan",
        "is_first_player": False,
        "my_player": "Me#1",
        "opp_player": "Opp#2",
        "my_hero": {
            "name": "Warrior",
            "hp": 30,
            "max_hp": 30,
            "armor": 0,
            "atk": 0,
            "mana": 0,
            "max_mana": 0,
            "hand_count": 4,
            "deck_count": 36,
            "hero_power": None,
            "weapon": None,
            "secrets": [],
        },
        "opp_hero": {
            "name": "Priest",
            "hp": 30,
            "max_hp": 30,
            "armor": 0,
            "atk": 0,
            "mana": 0,
            "max_mana": 0,
            "hand_count": 3,
            "deck_count": 27,
            "hero_power": None,
            "weapon": None,
            "secrets": [],
        },
        "my_hand": [
            {
                "card_id": "CS2_106",
                "name": "炽炎战斧",
                "cost": 3,
                "atk": 3,
                "hp": 2,
                "type": "Weapon",
                "text": "",
                "zone_pos": 1,
                "is_coin": False,
            }
        ],
        "my_board": [],
        "opp_board": [],
    }
    session.handle_mulligan(mulligan_state)
    assert "重点控住前3费场面" in session.match_plan
    mulligan_prompt = [p for kind, p in fake_coach.calls if kind == "mulligan"][0]
    assert "测试宇宙战" in mulligan_prompt
    assert "防快攻暗牧" in mulligan_prompt

    # 3. Playable Turn -> prompt includes BOTH deck understanding and opening match_plan
    turn_state = {
        **mulligan_state,
        "turn": 2,
        "phase": "play",
        "my_hero": {**mulligan_state["my_hero"], "mana": 1, "max_mana": 1},
        "opp_revealed_cards": [{"card_id": "EX1_622", "name": "暗言术：灭", "cost": 2, "count": 1}],
        "my_drawn_card_ids": {"CS2_103": 1},
    }
    session.handle_turn(turn_state)
    turn_prompt = [p for kind, p in fake_coach.calls if kind == "turn"][0]
    assert "=== 本局开局确立的核心思路 ===" in turn_prompt
    assert "重点控住前3费场面" in turn_prompt
    assert "暗言术：灭" in turn_prompt
    assert "My Remaining Deck" in turn_prompt

    # 4. Game Over -> reflects & persists updated playbook locally
    gameover_state = {
        **turn_state,
        "turn": 10,
        "phase": "gameover",
        "my_outcome": "won",
        "my_played_cards": [{"card_id": "CS2_106", "name": "炽炎战斧", "cost": 3, "count": 1}],
    }
    reflection = session.handle_gameover(gameover_state)
    assert reflection is not None
    reloaded = store.load_file(session.active_playbook.file_path)
    assert reloaded.games_played == 1
    assert reloaded.wins == 1
    assert any("小斧子打牧师" in item for item in reloaded.lessons)
    assert "必留低费武器" in reloaded.get_matchup_tip("Priest")


def test_class_mismatch_guard_skips_wrong_deck(tmp_path: Path) -> None:
    db = _make_mock_db()
    decks_log = tmp_path / "Decks.log"
    decks_log.write_text(
        "I 20:14:00.000 Finding Game With Deck:\n"
        "I 20:14:00.000 ### 自定义 战士3\n"
        "I 20:14:00.000 # Deck ID: 9540518031\n"
        f"I 20:14:00.000 {WARRIOR_RENATHAL_CODE}\n",
        encoding="utf-8",
    )
    store = PlaybookStore(tmp_path / "decks")
    session = MatchCoachSession(store=store, db=db, coach=None)
    session.sync_from_decks_log(str(decks_log))

    # Playing Mage (e.g. Arena) while Decks.log had Warrior -> should NOT attach Warrior deck!
    deck, pb = session.resolve_match_deck("Mage")
    assert deck is None
    assert pb is None

    # Playing Warrior -> matches cleanly
    deck_ok, pb_ok = session.resolve_match_deck("Warrior")
    assert deck_ok is not None
    assert pb_ok is not None


def test_sample_power_log_gameover_event_and_outcome() -> None:
    content = SAMPLE_LOG.read_text(encoding="utf-8", errors="replace")
    lines = content.splitlines(keepends=True)

    tracker = MatchStateTracker()
    # Feed through Mulligan + early turns, then feed the rest through game completion
    _, ev1 = tracker.feed("".join(lines[:625]))
    assert [e.kind for e in ev1] == ["mulligan"]

    _, ev_end = tracker.feed("".join(lines[625:]))
    assert any(e.kind == "gameover" for e in ev_end)
    gameover_ev = next(e for e in ev_end if e.kind == "gameover")

    state = extract_game_state(gameover_ev.game, gameover_ev.my_pid, db={})
    assert state["phase"] == "gameover"
    assert state["my_outcome"] == "won"
    assert len(state["opp_revealed_cards"]) > 0
    assert len(state["my_played_cards"]) > 0

    summary = build_match_reflection_summary(state, match_plan="稳扎稳打")
    assert "胜利 (WON)" in summary
    assert "稳扎稳打" in summary

    # Calling evaluate again on same finished log must NOT re-emit gameover
    assert tracker.evaluate() == []
