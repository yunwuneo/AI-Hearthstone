"""Closed-loop Grandmaster intra-turn decision, human-like autoplay, overlay sync, and safety orchestration."""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any

from .console import CYAN, GREEN, RED, YELLOW, cprint
from .formatter import (
    build_choice_prompt,
    build_mulligan_prompt,
    build_turn_prompt,
    format_active_choice,
    format_game_state,
    format_mulligan_state,
)
from .human_input import (
    HumanController,
    SafetyAbort,
    find_hearthstone_hwnd,
    init_dpi_awareness,
)
from .overlay import OverlayState, TacticalOverlay, build_overlay_state_from_match
from .solver import TacticalReport, analyze_tactics
from .strategy import (
    PlannedAction,
    TurnDecisionPlan,
    build_llm_verified_plan,
    does_action_require_reobserve,
    heuristic_choice,
    heuristic_mulligan,
    heuristic_turn_plan,
    validate_and_ground_actions,
)
from .vision import capture_client_bgra, encode_png_data_url, wait_for_visual_settle

if TYPE_CHECKING:
    from .deck import DeckInfo
    from .llm import AICoach
    from .playbook import DeckPlaybook
    from .protocol import SceneState


def _obj_field(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _enrich_actions_for_overlay(
    actions: list[PlannedAction],
    state: dict[str, Any],
) -> list[dict[str, Any]]:
    """Attach 1-based hand/board/target slot metadata onto PlannedActions so TacticalOverlay draws exact board arrows."""
    my_hand = state.get("my_hand") or []
    my_board = state.get("my_board") or []
    opp_board = state.get("opp_board") or []
    my_hero_eid = (state.get("my_hero") or {}).get("entity_id")
    opp_hero_eid = (state.get("opp_hero") or {}).get("entity_id")

    hand_pos_by_eid = {c.get("entity_id"): idx for idx, c in enumerate(my_hand, 1) if c.get("entity_id")}
    my_board_pos_by_eid = {m.get("entity_id"): idx for idx, m in enumerate(my_board, 1) if m.get("entity_id")}
    opp_board_pos_by_eid = {m.get("entity_id"): idx for idx, m in enumerate(opp_board, 1) if m.get("entity_id")}

    enriched: list[dict[str, Any]] = []
    for act in actions:
        d = act.to_dict()
        d["description"] = act.describe_zh()
        eid = act.entity_id
        tid = act.target_id

        if eid in hand_pos_by_eid:
            d["hand_slot"] = hand_pos_by_eid[eid]
        if eid in my_board_pos_by_eid:
            d["board_slot"] = my_board_pos_by_eid[eid]
            d["attacker_slot"] = my_board_pos_by_eid[eid]
        if eid is not None and eid == my_hero_eid:
            d["attacker_type"] = "my_hero"
            d["is_hero"] = True
        if act.position and act.position > 0:
            d["board_pos"] = act.position

        if tid:
            if tid == opp_hero_eid:
                d["target_type"] = "opp_hero"
            elif tid == my_hero_eid:
                d["target_type"] = "my_hero"
            elif tid in opp_board_pos_by_eid:
                d["target_type"] = "opp_minion"
                d["target_slot"] = opp_board_pos_by_eid[tid]
            elif tid in my_board_pos_by_eid:
                d["target_type"] = "my_minion"
                d["target_slot"] = my_board_pos_by_eid[tid]

        enriched.append(d)
    return enriched


class _OverlayPlanAdapter:
    """Duck-typed adapter passing enriched action slots + coach summary cleanly to `build_overlay_state_from_match`."""

    def __init__(self, plan: TurnDecisionPlan, state: dict[str, Any]) -> None:
        self.actions = _enrich_actions_for_overlay(plan.actions, state)
        self.coach_summary = plan.coach_summary
        self.opponent_read = plan.opponent_read
        self.match_plan_update = plan.match_plan_update
        self.source = plan.source


def _print_box(body: str, title: str, color: str = GREEN) -> None:
    bar = "─" * max(4, 46 - len(title))
    cprint(f"\n┌─── {title} {bar}┐", color, bold=True)
    for line in body.splitlines():
        cprint(f"│  {line}", color)
    cprint("└──────────────────────────────────────────────────┘\n", color, bold=True)


class AutoplayOrchestrator:
    """
    Unified Grandmaster decision & execution orchestrator supporting:
    - `coach` mode: Zero mouse control; rich lethal/danger/secret/hand coaching + visual overlay arrows.
    - `autoplay` mode: Human-like closed-loop gameplay with `PowerTaskList` animation sync,
      intra-turn Discover/Draw re-observation, rope budget fallback, and F12/mouse-clutch safety pause.
    """

    def __init__(
        self,
        *,
        mode: str = "coach",
        coach: AICoach | None = None,
        controller: HumanController | None = None,
        overlay: TacticalOverlay | None = None,
        heuristic_only: bool = False,
        simulate_input: bool = False,
        autoplay_speed: float = 1.0,
        think_delay_range: tuple[float, float] = (0.42, 1.10),
        intra_turn_reobserve: bool = True,
        max_actions_per_turn: int = 18,
        use_vision_settle: bool = True,
        auto_queue_next: bool = False,
        include_card_text: bool = True,
        rope_fast_seconds: float = 42.0,
        rope_emergency_seconds: float = 58.0,
    ) -> None:
        self.mode: str = mode if mode in ("coach", "autoplay", "semi_auto") else "coach"
        self.coach = None if heuristic_only else coach
        self.heuristic_only = heuristic_only
        self.simulate_input = simulate_input
        self.intra_turn_reobserve = intra_turn_reobserve
        self.max_actions_per_turn = max_actions_per_turn
        self.use_vision_settle = use_vision_settle
        self.auto_queue_next = auto_queue_next
        self.include_card_text = include_card_text
        self.rope_fast_seconds = rope_fast_seconds
        self.rope_emergency_seconds = rope_emergency_seconds

        self._lock = threading.RLock()
        self.paused: bool = False
        self.overlay = overlay
        self._resumed_signal: bool = False
        self.pending_actions: list[PlannedAction] = []
        self._pending_hand_sig: tuple[int, ...] = ()
        self._pending_secret_count: int = 0

        if controller is not None:
            self.controller = controller
        elif self.mode == "autoplay" or self.simulate_input:
            if not self.simulate_input:
                init_dpi_awareness()
            self.controller = HumanController(
                simulate=self.simulate_input,
                speed_scale=autoplay_speed,
                think_delay_range=think_delay_range,
            )
        else:
            self.controller = None

        if self.overlay is not None:
            self.overlay.set_callbacks(
                on_toggle_autoplay=self.toggle_autoplay_mode,
                on_toggle_pause=self.toggle_pause,
            )

        # Per-match / per-turn execution dedup guards
        self.current_turn_number: int = -1
        self.turn_started_at: float = 0.0
        self.actions_taken_this_turn: int = 0
        self.last_acted_options_id: int = -1
        self.last_acted_choice_id: int = -1
        self.mulligan_acted: bool = False
        self.last_plan: TurnDecisionPlan | None = None
        self.last_tactical: TacticalReport | None = None

    @property
    def can_execute_input(self) -> bool:
        with self._lock:
            return (
                self.mode == "autoplay"
                and not self.paused
                and self.controller is not None
            )

    def reset_match(self) -> None:
        with self._lock:
            self.current_turn_number = -1
            self.turn_started_at = 0.0
            self.actions_taken_this_turn = 0
            self.last_acted_options_id = -1
            self.last_acted_choice_id = -1
            self.mulligan_acted = False
            self.last_plan = None
            self.last_tactical = None
            self.pending_actions = []
            self._pending_hand_sig = ()
            self._pending_secret_count = 0

    def _begin_turn_if_needed(self, turn: int) -> None:
        if turn != self.current_turn_number:
            self.current_turn_number = turn
            self.turn_started_at = time.monotonic()
            self.actions_taken_this_turn = 0
            self.pending_actions = []

    def consume_resume_signal(self) -> bool:
        with self._lock:
            if self._resumed_signal:
                self._resumed_signal = False
                return True
            return False

    def toggle_autoplay_mode(self) -> None:
        with self._lock:
            if self.mode == "autoplay":
                self.mode = "coach"
                self.pending_actions = []
                cprint("[*] 已切换至【教练辅助模式】(COACH)，不再接管鼠标。", YELLOW, bold=True)
            else:
                self.mode = "autoplay"
                self.paused = False
                self._resumed_signal = True
                if self.controller is None:
                    if not self.simulate_input:
                        init_dpi_awareness()
                    self.controller = HumanController(simulate=self.simulate_input)
                cprint("[*] 已切换至【拟人自动代打模式】(AUTOPLAY)，按 F12 或晃动鼠标随时暂停。", GREEN, bold=True)
        self._push_overlay_mode_status()

    def toggle_pause(self) -> None:
        with self._lock:
            self.paused = not self.paused
            if not self.paused:
                self._resumed_signal = True
            else:
                self.pending_actions = []
            state_lbl = "已暂停 (PAUSED)" if self.paused else f"已恢复 ({self.mode.upper()})"
        cprint(f"[*] 运行状态切换: {state_lbl}", YELLOW, bold=True)
        self._push_overlay_mode_status()

    def _push_overlay_mode_status(self) -> None:
        if self.overlay is None:
            return
        cur = self.overlay.get_state()
        cur.mode = "PAUSED" if self.paused else ("AUTOPLAY" if self.mode == "autoplay" else "COACH")
        cur.status_text = "已暂停，等待恢复" if self.paused else (
            "拟人代打运行中 (F12暂停)" if self.mode == "autoplay" else "大师教练实时辅助中"
        )
        self.overlay.update_state(cur)

    def _sync_overlay(
        self,
        state: dict[str, Any],
        tactical: TacticalReport | None,
        plan: TurnDecisionPlan | None,
        *,
        deck_info: DeckInfo | None = None,
        playbook: DeckPlaybook | None = None,
        match_plan: str = "",
        status_text: str = "",
    ) -> None:
        if self.overlay is None:
            return
        effective_mode = "PAUSED" if self.paused else ("AUTOPLAY" if self.mode == "autoplay" else "COACH")
        plan_adapter = _OverlayPlanAdapter(plan, state) if plan is not None else None
        ov_state: OverlayState = build_overlay_state_from_match(
            state,
            tactical_report=tactical,
            decision_plan=plan_adapter,
            playbook=playbook,
            mode=effective_mode,
            status_text=status_text or ("拟人执行中..." if effective_mode == "AUTOPLAY" else "大师战术就绪"),
            deck_info=deck_info,
            match_plan=match_plan,
        )
        self.overlay.update_state(ov_state)

    def _wait_visual_ready_if_live(self) -> None:
        if not self.can_execute_input or self.simulate_input or not self.use_vision_settle:
            return
        hwnd = find_hearthstone_hwnd()
        if hwnd:
            wait_for_visual_settle(hwnd, timeout=2.4, threshold=3.5, consecutive=2)

    def _handle_safety_abort(self, exc: SafetyAbort) -> None:
        with self._lock:
            self.paused = True
            self.pending_actions = []
        cprint(
            f"\n[PAUSE] 安全保护触发（{exc}）：已自动暂停拟人代打，切回被动教练模式（点击悬浮窗或按恢复键继续）。\n",
            YELLOW,
            bold=True,
        )
        self._push_overlay_mode_status()

    # ------------------------------------------------------------------
    # Phase 1: Mulligan Planning & Execution
    # ------------------------------------------------------------------

    def plan_and_act_mulligan(
        self,
        state: dict[str, Any],
        *,
        deck_info: DeckInfo | None = None,
        playbook: DeckPlaybook | None = None,
        mulligan_system_prompt: str | None = None,
    ) -> tuple[TurnDecisionPlan, str]:
        """Decide Mulligan keeps + opening Match Plan, push to Overlay, and execute in autoplay mode."""
        cprint(f"\n{'=' * 60}", YELLOW, bold=True)
        cprint("  [MULLIGAN] 开局定调 & 起手换牌", YELLOW, bold=True)
        cprint(f"{'=' * 60}\n", YELLOW, bold=True)

        snapshot = format_mulligan_state(
            state,
            include_card_text=self.include_card_text,
            deck_info=deck_info,
            playbook=playbook,
        )
        cprint(snapshot, CYAN)

        plan = heuristic_mulligan(state, playbook=playbook)
        match_plan = plan.match_plan_update or ""

        if self.coach is not None and not self.heuristic_only:
            prompt = build_mulligan_prompt(
                state,
                playbook=playbook,
                deck_info=deck_info,
                include_card_text=self.include_card_text,
            )
            try:
                if self.mode == "autoplay":
                    cprint("\n[*] 正在规划本局核心思路与结构化换牌...", GREEN)
                    raw = self.coach.ask_structured_mulligan(prompt)
                    if raw.get("match_plan"):
                        match_plan = str(raw["match_plan"]).strip()
                    raw_keeps = raw.get("keep_entity_ids")
                    non_coin_cards = [
                        c for c in (state.get("my_hand") or [])
                        if not c.get("is_coin") and c.get("entity_id") is not None
                    ]
                    valid_non_coin = {int(c["entity_id"]) for c in non_coin_cards}
                    if isinstance(raw_keeps, list):
                        matched_eids = [
                            int(x) for x in raw_keeps
                            if isinstance(x, (int, float)) and int(x) in valid_non_coin
                        ]
                        # Guard against LLM returning 1-based slot numbers [1, 2] instead of entity_ids
                        if raw_keeps and not matched_eids:
                            slot_mapped = [
                                int(non_coin_cards[int(x) - 1]["entity_id"])
                                for x in raw_keeps
                                if isinstance(x, (int, float)) and 1 <= int(x) <= len(non_coin_cards)
                            ]
                            matched_eids = slot_mapped
                        if matched_eids or len(raw_keeps) == 0:
                            plan = TurnDecisionPlan(
                                match_plan_update=match_plan,
                                coach_summary=str(raw.get("coach_summary") or plan.coach_summary),
                                actions=[
                                    PlannedAction(
                                        kind="MULLIGAN",
                                        keep_entity_ids=matched_eids,
                                        reason="AI 大师结构化起手留牌",
                                    )
                                ],
                                source="llm_verified",
                            )
                        else:
                            plan.match_plan_update = match_plan
                    elif raw.get("coach_summary"):
                        plan.coach_summary = str(raw["coach_summary"])
                        plan.match_plan_update = match_plan
                else:
                    cprint("\n[*] 正在分析本局核心思路与起手换牌...", GREEN)
                    on_chunk = self.overlay.append_stream_chunk if self.overlay else None
                    if self.overlay:
                        self.overlay.clear_stream()
                    advice, extracted_plan = self.coach.ask_mulligan_and_plan(
                        prompt,
                        system_prompt=mulligan_system_prompt,
                        on_chunk=on_chunk,
                    )
                    match_plan = extracted_plan or match_plan
                    plan.coach_summary = advice
                    plan.match_plan_update = match_plan
                    plan.source = "llm_verified"
            except Exception as exc:
                cprint(f"[WARN] 大模型换牌分析异常，自动切回本地大师启发式换牌: {exc}", YELLOW)

        self.last_plan = plan
        _print_box(plan.coach_summary or plan.format_advice_zh(), title="AI Grandmaster (开局思路 & 换牌)")
        self._sync_overlay(
            state,
            None,
            plan,
            deck_info=deck_info,
            playbook=playbook,
            match_plan=match_plan,
            status_text="起手换牌决策就绪",
        )

        mull_choice = state.get("active_choice")
        mull_ui_ready = bool(_obj_field(mull_choice, "ui_ready", True)) if mull_choice is not None else True
        if self.can_execute_input and not self.mulligan_acted and mull_ui_ready and plan.actions:
            mull_act = plan.actions[0]
            keep_set = set(mull_act.keep_entity_ids or [])
            try:
                assert self.controller is not None
                self._wait_visual_ready_if_live()
                self.controller.human_think_pause(complexity=2, allow_hover=False)
                self.controller.execute_mulligan(state, keep_set)
                self.mulligan_acted = True
                cprint(f"[AUTOPLAY] 已完成拟人起手换牌（保留实体: {sorted(keep_set)}）", GREEN)
            except SafetyAbort as exc:
                self._handle_safety_abort(exc)

        return plan, match_plan

    # ------------------------------------------------------------------
    # Phase 2: Intra-Turn Modal Choice (Discover / Dredge / E.T.C. / Starship / Target)
    # ------------------------------------------------------------------

    def plan_and_act_choice(
        self,
        state: dict[str, Any],
        *,
        deck_info: DeckInfo | None = None,
        playbook: DeckPlaybook | None = None,
        match_plan: str = "",
    ) -> TurnDecisionPlan | None:
        """Handle an active Discover / Dredge / E.T.C. / Starship / Target modal."""
        active_choice = state.get("active_choice")
        if not active_choice:
            return None

        choice_id = int(_obj_field(active_choice, "choice_id", -1))
        choice_type = str(_obj_field(active_choice, "choice_type", "GENERAL")).upper()
        cards = _obj_field(active_choice, "cards", []) or []
        ui_ready = bool(_obj_field(active_choice, "ui_ready", True))

        if choice_id >= 0 and choice_id == self.last_acted_choice_id:
            return None
        if not cards:
            return None

        cprint(format_active_choice(state, include_card_text=self.include_card_text), CYAN)

        plan = heuristic_choice(state, playbook=playbook)
        turn = int(state.get("turn", 0) or 0)
        self._begin_turn_if_needed(turn)
        elapsed = time.monotonic() - self.turn_started_at if self.turn_started_at else 0.0

        if self.coach is not None and not self.heuristic_only and elapsed < self.rope_emergency_seconds:
            timeout = 6.0 if elapsed >= self.rope_fast_seconds else None
            try:
                prompt = build_choice_prompt(
                    state,
                    playbook=playbook,
                    deck_info=deck_info,
                    match_plan=match_plan,
                    include_card_text=self.include_card_text,
                )
                raw = self.coach.ask_structured_choice(prompt, timeout=timeout)
                chosen_idx = raw.get("choice_index")
                chosen_eid = raw.get("entity_id")
                resolved_idx: int | None = None
                if isinstance(chosen_idx, int) and 0 <= chosen_idx < len(cards):
                    resolved_idx = chosen_idx
                elif isinstance(chosen_eid, int):
                    for idx, c in enumerate(cards):
                        if _obj_field(c, "entity_id") == chosen_eid:
                            resolved_idx = idx
                            break
                if resolved_idx is not None:
                    picked = cards[resolved_idx]
                    plan = TurnDecisionPlan(
                        coach_summary=str(
                            raw.get("coach_summary")
                            or f"推荐选择 [{resolved_idx + 1}]「{_obj_field(picked, 'name', '')}」：{raw.get('reason', '')}"
                        ),
                        actions=[
                            PlannedAction(
                                kind="CHOOSE_ENTITY",
                                choice_index=resolved_idx,
                                entity_id=_obj_field(picked, "entity_id"),
                                card_name=str(_obj_field(picked, "name", "")),
                                reason=str(raw.get("reason", "")),
                                requires_reobserve=True,
                            )
                        ],
                        source="llm_verified",
                    )
            except Exception as exc:
                cprint(f"[WARN] 弹窗决策调用异常，自动切回启发式选牌: {exc}", YELLOW)

        self.last_plan = plan
        _print_box(plan.coach_summary or plan.format_advice_zh(), title=f"AI Grandmaster (弹窗选择: {choice_type})")
        self._sync_overlay(
            state,
            self.last_tactical,
            plan,
            deck_info=deck_info,
            playbook=playbook,
            match_plan=match_plan,
            status_text=f"弹窗选择: {choice_type}",
        )

        if self.can_execute_input and ui_ready and plan.actions:
            act = plan.actions[0]
            try:
                assert self.controller is not None
                self.controller.human_think_pause(complexity=1, allow_hover=False)
                acted = False
                if choice_type == "TARGET" and act.entity_id:
                    # Board-target choice (e.g. Chillin' Vol'jin 2nd target)
                    geo = self.controller.get_geometry()
                    target_hit = geo.resolve_entity_target(int(act.entity_id), state)
                    if target_hit is not None:
                        self.controller.click_target(target_hit)
                        acted = True
                else:
                    c_idx = int(act.choice_index if act.choice_index is not None else 0)
                    self.controller.execute_choice(c_idx, len(cards))
                    acted = True
                if acted:
                    self.last_acted_choice_id = choice_id
                    self.pending_actions = []
                    cprint(f"[AUTOPLAY] 已完成弹窗选择: {act.describe_zh()}", GREEN)
                else:
                    cprint(f"[WARN] TARGET 弹窗未能定位目标实体 #{act.entity_id}，等待重试。", YELLOW)
            except SafetyAbort as exc:
                self._handle_safety_abort(exc)

        return plan

    # ------------------------------------------------------------------
    # Phase 3: Main Turn & Intra-Turn Closed-Loop Execution
    # ------------------------------------------------------------------

    def plan_and_act_turn(
        self,
        state: dict[str, Any],
        *,
        deck_info: DeckInfo | None = None,
        playbook: DeckPlaybook | None = None,
        match_plan: str = "",
        is_reobserve: bool = False,
    ) -> tuple[TurnDecisionPlan, TacticalReport]:
        """Run deterministic tactical math, decide verified action plan, update HUD, and execute safely."""
        turn = int(state.get("turn", 0) or 0)
        self._begin_turn_if_needed(turn)

        legal_opts = state.get("legal_options")
        options_id = int(_obj_field(legal_opts, "options_id", -1))
        options_active = bool(_obj_field(legal_opts, "is_active", True)) if legal_opts else True
        options_ui_ready = bool(_obj_field(legal_opts, "ui_ready", True)) if legal_opts else True

        # In autoplay mode, never waste an LLM call while options are inactive/mid-animation or already acted upon!
        if self.can_execute_input and legal_opts is not None:
            if not options_active or not options_ui_ready or (options_id >= 0 and options_id == self.last_acted_options_id):
                tactical = self.last_tactical or analyze_tactics(state)
                fallback_plan = self.last_plan or TurnDecisionPlan(actions=[], source="heuristic")
                return fallback_plan, tactical

        tactical = analyze_tactics(state)
        self.last_tactical = tactical

        # Fast-path 0: Drain cached deterministic pending_actions without redundant LLM calls!
        cur_hand_sig = tuple(int(c.get("entity_id", 0) or 0) for c in (state.get("my_hand") or []))
        cur_secret_cnt = len((state.get("opp_hero") or {}).get("secrets") or [])
        if (
            self.can_execute_input
            and is_reobserve
            and self.pending_actions
            and cur_secret_cnt == self._pending_secret_count
            and set(cur_hand_sig).issubset(set(self._pending_hand_sig))
        ):
            regrounded = validate_and_ground_actions(
                [a.to_dict() for a in self.pending_actions],
                state,
                tactical=tactical,
            )
            if regrounded:
                queued_plan = TurnDecisionPlan(
                    opponent_read=self.last_plan.opponent_read if self.last_plan else "",
                    coach_summary=f"继续执行已规划步骤: {regrounded[0].describe_zh()}",
                    actions=regrounded,
                    source=self.last_plan.source if self.last_plan else "llm_verified",
                )
                self.last_plan = queued_plan
                self._sync_overlay(
                    state,
                    tactical,
                    queued_plan,
                    deck_info=deck_info,
                    playbook=playbook,
                    match_plan=match_plan,
                    status_text=f"Turn {turn} | 连贯执行队列",
                )
                self._dispatch_autoplay_step(queued_plan, state, options_id)
                return queued_plan, tactical
        self.pending_actions = []

        header = f"[RE-OBSERVE] Turn {turn} (动态重规划)" if is_reobserve else f"[YOUR TURN] Turn {turn}"
        cprint(f"\n{'=' * 60}", YELLOW, bold=True)
        cprint(f"  {header}", YELLOW, bold=True)
        cprint(f"{'=' * 60}\n", YELLOW, bold=True)

        if not is_reobserve:
            cprint(
                format_game_state(
                    state,
                    include_card_text=self.include_card_text,
                    deck_info=deck_info,
                    playbook=playbook,
                ),
                CYAN,
            )

        tactical_block = tactical.to_prompt_block()
        if tactical.has_lethal:
            _print_box(tactical_block, title="⚡ 确定性斩杀精算 (LETHAL FOUND!)", color=GREEN)
        elif tactical.danger_level in ("DEAD_ON_BOARD", "LETHAL_IF_TAUNT_SILENCED"):
            _print_box(tactical_block, title="⚠️ 场面叫杀预警 (DANGER)", color=RED)
        else:
            cprint(tactical_block, YELLOW)

        elapsed = time.monotonic() - self.turn_started_at if self.turn_started_at else 0.0
        _lethal_secret_ids = frozenset({
            "EX1_295", "CORE_EX1_295",
            "EX1_289", "CORE_EX1_289",
            "EX1_287", "CORE_EX1_287",
            "MAW_006", "EX1_594", "EX1_130",
            "EX1_610", "CORE_EX1_610",
            "EX1_611", "CORE_EX1_611",
            "LOOT_214",
        })
        secret_blocks_blind_lethal = any(
            any(
                isinstance(c, dict)
                and (
                    str(c.get("card_id") or "") in _lethal_secret_ids
                    or any(kw in str(c.get("name") or "") for kw in ("寒冰屏障", "寒冰护体", "蒸发", "崇高牺牲", "闪避"))
                )
                for c in (sec.get("candidates") or [])
            )
            for sec in (state.get("secret_analysis") or [])
        )

        plan: TurnDecisionPlan | None = None

        # Fast-path 1: Deterministic guaranteed lethal (when lethal-blocking Secrets are NOT suspected)
        if tactical.has_lethal and tactical.lethal_steps and not secret_blocks_blind_lethal:
            grounded_lethal = validate_and_ground_actions(tactical.lethal_steps, state, tactical=tactical)
            if grounded_lethal:
                plan = TurnDecisionPlan(
                    opponent_read=f"敌方有效生命 {tactical.opp_effective_hp}，已精算确认必杀线！",
                    coach_summary=(
                        f"发现确定性斩杀（总伤 {tactical.lethal_damage} ≥ 敌方 {tactical.opp_effective_hp}）！\n"
                        + "\n".join(f"{i}. {a.describe_zh()}" for i, a in enumerate(grounded_lethal, 1))
                    ),
                    actions=grounded_lethal,
                    source="lethal_solver",
                )

        # Fast-path 2: Rope emergency (<17s left) or heuristic-only mode or no LLM client
        if plan is None and (
            self.coach is None
            or self.heuristic_only
            or elapsed >= self.rope_emergency_seconds
        ):
            if elapsed >= self.rope_emergency_seconds and self.coach is not None:
                cprint("[WARN] 回合剩余时间紧张（读绳预警），切换本地毫秒级大师启发式急速执行！", RED, bold=True)
            plan = heuristic_turn_plan(state, tactical=tactical, playbook=playbook)

        # Standard Grandmaster LLM path with server-truth grounding & automatic fallback
        if plan is None and self.coach is not None:
            timeout = 6.0 if elapsed >= self.rope_fast_seconds else None
            prompt = build_turn_prompt(
                state,
                playbook=playbook,
                deck_info=deck_info,
                match_plan=match_plan,
                include_card_text=self.include_card_text,
                tactical_block=tactical_block,
                include_legal_options=True,
            )
            try:
                if self.mode == "autoplay":
                    cprint("\n[*] 正在进行大师级结构化战术推演...", GREEN)
                    llm_json = self.coach.ask_structured_turn(prompt, timeout=timeout)
                    plan = build_llm_verified_plan(llm_json, state, tactical=tactical, playbook=playbook)
                else:
                    cprint("\n[*] Asking AI Grandmaster coach...", GREEN)
                    if self.overlay:
                        self.overlay.clear_stream()
                    on_chunk = self.overlay.append_stream_chunk if self.overlay else None
                    # Also pre-compute heuristic actions for visual board arrows in coach mode
                    heur = heuristic_turn_plan(state, tactical=tactical, playbook=playbook)
                    advice = self.coach.ask_stream(prompt, on_chunk=on_chunk, timeout=timeout)
                    plan = TurnDecisionPlan(
                        coach_summary=advice,
                        opponent_read=heur.opponent_read,
                        actions=heur.actions,
                        source="llm_verified",
                    )
            except Exception as exc:
                cprint(f"[WARN] 大模型推演异常，自动降级为本地大师启发式策略: {exc}", YELLOW)
                plan = heuristic_turn_plan(state, tactical=tactical, playbook=playbook)

        assert plan is not None
        self.last_plan = plan
        _print_box(
            plan.coach_summary or plan.format_advice_zh(),
            title=f"AI Grandmaster ({plan.source})",
            color=GREEN,
        )
        self._sync_overlay(
            state,
            tactical,
            plan,
            deck_info=deck_info,
            playbook=playbook,
            match_plan=plan.match_plan_update or match_plan,
            status_text=f"Turn {turn} | {plan.source}",
        )

        # Execute in autoplay mode with strict options_id deduplication & pending queue caching
        if self.can_execute_input and options_active and plan.actions:
            self._dispatch_autoplay_step(plan, state, options_id)

        return plan, tactical

    def _dispatch_autoplay_step(
        self,
        plan: TurnDecisionPlan,
        state: dict[str, Any],
        options_id: int,
    ) -> None:
        if options_id >= 0 and options_id == self.last_acted_options_id:
            return
        if self.actions_taken_this_turn >= self.max_actions_per_turn:
            cprint("[WARN] 本回合已达安全动作上限，执行结束回合。", YELLOW)
            self.pending_actions = []
            if self._try_execute_single(PlannedAction(kind="END_TURN", reason="安全步数上限"), state, options_id):
                if options_id >= 0:
                    self.last_acted_options_id = options_id
            return

        action_to_run = plan.actions[0]
        if self._try_execute_single(action_to_run, state, options_id):
            self.actions_taken_this_turn += 1
            if options_id >= 0:
                self.last_acted_options_id = options_id

            # Cache remaining deterministic actions so we don't burn N sequential LLM calls!
            ent_lookup = {
                int(c.get("entity_id")): c
                for c in (*(state.get("my_hand") or []), *(state.get("my_board") or []))
                if c.get("entity_id")
            }
            card_ent = ent_lookup.get(int(action_to_run.entity_id or 0))
            needs_reobs = action_to_run.requires_reobserve or does_action_require_reobserve(
                action_to_run.kind, card_ent, state
            )
            if not needs_reobs and len(plan.actions) > 1:
                self.pending_actions = list(plan.actions[1:])
                self._pending_hand_sig = tuple(
                    int(c.get("entity_id", 0) or 0) for c in (state.get("my_hand") or [])
                )
                self._pending_secret_count = len((state.get("opp_hero") or {}).get("secrets") or [])
            else:
                self.pending_actions = []

    def _try_execute_single(
        self,
        action: PlannedAction,
        state: dict[str, Any],
        options_id: int,
    ) -> bool:
        if not self.can_execute_input or self.controller is None:
            return False
        try:
            self._wait_visual_ready_if_live()
            complexity = 2 if action.kind in ("PLAY_CARD", "TITAN_ABILITY", "LAUNCH_STARSHIP") else 1
            if action.kind != "END_TURN":
                self.controller.human_think_pause(
                    complexity=complexity,
                    allow_hover=True,
                    hand_size=len(state.get("my_hand") or []),
                )
            ok = self.controller.execute_planned_action(action, state)
            if ok:
                cprint(f"[AUTOPLAY opt={options_id}] 执行: {action.describe_zh()}", GREEN)
            else:
                cprint(f"[WARN] 未能定位动作目标，跳过: {action.describe_zh()}", YELLOW)
            return ok
        except SafetyAbort as exc:
            self._handle_safety_abort(exc)
            return False

    # ------------------------------------------------------------------
    # Phase 4: Post-Game Continue, Auto-Queue & Vision Fallback
    # ------------------------------------------------------------------

    def handle_post_game_flow(self, scene: SceneState | None = None) -> bool:
        """Click through victory/defeat banners and optionally queue the next match in TOURNAMENT scene."""
        if not self.can_execute_input or not self.auto_queue_next or self.controller is None:
            return False
        try:
            if scene is None or scene.mode == "GAMEPLAY":
                self.controller.human_think_pause(complexity=2, allow_hover=False)
                self.controller.click_post_game()
                return True
            if scene.mode == "TOURNAMENT" and not scene.transitioning:
                self.controller.human_think_pause(complexity=2, allow_hover=False)
                self.controller.click_ranked_play()
                cprint("[AUTOPLAY] 已在对战界面点击【开始】匹配下一局！", GREEN)
                return True
        except SafetyAbort as exc:
            self._handle_safety_abort(exc)
        return False

    def inspect_screen_with_vision(self, question: str = "识别当前炉石客户端画面状态与弹窗") -> dict[str, Any] | None:
        """Optional multimodal VLM board screenshot inspection when unexpected dialogs occur."""
        if self.coach is None or self.simulate_input:
            return None
        hwnd = find_hearthstone_hwnd()
        if not hwnd:
            return None
        captured = capture_client_bgra(hwnd)
        if captured is None:
            return None
        bgra, w, h = captured
        data_url = encode_png_data_url(bgra, w, h)
        try:
            return self.coach.ask_vision_board(data_url, question=question)
        except Exception:
            return None
