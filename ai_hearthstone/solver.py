"""Deterministic Grandmaster Combat, Lethal, Anti-Lethal & Sequencing Engine (< 5 ms)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import re
import time
from typing import Any

MAX_NODES = 4000
_SOLVER_TIME_BUDGET_SEC = 0.0042  # Hard safety guard well inside < 5 ms budget

# Pre-compiled regexes for fast Chinese / English card effect parsing
_DMG_ZH_RE = re.compile(r"造成\s*d?(\d+)(?:\(原(\d+)\))?\s*点伤害")
_DMG_EN_RE = re.compile(r"[Dd]eal\s+(\d+)(?:\(base\s*(\d+)\))?\s+damage")
_ARMOR_ZH_RE = re.compile(r"(?:获得|\+)\s*d?(\d+)\s*点?护甲")
_ARMOR_EN_RE = re.compile(r"[Gg]ain\s+(\d+)\s+[Aa]rmor")
_HERO_ATK_ZH_RE = re.compile(
    r"(?:本回合中?|在本回合中).*?(?:使你的英雄|英雄技能)?[^。；]*?\+\s*a?(\d+)\s*攻击力"
    r"|\+\s*a(\d+)\s*攻击力"
)
_HERO_ATK_EN_RE = re.compile(r"\+(\d+)\s+[Aa]ttack\s+this\s+turn")
_BUFF_MINION_STAT_ZH_RE = re.compile(
    r"使一个(?:友方)?随从[^。；]*?获得\s*\+(\d+)/\+(\d+)"
)
_BUFF_CHAR_ATK_ZH_RE = re.compile(
    r"使一个友方(角色|随从)[^。；]*?获得\s*\+(\d+)\s*攻击力"
)
_BUFF_MINION_STAT_EN_RE = re.compile(
    r"[Gg]ive\s+a\s+(?:friendly\s+)?minion\s+\+(\d+)/\+(\d+)"
)
_BUFF_CHAR_ATK_EN_RE = re.compile(
    r"[Gg]ive\s+a\s+friendly\s+(character|minion)\s+\+(\d+)\s+[Aa]ttack"
)
_EQUIP_DAGGER_ZH_RE = re.compile(r"装备一把\s*(\d+)/(\d+)")
_COMBO_DMG_ZH_RE = re.compile(r"连击[：:]\s*改为造成\s*(\d+)(?:\(原(\d+)\))?\s*点伤害")
_KILL_CMD_BEAST_ZH_RE = re.compile(
    r"如果你控制一个野兽[，,]\s*则?改为造成\s*(\d+)(?:\(原(\d+)\))?\s*点伤害"
)
_PER_ENEMY_MINION_ARMOR_RE = re.compile(r"每有一个敌方随从[，,]\s*获得\s*(\d+)\s*点护甲")
_STEALTH_TEXT_ZH_RE = re.compile(r"潜行(?!者)")
_END_OF_TURN_CLAUSE_RE = re.compile(r"在你的回合结束时[^。]*[。]?")

_TAUNT_SUPPRESSORS: frozenset[str] = frozenset({"Stealth", "Immune", "Dormant", "Untouchable"})
_INCAPACITATED_TAGS: frozenset[str] = frozenset({"Frozen", "Dormant", "Can't Attack", "Untouchable"})
_BULWARK_CIDS: frozenset[str] = frozenset({"CORE_BT_781", "BT_781"})
_SHIELD_BLOCK_CIDS: frozenset[str] = frozenset({"EX1_606", "CORE_EX1_606"})
_SAVAGE_ROAR_CIDS: frozenset[str] = frozenset({"CS2_011", "CORE_CS2_011"})
_BLOODLUST_CIDS: frozenset[str] = frozenset({"CS2_046", "CORE_CS2_046"})
_ROCKBITER_CIDS: frozenset[str] = frozenset({"CS2_045", "CORE_CS2_045"})
_SHIELD_SLAM_CIDS: frozenset[str] = frozenset({"EX1_410", "CORE_EX1_410"})
_COIN_CIDS: frozenset[str] = frozenset(
    {"GAME_005", "ETC_COIN2", "COIN", "REV_COIN1", "REV_COIN2", "TTN_COIN1", "TTN_COIN2"}
)
_DECK_ORDER_CIDS: frozenset[str] = frozenset({"SCH_617", "SCH_259", "MAW_016", "TSC_908"})


def safe_int(val: Any, default: int = 0) -> int:
    """Convert raw numeric/string state fields safely without raising on '?' or None."""
    if val is None or isinstance(val, bool):
        return default
    if isinstance(val, int):
        return val
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def resolve_entity_id(item: dict[str, Any] | None, fallback: int) -> int:
    """Return explicit entity_id/id when present and positive, else deterministic fallback."""
    if not item:
        return fallback
    raw = item.get("entity_id")
    if raw is None:
        raw = item.get("id")
    eid = safe_int(raw, 0)
    return eid if eid > 0 else fallback


def is_bulwark_weapon(weapon: dict[str, Any] | None) -> bool:
    """Return True if the equipped weapon is Bulwark of Azzinoth (absorbs 1 hit per durability)."""
    if not weapon or safe_int(weapon.get("durability"), 0) <= 0:
        return False
    cid = str(weapon.get("card_id") or "")
    name = str(weapon.get("name") or "")
    text = str(weapon.get("text") or "")
    return (
        cid in _BULWARK_CIDS
        or "埃辛诺斯壁垒" in name
        or "Bulwark of Azzinoth" in name
        or ("即将受到伤害" in text and "失去1点耐久度" in text)
    )


def is_active_taunt(tags: list[str] | set[str] | tuple[str, ...]) -> bool:
    """Taunt is active iff 'Taunt' is present and NOT suppressed by Stealth/Immune/Dormant/Untouchable."""
    if "Taunt" not in tags:
        return False
    return not any(sup in tags for sup in _TAUNT_SUPPRESSORS)


@dataclass
class TacticalReport:
    """Complete deterministic tactical, lethal, danger, and sequencing analysis for a turn."""

    has_lethal: bool = False
    lethal_steps: list[dict[str, Any]] = field(default_factory=list)
    lethal_damage: int = 0
    opp_effective_hp: int = 0
    max_face_damage: int = 0
    ready_board_damage: int = 0
    hand_burst_damage: int = 0
    danger_level: str = "SAFE"
    enemy_board_damage: int = 0
    enemy_post_taunt_damage: int = 0
    enemy_burst_estimate: int = 0
    my_effective_hp: int = 0
    overdraw_risk: bool = False
    sequencing_warnings: list[str] = field(default_factory=list)
    suggested_trades: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_prompt_block(self) -> str:
        """Render a crisp, authoritative Chinese tactical block for LLM coaching prompts."""
        lines: list[str] = ["=== 战术精算引擎报告 ==="]
        if self.has_lethal:
            lines.append(
                f"【斩杀判定】★ 发现确定性斩杀！总伤害 {self.lethal_damage} >= 敌方有效生命 {self.opp_effective_hp}！"
            )
            lines.append("【标准斩杀步骤】")
            for idx, step in enumerate(self.lethal_steps, 1):
                st = step.get("step_type", "")
                cname = step.get("card_name", "")
                tname = step.get("target_name", "")
                dmg = step.get("damage", 0)
                cost = step.get("mana_cost", 0)
                note = step.get("note", "")
                target_str = f" -> {tname}" if tname else ""
                cost_str = f"[{cost}费] " if cost else ""
                dmg_str = f"（伤害 {dmg}）" if dmg else ""
                note_str = f" [{note}]" if note else ""
                lines.append(f"  {idx}. {cost_str}{st}: {cname}{target_str}{dmg_str}{note_str}")
        else:
            lines.append(
                f"【斩杀判定】暂无确定斩杀（敌方有效生命 {self.opp_effective_hp} | "
                f"本回合最大对脸直伤 {self.max_face_damage}：就绪场攻 {self.ready_board_damage} + "
                f"手牌/技能爆发估算 {self.hand_burst_damage}）"
            )

        danger_labels = {
            "DEAD_ON_BOARD": "极高危：场攻已叫杀 (DEAD_ON_BOARD)",
            "LETHAL_IF_TAUNT_SILENCED": "高危：仅靠嘲讽苟活，防沉默/过墙 (LETHAL_IF_TAUNT_SILENCED)",
            "WITHIN_META_BURST": "中危：处于对手职业常见斩杀线内 (WITHIN_META_BURST)",
            "SAFE": "安全 (SAFE)",
        }
        dl_cn = danger_labels.get(self.danger_level, self.danger_level)
        lines.append(
            f"【生存评估】{dl_cn} | 我方有效生命 {self.my_effective_hp} | "
            f"敌方下回合可见伤害 {self.enemy_board_damage}（过墙后 {self.enemy_post_taunt_damage}，"
            f"职业空场爆发估算 +{self.enemy_burst_estimate}）"
        )

        if self.overdraw_risk:
            lines.append("【爆牌风险】手牌接近上限，请优先卸出低费手牌再执行抽牌！")

        if self.sequencing_warnings:
            lines.append("【牌序细节提醒】")
            for warn in self.sequencing_warnings:
                lines.append(f"  - {warn}")

        if self.suggested_trades and not self.has_lethal:
            lines.append("【推荐优势交换】")
            for tr in self.suggested_trades:
                lines.append(f"  - {tr}")

        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Internal Simulation Models for Branch-and-Bound Lethal Search
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _FriendlyMinion:
    entity_id: int
    name: str
    card_id: str
    atk: int
    orig_atk: int
    hp: int
    swings_left: int
    max_swings: int
    can_face: bool
    divine_shield: bool
    poisonous: bool
    immune: bool
    elusive: bool
    is_beast: bool
    is_rockstar: bool
    is_lynessa: bool
    spell_power: int

    def clone(self) -> _FriendlyMinion:
        return _FriendlyMinion(
            entity_id=self.entity_id,
            name=self.name,
            card_id=self.card_id,
            atk=self.atk,
            orig_atk=self.orig_atk,
            hp=self.hp,
            swings_left=self.swings_left,
            max_swings=self.max_swings,
            can_face=self.can_face,
            divine_shield=self.divine_shield,
            poisonous=self.poisonous,
            immune=self.immune,
            elusive=self.elusive,
            is_beast=self.is_beast,
            is_rockstar=self.is_rockstar,
            is_lynessa=self.is_lynessa,
            spell_power=self.spell_power,
        )


@dataclass(slots=True)
class _EnemyMinion:
    entity_id: int
    name: str
    card_id: str
    atk: int
    hp: int
    taunt: bool
    divine_shield: bool
    reborn: bool
    base_taunt: bool
    base_divine_shield: bool
    poisonous: bool
    stealth: bool
    immune: bool
    dormant: bool
    untouchable: bool
    elusive: bool
    spell_power: int
    high_priority: bool

    @property
    def active_taunt(self) -> bool:
        return (
            self.hp > 0
            and self.taunt
            and not self.stealth
            and not self.immune
            and not self.dormant
            and not self.untouchable
        )

    @property
    def targetable_by_attack(self) -> bool:
        return (
            self.hp > 0
            and not self.stealth
            and not self.immune
            and not self.dormant
            and not self.untouchable
        )

    def targetable_by_effect(self, is_spell_or_hp: bool) -> bool:
        if not self.targetable_by_attack:
            return False
        if is_spell_or_hp and self.elusive:
            return False
        return True

    def clone(self) -> _EnemyMinion:
        return _EnemyMinion(
            entity_id=self.entity_id,
            name=self.name,
            card_id=self.card_id,
            atk=self.atk,
            hp=self.hp,
            taunt=self.taunt,
            divine_shield=self.divine_shield,
            reborn=self.reborn,
            base_taunt=self.base_taunt,
            base_divine_shield=self.base_divine_shield,
            poisonous=self.poisonous,
            stealth=self.stealth,
            immune=self.immune,
            dormant=self.dormant,
            untouchable=self.untouchable,
            elusive=self.elusive,
            spell_power=self.spell_power,
            high_priority=self.high_priority,
        )


@dataclass(slots=True)
class _HandCardSpec:
    idx: int
    entity_id: int
    card_id: str
    name: str
    card_type: str  # "spell" | "minion" | "weapon" | "hero" | "location"
    base_cost: int
    is_safety_goggles: bool
    is_coin: bool
    is_protoss: bool
    mana_gain: int = 0
    armor_gain: int = 0
    armor_per_enemy: int = 0
    sanitize_forged: bool = False
    sanitize_unforged: bool = False
    shield_slam: bool = False
    direct_dmg: int = 0
    combo_dmg: int = 0
    beast_dmg: int = 0
    scales_with_sp: bool = False
    dmg_hits: int = 1
    dmg_scope: str = "none"  # "none"|"any"|"face"|"minion"|"all_enemies"|"all_enemy_minions"|"random_enemies"
    freezes_target: bool = False
    silences_minion: bool = False
    destroys_minion: bool = False
    bounces_minion: bool = False
    team_atk_buff: int = 0
    minions_atk_buff: int = 0
    hero_atk_buff: int = 0
    target_buff_atk: int = 0
    target_buff_hp: int = 0
    target_buff_allows_hero: bool = False
    grants_charge: bool = False
    summon_charge_atk: int = 0
    summon_charge_hp: int = 0
    summon_charge_count: int = 0
    minion_atk: int = 0
    minion_hp: int = 0
    minion_charge: bool = False
    minion_rush: bool = False
    minion_charge_if_weapon: bool = False
    minion_swings: int = 1
    minion_divine_shield: bool = False
    minion_poisonous: bool = False
    minion_beast: bool = False
    minion_rockstar: bool = False
    minion_lynessa: bool = False
    minion_spell_power: int = 0
    weapon_atk: int = 0
    weapon_durability: int = 0
    weapon_max_swings: int = 1
    weapon_poisonous: bool = False
    protoss_minion_discount: int = 0
    protoss_any_discount: int = 0
    replaces_hp_artanis: bool = False


@dataclass(slots=True)
class _HeroPowerSpec:
    entity_id: int
    name: str
    cost: int
    usable: bool
    armor_gain: int = 0
    hero_atk_gain: int = 0
    direct_dmg: int = 0
    dmg_scope: str = "none"  # "none" | "face" | "any"
    dagger_atk: int = 0
    dagger_durability: int = 0
    artanis_twin_blades: bool = False


@dataclass(slots=True)
class _SimState:
    mana: int
    my_armor: int
    hero_innate_atk: int
    orig_hero_total_atk: int
    hero_innate_max_swings: int
    hero_attacks_used: int
    hero_frozen: bool
    hero_elusive: bool
    wep_atk: int
    wep_durability: int
    wep_max_swings: int
    wep_poisonous: bool
    odyn_stacks: int
    spell_power: int
    board_slots_used: int
    cards_played: int
    protoss_minion_disc: int
    protoss_next_disc: int
    hp_used: bool
    hp_is_artanis: bool
    opp_hp: int
    opp_bulwark: int
    opp_immune: bool
    opp_elusive: bool
    my_minions: list[_FriendlyMinion]
    opp_minions: list[_EnemyMinion]
    hand_used_mask: int
    my_hp: int = 30
    hero_cannot_attack_heroes: bool = False
    board_face_dealt: int = 0
    hand_face_dealt: int = 0

    @property
    def total_face_dealt(self) -> int:
        return self.board_face_dealt + self.hand_face_dealt

    @property
    def hero_total_atk(self) -> int:
        return self.hero_innate_atk + (self.wep_atk if self.wep_durability > 0 else 0)

    @property
    def hero_effective_max_swings(self) -> int:
        if self.hero_frozen:
            return 0
        w_max = self.wep_max_swings if self.wep_durability > 0 else 1
        return max(self.hero_innate_max_swings, w_max)

    @property
    def hero_can_swing(self) -> bool:
        return (
            not self.hero_frozen
            and self.hero_total_atk > 0
            and self.hero_attacks_used < self.hero_effective_max_swings
        )

    @property
    def rockstar_count(self) -> int:
        return sum(1 for m in self.my_minions if m.hp > 0 and m.is_rockstar)

    @property
    def lynessa_count(self) -> int:
        return sum(1 for m in self.my_minions if m.hp > 0 and m.is_lynessa)

    @property
    def has_beast(self) -> bool:
        return any(m.hp > 0 and m.is_beast for m in self.my_minions)

    def clone(self) -> _SimState:
        return _SimState(
            mana=self.mana,
            my_armor=self.my_armor,
            hero_innate_atk=self.hero_innate_atk,
            orig_hero_total_atk=self.orig_hero_total_atk,
            hero_innate_max_swings=self.hero_innate_max_swings,
            hero_attacks_used=self.hero_attacks_used,
            hero_frozen=self.hero_frozen,
            hero_elusive=self.hero_elusive,
            wep_atk=self.wep_atk,
            wep_durability=self.wep_durability,
            wep_max_swings=self.wep_max_swings,
            wep_poisonous=self.wep_poisonous,
            odyn_stacks=self.odyn_stacks,
            spell_power=self.spell_power,
            board_slots_used=self.board_slots_used,
            cards_played=self.cards_played,
            protoss_minion_disc=self.protoss_minion_disc,
            protoss_next_disc=self.protoss_next_disc,
            hp_used=self.hp_used,
            hp_is_artanis=self.hp_is_artanis,
            opp_hp=self.opp_hp,
            opp_bulwark=self.opp_bulwark,
            opp_immune=self.opp_immune,
            opp_elusive=self.opp_elusive,
            my_minions=[m.clone() for m in self.my_minions],
            opp_minions=[e.clone() for e in self.opp_minions],
            hand_used_mask=self.hand_used_mask,
            my_hp=self.my_hp,
            hero_cannot_attack_heroes=self.hero_cannot_attack_heroes,
            board_face_dealt=self.board_face_dealt,
            hand_face_dealt=self.hand_face_dealt,
        )


# ---------------------------------------------------------------------------
# Parsing & Normalization Helpers
# ---------------------------------------------------------------------------


def _extract_legal_target_map(
    state: dict[str, Any],
) -> tuple[set[int] | None, dict[int, set[int]], set[int] | None]:
    """
    If `state["legal_options"]` is present, extract:
      - playable_entity_ids: set of main entity IDs that currently have a playable option
      - legal_targets_by_eid: mapping of entity_id -> set of legal target entity IDs
      - attackable_entity_ids: set of entity IDs that have an attack-compatible option
        (excludes board ability options like `TITAN_ABILITY` / `ACTIVATE` / `sub_options`)
    Returns `(None, {}, None)` when `legal_options` is absent.
    """
    raw_opts = state.get("legal_options")
    if not raw_opts:
        return None, {}, None

    opts_list = (
        raw_opts.get("options")
        if isinstance(raw_opts, dict)
        else getattr(raw_opts, "options", raw_opts if isinstance(raw_opts, list) else None)
    )
    if opts_list is None:
        return None, {}, None
    if not isinstance(raw_opts, list):
        is_act = raw_opts.get("is_active") if isinstance(raw_opts, dict) else getattr(raw_opts, "is_active", None)
        if is_act is False:
            return None, {}, None

    playable_eids: set[int] = set()
    attackable_eids: set[int] = set()
    targets_map: dict[int, set[int]] = {}

    for opt in opts_list:
        g = opt.get if isinstance(opt, dict) else lambda k, d=None: getattr(opt, k, d)
        act_type = str(g("action_type") or g("action_kind") or g("kind") or "").upper()
        otype = str(g("option_type") or g("type") or "").upper()
        if otype == "END_TURN" or act_type == "END_TURN":
            continue
        err = g("error")
        playable_flag = g("playable")
        if playable_flag is None:
            playable_flag = err in (None, "", "NONE")
        if not playable_flag:
            continue
        eid = safe_int(g("entity_id") if g("entity_id") is not None else g("main_entity_id"), 0)
        if eid <= 0:
            continue
        playable_eids.add(eid)
        sub_opts = g("sub_options") or g("suboptions") or []
        if not sub_opts and act_type in ("", "ATTACK"):
            attackable_eids.add(eid)
        raw_targets = g("targets") or g("valid_targets") or []
        valid_tids: set[int] = targets_map.setdefault(eid, set())
        for t in raw_targets:
            if isinstance(t, int):
                if t > 0:
                    valid_tids.add(t)
            else:
                tg = t.get if isinstance(t, dict) else lambda k, d=None: getattr(t, k, d)
                terr = tg("error")
                tplay = tg("playable")
                if tplay is None:
                    tplay = terr in (None, "", "NONE")
                tid = safe_int(tg("entity_id") if tg("entity_id") is not None else tg("id"), 0)
                if tplay and tid > 0:
                    valid_tids.add(tid)

    return playable_eids, targets_map, attackable_eids


def _detect_odyn_stacks(state: dict[str, Any]) -> int:
    my_hero = state.get("my_hero") or {}
    stacks = 0
    for aura in my_hero.get("auras") or []:
        cid = str(aura.get("card_id") or "")
        name = str(aura.get("name") or "")
        text = str(aura.get("text") or "")
        if (
            cid == "TTN_811e"
            or "牢不可破" in name
            or ("获得护甲值后" in text and "攻击力" in text)
        ):
            stacks += max(1, safe_int(aura.get("count"), 1))
    if stacks > 0:
        return stacks
    for played in state.get("my_played_cards") or []:
        if str(played.get("card_id") or "") == "TTN_811" or "首席管理官奥丁" in str(played.get("name") or ""):
            stacks += max(1, safe_int(played.get("count"), 1))
    return stacks


def _detect_ice_block_candidate(state: dict[str, Any]) -> bool:
    opp_hero = state.get("opp_hero") or {}
    secrets = opp_hero.get("secrets") or []
    secret_details = opp_hero.get("secret_details") or []
    for s in secrets:
        if "寒冰屏障" in str(s) or "Ice Block" in str(s):
            return True
    for sd in secret_details:
        cid = str(sd.get("card_id") or "")
        name = str(sd.get("name") or "")
        if cid in ("EX1_295", "CORE_EX1_295") or "寒冰屏障" in name or "Ice Block" in name:
            return True

    sec_analysis = state.get("secret_analysis")
    if sec_analysis:
        rendered = str(
            sec_analysis.to_dict() if hasattr(sec_analysis, "to_dict") else sec_analysis
        )
        if "寒冰屏障" in rendered or "Ice Block" in rendered or "EX1_295" in rendered:
            return True
    return False


def _max_swings_from_tags_and_text(tags: list[str] | set[str], text: str, silenced: bool = False) -> int:
    if "Mega-Windfury" in tags or (not silenced and ("超级风怒" in text or "mega-windfury" in text.lower())):
        return 4
    if "Windfury" in tags or (not silenced and ("风怒" in text or "windfury" in text.lower())):
        return 2
    return 1


def _build_friendly_minion(m: dict[str, Any], idx: int) -> _FriendlyMinion | None:
    if m.get("kind", "minion") == "location" or "Location" in (m.get("tags") or []):
        return None
    tags = list(m.get("tags") or [])
    silenced = "Silenced" in tags
    text = "" if silenced else str(m.get("text") or "")
    cid = str(m.get("card_id") or "")
    eid = resolve_entity_id(m, 3001 + idx)
    atk = max(0, safe_int(m.get("atk"), 0))
    hp = safe_int(m.get("hp"), 1)
    if hp <= 0:
        return None

    max_swings = _max_swings_from_tags_and_text(tags, text, silenced=silenced)
    cant_attack_text = (
        not silenced
        and ("无法攻击。" in text or "无法进行攻击" in text or "can't attack." in text.lower())
    )
    titan_locked = (
        "Titan" in tags
        and not bool(m.get("can_attack", False))
        and safe_int(m.get("titan_abilities_used"), 0) < 3
        and m.get("attack_budget") is None
    )

    if any(t in tags for t in _INCAPACITATED_TAGS) or cant_attack_text or titan_locked:
        swings_left = 0
    elif m.get("attack_budget") is not None:
        budget = max(0, safe_int(m.get("attack_budget"), 0))
        if budget > 0:
            swings_left = budget
        elif (
            atk == 0
            and "Exhausted" not in tags
            and not bool(m.get("exhausted", False))
            and safe_int(m.get("num_attacks_this_turn"), 0) == 0
        ):
            swings_left = max_swings
        else:
            swings_left = 0
    else:
        if "Exhausted" in tags and "Charge" not in tags:
            swings_left = 0
        else:
            used = max(0, safe_int(m.get("num_attacks_this_turn"), 0))
            swings_left = max(0, max_swings - used)

    cant_face_text = not silenced and ("无法攻击英雄" in text or "can't attack heroes" in text.lower())
    if cant_face_text:
        can_face = False
    elif m.get("can_attack_face") is not None:
        can_face = bool(m.get("can_attack_face"))
    elif m.get("rush_restricted") is not None:
        can_face = not bool(m.get("rush_restricted"))
    elif bool(m.get("just_played") or m.get("summoned_this_turn")):
        can_face = "Charge" in tags
    else:
        can_face = True

    races = m.get("races") or []
    is_beast = any(r in ("野兽", "全部", "Beast", "All") for r in races)
    is_rockstar = not silenced and (
        cid == "ETC_355" or "剃刀沼泽摇滚明星" in str(m.get("name") or "") or "获得护甲值后，再获得2点" in text
    )
    is_lynessa = not silenced and (
        cid == "VAC_507"
        or "阳光汲取者莱妮莎" in str(m.get("name") or "")
        or "小于或等于（2）点的法术会施放两次" in text
    )

    return _FriendlyMinion(
        entity_id=eid,
        name=str(m.get("name") or cid or f"Minion#{idx}"),
        card_id=cid,
        atk=atk,
        orig_atk=atk if can_face else 0,
        hp=hp,
        swings_left=swings_left,
        max_swings=max_swings,
        can_face=can_face,
        divine_shield="Divine Shield" in tags,
        poisonous="Poisonous" in tags or (not silenced and "剧毒" in text),
        immune="Immune" in tags,
        elusive="Elusive" in tags,
        is_beast=is_beast,
        is_rockstar=is_rockstar,
        is_lynessa=is_lynessa,
        spell_power=max(0, safe_int(m.get("spell_power"), 0)),
    )


def _build_enemy_minion(m: dict[str, Any], idx: int) -> _EnemyMinion | None:
    if m.get("kind", "minion") == "location" or "Location" in (m.get("tags") or []):
        return None
    tags = list(m.get("tags") or [])
    silenced = "Silenced" in tags
    text = "" if silenced else str(m.get("text") or "")
    cid = str(m.get("card_id") or "")
    eid = resolve_entity_id(m, 4001 + idx)
    atk = max(0, safe_int(m.get("atk"), 0))
    hp = safe_int(m.get("hp"), 1)
    if hp <= 0:
        return None

    base_tags = set(m.get("base_tags") or [])
    ench_texts = " ".join(str(e.get("text") or "") for e in (m.get("enchantments") or []))
    taunt_from_ench_only = ("Taunt" in tags) and ("嘲讽" not in text) and ("嘲讽" in ench_texts or "Taunt" in ench_texts)
    ds_from_ench_only = ("Divine Shield" in tags) and ("圣盾" not in text) and ("圣盾" in ench_texts or "Divine Shield" in ench_texts)

    base_taunt = (
        "Taunt" in base_tags
        or "嘲讽" in text
        or "taunt" in text.lower()
        or ("Taunt" in tags and not taunt_from_ench_only)
    )
    base_ds = (
        "Divine Shield" in base_tags
        or "圣盾" in text
        or "divine shield" in text.lower()
        or ("Divine Shield" in tags and not ds_from_ench_only)
    )

    sp = max(0, safe_int(m.get("spell_power"), 0))
    high_prio = bool(
        sp > 0
        or "Windfury" in tags
        or "Mega-Windfury" in tags
        or "Titan" in tags
        or any(kw in text for kw in ("光环", "翻倍", "施放两次", "回合结束时", "每当", "法力值消耗减少"))
    )

    return _EnemyMinion(
        entity_id=eid,
        name=str(m.get("name") or cid or f"Enemy#{idx}"),
        card_id=cid,
        atk=atk,
        hp=hp,
        taunt="Taunt" in tags,
        divine_shield="Divine Shield" in tags,
        reborn="Reborn" in tags,
        base_taunt=base_taunt,
        base_divine_shield=base_ds,
        poisonous="Poisonous" in tags or (not silenced and "剧毒" in text),
        stealth="Stealth" in tags,
        immune="Immune" in tags,
        dormant="Dormant" in tags,
        untouchable="Untouchable" in tags,
        elusive="Elusive" in tags,
        spell_power=sp,
        high_priority=high_prio,
    )


def _parse_damage_numbers(text: str, is_spell: bool, initial_sp: int) -> tuple[int, bool]:
    """
    Parse base damage and whether it scales with spell_power.
    Handles `parser.py` formatted `5(原3)点伤害` WITHOUT double-counting `spell_power`!
    """
    m = _DMG_ZH_RE.search(text) or _DMG_EN_RE.search(text)
    if not m:
        return 0, False
    shown = int(m.group(1))
    orig = int(m.group(2)) if m.group(2) is not None else None
    if not is_spell:
        return shown, False
    if orig is not None:
        return orig, True
    return shown, True


def _parse_hand_card(card: dict[str, Any], idx: int, initial_sp: int) -> _HandCardSpec:
    cid = str(card.get("card_id") or "")
    name = str(card.get("name") or cid or f"Card#{idx}")
    ctype = str(card.get("type") or "Unknown").lower()
    raw_text = str(card.get("text") or "")
    # Strip delayed & conditional trigger clauses when parsing immediate burst/buffs
    imm_text = _END_OF_TURN_CLAUSE_RE.sub("", raw_text)
    imm_text = re.sub(
        r"(?:法术迸发|暴怒|压轴|回合开始时|每当你|消耗\d+份残骸)[^。]*[。]?",
        "",
        imm_text,
    )
    tags = set(card.get("tags") or [])
    eid = resolve_entity_id(card, 2001 + idx)
    cost = max(0, safe_int(card.get("cost"), 0))

    is_coin = bool(card.get("is_coin")) or cid in _COIN_CIDS or name == "幸运币" or name == "The Coin"
    is_goggles = cid == "TOY_907" or "安全护目镜" in name or "Safety Goggles" in name
    is_protoss = cid.startswith("SC_75") or "星灵" in raw_text or "Protoss" in raw_text

    spec = _HandCardSpec(
        idx=idx,
        entity_id=eid,
        card_id=cid,
        name=name,
        card_type=ctype,
        base_cost=cost,
        is_safety_goggles=is_goggles,
        is_coin=is_coin,
        is_protoss=is_protoss,
    )

    if is_coin:
        spec.mana_gain = 1
        return spec
    if cid in ("EX1_169", "CORE_EX1_169") or name in ("激活", "Innervate"):
        spec.mana_gain = 1
        return spec

    # Special named cards first for 100% deterministic accuracy
    if is_goggles:
        spec.armor_gain = 6
        return spec
    if cid == "TIME_873" or "放出鳄鱼" in name:
        spec.armor_gain = 10
        return spec
    if cid in _SHIELD_BLOCK_CIDS or name == "盾牌格挡" or name == "Shield Block":
        spec.armor_gain = 5
        return spec
    if cid == "SW_094" or "厚重板甲" in name or "Heavy Plate" in name:
        spec.armor_gain = 8
        return spec
    if cid == "YOG_502t" or ("清理污染" in name and ("已锻造" in raw_text or "先" not in raw_text and "获得3点护甲值" in raw_text)):
        spec.armor_gain = 3
        spec.sanitize_forged = True
        return spec
    if cid == "YOG_502" or "清理污染" in name:
        spec.sanitize_unforged = True
        return spec
    if cid in _SHIELD_SLAM_CIDS or "盾牌猛击" in name or "Shield Slam" in name:
        spec.shield_slam = True
        spec.scales_with_sp = True
        return spec
    if cid == "SC_758" or name == "巨像" or name == "Colossus":
        dmg, _ = _parse_damage_numbers(imm_text, is_spell=False, initial_sp=initial_sp)
        if dmg <= 0:
            dmg = max(1, safe_int(card.get("script_data_1"), 1))
        spec.direct_dmg = dmg
        spec.dmg_hits = 2
        spec.dmg_scope = "all_enemies"
        if ctype in ("unknown", ""):
            spec.card_type = "minion"
        spec.minion_atk = max(0, safe_int(card.get("atk"), 4))
        spec.minion_hp = max(1, safe_int(card.get("hp"), 8))
        return spec
    if cid == "SC_754" or "阿塔尼斯" in name or "Artanis" in name:
        spec.card_type = "hero"
        spec.armor_gain = 5
        spec.summon_charge_atk = 3
        spec.summon_charge_hp = 4
        spec.summon_charge_count = 2
        spec.protoss_minion_discount = 2
        spec.replaces_hp_artanis = True
        return spec
    if cid == "SC_750" or "时空提速" in name or "Chrono Boost" in name:
        spec.summon_charge_atk = 3
        spec.summon_charge_hp = 4
        spec.summon_charge_count = 1
        return spec
    if cid == "SC_755" or "建造水晶塔" in name:
        spec.protoss_any_discount = 2
        return spec
    if cid == "SC_751" or "折跃门" in name:
        spec.protoss_minion_discount = 3
        return spec
    if cid in _SAVAGE_ROAR_CIDS or "野蛮咆哮" in name or "Savage Roar" in name:
        spec.team_atk_buff = 2
        return spec
    if cid in _BLOODLUST_CIDS or "嗜血" in name or "Bloodlust" in name:
        spec.minions_atk_buff = 3
        return spec
    if cid == "CS2_103" or name == "冲锋" or name == "Charge":
        m_atk = _BUFF_CHAR_ATK_ZH_RE.search(imm_text) or _BUFF_CHAR_ATK_EN_RE.search(imm_text)
        spec.target_buff_atk = int(m_atk.group(2)) if m_atk else 2
        spec.grants_charge = True
        return spec
    if cid in _ROCKBITER_CIDS or "石化武器" in name or "Rockbiter Weapon" in name:
        spec.target_buff_atk = 3
        spec.target_buff_allows_hero = True
        return spec
    if cid == "GDB_138" or "神性圣契" in name or "Libram of Divinity" in name:
        spec.target_buff_atk = 3
        spec.target_buff_hp = 3
        return spec

    # Generic Weapon parsing
    if ctype == "weapon":
        spec.weapon_atk = max(0, safe_int(card.get("atk"), 0))
        spec.weapon_durability = max(1, safe_int(card.get("hp") or card.get("durability"), 1))
        spec.weapon_max_swings = _max_swings_from_tags_and_text(tags, raw_text)
        spec.weapon_poisonous = "Poisonous" in tags or "剧毒" in raw_text
        return spec

    # Generic Minion stats + Battlecry parsing
    is_spell = ctype == "spell"
    if ctype == "minion":
        spec.minion_atk = max(0, safe_int(card.get("atk"), 0))
        spec.minion_hp = max(1, safe_int(card.get("hp"), 1))
        spec.minion_swings = _max_swings_from_tags_and_text(tags, raw_text)
        spec.minion_charge = "Charge" in tags or (
            ("冲锋" in raw_text or "charge" in raw_text.lower())
            and "使一个" not in raw_text
            and "获得冲锋" not in raw_text
            and "便具有冲锋" not in raw_text
            and "has charge" not in raw_text.lower()
        )
        if "如果你装备一把武器" in raw_text and "冲锋" in raw_text:
            spec.minion_charge_if_weapon = True
        if "已经就绪" in raw_text and "冲锋" in raw_text:
            spec.minion_charge = True
            if "+3/+3" in raw_text and spec.minion_atk <= 6:
                spec.minion_atk += 3
                spec.minion_hp += 3
        spec.minion_rush = "Rush" in tags or (
            ("突袭" in raw_text or "rush" in raw_text.lower()) and "召唤" not in raw_text
        )
        spec.minion_divine_shield = "Divine Shield" in tags or "圣盾" in raw_text
        spec.minion_poisonous = "Poisonous" in tags or "剧毒" in raw_text
        races = card.get("races") or []
        spec.minion_beast = any(r in ("野兽", "全部", "Beast", "All") for r in races)
        spec.minion_rockstar = cid == "ETC_355" or "剃刀沼泽摇滚明星" in name or "获得护甲值后，再获得2点" in raw_text
        spec.minion_lynessa = cid == "VAC_507" or "阳光汲取者莱妮莎" in name or "小于或等于（2）点的法术会施放两次" in raw_text
        if "法术伤害+" in raw_text:
            sp_m = re.search(r"法术伤害\+(\d+)", raw_text)
            if sp_m:
                spec.minion_spell_power = int(sp_m.group(1))

    # Ignore pure Deathrattle effects when parsing immediate play effects
    effect_text = imm_text
    if ctype == "minion" and "亡语" in effect_text and "战吼" not in effect_text and "连击" not in effect_text:
        effect_text = effect_text.split("亡语")[0]

    # Armor gain
    per_enemy_m = _PER_ENEMY_MINION_ARMOR_RE.search(effect_text)
    if per_enemy_m:
        spec.armor_per_enemy = int(per_enemy_m.group(1))
    else:
        arm_m = _ARMOR_ZH_RE.search(effect_text) or _ARMOR_EN_RE.search(effect_text)
        if arm_m and "对手" not in effect_text and "敌方" not in effect_text.split("护甲")[0]:
            spec.armor_gain = int(arm_m.group(1))
        elif ctype == "hero" and spec.armor_gain == 0:
            spec.armor_gain = 5

    # Silence / Hard Destroy / Bounce on enemy minion
    if ("沉默一个随从" in effect_text or "沉默一个敌方随从" in effect_text or "silence a minion" in effect_text.lower()):
        spec.silences_minion = True
    if ("消灭一个随从" in effect_text or "消灭一个敌方随从" in effect_text or "destroy a minion" in effect_text.lower() or "destroy an enemy minion" in effect_text.lower()):
        spec.destroys_minion = True
    if ("将一个敌方随从移回" in effect_text or "return an enemy minion to" in effect_text.lower()):
        spec.bounces_minion = True

    # Team / Hero / Target Buffs
    if "使你的所有角色获得+" in effect_text:
        tm = re.search(r"使你的所有角色获得\+(\d+)攻击力", effect_text)
        if tm:
            spec.team_atk_buff = int(tm.group(1))
    elif "使你的所有随从获得+" in effect_text:
        mm = re.search(r"使你的所有随从获得\+(\d+)攻击力", effect_text)
        if mm:
            spec.minions_atk_buff = int(mm.group(1))

    st_buff = _BUFF_MINION_STAT_ZH_RE.search(effect_text) or _BUFF_MINION_STAT_EN_RE.search(effect_text)
    if st_buff:
        spec.target_buff_atk = int(st_buff.group(1))
        spec.target_buff_hp = int(st_buff.group(2))
    else:
        ch_buff = _BUFF_CHAR_ATK_ZH_RE.search(effect_text) or _BUFF_CHAR_ATK_EN_RE.search(effect_text)
        if ch_buff:
            spec.target_buff_allows_hero = ch_buff.group(1).lower() in ("角色", "character")
            spec.target_buff_atk = int(ch_buff.group(2))
            if "冲锋" in effect_text or "charge" in effect_text.lower():
                spec.grants_charge = True
        else:
            ha_m = _HERO_ATK_ZH_RE.search(effect_text) or _HERO_ATK_EN_RE.search(effect_text)
            if ha_m:
                val_s = ha_m.group(1) or (ha_m.group(2) if ha_m.lastindex and ha_m.lastindex >= 2 else None)
                if val_s:
                    spec.hero_atk_buff = int(val_s)

    # Damage spells & Battlecries
    dmg, scales_sp = _parse_damage_numbers(effect_text, is_spell=is_spell, initial_sp=initial_sp)
    if dmg > 0:
        spec.direct_dmg = dmg
        spec.scales_with_sp = scales_sp
        if "触发两次" in effect_text or "twice" in effect_text.lower():
            spec.dmg_hits = 2
        if "冻结" in effect_text or "freeze" in effect_text.lower():
            spec.freezes_target = True

        combo_m = _COMBO_DMG_ZH_RE.search(effect_text)
        if combo_m:
            c_shown = int(combo_m.group(1))
            c_orig = int(combo_m.group(2)) if combo_m.group(2) is not None else None
            spec.combo_dmg = c_orig if (is_spell and c_orig is not None) else c_shown

        beast_m = _KILL_CMD_BEAST_ZH_RE.search(effect_text)
        if beast_m:
            b_shown = int(beast_m.group(1))
            b_orig = int(beast_m.group(2)) if beast_m.group(2) is not None else None
            spec.beast_dmg = b_orig if (is_spell and b_orig is not None) else b_shown

        low = effect_text.lower()
        if "随机分配到所有敌人" in effect_text or "randomly split among all enemies" in low:
            spec.dmg_scope = "random_enemies"
        elif "随机" in effect_text or "random" in low:
            spec.dmg_scope = "none"
        elif "对所有敌人造成" in effect_text or "to all enemies" in low:
            spec.dmg_scope = "all_enemies"
        elif (
            "对所有敌方随从" in effect_text
            or "to all enemy minions" in low
        ):
            spec.dmg_scope = "all_enemy_minions"
        elif (
            "对所有随从" in effect_text
            or "对所有其他随从" in effect_text
            or "随从造成" in effect_text
            or "to a minion" in low
            or "to an enemy minion" in low
            or "to all minions" in low
        ):
            if "所有随从" in effect_text or "to all minions" in low:
                # Untargeted symmetrical AOE: only model for Taunt clearing if needed
                spec.dmg_scope = "all_enemy_minions"
            else:
                spec.dmg_scope = "minion"
        elif "对敌方英雄造成" in effect_text or "对每个英雄造成" in effect_text or "to the enemy hero" in low:
            spec.dmg_scope = "face"
        elif "对友方" in effect_text or "对你的英雄" in effect_text:
            spec.dmg_scope = "none"
        else:
            spec.dmg_scope = "any"

    return spec


def _parse_hero_power(my_hero: dict[str, Any]) -> _HeroPowerSpec:
    hp = my_hero.get("hero_power")
    if not hp:
        return _HeroPowerSpec(entity_id=1003, name="", cost=2, usable=False)

    eid = resolve_entity_id(hp, 1003)
    cid = str(hp.get("card_id") or "")
    name = str(hp.get("name") or "英雄技能")
    cost = max(0, safe_int(hp.get("cost"), 2))
    exhausted = bool(hp.get("exhausted", False))
    text = str(hp.get("text") or "")

    spec = _HeroPowerSpec(entity_id=eid, name=name, cost=cost, usable=not exhausted)
    if cid == "SC_754p" or "双刃" in name:
        spec.artanis_twin_blades = True
        spec.hero_atk_gain = 1
        return spec

    if "全副武装" in name:
        spec.armor_gain = 2
    elif "铜墙铁壁" in name:
        spec.armor_gain = 4
    else:
        arm_m = _ARMOR_ZH_RE.search(text) or _ARMOR_EN_RE.search(text)
        if arm_m:
            spec.armor_gain = int(arm_m.group(1))

    ha_m = _HERO_ATK_ZH_RE.search(text) or _HERO_ATK_EN_RE.search(text)
    if ha_m:
        val_s = ha_m.group(1) or (ha_m.group(2) if ha_m.lastindex and ha_m.lastindex >= 2 else None)
        if val_s:
            spec.hero_atk_gain = int(val_s)

    dag_m = _EQUIP_DAGGER_ZH_RE.search(text)
    if dag_m:
        spec.dagger_atk = int(dag_m.group(1))
        spec.dagger_durability = int(dag_m.group(2))

    dm = _DMG_ZH_RE.search(text) or _DMG_EN_RE.search(text)
    if dm:
        spec.direct_dmg = int(dm.group(1))
        if "对敌方英雄" in text or "to the enemy hero" in text.lower() or "稳固射击" in name or "弩炮射击" in name:
            spec.dmg_scope = "face"
        else:
            spec.dmg_scope = "any"

    return spec


# ---------------------------------------------------------------------------
# Exact Combat Primitives
# ---------------------------------------------------------------------------


def _apply_damage_to_opp_hero(sim: _SimState, dmg: int, from_board: bool, base_board_portion: int = 0) -> int:
    """Apply a single hit of `dmg` to enemy hero, respecting Immune and Bulwark of Azzinoth."""
    if dmg <= 0 or sim.opp_immune:
        return 0
    if sim.opp_bulwark > 0:
        sim.opp_bulwark -= 1
        return 0
    sim.opp_hp -= dmg
    if from_board:
        base_part = min(dmg, max(0, base_board_portion))
        sim.board_face_dealt += base_part
        sim.hand_face_dealt += dmg - base_part
    else:
        sim.hand_face_dealt += dmg
    return dmg


def _apply_damage_to_enemy_minion(
    sim: _SimState,
    enemy: _EnemyMinion,
    dmg: int,
    poisonous: bool = False,
) -> None:
    """Apply `dmg` to an enemy minion with exact Divine Shield, Poisonous, and Reborn semantics."""
    if dmg <= 0 or enemy.hp <= 0 or enemy.immune or enemy.dormant or enemy.untouchable:
        return
    if enemy.divine_shield:
        enemy.divine_shield = False
        return
    if poisonous:
        enemy.hp = 0
    else:
        enemy.hp -= dmg
    if enemy.hp <= 0:
        if enemy.reborn:
            enemy.reborn = False
            enemy.hp = 1
            enemy.taunt = enemy.base_taunt
            enemy.divine_shield = enemy.base_divine_shield
        else:
            enemy.hp = 0


def _apply_damage_to_friendly_minion(sim: _SimState, m: _FriendlyMinion, dmg: int, poisonous: bool = False) -> None:
    if dmg <= 0 or m.hp <= 0 or m.immune:
        return
    if m.divine_shield:
        m.divine_shield = False
        return
    if poisonous:
        m.hp = 0
    else:
        m.hp -= dmg
    if m.hp <= 0:
        m.hp = 0
        if m.spell_power > 0:
            sim.spell_power = max(0, sim.spell_power - m.spell_power)
            m.spell_power = 0


def _gain_armor(sim: _SimState, base_amount: int) -> int:
    """Apply an armor-gain event with Razorfen Rockstar (+2 per copy) and Odyn hero attack triggers."""
    if base_amount <= 0:
        return 0
    total_armor = base_amount + 2 * sim.rockstar_count
    sim.my_armor += total_armor
    atk_gained = total_armor * sim.odyn_stacks
    if atk_gained > 0:
        sim.hero_innate_atk += atk_gained
    return atk_gained


def _effective_card_cost(sim: _SimState, spec: _HandCardSpec) -> int:
    if spec.is_safety_goggles:
        return 0 if sim.my_armor == 0 else max(2, spec.base_cost)
    cost = spec.base_cost
    if spec.is_protoss:
        cost -= sim.protoss_next_disc
        if spec.card_type == "minion":
            cost -= sim.protoss_minion_disc
    return max(0, cost)


# ---------------------------------------------------------------------------
# Branch-and-Bound / DFS Taunt-Clear + Lethal Solver (< 5 ms)
# ---------------------------------------------------------------------------


def _make_step(
    step_type: str,
    entity_id: int,
    card_name: str,
    target_id: int = 0,
    target_name: str = "",
    damage: int = 0,
    mana_cost: int = 0,
    note: str = "",
) -> dict[str, Any]:
    return {
        "step_type": step_type,
        "entity_id": entity_id,
        "card_name": card_name,
        "target_id": target_id,
        "target_name": target_name,
        "damage": damage,
        "mana_cost": mana_cost,
        "note": note,
    }


def _greedy_finish_face(
    sim: _SimState,
    my_hero_id: int,
    my_hero_name: str,
    opp_hero_id: int,
    opp_hero_name: str,
) -> tuple[_SimState, list[dict[str, Any]]]:
    """
    When NO active enemy Taunts block face, execute all currently ready board + hero face swings
    in optimal order (1-Atk / smallest hits FIRST against Bulwark of Azzinoth!).
    """
    cur = sim.clone()
    steps: list[dict[str, Any]] = []
    if any(e.active_taunt for e in cur.opp_minions) or cur.opp_immune:
        return cur, steps

    while True:
        candidates: list[tuple[int, str, int]] = []  # (atk, kind, index_or_-1)
        for i, m in enumerate(cur.my_minions):
            if m.hp > 0 and m.atk > 0 and m.swings_left > 0 and m.can_face:
                candidates.append((m.atk, "minion", i))
        if cur.hero_can_swing and not cur.hero_cannot_attack_heroes:
            candidates.append((cur.hero_total_atk, "hero", -1))
        if not candidates:
            break

        # Against Bulwark, strip durability with smallest attack first; otherwise largest first
        if cur.opp_bulwark > 0:
            candidates.sort(key=lambda x: (x[0], 0 if x[1] == "minion" else 1))
        else:
            candidates.sort(key=lambda x: (-x[0], 0 if x[1] == "minion" else 1))

        atk_val, kind, idx = candidates[0]
        was_bulwark = cur.opp_bulwark > 0
        base_part = cur.my_minions[idx].orig_atk if kind == "minion" else cur.orig_hero_total_atk
        dealt = _apply_damage_to_opp_hero(cur, atk_val, from_board=True, base_board_portion=base_part)
        note = "破除埃辛诺斯壁垒1点耐久" if was_bulwark else ""
        if kind == "minion":
            m = cur.my_minions[idx]
            m.swings_left -= 1
            steps.append(
                _make_step("ATTACK", m.entity_id, m.name, opp_hero_id, opp_hero_name, dealt, 0, note)
            )
        else:
            cur.hero_attacks_used += 1
            if cur.wep_durability > 0:
                cur.wep_durability -= 1
                if cur.wep_durability == 0:
                    cur.wep_atk = 0
                    cur.wep_max_swings = 1
                    cur.wep_poisonous = False
            steps.append(
                _make_step("ATTACK", my_hero_id, my_hero_name, opp_hero_id, opp_hero_name, dealt, 0, note)
            )
        if cur.opp_hp <= 0:
            break

    return cur, steps


def _state_signature(sim: _SimState) -> tuple[Any, ...]:
    minions_sig = tuple(
        (m.entity_id, m.atk, m.hp, m.swings_left, m.can_face, m.divine_shield)
        for m in sim.my_minions
        if m.hp > 0
    )
    opp_sig = tuple(
        (e.entity_id, e.hp, e.taunt, e.divine_shield, e.reborn)
        for e in sim.opp_minions
        if e.hp > 0
    )
    return (
        sim.mana,
        sim.my_armor,
        sim.hero_innate_atk,
        sim.hero_attacks_used,
        sim.wep_atk,
        sim.wep_durability,
        sim.wep_max_swings,
        sim.spell_power,
        sim.hp_used,
        sim.hp_is_artanis,
        sim.opp_hp,
        sim.opp_bulwark,
        sim.hand_used_mask,
        minions_sig,
        opp_sig,
    )


def _search_lethal_and_burst(
    initial: _SimState,
    hand_specs: list[_HandCardSpec],
    hp_spec: _HeroPowerSpec,
    my_hero_id: int,
    my_hero_name: str,
    opp_hero_id: int,
    opp_hero_name: str,
    opp_eff_hp: int,
) -> tuple[bool, list[dict[str, Any]], int, int]:
    """
    Branch-and-Bound DFS (`MAX_NODES = 4000`) over Taunt clears, Armor/Odyn combos,
    Lynessa <=2M spell doubling, Charge/Buffs, Burn, and Bulwark ping ordering.
    Returns `(has_lethal, lethal_steps, best_total_face_damage, best_hand_face_contribution)`.
    """
    deadline = time.perf_counter() + _SOLVER_TIME_BUDGET_SEC
    nodes = 0
    best_face = 0
    best_hand_contrib = 0
    lethal_path: list[dict[str, Any]] | None = None
    lethal_dmg = 0
    visited: dict[tuple[Any, ...], int] = {}

    # Evaluate baseline face attacks right away
    fin0, steps0 = _greedy_finish_face(initial, my_hero_id, my_hero_name, opp_hero_id, opp_hero_name)
    best_face = fin0.total_face_dealt
    if fin0.opp_hp <= 0 and opp_eff_hp > 0:
        return True, steps0, fin0.total_face_dealt, 0

    def dfs(sim: _SimState, path: list[dict[str, Any]]) -> bool:
        nonlocal nodes, best_face, best_hand_contrib, lethal_path, lethal_dmg
        if nodes >= MAX_NODES or time.perf_counter() >= deadline:
            return False
        nodes += 1

        # Always check if ready board + hero swings right now finish lethal or improve max_face_damage
        fin, fin_steps = _greedy_finish_face(sim, my_hero_id, my_hero_name, opp_hero_id, opp_hero_name)
        if fin.total_face_dealt > best_face:
            best_face = fin.total_face_dealt
        if fin.hand_face_dealt > best_hand_contrib:
            best_hand_contrib = fin.hand_face_dealt
        if fin.opp_hp <= 0 and opp_eff_hp > 0:
            lethal_path = path + fin_steps
            lethal_dmg = fin.total_face_dealt
            return True

        sig = _state_signature(sim)
        prev_best_opp_hp = visited.get(sig)
        if prev_best_opp_hp is not None and prev_best_opp_hp <= sim.opp_hp:
            return False
        visited[sig] = sim.opp_hp

        active_taunts = [e for e in sim.opp_minions if e.active_taunt]
        transitions: list[tuple[int, _SimState, dict[str, Any]]] = []

        # 1. Hand Card Plays
        for spec in hand_specs:
            bit = 1 << spec.idx
            if sim.hand_used_mask & bit:
                continue
            cost = _effective_card_cost(sim, spec)
            if cost > sim.mana:
                continue
            if spec.card_type in ("minion", "location") and sim.board_slots_used >= 7:
                continue

            is_spell = spec.card_type == "spell"
            cast_times = (1 + sim.lynessa_count) if (is_spell and cost <= 2) else 1

            # --- 1A. Mana / Discount / Armor / Symmetrical Sanitize / Team Buff / Summon ---
            is_targeted = bool(
                spec.silences_minion
                or spec.destroys_minion
                or spec.bounces_minion
                or spec.shield_slam
                or spec.target_buff_atk > 0
                or spec.target_buff_hp > 0
                or spec.grants_charge
                or spec.dmg_scope in ("any", "minion")
            )

            if not is_targeted:
                useful = False
                nxt = sim.clone()
                nxt.mana -= cost
                nxt.hand_used_mask |= bit
                nxt.cards_played += 1
                if spec.is_protoss:
                    nxt.protoss_next_disc = 0

                step_dmg = 0
                notes: list[str] = []

                for _ in range(cast_times):
                    if spec.mana_gain > 0:
                        nxt.mana += spec.mana_gain
                        useful = True
                    if spec.protoss_any_discount > 0:
                        nxt.protoss_next_disc += spec.protoss_any_discount
                        useful = True
                    if spec.protoss_minion_discount > 0:
                        nxt.protoss_minion_disc += spec.protoss_minion_discount
                        useful = True
                    if spec.replaces_hp_artanis:
                        nxt.hp_is_artanis = True
                        nxt.hp_used = False
                        useful = True

                    arm = spec.armor_gain + spec.armor_per_enemy * sum(1 for e in nxt.opp_minions if e.hp > 0)
                    if arm > 0:
                        atk_up = _gain_armor(nxt, arm)
                        if atk_up > 0 or any(
                            (not (nxt.hand_used_mask & (1 << h.idx)))
                            and (h.sanitize_forged or h.sanitize_unforged or h.shield_slam)
                            for h in hand_specs
                        ):
                            useful = True
                        if spec.is_safety_goggles and sim.my_armor == 0:
                            notes.append("0甲0费优先打出")

                    if spec.sanitize_forged or spec.sanitize_unforged:
                        aoe = nxt.my_armor + (nxt.spell_power if is_spell else 0)
                        if aoe > 0 and any(e.hp > 0 for e in nxt.opp_minions):
                            for fm in nxt.my_minions:
                                _apply_damage_to_friendly_minion(nxt, fm, aoe)
                            for em in nxt.opp_minions:
                                _apply_damage_to_enemy_minion(nxt, em, aoe)
                            nxt.board_slots_used = sum(1 for fm in nxt.my_minions if fm.hp > 0)
                            notes.append(f"全场随从AOE {aoe}点清墙")
                            useful = True

                    if spec.hero_atk_buff > 0:
                        nxt.hero_innate_atk += spec.hero_atk_buff
                        useful = True
                    if spec.team_atk_buff > 0:
                        nxt.hero_innate_atk += spec.team_atk_buff
                        for fm in nxt.my_minions:
                            if fm.hp > 0:
                                fm.atk += spec.team_atk_buff
                        useful = True
                    if spec.minions_atk_buff > 0:
                        ready_cnt = sum(1 for fm in nxt.my_minions if fm.hp > 0 and fm.swings_left > 0)
                        if ready_cnt > 0:
                            for fm in nxt.my_minions:
                                if fm.hp > 0:
                                    fm.atk += spec.minions_atk_buff
                            useful = True

                    if spec.summon_charge_count > 0:
                        for s_i in range(spec.summon_charge_count):
                            if nxt.board_slots_used >= 7:
                                break
                            nxt.board_slots_used += 1
                            nxt.my_minions.append(
                                _FriendlyMinion(
                                    entity_id=-(spec.entity_id * 10 + s_i + 1),
                                    name="狂热者",
                                    card_id="SC_751t",
                                    atk=spec.summon_charge_atk,
                                    orig_atk=0,
                                    hp=spec.summon_charge_hp,
                                    swings_left=1,
                                    max_swings=1,
                                    can_face=True,
                                    divine_shield=False,
                                    poisonous=False,
                                    immune=False,
                                    elusive=False,
                                    is_beast=False,
                                    is_rockstar=False,
                                    is_lynessa=False,
                                    spell_power=0,
                                )
                            )
                            useful = True

                    # Untargeted damage scopes
                    raw_d = spec.direct_dmg
                    if spec.combo_dmg > 0 and sim.cards_played > 0:
                        raw_d = spec.combo_dmg
                    if spec.beast_dmg > 0 and nxt.has_beast:
                        raw_d = spec.beast_dmg
                    if raw_d > 0 and spec.scales_with_sp:
                        raw_d += nxt.spell_power

                    if raw_d > 0:
                        if spec.dmg_scope == "face":
                            for _ in range(spec.dmg_hits):
                                step_dmg += _apply_damage_to_opp_hero(nxt, raw_d, from_board=False)
                            useful = True
                        elif spec.dmg_scope == "all_enemies":
                            for _ in range(spec.dmg_hits):
                                for em in nxt.opp_minions:
                                    _apply_damage_to_enemy_minion(nxt, em, raw_d)
                                step_dmg += _apply_damage_to_opp_hero(nxt, raw_d, from_board=False)
                            useful = True
                        elif spec.dmg_scope == "all_enemy_minions":
                            if active_taunts:
                                for _ in range(spec.dmg_hits):
                                    for em in nxt.opp_minions:
                                        _apply_damage_to_enemy_minion(nxt, em, raw_d)
                                useful = True
                        elif spec.dmg_scope == "random_enemies":
                            if not any(em.hp > 0 for em in nxt.opp_minions):
                                step_dmg += _apply_damage_to_opp_hero(nxt, raw_d, from_board=False)
                                useful = True

                # Place Minion or Weapon onto board/hero
                if spec.card_type == "minion":
                    has_chg = spec.minion_charge or (spec.minion_charge_if_weapon and nxt.wep_durability > 0)
                    can_swing_now = has_chg or spec.minion_rush
                    has_charge_spell_in_hand = any(
                        (not (nxt.hand_used_mask & (1 << h.idx))) and h.grants_charge and h.base_cost <= nxt.mana
                        for h in hand_specs
                    )
                    if (
                        has_chg
                        or (spec.minion_rush and bool(active_taunts))
                        or (spec.minion_rockstar and nxt.odyn_stacks > 0)
                        or spec.minion_lynessa
                        or spec.minion_spell_power > 0
                        or (spec.minion_beast and any(h.beast_dmg > 0 for h in hand_specs))
                        or (has_charge_spell_in_hand and spec.minion_atk >= 3)
                    ):
                        useful = True
                    nxt.board_slots_used += 1
                    nxt.spell_power += spec.minion_spell_power
                    nxt.my_minions.append(
                        _FriendlyMinion(
                            entity_id=spec.entity_id,
                            name=spec.name,
                            card_id=spec.card_id,
                            atk=spec.minion_atk,
                            orig_atk=0,
                            hp=spec.minion_hp,
                            swings_left=spec.minion_swings if can_swing_now else 0,
                            max_swings=spec.minion_swings,
                            can_face=has_chg,
                            divine_shield=spec.minion_divine_shield,
                            poisonous=spec.minion_poisonous,
                            immune=False,
                            elusive=False,
                            is_beast=spec.minion_beast,
                            is_rockstar=spec.minion_rockstar,
                            is_lynessa=spec.minion_lynessa,
                            spell_power=spec.minion_spell_power,
                        )
                    )
                elif spec.card_type == "weapon":
                    nxt.wep_atk = spec.weapon_atk
                    nxt.wep_durability = spec.weapon_durability
                    nxt.wep_max_swings = spec.weapon_max_swings
                    nxt.wep_poisonous = spec.weapon_poisonous
                    if nxt.hero_can_swing:
                        useful = True

                if useful:
                    if cast_times > 1:
                        notes.append(f"莱妮莎翻倍施放x{cast_times}")
                    prio = 100 if (spec.is_safety_goggles and sim.my_armor == 0) else (85 if spec.mana_gain > 0 else 60 + step_dmg)
                    t_id = opp_hero_id if spec.dmg_scope == "face" else 0
                    t_nm = opp_hero_name if spec.dmg_scope == "face" else ""
                    transitions.append(
                        (
                            prio,
                            nxt,
                            _make_step(
                                "PLAY_CARD",
                                spec.entity_id,
                                spec.name,
                                t_id,
                                t_nm,
                                step_dmg,
                                cost,
                                "；".join(notes),
                            ),
                        )
                    )
                continue

            # --- 1B. Targeted Buffs (Friendly Minion / Friendly Hero) ---
            if spec.target_buff_atk > 0 or spec.target_buff_hp > 0 or spec.grants_charge:
                if spec.target_buff_allows_hero and not nxt_hero_elusive(sim, is_spell):
                    nxt = sim.clone()
                    nxt.mana -= cost
                    nxt.hand_used_mask |= bit
                    nxt.cards_played += 1
                    nxt.hero_innate_atk += spec.target_buff_atk * cast_times
                    if nxt.hero_can_swing:
                        note = f"莱妮莎翻倍+{spec.target_buff_atk * cast_times}攻" if cast_times > 1 else ""
                        transitions.append(
                            (
                                72,
                                nxt,
                                _make_step(
                                    "PLAY_CARD",
                                    spec.entity_id,
                                    spec.name,
                                    my_hero_id,
                                    my_hero_name,
                                    0,
                                    cost,
                                    note,
                                ),
                            )
                        )

                # Pick best friendly minion candidate(s) (avoid branching over 7 identical tokens)
                cand_minions: list[tuple[int, int]] = []
                for mi, fm in enumerate(sim.my_minions):
                    if fm.hp <= 0 or (is_spell and fm.elusive):
                        continue
                    if spec.grants_charge:
                        gain_val = (fm.atk + spec.target_buff_atk * cast_times) * fm.max_swings if (fm.swings_left == 0 or not fm.can_face) else spec.target_buff_atk * cast_times * fm.swings_left
                    else:
                        if fm.swings_left <= 0:
                            continue
                        gain_val = spec.target_buff_atk * cast_times * fm.swings_left * (2 if fm.can_face else 1)
                    if gain_val > 0:
                        cand_minions.append((gain_val, mi))
                cand_minions.sort(reverse=True)
                for _, mi in cand_minions[:2]:
                    nxt = sim.clone()
                    nxt.mana -= cost
                    nxt.hand_used_mask |= bit
                    nxt.cards_played += 1
                    tfm = nxt.my_minions[mi]
                    tfm.atk += spec.target_buff_atk * cast_times
                    tfm.hp += spec.target_buff_hp * cast_times
                    if spec.grants_charge:
                        tfm.can_face = True
                        if tfm.swings_left == 0:
                            tfm.swings_left = tfm.max_swings
                    note = f"莱妮莎翻倍+{spec.target_buff_atk * cast_times}/+{spec.target_buff_hp * cast_times}" if cast_times > 1 else ""
                    transitions.append(
                        (
                            78,
                            nxt,
                            _make_step(
                                "PLAY_CARD",
                                spec.entity_id,
                                spec.name,
                                tfm.entity_id,
                                tfm.name,
                                0,
                                cost,
                                note,
                            ),
                        )
                    )

            # --- 1C. Targeted Silence / Destroy / Bounce / Shield Slam on Active Enemy Taunts ---
            if active_taunts and (spec.silences_minion or spec.destroys_minion or spec.bounces_minion or spec.shield_slam):
                for ei, em in enumerate(sim.opp_minions):
                    if not em.active_taunt or not em.targetable_by_effect(is_spell):
                        continue
                    nxt = sim.clone()
                    nxt.mana -= cost
                    nxt.hand_used_mask |= bit
                    nxt.cards_played += 1
                    tem = nxt.opp_minions[ei]
                    if spec.bounces_minion:
                        tem.hp = 0
                        tem.reborn = False
                    elif spec.silences_minion:
                        tem.taunt = False
                        tem.divine_shield = False
                        tem.reborn = False
                        tem.elusive = False
                    elif spec.destroys_minion:
                        tem.divine_shield = False
                        _apply_damage_to_enemy_minion(nxt, tem, 9999, poisonous=True)
                    elif spec.shield_slam:
                        ss_dmg = nxt.my_armor + nxt.spell_power
                        if ss_dmg <= 0:
                            continue
                        for _ in range(cast_times):
                            _apply_damage_to_enemy_minion(nxt, tem, ss_dmg)
                    transitions.append(
                        (
                            82,
                            nxt,
                            _make_step(
                                "PLAY_CARD",
                                spec.entity_id,
                                spec.name,
                                tem.entity_id,
                                tem.name,
                                0,
                                cost,
                                "过墙处理嘲讽",
                            ),
                        )
                    )

            # --- 1D. Targeted Burn ("any" or "minion") ---
            if spec.dmg_scope in ("any", "minion") and spec.direct_dmg > 0:
                raw_d = spec.direct_dmg
                if spec.combo_dmg > 0 and sim.cards_played > 0:
                    raw_d = spec.combo_dmg
                if spec.beast_dmg > 0 and sim.has_beast:
                    raw_d = spec.beast_dmg
                if spec.scales_with_sp:
                    raw_d += sim.spell_power

                # Target Enemy Hero (bypasses Taunt, blocked by Elusive if Spell!)
                if spec.dmg_scope == "any" and not sim.opp_immune and not (is_spell and sim.opp_elusive):
                    nxt = sim.clone()
                    nxt.mana -= cost
                    nxt.hand_used_mask |= bit
                    nxt.cards_played += 1
                    if spec.card_type == "minion":
                        nxt.board_slots_used += 1
                        nxt.spell_power += spec.minion_spell_power
                    total_d = 0
                    was_bulwark = nxt.opp_bulwark > 0
                    for _ in range(cast_times * spec.dmg_hits):
                        total_d += _apply_damage_to_opp_hero(nxt, raw_d, from_board=False)
                    prio = 90 if (was_bulwark and raw_d <= 2) else 65 + total_d
                    note = f"莱妮莎翻倍x{cast_times}" if cast_times > 1 else ("破壁垒" if was_bulwark else "")
                    transitions.append(
                        (
                            prio,
                            nxt,
                            _make_step(
                                "PLAY_CARD",
                                spec.entity_id,
                                spec.name,
                                opp_hero_id,
                                opp_hero_name,
                                total_d,
                                cost,
                                note,
                            ),
                        )
                    )

                # Target Active Enemy Taunt (only when Taunts exist)
                if active_taunts:
                    for ei, em in enumerate(sim.opp_minions):
                        if not em.active_taunt or not em.targetable_by_effect(is_spell):
                            continue
                        nxt = sim.clone()
                        nxt.mana -= cost
                        nxt.hand_used_mask |= bit
                        nxt.cards_played += 1
                        tem = nxt.opp_minions[ei]
                        reborn_before = tem.reborn
                        for cast_i in range(cast_times):
                            # Lynessa cast 2 fizzles in HS if original target died (even if Reborn spawned a 1-HP token)
                            if cast_i > 0 and (tem.hp <= 0 or (reborn_before and not tem.reborn)):
                                break
                            for _ in range(spec.dmg_hits):
                                if tem.hp <= 0:
                                    break
                                _apply_damage_to_enemy_minion(nxt, tem, raw_d)
                        transitions.append(
                            (
                                55,
                                nxt,
                                _make_step(
                                    "PLAY_CARD",
                                    spec.entity_id,
                                    spec.name,
                                    tem.entity_id,
                                    tem.name,
                                    raw_d * cast_times * spec.dmg_hits,
                                    cost,
                                    "法术/战吼解嘲讽",
                                ),
                            )
                        )

        # 2. Hero Power Usage
        hp_cost = 2 if sim.hp_is_artanis else hp_spec.cost
        hp_usable = (not sim.hp_used) and (sim.hp_is_artanis or hp_spec.usable) and sim.mana >= hp_cost
        if hp_usable:
            if sim.hp_is_artanis or hp_spec.artanis_twin_blades:
                # Artanis Twin Blades: +1 Atk & Divine Shield to friendly minion AND hero
                nxt = sim.clone()
                nxt.mana -= hp_cost
                nxt.hp_used = True
                nxt.hero_innate_atk += 1
                best_fm = max(
                    (fm for fm in nxt.my_minions if fm.hp > 0 and not fm.elusive),
                    key=lambda x: (x.swings_left, x.atk),
                    default=None,
                )
                t_id, t_nm = (best_fm.entity_id, best_fm.name) if best_fm else (my_hero_id, my_hero_name)
                if best_fm:
                    best_fm.atk += 1
                    best_fm.divine_shield = True
                transitions.append(
                    (62, nxt, _make_step("HERO_POWER", hp_spec.entity_id, "双刃", t_id, t_nm, 0, hp_cost, ""))
                )
            else:
                if hp_spec.armor_gain > 0 or hp_spec.hero_atk_gain > 0 or (hp_spec.dagger_atk > 0 and sim.wep_durability == 0):
                    nxt = sim.clone()
                    nxt.mana -= hp_cost
                    nxt.hp_used = True
                    useful_hp = False
                    if hp_spec.armor_gain > 0:
                        if _gain_armor(nxt, hp_spec.armor_gain) > 0 or any(
                            not (nxt.hand_used_mask & (1 << h.idx)) and (h.sanitize_forged or h.sanitize_unforged or h.shield_slam)
                            for h in hand_specs
                        ):
                            useful_hp = True
                    if hp_spec.hero_atk_gain > 0:
                        nxt.hero_innate_atk += hp_spec.hero_atk_gain
                        if nxt.hero_can_swing:
                            useful_hp = True
                    if hp_spec.dagger_atk > 0 and sim.wep_durability == 0:
                        nxt.wep_atk = hp_spec.dagger_atk
                        nxt.wep_durability = hp_spec.dagger_durability
                        nxt.wep_max_swings = 1
                        if nxt.hero_can_swing:
                            useful_hp = True
                    if useful_hp:
                        transitions.append(
                            (58, nxt, _make_step("HERO_POWER", hp_spec.entity_id, hp_spec.name, 0, "", 0, hp_cost, ""))
                        )

                if hp_spec.direct_dmg > 0:
                    if hp_spec.dmg_scope in ("face", "any") and not sim.opp_immune and not sim.opp_elusive:
                        nxt = sim.clone()
                        nxt.mana -= hp_cost
                        nxt.hp_used = True
                        was_bulwark = nxt.opp_bulwark > 0
                        d = _apply_damage_to_opp_hero(nxt, hp_spec.direct_dmg, from_board=False)
                        prio = 88 if was_bulwark else 56 + d
                        transitions.append(
                            (
                                prio,
                                nxt,
                                _make_step(
                                    "HERO_POWER",
                                    hp_spec.entity_id,
                                    hp_spec.name,
                                    opp_hero_id,
                                    opp_hero_name,
                                    d,
                                    hp_cost,
                                    "破壁垒" if was_bulwark else "",
                                ),
                            )
                        )
                    if hp_spec.dmg_scope == "any" and active_taunts:
                        for ei, em in enumerate(sim.opp_minions):
                            if not em.active_taunt or not em.targetable_by_effect(True):
                                continue
                            nxt = sim.clone()
                            nxt.mana -= hp_cost
                            nxt.hp_used = True
                            _apply_damage_to_enemy_minion(nxt, nxt.opp_minions[ei], hp_spec.direct_dmg)
                            transitions.append(
                                (
                                    52,
                                    nxt,
                                    _make_step(
                                        "HERO_POWER",
                                        hp_spec.entity_id,
                                        hp_spec.name,
                                        em.entity_id,
                                        em.name,
                                        hp_spec.direct_dmg,
                                        hp_cost,
                                        "技能补刀嘲讽",
                                    ),
                                )
                            )

        # 3. Physical Attacks into Active Enemy Taunts (or pre-Sanitize face swings!)
        if active_taunts:
            for ei, em in enumerate(sim.opp_minions):
                if not em.active_taunt:
                    continue
                # Prioritize Rush-restricted minions FIRST, and smallest attack to pop Divine Shield!
                seen_attacker_profiles: set[tuple[int, int, bool, bool, bool]] = set()
                for mi, fm in enumerate(sim.my_minions):
                    if fm.hp <= 0 or fm.atk <= 0 or fm.swings_left <= 0:
                        continue
                    prof = (fm.atk, fm.hp, fm.can_face, fm.divine_shield, fm.poisonous)
                    if prof in seen_attacker_profiles:
                        continue
                    seen_attacker_profiles.add(prof)
                    nxt = sim.clone()
                    tfm = nxt.my_minions[mi]
                    tem = nxt.opp_minions[ei]
                    tfm.swings_left -= 1
                    _apply_damage_to_enemy_minion(nxt, tem, tfm.atk, poisonous=tfm.poisonous)
                    _apply_damage_to_friendly_minion(nxt, tfm, tem.atk, poisonous=tem.poisonous)
                    nxt.board_slots_used = sum(1 for x in nxt.my_minions if x.hp > 0)
                    rush_bonus = 25 if not fm.can_face else 0
                    ds_pop_bonus = 20 if (em.divine_shield and fm.atk <= 2) else 0
                    kill_bonus = 18 if tem.hp == 0 else 0
                    transitions.append(
                        (
                            64 + rush_bonus + ds_pop_bonus + kill_bonus,
                            nxt,
                            _make_step("ATTACK", fm.entity_id, fm.name, em.entity_id, em.name, fm.atk, 0, "交换过墙"),
                        )
                    )

                if sim.hero_can_swing:
                    nxt = sim.clone()
                    tem = nxt.opp_minions[ei]
                    recoil = max(0, tem.atk)
                    if recoil > 0:
                        if nxt.my_armor >= recoil:
                            nxt.my_armor -= recoil
                        else:
                            rem_recoil = recoil - nxt.my_armor
                            nxt.my_armor = 0
                            nxt.my_hp -= rem_recoil
                    if nxt.my_hp > 0:
                        hatk = nxt.hero_total_atk
                        wpois = nxt.wep_poisonous and nxt.wep_durability > 0
                        nxt.hero_attacks_used += 1
                        if nxt.wep_durability > 0:
                            nxt.wep_durability -= 1
                            if nxt.wep_durability == 0:
                                nxt.wep_atk = 0
                                nxt.wep_max_swings = 1
                                nxt.wep_poisonous = False
                        _apply_damage_to_enemy_minion(nxt, tem, hatk, poisonous=wpois)
                        transitions.append(
                            (
                                54,
                                nxt,
                                _make_step("ATTACK", my_hero_id, my_hero_name, em.entity_id, em.name, hatk, 0, "英雄解嘲讽"),
                            )
                        )
        else:
            # When NO Taunts exist, allow swinging BEFORE symmetrical board wipes (Sanitize) or weapon re-equip!
            has_board_wipe_or_weapon_in_hand = any(
                not (sim.hand_used_mask & (1 << h.idx))
                and (h.sanitize_forged or h.sanitize_unforged or h.card_type == "weapon" or h.is_bulwark if hasattr(h, "is_bulwark") else (h.sanitize_forged or h.sanitize_unforged or h.card_type == "weapon"))
                for h in hand_specs
            )
            if (has_board_wipe_or_weapon_in_hand or sim.opp_bulwark > 0) and not sim.opp_immune:
                if sim.opp_bulwark > 0:
                    # Try single smallest ping to strip 1 Bulwark charge before casting big spells
                    smallest_m = min(
                        ((i, m) for i, m in enumerate(sim.my_minions) if m.hp > 0 and m.atk > 0 and m.swings_left > 0 and m.can_face),
                        key=lambda kv: kv[1].atk,
                        default=None,
                    )
                    if smallest_m is not None:
                        mi, fm = smallest_m
                        nxt = sim.clone()
                        nxt.my_minions[mi].swings_left -= 1
                        _apply_damage_to_opp_hero(nxt, fm.atk, from_board=True, base_board_portion=fm.orig_atk)
                        transitions.append(
                            (
                                92,
                                nxt,
                                _make_step("ATTACK", fm.entity_id, fm.name, opp_hero_id, opp_hero_name, 0, 0, "1攻频率破壁垒"),
                            )
                        )
                if has_board_wipe_or_weapon_in_hand:
                    # Swing all current ready minions / weapon before wiping board or overwriting weapon
                    swung, sw_steps = _greedy_finish_face(sim, my_hero_id, my_hero_name, opp_hero_id, opp_hero_name)
                    if sw_steps:
                        # Advance all swings in one macro-transition so DFS stays shallow
                        if nodes < MAX_NODES and time.perf_counter() < deadline:
                            if dfs(swung, path + sw_steps):
                                return True

        transitions.sort(key=lambda item: item[0], reverse=True)
        for _, nxt_state, step_dict in transitions:
            if dfs(nxt_state, path + [step_dict]):
                return True
        return False

    has_lethal = dfs(initial, [])
    return has_lethal, (lethal_path or []), best_face, best_hand_contrib


def nxt_hero_elusive(sim: _SimState, is_spell: bool) -> bool:
    return is_spell and sim.hero_elusive


# ---------------------------------------------------------------------------
# Incoming Enemy Lethal / Danger Estimator
# ---------------------------------------------------------------------------


def _estimate_incoming_danger(
    state: dict[str, Any],
    my_effective_hp: int,
) -> tuple[str, int, int, int]:
    """
    Compute `(danger_level, enemy_board_damage, enemy_post_taunt_damage, enemy_burst_estimate)`.
    Excludes Frozen enemies (miss next turn) and Dormant enemies (summoning sickness unless Charge).
    Simulates enemy trading through our active Taunts (with Divine Shield & Reborn).
    """
    opp_hero = state.get("opp_hero") or {}
    my_hero = state.get("my_hero") or {}
    opp_board = state.get("opp_board") or []
    my_board = state.get("my_board") or []

    # Individual enemy physical swings: list of [atk, remaining_hp, divine_shield, poisonous, is_hero, group_id]
    enemy_swings: list[list[Any]] = []
    ready_opp_minion_count = 0

    for idx, m in enumerate(opp_board):
        if m.get("kind", "minion") == "location" or "Location" in (m.get("tags") or []):
            continue
        tags = set(m.get("tags") or [])
        silenced = "Silenced" in tags
        text = "" if silenced else str(m.get("text") or "")

        if "Frozen" in tags or "Can't Attack" in tags or "Untouchable" in tags:
            continue
        if "Dormant" in tags and "Charge" not in tags and "冲锋" not in text:
            continue
        if not silenced and ("无法攻击。" in text or "无法进行攻击" in text or "can't attack." in text.lower()):
            continue
        if "Titan" in tags and safe_int(m.get("titan_abilities_used"), 3) < 3 and "can_attack" in m and not m["can_attack"]:
            continue

        atk = max(0, safe_int(m.get("atk"), 0))
        hp = max(1, safe_int(m.get("hp"), 1))
        if atk <= 0:
            continue
        ready_opp_minion_count += 1
        swings = _max_swings_from_tags_and_text(tags, text, silenced=silenced)
        pois = "Poisonous" in tags or (not silenced and "剧毒" in text)
        ds = "Divine Shield" in tags
        cant_face = not silenced and ("无法攻击英雄" in text or "can't attack heroes" in text.lower())
        for _ in range(swings):
            enemy_swings.append([atk, hp, ds, pois, False, idx, cant_face])

    # Enemy hero + weapon + hero power
    opp_tags = set(opp_hero.get("tags") or [])
    opp_frozen = "Frozen" in opp_tags or bool(opp_hero.get("frozen", False))
    opp_wep = opp_hero.get("weapon")
    opp_hp_Spec = _parse_hero_power(opp_hero)

    direct_bypass_dmg = 0
    hero_swing_atk = 0
    hero_swings_cnt = 0
    wep_pois = False

    if not opp_frozen:
        if opp_wep and safe_int(opp_wep.get("durability"), 0) > 0:
            w_atk = max(0, safe_int(opp_wep.get("atk"), 0))
            w_dur = safe_int(opp_wep.get("durability"), 1)
            w_tags = set(opp_wep.get("tags") or [])
            w_text = str(opp_wep.get("text") or "")
            w_max = _max_swings_from_tags_and_text(w_tags, w_text)
            innate_max = _max_swings_from_tags_and_text(opp_tags, "")
            eff_swings = min(w_dur, max(innate_max, w_max)) if innate_max == 1 else max(innate_max, w_max)
            hero_swing_atk = w_atk
            hero_swings_cnt = eff_swings
            wep_pois = "Poisonous" in w_tags or "剧毒" in w_text

        if opp_hp_Spec.hero_atk_gain > 0:
            hero_swing_atk += opp_hp_Spec.hero_atk_gain
            hero_swings_cnt = max(1, hero_swings_cnt)
        elif opp_hp_Spec.dagger_atk > 0 and hero_swing_atk == 0:
            hero_swing_atk = opp_hp_Spec.dagger_atk
            hero_swings_cnt = 1

        for _ in range(hero_swings_cnt):
            if hero_swing_atk > 0:
                enemy_swings.append([hero_swing_atk, 999, False, wep_pois, True, -1, False])

    my_tags = set(my_hero.get("tags") or [])
    if opp_hp_Spec.direct_dmg > 0 and "Immune" not in my_tags and "Elusive" not in my_tags:
        direct_bypass_dmg += opp_hp_Spec.direct_dmg

    raw_physical_face = sum(s[0] for s in enemy_swings if not s[6])
    enemy_board_damage = raw_physical_face + direct_bypass_dmg

    # Simulate clearing our active Taunt wall
    my_taunts: list[_EnemyMinion] = []
    for idx, m in enumerate(my_board):
        em = _build_enemy_minion(m, idx)
        if em is not None and em.active_taunt:
            my_taunts.append(em)

    avail = [list(s) for s in enemy_swings]
    dead_minion_groups: set[int] = set()

    for taunt in my_taunts:
        while taunt.active_taunt:
            live_candidates = [
                (i, s) for i, s in enumerate(avail) if s[5] not in dead_minion_groups
            ]
            if not live_candidates:
                break

            # Pop Divine Shield with smallest attack first (prefer cant_face attackers)
            if taunt.divine_shield:
                live_candidates.sort(key=lambda kv: (0 if kv[1][6] else 1, kv[1][0]))
                pick_i, pick_s = live_candidates[0]
            else:
                # Prefer Poisonous, else smallest single kill >= taunt.hp, else largest hit
                pois_cands = [kv for kv in live_candidates if kv[1][3]]
                if pois_cands:
                    pois_cands.sort(key=lambda kv: (0 if kv[1][6] else 1, kv[1][0]))
                    pick_i, pick_s = pois_cands[0]
                else:
                    kill_cands = [kv for kv in live_candidates if kv[1][0] >= taunt.hp]
                    if kill_cands:
                        kill_cands.sort(key=lambda kv: (0 if kv[1][6] else 1, kv[1][0]))
                        pick_i, pick_s = kill_cands[0]
                    else:
                        live_candidates.sort(key=lambda kv: (1 if kv[1][6] else 0, kv[1][0]), reverse=True)
                        pick_i, pick_s = live_candidates[0]

            avail.pop(pick_i)
            # Check if multi-swing enemy minion dies trading into our Taunt
            if not pick_s[4] and taunt.atk > 0:
                if pick_s[2]:
                    # Had Divine Shield -> loses shield on sibling swings of same group
                    for rem in avail:
                        if rem[5] == pick_s[5]:
                            rem[2] = False
                else:
                    rem_hp = pick_s[1] - (999 if taunt.poisonous else taunt.atk)
                    if rem_hp <= 0:
                        dead_minion_groups.add(pick_s[5])
                    else:
                        for rem in avail:
                            if rem[5] == pick_s[5]:
                                rem[1] = rem_hp

            _apply_damage_to_enemy_minion(
                None,  # type: ignore[arg-type]
                taunt,
                pick_s[0],
                poisonous=pick_s[3],
            )

    all_taunts_cleared = not any(t.active_taunt for t in my_taunts)
    my_bulwark = safe_int((my_hero.get("weapon") or {}).get("durability"), 0) if is_bulwark_weapon(my_hero.get("weapon")) else 0

    if not all_taunts_cleared:
        post_taunt_phys = 0
        rem_bulwark = my_bulwark
    else:
        face_hits = sorted(
            s[0] for s in avail if s[5] not in dead_minion_groups and not s[6]
        )
        bulwark_used = min(my_bulwark, len(face_hits))
        rem_bulwark = max(0, my_bulwark - bulwark_used)
        if bulwark_used > 0:
            face_hits = face_hits[bulwark_used:]
        post_taunt_phys = sum(face_hits)

    if "Immune" in my_tags:
        enemy_board_damage = 0
        enemy_post_taunt = 0
    else:
        if rem_bulwark > 0 and direct_bypass_dmg > 0:
            enemy_post_taunt = post_taunt_phys
        else:
            enemy_post_taunt = post_taunt_phys + direct_bypass_dmg

    # Class Meta Burst Estimate
    opp_class = str(opp_hero.get("name") or "Unknown")
    opp_sp = max(0, safe_int(opp_hero.get("spell_power"), 0))
    opp_max_mana = safe_int(opp_hero.get("max_mana"), max(1, safe_int(state.get("turn"), 1) // 2 + 1))
    opp_next_mana = min(10, max(1, opp_max_mana + 1 - safe_int(opp_hero.get("overload_owed"), 0)))
    opp_hand_cnt = safe_int(opp_hero.get("hand_count"), 4)

    class_base_map = {
        "Mage": 10 + opp_sp * 2,
        "Hunter": 8 + opp_sp,
        "Rogue": 9 + opp_sp,
        "Shaman": max(9 + opp_sp * 2, (3 * ready_opp_minion_count) if (opp_next_mana >= 5 and all_taunts_cleared) else 8),
        "Druid": max(7, (2 * (ready_opp_minion_count + 1)) if (opp_next_mana >= 3 and all_taunts_cleared) else 6),
        "Demonhunter": 8,
        "Demon Hunter": 8,
        "Paladin": 8,
        "Warrior": 8,
        "Warlock": 6,
        "Priest": 6,
        "Deathknight": 6,
        "Death Knight": 6,
    }
    raw_burst = class_base_map.get(opp_class, 6)
    for rev in state.get("opp_revealed_cards") or []:
        rcid = str(rev.get("card_id") or "")
        if rcid == "TTN_811":
            raw_burst = max(raw_burst, 14)
        elif rcid == "SC_758" and opp_next_mana >= 8:
            raw_burst = max(raw_burst, 12)

    mana_cap = opp_next_mana * 2
    burst_est = min(raw_burst, mana_cap)
    if opp_hand_cnt == 0:
        burst_est = min(burst_est, 5)

    if enemy_post_taunt >= my_effective_hp and my_effective_hp > 0:
        danger = "DEAD_ON_BOARD"
    elif enemy_board_damage >= my_effective_hp and my_effective_hp > 0:
        danger = "LETHAL_IF_TAUNT_SILENCED"
    elif (enemy_post_taunt + burst_est) >= my_effective_hp and my_effective_hp > 0:
        danger = "WITHIN_META_BURST"
    else:
        danger = "SAFE"

    return danger, enemy_board_damage, enemy_post_taunt, burst_est


# ---------------------------------------------------------------------------
# Grandmaster Sequencing Warnings & Suggested Trades
# ---------------------------------------------------------------------------


def _collect_sequencing_warnings(
    state: dict[str, Any],
    ice_block_candidate: bool,
) -> tuple[bool, list[str]]:
    my_hero = state.get("my_hero") or {}
    opp_hero = state.get("opp_hero") or {}
    my_hand = state.get("my_hand") or []
    my_board = state.get("my_board") or []
    avail_mana = safe_int(my_hero.get("mana"), 0)
    my_armor = safe_int(my_hero.get("armor"), 0)
    hand_size = max(len(my_hand), safe_int(my_hero.get("hand_count"), len(my_hand)))

    warnings: list[str] = []
    overdraw_risk = hand_size >= 9

    # 1. Secret probe reminder
    opp_secrets = opp_hero.get("secrets") or opp_hero.get("secret_details") or []
    if opp_secrets:
        warnings.append(
            "敌方挂有奥秘，请先用最低价值的法术/小随从/1攻频率探明奥秘（防法反/异议/冰冻/爆炸），再交核心牌！"
        )
    if ice_block_candidate:
        warnings.append("注意：敌方可能挂有寒冰屏障，请先破冰并留足生存！")

    # 2. Safety Goggles at 0 Armor BEFORE gaining armor
    has_goggles = any(
        str(c.get("card_id") or "") == "TOY_907" or "安全护目镜" in str(c.get("name") or "")
        for c in my_hand
    )
    has_other_armor = (
        any(
            (str(c.get("card_id") or "") != "TOY_907" and "安全护目镜" not in str(c.get("name") or ""))
            and ("护甲" in str(c.get("text") or "") or "Armor" in str(c.get("text") or ""))
            for c in my_hand
        )
        or ("护甲" in str((my_hero.get("hero_power") or {}).get("text") or ""))
        or ("全副武装" in str((my_hero.get("hero_power") or {}).get("name") or ""))
    )
    if has_goggles and my_armor == 0 and has_other_armor:
        warnings.append("当前护甲为0，请务必最先打出0费「安全护目镜」，切勿先叠甲导致其变回2费！")

    # 3. Information-first (draw / discover / dredge playable before committing flexible mana)
    info_names: list[str] = []
    for c in my_hand:
        if safe_int(c.get("cost"), 99) <= avail_mana:
            txt = str(c.get("text") or "")
            if any(kw in txt for kw in ("抽", "发现", "探底", "Draw", "Discover", "Dredge")):
                if "亡语" not in txt or "战吼" in txt:
                    info_names.append(str(c.get("name") or ""))
    for b in my_board:
        if b.get("kind") == "location" and "Cooldown" not in (b.get("tags") or []):
            txt = str(b.get("text") or "")
            if any(kw in txt for kw in ("抽", "发现", "探底", "Draw", "Discover", "Dredge")):
                info_names.append(str(b.get("name") or ""))
    if info_names:
        sample = "、".join(dict.fromkeys(n for n in info_names if n))[:36]
        warnings.append(f"信息优先原则：存在可用过牌/发现/探底（{sample}），非斩杀回合请优先获取未知信息再规划剩余费用。")

    # 4. Warp Drive (GDB_474) BEFORE launching Starship
    has_warp_drive = any(
        (str(c.get("card_id") or "") == "GDB_474" or "折跃驱动器" in str(c.get("name") or ""))
        and safe_int(c.get("cost"), 99) <= avail_mana
        for c in my_hand
    )
    has_starship_ctx = any(
        "星舰" in str(b.get("name") or "")
        or "星舰" in str(b.get("text") or "")
        or "Starship" in str(b.get("name") or "")
        or "Starship" in str(b.get("tags") or [])
        for b in my_board
    ) or bool(state.get("has_starship"))
    if has_warp_drive and (has_starship_ctx or any("星舰" in str(c.get("text") or "") for c in my_hand)):
        warnings.append("星舰牌序：请务必在发射星舰之前先打出「折跃驱动器」，以触发正在构筑星舰时的减2费效果！")

    # 5. Gear Shift (TTN_922) leftmost-2 hand warning
    gear_idx = next(
        (
            i
            for i, c in enumerate(my_hand)
            if str(c.get("card_id") or "") == "TTN_922" or "换挡漂移" in str(c.get("name") or "")
        ),
        None,
    )
    if gear_idx is not None:
        rem_cards = [c for i, c in enumerate(my_hand) if i != gear_idx]
        left_two = "、".join(str(c.get("name") or "?") for c in rem_cards[:2]) or "无"
        warnings.append(f"手牌位置警告：「换挡漂移」会将最左边的两张手牌（{left_two}）洗入牌库，若需保留请先打出！")

    # 6. Polkelt / Sphere of Sapience / Dredge anti-shuffle warning (Tradeable cards)
    has_tradeable = any(
        "可交易" in str(c.get("text") or "") or "Tradeable" in str(c.get("text") or "") or bool(c.get("tradeable"))
        for c in my_hand
    )
    deck_ordered = (
        any(str(p.get("card_id") or "") in _DECK_ORDER_CIDS or "探底" in str(p.get("text") or "") for p in (state.get("my_played_cards") or []))
        or str((my_hero.get("weapon") or {}).get("card_id") or "") == "SCH_259"
        or "感知宝珠" in str((my_hero.get("weapon") or {}).get("name") or "")
        or bool(state.get("deck_ordered"))
    )
    if has_tradeable and deck_ordered:
        warnings.append("反洗牌警告：牌库已完成排序/探底，切勿随意使用「可交易」洗牌，否则会打乱牌库顺序！")

    # 7. Harvester of Envy (REV_011) before stolen copies
    has_harvester_hand = any(
        str(c.get("card_id") or "") == "REV_011" or "嫉妒收割者" in str(c.get("name") or "")
        for c in my_hand
    )
    if has_harvester_hand:
        warnings.append("偷牌牌序：手中持有「嫉妒收割者」，请务必先令其站场再打出复制的敌方卡牌以偷取本体！")

    # 8. Temporary cards
    temp_names = [
        str(c.get("name") or "")
        for c in my_hand
        if bool(c.get("temporary"))
        or "临时" in str(c.get("text") or "")
        or "Temporary" in (c.get("tags") or [])
        or any("临时" in str(e.get("text") or "") or "临时" in str(e.get("name") or "") for e in (c.get("enchantments") or []))
    ]
    if temp_names:
        warnings.append(f"临时牌提醒：手牌中的「{'、'.join(temp_names)}」将在回合结束时弃掉，请优先使用！")

    # 9. Hand-size >= 9 overdraw warning
    if overdraw_risk:
        warnings.append(f"手牌上限预警：当前手牌已达 {hand_size}/10 张，谨防爆牌，先卸低费手牌再抽牌！")

    # 10. Deathrattle board-space >= 6 warning
    if len(my_board) >= 6 and any(
        "Deathrattle" in (b.get("tags") or [])
        or "Reborn" in (b.get("tags") or [])
        or "亡语" in str(b.get("text") or "")
        for b in my_board
    ):
        warnings.append(f"场面格子预警：当前已占 {len(my_board)}/7 格，触发亡语/复生前请注意腾出格子防止卡格子！")

    return overdraw_risk, warnings


def _compute_suggested_trades(
    my_minions: list[_FriendlyMinion],
    opp_minions: list[_EnemyMinion],
) -> list[str]:
    active_taunts = [e for e in opp_minions if e.active_taunt]
    legal_enemies = active_taunts if active_taunts else [e for e in opp_minions if e.targetable_by_attack]
    if not legal_enemies:
        return []

    suggestions: list[str] = []
    used_att: set[int] = set()
    used_def: set[int] = set()

    # Sort enemies by priority (Taunt, Spell Damage / High Priority, Atk)
    ordered_enemies = sorted(
        legal_enemies,
        key=lambda e: (1 if e.active_taunt else 0, 1 if e.high_priority else 0, e.atk, e.hp),
        reverse=True,
    )

    for em in ordered_enemies:
        if em.entity_id in used_def:
            continue
        best_pair: tuple[int, _FriendlyMinion, str] | None = None
        for fm in my_minions:
            if fm.entity_id in used_att or fm.hp <= 0 or fm.atk <= 0 or fm.swings_left <= 0:
                continue
            kills_em = (not em.divine_shield) and (fm.poisonous or fm.atk >= em.hp)
            survives = fm.divine_shield or fm.immune or (not em.poisonous and fm.hp > em.atk)

            score = 0
            label = ""
            if kills_em and fm.divine_shield and em.atk > 0:
                score = 100 + em.atk * 5 - fm.atk
                label = f"圣盾白吃：{fm.name}({fm.atk}/{fm.hp}) 无伤解掉 {em.name}({em.atk}/{em.hp})"
            elif kills_em and survives:
                score = 85 + em.atk * 5 + (15 if not fm.can_face else 0) - (fm.atk - em.hp)
                label = f"优势白吃：{fm.name}({fm.atk}/{fm.hp}) 吃掉 {em.name}({em.atk}/{em.hp}) 并存活"
            elif kills_em and not fm.can_face:
                score = 70 + em.atk * 4 - fm.atk
                label = f"突袭解场：{fm.name}({fm.atk}/{fm.hp}) 交换敌方 {em.name}({em.atk}/{em.hp})"
            elif kills_em and (em.high_priority or em.atk > fm.atk + 1 or em.active_taunt):
                score = 55 + em.atk * 3 - fm.atk
                label = f"以小换大：{fm.name}({fm.atk}/{fm.hp}) 换掉高危威胁 {em.name}({em.atk}/{em.hp})"
            elif em.divine_shield and fm.atk <= 2 and (survives or not fm.can_face):
                score = 45
                label = f"低攻破盾：{fm.name}({fm.atk}/{fm.hp}) 先破除 {em.name} 的圣盾"

            if score > 0 and (best_pair is None or score > best_pair[0]):
                best_pair = (score, fm, label)

        if best_pair is not None:
            _, chosen_fm, desc = best_pair
            used_att.add(chosen_fm.entity_id)
            if desc.startswith(("圣盾白吃", "优势白吃", "突袭解场", "以小换大")):
                used_def.add(em.entity_id)
            suggestions.append(desc)

    return suggestions[:4]


# ---------------------------------------------------------------------------
# Public Entrypoint
# ---------------------------------------------------------------------------


def analyze_tactics(state: dict[str, Any]) -> TacticalReport:
    """
    Run deterministic Grandmaster combat, lethal, anti-lethal, and sequencing analysis (< 5 ms).
    Compatible with both enriched state snapshots and minimal legacy dicts.
    """
    my_hero = state.get("my_hero") or {}
    opp_hero = state.get("opp_hero") or {}
    my_board_raw = state.get("my_board") or []
    opp_board_raw = state.get("opp_board") or []
    my_hand_raw = state.get("my_hand") or []

    my_hp = safe_int(my_hero.get("hp"), 30)
    my_armor = safe_int(my_hero.get("armor"), 0)
    my_effective_hp = max(0, my_hp + my_armor)

    opp_hp = safe_int(opp_hero.get("hp"), 30)
    opp_armor = safe_int(opp_hero.get("armor"), 0)
    opp_effective_hp = max(0, opp_hp + opp_armor)

    my_hero_id = resolve_entity_id(my_hero, 1001)
    opp_hero_id = resolve_entity_id(opp_hero, 1002)
    my_hero_name = str(my_hero.get("name") or "MyHero")
    opp_hero_name = str(opp_hero.get("name") or "OpponentHero")

    avail_mana = max(0, safe_int(my_hero.get("mana"), 0))
    initial_sp = max(0, safe_int(my_hero.get("spell_power"), 0))
    odyn_stacks = _detect_odyn_stacks(state)

    # Build friendly & enemy minion simulation models
    my_minions: list[_FriendlyMinion] = []
    for idx, m in enumerate(my_board_raw):
        fm = _build_friendly_minion(m, idx)
        if fm is not None:
            my_minions.append(fm)

    opp_minions: list[_EnemyMinion] = []
    for idx, m in enumerate(opp_board_raw):
        em = _build_enemy_minion(m, idx)
        if em is not None:
            opp_minions.append(em)

    # Reconcile readiness with `legal_options` if present
    playable_eids, legal_targets_map, attackable_eids = _extract_legal_target_map(state)
    no_enemy_taunt_now = not any(e.active_taunt for e in opp_minions)
    if playable_eids is not None and attackable_eids is not None:
        for fm in my_minions:
            if fm.atk > 0 and fm.entity_id not in attackable_eids:
                fm.swings_left = 0
            elif fm.entity_id in attackable_eids and no_enemy_taunt_now:
                tset = legal_targets_map.get(fm.entity_id)
                if tset is not None and len(tset) > 0 and opp_hero_id not in tset:
                    fm.can_face = False

    # Hero & Weapon coupling
    hero_tags = set(my_hero.get("tags") or [])
    hero_frozen = "Frozen" in hero_tags or bool(my_hero.get("frozen", False)) or "Can't Attack" in hero_tags
    hero_innate_max = _max_swings_from_tags_and_text(hero_tags, "")

    wep = my_hero.get("weapon")
    if wep and safe_int(wep.get("durability"), 0) > 0:
        wep_atk = max(0, safe_int(wep.get("atk"), 0))
        wep_dur = safe_int(wep.get("durability"), 1)
        wep_tags = set(wep.get("tags") or [])
        wep_text = str(wep.get("text") or "")
        wep_max = _max_swings_from_tags_and_text(wep_tags, wep_text)
        wep_pois = "Poisonous" in wep_tags or "剧毒" in wep_text
    else:
        wep_atk = 0
        wep_dur = 0
        wep_max = 1
        wep_pois = False

    raw_hero_atk = max(0, safe_int(my_hero.get("atk"), 0))
    hero_innate_atk = (raw_hero_atk - wep_atk) if (wep_dur > 0 and raw_hero_atk >= wep_atk) else raw_hero_atk
    cur_eff_max = max(hero_innate_max, wep_max if wep_dur > 0 else 1)

    if my_hero.get("num_attacks_this_turn") is not None:
        hero_attacks_used = max(0, safe_int(my_hero.get("num_attacks_this_turn"), 0))
    elif bool(my_hero.get("exhausted", False)) or "Exhausted" in hero_tags:
        hero_attacks_used = cur_eff_max
    elif my_hero.get("attack_budget") is not None:
        hb = max(0, safe_int(my_hero.get("attack_budget"), 0))
        if hb > 0:
            hero_attacks_used = max(0, cur_eff_max - hb)
        elif (hero_innate_atk + wep_atk) > 0 and not hero_frozen:
            hero_attacks_used = cur_eff_max
        else:
            hero_attacks_used = 0
    elif attackable_eids is not None and (hero_innate_atk + wep_atk) > 0 and my_hero_id not in attackable_eids:
        hero_attacks_used = cur_eff_max
    else:
        hero_attacks_used = 0

    if attackable_eids is not None and (hero_innate_atk + wep_atk) > 0 and my_hero_id not in attackable_eids:
        hero_attacks_used = max(hero_attacks_used, cur_eff_max)
    if my_hero.get("can_attack") is False and (hero_innate_atk + wep_atk) > 0:
        hero_attacks_used = max(hero_attacks_used, cur_eff_max)

    hero_cannot_face = bool(my_hero.get("cannot_attack_heroes", False))
    opp_tags = set(opp_hero.get("tags") or [])
    opp_immune = "Immune" in opp_tags or "Stealth" in opp_tags
    opp_elusive = "Elusive" in opp_tags
    opp_bulwark = safe_int((opp_hero.get("weapon") or {}).get("durability"), 0) if is_bulwark_weapon(opp_hero.get("weapon")) else 0

    # Ready on-board clock right now (before spending mana)
    ready_minion_clock = sum(fm.atk * fm.swings_left for fm in my_minions if fm.hp > 0 and fm.atk > 0 and fm.swings_left > 0 and fm.can_face)
    if not hero_frozen and not hero_cannot_face and (hero_innate_atk + wep_atk) > 0 and hero_attacks_used < cur_eff_max:
        rem_h_swings = cur_eff_max - hero_attacks_used
        if wep_dur > 0 and hero_innate_max == 1:
            # 1-durability Windfury weapon only swings ONCE unless hero has innate Windfury!
            rem_h_swings = min(rem_h_swings, wep_dur)
            ready_hero_clock = (hero_innate_atk + wep_atk) * rem_h_swings
        elif wep_dur > 0 and hero_innate_max > 1:
            w_hits = min(rem_h_swings, wep_dur)
            bare_hits = rem_h_swings - w_hits
            ready_hero_clock = (hero_innate_atk + wep_atk) * w_hits + hero_innate_atk * bare_hits
        else:
            ready_hero_clock = hero_innate_atk * rem_h_swings
    else:
        ready_hero_clock = 0
    ready_board_damage = ready_minion_clock + ready_hero_clock

    # Parse hand & hero power for lethal/burst search
    hand_specs = [_parse_hand_card(c, idx, initial_sp) for idx, c in enumerate(my_hand_raw)]
    if playable_eids is not None:
        # Filter out currently unplayable cards ONLY if no mana-gain / armor / discount card exists
        has_enabler = any(
            h.mana_gain > 0 or h.armor_gain > 0 or h.protoss_any_discount > 0 or h.protoss_minion_discount > 0
            for h in hand_specs
        )
        if not has_enabler:
            hand_specs = [h for h in hand_specs if h.entity_id in playable_eids or h.base_cost <= avail_mana]

    hp_spec = _parse_hero_power(my_hero)

    sim_init = _SimState(
        mana=avail_mana,
        my_armor=my_armor,
        hero_innate_atk=hero_innate_atk,
        orig_hero_total_atk=hero_innate_atk + (wep_atk if wep_dur > 0 else 0),
        hero_innate_max_swings=hero_innate_max,
        hero_attacks_used=hero_attacks_used,
        hero_frozen=hero_frozen,
        hero_elusive="Elusive" in hero_tags,
        wep_atk=wep_atk,
        wep_durability=wep_dur,
        wep_max_swings=wep_max,
        wep_poisonous=wep_pois,
        odyn_stacks=odyn_stacks,
        spell_power=initial_sp,
        board_slots_used=len(my_board_raw),
        cards_played=safe_int(my_hero.get("cards_played_this_turn"), 0),
        protoss_minion_disc=0,
        protoss_next_disc=0,
        hp_used=not hp_spec.usable,
        hp_is_artanis=False,
        opp_hp=opp_effective_hp,
        opp_bulwark=opp_bulwark,
        opp_immune=opp_immune,
        opp_elusive=opp_elusive,
        my_minions=my_minions,
        opp_minions=opp_minions,
        hand_used_mask=0,
        my_hp=my_hp,
        hero_cannot_attack_heroes=hero_cannot_face,
    )

    has_lethal, lethal_steps, best_face_dmg, best_hand_contrib = _search_lethal_and_burst(
        sim_init,
        hand_specs,
        hp_spec,
        my_hero_id,
        my_hero_name,
        opp_hero_id,
        opp_hero_name,
        opp_effective_hp,
    )

    # Guard against Deathrattle-Taunt spawners (Voidlord, Sludge Belcher, Khartut, Blob of Tar)
    if has_lethal and any(
        em.active_taunt and (
            em.card_id in ("LOOT_368", "FP1_012", "ULD_208", "TLC_468")
            or ("亡语" in str(raw_e.get("text") or "") and "嘲讽" in str(raw_e.get("text") or ""))
        )
        for em, raw_e in zip(opp_minions, [e for e in opp_board_raw if e.get("kind", "minion") == "minion"])
    ):
        has_lethal = False
        lethal_steps = []

    ice_block_cand = _detect_ice_block_candidate(state)
    if has_lethal and ice_block_cand and lethal_steps:
        ice_note = "注意：敌方可能挂有寒冰屏障，请先破冰并留足生存！"
        prev_note = lethal_steps[-1].get("note", "")
        lethal_steps[-1]["note"] = f"{prev_note}；{ice_note}" if prev_note else ice_note

    lethal_damage = best_face_dmg if has_lethal else 0
    max_face_damage = max(best_face_dmg, lethal_damage)
    hand_burst_damage = max(0, best_hand_contrib)

    danger_level, enemy_board_dmg, enemy_post_taunt_dmg, enemy_burst_est = _estimate_incoming_danger(
        state, my_effective_hp
    )
    overdraw_risk, seq_warnings = _collect_sequencing_warnings(state, ice_block_cand)
    suggested_trades = _compute_suggested_trades(my_minions, opp_minions)

    return TacticalReport(
        has_lethal=has_lethal,
        lethal_steps=lethal_steps,
        lethal_damage=lethal_damage,
        opp_effective_hp=opp_effective_hp,
        max_face_damage=max_face_damage,
        ready_board_damage=ready_board_damage,
        hand_burst_damage=hand_burst_damage,
        danger_level=danger_level,
        enemy_board_damage=enemy_board_dmg,
        enemy_post_taunt_damage=enemy_post_taunt_dmg,
        enemy_burst_estimate=enemy_burst_est,
        my_effective_hp=my_effective_hp,
        overdraw_risk=overdraw_risk,
        sequencing_warnings=seq_warnings,
        suggested_trades=suggested_trades,
    )
