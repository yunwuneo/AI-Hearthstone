"""OpenAI-compatible LLM coach & autonomous Grandmaster planner with streaming, structured JSON actions, and vision."""

from __future__ import annotations

from collections.abc import Callable
import json
import re
from typing import TYPE_CHECKING, Any

from openai import OpenAI

if TYPE_CHECKING:
    from .deck import DeckInfo
    from .playbook import DeckPlaybook

DECK_ANALYSIS_SYSTEM_PROMPT = (
    "你是一个顶级的炉石传说职业选手与构筑大师，请只用中文分析，并严格输出一个合法的 JSON 对象（不要包含多余解释）。\n"
    "根据用户提供的完整卡表（含卡牌效果与备牌/模块）以及历史沉淀（如有），深度理解这套牌的打法并输出以下 JSON 字段：\n"
    "{\n"
    '  "archetype": "卡组形态/流派名称（如：宇宙防战、星灵灌注法、任务术）",\n'
    '  "core_strategy": "多行要点（每行以 - 开头）：套牌定位、主要致胜路线（Win Conditions）、核心Combo与关键组件、备牌（如牛头人酋长/奇利亚斯）使用时机、资源与节奏原则",\n'
    '  "mulligan_guide": "多行要点（每行以 - 开头）：必留牌、看先后手/快慢速对手的选留牌、通常不留的牌",\n'
    '  "matchups": {\n'
    '    "Aggro": "面对快攻套牌的核心思路与关键解牌/留牌",\n'
    '    "Control": "面对慢速/控制套牌的核心致胜思路",\n'
    '    "Combo": "面对组合技/OTK套牌的压制或破坏手段（如脏鼠等）"\n'
    "  }\n"
    "}\n"
    "要求精炼、实战导向、直击要害，避免泛泛而谈。"
)

REFLECTION_SYSTEM_PROMPT = (
    "你是一个顶级的炉石传说职业选手兼复盘教练，请只用中文输出，并严格返回一个合法的 JSON 对象（不要包含多余文字）。\n"
    "根据己方套牌当前本地档案与刚结束的这局实战记录（含对手暴露卡牌、开局思路、终局结果），"
    "提炼真正有长期复用价值的对局认知，沉淀到本地套牌档案中。\n"
    "输出 JSON 字段：\n"
    "{\n"
    '  "summary": "2-3句本局简短复盘（指出对手形态、胜负关键点或改进方向）",\n'
    '  "lesson": "1-2句凝练的可复用实战经验（避免流水账，聚焦下次再遇到同类对局怎么打更好）",\n'
    '  "matchup_tips": "针对本局对手职业更新后的精简对局要点（多行以 - 开头；整合原有该职业要点与本局新发现，控制在5条以内）",\n'
    '  "strategy_update": "可选，仅当发现了套牌通用打法/Combo的新认知时填1句，否则填空字符串",\n'
    '  "mulligan_update": "可选，仅当发现了通用留牌的新认知时填1句，否则填空字符串"\n'
    "}"
)

STRUCTURED_MULLIGAN_SYSTEM_PROMPT = (
    "你是一个顶级的炉石传说世界冠军选手，请只用中文思考并严格输出一个合法 JSON 对象（不要输出多余解释）。\n"
    "当前处于起手换牌（Mulligan）阶段。请先确立本局核心思路，再决定保留哪些起手牌（幸运币不可替换，忽略即可）。\n"
    "输出 JSON 格式：\n"
    "{\n"
    '  "match_plan": "1-3句明确我方定位、预判对手形态、核心致胜路线与关键牌",\n'
    '  "keep_entity_ids": [保留卡牌的整数 entity_id 列表],\n'
    '  "coach_summary": "面向玩家的精炼中文留换牌说明（逐张说明保留/替换及理由）"\n'
    "}"
)

STRUCTURED_CHOICE_SYSTEM_PROMPT = (
    "你是一个顶级的炉石传说世界冠军选手，请只用中文分析并严格输出一个合法 JSON 对象（不要输出多余解释）。\n"
    "当前处于弹窗选择阶段（发现 / 探底 / 牛头人备牌 / 泰坦技能 / 星舰发射 / 抉择）。\n"
    "请紧密结合己方套牌致胜思路、当前费用节奏、场面压力与剩余牌库选出最优项，输出 JSON：\n"
    "{\n"
    '  "choice_index": 0,\n'
    '  "entity_id": 123,\n'
    '  "reason": "1-2句精炼选择理由",\n'
    '  "coach_summary": "【弹窗决策】推荐选择第 X 项「卡牌名」：简明理由"\n'
    "}"
)

STRUCTURED_TURN_SYSTEM_PROMPT = (
    "你是一个顶级的炉石传说世界冠军选手，请只用中文分析并严格输出一个合法 JSON 对象（不要输出任何多余解释）。\n"
    "请严格遵守以下大师铁律：\n"
    "1. **绝对合法性**：只能从「当前服务端校验合法动作列表」中选择 `entity_id`、`sub_option` 与合法 `target_id`，严禁编造费用不足或目标非法的动作。\n"
    "2. **斩杀优先**：若「确定性战术精算」已给出确定斩杀（且非必卡冰箱败局），直接采纳斩杀序列！\n"
    "3. **信息优先**：除非触发连击/压轴/流放或护目镜0甲等前置条件，**先执行抽牌/发现/探底/看牌动作**！注意：当你的序列包含过牌、发现、随机效果或探测敌方奥秘时，系统会在执行完该步后自动重新观察新局面并再次询问你，因此无需盲猜后续未知抽牌。\n"
    "4. **防奥秘与站位**：敌方有奥秘时先用低价值牌/频率按探测建议试探；打出随从/地标可通过 `position`（1..场面数+1）指定站位（地标/休眠/圣盾放中间防顺劈）。\n"
    "输出 JSON 结构：\n"
    "{\n"
    '  "opponent_read": "1句判断对手形态与下回合威胁",\n'
    '  "match_plan_update": "可选，若本局核心计划需随局势调整则填1句，否则填空字符串",\n'
    '  "coach_summary": "面向玩家的精炼中文回合策略总结（150字以内，按1/2/3列出关键步骤）",\n'
    '  "actions": [\n'
    "    {\n"
    '      "kind": "PLAY_CARD | FORGE | TRADE | HERO_POWER | USE_LOCATION | TITAN_ABILITY | LAUNCH_STARSHIP | ATTACK | END_TURN",\n'
    '      "entity_id": 123,\n'
    '      "card_name": "卡牌或攻击者名称",\n'
    '      "sub_option": -1,\n'
    '      "target_id": 0,\n'
    '      "position": 0,\n'
    '      "reason": "简短意图"\n'
    "    }\n"
    "  ]\n"
    "}"
)

VISION_BOARD_SYSTEM_PROMPT = (
    "你是一个炉石传说客户端视觉助手。请观察当前炉石客户端截图，判断画面所处状态并只输出合法 JSON：\n"
    "{\n"
    '  "screen_state": "GAMEPLAY | MULLIGAN | CHOICE_MODAL | POST_GAME | RECONNECT_POPUP | DIALOG_POPUP | MAIN_MENU | RANKED_QUEUE | UNKNOWN",\n'
    '  "summary": "画面简述",\n'
    '  "suggested_click_bx_by": [0.5, 0.5]\n'
    "}"
)

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_PLAN_SECTION_RE = re.compile(
    r"【本局核心思路】\s*(.*?)(?=【起手换牌建议】|【换牌建议】|【留牌建议】|\Z)",
    re.DOTALL,
)


def parse_json_response(raw_text: str) -> dict[str, Any]:
    """Extract a JSON object from an LLM response, tolerating markdown code fences and reasoning preambles."""
    text = (raw_text or "").strip()
    if not text:
        return {}

    # Strip <think>...</think> blocks emitted by reasoning models if present
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()

    candidates = [cleaned, text]
    for src in (cleaned, text):
        fence_match = _FENCE_RE.search(src)
        if fence_match:
            candidates.insert(0, fence_match.group(1).strip())
        first_brace = src.find("{")
        last_brace = src.rfind("}")
        if first_brace != -1 and last_brace > first_brace:
            candidates.append(src[first_brace : last_brace + 1])

    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    return {}


def extract_match_plan(mulligan_advice: str) -> str:
    """
    Extract the opening Match Plan section from Mulligan advice so subsequent turns
    stay aligned with the strategy established at the start of the game.
    """
    text = (mulligan_advice or "").strip()
    if not text:
        return ""

    match = _PLAN_SECTION_RE.search(text)
    if match:
        extracted = match.group(1).strip()
        if extracted:
            return extracted

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "\n".join(lines[:3])


class AICoach:
    """Reusable OpenAI-compatible client for Hearthstone coaching, structured action planning, vision, and reflection."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        api_key = cfg.get("openai_api_key", "")
        if not api_key:
            raise ValueError("OPENAI_API_KEY is not set. Please configure it in .env.")

        self.model = cfg["openai_model"]
        self.system_prompt = cfg["system_prompt"]
        self.mulligan_system_prompt = cfg.get("mulligan_system_prompt", self.system_prompt)
        self.default_timeout = float(cfg.get("llm_timeout_seconds", 30.0))
        self.client = OpenAI(
            api_key=api_key,
            base_url=cfg.get("openai_base_url", "https://api.openai.com/v1"),
            timeout=self.default_timeout,
        )

    def ask(
        self,
        prompt_text: str,
        system_prompt: str | None = None,
        *,
        timeout: float | None = None,
    ) -> str:
        kwargs: dict[str, Any] = {}
        if timeout is not None:
            kwargs["timeout"] = timeout
        resp = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": system_prompt or self.system_prompt},
                {"role": "user", "content": prompt_text},
            ],
            **kwargs,
        )
        content = resp.choices[0].message.content
        return content.strip() if content else "(empty response)"

    def ask_stream(
        self,
        prompt_text: str,
        system_prompt: str | None = None,
        *,
        on_chunk: Callable[[str], None] | None = None,
        timeout: float | None = None,
    ) -> str:
        """Stream LLM response chunks for low-latency terminal & Overlay HUD feedback, falling back cleanly if unsupported."""
        if on_chunk is None:
            return self.ask(prompt_text, system_prompt=system_prompt, timeout=timeout)

        kwargs: dict[str, Any] = {"stream": True}
        if timeout is not None:
            kwargs["timeout"] = timeout

        try:
            stream = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": system_prompt or self.system_prompt},
                    {"role": "user", "content": prompt_text},
                ],
                **kwargs,
            )
            chunks: list[str] = []
            for part in stream:
                choices = getattr(part, "choices", None)
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                piece = getattr(delta, "content", None) if delta is not None else None
                if piece:
                    chunks.append(piece)
                    on_chunk(piece)
            full = "".join(chunks).strip()
            return full if full else "(empty response)"
        except Exception:
            full = self.ask(prompt_text, system_prompt=system_prompt, timeout=timeout)
            if full:
                on_chunk(full)
            return full

    def ask_mulligan_and_plan(
        self,
        prompt_text: str,
        system_prompt: str | None = None,
        *,
        on_chunk: Callable[[str], None] | None = None,
    ) -> tuple[str, str]:
        """Ask for both opening Match Plan and Mulligan decisions; return (full_advice, match_plan)."""
        advice = self.ask_stream(
            prompt_text,
            system_prompt=system_prompt or self.mulligan_system_prompt,
            on_chunk=on_chunk,
        )
        match_plan = extract_match_plan(advice)
        return advice, match_plan

    def ask_structured_mulligan(
        self,
        prompt_text: str,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Return structured Mulligan decision (`match_plan`, `keep_entity_ids`, `coach_summary`)."""
        raw = self.ask(
            prompt_text,
            system_prompt=STRUCTURED_MULLIGAN_SYSTEM_PROMPT,
            timeout=timeout,
        )
        parsed = parse_json_response(raw)
        if not parsed:
            return {
                "match_plan": extract_match_plan(raw),
                "keep_entity_ids": None,
                "coach_summary": raw,
            }
        return parsed

    def ask_structured_choice(
        self,
        prompt_text: str,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Return structured modal choice decision (`choice_index`, `entity_id`, `reason`, `coach_summary`)."""
        raw = self.ask(
            prompt_text,
            system_prompt=STRUCTURED_CHOICE_SYSTEM_PROMPT,
            timeout=timeout,
        )
        return parse_json_response(raw)

    def ask_structured_turn(
        self,
        prompt_text: str,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Return structured intra-turn action sequence (`opponent_read`, `coach_summary`, `actions`)."""
        raw = self.ask(
            prompt_text,
            system_prompt=STRUCTURED_TURN_SYSTEM_PROMPT,
            timeout=timeout,
        )
        parsed = parse_json_response(raw)
        if not parsed:
            return {"coach_summary": raw, "actions": []}
        return parsed

    def ask_vision_board(
        self,
        png_data_url: str,
        question: str = "请识别当前炉石画面状态及如有弹窗应点击的位置。",
        *,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        """Inspect a live Hearthstone client screenshot via OpenAI multimodal `image_url` message."""
        resp = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": VISION_BOARD_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": question},
                        {"type": "image_url", "image_url": {"url": png_data_url}},
                    ],
                },
            ],
            timeout=timeout,
        )
        content = resp.choices[0].message.content or ""
        return parse_json_response(content) or {"screen_state": "UNKNOWN", "summary": content.strip()}

    def analyze_deck(
        self,
        deck: DeckInfo,
        existing: DeckPlaybook | None = None,
        card_diff: str = "",
    ) -> dict[str, Any]:
        """Analyze a full Hearthstone decklist (with card text & sideboards) into a structured playbook."""
        parts = [
            f"套牌名称: {deck.name}",
            f"职业: {deck.hero_class} | 模式: {deck.format_name} | 总卡数: {deck.total_cards}",
            "",
            "=== 完整卡表（含卡牌效果与备牌） ===",
            deck.format_card_list(include_text=True),
        ]
        if existing is not None and existing.is_analyzed:
            parts.extend(
                [
                    "",
                    "=== 原有本地玩法理解（请保留有效经验并结合变动微调） ===",
                    f"原形态: {existing.archetype}",
                    existing.core_strategy,
                    "",
                    "原留牌指南:",
                    existing.mulligan_guide,
                ]
            )
            if card_diff:
                parts.extend(["", f"本次构筑变动: {card_diff}"])

        raw = self.ask("\n".join(parts), system_prompt=DECK_ANALYSIS_SYSTEM_PROMPT)
        parsed = parse_json_response(raw)
        if not parsed:
            return {
                "archetype": deck.name,
                "core_strategy": raw,
                "mulligan_guide": "",
                "matchups": {},
            }
        return parsed

    def reflect_match(
        self,
        playbook: DeckPlaybook,
        opp_class: str,
        match_summary: str,
    ) -> dict[str, Any]:
        """Generate concise post-match reflection and structured playbook updates."""
        existing_matchup = playbook.get_matchup_tip(opp_class) or "（暂无）"
        prompt_parts = [
            f"=== 己方套牌当前档案: {playbook.name} ({playbook.archetype or playbook.hero_class}) ===",
            "【核心玩法】",
            playbook.core_strategy or "（暂无）",
            "",
            "【通用留牌】",
            playbook.mulligan_guide or "（暂无）",
            "",
            f"【当前对阵 {opp_class} 要点】",
            existing_matchup,
            "",
            "=== 本局实战记录 ===",
            match_summary,
        ]
        raw = self.ask("\n".join(prompt_parts), system_prompt=REFLECTION_SYSTEM_PROMPT)
        parsed = parse_json_response(raw)
        if not parsed:
            return {
                "summary": raw,
                "lesson": raw.splitlines()[0].strip() if raw else "",
                "matchup_tips": "",
                "strategy_update": "",
                "mulligan_update": "",
            }
        return parsed
