"""Tests for Mulligan detection, Turn 1 triggering (going first & second), and MatchStateTracker."""

from __future__ import annotations

from pathlib import Path

from ai_hearthstone.formatter import format_mulligan_state
from ai_hearthstone.parser import extract_game_state
from ai_hearthstone.watcher import MatchStateTracker

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_LOG = PROJECT_ROOT / "samples" / "sample_power.log"


GOING_FIRST_CREATE_AND_MULLIGAN = """\
D 20:14:12.1462805 GameState.DebugPrintPower() - CREATE_GAME
D 20:14:12.1462805 GameState.DebugPrintPower() -     GameEntity EntityID=1
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=CARDTYPE value=GAME
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=ZONE value=PLAY
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=ENTITY_ID value=1
D 20:14:12.1462805 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=CONTROLLER value=1
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=CARDTYPE value=PLAYER
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=PLAYER_ID value=1
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=HERO_ENTITY value=64
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=ZONE value=PLAY
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=ENTITY_ID value=2
D 20:14:12.1462805 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=1 lo=2]
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=CONTROLLER value=2
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=CARDTYPE value=PLAYER
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=PLAYER_ID value=2
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=HERO_ENTITY value=66
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=ZONE value=PLAY
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=ENTITY_ID value=3
D 20:14:12.1462805 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=10 CardID=
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=ZONE value=DECK
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=ENTITY_ID value=10
D 20:14:12.1462805 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=11 CardID=
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=ZONE value=DECK
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=ENTITY_ID value=11
D 20:14:12.1462805 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=12 CardID=
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=ZONE value=DECK
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=ENTITY_ID value=12
D 20:14:12.1462805 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=13 CardID=
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=ZONE value=DECK
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=ENTITY_ID value=13
D 20:14:12.1462805 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=64 CardID=HERO_09
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=CARDTYPE value=HERO
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=CLASS value=PRIEST
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=HEALTH value=30
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=ENTITY_ID value=64
D 20:14:12.1462805 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=66 CardID=HERO_01
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=CARDTYPE value=HERO
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=CLASS value=WARRIOR
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=HEALTH value=30
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 20:14:12.1462805 GameState.DebugPrintPower() -     tag=ENTITY_ID value=66
D 20:14:12.1462805 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=STATE value=RUNNING
D 20:14:12.1462805 GameState.DebugPrintPower() -     TAG_CHANGE Entity=3 tag=CURRENT_PLAYER value=1
D 20:14:12.1462805 GameState.DebugPrintPower() -     TAG_CHANGE Entity=3 tag=FIRST_PLAYER value=1
D 20:14:12.1462805 GameState.DebugPrintPower() -     TAG_CHANGE Entity=1 tag=TURN value=1
D 20:14:12.1462805 GameState.DebugPrintPower() -     SHOW_ENTITY - Updating Entity=10 CardID=CS2_106
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=CONTROLLER value=2
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=CARDTYPE value=WEAPON
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=COST value=3
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=ATK value=3
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=DURABILITY value=2
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=ZONE value=HAND
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=1
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=ENTITY_ID value=10
D 20:14:12.1462805 GameState.DebugPrintPower() -     SHOW_ENTITY - Updating Entity=11 CardID=CS2_108
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=CONTROLLER value=2
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=COST value=1
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=ZONE value=HAND
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=2
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=ENTITY_ID value=11
D 20:14:12.1462805 GameState.DebugPrintPower() -     SHOW_ENTITY - Updating Entity=12 CardID=EX1_400
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=CONTROLLER value=2
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=COST value=1
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=ZONE value=HAND
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=3
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=ENTITY_ID value=12
D 20:14:12.1462805 GameState.DebugPrintGame() - PlayerID=1, PlayerName=Opponent#1234
D 20:14:12.1462805 GameState.DebugPrintGame() - PlayerID=2, PlayerName=LocalPlayer#5678
D 20:14:12.2610032 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=STEP value=BEGIN_MULLIGAN
D 20:14:12.2610032 GameState.DebugPrintPower() -     TAG_CHANGE Entity=Opponent#1234 tag=MULLIGAN_STATE value=INPUT
D 20:14:12.2984336 GameState.DebugPrintPower() - TAG_CHANGE Entity=LocalPlayer#5678 tag=MULLIGAN_STATE value=INPUT
"""

GOING_FIRST_LOCAL_MULLIGAN_DONE = """\
D 20:14:35.0768031 GameState.DebugPrintPower() - TAG_CHANGE Entity=LocalPlayer#5678 tag=MULLIGAN_STATE value=DEALING
D 20:14:35.0768031 GameState.DebugPrintPower() -     TAG_CHANGE Entity=LocalPlayer#5678 tag=MULLIGAN_STATE value=WAITING
D 20:14:35.0768031 GameState.DebugPrintPower() -     TAG_CHANGE Entity=LocalPlayer#5678 tag=MULLIGAN_STATE value=DONE
"""

GOING_FIRST_PRE_ACTION = """\
D 20:14:42.9012465 GameState.DebugPrintPower() - TAG_CHANGE Entity=Opponent#1234 tag=MULLIGAN_STATE value=DONE
D 20:14:42.9012465 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_READY
D 20:14:42.9012465 GameState.DebugPrintPower() -     TAG_CHANGE Entity=LocalPlayer#5678 tag=RESOURCES value=1
D 20:14:42.9012465 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_START_TRIGGERS
"""

GOING_FIRST_TURN1_ACTION = """\
D 20:14:42.9012465 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_START
D 20:14:42.9012465 GameState.DebugPrintPower() -     SHOW_ENTITY - Updating Entity=13 CardID=EX1_606
D 20:14:42.9012465 GameState.DebugPrintPower() -         tag=CONTROLLER value=2
D 20:14:12.1462805 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL
D 20:14:42.9012465 GameState.DebugPrintPower() -         tag=COST value=3
D 20:14:42.9012465 GameState.DebugPrintPower() -         tag=ZONE value=HAND
D 20:14:42.9012465 GameState.DebugPrintPower() -         tag=ZONE_POSITION value=4
D 20:14:42.9012465 GameState.DebugPrintPower() -         tag=ENTITY_ID value=13
D 20:14:42.9012465 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_ACTION
"""

GOING_FIRST_TURN2_AND_TURN3 = """\
D 20:15:31.7772728 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_END
D 20:15:31.7772728 GameState.DebugPrintPower() -     TAG_CHANGE Entity=LocalPlayer#5678 tag=CURRENT_PLAYER value=0
D 20:15:31.7772728 GameState.DebugPrintPower() -     TAG_CHANGE Entity=Opponent#1234 tag=CURRENT_PLAYER value=1
D 20:15:31.7772728 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=TURN value=2
D 20:15:31.7772728 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_ACTION
"""

GOING_FIRST_TURN3_ACTION = """\
D 20:15:38.0730447 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_END
D 20:15:38.0730447 GameState.DebugPrintPower() -     TAG_CHANGE Entity=Opponent#1234 tag=CURRENT_PLAYER value=0
D 20:15:38.0730447 GameState.DebugPrintPower() -     TAG_CHANGE Entity=LocalPlayer#5678 tag=CURRENT_PLAYER value=1
D 20:15:38.0730447 GameState.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=TURN value=3
D 20:15:38.0730447 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_READY
D 20:15:38.0730447 GameState.DebugPrintPower() -     TAG_CHANGE Entity=LocalPlayer#5678 tag=RESOURCES value=2
D 20:15:38.0730447 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_ACTION
"""


def test_going_first_mulligan_and_turn1_live_feed() -> None:
    """Going first must trigger Mulligan first (NOT Turn 1 prematurely), then trigger Turn 1 at MAIN_ACTION."""
    tracker = MatchStateTracker()

    new_match, events = tracker.feed(GOING_FIRST_CREATE_AND_MULLIGAN)
    assert new_match is True
    assert [(e.kind, e.turn, e.my_pid) for e in events] == [("mulligan", 1, 2)]
    assert tracker.mulligan_triggered is True
    assert tracker.last_my_turn_triggered == -1

    mulligan_state = extract_game_state(events[0].game, events[0].my_pid, db={})
    assert mulligan_state["phase"] == "mulligan"
    assert mulligan_state["is_first_player"] is True
    assert len(mulligan_state["my_hand"]) == 3
    rendered = format_mulligan_state(mulligan_state)
    assert "[Mulligan Phase Snapshot]" in rendered
    assert "Going First (先手)" in rendered

    # Local player submits mulligan -> still BEGIN_MULLIGAN, no trigger yet
    _, events = tracker.feed(GOING_FIRST_LOCAL_MULLIGAN_DONE)
    assert events == []

    # Opponent finishes mulligan, game enters MAIN_READY / MAIN_START_TRIGGERS -> no trigger before MAIN_ACTION
    _, events = tracker.feed(GOING_FIRST_PRE_ACTION)
    assert events == []

    # Turn 1 enters MAIN_ACTION after drawing 4th card -> Turn 1 triggers!
    _, events = tracker.feed(GOING_FIRST_TURN1_ACTION)
    assert [(e.kind, e.turn, e.my_pid) for e in events] == [("turn", 1, 2)]
    turn1_state = extract_game_state(events[0].game, events[0].my_pid, db={})
    assert turn1_state["phase"] == "play"
    assert turn1_state["my_hero"]["mana"] == 1
    assert len(turn1_state["my_hand"]) == 4

    # Opponent Turn 2 -> should not trigger
    _, events = tracker.feed(GOING_FIRST_TURN2_AND_TURN3)
    assert events == []

    # My second turn (Game Turn 3) -> triggers Turn 3
    _, events = tracker.feed(GOING_FIRST_TURN3_ACTION)
    assert [(e.kind, e.turn, e.my_pid) for e in events] == [("turn", 3, 2)]


def test_seed_during_mulligan_does_not_suppress_turn1() -> None:
    """Attaching while a live match is in BEGIN_MULLIGAN triggers Mulligan and still triggers Turn 1."""
    tracker = MatchStateTracker()

    # Attach mid-mulligan (existing fresh log, is_fresh=False, suppress_active=False)
    events = tracker.seed_log(GOING_FIRST_CREATE_AND_MULLIGAN, is_fresh=False, suppress_active=False)
    assert [(e.kind, e.turn) for e in events] == [("mulligan", 1)]
    assert tracker.last_my_turn_triggered == -1

    _, events = tracker.feed(GOING_FIRST_LOCAL_MULLIGAN_DONE + GOING_FIRST_PRE_ACTION + GOING_FIRST_TURN1_ACTION)
    assert [(e.kind, e.turn) for e in events] == [("turn", 1)]


def test_seed_after_local_mulligan_done_still_triggers_turn1() -> None:
    """Attaching after local mulligan DONE (waiting for opponent) skips Mulligan but still triggers Turn 1."""
    tracker = MatchStateTracker()
    initial = GOING_FIRST_CREATE_AND_MULLIGAN + GOING_FIRST_LOCAL_MULLIGAN_DONE

    events = tracker.seed_log(initial, is_fresh=False, suppress_active=False)
    assert events == []
    assert tracker.mulligan_triggered is True
    assert tracker.last_my_turn_triggered == -1

    _, events = tracker.feed(GOING_FIRST_PRE_ACTION + GOING_FIRST_TURN1_ACTION)
    assert [(e.kind, e.turn) for e in events] == [("turn", 1)]


def test_seed_during_main_start_triggers_still_triggers_turn1() -> None:
    """Step.MAIN_START_TRIGGERS (enum value 17 > MAIN_ACTION 10) must NOT be treated as post-MAIN_ACTION."""
    tracker = MatchStateTracker()
    initial = GOING_FIRST_CREATE_AND_MULLIGAN + GOING_FIRST_LOCAL_MULLIGAN_DONE + GOING_FIRST_PRE_ACTION

    events = tracker.seed_log(initial, is_fresh=False, suppress_active=False)
    assert events == []
    assert tracker.last_my_turn_triggered == -1

    _, events = tracker.feed(GOING_FIRST_TURN1_ACTION)
    assert [(e.kind, e.turn) for e in events] == [("turn", 1)]


def test_seed_fresh_session_triggers_mulligan_and_turn1() -> None:
    """Switching to a newly created session Power.log (is_fresh=True) must not swallow Mulligan."""
    tracker = MatchStateTracker()

    events = tracker.seed_log(GOING_FIRST_CREATE_AND_MULLIGAN, is_fresh=True)
    assert [(e.kind, e.turn) for e in events] == [("mulligan", 1)]

    _, events = tracker.feed(GOING_FIRST_LOCAL_MULLIGAN_DONE + GOING_FIRST_PRE_ACTION + GOING_FIRST_TURN1_ACTION)
    assert [(e.kind, e.turn) for e in events] == [("turn", 1)]


def test_seed_stale_log_suppresses_until_new_match() -> None:
    """Stale/old Power.log on startup must stay quiet until a new CREATE_GAME begins."""
    tracker = MatchStateTracker()

    events = tracker.seed_log(GOING_FIRST_CREATE_AND_MULLIGAN, is_fresh=False, suppress_active=True)
    assert events == []

    # New match begins inside the same Power.log
    new_match, events = tracker.feed(GOING_FIRST_CREATE_AND_MULLIGAN)
    assert new_match is True
    assert [(e.kind, e.turn) for e in events] == [("mulligan", 1)]


def test_sample_power_log_replay_going_second() -> None:
    """Replay samples/sample_power.log (local Player 1 going second) through Mulligan and early turns."""
    lines = SAMPLE_LOG.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    tracker = MatchStateTracker()

    # Cutpoints in sample_power.log:
    # 625: BEGIN_MULLIGAN + both MULLIGAN_STATE=INPUT
    # 1280: Local player MULLIGAN_STATE=DONE
    # 1516: Opponent Turn 1 MAIN_ACTION (Game Turn 1)
    # 1882: Local player's first turn MAIN_ACTION (Game Turn 2)
    # 2124: Opponent Turn 2 MAIN_ACTION (Game Turn 3)
    # 2550: Local player's second turn MAIN_ACTION (Game Turn 4)
    cutpoints = [625, 1280, 1516, 1882, 2124, 2550]
    recorded: list[tuple[str, int, int]] = []

    prev = 0
    for cut in cutpoints:
        chunk = "".join(lines[prev:cut])
        prev = cut
        _, events = tracker.feed(chunk)
        for ev in events:
            recorded.append((ev.kind, ev.turn, ev.my_pid))
            if ev.kind == "mulligan":
                state = extract_game_state(ev.game, ev.my_pid, db={})
                assert state["phase"] == "mulligan"
                assert state["is_first_player"] is False
                assert len(state["my_hand"]) == 5
                assert sum(1 for c in state["my_hand"] if c["is_coin"]) == 1
                rendered = format_mulligan_state(state)
                assert "Going Second (后手，含幸运币)" in rendered
                assert "[Coin / 不可替换]" in rendered

    assert recorded == [
        ("mulligan", 1, 1),
        ("turn", 2, 1),
        ("turn", 4, 1),
    ]
