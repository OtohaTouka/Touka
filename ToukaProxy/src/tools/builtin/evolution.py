"""代理人自主演化工具組 (Self-Evolution & Sandbox Tools).

本模組支撐 Agent 的「發現 -> 獲取 -> 創造」演化流水線。
提供了一套完整的演化沙盒，包含代碼生成、環境隔離、運行時監獄 (Runtime Jail) 
以及基於 HITL (Human-In-The-Loop) 的部署核准機制。
"""

import asyncio
import hashlib
import json
import logging
import os
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from functools import wraps
from typing import Any

from mcp import Client, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from src.config import get_config_dir
from src.models.identity import AgentIdentity
from src.protocols.mcp.client import McpIsolatedLaunch, connect_mcp_server
from src.protocols.mcp.environment import LaunchEnvironmentPolicy
from src.protocols.mcp.isolated_stdio import StderrLog
from src.protocols.registry import ProtocolServerConfig
from src.routers.terminal import request_approval
from src.services import tool_errors, waiting_list
from src.services.approval_flow import (
    presence_lapsed_error,
    turn_stopped_error,
    window_unshowable,
)
from src.services.autonomy import autonomy_service
from src.services.evolution_security import BUILD_HOME, EvolutionPathGuard
from src.services.isolation.consent import ExecutionGrant
from src.services.isolation.evolution_command import (
    EvolutionRefused,
    EvolutionStdioLaunch,
    acquire_evolution_launch,
    evolution_config,
    evolution_grant,
    refuse_deployed,
    skill_lock,
    validate_skill_id,
)
from src.services.isolation.mcp_launch import McpLaunchInfo
from src.services.isolation.runners import (
    ISOLATION_UNAVAILABLE,
    Acquired,
    IsolationUnavailableError,
)
from src.services.isolation.status import isolation_monitor
from src.services.mcp_isolation_store import McpIsolationStore, assign, bound_of
from src.services.parent_turn import own_turn_over
from src.services.resource_manager import resource_manager
from src.tools.builtin.creation import system_tool_refusal
from src.utils import approval_window, config_utils
from src.utils.config_utils import MCP_CONFIG_FILENAME
from src.utils.presence import turn_lapsed
from src.utils.secrets import redact_secrets_from_content
from src.utils.time_utils import get_current_epoch

logger = logging.getLogger(__name__)

# 部署視窗畫不出 server.py 時給模型的說明（ADR-0347）：要改的是程式，不是這次呼叫的參數
_DEPLOY_UNSHOWABLE_DETAIL = (
    "The deployment window cannot show server.py or requirements.txt as Python and pip read them; "
    "no person was asked, nothing was deployed. Causes: a line break other than LF, CRLF or CR "
    "(form feed, vertical tab, U+2028 and similar; in requirements.txt also a lone CR); a '#' "
    "right after something other than a space, a line start or a plainly visible character (an "
    "invisible character, an emoji, full-width punctuation or a right-to-left letter); a line-end "
    "backslash followed by anything before the line break; an encoding declaration other than "
    "UTF-8; or a NUL. Rewrite them with evolution_implement_and_verify without these (for "
    "example a space before '#', half-width punctuation, nothing after a line-end backslash). "
    "If the code must stay exactly as it is, stop and tell the user instead of changing it."
)
# 演化環境建置的硬逾時（秒）；在 POSIX 同時作為 RLIMIT_CPU。
_VENV_CREATE_TIMEOUT_SECONDS = 120
_PIP_INSTALL_TIMEOUT_SECONDS = 600
# 沙盒 venv 目錄（建在工具沙盒根目錄底下）。
_VENV_DIR = ".venv"
# 環境與它的清單，照刪的順序：清單在 .venv 建好之後才寫、刪的時候最先刪，所以清單在就代表
# .venv 照它建好過（刪到一半、重開機留下的會重建）；不代表套件裝完了（ADR-0275 2026-12-25 修訂）
_ENVIRONMENT = ("requirements.txt", _VENV_DIR)
_STDERR_POLL_SECONDS = 0.01
_STDERR_READ_BYTES = 32 * 1024  # 一行不會長到遮金鑰要停一下（在主迴圈上遮）


_REFUSAL_HINTS = {
    "config_unreadable": "Cannot read the MCP config. Repair it before retrying.",
    "skill_changed": "The draft folder does not hold what was submitted or approved, or a link is "
    "in its place. An earlier test run may have done this and can do it again. Use a new skill_id.",
}


def _evolution_refused(reason: str, note: str = "") -> str:
    return tool_errors.build_tool_error(
        tool_errors.VALIDATION_ERROR, f"Evolution refused: {reason}{note}",
        reason=reason,
        suggestion=_REFUSAL_HINTS.get(
            reason, "Use a new skill_id, remove the deployed server in settings, "
            "or resubmit after the current operation ends."
        ),
    )


def _skill_operation(function: Callable[..., Awaitable[str]]) -> Callable[..., Awaitable[str]]:
    @wraps(function)
    async def guarded(skill_id: str, *args: Any, **kwargs: Any) -> str:
        try:
            validate_skill_id(skill_id)
            async with skill_lock(skill_id, kwargs.get("_evolution_lock")) as lease:
                await asyncio.to_thread(refuse_deployed, skill_id)
                return await function(skill_id, *args, **{**kwargs, "_evolution_lock": lease})
        except EvolutionRefused as exc:
            return _evolution_refused(exc.reason)
    return guarded


@dataclass(frozen=True)
class VerifyOutcome:
    """可信的協定結果與供模型閱讀的文字分開。"""

    passed: bool
    text: str


@asynccontextmanager
async def _windows_client(
    config: ProtocolServerConfig, timeout: int, tail: list[str],
) -> AsyncIterator[Client]:
    """SDK 管理 Windows 子程序；非阻塞 pipe 只收有界、遮罩的診斷。"""
    read_fd, write_fd = os.pipe()
    stderr = StderrLog("evolution", (), lambda text: redact_secrets_from_content(text)[0])
    closing = False

    async def drain() -> None:
        while True:
            try:
                chunk = os.read(read_fd, _STDERR_READ_BYTES)
            except BlockingIOError:
                if closing:
                    return
                await asyncio.sleep(_STDERR_POLL_SECONDS)
            else:
                if not chunk:
                    return
                stderr.feed(chunk)
                if closing:
                    return
                await asyncio.sleep(0)

    reader = None
    try:
        os.set_blocking(read_fd, False)
        reader = asyncio.create_task(drain())
        params = StdioServerParameters(
            command=config.command, args=config.args, env=LaunchEnvironmentPolicy.clean(None),
        )
        async with Client(
            stdio_client(params, errlog=write_fd), mode=types.LATEST_PROTOCOL_VERSION,
            read_timeout_seconds=timeout,
        ) as client:
            raw = await client.session.send_discover(types.LATEST_PROTOCOL_VERSION)
            client.session.adopt(types.DiscoverResult.model_validate(raw))
            yield client
    finally:
        closing = True
        os.close(write_fd)
        try:
            if reader is not None:
                await reader
        finally:
            os.close(read_fd)
            stderr.close()
            tail.append(stderr.tail())


def _venv_python(skill_id: str) -> str:
    """沙盒 venv 的 Python 絕對路徑（Windows 找執行檔不看子程序 cwd，不能給相對路徑）.

    區字串（ADR-0293 P4）：只當子行程的 argv 與部署條目；POSIX 的 venv python 本來就是連結。
    """
    windows = EvolutionPathGuard.is_windows()
    folder, name = ("Scripts", "python.exe") if windows else ("bin", "python")
    venv = EvolutionPathGuard.tool_zone(skill_id).child(_VENV_DIR)
    return resource_manager.zone_text(venv.child(folder).child(name))


async def _isolation_grant(
    tool: str, args: dict[str, Any], kwargs: dict[str, Any]
) -> ExecutionGrant | None:
    """工具開頭取一次隔離 grant；合併工具傳下來的同一次呼叫的 grant 直接沿用.

    模型能給的只有 JSON，``_evolution_grant`` 不是 ``ExecutionGrant`` 物件就不採用；身分、
    session、call_id 由執行器注入（覆寫模型給的同名參數）。
    """
    shared = kwargs.get("_evolution_grant")
    if isinstance(shared, ExecutionGrant):
        return shared
    identity = kwargs.get("identity")
    return await evolution_grant(
        identity if isinstance(identity, AgentIdentity) else None,
        kwargs.get("session_id"),
        kwargs.get("_call_id"),
        tool=tool,
        args=args,
    )


def _isolation_unavailable(skill_id: str, reason: str, note: str = "", hint: str = "") -> str:
    """拿不到可用的隔離 runner：演化指令沒有執行（upstream_error，原因 isolation_unavailable）."""
    return tool_errors.build_tool_error(
        tool_errors.UPSTREAM_ERROR,
        f"Evolution sandbox for '{skill_id}' was not run: "
        f"no isolated execution environment is available{note}.",
        suggestion=(
            "Do not run it another way; tell the user isolation is unavailable "
            f"({reason}) and ask them to approve it in the chat or fix the deployment.{hint}"
        ),
        reason=ISOLATION_UNAVAILABLE,
        isolation_reason=reason,
    )


def _clamp_quota(requested: Any, ceiling: int) -> int:
    """Clamp a model-supplied sandbox quota to the SSOT ceiling (#9 fix).

    A model-controlled override (timeout_override / max_storage_mb) is honoured ONLY
    when it is a positive number that is STRICTER (smaller) than the SSOT ceiling.
    Anything else — None, zero, negative, non-numeric, or a value above the ceiling —
    falls back to the ceiling, so a tool call cannot raise the ceiling above the SSOT.

    Enforcement strength differs by quota: the timeout ceiling is enforced at the OS
    boundary (subprocess.run(timeout=...)), so clamping it is a hard limit. The
    storage ceiling is enforced only by the in-process JailedWriter monkeypatch and is
    best-effort — model-authored sandbox code can bypass it (os.write, child process).
    Clamping still removes the trivial "just ask for more" path; a hard storage/memory
    limit needs OS-level rlimits/cgroups (tracked separately, not part of #9).
    """
    if isinstance(requested, bool):
        return ceiling
    if isinstance(requested, (int, float)) and 0 < requested < ceiling:
        return max(1, int(requested))
    return ceiling


def _build_jail_code(
    skill_id: str,  # noqa: ARG001
    tool_name: str,
    arguments: dict[str, Any],
    target_dir: str,
    max_mb: int,
) -> str:
    """建立正式啟動方式的驗證包裝；路徑以 JSON 編碼，工具參數不嵌入程式碼。"""
    del tool_name, arguments  # 工具參數只送 MCP 請求，不再嵌進程式碼。
    safe_target_dir = json.dumps(str(target_dir))

    return f"""
import os
import sys
import runpy
import builtins
import logging
from pathlib import Path

# --- 🧱 運行時沙盒監獄 (Monkeypatch) ---
_original_open = builtins.open
_total_written = 0
MAX_BYTES = {max_mb} * 1024 * 1024

class JailedWriter:
    def __init__(self, fp):
        self.fp = fp
    def write(self, data):
        global _total_written
        size = len(data) if isinstance(data, (bytes, str)) else 0
        if _total_written + size > MAX_BYTES:
            raise PermissionError("🛡️ Sandbox Quota Exceeded: Max storage reached.")
        res = self.fp.write(data)
        _total_written += size
        return res
    def __getattr__(self, name):
        return getattr(self.fp, name)
    def __enter__(self): return self
    def __exit__(self, *args): self.fp.close()

def _jailed_open(file, mode='r', *args, **kwargs):
    # Windows 只有可繞過的寫入配額；讀取與 fd 不隔離，實體邊界由 Linux runner 提供。
    if isinstance(file, int) or not any(m in mode for m in 'wax+'):
        return _original_open(file, mode, *args, **kwargs)
    abs_path = Path(file).resolve()
    jail_root = Path({safe_target_dir}).resolve()
    if not abs_path.is_relative_to(jail_root):
        raise PermissionError(f"🛡️ Sandbox Violation: Access denied to {{abs_path}}")

    fp = _original_open(file, mode, *args, **kwargs)
    if any(m in mode for m in ['w', 'a', 'x', '+']):
        return JailedWriter(fp)
    return fp

builtins.open = _jailed_open

if __name__ == "__main__":
    # 精簡 traceback，避免 SDK 的 Rich 展開原始碼擠掉有界 stderr 中的真正錯誤。
    logging.getLogger().addHandler(logging.StreamHandler(sys.stderr))
    os.chdir({safe_target_dir})
    sys.path.insert(0, {safe_target_dir})
    runpy.run_path("server.py", run_name="__main__")
"""


@_skill_operation
async def propose_new_capability(
    skill_id: str,
    name: str,
    description: str,
    schema: dict[str, Any],
    **_kwargs: Any,
) -> str:
    """演化第一步：提案新能力."""
    EvolutionPathGuard.mkdir_tool(skill_id)
    
    spec = {
        "id": skill_id,
        "name": name,
        "description": description,
        "schema": schema,
        "status": "proposed"
    }
    
    EvolutionPathGuard.write_tool_file(
        skill_id, "spec.json", json.dumps(spec, indent=2, ensure_ascii=False)
    )
        
    return (
        f"Success: Capability '{name}' ({skill_id}) has been proposed. "
        "Next, use 'evolution_implement_and_verify' to write, install and "
        "sandbox-test the code."
    )


def _built_with(skill_id: str, listed: str) -> bool:
    """``.venv`` 是不是照同一份清單建的；清單不在或讀不到都不是（試跑可能留下任何東西）."""
    try:
        return _deployment_files(skill_id)[1] == listed.encode()
    except EvolutionRefused:
        return False


async def _build_environment(
    skill_id: str, listed: str, grant: ExecutionGrant | None, ctx: dict[str, Any],
    *, fresh: bool = False,
) -> bool:
    """沒有 venv 就建，寫下清單，再裝套件；建好 venv 後發現按了停止就不裝，回 False.

    ``fresh``：部署的重建，HOME 與 TMP 用新的。每條指令 spawn 前才選 runner，spawn 在 to_thread
    的 worker 裡（PDEATHSIG）；timeout 同時是 POSIX 的 RLIMIT_CPU（ADR-0076）。
    """
    if not EvolutionPathGuard.tool_file_exists(skill_id, _VENV_DIR):
        launch = await acquire_evolution_launch(grant, skill_id)
        await launch.run(
            skill_id, [sys.executable, "-m", "venv", _VENV_DIR],  # 伺服器自己的，不用 PATH 上的
            fresh=fresh, capture_output=True, check=True, timeout=_VENV_CREATE_TIMEOUT_SECONDS,
        )
    elif fresh:  # 剛刪掉的資料夾裡不該有：別的行程放進來的
        raise EvolutionRefused("skill_changed")
    EvolutionPathGuard.write_tool_file(skill_id, "requirements.txt", listed)
    if listed.strip():
        if own_turn_over(ctx):
            return False
        launch = await acquire_evolution_launch(grant, skill_id)
        await launch.run(
            skill_id, [_venv_python(skill_id), "-m", "pip", "install", "-r", "requirements.txt"],
            fresh=fresh, capture_output=True, check=True, timeout=_PIP_INSTALL_TIMEOUT_SECONDS,
        )
    return True


@_skill_operation
async def write_mcp_implementation(
    skill_id: str,
    code: str,
    dependencies: list[str] | None = None,
    **_kwargs: Any,
) -> str:
    """演化第二步：程式碼實作與環境建置."""
    # 隔離 grant 在開頭取一次（合併工具呼叫時沿用它的），建 venv 與 pip 共用
    impl_args = {"skill_id": skill_id, "code": code, "dependencies": dependencies}
    grant = await _isolation_grant("write_mcp_implementation", impl_args, _kwargs)

    # 1. 寫入原始碼
    EvolutionPathGuard.write_tool_file(skill_id, "server.py", code)

    # 2. 建立並配置 Venv
    listed = "\n".join(dependencies or [])
    res_msg = "Code written to server.py.\n"

    try:
        # 清單換了就重建：部署只照清單裝，以前裝的套件不能讓試跑通過
        if not await asyncio.to_thread(_built_with, skill_id, listed):
            await asyncio.to_thread(EvolutionPathGuard.delete_tool_tree, skill_id, *_ENVIRONMENT)
        reused = EvolutionPathGuard.tool_file_exists(skill_id, _VENV_DIR)
        if not await _build_environment(skill_id, listed, grant, _kwargs.get("_ctx") or {}):
            return turn_stopped_error("evolution_implement_and_verify")
        if not reused:
            res_msg += "✅ Virtual environment created.\n"
        res_msg += (
            f"✅ Dependencies installed: {', '.join(dependencies or [])}\n" if listed.strip()
            else "ℹ️ No extra dependencies required.\n"
        )

    except EvolutionRefused as exc:
        return _evolution_refused(exc.reason)
    except IsolationUnavailableError as exc:
        return _isolation_unavailable(skill_id, exc.reason)
    except Exception as e:
        logger.exception("🔥 Environment setup failed")
        return f"Error during environment setup: {str(e)}"
    else:
        return (
            f"Development Success:\n{res_msg}\n"
            "Next, use 'verify_mcp_locally' to test your tool."
        )


@_skill_operation
async def verify_mcp_locally(
    skill_id: str, tool_name: str, arguments: dict[str, Any], **kwargs: Any,
) -> str:
    """舊入口保留文字輸出；合併流程只採用內部的 passed 欄位。"""
    return (await _verify_mcp(skill_id, tool_name, arguments, **kwargs)).text


async def _verify_mcp(
    skill_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    **kwargs: Any,
) -> VerifyOutcome:
    """演化第三步：沙盒測試與運行時監獄."""
    verify_args = {"skill_id": skill_id, "tool_name": tool_name, "arguments": arguments}
    grant = await _isolation_grant("verify_mcp_locally", verify_args, kwargs)
    target_dir = EvolutionPathGuard.get_tool_root(skill_id)

    # --- 獲取資源限制 (SSOT Alignment) ---
    # #9 fix: model-supplied overrides may only tighten, never exceed, the SSOT
    # sandbox ceiling (see _clamp_quota) — previously `kwargs.get(...) or ssot` let
    # the model pass an arbitrarily large value to escape the quota.
    limits = autonomy_service.config.get("sandbox_limits", {})
    timeout_sec = _clamp_quota(
        kwargs.get("timeout_override"), limits.get("execution_timeout_sec", 30)
    )
    max_mb = _clamp_quota(kwargs.get("max_storage_mb"), limits.get("max_storage_mb", 50))
    # ADR-0076: the SSOT memory ceiling is now OS-enforced (RLIMIT_AS) on POSIX.
    memory_mb = limits.get("max_memory_mb", 256)

    # --- [注入運行時監獄 (Runtime Jail)] --- C6 fix: use _build_jail_code()
    jail_code = _build_jail_code(skill_id, tool_name, arguments, target_dir, max_mb)
    EvolutionPathGuard.write_tool_file(skill_id, "test_wrapper.py", jail_code)

    tail: list[str] = []
    passed = False
    try:
        launch = await acquire_evolution_launch(grant, skill_id)
        wrapper = EvolutionPathGuard.tool_zone(skill_id).child("test_wrapper.py")
        argv = (_venv_python(skill_id), resource_manager.zone_text(wrapper))
        config = ProtocolServerConfig(command=argv[0], args=list(argv[1:]))
        isolated = None
        if not EvolutionPathGuard.is_windows():
            profile = replace(
                launch.profile,
                rlimits=EvolutionPathGuard.rlimit_values(memory_mb, max_mb, timeout_sec),
            )
            preexec = EvolutionPathGuard._build_rlimit_preexec(  # noqa: SLF001
                memory_mb, max_mb, timeout_sec,
            )
            stdio = EvolutionStdioLaunch(
                info=McpLaunchInfo("self", "evolution", "ok", "launched", launch.runner.level),
                acquired=Acquired(launch.runner, profile), argv=argv,
                preexec_fn=preexec,
                timeout=timeout_sec,
            )
            isolated = McpIsolatedLaunch(
                stdio, skill_id, isolation_monitor.report_failure,
                on_eof="close", stderr_tail=tail.append,
                sanitize=lambda text: redact_secrets_from_content(text)[0],
            )
        async with asyncio.timeout(timeout_sec), AsyncExitStack() as stack:
            if isolated is None:
                client = await stack.enter_async_context(_windows_client(config, timeout_sec, tail))
            else:
                client, connection = await connect_mcp_server(
                    config, isolated=isolated, read_timeout_seconds=timeout_sec,
                )
                await stack.enter_async_context(connection)
            result = await client.session.call_tool(tool_name, arguments)
            passed = not result.is_error
            payload = {
                "status": "success" if passed else "error",
                "data": result.model_dump(mode="json", by_alias=True),
            }
    except EvolutionRefused as exc:
        return VerifyOutcome(False, _evolution_refused(exc.reason))
    except IsolationUnavailableError as exc:
        return VerifyOutcome(False, _isolation_unavailable(skill_id, exc.reason))
    except Exception as exc:
        passed = False
        while isinstance(exc, BaseExceptionGroup):
            exc = exc.exceptions[0]
        payload = {"status": "error", "message": type(exc).__name__}
    finally:
        # 刪不掉只記 log，不蓋掉驗證結果；路上有連結的 EvolutionRefused 照樣往外（ADR-0293 Q3）
        try:
            EvolutionPathGuard.delete_tool_file(skill_id, "test_wrapper.py")
        except OSError:
            logger.warning("⚠️ Could not remove test_wrapper.py of '%s'", skill_id, exc_info=True)
    return VerifyOutcome(
        passed,
        f"Test Result for '{tool_name}':\n{json.dumps(payload, ensure_ascii=False)}\n"
        "stderr (last 4 KiB, masked):\n" + "".join(tail),
    )


def _deployment_files(skill_id: str) -> list[bytes]:
    """部署快照：路上或檔案本身是連結、讀不到都是 ``skill_changed``（原因留在 ``__cause__``）."""
    tool = EvolutionPathGuard.tool_zone(skill_id)
    try:
        return [
            resource_manager.zone_read_binary(tool.child(name))
            for name in ("server.py", "requirements.txt")
        ]
    except OSError as exc:
        raise EvolutionRefused("skill_changed") from exc


def _approval_digest(contents: list[bytes]) -> tuple[bytes, ...]:
    return tuple(hashlib.sha256(content).digest() for content in contents)


def _deployment_config(skill_id: str) -> dict[str, Any]:
    document = evolution_config()
    if skill_id in document.get("mcpServers", {}):
        raise EvolutionRefused("name_taken")
    return document


def _still_approved(skill_id: str, digest: tuple[bytes, ...]) -> dict[str, Any]:
    """名稱沒人用、沒部署過、磁碟上兩個檔就是 ``digest`` 那份，才回設定；不然拒絕."""
    data = _deployment_config(skill_id)
    refuse_deployed(skill_id)
    if digest != _approval_digest(_deployment_files(skill_id)):
        raise EvolutionRefused("skill_changed")
    return data


def _save_deployment(skill_id: str, digest: tuple[bytes, ...], entry: dict[str, Any]) -> None:
    """最後核對與兩份設定寫入在同一 worker 完成，中途不讓出同技能鎖。"""
    data = _still_approved(skill_id, digest)
    record = assign(skill_id, "evolution", bound_of(entry), fresh=True)
    McpIsolationStore(get_config_dir()).mutate(record)
    data.setdefault("mcpServers", {})[skill_id] = entry
    config_utils.save_config_json(MCP_CONFIG_FILENAME, data)


def _deploy_gate(identity: AgentIdentity, ctx: dict[str, Any]) -> str | None:
    """等視窗、重建環境之後各看一次還能不能部署；可以回 None."""
    if own_turn_over(ctx):  # 停止之後才按的核准不算（ADR-0318 2026-12-16 修訂）
        return turn_stopped_error("request_mcp_creation")
    if turn_lapsed(ctx, get_current_epoch()):  # 等的時候超過 1 小時沒操作（ADR-0366）
        return presence_lapsed_error("request_mcp_creation", ctx)
    return system_tool_refusal(identity)  # 等的時候主人可能換過


def _tidy_build(skill_id: str, built: bool) -> None:
    """刪掉重建用的 HOME；沒建完連環境一起刪。刪不掉只記 log：清單先刪了，之後會重建."""
    try:
        EvolutionPathGuard.delete_tool_tree(skill_id, *(() if built else _ENVIRONMENT), BUILD_HOME)
    except (EvolutionRefused, OSError):
        logger.warning("⚠️ Could not tidy the rebuilt folder of '%s'", skill_id, exc_info=True)


async def _rebuild_for_deploy(
    skill_id: str, files: dict[str, str], grant: ExecutionGrant | None, ctx: dict[str, Any]
) -> str | None:
    """核准之後、登記之前：刪掉整個技能資料夾，只用核准的內容重建；沒建成回給模型的說明.

    連資料夾本身一起刪：Landlock 的授權跟著舊資料夾，還活著的試跑行程寫不進新的。
    """
    built, step, advice = False, "replacing the draft folder", "Submit it again later"
    try:
        for names in (_ENVIRONMENT, ()):
            await asyncio.to_thread(EvolutionPathGuard.delete_tool_tree, skill_id, *names)
        EvolutionPathGuard.mkdir_tool(skill_id, BUILD_HOME)
        listed = files.pop("requirements.txt")
        for name, text in files.items():
            EvolutionPathGuard.write_tool_file(skill_id, name, text)
        step = "creating the environment"
        built = await _build_environment(skill_id, listed, grant, ctx, fresh=True)
    except (EvolutionRefused, IsolationUnavailableError):
        raise
    except Exception as exc:
        logger.exception("🔥 Rebuild before deployment failed")
        if step.startswith("creating") and _built_with(skill_id, listed):  # .venv 已經建好
            step, advice = "installing the packages", "Fix the dependencies and submit it again"
        return (
            f"Error: '{skill_id}' was approved, but nothing was deployed: {step} failed "
            f"({type(exc).__name__}). {advice} with evolution_implement_and_verify, or tell the "
            "user which step failed."
        )
    finally:
        await asyncio.to_thread(_tidy_build, skill_id, built)
    return None if built else turn_stopped_error("request_mcp_creation")


def _deploy_window(
    skill_id: str, spec: dict[str, Any], source_code: str, requirements: str
) -> dict[str, Any]:
    """部署視窗上的字（ADR-0347）：程式照 CPython 讀檔換行再畫，名稱與說明畫成記號.

    ``dependencies`` 是整份清單（空行也在：它會改變 pip 怎麼接行）；沒有要裝的是空字串。
    """
    return {
        "skill_id": skill_id,
        "name": approval_window.shown(spec.get("name")),
        "description": approval_window.shown(spec.get("description")),
        "source_code": approval_window.shown(
            approval_window.file_text(source_code), multiline=True
        ),
        "dependencies": approval_window.shown(
            requirements if requirements.strip() else "", multiline=True
        ),
        "is_creation": True,
    }


@_skill_operation
async def request_mcp_creation(
    skill_id: str,
    **kwargs: Any,
) -> str:
    """演化第四步：核准創造並部署."""
    agent_id = kwargs.get("agent_id", "Unknown")
    # DA19：核准視窗要的是 AgentIdentity；執行器一定會帶，直接呼叫沒帶時照 agent_id 查它的主人
    identity = kwargs.get("identity") or AgentIdentity(agent_id=agent_id)
    if refused := system_tool_refusal(identity):
        return refused

    # 本工具自帶 skill_creation_approval_request 審批卡
    # （呈現 source_code 供審），已於 tool_executor 標記 _SELF_APPROVING_TOOLS 跳過
    # broker 雙重審批。互動會話走下方自帶審批卡；headless（heartbeat／派工，無人可審
    # 熱部署）→ 立即 fail-closed，**不**呼叫 request_approval 空等 180s（比照
    # request_skill_install；H1 headless 語意保持）。
    if not kwargs.get("_interactive", False):
        await waiting_list.note(  # Manual 下你離開之後才叫的；心跳、派工不記
            kwargs.get("_ctx") or {}, tool="request_mcp_creation", code="approval_required"
        )
        return (
            "Error: Deploying a new capability requires an interactive session (a human "
            "to review the generated source code and approve the hot-deploy); it cannot "
            "run in an unattended (heartbeat/dispatch) turn. Ask the owner to approve it "
            "from a chat session."
        )

    if not EvolutionPathGuard.tool_file_exists(skill_id, "server.py"):
        return "Error: No implementation found. Run 'write_mcp_implementation' first."
        
    note = ""  # 核准之後才出錯時，說清楚有沒有部署
    try:
        # 合併工具交來的這次的內容（同一行程的 tuple；JSON 給不出來）。磁碟上的和它不同就不問人：
        # 更早的試跑留下的程式，會在這次的試跑裡改寫剛寫好的檔案
        submitted = kwargs.get("_evolution_submitted")
        contents = (
            [text.encode() for text in submitted] if isinstance(submitted, tuple)
            else await asyncio.to_thread(_deployment_files, skill_id)
        )
        digest = _approval_digest(contents)
        await asyncio.to_thread(_still_approved, skill_id, digest)
        source_code, listed = (content.decode("utf-8") for content in contents)
        requirements = listed.replace("\r\n", "\n")  # pip 讀起來一樣；單獨的 CR 照樣拒絕
        grant = await _isolation_grant("request_mcp_creation", {"skill_id": skill_id}, kwargs)
        await acquire_evolution_launch(grant, skill_id)  # 核准後建不起來的就不問人
        spec = json.loads(EvolutionPathGuard.read_tool_file(skill_id, "spec.json") or "{}")
        # 視窗畫不出 Python 讀法的程式不跳出來（ADR-0347）；檢查與畫字都是逐字迴圈，在執行緒裡算
        refused = window_unshowable(
            "request_mcp_creation",
            await asyncio.to_thread(approval_window.file_problems, source_code)
            + await asyncio.to_thread(
                approval_window.value_problems, requirements, executed=True
            ),
            detail=_DEPLOY_UNSHOWABLE_DETAIL,
        )
        if refused:
            return refused
        window = await asyncio.to_thread(_deploy_window, skill_id, spec, source_code, requirements)

        # 1. 發起 HITL 審核
        exec_id = f"create_{skill_id}_{int(get_current_epoch())}"

        ctx = kwargs.get("_ctx") or {}
        approved, _payload = await request_approval(
            exec_id=exec_id,
            identity=identity,
            command=f"Create Capability: {approval_window.shown(spec.get('name', skill_id))}",
            type="skill_creation_approval_request",
            extra_data=window,
            # H2：審批請求同步推進當前聊天 SSE（無通道時 fast-reject、不再空等）
            emit=kwargs.get("_emit_event"),
            stopped=lambda: own_turn_over(ctx) or turn_lapsed(ctx, get_current_epoch()),
            session_id=kwargs.get("session_id"),
        )
        if refused := _deploy_gate(identity, ctx):
            return refused
        
        if not approved:
            return f"Rejected: User denied the creation of capability '{skill_id}'."
            
        # 2. 只留核准的內容（重建可能要幾分鐘，之後再看一次能不能部署）；提案只留視窗上有的
        note = " (the user approved, but nothing was deployed; it needs a new approval)"
        await asyncio.to_thread(_still_approved, skill_id, digest)
        draft = json.dumps({"id": skill_id, "name": window["name"]}, ensure_ascii=False)
        files = {"server.py": source_code, "requirements.txt": listed, "spec.json": draft}
        refused = await _rebuild_for_deploy(skill_id, files, grant, ctx)
        if refused := refused or _deploy_gate(identity, ctx):
            return refused

        # 3. 熱部署 (使用 config_utils 讀寫設定)；command＝剛重建的 venv Python
        server = EvolutionPathGuard.tool_zone(skill_id).child("server.py")
        entry = {
            "command": _venv_python(skill_id),
            "args": [resource_manager.zone_text(server)],
            "enabled": True
        }
        
        await asyncio.to_thread(_save_deployment, skill_id, digest, entry)
        note = " (deployed and saved, but not started)"

        # 4. 動態掛載
        pm = ctx.get("protocol_manager")
        started = bool(pm and await pm.add_server(skill_id, ProtocolServerConfig(**entry)))
        state = (
            "started" if started
            else "saved; not started, check MCP settings for isolation status. If it needs a "
            "package that is not in its dependency list, remove it in settings, then fix it"
        )
        return f"Evolution Success: Capability '{spec.get('name')}' {state}."

    except EvolutionRefused as exc:
        return _evolution_refused(exc.reason, note)
    except IsolationUnavailableError as exc:  # 這個名稱沒有「未隔離」的卡可以核准
        card = " Only evolution_implement_and_verify with submit_for_deploy=true can ask them."
        return _isolation_unavailable(skill_id, exc.reason, note, card)
    except Exception as e:
        logger.exception("🔥 Creation approval error")
        return f"Error: {str(e)}{note}"


# ── 演化管線 4→2（提案 §7 最後一項；狀態機驗序）────────────────────────────────
# 舊四步保留為可執行 shim（不再廣告）；新兩顆為薄編排層——零重複邏輯，
# 沙盒／監獄／HITL 部署審核全部沿用既有實作。

# write_mcp_implementation 的舊導覽尾句：合併輸出必須剝除（指向未廣告的舊名
# ＝幻覺誘因）；shim 直呼（legacy 流程）時保留原樣。
_LEGACY_WRITE_TAIL = "\nNext, use 'verify_mcp_locally' to test your tool."
# 委派時剝除的重疊鍵（模型幻覺多給也不炸 TypeError；schema 具名參數為準）。
_MERGED_PARAM_KEYS = frozenset({
    "skill_id", "code", "dependencies", "test_tool_name", "test_arguments",
    "submit_for_deploy", "tool_name", "arguments", "name", "description", "schema",
})


def _clean_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
    """剝除與委派參數重疊的鍵，保留注入脈絡（identity／agent_id／配額覆寫等）。"""
    return {k: v for k, v in kwargs.items() if k not in _MERGED_PARAM_KEYS}


async def evolution_define(
    skill_id: str,
    name: str,
    description: str,
    schema: dict[str, Any],
    **kwargs: Any,
) -> str:
    """演化第一段：提案新能力（委派既有 propose_new_capability）。"""
    return await propose_new_capability(
        skill_id=skill_id,
        name=name,
        description=description,
        schema=schema,
        **_clean_kwargs(kwargs),
    )


@_skill_operation
async def evolution_implement_and_verify(
    skill_id: str,
    code: str,
    test_tool_name: str,
    test_arguments: dict[str, Any],
    dependencies: list[str] | None = None,
    submit_for_deploy: bool = False,
    **kwargs: Any,
) -> str:
    """演化第二段：實作＋沙盒驗證一次完成（狀態機驗序），選擇性提交部署.

    順序保證：
      1. 未 ``evolution_define``（無 spec.json）→ 可讀 validation_error、不動任何檔案。
      2. 環境建置失敗 → 立即回報、不執行驗證。
      3. ``submit_for_deploy=True`` 僅在**本次驗證通過**時觸發既有 HITL 部署
         （request_mcp_creation：使用者審核 → 熱部署）；驗證未過絕不部署。
      4. 隔離 grant 在開頭取一次，建 venv、pip、驗證共用；拿不到隔離就不執行（結構化錯誤）。
    """
    if submit_for_deploy and (refused := system_tool_refusal(kwargs.get("identity"))):
        return refused  # 不能部署就不先建置
    grant = await _isolation_grant(
        "evolution_implement_and_verify",
        {
            "skill_id": skill_id,
            "code": code,
            "dependencies": dependencies,
            "test_tool_name": test_tool_name,
            "test_arguments": test_arguments,
        },
        kwargs,
    )
    if not EvolutionPathGuard.tool_file_exists(skill_id, "spec.json"):
        return tool_errors.build_tool_error(
            tool_errors.VALIDATION_ERROR,
            f"No proposal found for '{skill_id}' — the evolution pipeline is "
            "define → implement_and_verify.",
            suggestion=(
                "Call evolution_define(skill_id, name, description, schema) first."
            ),
            param="skill_id",
        )

    # 同一次呼叫的 grant 與內容交給三個步驟（模型給的同名值會被這兩個物件蓋掉）
    submitted = (code, "\n".join(dependencies or []))
    clean = {**_clean_kwargs(kwargs), "_evolution_grant": grant, "_evolution_submitted": submitted}

    impl = str(
        await write_mcp_implementation(
            skill_id=skill_id, code=code, dependencies=dependencies, **clean
        )
    )
    if impl.startswith("Error") or tool_errors.is_tool_error(impl):
        return impl  # 環境建置失敗或沒有隔離 → 不驗證（狀態機）
    impl = impl.replace(_LEGACY_WRITE_TAIL, "").rstrip()
    ctx = kwargs.get("_ctx") or {}
    if own_turn_over(ctx):  # 停止之後不再跑產生的程式（ADR-0318 2026-12-16 修訂）
        return turn_stopped_error("evolution_implement_and_verify")

    outcome = await _verify_mcp(
            skill_id=skill_id,
            tool_name=test_tool_name,
            arguments=test_arguments,
            **clean,
    )
    verify = outcome.text
    if tool_errors.is_tool_error(verify):
        return verify  # 驗證時拿不到隔離：沒有執行，也不部署
    if own_turn_over(ctx):
        return turn_stopped_error("evolution_implement_and_verify")
    passed = outcome.passed
    sections = [impl, verify.rstrip()]

    if submit_for_deploy:
        if passed:
            sections.append(
                str(await request_mcp_creation(skill_id=skill_id, **clean))
            )
        else:
            sections.append(
                "🛑 Deployment not requested: verification did not pass — "
                "fix the code and re-run."
            )
    elif passed:
        sections.append(
            "Verification passed. Re-run with submit_for_deploy=true and the same dependencies to "
            "request deployment (user approval required). Deploying reinstalls from server.py and "
            "the dependency list only. Only souls whose owners are all admins can "
            "deploy; otherwise tell the user to ask an admin."
        )
    return "\n\n".join(sections)
