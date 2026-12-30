"""自主行為配置模型 (Autonomy Models)."""

from typing import Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .permissions import BasePolicyModel

MAX_AWAY_PERMIT_USD: Final = 1000  # 一張離開許可的總額，任何人都不能超過


class GlobalConfig(BaseModel):
    """全域自主限制配置。"""
    max_pulses_per_session: int = 5

class ReactLoopConfig(BaseModel):
    """ReAct 工具迴圈保險絲（ADR-0146）。

    max_tool_rounds：單次 run 的工具輪上限（一輪＝一次含工具調用的模型回合）。
    0＝不限——僅對「有人在場」的互動 run 生效；無人 run（heartbeat 及其鏈路）
    一律有限：排程明示值＞本保險絲＞程式保底 HEADLESS_FALLBACK_ROUNDS(50)。
    舊制 nudge 續圈（default_max_slots/stop_keywords/nudge_prompt）已移除，
    載入層自動遷移。
    """
    max_tool_rounds: int = Field(default=0, ge=0)

class SelfRepairConfig(BaseModel):
    """自動自癒/自我修復限制。"""
    enabled: bool = True
    max_attempts: int = 3
    repair_prompt: str = "\n[REPAIR] 指令執行失敗 (退出碼: {exit_code})。這是第 {attempts}/{max_attempts} 次嘗試。請修正錯誤後重試。"

class QuotaConfig(BaseModel):
    """每日行動配額（每位代理人每日可自主行動的次數上限）。"""
    daily_max: int = 50

class CapConfig(BaseModel):
    """累計成本上限閘（opt-in）：啟用後，代理人累計成本達上限即停止自主續跑。

    enabled 預設 False（不改變現有行為）；要啟用請設 enabled=True 並給定
    max_total_cost_usd（USD）。max_total_cost_usd 為 None 時即使 enabled 也不擋
    （視為未設上限）。
    """
    enabled: bool = False
    max_total_cost_usd: float | None = None

class TurnCapConfig(BaseModel):
    """一輪的花費上限：主代理、子代理、審查員、整理加起來，送出下一步之前比對。

    預設開、US$5。要關掉用 ``enabled: false``：金額寫 0 或負數不合法，啟動檢查會擋下。
    """
    enabled: bool = True
    max_cost_usd: float = Field(default=5.0, gt=0, le=1000, allow_inf_nan=False)

class SandboxLimits(BaseModel):
    """沙盒運行資源配額限制。"""
    execution_timeout_sec: int = 30
    max_storage_mb: int = 50
    max_memory_mb: int = 256

class AutoReviewConfig(BaseModel):
    """Auto 審查員（ADR-0246 U2c-3）。

    model 預設空白＝未設定：每次要審的動作都以「審查員未設定」轉人（有人在場）或拒絕（無人
    在場）。headless_terminal 預設 False：無人在場的終端指令直接拒絕、不送審（ADR-0246 決定 8）。
    timeout_s 預設 60（r55，ADR-0271）：逾時＝轉人／拒絕，不是放行條件。
    """
    model: str = Field(default="", max_length=200)
    max_tokens: int = Field(default=512, ge=64, le=4096)
    timeout_s: float = Field(default=60.0, gt=0, le=120)
    headless_terminal: bool = False

    @field_validator("model")
    @classmethod
    def _strip_model(cls, value: str) -> str:
        return value.strip()

class RelaxationsConfig(BaseModel):
    """放寬類的開關（第二批 C 段，ADR-0370）：每一欄一個，全部同一條規則.

    值不是剛好 true 就是關，沒寫的欄位用預設（開），不認得的鍵算寫壞。加一項只要加一個欄位。
    只有人類管理員能改；關掉就回到原本的行為。這是收緊用的開關，不能放寬底線（禁令 64 ①）。
    """

    model_config = ConfigDict(extra="forbid")
    card_waits_for_owner: bool = True  # C4：有人在場的網頁那一輪，卡片等到你回來
    readonly_commands: bool = True  # C1：只看不改的指令直接跑（ADR-0371）
    dynamic_shell_review: bool = True  # C2：看得懂的動態 shell 在 Auto 改交審查員（ADR-0375）
    yolo_chains: bool = True  # C5：等於一句一句下的串接在 YOLO 直接跑（ADR-0379）
    new_project_folder: bool = True  # 專案頁「建一個新資料夾」（ADR-0397）

    @field_validator("*", mode="before")
    @classmethod
    def _only_true_is_on(cls, value: object) -> bool:
        return value is True

    @classmethod
    def all_off(cls) -> "RelaxationsConfig":
        """每一項都關。"""
        return cls.model_validate(dict.fromkeys(cls.model_fields, False))

    @classmethod
    def effective(cls, stored: object) -> "RelaxationsConfig":
        """設定檔裡這一段實際生效的值；不是物件或有不認得的鍵時全關（打錯字的「關」不會變成開）。"""
        try:
            return cls.model_validate(stored)
        except ValidationError:
            return cls.all_off()

class AwayPermitAccount(BaseModel):
    """管理員勾選的一個帳號：一張離開許可最多能填多少（USD）。"""

    model_config = ConfigDict(extra="forbid")
    max_total_usd: float = Field(default=20.0, gt=0, le=MAX_AWAY_PERMIT_USD, allow_inf_nan=False)

class AwayPermitConfig(BaseModel):
    """離開許可的開關與名單（ADR-0374）。預設關，所以不放進 ``RelaxationsConfig``（那一組預設開）。

    人類管理員不用在名單上；只有人類管理員能改，名單也只給他們看。
    """

    model_config = ConfigDict(extra="forbid")
    enabled: bool = False  # 不是剛好 true 就是關
    accounts: dict[str, AwayPermitAccount] = Field(default_factory=dict, max_length=200)  # 鍵＝帳號

    @field_validator("enabled", mode="before")
    @classmethod
    def _only_true_is_on(cls, value: object) -> bool:
        return value is True

    @classmethod
    def effective(cls, stored: object) -> "AwayPermitConfig | None":
        """設定檔裡這一段的值；寫壞是 None（不知道），不當成關：關會把開著的許可永久結束。"""
        try:
            return cls.model_validate(stored)
        except ValidationError:
            return None

class ReviewerModelOption(BaseModel):
    """審查員選單的一個選項（ADR-0246）。"""
    id: str
    name: str
    provider: str

class ReviewerModelsResponse(BaseModel):
    """審查員模型選單：只列供應商金鑰已設定的一般模型；不自動帶預設值。"""
    models: list[ReviewerModelOption]

class AutonomyConfigModel(BasePolicyModel):
    """自主行為系統配置模型 (SSOT)"""
    global_config: GlobalConfig = Field(default_factory=GlobalConfig)
    react_loop: ReactLoopConfig = Field(default_factory=ReactLoopConfig)
    self_repair: SelfRepairConfig = Field(default_factory=SelfRepairConfig)
    quota: QuotaConfig = Field(default_factory=QuotaConfig)
    cap: CapConfig = Field(default_factory=CapConfig)
    turn_cap: TurnCapConfig = Field(default_factory=TurnCapConfig)
    sandbox_limits: SandboxLimits = Field(default_factory=SandboxLimits)
    auto_review: AutoReviewConfig = Field(default_factory=AutoReviewConfig)
    relaxations: RelaxationsConfig = Field(default_factory=RelaxationsConfig)
    away_permit: AwayPermitConfig = Field(default_factory=AwayPermitConfig)

class StoredAutonomyConfig(AutonomyConfigModel):
    """autonomy.json 的啟動健檢用（ADR-0370）：放寬與離開許可寫錯只當作關，不中止啟動。"""

    @field_validator("relaxations", mode="before")
    @classmethod
    def _as_in_effect(cls, value: object) -> RelaxationsConfig:
        return RelaxationsConfig.effective(value)

    @field_validator("away_permit", mode="before")
    @classmethod
    def _broken_permit_is_off(cls, value: object) -> AwayPermitConfig:
        return AwayPermitConfig.effective(value) or AwayPermitConfig()
