"""Opponent hand tracking, Standard/Wild secret elimination engine, and archetype classification."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from hearthstone.enums import (
    BlockType,
    CardClass,
    CardType,
    GameTag,
    Step,
    Zone,
)
from hslog import packets
from hslog.player import coerce_to_entity_id

from .card_db import build_dbf_index, get_collectible_secrets
from .parser import (
    _get_optional_tag,
    card_description,
    card_name,
    clean_card_text,
    get_players,
    get_tag,
)

# 2026 Year of the Raptor / Core & Standard expansions
STANDARD_SECRET_SETS: frozenset[int] = frozenset(
    {1637, 1941, 1946, 1952, 1957, 1980, 1988, 1994}
)
VANILLA_CARD_SET = 1646

_QUEST_LIKE_TAG_IDS: tuple[int, ...] = tuple(
    int(getattr(GameTag, name))
    for name in ("QUEST", "QUESTLINE", "SIDE_QUEST", "SIGIL", "OBJECTIVE")
    if hasattr(GameTag, name)
)

# Canonical Secret Trigger Knowledge Base (matched by canonical base ID stripping CORE_ / VAN_ / WON_)
# Every collectible secret across Standard & Wild is mapped with exact Zero-False-Elimination preconditions.
_SPELL_COUNTER_BASES: frozenset[str] = frozenset({"EX1_287", "DMF_236", "AV_226"})
_MINION_COUNTER_BASES: frozenset[str] = frozenset({"MAW_006"})

_PROBE_ADVICE_BY_CLASS: dict[str, str] = {
    "Mage": (
        "先用低费非关键法术测【法术反制/法术共鸣】，再用低费随从测【异议/爆炸符文/镜像实体】，"
        "最后用小随从探脸或解场测【寒冰护体/秘法误导/绿洲盟军】，回合结束注意【无穷烈焰】。"
    ),
    "Hunter": (
        "先用低攻随从攻击测【冰冻陷阱/爆炸陷阱/游荡怪物】，施放法术前防【压感陷阱/冰霜陷阱/豹子戏法】，"
        "单回合出满三张牌前防【捕鼠陷阱/否决动议】。"
    ),
    "Paladin": (
        "先用1攻频率攻击测【崇高牺牲/自动防御矩阵/公正审判】，下高血大哥前先用小随从测【忏悔】，"
        "施放核心法术前先用低费法术测【古神在上】。"
    ),
    "Rogue": (
        "下随从前留解防【伏击/绑架】，施放法术注意【邪恶计谋/缠人处境】，"
        "单回合抽第二张牌防【蕉猾诡计】，用光法力值防【双面生意】。"
    ),
}


def _canonical_secret_key(card_id: str) -> str:
    if card_id.startswith("CORE_"):
        return card_id[5:]
    if card_id.startswith("VAN_"):
        return card_id[4:]
    if card_id == "WON_018":
        return "EX1_609"
    return card_id


def _coerce_pkt_entity_id(ref: Any, name_to_eid: dict[str, int]) -> int:
    if ref is None:
        return 0
    if isinstance(ref, int):
        return ref
    try:
        val = coerce_to_entity_id(ref)
        if val:
            return int(val)
    except Exception:
        pass
    name = getattr(ref, "name", None)
    if name and name in name_to_eid:
        return name_to_eid[name]
    if isinstance(ref, str) and ref in name_to_eid:
        return name_to_eid[ref]
    return 0


def _resolve_creator_label(
    entity: Any,
    entities_by_id: dict[int, Any],
    known_cids: dict[int, str],
    db: dict[str, Any],
    dbf_index: dict[int, Any],
) -> str:
    creator_dbid = _get_optional_tag(entity, "CREATOR_DBID")
    if creator_dbid:
        c_obj = dbf_index.get(creator_dbid)
        if c_obj is not None:
            return getattr(c_obj, "name", "") or getattr(c_obj, "id", "")
    creator_eid = _get_optional_tag(entity, "CREATOR") or _get_optional_tag(entity, "DISPLAYED_CREATOR")
    if creator_eid:
        c_ent = entities_by_id.get(creator_eid)
        c_cid = (getattr(c_ent, "card_id", None) if c_ent is not None else None) or known_cids.get(creator_eid, "")
        if c_cid:
            if c_cid in db:
                return db[c_cid].name or c_cid
            return c_cid
    if creator_dbid:
        return f"dbf:{creator_dbid}"
    return ""


def extract_opponent_hand(
    packet_tree: Any,
    exported_game: Any,
    opp_player_id: int,
    db: dict[str, Any],
) -> list[dict[str, Any]]:
    """
    Reconstruct every card currently in the opponent's hand (`Zone.HAND`),
    ordered left-to-right by `ZONE_POSITION`, including draw turn, mulligan keep status,
    Coin detection, creator provenance, Forge status, known identity, and attached buffs.
    """
    if exported_game is None:
        return []

    card_db = db if db is not None else {}
    dbf_index = build_dbf_index(card_db) if card_db else {}
    players = get_players(exported_game)
    name_to_eid = {p.name: int(p.id) for p in players if getattr(p, "name", None)}
    game_eid = int(getattr(exported_game, "id", 1) or 1)
    name_to_eid["GameEntity"] = game_eid

    opp_pl = next((p for p in players if p.player_id == opp_player_id), None)
    opp_pl_eid = int(opp_pl.id) if opp_pl is not None else 0
    opp_is_first = bool(opp_pl is not None and get_tag(opp_pl, GameTag.FIRST_PLAYER))

    entities_by_id: dict[int, Any] = {int(getattr(e, "id", 0)): e for e in exported_game.entities}

    # Index active Zone.PLAY enchantments attached to opponent hand entities
    enchantments_by_host: dict[int, list[dict[str, Any]]] = {}
    for ent in exported_game.entities:
        if get_tag(ent, GameTag.CARDTYPE) != CardType.ENCHANTMENT or get_tag(ent, GameTag.ZONE) != Zone.PLAY:
            continue
        attached = _get_optional_tag(ent, "ATTACHED")
        if not attached:
            continue
        cid = getattr(ent, "card_id", None) or ""
        text = card_description(ent, card_db)
        enchantments_by_host.setdefault(attached, []).append(
            {
                "card_id": cid,
                "name": card_name(ent, card_db),
                "text": text,
            }
        )

    current_turn = 0
    current_step = 0
    opp_mulligan_swapped_or_dealing = False
    had_pre_mulligan_deal = False

    sim_zone: dict[int, int] = {}
    sim_ctrl: dict[int, int] = {}
    known_cids: dict[int, str] = {}
    turn_entered_hand: dict[int, int] = {}
    entered_in_opening_deal: set[int] = set()
    created_in_hand_pos5_opening: set[int] = set()
    ever_forged: set[int] = set()

    forged_tag = int(getattr(GameTag, "FORGED", 3011))
    forge_rev_tag = int(getattr(GameTag, "FORGE_REVEALED", 3070))

    if packet_tree is not None:
        for pkt in packet_tree.recursive_iter():
            if isinstance(pkt, packets.CreateGame):
                g_tags = dict(pkt.tags)
                current_turn = int(g_tags.get(GameTag.TURN, 0) or 0)
                current_step = int(g_tags.get(GameTag.STEP, 0) or 0)

            elif isinstance(pkt, packets.FullEntity):
                eid = int(pkt.entity)
                t = dict(pkt.tags)
                z = int(t.get(GameTag.ZONE, 0) or 0)
                ctrl = int(t.get(GameTag.CONTROLLER, 0) or 0)
                zpos = int(t.get(GameTag.ZONE_POSITION, 0) or 0)
                sim_zone[eid] = z
                sim_ctrl[eid] = ctrl
                if pkt.card_id:
                    known_cids[eid] = pkt.card_id
                if t.get(forged_tag) or t.get(forge_rev_tag):
                    ever_forged.add(eid)
                if z == Zone.HAND:
                    turn_entered_hand[eid] = current_turn
                    if (
                        ctrl == opp_player_id
                        and not opp_is_first
                        and zpos == 5
                        and current_step in (
                            0,
                            Step.INVALID,
                            Step.BEGIN_FIRST,
                            Step.BEGIN_SHUFFLE,
                            Step.BEGIN_DRAW,
                            Step.BEGIN_MULLIGAN,
                        )
                        and not pkt.card_id
                    ):
                        created_in_hand_pos5_opening.add(eid)

            elif isinstance(pkt, (packets.ShowEntity, packets.ChangeEntity)):
                eid = _coerce_pkt_entity_id(pkt.entity, name_to_eid)
                if not eid:
                    continue
                t = dict(pkt.tags)
                prev_z = sim_zone.get(eid, 0)
                new_z = int(t.get(GameTag.ZONE, prev_z) or prev_z)
                ctrl = int(t.get(GameTag.CONTROLLER, sim_ctrl.get(eid, 0)) or 0)
                sim_ctrl[eid] = ctrl
                if pkt.card_id:
                    known_cids[eid] = pkt.card_id
                if t.get(forged_tag) or t.get(forge_rev_tag):
                    ever_forged.add(eid)

                if new_z == Zone.HAND and prev_z != Zone.HAND:
                    turn_entered_hand[eid] = current_turn
                    if prev_z == Zone.DECK and ctrl == opp_player_id:
                        if current_step in (
                            0,
                            Step.INVALID,
                            Step.BEGIN_FIRST,
                            Step.BEGIN_SHUFFLE,
                            Step.BEGIN_DRAW,
                        ):
                            had_pre_mulligan_deal = True
                            entered_in_opening_deal.add(eid)
                        elif (
                            current_step == Step.BEGIN_MULLIGAN
                            and not had_pre_mulligan_deal
                            and not opp_mulligan_swapped_or_dealing
                        ):
                            entered_in_opening_deal.add(eid)
                elif prev_z == Zone.HAND and new_z != Zone.HAND:
                    entered_in_opening_deal.discard(eid)
                    if current_step == Step.BEGIN_MULLIGAN and ctrl == opp_player_id:
                        opp_mulligan_swapped_or_dealing = True
                    if new_z == Zone.DECK:
                        known_cids.pop(eid, None)
                sim_zone[eid] = new_z

            elif isinstance(pkt, packets.HideEntity):
                eid = _coerce_pkt_entity_id(pkt.entity, name_to_eid)
                if eid and pkt.zone == Zone.DECK:
                    known_cids.pop(eid, None)
                    entered_in_opening_deal.discard(eid)

            elif isinstance(pkt, packets.TagChange):
                eid = _coerce_pkt_entity_id(pkt.entity, name_to_eid)
                if not eid:
                    continue
                if eid == game_eid:
                    if pkt.tag == GameTag.TURN:
                        current_turn = int(pkt.value)
                    elif pkt.tag == GameTag.STEP:
                        current_step = int(pkt.value)
                    continue

                if eid == opp_pl_eid and pkt.tag == GameTag.MULLIGAN_STATE:
                    # Mulligan.DEALING (2) / WAITING (3) / DONE (4)
                    if int(pkt.value) >= 2:
                        opp_mulligan_swapped_or_dealing = True

                if pkt.tag == GameTag.CONTROLLER:
                    sim_ctrl[eid] = int(pkt.value)
                elif pkt.tag in (forged_tag, forge_rev_tag) and pkt.value:
                    ever_forged.add(eid)
                elif pkt.tag == GameTag.ZONE:
                    prev_z = sim_zone.get(eid, 0)
                    new_z = int(pkt.value)
                    ctrl = sim_ctrl.get(eid, 0)
                    if new_z == Zone.HAND and prev_z != Zone.HAND:
                        turn_entered_hand[eid] = current_turn
                        if prev_z == Zone.DECK and ctrl == opp_player_id:
                            if current_step in (
                                0,
                                Step.INVALID,
                                Step.BEGIN_FIRST,
                                Step.BEGIN_SHUFFLE,
                                Step.BEGIN_DRAW,
                            ):
                                had_pre_mulligan_deal = True
                                entered_in_opening_deal.add(eid)
                            elif (
                                current_step == Step.BEGIN_MULLIGAN
                                and not had_pre_mulligan_deal
                                and not opp_mulligan_swapped_or_dealing
                            ):
                                entered_in_opening_deal.add(eid)
                    elif prev_z == Zone.HAND and new_z != Zone.HAND:
                        entered_in_opening_deal.discard(eid)
                        if current_step == Step.BEGIN_MULLIGAN and ctrl == opp_player_id:
                            opp_mulligan_swapped_or_dealing = True
                        if new_z == Zone.DECK:
                            known_cids.pop(eid, None)
                    sim_zone[eid] = new_z

    game_turn = get_tag(exported_game, GameTag.TURN)
    hand_cards: list[dict[str, Any]] = []

    for ent in exported_game.entities:
        if get_tag(ent, GameTag.CONTROLLER) != opp_player_id or get_tag(ent, GameTag.ZONE) != Zone.HAND:
            continue

        eid = int(getattr(ent, "id", 0))
        raw_cid = getattr(ent, "card_id", None) or known_cids.get(eid, "")
        is_coin = bool(
            _get_optional_tag(ent, "COIN_CARD")
            or raw_cid == "GAME_005"
            or eid in created_in_hand_pos5_opening
        )
        known_cid = raw_cid or ("GAME_005" if is_coin else "")
        if known_cid and known_cid in card_db:
            known_name = card_db[known_cid].name
        elif is_coin:
            known_name = "幸运币"
        else:
            known_name = known_cid

        if eid in turn_entered_hand:
            t_drawn = turn_entered_hand[eid]
            turns_held = max(0, game_turn - t_drawn)
        else:
            nth = _get_optional_tag(ent, "NUM_TURNS_IN_HAND")
            turns_held = max(0, nth)
            t_drawn = max(0, game_turn - turns_held)

        kept = bool((eid in entered_in_opening_deal) and not is_coin)
        forged = bool(
            eid in ever_forged
            or _get_optional_tag(ent, "FORGED")
            or _get_optional_tag(ent, "FORGE_REVEALED")
            or ent.tags.get(forged_tag, 0)
            or ent.tags.get(forge_rev_tag, 0)
        )
        temporary = bool(
            ent.tags.get(3630, 0)
            or _get_optional_tag(ent, "VALEERASHADOW")
            or _get_optional_tag(ent, "GHOSTLY")
            or _get_optional_tag(ent, "ONE_SIDED_GHOSTLY")
            or _get_optional_tag(ent, "EVIL_GLOW")
        )
        created_by = _resolve_creator_label(ent, entities_by_id, known_cids, card_db, dbf_index)

        zpos = get_tag(ent, GameTag.ZONE_POSITION)
        hand_cards.append(
            {
                "entity_id": eid,
                "slot": zpos,
                "zone_pos": zpos,
                "turn_drawn": t_drawn,
                "turns_held": turns_held,
                "kept_in_mulligan": kept,
                "is_coin": is_coin,
                "created_by": created_by,
                "forged": forged,
                "temporary": temporary,
                "known_card_id": known_cid,
                "known_name": known_name,
                "enchantments": enchantments_by_host.get(eid, []),
            }
        )

    hand_cards.sort(key=lambda c: (c["zone_pos"], c["entity_id"]))
    return hand_cards


@dataclass(slots=True)
class _SecretPoolEntry:
    canonical_key: str
    card_id: str
    name: str
    card_class: int
    text: str
    aliases: set[str] = field(default_factory=set)


def _build_secret_pool(db: dict[str, Any], format_type: str) -> list[_SecretPoolEntry]:
    if not db:
        return []
    is_standard = format_type in ("FT_STANDARD", "Standard")
    raw_secrets = get_collectible_secrets(db)

    grouped: dict[tuple[int, str], _SecretPoolEntry] = {}
    for card in raw_secrets:
        cset = int(getattr(card, "card_set", 0) or 0)
        cid = str(getattr(card, "id", "") or "")
        if not cid:
            continue
        if is_standard:
            if cset not in STANDARD_SECRET_SETS:
                continue
        else:
            if cset == VANILLA_CARD_SET or cid.startswith("VAN_"):
                continue

        cls_id = int(getattr(card, "card_class", 0) or 0)
        cname = str(getattr(card, "name", "") or "")
        canon = _canonical_secret_key(cid)
        group_key = (cls_id, cname or canon)

        desc = clean_card_text(getattr(card, "description", ""))
        existing = grouped.get(group_key)
        if existing is None:
            grouped[group_key] = _SecretPoolEntry(
                canonical_key=canon,
                card_id=cid,
                name=cname or cid,
                card_class=cls_id,
                text=desc,
                aliases={cid, canon},
            )
        else:
            existing.aliases.add(cid)
            existing.aliases.add(canon)
            # In Wild, prefer the non-CORE canonical ID as primary card_id if encountered
            if not is_standard and existing.card_id.startswith("CORE_") and not cid.startswith("CORE_"):
                existing.card_id = cid

    # Also register VAN_ aliases on existing Wild entries so sibling reveals match any variant
    if not is_standard:
        for card in raw_secrets:
            cid = str(getattr(card, "id", "") or "")
            cls_id = int(getattr(card, "card_class", 0) or 0)
            cname = str(getattr(card, "name", "") or "")
            group_key = (cls_id, cname or _canonical_secret_key(cid))
            if group_key in grouped:
                grouped[group_key].aliases.add(cid)

    return sorted(grouped.values(), key=lambda e: (e.card_class, e.card_id))


def _is_quest_like_tags(tags: dict[Any, Any], db_card: Any | None = None) -> bool:
    for tid in _QUEST_LIKE_TAG_IDS:
        if tags.get(tid):
            return True
    if db_card is not None:
        ctags = getattr(db_card, "tags", None) or {}
        for tid in _QUEST_LIKE_TAG_IDS:
            if ctags.get(tid):
                return True
    return False


def _is_secret_tags(tags: dict[Any, Any], db_card: Any | None = None) -> bool:
    if _is_quest_like_tags(tags, db_card):
        return False
    sec_tag = int(GameTag.SECRET)
    if tags.get(sec_tag) or tags.get(GameTag.SECRET):
        return True
    if db_card is not None:
        ctags = getattr(db_card, "tags", None) or {}
        if ctags.get(sec_tag) or ctags.get(GameTag.SECRET):
            return True
    # Minimal mock secret in Zone.SECRET without QUEST/SIGIL/OBJECTIVE tags
    if tags.get(GameTag.ZONE) == Zone.SECRET and tags.get(GameTag.CARDTYPE) != CardType.ENCHANTMENT:
        return True
    return False


def analyze_secrets(
    packet_tree: Any,
    exported_game: Any,
    my_player_id: int,
    opp_player_id: int,
    format_type: str,
    db: dict[str, Any],
) -> list[dict[str, Any]]:
    """
    Per-entity enemy Secret elimination engine with Standard/Wild auto-pool selection,
    unchosen `WAS_DISCOVER_OPTION` exclusion, Uniqueness Law, and all 5 Zero-False-Elimination guards.
    """
    if exported_game is None:
        return []

    card_db = db if db is not None else {}
    pool = _build_secret_pool(card_db, format_type)
    pool_by_canon: dict[str, list[_SecretPoolEntry]] = {}
    for entry in pool:
        pool_by_canon.setdefault(entry.canonical_key, []).append(entry)

    def _pool_for_class(cls_val: int) -> dict[str, _SecretPoolEntry]:
        if cls_val:
            matched = {e.card_id: e for e in pool if e.card_class == cls_val}
            if matched:
                return matched
        return {e.card_id: e for e in pool}

    # Find currently active enemy secret entities in `exported_game`
    current_opp_secret_ents: list[Any] = []
    for ent in exported_game.entities:
        if get_tag(ent, GameTag.CONTROLLER) != opp_player_id or get_tag(ent, GameTag.ZONE) != Zone.SECRET:
            continue
        cid = getattr(ent, "card_id", None) or ""
        db_card = card_db.get(cid) if cid else None
        if _is_secret_tags(ent.tags, db_card):
            current_opp_secret_ents.append(ent)

    if not current_opp_secret_ents:
        return []

    players = get_players(exported_game)
    name_to_eid = {p.name: int(p.id) for p in players if getattr(p, "name", None)}
    pid_by_pl_eid = {int(p.id): int(p.player_id) for p in players}
    game_eid = int(getattr(exported_game, "id", 1) or 1)
    name_to_eid["GameEntity"] = game_eid

    # Track per-secret state: candidate dict (card_id -> _SecretPoolEntry) and eliminated IDs
    secret_candidates: dict[int, dict[str, _SecretPoolEntry]] = {}
    secret_eliminated: dict[int, set[str]] = {}
    secret_turn_played: dict[int, int] = {}

    for ent in current_opp_secret_ents:
        sid = int(getattr(ent, "id", 0))
        cls_val = get_tag(ent, GameTag.CLASS)
        secret_candidates[sid] = _pool_for_class(cls_val)
        secret_eliminated[sid] = set()
        secret_turn_played[sid] = 0

    def _eliminate_by_canon_or_id(sid: int, target_key: str) -> None:
        cands = secret_candidates.get(sid)
        if not cands:
            return
        canon = _canonical_secret_key(target_key)
        to_remove = [
            cid
            for cid, entry in cands.items()
            if cid == target_key or entry.canonical_key == canon or target_key in entry.aliases
        ]
        for cid in to_remove:
            cands.pop(cid, None)
            secret_eliminated[sid].add(cid)

    # Track entities that ever entered Zone.SECRET or Zone.PLAY (for WAS_DISCOVER_OPTION check)
    ever_in_secret: set[int] = {int(getattr(e, "id", 0)) for e in current_opp_secret_ents}

    # Walk packet_tree if available to simulate exact chronological events & cascades
    if packet_tree is not None:
        sim_tags: dict[int, dict[int, int]] = {}
        sim_cids: dict[int, str] = {}
        turn_entered_play: dict[int, int] = {}
        turn_entered_hand: dict[int, int] = {}
        active_opp_secrets: set[int] = set()

        cur_turn = 0
        cur_step = 0
        cur_player = 0
        cards_played_this_turn = 0
        cards_drawn_this_turn = 0
        opp_hero_damaged_this_turn = False
        my_minion_dealt_3plus_ids: set[int] = set()

        def _sim_tag(eid: int, tag: Any, default: int = 0) -> int:
            return sim_tags.get(eid, {}).get(int(tag), default)

        def _sim_board_count(pid: int) -> int:
            loc_t = int(getattr(CardType, "LOCATION", 39))
            cnt = 0
            for eid, td in sim_tags.items():
                if td.get(int(GameTag.CONTROLLER)) == pid and td.get(int(GameTag.ZONE)) == Zone.PLAY:
                    if td.get(int(GameTag.CARDTYPE)) in (int(CardType.MINION), loc_t):
                        cnt += 1
            return cnt

        def _sim_minion_count(pid: int) -> int:
            cnt = 0
            for eid, td in sim_tags.items():
                if td.get(int(GameTag.CONTROLLER)) == pid and td.get(int(GameTag.ZONE)) == Zone.PLAY:
                    if td.get(int(GameTag.CARDTYPE)) == int(CardType.MINION) and not td.get(int(GameTag.DORMANT)):
                        cnt += 1
            return cnt

        def _sim_hand_count(pid: int) -> int:
            return sum(
                1
                for td in sim_tags.values()
                if td.get(int(GameTag.CONTROLLER)) == pid and td.get(int(GameTag.ZONE)) == Zone.HAND
            )

        def _sim_deck_count(pid: int) -> int:
            return sum(
                1
                for td in sim_tags.values()
                if td.get(int(GameTag.CONTROLLER)) == pid and td.get(int(GameTag.ZONE)) == Zone.DECK
            )

        def _sim_opp_has_known_minion_in_hand() -> bool:
            for eid, td in sim_tags.items():
                if td.get(int(GameTag.CONTROLLER)) == opp_player_id and td.get(int(GameTag.ZONE)) == Zone.HAND:
                    if td.get(int(GameTag.CARDTYPE)) == int(CardType.MINION):
                        return True
                    cid = sim_cids.get(eid, "")
                    if cid and cid in card_db and getattr(card_db[cid], "type", 0) == int(CardType.MINION):
                        return True
            return False

        def _sim_secrets_locked(sid: int | None = None) -> bool:
            sec_locked_tag = int(getattr(GameTag, "SECRET_LOCKED", 2676))
            if sid is not None and _sim_tag(sid, sec_locked_tag):
                return True
            for eid, td in sim_tags.items():
                if td.get(int(GameTag.ZONE)) == Zone.PLAY:
                    if sim_cids.get(eid) == "MAW_032":
                        return True
                    if td.get(int(GameTag.CONTROLLER)) == opp_player_id and td.get(sec_locked_tag):
                        return True
            return False

        def _sim_avail_mana(pid: int) -> tuple[int, int]:
            for pl_eid, mapped_pid in pid_by_pl_eid.items():
                if mapped_pid == pid:
                    res = _sim_tag(pl_eid, GameTag.RESOURCES)
                    used = _sim_tag(pl_eid, GameTag.RESOURCES_USED)
                    temp = _sim_tag(pl_eid, getattr(GameTag, "TEMP_RESOURCES", 295))
                    return max(0, res - used + temp), res
            return 0, 0

        def _on_secret_revealed(sid: int, revealed_cid: str) -> None:
            if not revealed_cid:
                return
            for other_sid in list(active_opp_secrets):
                if other_sid != sid and other_sid in secret_candidates:
                    _eliminate_by_canon_or_id(other_sid, revealed_cid)

        def _on_enter_secret_zone(sid: int) -> None:
            td = sim_tags.get(sid, {})
            if td.get(int(GameTag.CONTROLLER)) != opp_player_id:
                return
            cid = sim_cids.get(sid, "")
            if not _is_secret_tags(td, card_db.get(cid) if cid else None):
                return
            ever_in_secret.add(sid)
            active_opp_secrets.add(sid)
            if sid in secret_candidates:
                cls_val = td.get(int(GameTag.CLASS), 0)
                if cls_val:
                    secret_candidates[sid] = _pool_for_class(cls_val)
                secret_turn_played[sid] = cur_turn
            # Uniqueness against any already-revealed coexisting secret
            for other_sid in list(active_opp_secrets):
                if other_sid == sid:
                    continue
                other_cid = sim_cids.get(other_sid, "")
                if other_cid and sid in secret_candidates:
                    _eliminate_by_canon_or_id(sid, other_cid)
                if cid and other_sid in secret_candidates:
                    _eliminate_by_canon_or_id(other_sid, cid)

        # Pending deferred checks evaluated after sibling TRIGGER blocks settle
        pending_events: list[tuple[str, dict[str, Any], set[int]]] = []
        triggered_secret_canons_since_action: set[str] = set()

        def _flush_pending_events() -> None:
            if not pending_events:
                return
            events_copy = list(pending_events)
            pending_events.clear()
            fired = set(triggered_secret_canons_since_action)
            triggered_secret_canons_since_action.clear()

            for ev_kind, ctx, pre_sids in events_copy:
                target_sids = [
                    s for s in pre_sids if s in active_opp_secrets and s in secret_candidates and not _sim_secrets_locked(s)
                ]
                if not target_sids:
                    continue

                opp_board = ctx["opp_board"]
                opp_hand = ctx["opp_hand"]
                opp_deck = ctx["opp_deck"]
                my_board = ctx["my_board"]

                for sid in target_sids:
                    if ev_kind == "PLAY_SPELL":
                        spell_countered = bool(fired & _SPELL_COUNTER_BASES) or ctx.get("cant_play", False)
                        _eliminate_by_canon_or_id(sid, "EX1_287")
                        _eliminate_by_canon_or_id(sid, "DMF_236")
                        _eliminate_by_canon_or_id(sid, "AV_226")
                        if opp_hand < 10 and not spell_countered:
                            _eliminate_by_canon_or_id(sid, "UNG_024")
                        if ctx.get("opp_minions", 0) >= 1 and not spell_countered:
                            _eliminate_by_canon_or_id(sid, "DAL_570")
                        if not spell_countered:
                            if opp_board < 7:
                                _eliminate_by_canon_or_id(sid, "BT_003")
                                _eliminate_by_canon_or_id(sid, "KAR_004")
                                _eliminate_by_canon_or_id(sid, "REV_827")
                                if ctx.get("target_is_minion"):
                                    _eliminate_by_canon_or_id(sid, "tt_010")
                            if ctx.get("my_minions_after", ctx.get("my_minions", 0)) >= 1:
                                _eliminate_by_canon_or_id(sid, "ULD_152")
                            if opp_hand < 10:
                                _eliminate_by_canon_or_id(sid, "BT_709")
                            if ctx.get("entered_hand_this_turn") and opp_hand < 10:
                                _eliminate_by_canon_or_id(sid, "WW_422")

                    elif ev_kind == "PLAY_MINION":
                        minion_countered = bool(fired & _MINION_COUNTER_BASES) or ctx.get("cant_play", False)
                        _eliminate_by_canon_or_id(sid, "MAW_006")
                        if not minion_countered:
                            minion_alive = ctx.get("minion_alive_after", True)
                            if opp_hand < 10:
                                _eliminate_by_canon_or_id(sid, "ICC_082")
                                if ctx.get("entered_hand_this_turn"):
                                    _eliminate_by_canon_or_id(sid, "WW_422")
                            if opp_board < 7:
                                _eliminate_by_canon_or_id(sid, "BT_707")
                                if minion_alive:
                                    _eliminate_by_canon_or_id(sid, "EX1_294")
                                    _eliminate_by_canon_or_id(sid, "REV_828")
                                    _eliminate_by_canon_or_id(sid, "NX2_013")
                            if minion_alive:
                                _eliminate_by_canon_or_id(sid, "LOOT_101")
                                _eliminate_by_canon_or_id(sid, "CFM_620")
                                _eliminate_by_canon_or_id(sid, "EX1_609")
                                _eliminate_by_canon_or_id(sid, "EX1_379")
                                if ctx.get("my_minions_after", 0) >= 4:
                                    _eliminate_by_canon_or_id(sid, "LOE_027")
                            if ctx.get("opp_has_known_hand_minion"):
                                _eliminate_by_canon_or_id(sid, "CFM_026")

                    elif ev_kind == "PLAY_WEAPON":
                        if not ctx.get("cant_play", False):
                            if ctx.get("entered_hand_this_turn") and opp_hand < 10:
                                _eliminate_by_canon_or_id(sid, "WW_422")

                    elif ev_kind == "THREE_CARDS_PLAYED":
                        _eliminate_by_canon_or_id(sid, "MAW_010")
                        if opp_board < 7:
                            _eliminate_by_canon_or_id(sid, "GIL_577")
                            _eliminate_by_canon_or_id(sid, "BAR_550")
                        if opp_hand < 10:
                            _eliminate_by_canon_or_id(sid, "GIL_903")

                    elif ev_kind == "HERO_POWER":
                        _eliminate_by_canon_or_id(sid, "LOE_021")

                    elif ev_kind == "ATTACK":
                        atk_minion = ctx["attacker_is_minion"]
                        def_hero = ctx["defender_is_hero"]
                        def_minion = ctx["defender_is_minion"]
                        attack_altered = bool(fired) or ctx.get("redirected_or_aborted", False)

                        if opp_board < 7 and not attack_altered:
                            _eliminate_by_canon_or_id(sid, "EX1_130")
                        elif opp_board < 7 and not fired:
                            _eliminate_by_canon_or_id(sid, "EX1_130")

                        if atk_minion and not fired:
                            _eliminate_by_canon_or_id(sid, "EX1_611")
                            _eliminate_by_canon_or_id(sid, "JAIL_315")
                            _eliminate_by_canon_or_id(sid, "WC_033")

                        if def_hero:
                            if not fired:
                                _eliminate_by_canon_or_id(sid, "EX1_610")
                                _eliminate_by_canon_or_id(sid, "EX1_289")
                                if opp_board < 7:
                                    _eliminate_by_canon_or_id(sid, "LOOT_079")
                                total_minions = ctx.get("my_minions", 0) + ctx.get("opp_minions", 0)
                                if atk_minion or total_minions >= 1:
                                    _eliminate_by_canon_or_id(sid, "EX1_533")
                                if atk_minion:
                                    _eliminate_by_canon_or_id(sid, "EX1_594")
                                    if ctx.get("my_minions", 0) >= 2:
                                        _eliminate_by_canon_or_id(sid, "LOOT_210")
                            if not attack_altered:
                                if opp_board < 7:
                                    _eliminate_by_canon_or_id(sid, "AT_060")
                                if atk_minion:
                                    _eliminate_by_canon_or_id(sid, "ULD_239")
                                    if opp_board < 7:
                                        _eliminate_by_canon_or_id(sid, "REV_516")
                                        _eliminate_by_canon_or_id(sid, "DMF_513")

                        if def_minion and not fired:
                            _eliminate_by_canon_or_id(sid, "TTN_504")
                            _eliminate_by_canon_or_id(sid, "BT_042")
                            if not ctx.get("defender_had_divine_shield", False):
                                _eliminate_by_canon_or_id(sid, "BOT_908")
                            if opp_board < 7:
                                _eliminate_by_canon_or_id(sid, "EX1_554")
                                _eliminate_by_canon_or_id(sid, "ICC_200")
                                _eliminate_by_canon_or_id(sid, "BT_203")
                                _eliminate_by_canon_or_id(sid, "BAR_812")
                                _eliminate_by_canon_or_id(sid, "TRL_400")

                    elif ev_kind == "MY_MINION_DEALT_3PLUS":
                        if ctx.get("minion_survived", False):
                            _eliminate_by_canon_or_id(sid, "CS3_016")

                    elif ev_kind == "OPP_MINION_DIED":
                        if opp_board < 7:
                            _eliminate_by_canon_or_id(sid, "EX1_136")
                            _eliminate_by_canon_or_id(sid, "AT_002")
                            _eliminate_by_canon_or_id(sid, "TSC_929")
                            if ctx.get("played_prev_turn", False):
                                _eliminate_by_canon_or_id(sid, "TIME_620")
                        if ctx.get("opp_minions_remaining", 0) >= 1:
                            _eliminate_by_canon_or_id(sid, "FP1_020")
                        if opp_hand < 10:
                            _eliminate_by_canon_or_id(sid, "FP1_018")
                            _eliminate_by_canon_or_id(sid, "CFM_800")
                            _eliminate_by_canon_or_id(sid, "LOOT_204")

                    elif ev_kind == "OPP_HERO_DAMAGED":
                        _eliminate_by_canon_or_id(sid, "EX1_132")
                        _eliminate_by_canon_or_id(sid, "LOOT_214")
                        if ctx.get("fatal", False):
                            _eliminate_by_canon_or_id(sid, "EX1_295")

                    elif ev_kind == "SECOND_CARD_DRAWN":
                        _eliminate_by_canon_or_id(sid, "YOP_017")

                    elif ev_kind == "ALL_MANA_SPENT":
                        if opp_hand < 10:
                            _eliminate_by_canon_or_id(sid, "REV_825")

                    elif ev_kind == "MY_TURN_END":
                        if ctx.get("my_avail_mana", 1) == 0 and opp_board < 7:
                            _eliminate_by_canon_or_id(sid, "JAM_003")
                        if ctx.get("my_minions", 0) >= 1:
                            _eliminate_by_canon_or_id(sid, "END_024")
                        if not ctx.get("opp_hero_damaged", False) and opp_hand < 10:
                            _eliminate_by_canon_or_id(sid, "DMF_107")
                        if ctx.get("cards_played", 0) >= 1 and opp_hand < 10:
                            _eliminate_by_canon_or_id(sid, "SCH_706")

                    elif ev_kind == "OPP_TURN_START":
                        _eliminate_by_canon_or_id(sid, "MAW_018")
                        if ctx.get("opp_minions", 0) >= 1:
                            _eliminate_by_canon_or_id(sid, "AT_073")
                            if opp_board < 7:
                                _eliminate_by_canon_or_id(sid, "DEEP_000")
                        if ctx.get("opp_minions", 0) >= 2 and opp_board < 7:
                            _eliminate_by_canon_or_id(sid, "DMF_123")

        def _walk_packet(pkt: Any, depth: int = 0) -> None:
            nonlocal cur_turn, cur_step, cur_player
            nonlocal cards_played_this_turn, cards_drawn_this_turn, opp_hero_damaged_this_turn

            if isinstance(pkt, packets.CreateGame):
                sim_tags[int(pkt.entity)] = {int(k): int(v) for k, v in pkt.tags}
                cur_turn = _sim_tag(int(pkt.entity), GameTag.TURN)
                cur_step = _sim_tag(int(pkt.entity), GameTag.STEP)
                for pl_pkt in pkt.players:
                    peid = _coerce_pkt_entity_id(pl_pkt.entity, name_to_eid)
                    sim_tags[peid] = {int(k): int(v) for k, v in pl_pkt.tags}
                    if _sim_tag(peid, GameTag.CURRENT_PLAYER):
                        cur_player = int(pl_pkt.player_id)

            elif isinstance(pkt, packets.FullEntity):
                eid = int(pkt.entity)
                td = {int(k): int(v) for k, v in pkt.tags}
                sim_tags[eid] = td
                if pkt.card_id:
                    sim_cids[eid] = pkt.card_id
                z = td.get(int(GameTag.ZONE), 0)
                if z == Zone.PLAY:
                    turn_entered_play[eid] = cur_turn
                elif z == Zone.HAND:
                    turn_entered_hand[eid] = cur_turn
                elif z == Zone.SECRET:
                    _on_enter_secret_zone(eid)

            elif isinstance(pkt, (packets.ShowEntity, packets.ChangeEntity)):
                eid = _coerce_pkt_entity_id(pkt.entity, name_to_eid)
                if not eid:
                    return
                td = sim_tags.setdefault(eid, {})
                prev_z = td.get(int(GameTag.ZONE), 0)
                for k, v in pkt.tags:
                    td[int(k)] = int(v)
                if pkt.card_id:
                    sim_cids[eid] = pkt.card_id
                    if eid in active_opp_secrets:
                        _on_secret_revealed(eid, pkt.card_id)
                new_z = td.get(int(GameTag.ZONE), prev_z)
                if new_z != prev_z:
                    if new_z == Zone.PLAY:
                        turn_entered_play[eid] = cur_turn
                    elif new_z == Zone.HAND:
                        turn_entered_hand[eid] = cur_turn
                    elif new_z == Zone.SECRET:
                        _on_enter_secret_zone(eid)
                    if prev_z == Zone.SECRET and new_z != Zone.SECRET:
                        active_opp_secrets.discard(eid)

            elif isinstance(pkt, packets.HideEntity):
                eid = _coerce_pkt_entity_id(pkt.entity, name_to_eid)
                if eid in sim_tags:
                    prev_z = sim_tags[eid].get(int(GameTag.ZONE), 0)
                    sim_tags[eid][int(GameTag.ZONE)] = int(pkt.zone)
                    if prev_z == Zone.SECRET and int(pkt.zone) != Zone.SECRET:
                        active_opp_secrets.discard(eid)

            elif isinstance(pkt, packets.TagChange):
                eid = _coerce_pkt_entity_id(pkt.entity, name_to_eid)
                if not eid:
                    return
                tag_id = int(pkt.tag)
                val = int(pkt.value)
                td = sim_tags.setdefault(eid, {})
                prev_val = td.get(tag_id, 0)
                td[tag_id] = val

                if eid == game_eid:
                    if tag_id == int(GameTag.TURN) and val != prev_val:
                        _flush_pending_events()
                        cur_turn = val
                        cards_played_this_turn = 0
                        cards_drawn_this_turn = 0
                        opp_hero_damaged_this_turn = False
                        my_minion_dealt_3plus_ids.clear()
                    elif tag_id == int(GameTag.STEP) and val != prev_val:
                        # End of my turn -> test MY_TURN_END secrets
                        if val == int(Step.MAIN_END) and cur_player == my_player_id and active_opp_secrets:
                            avail_m, _ = _sim_avail_mana(my_player_id)
                            pending_events.append(
                                (
                                    "MY_TURN_END",
                                    {
                                        "opp_board": _sim_board_count(opp_player_id),
                                        "opp_hand": _sim_hand_count(opp_player_id),
                                        "opp_deck": _sim_deck_count(opp_player_id),
                                        "my_board": _sim_board_count(my_player_id),
                                        "my_minions": _sim_minion_count(my_player_id),
                                        "my_avail_mana": avail_m,
                                        "opp_hero_damaged": opp_hero_damaged_this_turn,
                                        "cards_played": cards_played_this_turn,
                                    },
                                    set(active_opp_secrets),
                                )
                            )
                        # Start of opponent's turn -> test OPP_TURN_START secrets
                        elif val == int(Step.MAIN_ACTION) and cur_player == opp_player_id and active_opp_secrets:
                            _flush_pending_events()
                            pending_events.append(
                                (
                                    "OPP_TURN_START",
                                    {
                                        "opp_board": _sim_board_count(opp_player_id),
                                        "opp_hand": _sim_hand_count(opp_player_id),
                                        "opp_deck": _sim_deck_count(opp_player_id),
                                        "my_board": _sim_board_count(my_player_id),
                                        "opp_minions": _sim_minion_count(opp_player_id),
                                    },
                                    set(active_opp_secrets),
                                )
                            )
                        cur_step = val
                    return

                if eid in pid_by_pl_eid and tag_id == int(GameTag.CURRENT_PLAYER) and val == 1:
                    _flush_pending_events()
                    cur_player = pid_by_pl_eid[eid]
                    return

                # Track All Mana Spent on my turn
                if (
                    eid in pid_by_pl_eid
                    and pid_by_pl_eid[eid] == my_player_id
                    and cur_player == my_player_id
                    and cur_step == int(Step.MAIN_ACTION)
                    and tag_id in (int(GameTag.RESOURCES_USED), int(getattr(GameTag, "TEMP_RESOURCES", 295)))
                    and active_opp_secrets
                ):
                    avail_m, max_m = _sim_avail_mana(my_player_id)
                    if avail_m == 0 and (max_m > 0 or val > 0):
                        pending_events.append(
                            (
                                "ALL_MANA_SPENT",
                                {
                                    "opp_board": _sim_board_count(opp_player_id),
                                    "opp_hand": _sim_hand_count(opp_player_id),
                                    "opp_deck": _sim_deck_count(opp_player_id),
                                    "my_board": _sim_board_count(my_player_id),
                                },
                                set(active_opp_secrets),
                            )
                        )

                # Track Zone transitions
                if tag_id == int(GameTag.ZONE) and val != prev_val:
                    ctrl = td.get(int(GameTag.CONTROLLER), 0)
                    if val == Zone.PLAY:
                        turn_entered_play[eid] = cur_turn
                    elif val == Zone.HAND:
                        turn_entered_hand[eid] = cur_turn
                        # Card drawn from DECK to HAND on my turn (after Mulligan)
                        if (
                            prev_val == Zone.DECK
                            and ctrl == my_player_id
                            and cur_player == my_player_id
                            and cur_step not in (
                                0,
                                int(Step.INVALID),
                                int(Step.BEGIN_FIRST),
                                int(Step.BEGIN_SHUFFLE),
                                int(Step.BEGIN_DRAW),
                                int(Step.BEGIN_MULLIGAN),
                            )
                        ):
                            cards_drawn_this_turn += 1
                            if cards_drawn_this_turn >= 2 and active_opp_secrets:
                                pending_events.append(
                                    (
                                        "SECOND_CARD_DRAWN",
                                        {
                                            "opp_board": _sim_board_count(opp_player_id),
                                            "opp_hand": _sim_hand_count(opp_player_id),
                                            "opp_deck": _sim_deck_count(opp_player_id),
                                            "my_board": _sim_board_count(my_player_id),
                                        },
                                        set(active_opp_secrets),
                                    )
                                )
                    elif val == Zone.SECRET:
                        _on_enter_secret_zone(eid)

                    if prev_val == Zone.SECRET and val != Zone.SECRET:
                        active_opp_secrets.discard(eid)

                    # Enemy minion died on my turn
                    if (
                        prev_val == Zone.PLAY
                        and val == Zone.GRAVEYARD
                        and ctrl == opp_player_id
                        and td.get(int(GameTag.CARDTYPE)) == int(CardType.MINION)
                        and cur_player == my_player_id
                        and active_opp_secrets
                    ):
                        t_play = turn_entered_play.get(eid, -99)
                        pending_events.append(
                            (
                                "OPP_MINION_DIED",
                                {
                                    "opp_board": _sim_board_count(opp_player_id),
                                    "opp_hand": _sim_hand_count(opp_player_id),
                                    "opp_deck": _sim_deck_count(opp_player_id),
                                    "my_board": _sim_board_count(my_player_id),
                                    "opp_minions_remaining": _sim_minion_count(opp_player_id),
                                    "played_prev_turn": (cur_turn > 0 and t_play == cur_turn - 1),
                                },
                                set(active_opp_secrets),
                            )
                        )

                # Track Opponent Hero taking damage (HP damage OR Armor reduction) on my turn
                hero_lost_hp = tag_id == int(GameTag.DAMAGE) and val > prev_val
                hero_lost_armor = tag_id == int(GameTag.ARMOR) and val < prev_val
                if (
                    (hero_lost_hp or hero_lost_armor)
                    and td.get(int(GameTag.CONTROLLER)) == opp_player_id
                    and td.get(int(GameTag.CARDTYPE)) == int(CardType.HERO)
                    and td.get(int(GameTag.ZONE)) == Zone.PLAY
                    and cur_player == my_player_id
                ):
                    opp_hero_damaged_this_turn = True
                    if active_opp_secrets:
                        max_hp = td.get(int(GameTag.HEALTH), 30)
                        cur_dmg = td.get(int(GameTag.DAMAGE), 0)
                        pending_events.append(
                            (
                                "OPP_HERO_DAMAGED",
                                {
                                    "opp_board": _sim_board_count(opp_player_id),
                                    "opp_hand": _sim_hand_count(opp_player_id),
                                    "opp_deck": _sim_deck_count(opp_player_id),
                                    "my_board": _sim_board_count(my_player_id),
                                    "fatal": hero_lost_hp and cur_dmg >= max_hp,
                                },
                                set(active_opp_secrets),
                            )
                        )

            elif isinstance(pkt, packets.Block):
                btype = pkt.type
                b_eid = _coerce_pkt_entity_id(pkt.entity, name_to_eid)
                b_target = _coerce_pkt_entity_id(pkt.target, name_to_eid)

                # Flush previous action's deferred events when a brand-new top-level PLAY or ATTACK starts
                if depth == 0 and btype in (BlockType.PLAY, BlockType.ATTACK):
                    _flush_pending_events()

                # Detect enemy secret TRIGGER block!
                if btype == BlockType.TRIGGER and (
                    b_eid in active_opp_secrets
                    or (
                        _sim_tag(b_eid, GameTag.CONTROLLER) == opp_player_id
                        and _is_secret_tags(sim_tags.get(b_eid, {}), card_db.get(sim_cids.get(b_eid, "")))
                    )
                ):
                    for sub_p in pkt.packets:
                        _walk_packet(sub_p, depth + 1)
                    rev_cid = sim_cids.get(b_eid, "")
                    if rev_cid:
                        triggered_secret_canons_since_action.add(_canonical_secret_key(rev_cid))
                        _on_secret_revealed(b_eid, rev_cid)
                    return

                if btype == BlockType.PLAY and _sim_tag(b_eid, GameTag.CONTROLLER) == my_player_id and cur_player == my_player_id:
                    pre_sids = set(active_opp_secrets)
                    zone_before = _sim_tag(b_eid, GameTag.ZONE)
                    ct_before = _sim_tag(b_eid, GameTag.CARDTYPE)
                    if not ct_before:
                        cid_b = sim_cids.get(b_eid, "")
                        if cid_b and cid_b in card_db:
                            ct_before = int(getattr(card_db[cid_b], "type", 0) or 0)

                    opp_board_before = _sim_board_count(opp_player_id)
                    opp_minions_before = _sim_minion_count(opp_player_id)
                    my_minions_before = _sim_minion_count(my_player_id)
                    opp_hand_before = _sim_hand_count(opp_player_id)
                    opp_deck_before = _sim_deck_count(opp_player_id)
                    opp_known_hand_minion = _sim_opp_has_known_minion_in_hand()
                    target_is_minion = bool(
                        b_target and _sim_tag(b_target, GameTag.CARDTYPE) == int(CardType.MINION)
                    )
                    entered_this_turn = (
                        cur_turn > 0 and turn_entered_hand.get(b_eid, -1) == cur_turn
                    )

                    for sub_p in pkt.packets:
                        _walk_packet(sub_p, depth + 1)

                    cant_play = bool(_sim_tag(b_eid, getattr(GameTag, "CANT_PLAY", 231)))
                    ct_final = ct_before or _sim_tag(b_eid, GameTag.CARDTYPE)

                    if ct_final == int(CardType.HERO_POWER):
                        if pre_sids:
                            pending_events.append(
                                (
                                    "HERO_POWER",
                                    {
                                        "opp_board": opp_board_before,
                                        "opp_hand": opp_hand_before,
                                        "opp_deck": opp_deck_before,
                                        "my_board": _sim_board_count(my_player_id),
                                    },
                                    pre_sids,
                                )
                            )
                    elif zone_before == Zone.HAND:
                        cards_played_this_turn += 1
                        if pre_sids:
                            if ct_final == int(CardType.SPELL):
                                pending_events.append(
                                    (
                                        "PLAY_SPELL",
                                        {
                                            "opp_board": opp_board_before,
                                            "opp_minions": opp_minions_before,
                                            "my_minions": my_minions_before,
                                            "my_minions_after": _sim_minion_count(my_player_id),
                                            "opp_hand": opp_hand_before,
                                            "opp_deck": opp_deck_before,
                                            "my_board": _sim_board_count(my_player_id),
                                            "target_is_minion": target_is_minion,
                                            "entered_hand_this_turn": entered_this_turn,
                                            "cant_play": cant_play,
                                        },
                                        pre_sids,
                                    )
                                )
                            elif ct_final == int(CardType.MINION):
                                minion_alive = (
                                    _sim_tag(b_eid, GameTag.ZONE) == Zone.PLAY
                                    and _sim_tag(b_eid, GameTag.CARDTYPE) == int(CardType.MINION)
                                )
                                pending_events.append(
                                    (
                                        "PLAY_MINION",
                                        {
                                            "opp_board": opp_board_before,
                                            "opp_hand": opp_hand_before,
                                            "opp_deck": opp_deck_before,
                                            "my_board": _sim_board_count(my_player_id),
                                            "my_minions_after": _sim_minion_count(my_player_id),
                                            "minion_alive_after": minion_alive,
                                            "opp_has_known_hand_minion": opp_known_hand_minion,
                                            "entered_hand_this_turn": entered_this_turn,
                                            "cant_play": cant_play,
                                        },
                                        pre_sids,
                                    )
                                )
                            elif ct_final == int(CardType.WEAPON):
                                pending_events.append(
                                    (
                                        "PLAY_WEAPON",
                                        {
                                            "opp_board": opp_board_before,
                                            "opp_hand": opp_hand_before,
                                            "opp_deck": opp_deck_before,
                                            "my_board": _sim_board_count(my_player_id),
                                            "entered_hand_this_turn": entered_this_turn,
                                            "cant_play": cant_play,
                                        },
                                        pre_sids,
                                    )
                                )

                            if cards_played_this_turn == 3:
                                pending_events.append(
                                    (
                                        "THREE_CARDS_PLAYED",
                                        {
                                            "opp_board": _sim_board_count(opp_player_id),
                                            "opp_hand": _sim_hand_count(opp_player_id),
                                            "opp_deck": _sim_deck_count(opp_player_id),
                                            "my_board": _sim_board_count(my_player_id),
                                        },
                                        set(active_opp_secrets) & pre_sids,
                                    )
                                )
                    return

                if (
                    btype == BlockType.ATTACK
                    and _sim_tag(b_eid, GameTag.CONTROLLER) == my_player_id
                    and cur_player == my_player_id
                ):
                    pre_sids = set(active_opp_secrets)
                    atk_is_minion = _sim_tag(b_eid, GameTag.CARDTYPE) == int(CardType.MINION)
                    def_is_hero = bool(b_target and _sim_tag(b_target, GameTag.CARDTYPE) == int(CardType.HERO))
                    def_is_minion = bool(b_target and _sim_tag(b_target, GameTag.CARDTYPE) == int(CardType.MINION))
                    def_had_ds = bool(b_target and _sim_tag(b_target, GameTag.DIVINE_SHIELD))
                    def_dmg_before = _sim_tag(b_target, GameTag.DAMAGE) if b_target else 0
                    def_armor_before = _sim_tag(b_target, GameTag.ARMOR) if b_target else 0
                    opp_board_before = _sim_board_count(opp_player_id)
                    opp_minions_before = _sim_minion_count(opp_player_id)
                    my_minions_before = _sim_minion_count(my_player_id)
                    opp_hand_before = _sim_hand_count(opp_player_id)
                    opp_deck_before = _sim_deck_count(opp_player_id)

                    for sub_p in pkt.packets:
                        _walk_packet(sub_p, depth + 1)

                    final_def = _sim_tag(game_eid, getattr(GameTag, "PROPOSED_DEFENDER", 37))
                    attacker_in_play = _sim_tag(b_eid, GameTag.ZONE) == Zone.PLAY
                    redirected_or_aborted = (
                        not attacker_in_play
                        or (final_def not in (0, b_target))
                    )

                    if pre_sids:
                        pending_events.append(
                            (
                                "ATTACK",
                                {
                                    "attacker_is_minion": atk_is_minion,
                                    "defender_is_hero": def_is_hero,
                                    "defender_is_minion": def_is_minion,
                                    "defender_had_divine_shield": def_had_ds,
                                    "redirected_or_aborted": redirected_or_aborted,
                                    "opp_board": opp_board_before,
                                    "opp_minions": opp_minions_before,
                                    "my_minions": my_minions_before,
                                    "opp_hand": opp_hand_before,
                                    "opp_deck": opp_deck_before,
                                    "my_board": _sim_board_count(my_player_id),
                                },
                                pre_sids,
                            )
                        )
                        if atk_is_minion and b_target and not redirected_or_aborted:
                            dealt = (
                                (_sim_tag(b_target, GameTag.DAMAGE) - def_dmg_before)
                                + max(0, def_armor_before - _sim_tag(b_target, GameTag.ARMOR))
                            )
                            survived = (
                                _sim_tag(b_eid, GameTag.ZONE) == Zone.PLAY
                                and (_sim_tag(b_eid, GameTag.HEALTH) - _sim_tag(b_eid, GameTag.DAMAGE)) > 0
                            )
                            if dealt >= 3 and survived:
                                pending_events.append(
                                    (
                                        "MY_MINION_DEALT_3PLUS",
                                        {
                                            "opp_board": _sim_board_count(opp_player_id),
                                            "opp_hand": _sim_hand_count(opp_player_id),
                                            "opp_deck": _sim_deck_count(opp_player_id),
                                            "my_board": _sim_board_count(my_player_id),
                                            "minion_survived": True,
                                        },
                                        set(active_opp_secrets) & pre_sids,
                                    )
                                )
                    return

                for sub_p in pkt.packets:
                    _walk_packet(sub_p, depth + 1)

        for top_pkt in packet_tree.packets:
            _walk_packet(top_pkt, 0)
        _flush_pending_events()

    # Static & final pass over `exported_game`:
    # 1. Exclude unchosen `WAS_DISCOVER_OPTION == 1` secrets in GRAVEYARD / SETASIDE / REMOVEDFROMGAME
    for ent in exported_game.entities:
        if get_tag(ent, GameTag.CONTROLLER) != opp_player_id:
            continue
        eid = int(getattr(ent, "id", 0))
        zone = get_tag(ent, GameTag.ZONE)
        if zone not in (Zone.GRAVEYARD, Zone.SETASIDE, Zone.REMOVEDFROMGAME):
            continue
        if not _get_optional_tag(ent, "WAS_DISCOVER_OPTION"):
            continue
        if _get_optional_tag(ent, "JUST_PLAYED") or _get_optional_tag(ent, "NUM_TURNS_IN_PLAY") or eid in ever_in_secret:
            continue
        cid = getattr(ent, "card_id", None) or ""
        if not cid:
            continue

        disc_creator = _get_optional_tag(ent, "CREATOR")
        if disc_creator:
            for s_ent in current_opp_secret_ents:
                if _get_optional_tag(s_ent, "CREATOR") == disc_creator:
                    _eliminate_by_canon_or_id(int(s_ent.id), cid)

    # 2. Enforce Uniqueness Law for any currently revealed sibling secrets in Zone.SECRET
    for s_ent in current_opp_secret_ents:
        sid = int(getattr(s_ent, "id", 0))
        known_cid = getattr(s_ent, "card_id", None) or ""
        if known_cid:
            # Narrow self to known card_id
            cands = secret_candidates.get(sid, {})
            canon = _canonical_secret_key(known_cid)
            keep = {
                k: v for k, v in cands.items() if k == known_cid or v.canonical_key == canon or known_cid in v.aliases
            }
            if keep:
                for removed_k in set(cands) - set(keep):
                    secret_eliminated[sid].add(removed_k)
                secret_candidates[sid] = keep
            # Eliminate from all other current enemy secrets
            for other_ent in current_opp_secret_ents:
                other_sid = int(getattr(other_ent, "id", 0))
                if other_sid != sid:
                    _eliminate_by_canon_or_id(other_sid, known_cid)

    # Check current global lock state (`MAW_032` or `SECRET_LOCKED`)
    sec_locked_tag = int(getattr(GameTag, "SECRET_LOCKED", 2676))
    global_locked = any(
        get_tag(e, GameTag.ZONE) == Zone.PLAY
        and (
            getattr(e, "card_id", None) == "MAW_032"
            or (get_tag(e, GameTag.CONTROLLER) == opp_player_id and bool(e.tags.get(sec_locked_tag)))
        )
        for e in exported_game.entities
    )

    results: list[dict[str, Any]] = []
    for s_ent in sorted(current_opp_secret_ents, key=lambda e: (get_tag(e, GameTag.ZONE_POSITION), getattr(e, "id", 0))):
        sid = int(getattr(s_ent, "id", 0))
        cls_val = get_tag(s_ent, GameTag.CLASS)
        try:
            cls_name = CardClass(cls_val).name.capitalize() if cls_val else "Unknown"
        except ValueError:
            cls_name = "Unknown"

        is_locked = bool(global_locked or s_ent.tags.get(sec_locked_tag))
        cands = list(secret_candidates.get(sid, {}).values())
        base_advice = _PROBE_ADVICE_BY_CLASS.get(
            cls_name,
            "先用低费法术与1/1杂毛随从分步试探奥秘触发条件，避免直接交核心资源。",
        )
        if len(cands) == 1:
            probe_advice = f"已锁定唯一可能奥秘【{cands[0].name}】（{cands[0].text}），请直接针对性规避！"
        elif 1 < len(cands) <= 3:
            names = " / ".join(c.name for c in cands)
            probe_advice = f"候选已缩窄至【{names}】。{base_advice}"
        else:
            probe_advice = base_advice

        results.append(
            {
                "entity_id": sid,
                "secret_class": cls_name,
                "turn_played": secret_turn_played.get(sid, 0),
                "is_locked": is_locked,
                "candidates": [
                    {
                        "card_id": c.card_id,
                        "name": c.name,
                        "text": c.text,
                    }
                    for c in cands
                ],
                "eliminated_card_ids": sorted(secret_eliminated.get(sid, set())),
                "eliminated_count": len(secret_eliminated.get(sid, set())),
                "probe_advice": probe_advice,
            }
        )

    return results


@dataclass(slots=True)
class _ArchetypeRule:
    opp_class: str
    archetype: str
    card_ids: frozenset[str]
    name_keywords: tuple[str, ...]
    burst_warning: str
    aoe_warning: str
    key_threats: tuple[str, ...]
    prefers_renathal: bool = False


_ARCHETYPE_RULES: tuple[_ArchetypeRule, ...] = (
    # Warrior
    _ArchetypeRule(
        opp_class="Warrior",
        archetype="奥丁/雷纳索尔防战 (Odyn Control Warrior)",
        card_ids=frozenset({"TTN_811", "YOG_502", "DEEP_020", "BAD_000", "REV_018", "MIS_703"}),
        name_keywords=("首席管理官奥丁", "Odyn", "清理污染", "叠甲", "盾牌猛击", "绝命乱斗"),
        burst_warning="奥丁下场后所有护甲转化为当回合英雄攻击力，注意高额叠甲+风怒刀斩杀线！",
        aoe_warning="防【清理污染】(锻造扫全场)、【绝命乱斗】、【剑刃风暴】与【余震】。",
        key_threats=("首席管理官奥丁", "清理污染", "乐队经理精英牛头人酋长", "奇利亚斯豪华版3000型"),
        prefers_renathal=True,
    ),
    _ArchetypeRule(
        opp_class="Warrior",
        archetype="任务海盗战 (Questline Pirate Warrior)",
        card_ids=frozenset({"SW_028", "SW_028t", "SW_028t2", "SW_028t5", "CFM_637", "GVG_075", "VAC_512"}),
        name_keywords=("开进码头", "Raid the Docks", "海盗帕奇斯", "船载火炮", "血帆", "港口匪徒"),
        burst_warning="小心【重拳先生】冲锋、任务奖励【毁灭战舰】每回合火炮与武器直伤！",
        aoe_warning="基本无大型AOE，以船载火炮散射和随从频率交换为主。",
        key_threats=("开进码头", "船载火炮", "毁灭战舰", "重拳先生"),
    ),
    # Priest
    _ArchetypeRule(
        opp_class="Priest",
        archetype="星灵牧 (Protoss Priest)",
        card_ids=frozenset({"SC_751", "SC_752", "SC_753", "SC_754", "SC_757", "SC_758", "SC_760"}),
        name_keywords=("母舰", "巨像", "光子炮台", "时空提速", "哨兵", "狂热者", "星灵"),
        burst_warning="后期减费【巨像】战吼双段扫脸+场面极高直伤爆发，注意用脏鼠/护甲应对！",
        aoe_warning="巨像战吼对所有敌人造成多段AOE伤害，光子炮台高效点杀。",
        key_threats=("母舰", "巨像", "时空提速", "阿塔尼斯"),
    ),
    _ArchetypeRule(
        opp_class="Priest",
        archetype="快攻暗牧 (Shadow Aggro Priest)",
        card_ids=frozenset({"SW_446", "SCH_514", "EX1_298", "VAC_419", "TOY_381", "GVG_009", "DRG_056"}),
        name_keywords=("心灵震爆", "暗影投弹手", "虚触侍从", "精神灼烧", "针灸", "纸艺天使", "空降歹徒"),
        burst_warning="极高直伤斩杀：【心灵震爆】、【针灸】、暗影英雄技能与【虚触侍从】加伤！",
        aoe_warning="几乎无大AOE，注意【精神灼烧】补刀。",
        key_threats=("虚触侍从", "心灵震爆", "纸艺天使", "亡者复生"),
    ),
    _ArchetypeRule(
        opp_class="Priest",
        archetype="宇宙暗牧 (Raza Reno Priest)",
        card_ids=frozenset({"CFM_627", "ICC_830", "LOE_011", "WW_0700", "SW_433", "NX2_034", "VAC_957"}),
        name_keywords=("缚链者拉兹", "暗影收割者安度因", "雷诺", "寻求指引", "裂心者伊露希亚", "嫉妒收割者"),
        burst_warning="拉兹+DK安度因/纸艺天使刷新0费技能可打出超高斩杀，注意护脸与破坏组件！",
        aoe_warning="防【心灵尖啸】、【暗影收割者安度因】(杀5攻以上)、【狂乱】与【孤胆游侠雷诺】清场。",
        key_threats=("暗影收割者安度因", "缚链者拉兹", "孤胆游侠雷诺", "裂心者伊露希亚"),
        prefers_renathal=True,
    ),
    # Mage
    _ArchetypeRule(
        opp_class="Mage",
        archetype="星灵灌注法 (Protoss Imbue Mage)",
        card_ids=frozenset({"EDR_851p", "SC_758", "SC_753", "SC_754", "EDR_852", "EDR_853"}),
        name_keywords=("小精灵的祝福", "灌注", "巨像", "伴唱机", "振翅守卫", "谐振盘"),
        burst_warning="高阶灌注技能配合伴唱机双倍触发，以及后期【巨像】清场兼直伤斩杀！",
        aoe_warning="灌注技能弹幕分配伤害、巨像全场扫射与冰系控场。",
        key_threats=("巨像", "伴唱机", "小精灵的祝福"),
    ),
    _ArchetypeRule(
        opp_class="Mage",
        archetype="奥秘法 (Secret Mage)",
        card_ids=frozenset({"CFM_760", "EX1_612", "DMF_106", "DMF_107", "MAW_006", "LOOT_101", "ULD_240"}),
        name_keywords=("暗金教水晶侍女", "契约咒术师", "非公平游戏", "异议", "爆炸符文", "对空奥术法师"),
        burst_warning="注意【云雾王子】、【火球术】与【爆炸符文】溅射直伤！",
        aoe_warning="防【对空奥术法师】扫全场2血与【火焰结界】扫3血。",
        key_threats=("契约咒术师", "异议", "法术反制", "对空奥术法师"),
    ),
    _ArchetypeRule(
        opp_class="Mage",
        archetype="无限罗曼斯/人质法 (Hostage Freeze Mage)",
        card_ids=frozenset({"REV_505", "REV_845", "EX1_295", "MAW_001", "SCH_352", "CS2_026", "TOY_375"}),
        name_keywords=("大魔导师罗曼斯", "寒冰屏障", "脱罪力证", "幻觉药水", "冰霜新星", "滑冰元素"),
        burst_warning="罗曼斯无限回手法术锁血控场，配合灯光表演/火冲逐步终结。",
        aoe_warning="连续【冰霜新星】冻场、脱罪力证免疫与寒冰屏障。",
        key_threats=("大魔导师罗曼斯", "寒冰屏障", "脱罪力证", "幻觉药水"),
        prefers_renathal=True,
    ),
    # Demon Hunter
    _ArchetypeRule(
        opp_class="Demonhunter",
        archetype="星舰瞎 (Starship Armor DH)",
        card_ids=frozenset({"GDB_100", "GDB_120", "WORK_042", "GDB_118", "GDB_117"}),
        name_keywords=("阿肯尼特防护水晶", "埃索达", "食肉格块", "折跃驱动器", "星舰"),
        burst_warning="巨型星舰发射配合【埃索达】协议可直接打出海量直伤或超高护甲！",
        aoe_warning="防【献祭光环】、【混乱新星】与星舰亡语反场。",
        key_threats=("阿肯尼特防护水晶", "埃索达", "食肉格块"),
    ),
    _ArchetypeRule(
        opp_class="Demonhunter",
        archetype="快攻海盗瞎 (Pirate Aggro DH)",
        card_ids=frozenset({"TOY_518", "VAC_938", "MIS_710", "VAC_929", "CFM_637", "DRG_056"}),
        name_keywords=("宝藏经销商", "粗暴的猢狲", "滑矛布袋手偶", "惊险悬崖", "海盗帕奇斯", "空降歹徒"),
        burst_warning="英雄技能+武器+冲锋海盗铺场buff，前4回合抢血极凶！",
        aoe_warning="无AOE，纯铺场直伤快攻。",
        key_threats=("粗暴的猢狲", "宝藏经销商", "惊险悬崖", "滑矛布袋手偶"),
    ),
    # Paladin
    _ArchetypeRule(
        opp_class="Paladin",
        archetype="圣契骑 (Libram Paladin)",
        card_ids=frozenset({"BT_020", "BT_024", "BT_025", "BT_026", "GDB_137", "GDB_138", "VAC_917"}),
        name_keywords=("智慧圣契", "信仰圣契", "明澈圣契", "希望圣契", "奥尔多侍从", "斩星巨刃", "圣契"),
        burst_warning="0费圣契反复贴buff配合冲锋/在场随从与圣盾刀高额斩杀！",
        aoe_warning="防【棱彩光束】、【生而平等】+奉献清场。",
        key_threats=("信仰圣契", "智慧圣契", "斩星巨刃", "莱妮莎"),
    ),
    # Druid
    _ArchetypeRule(
        opp_class="Druid",
        archetype="爆牌德 (Mill Druid)",
        card_ids=frozenset({"MAW_024", "FP1_019", "EX1_161", "EX1_050", "DMF_057"}),
        name_keywords=("自然死亡", "剧毒之种", "自然平衡", "寒光智者", "日蚀"),
        burst_warning="通过【日蚀】+【自然死亡】+【自然平衡】瞬间抽穿牌库制造巨额疲劳斩杀！",
        aoe_warning="防【剧毒之种】全体变树人与【横扫】。",
        key_threats=("自然死亡", "剧毒之种", "自然平衡"),
    ),
    _ArchetypeRule(
        opp_class="Druid",
        archetype="跳费/艾维娜组合技德 (Ramp / Aviana Combo Druid)",
        card_ids=frozenset({"AT_045", "EDR_895", "TTN_903", "AV_205", "CS2_013", "BT_130"}),
        name_keywords=("艾维娜", "生命的缚誓者艾欧娜尔", "野性成长", "古夫", "过度生长"),
        burst_warning="艾欧娜尔复原法力水晶+艾维娜一回合展开OTK或铺满巨型场面！",
        aoe_warning="防【剧毒之种】与【横扫】法强清场。",
        key_threats=("艾维娜", "生命的缚誓者艾欧娜尔", "野性之心古夫"),
        prefers_renathal=True,
    ),
    # Warlock
    _ArchetypeRule(
        opp_class="Warlock",
        archetype="恶魔之种任务术 (Demon Seed Questline Warlock)",
        card_ids=frozenset({"SW_091", "BT_307", "MIS_707", "SCH_514", "BOT_447"}),
        name_keywords=("恶魔之种", "黑眼", "批量生产", "晶化师", "亡者复生"),
        burst_warning="任务完成后【枯萎化身塔姆辛】将所有自残与疲劳伤害100%转嫁我方英雄！",
        aoe_warning="防【亵渎】、【黑暗天际】与【多米诺效应】。",
        key_threats=("恶魔之种", "枯萎化身塔姆辛", "黑眼", "批量生产"),
    ),
    _ArchetypeRule(
        opp_class="Warlock",
        archetype="弃牌术 (Discard Warlock)",
        card_ids=frozenset({"RLK_534", "KAR_089", "KAR_205", "BT_300", "LOOT_417", "ULD_163"}),
        name_keywords=("灵魂弹幕", "玛克扎尔的小鬼", "镀银魔像", "古尔丹之手", "大灾变", "魂火"),
        burst_warning="弃掉【灵魂弹幕】与【灵魂之火】可空场打出十余点随机直伤！",
        aoe_warning="【灵魂弹幕】散射与【大灾变】清场。",
        key_threats=("玛克扎尔的小鬼", "灵魂弹幕", "古尔丹之手"),
    ),
    # Rogue
    _ArchetypeRule(
        opp_class="Rogue",
        archetype="剑鱼海盗贼 (Pirate Rogue)",
        card_ids=frozenset({"TSC_086", "SCH_305", "CFM_637", "DRG_056", "GVG_075", "TOY_518"}),
        name_keywords=("剑鱼", "秘密通道", "海盗帕奇斯", "空降歹徒", "船载火炮", "宝藏经销商"),
        burst_warning="高攻【剑鱼】配合涂毒/冷血/刺骨具备极高直伤抢脸能力！",
        aoe_warning="无AOE，注意【船载火炮】散射。",
        key_threats=("剑鱼", "秘密通道", "船载火炮"),
    ),
    _ArchetypeRule(
        opp_class="Rogue",
        archetype="类星体/奇迹贼 (Quasar / Miracle Rogue)",
        card_ids=frozenset({"GDB_467", "EX1_145", "EX1_144", "ETC_076", "TOY_513"}),
        name_keywords=("类星体", "伺机待发", "暗影步", "街舞起跳", "玩具屋巨人", "奥术巨人"),
        burst_warning="类星体全牌库减费后单回合过穿牌库打出多张直伤OTK，或超展开0费巨人压场！",
        aoe_warning="防【刀扇】与【焦油飞溅】。",
        key_threats=("类星体", "玩具屋巨人", "暗影步"),
    ),
    # Shaman
    _ArchetypeRule(
        opp_class="Shaman",
        archetype="战吼萨 (Shudderwock Shaman)",
        card_ids=frozenset({"GIL_820", "TOY_501", "AV_257", "FP1_030", "CFM_790", "ICC_089"}),
        name_keywords=("沙德沃克", "木刻", "破霰元素", "洛欧塞布", "卑劣的脏鼠", "冰钓术"),
        burst_warning="后期【沙德沃克】复读洛欧塞布封魔、破霰冻全场与吸取生命终结对局。",
        aoe_warning="防【毒鳍鱼人】+【火焰术士弗洛格尔】剧毒清全场、【元素毁灭】与【闪电风暴】。",
        key_threats=("沙德沃克", "火焰术士弗洛格尔", "洛欧塞布", "破霰元素"),
        prefers_renathal=True,
    ),
    _ArchetypeRule(
        opp_class="Shaman",
        archetype="偶数萨 (Even Shaman)",
        card_ids=frozenset({"GIL_692", "TSC_922", "ULD_413", "OG_028", "DMF_709"}),
        name_keywords=("吉恩·格雷迈恩", "驻锚图腾", "分裂战斧", "深渊魔物", "巨型图腾埃索尔"),
        burst_warning="图腾铺场后【嗜血】/图腾buff与【连环爆裂】直伤斩杀！",
        aoe_warning="防【退化】过墙解buff。",
        key_threats=("驻锚图腾", "分裂战斧", "巨型图腾埃索尔"),
    ),
    _ArchetypeRule(
        opp_class="Shaman",
        archetype="星云/人族星舰萨 (Nebula / Terran Shaman)",
        card_ids=frozenset({"GDB_448", "SC_400", "SC_410", "SC_401"}),
        name_keywords=("星云", "吉姆·雷诺", "升空", "先驱", "摩摩尔"),
        burst_warning="摩摩尔配合战吼超展开，或吉姆·雷诺重发射战列巡航舰多波伤害！",
        aoe_warning="防【闪电风暴】、【苏打火山】与导弹舱扫全场。",
        key_threats=("吉姆·雷诺", "星云", "摩摩尔"),
    ),
    # Death Knight
    _ArchetypeRule(
        opp_class="Deathknight",
        archetype="疫病DK (Plague Death Knight)",
        card_ids=frozenset({"TTN_450", "TTN_734", "TTN_737", "TTN_455"}),
        name_keywords=("海拉", "困窘的机械师", "兵主", "墓地叛徒", "疫病"),
        burst_warning="海拉永久洗疫病配合抽牌持续灼烧并干扰宇宙组件。",
        aoe_warning="防【墓地叛徒】、【邪爆】与【绝望线缕】连锁清场。",
        key_threats=("海拉", "兵主", "墓地叛徒"),
    ),
    _ArchetypeRule(
        opp_class="Deathknight",
        archetype="亡语/异虫星舰DK (Deathrattle / Zerg Starship DK)",
        card_ids=frozenset({"SC_004", "GDB_100", "GDB_470", "VAC_436", "SC_001", "SC_002"}),
        name_keywords=("刀锋女王凯瑞甘", "感染者", "坑道虫", "飞蛇", "脆骨海盗", "气闸破损"),
        burst_warning="凯瑞甘变身AOE+高攻异虫铺场或复生亡语超展开抢死！",
        aoe_warning="防【绝望线缕】、【邪爆】与凯瑞甘进场扫全场。",
        key_threats=("刀锋女王凯瑞甘", "感染者", "脆骨海盗", "阿肯尼特防护水晶"),
    ),
)


def classify_opponent_archetype(
    opp_class: str,
    opp_revealed_cards: list[dict[str, Any]],
    format_type: str = "FT_WILD",
    opp_max_hp: int = 30,
) -> dict[str, Any]:
    """
    Identify the opponent's probable deck archetype, confidence, burst/AOE warnings,
    and key threats from revealed cards, hero class, format, and starting health (Renathal 40 HP).
    """
    norm_class = (opp_class or "Unknown").strip().replace(" ", "").replace("_", "").capitalize()
    revealed_ids: set[str] = set()
    revealed_names_and_texts: list[str] = []

    for item in opp_revealed_cards or []:
        cid = str(item.get("card_id", "") or "")
        if cid:
            revealed_ids.add(cid)
            revealed_ids.add(_canonical_secret_key(cid))
        nm = str(item.get("name", "") or "")
        tx = str(item.get("text", "") or "")
        if nm or tx:
            revealed_names_and_texts.append(f"{nm} {tx}")

    joined_blob = " | ".join(revealed_names_and_texts)
    best_rule: _ArchetypeRule | None = None
    best_score = 0.0

    for rule in _ARCHETYPE_RULES:
        if norm_class != "Unknown" and rule.opp_class.lower() != norm_class.lower():
            continue

        id_hits = len(revealed_ids & rule.card_ids)
        kw_hits = sum(1 for kw in rule.name_keywords if kw and kw in joined_blob)
        score = id_hits * 2.0 + kw_hits * 1.2
        if score > 0 and opp_max_hp >= 35 and rule.prefers_renathal:
            score += 0.6

        if score > best_score:
            best_score = score
            best_rule = rule

    if best_rule is not None and best_score >= 1.2:
        conf = min(0.95, round(0.45 + 0.15 * best_score, 2))
        return {
            "archetype": best_rule.archetype,
            "confidence": conf,
            "burst_warning": best_rule.burst_warning,
            "aoe_warning": best_rule.aoe_warning,
            "key_threats": list(best_rule.key_threats),
        }

    if opp_max_hp >= 35:
        return {
            "archetype": f"雷纳索尔慢速/控制{norm_class} (40-HP Control {norm_class})",
            "confidence": 0.35,
            "burst_warning": "对手为40血慢速构筑，中后期注意核心终端与牛头人备牌斩杀。",
            "aoe_warning": "40血控制卡组通常携带多张解场AOE，切忌盲目梭哈铺场。",
            "key_threats": ["乐队经理精英牛头人酋长", "奇利亚斯豪华版3000型", "孤胆游侠雷诺"],
        }

    return {
        "archetype": "Unknown",
        "confidence": 0.0,
        "burst_warning": "对手关键牌尚未充分暴露，注意预留安全血线防常规职业斩杀。",
        "aoe_warning": "观察对手留牌与费用节奏，防常见职业解场法术。",
        "key_threats": [],
    }
