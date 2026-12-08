"""4:3 Hor+ Active Playfield Coordinate Engine for Hearthstone across all resolutions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# Hand fan geometry constants in normalized 4:3 playfield space
HAND_BX_CENTER: float = 0.47375
HAND_CARD_W_B: float = 0.09375
HAND_CARD_H_NORM: float = 0.1450
HAND_RAW_STEP_B: float = 0.09525
HAND_MAX_SPAN_B: float = 0.3600
HAND_ACTIVE_BY: float = 0.9050
HAND_OPP_BY: float = 0.9480

# Board minion spacing in normalized 4:3 playfield space
BOARD_SLOT_STEP_B: float = 0.0965
BOARD_OUTER_CLEARANCE_B: float = 0.0250
MY_BOARD_BY: float = 0.5490
OPP_BOARD_BY: float = 0.3760

# Mulligan & modal choice layouts
MULLIGAN_BX_3: tuple[float, float, float] = (0.2580, 0.5000, 0.7420)
MULLIGAN_BX_4: tuple[float, float, float, float] = (0.2430, 0.4143, 0.5857, 0.7570)
MULLIGAN_BY: float = 0.4850
CHOICE_STEP_B: float = 0.2680
CHOICE_BY: float = 0.4850


@dataclass(frozen=True, slots=True)
class ClientRect:
    """Screen-space client rectangle of the Hearthstone Unity window."""

    x: int
    y: int
    width: int
    height: int

    @property
    def aspect_ratio(self) -> float:
        return float(max(1, self.width)) / float(max(1, self.height))

    @property
    def center(self) -> tuple[int, int]:
        return (
            self.x + self.width // 2,
            self.y + self.height // 2,
        )


@dataclass(frozen=True, slots=True)
class HitTarget:
    """Resolved screen-space interaction target with safe 2D hitbox semi-axes."""

    sx: int
    sy: int
    rx_safe: int
    ry_safe: int
    bx: float = 0.5
    by: float = 0.5
    label: str = ""


def extract_entity_id(item: Any) -> int | None:
    """Extract an integer entity ID from a state dictionary or object if present."""
    if item is None:
        return None
    if isinstance(item, dict):
        for key in ("entity_id", "id", "eid"):
            val = item.get(key)
            if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                return val
        return None
    for attr in ("entity_id", "id", "eid"):
        val = getattr(item, attr, None)
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            return val
    return None


class BoardGeometry:
    """
    Hearthstone 4:3 Hor+ Active Playfield Coordinate Engine.

    Hearthstone anchors all interactive board, hand, hero, mulligan, and modal UI
    inside a centered 4:3 logical playfield of width ``W_board = (4 / 3) * H``
    (clamped to ``W`` on narrow ``< 4:3`` windows), regardless of whether the outer
    display is 16:9, 16:10, 21:9 ultrawide, or arbitrary windowed size.
    """

    def __init__(self, rect: ClientRect) -> None:
        if rect.width <= 0 or rect.height <= 0:
            raise ValueError(f"ClientRect dimensions must be positive, got {rect!r}")
        self.rect: ClientRect = rect
        self.w_client: float = float(rect.width)
        self.h_client: float = float(rect.height)
        # 4:3 Hor+ active playfield width with narrow (< 4:3) clamp fallback
        self.w_board: float = min(self.w_client, (4.0 / 3.0) * self.h_client)
        self.h_board: float = self.h_client

    def playfield_to_screen(self, bx: float, by: float) -> tuple[int, int]:
        """Convert normalized 4:3 playfield coordinates ``(bx, by)`` to screen pixels."""
        cx = self.w_client * 0.5 + (bx - 0.5) * self.w_board
        cy = by * self.h_client
        sx = round(self.rect.x + cx)
        sy = round(self.rect.y + cy)
        return sx, sy

    def screen_to_playfield(self, sx: float, sy: float) -> tuple[float, float]:
        """Inverse mapping from screen pixels ``(sx, sy)`` to normalized 4:3 ``(bx, by)``."""
        cx = float(sx) - float(self.rect.x)
        cy = float(sy) - float(self.rect.y)
        bx = 0.5 + (cx - self.w_client * 0.5) / max(1.0, self.w_board)
        by = cy / max(1.0, self.h_client)
        return bx, by

    def _target(
        self,
        bx: float,
        by: float,
        rx_b: float,
        ry_h: float,
        label: str,
    ) -> HitTarget:
        sx, sy = self.playfield_to_screen(bx, by)
        rx_safe = max(2, round(rx_b * self.w_board))
        ry_safe = max(2, round(ry_h * self.h_client))
        return HitTarget(
            sx=sx,
            sy=sy,
            rx_safe=rx_safe,
            ry_safe=ry_safe,
            bx=bx,
            by=by,
            label=label,
        )

    # ------------------------------------------------------------------
    # Mulligan & Modal Choice Overlays
    # ------------------------------------------------------------------

    def mulligan_card(self, index: int, total_non_coin: int) -> HitTarget:
        """Return HitTarget for starting hand mulligan slot ``index`` (Coin excluded)."""
        if total_non_coin <= 0 or not (0 <= index < total_non_coin):
            raise ValueError(
                f"Invalid mulligan index={index} for total_non_coin={total_non_coin}"
            )
        if total_non_coin == 3:
            bx = MULLIGAN_BX_3[index]
        elif total_non_coin == 4:
            bx = MULLIGAN_BX_4[index]
        elif total_non_coin == 1:
            bx = 0.5000
        else:
            step = min(0.2420, 0.5140 / float(total_non_coin - 1))
            bx = 0.5000 + (float(index) - (float(total_non_coin - 1) / 2.0)) * step
        return self._target(
            bx=bx,
            by=MULLIGAN_BY,
            rx_b=0.0450,
            ry_h=0.0750,
            label=f"mulligan_card[{index}/{total_non_coin}]",
        )

    def mulligan_confirm(self) -> HitTarget:
        """Return HitTarget for the Mulligan Confirm button."""
        return self._target(
            bx=0.5000,
            by=0.7870,
            rx_b=0.0380,
            ry_h=0.0250,
            label="mulligan_confirm",
        )

    def choice_card(self, index: int, total_choices: int) -> HitTarget:
        """Return HitTarget for Discover / Choose-One / Titan / Rewind modal card ``index``."""
        if total_choices <= 0 or not (0 <= index < total_choices):
            raise ValueError(
                f"Invalid choice index={index} for total_choices={total_choices}"
            )
        step_b = CHOICE_STEP_B if total_choices <= 4 else min(CHOICE_STEP_B, 0.80 / float(total_choices - 1))
        bx = 0.5000 + (float(index) - (float(total_choices - 1) / 2.0)) * step_b
        bx = max(0.0800, min(0.9200, bx))
        rx_b = 0.0480 if total_choices <= 4 else 0.0340
        return self._target(
            bx=bx,
            by=CHOICE_BY,
            rx_b=rx_b,
            ry_h=0.0750,
            label=f"choice_card[{index}/{total_choices}]",
        )

    def choice_toggle_hide(self) -> HitTarget:
        """Return HitTarget for the Hide/Show toggle button below modal choices."""
        return self._target(
            bx=0.5000,
            by=0.7870,
            rx_b=0.0380,
            ry_h=0.0240,
            label="choice_toggle_hide",
        )

    # ------------------------------------------------------------------
    # Hand Fan with Z-Order Unoccluded Left-Strip Targeting
    # ------------------------------------------------------------------

    @staticmethod
    def hand_card_strips_b(
        index: int,
        hand_size: int,
    ) -> tuple[float, float, float, float, float]:
        """
        Compute normalized 4:3 horizontal bounds for hand card ``index`` of ``hand_size``.

        Returns ``(center_b, left_b, right_b, unoccluded_left_b, unoccluded_right_b)``.
        In Hearthstone's hand fan, card ``i + 1`` on the right has higher Z-order than
        card ``i`` and overlaps its right portion whenever ``hand_size >= 5``.
        """
        if hand_size <= 0 or not (0 <= index < hand_size):
            raise ValueError(f"Invalid hand index={index} for hand_size={hand_size}")

        step_b = (
            0.0
            if hand_size == 1
            else min(HAND_RAW_STEP_B, HAND_MAX_SPAN_B / float(hand_size - 1))
        )
        center_b = HAND_BX_CENTER + (float(index) - (float(hand_size - 1) / 2.0)) * step_b
        left_b = center_b - HAND_CARD_W_B * 0.5
        right_b = center_b + HAND_CARD_W_B * 0.5

        if index < hand_size - 1:
            next_center_b = center_b + step_b
            next_left_b = next_center_b - HAND_CARD_W_B * 0.5
            vis_left_b = left_b
            vis_right_b = min(right_b, next_left_b)
        else:
            # Rightmost card sits on top of the entire hand Z-order stack
            vis_left_b = left_b
            vis_right_b = right_b

        return center_b, left_b, right_b, vis_left_b, vis_right_b

    def hand_card_rect_px(
        self,
        index: int,
        hand_size: int,
        is_my_turn: bool = True,
    ) -> tuple[int, int, int, int]:
        """
        Return full screen bounding box ``(left_sx, top_sy, right_sx, bottom_sy)``
        of hand card ``index`` (including any portion overlapped by card ``index + 1``).
        """
        center_b, left_b, right_b, _, _ = self.hand_card_strips_b(index, hand_size)
        by = self._hand_card_by(center_b, is_my_turn=is_my_turn)
        left_sx, center_sy = self.playfield_to_screen(left_b, by)
        right_sx, _ = self.playfield_to_screen(right_b, by)
        half_h_px = round(0.5 * HAND_CARD_H_NORM * self.h_client)
        top_sy = center_sy - half_h_px
        bottom_sy = min(self.rect.y + self.rect.height - 1, center_sy + half_h_px)
        return left_sx, top_sy, right_sx, bottom_sy

    @staticmethod
    def _hand_card_by(center_b: float, *, is_my_turn: bool) -> float:
        half_max_span = HAND_MAX_SPAN_B * 0.5
        dx_norm = min(1.25, abs(center_b - HAND_BX_CENTER) / half_max_span)
        if is_my_turn:
            return HAND_ACTIVE_BY + 0.0250 * (dx_norm * dx_norm)
        return HAND_OPP_BY + 0.0200 * (dx_norm * dx_norm)

    def hand_card(
        self,
        index: int,
        hand_size: int,
        is_my_turn: bool = True,
    ) -> HitTarget:
        """
        Return Z-order unoccluded HitTarget for hand card ``index`` of ``hand_size``.

        At ``hand_size >= 5``, card ``i + 1`` overlaps card ``i`` from the right; targeting
        the midpoint of the unoccluded left strip ``[L_i, min(R_i, L_{i+1})]`` with a
        strictly bounded ``rx_safe`` guarantees zero misclicks onto neighbor ``i + 1``.
        """
        center_b, _, _, vis_left_b, vis_right_b = self.hand_card_strips_b(index, hand_size)
        bx = 0.5 * (vis_left_b + vis_right_b)
        by = self._hand_card_by(center_b, is_my_turn=is_my_turn)

        sx, sy = self.playfield_to_screen(bx, by)
        vis_left_sx, _ = self.playfield_to_screen(vis_left_b, by)
        vis_right_sx, _ = self.playfield_to_screen(vis_right_b, by)

        # Leave strict pixel clearance from both the outer left edge and card i+1's left edge
        clearance_px = max(1, min(sx - vis_left_sx, vis_right_sx - sx) - 3)
        rx_cap_px = max(2, round(0.0260 * self.w_board))
        rx_safe = max(1, min(rx_cap_px, int(clearance_px * 0.65)))

        ry_frac = 0.0240 if is_my_turn else 0.0140
        max_bottom_px = max(1, (self.rect.y + self.rect.height - 2) - sy)
        ry_safe = max(1, min(round(ry_frac * self.h_client), max_bottom_px))

        return HitTarget(
            sx=sx,
            sy=sy,
            rx_safe=rx_safe,
            ry_safe=ry_safe,
            bx=bx,
            by=by,
            label=f"hand_card[{index}/{hand_size}]",
        )

    # ------------------------------------------------------------------
    # Board Slots & Minion Insertion Gaps
    # ------------------------------------------------------------------

    def my_board_slot(self, index: int, board_size: int) -> HitTarget:
        """Return HitTarget for friendly board minion/location ``index`` of ``board_size``."""
        if board_size <= 0 or not (0 <= index < board_size):
            raise ValueError(
                f"Invalid my_board index={index} for board_size={board_size}"
            )
        bx = 0.5000 + (float(index) - (float(board_size - 1) / 2.0)) * BOARD_SLOT_STEP_B
        return self._target(
            bx=bx,
            by=MY_BOARD_BY,
            rx_b=0.0280,
            ry_h=0.0360,
            label=f"my_board[{index}/{board_size}]",
        )

    def opp_board_slot(self, index: int, board_size: int) -> HitTarget:
        """Return HitTarget for enemy board minion/location ``index`` of ``board_size``."""
        if board_size <= 0 or not (0 <= index < board_size):
            raise ValueError(
                f"Invalid opp_board index={index} for board_size={board_size}"
            )
        bx = 0.5000 + (float(index) - (float(board_size - 1) / 2.0)) * BOARD_SLOT_STEP_B
        return self._target(
            bx=bx,
            by=OPP_BOARD_BY,
            rx_b=0.0280,
            ry_h=0.0360,
            label=f"opp_board[{index}/{board_size}]",
        )

    def board_insertion_slot(self, insert_pos_1based: int, board_size: int) -> HitTarget:
        """
        Return HitTarget for dropping a minion/location at 1-based position ``insert_pos_1based``
        among ``board_size`` existing friendly board entities.
        """
        m = max(0, int(board_size))
        k = max(0, min(int(insert_pos_1based) - 1, m))
        bx = 0.5000 + (float(k) - float(m) / 2.0) * BOARD_SLOT_STEP_B
        if m >= 1:
            if k == 0:
                bx -= BOARD_OUTER_CLEARANCE_B
            elif k == m:
                bx += BOARD_OUTER_CLEARANCE_B
        return self._target(
            bx=bx,
            by=MY_BOARD_BY,
            rx_b=0.0150,
            ry_h=0.0300,
            label=f"board_insert[{k + 1}/{m + 1}]",
        )

    # ------------------------------------------------------------------
    # Heroes, Hero Power, Weapon & Fixed Interactive Landmarks
    # ------------------------------------------------------------------

    def my_hero(self) -> HitTarget:
        return self._target(0.5000, 0.7685, 0.0380, 0.0450, "my_hero")

    def opp_hero(self) -> HitTarget:
        return self._target(0.5000, 0.1852, 0.0380, 0.0450, "opp_hero")

    def my_hero_power(self) -> HitTarget:
        return self._target(0.6320, 0.7685, 0.0280, 0.0350, "my_hero_power")

    def my_weapon(self) -> HitTarget:
        return self._target(0.3640, 0.7685, 0.0280, 0.0350, "my_weapon")

    def end_turn(self) -> HitTarget:
        return self._target(0.9110, 0.4583, 0.0320, 0.0240, "end_turn")

    def forge_or_trade_deck(self) -> HitTarget:
        return self._target(0.9420, 0.6400, 0.0220, 0.0400, "forge_or_trade_deck")

    def untargeted_play_zone(self) -> HitTarget:
        return self._target(0.5000, 0.4815, 0.0650, 0.0450, "untargeted_play_zone")

    def safe_cancel(self) -> HitTarget:
        return self._target(0.0500, 0.4000, 0.0200, 0.0400, "safe_cancel")

    def post_game_continue(self) -> HitTarget:
        return self._target(0.1500, 0.5000, 0.0350, 0.0500, "post_game_continue")

    def ranked_play_button(self) -> HitTarget:
        return self._target(0.8090, 0.8333, 0.0320, 0.0380, "ranked_play_button")

    # ------------------------------------------------------------------
    # Dynamic Entity-to-Screen Resolution
    # ------------------------------------------------------------------

    def resolve_entity_target(
        self,
        entity_id: int,
        state: dict[str, Any],
    ) -> HitTarget | None:
        """
        Map any ``entity_id`` (My Hero, Opp Hero, My Hero Power, My Weapon,
        My Board slot, Opp Board slot, Hand slot, or Modal Choice) to its exact ``HitTarget``.
        """
        if not isinstance(entity_id, int) or isinstance(entity_id, bool) or entity_id <= 0:
            return None

        my_hero = state.get("my_hero")
        if isinstance(my_hero, dict):
            if extract_entity_id(my_hero) == entity_id or state.get("my_hero_id") == entity_id:
                return self.my_hero()
            hp_dict = my_hero.get("hero_power")
            if extract_entity_id(hp_dict) == entity_id or state.get("my_hero_power_id") == entity_id:
                return self.my_hero_power()
            wp_dict = my_hero.get("weapon")
            if extract_entity_id(wp_dict) == entity_id or state.get("my_weapon_id") == entity_id:
                return self.my_weapon()
        elif state.get("my_hero_id") == entity_id:
            return self.my_hero()

        opp_hero = state.get("opp_hero")
        if isinstance(opp_hero, dict):
            if extract_entity_id(opp_hero) == entity_id or state.get("opp_hero_id") == entity_id:
                return self.opp_hero()
        elif state.get("opp_hero_id") == entity_id:
            return self.opp_hero()

        my_board = state.get("my_board") or []
        if isinstance(my_board, list):
            for idx, item in enumerate(my_board):
                if extract_entity_id(item) == entity_id:
                    return self.my_board_slot(idx, len(my_board))

        opp_board = state.get("opp_board") or []
        if isinstance(opp_board, list):
            for idx, item in enumerate(opp_board):
                if extract_entity_id(item) == entity_id:
                    return self.opp_board_slot(idx, len(opp_board))

        choices = state.get("choices") or state.get("choice_entities") or []
        if isinstance(choices, list) and choices:
            for idx, item in enumerate(choices):
                if extract_entity_id(item) == entity_id:
                    return self.choice_card(idx, len(choices))

        my_hand = state.get("my_hand") or []
        if isinstance(my_hand, list) and my_hand:
            if state.get("phase") == "mulligan":
                non_coin = [
                    c
                    for c in my_hand
                    if isinstance(c, dict)
                    and not (c.get("is_coin") or c.get("card_id") == "GAME_005")
                ]
                for idx, card in enumerate(non_coin):
                    if extract_entity_id(card) == entity_id:
                        return self.mulligan_card(idx, len(non_coin))
            is_my_turn = bool(state.get("is_my_turn", True))
            for idx, card in enumerate(my_hand):
                if extract_entity_id(card) == entity_id:
                    return self.hand_card(idx, len(my_hand), is_my_turn=is_my_turn)

        return None
