"""Power.log parsing and structured Hearthstone game state extraction."""

from __future__ import annotations

import io
import re
from typing import Any

from hearthstone.enums import (
    CardClass,
    CardType,
    GameTag,
    Mulligan,
    PlayState,
    Race,
    SpellSchool,
    State,
    Step,
    Zone,
)
from hslog import LogParser, packets
from hslog.export import EntityTreeExporter

from .card_db import build_dbf_index

# Build SPECIAL_TAGS defensively so minor hearthstone enum version differences never crash import
_TAG_LABELS: list[tuple[str, str]] = [
    ("TAUNT", "Taunt"),
    ("DIVINE_SHIELD", "Divine Shield"),
    ("STEALTH", "Stealth"),
    ("POISONOUS", "Poisonous"),
    ("MEGA_WINDFURY", "Mega-Windfury"),
    ("WINDFURY", "Windfury"),
    ("CHARGE", "Charge"),
    ("RUSH", "Rush"),
    ("LIFESTEAL", "Lifesteal"),
    ("REBORN", "Reborn"),
    ("DEATHRATTLE", "Deathrattle"),
    ("TITAN", "Titan"),
    ("IMMUNE", "Immune"),
    ("FROZEN", "Frozen"),
    ("SILENCED", "Silenced"),
    ("DORMANT", "Dormant"),
    ("CANT_ATTACK", "Can't Attack"),
    ("ELUSIVE", "Elusive"),
    ("CANT_BE_TARGETED_BY_SPELLS", "Elusive"),
    ("UNTOUCHABLE", "Untouchable"),
    ("EXHAUSTED", "Exhausted"),
]

SPECIAL_TAGS: dict[Any, str] = {
    getattr(GameTag, attr): label
    for attr, label in _TAG_LABELS
    if hasattr(GameTag, attr)
}

_RACE_LABELS_ZH: dict[str, str] = {
    "BEAST": "野兽",
    "DEMON": "恶魔",
    "DRAGON": "龙",
    "ELEMENTAL": "元素",
    "MECHANICAL": "机械",
    "MURLOC": "鱼人",
    "NAGA": "纳迦",
    "PIRATE": "海盗",
    "QUILBOAR": "野猪人",
    "TOTEM": "图腾",
    "UNDEAD": "亡灵",
    "DRAENEI": "德莱尼",
    "ALL": "全部",
}

_SPELL_SCHOOL_LABELS_ZH: dict[str, str] = {
    "ARCANE": "奥术",
    "FIRE": "火焰",
    "FROST": "冰霜",
    "NATURE": "自然",
    "HOLY": "神圣",
    "SHADOW": "暗影",
    "FEL": "邪能",
}

_FACTION_TAG_SPECS: tuple[tuple[int, str, str], ...] = (
    (3469, "PROTOSS", "星灵"),
    (3458, "TERRAN", "人类"),
    (3457, "ZERG", "异虫"),
)

# Enchantments already reflected directly in hero stats (e.g. Renathal 40 HP)
_IGNORED_HERO_AURA_CIDS: set[str] = {"REV_018e"}

# Critical permanent enchantments whose CardXML description is blank in Blizzard data
_EMPTY_TEXT_ENCHANTMENT_FALLBACKS: dict[str, str] = {
    "TTN_811e": "本局对战中，你的英雄在获得护甲值后获得等量的攻击力。",
}

_EMPTY_NAME_ENCHANTMENT_FALLBACKS: dict[str, str] = {
    "TTN_811e": "牢不可破",
}

_QUEST_TAG_KINDS: tuple[tuple[str, str], ...] = (
    ("QUESTLINE", "questline"),
    ("SIDE_QUEST", "side_quest"),
    ("SIGIL", "sigil"),
    ("OBJECTIVE", "objective"),
    ("QUEST", "quest"),
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_CJK_NEWLINE_RE = re.compile(r"(?<=[\u4e00-\u9fff])\n(?=[\u4e00-\u9fff])")
_AT_SUFFIX_SPLIT_RE = re.compile(r"@(?=\s*(?:<[ib]>|[（(]))")
_PLURAL_RE = re.compile(r"(\d+)?\s*\|4\(([^,)]+),([^)]+)\)")
_SPELL_DAMAGE_NUM_RE = re.compile(r"\$(\d+)")
_FORMAT_TYPE_RE = re.compile(r"GameState\.DebugPrintGame\(\)\s*-\s*FormatType=(\S+)")


def get_tag(entity: Any, tag: Any, default: int = 0) -> int:
    return entity.tags.get(tag, default)


def _get_optional_tag(entity: Any, tag_name: str, default: int = 0) -> int:
    tag = getattr(GameTag, tag_name, None)
    if tag is None:
        return default
    return entity.tags.get(tag, default)


def _get_optional_tag_if_present(entity: Any, tag_name: str) -> int | None:
    tag = getattr(GameTag, tag_name, None)
    if tag is None:
        return None
    tags = getattr(entity, "tags", None)
    if not tags or tag not in tags:
        return None
    return tags[tag]


def _get_tag_by_id_or_name(entity: Any, tag_id: int, tag_name: str = "", default: int = 0) -> int:
    tags = getattr(entity, "tags", None)
    if not tags:
        return default
    if tag_id in tags:
        return int(tags[tag_id])
    if tag_name:
        tag_enum = getattr(GameTag, tag_name, None)
        if tag_enum is not None and tag_enum in tags:
            return int(tags[tag_enum])
    return default


def _card_db_tag(entity: Any, db: dict[str, Any], tag_id: int, tag_name: str = "") -> int:
    cid = getattr(entity, "card_id", None)
    if not cid or cid not in db:
        return 0
    ctags = getattr(db[cid], "tags", None) or {}
    if tag_id in ctags:
        return int(ctags[tag_id])
    if tag_name:
        tag_enum = getattr(GameTag, tag_name, None)
        if tag_enum is not None and tag_enum in ctags:
            return int(ctags[tag_enum])
    return 0


def _safe_dbf_index(db: dict[str, Any]) -> dict[int, Any]:
    if not db:
        return {}
    idx = build_dbf_index(db)
    if idx:
        sample = next(iter(idx.values()))
        sample_id = getattr(sample, "id", None)
        if sample_id and db.get(sample_id) is sample:
            return idx
    return {
        int(card.dbf_id): card
        for card in db.values()
        if getattr(card, "dbf_id", None)
    }


def _resolve_plural(match: re.Match[str]) -> str:
    num_str, singular, plural = match.group(1), match.group(2), match.group(3)
    word = singular if num_str == "1" else plural
    return f"{num_str} {word}" if num_str is not None else word


def clean_card_text(
    raw_text: str | None,
    *,
    script_data_1: int | None = None,
    script_data_2: int | None = None,
    spell_power: int = 0,
    is_spell: bool = False,
) -> str:
    """
    Strip Hearthstone XML/HTML formatting tokens from card description and
    optionally resolve dynamic placeholders (`@`, `{0}`, `{1}`, `$N`, `|4(...)`).
    """
    if not raw_text:
        return ""

    text = _CJK_NEWLINE_RE.sub("", raw_text.replace("[x]", "")).replace("\n", " ")

    # 1. Handle Hearthstone `@` conditional progress suffixes vs inline `@` numeric placeholders
    if "@" in text:
        at_parts = text.split("@")
        if (
            len(at_parts) == 3
            and any(tok in at_parts[1] for tok in ("<i>", "（", "(", "{0}"))
            and any(tok in at_parts[2] for tok in ("<i>", "（", "("))
        ):
            # 3-part progress template: base @ progress({0}) @ ready
            if script_data_1 is None:
                text = at_parts[0]
            elif script_data_1 <= 0:
                text = f"{at_parts[0]} {at_parts[2]}"
            else:
                text = f"{at_parts[0]} {at_parts[1]}"
        else:
            suffix_match = _AT_SUFFIX_SPLIT_RE.search(text)
            if suffix_match:
                base = text[: suffix_match.start()]
                suffix = text[suffix_match.end() :]
                has_placeholder = ("@" in suffix) or ("{0}" in suffix) or ("{1}" in suffix)
                if has_placeholder and script_data_1 is None:
                    text = base
                else:
                    if script_data_1 is not None:
                        suffix = suffix.replace("@", str(script_data_1))
                    text = f"{base} {suffix}"

        # Remaining inline `@` numeric placeholders (e.g. "召唤两个@/4的恶魔")
        if "@" in text:
            replacement = str(script_data_1) if script_data_1 is not None else "X"
            text = text.replace("@", replacement)

    # 2. Resolve `{0}` / `{1}` script data placeholders
    if "{0}" in text:
        text = text.replace("{0}", str(script_data_1) if script_data_1 is not None else "X")
    if "{1}" in text:
        text = text.replace("{1}", str(script_data_2) if script_data_2 is not None else "X")

    # 3. Resolve English singular/plural formatting `|4(card,cards)`
    if "|4(" in text:
        text = _PLURAL_RE.sub(_resolve_plural, text)

    # 4. Resolve spell-damage `$N` numbers (show buffed damage when spell_power > 0)
    if is_spell and spell_power > 0 and "$" in text:
        text = _SPELL_DAMAGE_NUM_RE.sub(
            lambda m: f"{int(m.group(1)) + spell_power}(原{m.group(1)})",
            text,
        )

    text = text.replace("$", "").replace("#", "")
    text = _HTML_TAG_RE.sub("", text)
    return _WHITESPACE_RE.sub(" ", text).strip()


def card_name(entity: Any, db: dict[str, Any]) -> str:
    cid = getattr(entity, "card_id", None)
    if cid and cid in db:
        return db[cid].name
    if cid and cid in _EMPTY_NAME_ENCHANTMENT_FALLBACKS:
        return _EMPTY_NAME_ENCHANTMENT_FALLBACKS[cid]
    return cid or "Unknown"


def _resolve_modular_part_text(
    dbf_id: int,
    dbf_idx: dict[int, Any],
    spell_power: int = 0,
) -> str:
    if not dbf_id or dbf_id not in dbf_idx:
        return ""
    mod_card = dbf_idx[dbf_id]
    mod_tags = getattr(mod_card, "tags", None) or {}
    # Zilliax cosmetic shell module -> dereference linked functional module (tag 3470)
    if mod_tags.get(3376) and mod_tags.get(3470) and int(mod_tags[3470]) in dbf_idx:
        mod_card = dbf_idx[int(mod_tags[3470])]
    raw_desc = getattr(mod_card, "description", "") or ""
    if not raw_desc:
        return ""
    is_spell = getattr(mod_card, "type", 0) == int(CardType.SPELL)
    return clean_card_text(raw_desc, spell_power=spell_power, is_spell=is_spell)


def card_description(
    entity: Any,
    db: dict[str, Any],
    *,
    spell_power: int = 0,
    include_dynamic: bool = True,
) -> str:
    cid = getattr(entity, "card_id", None) or ""
    if not cid:
        return ""

    # Resolve Zilliax Deluxe 3000 (`TOY_330*`) & Elise Custom Locations (`TLC_100t*`) modular parts
    p1_dbf = _get_tag_by_id_or_name(entity, 471, "MODULAR_ENTITY_PART_1")
    p2_dbf = _get_tag_by_id_or_name(entity, 472, "MODULAR_ENTITY_PART_2")
    raw = getattr(db[cid], "description", "") if cid in db else ""

    if (p1_dbf or p2_dbf) and db and (
        cid.startswith("TOY_330")
        or cid.startswith("TLC_100t")
        or raw.strip() in ("", "{0}{1}")
    ):
        dbf_idx = _safe_dbf_index(db)
        m1 = _resolve_modular_part_text(p1_dbf, dbf_idx, spell_power=spell_power)
        m2 = _resolve_modular_part_text(p2_dbf, dbf_idx, spell_power=spell_power)
        parts = [p for p in (m1, m2) if p]
        if parts:
            return " ".join(parts)

    if not raw:
        if cid in _EMPTY_TEXT_ENCHANTMENT_FALLBACKS:
            return _EMPTY_TEXT_ENCHANTMENT_FALLBACKS[cid]
        return ""

    if not include_dynamic:
        return clean_card_text(raw)

    sd1 = _get_optional_tag_if_present(entity, "TAG_SCRIPT_DATA_NUM_1")
    sd2 = _get_optional_tag_if_present(entity, "TAG_SCRIPT_DATA_NUM_2")
    is_spell = get_tag(entity, GameTag.CARDTYPE) == CardType.SPELL
    return clean_card_text(
        raw,
        script_data_1=sd1,
        script_data_2=sd2,
        spell_power=spell_power,
        is_spell=is_spell,
    )


def _format_race_enum(raw_race: Any) -> str:
    try:
        race_enum = Race(int(raw_race))
    except (ValueError, TypeError):
        return ""
    if race_enum in (Race.INVALID, Race.BLANK):
        return ""
    return _RACE_LABELS_ZH.get(race_enum.name, race_enum.name.capitalize())


def card_races(entity: Any, db: dict[str, Any]) -> list[str]:
    """Return readable minion tribe/race labels (e.g. ['元素', '野兽'])."""
    labels: list[str] = []
    cid = getattr(entity, "card_id", None)
    card_xml = db.get(cid) if cid else None

    if card_xml is not None:
        raw_races = getattr(card_xml, "races", None) or []
        for r in raw_races:
            lbl = _format_race_enum(r)
            if lbl and lbl not in labels:
                labels.append(lbl)
        if not labels:
            single = getattr(card_xml, "race", 0)
            lbl = _format_race_enum(single)
            if lbl:
                labels.append(lbl)

    if not labels:
        tag_race = _get_optional_tag(entity, "CARDRACE")
        lbl = _format_race_enum(tag_race)
        if lbl:
            labels.append(lbl)

    return labels


def card_factions(entity: Any, db: dict[str, Any]) -> list[str]:
    """Return multi-class StarCraft/faction labels (`['星灵']`, `['人类']`, `['异虫']`)."""
    factions: list[str] = []
    for tag_id, tag_name, label in _FACTION_TAG_SPECS:
        if _get_tag_by_id_or_name(entity, tag_id, tag_name) or _card_db_tag(entity, db, tag_id, tag_name):
            factions.append(label)
    return factions


def card_spell_school(entity: Any, db: dict[str, Any]) -> str:
    """Return readable spell school label (e.g. '自然', '火焰'), or '' if none."""
    raw_school = _get_optional_tag(entity, "SPELL_SCHOOL")
    if not raw_school:
        cid = getattr(entity, "card_id", None)
        card_xml = db.get(cid) if cid else None
        if card_xml is not None:
            raw_school = getattr(card_xml, "spell_school", 0) or 0
    if not raw_school:
        return ""
    try:
        school_enum = SpellSchool(int(raw_school))
    except (ValueError, TypeError):
        return ""
    if school_enum == SpellSchool.NONE:
        return ""
    return _SPELL_SCHOOL_LABELS_ZH.get(school_enum.name, school_enum.name.capitalize())


def hero_class_name(entity: Any, db: dict[str, Any]) -> str:
    cls = get_tag(entity, GameTag.CLASS)
    if cls:
        try:
            return CardClass(cls).name.capitalize()
        except ValueError:
            pass
    cid = getattr(entity, "card_id", None)
    if cid and cid in db:
        try:
            return CardClass(db[cid].card_class).name.capitalize()
        except (ValueError, AttributeError):
            pass
    return "Unknown"


def is_minion(entity: Any) -> bool:
    return get_tag(entity, GameTag.CARDTYPE) == CardType.MINION


def is_location(entity: Any) -> bool:
    loc_type = getattr(CardType, "LOCATION", None)
    return loc_type is not None and get_tag(entity, GameTag.CARDTYPE) == loc_type


CREATE_GAME_MARKER = "GameState.DebugPrintPower() - CREATE_GAME"


def slice_latest_game(content: str) -> str:
    """
    Return the slice of Power.log starting from the last GameState CREATE_GAME line.
    Prevents unbounded parsing time and ensures multi-game logs parse the latest match.
    """
    idx = content.rfind(CREATE_GAME_MARKER)
    if idx == -1:
        return content
    line_start = content.rfind("\n", 0, idx)
    return content[line_start + 1 :] if line_start != -1 else content


def extract_format_type(raw_log: str) -> str:
    """Extract `FormatType` (e.g. `FT_STANDARD`, `FT_WILD`) from `GameState.DebugPrintGame()`."""
    if not raw_log:
        return ""
    latest = slice_latest_game(raw_log)
    matches = _FORMAT_TYPE_RE.findall(latest)
    return matches[-1] if matches else ""


def parse_log_bundle(content: str) -> tuple[Any, Any] | tuple[None, None]:
    """
    Parse raw Power.log text and return `(packet_tree, exported_game)` for the latest game,
    resolving player names via `parser.player_manager`, or `(None, None)` if unavailable.
    """
    if not content:
        return None, None
    try:
        latest = slice_latest_game(content)
        parser = LogParser()
        parser.read(io.StringIO(latest))
        parser.flush()
        if not parser.games:
            return None, None
        packet_tree = parser.games[-1]
        exported_game = EntityTreeExporter(
            packet_tree,
            player_manager=parser.player_manager,
        ).export().game
        return packet_tree, exported_game
    except Exception:
        return None, None


def parse_log_content(content: str) -> Any | None:
    """Parse raw Power.log text and return the latest hslog Game object, or None."""
    _, game = parse_log_bundle(content)
    return game


def get_players(game: Any) -> list[Any]:
    return [e for e in game.entities if type(e).__name__ == "Player"]


def get_game_step(game: Any) -> int:
    return get_tag(game, GameTag.STEP)


def get_game_state(game: Any) -> int:
    return get_tag(game, GameTag.STATE)


def get_player_outcome(player: Any) -> str:
    """Return 'won', 'lost', 'tied', 'playing', or 'unknown' from a player's PLAYSTATE tag."""
    ps = get_tag(player, GameTag.PLAYSTATE)
    if ps in (PlayState.WON, PlayState.WINNING):
        return "won"
    if ps in (PlayState.LOST, PlayState.LOSING, PlayState.CONCEDED):
        return "lost"
    if ps == PlayState.TIED:
        return "tied"
    if ps == PlayState.PLAYING:
        return "playing"
    return "unknown"


def is_game_over(game: Any) -> bool:
    return get_game_state(game) == State.COMPLETE or get_game_step(game) in (
        Step.FINAL_WRAPUP,
        Step.FINAL_GAMEOVER,
    )


def has_revealed_hand_cards(game: Any, player_id: int) -> bool:
    for entity in game.entities:
        if (
            get_tag(entity, GameTag.ZONE) == Zone.HAND
            and get_tag(entity, GameTag.CONTROLLER) == player_id
            and getattr(entity, "card_id", None)
        ):
            return True
    return False


def is_mulligan_active(game: Any, my_pl: Any) -> bool:
    """Return True when the match is actively waiting for the local player's mulligan input."""
    if is_game_over(game):
        return False
    if get_game_step(game) != Step.BEGIN_MULLIGAN:
        return False
    if get_tag(my_pl, GameTag.MULLIGAN_STATE) != Mulligan.INPUT:
        return False
    return has_revealed_hand_cards(game, my_pl.player_id)


def is_action_step(game: Any) -> bool:
    """Return True when the game is in the playable MAIN_ACTION step of a turn."""
    if is_game_over(game):
        return False
    return get_game_step(game) == Step.MAIN_ACTION


def detect_my_player_id(game: Any, override_pid: int | None = None) -> int:
    """
    Identify the local player's player_id.

    Priority:
    1. Explicit override (e.g. MY_PLAYER_ID env var or CLI flag).
    2. Auto-detect by counting revealed card_ids in Zone.HAND (local player's
       hand cards have card_id populated, whereas opponent's hidden cards do not).
    3. Fallback to first player (usually player_id=1).
    """
    if override_pid is not None:
        return override_pid

    players = get_players(game)
    valid_pids = {p.player_id for p in players}
    if not valid_pids:
        return 1

    revealed_in_hand: dict[int, int] = {pid: 0 for pid in valid_pids}
    for entity in game.entities:
        if get_tag(entity, GameTag.ZONE) == Zone.HAND:
            ctrl = get_tag(entity, GameTag.CONTROLLER)
            if ctrl in revealed_in_hand and getattr(entity, "card_id", None):
                revealed_in_hand[ctrl] += 1

    best_pid, best_count = max(revealed_in_hand.items(), key=lambda kv: kv[1])
    if best_count > 0:
        return best_pid

    return players[0].player_id


def _collect_entities_ever_in_play_or_secret(packet_tree: Any) -> set[int]:
    """Return entity IDs that entered `Zone.PLAY` or `Zone.SECRET` at any point in `packet_tree`."""
    seen: set[int] = set()
    if packet_tree is None:
        return seen
    for pkt in packet_tree.recursive_iter():
        if isinstance(pkt, packets.FullEntity):
            z = dict(pkt.tags).get(GameTag.ZONE, 0)
            if z in (Zone.PLAY, Zone.SECRET):
                seen.add(int(pkt.entity))
        elif isinstance(pkt, (packets.ShowEntity, packets.ChangeEntity)):
            z = dict(pkt.tags).get(GameTag.ZONE, 0)
            if z in (Zone.PLAY, Zone.SECRET) and isinstance(pkt.entity, int):
                seen.add(int(pkt.entity))
        elif isinstance(pkt, packets.TagChange):
            if pkt.tag == GameTag.ZONE and int(pkt.value) in (Zone.PLAY, Zone.SECRET):
                if isinstance(pkt.entity, int):
                    seen.add(int(pkt.entity))
    return seen


def extract_game_state(
    game: Any,
    my_player_id: int | None,
    db: dict[str, Any],
    *,
    raw_log: str = "",
    packet_tree: Any = None,
) -> dict[str, Any]:
    """Extract a structured snapshot of the current Hearthstone board, hand, heroes, tracker, and protocol."""
    from .protocol import extract_options_and_choices
    from .tracker import analyze_secrets, classify_opponent_archetype, extract_opponent_hand

    players = get_players(game)
    if len(players) < 2:
        raise ValueError("Need 2 players in game state")

    if packet_tree is None and raw_log:
        parsed_tree, _ = parse_log_bundle(raw_log)
        packet_tree = parsed_tree

    format_type = extract_format_type(raw_log)
    resolved_pid = detect_my_player_id(game, override_pid=my_player_id)
    my_pl = next((p for p in players if p.player_id == resolved_pid), players[0])
    opp_pl = next(p for p in players if p is not my_pl)
    pl_by_pid: dict[int, Any] = {my_pl.player_id: my_pl, opp_pl.player_id: opp_pl}

    my_id = my_pl.player_id
    opp_id = opp_pl.player_id
    turn = get_tag(game, GameTag.TURN)

    # Index active enchantments (buffs, granted effects, player/hero ongoing auras) by host entity ID
    enchantments_by_host: dict[int, list[dict[str, Any]]] = {}
    raw_enchantment_entities_by_host: dict[int, list[Any]] = {}
    for e in game.entities:
        if get_tag(e, GameTag.CARDTYPE) != CardType.ENCHANTMENT or get_tag(e, GameTag.ZONE) != Zone.PLAY:
            continue
        attached_id = _get_optional_tag(e, "ATTACHED")
        if not attached_id:
            continue
        raw_enchantment_entities_by_host.setdefault(attached_id, []).append(e)
        cid = getattr(e, "card_id", None) or ""
        text = card_description(e, db)
        if not text:
            continue
        enchantments_by_host.setdefault(attached_id, []).append(
            {
                "card_id": cid,
                "name": card_name(e, db),
                "text": text,
            }
        )

    def summarize_enchantments(
        host_ids: list[int],
        *,
        ignore_cids: set[str] | None = None,
        skip_text: str = "",
        limit: int = 4,
    ) -> list[dict[str, Any]]:
        merged: dict[tuple[str, str], dict[str, Any]] = {}
        order: list[tuple[str, str]] = []
        ignored = ignore_cids or set()
        for hid in host_ids:
            if not hid:
                continue
            for ench in enchantments_by_host.get(hid, []):
                if ench["card_id"] in ignored:
                    continue
                if skip_text and ench["text"] == skip_text:
                    continue
                key = (ench["name"], ench["text"])
                if key not in merged:
                    order.append(key)
                    merged[key] = {
                        "card_id": ench["card_id"],
                        "name": ench["name"],
                        "text": ench["text"],
                        "count": 0,
                    }
                merged[key]["count"] += 1
        return [merged[k] for k in order[:limit]]

    def total_spell_power(pid: int) -> int:
        sp = 0
        sp_sources = {CardType.MINION, CardType.HERO, CardType.WEAPON, CardType.PLAYER}
        for e in game.entities:
            if get_tag(e, GameTag.CONTROLLER) != pid or get_tag(e, GameTag.ZONE) != Zone.PLAY:
                continue
            if get_tag(e, GameTag.CARDTYPE) not in sp_sources:
                continue
            sp += _get_optional_tag(e, "SPELLPOWER")
        return sp

    my_spell_power = total_spell_power(my_id)
    opp_spell_power = total_spell_power(opp_id)

    def find_hero(pid: int) -> Any | None:
        for e in game.entities:
            if (
                get_tag(e, GameTag.CARDTYPE) == CardType.HERO
                and get_tag(e, GameTag.CONTROLLER) == pid
                and get_tag(e, GameTag.ZONE) == Zone.PLAY
            ):
                return e
        # Fallback for Game Over when the defeated hero moved to Zone.GRAVEYARD
        pl_obj = pl_by_pid.get(pid)
        if pl_obj is not None:
            hero_eid = get_tag(pl_obj, GameTag.HERO_ENTITY)
            if hero_eid:
                for e in game.entities:
                    if getattr(e, "id", 0) == hero_eid:
                        return e
        grave_heroes = [
            e
            for e in game.entities
            if get_tag(e, GameTag.CARDTYPE) == CardType.HERO
            and get_tag(e, GameTag.CONTROLLER) == pid
            and get_tag(e, GameTag.ZONE) == Zone.GRAVEYARD
        ]
        if grave_heroes:
            non_neutral = [e for e in grave_heroes if get_tag(e, GameTag.CLASS) not in (0, int(CardClass.NEUTRAL))]
            return non_neutral[-1] if non_neutral else grave_heroes[-1]
        return None

    def find_hero_power_entity(pid: int) -> Any | None:
        for e in game.entities:
            if (
                get_tag(e, GameTag.CARDTYPE) == CardType.HERO_POWER
                and get_tag(e, GameTag.CONTROLLER) == pid
                and get_tag(e, GameTag.ZONE) == Zone.PLAY
            ):
                return e
        return None

    def find_hero_power(pid: int) -> dict[str, Any] | None:
        e = find_hero_power_entity(pid)
        if e is None:
            return None
        cid = getattr(e, "card_id", None) or ""
        return {
            "entity_id": getattr(e, "id", 0),
            "card_id": cid,
            "name": card_name(e, db),
            "cost": get_tag(e, GameTag.COST),
            "exhausted": bool(get_tag(e, GameTag.EXHAUSTED)),
            "text": card_description(e, db),
        }

    def collect_entity_tags(entity: Any) -> list[str]:
        tags: list[str] = []
        for gt, lbl in SPECIAL_TAGS.items():
            if get_tag(entity, gt) and lbl not in tags:
                tags.append(lbl)
        if "Mega-Windfury" in tags and "Windfury" in tags:
            tags.remove("Windfury")
        sp = _get_optional_tag(entity, "SPELLPOWER")
        if sp > 0:
            tags.append(f"Spell Damage +{sp}")
        return tags

    def find_weapon_entity(pid: int) -> Any | None:
        for e in game.entities:
            if (
                get_tag(e, GameTag.CARDTYPE) == CardType.WEAPON
                and get_tag(e, GameTag.CONTROLLER) == pid
                and get_tag(e, GameTag.ZONE) == Zone.PLAY
            ):
                return e
        return None

    def find_weapon(pid: int) -> dict[str, Any] | None:
        e = find_weapon_entity(pid)
        if e is None:
            return None
        durability_base = _get_optional_tag(e, "DURABILITY") or get_tag(e, GameTag.HEALTH)
        cid = getattr(e, "card_id", None) or ""
        return {
            "entity_id": getattr(e, "id", 0),
            "card_id": cid,
            "name": card_name(e, db),
            "atk": get_tag(e, GameTag.ATK),
            "durability": max(0, durability_base - get_tag(e, GameTag.DAMAGE)),
            "tags": collect_entity_tags(e),
            "text": card_description(e, db),
        }

    def count_zone(pid: int, zone: Zone) -> int:
        return sum(
            1
            for e in game.entities
            if get_tag(e, GameTag.CONTROLLER) == pid and get_tag(e, GameTag.ZONE) == zone
        )

    def _quest_kind_for(entity: Any) -> str:
        for tag_name, q_kind in _QUEST_TAG_KINDS:
            tag_obj = getattr(GameTag, tag_name, None)
            tag_id = int(tag_obj) if tag_obj is not None else 0
            if _get_optional_tag(entity, tag_name) or (tag_id and _card_db_tag(entity, db, tag_id, tag_name)):
                return q_kind
        return ""

    def partition_secret_zone(pid: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        secrets: list[dict[str, Any]] = []
        quests: list[dict[str, Any]] = []
        for e in game.entities:
            if get_tag(e, GameTag.CONTROLLER) != pid or get_tag(e, GameTag.ZONE) != Zone.SECRET:
                continue
            eid = getattr(e, "id", 0)
            cid = getattr(e, "card_id", None) or ""
            q_kind = _quest_kind_for(e)
            if q_kind:
                prog = _get_optional_tag(e, "QUEST_PROGRESS") or _get_optional_tag(e, "SCORE_VALUE_1")
                tot = _get_optional_tag(e, "QUEST_PROGRESS_TOTAL") or _card_db_tag(
                    e, db, int(GameTag.QUEST_PROGRESS_TOTAL), "QUEST_PROGRESS_TOTAL"
                )
                quests.append(
                    {
                        "entity_id": eid,
                        "card_id": cid,
                        "kind": q_kind,
                        "name": card_name(e, db) if cid else "Hidden Quest",
                        "progress": prog,
                        "total": tot,
                        "text": card_description(e, db) if cid else "",
                    }
                )
                continue

            if get_tag(e, GameTag.CARDTYPE) == CardType.ENCHANTMENT and not get_tag(e, GameTag.SECRET):
                continue

            secrets.append(
                {
                    "entity_id": eid,
                    "card_id": cid,
                    "name": card_name(e, db) if cid else "Hidden Secret",
                    "secret_class": hero_class_name(e, db),
                    "text": card_description(e, db) if cid else "",
                }
            )
        return secrets, quests

    def _enemy_face_blocked(defender_pid: int) -> bool:
        def_hero = find_hero(defender_pid)
        if def_hero is not None:
            if get_tag(def_hero, GameTag.IMMUNE) or get_tag(def_hero, GameTag.STEALTH):
                return True
        for e in game.entities:
            if get_tag(e, GameTag.CONTROLLER) != defender_pid or get_tag(e, GameTag.ZONE) != Zone.PLAY:
                continue
            if not is_minion(e):
                continue
            if (
                get_tag(e, GameTag.TAUNT)
                and not get_tag(e, GameTag.STEALTH)
                and not get_tag(e, GameTag.IMMUNE)
                and not get_tag(e, GameTag.DORMANT)
                and not _get_optional_tag(e, "UNTOUCHABLE")
            ):
                return True
        return False

    def hero_info(hero: Any | None, pl: Any, pid: int, spell_power: int) -> dict[str, Any]:
        res = get_tag(pl, GameTag.RESOURCES)
        used = get_tag(pl, GameTag.RESOURCES_USED)
        temp_res = _get_optional_tag(pl, "TEMP_RESOURCES")
        overload_locked = _get_optional_tag(pl, "OVERLOAD_LOCKED")
        overload_owed = _get_optional_tag(pl, "OVERLOAD_OWED")
        avail_mana = max(0, res - used + temp_res)

        secret_details, quests = partition_secret_zone(pid)
        secret_names = [s["name"] for s in secret_details]
        host_ids = [getattr(pl, "id", 0)]
        if hero is not None:
            host_ids.append(getattr(hero, "id", 0))
        auras = summarize_enchantments(host_ids, ignore_cids=_IGNORED_HERO_AURA_CIDS, limit=5)

        hp_ent = find_hero_power_entity(pid)
        imbue_count = _get_tag_by_id_or_name(pl, 3626, "IMBUE")
        if not imbue_count and hero is not None:
            imbue_count = _get_tag_by_id_or_name(hero, 3626, "IMBUE")
        if not imbue_count and hp_ent is not None and _card_db_tag(hp_ent, db, 4173):
            imbue_count = _get_optional_tag(hp_ent, "TAG_SCRIPT_DATA_NUM_1")

        corpses = _get_optional_tag(pl, "CORPSES")
        corpses_spent = _get_optional_tag(pl, "CORPSES_SPENT_THIS_GAME")
        fatigue = get_tag(pl, GameTag.FATIGUE)

        cards_played_this_turn = _get_optional_tag(pl, "NUM_CARDS_PLAYED_THIS_TURN")
        if hero is None:
            return {
                "entity_id": 0,
                "name": "Unknown",
                "hp": "?",
                "max_hp": "?",
                "armor": 0,
                "atk": 0,
                "mana": avail_mana,
                "max_mana": res,
                "overload_locked": overload_locked,
                "overload_owed": overload_owed,
                "spell_power": spell_power,
                "imbue_count": imbue_count,
                "corpses": corpses,
                "corpses_spent": corpses_spent,
                "fatigue": fatigue,
                "cards_played_this_turn": cards_played_this_turn,
                "tags": [],
                "num_attacks_this_turn": 0,
                "can_attack": False,
                "can_attack_face": False,
                "cannot_attack_heroes": False,
                "face_blocked_by_taunt": False,
                "hero_power": find_hero_power(pid),
                "weapon": find_weapon(pid),
                "secrets": secret_names,
                "secret_details": secret_details,
                "quests": quests,
                "auras": auras,
                "hand_count": count_zone(pid, Zone.HAND),
                "deck_count": count_zone(pid, Zone.DECK),
            }

        max_hp = get_tag(hero, GameTag.HEALTH)
        hero_atk = get_tag(hero, GameTag.ATK)
        num_attacks = _get_optional_tag(hero, "NUM_ATTACKS_THIS_TURN")
        wep_ent = find_weapon_entity(pid)
        has_mega_wf = bool(
            _get_optional_tag(hero, "MEGA_WINDFURY")
            or (wep_ent is not None and _get_optional_tag(wep_ent, "MEGA_WINDFURY"))
        )
        has_wf = bool(
            get_tag(hero, GameTag.WINDFURY)
            or (wep_ent is not None and get_tag(wep_ent, GameTag.WINDFURY))
        )
        max_attacks = (4 if has_mega_wf else (2 if has_wf else 1)) + _get_optional_tag(
            hero, "EXTRA_ATTACKS_THIS_TURN"
        )
        hero_blocked = bool(
            hero_atk <= 0
            or get_tag(hero, GameTag.FROZEN)
            or get_tag(hero, GameTag.CANT_ATTACK)
            or get_tag(hero, GameTag.EXHAUSTED)
        )
        can_attack = (not hero_blocked) and (num_attacks < max_attacks)
        other_pid = opp_id if pid == my_id else my_id
        cannot_attack_heroes = bool(_get_optional_tag(hero, "CANNOT_ATTACK_HEROES"))
        face_blocked_by_taunt = bool(_enemy_face_blocked(other_pid))
        # Intrinsic face eligibility: NEVER fold temporary enemy Taunt into can_attack_face!
        can_attack_face = bool(can_attack and not cannot_attack_heroes)

        return {
            "entity_id": getattr(hero, "id", 0),
            "name": hero_class_name(hero, db),
            "hp": max_hp - get_tag(hero, GameTag.DAMAGE),
            "max_hp": max_hp,
            "armor": get_tag(hero, GameTag.ARMOR),
            "atk": hero_atk,
            "mana": avail_mana,
            "max_mana": res,
            "overload_locked": overload_locked,
            "overload_owed": overload_owed,
            "spell_power": spell_power,
            "imbue_count": imbue_count,
            "corpses": corpses,
            "corpses_spent": corpses_spent,
            "fatigue": fatigue,
            "cards_played_this_turn": cards_played_this_turn,
            "tags": collect_entity_tags(hero),
            "num_attacks_this_turn": num_attacks,
            "can_attack": can_attack,
            "can_attack_face": can_attack_face,
            "cannot_attack_heroes": cannot_attack_heroes,
            "face_blocked_by_taunt": face_blocked_by_taunt,
            "hero_power": find_hero_power(pid),
            "weapon": find_weapon(pid),
            "secrets": secret_names,
            "secret_details": secret_details,
            "quests": quests,
            "auras": auras,
            "hand_count": count_zone(pid, Zone.HAND),
            "deck_count": count_zone(pid, Zone.DECK),
        }

    def _build_titan_abilities(entity: Any) -> list[dict[str, Any]]:
        is_titan = bool(_get_tag_by_id_or_name(entity, 2772, "TITAN") or _card_db_tag(entity, db, 2772, "TITAN"))
        if not is_titan:
            return []

        eid = getattr(entity, "id", 0)
        cid = getattr(entity, "card_id", None) or ""
        used_flags = [
            bool(_get_tag_by_id_or_name(entity, 3140, "TITAN_ABILITY_USED_1")),
            bool(_get_tag_by_id_or_name(entity, 3141, "TITAN_ABILITY_USED_2")),
            bool(_get_tag_by_id_or_name(entity, 3142, "TITAN_ABILITY_USED_3")),
        ]

        # 1. Prefer live SETASIDE spell entities created by this Titan entity
        child_spells: list[Any] = []
        if eid:
            for cand in game.entities:
                if (
                    _get_optional_tag(cand, "CREATOR") == eid
                    and get_tag(cand, GameTag.CARDTYPE) == CardType.SPELL
                    and getattr(cand, "card_id", None)
                ):
                    child_spells.append(cand)
            child_spells.sort(key=lambda c: getattr(c, "id", 0))

        abilities: list[dict[str, Any]] = []
        if child_spells:
            for idx, sub_ent in enumerate(child_spells[:3]):
                sub_cid = getattr(sub_ent, "card_id", "") or ""
                abilities.append(
                    {
                        "index": idx,
                        "card_id": sub_cid,
                        "name": card_name(sub_ent, db),
                        "text": card_description(sub_ent, db),
                        "used": used_flags[idx] if idx < len(used_flags) else False,
                    }
                )
            return abilities

        # 2. Fallback to CardXML spell ability entries (`<titan_cid>t*` with type=SPELL and no `e` suffix)
        if cid and db:
            db_ability_cids = [
                k
                for k in sorted(db)
                if k.startswith(cid + "t")
                and getattr(db[k], "type", 0) == int(CardType.SPELL)
                and "e" not in k[len(cid) :]
            ]
            for idx, ab_cid in enumerate(db_ability_cids[:3]):
                ab_card = db[ab_cid]
                abilities.append(
                    {
                        "index": idx,
                        "card_id": ab_cid,
                        "name": getattr(ab_card, "name", ab_cid),
                        "text": clean_card_text(getattr(ab_card, "description", "")),
                        "used": used_flags[idx] if idx < len(used_flags) else False,
                    }
                )
        return abilities

    def _entity_keyword_metadata(entity: Any, pid: int) -> dict[str, Any]:
        eid = getattr(entity, "id", 0)
        pl = pl_by_pid.get(pid)
        is_starship = bool(
            _get_tag_by_id_or_name(entity, 3555, "STARSHIP")
            or _card_db_tag(entity, db, 3555, "STARSHIP")
        )
        is_launchpad = bool(_get_tag_by_id_or_name(entity, 3563, "LAUNCHPAD"))
        is_starship_piece = bool(
            _get_tag_by_id_or_name(entity, 3568, "STARSHIP_PIECE")
            or _card_db_tag(entity, db, 3568, "STARSHIP_PIECE")
        )

        launch_cost: int | None = None
        if is_launchpad:
            # Check if a SETASIDE launchpad ability entity specifies an explicit cost
            explicit_cost: int | None = None
            if eid:
                for cand in game.entities:
                    if _get_optional_tag(cand, "CREATOR") == eid and _get_tag_by_id_or_name(
                        cand, 3628, "TAG_LAUNCHPAD_ABILITY"
                    ):
                        explicit_cost = get_tag(cand, GameTag.COST)
                        break
            if explicit_cost is not None:
                launch_cost = explicit_cost
            else:
                discount = _get_tag_by_id_or_name(entity, 3640, "STARSHIP_LAUNCH_COST_DISCOUNT")
                if pl is not None:
                    discount += _get_tag_by_id_or_name(pl, 3640, "STARSHIP_LAUNCH_COST_DISCOUNT")
                launch_cost = max(0, 5 - discount)

        forged = bool(
            _get_tag_by_id_or_name(entity, 3011, "FORGED")
            or _get_tag_by_id_or_name(entity, 3070, "FORGE_REVEALED")
        )
        forgeable = bool(
            (
                _get_tag_by_id_or_name(entity, 2785, "FORGE")
                or _card_db_tag(entity, db, 2785, "FORGE")
            )
            and not forged
        )
        tradeable = bool(
            _get_tag_by_id_or_name(entity, 1720, "TRADEABLE")
            or _card_db_tag(entity, db, 1720, "TRADEABLE")
        )
        temporary = bool(
            _get_tag_by_id_or_name(entity, 3630)
            or _get_optional_tag(entity, "VALEERASHADOW")
            or _get_optional_tag(entity, "GHOSTLY")
            or _get_optional_tag(entity, "ONE_SIDED_GHOSTLY")
            or _get_optional_tag(entity, "EVIL_GLOW")
        )
        titan_abilities = _build_titan_abilities(entity)

        dormant_turns_left = 0
        dormant_val = get_tag(entity, GameTag.DORMANT)
        if dormant_val and not is_launchpad:
            matched_turns: int | None = None
            for ench_ent in raw_enchantment_entities_by_host.get(eid, []):
                if _get_optional_tag(ench_ent, "DORMANT_AWAKEN_CONDITION_ENCHANT") or _get_optional_tag(
                    ench_ent, "SCORE_VALUE_1"
                ):
                    sv1 = _get_optional_tag(ench_ent, "SCORE_VALUE_1")
                    sv2 = _get_optional_tag(ench_ent, "SCORE_VALUE_2")
                    if sv1 > 0:
                        matched_turns = max(0, sv1 - sv2)
                        break
            if matched_turns is not None:
                dormant_turns_left = matched_turns
            elif _get_optional_tag(entity, "SCORE_VALUE_1") > 0:
                dormant_turns_left = max(
                    0,
                    _get_optional_tag(entity, "SCORE_VALUE_1") - _get_optional_tag(entity, "SCORE_VALUE_2"),
                )
            elif dormant_val > 1:
                dormant_turns_left = dormant_val
            else:
                dormant_turns_left = 1

        return {
            "titan_abilities": titan_abilities,
            "is_starship": is_starship,
            "is_launchpad": is_launchpad,
            "launch_cost": launch_cost,
            "is_starship_piece": is_starship_piece,
            "factions": card_factions(entity, db),
            "forged": forged,
            "forgeable": forgeable,
            "tradeable": tradeable,
            "temporary": temporary,
            "dormant_turns_left": dormant_turns_left,
        }

    def _minion_combat_flags(
        entity: Any,
        pid: int,
        titan_abilities: list[dict[str, Any]],
        is_launchpad: bool,
    ) -> tuple[int, bool, bool]:
        if get_tag(entity, GameTag.ZONE) != Zone.PLAY or not is_minion(entity):
            return 0, False, False

        has_mega_wf = bool(_get_optional_tag(entity, "MEGA_WINDFURY"))
        has_wf = bool(get_tag(entity, GameTag.WINDFURY))
        max_attacks = (4 if has_mega_wf else (2 if has_wf else 1)) + _get_optional_tag(
            entity, "EXTRA_ATTACKS_THIS_TURN"
        )
        num_attacks = _get_optional_tag(entity, "NUM_ATTACKS_THIS_TURN")

        has_charge = bool(get_tag(entity, GameTag.CHARGE))
        has_rush = bool(get_tag(entity, GameTag.RUSH))
        atk_by_rush = bool(_get_optional_tag(entity, "ATTACKABLE_BY_RUSH"))
        summoning_sick_turn = bool(_get_optional_tag(entity, "JUST_PLAYED")) or (
            bool(get_tag(entity, GameTag.EXHAUSTED))
            and num_attacks == 0
            and _get_optional_tag(entity, "NUM_TURNS_IN_PLAY") == 0
        )
        rush_restricted = bool((not has_charge) and (atk_by_rush or (has_rush and summoning_sick_turn)))

        has_unused_titan_abilities = bool(titan_abilities) and any(not ab["used"] for ab in titan_abilities)
        exhausted_blocked = bool(get_tag(entity, GameTag.EXHAUSTED)) and not (
            atk_by_rush
            or (has_rush and summoning_sick_turn and num_attacks < max_attacks)
            or (has_charge and num_attacks < max_attacks)
        )

        if (
            get_tag(entity, GameTag.ATK) <= 0
            or get_tag(entity, GameTag.DORMANT)
            or is_launchpad
            or _get_optional_tag(entity, "UNTOUCHABLE")
            or get_tag(entity, GameTag.FROZEN)
            or get_tag(entity, GameTag.CANT_ATTACK)
            or has_unused_titan_abilities
            or exhausted_blocked
        ):
            return 0, False, rush_restricted

        budget = max(0, max_attacks - num_attacks)
        # Intrinsic face eligibility (temporary enemy Taunt does NOT make a minion Rush-restricted!)
        can_face = bool(
            budget > 0
            and not rush_restricted
            and not _get_optional_tag(entity, "CANNOT_ATTACK_HEROES")
        )
        return budget, can_face, rush_restricted

    # My Hand
    my_hand: list[dict[str, Any]] = []
    for e in game.entities:
        if get_tag(e, GameTag.CONTROLLER) == my_id and get_tag(e, GameTag.ZONE) == Zone.HAND:
            ct = get_tag(e, GameTag.CARDTYPE)
            try:
                type_name = CardType(ct).name.capitalize() if ct else "Unknown"
            except ValueError:
                type_name = "Unknown"

            atk = None
            hp = None
            if ct == CardType.MINION:
                atk = get_tag(e, GameTag.ATK)
                hp = get_tag(e, GameTag.HEALTH)
            elif ct == CardType.WEAPON:
                atk = get_tag(e, GameTag.ATK)
                hp = _get_optional_tag(e, "DURABILITY") or get_tag(e, GameTag.HEALTH)
            elif is_location(e):
                hp = get_tag(e, GameTag.HEALTH)

            cid = getattr(e, "card_id", None) or ""
            is_coin = bool(_get_optional_tag(e, "COIN_CARD")) or cid == "GAME_005"
            text = card_description(e, db, spell_power=my_spell_power)
            eid = getattr(e, "id", 0)
            kw_meta = _entity_keyword_metadata(e, my_id)

            my_hand.append(
                {
                    "entity_id": eid,
                    "card_id": cid,
                    "name": card_name(e, db),
                    "cost": get_tag(e, GameTag.COST),
                    "atk": atk,
                    "hp": hp,
                    "type": type_name,
                    "races": card_races(e, db) if ct == CardType.MINION else [],
                    "spell_school": card_spell_school(e, db) if ct == CardType.SPELL else "",
                    "tags": collect_entity_tags(e),
                    "text": text,
                    "enchantments": summarize_enchantments([eid], skip_text=text, limit=3),
                    "zone_pos": get_tag(e, GameTag.ZONE_POSITION),
                    "is_coin": is_coin,
                    **kw_meta,
                    "attack_budget": 0,
                    "can_attack_face": False,
                    "rush_restricted": False,
                }
            )
    my_hand.sort(key=lambda c: c["zone_pos"])

    # Board (minions + locations)
    def board(pid: int) -> list[dict[str, Any]]:
        entities_on_board: list[dict[str, Any]] = []
        for e in game.entities:
            if get_tag(e, GameTag.CONTROLLER) != pid or get_tag(e, GameTag.ZONE) != Zone.PLAY:
                continue

            cid = getattr(e, "card_id", None) or ""
            eid = getattr(e, "id", 0)
            kw_meta = _entity_keyword_metadata(e, pid)

            if is_minion(e):
                tags = collect_entity_tags(e)
                silenced = "Silenced" in tags
                raw_text = "" if silenced else card_description(e, db)
                atk_budget, can_face, rush_restr = _minion_combat_flags(
                    e, pid, kw_meta["titan_abilities"], kw_meta["is_launchpad"]
                )
                entities_on_board.append(
                    {
                        "entity_id": eid,
                        "kind": "minion",
                        "card_id": cid,
                        "name": card_name(e, db),
                        "atk": get_tag(e, GameTag.ATK),
                        "hp": get_tag(e, GameTag.HEALTH) - get_tag(e, GameTag.DAMAGE),
                        "max_hp": get_tag(e, GameTag.HEALTH),
                        "races": card_races(e, db),
                        "spell_power": _get_optional_tag(e, "SPELLPOWER"),
                        "tags": tags,
                        "text": raw_text,
                        "enchantments": summarize_enchantments([eid], skip_text=raw_text, limit=3),
                        "zone_pos": get_tag(e, GameTag.ZONE_POSITION),
                        **kw_meta,
                        "attack_budget": atk_budget,
                        "can_attack_face": can_face,
                        "rush_restricted": rush_restr,
                    }
                )
            elif is_location(e):
                durability = get_tag(e, GameTag.HEALTH) - get_tag(e, GameTag.DAMAGE)
                tags = ["Location"]
                if bool(get_tag(e, GameTag.EXHAUSTED)) or bool(
                    _get_optional_tag(e, "LOCATION_ACTION_COOLDOWN")
                ):
                    tags.append("Cooldown")
                loc_text = card_description(e, db)
                entities_on_board.append(
                    {
                        "entity_id": eid,
                        "kind": "location",
                        "card_id": cid,
                        "name": card_name(e, db),
                        "atk": None,
                        "hp": durability,
                        "max_hp": get_tag(e, GameTag.HEALTH),
                        "races": [],
                        "spell_power": 0,
                        "tags": tags,
                        "text": loc_text,
                        "enchantments": summarize_enchantments([eid], skip_text=loc_text, limit=2),
                        "zone_pos": get_tag(e, GameTag.ZONE_POSITION),
                        **kw_meta,
                        "attack_budget": 0,
                        "can_attack_face": False,
                        "rush_restricted": False,
                    }
                )

        entities_on_board.sort(key=lambda m: m["zone_pos"])
        return entities_on_board

    # Track revealed / played cards & non-created cards drawn out of my deck
    starting_hero_ids = {
        get_tag(my_pl, GameTag.HERO_ENTITY),
        get_tag(opp_pl, GameTag.HERO_ENTITY),
    }
    tracked_card_types = {CardType.MINION, CardType.SPELL, CardType.WEAPON}
    loc_type = getattr(CardType, "LOCATION", None)
    if loc_type is not None:
        tracked_card_types.add(loc_type)
    tracked_card_types.add(CardType.HERO)  # collectible Hero cards (starting hero excluded via starting_hero_ids)

    revealed_zones = {Zone.PLAY, Zone.GRAVEYARD, Zone.SECRET, Zone.REMOVEDFROMGAME}
    ever_in_play_or_secret = _collect_entities_ever_in_play_or_secret(packet_tree)

    def collect_played_cards(pid: int) -> list[dict[str, Any]]:
        counts: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for e in game.entities:
            if get_tag(e, GameTag.CONTROLLER) != pid:
                continue
            eid = getattr(e, "id", None)
            if eid in starting_hero_ids:
                continue
            zone = get_tag(e, GameTag.ZONE)
            if zone not in revealed_zones:
                continue
            if get_tag(e, GameTag.CARDTYPE) not in tracked_card_types:
                continue
            # Exclude unplayed Discover option tokens discarded straight to GRAVEYARD / REMOVEDFROMGAME
            if (
                _get_optional_tag(e, "WAS_DISCOVER_OPTION")
                and zone not in (Zone.PLAY, Zone.SECRET)
                and not _get_optional_tag(e, "JUST_PLAYED")
                and not _get_optional_tag(e, "NUM_TURNS_IN_PLAY")
                and eid not in ever_in_play_or_secret
            ):
                continue
            cid = getattr(e, "card_id", None) or ""
            if not cid or cid == "GAME_005" or _get_optional_tag(e, "COIN_CARD"):
                continue
            if cid not in counts:
                order.append(cid)
                ct = get_tag(e, GameTag.CARDTYPE)
                try:
                    ct_name = CardType(ct).name.capitalize() if ct else "Unknown"
                except ValueError:
                    ct_name = "Unknown"
                counts[cid] = {
                    "card_id": cid,
                    "name": card_name(e, db),
                    "cost": get_tag(e, GameTag.COST),
                    "type": ct_name,
                    "text": card_description(e, db, include_dynamic=False),
                    "count": 0,
                }
            counts[cid]["count"] += 1
        return [counts[cid] for cid in order]

    def collect_my_drawn_card_ids(pid: int) -> dict[str, int]:
        drawn: dict[str, int] = {}
        for e in game.entities:
            if get_tag(e, GameTag.CONTROLLER) != pid:
                continue
            if getattr(e, "id", None) in starting_hero_ids:
                continue
            zone = get_tag(e, GameTag.ZONE)
            if zone in (Zone.DECK, Zone.INVALID, Zone.SETASIDE):
                continue
            if get_tag(e, GameTag.CARDTYPE) not in tracked_card_types:
                continue
            if _get_optional_tag(e, "CREATOR") or _get_optional_tag(e, "CREATOR_DBID"):
                continue
            cid = getattr(e, "card_id", None) or ""
            if not cid or cid == "GAME_005" or _get_optional_tag(e, "COIN_CARD"):
                continue
            drawn[cid] = drawn.get(cid, 0) + 1
        return drawn

    step_val = get_game_step(game)
    try:
        step_name = Step(step_val).name if step_val else "INVALID"
    except ValueError:
        step_name = str(step_val)

    mulligan_val = get_tag(my_pl, GameTag.MULLIGAN_STATE)
    try:
        mulligan_name = Mulligan(mulligan_val).name if mulligan_val else "INVALID"
    except ValueError:
        mulligan_name = str(mulligan_val)

    if is_game_over(game):
        phase = "gameover"
    elif step_val == Step.BEGIN_MULLIGAN:
        phase = "mulligan"
    else:
        phase = "play"

    my_hero_dict = hero_info(find_hero(my_id), my_pl, my_id, my_spell_power)
    opp_hero_dict = hero_info(find_hero(opp_id), opp_pl, opp_id, opp_spell_power)
    my_played = collect_played_cards(my_id)
    opp_revealed = collect_played_cards(opp_id)

    opp_max_hp_raw = opp_hero_dict.get("max_hp", 30)
    opp_max_hp_int = int(opp_max_hp_raw) if isinstance(opp_max_hp_raw, int) else 30

    opp_hand = extract_opponent_hand(packet_tree, game, opp_id, db)
    secret_analysis = analyze_secrets(packet_tree, game, my_id, opp_id, format_type, db)
    opp_archetype = classify_opponent_archetype(
        opp_hero_dict["name"],
        opp_revealed,
        format_type=format_type,
        opp_max_hp=opp_max_hp_int,
    )
    options_snapshot, active_choice, animation_sync = extract_options_and_choices(
        raw_log,
        packet_tree,
        game,
        my_id,
        db,
    )

    return {
        "turn": turn,
        "phase": phase,
        "step": step_name,
        "format_type": format_type,
        "my_mulligan_state": mulligan_name,
        "my_outcome": get_player_outcome(my_pl),
        "is_first_player": bool(get_tag(my_pl, GameTag.FIRST_PLAYER)),
        "my_player_id": my_id,
        "my_player": my_pl.name or f"Player {my_id}",
        "opp_player": opp_pl.name or f"Player {opp_id}",
        "is_my_turn": bool(get_tag(my_pl, GameTag.CURRENT_PLAYER)),
        "my_hero": my_hero_dict,
        "opp_hero": opp_hero_dict,
        "my_hand": my_hand,
        "opp_hand": opp_hand,
        "my_board": board(my_id),
        "opp_board": board(opp_id),
        "my_played_cards": my_played,
        "opp_revealed_cards": opp_revealed,
        "my_drawn_card_ids": collect_my_drawn_card_ids(my_id),
        "secret_analysis": secret_analysis,
        "opp_archetype": opp_archetype,
        "legal_options": options_snapshot.to_dict(),
        "active_choice": active_choice.to_dict() if active_choice is not None else None,
        "animation_sync": animation_sync.to_dict(),
    }
