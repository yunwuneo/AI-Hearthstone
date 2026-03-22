"""
AI-Hearthstone Phase 1/2/3
"""
import io, json, os, sys, time
from dotenv import load_dotenv
from openai import OpenAI
from hslog import LogParser
from hslog.export import EntityTreeExporter
from hearthstone.enums import GameTag, Zone, CardType, CardClass
from hearthstone.cardxml import load as _load_cardxml

# ANSI colours
RESET="\033[0m"; BOLD="\033[1m"; CYAN="\033[96m"
YELLOW="\033[93m"; GREEN="\033[92m"; RED="\033[91m"

def cprint(text, colour=RESET, bold=False):
    print(f"{BOLD if bold else ''}{colour}{text}{RESET}", flush=True)

# ── Config ────────────────────────────────────────────────────────────────────
def resolve_power_log(logs_dir: str) -> str:
    """
    Given the Hearthstone Logs root directory, find the Power.log inside the
    most-recently-modified timestamped sub-folder.

    Folder layout (example):
        Logs/
          Hearthstone_2025-03-22_13-00-00/
            Power.log
          Hearthstone_2025-03-22_14-05-00/   ← newest → use this one
            Power.log

    If Power.log exists directly at logs_dir level, return it as-is.
    """
    # Direct hit – user pointed straight at the file
    if os.path.isfile(logs_dir):
        return logs_dir

    # Direct hit – Power.log sits at the Logs root
    direct = os.path.join(logs_dir, "Power.log")
    if os.path.isfile(direct):
        return direct

    # Find all sub-directories and pick the newest one that contains Power.log
    try:
        subdirs = [
            os.path.join(logs_dir, d)
            for d in os.listdir(logs_dir)
            if os.path.isdir(os.path.join(logs_dir, d))
        ]
    except FileNotFoundError:
        return ""

    # Filter to only those that actually contain Power.log
    candidates = [
        d for d in subdirs
        if os.path.isfile(os.path.join(d, "Power.log"))
    ]

    if not candidates:
        return ""

    # Sort by folder modification time descending; pick the newest
    candidates.sort(key=lambda d: os.path.getmtime(d), reverse=True)
    return os.path.join(candidates[0], "Power.log")


def load_config():
    load_dotenv()
    cfg_path = os.path.join(os.path.dirname(__file__), "config.json")
    with open(cfg_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    logs_dir = os.environ.get("POWER_LOG_PATH", "")
    cfg["power_log_path"] = resolve_power_log(logs_dir)
    cfg["_logs_dir"]      = logs_dir   # kept for dynamic re-resolution
    cfg["openai_api_key"] = os.environ.get("OPENAI_API_KEY", "")
    return cfg

# ── Card DB ───────────────────────────────────────────────────────────────────
import threading

_card_db_cache = None
_db_load_event = threading.Event()
_db_thread = None

def _load_db_thread_func():
    global _card_db_cache
    try:
        cprint("    [background] Loading cardxml...", CYAN)
        db, _ = _load_cardxml()
        _card_db_cache = db
        cprint(f"    [background] Loaded {len(db)} cards", GREEN)
    except Exception as e:
        cprint(f"    [ERROR] Failed to load cardxml: {e}", RED)
        _card_db_cache = {}
    finally:
        _db_load_event.set()

def init_card_db(wait=True):
    """Load card DB. If wait=True, blocks until DB is fully loaded."""
    global _card_db_cache, _db_thread
    if _card_db_cache is not None:
        return _card_db_cache
    
    # Start background thread if not already running
    if not _db_load_event.is_set():
        if _db_thread is None or not _db_thread.is_alive():
            _db_thread = threading.Thread(target=_load_db_thread_func, daemon=True)
            _db_thread.start()
    
    if wait:
        cprint("    Waiting for card database to load...", CYAN)
        _db_load_event.wait(timeout=60)  # Max 60 second wait
        if _card_db_cache is None:
            cprint("    WARNING: Card DB failed to load, using empty dict", YELLOW)
            _card_db_cache = {}
    
    return _card_db_cache if _card_db_cache else {}

# ── Helpers ───────────────────────────────────────────────────────────────────
def get_tag(entity, tag, default=0):
    return entity.tags.get(tag, default)

def card_name(entity, db):
    cid = entity.card_id
    if cid and cid in db:
        return db[cid].name
    return cid or "Unknown"

def hero_class_name(entity, db):
    cls = get_tag(entity, GameTag.CLASS)
    if cls:
        try: return CardClass(cls).name.capitalize()
        except ValueError: pass
    cid = entity.card_id
    if cid and cid in db:
        try: return CardClass(db[cid].card_class).name.capitalize()
        except (ValueError, AttributeError): pass
    return "Unknown"

def is_minion(entity):
    return get_tag(entity, GameTag.CARDTYPE) == CardType.MINION

# ── Parse log content (string) ────────────────────────────────────────────────
def parse_log_content(content: str):
    """Parse raw log text and return Game object, or None on failure."""
    try:
        parser = LogParser()
        parser.read(io.StringIO(content))
        if not parser.games:
            return None
        return EntityTreeExporter(parser.games[0]).export().game
    except Exception:
        return None

# ── Extract game state ────────────────────────────────────────────────────────
SPECIAL_TAGS = {
    GameTag.TAUNT: "Taunt", GameTag.DIVINE_SHIELD: "Divine Shield",
    GameTag.STEALTH: "Stealth", GameTag.POISONOUS: "Poisonous",
    GameTag.WINDFURY: "Windfury", GameTag.CHARGE: "Charge",
    GameTag.LIFESTEAL: "Lifesteal", GameTag.FROZEN: "Frozen",
    GameTag.SILENCED: "Silenced", GameTag.EXHAUSTED: "Exhausted",
}

def extract_game_state(game, my_player_id: int, db: dict) -> dict:
    players = [e for e in game.entities if type(e).__name__ == "Player"]
    if len(players) < 2:
        raise ValueError("Need 2 players")

    my_pl  = next((p for p in players if p.player_id == my_player_id), players[0])
    opp_pl = next(p for p in players if p is not my_pl)

    my_id  = my_pl.player_id
    opp_id = opp_pl.player_id

    turn = get_tag(game, GameTag.TURN)

    def find_hero(pid):
        for e in game.entities:
            if (get_tag(e, GameTag.CARDTYPE) == CardType.HERO
                    and get_tag(e, GameTag.CONTROLLER) == pid
                    and get_tag(e, GameTag.ZONE) == Zone.PLAY):
                return e
        return None

    mh = find_hero(my_id)
    oh = find_hero(opp_id)

    def hinfo(hero, pl):
        if hero is None:
            return {"name": "Unknown", "hp": "?", "armor": 0, "mana": 0, "max_mana": 0}
        res  = get_tag(pl, GameTag.RESOURCES)
        used = get_tag(pl, GameTag.RESOURCES_USED)
        return {
            "name": hero_class_name(hero, db),
            "hp":   get_tag(hero, GameTag.HEALTH) - get_tag(hero, GameTag.DAMAGE),
            "armor": get_tag(hero, GameTag.ARMOR),
            "mana": res - used, "max_mana": res,
        }

    my_hero_info  = hinfo(mh, my_pl)
    opp_hero_info = hinfo(oh, opp_pl)

    # Hand
    my_hand = []
    for e in game.entities:
        if get_tag(e, GameTag.CONTROLLER) == my_id and get_tag(e, GameTag.ZONE) == Zone.HAND:
            ct = get_tag(e, GameTag.CARDTYPE)
            my_hand.append({
                "name": card_name(e, db), "cost": get_tag(e, GameTag.COST),
                "atk": get_tag(e, GameTag.ATK) if ct in (CardType.MINION, CardType.WEAPON) else None,
                "hp":  get_tag(e, GameTag.HEALTH) if ct in (CardType.MINION, CardType.WEAPON) else None,
                "type": CardType(ct).name.capitalize() if ct else "Unknown",
                "zone_pos": get_tag(e, GameTag.ZONE_POSITION),
            })
    my_hand.sort(key=lambda c: c["zone_pos"])

    # Board
    def board(pid):
        mins = []
        for e in game.entities:
            if (get_tag(e, GameTag.CONTROLLER) == pid
                    and get_tag(e, GameTag.ZONE) == Zone.PLAY
                    and is_minion(e)):
                mins.append({
                    "name": card_name(e, db),
                    "atk": get_tag(e, GameTag.ATK),
                    "hp":  get_tag(e, GameTag.HEALTH) - get_tag(e, GameTag.DAMAGE),
                    "tags": [lbl for gt, lbl in SPECIAL_TAGS.items() if get_tag(e, gt)],
                    "zone_pos": get_tag(e, GameTag.ZONE_POSITION),
                })
        mins.sort(key=lambda m: m["zone_pos"])
        return mins

    return {
        "turn": turn, "my_player": my_pl.name, "opp_player": opp_pl.name,
        "my_hero": my_hero_info, "opp_hero": opp_hero_info,
        "my_hand": my_hand, "my_board": board(my_id), "opp_board": board(opp_id),
    }

# ── Format prompt ─────────────────────────────────────────────────────────────
def format_game_state(s: dict) -> str:
    L = ["=" * 60, "[Game State Snapshot]", "=" * 60, f"Turn: {s['turn']}", ""]
    mh, oh = s["my_hero"], s["opp_hero"]
    L.append(f"My Hero ({mh['name']}): {mh['hp']} HP"
             + (f" | {mh['armor']} Armor" if mh["armor"] else "")
             + f" | {mh['mana']}/{mh['max_mana']} Mana  [{s['my_player']}]")
    L.append(f"Opponent Hero ({oh['name']}): {oh['hp']} HP"
             + (f" | {oh['armor']} Armor" if oh["armor"] else "")
             + f"  [{s['opp_player']}]")
    L.append("")
    L.append("- My Hand:")
    for i, c in enumerate(s["my_hand"], 1):
        parts = [f"{c['cost']} Mana"]
        if c["atk"] is not None: parts.append(f"{c['atk']}/{c['hp']}")
        L.append(f"  {i}. {c['name']} ({', '.join(parts)}) [{c['type']}]")
    if not s["my_hand"]: L.append("  (empty)")
    L.append("")
    L.append("- My Board:")
    for i, m in enumerate(s["my_board"], 1):
        t = f" [{', '.join(m['tags'])}]" if m["tags"] else ""
        L.append(f"  {i}. {m['name']} ({m['atk']}/{m['hp']}){t}")
    if not s["my_board"]: L.append("  (empty)")
    L.append("")
    L.append("- Opponent Board:")
    for i, m in enumerate(s["opp_board"], 1):
        t = f" [{', '.join(m['tags'])}]" if m["tags"] else ""
        L.append(f"  {i}. {m['name']} ({m['atk']}/{m['hp']}){t}")
    if not s["opp_board"]: L.append("  (empty)")
    L.append("")
    L.append("=" * 60)
    return "\n".join(L)

# ── OpenAI advice ─────────────────────────────────────────────────────────────
def ask_llm(prompt_text: str, cfg: dict) -> str:
    client = OpenAI(
        api_key=cfg["openai_api_key"],
        base_url=cfg.get("openai_base_url", "https://api.openai.com/v1"),
    )
    resp = client.chat.completions.create(
        model=cfg["openai_model"],
        messages=[
            {"role": "system", "content": cfg["system_prompt"]},
            {"role": "user",   "content": prompt_text},
        ],
    )
    return resp.choices[0].message.content.strip()

# ── Tail loop (Phase 2) ───────────────────────────────────────────────────────
def detect_my_player_id(game) -> int:
    """
    Heuristic: player 1 is usually the local player (goes first on odd turns).
    We use player_id=1 as default 'me'. The user can override via .env MY_PLAYER_ID.
    """
    pid = int(os.environ.get("MY_PLAYER_ID", "1"))
    return pid

def tail_and_watch(cfg: dict, db: dict):
    poll      = float(cfg.get("poll_interval_seconds", 1.0))
    logs_dir  = cfg.get("_logs_dir", "")

    # ── Resolve the actual Power.log path (may need to wait for Hearthstone to start) ──
    def get_log_path() -> str:
        return resolve_power_log(logs_dir)

    log_path = get_log_path()
    if not log_path:
        cprint(f"[*] Power.log not found yet under: {logs_dir}", YELLOW)
        cprint("    Waiting for Hearthstone to create a new session…\n", YELLOW)
        while not log_path:
            time.sleep(poll)
            log_path = get_log_path()
        cprint(f"[*] Found Power.log: {log_path}\n", GREEN)

    cprint(f"[*] Watching: {log_path}", CYAN, bold=True)
    cprint(f"    Poll interval: {poll}s  |  Model: {cfg['openai_model']}", CYAN)
    cprint("    Waiting for your turn…\n", CYAN)

    accumulated = ""
    last_turn   = -1
    last_my_turn_triggered = -1
    current_log_path = log_path

    with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
        # Start from end of file so we only watch new game events
        fh.seek(0, 2)

        while True:
            # ── Detect if a new session folder appeared (new game launched) ──
            latest = get_log_path()
            if latest and latest != current_log_path:
                cprint(f"\n[*] New session detected: {latest}", YELLOW, bold=True)
                current_log_path = latest
                accumulated = ""
                last_turn = -1
                last_my_turn_triggered = -1
                fh.close() if not fh.closed else None
                fh = open(latest, "r", encoding="utf-8", errors="replace")
                fh.seek(0, 2)
                cprint("    Switched to new Power.log. Waiting for your turn…\n", CYAN)

            new_data = fh.read()
            if new_data:
                accumulated += new_data

                # Quick check: only parse when meaningful turn data appears
                if "tag=TURN" in new_data or "CURRENT_PLAYER" in new_data:
                    game = parse_log_content(accumulated)
                    if game is None:
                        time.sleep(poll)
                        continue

                    current_turn = get_tag(game, GameTag.TURN)

                    # Determine current player
                    my_pid = detect_my_player_id(game)
                    players = [e for e in game.entities if type(e).__name__ == "Player"]
                    if not players:
                        time.sleep(poll)
                        continue

                    my_pl = next((p for p in players if p.player_id == my_pid), None)
                    if my_pl is None:
                        cprint(f"[DEBUG] Player {my_pid} not found. Available: {[p.player_id for p in players]}", YELLOW)
                        time.sleep(poll)
                        continue

                    is_my_turn = bool(get_tag(my_pl, GameTag.CURRENT_PLAYER))
                    cprint(f"[DEBUG] Turn={current_turn}, My_PID={my_pid}, Is_My_Turn={is_my_turn}, Last_Turn={last_turn}", YELLOW)

                    # Trigger when turn increments AND it is my turn
                    if (current_turn != last_turn
                            and is_my_turn
                            and current_turn != last_my_turn_triggered):
                        last_turn = current_turn
                        last_my_turn_triggered = current_turn

                        cprint(f"\n{'='*60}", YELLOW, bold=True)
                        cprint(f"  🎮  Turn {current_turn} — YOUR TURN", YELLOW, bold=True)
                        cprint(f"{'='*60}\n", YELLOW, bold=True)

                        try:
                            state  = extract_game_state(game, my_pid, db)
                            prompt = format_game_state(state)
                            cprint(prompt, CYAN)

                            cprint("\n[*] Asking AI coach…", GREEN)
                            advice = ask_llm(prompt, cfg)
                            cprint("\n┌─── AI Coach ───────────────────────────────────┐", GREEN, bold=True)
                            for line in advice.splitlines():
                                cprint(f"│  {line}", GREEN)
                            cprint("└────────────────────────────────────────────────┘\n", GREEN, bold=True)
                        except Exception as exc:
                            cprint(f"[WARN] Error during analysis: {exc}", RED)

                    elif current_turn != last_turn:
                        last_turn = current_turn

            time.sleep(poll)

# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    cfg = load_config()

    cprint("[*] Loading Hearthstone card database…", CYAN)
    db = init_card_db()
    cprint(f"    Loaded {len(db)} cards.\n", CYAN)

    tail_and_watch(cfg, db)

if __name__ == "__main__":
    main()
