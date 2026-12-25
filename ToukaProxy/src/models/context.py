"""PipelineContext (Context SSOT)

此模型為 ToukaProxy Pipeline 傳遞參數的強型別容器。
實作了字典魔術方法 (__getitem__, __setitem__ 等) 以保證向後相容性，
避免破壞現有各層中直接透過 ctx["key"] 存取資料的寫法。
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, InstanceOf

from .advertised_tools import AdvertisedTools
from .identity import AgentIdentity


class PipelineContext(BaseModel):
    """代理人處理管線的統一上下文容器。"""

    model_config = ConfigDict(extra="allow", arbitrary_types_allowed=True)
    
    # 基礎請求資訊
    request_id: str | None = Field(default=None, description="請求追蹤 ID")
    t0: float | None = Field(default=None, description="請求開始時間 (Epoch)")
    session_id: str | None = Field(default=None, description="對話會話 ID")
    
    # 身分識別資訊
    agent_id: str | None = Field(default=None, description="辨識出的 Agent ID")
    is_toukasoul: bool = Field(default=False, description="是否為 L1 靈魂")
    is_custom: bool = Field(default=False, description="是否為 L2 自定義模型")
    identity: AgentIdentity | None = Field(default=None, description="已驗證的 Agent 身份物件")
    human_principal_id: str | None = Field(
        default=None,
        description="Gate 1 原始人類 principal；身分代打後仍保留供 OAuth/handle 隔離",
    )
    
    # 權限與工具資訊
    auth_level: str | None = Field(
        default=None, description="模式 (Manual, Auto, YOLO)"
    )
    desired_tools: list[str] | None = Field(default=None, description="預期啟用的工具名稱清單")
    
    # 任務與環境資訊
    mission_awareness: Any | None = Field(default=None, description="任務看板感知物件")

    # Tier 1（可讀拒絕）：Gate 1 過濾的觀測資料
    denied_tools: list[dict[str, str]] | None = Field(
        default=None,
        description="Gate 1 政策拒絕或暫時用不到的工具（{tool, reason}；後者另帶 kind）",
    )
    tools_filtered: bool = Field(default=False, description="Gate 1 是否過濾了任何 builtin 工具")

    # 無痕模式（HAX G17，ADR-0086）：零殘留對話旗標
    incognito: bool = Field(default=False, description="無痕模式：零殘留對話")

    # 請求帶的專案已核對可以看（只有聊天端點的 router 能設；ContextLayer 只認它）。
    # 子代理從父 ctx 複製會帶著，但子代理的請求不帶 project_id，不會注入。
    project_authorized: bool = Field(
        default=False, description="請求帶的專案已核對可以看（只有聊天端點的 router 設）"
    )

    # 用對話綁的專案時要核對的人（ADR-0377）：群聊成員與子代理從父 ctx 複製，照同一個人核對
    session_project_requester: str | None = Field(
        default=None, description="對話綁的專案要是這個人的才能用；None＝不核對（系統寫入）"
    )

    # 這次請求帶來、核對過看得到（或當下查不出來）的專案：和對話綁的一起問在哪裡（ADR-0378）
    requested_project_id: str | None = Field(
        default=None, description="請求帶的專案編號（只有聊天端點的 router 設）"
    )
    # 子代理沒有自己的對話：它的工具照派出那一刻的原因說，和提示一致（ADR-0378）
    parent_project_refusal: str | None = Field(
        default=None, description="派出子代理時專案不能用的原因（只有派工時由系統寫）"
    )

    # 專案自己的規則檔可不可以帶（ADR-0363 PR 4）：開口的人就是專案主人才行
    project_rules_allowed: bool = Field(
        default=False, description="可以帶專案的 AGENTS.md（只有聊天端點的 router 設）"
    )

    # SNS 閘道建 context 時標記；模型回合失敗時對外只留固定文字
    sns_source: bool = Field(default=False, description="這一輪來自 SNS 頻道（系統寫入）")
    # SNS 閘道寫入機器人綁的靈魂；群聊沒有呼叫者身分時照它檢查成員（ADR-0327）
    sns_soul: str | None = Field(
        default=None, description="SNS 機器人綁的靈魂，正式化過的編號（系統寫入）"
    )

    # Hook（ADR-0292）：只有真的請求執行 UserPromptSubmit hook；上下文預覽不設
    run_hooks: bool = Field(default=False, description="這次請求要不要執行 UserPromptSubmit hook")

    # 上下文預覽（ADR-0305 審查 F12）：組裝時不寫任何資料（例如不搬舊摘要進前情）
    preview: bool = Field(default=False, description="上下文預覽：組裝時不寫資料（系統寫入）")

    # 這一輪模型失敗、StopFailure 已發；心跳據此以 model_error 結束（ADR-0292 決定 17 修訂）
    model_failed: bool = Field(default=False, description="這一輪模型失敗（系統寫入）")
    # 失敗的種類（retry.py 的固定名稱）；子代理據此寫出是哪一種（ADR-0318）
    model_error_type: str | None = Field(
        default=None, description="這一輪模型失敗的種類（系統寫入）"
    )
    # caller_sends_failure_text：模型失敗時不把失敗句當成回覆文字送出，由呼叫端決定怎麼送、
    # 怎麼存（ADR-0322：群聊分發器替每位成員設）。model_failure_text 一律記下，舊串流存檔靠它
    # 把失敗句從存下的文字拿掉（ADR-0323）
    caller_sends_failure_text: bool = Field(
        default=False, description="失敗句交給呼叫端送出（系統寫入）"
    )
    model_failure_text: str | None = Field(
        default=None, description="這一輪的失敗句，已遮罩（系統寫入）"
    )
    # 主迴圈正常結束時最後一次模型回應的停止原因；子代理據此認出寫到上限被切斷（ADR-0254 修訂）
    final_stop_reason: str | None = Field(
        default=None,
        description="最後一次模型回應的停止原因（end／max_tokens／refusal 等；系統寫入）",
    )

    # 滑動視窗用（ADR-0092 修訂）：主迴圈正常結束時寫，心跳每個脈衝開始前歸零
    opening_input_tokens: int = Field(
        default=0, description="這一輪第一步的總輸入 token，不含這一輪那則；0＝沒有（系統寫入）"
    )

    # 深入研究模式（ADR-0087）：旗標啟用時注入研究協調 Skill、引導多步搜尋＋引用報告
    deep_research: bool = Field(default=False, description="深入研究模式")

    # 記憶來源：觸發這輪的已保存 user 節點（UI 持久模式與心跳由路由寫入；無痕不寫）
    source_message_id: str | None = Field(
        default=None, description="存記憶時記下的來源訊息節點 ID（系統寫入，模型不能提供）"
    )

    # 執行前核對用：只收 AdvertisedTools（dict、frozenset 一律拒絕）
    advertised_tools: InstanceOf[AdvertisedTools] | None = Field(
        default=None, description="這一輪實際列給模型的工具（ToolLayer 寫入；模型不能提供）"
    )

    def __getitem__(self, key: str) -> Any:
        """支援 ctx['key'] 的讀取"""
        if key in self.__class__.model_fields:
            return getattr(self, key)
        if self.model_extra is not None and key in self.model_extra:
            return self.model_extra[key]
        raise KeyError(key)
        
    def __setitem__(self, key: str, value: Any) -> None:
        """支援 ctx['key'] = value 的寫入"""
        if key in self.__class__.model_fields:
            setattr(self, key, value)
        else:
            if self.model_extra is None:
                # Pydantic extra dict might not be initialized if not set during init
                object.__setattr__(self, '__pydantic_extra__', {})
            self.model_extra[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        """支援 ctx.get('key', default) 的讀取"""
        try:
            return self[key]
        except KeyError:
            return default
            
    def __contains__(self, key: str) -> bool:
        """支援 'key' in ctx 的判斷"""
        return key in self.__class__.model_fields or (
            self.model_extra is not None and key in self.model_extra
        )
        
    def update(self, mapping: dict[str, Any]) -> None:
        """支援 ctx.update() 批次更新"""
        for k, v in mapping.items():
            self[k] = v
