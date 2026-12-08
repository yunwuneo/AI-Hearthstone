"""Configuration loading and Hearthstone Power.log discovery."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.json"
DEFAULT_SYSTEM_PROMPT = (
    "你是一个顶级的炉石传说职业选手与世界冠军教练，请只用中文回答。"
    "请结合己方套牌核心思路、本局开局确立的计划、确定性斩杀/场攻精算报告、"
    "对手手牌追踪与奥秘排除结果、以及己方剩余牌库，精准判断对手形态并给出本回合最佳操作序列（严格遵守过牌/探底优先、防奥秘探测与随从站位原则），控制在200字以内。"
)
DEFAULT_MULLIGAN_SYSTEM_PROMPT = (
    "你是一个顶级的炉石传说职业选手，请只用中文回答。"
    "当前处于开局换牌阶段，请先结合己方套牌档案、对手职业与先后手，确立本局的整体打法思路，"
    "再据此给出起手换牌建议。请严格按以下两段格式输出，总字数控制在220字以内：\n"
    "【本局核心思路】\n"
    "1-3句明确：我方本局定位（抢节奏/防守反击/凑组件OTK/打资源）、预判对手常见形态、本局核心致胜路线与关键牌。\n"
    "【起手换牌建议】\n"
    "逐张给出每张起手牌（幸运币除外）的保留/替换建议及紧扣本局思路的简短理由。"
)


def resolve_power_log(logs_dir: str, allow_old: bool = False) -> str:
    """
    Given a Hearthstone Logs root directory (or direct Power.log path),
    locate the most recently modified Power.log file (or Power_old.log when allow_old=True).
    """
    if not logs_dir:
        return ""

    if os.path.isfile(logs_dir):
        return logs_dir

    direct = os.path.join(logs_dir, "Power.log")
    if os.path.isfile(direct):
        return direct
    if allow_old:
        direct_old = os.path.join(logs_dir, "Power_old.log")
        if os.path.isfile(direct_old):
            return direct_old

    try:
        entries = os.listdir(logs_dir)
    except OSError:
        return ""

    candidates: list[str] = []
    filenames = ("Power.log", "Power_old.log") if allow_old else ("Power.log",)
    for name in entries:
        subdir = os.path.join(logs_dir, name)
        if not os.path.isdir(subdir):
            continue
        for fname in filenames:
            power_log = os.path.join(subdir, fname)
            if os.path.isfile(power_log):
                candidates.append(power_log)
                break

    if not candidates:
        return ""

    # Sort by modification time (most recently written game log first)
    candidates.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return candidates[0]


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load configuration from config.json and override with .env / environment variables."""
    load_dotenv(PROJECT_ROOT / ".env")

    cfg_file = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    with open(cfg_file, "r", encoding="utf-8") as f:
        cfg: dict[str, Any] = json.load(f)

    logs_dir = os.environ.get("POWER_LOG_PATH", cfg.get("power_log_path", "")).strip()
    cfg["power_log_path"] = resolve_power_log(logs_dir)
    cfg["_logs_dir"] = logs_dir

    cfg["openai_api_key"] = os.environ.get("OPENAI_API_KEY", "").strip()
    if os.environ.get("OPENAI_BASE_URL"):
        cfg["openai_base_url"] = os.environ["OPENAI_BASE_URL"].strip()
    if os.environ.get("OPENAI_MODEL"):
        cfg["openai_model"] = os.environ["OPENAI_MODEL"].strip()

    raw_pid = os.environ.get("MY_PLAYER_ID", "").strip()
    cfg["my_player_id"] = int(raw_pid) if raw_pid.isdigit() else None

    cfg.setdefault("card_locale", "zhCN")
    cfg.setdefault("include_card_text", True)
    cfg.setdefault("poll_interval_seconds", 0.35)
    cfg.setdefault("llm_timeout_seconds", 30.0)
    cfg.setdefault("debug", False)
    cfg.setdefault("system_prompt", DEFAULT_SYSTEM_PROMPT)
    cfg.setdefault("mulligan_system_prompt", DEFAULT_MULLIGAN_SYSTEM_PROMPT)
    cfg.setdefault("auto_reflect", True)

    # Phase 4+ Grandmaster & Human-Like Autoplay defaults
    cfg.setdefault("mode", "coach")  # "coach" | "autoplay" | "semi_auto"
    cfg.setdefault("overlay_enabled", False)
    cfg.setdefault("stream_output", True)
    cfg.setdefault("autoplay_speed", 1.0)
    cfg.setdefault("think_delay_range", [0.42, 1.10])
    cfg.setdefault("auto_queue_next", False)
    cfg.setdefault("intra_turn_reobserve", True)
    cfg.setdefault("max_actions_per_turn", 18)
    cfg.setdefault("use_vision_settle", True)
    cfg.setdefault("heuristic_fallback", True)

    raw_decks_dir = os.environ.get("DECKS_DIR", str(cfg.get("decks_dir", "data/decks"))).strip()
    decks_path = Path(raw_decks_dir)
    if not decks_path.is_absolute():
        decks_path = PROJECT_ROOT / decks_path
    cfg["decks_dir"] = str(decks_path)
    return cfg
