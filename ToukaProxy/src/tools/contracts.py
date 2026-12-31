"""Native public input contracts, separate from trusted runtime kwargs."""

from __future__ import annotations

from types import MappingProxyType
from typing import Any, Literal

from memory_server.models.mission import Task
from memory_server.services.mission_manager import (
    MAX_BOUNDARY_RULES,
    MAX_TASK_DESCRIPTION_CHARS,
    MAX_TASK_ID_CHARS,
    MAX_TASKS_PER_BOARD,
    check_boundary_rules,
    check_task_id,
)
from memory_server.tools.contracts import (
    MEMORY_ACTION_CONTRACTS,
    PublicToolInput,
    action_parameters,
    public_parameters,
)
from pydantic import Field, ValidationError, field_validator, model_validator
from src.models import dev_channel as dev_channel_model
from src.services.git_read import DEFAULT_LOG, MAX_LOG
from src.services.tool_errors import VALIDATION_ERROR, build_tool_error
from src.tools.execution_context import EXECUTION_CONTEXT_KWARG_NAMES
from src.utils.git_command import MAX_COMMIT_MESSAGE_CHARS, MAX_COMMIT_PATHS
from src.utils.git_diff import MAX_DIFF_LINES
from src.utils.git_refs import MAX_REF_NAME
from src.utils.local_command import MAX_LOCAL_COMMAND_CHARS
from src.utils.owner_citation import MAX_QUOTE_CHARS, MIN_QUOTE_CHARS
from src.utils.repo_paths import MAX_REPO_PATH_BYTES

MAX_SUBAGENT_GROUP = 8
SUBAGENT_GROUP_CONCURRENCY = 4
# 子代理跑多久就中止（subagent_tools 執行、mission_tools 的等候說明都讀這裡；放在合約檔，
# 避免 mission_tools 匯入 subagent_tools 造成啟動時循環匯入）。人開的那一輪派的用第一個，心跳、社群
# 與沒有回覆串流的直接呼叫用第二個：那幾種沒有停止鈕（ADR-0391）
SUBAGENT_TIMEOUT_SECONDS = 3600.0
UNATTENDED_SUBAGENT_TIMEOUT_SECONDS = 600.0
MAX_SUBAGENT_MINUTES = 60
# 一次最多等多久。站內子代理的憑證可以再等一次；外部派工的憑證逾時就作廢，接通時要一起處理
MAX_AWAIT_SECONDS = 1200.0


def limit_minutes(seconds: float) -> int:
    """時限換成說明文字用的整數分鐘（至少 1；ADR-0318）。"""
    return max(1, int(seconds // 60))


SUBAGENT_MINUTES_RULE = (
    "最多跑幾分鐘；只能比預設的上限短（心跳、社群平台等一開始就沒有人在場的那一輪，"
    f"給更大也只跑 {limit_minutes(UNATTENDED_SUBAGENT_TIMEOUT_SECONDS)} 分鐘）"
)

# 外部 AI 派工（DispatchAgent）目前沒有接通（ADR-0316 PR 2 補記）
EXTERNAL_DISPATCH_NOTE = (
    "外部 AI 派工（DispatchAgent）目前沒有接通，設了也不會有外部 AI 開工；"
    "要委派請用 dispatch_subagent"
)

MAX_LOCAL_PATH_CHARS = 1024
MAX_LOCAL_FILE_CHARS = 256 * 1024
MAX_LOCAL_PROPOSE_ITEMS = 200
MAX_LOCAL_REASON_CHARS = 300
MAX_LOCAL_LIST_DEPTH = 3
MAX_LOCAL_INPUT_CHARS = 16 * 1024  # 小幫手連指令一起算，最多 16 KB
MAX_LOCAL_RUN_WAIT_SECONDS = 60


class MissionTaskInput(PublicToolInput):
    """Public input model for MissionTask."""

    task_id: str = Field(
        min_length=1,
        max_length=MAX_TASK_ID_CHARS,
        description="子任務代碼（如 t1；可印字元、不含空白）",
    )
    description: str = Field(max_length=MAX_TASK_DESCRIPTION_CHARS, description="子任務內容")
    dependency_task_ids: list[str] = Field(
        default_factory=list, max_length=MAX_TASKS_PER_BOARD, description="前置子任務 ID 清單"
    )
    verification_cmd: str | None = Field(None, description="任務測試驗證指令")
    boundary_rules: list[str] = Field(
        default_factory=list, max_length=MAX_BOUNDARY_RULES, description="開發禁令與規範"
    )
    review_required: bool = Field(False, description="是否必須通過既有審核流程才能完成")
    review_risk: Literal["normal", "high"] = Field(
        "normal", description="審核風險；high 沿既有異模型 critic 要求"
    )
    test_log: str | None = Field(None, description="初始化已有的測試輸出，不等於通過審核")
    artifact_refs: list[str] = Field(
        default_factory=list, description="初始化產出物相對路徑；沿既有路徑安全驗證"
    )

    @field_validator("artifact_refs")
    @classmethod
    def validate_references(cls, value: list[str]) -> list[str]:
        """Apply the existing domain artifact-path validator."""
        return Task.validate_artifact_refs(value)

    @field_validator("task_id")
    @classmethod
    def validate_task_id(cls, value: str) -> str:
        """新步驟的編號和 ``MissionManager`` 同一條規則（ADR-0343 PR 2）."""
        check_task_id(value)
        return value

    @field_validator("boundary_rules")
    @classmethod
    def validate_boundary_rules(cls, value: list[str]) -> list[str]:
        """每筆規範的長度和 ``MissionManager`` 同一個上限."""
        check_boundary_rules(value)
        return value


class MissionTargetInput(PublicToolInput):
    """Public input model for MissionTarget."""

    target_agent_id: str | None = Field(
        None,
        description=(
            "看板擁有者；省略就是你自己，別的靈魂的清單打不開。"
            "DispatchAgent＝外部 AI 派工，目前沒有接通"
        ),
    )


class MissionInitializeInput(MissionTargetInput):
    """Public input model for MissionInitialize."""

    action: Literal["initialize"]
    goal: str = Field(min_length=1, description="任務大目標")
    tasks: list[MissionTaskInput] = Field(
        default_factory=list, max_length=MAX_TASKS_PER_BOARD, description="初始子任務清單"
    )
    notify_on_complete: bool = Field(
        False,
        description=(
            "initialize 使用；只有 target_agent_id=DispatchAgent "
            f"才產生 task callback_token，其他目標不通知。{EXTERNAL_DISPATCH_NOTE}"
        ),
    )


class MissionUpdateInput(MissionTargetInput):
    """Public input model for MissionUpdate."""

    action: Literal["update_status"]
    task_id: str = Field(description="目標任務 ID")
    status: Literal["TODO", "DOING", "DONE", "FAILED", "BLOCKED"] = Field(
        description=(
            "新狀態：TODO → DOING → DONE，不能從 TODO 直接 DONE；前置步驟都 DONE 才能開始。"
            "DONE 之後不能再改也不能補東西，artifact_refs、test_log 最晚和 DONE 同一次給；"
            "設了 review_required 的要先 request_review 通過才能 DONE，這兩項在送審前就給，"
            "審過後再帶會讓審查失效。BLOCKED 必須同時提供 blocker_detail"
        )
    )
    artifact_refs: list[str] | None = Field(None, description="產出物路徑清單（單一產出亦用此欄）")
    test_log: str | None = Field(None, description="測試執行輸出")
    blocker_detail: str | None = Field(None, description="BLOCKED 必填受阻原因")

    @field_validator("artifact_refs")
    @classmethod
    def validate_references(cls, value: list[str] | None) -> list[str] | None:
        """Apply the existing domain artifact-path validator."""
        return Task.validate_artifact_refs(value) if value is not None else None


class MissionBoardInput(MissionTargetInput):
    """Public input model for MissionBoard."""

    action: Literal["get_board"]


class MissionAwaitInput(PublicToolInput):
    """Public input model for MissionAwait."""

    action: Literal["await_dispatch_result"]
    callback_token: str = Field(description="dispatch_subagent 或 initialize 回傳的回呼憑證")
    timeout: float = Field(
        300.0, ge=0, le=MAX_AWAIT_SECONDS,
        description=f"等待超時秒數（這一輪就要用到子代理的結果時給 {MAX_AWAIT_SECONDS:g}）",
    )


class MissionFinalizeInput(MissionTargetInput):
    """Public input model for MissionFinalize."""

    action: Literal["finalize"]
    verdict: str | None = Field(
        None, description="省略＝驗收清單；填入＝全 DONE 後記錄最終驗收結論"
    )


class MissionReviewInput(MissionTargetInput):
    """Public input model for MissionReview."""

    action: Literal["request_review"]
    task_id: str = Field(description="被審任務 ID")
    producer_claims: str = Field("", description="被審產出宣稱，不作為已證明事實")
    critic_model: str | None = Field(None, description="critic 模型；沿現行高風險異模型與降級政策")


class MissionAddInput(MissionTargetInput):
    """Public input model for MissionAdd（ADR-0343 PR 2）."""

    action: Literal["add_tasks"]
    tasks: list[MissionTaskInput] = Field(
        min_length=1,
        max_length=MAX_TASKS_PER_BOARD,
        description="要加的子任務；task_id 不能和現有或拿掉過的撞",
    )
    after_task_id: str | None = Field(None, description="插在這一步後面；省略就接在最後")


class MissionEditInput(MissionTargetInput):
    """Public input model for MissionEdit（ADR-0343 PR 2）：只限還沒開始的步驟."""

    action: Literal["edit_task"]
    task_id: str = Field(
        description=(
            "要改寫的子任務 ID（只限從沒開始過的；"
            "設了 verification_cmd 或 review_required 的不能改）"
        )
    )
    description: str | None = Field(
        None, max_length=MAX_TASK_DESCRIPTION_CHARS, description="新的子任務內容"
    )
    dependency_task_ids: list[str] | None = Field(
        None, max_length=MAX_TASKS_PER_BOARD, description="新的前置子任務 ID 清單"
    )

    @model_validator(mode="after")
    def require_a_change(self) -> MissionEditInput:
        """至少改一樣."""
        if self.description is None and self.dependency_task_ids is None:
            msg = "description or dependency_task_ids is required"
            raise ValueError(msg)
        return self


class MissionRemoveInput(MissionTargetInput):
    """Public input model for MissionRemove（ADR-0343 PR 2）：只限還沒開始的步驟."""

    action: Literal["remove_task"]
    task_id: str = Field(
        description=(
            "要拿掉的子任務 ID（只限從沒開始過、沒有別的步驟依賴它的；"
            "設了 verification_cmd 或 review_required 的不能拿掉）"
        )
    )


class LegacyArtifactInput(PublicToolInput):
    """Validated compatibility input; never included in public tool schemas."""

    artifact_ref: str | None = None

    @field_validator("artifact_ref")
    @classmethod
    def validate_reference(cls, value: str | None) -> str | None:
        """Apply the existing domain singular artifact-path validator."""
        return Task.validate_artifact_ref(value)


MISSION_ACTION_CONTRACTS = {
    "initialize": MissionInitializeInput,
    "update_status": MissionUpdateInput,
    "get_board": MissionBoardInput,
    "await_dispatch_result": MissionAwaitInput,
    "finalize": MissionFinalizeInput,
    "request_review": MissionReviewInput,
    "add_tasks": MissionAddInput,
    "edit_task": MissionEditInput,
    "remove_task": MissionRemoveInput,
}


class EvolutionImplementInput(PublicToolInput):
    """演化寫程式、裝依賴的共同欄位；舊名 write_mcp_implementation 只收這些（ADR-0228 修訂）。

    子類別不得重新宣告這三欄或另加檢查，否則舊名會和後繼工具分岔（測試釘住）。
    """

    skill_id: str = Field(description="evolution_define 使用的 ID")
    code: str = Field(description="MCP Python 實作")
    dependencies: list[str] | None = Field(None, description="PIP 依賴清單")


class EvolutionVerifyInput(EvolutionImplementInput):
    """Public input model for EvolutionVerify."""

    test_tool_name: str = Field(description="驗證要調用的工具名")
    test_arguments: dict[str, Any] = Field(description="驗證工具參數")
    submit_for_deploy: bool = Field(False, description="驗證成功後送既有人類審核；預設不部署")
    # Keep raw values until the existing verifier clamps ONCE. int(0.5)==0
    # must not be clamped a second time back up to the system ceiling.
    timeout_override: Any = Field(
        None,
        description=(
            "只收緊 MCP 驗證 sandbox 秒數，不含建立 venv/install/deploy；"
            "無效或不小於系統上限則沿既有上限"
        ),
        json_schema_extra={"type": "number"},
    )
    max_storage_mb: Any = Field(
        None,
        description="只收緊 MCP 驗證 sandbox MiB；無效或不小於系統上限則沿既有上限",
        json_schema_extra={"type": "number"},
    )


class CreateSkillInput(PublicToolInput):
    """Public input model for CreateSkill."""

    id: str = Field(min_length=1, description="skill 唯一 ID（kebab-case）")
    description: str = Field(description="用途描述")
    name: str = Field("", description="顯示名稱")
    category: str = Field("General", description="分類")
    author: str = Field("", description="作者 metadata；未填或空值使用当前 agent ID，不改權限身分")
    system_prompt: str = Field("", description="skill 系統提示")
    required_tools: list[str] | None = Field(None, description="依賴的工具 ID")
    mcp_servers: list[str] | None = Field(None, description="依賴的 MCP server ID")


class IdeDiffInput(PublicToolInput):
    """Public input model for IdeDiff."""

    path: str = Field(description="檔案路徑")
    new_content: str = Field(description="建議的新內容；session 由系統自動注入")


class SoulTargetInput(PublicToolInput):
    """Public input model for SoulTarget."""

    type: Literal["soul", "config"] | None = Field(
        None, description="soul=soul.md（最少 50 字）；config=config.json；兩者皆禁止 delete"
    )
    filename: str | None = Field(None, description="或指定靈魂目錄內其他檔案；既有保護仍強制")


class SoulWriteInput(SoulTargetInput):
    """Public input model for SoulWrite."""

    action: Literal["write"]
    content: str = Field(description="write 完整內容；soul.md 最少 50 字")


class SoulReplaceInput(SoulTargetInput):
    """Public input model for SoulReplace."""

    action: Literal["str_replace"]
    old_str: str = Field(description="替換的舊內容")
    new_str: str = Field(description="替換的新內容")


class SoulInsertInput(SoulTargetInput):
    """Public input model for SoulInsert."""

    action: Literal["insert"]
    insert_line: int = Field(
        description="0-based 插入位置；沿既有邊界夾取，不同於檔案 insert 的 1-based"
    )
    new_str: str = Field(description="插入的新內容")


class SoulUndoInput(SoulTargetInput):
    """Public input model for SoulUndo."""

    action: Literal["undo_edit"]


class SoulDeleteInput(SoulTargetInput):
    """Public input model for SoulDelete."""

    action: Literal["delete"]


SOUL_ACTION_CONTRACTS = {
    "write": SoulWriteInput,
    "str_replace": SoulReplaceInput,
    "insert": SoulInsertInput,
    "undo_edit": SoulUndoInput,
    "delete": SoulDeleteInput,
}


class SubagentTaskInput(PublicToolInput):
    """Public input model for SubagentTask."""

    goal: str = Field(description="自包含的子任務目標與完整指示")
    task_id: str | None = Field(None, description="mission board task ID 結果標記")
    sub_model: str | None = Field(None, description="子任務模型；省略沿用父模型")
    read_only: bool = Field(False, description="true＝只能查看，不能修改任何檔案（例如審查者）")
    time_limit_minutes: int | None = Field(
        None, ge=1, le=MAX_SUBAGENT_MINUTES, description=SUBAGENT_MINUTES_RULE
    )


class SubagentGroupInput(PublicToolInput):
    """Public input model for SubagentGroup."""

    subtasks: list[SubagentTaskInput] = Field(
        max_length=MAX_SUBAGENT_GROUP,
        description=(
            f"每批最多 {MAX_SUBAGENT_GROUP} 個任務，同時最多 {SUBAGENT_GROUP_CONCURRENCY} 個子 loop"
        ),
    )


class LocalListInput(PublicToolInput):
    """Public input model for LocalList."""

    action: Literal["list"]
    path: str = Field(
        "",
        max_length=MAX_LOCAL_PATH_CHARS,
        description="開放名稱/相對路徑；省略時列出你能用的資料夾",
    )
    depth: int = Field(1, ge=1, le=MAX_LOCAL_LIST_DEPTH, description="往下列幾層")


class LocalReadInput(PublicToolInput):
    """Public input model for LocalRead."""

    action: Literal["read"]
    path: str = Field(
        min_length=1, max_length=MAX_LOCAL_PATH_CHARS, description="開放名稱/相對路徑"
    )


class LocalCreateFolderInput(PublicToolInput):
    """Public input model for LocalCreateFolder."""

    action: Literal["create_folder"]
    path: str = Field(
        min_length=1, max_length=MAX_LOCAL_PATH_CHARS, description="開放名稱/相對路徑"
    )


class LocalCreateFileInput(PublicToolInput):
    """Public input model for LocalCreateFile."""

    action: Literal["create_file"]
    path: str = Field(
        min_length=1,
        max_length=MAX_LOCAL_PATH_CHARS,
        description="開放名稱/相對路徑；只能是 txt、md、log",
    )
    content: str = Field(max_length=MAX_LOCAL_FILE_CHARS, description="檔案內容")


class LocalProposeItem(PublicToolInput):
    """Public input model for LocalProposeItem."""

    op: Literal["move", "delete"] = Field(description="move 也用來改名")
    path: str = Field(
        min_length=1, max_length=MAX_LOCAL_PATH_CHARS, description="開放名稱/相對路徑"
    )
    to: str | None = Field(
        None,
        min_length=1,
        max_length=MAX_LOCAL_PATH_CHARS,
        description="move 的目的地（開放名稱/相對路徑）",
    )

    @model_validator(mode="after")
    def _destination_matches_op(self) -> LocalProposeItem:
        if (self.op == "move") != (self.to is not None):
            msg = "move needs to; delete must not have it"
            raise ValueError(msg)
        return self


class LocalProposeInput(PublicToolInput):
    """Public input model for LocalPropose."""

    action: Literal["propose"]
    items: list[LocalProposeItem] = Field(
        min_length=1,
        max_length=MAX_LOCAL_PROPOSE_ITEMS,
        description="完整的搬移、改名、刪除清單；照 Touka 的模式核准後才會動",
    )
    reason: str = Field(
        min_length=1, max_length=MAX_LOCAL_REASON_CHARS, description="一句話說明為什麼要這樣做"
    )


class LocalRunInput(PublicToolInput):
    """Public input model for LocalRun（ADR-0353 PR 6a）."""

    action: Literal["run"]
    folder: str = Field(
        "", max_length=MAX_LOCAL_PATH_CHARS, description="開放名稱；省略時只列出可以用的，不會跑"
    )
    command: str = Field(
        min_length=1,
        max_length=MAX_LOCAL_COMMAND_CHARS,
        description="一行指令，從資料夾裡的程式開始，例如 .\\.venv\\Scripts\\python.exe -",
    )
    input: str = Field(
        "",
        max_length=MAX_LOCAL_INPUT_CHARS,
        description="送進那個程式的標準輸入（UTF-8），例如 Python 程式碼；連 command 最多 16 KB",
    )
    subfolder: str = Field(
        "",
        max_length=MAX_LOCAL_PATH_CHARS,
        description="從哪個子資料夾開始，寫成 a/b；省略是最上層",
    )


class LocalResultInput(PublicToolInput):
    """Public input model for LocalResult（ADR-0353 PR 6a）."""

    action: Literal["result"]
    run: str = Field(min_length=1, max_length=64, description="run 回的執行編號")
    start: int | None = Field(
        None, ge=0, description="從第幾個位元組往後看一頁；省略是看最後面的"
    )
    wait_seconds: int = Field(
        0, ge=0, le=MAX_LOCAL_RUN_WAIT_SECONDS, description="還沒跑完時最多等幾秒"
    )


class LocalStopInput(PublicToolInput):
    """Public input model for LocalStop（ADR-0353 PR 6a）."""

    action: Literal["stop"]
    run: str = Field(min_length=1, max_length=64, description="run 回的執行編號")


class DevReportInput(PublicToolInput):
    """Public input model for DevReport（開發者通道，ADR-0335）。"""

    action: Literal["report"]
    category: dev_channel_model.ReportCategory = Field(
        description="awkward_tool＝工具不好用；bug＝不穩定或出錯；missing_feature＝缺功能；"
        "workflow＝流程不順"
    )
    what_happened: str = Field(
        min_length=1,
        max_length=dev_channel_model.MAX_WHAT_HAPPENED_CHARS,
        description="發生什麼事（可貼錯誤訊息）",
    )
    doing: str = Field(
        "", max_length=dev_channel_model.MAX_DOING_CHARS, description="當時在做什麼"
    )
    tool_name: str = Field(
        "", max_length=dev_channel_model.MAX_TOOL_NAME_CHARS, description="和哪個工具有關"
    )
    expected: str = Field(
        "", max_length=dev_channel_model.MAX_EXPECTED_CHARS, description="原本預期怎樣"
    )


class DevReadInput(PublicToolInput):
    """Public input model for DevRead."""

    action: Literal["read_announcements"]


class DevListInput(PublicToolInput):
    """Public input model for DevList."""

    action: Literal["list_announcements"]


class GitCommitInput(PublicToolInput):
    """Public input model for GitCommit（git 寫入，ADR-0341）。"""

    action: Literal["commit"]
    branch: str = Field(
        min_length=1,
        max_length=MAX_REF_NAME,
        description="要 commit 的分支，必須是目前所在的分支；main、master 一律拒絕",
    )
    message: str = Field(
        min_length=1, max_length=MAX_COMMIT_MESSAGE_CHARS, description="commit 訊息"
    )
    paths: list[str] = Field(
        min_length=1,
        max_length=MAX_COMMIT_PATHS,
        description="這個 commit 的全部檔案（repo 內相對路徑、用 / 分隔，逐一列出、不收萬用字元；"
        "刪掉的檔也列）",
    )


class GitNewBranchInput(PublicToolInput):
    """Public input model for GitNewBranch."""

    action: Literal["new_branch"]
    branch: str = Field(
        min_length=1,
        max_length=MAX_REF_NAME,
        description="新分支名稱（只收 ASCII）；從目前的 commit 建立並切過去，不動工作區的檔案",
    )


GIT_WRITE_ACTION_CONTRACTS = {"commit": GitCommitInput, "new_branch": GitNewBranchInput}


class GitStatusInput(PublicToolInput):
    """Public input model for GitStatus（看 git，ADR-0341 PR 4b）。"""

    action: Literal["status"]


class GitDiffInput(PublicToolInput):
    """Public input model for GitDiff."""

    action: Literal["diff"]
    path: str | None = Field(
        None,
        min_length=1,
        max_length=MAX_REPO_PATH_BYTES,
        description="repo 內的相對路徑（用 / 分隔）；不給就列出有改動的檔",
    )
    staged: bool = Field(
        False,
        description="true：已暫存的改動（HEAD 對暫存區）；false：還沒暫存的（暫存區對工作區）",
    )
    max_lines: int = Field(MAX_DIFF_LINES, ge=1, le=MAX_DIFF_LINES, description="diff 最多顯示幾行")


class GitLogInput(PublicToolInput):
    """Public input model for GitLog."""

    action: Literal["log"]
    limit: int = Field(DEFAULT_LOG, ge=1, le=MAX_LOG, description="最近幾個 commit")


class CiteOwnerMessageInput(PublicToolInput):
    """Public input model for CiteOwnerMessage."""

    quote: str = Field(
        min_length=MIN_QUOTE_CHARS,
        max_length=MAX_QUOTE_CHARS,
        description="使用者較早那則訊息裡的一段原文，一字不差；要剛好只有一則含這段字",
    )


class ReadSubagentOutputInput(PublicToolInput):
    """Public input model for ReadSubagentOutput."""

    output_id: str = Field(
        min_length=1,
        max_length=64,
        description="派工結果 full_output（群組是 full_outputs）或 <continuity> 裡的 output_id",
    )
    offset: int = Field(0, ge=0, description="從第幾個字開始；接著讀就給上一次的 next_offset")


class WebFetchInput(PublicToolInput):
    """Public input model for WebFetch."""

    url: str = Field(min_length=1, max_length=2000, description="完整網址，照出現過的寫法抄")
    offset: int = Field(0, ge=0, description="從第幾個字開始；接著讀就給上一次結果寫的數字")
    pages: str | None = Field(None, description="只用在 PDF：第幾頁，例如 3 或 5-12")


class GitBranchesInput(PublicToolInput):
    """Public input model for GitBranches."""

    action: Literal["branches"]


GIT_ACTION_CONTRACTS = {
    "status": GitStatusInput,
    "diff": GitDiffInput,
    "log": GitLogInput,
    "branches": GitBranchesInput,
}


DEV_CHANNEL_ACTION_CONTRACTS = {
    "report": DevReportInput,
    "read_announcements": DevReadInput,
    "list_announcements": DevListInput,
}


LOCAL_FILES_ACTION_CONTRACTS = {
    "list": LocalListInput,
    "read": LocalReadInput,
    "create_folder": LocalCreateFolderInput,
    "create_file": LocalCreateFileInput,
    "propose": LocalProposeInput,
}


LOCAL_TERMINAL_ACTION_CONTRACTS = {
    "run": LocalRunInput,
    "result": LocalResultInput,
    "stop": LocalStopInput,
}


PUBLIC_TOOL_CONTRACTS = {
    "memory_tools": MEMORY_ACTION_CONTRACTS,
    "mission_tools": MISSION_ACTION_CONTRACTS,
    "evolution_implement_and_verify": EvolutionVerifyInput,
    "create_skill": CreateSkillInput,
    "ide_open_diff": IdeDiffInput,
    "edit_soul": SOUL_ACTION_CONTRACTS,
    "dispatch_subagent_group": SubagentGroupInput,
    "local_files": LOCAL_FILES_ACTION_CONTRACTS,
    "local_terminal": LOCAL_TERMINAL_ACTION_CONTRACTS,
    "dev_channel": DEV_CHANNEL_ACTION_CONTRACTS,
    "git_write": GIT_WRITE_ACTION_CONTRACTS,
    "git": GIT_ACTION_CONTRACTS,
    "cite_owner_message": CiteOwnerMessageInput,
    "read_subagent_output": ReadSubagentOutputInput,
    "web_fetch": WebFetchInput,
}

# 不廣告的舊名工具也照後繼工具的共同欄位驗證（不算 typed、不產生 schema；ADR-0228 修訂）。
# 只收執行時會把參數改寫成卡上看不出來的形狀的舊名：write_mcp_implementation 把依賴清單
# "\n".join 寫進 requirements.txt，字串會變成每字一行、dict 只留鍵。
LEGACY_TOOL_CONTRACTS = MappingProxyType({"write_mcp_implementation": EvolutionImplementInput})
LEGACY_CONTRACT_SUGGESTION = (
    "Pass skill_id and code as strings and dependencies as a list of strings, "
    "or use the advertised successor tool instead."
)


def has_native_contract(name: str) -> bool:
    """執行器要不要先驗證這個原生工具的參數（公開 typed 工具或有合約的舊名）。"""
    return name in PUBLIC_TOOL_CONTRACTS or name in LEGACY_TOOL_CONTRACTS


def native_parameters(name: str) -> dict[str, Any]:
    """Canonical parameters from the selected public contract."""
    contract = PUBLIC_TOOL_CONTRACTS[name]
    return (
        action_parameters(contract) if isinstance(contract, dict) else public_parameters(contract)
    )


def _normalize_aliases(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    public = {
        key: value
        for key, value in arguments.items()
        if key not in EXECUTION_CONTEXT_KWARG_NAMES
        and key not in {"identity", "manager", "resource_proxy"}
    }
    if name == "memory_tools" and "importance_min" in public:
        minimum = public.pop("importance_min")
        public["importance"] = public.get("importance") or minimum
    if name == "mission_tools" and isinstance(public.get("tasks"), list):
        tasks = []
        for task in public["tasks"]:
            if not isinstance(task, dict):
                tasks.append(task)
                continue
            item = dict(task)
            if "id" in item:
                item["task_id"] = item.pop("id")
            if "dependencies" in item:
                item["dependency_task_ids"] = item.pop("dependencies")
            tasks.append(item)
        public["tasks"] = tasks
    return public


def validate_native_arguments(
    name: str, arguments: dict[str, Any]
) -> tuple[dict[str, Any], str | None]:
    """Validate only selected native public calls; never echo untrusted values."""
    contract = PUBLIC_TOOL_CONTRACTS.get(name, LEGACY_TOOL_CONTRACTS.get(name))
    if contract is None:
        return arguments, None
    public = _normalize_aliases(name, arguments)
    if isinstance(contract, dict):
        action = public.get("action")
        model = contract.get(action) if isinstance(action, str) else None
        if model is None:
            return {}, build_tool_error(
                VALIDATION_ERROR,
                "Unknown public action.",
                suggestion="Use an action from the advertised tool schema.",
                param="action",
            )
    else:
        model = contract
    try:
        legacy: dict[str, Any] = {}
        task_legacy: dict[int, dict[str, Any]] = {}
        if name == "mission_tools":
            if "artifact_ref" in public:
                legacy = LegacyArtifactInput.model_validate(
                    {"artifact_ref": public.pop("artifact_ref")}
                ).model_dump(exclude_unset=True)
            tasks = public.get("tasks")
            for index, task in enumerate(tasks if isinstance(tasks, list) else []):
                if isinstance(task, dict) and "artifact_ref" in task:
                    task_legacy[index] = LegacyArtifactInput.model_validate(
                        {"artifact_ref": task.pop("artifact_ref")}
                    ).model_dump(exclude_unset=True)
        validated = model.model_validate(public)
    except ValidationError as exc:
        # Error locations can contain unknown user-controlled keys. Only publish
        # field names found in this contract, and never Pydantic input/context.
        issues = [
            {
                "field": str(error["loc"][0])
                if error["loc"] and error["loc"][0] in model.model_fields
                else "arguments",
                "reason": error["type"],
            }
            for error in exc.errors(include_input=False, include_context=False, include_url=False)
        ]
        return {}, build_tool_error(
            VALIDATION_ERROR,
            "Invalid public tool arguments.",
            suggestion=LEGACY_CONTRACT_SUGGESTION
            if name in LEGACY_TOOL_CONTRACTS
            else "Check the advertised fields, types and action requirements.",
            issues=issues,
        )
    result = validated.model_dump(exclude_unset=True)
    result.update(legacy)
    for index, fields in task_legacy.items():
        result["tasks"][index].update(fields)
    return result, None
