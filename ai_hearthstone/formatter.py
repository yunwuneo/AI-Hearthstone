"""Formatting structured Hearthstone game state, tactical intelligence, and legal options for display and LLM prompts."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .deck import DeckInfo
    from .playbook import DeckPlaybook


def _format_hero_line(
    label: str,
    hero: dict[str, Any],
    player_name: str,
    show_mana: bool,
    *,
    show_corpses: bool = False,
) -> str:
    parts = [f"{hero['hp']} HP"]
    if hero.get("armor"):
        parts.append(f"{hero['armor']} Armor")
    if hero.get("atk"):
        parts.append(f"{hero['atk']} Atk")
    if hero.get("spell_power"):
        parts.append(f"Spell Damage +{hero['spell_power']}")
    if hero.get("imbue_count"):
        parts.append(f"Imbue x{hero['imbue_count']}")
    if show_corpses and (hero.get("corpses") or hero.get("corpses_spent")):
        parts.append(f"Corpses: {hero.get('corpses', 0)}")
    if show_mana:
        mana_str = f"{hero['mana']}/{hero['max_mana']} Mana"
        if hero.get("overload_locked"):
            mana_str += f" (Overload Locked: {hero['overload_locked']})"
        elif hero.get("overload_owed"):
            mana_str += f" (Overload Next: {hero['overload_owed']})"
        parts.append(mana_str)
    elif hero.get("max_mana"):
        parts.append(f"Max Mana: {hero['max_mana']}")

    deck_str = f"Deck: {hero['deck_count']}"
    if hero.get("fatigue") or hero.get("deck_count") == 0:
        next_fat = int(hero.get("fatigue", 0) or 0) + 1
        deck_str += f" (Next Fatigue: {next_fat})"
    parts.append(f"Hand: {hero['hand_count']} | {deck_str}")
    return f"{label} ({hero['name']}): " + " | ".join(parts) + f"  [{player_name}]"


def _format_enchantment_items(
    enchantments: list[dict[str, Any]],
    include_text: bool = True,
) -> str:
    parts: list[str] = []
    for ench in enchantments:
        cnt = f"x{ench['count']}" if ench.get("count", 1) > 1 else ""
        if include_text and ench.get("text"):
            parts.append(f"{ench['name']}{cnt}({ench['text']})")
        else:
            parts.append(f"{ench['name']}{cnt}")
    return ", ".join(parts)


def _format_hero_extras(hero: dict[str, Any], include_card_text: bool = False) -> list[str]:
    extras: list[str] = []
    hp = hero.get("hero_power")
    if hp:
        status = "Used" if hp["exhausted"] else "Ready"
        line = f"  Hero Power: {hp['name']} ({hp['cost']} Mana, {status})"
        if include_card_text and hp.get("text"):
            line += f" — {hp['text']}"
        extras.append(line)
    wp = hero.get("weapon")
    if wp:
        line = f"  Weapon: {wp['name']} ({wp['atk']}/{wp['durability']})"
        if include_card_text and wp.get("text"):
            line += f" — {wp['text']}"
        extras.append(line)

    quests = hero.get("quests") or []
    if quests:
        q_rendered: list[str] = []
        for q in quests:
            prog = f" [{q.get('progress', 0)}/{q.get('total', '?')}]" if q.get("total") else ""
            txt = f"({q['text']})" if include_card_text and q.get("text") else ""
            q_rendered.append(f"{q['name']}{prog}{txt}")
        extras.append(f"  Quests/Objectives ({len(q_rendered)}): {', '.join(q_rendered)}")

    secret_details = hero.get("secret_details")
    secrets = hero.get("secrets")
    if secret_details and include_card_text:
        rendered_secrets: list[str] = []
        for s in secret_details:
            cls_prefix = f"[{s['secret_class']}]" if s.get("secret_class") and s["name"] == "Hidden Secret" else ""
            if s.get("text"):
                rendered_secrets.append(f"{cls_prefix}{s['name']}({s['text']})")
            else:
                rendered_secrets.append(f"{cls_prefix}{s['name']}")
        extras.append(f"  Secrets ({len(rendered_secrets)}): {', '.join(rendered_secrets)}")
    elif secrets:
        extras.append(f"  Secrets ({len(secrets)}): {', '.join(secrets)}")

    auras = hero.get("auras")
    if auras:
        extras.append(
            f"  Active Effects: {_format_enchantment_items(auras, include_text=include_card_text)}"
        )
    return extras


def _format_board(
    board: list[dict[str, Any]],
    include_card_text: bool = False,
    *,
    show_entity_ids: bool = False,
) -> list[str]:
    if not board:
        return ["  (empty)"]
    lines: list[str] = []
    for i, item in enumerate(board, 1):
        meta_parts: list[str] = []
        races = item.get("races") or []
        if races:
            meta_parts.append("/".join(races))
        factions = item.get("factions") or []
        if factions:
            meta_parts.append("/".join(factions))
        tags_list = list(item.get("tags") or [])
        if item.get("is_launchpad"):
            lcost = item.get("launch_cost", 5)
            tags_list.append(f"Unlaunched Starship ({lcost}M)")
        elif item.get("is_starship_piece") and "Starship Piece" not in tags_list:
            tags_list.append("Starship Piece")
        if item.get("dormant_turns_left"):
            tags_list.append(f"Awakens in {item['dormant_turns_left']}T")
        if tags_list:
            meta_parts.append(", ".join(tags_list))
        meta = f" [{' | '.join(meta_parts)}]" if meta_parts else ""

        eid_sfx = f" [entity_id={item['entity_id']}]" if show_entity_ids and item.get("entity_id") else ""
        if item.get("kind") == "location":
            entry = f"  {i}. {item['name']}{eid_sfx} (Durability {item['hp']}){meta}"
        elif item.get("is_launchpad"):
            entry = f"  {i}. {item['name']}{eid_sfx} ({item.get('atk', 0)}/{item.get('hp', 0)}){meta}"
        else:
            entry = f"  {i}. {item['name']}{eid_sfx} ({item['atk']}/{item['hp']}){meta}"

        if include_card_text:
            if item.get("text"):
                entry += f" — {item['text']}"
            titan_abs = item.get("titan_abilities") or []
            if titan_abs:
                ab_strs = []
                for ab in titan_abs:
                    state_lbl = "已用" if ab.get("used") else "可用"
                    ab_txt = f":{ab['text']}" if ab.get("text") else ""
                    ab_strs.append(f"{ab['name']}[{state_lbl}{ab_txt}]")
                entry += f" {{泰坦技能: {'; '.join(ab_strs)}}}"
            enchantments = item.get("enchantments") or []
            if enchantments:
                entry += f" {{附魔: {_format_enchantment_items(enchantments, include_text=True)}}}"
        lines.append(entry)
    return lines


def _format_hand(
    hand: list[dict[str, Any]],
    include_card_text: bool = False,
    mark_coin: bool = False,
    *,
    show_entity_ids: bool = False,
) -> list[str]:
    if not hand:
        return ["  (empty)"]
    lines: list[str] = []
    for i, card in enumerate(hand, 1):
        parts = [f"{card.get('cost', 0)} Mana"]
        if card.get("atk") is not None and card.get("hp") is not None:
            parts.append(f"{card['atk']}/{card['hp']}")
        elif card.get("hp") is not None:
            parts.append(f"Durability {card['hp']}")

        type_parts = [card["type"]]
        races = card.get("races") or []
        if races:
            type_parts.append("/".join(races))
        factions = card.get("factions") or []
        if factions:
            type_parts.append("/".join(factions))
        school = card.get("spell_school") or ""
        if school:
            type_parts.append(school)
        if card.get("forged"):
            type_parts.append("已锻造")
        elif card.get("forgeable"):
            type_parts.append("可锻造(2费)")
        if card.get("tradeable"):
            type_parts.append("可交易(1费)")
        if card.get("temporary"):
            type_parts.append("临时牌")
        type_str = ", ".join(type_parts)

        coin_suffix = " [Coin / 不可替换]" if mark_coin and card.get("is_coin") else ""
        eid_sfx = f" [entity_id={card['entity_id']}]" if show_entity_ids and card.get("entity_id") else ""
        entry = f"  {i}. {card['name']}{eid_sfx} ({', '.join(parts)}) [{type_str}]{coin_suffix}"
        if include_card_text:
            if card.get("text"):
                entry += f" — {card['text']}"
            enchantments = card.get("enchantments") or []
            if enchantments:
                entry += f" {{附魔: {_format_enchantment_items(enchantments, include_text=True)}}}"
        lines.append(entry)
    return lines


def format_opponent_hand_tracking(opp_hand: list[dict[str, Any]]) -> str:
    """Render per-slot opponent hand tracking intelligence."""
    if not opp_hand:
        return ""
    items: list[str] = []
    for slot_info in opp_hand:
        slot = slot_info.get("slot") or slot_info.get("zone_pos") or "?"
        tags: list[str] = []
        if slot_info.get("known_name"):
            tags.append(f"已知:{slot_info['known_name']}")
        if slot_info.get("is_coin"):
            tags.append("幸运币")
        elif slot_info.get("kept_in_mulligan"):
            tags.append("起手留")
        elif slot_info.get("turn_drawn"):
            tags.append(f"T{slot_info['turn_drawn']}入")
        if slot_info.get("created_by"):
            tags.append(f"衍生:{slot_info['created_by']}")
        if slot_info.get("forged"):
            tags.append("已锻造")
        items.append(f"#{slot}[{'/'.join(tags) if tags else '未知'}]")
    return ", ".join(items)


def format_secret_deductions(secret_analysis: list[dict[str, Any]]) -> list[str]:
    """Render narrowed candidate pools and probe order for active enemy secrets."""
    if not secret_analysis:
        return []
    lines: list[str] = []
    for idx, sec in enumerate(secret_analysis, 1):
        cls_name = sec.get("secret_class", "Unknown")
        cands = sec.get("candidates") or []
        cand_names = [c["name"] if isinstance(c, dict) else str(c) for c in cands[:8]]
        more = f" (+{len(cands) - 8})" if len(cands) > 8 else ""
        elim = sec.get("eliminated_count", 0)
        elim_note = f", 已排除{elim}种" if elim else ""
        cands_str = " / ".join(cand_names) + more if cand_names else "已全部排除(可能为衍生/跨职业奥秘)"
        lines.append(f"  * 奥秘#{idx} [{cls_name}{elim_note}]: 可能为 {cands_str}")
        if sec.get("probe_advice") and idx == 1:
            lines.append(f"    -> 防奥秘探测建议: {sec['probe_advice']}")
    return lines


def format_legal_options_for_prompt(state: dict[str, Any]) -> str:
    """Format server-validated legal actions (`DebugPrintOptions`) so the LLM never hallucinates illegal plays."""
    raw_opts = state.get("legal_options")
    if not raw_opts:
        return ""
    opts_dict = raw_opts.to_dict() if hasattr(raw_opts, "to_dict") else raw_opts
    if not isinstance(opts_dict, dict) or not opts_dict.get("is_active", True):
        return ""

    options = opts_dict.get("options") or []
    if not options and not opts_dict.get("can_end_turn"):
        return ""

    lines: list[str] = []
    for opt in options:
        act = opt.get("action_type", "")
        if act == "END_TURN":
            continue
        eid = opt.get("entity_id")
        name = opt.get("name", "Unknown")
        cost = opt.get("cost")
        cost_str = f", {cost}费" if cost is not None and act in ("PLAY_CARD", "HERO_POWER", "LAUNCH_STARSHIP") else ""
        line = f"- [{act}] {name} (entity_id={eid}{cost_str})"

        sub_opts = opt.get("sub_options") or []
        if sub_opts:
            sub_parts: list[str] = []
            for s in sub_opts:
                sub_targets = s.get("targets") or []
                if sub_targets:
                    t_labels = "/".join(
                        f"{t.get('name', '')}#{t.get('entity_id', 0)}" for t in sub_targets[:16]
                    )
                    sub_parts.append(f"sub={s['index']}:{s.get('name', '')}(可选目标:{t_labels})")
                else:
                    sub_parts.append(f"sub={s['index']}:{s.get('name', '')}")
            line += f" -> 子选项: [{', '.join(sub_parts)}]"
        else:
            targets = opt.get("targets") or []
            if targets:
                t_txt = ", ".join(f"{t['name']}(#{t['entity_id']})" for t in targets[:16])
                line += f" -> 合法目标: [{t_txt}]"
        lines.append(line)

    if opts_dict.get("can_end_turn"):
        lines.append("- [END_TURN] 结束回合")
    return "\n".join(lines)


def format_active_choice(state: dict[str, Any], include_card_text: bool = True) -> str:
    """Render an active Discover / Dredge / E.T.C. / Titan / Starship modal choice."""
    raw_choice = state.get("active_choice")
    if not raw_choice:
        return ""
    ch = raw_choice.to_dict() if hasattr(raw_choice, "to_dict") else raw_choice
    if not isinstance(ch, dict):
        return ""

    src = ch.get("source_name") or ch.get("choice_type") or "Choice"
    lines = [
        "=" * 60,
        f"[Active Choice Modal — Source: {src} ({ch.get('choice_type', 'GENERAL')})]",
        "=" * 60,
    ]
    for i, c in enumerate(ch.get("cards") or []):
        stats = []
        if c.get("cost") is not None:
            stats.append(f"{c['cost']} Mana")
        if c.get("atk") is not None and c.get("hp") is not None:
            stats.append(f"{c['atk']}/{c['hp']}")
        meta = f" ({', '.join(stats)})" if stats else ""
        ctype = f" [{c.get('card_type', '')}]" if c.get("card_type") else ""
        txt = f" — {c['text']}" if include_card_text and c.get("text") else ""
        lines.append(f"  [{i}] {c.get('name', 'Unknown')} (#{c.get('entity_id', 0)}){meta}{ctype}{txt}")
    lines.append("=" * 60)
    return "\n".join(lines)


def format_revealed_cards(
    cards: list[dict[str, Any]],
    limit: int = 20,
    include_card_text: bool = False,
) -> str:
    """Format revealed/played cards as a compact list or multi-line list with card descriptions."""
    if not cards:
        return "(none)"
    if include_card_text and any(c.get("text") for c in cards[:limit]):
        lines: list[str] = []
        for c in cards[:limit]:
            suffix = f" x{c['count']}" if c.get("count", 1) > 1 else ""
            text = c.get("text") or ""
            detail = f" — {text}" if text else ""
            lines.append(f"  * [{c['cost']}]{c['name']}{suffix}{detail}")
        if len(cards) > limit:
            lines.append(f"  * ...(+{len(cards) - limit})")
        return "\n".join(lines)

    entries = []
    for c in cards[:limit]:
        suffix = f"x{c['count']}" if c.get("count", 1) > 1 else ""
        entries.append(f"[{c['cost']}]{c['name']}{suffix}")
    if len(cards) > limit:
        entries.append(f"...(+{len(cards) - limit})")
    return ", ".join(entries)


def format_remaining_deck(
    deck_info: DeckInfo,
    drawn_card_ids: dict[str, int],
) -> str:
    """Format remaining cards in the player's deck in a compact, token-efficient summary."""
    remaining = deck_info.compute_remaining(drawn_card_ids)
    if not remaining:
        return "(empty / all original cards drawn)"
    entries = []
    for card in remaining:
        suffix = f"x{card.count}" if card.count > 1 else ""
        entries.append(f"[{card.cost}]{card.name}{suffix}")
    return ", ".join(entries)


def _deck_banner(deck_info: DeckInfo | None, playbook: DeckPlaybook | None) -> str:
    if playbook is not None:
        arch = f" ({playbook.archetype})" if playbook.archetype else ""
        return f"My Deck: {playbook.name}{arch} [{playbook.format_name}]"
    if deck_info is not None:
        return f"My Deck: {deck_info.name} [{deck_info.format_name}, {deck_info.total_cards} cards]"
    return ""


def _should_show_corpses(hero: dict[str, Any], hand: list[dict[str, Any]], board: list[dict[str, Any]]) -> bool:
    cls_lower = str(hero.get("name", "")).lower()
    if "deathknight" in cls_lower or "死亡骑士" in cls_lower:
        return True
    if hero.get("corpses_spent", 0) > 0 or hero.get("has_dk_tourist"):
        return True
    return any("残骸" in (c.get("text") or "") or "Corpse" in (c.get("text") or "") for c in (*hand, *board))


def format_mulligan_state(
    state: dict[str, Any],
    include_card_text: bool = False,
    deck_info: DeckInfo | None = None,
    playbook: DeckPlaybook | None = None,
    *,
    show_entity_ids: bool = False,
) -> str:
    """Render a Mulligan phase snapshot for terminal display and LLM mulligan advice."""
    order_label = (
        "Going First (先手)" if state.get("is_first_player") else "Going Second (后手，含幸运币)"
    )
    lines = [
        "=" * 60,
        "[Mulligan Phase Snapshot]",
        "=" * 60,
        f"Order: {order_label}",
    ]
    banner = _deck_banner(deck_info, playbook)
    if banner:
        lines.append(banner)

    lines.extend(
        [
            "",
            _format_hero_line("My Hero", state["my_hero"], state["my_player"], show_mana=False),
            *_format_hero_extras(state["my_hero"], include_card_text=include_card_text),
            _format_hero_line("Opponent Hero", state["opp_hero"], state["opp_player"], show_mana=False),
            *_format_hero_extras(state["opp_hero"], include_card_text=include_card_text),
            "",
            "- Starting Hand (Mulligan Options):",
            *_format_hand(
                state["my_hand"],
                include_card_text=include_card_text,
                mark_coin=True,
                show_entity_ids=show_entity_ids,
            ),
            "",
            "=" * 60,
        ]
    )
    return "\n".join(lines)


def format_game_state(
    state: dict[str, Any],
    include_card_text: bool = False,
    deck_info: DeckInfo | None = None,
    playbook: DeckPlaybook | None = None,
    *,
    show_entity_ids: bool = False,
) -> str:
    """Render a game state dict into a clean, readable text snapshot."""
    fmt_label = f" | Format: {state['format_type']}" if state.get("format_type") else ""
    lines = [
        "=" * 60,
        "[Game State Snapshot]",
        "=" * 60,
        f"Turn: {state['turn']}{fmt_label}",
    ]
    banner = _deck_banner(deck_info, playbook)
    if banner:
        lines.append(banner)

    opp_arch = state.get("opp_archetype")
    if isinstance(opp_arch, dict) and opp_arch.get("archetype") and opp_arch["archetype"] != "Unknown":
        conf = f" ({opp_arch['confidence']})" if opp_arch.get("confidence") else ""
        warn = f" — 警惕: {opp_arch['burst_warning']}" if opp_arch.get("burst_warning") else ""
        lines.append(f"Opponent Read: {opp_arch['archetype']}{conf}{warn}")

    show_my_corpses = _should_show_corpses(state["my_hero"], state.get("my_hand", []), state.get("my_board", []))
    show_opp_corpses = _should_show_corpses(state["opp_hero"], [], state.get("opp_board", []))

    lines.extend(
        [
            "",
            _format_hero_line(
                "My Hero",
                state["my_hero"],
                state["my_player"],
                show_mana=True,
                show_corpses=show_my_corpses,
            ),
            *_format_hero_extras(state["my_hero"], include_card_text=include_card_text),
            _format_hero_line(
                "Opponent Hero",
                state["opp_hero"],
                state["opp_player"],
                show_mana=False,
                show_corpses=show_opp_corpses,
            ),
            *_format_hero_extras(state["opp_hero"], include_card_text=include_card_text),
        ]
    )

    opp_hand_str = format_opponent_hand_tracking(state.get("opp_hand") or [])
    if opp_hand_str:
        lines.append(f"  Opponent Hand Tracking: {opp_hand_str}")

    secret_lines = format_secret_deductions(state.get("secret_analysis") or [])
    if secret_lines:
        lines.append("  Enemy Secret Deduction:")
        lines.extend(secret_lines)

    lines.extend(
        [
            "",
            "- My Hand:",
            *_format_hand(state["my_hand"], include_card_text=include_card_text, show_entity_ids=show_entity_ids),
            "",
            "- My Board:",
            *_format_board(state["my_board"], include_card_text=include_card_text, show_entity_ids=show_entity_ids),
            "",
            "- Opponent Board:",
            *_format_board(state["opp_board"], include_card_text=include_card_text, show_entity_ids=show_entity_ids),
        ]
    )

    opp_revealed = state.get("opp_revealed_cards") or []
    if opp_revealed:
        lines.append("")
        rendered_revealed = format_revealed_cards(
            opp_revealed,
            limit=15 if include_card_text else 20,
            include_card_text=include_card_text,
        )
        if rendered_revealed.startswith("  *"):
            lines.append("- Opponent Revealed Cards:")
            lines.append(rendered_revealed)
        else:
            lines.append(f"- Opponent Revealed Cards: {rendered_revealed}")

    if deck_info is not None:
        drawn = state.get("my_drawn_card_ids") or {}
        remaining_count = sum(c.count for c in deck_info.compute_remaining(drawn))
        lines.append(f"- My Remaining Deck (~{remaining_count}): {format_remaining_deck(deck_info, drawn)}")

    lines.append("")
    lines.append("=" * 60)
    return "\n".join(lines)


def build_mulligan_prompt(
    state: dict[str, Any],
    playbook: DeckPlaybook | None = None,
    deck_info: DeckInfo | None = None,
    include_card_text: bool = False,
) -> str:
    """Assemble the complete LLM user prompt for opening Match Plan + Mulligan advice."""
    snapshot = format_mulligan_state(
        state,
        include_card_text=include_card_text,
        deck_info=deck_info,
        playbook=playbook,
        show_entity_ids=True,
    )
    sections: list[str] = []
    opp_class = state["opp_hero"]["name"]

    if playbook is not None:
        sections.append("=== 己方套牌本地档案 ===")
        sections.append(playbook.to_mulligan_context(opp_class=opp_class, deck=deck_info))
    elif deck_info is not None:
        sections.append("=== 己方套牌构筑 ===")
        sections.append(f"套牌: {deck_info.name} ({deck_info.hero_class}, {deck_info.format_name})")
        sections.append(deck_info.format_card_list(include_text=False))

    sections.append(snapshot)
    return "\n\n".join(sections)


def build_turn_prompt(
    state: dict[str, Any],
    playbook: DeckPlaybook | None = None,
    deck_info: DeckInfo | None = None,
    match_plan: str = "",
    include_card_text: bool = False,
    *,
    tactical_block: str = "",
    include_legal_options: bool = True,
) -> str:
    """Assemble the complete LLM user prompt for an in-game playable turn."""
    snapshot = format_game_state(
        state,
        include_card_text=include_card_text,
        deck_info=deck_info,
        playbook=playbook,
        show_entity_ids=True,
    )
    sections: list[str] = []
    opp_class = state["opp_hero"]["name"]

    if playbook is not None:
        sections.append("=== 己方套牌理解 ===")
        sections.append(playbook.to_turn_context(opp_class=opp_class))
    elif deck_info is not None:
        sections.append("=== 己方套牌构筑 ===")
        sections.append(f"套牌: {deck_info.name} ({deck_info.hero_class}, {deck_info.format_name})")
        sections.append(deck_info.format_card_list(include_text=False))

    if match_plan.strip():
        sections.append("=== 本局开局确立的核心思路 ===")
        sections.append(match_plan.strip())

    if tactical_block.strip():
        sections.append("=== 确定性战术精算与排序预警 ===")
        sections.append(tactical_block.strip())

    sections.append(snapshot)

    if include_legal_options:
        legal_txt = format_legal_options_for_prompt(state)
        if legal_txt:
            sections.append("=== 当前服务端校验合法动作列表 (严禁推荐列表外的非法操作) ===")
            sections.append(legal_txt)

    return "\n\n".join(sections)


def build_choice_prompt(
    state: dict[str, Any],
    playbook: DeckPlaybook | None = None,
    deck_info: DeckInfo | None = None,
    match_plan: str = "",
    include_card_text: bool = True,
) -> str:
    """Assemble the LLM prompt for an intra-turn Discover / Dredge / E.T.C. / Titan / Starship modal."""
    sections: list[str] = []
    opp_class = state["opp_hero"]["name"]

    if playbook is not None:
        sections.append("=== 己方套牌理解 ===")
        sections.append(playbook.to_turn_context(opp_class=opp_class))
    if match_plan.strip():
        sections.append("=== 本局核心思路 ===")
        sections.append(match_plan.strip())

    sections.append(format_active_choice(state, include_card_text=include_card_text))
    sections.append(
        format_game_state(
            state,
            include_card_text=include_card_text,
            deck_info=deck_info,
            playbook=playbook,
        )
    )
    return "\n\n".join(sections)


def build_match_reflection_summary(
    state: dict[str, Any],
    match_plan: str = "",
    turn_notes: list[str] | None = None,
    include_card_text: bool = False,
) -> str:
    """Build a compact structured match report for post-match AI reflection."""
    outcome = state.get("my_outcome", "unknown")
    outcome_cn = {"won": "胜利 (WON)", "lost": "失败 (LOST)", "tied": "平局 (TIED)"}.get(
        outcome, "未知"
    )
    order = "先手" if state.get("is_first_player") else "后手"
    my_hero = state["my_hero"]
    opp_hero = state["opp_hero"]

    opp_revealed_str = format_revealed_cards(
        state.get("opp_revealed_cards") or [],
        limit=20 if include_card_text else 30,
        include_card_text=include_card_text,
    )
    opp_revealed_block = (
        f"- 对手本局暴露卡牌:\n{opp_revealed_str}"
        if opp_revealed_str.startswith("  *")
        else f"- 对手本局暴露卡牌: {opp_revealed_str}"
    )

    lines = [
        f"- 对局结果: {outcome_cn}",
        f"- 先后手: {order} | 总回合数: Turn {state.get('turn', '?')}",
        f"- 己方英雄 ({my_hero['name']}): 终局 {my_hero['hp']} HP / {my_hero.get('armor', 0)} Armor",
        f"- 对手英雄 ({opp_hero['name']}): 终局 {opp_hero['hp']} HP / {opp_hero.get('armor', 0)} Armor",
        opp_revealed_block,
        f"- 己方本局打出卡牌: {format_revealed_cards(state.get('my_played_cards') or [], limit=30)}",
    ]

    if match_plan.strip():
        lines.extend(["", "- 开局确立的本局思路:", match_plan.strip()])

    if turn_notes:
        lines.extend(["", "- 关键回合轨迹:", *[f"  * {n}" for n in turn_notes[-10:]]])

    return "\n".join(lines)
