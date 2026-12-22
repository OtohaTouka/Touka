# ruff: noqa
"""Vulture 白名單 — 告知 vulture 哪些是刻意保留的符號。

此檔案由 `scripts/guard_dead_code.py` 與 `scripts/lint_ratchet.py` 傳入 vulture 作為「白名單輸入」。
每當 vulture 誤報某個符號時，在此加一行「引用」以消除誤報。

常見誤報類別：
- FastAPI 路由函式（被 @router.get 裝飾而非直接呼叫）
- Pydantic 模型欄位（透過 JSON 動態讀寫）
- Protocol 介面方法（由子類別實作）
- pytest fixtures（被 pytest 自動發現）
- __all__ 中聲明的公開 API

用法：
    vulture ToukaProxy/src ToukaMemory/src ToukaHeartbeat ToukaDispatch ToukaLocal scripts/vulture_whitelist.py --min-confidence 80
"""

# ADR-0069 Phase B — Judge Protocol 介面參數（由 Phase D 的 ModelJudge 實作使用；
# 本階段僅 NoopJudge 哨兵，故 vulture 於介面宣告處誤判 artifact_md 未用）。
artifact_md

# ADR-0312：urllib 處理轉址時呼叫的覆寫方法，程式裡沒有人直接呼叫。
redirect_request

# ADR-0353 PR 3c-1：urllib 送 http 請求時呼叫的覆寫方法（小幫手每個請求的整體截止時間）。
http_open

# ADR-0337：Starlette CORSMiddleware 在預檢與一般回應時呼叫的覆寫方法，程式裡沒有人直接呼叫。
is_allowed_origin

# ADR-0352：管理員重設的主機指令 `ToukaProxy/scripts/step_up_reset.py` 呼叫（vulture 不掃 scripts/）；
# 寫請求檔與 Proxy 套用請求放在同一個服務，請求的格式與位置只有一份。
new_reset_request
write_reset_request

# huggingface_hub 2.x 下載時對 tqdm_class 呼叫的進度方法（embedding_service._DownloadProgress，ADR-0314）；
# 程式裡沒有人直接呼叫。
set_postfix_str
set_transfer_postfix_str
update_transfer
