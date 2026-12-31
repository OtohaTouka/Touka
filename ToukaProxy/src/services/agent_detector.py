"""對話目標代理人偵測器 (Agent Target Detector).

負責分析對話上下文或模型名稱，動態偵測並歸一化目標代理人 ID (Identity Unification)。
"""

import logging
import re
from typing import Any

from src.utils import config_utils

logger = logging.getLogger(__name__)


def _names(soul: str, aliases: Any) -> list[str]:
    """編號與別名（小寫）；寫壞的別名（不是清單、不是文字、空白）不算."""
    listed = aliases if isinstance(aliases, list) else []
    return [soul.lower(), *(a.lower() for a in listed if isinstance(a, str) and a.strip())]


def _times_named(name: str, text: str) -> int:
    """名字在文字裡出現幾次；頭尾是英數字時，前後不能緊接英數字或底線（announcement 不是 Ann）."""
    before = r"(?<![a-z0-9_])" if re.match(r"[a-z0-9_]", name) else ""
    after = r"(?![a-z0-9_])" if re.search(r"[a-z0-9_]\Z", name) else ""
    return len(re.findall(before + re.escape(name) + after, text))


def detect_target_agent(messages: list[Any], model_name: str = "") -> str | None:
    """從對話內容或模型名稱中動態偵測目標 Agent (SSOT 歸一化版)"""
    # 1. 載入註冊表並建立歸一化映射表
    registry = config_utils.read_config_json("agents_registry.json") or {}
    names = {agent_id: _names(agent_id, aliases) for agent_id, aliases in registry.items()}

    # 建立歸一化字典 (例如: {"alice": "Alice", "bob": "Bob"})
    norm_map = {name: agent_id for agent_id, own in names.items() for name in own}

    # 2. 優先從模型名稱識別
    if model_name:
        clean_model = model_name.split(":")[-1]  # 處理 toukasoul: 前綴
        low_model = clean_model.lower()

        # 檢查是否為 toukasoulXXX 格式
        if low_model.startswith("toukasoul") and len(low_model) > 9:
            extracted_id = low_model[9:]
            if extracted_id in norm_map:
                return norm_map[extracted_id]
            return None

        # 檢查是否精確匹配 Agent ID 或別名
        if low_model in norm_map:
            return norm_map[low_model]

    # 3. 從對話內容偵測
    context_parts: list[str] = []
    current_length: int = 0

    for m in reversed(messages):
        role = getattr(m, "role", "") if not isinstance(m, dict) else m.get("role", "")
        if role in ["user", "system", "assistant"]:
            content = (
                getattr(m, "content", "")
                if not isinstance(m, dict)
                else m.get("content", "")
            )

            text = ""
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                # 串聯所有文字型區塊
                text = " ".join(
                    [
                        block.get("text", "")
                        for block in content
                        if isinstance(block, dict) and block.get("type") == "text"
                    ]
                )
            elif isinstance(content, dict):
                text = content.get("text", "")

            if text:
                context_parts.append(text.lower())
                current_length += len(text)
            if current_length > 2000:
                break

    full_text = "\n".join(context_parts)

    # 計分制：編號與別名各算一次；一次都沒出現就回 None，同分取註冊表前面的
    scores = {
        agent_id: sum(_times_named(name, full_text) for name in own)
        for agent_id, own in names.items()
    }
    best_agent_id = max(scores, key=lambda agent_id: scores[agent_id], default=None)
    return best_agent_id if best_agent_id and scores[best_agent_id] else None
