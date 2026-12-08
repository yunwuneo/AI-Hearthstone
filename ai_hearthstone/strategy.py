"""Structured Action Planning, Server-Truth Action Grounding, and Autonomous Grandmaster Heuristic Player."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import re
from typing import Any

from .solver import (
    TacticalReport,
    analyze_tactics,
    is_active_taunt,
    is_bulwark_weapon,
    resolve_entity_id,
    safe_int,
)

VALID_ACTION_KINDS: frozenset[str] = frozenset(
    {
        "MULLIGAN",
        "CHOOSE_ENTITY",
        "PLAY_CARD",
        "FORGE",
        "TRADE",
        "HERO_POWER",
        "USE_LOCATION",
        "TITAN_ABILITY",
        "LAUNCH_STARSHIP",
        "ATTACK",
        "END_TURN",
    }
)

_KIND_ALIASES: dict[str, str] = {
    "PLAY": "PLAY_CARD",
    "CAST": "PLAY_CARD",
    "SUMMON": "PLAY_CARD",
    "EQUIP": "PLAY_CARD",
    "CHOOSE": "CHOOSE_ENTITY",
    "DISCOVER": "CHOOSE_ENTITY",
    "DREDGE": "CHOOSE_ENTITY",
    "LOCATION": "USE_LOCATION",
    "ACTIVATE_LOCATION": "USE_LOCATION",
    "TITAN": "TITAN_ABILITY",
    "STARSHIP": "LAUNCH_STARSHIP",
    "TRADEABLE": "TRADE",
    "TRADE_CARD": "TRADE",
    "FORGE_CARD": "FORGE",
    "SWING": "ATTACK",
    "PASS": "END_TURN",
}

_AGGRO_CLASSES: frozenset[str] = frozenset(
    {"Hunter", "Demonhunter", "Demon Hunter", "Rogue", "Paladin", "Shaman", "Warlock"}
)

_COIN_CIDS: frozenset[str] = frozenset(
    {"GAME_005", "ETC_COIN2", "COIN", "REV_COIN1", "REV_COIN2", "TTN_COIN1", "TTN_COIN2"}
)

_STEALTH_NOT_TOURIST_RE = re.compile(r"潜行(?!者)")
_END_OF_TURN_CLAUSE_RE = re.compile(r"在你的回合结束时[^。]*[。]?")
_REOBSERVE_ZH_KEYWORDS: tuple[str, ...] = (
    "发现",
    "抽",
    "探底",
    "检索",
    "随机",
    "变形",
    "进化",
    "抉择",
    "泰坦",
    "牛头人",
    "偷取",
    "置入你的手牌",
    "获取一张",
    "移回你的手牌",
    "发射你的星舰",
)
_REOBSERVE_EN_KEYWORDS: tuple[str, ...] = (
    "discover",
    "draw",
    "dredge",
    "random",
    "transform",
    "choose one",
    "add a",
    "return a friendly",
)


# ---------------------------------------------------------------------------
# Core Planning Data Structures
# ---------------------------------------------------------------------------


@dataclass
class PlannedAction:
    """Grounded, server-legal atomic Hearthstone action."""

    kind: str
    entity_id: int | None = None
    option_index: int | None = None
    sub_option: int = -1
    target_id: int = 0
    position: int = 0
    keep_entity_ids: list[int] | None = None
    choice_index: int | None = None
    card_name: str = ""
    target_name: str = ""
    reason: str = ""
    requires_reobserve: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def describe_zh(self) -> str:
        """Render a crisp, human-readable Chinese action step."""
        k = self.kind
        reason_sfx = f" — {self.reason}" if self.reason else ""
        reobs_sfx = " [需重观测]" if self.requires_reobserve else ""

        if k == "MULLIGAN":
            ids_str = ", ".join(str(x) for x in (self.keep_entity_ids or [])) or "全部替换"
            return f"起手留牌（保留实体ID: [{ids_str}]）{reason_sfx}"
        if k == "CHOOSE_ENTITY":
            idx_str = f"#{self.choice_index + 1} " if self.choice_index is not None else ""
            return f"选择项：{idx_str}「{self.card_name or self.entity_id}」{reobs_sfx}{reason_sfx}"
        if k == "PLAY_CARD":
            tgt = f" -> 目标「{self.target_name}」" if (self.target_id or self.target_name) else ""
            pos = f"（站位第{self.position}格）" if self.position > 0 else ""
            sub = f" [抉择子项 {self.sub_option}]" if self.sub_option >= 0 else ""
            return f"打出「{self.card_name}」{sub}{pos}{tgt}{reobs_sfx}{reason_sfx}"
        if k == "FORGE":
            return f"锻造「{self.card_name}」{reobs_sfx}{reason_sfx}"
        if k == "TRADE":
            return f"交易「{self.card_name}」洗入牌库并抽牌{reobs_sfx}{reason_sfx}"
        if k == "HERO_POWER":
            tgt = f" -> 目标「{self.target_name}」" if (self.target_id or self.target_name) else ""
            return f"使用英雄技能「{self.card_name or '英雄技能'}」{tgt}{reobs_sfx}{reason_sfx}"
        if k == "USE_LOCATION":
            tgt = f" -> 目标「{self.target_name}」" if (self.target_id or self.target_name) else ""
            return f"激活地标「{self.card_name}」{tgt}{reobs_sfx}{reason_sfx}"
        if k == "TITAN_ABILITY":
            sub = f"（技能#{self.sub_option + 1}）" if self.sub_option >= 0 else ""
            tgt = f" -> 目标「{self.target_name}」" if (self.target_id or self.target_name) else ""
            return f"发动泰坦「{self.card_name}」{sub}{tgt}{reobs_sfx}{reason_sfx}"
        if k == "LAUNCH_STARSHIP":
            return f"发射星舰「{self.card_name or '星舰'}」{reobs_sfx}{reason_sfx}"
        if k == "ATTACK":
            return f"战斗攻击：「{self.card_name}」 -> 「{self.target_name or '敌方目标'}」{reobs_sfx}{reason_sfx}"
        if k == "END_TURN":
            return f"结束回合{reason_sfx}"
        return f"{k}: {self.card_name}{reason_sfx}"


@dataclass
class TurnDecisionPlan:
    """Complete structured decision plan for Mulligan, Modal Choice, or Main Turn."""

    match_plan_update: str = ""
    opponent_read: str = ""
    coach_summary: str = ""
    actions: list[PlannedAction] = field(default_factory=list)
    source: str = "heuristic"  # "lethal_solver" | "llm_verified" | "heuristic"

    def to_dict(self) -> dict[str, Any]:
        return {
            "match_plan_update": self.match_plan_update,
            "opponent_read": self.opponent_read,
            "coach_summary": self.coach_summary,
            "actions": [a.to_dict() for a in self.actions],
            "source": self.source,
        }

    def format_advice_zh(self) -> str:
        lines: list[str] = []
        if self.opponent_read:
            lines.append(f"【对手读牌】{self.opponent_read}")
        if self.match_plan_update:
            lines.append(f"【本局方略】{self.match_plan_update}")
        if self.coach_summary:
            lines.append(f"【决策总览 ({self.source})】{self.coach_summary}")
        if self.actions:
            lines.append("【执行步骤】")
            for idx, act in enumerate(self.actions, 1):
                lines.append(f"  {idx}. {act.describe_zh()}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Smart Board Positioning & Closed-Loop Re-Observation Detection
# ---------------------------------------------------------------------------


def choose_smart_board_position(card: dict[str, Any], my_board: list[dict[str, Any]]) -> int:
    """
    Compute optimal 1-based board insertion slot (`1..len(my_board)+1`):
      1. Adjacent buffers ('相邻的随从' / 'adjacent minions') go strictly between best minion attackers.
      2. Locations, Dormant, Stealth, or Divine Shield bodies go in center `(M // 2) + 1`
         to break Cleave / Betrayal adjacency between high-value minions.
      3. Deathrattle / Reborn / token spawners go on the rightmost edge (`M + 1`).
      4. Otherwise place high-attack threats on outer left (`1`) and tokens on outer right (`M + 1`).
    """
    m_len = len(my_board)
    if m_len == 0:
        return 1

    ctype = str(card.get("type") or card.get("kind") or "").lower()
    tags = set(card.get("tags") or [])
    text = str(card.get("text") or "")
    low_text = text.lower()

    # 1. Adjacent-buff minions (Dire Wolf Alpha, Defender of Argus, Flametongue Totem, etc.)
    is_adj_buffer = (
        "相邻的随从" in text
        or "相邻随从" in text
        or "两侧的随从" in text
        or "adjacent minions" in low_text
    )
    if is_adj_buffer:
        if m_len == 1:
            return 2

        def _neighbor_value(b: dict[str, Any]) -> int:
            b_tags = set(b.get("tags") or [])
            if b.get("kind") == "location" or "Location" in b_tags or "Dormant" in b_tags:
                return -50
            atk = safe_int(b.get("atk"), 0)
            hp = safe_int(b.get("hp"), 1)
            ready_bonus = 25 if ("Exhausted" not in b_tags and "Frozen" not in b_tags) else 0
            wf_mult = 2 if ("Windfury" in b_tags or "Mega-Windfury" in b_tags) else 1
            return 50 + ready_bonus + (atk * 3 * wf_mult) + hp

        best_slot = (m_len // 2) + 1
        best_score = -9999
        for slot in range(2, m_len + 1):
            sc = _neighbor_value(my_board[slot - 2]) + _neighbor_value(my_board[slot - 1])
            if sc > best_score:
                best_score = sc
                best_slot = slot
        return best_slot

    # 2. Anti-Cleave / Anti-Betrayal Center Breakers: Location, Dormant, Stealth, Divine Shield
    is_location = ctype == "location" or "Location" in tags
    is_dormant = "Dormant" in tags or "休眠" in text or "dormant" in low_text
    is_stealth = "Stealth" in tags or bool(_STEALTH_NOT_TOURIST_RE.search(text)) or "stealth" in low_text
    is_divine_shield = "Divine Shield" in tags or "圣盾" in text or "divine shield" in low_text

    is_token_deathrattle = (
        ("Deathrattle" in tags or "亡语" in text or "deathrattle" in low_text)
        and ("召唤" in text or "summon" in low_text)
    )

    if is_location or is_dormant or is_stealth or (is_divine_shield and not is_token_deathrattle):
        return (m_len // 2) + 1

    # 3. Deathrattle / Reborn / Token Spawners -> rightmost edge (M + 1)
    if (
        "Deathrattle" in tags
        or "Reborn" in tags
        or "亡语" in text
        or "复生" in text
        or "召唤" in text
        or "deathrattle" in low_text
        or "reborn" in low_text
        or "summon" in low_text
    ):
        return m_len + 1

    # 4. General Minion Placement: big threats on outer left (1), small bodies on outer right (M + 1)
    atk_val = safe_int(card.get("atk"), 0)
    return 1 if atk_val >= 4 else (m_len + 1)


def does_action_require_reobserve(
    action_kind: str,
    card_or_entity: dict[str, Any] | None,
    state: dict[str, Any],
) -> bool:
    """
    Return True whenever executing `action_kind` reveals hidden information, opens a modal choice,
    generates/transforms random entities, or interacts with an active enemy Secret.
    """
    kind = _KIND_ALIASES.get(action_kind.upper(), action_kind.upper())
    if kind in ("END_TURN", "MULLIGAN"):
        return False

    if kind in ("TRADE", "FORGE", "CHOOSE_ENTITY", "LAUNCH_STARSHIP", "TITAN_ABILITY"):
        return True

    opp_hero = state.get("opp_hero") or {}
    opp_secrets = opp_hero.get("secrets") or opp_hero.get("secret_details") or []
    if len(opp_secrets) > 0 and kind in ("PLAY_CARD", "ATTACK", "HERO_POWER", "USE_LOCATION"):
        return True

    if not card_or_entity:
        return False

    cid = str(card_or_entity.get("card_id") or "")
    name = str(card_or_entity.get("name") or "")
    tags = set(card_or_entity.get("tags") or [])
    ctype = str(card_or_entity.get("type") or card_or_entity.get("kind") or "").lower()
    raw_text = str(card_or_entity.get("text") or "")

    # Playing a Titan opens its 3 Titan abilities on board
    if kind == "PLAY_CARD" and ("Titan" in tags or "泰坦" in raw_text):
        return True

    if cid in ("ETC_080", "GDB_905", "TSC_908", "TTN_922") or "精英牛头人酋长" in name or "换挡漂移" in name:
        return True

    # Strip end-of-turn delayed effects (e.g. GDB_138 Libram of Divinity end-of-turn return)
    eff_text = _END_OF_TURN_CLAUSE_RE.sub("", raw_text)

    if kind == "PLAY_CARD" and ctype == "minion":
        # Pure Deathrattle minion played onto board does NOT trigger its Deathrattle on play
        has_immediate_hook = any(
            hk in eff_text
            for hk in ("战吼", "抉择", "连击", "流放", "压轴", "锻造", "Battlecry", "Choose One", "Combo", "Outcast", "Finale")
        )
        if "亡语" in eff_text and not has_immediate_hook:
            eff_text = eff_text.split("亡语")[0]
        elif "deathrattle:" in eff_text.lower() and not has_immediate_hook:
            eff_text = re.split(r"(?i)deathrattle:", eff_text)[0]
    elif kind == "ATTACK":
        # Only re-observe on attack if attacker has attack/deathrattle/overkill/frenzy RNG or draw
        has_combat_trigger = any(
            ck in eff_text
            for ck in ("攻击时", "攻击后", "亡语", "超杀", "暴怒", "荣耀击杀", "Whenever this attacks", "After this attacks", "Deathrattle")
        )
        if not has_combat_trigger:
            return False

    if any(kw in eff_text for kw in _REOBSERVE_ZH_KEYWORDS):
        return True
    low = eff_text.lower()
    if any(kw in low for kw in _REOBSERVE_EN_KEYWORDS):
        return True

    return False


# ---------------------------------------------------------------------------
# Duck-Typed Normalization of `legal_options` & `active_choice`
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _NormSubOption:
    sub_index: int
    entity_id: int
    card_id: str
    name: str
    playable: bool
    targets: list[int]
    text: str = ""


@dataclass(slots=True)
class _NormOption:
    option_index: int
    option_type: str  # "END_TURN" | "POWER" | semantic kind
    semantic_kind: str
    entity_id: int
    card_id: str
    name: str
    zone: str
    playable: bool
    targets: list[int]
    sub_options: list[_NormSubOption]


def _get_field(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _extract_target_ids(raw_targets: Any) -> list[int]:
    if not raw_targets:
        return []
    result: list[int] = []
    for t in raw_targets:
        if isinstance(t, int):
            if t > 0:
                result.append(t)
        else:
            err = _get_field(t, "error")
            play = _get_field(t, "playable")
            if play is None:
                play = _get_field(t, "valid")
            if play is None:
                play = err in (None, "", "NONE")
            tid = safe_int(
                _get_field(t, "entity_id") if _get_field(t, "entity_id") is not None else _get_field(t, "id"),
                0,
            )
            if play and tid > 0:
                result.append(tid)
    return result


def _normalize_legal_options(raw_opts: Any) -> tuple[list[_NormOption], int | None, bool | None] | None:
    """Return `(normalized_options, end_turn_option_index, can_end_turn)` or `None` if `legal_options` absent."""
    if raw_opts is None:
        return None

    opts_seq = (
        raw_opts
        if isinstance(raw_opts, list)
        else (_get_field(raw_opts, "options") if _get_field(raw_opts, "options") is not None else _get_field(raw_opts, "legal_options"))
    )
    can_end_turn_raw = _get_field(raw_opts, "can_end_turn") if not isinstance(raw_opts, list) else None
    can_end_turn: bool | None = bool(can_end_turn_raw) if can_end_turn_raw is not None else None

    end_turn_idx: int | None = None
    explicit_et = (
        _get_field(raw_opts, "end_turn_option_index")
        if not isinstance(raw_opts, list)
        else None
    )
    if explicit_et is None and not isinstance(raw_opts, list):
        explicit_et = _get_field(raw_opts, "end_turn_option")
    if isinstance(explicit_et, int):
        end_turn_idx = explicit_et
    elif explicit_et is not None:
        end_turn_idx = safe_int(_get_field(explicit_et, "option_index", _get_field(explicit_et, "index")), 0)

    # Ignore inactive / stale OptionsSnapshot emitted after SendOption or mid-animation
    if not isinstance(raw_opts, list) and _get_field(raw_opts, "is_active") is False:
        return None

    if opts_seq is None:
        if end_turn_idx is not None or can_end_turn is not None:
            return ([], end_turn_idx, can_end_turn)
        return None

    norm_list: list[_NormOption] = []
    for pos_i, opt in enumerate(opts_seq):
        oidx = safe_int(
            _get_field(opt, "option_index") if _get_field(opt, "option_index") is not None else _get_field(opt, "index", pos_i),
            pos_i,
        )
        otype = str(_get_field(opt, "option_type") or _get_field(opt, "type") or "POWER").upper()
        sem = str(
            _get_field(opt, "action_type")
            or _get_field(opt, "action_kind")
            or _get_field(opt, "kind")
            or ""
        ).upper()
        sem = _KIND_ALIASES.get(sem, sem)
        if otype == "END_TURN" or sem == "END_TURN":
            if can_end_turn is not False:
                end_turn_idx = oidx
                if can_end_turn is None:
                    can_end_turn = True
            norm_list.append(
                _NormOption(
                    option_index=oidx,
                    option_type="END_TURN",
                    semantic_kind="END_TURN",
                    entity_id=0,
                    card_id="",
                    name="END_TURN",
                    zone="",
                    playable=can_end_turn is not False,
                    targets=[],
                    sub_options=[],
                )
            )
            continue

        err = _get_field(opt, "error")
        playable = _get_field(opt, "playable")
        if playable is None:
            playable = _get_field(opt, "is_playable")
        if playable is None:
            playable = err in (None, "", "NONE")

        eid = safe_int(
            _get_field(opt, "entity_id")
            if _get_field(opt, "entity_id") is not None
            else _get_field(opt, "main_entity_id", _get_field(opt, "id")),
            0,
        )
        cid = str(_get_field(opt, "card_id") or "")
        ename = str(_get_field(opt, "entity_name") or _get_field(opt, "card_name") or _get_field(opt, "name") or "")
        zone = str(_get_field(opt, "zone") or "").upper()
        tids = _extract_target_ids(_get_field(opt, "targets") or _get_field(opt, "valid_targets"))

        subs: list[_NormSubOption] = []
        raw_subs = _get_field(opt, "sub_options") or _get_field(opt, "suboptions") or []
        for s_i, sub in enumerate(raw_subs):
            s_idx = safe_int(_get_field(sub, "sub_index", _get_field(sub, "index", s_i)), s_i)
            s_err = _get_field(sub, "error")
            s_play = _get_field(sub, "playable")
            if s_play is None:
                s_play = s_err in (None, "", "NONE")
            s_eid = safe_int(_get_field(sub, "entity_id", _get_field(sub, "id")), 0)
            s_cid = str(_get_field(sub, "card_id") or "")
            s_nm = str(_get_field(sub, "name") or _get_field(sub, "card_name") or "")
            s_txt = str(_get_field(sub, "text") or "")
            s_tids = _extract_target_ids(_get_field(sub, "targets") or _get_field(sub, "valid_targets"))
            subs.append(
                _NormSubOption(
                    sub_index=s_idx,
                    entity_id=s_eid,
                    card_id=s_cid,
                    name=s_nm,
                    playable=bool(s_play),
                    targets=s_tids,
                    text=s_txt,
                )
            )

        norm_list.append(
            _NormOption(
                option_index=oidx,
                option_type=otype,
                semantic_kind=sem,
                entity_id=eid,
                card_id=cid,
                name=ename,
                zone=zone,
                playable=bool(playable),
                targets=tids,
                sub_options=subs,
            )
        )

    if can_end_turn is False:
        end_turn_idx = None

    return norm_list, end_turn_idx, can_end_turn


def _normalize_active_choice(raw_choice: Any, state: dict[str, Any]) -> dict[str, Any] | None:
    if not raw_choice:
        return None
    ctype = str(_get_field(raw_choice, "choice_type") or _get_field(raw_choice, "type") or "GENERAL").upper()
    cmin = safe_int(_get_field(raw_choice, "count_min", _get_field(raw_choice, "min_count", 1)), 1)
    cmax = safe_int(_get_field(raw_choice, "count_max", _get_field(raw_choice, "max_count", 1)), 1)
    raw_ents = (
        _get_field(raw_choice, "entities")
        or _get_field(raw_choice, "choices")
        or _get_field(raw_choice, "cards")
        or _get_field(raw_choice, "options")
        or []
    )
    if not raw_ents:
        return None

    hand_by_id = {resolve_entity_id(c, 2001 + i): c for i, c in enumerate(state.get("my_hand") or [])}
    items: list[dict[str, Any]] = []
    for idx, ent in enumerate(raw_ents):
        if isinstance(ent, int):
            base = hand_by_id.get(ent, {})
            items.append(
                {
                    "choice_index": idx,
                    "entity_id": ent,
                    "card_id": str(base.get("card_id") or ""),
                    "name": str(base.get("name") or f"Entity#{ent}"),
                    "cost": safe_int(base.get("cost"), 0),
                    "atk": base.get("atk"),
                    "hp": base.get("hp"),
                    "type": str(base.get("type") or "Unknown"),
                    "text": str(base.get("text") or ""),
                    "is_coin": bool(base.get("is_coin")),
                }
            )
        else:
            eid = safe_int(
                _get_field(ent, "entity_id") if _get_field(ent, "entity_id") is not None else _get_field(ent, "id"),
                idx + 1,
            )
            cidx = safe_int(_get_field(ent, "choice_index", _get_field(ent, "index", idx)), idx)
            items.append(
                {
                    "choice_index": cidx,
                    "entity_id": eid,
                    "card_id": str(_get_field(ent, "card_id") or ""),
                    "name": str(_get_field(ent, "name") or _get_field(ent, "card_name") or f"Choice#{cidx + 1}"),
                    "cost": safe_int(_get_field(ent, "cost"), 0),
                    "atk": _get_field(ent, "atk"),
                    "hp": _get_field(ent, "hp"),
                    "type": str(_get_field(ent, "type") or "Unknown"),
                    "text": str(_get_field(ent, "text") or ""),
                    "is_coin": bool(_get_field(ent, "is_coin")),
                }
            )
    return {
        "choice_type": ctype,
        "count_min": cmin,
        "count_max": max(1, cmax),
        "items": items,
    }


# ---------------------------------------------------------------------------
# Server-Truth Action Grounding & Hallucination Repair
# ---------------------------------------------------------------------------


def _fuzzy_name_match(query: str, candidate: str) -> bool:
    q = query.strip().lower()
    c = candidate.strip().lower()
    if not q or not c:
        return False
    return q == c or q in c or c in q


def _card_target_profile(card: dict[str, Any]) -> tuple[bool, bool, bool, bool, bool, bool]:
    """
    Analyze a card/power's targeting rule from its description:
    Returns `(needs_target, may_target, allows_friendly_minion, allows_friendly_hero, allows_enemy_minion, allows_enemy_hero)`.
    """
    ctype = str(card.get("type") or card.get("kind") or "").lower()
    cid = str(card.get("card_id") or "")
    name = str(card.get("name") or "")
    raw_text = _END_OF_TURN_CLAUSE_RE.sub("", str(card.get("text") or ""))
    if ctype == "minion" and "亡语" in raw_text and "战吼" not in raw_text and "连击" not in raw_text:
        raw_text = raw_text.split("亡语")[0]
    low = raw_text.lower()

    # Known untargeted cards
    if (
        cid in _COIN_CIDS
        or cid in ("TOY_907", "TIME_873", "SW_094", "YOG_502", "YOG_502t", "SC_758", "SC_754", "SC_750", "CS2_011", "CORE_CS2_011", "CS2_046", "CORE_CS2_046", "VAC_507", "GDB_474", "TTN_922")
        or any(aoe in raw_text for aoe in ("对所有", "所有友方", "所有随从", "所有角色", "随机分配", "随机对"))
        or any(aoe in low for aoe in ("all enemies", "all minions", "all friendly", "randomly"))
    ):
        return (False, False, False, False, False, False)

    # Friendly character buff (hero or friendly minion, e.g. Rockbiter Weapon)
    if (
        cid in ("CS2_045", "CORE_CS2_045")
        or "使一个友方角色" in raw_text
        or "give a friendly character" in low
    ):
        return (ctype == "spell", True, True, True, False, False)

    # Friendly minion ONLY buff / bounce (e.g. Charge CS2_103, Shadowstep)
    if (
        cid in ("CS2_103", "EX1_144", "CORE_EX1_144")
        or "使一个友方随从" in raw_text
        or "将一个友方随从" in raw_text
        or "give a friendly minion" in low
    ):
        return (ctype == "spell", True, True, False, False, False)

    # Any minion buff (e.g. Libram of Divinity GDB_138)
    if cid == "GDB_138" or "使一个随从获得+" in raw_text or "give a minion +" in low:
        return (ctype == "spell", True, True, False, True, False)

    # Enemy-hero-only burn (e.g. Sinister Strike, Mind Blast, Steady Shot)
    if "对敌方英雄造成" in raw_text or "对每个英雄造成" in raw_text or "to the enemy hero" in low or "稳固射击" in name:
        return (False, True, False, False, False, True)

    # Enemy-minion-only damage / silence / destroy / bounce
    if (
        cid in ("SC_752",)
        or "一个敌方随从" in raw_text
        or "an enemy minion" in low
    ):
        return (ctype == "spell", True, False, False, True, False)

    # Any-minion damage / silence / destroy (Shield Slam, Execute, Silence, Owl)
    if (
        cid in ("EX1_410", "CORE_EX1_410")
        or "一个随从" in raw_text
        or "一个未受伤的随从" in raw_text
        or "一个受伤的随从" in raw_text
        or "a minion" in low
    ):
        return (ctype == "spell", True, True, False, True, False)

    # Generic targeted damage / freeze / heal ("对一个角色造成", "造成X点伤害", Fireball, Frostbolt, Fireblast)
    if (
        "对一个角色" in raw_text
        or "对一个敌人" in raw_text
        or ("造成" in raw_text and "点伤害" in raw_text and "你的英雄" not in raw_text)
        or ("deal " in low and " damage" in low)
        or ("恢复" in raw_text and "生命值" in raw_text and "你的英雄" not in raw_text and "所有" not in raw_text)
    ):
        enemy_only = "对一个敌人" in raw_text or "an enemy" in low
        return (ctype == "spell", True, not enemy_only, not enemy_only, True, True)

    return (False, False, False, False, False, False)


def validate_and_ground_actions(
    raw_actions: list[dict[str, Any]],
    state: dict[str, Any],
    tactical: TacticalReport | None = None,
) -> list[PlannedAction]:
    """
    Validate and ground candidate actions (from LLM JSON, lethal_solver, or heuristic) against
    `state["legal_options"]`, `state["active_choice"]`, and exact Hearthstone combat/mana/targeting laws.
    """
    norm_choice = _normalize_active_choice(state.get("active_choice"), state)
    phase = str(state.get("phase") or "play").lower()

    # 1. Mulligan Phase Grounding
    if phase == "mulligan" or (norm_choice and norm_choice["choice_type"] == "MULLIGAN"):
        my_hand = state.get("my_hand") or []
        hand_ids = [resolve_entity_id(c, 2001 + i) for i, c in enumerate(my_hand)]
        coin_ids = [
            resolve_entity_id(c, 2001 + i)
            for i, c in enumerate(my_hand)
            if bool(c.get("is_coin")) or str(c.get("card_id") or "") in _COIN_CIDS or str(c.get("name") or "") == "幸运币"
        ]
        valid_set = set(hand_ids)
        for raw in raw_actions:
            act_d = raw.to_dict() if isinstance(raw, PlannedAction) else dict(raw)
            k = str(act_d.get("kind") or act_d.get("action") or act_d.get("step_type") or "MULLIGAN").upper()
            if k == "MULLIGAN" or act_d.get("keep_entity_ids") is not None:
                raw_keep = act_d.get("keep_entity_ids") or []
                kept = [safe_int(x, 0) for x in raw_keep if safe_int(x, 0) in valid_set]
                for cid_val in coin_ids:
                    if cid_val not in kept:
                        kept.append(cid_val)
                return [
                    PlannedAction(
                        kind="MULLIGAN",
                        keep_entity_ids=kept,
                        reason=str(act_d.get("reason") or act_d.get("note") or ""),
                        requires_reobserve=False,
                    )
                ]
        return []

    # 2. Active Modal Choice Grounding (Discover / Dredge / E.T.C. / Titan / Starship)
    if norm_choice is not None:
        items = norm_choice["items"]
        for raw in raw_actions:
            act_d = raw.to_dict() if isinstance(raw, PlannedAction) else dict(raw)
            req_eid = safe_int(act_d.get("entity_id"), 0)
            req_cidx = act_d.get("choice_index")
            req_name = str(act_d.get("card_name") or act_d.get("name") or "")

            matched = None
            if req_eid > 0:
                matched = next((it for it in items if it["entity_id"] == req_eid), None)
            if matched is None and req_cidx is not None:
                cidx_int = safe_int(req_cidx, -1)
                matched = next((it for it in items if it["choice_index"] == cidx_int), None)
                if matched is None and 0 <= cidx_int < len(items):
                    matched = items[cidx_int]
            if matched is None and req_name:
                matched = next((it for it in items if _fuzzy_name_match(req_name, it["name"])), None)

            if matched is not None:
                return [
                    PlannedAction(
                        kind="CHOOSE_ENTITY",
                        entity_id=matched["entity_id"],
                        choice_index=matched["choice_index"],
                        card_name=matched["name"],
                        reason=str(act_d.get("reason") or act_d.get("note") or ""),
                        requires_reobserve=True,
                    )
                ]
        return []

    # 3. Main Action Phase Grounding
    my_hero = state.get("my_hero") or {}
    opp_hero = state.get("opp_hero") or {}
    my_hand = list(state.get("my_hand") or [])
    my_board = list(state.get("my_board") or [])
    opp_board = list(state.get("opp_board") or [])

    my_hero_id = resolve_entity_id(my_hero, 1001)
    opp_hero_id = resolve_entity_id(opp_hero, 1002)
    my_hp_dict = my_hero.get("hero_power")
    my_hp_id = resolve_entity_id(my_hp_dict, 1003)

    norm_opts_res = _normalize_legal_options(state.get("legal_options"))
    norm_opts = norm_opts_res[0] if norm_opts_res is not None else None
    end_turn_opt_idx = norm_opts_res[1] if norm_opts_res is not None else None
    can_end_turn_opt = norm_opts_res[2] if norm_opts_res is not None else None

    # Build entity catalogs with stable IDs
    hand_map: dict[int, dict[str, Any]] = {}
    hand_order: list[tuple[int, dict[str, Any]]] = []
    for i, c in enumerate(my_hand):
        eid = resolve_entity_id(c, 2001 + i)
        entry = {**c, "_eid": eid, "_slot": i + 1}
        hand_map[eid] = entry
        hand_order.append((eid, entry))

    sim_my_board: list[dict[str, Any]] = []
    my_board_map: dict[int, dict[str, Any]] = {}
    for i, b in enumerate(my_board):
        eid = resolve_entity_id(b, 3001 + i)
        tags = list(b.get("tags") or [])
        silenced = "Silenced" in tags
        txt = "" if silenced else str(b.get("text") or "")
        max_sw = 4 if "Mega-Windfury" in tags else (2 if ("Windfury" in tags or (not silenced and "风怒" in txt)) else 1)
        if b.get("kind") == "location" or "Location" in tags:
            swings = 0
        elif any(t in tags for t in ("Frozen", "Dormant", "Can't Attack", "Untouchable")):
            swings = 0
        elif "Titan" in tags and not bool(b.get("can_attack", False)) and safe_int(b.get("titan_abilities_used"), 0) < 3 and b.get("attack_budget") is None:
            swings = 0
        elif b.get("attack_budget") is not None:
            ab = safe_int(b.get("attack_budget"), 0)
            swings = ab if ab > 0 else (max_sw if safe_int(b.get("atk"), 0) == 0 and "Exhausted" not in tags else 0)
        else:
            swings = 0 if ("Exhausted" in tags and "Charge" not in tags) else max(0, max_sw - safe_int(b.get("num_attacks_this_turn"), 0))

        can_face = (
            bool(b["can_attack_face"])
            if b.get("can_attack_face") is not None
            else (not bool(b["rush_restricted"]) if b.get("rush_restricted") is not None else ("无法攻击英雄" not in txt))
        )
        entry = {
            **b,
            "_eid": eid,
            "_slot": i + 1,
            "_atk": max(0, safe_int(b.get("atk"), 0)),
            "_hp": safe_int(b.get("hp"), 1),
            "_tags": set(tags),
            "_swings": swings,
            "_max_swings": max_sw,
            "_can_face": can_face,
            "_loc_used": "Cooldown" in tags,
        }
        sim_my_board.append(entry)
        my_board_map[eid] = entry

    sim_opp_board: list[dict[str, Any]] = []
    opp_board_map: dict[int, dict[str, Any]] = {}
    for i, b in enumerate(opp_board):
        eid = resolve_entity_id(b, 4001 + i)
        tags = set(b.get("tags") or [])
        txt = "" if "Silenced" in tags else str(b.get("text") or "")
        entry = {
            **b,
            "_eid": eid,
            "_slot": i + 1,
            "_atk": max(0, safe_int(b.get("atk"), 0)),
            "_hp": safe_int(b.get("hp"), 1),
            "_tags": tags,
            "_base_taunt": "Taunt" in tags or "嘲讽" in txt,
            "_base_ds": "Divine Shield" in tags or "圣盾" in txt,
        }
        sim_opp_board.append(entry)
        opp_board_map[eid] = entry

    # Hero combat state tracking
    avail_mana = max(0, safe_int(my_hero.get("mana"), 0))
    cur_armor = max(0, safe_int(my_hero.get("armor"), 0))
    hero_tags = set(my_hero.get("tags") or [])
    opp_hero_tags = set(opp_hero.get("tags") or [])
    wep = my_hero.get("weapon")
    wep_dur = safe_int(wep.get("durability"), 0) if wep else 0
    wep_atk = max(0, safe_int(wep.get("atk"), 0)) if wep_dur > 0 else 0
    wep_tags = set((wep or {}).get("tags") or [])
    wep_txt = str((wep or {}).get("text") or "")
    wep_max_sw = 4 if "Mega-Windfury" in wep_tags else (2 if ("Windfury" in wep_tags or "风怒" in wep_txt or "windfury" in wep_txt.lower()) else 1)
    hero_innate_max_sw = 4 if "Mega-Windfury" in hero_tags else (2 if "Windfury" in hero_tags else 1)
    raw_hatk = max(0, safe_int(my_hero.get("atk"), 0))
    hero_innate_atk = (raw_hatk - wep_atk) if (wep_dur > 0 and raw_hatk >= wep_atk) else raw_hatk

    eff_h_max = max(hero_innate_max_sw, wep_max_sw if wep_dur > 0 else 1)
    if my_hero.get("num_attacks_this_turn") is not None:
        hero_swings_used = safe_int(my_hero.get("num_attacks_this_turn"), 0)
    elif bool(my_hero.get("exhausted", False)) or "Exhausted" in hero_tags:
        hero_swings_used = eff_h_max
    elif my_hero.get("attack_budget") is not None and safe_int(my_hero.get("attack_budget"), 0) == 0 and (hero_innate_atk + wep_atk) > 0:
        hero_swings_used = eff_h_max
    else:
        hero_swings_used = 0

    hp_used = bool(my_hp_dict.get("exhausted", False)) if my_hp_dict else True
    hp_cost = max(0, safe_int((my_hp_dict or {}).get("cost"), 2))
    used_hand_eids: set[int] = set()
    state_unlocked_dynamically = False  # True once Coin / Armor / Taunt-kill / Buff changes initial options
    odyn_stacks = sum(
        max(1, safe_int(a.get("count"), 1))
        for a in (my_hero.get("auras") or [])
        if str(a.get("card_id") or "") == "TTN_811e" or "牢不可破" in str(a.get("name") or "")
    )
    opp_secrets_present = bool((opp_hero.get("secrets") or []) or (opp_hero.get("secret_details") or []))
    is_deterministic_lethal = bool(
        tactical is not None
        and tactical.has_lethal
        and not opp_secrets_present
        and raw_actions
        and "step_type" in (raw_actions[0] if isinstance(raw_actions[0], dict) else {})
    )

    def _find_norm_option(eid: int, desired_kind: str) -> _NormOption | None:
        if norm_opts is None:
            return None
        matches = [o for o in norm_opts if o.entity_id == eid and o.option_type != "END_TURN"]
        if not matches:
            return None
        for o in matches:
            if o.semantic_kind == desired_kind and o.playable:
                return o
        for o in matches:
            if not o.playable:
                continue
            if o.semantic_kind == "":
                if desired_kind == "ATTACK" and o.sub_options:
                    continue
                return o
            if desired_kind in ("TITAN_ABILITY", "USE_LOCATION", "LAUNCH_STARSHIP") and o.semantic_kind == "ACTIVATE":
                return o
        for o in matches:
            if o.semantic_kind == desired_kind or (o.semantic_kind == "" and not (desired_kind == "ATTACK" and o.sub_options)):
                return o
        return None

    def _entity_name_for_id(tid: int) -> str:
        if tid == my_hero_id:
            return str(my_hero.get("name") or "MyHero")
        if tid == opp_hero_id:
            return str(opp_hero.get("name") or "OpponentHero")
        if tid in my_board_map:
            return str(my_board_map[tid].get("name") or f"Minion#{tid}")
        if tid in opp_board_map:
            return str(opp_board_map[tid].get("name") or f"Enemy#{tid}")
        return ""

    def _resolve_target_id(act_d: dict[str, Any], prefer_enemy: bool = True) -> tuple[int, bool]:
        """Return `(resolved_target_id, was_explicitly_provided)`."""
        raw_tid = act_d.get("target_id")
        tname = str(act_d.get("target_name") or "").strip()
        tslot = act_d.get("target_slot")
        explicit = (raw_tid not in (None, 0, "0", "")) or bool(tname) or (tslot is not None)
        tid = safe_int(raw_tid, 0)
        if tid != 0:
            return tid, True
        if tslot is not None:
            s_idx = safe_int(tslot, 0) - 1
            pool = sim_opp_board if prefer_enemy else sim_my_board
            if 0 <= s_idx < len(pool):
                return pool[s_idx]["_eid"], True
            return -999, True
        if tname:
            if _fuzzy_name_match(tname, str(opp_hero.get("name") or "")) or tname in ("敌方英雄", "对手", "enemy hero", "face"):
                return opp_hero_id, True
            if _fuzzy_name_match(tname, str(my_hero.get("name") or "")) or tname in ("我方英雄", "己方英雄", "my hero"):
                return my_hero_id, True
            search_pools = (sim_opp_board + sim_my_board) if prefer_enemy else (sim_my_board + sim_opp_board)
            for ent in search_pools:
                if ent["_hp"] > 0 and _fuzzy_name_match(tname, str(ent.get("name") or "")):
                    return ent["_eid"], True
            return -999, True
        return 0, False

    def _is_effect_target_legal(
        tid: int,
        is_spell_or_hp: bool,
        allows_friendly_m: bool,
        allows_friendly_h: bool,
        allows_enemy_m: bool,
        allows_enemy_h: bool,
    ) -> bool:
        if tid == my_hero_id:
            if not allows_friendly_h:
                return False
            if is_spell_or_hp and "Elusive" in hero_tags:
                return False
            return True
        if tid == opp_hero_id:
            if not allows_enemy_h:
                return False
            if "Immune" in opp_hero_tags or "Stealth" in opp_hero_tags:
                return False
            if is_spell_or_hp and "Elusive" in opp_hero_tags:
                return False
            return True
        if tid in my_board_map:
            fm = my_board_map[tid]
            if not allows_friendly_m or fm["_hp"] <= 0 or fm.get("kind") == "location" or "Location" in fm["_tags"] or "Dormant" in fm["_tags"] or "Untouchable" in fm["_tags"]:
                return False
            if is_spell_or_hp and "Elusive" in fm["_tags"]:
                return False
            return True
        if tid in opp_board_map:
            em = opp_board_map[tid]
            if not allows_enemy_m or em["_hp"] <= 0 or em.get("kind") == "location" or "Location" in em["_tags"]:
                return False
            if any(blk in em["_tags"] for blk in ("Stealth", "Immune", "Dormant", "Untouchable")):
                return False
            if is_spell_or_hp and "Elusive" in em["_tags"]:
                return False
            return True
        return False

    grounded: list[PlannedAction] = []
    explicit_end_turn_seen = False

    for raw in raw_actions:
        act_d = raw.to_dict() if isinstance(raw, PlannedAction) else dict(raw)
        raw_kind = str(act_d.get("kind") or act_d.get("action") or act_d.get("step_type") or act_d.get("type") or "").upper()
        kind = _KIND_ALIASES.get(raw_kind, raw_kind)
        if kind not in VALID_ACTION_KINDS:
            continue

        if kind == "END_TURN":
            explicit_end_turn_seen = True
            break

        reason = str(act_d.get("reason") or act_d.get("note") or "")
        sub_opt = safe_int(act_d.get("sub_option"), -1)

        # --- PLAY_CARD / FORGE / TRADE ---
        if kind in ("PLAY_CARD", "FORGE", "TRADE"):
            req_eid = safe_int(act_d.get("entity_id"), 0)
            if req_eid < 0:
                if grounded:
                    grounded[-1].requires_reobserve = True
                break
            card_ent = hand_map.get(req_eid) if req_eid > 0 else None
            if card_ent is None and act_d.get("hand_slot") is not None:
                h_idx = safe_int(act_d.get("hand_slot"), 0) - 1
                if 0 <= h_idx < len(hand_order) and hand_order[h_idx][0] not in used_hand_eids:
                    card_ent = hand_order[h_idx][1]
            if card_ent is None:
                cname = str(act_d.get("card_name") or act_d.get("name") or "")
                if cname:
                    card_ent = next(
                        (c for eid, c in hand_order if eid not in used_hand_eids and _fuzzy_name_match(cname, str(c.get("name") or ""))),
                        None,
                    )
            if card_ent is None or card_ent["_eid"] in used_hand_eids:
                continue

            ceid = card_ent["_eid"]
            ccid = str(card_ent.get("card_id") or "")
            cname = str(card_ent.get("name") or ccid)
            ctype = str(card_ent.get("type") or "Unknown").lower()
            ctext = str(card_ent.get("text") or "")

            matched_opt = _find_norm_option(ceid, kind)
            if norm_opts is not None and not state_unlocked_dynamically:
                if matched_opt is None or not matched_opt.playable:
                    continue

            if kind == "TRADE":
                if not ("可交易" in ctext or "Tradeable" in ctext or bool(card_ent.get("tradeable"))):
                    continue
                if avail_mana < 1 or safe_int(my_hero.get("deck_count"), 1) <= 0:
                    continue
                avail_mana -= 1
                used_hand_eids.add(ceid)
                grounded.append(
                    PlannedAction(
                        kind="TRADE",
                        entity_id=ceid,
                        option_index=matched_opt.option_index if matched_opt else None,
                        card_name=cname,
                        reason=reason,
                        requires_reobserve=True,
                    )
                )
                break

            if kind == "FORGE":
                is_forgeable = bool(card_ent.get("forgeable")) or ("锻造" in ctext or "Forge" in ctext)
                is_already_forged = bool(card_ent.get("forged")) or ("已锻造" in ctext)
                if not is_forgeable or is_already_forged:
                    continue
                if avail_mana < 2:
                    continue
                avail_mana -= 2
                used_hand_eids.add(ceid)
                grounded.append(
                    PlannedAction(
                        kind="FORGE",
                        entity_id=ceid,
                        option_index=matched_opt.option_index if matched_opt else None,
                        card_name=cname,
                        reason=reason,
                        requires_reobserve=does_action_require_reobserve("FORGE", card_ent, state),
                    )
                )
                if grounded[-1].requires_reobserve:
                    break
                continue

            # PLAY_CARD cost & board-cap checks
            is_goggles = ccid == "TOY_907" or "安全护目镜" in cname
            eff_cost = (0 if cur_armor == 0 else max(2, safe_int(card_ent.get("cost"), 2))) if is_goggles else max(0, safe_int(card_ent.get("cost"), 0))
            if eff_cost > avail_mana:
                continue

            living_my_board = [b for b in sim_my_board if b["_hp"] > 0]
            if ctype in ("minion", "location") and len(living_my_board) >= 7:
                continue

            # Target validation & repair
            is_spell = ctype == "spell"
            needs_tgt, may_tgt, allow_fm, allow_fh, allow_em, allow_eh = _card_target_profile(card_ent)
            opt_targets = matched_opt.targets if matched_opt is not None else []
            if matched_opt is not None and matched_opt.sub_options:
                if sub_opt < 0:
                    first_sub = next((s for s in matched_opt.sub_options if s.playable), None)
                    if first_sub is None:
                        continue
                    sub_opt = first_sub.sub_index
                    opt_targets = first_sub.targets
                else:
                    chosen_sub = next((s for s in matched_opt.sub_options if s.sub_index == sub_opt and s.playable), None)
                    if chosen_sub is None:
                        continue
                    opt_targets = chosen_sub.targets

            if matched_opt is not None and not state_unlocked_dynamically and opt_targets:
                may_tgt = True
                needs_tgt = True
                if not any((allow_fm, allow_fh, allow_em, allow_eh)):
                    allow_fm = allow_fh = allow_em = allow_eh = True

            prefer_enemy = allow_em or allow_eh
            tid, explicit_tgt = _resolve_target_id(act_d, prefer_enemy=prefer_enemy)
            tname = ""

            if explicit_tgt:
                if tid <= 0:
                    continue
                if not may_tgt and (matched_opt is None or not opt_targets):
                    if tid == opp_hero_id and allow_eh and not needs_tgt:
                        tid = 0
                    else:
                        continue
                else:
                    if matched_opt is not None and not state_unlocked_dynamically and opt_targets:
                        if tid not in opt_targets:
                            continue
                    if not _is_effect_target_legal(tid, is_spell, allow_fm, allow_fh, allow_em, allow_eh):
                        continue
                    tname = _entity_name_for_id(tid)
            else:
                # Missing target -> repair if unambiguous/beneficial, else drop if mandatory
                if needs_tgt or (matched_opt is not None and opt_targets and is_spell):
                    cand_ids: list[int] = []
                    if matched_opt is not None and not state_unlocked_dynamically and opt_targets:
                        cand_ids = [
                            x for x in opt_targets
                            if _is_effect_target_legal(x, is_spell, allow_fm, allow_fh, allow_em, allow_eh)
                        ]
                    else:
                        for check_id in (
                            [e["_eid"] for e in sim_opp_board if e["_hp"] > 0]
                            + ([opp_hero_id] if allow_eh else [])
                            + [m["_eid"] for m in sim_my_board if m["_hp"] > 0]
                            + ([my_hero_id] if allow_fh else [])
                        ):
                            if _is_effect_target_legal(check_id, is_spell, allow_fm, allow_fh, allow_em, allow_eh):
                                cand_ids.append(check_id)

                    # Never auto-target our own minions/hero with harmful damage/destroy/silence spells!
                    is_harmful = "造成" in ctext or "消灭" in ctext or "沉默" in ctext or "deal " in ctext.lower() or "destroy" in ctext.lower()
                    if is_harmful:
                        cand_ids = [x for x in cand_ids if x == opp_hero_id or x in opp_board_map]

                    if not cand_ids:
                        continue
                    if len(cand_ids) == 1:
                        tid = cand_ids[0]
                    elif is_harmful:
                        # Prefer active Taunt or highest-atk enemy minion, else opp_hero
                        enemy_m_cands = [opp_board_map[x] for x in cand_ids if x in opp_board_map]
                        if enemy_m_cands:
                            enemy_m_cands.sort(key=lambda e: (1 if is_active_taunt(e["_tags"]) else 0, e["_atk"], e["_hp"]), reverse=True)
                            tid = enemy_m_cands[0]["_eid"]
                        else:
                            tid = cand_ids[0]
                    else:
                        # Friendly buff: pick highest ready-swing friendly minion
                        fm_cands = [my_board_map[x] for x in cand_ids if x in my_board_map]
                        if fm_cands:
                            fm_cands.sort(key=lambda m: (m["_swings"], m["_atk"]), reverse=True)
                            tid = fm_cands[0]["_eid"]
                        else:
                            tid = cand_ids[0]
                    tname = _entity_name_for_id(tid)

            # Position calculation for board cards
            if ctype in ("minion", "location"):
                req_pos = safe_int(act_d.get("position"), 0)
                if 1 <= req_pos <= len(living_my_board) + 1:
                    pos = req_pos
                else:
                    pos = choose_smart_board_position(card_ent, living_my_board)
            else:
                pos = 0

            reobs = does_action_require_reobserve("PLAY_CARD", card_ent, state)

            # Advance simulated turn state
            avail_mana -= eff_cost
            used_hand_eids.add(ceid)
            if bool(card_ent.get("is_coin")) or ccid in _COIN_CIDS or cname == "幸运币":
                avail_mana += 1
                state_unlocked_dynamically = True
            if "护甲" in ctext or "Armor" in ctext or is_goggles or ccid in ("TIME_873", "SW_094", "EX1_606", "CORE_EX1_606", "YOG_502t"):
                arm_m = re.search(r"获得\s*(\d+)\s*点护甲", ctext)
                gained = int(arm_m.group(1)) if arm_m else (6 if is_goggles else 5)
                cur_armor += gained
                if odyn_stacks > 0:
                    hero_innate_atk += gained * odyn_stacks
                    state_unlocked_dynamically = True
            if ccid == "YOG_502t" or "清理污染" in cname:
                aoe_val = cur_armor + safe_int(my_hero.get("spell_power"), 0)
                for em in sim_opp_board:
                    if em["_hp"] > 0 and "Immune" not in em["_tags"] and "Dormant" not in em["_tags"]:
                        if "Divine Shield" in em["_tags"]:
                            em["_tags"].discard("Divine Shield")
                        else:
                            em["_hp"] -= aoe_val
                            if em["_hp"] <= 0 and "Reborn" in em["_tags"]:
                                em["_tags"].discard("Reborn")
                                em["_hp"] = 1
                                if em["_base_ds"]:
                                    em["_tags"].add("Divine Shield")
                state_unlocked_dynamically = True
            if tid in opp_board_map and ("造成" in ctext or "消灭" in ctext or "沉默" in ctext or "移回" in ctext):
                em = opp_board_map[tid]
                if "沉默" in ctext:
                    em["_tags"].difference_update({"Taunt", "Divine Shield", "Reborn", "Elusive"})
                    state_unlocked_dynamically = True
                elif "消灭" in ctext or "移回" in ctext:
                    em["_hp"] = 0
                    state_unlocked_dynamically = True
                else:
                    dm = re.search(r"造成\s*(\d+)", ctext)
                    if dm:
                        dval = int(dm.group(1))
                        if "Divine Shield" in em["_tags"]:
                            em["_tags"].discard("Divine Shield")
                        else:
                            em["_hp"] -= dval
                            if em["_hp"] <= 0:
                                state_unlocked_dynamically = True
            if ctype == "weapon":
                wep_atk = max(0, safe_int(card_ent.get("atk"), 0))
                wep_dur = max(1, safe_int(card_ent.get("hp") or card_ent.get("durability"), 1))
                wep_max_sw = 2 if ("风怒" in ctext or "Windfury" in (card_ent.get("tags") or [])) else 1
                state_unlocked_dynamically = True
            elif ctype in ("minion", "location"):
                has_chg = "Charge" in (card_ent.get("tags") or []) or ("冲锋" in ctext and "使一个" not in ctext)
                has_rsh = "Rush" in (card_ent.get("tags") or []) or "突袭" in ctext
                new_b = {
                    **card_ent,
                    "kind": ctype,
                    "_eid": ceid,
                    "_atk": max(0, safe_int(card_ent.get("atk"), 0)),
                    "_hp": max(1, safe_int(card_ent.get("hp"), 1)),
                    "_tags": set(card_ent.get("tags") or []),
                    "_swings": (2 if "风怒" in ctext else 1) if (has_chg or has_rsh) else 0,
                    "_max_swings": 2 if "风怒" in ctext else 1,
                    "_can_face": has_chg,
                    "_loc_used": False,
                }
                ins_idx = max(0, min(len(sim_my_board), pos - 1))
                sim_my_board.insert(ins_idx, new_b)
                my_board_map[ceid] = new_b
            if tid == my_hero_id and ("攻击力" in ctext or "Attack" in ctext):
                hero_innate_atk += 3
                state_unlocked_dynamically = True
            elif tid in my_board_map and ("+" in ctext or "冲锋" in ctext):
                my_board_map[tid]["_atk"] += 3
                if "冲锋" in ctext or ccid == "CS2_103":
                    my_board_map[tid]["_can_face"] = True
                    if my_board_map[tid]["_swings"] == 0:
                        my_board_map[tid]["_swings"] = my_board_map[tid]["_max_swings"]
                state_unlocked_dynamically = True

            grounded.append(
                PlannedAction(
                    kind="PLAY_CARD",
                    entity_id=ceid,
                    option_index=matched_opt.option_index if matched_opt else None,
                    sub_option=sub_opt,
                    target_id=tid,
                    position=pos,
                    card_name=cname,
                    target_name=tname,
                    reason=reason,
                    requires_reobserve=reobs,
                )
            )
            if reobs and not is_deterministic_lethal:
                break
            continue

        # --- HERO_POWER ---
        if kind == "HERO_POWER":
            if hp_used or my_hp_dict is None or avail_mana < hp_cost:
                continue
            matched_opt = _find_norm_option(my_hp_id, "HERO_POWER")
            if norm_opts is not None and not state_unlocked_dynamically:
                if matched_opt is None or not matched_opt.playable:
                    continue

            opt_targets = matched_opt.targets if matched_opt is not None else []
            chosen_sub_obj: _NormSubOption | None = None
            if matched_opt is not None and matched_opt.sub_options:
                if sub_opt < 0:
                    playable_subs = [s for s in matched_opt.sub_options if s.playable]
                    if not playable_subs:
                        continue
                    max_m = safe_int(my_hero.get("max_mana"), avail_mana)
                    hand_len = len(my_hand)
                    best_sub = playable_subs[0]
                    for s in playable_subs:
                        stxt = f"{s.name} {s.text}".lower()
                        if (max_m < 10 or hand_len >= 8) and ("法力水晶" in stxt or "mana crystal" in stxt):
                            best_sub = s
                            break
                        if hand_len <= 7 and max_m >= 10 and ("抽一张牌" in stxt or "draw a card" in stxt):
                            best_sub = s
                            break
                    chosen_sub_obj = best_sub
                    sub_opt = best_sub.sub_index
                    opt_targets = best_sub.targets
                else:
                    chosen_sub_obj = next(
                        (s for s in matched_opt.sub_options if s.sub_index == sub_opt and s.playable),
                        None,
                    )
                    if chosen_sub_obj is None:
                        continue
                    opt_targets = chosen_sub_obj.targets

            hp_name = str(my_hp_dict.get("name") or "英雄技能")
            hp_text = str(my_hp_dict.get("text") or "")
            _, may_tgt, allow_fm, allow_fh, allow_em, allow_eh = _card_target_profile({**my_hp_dict, "type": "hero_power"})
            if opt_targets:
                may_tgt = True
                if not any((allow_fm, allow_fh, allow_em, allow_eh)):
                    allow_fm = allow_fh = allow_em = allow_eh = True
            needs_tgt = bool(opt_targets) or ("造成" in hp_text and "敌方英雄" not in hp_text)

            tid, explicit_tgt = _resolve_target_id(act_d, prefer_enemy=True)
            tname = ""
            if explicit_tgt:
                if tid <= 0:
                    continue
                if not may_tgt and not opt_targets:
                    if tid == opp_hero_id and allow_eh:
                        tid = 0
                    else:
                        continue
                else:
                    if matched_opt is not None and not state_unlocked_dynamically and opt_targets and tid not in opt_targets:
                        continue
                    if not _is_effect_target_legal(tid, True, allow_fm, allow_fh, allow_em, allow_eh):
                        continue
                    tname = _entity_name_for_id(tid)
            elif needs_tgt:
                cands = (
                    [x for x in opt_targets if _is_effect_target_legal(x, True, allow_fm, allow_fh, allow_em, allow_eh)]
                    if opt_targets
                    else ([opp_hero_id] if _is_effect_target_legal(opp_hero_id, True, allow_fm, allow_fh, allow_em, allow_eh) else [])
                )
                is_harmful_hp = "造成" in hp_text or "消灭" in hp_text or "deal " in hp_text.lower()
                if is_harmful_hp:
                    cands = [x for x in cands if x == opp_hero_id or x in opp_board_map]
                if not cands:
                    continue
                tid = cands[0]
                tname = _entity_name_for_id(tid)

            avail_mana -= hp_cost
            hp_used = True
            if "护甲" in hp_text or "全副武装" in hp_name or "铜墙铁壁" in hp_name:
                g = 4 if "铜墙铁壁" in hp_name else 2
                cur_armor += g
                if odyn_stacks > 0:
                    hero_innate_atk += g * odyn_stacks
                    state_unlocked_dynamically = True
            if "攻击力" in hp_text or "变形" in hp_name or "恶魔之爪" in hp_name:
                hero_innate_atk += 1
                state_unlocked_dynamically = True
            if "匕首" in hp_text and wep_dur == 0:
                wep_atk = 1
                wep_dur = 2
                state_unlocked_dynamically = True

            reobs = does_action_require_reobserve("HERO_POWER", my_hp_dict, state)
            if chosen_sub_obj is not None:
                sub_txt = f"{chosen_sub_obj.name} {chosen_sub_obj.text}"
                if any(kw in sub_txt for kw in ("抽", "发现", "探底", "随机")) or any(
                    kw in sub_txt.lower() for kw in ("draw", "discover", "dredge", "random")
                ):
                    reobs = True
            grounded.append(
                PlannedAction(
                    kind="HERO_POWER",
                    entity_id=my_hp_id,
                    option_index=matched_opt.option_index if matched_opt else None,
                    sub_option=sub_opt,
                    target_id=tid,
                    card_name=hp_name,
                    target_name=tname,
                    reason=reason,
                    requires_reobserve=reobs,
                )
            )
            if reobs and not is_deterministic_lethal:
                break
            continue

        # --- USE_LOCATION / TITAN_ABILITY / LAUNCH_STARSHIP ---
        if kind in ("USE_LOCATION", "TITAN_ABILITY", "LAUNCH_STARSHIP"):
            req_eid = safe_int(act_d.get("entity_id"), 0)
            b_ent = my_board_map.get(req_eid) if req_eid > 0 else None
            if b_ent is None:
                cname = str(act_d.get("card_name") or act_d.get("name") or "")
                b_ent = next(
                    (b for b in sim_my_board if b["_hp"] > 0 and (not cname or _fuzzy_name_match(cname, str(b.get("name") or "")))),
                    None,
                )
            if b_ent is None or b_ent["_hp"] <= 0:
                continue
            beid = b_ent["_eid"]
            matched_opt = _find_norm_option(beid, kind)
            if norm_opts is not None and (matched_opt is None or not matched_opt.playable):
                continue
            if kind == "USE_LOCATION" and (b_ent.get("kind") != "location" or b_ent["_loc_used"]):
                continue
            if kind == "LAUNCH_STARSHIP" and avail_mana < 5 and matched_opt is None:
                continue

            tid, explicit_tgt = _resolve_target_id(act_d, prefer_enemy=True)
            tname = ""
            opt_tlist = matched_opt.targets if matched_opt else []
            if matched_opt and matched_opt.sub_options:
                if sub_opt < 0:
                    if kind == "LAUNCH_STARSHIP":
                        first_sub = next(
                            (
                                s for s in matched_opt.sub_options
                                if s.playable and (s.card_id == "GDB_905" or s.card_id != "GDB_906")
                            ),
                            None,
                        )
                    else:
                        first_sub = next((s for s in matched_opt.sub_options if s.playable), None)
                    if first_sub is None:
                        continue
                    sub_opt = first_sub.sub_index
                    opt_tlist = first_sub.targets
                else:
                    chosen_sub = next((s for s in matched_opt.sub_options if s.sub_index == sub_opt and s.playable), None)
                    if chosen_sub is None:
                        continue
                    opt_tlist = chosen_sub.targets

            if explicit_tgt and tid > 0:
                if opt_tlist and tid not in opt_tlist:
                    continue
                if not _is_effect_target_legal(tid, False, True, True, True, True):
                    continue
                tname = _entity_name_for_id(tid)
            elif len(opt_tlist) == 1:
                tid = opt_tlist[0]
                tname = _entity_name_for_id(tid)

            b_ent["_loc_used"] = True
            reobs = does_action_require_reobserve(kind, b_ent, state)
            grounded.append(
                PlannedAction(
                    kind=kind,
                    entity_id=beid,
                    option_index=matched_opt.option_index if matched_opt else None,
                    sub_option=max(0, sub_opt) if kind == "TITAN_ABILITY" else sub_opt,
                    target_id=tid,
                    card_name=str(b_ent.get("name") or ""),
                    target_name=tname,
                    reason=reason,
                    requires_reobserve=reobs,
                )
            )
            if reobs:
                break
            continue

        # --- ATTACK ---
        if kind == "ATTACK":
            req_eid = safe_int(act_d.get("entity_id"), 0)
            if req_eid < 0:
                if grounded:
                    grounded[-1].requires_reobserve = True
                break
            is_hero_att = False
            att_ent: dict[str, Any] | None = None

            if req_eid == my_hero_id:
                is_hero_att = True
            elif req_eid in my_board_map:
                att_ent = my_board_map[req_eid]
            elif act_d.get("board_slot") is not None:
                bs = safe_int(act_d.get("board_slot"), 0) - 1
                if 0 <= bs < len(sim_my_board):
                    att_ent = sim_my_board[bs]
            else:
                aname = str(act_d.get("card_name") or act_d.get("name") or "")
                if aname and _fuzzy_name_match(aname, str(my_hero.get("name") or "")):
                    is_hero_att = True
                elif aname:
                    att_ent = next(
                        (b for b in sim_my_board if b["_hp"] > 0 and b["_swings"] > 0 and _fuzzy_name_match(aname, str(b.get("name") or ""))),
                        None,
                    )

            if is_hero_att:
                cur_h_max = max(hero_innate_max_sw, wep_max_sw if wep_dur > 0 else 1)
                cur_h_atk = hero_innate_atk + (wep_atk if wep_dur > 0 else 0)
                if "Frozen" in hero_tags or cur_h_atk <= 0 or hero_swings_used >= cur_h_max:
                    continue
                aeid = my_hero_id
                aname_str = str(my_hero.get("name") or "MyHero")
                can_hit_face = True
                att_dmg = cur_h_atk
                att_pois = False
            else:
                if att_ent is None or att_ent["_hp"] <= 0 or att_ent["_atk"] <= 0 or att_ent["_swings"] <= 0:
                    continue
                aeid = att_ent["_eid"]
                aname_str = str(att_ent.get("name") or "")
                can_hit_face = bool(att_ent["_can_face"])
                att_dmg = att_ent["_atk"]
                att_pois = "Poisonous" in att_ent["_tags"]

            matched_opt = _find_norm_option(aeid, "ATTACK")
            if norm_opts is not None and not state_unlocked_dynamically:
                if (
                    matched_opt is None
                    or not matched_opt.playable
                    or bool(matched_opt.sub_options)
                    or matched_opt.semantic_kind not in ("", "ATTACK")
                ):
                    continue

            active_taunt_ids = {
                e["_eid"] for e in sim_opp_board if e["_hp"] > 0 and is_active_taunt(e["_tags"])
            }
            tid, explicit_tgt = _resolve_target_id(act_d, prefer_enemy=True)
            if not explicit_tgt:
                # Repair missing attack target ONLY if unambiguous (lone Taunt, or no Taunts & can_hit_face)
                if len(active_taunt_ids) == 1:
                    tid = next(iter(active_taunt_ids))
                elif not active_taunt_ids and can_hit_face and "Immune" not in opp_hero_tags and "Stealth" not in opp_hero_tags:
                    tid = opp_hero_id
                else:
                    continue

            # Enforce strict combat targeting laws
            if matched_opt is not None and not state_unlocked_dynamically and matched_opt.targets:
                if tid not in matched_opt.targets:
                    continue

            if tid == opp_hero_id:
                if active_taunt_ids or not can_hit_face or "Immune" in opp_hero_tags or "Stealth" in opp_hero_tags:
                    continue
            elif tid in opp_board_map:
                em = opp_board_map[tid]
                if em["_hp"] <= 0 or em.get("kind") == "location" or "Location" in em["_tags"]:
                    continue
                if any(blk in em["_tags"] for blk in ("Stealth", "Immune", "Dormant", "Untouchable")):
                    continue
                if active_taunt_ids and tid not in active_taunt_ids:
                    continue
            else:
                continue

            tname = _entity_name_for_id(tid)
            reobs = does_action_require_reobserve("ATTACK", my_hero if is_hero_att else att_ent, state)

            # Advance combat state (weapon durability coupling & Taunt clearing)
            if is_hero_att:
                hero_swings_used += 1
                if wep_dur > 0:
                    wep_dur -= 1
                    if wep_dur == 0:
                        wep_atk = 0
                        wep_max_sw = 1
            elif att_ent is not None:
                att_ent["_swings"] -= 1

            if tid in opp_board_map:
                em = opp_board_map[tid]
                if not is_hero_att and att_ent is not None and em["_atk"] > 0:
                    if "Divine Shield" in att_ent["_tags"]:
                        att_ent["_tags"].discard("Divine Shield")
                    else:
                        att_ent["_hp"] -= 999 if "Poisonous" in em["_tags"] else em["_atk"]
                if "Divine Shield" in em["_tags"]:
                    em["_tags"].discard("Divine Shield")
                else:
                    em["_hp"] = 0 if att_pois else (em["_hp"] - att_dmg)
                    if em["_hp"] <= 0:
                        if "Reborn" in em["_tags"]:
                            em["_tags"].discard("Reborn")
                            em["_hp"] = 1
                            if em["_base_taunt"]:
                                em["_tags"].add("Taunt")
                            if em["_base_ds"]:
                                em["_tags"].add("Divine Shield")
                        else:
                            em["_hp"] = 0
                            state_unlocked_dynamically = True

            grounded.append(
                PlannedAction(
                    kind="ATTACK",
                    entity_id=aeid,
                    option_index=matched_opt.option_index if matched_opt else None,
                    target_id=tid,
                    card_name=aname_str,
                    target_name=tname,
                    reason=reason,
                    requires_reobserve=reobs,
                )
            )
            if reobs and not is_deterministic_lethal:
                break

    # Append END_TURN iff this is a non-reobserving terminal sequence and server permits END_TURN
    any_reobserve = any(a.requires_reobserve for a in grounded)
    can_append_end_turn = can_end_turn_opt is not False
    if not any_reobserve and can_append_end_turn and (grounded or explicit_end_turn_seen or norm_opts is not None or phase == "play"):
        grounded.append(
            PlannedAction(
                kind="END_TURN",
                option_index=end_turn_opt_idx if end_turn_opt_idx is not None else 0,
                reason="本轮无需重观测动作已全部规划完毕",
                requires_reobserve=False,
            )
        )

    return grounded


# ---------------------------------------------------------------------------
# Autonomous Grandmaster Heuristic Engine
# ---------------------------------------------------------------------------


def heuristic_mulligan(state: dict[str, Any], playbook: Any | None = None) -> TurnDecisionPlan:
    """
    Autonomous Mulligan player:
      - Keeps 1-3 cost proactive curve plays, ramp/draw engines, and anti-aggro AoE vs aggro classes.
      - Tosses clunky high-cost or purely situational reactive cards.
      - NEVER tries to toss the Coin!
    """
    my_hand = state.get("my_hand") or []
    is_first = bool(state.get("is_first_player", True))
    opp_class = str((state.get("opp_hero") or {}).get("name") or "Unknown")
    my_class = str((state.get("my_hero") or {}).get("name") or "Unknown")

    pb_guide = str(getattr(playbook, "mulligan_guide", "") or "")
    pb_matchup = (
        playbook.get_matchup_tip(opp_class)
        if playbook is not None and hasattr(playbook, "get_matchup_tip")
        else ""
    )
    vs_aggro = opp_class in _AGGRO_CLASSES or any(k in pb_matchup for k in ("快攻", "抢血", "暗牧", "铺场"))

    has_early_drop = any(
        not bool(c.get("is_coin"))
        and safe_int(c.get("cost"), 99) in (1, 2)
        and str(c.get("type") or "").lower() in ("minion", "weapon", "location")
        for c in my_hand
    )

    keep_ids: list[int] = []
    kept_names: list[str] = []
    tossed_names: list[str] = []

    for idx, card in enumerate(my_hand):
        eid = resolve_entity_id(card, 2001 + idx)
        cid = str(card.get("card_id") or "")
        name = str(card.get("name") or cid)
        cost = safe_int(card.get("cost"), 0)
        ctype = str(card.get("type") or "").lower()
        text = str(card.get("text") or "")
        is_coin = bool(card.get("is_coin")) or cid in _COIN_CIDS or name in ("幸运币", "The Coin")

        if is_coin:
            keep_ids.append(eid)
            continue

        # Check explicit playbook recommendation
        pb_force_keep = bool(name and name in pb_guide and f"{name}：不留" not in pb_guide and f"换掉{name}" not in pb_guide)

        # Situational dead cards early
        is_situational_dead = (
            any(kw in text for kw in ("消灭一个受伤", "复活", "等同于你的护甲值"))
            or cid in ("CS2_103", "CS2_011", "CS2_046", "TTN_811", "SC_758", "TOY_907")
            or ("使一个友方随从获得+" in text and not has_early_drop)
        )

        is_ramp_or_draw = (
            cost <= 3
            and any(kw in text for kw in ("空的法力水晶", "法力水晶", "抽一张", "抽两张", "发现", "探底", "Draw", "Discover"))
            and "亡语" not in text[:4]
        )
        is_proactive_body = cost <= (3 if (not is_first or has_early_drop) else 2) and ctype in ("minion", "weapon", "location")
        if cost == 3 and ctype in ("minion", "weapon", "location") and is_first and not is_situational_dead:
            # Solid 3-cost curve play is still worth keeping if decent stats/weapon
            if ctype in ("weapon", "location") or (safe_int(card.get("atk"), 0) + safe_int(card.get("hp"), 0)) >= 6:
                is_proactive_body = True

        is_anti_aggro_tool = vs_aggro and (
            (cost <= 3 and ("造成" in text and "点伤害" in text))
            or (cost <= 4 and ("对所有" in text or "所有随从" in text or "to all" in text.lower()))
        )

        should_keep = (not is_situational_dead) and (
            pb_force_keep or is_proactive_body or is_ramp_or_draw or is_anti_aggro_tool
        )

        if should_keep:
            keep_ids.append(eid)
            kept_names.append(name)
        else:
            tossed_names.append(name)

    order_zh = "先手" if is_first else "后手（保留幸运币）"
    pace_zh = "优先防快攻护脸控场" if vs_aggro else "按费拍怪与过牌展开节奏"
    keep_str = "、".join(kept_names) if kept_names else "无（全换找低费曲线）"
    toss_str = "、".join(tossed_names) if tossed_names else "无（全留）"

    summary = f"{order_zh}对阵 {opp_class}：保留[{keep_str}]，替换[{toss_str}]。"
    plan_txt = f"我方 {my_class} {order_zh}迎战 {opp_class}，前期{pace_zh}，稳固1-3费曲线过渡至核心赢点。"

    return TurnDecisionPlan(
        match_plan_update=plan_txt,
        opponent_read=f"对手职业为 {opp_class}，{'警惕前期抢血铺场' if vs_aggro else '注意中后期资源与核心节奏点'}。",
        coach_summary=summary,
        actions=[
            PlannedAction(
                kind="MULLIGAN",
                keep_entity_ids=keep_ids,
                reason=summary,
                requires_reobserve=False,
            )
        ],
        source="heuristic",
    )


def heuristic_choice(state: dict[str, Any], playbook: Any | None = None) -> TurnDecisionPlan:
    """
    Autonomous modal choice (Discover / Dredge / E.T.C. / Titan / Starship Launch) scorer.
    Handles Starship Launch (`GDB_905`) vs Abort (`GDB_906`) explicitly.
    """
    norm_choice = _normalize_active_choice(state.get("active_choice"), state)
    if norm_choice is None:
        return TurnDecisionPlan(coach_summary="当前无待处理抉择项", actions=[], source="heuristic")
    if norm_choice["choice_type"] == "MULLIGAN":
        return heuristic_mulligan(state, playbook=playbook)

    items = norm_choice["items"]
    my_hero = state.get("my_hero") or {}
    opp_hero = state.get("opp_hero") or {}
    my_hand = state.get("my_hand") or []
    avail_mana = safe_int(my_hero.get("mana"), 0)
    max_mana = safe_int(my_hero.get("max_mana"), avail_mana)
    opp_eff_hp = safe_int(opp_hero.get("hp"), 30) + safe_int(opp_hero.get("armor"), 0)
    my_eff_hp = safe_int(my_hero.get("hp"), 30) + safe_int(my_hero.get("armor"), 0)
    opp_board_atk = sum(safe_int(m.get("atk"), 0) for m in (state.get("opp_board") or []))

    # Special Handler: Starship Launch (GDB_905) vs Abort (GDB_906)
    cids_in_choice = {it["card_id"] for it in items}
    if "GDB_905" in cids_in_choice or "GDB_906" in cids_in_choice:
        launch_item = next((it for it in items if it["card_id"] == "GDB_905" or "发射" in it["name"]), None)
        abort_item = next((it for it in items if it["card_id"] == "GDB_906" or "终止" in it["name"]), None)
        has_playable_warp_drive = any(
            (str(c.get("card_id") or "") == "GDB_474" or "折跃驱动器" in str(c.get("name") or ""))
            and safe_int(c.get("cost"), 99) <= avail_mana
            for c in my_hand
        )
        launch_cost = safe_int(launch_item.get("cost"), 5) if launch_item else 5
        should_launch = (
            launch_item is not None
            and avail_mana >= launch_cost
            and not has_playable_warp_drive
        )
        chosen = launch_item if should_launch else (abort_item or items[0])
        reason = (
            "费用充足且无待打折跃驱动器，立即发射星舰返场施压"
            if should_launch
            else "保留星舰继续构筑（或先打折跃驱动器吃减费），选择终止发射"
        )
        return TurnDecisionPlan(
            coach_summary=f"星舰发射确认：选择「{chosen['name']}」",
            actions=[
                PlannedAction(
                    kind="CHOOSE_ENTITY",
                    entity_id=chosen["entity_id"],
                    choice_index=chosen["choice_index"],
                    card_name=chosen["name"],
                    reason=reason,
                    requires_reobserve=True,
                )
            ],
            source="heuristic",
        )

    pb_text = (
        f"{getattr(playbook, 'core_strategy', '')} {getattr(playbook, 'card_list_md', '')}"
        if playbook is not None
        else ""
    )
    odyn_active = any(str(a.get("card_id") or "") == "TTN_811e" for a in (my_hero.get("auras") or []))
    in_danger = my_eff_hp <= 14 or opp_board_atk >= 8

    best_item = items[0]
    best_score = -10_000.0
    best_reason = ""

    for it in items:
        cost = safe_int(it.get("cost"), 0)
        txt = str(it.get("text") or "")
        low = txt.lower()
        name = str(it.get("name") or "")
        atk = safe_int(it.get("atk"), 0)
        hp = safe_int(it.get("hp"), 0)

        score = 0.0
        reasons: list[str] = []

        # 1. Immediate lethal burn / charge check
        dm = re.search(r"造成\s*(\d+)\s*点伤害", txt)
        dmg_val = int(dm.group(1)) if (dm and "随从" not in txt) else 0
        if cost <= avail_mana and dmg_val >= opp_eff_hp and opp_eff_hp > 0:
            score += 500.0
            reasons.append("直接斩杀")

        # 2. Curve fit (playable right now vs smooth next turn)
        if cost <= avail_mana:
            score += 28.0 + min(cost, 6) * 2.5
            reasons.append("本回合可立即打出")
        elif cost == min(10, max_mana + 1):
            score += 18.0
            reasons.append("契合下回合曲线")
        elif cost > max_mana + 3:
            score -= (cost - max_mana) * 4.0

        # 3. Survival / Removal need
        if in_danger:
            if cost <= avail_mana and any(k in txt for k in ("对所有", "消灭", "嘲讽", "护甲", "恢复", "吸血", "冻结", "Taunt", "Lifesteal", "Armor")):
                score += 55.0
                reasons.append("急需解场/护脸苟活")

        # 4. Archetype synergy & card quality
        if odyn_active and ("护甲" in txt or "Armor" in low):
            score += 45.0
            reasons.append("配合奥丁叠甲转攻")
        if name and name in pb_text:
            score += 15.0
            reasons.append("契合本套牌核心体系")
        if any(k in txt for k in ("发现", "抽", "泰坦", "圣盾", "突袭", "复生", "Discover", "Draw")):
            score += 12.0
        if atk + hp > 0 and cost > 0:
            score += (atk + hp - cost * 2) * 2.0

        if score > best_score:
            best_score = score
            best_item = it
            best_reason = "，".join(reasons[:2]) or "综合费用曲线与单卡质量最优"

    return TurnDecisionPlan(
        coach_summary=f"抉择/发现最优项：「{best_item['name']}」（{best_reason}）",
        actions=[
            PlannedAction(
                kind="CHOOSE_ENTITY",
                entity_id=best_item["entity_id"],
                choice_index=best_item["choice_index"],
                card_name=best_item["name"],
                reason=best_reason,
                requires_reobserve=True,
            )
        ],
        source="heuristic",
    )


def heuristic_turn_plan(
    state: dict[str, Any],
    tactical: TacticalReport | None = None,
    playbook: Any | None = None,
) -> TurnDecisionPlan:
    """
    Complete Autonomous Grandmaster Heuristic Turn Planner:
      1. Exact deterministic lethal from `solver` (`source="lethal_solver"`).
      2. Secret probing with cheapest token/minion/spell when enemy has active Secrets (`requires_reobserve=True`).
      3. Information-first cheap draw/discover/location (preserving 0-armor Safety Goggles first!) (`requires_reobserve=True`).
      4. Anti-lethal survival clears / Taunt / Armor / Heal when `danger_level` is elevated.
      5. Favorable value trades + mana-efficient tempo development + Hero Power weave + face attacks + `END_TURN`.
    """
    if str(state.get("phase") or "").lower() == "mulligan":
        return heuristic_mulligan(state, playbook=playbook)
    if _normalize_active_choice(state.get("active_choice"), state) is not None:
        return heuristic_choice(state, playbook=playbook)

    tactical = tactical or analyze_tactics(state)

    # 1. Immediate Deterministic Lethal (skip blind auto-lethal if lethal-blocking Secrets are active)
    _LETHAL_BLOCKING_SECRETS = frozenset({
        "EX1_295", "CORE_EX1_295",  # Ice Block
        "EX1_289", "CORE_EX1_289",  # Ice Barrier
        "EX1_287", "CORE_EX1_287",  # Counterspell
        "MAW_006",                  # Objection!
        "EX1_594",                  # Vaporize
        "EX1_130",                  # Noble Sacrifice
        "EX1_610", "CORE_EX1_610",  # Explosive Trap
        "EX1_611", "CORE_EX1_611",  # Freezing Trap
        "LOOT_214",                 # Evasion
    })
    lethal_blocked_by_secret = any(
        any(
            isinstance(c, dict)
            and (
                str(c.get("card_id") or "") in _LETHAL_BLOCKING_SECRETS
                or any(kw in str(c.get("name") or "") for kw in ("寒冰屏障", "寒冰护体", "蒸发", "崇高牺牲", "闪避"))
            )
            for c in (sec.get("candidates") or [])
        )
        for sec in (state.get("secret_analysis") or [])
    )
    if tactical.has_lethal and tactical.lethal_steps and not lethal_blocked_by_secret:
        grounded_lethal = validate_and_ground_actions(tactical.lethal_steps, state, tactical=tactical)
        if any(a.kind != "END_TURN" for a in grounded_lethal):
            return TurnDecisionPlan(
                opponent_read=f"敌方有效生命 {tactical.opp_effective_hp}，已进入我方确定斩杀线！",
                coach_summary=f"发现确定性斩杀（总伤害 {tactical.lethal_damage} >= {tactical.opp_effective_hp}），立即精准执行斩杀！",
                actions=grounded_lethal,
                source="lethal_solver",
            )

    my_hero = state.get("my_hero") or {}
    opp_hero = state.get("opp_hero") or {}
    my_hand = list(state.get("my_hand") or [])
    my_board = list(state.get("my_board") or [])
    opp_board = list(state.get("opp_board") or [])

    my_hero_id = resolve_entity_id(my_hero, 1001)
    opp_hero_id = resolve_entity_id(opp_hero, 1002)
    avail_mana = max(0, safe_int(my_hero.get("mana"), 0))
    cur_armor = max(0, safe_int(my_hero.get("armor"), 0))
    opp_secrets = (opp_hero.get("secrets") or []) or (opp_hero.get("secret_details") or [])

    raw_plan: list[dict[str, Any]] = []
    in_urgent_danger = tactical.danger_level in ("DEAD_ON_BOARD", "WITHIN_META_BURST", "LETHAL_IF_TAUNT_SILENCED")

    norm_opts_h = _normalize_legal_options(state.get("legal_options"))
    attackable_opt_eids: set[int] | None = None
    if norm_opts_h is not None:
        attackable_opt_eids = {
            o.entity_id
            for o in norm_opts_h[0]
            if o.playable
            and o.entity_id > 0
            and not o.sub_options
            and o.semantic_kind in ("", "ATTACK")
        }

    # 2. Secret Probing First (when enemy has active Secrets -> probe with lowest-value action and re-observe!)
    if opp_secrets:
        # 2a. Probe combat secrets (Freezing / Explosive / Noble Sacrifice) with smallest ready attacker first
        ready_probe_minions = [
            (safe_int(m.get("atk"), 0), resolve_entity_id(m, 3001 + i), m)
            for i, m in enumerate(my_board)
            if m.get("kind", "minion") == "minion"
            and safe_int(m.get("atk"), 0) > 0
            and "Exhausted" not in (m.get("tags") or [])
            and "Frozen" not in (m.get("tags") or [])
            and "Dormant" not in (m.get("tags") or [])
            and (m.get("attack_budget") is None or safe_int(m.get("attack_budget"), 0) > 0)
            and (attackable_opt_eids is None or resolve_entity_id(m, 3001 + i) in attackable_opt_eids)
        ]
        active_opp_taunts = [
            (resolve_entity_id(e, 4001 + j), e)
            for j, e in enumerate(opp_board)
            if e.get("kind", "minion") == "minion" and is_active_taunt(e.get("tags") or [])
        ]
        if ready_probe_minions:
            ready_probe_minions.sort(key=lambda x: x[0])
            _, probe_eid, probe_m = ready_probe_minions[0]
            can_face = probe_m.get("can_attack_face", not bool(probe_m.get("rush_restricted", False)))
            if active_opp_taunts:
                tgt_id = active_opp_taunts[0][0]
            elif can_face:
                tgt_id = opp_hero_id
            elif opp_board:
                tgt_id = resolve_entity_id(opp_board[0], 4001)
            else:
                tgt_id = 0
            if tgt_id > 0:
                probe_grounded = validate_and_ground_actions(
                    [{"kind": "ATTACK", "entity_id": probe_eid, "target_id": tgt_id, "reason": "先用最小攻击频率试探敌方奥秘"}],
                    state,
                    tactical=tactical,
                )
                if probe_grounded and probe_grounded[0].kind == "ATTACK":
                    return TurnDecisionPlan(
                        opponent_read="敌方头顶挂有未知奥秘，需防冰冻/爆炸/崇高牺牲。",
                        coach_summary="奥秘试探优先：先派最低攻随从进攻探明奥秘并重观测。",
                        actions=probe_grounded,
                        source="heuristic",
                    )

        # 2b. Probe Counterspell / Objection! with cheapest disposable card in hand
        cheap_cards = [
            (safe_int(c.get("cost"), 0), resolve_entity_id(c, 2001 + i), c)
            for i, c in enumerate(my_hand)
            if safe_int(c.get("cost"), 99) <= avail_mana
            and not bool(c.get("is_coin"))
            and str(c.get("card_id") or "") not in _COIN_CIDS
        ]
        if cheap_cards:
            cheap_cards.sort(key=lambda x: x[0])
            _, ceid, ccard = cheap_cards[0]
            probe_grounded = validate_and_ground_actions(
                [{"kind": "PLAY_CARD", "entity_id": ceid, "reason": "先用最低费卡牌试探法反/异议/爆炸符文"}],
                state,
                tactical=tactical,
            )
            if probe_grounded and probe_grounded[0].kind == "PLAY_CARD":
                return TurnDecisionPlan(
                    opponent_read="敌方挂有奥秘，严防核心高费牌撞上法术反制或异议。",
                    coach_summary=f"奥秘试探优先：先打出低费「{ccard.get('name')}」探秘并重观测。",
                    actions=probe_grounded,
                    source="heuristic",
                )

    # Always preserve 0-mana Safety Goggles BEFORE any armor-gaining card!
    goggles_entry = next(
        (
            (resolve_entity_id(c, 2001 + i), c)
            for i, c in enumerate(my_hand)
            if (str(c.get("card_id") or "") == "TOY_907" or "安全护目镜" in str(c.get("name") or ""))
            and cur_armor == 0
        ),
        None,
    )
    if goggles_entry is not None:
        raw_plan.append(
            {
                "kind": "PLAY_CARD",
                "entity_id": goggles_entry[0],
                "reason": "0护甲时优先0费打出安全护目镜",
            }
        )

    # 3. Information-First Plays (when hand is not near overdraw and not needing all mana for DEAD_ON_BOARD)
    if not tactical.overdraw_risk and tactical.danger_level != "DEAD_ON_BOARD":
        # 3a. Ready 0-mana Location on board that draws/discovers
        for i, b in enumerate(my_board):
            if b.get("kind") == "location" and "Cooldown" not in (b.get("tags") or []):
                btxt = str(b.get("text") or "")
                if any(k in btxt for k in ("抽", "发现", "探底", "Draw", "Discover", "Dredge")):
                    loc_plan = [*raw_plan, {"kind": "USE_LOCATION", "entity_id": resolve_entity_id(b, 3001 + i), "reason": "信息优先：先开地标过牌/发现再决策"}]
                    grounded_info = validate_and_ground_actions(loc_plan, state, tactical=tactical)
                    if any(a.requires_reobserve for a in grounded_info):
                        return TurnDecisionPlan(
                            coach_summary=f"信息优先：先激活地标「{b.get('name')}」获取新牌并重观测。",
                            actions=grounded_info,
                            source="heuristic",
                        )

        # 3b. Cheap playable draw / discover / Warp Drive in hand
        info_hand: list[tuple[int, int, dict[str, Any]]] = []
        for i, c in enumerate(my_hand):
            ceid = resolve_entity_id(c, 2001 + i)
            cost = safe_int(c.get("cost"), 99)
            if cost > avail_mana or (goggles_entry and ceid == goggles_entry[0]):
                continue
            cid = str(c.get("card_id") or "")
            if cid == "TTN_922":
                # Avoid blindly shuffling hand with Gear Shift before playing cards
                continue
            if does_action_require_reobserve("PLAY_CARD", c, state):
                # Prefer Warp Drive (GDB_474) and <= 3 mana pure draw/discover first
                prio_cost = -10 if cid == "GDB_474" else cost
                if cost <= max(3, avail_mana - 2) or len(my_hand) <= 3 or cid in ("GDB_474", "ETC_080"):
                    info_hand.append((prio_cost, ceid, c))

        if info_hand:
            info_hand.sort(key=lambda x: x[0])
            _, ieid, icard = info_hand[0]
            cand_info_plan = [*raw_plan, {"kind": "PLAY_CARD", "entity_id": ieid, "reason": "信息优先：先过牌/发现获取未知信息"}]
            grounded_info = validate_and_ground_actions(cand_info_plan, state, tactical=tactical)
            if any(a.requires_reobserve for a in grounded_info):
                return TurnDecisionPlan(
                    coach_summary=f"信息优先：先打出「{icard.get('name')}」检索/发现新资源，随后闭环重观测。",
                    actions=grounded_info,
                    source="heuristic",
                )

    # 4. Survival / Anti-Lethal Clears & Defensive Plays when Danger is Elevated
    sim_mana = avail_mana
    planned_hand_ids: set[int] = {goggles_entry[0]} if goggles_entry else set()

    if in_urgent_danger and opp_board:
        # Look for playable AOE or hard removal on biggest enemy threat
        biggest_enemy = max(
            ((j, e) for j, e in enumerate(opp_board) if e.get("kind", "minion") == "minion" and safe_int(e.get("hp"), 1) > 0),
            key=lambda kv: (safe_int(kv[1].get("atk"), 0), safe_int(kv[1].get("hp"), 0)),
            default=None,
        )
        for i, c in enumerate(my_hand):
            ceid = resolve_entity_id(c, 2001 + i)
            cost = safe_int(c.get("cost"), 99)
            if ceid in planned_hand_ids or cost > sim_mana:
                continue
            txt = str(c.get("text") or "")
            low = txt.lower()
            is_aoe = any(k in txt for k in ("对所有敌方", "对所有随从", "消灭所有", "乱斗", "清理污染")) or "all enemy minions" in low
            is_single_rem = biggest_enemy is not None and any(k in txt for k in ("消灭一个", "对一个随从造成", "对一个角色造成", "造成")) and "友方" not in txt
            if is_aoe and (len(opp_board) >= 2 or tactical.danger_level == "DEAD_ON_BOARD"):
                raw_plan.append({"kind": "PLAY_CARD", "entity_id": ceid, "reason": "高危防斩杀：优先交AOE清场护脸"})
                planned_hand_ids.add(ceid)
                sim_mana -= cost
                break
            if is_single_rem and biggest_enemy is not None and safe_int(biggest_enemy[1].get("atk"), 0) >= 4:
                beid = resolve_entity_id(biggest_enemy[1], 4001 + biggest_enemy[0])
                raw_plan.append(
                    {
                        "kind": "PLAY_CARD",
                        "entity_id": ceid,
                        "target_id": beid,
                        "reason": f"高危解场：优先处理敌方最高场攻威胁「{biggest_enemy[1].get('name')}」",
                    }
                )
                planned_hand_ids.add(ceid)
                sim_mana -= cost
                break

    # 5. Mana-Efficient Tempo / Defensive Board Development
    # Check if Coin unlocks a high-impact play costing `sim_mana + 1`
    coin_card = next(
        (
            (resolve_entity_id(c, 2001 + i), c)
            for i, c in enumerate(my_hand)
            if bool(c.get("is_coin")) or str(c.get("card_id") or "") in _COIN_CIDS or str(c.get("name") or "") == "幸运币"
        ),
        None,
    )
    bridge_target = next(
        (
            (resolve_entity_id(c, 2001 + i), c)
            for i, c in enumerate(my_hand)
            if resolve_entity_id(c, 2001 + i) not in planned_hand_ids
            and safe_int(c.get("cost"), 99) == sim_mana + 1
            and str(c.get("type") or "").lower() in ("minion", "weapon", "hero", "location")
        ),
        None,
    )
    if coin_card is not None and bridge_target is not None:
        raw_plan.append({"kind": "PLAY_CARD", "entity_id": coin_card[0], "reason": f"跳币衔接高节奏卡牌「{bridge_target[1].get('name')}」"})
        planned_hand_ids.add(coin_card[0])
        sim_mana += 1

    # Score remaining proactive / survival cards in hand
    scored_plays: list[tuple[float, int, dict[str, Any]]] = []
    for i, c in enumerate(my_hand):
        ceid = resolve_entity_id(c, 2001 + i)
        if ceid in planned_hand_ids or (coin_card and ceid == coin_card[0]):
            continue
        cost = safe_int(c.get("cost"), 99)
        if cost > sim_mana:
            continue
        ctype = str(c.get("type") or "").lower()
        txt = str(c.get("text") or "")
        tags = set(c.get("tags") or [])

        # Skip wasting reactive-only spells on empty enemy boards or overwriting an active strong weapon before swinging
        if ctype == "spell" and any(k in txt for k in ("消灭一个", "对所有随从", "沉默一个")) and not opp_board:
            continue
        if ctype == "weapon" and my_hero.get("weapon") and safe_int(my_hero["weapon"].get("durability"), 0) > 1:
            continue

        val = float(cost) * 10.0
        if in_urgent_danger and ("Taunt" in tags or any(k in txt for k in ("嘲讽", "护甲", "恢复", "吸血", "Taunt", "Armor", "Lifesteal"))):
            val += 60.0
        if ctype in ("minion", "location", "hero"):
            val += 20.0 + safe_int(c.get("atk"), 0) * 2.0 + safe_int(c.get("hp"), 0) * 1.5
        elif ctype == "weapon":
            val += 18.0
        elif ctype == "spell" and ("+" in txt and my_board):
            val += 16.0
        scored_plays.append((val, ceid, c))

    scored_plays.sort(key=lambda x: x[0], reverse=True)
    sim_board_cnt = len(my_board)
    for _, ceid, ccard in scored_plays:
        cost = safe_int(ccard.get("cost"), 0)
        ctype = str(ccard.get("type") or "").lower()
        if cost > sim_mana:
            continue
        if ctype in ("minion", "location") and sim_board_cnt >= 7:
            continue
        sim_mana -= cost
        if ctype in ("minion", "location"):
            sim_board_cnt += 1
        planned_hand_ids.add(ceid)
        raw_plan.append(
            {
                "kind": "PLAY_CARD",
                "entity_id": ceid,
                "reason": "高危构筑防线护脸" if in_urgent_danger else "最大化法力水晶节奏站场",
            }
        )

    # 6. Hero Power Weave with Leftover Mana
    hp_dict = my_hero.get("hero_power")
    if hp_dict and not bool(hp_dict.get("exhausted", False)) and sim_mana >= safe_int(hp_dict.get("cost"), 2):
        hp_txt = str(hp_dict.get("text") or "")
        hp_nm = str(hp_dict.get("name") or "")
        # Avoid Rogue dagger overwrite if holding a better weapon
        skip_dagger = ("匕首" in hp_txt or "匕首" in hp_nm) and my_hero.get("weapon") and safe_int(my_hero["weapon"].get("atk"), 0) > 1
        if not skip_dagger:
            raw_plan.append(
                {
                    "kind": "HERO_POWER",
                    "entity_id": resolve_entity_id(hp_dict, 1003),
                    "reason": "穿插英雄技能补满剩余费用价值",
                }
            )

    # 7. Favorable Value Trades / Anti-Lethal Clears + Remaining Face Attacks
    # Simulate attacks using board + newly played Rush/Charge minions
    used_opp_hp: dict[int, int] = {
        resolve_entity_id(e, 4001 + j): safe_int(e.get("hp"), 1)
        for j, e in enumerate(opp_board)
        if e.get("kind", "minion") == "minion" and safe_int(e.get("hp"), 1) > 0
    }
    opp_info: dict[int, dict[str, Any]] = {
        resolve_entity_id(e, 4001 + j): e
        for j, e in enumerate(opp_board)
        if e.get("kind", "minion") == "minion" and safe_int(e.get("hp"), 1) > 0
    }

    ready_attackers: list[tuple[int, int, int, bool, set[str], str]] = []
    for i, m in enumerate(my_board):
        if m.get("kind", "minion") != "minion":
            continue
        meid = resolve_entity_id(m, 3001 + i)
        if attackable_opt_eids is not None and meid not in attackable_opt_eids:
            continue
        tags = set(m.get("tags") or [])
        atk = safe_int(m.get("atk"), 0)
        hp = safe_int(m.get("hp"), 1)
        if atk <= 0 or hp <= 0 or any(t in tags for t in ("Frozen", "Dormant", "Can't Attack", "Untouchable")):
            continue
        if m.get("attack_budget") is not None and safe_int(m.get("attack_budget"), 0) <= 0:
            continue
        if m.get("attack_budget") is None and "Exhausted" in tags and "Charge" not in tags:
            continue
        swings = safe_int(m.get("attack_budget"), 2 if "Windfury" in tags else 1)
        can_f = bool(m.get("can_attack_face", not bool(m.get("rush_restricted", False))))
        for _ in range(max(1, swings)):
            ready_attackers.append((meid, atk, hp, can_f, tags, str(m.get("name") or "")))

    # Order attackers: Rush-restricted first (for trading), then 1-atk pings if Bulwark, then ascending atk
    opp_has_bulwark = is_bulwark_weapon(opp_hero.get("weapon"))
    ready_attackers.sort(key=lambda x: (0 if not x[3] else 1, x[1] if opp_has_bulwark else -x[1]))

    for aeid, a_atk, a_hp, a_can_face, a_tags, _ in ready_attackers:
        live_taunts = [
            oid for oid, rem_hp in used_opp_hp.items()
            if rem_hp > 0 and is_active_taunt(opp_info[oid].get("tags") or [])
        ]
        chosen_tid = 0
        trade_reason = ""

        if live_taunts:
            # Must clear active Taunt first
            chosen_tid = live_taunts[0]
            trade_reason = "优先清理敌方嘲讽随从"
        else:
            # Check favorable value trade or urgent anti-lethal clear or Rush-only trade
            targetable_opps = [
                oid for oid, rem_hp in used_opp_hp.items()
                if rem_hp > 0
                and not any(blk in (opp_info[oid].get("tags") or []) for blk in ("Stealth", "Immune", "Dormant", "Untouchable"))
            ]
            best_trade: tuple[int, int, str] | None = None
            for oid in targetable_opps:
                oe = opp_info[oid]
                o_atk = safe_int(oe.get("atk"), 0)
                o_hp = used_opp_hp[oid]
                o_tags = set(oe.get("tags") or [])
                kills = ("Divine Shield" not in o_tags) and ("Poisonous" in a_tags or a_atk >= o_hp)
                survives = ("Divine Shield" in a_tags) or ("Poisonous" not in o_tags and a_hp > o_atk)
                must_kill = safe_int(oe.get("spell_power"), 0) > 0 or "Windfury" in o_tags or in_urgent_danger

                t_score = 0
                t_rsn = ""
                if not a_can_face:
                    t_score = 100 + (50 if kills else 0) + o_atk * 5
                    t_rsn = "突袭随从解场赚取节奏"
                elif kills and survives and o_atk >= 2:
                    t_score = 90 + o_atk * 5
                    t_rsn = "优势白吃敌方随从"
                elif kills and (must_kill or o_atk > a_atk + 1):
                    t_score = 80 + o_atk * 4
                    t_rsn = "高危解场处理敌方核心威胁"

                if t_score > 0 and (best_trade is None or t_score > best_trade[0]):
                    best_trade = (t_score, oid, t_rsn)

            if best_trade is not None:
                _, chosen_tid, trade_reason = best_trade
            elif a_can_face:
                chosen_tid = opp_hero_id
                trade_reason = "场面安全推进打脸抢血"

        if chosen_tid > 0:
            if chosen_tid in used_opp_hp:
                o_tags_mut = list(opp_info[chosen_tid].get("tags") or [])
                if "Divine Shield" in o_tags_mut:
                    o_tags_mut.remove("Divine Shield")
                    opp_info[chosen_tid] = {**opp_info[chosen_tid], "tags": o_tags_mut}
                else:
                    used_opp_hp[chosen_tid] -= 999 if "Poisonous" in a_tags else a_atk
                    if used_opp_hp[chosen_tid] <= 0 and "Reborn" in o_tags_mut:
                        o_tags_mut.remove("Reborn")
                        opp_info[chosen_tid] = {**opp_info[chosen_tid], "tags": o_tags_mut}
                        used_opp_hp[chosen_tid] = 1
            raw_plan.append({"kind": "ATTACK", "entity_id": aeid, "target_id": chosen_tid, "reason": trade_reason})

    # Hero attack if weapon/atk available
    wep = my_hero.get("weapon")
    cur_h_atk = safe_int(my_hero.get("atk"), 0) + (safe_int(wep.get("atk"), 0) if wep and safe_int(my_hero.get("atk"), 0) == 0 else 0)
    if cur_h_atk > 0 and "Frozen" not in (my_hero.get("tags") or []):
        live_taunts_h = [
            oid for oid, rem_hp in used_opp_hp.items()
            if rem_hp > 0 and is_active_taunt(opp_info[oid].get("tags") or [])
        ]
        if live_taunts_h and safe_int(my_hero.get("hp"), 30) > safe_int(opp_info[live_taunts_h[0]].get("atk"), 0):
            raw_plan.append({"kind": "ATTACK", "entity_id": my_hero_id, "target_id": live_taunts_h[0], "reason": "英雄提刀补刀嘲讽"})
        elif not live_taunts_h:
            raw_plan.append({"kind": "ATTACK", "entity_id": my_hero_id, "target_id": opp_hero_id, "reason": "英雄攻击压低敌方血线"})

    grounded = validate_and_ground_actions(raw_plan, state, tactical=tactical)
    summary = (
        f"生存防斩杀优先（当前警报: {tactical.danger_level}），稳住场面与血线。"
        if in_urgent_danger
        else f"按费展开场面并优化优势交换，当前对脸推进潜力 {tactical.max_face_damage} 点。"
    )
    return TurnDecisionPlan(
        opponent_read=f"敌方下回合过墙预计伤害 {tactical.enemy_post_taunt_damage}（职业爆发估算 +{tactical.enemy_burst_estimate}）。",
        coach_summary=summary,
        actions=grounded,
        source="heuristic",
    )


def build_llm_verified_plan(
    llm_json: dict[str, Any],
    state: dict[str, Any],
    tactical: TacticalReport | None = None,
    playbook: Any | None = None,
) -> TurnDecisionPlan:
    """
    Ground structured LLM JSON output through `validate_and_ground_actions`,
    falling back seamlessly to the autonomous heuristic engine if no valid actions survive.
    """
    tactical = tactical or analyze_tactics(state)
    raw_acts = llm_json.get("actions")
    if isinstance(raw_acts, list) and raw_acts:
        grounded = validate_and_ground_actions(raw_acts, state, tactical=tactical)
        if grounded and not (len(grounded) == 1 and grounded[0].kind == "END_TURN" and len(raw_acts) > 1):
            return TurnDecisionPlan(
                match_plan_update=str(llm_json.get("match_plan_update") or ""),
                opponent_read=str(llm_json.get("opponent_read") or ""),
                coach_summary=str(llm_json.get("coach_summary") or ""),
                actions=grounded,
                source="llm_verified",
            )
    return heuristic_turn_plan(state, tactical=tactical, playbook=playbook)
