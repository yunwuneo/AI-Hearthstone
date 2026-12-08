"""Unit tests for Hearthstone 4:3 geometry, pure-Python vision/PNG, kinematics, and simulated input."""

from __future__ import annotations

import base64
import ctypes
import math
import random
import struct
import sys
import zlib
from dataclasses import dataclass
from typing import Any

import pytest

import ai_hearthstone.human_input as hi
from ai_hearthstone.geometry import BoardGeometry, ClientRect, HitTarget
from ai_hearthstone.human_input import (
    HARDWAREINPUT,
    INPUT,
    KEYBDINPUT,
    MOUSEINPUT,
    VK_F12,
    VK_PAUSE,
    HumanController,
    SafetyAbort,
    check_safety_guards,
    generate_human_trajectory,
)
from ai_hearthstone.vision import (
    PNG_SIGNATURE,
    capture_client_bgra,
    compute_board_mad,
    encode_bgra_to_png,
    encode_png_data_url,
    wait_for_visual_settle,
)


@pytest.fixture(autouse=True)
def _forbid_real_os_input(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hard safety barrier: fail immediately if any test ever attempts live Win32 SendInput."""

    def _never_move(*args: Any, **kwargs: Any) -> None:
        raise AssertionError(f"Real OS cursor move forbidden in pytest! args={args}")

    def _never_button(*args: Any, **kwargs: Any) -> None:
        raise AssertionError(f"Real OS mouse button SendInput forbidden in pytest! args={args}")

    monkeypatch.setattr(hi, "_win32_send_mouse_abs", _never_move)
    monkeypatch.setattr(hi, "_win32_send_mouse_button", _never_button)


# ----------------------------------------------------------------------
# 1. Win64 SendInput Struct Layout Tests
# ----------------------------------------------------------------------


def test_win64_input_struct_sizeof_is_40() -> None:
    expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
    assert ctypes.sizeof(INPUT) == expected
    if sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(INPUT) == 40
        assert ctypes.sizeof(MOUSEINPUT) == 32
        assert ctypes.sizeof(KEYBDINPUT) == 24
        assert ctypes.sizeof(HARDWAREINPUT) == 8

    pkt = INPUT()
    pkt.type = hi.INPUT_MOUSE
    pkt.mi.dx = 12345
    pkt.mi.dy = 54321
    pkt.mi.dwFlags = hi.MOUSEEVENTF_MOVE | hi.MOUSEEVENTF_ABSOLUTE
    assert pkt.mi.dx == 12345
    assert pkt.mi.dy == 54321


# ----------------------------------------------------------------------
# 2. 4:3 Hor+ Playfield Geometry Invariance & Entity Resolution Tests
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "rect",
    [
        ClientRect(0, 0, 1920, 1080),       # 16:9 FHD
        ClientRect(0, 0, 2560, 1440),       # 16:9 QHD
        ClientRect(0, 0, 2560, 1600),       # 16:10 WQXGA
        ClientRect(0, 0, 3440, 1440),       # 21:9 Ultrawide
        ClientRect(150, 90, 1600, 900),     # Windowed offset 16:9
    ],
)
def test_playfield_4_by_3_hor_plus_invariance(rect: ClientRect) -> None:
    geo = BoardGeometry(rect)
    assert math.isclose(geo.w_board, (4.0 / 3.0) * rect.height, rel_tol=1e-9)

    sample_coords = [
        (0.5000, 0.7685),  # my_hero
        (0.5000, 0.1852),  # opp_hero
        (0.6320, 0.7685),  # my_hero_power
        (0.3640, 0.7685),  # my_weapon
        (0.9110, 0.4583),  # end_turn
        (0.9420, 0.6400),  # forge_or_trade_deck
        (0.2580, 0.4850),  # mulligan_3[0]
        (0.7570, 0.4850),  # mulligan_4[3]
    ]
    for bx, by in sample_coords:
        sx, sy = geo.playfield_to_screen(bx, by)
        assert rect.x <= sx <= rect.x + rect.width
        assert rect.y <= sy <= rect.y + rect.height
        rec_bx, rec_by = geo.screen_to_playfield(sx, sy)
        # Integer pixel rounding introduces at most 0.5 px error
        assert abs(rec_bx - bx) <= (0.55 / geo.w_board)
        assert abs(rec_by - by) <= (0.55 / rect.height)


def test_ultrawide_pillarbox_shift_matches_qhd_playfield() -> None:
    geo_qhd = BoardGeometry(ClientRect(0, 0, 2560, 1440))
    geo_uw = BoardGeometry(ClientRect(0, 0, 3440, 1440))

    # Both have H=1440 -> W_board=1920; 3440x1440 shifts every playfield X by +(3440-2560)/2 = +440 px
    expected_dx = (3440 - 2560) // 2
    assert expected_dx == 440

    qhd_targets = [
        geo_qhd.my_hero(),
        geo_qhd.opp_hero(),
        geo_qhd.my_hero_power(),
        geo_qhd.my_weapon(),
        geo_qhd.end_turn(),
        geo_qhd.forge_or_trade_deck(),
        geo_qhd.mulligan_confirm(),
        geo_qhd.mulligan_card(0, 3),
        geo_qhd.mulligan_card(3, 4),
        geo_qhd.choice_card(0, 3),
        geo_qhd.my_board_slot(2, 5),
        geo_qhd.opp_board_slot(1, 4),
        geo_qhd.board_insertion_slot(1, 3),
        geo_qhd.hand_card(3, 10),
    ]
    uw_targets = [
        geo_uw.my_hero(),
        geo_uw.opp_hero(),
        geo_uw.my_hero_power(),
        geo_uw.my_weapon(),
        geo_uw.end_turn(),
        geo_uw.forge_or_trade_deck(),
        geo_uw.mulligan_confirm(),
        geo_uw.mulligan_card(0, 3),
        geo_uw.mulligan_card(3, 4),
        geo_uw.choice_card(0, 3),
        geo_uw.my_board_slot(2, 5),
        geo_uw.opp_board_slot(1, 4),
        geo_uw.board_insertion_slot(1, 3),
        geo_uw.hand_card(3, 10),
    ]

    for qt, ut in zip(qhd_targets, uw_targets, strict=True):
        assert ut.sx - qt.sx == expected_dx
        assert ut.sy == qt.sy
        assert ut.rx_safe == qt.rx_safe
        assert ut.ry_safe == qt.ry_safe


def test_narrow_window_clamp_and_board_insertion_outer_clearance() -> None:
    narrow = BoardGeometry(ClientRect(10, 20, 800, 800))  # 1:1 < 4:3
    assert narrow.w_board == 800.0
    et = narrow.end_turn()
    assert 10 <= et.sx <= 810

    geo = BoardGeometry(ClientRect(0, 0, 1920, 1080))
    # Empty board insertion lands dead center at bx=0.5000
    ins_empty = geo.board_insertion_slot(1, 0)
    assert math.isclose(ins_empty.bx, 0.5000)

    # M=2: leftmost (pos=1) gets -0.0250 clearance, middle (pos=2) is exact 0.5000, rightmost (pos=3) gets +0.0250
    ins_left = geo.board_insertion_slot(1, 2)
    ins_mid = geo.board_insertion_slot(2, 2)
    ins_right = geo.board_insertion_slot(3, 2)
    assert math.isclose(ins_left.bx, 0.5000 - 0.0965 - 0.0250, abs_tol=1e-6)
    assert math.isclose(ins_mid.bx, 0.5000, abs_tol=1e-6)
    assert math.isclose(ins_right.bx, 0.5000 + 0.0965 + 0.0250, abs_tol=1e-6)
    assert ins_left.sx < ins_mid.sx < ins_right.sx


def test_resolve_entity_target_maps_all_zones() -> None:
    geo = BoardGeometry(ClientRect(0, 0, 1920, 1080))
    state: dict[str, Any] = {
        "phase": "play",
        "is_my_turn": True,
        "my_hero": {
            "entity_id": 10,
            "hero_power": {"entity_id": 11},
            "weapon": {"entity_id": 12},
        },
        "opp_hero": {"entity_id": 20},
        "my_board": [{"entity_id": 31}, {"entity_id": 32}],
        "opp_board": [{"entity_id": 41}, {"entity_id": 42}, {"entity_id": 43}],
        "my_hand": [{"entity_id": 51}, {"entity_id": 52}, {"entity_id": 53}],
    }

    assert geo.resolve_entity_target(10, state) == geo.my_hero()
    assert geo.resolve_entity_target(11, state) == geo.my_hero_power()
    assert geo.resolve_entity_target(12, state) == geo.my_weapon()
    assert geo.resolve_entity_target(20, state) == geo.opp_hero()
    assert geo.resolve_entity_target(32, state) == geo.my_board_slot(1, 2)
    assert geo.resolve_entity_target(41, state) == geo.opp_board_slot(0, 3)
    assert geo.resolve_entity_target(53, state) == geo.hand_card(2, 3, is_my_turn=True)
    assert geo.resolve_entity_target(999, state) is None


# ----------------------------------------------------------------------
# 3. Hand N=10 Z-Order Unoccluded Left-Strip Non-Overlap Tests
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "rect",
    [
        ClientRect(0, 0, 1920, 1080),
        ClientRect(0, 0, 2560, 1440),
        ClientRect(0, 0, 2560, 1600),
        ClientRect(0, 0, 3440, 1440),
    ],
)
def test_hand_n10_z_order_targets_never_overlap_right_neighbor(rect: ClientRect) -> None:
    geo = BoardGeometry(rect)
    rng = random.Random(20261203)

    for hand_size in range(5, 11):
        for i in range(hand_size):
            hit_i = geo.hand_card(i, hand_size, is_my_turn=True)
            opp_turn_hit_i = geo.hand_card(i, hand_size, is_my_turn=False)
            assert hit_i.sy < opp_turn_hit_i.sy  # Active turn elevates hand higher on screen

            left_i, top_i, right_i, bottom_i = geo.hand_card_rect_px(i, hand_size, is_my_turn=True)
            assert hit_i.sx - hit_i.rx_safe > left_i
            assert hit_i.sx + hit_i.rx_safe < right_i
            assert hit_i.sy - hit_i.ry_safe >= top_i
            assert hit_i.sy + hit_i.ry_safe <= bottom_i

            if i < hand_size - 1:
                next_left, _, next_right, _ = geo.hand_card_rect_px(
                    i + 1, hand_size, is_my_turn=True
                )
                # Confirm neighbor i+1 genuinely overlaps card i's right portion at hand_size >= 5
                assert next_left < right_i
                # CRITICAL: card i's ENTIRE safe click box must stay strictly left of card i+1!
                assert hit_i.sx + hit_i.rx_safe < next_left

                if hand_size == 10:
                    for _ in range(25):
                        traj = generate_human_trajectory(
                            rect.center, hit_i, rng=rng
                        )
                        end_x, end_y, _ = traj[-1]
                        assert left_i < end_x < next_left, (
                            f"Click at x={end_x} would hit overlapping card {i + 1} "
                            f"(next_left={next_left}, next_right={next_right})!"
                        )
                        assert top_i <= end_y <= bottom_i


# ----------------------------------------------------------------------
# 4. Human Trajectory Kinematics, Bell Velocity & Fitts's Law Tests
# ----------------------------------------------------------------------


def test_human_trajectory_bounded_landing_smoothness_and_bell_velocity() -> None:
    rng = random.Random(42)
    target = HitTarget(sx=1120, sy=320, rx_safe=24, ry_safe=20, label="test_target")
    start = (520, 820)

    overshoot_count = 0
    total_trials = 150

    for trial in range(total_trials):
        traj = generate_human_trajectory(start, target, is_drag=False, rng=rng)
        assert len(traj) >= 8

        end_x, end_y, _ = traj[-1]
        assert abs(end_x - target.sx) <= target.rx_safe
        assert abs(end_y - target.sy) <= target.ry_safe

        prev_x, prev_y = start
        speeds: list[float] = []
        max_dist_from_start = 0.0
        chord_len = math.hypot(end_x - start[0], end_y - start[1])

        for sx, sy, dt in traj:
            assert dt > 0.0
            step_d = math.hypot(sx - prev_x, sy - prev_y)
            # Smooth 120Hz sampling: no discontinuous teleports
            assert step_d < chord_len * 0.22
            speeds.append(step_d / dt)
            max_dist_from_start = max(
                max_dist_from_start, math.hypot(sx - start[0], sy - start[1])
            )
            prev_x, prev_y = sx, sy

        if max_dist_from_start > chord_len + 5.0:
            overshoot_count += 1
        elif trial < 30:
            # Verify bell-shaped velocity on standard single-peaked minimum-jerk reaches
            n = len(speeds)
            edge_avg = 0.5 * (
                sum(speeds[:2]) / 2.0 + sum(speeds[-2:]) / 2.0
            )
            mid_slice = speeds[max(1, n // 5) : max(2, (4 * n) // 5)]
            peak_mid = max(mid_slice)
            assert peak_mid > edge_avg * 2.5

    # Distance ~781px > 320px -> ~18% natural ballistic overshoot rate
    overshoot_rate = overshoot_count / float(total_trials)
    assert 0.07 <= overshoot_rate <= 0.32


def test_fitts_law_monotonic_duration_trend() -> None:
    rng = random.Random(1337)
    origin = (200, 540)
    distances = [70, 240, 620, 1280]
    mean_durations: list[float] = []

    for d in distances:
        tgt = HitTarget(sx=origin[0] + d, sy=origin[1], rx_safe=18, ry_safe=18)
        samples = [
            sum(pt[2] for pt in generate_human_trajectory(origin, tgt, is_drag=True, rng=rng))
            for _ in range(30)
        ]
        mean_durations.append(sum(samples) / len(samples))

    assert mean_durations[0] < mean_durations[1] < mean_durations[2] < mean_durations[3]

    # Larger hitbox at identical distance yields shorter Fitts's Law duration
    small_box = HitTarget(sx=1100, sy=540, rx_safe=8, ry_safe=8)
    large_box = HitTarget(sx=1100, sy=540, rx_safe=60, ry_safe=60)
    dur_small = sum(
        sum(pt[2] for pt in generate_human_trajectory(origin, small_box, is_drag=True, rng=rng))
        for _ in range(30)
    ) / 30.0
    dur_large = sum(
        sum(pt[2] for pt in generate_human_trajectory(origin, large_box, is_drag=True, rng=rng))
        for _ in range(30)
    ) / 30.0
    assert dur_large < dur_small


# ----------------------------------------------------------------------
# 5. Pure-Python PNG Encoder, Board MAD & Visual Settle Tests
# ----------------------------------------------------------------------


def test_encode_bgra_to_png_valid_structure_crc_and_rgb_pixels() -> None:
    width, height = 16, 12
    bgra = bytearray(width * height * 4)
    for y in range(height):
        for x in range(width):
            idx = (y * width + x) * 4
            bgra[idx + 0] = (x * 15) & 0xFF       # Blue
            bgra[idx + 1] = (y * 20) & 0xFF       # Green
            bgra[idx + 2] = (x * 7 + y * 9) & 0xFF  # Red
            bgra[idx + 3] = 255                   # Alpha

    png = encode_bgra_to_png(bytes(bgra), width, height)
    assert png.startswith(PNG_SIGNATURE)

    pos = len(PNG_SIGNATURE)
    chunks: list[tuple[bytes, bytes]] = []
    while pos < len(png):
        (length,) = struct.unpack(">I", png[pos : pos + 4])
        ctype = png[pos + 4 : pos + 8]
        cdata = png[pos + 8 : pos + 8 + length]
        (crc_read,) = struct.unpack(">I", png[pos + 8 + length : pos + 12 + length])
        crc_calc = zlib.crc32(ctype + cdata) & 0xFFFFFFFF
        assert crc_read == crc_calc
        chunks.append((ctype, cdata))
        pos += 12 + length

    chunk_types = [c[0] for c in chunks]
    assert chunk_types == [b"IHDR", b"IDAT", b"IEND"]

    w_hdr, h_hdr, bit_depth, color_type, comp, filt, interlace = struct.unpack(
        ">IIBBBBB", chunks[0][1]
    )
    assert (w_hdr, h_hdr) == (width, height)
    assert (bit_depth, color_type, comp, filt, interlace) == (8, 2, 0, 0, 0)

    decompressed = zlib.decompress(chunks[1][1])
    row_stride = 1 + width * 3
    assert len(decompressed) == height * row_stride
    for y in range(height):
        row = decompressed[y * row_stride : (y + 1) * row_stride]
        assert row[0] == 0  # Filter byte 0
        for x in range(width):
            r = row[1 + x * 3 + 0]
            g = row[1 + x * 3 + 1]
            b = row[1 + x * 3 + 2]
            assert r == ((x * 7 + y * 9) & 0xFF)
            assert g == ((y * 20) & 0xFF)
            assert b == ((x * 15) & 0xFF)

    data_url = encode_png_data_url(bytes(bgra), width, height)
    assert data_url.startswith("data:image/png;base64,")
    assert base64.b64decode(data_url.split(",", 1)[1]) == png


def test_compute_board_mad_and_wait_for_visual_settle() -> None:
    width, height = 320, 180
    frame_a = bytes([40, 60, 80, 255] * (width * height))
    assert compute_board_mad(frame_a, frame_a, width, height) == 0.0

    # Mutate active 4:3 center board area -> MAD must exceed 10.0
    frame_b = bytearray(frame_a)
    for y in range(int(0.25 * height), int(0.65 * height)):
        for x in range(int(0.25 * width), int(0.75 * width)):
            px = (y * width + x) * 4
            frame_b[px + 0] = 200
            frame_b[px + 1] = 210
            frame_b[px + 2] = 220

    mad_changed = compute_board_mad(frame_a, bytes(frame_b), width, height)
    assert mad_changed > 10.0

    # Sequence: 2 high-motion frames followed by 3 identical settled frames
    frames = [
        (frame_a, width, height),
        (bytes(frame_b), width, height),
        (bytes(frame_b), width, height),
        (bytes(frame_b), width, height),
    ]
    idx_box = [0]
    virtual_now = [0.0]

    def _fake_capture(_hwnd: int) -> tuple[bytes, int, int] | None:
        i = min(idx_box[0], len(frames) - 1)
        idx_box[0] += 1
        return frames[i]

    def _fake_sleep(dt: float) -> None:
        virtual_now[0] += dt

    assert wait_for_visual_settle(
        12345,
        timeout=2.0,
        threshold=3.5,
        consecutive=2,
        capture_fn=_fake_capture,
        sleep_fn=_fake_sleep,
        clock_fn=lambda: virtual_now[0],
    )
    assert capture_client_bgra(-1) is None


# ----------------------------------------------------------------------
# 6. Safety Guards & Simulated HumanController Gameplay Gesture Tests
# ----------------------------------------------------------------------


def test_safety_guards_abort_on_hotkey_focus_loss_and_mouse_clutch() -> None:
    # Normal clean check passes
    check_safety_guards(
        hs_hwnd=555,
        expected_cursor=(500, 500),
        get_async_key_state=lambda _vk: 0,
        get_foreground_hwnd=lambda: 555,
        get_cursor_pos=lambda: (510, 505),  # hypot(10, 5) == 11.18 <= 22.0
    )

    # 1. F12 emergency hotkey
    with pytest.raises(SafetyAbort, match="F12"):
        check_safety_guards(
            hs_hwnd=555,
            expected_cursor=(500, 500),
            get_async_key_state=lambda vk: 0x8000 if vk == VK_F12 else 0,
            get_foreground_hwnd=lambda: 555,
            get_cursor_pos=lambda: (500, 500),
        )

    # 1b. Pause emergency hotkey
    with pytest.raises(SafetyAbort, match="Pause"):
        check_safety_guards(
            hs_hwnd=555,
            expected_cursor=(500, 500),
            get_async_key_state=lambda vk: 0x8000 if vk == VK_PAUSE else 0,
            get_foreground_hwnd=lambda: 555,
            get_cursor_pos=lambda: (500, 500),
        )

    # 2. Foreground window mismatch (e.g. user Alt-Tabbed)
    with pytest.raises(SafetyAbort, match="Foreground"):
        check_safety_guards(
            hs_hwnd=555,
            expected_cursor=(500, 500),
            get_async_key_state=lambda _vk: 0,
            get_foreground_hwnd=lambda: 999,
            get_cursor_pos=lambda: (500, 500),
        )

    # 3. Physical mouse takeover clutch (> 22.0 px drift)
    with pytest.raises(SafetyAbort, match="clutch"):
        check_safety_guards(
            hs_hwnd=555,
            expected_cursor=(500, 500),
            get_async_key_state=lambda _vk: 0,
            get_foreground_hwnd=lambda: 555,
            get_cursor_pos=lambda: (525, 505),  # hypot(25, 5) == 25.5 > 22.0
        )


def test_simulated_mulligan_ignores_coin_and_toggles_only_replacements() -> None:
    ctrl = HumanController(simulate=True, rng=random.Random(7))
    state = {
        "phase": "mulligan",
        "my_hand": [
            {"entity_id": 101, "card_id": "CS2_029", "name": "Fireball", "is_coin": False},
            {"entity_id": 102, "card_id": "CORE_EX1_012", "name": "Loot Hoarder", "is_coin": False},
            {"entity_id": 103, "card_id": "CS2_032", "name": "Flamestrike", "is_coin": False},
            {"entity_id": 104, "card_id": "CS2_024", "name": "Frostbolt", "is_coin": False},
            {"entity_id": 105, "card_id": "GAME_005", "name": "The Coin", "is_coin": True},
        ],
    }

    # Keep 102 (slot 1) and 104 (slot 3); replace 101 (slot 0) and 103 (slot 2); ignore Coin (105)!
    ctrl.execute_mulligan(state, keep_entity_ids={102, 104})

    assert len(ctrl.action_log) == 3
    assert "slot=0/4" in ctrl.action_log[0] and "entity_id=101" in ctrl.action_log[0]
    assert "slot=2/4" in ctrl.action_log[1] and "entity_id=103" in ctrl.action_log[1]
    assert ctrl.action_log[2].startswith("mulligan_confirm(")
    assert all("entity_id=105" not in entry for entry in ctrl.action_log)


def test_simulated_play_minion_targeted_spell_forge_attack_and_end_turn() -> None:
    ctrl = HumanController(simulate=True, rng=random.Random(99))
    geo = ctrl.get_geometry()

    # 1. Play Minion into insertion slot 2 (between 2 existing minions) + Battlecry target on opp_board[0]
    opp_minion = geo.opp_board_slot(0, 2)
    ctrl.play_minion_or_location(
        hand_index=1,
        hand_size=8,
        insert_pos_1based=2,
        board_size=2,
        target=opp_minion,
    )
    assert any("play_minion_or_location(hand=1/8, insert=2/3" in a for a in ctrl.action_log)
    assert any("battlecry_target(label=opp_board[0/2]" in a for a in ctrl.action_log)

    # Verify part-dwell at board_insertion_slot was within [0.150, 0.220] while left_down == True
    drag_dwells = [
        ev["duration"]
        for ev in ctrl.event_trace
        if ev["type"] == "dwell" and ev["left_down"] and 0.149 <= ev["duration"] <= 0.221
    ]
    assert len(drag_dwells) >= 1

    # 2. Targeted Spell MUST use Click-Then-Click (left_down == False while moving to opp_hero!)
    ctrl.event_trace.clear()
    ctrl.play_targeted_card(hand_index=2, hand_size=7, target=geo.opp_hero())
    assert "mode=click_then_click" in ctrl.action_log[-1]
    moves_to_opp_hero = [
        ev
        for ev in ctrl.event_trace
        if ev["type"] == "move" and ev["target_label"] == "opp_hero"
    ]
    assert len(moves_to_opp_hero) == 1
    assert moves_to_opp_hero[0]["is_drag"] is False
    assert moves_to_opp_hero[0]["left_down"] is False

    # 3. Forge / Trade drag onto deck with ~230ms dwell before release
    ctrl.event_trace.clear()
    ctrl.forge_or_trade_card(hand_index=0, hand_size=6)
    assert "forge_or_trade_card(hand=0/6" in ctrl.action_log[-1]
    forge_dwells = [
        ev["duration"]
        for ev in ctrl.event_trace
        if ev["type"] == "dwell" and ev["left_down"] and ev["duration"] >= 0.225
    ]
    assert len(forge_dwells) == 1

    # 4. Combat Attack & End Turn
    ctrl.attack_target(geo.my_board_slot(0, 3), geo.opp_board_slot(1, 2))
    assert "attack_target(mode=click_then_click" in ctrl.action_log[-1]

    ctrl.end_turn()
    assert ctrl.action_log[-1].startswith("end_turn(")


@dataclass
class _DummyPlannedAction:
    action_type: str
    source_entity_id: int | None = None
    target_entity_id: int | None = None
    insert_pos_1based: int | None = None
    sub_option: int = -1
    sub_option_count: int = 0


def test_execute_planned_action_dispatcher() -> None:
    ctrl = HumanController(simulate=True, rng=random.Random(2026))
    state: dict[str, Any] = {
        "phase": "play",
        "is_my_turn": True,
        "my_hero": {"entity_id": 1, "hero_power": {"entity_id": 2}},
        "opp_hero": {"entity_id": 3},
        "my_hand": [
            {"entity_id": 11, "type": "Minion", "name": "SI:7 Agent"},
            {"entity_id": 12, "type": "Spell", "name": "Eviscerate"},
            {"entity_id": 13, "type": "Spell", "name": "Sprint"},
        ],
        "my_board": [{"entity_id": 21, "kind": "minion"}],
        "opp_board": [{"entity_id": 31, "kind": "minion"}],
    }

    assert ctrl.execute_planned_action(
        _DummyPlannedAction(
            action_type="PLAY_MINION",
            source_entity_id=11,
            target_entity_id=31,
            insert_pos_1based=1,
        ),
        state,
    )
    assert ctrl.execute_planned_action(
        _DummyPlannedAction(
            action_type="PLAY_CARD",
            source_entity_id=12,
            target_entity_id=3,
        ),
        state,
    )
    assert ctrl.execute_planned_action(
        {"action_type": "FORGE", "source_entity_id": 13},
        state,
    )
    assert ctrl.execute_planned_action(
        {"action_type": "HERO_POWER", "target_entity_id": 31},
        state,
    )
    assert ctrl.execute_planned_action(
        {"action_type": "ATTACK", "source_entity_id": 21, "target_entity_id": 3},
        state,
    )
    assert ctrl.execute_planned_action({"action_type": "END_TURN"}, state)
    assert not ctrl.execute_planned_action({"action_type": "UNKNOWN_OP"}, state)


def test_planned_action_entity_id_shift_priority_and_modal_gestures() -> None:
    ctrl = HumanController(simulate=True, rng=random.Random(31415))
    ctrl.human_think_pause(complexity=3)
    assert ctrl.action_log[-1].startswith("think_pause(complexity=3")

    # Even if stale hand_index=2 is passed, source_entity_id=77 resolves to current index 0!
    shifted_state: dict[str, Any] = {
        "phase": "play",
        "is_my_turn": True,
        "opp_hero": {"entity_id": 9},
        "my_hand": [
            {"entity_id": 77, "type": "Spell", "name": "Arcane Intellect"},
            {"entity_id": 88, "type": "Spell", "name": "Frost Nova"},
        ],
        "my_board": [
            {"entity_id": 501, "kind": "location"},
            {"entity_id": 502, "kind": "minion"},
        ],
        "opp_board": [{"entity_id": 601, "kind": "minion"}],
    }
    assert ctrl.execute_planned_action(
        {"action_type": "PLAY_CARD", "source_entity_id": 77, "hand_index": 2},
        shifted_state,
    )
    assert "play_untargeted_card(hand=0/2" in ctrl.action_log[-1]

    # Explicit index + hand_size works even with minimal empty state
    assert ctrl.execute_planned_action(
        {"action_type": "PLAY_UNTARGETED", "hand_index": 1, "hand_size": 4},
        {},
    )
    assert "play_untargeted_card(hand=1/4" in ctrl.action_log[-1]

    # Location, Titan/Starship, Choice, Post-Game, Ranked Play
    assert ctrl.execute_planned_action(
        {"action_type": "USE_LOCATION", "source_entity_id": 501, "target_entity_id": 601},
        shifted_state,
    )
    assert "use_location(board=0/2" in ctrl.action_log[-1]

    assert ctrl.execute_planned_action(
        {
            "action_type": "USE_TITAN",
            "source_entity_id": 502,
            "sub_option": 1,
            "sub_option_count": 3,
            "target_entity_id": 601,
        },
        shifted_state,
    )
    assert "use_titan_or_starship(board=1/2" in ctrl.action_log[-1]

    assert ctrl.execute_planned_action(
        {"action_type": "CHOICE", "choice_index": 2, "total_choices": 3},
        shifted_state,
    )
    assert "execute_choice(index=2/3" in ctrl.action_log[-1]

    assert ctrl.execute_planned_action({"action_type": "POST_GAME"}, shifted_state)
    assert ctrl.action_log[-1].startswith("click_post_game(")

    assert ctrl.execute_planned_action({"action_type": "RANKED_PLAY"}, shifted_state)
    assert ctrl.action_log[-1].startswith("click_ranked_play(")

