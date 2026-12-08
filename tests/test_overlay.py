"""Fast unit tests for the Desktop Tactical Overlay HUD (`ai_hearthstone.overlay`)."""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from ai_hearthstone.deck import DeckCard, DeckInfo
from ai_hearthstone.overlay import (
    BOARD_CENTER_COORDS,
    CHROMA_BG,
    GWL_EXSTYLE,
    MY_BOARD_BY,
    MY_DECK_COORDS,
    MY_HERO_COORDS,
    MY_HERO_POWER_COORDS,
    OPP_BOARD_BY,
    OPP_HERO_COORDS,
    OverlayState,
    TacticalOverlay,
    VisualArrow,
    WS_EX_LAYERED,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    WS_EX_TRANSPARENT,
    board_slot_coords,
    board_to_canvas,
    build_overlay_state_from_match,
    circled_number,
    compute_board_box,
    format_opp_hand_badge,
    hand_slot_coords,
    sample_quadratic_bezier,
)
from ai_hearthstone.playbook import DeckPlaybook


def _sample_match_state() -> dict[str, Any]:
    return {
        "turn": 7,
        "phase": "play",
        "step": "MAIN_ACTION",
        "my_outcome": "playing",
        "is_first_player": True,
        "is_my_turn": True,
        "my_player": "Me#1234",
        "opp_player": "Opponent#5678",
        "my_hero": {
            "name": "Mage",
            "hp": 22,
            "max_hp": 30,
            "armor": 4,
            "atk": 0,
            "mana": 7,
            "max_mana": 7,
            "hand_count": 4,
            "deck_count": 15,
            "secrets": [],
        },
        "opp_hero": {
            "name": "Hunter",
            "hp": 14,
            "max_hp": 30,
            "armor": 0,
            "atk": 0,
            "mana": 0,
            "max_mana": 7,
            "hand_count": 5,
            "deck_count": 16,
            "secrets": ["Hidden Secret"],
        },
        "my_hand": [
            {"card_id": "CS2_029", "name": "火球术", "cost": 4, "type": "Spell", "zone_pos": 1},
            {"card_id": "CS2_189", "name": "精灵弓箭手", "cost": 1, "type": "Minion", "zone_pos": 2},
            {"card_id": "TTN_001", "name": "太阳看护者", "cost": 4, "type": "Minion", "zone_pos": 3},
            {"card_id": "SW_001", "name": "锈烂蝰蛇", "cost": 3, "type": "Minion", "zone_pos": 4},
        ],
        "my_board": [
            {"kind": "minion", "card_id": "CS2_182", "name": "冰风雪人", "atk": 4, "hp": 5, "zone_pos": 1},
            {"kind": "location", "card_id": "REV_600", "name": "圣所地标", "atk": None, "hp": 2, "zone_pos": 2},
        ],
        "opp_board": [
            {"kind": "minion", "card_id": "NEW1_032", "name": "米莎", "atk": 4, "hp": 4, "zone_pos": 1},
            {"kind": "minion", "card_id": "NEW1_033", "name": "雷欧克", "atk": 2, "hp": 4, "zone_pos": 2},
            {"kind": "minion", "card_id": "NEW1_034", "name": "霍弗", "atk": 4, "hp": 2, "zone_pos": 3},
        ],
        "my_drawn_card_ids": {"CS2_029": 1},
    }


def test_board_box_and_coordinate_projection() -> None:
    # 16:9 1920x1080 -> centered 1440x1080 4:3 box with 240px side pillarboxes
    box_1080p = compute_board_box(1920, 1080)
    assert (box_1080p.x, box_1080p.y, box_1080p.width, box_1080p.height) == (240.0, 0.0, 1440.0, 1080.0)

    cx, cy = board_to_canvas(0.50, 0.195, box_1080p)
    assert cx == 960.0
    assert abs(cy - 210.6) < 1e-4

    # Square 1024x1024 (< 4:3 aspect) -> letterboxed vertically
    box_sq = compute_board_box(1024, 1024)
    assert (box_sq.x, box_sq.y, box_sq.width, box_sq.height) == (0.0, 128.0, 1024.0, 768.0)

    # Hand slots increase monotonically left-to-right
    h_xs = [hand_slot_coords(slot, 4)[0] for slot in range(1, 5)]
    assert h_xs == sorted(h_xs) and len(set(h_xs)) == 4

    # Bezier curve starts & ends at exact endpoints
    pts = sample_quadratic_bezier(100.0, 800.0, 300.0, 400.0, 500.0, 200.0, steps=10)
    assert len(pts) == 22
    assert (pts[0], pts[1]) == (100.0, 800.0)
    assert (pts[-2], pts[-1]) == (500.0, 200.0)
    assert circled_number(1) == "①"
    assert circled_number(3) == "③"


def test_build_overlay_state_arrows_hand_board_hero_forge_and_attack() -> None:
    state = _sample_match_state()
    decision_plan = {
        "match_plan": "控场防奥秘，下回合火球直伤叫杀",
        "actions": [
            # 1. Forge-to-deck: hand slot #3 -> friendly deck
            {"action_type": "FORGE", "hand_slot": 3},
            # 2. Hand-to-board: play minion #2 onto friendly board
            {"action_type": "PLAY_CARD", "hand_slot": 2, "target_type": "board"},
            # 3. Hand-to-opp-hero: cast Fireball #1 at enemy hero
            {"action_type": "PLAY_CARD", "hand_slot": 1, "target_type": "opp_hero"},
            # 4. Minion-to-minion attack: friendly minion #1 -> enemy minion #2
            {"action_type": "ATTACK", "attacker_slot": 1, "target_type": "opp_minion", "target_slot": 2},
            # 5. Hero power targeting enemy minion #3
            {"action_type": "HERO_POWER", "target": "opp_minion:3"},
            # 6. Use Location #2 targeting friendly minion #1
            {"action_type": "USE_LOCATION", "location_slot": 2, "target": "my_minion:1"},
            # 7. End Turn (step text without cluttering arrow)
            {"action_type": "END_TURN"},
        ],
    }

    overlay_state = build_overlay_state_from_match(
        state,
        tactical_report=None,
        decision_plan=decision_plan,
        playbook=None,
        mode="AUTOPLAY",
        status_text="Turn 7 · 自动执行中",
    )

    assert overlay_state.mode == "AUTOPLAY"
    assert overlay_state.turn == 7
    assert overlay_state.match_plan == "控场防奥秘，下回合火球直伤叫杀"
    assert len(overlay_state.visual_arrows) == 6
    assert [a.order for a in overlay_state.visual_arrows] == [1, 2, 3, 4, 5, 6]
    assert len(overlay_state.recommended_steps) == 7

    a_forge, a_board, a_face, a_trade, a_hp, a_loc = overlay_state.visual_arrows

    # 1) Forge-to-deck
    assert (a_forge.src_bx, a_forge.src_by) == hand_slot_coords(3, 4)
    assert (a_forge.dst_bx, a_forge.dst_by) == MY_DECK_COORDS
    assert "锻造" in a_forge.label

    # 2) Hand-to-board
    assert (a_board.src_bx, a_board.src_by) == hand_slot_coords(2, 4)
    assert (a_board.dst_bx, a_board.dst_by) == BOARD_CENTER_COORDS

    # 3) Hand-to-opp-hero
    assert (a_face.src_bx, a_face.src_by) == hand_slot_coords(1, 4)
    assert (a_face.dst_bx, a_face.dst_by) == OPP_HERO_COORDS

    # 4) Minion-to-minion attack (friendly #1 of 2 -> opponent #2 of 3)
    assert (a_trade.src_bx, a_trade.src_by) == board_slot_coords(1, 2, is_opponent=False)
    assert a_trade.src_by == MY_BOARD_BY
    assert (a_trade.dst_bx, a_trade.dst_by) == board_slot_coords(2, 3, is_opponent=True)
    assert a_trade.dst_by == OPP_BOARD_BY

    # 5) Hero Power -> enemy minion #3
    assert (a_hp.src_bx, a_hp.src_by) == MY_HERO_POWER_COORDS
    assert (a_hp.dst_bx, a_hp.dst_by) == board_slot_coords(3, 3, is_opponent=True)

    # 6) Use Location -> friendly minion #1
    assert (a_loc.src_bx, a_loc.src_by) == board_slot_coords(2, 2, is_opponent=False)
    assert (a_loc.dst_bx, a_loc.dst_by) == board_slot_coords(1, 2, is_opponent=False)

    # Also verify hero attack -> enemy hero, TRADE -> deck, and board_pos insertion
    extra_plan = {
        "actions": [
            {"kind": "TRADE", "hand_slot": 4},
            {"kind": "PLAY_CARD", "hand_slot": 2, "board_pos": 2},
            {"kind": "HERO_ATTACK", "target": "opp_hero"},
        ]
    }
    extra_state = build_overlay_state_from_match(state, decision_plan=extra_plan)
    assert len(extra_state.visual_arrows) == 3
    a_trd, a_pos, a_hatk = extra_state.visual_arrows
    assert (a_trd.src_bx, a_trd.src_by) == hand_slot_coords(4, 4)
    assert (a_trd.dst_bx, a_trd.dst_by) == MY_DECK_COORDS
    assert "交易" in a_trd.label
    # Playing onto a 2-entity board at board_pos=2 -> slot 2 of 3 on friendly board
    assert (a_pos.dst_bx, a_pos.dst_by) == board_slot_coords(2, 3, is_opponent=False)
    assert (a_hatk.src_bx, a_hatk.src_by) == MY_HERO_COORDS
    assert (a_hatk.dst_bx, a_hatk.dst_by) == OPP_HERO_COORDS


def test_opp_hand_badges_secrets_lethal_playbook_and_outs() -> None:
    @dataclass
    class MockHandSlot:
        slot: int
        turn_drawn: int | None = None
        kept_in_mulligan: bool = False
        created_by: str = ""
        is_coin: bool = False
        is_forged: bool = False
        detail: str = ""

    state = _sample_match_state()
    tactical_report = SimpleNamespace(
        has_lethal=True,
        lethal_summary="火球术(6) + 冰风雪人(4) + 英雄技能(1) + 场攻补刀 = 14点斩杀",
        danger_level="HIGH",
        danger_summary="敌方场攻 10 点",
        opp_archetype=SimpleNamespace(name="奥秘快攻猎", confidence=0.88),
        opp_hand_slots=[
            MockHandSlot(slot=1, turn_drawn=1, kept_in_mulligan=True, detail="疑似高费核心"),
            MockHandSlot(slot=3, turn_drawn=4, created_by="暗影视界"),
            MockHandSlot(slot=5, is_coin=True),
            MockHandSlot(slot=2, turn_drawn=2, is_forged=True),
        ],
        secrets=[
            SimpleNamespace(
                candidates=["冰冻陷阱", "爆炸陷阱"],
                probe_order=["先用1/1随从探攻击奥秘", "再让雪人踢脸"],
            )
        ],
    )
    playbook = DeckPlaybook(
        name="节奏法",
        hero_class="Mage",
        format_name="Standard",
        archetype="直伤节奏法",
        games_played=16,
        wins=12,
        losses=4,
    )
    deck_info = DeckInfo(
        deck_code="AAECAf0EAA==",
        name="节奏法",
        deck_id="101",
        hero_class="Mage",
        format_name="Standard",
        deck_hash="abcdef1234",
        cards=[
            DeckCard(dbf_id=315, card_id="CS2_029", name="火球术", cost=4, count=2),
            DeckCard(dbf_id=662, card_id="CS2_024", name="寒冰箭", cost=2, count=2),
        ],
    )

    ov = build_overlay_state_from_match(
        state,
        tactical_report=tactical_report,
        decision_plan=None,
        playbook=playbook,
        mode="COACH",
        deck_info=deck_info,
    )

    assert ov.has_lethal is True
    assert "14点斩杀" in ov.lethal_summary
    assert ov.archetype_banner == "节奏法（直伤节奏法）"
    assert ov.win_loss_record == "12W-4L (75%)"
    assert ov.opp_archetype == "奥秘快攻猎 (88%)"

    # Sorted by slot: #1, #2, #3, #5
    assert [b["slot"] for b in ov.opp_hand_badges] == [1, 2, 3, 5]
    assert ov.opp_hand_badges[0]["label"] == "T1[起手留]"
    assert ov.opp_hand_badges[1]["label"] == "T2[已锻造]"
    assert ov.opp_hand_badges[2]["label"] == "T4[造:暗影视界]"
    assert ov.opp_hand_badges[3]["label"] == "[幸运币]"

    assert any("冰冻陷阱" in s and "爆炸陷阱" in s for s in ov.secret_summary)
    assert any("测秘顺序" in s for s in ov.secret_summary)

    # 1 Fireball already drawn -> 1/15 left; 2 Frostbolts -> 2/15 left
    assert "[4] 火球术 (1/15)" in ov.remaining_outs
    assert "[2] 寒冰箭 (2/15)" in ov.remaining_outs

    # Explicit badge dict passthrough
    direct_badge = format_opp_hand_badge({"slot": 4, "label": "T3[留]", "detail": "未动"})
    assert direct_badge == {"slot": 4, "label": "T3[留]", "detail": "未动"}


def test_tactical_overlay_headless_threadsafe_queue_and_callbacks() -> None:
    autoplay_hits: list[str] = []
    pause_hits: list[str] = []

    overlay = TacticalOverlay(headless=True)
    overlay.set_callbacks(
        on_toggle_autoplay=lambda: (autoplay_hits.append("auto"), "AUTOPLAY")[1],
        on_toggle_pause=lambda: (pause_hits.append("pause"), "PAUSED")[1],
    )
    overlay.start()
    try:
        assert overlay.is_running is True
        assert overlay.body_visible is True

        overlay.update_state(
            OverlayState(
                mode="COACH",
                turn=3,
                phase="play",
                recommended_steps=["① 打出寒冰箭"],
            )
        )
        overlay.append_stream_chunk("先解飞刀，")
        overlay.append_stream_chunk("再挂奥秘。")
        snap = overlay.get_state()
        assert snap.turn == 3
        assert snap.streaming_text == "先解飞刀，再挂奥秘。"

        overlay.clear_stream()
        assert overlay.get_state().streaming_text == ""

        assert overlay.toggle_visibility() is False
        assert overlay.body_visible is False
        assert overlay.toggle_visibility() is True

        overlay._invoke_autoplay_toggle()
        assert autoplay_hits == ["auto"]
        assert overlay.get_state().mode == "AUTOPLAY"

        overlay._invoke_pause_toggle()
        assert pause_hits == ["pause"]
        assert overlay.get_state().mode == "PAUSED"
    finally:
        overlay.stop()
    assert overlay.is_running is False


def test_tactical_overlay_withdrawn_tk_lifecycle_and_canvas_render() -> None:
    t0 = time.perf_counter()
    toggled: list[str] = []

    rich_state = OverlayState(
        mode="COACH",
        status_text="Turn 6 · 我方回合",
        turn=6,
        phase="play",
        archetype_banner="宇宙防战",
        match_plan="叠甲解场拖入后期奇利亚斯返场",
        opp_archetype="海盗瞎 (90%)",
        has_lethal=False,
        danger_level="DEAD_ON_BOARD",
        danger_summary="敌方场攻 18 点，当前生命 15！",
        recommended_steps=["① 锻造 #2 轰燃 → 牌库", "② 打出 #1 绝命乱斗 → 场面"],
        streaming_text="优先清理敌方冲锋海盗...",
        visual_arrows=[
            VisualArrow(src_bx=0.45, src_by=0.945, dst_bx=0.962, dst_by=0.620, label="锻造#2", order=1),
            VisualArrow(src_bx=0.38, src_by=0.950, dst_bx=0.50, dst_by=0.545, label="乱斗", order=2),
        ],
        opp_hand_badges=[
            {"slot": 1, "label": "T1[起手留]", "detail": "疑似火车王"},
            {"slot": 2, "label": "[幸运币]", "detail": ""},
        ],
        secret_summary=["候选奥秘: 冰冻陷阱", "测秘顺序: 小随从先攻"],
        remaining_outs=["[5] 绝命乱斗 (1/14)", "[9] 奇利亚斯 (1/14)"],
        win_loss_record="8W-2L (80%)",
    )

    overlay = TacticalOverlay(
        initial_state=rich_state,
        tick_ms=20,
        start_hidden=True,
        on_toggle_autoplay=lambda: toggled.append("autoplay"),
    )
    overlay.start()
    try:
        assert overlay.is_running is True
        assert CHROMA_BG == "#010203"
        assert overlay.render_count >= 1

        # Verify Win32 extended window styles on 64-bit Windows when Tk launched
        if sys.platform == "win32" and overlay.top_hwnd:
            exstyle = overlay.last_exstyle
            expected_bits = (
                WS_EX_LAYERED
                | WS_EX_TOPMOST
                | WS_EX_TOOLWINDOW
                | WS_EX_NOACTIVATE
                | WS_EX_TRANSPARENT
            )
            assert (exstyle & expected_bits) == expected_bits
            assert GWL_EXSTYLE == -20

        # Push live board-overlay state, hover toggle & stream chunks through the queue
        overlay._force_board_overlay = True
        overlay._queue.put(("set_pill_hovered", True))
        overlay.update_state(rich_state)
        overlay.append_stream_chunk(" 🔥留盾猛防大哥。")

        deadline = time.perf_counter() + 0.4
        while overlay.render_count < 2 and time.perf_counter() < deadline:
            time.sleep(0.005)

        if sys.platform == "win32" and overlay.top_hwnd:
            assert (overlay.last_exstyle & WS_EX_TRANSPARENT) == 0
            assert (overlay.last_exstyle & WS_EX_NOACTIVATE) == WS_EX_NOACTIVATE

        assert overlay.render_count >= 2
        assert overlay._pill_rect_canvas is not None
        assert overlay._btn_autoplay_rect is not None
        bx1, by1, bx2, by2 = overlay._btn_autoplay_rect
        overlay._on_canvas_click(SimpleNamespace(x=(bx1 + bx2) * 0.5, y=(by1 + by2) * 0.5))
        assert toggled == ["autoplay"]
    finally:
        overlay.stop(timeout=1.0)

    elapsed = time.perf_counter() - t0
    assert overlay.is_running is False
    assert overlay._root is None
    assert elapsed < 0.9
