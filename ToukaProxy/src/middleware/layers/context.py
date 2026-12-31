"""專案與任務上下文注入中介軟體層。"""

import logging
from dataclasses import replace
from pathlib import Path
from typing import Any

from memory_server.utils.historical_data import neutralize_tags
from src.adapters.content_normalize import append_text_part, append_to_last_user
from src.adapters.schemas import OpenAIMessage
from src.middleware.base import ProxyLayer
from src.models.context import PipelineContext
from src.services.authorization_gateway import has_another_owner
from src.services.command_place import PROJECT_SPACE, command_rule, every_command_asks
from src.services.isolation.profiles import configured_projects_root
from src.services.isolation.project_space import OUTSIDE, ProjectScope, structural_scope
from src.services.mission_status import (
    PLAIN_PROGRESS_WORDS,
    board_text,
    task_reason,
    task_status_parts,
)
from src.services.project_images import MAX_SHOWN_PICTURE_BYTES
from src.services.project_place import PROJECT_ELSEWHERE, Place, place_of, told_to_soul
from src.services.project_root_gate import ProjectRootVerdict, root_refusal
from src.services.project_rules_context import folder_verdict, open_project_rules
from src.services.prompt_blocks import (
    ALL_BLOCK_TAGS,
    ARTIFACT_CHECKS,
    IDE_CONTEXT,
    MISSION_AWARENESS,
    PROJECT_CONTEXT,
    wrap_block,
)
from src.services.resource_manager import resource_manager
from src.utils.artifact_checks import artifact_checks_note
from src.utils.async_db import get_project_context, get_project_root_path
from src.utils.local_bridge_gate import asker_of
from src.utils.touka_dirs import SCAN_LIMIT

logger = logging.getLogger(__name__)

# 專用空間的專案（ADR-0332）：指令從專案根開始（其他專案的指令照舊在個人空間跑）；被擋時
# 直接拒絕、不跳卡（每輪附給靈魂，只在這種專案出現）
COMMANDS_START_HERE = (
    "\nCommands you run start in this folder; use paths relative to it. If a command here is "
    "refused because of its isolation checks, it is refused outright (no approval card, never "
    "run another way); tell the user the reason. Commands here cannot see your personal drive: "
    "put files they need in this folder."
)
# 一般專案、有設執行器：執行器只掛專用空間，所以每一條都要人按（``every_command_asks``）
COMMANDS_START_ELSEWHERE = (
    '\nThe file tools reach this folder with scope "project". Commands do not start here (they '
    "start in your own drive), and in this conversation every command waits for a person to "
    "approve it, in Auto and YOLO too: use the file tools where you can, and keep commands few."
)
# 沒人在場的一輪（心跳）不能在專案裡跑指令，換成這句（ADR-0393）
NOBODY_PRESENT_HERE = (
    "\nNobody is present in this run, so commands cannot run in this project; the file tools "
    'still work with scope "project".'
)
# 專案在 Touka 裡：回覆裡寫專案圖片的相對路徑，網頁就顯示（ADR-0392）；在電腦上的看不到、不說
PICTURES_SHOW_HERE = (
    "\nTo show the user a picture from this project, write Markdown with its path relative to this "
    "folder: ![what it shows](renders/round-3.png). The web chat displays png, jpg, webp, gif and "
    f"svg up to {MAX_SHOWN_PICTURE_BYTES // (1024 * 1024)} MB. Wrap a path that has spaces in <>. "
    "Use a new file name each round: older replies show the file as it is now. An svg cannot "
    "load other files: embed the pictures it uses."
)
# 試用時靈魂對使用者說 t1、DONE、看板（2026-12-03）：清單是給模型看的，跟人說進度用一般說法
MISSION_PLAIN_WORDS_HINT = f"（這份清單是給你看的內部狀態；{PLAIN_PROGRESS_WORDS}）"


async def _project_space(project_id: str) -> ProjectScope:
    """專案在不在專用空間（結構層）.

    直接讀登記的根（不經 ``get_project_path`` 的工作區檢查）：這裡只決定說明怎麼寫，
    不給任何存取，工作區外的專案也不用每輪記一次警告。
    """
    root = await get_project_root_path(project_id)
    if not root:
        return OUTSIDE
    translated = await resource_manager.translate_path(root)
    return structural_scope(Path(translated), configured_projects_root())


def _may_hear_names(ctx: PipelineContext) -> str | None:
    """名稱說給誰聽（ADR-0378 決定 6）；群聊時身分還是人，這一段會給每位成員，所以不說."""
    person, soul = ctx.get("human_principal_id"), ctx.identity
    if not person or soul is None or soul.is_human or not asker_of(ctx, person).conversation:
        return None
    return None if has_another_owner(soul, person) else person


def _about_commands(ctx: PipelineContext, space: ProjectScope) -> str:
    """這個專案的指令從哪裡開始、做不做得到；沒有要特別說的回空字串."""
    asks = every_command_asks(ctx)
    dedicated = space.kind == "ok"
    if ctx.get("heartbeat_run"):
        return NOBODY_PRESENT_HERE if dedicated or asks else ""
    if dedicated:
        return COMMANDS_START_HERE
    return COMMANDS_START_ELSEWHERE if asks else ""


async def _cannot_use(
    project_id: str,
    text: str,
    space: ProjectScope,
    verdict: ProjectRootVerdict | None,
    ctx: PipelineContext,
) -> str | None:
    """資料夾不能用、或專用空間裡位置不對時換掉的說法；都沒有回 ``None``.

    還沒查完（``SCAN_LIMIT``）不算不能用。原因和檔案工具、``git`` 拒絕時同一組話，不帶路徑。
    """
    if verdict is None:
        return None
    if verdict.reason and verdict.reason != SCAN_LIMIT:
        refusal = await root_refusal(project_id, verdict)
        if refusal is not None:
            title = text.lstrip("\n").partition("\n")[0]
            commands = {
                "refused": " Commands are refused too.",
                "asks": " Every command waits for a person to approve it.",
            }.get(command_rule(ctx), "")
            return (
                f"\n\n{title}\nYou cannot use this project's folder in this turn: "
                f"{refusal.message} {refusal.suggestion} "
                f"The file tools and git will refuse it.{commands}"
            )
    if space.kind != "refused":
        return None
    refusal = await root_refusal(project_id, replace(verdict, reason=space.reason))
    if refusal is None:
        return None
    return (
        f"{text}\nCommands and git are refused in this project: {refusal.message} "
        f"{refusal.suggestion} The file tools still work.{PICTURES_SHOW_HERE}"
    )


async def _project_context(
    project_id: str, ctx: PipelineContext, verdict: ProjectRootVerdict | None
) -> str:
    """專案說明、指令從哪裡開始、怎麼給人看圖；資料夾不能用時只說原因.

    資料夾在使用者電腦上（或讀不到在哪裡）時換一種說法；這件事與在不在專用空間都記進 ctx，給後面的
    ToolLayer。
    """
    place = await place_of(project_id)
    ctx[PROJECT_ELSEWHERE] = place.refusal is not None
    person = _may_hear_names(ctx) if place.kind == Place.ON_COMPUTER else None
    if (elsewhere := told_to_soul(place, person)) is not None:
        return elsewhere
    text = await get_project_context(project_id)
    reached = verdict is None or bool(verdict.root)  # 靈魂拿不到根：指令照個人空間的規則
    space = await _project_space(project_id) if reached else OUTSIDE
    if space.dedicated and verdict and verdict.reason not in (None, SCAN_LIMIT):
        space = ProjectScope("refused", reason=verdict.reason)
    ctx[PROJECT_SPACE] = space if reached else None
    if not text:
        return text
    refused = await _cannot_use(project_id, text, space, verdict, ctx)
    return refused or text + _about_commands(ctx, space) + PICTURES_SHOW_HERE


async def project_block(project_id: str, ctx: PipelineContext) -> str:
    """包好的專案說明與專案自己的 AGENTS.md，接在 system 後面用；都沒有回空字串.

    能不能看由呼叫端先核對：聊天端點看請求的人（ADR-0304），心跳看對話主人（ADR-0393）。
    """
    # 專案名稱與路徑來自使用者設定，先跳脫系統標籤字元（ADR-0316）
    verdict = await folder_verdict(project_id, ctx)
    described = await _project_context(project_id, ctx, verdict)
    project_ctx = neutralize_tags(described or "", ALL_BLOCK_TAGS)
    rules = await open_project_rules(project_id, ctx, verdict)
    safe_ctx = "\n".join(filter(None, [project_ctx, rules]))
    if not safe_ctx:
        return ""
    logger.info("🚀 Injecting project context for project_id=%s", project_id)
    return "\n" + wrap_block(PROJECT_CONTEXT, safe_ctx)


def inject_anthropic_system(request: Any, ctx_str: str) -> None:
    """把上下文文字附掛到 Anthropic 形狀請求的 system（str/list/None 三態）。"""
    if isinstance(request.system, str):
        request.system = (request.system or "") + ctx_str
    elif isinstance(request.system, list):
        request.system.append({"type": "text", "text": ctx_str})
    elif request.system is None:
        request.system = ctx_str


def inject_openai_system(messages: list, ctx_str: str) -> None:
    """把上下文文字附掛到 OpenAI 形狀 messages 的 system（無則插入首位）。"""
    found_sys = False
    for m in messages:
        role = getattr(m, "role", None) or (m.get("role") if isinstance(m, dict) else None)
        if role == "system":
            if isinstance(m, dict):
                m["content"] += ctx_str
            elif hasattr(m, "content"):
                m.content += ctx_str
            found_sys = True
            break
    if not found_sys:
        messages.insert(0, OpenAIMessage(role="system", content=ctx_str))


def render_mission_block(mission: Any) -> str:
    """把 Mission 物件渲染成 <mission_awareness> 區塊文字（ToolLayer 注入用）。

    以 XML 標籤包覆，含大目標、進度比例與逐項任務狀態。ContextLayer 早於 ToolLayer
    執行、讀不到後者才備妥的清單，所以只由 ToolLayer 注入（ADR-0343 拆掉了 ContextLayer
    只在測試裡走到的分支）。標籤名稱為 MISSION_AWARENESS，供 ADR-0092 context breakdown
    解析——不得更動。

    Args:
        mission: 具 ``goal`` 與 ``tasks`` 屬性的任務看板物件（MissionState 形狀）。

    Returns:
        以 <mission_awareness> XML 標籤包覆、前後各帶一個換行的區塊文字。
    """
    awareness_block = [
        f"\n<{MISSION_AWARENESS}>",
        "### 📋 目前任務狀態 (Current Mission Progress)",
        MISSION_PLAIN_WORDS_HINT,
        f"**大目標**: {board_text(mission.goal)}",
        f"**進度**: {len([t for t in mission.tasks if t.status == 'DONE'])}"
        f"/{len(mission.tasks)}",
        "---",
    ]
    for t in mission.tasks:
        icon, word = task_status_parts(t.status)
        deps = ", ".join(board_text(d) for d in t.dependencies)
        dep = f" (依賴: {deps})" if t.dependencies else ""
        art = f" [產出: {board_text(t.artifact_ref)}]" if t.artifact_ref else ""
        reason = task_reason(t)
        why = f"（原因：{board_text(reason)}）" if reason else ""
        line = f"{icon} {board_text(t.id)} [{word}]: {board_text(t.description)}{dep}{art}{why}"
        awareness_block.append(line)
    awareness_block.append(f"</{MISSION_AWARENESS}>\n")
    return "\n".join(awareness_block)


class ContextLayer(ProxyLayer):
    """負責將 IDE 與專案上下文注入請求 (SOLID - SRP)；任務清單由 ToolLayer 注入。"""

    async def process(self, request: Any, ctx: PipelineContext) -> None:
        """依 ctx 與 request 附帶資訊注入各 context 區塊。"""
        is_anthropic = "anthropic" in str(type(request)).lower()

        # 2. IDE Context Injection
        ide_ctx = getattr(request, "ide_context", None)
        if ide_ctx and request.messages:
            file_name = ide_ctx.get("fileName", "Unknown")
            line_num = ide_ctx.get("line", "?")
            context_note = "\n\n" + wrap_block(
                IDE_CONTEXT, f"📄 {file_name} | 📍 Line {line_num}"
            )
            
            for msg in reversed(request.messages):
                role = getattr(msg, "role", None) or (
                    msg.get("role") if isinstance(msg, dict) else None
                )
                if role == "user":
                    self._append_context(msg, context_note)
                    break

        # 2b. 上一則回覆的成品預覽結果（ADR-0339）：只在網頁那條路、不是群聊；
        # 只附在這一次請求最後一則 user 尾端。排在 MonitorLayer 取使用者原意與
        # HookLayer 之後，審查員與 hook 看不到。
        checks_note = artifact_checks_note(request, ctx)
        if checks_note:
            append_to_last_user(request, "\n\n" + wrap_block(ARTIFACT_CHECKS, checks_note))

        # 3. 專案上下文注入：只帶聊天端點核對過、請求的人看得到的專案（ADR-0304 2026-11-16 補記）
        project_id = getattr(request, "project_id", None)
        if project_id and ctx.get("project_authorized"):
            wrapped_ctx = await project_block(project_id, ctx)
            if wrapped_ctx:
                if is_anthropic:
                    self._inject_anthropic_system(request, wrapped_ctx)
                else:
                    self._inject_openai_system(request.messages, wrapped_ctx)

    def _append_context(self, msg: Any, note: str) -> None:
        """比照 continuity：多模態 JSON 字串先還原成 list 再加一段（直接串字串會弄壞圖片）。"""
        is_dict = isinstance(msg, dict)
        updated = append_text_part(
            msg.get("content") if is_dict else getattr(msg, "content", None), note
        )
        if updated is None:
            return
        if is_dict:
            msg["content"] = updated
        else:
            msg.content = updated

    def _inject_anthropic_system(self, request: Any, ctx_str: str) -> None:
        inject_anthropic_system(request, ctx_str)

    def _inject_openai_system(self, messages: list, ctx_str: str) -> None:
        inject_openai_system(messages, ctx_str)
