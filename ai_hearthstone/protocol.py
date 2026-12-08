"""2026 Hearthstone Power.log & LoadingScreen.log protocol, options, choices, and animation sync."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any

from hearthstone.enums import (
    CardType,
    ChoiceType,
    GameTag,
    OptionType,
    Step,
    Zone,
)
from hslog import packets
from hslog.player import coerce_to_entity_id

from .parser import (
    _get_optional_tag,
    card_description,
    card_name,
    detect_my_player_id,
    get_game_step,
    get_players,
    get_tag,
    is_game_over,
    is_location,
    parse_log_bundle,
    slice_latest_game,
)

# State-mutating opcodes emitted identically in GameState.DebugPrintPower() and PowerTaskList.DebugPrintPower()
_STATE_OPCODES: frozenset[str] = frozenset(
    {
        "CREATE_GAME",
        "FULL_ENTITY",
        "SHOW_ENTITY",
        "HIDE_ENTITY",
        "CHANGE_ENTITY",
        "TAG_CHANGE",
        "SHUFFLE_DECK",
        "CACHED_TAG_FOR_DORMANT_CHANGE",
        "RESET_GAME",
    }
)

_GS_POWER_MARKER = "GameState.DebugPrintPower() - "
_PTL_POWER_MARKER = "PowerTaskList.DebugPrintPower() - "
_PREPARE_TASKLIST_RE = re.compile(
    r"PowerProcessor\.PrepareHistoryForCurrentTaskList\(\)\s*-\s*m_currentTaskList=(\d+)"
)
_END_TASKLIST_RE = re.compile(
    r"PowerProcessor\.EndCurrentTaskList\(\)\s*-\s*m_currentTaskList=(\d+)"
)
_CHOICE_SHOW_BEGIN_RE = re.compile(
    r"ChoiceCardMgr\.WaitThenShowChoices\(\)\s*-\s*id=(\d+)\s+BEGIN"
)
_CHOICE_HIDE_RE = re.compile(
    r"ChoiceCardMgr\.WaitThenHideChoicesFromPacket\(\)\s*-\s*id=(\d+)"
)
_DEBUG_PRINT_OPTIONS_ID_RE = re.compile(
    r"GameState\.DebugPrintOptions\(\)\s*-\s*id=(\d+)"
)
_SEND_OPTION_MARKER = "GameState.SendOption() - selectedOption="

_SCENE_PRE_UNLOAD_RE = re.compile(
    r"LoadingScreen\.OnScene(?:PreUnload|Unloaded)\(\)\s*-\s*prevMode=(\w+)\s+nextMode=(\w+)"
)
_SCENE_LOADED_RE = re.compile(
    r"LoadingScreen\.OnSceneLoaded\(\)\s*-\s*prevMode=(\w+)\s+currMode=(\w+)"
)
_SCENE_INSTANT_END_MARKER = "LoadingScreen.OnSceneLoaded() - END - INVALID != Phase.WAITING_FOR_SCENE_LOAD"
_FADE_IN_COMPLETE_MARKER = "LoadingScreen.OnFadeInComplete()"

_PLAY_BLOCKER_ERRORS: frozenset[str] = frozenset(
    {
        "REQ_NUM_MINION_SLOTS",
        "REQ_MINION_CAP",
        "REQ_TARGET_TO_PLAY",
    }
)


@dataclass(slots=True)
class LegalTarget:
    entity_id: int
    name: str
    zone: str
    controller: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "name": self.name,
            "zone": self.zone,
            "controller": self.controller,
        }


@dataclass(slots=True)
class LegalSubOption:
    index: int
    entity_id: int
    card_id: str
    name: str
    text: str
    targets: list[LegalTarget] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "entity_id": self.entity_id,
            "card_id": self.card_id,
            "name": self.name,
            "text": self.text,
            "targets": [t.to_dict() for t in self.targets],
        }


@dataclass(slots=True)
class LegalOption:
    option_index: int
    action_type: str
    entity_id: int | None
    card_id: str
    name: str
    zone: str
    zone_pos: int
    cost: int | None
    sub_options: list[LegalSubOption] = field(default_factory=list)
    targets: list[LegalTarget] = field(default_factory=list)
    requires_target: bool = False
    can_choose_position: bool = False
    total_sub_options: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "option_index": self.option_index,
            "action_type": self.action_type,
            "entity_id": self.entity_id,
            "card_id": self.card_id,
            "name": self.name,
            "zone": self.zone,
            "zone_pos": self.zone_pos,
            "cost": self.cost,
            "sub_options": [s.to_dict() for s in self.sub_options],
            "targets": [t.to_dict() for t in self.targets],
            "requires_target": self.requires_target,
            "can_choose_position": self.can_choose_position,
            "total_sub_options": self.total_sub_options,
        }


@dataclass(slots=True)
class OptionsSnapshot:
    options_id: int
    is_active: bool
    can_end_turn: bool
    end_turn_option_index: int | None
    options: list[LegalOption] = field(default_factory=list)
    ui_ready: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "options_id": self.options_id,
            "is_active": self.is_active,
            "can_end_turn": self.can_end_turn,
            "end_turn_option_index": self.end_turn_option_index,
            "options": [o.to_dict() for o in self.options],
            "ui_ready": self.ui_ready,
        }


@dataclass(slots=True)
class ChoiceCard:
    index: int
    entity_id: int
    card_id: str
    name: str
    cost: int | None
    atk: int | None
    hp: int | None
    card_type: str
    text: str
    is_coin: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "entity_id": self.entity_id,
            "card_id": self.card_id,
            "name": self.name,
            "cost": self.cost,
            "atk": self.atk,
            "hp": self.hp,
            "card_type": self.card_type,
            "text": self.text,
            "is_coin": self.is_coin,
        }


@dataclass(slots=True)
class ActiveChoice:
    choice_id: int
    choice_type: str
    player_id: int
    count_min: int
    count_max: int
    source_entity_id: int | None
    source_name: str
    tasklist_id: int | None
    ui_ready: bool
    cards: list[ChoiceCard] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "choice_id": self.choice_id,
            "choice_type": self.choice_type,
            "player_id": self.player_id,
            "count_min": self.count_min,
            "count_max": self.count_max,
            "source_entity_id": self.source_entity_id,
            "source_name": self.source_name,
            "tasklist_id": self.tasklist_id,
            "ui_ready": self.ui_ready,
            "cards": [c.to_dict() for c in self.cards],
        }


@dataclass(slots=True)
class AnimationSyncState:
    gs_state_ops: int
    ptl_state_ops: int
    open_tasklists: set[int] = field(default_factory=set)
    last_ended_tasklist: int = 0
    ready_choice_ids: set[int] = field(default_factory=set)
    options_clickable: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "gs_state_ops": self.gs_state_ops,
            "ptl_state_ops": self.ptl_state_ops,
            "open_tasklists": sorted(self.open_tasklists),
            "last_ended_tasklist": self.last_ended_tasklist,
            "ready_choice_ids": sorted(self.ready_choice_ids),
            "options_clickable": self.options_clickable,
        }


@dataclass(slots=True)
class SceneState:
    mode: str
    prev_mode: str
    transitioning: bool
    fade_in_complete: bool
    gameplay_active: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "prev_mode": self.prev_mode,
            "transitioning": self.transitioning,
            "fade_in_complete": self.fade_in_complete,
            "gameplay_active": self.gameplay_active,
        }


def split_complete_lines(buffer: str) -> tuple[str, str]:
    """
    Split a raw text stream buffer into `(complete_lines_chunk, trailing_incomplete_line)`
    so `hslog` never attempts to parse a mid-flush partial line.
    """
    if not buffer:
        return "", ""
    idx = buffer.rfind("\n")
    if idx == -1:
        return "", buffer
    return buffer[: idx + 1], buffer[idx + 1 :]


def _pick_file_in_dir(directory: str, primary: str, fallback: str = "", allow_old: bool = False) -> str:
    p1 = os.path.join(directory, primary)
    if os.path.isfile(p1):
        return p1
    if allow_old and fallback:
        p2 = os.path.join(directory, fallback)
        if os.path.isfile(p2):
            return p2
    return ""


def resolve_session_logs(logs_dir_or_file: str, allow_old: bool = False) -> dict[str, str]:
    """
    Resolve active session log paths `{"power_log": ..., "decks_log": ..., "loading_screen_log": ...}`.

    - Live watching (`allow_old=False`): selects only `Power.log` / `LoadingScreen.log` / `Decks.log`.
    - Offline replay (`allow_old=True`): also falls back to `Power_old.log` / `LoadingScreen_old.log`.
    """
    empty = {"power_log": "", "decks_log": "", "loading_screen_log": ""}
    if not logs_dir_or_file:
        return empty

    if os.path.isfile(logs_dir_or_file):
        session_dir = os.path.dirname(os.path.abspath(logs_dir_or_file))
        base = os.path.basename(logs_dir_or_file).lower()
        if base == "power_old.log" and not allow_old:
            power = _pick_file_in_dir(session_dir, "Power.log", allow_old=False)
        elif base.startswith("power"):
            power = logs_dir_or_file
        else:
            power = _pick_file_in_dir(session_dir, "Power.log", "Power_old.log", allow_old=allow_old)

        decks = (
            logs_dir_or_file
            if base.startswith("decks")
            else _pick_file_in_dir(session_dir, "Decks.log", "Decks_old.log", allow_old=allow_old)
        )
        if base == "loadingscreen_old.log" and not allow_old:
            loading = _pick_file_in_dir(session_dir, "LoadingScreen.log", allow_old=False)
        elif base.startswith("loadingscreen"):
            loading = logs_dir_or_file
        else:
            loading = _pick_file_in_dir(
                session_dir, "LoadingScreen.log", "LoadingScreen_old.log", allow_old=allow_old
            )
        return {"power_log": power, "decks_log": decks, "loading_screen_log": loading}

    if not os.path.isdir(logs_dir_or_file):
        return empty

    # Check if `logs_dir_or_file` is directly a session folder
    direct_power = _pick_file_in_dir(logs_dir_or_file, "Power.log", "Power_old.log", allow_old=allow_old)
    direct_decks = _pick_file_in_dir(logs_dir_or_file, "Decks.log", "Decks_old.log", allow_old=allow_old)
    direct_loading = _pick_file_in_dir(
        logs_dir_or_file, "LoadingScreen.log", "LoadingScreen_old.log", allow_old=allow_old
    )
    if direct_power or direct_decks or direct_loading:
        return {
            "power_log": direct_power,
            "decks_log": direct_decks,
            "loading_screen_log": direct_loading,
        }

    try:
        entries = os.listdir(logs_dir_or_file)
    except OSError:
        return empty

    subdirs = [
        os.path.join(logs_dir_or_file, name)
        for name in entries
        if os.path.isdir(os.path.join(logs_dir_or_file, name))
    ]
    if not subdirs:
        return empty

    power_candidates: list[tuple[float, str, str]] = []
    for sd in subdirs:
        pw = _pick_file_in_dir(sd, "Power.log", "Power_old.log", allow_old=allow_old)
        if pw:
            try:
                mtime = os.path.getmtime(pw)
            except OSError:
                mtime = 0.0
            power_candidates.append((mtime, sd, pw))

    if power_candidates:
        power_candidates.sort(key=lambda item: item[0], reverse=True)
        _, best_dir, best_power = power_candidates[0]
        decks = _pick_file_in_dir(best_dir, "Decks.log", "Decks_old.log", allow_old=allow_old)
        loading = _pick_file_in_dir(
            best_dir, "LoadingScreen.log", "LoadingScreen_old.log", allow_old=allow_old
        )
        return {
            "power_log": best_power,
            "decks_log": decks,
            "loading_screen_log": loading,
        }

    # No session subdir has a matching Power log yet (e.g. client is in menu before first match)
    aux_candidates: list[tuple[float, str]] = []
    for sd in subdirs:
        ls = _pick_file_in_dir(sd, "LoadingScreen.log", "LoadingScreen_old.log", allow_old=allow_old)
        dk = _pick_file_in_dir(sd, "Decks.log", "Decks_old.log", allow_old=allow_old)
        ref = ls or dk
        if ref:
            try:
                mtime = os.path.getmtime(ref)
            except OSError:
                mtime = 0.0
            aux_candidates.append((mtime, sd))

    if not aux_candidates:
        return empty

    aux_candidates.sort(key=lambda item: item[0], reverse=True)
    _, best_aux_dir = aux_candidates[0]
    return {
        "power_log": "",
        "decks_log": _pick_file_in_dir(best_aux_dir, "Decks.log", "Decks_old.log", allow_old=allow_old),
        "loading_screen_log": _pick_file_in_dir(
            best_aux_dir, "LoadingScreen.log", "LoadingScreen_old.log", allow_old=allow_old
        ),
    }


def parse_loading_screen_log(content: str) -> SceneState:
    """Parse `LoadingScreen.log` content and compute the current client scene & curtain transition state."""
    mode = "INVALID"
    prev_mode = "INVALID"
    transitioning = False
    fade_in_complete = False

    if not content:
        return SceneState(
            mode=mode,
            prev_mode=prev_mode,
            transitioning=transitioning,
            fade_in_complete=fade_in_complete,
            gameplay_active=False,
        )

    for line in content.splitlines():
        if "LoadingScreen." not in line:
            continue

        m_unload = _SCENE_PRE_UNLOAD_RE.search(line)
        if m_unload:
            prev_mode, mode = m_unload.group(1), m_unload.group(2)
            transitioning = True
            fade_in_complete = False
            continue

        m_loaded = _SCENE_LOADED_RE.search(line)
        if m_loaded:
            prev_mode, mode = m_loaded.group(1), m_loaded.group(2)
            transitioning = True
            fade_in_complete = False
            continue

        if _SCENE_INSTANT_END_MARKER in line or _FADE_IN_COMPLETE_MARKER in line:
            transitioning = False
            fade_in_complete = True

    gameplay_active = bool(mode == "GAMEPLAY" and not transitioning and fade_in_complete)
    return SceneState(
        mode=mode,
        prev_mode=prev_mode,
        transitioning=transitioning,
        fade_in_complete=fade_in_complete,
        gameplay_active=gameplay_active,
    )


def compute_animation_sync(raw_game_log: str) -> tuple[AnimationSyncState, bool]:
    """
    Scan a single-game `Power.log` slice and return `(AnimationSyncState, option_sent_after_last_options)`.
    """
    gs_ops = 0
    ptl_ops = 0
    has_ptl_or_tasklist_stream = False
    open_tasklists: set[int] = set()
    last_ended = 0
    ready_choices: set[int] = set()
    option_sent_pending = False

    if raw_game_log:
        sliced = slice_latest_game(raw_game_log)
        for line in sliced.splitlines():
            if _GS_POWER_MARKER in line:
                msg = line.split(_GS_POWER_MARKER, 1)[1].lstrip()
                op = msg.split(None, 1)[0] if msg else ""
                if op in _STATE_OPCODES:
                    gs_ops += 1
            elif _PTL_POWER_MARKER in line:
                has_ptl_or_tasklist_stream = True
                msg = line.split(_PTL_POWER_MARKER, 1)[1].lstrip()
                op = msg.split(None, 1)[0] if msg else ""
                if op in _STATE_OPCODES:
                    ptl_ops += 1
            elif "GameState.DebugPrintPowerList()" in line or "PowerTaskList.DebugDump()" in line:
                has_ptl_or_tasklist_stream = True
            elif "PowerProcessor." in line:
                has_ptl_or_tasklist_stream = True
                m_prep = _PREPARE_TASKLIST_RE.search(line)
                if m_prep:
                    open_tasklists.add(int(m_prep.group(1)))
                    continue
                m_end = _END_TASKLIST_RE.search(line)
                if m_end:
                    tid = int(m_end.group(1))
                    open_tasklists.discard(tid)
                    if tid > last_ended:
                        last_ended = tid
            elif "ChoiceCardMgr." in line:
                m_begin = _CHOICE_SHOW_BEGIN_RE.search(line)
                if m_begin:
                    ready_choices.add(int(m_begin.group(1)))
                    continue
                m_hide = _CHOICE_HIDE_RE.search(line)
                if m_hide:
                    ready_choices.discard(int(m_hide.group(1)))
            elif _DEBUG_PRINT_OPTIONS_ID_RE.search(line):
                option_sent_pending = False
            elif _SEND_OPTION_MARKER in line:
                option_sent_pending = True

    # For pure-GameState synthetic unit tests that omit PowerTaskList/PowerProcessor lines completely,
    # treat PTL state ops as caught up with GS state ops.
    if not has_ptl_or_tasklist_stream and gs_ops > 0 and ptl_ops == 0:
        ptl_ops = gs_ops

    options_clickable = bool(
        gs_ops == ptl_ops and len(open_tasklists) == 0 and not option_sent_pending
    )
    return (
        AnimationSyncState(
            gs_state_ops=gs_ops,
            ptl_state_ops=ptl_ops,
            open_tasklists=open_tasklists,
            last_ended_tasklist=last_ended,
            ready_choice_ids=ready_choices,
            options_clickable=options_clickable,
        ),
        option_sent_pending,
    )


def _card_xml_tag(entity: Any, db: dict[str, Any], tag_id: int) -> int:
    cid = getattr(entity, "card_id", None)
    if not cid or cid not in db:
        return 0
    tags = getattr(db[cid], "tags", None) or {}
    return int(tags.get(tag_id, 0) or 0)


def _coerce_ref_to_entity_id(
    ref: Any,
    name_to_entity_id: dict[str, int],
) -> int | None:
    if ref is None:
        return None
    if isinstance(ref, int):
        return ref if ref > 0 else None
    try:
        eid = coerce_to_entity_id(ref)
        if eid:
            return int(eid)
    except Exception:
        pass
    name = getattr(ref, "name", None)
    if name and name in name_to_entity_id:
        return name_to_entity_id[name]
    if isinstance(ref, str) and ref in name_to_entity_id:
        return name_to_entity_id[ref]
    return None


def _resolve_choice_player_id(
    choice_pkt: packets.Choices,
    entity_id_to_pid: dict[int, int],
    name_to_pid: dict[str, int],
    entities_by_id: dict[int, Any],
) -> int:
    ref = choice_pkt.entity
    if isinstance(ref, int):
        if ref in entity_id_to_pid:
            return entity_id_to_pid[ref]
        if ref in (1, 2) and ref in entity_id_to_pid.values():
            return ref
    else:
        pid = getattr(ref, "player_id", None)
        if pid:
            return int(pid)
        eid = getattr(ref, "entity_id", None)
        if eid and int(eid) in entity_id_to_pid:
            return entity_id_to_pid[int(eid)]
        name = getattr(ref, "name", None)
        if name and name in name_to_pid:
            return name_to_pid[name]

    # Fallback: inspect offered entities' CONTROLLER tag (e.g. Mulligan cards)
    for item in choice_pkt.choices:
        c_eid = item if isinstance(item, int) else getattr(item, "entity_id", 0)
        ent = entities_by_id.get(int(c_eid or 0))
        if ent is not None:
            ctrl = get_tag(ent, GameTag.CONTROLLER)
            if ctrl:
                return ctrl
    return 0


def _zone_name(entity: Any) -> str:
    z = get_tag(entity, GameTag.ZONE)
    try:
        return Zone(z).name if z else "INVALID"
    except ValueError:
        return str(z)


def _entity_display_name(entity: Any | None, db: dict[str, Any]) -> str:
    if entity is None:
        return "Unknown"
    if type(entity).__name__ == "Player":
        return getattr(entity, "name", None) or f"Player {getattr(entity, 'player_id', '')}".strip()
    if type(entity).__name__ == "Game":
        return "GameEntity"
    return card_name(entity, db)


def _is_power_legal(error: Any) -> bool:
    return error in (None, "", "NONE")


def _is_end_turn_legal(error: Any) -> bool:
    return error in (None, "", "NONE", "INVALID")


def _build_legal_target(
    target_eid: int,
    entities_by_id: dict[int, Any],
    db: dict[str, Any],
) -> LegalTarget:
    ent = entities_by_id.get(target_eid)
    if ent is None:
        return LegalTarget(entity_id=target_eid, name="Unknown", zone="INVALID", controller=0)
    return LegalTarget(
        entity_id=target_eid,
        name=_entity_display_name(ent, db),
        zone=_zone_name(ent),
        controller=get_tag(ent, GameTag.CONTROLLER),
    )


def extract_options_and_choices(
    raw_game_log: str,
    packet_tree: Any,
    exported_game: Any,
    my_player_id: int | None,
    db: dict[str, Any] | None,
) -> tuple[OptionsSnapshot, ActiveChoice | None, AnimationSyncState]:
    """
    Extract zero-drift `OptionsSnapshot`, `ActiveChoice`, and `AnimationSyncState`
    from the latest game's raw log, `hslog` packet tree, and exported entity state.
    """
    card_db = db if db is not None else {}
    latest_raw = slice_latest_game(raw_game_log) if raw_game_log else ""

    if (packet_tree is None or exported_game is None) and latest_raw:
        parsed_tree, parsed_game = parse_log_bundle(latest_raw)
        if packet_tree is None:
            packet_tree = parsed_tree
        if exported_game is None:
            exported_game = parsed_game

    sync, option_sent_pending = compute_animation_sync(latest_raw)

    if exported_game is None:
        return (
            OptionsSnapshot(
                options_id=0,
                is_active=False,
                can_end_turn=False,
                end_turn_option_index=None,
                options=[],
            ),
            None,
            sync,
        )

    my_pid = detect_my_player_id(exported_game, override_pid=my_player_id)
    players = get_players(exported_game)
    my_pl = next((p for p in players if p.player_id == my_pid), players[0] if players else None)

    entity_id_to_pid: dict[int, int] = {int(p.id): int(p.player_id) for p in players}
    name_to_pid: dict[str, int] = {p.name: int(p.player_id) for p in players if getattr(p, "name", None)}
    name_to_entity_id: dict[str, int] = {p.name: int(p.id) for p in players if getattr(p, "name", None)}
    entities_by_id: dict[int, Any] = {int(getattr(e, "id", 0)): e for e in exported_game.entities}
    game_entity_id = int(getattr(exported_game, "id", 1) or 1)
    entities_by_id[game_entity_id] = exported_game
    name_to_entity_id["GameEntity"] = game_entity_id

    avail_mana = 0
    player_launch_discount = 0
    if my_pl is not None:
        res = get_tag(my_pl, GameTag.RESOURCES)
        used = get_tag(my_pl, GameTag.RESOURCES_USED)
        temp_res = _get_optional_tag(my_pl, "TEMP_RESOURCES")
        avail_mana = max(0, res - used + temp_res)
        player_launch_discount = int(my_pl.tags.get(3640, 0) or 0)

    my_spell_power = 0
    sp_sources = {CardType.MINION, CardType.HERO, CardType.WEAPON, CardType.PLAYER}
    for ent in exported_game.entities:
        if get_tag(ent, GameTag.CONTROLLER) == my_pid and get_tag(ent, GameTag.ZONE) == Zone.PLAY:
            if get_tag(ent, GameTag.CARDTYPE) in sp_sources:
                my_spell_power += _get_optional_tag(ent, "SPELLPOWER")

    # Walk packet_tree to track latest Options, SendOption consumption, and simultaneous Choices
    latest_options_pkt: packets.Options | None = None
    options_consumed = option_sent_pending
    open_choices: dict[int, packets.Choices] = {}

    if packet_tree is not None:
        for pkt in packet_tree.recursive_iter():
            if isinstance(pkt, packets.Options):
                latest_options_pkt = pkt
                options_consumed = False
            elif isinstance(pkt, packets.SendOption):
                options_consumed = True
            elif isinstance(pkt, packets.Choices):
                open_choices[int(pkt.id)] = pkt
            elif isinstance(pkt, (packets.SendChoices, packets.ChosenEntities)):
                open_choices.pop(int(pkt.id), None)

    if option_sent_pending:
        options_consumed = True

    # Build ActiveChoice for `my_pid` (if any choice for `my_pid` remains open)
    active_choice: ActiveChoice | None = None
    game_step = get_game_step(exported_game)
    game_over = is_game_over(exported_game)

    if not game_over and open_choices:
        my_open: list[packets.Choices] = []
        for cid_key, cpkt in open_choices.items():
            cpid = _resolve_choice_player_id(cpkt, entity_id_to_pid, name_to_pid, entities_by_id)
            try:
                ctype_name = ChoiceType(int(cpkt.type)).name
            except (ValueError, TypeError):
                ctype_name = str(cpkt.type)
            if ctype_name == "MULLIGAN" and game_step != Step.BEGIN_MULLIGAN:
                continue
            if cpid == my_pid:
                my_open.append(cpkt)

        if my_open:
            chosen_pkt = my_open[-1]
            choice_id = int(chosen_pkt.id)
            try:
                ctype_str = ChoiceType(int(chosen_pkt.type)).name
            except (ValueError, TypeError):
                ctype_str = str(chosen_pkt.type)

            tasklist_id = int(chosen_pkt.tasklist) if chosen_pkt.tasklist is not None else None
            src_eid = _coerce_ref_to_entity_id(chosen_pkt.source, name_to_entity_id)
            src_ent = entities_by_id.get(src_eid) if src_eid is not None else None
            src_name = _entity_display_name(src_ent, card_db) if src_ent is not None else ""

            animations_settled = bool(sync.gs_state_ops == sync.ptl_state_ops and len(sync.open_tasklists) == 0)
            if ctype_str == "GENERAL":
                ui_ready = choice_id in sync.ready_choice_ids
            elif ctype_str == "MULLIGAN":
                ui_ready = animations_settled
            elif ctype_str == "TARGET":
                ui_ready = True if not tasklist_id else (sync.last_ended_tasklist >= tasklist_id)
            else:
                ui_ready = animations_settled

            choice_cards: list[ChoiceCard] = []
            for idx, raw_c in enumerate(chosen_pkt.choices):
                ceid = _coerce_ref_to_entity_id(raw_c, name_to_entity_id) or 0
                cent = entities_by_id.get(ceid)
                if cent is None:
                    choice_cards.append(
                        ChoiceCard(
                            index=idx,
                            entity_id=ceid,
                            card_id="",
                            name="Unknown",
                            cost=None,
                            atk=None,
                            hp=None,
                            card_type="Unknown",
                            text="",
                            is_coin=False,
                        )
                    )
                    continue

                ccid = getattr(cent, "card_id", None) or ""
                ct = get_tag(cent, GameTag.CARDTYPE)
                try:
                    ct_str = CardType(ct).name.capitalize() if ct else "Unknown"
                except ValueError:
                    ct_str = "Unknown"

                is_coin = bool(_get_optional_tag(cent, "COIN_CARD")) or ccid == "GAME_005"
                c_cost: int | None
                if ct in (CardType.HERO, CardType.PLAYER, CardType.GAME) and GameTag.COST not in cent.tags:
                    c_cost = None
                else:
                    c_cost = get_tag(cent, GameTag.COST)

                c_atk: int | None = None
                c_hp: int | None = None
                if ct == CardType.MINION:
                    c_atk = get_tag(cent, GameTag.ATK)
                    c_hp = get_tag(cent, GameTag.HEALTH) - get_tag(cent, GameTag.DAMAGE)
                elif ct == CardType.HERO:
                    c_atk = get_tag(cent, GameTag.ATK)
                    c_hp = get_tag(cent, GameTag.HEALTH) - get_tag(cent, GameTag.DAMAGE)
                elif ct == CardType.WEAPON:
                    c_atk = get_tag(cent, GameTag.ATK)
                    dur = _get_optional_tag(cent, "DURABILITY") or get_tag(cent, GameTag.HEALTH)
                    c_hp = max(0, dur - get_tag(cent, GameTag.DAMAGE))
                elif is_location(cent):
                    c_hp = get_tag(cent, GameTag.HEALTH) - get_tag(cent, GameTag.DAMAGE)

                choice_cards.append(
                    ChoiceCard(
                        index=idx,
                        entity_id=ceid,
                        card_id=ccid,
                        name=_entity_display_name(cent, card_db),
                        cost=c_cost,
                        atk=c_atk,
                        hp=c_hp,
                        card_type=ct_str,
                        text=card_description(cent, card_db, spell_power=my_spell_power),
                        is_coin=is_coin,
                    )
                )

            active_choice = ActiveChoice(
                choice_id=choice_id,
                choice_type=ctype_str,
                player_id=my_pid,
                count_min=int(chosen_pkt.min),
                count_max=int(chosen_pkt.max),
                source_entity_id=src_eid,
                source_name=src_name,
                tasklist_id=tasklist_id,
                ui_ready=ui_ready,
                cards=choice_cards,
            )

    # Parse latest Options packet into OptionsSnapshot
    if latest_options_pkt is None:
        return (
            OptionsSnapshot(
                options_id=0,
                is_active=False,
                can_end_turn=False,
                end_turn_option_index=None,
                options=[],
            ),
            active_choice,
            sync,
        )

    # Group all POWER options by resolved entity_id to disambiguate dual-option Tradeable / Forge cards
    power_options_by_eid: dict[int, list[packets.Option]] = {}
    for opt in latest_options_pkt.options:
        if opt.type == OptionType.POWER:
            oeid = _coerce_ref_to_entity_id(opt.entity, name_to_entity_id)
            if oeid is not None:
                power_options_by_eid.setdefault(oeid, []).append(opt)

    dual_action_override: dict[int, tuple[str, int]] = {}  # id(opt) -> (action_type, cost)
    for oeid, all_opts in power_options_by_eid.items():
        ent = entities_by_id.get(oeid)
        if ent is None or get_tag(ent, GameTag.ZONE) != Zone.HAND:
            continue

        is_tradeable = bool(_get_optional_tag(ent, "TRADEABLE") or _card_xml_tag(ent, card_db, 1720))
        is_forged = bool(_get_optional_tag(ent, "FORGED") or ent.tags.get(3011, 0))
        is_unforged_forge = bool(
            (_get_optional_tag(ent, "FORGE") or _card_xml_tag(ent, card_db, 2785)) and not is_forged
        )
        if not (is_tradeable or is_unforged_forge):
            continue

        deck_action_type = "TRADE" if is_tradeable else "FORGE"
        default_deck_cost = 1 if is_tradeable else 2
        deck_action_cost = (
            _get_optional_tag(ent, "DECK_ACTION_COST")
            or _card_xml_tag(ent, card_db, 1743)
            or default_deck_cost
        )
        card_cost = get_tag(ent, GameTag.COST)
        legal_opts = [o for o in all_opts if _is_power_legal(o.error)]

        if len(legal_opts) >= 2:
            dual_action_override[id(legal_opts[0])] = ("PLAY_CARD", card_cost)
            dual_action_override[id(legal_opts[1])] = (deck_action_type, deck_action_cost)
        elif len(legal_opts) == 1 and len(all_opts) >= 2:
            sole_legal = legal_opts[0]
            other_errors = {
                str(o.error)
                for o in all_opts
                if o is not sole_legal and o.error not in (None, "", "NONE")
            }
            # Any non-mana play requirement (e.g. REQ_TARGET_TO_PLAY, REQ_MINIMUM_ENEMY_MINIONS,
            # REQ_DAMAGED_TARGET, REQ_ENOUGH_CORPSES, REQ_MINION_CAP) can only block PLAY_CARD,
            # never TRADE/FORGE, so the sole legal option must be the deck action.
            has_non_mana_play_blocker = any(
                err != "REQ_ENOUGH_MANA" and err.startswith("REQ_")
                for err in other_errors
            ) or bool(other_errors & _PLAY_BLOCKER_ERRORS)
            if (avail_mana < card_cost or has_non_mana_play_blocker) and avail_mana >= deck_action_cost:
                dual_action_override[id(sole_legal)] = (deck_action_type, deck_action_cost)
            else:
                dual_action_override[id(sole_legal)] = ("PLAY_CARD", card_cost)

    legal_options: list[LegalOption] = []
    can_end_turn = False
    end_turn_option_index: int | None = None

    for opt in latest_options_pkt.options:
        opt_idx = int(opt.id)

        if opt.type == OptionType.END_TURN:
            if _is_end_turn_legal(opt.error):
                can_end_turn = True
                end_turn_option_index = opt_idx
                legal_options.append(
                    LegalOption(
                        option_index=opt_idx,
                        action_type="END_TURN",
                        entity_id=None,
                        card_id="",
                        name="End Turn",
                        zone="",
                        zone_pos=0,
                        cost=None,
                        sub_options=[],
                        targets=[],
                        requires_target=False,
                        can_choose_position=False,
                    )
                )
            continue

        if opt.type != OptionType.POWER or not _is_power_legal(opt.error):
            continue

        oeid = _coerce_ref_to_entity_id(opt.entity, name_to_entity_id)
        ent = entities_by_id.get(oeid) if oeid is not None else None

        sub_options: list[LegalSubOption] = []
        direct_targets: list[LegalTarget] = []
        total_sub_options = 0

        for child in opt.options:
            if child.optype == "subOption":
                total_sub_options += 1
                if not _is_power_legal(child.error):
                    continue
                sub_eid = _coerce_ref_to_entity_id(child.entity, name_to_entity_id) or 0
                sub_ent = entities_by_id.get(sub_eid)
                sub_cid = getattr(sub_ent, "card_id", None) or ""
                sub_targets: list[LegalTarget] = []
                for gc in child.options:
                    if gc.optype == "target" and _is_power_legal(gc.error):
                        t_eid = _coerce_ref_to_entity_id(gc.entity, name_to_entity_id)
                        if t_eid is not None:
                            sub_targets.append(_build_legal_target(t_eid, entities_by_id, card_db))
                sub_options.append(
                    LegalSubOption(
                        index=int(child.id),
                        entity_id=sub_eid,
                        card_id=sub_cid,
                        name=_entity_display_name(sub_ent, card_db),
                        text=card_description(sub_ent, card_db) if sub_ent is not None else "",
                        targets=sub_targets,
                    )
                )
            elif child.optype == "target":
                if not _is_power_legal(child.error):
                    continue
                t_eid = _coerce_ref_to_entity_id(child.entity, name_to_entity_id)
                if t_eid is not None:
                    direct_targets.append(_build_legal_target(t_eid, entities_by_id, card_db))

        if ent is None:
            legal_options.append(
                LegalOption(
                    option_index=opt_idx,
                    action_type="ACTIVATE",
                    entity_id=oeid,
                    card_id="",
                    name="Unknown",
                    zone="INVALID",
                    zone_pos=0,
                    cost=None,
                    sub_options=sub_options,
                    targets=direct_targets,
                    requires_target=bool(direct_targets),
                    can_choose_position=False,
                )
            )
            continue

        cid = getattr(ent, "card_id", None) or ""
        zone_val = get_tag(ent, GameTag.ZONE)
        zone_str = _zone_name(ent)
        zone_pos = get_tag(ent, GameTag.ZONE_POSITION)
        ct = get_tag(ent, GameTag.CARDTYPE)

        action_type = "ACTIVATE"
        opt_cost: int | None = None
        can_choose_pos = False

        if id(opt) in dual_action_override:
            action_type, opt_cost = dual_action_override[id(opt)]
            if action_type == "PLAY_CARD":
                can_choose_pos = bool(ct == CardType.MINION or is_location(ent))
        elif zone_val == Zone.HAND:
            action_type = "PLAY_CARD"
            opt_cost = get_tag(ent, GameTag.COST)
            can_choose_pos = bool(ct == CardType.MINION or is_location(ent))
        elif zone_val == Zone.PLAY:
            is_titan = bool(_get_optional_tag(ent, "TITAN") or _card_xml_tag(ent, card_db, 2772))
            is_starship = bool(_get_optional_tag(ent, "STARSHIP") or _card_xml_tag(ent, card_db, 3555))
            is_launchpad = bool(_get_optional_tag(ent, "LAUNCHPAD") or ent.tags.get(3563, 0))

            if ct == CardType.HERO_POWER:
                action_type = "HERO_POWER"
                opt_cost = get_tag(ent, GameTag.COST)
            elif is_location(ent):
                action_type = "USE_LOCATION"
                opt_cost = 0
            elif is_titan and sub_options:
                action_type = "TITAN_ABILITY"
                opt_cost = 0
            elif is_starship and is_launchpad:
                action_type = "LAUNCH_STARSHIP"
                explicit_cost: int | None = None
                for ce in exported_game.entities:
                    if (
                        get_tag(ce, GameTag.CONTROLLER) == my_player_id
                        and get_tag(ce, GameTag.ZONE) == Zone.SETASIDE
                        and (ce.tags.get(3628, 0) or getattr(ce, "card_id", None) == "GDB_905")
                    ):
                        explicit_cost = get_tag(ce, GameTag.COST)
                        break
                if explicit_cost is not None:
                    opt_cost = max(0, explicit_cost)
                else:
                    ent_discount = int(ent.tags.get(3640, 0) or 0)
                    opt_cost = max(0, 5 - (ent_discount + player_launch_discount))
            elif ct in (CardType.MINION, CardType.HERO) and not sub_options:
                action_type = "ATTACK"
                opt_cost = None
            else:
                action_type = "ACTIVATE"
                opt_cost = get_tag(ent, GameTag.COST) if GameTag.COST in ent.tags else 0

        if action_type in ("TRADE", "FORGE"):
            direct_targets = []
            sub_options = []
            requires_target = False
            can_choose_pos = False
        else:
            requires_target = bool(direct_targets) or (
                bool(sub_options) and all(bool(s.targets) for s in sub_options)
            )

        legal_options.append(
            LegalOption(
                option_index=opt_idx,
                action_type=action_type,
                entity_id=oeid,
                card_id=cid,
                name=_entity_display_name(ent, card_db),
                zone=zone_str,
                zone_pos=zone_pos,
                cost=opt_cost,
                sub_options=sub_options,
                targets=direct_targets,
                requires_target=requires_target,
                can_choose_position=can_choose_pos,
                total_sub_options=total_sub_options,
            )
        )

    is_my_turn = bool(my_pl is not None and get_tag(my_pl, GameTag.CURRENT_PLAYER))
    # `is_active` means these server options are live & unconsumed (authoritative for solver/grounding);
    # `ui_ready` (`sync.options_clickable`) separately gates physical mouse input until animations settle.
    snapshot_active = bool(
        not game_over
        and is_my_turn
        and not options_consumed
        and active_choice is None
    )
    if active_choice is not None or game_over or not is_my_turn or options_consumed:
        sync.options_clickable = False
    else:
        sync.options_clickable = bool(
            sync.gs_state_ops == sync.ptl_state_ops
            and len(sync.open_tasklists) == 0
        )

    return (
        OptionsSnapshot(
            options_id=int(latest_options_pkt.id),
            is_active=snapshot_active,
            can_end_turn=can_end_turn,
            end_turn_option_index=end_turn_option_index,
            options=legal_options,
            ui_ready=sync.options_clickable,
        ),
        active_choice,
        sync,
    )
