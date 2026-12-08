"""Hearthstone card database loader with locale support, fast disk cache, and dbf/secret indexing."""

from __future__ import annotations

from dataclasses import dataclass
import importlib.metadata
from pathlib import Path
import pickle
import threading
from typing import Any

from hearthstone.cardxml import load as _load_cardxml
from hearthstone.enums import GameTag

from .console import CYAN, GREEN, RED, YELLOW, cprint

CACHE_SCHEMA_VERSION = 2
CACHE_DIR = Path(__file__).resolve().parent.parent / ".cache"


@dataclass(slots=True)
class CachedCard:
    """Compact, picklable representation of a Hearthstone CardXML entry."""

    id: str
    dbf_id: int
    name: str
    description: str
    cost: int
    atk: int
    health: int
    durability: int
    type: int
    card_class: int
    card_set: int
    collectible: bool
    race: int
    races: tuple[int, ...]
    spell_school: int
    tags: dict[int, int]


_card_db_cache: dict[str, dict[str, Any]] = {}
_dbf_db_cache: dict[int, dict[int, Any]] = {}
_db_locks: dict[str, threading.Lock] = {}
_global_lock = threading.Lock()


def _hs_data_version() -> str:
    for pkg in ("hearthstone_data", "hearthstone"):
        try:
            return importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            continue
    return "unknown"


def _cache_path_for(locale: str) -> Path:
    ver = _hs_data_version().replace(".", "_")
    return CACHE_DIR / f"card_db_v{CACHE_SCHEMA_VERSION}_{ver}_{locale}.pkl"


def _to_cached_card(card: Any) -> CachedCard:
    raw_tags = getattr(card, "tags", None) or {}
    compact_tags: dict[int, int] = {}
    for k, v in raw_tags.items():
        if isinstance(v, int):
            compact_tags[int(k)] = int(v)
    raw_races = getattr(card, "races", None) or ()
    return CachedCard(
        id=str(getattr(card, "id", "") or ""),
        dbf_id=int(getattr(card, "dbf_id", 0) or 0),
        name=str(getattr(card, "name", "") or ""),
        description=str(getattr(card, "description", "") or ""),
        cost=int(getattr(card, "cost", 0) or 0),
        atk=int(getattr(card, "atk", 0) or 0),
        health=int(getattr(card, "health", 0) or 0),
        durability=int(getattr(card, "durability", 0) or 0),
        type=int(getattr(card, "type", 0) or 0),
        card_class=int(getattr(card, "card_class", 0) or 0),
        card_set=int(getattr(card, "card_set", 0) or 0),
        collectible=bool(getattr(card, "collectible", False)),
        race=int(getattr(card, "race", 0) or 0),
        races=tuple(int(r) for r in raw_races),
        spell_school=int(getattr(card, "spell_school", 0) or 0),
        tags=compact_tags,
    )


def build_dbf_index(db: dict[str, Any]) -> dict[int, Any]:
    """Return a cached mapping from numeric dbf_id -> card object for fast deckstring/modular lookups."""
    cache_key = id(db)
    cached = _dbf_db_cache.get(cache_key)
    if cached is not None and len(cached) > 0:
        return cached
    index = {
        int(card.dbf_id): card
        for card in db.values()
        if getattr(card, "dbf_id", None)
    }
    if index:
        _dbf_db_cache[cache_key] = index
    return index


def get_collectible_secrets(db: dict[str, Any]) -> list[Any]:
    """Return all collectible Secret cards present in `db`."""
    secret_tag = int(GameTag.SECRET)
    results: list[Any] = []
    for card in db.values():
        if not getattr(card, "collectible", False):
            continue
        tags = getattr(card, "tags", None) or {}
        if tags.get(secret_tag) or tags.get(GameTag.SECRET):
            results.append(card)
    return results


def init_card_db(locale: str = "zhCN", wait: bool = True, timeout: float = 60.0) -> dict[str, Any]:
    """
    Load the Hearthstone card database for the requested locale (e.g. 'zhCN', 'enUS').
    Uses a versioned local binary cache under `.cache/` to accelerate subsequent startups (~0.15s).
    """
    if locale in _card_db_cache:
        return _card_db_cache[locale]

    with _global_lock:
        lock = _db_locks.setdefault(locale, threading.Lock())

    done_event = threading.Event()

    def _worker() -> None:
        with lock:
            if locale in _card_db_cache:
                done_event.set()
                return

            cache_file = _cache_path_for(locale)
            if cache_file.is_file():
                try:
                    with open(cache_file, "rb") as fh:
                        cached_db = pickle.load(fh)
                    if isinstance(cached_db, dict) and cached_db:
                        _card_db_cache[locale] = cached_db
                        cprint(
                            f"    [card_db] Loaded {len(cached_db)} cards from fast cache ({locale}).",
                            GREEN,
                        )
                        done_event.set()
                        return
                except Exception:
                    pass

            try:
                cprint(f"    [card_db] Loading cardxml ({locale})...", CYAN)
                raw_db, _ = _load_cardxml(locale=locale)
                compact_db = {cid: _to_cached_card(card) for cid, card in raw_db.items()}
                _card_db_cache[locale] = compact_db
                try:
                    CACHE_DIR.mkdir(parents=True, exist_ok=True)
                    tmp_file = cache_file.with_suffix(".tmp")
                    with open(tmp_file, "wb") as fh:
                        pickle.dump(compact_db, fh, protocol=pickle.HIGHEST_PROTOCOL)
                    tmp_file.replace(cache_file)
                except Exception:
                    pass
                cprint(f"    [card_db] Loaded {len(compact_db)} cards ({locale}).", GREEN)
            except Exception as exc:
                cprint(f"    [ERROR] Failed to load cardxml ({locale}): {exc}", RED)
                _card_db_cache[locale] = {}
            finally:
                done_event.set()

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()

    if wait:
        finished = done_event.wait(timeout=timeout)
        if not finished:
            cprint(f"    WARNING: Card DB load timed out after {timeout}s, using empty dict.", YELLOW)
            return {}

    return _card_db_cache.get(locale, {})
