"""Real-log multi-match replay, server-legality audit, tactical benchmark & deck playbook pre-warming."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import re
import time
from typing import Any

from .console import CYAN, GREEN, RED, YELLOW, cprint
from .parser import CREATE_GAME_MARKER, extract_game_state, parse_log_bundle
from .solver import analyze_tactics
from .strategy import (
    PlannedAction,
    heuristic_choice,
    heuristic_mulligan,
    heuristic_turn_plan,
)

_SEND_OPTION_RE = re.compile(
    r"GameState\.SendOption\(\)\s*-\s*selectedOption=(\d+)\s+selectedSubOption=(-?\d+)\s+selectedTarget=(\d+)\s+selectedPosition=(-?\d+)"
)
_SEND_CHOICES_HDR_RE = re.compile(
    r"GameState\.SendChoices\(\)\s*-\s*id=(\d+)\s+ChoiceType=(\w+)"
)
_CHOSEN_EID_RE = re.compile(r"m_chosenEntities\[\d+\]=.*?\bid=(\d+)\b")


@dataclass
class MatchBenchmarkResult:
    source: str
    match_index: int
    my_class: str = "Unknown"
    opp_class: str = "Unknown"
    format_type: str = "Unknown"
    outcome: str = "unknown"
    total_turns: int = 0
    decision_points: int = 0
    mulligan_points: int = 0
    choice_points: int = 0
    turn_option_points: int = 0
    parse_errors: int = 0
    illegal_actions_emitted: int = 0
    illegal_examples: list[str] = field(default_factory=list)
    lethal_spots_found: int = 0
    secrets_eliminated_max: int = 0
    opp_hand_tracked_points: int = 0
    human_agreements: int = 0
    human_comparisons: int = 0
    solver_times_ms: list[float] = field(default_factory=list)

    @property
    def avg_solver_ms(self) -> float:
        return sum(self.solver_times_ms) / len(self.solver_times_ms) if self.solver_times_ms else 0.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["avg_solver_ms"] = round(self.avg_solver_ms, 3)
        return d


@dataclass
class SuiteBenchmarkReport:
    target: str
    matches: list[MatchBenchmarkResult] = field(default_factory=list)

    @property
    def total_matches(self) -> int:
        return len(self.matches)

    @property
    def wins(self) -> int:
        return sum(1 for m in self.matches if m.outcome == "won")

    @property
    def losses(self) -> int:
        return sum(1 for m in self.matches if m.outcome == "lost")

    @property
    def total_decision_points(self) -> int:
        return sum(m.decision_points for m in self.matches)

    @property
    def parse_errors(self) -> int:
        return sum(m.parse_errors for m in self.matches)

    @property
    def illegal_actions_emitted(self) -> int:
        return sum(m.illegal_actions_emitted for m in self.matches)

    @property
    def legality_rate(self) -> float:
        total = max(1, self.total_decision_points)
        return max(0.0, 100.0 * (1.0 - self.illegal_actions_emitted / total))

    @property
    def lethal_spots_found(self) -> int:
        return sum(m.lethal_spots_found for m in self.matches)

    @property
    def secrets_eliminated_total(self) -> int:
        return sum(m.secrets_eliminated_max for m in self.matches)

    @property
    def opp_hand_tracked_turns(self) -> int:
        return sum(m.opp_hand_tracked_points for m in self.matches)

    @property
    def human_action_agreement_rate(self) -> float:
        comps = sum(m.human_comparisons for m in self.matches)
        if comps == 0:
            return 0.0
        agrees = sum(m.human_agreements for m in self.matches)
        return 100.0 * agrees / comps

    @property
    def avg_solver_ms(self) -> float:
        all_t = [t for m in self.matches for t in m.solver_times_ms]
        return sum(all_t) / len(all_t) if all_t else 0.0

    @property
    def p95_solver_ms(self) -> float:
        all_t = sorted(t for m in self.matches for t in m.solver_times_ms)
        if not all_t:
            return 0.0
        idx = min(len(all_t) - 1, int(0.95 * len(all_t)))
        return all_t[idx]

    def to_dict(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "total_matches": self.total_matches,
            "wins": self.wins,
            "losses": self.losses,
            "total_decision_points": self.total_decision_points,
            "parse_errors": self.parse_errors,
            "illegal_actions_emitted": self.illegal_actions_emitted,
            "legality_rate": round(self.legality_rate, 2),
            "lethal_spots_found": self.lethal_spots_found,
            "secrets_eliminated_total": self.secrets_eliminated_total,
            "opp_hand_tracked_turns": self.opp_hand_tracked_turns,
            "human_action_agreement_rate": round(self.human_action_agreement_rate, 2),
            "avg_solver_ms": round(self.avg_solver_ms, 3),
            "p95_solver_ms": round(self.p95_solver_ms, 3),
            "matches": [m.to_dict() for m in self.matches],
        }

    def format_summary_zh(self) -> str:
        lines = [
            "=" * 64,
            "  AI-Hearthstone 真实对局回放基准审计报告",
            "=" * 64,
            f"目标路径: {self.target}",
            f"回放对局数: {self.total_matches} 场（战绩记录 {self.wins}W-{self.losses}L）",
            f"总决策点评估: {self.total_decision_points} 个",
            f"解析崩溃次数: {self.parse_errors}",
            f"动作服务端合法率: {self.legality_rate:.1f}%（非法动作: {self.illegal_actions_emitted}）",
            f"精算器平均耗时: {self.avg_solver_ms:.2f} ms | P95: {self.p95_solver_ms:.2f} ms",
            f"确认斩杀点识别: {self.lethal_spots_found} 处 | 累计奥秘候选排除: {self.secrets_eliminated_total} 次",
            f"对手手牌追踪覆盖点: {self.opp_hand_tracked_turns} | 人类首选动作一致率: {self.human_action_agreement_rate:.1f}%",
            "",
            "--- 分对局明细 ---",
        ]
        for m in self.matches:
            lines.append(
                f"  * [{m.source} #{m.match_index}] {m.my_class} vs {m.opp_class} ({m.format_type}) "
                f"| {m.outcome.upper()} T{m.total_turns} | 决策点:{m.decision_points} "
                f"| 非法:{m.illegal_actions_emitted} | 斩杀点:{m.lethal_spots_found} "
                f"| Solver:{m.avg_solver_ms:.2f}ms"
            )
            for ex in m.illegal_examples[:2]:
                lines.append(f"      [ILLEGAL] {ex}")
        lines.append("=" * 64)
        return "\n".join(lines)


def split_games_from_log(content: str) -> list[str]:
    """Split a multi-game Power.log into individual per-match log strings."""
    if not content:
        return []
    starts: list[int] = []
    pos = 0
    while True:
        idx = content.find(CREATE_GAME_MARKER, pos)
        if idx == -1:
            break
        line_start = content.rfind("\n", 0, idx)
        starts.append(line_start + 1 if line_start != -1 else 0)
        pos = idx + len(CREATE_GAME_MARKER)

    if not starts:
        return []

    slices: list[str] = []
    for i, st in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(content)
        slices.append(content[st:end])
    return slices


def _verify_action_against_options(action: PlannedAction, legal_options: Any) -> str | None:
    """Return None if `action` is 100% legal against `legal_options`, else return an error reason."""
    if legal_options is None:
        return None
    opts_dict = legal_options.to_dict() if hasattr(legal_options, "to_dict") else legal_options
    if not isinstance(opts_dict, dict):
        return None
    options_list = opts_dict.get("options") or []
    by_idx = {int(o["option_index"]): o for o in options_list if "option_index" in o}

    if action.kind == "END_TURN":
        if opts_dict.get("can_end_turn"):
            return None
        return "END_TURN emitted when can_end_turn is False"

    if action.option_index is None or action.option_index not in by_idx:
        return f"{action.kind}({action.card_name}) missing valid option_index={action.option_index}"

    opt = by_idx[action.option_index]
    sub_opts = opt.get("sub_options") or []
    if sub_opts:
        sub_by_idx = {int(s["index"]): s for s in sub_opts}
        if action.sub_option not in sub_by_idx:
            return f"{action.kind}({action.card_name}) invalid sub_option={action.sub_option}"
        legal_tids = {int(t["entity_id"]) for t in (sub_by_idx[action.sub_option].get("targets") or [])}
        if action.target_id and legal_tids and action.target_id not in legal_tids:
            return f"{action.kind}({action.card_name}) illegal sub-target={action.target_id}"
    else:
        legal_tids = {int(t["entity_id"]) for t in (opt.get("targets") or [])}
        if action.target_id and legal_tids and action.target_id not in legal_tids:
            return f"{action.kind}({action.card_name}) illegal target={action.target_id}"

    return None


def _sample_decision_cutpoints(lines: list[str], max_points: int) -> list[tuple[str, int, dict[str, Any]]]:
    """
    Find exact line indices right BEFORE human `SendOption()` and `SendChoices()` actions
    (where server `DebugPrintOptions` / `DebugPrintEntityChoices` is active!).
    """
    raw_points: list[tuple[str, int, dict[str, Any]]] = []
    for idx, line in enumerate(lines):
        m_opt = _SEND_OPTION_RE.search(line)
        if m_opt:
            raw_points.append(
                (
                    "option",
                    idx,
                    {
                        "selected_option": int(m_opt.group(1)),
                        "selected_sub": int(m_opt.group(2)),
                        "selected_target": int(m_opt.group(3)),
                    },
                )
            )
            continue
        m_ch = _SEND_CHOICES_HDR_RE.search(line)
        if m_ch:
            chosen_ids: list[int] = []
            for j in range(idx + 1, min(idx + 10, len(lines))):
                mc = _CHOSEN_EID_RE.search(lines[j])
                if mc:
                    chosen_ids.append(int(mc.group(1)))
                elif "GameState.SendChoices()" not in lines[j]:
                    break
            raw_points.append(
                (
                    "choice",
                    idx,
                    {
                        "choice_id": int(m_ch.group(1)),
                        "choice_type": m_ch.group(2),
                        "chosen_eids": chosen_ids,
                    },
                )
            )

    if len(raw_points) <= max_points:
        return raw_points
    # Evenly stride across the match while keeping Mulligan and late-game points
    step = len(raw_points) / float(max_points)
    return [raw_points[int(i * step)] for i in range(max_points)]


def benchmark_game_slice(
    game_log: str,
    db: dict[str, Any],
    source_label: str = "",
    match_index: int = 1,
    max_decision_points: int = 24,
) -> MatchBenchmarkResult | None:
    """Replay a single game slice across sampled human decision points and audit legality & speed."""
    lines = game_log.splitlines(keepends=True)
    if len(lines) < 20:
        return None

    res = MatchBenchmarkResult(source=source_label, match_index=match_index)

    # First parse the final snapshot for outcome/classes/turns
    full_tree, full_game = parse_log_bundle(game_log)
    if full_game is None:
        res.parse_errors += 1
        return res

    try:
        final_state = extract_game_state(full_game, None, db, raw_log=game_log, packet_tree=full_tree)
        res.my_class = str((final_state.get("my_hero") or {}).get("name", "Unknown"))
        res.opp_class = str((final_state.get("opp_hero") or {}).get("name", "Unknown"))
        res.format_type = str(final_state.get("format_type", "Unknown"))
        res.outcome = str(final_state.get("my_outcome", "unknown"))
        res.total_turns = int(final_state.get("turn", 0) or 0)
    except Exception:
        res.parse_errors += 1
        return res

    points = _sample_decision_cutpoints(lines, max_points=max_decision_points)

    # If a sample log has no SendOption lines (e.g. concise log), still benchmark the final state once
    if not points:
        t0 = time.perf_counter()
        tactical = analyze_tactics(final_state)
        res.solver_times_ms.append((time.perf_counter() - t0) * 1000.0)
        res.decision_points += 1
        if tactical.has_lethal:
            res.lethal_spots_found += 1
        if final_state.get("opp_hand"):
            res.opp_hand_tracked_points += 1
        return res

    for pt_kind, cut_idx, human_meta in points:
        prefix = "".join(lines[:cut_idx])
        try:
            pkt_tree, game = parse_log_bundle(prefix)
            if game is None:
                res.parse_errors += 1
                continue
            state = extract_game_state(game, None, db, raw_log=prefix, packet_tree=pkt_tree)
        except Exception:
            res.parse_errors += 1
            continue

        res.decision_points += 1
        if state.get("opp_hand"):
            res.opp_hand_tracked_points += 1

        sec_elim = sum(int(s.get("eliminated_count", 0) or 0) for s in (state.get("secret_analysis") or []))
        if sec_elim > res.secrets_eliminated_max:
            res.secrets_eliminated_max = sec_elim

        if pt_kind == "choice":
            ch_type = str(human_meta.get("choice_type", "")).upper()
            if ch_type == "MULLIGAN" or state.get("phase") == "mulligan":
                res.mulligan_points += 1
                plan = heuristic_mulligan(state)
                if plan.actions:
                    valid_hand_eids = {
                        c.get("entity_id")
                        for c in (state.get("my_hand") or [])
                        if c.get("entity_id") is not None
                    }
                    keeps = set(plan.actions[0].keep_entity_ids or [])
                    if valid_hand_eids and not keeps.issubset(valid_hand_eids):
                        res.illegal_actions_emitted += 1
                        res.illegal_examples.append(f"Mulligan kept non-hand entity: {keeps - valid_hand_eids}")
            else:
                res.choice_points += 1
                active_ch = state.get("active_choice")
                if active_ch is not None:
                    plan = heuristic_choice(state)
                    cards = active_ch.cards if hasattr(active_ch, "cards") else active_ch.get("cards", [])
                    if plan.actions:
                        c_idx = plan.actions[0].choice_index
                        if c_idx is None or not (0 <= c_idx < len(cards)):
                            res.illegal_actions_emitted += 1
                            res.illegal_examples.append(f"Choice index out of bounds: {c_idx}/{len(cards)}")
                        else:
                            res.human_comparisons += 1
                            picked_eid = plan.actions[0].entity_id
                            if picked_eid in (human_meta.get("chosen_eids") or []):
                                res.human_agreements += 1
            continue

        # Main turn option point
        res.turn_option_points += 1
        t0 = time.perf_counter()
        tactical = analyze_tactics(state)
        res.solver_times_ms.append((time.perf_counter() - t0) * 1000.0)

        if tactical.has_lethal:
            res.lethal_spots_found += 1

        legal_opts = state.get("legal_options")
        plan = heuristic_turn_plan(state, tactical=tactical)
        if plan.actions and legal_opts is not None:
            first_act = plan.actions[0]
            err = _verify_action_against_options(first_act, legal_opts)
            if err is not None:
                res.illegal_actions_emitted += 1
                res.illegal_examples.append(f"T{state.get('turn')}: {err}")
            else:
                res.human_comparisons += 1
                if first_act.option_index == human_meta.get("selected_option"):
                    res.human_agreements += 1

    return res


def benchmark_log_file(
    log_path: str | Path,
    db: dict[str, Any],
    *,
    max_decision_points: int = 24,
) -> list[MatchBenchmarkResult]:
    """Benchmark all matches inside a single Power.log / Power_old.log file."""
    p = Path(log_path)
    if not p.is_file():
        return []
    content = p.read_text(encoding="utf-8", errors="replace")
    games = split_games_from_log(content)
    label = f"{p.parent.name}/{p.name}" if p.parent.name else p.name
    results: list[MatchBenchmarkResult] = []
    for idx, game_slice in enumerate(games, 1):
        r = benchmark_game_slice(
            game_slice,
            db=db,
            source_label=label,
            match_index=idx,
            max_decision_points=max_decision_points,
        )
        if r is not None:
            results.append(r)
    return results


def benchmark_logs_dir(
    logs_dir: str | Path,
    db: dict[str, Any],
    *,
    max_sessions: int = 10,
    max_decision_points: int = 20,
) -> SuiteBenchmarkReport:
    """Discover and benchmark Power.log / Power_old.log across a file or Hearthstone Logs directory."""
    target = Path(logs_dir)
    report = SuiteBenchmarkReport(target=str(target))

    if target.is_file():
        report.matches.extend(
            benchmark_log_file(target, db=db, max_decision_points=max_decision_points)
        )
        return report

    if not target.is_dir():
        return report

    log_files: list[Path] = []
    for fname in ("Power.log", "Power_old.log"):
        direct = target / fname
        if direct.is_file():
            log_files.append(direct)

    subdirs = [d for d in target.iterdir() if d.is_dir()]
    subdirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)
    for sub in subdirs[:max_sessions]:
        for fname in ("Power.log", "Power_old.log"):
            cand = sub / fname
            if cand.is_file():
                log_files.append(cand)
                break

    for lf in log_files:
        report.matches.extend(
            benchmark_log_file(lf, db=db, max_decision_points=max_decision_points)
        )
    return report


def run_benchmark_cli(
    target_path: str,
    cfg: dict[str, Any],
    db: dict[str, Any],
    json_out: str | None = None,
) -> int:
    """CLI handler for `--benchmark`."""
    resolved = target_path or cfg.get("_logs_dir") or cfg.get("power_log_path") or ""
    if not resolved or not os.path.exists(resolved):
        cprint(f"[ERROR] 基准测试目标路径不存在: {resolved}", RED)
        return 1

    cprint(f"[*] 正在回放评估历史对局: {resolved} ...", CYAN, bold=True)
    t0 = time.perf_counter()
    report = benchmark_logs_dir(resolved, db=db)
    elapsed = time.perf_counter() - t0

    summary = report.format_summary_zh()
    ok = report.parse_errors == 0 and report.illegal_actions_emitted == 0
    cprint(summary, GREEN if ok else YELLOW)
    cprint(f"[*] 基准回放完成，总耗时 {elapsed:.2f}s。", CYAN)

    if json_out:
        out_p = Path(json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        cprint(f"[*] JSON 报告已写入: {out_p}", GREEN)

    return 0 if ok else 1
