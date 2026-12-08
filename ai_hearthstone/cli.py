"""Command-line interface for AI-Hearthstone (Coach, Human-Like Autoplay, Tactical Overlay & Benchmark)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from .card_db import init_card_db
from .config import load_config
from .console import CYAN, GREEN, RED, YELLOW, configure_console, cprint
from .deck import (
    DeckInfo,
    decode_deckstring,
    is_deckstring,
    list_decks_from_log,
    resolve_decks_log,
)
from .formatter import (
    build_mulligan_prompt,
    build_turn_prompt,
    format_game_state,
    format_mulligan_state,
)
from .llm import AICoach
from .parser import extract_game_state, parse_log_bundle
from .playbook import DeckPlaybook, PlaybookStore
from .solver import analyze_tactics
from .watcher import MatchCoachSession, tail_and_watch


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ai-hearthstone",
        description="Grandmaster Hearthstone real-time coach, tactical solver, desktop HUD, and human-like autoplay agent.",
    )
    parser.add_argument(
        "--analyze",
        metavar="LOG_PATH",
        help="Analyze an existing Power.log file offline and print its latest game state + tactical calculation.",
    )
    parser.add_argument(
        "--ask",
        action="store_true",
        help="When used with --analyze, also query the AI coach for advice.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Watch live Power.log (or import deck) without calling the LLM API.",
    )
    parser.add_argument(
        "--autoplay",
        action="store_true",
        help="Enable autonomous human-like gameplay (F12 / Pause or moving mouse pauses immediately).",
    )
    parser.add_argument(
        "--heuristic-only",
        action="store_true",
        help="Use the local deterministic lethal solver + Grandmaster heuristic brain without LLM API calls.",
    )
    parser.add_argument(
        "--simulate-input",
        action="store_true",
        help="Simulate human mouse trajectories and actions in --autoplay without moving the real cursor.",
    )
    parser.add_argument(
        "--overlay",
        action="store_true",
        help="Launch the transparent topmost Windows tactical overlay HUD (F9 to toggle visibility).",
    )
    parser.add_argument(
        "--auto-queue",
        action="store_true",
        help="In --autoplay mode, click through post-game screens and queue the next Ranked match automatically.",
    )
    parser.add_argument(
        "--speed",
        type=float,
        default=None,
        help="Human mouse & thinking speed multiplier (default 1.0; higher = faster, lower = slower).",
    )
    parser.add_argument(
        "--benchmark",
        nargs="?",
        const="__DEFAULT__",
        default=None,
        metavar="LOGS_PATH",
        help="Replay historical Power.log(s) and audit parse stability, server action legality, and solver latency.",
    )
    parser.add_argument(
        "--benchmark-json",
        metavar="OUT_JSON",
        default=None,
        help="Optional output file path to save structured JSON results from --benchmark.",
    )
    parser.add_argument(
        "--sync-all-decks",
        action="store_true",
        help="Scan all decks in Hearthstone's Decks.log and pre-create/update local Markdown playbooks.",
    )
    parser.add_argument(
        "--deck",
        metavar="DECK",
        default=None,
        help="Specify active deck by deckstring, deck ID, local playbook name, or .md file path.",
    )
    parser.add_argument(
        "--decks",
        action="store_true",
        help="List all locally stored deck playbooks and decks detected in Hearthstone's Decks.log.",
    )
    parser.add_argument(
        "--import-deck",
        metavar="DECK_OR_NAME",
        default=None,
        help="Import a deck (deckstring, clipboard text, or deck name/ID from Decks.log) and generate its local playbook.",
    )
    parser.add_argument(
        "--reanalyze",
        action="store_true",
        help="When used with --import-deck or --sync-all-decks, force re-analyzing existing deck playbooks with AI.",
    )
    parser.add_argument(
        "--add-note",
        nargs=2,
        metavar=("DECK_QUERY", "NOTE"),
        default=None,
        help="Append a manual strategy/matchup experience note to a local deck playbook.",
    )
    parser.add_argument(
        "--no-reflect",
        action="store_true",
        help="Disable automatic post-match AI reflection and playbook updates.",
    )
    parser.add_argument(
        "--player-id",
        type=int,
        default=None,
        help="Override local player ID (1 or 2). Defaults to auto-detection.",
    )
    parser.add_argument(
        "--locale",
        default=None,
        help="Card database locale (e.g. zhCN, enUS). Overrides config.json.",
    )
    parser.add_argument(
        "--with-card-text",
        action="store_true",
        help="Include card descriptions for hand, board, hero power, weapon, auras, and revealed cards.",
    )
    parser.add_argument(
        "--no-card-text",
        action="store_true",
        help="Omit card descriptions in snapshots for compact/low-token output.",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Path to custom config.json file.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable verbose debug logging.",
    )
    return parser


def resolve_deck_argument(
    spec: str,
    store: PlaybookStore,
    cfg: dict[str, Any],
    db: dict[str, Any],
) -> tuple[DeckInfo | None, DeckPlaybook | None]:
    """Resolve a user-provided `--deck` or `--import-deck` argument."""
    if is_deckstring(spec):
        deck = decode_deckstring(spec, db=db)
        pb = store.find(deck)
        return deck, pb

    pb = store.find_by_query(spec)
    if pb is not None:
        deck = None
        if pb.deck_code:
            try:
                deck = decode_deckstring(pb.deck_code, db=db, name=pb.name, deck_id=pb.deck_id)
            except Exception:
                deck = None
        return deck, pb

    decks_log = resolve_decks_log(cfg.get("power_log_path", ""), cfg.get("_logs_dir", ""))
    if decks_log:
        q_lower = spec.strip().lower()
        for candidate in list_decks_from_log(decks_log, db):
            if (
                candidate.deck_id == spec.strip()
                or candidate.name == spec.strip()
                or q_lower in candidate.name.lower()
            ):
                return candidate, store.find(candidate)

    return None, None


def cmd_list_decks(cfg: dict[str, Any], db: dict[str, Any], store: PlaybookStore) -> int:
    playbooks = store.list_all()
    cprint(f"\n=== 本地套牌档案库 ({store.decks_dir}) ===", CYAN, bold=True)
    if not playbooks:
        cprint("  (暂无本地套牌档案。运行 live 监听、--sync-all-decks 或 --import-deck 导入套牌)", YELLOW)
    else:
        for i, pb in enumerate(playbooks, 1):
            arch = f" [{pb.archetype}]" if pb.archetype else ""
            status = "已分析" if pb.is_analyzed else "仅卡表"
            id_part = f"ID:{pb.deck_id}" if pb.deck_id else f"Hash:{pb.deck_hash}"
            cprint(
                f"  {i}. {pb.name}{arch} ({pb.hero_class} / {pb.format_name}) "
                f"| {pb.wins}W-{pb.losses}L | {status} | {id_part}",
                GREEN if pb.is_analyzed else YELLOW,
            )
            if pb.file_path:
                cprint(f"     文件: {pb.file_path}", CYAN)

    decks_log = resolve_decks_log(cfg.get("power_log_path", ""), cfg.get("_logs_dir", ""))
    if decks_log:
        log_decks = list_decks_from_log(decks_log, db)
        if log_decks:
            cprint(f"\n=== Hearthstone Decks.log 中识别到的套牌 ({len(log_decks)} 套) ===", CYAN, bold=True)
            for i, d in enumerate(log_decks, 1):
                stored = store.find(d)
                tag = "已建档" if (stored and stored.is_analyzed) else "未分析"
                cprint(
                    f"  {i}. {d.name} ({d.hero_class}, {d.format_name}, {d.total_cards}张) "
                    f"[ID: {d.deck_id or '-'}] [{tag}]",
                    CYAN,
                )
    cprint("", CYAN)
    return 0


def cmd_sync_all_decks(
    cfg: dict[str, Any],
    db: dict[str, Any],
    store: PlaybookStore,
    *,
    dry_run: bool = True,
    reanalyze: bool = False,
) -> int:
    decks_log = resolve_decks_log(cfg.get("power_log_path", ""), cfg.get("_logs_dir", ""))
    if not decks_log:
        cprint("[ERROR] 未找到 Hearthstone Decks.log，请检查 POWER_LOG_PATH。", RED)
        return 1
    decks = list_decks_from_log(decks_log, db)
    if not decks:
        cprint("[WARN] Decks.log 中未解析到套牌。", YELLOW)
        return 0

    coach = None if dry_run else AICoach(cfg)
    session = MatchCoachSession(store=store, db=db, coach=coach, auto_reflect=False)
    cprint(f"[*] 正在同步 Decks.log 中的 {len(decks)} 套卡组至 {store.decks_dir} ...", CYAN, bold=True)
    for d in decks:
        session.prepare_deck(d, force_reanalyze=reanalyze)
    cprint(f"[*] 已完成 {len(decks)} 套套牌档案同步！", GREEN, bold=True)
    return 0


def cmd_import_deck(
    spec: str,
    cfg: dict[str, Any],
    db: dict[str, Any],
    store: PlaybookStore,
    dry_run: bool = False,
    reanalyze: bool = False,
) -> int:
    deck, _ = resolve_deck_argument(spec, store, cfg, db)
    if deck is None:
        cprint(f"[ERROR] 无法识别套牌: {spec}（请提供炉石卡组代码，或 Decks.log 中的卡组名/ID）", RED)
        return 1

    coach = None if dry_run else AICoach(cfg)
    session = MatchCoachSession(
        store=store,
        db=db,
        coach=coach,
        auto_reflect=False,
    )
    pb = session.prepare_deck(deck, force_reanalyze=reanalyze)
    cprint(f"\n=== 套牌档案预览: {pb.name} ===", GREEN, bold=True)
    if pb.archetype:
        cprint(f"形态定位: {pb.archetype}", GREEN)
    if pb.core_strategy:
        cprint("\n【核心玩法与致胜思路】", CYAN, bold=True)
        cprint(pb.core_strategy, CYAN)
    if pb.mulligan_guide:
        cprint("\n【通用留牌指南】", CYAN, bold=True)
        cprint(pb.mulligan_guide, CYAN)
    if pb.file_path:
        cprint(f"\n[*] 本地档案路径（可直接编辑微调）: {pb.file_path}\n", GREEN)
    return 0


def cmd_add_note(store: PlaybookStore, deck_query: str, note: str) -> int:
    pb = store.find_by_query(deck_query)
    if pb is None:
        cprint(f"[ERROR] 未找到匹配的本地套牌档案: {deck_query}（可先运行 --decks 查看）", RED)
        return 1
    pb.add_lesson(note, prefix="手动笔记")
    saved = store.save(pb)
    cprint(f"[*] 已将笔记沉淀至「{pb.name}」: {saved}", GREEN)
    return 0


def analyze_log_file(
    log_path: str,
    cfg: dict[str, Any],
    db: dict[str, Any],
    store: PlaybookStore,
    ask_ai: bool = False,
    include_card_text: bool = False,
    deck_spec: str | None = None,
) -> int:
    path = Path(log_path)
    if not path.is_file():
        cprint(f"[ERROR] Log file not found: {log_path}", RED)
        return 1

    deck: DeckInfo | None = None
    playbook: DeckPlaybook | None = None
    if deck_spec:
        deck, playbook = resolve_deck_argument(deck_spec, store, cfg, db)
        if deck is None and playbook is None:
            cprint(f"[WARN] 未找到指定套牌: {deck_spec}，将继续仅按局面分析。", YELLOW)

    cprint(f"[*] Parsing log: {path}", CYAN)
    content = path.read_text(encoding="utf-8", errors="replace")
    packet_tree, game = parse_log_bundle(content)
    if game is None:
        cprint("[ERROR] No valid Hearthstone game found in log.", RED)
        return 1

    state = extract_game_state(
        game,
        cfg.get("my_player_id"),
        db,
        raw_log=content,
        packet_tree=packet_tree,
    )
    if state.get("phase") == "mulligan":
        snapshot = format_mulligan_state(
            state,
            include_card_text=include_card_text,
            deck_info=deck,
            playbook=playbook,
        )
        tactical_block = ""
    else:
        snapshot = format_game_state(
            state,
            include_card_text=include_card_text,
            deck_info=deck,
            playbook=playbook,
        )
        tactical = analyze_tactics(state)
        tactical_block = tactical.to_prompt_block()

    cprint(snapshot, CYAN)
    if tactical_block:
        cprint("\n=== 确定性战术精算 ===", YELLOW, bold=True)
        cprint(tactical_block, YELLOW)

    if ask_ai:
        coach = AICoach(cfg)
        if deck is not None and (playbook is None or not playbook.is_analyzed):
            session = MatchCoachSession(store=store, db=db, coach=coach, auto_reflect=False)
            playbook = session.prepare_deck(deck)

        cprint("\n[*] Asking AI coach...", GREEN)
        if state.get("phase") == "mulligan":
            prompt = build_mulligan_prompt(
                state,
                playbook=playbook,
                deck_info=deck,
                include_card_text=include_card_text,
            )
            advice, _ = coach.ask_mulligan_and_plan(
                prompt,
                system_prompt=cfg.get("mulligan_system_prompt"),
            )
            title = "AI Coach (开局思路 & 换牌)"
        else:
            prompt = build_turn_prompt(
                state,
                playbook=playbook,
                deck_info=deck,
                include_card_text=include_card_text,
                tactical_block=tactical_block,
            )
            advice = coach.ask(prompt)
            title = "AI Coach"

        bar = "─" * max(4, 44 - len(title))
        cprint(f"\n┌─── {title} {bar}┐", GREEN, bold=True)
        for line in advice.splitlines():
            cprint(f"│  {line}", GREEN)
        cprint("└────────────────────────────────────────────────┘\n", GREEN, bold=True)

    return 0


def main(argv: list[str] | None = None) -> int:
    configure_console()
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)

    if args.player_id is not None:
        cfg["my_player_id"] = args.player_id
    if args.locale:
        cfg["card_locale"] = args.locale
    if args.debug:
        cfg["debug"] = True
    if args.with_card_text:
        cfg["include_card_text"] = True
    if args.no_card_text:
        cfg["include_card_text"] = False
    if args.no_reflect:
        cfg["auto_reflect"] = False
    if args.speed is not None:
        cfg["autoplay_speed"] = max(0.25, float(args.speed))
    if args.overlay:
        cfg["overlay_enabled"] = True
    if args.auto_queue:
        cfg["auto_queue_next"] = True
    if args.autoplay:
        cfg["mode"] = "autoplay"

    store = PlaybookStore(cfg["decks_dir"])

    if args.add_note:
        return cmd_add_note(store, args.add_note[0], args.add_note[1])

    locale = cfg.get("card_locale", "zhCN")
    cprint(f"[*] Loading Hearthstone card database ({locale})...", CYAN)
    db = init_card_db(locale=locale)
    cprint(f"    Loaded {len(db)} cards.\n", CYAN)

    if args.decks:
        return cmd_list_decks(cfg, db, store)

    if args.sync_all_decks:
        return cmd_sync_all_decks(
            cfg,
            db,
            store,
            dry_run=args.dry_run or not args.reanalyze,
            reanalyze=args.reanalyze,
        )

    if args.benchmark is not None:
        from .benchmark import run_benchmark_cli

        target = "" if args.benchmark == "__DEFAULT__" else args.benchmark
        return run_benchmark_cli(target, cfg=cfg, db=db, json_out=args.benchmark_json)

    if args.import_deck:
        return cmd_import_deck(
            args.import_deck,
            cfg=cfg,
            db=db,
            store=store,
            dry_run=args.dry_run,
            reanalyze=args.reanalyze,
        )

    if args.analyze:
        return analyze_log_file(
            args.analyze,
            cfg=cfg,
            db=db,
            store=store,
            ask_ai=args.ask,
            include_card_text=bool(cfg.get("include_card_text", True)),
            deck_spec=args.deck,
        )

    forced_deck: DeckInfo | None = None
    forced_playbook: DeckPlaybook | None = None
    if args.deck:
        forced_deck, forced_playbook = resolve_deck_argument(args.deck, store, cfg, db)
        if forced_deck is None and forced_playbook is None:
            cprint(f"[ERROR] 未找到指定套牌: {args.deck}", RED)
            return 1

    tail_and_watch(
        cfg,
        db,
        dry_run=args.dry_run,
        forced_deck=forced_deck,
        forced_playbook=forced_playbook,
        mode=str(cfg.get("mode", "coach")),
        heuristic_only=bool(args.heuristic_only),
        simulate_input=bool(args.simulate_input),
        overlay_enabled=bool(cfg.get("overlay_enabled", False)),
        auto_queue_next=bool(cfg.get("auto_queue_next", False)),
    )
    return 0
