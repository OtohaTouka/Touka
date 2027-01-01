"""工具裝配與動態權限過濾中介軟體層。"""

import logging
import re
from typing import Any, Final

from memory_server.services.mission_manager import MissionManager
from memory_server.tools.schemas import MEMORY_TOOLS_SCHEMA_IN_VIEW
from src.adapters import tool_schema
from src.middleware.base import ProxyLayer
from src.middleware.layers.context import (
    inject_anthropic_system,
    inject_openai_system,
    render_mission_block,
)
from src.middleware.layers.environment_notice import hears_changes
from src.models.advertised_tools import AdvertisedTools
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.services.agent_service import agent_service
from src.services.authorization_gateway import has_another_owner
from src.services.autonomy import autonomy_service
from src.services.command_place import command_place, command_rule, files_place
from src.services.isolation.status import isolation_monitor
from src.services.local_bridge import get_local_bridge
from src.services.local_bridge_pairing import get_local_pairing_store
from src.services.local_execution import local_availability
from src.services.local_folder_access import LOCAL_BASIS_KEY, Basis, basis_ready, files_state
from src.services.mission_conversation import (
    BOARD_NOT_READ_NOTE,
    ConversationLookupError,
    board_conversation,
)
from src.services.own_bots import own_bots
from src.services.parent_turn import parent_turn_active
from src.services.permission_service import permission_service
from src.services.prompt_blocks import (
    MCP_REGISTRY,
    MCP_UNAVAILABLE,
    MISSION_AWARENESS,
    TOOL_AVAILABILITY,
    build_approval_context,
    build_execution_environment,
    build_harness_context,
    build_validation_protocol,
    wrap_block,
)
from src.services.skill_files import TURN_SKILLS_KEY, TurnSkills, files_block
from src.services.skill_service import RESERVED_SYSTEM_SKILL_IDS
from src.services.sliding_window_config import notes_in_view
from src.services.turn_limits import turn_limits
from src.tools.builtin import builtin_tools_schema
from src.tools.builtin.creation import OWNERS_UNREAD, SYSTEM_TOOLS, system_tool_refusal
from src.tools.builtin.offered_schemas import offered_builtin_schemas
from src.tools.builtin.schemas import (
    ACTIVATE_SKILL_SCHEMA,
    CONNECT_MCP_SERVER_SCHEMA,
)
from src.tools.builtin.system import may_write_session
from src.tools.file_verbs import file_verb_schema
from src.utils.auth_mode import (
    enforce_incognito_manual,
    mode_for_acting_agent,
    normalize_auth_mode,
    request_is_incognito,
)
from src.utils.isolation_policy import LOCAL_TERMINAL_TOOL
from src.utils.local_bridge_gate import (
    AVAILABILITY_NO_FOLDER,
    AVAILABILITY_NO_LEASE,
    AVAILABILITY_NOT_CHOSEN,
    AVAILABILITY_OFFERED,
    AVAILABILITY_OFFLINE,
    AVAILABILITY_OLD_HELPER,
    AVAILABILITY_PROGRAMS_ONLY,
    AVAILABILITY_SEE_HELPER,
    AVAILABILITY_SHARED_SOUL,
    LOCAL_TOOLS,
    asker_of,
    local_files_allowed,
    local_files_availability,
    wants_local_tools,
)
from src.utils.mcp_request_identity import (
    is_group_model,
    mcp_request_context,
    user_scoped_mcp_allowed,
)
from src.utils.presence import (
    SUBAGENT_PROJECT_COMMANDS,
    is_human_present,
    is_subagent_run,
    no_human_followup,
)
from src.utils.soul_tool_selection import ToolSelection, companions_of
from src.utils.time_utils import get_current_epoch

logger = logging.getLogger(__name__)

# <mcp_unavailable> 只原樣列出這種名稱（ADR-0281 T1）
_SAFE_SERVER_NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")
# 有設工具清單時也保留的調度工具（自訂模型只保留它自己勾的）
_ESSENTIAL_TOOLS = ("connect_mcp_server", "agent_control", "search_skill_market")
# 工具清單裡有舊短名的靈魂（每個只記一次警告，ADR-0281 T2）
_SHORT_NAME_WARNED: set[str] = set()

# <tool_availability> 分兩種：政策擋下的，和這一輪暫時用不到的（例如小幫手沒開）。
# 混在同一個「政策限制」標題下，模型會怪政策，不會提醒使用者去打開
DENIAL_KIND_UNAVAILABLE: Final = "unavailable"
POLICY_TOOLS_HEADING: Final = (
    "以下工具存在但本會話不可用（政策限制）——請勿呼叫、也不要聲稱已執行："
)
UNAVAILABLE_TOOLS_HEADING: Final = (
    "以下工具這一輪暫時用不到，不是權限問題——請勿呼叫、也不要聲稱已執行；需要時照原因提醒使用者："
)
UNTICKED_TOOLS_HEADING: Final = (
    "以下工具存在，但使用者沒有替這個靈魂勾選，這一輪用不到——請勿呼叫、也不要聲稱已執行；"
    "需要時請使用者到「靈魂核心 → 編輯靈魂 → 能力」勾選（要管理員帳號，不是的話請他找管理員）："
)
ADMINS_ONLY_REASON: Final = (
    "技能和 MCP 是全系統共用的，只有主人全是管理員的靈魂能在對話裡建立或安裝，你不符合；"
    "需要時請使用者找管理員在設定裡加"
)
NO_BOT_REASON: Final = (
    "你沒有自己的 Discord 或 Telegram 機器人在執行，發不出去；"
    "需要時請使用者（要管理員帳號，不是的話請他找管理員）到設定的「SNS 機器人」"
    "幫你加一個，或把你的打開"
)
_MCP_NOT_CONNECTED: Final = (
    "以下 MCP 伺服器已設定但目前沒連上，這一輪叫不到它們的工具：{names}。"
    "不要呼叫、也不要聲稱用過它們。"
)
_MCP_PERSONAL: Final = (
    "以下 MCP 伺服器要使用者個人登入才有工具，目前還不能從設定頁登入給你用；登入了也只有他在場、和"
    "靈魂的一般對話才能用（超過一小時沒操作也算不在場）。這一輪叫不到它們的工具：{names}。"
)
_MCP_CONNECTABLE: Final = (
    "這段對話開了「MCP」：要先用 connect_mcp_server 連上伺服器，它的工具通常下一輪才會出現。"
    "可以連的：{names}。"
)
_MCP_NO_DOOR: Final = (
    "這段對話開了「MCP」，但在這裡連不上新的伺服器（無痕對話、還沒存檔，或屬於別的靈魂），不要試。"
    "需要 MCP 工具時，請使用者關掉輸入列的「MCP」，或和你開一段一般對話。"
)
LOCAL_HELPER_OFFLINE_REASON: Final = "使用者電腦上的本機小幫手沒開；需要時請使用者打開小幫手"
_VERSION_REASONS: Final = {
    "helper_older": (
        "使用者的小幫手版本太舊，連不上；需要時請使用者在小幫手主視窗按「檢查更新」，"
        "沒有這個按鈕的話，到 GitHub 的 ToukaLocal 頁面複製安裝指令重新安裝"
    ),
    "touka_older": "使用者的小幫手比 Touka 新，連不上；需要時請使用者更新 Touka",
}
# 真的不准（對方看得到這個靈魂的對話），所以列在政策限制那一種
SHARED_SOUL_REASON: Final = (
    "這個靈魂還有別的擁有者，所以不能用使用者的電腦；"
    "使用者要用時，請他換一個只有自己擁有的靈魂"
)
FOLDER_NOT_CHOSEN_REASON: Final = (
    "使用者開放的資料夾都還沒有給這個靈魂用；"
    "需要時請使用者到「設定 → 本機小幫手」，在資料夾那一列按「選靈魂」勾它"
)
PROGRAM_FOLDER_NOT_CHOSEN_REASON: Final = (
    "可以跑程式的資料夾還沒有給這個靈魂用；需要時請使用者到「設定 → 本機小幫手」，"
    "在標著「可以跑程式」的那一列按「選靈魂」勾它"
)
SEE_HELPER_REASON: Final = (
    "使用者電腦上的資料夾現在用不到（暫停中，或小幫手沒能列出來）；"
    "需要時請使用者看小幫手主視窗寫的原因"
)
# 在使用者電腦上跑程式（ADR-0353 PR 6a）：配對的本人才看得到原因
_LOCAL_RUN_REASONS: Final = {
    AVAILABILITY_OLD_HELPER: "使用者的本機小幫手版本太舊，還不能跑程式；需要時請使用者更新小幫手",
    AVAILABILITY_NO_LEASE: (
        "現在沒有可以用的租約（還沒開始、結束了，或暫停中；一次 7 天）；"
        "需要時請使用者看小幫手主視窗的租約那一列：沒有的話，在電腦右下角的小幫手圖示按右鍵選"
        "「開始租約」，暫停中的照那裡寫的原因處理"
    ),
    AVAILABILITY_NO_FOLDER: "本機小幫手還沒有可以跑程式的資料夾；需要時請使用者去開放一個",
    AVAILABILITY_NOT_CHOSEN: PROGRAM_FOLDER_NOT_CHOSEN_REASON,
    AVAILABILITY_SEE_HELPER: SEE_HELPER_REASON,
    AVAILABILITY_SHARED_SOUL: SHARED_SOUL_REASON,
}
_LOCAL_FILES_REASONS: Final = {
    AVAILABILITY_OFFLINE: LOCAL_HELPER_OFFLINE_REASON,
    AVAILABILITY_NO_FOLDER: (
        "使用者還沒有在本機小幫手開放資料夾；"
        "需要時請使用者到「設定 → 本機小幫手」開放一個，並勾這個靈魂"
    ),
    AVAILABILITY_NOT_CHOSEN: FOLDER_NOT_CHOSEN_REASON,
    AVAILABILITY_SEE_HELPER: SEE_HELPER_REASON,
    AVAILABILITY_PROGRAMS_ONLY: (
        "給這個靈魂用的資料夾都是可以跑程式的，這個工具看不到；裡面的檔案用 local_terminal 看"
    ),
    AVAILABILITY_SHARED_SOUL: SHARED_SOUL_REASON,
}
# 等一下也不會好的，要人去改
_NEEDS_A_CHANGE: Final = frozenset(
    {SHARED_SOUL_REASON, FOLDER_NOT_CHOSEN_REASON, PROGRAM_FOLDER_NOT_CHOSEN_REASON}
)


async def _folder_basis(
    ctx: Any, request_model: str | None, *, incognito: bool, wanted: bool
) -> Basis | None:
    """兩個本機工具和 ``<local_folders>`` 共用的一次查詢；資料庫剛好忙就先等一下再問（ADR-0378）。

    只有配對的本人和只屬於他的靈魂的前景對話、小幫手開著、有勾工具才問。其他的（心跳、沒有人
    在場、子代理、社群）不查也不等。沒有租約照樣問：看檔案不用租約。
    """
    pairing = get_local_pairing_store().current()
    if (
        incognito
        or not wanted
        or pairing is None
        or not get_local_bridge().online
        or ctx.get("human_principal_id") != pairing.human_id
        or not local_files_allowed(ctx, request_model=request_model)
        or has_another_owner(ctx["identity"], pairing.human_id)
    ):
        return None
    return await basis_ready(asker_of(ctx, pairing.human_id))


def _tool_state(
    tool_name: str, ctx: Any, request_model: str | None, identity: AgentIdentity,
    *, incognito: bool, ticked: bool,
) -> tuple[bool, str]:
    """這個工具這一輪列不列；用不到但要告訴本人時帶原因（ADR-0312、ADR-0316、ADR-0353）。

    ``ticked``：這個靈魂有勾（或沒有自己的清單）；沒勾的開了小幫手也用不到，不要叫人去開。
    """
    if tool_name == "send_message" and ticked and not own_bots.has_bot(identity):
        return False, NO_BOT_REASON
    if tool_name not in LOCAL_TOOLS:
        return True, ""
    if incognito:
        return False, ""
    basis = ctx.get(LOCAL_BASIS_KEY)
    if tool_name == LOCAL_TERMINAL_TOOL:
        state = local_availability(ctx, request_model=request_model, basis=basis)
        reason = _LOCAL_RUN_REASONS.get(state, "")
        return state == AVAILABILITY_OFFERED, reason if ticked else ""
    state = local_files_availability(
        ctx,
        now=get_current_epoch(),
        request_model=request_model,
        pairing=get_local_pairing_store().current(),
        online=get_local_bridge().online,
        has_other_owner=has_another_owner,
        folders=lambda asker: files_state(asker, basis),
    )
    reason = _LOCAL_FILES_REASONS.get(state, "")
    if state == AVAILABILITY_OFFLINE:  # 開著但版本不合，叫人打開也沒用
        reason = _VERSION_REASONS.get(get_local_bridge().version_problem or "", reason)
    return state == AVAILABILITY_OFFERED, reason if ticked else ""


def _without_admin_tools(
    schemas: list[dict[str, Any]], identity: AgentIdentity
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """拿掉一定會被拒絕的全系統工具（ADR-0377 決定 14）；暫時讀不到主人就照列，執行時會再查."""
    names = _schema_names(schemas) & SYSTEM_TOOLS
    refusal = system_tool_refusal(identity) if names else None
    if refusal is None or OWNERS_UNREAD in refusal:
        return schemas, []
    kept = [schema for schema in schemas if not _schema_names([schema]) & names]
    return kept, [{"tool": name, "reason": ADMINS_ONLY_REASON} for name in sorted(names)]


def _denied_for_now(tool_name: str, reason: str) -> dict[str, str]:
    """這一輪用不到的一筆；等一下也不會好的（別的擁有者、沒有選它）不標成暫時用不到."""
    entry = {"tool": tool_name, "reason": reason}
    if reason in _NEEDS_A_CHANGE:
        return entry
    return entry | {"kind": DENIAL_KIND_UNAVAILABLE}


def _schema_names(schemas: Any) -> frozenset[str]:
    return frozenset(
        name for schema in schemas if (name := (schema.get("function") or {}).get("name"))
    )


# 被政策擋下、這一輪沒列出的內建工具也不算舊短名
_BUILTIN_NAMES = _schema_names(
    (*builtin_tools_schema, CONNECT_MCP_SERVER_SCHEMA, ACTIVATE_SKILL_SCHEMA)
) | frozenset(_ESSENTIAL_TOOLS)


def _warn_short_names(
    identity: AgentIdentity, selection: ToolSelection, candidates: frozenset[str]
) -> None:
    """``candidates``：這一輪所有候選工具的名稱（過濾前）；對不到的才算舊短名。"""
    agent_id = identity.agent_id
    if agent_id in _SHORT_NAME_WARNED:
        return
    short = selection.short_names(candidates | _BUILTIN_NAMES)
    if short:
        _SHORT_NAME_WARNED.add(agent_id)
        logger.warning(
            "ToolLayer: %s 的工具清單有 %d 個名稱對不到任何工具"
            "（舊短名不生效，要到編輯畫面重新勾選）。",
            agent_id,
            len(short),
        )


def _shared_server(registry: Any, server: str) -> bool:
    """設定裡找得到、而且不是要個人授權的伺服器；要個人授權的只由 get_all_tools 帶身分列出。"""
    config = registry.get_server(server) if registry is not None else None
    return config is not None and getattr(config, "is_principal_scoped", False) is not True


def _unavailable_shared_servers(protocol_manager: Any) -> list[str]:
    """沒連上的共用伺服器（只看狀態、不連線）；這只是說明，讀不到就當成沒有、不讓請求失敗。"""
    if not callable(getattr(type(protocol_manager), "unavailable_shared_servers", None)):
        return []
    try:
        return list(protocol_manager.unavailable_shared_servers())
    except Exception:
        logger.warning("ToolLayer: could not read unconnected MCP servers.", exc_info=True)
        return []


def _listable_servers(protocol_manager: Any, identity: AgentIdentity) -> dict[str, str]:
    """這個靈魂的權限用得到、打開的伺服器→``up``、``offline`` 或 ``personal``（要個人登入）.

    其他登入方式的對話裡用不到，不列。
    """
    registry = getattr(protocol_manager, "registry", None)
    if not callable(getattr(type(registry), "get_all_servers", None)):
        return {}
    offline = _unavailable_shared_servers(protocol_manager)
    return {
        name: "personal" if config.is_principal_scoped else "offline" if name in offline else "up"
        for name, config in sorted(registry.get_all_servers().items())
        # 設了 vault_jail_arg 的，每個工具目前一定被拒絕（``mcp_vault_jail``）：不請人連
        if config.enabled and not config.vault_jail_arg
        and (config.auth_mode == "oauth_user" or not config.is_principal_scoped)
        and permission_service.is_mcp_server_allowed(name, identity)
    }


def _server_names(servers: list[str]) -> str:
    """名稱可由有權限的人自訂：只列安全字元組成的，其他只寫數量（不原樣進 system）."""
    shown = [server for server in servers if _SAFE_SERVER_NAME.fullmatch(server)]
    hidden = len(servers) - len(shown)
    return ("、".join(shown) or "沒有") + (f"（另有 {hidden} 台名稱無法顯示）" if hidden else "")


# P2a：改動類（mutating）開發工具——廣告集含其一即注入 <validation_protocol>
# 慣例段（開發流程才提示自我驗證，不擾唯讀/一般 persona 對話）。
_MUTATING_DEV_TOOLS = frozenset({
    "write", "edit", "insert", "delete",
    "execute_command",
    "evolution_define", "evolution_implement_and_verify",
    "edit_soul",
})

def _memory_tools(ctx: Any) -> list[dict[str, Any]]:
    """記憶工具；眼前有筆記的開關開著時換一份說明，不看這一輪放成沒有（ADR-0402）."""
    schemas = ctx.get("memory_tools_schema", [])
    return [MEMORY_TOOLS_SCHEMA_IN_VIEW] if schemas and notes_in_view() else schemas


class ToolLayer(ProxyLayer):
    """負責動態裝配模型可使用的工具 (Builtin, Memory, MCP) (SOLID - SRP)。

    實作動態權限管理 (Tiered Permissions) 與分級授權 (AuthLevel)。
    """

    async def process(self, request: Any, ctx: PipelineContext) -> None:
        """組裝並過濾本次請求可用的工具 schema（Gate 1）。"""
        # 優先從 Context 獲取已驗證的身分實體 (SSOT)
        identity = ctx.get("identity")
        agent_id = ctx.get("agent_id", "Unknown")
        is_custom = ctx.get("is_custom", False)

        # ctx 沒有身分只會是 SNS（認不出發言的人，ADR-0276）：列工具用沒有角色的身分，和執行時
        # （System → 寫死的空授權）同一套權限。和 SkillLayer 一樣，不寫回 ctx。
        if not isinstance(identity, AgentIdentity):
            identity = AgentIdentity(agent_id=agent_id)

        session_id = ctx.get("session_id")
        # 群聊回合（ADR-0323）：成員身分沒有權限角色、一個工具都用不了，不組伺服器端工具，
        # 清單照樣經下面唯一的寫入點寫成空的；照舊寫模式、照舊正規化用戶端帶的工具。
        is_group_round = is_group_model(getattr(request, "model", None))
        desired_tools = None if is_group_round else ctx.get("desired_tools")
        selection = ToolSelection.parse(desired_tools or [])

        # 1. 獲取 Session 的模式與已掛載的 MCP (SSOT)；舊值讀取時對照（ADR-0246）
        auth_level = "Manual"
        active_session_mcps = []
        session = None
        if session_id:
            from src.utils.async_db import session_service
            session = await session_service.get_session_by_id(session_id)
            if session:
                # 存下的 Auto／YOLO 只給 session 綁的 agent：和這次執行的 agent（前景代打後的
                # ctx agent_id，ADR-0154）用正式 ID 比，不一致或判斷不了一律 Manual（R-2c）
                bound = session.get("agent_id")
                passport = agent_service.identify_agent(bound) if bound else None
                auth_level = mode_for_acting_agent(
                    session.get("auth_level"),
                    bound_agent=passport["agent_id"] if passport else bound,
                    acting_agent=agent_id,
                )
                active_session_mcps = session.get("active_mcp_servers", [])
        elif ctx.get("subagent_run"):
            # 子代理沒有 session：繼承父代理的模式（組裝與執行一致，D_permissions §1.9-2）；
            # 子代理一律無人在場，要人核准的動作照樣跑不了（U2c-2）。
            auth_level = normalize_auth_mode(ctx.get("auth_level"))
        if ctx.get("heartbeat_run"):
            # 心跳保留設定時決定的模式（ADR-0246 心跳）：家對話共用人類的 session，人類選的
            # 模式不套到無人的排程 run；看不懂一律 Manual。
            auth_level = normalize_auth_mode(ctx.get("auth_level"))
        # 無痕對話一律 Manual（ADR-0246）：蓋過上面任何來源（存檔、心跳、子代理繼承）
        incognito = bool(ctx.get("incognito")) or request_is_incognito(request)
        auth_level = enforce_incognito_manual(auth_level, incognito=incognito)
        subagent = is_subagent_run(ctx, identity)  # 子代理寫檔只列 project（第 147 項）

        ctx["auth_level"] = auth_level
        ctx["session_active_mcp"] = active_session_mcps
        skill_required_mcp: list[str] = ctx.get("skill_required_mcp") or []

        # 2. 獲取基礎分配工具清單 (Tiered Permissions)
        allowed_tools = permission_service.get_allowed_tools(identity)
        
        # 3. 檢測是否有「動態調度員」技能 (Dispatcher Logic)
        # ADR-0161：MCP 動態掛載改由輸入列 toggle（ctx.mcp_dispatcher，逐則旗標）啟用——
        # is_system 系統技能自技能選單移出後，此為使用者面唯一啟用入口。保留舊
        # active_skills 路徑向後相容（既存 session 曾勾 system-mcp-dispatcher 者仍生效）。
        active_skill_ids = [] if is_group_round else ctx.get("active_skills", [])
        is_dispatcher_active = not is_group_round and (
            "system-mcp-dispatcher" in active_skill_ids
            or bool(ctx.get("mcp_dispatcher", False))
        )
        
        if request.tools is None:
            request.tools = []
        # 軌C canonical：工具全程維持 OpenAI 形狀（客戶端若送 Anthropic 工具於此正規化）。
        request.tools = tool_schema.anthropic_to_openai_tools(request.tools) or []

        # 4. 準備工具清單 (透過 PaC 引擎過濾)
        # Tier 1（可讀拒絕）：政策 DENY 不再無聲——記錄名稱＋原因，稍後注入
        # <tool_availability> 說明（模型不再幻覺被過濾的工具）。
        active_builtin_schemas = []
        denied_tools: list[dict[str, str]] = []
        builtin_filtered = False
        ctx[LOCAL_BASIS_KEY] = await _folder_basis(
            ctx,
            getattr(request, "model", None),
            incognito=incognito,
            wanted=wants_local_tools(desired_tools),
        )
        for schema in () if is_group_round else offered_builtin_schemas(ctx, request):
             tool_name = schema["function"]["name"]
             # G10（ADR-0085）：ask_user 僅互動式（UI 對話）請求注入——心跳/SNS 等自主情境
             # 無真人可問，注入會導致逾時掛住。resumable_stream 旗標僅 proxy.py 的 UI 端點設。
             if tool_name == "ask_user" and not is_human_present(ctx):
                 continue
             # ADR-0312：電腦上的只列給配對本人和靈魂的前景對話；暫時用不到時告訴本人原因
             offered, not_now = _tool_state(
                 tool_name, ctx, getattr(request, "model", None), identity,
                 incognito=incognito, ticked=not desired_tools or selection.selects(tool_name),
             )
             if not offered and not not_now:
                 continue
             # 檔案動詞：無痕沒有 legacy（hist-bak b）；子代理寫入只剩 project（第 147 項）
             schema = file_verb_schema(tool_name, schema, incognito=incognito, subagent=subagent)

             eval_ctx = PolicyContext(
                 actor=identity,
                 resource=tool_name,
                 action="schema_injection",
                 environment={
                     "auth_level": auth_level,
                     "session_id": session_id,
                     "read_only_run": bool(ctx.get("subagent_read_only")),
                     # 子代理的指令只在窄開關打開、派它的那一輪還在時列出（ADR-0333）
                     "subagent_run": ctx.get("subagent_run") is True,
                     "subagent_project_commands": ctx.get(SUBAGENT_PROJECT_COMMANDS) is True,
                     "parent_turn_active": parent_turn_active(ctx),
                 },
             )
             decision = permission_service.evaluate_policy(eval_ctx)

             if decision.effect == "DENY":
                 denied_tools.append(
                     {"tool": tool_name, "reason": decision.reason or "policy"}
                 )
                 builtin_filtered = True
                 continue

             if not permission_service.is_tool_allowed(tool_name, allowed_tools):
                 builtin_filtered = True
                 continue

             # 政策和角色都放行才說是暫時用不到：否則叫人打開小幫手也沒用
             if not_now:
                 denied_tools.append(_denied_for_now(tool_name, not_now))
                 builtin_filtered = True
                 continue

             active_builtin_schemas.append(schema)
        active_builtin_schemas, for_admins = _without_admin_tools(active_builtin_schemas, identity)
        denied_tools += for_admins
        unticked: list[str] = []

        # 5. 調度工具（MCP 掛載、技能啟用）在 builtin_tools_schema 裡，已經和其他工具一樣在上面
        #    過了政策與角色權限，這裡不再另外加（再加一次會繞過政策拒絕，放行時又重複列）。

        # 6.（Tier 3）project_tools 條件注入已退役：統一動詞常駐廣告，scope=project
        #    於未選專案時由執行層回可讀錯誤（結構化、模型可自我修正）。

        # 7. 處理記憶工具 (Memory)
        # ADR-0086：無痕模式完全失憶——不注入記憶工具，AI 無從讀寫記憶。
        memory_tools_schema = [] if incognito or is_group_round else _memory_tools(ctx)
        active_memory_schemas = []
        for s in memory_tools_schema:
            t_name = s["function"]["name"]
            if permission_service.is_tool_allowed(t_name, allowed_tools):
                active_memory_schemas.append(s)
 
        # 8. 整合基礎工具
        combined_schemas = active_builtin_schemas + active_memory_schemas
        
        # 9. 處理 MCP 工具
        ctx["user_scoped_tool_names"] = frozenset()
        listing_context = None
        protocol_manager = None if is_group_round else ctx.get("protocol_manager")
        if protocol_manager:
            if is_custom and desired_tools:
                registry = getattr(protocol_manager, "registry", None)
                if registry:
                    wanted_servers = set(selection.pair_servers())
                    wanted_servers.update(
                        registry.find_server_by_tool_name(t_name) for t_name in selection.names
                    )
                    for server_id in sorted(s for s in wanted_servers if s):
                        if _shared_server(registry, server_id):
                            is_authorized = permission_service.is_mcp_server_allowed(
                                server_id, identity
                            )
                            if is_authorized:
                                await protocol_manager.ensure_connected(server_id)

            # 9a. 技能所需的 MCP 伺服器 — 主動確保連線 (SRP: SkillLayer 宣告, ToolLayer 執行)
            if skill_required_mcp:
                _registry = getattr(protocol_manager, "registry", None)
                for _srv in skill_required_mcp:
                    if _registry and not _registry.get_server(_srv):
                        logger.warning(
                            f"ToolLayer: Skill MCP '{_srv}' not in registry, skipping."
                        )
                        continue
                    if _registry and not _shared_server(_registry, _srv):
                        continue  # 要個人授權：只由下面的 get_all_tools 帶身分列出（ADR-0281 T1）
                    if permission_service.is_mcp_server_allowed(_srv, identity):
                        await protocol_manager.ensure_connected(_srv)
                    else:
                        logger.warning(
                            f"ToolLayer: Skill MCP '{_srv}' RBAC denied for {identity.agent_id}."
                        )

            # 軸 A（per-installation）已於 get_all_tools 供給面濾除，此處只做軸 B（身分面）。
            # 使用者各自授權的 MCP 只在人在場、和靈魂的前景對話時帶身分（ADR-0281 T1）。
            listing_context = (
                mcp_request_context(
                    ctx,
                    ctx["identity"],
                    request_id=str(ctx.get("request_id") or "tool-listing"),
                    installation_id="",
                )
                if user_scoped_mcp_allowed(
                    ctx, now=get_current_epoch(), request_model=getattr(request, "model", None)
                )
                else None
            )
            mcp_tools = await protocol_manager.get_all_tools(request_context=listing_context)
            mcp_registry = getattr(protocol_manager, "registry", None)
            user_scoped_names: set[str] = set()
            for mcp_tool in mcp_tools:
                server_name = mcp_tool.get("server", "Unknown")

                show_tool = False
                t_name = mcp_tool.get("function", {}).get("name") or mcp_tool.get("name")
                # 裸名由 get_all_tools 投影（ADR-0195）；缺席時退回廣告名（ToukaUI 等非 MCP
                # 條目本就無前綴），不在此 split("__") 重刻切法。
                bare_tool = mcp_tool.get("tool") or t_name
                is_authorized = permission_service.is_mcp_tool_allowed(
                    server_name, bare_tool, identity
                )

                if (
                    is_custom
                    and desired_tools
                    and selection.selects(t_name, server=server_name, tool=bare_tool)
                    and is_authorized
                ):
                    show_tool = True
                elif is_dispatcher_active:
                    if is_authorized and (
                        server_name in active_session_mcps or server_name in skill_required_mcp
                    ):
                        show_tool = True
                else:
                    if is_authorized:
                        show_tool = True
                
                if show_tool:
                    mcp_tool["category"] = "MCP"
                    combined_schemas.append(mcp_tool)
                    if listing_context is not None and mcp_registry is not None and getattr(
                        mcp_registry.get_server(server_name), "auth_mode", None
                    ) == "oauth_user":
                        user_scoped_names.add(t_name)
            # 幻覺偵測只多認這一輪伺服器自己列出的使用者授權工具（不認客戶端自帶的工具名）
            ctx["user_scoped_tool_names"] = frozenset(user_scoped_names)

        # 11. 最終過濾
        servers = _listable_servers(ctx.get("protocol_manager"), identity)
        if desired_tools:
            essential_tools = list(_ESSENTIAL_TOOLS)
            if is_custom:
                essential_tools = [t for t in essential_tools if t in desired_tools]
            
            final_schemas = []
            for s in combined_schemas:
                t_name = s.get("function", {}).get("name") or s.get("name")
                server = s.get("server")
                if t_name in essential_tools or selection.selects(
                    t_name, server=server, tool=(s.get("tool") or t_name) if server else None
                ):
                    final_schemas.append(s)
            # 執行指令真的留在清單上才帶配套；配套本身已經過政策與角色權限（第 4 步）。
            # 客戶端自帶同名工具時，伺服器端那個會在注入時被去重拿掉，也不算列出。
            listed = _schema_names(final_schemas)
            companions = companions_of(listed - _schema_names(request.tools)) - listed
            final_schemas += [
                s for s in combined_schemas
                if not s.get("server") and _schema_names([s]) & companions
            ]
            if ctx.get("is_toukasoul") and not ctx.get("subagent_run") and not identity.is_human:
                _warn_short_names(
                    identity,
                    selection,
                    _schema_names(combined_schemas)
                    | _schema_names(ctx.get("memory_tools_schema") or []),
                )
                native = _schema_names(s for s in combined_schemas if not s.get("server"))
                unticked = sorted(native - _schema_names(final_schemas) - LOCAL_TOOLS)
                unticked += [
                    f"MCP 伺服器 {name}"
                    + ("（現在沒連上，連上後那一頁才看得到）" if state == "offline" else "")
                    for name, state in servers.items()
                    if state != "personal"  # 那一頁不列
                    and not selection.mentions_server(name) and _SAFE_SERVER_NAME.fullmatch(name)
                ]
            combined_schemas = final_schemas

        # 這一輪實際列給模型的伺服器端工具（去重後；被客戶端同名 schema 蓋掉的不算）。
        # 一律覆寫：心跳與子代理組裝共用 ctx，舊清單不得沿用。
        offered = AdvertisedTools.from_schemas(self._inject_tools(request, combined_schemas))
        ctx["advertised_tools"] = offered

        # 11b. Tier 1（可讀拒絕）：有任何 builtin 被過濾時，記錄到 ctx 並注入說明。
        # 注意：pipeline 中 ContextLayer 先於 ToolLayer 執行，故說明由本層自行注入。
        if denied_tools:
            ctx["denied_tools"] = denied_tools
        if denied_tools or builtin_filtered or unticked:
            ctx["tools_filtered"] = True
            self._inject_availability_note(request, denied_tools, unticked)

        # 群聊回合到這裡為止（ADR-0323）：外層組的區塊會被複製給每位成員，所以下面的驗證慣例、
        # <harness_context>、<approval_context>、<mission_awareness>（SNS 群聊的 ctx 帶著 bot
        # 的靈魂，看板是 bot 的）都不注入；群聊說明寫明群聊裡沒有工具。
        if is_group_round:
            return

        self._inject_server_notes(
            request,
            ctx,
            {name: state for name, state in servers.items()
             if not desired_tools or selection.mentions_server(name)},
            {*active_session_mcps, *skill_required_mcp} if is_dispatcher_active else None,
            offered,
            saved=not incognito and bool(session) and may_write_session(session, identity),
        )

        # 11c. P2a 驗證慣例：廣告集含 mutating dev verb（開發流程）時注入自我驗證段
        # （唯讀/一般 persona 對話無改動類工具→不注入，避免無謂 token 與語氣干擾）。
        advertised = {
            (t.get("function", {}) or {}).get("name")
            for t in (request.tools or [])
            if isinstance(t, dict)
        }
        if advertised & _MUTATING_DEV_TOOLS:
            # 模式與核准的說法在 <approval_context>（ADR-0316），這裡只放自我驗證的規矩
            self._inject_validation_protocol(request)

        # 11d. OS 環境事實（ADR-0139）：toukasoul 面注入 <harness_context>——soul 管
        # 「我是誰」、本塊管「我在哪」（模型／角色／機制），內容按實際廣告面條件化；
        # 子代理（_assemble_subagent_request 設 is_toukasoul=False）與 L2 直通不注入；
        # 群聊回合在上面就結束了（ADR-0322、0323）。
        if ctx.get("is_toukasoul"):
            hears = hears_changes(ctx, getattr(request, "model", None))
            self._inject_harness_context(request, identity, advertised, hears_changes=hears)

        # 11e. 模式、在場與核准（ADR-0316）：這一輪有列工具就說（靈魂、子代理、心跳、
        # IDE、自訂模型都會走到；群聊回合不會），說法和實際判斷對齊；被擋建議與這裡共用同一句。
        if any(advertised):
            on = autonomy_service.relaxations()
            # landlock（沒有執行器）單一指令直接跑、串接一條都不跑：照舊勸它拆開
            chains = on.yolo_chains and isolation_monitor.snapshot().level != "landlock"
            rule = command_rule(ctx) if "execute_command" in offered.native else "runs"
            relaxed = rule == "runs" and (
                chains if auth_level == "YOLO" else on.readonly_commands
            )
            self._inject_system_block(
                request,
                build_approval_context(
                    auth_level,
                    human_present=is_human_present(ctx),
                    followup=no_human_followup(ctx),
                    # 放寬只給網頁的那一輪（VS Code 沒有）；無痕一律 Manual，說法本來就不同
                    attended_relaxation=relaxed and ctx.get("ui_authorized") is True,
                    commands=rule,
                    limits=turn_limits(ctx, identity, offered, auth_level),
                ),
            )
        # 11f. 指令在執行器裡有哪些程式可用（ADR-0388；條件在方法裡）
        self._inject_execution_environment(request, ctx, offered.native)
        # 11g. 開著的技能帶了哪些檔、這一輪怎麼打開（ADR-0389；條件在方法裡）
        await self._inject_skill_files(request, ctx, offered)

        # 12. --- 任務感知注入 (Mission Awareness) ---
        # pipeline 中 ContextLayer 早於本層執行，無法讀取本層此刻才備妥的 mission
        # （舊實作僅寫入 ctx["mission_awareness"]，區塊因而永不注入——靜默流失）。
        # 比照 _inject_availability_note：由本層自行注入 <mission_awareness>。
        # 無痕（ADR-0086）與 SNS 觸發的回合（外人，ADR-0276）不自動帶看板，和 <continuity>
        # 一致（無痕也不列任務工具；SNS 回合本來就沒有工具）。只帶這段對話的那張（ADR-0343）。
        if incognito or ctx.get("sns_source"):
            return
        await self._inject_board(request, ctx, identity)

    async def _inject_board(self, request: Any, ctx: Any, identity: AgentIdentity) -> None:
        """這段對話沒做完的清單注入 system；讀不到不中斷對話（ADR-0343）.

        查不到對話綁給誰時寫一行「這一輪讀不到」：同一回合之後工具查得到時，模型才不會以為沒有
        清單而整張換新（做到一半的清單另有換新規則擋）。其他讀不到的情況當成沒有清單、記 log。
        """
        try:
            mission = await MissionManager().get_current_mission(
                identity, conversation=await board_conversation(ctx, identity)
            )
        except ConversationLookupError:
            note = wrap_block(MISSION_AWARENESS, BOARD_NOT_READ_NOTE)
            self._inject_system_block(request, f"\n{note}\n")
            return
        except Exception:
            logger.exception("Failed to prepare mission awareness data")
            return
        if mission and mission.status != "DONE":
            ctx["mission_awareness"] = mission  # 保留於 ctx 供觀測／其他消費者
            self._inject_mission_awareness(request, mission)
            logger.info(f"ToolLayer: Active mission injected for {identity.agent_id}")

    def _inject_mission_awareness(self, request: Any, mission: Any) -> None:
        """把 <mission_awareness> 區塊直接注入 system（本層晚於 ContextLayer，須自注入）。"""
        block = render_mission_block(mission)
        self._inject_system_block(request, block)

    def _inject_availability_note(
        self, request: Any, denied: list[dict[str, str]], unticked: list[str]
    ) -> None:
        """把 Gate 1 過濾的可讀說明注入 system（防止模型幻覺被過濾的工具）。"""
        lines: list[str] = []
        unavailable = [d for d in denied if d.get("kind") == DENIAL_KIND_UNAVAILABLE]
        by_policy = [d for d in denied if d.get("kind") != DENIAL_KIND_UNAVAILABLE]
        for heading, group in (
            (POLICY_TOOLS_HEADING, by_policy),
            (UNAVAILABLE_TOOLS_HEADING, unavailable),
        ):
            if group:
                lines.append(heading)
                for reason in dict.fromkeys(d["reason"] for d in group):  # 原因一樣的寫在一起
                    names = "、".join(d["tool"] for d in group if d["reason"] == reason)
                    lines.append(f"- {names}（原因：{reason}）")
        if unticked:
            lines += [UNTICKED_TOOLS_HEADING, "、".join(unticked)]
        lines.append("提示：工具清單以實際提供者為準；請只使用清單內的工具。")
        note = "\n" + wrap_block(TOOL_AVAILABILITY, "\n".join(lines)) + "\n"

        self._inject_system_block(request, note)

    def _inject_server_notes(
        self,
        request: Any,
        ctx: Any,
        known: dict[str, str],
        mounted: set[str] | None,
        offered: AdvertisedTools,
        *,
        saved: bool,
    ) -> None:
        """這一輪叫不到的和可以連的 MCP，寫進每輪會變動的 system 區塊（不列成工具，ADR-0281 T1）.

        ``known``：靈魂的工具清單沒排除的；``mounted``：開了動態掛載時這段對話連上的，沒開是 None；
        ``saved``：這段對話記得住連了誰，記不住的連了一定失敗。
        """
        up = [name for name in known if known[name] != "offline"]
        offline = [name for name in known if known[name] == "offline"]
        here = [name for name in offline if mounted is None or name in mounted]
        having = {server for server, _tool in offered.mcp}
        told = ctx.get("is_toukasoul") and not ctx.get("subagent_run") and not ctx.get("sns_source")
        own = [name for name in up if told and known[name] == "personal" and name not in having]
        said = ((_MCP_NOT_CONNECTED, here), (_MCP_PERSONAL, own))
        lines = [text.format(names=_server_names(names)) for text, names in said if names]
        if lines:
            block = wrap_block(MCP_UNAVAILABLE, "\n".join(lines))
            self._inject_system_block(request, f"\n{block}\n")
        if mounted is None or "connect_mcp_server" not in offered.native:
            return
        can = [name for name in up if name not in mounted and name not in own]
        text = _MCP_CONNECTABLE.format(names=_server_names(can))
        for label, names in (
            ("這段對話連過的", [name for name in up if name in mounted]),
            ("設定好但現在沒連上、連不了的", [name for name in offline if name not in mounted]),
        ):
            text += f"{label}：{_server_names(names)}。" if names else ""
        block = wrap_block(MCP_REGISTRY, text if saved or not can else _MCP_NO_DOOR)
        self._inject_system_block(request, f"\n{block}\n")

    def _inject_validation_protocol(self, request: Any) -> None:
        """把 <validation_protocol> 慣例段注入 system（P2a）。"""
        self._inject_system_block(request, build_validation_protocol())

    def _inject_system_block(self, request: Any, block: str) -> None:
        """把一段已包好標籤的說明接進 system（Anthropic 用 system 屬性、其他用 system 訊息）。"""
        if "anthropic" in str(type(request)).lower():
            inject_anthropic_system(request, block)
            return
        messages = getattr(request, "messages", None)
        if messages is not None:
            inject_openai_system(messages, block)

    def _inject_execution_environment(
        self, request: Any, ctx: Any, offered: frozenset[str]
    ) -> None:
        """把 <execution_environment> 注入 system（ADR-0388）；這台的執行器能用才說。

        心跳在專案裡，每一條指令都會被拒絕：不教它用指令裝東西（ADR-0393）。
        """
        place = files_place if ctx.get("heartbeat_run") else command_place
        if place(ctx, offered) == "executor":
            self._inject_system_block(request, build_execution_environment())

    async def _inject_skill_files(self, request: Any, ctx: Any, offered: AdvertisedTools) -> None:
        """把 <skill_files> 注入 system（ADR-0389），並開始這一輪的技能記錄。

        ``ctx["active_skills"]`` 是 SkillLayer 查過存在與權限、說明也已經放進系統提示的；心跳不跑
        那一層，所以沒有。內建系統技能沒有附檔，不用去看。
        """
        active = tuple(ctx.get("active_skills") or ())
        turn = ctx[TURN_SKILLS_KEY] = TurnSkills(
            files_place(ctx, offered.native), active, frozenset(server for server, _ in offered.mcp)
        )
        ids = [sid for sid in active if sid not in RESERVED_SYSTEM_SKILL_IDS]
        if ids and (block := await files_block(ids, turn)):
            self._inject_system_block(request, block)

    def _inject_harness_context(
        self, request: Any, identity: AgentIdentity, advertised: set, *, hears_changes: bool
    ) -> None:
        """把 <harness_context>（OS 環境事實）注入 system（ADR-0139）。

        model 取 SoulLayer 解析後的 ``request.model``（本層晚於 SoulLayer）；角色是本層列工具
        用的那個身分（SNS 沒有角色，寫 Base）；advertised 為 Gate-1 過濾後的實際廣告面
        （含 None 無妨，僅做成員檢查）。
        """
        block = build_harness_context(
            model=str(getattr(request, "model", "") or ""),
            role=identity.display_role,
            advertised=frozenset(advertised),
            hears_changes=hears_changes,
        )
        self._inject_system_block(request, block)

    def _inject_tools(self, request: Any, schemas: list) -> list:
        """注入工具（canonical OpenAI schema，軌C）；以 function name 去重，回傳實際注入的。

        request.tools 全程維持 OpenAI 形狀；各供應商所需的轉換只在出場做一次
        （Claude→Anthropic 於 claude_handler、Gemini 於 openai_to_gemini、OpenAI 直通）。
        撞名去重不再無聲（Tier 1）：丟棄重複定義時記 warning。
        """
        injected: list = []
        current_tools = request.tools or []
        names = {
            t.get("function", {}).get("name")
            for t in current_tools if isinstance(t, dict) and "function" in t
        }
        for s in schemas:
            t_name = s.get("function", {}).get("name")
            if not t_name:
                continue
            if t_name in names:
                logger.warning(
                    "ToolLayer: duplicate tool name '%s' dropped (first definition wins).",
                    t_name,
                )
                continue
            request.tools.append(s)
            injected.append(s)
            names.add(t_name)
        return injected
