"""EvidenceCollector——純 Python 蒐證（互審設計文件 §4.5 層1，ADR-0137）.

verdict 的權威來源：critic 無法以幻覺竄改的**客觀證據**——
跑 per-task ``verification_cmd`` 取 exit code、核對 ``artifact_refs`` 實際
存在、節錄 ``test_log``，組成 ``EvidenceBundle`` 供 GroundedReviewer 比對。

反橡皮圖章三件套（設計 §6.2-6：cmd 由 producer 自寫不可自證）：
- **拒 no-op 前綴**：``true``／``echo …``／``exit 0``／``:``——假考卷判硬失敗；
- **pytest 零收集**：exit 0 但輸出含「collected 0 items／no tests ran」＝
  表面成功的橡皮圖章，判硬失敗；
- **test_log 斷言數 >0**（``test_log_passes``）——「N passed」且 N>0 才算數。

安全邊界：``shlex.split`` 後以 ``shell=False`` 執行（無 shell 注入面）、
``cwd=artifact_root``（agent 沙盒）、硬 timeout；蒐證對檔案**唯讀**。

ADR-0293：``artifact_root`` 是個人空間的 ``ZonePath``。證據檔以區內方式查（不跟隨連結；名稱不能
當成區內路徑時算不存在），路上或最後一段是連結就丟 ``LinkRefusedError``，由 review_loop 以固定
原因轉人。cwd 經 ``zone_handoff`` 交出到 spawn 回來；行程帶 ``agent_id`` 登記，重置、刪除時一併
停掉，這個代理人正在重置或刪除時不啟動（``AGENT_BUSY``）。

指令由 agent 撰寫、可能不經 HITL 執行，故與 ``execute_command`` 同等對待：
先過 ``command_gate``（終端指令政策）、子程序只拿淨化環境（無 Touka 密鑰）、
以新行程群組啟動，逾時或取消時連坐殺整棵行程樹。spawn 前才經隔離 runner 改寫啟動參數
（iso-c2：和終端同一個代理人指令 profile；專案根由呼叫端從 session 取得）。
"""

from __future__ import annotations

import asyncio
import logging
import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from memory_server.utils.no_follow import ZoneLinkRefusedError
from memory_server.utils.zone_paths import HandoffKind, ZoneSegmentError

from src.services import destructive_ops
from src.services.approval_flow import CARD_STALE, CARD_UNSHOWABLE
from src.services.auto_reviewer import CODE_STOPPED
from src.services.evolution_security import EvolutionPathGuard
from src.services.execution_broker import spawn_exec
from src.services.isolation.agent_command import (
    command_decision,
    command_scope,
    prepare_command,
)
from src.services.isolation.runners import IsolationUnavailableError, executor_max_seconds
from src.services.permission_service import permission_service
from src.services.process_registry import (
    process_registry,
    reap_cancelled_process,
    reap_process_tree,
    terminate_process_tree,
)
from src.services.resource_manager import resource_manager
from src.services.review.reviewer import CmdResult, EvidenceBundle

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from memory_server.utils.zone_paths import ZonePath

    from src.models.identity import AgentIdentity
    from src.services.auto_reviewer import CommandReviewer
    from src.services.isolation.consent import ExecutionGrant

    # 回傳拒絕理由；None＝放行。
    CommandGate = Callable[[str], Awaitable[str | None]]
    # 取回這條指令經卡片核准的 grant（只能一次）；None＝沒有同意。
    ConsentTaker = Callable[[str], ExecutionGrant | None]


class CommandApprover(Protocol):
    """為這一條指令問人類；回審批結果（approval_service 的 "approved"／"rejected"／"timeout"…）.

    卡上帶 Auto 審查員轉人的理由（``review_reason``）與底線的「只有人能核准」（``human_only``）。
    ``review_code`` 是審查員轉人時的原因碼（沒送審是 None），給核准卡統計分類（ADR-0355）。
    """

    def __call__(
        self,
        cmd: str,
        *,
        review_reason: str | None = None,
        human_only: bool = False,
        review_code: str | None = None,
    ) -> Awaitable[str]:
        """問人類並等決定。"""

    def take_consent(self, cmd: str) -> ExecutionGrant | None:
        """取回這條指令經卡片核准的 grant（只能一次）。"""


logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT_SECONDS = 60
_OUTPUT_SNIPPET_LIMIT = 400
_TEST_LOG_EXCERPT_LIMIT = 400

# 驗證指令卡在人類這一關的固定理由（B1）：review_loop 見到就不送審、不計次數、不上鎖。
AWAITING_HUMAN_APPROVAL = "requires human approval, but no human is present to approve it"
NO_HUMAN_DECISION = "requires human approval, but no human decision arrived"  # 逾時、佇列滿
REJECTED_BY_HUMAN = "rejected by the human"
DENIED_BY_REVIEWER = "denied by the Auto reviewer"
# 輪到 Auto 審查時這一輪已按停止或已結束（ADR-0354）：不問人、不跑
STOPPED_BEFORE_REVIEW = "not run: this turn was stopped or has ended before the review"
# 準備、等人核准、執行中或剛跑完時這一輪停止或結束了（ADR-0318 2026-12-16 修訂）：不送審
STOPPED_BEFORE_FINISH = (
    "this turn was stopped or has ended, or the project, the soul or the account it works for "
    "changed"
)
NO_ISOLATED_ENVIRONMENT = "requires an isolated execution environment, but none is available"
AGENT_BUSY = "not run: this agent is being reset or deleted"  # ADR-0293 R11
CARD_UNSHOWABLE_COMMAND = (  # ADR-0346：人在場，但卡片畫不出 shell 的讀法，沒有問人
    "the approval card cannot show this command the way the shell reads it"
)
CARD_STALE_COMMAND = (  # C4：人按了核准，但等卡期間專案、隔離或政策變了，什麼都沒執行
    "the project, the isolation or the policy changed while the card was waiting, so the "
    "approval no longer matches what the card showed"
)
# 審批卡的結果（核准以外）對到的理由；其他（逾時、佇列滿、取消）都是沒等到人的決定
_VERDICT_REASONS = {
    "rejected": REJECTED_BY_HUMAN,
    CARD_UNSHOWABLE: CARD_UNSHOWABLE_COMMAND,
    CARD_STALE: CARD_STALE_COMMAND,
}

# no-op 假考卷：整條等於／或以這些前綴開頭（正規化小寫後比對）。
_NOOP_EXACT = frozenset({"true", ":", "exit 0"})
_NOOP_PREFIXES = ("echo", "true ", "exit 0 ", ": ")

# pytest（等）零收集＝表面 exit 0 的橡皮圖章。
_ZERO_COLLECTION_RE = re.compile(r"collected 0 items|no tests ran", re.IGNORECASE)
_PASSED_RE = re.compile(r"(\d+)\s+passed")


def has_passing_assertions(test_log: str | None) -> bool:
    """test_log 斷言數 >0：內容須含「N passed」且 N>0（機械判定、寧嚴勿鬆）。"""
    if not test_log:
        return False
    match = _PASSED_RE.search(test_log)
    return bool(match) and int(match.group(1)) > 0


def _noop_reason(cmd: str) -> str | None:
    normalized = cmd.strip().lower()
    if normalized in _NOOP_EXACT:
        return f"no-op command rejected: '{cmd.strip()}'"
    if any(normalized.startswith(p) for p in _NOOP_PREFIXES):
        return f"no-op command rejected: '{cmd.strip()}'"
    return None


# 要問人的政策結果；ALLOW 直接放行，其他（DENY、未知）一律拒絕
_ASKS_HUMAN = frozenset({"CONFIRM", "HUMAN_ONLY", "REVIEW"})


def _denied_by_policy(strategy: str | None) -> str:
    return f"denied by command policy ({strategy or 'unknown'})"


async def _command_strategy(
    cmd: str, identity: AgentIdentity, project_root: Path | None, level: str, *, attended: bool
) -> str | None:
    """這條指令現在的政策結果；專用空間拒絕時是 ``NO_ISOLATED_ENVIRONMENT``."""
    decision = await command_decision(identity, project_root, attended=attended)
    if decision.refused:
        return NO_ISOLATED_ENVIRONMENT
    return permission_service.classify_command(cmd, identity, level, isolation=decision.level)


def _voided(now: str | None, asked: str) -> str | None:
    """人核准之後重判（C4）：比問人時嚴就回不執行的理由；沒變嚴回 None."""
    if now == NO_ISOLATED_ENVIRONMENT:
        return now
    if now == "HUMAN_ONLY" and asked != now:
        return CARD_STALE_COMMAND
    return None if now == "ALLOW" or now in _ASKS_HUMAN else _denied_by_policy(now)


def _not_attended() -> bool:
    """``still_attended`` 沒給時：當成沒人在場（ADR-0366；讀不到就不放寬）。"""
    return False


def policy_command_gate(
    identity: AgentIdentity,
    *,
    auth_level: str,
    approver: CommandApprover | None = None,
    reviewer: CommandReviewer | None = None,
    project_root: Path | None = None,
    still_attended: Callable[[], bool] = _not_attended,
    mode: Callable[[], str] | None = None,
) -> CommandGate:
    """verification_cmd 的政策閘：與 ``execute_command`` 相同的終端指令政策.

    ALLOW → 放行；CONFIRM → 有 ``approver``（有人在場）就為**這一條指令**問人類，核准才
    放行，被拒回 ``REJECTED_BY_HUMAN``、沒等到決定回 ``NO_HUMAN_DECISION``；沒有 approver＝
    無人在場，回 ``AWAITING_HUMAN_APPROVAL``（B2：不接受 request_review 卡的預核准；B1）；
    DENY 與未知決策一律拒絕、不問人。REVIEW（Auto）由 ``reviewer``（Auto 審查員）決定：allow
    放行、deny 回 ``DENIED_BY_REVIEWER``、其餘照 CONFIRM 問人（沒有 reviewer 也照 CONFIRM）。
    問人時卡上帶審查員轉人的理由；HUMAN_ONLY 的卡標「只有人能核准」。分類用這條指令有看
    專案的隔離層級（``project_root`` 只來自 session），不用全域預設；有 approver 才算有人在場。
    專用空間的專案被拒絕（ADR-0332）時回 ``NO_ISOLATED_ENVIRONMENT``，不問人。
    在場與模式每一條指令重算（ADR-0366）：``still_attended`` 不成立時當成沒有 approver（沒給＝
    沒人在場，忘了傳不會放寬）；``mode`` 給降級後封頂的模式，沒給用 ``auth_level``。審查員用
    在場的標準放行、放行時已降級的，照沒人在場收掉（和執行器的終端一樣）。
    人核准之後再判一次（C4，ADR-0370）：等卡期間黑名單、角色政策可能重新載入過，變成拒絕或新
    變成「只有人能核准」就不執行；只看變嚴。
    """

    async def _judge(cmd: str, attended: bool) -> str | None:
        level = mode() if mode is not None else auth_level
        return await _command_strategy(cmd, identity, project_root, level, attended=attended)

    async def _gate(cmd: str) -> str | None:
        attended = approver is not None and still_attended()
        strategy = await _judge(cmd, attended)
        if strategy == NO_ISOLATED_ENVIRONMENT:
            return strategy
        if strategy == "ALLOW":
            return None
        review_reason: str | None = None
        review_code: str | None = None
        if strategy == "REVIEW" and reviewer is not None:
            outcome = await reviewer(cmd)
            if outcome.verdict == "allow":
                # 審查員想的時候到了 1 小時：在場的標準不再適用（ADR-0366）
                return AWAITING_HUMAN_APPROVAL if attended and not still_attended() else None
            if outcome.verdict == "deny":
                return DENIED_BY_REVIEWER
            if outcome.code == CODE_STOPPED:
                return STOPPED_BEFORE_REVIEW  # 和執行器一樣不跳卡（跳了也會被停止收掉）
            review_reason = outcome.reason
            review_code = outcome.code
        # HUMAN_ONLY（硬地板，ADR-0246）同樣逐條問人；approver 只能是人類審批卡，
        # 審查員核准（U2c-3）不得滿足 HUMAN_ONLY（HUMAN_ONLY 根本不送審）。
        if strategy in _ASKS_HUMAN:
            if approver is None or not attended:
                return AWAITING_HUMAN_APPROVAL
            verdict = await approver(
                cmd,
                review_reason=review_reason,
                human_only=strategy == "HUMAN_ONLY",
                review_code=review_code,
            )
            if verdict == "approved":
                if (voided := _voided(await _judge(cmd, still_attended()), strategy)) is not None:
                    return voided
                if review_reason is not None and reviewer is not None:
                    reviewer.human_approved()  # 審查員轉人的卡被人核准：連續次數歸零（ADR-0354）
                return None
            return _VERDICT_REASONS.get(verdict, NO_HUMAN_DECISION)
        return _denied_by_policy(strategy)

    return _gate


async def _run_cmd(
    cmd: str,
    *,
    artifact_root: ZonePath,
    timeout_seconds: float,
    command_gate: CommandGate,
    identity: AgentIdentity | None = None,
    project_root: Path | None = None,
    consent: ConsentTaker | None = None,
    session_id: str | None = None,
    stopped: Callable[[], bool] = lambda: False,
    still_attended: Callable[[], bool] = _not_attended,
) -> CmdResult:
    """執行一條 verification_cmd（與 terminal 同一套執行邊界，經 ExecutionBroker）.

    解析 → 政策閘（CONFIRM 可能逐條問人）→ shell=False → 淨化環境 → 新行程群組 →
    沙盒 cwd → 硬 timeout；逾時或被取消都連坐殺行程樹。蒐證對檔案唯讀。
    ``stopped`` 成立就不啟動；登記帶 ``session_id``，之後按停止由停止端點殺掉。
    """
    noop = _noop_reason(cmd)
    if noop:
        return CmdResult(cmd=cmd, rejected_reason=noop)

    try:
        args = shlex.split(cmd)
    except ValueError as exc:
        return CmdResult(cmd=cmd, rejected_reason=f"unparseable command: {exc}")
    if not args:
        return CmdResult(cmd=cmd, rejected_reason="empty command")

    # 重置、刪除這個代理人期間不啟動（也不為它跳審批卡）
    if identity is not None and destructive_ops.is_held(identity):
        return CmdResult(cmd=cmd, rejected_reason=AGENT_BUSY)

    # 解析得出才過政策閘：不為跑不起來的指令跳審批卡。
    denied = await command_gate(cmd)
    if denied:
        return CmdResult(cmd=cmd, rejected_reason=denied)

    # 個人空間還沒有就先建（和終端一樣；看板搬走後不會順便建出來，ADR-0325）。
    # 個人空間是連結就丟 LinkRefusedError（review_loop 轉人）；交出的字串到 spawn 回來才取消
    resource_manager.zone_make_dir(artifact_root)
    kind = HandoffKind.SUBPROCESS_CWD
    with resource_manager.zone_handoff(artifact_root, kind) as cwd:
        try:
            grant = consent(cmd) if consent is not None else None
            # review_loop 只在有人能回卡時給 consent：有它＝這次有人在場（ADR-0332）；
            # 在場在執行當下重算（ADR-0366）
            attended = consent is not None and still_attended()
            scope = (
                None
                if identity is None
                else await command_scope(identity, project_root, grant, attended=attended)
            )
            clean_env = EvolutionPathGuard.get_clean_env()
            prepared = await prepare_command(
                scope, args, clean_env, Path(cwd), max_seconds=executor_max_seconds(timeout_seconds)
            )
        except IsolationUnavailableError as exc:
            logger.warning("Verification command not run: isolation unavailable (%s)", exc.reason)
            return CmdResult(cmd=cmd, rejected_reason=NO_ISOLATED_ENVIRONMENT)
        plan = prepared.plan
        try:
            if stopped():
                prepared.report()
                return CmdResult(cmd=cmd, rejected_reason=STOPPED_BEFORE_FINISH)
            proc = await spawn_exec(
                *plan.argv,
                new_process_group=True,
                cwd=str(plan.cwd),
                env=plan.env,
                pass_fds=plan.pass_fds,
                stdin=asyncio.subprocess.DEVNULL,  # 不繼承 proxy 的 stdin（TTY 時可 TIOCSTI）
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
        except (FileNotFoundError, OSError) as exc:
            prepared.report()  # 沒啟動：狀態 fd 的讀端照樣關掉
            return CmdResult(cmd=cmd, rejected_reason=f"command not runnable: {exc}")
        finally:
            plan.release()  # spawn 成功或失敗都關掉 runner 為這次開的 fd

    agent_id = identity.agent_id if identity is not None else None
    process_registry.register(session_id, proc, agent_id=agent_id)
    try:
        # 登記之後再看一次：檢查之後才開始的重置、刪除或停止，停指令時一定看得到這個行程
        held = identity is not None and destructive_ops.is_held(identity)
        if held or stopped():
            await reap_process_tree(proc, terminate_process_tree)
            reason = AGENT_BUSY if held else STOPPED_BEFORE_FINISH
            return CmdResult(cmd=cmd, rejected_reason=reason)
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
    except TimeoutError:
        await reap_process_tree(proc, terminate_process_tree)  # 執行緒裡殺＋有界回收
        return CmdResult(cmd=cmd, rejected_reason=f"timeout after {timeout_seconds}s")
    except asyncio.CancelledError:
        await reap_cancelled_process(proc, terminate_process_tree)
        raise
    finally:
        prepared.report()  # 跑完（含逾時、取消）讀狀態 fd：只認啟動器寫的代碼
        process_registry.unregister(session_id, proc, agent_id=agent_id)

    output = (stdout or b"").decode("utf-8", errors="replace").strip()
    snippet = output[:_OUTPUT_SNIPPET_LIMIT]
    returncode = proc.returncode

    if returncode == 0 and _ZERO_COLLECTION_RE.search(output):
        # 表面成功、實際零測試＝橡皮圖章（pytest exit 5 已非 0，此擋 exit 0 變體）。
        return CmdResult(
            cmd=cmd,
            exit_code=returncode,
            output_snippet=snippet,
            rejected_reason="zero tests collected (rubber-stamp verification)",
        )

    return CmdResult(cmd=cmd, exit_code=returncode, output_snippet=snippet)


async def collect_evidence(
    *,
    artifact_refs: list[str],
    verification_cmd: str | None,
    test_log: str | None,
    artifact_root: ZonePath,
    command_gate: CommandGate,
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    identity: AgentIdentity | None = None,
    project_root: Path | None = None,
    consent: ConsentTaker | None = None,
    session_id: str | None = None,
    stopped: Callable[[], bool] = lambda: False,
    still_attended: Callable[[], bool] = _not_attended,
) -> EvidenceBundle:
    """對一個 task 做全部客觀蒐證，回 EvidenceBundle（非阻塞、確定性）.

    ``command_gate`` 必填：呼叫端必須明示 verification_cmd 的執行政策。沒有 ``identity``
    時隔離層級當 none、沒有同意（真的 runner broker 一律拒絕執行）。個人空間或證據檔的路上
    有連結時丟 ``LinkRefusedError``。``stopped`` 說這一輪停止或結束了時，驗證指令的結果（卡被收掉、
    被殺、剛跑完）一律換成 ``STOPPED_BEFORE_FINISH``：不當成驗證失敗，也不再送審。
    """
    cmd_results: list[CmdResult] = []
    if verification_cmd and verification_cmd.strip():
        result = await _run_cmd(
            verification_cmd,
            artifact_root=artifact_root,
            timeout_seconds=timeout_seconds,
            command_gate=command_gate,
            identity=identity,
            project_root=project_root,
            consent=consent,
            session_id=session_id,
            stopped=stopped,
            still_attended=still_attended,
        )
        if stopped():
            result = CmdResult(cmd=verification_cmd, rejected_reason=STOPPED_BEFORE_FINISH)
        cmd_results.append(result)

    artifacts_present = {ref: _artifact_present(artifact_root, ref) for ref in artifact_refs or []}

    excerpt = (test_log or "").strip()[:_TEST_LOG_EXCERPT_LIMIT] or None
    return EvidenceBundle(
        cmd_results=cmd_results,
        artifacts_present=artifacts_present,
        test_log_excerpt=excerpt,
    )


def _artifact_present(root: ZonePath, ref: str) -> bool:
    """證據檔是個人空間裡的一般檔案（不跟隨）；名稱不能當成區內路徑時算不存在."""
    try:
        target = root.join_rel(ref)
    except ZoneSegmentError:
        return False
    kind = resource_manager.zone_kind(target)  # 路上有連結丟 ZoneLinkRefusedError
    if kind == "link":
        raise ZoneLinkRefusedError(target.display())
    return kind == "file"


def bundle_digest(bundle: EvidenceBundle) -> str:
    """證據包的緊湊摘要（落盤到 task.evidence_digest 的可審計快照）。"""
    parts: list[str] = []
    for r in bundle.cmd_results:
        if r.rejected_reason:
            parts.append(f"cmd `{r.cmd}` REJECTED（{r.rejected_reason}）")
        else:
            parts.append(f"cmd `{r.cmd}` exit {r.exit_code}")
    for ref, present in bundle.artifacts_present.items():
        parts.append(f"{ref}{'✓' if present else '✗'}")
    if bundle.test_log_excerpt:
        parts.append(f"test_log:{'✓' if has_passing_assertions(bundle.test_log_excerpt) else '✗'}")
    return "; ".join(parts)[:600] or "(no evidence)"
