"""Pro-grade Hearthstone desktop tactical overlay HUD (tkinter + Win32 layered click-through)."""

from __future__ import annotations

import copy
import ctypes
import math
import queue
import re
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import tkinter as tk

    from .deck import DeckInfo
    from .playbook import DeckPlaybook

# ---------------------------------------------------------------------------
# Public Constants & Theme Palette
# ---------------------------------------------------------------------------

CHROMA_BG = "#010203"

STANDALONE_WIDTH = 420
STANDALONE_HEIGHT = 680
STANDALONE_MARGIN_RIGHT = 20
STANDALONE_MARGIN_TOP = 36

# Win32 Virtual-Key codes & Extended Window Styles
VK_F9 = 0x78
VK_F12 = 0x7B

GWL_EXSTYLE = -20
GA_ROOT = 2

WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

# Normalized (bx, by) anchors inside Hearthstone's centered 4:3 gameplay board box
OPP_HERO_COORDS: tuple[float, float] = (0.50, 0.195)
MY_HERO_COORDS: tuple[float, float] = (0.50, 0.775)
MY_HERO_POWER_COORDS: tuple[float, float] = (0.625, 0.775)
MY_WEAPON_COORDS: tuple[float, float] = (0.375, 0.775)
MY_DECK_COORDS: tuple[float, float] = (0.962, 0.620)
END_TURN_COORDS: tuple[float, float] = (0.913, 0.455)
BOARD_CENTER_COORDS: tuple[float, float] = (0.50, 0.545)

OPP_BOARD_BY = 0.380
MY_BOARD_BY = 0.555
BOARD_SLOT_STEP_BX = 0.097

# Tavern Dark-Gold HUD Palette (never equal to CHROMA_BG = #010203)
COLOR_PILL_BG = "#141824"
COLOR_PILL_HOVER_BG = "#1B2234"
COLOR_CARD_BG = "#101521"
COLOR_CARD_HEADER_BG = "#171E2E"
COLOR_GOLD = "#D4AF37"
COLOR_GOLD_BRIGHT = "#FFD166"
COLOR_BORDER_SUBTLE = "#2A3550"
COLOR_TEXT_PRIMARY = "#F3F6FC"
COLOR_TEXT_SECONDARY = "#A3B1C6"
COLOR_TEXT_MUTED = "#76839A"
COLOR_LETHAL_BG = "#0D2B22"
COLOR_LETHAL_BORDER = "#06D6A0"
COLOR_LETHAL_TEXT = "#56F5C7"
COLOR_DANGER_BG = "#311219"
COLOR_DANGER_BORDER = "#FF4D6D"
COLOR_DANGER_TEXT = "#FF8FA3"
COLOR_WARN_BG = "#2D2210"
COLOR_WARN_BORDER = "#F4A261"
COLOR_AUTOPLAY_ACTIVE = "#06D6A0"
COLOR_PAUSED_ACTIVE = "#F4A261"
COLOR_ARROW_PLAY = "#FFD166"
COLOR_ARROW_ATTACK = "#FF6B6B"
COLOR_ARROW_FORGE = "#4CC9F0"
COLOR_ARROW_SKILL = "#64DFDF"
COLOR_ARROW_LETHAL = "#06D6A0"
COLOR_ARROW_SHADOW = "#090C12"

FONT_FAMILY = "Microsoft YaHei UI"

_UNSET: Any = object()
_COMPOSITE_TARGET_RE = re.compile(r"^([a-zA-Z_]+)[:_#-]?(\d+)$")
_STEP_PREFIX_RE = re.compile(r"^\s*(?:[\d①-⑳]+[.、)）]\s*|[-*•]\s*)")


# ---------------------------------------------------------------------------
# Core Data Models
# ---------------------------------------------------------------------------


@dataclass
class VisualArrow:
    """Normalized 4:3 board-space tactical arrow rendered onto the overlay canvas."""

    src_bx: float
    src_by: float
    dst_bx: float
    dst_by: float
    color: str = COLOR_ARROW_PLAY
    label: str = ""
    order: int = 1


@dataclass
class OverlayState:
    """Complete immutable-style snapshot rendered by TacticalOverlay."""

    mode: str = "COACH"  # "COACH" | "AUTOPLAY" | "PAUSED"
    status_text: str = "等待对局..."
    turn: int = 0
    phase: str = "idle"
    archetype_banner: str = ""
    match_plan: str = ""
    opp_archetype: str = ""
    has_lethal: bool = False
    lethal_summary: str = ""
    danger_level: str = "SAFE"
    danger_summary: str = ""
    recommended_steps: list[str] = field(default_factory=list)
    streaming_text: str = ""
    visual_arrows: list[VisualArrow] = field(default_factory=list)
    opp_hand_badges: list[dict[str, Any]] = field(default_factory=list)
    secret_summary: list[str] = field(default_factory=list)
    remaining_outs: list[str] = field(default_factory=list)
    win_loss_record: str = ""


@dataclass(frozen=True)
class WindowRect:
    """Screen-space client rectangle of a window."""

    left: int
    top: int
    width: int
    height: int


@dataclass(frozen=True)
class BoardBox:
    """Centered 4:3 Hearthstone gameplay box inside the client area."""

    x: float
    y: float
    width: float
    height: float


# ---------------------------------------------------------------------------
# 4:3 Board Geometry & Coordinate Projection
# ---------------------------------------------------------------------------


def compute_board_box(client_width: int, client_height: int) -> BoardBox:
    """Compute Hearthstone's height-scaled 4:3 centered board box within `(client_width, client_height)`."""
    if client_width <= 0 or client_height <= 0:
        return BoardBox(0.0, 0.0, 0.0, 0.0)

    target_aspect = 4.0 / 3.0
    actual_aspect = client_width / client_height
    if actual_aspect >= target_aspect:
        bh = float(client_height)
        bw = bh * target_aspect
        bx = (client_width - bw) / 2.0
        by = 0.0
    else:
        bw = float(client_width)
        bh = bw / target_aspect
        bx = 0.0
        by = (client_height - bh) / 2.0
    return BoardBox(bx, by, bw, bh)


def board_to_canvas(bx: float, by: float, board_box: BoardBox) -> tuple[float, float]:
    """Project normalized 4:3 board coordinates `(bx, by)` into overlay canvas pixel coordinates."""
    return (
        board_box.x + bx * board_box.width,
        board_box.y + by * board_box.height,
    )


def hand_slot_coords(slot: int, hand_count: int) -> tuple[float, float]:
    """Return normalized `(bx, by)` center of 1-based friendly hand `slot` out of `hand_count`."""
    count = max(1, hand_count)
    clamped = max(1, min(count, slot))
    center_bx = 0.483
    base_by = 0.945
    if count == 1:
        return (center_bx, base_by)

    step = min(0.075, 0.42 / (count - 1))
    offset = clamped - 1 - (count - 1) / 2.0
    bx = center_bx + offset * step
    norm_off = offset / max(1.0, (count - 1) / 2.0)
    by = base_by + 0.016 * (norm_off * norm_off)
    return (round(bx, 4), round(by, 4))


def opp_hand_slot_coords(slot: int, hand_count: int) -> tuple[float, float]:
    """Return normalized `(bx, by)` badge anchor under 1-based opponent hand `slot`."""
    count = max(1, hand_count)
    clamped = max(1, min(count, slot))
    center_bx = 0.485
    base_by = 0.078
    if count == 1:
        return (center_bx, base_by)

    step = min(0.055, 0.34 / (count - 1))
    offset = clamped - 1 - (count - 1) / 2.0
    bx = center_bx + offset * step
    return (round(bx, 4), base_by)


def board_slot_coords(
    slot: int,
    board_count: int,
    *,
    is_opponent: bool = False,
) -> tuple[float, float]:
    """Return normalized `(bx, by)` center of 1-based minion/location `slot` on board."""
    by = OPP_BOARD_BY if is_opponent else MY_BOARD_BY
    count = max(1, min(7, board_count))
    clamped = max(1, min(count, slot))
    offset = clamped - 1 - (count - 1) / 2.0
    bx = 0.50 + offset * BOARD_SLOT_STEP_BX
    return (round(bx, 4), round(by, 4))


def mulligan_slot_coords(slot: int, mulligan_count: int) -> tuple[float, float]:
    """Return normalized `(bx, by)` center of 1-based Mulligan card `slot` (3 or 4 cards)."""
    count = 4 if mulligan_count >= 4 else 3
    clamped = max(1, min(count, slot))
    if count == 3:
        xs = (0.31, 0.50, 0.69)
    else:
        xs = (0.265, 0.422, 0.578, 0.735)
    return (xs[clamped - 1], 0.460)


def circled_number(n: int) -> str:
    """Format positive order `n` as a Unicode circled numeral (`①`..`⑳`) or fallback string."""
    if 1 <= n <= 20:
        return chr(0x2460 + n - 1)
    return str(n)


def sample_quadratic_bezier(
    x0: float,
    y0: float,
    cx: float,
    cy: float,
    x1: float,
    y1: float,
    steps: int = 20,
) -> list[float]:
    """Sample a quadratic Bezier curve into flat `[x, y, ...]` coordinates for `tk.Canvas`."""
    n = max(4, steps)
    pts: list[float] = []
    for i in range(n + 1):
        t = i / n
        inv = 1.0 - t
        px = inv * inv * x0 + 2.0 * inv * t * cx + t * t * x1
        py = inv * inv * y0 + 2.0 * inv * t * cy + t * t * y1
        pts.extend((px, py))
    return pts


def compute_bezier_control_point(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    order: int = 1,
) -> tuple[float, float]:
    """Compute a gentle, non-overlapping Bezier control point for numbered board arrows."""
    mx = (x0 + x1) * 0.5
    my = (y0 + y1) * 0.5
    dx = x1 - x0
    dy = y1 - y0
    dist = math.hypot(dx, dy)
    if dist < 1e-3:
        return (mx, my - 24.0)

    nx = -dy / dist
    ny = dx / dist
    # Curve slightly upward/outward and fan slightly by order so multi-attacks stay legible
    fan_factor = 1.0 + 0.16 * ((max(1, order) - 1) % 3)
    direction = -1.0 if nx * (x0 - mx) < 0 else 1.0
    if abs(dx) < 20.0:
        direction = -1.0 if (order % 2 == 1) else 1.0
    arc = min(56.0, dist * 0.16) * fan_factor * direction
    return (mx + nx * arc, my + ny * arc)


# ---------------------------------------------------------------------------
# Duck-Typed Match / TacticalReport / DecisionPlan -> OverlayState Builder
# ---------------------------------------------------------------------------


def _get_attr(obj: Any, *names: str, default: Any = None) -> Any:
    """Read the first non-None attribute or dict key matching `names` on `obj`."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        for name in names:
            if name in obj and obj[name] is not None:
                return obj[name]
        return default
    for name in names:
        val = getattr(obj, name, None)
        if val is not None:
            return val
    return default


def _get_nonempty(obj: Any, *names: str, default: Any = None) -> Any:
    """Read the first truthy/non-empty attribute or dict key matching `names` on `obj`."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        for name in names:
            val = obj.get(name)
            if val:
                return val
        return default
    for name in names:
        val = getattr(obj, name, None)
        if val:
            return val
    return default


def _enum_or_str(val: Any) -> str:
    if val is None:
        return ""
    if hasattr(val, "value") and isinstance(val.value, str):
        return val.value
    if hasattr(val, "name") and isinstance(val.name, str):
        return val.name
    return str(val)


def format_opp_hand_badge(item: Any, fallback_slot: int = 1) -> dict[str, Any]:
    """Normalize an opponent hand slot record/dict/dataclass into `{"slot", "label", "detail"}`."""
    if isinstance(item, str):
        return {"slot": fallback_slot, "label": item.strip(), "detail": ""}

    slot_raw = _get_attr(item, "slot", "zone_pos", "position", "index", default=fallback_slot)
    try:
        slot = max(1, int(slot_raw))
    except (TypeError, ValueError):
        slot = fallback_slot

    explicit_label = str(_get_attr(item, "label", "badge", "tag_summary", default="") or "").strip()
    detail = str(_get_attr(item, "detail", "note", "notes", "summary", default="") or "").strip()
    known_name = str(_get_attr(item, "known_name", "revealed_name", "card_name", default="") or "").strip()

    if explicit_label:
        if known_name and known_name not in explicit_label and known_name not in detail:
            detail = f"{known_name} {detail}".strip()
        return {"slot": slot, "label": explicit_label, "detail": detail}

    turn_val = _get_attr(item, "turn_drawn", "drawn_turn", "created_turn", "turn", "entered_turn")
    turn_prefix = f"T{turn_val}" if turn_val not in (None, "", 0, -1) else ""

    tags: list[str] = []
    if bool(_get_attr(item, "is_coin", "coin", default=False)):
        tags.append("[幸运币]")
    elif bool(_get_attr(item, "kept_in_mulligan", "is_mulligan_keep", "mulligan_kept", "is_kept", default=False)):
        tags.append("[起手留]")

    creator = str(_get_attr(item, "created_by", "creator_name", "creator", default="") or "").strip()
    if creator:
        tags.append(f"[造:{creator}]")

    if bool(_get_attr(item, "is_forged", "forged", default=False)):
        tags.append("[已锻造]")
    if bool(_get_attr(item, "is_traded", "traded", default=False)):
        tags.append("[交易]")

    extra_tags = _get_attr(item, "tags", "flags", default=None)
    if isinstance(extra_tags, (list, tuple)):
        for t in extra_tags:
            ts = str(t).strip()
            if ts:
                bracketed = ts if ts.startswith("[") else f"[{ts}]"
                if bracketed not in tags:
                    tags.append(bracketed)

    label = f"{turn_prefix}{''.join(tags)}".strip()
    if not label:
        label = known_name or "手牌追踪"
    elif known_name and known_name not in detail:
        detail = f"{known_name} {detail}".strip()

    cost_red = _get_attr(item, "cost_reduction", "cost_mod", default=0)
    try:
        if int(cost_red) != 0 and "减费" not in detail:
            mod_val = int(cost_red)
            mod_str = f"减{abs(mod_val)}费" if mod_val < 0 else f"费用变动{mod_val:+d}"
            detail = f"{detail} ({mod_str})".strip()
    except (TypeError, ValueError):
        pass

    return {"slot": slot, "label": label, "detail": detail}


def _find_slot_by_card(entities: list[dict[str, Any]], card_id: str, card_name: str) -> int | None:
    if not entities:
        return None
    if card_id:
        for idx, ent in enumerate(entities, 1):
            if ent.get("card_id") == card_id:
                return idx
    if card_name:
        for idx, ent in enumerate(entities, 1):
            if ent.get("name") == card_name:
                return idx
    return None


def _resolve_one_based_slot(act: Any, *slot_keys: str, index_keys: tuple[str, ...] = ()) -> int | None:
    raw = _get_attr(act, *slot_keys)
    if raw is not None:
        try:
            return int(raw)
        except (TypeError, ValueError):
            pass
    for ik in index_keys:
        idx_val = _get_attr(act, ik)
        if idx_val is not None:
            try:
                return int(idx_val) + 1
            except (TypeError, ValueError):
                pass
    return None


def _resolve_target_coords(
    act: Any,
    *,
    action_upper: str,
    my_board_count: int,
    opp_board_count: int,
) -> tuple[tuple[float, float], str]:
    """
    Resolve `(dst_bx, dst_by)` and short Chinese target label for an action.
    Handles structured target_type/target_slot, nested target dicts/objects, and shorthand strings.
    """
    raw_target = _get_attr(act, "target", "dst")
    target_type = _enum_or_str(_get_attr(act, "target_type", "target_kind", "dst_type"))
    target_slot = _resolve_one_based_slot(
        act,
        "target_slot",
        "dst_slot",
        "defender_slot",
        "target_pos",
        index_keys=("target_index", "dst_index"),
    )

    if isinstance(raw_target, (dict, object)) and not isinstance(raw_target, (str, int, float, bool)) and raw_target is not None:
        nested_type = _enum_or_str(_get_attr(raw_target, "kind", "type", "target_type"))
        nested_slot = _resolve_one_based_slot(raw_target, "slot", "target_slot", "zone_pos", "position")
        if nested_type and not target_type:
            target_type = nested_type
        if nested_slot is not None and target_slot is None:
            target_slot = nested_slot
    elif isinstance(raw_target, str) and raw_target.strip():
        t_str = raw_target.strip()
        m = _COMPOSITE_TARGET_RE.match(t_str)
        if m:
            if not target_type:
                target_type = m.group(1)
            if target_slot is None:
                target_slot = int(m.group(2))
        elif not target_type:
            target_type = t_str
    elif isinstance(raw_target, int) and target_slot is None:
        target_slot = raw_target

    norm = target_type.strip().lower().replace("-", "_")

    # 1. Explicit Hero / Deck targets
    if norm in ("opp_hero", "enemy_hero", "opponent_hero", "face", "opp_face", "enemy_face"):
        return OPP_HERO_COORDS, "敌方英雄"
    if norm in ("my_hero", "friendly_hero", "self_hero", "self", "hero_self"):
        return MY_HERO_COORDS, "我方英雄"
    if norm in ("deck", "my_deck", "friendly_deck"):
        return MY_DECK_COORDS, "牌库"

    # 2. Explicit Minion / Board targets
    if norm in (
        "opp_minion",
        "enemy_minion",
        "opponent_minion",
        "opp_board",
        "enemy_board",
        "opp",
        "enemy",
        "defender",
    ):
        slot = max(1, target_slot or 1)
        eff_count = max(opp_board_count, slot, 1)
        return board_slot_coords(slot, eff_count, is_opponent=True), f"敌方#{slot}"

    if norm in (
        "my_minion",
        "friendly_minion",
        "ally_minion",
        "my_board_minion",
        "friendly",
        "ally",
    ):
        slot = max(1, target_slot or 1)
        eff_count = max(my_board_count, slot, 1)
        return board_slot_coords(slot, eff_count, is_opponent=False), f"我方#{slot}"

    # 3. Implicit ATTACK target when only target_slot is supplied
    if "ATTACK" in action_upper:
        if target_slot is not None and target_slot >= 1:
            eff_count = max(opp_board_count, target_slot, 1)
            return board_slot_coords(target_slot, eff_count, is_opponent=True), f"敌方#{target_slot}"
        return OPP_HERO_COORDS, "敌方英雄"

    # 4. Friendly board placement (PLAY_CARD onto board)
    if "PLAY" in action_upper or action_upper in ("CAST", "SUMMON", "EQUIP"):
        board_pos = _resolve_one_based_slot(act, "board_pos", "position", "insert_pos", "board_slot")
        if board_pos is None and norm in ("board", "my_board", "play") and target_slot is not None and target_slot >= 1:
            board_pos = target_slot
        if board_pos is not None and board_pos >= 1:
            new_count = min(7, max(my_board_count + 1, board_pos)) if my_board_count > 0 else max(1, min(7, board_pos))
            return board_slot_coords(board_pos, new_count, is_opponent=False), f"场面#{board_pos}"
        return BOARD_CENTER_COORDS, "场面"

    # 5. Untargeted Hero Power / Location activation
    return (0.0, 0.0), ""


def resolve_action_arrow(
    act: Any,
    state: dict[str, Any] | None,
    *,
    order: int = 1,
    has_lethal: bool = False,
) -> tuple[VisualArrow | None, str]:
    """
    Convert a single structured action (dataclass or dict) into `(VisualArrow | None, step_text)`.
    Supports `PLAY_CARD`, `FORGE`/`TRADE`, `HERO_POWER`, `USE_LOCATION`, `ATTACK`, `MULLIGAN`, `END_TURN`.
    """
    if isinstance(act, VisualArrow):
        return copy.copy(act), act.label or f"{circled_number(act.order)} 战术动作"

    if isinstance(act, str):
        cleaned = act.strip()
        return None, cleaned

    # Preserve pre-projected coordinates if caller already populated src_bx/dst_bx
    pre_sbx = _get_attr(act, "src_bx")
    pre_sby = _get_attr(act, "src_by")
    pre_dbx = _get_attr(act, "dst_bx")
    pre_dby = _get_attr(act, "dst_by")
    if all(v is not None for v in (pre_sbx, pre_sby, pre_dbx, pre_dby)):
        lbl = str(_get_attr(act, "label", "card_name", "description", default="") or "")
        col = str(_get_attr(act, "color", default=COLOR_ARROW_LETHAL if has_lethal else COLOR_ARROW_PLAY))
        ord_num = int(_get_attr(act, "order", default=order) or order)
        arrow = VisualArrow(
            src_bx=float(pre_sbx),
            src_by=float(pre_sby),
            dst_bx=float(pre_dbx),
            dst_by=float(pre_dby),
            color=col,
            label=lbl,
            order=ord_num,
        )
        step_desc = str(_get_attr(act, "description", "summary", "text", default=lbl) or lbl)
        return arrow, step_desc

    my_hand: list[dict[str, Any]] = list((state or {}).get("my_hand") or [])
    my_board: list[dict[str, Any]] = list((state or {}).get("my_board") or [])
    opp_board: list[dict[str, Any]] = list((state or {}).get("opp_board") or [])

    raw_kind = _enum_or_str(_get_attr(act, "action_type", "kind", "type", "action", "op"))
    kind_upper = raw_kind.strip().upper().replace("-", "_")
    card_id = str(_get_attr(act, "card_id", default="") or "")
    card_name_str = str(_get_attr(act, "card_name", "name", default="") or "")
    explicit_desc = str(_get_attr(act, "description", "summary", "step_text", "text", default="") or "").strip()
    badge_num = circled_number(order)

    # END TURN / PASS
    if kind_upper in ("END_TURN", "PASS", "TURN_END"):
        return None, explicit_desc or f"{badge_num} 结束回合"

    # FORGE / TRADE -> drag hand card onto friendly deck
    if kind_upper in ("FORGE", "TRADE", "TRADEABLE", "DRAG_TO_DECK"):
        slot = _resolve_one_based_slot(
            act,
            "hand_slot",
            "card_slot",
            "src_slot",
            "source_slot",
            "slot",
            "zone_pos",
            index_keys=("hand_index", "src_index"),
        )
        if slot is None:
            slot = _find_slot_by_card(my_hand, card_id, card_name_str) or 1
        slot = max(1, slot)
        eff_hand = max(len(my_hand), slot, 1)
        src_bx, src_by = hand_slot_coords(slot, eff_hand)
        dst_bx, dst_by = MY_DECK_COORDS
        if not card_name_str and 1 <= slot <= len(my_hand):
            card_name_str = str(my_hand[slot - 1].get("name", ""))
        verb = "锻造" if "FORGE" in kind_upper else "交易"
        short_lbl = str(_get_attr(act, "label", default="") or f"{verb} #{slot}")
        step_txt = explicit_desc or f"{badge_num} {verb}手牌 #{slot} {card_name_str} → 牌库".replace("  ", " ").strip()
        return (
            VisualArrow(
                src_bx=src_bx,
                src_by=src_by,
                dst_bx=dst_bx,
                dst_by=dst_by,
                color=COLOR_ARROW_FORGE,
                label=short_lbl,
                order=order,
            ),
            step_txt,
        )

    # PLAY_CARD (hand -> board / hero / minion)
    if kind_upper in (
        "PLAY_CARD",
        "PLAY",
        "PLAY_MINION",
        "PLAY_SPELL",
        "PLAY_WEAPON",
        "PLAY_LOCATION",
        "PLAY_HERO",
        "CAST",
        "SUMMON",
        "EQUIP",
    ):
        slot = _resolve_one_based_slot(
            act,
            "hand_slot",
            "card_slot",
            "src_slot",
            "source_slot",
            "slot",
            "zone_pos",
            index_keys=("hand_index", "src_index"),
        )
        if slot is None:
            slot = _find_slot_by_card(my_hand, card_id, card_name_str) or 1
        slot = max(1, slot)
        eff_hand = max(len(my_hand), slot, 1)
        src_bx, src_by = hand_slot_coords(slot, eff_hand)
        if not card_name_str and 1 <= slot <= len(my_hand):
            card_name_str = str(my_hand[slot - 1].get("name", ""))

        (dst_bx, dst_by), target_cn = _resolve_target_coords(
            act,
            action_upper="PLAY_CARD",
            my_board_count=len(my_board),
            opp_board_count=len(opp_board),
        )
        color = COLOR_ARROW_LETHAL if has_lethal else COLOR_ARROW_PLAY
        short_lbl = str(_get_attr(act, "label", default="") or (card_name_str or f"出牌#{slot}"))
        step_txt = explicit_desc or f"{badge_num} 打出 #{slot} {card_name_str} → {target_cn}".replace("  ", " ").strip()
        return (
            VisualArrow(
                src_bx=src_bx,
                src_by=src_by,
                dst_bx=dst_bx,
                dst_by=dst_by,
                color=color,
                label=short_lbl,
                order=order,
            ),
            step_txt,
        )

    # HERO_POWER
    if kind_upper in ("HERO_POWER", "USE_HERO_POWER", "HP"):
        src_bx, src_by = MY_HERO_POWER_COORDS
        (dst_bx, dst_by), target_cn = _resolve_target_coords(
            act,
            action_upper="HERO_POWER",
            my_board_count=len(my_board),
            opp_board_count=len(opp_board),
        )
        if (dst_bx, dst_by) == (0.0, 0.0):
            dst_bx, dst_by = (src_bx, round(src_by - 0.09, 4))
        color = COLOR_ARROW_LETHAL if has_lethal else COLOR_ARROW_SKILL
        short_lbl = str(_get_attr(act, "label", default="") or "英雄技能")
        suffix = f" → {target_cn}" if target_cn else ""
        step_txt = explicit_desc or f"{badge_num} 使用英雄技能{suffix}"
        return (
            VisualArrow(
                src_bx=src_bx,
                src_by=src_by,
                dst_bx=dst_bx,
                dst_by=dst_by,
                color=color,
                label=short_lbl,
                order=order,
            ),
            step_txt,
        )

    # USE_LOCATION
    if kind_upper in ("USE_LOCATION", "ACTIVATE_LOCATION", "LOCATION"):
        slot = _resolve_one_based_slot(
            act,
            "location_slot",
            "board_slot",
            "minion_slot",
            "src_slot",
            "source_slot",
            "slot",
            "zone_pos",
            index_keys=("board_index", "src_index"),
        )
        if slot is None:
            slot = _find_slot_by_card(my_board, card_id, card_name_str)
            if slot is None:
                for idx, ent in enumerate(my_board, 1):
                    if ent.get("kind") == "location":
                        slot = idx
                        break
            slot = slot or 1
        slot = max(1, slot)
        eff_board = max(len(my_board), slot, 1)
        src_bx, src_by = board_slot_coords(slot, eff_board, is_opponent=False)
        if not card_name_str and 1 <= slot <= len(my_board):
            card_name_str = str(my_board[slot - 1].get("name", ""))

        (dst_bx, dst_by), target_cn = _resolve_target_coords(
            act,
            action_upper="USE_LOCATION",
            my_board_count=len(my_board),
            opp_board_count=len(opp_board),
        )
        if (dst_bx, dst_by) == (0.0, 0.0):
            dst_bx, dst_by = (src_bx, round(src_by - 0.085, 4))
        color = COLOR_ARROW_LETHAL if has_lethal else COLOR_ARROW_SKILL
        short_lbl = str(_get_attr(act, "label", default="") or (card_name_str or f"地标#{slot}"))
        suffix = f" → {target_cn}" if target_cn else ""
        step_txt = explicit_desc or f"{badge_num} 激活地标 #{slot} {card_name_str}{suffix}".replace("  ", " ").strip()
        return (
            VisualArrow(
                src_bx=src_bx,
                src_by=src_by,
                dst_bx=dst_bx,
                dst_by=dst_by,
                color=color,
                label=short_lbl,
                order=order,
            ),
            step_txt,
        )

    # ATTACK (friendly minion or hero -> opponent minion or hero)
    if kind_upper in ("ATTACK", "MINION_ATTACK", "HERO_ATTACK", "FACE"):
        attacker_type = _enum_or_str(
            _get_attr(act, "attacker_type", "src_type", "source_type", "attacker_kind")
        ).strip().lower()
        raw_attacker = _get_attr(act, "attacker")
        if isinstance(raw_attacker, str) and not attacker_type:
            m_att = _COMPOSITE_TARGET_RE.match(raw_attacker.strip())
            if m_att:
                attacker_type = m_att.group(1).lower()
            else:
                attacker_type = raw_attacker.strip().lower()

        slot = _resolve_one_based_slot(
            act,
            "attacker_slot",
            "minion_slot",
            "board_slot",
            "src_slot",
            "source_slot",
            "slot",
            "zone_pos",
            index_keys=("attacker_index", "src_index"),
        )
        if slot is None and isinstance(raw_attacker, str):
            m_att = _COMPOSITE_TARGET_RE.match(raw_attacker.strip())
            if m_att:
                slot = int(m_att.group(2))

        is_hero_attacker = (
            kind_upper == "HERO_ATTACK"
            or attacker_type in ("my_hero", "hero", "friendly_hero", "self_hero")
            or bool(_get_attr(act, "is_hero", "hero_attack", default=False))
            or slot == 0
        )

        if is_hero_attacker:
            src_bx, src_by = MY_HERO_COORDS
            attacker_cn = "我方英雄"
        else:
            if slot is None:
                slot = _find_slot_by_card(my_board, card_id, card_name_str) or 1
            slot = max(1, slot)
            eff_board = max(len(my_board), slot, 1)
            src_bx, src_by = board_slot_coords(slot, eff_board, is_opponent=False)
            if not card_name_str and 1 <= slot <= len(my_board):
                card_name_str = str(my_board[slot - 1].get("name", ""))
            attacker_cn = f"随从 #{slot} {card_name_str}".strip()

        (dst_bx, dst_by), target_cn = _resolve_target_coords(
            act,
            action_upper="ATTACK",
            my_board_count=len(my_board),
            opp_board_count=len(opp_board),
        )
        color = COLOR_ARROW_LETHAL if has_lethal else COLOR_ARROW_ATTACK
        short_lbl = str(_get_attr(act, "label", default="") or f"攻击→{target_cn}")
        step_txt = explicit_desc or f"{badge_num} {attacker_cn} 攻击 → {target_cn}"
        return (
            VisualArrow(
                src_bx=src_bx,
                src_by=src_by,
                dst_bx=dst_bx,
                dst_by=dst_by,
                color=color,
                label=short_lbl,
                order=order,
            ),
            step_txt,
        )

    # TITAN_ABILITY / LAUNCH_STARSHIP on friendly board
    if kind_upper in ("TITAN_ABILITY", "USE_TITAN", "LAUNCH_STARSHIP", "STARSHIP"):
        slot = _resolve_one_based_slot(act, "board_slot", "slot", "zone_pos")
        if slot is None:
            slot = _find_slot_by_card(my_board, card_id, card_name_str) or 1
        eff_board = max(len(my_board), slot, 1)
        src_bx, src_by = board_slot_coords(slot, eff_board, is_opponent=False)
        (dst_bx, dst_by), target_cn = _resolve_target_coords(
            act,
            action_upper="USE_LOCATION",
            my_board_count=len(my_board),
            opp_board_count=len(opp_board),
        )
        if (dst_bx, dst_by) == (0.0, 0.0):
            dst_bx, dst_by = (src_bx, round(src_by - 0.095, 4))
        color = COLOR_ARROW_LETHAL if has_lethal else COLOR_ARROW_SKILL
        default_lbl = "发射星舰" if "STARSHIP" in kind_upper else (card_name_str or "泰坦技能")
        step_txt = explicit_desc or f"{badge_num} {default_lbl}"
        return (
            VisualArrow(
                src_bx=src_bx,
                src_by=src_by,
                dst_bx=dst_bx,
                dst_by=dst_by,
                color=color,
                label=default_lbl,
                order=order,
            ),
            step_txt,
        )

    # MULLIGAN (draw replace arrows ONLY on replaced cards when keep_entity_ids is provided)
    if kind_upper in ("MULLIGAN_REPLACE", "REPLACE", "MULLIGAN"):
        keep_ids = _get_attr(act, "keep_entity_ids", "keep_ids")
        if kind_upper == "MULLIGAN" and keep_ids is not None and my_hand:
            keep_set = {int(x) for x in keep_ids if isinstance(x, (int, float))}
            non_coin = [c for c in my_hand if not c.get("is_coin")]
            replaced_idx = next(
                (i for i, c in enumerate(non_coin, 1) if c.get("entity_id") not in keep_set),
                None,
            )
            if replaced_idx is None:
                return None, explicit_desc or f"{badge_num} 保留全部起手牌"
            slot = replaced_idx
            non_coin_count = max(len(non_coin), slot, 3)
        else:
            slot = _resolve_one_based_slot(act, "hand_slot", "card_slot", "slot", index_keys=("hand_index",)) or 1
            non_coin_count = sum(1 for c in my_hand if not c.get("is_coin")) or max(3, slot)
        src_bx, src_by = mulligan_slot_coords(slot, non_coin_count)
        return (
            VisualArrow(
                src_bx=src_bx,
                src_by=src_by,
                dst_bx=src_bx,
                dst_by=round(src_by + 0.13, 4),
                color=COLOR_DANGER_BORDER,
                label="换掉",
                order=order,
            ),
            explicit_desc or f"{badge_num} 替换起手牌 #{slot}",
        )

    return None, explicit_desc


def _extract_secret_summary(tactical_report: Any, state: dict[str, Any] | None) -> list[str]:
    lines: list[str] = []
    raw_summary = _get_attr(tactical_report, "secret_summary", "secrets_summary")
    if isinstance(raw_summary, str) and raw_summary.strip():
        lines.extend(s.strip() for s in raw_summary.splitlines() if s.strip())
    elif isinstance(raw_summary, (list, tuple)):
        for item in raw_summary:
            if isinstance(item, str) and item.strip():
                lines.append(item.strip())

    if not lines:
        secrets_obj = _get_attr(
            tactical_report,
            "secrets",
            "secret_candidates",
            "secret_tracker",
            "active_secrets",
        )
        if isinstance(secrets_obj, (list, tuple)):
            cand_names: list[str] = []
            for item in secrets_obj:
                if isinstance(item, str) and item.strip():
                    lines.append(item.strip())
                elif item is not None:
                    cands = _get_attr(item, "candidates", "remaining_candidates", "possible_secrets")
                    if isinstance(cands, (list, tuple)) and cands:
                        cand_str = " / ".join(str(c) for c in cands[:5])
                        lines.append(f"候选奥秘: {cand_str}")
                    else:
                        nm = _get_attr(item, "name", "secret_name", "label")
                        if nm:
                            cand_names.append(str(nm))
                    probe = _get_attr(item, "probe_order", "probe_advice", "probe_tip")
                    if isinstance(probe, str) and probe.strip():
                        lines.append(f"测秘建议: {probe.strip()}")
                    elif isinstance(probe, (list, tuple)) and probe:
                        lines.append("测秘顺序: " + " → ".join(str(p) for p in probe[:4]))
            if cand_names and not lines:
                lines.append("候选奥秘: " + " / ".join(cand_names[:5]))
        elif secrets_obj is not None and not isinstance(secrets_obj, (str, int, float, bool)):
            cands = _get_attr(secrets_obj, "candidates", "remaining_candidates")
            if isinstance(cands, (list, tuple)) and cands:
                lines.append("候选奥秘: " + " / ".join(str(c) for c in cands[:5]))
            probe = _get_attr(secrets_obj, "probe_order", "probe_advice")
            if isinstance(probe, str) and probe.strip():
                lines.append(f"测秘建议: {probe.strip()}")
            elif isinstance(probe, (list, tuple)) and probe:
                lines.append("测秘顺序: " + " → ".join(str(p) for p in probe[:4]))

    probe_top = _get_attr(tactical_report, "secret_probe_order", "probe_order", "probe_advice")
    if probe_top and not any("测秘" in ln for ln in lines):
        if isinstance(probe_top, str) and probe_top.strip():
            lines.append(f"测秘顺序: {probe_top.strip()}")
        elif isinstance(probe_top, (list, tuple)) and probe_top:
            lines.append("测秘顺序: " + " → ".join(str(p) for p in probe_top[:4]))

    if not lines and state:
        sec_analysis = state.get("secret_analysis") or []
        if isinstance(sec_analysis, (list, tuple)) and sec_analysis:
            for idx_s, sec in enumerate(sec_analysis, 1):
                if not isinstance(sec, dict):
                    continue
                cls_lbl = str(sec.get("secret_class") or "Unknown")
                cands = sec.get("candidates") or []
                cand_names = [
                    str(c.get("name", c)) if isinstance(c, dict) else str(c)
                    for c in cands[:5]
                ]
                if cand_names:
                    lines.append(f"奥秘#{idx_s}[{cls_lbl}]: {' / '.join(cand_names)}")
                probe = str(sec.get("probe_advice") or "").strip()
                if probe and idx_s == 1:
                    lines.append(f"测秘建议: {probe}")
        if not lines:
            opp_secrets = (state.get("opp_hero") or {}).get("secrets") or []
            if opp_secrets:
                lines.append(f"敌方挂有 {len(opp_secrets)} 个奥秘: {', '.join(str(s) for s in opp_secrets)}")

    return lines


def _extract_remaining_outs(
    tactical_report: Any,
    state: dict[str, Any] | None,
    deck_info: DeckInfo | Any | None,
) -> list[str]:
    outs_raw = _get_attr(tactical_report, "remaining_outs", "key_outs", "outs", "draw_odds")
    result: list[str] = []
    if isinstance(outs_raw, str) and outs_raw.strip():
        return [ln.strip() for ln in outs_raw.splitlines() if ln.strip()]
    if isinstance(outs_raw, (list, tuple)):
        for item in outs_raw:
            if isinstance(item, str) and item.strip():
                result.append(item.strip())
            elif item is not None:
                nm = str(_get_attr(item, "name", "card_name", "label", default="") or "").strip()
                cnt = _get_attr(item, "count", "remaining", default=1)
                deck_sz = _get_attr(item, "deck_size", "total_remaining", default=None)
                odds = _get_attr(item, "odds_str", "odds", "probability", default=None)
                cost = _get_attr(item, "cost", default=None)
                prefix = f"[{cost}] " if cost is not None else ""
                if nm:
                    if deck_sz:
                        result.append(f"{prefix}{nm} ({cnt}/{deck_sz})")
                    elif isinstance(odds, float):
                        result.append(f"{prefix}{nm} x{cnt} ({odds * 100:.0f}%)")
                    elif odds:
                        result.append(f"{prefix}{nm} ({odds})")
                    else:
                        result.append(f"{prefix}{nm} x{cnt}")
        if result:
            return result[:8]

    if deck_info is not None and hasattr(deck_info, "compute_remaining") and state is not None:
        drawn = state.get("my_drawn_card_ids") or {}
        remaining_cards = deck_info.compute_remaining(drawn)
        if remaining_cards:
            deck_count = int((state.get("my_hero") or {}).get("deck_count") or 0)
            denom = max(deck_count, sum(c.count for c in remaining_cards), 1)
            for c in remaining_cards[:7]:
                result.append(f"[{c.cost}] {c.name} ({c.count}/{denom})")
    return result


def build_overlay_state_from_match(
    state: dict[str, Any] | None,
    tactical_report: Any = None,
    decision_plan: Any = None,
    playbook: DeckPlaybook | Any | None = None,
    mode: str = "COACH",
    status_text: str = "",
    *,
    deck_info: DeckInfo | Any | None = None,
    match_plan: str = "",
    streaming_text: str = "",
    win_loss_record: str = "",
) -> OverlayState:
    """
    Build a rich `OverlayState` from `(state, tactical_report, decision_plan, playbook, mode, status_text)`,
    computing exact `(src_bx, src_by) -> (dst_bx, dst_by)` `VisualArrow`s for `PLAY_CARD`,
    `FORGE`/`TRADE`, `HERO_POWER`, `USE_LOCATION`, and `ATTACK` actions.
    """
    norm_mode = (mode or "COACH").strip().upper() or "COACH"
    turn = int((state or {}).get("turn", 0) or 0)
    phase = str((state or {}).get("phase", "idle") or "idle")

    resolved_status = status_text.strip()
    if not resolved_status:
        if phase == "idle" or not state:
            resolved_status = "等待对局..."
        elif phase == "mulligan":
            resolved_status = "开局换牌定调阶段"
        elif phase == "gameover":
            outcome = str(state.get("my_outcome", "unknown"))
            resolved_status = {
                "won": "对局结束 · 胜利",
                "lost": "对局结束 · 惜败",
                "tied": "对局结束 · 平局",
            }.get(outcome, "对局已结束")
        else:
            who = "我方回合" if state.get("is_my_turn") else "对手回合"
            resolved_status = f"Turn {turn} · {who}"

    # Archetype banner & win-loss record
    archetype_banner = ""
    resolved_wl = win_loss_record.strip()
    if playbook is not None:
        pb_name = str(_get_attr(playbook, "name", default="") or "").strip()
        pb_arch = str(_get_attr(playbook, "archetype", default="") or "").strip()
        if pb_name and pb_arch and pb_arch not in pb_name:
            archetype_banner = f"{pb_name}（{pb_arch}）"
        else:
            archetype_banner = pb_name or pb_arch
        if not resolved_wl:
            wins = int(_get_attr(playbook, "wins", default=0) or 0)
            losses = int(_get_attr(playbook, "losses", default=0) or 0)
            games = int(_get_attr(playbook, "games_played", default=0) or 0)
            if games > 0 or (wins + losses) > 0:
                wr = int(round(100.0 * wins / max(1, wins + losses)))
                resolved_wl = f"{wins}W-{losses}L ({wr}%)"
    elif deck_info is not None:
        d_name = str(_get_attr(deck_info, "name", default="") or "").strip()
        d_cls = str(_get_attr(deck_info, "hero_class", default="") or "").strip()
        archetype_banner = f"{d_name} ({d_cls})" if (d_name and d_cls) else d_name

    # Match Plan
    resolved_plan = (
        match_plan.strip()
        or str(_get_attr(decision_plan, "match_plan", "game_plan", "plan", default="") or "").strip()
        or str(_get_attr(tactical_report, "match_plan", default="") or "").strip()
    )

    # Opponent Archetype Read
    raw_opp_arch = (
        _get_attr(
            tactical_report,
            "opp_archetype",
            "opponent_archetype",
            "inferred_opp_archetype",
            "archetype_guess",
        )
        or _get_attr(decision_plan, "opp_archetype", "opponent_archetype")
        or (state.get("opp_archetype") if isinstance(state, dict) else None)
    )
    opp_archetype = ""
    if isinstance(raw_opp_arch, str):
        opp_archetype = raw_opp_arch.strip()
    elif raw_opp_arch is not None:
        arch_nm = str(_get_attr(raw_opp_arch, "name", "archetype", "label", default="") or "").strip()
        conf = _get_attr(raw_opp_arch, "confidence", default=None)
        if arch_nm and isinstance(conf, (int, float)):
            pct = int(round(conf * 100)) if conf <= 1.0 else int(round(conf))
            opp_archetype = f"{arch_nm} ({pct}%)"
        else:
            opp_archetype = arch_nm
    if not opp_archetype and state:
        opp_cls_name = str((state.get("opp_hero") or {}).get("name", "") or "").strip()
        if opp_cls_name and opp_cls_name != "Unknown":
            opp_archetype = opp_cls_name

    # Lethal & Danger Evaluation
    lethal_sub = _get_attr(tactical_report, "lethal", "lethal_result", "lethal_check")
    has_lethal = bool(
        _get_attr(tactical_report, "has_lethal", "is_lethal", default=False)
        or _get_attr(lethal_sub, "has_lethal", "found", "is_lethal", default=False)
        or _get_attr(decision_plan, "has_lethal", default=False)
    )
    lethal_summary = str(
        _get_attr(tactical_report, "lethal_summary", "lethal_line", "lethal_description", "lethal_text", default="")
        or _get_attr(lethal_sub, "summary", "description", "line", default="")
        or ""
    ).strip()
    if has_lethal and not lethal_summary:
        lethal_summary = "发现本回合确定性斩杀线！"

    danger_sub = _get_attr(tactical_report, "danger", "survival", "threat")
    raw_danger = _enum_or_str(
        _get_attr(tactical_report, "danger_level", "threat_level", "risk_level")
        or _get_attr(danger_sub, "danger_level", "level")
        or "SAFE"
    )
    danger_level = raw_danger.strip().upper() or "SAFE"
    if bool(_get_attr(tactical_report, "dead_on_board", "opp_has_lethal", default=False)):
        danger_level = "DEAD_ON_BOARD"
    danger_summary = str(
        _get_attr(tactical_report, "danger_summary", "threat_summary", "survival_summary", default="")
        or _get_attr(danger_sub, "summary", "description", default="")
        or ""
    ).strip()

    # Opponent Hand Badges
    opp_hand_badges: list[dict[str, Any]] = []
    raw_badges = _get_nonempty(
        tactical_report,
        "opp_hand_badges",
        "opp_hand_slots",
        "opp_hand",
        "opponent_hand",
        "hand_tracks",
        "tracked_opp_hand",
    )
    if raw_badges is None and state:
        raw_badges = state.get("opp_hand") or state.get("opp_hand_badges") or state.get("opp_hand_tracks")
    if isinstance(raw_badges, (list, tuple)):
        for idx, item in enumerate(raw_badges, 1):
            opp_hand_badges.append(format_opp_hand_badge(item, fallback_slot=idx))
        opp_hand_badges.sort(key=lambda b: int(b.get("slot", 0)))

    # Secret Summary & Remaining Deck Outs
    secret_summary = _extract_secret_summary(tactical_report, state)
    remaining_outs = _extract_remaining_outs(tactical_report, state, deck_info)

    # Actions -> VisualArrows + Recommended Steps
    visual_arrows: list[VisualArrow] = []
    recommended_steps: list[str] = []

    explicit_arrows = _get_nonempty(decision_plan, "visual_arrows", "arrows")
    if isinstance(explicit_arrows, (list, tuple)):
        for idx, arr in enumerate(explicit_arrows, 1):
            resolved_arr, _ = resolve_action_arrow(arr, state, order=idx, has_lethal=has_lethal)
            if resolved_arr is not None:
                visual_arrows.append(resolved_arr)

    explicit_steps = _get_nonempty(decision_plan, "recommended_steps", "step_descriptions")
    if isinstance(explicit_steps, (list, tuple)):
        recommended_steps = [str(s).strip() for s in explicit_steps if str(s).strip()]

    raw_actions: Any = None
    if isinstance(decision_plan, (list, tuple)):
        raw_actions = decision_plan
    elif decision_plan is not None and not isinstance(decision_plan, str):
        raw_actions = _get_nonempty(decision_plan, "actions", "steps", "turn_actions")

    if raw_actions is None and has_lethal:
        raw_actions = _get_nonempty(tactical_report, "lethal_actions", "lethal_steps") or _get_nonempty(
            lethal_sub, "actions", "steps"
        )

    if isinstance(raw_actions, (list, tuple)):
        arrow_order = len(visual_arrows) + 1
        synthesized_steps: list[str] = []
        for idx, act in enumerate(raw_actions, 1):
            arr, step_txt = resolve_action_arrow(
                act,
                state,
                order=arrow_order if not visual_arrows else idx,
                has_lethal=has_lethal,
            )
            if arr is not None and not explicit_arrows:
                arr.order = arrow_order
                visual_arrows.append(arr)
                arrow_order += 1
            if step_txt:
                synthesized_steps.append(step_txt)
        if not recommended_steps:
            recommended_steps = synthesized_steps
    elif isinstance(decision_plan, str) and decision_plan.strip() and not recommended_steps:
        for line in decision_plan.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("==="):
                recommended_steps.append(stripped)

    if not recommended_steps and has_lethal and lethal_summary:
        recommended_steps.append(f"⚡ 斩杀执行: {lethal_summary}")

    resolved_stream = streaming_text or str(_get_attr(decision_plan, "streaming_text", default="") or "")

    return OverlayState(
        mode=norm_mode,
        status_text=resolved_status,
        turn=turn,
        phase=phase,
        archetype_banner=archetype_banner,
        match_plan=resolved_plan,
        opp_archetype=opp_archetype,
        has_lethal=has_lethal,
        lethal_summary=lethal_summary,
        danger_level=danger_level,
        danger_summary=danger_summary,
        recommended_steps=recommended_steps,
        streaming_text=resolved_stream,
        visual_arrows=visual_arrows,
        opp_hand_badges=opp_hand_badges,
        secret_summary=secret_summary,
        remaining_outs=remaining_outs,
        win_loss_record=resolved_wl,
    )


# ---------------------------------------------------------------------------
# 64-Bit Safe Win32 Interop Layer
# ---------------------------------------------------------------------------

_IS_WIN32 = sys.platform == "win32"


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


if _IS_WIN32:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)

    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    _user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    _user32.FindWindowW.restype = wintypes.HWND

    _user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
    _user32.EnumWindows.restype = wintypes.BOOL

    _user32.IsWindow.argtypes = [wintypes.HWND]
    _user32.IsWindow.restype = wintypes.BOOL

    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL

    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL

    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int

    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int

    _user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    _user32.GetClientRect.restype = wintypes.BOOL

    _user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(_POINT)]
    _user32.ClientToScreen.restype = wintypes.BOOL

    _user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
    _user32.GetCursorPos.restype = wintypes.BOOL

    _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _user32.GetAsyncKeyState.restype = wintypes.SHORT

    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int

    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wintypes.HWND

    _user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    _user32.GetAncestor.restype = wintypes.HWND

    _GetWindowLongPtr = getattr(_user32, "GetWindowLongPtrW", _user32.GetWindowLongW)
    _SetWindowLongPtr = getattr(_user32, "SetWindowLongPtrW", _user32.SetWindowLongW)
    _GetWindowLongPtr.argtypes = [wintypes.HWND, ctypes.c_int]
    _GetWindowLongPtr.restype = ctypes.c_ssize_t
    _SetWindowLongPtr.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    _SetWindowLongPtr.restype = ctypes.c_ssize_t
else:  # pragma: no cover
    _user32 = None
    _GetWindowLongPtr = None
    _SetWindowLongPtr = None

_HS_TITLES: tuple[str, ...] = ("炉石传说", "Hearthstone", "《爐石戰記》", "爐石戰記")


def find_hearthstone_hwnd() -> int:
    """Locate the active Hearthstone Unity window handle (`HWND`), returning `0` if not open."""
    if not _IS_WIN32 or _user32 is None:
        return 0

    for title in _HS_TITLES:
        hwnd = _user32.FindWindowW("UnityWndClass", title)
        if hwnd and _user32.IsWindow(hwnd) and _user32.IsWindowVisible(hwnd):
            return int(hwnd)

    found_hwnd = 0

    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        nonlocal found_hwnd
        if not hwnd or not _user32.IsWindowVisible(hwnd):
            return True
        cls_buf = ctypes.create_unicode_buffer(64)
        if _user32.GetClassNameW(hwnd, cls_buf, 64) <= 0:
            return True
        if cls_buf.value != "UnityWndClass":
            return True
        title_buf = ctypes.create_unicode_buffer(128)
        _user32.GetWindowTextW(hwnd, title_buf, 128)
        t_val = title_buf.value.strip()
        if any(tok.lower() in t_val.lower() for tok in _HS_TITLES):
            found_hwnd = int(hwnd)
            return False
        return True

    _user32.EnumWindows(_WNDENUMPROC(_enum_cb), 0)
    return found_hwnd


def is_window_minimized(hwnd: int) -> bool:
    if not _IS_WIN32 or _user32 is None or not hwnd:
        return False
    return bool(_user32.IsIconic(hwnd))


def get_hearthstone_client_rect(hwnd: int) -> WindowRect | None:
    """Return Hearthstone's client area in screen coordinates, or `None` if minimized/invalid."""
    if not _IS_WIN32 or _user32 is None or not hwnd:
        return None
    if not _user32.IsWindow(hwnd) or _user32.IsIconic(hwnd):
        return None
    rc = _RECT()
    if not _user32.GetClientRect(hwnd, ctypes.byref(rc)):
        return None
    width = int(rc.right - rc.left)
    height = int(rc.bottom - rc.top)
    if width <= 64 or height <= 64:
        return None
    pt = _POINT(0, 0)
    if not _user32.ClientToScreen(hwnd, ctypes.byref(pt)):
        return None
    return WindowRect(left=int(pt.x), top=int(pt.y), width=width, height=height)


def get_foreground_hwnd() -> int:
    if not _IS_WIN32 or _user32 is None:
        return 0
    hwnd = _user32.GetForegroundWindow()
    return int(hwnd) if hwnd else 0


def get_primary_screen_size() -> tuple[int, int]:
    if not _IS_WIN32 or _user32 is None:
        return (1920, 1080)
    w = int(_user32.GetSystemMetrics(0)) or 1920
    h = int(_user32.GetSystemMetrics(1)) or 1080
    return (w, h)


def get_cursor_pos() -> tuple[int, int]:
    if not _IS_WIN32 or _user32 is None:
        return (-1, -1)
    pt = _POINT()
    if not _user32.GetCursorPos(ctypes.byref(pt)):
        return (-1, -1)
    return (int(pt.x), int(pt.y))


def is_key_down(vk_code: int) -> bool:
    if not _IS_WIN32 or _user32 is None:
        return False
    return bool(_user32.GetAsyncKeyState(vk_code) & 0x8000)


def resolve_top_level_hwnd(tk_winfo_id: int) -> int:
    """Resolve the true Win32 top-level wrapper HWND for an `overrideredirect(True)` Tk root."""
    if not _IS_WIN32 or _user32 is None or not tk_winfo_id:
        return tk_winfo_id
    root_hwnd = _user32.GetAncestor(tk_winfo_id, GA_ROOT)
    return int(root_hwnd) if root_hwnd else int(tk_winfo_id)


def apply_overlay_exstyle(top_hwnd: int, *, click_through: bool) -> int:
    """
    Apply Win32 `WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE`
    and set/clear `WS_EX_TRANSPARENT` for click-through vs Control Pill hover interaction.
    """
    if not _IS_WIN32 or _GetWindowLongPtr is None or _SetWindowLongPtr is None or not top_hwnd:
        return 0
    current = int(_GetWindowLongPtr(top_hwnd, GWL_EXSTYLE))
    base_flags = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
    if click_through:
        target = current | base_flags | WS_EX_TRANSPARENT
    else:
        target = (current | base_flags) & ~WS_EX_TRANSPARENT
    if target != current:
        _SetWindowLongPtr(top_hwnd, GWL_EXSTYLE, target)
    return target


# ---------------------------------------------------------------------------
# Canvas Shape Primitives
# ---------------------------------------------------------------------------


def _tk_safe_text(text: str) -> str:
    """Ensure text contains only Tcl/Tk 8.6 safe BMP characters (`<= U+FFFF`)."""
    if not text:
        return ""
    if all(ord(ch) <= 0xFFFF for ch in text):
        return text
    return "".join(ch if ord(ch) <= 0xFFFF else "✦" for ch in text)


def _rounded_rect_points(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    radius: float = 10.0,
) -> list[float]:
    """Generate crisp 16-vertex quarter-circle rounded rectangle polygon coordinates."""
    r = max(0.0, min(radius, (x2 - x1) * 0.5, (y2 - y1) * 0.5))
    if r <= 0.5:
        return [x1, y1, x2, y1, x2, y2, x1, y2]

    pts: list[float] = []
    corners = [
        (x2 - r, y1 + r, -math.pi * 0.5, 0.0),
        (x2 - r, y2 - r, 0.0, math.pi * 0.5),
        (x1 + r, y2 - r, math.pi * 0.5, math.pi),
        (x1 + r, y1 + r, math.pi, math.pi * 1.5),
    ]
    for cx, cy, a_start, a_end in corners:
        for step in range(4):
            ang = a_start + (a_end - a_start) * (step / 3.0)
            pts.extend((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return pts


def _point_in_rect(px: float, py: float, rect: tuple[float, float, float, float] | None, pad: float = 0.0) -> bool:
    if rect is None:
        return False
    x1, y1, x2, y2 = rect
    return (x1 - pad) <= px <= (x2 + pad) and (y1 - pad) <= py <= (y2 + pad)


# ---------------------------------------------------------------------------
# TacticalOverlay (Dedicated Daemon Thread + Win32 Layered HUD)
# ---------------------------------------------------------------------------


class TacticalOverlay:
    """
    Pro-Grade Hearthstone Desktop Tactical Overlay HUD (`tkinter` + Win32 Layered Click-Through).

    Runs its `tkinter.Tk` loop inside a dedicated daemon `threading.Thread` and communicates
    strictly via a thread-safe `queue.Queue` + `RLock`.
    """

    def __init__(
        self,
        *,
        initial_state: OverlayState | None = None,
        auto_hide_when_unfocused: bool = False,
        tick_ms: int = 50,
        alpha: float = 0.93,
        headless: bool = False,
        start_hidden: bool = False,
        poll_pause_hotkey: bool = False,
        on_toggle_autoplay: Callable[[], Any] | None = None,
        on_toggle_pause: Callable[[], Any] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()

        self._state: OverlayState = copy.deepcopy(initial_state) if initial_state is not None else OverlayState()
        self._last_active_mode: str = (
            self._state.mode if self._state.mode in ("COACH", "AUTOPLAY") else "COACH"
        )
        self._auto_hide_when_unfocused = bool(auto_hide_when_unfocused)
        self._tick_ms = max(15, int(tick_ms))
        self._alpha = max(0.2, min(1.0, float(alpha)))
        self._headless = bool(headless)
        self._start_hidden = bool(start_hidden)
        self._poll_pause_hotkey = bool(poll_pause_hotkey)

        self._on_toggle_autoplay: Callable[[], Any] | None = on_toggle_autoplay
        self._on_toggle_pause: Callable[[], Any] | None = on_toggle_pause

        self._thread: threading.Thread | None = None
        self._running = False
        self._body_visible = True
        self._window_withdrawn = False

        # Tk thread-owned state
        self._root: tk.Tk | None = None
        self._canvas: tk.Canvas | None = None
        self._top_hwnd: int = 0
        self._after_id: str | None = None
        self._dirty = True
        self._pill_hovered = False
        self._f9_was_down = False
        self._f12_was_down = False

        self._current_rect = WindowRect(0, 0, STANDALONE_WIDTH, STANDALONE_HEIGHT)
        self._is_board_overlay = False
        self._force_board_overlay: bool | None = None
        self._render_count = 0
        self._last_exstyle = 0

        # Canvas interactive hit-boxes (Control Pill)
        self._pill_rect_canvas: tuple[float, float, float, float] | None = None
        self._btn_autoplay_rect: tuple[float, float, float, float] | None = None
        self._btn_pause_rect: tuple[float, float, float, float] | None = None
        self._btn_visibility_rect: tuple[float, float, float, float] | None = None

    # -- Public Thread-Safe API ---------------------------------------------

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def body_visible(self) -> bool:
        with self._lock:
            return self._body_visible

    @property
    def top_hwnd(self) -> int:
        with self._lock:
            return self._top_hwnd

    @property
    def last_exstyle(self) -> int:
        with self._lock:
            return self._last_exstyle

    @property
    def render_count(self) -> int:
        with self._lock:
            return self._render_count

    @property
    def state(self) -> OverlayState:
        return self.get_state()

    def get_state(self) -> OverlayState:
        """Return a thread-safe deep copy of the latest `OverlayState`."""
        with self._lock:
            return copy.deepcopy(self._state)

    def set_callbacks(
        self,
        on_toggle_autoplay: Any = _UNSET,
        on_toggle_pause: Any = _UNSET,
    ) -> None:
        """Register or update Control Pill button callbacks in a thread-safe manner."""
        with self._lock:
            if on_toggle_autoplay is not _UNSET:
                self._on_toggle_autoplay = on_toggle_autoplay
            if on_toggle_pause is not _UNSET:
                self._on_toggle_pause = on_toggle_pause

    def update_state(self, new_state: OverlayState) -> None:
        """Push a full `OverlayState` update to the overlay HUD."""
        snapshot = copy.deepcopy(new_state)
        with self._lock:
            self._state = snapshot
            if snapshot.mode in ("COACH", "AUTOPLAY"):
                self._last_active_mode = snapshot.mode
            headless = self._headless
        if not headless:
            self._queue.put(("set_state", copy.deepcopy(snapshot)))

    def append_stream_chunk(self, chunk: str) -> None:
        """Append a live-streamed LLM token chunk to the Coach Card."""
        if not chunk:
            return
        text_piece = str(chunk)
        with self._lock:
            self._state.streaming_text += text_piece
            headless = self._headless
        if not headless:
            self._queue.put(("stream_chunk", text_piece))

    def clear_stream(self) -> None:
        """Clear live-streamed LLM token text."""
        with self._lock:
            self._state.streaming_text = ""
            headless = self._headless
        if not headless:
            self._queue.put(("clear_stream", None))

    def toggle_visibility(self) -> bool:
        """Toggle HUD tactical cards visibility (mirrors pressing `F9`). Returns new `body_visible`."""
        with self._lock:
            self._body_visible = not self._body_visible
            new_val = self._body_visible
            headless = self._headless
        if not headless:
            self._queue.put(("set_body_visible", new_val))
        return new_val

    def start(self) -> None:
        """Launch the dedicated daemon `tkinter` overlay thread."""
        with self._lock:
            if self._running:
                return
            self._stop_event.clear()
            self._ready_event.clear()
            if self._headless:
                self._running = True
                self._ready_event.set()
                return
            self._running = True
            self._thread = threading.Thread(
                target=self._run_tk_loop,
                name="TacticalOverlayHUD",
                daemon=True,
            )
            self._thread.start()

        self._ready_event.wait(timeout=2.0)

    def stop(self, timeout: float = 2.0) -> None:
        """Cleanly shut down the `tkinter` window and join the overlay thread."""
        with self._lock:
            if not self._running and self._thread is None:
                return
            self._stop_event.set()
            thread = self._thread
            if self._headless:
                self._running = False
                self._drain_queue_headless()
                return

        self._queue.put(("stop", None))
        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=max(0.1, timeout))
        with self._lock:
            self._running = False
            self._thread = None

    def _drain_queue_headless(self) -> None:
        while True:
            try:
                _cmd, _payload = self._queue.get_nowait()
            except queue.Empty:
                break

    # -- Dedicated Tk Thread Loop -------------------------------------------

    def _run_tk_loop(self) -> None:
        import tkinter as tk

        tk_state = self.get_state()
        try:
            root = tk.Tk()
            self._root = root
            root.title("AI-Hearthstone Tactical Overlay")
            if self._start_hidden:
                root.withdraw()
                self._window_withdrawn = True

            root.overrideredirect(True)
            root.configure(bg=CHROMA_BG)
            root.attributes("-topmost", True)
            if _IS_WIN32:
                root.attributes("-transparentcolor", CHROMA_BG)
            root.attributes("-alpha", self._alpha)

            screen_w, _screen_h = get_primary_screen_size()
            init_x = max(0, screen_w - STANDALONE_WIDTH - STANDALONE_MARGIN_RIGHT)
            init_y = STANDALONE_MARGIN_TOP
            self._current_rect = WindowRect(init_x, init_y, STANDALONE_WIDTH, STANDALONE_HEIGHT)
            root.geometry(f"{STANDALONE_WIDTH}x{STANDALONE_HEIGHT}+{init_x}+{init_y}")

            canvas = tk.Canvas(
                root,
                width=STANDALONE_WIDTH,
                height=STANDALONE_HEIGHT,
                bg=CHROMA_BG,
                highlightthickness=0,
                bd=0,
            )
            canvas.pack(fill="both", expand=True)
            canvas.bind("<Button-1>", self._on_canvas_click)
            self._canvas = canvas

            root.update_idletasks()
            top_hwnd = resolve_top_level_hwnd(root.winfo_id())
            exstyle = apply_overlay_exstyle(top_hwnd, click_through=True)
            with self._lock:
                self._top_hwnd = top_hwnd
                self._last_exstyle = exstyle

            self._f9_was_down = is_key_down(VK_F9)
            self._f12_was_down = is_key_down(VK_F12)
            self._dirty = True
            self._sync_viewport_and_render(tk_state)
        except Exception:
            with self._lock:
                self._running = False
            self._ready_event.set()
            self._cleanup_tk()
            return

        if not self._stop_event.is_set():
            def _on_mainloop_ready() -> None:
                self._ready_event.set()
                if self._root is not None and not self._stop_event.is_set():
                    self._after_id = self._root.after(self._tick_ms, self._tick)

            root.after(1, _on_mainloop_ready)
            try:
                root.mainloop()
            except Exception:
                pass
        else:
            self._ready_event.set()
        self._cleanup_tk()
        with self._lock:
            self._running = False

    def _request_tk_quit(self) -> None:
        root = self._root
        if root is None:
            return
        if self._after_id is not None:
            try:
                root.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        try:
            root.quit()
        except Exception:
            pass

    def _cleanup_tk(self) -> None:
        root = self._root
        if root is not None:
            if self._after_id is not None:
                try:
                    root.after_cancel(self._after_id)
                except Exception:
                    pass
                self._after_id = None
            try:
                root.destroy()
            except Exception:
                pass
        self._canvas = None
        self._root = None
        with self._lock:
            self._top_hwnd = 0

    def _tick(self) -> None:
        self._after_id = None
        if self._stop_event.is_set() or self._root is None:
            self._request_tk_quit()
            return

        # 1. Drain all queued updates in one batch
        should_stop = False
        while True:
            try:
                cmd, payload = self._queue.get_nowait()
            except queue.Empty:
                break
            if cmd == "stop":
                should_stop = True
                break
            if cmd == "set_state" and isinstance(payload, OverlayState):
                self._dirty = True
            elif cmd in ("stream_chunk", "clear_stream"):
                self._dirty = True
            elif cmd == "set_body_visible":
                self._dirty = True
            elif cmd == "set_pill_hovered":
                hovered = bool(payload)
                if hovered != self._pill_hovered:
                    self._pill_hovered = hovered
                    exstyle = apply_overlay_exstyle(self._top_hwnd, click_through=not hovered)
                    with self._lock:
                        self._last_exstyle = exstyle
                    self._dirty = True

        if should_stop or self._stop_event.is_set():
            self._request_tk_quit()
            return

        # 2. Poll F9 rising edge to toggle HUD body visibility
        f9_down = is_key_down(VK_F9)
        if f9_down and not self._f9_was_down:
            with self._lock:
                self._body_visible = not self._body_visible
            self._dirty = True
        self._f9_was_down = f9_down

        if self._poll_pause_hotkey:
            f12_down = is_key_down(VK_F12)
            if f12_down and not self._f12_was_down:
                self._invoke_pause_toggle()
            self._f12_was_down = f12_down

        # 3. Track Hearthstone window / standalone fallback & hover state
        try:
            snapshot = self.get_state()
            self._sync_viewport_and_render(snapshot)
        except Exception:
            pass

        if self._root is not None and not self._stop_event.is_set():
            self._after_id = self._root.after(self._tick_ms, self._tick)

    def _sync_viewport_and_render(self, state: OverlayState) -> None:
        root = self._root
        canvas = self._canvas
        if root is None or canvas is None:
            return

        if self._start_hidden:
            if self._force_board_overlay is not None:
                self._is_board_overlay = self._force_board_overlay
            if self._dirty:
                self._render_canvas(canvas, state)
                self._dirty = False
            return

        hs_hwnd = find_hearthstone_hwnd()
        should_withdraw = False
        is_board_mode = False
        target_rect: WindowRect

        if hs_hwnd != 0:
            minimized = is_window_minimized(hs_hwnd)
            fg_hwnd = get_foreground_hwnd()
            hs_focused = fg_hwnd in (hs_hwnd, self._top_hwnd) or fg_hwnd == 0
            client_rect = None if minimized else get_hearthstone_client_rect(hs_hwnd)

            if minimized or client_rect is None:
                if self._auto_hide_when_unfocused:
                    should_withdraw = True
                    target_rect = self._current_rect
                else:
                    sw, _ = get_primary_screen_size()
                    target_rect = WindowRect(
                        max(0, sw - STANDALONE_WIDTH - STANDALONE_MARGIN_RIGHT),
                        STANDALONE_MARGIN_TOP,
                        STANDALONE_WIDTH,
                        STANDALONE_HEIGHT,
                    )
            elif self._auto_hide_when_unfocused and not hs_focused:
                should_withdraw = True
                target_rect = client_rect
            else:
                is_board_mode = True
                target_rect = client_rect
        else:
            sw, _ = get_primary_screen_size()
            target_rect = WindowRect(
                max(0, sw - STANDALONE_WIDTH - STANDALONE_MARGIN_RIGHT),
                STANDALONE_MARGIN_TOP,
                STANDALONE_WIDTH,
                STANDALONE_HEIGHT,
            )

        if should_withdraw:
            if not self._window_withdrawn:
                root.withdraw()
                self._window_withdrawn = True
            return

        if self._window_withdrawn:
            root.deiconify()
            root.attributes("-topmost", True)
            top_hwnd = resolve_top_level_hwnd(root.winfo_id())
            exstyle = apply_overlay_exstyle(top_hwnd, click_through=not self._pill_hovered)
            with self._lock:
                self._top_hwnd = top_hwnd
                self._last_exstyle = exstyle
            self._window_withdrawn = False
            self._dirty = True

        if target_rect != self._current_rect or is_board_mode != self._is_board_overlay:
            self._current_rect = target_rect
            self._is_board_overlay = is_board_mode
            root.geometry(
                f"{target_rect.width}x{target_rect.height}+{target_rect.left}+{target_rect.top}"
            )
            canvas.configure(width=target_rect.width, height=target_rect.height)
            self._dirty = True

        # UpdateHoverable: toggle WS_EX_TRANSPARENT only while cursor is inside Control Pill
        if self._pill_rect_canvas is not None:
            cx, cy = get_cursor_pos()
            local_x = cx - self._current_rect.left
            local_y = cy - self._current_rect.top
            hovered = _point_in_rect(local_x, local_y, self._pill_rect_canvas, pad=4.0)
            if hovered != self._pill_hovered:
                self._pill_hovered = hovered
                exstyle = apply_overlay_exstyle(self._top_hwnd, click_through=not hovered)
                with self._lock:
                    self._last_exstyle = exstyle
                self._dirty = True

        if self._dirty:
            self._render_canvas(canvas, state)
            self._dirty = False

    # -- Control Pill Button Dispatch ---------------------------------------

    def _on_canvas_click(self, event: Any) -> None:
        x = float(getattr(event, "x", -1))
        y = float(getattr(event, "y", -1))
        if _point_in_rect(x, y, self._btn_autoplay_rect, pad=2.0):
            self._invoke_autoplay_toggle()
        elif _point_in_rect(x, y, self._btn_pause_rect, pad=2.0):
            self._invoke_pause_toggle()
        elif _point_in_rect(x, y, self._btn_visibility_rect, pad=2.0):
            self.toggle_visibility()

    def _invoke_autoplay_toggle(self) -> None:
        with self._lock:
            cb = self._on_toggle_autoplay
        if cb is not None:
            try:
                res = cb()
                if isinstance(res, str) and res.strip():
                    with self._lock:
                        self._state.mode = res.strip().upper()
                        if self._state.mode in ("COACH", "AUTOPLAY"):
                            self._last_active_mode = self._state.mode
            except Exception:
                pass
        else:
            with self._lock:
                next_mode = "AUTOPLAY" if self._state.mode != "AUTOPLAY" else "COACH"
                self._state.mode = next_mode
                self._last_active_mode = next_mode
        self._dirty = True

    def _invoke_pause_toggle(self) -> None:
        with self._lock:
            cb = self._on_toggle_pause
        if cb is not None:
            try:
                res = cb()
                if isinstance(res, str) and res.strip():
                    with self._lock:
                        self._state.mode = res.strip().upper()
            except Exception:
                pass
        else:
            with self._lock:
                if self._state.mode == "PAUSED":
                    self._state.mode = self._last_active_mode
                else:
                    self._last_active_mode = (
                        self._state.mode if self._state.mode in ("COACH", "AUTOPLAY") else "COACH"
                    )
                    self._state.mode = "PAUSED"
        self._dirty = True

    # -- Pro-Grade Tactical HUD Rendering -----------------------------------

    def _render_canvas(self, canvas: tk.Canvas, state: OverlayState) -> None:
        canvas.delete("all")
        win_w = max(200, self._current_rect.width)
        win_h = max(120, self._current_rect.height)

        with self._lock:
            body_vis = self._body_visible

        # 1. Always render Top-Right Smart Hover-Interactive Control Pill
        pill_bottom_y = self._draw_control_pill(canvas, state, win_w=win_w, body_visible=body_vis)

        if body_vis:
            if self._is_board_overlay:
                board_box = compute_board_box(win_w, win_h)
                self._draw_board_mode_hud(
                    canvas,
                    state,
                    win_w=win_w,
                    win_h=win_h,
                    board_box=board_box,
                    top_y=pill_bottom_y + 10.0,
                )
            else:
                self._draw_standalone_hud(
                    canvas,
                    state,
                    win_w=win_w,
                    win_h=win_h,
                    top_y=pill_bottom_y + 8.0,
                )
        with self._lock:
            self._render_count += 1

    def _draw_control_pill(
        self,
        canvas: tk.Canvas,
        state: OverlayState,
        *,
        win_w: int,
        body_visible: bool,
    ) -> float:
        pill_h = 34.0
        py1 = 10.0
        py2 = py1 + pill_h
        right_margin = 10.0 if not self._is_board_overlay else 14.0

        mode_upper = state.mode.upper()
        is_autoplay = mode_upper == "AUTOPLAY"
        is_paused = mode_upper == "PAUSED"

        mode_label = "真人代打:开" if is_autoplay else "教练/真人代打"
        pause_label = "继续(F12)" if is_paused else "暂停(F12)"
        vis_label = "显隐(F9)" if body_visible else "展开(F9)"

        compact = not self._is_board_overlay
        brand_label = "◆ AI炉石" if compact else "◆ AI-Hearthstone"

        font_spec = (FONT_FAMILY, 9, "bold")
        pad_x = 9.0
        gap = 6.0

        # Measure segments right-to-left so pill docks flush to top-right
        segments = [
            ("brand", brand_label, COLOR_GOLD_BRIGHT, None),
            (
                "autoplay",
                mode_label,
                "#081C15" if is_autoplay else COLOR_TEXT_PRIMARY,
                COLOR_AUTOPLAY_ACTIVE if is_autoplay else "#222B3E",
            ),
            (
                "pause",
                pause_label,
                "#1F1300" if is_paused else COLOR_TEXT_PRIMARY,
                COLOR_PAUSED_ACTIVE if is_paused else "#222B3E",
            ),
            ("vis", vis_label, COLOR_GOLD_BRIGHT if not body_visible else COLOR_TEXT_SECONDARY, "#222B3E"),
        ]

        # Measure widths using temporary offscreen text items
        seg_widths: list[float] = []
        for _key, txt, _fg, _bg in segments:
            tid = canvas.create_text(-1000, -1000, text=txt, font=font_spec, anchor="nw")
            bb = canvas.bbox(tid) or (0, 0, len(txt) * 9, 16)
            canvas.delete(tid)
            seg_widths.append(float(bb[2] - bb[0]) + pad_x * 2)

        total_w = sum(seg_widths) + gap * (len(segments) - 1) + 16.0
        px2 = float(win_w) - right_margin
        px1 = max(8.0, px2 - total_w)

        pill_bg = COLOR_PILL_HOVER_BG if self._pill_hovered else COLOR_PILL_BG
        canvas.create_polygon(
            _rounded_rect_points(px1, py1, px2, py2, radius=16.0),
            fill=pill_bg,
            outline=COLOR_GOLD,
            width=2 if self._pill_hovered else 1.5,
            tags=("control_pill",),
        )
        self._pill_rect_canvas = (px1, py1, px2, py2)

        cursor_x = px1 + 8.0
        self._btn_autoplay_rect = None
        self._btn_pause_rect = None
        self._btn_visibility_rect = None

        for (key, txt, fg, btn_bg), sw in zip(segments, seg_widths, strict=True):
            bx1 = cursor_x
            bx2 = cursor_x + sw
            by1 = py1 + 5.0
            by2 = py2 - 5.0
            if btn_bg is not None:
                canvas.create_polygon(
                    _rounded_rect_points(bx1, by1, bx2, by2, radius=10.0),
                    fill=btn_bg,
                    outline=COLOR_GOLD if (key == "autoplay" and is_autoplay) else COLOR_BORDER_SUBTLE,
                    width=1,
                    tags=("control_pill", f"btn_{key}"),
                )
            canvas.create_text(
                (bx1 + bx2) * 0.5,
                (py1 + py2) * 0.5,
                text=txt,
                fill=fg,
                font=font_spec,
                anchor="center",
                tags=("control_pill", f"btn_{key}"),
            )
            if key == "autoplay":
                self._btn_autoplay_rect = (bx1, py1, bx2, py2)
            elif key == "pause":
                self._btn_pause_rect = (bx1, py1, bx2, py2)
            elif key == "vis":
                self._btn_visibility_rect = (bx1, py1, bx2, py2)
            cursor_x = bx2 + gap

        return py2

    def _draw_board_mode_hud(
        self,
        canvas: tk.Canvas,
        state: OverlayState,
        *,
        win_w: int,
        win_h: int,
        board_box: BoardBox,
        top_y: float,
    ) -> None:
        # 1. On-Board Visual Tactical Arrows + Subtle Opponent Hand Slot Mini-Pills
        if state.opp_hand_badges and len(state.opp_hand_badges) <= 10:
            self._draw_board_opp_hand_pills(canvas, state.opp_hand_badges, board_box)

        if state.visual_arrows:
            self._draw_visual_arrows(canvas, state.visual_arrows, board_box)

        # 2. Compute non-intrusive Left & Right pillarbox / side-margin widths
        # Playable board center is strictly inside bx in [0.19, 0.81]
        safe_left_limit = board_box.x + board_box.width * 0.185
        left_w = max(235.0, min(330.0, safe_left_limit - 18.0))
        left_x = 12.0

        safe_right_start = board_box.x + board_box.width * 0.815
        right_w = max(245.0, min(345.0, float(win_w) - safe_right_start - 18.0))
        right_x = float(win_w) - right_w - 12.0

        # Right Dock: (1) Lethal / Danger Alert Banner + (2) AI Grandmaster Coach Card
        ry = top_y
        alert_bottom = self._draw_alert_banner(
            canvas,
            state,
            x=right_x,
            y=ry,
            width=right_w,
            max_bottom=float(win_h) - 16.0,
        )
        if alert_bottom > ry:
            ry = alert_bottom + 8.0

        self._draw_coach_card(
            canvas,
            state,
            x=right_x,
            y=ry,
            width=right_w,
            max_bottom=float(win_h) - 16.0,
        )

        # Left Dock: (3) Opponent Hand & Secret Intelligence Card + (4) Remaining Deck Key Outs
        ly = top_y
        intel_bottom = self._draw_opponent_intel_card(
            canvas,
            state,
            x=left_x,
            y=ly,
            width=left_w,
            max_bottom=float(win_h) * 0.62,
        )
        if intel_bottom > ly:
            ly = intel_bottom + 8.0

        self._draw_remaining_outs_card(
            canvas,
            state,
            x=left_x,
            y=ly,
            width=left_w,
            max_bottom=float(win_h) - 16.0,
        )

    def _draw_standalone_hud(
        self,
        canvas: tk.Canvas,
        state: OverlayState,
        *,
        win_w: int,
        win_h: int,
        top_y: float,
    ) -> None:
        card_x = 10.0
        card_w = float(win_w) - 20.0
        cy = top_y
        max_y = float(win_h) - 10.0

        alert_bottom = self._draw_alert_banner(canvas, state, x=card_x, y=cy, width=card_w, max_bottom=max_y)
        if alert_bottom > cy:
            cy = alert_bottom + 7.0

        coach_bottom = self._draw_coach_card(
            canvas,
            state,
            x=card_x,
            y=cy,
            width=card_w,
            max_bottom=min(max_y, cy + 320.0),
        )
        if coach_bottom > cy:
            cy = coach_bottom + 7.0

        if cy < max_y - 90.0:
            intel_bottom = self._draw_opponent_intel_card(
                canvas,
                state,
                x=card_x,
                y=cy,
                width=card_w,
                max_bottom=min(max_y, cy + 195.0),
            )
            if intel_bottom > cy:
                cy = intel_bottom + 7.0

        if cy < max_y - 60.0:
            self._draw_remaining_outs_card(
                canvas,
                state,
                x=card_x,
                y=cy,
                width=card_w,
                max_bottom=max_y,
            )

    # -- Individual Tactical Cards ------------------------------------------

    def _draw_alert_banner(
        self,
        canvas: tk.Canvas,
        state: OverlayState,
        *,
        x: float,
        y: float,
        width: float,
        max_bottom: float,
    ) -> float:
        danger = state.danger_level.upper()
        is_dead = danger in ("DEAD_ON_BOARD", "CRITICAL")
        is_warn = danger in ("HIGH", "WARNING", "LETHAL_IF_TAUNT_SILENCED", "WITHIN_META_BURST")

        if not state.has_lethal and not is_dead and not is_warn:
            return y

        if state.has_lethal:
            bg = COLOR_LETHAL_BG
            border = COLOR_LETHAL_BORDER
            title_fg = COLOR_LETHAL_TEXT
            headline = "⚡ 发现确定性斩杀！"
            detail = state.lethal_summary or "请按推荐步骤完成本回合斩杀"
        elif is_dead:
            bg = COLOR_DANGER_BG
            border = COLOR_DANGER_BORDER
            title_fg = COLOR_DANGER_TEXT
            headline = "⚠ 场面叫杀预警！"
            detail = state.danger_summary or "敌方场攻已构成致命威胁，优先解场/叠甲/嘲讽！"
        else:
            bg = COLOR_WARN_BG
            border = COLOR_WARN_BORDER
            title_fg = COLOR_GOLD_BRIGHT
            headline = "◈ 高危血线预警"
            detail = state.danger_summary or "注意防范敌方直伤与爆发斩杀线"

        if y + 48.0 > max_bottom:
            return y

        bg_id = canvas.create_polygon(
            _rounded_rect_points(x, y, x + width, y + 60.0, radius=10.0),
            fill=bg,
            outline=border,
            width=2.0,
        )
        inner_w = max(80.0, width - 22.0)
        cur_y = y + 9.0
        t_id = canvas.create_text(
            x + 11.0,
            cur_y,
            text=_tk_safe_text(headline),
            fill=title_fg,
            font=(FONT_FAMILY, 10, "bold"),
            anchor="nw",
            width=inner_w,
        )
        bb = canvas.bbox(t_id)
        cur_y = float(bb[3] if bb else cur_y + 18.0) + 3.0

        if detail and cur_y + 16.0 <= max_bottom - 6.0:
            d_id = canvas.create_text(
                x + 11.0,
                cur_y,
                text=_tk_safe_text(detail),
                fill=COLOR_TEXT_PRIMARY,
                font=(FONT_FAMILY, 9),
                anchor="nw",
                width=inner_w,
            )
            bb2 = canvas.bbox(d_id)
            cur_y = float(bb2[3] if bb2 else cur_y + 16.0)

        card_bottom = min(max_bottom, cur_y + 9.0)
        canvas.coords(bg_id, *_rounded_rect_points(x, y, x + width, card_bottom, radius=10.0))
        return card_bottom

    def _draw_coach_card(
        self,
        canvas: tk.Canvas,
        state: OverlayState,
        *,
        x: float,
        y: float,
        width: float,
        max_bottom: float,
    ) -> float:
        if y + 70.0 > max_bottom:
            return y

        bg_id = canvas.create_polygon(
            _rounded_rect_points(x, y, x + width, y + 120.0, radius=11.0),
            fill=COLOR_CARD_BG,
            outline=COLOR_GOLD,
            width=1.5,
        )
        # Header bar
        hdr_h = 30.0
        canvas.create_polygon(
            _rounded_rect_points(x + 1.5, y + 1.5, x + width - 1.5, y + hdr_h, radius=9.5),
            fill=COLOR_CARD_HEADER_BG,
            outline="",
        )
        canvas.create_text(
            x + 11.0,
            y + hdr_h * 0.5,
            text="♟ AI 大师战术教练",
            fill=COLOR_GOLD_BRIGHT,
            font=(FONT_FAMILY, 10, "bold"),
            anchor="w",
        )
        right_tag = _tk_safe_text(state.win_loss_record or state.status_text)
        if right_tag:
            canvas.create_text(
                x + width - 10.0,
                y + hdr_h * 0.5,
                text=right_tag[:20],
                fill=COLOR_TEXT_SECONDARY,
                font=(FONT_FAMILY, 8),
                anchor="e",
            )

        inner_x = x + 11.0
        inner_w = max(80.0, width - 22.0)
        cur_y = y + hdr_h + 7.0

        # Status + Turn line
        status_parts = [state.status_text]
        if state.archetype_banner:
            status_parts.append(state.archetype_banner)
        sub_line = _tk_safe_text(" · ".join(p for p in status_parts if p))
        if sub_line and cur_y + 16.0 < max_bottom - 8.0:
            sid = canvas.create_text(
                inner_x,
                cur_y,
                text=sub_line,
                fill=COLOR_TEXT_SECONDARY,
                font=(FONT_FAMILY, 8, "bold"),
                anchor="nw",
                width=inner_w,
            )
            bb = canvas.bbox(sid)
            cur_y = float(bb[3] if bb else cur_y + 15.0) + 4.0

        # Opponent Archetype Read
        if state.opp_archetype and cur_y + 16.0 < max_bottom - 8.0:
            oid = canvas.create_text(
                inner_x,
                cur_y,
                text=_tk_safe_text(f"敌方形态: {state.opp_archetype}"),
                fill="#7BDFF2",
                font=(FONT_FAMILY, 9, "bold"),
                anchor="nw",
                width=inner_w,
            )
            bb = canvas.bbox(oid)
            cur_y = float(bb[3] if bb else cur_y + 16.0) + 4.0

        # Opening Match Plan
        if state.match_plan and cur_y + 20.0 < max_bottom - 8.0:
            plan_compact = _tk_safe_text(" ".join(ln.strip() for ln in state.match_plan.splitlines() if ln.strip()))
            if len(plan_compact) > 110:
                plan_compact = plan_compact[:108] + "…"
            pid = canvas.create_text(
                inner_x,
                cur_y,
                text=f"【本局方略】{plan_compact}",
                fill="#E9C46A",
                font=(FONT_FAMILY, 8),
                anchor="nw",
                width=inner_w,
            )
            bb = canvas.bbox(pid)
            cur_y = float(bb[3] if bb else cur_y + 16.0) + 5.0

        # Divider
        if cur_y + 12.0 < max_bottom - 8.0:
            canvas.create_line(
                inner_x,
                cur_y,
                x + width - 11.0,
                cur_y,
                fill=COLOR_BORDER_SUBTLE,
                width=1,
            )
            cur_y += 6.0

        # Step-by-step Recommended Actions
        if state.recommended_steps:
            for idx, step in enumerate(state.recommended_steps[:7], 1):
                if cur_y + 18.0 > max_bottom - 10.0:
                    break
                clean_step = _tk_safe_text(step.strip())
                if not _STEP_PREFIX_RE.match(clean_step) and not clean_step.startswith("⚡"):
                    clean_step = f"{circled_number(idx)} {clean_step}"
                stid = canvas.create_text(
                    inner_x,
                    cur_y,
                    text=clean_step,
                    fill=COLOR_LETHAL_TEXT if state.has_lethal else COLOR_TEXT_PRIMARY,
                    font=(FONT_FAMILY, 9, "bold" if idx == 1 else "normal"),
                    anchor="nw",
                    width=inner_w,
                )
                bb = canvas.bbox(stid)
                cur_y = float(bb[3] if bb else cur_y + 17.0) + 3.0

        # Live Streaming LLM Tokens
        if state.streaming_text.strip() and cur_y + 20.0 < max_bottom - 8.0:
            stream_tail = _tk_safe_text(state.streaming_text.strip())
            if len(stream_tail) > 220:
                stream_tail = "…" + stream_tail[-218:]
            lid = canvas.create_text(
                inner_x,
                cur_y,
                text=f"✦ 实时推演: {stream_tail}▌",
                fill="#90E0EF",
                font=(FONT_FAMILY, 8),
                anchor="nw",
                width=inner_w,
            )
            bb = canvas.bbox(lid)
            cur_y = float(bb[3] if bb else cur_y + 18.0) + 4.0
        elif not state.recommended_steps and cur_y + 18.0 < max_bottom - 8.0:
            wid = canvas.create_text(
                inner_x,
                cur_y,
                text="等待回合触发或 AI 战术建议...",
                fill=COLOR_TEXT_MUTED,
                font=(FONT_FAMILY, 9),
                anchor="nw",
                width=inner_w,
            )
            bb = canvas.bbox(wid)
            cur_y = float(bb[3] if bb else cur_y + 17.0) + 4.0

        card_bottom = min(max_bottom, cur_y + 8.0)
        canvas.coords(bg_id, *_rounded_rect_points(x, y, x + width, card_bottom, radius=11.0))
        return card_bottom

    def _draw_opponent_intel_card(
        self,
        canvas: tk.Canvas,
        state: OverlayState,
        *,
        x: float,
        y: float,
        width: float,
        max_bottom: float,
    ) -> float:
        if not state.opp_hand_badges and not state.secret_summary and not state.opp_archetype:
            return y
        if y + 60.0 > max_bottom:
            return y

        bg_id = canvas.create_polygon(
            _rounded_rect_points(x, y, x + width, y + 90.0, radius=10.0),
            fill=COLOR_CARD_BG,
            outline=COLOR_BORDER_SUBTLE,
            width=1.5,
        )
        hdr_h = 27.0
        canvas.create_polygon(
            _rounded_rect_points(x + 1.5, y + 1.5, x + width - 1.5, y + hdr_h, radius=8.5),
            fill=COLOR_CARD_HEADER_BG,
            outline="",
        )
        canvas.create_text(
            x + 10.0,
            y + hdr_h * 0.5,
            text="◈ 敌方手牌追踪 & 奥秘研判",
            fill=COLOR_GOLD_BRIGHT,
            font=(FONT_FAMILY, 9, "bold"),
            anchor="w",
        )

        inner_x = x + 10.0
        inner_w = max(80.0, width - 20.0)
        cur_y = y + hdr_h + 6.0

        if state.opp_hand_badges:
            for badge in state.opp_hand_badges[:10]:
                if cur_y + 16.0 > max_bottom - 8.0:
                    break
                slot = badge.get("slot", "?")
                lbl = _tk_safe_text(str(badge.get("label", "")).strip())
                dtl = _tk_safe_text(str(badge.get("detail", "")).strip())
                row_txt = f"#{slot} {lbl}" + (f" · {dtl}" if dtl else "")
                bid = canvas.create_text(
                    inner_x,
                    cur_y,
                    text=row_txt,
                    fill=COLOR_TEXT_PRIMARY,
                    font=(FONT_FAMILY, 8),
                    anchor="nw",
                    width=inner_w,
                )
                bb = canvas.bbox(bid)
                cur_y = float(bb[3] if bb else cur_y + 15.0) + 2.0

        if state.secret_summary:
            if state.opp_hand_badges and cur_y + 10.0 < max_bottom - 8.0:
                canvas.create_line(
                    inner_x,
                    cur_y + 2.0,
                    x + width - 10.0,
                    cur_y + 2.0,
                    fill=COLOR_BORDER_SUBTLE,
                    width=1,
                )
                cur_y += 6.0
            for sec_line in state.secret_summary[:4]:
                if cur_y + 16.0 > max_bottom - 8.0:
                    break
                sid = canvas.create_text(
                    inner_x,
                    cur_y,
                    text=_tk_safe_text(f"❖ {sec_line}"),
                    fill="#FFCAD4",
                    font=(FONT_FAMILY, 8, "bold"),
                    anchor="nw",
                    width=inner_w,
                )
                bb = canvas.bbox(sid)
                cur_y = float(bb[3] if bb else cur_y + 15.0) + 2.0

        card_bottom = min(max_bottom, cur_y + 7.0)
        canvas.coords(bg_id, *_rounded_rect_points(x, y, x + width, card_bottom, radius=10.0))
        return card_bottom

    def _draw_remaining_outs_card(
        self,
        canvas: tk.Canvas,
        state: OverlayState,
        *,
        x: float,
        y: float,
        width: float,
        max_bottom: float,
    ) -> float:
        if not state.remaining_outs or y + 56.0 > max_bottom:
            return y

        bg_id = canvas.create_polygon(
            _rounded_rect_points(x, y, x + width, y + 80.0, radius=10.0),
            fill=COLOR_CARD_BG,
            outline=COLOR_BORDER_SUBTLE,
            width=1.5,
        )
        hdr_h = 26.0
        canvas.create_polygon(
            _rounded_rect_points(x + 1.5, y + 1.5, x + width - 1.5, y + hdr_h, radius=8.5),
            fill=COLOR_CARD_HEADER_BG,
            outline="",
        )
        canvas.create_text(
            x + 10.0,
            y + hdr_h * 0.5,
            text="❖ 牌库关键牌 & 抽牌率",
            fill=COLOR_GOLD_BRIGHT,
            font=(FONT_FAMILY, 9, "bold"),
            anchor="w",
        )

        inner_x = x + 10.0
        inner_w = max(80.0, width - 20.0)
        cur_y = y + hdr_h + 6.0

        for out_item in state.remaining_outs[:8]:
            if cur_y + 15.0 > max_bottom - 8.0:
                break
            oid = canvas.create_text(
                inner_x,
                cur_y,
                text=_tk_safe_text(f"• {out_item}"),
                fill=COLOR_TEXT_SECONDARY,
                font=(FONT_FAMILY, 8),
                anchor="nw",
                width=inner_w,
            )
            bb = canvas.bbox(oid)
            cur_y = float(bb[3] if bb else cur_y + 14.0) + 2.0

        card_bottom = min(max_bottom, cur_y + 7.0)
        canvas.coords(bg_id, *_rounded_rect_points(x, y, x + width, card_bottom, radius=10.0))
        return card_bottom

    # -- On-Board Curved Bezier Arrows & Opponent Slot Mini-Pills -----------

    def _draw_board_opp_hand_pills(
        self,
        canvas: tk.Canvas,
        badges: list[dict[str, Any]],
        board_box: BoardBox,
    ) -> None:
        count = len(badges)
        for idx, badge in enumerate(badges, 1):
            slot = int(badge.get("slot", idx) or idx)
            lbl = str(badge.get("label", "")).strip()
            if not lbl:
                continue
            short = _tk_safe_text(lbl)[:9]
            bx, by = opp_hand_slot_coords(min(slot, count), count)
            cx, cy = board_to_canvas(bx, by, board_box)
            tid = canvas.create_text(
                cx,
                cy,
                text=f"#{slot} {short}",
                fill=COLOR_GOLD_BRIGHT,
                font=(FONT_FAMILY, 7, "bold"),
                anchor="center",
            )
            bb = canvas.bbox(tid)
            if bb:
                bg_id = canvas.create_polygon(
                    _rounded_rect_points(bb[0] - 4, bb[1] - 2, bb[2] + 4, bb[3] + 2, radius=5.0),
                    fill=COLOR_PILL_BG,
                    outline=COLOR_BORDER_SUBTLE,
                    width=1,
                )
                canvas.tag_lower(bg_id, tid)

    def _draw_visual_arrows(
        self,
        canvas: tk.Canvas,
        arrows: list[VisualArrow],
        board_box: BoardBox,
    ) -> None:
        import tkinter as tk

        for idx, arr in enumerate(arrows, 1):
            x0, y0 = board_to_canvas(arr.src_bx, arr.src_by, board_box)
            x1, y1 = board_to_canvas(arr.dst_bx, arr.dst_by, board_box)
            order = arr.order if arr.order > 0 else idx
            ctrl_x, ctrl_y = compute_bezier_control_point(x0, y0, x1, y1, order=order)
            pts = sample_quadratic_bezier(x0, y0, ctrl_x, ctrl_y, x1, y1, steps=22)

            # Outer dark shadow + bright tactical core arrow
            canvas.create_line(
                *pts,
                fill=COLOR_ARROW_SHADOW,
                width=7,
                arrow=tk.LAST,
                arrowshape=(16, 20, 8),
                capstyle=tk.ROUND,
                joinstyle=tk.ROUND,
                tags=("tactical_arrow",),
            )
            canvas.create_line(
                *pts,
                fill=arr.color or COLOR_ARROW_PLAY,
                width=3.5,
                arrow=tk.LAST,
                arrowshape=(14, 18, 6),
                capstyle=tk.ROUND,
                joinstyle=tk.ROUND,
                tags=("tactical_arrow",),
            )

            # Source anchor ring
            canvas.create_oval(
                x0 - 6,
                y0 - 6,
                x0 + 6,
                y0 + 6,
                fill=COLOR_PILL_BG,
                outline=arr.color or COLOR_ARROW_PLAY,
                width=2,
                tags=("tactical_arrow",),
            )

            # Numbered circular badge at t = 0.36 along the Bezier curve
            t_badge = 0.36
            inv = 1.0 - t_badge
            bx = inv * inv * x0 + 2.0 * inv * t_badge * ctrl_x + t_badge * t_badge * x1
            by = inv * inv * y0 + 2.0 * inv * t_badge * ctrl_y + t_badge * t_badge * y1

            r = 13.0
            canvas.create_oval(
                bx - r,
                by - r,
                bx + r,
                by + r,
                fill=COLOR_PILL_BG,
                outline=arr.color or COLOR_GOLD,
                width=2,
                tags=("tactical_arrow",),
            )
            canvas.create_text(
                bx,
                by,
                text=circled_number(order),
                fill=arr.color or COLOR_GOLD_BRIGHT,
                font=(FONT_FAMILY, 10, "bold"),
                anchor="center",
                tags=("tactical_arrow",),
            )

            if arr.label:
                lbl_id = canvas.create_text(
                    bx,
                    by + r + 9.0,
                    text=_tk_safe_text(arr.label)[:14],
                    fill=COLOR_TEXT_PRIMARY,
                    font=(FONT_FAMILY, 8, "bold"),
                    anchor="center",
                    tags=("tactical_arrow",),
                )
                bb = canvas.bbox(lbl_id)
                if bb:
                    tag_bg = canvas.create_polygon(
                        _rounded_rect_points(bb[0] - 5, bb[1] - 2, bb[2] + 5, bb[3] + 2, radius=5.0),
                        fill=COLOR_PILL_BG,
                        outline=arr.color or COLOR_BORDER_SUBTLE,
                        width=1,
                        tags=("tactical_arrow",),
                    )
                    canvas.tag_lower(tag_bg, lbl_id)
