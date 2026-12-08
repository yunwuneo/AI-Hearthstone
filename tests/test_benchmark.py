"""Tests for multi-match log splitting, server action legality auditing, and real-log benchmarking."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ai_hearthstone.benchmark import (
    SuiteBenchmarkReport,
    _verify_action_against_options,
    benchmark_log_file,
    benchmark_logs_dir,
    run_benchmark_cli,
    split_games_from_log,
)
from ai_hearthstone.card_db import init_card_db
from ai_hearthstone.strategy import PlannedAction

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_LOG = PROJECT_ROOT / "samples" / "sample_power.log"
LOCAL_HS_LOGS = Path("C:/Program Files (x86)/Hearthstone/Logs")


def test_split_games_from_log_handles_empty_single_and_multi_match() -> None:
    assert split_games_from_log("") == []
    assert split_games_from_log("D 12:00:00.000 random non-game line\n") == []

    multi = (
        "D 12:00:00.000 GameState.DebugPrintPower() - CREATE_GAME\n"
        "D 12:00:00.001 PowerTaskList.DebugPrintPower() - CREATE_GAME\n"
        "D 12:00:01.000 match 1 line\n"
        "D 12:15:00.000 GameState.DebugPrintPower() - CREATE_GAME\n"
        "D 12:15:00.001 PowerTaskList.DebugPrintPower() - CREATE_GAME\n"
        "D 12:15:01.000 match 2 line\n"
    )
    slices = split_games_from_log(multi)
    assert len(slices) == 2
    assert "match 1 line" in slices[0] and "match 2 line" not in slices[0]
    assert slices[1].startswith("D 12:15:00.000 GameState.DebugPrintPower() - CREATE_GAME")
    assert "match 2 line" in slices[1]


def test_verify_action_against_options_checks_end_turn_suboptions_and_targets() -> None:
    legal_opts = {
        "options_id": 5,
        "is_active": True,
        "can_end_turn": True,
        "end_turn_option_index": 0,
        "options": [
            {"option_index": 0, "action_type": "END_TURN", "entity_id": None, "targets": [], "sub_options": []},
            {
                "option_index": 1,
                "action_type": "HERO_POWER",
                "entity_id": 136,
                "name": "培育",
                "targets": [],
                "sub_options": [
                    {"index": 0, "entity_id": 137, "name": "山谷植根", "targets": []},
                    {"index": 1, "entity_id": 138, "name": "冰雪绽放", "targets": [{"entity_id": 11}]},
                ],
            },
            {
                "option_index": 2,
                "action_type": "ATTACK",
                "entity_id": 30,
                "name": "雪人",
                "targets": [{"entity_id": 52}],
                "sub_options": [],
            },
        ],
    }

    assert _verify_action_against_options(PlannedAction(kind="END_TURN", option_index=0), legal_opts) is None
    assert (
        _verify_action_against_options(
            PlannedAction(kind="HERO_POWER", entity_id=136, option_index=1, sub_option=0, card_name="培育"),
            legal_opts,
        )
        is None
    )
    assert (
        _verify_action_against_options(
            PlannedAction(kind="HERO_POWER", entity_id=136, option_index=1, sub_option=-1, card_name="培育"),
            legal_opts,
        )
        is not None
    )
    assert (
        _verify_action_against_options(
            PlannedAction(kind="HERO_POWER", entity_id=136, option_index=1, sub_option=1, target_id=999, card_name="培育"),
            legal_opts,
        )
        is not None
    )
    assert (
        _verify_action_against_options(
            PlannedAction(kind="ATTACK", entity_id=30, option_index=2, target_id=52, card_name="雪人"),
            legal_opts,
        )
        is None
    )
    assert (
        _verify_action_against_options(
            PlannedAction(kind="ATTACK", entity_id=30, option_index=2, target_id=11, card_name="雪人"),
            legal_opts,
        )
        is not None
    )
    assert (
        _verify_action_against_options(
            PlannedAction(kind="END_TURN", option_index=0),
            {"can_end_turn": False, "options": []},
        )
        is not None
    )


def test_benchmark_log_file_on_sample_power_log_and_cli_json(tmp_path: Path) -> None:
    results = benchmark_log_file(SAMPLE_LOG, db={}, max_decision_points=12)
    assert len(results) == 1
    m = results[0]
    assert m.parse_errors == 0
    assert m.illegal_actions_emitted == 0
    assert m.decision_points >= 1
    assert m.total_turns >= 1

    # Also test run_benchmark_cli with --benchmark-json on sample_power.log
    out_json = tmp_path / "bench_report.json"
    rc = run_benchmark_cli(str(SAMPLE_LOG), cfg={}, db={}, json_out=str(out_json))
    assert rc == 0
    assert out_json.is_file()
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["total_matches"] == 1
    assert payload["parse_errors"] == 0
    assert payload["illegal_actions_emitted"] == 0
    assert payload["legality_rate"] == 100.0

    # Nonexistent target returns exit code 1
    assert run_benchmark_cli(str(tmp_path / "does_not_exist"), cfg={}, db={}) == 1


@pytest.mark.skipif(
    not LOCAL_HS_LOGS.is_dir(),
    reason="Local Hearthstone Logs directory not present on this machine.",
)
def test_benchmark_logs_dir_on_real_local_hearthstone_logs() -> None:
    db = init_card_db("zhCN")
    report = benchmark_logs_dir(
        LOCAL_HS_LOGS,
        db=db,
        max_sessions=3,
        max_decision_points=12,
    )
    assert isinstance(report, SuiteBenchmarkReport)
    assert report.total_matches >= 1
    assert report.total_decision_points >= 1
    assert report.parse_errors == 0
    assert report.illegal_actions_emitted == 0
    assert report.legality_rate == 100.0
    assert report.avg_solver_ms < 5.0

    summary = report.format_summary_zh()
    assert "AI-Hearthstone 真实对局回放基准审计报告" in summary
    assert "100.0%" in summary
    as_dict = report.to_dict()
    assert as_dict["parse_errors"] == 0
    assert as_dict["illegal_actions_emitted"] == 0
