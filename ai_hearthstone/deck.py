"""Hearthstone deckstring decoding, Decks.log discovery, and remaining-deck tracking."""

from __future__ import annotations

import hashlib
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hearthstone.deckstrings import Deck, FormatType
from hearthstone.enums import CardClass, CardType

from .card_db import build_dbf_index
from .parser import clean_card_text

_LOG_PREFIX_RE = re.compile(r"^[A-Z]\s+(\d{2}:\d{2}:\d{2}\.\d+)\s+(.*)$")
_DECK_ID_RE = re.compile(r"^#\s*Deck ID:\s*(\S+)", re.IGNORECASE)
_DECKSTRING_LINE_RE = re.compile(r"^AA[A-Za-z0-9+/=]{12,}$")

_FORMAT_LABELS: dict[int, str] = {
    int(FormatType.FT_WILD): "Wild",
    int(FormatType.FT_STANDARD): "Standard",
    int(FormatType.FT_CLASSIC): "Classic",
    int(getattr(FormatType, "FT_TWIST", 4)): "Twist",
}


@dataclass
class DeckCard:
    dbf_id: int
    card_id: str
    name: str
    cost: int
    count: int
    card_type: str = "Unknown"
    text: str = ""


@dataclass
class SideboardGroup:
    owner_dbf_id: int
    owner_name: str
    cards: list[DeckCard] = field(default_factory=list)


@dataclass
class DeckInfo:
    deck_code: str
    name: str
    deck_id: str | None
    hero_class: str
    format_name: str
    deck_hash: str
    cards: list[DeckCard] = field(default_factory=list)
    sideboards: list[SideboardGroup] = field(default_factory=list)

    @property
    def total_cards(self) -> int:
        return sum(c.count for c in self.cards)

    def format_card_list(self, include_text: bool = False) -> str:
        """Render the decklist and any sideboards (e.g. E.T.C. / Zilliax) as readable Markdown lines."""
        lines: list[str] = []
        for card in self.cards:
            entry = f"- [{card.cost}] {card.name} x{card.count}"
            if include_text and card.text:
                entry += f" — {card.text}"
            lines.append(entry)

        if self.sideboards:
            lines.append("")
            lines.append("### 备牌 / 模块")
            for group in self.sideboards:
                if include_text:
                    lines.append(f"- **{group.owner_name}**:")
                    for sc in group.cards:
                        detail = f" — {sc.text}" if sc.text else ""
                        lines.append(f"  - [{sc.cost}] {sc.name} x{sc.count}{detail}")
                else:
                    members = ", ".join(
                        f"{sc.name} x{sc.count}" if sc.count > 1 else sc.name
                        for sc in group.cards
                    )
                    lines.append(f"- {group.owner_name}: {members}")
        return "\n".join(lines)

    def compute_remaining(self, drawn_card_ids: dict[str, int] | Counter[str]) -> list[DeckCard]:
        """Return the cards still remaining in deck after subtracting revealed drawn/played original-deck cards."""
        remaining: list[DeckCard] = []
        for card in self.cards:
            seen = drawn_card_ids.get(card.card_id, 0) if card.card_id else 0
            left = max(0, card.count - seen)
            if left > 0:
                remaining.append(
                    DeckCard(
                        dbf_id=card.dbf_id,
                        card_id=card.card_id,
                        name=card.name,
                        cost=card.cost,
                        count=left,
                        card_type=card.card_type,
                        text=card.text,
                    )
                )
        return remaining

    def diff_against(self, old_deck: DeckInfo) -> tuple[list[str], list[str]]:
        """Compare this deck against an older version, returning (added_labels, removed_labels)."""
        old_counts = {c.dbf_id: (c.name, c.count) for c in old_deck.cards}
        new_counts = {c.dbf_id: (c.name, c.count) for c in self.cards}

        added: list[str] = []
        removed: list[str] = []

        for dbf_id in sorted(set(old_counts) | set(new_counts)):
            old_name, old_n = old_counts.get(dbf_id, ("", 0))
            new_name, new_n = new_counts.get(dbf_id, (old_name, 0))
            label = new_name or old_name or str(dbf_id)
            if new_n > old_n:
                added.append(f"+{new_n - old_n} {label}")
            elif old_n > new_n:
                removed.append(f"-{old_n - new_n} {label}")

        return added, removed


@dataclass
class DecksLogEntry:
    event_type: str  # "finding_game" | "edited" | "received"
    timestamp: str
    name: str
    deck_id: str | None
    deck_code: str


def extract_deckstring_and_name(raw_input: str) -> tuple[str, str]:
    """
    Extract (deck_code, optional_name) from either a bare deckstring or a full
    Hearthstone clipboard deck export block (lines starting with ### / #).
    """
    name = ""
    code = ""
    for raw_line in raw_input.strip().splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("###"):
            name = line.lstrip("#").strip()
        elif line.startswith("#"):
            continue
        elif _DECKSTRING_LINE_RE.match(line):
            code = line
    if not code:
        candidate = raw_input.strip()
        if _DECKSTRING_LINE_RE.match(candidate):
            code = candidate
    return code, name


def is_deckstring(text: str) -> bool:
    code, _ = extract_deckstring_and_name(text)
    return bool(code)


def _resolve_card_type_name(card_xml: Any) -> str:
    raw_type = getattr(card_xml, "type", None)
    if raw_type is None:
        return "Unknown"
    try:
        return CardType(int(raw_type)).name.capitalize()
    except (ValueError, TypeError):
        return str(raw_type).capitalize()


def _resolve_hero_class(heroes: list[int], dbf_index: dict[int, Any]) -> str:
    for hero_dbf in heroes:
        card = dbf_index.get(int(hero_dbf))
        if card is not None:
            cls = getattr(card, "card_class", None)
            if cls:
                try:
                    return CardClass(int(cls)).name.capitalize()
                except (ValueError, TypeError):
                    pass
    return "Unknown"


def _compute_deck_hash(
    cards: list[tuple[int, int]],
    sideboards: list[tuple[int, int, int]],
) -> str:
    canonical_cards = sorted((int(dbf), int(cnt)) for dbf, cnt in cards)
    canonical_sb = sorted((int(owner), int(dbf), int(cnt)) for dbf, cnt, owner in sideboards)
    payload = f"cards={canonical_cards}|sb={canonical_sb}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:10]


def decode_deckstring(
    raw_deck: str,
    db: dict[str, Any],
    name: str = "",
    deck_id: str | None = None,
) -> DeckInfo:
    """Decode a Hearthstone deckstring (or clipboard block) into a structured DeckInfo."""
    code, parsed_name = extract_deckstring_and_name(raw_deck)
    if not code:
        raise ValueError("Invalid Hearthstone deckstring.")

    parsed = Deck.from_deckstring(code)
    dbf_index = build_dbf_index(db)

    hero_class = _resolve_hero_class(list(parsed.heroes), dbf_index)
    format_name = _FORMAT_LABELS.get(int(parsed.format), f"Format({int(parsed.format)})")

    cards: list[DeckCard] = []
    for dbf_id, count in parsed.cards:
        xml_card = dbf_index.get(int(dbf_id))
        if xml_card is not None:
            cards.append(
                DeckCard(
                    dbf_id=int(dbf_id),
                    card_id=str(getattr(xml_card, "id", "") or ""),
                    name=str(getattr(xml_card, "name", f"Card#{dbf_id}")),
                    cost=int(getattr(xml_card, "cost", 0) or 0),
                    count=int(count),
                    card_type=_resolve_card_type_name(xml_card),
                    text=clean_card_text(getattr(xml_card, "description", "")),
                )
            )
        else:
            cards.append(
                DeckCard(
                    dbf_id=int(dbf_id),
                    card_id="",
                    name=f"Card#{dbf_id}",
                    cost=0,
                    count=int(count),
                )
            )
    cards.sort(key=lambda c: (c.cost, c.name))

    sb_map: dict[int, list[DeckCard]] = {}
    raw_sideboards = list(getattr(parsed, "sideboards", []) or [])
    for dbf_id, count, owner_dbf in raw_sideboards:
        xml_card = dbf_index.get(int(dbf_id))
        if xml_card is not None:
            sb_card = DeckCard(
                dbf_id=int(dbf_id),
                card_id=str(getattr(xml_card, "id", "") or ""),
                name=str(getattr(xml_card, "name", f"Card#{dbf_id}")),
                cost=int(getattr(xml_card, "cost", 0) or 0),
                count=int(count),
                card_type=_resolve_card_type_name(xml_card),
                text=clean_card_text(getattr(xml_card, "description", "")),
            )
        else:
            sb_card = DeckCard(
                dbf_id=int(dbf_id),
                card_id="",
                name=f"Card#{dbf_id}",
                cost=0,
                count=int(count),
            )
        sb_map.setdefault(int(owner_dbf), []).append(sb_card)

    sideboards: list[SideboardGroup] = []
    for owner_dbf, group_cards in sb_map.items():
        owner_xml = dbf_index.get(owner_dbf)
        owner_name = str(getattr(owner_xml, "name", f"Card#{owner_dbf}")) if owner_xml else f"Card#{owner_dbf}"
        # Skip self-placeholder entries (e.g., Zilliax cosmetic self-entry when same name & 0 text)
        deduped = [
            sc for sc in group_cards
            if not (sc.dbf_id == owner_dbf and len(group_cards) > 1)
        ]
        deduped.sort(key=lambda c: (c.cost, c.name))
        sideboards.append(
            SideboardGroup(
                owner_dbf_id=owner_dbf,
                owner_name=owner_name,
                cards=deduped or group_cards,
            )
        )
    sideboards.sort(key=lambda g: g.owner_name)

    deck_hash = _compute_deck_hash(list(parsed.cards), raw_sideboards)
    resolved_name = name.strip() or parsed_name or f"{hero_class} Deck ({deck_hash[:6]})"

    return DeckInfo(
        deck_code=code,
        name=resolved_name,
        deck_id=str(deck_id) if deck_id else None,
        hero_class=hero_class,
        format_name=format_name,
        deck_hash=deck_hash,
        cards=cards,
        sideboards=sideboards,
    )


def resolve_decks_log(power_log_path: str = "", logs_dir: str = "") -> str:
    """Locate Decks.log next to the active Power.log, or inside the newest session folder."""
    if power_log_path:
        sibling = os.path.join(os.path.dirname(power_log_path), "Decks.log")
        if os.path.isfile(sibling):
            return sibling

    if not logs_dir:
        return ""

    if os.path.isfile(logs_dir):
        sibling = os.path.join(os.path.dirname(logs_dir), "Decks.log")
        return sibling if os.path.isfile(sibling) else ""

    direct = os.path.join(logs_dir, "Decks.log")
    if os.path.isfile(direct):
        return direct

    try:
        entries = os.listdir(logs_dir)
    except OSError:
        return ""

    candidates: list[str] = []
    for name in entries:
        subdir = os.path.join(logs_dir, name)
        decks_log = os.path.join(subdir, "Decks.log")
        if os.path.isdir(subdir) and os.path.isfile(decks_log):
            candidates.append(decks_log)

    if not candidates:
        return ""

    candidates.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return candidates[0]


def parse_decks_log(content: str) -> tuple[DecksLogEntry | None, dict[str, DecksLogEntry]]:
    """
    Parse Hearthstone's Decks.log content.

    Returns:
      - latest_finding_game: the most recent 'Finding Game With Deck:' entry (or None)
      - known_decks: mapping of deck_id (or deck_code if no id) -> latest DecksLogEntry
    """
    current_event = "received"
    pending_name = ""
    pending_id: str | None = None
    pending_ts = ""

    latest_finding_game: DecksLogEntry | None = None
    known_decks: dict[str, DecksLogEntry] = {}

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        match = _LOG_PREFIX_RE.match(line)
        if match:
            ts, body = match.group(1), match.group(2).strip()
        else:
            ts, body = "", line

        if body.startswith("Finding Game With Deck"):
            current_event = "finding_game"
            pending_name = ""
            pending_id = None
            pending_ts = ts
            continue
        if body.startswith("Finished Editing Deck"):
            current_event = "edited"
            pending_name = ""
            pending_id = None
            pending_ts = ts
            continue
        if body.startswith("Deck Contents Received"):
            current_event = "received"
            pending_name = ""
            pending_id = None
            pending_ts = ts
            continue

        if body.startswith("###"):
            pending_name = body.lstrip("#").strip()
            pending_ts = ts or pending_ts
            continue

        id_match = _DECK_ID_RE.match(body)
        if id_match:
            pending_id = id_match.group(1).strip()
            pending_ts = ts or pending_ts
            continue

        if _DECKSTRING_LINE_RE.match(body):
            entry = DecksLogEntry(
                event_type=current_event,
                timestamp=ts or pending_ts,
                name=pending_name or f"Deck {pending_id or ''}".strip(),
                deck_id=pending_id,
                deck_code=body,
            )
            key = entry.deck_id or entry.deck_code
            known_decks[key] = entry
            if current_event == "finding_game":
                latest_finding_game = entry
            # Reset per-deck fields so subsequent decks in the same block don't inherit stale values
            pending_name = ""
            pending_id = None

    return latest_finding_game, known_decks


def load_active_deck_from_log(decks_log_path: str, db: dict[str, Any]) -> DeckInfo | None:
    """Read Decks.log and decode the most recent 'Finding Game With Deck:' entry."""
    if not decks_log_path or not os.path.isfile(decks_log_path):
        return None
    content = Path(decks_log_path).read_text(encoding="utf-8", errors="replace")
    latest, _ = parse_decks_log(content)
    if latest is None:
        return None
    try:
        return decode_deckstring(
            latest.deck_code,
            db=db,
            name=latest.name,
            deck_id=latest.deck_id,
        )
    except Exception:
        return None


def list_decks_from_log(decks_log_path: str, db: dict[str, Any]) -> list[DeckInfo]:
    """Read Decks.log and decode all known decks listed in the current Hearthstone session."""
    if not decks_log_path or not os.path.isfile(decks_log_path):
        return []
    content = Path(decks_log_path).read_text(encoding="utf-8", errors="replace")
    _, known = parse_decks_log(content)
    decks: list[DeckInfo] = []
    for entry in known.values():
        try:
            decks.append(
                decode_deckstring(
                    entry.deck_code,
                    db=db,
                    name=entry.name,
                    deck_id=entry.deck_id,
                )
            )
        except Exception:
            continue
    return decks
