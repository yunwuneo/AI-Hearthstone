"""Tests for 2026 Power.log & LoadingScreen.log protocol, hand/secret tracker, and upgraded parser."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hearthstone.enums import CardClass, CardType, GameTag, Zone

from ai_hearthstone.card_db import init_card_db
from ai_hearthstone.parser import (
    card_description,
    extract_format_type,
    extract_game_state,
    parse_log_bundle,
)
from ai_hearthstone.protocol import (
    compute_animation_sync,
    extract_options_and_choices,
    parse_loading_screen_log,
    resolve_session_logs,
    split_complete_lines,
)
from ai_hearthstone.tracker import (
    analyze_secrets,
    classify_opponent_archetype,
    extract_opponent_hand,
)

LOCAL_HS_LOGS = Path("C:/Program Files (x86)/Hearthstone/Logs")


def _base_match_header(format_type: str = "FT_STANDARD", my_mana: int = 4) -> str:
    return f"""\
D 12:00:00.0000000 GameState.DebugPrintPower() - CREATE_GAME
D 12:00:00.0000000 GameState.DebugPrintPower() -     GameEntity EntityID=1
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CARDTYPE value=GAME
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ZONE value=PLAY
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ENTITY_ID value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CARDTYPE value=PLAYER
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=PLAYER_ID value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=HERO_ENTITY value=10
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ZONE value=PLAY
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=RESOURCES value={my_mana}
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CURRENT_PLAYER value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=FIRST_PLAYER value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ENTITY_ID value=2
D 12:00:00.0000000 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=1 lo=2]
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=2
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CARDTYPE value=PLAYER
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=PLAYER_ID value=2
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=HERO_ENTITY value=11
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ZONE value=PLAY
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=RESOURCES value=4
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ENTITY_ID value=3
D 12:00:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=10 CardID=HERO_01
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=HERO
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CLASS value=WARRIOR
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=30
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=10
D 12:00:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=11 CardID=HERO_08
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=HERO
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CLASS value=MAGE
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=30
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=11
D 12:00:00.0000000 GameState.DebugPrintGame() - FormatType={format_type}
D 12:00:00.0000000 GameState.DebugPrintGame() - PlayerID=1, PlayerName=LocalHero#1111
D 12:00:00.0000000 GameState.DebugPrintGame() - PlayerID=2, PlayerName=EnemyMage#2222
D 12:00:00.1000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=STATE value=RUNNING
D 12:00:00.1000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=TURN value=5
D 12:00:00.1000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=STEP value=MAIN_ACTION
"""


def test_split_complete_lines_and_resolve_session_logs(tmp_path: Path) -> None:
    assert split_complete_lines("") == ("", "")
    assert split_complete_lines("partial line without newline") == ("", "partial line without newline")
    chunk, rem = split_complete_lines("line 1\nline 2\nmid-flush")
    assert chunk == "line 1\nline 2\n"
    assert rem == "mid-flush"
    assert split_complete_lines("done\n") == ("done\n", "")

    # Session directory with only *_old.log (closed client) vs live Power.log
    closed_dir = tmp_path / "Hearthstone_2026_12_01_10_00_00"
    closed_dir.mkdir()
    (closed_dir / "Power_old.log").write_text("old power", encoding="utf-8")
    (closed_dir / "LoadingScreen_old.log").write_text("old ls", encoding="utf-8")
    (closed_dir / "Decks.log").write_text("old decks", encoding="utf-8")

    # Live mode must NOT pick Power_old.log / LoadingScreen_old.log
    live_only_closed = resolve_session_logs(str(tmp_path), allow_old=False)
    assert live_only_closed["power_log"] == ""
    assert live_only_closed["loading_screen_log"] == ""
    assert Path(live_only_closed["decks_log"]) == closed_dir / "Decks.log"

    # Offline replay mode (`allow_old=True`) MUST fall back to Power_old.log & LoadingScreen_old.log
    replay_closed = resolve_session_logs(str(tmp_path), allow_old=True)
    assert Path(replay_closed["power_log"]) == closed_dir / "Power_old.log"
    assert Path(replay_closed["loading_screen_log"]) == closed_dir / "LoadingScreen_old.log"

    # Now add a newer live session directory
    live_dir = tmp_path / "Hearthstone_2026_12_03_20_00_00"
    live_dir.mkdir()
    p_live = live_dir / "Power.log"
    ls_live = live_dir / "LoadingScreen.log"
    dk_live = live_dir / "Decks.log"
    p_live.write_text("live power", encoding="utf-8")
    ls_live.write_text("live ls", encoding="utf-8")
    dk_live.write_text("live decks", encoding="utf-8")
    now = time.time()
    os.utime(closed_dir / "Power_old.log", (now - 100, now - 100))
    os.utime(p_live, (now, now))

    live_resolved = resolve_session_logs(str(tmp_path), allow_old=False)
    assert Path(live_resolved["power_log"]) == p_live
    assert Path(live_resolved["loading_screen_log"]) == ls_live
    assert Path(live_resolved["decks_log"]) == dk_live


def test_debug_print_options_end_turn_stale_zone_suboptions_targets_and_dual_forge_trade() -> None:
    """
    Verify:
    1. END_TURN with `error=INVALID` is treated as LEGAL (`can_end_turn=True`).
    2. Stale client `zone=DECK zonePos=0` in `mainEntity=` resolves against `exported_game` (`HAND`, pos 1).
    3. Dual `type=POWER` Forge/Tradeable disambiguation when only 1 option is legal vs when both are legal.
    4. Hero Power, Location, Titan (`subOption`), Launchpad Starship, and Attack target filtering.
    """
    db = {
        "YOG_502": SimpleNamespace(id="YOG_502", name="清理污染", description="对所有随从造成3点伤害。", tags={2785: 1}),
        "SW_046": SimpleNamespace(id="SW_046", name="城建税", description="可交易", tags={1720: 1}),
        "CS2_102_H1": SimpleNamespace(id="CS2_102_H1", name="全副武装！", description="获得2点护甲值。", tags={}),
        "LOC_1": SimpleNamespace(id="LOC_1", name="童话林地", description="抽一张战吼随从牌。", tags={}),
        "YOG_516": SimpleNamespace(id="YOG_516", name="脱困古神尤格-萨隆", description="泰坦", tags={2772: 1}),
        "YOG_516t": SimpleNamespace(id="YOG_516t", name="混沌统治", description="夺取一个敌方随从的控制权。", tags={}),
        "YOG_516t2": SimpleNamespace(id="YOG_516t2", name="诱引狂乱", description="迫使敌方随从攻击。", tags={}),
        "GDB_100t2": SimpleNamespace(id="GDB_100t2", name="流亡者的希望", description="星舰", tags={3555: 1}),
        "MIN_1": SimpleNamespace(id="MIN_1", name="库卡隆精英卫士", description="冲锋", tags={}),
        "OPP_MIN": SimpleNamespace(id="OPP_MIN", name="水元素", description="", tags={}),
        "OPP_IMM": SimpleNamespace(id="OPP_IMM", name="免疫随从", description="", tags={}),
    }

    # Case A: Player 1 has 2 Mana -> 4-cost Forge spell `YOG_502` has 1 legal option (FORGE) + 1 REQ_ENOUGH_MANA
    # Also Tradeable minion `SW_046` (cost 3, trade 1) has 1 legal option (TRADE) + 1 REQ_ENOUGH_MANA
    # Also drawn minion `MIN_1` (id=25, cost 2) is in Zone.HAND pos=1 in GameState, even though DebugPrintOptions
    # still prints stale `zone=DECK zonePos=0`!
    log_2_mana = (
        _base_match_header(my_mana=2)
        + """\
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=20 CardID=YOG_502
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=COST value=4
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=FORGE value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=HAND
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=2
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=20
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=21 CardID=SW_046
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=COST value=3
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=TRADEABLE value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=HAND
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=3
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=21
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=25 CardID=
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=DECK
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=25
D 12:00:01.0000000 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=25 CardID=MIN_1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=COST value=2
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ATK value=4
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=3
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=HAND
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=25
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=30 CardID=CS2_102_H1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=HERO_POWER
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=COST value=2
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=30
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=31 CardID=LOC_1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=LOCATION
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=2
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=31
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=32 CardID=YOG_516
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=TITAN value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ATK value=7
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=5
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=2
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=32
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=33 CardID=YOG_516t
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CREATOR value=32
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=SETASIDE
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=33
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=34 CardID=YOG_516t2
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CREATOR value=32
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=SETASIDE
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=34
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=35 CardID=GDB_100t2
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=STARSHIP value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=LAUNCHPAD value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=3640 value=3
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=3
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=35
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=36 CardID=MIN_1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ATK value=4
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=3
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=4
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=36
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=40 CardID=OPP_MIN
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ATK value=3
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=6
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=40
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=41 CardID=OPP_IMM
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=IMMUNE value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=2
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=41
D 12:00:01.5000000 GameState.DebugPrintOptions() - id=7
D 12:00:01.5000000 GameState.DebugPrintOptions() -   option 0 type=END_TURN mainEntity= error=INVALID errorParam=
D 12:00:01.5000000 GameState.DebugPrintOptions() -   option 1 type=POWER mainEntity=[entityName=清理污染 id=20 zone=HAND zonePos=2 cardId=YOG_502 player=1] error=NONE errorParam=
D 12:00:01.5000000 GameState.DebugPrintOptions() -   option 2 type=POWER mainEntity=[entityName=城建税 id=21 zone=HAND zonePos=3 cardId=SW_046 player=1] error=NONE errorParam=
D 12:00:01.5000000 GameState.DebugPrintOptions() -   option 3 type=POWER mainEntity=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=25 zone=DECK zonePos=0 cardId= player=1] error=NONE errorParam=
D 12:00:01.5000000 GameState.DebugPrintOptions() -   option 4 type=POWER mainEntity=[entityName=全副武装！ id=30 zone=PLAY zonePos=0 cardId=CS2_102_H1 player=1] error=NONE errorParam=
D 12:00:01.5000000 GameState.DebugPrintOptions() -   option 5 type=POWER mainEntity=[entityName=童话林地 id=31 zone=PLAY zonePos=1 cardId=LOC_1 player=1] error=NONE errorParam=
D 12:00:01.5000000 GameState.DebugPrintOptions() -   option 6 type=POWER mainEntity=[entityName=脱困古神尤格-萨隆 id=32 zone=PLAY zonePos=2 cardId=YOG_516 player=1] error=NONE errorParam=
D 12:00:01.5000000 GameState.DebugPrintOptions() -     subOption 0 entity=[entityName=混沌统治 id=33 zone=SETASIDE zonePos=0 cardId=YOG_516t player=1] error=NONE errorParam=
D 12:00:01.5000000 GameState.DebugPrintOptions() -       target 0 entity=[entityName=水元素 id=40 zone=PLAY zonePos=1 cardId=OPP_MIN player=2] error=NONE errorParam=
D 12:00:01.5000000 GameState.DebugPrintOptions() -       target 1 entity=[entityName=免疫随从 id=41 zone=PLAY zonePos=2 cardId=OPP_IMM player=2] error=REQ_ENEMY_TARGET_NOT_IMMUNE errorParam=
D 12:00:01.5000000 GameState.DebugPrintOptions() -     subOption 1 entity=[entityName=诱引狂乱 id=34 zone=SETASIDE zonePos=0 cardId=YOG_516t2 player=1] error=REQ_TARGET_IF_AVAILABLE errorParam=
D 12:00:01.5000000 GameState.DebugPrintOptions() -   option 7 type=POWER mainEntity=[entityName=流亡者的希望 id=35 zone=PLAY zonePos=3 cardId=GDB_100t2 player=1] error=NONE errorParam=
D 12:00:01.5000000 GameState.DebugPrintOptions() -   option 8 type=POWER mainEntity=[entityName=库卡隆精英卫士 id=36 zone=PLAY zonePos=4 cardId=MIN_1 player=1] error=NONE errorParam=
D 12:00:01.5000000 GameState.DebugPrintOptions() -     target 0 entity=[entityName=EnemyMage id=11 zone=PLAY zonePos=0 cardId=HERO_08 player=2] error=NONE errorParam=
D 12:00:01.5000000 GameState.DebugPrintOptions() -     target 1 entity=[entityName=水元素 id=40 zone=PLAY zonePos=1 cardId=OPP_MIN player=2] error=NONE errorParam=
D 12:00:01.5000000 GameState.DebugPrintOptions() -     target 2 entity=[entityName=免疫随从 id=41 zone=PLAY zonePos=2 cardId=OPP_IMM player=2] error=REQ_ENEMY_TARGET_NOT_IMMUNE errorParam=
D 12:00:01.5000000 GameState.DebugPrintOptions() -   option 9 type=POWER mainEntity=[entityName=清理污染 id=20 zone=HAND zonePos=2 cardId=YOG_502 player=1] error=REQ_ENOUGH_MANA errorParam=
D 12:00:01.5000000 GameState.DebugPrintOptions() -   option 10 type=POWER mainEntity=[entityName=城建税 id=21 zone=HAND zonePos=3 cardId=SW_046 player=1] error=REQ_ENOUGH_MANA errorParam=
"""
    )

    pt, game = parse_log_bundle(log_2_mana)
    snap, choice, sync = extract_options_and_choices(log_2_mana, pt, game, 1, db)

    assert choice is None
    assert sync.options_clickable is True
    assert snap.options_id == 7
    assert snap.is_active is True
    assert snap.can_end_turn is True
    assert snap.end_turn_option_index == 0

    by_idx = {o.option_index: o for o in snap.options}
    assert set(by_idx.keys()) == {0, 1, 2, 3, 4, 5, 6, 7, 8}

    # Option 1 & 2 must be FORGE (cost 2) and TRADE (cost 1), NOT PLAY_CARD!
    assert by_idx[1].action_type == "FORGE"
    assert by_idx[1].cost == 2
    assert by_idx[1].can_choose_position is False
    assert by_idx[2].action_type == "TRADE"
    assert by_idx[2].cost == 1
    assert by_idx[2].can_choose_position is False

    # Option 3 had stale `zone=DECK zonePos=0` in DebugPrintOptions -> resolved to HAND pos=1!
    assert by_idx[3].action_type == "PLAY_CARD"
    assert by_idx[3].zone == "HAND"
    assert by_idx[3].zone_pos == 1
    assert by_idx[3].card_id == "MIN_1"
    assert by_idx[3].name == "库卡隆精英卫士"
    assert by_idx[3].can_choose_position is True

    # Hero Power, Location, Titan Ability, Starship Launch, Attack
    assert by_idx[4].action_type == "HERO_POWER"
    assert by_idx[4].cost == 2
    assert by_idx[5].action_type == "USE_LOCATION"
    assert by_idx[6].action_type == "TITAN_ABILITY"
    assert len(by_idx[6].sub_options) == 1
    assert by_idx[6].sub_options[0].card_id == "YOG_516t"
    assert [t.entity_id for t in by_idx[6].sub_options[0].targets] == [40]
    assert by_idx[7].action_type == "LAUNCH_STARSHIP"
    assert by_idx[7].cost == 2  # 5 - discount 3
    assert by_idx[8].action_type == "ATTACK"
    assert by_idx[8].requires_target is True
    assert [t.entity_id for t in by_idx[8].targets] == [11, 40]

    # Case B: Both options legal on YOG_502 when mana=6 -> 1st is PLAY_CARD (cost 4), 2nd is FORGE (cost 2)
    log_6_mana = (
        log_2_mana
        + """\
D 12:00:02.0000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=2 tag=RESOURCES value=6
D 12:00:02.1000000 GameState.DebugPrintOptions() - id=8
D 12:00:02.1000000 GameState.DebugPrintOptions() -   option 0 type=END_TURN mainEntity= error=NONE errorParam=
D 12:00:02.1000000 GameState.DebugPrintOptions() -   option 1 type=POWER mainEntity=[entityName=清理污染 id=20 zone=HAND zonePos=2 cardId=YOG_502 player=1] error=NONE errorParam=
D 12:00:02.1000000 GameState.DebugPrintOptions() -   option 2 type=POWER mainEntity=[entityName=清理污染 id=20 zone=HAND zonePos=2 cardId=YOG_502 player=1] error=NONE errorParam=
"""
    )
    pt2, game2 = parse_log_bundle(log_6_mana)
    snap2, _, _ = extract_options_and_choices(log_6_mana, pt2, game2, 1, db)
    assert snap2.options[1].action_type == "PLAY_CARD"
    assert snap2.options[1].cost == 4
    assert snap2.options[2].action_type == "FORGE"
    assert snap2.options[2].cost == 2
    assert isinstance(snap2.to_dict(), dict)


def test_choices_simultaneous_mulligan_discover_begin_and_target_tasklist() -> None:
    db = {
        "CS2_106": SimpleNamespace(id="CS2_106", name="炽炎战斧", description="", tags={}),
        "EX1_606": SimpleNamespace(id="EX1_606", name="盾牌格挡", description="获得5点护甲值。", tags={}),
        "SCH_259": SimpleNamespace(id="SCH_259", name="感知宝珠", description="", tags={}),
        "VAC_957": SimpleNamespace(id="VAC_957", name="惬意的沃金", description="", tags={}),
    }

    # Simultaneous P1 (id=1) & P2 (id=2) Mulligan choices where P2 is local player
    mulligan_log = """\
D 12:00:00.0000000 GameState.DebugPrintPower() - CREATE_GAME
D 12:00:00.0000000 GameState.DebugPrintPower() -     GameEntity EntityID=1
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CARDTYPE value=GAME
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ZONE value=PLAY
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ENTITY_ID value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CARDTYPE value=PLAYER
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=PLAYER_ID value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=HERO_ENTITY value=10
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ZONE value=PLAY
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ENTITY_ID value=2
D 12:00:00.0000000 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=1 lo=2]
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=2
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CARDTYPE value=PLAYER
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=PLAYER_ID value=2
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=HERO_ENTITY value=11
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ZONE value=PLAY
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ENTITY_ID value=3
D 12:00:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=10 CardID=HERO_09
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=HERO
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=30
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=10
D 12:00:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=11 CardID=HERO_01
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=HERO
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=30
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=11
D 12:00:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=20 CardID=
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=HAND
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=20
D 12:00:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=30 CardID=CS2_106
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=WEAPON
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=COST value=3
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ATK value=3
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=DURABILITY value=2
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=HAND
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=30
D 12:00:00.0000000 GameState.DebugPrintGame() - PlayerID=1, PlayerName=Opp#1111
D 12:00:00.0000000 GameState.DebugPrintGame() - PlayerID=2, PlayerName=Me#2222
D 12:00:00.1000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=STEP value=BEGIN_MULLIGAN
D 12:00:00.2000000 GameState.DebugPrintEntityChoices() - id=1 Player=Opp#1111 TaskList=5 ChoiceType=MULLIGAN CountMin=0 CountMax=1
D 12:00:00.2000000 GameState.DebugPrintEntityChoices() -   Source=GameEntity
D 12:00:00.2000000 GameState.DebugPrintEntityChoices() -   Entities[0]=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=20 zone=HAND zonePos=1 cardId= player=1]
D 12:00:00.2500000 GameState.DebugPrintEntityChoices() - id=2 Player=Me#2222 TaskList=6 ChoiceType=MULLIGAN CountMin=0 CountMax=1
D 12:00:00.2500000 GameState.DebugPrintEntityChoices() -   Source=GameEntity
D 12:00:00.2500000 GameState.DebugPrintEntityChoices() -   Entities[0]=[entityName=炽炎战斧 id=30 zone=HAND zonePos=1 cardId=CS2_106 player=2]
"""
    pt, game = parse_log_bundle(mulligan_log)
    _, my_choice, _ = extract_options_and_choices(mulligan_log, pt, game, 2, db)
    assert my_choice is not None
    assert my_choice.choice_id == 2
    assert my_choice.choice_type == "MULLIGAN"
    assert my_choice.player_id == 2
    assert my_choice.ui_ready is True
    assert my_choice.cards[0].card_id == "CS2_106"

    # Opponent finishes mulligan first (`id=1`) -> local player's `id=2` MUST remain active!
    opp_done = (
        mulligan_log
        + """\
D 12:00:05.0000000 GameState.DebugPrintEntitiesChosen() - id=1 Player=Opp#1111 EntitiesCount=0
"""
    )
    pt_opp, game_opp = parse_log_bundle(opp_done)
    _, my_choice_still, _ = extract_options_and_choices(opp_done, pt_opp, game_opp, 2, db)
    assert my_choice_still is not None
    assert my_choice_still.choice_id == 2

    # Local player sends `id=2` -> active_choice closes immediately!
    me_sent = (
        opp_done
        + """\
D 12:00:06.0000000 GameState.SendChoices() - id=2 ChoiceType=MULLIGAN
"""
    )
    pt_sent, game_sent = parse_log_bundle(me_sent)
    _, my_choice_closed, _ = extract_options_and_choices(me_sent, pt_sent, game_sent, 2, db)
    assert my_choice_closed is None

    # GENERAL Discover modal: WAIT (`ui_ready=False`) -> BEGIN (`ui_ready=True`)
    discover_wait = (
        _base_match_header()
        + """\
D 12:01:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=60 CardID=SCH_259
D 12:01:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:01:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=WEAPON
D 12:01:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:01:00.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=60
D 12:01:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=61 CardID=EX1_606
D 12:01:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:01:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL
D 12:01:00.0000000 GameState.DebugPrintPower() -     tag=COST value=2
D 12:01:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=SETASIDE
D 12:01:00.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=61
D 12:01:00.1000000 GameState.DebugPrintEntityChoices() - id=3 Player=LocalHero#1111 TaskList=141 ChoiceType=GENERAL CountMin=1 CountMax=1
D 12:01:00.1000000 GameState.DebugPrintEntityChoices() -   Source=[entityName=感知宝珠 id=60 zone=PLAY zonePos=0 cardId=SCH_259 player=1]
D 12:01:00.1000000 GameState.DebugPrintEntityChoices() -   Entities[0]=[entityName=盾牌格挡 id=61 zone=SETASIDE zonePos=0 cardId=EX1_606 player=1]
D 12:01:00.1100000 ChoiceCardMgr.WaitThenShowChoices() - id=3 WAIT for taskList 141
"""
    )
    pt_dw, game_dw = parse_log_bundle(discover_wait)
    _, ch_wait, _ = extract_options_and_choices(discover_wait, pt_dw, game_dw, 1, db)
    assert ch_wait is not None
    assert ch_wait.choice_type == "GENERAL"
    assert ch_wait.source_name == "感知宝珠"
    assert ch_wait.ui_ready is False

    discover_begin = (
        discover_wait
        + "D 12:01:00.5000000 ChoiceCardMgr.WaitThenShowChoices() - id=3 BEGIN\n"
    )
    pt_db, game_db = parse_log_bundle(discover_begin)
    _, ch_ready, _ = extract_options_and_choices(discover_begin, pt_db, game_db, 1, db)
    assert ch_ready is not None
    assert ch_ready.ui_ready is True
    assert isinstance(ch_ready.to_dict(), dict)

    # TARGET choice: `TaskList=900` waits until `EndCurrentTaskList() - m_currentTaskList=900`
    target_pending = (
        _base_match_header()
        + """\
D 12:02:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=70 CardID=VAC_957
D 12:02:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:02:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION
D 12:02:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:02:00.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=70
D 12:02:00.1000000 GameState.DebugPrintEntityChoices() - id=9 Player=LocalHero#1111 TaskList=900 ChoiceType=TARGET CountMin=1 CountMax=1
D 12:02:00.1000000 GameState.DebugPrintEntityChoices() -   Source=[entityName=惬意的沃金 id=70 zone=PLAY zonePos=1 cardId=VAC_957 player=1]
D 12:02:00.1000000 GameState.DebugPrintEntityChoices() -   Entities[0]=[entityName=惬意的沃金 id=70 zone=PLAY zonePos=1 cardId=VAC_957 player=1]
D 12:02:00.2000000 PowerProcessor.PrepareHistoryForCurrentTaskList() - m_currentTaskList=899
D 12:02:00.3000000 PowerProcessor.EndCurrentTaskList() - m_currentTaskList=899
"""
    )
    pt_tp, game_tp = parse_log_bundle(target_pending)
    _, ch_tp, _ = extract_options_and_choices(target_pending, pt_tp, game_tp, 1, db)
    assert ch_tp is not None
    assert ch_tp.choice_type == "TARGET"
    assert ch_tp.ui_ready is False

    target_ready = (
        target_pending
        + """\
D 12:02:00.4000000 PowerProcessor.PrepareHistoryForCurrentTaskList() - m_currentTaskList=900
D 12:02:00.5000000 PowerProcessor.EndCurrentTaskList() - m_currentTaskList=900
"""
    )
    pt_tr, game_tr = parse_log_bundle(target_ready)
    _, ch_tr, _ = extract_options_and_choices(target_ready, pt_tr, game_tr, 1, db)
    assert ch_tr is not None
    assert ch_tr.ui_ready is True


def test_animation_sync_state_and_loading_screen_scene_tracking() -> None:
    # Mid-animation: GS has 2 ops, PTL has 1 op, and tasklist 10 is open -> not clickable
    mid_anim_log = """\
D 12:00:00.000 GameState.DebugPrintPower() - CREATE_GAME
D 12:00:00.000 PowerTaskList.DebugPrintPower() - CREATE_GAME
D 12:00:01.000 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=TURN value=2
D 12:00:01.100 PowerProcessor.PrepareHistoryForCurrentTaskList() - m_currentTaskList=10
"""
    sync_mid, _ = compute_animation_sync(mid_anim_log)
    assert sync_mid.gs_state_ops == 2
    assert sync_mid.ptl_state_ops == 1
    assert sync_mid.open_tasklists == {10}
    assert sync_mid.options_clickable is False

    # PTL catches up and tasklist 10 closes -> clickable!
    settled_log = (
        mid_anim_log
        + """\
D 12:00:01.500 PowerTaskList.DebugPrintPower() - TAG_CHANGE Entity=1 tag=TURN value=2
D 12:00:01.600 PowerProcessor.EndCurrentTaskList() - m_currentTaskList=10
"""
    )
    sync_done, _ = compute_animation_sync(settled_log)
    assert sync_done.gs_state_ops == 2
    assert sync_done.ptl_state_ops == 2
    assert sync_done.open_tasklists == set()
    assert sync_done.last_ended_tasklist == 10
    assert sync_done.options_clickable is True
    assert sync_done.to_dict()["options_clickable"] is True

    # LoadingScreen.log curtain & scene tracking
    ls_pre_fade = """\
D 20:13:46.805 LoadingScreen.OnSceneLoaded() - prevMode=HUB currMode=TOURNAMENT
D 20:13:46.805 LoadingScreen.OnSceneLoaded() - END - INVALID != Phase.WAITING_FOR_SCENE_LOAD
D 20:14:11.134 LoadingScreen.OnScenePreUnload() - prevMode=TOURNAMENT nextMode=GAMEPLAY m_phase=INVALID
D 20:14:15.667 LoadingScreen.OnSceneLoaded() - prevMode=TOURNAMENT currMode=GAMEPLAY
"""
    s1 = parse_loading_screen_log(ls_pre_fade)
    assert s1.mode == "GAMEPLAY"
    assert s1.prev_mode == "TOURNAMENT"
    assert s1.transitioning is True
    assert s1.fade_in_complete is False
    assert s1.gameplay_active is False

    ls_active = ls_pre_fade + "D 20:14:21.712 LoadingScreen.OnFadeInComplete()\n"
    s2 = parse_loading_screen_log(ls_active)
    assert s2.transitioning is False
    assert s2.fade_in_complete is True
    assert s2.gameplay_active is True

    ls_unloading = (
        ls_active
        + "D 20:30:03.719 LoadingScreen.OnScenePreUnload() - prevMode=GAMEPLAY nextMode=TOURNAMENT m_phase=INVALID\n"
    )
    s3 = parse_loading_screen_log(ls_unloading)
    assert s3.mode == "TOURNAMENT"
    assert s3.prev_mode == "GAMEPLAY"
    assert s3.gameplay_active is False


def test_extract_opponent_hand_mulligan_coin_creator_forge_and_buffs() -> None:
    db = {
        "GIFT_07": SimpleNamespace(id="GIFT_07", dbf_id=103660, name="加尔鲁什的礼物", description="", tags={}),
        "EX1_606": SimpleNamespace(id="EX1_606", dbf_id=533, name="盾牌格挡", description="获得5点护甲值。", tags={}),
        "HANDBUFF_E": SimpleNamespace(id="HANDBUFF_E", dbf_id=999999, name="污手街增益", description="+2/+2。", tags={}),
    }

    # Opponent (Player 2) goes SECOND:
    # - Entity 50 dealt before BEGIN_MULLIGAN and KEPT -> kept_in_mulligan=True
    # - Entity 51 dealt before BEGIN_MULLIGAN and SWAPPED out during BEGIN_MULLIGAN for Entity 52 -> 52 kept_in_mulligan=False
    # - Entity 55 created directly in HAND at ZONE_POSITION=5 -> detected as Coin (`is_coin=True`)!
    # - On Turn 4: Entity 52 forged (`FORGE_REVEALED=1`), Entity 60 created by GIFT_07 (`CREATOR_DBID=103660`) and revealed,
    #   plus Entity 50 receives a Zone.PLAY handbuff enchantment!
    hand_log = """\
D 12:00:00.0000000 GameState.DebugPrintPower() - CREATE_GAME
D 12:00:00.0000000 GameState.DebugPrintPower() -     GameEntity EntityID=1
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CARDTYPE value=GAME
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ZONE value=PLAY
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ENTITY_ID value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -     Player EntityID=2 PlayerID=1 GameAccountId=[hi=1 lo=1]
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CARDTYPE value=PLAYER
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=PLAYER_ID value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=HERO_ENTITY value=10
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=FIRST_PLAYER value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ZONE value=PLAY
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ENTITY_ID value=2
D 12:00:00.0000000 GameState.DebugPrintPower() -     Player EntityID=3 PlayerID=2 GameAccountId=[hi=1 lo=2]
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CONTROLLER value=2
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=CARDTYPE value=PLAYER
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=PLAYER_ID value=2
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=HERO_ENTITY value=11
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ZONE value=PLAY
D 12:00:00.0000000 GameState.DebugPrintPower() -         tag=ENTITY_ID value=3
D 12:00:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=10 CardID=HERO_01
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=HERO
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=30
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=10
D 12:00:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=11 CardID=HERO_01
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=HERO
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=30
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=11
D 12:00:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=50 CardID=
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=DECK
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=50
D 12:00:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=51 CardID=
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=DECK
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=51
D 12:00:00.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=52 CardID=
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ZONE value=DECK
D 12:00:00.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=52
D 12:00:00.0500000 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=TURN value=1
D 12:00:00.0500000 GameState.DebugPrintPower() - TAG_CHANGE Entity=50 tag=ZONE value=HAND
D 12:00:00.0500000 GameState.DebugPrintPower() - TAG_CHANGE Entity=50 tag=ZONE_POSITION value=1
D 12:00:00.0500000 GameState.DebugPrintPower() - TAG_CHANGE Entity=51 tag=ZONE value=HAND
D 12:00:00.0500000 GameState.DebugPrintPower() - TAG_CHANGE Entity=51 tag=ZONE_POSITION value=2
D 12:00:00.0500000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=55 CardID=
D 12:00:00.0500000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:00.0500000 GameState.DebugPrintPower() -     tag=ZONE value=HAND
D 12:00:00.0500000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=5
D 12:00:00.0500000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=55
D 12:00:00.1000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=STEP value=BEGIN_MULLIGAN
D 12:00:01.0000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=51 tag=ZONE value=DECK
D 12:00:01.0000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=52 tag=ZONE value=HAND
D 12:00:01.0000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=52 tag=ZONE_POSITION value=2
D 12:00:01.0000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=55 tag=ZONE_POSITION value=3
D 12:00:02.0000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=TURN value=4
D 12:00:02.0000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=STEP value=MAIN_ACTION
D 12:00:02.1000000 GameState.DebugPrintPower() - TAG_CHANGE Entity=52 tag=FORGE_REVEALED value=1
D 12:00:02.2000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=60 CardID=EX1_606
D 12:00:02.2000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:02.2000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL
D 12:00:02.2000000 GameState.DebugPrintPower() -     tag=CREATOR_DBID value=103660
D 12:00:02.2000000 GameState.DebugPrintPower() -     tag=ZONE value=HAND
D 12:00:02.2000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value=4
D 12:00:02.2000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=60
D 12:00:02.3000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=61 CardID=HANDBUFF_E
D 12:00:02.3000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:02.3000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=ENCHANTMENT
D 12:00:02.3000000 GameState.DebugPrintPower() -     tag=ATTACHED value=50
D 12:00:02.3000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:02.3000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=61
"""
    pt, game = parse_log_bundle(hand_log)
    opp_hand = extract_opponent_hand(pt, game, 2, db)
    assert [c["entity_id"] for c in opp_hand] == [50, 52, 55, 60]

    # Slot 1: kept in mulligan + handbuff enchantment
    assert opp_hand[0]["kept_in_mulligan"] is True
    assert opp_hand[0]["is_coin"] is False
    assert opp_hand[0]["turns_held"] == 3
    assert opp_hand[0]["enchantments"][0]["name"] == "污手街增益"

    # Slot 2: swapped in mulligan + forged
    assert opp_hand[1]["kept_in_mulligan"] is False
    assert opp_hand[1]["forged"] is True

    # Slot 3: hidden opponent Coin detected!
    assert opp_hand[2]["is_coin"] is True
    assert opp_hand[2]["kept_in_mulligan"] is False
    assert opp_hand[2]["known_card_id"] == "GAME_005"

    # Slot 4: created on Turn 4 by Garrosh's Gift and known as Shield Block
    assert opp_hand[3]["turn_drawn"] == 4
    assert opp_hand[3]["turns_held"] == 0
    assert opp_hand[3]["created_by"] == "加尔鲁什的礼物"
    assert opp_hand[3]["known_card_id"] == "EX1_606"
    assert opp_hand[3]["known_name"] == "盾牌格挡"


def test_analyze_secrets_pools_discover_exclusion_elimination_and_full_board_guard() -> None:
    db = init_card_db("zhCN")

    # 1. Standard vs Wild pool size + WAS_DISCOVER_OPTION graveyard exclusion + Sibling Uniqueness Law
    base_sec_log = (
        _base_match_header(format_type="FT_STANDARD")
        + """\
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=70 CardID=
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CLASS value=MAGE
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=SECRET value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CREATOR value=90
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=SECRET
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=70
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=71 CardID=CORE_EX1_289
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CLASS value=MAGE
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=SECRET value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=WAS_DISCOVER_OPTION value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CREATOR value=90
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=GRAVEYARD
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=71
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=72 CardID=JAIL_315
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CLASS value=MAGE
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=SECRET value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=SECRET
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=72
"""
    )
    pt, game = parse_log_bundle(base_sec_log)
    std_res = analyze_secrets(pt, game, 1, 2, "FT_STANDARD", db)
    wild_res = analyze_secrets(pt, game, 1, 2, "FT_WILD", db)

    sec70_std = next(s for s in std_res if s["entity_id"] == 70)
    sec70_wild = next(s for s in wild_res if s["entity_id"] == 70)
    assert len(sec70_wild["candidates"]) > len(sec70_std["candidates"])
    assert sec70_std["probe_advice"]

    std_cids = {c["card_id"] for c in sec70_std["candidates"]}
    # Ice Barrier (`CORE_EX1_289`) excluded via unchosen WAS_DISCOVER_OPTION,
    # and Arcane Misdirection (`JAIL_315`) excluded via Uniqueness Law with sibling secret 72!
    assert "CORE_EX1_289" not in std_cids
    assert "JAIL_315" not in std_cids
    assert "CORE_EX1_287" in std_cids  # Counterspell still possible before casting a spell

    # 2. Casting a spell on my turn eliminates Counterspell (`CORE_EX1_287`)!
    after_spell_log = (
        base_sec_log
        + """\
D 12:00:02.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=80 CardID=EX1_606
D 12:00:02.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:02.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL
D 12:00:02.0000000 GameState.DebugPrintPower() -     tag=ZONE value=HAND
D 12:00:02.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=80
D 12:00:02.1000000 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=80 EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1
D 12:00:02.1000000 GameState.DebugPrintPower() -     TAG_CHANGE Entity=80 tag=ZONE value=PLAY
D 12:00:02.1000000 GameState.DebugPrintPower() -     TAG_CHANGE Entity=80 tag=ZONE value=GRAVEYARD
D 12:00:02.1000000 GameState.DebugPrintPower() - BLOCK_END
"""
    )
    pt2, game2 = parse_log_bundle(after_spell_log)
    res_after_spell = analyze_secrets(pt2, game2, 1, 2, "FT_STANDARD", db)
    cids_after_spell = {
        c["card_id"] for c in next(s for s in res_after_spell if s["entity_id"] == 70)["candidates"]
    }
    assert "CORE_EX1_287" not in cids_after_spell

    # 3. Full-Board Guard (`opp_board == 7`): playing a minion MUST eliminate Explosive Runes / Objection!,
    #    while preserving Mirror Entity (`EX1_294`) because opponent had 7 minions on board!
    full_board_minions = "".join(
        f"""\
D 12:00:00.5000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID={100 + i} CardID=CS2_182
D 12:00:00.5000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:00.5000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION
D 12:00:00.5000000 GameState.DebugPrintPower() -     tag=HEALTH value=5
D 12:00:00.5000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:00.5000000 GameState.DebugPrintPower() -     tag=ZONE_POSITION value={i + 1}
D 12:00:00.5000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value={100 + i}
"""
        for i in range(7)
    )
    full_board_log = (
        _base_match_header(format_type="FT_WILD")
        + full_board_minions
        + """\
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=150 CardID=
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CLASS value=MAGE
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=SECRET value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=SECRET
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=150
D 12:00:02.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=160 CardID=CS2_182
D 12:00:02.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:02.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION
D 12:00:02.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=5
D 12:00:02.0000000 GameState.DebugPrintPower() -     tag=ZONE value=HAND
D 12:00:02.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=160
D 12:00:02.1000000 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=160 EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1
D 12:00:02.1000000 GameState.DebugPrintPower() -     TAG_CHANGE Entity=160 tag=ZONE value=PLAY
D 12:00:02.1000000 GameState.DebugPrintPower() - BLOCK_END
"""
    )
    pt_fb, game_fb = parse_log_bundle(full_board_log)
    res_fb = analyze_secrets(pt_fb, game_fb, 1, 2, "FT_WILD", db)
    fb_cids = {c["card_id"] for c in res_fb[0]["candidates"]}
    assert "MAW_006" not in fb_cids   # Objection! eliminated
    assert "LOOT_101" not in fb_cids  # Explosive Runes eliminated
    assert "EX1_294" in fb_cids       # Mirror Entity NOT falsely eliminated (opp board was 7/7!)

    # 4. MAW_032 (Tight-Lipped Witness) lock guard + Counterspell WHEN_CAST cancellation cascade guard
    locked_log = (
        _base_match_header(format_type="FT_STANDARD")
        + """\
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=200 CardID=MAW_032
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=200
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=201 CardID=
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CLASS value=MAGE
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=SECRET value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=SECRET
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=201
D 12:00:01.1000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=202 CardID=EX1_606
D 12:00:01.1000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:01.1000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL
D 12:00:01.1000000 GameState.DebugPrintPower() -     tag=ZONE value=HAND
D 12:00:01.1000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=202
D 12:00:01.2000000 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=202 EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1
D 12:00:01.2000000 GameState.DebugPrintPower() -     TAG_CHANGE Entity=202 tag=ZONE value=PLAY
D 12:00:01.2000000 GameState.DebugPrintPower() -     TAG_CHANGE Entity=202 tag=ZONE value=GRAVEYARD
D 12:00:01.2000000 GameState.DebugPrintPower() - BLOCK_END
"""
    )
    pt_lk, game_lk = parse_log_bundle(locked_log)
    res_lk = analyze_secrets(pt_lk, game_lk, 1, 2, "FT_STANDARD", db)
    assert res_lk[0]["is_locked"] is True
    assert "CORE_EX1_287" in {c["card_id"] for c in res_lk[0]["candidates"]}  # Not eliminated while MAW_032 is in play!

    # Counterspell triggers on a spell while Hunter also has a hidden secret (e.g. Pressure Plate):
    # Pressure Plate (`CORE_ULD_152`) MUST NOT be eliminated because Counterspell countered the spell!
    cascade_log = (
        _base_match_header(format_type="FT_STANDARD")
        + """\
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=300 CardID=CS2_182
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=MINION
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=HEALTH value=5
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=PLAY
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=300
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=301 CardID=
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CLASS value=MAGE
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=SECRET value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=SECRET
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=301
D 12:00:01.0000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=302 CardID=
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=2
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=CLASS value=HUNTER
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=SECRET value=1
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ZONE value=SECRET
D 12:00:01.0000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=302
D 12:00:01.1000000 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=303 CardID=EX1_606
D 12:00:01.1000000 GameState.DebugPrintPower() -     tag=CONTROLLER value=1
D 12:00:01.1000000 GameState.DebugPrintPower() -     tag=CARDTYPE value=SPELL
D 12:00:01.1000000 GameState.DebugPrintPower() -     tag=ZONE value=HAND
D 12:00:01.1000000 GameState.DebugPrintPower() -     tag=ENTITY_ID value=303
D 12:00:01.2000000 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=303 EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1
D 12:00:01.2000000 GameState.DebugPrintPower() -     TAG_CHANGE Entity=303 tag=ZONE value=PLAY
D 12:00:01.2000000 GameState.DebugPrintPower() -     BLOCK_START BlockType=TRIGGER Entity=301 EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1 TriggerKeyword=SECRET
D 12:00:01.2000000 GameState.DebugPrintPower() -         SHOW_ENTITY - Updating Entity=301 CardID=CORE_EX1_287
D 12:00:01.2000000 GameState.DebugPrintPower() -             tag=CONTROLLER value=2
D 12:00:01.2000000 GameState.DebugPrintPower() -             tag=CARDTYPE value=SPELL
D 12:00:01.2000000 GameState.DebugPrintPower() -             tag=SECRET value=1
D 12:00:01.2000000 GameState.DebugPrintPower() -             tag=ZONE value=SECRET
D 12:00:01.2000000 GameState.DebugPrintPower() -             tag=ENTITY_ID value=301
D 12:00:01.2000000 GameState.DebugPrintPower() -         TAG_CHANGE Entity=303 tag=CANT_PLAY value=1
D 12:00:01.2000000 GameState.DebugPrintPower() -         TAG_CHANGE Entity=301 tag=ZONE value=GRAVEYARD
D 12:00:01.2000000 GameState.DebugPrintPower() -     BLOCK_END
D 12:00:01.2000000 GameState.DebugPrintPower() -     TAG_CHANGE Entity=303 tag=ZONE value=GRAVEYARD
D 12:00:01.2000000 GameState.DebugPrintPower() - BLOCK_END
"""
    )
    pt_cas, game_cas = parse_log_bundle(cascade_log)
    res_cas = analyze_secrets(pt_cas, game_cas, 1, 2, "FT_STANDARD", db)
    assert len(res_cas) == 1
    assert res_cas[0]["entity_id"] == 302
    assert "CORE_ULD_152" in {c["card_id"] for c in res_cas[0]["candidates"]}


def test_parser_13_upgrades_modular_odyn_cooldown_quests_titans_starships_factions_and_archetype() -> None:
    db = init_card_db("zhCN")

    class Player:
        def __init__(self, eid: int, pid: int, name: str, tags: dict[Any, Any]) -> None:
            self.id = eid
            self.player_id = pid
            self.name = name
            self.tags = tags

    def ent(eid: int, cid: str | None, tags: dict[Any, Any]) -> SimpleNamespace:
        return SimpleNamespace(id=eid, card_id=cid, tags=tags)

    loc_type = getattr(CardType, "LOCATION", 39)
    p1 = Player(
        2,
        1,
        "Me#1",
        {
            GameTag.CONTROLLER: 1,
            GameTag.RESOURCES: 8,
            GameTag.CURRENT_PLAYER: 1,
            GameTag.HERO_ENTITY: 10,
            GameTag.CORPSES: 5,
            GameTag.CORPSES_SPENT_THIS_GAME: 3,
            GameTag.FATIGUE: 2,
            3626: 4,  # IMBUE count
        },
    )
    p2 = Player(
        3,
        2,
        "Opp#2",
        {
            GameTag.CONTROLLER: 2,
            GameTag.RESOURCES: 8,
            GameTag.HERO_ENTITY: 11,
        },
    )

    entities = [
        p1,
        p2,
        # Heroes: P1 has 4 Atk and Windfury weapon -> can_attack & can_attack_face!
        ent(10, "HERO_01", {GameTag.CARDTYPE: CardType.HERO, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.CLASS: CardClass.WARRIOR, GameTag.HEALTH: 30, GameTag.ATK: 4}),
        ent(11, "HERO_09", {GameTag.CARDTYPE: CardType.HERO, GameTag.CONTROLLER: 2, GameTag.ZONE: Zone.PLAY, GameTag.CLASS: CardClass.PRIEST, GameTag.HEALTH: 40}),
        ent(12, "CS2_102_H1", {GameTag.CARDTYPE: CardType.HERO_POWER, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.COST: 2}),
        ent(13, "EX1_567", {GameTag.CARDTYPE: CardType.WEAPON, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.ATK: 2, GameTag.DURABILITY: 8, GameTag.WINDFURY: 1}),
        # Odyn empty-text permanent enchantment TTN_811e attached to Player 1 (id=2)
        ent(14, "TTN_811e", {GameTag.CARDTYPE: CardType.ENCHANTMENT, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.ATTACHED: 2}),
        # Zone.SECRET partition: Questline (`SW_028`) vs true Secret (`CORE_EX1_287`)
        ent(15, "SW_028", {GameTag.CARDTYPE: CardType.SPELL, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.SECRET, GameTag.QUESTLINE: 1, GameTag.QUEST_PROGRESS: 2, GameTag.QUEST_PROGRESS_TOTAL: 3}),
        ent(16, None, {GameTag.CARDTYPE: CardType.SPELL, GameTag.CONTROLLER: 2, GameTag.ZONE: Zone.SECRET, GameTag.SECRET: 1, GameTag.CLASS: CardClass.MAGE}),
        # Zilliax Deluxe 3000 (`TOY_330t11`) with Twin (104949) + Perfect (104951) modules in Hand
        ent(20, "TOY_330t11", {GameTag.CARDTYPE: CardType.MINION, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.HAND, GameTag.ZONE_POSITION: 1, GameTag.COST: 9, GameTag.ATK: 6, GameTag.HEALTH: 5, 471: 104949, 472: 104951}),
        # Protoss faction card (`SC_758` Colossus) + Temporary spell in Hand
        ent(21, "SC_758", {GameTag.CARDTYPE: CardType.MINION, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.HAND, GameTag.ZONE_POSITION: 2, GameTag.COST: 12, GameTag.ATK: 3, GameTag.HEALTH: 4, 3630: 1}),
        # Board: Elise Custom Location (`TLC_100t1`) with EXHAUSTED=1 -> Cooldown + modular description!
        ent(30, "TLC_100t1", {GameTag.CARDTYPE: loc_type, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.ZONE_POSITION: 1, GameTag.HEALTH: 2, GameTag.EXHAUSTED: 1, 471: 117765, 472: 117779}),
        # Board: Titan (`YOG_516`) with 1st ability used -> attack_budget == 0 while abilities remain
        ent(31, "YOG_516", {GameTag.CARDTYPE: CardType.MINION, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.ZONE_POSITION: 2, GameTag.ATK: 7, GameTag.HEALTH: 5, 2772: 1, 3140: 1}),
        # Board: Rush minion played this turn -> attack_budget == 1, rush_restricted == True, can_attack_face == False
        ent(32, "CS2_182", {GameTag.CARDTYPE: CardType.MINION, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.ZONE_POSITION: 3, GameTag.ATK: 4, GameTag.HEALTH: 5, GameTag.RUSH: 1, GameTag.EXHAUSTED: 1, GameTag.ATTACKABLE_BY_RUSH: 1}),
        # Board: Dormant minion with 2 turns left (SCORE_VALUE_1=2, SCORE_VALUE_2=0)
        ent(33, "CS2_182", {GameTag.CARDTYPE: CardType.MINION, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.ZONE_POSITION: 4, GameTag.ATK: 4, GameTag.HEALTH: 5, GameTag.DORMANT: 1}),
        ent(34, "JAIL_850e", {GameTag.CARDTYPE: CardType.ENCHANTMENT, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.ATTACHED: 33, GameTag.DORMANT_AWAKEN_CONDITION_ENCHANT: 1, GameTag.SCORE_VALUE_1: 2, GameTag.SCORE_VALUE_2: 0}),
        # Board: Unlaunched Starship Launchpad (`GDB_100t2`)
        ent(35, "GDB_100t2", {GameTag.CARDTYPE: CardType.MINION, GameTag.CONTROLLER: 1, GameTag.ZONE: Zone.PLAY, GameTag.ZONE_POSITION: 5, GameTag.ATK: 4, GameTag.HEALTH: 6, 3555: 1, 3563: 1}),
        # Graveyard: unplayed WAS_DISCOVER_OPTION=1 card (MUST be excluded) vs played WAS_DISCOVER_OPTION=1 card (`JUST_PLAYED=1`, MUST be kept)
        ent(50, "SC_754", {GameTag.CARDTYPE: CardType.SPELL, GameTag.CONTROLLER: 2, GameTag.ZONE: Zone.GRAVEYARD, GameTag.WAS_DISCOVER_OPTION: 1}),
        ent(51, "SC_758", {GameTag.CARDTYPE: CardType.MINION, GameTag.CONTROLLER: 2, GameTag.ZONE: Zone.GRAVEYARD, GameTag.WAS_DISCOVER_OPTION: 1, GameTag.JUST_PLAYED: 1, GameTag.COST: 12}),
        ent(52, "SC_753", {GameTag.CARDTYPE: CardType.SPELL, GameTag.CONTROLLER: 2, GameTag.ZONE: Zone.GRAVEYARD, GameTag.COST: 2}),
    ]

    game = SimpleNamespace(entities=entities, tags={GameTag.TURN: 9, GameTag.STEP: 10})
    raw_fmt = "D 12:00:00.000 GameState.DebugPrintGame() - FormatType=FT_STANDARD\n"
    assert extract_format_type(raw_fmt) == "FT_STANDARD"

    state = extract_game_state(game, my_player_id=1, db=db, raw_log=raw_fmt)
    assert state["format_type"] == "FT_STANDARD"

    # Hero fields, entity_ids, Odyn TTN_811e aura, Quests vs Secrets
    my_h = state["my_hero"]
    assert my_h["entity_id"] == 10
    assert my_h["hero_power"]["entity_id"] == 12
    assert my_h["weapon"]["entity_id"] == 13
    assert my_h["imbue_count"] == 4
    assert my_h["corpses"] == 5
    assert my_h["corpses_spent"] == 3
    assert my_h["fatigue"] == 2
    assert my_h["can_attack"] is True
    assert my_h["can_attack_face"] is True
    assert any(a["card_id"] == "TTN_811e" and "获得护甲值后获得等量的攻击力" in a["text"] for a in my_h["auras"])
    assert my_h["secrets"] == []
    assert len(my_h["quests"]) == 1
    assert my_h["quests"][0]["progress"] == 2
    assert my_h["quests"][0]["total"] == 3

    opp_h = state["opp_hero"]
    assert opp_h["entity_id"] == 11
    assert opp_h["secret_details"][0]["entity_id"] == 16
    assert opp_h["secret_details"][0]["secret_class"] == "Mage"

    # Zilliax & Protoss/Temporary in Hand
    zilliax_hand = state["my_hand"][0]
    assert zilliax_hand["entity_id"] == 20
    assert "召唤一个本随从的复制" in zilliax_hand["text"]
    assert "圣盾" in zilliax_hand["text"]
    assert "塑造专属于自己" not in zilliax_hand["text"]

    protoss_hand = state["my_hand"][1]
    assert protoss_hand["factions"] == ["星灵"]
    assert protoss_hand["temporary"] is True

    # Board: Elise Custom Location (`Cooldown` via EXHAUSTED=1 + modular text), Titan, Rush, Dormant, Starship
    loc_b, titan_b, rush_b, dorm_b, ship_b = state["my_board"]
    assert loc_b["entity_id"] == 30
    assert "Cooldown" in loc_b["tags"]
    assert "对所有敌人造成1点伤害" in loc_b["text"]
    assert "发现一张法术牌" in loc_b["text"]
    loc_ent = next(e for e in entities if getattr(e, "id", 0) == 30)
    assert card_description(loc_ent, db) == loc_b["text"]

    assert len(titan_b["titan_abilities"]) == 3
    assert titan_b["titan_abilities"][0]["used"] is True
    assert titan_b["titan_abilities"][1]["used"] is False
    assert titan_b["attack_budget"] == 0

    assert rush_b["attack_budget"] == 1
    assert rush_b["rush_restricted"] is True
    assert rush_b["can_attack_face"] is False

    assert dorm_b["dormant_turns_left"] == 2
    assert dorm_b["attack_budget"] == 0

    assert ship_b["is_starship"] is True
    assert ship_b["is_launchpad"] is True
    assert ship_b["launch_cost"] == 5

    # Unplayed WAS_DISCOVER_OPTION (`SC_754`) excluded, played (`SC_758`, `SC_753`) retained -> Protoss Priest archetype!
    opp_rev_ids = {c["card_id"] for c in state["opp_revealed_cards"]}
    assert "SC_754" not in opp_rev_ids
    assert {"SC_758", "SC_753"} <= opp_rev_ids
    assert "星灵牧" in state["opp_archetype"]["archetype"]
    assert state["opp_archetype"]["confidence"] > 0.5

    # Direct archetype classifier check for Odyn Warrior
    odyn_arch = classify_opponent_archetype(
        "Warrior",
        [{"card_id": "TTN_811", "name": "首席管理官奥丁"}, {"card_id": "YOG_502", "name": "清理污染"}],
        format_type="FT_WILD",
        opp_max_hp=40,
    )
    assert "奥丁" in odyn_arch["archetype"]
    assert odyn_arch["confidence"] >= 0.8


@pytest.mark.skipif(not LOCAL_HS_LOGS.is_dir(), reason="Local Hearthstone Logs directory not present")
def test_local_hearthstone_logs_real_2026_integration() -> None:
    db = init_card_db("zhCN")
    resolved = resolve_session_logs(str(LOCAL_HS_LOGS), allow_old=True)
    assert resolved["power_log"], "Expected at least one Power.log or Power_old.log in local Hearthstone Logs"

    raw_power = Path(resolved["power_log"]).read_text(encoding="utf-8", errors="replace")
    pt, game = parse_log_bundle(raw_power)
    assert pt is not None and game is not None

    state = extract_game_state(game, None, db, raw_log=raw_power, packet_tree=pt)
    assert state["turn"] >= 1
    assert state["format_type"].startswith("FT_")
    assert state["animation_sync"]["gs_state_ops"] == state["animation_sync"]["ptl_state_ops"]
    assert state["animation_sync"]["open_tasklists"] == []

    if resolved["loading_screen_log"]:
        ls_raw = Path(resolved["loading_screen_log"]).read_text(encoding="utf-8", errors="replace")
        scene = parse_loading_screen_log(ls_raw)
        assert scene.mode != "INVALID"
