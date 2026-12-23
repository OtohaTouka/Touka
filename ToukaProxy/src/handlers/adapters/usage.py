"""用量正規化 SSOT（ADR-0244；model-p1b U1）。

三家 adapter 的 ``extract_usage`` 一律經 :func:`normalized_usage` 回傳同一組四個欄位：
未快取輸入、快取讀、快取寫、輸出。鍵名沿用 ``token_usage.json`` 既有鍵（P20：不加欄位），
累計與稽核照舊讀取。

各家回報方式：

- Anthropic：``input_tokens`` 本來就不含快取，快取讀、寫另列。
- OpenAI（Chat Completions 與 Responses）：``prompt_tokens``／``input_tokens`` 含快取讀
  （``cached_tokens``）與快取寫（``cache_write_tokens``，GPT-5.6 起另有價錢），都要扣掉
  （ADR-0311）。沒回報這個欄位的相容廠商（DeepSeek、xAI）就是 0；有回報的（例如 OpenRouter）
  一樣拆出來。
- Gemini：``promptTokenCount`` 含 ``cachedContentTokenCount``（Google 自動快取），要扣掉；
  Touka 不建顯式快取（ADR-0243），所以沒有快取寫。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from src.utils.token_estimator import IMAGE_TOKENS, estimate_tokens, split_images


def usage_count(value: Any) -> int:
    """廠商回報的 token 數 → 非負整數；None、缺欄或非整數一律 0。"""
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(value, 0)


def split_included_cache(prompt: Any, cached: Any) -> tuple[int, int]:
    """廠商的 prompt 數含快取時拆成 ``(未快取, 快取讀)``；快取量夾在 prompt 以內。"""
    total = usage_count(prompt)
    cache_read = min(usage_count(cached), total)
    return total - cache_read, cache_read


def normalized_usage(
    *, uncached_input: int, cache_read: int, cache_write: int, output: int
) -> tuple[dict[str, int], int, int]:
    """組出 ``extract_usage`` 的共同回傳：``(四欄 dict, 本輪總輸入, 輸出)``。

    本輪總輸入＝未快取＋快取讀＋快取寫，也就是這一輪佔用的 context（context 分解的權威總數）。
    """
    usage = {
        "prompt_tokens": uncached_input,
        "cache_read_input_tokens": cache_read,
        "cache_creation_input_tokens": cache_write,
        "completion_tokens": output,
    }
    return usage, uncached_input + cache_read + cache_write, output


def sent_request(state: Any) -> dict[str, Any]:
    """實際送出的內容（Claude／Responses 在 kwargs，相容 Chat／Gemini 在 payload）。"""
    return {"kwargs": getattr(state, "kwargs", None), "payload": getattr(state, "payload", None)}


def input_reported(usage: dict[str, int] | None) -> bool:
    """有沒有回報輸入；總輸入（含快取）是 0 不可能是真的，當成沒回報。"""
    return any(count for key, count in (usage or {}).items() if key != "completion_tokens")


def estimate_unreported(
    state: Any, output_text: str, reported: dict[str, int] | None
) -> dict[str, int]:
    """廠商沒回報用量：照送出的內容與回覆文字估四欄（已回報的輸出不再估）；只給這一輪的帳，不寫用量檔。"""
    return estimate_partial_usage(
        request=sent_request(state), reported_input=None, reported_output=None,
        output_text="" if (reported or {}).get("completion_tokens") else output_text,
    ).usage


@dataclass(frozen=True)
class PartialUsage:
    """一輪沒完成（取消、逾時、半截串流）時要記的用量；``estimated``＝有欄位是估的。"""

    usage: dict[str, int]
    total_input: int
    estimated: bool


def estimate_partial_usage(
    *,
    request: Any,
    output_text: str,
    reported_input: tuple[int, int, int] | None,
    reported_output: int | None,
) -> PartialUsage:
    """取消、逾時、半截串流（R2、裁定 6）：廠商回報照記；沒回報的輸入用請求、輸出用收到的文字估。"""
    estimated = not any(reported_input or ()) or reported_output is None
    if reported_input is None or not any(reported_input):  # 整份請求估（快取記 0；寧高估）
        rest, images = split_images(request)
        request_text = json.dumps(rest, ensure_ascii=False, default=str)
        reported_input = (estimate_tokens(request_text) + images * IMAGE_TOKENS, 0, 0)
    uncached, cache_read, cache_write = reported_input
    output = estimate_tokens(output_text) if reported_output is None else reported_output
    usage, total_input, _ = normalized_usage(
        uncached_input=uncached, cache_read=cache_read, cache_write=cache_write, output=output
    )
    return PartialUsage(usage, total_input, estimated)
