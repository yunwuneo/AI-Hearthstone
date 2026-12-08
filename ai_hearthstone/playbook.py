"""Local persistent Markdown deck playbooks with iterative match learning."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .deck import DeckInfo, decode_deckstring

MAX_STORED_LESSONS = 25
MAX_PROMPT_LESSONS = 6

_SAFE_FILENAME_RE = re.compile(r"[^\w\u4e00-\u9fff-]+")
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL)

SECTION_CARDS = "卡组构筑"
SECTION_STRATEGY = "核心玩法与致胜思路"
SECTION_MULLIGAN = "通用留牌指南"
SECTION_MATCHUPS = "分职业对局要点"
SECTION_LESSONS = "实战复盘与经验沉淀"


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _slugify(text: str, max_len: int = 24) -> str:
    cleaned = _SAFE_FILENAME_RE.sub("_", text.strip()).strip("_")
    return (cleaned[:max_len] if cleaned else "deck").strip("_") or "deck"


def normalize_class_key(hero_class: str) -> str:
    raw = (hero_class or "").strip()
    if not raw:
        return "Unknown"
    if raw.lower().startswith("vs "):
        raw = raw[3:].strip()
    return raw.capitalize() if raw.isascii() else raw


@dataclass
class DeckPlaybook:
    """Persistent, human-editable local understanding of a single Hearthstone deck."""

    name: str
    hero_class: str
    format_name: str = "Unknown"
    deck_id: str | None = None
    deck_hash: str = ""
    deck_code: str = ""
    archetype: str = ""
    games_played: int = 0
    wins: int = 0
    losses: int = 0
    updated_at: str = field(default_factory=_now_str)
    file_path: Path | None = None

    card_list_md: str = ""
    core_strategy: str = ""
    mulligan_guide: str = ""
    matchups: dict[str, str] = field(default_factory=dict)
    lessons: list[str] = field(default_factory=list)
    extra_sections: dict[str, str] = field(default_factory=dict)

    @property
    def is_analyzed(self) -> bool:
        return bool(self.core_strategy.strip() or self.mulligan_guide.strip())

    def record_result(self, outcome: str) -> None:
        self.games_played += 1
        if outcome == "won":
            self.wins += 1
        elif outcome == "lost":
            self.losses += 1
        self.updated_at = _now_str()

    def add_lesson(self, note: str, prefix: str = "") -> None:
        cleaned = note.strip().lstrip("-• ").strip()
        if not cleaned:
            return
        entry = f"[{prefix}] {cleaned}" if prefix else cleaned
        if entry in self.lessons:
            return
        self.lessons.append(entry)
        if len(self.lessons) > MAX_STORED_LESSONS:
            self.lessons = self.lessons[-MAX_STORED_LESSONS:]
        self.updated_at = _now_str()

    def update_matchup(self, opp_class: str, tip: str, replace: bool = False) -> None:
        cleaned = tip.strip()
        if not cleaned:
            return
        key = normalize_class_key(opp_class)
        existing = self.matchups.get(key, "").strip()
        if replace or not existing:
            self.matchups[key] = cleaned
        elif cleaned not in existing:
            self.matchups[key] = f"{existing}\n{cleaned}"
        self.updated_at = _now_str()

    def apply_analysis(self, data: dict[str, Any]) -> None:
        """Apply structured AI deck analysis output to this playbook."""
        archetype = str(data.get("archetype") or "").strip()
        if archetype:
            self.archetype = archetype

        core = str(data.get("core_strategy") or "").strip()
        if core:
            self.core_strategy = core

        mulligan = str(data.get("mulligan_guide") or "").strip()
        if mulligan:
            self.mulligan_guide = mulligan

        raw_matchups = data.get("matchups")
        if isinstance(raw_matchups, dict):
            for cls_name, tips in raw_matchups.items():
                tip_text = str(tips or "").strip()
                if tip_text:
                    key = normalize_class_key(str(cls_name))
                    # Preserve user/historical matchup tips if already present; only fill missing on initial analysis
                    if key not in self.matchups or not self.matchups[key].strip():
                        self.matchups[key] = tip_text

        self.updated_at = _now_str()

    def apply_reflection(self, opp_class: str, outcome: str, data: dict[str, Any]) -> None:
        """Merge structured post-match reflection insights into this playbook."""
        outcome_cn = {"won": "胜", "lost": "负", "tied": "平"}.get(outcome, "未知")
        lesson = str(data.get("lesson") or "").strip()
        if lesson:
            self.add_lesson(lesson, prefix=f"{_today_str()} vs {opp_class} ({outcome_cn})")

        matchup_tip = str(data.get("matchup_tips") or "").strip()
        if matchup_tip:
            # Post-match reflection returns the consolidated matchup guidance for this opponent class
            self.update_matchup(opp_class, matchup_tip, replace=True)

        strategy_add = str(data.get("strategy_update") or "").strip()
        if strategy_add and strategy_add not in self.core_strategy:
            if self.core_strategy.strip():
                self.core_strategy = f"{self.core_strategy.strip()}\n- [实战迭代] {strategy_add}"
            else:
                self.core_strategy = f"- {strategy_add}"

        mulligan_add = str(data.get("mulligan_update") or "").strip()
        if mulligan_add and mulligan_add not in self.mulligan_guide:
            if self.mulligan_guide.strip():
                self.mulligan_guide = f"{self.mulligan_guide.strip()}\n- [实战迭代] {mulligan_add}"
            else:
                self.mulligan_guide = f"- {mulligan_add}"

        self.updated_at = _now_str()

    def get_matchup_tip(self, opp_class: str) -> str:
        key = normalize_class_key(opp_class)
        if key in self.matchups:
            return self.matchups[key]
        for existing_key, value in self.matchups.items():
            if existing_key.lower() == key.lower():
                return value
        return ""

    def to_mulligan_context(self, opp_class: str, deck: DeckInfo | None = None) -> str:
        """Build rich, structured deck context for opening match-plan & mulligan advice."""
        title = self.name
        if self.archetype:
            title += f"（{self.archetype}）"
        lines = [
            f"套牌: {title} | 职业: {self.hero_class} | 模式: {self.format_name}",
        ]
        if self.games_played:
            lines.append(f"本地沉淀战绩: {self.wins}胜 {self.losses}负（共{self.games_played}局）")

        if self.core_strategy.strip():
            lines.extend(["", "【核心玩法与致胜思路】", self.core_strategy.strip()])
        if self.mulligan_guide.strip():
            lines.extend(["", "【通用留牌指南】", self.mulligan_guide.strip()])

        matchup = self.get_matchup_tip(opp_class)
        if matchup:
            lines.extend(["", f"【历史对阵 {opp_class} 沉淀】", matchup.strip()])

        if self.lessons:
            relevant = [l for l in self.lessons if f"vs {opp_class}" in l]
            others = [l for l in self.lessons if l not in relevant]
            chosen = (relevant[-3:] + others[-2:])[-MAX_PROMPT_LESSONS:]
            lines.extend(["", "【近期实战经验】", *[f"- {item}" for item in chosen]])

        if deck is not None:
            lines.extend(["", f"【完整套牌构筑 ({deck.total_cards}张)】", deck.format_card_list(include_text=False)])
        elif self.card_list_md.strip():
            lines.extend(["", "【完整套牌构筑】", self.card_list_md.strip()])

        return "\n".join(lines)

    def to_turn_context(self, opp_class: str) -> str:
        """Build a concise per-turn deck understanding block to keep turn latency low."""
        title = self.name
        if self.archetype:
            title += f"（{self.archetype}）"
        lines = [f"套牌: {title} | 职业: {self.hero_class} | 模式: {self.format_name}"]
        if self.core_strategy.strip():
            lines.extend(["", "【套牌核心思路】", self.core_strategy.strip()])
        matchup = self.get_matchup_tip(opp_class)
        if matchup:
            lines.extend(["", f"【对阵 {opp_class} 要点】", matchup.strip()])
        if self.lessons:
            relevant = [l for l in self.lessons if f"vs {opp_class}" in l]
            recent = relevant[-3:] if relevant else self.lessons[-2:]
            lines.extend(["", "【相关实战经验】", *[f"- {item}" for item in recent]])
        return "\n".join(lines)

    def render_markdown(self) -> str:
        """Serialize the playbook into a clean, human-editable Markdown document."""
        meta_lines = [
            "---",
            f"deck_id: {self.deck_id or ''}",
            f"name: {self.name}",
            f"archetype: {self.archetype}",
            f"hero_class: {self.hero_class}",
            f"format: {self.format_name}",
            f"deck_hash: {self.deck_hash}",
            f"deck_code: {self.deck_code}",
            f"games_played: {self.games_played}",
            f"wins: {self.wins}",
            f"losses: {self.losses}",
            f"updated_at: {self.updated_at}",
            "---",
        ]

        sections: list[str] = ["\n".join(meta_lines), ""]

        sections.append(f"## {SECTION_CARDS}")
        sections.append(self.card_list_md.strip() or "（暂无卡表）")
        sections.append("")

        sections.append(f"## {SECTION_STRATEGY}")
        sections.append(self.core_strategy.strip() or "（待首次对局或导入分析生成，也可直接手动编辑）")
        sections.append("")

        sections.append(f"## {SECTION_MULLIGAN}")
        sections.append(self.mulligan_guide.strip() or "（待生成）")
        sections.append("")

        sections.append(f"## {SECTION_MATCHUPS}")
        if self.matchups:
            for opp_cls in sorted(self.matchups.keys()):
                body = self.matchups[opp_cls].strip()
                if body:
                    sections.append(f"### vs {opp_cls}")
                    sections.append(body)
                    sections.append("")
        else:
            sections.append("（暂无分职业对局沉淀，将在实战后自动积累）")
            sections.append("")

        sections.append(f"## {SECTION_LESSONS}")
        if self.lessons:
            for item in self.lessons:
                sections.append(f"- {item}")
        else:
            sections.append("（暂无复盘记录）")
        sections.append("")

        for extra_title, extra_body in self.extra_sections.items():
            if extra_body.strip():
                sections.append(f"## {extra_title}")
                sections.append(extra_body.strip())
                sections.append("")

        return "\n".join(sections).rstrip() + "\n"


def _strip_placeholder(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("（") and cleaned.endswith("）") and "\n" not in cleaned:
        return ""
    return cleaned


def parse_playbook_markdown(content: str, file_path: Path | None = None) -> DeckPlaybook:
    """Parse a Markdown deck playbook file back into a DeckPlaybook object."""
    meta: dict[str, str] = {}
    body = content

    fm_match = _FRONTMATTER_RE.match(content)
    if fm_match:
        for line in fm_match.group(1).splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                meta[key.strip()] = value.strip()
        body = content[fm_match.end() :]

    # Split body by level-2 headings ("## ")
    raw_sections: dict[str, str] = {}
    current_heading: str | None = None
    buffer: list[str] = []

    for line in body.splitlines():
        if line.startswith("## "):
            if current_heading is not None:
                raw_sections[current_heading] = "\n".join(buffer).strip()
            current_heading = line[3:].strip()
            buffer = []
        else:
            if current_heading is not None:
                buffer.append(line)
    if current_heading is not None:
        raw_sections[current_heading] = "\n".join(buffer).strip()

    def _int_meta(key: str) -> int:
        try:
            return int(meta.get(key, "0") or 0)
        except ValueError:
            return 0

    card_list_md = _strip_placeholder(raw_sections.pop(SECTION_CARDS, ""))
    core_strategy = _strip_placeholder(raw_sections.pop(SECTION_STRATEGY, ""))
    mulligan_guide = _strip_placeholder(raw_sections.pop(SECTION_MULLIGAN, ""))

    matchups: dict[str, str] = {}
    matchups_raw = _strip_placeholder(raw_sections.pop(SECTION_MATCHUPS, ""))
    if matchups_raw:
        cur_opp: str | None = None
        opp_buf: list[str] = []
        for line in matchups_raw.splitlines():
            if line.startswith("### "):
                if cur_opp is not None:
                    matchups[cur_opp] = "\n".join(opp_buf).strip()
                cur_opp = normalize_class_key(line[4:].strip())
                opp_buf = []
            else:
                if cur_opp is not None:
                    opp_buf.append(line)
        if cur_opp is not None:
            matchups[cur_opp] = "\n".join(opp_buf).strip()

    lessons: list[str] = []
    lessons_raw = _strip_placeholder(raw_sections.pop(SECTION_LESSONS, ""))
    if lessons_raw:
        for line in lessons_raw.splitlines():
            stripped = line.strip()
            if stripped.startswith("- "):
                item = stripped[2:].strip()
                if item:
                    lessons.append(item)
            elif stripped.startswith("* "):
                item = stripped[2:].strip()
                if item:
                    lessons.append(item)

    return DeckPlaybook(
        name=meta.get("name") or (file_path.stem if file_path else "Unnamed Deck"),
        hero_class=meta.get("hero_class") or "Unknown",
        format_name=meta.get("format") or "Unknown",
        deck_id=meta.get("deck_id") or None,
        deck_hash=meta.get("deck_hash") or "",
        deck_code=meta.get("deck_code") or "",
        archetype=meta.get("archetype") or "",
        games_played=_int_meta("games_played"),
        wins=_int_meta("wins"),
        losses=_int_meta("losses"),
        updated_at=meta.get("updated_at") or _now_str(),
        file_path=file_path,
        card_list_md=card_list_md,
        core_strategy=core_strategy,
        mulligan_guide=mulligan_guide,
        matchups=matchups,
        lessons=lessons,
        extra_sections=raw_sections,
    )


class PlaybookStore:
    """Manages local Markdown deck playbooks inside `decks_dir`."""

    def __init__(self, decks_dir: str | Path) -> None:
        self.decks_dir = Path(decks_dir)

    def ensure_dir(self) -> None:
        self.decks_dir.mkdir(parents=True, exist_ok=True)

    def list_all(self) -> list[DeckPlaybook]:
        if not self.decks_dir.is_dir():
            return []
        playbooks: list[DeckPlaybook] = []
        for path in sorted(self.decks_dir.glob("*.md")):
            try:
                text = path.read_text(encoding="utf-8")
                playbooks.append(parse_playbook_markdown(text, file_path=path))
            except Exception:
                continue
        playbooks.sort(key=lambda pb: pb.updated_at, reverse=True)
        return playbooks

    def load_file(self, path: str | Path) -> DeckPlaybook:
        p = Path(path)
        return parse_playbook_markdown(p.read_text(encoding="utf-8"), file_path=p)

    def find(self, deck: DeckInfo) -> DeckPlaybook | None:
        """Find an existing local playbook matching by deck_id -> deck_hash -> (name, hero_class)."""
        all_pbs = self.list_all()
        if deck.deck_id:
            for pb in all_pbs:
                if pb.deck_id and pb.deck_id == deck.deck_id:
                    return pb
        if deck.deck_hash:
            for pb in all_pbs:
                if pb.deck_hash and pb.deck_hash == deck.deck_hash:
                    return pb
        for pb in all_pbs:
            if pb.name == deck.name and pb.hero_class.lower() == deck.hero_class.lower():
                return pb
        return None

    def find_by_query(self, query: str) -> DeckPlaybook | None:
        """Lookup a local playbook by file path, deck_id, deck_hash, name, or partial name."""
        q = query.strip()
        if not q:
            return None
        candidate_path = Path(q)
        if candidate_path.is_file():
            return self.load_file(candidate_path)

        all_pbs = self.list_all()
        for pb in all_pbs:
            if pb.deck_id == q or pb.deck_hash == q or pb.name == q:
                return pb
            if pb.file_path and pb.file_path.stem == q:
                return pb
        q_lower = q.lower()
        for pb in all_pbs:
            if q_lower in pb.name.lower() or (pb.archetype and q_lower in pb.archetype.lower()):
                return pb
        return None

    def create_skeleton(self, deck: DeckInfo) -> DeckPlaybook:
        return DeckPlaybook(
            name=deck.name,
            hero_class=deck.hero_class,
            format_name=deck.format_name,
            deck_id=deck.deck_id,
            deck_hash=deck.deck_hash,
            deck_code=deck.deck_code,
            card_list_md=deck.format_card_list(include_text=False),
        )

    def sync_deck_changes(
        self,
        playbook: DeckPlaybook,
        deck: DeckInfo,
        db: dict[str, Any] | None = None,
    ) -> tuple[bool, str]:
        """
        Sync deck metadata & card list if the user modified cards in an existing deck.
        Returns `(cards_changed, diff_summary)`.
        """
        diff_summary = ""
        cards_changed = bool(playbook.deck_hash and deck.deck_hash and playbook.deck_hash != deck.deck_hash)

        if cards_changed and playbook.deck_code and db is not None:
            try:
                old_deck = decode_deckstring(
                    playbook.deck_code,
                    db=db,
                    name=playbook.name,
                    deck_id=playbook.deck_id,
                )
                added, removed = deck.diff_against(old_deck)
                parts = []
                if added:
                    parts.append("新增: " + ", ".join(added))
                if removed:
                    parts.append("移除: " + ", ".join(removed))
                diff_summary = " | ".join(parts)
            except Exception:
                diff_summary = "卡表构筑已微调"

        if deck.deck_id:
            playbook.deck_id = deck.deck_id
        playbook.name = deck.name
        playbook.hero_class = deck.hero_class
        playbook.format_name = deck.format_name
        playbook.deck_code = deck.deck_code
        playbook.deck_hash = deck.deck_hash
        playbook.card_list_md = deck.format_card_list(include_text=False)
        if cards_changed:
            playbook.updated_at = _now_str()
        return cards_changed, diff_summary

    def _build_filename(self, playbook: DeckPlaybook) -> str:
        cls_slug = _slugify(playbook.hero_class, max_len=16)
        name_slug = _slugify(playbook.name, max_len=24)
        suffix = playbook.deck_id or playbook.deck_hash or "custom"
        return f"{cls_slug}_{name_slug}_{suffix}.md"

    def save(self, playbook: DeckPlaybook) -> Path:
        self.ensure_dir()
        target = playbook.file_path or (self.decks_dir / self._build_filename(playbook))
        playbook.file_path = target
        target.write_text(playbook.render_markdown(), encoding="utf-8")
        return target
