"""Real-time Hearthstone Power.log, Decks.log & LoadingScreen.log watcher with Grandmaster coaching & autoplay."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any, Literal

from hearthstone.enums import GameTag, Step

from .autoplay import AutoplayOrchestrator
from .config import resolve_power_log
from .console import CYAN, GREEN, RED, YELLOW, cprint
from .deck import DeckInfo, load_active_deck_from_log, resolve_decks_log
from .formatter import (
    build_match_reflection_summary,
    build_mulligan_prompt,
    build_turn_prompt,
    format_game_state,
    format_mulligan_state,
)
from .llm import AICoach, extract_match_plan
from .overlay import TacticalOverlay
from .parser import (
    CREATE_GAME_MARKER,
    detect_my_player_id,
    extract_game_state,
    get_game_step,
    get_players,
    get_tag,
    is_action_step,
    is_game_over,
    is_mulligan_active,
    parse_log_bundle,
    parse_log_content,
    slice_latest_game,
)
from .playbook import DeckPlaybook, PlaybookStore
from .protocol import (
    extract_options_and_choices,
    parse_loading_screen_log,
    resolve_session_logs,
    split_complete_lines,
)
from .solver import analyze_tactics

TRIGGER_KEYWORDS: tuple[str, ...] = (
    "BEGIN_MULLIGAN",
    "MULLIGAN_STATE",
    "MAIN_ACTION",
    "tag=TURN",
    "CURRENT_PLAYER",
    "FINAL_GAMEOVER",
    "FINAL_WRAPUP",
    "value=COMPLETE",
    "tag=PLAYSTATE",
)

INTRA_TURN_KEYWORDS: tuple[str, ...] = (
    "DebugPrintOptions",
    "SendOption",
    "DebugPrintEntityChoices",
    "DebugPrintEntitiesChosen",
    "SendChoices",
    "WaitThenShowChoices",
    "EndCurrentTaskList",
    "PowerTaskList.DebugPrintPower()",
)

_PRE_MULLIGAN_STEPS = {
    Step.INVALID,
    Step.BEGIN_FIRST,
    Step.BEGIN_SHUFFLE,
    Step.BEGIN_DRAW,
}

_PRE_ACTION_STEPS = {
    Step.MAIN_BEGIN,
    Step.MAIN_READY,
    Step.MAIN_RESOURCE,
    Step.MAIN_DRAW,
    Step.MAIN_START,
    Step.MAIN_START_TRIGGERS,
    Step.MAIN_PRE_ACTION,
}

STALE_LOG_SECONDS = 120.0


@dataclass
class TriggerEvent:
    kind: Literal["mulligan", "turn", "gameover", "choice", "options"]
    game: Any
    my_pid: int
    turn: int
    packet_tree: Any = None
    choice_id: int | None = None
    options_id: int | None = None


class MatchStateTracker:
    """Tracks Power.log chunks for a match and emits Mulligan, Turn, Intra-Turn Choice/Options, and Gameover events."""

    def __init__(self, *, enable_intra_turn: bool = False) -> None:
        self.enable_intra_turn: bool = enable_intra_turn
        self.accumulated: str = ""
        self.mulligan_triggered: bool = False
        self.last_my_turn_triggered: int = -1
        self.gameover_triggered: bool = False
        self.last_choice_triggered: int = -1
        self.last_options_triggered: int = -1
        self._last_packet_tree: Any = None

    def reset(self, content: str = "") -> None:
        self.accumulated = slice_latest_game(content) if content else ""
        self.mulligan_triggered = False
        self.last_my_turn_triggered = -1
        self.gameover_triggered = False
        self.last_choice_triggered = -1
        self.last_options_triggered = -1
        self._last_packet_tree = None

    def seed_log(
        self,
        content: str,
        override_pid: int | None = None,
        is_fresh: bool = False,
        suppress_active: bool = False,
        debug: bool = False,
    ) -> list[TriggerEvent]:
        """
        Seed the tracker from a newly opened Power.log file.
        """
        self.reset(content)
        if not self.accumulated:
            return []

        if is_fresh:
            return self.evaluate(override_pid=override_pid, debug=debug)

        game = parse_log_content(self.accumulated)
        if game is None:
            return []

        step = get_game_step(game)
        turn = get_tag(game, GameTag.TURN)

        if is_game_over(game) or suppress_active:
            self.mulligan_triggered = True
            self.last_my_turn_triggered = turn
            self.gameover_triggered = True
            if debug:
                cprint(
                    f"[DEBUG] Attached to completed/stale log at Step={step}, Turn={turn}; waiting for new match.",
                    YELLOW,
                )
            return []

        if step in _PRE_MULLIGAN_STEPS:
            if debug:
                cprint(f"[DEBUG] Attached pre-mulligan (Step={step}); ready for Mulligan and Turn 1.", YELLOW)
            return []

        if step == Step.BEGIN_MULLIGAN:
            self.last_my_turn_triggered = -1
            players = get_players(game)
            my_pid = detect_my_player_id(game, override_pid=override_pid)
            my_pl = next((p for p in players if p.player_id == my_pid), None)
            if my_pl is not None and is_mulligan_active(game, my_pl):
                if debug:
                    cprint("[DEBUG] Attached during active Mulligan; triggering Mulligan analysis.", YELLOW)
                return self.evaluate(override_pid=override_pid, debug=debug)
            self.mulligan_triggered = True
            if debug:
                cprint("[DEBUG] Attached after local Mulligan submission; waiting for Turn 1 MAIN_ACTION.", YELLOW)
            return []

        # Past mulligan
        self.mulligan_triggered = True
        if step in _PRE_ACTION_STEPS:
            self.last_my_turn_triggered = -1
            if debug:
                cprint(f"[DEBUG] Attached before MAIN_ACTION (Step={step}, Turn={turn}); waiting for MAIN_ACTION.", YELLOW)
            return []

        self.last_my_turn_triggered = turn
        if debug:
            cprint(f"[DEBUG] Attached mid-game at Step={step}, Turn={turn}.", YELLOW)
        return []

    def feed(
        self,
        new_data: str,
        override_pid: int | None = None,
        debug: bool = False,
    ) -> tuple[bool, list[TriggerEvent]]:
        """
        Ingest newly appended Power.log text.
        Returns `(new_match_detected, triggered_events)`.
        """
        if not new_data:
            return False, []

        if CREATE_GAME_MARKER in new_data:
            self.reset(self.accumulated + new_data)
            return True, self.evaluate(override_pid=override_pid, debug=debug)

        self.accumulated += new_data
        should_check = any(kw in new_data for kw in TRIGGER_KEYWORDS) or (
            not self.mulligan_triggered and "SHOW_ENTITY" in new_data
        )
        if not should_check and self.enable_intra_turn:
            should_check = any(kw in new_data for kw in INTRA_TURN_KEYWORDS)
        if not should_check:
            return False, []

        return False, self.evaluate(override_pid=override_pid, debug=debug)

    def evaluate(
        self,
        override_pid: int | None = None,
        debug: bool = False,
    ) -> list[TriggerEvent]:
        """Parse accumulated log and emit any newly eligible Mulligan, Turn, Intra-Turn Choice/Options, or Gameover events."""
        packet_tree, game = parse_log_bundle(self.accumulated)
        self._last_packet_tree = packet_tree
        if game is None:
            return []

        players = get_players(game)
        if len(players) < 2:
            return []

        my_pid = detect_my_player_id(game, override_pid=override_pid)
        my_pl = next((p for p in players if p.player_id == my_pid), None)
        if my_pl is None:
            if debug:
                cprint(
                    f"[DEBUG] Player {my_pid} not found. Available: {[p.player_id for p in players]}",
                    YELLOW,
                )
            return []

        current_turn = get_tag(game, GameTag.TURN)

        if is_game_over(game):
            if not self.gameover_triggered and (
                self.mulligan_triggered or self.last_my_turn_triggered >= 0
            ):
                self.gameover_triggered = True
                return [
                    TriggerEvent(
                        kind="gameover",
                        game=game,
                        my_pid=my_pid,
                        turn=current_turn,
                        packet_tree=packet_tree,
                    )
                ]
            return []

        step = get_game_step(game)
        is_my_turn = bool(get_tag(my_pl, GameTag.CURRENT_PLAYER))
        mulligan_state = get_tag(my_pl, GameTag.MULLIGAN_STATE)

        if debug:
            try:
                step_label = Step(step).name if step else "INVALID"
            except ValueError:
                step_label = str(step)
            cprint(
                f"[DEBUG] Step={step_label}, Turn={current_turn}, My_PID={my_pid}, "
                f"Is_My_Turn={is_my_turn}, Mulligan={mulligan_state}, "
                f"Mulligan_Done={self.mulligan_triggered}, Last_Turn={self.last_my_turn_triggered}",
                YELLOW,
            )

        events: list[TriggerEvent] = []

        if not self.mulligan_triggered and is_mulligan_active(game, my_pl):
            self.mulligan_triggered = True
            events.append(
                TriggerEvent(
                    kind="mulligan",
                    game=game,
                    my_pid=my_pid,
                    turn=current_turn,
                    packet_tree=packet_tree,
                )
            )

        if (
            is_action_step(game)
            and is_my_turn
            and current_turn > 0
            and current_turn != self.last_my_turn_triggered
        ):
            self.last_my_turn_triggered = current_turn
            events.append(
                TriggerEvent(
                    kind="turn",
                    game=game,
                    my_pid=my_pid,
                    turn=current_turn,
                    packet_tree=packet_tree,
                )
            )

        if self.enable_intra_turn and packet_tree is not None and not events:
            opts_snap, active_choice, sync = extract_options_and_choices(
                self.accumulated,
                packet_tree,
                game,
                my_pid,
                db={},
            )
            if (
                active_choice is not None
                and active_choice.choice_type != "MULLIGAN"
                and active_choice.ui_ready
                and active_choice.choice_id != self.last_choice_triggered
            ):
                self.last_choice_triggered = active_choice.choice_id
                events.append(
                    TriggerEvent(
                        kind="choice",
                        game=game,
                        my_pid=my_pid,
                        turn=current_turn,
                        packet_tree=packet_tree,
                        choice_id=active_choice.choice_id,
                    )
                )
            elif (
                opts_snap is not None
                and opts_snap.is_active
                and sync.options_clickable
                and is_my_turn
                and is_action_step(game)
                and opts_snap.options_id > self.last_options_triggered
            ):
                self.last_options_triggered = opts_snap.options_id
                events.append(
                    TriggerEvent(
                        kind="options",
                        game=game,
                        my_pid=my_pid,
                        turn=current_turn,
                        packet_tree=packet_tree,
                        options_id=opts_snap.options_id,
                    )
                )

        return events


def _print_advice_box(advice: str, title: str = "AI Coach") -> None:
    bar = "─" * max(4, 44 - len(title))
    cprint(f"\n┌─── {title} {bar}┐", GREEN, bold=True)
    for line in advice.splitlines():
        cprint(f"│  {line}", GREEN)
    cprint("└────────────────────────────────────────────────┘\n", GREEN, bold=True)


def _is_log_stale(log_path: str) -> bool:
    try:
        return (time.time() - os.path.getmtime(log_path)) > STALE_LOG_SECONDS
    except OSError:
        return False


class MatchCoachSession:
    """
    Coordinates deck discovery, local Markdown playbook persistence, opening Match Plan,
    turn-by-turn coaching (or autonomous Grandmaster autoplay), and post-match reflection across matches.
    """

    def __init__(
        self,
        store: PlaybookStore,
        db: dict[str, Any],
        coach: AICoach | None = None,
        auto_reflect: bool = True,
        include_card_text: bool = False,
        mulligan_prompt: str | None = None,
        forced_deck: DeckInfo | None = None,
        forced_playbook: DeckPlaybook | None = None,
        orchestrator: AutoplayOrchestrator | None = None,
    ) -> None:
        self.store = store
        self.db = db
        self.coach = coach
        self.auto_reflect = auto_reflect
        self.include_card_text = include_card_text
        self.mulligan_prompt = mulligan_prompt
        self.orchestrator = orchestrator

        self.forced_deck = forced_deck
        self.forced_playbook = forced_playbook
        self.active_deck: DeckInfo | None = forced_deck
        self.active_playbook: DeckPlaybook | None = forced_playbook

        self.match_plan: str = ""
        self.turn_notes: list[str] = []
        self._prepared_deck_key: tuple[str | None, str] | None = None
        self._decks_log_mtime: float = -1.0
        self._decks_log_size: int = -1
        self._class_mismatch_warned: bool = False

        if self.forced_deck is not None and self.forced_playbook is None:
            self.forced_playbook = self.prepare_deck(self.forced_deck)
            self.active_playbook = self.forced_playbook

    def reset_match(self) -> None:
        """Reset per-match state when a new game starts and reload playbook from disk if edited."""
        self.match_plan = ""
        self.turn_notes = []
        self._class_mismatch_warned = False
        if self.orchestrator is not None:
            self.orchestrator.reset_match()
        if self.active_playbook is not None and self.active_playbook.file_path:
            if self.active_playbook.file_path.is_file():
                try:
                    self.active_playbook = self.store.load_file(self.active_playbook.file_path)
                    if self.forced_playbook is not None:
                        self.forced_playbook = self.active_playbook
                except Exception:
                    pass

    def prepare_deck(self, deck: DeckInfo, force_reanalyze: bool = False) -> DeckPlaybook:
        """Load or initialize the local Markdown playbook for `deck`."""
        pb = self.store.find(deck)
        cards_changed = False
        diff_summary = ""

        if pb is not None:
            cards_changed, diff_summary = self.store.sync_deck_changes(pb, deck, db=self.db)
        else:
            pb = self.store.create_skeleton(deck)

        needs_analysis = force_reanalyze or (not pb.is_analyzed) or cards_changed

        if needs_analysis and self.coach is not None:
            if cards_changed:
                cprint(
                    f"[*] 检测到套牌「{deck.name}」构筑变动（{diff_summary or '卡表更新'}），正在更新本地玩法理解...",
                    CYAN,
                )
            else:
                cprint(
                    f"[*] 首次识别套牌「{deck.name}」({deck.hero_class}, {deck.total_cards}张)，正在深度分析并生成本地档案...",
                    CYAN,
                )
            try:
                analysis = self.coach.analyze_deck(
                    deck,
                    existing=pb if (cards_changed and pb.is_analyzed) else None,
                    card_diff=diff_summary,
                )
                pb.apply_analysis(analysis)
                saved = self.store.save(pb)
                arch = f" — {pb.archetype}" if pb.archetype else ""
                cprint(f"[*] 本地套牌档案已沉淀: {saved}{arch}", GREEN)
            except Exception as exc:
                cprint(f"[WARN] 套牌自动分析失败（将先保存基础卡表）: {exc}", RED)
                self.store.save(pb)
        elif pb.file_path is None or cards_changed:
            saved = self.store.save(pb)
            cprint(f"[*] 已保存本地套牌基础档案: {saved}", CYAN)
        else:
            arch = f" ({pb.archetype})" if pb.archetype else ""
            cprint(
                f"[*] 已加载本地套牌档案: {pb.name}{arch} "
                f"[战绩 {pb.wins}W-{pb.losses}L | {pb.file_path}]",
                CYAN,
            )

        self._prepared_deck_key = (deck.deck_id, deck.deck_hash)
        return pb

    def sync_from_decks_log(self, decks_log_path: str) -> None:
        """Check Decks.log for a newly queued deck and pre-warm its local playbook."""
        if self.forced_deck is not None or self.forced_playbook is not None:
            return
        if not decks_log_path or not os.path.isfile(decks_log_path):
            return
        try:
            stat = os.stat(decks_log_path)
        except OSError:
            return
        if stat.st_mtime == self._decks_log_mtime and stat.st_size == self._decks_log_size:
            return

        self._decks_log_mtime = stat.st_mtime
        self._decks_log_size = stat.st_size

        deck = load_active_deck_from_log(decks_log_path, self.db)
        if deck is None:
            return

        deck_key = (deck.deck_id, deck.deck_hash)
        if deck_key == self._prepared_deck_key and self.active_playbook is not None:
            return

        self.active_deck = deck
        self.active_playbook = self.prepare_deck(deck)

    def resolve_match_deck(self, my_hero_class: str) -> tuple[DeckInfo | None, DeckPlaybook | None]:
        """Return (deck, playbook) for the current match, guarding against class mismatch."""
        if self.forced_deck is not None or self.forced_playbook is not None:
            return self.forced_deck, self.forced_playbook

        if self.active_deck is None:
            return None, None

        deck_cls = self.active_deck.hero_class
        if (
            deck_cls
            and my_hero_class
            and deck_cls != "Unknown"
            and my_hero_class != "Unknown"
            and deck_cls.lower() != my_hero_class.lower()
        ):
            if not self._class_mismatch_warned:
                self._class_mismatch_warned = True
                cprint(
                    f"[WARN] Decks.log 最近排队的套牌职业为 {deck_cls}，但当前对局英雄为 {my_hero_class}，"
                    "本次跳过自动关联套牌（可用 --deck 手动指定）。",
                    YELLOW,
                )
            return None, None

        if self.active_playbook is None:
            self.active_playbook = self.prepare_deck(self.active_deck)
        return self.active_deck, self.active_playbook

    def handle_mulligan(self, state: dict[str, Any]) -> str | None:
        deck, playbook = self.resolve_match_deck(state["my_hero"]["name"])

        if self.orchestrator is not None:
            plan, new_plan_text = self.orchestrator.plan_and_act_mulligan(
                state,
                deck_info=deck,
                playbook=playbook,
                mulligan_system_prompt=self.mulligan_prompt,
            )
            if new_plan_text:
                self.match_plan = new_plan_text
            return plan.coach_summary

        cprint(f"\n{'=' * 60}", YELLOW, bold=True)
        cprint("  [MULLIGAN] 开局定调 & 选牌阶段", YELLOW, bold=True)
        cprint(f"{'=' * 60}\n", YELLOW, bold=True)

        display_snapshot = format_mulligan_state(
            state,
            include_card_text=self.include_card_text,
            deck_info=deck,
            playbook=playbook,
        )
        cprint(display_snapshot, CYAN)

        if self.coach is None:
            return None

        cprint("\n[*] 正在分析本局核心思路与起手换牌...", GREEN)
        prompt = build_mulligan_prompt(
            state,
            playbook=playbook,
            deck_info=deck,
            include_card_text=self.include_card_text,
        )
        advice, match_plan = self.coach.ask_mulligan_and_plan(
            prompt,
            system_prompt=self.mulligan_prompt,
        )
        self.match_plan = match_plan
        _print_advice_box(advice, title="AI Coach (开局思路 & 换牌)")
        return advice

    def handle_choice(self, state: dict[str, Any]) -> str | None:
        """Handle an intra-turn Discover / Dredge / E.T.C. / Starship / Target modal choice."""
        deck, playbook = self.resolve_match_deck(state["my_hero"]["name"])
        if self.orchestrator is not None:
            plan = self.orchestrator.plan_and_act_choice(
                state,
                deck_info=deck,
                playbook=playbook,
                match_plan=self.match_plan,
            )
            return plan.coach_summary if plan else None
        return None

    def handle_turn(self, state: dict[str, Any], *, is_reobserve: bool = False) -> str | None:
        deck, playbook = self.resolve_match_deck(state["my_hero"]["name"])

        if not is_reobserve:
            self._record_turn_note(state)

        if self.orchestrator is not None:
            plan, _ = self.orchestrator.plan_and_act_turn(
                state,
                deck_info=deck,
                playbook=playbook,
                match_plan=self.match_plan,
                is_reobserve=is_reobserve,
            )
            if plan.match_plan_update:
                self.match_plan = plan.match_plan_update
            return plan.coach_summary

        turn = state["turn"]
        cprint(f"\n{'=' * 60}", YELLOW, bold=True)
        cprint(f"  [YOUR TURN] Turn {turn}", YELLOW, bold=True)
        cprint(f"{'=' * 60}\n", YELLOW, bold=True)

        display_snapshot = format_game_state(
            state,
            include_card_text=self.include_card_text,
            deck_info=deck,
            playbook=playbook,
        )
        cprint(display_snapshot, CYAN)

        tactical = analyze_tactics(state)
        tactical_block = tactical.to_prompt_block()
        if tactical.has_lethal:
            _print_advice_box(tactical_block, title="⚡ 确定性斩杀精算")
        else:
            cprint(tactical_block, YELLOW)

        if self.match_plan:
            cprint(f"[本局思路] {self.match_plan.replace(chr(10), ' ')}", YELLOW)

        if self.coach is None:
            return None

        cprint("\n[*] Asking AI coach...", GREEN)
        prompt = build_turn_prompt(
            state,
            playbook=playbook,
            deck_info=deck,
            match_plan=self.match_plan,
            include_card_text=self.include_card_text,
            tactical_block=tactical_block,
        )
        midgame_init = not self.match_plan and (playbook is not None or deck is not None)
        if midgame_init:
            prompt = (
                "（注：本局未经历开局换牌阶段，请先用1-2句在【本局核心思路】下明确本局整体打法，"
                "再给出本回合操作步骤。）\n\n" + prompt
            )

        advice = self.coach.ask(prompt)
        if midgame_init and "【本局核心思路】" in advice:
            self.match_plan = extract_match_plan(advice)

        _print_advice_box(advice)
        return advice

    def handle_gameover(self, state: dict[str, Any]) -> dict[str, Any] | None:
        deck, playbook = self.resolve_match_deck(state["my_hero"]["name"])
        outcome = state.get("my_outcome", "unknown")
        outcome_label = {"won": "胜利 (WON)", "lost": "失败 (LOST)", "tied": "平局 (TIED)"}.get(
            outcome, "结束"
        )

        cprint(f"\n{'=' * 60}", YELLOW, bold=True)
        cprint(f"  [GAME OVER] 本局{outcome_label} — Turn {state['turn']}", YELLOW, bold=True)
        cprint(f"{'=' * 60}\n", YELLOW, bold=True)

        if playbook is None:
            if self.orchestrator is not None:
                self.orchestrator.handle_post_game_flow()
            return None

        if playbook.file_path and playbook.file_path.is_file():
            try:
                playbook = self.store.load_file(playbook.file_path)
                self.active_playbook = playbook
                if self.forced_playbook is not None:
                    self.forced_playbook = playbook
            except Exception:
                pass

        playbook.record_result(outcome)

        if self.coach is None or not self.auto_reflect:
            saved = self.store.save(playbook)
            cprint(
                f"[*] 已更新套牌战绩 ({playbook.wins}W-{playbook.losses}L): {saved}\n",
                CYAN,
            )
            if self.orchestrator is not None:
                self.orchestrator.handle_post_game_flow()
            return None

        opp_class = state["opp_hero"]["name"]
        match_summary = build_match_reflection_summary(
            state,
            match_plan=self.match_plan,
            turn_notes=self.turn_notes,
            include_card_text=self.include_card_text,
        )
        cprint("[*] 正在进行战后复盘并沉淀套牌经验...", GREEN)
        reflection = self.coach.reflect_match(
            playbook=playbook,
            opp_class=opp_class,
            match_summary=match_summary,
        )
        playbook.apply_reflection(opp_class=opp_class, outcome=outcome, data=reflection)
        saved = self.store.save(playbook)

        lines: list[str] = []
        if reflection.get("summary"):
            lines.append(f"复盘: {reflection['summary']}")
        if reflection.get("lesson"):
            lines.append(f"沉淀经验: {reflection['lesson']}")
        lines.append(f"当前战绩: {playbook.wins}胜 {playbook.losses}负（共{playbook.games_played}局）")
        lines.append(f"档案已更新: {saved}")
        _print_advice_box("\n".join(lines), title="AI Coach (战后复盘与沉淀)")

        if self.orchestrator is not None:
            self.orchestrator.handle_post_game_flow()
        return reflection

    def _record_turn_note(self, state: dict[str, Any]) -> None:
        my_h = state["my_hero"]
        opp_h = state["opp_hero"]
        note = (
            f"Turn {state['turn']}: 我方 {my_h['hp']}+{my_h.get('armor', 0)}HP "
            f"{my_h['mana']}费 手牌{my_h['hand_count']} 场面{len(state['my_board'])} | "
            f"敌方 {opp_h['hp']}+{opp_h.get('armor', 0)}HP 场面{len(state['opp_board'])}"
        )
        self.turn_notes.append(note)
        if len(self.turn_notes) > 20:
            self.turn_notes = self.turn_notes[-20:]


def tail_and_watch(
    cfg: dict[str, Any],
    db: dict[str, Any],
    dry_run: bool = False,
    forced_deck: DeckInfo | None = None,
    forced_playbook: DeckPlaybook | None = None,
    *,
    mode: str | None = None,
    heuristic_only: bool = False,
    simulate_input: bool = False,
    overlay_enabled: bool | None = None,
    auto_queue_next: bool | None = None,
) -> None:
    """
    Watch Hearthstone's Power.log, Decks.log, and LoadingScreen.log in real time.
    Supports Coach mode, Human-Like Autoplay mode, Intra-Turn Discover/Draw re-observation,
    and the transparent topmost Desktop Tactical Overlay HUD.
    """
    active_mode = mode or str(cfg.get("mode", "coach"))
    poll = float(cfg.get("poll_interval_seconds", 0.35 if active_mode == "autoplay" else 0.6))
    logs_dir = cfg.get("_logs_dir", "")
    debug = bool(cfg.get("debug", False))
    include_text = bool(cfg.get("include_card_text", True))
    override_pid = cfg.get("my_player_id")
    mulligan_prompt = cfg.get("mulligan_system_prompt")
    auto_reflect = bool(cfg.get("auto_reflect", True))
    use_overlay = bool(cfg.get("overlay_enabled", False) if overlay_enabled is None else overlay_enabled)
    use_auto_queue = bool(cfg.get("auto_queue_next", False) if auto_queue_next is None else auto_queue_next)
    intra_turn = bool(cfg.get("intra_turn_reobserve", True)) or active_mode == "autoplay"

    store = PlaybookStore(cfg["decks_dir"])

    coach: AICoach | None = None
    if not dry_run and not heuristic_only:
        coach = AICoach(cfg)

    overlay: TacticalOverlay | None = None
    if use_overlay:
        overlay = TacticalOverlay(poll_pause_hotkey=True)
        overlay.start()
        cprint("[*] 桌面战术悬浮窗 HUD 已启动（F9 显隐切换 / F12 暂停代打 / 顶栏悬停可交互）。", GREEN)

    delay_cfg = cfg.get("think_delay_range", [0.42, 1.10])
    delay_pair = (float(delay_cfg[0]), float(delay_cfg[1])) if isinstance(delay_cfg, (list, tuple)) and len(delay_cfg) >= 2 else (0.42, 1.10)

    orchestrator = AutoplayOrchestrator(
        mode=active_mode,
        coach=coach,
        overlay=overlay,
        heuristic_only=heuristic_only or dry_run,
        simulate_input=simulate_input,
        autoplay_speed=float(cfg.get("autoplay_speed", 1.0)),
        think_delay_range=delay_pair,
        intra_turn_reobserve=intra_turn,
        max_actions_per_turn=int(cfg.get("max_actions_per_turn", 18)),
        use_vision_settle=bool(cfg.get("use_vision_settle", True)),
        auto_queue_next=use_auto_queue,
        include_card_text=include_text,
    )

    session = MatchCoachSession(
        store=store,
        db=db,
        coach=coach,
        auto_reflect=auto_reflect,
        include_card_text=include_text,
        mulligan_prompt=mulligan_prompt,
        forced_deck=forced_deck,
        forced_playbook=forced_playbook,
        orchestrator=orchestrator,
    )

    def get_log_path() -> str:
        return resolve_power_log(logs_dir)

    waited_for_log = False
    log_path = get_log_path()
    if not log_path:
        waited_for_log = True
        cprint(f"[*] Power.log not found yet under: {logs_dir or '(POWER_LOG_PATH not set)'}", YELLOW)
        cprint("    Waiting for Hearthstone to create a new session...\n", YELLOW)
        while not log_path:
            time.sleep(poll)
            log_path = get_log_path()
        cprint(f"[*] Found Power.log: {log_path}\n", GREEN)

    cprint(f"[*] Watching: {log_path}", CYAN, bold=True)
    if dry_run:
        brain_label = "DRY RUN (Local Solver + Heuristic)"
    elif heuristic_only:
        brain_label = "LOCAL GRANDMASTER HEURISTIC (0ms API-free)"
    else:
        brain_label = f"Model: {cfg['openai_model']}"
    mode_banner = f"Mode: {active_mode.upper()}" + (" [SIMULATE]" if simulate_input else "")
    reflect_label = "ON" if (auto_reflect and coach is not None) else "OFF"
    cprint(f"    {mode_banner}  |  {brain_label}  |  Poll: {poll}s  |  Auto-reflect: {reflect_label}", CYAN)
    cprint(f"    Local deck playbooks: {store.decks_dir}", CYAN)
    if active_mode == "autoplay":
        cprint("    [安全护盾已开启] 按 F12 / Pause 或晃动鼠标即可立即暂停拟人代打！\n", GREEN, bold=True)
    else:
        cprint("    Waiting for Mulligan / your turn / Discover modals... (Press Ctrl+C to stop)\n", CYAN)

    current_log_path = log_path
    fh = open(current_log_path, "r", encoding="utf-8", errors="replace")
    tracker = MatchStateTracker(enable_intra_turn=intra_turn)
    partial_line_buf = ""
    pending_data = ""
    last_queue_click_ts = 0.0
    last_action_ts = 0.0
    stuck_retries = 0
    stuck_options_id = -1

    def sync_decks_log() -> None:
        decks_log = resolve_decks_log(current_log_path, logs_dir)
        if decks_log:
            session.sync_from_decks_log(decks_log)

    def check_auto_queue_scene() -> None:
        nonlocal last_queue_click_ts
        if not use_auto_queue or not orchestrator.can_execute_input:
            return
        if (time.monotonic() - last_queue_click_ts) < 6.0:
            return
        session_logs = resolve_session_logs(current_log_path, allow_old=False)
        ls_path = session_logs.get("loading_screen_log", "")
        if not ls_path or not os.path.isfile(ls_path):
            return
        try:
            with open(ls_path, "r", encoding="utf-8", errors="replace") as lsf:
                scene = parse_loading_screen_log(lsf.read())
            if scene.mode == "TOURNAMENT" and not scene.transitioning:
                if orchestrator.handle_post_game_flow(scene):
                    last_queue_click_ts = time.monotonic()
        except OSError:
            pass

    def dispatch_events(events: list[TriggerEvent]) -> None:
        nonlocal pending_data, partial_line_buf
        for event in events:
            game = event.game
            my_pid = event.my_pid
            pkt_tree = event.packet_tree

            if event.kind in ("mulligan", "turn", "choice", "options"):
                sync_decks_log()

            # Brief settle read to pick up trailing tags written right after step transition
            time.sleep(min(0.22, poll))
            raw_settled = fh.read()
            if raw_settled:
                complete_settled, partial_line_buf = split_complete_lines(partial_line_buf + raw_settled)
                if complete_settled:
                    if CREATE_GAME_MARKER in complete_settled or (
                        event.kind == "mulligan" and "MAIN_ACTION" in complete_settled
                    ):
                        pending_data += complete_settled
                    else:
                        tracker.accumulated += complete_settled
                        settled_tree, settled_game = parse_log_bundle(tracker.accumulated)
                        if settled_game is not None:
                            same_mulligan = (
                                event.kind == "mulligan"
                                and get_game_step(settled_game) == Step.BEGIN_MULLIGAN
                            )
                            same_turn = (
                                event.kind in ("turn", "choice", "options")
                                and get_tag(settled_game, GameTag.TURN) == event.turn
                            )
                            same_gameover = event.kind == "gameover" and is_game_over(settled_game)
                            if same_mulligan or same_turn or same_gameover:
                                game = settled_game
                                pkt_tree = settled_tree
                                my_pid = detect_my_player_id(game, override_pid=override_pid)

            try:
                state = extract_game_state(
                    game,
                    my_pid,
                    db,
                    raw_log=tracker.accumulated,
                    packet_tree=pkt_tree,
                )
                if event.kind == "mulligan":
                    session.handle_mulligan(state)
                elif event.kind == "choice":
                    session.handle_choice(state)
                elif event.kind == "turn":
                    session.handle_turn(state, is_reobserve=False)
                    # Keep tracker options dedup in sync when turn already handled active options
                    lo = state.get("legal_options")
                    lo_id = getattr(lo, "options_id", None) if lo is not None else None
                    lo_act = getattr(lo, "is_active", False) if lo is not None else False
                    if lo_act and isinstance(lo_id, int) and lo_id > tracker.last_options_triggered:
                        tracker.last_options_triggered = lo_id
                elif event.kind == "options":
                    if orchestrator.can_execute_input:
                        session.handle_turn(state, is_reobserve=True)
                elif event.kind == "gameover":
                    session.handle_gameover(state)
            except Exception as exc:
                cprint(f"[WARN] Error during analysis: {exc}", RED)

    try:
        sync_decks_log()

        raw_initial = fh.read()
        initial_content, partial_line_buf = split_complete_lines(raw_initial)
        initial_events = tracker.seed_log(
            initial_content,
            override_pid=override_pid,
            is_fresh=waited_for_log,
            suppress_active=(not waited_for_log and _is_log_stale(current_log_path)),
            debug=debug,
        )
        dispatch_events(initial_events)

        while True:
            latest = get_log_path()
            if latest and latest != current_log_path:
                cprint(f"\n[*] New session detected: {latest}", YELLOW, bold=True)
                current_log_path = latest
                fh.close()
                fh = open(latest, "r", encoding="utf-8", errors="replace")
                pending_data = ""
                partial_line_buf = ""
                session.reset_match()
                cprint("    Switched to new Power.log. Waiting for Mulligan / your turn...\n", CYAN)
                sync_decks_log()
                raw_new = fh.read()
                fresh_content, partial_line_buf = split_complete_lines(raw_new)
                session_events = tracker.seed_log(
                    fresh_content,
                    override_pid=override_pid,
                    is_fresh=True,
                    debug=debug,
                )
                dispatch_events(session_events)

            sync_decks_log()
            check_auto_queue_scene()

            # Resume-from-Pause & Stuck-Options Watchdog (prevents turn deadlock if a click missed or user resumed)
            if orchestrator.consume_resume_signal() and tracker.accumulated:
                tracker.last_options_triggered = -1
                tracker.last_choice_triggered = -1
                orchestrator.last_acted_options_id = -1
                orchestrator.last_acted_choice_id = -1
                stuck_retries = 0
                resumed_events = tracker.evaluate(override_pid=override_pid, debug=debug)
                dispatch_events(resumed_events)
            elif (
                orchestrator.can_execute_input
                and orchestrator.last_acted_options_id >= 0
                and last_action_ts > 0.0
                and (time.monotonic() - last_action_ts) > 5.0
                and stuck_retries < 2
            ):
                if stuck_options_id == orchestrator.last_acted_options_id:
                    stuck_retries += 1
                    cprint(
                        f"[WARN] 动作 opt={stuck_options_id} 超过 5 秒未响应，尝试右键取消并重检 ({stuck_retries}/2)...",
                        YELLOW,
                    )
                    if orchestrator.controller is not None:
                        try:
                            orchestrator.controller.cancel_selection()
                        except Exception:
                            pass
                    tracker.last_options_triggered = -1
                    orchestrator.last_acted_options_id = -1
                    retry_events = tracker.evaluate(override_pid=override_pid, debug=debug)
                    dispatch_events(retry_events)
                    last_action_ts = time.monotonic()

            raw_chunk = fh.read()
            complete_chunk, partial_line_buf = split_complete_lines(partial_line_buf + raw_chunk)
            chunk = pending_data + complete_chunk
            pending_data = ""
            if chunk:
                new_match, events = tracker.feed(chunk, override_pid=override_pid, debug=debug)
                if new_match:
                    cprint("\n[*] New match detected (CREATE_GAME).", YELLOW, bold=True)
                    session.reset_match()
                    sync_decks_log()
                    stuck_retries = 0
                    stuck_options_id = -1
                dispatch_events(events)
                if orchestrator.last_acted_options_id != stuck_options_id:
                    stuck_options_id = orchestrator.last_acted_options_id
                    stuck_retries = 0
                    last_action_ts = time.monotonic()

            time.sleep(poll)
    except KeyboardInterrupt:
        cprint("\n[*] Stopped watching Power.log. Goodbye!", CYAN)
    finally:
        if overlay is not None:
            overlay.stop()
        if not fh.closed:
            fh.close()
