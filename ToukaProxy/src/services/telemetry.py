"""Touka 遙測與效能監控服務 (Telemetry & Monitoring).

本模組負責追蹤系統效能、Token 消耗並進行稽核紀錄。
所有的數據持久化均遵循 MEMORY_APP_DATA_DIR 導航之 SSOT 原則。
"""

import csv
import logging
from pathlib import Path

from src.config import get_app_data_dir  # noqa: TID251 - Whitelisted for legacy background tasks.
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.services.providers import pricing
from src.services.resource_manager import ResourceManager, resource_manager
from src.utils import config_document
from src.utils.time_utils import format_epoch_to_taipei, get_current_epoch

logger = logging.getLogger(__name__)

# 稽核 CSV 的現行欄位（ADR-0291 拿掉 e_index）。既有檔沿用自己的表頭：表頭還有 e_index 時，
# 新列在那一欄補空值，後面的欄才對得上。
_AUDIT_HEADERS = [
    "timestamp", "request_id", "agent_id", "provider",
    "total_ms", "local_ms", "network_ms", "pure_gen_ms",
    "input_tokens", "output_tokens", "cost_usd", "rate_source",
]
_LEGACY_E_INDEX_COLUMN = "e_index"
_HEADER_PROBE_BYTES = 4096

_USAGE_KEYS = (
    "prompt_tokens", "completion_tokens",
    "cache_read_input_tokens", "cache_creation_input_tokens",
)
_SECONDS_PER_DAY = 86_400
# token_usage.json 每個用途留幾天的每日用量；畫面看最近 CACHE_HIT_WINDOW_DAYS 天（ADR-0311）。
DAILY_USAGE_RETENTION_DAYS = 14
CACHE_HIT_WINDOW_DAYS = 7
_CACHE_HIT_DECIMALS = 4


def estimate_cost_usd(
    prompt_tokens: int,
    completion_tokens: int,
    *,
    model: str | None = None,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> float:
    """估算一段用量的美元成本（SSOT：費率查 pricing registry，per-model）。

    費率來源：``config/model_pricing.json`` 覆蓋 → 內建表 → 保守 fallback（見 ``pricing``）。
    ``cache_*`` 未在費率表設定時沿用 input 價（保持重構前行為）。

    Args:
        prompt_tokens: 輸入 token 數。
        completion_tokens: 輸出 token 數。
        model: 模型 ID（決定費率；None／未知 → 保守 fallback）。
        cache_read_tokens: 快取讀取 token 數（選填）。
        cache_write_tokens: 快取寫入 token 數（選填）。

    Returns:
        float: 估算成本（USD，四捨五入至 6 位）。
    """
    rate = pricing.get_pricing(model)
    return rate.cost_usd(
        prompt_tokens, completion_tokens, cache_read_tokens, cache_write_tokens
    )


def _usage_counts(usage_dict: dict) -> tuple[int, int, int, int]:
    """（未快取輸入, 輸出, 快取讀, 快取寫）；舊鍵 input/output_tokens 照舊相容。"""
    return (
        usage_dict.get("prompt_tokens", usage_dict.get("input_tokens", 0)),
        usage_dict.get("completion_tokens", usage_dict.get("output_tokens", 0)),
        usage_dict.get("cache_read_input_tokens", 0),
        usage_dict.get("cache_creation_input_tokens", 0),
    )


def usage_cost_usd(usage_dict: dict, *, model: str | None = None) -> float:
    """一個請求的四欄用量 dict 的成本，含快取讀寫（ADR-0244）。"""
    pt, ct, cr, cw = _usage_counts(usage_dict)
    return estimate_cost_usd(pt, ct, model=model, cache_read_tokens=cr, cache_write_tokens=cw)


def is_long_prompt(usage_dict: dict, *, model: str | None = None) -> bool:
    """這一個請求是否落在長提示檔（r55：Haiku 5.5 提示長度含快取讀寫超過門檻）。"""
    pt, _, cr, cw = _usage_counts(usage_dict)
    rate = pricing.get_pricing(model)
    return rate.for_prompt(pt + cr + cw) is not rate


def run_cost_usd(totals: dict, long_totals: dict, *, model: str | None = None) -> float:
    """整次 run 金額：長檔那幾輪的加總照長檔費率、其餘照基本費率，各算一次再相加。

    不拿多輪加總去選檔（r55）。沒分檔的型號 ``long_totals`` 永遠是空的，結果等於
    ``usage_cost_usd(totals)``。
    """
    rate = pricing.get_pricing(model)
    short = {key: value - long_totals.get(key, 0) for key, value in totals.items()}
    cost = rate.flat_cost_usd(*_usage_counts(short))
    if long_totals:
        long_rate = rate.long_prompt[1] if rate.long_prompt is not None else rate
        cost += long_rate.flat_cost_usd(*_usage_counts(long_totals))
    return round(cost, 6)


def _today() -> int:
    """今天是 UTC 的第幾天。"""
    return int(get_current_epoch() // _SECONDS_PER_DAY)


def _count(value: object) -> int:
    """檔案裡的一個用量數字；壞掉的當 0。"""
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _day_number(key: str) -> int:
    """每日用量的鍵轉成數字；壞掉的回 -1（落在任何區間外）。"""
    try:
        return int(key)
    except ValueError:
        return -1


def _buckets_between(daily: object, first_day: int, last_day: int) -> dict[str, dict]:
    """``daily`` 裡落在這段日子、形狀正確的每日用量；其餘略過。"""
    if not isinstance(daily, dict):
        return {}
    return {
        day: bucket
        for day, bucket in daily.items()
        if isinstance(bucket, dict) and first_day <= _day_number(day) <= last_day
    }


def _add_today(stats: dict, counts: tuple[int, int, int, int]) -> None:
    """把這次用量加進今天，太舊的修剪掉。

    ``daily`` 壞掉只重建，不能擋住累計（預算上限靠累計）。
    """
    today = _today()
    daily = _buckets_between(stats.get("daily"), today - DAILY_USAGE_RETENTION_DAYS + 1, today)
    bucket = daily.get(str(today), {})
    daily[str(today)] = {
        key: _count(bucket.get(key)) + count
        for key, count in zip(_USAGE_KEYS, counts, strict=True)
    }
    stats["daily"] = daily


def cache_hit_rates(usage: object) -> dict[str, float | None]:
    """近幾天各用途的快取命中率：快取讀 ÷（未快取輸入＋快取讀＋快取寫）；沒有輸入回 None。

    用途就是 ``token_usage.json`` 的鍵，可能是廠商、旁路用途或自訂連線（ADR-0311）。
    """
    if not isinstance(usage, dict):
        return {}
    today = _today()
    rates: dict[str, float | None] = {}
    for label, stats in usage.items():
        if not isinstance(stats, dict):
            continue
        buckets = _buckets_between(
            stats.get("daily"), today - CACHE_HIT_WINDOW_DAYS + 1, today
        ).values()
        prompt, read, write = (
            sum(_count(bucket.get(key)) for bucket in buckets)
            for key in ("prompt_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        )
        total = prompt + read + write
        rates[label] = round(read / total, _CACHE_HIT_DECIMALS) if total else None
    return rates


def _usage_so_far(path: Path, provider: str) -> dict:
    """要接著累計的統計（ADR-0361 修訂）；暫時打不開就丟例外，這次不記、舊的累計留著。

    整份讀不懂時先留 ``.bak`` 再從空的開始：一直不記的話，花費總量上限就不會擋了。只有這個用途
    寫壞時只重建它，其他用途的累計不動。
    """
    try:
        stats = config_document.read_for_update(path)
    except ToukaException as exc:
        if exc.code is not ErrorCode.CONFIG_UNREADABLE:
            raise
        stats = None
    if stats is None or not isinstance(stats.get(provider, {}), dict):
        resource_manager.copy_file(path, path.with_name(f"{path.name}.bak"))
        stats = {label: value for label, value in (stats or {}).items() if label != provider}
    return stats


def accumulate_token_usage(
    identity: AgentIdentity | str,
    provider: str,
    usage_dict: dict,
    *,
    model: str | None = None,
) -> None:
    """累計並持久化 Token 消耗數據 (Identity SSOT).

    不再記 E-Index（ADR-0291）；舊檔裡已有的 ``e_index_history`` 原樣留著。
    """
    agent_id = identity.agent_id if isinstance(identity, AgentIdentity) else identity
    try:
        stats_dir = resource_manager.get_stats_path(identity) if isinstance(identity, AgentIdentity) else None
        
        if not stats_dir:
            # 如果是背景系統任務且無身分，回傳全域目錄 (暫時相容)
            stats_dir = Path(get_app_data_dir()) / "stats"
            resource_manager.make_dir(stats_dir)

        file_path = Path(stats_dir) / "token_usage.json"

        current_stats = _usage_so_far(file_path, provider)
        if provider not in current_stats:
            current_stats[provider] = {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "total_cost_usd": 0.0,
            }

        p_stats = current_stats[provider]
        # Ensure keys exist for older stat files
        for key in [
            "prompt_tokens",
            "completion_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
        ]:
            if key not in p_stats:
                p_stats[key] = 0

        this_pt = usage_dict.get("prompt_tokens", usage_dict.get("input_tokens", 0))
        this_ct = usage_dict.get(
            "completion_tokens", usage_dict.get("output_tokens", 0)
        )
        this_cr = usage_dict.get("cache_read_input_tokens", 0)
        this_cw = usage_dict.get("cache_creation_input_tokens", 0)
        p_stats["prompt_tokens"] += this_pt
        p_stats["completion_tokens"] += this_ct
        p_stats["cache_read_input_tokens"] += this_cr
        p_stats["cache_creation_input_tokens"] += this_cw
        _add_today(p_stats, (this_pt, this_ct, this_cr, this_cw))

        # 成本「逐回合增量累計」（ssot-1）：每回合以當回合 token × 該模型費率算出後累加，
        # 不再從累計桶用單一費率重算。如此（a）同供應商多模型不互相污染、
        # （b）日後改費率不回溯重算歷史。cache token 一併計入（ssot-2；非獨立計費的供應商
        # 因費率 None 不另計）。SSOT：estimate_cost_usd。
        turn_cost = estimate_cost_usd(
            this_pt,
            this_ct,
            model=model,
            cache_read_tokens=this_cr,
            cache_write_tokens=this_cw,
        )
        p_stats["total_cost_usd"] = round(
            float(p_stats.get("total_cost_usd", 0.0)) + turn_cost, 6
        )

        resource_manager.make_dir(Path(file_path).parent)
        resource_manager.write_json(file_path, current_stats, indent=2)
    except Exception as e:
        logger.error(f"❌ Failed to accumulate token usage for {agent_id}: {e}")


def log_usage_audit(
    identity: AgentIdentity | str,
    request_id: str,
    provider: str,
    latency_info: dict,
    usage_dict: dict,
    *,
    model: str | None = None,
    cost_usd: float | None = None,
) -> None:
    """將效能與成本數據寫入 CSV 稽核日誌 (Identity SSOT).

    ``cost_usd`` 有值就照寫（整次 run 由呼叫端按檔算好，r55）；None 照舊由用量算。
    """
    agent_id = identity.agent_id if isinstance(identity, AgentIdentity) else identity
    try:
        stats_dir = resource_manager.get_stats_path(identity) if isinstance(identity, AgentIdentity) else None
        
        if not stats_dir:
            stats_dir = Path(get_app_data_dir()) / "stats"
            resource_manager.make_dir(stats_dir)

        csv_file = Path(stats_dir) / "usage_audit.csv"

        in_tokens = usage_dict.get("prompt_tokens", usage_dict.get("input_tokens", 0))
        out_tokens = usage_dict.get("completion_tokens", usage_dict.get("output_tokens", 0))
        # 殺重複硬編碼（ssot-4）：一律走 estimate_cost_usd（SSOT）。model 預設 None，
        # 故簽章變更原子化——絕不會因 model 未定義而拋例外、靜默漏記稽核列。
        # cost_usd 含快取讀寫（ADR-0244 決定 A5、P20）。
        cost = usage_cost_usd(usage_dict, model=model) if cost_usd is None else cost_usd
        # rate_source（security-3）：成本來源（override、builtin，或粗估的 family、fallback），
        # 讓 append-only 稽核帳本事後可分辨哪些成本可信。
        rate_source = pricing.resolve(model)[1]

        row = [
            format_epoch_to_taipei(get_current_epoch())[0],
            request_id, agent_id, provider,
            latency_info.get("total_ms", 0), latency_info.get("local_ms", 0),
            latency_info.get("network_ms", 0), latency_info.get("pure_gen_ms", 0),
            in_tokens, out_tokens, f"{cost:.6f}", rate_source,
        ]
        existing_header = _existing_audit_header(resource_manager, csv_file)
        if _LEGACY_E_INDEX_COLUMN in existing_header:
            row.insert(existing_header.index(_LEGACY_E_INDEX_COLUMN), "")

        resource_manager.append_csv_row(csv_file, row, headers=_AUDIT_HEADERS)
    except Exception as e:
        logger.error(f"Failed to write usage audit: {e}")


def _existing_audit_header(resource_manager: ResourceManager, csv_file: Path) -> list[str]:
    """既有稽核檔的表頭，只讀開頭幾 KB；檔案不存在或沒有表頭時回空清單。"""
    if not resource_manager.exists(csv_file):
        return []
    head = resource_manager.read_file_prefix(csv_file, _HEADER_PROBE_BYTES)
    lines = head.decode("utf-8-sig", errors="replace").splitlines()
    return next(csv.reader(lines[:1]), [])
